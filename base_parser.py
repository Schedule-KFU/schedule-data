import sys
import os
import re
import io
import json
import time
import zipfile
import tempfile
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import requests
except ImportError:
    requests = None

ALLOWED_KFU_HOSTS = frozenset({"kpfu.ru", "www.kpfu.ru", "shelly.kpfu.ru"})
MAX_DOWNLOAD_BYTES = 30 * 1024 * 1024  # 30 MB hard limit for KFU HTML/XLSX downloads
MAX_XLSX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MB zip-bomb guard


def validate_kfu_url(url, base_url=None):
    """Validate URL against strict KFU HTTPS host allowlist to prevent SSRF."""
    if not url or not isinstance(url, str):
        raise ValueError("Empty URL")
    candidate = urljoin(base_url, url.strip()) if base_url else url.strip()
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_KFU_HOSTS:
        raise ValueError(f"Disallowed host '{host}' in URL: {candidate}")
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"Disallowed URL scheme '{parsed.scheme}' in URL: {candidate}")
    if parsed.username or parsed.password:
        raise ValueError("Credentials in URL are not allowed")
    # Upgrade http:// to https:// on allowlisted KFU hosts to prevent MITM downgrade.
    if parsed.scheme == "http":
        parsed = parsed._replace(scheme="https")
        candidate = urlunparse(parsed)
    return candidate


def safe_http_get(url, headers=None, timeout=35, retries=3, max_bytes=MAX_DOWNLOAD_BYTES, max_redirects=5):
    """Fetch an allowlisted KFU URL with redirect host validation, raise_for_status, backoff, and size cap."""
    req_headers = headers or HEADERS
    last_err = None
    for attempt in range(retries):
        try:
            current_url = validate_kfu_url(url)
            if requests is not None:
                for _ in range(max_redirects + 1):
                    with requests.get(
                        current_url,
                        headers=req_headers,
                        timeout=timeout,
                        allow_redirects=False,
                        stream=True,
                    ) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            loc = resp.headers.get("Location")
                            if not loc:
                                raise ValueError(f"Redirect without Location from {current_url}")
                            current_url = validate_kfu_url(loc, base_url=current_url)
                            continue
                        resp.raise_for_status()
                        chunks = []
                        total = 0
                        for chunk in resp.iter_content(chunk_size=65536):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > max_bytes:
                                raise ValueError(f"Response from {current_url} exceeded {max_bytes} byte limit")
                            chunks.append(chunk)
                        return b"".join(chunks), current_url
                raise ValueError(f"Too many redirects fetching {url}")
            else:
                import urllib.request

                class _NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        return None

                opener = urllib.request.build_opener(_NoRedirect())
                for _ in range(max_redirects + 1):
                    req = urllib.request.Request(current_url, headers=req_headers)
                    try:
                        with opener.open(req, timeout=timeout) as resp:
                            data = resp.read(max_bytes + 1)
                            if len(data) > max_bytes:
                                raise ValueError(f"Response from {current_url} exceeded {max_bytes} byte limit")
                            return data, current_url
                    except urllib.error.HTTPError as http_err:
                        if http_err.code in (301, 302, 303, 307, 308):
                            loc = http_err.headers.get("Location")
                            if not loc:
                                raise
                            current_url = validate_kfu_url(loc, base_url=current_url)
                            continue
                        raise
                raise ValueError(f"Too many redirects fetching {url}")
        except Exception as e:
            last_err = e
            print(f"[Warning] Attempt {attempt+1}/{retries} to fetch {url} failed: {e}", file=sys.stderr)
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_err}")


