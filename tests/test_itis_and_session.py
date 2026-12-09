import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from parser_itis import parse_itis_cell_html
from session_parser_ivmiit import parse_session_entry, save_session_database


class ItisAndSessionParserTests(unittest.TestCase):
    def test_itis_cell_parses_room_building_parity_and_explicit_dates(self):
        cell_html = """
        <div>
        <span style="font-weight:bold;">Русский язык и культура речи</span>
        <br><font color="#737373">Конференц-зал<br>
        <a href="https://portal.kpfu.ru/main_page?p_sub=6087&p_id=2">Учебное здание №02</a><br>
        (2.09, 23.09, 14.10)<br>
        <a href="https://portal.kpfu.ru/main?p_id=28044">Галиулина И.Р.</a></font><br><br>
        <font color="#737373">Период с 02.09.2026 по 30.12.2026</font>
        <span style="font-weight:bold;">Базы данных</span>
        <br><font color="#737373">1509<br>
        <a href="https://portal.kpfu.ru/main_page?p_sub=6087&p_id=200">Учебное здание №14</a><br>
        чет. нед.<br>
        <a href="https://portal.kpfu.ru/main?p_id=100">Багаутдинова Н.Г.</a></font><br><br>
        <font color="#737373">Период с 07.09.2026 по 28.12.2026</font>
        </div>
        """
        lessons = parse_itis_cell_html(
            cell_html,
            time_display="08:30-10:00",
            time_start="08:30",
            time_end="10:00",
            sem_start=date(2026, 8, 31),
            max_weeks=18,
            academic_year="2026/2027",
        )
        self.assertEqual(len(lessons), 2)
        self.assertEqual(lessons[0]["subject"], "Русский язык и культура речи")
        self.assertEqual(lessons[0]["room"], "Конференц-зал")
        self.assertEqual(lessons[0]["teacher"], "Галиулина И.Р.")
        self.assertEqual(lessons[0]["weeks"], [1, 4, 7])
        self.assertEqual(lessons[1]["building"], "Кремл. 35")
        self.assertEqual(lessons[1]["room"], "1509")
        self.assertEqual(lessons[1]["weekType"], "even")

    def test_ivmiit_session_entry_parses_exam_and_consultation(self):
        exam = parse_session_entry(
            "10.00-13.00 Алгебра и геометрия. Курбангалеев А.А., ауд. 1010 (Кремл.35)",
            group_name="09-641",
            iso_date="2027-01-09",
            date_label="9 января (суббота)",
        )
        self.assertIsNotNone(exam)
        self.assertEqual(exam["kind"], "exam")
        self.assertEqual(exam["timeStart"], "10:00")
        self.assertEqual(exam["timeEnd"], "13:00")
        self.assertEqual(exam["subject"], "Алгебра и геометрия")
        self.assertEqual(exam["teacher"], "Курбангалеев А.А.")
        self.assertEqual(exam["room"], "1010")
        self.assertEqual(exam["building"], "Кремл. 35")
        self.assertFalse(exam["isDistance"])

        cons = parse_session_entry(
            "10.00 Консультация. Алгебра и геометрия. Курбангалеев А.А. - дистанционно по ссылке",
            group_name="09-641",
            iso_date="2027-01-08",
            date_label="8 января (пятница)",
            consult_link="https://telemost.360.yandex.ru/j/123",
        )
        self.assertIsNotNone(cons)
        self.assertEqual(cons["kind"], "consultation")
        self.assertTrue(cons["isDistance"])
        self.assertIn("https://telemost.360.yandex.ru/j/123", cons["rawText"])

    def test_save_session_database_sanity_gate_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sessions.json"
            db = {
                "version": 1,
                "kind": "exams",
                "sourceFile": "test.xlsx",
                "sourceUrl": "https://kpfu.ru/test.xlsx",
                "updatedAt": "2026-12-09T00:00:00Z",
                "academicYear": "2026/2027",
                "semester": "1 семестр 2026/2027",
                "groups": [
                    {"id": f"09-{i}", "group": f"09-{i}", "course": "1 курс", "major": "", "events": [{"id": f"e{i}"}]}
                    for i in range(10)
                ],
            }
            save_session_database(db, str(out))
            first_bytes = out.read_bytes()

            # Identical content with newer updatedAt must be byte-identical
            save_session_database({**db, "updatedAt": "2026-12-10T00:00:00Z"}, str(out))
            self.assertEqual(out.read_bytes(), first_bytes)

            # Drop >30% must raise ValueError and preserve existing file
            shrunk = {**db, "groups": db["groups"][:2]}
            with self.assertRaises(ValueError):
                save_session_database(shrunk, str(out))
            self.assertEqual(out.read_bytes(), first_bytes)


if __name__ == "__main__":
    unittest.main()
