import json
from pathlib import Path
import unittest

from base_parser import is_calendar_year, validate_kfu_url
from session_jobs import PORTAL, outputs

ROOT = Path(__file__).resolve().parents[1]
VALID_LESSON_TYPES = {"lecture", "practice", "lab", "distance", "eor", "cor", "other"}
SCHEDULE_FILES = [
    "schedule.json",
    "schedule_physics.json",
    "schedule_ifmib.json",
    "schedule_itis.json",
    "schedule_combined.json",
]
SESSION_FILES = [
    "sessions_ivmiit.json",
    *(name for slug in PORTAL for name in outputs(slug)),
]
OPTIONAL_SESSION_FILES = [
    "credits_ivmiit.json",
    "sessions_physics.json",
    "credits_physics.json",
    "sessions_ifmib.json",
    "credits_ifmib.json",
    "sessions_itis.json",
]
VALID_SESSION_EVENT_KINDS = {"exam", "consultation", "credit", "diff_credit"}
CURRICULUM_FILES = [
    "curriculum_ivmiit.json",
    "curriculum_physics.json",
    "curriculum_ifmib.json",
    "curriculum_itis.json",
]


class SchemaAndSafeguardsTests(unittest.TestCase):
    def test_is_calendar_year_filters_years_without_blocking_rooms(self):
        for year in ("2024", "2026", "2029", "2035", "2099"):
            self.assertTrue(is_calendar_year(year))
        for room in ("101", "1008", "1309", "2026А", "16А", "210", ""):
            self.assertFalse(is_calendar_year(room))

    def test_validate_kfu_url_blocks_ssrf_hosts(self):
        self.assertEqual(
            validate_kfu_url("https://kpfu.ru/computing-technology/raspisanie"),
            "https://kpfu.ru/computing-technology/raspisanie",
        )
        self.assertEqual(
            validate_kfu_url("https://shelly.kpfu.ru/e-ksu/docs/file.xlsx"),
            "https://shelly.kpfu.ru/e-ksu/docs/file.xlsx",
        )
        for bad_url in (
            "http://127.0.0.1:8000/secret",
            "http://169.254.169.254/latest/meta-data/",
            "https://evil.example/kpfu.ru/file.xlsx",
            "https://kpfu.ru.evil.example/file.xlsx",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_url}"):
                validate_kfu_url(bad_url)

    def test_published_schedule_files_conform_to_rule_4(self):
        for filename in SCHEDULE_FILES:
            path = ROOT / filename
            self.assertTrue(path.exists(), f"Missing published file: {filename}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data.get("groups"), list)
            self.assertGreater(len(data["groups"]), 0, f"Empty groups in {filename}")

            total_lessons = 0
            for group in data["groups"]:
                self.assertIsInstance(group.get("group"), str)
                self.assertTrue(group["group"].strip())
                self.assertIsInstance(group.get("days"), list)
                for day in group["days"]:
                    self.assertIsInstance(day.get("dayName"), str)
                    self.assertTrue(day["dayName"].strip())
                    self.assertIsInstance(day.get("dayIndex"), int)
                    self.assertIsInstance(day.get("lessons"), list)
                    for lesson in day["lessons"]:
                        total_lessons += 1
                        self.assertIn(
                            lesson.get("type"),
                            VALID_LESSON_TYPES,
                            f"Invalid lesson type {lesson.get('type')} in {filename}",
                        )
                        self.assertIsInstance(lesson.get("subject"), str)
                        self.assertIsInstance(lesson.get("timeStart"), str)
                        self.assertIsInstance(lesson.get("timeEnd"), str)
            self.assertGreater(total_lessons, 0, f"Zero lessons in {filename}")

    def test_published_curriculum_files_conform_to_rule_4(self):
        for filename in CURRICULUM_FILES:
            path = ROOT / filename
            self.assertTrue(path.exists(), f"Missing curriculum file: {filename}")
            data = json.loads(path.read_text(encoding="utf-8"))
            plans = data.get("plans", [])
            self.assertGreater(len(plans), 0, f"Empty plans in {filename}")

            checked_disciplines = 0

            def validate_node(node, expected_parent):
                nonlocal checked_disciplines
                checked_disciplines += 1
                self.assertIsInstance(node.get("isBlock"), bool)
                self.assertEqual(node.get("parentCode"), expected_parent)
                self.assertIsInstance(node.get("childDisciplines"), list)
                self.assertIsInstance(node.get("semesters"), list)
                if node["isBlock"]:
                    for child in node["childDisciplines"]:
                        validate_node(child, node.get("code"))
                else:
                    self.assertEqual(node["childDisciplines"], [])
                for sem in node["semesters"]:
                    self.assertIsInstance(sem.get("exam"), bool)
                    self.assertIsInstance(sem.get("credit"), bool)

            for plan in plans:
                for disc in plan.get("disciplines", []):
                    validate_node(disc, None)
            self.assertGreater(checked_disciplines, 0, f"No disciplines in {filename}")

    def test_published_session_files_conform_to_client_contract(self):
        files_to_check = list(SESSION_FILES) + [
            fn for fn in OPTIONAL_SESSION_FILES if (ROOT / fn).exists()
        ]
        for filename in files_to_check:
            path = ROOT / filename
            self.assertTrue(path.exists(), f"Missing session file: {filename}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data.get("version"), 1)
            self.assertIn(data.get("kind"), {"exams", "credits"})
            self.assertIsInstance(data.get("groups"), list)
            self.assertGreater(len(data["groups"]), 0)
            total_events = 0
            for grp in data["groups"]:
                self.assertIsInstance(grp.get("group"), str)
                self.assertTrue(grp["group"].strip())
                self.assertIsInstance(grp.get("events"), list)
                for ev in grp["events"]:
                    total_events += 1
                    self.assertIn(ev.get("kind"), VALID_SESSION_EVENT_KINDS)
                    self.assertRegex(ev.get("date", ""), r"^\d{4}-\d{2}-\d{2}$")
                    self.assertIsInstance(ev.get("subject"), str)
                    self.assertTrue(ev["subject"].strip())
                    self.assertIsInstance(ev.get("isDistance"), bool)
            self.assertGreater(total_events, 0)


if __name__ == "__main__":
    unittest.main()
