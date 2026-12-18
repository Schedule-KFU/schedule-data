import sys
import os
import re
import io
import json
import time
import socket
import zipfile
import tempfile
import ipaddress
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

# Private / live video-call URL host/path patterns that must never be published
# into public JSON files (preserves public LMS links like edu.kpfu.ru).
_PRIVATE_MEETING_HOST_RE = re.compile(
    r"(?:^|\.)(?:telemost(?:\.\d+)?\.yandex\.(?:ru|net|com)|"
    r"meet\.google\.com|"
    r"zoom\.us|"
    r"mts-link\.ru)$",
    re.IGNORECASE,
)
_PRIVATE_MEETING_TEXT_PATTERNS = (
    # Standard URLs for Telemost, VK Calls, Google Meet, Zoom, MS Teams, MTS Link
    re.compile(
        r"https?://[^\s,;\)\"'<>]*"
        r"(?:telemost(?:\.\d+)?\.yandex\.[a-z]+|"
        r"vk\.(?:com|ru|me)/call|"
        r"meet\.google\.com|"
        r"(?:[a-z0-9-]+\.)?zoom\.us/[jws]|"
        r"teams\.microsoft\.com/l/meetup-join|"
        r"teams\.live\.com/meet|"
        r"(?:[a-z0-9-]+\.)?mts-link\.ru)"
        r"[^\s,;\)\"'<>]*",
        re.IGNORECASE,
    ),
    # OCR-mangled variants (missing slash or spaces inside URL / join token, e.g. from scanned ITIS PDFs)
    re.compile(
        r"https?:/{1,2}(?:[a-z0-9.-]*?)?"
        r"(?:telemost(?:\.\d+)?\.yand\s*ex(?:\.r\s*u|\.r\s*w|https?://[^\s]*)?|"
        r"(?:my|kpfu)\.mts-\s*link\.ru|"
        r"vk\.(?:com|ru|me)/call)"
        r"(?:(?:\s*/|\s+)(?:[jws]|join|stream-\s*new|[A-Za-z0-9_/-]{4,}))*",
        re.IGNORECASE,
    ),
)


def is_private_meeting_url(url: str) -> bool:
    """Return True if URL is a direct join link for a private video call."""
    if not url or not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if _PRIVATE_MEETING_HOST_RE.search(host):
        if host.endswith("zoom.us"):
            return path.startswith(("/j/", "/w/", "/s/")) or path in ("/j", "/w", "/s")
        return True
    if host in ("vk.com", "www.vk.com", "vk.ru", "www.vk.ru", "vk.me", "www.vk.me"):
        return path.startswith("/call")
    if host in ("teams.microsoft.com", "teams.live.com"):
        return "/l/meetup-join" in path or path.startswith("/meet")
    # Catch OCR-garbled strings that failed urlparse host extraction
    low = raw.lower()
    if any(tok in low for tok in ("telemost", "mts-link", "mts- link", "vk.ru/call", "vk.com/call", "meetup-join")):
        return True
    return False


def sanitize_lesson_url(url: str) -> str:
    """Drop private video-call join URLs while preserving public LMS URLs like edu.kpfu.ru."""
    if not url:
        return ""
    return "" if is_private_meeting_url(url) else url


