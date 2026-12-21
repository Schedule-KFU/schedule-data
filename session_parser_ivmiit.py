import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from urllib.parse import urljoin

import openpyxl

from base_parser import (
    HEADERS,
    atomic_write_json,
    compute_semester_meta,
    compute_semester_string,
    download_file,
    extract_teachers,
    is_private_meeting_url,
    safe_http_get,
    sanitize_lesson_url,
    sanitize_meeting_links_in_text,
    validate_kfu_url,
)

KFU_URL = "https://kpfu.ru/computing-technology/raspisanie"
OUTPUT_EXAMS_FILE = "sessions_ivmiit.json"
OUTPUT_CREDITS_FILE = "credits_ivmiit.json"

RU_MONTHS = {
    "января": 1,
    "январь": 1,
    "февраля": 2,
    "февраль": 2,
    "марта": 3,
    "март": 3,
    "апреля": 4,
    "апрель": 4,
    "мая": 5,
    "май": 5,
    "июня": 6,
    "июнь": 6,
    "июля": 7,
    "июль": 7,
    "августа": 8,
    "август": 8,
    "сентября": 9,
    "сентябрь": 9,
    "октября": 10,
    "октябрь": 10,
    "ноября": 11,
    "ноябрь": 11,
    "декабря": 12,
    "декабрь": 12,
}

GROUP_CODE_RE = re.compile(r"\b(09-\d{3}[а-яёa-z]?(?:\s*\(\d+\))?)", re.IGNORECASE)
DATE_RU_RE = re.compile(r"(\d{1,2})\s+([а-яё]+)", re.IGNORECASE)
DATE_NUM_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\b")
TIME_RANGE_RE = re.compile(
    r"\b([01]?\d|2[0-3])[.:]{1,2}([0-5]\d)\s*[-–—]\s*([01]?\d|2[0-3])[.:]{1,2}([0-5]\d)\b"
)
TIME_SINGLE_RE = re.compile(r"\b([01]?\d|2[0-3])[.:]{1,2}([0-5]\d)\b")
SUBGROUP_RE = re.compile(r"\b([12])\s*(?:подгр(?:уппа)?\.?|п/?г\.?)", re.IGNORECASE)
ROOM_RE = re.compile(
    r"ауд\.?\s*([0-9А-Яа-яA-Za-z/-]+(?:\s*,\s*[0-9А-Яа-яA-Za-z/-]+)*)",
    re.IGNORECASE,
)


def _fetch_html(url: str) -> str:
    safe_url = validate_kfu_url(url)
    raw, _ = safe_http_get(safe_url, headers=HEADERS, timeout=25, retries=3)
    html = raw.decode("windows-1251", errors="replace")
    if "charset=utf-8" in html[:2048].lower():
        html = raw.decode("utf-8", errors="replace")
    return html


def _extract_academic_year_from_text(text: str) -> str:
    m = re.search(r"(20\d{2})\s*[-_/]\s*(20\d{2})", text)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    m2 = re.search(r"(\d{2})\s*[-_/]\s*(\d{2})\s*(?:г|уч)", text)
    if m2:
        return f"20{m2.group(1)}/20{m2.group(2)}"
    return compute_semester_meta()["academicYear"]


def _year_score(url: str, label: str, target_academic_year: str) -> int:
    combined = f"{url} {label}".lower()
    if any(bad in combined for bad in ("пересдач", "peresdach", "комисс", "komiss")):
        return -1000
    score = 0
    y1, y2 = target_academic_year.split("/")
    if f"{y1}_{y2}" in combined or f"{y1}/{y2}" in combined or f"{y1}-{y2}" in combined:
        score += 100
    elif y1 in combined or y2 in combined:
        score += 25
    # Prefer winter session for semester 1 and summer session for semester 2
    sem_num = compute_semester_meta()["semesterNumber"]
    if sem_num == 1 and any(k in combined for k in ("zimn", "зимн", "1_sem", "1.sem")):
        score += 50
    elif sem_num == 2 and any(k in combined for k in ("letn", "летн", "2_sem", "2.sem")):
        score += 50
    return score


