"""IFMiB exam & credit session parser (kpfu.ru/biology-medicine/uchebnyj-process/raspisanie-zachjotov-i-ekzamenov).

Collects current-semester exam & credit PDFs (Higher School of Medicine + Higher School of Biology,
excluding retakes / commissions / additional sessions) and parses them via `native_pdf_bridge`
into `sessions_ifmib.json` and `credits_ifmib.json`.
"""

from __future__ import annotations

import os
import re
import sys
import time
from urllib.parse import parse_qs, urljoin, urlparse

import requests

from base_parser import HEADERS, compute_semester_meta, compute_semester_string, safe_http_get, validate_kfu_url
from native_pdf_bridge import merge_session_databases, parse_pdf_session_bytes
from session_parser_ivmiit import save_session_database

IFMIB_SESSION_URL = "https://kpfu.ru/biology-medicine/uchebnyj-process/raspisanie-zachjotov-i-ekzamenov"
OUTPUT_EXAMS_FILE = "sessions_ifmib.json"
OUTPUT_CREDITS_FILE = "credits_ifmib.json"

EXCLUDE_KEYWORDS = (
    "dop.",
    "дополнительн",
    "komiss",
    "комисс",
    "peresdach",
    "пересдач",
    "sroki",
    "сроки",
    "perenosa",
    "переноса",
)


def _fetch_html(url: str, attempts: int = 5) -> str:
    safe_url = validate_kfu_url(url)
    sess = requests.Session()
    sess.headers.update(HEADERS)
    last_err = None
    for attempt in range(attempts):
        try:
            resp = sess.get(safe_url, timeout=(20, 30))
            resp.raise_for_status()
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = "windows-1251"
            return resp.text
        except Exception as exc:
            last_err = exc
            if attempt < attempts - 1:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {safe_url} after {attempts} attempts: {last_err}")


def _extract_filename(url: str) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "p_file" in qs and qs["p_file"]:
        return os.path.basename(qs["p_file"][0])
    return os.path.basename(parsed.path) or "ifmib_session.pdf"


def discover_ifmib_session_pdfs(page_url: str = IFMIB_SESSION_URL) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (exam_items, credit_items) where each item is (filename, url)."""
    html = _fetch_html(page_url)
    meta = compute_semester_meta()
    y1, y2 = meta["academicYear"].split("/")
    short_pair = f"{y1}_{y2[-2:]}"
    full_pair = f"{y1}_{y2}"
    sem_num = meta["semesterNumber"]

    links = re.findall(r'<a[^>]+href=["\']([^"\']+\.pdf[^"\']*)["\'][^>]*>(.*?)</a>', html, re.S | re.I)
    exam_items: list[tuple[str, str]] = []
    credit_items: list[tuple[str, str]] = []
    seen: set[str] = set()

    for href, raw_label in links:
        full_url = validate_kfu_url(urljoin(page_url, href.strip()), base_url=page_url)
        if full_url in seen:
            continue
        seen.add(full_url)

        fname = _extract_filename(full_url)
        fname_low = fname.lower()
        label = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_label)).replace("&nbsp;", " ").strip()
        low = f"{fname_low} {label.lower()}"

        if any(bad in low for bad in EXCLUDE_KEYWORDS):
            continue
        # Must match current academic year (e.g. 2026_27, 2026_2027, 2026/27)
        if not any(tok in low for tok in (full_pair, short_pair, f"{y1}/{y2[-2:]}", f"{y1}/{y2}")):
            continue
        if sem_num == 1 and any(k in low for k in ("2.sem", "2 семестр", "leto", "летн")):
            continue
        if sem_num == 2 and any(k in low for k in ("1.sem", "1 семестр", "zima", "зимн")):
            continue

        if any(k in fname_low for k in ("zachet", "zachyot")) or "зачёт" in label.lower() or "зачет" in label.lower():
            credit_items.append((fname, full_url))
        elif any(k in fname_low for k in ("ekzamen", "exam")) or "экзамен" in label.lower():
            exam_items.append((fname, full_url))

    return exam_items, credit_items


def _process_items(items: list[tuple[str, str]], kind: str, output_file: str, academic_year: str, semester_str: str) -> bool:
    if not items:
        print(f"Info: No current-semester IFMiB {kind} PDFs found; skipping.")
        return False
    parsed_dbs: list[dict] = []
    names: list[str] = []
    for fname, url in items:
        print(f"-> Downloading IFMiB {kind} PDF: {fname}")
        try:
            raw_bytes, _ = safe_http_get(url, headers=HEADERS, timeout=35, retries=4)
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
        print(f"Error: Could not extract any IFMiB {kind} events from {len(items)} PDF(s).", file=sys.stderr)
        return False

    merged = merge_session_databases(
        databases=parsed_dbs,
        session_kind=kind,
        source_file=", ".join(names),
        source_url=IFMIB_SESSION_URL,
        academic_year=academic_year,
        semester=semester_str,
    )
    save_session_database(merged, output_file)
    return True


def main() -> int:
    sem_meta = compute_semester_meta()
    semester_str = compute_semester_string()
    academic_year = sem_meta["academicYear"]

    print(f"Discovering IFMiB session PDFs from {IFMIB_SESSION_URL}...")
    exam_items, credit_items = discover_ifmib_session_pdfs(IFMIB_SESSION_URL)
    print(f"Found {len(exam_items)} exam PDF(s) and {len(credit_items)} credit PDF(s).")

    ok_exams = _process_items(exam_items, "exams", OUTPUT_EXAMS_FILE, academic_year, semester_str)
    ok_credits = _process_items(credit_items, "credits", OUTPUT_CREDITS_FILE, academic_year, semester_str)

    if (exam_items and not ok_exams) or (credit_items and not ok_credits):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