def validate_xlsx_zip_bounds(raw_bytes, max_uncompressed=MAX_XLSX_UNCOMPRESSED_BYTES):
    """Verify ZIP decompressed size bounds before handing untrusted XLSX bytes to openpyxl."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        total = 0
        for info in zf.infolist():
            total += info.file_size
            if total > max_uncompressed:
                raise ValueError(f"XLSX archive uncompressed size ({total} B) exceeds safety limit ({max_uncompressed} B)")
    return True

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

DAYS_ORDER = [
    ("понедельник", 1),
    ("вторник", 2),
    ("среда", 3),
    ("четверг", 4),
    ("пятница", 5),
    ("суббота", 6)
]

TEACHER_PATTERN = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?\s+[А-ЯЁ]\.(?:\s*[А-ЯЁ]\.?)?"
try:
    KAZAN_TIMEZONE = ZoneInfo("Europe/Kazan")
except ZoneInfoNotFoundError:
    try:
        # IANA installations commonly identify Kazan's time zone as Europe/Moscow.
        KAZAN_TIMEZONE = ZoneInfo("Europe/Moscow")
    except ZoneInfoNotFoundError:
        # Fixed UTC+3 fallback when neither system tzinfo nor tzdata is installed.
        KAZAN_TIMEZONE = timezone(timedelta(hours=3))

def compute_semester_string():
    now = datetime.now(KAZAN_TIMEZONE)
    month = now.month
    year = now.year
    is_autumn = month >= 9 or month <= 1
    sem_num = 1 if is_autumn else 2
    acad_start = year if month >= 9 else year - 1
    acad_end = acad_start + 1
    return f"{sem_num} семестр {acad_start}/{acad_end}"

def compute_semester_meta(ref_date=None):
    now = ref_date or datetime.now(KAZAN_TIMEZONE)
    if now.tzinfo is not None:
        now = now.astimezone(KAZAN_TIMEZONE)
    month = now.month
    year = now.year
    is_autumn = month >= 9 or month <= 1
    sem_num = 1 if is_autumn else 2
    acad_start = year if month >= 9 else year - 1
    acad_end = acad_start + 1

    if is_autumn:
        # Autumn starts week of Sept 1
        sept1 = datetime(acad_start, 9, 1)
        start_monday = sept1 - timedelta(days=sept1.weekday())
        end_date = datetime(acad_end, 1, 25)
    else:
        # Spring starts first Monday of February
        feb1 = datetime(acad_end, 2, 1)
        days_to_monday = (7 - feb1.weekday()) % 7 if feb1.weekday() != 0 else 0
        start_monday = feb1 + timedelta(days=days_to_monday)
        end_date = datetime(acad_end, 6, 30)

    return {
        "semesterNumber": sem_num,
        "academicYear": f"{acad_start}/{acad_end}",
        "startDate": start_monday.strftime("%Y-%m-%d"),
        "endDate": end_date.strftime("%Y-%m-%d"),
        "academicWeeksCount": 18,
        "weekParityRule": "odd_first"
    }

def get_latest_xlsx_url(web_url, headers=HEADERS, exclude_keywords=None, retries=3):
    if exclude_keywords is None:
        exclude_keywords = ["peresdach", "sessii", "zachet", "komissij", "zachislenie", "praktik", "dop"]

    try:
        raw_bytes, final_url = safe_http_get(web_url, headers=headers, timeout=35, retries=retries)
    except Exception as e:
        print(f"[Warning] Failed to fetch schedule index {web_url}: {e}", file=sys.stderr)
        return None

    html = raw_bytes.decode("windows-1251", errors="replace")
    if "charset=utf-8" in html[:2048].lower():
        html = raw_bytes.decode("utf-8", errors="replace")

    pattern = r'href=["\'](https?://kpfu\.ru/portal/docs/[^"\']*?\.xlsx)["\']'
    raw_matches = re.findall(pattern, html, flags=re.IGNORECASE)
    matches = []
    for m in raw_matches:
        try:
            matches.append(validate_kfu_url(m, base_url=final_url))
        except ValueError:
            continue

    for m in matches:
        m_low = m.lower()
        if "raspisanie" in m_low and any(k in m_low for k in ["sem", "семестр", "kurs", "курс", "zanyatij"]):
            if not any(ex in m_low for ex in exclude_keywords):
                return m

    for m in matches:
        m_low = m.lower()
        if "raspisanie" in m_low and not any(ex in m_low for ex in exclude_keywords):
            return m

    for m in matches:
        if "raspisanie" in m.lower():
            return m

    if matches:
        return matches[0]
    return None

def download_file(url, local_path, headers=HEADERS, retries=3):
    try:
        raw_bytes, _ = safe_http_get(url, headers=headers, timeout=35, retries=retries)
        if local_path.lower().endswith(".xlsx"):
            validate_xlsx_zip_bounds(raw_bytes)
        with open(local_path, "wb") as f:
            f.write(raw_bytes)
        return True
    except Exception as e:
        print(f"[Warning] Download failed for {url}: {e}", file=sys.stderr)
        return False

def normalize_teacher_initials(names):
    """Canonicalize paired initials in an extracted teacher or comma-separated list."""
    return re.sub(r'\b([А-ЯЁ])\.\s*([А-ЯЁ])\.?(?=\s*(?:,|$))', r'\1.\2.', names)

def extract_teachers(text):
    return [normalize_teacher_initials(name) for name in re.findall(TEACHER_PATTERN, text)]

def extract_url(text):
    url_match = re.search(r"https?://[^\s,\);]+", text)
    if url_match:
        return url_match.group(0).strip(" .,;")
    elif "edu.kpfu.ru" in text.lower():
        return "https://edu.kpfu.ru"
    return ""

def preserve_lesson_ids(database, previous):
    """Preserve existing lesson IDs across runs based on group, day, time, subject, teacher, room."""
    if not previous or not isinstance(previous, dict):
        return

    def entries(data):
        for group in data.get("groups", []):
            for day in group.get("days", []):
                for lesson in day.get("lessons", []):
                    yield group, day, lesson

    def key(group, day, lesson):
        return (
            group.get("id", group.get("group")),
            day.get("dayIndex"),
            lesson.get("timeStart"),
            lesson.get("timeEnd"),
            lesson.get("subject"),
            normalize_teacher_initials(lesson.get("teacher") or ""),
            lesson.get("room")
        )

    old_ids = defaultdict(deque)
    used = set()
    max_number = 0
    for group, day, lesson in entries(previous):
        identifier = str(lesson.get("id", ""))
        if identifier:
            old_ids[key(group, day, lesson)].append(identifier)
            used.add(identifier)
            match = re.search(r'-(\d+)$', identifier)
            if match:
                max_number = max(max_number, int(match.group(1)))

    for group, day, lesson in entries(database):
        candidates = old_ids[key(group, day, lesson)]
        if candidates:
            lesson["id"] = candidates.popleft()
        else:
            while True:
                max_number += 1
                identifier = f"{group.get('id', group.get('group', 'lesson'))}-{max_number}"
                if identifier not in used:
                    used.add(identifier)
                    lesson["id"] = identifier
                    break

def save_database_with_cache_check(db, output_file):
    output_path = os.fspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), output_file))
    groups = db.get("groups", [])
    lessons = sum(len(d.get("lessons", [])) for g in groups for d in g.get("days", []))
    if not groups or not lessons:
        raise ValueError(f"Schedule {output_file} is empty; previous output was preserved")

    if os.path.exists(output_path):
        try:
            with open(output_path, "r", encoding="utf-8") as existing_f:
                existing_db = json.load(existing_f)

            preserve_lesson_ids(db, existing_db)

            old_groups = existing_db.get("groups", [])
            old_lessons = sum(len(d.get("lessons", [])) for g in old_groups for d in g.get("days", []))
            if old_groups and len(groups) < len(old_groups) * 0.7:
                raise ValueError(f"Schedule shrank suspiciously: groups {len(old_groups)} -> {len(groups)}")
            if old_lessons and lessons < old_lessons * 0.7:
                raise ValueError(f"Schedule shrank suspiciously: lessons {old_lessons} -> {lessons}")

            if {k: v for k, v in existing_db.items() if k != "updatedAt"} == {k: v for k, v in db.items() if k != "updatedAt"}:
                db["updatedAt"] = existing_db.get("updatedAt", db.get("updatedAt"))
                print(f"✅ Schedule content is identical to existing {output_file}. Preserving updatedAt timestamp.")
            else:
                print(f"🔄 Schedule changes detected! Updated timestamp: {db['updatedAt']}")
        except Exception as e:
            if isinstance(e, ValueError):
                raise
            print(f"Warning: Failed to compare with existing {output_file}: {e}")

    directory = os.path.dirname(os.path.abspath(output_path))
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
            temporary_path = stream.name
            json.dump(db, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)

    total_lessons = sum(len(d['lessons']) for g in db['groups'] for d in g['days'])
    print(f"Success! Saved {len(db['groups'])} groups and {total_lessons} lessons to {output_file}")


def is_calendar_year(token: str) -> bool:
    """Return True if token is a 4-digit calendar year (2020..2099) rather than a room number."""
    if not token:
        return False
    stripped = token.strip()
    return len(stripped) == 4 and stripped.isdigit() and 2020 <= int(stripped) <= 2099

