"""Collect all additional faculties served by the same KFU HTML form."""
import html
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import urlencode

from parser_itis import ITIS_WEB_BASE, _request_cp1251, parse_itis_group_html

# Portal IDs are not group prefixes. The two IMO directories overlap in time.
# Journalism (9418) is already covered by the parent directory (9414).
FACULTIES = {
    8172: "IMM", 7: "Chemistry", 3: "Geology", 11731: "Ecology",
    9472: "IUEF", 12124: "IMO", 11650: "IMO", 6984: "IFMK",
    8010: "IPO", 9414: "ISFN", 10905: "Design", 11479: "AI",
}
PREFIXES = {
    "05": "IMM", "07": "Chemistry", "03": "Geology", "02": "Ecology",
    "14": "IUEF", "04": "IMO", "10": "IFMK", "17": "IPO",
    "13": "ISFN", "12": "Design", "100": "Design", "16": "AI",
}


def institute(code):
    return PREFIXES.get(code.partition("-")[0].partition(".")[0])


def options(page):
    select = re.search(r'<select\b[^>]*name="p_group"[^>]*>(.*?)</select>', page, re.I | re.S)
    if not select:
        raise ValueError("Missing group list")
    return {key: html.unescape(title).strip() for key, title in re.findall(
        r'<option\b[^>]*value="(\d+)"[^>]*>([^<\n]+)', select[1], re.I
    )}


def directory(faculty, year, semester, fetch):
    query = dict(p_faculty=faculty, p_study_year=year, p_semester=semester)
    url = ITIS_WEB_BASE + "?" + urlencode(query)
    groups = options(fetch(url))
    if not groups:
        raise ValueError(f"No group options for faculty {faculty}")
    masters = options(fetch(url + "&p_qualification_type=2"))
    for key, title in groups.items():
        match = re.fullmatch(r"(.+?)\s+\((\d+ курс)-[^)]+\)", title)
        if not match or institute(match[1]) != FACULTIES[faculty]:
            raise ValueError(f"Unexpected group in faculty {faculty}: {key} {title!r}")
        code, course = match.groups()
        if key in masters:
            course += " (магистратура)"
        yield key, dict(group=code, course=course, major="", faculty=faculty)


def collect(meta, fetch=_request_cp1251):
    year = meta["academicYear"].split("/")[0]
    semester = meta["semesterNumber"]
    start, end = (date.fromisoformat(meta[k]) for k in ("startDate", "endDate"))
    roster = {}
    for faculty in FACULTIES:
        for key, info in directory(faculty, year, semester, fetch):
            if key in roster and roster[key]["group"] != info["group"]:
                raise ValueError(f"Conflicting group ID {key}")
            roster.setdefault(key, info)

    def load(key):
        info = roster[key]
        query = dict(p_faculty=info["faculty"], p_poisk=1, p_not_top="", p_study_year=year,
                     p_semester=semester, p_group=key, p_sub="", p_portal="")
        page = fetch(ITIS_WEB_BASE + "?" + urlencode(query))
        if not re.search(fr'<option value="{key}"\s+selected\b', page, re.I):
            raise ValueError(f"Unexpected group response for {info['group']}")
        return parse_itis_group_html(info, page, start, meta["academicWeeksCount"],
                                     meta["academicYear"], sem_end=end)

    results = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for group in pool.map(load, roster):
            code = group["group"]
            if not any(day["lessons"] for day in group["days"]):
                print(f"Skipping {code}: no lessons in semester {semester}")
                continue
            if code in results:
                raise ValueError(f"Duplicate portal group {code}")
            results[code] = group
    return list(results.values())


def check_coverage(groups, previous):
    def stats(items):
        counts, lessons = Counter(), Counter()
        for group in items:
            code = group["group"]
            label = "Journalism" if code.startswith("13.3-") else institute(code)
            counts[label] += 1
            lessons[label] += sum(len(day["lessons"]) for day in group["days"])
        return counts, lessons

    counts, lessons = stats(groups)
    old_counts, old_lessons = stats(previous)
    for label in sorted(set(FACULTIES.values()) | {"Journalism"}):
        if (not lessons[label] or counts[label] < old_counts[label] * 0.7
                or lessons[label] < old_lessons[label] * 0.7):
            raise ValueError(f"{label}: groups {old_counts[label]} -> {counts[label]}, "
                             f"lessons {old_lessons[label]} -> {lessons[label]}")
        print(f"{label}: {counts[label]} groups, {lessons[label]} lessons")
