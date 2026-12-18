"""Institute of Physics exam & credit session parser (kpfu.ru/physics/raspisanie-zanyatij).

Explicitly excludes 'sroki' (session period tables), GIA/VKR, practice schedules, and retakes.
Uses the shared C++20/OCR `native_pdf_bridge` to publish `sessions_physics.json` and `credits_physics.json`.
"""

from __future__ import annotations

import os
import re
import sys
from urllib.parse import urljoin

from base_parser import HEADERS, compute_semester_meta, compute_semester_string, safe_http_get, validate_kfu_url
from native_pdf_bridge import merge_session_databases, parse_pdf_session_bytes
from session_parser_ivmiit import save_session_database

PHYSICS_PAGE_URL = "https://kpfu.ru/physics/raspisanie-zanyatij"
OUTPUT_EXAMS_FILE = "sessions_physics.json"
OUTPUT_CREDITS_FILE = "credits_physics.json"

EXCLUDE_KEYWORDS = (
    "sroki",
    "сроки",
    "gia",
    "гиа",
    "vkr",
    "вкр",
    "гэk",
    "гэк",
    "praktik",
    "практик",
    "poryadok",
    "порядок",
    "peresdach",
    "пересдач",
    "komiss",
    "комисс",
)


def _fetch_html(url: str, attempts: int = 5) -> str:
    safe_url = validate_kfu_url(url)
    raw, _ = safe_http_get(safe_url, headers=HEADERS, timeout=(20, 30), retries=attempts)
    html = raw.decode("windows-1251", errors="replace")
    if "charset=utf-8" in html[:2048].lower():
        html = raw.decode("utf-8", errors="replace")
    return html


def _date_revision_score(filename: str, sem_num: int = 1) -> tuple[int, int, int]:
    """Extract DD.MM revision suffix like '_15.12_' or '_16.12.pdf' with semester-aware ordering."""
    m = re.search(r"[_.\-](\d{1,2})\.(\d{2})(?:[_.\-]|$)", filename)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            # In winter session (sem 1), Jan/Feb revisions are newer than Nov/Dec revisions.
            if sem_num == 1:
                year_ord = 2 if month <= 7 else 1
            else:
                year_ord = 1
            return (year_ord, month, day)
    return (0, 0, 0)


def _revision_group_key(filename: str) -> str:
    """Normalize a filename by stripping DD.MM revision suffixes so old/new revisions collapse."""
    stem = re.sub(r"\.pdf$", "", filename.lower())
    stem = re.sub(r"[_.\-]\d{1,2}\.\d{2}(?=[_.\-]|$)", "", stem)
    return re.sub(r"[_.\-]+", "_", stem).strip("_")


def _matches_academic_year(fname: str, y1: str, y2: str, sem_num: int) -> bool:
    """Reject stale academic-year PDFs (e.g. '2025_2026' must never match target '2026/2027')."""
    pair_matches = re.findall(r"(20\d{2})[_.\-/](20\d{2}|\d{2})(?!\d)", fname)
    if pair_matches:
        for py1, py2 in pair_matches:
            if py1 == y1 and (py2 == y2 or py2 == y2[-2:]):
                return True
        return False
    single_years = re.findall(r"(?<!\d)(20\d{2})(?!\d)", fname)
    if single_years:
        if sem_num == 1:
            return any(y in (y1, y2) for y in single_years)
        return y2 in single_years
    return True


def _pick_latest_revisions(
    main_items: list[tuple[tuple[int, int, int], str]],
    extra_items: list[tuple[str, tuple[int, int, int], str]],
) -> list[str]:
    selected: list[str] = []
    if main_items:
        main_items.sort(key=lambda item: item[0], reverse=True)
        selected.append(main_items[0][1])
    best_extra: dict[str, tuple[tuple[int, int, int], str]] = {}
    extra_order: list[str] = []
    for key, score, url in extra_items:
        if key not in best_extra:
            extra_order.append(key)
            best_extra[key] = (score, url)
        elif score > best_extra[key][0]:
            best_extra[key] = (score, url)
    for key in extra_order:
        selected.append(best_extra[key][1])
    return selected