def find_latest_session_xlsx_urls(page_url: str = KFU_URL):
    """Discover latest IVMIIT exams and credits .xlsx URLs from the official schedule page."""
    html = _fetch_html(page_url)
    target_year = compute_semester_meta()["academicYear"]
    links = re.findall(r'<a[^>]+href=["\']([^"\']+\.xlsx?)["\'][^>]*>(.*?)</a>', html, re.S | re.I)

    exam_candidates = []
    credit_candidates = []
    for href, raw_label in links:
        if not href.lower().endswith(".xlsx"):
            continue
        label = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_label)).replace("&nbsp;", " ").strip()
        full_url = validate_kfu_url(urljoin(page_url, href), base_url=page_url)
        combined = f"{full_url} {label}".lower()

        if any(bad in combined for bad in ("пересдач", "peresdach", "комисс", "komiss", "zachislenie", "зачисл")):
            continue

        score = _year_score(full_url, label, target_year)
        if any(k in combined for k in ("zachet", "зачет", "зачёт")):
            credit_candidates.append((score, full_url, label))
        elif any(k in combined for k in ("sess", "сесс", "экзам", "exam")):
            exam_candidates.append((score, full_url, label))

    exam_candidates.sort(key=lambda item: item[0], reverse=True)
    credit_candidates.sort(key=lambda item: item[0], reverse=True)

    best_exam = exam_candidates[0][1] if exam_candidates and exam_candidates[0][0] >= 50 else None
    best_credit = credit_candidates[0][1] if credit_candidates and credit_candidates[0][0] >= 100 else None
    return best_exam, best_credit


def _parse_date_label(raw_label: str, academic_year: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", " ", str(raw_label or "")).strip()
    if not cleaned:
        return "", ""
    y1_str, y2_str = academic_year.split("/")
    y1, y2 = int(y1_str), int(y2_str)

    m_ru = DATE_RU_RE.search(cleaned)
    if m_ru:
        day = int(m_ru.group(1))
        month_word = m_ru.group(2).lower()
        month = RU_MONTHS.get(month_word)
        if month and 1 <= day <= 31:
            year = y2 if month <= 7 else y1
            return f"{year:04d}-{month:02d}-{day:02d}", cleaned

    m_num = DATE_NUM_RE.search(cleaned)
    if m_num:
        day = int(m_num.group(1))
        month = int(m_num.group(2))
        if m_num.group(3):
            yr = int(m_num.group(3))
            year = 2000 + yr if yr < 100 else yr
        else:
            year = y2 if month <= 7 else y1
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}", cleaned

    return "", cleaned


def _normalize_building(text: str) -> str:
    low = text.lower()
    m_krem = re.search(r"(?:кр?ем|крме)[л\.]*\s*(\d+[а-яёa-z]?)", low)
    if m_krem:
        return f"Кремл. {m_krem.group(1).upper()}"
    m_spart = re.search(r"спартак\w*\s*(\d+[а-яёa-z]?)", low)
    if m_spart:
        return f"Спартаковская {m_spart.group(1).upper()}"
    if "сайдашев" in low:
        if any(k in low for k in ("корп. 3", "корп.3", "к.3")):
            return "Сайдашева 12 (к.3)"
        return "Сайдашева 12"
    if "бутлеров" in low:
        return "Бутлерова 4"
    if "межлаук" in low:
        return "Межлаука 1"
    if "астрономическ" in low:
        return "Астрономическая 18"
    if "уникс" in low:
        return "УНИКС"
    if "нужина" in low:
        return "Нужина 2"
    return ""


def _strip_outer_punct(text: str) -> str:
    s = re.sub(r"\s+", " ", text).strip(" .,:;-–—")
    # Strip unmatched leading/trailing parens without cutting balanced "(практика QT)"
    while s.startswith("(") and s.count("(") > s.count(")"):
        s = s[1:].strip(" .,:;-–—")
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].strip(" .,:;-–—")
    return s


