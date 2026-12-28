import concurrent.futures
import html as html_lib
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timezone

import requests
from requests.adapters import HTTPAdapter

from base_parser import (
    ALLOWED_KFU_HOSTS,
    DAYS_ORDER,
    HEADERS,
    compute_semester_meta,
    compute_semester_string,
    is_private_meeting_url,
    safe_http_request,
    sanitize_lesson_url,
    sanitize_meeting_links_in_text,
    save_database_with_cache_check,
    validate_kfu_url,
)

ITIS_WEB_BASE = "https://kpfu.ru/subject_schedule_web.schedule_type_study"
ITIS_FACULTY_ID = "6895"
ITIS_SUB_ID = "21669"
ITIS_SOURCE_URL = f"{ITIS_WEB_BASE}?p_portal=1&P_SUB={ITIS_SUB_ID}&P_FACULTY={ITIS_FACULTY_ID}"
OUTPUT_FILE = "schedule_itis.json"

BUILDING_MAP = {
    "учебное здание №14": "Кремл. 35",
    "культурно-спортивный комплекс уникс": "УНИКС",
}

PERIOD_RE = re.compile(r"Период\s+с\s+(\d{1,2})\.(\d{1,2})\.(\d{4})\s+по\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", re.I)
DATES_LIST_RE = re.compile(r"\(([\d.,\s]+)\)")
DATE_ITEM_RE = re.compile(r"\b(\d{1,2})\.(\d{2})(?:\.(\d{2,4}))?\b")
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
TIME_SLOT_RE = re.compile(r"(\d{1,2})[.:](\d{2})\s*[-–—]\s*(\d{1,2})[.:](\d{2})")
GROUP_OPT_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?-\d+[а-яёa-z]?)\s*(?:\(([^)]*)\))?", re.I)


_thread_local = threading.local()
ITIS_MAX_WORKERS = max(1, int(os.environ.get("ITIS_MAX_WORKERS", "6")))


def _get_session() -> requests.Session | None:
    if (
        getattr(getattr(requests, "get", None), "__module__", "") != "requests.api"
        or getattr(getattr(requests, "post", None), "__module__", "") != "requests.api"
    ):
        return None
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(HEADERS)
        adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _thread_local.session = sess
    return sess


def _request_cp1251(url: str, data: dict | None = None, attempts: int = 3) -> str:
    safe_url = validate_kfu_url(url)
    sess = _get_session()
    raw, _ = safe_http_request(
        safe_url,
        method="POST" if data is not None else "GET",
        data=data,
        headers=HEADERS,
        timeout=(20, 30),
        retries=attempts,
        backoff=1.5,
        allowed_hosts=ALLOWED_KFU_HOSTS,
        upgrade_http=True,
        session=sess,
    )
    return raw.decode("windows-1251", errors="replace")


def fetch_itis_group_options() -> list[dict]:
    """Fetch all ITIS groups from the official KFU schedule web form."""
    page_html = _request_cp1251(ITIS_SOURCE_URL)
    sel_match = re.search(r'<select[^>]*name=["\']p_group["\'][^>]*>(.*?)</select>', page_html, re.S | re.I)
    if not sel_match:
        raise RuntimeError("Could not locate p_group <select> on KFU ITIS schedule page.")

    options = []
    seen_ids = set()
    for val, raw_label in re.findall(r'<option\s+value=["\'](\d+)["\'][^>]*>([^<\n]+)', sel_match.group(1), re.I):
        if val in seen_ids:
            continue
        label = html_lib.unescape(raw_label).strip()
        m = GROUP_OPT_RE.match(label)
        if not m:
            continue
        group_code = m.group(1).strip()
        if not (group_code.startswith("11-") or group_code.startswith("11.")):
            continue
        seen_ids.add(val)

        meta_paren = (m.group(2) or "").strip()
        m_course = re.search(r"(\d)\s*курс", meta_paren, re.I)
        is_master = group_code.startswith("11.")
        if m_course:
            course_num = m_course.group(1)
            course = f"{course_num} курс (магистратура)" if is_master else f"{course_num} курс"
        else:
            course = "1 курс (магистратура)" if is_master else ""
        major = "09.04.04 Программная инженерия" if is_master else "09.03.04 Программная инженерия"

        options.append({
            "option_id": val,
            "group": group_code,
            "course": course,
            "major": major,
        })

    return options


