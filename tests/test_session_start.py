import os
import sys
import unittest
from unittest.mock import patch

from qtpy import QtWidgets

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import session_start  # noqa: E402


class SessionStartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def alignment(self, typed, ok=True):
        def click_alignment(box):
            box.clickedButton = lambda: next(b for b in box.buttons() if b.text() == session_start.ALIGNMENT_LABEL)
            return 0
        md = {"PI": "Previous user", "data_session": "pass-312345"}
        with patch.object(QtWidgets.QMessageBox, "exec_", click_alignment), \
                patch.object(QtWidgets.QInputDialog, "getText", return_value=(typed, ok)) as ask:
            choice = session_start.ask_session_type(None, md, lambda n: {"title": "x"})
        self.assertEqual(ask.call_args[0][4], "HXN staff")  # default offered
        return choice

    def test_alignment_asks_who_works_and_ignores_the_previous_proposal(self):
        choice = self.alignment("A. Pattammattel")
        self.assertEqual((choice["session_type"], choice["operator"], choice["proposal_num"]),
                         ("alignment", "A. Pattammattel", ""))
        self.assertIn("maintenance", choice["note"])
        self.assertEqual(self.alignment("  ")["operator"], "HXN staff")
        self.assertEqual(self.alignment("x", ok=False)["operator"], "HXN staff")

    def test_what_the_bluesky_session_says(self):
        md = {"data_session": "pass-312345", "PI": "Doe", "sample": "LiNiO2",
              "proposal": {"title": "Battery cathode imaging"}}
        self.assertEqual(session_start.describe_md(md),
                         ("312345", "In the bluesky session now: proposal 312345 · Battery cathode imaging · PI Doe "
                                    "· sample LiNiO2"))
        self.assertEqual(session_start.describe_md({}), ("", "No proposal is set in the bluesky session."))

    def test_look_up_keeps_the_number_when_the_details_are_not_found(self):
        info = {"title": "Battery cathode imaging", "pi_lastname": "Doe"}
        self.assertEqual(session_start.look_up("312345", lambda n: info),
                         (info, "proposal 312345: Battery cathode imaging (PI Doe)"))
        self.assertEqual(session_start.look_up("312345", lambda n: None)[0], None)

        def offline(number):
            raise ConnectionError("no network")
        info, note = session_start.look_up("312345", offline)
        self.assertIsNone(info)
        self.assertIn("could not be looked up (no network)", note)


if __name__ == "__main__":
    unittest.main()
