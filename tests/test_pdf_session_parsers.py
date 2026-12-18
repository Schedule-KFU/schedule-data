import ctypes
import io
import math
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import requests

import native_pdf_bridge as npb
import session_parser_ifmib as sp_ifmib
import session_parser_itis as sp_itis
import session_parser_physics as sp_phys


class PdfSessionParserTests(unittest.TestCase):
    def test_physics_discovery_excludes_sroki_and_prefers_latest_revision(self):
        fake_html = """
        <a href="http://kpfu.ru/portal/docs/F1/sroki_.zimnej.sessii._2026_2027.pdf">Сроки зимней сессии</a>
        <a href="http://kpfu.ru/portal/docs/F2/Raspisanie.ekzamenov.zimnej.sessii_2026_2027_08.12_.pdf">Расписание экзаменов</a>
        <a href="http://kpfu.ru/portal/docs/F3/Raspisanie.ekzamenov.zimnej.sessii_2026_2027_15.12_.pdf">Расписание зачётов</a>
        <a href="http://kpfu.ru/portal/docs/F4/Raspisanie.zachyotov.zimnej.sessii_2026_2027.pdf"></a>
        <a href="http://kpfu.ru/portal/docs/F4B/Raspisanie.zachyotov.zimnej.sessii_2026_2027_16.12.pdf">Зачёты обновл.</a>
        <a href="http://kpfu.ru/portal/docs/F5/Raspisanie.ekzamenov.zimnej.sessii.629_529.pdf">Расписание экзаменов</a>
        <a href="http://kpfu.ru/portal/docs/F6/Raspisanie_10.05.03.GIA_2026_2027.pdf">ГИА</a>
        <a href="http://kpfu.ru/portal/docs/F7/Raspisanie.ekzamenov.zimnej.sessii_2025_2026_19.12_.pdf">Прошлый год</a>
        <a href="http://kpfu.ru/portal/docs/F8/Raspisanie.zachyotov.zimnej.sessii_2025_2026.pdf">Зачёты прошлый год</a>
        """
        with patch.object(sp_phys, "_fetch_html", return_value=fake_html), \
             patch.object(sp_phys, "compute_semester_meta", return_value={"academicYear": "2026/2027", "semesterNumber": 1}):
            exams, credits = sp_phys.discover_physics_session_pdfs()

        self.assertEqual(len(exams), 2)
        self.assertIn("15.12_.pdf", exams[0])
        self.assertIn("629_529.pdf", exams[1])
        # Must pick ONLY the latest credit revision (16.12) and never merge stale/unrevised PDFs
        self.assertEqual(len(credits), 1)
        self.assertIn("Raspisanie.zachyotov.zimnej.sessii_2026_2027_16.12.pdf", credits[0])
        # Must never include 2025_2026 PDFs when target is 2026/2027
        self.assertTrue(all("2025_2026" not in u for u in exams + credits))

    def test_ifmib_discovery_selects_current_semester_and_excludes_retakes(self):
        fake_html = """
        <a href="https://kpfu.ru/portal/ias_utils.file_download?p_table_id=4&p_file=F1/Raspisanie.zachetnoj.sessii.1.sem..2026_27.russ.progr..pdf">Зачёты ВШМ</a>
        <a href="https://kpfu.ru/portal/ias_utils.file_download?p_table_id=4&p_file=F2/Raspisanie.ekzamen..sessii.1.sem..2026_27.russ.progr._rotated.pdf">Экзамены ВШМ</a>
        <a href="https://kpfu.ru/portal/ias_utils.file_download?p_table_id=4&p_file=F3/06.03.01.zima.ekzameny.2026_2027.pdf">2. Расписание экзаменов</a>
        <a href="https://kpfu.ru/portal/ias_utils.file_download?p_table_id=4&p_file=F4/Raspisanie.dop..sessii.2026_27.pdf">Дополнительная сессия</a>
        <a href="https://kpfu.ru/portal/ias_utils.file_download?p_table_id=4&p_file=F5/RUS.Raspisanie.komiss..sessii.2026_27.pdf">Комиссионная</a>
        """
        with patch.object(sp_ifmib, "_fetch_html", return_value=fake_html), \
             patch.object(sp_ifmib, "compute_semester_meta", return_value={"academicYear": "2026/2027", "semesterNumber": 1}):
            exams, credits = sp_ifmib.discover_ifmib_session_pdfs()

        self.assertEqual(len(exams), 2)
        self.assertEqual(len(credits), 1)
        self.assertTrue(all("dop." not in fn.lower() and "komiss" not in fn.lower() for fn, _ in exams + credits))

    def test_itis_discovery_filters_yandex_exam_links(self):
        fake_html = """
        <a href="https://disk.360.yandex.ru/i/yu6qzdaXKy5gDg">Расписание экзаменов за 1 семестр 2026-2027 уч.года - 2 курс (бакалавриат)</a>
        <a href="https://disk.360.yandex.ru/d/xp1P44EgnKSU0Q">Перечень учебных дисциплин</a>
        <a href="https://kpfu.ru/portal/docs/Reg.pdf">Регламент</a>
        """
        with patch.object(sp_itis, "_fetch_kfu_html", return_value=fake_html), \
             patch.object(sp_itis, "compute_semester_meta", return_value={"academicYear": "2026/2027", "semesterNumber": 1}):
            links = sp_itis.discover_itis_exam_links()

        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][1], "https://disk.360.yandex.ru/i/yu6qzdaXKy5gDg")

    def test_native_cpp_parses_itis_wide_grid_and_merges_deterministically(self):
        payload = "\n".join([
            "Расписание экзаменов 2026-2027 учебного года",
            "===TABLE_START===",
            "Даты\tДни недели\t11-501\t11-502",
            "14.01.2027\tчетверг\tБазы данных, Мангушева А.Р. в 09:00 в 1509\tБазы данных, Мангушева А.Р. в 13:50 в 1509",
            "===TABLE_END===",
        ])
        db = npb.parse_text_payload_native(payload, "exams", "itis_test.pdf")
        merged = npb.merge_session_databases([db], "exams", "itis_test.pdf", "https://kpfu.ru/itis", "2026/2027", "1 семестр 2026/2027")
        self.assertEqual(len(merged["groups"]), 2)
        g1 = merged["groups"][0]
        self.assertEqual(g1["group"], "11-501")
        self.assertEqual(g1["events"][0]["date"], "2027-01-14")
        self.assertEqual(g1["events"][0]["timeStart"], "09:00")
        self.assertEqual(g1["events"][0]["room"], "1509")
        self.assertEqual(g1["events"][0]["teacher"], "Мангушева А.Р.")

    def test_native_cpp_does_not_misparse_10_10_or_12_10_time_as_october_date(self):
        payload = "\n".join([
            "Расписание зачётов зимней сессии 2026-2027 учебного года",
            "06-552",
            "===TABLE_START===",
            "Дисциплина\tПреподаватель\tДата\tВремя\tАудитория",
            "Иностранный язык (зачёт)\tХакимзянова А.С.\t16.12.2026 Среда\t08.30\t903",
            "Иностранный язык (зачёт)\tХакимзянова А.С.\t\t10.10\t903",
            "Физика (зачёт)\tСкирда В.Д.\t12.10\t\t206",
            "Модульный курс (зачёт)\tИванов И.И.\t10.10.2026\t14.00\t101",
            "===TABLE_END===",
        ])
        db = npb.parse_text_payload_native(payload, "credits", "physics_credits_2026_2027.pdf")
        events = db["groups"][0]["events"]
        # Row 2 with empty date and time 10.10 inherits merged date 2026-12-16, NOT 2026-10-10
        row_1010 = [e for e in events if e["timeStart"] == "10:10"]
        self.assertEqual(len(row_1010), 1)
        self.assertEqual(row_1010[0]["date"], "2026-12-16")
        # Row 3 with shifted time 12.10 in date column inherits 2026-12-16 and moves 12:10 to timeStart, NOT 2026-10-12
        row_1210 = [e for e in events if e["timeStart"] == "12:10"]
        self.assertEqual(len(row_1210), 1)
        self.assertEqual(row_1210[0]["date"], "2026-12-16")
        # Explicit full date 10.10.2026 is still honored as 2026-10-10
        explicit = [e for e in events if e["subject"] == "Модульный курс (зачёт)"]
        self.assertEqual(len(explicit), 1)
        self.assertEqual(explicit[0]["date"], "2026-10-10")

        # Standalone table with ONLY shifted "10.10" (no real date anywhere) must never produce 2026-10-10
        no_date_payload = "\n".join([
            "Расписание зачётов 2026-2027",
            "06-445",
            "===TABLE_START===",
            "Экономика (зачёт)\tВахитова Т.М.\t10.10\t\t",
            "===TABLE_END===",
        ])
        db2 = npb.parse_text_payload_native(no_date_payload, "credits", "physics_credits_2026_2027.pdf")
        for grp in db2.get("groups", []):
            for ev in grp.get("events", []):
                self.assertNotEqual(ev["date"], "2026-10-10")

    def test_native_cpp_grid_validates_gray_len_and_non_finite_coords(self):
        # Truncated gray buffer (gray_len < width * height) must safely fall back without OOB read
        boxes = [
            (0.1, 0.1, 0.2, 0.05, "11-501"),
            (math.nan, 0.2, 0.1, 0.05, "NaNBox"),
            (0.1, math.inf, 0.1, 0.05, "InfBox"),
            (0.1, 0.3, 0.2, 0.05, "Базы данных"),
        ]
        # Pass only 16 bytes for a claimed 400x400 bitmap -> must not crash or read OOB
        out = npb._reconstruct_grid_page(b"\x00" * 16, 400, 400, boxes)
        self.assertIn("11-501", out)
        self.assertIn("Базы данных", out)
        self.assertNotIn("NaNBox", out)
        self.assertNotIn("InfBox", out)

    def test_native_cpp_zip_crc32_and_merge_bomb_and_int_overflow_safety(self):
        lib = npb.get_native_parser_lib()
        lib.vpare_parse_xlsx_bytes.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_size_t,
            ctypes.c_int32,
            ctypes.c_char_p,
        ]
        lib.vpare_parse_xlsx_bytes.restype = npb._VpareParseResult

        def _make_xlsx_bytes(sheet_xml: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<?xml version="1.0"?><workbook><sheets><sheet name="Sheet1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
            return buf.getvalue()

        # 1. Corrupted CRC32 inside ZIP Central Directory must be rejected
        good_sheet = (
            '<?xml version="1.0"?><worksheet><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Дата</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>09-641</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>15.01.2027</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>10.00 Алгебра. Иванов И.И. ауд. 101</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        good_bytes = _make_xlsx_bytes(good_sheet)
        c_buf = (ctypes.c_uint8 * len(good_bytes)).from_buffer_copy(good_bytes)
        res_ok = lib.vpare_parse_xlsx_bytes(c_buf, len(good_bytes), npb.VPARE_IMPORT_EXAMS, b"ok.xlsx")
        try:
            self.assertEqual(res_ok.ok, 1)
            self.assertEqual(res_ok.groups_count, 1)
        finally:
            lib.vpare_free_result(ctypes.byref(res_ok))

        # Flip 1 bit of sheet1.xml's CRC32 in the Central Directory header (signature 0x02014b50)
        corrupted = bytearray(good_bytes)
        cd_sig = b"\x50\x4b\x01\x02"
        pos = corrupted.find(cd_sig)
        while pos != -1:
            nlen = int.from_bytes(corrupted[pos + 28:pos + 30], "little")
            name = corrupted[pos + 46:pos + 46 + nlen]
            if name == b"xl/worksheets/sheet1.xml":
                corrupted[pos + 16] ^= 0xFF
                break
            pos = corrupted.find(cd_sig, pos + 4)
        c_bad = (ctypes.c_uint8 * len(corrupted)).from_buffer_copy(bytes(corrupted))
        res_bad = lib.vpare_parse_xlsx_bytes(c_bad, len(corrupted), npb.VPARE_IMPORT_EXAMS, b"bad_crc.xlsx")
        try:
            self.assertEqual(res_bad.ok, 0)
        finally:
            lib.vpare_free_result(ctypes.byref(res_bad))

        # 2. MergeCell bomb (> 50,000 expanded cells) must stay bounded and return cleanly
        merges_xml = "".join(
            f'<mergeCell ref="A{r}:AO{r + 39}"/>' for r in range(1, 4000, 40)
        )
        bomb_sheet = (
            '<?xml version="1.0"?><worksheet><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Дата</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>09-641</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>15.01.2027</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>10.00 Алгебра. Иванов И.И. ауд. 101</t></is></c></row>'
            '</sheetData><mergeCells>' + merges_xml + '</mergeCells></worksheet>'
        )
        bomb_bytes = _make_xlsx_bytes(bomb_sheet)
        c_bomb = (ctypes.c_uint8 * len(bomb_bytes)).from_buffer_copy(bomb_bytes)
        res_bomb = lib.vpare_parse_xlsx_bytes(c_bomb, len(bomb_bytes), npb.VPARE_IMPORT_EXAMS, b"bomb.xlsx")
        try:
            self.assertIn(res_bomb.ok, (0, 1))
        finally:
            lib.vpare_free_result(ctypes.byref(res_bomb))

        # 3. Huge integer strings in date/week fields must not overflow or crash
        overflow_payload = "\n".join([
            "===TABLE_START===",
            "Дата\t09-641",
            "999999999999999999999999999 января\t10.00 Тест. Иванов И.И.",
            "15.01.2027\t10.00 (999999999999999999999999 нед.) Тест. Иванов И.И.",
            "===TABLE_END===",
        ])
        db_ovf = npb.parse_text_payload_native(overflow_payload, "exams", "overflow.pdf")
        self.assertEqual(len(db_ovf["groups"]), 1)

    def test_private_cache_dir_is_not_in_tmp_and_is_0700(self):
        cache_dir = npb._private_cache_dir()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        self.assertFalse(str(cache_dir.resolve()).startswith(str(tmp_root)))
        mode = stat.S_IMODE(os.stat(cache_dir).st_mode)
        self.assertEqual(mode, 0o700)

    def test_itis_download_blocks_http_and_disallowed_redirects(self):
        with self.assertRaises(ValueError):
            sp_itis._download_bytes("http://downloader.disk.yandex.ru/file.pdf")

        redir = requests.Response()
        redir.status_code = 302
        redir.headers["Location"] = "http://169.254.169.254/latest/meta-data/"
        redir._content = b""
        with patch.object(requests, "get", return_value=redir):
            with self.assertRaises(ValueError):
                sp_itis._download_bytes("https://downloader.disk.yandex.ru/file.pdf")

    def test_merge_session_databases_redacts_ocr_meeting_urls(self):
        raw_db = {
            "groups": [
                {
                    "group": "11-521",
                    "course": "2 курс",
                    "major": "",
                    "events": [
                        {
                            "kind": "exam",
                            "date": "2027-01-15",
                            "dateLabel": "15.01.2027",
                            "time": "11:00",
                            "timeStart": "11:00",
                            "timeEnd": "",
                            "subject": "Разработка ИС",
                            "teacher": "Леухин А.Д.",
                            "room": "",
                            "building": "",
                            "isDistance": False,
                            "subgroup": None,
                            "isElective": False,
                            "rawText": "Основы разработки ИС, Леухин А.Д. в 11:00 https://kpfu.mts- link.ru/j/82067161/2482 251306",
                        }
                    ],
                }
            ]
        }
        merged = npb.merge_session_databases([raw_db], "exams", "itis.pdf", "https://kpfu.ru/itis", "2026/2027", "1 семестр 2026/2027")
        ev = merged["groups"][0]["events"][0]
        self.assertTrue(ev["isDistance"])
        self.assertNotIn("mts-", ev["rawText"].lower())
        self.assertNotIn("82067161", ev["rawText"])
        self.assertIn("Онлайн", ev["rawText"])


if __name__ == "__main__":
    unittest.main()
