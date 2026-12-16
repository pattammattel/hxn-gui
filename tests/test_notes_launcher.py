import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import notes_launcher  # noqa: E402

NOTETAKER = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "auto-beamline-notetaker"))


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "auto-beamline-notetaker")
        os.makedirs(os.path.join(self.repo, "notetaker"))
        open(os.path.join(self.repo, "notetaker", "__main__.py"), "w").close()
        open(os.path.join(self.repo, "pixi.toml"), "w").close()
        self.params = {"repo": self.repo, "pixi": "pixi", "output_dir": os.path.join(self.tmp.name, "notes"),
                       "fallback_output_dir": os.path.join(self.tmp.name, "fallback"),
                       "image_dirs": ["/data/users/current_user/screenshots"], "timeout_s": 60, "on_close": True,
                       "collect_days": 30, "link_images": True}

    def test_runs_in_the_notetaker_pixi_environment(self):
        with patch.object(shutil, "which", return_value="/opt/bin/pixi"):
            command, folder = notes_launcher.build_command(self.params, "/logs/2026-12-15/a.jsonl", "/notes")
        self.assertEqual(command, ["/opt/bin/pixi", "run", "--manifest-path", os.path.join(self.repo, "pixi.toml"),
                                   "python", "-m", "notetaker", "/logs/2026-12-15/a.jsonl", "--collect", "/logs",
                                   "--out-dir", "/notes", "--days", "30", "--link-images",
                                   "--image-dir", "/data/users/current_user/screenshots"])
        self.assertEqual(folder, self.repo)

    def test_without_pixi_the_gui_python_runs_it(self):
        with patch.object(shutil, "which", return_value=None):
            command, _ = notes_launcher.build_command(self.params, "/logs/2026-12-15/a.jsonl", "/notes")
        self.assertEqual(command[:3], [sys.executable, "-m", "notetaker"])

    def test_missing_notetaker_is_reported_not_raised(self):
        ok, path, text = notes_launcher.run_notes({**self.params, "repo": "/nowhere"}, "/logs/a.jsonl")
        self.assertFalse(ok)
        self.assertIn("auto-beamline-notetaker not found in /nowhere", text)
        self.assertIsNone(notes_launcher.start_notes_detached({**self.params, "repo": "/nowhere"}, "/logs/a.jsonl"))

    def test_notes_folder_with_fallback(self):
        self.assertEqual(notes_launcher.notes_dir(self.params), os.path.join(self.tmp.name, "notes"))
        blocked = os.path.join(self.tmp.name, "a_file")
        open(blocked, "w").close()  # a file where the folder should be: cannot be used
        self.assertEqual(notes_launcher.notes_dir({**self.params, "output_dir": blocked}),
                         os.path.join(self.tmp.name, "fallback"))
        self.assertEqual(notes_launcher.notebook_from_output("[NOTES] x\n[NOTES] notebook -> /n/notes_a.html\n"),
                         "/n/notes_a.html")

    @unittest.skipUnless(os.path.isdir(os.path.join(NOTETAKER, "notetaker")), "auto-beamline-notetaker not here")
    def test_makes_notes_from_a_real_log(self):
        os.makedirs(os.path.join(self.tmp.name, "logs", "2026-12-15"))
        log = os.path.join(self.tmp.name, "logs", "2026-12-15", "hxn_gui_20261215_103056.jsonl")
        shutil.copy(os.path.join(NOTETAKER, "examples", "sample_session.jsonl"), log)
        with patch.object(shutil, "which", return_value=None):
            ok, path, text = notes_launcher.run_notes({**self.params, "repo": NOTETAKER}, log)
        self.assertTrue(ok, text)
        self.assertEqual(path, os.path.join(self.tmp.name, "notes", "notes_session_2026-12-15.html"))  # no proposal
        with open(path, encoding="utf-8") as f:
            self.assertIn("Session summary", f.read())
        self.assertIn("[NOTES] notebook ->", text)

    def test_button_in_the_log_tab(self):
        root = ET.parse(os.path.join(HERE, "ui_files", "hxn_gui_v3_wide.ui")).getroot()
        tab = next(w for w in root.iter("widget") if w.get("name") == "tab_log")
        names = [w.get("name") for w in tab.iter("widget")]
        self.assertIn("pb_make_notes", names)
        self.assertIn("cb_live_notes", names)


if __name__ == "__main__":
    unittest.main()
