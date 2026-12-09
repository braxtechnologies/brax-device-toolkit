import json
import tempfile
import unittest
from pathlib import Path

from brax_snwriter.app import settings


class SettingsTests(unittest.TestCase):
    def test_defaults_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(settings.load(Path(tmp)),
                             {"theme": "light", "adb": "", "first_run_done": False, "spflash": "", "auto_update": True})

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = settings.load(Path(tmp))
            values["theme"] = "dark"
            settings.save(Path(tmp), values)
            self.assertEqual(settings.load(Path(tmp))["theme"], "dark")

    def test_settings_spflash_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = settings.load(Path(tmp))
            values["spflash"] = "/opt/SP_Flash_Tool_v6.2228"
            settings.save(Path(tmp), values)
            loaded = settings.load(Path(tmp))
            self.assertEqual((loaded["spflash"], loaded["theme"]), ("/opt/SP_Flash_Tool_v6.2228", "light"))

    def test_unknown_keys_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "settings.json").write_text(json.dumps({"x": 1}), encoding="utf-8")
            self.assertNotIn("x", settings.load(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
