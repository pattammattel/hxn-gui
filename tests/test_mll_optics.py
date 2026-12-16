import os
import sys
import time
import unittest
from types import SimpleNamespace

from qtpy import QtCore, QtWidgets

HERE = os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui")
sys.path.insert(0, HERE)
import mll_optics

PARAMS = {**mll_optics.load_optics_config(os.path.join(HERE, "mll_optics.json")), "pause_s": 0, "poll_s": 0,
          "settle_s": 0, "start_s": 0, "progress_s": 100}


class FakeMotor:
    """Moves land at target + the next value of `misses` (0 when empty), like a motor that does not return exactly."""

    def __init__(self, name, position, events, misses=()):
        self.name, self.position, self.events, self.misses = name, position, events, list(misses)

    def set_current_position(self, value):
        self.events.append(("zero", self.name, self.position))
        self.position = value

    def move(self, target, wait=True, timeout=None):
        self.events.append(("move", self.name, target))
        self.position = target + (self.misses.pop(0) if self.misses else 0)
        return SimpleNamespace(wait=lambda timeout=None: None)

    def stop(self):
        self.events.append(("stop", self.name, self.position))


class SlowMotor(FakeMotor):
    """Readback moves step_um per read, like an ANC350 still travelling after it said 'done'."""

    def __init__(self, name, position, events, step_um, stuck=False):
        super().__init__(name, position, events)
        self.step, self.stuck, self.target, self._pos = step_um, stuck, position, position

    def move(self, target, wait=True, timeout=None):
        self.events.append(("move", self.name, target))
        self.target = target

    @property
    def position(self):
        if not self.stuck and self._pos != self.target:
            d = self.target - self._pos
            self._pos += max(-self.step, min(self.step, d))
        return self._pos

    @position.setter
    def position(self, value):
        self._pos = value


class SilentMotor(FakeMotor):
    def wait_for_connection(self, timeout=None):
        raise TimeoutError("no answer")


def make_ns(events, positions=None, misses=None):
    positions, misses = positions or {}, misses or {}

    def motor(name, default=0.0):
        return FakeMotor(name, positions.get(name, default), events, misses.get(name, ()))

    checks = []
    ns = {
        "mllbs": SimpleNamespace(bsx=motor("mllbs.bsx"), bsy=motor("mllbs.bsy")),
        "mllosa": SimpleNamespace(osax=motor("mllosa.osax")),
        "vmll": SimpleNamespace(vy=motor("vmll.vy")),
        "hmll": SimpleNamespace(hx=motor("hmll.hx")),
        "fdet1": SimpleNamespace(x=motor("fdet1.x", 0.0)),
        "ssa2": SimpleNamespace(hgap=motor("ssa2.hgap", 2), vgap=motor("ssa2.vgap", 2)),
        "s5": SimpleNamespace(hgap=motor("s5.hgap", 3.5), vgap=motor("s5.vgap", 3.5)),
        "caput": lambda pv, value: events.append(("caput", pv, value)),
        "do_motor_position_checks": lambda d, **kw: checks.append(kw.get("message_string")),
    }
    return ns, checks


