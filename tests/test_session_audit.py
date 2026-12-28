import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from audit_sessions import compare, conflicts, flags_for, load_pages
from portal_session_review import REVIEWED, reviewed_pages
from portal_session_tables import parse_document
from session_parser_portal import reviewed_payload


class PortalRecoveryTests(unittest.TestCase):
    def test_ifmk_scanned_codes_and_grading_sections(self):
        line = "1.\tЛитература\t308\tИванова Е.И.\t23.12.2026\t10:10"
        payload = "\n".join(["Г ппа 1002-312", "Зачёты с оценкой", line, "Зачеты", line,
                             "Зачеты с оценкой", "Группа 10Л-303", line, "Группа 10-3-321", line])
        self.assertEqual([(g, e["kind"]) for g, e in parse_document("ifmk7", payload)],
                         [("10.2-312", "diff_credit"), ("10.2-312", "credit"),
                          ("10.1-303", "credit"), ("10.3-321", "credit")])

    def test_isfn_date_border_and_empty_column(self):
        rows = ("\t\t13.1-605\t13.1-505\n"
                "28.12.2026\t17.30 Философия\t15.50 История\t\n"
                "\t29.12.2026\t\t10.10 История")
        self.assertEqual([(g, e["timeStart"]) for g, e in parse_document("isfn0", rows)],
                         [("13.1-605", "17:30"), ("13.1-505", "15:50"), ("13.1-505", "10:10")])

    def test_sociology_shared_heading(self):
        text = "13.2-60 2А 13.2-6026 13.2-603\n28.12.2026\t17.30 Философия\t15.50 История"
        self.assertEqual([(g, e["subject"]) for g, e in parse_document("isfn1", text)],
                         [("13.2-602А", "Философия"), ("13.2-602Б", "Философия"), ("13.2-603", "История")])

    def test_date_correction_only_for_reviewed_scan_and_page(self):
        digest = "e65a898cc399df5207f6e1d6ae4ea1e4a391b7f80f2e5b3f8a5af06892b25c9c"
        line = "Филологический анализ текста\t308\tКолосова Е.И.\t23.12.2026\t10:10"
        payload = line + "===PAGE_BREAK===" * 12 + line
        self.assertEqual(reviewed_payload("ifmk7", payload, "changed"), payload)
        self.assertEqual(reviewed_payload("ifmk7", payload + line, digest), payload + line)
        fixed = reviewed_payload("ifmk7", payload, digest)
        self.assertTrue(fixed.startswith(line))
        self.assertEqual(fixed.count("28.12.2026"), 1)


class ReviewTests(unittest.TestCase):
    def rows(self, doc):
        pages = reviewed_pages(doc, REVIEWED[doc])
        return [(group, row) for entries in pages.values() for group, row in entries]

    def test_new_document_does_not_reuse_transcript(self):
        for doc in REVIEWED:
            self.assertIsNone(reviewed_pages(doc, "changed"))

    def test_engineering_curved_rows_and_shared_cells(self):
        credits = self.rows("ai6")
        self.assertEqual(len(credits), 126)
        self.assertEqual(len({g for g, _ in credits}), 25)
        [event] = [r for g, r in credits if g == "16-401" and r["date"] == "2026-12-30"]
        self.assertEqual((event["timeStart"], event["room"]), ("13:30", "905"))
        self.assertEqual({(g, r["timeStart"]) for g, r in credits if r["subject"] == "Физическая культура и спорт"
                          and g in {"16-601", "16-602", "16-603"}},
                         {("16-601", "15:50"), ("16-602", "15:50"), ("16-603", "15:50")})

    def test_shared_consultation_and_separate_exams(self):
        rows = self.rows("ai7")
        self.assertEqual(len(rows), 181)
        physics = [(g, r) for g, r in rows if r["subject"] == "Физика" and g in {"16-601", "16-602", "16-603"}]
        self.assertEqual(len(physics), 6)
        self.assertEqual({r["date"] for _, r in physics if r["kind"] == "consultation"}, {"2027-01-11"})
        self.assertEqual({g: (r["date"], r["timeStart"]) for g, r in physics if r["kind"] == "exam"},
                         {"16-601": ("2027-01-12", "10:00"), "16-602": ("2027-01-13", "10:00"),
                          "16-603": ("2027-01-13", "13:50")})

    def test_chemistry_merged_dates_and_duplicate_publication(self):
        self.assertEqual(self.rows("chemistry0"), self.rows("chemistry1"))
        rows = self.rows("chemistry3")
        self.assertEqual({r["room"] for g, r in rows if g == "07-612" and r["date"] == "2027-01-18"},
                         {"н-003", "114", "н-204"})
        self.assertEqual(sum(len(self.rows(f"chemistry{i}")) for i in (0, 2, 3, 4)), 80)
        [outside] = [r for _, r in self.rows("chemistry2") if r["room"] == "229"]
        self.assertEqual((outside["timeStart"], outside["building"]), ("09:00", "М. Межлаука 1"))


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(institute="isfn", group="13.1-605", subject="Философия", teacher="Иванов А.А.",
                        date="2026-12-28", dateLabel="28.12.2026", timeStart="10:10", room="309",
                        building="Кремл. 35", id="abc")

    def test_neighboring_group_and_date(self):
        lines = [(.35, .1, "13.1-605"), (.65, .1, "13.1-505"), (.1, .25, "29.12.2026"),
                 (.65, .25, "Философия"), (.65, .27, "10:10 ауд. 309")]
        hits, hints = compare(self.row, "isfn0", lines)
        self.assertEqual(hits, {"subject", "timeStart", "room"})
        self.assertEqual(hints, {"group": "131505", "date": "2026-12-29"})

    def test_reused_id_and_invalid_values(self):
        ids = set()
        self.assertEqual(flags_for(self.row, {"13.1-605"}, ids), [])
        invalid = dict(self.row, date="2027-02-31", timeStart="27:00", subject="")
        self.assertEqual(flags_for(invalid, set(), ids),
                         ["unknown_group", "invalid_id", "bad_date", "bad_time", "empty_subject"])

    def test_conflicts_require_multiple_distinct_events_with_start(self):
        a, b, c = [dict(self.row, conflicts=set()) for _ in range(3)]
        c.update(subject="История", timeStart="")
        conflicts([a, b, c])
        self.assertFalse(any(r["conflicts"] for r in (a, b, c)))
        c.update(timeStart=a["timeStart"], room="310")
        conflicts([a, b, c])
        self.assertEqual(c["conflicts"], {"teacher", "group"})

    def test_stale_ocr_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = root / "test.pdf"
            pdf.write_bytes(b"changed")
            data = dict(pages=1, lines=[], sha256=hashlib.sha256(b"old").hexdigest())
            (root / "test-1.json").write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "Stale OCR"):
                load_pages("test", pdf, root)
