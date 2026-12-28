import unittest
from datetime import date

from portal_session_engineering import engineering_events
from portal_session_journalism import journalism_events
from portal_session_tables import parse_day, parse_document
from session_parser_portal import SOURCES, databases, group_index
from curriculum_parser_portal import FACULTIES


class PortalSessionTests(unittest.TestCase):
    def test_manifest_covers_all_new_faculties(self):
        self.assertEqual(set(SOURCES), set(FACULTIES))
        for slug, source in SOURCES.items():
            self.assertTrue(source["documents"])
            self.assertTrue(all(name.startswith(slug) for name in source["documents"]))

    def test_rejects_wrong_year_and_impossible_dates(self):
        self.assertIsNone(parse_day("32.01.2027"))
        self.assertIsNone(parse_day("25.12.2025"))
        self.assertEqual(parse_day("11.01 понед."), date(2027, 1, 11))

    def test_imm_preserves_blank_columns_and_page_boundary(self):
        payload = ("05-508\t05-509\t\t05-401\n"
                   "Теория чисел Э.Д.Зиннатуллина 710\t\t11.01 понед.\t\n"
                   "===PAGE_BREAK===\n11.01 понед.\tИстория\t\tИстория")
        [(group, row)] = parse_document("imm0", payload)
        self.assertEqual(group, "05-508")
        self.assertEqual(row["subject"], "Теория чисел")
        self.assertEqual(row["room"], "710")
        self.assertFalse(row["time"])

    def test_explicit_rows_and_missing_group(self):
        source = ("Группа\tДата\tВремя\tПредмет\tФИО\tАудитория\n"
                  "07-606\t18.01.2027\t900\tХимия\tАмиров Р.Р.\t301\n"
                  "\t19.01.2027\t900\tБиология\tКим А.А.\t505")
        [(name, result)] = databases("chemistry", [{"group": "07-606"}], lambda *_: source)
        self.assertEqual(name, "sessions_chemistry.json")
        [row] = result["groups"][0]["events"]
        self.assertEqual((row["time"], row["room"], row["kind"]), ("09:00", "301", "exam"))
        self.assertFalse(row["isDistance"])

    def test_imo_only_matches_unique_department_aliases(self):
        groups = [{"group": g} for g in ["04.1-601В", "04.1-601ВВ", "04.3-601Л", "04.2-618."]]
        keys = group_index(groups, "imo")
        self.assertNotIn("04.1-601", keys)
        self.assertEqual(keys["04.3-601"]["group"], "04.3-601Л")
        self.assertEqual(keys["04.2-618"]["group"], "04.2-618.")

    def test_ipo_address_and_group_reset(self):
        text = ("группа 17.2-601\n1\tЛогика\tКим А.А.\t24.12.2026\t13.50\tул.М.Межлаука 1, 108\n"
                "группа ???\n1\tЯзык\tКим А.А.\t25.12.2026\t13.50\tзал")
        [(_, row)] = parse_document("ipo0", text)
        self.assertEqual((row["kind"], row["building"], row["room"]), ("credit", "ул.М.Межлаука 1", "108"))

    def test_journalism_continuation_uses_original_header_columns(self):
        pages = [[(.30, .2, .1, .01, "13.3-601"), (.60, .2, .1, .01, "13.3-602")],
                 [(.07, .3, .11, .02, "12.01.2027"), (.63, .28, .04, .01, "10.00"),
                  (.52, .31, .26, .01, "Язык Ким А.А."), (.60, .34, .1, .01, "ауд. 125")]]
        [(group, item)] = journalism_events("journalism0", pages)
        self.assertEqual((group, item["room"], item["subject"]), ("13.3-602", "125", "Язык"))

    def test_engineering_skips_ambiguous_column(self):
        pages = [[(.2, .2, .1, .01, "16-681"), (.45, .2, .1, .01, "16-631")],
                 [(.04, .3, .07, .04, "вторник 22.12"), (.09, .31, .04, .01, "10.10-"),
                  (.4, .31, .2, .01, "Зачет. Логика преп. Ким А.А. ауд305"),
                  (.27, .31, .2, .01, "Зачет. Язык")]]
        [(group, row)] = engineering_events("ai6", pages)
        self.assertEqual((group, row["time"], row["room"]), ("16-631", "10:10", "305"))