class MllOpticsTests(unittest.TestCase):
    def setUp(self):
        self.events, self.messages = [], []
        self.report = self.messages.append

    def test_out_zeroes_motors_within_10_um_then_moves_out(self):
        ns, _ = make_ns(self.events, {"mllbs.bsx": 3.2, "mllbs.bsy": -0.4})
        final = mll_optics.move_out(ns, PARAMS, ["bs"], self.report)

        self.assertEqual(final, {"mllbs.bsx": 500, "mllbs.bsy": -500})
        self.assertEqual(self.events, [("zero", "mllbs.bsx", 3.2), ("zero", "mllbs.bsy", -0.4),
                                       ("move", "mllbs.bsx", 500), ("move", "mllbs.bsy", -500)])

    def test_out_refused_and_nothing_touched_if_any_motor_beyond_10_um(self):
        ns, _ = make_ns(self.events, {"mllbs.bsx": 0.5, "mllbs.bsy": 12.0})
        with self.assertRaisesRegex(mll_optics.Refused, r"mllbs.bsy = 12.00 um"):
            mll_optics.move_out(ns, PARAMS, ["bs"], self.report)
        self.assertEqual(self.events, [])

    def test_in_refused_when_already_in(self):
        for groups, positions in ((["osa"], {"mllosa.osax": 0.4}),
                                  (["bs"], {"mllbs.bsx": 500, "mllbs.bsy": -8.0})):
            ns, _ = make_ns(self.events, positions)
            with self.assertRaisesRegex(mll_optics.Refused, "Already IN, cannot move"):
                mll_optics.move_in(ns, PARAMS, groups, self.report)
        self.assertEqual(self.events, [])

    def test_nanobeam_refused_when_optics_not_out(self):
        ns, _ = make_ns(self.events)
        ns["do_motor_position_checks"] = lambda d, **kw: (_ for _ in ()).throw(ValueError("bsx not close"))
        with self.assertRaises(mll_optics.Refused):
            mll_optics.to_nanobeam(ns, PARAMS, self.report)
        self.assertEqual(self.events, [])

    def test_in_retries_until_within_1_um(self):
        ns, _ = make_ns(self.events, {"mllosa.osax": 2600}, {"mllosa.osax": [2.5, 1.8, 0.4]})
        final = mll_optics.move_in(ns, PARAMS, ["osa"], self.report)

        self.assertEqual(final, {"mllosa.osax": 0.4})
        self.assertEqual([e for e in self.events if e[0] == "move"], [("move", "mllosa.osax", 0)] * 3)
        self.assertIn("reached on try 3", self.messages[-1])

    def test_in_fails_after_3_tries_and_stops(self):
        ns, _ = make_ns(self.events, {"vmll.vy": 500, "hmll.hx": -500}, {"vmll.vy": [3.0, 2.0, 1.5, 0.0]})
        with self.assertRaisesRegex(RuntimeError, r"vmll.vy move FAILED: at \+1.50 um.*after 3 tries"):
            mll_optics.move_in(ns, PARAMS, ["lens"], self.report)
        self.assertEqual(len(self.events), 3)
        self.assertNotIn("hmll.hx", str(self.events))

    def test_lens_out_needs_xrf_detector_clear(self):
        ns, _ = make_ns(self.events, {"fdet1.x": 6.0})
        with self.assertRaisesRegex(ValueError, "XRF detector too close"):
            mll_optics.lens_out(ns, PARAMS, self.report)
        self.assertEqual(self.events, [])

    def test_cam11_refused_before_anything_moves_if_optics_not_at_zero(self):
        ns, _ = make_ns(self.events, {"mllosa.osax": 40.0})
        with self.assertRaisesRegex(ValueError, "mllosa.osax = 40.00 um"):
            mll_optics.to_cam11_view(ns, PARAMS, self.report)
        self.assertEqual(self.events, [])

    def test_cam11_order(self):
        ns, _ = make_ns(self.events, {"fdet1.x": -6.0})
        mll_optics.to_cam11_view(ns, PARAMS, self.report)
        order = [e[1] for e in self.events if e[0] in ("move", "caput")]
        self.assertEqual(order, ["fdet1.x", PARAMS["c_shutter_pv"], "mllbs.bsx", "mllbs.bsy", "mllosa.osax",
                                 "vmll.vy", "hmll.hx", "ssa2.hgap", "ssa2.vgap", "s5.hgap", "s5.vgap"])
        self.assertEqual(ns["fdet1"].x.position, -12.0)
        self.assertEqual(ns["s5"].vgap.position, 7.0)

    def test_nanobeam_closes_shutter_and_slits_before_optics_go_to_zero(self):
        positions = {"mllbs.bsx": 500, "mllbs.bsy": -500, "mllosa.osax": 2600, "vmll.vy": 500, "hmll.hx": -500,
                     "fdet1.x": -12.0}
        ns, checks = make_ns(self.events, positions, {"hmll.hx": [1.7, 0.2]})
        final = mll_optics.to_nanobeam(ns, PARAMS, self.report)

        order = [e[1] for e in self.events if e[0] in ("move", "caput")]
        self.assertEqual(order, [PARAMS["c_shutter_pv"], "ssa2.hgap", "ssa2.vgap", "s5.hgap", "s5.vgap",
                                 "mllbs.bsx", "mllbs.bsy", "mllosa.osax", "vmll.vy", "hmll.hx", "hmll.hx",
                                 "fdet1.x"])
        self.assertEqual(final["hmll.hx"], 0.2)
        self.assertEqual(ns["fdet1"].x.position, -6.0)
        self.assertEqual(ns["ssa2"].hgap.position, 0)
        self.assertEqual(len(checks), 2)
        self.assertNotIn("zero", [e[0] for e in self.events])


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        self.events, self.messages = [], []

    def test_out_waits_for_the_readback_and_reports_progress(self):
        ns, _ = make_ns(self.events)
        ns["mllosa"].osax = SlowMotor("mllosa.osax", 0.0, self.events, step_um=400)
        params = {**PARAMS, "progress_s": 0, "settle_s": 1}
        final = mll_optics.move_out(ns, params, ["osa"], self.messages.append)
        self.assertEqual(final, {"mllosa.osax": 2600})
        self.assertTrue(any("moving: at" in m for m in self.messages))
        self.assertEqual(self.messages[-1], "mllosa.osax moved to 2600.0 um (OUT, reached)")

    def test_motor_that_never_moves_is_stopped_and_flagged_with_its_controller(self):
        ns, _ = make_ns(self.events, {"mllbs.bsx": 500, "mllbs.bsy": -500})
        ns["mllbs"].bsx = SlowMotor("mllbs.bsx", 500.0, self.events, step_um=10, stuck=True)
        with self.assertRaisesRegex(RuntimeError, r"mllbs.bsx did not move .*ANC350-6.*stopped"):
            mll_optics.move_in(ns, {**PARAMS, "start_s": 0.05, "poll_s": 0.01}, ["bs"], self.messages.append)
        self.assertIn(("stop", "mllbs.bsx", 500.0), self.events)
        self.assertEqual([e for e in self.events if e[0] == "move"], [("move", "mllbs.bsx", 0)])  # no retries

    def test_silent_pv_refused_before_anything_moves(self):
        ns, _ = make_ns(self.events)
        ns["mllbs"].bsy = SilentMotor("mllbs.bsy", 0.0, self.events)
        with self.assertRaisesRegex(mll_optics.Refused, r"mllbs.bsy is not responding.*ANC350-6.*Nothing was moved"):
            mll_optics.move_out(ns, PARAMS, ["bs"], self.messages.append)
        self.assertEqual(self.events, [])


class RunInThreadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def run_task(self, task):
        reporter, got = mll_optics.Reporter(), {}
        reporter.message.connect(lambda m: got.setdefault("messages", []).append(m))
        reporter.done.connect(lambda r: got.setdefault("done", r))
        reporter.failed.connect(lambda e: got.setdefault("failed", e))
        mll_optics.run_in_thread(task, reporter)
        end = time.time() + 5
        while "done" not in got and "failed" not in got and time.time() < end:
            QtCore.QCoreApplication.processEvents()
            time.sleep(0.01)
        QtCore.QCoreApplication.processEvents()
        return got

    def test_progress_and_result_reach_the_gui_thread(self):
        got = self.run_task(lambda report: (report("bsx moved to 500.0 um (OUT, reached)"), 42)[1])
        self.assertEqual(got["done"], 42)
        self.assertEqual(got["messages"], ["bsx moved to 500.0 um (OUT, reached)"])

    def test_failure_reaches_the_gui_thread(self):
        def task(report):
            raise RuntimeError("osax move FAILED")
        got = self.run_task(task)
        self.assertIsInstance(got["failed"], RuntimeError)
        self.assertNotIn("done", got)


if __name__ == "__main__":
    unittest.main()
