import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import session_parser_portal as portal
from session_jobs import LEGACY, PORTAL, collect, matrix, outputs


class SessionJobTests(unittest.TestCase):
    def test_every_institute_can_run_independently(self):
        all_jobs = matrix("all")["include"]
        self.assertEqual(len(all_jobs), 16)
        self.assertEqual({job["slug"] for job in all_jobs}, set(LEGACY) | set(PORTAL))
        self.assertEqual(matrix("sessions_portal")["include"], [j for j in all_jobs if j["portal"]])
        workflow = (portal.ROOT / ".github/workflows/update_sessions.yml").read_text()
        options = set(re.findall(r"^          - (\w+)$", workflow, re.M))
        self.assertEqual(options, {"all", "sessions_portal"} | {f"sessions_{j['slug']}" for j in all_jobs})
        for job in all_jobs:
            slug = job["slug"]
            self.assertEqual(matrix(f"sessions_{slug}")["include"], [job])
            self.assertEqual(job["portal"], slug in PORTAL)
            self.assertTrue(all((portal.ROOT / name).exists() for name in outputs(slug)))
        with self.assertRaises(ValueError):
            matrix("sessions_invalid")

    def test_partial_results_cannot_replace_a_pair_or_write_unrelated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "results"
            artifacts.mkdir()
            for name in outputs("ifmk"):
                (root / name).write_text("original")
            (artifacts / "sessions_ifmk.json").write_text("partial")
            (artifacts / "sessions_chemistry.json").write_text("updated")
            (artifacts / "unrelated.json").write_text("unrelated")
            with patch("builtins.print"), self.assertRaises(ValueError):
                collect("sessions_ifmk", artifacts, root)
            self.assertFalse((root / "sessions_chemistry.json").exists())
            with patch("builtins.print"):
                self.assertEqual(collect("all", artifacts, root), ["chemistry"])
            self.assertFalse((root / "unrelated.json").exists())
            self.assertEqual((root / "sessions_chemistry.json").read_text(), "updated")
            for name in outputs("ifmk"):
                self.assertEqual((root / name).read_text(), "original")

    def test_cache_reuses_only_identical_documents_and_parser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(portal, "download_document") as fetch, \
                patch.object(portal, "decode_document") as decode, patch.object(portal, "parser_version") as version:
            cache = Path(tmp)
            fetch.side_effect = [b"a", b"b", b"a", b"updated", b"a", OSError("offline")]
            version.return_value = "v1"
            decode.return_value = {1: [("07-606", {"subject": "Chemistry"})]}

            def run(doc):
                return portal.cached_entries("chemistry", doc, "url", cache)

            run("chemistry0")
            run("chemistry1")
            run("chemistry0")
            run("chemistry1")
            self.assertEqual([c.args[1] for c in decode.call_args_list], [b"a", b"b", b"updated"])
            version.return_value = "v2"
            run("chemistry0")
            self.assertEqual(decode.call_count, 4)
            with self.assertRaises(OSError):
                run("chemistry0")
            self.assertEqual(fetch.call_count, 6)

    def test_empty_document_blocks_partial_institute_refresh(self):
        groups = [{"group": "07-606"}]
        rows = {1: [("07-606", {"kind": "exam"})]}
        with self.assertRaisesRegex(ValueError, "No session rows extracted"):
            list(portal.databases("chemistry", groups, lambda doc, _: {} if doc == "chemistry2" else rows))

    def test_unchanged_document_uses_current_groups(self):
        groups = [{"group": "07-606", "major": "Updated"}]
        text = "07-606\t18.01.2027\t900\tХимия\tАмиров Р.Р.\t301"
        with tempfile.TemporaryDirectory() as tmp, patch.object(portal, "download_document", return_value=b"same"), \
                patch.object(portal, "decode_document", return_value=text) as decode:
            cache = Path(tmp)
            list(portal.databases("chemistry", [{"group": "07-606"}], cache_dir=cache))
            [(_, db)] = portal.databases("chemistry", groups, cache_dir=cache)
            self.assertEqual(db["groups"][0]["major"], "Updated")
            self.assertEqual(decode.call_count, len(portal.SOURCES["chemistry"]["documents"]))
            for entry in cache.glob("*.json"):
                self.assertTrue(json.loads(entry.read_bytes())["entries"])
