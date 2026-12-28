import argparse
import parser_portal
import json
from datetime import datetime, timezone
from pathlib import Path
from base_parser import atomic_write_json, compute_semester_meta

INSTITUTES = [
    ("schedule.json", "IVMIIT"),
    ("schedule_physics.json", "Physics"),
    ("schedule_ifmib.json", "IFMiB"),
    ("schedule_itis.json", "ITIS"),
]

def merge_schedules(*, refresh_portal=False):
    base_dir = Path(__file__).parent
    combined_path = base_dir / "schedule_combined.json"

    all_groups = []
    stats = []
    semester = None

    for file_name, label in INSTITUTES:
        path = base_dir / file_name
        if not path.exists():
            raise FileNotFoundError(f"Required {label} schedule not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        groups = data.get("groups", [])
        lessons = sum(len(day.get("lessons", [])) for group in groups for day in group.get("days", []))
        if not groups or not lessons:
            raise ValueError(f"{label} schedule contains no groups or lessons: {path}")
        source_semester = data.get("semester")
        if not source_semester or (semester and source_semester != semester):
            raise ValueError(f"Missing or inconsistent semester in {path}: {source_semester!r}")
        semester = source_semester
        all_groups.extend(groups)
        stats.append(f"{len(groups)} {label}")

    if not all_groups:
        print("Error: No groups found from any institute.", file=sys.stderr)
        raise ValueError("No groups found from any institute")

    # Partial updates reuse the last successful portal batch for this semester.
    existing_data = {}
    if combined_path.exists():
        with combined_path.open(encoding="utf-8") as stream:
            existing_data = json.load(stream)
    old_groups = existing_data.get("groups", [])
    previous = [g for g in old_groups if parser_portal.institute(g["group"])]
    meta = compute_semester_meta()
    if refresh_portal:
        current = f"{meta['semesterNumber']} семестр {meta['academicYear']}"
        if semester != current:
            raise ValueError(f"Portal semester {current} does not match {semester}")
        portal = parser_portal.collect(meta)
        parser_portal.check_coverage(portal, previous)
    else:
        if previous and existing_data.get("semester") != semester:
            raise ValueError("Run --refresh-portal to switch semesters")
        portal = previous
    if portal:
        overlap = {g["id"] for g in all_groups} & {g["id"] for g in portal}
        if overlap:
            raise ValueError(f"Conflicting group IDs: {sorted(overlap)}")
        all_groups.extend(portal)
        stats.append(f"{len(portal)} portal")

    # Sort groups by group display name
    all_groups.sort(key=lambda g: g.get("group", ""))

    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    combined_data = {
        "version": 4,
        "schemaVersion": "1.0",
        "semester": semester,
        "semesterMeta": meta,
        "updatedAt": iso_now,
        "sourceUrl": "https://kpfu.ru",
        "groups": all_groups
    }

    if existing_data:
        old_lessons = sum(len(day.get("lessons", [])) for group in old_groups for day in group.get("days", []))
        new_lessons = sum(len(day.get("lessons", [])) for group in all_groups for day in group.get("days", []))
        if len(all_groups) < len(old_groups) * 0.7 or new_lessons < old_lessons * 0.7:
            raise ValueError(f"Combined schedule shrank: groups {len(old_groups)} -> {len(all_groups)}, lessons {old_lessons} -> {new_lessons}")
        if {k: v for k, v in existing_data.items() if k != "updatedAt"} == {k: v for k, v in combined_data.items() if k != "updatedAt"}:
            combined_data["updatedAt"] = existing_data.get("updatedAt", iso_now)

    atomic_write_json(combined_path, combined_data)

    print(f"✅ Saved schedule_combined.json: {len(all_groups)} groups ({' + '.join(stats)})")
    return True

if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--refresh-portal", action="store_true")
    merge_schedules(refresh_portal=cli.parse_args().refresh_portal)