def _split_cell_entries(cell_text: str) -> list[str]:
    """Split a single Excel cell into distinct events if multiple times or ';' parallel teachers appear."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in str(cell_text).splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return []
    entries = []
    current = []
    for ln in lines:
        starts_with_time = bool(re.match(r"^(?:[12]\s*подгр\.?\s*[:.-]?\s*)?(?:[01]?\d|2[0-3])[.:][0-5]\d\b", ln, re.I))
        if starts_with_time and current:
            entries.append(" ".join(current))
            current = [ln]
        else:
            current.append(ln)
    if current:
        entries.append(" ".join(current))

    expanded = []
    for entry in entries:
        semi_parts = [p.strip() for p in entry.split(";") if p.strip()]
        if len(semi_parts) <= 1:
            expanded.append(entry)
            continue
        # Only split on ';' when continuation parts look like parallel teachers/rooms
        if all(extract_teachers(p) or ROOM_RE.search(p) for p in semi_parts[1:]):
            expanded.extend(semi_parts)
        else:
            expanded.append(entry)
    return expanded


def _clean_group_header(raw_header: str) -> tuple[str, str]:
    """Return (group_name, extra_profile_hint) preserving subgroup suffix like (1)."""
    text = re.sub(r"\s+", " ", str(raw_header or "")).strip()
    m = GROUP_CODE_RE.search(text)
    if not m:
        return text, ""
    group_name = re.sub(r"\s+", " ", m.group(1)).strip()
    group_name = re.sub(r"\s*\((\d+)\)$", r" (\1)", group_name)
    remainder = text[m.end():].strip(" -–—:;,")
    if remainder.startswith("(") and remainder.endswith(")"):
        remainder = remainder[1:-1].strip()
    return group_name, remainder


def parse_session_entry(
    raw_entry: str,
    group_name: str,
    iso_date: str,
    date_label: str,
    default_kind: str = "exam",
    consult_link: str = "",
    inherited_subject: str = "",
    inherited_time: tuple[str, str, str] = ("", "", ""),
) -> dict | None:
    text = re.sub(r"\s+", " ", raw_entry).strip()
    if len(text) < 4:
        return None
    low = text.lower()
    if any(skip in low for skip in ("заместитель директора", "зам. дир", "зам.дир", "ответственный за расписание", "утверждаю")):
        return None

    # 1. Kind
    if "консультац" in low:
        kind = "consultation"
    elif "диф" in low and ("зачет" in low or "зачёт" in low):
        kind = "diff_credit"
    elif "зачет" in low or "зачёт" in low:
        kind = "credit"
    else:
        kind = default_kind

    # 2. Time
    time_start = ""
    time_end = ""
    time_display = ""
    remainder = text
    m_tr = TIME_RANGE_RE.search(text)
    if m_tr:
        time_start = f"{int(m_tr.group(1)):02d}:{m_tr.group(2)}"
        time_end = f"{int(m_tr.group(3)):02d}:{m_tr.group(4)}"
        time_display = f"{time_start}–{time_end}"
        remainder = (text[: m_tr.start()] + " " + text[m_tr.end() :]).strip()
    else:
        m_ts = TIME_SINGLE_RE.search(text)
        if m_ts:
            time_start = f"{int(m_ts.group(1)):02d}:{m_ts.group(2)}"
            time_display = time_start
            remainder = (text[: m_ts.start()] + " " + text[m_ts.end() :]).strip()

    # 3. Distance / Room / Building
    # The column header contains the group's consultation link, not the
    # location of every event in the column. Explicit cell details win.
    m_room = ROOM_RE.search(text)
    room = m_room.group(1).strip(" ,.;()") if m_room else ""
    building = _normalize_building(text)
    online_in_cell = any(k in low for k in (
        "дистанц", "онлайн", "online", "telemost", "teams", "zoom",
        "vk.ru/call", "vk.com/call", "meet.google.com", "по ссылке",
    ))
    is_distance = online_in_cell or (
        kind == "consultation" and not room and not building
        and is_private_meeting_url(consult_link)
    )
    if is_distance:
        room = building = ""

    # 4. Subgroup & Elective
    subgroup = None
    m_sg = SUBGROUP_RE.search(text)
    if m_sg:
        subgroup = int(m_sg.group(1))
    is_elective = any(k in low for k in ("по выбору", "электив", "факультатив"))

    # 5. Teacher (normalize occasional KFU comma typo like "Бурнашев , Р.А.")
    teacher_probe = re.sub(r"([А-ЯЁ][а-яё-]+)\s*,\s*([А-ЯЁ]\.\s*[А-ЯЁ]\.)", r"\1 \2", text)
    teachers = extract_teachers(teacher_probe)
    teacher = ", ".join(teachers)

    # 6. Subject extraction: strip kind prefix, teacher, room, building, distance phrase
    subj = remainder
    subj = re.sub(r"^\s*(?:консультация|экзамен|диф\.?\s*зач[её]т|зач[её]т)\s*[.:–—-]?\s*", "", subj, flags=re.I)
    subj = re.sub(r"\s*[-–—]\s*дистанционно.*$", "", subj, flags=re.I)
    subj = re.sub(r"\bдистанционно\s+по\s+ссылке\b.*$", "", subj, flags=re.I)
    subj = re.sub(r"\bауд\.?\s*[0-9А-Яа-яA-Za-z/,\s-]*(\([^)]*\))?", "", subj, flags=re.I)
    subj = re.sub(r"\(\s*[Кк][р]?ем[л\.]*[^)]*\)", "", subj)
    subj = re.sub(r"\(\s*[Сс]партак[^)]*\)", "", subj)
    subj = re.sub(r"\(\s*[Сс]айдашев[^)]*\)", "", subj)
    subj = re.sub(r"\(\s*[Бб]утлеров[^)]*\)", "", subj)
    if teachers:
        first_teacher = teachers[0]
        surname = first_teacher.split()[0]
        idx = subj.find(surname)
        if idx >= 0:
            subj = subj[:idx]
    subj = _strip_outer_punct(subj)

    # Continuation segment for parallel teacher (e.g. "Ситдикова Ф.Б.ауд. 904 (Кремл. 35)")
    if not subj and inherited_subject and (teacher or room or is_distance):
        subj = inherited_subject
        if not time_display and inherited_time[0]:
            time_display, time_start, time_end = inherited_time

    if not subj:
        if teacher and not time_display and not room and not is_distance:
            return None
        subj = text[:120]

    subj = sanitize_meeting_links_in_text(subj, replacement="").strip(" .,:;-–—") or subj
    raw_with_link = sanitize_meeting_links_in_text(text)
    if kind == "consultation" and is_distance and consult_link:
        safe_consult_link = sanitize_lesson_url(consult_link)
        if safe_consult_link and safe_consult_link not in raw_with_link:
            raw_with_link = f"{raw_with_link} ({safe_consult_link})"
        elif not safe_consult_link and "онлайн" not in raw_with_link.lower():
            raw_with_link = f"{raw_with_link} (Онлайн)"

    stable_key = f"{group_name}|{iso_date}|{time_start}|{kind}|{subj.lower()}|{subgroup or ''}|{teacher.lower()}|{room.lower()}"
    event_id = hashlib.sha1(stable_key.encode("utf-8")).hexdigest()[:16]

    return {
        "id": event_id,
        "kind": kind,
        "date": iso_date,
        "dateLabel": date_label,
        "time": time_display,
        "timeStart": time_start,
        "timeEnd": time_end,
        "subject": subj,
        "teacher": teacher,
        "room": room,
        "building": building,
        "isDistance": is_distance,
        "subgroup": subgroup,
        "isElective": is_elective,
        "rawText": raw_with_link,
    }


def parse_ivmiit_session_workbook(
    xlsx_path: str,
    source_file: str,
    source_url: str,
    session_kind: str = "exams",
) -> dict:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    academic_year = _extract_academic_year_from_text(source_file)
    semester = compute_semester_string()
    default_event_kind = "credit" if session_kind == "credits" else "exam"

    groups_by_id: dict[str, dict] = {}
    unparsed_rows = 0

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        merged: dict[tuple[int, int], object] = {}
        for rng in ws.merged_cells.ranges:
            top_val = ws.cell(rng.min_row, rng.min_col).value
            if top_val is None:
                continue
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged[(r, c)] = top_val

        def cell_val(r: int, c: int):
            v = ws.cell(r, c).value
            return v if v is not None else merged.get((r, c))

        # Locate the header row containing "Дата" and group codes (e.g. row 7)
        header_row = None
        for r in range(1, min(20, ws.max_row + 1)):
            row_vals = [str(ws.cell(r, c).value or "").strip().lower() for c in range(1, min(15, ws.max_column + 1))]
            if "дата" in row_vals:
                header_row = r
                break
        if header_row is None:
            print(f"[Warn] Sheet {sheet_name!r}: no 'Дата' header row found", file=sys.stderr)
            continue

        # Identify course block start columns ("Дата" columns)
        date_cols = [
            c
            for c in range(1, ws.max_column + 1)
            if str(ws.cell(header_row, c).value or "").strip().lower() == "дата"
        ]
        if not date_cols:
            continue

        # Map each group column to its nearest left date column, course, major, and consultation link
        def _extract_course_label(raw_text: str) -> str:
            cleaned = re.sub(r"\s+", " ", str(raw_text or "")).strip()
            if not cleaned:
                return ""
            m_course = re.search(r"(\d+)\s*курс", cleaned, re.IGNORECASE)
            if not m_course:
                return ""
            num = m_course.group(1)
            is_mag = any(k in cleaned.lower() for k in ("магистр", "маг."))
            return f"{num} курс (магистратура)" if is_mag else f"{num} курс"

        col_meta: dict[int, dict] = {}
        current_date_col = date_cols[0]
        current_course = ""
        for c in range(1, ws.max_column + 1):
            if c in date_cols:
                current_date_col = c
                block_course = ""
                for look_c in range(c, min(ws.max_column + 1, c + 4)):
                    for look_r in range(max(1, header_row - 4), header_row):
                        candidate = _extract_course_label(cell_val(look_r, look_c))
                        if candidate:
                            block_course = candidate
                            break
                    if block_course:
                        break
                if not block_course:
                    course_raw = str(cell_val(max(1, header_row - 2), c) or "").strip()
                    block_course = re.sub(r"\s+", " ", course_raw).capitalize() if course_raw else ""
                current_course = block_course
                continue

            raw_group = ws.cell(header_row, c).value
            if raw_group is None:
                continue
            raw_group_str = str(raw_group).strip()
            if not GROUP_CODE_RE.search(raw_group_str):
                continue

            group_name, profile_hint = _clean_group_header(raw_group_str)

            # Check header_row + 1 first (IVMIIT credits format puts major headers under group row),
            # then fall back to header_row - 2 (IVMIIT exams format), ignoring generic banner lines.
            major_raw = ""
            if header_row + 1 <= ws.max_row:
                below_date = cell_val(header_row + 1, current_date_col)
                if not below_date:
                    below_val = str(cell_val(header_row + 1, c) or "").strip()
                    if len(below_val) >= 4 and not re.match(r"^\d{1,2}[.:]{1,2}\d{2}\b", below_val):
                        major_raw = below_val
            if not major_raw:
                above_val = str(cell_val(max(1, header_row - 2), c) or "").strip()
                if above_val and "по направлениям" not in above_val.lower():
                    major_raw = above_val

            major = re.sub(r"\s+", " ", major_raw)
            if profile_hint and profile_hint.lower() not in major.lower():
                major = f"{major} — {profile_hint}" if major else profile_hint

            # Resolve course label: prefer column-scoped banner rows (e.g. row 12 in credits sheet),
            # falling back to block-level current_course from date column.
            col_course = ""
            for look_r in range(max(1, header_row - 4), header_row):
                candidate = _extract_course_label(cell_val(look_r, c))
                if candidate:
                    col_course = candidate
                    current_course = candidate
                    break
            course_label = col_course or current_course
            if ".04." in major and "маг" not in course_label.lower():
                course_label = f"{course_label} (магистратура)" if course_label else "1 курс (магистратура)"

            link_raw = str(cell_val(max(1, header_row - 1), c) or "").strip()
            consult_link = link_raw if link_raw.startswith("http") else ""

            col_meta[c] = {
                "date_col": current_date_col,
                "group": group_name,
                "course": course_label,
                "major": major,
                "consult_link": consult_link,
            }

        # Iterate date rows below header_row
        for r in range(header_row + 1, ws.max_row + 1):
            for c, meta in col_meta.items():
                raw_date = cell_val(r, meta["date_col"])
                if not raw_date:
                    continue
                iso_date, date_label = _parse_date_label(str(raw_date), academic_year)
                if not iso_date:
                    continue

                raw_cell = cell_val(r, c)
                if raw_cell is None:
                    continue
                cell_str = str(raw_cell).strip()
                if not cell_str:
                    continue

                entries = _split_cell_entries(cell_str)
                parsed_any = False
                last_subject = ""
                last_time = ("", "", "")
                for entry in entries:
                    ev = parse_session_entry(
                        raw_entry=entry,
                        group_name=meta["group"],
                        iso_date=iso_date,
                        date_label=date_label,
                        default_kind=default_event_kind,
                        consult_link=meta["consult_link"],
                        inherited_subject=last_subject,
                        inherited_time=last_time,
                    )
                    if ev:
                        parsed_any = True
                        if ev["subject"]:
                            last_subject = ev["subject"]
                        if ev["time"]:
                            last_time = (ev["time"], ev["timeStart"], ev["timeEnd"])
                        grp = groups_by_id.setdefault(
                            meta["group"],
                            {
                                "id": meta["group"],
                                "group": meta["group"],
                                "course": meta["course"],
                                "major": meta["major"],
                                "events": [],
                            },
                        )
                        if not any(existing["id"] == ev["id"] for existing in grp["events"]):
                            grp["events"].append(ev)
                if not parsed_any:
                    unparsed_rows += 1
                    print(
                        f"[Warn] Unparsed cell sheet={sheet_name!r} row={r} col={c} ({meta['group']}): {cell_str[:80]!r}",
                        file=sys.stderr,
                    )

    groups_list = sorted(groups_by_id.values(), key=lambda g: g["group"])
    for grp in groups_list:
        grp["events"].sort(key=lambda e: (e["date"], e["timeStart"], e["kind"], e["subject"]))

    if unparsed_rows:
        print(f"[Summary] Unparsed non-empty cells: {unparsed_rows}", file=sys.stderr)

    return {
        "version": 1,
        "kind": session_kind,
        "sourceFile": source_file,
        "sourceUrl": source_url,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "academicYear": academic_year,
        "semester": semester,
        "groups": groups_list,
    }


def save_session_database(db: dict, output_file: str) -> None:
    groups = db.get("groups", [])
    events_count = sum(len(g.get("events", [])) for g in groups)
    if not groups or events_count == 0:
        raise ValueError(f"Refusing to save empty session schedule to {output_file}")

    output_path = os.path.abspath(output_file)
    if os.path.exists(output_path):
        existing = None
        try:
            with open(output_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            print(
                f"Warning: Existing {output_file} is unreadable/corrupt ({exc}); overwriting with fresh data.",
                file=sys.stderr,
            )
        if isinstance(existing, dict):
            old_groups = existing.get("groups", [])
            old_events = sum(len(g.get("events", [])) for g in old_groups)
            if old_groups and len(groups) < len(old_groups) * 0.7:
                raise ValueError(f"Session groups shrank suspiciously: {len(old_groups)} -> {len(groups)}")
            if old_events and events_count < old_events * 0.7:
                raise ValueError(f"Session events shrank suspiciously: {old_events} -> {events_count}")
            if {k: v for k, v in existing.items() if k != "updatedAt"} == {
                k: v for k, v in db.items() if k != "updatedAt"
            }:
                db["updatedAt"] = existing.get("updatedAt", db["updatedAt"])
                print(f"✅ Session content identical to existing {output_file}. Preserving updatedAt.")

    atomic_write_json(output_path, db)

    print(f"Success! Saved {len(groups)} groups and {events_count} session events to {output_file}")


def main() -> int:
    exam_url, credit_url = find_latest_session_xlsx_urls(KFU_URL)
    if not exam_url and not credit_url:
        print("Error: No current-year IVMIIT session spreadsheets found.", file=sys.stderr)
        return 1

    if exam_url:
        print(f"Found IVMIIT exams session URL: {exam_url}")
        filename = os.path.basename(exam_url)
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, filename)
            download_file(exam_url, xlsx_path, HEADERS)
            db = parse_ivmiit_session_workbook(xlsx_path, filename, exam_url, session_kind="exams")
            save_session_database(db, OUTPUT_EXAMS_FILE)

    if credit_url:
        print(f"Found IVMIIT credits session URL: {credit_url}")
        filename = os.path.basename(credit_url)
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, filename)
            download_file(credit_url, xlsx_path, HEADERS)
            db = parse_ivmiit_session_workbook(xlsx_path, filename, credit_url, session_kind="credits")
            save_session_database(db, OUTPUT_CREDITS_FILE)
    else:
        print("Info: No current-semester IVMIIT credits .xlsx published yet; skipping credits.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