def discover_physics_session_pdfs(page_url: str = PHYSICS_PAGE_URL) -> tuple[list[str], list[str]]:
    """Return (exam_pdf_urls, credit_pdf_urls) for the current semester, picking only latest revisions."""
    html = _fetch_html(page_url)
    meta = compute_semester_meta()
    y1, y2 = meta["academicYear"].split("/")
    sem_num = meta["semesterNumber"]

    links = re.findall(r'<a[^>]+href=["\']([^"\']+\.pdf)["\'][^>]*>(.*?)</a>', html, re.S | re.I)
    main_exams: list[tuple[tuple[int, int, int], str]] = []
    extra_exams: list[tuple[str, tuple[int, int, int], str]] = []
    main_credits: list[tuple[tuple[int, int, int], str]] = []
    extra_credits: list[tuple[str, tuple[int, int, int], str]] = []
    seen: set[str] = set()

    for href, raw_label in links:
        full_url = validate_kfu_url(urljoin(page_url, href.strip()), base_url=page_url)
        if full_url in seen:
            continue
        seen.add(full_url)

        fname = os.path.basename(full_url).lower()
        label = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_label)).replace("&nbsp;", " ").strip().lower()
        combined = f"{fname} {label}"

        if any(bad in combined for bad in EXCLUDE_KEYWORDS):
            continue
        if not _matches_academic_year(fname, y1, y2, sem_num):
            continue
        if sem_num == 1 and ("letn" in fname or "летн" in combined):
            continue
        if sem_num == 2 and ("zimn" in fname or "зимн" in combined):
            continue

        rev_score = _date_revision_score(fname, sem_num=sem_num)
        is_group_specific = bool(re.search(r"(?<!\d)\d{3}_\d{3}(?!\d)", fname))

        # Classify strictly by filename first (KFU occasionally mislabels <a> text on Physics page)
        if "zachyot" in fname or "zachet" in fname:
            if is_group_specific:
                extra_credits.append((_revision_group_key(fname), rev_score, full_url))
            else:
                main_credits.append((rev_score, full_url))
        elif "ekzamen" in fname or "exam" in fname:
            if is_group_specific:
                extra_exams.append((_revision_group_key(fname), rev_score, full_url))
            else:
                main_exams.append((rev_score, full_url))

    exam_urls = _pick_latest_revisions(main_exams, extra_exams)
    credit_urls = _pick_latest_revisions(main_credits, extra_credits)
    return exam_urls, credit_urls


def _process_urls(urls: list[str], kind: str, output_file: str, academic_year: str, semester_str: str) -> bool:
    if not urls:
        print(f"Info: No current-semester Physics {kind} PDFs found; skipping.")
        return False
    parsed_dbs: list[dict] = []
    names: list[str] = []
    for url in urls:
        fname = os.path.basename(url)
        print(f"-> Downloading Physics {kind} PDF: {fname} ({url})")
        raw_bytes, _ = safe_http_get(url, headers=HEADERS, timeout=35, retries=4)
        try:
            db = parse_pdf_session_bytes(raw_bytes, session_kind=kind, filename=fname)
            g_cnt = len(db.get("groups", []))
            e_cnt = sum(len(g.get("events", [])) for g in db.get("groups", []))
            print(f"   Parsed {fname}: {g_cnt} groups, {e_cnt} events")
            if g_cnt > 0 and e_cnt > 0:
                parsed_dbs.append(db)
                names.append(fname)
        except Exception as exc:
            print(f"   [Warn] Failed to parse {fname}: {exc}", file=sys.stderr)

    if not parsed_dbs:
        print(f"Error: Could not extract any Physics {kind} events.", file=sys.stderr)
        return False

    merged = merge_session_databases(
        databases=parsed_dbs,
        session_kind=kind,
        source_file=", ".join(names),
        source_url=PHYSICS_PAGE_URL,
        academic_year=academic_year,
        semester=semester_str,
    )
    save_session_database(merged, output_file)
    return True


def main() -> int:
    sem_meta = compute_semester_meta()
    semester_str = compute_semester_string()
    academic_year = sem_meta["academicYear"]

    print(f"Discovering Physics session PDFs from {PHYSICS_PAGE_URL}...")
    exam_urls, credit_urls = discover_physics_session_pdfs(PHYSICS_PAGE_URL)
    print(f"Found {len(exam_urls)} exam PDF(s) and {len(credit_urls)} credit PDF(s).")

    ok_exams = _process_urls(exam_urls, "exams", OUTPUT_EXAMS_FILE, academic_year, semester_str)
    ok_credits = _process_urls(credit_urls, "credits", OUTPUT_CREDITS_FILE, academic_year, semester_str)

    if (exam_urls and not ok_exams) or (credit_urls and not ok_credits):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
