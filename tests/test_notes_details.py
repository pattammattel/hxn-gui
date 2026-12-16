import atexit
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import gui_activity_log  # noqa: E402
import notes_details  # noqa: E402

LOADED = {"proposal_id": "312345", "title": "Battery cathode imaging", "cycle": "2026-3", "pi_lastname": "Doe",
          "users": [{"name": "Jane Doe", "username": "jdoe"}, {"name": "John Smith", "username": "jsmith"}]}


class ProposalContextTests(unittest.TestCase):
    def test_gui_fields_then_loaded_proposal(self):
        context = notes_details.proposal_context(
            {"proposal_num": "", "pi": "Doe (typed)", "experimenters": "", "sample_or_title": "LiCoO2 #3"}, LOADED)
        self.assertEqual(context, {"proposal_num": "312345", "title": "Battery cathode imaging", "pi": "Doe (typed)",
                                   "cycle": "2026-3", "experimenters": "Jane Doe, John Smith",
                                   "sample_or_title": "LiCoO2 #3"})

    def test_session_metadata_when_the_gui_is_empty(self):
        md = {"data_session": "pass-318888", "cycle": "2026-3", "PI": "Lee", "experimenters": "A, B",
              "sample": "Gold", "proposal": {"title": "Nanowire strain", "pi_name": "Dr Lee"}}
        context = notes_details.proposal_context({}, None, md)
        self.assertEqual(context["proposal_num"], "318888")
        self.assertEqual(context["title"], "Nanowire strain")
        self.assertEqual(context["pi"], "Dr Lee")
        self.assertEqual(context["sample_or_title"], "Gold")

    def test_nothing_known(self):
        self.assertEqual(set(notes_details.proposal_context({}, None, None).values()), {""})


class XrfPlotLogTests(unittest.TestCase):
    def setUp(self):
        self.log = gui_activity_log.start_activity_log()
        atexit.unregister(gui_activity_log.save_activity_log)
        self.folder = tempfile.TemporaryDirectory()
        patcher = patch.object(gui_activity_log, "LOG_DIR", self.folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(plt.close, "all")

    def test_plot_entry_with_result_and_only_the_new_figure_saved(self):
        plt.figure()  # already open before the plot: not saved
        before = notes_details.open_figures()
        plt.figure()
        plt.plot([0, 1], [0, 1])
        record = notes_details.log_xrf_plot(self.log, "erf_fit", [452233], "Cr", "sclr1_ch4",
                                            {"edge": 12.34567, "fwhm_nm": 85.2}, before, "Data Aquisition > Plot")
        self.assertEqual(record["kind"], "plot")
        self.assertEqual(record["message"],
                         "Erf fit (edge): scan 452233, Cr, normalized by sclr1_ch4 -> edge = 12.35, fwhm_nm = 85.2")
        self.assertEqual(record["scan_ids"], [452233])
        self.assertEqual(len(record["figures"]), 1)
        path = record["figures"][0]
        self.assertTrue(path.startswith(self.folder.name) and path.endswith("_452233_Cr_erf_fit.png"))
        self.assertTrue(os.path.getsize(path) > 0)

    def test_no_figures_when_the_plot_opened_none(self):
        record = notes_details.log_xrf_plot(self.log, "line_center", [452234], "Fe", "sclr1_ch4",
                                            {"center": 3.2}, notes_details.open_figures())
        self.assertEqual(record["figures"], [])
        self.assertIn("Line center: scan 452234, Fe", record["message"])


class UiTests(unittest.TestCase):
    def test_alignment_tick_box_next_to_the_proposal_number(self):
        root = ET.parse(os.path.join(HERE, "ui_files", "hxn_gui_v3_wide.ui")).getroot()
        layout = next(l for l in root.iter("layout") if l.get("name") == "gb_create_user_grid_2")
        self.assertIn("cb_alignment_time", [w.get("name") for w in layout.iter("widget")])


if __name__ == "__main__":
    unittest.main()
