import os
import stat
import unittest
import json
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

import requests

from base_parser import (
    ALLOWED_KFU_HOSTS,
    KAZAN_TIMEZONE,
    compute_semester_meta,
    compute_semester_string,
    preserve_lesson_ids,
    safe_http_get,
    sanitize_lesson_url,
    sanitize_meeting_links_in_text,
    save_database_with_cache_check,
)


class BaseParserTests(unittest.TestCase):
    def test_semester_boundary_uses_kazan_date_for_aware_instant(self):
        instant = datetime(2026, 8, 31, 22, 0, tzinfo=timezone.utc)
        meta = compute_semester_meta(instant)
        self.assertEqual(meta["semesterNumber"], 1)
        self.assertEqual(meta["academicYear"], "2026/2027")

    def test_august_semester_boundary_classifies_upcoming_autumn(self):
        # 2026-07-31 20:00 UTC == 2026-07-31 23:00 Europe/Kazan -> still spring 2025/2026
        late_july = datetime(2026, 7, 31, 20, 0, tzinfo=timezone.utc)
        meta_july = compute_semester_meta(late_july)
        self.assertEqual(meta_july["semesterNumber"], 2)
        self.assertEqual(meta_july["academicYear"], "2025/2026")

        # 2026-07-31 22:00 UTC == 2026-08-01 01:00 Europe/Kazan -> upcoming autumn 2026/2027
        aug1_utc = datetime(2026, 7, 31, 22, 0, tzinfo=timezone.utc)
        meta_aug1 = compute_semester_meta(aug1_utc)
        self.assertEqual(meta_aug1["semesterNumber"], 1)
        self.assertEqual(meta_aug1["academicYear"], "2026/2027")
        self.assertEqual(meta_aug1["startDate"], "2026-08-31")

        # Mid-August in Europe/Kazan -> 1 семестр 2026/2027
        mid_aug = datetime(2026, 8, 15, 12, 0, tzinfo=KAZAN_TIMEZONE)
        self.assertEqual(compute_semester_string(mid_aug), "1 семестр 2026/2027")

    def test_save_creates_0644_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            output_file = Path(directory) / "perms_schedule.json"
            db = {
                "groups": [{"group": "09-611", "days": [{"lessons": [{"id": "1", "timeStart": "08:30", "timeEnd": "10:00", "subject": "Math", "teacher": "", "room": ""}]}]}],
                "updatedAt": "2026-09-01T00:00:00Z",
            }
            save_database_with_cache_check(db, str(output_file))
            mode = stat.S_IMODE(os.stat(output_file).st_mode)
            self.assertEqual(mode, 0o644)

    def test_safe_http_get_blocks_ssrf_redirects_and_cleartext_when_disallowed(self):
        def _make_redirect(loc):
            r = requests.Response()
            r.status_code = 302
            r.headers["Location"] = loc
            r._content = b""
            return r

        for bad_target in (
            "http://127.0.0.1:8000/secret",
            "http://169.254.169.254/latest/meta-data/",
            "https://evil.example/payload.xlsx",
            "https://kpfu.ru.evil.example/file.xlsx",
        ):
            with patch.object(requests, "get", return_value=_make_redirect(bad_target)) as mock_get:
                with self.assertRaises(ValueError, msg=f"Should reject redirect to {bad_target}"):
                    safe_http_get("https://kpfu.ru/start", retries=3)
                # SSRF policy errors must fail loudly immediately without retrying.
                self.assertEqual(mock_get.call_count, 1)

        # upgrade_http=False must reject cleartext http:// directly and on redirects (e.g. Yandex Disk).
        with self.assertRaises(ValueError):
            safe_http_get(
                "http://disk.yandex.ru/d/abc",
                allowed_hosts=frozenset({"disk.yandex.ru"}),
                upgrade_http=False,
            )
        with patch.object(requests, "get", return_value=_make_redirect("http://downloader.disk.yandex.ru/file.pdf")):
            with self.assertRaises(ValueError):
                safe_http_get(
                    "https://disk.yandex.ru/d/abc",
                    allowed_hosts=frozenset({"disk.yandex.ru"}),
                    allowed_host_suffixes=("yandex.ru", "yandex.net"),
                    upgrade_http=False,
                )

        # Valid redirect inside allowlist succeeds.
        ok_resp = requests.Response()
        ok_resp.status_code = 200
        ok_resp._content = b"ok-body"
        with patch.object(
            requests,
            "get",
            side_effect=[_make_redirect("https://shelly.kpfu.ru/final"), ok_resp],
        ) as mock_get:
            body, final_url = safe_http_get("https://kpfu.ru/start", allowed_hosts=ALLOWED_KFU_HOSTS)
            self.assertEqual(body, b"ok-body")
            self.assertEqual(final_url, "https://shelly.kpfu.ru/final")
            self.assertEqual(mock_get.call_count, 2)
            for call in mock_get.call_args_list:
                self.assertFalse(call.kwargs.get("allow_redirects", True))

    def test_video_call_link_sanitization_redacts_private_links_and_keeps_lms(self):
        private_urls = (
            "https://telemost.yandex.ru/j/12072294768688",
            "https://telemost.360.yandex.ru/j/5565769678",
            "https://vk.com/call/join/secretToken123",
            "https://vk.ru/call/join/inrJ64AA-ciFCsK066Xm9ufUadTVlkNfhqy02InPzvk",
            "https://meet.google.com/abc-defg-hij",
            "https://zoom.us/j/9876543210?pwd=secret",
            "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc/0",
            "https://my.mts-link.ru/j/125200023/10644512032",
        )
        for u in private_urls:
            self.assertEqual(sanitize_lesson_url(u), "", f"Should strip {u}")
            redacted = sanitize_meeting_links_in_text(f"Лекция. Иванов И.И. {u}")
            self.assertNotIn("http", redacted.lower())
            self.assertIn("Онлайн", redacted)

        # Public LMS links remain intact
        lms = "https://edu.kpfu.ru/course/view.php?id=7627"
        self.assertEqual(sanitize_lesson_url(lms), lms)
        self.assertIn(lms, sanitize_meeting_links_in_text(f"Курс в ЭОР {lms}"))

    def test_existing_ids_are_preserved_when_lessons_change(self):
        def lesson(identifier, subject):
            return {
                "id": identifier,
                "subject": subject,
                "timeStart": "08:30",
                "timeEnd": "10:00",
                "teacher": "Иванов И.И.",
                "room": "101"
            }

        def database(items):
            return {
                "groups": [
                    {
                        "group": "09-611",
                        "days": [{"dayIndex": 1, "lessons": items}]
                    }
                ]
            }

        old = database([lesson("09-611-1", "Math"), lesson("09-611-2", "Physics")])
        new = database([lesson("09-611-1", "NewSubject"), lesson("09-611-2", "Math"), lesson("09-611-3", "Physics")])
        preserve_lesson_ids(new, old)
        lessons = new["groups"][0]["days"][0]["lessons"]
        # Math and Physics should preserve 09-611-1 and 09-611-2
        self.assertEqual(lessons[1]["id"], "09-611-1")
        self.assertEqual(lessons[2]["id"], "09-611-2")
        # NewSubject should get a newly generated ID
        self.assertEqual(len({x["id"] for x in lessons}), 3)

    def test_save_rejects_large_data_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            output_file = Path(directory) / "test_schedule.json"
            old_db = {
                "groups": [
                    {"group": f"09-{i}", "days": [{"lessons": [{"id": f"09-{i}-1"}]}]}
                    for i in range(10)
                ]
            }
            output_file.write_text(json.dumps(old_db), encoding="utf-8")
            previous_bytes = output_file.read_bytes()

            # Attempt to overwrite with only 2 groups (<70% of 10)
            shrunk_db = {
                "groups": [
                    {"group": f"09-{i}", "days": [{"lessons": [{"id": f"09-{i}-1"}]}]}
                    for i in range(2)
                ]
            }
            with self.assertRaises(ValueError):
                save_database_with_cache_check(shrunk_db, str(output_file))

            # The original healthy file must be preserved
            self.assertEqual(output_file.read_bytes(), previous_bytes)

    def test_identical_content_preserves_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            output_file = Path(directory) / "test_schedule.json"
            db = {
                "groups": [{"group": "09-611", "days": [{"lessons": [{"id": "1", "timeStart": "08:30", "timeEnd": "10:00", "subject": "Math", "teacher": "", "room": ""}]}]}],
                "updatedAt": "2026-09-01T00:00:00Z"
            }
            save_database_with_cache_check(db, str(output_file))
            previous_bytes = output_file.read_bytes()

            # Run again with a newer updatedAt
            save_database_with_cache_check({**db, "updatedAt": "2026-09-02T00:00:00Z"}, str(output_file))
            self.assertEqual(output_file.read_bytes(), previous_bytes)
