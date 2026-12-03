import json
import tempfile
import unittest
from pathlib import Path

from brax_snwriter.app import settings


class SettingsTests(unittest.TestCase):
    def test_defaults_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(settings.load(Path(tmp)), {"theme": "light", "adb": "", "first_run_done": False})

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = settings.load(Path(tmp))
            values["theme"] = "dark"
            settings.save(Path(tmp), values)
            self.assertEqual(settings.load(Path(tmp))["theme"], "dark")

    def test_unknown_keys_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "settings.json").write_text(json.dumps({"x": 1}), encoding="utf-8")
            self.assertNotIn("x", settings.load(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