def _week_number_for_date(target: date, sem_start: date, max_weeks: int) -> int | None:
    delta = (target - sem_start).days
    if delta < -6:
        return None
    week = max(1, (delta // 7) + 1)
    return min(week, max_weeks)


def _normalize_building(raw_building: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw_building or "").strip()
    if not cleaned:
        return ""
    return BUILDING_MAP.get(cleaned.lower(), cleaned)


def _detect_lesson_type(subject: str, details_text: str, url: str) -> str:
    combined = f"{subject} {details_text}".lower()
    if re.search(r"\bэор\b", combined):
        return "eor"
    if re.search(r"\bцор\b", combined):
        return "cor"
    if url or any(k in combined for k in ("дистанц", "онлайн", "online", "telemost", "teams", "zoom")):
        return "distance"
    if re.search(r"\bлаб(?:\.|ор|\b)", combined):
        return "lab"
    if re.search(r"\bлек(?:\.|ц|\b)", combined):
        return "lecture"
    if re.search(r"\b(?:пр\.|практ|семинар)", combined):
        return "practice"
    return "other"


def _clean_html_text(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_itis_cell_html(
    cell_html: str,
    time_display: str,
    time_start: str,
    time_end: str,
    sem_start: date,
    max_weeks: int,
    academic_year: str,
    sem_end: date | None = None,
) -> list[dict]:
    """Parse all lesson blocks inside a single day/time <td> cell from KFU web schedule."""
    blocks = re.split(r"(?=<span[^>]*font-weight:bold)", cell_html, flags=re.I)
    lessons = []
    y1, y2 = (int(x) for x in academic_year.split("/"))

    for block in blocks[1:]:
        m_sub = re.search(r"<span[^>]*font-weight:bold[^>]*>(.*?)</span>", block, re.S | re.I)
        if not m_sub:
            continue
        subject = _clean_html_text(m_sub.group(1))
        if not subject:
            continue

        after_span = block[m_sub.end():]
        font_chunks = re.findall(r"<font[^>]*>(.*?)</font>", after_span, re.S | re.I)
        main_chunk = font_chunks[0] if font_chunks else after_span
        period_chunk = " ".join(_clean_html_text(c) for c in font_chunks[1:])

        # Building from portal link p_sub=6087
        building = ""
        m_bld = re.search(r"<a[^>]*p_sub=6087[^>]*>(.*?)</a>", main_chunk, re.S | re.I)
        if m_bld:
            building = _normalize_building(_clean_html_text(m_bld.group(1)))

        # Teacher from portal link main?p_id=... or trailing text
        teachers = [
            _clean_html_text(t)
            for t in re.findall(r"<a[^>]*portal\.kpfu\.ru/main\?p_id=\d+[^>]*>(.*?)</a>", main_chunk, re.S | re.I)
        ]
        teachers = [t for t in teachers if t]

        # Split main_chunk by <br> to extract room, parity, explicit dates, plain-text teacher
        parts = [_clean_html_text(p) for p in re.split(r"<br\s*/?>", main_chunk, flags=re.I)]
        parts = [p for p in parts if p]

        room = ""
        week_type = "all"
        explicit_weeks: list[int] = []
        extra_notes: list[str] = []

        for idx, part in enumerate(parts):
            low = part.lower()
            if building and (part.lower() == building.lower() or BUILDING_MAP.get(low) == building):
                continue
            if any(part == t for t in teachers):
                continue

            if re.search(r"(?<![а-яёa-z])(?:неч(?:[её]т(?:н\w*)?)?\.?\s*нед|н/н\b|н/ч(?:[её]т)?\.?\s*нед)", low):
                week_type = "odd"
                continue
            if re.search(r"(?<![а-яёa-z/])(?:ч[её]т(?:н\w*)?\.?\s*нед|ч/н\b)", low):
                week_type = "even"
                continue

            m_dates = DATES_LIST_RE.search(part)
            if m_dates:
                found_weeks = set()
                for dm in DATE_ITEM_RE.finditer(m_dates.group(1)):
                    d_day = int(dm.group(1))
                    d_mon = int(dm.group(2))
                    if dm.group(3):
                        yr = int(dm.group(3))
                        d_year = 2000 + yr if yr < 100 else yr
                    else:
                        d_year = y2 if d_mon <= 7 else y1
                    try:
                        wn = _week_number_for_date(date(d_year, d_mon, d_day), sem_start, max_weeks)
                        if wn is not None:
                            found_weeks.add(wn)
                    except ValueError:
                        pass
                if found_weeks:
                    explicit_weeks = sorted(found_weeks)
                    continue

            # Room line is typically the first part before building, or starts with "ауд."
            m_aud = re.match(r"^ауд\.?\s*([0-9А-Яа-яA-Za-z/-]+)(.*)$", part, re.I)
            if m_aud and not room:
                room = m_aud.group(1).strip()
                tail = m_aud.group(2).strip(" ()")
                if tail:
                    extra_notes.append(tail)
                continue

            if idx == 0 and not room and len(part) <= 32 and not re.search(r"[А-ЯЁ][а-яё]+\s+[А-ЯЁ]\.", part):
                room = part
                continue

            # Fallback plain-text teacher (without portal link, e.g. "Мохамед М..")
            if not teachers and re.match(r"^[А-ЯЁA-Z][а-яёa-z-]+\s+[А-ЯЁA-Z]\.", part):
                teachers.append(part.rstrip(".") + ".")
                continue

            extra_notes.append(part)

        teacher = ", ".join(dict.fromkeys(teachers))

        # Period -> weekStart / weekEnd
        week_start = 1
        week_end = max_weeks
        m_per = PERIOD_RE.search(period_chunk)
        if sem_end and period_chunk:
            # A single portal date is not a weekly class. Keep January dates
            # beyond the usual 18 teaching weeks distinct from week 18.
            if m_per:
                first = datetime.strptime(".".join(m_per.groups()[:3]), "%d.%m.%Y").date()
                last = datetime.strptime(".".join(m_per.groups()[3:]), "%d.%m.%Y").date()
            else:
                first = last = datetime.strptime(period_chunk, "%d.%m.%Y").date()
            if last < sem_start or first > sem_end:
                continue
            week_start = (max(first, sem_start) - sem_start).days // 7 + 1
            week_end = (min(last, sem_end) - sem_start).days // 7 + 1
            if first == last:
                explicit_weeks = [week_start]
        elif m_per:
            try:
                p_start = date(int(m_per.group(3)), int(m_per.group(2)), int(m_per.group(1)))
                p_end = date(int(m_per.group(6)), int(m_per.group(5)), int(m_per.group(4)))
                ws = _week_number_for_date(p_start, sem_start, max_weeks)
                we = _week_number_for_date(p_end, sem_start, max_weeks)
                if ws is not None:
                    week_start = ws
                if we is not None and we >= week_start:
                    week_end = we
            except ValueError:
                pass

        # Extract any external meeting URL (excluding kpfu portal links), then redact private join URLs
        raw_meeting_url = ""
        for u in URL_RE.findall(after_span):
            if "portal.kpfu.ru" not in u.lower() and "shelly.kpfu.ru" not in u.lower():
                raw_meeting_url = u
                break

        details_joined = " ".join(extra_notes + [period_chunk]).strip()
        lesson_type = _detect_lesson_type(subject, details_joined, raw_meeting_url)
        meeting_url = sanitize_lesson_url(raw_meeting_url)

        raw_parts = [subject]
        if extra_notes:
            raw_parts.append("; ".join(extra_notes))
        if teacher:
            raw_parts.append(teacher)
        if room:
            raw_parts.append(f"ауд. {room}" if not room.lower().startswith("конф") else room)
        if building:
            raw_parts.append(f"({building})")
        if period_chunk:
            raw_parts.append(period_chunk)
        raw_text = sanitize_meeting_links_in_text(" ".join(raw_parts).strip())
        if raw_meeting_url and is_private_meeting_url(raw_meeting_url) and "онлайн" not in raw_text.lower():
            raw_text = f"{raw_text} (Онлайн)"
        subject = sanitize_meeting_links_in_text(subject)

        lesson_obj = {
            "id": "",
            "subject": subject,
            "rawText": raw_text,
            "teacher": teacher,
            "room": room,
            "building": building,
            "type": lesson_type,
            "url": meeting_url,
            "isAdditional": False,
            "weekType": week_type,
            "weekStart": week_start,
            "weekEnd": week_end,
            "time": time_display,
            "timeStart": time_start,
            "timeEnd": time_end,
        }
        if explicit_weeks:
            lesson_obj["weeks"] = explicit_weeks
        lessons.append(lesson_obj)

    return lessons


def parse_itis_group_html(
    group_info: dict,
    page_html: str,
    sem_start: date,
    max_weeks: int,
    academic_year: str,
    sem_end: date | None = None,
) -> dict:
    """Parse one portal group's HTML schedule page into a Rule-4 GroupSchedule dict."""
    tables = re.findall(r"<table[^>]*>.*?</table>", page_html, re.S | re.I)
    days_map: dict[int, list[dict]] = {i: [] for i in range(1, 7)}

    if sem_end and len(tables) < 3:
        raise ValueError(f"Missing schedule table for {group_info['group']}")
    if len(tables) >= 3:
        sched_table = tables[2]
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", sched_table, re.S | re.I)
        for row in rows:
            tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
            if sem_end and len(tds) != 7:
                raise ValueError(f"Unexpected day columns for {group_info['group']}: {len(tds)}")
            if len(tds) < 2:
                continue
            time_raw = _clean_html_text(tds[0])
            m_t = TIME_SLOT_RE.search(time_raw)
            if not m_t:
                if sem_end:
                    raise ValueError(f"Invalid time for {group_info['group']}: {time_raw!r}")
                continue
            time_start = f"{int(m_t.group(1)):02d}:{m_t.group(2)}"
            time_end = f"{int(m_t.group(3)):02d}:{m_t.group(4)}"
            time_display = f"{time_start}-{time_end}"

            for day_idx, td in enumerate(tds[1:7], start=1):
                if "font-weight:bold" not in td.lower():
                    continue
                cell_lessons = parse_itis_cell_html(
                    td, time_display, time_start, time_end, sem_start, max_weeks, academic_year, sem_end
                )
                days_map[day_idx].extend(cell_lessons)

    group_code = group_info["group"]
    days_list = []
    lesson_counter = 1
    for day_idx in range(1, 7):
        day_lessons = days_map[day_idx]
        day_lessons.sort(
            key=lambda l: (
                l["timeStart"],
                l["subject"],
                l["teacher"],
                l["room"],
                l["weekType"],
                l["weekStart"],
                l["weekEnd"],
                l["rawText"],
            )
        )
        for l in day_lessons:
            l["id"] = f"{group_code}-{lesson_counter}"
            lesson_counter += 1
        days_list.append({
            "dayName": DAYS_ORDER[day_idx - 1][0].capitalize(),
            "dayIndex": day_idx,
            "lessons": day_lessons,
        })

    return {
        "id": group_code,
        "group": group_code,
        "course": group_info["course"],
        "major": group_info["major"],
        "days": days_list,
        "shortGroup": group_code,
        "specialization": "",
    }


def _fetch_and_parse_group(
    group_info: dict,
    study_year: str,
    semester_num: str,
    sem_start: date,
    max_weeks: int,
    academic_year: str,
) -> dict:
    payload = {
        "p_sub": ITIS_SUB_ID,
        "p_portal": "1",
        "p_faculty": ITIS_FACULTY_ID,
        "p_poisk": "1",
        "p_not_top": "",
        "p_study_year": study_year,
        "p_semester": semester_num,
        "p_group": group_info["option_id"],
    }
    html = _request_cp1251(ITIS_WEB_BASE, data=payload)
    return parse_itis_group_html(group_info, html, sem_start, max_weeks, academic_year)


def main() -> int:
    sem_meta = compute_semester_meta()
    semester_str = compute_semester_string()
    academic_year = sem_meta["academicYear"]
    study_year = academic_year.split("/")[0]
    semester_num = str(sem_meta["semesterNumber"])
    sem_start = date.fromisoformat(sem_meta["startDate"])
    max_weeks = int(sem_meta.get("academicWeeksCount", 18))

    print(f"Fetching ITIS group list from {ITIS_SOURCE_URL}...")
    group_options = fetch_itis_group_options()
    print(f"Found {len(group_options)} ITIS groups for {semester_str} (p_study_year={study_year}, p_semester={semester_num}).")

    parsed_groups = []
    failed_groups = []

    workers = min(ITIS_MAX_WORKERS, max(1, len(group_options)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                _fetch_and_parse_group,
                opt,
                study_year,
                semester_num,
                sem_start,
                max_weeks,
                academic_year,
            ): opt
            for opt in group_options
        }
        for fut in concurrent.futures.as_completed(futures):
            opt = futures[fut]
            try:
                grp = fut.result()
                total_lessons = sum(len(d["lessons"]) for d in grp["days"])
                if total_lessons > 0:
                    parsed_groups.append(grp)
                else:
                    print(f"[Info] ITIS group {opt['group']} has 0 lessons on KFU portal; skipping.")
            except Exception as exc:
                failed_groups.append((opt["group"], str(exc)))
                print(f"[Error] Failed to fetch ITIS group {opt['group']}: {exc}", file=sys.stderr)

    if failed_groups:
        print(
            f"Error: {len(failed_groups)} ITIS groups failed to download: {failed_groups[:5]}; "
            "preserving previous schedule_itis.json.",
            file=sys.stderr,
        )
        return 1

    parsed_groups.sort(key=lambda g: g["group"])
    if not parsed_groups:
        print("Error: 0 ITIS groups parsed with lessons.", file=sys.stderr)
        return 1

    db = {
        "version": 4,
        "schemaVersion": "1.0",
        "semester": semester_str,
        "semesterMeta": sem_meta,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sourceUrl": ITIS_SOURCE_URL,
        "groups": parsed_groups,
    }
    save_database_with_cache_check(db, OUTPUT_FILE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
