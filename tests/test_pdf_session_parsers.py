import unittest
from unittest.mock import patch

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
        <a href="http://kpfu.ru/portal/docs/F5/Raspisanie.ekzamenov.zimnej.sessii.629_529.pdf">Расписание экзаменов</a>
        <a href="http://kpfu.ru/portal/docs/F6/Raspisanie_10.05.03.GIA_2026_2027.pdf">ГИА</a>
        """
        with patch.object(sp_phys, "_fetch_html", return_value=fake_html), \
             patch.object(sp_phys, "compute_semester_meta", return_value={"academicYear": "2026/2027", "semesterNumber": 1}):
            exams, credits = sp_phys.discover_physics_session_pdfs()

        self.assertEqual(len(exams), 2)
        self.assertIn("15.12_.pdf", exams[0])
        self.assertIn("629_529.pdf", exams[1])
        self.assertEqual(len(credits), 1)
        self.assertIn("Raspisanie.zachyotov.zimnej.sessii_2026_2027.pdf", credits[0])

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


if __name__ == "__main__":
    unittest.main()
