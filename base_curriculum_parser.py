import sys
import os
import re
import json
import time
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

try:
    import requests
    from requests.adapters import HTTPAdapter
except ImportError:
    requests = None
    HTTPAdapter = None

BASE_URL = "https://shelly.kpfu.ru/e-ksu/study_plan_for_web"
DEFAULT_MAX_WORKERS = int(os.environ.get("CURRICULUM_MAX_WORKERS", "6"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

_TAG_RE = re.compile(r"<[^>]+>")
_NON_DIGIT_RE = re.compile(r"[^\d]")
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.DOTALL | re.IGNORECASE)
_TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.DOTALL | re.IGNORECASE)
_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.DOTALL | re.IGNORECASE)
_COURSE_RE = re.compile(r"(\d+)\s*курс", re.IGNORECASE)
_SEMESTER_RE = re.compile(r"(\d+)\s*семестр", re.IGNORECASE)

_thread_local = threading.local()

def _get_session():
    if requests is None:
        return None
    # Respect unittest.mock patches on requests.get / requests.post directly
    if (
        getattr(getattr(requests, "get", None), "__module__", "") != "requests.api"
        or getattr(getattr(requests, "post", None), "__module__", "") != "requests.api"
    ):
        return None
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(HEADERS)
        if HTTPAdapter is not None:
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
        _thread_local.session = sess
    return sess

def fetch_url(url, post_data=None, retries=3, backoff=1.5):
    sess = _get_session()
    for attempt in range(retries):
        try:
            if sess is not None:
                if post_data is not None:
                    resp = sess.post(url, data=post_data, timeout=(20, 30))
                else:
                    resp = sess.get(url, timeout=(20, 30))
                resp.raise_for_status()
                resp.encoding = "windows-1251"
                html = resp.text
            elif requests:
                if post_data is not None:
                    resp = requests.post(url, data=post_data, headers=HEADERS, timeout=(20, 30))
                else:
                    resp = requests.get(url, headers=HEADERS, timeout=(20, 30))
                resp.raise_for_status()
                resp.encoding = "windows-1251"
                html = resp.text
            else:
                import urllib.request
                import urllib.parse
                if post_data is not None:
                    encoded_data = urllib.parse.urlencode(post_data).encode("windows-1251")
                    req = urllib.request.Request(
                        url,
                        data=encoded_data,
                        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"}
                    )
                else:
                    req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=25) as resp:
                    raw = resp.read()
                    html = raw.decode("windows-1251", errors="replace")
            if not html.strip():
                raise ValueError("Empty response")
            return html
        except Exception as e:
            if attempt == retries - 1:
                print(f"    [Error] Request failed for {url} after {retries} attempts: {e}", file=sys.stderr)
                raise ConnectionError(f"Request failed for {url} after {retries} attempts") from e
            time.sleep(backoff * (attempt + 1))
    return None

def clean_html(text):
    return _TAG_RE.sub('', text).replace('&nbsp;', ' ').strip()

def to_int(val):
    try:
        clean = _NON_DIGIT_RE.sub('', str(val))
        return int(clean) if clean else 0
    except (ValueError, TypeError):
        return 0

def parse_specialities(faculty_id):
    url = f"{BASE_URL}?p_faculty={faculty_id}"
    html = fetch_url(url)
    if not html:
        return []

    m = re.search(r'<select\b[^>]*name=[\"\']?p_speciality[\"\']?[^>]*>(.*?)</select>', html, re.DOTALL | re.I)
    if not m:
        return []

    specialities = []
    options = re.findall(r'<option\b[^>]*value=[\"\']?(\d+)[\"\']?[^>]*>(.*?)</option>', m.group(1), re.DOTALL | re.I)
    for spec_id, raw_label in options:
        label = clean_html(raw_label)
        match = re.match(r'^([\d\.]+)\s+(.*?)(?:\s*\((.*?)\))?$', label)
        if match:
            code = match.group(1).strip()
            name = match.group(2).strip()
            degree_type = match.group(3).strip() if match.group(3) else ""
        else:
            code = ""
            name = label
            degree_type = ""

        degree = "бакалавриат"
        deg_low = (degree_type + " " + name).lower()
        if "магистр" in deg_low or (code and code.split('.')[1] == '04'):
            degree = "магистратура"
        elif "специал" in deg_low or (code and code.split('.')[1] == '05'):
            degree = "специалитет"
        elif "аспирант" in deg_low or (code and code.split('.')[1] == '06'):
            degree = "аспирантура"
        elif code and code.split('.')[1] == '03':
            degree = "бакалавриат"

        specialities.append({
            "id": spec_id,
            "code": code,
            "name": name,
            "rawLabel": label,
            "degree": degree
        })

    return specialities

