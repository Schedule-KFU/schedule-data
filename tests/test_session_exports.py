"""Validate the exact JSON files consumed by phone and watch clients."""

import json
from pathlib import Path
import unittest


class SessionExportTests(unittest.TestCase):
    def test_published_sessions_are_complete(self):
        root = Path(__file__).resolve().parents[1]
        for institute in ("ivmiit", "physics", "itis", "ifmib"):
            for prefix in ("sessions", "credits"):
                path = root / f"{prefix}_{institute}.json"
                if not path.exists() and institute != "physics":
                    continue
                with self.subTest(path=path.name):
                    groups = json.loads(path.read_text(encoding="utf-8"))["groups"]
                    self.assertTrue(groups)
                    for group in groups:
                        ids = [event["id"] for event in group["events"]]
                        self.assertEqual(len(ids), len(set(ids)), group["group"])
                    events = [event for group in groups for event in group["events"]]
                    self.assertTrue(events)
                    for event in events:
                        self.assertIsInstance(event["isDistance"], bool)
                        self.assertIsInstance(event["room"], str)
                        self.assertIsInstance(event["building"], str)
                    if institute == "ivmiit" and prefix == "sessions":
                        for event in events:
                            raw = event["rawText"].casefold()
                            if (event["kind"] == "exam" and "ауд." in raw
                                    and not any(word in raw for word in ("дистанц", "онлайн", "ссылке", "online"))):
                                self.assertFalse(event["isDistance"], event["id"])
                                self.assertTrue(event["room"] or event["building"], event["id"])
