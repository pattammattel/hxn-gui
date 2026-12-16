import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from qtpy import QtCore, QtWidgets, uic

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import anc350_panel

UI_FILE = os.path.join(HERE, "ui_files", "hxn_gui_v3_wide.ui")
PARAMS = {**anc350_panel.load_anc350_config(os.path.join(HERE, "anc350.json")),
          "refresh_after_power_s": [], "refresh_after_reboot_s": []}


class FakeOutlet:
    def __init__(self, state, events, n):
        self.state, self.events, self.n = state, events, n
        self.sel = SimpleNamespace(get=lambda timeout=None: self.state)

    def on(self):
        self.events.append(("on", self.n))
        self.state = "On"

    def off(self):
        self.events.append(("off", self.n))
        self.state = "Off"


class FakeIoc:
    def __init__(self, running, events, n, fail=False):
        self.running, self.events, self.n, self.fail = running, events, n, fail

    def is_running(self, timeout=1.0):
        return self.running

    def reboot(self):
        if self.fail:
            raise TimeoutError("SysReset not connected")
        self.events.append(("reboot", self.n))


class Anc350PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.events, self.asked, self.messages = [], [], []
        self.answer = True
        self.iocs = SimpleNamespace(**{f"ioc{n}": FakeIoc(n != 6, self.events, n) for n in range(1, 9)})
        self.pdu = SimpleNamespace(**{f"outlet{n}": FakeOutlet("Off" if n == 7 else "On", self.events, n)
                                      for n in range(1, 9)})
        self.devices = (self.iocs, self.pdu)
        self.window = QtWidgets.QMainWindow()
        uic.loadUi(UI_FILE, self.window)  # the real .ui: every widget the panel needs must be there
        self.addCleanup(self.window.deleteLater)
        self.panel = anc350_panel.Anc350Panel(PARAMS, lambda: self.devices, self.window, confirm=self.confirm)
        self.panel.message.connect(self.messages.append)

    def confirm(self, parent, title, text, warning):
        self.asked.append((title, text, warning))
        return self.answer

    def settle(self):
        end = time.time() + 5
        while any(t.is_alive() for t in self.panel.threads) and time.time() < end:
            time.sleep(0.01)
        for _ in range(3):
            QtCore.QCoreApplication.processEvents()

    def row(self, n):
        return self.panel.rows[f"ANC350-{n}"]

    def button(self, n, key):
        return self.window.findChild(QtWidgets.QPushButton, f"pb_anc350_{n}_{key}")

    def test_refresh_shows_ioc_and_power_state(self):
        self.panel.refresh()
        self.settle()
        self.assertEqual(self.row(4)["ioc"].text(), "running")
        self.assertEqual(self.row(6)["ioc"].text(), "NOT responding")
        self.assertEqual(self.row(4)["power"].text(), "ON")
        self.assertEqual(self.row(7)["power"].text(), "OFF")
        self.assertEqual(self.row(2)["power"].text(), "not on PDU")
        self.assertEqual(list(self.panel.rows), [f"ANC350-{n}" for n in range(1, 9)])

    def test_power_off_warns_lists_motors_and_needs_confirmation(self):
        self.answer = False
        self.button(4, "power_off").click()
        self.settle()
        self.assertEqual(self.events, [])
        title, text, warning = self.asked[0]
        self.assertTrue(warning)
        self.assertIn("ANC350-4 (PDU outlet 4)", text)
        self.assertIn("mllosa.osax", text)

        self.answer = True
        self.button(4, "power_off").click()
        self.settle()
        self.assertEqual(self.events, [("off", 4)])
        self.assertEqual(self.messages, ["ANC350-4 power is OFF (PDU outlet 4)"])
        self.assertTrue(self.button(4, "power_off").isEnabled())

    def test_power_on_and_reboot_one_controller(self):
        self.button(7, "power_on").click()
        self.button(6, "reboot").click()
        self.settle()
        self.assertEqual(sorted(self.events), [("on", 7), ("reboot", 6)])
        self.assertFalse(self.asked[0][2])
        self.assertIn("ANC350-6 IOC reboot requested; it is restarting", self.messages)

    def test_failed_reboot_is_reported(self):
        self.iocs.ioc3.fail = True
        with patch.object(QtWidgets.QMessageBox, "critical") as critical:
            self.button(3, "reboot").click()
            self.settle()
        self.assertEqual(self.messages, ["ANC350-3 IOC reboot FAILED: SysReset not connected"])
        critical.assert_called_once()

    def test_anc350_2_can_reboot_but_has_no_power_buttons(self):
        self.assertFalse(self.button(2, "power_on").isEnabled())
        self.assertFalse(self.button(2, "power_off").isEnabled())
        self.button(2, "reboot").click()
        self.settle()
        self.assertEqual(self.events, [("reboot", 2)])
        self.assertTrue(self.button(2, "reboot").isEnabled())
        self.assertFalse(self.button(2, "power_on").isEnabled())

    def test_devices_missing_from_session(self):
        self.devices = (None, None)
        with patch.object(QtWidgets.QMessageBox, "warning") as warning:
            self.button(5, "power_off").click()
        self.assertIn("anc350_pdu is not defined", warning.call_args[0][2])
        self.panel.refresh()
        self.settle()
        self.assertEqual(self.row(5)["ioc"].text(), "?")
        self.assertEqual(self.events, [])

    def test_status_read_after_an_action_and_later_only_while_the_tab_is_shown(self):
        reads = []
        with patch.object(anc350_panel, "read_status", lambda *a: reads.append(1) or {}), \
                patch.object(self.panel, "visible", return_value=True):
            self.panel.params = {**PARAMS, "refresh_after_power_s": [0.05]}
            self.button(7, "power_on").click()
            self.spin(0.3)
        self.assertEqual(len(reads), 2)  # right after the action, then once later
        with patch.object(anc350_panel, "read_status", lambda *a: reads.append(1) or {}), \
                patch.object(self.panel, "visible", return_value=False):
            self.button(4, "power_off").click()
            self.spin(0.3)
        self.assertEqual(len(reads), 2)  # tab not on screen: nothing read

    def test_no_new_read_while_one_is_running(self):
        self.panel.reading = True
        with patch.object(self.panel, "_start") as start:
            self.panel.refresh()
        start.assert_not_called()

    def test_controllers_without_motors_in_red(self):
        sheet = lambda n: self.window.findChild(QtWidgets.QLabel, f"lbl_anc350_{n}_motors").styleSheet()
        self.assertIn("#c62828", sheet(2))
        self.assertIn("#c62828", sheet(7))
        self.assertEqual(sheet(4), "")

    def spin(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            QtCore.QCoreApplication.processEvents()
            self.settle()
            time.sleep(0.01)

    def test_tab_follows_filters_and_holds_the_widgets(self):
        tabs = self.window.findChild(QtWidgets.QTabWidget, "tabs_detectors")
        filters = tabs.indexOf(self.window.findChild(QtWidgets.QWidget, "tab_det_filters"))
        self.assertEqual(tabs.tabText(filters + 1), "ANC-350")
        page = tabs.widget(filters + 1)
        self.assertTrue(page.isAncestorOf(self.button(4, "power_off")))
        self.assertTrue(page.isAncestorOf(self.row(8)["ioc"]))
        name = self.window.findChild(QtWidgets.QLabel, "label_anc350_6_name")
        self.assertEqual((name.text(), name.font().bold()), ("ANC350-6", True))
        self.assertIn("Power", self.window.findChild(QtWidgets.QLabel, "label_anc350_header_power").text())
        self.assertEqual(self.window.findChild(QtWidgets.QLabel, "lbl_anc350_6_motors").text(),
                         "mllbs.bsx, mllbs.bsy, smlld.dsx, smlld.dsz, hmll.hth")


if __name__ == "__main__":
    unittest.main()