def parse_plans_for_speciality(faculty_id, spec_id):
    url = f"{BASE_URL}?p_faculty={faculty_id}&p_speciality={spec_id}"
    html = fetch_url(url)
    if not html:
        return []

    m = re.search(r'<select\b[^>]*name=[\"\']p_sp[\"\'][^>]*>(.*?)</select>', html, re.DOTALL | re.I)
    if not m:
        return []

    plans = []
    options = re.findall(r'<option\b[^>]*value=[\"\']?(\d+)[\"\']?[^>]*>(.*?)</option>', m.group(1), re.DOTALL | re.I)
    for plan_id, raw_label in options:
        label = clean_html(raw_label)
        year_match = re.search(r'(\d{4})г?', label)
        year = int(year_match.group(1)) if year_match else None

        form = "очное"
        if "заочн" in label.lower():
            form = "заочное" if "очно-заочн" not in label.lower() else "очно-заочное"

        profile_match = re.search(r'\((.*?)\)', label)
        profile = profile_match.group(1).strip() if profile_match else ""

        plans.append({
            "id": plan_id,
            "name": label,
            "profile": profile,
            "year": year,
            "form": form
        })

    return plans

def parse_study_plan_tables(faculty_id, spec_id, plan_id):
    post_data = {
        "p_faculty": str(faculty_id),
        "p_portal": "",
        "p_speciality": str(spec_id),
        "p_sp": str(plan_id),
        "p_course": "0"
    }
    html = fetch_url(BASE_URL, post_data=post_data)
    if not html:
        return []

    clean_markup = _SCRIPT_RE.sub('', html)
    tables = _TABLE_RE.findall(clean_markup)
    if len(tables) <= 1:
        return []

    course_tables = tables[1:]
    disciplines_by_code = {}

    for course_idx, table_html in enumerate(course_tables, 1):
        rows = _TR_RE.findall(table_html)
        if len(rows) < 3:
            continue

        r0 = [clean_html(c) for c in _CELL_RE.findall(rows[0])]
        course_num = course_idx
        for c in r0:
            cm = _COURSE_RE.search(c)
            if cm:
                course_num = int(cm.group(1))

        r1 = [clean_html(c) for c in _CELL_RE.findall(rows[1])]
        semesters = []
        for c in r1:
            sem_m = _SEMESTER_RE.search(c)
            if sem_m:
                semesters.append(int(sem_m.group(1)))

        current_section = "Дисциплины (модули)"

        for row in rows[3:]:
            cells = [clean_html(c) for c in _CELL_RE.findall(row)]
            if len(cells) < 2:
                continue

            code = cells[0].strip()
            name = cells[1].strip()

            if not code:
                if name:
                    current_section = name
                continue

            total_hours = to_int(cells[2]) if len(cells) > 2 else 0
            aud_hours = to_int(cells[3]) if len(cells) > 3 else 0
            aud_lec = to_int(cells[4]) if len(cells) > 4 else 0
            aud_prac = to_int(cells[5]) if len(cells) > 5 else 0
            aud_lab = to_int(cells[6]) if len(cells) > 6 else 0
            self_study = to_int(cells[7]) if len(cells) > 7 else 0
            control_hours = to_int(cells[8]) if len(cells) > 8 else 0

            sem_list = []
            for s_idx, sem_num in enumerate(semesters):
                base_col = 9 + s_idx * 5
                if base_col + 4 < len(cells):
                    lec = to_int(cells[base_col])
                    prac = to_int(cells[base_col + 1])
                    lab = to_int(cells[base_col + 2])
                    exam = cells[base_col + 3].strip() == '+'
                    credit = cells[base_col + 4].strip() == '+'

                    if lec > 0 or prac > 0 or lab > 0 or exam or credit:
                        sem_list.append({
                            "course": course_num,
                            "semester": sem_num,
                            "lectures": lec,
                            "practices": prac,
                            "labs": lab,
                            "exam": exam,
                            "credit": credit
                        })

            if code not in disciplines_by_code:
                disciplines_by_code[code] = {
                    "code": code,
                    "name": name,
                    "section": current_section,
                    "totalHours": total_hours,
                    "auditoryHours": aud_hours,
                    "lectures": aud_lec,
                    "practices": aud_prac,
                    "labs": aud_lab,
                    "selfStudy": self_study,
                    "controlHours": control_hours,
                    "semesters": sem_list,
                    "childDisciplines": []
                }
            else:
                existing_sems = {s["semester"] for s in disciplines_by_code[code]["semesters"]}
                for s in sem_list:
                    if s["semester"] not in existing_sems:
                        disciplines_by_code[code]["semesters"].append(s)

    all_codes = set(disciplines_by_code.keys())
    top_level = []

    # Resolve strictly 2-level hierarchy (Rule 4): every child attaches to its top-most
    # existing ancestor block so no 3-level nesting violates isBlock=false on children.
    for code, disc in disciplines_by_code.items():
        parts = code.split('.')
        parent_code = None
        for i in range(1, len(parts)):
            cand = '.'.join(parts[:i])
            if cand in all_codes:
                parent_code = cand
                break

        disc["parentCode"] = parent_code
        if parent_code is not None:
            disc["isBlock"] = False
            disc["childDisciplines"] = []
            disciplines_by_code[parent_code]["childDisciplines"].append(disc)
            disciplines_by_code[parent_code]["isBlock"] = True
        else:
            top_level.append(disc)

    for disc in disciplines_by_code.values():
        if "isBlock" not in disc:
            disc["isBlock"] = False
        if disc["semesters"]:
            disc["semesters"].sort(key=lambda x: (x["course"], x["semester"]))
        if disc["childDisciplines"]:
            disc["childDisciplines"].sort(key=lambda x: x["code"])

    top_level.sort(key=lambda x: x["code"])
    return top_level


