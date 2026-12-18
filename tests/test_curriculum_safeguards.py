import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
import base_curriculum_parser as crawler


class CurriculumSafeguardTests(unittest.TestCase):
    def test_http_error_is_retried_and_reported(self):
        response = requests.Response()
        response.status_code = 503
        response.url = "https://shelly.kpfu.ru/e-ksu/study_plan_for_web?p_sp=1"
        response._content = b"unavailable"
        with patch.object(crawler.requests, "get", return_value=response) as get, patch.object(crawler.time, "sleep"):
            with self.assertRaises(ConnectionError):
                crawler.fetch_url(response.url)
        self.assertEqual(get.call_count, 3)

    def test_ssrf_host_and_redirect_are_rejected(self):
        with self.assertRaises(ValueError):
            crawler.fetch_url("https://example.invalid/plan")

        redir = requests.Response()
        redir.status_code = 302
        redir.headers["Location"] = "http://169.254.169.254/latest/meta-data/"
        redir._content = b""
        with patch.object(crawler.requests, "get", return_value=redir) as get:
            with self.assertRaises(ValueError):
                crawler.fetch_url("https://shelly.kpfu.ru/e-ksu/study_plan_for_web")
        self.assertEqual(get.call_count, 1)

    def test_one_unreadable_plan_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "curriculum.json"
            output.write_text(json.dumps({"plans": [{"id": "old"}]}), encoding="utf-8")
            previous = output.read_bytes()
            speciality = {"id": "1", "code": "01.03.01", "name": "Math", "degree": "bachelor"}
            plan = {"id": "42", "name": "Plan", "profile": "", "year": 2026, "form": "full"}
            other_plan = {**plan, "id": "43"}
            with patch.object(crawler, "__file__", str(root / "parser.py")), \
                 patch.object(crawler, "parse_specialities", return_value=[speciality]), \
                 patch.object(crawler, "parse_plans_for_speciality", return_value=[plan, other_plan]), \
                 patch.object(crawler, "parse_study_plan_tables", side_effect=[[{"isBlock": False, "semesters": []}], []]), \
                 patch.object(crawler.time, "sleep"):
                with self.assertRaises(ValueError):
                    crawler.run_curriculum_crawler(1, "Faculty", "curriculum.json")
            self.assertEqual(output.read_bytes(), previous)

    def test_deterministic_ordering_produces_byte_identical_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "curriculum.json"
            spec_a = {"id": "10", "code": "09.03.04", "name": "SE", "degree": "бакалавриат"}
            spec_b = {"id": "2", "code": "09.04.04", "name": "SE MSc", "degree": "магистратура"}
            plan_1 = {"id": "71713", "name": "Plan A", "profile": "A", "year": 2026, "form": "очное"}
            plan_2 = {"id": "71714", "name": "Plan B", "profile": "B", "year": 2026, "form": "очное"}

            def fake_tables(_fid, _sid, pid):
                return [
                    {"code": "Б1.О.01", "name": f"Subj {pid}", "isBlock": False, "parentCode": None, "semesters": [{"course": 1, "semester": 1, "exam": True, "credit": False}], "childDisciplines": []},
                ]

            with patch.object(crawler, "__file__", str(root / "parser.py")), \
                 patch.object(crawler, "parse_specialities", return_value=[spec_b, spec_a]), \
                 patch.object(crawler, "parse_plans_for_speciality", side_effect=lambda _f, sid: [plan_2, plan_1] if sid == "10" else [plan_1]), \
                 patch.object(crawler, "parse_study_plan_tables", side_effect=fake_tables):
                crawler.run_curriculum_crawler(6895, "ITIS", "curriculum.json")
            first_bytes = output.read_bytes()

            # Second run with reversed server response order must produce byte-identical file
            with patch.object(crawler, "__file__", str(root / "parser.py")), \
                 patch.object(crawler, "parse_specialities", return_value=[spec_a, spec_b]), \
                 patch.object(crawler, "parse_plans_for_speciality", side_effect=lambda _f, sid: [plan_1, plan_2] if sid == "10" else [plan_1]), \
                 patch.object(crawler, "parse_study_plan_tables", side_effect=fake_tables):
                crawler.run_curriculum_crawler(6895, "ITIS", "curriculum.json")
            self.assertEqual(output.read_bytes(), first_bytes)
            self.assertEqual(stat.S_IMODE(os.stat(output).st_mode), 0o644)


if __name__ == "__main__":
    unittest.main()
