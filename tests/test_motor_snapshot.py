import atexit
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from qtpy import QtGui, QtWidgets

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import gui_activity_log
import motor_snapshot

CONFIG = motor_snapshot.load_snapshot_config(os.path.join(HERE, "motor_snapshot.json"))


def fake_read(pvs):
    return [None if "Status4" in pv else (1.0 if "Status" in pv else i + 0.5) for i, pv in enumerate(pvs)]


class MotorSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.tabs = QtWidgets.QTabWidget()
        for name, title in (("tab_user_setup", "User Setup"), ("energy", "Energy Change"),
                            ("alignment_tab", "Alignment"), ("scan_tab", "Data Aquisition")):
            page = QtWidgets.QWidget()
            page.setObjectName(name)
            self.tabs.addTab(page, title)
        for name, box_name in CONFIG["screenshot_checkboxes"].items():
            box = QtWidgets.QCheckBox(self.tabs.findChild(QtWidgets.QWidget, name))
            box.setObjectName(box_name)
            box.setChecked(True)
        self.log = gui_activity_log.start_activity_log()
        atexit.unregister(gui_activity_log.save_activity_log)  # tests must not write log files
        self.training = False
        self.grabs = 0
        self.state = motor_snapshot.start_motor_snapshots(self.log, self.tabs, CONFIG, read=fake_read,
                                                          skip_screenshot=lambda: self.training, grab=self.grab)
        self.folder = tempfile.TemporaryDirectory()
        patcher = patch.object(gui_activity_log, "LOG_DIR", self.folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    def grab(self):
        self.grabs += 1
        image = QtGui.QImage(4, 6, QtGui.QImage.Format.Format_RGB32)
        image.fill(QtGui.QColor("red"))
        return image

    def move_and_settle(self, tab, message="dsx moved by 1 um to 2.0000 (reached)"):
        self.go(tab)
        gui_activity_log.log_event(self.log, "status", message)
        self.state["timer"].stop()
        self.state["fire"]()
        return self.snapshots()

    def go(self, name):
        self.tabs.setCurrentWidget(self.tabs.findChild(QtWidgets.QWidget, name))

    def snapshots(self):
        for thread in self.state["threads"]:
            thread.join(5)
        return [r for r in self.log["records"] if r["kind"] == "positions"]

    def test_move_on_alignment_records_all_alignment_motors_energy_and_ion_chambers(self):
        self.go("alignment_tab")
        gui_activity_log.log_event(self.log, "status", "ssa2_hcen moved by 0.01 mm to 0.1200")
        self.assertTrue(self.state["timer"].isActive())
        self.state["timer"].stop()
        self.state["fire"]()

        [entry] = self.snapshots()
        self.assertEqual(entry["where"], "Alignment")
        self.assertEqual(entry["trigger"], "ssa2_hcen moved by 0.01 mm to 0.1200")
        positions = entry["positions"]
        self.assertEqual(list(positions), list(CONFIG["tabs"]["alignment_tab"]) + ["beam"])
        for group in ("ssa2", "s5", "zposa", "mllosa", "fdet1", "diff", "al_filter_in", "eiger_filter_in"):
            self.assertEqual(set(positions[group]), set(CONFIG["tabs"]["alignment_tab"][group]))
        self.assertEqual(set(positions["beam"]), {"energy_kev", "ic1", "ic2", "ic3", "scan_id"})
        self.assertIsNone(positions["al_filter_in"]["200"])
        self.assertIn("al_filter_in", entry["table"])
        self.assertIn("200=not read", entry["table"])
        self.assertIn("1600=1  800=1", entry["table"])
        self.assertIn("hgap=0.5000", entry["table"])

    def test_energy_click_records_energy_optics(self):
        self.go("energy")
        gui_activity_log.log_event(self.log, "click", "clicked Move Energy", widget="pb_move_energy")
        self.state["timer"].stop()
        self.state["fire"]()

        [entry] = self.snapshots()
        self.assertEqual(entry["where"], "Energy Change")
        for group in ("ugap", "dcm", "m1_hcm", "m2_hfm", "vms", "beam"):
            self.assertIn(group, entry["positions"])

    def test_ignores_other_tabs_and_non_motion_entries(self):
        self.go("tab_user_setup")
        gui_activity_log.log_event(self.log, "status", "dsx moved by 1 um to 2.0000 (reached)")
        self.go("scan_tab")
        gui_activity_log.log_event(self.log, "click", "clicked Plot", widget="pb_plot")
        gui_activity_log.log_event(self.log, "status", "Scan plan and scan info copied to the clipboard")
        self.assertFalse(self.state["timer"].isActive())
        self.state["fire"]()
        self.assertEqual(self.snapshots(), [])

    def test_moving_on_another_tab_records_the_first_tab_immediately(self):
        self.go("alignment_tab")
        gui_activity_log.log_event(self.log, "status", "OSA Y moved OUT")
        self.go("scan_tab")
        gui_activity_log.log_event(self.log, "click", "clicked + (pb_move_dsx_pos)", widget="pb_move_dsx_pos")
        self.state["timer"].stop()
        self.state["fire"]()

        self.assertEqual(sorted(e["where"] for e in self.snapshots()), ["Alignment", "Data Aquisition"])

    def test_screenshot_saved_with_positions_on_alignment_and_energy(self):
        entries = self.move_and_settle("alignment_tab") + self.move_and_settle("energy")[1:]
        self.assertEqual(len(entries), 2)
        for entry, tab in zip(entries, ("alignment_tab", "energy")):
            path = entry["screenshot"]
            self.assertTrue(path.startswith(self.folder.name) and path.endswith(f"_{tab}.jpg"))
            self.assertEqual((QtGui.QImage(path).width(), QtGui.QImage(path).height()), (4, 6))
            self.assertIn(f"screenshot       {path}", entry["table"])

    def test_no_screenshot_when_unticked_in_training_or_on_data_acquisition(self):
        self.tabs.findChild(QtWidgets.QCheckBox, "cb_alignment_screenshots").setChecked(False)
        self.move_and_settle("alignment_tab")
        self.training = True
        self.move_and_settle("energy")
        entries = self.move_and_settle("scan_tab")
        self.assertEqual(len(entries), 3)
        self.assertEqual(self.grabs, 0)
        self.assertTrue(all("screenshot" not in e for e in entries))

    def test_config_tabs_and_buttons_exist_in_the_gui(self):
        root = ET.parse(os.path.join(HERE, "ui_files", "hxn_gui_v3_wide.ui")).getroot()
        main = next(w for w in root.iter("widget") if w.get("name") == "HXN_GUI_tabs")
        pages = {page.get("name"): page for page in main.findall("widget")}
        self.assertLessEqual(set(CONFIG["tabs"]), set(pages))
        for name, box_name in CONFIG["screenshot_checkboxes"].items():
            self.assertTrue(any(w.get("name") == box_name for w in pages[name].iter("widget")))
        for name in CONFIG["tabs"]:
            buttons = [w.get("name") for w in pages[name].iter("widget") if w.get("class") == "QPushButton"]
            self.assertTrue(any(motor_snapshot.is_motion(CONFIG, {"kind": "click", "widget": b}) for b in buttons))


if __name__ == "__main__":
    unittest.main()