def _numeric_id_key(raw_id):
    text = str(raw_id)
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


def run_curriculum_crawler(faculty_id, faculty_name, output_filename, max_workers=None):
    start_time = time.time()
    workers = max(1, int(max_workers or DEFAULT_MAX_WORKERS))
    print(f"=== Starting KFU Curriculum Parser for faculty {faculty_id} ({faculty_name}) [workers={workers}] ===")
    specialities = parse_specialities(faculty_id)
    specialities.sort(key=lambda s: (s.get("code", ""), _numeric_id_key(s.get("id", ""))))
    print(f"Found {len(specialities)} specialities for faculty {faculty_id} ({faculty_name})")

    # Reuse one worker pool across Phase 1 & Phase 2 so each worker keeps its TLS session open.
    plan_tasks = []
    parsed_plans = []
    failed_plans = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if specialities:
            plans_by_spec = list(
                pool.map(lambda s: parse_plans_for_speciality(faculty_id, s["id"]), specialities)
            )
            for s_idx, (spec, plans) in enumerate(zip(specialities, plans_by_spec), 1):
                plans_sorted = sorted(plans, key=lambda p: _numeric_id_key(p.get("id", "")))
                print(f"[{s_idx}/{len(specialities)}] {spec['code']} {spec['name']} ({len(plans_sorted)} plans)")
                for plan in plans_sorted:
                    plan_tasks.append((spec, plan))

        total_plans_discovered = len(plan_tasks)
        print(f"\nDiscovered {total_plans_discovered} total study plans. Fetching tables concurrently...")

        if plan_tasks:
            def _fetch_plan_task(task):
                spec, plan = task
                disciplines = parse_study_plan_tables(faculty_id, spec["id"], plan["id"])
                return spec, plan, disciplines

            fetched_results = list(pool.map(_fetch_plan_task, plan_tasks))
        else:
            fetched_results = []

    if fetched_results:
        for spec, plan, disciplines in fetched_results:
            spec_id = spec["id"]
            spec_code = spec["code"]
            spec_name = spec["name"]
            degree = spec["degree"]
            plan_id = plan["id"]
            plan_name = plan["name"]
            profile = plan["profile"]
            year = plan["year"]
            form = plan["form"]

            print(f"  -> Plan {plan_id} ({spec_code}): {plan_name} ...", end="", flush=True)

            if not disciplines:
                print(" [No table data]")
                failed_plans.append(f"{spec_id}/{plan_id}")
                continue

            max_course = 1
            for d in disciplines:
                for s in d.get("semesters", []):
                    if s.get("course", 1) > max_course:
                        max_course = s.get("course", 1)
                for c in d.get("childDisciplines", []):
                    for s in c.get("semesters", []):
                        if s.get("course", 1) > max_course:
                            max_course = s.get("course", 1)

            block_count = sum(1 for d in disciplines if d.get("isBlock"))
            child_count = sum(len(d.get("childDisciplines", [])) for d in disciplines if d.get("isBlock"))
            print(f" [OK: {len(disciplines)} top items ({block_count} blocks, {child_count} children), {max_course} courses]")

            parsed_plans.append({
                "id": plan_id,
                "name": plan_name,
                "profile": profile,
                "year": year,
                "form": form,
                "specialityId": spec_id,
                "specialityCode": spec_code,
                "specialityName": spec_name,
                "degree": degree,
                "totalCourses": max_course,
                "topLevelCount": len(disciplines),
                "disciplines": disciplines
            })

    parsed_plans.sort(
        key=lambda p: (
            p.get("specialityCode", ""),
            _numeric_id_key(p.get("specialityId", "")),
            _numeric_id_key(p.get("id", "")),
        )
    )

    if failed_plans:
        raise ValueError(f"Failed to parse {len(failed_plans)} of {total_plans_discovered} discovered plans: {', '.join(failed_plans)}; previous output was preserved")

    result_data = {
        "version": 1,
        "facultyId": faculty_id,
        "faculty": faculty_name,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "specialitiesCount": len(specialities),
        "plansCount": len(parsed_plans),
        "plans": parsed_plans
    }

    if not parsed_plans:
        raise ValueError(f"Curriculum {output_filename} is empty; previous output was preserved")

    output_path = os.fspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), output_filename))
    if os.path.exists(output_path):
        try:
            with open(output_path, "r", encoding="utf-8") as existing_f:
                existing_data = json.load(existing_f)
            old_plans = existing_data.get("plans", [])
            if old_plans and len(parsed_plans) < len(old_plans) * 0.7:
                raise ValueError(f"Curriculum shrank suspiciously: plans {len(old_plans)} -> {len(parsed_plans)}")
            if existing_data.get("plans") == parsed_plans:
                result_data["updatedAt"] = existing_data.get("updatedAt", result_data["updatedAt"])
                print(f"✅ Curriculum content is identical to existing {output_filename}. Preserving updatedAt.")
        except Exception as e:
            if isinstance(e, ValueError):
                raise
            print(f"Warning: Failed to compare curriculum {output_filename}: {e}")

    directory = os.path.dirname(os.path.abspath(output_path))
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
            temporary_path = stream.name
            json.dump(result_data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)

    elapsed = time.time() - start_time
    file_size_kb = os.path.getsize(output_path) / 1024
    print(f"\n=== Successfully saved {len(parsed_plans)} study plans to {output_filename} ({file_size_kb:.1f} KB) in {elapsed:.1f}s ===")
