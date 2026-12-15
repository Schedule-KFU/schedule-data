"""ITIS exam session parser (PDFs hosted on Yandex Disk linked from kpfu.ru/itis/obuchenie-v-itis).

Uses official Yandex Disk public metadata API (cloud-api.yandex.net) + shared C++20/OCR
`native_pdf_bridge` to parse scanned & text exam schedules into `sessions_itis.json`.
"""

from __future__ import annotations

import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse

import requests

from base_parser import HEADERS, compute_semester_meta, compute_semester_string, validate_kfu_url
from native_pdf_bridge import merge_session_databases, parse_pdf_session_bytes
from session_parser_ivmiit import save_session_database

ITIS_PAGE_URL = "https://kpfu.ru/itis/obuchenie-v-itis"
YANDEX_PUBLIC_API = "https://cloud-api.yandex.net/v1/disk/public/resources"
ALLOWED_YANDEX_HOSTS = frozenset({"disk.yandex.ru", "disk.360.yandex.ru", "yadi.sk"})
OUTPUT_EXAMS_FILE = "sessions_itis.json"
MAX_PDF_BYTES = 35 * 1024 * 1024


def _fetch_kfu_html(url: str, attempts: int = 5) -> str:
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


def discover_itis_exam_links(page_url: str = ITIS_PAGE_URL) -> list[tuple[str, str]]:
    """Return list of (label, yandex_public_url) for current-semester ITIS exam schedules."""
    html = _fetch_kfu_html(page_url)
    meta = compute_semester_meta()
    y1, y2 = meta["academicYear"].split("/")
    sem_num = meta["semesterNumber"]

    links = re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.S | re.I)
    results: list[tuple[str, str]] = []
    seen: set[str] = set()
    for href, raw_label in links:
        label = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_label)).replace("&nbsp;", " ").strip()
        full_url = urljoin(page_url, href.strip())
        host = (urlparse(full_url).hostname or "").lower()
        if host not in ALLOWED_YANDEX_HOSTS:
            continue
        low = label.lower()
        if not any(k in low for k in ("расписание экзамен", "экзаменов")):
            continue
        if any(bad in low for bad in ("пересдач", "комисс", "перечень")):
            continue
        # Match current academic year if present in label
        if re.search(r"20\d{2}", low) and (y1 not in low and y2 not in low):
            continue
        if sem_num == 1 and ("2 семестр" in low or "летн" in low):
            continue
        if sem_num == 2 and ("1 семестр" in low or "зимн" in low):
            continue
        if full_url not in seen:
            seen.add(full_url)
            results.append((label, full_url))
    return results


def _resolve_yandex_pdfs(public_url: str, attempts: int = 3) -> list[tuple[str, str]]:
    """Resolve a public Yandex Disk file or folder link into [(filename, download_url)]."""
    last_err = None
    data = None
    for attempt in range(attempts):
        try:
            resp = requests.get(
                YANDEX_PUBLIC_API,
                params={"public_key": public_url, "limit": 50},
                headers=HEADERS,
                timeout=(15, 25),
            )
            resp.raise_for_status()
            data = resp.json()
            break
        except Exception as exc:
            last_err = exc
            if attempt < attempts - 1:
                time.sleep(1.5 * (attempt + 1))
    if data is None:
        raise RuntimeError(f"Failed to query Yandex Disk API for {public_url}: {last_err}")

    files: list[tuple[str, str]] = []
    if data.get("type") == "file":
        name = str(data.get("name") or "itis_exams.pdf")
        dl = str(data.get("file") or "")
        if dl and name.lower().endswith(".pdf"):
            files.append((name, dl))
    elif data.get("type") == "dir":
        for item in data.get("_embedded", {}).get("items", []):
            if item.get("type") == "file":
                name = str(item.get("name") or "")
                dl = str(item.get("file") or "")
                if dl and name.lower().endswith(".pdf"):
                    files.append((name, dl))
    return files


def _download_bytes(url: str, attempts: int = 3) -> bytes:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host.endswith(".yandex.net") or host.endswith(".yandex.ru") or host in ALLOWED_YANDEX_HOSTS):
        raise ValueError(f"Unexpected Yandex download host: {host}")
    last_err = None
    for attempt in range(attempts):
        try:
            with requests.get(url, headers=HEADERS, timeout=(15, 35), stream=True) as resp:
                resp.raise_for_status()
                chunks = []
                total = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_PDF_BYTES:
                        raise ValueError(f"PDF exceeded {MAX_PDF_BYTES} byte limit")
                    chunks.append(chunk)
                return b"".join(chunks)
        except Exception as exc:
            last_err = exc
            if attempt < attempts - 1:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to download {url}: {last_err}")


def main() -> int:
    sem_meta = compute_semester_meta()
    semester_str = compute_semester_string()
    academic_year = sem_meta["academicYear"]

    print(f"Discovering ITIS exam session links from {ITIS_PAGE_URL}...")
    links = discover_itis_exam_links(ITIS_PAGE_URL)
    print(f"Found {len(links)} ITIS exam link(s) for {semester_str}.")
    if not links:
        print("Info: No current-semester ITIS exam links published yet; preserving existing JSON.")
        return 0

    parsed_dbs: list[dict] = []
    source_names: list[str] = []
    for label, pub_url in links:
        print(f"-> Resolving: {label} ({pub_url})")
        pdfs = _resolve_yandex_pdfs(pub_url)
        if not pdfs:
            print("   [Info] Folder/link currently has no PDF files; skipping.")
            continue
        for fname, dl_url in pdfs:
            print(f"   Downloading {fname}...")
            pdf_bytes = _download_bytes(dl_url)
            try:
                db = parse_pdf_session_bytes(pdf_bytes, session_kind="exams", filename=fname)
                g_cnt = len(db.get("groups", []))
                e_cnt = sum(len(g.get("events", [])) for g in db.get("groups", []))
                print(f"   Parsed {fname}: {g_cnt} groups, {e_cnt} events")
                if g_cnt > 0 and e_cnt > 0:
                    parsed_dbs.append(db)
                    source_names.append(fname)
            except Exception as exc:
                print(f"   [Warn] Failed to parse {fname}: {exc}", file=sys.stderr)

    if not parsed_dbs:
        print("Error: Could not extract any ITIS exam events from discovered PDFs.", file=sys.stderr)
        return 1

    merged = merge_session_databases(
        databases=parsed_dbs,
        session_kind="exams",
        source_file=", ".join(source_names),
        source_url=ITIS_PAGE_URL,
        academic_year=academic_year,
        semester=semester_str,
    )
    save_session_database(merged, OUTPUT_EXAMS_FILE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
