import json
import os
import stat
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import requests

from parser_itis import _request_cp1251, parse_itis_cell_html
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

    def test_itis_cell_parses_short_nech_ned_as_odd(self):
        cell_html = """
        <div>
        <span style="font-weight:bold;">Теория систем и системный анализ</span>
        <br><font color="#737373">1311<br>
        <a href="https://portal.kpfu.ru/main_page?p_sub=6087&p_id=200">Учебное здание №14</a><br>
        неч. нед.<br>
        <a href="https://portal.kpfu.ru/main?p_id=101">Еникеева З.А.</a></font><br><br>
        <font color="#737373">Период с 07.09.2026 по 28.12.2026</font>
        </div>
        """
        lessons = parse_itis_cell_html(
            cell_html,
            time_display="10:10-11:40",
            time_start="10:10",
            time_end="11:40",
            sem_start=date(2026, 8, 31),
            max_weeks=18,
            academic_year="2026/2027",
        )
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]["weekType"], "odd")
        self.assertEqual(lessons[0]["teacher"], "Еникеева З.А.")
        self.assertEqual(lessons[0]["room"], "1311")

    def test_itis_request_blocks_ssrf_redirect(self):
        redir = requests.Response()
        redir.status_code = 302
        redir.headers["Location"] = "http://127.0.0.1/internal"
        redir._content = b""
        with patch.object(requests, "get", return_value=redir):
            with self.assertRaises(ValueError):
                _request_cp1251("https://kpfu.ru/subject_schedule_web.schedule_type_study")

    def test_consultation_header_does_not_override_event_location(self):
        for text, distance, room, building in [
            ("Экзамен. Алгебра, ауд. 908 (Крмел. 16А)", False, "908", "Кремл. 16А"),
            ("Экзамен. Алгебра, ауд. (Кремл. 35)", False, "", "Кремл. 35"),
            ("Экзамен. Алгебра", False, "", ""),
            ("Экзамен. Алгебра - дистанционно по ссылке", True, "", ""),
            ("Консультация. Алгебра, ауд. 905 (Кремл. 35)", False, "905", "Кремл. 35"),
            ("Консультация. Алгебра", True, "", ""),
            ("Консультация. Алгебра, ауд. 905 (Кремл. 35) - дистанционно", True, "", ""),
        ]:
            with self.subTest(text=text):
                event = parse_session_entry(
                    "10.00 " + text, group_name="09-562", iso_date="2027-01-09",
                    date_label="9 января", consult_link="https://telemost.360.yandex.ru/j/123",
                )
                self.assertEqual((event["isDistance"], event["room"], event["building"]),
                                 (distance, room, building))
                self.assertNotIn("telemost", event["rawText"])

    def test_ivmiit_session_entry_parses_exam_and_consultation(self):
        exam = parse_session_entry(
            "10.00-13.00 Алгебра и геометрия. Курбангалеев А.А., ауд. 1010 (Кремл.35)",
            group_name="09-641",
            iso_date="2027-01-09",
            date_label="9 января (суббота)",
            consult_link="https://telemost.360.yandex.ru/j/123",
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
        self.assertNotIn("telemost", cons["rawText"].lower())
        self.assertNotIn("123", cons["rawText"])
        self.assertIn("Онлайн", cons["rawText"])

        # Inline VK Call link must also be stripped while keeping online indicator
        inline_call = parse_session_entry(
            "12.00 Зачет. Информатика. Иванов И.И. https://vk.ru/call/join/secretTokenXYZ",
            group_name="09-641",
            iso_date="2026-12-25",
            date_label="25 декабря",
            default_kind="credit",
        )
        self.assertIsNotNone(inline_call)
        self.assertTrue(inline_call["isDistance"])
        self.assertNotIn("vk.ru/call", inline_call["rawText"].lower())
        self.assertNotIn("secretTokenXYZ", inline_call["rawText"])
        self.assertIn("Онлайн", inline_call["rawText"])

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
            self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o644)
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