def sanitize_meeting_links_in_text(text: str, replacement: str = "Онлайн") -> str:
    """Redact live private video-call join links from text while preserving an online indicator."""
    if not text or not isinstance(text, str):
        return text or ""
    cleaned = text
    redacted = False
    for pat in _PRIVATE_MEETING_TEXT_PATTERNS:
        if pat.search(cleaned):
            redacted = True
            cleaned = pat.sub(" ", cleaned)
    if not redacted:
        return text

    # Clean up now-empty wrappers like "()" or dangling "Ссылка на встречу:"
    cleaned = re.sub(r"\(\s*\)", " ", cleaned)
    cleaned = re.sub(r"\bссылка\s+на\s+встречу\s*:?\s*", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\s*\n\s*", "\n", cleaned).strip(" ,;:")
    if replacement and replacement.lower() not in cleaned.lower():
        cleaned = f"{cleaned} ({replacement})" if cleaned else replacement
    return cleaned


def _is_disallowed_ip(ip_obj) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def _host_matches_allowlist(host: str, allowed_hosts, allowed_host_suffixes) -> bool:
    if host in allowed_hosts:
        return True
    for suffix in allowed_host_suffixes:
        s = suffix.lower().lstrip(".")
        if host == s or host.endswith("." + s):
            return True
    return False


def _verify_host_ips(host: str) -> None:
    """Reject IP literals and, when DNS resolves, reject private/loopback/link-local targets."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"Direct IP literal host '{host}' is not allowed")

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        # Offline environments or mocked unit tests may not have DNS; host allowlist still holds.
        return

    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            continue
        if _is_disallowed_ip(ip_obj):
            raise ValueError(f"Host '{host}' resolved to disallowed IP address {ip_obj}")


def validate_url(
    url,
    allowed_hosts=ALLOWED_KFU_HOSTS,
    allowed_host_suffixes=(),
    base_url=None,
    upgrade_http=True,
):
    """Validate URL against an explicit HTTPS host allowlist and reject private/loopback IPs."""
    if not url or not isinstance(url, str):
        raise ValueError("Empty URL")
    candidate = urljoin(base_url, url.strip()) if base_url else url.strip()
    parsed = urlparse(candidate)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"Disallowed URL scheme '{parsed.scheme}' in URL: {candidate}")
    if parsed.scheme == "http" and not upgrade_http:
        raise ValueError(f"Insecure HTTP scheme is not allowed for URL: {candidate}")
    if parsed.username or parsed.password:
        raise ValueError("Credentials in URL are not allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError(f"Missing host in URL: {candidate}")
    _verify_host_ips(host)
    if not _host_matches_allowlist(host, allowed_hosts, allowed_host_suffixes):
        raise ValueError(f"Disallowed host '{host}' in URL: {candidate}")
    # Upgrade http:// to https:// on allowlisted hosts when permitted to prevent MITM downgrade.
    if parsed.scheme == "http":
        parsed = parsed._replace(scheme="https")
        candidate = urlunparse(parsed)
    return candidate


def validate_kfu_url(url, base_url=None):
    """Validate URL against strict KFU HTTPS host allowlist to prevent SSRF."""
    return validate_url(
        url,
        allowed_hosts=ALLOWED_KFU_HOSTS,
        allowed_host_suffixes=(),
        base_url=base_url,
        upgrade_http=True,
    )


def _requests_is_mocked() -> bool:
    if requests is None:
        return False
    return (
        getattr(getattr(requests, "get", None), "__module__", "") != "requests.api"
        or getattr(getattr(requests, "post", None), "__module__", "") != "requests.api"
        or getattr(getattr(requests, "request", None), "__module__", "") != "requests.api"
    )


def safe_http_request(
    url,
    method="GET",
    data=None,
    params=None,
    headers=None,
    timeout=35,
    retries=3,
    backoff=2.0,
    max_bytes=MAX_DOWNLOAD_BYTES,
    max_redirects=5,
    allowed_hosts=ALLOWED_KFU_HOSTS,
    allowed_host_suffixes=(),
    upgrade_http=True,
    session=None,
):
    """Fetch an allowlisted URL with allow_redirects=False, per-hop SSRF validation, retries, and size cap."""
    req_headers = headers or HEADERS
    # Validate initial URL up front so SSRF violations fail immediately as ValueError without retries.
    initial_url = validate_url(
        url,
        allowed_hosts=allowed_hosts,
        allowed_host_suffixes=allowed_host_suffixes,
        upgrade_http=upgrade_http,
    )

    last_err = None
    for attempt in range(retries):
        try:
            current_url = initial_url
            current_method = method.upper()
            current_data = data
            current_params = params

            if requests is not None:
                use_session = session if (session is not None and not _requests_is_mocked()) else None
                for _ in range(max_redirects + 1):
                    kwargs = {
                        "timeout": timeout,
                        "allow_redirects": False,
                        "stream": True,
                    }
                    if use_session is None:
                        kwargs["headers"] = req_headers
                    if current_params is not None:
                        kwargs["params"] = current_params
                    if current_method == "POST":
                        kwargs["data"] = current_data
                        call = use_session.post if use_session is not None else requests.post
                    else:
                        call = use_session.get if use_session is not None else requests.get

                    resp = call(current_url, **kwargs)
                    try:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            loc = resp.headers.get("Location")
                            if not loc:
                                raise ValueError(f"Redirect without Location from {current_url}")
                            current_url = validate_url(
                                loc,
                                allowed_hosts=allowed_hosts,
                                allowed_host_suffixes=allowed_host_suffixes,
                                base_url=current_url,
                                upgrade_http=upgrade_http,
                            )
                            current_params = None
                            if resp.status_code == 303 or (resp.status_code in (301, 302) and current_method == "POST"):
                                current_method = "GET"
                                current_data = None
                            continue
                        resp.raise_for_status()
                        if getattr(resp, "raw", None) is None:
                            body = resp.content
                            if len(body) > max_bytes:
                                raise ValueError(f"Response from {current_url} exceeded {max_bytes} byte limit")
                            return body, current_url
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
                    finally:
                        if getattr(resp, "raw", None) is not None:
                            resp.close()
                raise ValueError(f"Too many redirects fetching {url}")
            else:
                import urllib.request
                import urllib.parse

                class _NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        return None

                opener = urllib.request.build_opener(_NoRedirect())
                for _ in range(max_redirects + 1):
                    target = current_url
                    if current_params:
                        qs = urllib.parse.urlencode(current_params)
                        sep = "&" if "?" in target else "?"
                        target = f"{target}{sep}{qs}"
                    if current_method == "POST" and current_data is not None:
                        if isinstance(current_data, dict):
                            encoded_data = urllib.parse.urlencode(current_data).encode("windows-1251")
                        elif isinstance(current_data, str):
                            encoded_data = current_data.encode("utf-8")
                        else:
                            encoded_data = current_data
                        req = urllib.request.Request(
                            target,
                            data=encoded_data,
                            headers={**req_headers, "Content-Type": "application/x-www-form-urlencoded"},
                        )
                    else:
                        req = urllib.request.Request(target, headers=req_headers)
                    try:
                        req_timeout = timeout[1] if isinstance(timeout, tuple) else timeout
                        with opener.open(req, timeout=req_timeout) as resp:
                            body = resp.read(max_bytes + 1)
                            if len(body) > max_bytes:
                                raise ValueError(f"Response from {current_url} exceeded {max_bytes} byte limit")
                            return body, current_url
                    except urllib.error.HTTPError as http_err:
                        if http_err.code in (301, 302, 303, 307, 308):
                            loc = http_err.headers.get("Location")
                            if not loc:
                                raise ValueError(f"Redirect without Location from {current_url}")
                            current_url = validate_url(
                                loc,
                                allowed_hosts=allowed_hosts,
                                allowed_host_suffixes=allowed_host_suffixes,
                                base_url=current_url,
                                upgrade_http=upgrade_http,
                            )
                            current_params = None
                            if http_err.code == 303 or (http_err.code in (301, 302) and current_method == "POST"):
                                current_method = "GET"
                                current_data = None
                            continue
                        raise
                raise ValueError(f"Too many redirects fetching {url}")
        except ValueError:
            # SSRF / redirect policy / size-cap errors must fail loudly immediately, not retry.
            raise
        except Exception as e:
            last_err = e
            print(f"[Warning] Attempt {attempt+1}/{retries} to fetch {url} failed: {e}", file=sys.stderr)
            if attempt < retries - 1:
                time.sleep(backoff * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_err}") from last_err


def safe_http_get(
    url,
    headers=None,
    timeout=35,
    retries=3,
    max_bytes=MAX_DOWNLOAD_BYTES,
    max_redirects=5,
    allowed_hosts=ALLOWED_KFU_HOSTS,
    allowed_host_suffixes=(),
    upgrade_http=True,
    params=None,
    session=None,
):
    """Fetch an allowlisted URL with redirect host validation, raise_for_status, backoff, and size cap."""
    return safe_http_request(
        url,
        method="GET",
        params=params,
        headers=headers,
        timeout=timeout,
        retries=retries,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        allowed_hosts=allowed_hosts,
        allowed_host_suffixes=allowed_host_suffixes,
        upgrade_http=upgrade_http,
        session=session,
    )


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

def compute_semester_string(ref_date=None):
    meta = compute_semester_meta(ref_date)
    return f"{meta['semesterNumber']} семестр {meta['academicYear']}"

def compute_semester_meta(ref_date=None):
    now = ref_date or datetime.now(KAZAN_TIMEZONE)
    if now.tzinfo is not None:
        now = now.astimezone(KAZAN_TIMEZONE)
    month = now.month
    year = now.year
    # August schedules belong to the upcoming autumn semester (1 семестр year/(year+1)).
    is_autumn = month >= 8 or month <= 1
    sem_num = 1 if is_autumn else 2
    acad_start = year if month >= 8 else year - 1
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
        return sanitize_lesson_url(url_match.group(0).strip(" .,;"))
    elif "edu.kpfu.ru" in text.lower():
        return "https://edu.kpfu.ru"
    return ""


def atomic_write_json(output_path, data):
    """Write formatted UTF-8 JSON atomically with world-readable 0644 permissions."""
    output_path = os.fspath(output_path)
    directory = os.path.dirname(os.path.abspath(output_path))
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
            temporary_path = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary_path, 0o644)
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)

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

    atomic_write_json(output_path, db)

    total_lessons = sum(len(d['lessons']) for g in db['groups'] for d in g['days'])
    print(f"Success! Saved {len(db['groups'])} groups and {total_lessons} lessons to {output_file}")


def is_calendar_year(token: str) -> bool:
    """Return True if token is a 4-digit calendar year (2020..2099) rather than a room number."""
    if not token:
        return False
    stripped = token.strip()
    return len(stripped) == 4 and stripped.isdigit() and 2020 <= int(stripped) <= 2099

