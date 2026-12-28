import unittest
from unittest.mock import Mock
from datetime import date

import parser_portal as portal
from parser_itis import parse_itis_cell_html


class PortalTests(unittest.TestCase):
    def test_group_suffix_and_master_are_preserved(self):
        page = '<select name="p_group"><option value="42">17.1-617/2 (1 курс-очное)</option></select>'
        entries = list(portal.directory(8010, "2026", 1, lambda _: page))
        self.assertEqual(entries[0][1]["group"], "17.1-617/2")
        self.assertEqual(entries[0][1]["course"], "1 курс (магистратура)")
        self.assertEqual(entries[0][1]["major"], "")

    def test_reject_malformed_or_wrong_faculty(self):
        for page in ["", '<select name="p_group"><option value="42">09-601 (1 курс-очное)</option></select>']:
            with self.assertRaises(ValueError):
                list(portal.directory(7, "2026", 1, lambda _: page))

    def test_missing_faculty_aborts(self):
        with self.assertRaises(ValueError):
            portal.check_coverage([], [])

    def test_timeout_propagates(self):
        with self.assertRaises(TimeoutError):
            portal.collect(dict(academicYear="2026/2027", semesterNumber=1,
                                startDate="2026-08-31", endDate="2027-01-25"),
                           Mock(side_effect=TimeoutError))

    def test_semester_and_one_time_dates(self):
        def cell(period):
            return f'<span style="font-weight:bold">Химия</span><font>205</font><font>{period}</font>'
        lessons = parse_itis_cell_html(
            cell("12.10.2026") + cell("11.01.2027") + cell("Период с 01.03.2027 по 24.05.2027"),
            "08:30-10:00", "08:30", "10:00", date(2026, 8, 31), 18, "2026/2027", date(2027, 1, 25)
        )
        self.assertEqual([lesson["weeks"] for lesson in lessons], [[7], [20]])
