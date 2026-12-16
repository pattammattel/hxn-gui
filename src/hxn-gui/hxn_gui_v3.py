"""
 __Author__: Ajith Pattammattel
 Original Date:06-23-2020
 Last Major Update: 10-01-2026
 """

import os
import sys
import subprocess
import time
import threading
import webbrowser
import pyqtgraph as pg
import xraydb
import json
import html
import inspect
import re
import textwrap
import sys
import glob
import copy
# hxn_data_transfer star-imports the datetime class; import it the same way so it can't shadow a module.
from datetime import datetime, timedelta
import traceback
import logging

# basic logger functionality
log = logging.getLogger(__name__)
handler = logging.StreamHandler(stream=sys.stdout)
log.addHandler(handler)

from epics import caget, caput, Motor, PV as EpicsPV
from collections import deque


from qtpy import QtWidgets, QtCore, QtGui, uic
try:
    from qtpy import QtTest
except ImportError:
    QtTest = None
from qtpy.QtWidgets import QMessageBox, QFileDialog, QApplication, QLCDNumber, QLabel, QErrorMessage, QPushButton, QCheckBox, QProgressDialog
from qtpy.QtCore import QObject, QTimer, QThread, Signal as pyqtSignal, Slot as pyqtSlot, QRunnable, QThreadPool, QDate, QTime, Qt

#import custom functions
from HXNSampleExchange import *
from hxn_data_transfer import *
HXNSampleExchanger = SampleExchangeProtocol()
from utilities import *
from element_lines import *
from mll_tomo_gui import *
from live_xrf_stack import XrfStackViewer, get_all_xrf_roi_data, get_diff_sum_map, get_scan_extent
import attenuator_calc
from attenuator_plot import make_attenuation_panel
from gui_activity_log import (start_activity_log, log_event, log_error, watch_widgets, watch_status_bar,
                              save_activity_log, copy_log_to_clipboard, install_error_capture, connect_comment_box,
                              widget_location)
import utilities
import screenshots
import scan_autolog
import training_mode
import motor_snapshot
import mll_optics
import notes_details
import notes_launcher
import session_start
from anc350_panel import Anc350Panel, load_anc350_config
from foil_wheel_widget import FoilWheelWidget
from scan_progress import ScanProgress
from qserver_monitor import QServerMonitor
from roi_planner_tab import add_roi_planner_tab
# from ui_files.hxn_gui_v3_ui import Ui_window  # Import compiled UI (fallback)
ui_path = os.path.dirname(os.path.abspath(__file__))
ui_file_path = os.path.join(ui_path, 'ui_files', 'hxn_gui_v3_wide.ui')
style_path = os.path.join(os.path.dirname(ui_path),'uswds_style.qss')
profiles_path = os.path.join(ui_path, 'microscope_profiles.json')
tooltips_path = os.path.join(ui_path, 'tooltips.json')

# Sample exchange: refuse pumping below / venting above these chamber pressures
CHAMBER_PRESSURE_PV = "XF:03IDC-VA{VT:Chm-CM:1}P-I"
PUMPED_PRESSURE_THRESHOLD = 260
VENTED_PRESSURE_THRESHOLD = 700
button_plans_path = os.path.join(ui_path, 'button_plans.json')
MICROSCOPE_MODES = ("ZP", "MLL")
# Attenuator toggle buttons (gb_attenuators) -> (filter bank in the bsui session, thickness in um).
# Materials and thicknesses live in attenuator_calc.FILTER_BANKS; keep them in step with HxnFilterBank.
ATTENUATOR_BUTTONS = {f"pb_{bank}_{t}": (bank, t)
                      for bank, info in attenuator_calc.FILTER_BANKS.items() for t in info["thicknesses_um"]}
ATTENUATOR_READBACK_MS = 1500  # wait after a click before reading the Status PVs
EIGER_FILTERS = ("a", "b", "c")  # eiger_filters channels (ioLogic DO:2, DO:3, DO:5)
EIGER_FILTER_TIMEOUT_S = 5.0   # readback must match within this, as IoLogicChannel.set_state
EIGER_FILTER_POLL_MS = 100
ATTENUATOR_STEP_MS = 500  # gap between commands in Insert All / Remove All, as in HxnFilterBank.remove_all

# JSON scan tabs (Tomography, Diffraction): widgets live in the .ui and are named
# <kind>__<group>__<key> after their JSON path; buttons follow pb_<kind>_import, pb_run_<kind>_json, etc.
tomo_defaults_path = os.path.join(ui_path, 'json_plans', 'tomo_default_params.json')
diff_defaults_path = os.path.join(ui_path, 'json_plans', 'diff_default_params.json')
JSON_SCAN_NUMBER_LIST_KEYS = {"add_angles", "remove_angles", "custom_angle_list"}
# Editing the tomo 2D scan prefills the 1D align scans: wider range at the same step size, longer dwell.
TOMO_ALIGN_RANGE_SCALE = 1.5
TOMO_ALIGN_DWELL_SCALE = 4
# Rough per-angle overhead (theta move, shutter, plan sleeps, PDF); tune from real scans.
JSON_SCAN_OVERHEAD_PER_ANGLE_S = 30
# runtime_keys are owned by the plan once it starts (angles are fixed; tomo th/y_init are measured),
# so Apply Changes never overwrites them mid-scan.
JSON_SCAN_TABS = {
    "tomo": {"title": "Tomo", "defaults": tomo_defaults_path, "sender": "send_tomo_json_to_queue",
             "plan": "run_tomo_json", "n_fly_motors": 3,
             "runtime_keys": ("th_init", "y_init", "stop_iter", "pause_scan", "angle_info")},
    "diff": {"title": "Diff", "defaults": diff_defaults_path, "sender": "send_diff_json_to_queue",
             "plan": "run_diff_json", "n_fly_motors": 2,
             "runtime_keys": ("stop_iter", "pause_scan", "angle_info", "custom_angle_list")},
}

# Tooltip text for any widget lives in tooltips.json (see its _about entry), not in code.
det_and_camera_names_motion = ['cam11','merlin','eiger']
det_and_camera_names_data = ['cam11','merlin1','merlin2','eiger1']

# Elements ordered by approximate Earth's-crust abundance (Na onward), used to
# auto-populate the XRF list with the most likely elements for a given energy.
ABUNDANCE_ORDER = [
    # Na, Mg, Al dropped (detector sensitivity too low); Ar kept as it is
    # always visible from air.
    "Si", "Fe", "Ca", "K", "Ti", "P", "Mn",
    "Ba", "Sr", "S", "Zr", "Cl", "Ar", "V", "Cr", "Rb", "Ni", "Zn",
    "Ce", "Cu", "Y", "La", "Nd", "Co", "Sc", "Nb", "Ga", "Pb",
    "Th", "Pr", "Sm", "Gd", "Dy", "Cs", "Hf", "As", "U", "Sn",
    "W", "Mo", "Br", "Yb", "Er", "Ho", "Eu", "Tb", "Tm", "Lu",
    "I", "Tl", "Cd", "Sb", "Bi", "In", "Hg", "Ag", "Se", "Ge",
    "Te", "Pd", "Pt", "Ru", "Rh", "Au", "Re", "Ir", "Os", "Ta",
]

# Offline mode: provide dummy motors/detectors so the GUI can launch without
# the beamline collection profile that normally injects these as globals.
OFFLINE_MODE = "--offline" in sys.argv


class DummyMotor:
    """Stand-in for an ophyd motor with just the attributes the GUI reads."""

    def __init__(self, name):
        self.name = name
        self.prefix = f"SIM:{name}"
        self._position = 0.0

    @property
    def position(self):
        return self._position

    def move(self, value, *args, **kwargs):
        self._position = float(value)

    def set(self, value, *args, **kwargs):
        self._position = float(value)

    def __repr__(self):
        return f"DummyMotor({self.name!r})"


class DummyDetector:
    """Stand-in for an ophyd detector; only its name is read by the GUI."""

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"DummyDetector({self.name!r})"


if OFFLINE_MODE:
    print("Running in OFFLINE mode: using dummy motors/detectors (no hardware).")
    zpssx = DummyMotor("zpssx")
    zpssy = DummyMotor("zpssy")
    zpssz = DummyMotor("zpssz")
    dssx = DummyMotor("dssx")
    dssy = DummyMotor("dssy")
    dssz = DummyMotor("dssz")
    zpsth = DummyMotor("zpsth")
    dsth = DummyMotor("dsth")
    fs = DummyDetector("fs")
    xspress3 = DummyDetector("xspress3")
    merlin1 = DummyDetector("merlin1")
    dets_fast = [xspress3]
    dets_fast_merlin = [xspress3, merlin1]
    dets_fast_fs = [fs, xspress3]


class ReorderableListWidget(QtWidgets.QListWidget):
    """QListWidget that emits `reordered` after an internal drag-and-drop move."""
    reordered = pyqtSignal()

    def dropEvent(self, event):
        super().dropEvent(event)
        self.reordered.emit()


# class Ui(QtWidgets.QMainWindow, Ui_window):  # Multiple inheritance with compiled UI (fallback)
class Ui(QtWidgets.QMainWindow):

    def __init__(self):
        super(Ui, self).__init__()

        print("Loading UI... Please wait")
        # Load .ui file directly (recommended for rapid iteration)
        uic.loadUi(ui_file_path, self)
        print("UI File loaded")

        # Make the window adapt to the current display size
        #self._make_window_responsive()
        
        # Fallback: Use compiled UI with multiple inheritance
        # from ui_files.hxn_gui_v3_ui import Ui_window
        # super(Ui, self).__init__()
        # self.setupUi(self)
        # print("UI File loaded (compiled)")
        
        # Set default thread settings (all disabled by default)
        self.thread_settings = {
            'live_update': True,
            'scan_status': True,
            'pump_update': True,
            'flytube_pressure': True
        }
        # Motion notifier for jog operations (non-blocking motor moves)
        try:
            from scripts_to_test import MotionNotifier
            self.motion_notifier = MotionNotifier()
            self.motion_notifier.message.connect(self.statusbar.showMessage)
        except ImportError:
            self.motion_notifier = None
        # Background threads poll EPICS PVs; skip them entirely with no hardware.
        if OFFLINE_MODE:
            self.thread_settings = {key: False for key in self.thread_settings}
        print(f"Thread settings: {self.thread_settings}")
        # Global stylesheet (incl. QGroupBox title spacing); uncomment to enable.
        # with open(style_path, "r") as f:
        #     self.setStyleSheet(f.read())

        # self.fly_motor_dict = {'zpssx': zpssx,
        #                        'zpssy': zpssy,
        #                        'zpssz': zpssz,
        #                        'dssx': dssx,
        #                        'dssy': dssy,
        #                        'dssz': dssz}

        # Fly motors, tabs and checkboxes come from microscope_profiles.json.
        self.microscope_profiles = self._load_microscope_profiles()
        self._setup_microscope_selector()
        self.apply_microscope_mode(self.microscope_profiles["active"])

        # self.fly_det_dict = {'dets1': dets1,
        #                      'dets2': dets2,
        #                      'dets3': dets3,
        #                      'dets4': dets4,
        #                      'dets_fs': dets_fs}

        self.fly_det_dict = {'dets_fast': dets_fast,
                             'dets_fast_merlin': dets_fast_merlin,
                             'dets_fast_fs': dets_fast_fs}

        # self.fly_det_dict = {'dets1': "[fs,xspress3,eiger2]",
        #                      'dets2': "[fs,xspress3,merlin1]",
        #                      'dets3': "[fs,xspress3,eiger2,merlin1]",
        #                      'dets4': "[fs,xspress3,merlin2]",
        #                      'dets_fs': "[fs,xspress3]"}

        self.cb_dets.addItems([det_name for det_name in self.fly_det_dict.keys()])
        self.cb_det_list_mosaic.addItems([det_name for det_name in self.fly_det_dict.keys()])

        print("Connecting signal handlers...")
        self.connect_flyscan_signals()
        QApplication.processEvents()
        
        self.connect_user_setup_signals()
        QApplication.processEvents()
        
        self.connect_shutters()
        self.connect_plotting_controls()
        self.connect_energy_change()
        QApplication.processEvents()
        
        self.connect_mll_stages()
        self.connect_zp_stages()
        QApplication.processEvents()
        
        self.connect_detectors_and_cameras()
        self.connect_sample_exchange()
        QApplication.processEvents()
        
        self.connect_alignment_tools()
        self.connect_sample_pos_widgets()
        self.connect_advanced_scans()
        self.build_json_live_views()
        self.roi_planner = add_roi_planner_tab(self, db=globals().get("db"), rm=globals().get("RM"))
        self.load_tooltips()
        self.load_button_plans()
        self.build_json_scan_tabs()
        QApplication.processEvents()
        
        self.set_input_validators()
        self.connect_troubleshooting()
        QApplication.processEvents()
        
        print("Signal handlers connected")

        # Log tab: record user actions; saved as .jsonl when the GUI closes (see gui_activity_log.py)
        self.activity_log = start_activity_log(self.pte_log, context_fn=self._activity_log_context)
        connect_comment_box(self.activity_log, self.le_log_comment, self.pb_add_log_comment)  # before watch_widgets
        n_watched = watch_widgets(self.activity_log, self)
        watch_status_bar(self.activity_log, self.statusbar)
        install_error_capture(self.activity_log)  # uncaught exceptions and warnings, with tracebacks
        # every RunEngine run: scan ID, RE script, parameters -> Log tab + scans_<date>.jsonl (autolog)
        # beamline snapshot list (MLL motors, IC3, energy, ...) shared with training mode
        snapshot_pvs = None if OFFLINE_MODE else training_mode.load_training_config(
            os.path.join(ui_path, "training_mode.json"))["pv_names"]
        self.scan_log = scan_autolog.start_scan_log(self.activity_log, globals().get("RE"), pv_names=snapshot_pvs)
        scan_autolog.watch_qserver(self.scan_log, globals().get("RM"))  # QServer submissions + finished items
        # after a motor move on Alignment / Energy Change / Data Aquisition: log all motors of that tab + energy, ICs
        # (plus a screenshot on Alignment / Energy Change if their checkbox is ticked; training mode takes its own)
        self.motor_snapshots = None if OFFLINE_MODE else motor_snapshot.start_motor_snapshots(
            self.activity_log, self.HXN_GUI_tabs,
            motor_snapshot.load_snapshot_config(os.path.join(ui_path, "motor_snapshot.json")),
            skip_screenshot=lambda: getattr(self, "training_state", None) is not None)
        utilities.ERROR_REPORT_HOOKS.append(  # every error dialog (show_error_message_box etc.)
            lambda action, exc, report: log_error(self.activity_log, f"{action}: {type(exc).__name__}: {exc}", report))
        self.pb_copy_log.clicked.connect(lambda: copy_log_to_clipboard(self.activity_log))
        # Beamline notes (auto-beamline-notetaker, its own pixi env): button, and on close / restart
        self.notes_params = notes_launcher.load_launcher_config(os.path.join(ui_path, "notetaker.json"))
        self.notes_relay = notes_launcher.make_relay(self)
        self.notes_relay.done.connect(self._notes_done)
        self.pb_make_notes.clicked.connect(lambda: self.make_beamline_notes(open_browser=True))
        self._notes_busy, self._notes_open, self._notes_seen = False, False, 0
        self._notes_last_change = time.time()
        self.notes_timer = QTimer(self, interval=int(self.notes_params["refresh_minutes"] * 60000))
        self.notes_timer.timeout.connect(self._notes_tick)
        self.cb_live_notes.toggled.connect(self._set_live_notes)
        self.activity_log["listeners"].append(self._notes_wake)
        QTimer.singleShot(800, self.ask_session_type)  # alignment or proposal, then the notes start
        print(f"Activity log: watching {n_watched} widgets")

        

        # close/reload the application
        self.actionClose_Application.triggered.connect(self.close_application)
        self.actionRestart.triggered.connect(self.reload_gui)
        self.actionExit.triggered.connect(self.close_application)
        self.actionCopy_GUI_Screenshot.triggered.connect(self.copy_gui_screenshot)
        self.training_state = None
        self.actionTraining_Mode.toggled.connect(self.set_training_mode)

        #some initializations
        print("Initializing GUI parameters...")
        self.active_folder = "/data/users/current_user"
        self.client = webbrowser.get('firefox')
        # Per-url time until which the "open camera?" prompt is suppressed
        # (set when the user ticks "don't ask again"); see _open_cam_page.
        self._cam_page_suppressed_until = {}
        self.live_plot_worker_thread = QThread()
        
        print("Running initParams()...")
        try:
            self.initParams()
        except Exception as exc:
            print(f"Warning during initParams: {exc}")
            # Set some defaults to prevent crashes
            self.scan_plan = ""
        QApplication.processEvents()
        
        print("Creating PV dictionaries...")
        self.create_live_pv_dict()
        QApplication.processEvents()
        
        self.create_pump_pv_dict()
        QApplication.processEvents()
        
        print("Deferring background thread startup...")
        # Use QTimer to start threads after GUI is fully loaded
        # This prevents blocking during initialization
        if any(self.thread_settings.values()):
            QTimer.singleShot(2000, self._start_background_threads)
            print("  Background threads will start in 2 seconds...")
        else:
            print("  All background threads disabled by user")
        
        print("Showing window...")
        self.show()
        QApplication.processEvents()
        #self._fit_window_to_screen()
        print("GUI initialization complete!")
        print("Window should be visible and responsive now")
    
    def _load_microscope_profiles(self):
        with open(profiles_path, "r") as f:
            profiles = json.load(f)
        # Catch widgets renamed/removed in Designer at startup, not mid-switch.
        problems = []
        for mode in MICROSCOPE_MODES:
            for tabs_name, page_name in profiles[mode]["pages"].items():
                tabs = self.findChild(QtWidgets.QTabWidget, tabs_name)
                page = self.findChild(QtWidgets.QWidget, page_name)
                if tabs is None or page is None or tabs.indexOf(page) < 0:
                    problems.append(f"{mode}: page '{page_name}' in '{tabs_name}'")
            for name in profiles[mode]["checked"]:
                if self.findChild(QtWidgets.QAbstractButton, name) is None:
                    problems.append(f"{mode}: button '{name}'")
        if problems:
            raise ValueError("microscope_profiles.json references unknown widgets:\n"
                             + "\n".join(problems))
        return profiles

    def _setup_microscope_selector(self):
        selector = QtWidgets.QWidget(self)
        layout = QtWidgets.QHBoxLayout(selector)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.addWidget(QLabel("Microscope:"))
        self.cb_microscope_mode = QtWidgets.QComboBox()
        self.cb_microscope_mode.addItems(MICROSCOPE_MODES)
        self.cb_microscope_mode.setCurrentText(self.microscope_profiles["active"])
        self.cb_microscope_mode.textActivated.connect(self.switch_microscope_mode)
        layout.addWidget(self.cb_microscope_mode)
        self.menubar.setCornerWidget(selector, Qt.TopRightCorner)

    @show_error_message_box
    def switch_microscope_mode(self, mode):
        current = self.microscope_profiles["active"]
        # Keep the selector on the current mode until the switch succeeds.
        self.cb_microscope_mode.setCurrentText(current)
        if mode == current:
            return
        if not self._re_is_idle():
            QMessageBox.critical(self, "Switch Microscope",
                                 "Cannot switch microscope while a scan is in progress.")
            return
        choice = QMessageBox.question(
            self, "Switch Microscope",
            f"Switch the GUI from {current} to {mode}?\n\n"
            f"The {current} tabs will be hidden, and this choice is saved "
            f"for future sessions.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            return

        self.apply_microscope_mode(mode)
        self.cb_microscope_mode.setCurrentText(mode)
        self.microscope_profiles["active"] = mode
        for kind in JSON_SCAN_TABS:
            self.update_json_scan_summary(kind)
        with open(profiles_path, "w") as f:
            json.dump(self.microscope_profiles, f, indent=2)

    def apply_microscope_mode(self, mode):
        profile = self.microscope_profiles[mode]
        # Motors are injected by the beamline profile; check before touching the UI.
        missing = [m for m in profile["fly_motors"] + [profile["th_motor"]] if m not in globals()]
        if missing:
            raise ValueError(f"{mode} motors are not defined in this session: {missing}")

        for tabs_name, page_name in profile["pages"].items():
            tabs = self.findChild(QtWidgets.QTabWidget, tabs_name)
            page = self.findChild(QtWidgets.QWidget, page_name)
            tabs.setTabVisible(tabs.indexOf(page), True)
            tabs.setCurrentWidget(page)
        # Hide the other microscope's pages so its stages can't be driven by mistake.
        for other in MICROSCOPE_MODES:
            if other == mode:
                continue
            for tabs_name, page_name in self.microscope_profiles[other]["pages"].items():
                tabs = self.findChild(QtWidgets.QTabWidget, tabs_name)
                page = self.findChild(QtWidgets.QWidget, page_name)
                tabs.setTabVisible(tabs.indexOf(page), False)

        for name, state in profile["checked"].items():
            self.findChild(QtWidgets.QAbstractButton, name).setChecked(state)

        self.fly_motor_dict = {m: globals()[m] for m in profile["fly_motors"]}
        for cb in (self.cb_motor1, self.cb_motor2):
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(list(self.fly_motor_dict))
            cb.blockSignals(False)
        self.cb_motor2.setCurrentIndex(1)
        self.update_manual_roi_box(mode)
        self.statusbar.showMessage(f"Microscope mode: {mode}")

    def _make_window_responsive(self):
        # The .ui is designed at a fixed size; wrap the central widget in a
        # scroll area so oversized content stays reachable on smaller displays.
        central = self.takeCentralWidget()
        if central is not None:
            scroll = QtWidgets.QScrollArea(self)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            scroll.setWidget(central)
            self.setCentralWidget(scroll)

        # Let the window shrink below the design size once wrapped.
        self.setMinimumSize(0, 0)

    def _fit_window_to_screen(self):
        # Run after show() so screen and frame geometry are reliable, then
        # clamp the window to the available area and centre it.
        screen = self.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry()
        frame_extra_w = self.frameGeometry().width() - self.width()
        frame_extra_h = self.frameGeometry().height() - self.height()
        width = min(self.width(), available.width() - frame_extra_w)
        height = min(self.height(), available.height() - frame_extra_h)
        self.resize(width, height)
        x = available.x() + (available.width() - self.frameGeometry().width()) // 2
        y = available.y() + (available.height() - self.frameGeometry().height()) // 2
        self.move(max(available.x(), x), max(available.y(), y))

    def _start_background_threads(self):
        """Start background threads after GUI is fully loaded"""
        print("Starting background threads (based on user settings)...")
        
        # Try each thread individually with error handling
        # This prevents one failing thread from blocking others
        
        # Live update thread - often causes issues if PVs unavailable
        if self.thread_settings.get('live_update', False):
            try:
                print("  Attempting to start live update thread...")
                self.liveUpdateThread()
                print("  Live update thread started")
            except Exception as exc:
                print(f"  Warning: Could not start live update thread: {exc}")
        else:
            print("  Live update thread disabled by user")
        
        # Scan status thread
        if self.thread_settings.get('scan_status', False):
            try:
                print("  Attempting to start scan status thread...")
                self.scanStatusThread()
                print("  Scan status thread started")
            except Exception as exc:
                print(f"  Warning: Could not start scan status thread: {exc}")
        else:
            print("  Scan status thread disabled by user")
        
        # Pump update thread
        if self.thread_settings.get('pump_update', False):
            try:
                print("  Attempting to start pump update thread...")
                self.pump_update_thread()
                print("  Pump update thread started")
            except Exception as exc:
                print(f"  Warning: Could not start pump update thread: {exc}")
        else:
            print("  Pump update thread disabled by user")
        
        # Flytube pressure status
        if self.thread_settings.get('flytube_pressure', False):
            try:
                print("  Attempting to start flytube pressure thread...")
                self.flytube_pressure_status()
                print("  Flytube pressure thread started")
            except Exception as exc:
                print(f"  Warning: Could not start flytube pressure thread: {exc}")
        else:
            print("  Flytube pressure thread disabled by user")
        
        print("Background thread initialization complete")

    def reload_gui(self):
        """Restarts gui"""
        self._save_activity_log("GUI restarted")  # execl replaces the process, so closeEvent never runs
        print(sys.executable)
        print(sys.argv)
        os.execl(sys.executable,sys.executable, '/nsls2/conda/envs/2023-1.0-py310-tiled/bin/ipython',
                                                '--profile=collection',
                                                '--IPCompleter.use_jedi=False',
                                              sys.argv[0])

    def set_input_validators(self):
        #number only validator
        only_int_le = QtGui.QIntValidator(-9999999,9999999)
        self.le_sid_position_zp.setValidator(only_int_le)
        self.le_sid_position_mll.setValidator(only_int_le)
        self.le_plot_sd.setValidator(only_int_le)

        #proposal number validator - exactly 6 digits
        reg_ex_proposal = QtCore.QRegularExpression("^\\d{6}$")
        proposal_validator = QtGui.QRegularExpressionValidator(reg_ex_proposal)
        self.le_proposal_num.setValidator(proposal_validator)

        #text only validator for xrf elem
        reg_ex_xrf = QtCore.QRegularExpression("[A-Za-z]+")
        only_lett_le = QtGui.QRegularExpressionValidator(reg_ex_xrf)
        #self.le_roi_elems.setValidator(only_lett_le)
        #self.le_live_elems.setValidator(only_lett_le)
        #self.le_line_elem.setValidator(only_lett_le)

    def connect_advanced_scans(self):
        #advanced scans

        #qserver connection controls
        self.pb_start_qserver.clicked.connect(lambda:self.start_qserver())
        self.pb_start_qmonitor.clicked.connect(lambda:self.start_qmonitor())
        self.pb_open_bsui_env.clicked.connect(lambda:self.open_bsui_env())
        self.pb_close_bsui_env.clicked.connect(lambda:self.close_bsui_env())
        self.pb_destroy_bsui_env.clicked.connect(lambda:self.destroy_bsui_env())
        self.pb_update_bsui_env.clicked.connect(lambda:self.update_bsui_env())
        self.pb_show_qserver_status.clicked.connect(lambda:self.show_qserver_status())

        # Threaded heartbeat: a toggle that polls QServer and drives a status light.
        self.qserver_heartbeat_thread = None
        self.pb_qserver_heartbeat.toggled.connect(self.toggle_qserver_heartbeat)
        # Show QServer status from startup; the button still turns it off.
        self.pb_qserver_heartbeat.setChecked(True)
        # QMonitor-style tab (bluesky-widgets panels) plus live console (needs --zmq-publish-console ON).
        self.qserver_monitor = QServerMonitor(self, globals().get("RM"))
        self.qserver_monitor.start()

    @show_error_message_box
    def start_qserver(self):
        # A reachable RM.status() means the RE Manager is already running;
        # launching a second instance fails, so confirm before proceeding.
        try:
            RM.status()
            already_running = True
        except RM.RequestTimeoutError:
            already_running = False

        if already_running:
            choice = QMessageBox.question(
                self, "QServer Already Running",
                "QServer (RE Manager) appears to be already running. Starting "
                "another instance will fail.\n\nDo you really want to start it "
                "anyway?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if choice != QMessageBox.Yes:
                return

        self._launch_qserver()

    def _launch_qserver(self):
        # QServer (RE Manager) runs as a separate process started by the
        # run-queue-server shell script; launch it in its own terminal tab.
        subprocess.Popen(
            ["gnome-terminal", "-t", "QServer", "--tab", "-e",
             "run-queue-server", "--active"])

    @show_error_message_box
    def start_qmonitor(self):
        # run-queue-monitor opens its own Qt GUI; launch it in a new terminal
        # window (--tab can silently fail when no gnome-terminal window exists).
        subprocess.Popen(
            ["gnome-terminal", "-t", "QMonitor", "--window", "-e",
             "run-queue-monitor", "--active"])
        QMessageBox.information(
            self, "QMonitor Started",
            "The QMonitor GUI is opening.\n\n"
            "1. Click \"Connect\" in the QMonitor window first.\n"
            "2. Then open the environment (Environment \u2192 Open) to "
            "activate it.")

    @show_error_message_box
    def open_bsui_env(self):
        self._qserver_request(RM.environment_open, "Open BSUI Env")

    @show_error_message_box
    def close_bsui_env(self):
        self._qserver_request(RM.environment_close, "Close BSUI Env")

    @show_error_message_box
    def destroy_bsui_env(self):
        self._qserver_request(RM.environment_destroy, "Destroy BSUI Env")

    @show_error_message_box
    def update_bsui_env(self):
        # environment_update only re-syncs the RE reference and plan/device
        # lists from the current namespace; it does NOT re-run the startup
        # files. Closing then reopening re-executes the startup scripts so
        # edits to the startup .py files are picked up.
        choice = QMessageBox.question(
            self, "Reload Environment",
            "Updating re-runs the QServer startup files by closing and then "
            "reopening the worker environment. Any running plan must finish "
            "first.\n\nProceed?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            return

        progress = QProgressDialog(
            "Reloading QServer environment (close then open)...",
            None, 0, 0, self)
        progress.setWindowTitle("Please Wait")
        progress.setWindowModality(Qt.ApplicationModal)
        progress.setCancelButton(None)
        progress.show()
        QApplication.processEvents()

        if RM.status().get("worker_environment_exists", False):
            RM.environment_close()
            RM.wait_for_idle()
        RM.environment_open()
        RM.wait_for_idle()

        progress.close()
        status = RM.status()
        QMessageBox.information(
            self, "Reload Environment",
            f"Environment reloaded.\n"
            f"Manager state: {status.get('manager_state', 'unknown')}\n"
            f"Worker environment exists: "
            f"{status.get('worker_environment_exists', False)}")

    def _qserver_request(self, api_call, title):
        # Run a QServer API call and report the returned dict in a message box.
        # When no RE Manager is running the ZMQ layer raises RequestTimeoutError,
        # which show_error_message_box surfaces with the full traceback.
        response = api_call()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle(title)
        box.setText(f"{title} request sent.")
        box.setDetailedText(json.dumps(response, indent=2, default=str))
        box.exec_()

    def _wait_with_progress(self, text, done, timeout_s):
        # Poll done() until it returns True; False on timeout or user cancel.
        progress = QProgressDialog(text, "Cancel", 0, 0, self)
        progress.setWindowTitle("Please Wait")
        progress.setWindowModality(Qt.ApplicationModal)
        progress.show()
        deadline = time.monotonic() + timeout_s
        try:
            while time.monotonic() < deadline:
                QApplication.processEvents()
                if progress.wasCanceled():
                    return False
                if done():
                    return True
                for _ in range(10):
                    QApplication.processEvents()
                    time.sleep(0.1)
            return False
        finally:
            progress.close()

    def _qserver_status_or_none(self):
        try:
            return RM.status()
        except RM.RequestTimeoutError:
            return None

    def _qserver_env_ready(self):
        status = self._qserver_status_or_none() or {}
        return (status.get("worker_environment_exists", False)
                and status.get("manager_state") == "idle")

    def _ensure_qserver_ready(self):
        """Make sure QServer is running with an open worker env, prompting the
        user to start/open them. Returns True when ready for submissions."""
        status = self._qserver_status_or_none()
        if status is None:
            choice = QMessageBox.question(
                self, "QServer Not Running",
                "QServer (RE Manager) is not reachable.\n\n"
                "Start it now and open the BSUI environment?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if choice != QMessageBox.Yes:
                return False
            self._launch_qserver()
            ready = self._wait_with_progress(
                "Starting QServer (RE Manager)...",
                lambda: self._qserver_status_or_none() is not None, timeout_s=120)
            if not ready:
                QMessageBox.warning(self, "QServer",
                                    "QServer did not respond. Check the QServer terminal.")
                return False
            status = RM.status()

        if not status.get("worker_environment_exists", False):
            if status.get("manager_state") != "creating_environment":
                choice = QMessageBox.question(
                    self, "BSUI Environment Closed",
                    "The QServer BSUI environment is not open.\n\nOpen it now?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if choice != QMessageBox.Yes:
                    return False
                RM.environment_open()
            ready = self._wait_with_progress(
                "Opening BSUI environment (running startup files)...",
                self._qserver_env_ready, timeout_s=600)
            if not ready:
                QMessageBox.warning(self, "QServer",
                                    "BSUI environment did not open. Check the QServer terminal.")
                return False
        return True

    @show_error_message_box
    def show_qserver_status(self):
        # RM.status() raises RequestTimeoutError when QServer (RE Manager) is
        # unreachable; offer to start it rather than only showing the error.
        try:
            status = RM.status()
        except RM.RequestTimeoutError:
            choice = QMessageBox.question(
                self, "QServer Not Reachable",
                "Could not communicate with QServer (RE Manager); it may not "
                "be running.\n\nWould you like to start it now?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if choice == QMessageBox.Yes:
                self.start_qserver()
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("QServer Status")
        manager_state = status.get("manager_state", "unknown")
        env_exists = status.get("worker_environment_exists", False)
        items_in_queue = status.get("items_in_queue", "unknown")
        box.setText(
            f"Manager state: {manager_state}\n"
            f"Worker environment exists: {env_exists}\n"
            f"Items in queue: {items_in_queue}")
        box.setDetailedText(json.dumps(status, indent=2, default=str))
        box.exec_()

    def toggle_qserver_heartbeat(self, enabled):
        # Start/stop a background poll of QServer so the light stays live without
        # freezing the GUI.
        if enabled:
            self.qserver_heartbeat_thread = QServerHeartbeat(poll_interval_ms=3000)
            self.qserver_heartbeat_thread.status_update.connect(
                self._on_qserver_heartbeat)
            self.qserver_heartbeat_thread.start()
            self.pb_qserver_heartbeat.setText("Stop Live Status")
        else:
            if self.qserver_heartbeat_thread is not None:
                self.qserver_heartbeat_thread.requestInterruption()
                self.qserver_heartbeat_thread.quit()
                self.qserver_heartbeat_thread.wait(2000)
                self.qserver_heartbeat_thread = None
            self.pb_qserver_heartbeat.setText("Start Live Status")
            self._set_qserver_light("gray", "Live status off", "Live status off")
            self._set_qserver_env(None)

    def _on_qserver_heartbeat(self, reachable, state, env_exists):
        if not reachable:
            self._set_qserver_light(
                "#d83933", f"QServer unreachable ({state})", "unreachable")
            self._set_qserver_env(None)
            return
        # Colour reflects the documented RE Manager manager_state values.
        busy_states = {"starting_queue", "executing_queue", "executing_task"}
        # A tab's scan is over once QServer has been busy since Run and is idle again
        # (finished, stopped after an angle, aborted or failed); reset that tab's scan controls.
        for kind, tab in getattr(self, "json_tabs", {}).items():
            if tab["running_json"] is None:
                continue
            if state in busy_states:
                tab["seen_busy"] = True
            elif state == "idle" and tab.get("seen_busy"):
                self._json_scan_done(kind)
        caution_states = {"initializing", "creating_environment",
                          "closing_environment"}
        if state == "idle":
            color = "#00a91c"
        elif state == "paused":
            color = "#ffbe2e"
        elif state in busy_states:
            color = "#005ea2"
        elif state == "destroying_environment":
            color = "#d83933"
        elif state in caution_states:
            color = "#ffbe2e"
        else:
            color = "#71767a"
        self._set_qserver_light(color, f"QServer: {state}", state)
        self._set_qserver_env(env_exists)

    def _set_qserver_light(self, color, tooltip, state_text):
        self.label_qserver_light.setStyleSheet(f"color: {color}; font-size: 18px;")
        self.label_qserver_light.setToolTip(tooltip)
        self.label_qserver_state.setText(state_text)

    def _set_qserver_env(self, env_exists):
        # env_exists is None when the heartbeat is off or QServer is unreachable.
        if env_exists is None:
            self.label_qserver_env.setText("env: —")
            self.label_qserver_env.setStyleSheet("color: #71767a;")
        elif env_exists:
            self.label_qserver_env.setText("env: open")
            self.label_qserver_env.setStyleSheet("color: #00a91c; font-weight: bold;")
        else:
            self.label_qserver_env.setText("env: closed")
            self.label_qserver_env.setStyleSheet("color: #d83933; font-weight: bold;")

    def runTask(self, task, *args, **kwargs):
        self.pop_up = QMessageBox(self)
        self.pop_up.setWindowTitle("Please Wait")
        self.pop_up.setText("Motion is in progress...")
        self.pop_up.setStandardButtons(QMessageBox.Close)
        self.pop_up.show()

        self.thread = WorkerThread(task, *args, **kwargs)
        self.thread.finished.connect(self.onTaskFinished)
        self.thread.start()

    @pyqtSlot()
    def onTaskFinished(self):
        self.pop_up.setText("Done")
        QtTest.QTest.qWait(1000)
        self.pop_up.close()
        print("popup closed")
        self.thread.quit()

    @show_error_message_box
    def open_mll_tomo_gui(self):
        subprocess.Popen(
            ["gnome-terminal", "-t", "MLL TOMO", "--tab", "-e",
             "run-mll-tomo", "--active"])

        #self.mll_tomo_window = MLLTomoGUI()
        #self.mll_tomo_window.show()

    #tomography and diffraction JSON scan tabs
    def _jw(self, kind, template):
        # Per-tab widget lookup, e.g. _jw("diff", "pb_pause_{}") -> self.pb_pause_diff.
        return getattr(self, template.format(kind))

    def build_json_scan_tabs(self):
        self.json_tabs = {}
        for kind in JSON_SCAN_TABS:
            self._build_json_scan_tab(kind)

        for axis in ("x", "y"):
            for field in ("start", "end", "num"):
                getattr(self, f"tomo__fly2d_scan__{axis}_{field}").valueChanged.connect(
                    lambda _v, a=axis: self._prefill_tomo_align(a))
        self.tomo__fly2d_scan__exposure.valueChanged.connect(
            lambda _v: self._prefill_tomo_align_dwell())

        # Keeps the expected finish times current while the parameters sit unchanged.
        self.json_scan_summary_timer = QTimer(self)
        self.json_scan_summary_timer.timeout.connect(
            lambda: [self.update_json_scan_summary(k) for k in JSON_SCAN_TABS])
        self.json_scan_summary_timer.start(60000)

        # Opening the Tomography tab copies the Data Acquisition fly-scan values into its 2D scan.
        self._tomo_prefill_source = None
        self.HXN_GUI_tabs.currentChanged.connect(self._prefill_tomo_from_flyscan)

    def _prefill_tomo_from_flyscan(self, index):
        if self.HXN_GUI_tabs.widget(index) is not self.tab_tomo or not self.rb_2d.isChecked():
            return
        source = {"det": self.cb_dets.currentText(),
                  "x_start": self.x_start.value(), "x_end": self.x_end.value(), "x_num": self.x_step.value(),
                  "y_start": self.y_start.value(), "y_end": self.y_end.value(), "y_num": self.y_step.value(),
                  "exposure": self.dwell.value()}
        # Copy only when the fly-scan values changed since the last copy, so tomo edits survive tab switches.
        if source == self._tomo_prefill_source:
            return
        self._tomo_prefill_source = source
        for key, value in source.items():
            widget = getattr(self, f"tomo__fly2d_scan__{key}")
            if key == "det":
                if widget.findText(value) >= 0:
                    widget.setCurrentText(value)
            else:
                widget.setValue(value)
        self.statusbar.showMessage("Tomo 2D scan filled from the Data Acquisition fly-scan settings.")

    def _build_json_scan_tab(self, kind):
        defaults_path = JSON_SCAN_TABS[kind]["defaults"]
        with open(defaults_path, "r") as f:
            defaults = json.load(f)
        defaults["pdf_elems"] = self._live_plot_elems()
        widgets = {tuple(w.objectName().split("__")[1:]): w
                   for w in self.findChildren(QtWidgets.QWidget)
                   if w.objectName().startswith(f"{kind}__")}
        tab = {"defaults": defaults, "params": copy.deepcopy(defaults),
               "widgets": widgets, "running_json": None}
        self.json_tabs[kind] = tab
        self._apply_json_scan_tooltips(kind)

        # Catch widgets renamed in Designer at startup rather than on Run.
        problems = []
        for path in widgets:
            value = defaults
            for key in path:
                if not isinstance(value, dict) or key not in value:
                    problems.append(f"{kind}__" + "__".join(path))
                    break
                value = value[key]
        if problems:
            raise ValueError(f"{JSON_SCAN_TABS[kind]['title']} widgets with no matching key in "
                             f"{defaults_path}:\n" + "\n".join(problems))

        widgets[("fly2d_scan", "det")].addItems(list(self.fly_det_dict))
        # Same choices as cb_plot_elem; items read "Fe: ...", the JSON stores "Fe".
        for path, widget in widgets.items():
            if path[-1] == "elem":
                widget.addItems(self.roi_elements)
        self.apply_json_scan_params(kind, defaults)

        for widget in widgets.values():
            if isinstance(widget, QCheckBox):
                signal = widget.toggled
            elif isinstance(widget, QtWidgets.QComboBox):
                signal = widget.currentTextChanged
            elif isinstance(widget, QtWidgets.QLineEdit):
                signal = widget.textChanged
            else:
                signal = widget.valueChanged
            signal.connect(lambda *_, k=kind: self.update_json_scan_summary(k))

        self._jw(kind, "pb_{}_import").clicked.connect(lambda: self.import_json_scan(kind))
        self._jw(kind, "pb_{}_export").clicked.connect(lambda: self.export_json_scan(kind))
        self._jw(kind, "pb_{}_reset").clicked.connect(lambda: self.reset_json_scan_params(kind))
        self._jw(kind, "pb_{}_preview").clicked.connect(lambda: self.preview_json_scan(kind))
        self._jw(kind, "pb_run_{}_json").clicked.connect(
            lambda: self.submit_json_scan_to_qserver(kind, execute=True))
        self._jw(kind, "pb_send_{}_to_queue").clicked.connect(
            lambda: self.submit_json_scan_to_qserver(kind, execute=False))
        # The plans re-read their JSON before each angle; these update the last file sent with Run.
        self._jw(kind, "pb_pause_{}").toggled.connect(
            lambda paused: self.toggle_json_scan_pause(kind, paused))
        self._jw(kind, "pb_stop_{}").clicked.connect(lambda: self.stop_json_scan(kind))
        self._jw(kind, "pb_apply_{}").clicked.connect(lambda: self.apply_json_scan_changes(kind))

    def _placeholder_layout(self, name):
        """
        Layout to put a code-built widget in: the placeholder widget's layout, or the bare layout '<name>_vbox'
        (Designer turns placeholder widgets into bare layouts when a layout is broken and re-applied).

        Args:
            name: placeholder widget name in the .ui, e.g. "w_foil_wheel"

        Returns:
            QLayout

        Raises:
            AttributeError if neither the widget nor '<name>_vbox' is in the .ui
        """
        holder = self.findChild(QtWidgets.QWidget, name)
        if holder is not None and holder.layout() is not None:
            return holder.layout()
        layout = self.findChild(QtWidgets.QLayout, f"{name}_vbox")
        if layout is None:
            raise AttributeError(f"the .ui has neither a '{name}' widget nor a '{name}_vbox' layout")
        return layout

    def _set_help(self, widget, text):
        # Rich text so Qt word-wraps long tooltips; the accessible description serves screen readers.
        widget.setToolTip(f"<p>{html.escape(text)}</p>")
        widget.setAccessibleDescription(text)

    def build_json_live_views(self):
        # Live XRF stack per JSON scan tab; a tab gets one if the .ui has a gb_<kind>_live placeholder.
        self.json_live_views = {}
        for kind in JSON_SCAN_TABS:
            group = self.findChild(QtWidgets.QGroupBox, f"gb_{kind}_live")
            if group is None:
                continue
            # Diffraction: view 1 shows the (slow) summed diffraction intensity instead of an element.
            pinned = ("diff_sum", self._fetch_diff_sum) if kind == "diff" else None
            viewer = XrfStackViewer(kind, fetch=self._fetch_xrf_stack, default_elems=self._live_plot_elems,
                                    pinned=pinned, parent=group)
            group.layout().addWidget(viewer)
            self.json_live_views[kind] = viewer
        # Scan progress (angles done/remaining, finish estimate) under each tab's Scan Summary.
        self.json_progress = {}
        for kind in JSON_SCAN_TABS:
            progress = ScanProgress(kind)
            progress.finished.connect(lambda k=kind: self._json_scan_done(k))
            self.findChild(QtWidgets.QGroupBox, f"groupBox_{kind}_summary").layout().addWidget(progress)
            self.json_progress[kind] = progress

    @staticmethod
    def _fetch_diff_sum(sid):
        # Runs in the loader thread; reads every detector frame, so it is slow for large maps.
        broker = globals().get("db")
        if broker is None:
            raise NameError("db (databroker) is not defined in this session")
        hdr = broker[sid]
        image, _det = get_diff_sum_map(hdr)
        return image, get_scan_extent(hdr)

    @staticmethod
    def _fetch_xrf_stack(sid):
        # Runs in the loader thread; db comes from the bsui session.
        broker = globals().get("db")
        if broker is None:
            raise NameError("db (databroker) is not defined in this session")
        hdr = broker[sid]
        stack, elems = get_all_xrf_roi_data(hdr)
        return stack, elems, get_scan_extent(hdr)

    def load_tooltips(self):
        # Tooltips are help text only, so a missing or broken file must not stop the GUI.
        try:
            with open(tooltips_path, "r", encoding="utf-8") as f:
                self.tooltips = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"  Tooltips not loaded from {tooltips_path}: {exc}")
            self.tooltips = {}
        unknown = []
        for name, text in self.tooltips.get("widgets", {}).items():
            widget = self.findChild(QtWidgets.QWidget, name)
            if widget is None:
                unknown.append(name)
            else:
                self._set_help(widget, text)
        if unknown:
            print(f"  Tooltips for widgets not in the .ui (renamed?): {unknown}")

    def load_button_plans(self):
        # Right-click "Show plan" for buttons listed in button_plans.json; help only, so never fatal.
        try:
            with open(button_plans_path, "r", encoding="utf-8") as f:
                plans = json.load(f).get("buttons", {})
        except (OSError, ValueError) as exc:
            print(f"  Button plans not loaded from {button_plans_path}: {exc}")
            return
        for name, funcs in plans.items():
            button = self.findChild(QtWidgets.QWidget, name)
            if button is None:
                print(f"  button_plans.json: no widget named {name}")
                continue
            button.setContextMenuPolicy(Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, b=button, f=funcs: self._button_plan_menu(b, f, pos))

    def _button_plan_menu(self, button, funcs, pos):
        menu = QtWidgets.QMenu(button)
        menu.addAction("Show plan", lambda: self.show_button_plan(button, funcs))
        menu.exec_(button.mapToGlobal(pos))

    def show_button_plan(self, button, funcs):
        label = button.text().replace("\n", " ").strip() or button.objectName()
        parts = [f"# '{label}' runs, in order: {', '.join(funcs)}",
                 "# 'self.' functions are in the GUI; the others are beamline startup plans.", ""]
        for name in funcs:
            obj = getattr(self, name[5:], None) if name.startswith("self.") else globals().get(name)
            if obj is None:
                parts += [f"# {name}: not defined in this session", ""]
                continue
            obj = inspect.unwrap(obj)
            try:
                lines, start = inspect.getsourcelines(obj)
                where = f"{inspect.getsourcefile(obj)}:{start}"
                body = textwrap.dedent("".join(lines))
            except (OSError, TypeError):
                where, body = "source not available", ""
            parts += [f"# ===== {name}  ({where})", body]
        self._show_text_dialog(f"Plan: {label}", "\n".join(parts), (900, 800))

    def _apply_json_scan_tooltips(self, kind):
        tips = self.tooltips.get("json_scan", {})
        shared, overrides = tips.get("shared", {}), tips.get(kind, {})
        fill = {"kind": kind, "plan": JSON_SCAN_TABS[kind]["plan"],
                "overhead": JSON_SCAN_OVERHEAD_PER_ANGLE_S}
        for path, widget in self.json_tabs[kind]["widgets"].items():
            key = "__".join(path)
            text = overrides.get(key)
            if text is None:
                axis = path[0][0] if path[0] in ("xalign", "yalign") else None
                generic = "__".join(("{axis}align",) + path[1:]) if axis else key
                text = shared.get(generic, "").format(axis=axis)
            if not text:
                continue
            self._set_help(widget, text)
            label = self.findChild(QtWidgets.QLabel, f"label_{kind}__{key}")
            if label is not None:
                self._set_help(label, text)
        for suffix, text in tips.get("groups", {}).items():
            group = self.findChild(QtWidgets.QGroupBox, f"groupBox_{kind}_{suffix}")
            if group is not None:
                self._set_help(group, text.format(**fill))
        for template, text in tips.get("buttons", {}).items():
            button = self.findChild(QtWidgets.QWidget, template.format(**fill))
            if button is not None:
                self._set_help(button, text.format(**fill))

    def _prefill_tomo_align(self, axis):
        start = getattr(self, f"tomo__fly2d_scan__{axis}_start").value()
        end = getattr(self, f"tomo__fly2d_scan__{axis}_end").value()
        num = getattr(self, f"tomo__fly2d_scan__{axis}_num").value()
        center = (start + end) / 2
        half = (end - start) / 2 * TOMO_ALIGN_RANGE_SCALE
        getattr(self, f"tomo__{axis}align__start").setValue(round(center - half, 2))
        getattr(self, f"tomo__{axis}align__end").setValue(round(center + half, 2))
        getattr(self, f"tomo__{axis}align__num").setValue(round(num * TOMO_ALIGN_RANGE_SCALE))

    def _prefill_tomo_align_dwell(self):
        dwell = self.tomo__fly2d_scan__exposure.value() * TOMO_ALIGN_DWELL_SCALE
        self.tomo__xalign__exposure.setValue(dwell)
        self.tomo__yalign__exposure.setValue(dwell)

    @staticmethod
    def _json_scan_angles(kind, params):
        # Mirrors each plan's angle list: run_tomo_json uses linspace, run_diff_json arange.
        # A non-empty diff custom_angle_list replaces start/end/step.
        info = params["angle_info"]
        if params.get("custom_angle_list"):
            return np.array(params["custom_angle_list"], dtype=float)
        if kind == "diff":
            return np.arange(info["start"], info["end"] + info["angle_step"] / 2, info["angle_step"])
        return np.linspace(info["start"], info["end"],
                           int(1 + abs(info["end"] - info["start"]) / info["angle_step"]))

    def _json_scan_seconds(self, kind, p, angle):
        # Mirrors the plans: align scans, then the 2D scan. In tomo the x points shrink with
        # angle unless scaled and 2D COM only runs without x align; diff runs every enabled align.
        scan = p["fly2d_scan"]
        x_num = scan["x_num"]
        if kind == "tomo" and not p["scale_scan_range"]:
            on_x = abs(angle) < p["axis_switch_angle"]
            factor = abs(np.cos(np.radians(angle))) if on_x else abs(np.sin(np.radians(angle)))
            x_num = round(x_num * factor)
        seconds = x_num * scan["y_num"] * scan["exposure"] + JSON_SCAN_OVERHEAD_PER_ANGLE_S
        com = p["align_2d_com"]
        if p["xalign"]["do_align"]:
            seconds += p["xalign"]["num"] * p["xalign"]["exposure"]
        if com["do_align"] and (kind == "diff" or not p["xalign"]["do_align"]):
            seconds += com["x_num"] * com["y_num"] * com["exposure"]
        if p["yalign"]["do_align"]:
            seconds += p["yalign"]["num"] * p["yalign"]["exposure"]
        return seconds

    def flyscan_max_points(self):
        # Limit on x_num * y_num for one fly scan (both microscopes), from microscope_profiles.json.
        return int(self.microscope_profiles["flyscan_max_points"])

    def _json_scan_point_errors(self, params):
        """Messages for 2D fly scans in the plan that exceed flyscan_max_points(); empty if all fit."""
        limit = self.flyscan_max_points()
        maps = [("2D scan", params["fly2d_scan"])]
        if params["align_2d_com"]["do_align"]:
            maps.append(("2D COM alignment", params["align_2d_com"]))
        return [f"{name}: {m['x_num']} x {m['y_num']} = {m['x_num'] * m['y_num']:,} points "
                f"(limit {limit:,})"
                for name, m in maps if m["x_num"] * m["y_num"] > limit]

    @staticmethod
    def _json_scan_angle_text(params):
        custom = params.get("custom_angle_list")
        if custom:
            return "custom: " + ", ".join(f"{a:g}" for a in custom) + " deg"
        info = params["angle_info"]
        return f"{info['start']:g} to {info['end']:g}, step {info['angle_step']:g} deg"

    def update_json_scan_summary(self, kind):
        summary = self._jw(kind, "te_{}_summary")
        # Runs on every keystroke, so half-typed lists are expected rather than errors.
        try:
            p = self.collect_json_scan_params(kind)
        except ValueError as exc:
            summary.setPlainText(f"Waiting for valid input:\n{exc}")
            return
        scan, info = p["fly2d_scan"], p["angle_info"]
        custom = p.get("custom_angle_list")
        if (not custom and info["angle_step"] <= 0) or scan["x_num"] <= 0 or scan["y_num"] <= 0:
            summary.setPlainText("Angle step and 2D scan points must be greater than 0.")
            return
        too_many = self._json_scan_point_errors(p)
        if too_many:
            summary.setPlainText("Too many scan points:\n" + "\n".join(too_many))
            return
        angles = [a for a in self._json_scan_angles(kind, p) if a not in p["remove_angles"]]
        if not angles:
            summary.setPlainText("No angles left after 'remove angles'.")
            return

        seconds = sum(self._json_scan_seconds(kind, p, a) for a in angles)
        x_range = scan["x_end"] - scan["x_start"]
        y_range = scan["y_end"] - scan["y_start"]
        hours, rest = divmod(int(seconds), 3600)
        finish = datetime.now() + timedelta(seconds=seconds)
        motors = p["fly_motors"]
        motor_text = (f"{motors[0]}/{motors[2]}, {motors[1]}" if len(motors) > 2
                      else ", ".join(motors))
        summary.setPlainText("\n".join([
            f"Microscope : {self.microscope_profiles['active']} "
            f"({motor_text}; theta {p['th_motor']})",
            f"2D scan    : {abs(x_range):.2f} x {abs(y_range):.2f} um, "
            f"{scan['x_num']} x {scan['y_num']} pts, {scan['exposure'] * 1000:.1f} ms",
            f"Pixel size : x {abs(x_range) / scan['x_num'] * 1000:.1f} nm, "
            f"y {abs(y_range) / scan['y_num'] * 1000:.1f} nm",
            f"Angles     : {self._json_scan_angle_text(p)} -> {len(angles)} scans",
            f"Per angle  : ~{seconds / len(angles) / 60:.1f} min "
            f"(incl. ~{JSON_SCAN_OVERHEAD_PER_ANGLE_S} s overhead)",
            f"Total time : ~{hours} h {rest // 60:02d} min",
            f"Finish at  : {finish:%a %Y-%m-%d %H:%M} (if started now)",
        ]))

    @show_error_message_box
    def preview_json_scan(self, kind):
        text = json.dumps(self.collect_json_scan_params(kind), indent=6)
        self._show_text_dialog(f"{JSON_SCAN_TABS[kind]['title']} JSON Preview", text, (600, 750))

    def _show_text_dialog(self, title, text, size):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(*size)
        layout = QtWidgets.QVBoxLayout(dialog)
        view = QtWidgets.QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        view.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        layout.addWidget(view)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        copy_button = buttons.addButton("Copy", QtWidgets.QDialogButtonBox.ActionRole)
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(text))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec_()

    def _json_scan_set_value(self, widget, value):
        if isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QtWidgets.QComboBox):
            labels = [widget.itemText(i).split(":")[0].strip() for i in range(widget.count())]
            if str(value) in labels:
                widget.setCurrentIndex(labels.index(str(value)))
            elif widget.isEditable():
                widget.setCurrentText(str(value))
            else:
                raise ValueError(f"'{value}' is not one of {labels}")
        elif isinstance(widget, QtWidgets.QSpinBox):
            widget.setValue(int(value))
        elif isinstance(widget, QtWidgets.QDoubleSpinBox):
            widget.setValue(float(value))
        elif isinstance(value, list):
            widget.setText(", ".join(str(v) for v in value))
        else:
            widget.setText(str(value))

    def _json_scan_get_value(self, key, widget, template):
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QtWidgets.QComboBox):
            return widget.currentText().split(":")[0].strip()
        if isinstance(widget, QtWidgets.QAbstractSpinBox):
            return widget.value()
        text = widget.text()
        if not isinstance(template, list):
            return text
        items = [v.strip() for v in text.split(",") if v.strip()]
        if key in JSON_SCAN_NUMBER_LIST_KEYS:
            return [float(v) for v in items]
        return items

    def collect_json_scan_params(self, kind):
        tab = self.json_tabs[kind]
        params = copy.deepcopy(tab["params"])
        for path, widget in tab["widgets"].items():
            target = params
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = self._json_scan_get_value(path[-1], widget, target[path[-1]])
        profile = self.microscope_profiles[self.microscope_profiles["active"]]
        params["fly_motors"] = list(profile["fly_motors"][:JSON_SCAN_TABS[kind]["n_fly_motors"]])
        params["th_motor"] = profile["th_motor"]
        return params

    def apply_json_scan_params(self, kind, params):
        tab = self.json_tabs[kind]
        # Fill gaps from the defaults so older JSONs missing newer keys still load.
        merged = copy.deepcopy(tab["defaults"])
        for key, value in params.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value
        for path, widget in tab["widgets"].items():
            value = merged
            for key in path:
                value = value[key]
            # Loading must not trigger the align prefill and overwrite the file's align values.
            with QtCore.QSignalBlocker(widget):
                self._json_scan_set_value(widget, value)
        tab["params"] = merged
        self.update_json_scan_summary(kind)

    @show_error_message_box
    def import_json_scan(self, kind):
        title = JSON_SCAN_TABS[kind]["title"]
        path, _ = QFileDialog.getOpenFileName(self, f"Import {title} JSON", self.active_folder,
                                              "JSON Files (*.json)")
        if not path:
            return
        with open(path, "r") as f:
            self.apply_json_scan_params(kind, json.load(f))
        self.statusbar.showMessage(f"{title} parameters loaded from {path}")

    @show_error_message_box
    def export_json_scan(self, kind):
        title = JSON_SCAN_TABS[kind]["title"]
        params = self.collect_json_scan_params(kind)
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export {title} JSON",
            os.path.join(self.active_folder, f"{params['scan_label']}.json"),
            "JSON Files (*.json)")
        if not path:
            return
        with open(path, "w") as f:
            json.dump(params, f, indent=6)
        self.statusbar.showMessage(f"{title} parameters saved to {path}")

    @show_error_message_box
    def reset_json_scan_params(self, kind):
        defaults = self.json_tabs[kind]["defaults"]
        defaults["pdf_elems"] = self._live_plot_elems()
        self.apply_json_scan_params(kind, defaults)

    def _live_plot_elems(self):
        n_live = self.sb_live_elem_num.value()
        return [cb.currentText().split(":")[0] for cb in self.xrf_combo_boxes[:n_live]]

    @show_error_message_box
    def submit_json_scan_to_qserver(self, kind, execute):
        title = JSON_SCAN_TABS[kind]["title"]
        sender = JSON_SCAN_TABS[kind]["sender"]
        send = globals().get(sender)
        if send is None:
            raise NameError(f"{sender} is not defined in this session.")
        params = self.collect_json_scan_params(kind)
        names = params["fly_motors"] + [params["th_motor"], params["fly2d_scan"]["det"]]
        too_many = self._json_scan_point_errors(params)
        if too_many:
            raise ValueError("Too many scan points:\n" + "\n".join(too_many))
        missing = [n for n in names if n not in globals()]
        if missing:
            raise ValueError(f"Not defined in this session: {missing}")
        if not self._ensure_qserver_ready():
            return

        n_angles = len(self._json_scan_angles(kind, params))
        # The plan re-reads and rewrites this file, so each submission gets its own copy.
        label = re.sub(r"[^\w.-]", "_", params["scan_label"])
        save_dir = os.path.join(params["save_log_to"], f"{kind}_json")
        json_path = os.path.join(save_dir, f"{label}_{datetime.now():%Y%m%d_%H%M%S}.json")

        action = "Run now on QServer" if execute else "Add to the QServer queue"
        choice = QMessageBox.question(
            self, f"{'Run' if execute else 'Queue'} {title} Scan",
            f"{action}: '{params['scan_label']}' with {n_angles} angles "
            f"({self._json_scan_angle_text(params)})?\n\n"
            f"Parameters will be saved to:\n{json_path}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            return

        os.makedirs(save_dir, exist_ok=True)
        with open(json_path, "w") as f:
            json.dump(params, f, indent=6)
        send(json_path, execute=execute)
        if execute:
            self._set_json_scan_running(kind, json_path)
            # The plan writes save_log_to/<scan_label>_startID<first_sid>.csv after each angle;
            # first_sid is only known once it starts, so follow the newest match from now on.
            pattern = os.path.join(params["save_log_to"],
                                   f"{glob.escape(params['scan_label'])}_startID*.csv")
            started = time.time()
            self.json_progress[kind].follow(pattern, started, json_path)
            if kind in self.json_live_views:
                self.json_live_views[kind].follow_log(pattern, newer_than=started)
            self.statusbar.showMessage(f"{title} scan sent to QServer for execution: {json_path}")
        else:
            self.statusbar.showMessage(f"{title} scan added to QServer queue: {json_path}")

    def _set_json_scan_running(self, kind, json_path):
        # Reset to None by _json_scan_done when the angle log or QServer shows the scan has ended.
        self.json_tabs[kind]["running_json"] = json_path
        self.json_tabs[kind]["seen_busy"] = False
        running = json_path is not None
        pause = self._jw(kind, "pb_pause_{}")
        pause.setEnabled(running)
        self._jw(kind, "pb_stop_{}").setEnabled(running)
        self._jw(kind, "pb_apply_{}").setEnabled(running)
        with QtCore.QSignalBlocker(pause):
            pause.setChecked(False)
            pause.setText("Pause")

    def _json_scan_done(self, kind):
        if self.json_tabs[kind]["running_json"] is None:
            return
        self._set_json_scan_running(kind, None)
        self.statusbar.showMessage(f"{JSON_SCAN_TABS[kind]['title']} scan ended; scan controls reset.")

    def _set_json_scan_flag(self, kind, key, value):
        path = self.json_tabs[kind]["running_json"]
        with open(path, "r") as f:
            params = json.load(f)
        params[key] = value
        with open(path, "w") as f:
            json.dump(params, f, indent=6)

    @show_error_message_box
    def toggle_json_scan_pause(self, kind, paused):
        title = JSON_SCAN_TABS[kind]["title"]
        self._set_json_scan_flag(kind, "pause_scan", paused)
        self._jw(kind, "pb_pause_{}").setText("Resume" if paused else "Pause")
        self.statusbar.showMessage(
            f"{title} scan will pause before the next angle." if paused else f"{title} scan resumed.")

    @show_error_message_box
    def apply_json_scan_changes(self, kind):
        path = self.json_tabs[kind]["running_json"]
        with open(path, "r") as f:
            running = json.load(f)
        new = self.collect_json_scan_params(kind)
        angles_edited = any(new.get(k) != running.get(k) for k in ("angle_info", "custom_angle_list"))
        for key in JSON_SCAN_TABS[kind]["runtime_keys"]:
            new[key] = running[key]

        changes = []
        for key, value in new.items():
            old = running.get(key)
            if isinstance(value, dict):
                changes += [f"{key}.{k}: {(old or {}).get(k)} \u2192 {v}"
                            for k, v in value.items() if (old or {}).get(k) != v]
            elif old != value:
                changes.append(f"{key}: {old} \u2192 {value}")
        note = ("\n\nAngle settings were not applied; the angle list is fixed when the scan starts. "
                "Use 'remove angles' to skip angles.") if angles_edited else ""
        if not changes:
            QMessageBox.information(self, "Apply Changes", "No parameter changes to apply." + note)
            return

        choice = QMessageBox.question(
            self, "Apply Changes",
            "Apply these changes from the next angle?\n\n" + "\n".join(changes) + note,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            return
        with open(path, "w") as f:
            json.dump(new, f, indent=6)
        self.statusbar.showMessage(
            f"{len(changes)} {JSON_SCAN_TABS[kind]['title'].lower()} parameter change(s) "
            "applied from the next angle.")

    @show_error_message_box
    def stop_json_scan(self, kind):
        title = JSON_SCAN_TABS[kind]["title"]
        choice = QMessageBox.question(
            self, f"Stop {title} Scan",
            f"Stop the {title.lower()} scan after the current angle finishes?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            return
        # A paused scan only re-checks stop_iter after it is resumed.
        self._set_json_scan_flag(kind, "pause_scan", False)
        self._set_json_scan_flag(kind, "stop_iter", True)
        self._jw(kind, "pb_stop_{}").setEnabled(False)
        self.statusbar.showMessage(f"{title} scan will stop after the current angle.")

    #shutters
    def connect_shutters(self):
        self.pb_open_b_shutter.clicked.connect(lambda:caput("XF:03IDB-PPS{PSh}Cmd:Opn-Cmd", 1))
        self.pb_close_b_shutter.clicked.connect(lambda:caput("XF:03IDB-PPS{PSh}Cmd:Cls-Cmd", 1))
        self.pb_open_c_shutter.clicked.connect(lambda:caput("XF:03IDC-ES{Zeb:2}:SOFT_IN:B0", 1))
        self.pb_close_c_shutter.clicked.connect(lambda:caput("XF:03IDC-ES{Zeb:2}:SOFT_IN:B0", 0))

    def create_live_pv_dict(self):
        '''
        generate a dictionary of slots and signals ,
        later change to a json for flexibity ,; like mll specific?
        '''
        print("  Building live PV dictionary...")
        try:
            self.live_PVs = {

                self.lcd_ic3:"XF:03IDC-ES{Sclr:2}_cts1.D",
                self.lcd_monoE:"XF:03ID{}Energy-I",
                self.lcdPressure:"XF:03IDC-VA{VT:Chm-CM:1}P-I",
                self.lcd_scanNumber:"XF:03IDC-ES{Status}ScanID-I",
                self.db_smarx:"XF:03IDC-ES{SPod:1-Ax:2}Pos-I",
                self.db_smary:"XF:03IDC-ES{SPod:1-Ax:3}Pos-I",
                self.db_smarz:"XF:03IDC-ES{SPod:1-Ax:1}Pos-I",
                self.db_zpsth_rbv:"XF:03IDC-ES{SC210:1-Ax:1}Mtr.RBV",
                self.db_zpz1_rbv:"XF:03IDC-ES{MCS:1-Ax:zpz1}Mtr.RBV",
                self.db_dsx_rbv:"XF:03IDC-ES{ANC350:6-Ax:2}Mtr.RBV",
                self.db_dsy_rbv:"XF:03IDC-ES{MCS:1-Ax:mlldiffy}Mtr.RBV",
                self.db_dsz_rbv:"XF:03IDC-ES{ANC350:6-Ax:3}Mtr.RBV",
                self.db_dsth_rbv:"XF:03IDC-ES{MCS:3-Ax:diffsth}Mtr.RBV",
                self.db_mll_osax_rbv:"XF:03IDC-ES{ANC350:4-Ax:2}Mtr.RBV",
                self.db_mll_osay_rbv:"XF:03IDC-ES{ANC350:4-Ax:3}Mtr.RBV",
                self.db_mll_bsx_rbv:"XF:03IDC-ES{ANC350:6-Ax:0}Mtr.RBV",
                self.db_mll_bsy_rbv:"XF:03IDC-ES{ANC350:6-Ax:1}Mtr.RBV",
                self.db_sbz_rbv:"XF:03IDC-ES{ANC350:3-Ax:2}Mtr.RBV",
                self.db_sbx_rbv:"XF:03IDC-ES{ANC350:4-Ax:5}Mtr.RBV",
                self.db_ssa2_x:"XF:03IDC-OP{Slt:SSA2-Ax:XAp}Mtr.RBV",
                self.db_ssa2_y:"XF:03IDC-OP{Slt:SSA2-Ax:YAp}Mtr.RBV",
                self.db_ssa2_hcen_rbv:"XF:03IDC-OP{Slt:SSA2-Ax:X}Mtr.RBV",
                self.db_ssa2_vcen_rbv:"XF:03IDC-OP{Slt:SSA2-Ax:Y}Mtr.RBV",
                self.db_fs:"XF:03IDA-OP{FS:1-Ax:Y}Mtr.RBV",
                self.db_cam6:"XF:03IDC-OP{Stg:CAM6-Ax:X}Mtr.RBV",
                self.db_fs_det:"XF:03IDC-ES{Det:Vort-Ax:X}Mtr.RBV",
                self.db_diffx:"XF:03IDC-ES{Diff-Ax:X}Mtr.RBV",
                self.db_cam06x:"XF:03IDC-OP{Stg:CAM6-Ax:X}Mtr.RBV",
                self.db_s5_x:"XF:03IDC-ES{Slt:5-Ax:Vgap}Mtr.RBV",
                self.db_s5_y:"XF:03IDC-ES{Slt:5-Ax:Hgap}Mtr.RBV",
                # S5 H/V flipped at EPICS level
                self.db_s5_hcen_rbv:"XF:03IDC-ES{Slt:5-Ax:Vcen}Mtr.RBV",
                self.db_s5_vcen_rbv:"XF:03IDC-ES{Slt:5-Ax:Hcen}Mtr.RBV",
                self.db_dexela:"XF:03IDC-ES{Stg:FPDet-Ax:Y}Mtr.RBV",
                self.db_flytube_p:"XF:03IDC-VA{ES:1-TCG:1}P-I"

                }
            print("  Live PV dictionary created successfully")
        except Exception as exc:
            print(f"  Warning: Failed to create live PV dictionary: {exc}")
            self.live_PVs = {}

    def create_pump_pv_dict(self):
        print("  Building pump PV dictionary...")
        try:
            self.pump_PVs = {

                self.rb_fast_vent:"XF:03IDC-VA{ES:1-FastVtVlv:Stg3}Sts:Cls-Sts",
                self.rb_pumpA_slow:"XF:03IDC-VA{ES:1-SlowFrVlv:A}Sts:Cls-Sts",
                self.rb_pumpB_slow:"XF:03IDC-VA{ES:1-SlowFrVlv:B}Sts:Cls-Sts",

                }
            print("  Pump PV dictionary created successfully")
        except Exception as exc:
            print(f"  Warning: Failed to create pump PV dictionary: {exc}")
            self.pump_PVs = {}

    def handle_value_signals(self,pv_val_list):
        #print ("updating live values")
        livePVs = {key:value for key, value in zip(self.live_PVs.keys(),pv_val_list)}
        for item in livePVs.items():
                try:
                    # Skip update if value is None (PV disconnected/failed)
                    if item[1] is not None:
                        item[0].setValue(item[1])
                except (TypeError, ValueError):
                    # Catch both type errors and invalid value errors
                    pass

        # Refresh periodic-table availability when the beam energy changes.
        if hasattr(self, "ptable_buttons"):
            beam_ev = self._beam_energy_ev()
            if beam_ev != self._ptable_last_energy:
                self._ptable_last_energy = beam_ev
                self.update_ptable_for_energy()
                if not self._ptable_user_modified:
                    self.autofill_abundant_elements()

        # Seed the energy-change target with the live mono energy on first read.
        if not getattr(self, "_target_e_initialized", False):
            mono_e = self.lcd_monoE.value()
            if mono_e > 0:
                self._target_e_initialized = True
                self.dsb_target_e.setValue(mono_e)
                # Recalc gap/pitch/coating even if setValue rounds to the preset.
                self.update_energy_calc(mono_e)

    def handle_bool_signals(self,pv_val_list):

        #self.pump_PVs.keys() = pv_val_list (works?)
        livePVs = {key:value for key, value in zip(self.pump_PVs.keys(),pv_val_list)}
        for item in livePVs.items():
                item[0].setChecked(not bool(item[1]))


    def flytube_pressure_status(self):
        try:
            print("  Creating flytube pressure thread...")
            self.update_thread = liveThresholdUpdate("XF:03IDC-VA{ES:1-TCG:1}P-I",5)
            print("  Connecting flytube pressure signals...")
            self.update_thread.current_sts.connect(self.handle_threshold)
            print("  Starting flytube pressure thread...")
            self.update_thread.start()
            print("  Flytube pressure thread started successfully")
        except Exception as exc:
            print(f"  Warning: Failed to start flytube pressure thread: {exc}")

    def handle_threshold(self, sts):

        if sts:
            self.db_flytube_p.setStyleSheet("background-color:rgb(255, 255, 0);color:rgb(255,0, 0)")

        else:
            self.db_flytube_p.setStyleSheet("background-color:rgb(255, 255, 255);color:rgb(0,0, 0)")


    def scanStatus(self,sts):

        if sts==1:
            self.label_scanStatus.setText("     \n   Scan in Progress    \n   ")
            self.label_scanStatus.setStyleSheet("background-color:rgb(0, 255, 0);color:rgb(255,0, 0)")
        else:
            self.label_scanStatus.setText("    \n     Idle   \n     ")
            self.label_scanStatus.setStyleSheet("background-color:rgb(255, 165, 0);color:rgb(0, 255, 0)")

    def scanStatusThread(self):
        try:
            print("  Creating scan status thread...")
            self.scanStatus_thread = liveStatus("XF:03IDC-ES{Status}ScanRunning-I")
            print("  Connecting scan status signals...")
            self.scanStatus_thread.current_sts.connect(self.scanStatus)
            print("  Starting scan status thread...")
            self.scanStatus_thread.start()
            print("  Scan status thread started successfully")
        except Exception as exc:
            print(f"  Warning: Failed to start scan status thread: {exc}")

    def liveUpdateThread(self):
        try:
            print("  Creating live update worker...")
            self.liveWorker = liveUpdate(self.live_PVs)
            print("  Connecting live update signals...")
            self.liveWorker.current_positions.connect(self.handle_value_signals)
            print("  Starting live update thread...")
            self.liveWorker.start()
            print("  Live update thread started successfully")
        except Exception as exc:
            print(f"  Warning: Failed to start live update thread: {exc}")

    def pump_update_thread(self):
        try:
            print("  Creating pump update worker...")
            self.pump_update_worker = liveUpdate(self.pump_PVs,update_interval_ms = 2000)
            print("  Connecting pump update signals...")
            self.pump_update_worker.current_positions.connect(self.handle_bool_signals)
            print("  Starting pump update thread...")
            self.pump_update_worker.start()
            print("  Pump update thread started successfully")
        except Exception as exc:
            print(f"  Warning: Failed to start pump update thread: {exc}")


    #setup user
    def connect_user_setup_signals(self):

        #user setup
        # Fixed order 1..16 so the periodic table can map selections to boxes.
        self.xrf_combo_boxes = [self.findChild(QtWidgets.QComboBox, f"cb_elem_{i}")
                                for i in range(1, 17)]

        for cb in self.xrf_combo_boxes:
            cb.addItems(list(all_elem_lines))
            cb.currentIndexChanged.connect(self.populate_elems_from_combobox)

        self.roi_elements = [cb.currentText() for cb in self.xrf_combo_boxes]

        self.build_periodic_table()

        self.pb_create_user.clicked.connect(lambda:self.new_user_setup())
        self.pb_update_xrf_elems.clicked.connect(self.apply_xrf_elems)
        self.import_xrf_elem_list(auto = True)
        self.pb_import_xrf_elem_list.clicked.connect(
            lambda:self.import_xrf_elem_list(auto = False))
        self.pb_export_xrf_elem_list.clicked.connect(
            lambda:self.export_xrf_elem_list(auto = False))
        self.sb_live_elem_num.valueChanged.connect(self.populate_elems_from_combobox)
        self.sb_live_elem_num.valueChanged.connect(self._highlight_live_items)
        self.roi_elements = [cb.currentText() for cb in self.xrf_combo_boxes]
        self.pb_get_proposal_info.clicked.connect(lambda:self.fill_user_info())
        self.pb_move_data_to_globus.clicked.connect(lambda:self.copy_data_to_globus(self.le_proposal_num.text().strip()))

    def build_periodic_table(self):
        # Line labels available per absorption edge, keyed by element symbol.
        # K labels are bare symbols ("Fe"); L/M labels carry a suffix ("Zn_L").
        self._edge_label_maps = {
            "K": {str(s): str(s) for s in elem_K_list},
            "L": {str(l).split("_")[0].capitalize(): str(l) for l in elem_L_list},
            "M": {str(m).split("_")[0].capitalize(): str(m) for m in elem_M_list},
        }
        # Map a line label (e.g. "Fe", "Zn_L") to its combo-box item index.
        self._line_to_index = {str(t).split(":")[0]: i
                               for i, t in enumerate(all_elem_lines)}
        self.ptable_selected = {}  # element symbol -> line label, in click order
        self.ptable_order = []     # line labels in plot order (box 1..N)
        self.ptable_buttons = {}
        self._ptable_max = len(self.xrf_combo_boxes)

        # Absorption-edge threshold energy (eV) to excite each edge's lines;
        # an edge is usable only when the beam energy exceeds this. L lines
        # need the L3 edge, M lines need the M5 edge (the lowest sub-edges).
        self._ptable_edge_names = {"K": "K", "L": "L3", "M": "M5"}
        self._edge_energies = {"K": {}, "L": {}, "M": {}}
        self._ptable_last_energy = None
        self._ptable_user_modified = False

        # Standard periodic-table (row, col); elements before Na are omitted
        # since the beamline cannot measure them.
        positions = {
            "Na": (0, 0), "Mg": (0, 1), "Al": (0, 12), "Si": (0, 13), "P": (0, 14),
            "S": (0, 15), "Cl": (0, 16), "Ar": (0, 17),
            "K": (1, 0), "Ca": (1, 1), "Sc": (1, 2), "Ti": (1, 3), "V": (1, 4),
            "Cr": (1, 5), "Mn": (1, 6), "Fe": (1, 7), "Co": (1, 8), "Ni": (1, 9),
            "Cu": (1, 10), "Zn": (1, 11), "Ga": (1, 12), "Ge": (1, 13), "As": (1, 14),
            "Se": (1, 15), "Br": (1, 16), "Kr": (1, 17),
            "Rb": (2, 0), "Sr": (2, 1), "Y": (2, 2), "Zr": (2, 3), "Nb": (2, 4),
            "Mo": (2, 5), "Tc": (2, 6), "Ru": (2, 7), "Rh": (2, 8), "Pd": (2, 9),
            "Ag": (2, 10), "Cd": (2, 11), "In": (2, 12), "Sn": (2, 13), "Sb": (2, 14),
            "Te": (2, 15), "I": (2, 16), "Xe": (2, 17),
            "Cs": (3, 0), "Ba": (3, 1), "La": (3, 2), "Hf": (3, 3), "Ta": (3, 4),
            "W": (3, 5), "Re": (3, 6), "Os": (3, 7), "Ir": (3, 8), "Pt": (3, 9),
            "Au": (3, 10), "Hg": (3, 11), "Tl": (3, 12), "Pb": (3, 13), "Bi": (3, 14),
            "Po": (3, 15), "At": (3, 16), "Rn": (3, 17),
            "Fr": (4, 0), "Ra": (4, 1), "Ac": (4, 2),
            "Ce": (6, 3), "Pr": (6, 4), "Nd": (6, 5), "Pm": (6, 6), "Sm": (6, 7),
            "Eu": (6, 8), "Gd": (6, 9), "Tb": (6, 10), "Dy": (6, 11), "Ho": (6, 12),
            "Er": (6, 13), "Tm": (6, 14), "Yb": (6, 15), "Lu": (6, 16),
            "Th": (7, 3), "Pa": (7, 4), "U": (7, 5), "Np": (7, 6), "Pu": (7, 7),
            "Am": (7, 8), "Cm": (7, 9), "Bk": (7, 10), "Cf": (7, 11),
        }

        self._ptable_default_style = (
            "QPushButton {border: 1px solid #888; border-radius: 3px; "
            "background-color: rgb(235, 235, 235);}")
        self._ptable_selected_style = (
            "QPushButton {border: 1px solid #2a2; border-radius: 3px; "
            "background-color: rgb(0, 200, 0); font-weight: bold;}")
        self._ptable_unavailable_style = (
            "QPushButton {border: 1px solid #c00; border-radius: 3px; "
            "background-color: rgb(225, 120, 120); color: rgb(90, 0, 0);}")

        for sym in positions:
            edges = xraydb.xray_edges(sym)
            for edge, ename in self._ptable_edge_names.items():
                e = edges.get(ename)
                if e is not None:
                    self._edge_energies[edge][sym] = e.energy

        outer = QtWidgets.QVBoxLayout(self.widget_periodictable)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Edge:"))
        self.ptable_edge_group = QtWidgets.QButtonGroup(self)
        for edge in ("K", "L", "M"):
            rb = QtWidgets.QRadioButton(edge)
            rb.setChecked(edge == "K")
            self.ptable_edge_group.addButton(rb)
            top.addWidget(rb)
        self.ptable_edge_group.buttonClicked.connect(
            lambda _b: self.update_ptable_for_energy())
        top.addSpacing(20)
        self.lbl_ptable_count = QtWidgets.QLabel(f"0 / {self._ptable_max}")
        top.addWidget(self.lbl_ptable_count)
        self.pb_ptable_clear = QtWidgets.QPushButton("Clear")
        self.pb_ptable_clear.clicked.connect(self.clear_ptable_selection)
        top.addWidget(self.pb_ptable_clear)
        top.addStretch(1)
        outer.addLayout(top)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(2)
        for sym, (r, c) in positions.items():
            btn = QtWidgets.QPushButton(sym)
            btn.setStyleSheet(self._ptable_default_style)
            btn.setMinimumSize(34, 26)
            btn.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                              QtWidgets.QSizePolicy.Policy.Fixed)
            btn.setToolTip(f"{sym}  (right-click for X-ray properties)")
            btn.clicked.connect(lambda _=False, s=sym: self._ptable_element_clicked(s))
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda _pos, s=sym: self._show_element_info(s))
            grid.addWidget(btn, r, c)
            self.ptable_buttons[sym] = btn
        outer.addLayout(grid)

        order_row = QtWidgets.QHBoxLayout()
        order_row.addWidget(QtWidgets.QLabel(
            "Plot order (drag to reorder; green = live-plotted):"))
        order_row.addStretch(1)
        outer.addLayout(order_row)

        self.ptable_order_list = ReorderableListWidget()
        self.ptable_order_list.setFlow(QtWidgets.QListView.Flow.LeftToRight)
        self.ptable_order_list.setWrapping(True)
        self.ptable_order_list.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.ptable_order_list.setDragDropMode(
            QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
        self.ptable_order_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.ptable_order_list.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.ptable_order_list.setSpacing(2)
        self.ptable_order_list.setMaximumHeight(74)
        self.ptable_order_list.reordered.connect(self._on_order_list_reordered)
        outer.addWidget(self.ptable_order_list)

        self.update_ptable_for_energy()
        self.autofill_abundant_elements()

    def _current_ptable_edge(self):
        btn = self.ptable_edge_group.checkedButton()
        return btn.text() if btn else "K"

    def _beam_energy_ev(self):
        # lcd_monoE reads the mono energy in keV; xraydb edges are in eV.
        return self.lcd_monoE.value() * 1000.0

    def update_ptable_for_energy(self):
        # Grey/clickable when the current edge is excitable at the beam energy,
        # red/disabled otherwise. Selected elements stay green and clickable so
        # they can be toggled off. A non-positive beam energy disables filtering.
        beam_ev = self._beam_energy_ev()
        edge = self._current_ptable_edge()
        emap = self._edge_label_maps[edge]
        energies = self._edge_energies[edge]
        for sym, btn in self.ptable_buttons.items():
            # Only green when the element is selected on the edge currently shown.
            if self.ptable_selected.get(sym) == emap.get(sym) and sym in self.ptable_selected:
                btn.setEnabled(True)
                btn.setStyleSheet(self._ptable_selected_style)
                continue
            edge_e = energies.get(sym)
            excitable = (sym in emap and edge_e is not None
                         and (beam_ev <= 0 or edge_e <= beam_ev))
            btn.setEnabled(excitable)
            btn.setStyleSheet(self._ptable_default_style if excitable
                              else self._ptable_unavailable_style)

    def _ptable_element_clicked(self, sym):
        self._ptable_user_modified = True
        edge = self._current_ptable_edge()
        label = self._edge_label_maps[edge].get(sym)
        # Clicking the element while it is already selected on this edge
        # (shown green) toggles it off.
        if self.ptable_selected.get(sym) == label and label is not None:
            del self.ptable_selected[sym]
            self.update_ptable_for_energy()
            self._apply_ptable_selection()
            return

        if label is None:
            self.statusbar.showMessage(f"No {edge} line available for {sym}", 4000)
            return
        # Selecting on a new edge while not yet selected counts toward the limit;
        # switching an already-selected element's edge does not.
        if sym not in self.ptable_selected and len(self.ptable_selected) >= self._ptable_max:
            self.statusbar.showMessage(
                f"Cannot select more than {self._ptable_max} elements", 4000)
            return
        self.ptable_selected[sym] = label
        self.update_ptable_for_energy()
        self._apply_ptable_selection()

    def _apply_ptable_selection(self):
        # Default order: K lines first, then L, then M (stable within each edge).
        # The user can override this afterwards by dragging the plot-order list.
        edge_rank = {"_L": 1, "_M": 2}
        self.ptable_order = sorted(self.ptable_selected.values(),
                                   key=lambda lbl: edge_rank.get(lbl[-2:], 0))
        self._update_combos_from_ptable()

    def _update_combos_from_ptable(self):
        labels = list(self.ptable_order)
        default_index = self._line_to_index["Fe"]
        for i, cb in enumerate(self.xrf_combo_boxes):
            cb.blockSignals(True)
            cb.setCurrentIndex(self._line_to_index[labels[i]] if i < len(labels)
                               else default_index)
            cb.blockSignals(False)
        self.lbl_ptable_count.setText(f"{len(labels)} / {self._ptable_max}")
        self._refresh_order_list()
        self.populate_elems_from_combobox()

    def _refresh_order_list(self):
        if not hasattr(self, "ptable_order_list"):
            return
        self.ptable_order_list.clear()
        for label in self.ptable_order:
            self.ptable_order_list.addItem(QtWidgets.QListWidgetItem(label))
        self._highlight_live_items()

    def _highlight_live_items(self):
        # Bold + green the first `sb_live_elem_num` entries (the live-plotted ones).
        if not hasattr(self, "ptable_order_list"):
            return
        n_live = self.sb_live_elem_num.value()
        live_bg = QtGui.QColor(0, 200, 0)
        for i in range(self.ptable_order_list.count()):
            item = self.ptable_order_list.item(i)
            f = item.font()
            f.setBold(i < n_live)
            item.setFont(f)
            item.setBackground(live_bg if i < n_live else QtGui.QBrush())
            item.setToolTip("Live-plotted" if i < n_live else "")

    def _on_order_list_reordered(self):
        new_order = [self.ptable_order_list.item(i).text()
                     for i in range(self.ptable_order_list.count())]
        self.ptable_order = new_order
        # Keep ptable_selected in the same order so it survives later refreshes.
        label_to_sym = {lbl: sym for sym, lbl in self.ptable_selected.items()}
        self.ptable_selected = {label_to_sym[lbl]: lbl
                                for lbl in new_order if lbl in label_to_sym}
        self._ptable_user_modified = True
        default_index = self._line_to_index["Fe"]
        for i, cb in enumerate(self.xrf_combo_boxes):
            cb.blockSignals(True)
            cb.setCurrentIndex(self._line_to_index[new_order[i]] if i < len(new_order)
                               else default_index)
            cb.blockSignals(False)
        self.lbl_ptable_count.setText(f"{len(new_order)} / {self._ptable_max}")
        self._highlight_live_items()
        self.populate_elems_from_combobox()

    def clear_ptable_selection(self):
        self._ptable_user_modified = True
        self.ptable_selected.clear()
        self.update_ptable_for_energy()
        self._apply_ptable_selection()

    def autofill_abundant_elements(self):
        # Pick the most Earth-abundant elements excitable at the current beam
        # energy, filling K edges first, then L, then M, up to the 16 boxes.
        beam_ev = self._beam_energy_ev()
        selected = {}
        for edge in ("K", "L", "M"):
            emap = self._edge_label_maps[edge]
            energies = self._edge_energies[edge]
            for sym in ABUNDANCE_ORDER:
                if len(selected) >= self._ptable_max:
                    break
                if sym in selected or sym not in emap:
                    continue
                e = energies.get(sym)
                if e is None or (beam_ev > 0 and e > beam_ev):
                    continue
                selected[sym] = emap[sym]
            if len(selected) >= self._ptable_max:
                break
        self.ptable_selected = selected
        self.update_ptable_for_energy()
        self._apply_ptable_selection()

    def _show_element_info(self, elem):
        # Right-click handler: dump xraydb atomic + X-ray edge/line data.
        lines = [
            f"Atomic Symbol: {elem}",
            f"Atomic Number: {xraydb.atomic_number(elem)}",
            f"Atomic Mass:   {xraydb.atomic_mass(elem):.4f}",
            "",
            "X-ray Edges:",
            f"{'Edge':>5}  {'Energy':>9}  {'Width':>7}  {'FluorYield':>10}  {'EdgeJump':>8}",
        ]
        widths = dict(xraydb.core_width(elem))
        for key, val in xraydb.xray_edges(elem).items():
            wid = widths.get(key, 0) or 0
            lines.append(f"{key:>5}  {val.energy:9.1f}  {wid:7.4f}  "
                         f"{val.fyield:10.5f}  {val.jump_ratio:8.5f}")

        lines += ["", "X-ray Lines:",
                  f"{'Line':>7}  {'Energy':>9}  {'Intensity':>10}  {'Levels':>11}"]
        for key, val in xraydb.xray_lines(elem).items():
            levels = f"{val.initial_level}-{val.final_level}"
            lines.append(f"{key:>7}  {val.energy:9.1f}  "
                         f"{val.intensity:10.5f}  {levels:>11}")

        box = QMessageBox(self)
        box.setWindowTitle(f"{elem} - X-ray properties")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        # <pre> keeps the columns aligned with a monospace font.
        box.setText("<pre>" + "\n".join(lines) + "</pre>")
        box.exec_()


    @show_error_message_box
    def fill_user_info(self):
        """
        Auto-fill user information fields from proposal database.
        
        Retrieves proposal information using the proposal number entered in 
        le_proposal_num and populates the following fields:
        - Username (PI last name)
        - Experimenters (comma-separated list of all users)
        - Sample name (proposal title)
        
        Raises:
            ValueError: If proposal number is empty, invalid, or not 6 digits
            KeyError: If required fields are missing from proposal info
        """
        # Get and validate proposal number
        self.proposal_num = self.le_proposal_num.text().strip()
        
        if not self.proposal_num:
            raise ValueError("Proposal number cannot be empty")
        
        # Validate format: exactly 6 digits
        if not self.proposal_num.isdigit() or len(self.proposal_num) != 6:
            raise ValueError("Proposal number must be exactly 6 digits")
        
        # Fetch proposal information
        proposal_info_dict = get_proposal_info(self.proposal_num)
        
        if not proposal_info_dict:
            raise ValueError(f"No proposal information found for proposal {self.proposal_num}")
        self._apply_proposal_info(self.proposal_num, proposal_info_dict)

    def _apply_proposal_info(self, proposal_num, proposal_info_dict):
        """Fill the User Setup fields from get_proposal_info() and log the proposal (button or start dialog)."""
        self.proposal_num = proposal_num
        self.le_proposal_num.setText(proposal_num)
        # Safely extract and set PI lastname
        pi_lastname = proposal_info_dict.get('pi_lastname', '')
        if pi_lastname:
            self.le_username.setText(pi_lastname)
        
        # Safely extract and set experimenters
        users = proposal_info_dict.get('users', [])
        if users:
            experimenters = ", ".join([user.get('name', '') for user in users if user.get('username')])
            self.le_experimenters.setText(experimenters)
        
        # Safely extract and set sample name (title)
        title = proposal_info_dict.get('title', '')
        if title:
            self.le_sample_name.setText(title)

        # kept for the activity log header (proposal title, cycle, PI, users) and logged once now
        self.proposal_info = proposal_info_dict
        log_event(self.activity_log, "proposal",
                  f"Proposal {self.proposal_num} loaded: {title} (PI {pi_lastname}, cycle "
                  f"{proposal_info_dict.get('cycle', '?')})", proposal=proposal_info_dict)
        self.statusbar.showMessage(f"User information loaded from proposal {self.proposal_num}")
    
    @show_error_message_box
    def copy_data_to_globus(self, proposal_num):

        local_path, proposal_path = get_proposal_paths(proposal_num)

        QMessageBox.question(self, 'Copy Data',
            f"Copy data from {local_path} to {proposal_path}? This may take a while. Proceed?",
            QMessageBox.Yes |
            QMessageBox.No, QMessageBox.No)
        
        if QMessageBox.Yes:

            copy_data_from_proposal(proposal_num)
        else:
            pass


    @show_error_message_box
    def new_user_setup(self):
        user_dir, pdf_note_name = setup_new_user(name = self.le_username.text(),
                            experimenters = self.le_experimenters.text(),
                            sample = self.le_sample_name.text(),
                            sample_image = self.le_image_path.text(),
                            pdf_file_name = self.le_pdf_name.text()
                            )

        if self.cb_technique_diff.isChecked():
            copy_diff_analysis()

        if self.cb_technique_xanes.isChecked():
            os.makedirs("/data/users/current_user/xanes", exist_ok = True)
        if self.cb_technique_xrf.isChecked():
            os.makedirs("/data/users/current_user/xrf", exist_ok = True)
        if self.cb_technique_ptycho.isChecked():
            os.makedirs("/data/users/current_user/ptycho", exist_ok = True)

        QMessageBox.information(self,
                                "Info",
                                f"User setup completed. \n {user_dir =} \n {pdf_note_name =}.pdf")

    def existing_user_setup(self):
        pass
    def existing_pdf_setup(self):
        pass

    def create_new_pdf_log(self):
        pass

    @show_error_message_box
    def import_xrf_elem_list(self, auto = False):

        if auto:
             json_param_file = "/nsls2/data/hxn/shared/config/bluesky/profile_collection/startup/plot_elems.json"
             if not os.path.isfile(json_param_file):
                 print(f"XRF element list not found at {json_param_file}; skipping auto-import.")
                 return

        else:
            # Open a file dialog to select a JSON file
            file_name, _ = QFileDialog.getOpenFileName(self, 'Open JSON File', self.active_folder, 'JSON Files (*.json)')

            if file_name:
                json_param_file = file_name
            else:
                return

        with open(json_param_file, "r") as fp:
            xrf_elems = json.load(fp)
            fp.close()

        roi_elems = xrf_elems["roi_elems"]
        live_plot_elems  = xrf_elems["live_plot_elems"]
        line_plot_elem = xrf_elems["line_plot_elem"]

        self.sb_live_elem_num.setValue(len(xrf_elems["live_plot_elems"]))
        self.le_roi_elems.setText(str(roi_elems)[1:-1])
        self.le_live_elems.setText(str(live_plot_elems)[1:-1])
        self.le_line_elem.setText(str(line_plot_elem)[1:-1])

        for elem,box in zip(roi_elems,self.xrf_combo_boxes):
            for i in range(box.count()):
                if elem == box.itemText(i).split(":")[0]:
                    box.setCurrentIndex(i)
            box.setCurrentText(elem)
            #except:box.setCurrentText("Si")

        # Reflect the imported list on the periodic table and keep it from being
        # overwritten by the energy-triggered auto-fill.
        self.ptable_selected = {}
        self.ptable_order = []
        for elem in roi_elems:
            sym = str(elem).split("_")[0].capitalize()
            if sym in self.ptable_buttons and str(elem) in self._line_to_index:
                self.ptable_selected[sym] = str(elem)
                self.ptable_order.append(str(elem))
        self._ptable_user_modified = True
        self.update_ptable_for_energy()
        self._refresh_order_list()

    @show_error_message_box
    def export_xrf_elem_list(self, auto = False):

        xrf_elems = {}

        if auto:
             json_param_file = "/nsls2/data/hxn/shared/config/bluesky/profile_collection/startup/plot_elems.json"

        else:
            # Open a file dialog to select a JSON file
            file_name, _ = QFileDialog.getSaveFileName(self, 'Save JSON File', self.active_folder, 'JSON Files (*.json)')

            if file_name:
                json_param_file = file_name

            else:
                return

        xrf_elems["roi_elems"] = [re.sub("[^A-Z,_]", '', i,0,re.IGNORECASE) for i in self.le_roi_elems.text().split(",")]
        # xrf_elems["live_plot_elems"] = [re.sub("[^A-Z,_]", '', i,0,re.IGNORECASE) for i in self.le_live_elems.text().split(",")]
        xrf_elems["live_plot_elems"] = [re.sub("[\', ]", '', i,0,re.IGNORECASE) for i in self.le_live_elems.text().split(",")]
        xrf_elems["line_plot_elem"] = [re.sub("[^A-Z,_]", '', i,0,re.IGNORECASE) for i in self.le_line_elem.text().split(",")]

        with open(json_param_file, "w") as fp:
            json.dump(xrf_elems, fp, indent = 6)
            fp.close()



    def populate_elems_from_combobox(self):

        selected_elems = []
        for cb in self.xrf_combo_boxes:
            selected_elems.append(cb.currentText().split(':')[0])

        live_plot_elems = selected_elems[0:self.sb_live_elem_num.value()]
        line_plot_elem = selected_elems[0]


        self.le_roi_elems.setText(str(selected_elems)[1:-1])
        self.le_live_elems.setText(str(live_plot_elems)[1:-1])
        self.le_line_elem.setText(str(line_plot_elem))

    def apply_xrf_elems(self):

        choice = QMessageBox.question(self, 'Info',
            f"Update the list of elements? The program require reload to update the changes. Proceed?",
            QMessageBox.Yes |
            QMessageBox.No, QMessageBox.No)
        if choice == QMessageBox.Yes and RE.state == "idle":
            self.export_xrf_elem_list(auto = True)
            self.reload_gui()
        else:
            QMessageBox.critical(self, "Close Error", "Maybe the scan is in progress")
            pass

    #flyscan

    def connect_flyscan_signals(self):

        self.dwell.valueChanged.connect(lambda:self.initParams())
        self.x_step.valueChanged.connect(lambda:self.initParams())
        self.y_step.valueChanged.connect(lambda:self.initParams())
        self.x_start.valueChanged.connect(lambda:self.initParams())
        self.y_start.valueChanged.connect(lambda:self.initParams())
        self.x_end.valueChanged.connect(lambda:self.initParams())
        self.y_end.valueChanged.connect(lambda:self.initParams())
        self.cb_dets.currentTextChanged.connect(lambda:self.initParams())
        self.cb_motor1.currentTextChanged.connect(lambda:self.initParams())
        self.cb_motor2.currentTextChanged.connect(lambda:self.initParams())
        print("Fly Motors Connected")

        # logic control for 1d or 2d scan selection
        self.rb_1d.clicked.connect(lambda:self.disableMot2())
        self.rb_2d.clicked.connect(lambda:self.enableMot2())
        self.rb_1d.clicked.connect(lambda:self.initParams())
        self.rb_2d.clicked.connect(lambda:self.initParams())
        self.start.clicked.connect(lambda:self.run_fly_scan())
        self.pb_abort_fly.clicked.connect(self.quit_scan)

        # Quick fill scan Params
        self.pb_3030.clicked.connect(self.fill_common_scan_params)
        self.pb_2020.clicked.connect(self.fill_common_scan_params)
        self.pb_66.clicked.connect(self.fill_common_scan_params)
        self.pb_22.clicked.connect(self.fill_common_scan_params)

        #copy scan plan
        self.pb_scan_copy.clicked.connect(self.copyScanPlan)
        self.pb_copy_scan_info.clicked.connect(self.copy_scan_plan_and_info)
        self.pb_batchscan_copy.clicked.connect(self.copyForBatch)
        self.pb_enable_run.clicked.connect(lambda:self.start.setEnabled(True))

        #q server
        self.pb_flyplan_to_qserver.clicked.connect(lambda:self.send_to_queue())
        self.pb_send_mosaic_to_queue.clicked.connect(lambda:self.send_mosaic_to_queue())

        # Live estimate of optimized ranges and total time for the mosaic scan.
        for _w in (self.sb_yrange_mosaic, self.sb_xrange_mosaic,
                   self.dsb_overlap_mosaic, self.dsb_dwell, self.sb_stepsize_mosaic):
            _w.valueChanged.connect(self.update_mosaic_estimate)
        self.update_mosaic_estimate()

        self.cb_queue_use_curr_pos.stateChanged.connect(self.toggle_manual_roi_box)
        # The MLL/ZP radios only show the active microscope; switch with the Microscope selector.
        for rb in (self.rb_mll_manual_roi, self.rb_zp_manual_roi):
            rb.setEnabled(False)
        for slot in self._manual_roi_spec():
            getattr(self, f"dsb_manual_roi_{slot}").setEnabled(not self.cb_queue_use_curr_pos.isChecked())

        self.pb_get_current_position.clicked.connect(self.fill_current_pos)
        

        self.set_tooltip_for_dets()

    def set_tooltip_for_dets(self):
        all_items = [self.cb_dets.itemText(i) for i in range(self.cb_dets.count())]

        for i in range(self.cb_dets.count()):
            self.cb_dets.setItemData(i,str([det.name for det in eval(all_items[i])]),QtCore.Qt.ToolTipRole)

    def getScanValues(self):
        self.det = self.cb_dets.currentText()

        self.mot1_s = self.x_start.value()
        self.mot1_e = self.x_end.value()
        self.mot1_steps = self.x_step.value()

        self.mot2_s = self.y_start.value()
        self.mot2_e = self.y_end.value()
        self.mot2_steps = self.y_step.value()

        self.dwell_t = self.dwell.value()

        self.motor1 = self.cb_motor1.currentText()
        self.motor2 = self.cb_motor2.currentText()
    
    @show_error_message_box
    def initParams(self):
        self.getScanValues()

        cal_res_x = abs(self.mot1_e - self.mot1_s) / self.mot1_steps
        cal_res_y = abs(self.mot2_e - self.mot2_s) / self.mot2_steps
        self.tot_t_2d = self.mot1_steps * self.mot2_steps * self.dwell_t / 60
        self.tot_t_1d = self.mot1_steps * self.dwell_t / 60

        if self.rb_1d.isChecked():
            self.label_scan_info_calc.setText(f'X: {(cal_res_x * 1000):.2f} nm, Y: {(cal_res_y * 1000):.2f} nm \n'
                                              f'{self.tot_t_1d:.2f} minutes + overhead')
            self.scan_plan = f'fly1dpd({self.det},{self.motor1}, {self.mot1_s},{self.mot1_e}, ' \
                        f'{self.mot1_steps}, {self.dwell_t:.5f})'

        else:


            
            self.label_scan_info_calc.setText(f'X: {(cal_res_x * 1000):.2f} nm, Y: {(cal_res_y * 1000):.2f} nm \n'
                                              f'{self.tot_t_2d:.2f} minutes + overhead')
            self.scan_plan = f'fly2dpd({self.det}, {self.motor1},{self.mot1_s}, {self.mot1_e}, {self.mot1_steps},' \
                        f'{self.motor2},{self.mot2_s},{self.mot2_e},{self.mot2_steps},{self.dwell_t:.5f})'

        self.text_scan_plan.setText(self.scan_plan)

        if self.mot1_steps * self.mot2_steps > self.flyscan_max_points():
                raise ValueError (f"scan points cannot exceed {self.flyscan_max_points():,}")
        
        if self.det.endswith('merlin') and self.dwell_t<0.02:
            raise ValueError("Merlin detector cannot scan with dwell time below 20 ms.")

    def copyForBatch(self):
        self.text_scan_plan.setText('yield from '+self.scan_plan)
        self.text_scan_plan.selectAll()
        self.text_scan_plan.copy()

    def copy_scan_plan_and_info(self):
        """Copy the scan plan and the scan info (resolution, time) to the clipboard as two lines."""
        plan = getattr(self, "scan_plan", "") or self.text_scan_plan.text().strip()
        info = " ".join(self.label_scan_info_calc.text().split())  # the label wraps over two lines
        if not plan:
            self.statusbar.showMessage("No scan plan yet: set the scan parameters first")
            return
        QApplication.clipboard().setText(f"{plan}\n{info}")
        self.statusbar.showMessage("Scan plan and scan info copied to the clipboard", 4000)

    def copyScanPlan(self):
        self.text_scan_plan.setText('<'+self.scan_plan)
        self.text_scan_plan.selectAll()
        self.text_scan_plan.copy()

    def _manual_roi_spec(self, mode=None):
        # Box role (fine_x, ..., theta) -> {"motor", "unit", "min", "max", "decimals"} from microscope_profiles.json.
        return self.microscope_profiles[mode or self.microscope_profiles["active"]]["manual_roi"]

    def update_manual_roi_box(self, mode):
        # Relabel and re-range the Manual ROI boxes for the microscope being activated.
        self.rb_zp_manual_roi.setChecked(mode == "ZP")
        self.rb_mll_manual_roi.setChecked(mode == "MLL")
        for slot, spec in self._manual_roi_spec(mode).items():
            getattr(self, f"label_manual_roi_{slot}").setText(spec["motor"].split(".")[-1])
            box = getattr(self, f"dsb_manual_roi_{slot}")
            box.setDecimals(spec["decimals"])
            box.setRange(spec["min"], spec["max"])
            box.setSuffix(f" {spec['unit']}")
        if self.cb_queue_use_curr_pos.isChecked():
            self.fill_current_pos()

    def get_manual_roi(self):
        # Start from the full current position (keeps motors with no box, e.g. zps.zpsx), then apply the boxes.
        roi = get_current_position(zp_flag=self.microscope_profiles["active"] == "ZP")
        for slot, spec in self._manual_roi_spec().items():
            roi[spec["motor"]] = getattr(self, f"dsb_manual_roi_{slot}").value()
        return roi

    def toggle_manual_roi_box(self, state):
        # Lock the manual motor-position entries while "use current position" is on;
        # disabling the whole group box would also disable the checkbox itself.
        use_current = bool(state)
        for slot in self._manual_roi_spec():
            getattr(self, f"dsb_manual_roi_{slot}").setEnabled(not use_current)
        self.fill_current_pos()

    @show_error_message_box
    def fill_current_pos(self):
        roi = get_current_position(zp_flag=self.microscope_profiles["active"] == "ZP")
        for slot, spec in self._manual_roi_spec().items():
            if spec["motor"] in roi:
                getattr(self, f"dsb_manual_roi_{slot}").setValue(roi[spec["motor"]])

    @show_error_message_box
    def send_to_queue(self):
        self.getScanValues()
        det_names = [d.name for d in eval(self.det)]
        scan_name = self.le_qplan_name.text()


        if self.rb_1d.isChecked():
            RM.item_add((BPlan("fly1dpd",
                det_names,
                self.motor1,
                self.mot1_s,
                self.mot1_e,
                self.mot1_steps,
                self.dwell_t)))

        else:
            if self.cb_queue_use_curr_pos.isChecked():
                roi = get_current_position(zp_flag=self.microscope_profiles["active"] == "ZP")
            else:
                roi = self.get_manual_roi()
                

            ic = sclr2_ch2.get()
            scan_time = self.mot1_steps * self.mot2_steps * self.dwell_t / 60

            
            if self.mot1_steps * self.mot2_steps > self.flyscan_max_points():
                raise ValueError (f"scan points cannot exceed {self.flyscan_max_points():,}")

            RM.item_add((BPlan("recover_pos_and_scan",
                            scan_name,
                            roi,
                            det_names,
                            self.motor1,
                            self.mot1_s,
                            self.mot1_e,
                            self.mot1_steps,
                            self.motor2,
                            self.mot2_s,
                            self.mot2_e,
                            self.mot2_steps,
                            self.dwell_t,
                            ic1_count = ic,
                            scan_time_min = scan_time)))

    @show_error_message_box
    def update_mosaic_estimate(self, *args):
        # Mirror mosaic_overlap_scan's math so the user sees the optimized ranges
        # and estimated fly time before the plan is queued (no hardware needed).
        max_travel = 25
        overlap_per = self.dsb_overlap_mosaic.value()
        xlen = self.sb_xrange_mosaic.value()
        ylen = self.sb_yrange_mosaic.value()
        dwell = self.dsb_dwell.value()
        step_size = self.sb_stepsize_mosaic.value()

        scan_dim = max_travel - round(max_travel * overlap_per * 0.01)
        if scan_dim <= 0 or step_size <= 0:
            self.te_mosaic_estimate.setPlainText(
                "Invalid parameters (overlap too high or step size is 0).")
            return

        x_tile = round(abs(xlen) / scan_dim)
        y_tile = round(abs(ylen) / scan_dim)
        if x_tile < 1 or y_tile < 1:
            self.te_mosaic_estimate.setPlainText(
                f"Range too small for one {scan_dim} um grid; increase X/Y range.")
            return

        xlen_updated = scan_dim * x_tile
        ylen_updated = scan_dim * y_tile
        num_steps = round(max_travel * 1000 / step_size)
        num_flys = x_tile * y_tile
        total_time = (num_steps ** 2) * dwell * 2 * num_flys / 60.0

        unit = "minutes"
        if total_time > 60:
            total_time /= 60.0
            unit = "hours"

        self.te_mosaic_estimate.setPlainText(
            f"Optimized X range : {xlen_updated} um\n"
            f"Optimized Y range : {ylen_updated} um\n"
            f"Grids             : {x_tile} x {y_tile}  (each {scan_dim} x {scan_dim} um)\n"
            f"Steps per grid    : {num_steps} x {num_steps}\n"
            f"# of fly scans    : {num_flys}\n"
            f"Est. scan time    : {total_time:.2f} {unit}")

    def send_mosaic_to_queue(self):
        """
        Queue a mosaic overlap scan for execution by QServer.
        Uses current GUI widget values.
        """
        self.getScanValues()
        # --- Collect detectors and scan metadata ---
        det_names = [d.name for d in eval(self.cb_det_list_mosaic.currentText())]
        scan_name = self.le_mosaic_plan_name.text()

        # --- Determine ROI based on motor type ---
        if self.motor1.startswith("ds"):
            roi = get_current_position(zp_flag=False)
        elif self.motor1.startswith("zp"):
            roi = get_current_position(zp_flag=True)
        else:
            raise ValueError(f"Unknown motor prefix: {self.motor1}")

        ic = sclr2_ch2.get()
        scan_time = 0.1  # Placeholder; can compute estimated time if desired

        # --- Submit to QServer queue ---
        RM.item_add(
            BPlan(
                "recover_pos_and_mosaic_qserver_plan",
                scan_name,
                roi,
                det_names,
                self.sb_yrange_mosaic.value(),       # ylen
                self.sb_xrange_mosaic.value(),       # xlen
                self.dsb_overlap_mosaic.value(),     # overlap %
                self.dsb_dwell.value(),              # dwell time
                self.sb_stepsize_mosaic.value(),     # step size
                ["Cr"],                              # plot_elem
                self.rb_mosaic_mll.isChecked(),      # mll flag
                ic,                                  # IC reading
                scan_time,                           # estimated scan time
                False,                               # do_confirm=False for queued
            )
        )

        print(f" Added mosaic overlap scan '{scan_name}' to QServer queue (do_confirm=False).")



    @show_error_message_box
    def run_fly_scan(self):
        #if self.initParams() is None:
            #return  # Stop scan due to earlier error
        self.getScanValues()

        if caget("XF:03IDB-PPS{PSh}Sts:Cls-Sts") == 1:
            choice = QMessageBox.question(self, 'Warning',
                f"Photon shutter is closed, Do you wan to open it before starting?", QMessageBox.Yes |
                QMessageBox.No, QMessageBox.No)

            if choice == QMessageBox.Yes:
                caput("XF:03IDB-PPS{PSh}Cmd:Opn-Cmd",1)
                QtTest.QTest.qWait(2000)

            else:
                pass
        if caget("XF:03IDC-ES{Det:Vort-Ax:X}Mtr.VAL") > 25:
            if not getattr(self, "ignore_vortical_warning", False):
                msg_box = QMessageBox(self)
                msg_box.setIcon(QMessageBox.Warning)
                msg_box.setWindowTitle("Warning")
                msg_box.setText("Vortical detector is out, ignore and continue?")
                yes_button = msg_box.addButton(QMessageBox.Yes)
                no_button = msg_box.addButton(QMessageBox.No)
                msg_box.setDefaultButton(no_button)

                # Add the checkbox
                dont_show = QCheckBox("Don't show this message again")
                msg_box.setCheckBox(dont_show)

                msg_box.exec_()

                if msg_box.clickedButton() == yes_button:
                    if dont_show.isChecked():
                        self.ignore_vortical_warning = True
                    pass
                else:
                    return

        if self.rb_1d.isChecked():

            if self.tot_t_1d>1.0:
                choice = QMessageBox.question(self, 'Warning',
                                f"Total scan time is {self.tot_t_1d :.2f}. Continue?", QMessageBox.Yes |
                                QMessageBox.No, QMessageBox.No)

                if choice == QMessageBox.Yes:
                    #self.progress_bar_update(self.mot1_steps,int(self.dwell_t*10000))
                    # RE(fly1d(eval(self.det),
                    #          eval(self.motor1),
                    #          self.mot1_s,
                    #          self.mot1_e,
                    #          self.mot1_steps,
                    #          self.dwell_t))

                    self._log_fly_scan("fly1dpd")
                    RE(fly1dpd(eval(self.det),
                            eval(self.motor1),
                            self.mot1_s,
                            self.mot1_e,
                            self.mot1_steps,
                            self.dwell_t))

                else:
                    return

            else:
                #self.progress_bar_update(self.mot1_steps,int(self.dwell_t*10000))
                # RE(fly1d(eval(self.det),
                #          eval(self.motor1),
                #          self.mot1_s,
                #          self.mot1_e,
                #          self.mot1_steps,
                #          self.dwell_t))

                self._log_fly_scan("fly1dpd")
                RE(fly1dpd(eval(self.det),
                        eval(self.motor1),
                        self.mot1_s,
                        self.mot1_e,
                        self.mot1_steps,
                        self.dwell_t))
        else:
            if self.fly_motor_dict[self.motor1] == self.fly_motor_dict[self.motor2]:
                msg = QErrorMessage(self)
                msg.setWindowTitle("Flyscan Motors are the same")
                msg.showMessage(f"Choose two different motors for 2D scan. You selected {self.fly_motor_dict[self.motor1].name}")
                return
            elif self.tot_t_2d>5.0:
                    choice = QMessageBox.question(self, 'Warning',
                                f"Total scan time is more than {self.tot_t_2d :.2f}. Continue?",
                                QMessageBox.Yes |
                                QMessageBox.No, QMessageBox.No)

                    if choice == QMessageBox.Yes:

                        #self.progress_bar_update(self.mot1_steps*self.mot2_steps,int(self.dwell_t*10000))
                        self._log_fly_scan("fly2dpd")
                        RE(fly2dpd(eval(self.det),
                                 eval(self.motor1),
                                 self.mot1_s,
                                 self.mot1_e,
                                 self.mot1_steps,
                                 eval(self.motor2),
                                 self.mot2_s,
                                 self.mot2_e,
                                 self.mot2_steps,
                                 self.dwell_t))

                    else:
                        return

            else:

                #self.progress_bar_update(self.mot1_steps*self.mot2_steps,int(self.dwell_t*10000))
                self._log_fly_scan("fly2dpd")
                RE(fly2dpd(eval(self.det),
                         eval(self.motor1),
                         self.mot1_s,
                         self.mot1_e,
                         self.mot1_steps,
                         eval(self.motor2),
                         self.mot2_s,
                         self.mot2_e,
                         self.mot2_steps,
                         self.dwell_t))


    def progress_bar_update(self, tot_points, update_interval):

        tot_pv = "XF:03IDC-ES{Sclr:1}NuseAll"
        complete_pv = "XF:03IDC-ES{Sclr:1}CurrentChannel"

        self.pbar_flyscan.setRange(0,tot_points)
        self.points_update_thread =  updateScanProgress(tot_pv,
                                                        complete_pv,
                                                        update_interval)
        #disable plotting buttons also
        self.points_update_thread.started.connect(lambda:self.start.setEnabled(False))
        self.points_update_thread.completed_points.connect(self.pbar_flyscan.setValue)
        self.points_update_thread.finished.connect(lambda:self.pbar_flyscan.setRange(0,100))
        self.points_update_thread.finished.connect(lambda:self.pbar_flyscan.setValue(100))
        self.points_update_thread.finished.connect(self.points_update_thread.terminate)
        self.points_update_thread.finished.connect(lambda:self.start.setEnabled(True))

        self.points_update_thread.start()

    def disableMot2(self):
        self.y_start.setEnabled(False)
        self.y_end.setEnabled(False)
        self.y_step.setEnabled(False)

    def enableMot2(self):
        self.y_start.setEnabled(True)
        self.y_end.setEnabled(True)
        self.y_step.setEnabled(True)


    def fill_common_scan_params(self):
        #TODO Find a better way
        button_name = self.sender()
        button_names = {'pb_2020': (20, 20, 100, 100, 0.005),
                        'pb_3030': (28, 28, 56, 56, 0.005),
                        'pb_66': (6, 6, 100, 100, 0.005),
                        'pb_22': (2, 2, 100, 100, 0.005)
                        }
        if button_name.objectName() in button_names.keys():
            valsToFill = button_names[button_name.objectName()]
            self.x_start.setValue(valsToFill[0] / -2)
            self.x_end.setValue(valsToFill[0] / 2)
            self.y_start.setValue(valsToFill[1] / -2)
            self.y_end.setValue(valsToFill[1] / 2)
            self.x_step.setValue(valsToFill[2])
            self.y_step.setValue(valsToFill[3])
            
            if self.rb_1d.isChecked():
                self.dwell.setValue(valsToFill[4]*10)
            else:
                self.dwell.setValue(valsToFill[4])

    def quit_scan(self):
        
        RE.request_pause(True)
        QtTest.QTest.qWait(5000)
        plt.close()
        RE.abort()
        QtTest.QTest.qWait(2000)
        self.mbox1 = QMessageBox.information(self, "info","Scan aborted")
        
        #self.mbox1.setText("Scan aborted")
        

    def requestScanPause(self):
        RE.request_pause(True)
        self.pb_REAbort.setEnabled(True)
        self.pb_REResume.setEnabled(True)

    def scanAbort(self):
        RE.abort()
        self.pb_REAbort.setEnabled(False)
        self.pb_REResume.setEnabled(False)

    def scanResume():
        RE.resume()
        self.pb_REAbort.setEnabled(False)
        self.pb_REResume.setEnabled(False)

    #TODO change to PV based
    @show_error_message_box
    def moveAMotor(self, val_box, mot_name, unit_conv_factor= 1, neg=False):

        if neg:
            move_by = val_box.value() * -1
        else:
            move_by = val_box.value()

        RE(bps.movr(mot_name, move_by * unit_conv_factor))
        #mot_name.move(mot_name.position+move_by * unit_conv_factor) #avoids RE errors if user clicks frequently 
        self.statusbar.showMessage(f'{mot_name.name} moved by {move_by} um to {mot_name.position:.4f}')

    @show_error_message_box
    def move_motor_with_pv(self, val_box, mot_name, unit_conv_factor= 1, neg=False):

        if mot_name.prefix != "":
            pv_name = mot_name.prefix
            position = mot_name.position

        else:
            pv_name = mot_name.report["pv"]
            position = mot_name.report["position"]

        if neg:
            move_by = val_box.value() * -1
        else:
            move_by = val_box.value()

        caput(pv_name, position+move_by * unit_conv_factor)
        self.statusbar.showMessage(f'{mot_name.name} moved by {move_by} um to {position + move_by * unit_conv_factor:.4f}')

    def connect_zp_stages(self):
        #zp navigation
        self.pb_move_smarx_pos.clicked.connect(lambda:self.move_smarx())
        self.pb_move_smary_pos.clicked.connect(lambda:self.move_smary())
        self.pb_move_smarz_pos.clicked.connect(lambda:self.move_smarz())
        self.pb_move_zpsth_pos.clicked.connect(lambda:self.move_zpth())
        self.pb_move_zpz_pos.clicked.connect(lambda:self.move_zpz1())

        self.pb_move_smarx_neg.clicked.connect(lambda: self.move_smarx(neg_=True))
        self.pb_move_smary_neg.clicked.connect(lambda: self.move_smary(neg_=True))
        self.pb_move_smarz_neg.clicked.connect(lambda: self.move_smarz(neg_=True))
        self.pb_move_zpsth_pos_neg.clicked.connect(lambda: self.move_zpth(neg_=True))
        self.pb_move_zpz_neg.clicked.connect(lambda: self.move_zpz1(neg_=True))
        self.pb_zp_stop_all_sample.clicked.connect(lambda:stop_all_zp_motion())


    def move_smarx(self, neg_=False):
        """Move SMARX using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_smarx, smarx, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, smarx, self.db_move_smarx, self.motion_notifier, neg=neg_)

    def move_smary(self, neg_=False):
        """Move SMARY using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_smary, smary, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, smary, self.db_move_smary, self.motion_notifier, neg=neg_)

    def move_smarz(self, neg_=False):
        """Move SMARZ using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_smarz, smarz, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, smarz, self.db_move_smarz, self.motion_notifier, neg=neg_)

    def move_zpth(self, neg_=False):
        """Move ZPSTH using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_zpsth, zpsth, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, zpsth, self.db_move_zpsth, self.motion_notifier, neg=neg_)

    def move_zpz1(self, neg_=False):
        if neg_:

            RE(movr_zpz1(self.db_move_zpz.value() * 0.001 * -1))

        else:
            RE(movr_zpz1(self.db_move_zpz.value() * 0.001))

    #mll
    def connect_mll_stages(self):
        #mll navigation
        self.pb_move_dsx_pos.clicked.connect(lambda:self.move_dsx())
        self.pb_move_dsy_pos.clicked.connect(lambda:self.move_dsy())
        self.pb_move_dsz_pos.clicked.connect(lambda:self.move_dsz())
        self.pb_move_dth_pos.clicked.connect(lambda:self.move_dsth())
        self.pb_move_sbz_pos.clicked.connect(lambda:self.move_sbz())
        self.pb_move_sbx_pos.clicked.connect(lambda:self.move_sbx())
        self.pb_move_dsx_neg.clicked.connect(lambda: self.move_dsx(neg_=True))
        self.pb_move_dsy_neg.clicked.connect(lambda: self.move_dsy(neg_=True))
        self.pb_move_dsz_neg.clicked.connect(lambda: self.move_dsz(neg_=True))
        self.pb_move_dth_pos_neg.clicked.connect(lambda: self.move_dsth(neg_=True))
        self.pb_move_sbz_neg.clicked.connect(lambda: self.move_sbz(neg_=True))
        self.pb_move_sbx_neg.clicked.connect(lambda: self.move_sbx(neg_=True))
        self.pb_mll_stop_all_sample.clicked.connect(lambda:stop_all_mll_motion())
        #self.pb_osa_out.clicked.connect(lambda: self.runTask(lambda:self.ZP_OSA_OUT()))
        self.pb_mll_osa_out.clicked.connect(lambda:self._confirm_and_run("Move the MLL OSA out.", self.mll_osa_OUT))
        self.pb_mll_osa_in.clicked.connect(lambda:self._confirm_and_run("Move the MLL OSA in.", self.mll_osa_IN))
        self.pb_mll_bs_out.clicked.connect(lambda:self._confirm_and_run("Move the MLL beamstop out.", self.mll_bs_out_))
        self.pb_mll_bs_in.clicked.connect(lambda:self._confirm_and_run("Move the MLL beamstop in.", self.mll_bs_in_))
        #self.pb_mll_lens_out.clicked.connect(lambda: self.runTask(lambda:RE(mll_lens_out())))
        #self.pb_mll_lens_in.clicked.connect(lambda: self.runTask(lambda:RE(mll_lens_in())))
        self.pb_mll_lens_out.clicked.connect(lambda:self._confirm_and_run("Move the MLL lenses out.", self.mll_lens_out_))
        self.pb_mll_lens_in.clicked.connect(lambda:self._confirm_and_run("Move the MLL lenses in.", self.mll_lens_in_))
        self.pb_mlls_to_upstream.clicked.connect(lambda:self._confirm_and_run("Move the MLLs upstream.", self.mll_to_upstream_))
        self.pb_mlls_to_downstream.clicked.connect(lambda:self._confirm_and_run("Move the MLLs downstream.", self.mll_to_downstream_))
        self.pb_mll_sample_in.clicked.connect(lambda:self._confirm_and_run("Move the MLL sample in.", self.mll_sample_in_))
        self.pb_mll_sample_out.clicked.connect(lambda:self._confirm_and_run("Move the MLL sample out.", self.mll_sample_out_))
        #mll osa / beam stop jog
        for axis in ("osax", "osay", "bsx", "bsy"):
            getattr(self, f"pb_mll_{axis}_pos").clicked.connect(lambda _=False, a=axis: self.move_mll_osa_bs(a))
            getattr(self, f"pb_mll_{axis}_neg").clicked.connect(lambda _=False, a=axis: self.move_mll_osa_bs(a, neg_=True))

    @show_error_message_box
    def move_mll_osa_bs(self, axis, neg_=False):
        """Move MLL OSA or beamstop using non-blocking jog (works during scans)."""
        motor = getattr(mllosa if axis.startswith("osa") else mllbs, axis)
        display_widget = getattr(self, f"db_move_mll_{axis}")
        
        if not self.motion_notifier:
            # Fallback to old method if notifier not available
            self.move_motor_with_pv(display_widget, motor, 1, neg=neg_)
            return
        
        from scripts_to_test import jog_motor
        jog_motor(self, motor, display_widget, self.motion_notifier, neg=neg_)
    
    @show_error_message_box
    def _confirm_and_run(self, description, action):
        choice = QMessageBox.question(
            self, "Confirm MLL Motion",
            f"{description}\n\nMake sure this motion is safe. Proceed?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice == QMessageBox.Yes:
            action()

    def move_dsx(self, neg_=False):
        """Move DSX using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            # Fallback to old method if notifier not available
            self.move_motor_with_pv(self.db_move_dsx, dsx, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, dsx, self.db_move_dsx, self.motion_notifier, neg=neg_)

    def move_dsy(self, neg_=False):
        """Move DSY using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.move_motor_with_pv(self.db_move_dsy, dsy, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, dsy, self.db_move_dsy, self.motion_notifier, neg=neg_)

    def move_dsz(self, neg_=False):
        """Move DSZ using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.move_motor_with_pv(self.db_move_dsz, dsz, 1, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, dsz, self.db_move_dsz, self.motion_notifier, neg=neg_)

    def move_dsth(self, neg_=False):
        """Move DSTH using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_dsth, dsth, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, dsth, self.db_move_dsth, self.motion_notifier, neg=neg_)

    def move_sbz(self, neg_=False):
        """Move SBZ using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_sbz, sbz, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, sbz, self.db_move_sbz, self.motion_notifier, neg=neg_)

    def move_sbx(self, neg_=False):
        """Move SBX using non-blocking jog (works during scans)."""
        if not self.motion_notifier:
            self.moveAMotor(self.db_move_sbx, sbx, neg=neg_)
            return
        from scripts_to_test import jog_motor
        jog_motor(self, sbx, self.db_move_sbx, self.motion_notifier, neg=neg_)


    #Energy change ui


    #energy change
    def connect_energy_change(self):
        #print("energy_change")
        # Prefill dsb_target_e from the live mono energy once PVs connect.
        self._target_e_initialized = False
        self.pb_move_energy.clicked.connect(lambda:self.change_energy(self.dsb_target_e.value()))
        self.pb_energy_change_w_sid.clicked.connect(lambda:self.move_energy_with_sid_gui(self.sb_energy_sid.value()))
        self.dsb_target_e.valueChanged.connect(lambda:self.update_energy_calc(self.dsb_target_e.value()))
        self.sb_harmonic.valueChanged.connect(lambda:self.update_energy_calc(self.dsb_target_e.value()))

        # Calibration foil wheel: one button per slot; moves foil_wheel.motor without RE and without waiting
        self.foil_wheel_widget = FoilWheelWidget(lambda: globals().get("foil_wheel"),
                                                 self.lbl_foil_status, self.lbl_foil_position)
        self._placeholder_layout("w_foil_wheel").addWidget(self.foil_wheel_widget)
        self.foil_wheel_widget.message.connect(self.statusbar.showMessage)
        self.pb_foil_refresh.clicked.connect(self.foil_wheel_widget.refresh)
        self.pb_foil_stop.clicked.connect(self.foil_wheel_widget.stop)
        self.energy.installEventFilter(self)  # read the wheel when the Energy Change tab opens

        # Seed the target energy with the current mono energy at startup instead
        # of waiting for the first live-update tick (thread may be disabled).
        if not OFFLINE_MODE:
            current_e = caget("XF:03ID{}Energy-I")
            if current_e and current_e > 0:
                self._target_e_initialized = True
                self.dsb_target_e.setValue(current_e)
                self.update_energy_calc(current_e)


    def update_energy_calc(self, target_energy):

        print("calculating energy values")

        ugap,hrm,dcm_p,dcm_r,hfm_p,mirror_coating = Energy.get_values(target_energy)
        calc_zpz1 = calc_zpz_with_energy(target_energy)
        '''
        target_pitch = Energy.calculatePitch(target_energy)
        target_mirror_coating = Energy.findAMirror(target_energy)

        if self.sb_harmonic.value() == -1:
            target_ugap = Energy.gap(target_energy)
        else:
            target_ugap = Energy.gap(target_energy, self.sb_harmonic.value())

        print(f"{target_pitch = :.4f},{target_ugap[0] = :.1f},{target_mirror_coating} ")
        '''
        self.dsb_target_ugap.setValue(ugap)
        self.dsb_target_pitch.setValue(dcm_p)
        self.cb_target_coating.setCurrentText(mirror_coating)
        self.sb_calc_harmonic.setValue(hrm)
        self.dsb_target_roll.setValue(dcm_r)
        self.dsb_hfm_target_pitch.setValue(hfm_p)
        self.dsb_ZPZ1TargetPos_energy.setValue(calc_zpz1)

        return ugap,hrm,dcm_p,dcm_r,hfm_p,mirror_coating
    
    @show_error_message_box
    def move_to_user_input_pos():
        
        targetE = self.dsb_target_e.value()
        gap_ = self.dsb_target_ugap.value()
        dcm_p_ = self.dsb_target_pitch.value()
        mirror_ = self.cb_target_coating.text()
        hram_ = self.sb_calc_harmonic.value()
        dcm_r_ = self.dsb_target_roll.value()
        hfm_p_ = self.dsb_hfm_target_pitch.value()

        RE(bps.mov(ugap, gap_))
        logger.info("Gap moved")
    
        logger.info(f"Mono Energy Target = {targetE}")
        
        try:
            RE(bps.mov(e,targetE, timeout = 180))
        except FailedStatus:
            RE(bps.mov(e,targetE, timeout = 180))
        except: raise Error("Mono motio failed")


            
        logger.info(f"Moving {dcm_p_ = :4f}")
        if abs(dcm_p_)>2 or abs(dcm_r_)>2 or abs(hfm_p)>2:
            raise ValueError("Incorrect calculation of dcm_p, dcm_r ot hfm_p positions; aborting")
        else:
            RE(bps.mov(dcm.p,dcm_p_))

        logger.info(f"Moving {dcm_r_target = :4f}")
        RE(bps.mov(dcm.r,dcm_r_))

        logger.info(f"Moving {hfm_p_target = :4f}")
        RE(bps.mov(m2.p, hfm_p_))

        #change merlin energy
        caput("XF:03IDC-ES{Merlin:1}cam1:Acquire",0)
        caput("XF:03IDC-ES{Merlin:1}cam1:OperatingEnergy", targetE)
        
        #change merlin energy
        caput("XF:03IDC-ES{Merlin:2}cam1:Acquire",0)
        caput("XF:03IDC-ES{Merlin:2}cam1:OperatingEnergy", targetE)
        
        MirrorPos = {'Si':(21,-4),'Cr':(5,15),'Rh':(30,-12),'Pt':(13.5,4)}  
        positions = MirrorPos[mirror_]
        RE(bps.mov(m1.y, positions[0], m2.y, positions[1] ))
            
        logger.info("Energy change completed")


    def move_energy_with_scan_num(sid):
        h = db[-1]
        bl = h.table('baseline')
        target_ugap = bl['ugap_readback'][1]
        taget_e = bl['energy'][1]
        target_p = bl['dcm_p'][1]
        target_m2_p = bl['m2_p'][1]
        target_r = bl['dcm_r'][1]
        target_zpz1 = bl['zpz1'][1]
        target_m1_y = bl['m1_y'][1]
        target_m2_y = bl['m2_y'][1]

        print(f"{target_ugap = }, {taget_e =}, {target_p =} \n {target_m2_p = },{target_r=}, {target_zpz1=}")


    @show_error_message_box
    @with_motion_feedback(title="Energy Change \n Auto-Alignment in progress....", success_msg="Energy change complete.")
    def change_energy_(self, target_energy):
        target_energy = self.dsb_target_e.value()

        if not caget('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL') < -50:
            fs_choice = QMessageBox.question(
                self, 'Info',
                "Do you want to insert front end fluorescence camera?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if fs_choice == QMessageBox.Yes:
                caput('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL', -57.)
                caput("XF:03IDA-BI{FS:1-CAM:1}cam1:Acquire", 1)

        choice = QMessageBox.question(
            self, 'Confirm Motion',
            f"Target energy: {target_energy:.2f} eV\n"
            f"Move mirrors: {self.cb_change_energy_only.isChecked()}\n\nContinue?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )

        if choice != QMessageBox.Yes:
            return

        # Show motion in progress dialog
        progress = QProgressDialog("Motion in progress...", None, 0, 0, self)
        progress.setWindowTitle("Please Wait")
        progress.setWindowModality(Qt.ApplicationModal)
        progress.setCancelButton(None)
        progress.show()
        QApplication.processEvents()  # Make sure the dialog appears

        try:
            if self.cb_change_energy_only.isChecked():
                RE(Energy.move(
                    target_energy,
                    self.sb_harmonic.value(),
                    moveMonoPitch=False,
                    moveMirror="ignore",
                    move_dcm_roll=False,
                    move_hfm_pitch=False
                ))
            else:
                RE(Energy.move(target_energy, self.sb_harmonic.value()))

            if self.cb_beam_at_ssa2.isChecked():
                RE(find_beam_at_ssa2(max_iter=self.sb_max_iter.value()))

            QMessageBox.information(self, "Done", "Motion complete.")
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"Motion failed:\n{str(exc)}")
        finally:
            progress.close()
    
    @show_error_message_box
    @with_motion_feedback(title="Energy Move", success_msg="Energy change complete.")
    def change_energy(self,target_energy):

        target_energy = self.dsb_target_e.value()
        if not caget('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL')<-50:

            fs_choice = QMessageBox.question(self, 'Info',
            f"Do you want to insert front end fluorescence camera?",
            QMessageBox.Yes |
            QMessageBox.No, QMessageBox.No)
            if fs_choice == QMessageBox.Yes:

                caput('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL', -57.)
                caput("XF:03IDA-BI{FS:1-CAM:1}cam1:Acquire",1)

            else:
                pass

        choice = QMessageBox.question(self, 'Info',
        f"{target_energy = :.2f}, move mirrors = self.cb_change_energy_only.isChecked(), Continue?",
        QMessageBox.Yes |
        QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:

            if self.cb_change_energy_only.isChecked():

                #qmsg = QMessageBox.information(self, "info","Energy change in progress")

                RE(Energy.move(target_energy, 
                               self.sb_harmonic.value(),
                               moveMonoPitch = False,
                               moveMirror = "ignore",
                               move_dcm_roll = False,
                               move_hfm_pitch = False
                               ))

            else:
                RE(Energy.move(target_energy, self.sb_harmonic.value()))

            if self.cb_beam_at_ssa2.isChecked():
                RE(find_beam_at_ssa2(max_iter = self.sb_max_iter.value()))

            #qmsg.done

        else:
            return
    
    @show_error_message_box
    @with_motion_feedback(title="Energy Change", success_msg="Energy change complete.")
    def move_energy_with_sid_gui(self, sid):

        QMessageBox.question(self, "Warning", f"Move energy to values from scan id {sid}?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if QMessageBox.Yes:
            RE(move_energy_with_sid(sid))

        else:
            return

        
    @show_error_message_box
    @with_motion_feedback(title="ZP to cam 11", success_msg="ZP microscope is ready for cam11 view.")
    def zp_to_cam11_view_(self):
        RE(zp_to_cam11_view())

    @show_error_message_box
    @with_motion_feedback(title="ZP to nanobeam", success_msg="ZP microscope is ready for nanobeam.")
    def zp_to_nanobeam_(self):
        RE(zp_to_nanobeam())

    # MLL optics (OSA, beamstop, lenses): ophyd moves in a background thread, zeroed before OUT and
    # returned to 0 within 1 um (3 tries) on IN; see mll_optics.py / mll_optics.json
    def _run_mll_optics(self, title, success_msg, task, then=None):
        """Run task(ns, params, report) in the background; progress in the status bar, result in a dialog.
        then: optional callable run on the GUI thread after success (e.g. an RE plan)."""
        if getattr(self, "_mll_optics_job", None) is not None:
            QMessageBox.warning(self, title, "An MLL optics move is still running; wait for it to finish.")
            return
        params = mll_optics.load_optics_config(os.path.join(ui_path, "mll_optics.json"))
        progress = QProgressDialog("Motion in progress... (see the status bar)", None, 0, 0, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.NonModal)
        progress.setCancelButton(None)
        progress.show()
        reporter = mll_optics.Reporter(self)
        reporter.message.connect(self.statusbar.showMessage)
        self._mll_optics_job = reporter

        def finish():
            progress.close()
            self._mll_optics_job = None
            reporter.deleteLater()

        def done(_result):
            finish()
            try:
                if then is not None:
                    then()
                QMessageBox.information(self, title, success_msg)
            except Exception as exc:
                show_error_report(self, title, "Motion failed", title, exc)

        def failed(exc):
            finish()
            if isinstance(exc, mll_optics.Refused):  # safety check said no; nothing moved
                self.statusbar.showMessage(f"{title} refused: {exc}")
                QMessageBox.warning(self, title, str(exc))
                return
            self.statusbar.showMessage(f"{title} FAILED: {exc}")
            try:
                raise exc  # show_error_report reads the active traceback
            except Exception as err:
                show_error_report(self, title, "Motion failed", title, err)

        reporter.done.connect(done)
        reporter.failed.connect(failed)
        mll_optics.run_in_thread(lambda report: task(globals(), params, report), reporter)

    def mll_to_cam11_view_(self):
        self._run_mll_optics("MLL to cam11", "MLL microscope is ready for cam11 view.",
                             mll_optics.to_cam11_view, then=lambda: RE(go_det("cam11")))

    def mll_to_nanobeam_(self):
        self._run_mll_optics("MLL to nanobeam", "MLL microscope is ready for nanobeam.", mll_optics.to_nanobeam)


    @show_error_message_box
    @with_motion_feedback(title="ZP OSA Move", success_msg="ZP OSA Y moved OUT.")
    def ZP_OSA_OUT(self):
        RE(zp_osa_out())
        self.statusbar.showMessage('OSA Y moved OUT')


    @show_error_message_box
    @with_motion_feedback(title="ZP OSA Move", success_msg="ZP OSA Y moved IN.")
    def ZP_OSA_IN(self):
        RE(zp_osa_in())
        self.statusbar.showMessage('OSA Y IN')

    def mll_osa_IN(self):
        self._run_mll_optics("MLL OSA Move", "MLL OSA X moved IN (at 0).",
                             lambda ns, params, report: mll_optics.move_in(ns, params, ["osa"], report))

    def mll_osa_OUT(self):
        def task(ns, params, report):
            mll_optics.check_at_zero(ns, params, ["osa"])
            mll_optics.close_c_shutter(params, report, caput)  # for safety, as before
            return mll_optics.move_out(ns, params, ["osa"], report)
        self._run_mll_optics("MLL OSA Move", "MLL OSA X moved OUT.", task)

    def mll_bs_out_(self):
        self._run_mll_optics("MLL BS Move", "MLL beamstop moved OUT.",
                             lambda ns, params, report: mll_optics.move_out(ns, params, ["bs"], report))

    def mll_bs_in_(self):
        self._run_mll_optics("MLL BS Move", "MLL beamstop moved IN (at 0).",
                             lambda ns, params, report: mll_optics.move_in(ns, params, ["bs"], report))

    def mll_lens_out_(self):
        self._run_mll_optics("MLL Lens Move", "MLL lenses moved OUT.", mll_optics.lens_out)

    def mll_lens_in_(self):
        self._run_mll_optics("MLL Lens Move", "MLL lenses moved IN (at 0).",
                             lambda ns, params, report: mll_optics.move_in(ns, params, ["lens"], report))

    @show_error_message_box
    @with_motion_feedback(title="MLL Move", success_msg="MLLs moved upstream.")
    def mll_to_upstream_(self):
        RE(mll_to_upstream())
        self.statusbar.showMessage('MLLs moved upstream')

    @show_error_message_box
    @with_motion_feedback(title="MLL Move", success_msg="MLLs moved downstream.")
    def mll_to_downstream_(self):
        RE(mll_to_downstream())
        self.statusbar.showMessage('MLLs moved downstream')

    @show_error_message_box
    @with_motion_feedback(title="MLL Sample Move", success_msg="MLL sample moved IN.")
    def mll_sample_in_(self):
        RE(mll_sample_in())
        self.statusbar.showMessage('MLL sample moved IN')

    @show_error_message_box
    @with_motion_feedback(title="MLL Sample Move", success_msg="MLL sample moved OUT.")
    def mll_sample_out_(self):
        RE(mll_sample_out())
        self.statusbar.showMessage('MLL sample moved OUT')

    @show_error_message_box
    @with_motion_feedback(title="ZP BSY Move", success_msg="ZP BSY motion completed.")
    def ZP_BS_OUT(self):

        RE(zp_bs_out())
        self.statusbar.showMessage('BS Y moved OUT')

    @show_error_message_box
    @with_motion_feedback(title="ZP BSY Move", success_msg="ZP BSY motion completed.")
    def ZP_BS_IN(self):
        RE(zp_bs_in())
        self.statusbar.showMessage('BS Y moved in')
            

    def _open_cam_page(self, url, suppress_interval_s=900):
        # Ask before opening a webcam tab; a checkbox lets the user suppress the
        # prompt for suppress_interval_s seconds so repeated clicks aren't annoying.
        until = self._cam_page_suppressed_until.get(url)
        if until is not None and datetime.now() < until:
            return

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setWindowTitle("Camera Check")
        msg_box.setText("Open the camera webpage to verify this motion is safe?")
        yes_button = msg_box.addButton(QMessageBox.Yes)
        msg_box.addButton(QMessageBox.No)
        msg_box.setDefaultButton(yes_button)
        dont_ask = QCheckBox("Don't ask again for 15 minutes")
        msg_box.setCheckBox(dont_ask)
        msg_box.exec_()

        if dont_ask.isChecked():
            self._cam_page_suppressed_until[url] = (
                datetime.now() + timedelta(seconds=suppress_interval_s))

        if msg_box.clickedButton() == yes_button:
            self.client.open(url)

    def connect_detectors_and_cameras(self):

        # Detector/Camera Motions
        #Merlin
        self.pb_merlinOUT.clicked.connect(lambda:self.merlinOUT())
        self.pb_merlinIN.clicked.connect(lambda:self.merlinIN())
        self.pb_eiger_in.clicked.connect(lambda:self.eigerIN())
        self.pb_stop_merlin.clicked.connect(lambda:diff.stop())
        self.pb_merlin_filterIN.clicked.connect(lambda:toggle_merlin_filter(filter_to = "in"))
        self.pb_merlin_filterOUT.clicked.connect(lambda:toggle_merlin_filter(filter_to = "out"))

        # Eiger attenuators A/B/C: write the ioLogic channel, then follow its readback (no RE, GUI not blocked)
        self._eiger_filter_target = {}
        self._eiger_relay = _ResultRelay(self)  # status read in the background, shown on the GUI thread
        self._eiger_relay.done.connect(self._show_eiger_filter_states)
        self._eiger_reading = False
        for f in EIGER_FILTERS:
            getattr(self, f"pb_eiger_filter_{f}_in").clicked.connect(lambda _, f=f: self.set_eiger_filter(f, 1))
            getattr(self, f"pb_eiger_filter_{f}_out").clicked.connect(lambda _, f=f: self.set_eiger_filter(f, 0))
        self.tab_det_controls.installEventFilter(self)  # read the Eiger filter status when the tab opens

        # Attenuators: each button toggles one filter (pressed in = inserted)
        for name, (bank, thickness) in ATTENUATOR_BUTTONS.items():
            button = getattr(self, name)
            button.clicked.connect(lambda checked, b=button, f=bank, t=thickness: self.set_attenuator(b, f, t, checked))
        # Read the filter status only when the Filters tab is opened (no live polling).
        self.tab_det_filters.installEventFilter(self)
        # ANC-350 tab: reboot / power the ANC350 controllers (profile devices anc350_iocs, anc350_pdu)
        self.anc350_panel = Anc350Panel(load_anc350_config(os.path.join(ui_path, "anc350.json")),
                                        lambda: (globals().get("anc350_iocs"), globals().get("anc350_pdu")), self)
        self.anc350_panel.message.connect(self.statusbar.showMessage)
        self.tab_det_anc350.installEventFilter(self)  # read the status when the tab opens
        for bank in ("al_filter", "si_filter"):
            getattr(self, f"pb_{bank}_insert_all").clicked.connect(lambda _, f=bank: self.set_attenuator_bank(f, True))
            getattr(self, f"pb_{bank}_remove_all").clicked.connect(lambda _, f=bank: self.set_attenuator_bank(f, False))
        # Transmission calculator: estimate, suggest filters for a target; plots right of the group update by themselves
        self._atten_suggestion = None
        self.atten_plot = make_attenuation_panel()
        self._placeholder_layout("w_atten_plot").addWidget(self.atten_plot)
        self.db_atten_energy.valueChanged.connect(self._atten_energy_changed)
        self.le_atten_target.returnPressed.connect(self.suggest_attenuators)
        self.pb_atten_suggest.clicked.connect(self.suggest_attenuators)
        self.pb_atten_apply.clicked.connect(self.apply_attenuator_suggestion)

        #fluorescence det
        self.pb_vortexOUT.clicked.connect(lambda:self.vortexOUT())
        self.pb_vortexIN.clicked.connect(lambda:self.vortexIN())
        #self.pb_stop_fluor.clicked.connect(lambda:caput("XF:03IDC-ES{Det:Vort-Ax:X}Mtr.STOP",1))
        self.pb_stop_fluor.clicked.connect(lambda:fdet1.x.stop())
        #cam06
        self.pb_cam6IN.clicked.connect(lambda:self.cam6IN())
        self.pb_cam6OUT.clicked.connect(lambda:self.cam6OUT())
        self.pb_CAM6_IN.clicked.connect(lambda:self.cam6IN())
        self.pb_CAM6_OUT.clicked.connect(lambda:self.cam6OUT())
        self.pb_CAM6_LASER.clicked.connect(lambda:self.cam6LASER())
        self.pb_laser_in.clicked.connect(lambda:RE(self.cam06_laser_in))
        #cam11
        self.pb_cam11IN.clicked.connect(lambda:self.cam11IN())
        self.pb_stop_cam11.clicked.connect(lambda:diff.stop())
        self.pb_cam11_flatfield.clicked.connect(lambda:take_cam11_flatfield())
        self.pb_cam11_disable_flatfield.clicked.connect(lambda:caput("XF:03IDC-ES{CAM:11}Proc1:EnableFlatField",0))

        #flatfield corrections
        self.cb_dets_for_ff_corr.addItems(det_and_camera_names_data)


        #update det positions
        self.cb_det_names_for_pos.addItems(det_and_camera_names_motion)
        #self.pb_update_dets_pos.clicked.connect(lambda:update_det_pos(self.cb_det_names_for_pos.currentText()))
        self.pb_update_dets_pos.clicked.connect(lambda:QMessageBox.warning(self,"Button disabled","Update detector position from button is disabled. Edit ~/.ipython/profile_collecton/startup/diff_det_pos.json to modify detector positions.\nAborting..."))



        #dexela
        self.pb_dexela_IN.clicked.connect(lambda:self.dexela_motion(move_to = 0))
        self.pb_dexela_OUT.clicked.connect(lambda:self.dexela_motion(move_to = 400))
        self.pb_stop_dexela.clicked.connect(lambda:caput("XF:03IDC-ES{Stg:FPDet-Ax:Y}Mtr.STOP",1))

        #light
        self.pb_light_ON.clicked.connect(lambda:caput("XF:03IDC-ES{PDU:1}Cmd:Outlet8-Sel", 0))
        self.pb_light_OFF.clicked.connect(lambda:caput("XF:03IDC-ES{PDU:1}Cmd:Outlet8-Sel", 1))

        #move_diff
        self.pb_read_dexela_ROI1.clicked.connect(lambda:self.read_dexela_ROI1())
        self.pb_reset_dexela_ROI1.clicked.connect(lambda:self.reset_dexela_ROI1())
        self.pb_pos_to_angle.clicked.connect(lambda:self.calc_and_fill_pos_2angle())
        self.pb_move_diff.clicked.connect(lambda:self.move_diff_stage())
        self.pb_copy_pos2angle.clicked.connect(lambda:self.copy_pos2angle_results())
        self.pb_move_diff_z.clicked.connect(lambda:self.move_diff_z())

    @show_error_message_box
    @with_motion_feedback(title="Merlin Stage Move", success_msg="Merlin Motion completed.")
    def merlinIN(self):
        self._open_cam_page('http://10.66.17.43')
        choice = QMessageBox.question(self, 'Detector Motion Warning',
                                      "Make sure this motion is safe. \n Move?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            RE(go_det('merlin'))
        else:
            pass

    @show_error_message_box
    @with_motion_feedback(title="Merlin Stage Move", success_msg="Merlin Motion completed.")
    def merlinOUT(self):
        self._open_cam_page('http://10.66.17.43')
        QtTest.QTest.qWait(2000)
        choice = QMessageBox.question(self, 'Detector Motion Warning',
                                      "Make sure this motion is safe. \n Move?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            RE(go_det("out"))
        else:
            pass

    @show_error_message_box
    @with_motion_feedback(title="Eiger Stage Move", success_msg="Eiger Motion completed.")
    def eigerIN(self):
        self._open_cam_page('http://10.66.17.43')
        QtTest.QTest.qWait(2000)
        choice = QMessageBox.question(self, 'Detector Motion Warning',
                                      "Make sure this motion is safe. \n Move?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            RE(go_det("eiger_pos2"))
            #QMessageBox.information(self, "info","Eiger motion completed")
        else:
            pass

    @show_error_message_box
    @with_motion_feedback(title="Dexela Stage Move", success_msg="Dexela  Motion completed.")
    def dexela_motion(self, move_to = 0):

        self._open_cam_page('http://10.66.17.48')
        self._open_cam_page('http://10.66.17.43')
        QtTest.QTest.qWait(2000)

        choice = QMessageBox.question(self, 'Dexela Motion Warning',
                                f"Have you removed the plastic cover?", QMessageBox.Yes |
                                 QMessageBox.No, QMessageBox.No)
        if choice != QMessageBox.Yes:
            QMessageBox.information(self, "info","Please remove the plastic cover before moving Dexela. Aborting motion.")
            return

        choice2 = QMessageBox.question(self, 'Detector Motion Warning',
                                f"Dexela will move to position {move_to} mm. Continue?", QMessageBox.Yes |
                                QMessageBox.No, QMessageBox.No)


        if choice == QMessageBox.Yes and choice2 == QMessageBox.Yes:
            
            RE(move_dexela(0, move_to))

        else:
            pass


    @show_error_message_box
    @show_confirm_box
    @with_motion_feedback(title="XRF Det Stage Move", success_msg="XRF Detector motion completed.")
    def vortexIN(self):
        """Move XRF detector into beam position."""
        #motor = Motor("XF:03IDC-ES{Det:Vort-Ax:X}Mtr")
        target_pos = self.dsb_flur_in_pos.value()
        self.statusbar.showMessage("Moving XRF detector IN...")
        RE(move_xrf_det(target_pos))
        #motor.move(target_pos,wait=True)
        self.statusbar.showMessage("XRF detector IN position reached.")


    @show_error_message_box
    @with_motion_feedback(title="XRF Det Stage Move", success_msg="XRF Detector motion completed.")
    def vortexOUT(self):
        """Move XRF detector out of beam position."""
        #motor = Motor("XF:03IDC-ES{Det:Vort-Ax:X}Mtr")
        target_pos = -107.0
        RE(move_xrf_det(target_pos))
        self.statusbar.showMessage("Moving XRF detector OUT...")
        #motor.move(target_pos, wait=True)
        self.statusbar.showMessage("XRF detector OUT position reached.")

    @show_error_message_box
    @with_motion_feedback(title="CAM11 Stage Move", success_msg="CAM11  Motion completed.")
    def cam11IN(self):
        self._open_cam_page('http://10.66.17.43')
        QtTest.QTest.qWait(2000)
        choice = QMessageBox.question(self, 'Detector Motion Warning',
                                      "Make sure this motion is safe. \n Move?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            RE(go_det('cam11'))
            self.statusbar.showMessage('CAM11 is IN')
            QMessageBox.information(self, "info","CAM11 motion in progress")
        else:
            pass

    @show_error_message_box
    @with_motion_feedback(title="CAM06 Stage Move", success_msg="CAM06  Motion completed.")
    def cam6IN(self):
        caput("XF:03IDC-ES{CAM:06}cam1:Acquire",1)
        RE(cam6_in())
        QtTest.QTest.qWait(1000)
        self.statusbar.showMessage('CAM6 Moving!')

    @show_error_message_box
    @with_motion_feedback(title="CAM06 Stage Move", success_msg="CAM06  Motion completed.")
    def cam6OUT(self):
        caput("XF:03IDC-ES{CAM:06}cam1:Acquire",0)
        RE(cam6_out())
        self.statusbar.showMessage('CAM6 Moving!')

    @show_error_message_box
    @with_motion_feedback(title="CAM06 Stage Move", success_msg="CAM06  Motion completed.")
    def cam6LASER(self):
        caput("XF:03IDC-ES{CAM:06}cam1:Acquire",0)
        RE(cam6_to_laser())
        QtTest.QTest.qWait(1000)
        self.statusbar.showMessage('CAM6 Moving!')

    @show_error_message_box
    @with_motion_feedback(title="FS Stage Move", success_msg="FS Motion completed.")
    def FS_IN(self):
        #caput('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL', -57.)
        RE(fs_in())
        #caput("XF:03IDA-BI{FS:1-CAM:1}cam1:Acquire",1)
        #self.statusbar.showMessage('FS Motion Done!')

    @show_error_message_box
    @with_motion_feedback(title="FS Stage Move", success_msg="FS Motion completed.")
    def FS_OUT(self):
        #caput("XF:03IDA-BI{FS:1-CAM:1}cam1:Acquire",0)
        #caput('XF:03IDA-OP{FS:1-Ax:Y}Mtr.VAL', -20.)
        RE(fs_out())
        #self.statusbar.showMessage('FS Motion Done!')


    #move diff
    @show_error_message_box
    def read_dexela_ROI1(self):
        self.sp_dexela_xpixel.setValue(int(caget("XF:03IDC-ES{Dexela:1}ROI1:MinX")+caget("XF:03IDC-ES{Dexela:1}ROI1:SizeX")))
        self.sp_dexela_ypixel.setValue(int(1536-caget("XF:03IDC-ES{Dexela:1}ROI1:MinY")))
        self.calc_and_fill_pos_2angle()

    @show_error_message_box
    def reset_dexela_ROI1(self):
        caput("XF:03IDC-ES{Dexela:1}ROI1:MinX",0)
        caput("XF:03IDC-ES{Dexela:1}ROI1:SizeX",1944//2)
        caput("XF:03IDC-ES{Dexela:1}ROI1:MinY",1536//2)
        caput("XF:03IDC-ES{Dexela:1}ROI1:SizeY",1536//2)

    @show_error_message_box
    def calc_and_fill_pos_2angle(self):

        delta, gamma, two_theta = pos2angle(self.sp_dexela_xpixel.value(),self.sp_dexela_ypixel.value())

        self.sp_diff_det_calc_x.setValue(delta)
        self.sp_diff_det_calc_y.setValue(gamma)
        self.sp_diff_det_calc_2theta.setValue(two_theta)
    
    @show_error_message_box
    def copy_pos2angle_results(self):

        cb = QApplication.clipboard()
        cb.clear()
        if self.cb_mll_theta_for_diff.isChecked():
            sample_theta = dsth.position
        else:
            sample_theta = zpsth.position
        gamma = self.sp_diff_det_calc_x.value()
        delta= self.sp_diff_det_calc_y.value()
        two_theta = self.sp_diff_det_calc_2theta.value()
        dexela_xy = f'{self.sp_dexela_xpixel.value()},{self.sp_dexela_ypixel.value()}'
        results_string = f'{gamma = }, {delta = }, {two_theta = }'
        cb.setText(f'{sample_theta = }: {dexela_xy = } : {results_string}')


    @show_error_message_box
    @with_motion_feedback(title="Diff Stage Move", success_msg="Diff Motion completed.")
    def move_diff_stage(self):

        delta = self.sp_diff_det_calc_x.value()
        gamma = self.sp_diff_det_calc_y.value()
        dist = self.sp_diff_det_r.value()

        choice = QMessageBox.question(self, "detector stage motion",
                                      f"You're moving diff stage to {delta, gamma, dist}. \n Proceed?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            self._open_cam_page('http://10.66.17.43')
            QtTest.QTest.qWait(5000)
            RE(mov_diff(delta, gamma, dist))

        else:
            pass
    
    @show_error_message_box
    @with_motion_feedback(title="Diff Z Stage Move", success_msg="Diff Motion Z completed.")
    def move_diff_z(self):
        dist = self.dsb_move_diff_z_rel_value.value()

        self._open_cam_page('http://10.66.17.43')
        QtTest.QTest.qWait(4000)

        choice = QMessageBox.question(self, "diff z stage motion",
                                f"You're moving diff_z stage by {dist}. \n Proceed?",
                                QMessageBox.Yes |
                                QMessageBox.No, QMessageBox.No)
        
        if choice == QMessageBox.Yes:
            RE(bps.movr(diff.z, dist))
        else:
            pass


    @show_error_message_box
    def set_attenuator(self, button, bank_name, thickness, insert):
        """Insert or remove one attenuator filter; on failure the button goes back to its old state.

        Args:
            button: the toggle QPushButton that was clicked
            bank_name: name of the HxnFilterBank in the bsui session ("al_filter" or "si_filter")
            thickness: filter thickness in um
            insert: True to insert, False to remove
        """
        # Plain put, no RE: the filters can be changed during a scan.
        try:
            bank = globals().get(bank_name)
            if bank is None:
                raise NameError(f"{bank_name} is not defined in this session")
            if insert:
                bank.insert(thickness)
            else:
                bank.remove(thickness)
        except Exception as exc:
            with QtCore.QSignalBlocker(button):
                button.setChecked(not insert)
            print(f"[FILTER] {bank_name} {thickness} um: {'insert' if insert else 'remove'} failed: {exc}")
            return
        self.update_attenuation()  # estimate now; the readback below corrects it if the filter did not move
        # Show where the filter actually ended up once it has had time to move.
        QTimer.singleShot(ATTENUATOR_READBACK_MS, self.refresh_attenuators)

    def _send_attenuator_commands(self, commands):
        """Send insert/remove commands ATTENUATOR_STEP_MS apart on Qt timers (GUI stays responsive),
        then update the buttons from the Status PVs.

        Args:
            commands: list of (bank_name, thickness_um, insert) tuples
        """
        def send(bank_name, thickness, insert):
            try:
                bank = globals().get(bank_name)
                if bank is None:
                    raise NameError(f"{bank_name} is not defined in this session")
                bank.insert(thickness) if insert else bank.remove(thickness)
            except Exception as exc:
                print(f"[FILTER] {bank_name} {thickness} um: {'insert' if insert else 'remove'} failed: {exc}")

        for i, (bank_name, thickness, insert) in enumerate(commands):
            QTimer.singleShot(i * ATTENUATOR_STEP_MS, lambda b=bank_name, t=thickness, ins=insert: send(b, t, ins))
        QTimer.singleShot(len(commands) * ATTENUATOR_STEP_MS + ATTENUATOR_READBACK_MS, self.refresh_attenuators)

    def set_attenuator_bank(self, bank_name, insert):
        """Insert or remove every filter in one bank, then update the buttons from the Status PVs.

        Args:
            bank_name: name of the HxnFilterBank in the bsui session ("al_filter" or "si_filter")
            insert: True to insert all filters, False to remove all
        """
        bank = globals().get(bank_name)
        if bank is None:
            print(f"[FILTER] {bank_name} is not defined in this session")
            return
        self._send_attenuator_commands([(bank_name, t, insert) for t in bank.thicknesses])

    def _checked_attenuators(self):
        """Filters shown as inserted on the buttons: dict bank name -> list of thicknesses (um)."""
        inserted = {bank: [] for bank in attenuator_calc.FILTER_BANKS}
        for name, (bank, thickness) in ATTENUATOR_BUTTONS.items():
            if getattr(self, name).isChecked():
                inserted[bank].append(thickness)
        return inserted

    def update_attenuation(self):
        """Show the transmission of the inserted filters at the energy in db_atten_energy, and redraw the plots."""
        energy_ev = self.db_atten_energy.value() * 1000
        inserted = self._checked_attenuators()
        trans = attenuator_calc.stack_transmission(inserted, energy_ev)
        self.lbl_atten_transmission.setText(
            f"Transmission: {trans:.3g} ({attenuator_calc.describe(inserted)})")
        self.atten_plot.update_plot(inserted, energy_ev, self._atten_suggestion)

    def _atten_energy_changed(self):
        # A suggestion is only valid at the energy it was made for.
        self._atten_suggestion = None
        self.pb_atten_apply.setEnabled(False)
        self.lbl_atten_suggestion.setText("")
        self.update_attenuation()

    def suggest_attenuators(self):
        """Find the filter combination closest to the target transmission (closest in log scale)."""
        energy_ev = self.db_atten_energy.value() * 1000
        try:
            target = float(self.le_atten_target.text())
            options = attenuator_calc.suggest_filters(target, energy_ev, n_best=3)
        except ValueError as exc:
            self.lbl_atten_suggestion.setText(f"Enter a target between 0 and 1, e.g. 0.01 or 1e-3. ({exc})")
            self._atten_suggestion = None
            self.pb_atten_apply.setEnabled(False)
            return
        (best, trans), others = options[0], options[1:]
        self._atten_suggestion = best
        self.pb_atten_apply.setEnabled(True)
        lines = [f"Best: {attenuator_calc.describe(best)} → T = {trans:.2g}"]
        lines += [f"or: {attenuator_calc.describe(c)} → T = {t:.2g}" for c, t in others]
        self.lbl_atten_suggestion.setText("\n".join(lines))
        self.update_attenuation()  # adds the suggestion to the plot (dashed)
        print(f"[ATTEN] target {target:g} at {energy_ev / 1000:.3f} keV -> {lines[0]}")

    def apply_attenuator_suggestion(self):
        """Insert/remove filters so the inserted set matches the suggestion (only changed slots get a command)."""
        if self._atten_suggestion is None:
            return
        current = self._checked_attenuators()
        commands = []
        for bank, info in attenuator_calc.FILTER_BANKS.items():
            for t in info["thicknesses_um"]:
                want, have = t in self._atten_suggestion[bank], t in current[bank]
                if want != have:
                    commands.append((bank, t, want))
        if not commands:
            print("[ATTEN] suggested filters are already in place")
            return
        # Inserts before removals: while filters change the beam is only ever more attenuated (safer for detectors).
        commands.sort(key=lambda c: not c[2])
        self._send_attenuator_commands(commands)

    def refresh_attenuators(self):
        """Set each attenuator button from its Status PV and show the inserted totals in the group title.

        A bank that cannot be read keeps its buttons as they are and shows '?' in the title.
        """
        totals = []
        for bank_name, label in (("al_filter", "Al"), ("si_filter", "Si")):
            try:
                bank = globals().get(bank_name)
                if bank is None:
                    raise NameError(f"{bank_name} is not defined in this session")
                inserted = bank.inserted()
            except Exception as exc:
                print(f"[FILTER] {bank_name}: cannot read status: {exc}")
                totals.append(f"{label} ?")
                continue
            for name, (b, thickness) in ATTENUATOR_BUTTONS.items():
                if b == bank_name:
                    button = getattr(self, name)
                    with QtCore.QSignalBlocker(button):
                        button.setChecked(thickness in inserted)
            totals.append(f"{label} {sum(inserted)} µm")
        self.gb_attenuators.setTitle(f"Attenuators ({', '.join(totals)})")
        self.update_attenuation()

    def eventFilter(self, obj, event):
        if obj is self.tab_det_filters and event.type() == QtCore.QEvent.Type.Show:
            mono_kev = self.lcd_monoE.value()
            if mono_kev > 0:  # follow the mono when the tab opens; the user can still type another energy
                self.db_atten_energy.setValue(mono_kev)
            self.refresh_attenuators()
        elif obj is self.tab_det_controls and event.type() == QtCore.QEvent.Type.Show:
            self.refresh_eiger_filters()
        elif obj is self.tab_det_anc350 and event.type() == QtCore.QEvent.Type.Show:
            self.anc350_panel.refresh()  # read when the tab opens (no polling)
        elif obj is self.energy and event.type() == QtCore.QEvent.Type.Show:
            if self.foil_wheel_widget.target is None:  # don't overwrite the 'moving' display
                self.foil_wheel_widget.refresh()
        return super().eventFilter(obj, event)

    def _show_eiger_filter(self, name, state, detail=""):
        """
        Colour one Eiger filter status label.

        Args:
            name: "a", "b" or "c"
            state: "in" (green), "out" (grey), "moving" (amber), "error" (red) or "unknown"
            detail: tooltip text
        """
        text, bg, fg = {"in": ("IN", "#2e7d32", "white"), "out": ("OUT", "#e0e0e0", "black"),
                        "moving": ("...", "#f9a825", "black"), "error": ("?", "#c62828", "white"),
                        "unknown": ("-", "#9e9e9e", "white")}[state]
        label = getattr(self, f"lbl_eiger_filter_{name}_status")
        label.setText(text)
        label.setStyleSheet(f"background-color: {bg}; color: {fg}; font-weight: bold; border-radius: 4px; padding: 2px;")
        label.setToolTip(f"<p>Eiger filter {name.upper()}: {detail or text}</p>")

    def refresh_eiger_filters(self):
        """Read the ioLogic readback (Sts) of each Eiger filter in the background and show IN / OUT
        (reading on the GUI thread froze the tab while the PVs connected)."""
        dev = globals().get("eiger_filters")
        names = [f for f in EIGER_FILTERS if f not in self._eiger_filter_target]  # skip ones being confirmed
        if dev is None:
            for f in names:
                self._show_eiger_filter(f, "unknown", "eiger_filters is not defined in this session")
            return
        if self._eiger_reading or not names:
            return
        self._eiger_reading = True
        for f in names:
            self._show_eiger_filter(f, "moving", "reading the status...")

        def read():
            states = {}
            for f in names:
                try:
                    states[f] = getattr(dev, f).get_state()
                except Exception as exc:
                    states[f] = exc
            self._eiger_relay.done.emit(states)
        threading.Thread(target=read, name="eiger_filter_status", daemon=True).start()

    def _show_eiger_filter_states(self, states):
        self._eiger_reading = False
        for f, state in states.items():
            if f in self._eiger_filter_target:
                continue  # a command started meanwhile; its own readback wins
            if isinstance(state, Exception):
                self._show_eiger_filter(f, "error", f"cannot read: {state}")
            else:
                self._show_eiger_filter(f, "in" if state == 1 else "out", f"readback {state} (1 = in, 0 = out)")

    def set_eiger_filter(self, name, value):
        """
        Insert (1) or remove (0) one Eiger filter: write Cmd, then poll Sts until it matches (or time out).

        Args:
            name: "a", "b" or "c"
            value: 1 to insert, 0 to remove
        """
        word = "insert" if value else "remove"
        dev = globals().get("eiger_filters")
        if dev is None:
            self._show_eiger_filter(name, "unknown", "eiger_filters is not defined in this session")
            self.statusbar.showMessage("Eiger filters: eiger_filters is not defined in this session")
            return
        channel = getattr(dev, name)
        try:
            channel.cmd.put(int(value))  # plain put, no RE: filters can be changed during a scan
        except Exception as exc:
            self._show_eiger_filter(name, "error", f"{word} failed: {exc}")
            self.statusbar.showMessage(f"Eiger filter {name.upper()}: {word} failed: {exc}")
            return
        self._eiger_filter_target[name] = (value, time.monotonic())
        self._show_eiger_filter(name, "moving", f"{word} sent, waiting for the readback")
        QTimer.singleShot(EIGER_FILTER_POLL_MS, lambda: self._poll_eiger_filter(name, value))

    def _poll_eiger_filter(self, name, value):
        target = self._eiger_filter_target.get(name)
        if target is None or target[0] != value:
            return  # a newer command for this filter took over
        word = "IN" if value else "OUT"
        try:
            state = getattr(globals()["eiger_filters"], name).get_state()
        except Exception as exc:
            del self._eiger_filter_target[name]
            self._show_eiger_filter(name, "error", f"cannot read: {exc}")
            self.statusbar.showMessage(f"Eiger filter {name.upper()}: cannot read the status: {exc}")
            return
        if state == value:
            del self._eiger_filter_target[name]
            self._show_eiger_filter(name, "in" if value else "out", f"readback {state} (1 = in, 0 = out)")
            self.statusbar.showMessage(f"Eiger filter {name.upper()} {word} (confirmed by readback)")
        elif time.monotonic() - target[1] > EIGER_FILTER_TIMEOUT_S:
            del self._eiger_filter_target[name]
            self._show_eiger_filter(name, "error", f"readback still {state} after {EIGER_FILTER_TIMEOUT_S:.0f} s")
            self.statusbar.showMessage(f"Eiger filter {name.upper()}: did not go {word} "
                                       f"(readback still {state} after {EIGER_FILTER_TIMEOUT_S:.0f} s)")
        else:
            QTimer.singleShot(EIGER_FILTER_POLL_MS, lambda: self._poll_eiger_filter(name, value))

    def SSA2_Pos(self, x, y):
        ssa2.hgap.user_setpoint.put(x)
        ssa2.vgap.user_setpoint.put(y)
        QtTest.QTest.qWait(1500)

    @show_error_message_box
    def S5_Pos(self, x, y):
        s5.vgap.user_setpoint.put(x) # H/V flipped at EPICS level
        s5.hgap.user_setpoint.put(y)
        QtTest.QTest.qWait(1500)

    @show_error_message_box
    def move_slit_center(self, val_box, slit_axis, neg=False):
        move_by = -val_box.value() if neg else val_box.value()
        target = slit_axis.user_readback.value + move_by
        slit_axis.user_setpoint.put(target)
        self.statusbar.showMessage(f'{slit_axis.name} moved by {move_by} mm to {target:.4f}')


    # plotting controls
    def connect_plotting_controls(self):
        self.cb_plot_elem.addItems(self.roi_elements)
        self.cb_mll_rot_elem.addItems(self.roi_elements)
        self.cb_zp_rot_elem.addItems(self.roi_elements)
        self.cb_mll_focus_elem.addItems(self.roi_elements)
        self.cb_zp_focus_elem.addItems(self.roi_elements)
        self.pb_close_all_plot.clicked.connect(lambda:self.close_all_plots())
        # Screenshots of the displays (numbered left to right); buttons for missing displays are disabled
        self.pb_screenshot_all.clicked.connect(lambda: self.take_display_screenshot(None))
        n_displays = len(screenshots.list_displays())
        for n in (1, 2, 3):
            button = getattr(self, f"pb_screenshot_{n}")
            button.clicked.connect(lambda _, n=n: self.take_display_screenshot(n))
            button.setEnabled(n <= n_displays)
        self.pb_plot.clicked.connect(lambda:self.plot_me())
        self.pb_erf_fit.clicked.connect(lambda:self.plot_erf_fit())
        self.pb_plot_line_center.clicked.connect(lambda:self.plot_line_center())
        self.pb_plot_last.clicked.connect(lambda:self.load_last_scan_to_plot())


    def _log_xrf_plot(self, kind, scan_ids, elem, result=None, figures_before=None):
        """Activity-log entry for an XRF plot (scan, element, monitor, result, saved figures); never raises."""
        try:
            notes_details.log_xrf_plot(self.activity_log, kind, scan_ids, elem, "sclr1_ch4", result,
                                       figures_before, widget_location(self.pb_plot))
        except Exception as exc:
            print(f"[PLOT LOG] not logged: {exc}")

    @show_error_message_box
    def plot_me(self):
        sd = self.le_plot_sd.text()
        elem = self.cb_plot_elem.currentText().split(':')[0]
        before = notes_details.open_figures()

        if ',' in sd:
            slist_s, slist_e = sd.split(",")

            f_sd = int(slist_s.strip())
            l_sd = int(slist_e.strip())
            space = abs(int(slist_e.strip())-int(slist_s.strip()))+1

            s_list = np.linspace(f_sd, l_sd, space)
            for sd_ in s_list:
                plot_data(int(sd_), elem, 'sclr1_ch4')
            self._log_xrf_plot("map", [int(s) for s in s_list], elem, figures_before=before)

        else:
            plot_data(int(sd), elem, 'sclr1_ch4')
            self._log_xrf_plot("map", [int(sd)], elem, figures_before=before)

    @show_error_message_box
    def load_last_scan_to_plot(self):
        sd = str(db[-1].start['scan_id'])
        self.le_plot_sd.setText(sd)

    @show_error_message_box
    def plot_erf_fit(self):
        sd = self.le_plot_sd.text()
        elem = self.cb_plot_elem.currentText().split(':')[0]
        before = notes_details.open_figures()
        edge, fwhm = erf_fit(int(sd), elem, linear_flag=self.cb_erf_linear_flag.isChecked()) or (None, None)
        result = {"edge": edge, "fwhm_nm": fwhm} if edge is not None else {"fit": "failed"}
        self._log_xrf_plot("erf_fit", [int(sd)], elem, result, before)

    @show_error_message_box
    def plot_line_center(self):
        sd = self.le_plot_sd.text()
        elem = self.cb_plot_elem.currentText().split(':')[0]
        line_center = return_line_center(int(sd), elem, threshold=self.dsb_line_center_thre.value())
        self._log_xrf_plot("line_center", [int(sd)], elem,
                           {"center": float(line_center), "threshold": self.dsb_line_center_thre.value()})


    def close_all_plots(self):
        plt.close('all')

    def copy_gui_screenshot(self):
        """Copy an image of the whole GUI window (as currently shown) to the clipboard, ready to paste."""
        QApplication.clipboard().setPixmap(self.grab())
        self.statusbar.showMessage("GUI screenshot copied to the clipboard", 4000)

    @show_error_message_box
    def take_display_screenshot(self, display):
        """Save a screenshot of one display (1-3, left to right) or all (None), and copy it to the clipboard."""
        QApplication.processEvents()  # let the clicked button redraw before the grab
        path = screenshots.take_screenshot(display, prefix=self.le_screenshot_name.text())
        which = "all displays" if display is None else f"display {display}"
        message = f"Screenshot of {which} saved (and copied to clipboard): {path}"
        # status_text stops the status-bar watcher logging the same message again
        log_event(self.activity_log, "screenshot", message, display=display, path=path, status_text=message)
        self.statusbar.showMessage(message)

    def connect_alignment_tools(self):
                #alignment
        #SSA2 motion
        self.pb_SSA2_Open.clicked.connect(lambda:self.SSA2_Pos(2.1, 2.1))
        self.pb_SSA2_Close.clicked.connect(lambda:self.SSA2_Pos(0.05, 0.03))
        self.pb_SSA2_Close.clicked.connect(lambda:self.SSA2_Pos(0.05, 0.03))
        self.pb_SSA2_HClose.clicked.connect(lambda:self.SSA2_Pos(0.1, 2.1))
        self.pb_SSA2_VClose.clicked.connect(lambda:self.SSA2_Pos(2.1, 0.1))
        self.pb_move_ssa2.clicked.connect(lambda:self.SSA2_Pos(self.db_ssa2_x_set.value()
                                                              ,self.db_ssa2_y_set.value()))

        self.pb_center_ssa2_auto.clicked.connect(lambda:(RE(center_ssa2())))
        self.pb_ssa2_hcen_move_neg.clicked.connect(lambda:self.move_slit_center(self.db_ssa2_hcen_move, ssa2.hcen, neg=True))
        self.pb_ssa2_hcen_move_positive.clicked.connect(lambda:self.move_slit_center(self.db_ssa2_hcen_move, ssa2.hcen))
        self.pb_ssa2_vcen_move_neg.clicked.connect(lambda:self.move_slit_center(self.db_ssa2_vcen_move, ssa2.vcen, neg=True))
        self.pb_ssa2_vcen_move_positive.clicked.connect(lambda:self.move_slit_center(self.db_ssa2_vcen_move, ssa2.vcen))

        #s5 slits
        self.pb_S5_Open.clicked.connect(lambda:self.S5_Pos(4,4))
        self.pb_S5_Close.clicked.connect(lambda:self.S5_Pos(0.3,0.3))
        self.pb_S5_HClose.clicked.connect(lambda:self.S5_Pos(0.1,0.3))
        self.pb_S5_VClose.clicked.connect(lambda:self.S5_Pos(0.3,0.1))
        self.pb_move_s5.clicked.connect(lambda:self.S5_Pos(self.db_s5_x_set.value()
                                                              ,self.db_s5_y_set.value()))
        # S5 H/V flipped at EPICS level
        self.pb_s5_hcen_move_neg.clicked.connect(lambda:self.move_slit_center(self.db_s5_hcen_move, s5.vcen, neg=True))
        self.pb_s5_hcen_move_positive.clicked.connect(lambda:self.move_slit_center(self.db_s5_hcen_move, s5.vcen))
        self.pb_s5_vcen_move_neg.clicked.connect(lambda:self.move_slit_center(self.db_s5_vcen_move, s5.hcen, neg=True))
        self.pb_s5_vcen_move_positive.clicked.connect(lambda:self.move_slit_center(self.db_s5_vcen_move, s5.hcen))

        #front end
        self.pb_FS_IN.clicked.connect(lambda:self.FS_IN())
        self.pb_FS_OUT.clicked.connect(lambda:self.FS_OUT())

        #OSA Y Pos
        self.pb_osa_out.clicked.connect(lambda:self.ZP_OSA_OUT())
        self.pb_osa_in.clicked.connect(lambda:self.ZP_OSA_IN())
        self.pb_zpbsy_in.clicked.connect(lambda:self.ZP_BS_IN())
        self.pb_zpbsy_out.clicked.connect(lambda:self.ZP_BS_OUT())

        self.pb_zp_cam11_view.clicked.connect(lambda:self.zp_to_cam11_view_())
        self.pb_zp_nanobeam.clicked.connect(lambda:self.zp_to_nanobeam_())
        self.pb_mll_cam11_view.clicked.connect(lambda:self._confirm_and_run("Move the MLL microscope to the CAM11 view.", self.mll_to_cam11_view_))
        self.pb_mll_nanobeam.clicked.connect(lambda:self._confirm_and_run("Move the MLL microscope to nanobeam.", self.mll_to_nanobeam_))



        # self.pb_zp_cam11_view.clicked.connect(lambda: self.runTask(lambda:self.zp_to_cam11_view_()))
        # self.pb_zp_nanobeam.clicked.connect(lambda: self.runTask(lambda:self.zp_to_nanobeam_()))


        #alignment
        self.pb_ZPZFocusScanStart.clicked.connect(lambda:self.zpFocusScan())
        self.pb_MoveZPZ1AbsPos.clicked.connect(lambda:self.zpMoveAbs(self.dsb_ZPZ1TargetPos.value()))
        self.pb_movezpz1_energy.clicked.connect(lambda:self.zpMoveAbs(self.dsb_ZPZ1TargetPos_energy.value()))


        self.pb_mll_z_focus_start.clicked.connect(lambda:self.mll_focus_scan())
        self.pb_mll_z_focus_move.clicked.connect(lambda:RE(bps.mov(sbz, self.dsb_mll_z_target_pos.value())))
        
        self.pb_mll_rot_align_start.clicked.connect(lambda:self.mll_rot_alignment_())
        self.pb_zp_rot_align_start.clicked.connect(lambda:self.zp_rot_alignment_())
        self.pb_apply_zp_rot_align_corr.clicked.connect(lambda:self.apply_zp_rot_algn_corr_())
        #self.pb_mll_z_focus_move.clicked.connect(lambda:RE(self.move_with_confirmation(sbz, self.dsb_mll_z_target_pos.value()))) #not tested

        #recover from beamdump
        #self.pb_recover_from_beamdump.clicked.connect(lambda:RE(recover_from_beamdump()))

        #peak flux
        #self.pb_peakBeamXY.clicked.connect(lambda:RE(peak_the_flux()))


    @show_error_message_box
    def zpFocusScan(self):
        zpStart = self.sb_ZPZ1RelativeStart.value()*0.001
        zpEnd = self.sb_ZPZ1RelativeEnd.value()*0.001
        zpSteps = self.sb_ZPZ1Steps.value()

        scanMotor = self.fly_motor_dict[self.cb_foucsScanMotor.currentText()]
        scanStart = self.sb_FocusScanMtrStart.value()
        scanEnd = self.sb_FocusScanMtrEnd.value()
        scanSteps = self.sb_FocusScanMtrStep.value()
        scanDwell = self.dsb_FocusScanDwell.value()

        fitElem = self.cb_zp_focus_elem.currentText().split(':')[0]
        linFlag = self.cb_linearFlag_zpFocus.isChecked()

        RE(zp_z_alignment(zpStart,zpEnd,zpSteps,scanMotor,scanStart,scanEnd,scanSteps,scanDwell,
                          elem= fitElem, linFlag = linFlag))

        # Find the focus (lowest fitted FWHM) across the zpSteps+1 line-scans.
        best_z, best_fwhm = self._best_zp_focus_position(zpSteps + 1, fitElem, linFlag)
        if best_z is None:
            self.statusbar.showMessage("Could not determine best ZPZ1 focus from the fits")
            return

        choice = QMessageBox.question(self, "ZP Focus",
                                      f"Lowest FWHM = {best_fwhm:.3f} at zpz1 = {best_z:.3f}."
                                      "\n Move ZPZ1 to this focus position?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            RE(mov_zpz1(best_z))
        else:
            pass

    def _best_zp_focus_position(self, n_scans, elem, lin_flag, z_mtr='zpz1', mon='sclr1_ch4'):
        # Pull the fitted FWHM and z position for each of the last n_scans focus
        # line-scans and return the (z, fwhm) with the smallest FWHM; None if no
        # usable fit was found.
        last_sid = int(db[-1].start['scan_id'])
        best_z = None
        best_fwhm = None
        for sid in range(last_sid - n_scans + 1, last_sid + 1):
            _, fwhm, _, _, _, z_pos = get_knife_edge_data(int(sid), elem, z_mtr,
                                                          mon=mon, linear_flag=lin_flag)
            if not np.isfinite(fwhm):
                continue
            if best_fwhm is None or fwhm < best_fwhm:
                best_fwhm = fwhm
                best_z = z_pos
        return best_z, best_fwhm


    @show_error_message_box
    def mll_focus_scan(self):
        z_motor = eval(self.cb_mll_z_motor.currentText())
        z_start = self.sb_mll_z_start.value()
        z_end = self.sb_mll_z_end.value()
        z_steps = self.sb_mll_z_steps.value()

        scanMotor = eval(self.cb_mll_foucs_mtr.currentText())
        scanStart = self.dsb_mll_foucs_mtr_start.value()
        scanEnd = self.dsb_mll_foucs_mtr_end.value()
        scanSteps = self.dsb_mll_foucs_mtr_steps.value()
        scanDwell = self.dsb_mll_foucs_mtr_exp_time.value()

        fitElem = self.cb_mll_focus_elem.currentText().split(':')[0]
        linFlag = self.cb_linearflag_mll_focus.isChecked()

        # RE() returns run uids, not the plan's return value, so capture it here.
        result = {}
        def _capture():
            result["best_z"] = yield from mll_z_alignment(z_motor,
                           z_start,
                           z_end,
                           z_steps,
                           scanMotor,
                           scanStart,
                           scanEnd,
                           scanSteps,
                           scanDwell,
                           elem= fitElem, 
                           lin_flag = linFlag)
        RE(_capture())
        best_z = result["best_z"]

        choice = QMessageBox.question(self, "MLL Focus",
                                      f"Best focus at {z_motor.name} = {best_z:.3f}."
                                      f"\nMove {z_motor.name} to this position?",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if choice == QMessageBox.Yes:
            RE(bps.mov(z_motor, best_z))
    
    @show_error_message_box
    def mll_rot_alignment_(self):
        print("mll rot_alignment started")
        a_start = self.sb_mll_rot_angle_start.value()
        a_end = self.sb_mll_rot_angle_end.value()
        a_num = self.sb_mll_rot_angle_num.value()
        start = self.sb_mll_rot_scan_start_2.value()
        end = self.sb_mll_rot_scan_end_2.value()
        num = self.sb_mll_rot_scan_num.value()
        acq_time = self.sb_mll_rot_scan_exp_time.value()
        elem = self.cb_mll_rot_elem.currentText().split(':')[0]
        # sb_mll_rot_scan_exp_time_2 is the "Threshold:" field in the .ui
        threshold = self.sb_mll_rot_scan_exp_time_2.value()

        # RE() returns run uids, not the plan's return value, so capture it here.
        result = {}
        def _capture():
            result["dx_dz"] = yield from mll_rot_alignment(a_start,
                             a_end,
                             a_num,
                             start,
                             end,
                             num,
                             acq_time,
                             elem=elem,
                             move_flag=0,
                             threshold=threshold)
        RE(_capture())
        dx, dz = result["dx_dz"]

        # dx, dz = get_mll_rot_alignment_result(int(-1*a_num), elem=elem,
        #                      threshold=threshold, plot_flag=False)

        self.dsb_rot_align_dsx.setValue(float(dx))
        self.dsb_rot_align_dsz.setValue(float(dz))
        self.dsb_rot_align_sbx.setValue(float(-1*dx))

        choice = QMessageBox.question(self, "MLL Rot Align",
                                      f"The recommended correction is {dx = :.2f}, {dz = :.2f} and sbx = {-1*dx :.2f}"
                                      "\n Proceed?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            self.apply_mll_rot_algn_corr()

        else:
            pass


    @show_error_message_box
    def zp_rot_alignment_(self):
        print("zp rot_alignment started")
        a_start = self.sb_zp_rot_angle_start.value()
        a_end = self.sb_zp_rot_angle_end.value()
        a_num = self.sb_zp_rot_angle_num.value()
        start = self.sb_zp_rot_scan_start.value()
        end = self.sb_zp_rot_scan_end.value()
        num = self.sb_zp_rot_scan_num.value()
        acq_time = self.sb_zp_rot_scan_exp_time.value()
        elem = self.cb_zp_rot_elem.currentText().split(':')[0]
        move_flag=0, 
        threshold = self.dsb_zp_rot_threshold.value()


        # RE() returns run uids, not the plan's return value, so capture it here.
        result = {}
        def _capture():
            result["dx_dz"] = yield from zp_rot_alignment(a_start, 
                                a_end, 
                                a_num, 
                                start, 
                                end, 
                                num, 
                                acq_time, 
                                elem=elem, 
                                move_flag=0, 
                                neg_flag=int(self.cb_zp_rot_neg_flag.isChecked()), 
                                threshold =threshold)
        RE(_capture())
        dx, dz = result["dx_dz"]
                            
        self.dsb_rot_align_smarx.setValue(float(dx))
        self.dsb_rot_align_smarz.setValue(float(dz))
        #self.dsb_rot_align_sbx.setValue(-1*dx)

        choice = QMessageBox.question(self, "zp Rot Align",
                                      f"The recommended correction is {dx = :.2f}, {dz = :.2f} and zpsx = {-1*dx :.2f}"
                                      "\n Proceed?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            self.apply_zp_rot_algn_corr_()

        else:
            pass

        

    def apply_mll_rot_algn_corr(self):

        dx = self.dsb_rot_align_dsx.value()
        dz = self.dsb_rot_align_dsz.value()

        RE(bps.movr(dsx, dx, dsz, dz, sbx, -1*dx))

    def apply_zp_rot_algn_corr_(self):

        dx = self.dsb_rot_align_smarx.value()
        dz = self.dsb_rot_align_smarz.value()

        RE(apply_zp_rot_algn_corr(dx, dz))

    @with_motion_feedback(title="ZPZ1 Stage Move", success_msg="ZPZ1 Motion completed.")
    def zpMoveAbs(self, zpTarget):
        choice = QMessageBox.question(self, "Zone Plate Z Motion",
                                      f"You're making an Absolute motion of ZP to {zpTarget}. \n Proceed?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            RE(mov_zpz1(zpTarget))

        else:
            pass

    
    def move_with_confirmation(self, mtr, value):
        
        choice = QMessageBox.question(self, f"{mtr.name} Motion",
                                      f"You're making an Absolute motion of {mtr.name} to {value}. \n Proceed?",
                                      QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            #RE(bps.mov(mtr, value))
            start = mtr.position
            mtr.move(value)
            message = f"{mtr.name} moved by {mtr.position - start:+.4g} to {mtr.position:.4f} (absolute move to {value})"
            self.statusbar.showMessage(message)
            QMessageBox.information(self, f"{mtr.name} Motion", message)

        else:
            pass

    def zpRotAlignment(self):
        pass

    def abort_scan(self):
        #signal.signal(signal.SIGINT, signal.SIG_DFL)
        RE.abort()

    #Sample Chamber
    def qMessageExcecute(self,funct):
        QtTest.QTest.qWait(500)
        choice = QMessageBox.question(self, 'Sample Chamber Operation Warning',
                                      "Make sure this action is safe. \n Proceed?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        QtTest.QTest.qWait(500)
        if choice == QMessageBox.Yes:
            RE(funct)

        else:
            pass

    # PDF Log

    def select_pdf_wd(self):
        folder_path = QFileDialog().getExistingDirectory(self, "Select Folder")
        self.le_folder_log.setText(str(folder_path))

    def select_pdf_image(self):
        file_name = QFileDialog().getOpenFileName(self, "Select an Image")
        self.le_elog_image.setText(str(file_name[0]))

    def generate_pdf(self):
        dt = self.dateEdit_elog.date()
        tmp_date = dt.toString(self.dateEdit_elog.displayFormat())
        tmp_file = os.path.join(self.le_folder_log.text(), self.le_elog_name.text())
        tmp_sample = self.le_elog_sample.text()
        tmp_experimenter = self.le_elog_experimenters.text()
        tmp_pic = self.le_elog_image.text()

        setup_pdf_for_gui(tmp_file, tmp_date, tmp_sample, tmp_experimenter, tmp_pic)
        insertTitle_for_gui()
        self.statusbar.showMessage(f'pdf generated as {tmp_file}')

    def force_save_pdf(self):
        save_page_for_gui()

    def InsertFigToPDF(self):
        insertFig_for_gui(note=self.le_pdf_fig_note.text(),
                          title=self.le_pdf_fig_title.text())
        self.statusbar.showMessage("Figure added to the pdf")

    def connect_sample_pos_widgets(self):

        # zp sample position
        self.pb_save_pos_zp.clicked.connect(lambda:self.record_sample_pos(self.zp_sample_roi_list_widget,zp_flag=True))
        self.pb_roiList_import_zp.clicked.connect(lambda:self.import_list_items_from_json(self.zp_sample_roi_list_widget))
        self.pb_roiList_export_zp.clicked.connect(lambda:self.export_listitems_to_json(self.zp_sample_roi_list_widget,auto = False))
        self.pb_roiList_clear_zp.clicked.connect(lambda:self.clear_list_widget_items(self.zp_sample_roi_list_widget))
        self.pb_move_pos_zp.clicked.connect(lambda:self.move_stage_to_roi(self.zp_sample_roi_list_widget))
        #scan id based
        self.pb_recover_scan_pos_zp.clicked.connect(lambda:self.recover_pos_from_sid_zp())
        self.pb_show_scan_pos_zp.clicked.connect(lambda:self.view_scan_id_pos(zp_flag=True))
        self.pb_print_scan_meta_zp.clicked.connect(lambda:self.viewScanMetaData(zp_flag=True))
        self.pb_copy_curr_pos_zp.clicked.connect(lambda:self.copy_current_pos(zp_flag=True))

        # mll sample position
        self.pb_save_pos_mll.clicked.connect(lambda:self.record_sample_pos(self.mll_sample_roi_list_widget, zp_flag=False))
        self.pb_roiList_import_mll.clicked.connect(lambda:self.import_list_items_from_json(self.mll_sample_roi_list_widget))
        self.pb_roiList_export_mll.clicked.connect(lambda:self.export_listitems_to_json(self.mll_sample_roi_list_widget,auto = False))
        self.pb_roiList_clear_mll.clicked.connect(lambda:self.clear_list_widget_items(self.mll_sample_roi_list_widget))
        self.pb_move_pos_mll.clicked.connect(lambda:self.move_stage_to_roi(self.mll_sample_roi_list_widget))
        #scan id based
        self.pb_recover_scan_pos_mll.clicked.connect(lambda:self.recover_pos_from_sid_mll())
        self.pb_show_scan_pos_mll.clicked.connect(lambda:self.view_scan_id_pos(zp_flag=False))
        self.pb_print_scan_meta_mll.clicked.connect(lambda:self.viewScanMetaData(zp_flag=False))
        self.pb_copy_curr_pos_mll.clicked.connect(lambda:self.copy_current_pos(zp_flag=False))


    # Sample Stage Navigation
    def get_current_position(self,zp_flag = True):
        self.roi = {}
        if zp_flag:

            fx, fy, fz = zpssx.position, zpssy.position, zpssz.position
            cx, cy, cz = smarx.position, smary.position, smarz.position
            zpz1_pos = zp.zpz1.position
            zp_sx, zp_sz = zps.zpsx.position, zps.zpsz.position
            th = zpsth.position

            self.roi = {
                "zpssx": fx, "zpssy": fy, "zpssz": fz,
                "smarx": cx, "smary": cy, "smarz": cz,
                "zp.zpz1": zpz1_pos, "zpsth": th,
                "zps.zpsx": zp_sx, "zps.zpsz": zp_sz
            }

        else:
            fx, fy, fz = dssx.position, dssy.position, dssz.position
            cx, cy, cz = dsx.position, dsy.position, dsz.position
            sbz_pos = sbz.position
            th = dsth.position
            self.roi = {
                "dssx": fx, "dssy": fy, "dssz": fz,
                "dsx": cx, "dsy": cy, "dsz": cz,
                "sbz": sbz_pos, "dsth": th,
            }

    def print_roi_position(self, list_widget):
        item_num = list_widget.currentRow()
        # Getting the data embedded in each item from the listWidget
        item_data = list_widget.item(item_num).data(QtCore.Qt.UserRole)
        print(item_data)


    def copy_current_pos(self,zp_flag = True):

        self.get_current_position(zp_flag=zp_flag)
        stringToCopy = ' '
        for item in self.roi.items():
            stringToCopy += (f'{eval(item[0]).name}:{item[1]:.4f} \n')
        cb = QApplication.clipboard()
        cb.clear(mode=cb.Clipboard)
        cb.setText(stringToCopy, mode=cb.Clipboard)


    def record_sample_pos(self, list_widget, zp_flag = True):

        self.get_current_position(zp_flag=zp_flag)
        roi_name = 'ROI' + str(list_widget.count())
        # Creates a QListWidgetItem
        item_to_add = QtWidgets.QListWidgetItem()
        item_to_add.setFlags(item_to_add.flags() | QtCore.Qt.ItemIsEditable)


        # Setting your QListWidgetItem Text
        item_to_add.setText(roi_name)

        # Setting your QListWidgetItem Data
        item_to_add.setData(QtCore.Qt.UserRole, self.roi)

        # Add the new rule to the QListWidget
        list_widget.addItem(item_to_add)
        self.export_listitems_to_json(list_widget)


    def export_listitems_to_json(self, list_widget,auto = True):

        self.sample_pos_roi_dict = {}

            # Looping through items
        for item_index in range(list_widget.count()):

            # Getting the data embedded in each item from the listWidget
            item_data = list_widget.item(item_index).data(QtCore.Qt.UserRole)

            # Getting the datatext of each item from the listWidget
            item_text = list_widget.item(item_index).text()

            self.sample_pos_roi_dict[item_text] = item_data

        if auto:
            # Timestamped filename so each auto save keeps a distinct state.
            save_dir = "/data/users/current_user/temp"
            os.makedirs(save_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            save_file_path = os.path.join(save_dir, f"gui_roi_positions_{stamp}.json")
            n = 1
            while os.path.exists(save_file_path):
                save_file_path = os.path.join(save_dir, f"gui_roi_positions_{stamp}_{n}.json")
                n += 1
            # write the data to the temp location as JSON

        else:
            file_path = QFileDialog().getSaveFileName(self,
                                                      "Save Positions",
                                                      os.path.join(self.active_folder, "sample_positions.json"),
                                                      "JSON Files (*.json)")
            save_file_path = file_path[0]
            self.active_folder = save_file_path

        if save_file_path:

            with open(save_file_path, 'w') as outfile:
                json.dump(self.sample_pos_roi_dict, outfile, indent=6)

        else:
            return


    def import_list_items_from_json(self,list_widget, auto=False):

        list_widget.clear()

        if auto:
            # Load the most recent timestamped save (fall back to legacy name).
            save_dir = "/data/users/current_user/temp"
            candidates = sorted(glob.glob(os.path.join(save_dir, "gui_roi_positions_*.json")))
            legacy = os.path.join(save_dir, "gui_roi_positions.json")
            if candidates:
                file_path = candidates[-1]
            elif os.path.isfile(legacy):
                file_path = legacy
            else:
                file_path = ""
        else:
            file_path = QFileDialog().getOpenFileName(self,"Open JSON file", self.active_folder, "JSON Files (*.json)")[0]
            self.active_folder = file_path

        if file_path:

            with open(file_path, 'r') as infile:
                roi_dict = json.load(infile)

            for key,value in roi_dict.items():
                # Creates a QListWidgetItem
                item_to_add = QtWidgets.QListWidgetItem()

                # Setting your QListWidgetItem Text
                item_to_add.setText(key)

                # Setting your QListWidgetItem Data
                item_to_add.setData(QtCore.Qt.UserRole, value)
                item_to_add.setFlags(item_to_add.flags() | QtCore.Qt.ItemIsEditable)

                # Add the new rule to the QListWidget
                list_widget.addItem(item_to_add)

        else:
            pass


    @with_motion_feedback(title="Sample Stage Move", success_msg="Sample moved to selected position.")
    def move_stage_to_roi(self,list_widget):
        roi_num = list_widget.currentRow()
        roi_positions = list_widget.item(roi_num).data(QtCore.Qt.UserRole)
        def position(key):
            try:
                return float(eval(key).position)
            except Exception:
                return None

        for key, value in roi_positions.items():
            start = position(key)
            if not key == "zp.zpz1":
                RE(bps.mov(eval(key), value))

            elif key == "zp.zpz1":
                RE(mov_zpz1(value))

            end = position(key)
            if start is not None and end is not None:
                message = f"{key} moved by {end - start:+.4g} to {end:.4f} (saved position {value:.4f})"
            else:
                message = f"{key} moved to saved position {value:.4f}"
            print(message)
            self.statusbar.showMessage(message)  # one message per axis, so each is logged


    def clear_list_widget_items(self,list_widget):
        list_widget.clear()
        self.export_listitems_to_json(list_widget)

    #@show_error_message_box
    @with_motion_feedback(title="Recover ZP Scan Position", success_msg="Moved to scan position.")
    def recover_pos_from_sid_zp(self):
        current_sid = self.lcd_scanNumber.value()
        zp_flag = self.cb_sid_moveZPZ.isChecked()
        sd = db[int(self.le_sid_position_zp.text())].start["scan_id"]
        RE(recover_zp_scan_pos(int(sd), zp_flag, 1))
        print("moved to new position")
        
        '''
        sd = db[int(self.le_sid_position_zp.text())].start["scan_id"]
        zp_flag = self.cb_sid_moveZPZ.isChecked()
        print(f"{sd = }")
        if abs(current_sid-int(sd))>100:
                choice = QMessageBox.question(self, 'Warning',
                "The requested scan id was done >100 scans ago."
                "Please confirm the request",
                QMessageBox.Yes |QMessageBox.No, QMessageBox.No)

                if choice == QMessageBox.Yes:

                    sdZPZ1 = (db[int(sd)].table("baseline")["zpz1"].values)[0]
                    currentZPZ1 = zp.zpz1.position
                    #current_energy = caget("XF:03ID{}Energy-I")
                    zDiff = abs(sdZPZ1-currentZPZ1)

                    if zDiff>1 and zp_flag:
                            choice = QMessageBox.question(self, 'Warning',
                            "You are recovering positions from a scan done at a different Focus."
                            "The ZPZ1 motion could cause collision. Are you sure??",
                            QMessageBox.Yes |QMessageBox.No, QMessageBox.No)

                            if choice == QMessageBox.Yes:
                                RE(recover_zp_scan_pos(int(sd), zp_flag, 1))
                                self.statusbar.showMessage(f'Positions recovered from {sd}')
                            else:
                                return
                    else:

                        RE(recover_zp_scan_pos(int(sd), zp_flag, 1))

                        self.statusbar.showMessage(f'Positions recovered from {sd}')

                else:
                    self.statusbar.showMessage(f'unable to recover positions from {sd}')
                    return

        '''

    @with_motion_feedback(title="Recover MLL Scan Position", success_msg="Moved to scan position.")
    def recover_pos_from_sid_mll(self):
        current_sid = self.lcd_scanNumber.value()
        sd = db[int(self.le_sid_position_mll.text())].start["scan_id"]
        base_flag = self.cb_sid_move_base_mll.isChecked()

        if abs(current_sid-sd)>100:
                choice = QMessageBox.question(self, 'Warning',
                "The requested scan id was done >100 scans ago."
                "Please confirm the request",
                QMessageBox.Yes |QMessageBox.No, QMessageBox.No)

                if choice == QMessageBox.Yes:
                    RE(recover_mll_scan_pos(int(sd),moveflag=True,base_moveflag=base_flag))

                else:
                    return

        else:
            RE(recover_mll_scan_pos(int(sd),moveflag=True,base_moveflag=base_flag))


    def view_scan_id_pos(self, zp_flag = True):


        if zp_flag:

            #scan_id = int(self.le_sid_position_zp.text())
            scan_id = db[int(self.le_sid_position_zp.text())].start["scan_id"]
            print(f"{scan_id = }")
            data = db.get_table(db[int(scan_id)],stream_name='baseline')

            zpz1_pos = data.zpz1[1]
            smarx_pos = data.smarx[1]
            smary_pos = data.smary[1]
            smarz_pos = data.smarz[1]
            zpsz_pos = data.zpsz[1]
            zpssx_pos = data.zpssx[1]
            zpssy_pos = data.zpssy[1]
            zpssz_pos = data.zpssz[1]


            info1 = f"{scan_id =},{zpz1_pos= :.3f},{zpsz_pos= :.3f} \n"
            info2 = f"{smarx_pos = :.3f}, {smary_pos = :.3f}, {smarz_pos = :.3f} \n"
            info3 = f"{zpssx_pos = :.3f}, {zpssy_pos = :.3f}, {zpssz_pos= :.3f} "
            #self.statusbar.showMessage(str(info1+info2+info3))
            QMessageBox.information(self, "Info", str(info1+info2+info3))

        else:
            scan_id = db[int(self.le_sid_position_mll.text())].start["scan_id"]
            print(f"{scan_id = }")
            data = db.get_table(db[int(scan_id)],stream_name='baseline')
            dsx_pos = data.dsx[1]
            dsy_pos = data.dsy[1]
            dsz_pos = data.dsz[1]
            dsth_pos = data.dsth[1]
            sbx_pos = data.sbx[1]
            sbz_pos = data.sbz[1]
            dssx_pos = data.dssx[1]
            dssy_pos = data.dssy[1]
            dssz_pos = data.dssz[1]

            info1 = f"{scan_id =},{dsx_pos = :.1f},{dsy_pos = :.1f},{dsz_pos = :.1f}, {dsth_pos = :.1f} \n"
            info2 =  f"{sbx_pos = :.1f}, {sbz_pos = :.1f}, {dssx_pos= :.1f}, {dssy_pos= :.1f}, {dssz_pos = :.1f}"

            #self.statusbar.showMessage(str(info1+info2))
            QMessageBox.information(self, "Info", str(info1+info2))


    def viewScanMetaData(self,zp_flag = True):

        if zp_flag:
            sd = self.le_sid_position_zp.text()
        else:
            sd = self.le_sid_position_mll.text()

        h = db[int(sd)]
        QMessageBox.information(self, "Info", str(h.start))
        #self.statusbar.showMessage(str(h.start))



    #exit gui

    def _re_is_idle(self):
        # RE is injected by the beamline profile; treat as idle when absent (offline).
        re = globals().get("RE", None)
        return re is None or getattr(re, "state", "idle") == "idle"

    def _stop_thread(self, thread, wait_ms=3000):
        # Ask the loop to exit, then wait; only force-terminate as a last resort.
        if thread is None or not thread.isRunning():
            return
        thread.requestInterruption()
        thread.quit()
        if not thread.wait(wait_ms):
            thread.terminate()
            thread.wait()

    def _stop_all_threads(self):
        for name in ("scanStatus_thread", "liveWorker", "pump_update_worker",
                     "update_thread", "live_plot_worker_thread",
                     "points_update_thread", "pump_worker_thread", "vent_thread",
                     "he_backfill_worker_thread", "thread", "qserver_heartbeat_thread"):
            self._stop_thread(getattr(self, name, None))
        for viewer in getattr(self, "json_live_views", {}).values():
            viewer.stop()
        if getattr(self, "qserver_monitor", None) is not None:
            self.qserver_monitor.stop()

    def _activity_log_context(self):
        """Session details saved at the top of the activity log (read when the log is saved)."""
        fields = {"proposal_num": self.le_proposal_num.text().strip(), "pi": self.le_username.text().strip(),
                  "experimenters": self.le_experimenters.text().strip(),
                  "sample_or_title": self.le_sample_name.text().strip()}
        if self.cb_alignment_time.isChecked():  # alignment / maintenance: not the previous user's proposal or PI
            return {"proposal": notes_details.proposal_context({}, None, None), "session_type": "alignment",
                    "operator": getattr(self, "session_operator", session_start.DEFAULT_OPERATOR),
                    "microscope": self.microscope_profiles.get("active")}
        re_md = getattr(globals().get("RE"), "md", None)
        return {"proposal": notes_details.proposal_context(fields, getattr(self, "proposal_info", None), re_md),
                "session_type": "user", "microscope": self.microscope_profiles.get("active")}

    def _log_fly_scan(self, plan):
        """Log a fly scan with all its parameters just before it starts."""
        params = {"detectors": self.det, "motor1": self.motor1, "start1": self.mot1_s, "end1": self.mot1_e,
                  "steps1": self.mot1_steps, "dwell_s": self.dwell_t}
        text = f"{plan} started: {self.det}, {self.motor1} {self.mot1_s} to {self.mot1_e} ({self.mot1_steps} steps)"
        if plan.startswith("fly2d"):
            params.update(motor2=self.motor2, start2=self.mot2_s, end2=self.mot2_e, steps2=self.mot2_steps)
            text += f", {self.motor2} {self.mot2_s} to {self.mot2_e} ({self.mot2_steps} steps)"
        log_event(self.activity_log, "scan", f"{text}, dwell {self.dwell_t} s", plan=plan, params=params)
        # the scan ID is only known at run start; the scan log attaches this to that run
        scan_autolog.set_gui_context(self.scan_log, gui_script=getattr(self, "scan_plan", ""),
                                     scan_info=" ".join(self.label_scan_info_calc.text().split()))

    def set_training_mode(self, on):
        """Options > Training Mode: record actions, beamline state and screenshots (see training_mode.py)."""
        if on and self.training_state is None:
            # 1. tell the user what is recorded and why; Cancel keeps it off
            text = ("Training mode records:\n"
                    "  - every action in this GUI (clicks, values, scans, messages)\n"
                    "  - MLL motor positions and beamline readings (IC3, energy, slits, filters, ...)\n"
                    "  - a screenshot of ALL displays after each motor move\n\n"
                    "The data stays at the beamline and is used only to improve the local HXN alignment "
                    "workflow in the future (training a self-alignment model).\n\nStart recording?")
            if QMessageBox.question(self, "Training Mode", text, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                with QtCore.QSignalBlocker(self.actionTraining_Mode):
                    self.actionTraining_Mode.setChecked(False)
                return
            # 2. start recording; red flag in the status bar while it runs
            try:
                params = training_mode.load_training_config(os.path.join(ui_path, "training_mode.json"))
                self.training_state = training_mode.start_training(self.activity_log, params)
            except Exception as exc:
                with QtCore.QSignalBlocker(self.actionTraining_Mode):
                    self.actionTraining_Mode.setChecked(False)
                QMessageBox.warning(self, "Training Mode", f"Could not start training mode: {exc}")
                return
            if getattr(self, "lbl_training_flag", None) is None:
                self.lbl_training_flag = QLabel()
                self.lbl_training_flag.setStyleSheet(
                    "background-color: #c62828; color: white; font-weight: bold; padding: 2px 8px; border-radius: 4px;")
                self.statusbar.addPermanentWidget(self.lbl_training_flag)
            self.lbl_training_flag.setText("\u25cf TRAINING MODE: recording actions (local workflow improvement only)")
            self.lbl_training_flag.setToolTip(f"<p>Saving to {self.training_state['dir']}</p>")
            self.lbl_training_flag.show()
            log_event(self.activity_log, "session", f"training mode ON -> {self.training_state['dir']}")
            for box in (self.cb_alignment_screenshots, self.cb_energy_screenshots):
                box.setEnabled(False)  # training mode takes a screenshot after every move anyway
        elif not on and self.training_state is not None:
            folder, n_records, n_shots = training_mode.stop_training(self.training_state)
            self.training_state = None
            self.lbl_training_flag.hide()
            for box in (self.cb_alignment_screenshots, self.cb_energy_screenshots):
                box.setEnabled(True)
            log_event(self.activity_log, "session", f"training mode OFF ({n_records} records, {n_shots} screenshots)")
            self.statusbar.showMessage(f"Training mode off: {n_records} records, {n_shots} screenshots in {folder}")

    def ask_session_type(self):
        """At GUI start: alignment / beamline time or user experiment (proposal now, or later)."""
        choice = session_start.ask_session_type(self, getattr(globals().get("RE"), "md", None),
                                                globals().get("get_proposal_info"))
        self.cb_alignment_time.setChecked(choice["session_type"] == "alignment")
        self.session_operator = choice.get("operator") or session_start.DEFAULT_OPERATOR
        if choice["proposal_num"]:
            if choice["proposal_info"]:
                self._apply_proposal_info(choice["proposal_num"], choice["proposal_info"])
            else:
                self.le_proposal_num.setText(choice["proposal_num"])
        log_event(self.activity_log, "session", f"Session type: {choice['note']}",
                  session_type=choice["session_type"], proposal_num=choice["proposal_num"])
        self.make_beamline_notes(open_browser=False)
        self.notes_timer.start()

    def _set_live_notes(self, on):
        """Live notes: check every live_seconds instead of refresh_minutes (still only when something changed)."""
        seconds = self.notes_params["live_seconds"] if on else self.notes_params["refresh_minutes"] * 60
        self.notes_timer.setInterval(int(seconds * 1000))
        self._notes_last_change = time.time()
        if self._notes_seen and not self.notes_timer.isActive():
            self.notes_timer.start()

    def _notes_wake(self, record):
        """Something new was logged: restart the notes refresh if it went idle (GUI thread only)."""
        if threading.current_thread() is threading.main_thread():
            self._notes_last_change = time.time()
            if not self.notes_timer.isActive() and self._notes_seen:
                self.notes_timer.start()

    def _notes_tick(self):
        """Every refresh_minutes: new notes only if something new was logged; idle after idle_hours."""
        if self._notes_busy:
            return
        if len(self.activity_log["records"]) == self._notes_seen:
            if time.time() - self._notes_last_change > self.notes_params["idle_hours"] * 3600:
                self.notes_timer.stop()  # nothing new for a long time; the next action restarts it
                print("[NOTES] no activity: notes refresh paused")
            return
        self.make_beamline_notes(open_browser=False)

    def make_beamline_notes(self, open_browser=True):
        """Save the log and make the notes (this proposal / day) in the background; the button also opens them."""
        if self._notes_busy:
            if open_browser:
                self.statusbar.showMessage("Beamline notes are being made; try again in a moment")
            return
        save_activity_log(self.activity_log)
        log_path = self.activity_log.get("path")
        if not log_path:
            if open_browser:
                QMessageBox.warning(self, "Beamline Notes", "The activity log could not be saved, so no notes.")
            return
        self._notes_busy, self._notes_open = True, open_browser
        self._notes_seen = len(self.activity_log["records"])
        if open_browser:
            self.pb_make_notes.setEnabled(False)
            self.pb_make_notes.setText("Making notes...")
            self.statusbar.showMessage("Making beamline notes...")
        threading.Thread(target=lambda: self.notes_relay.done.emit(
            *notes_launcher.run_notes(self.notes_params, log_path)), name="beamline_notes", daemon=True).start()

    def _notes_done(self, ok, path, output):
        self._notes_busy = False
        if not self._notes_open:  # background refresh: quiet unless it failed
            if not ok:
                print(f"[NOTES] refresh failed: {output[-500:]}")
            return
        self.pb_make_notes.setEnabled(True)
        self.pb_make_notes.setText("Make Beamline Notes")
        if not ok:
            self.statusbar.showMessage("Beamline notes FAILED (details in the dialog)")
            QMessageBox.warning(self, "Beamline Notes", f"Could not make the notes.\n\n{output[-1500:]}")
            return
        message = f"Beamline notes ready: {path}"
        log_event(self.activity_log, "notes", message, path=path, status_text=message)
        self.statusbar.showMessage(message)
        try:
            self.client.open("file://" + path)
        except Exception:
            webbrowser.open("file://" + path)

    def _save_activity_log(self, reason):
        scan_autolog.stop_scan_log(getattr(self, "scan_log", None))  # close / exit / restart
        self.scan_log = None
        if getattr(self, "training_state", None) is not None:
            self.actionTraining_Mode.setChecked(False)  # stop and flush training data on close/restart
        log = getattr(self, "activity_log", None)
        if log is not None:
            log_event(log, "session", reason)
            save_activity_log(log)
            params = getattr(self, "notes_params", None)
            if params and params.get("on_close") and log.get("path"):
                notes_launcher.start_notes_detached(params, log["path"])  # finishes after the GUI has gone

    def closeEvent(self,event):
        reply = QMessageBox.question(self, 'Quit GUI', "Are you sure you want to close the window?")
        if reply != QMessageBox.Yes:
            event.ignore()
            return
        if not self._re_is_idle():
            event.ignore()
            QMessageBox.critical(self, "Close Error", "You cannot close the GUI while scan is in progress")
            return

        self._stop_all_threads()
        plt.close('all')
        self._save_activity_log("GUI closed")
        event.accept()
        QApplication.closeAllWindows()

    def close_application(self):

        choice = QMessageBox.question(self, 'Message',
                                      "Are you sure to quit?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice != QMessageBox.Yes:
            return
        if not self._re_is_idle():
            QMessageBox.critical(self, "Close Error", "You cannot close the GUI while scan is in progress")
            return

        self._stop_all_threads()
        plt.close('all')
        self._save_activity_log("GUI closed (Options > Exit)")
        QApplication.closeAllWindows()
        print('quit application')
        sys.exit()

    def connect_sample_exchange(self):
        #sample exchange
        self.pb_start_vent.clicked.connect(lambda:self.vent_in_thread(target_pressure = 750))
        self.pb_stop_vent.clicked.connect(self.venting_stop)
        self.pb_start_pump.clicked.connect(lambda:self.start_pumping_in_thread(350))
        self.pb_stop_pump.clicked.connect(self.pumping_stop)
        self.pb_auto_he_fill.clicked.connect(self.he_backfill_in_thread)
        self.pb_open_fast_pumps.clicked.connect(HXNSampleExchanger.start_fast_pumps)
        self.pb_start_pressure_live_plot.clicked.connect(lambda:self.live_pressure_plot_thread(time_delay=10000))
        self.pb_stop_pressure_live_plot.clicked.connect(lambda:self.live_plot_worker_thread.terminate())

    def set_sample_exchange_buttons_enabled(self, enabled):
        """Enable/disable the pump, vent and He-backfill start buttons.

        Args:
            enabled (bool): False while a pump/vent/backfill thread is running.
        """
        for btn in (self.pb_start_pump, self.pb_start_vent, self.pb_auto_he_fill):
            btn.setEnabled(enabled)
        if enabled:
            # no process running -> pressure plot shows all reference lines
            self.sample_exchange_process = None

    def read_chamber_pressure(self):
        """Read the microscope chamber pressure.

        Returns:
            float or None: pressure, or None (with a warning dialog) if the PV can't be read.
        """
        pressure = caget(CHAMBER_PRESSURE_PV)
        if pressure is None:
            QMessageBox.warning(self, "Pressure unavailable",
                                f"Could not read chamber pressure ({CHAMBER_PRESSURE_PV}).\n"
                                "Check the vacuum gauge before continuing.")
        return pressure

    #in use
    def start_pumping_in_thread(self, fast_pump_start=350):

        user_target_pressure = np.round(self.dsb_target_p.value(),1)

        current_pressure = self.read_chamber_pressure()
        if current_pressure is None:
            return
        if current_pressure <= PUMPED_PRESSURE_THRESHOLD:
            QMessageBox.critical(self, "Already pumped",
                                 f"Chamber is already pumped (P = {current_pressure:.1f}, "
                                 f"threshold {PUMPED_PRESSURE_THRESHOLD}).\n\nDid you mean Vent?")
            return

        choice = QMessageBox.question(self, 'Start Pumping',
                                      f"Current pressure: {current_pressure:.1f}\n"
                                      f"HXN pumping will be excecuted with target value of {user_target_pressure}"
                                      f"Fast pumps starts at ~ {fast_pump_start:.1f}"
                                      f" Please confirm.", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            
            try:
                if self.microscope_profiles["active"] == "ZP":
                    RE(zps_zero_piezos())
                    RE(zps_sync_piezos())
                else:
                    RE(mll_zero_piezos())
                    RE(mll_sync_piezos())
            except Exception as exc:
                print(f"Error while syncing piezos: {exc}")
                pass
            #panda_zero_all_encoders(si)
            self.set_sample_exchange_buttons_enabled(False)
            self.sample_exchange_process = "pump"
            # reset the progress bar
            self.prb_sample_exchange.reset()

            #set min/max for the progress bar- by default the max-min>0 and pressure here is decreasing
            #tracking relative change
            self.prb_sample_exchange.setRange(0, 100)

            self.lb_sample_change_action.setText("Pumping in progress")

            self.pump_worker_thread = PumpingThread("XF:03IDC-VA{VT:Chm-CM:1}P-I",
                                             fast_pump_start,
                                             user_target_pressure
                                            )

            #thread connections
            self.pump_worker_thread.start_slow_pump.connect(HXNSampleExchanger.start_slow_pumps)
            self.pump_worker_thread.start_fast_pump.connect(HXNSampleExchanger.start_fast_pumps)
            self.pump_worker_thread.pressure_change.connect(self.prb_sample_exchange.setValue)
            self.pump_worker_thread.started.connect(lambda:self.live_pressure_plot_thread(time_delay=10000))
            self.pump_worker_thread.finished.connect(HXNSampleExchanger.stop_pumping)
            self.pump_worker_thread.finished.connect(lambda:self.prb_sample_exchange.setRange(0,100))
            self.pump_worker_thread.finished.connect(lambda:self.prb_sample_exchange.setValue(100))
            self.pump_worker_thread.finished.connect(self.pump_worker_thread.terminate)
            self.pump_worker_thread.finished.connect(lambda: self.lb_sample_change_action.setText("Pumping finished"))
            if self.cb_he_backfill_bool.isChecked():
                # buttons are re-enabled when the backfill finishes
                self.pump_worker_thread.finished.connect(lambda:self.he_backfill_in_thread(target_pressure = 250))
            else:
                self.pump_worker_thread.finished.connect(lambda: self.set_sample_exchange_buttons_enabled(True))

            self.pump_worker_thread.start()
            

        else:
            return


    def vent_in_thread(self, target_pressure = 745):

        current_pressure = self.read_chamber_pressure()
        if current_pressure is None:
            return
        if current_pressure >= VENTED_PRESSURE_THRESHOLD:
            QMessageBox.critical(self, "Already vented",
                                 f"Chamber is already vented (P = {current_pressure:.1f}, "
                                 f"threshold {VENTED_PRESSURE_THRESHOLD}).\n\nDid you mean Pump?")
            return

        choice = QMessageBox.question(self, 'Start Venting',
                                      f"Current pressure: {current_pressure:.1f}\n"
                                      "Microscope chamber will be vented. Continue?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:
            self.set_sample_exchange_buttons_enabled(False)
            self.sample_exchange_process = "vent"
            try:
                if self.microscope_profiles["active"] == "ZP":
                    RE(zps_kill_piezos())
                else:
                    RE(mll_kill_piezos())
            except Exception as exc:
                print(f"Error while killing piezos: {exc}")
                pass
            
            # reset the progress bar
            self.prb_sample_exchange.reset()

            self.lb_sample_change_action.setText("Venting in progress")

            #set min/max for the progress bar
            self.prb_sample_exchange.setRange(0,  int(target_pressure))

            self.vent_thread = VentingThread("XF:03IDC-VA{VT:Chm-CM:1}P-I", target_pressure)

            self.vent_thread.open_vent.connect(HXNSampleExchanger.start_venting)

            if self.cb_sample_ex_det_out.isChecked():
                self.vent_thread.started.connect(lambda:RE(diff_to_home(move_out_later = True)))
            self.vent_thread.started.connect(lambda:self.live_pressure_plot_thread(time_delay=10000))
            self.vent_thread.pressure_change.connect(self.prb_sample_exchange.setValue)
            self.vent_thread.finished.connect(lambda:self.prb_sample_exchange.setRange(0,100))
            self.vent_thread.finished.connect(lambda:self.prb_sample_exchange.setValue(100))
            self.vent_thread.finished.connect(self.vent_thread.terminate)
            self.vent_thread.finished.connect(lambda: self.lb_sample_change_action.setText("Venting finished"))
            self.vent_thread.finished.connect(lambda: self.set_sample_exchange_buttons_enabled(True))
            self.vent_thread.finished.connect(lambda: QMessageBox.about(self, "Vent", "Ready for sample exchange"))
            self.vent_thread.finished.connect(lambda:self.live_plot_worker_thread.terminate())
            self.vent_thread.start()

    def he_backfill_in_thread(self,target_pressure = 250):

        self.set_sample_exchange_buttons_enabled(False)
        self.sample_exchange_process = "backfill"
        QtTest.QTest.qWait(10000)

        #open he valve
        caput('XF:03IDC-ES{IO:1}DO:4-Cmd',1)

        # reset the progress bar
        self.prb_sample_exchange.reset()

        #set min/max for the progress bar
        self.prb_sample_exchange.setRange(0,  249)

        self.lb_sample_change_action.setText("He-backfill in progress")

        self.he_backfill_worker_thread = HeBackFillThread("XF:03IDC-VA{VT:Chm-CM:1}P-I",
                                                            target_pressure)

        #connections
        self.he_backfill_worker_thread.start_he_backfill.connect(HXNSampleExchanger.auto_he_backfill)
        self.he_backfill_worker_thread.pressure_change.connect(self.prb_sample_exchange.setValue)
        self.he_backfill_worker_thread.finished.connect(lambda:self.prb_sample_exchange.setRange(0,100))
        self.he_backfill_worker_thread.finished.connect(lambda:self.prb_sample_exchange.setValue(100))
        self.he_backfill_worker_thread.finished.connect(lambda: caput('XF:03IDC-ES{IO:1}DO:4-Cmd',0))
        self.he_backfill_worker_thread.finished.connect(lambda: self.lb_sample_change_action.setText("He-Backfill finished"))
        self.he_backfill_worker_thread.finished.connect(lambda: self.set_sample_exchange_buttons_enabled(True))
        self.he_backfill_worker_thread.finished.connect(lambda: QMessageBox.about(self, "He Backfill Status", "Chamber is Ready"))
        self.he_backfill_worker_thread.finished.connect(self.he_backfill_worker_thread.terminate)
        self.he_backfill_worker_thread.finished.connect(lambda:self.live_plot_worker_thread.terminate())

        if self.cb_sample_ex_cam11_in.isChecked():

            if diff_status()=="diff_pos":
                logger.Warning("Detector stage probably in a diffraction position;Motion Aborted")
                QMessageBox.about(self, "Detector stage probably in a diffraction position",
                                  "Motion Aborted")

            else:
                self.he_backfill_worker_thread.started.connect(lambda:RE(go_det("cam11")))

            #TODO need to verify if the detector stage is in  some diff position, check sum(which diff) not round(0)



        self.he_backfill_worker_thread.start()

    def pumping_stop(self):

        choice = QMessageBox.question(self, 'Stop Pumping',
                                      "Pumping will be stopped. Continue?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)

        if choice == QMessageBox.Yes:

            HXNSampleExchanger.stop_pumping()
            QtTest.QTest.qWait(3000)
            # terminate() skips the thread's custom finished signal, so re-enable here
            if getattr(self, "pump_worker_thread", None) is not None:
                self.pump_worker_thread.terminate()
            self.lb_sample_change_action.setText("Pumping stopped")
            self.set_sample_exchange_buttons_enabled(True)
        else:
            return

    def venting_stop(self):
        """Close the vent valves, stop the venting thread and re-enable the start buttons."""
        HXNSampleExchanger.stop_vending()
        # the thread would otherwise keep waiting for the vent target pressure
        if getattr(self, "vent_thread", None) is not None:
            self.vent_thread.terminate()
        self.lb_sample_change_action.setText("Venting stopped")
        self.set_sample_exchange_buttons_enabled(True)


    def plot_pressure(self, time_n_pressure):

        self.live_time_list.append(time_n_pressure[0])
        self.live_pressure_list.append(time_n_pressure[1])
        pen=pg.mkPen(color='#80d5d5', style=QtCore.Qt.DashLine)

        vent_line = pg.InfiniteLine(pos = 765,
                                    angle = 0,
                                    label = "Vented (ready to open)",
                                    pen= pen)
        he_line = pg.InfiniteLine(pos = 250, angle = 0,
                                  label = "He-back-filled (experiment in progress)",
                                  pen= pen)
        vac_line = pg.InfiniteLine(pos = 1.2,
                                   angle = 0,
                                   label = "Vaccum (pumping in progress)",
                                   pen= pen)
        
        fast_pump_line = pg.InfiniteLine(pos = 350,
                                   angle = 0,
                                   label = "Fast pump start",
                                   pen= pen)
        # must match the threshold in HXNSampleExchange.start_venting
        fast_vent_line = pg.InfiniteLine(pos = 550,
                                   angle = 0,
                                   label = "Fast vent open",
                                   pen= pen)
        high_vac_line = pg.InfiniteLine(pos = 1.e-5,
                                        angle = 0,
                                        label = "HV state (custom)",
                                        pen= pen)


        self.pressure_plot.plot(np.array(self.live_time_list)/60_000,
                                np.array(self.live_pressure_list),
                                clear = True,
                                pen='y',
                                symbol='o',
                                symbolPen='r',
                                symbolSize=10,
                                symbolBrush=(255, 0, 0, 0))

        process_lines = {
            "pump": [fast_pump_line, vac_line],
            "vent": [fast_vent_line, vent_line],
            "backfill": [he_line],
        }
        all_lines = [vent_line, he_line, vac_line, fast_pump_line, fast_vent_line]
        process = getattr(self, "sample_exchange_process", None)
        for line in process_lines.get(process, all_lines):
            self.pressure_plot.addItem(line)

        #self.pressure_plot.addItem(high_vac_line)




    def live_pressure_plot_thread(self, time_delay=5000):

        if self.live_plot_worker_thread.isRunning():
           self.live_plot_worker_thread.terminate()
           self.pressure_plot.clear()
           self.pressure_plot_canvas.removeItem(self.pressure_plot)

        else:
            try:
                self.pressure_plot.clear()
                self.pressure_plot_canvas.removeItem(self.pressure_plot)
            except AttributeError:
                pass



        self.live_pressure_list = deque(maxlen=350)
        self.live_time_list = deque(maxlen=350)
        self.pressure_plot = pg.PlotItem(title= "Chamber Pressure Monitor")
        self.pressure_plot.setLabel("bottom", "Time (minutes)")
        self.pressure_plot.setLabel("left", "Pressure (mm Hg)")
        self.pressure_plot_canvas.addItem(self.pressure_plot)
        #self.live_plot_worker_thread = LivePressureValueThread("XF:03IDC-VA{VT:Chm-CM:1}P-I",time_delay)
        self.live_plot_worker_thread = LivePressureValueThread("XF:03IDC-VA{VT:Chm-CM:1}P-I",time_delay)

        #connections
        self.live_plot_worker_thread.current_time_pressure.connect(self.plot_pressure)
        self.live_plot_worker_thread.start()



    def connect_troubleshooting(self):
        self.pb_peakBeamXY.clicked.connect(lambda:RE(peak_the_flux()))
        self.pb_recover_from_beamdump.clicked.connect(lambda:RE(recover_from_beamdump()))


def _interruptible_wait(thread, total_ms, chunk_ms=200):
    """Wait in small chunks so the thread exits promptly when interrupted."""
    elapsed = 0
    while elapsed < total_ms:
        if thread.isInterruptionRequested():
            return
        step = min(chunk_ms, total_ms - elapsed)
        if QtTest is not None:
            QtTest.QTest.qWait(step)
        else:
            thread.msleep(step)
        elapsed += step


class QServerHeartbeat(QThread):
    # Polls RM.status() on a background thread so the GUI can show a live
    # QServer connection light without freezing. RM raises RequestTimeoutError
    # when the RE Manager is unreachable.
    status_update = pyqtSignal(bool, str, bool)

    def __init__(self, poll_interval_ms=3000):
        super().__init__()
        self.poll_interval_ms = poll_interval_ms

    def run(self):
        while not self.isInterruptionRequested():
            try:
                status = RM.status()
                self.status_update.emit(
                    True, str(status.get("manager_state", "unknown")),
                    bool(status.get("worker_environment_exists", False)))
            except RM.RequestTimeoutError:
                self.status_update.emit(False, "unreachable", False)
            except Exception as exc:
                self.status_update.emit(False, str(exc), False)
            _interruptible_wait(self, self.poll_interval_ms)


#from FXI--modified
class liveStatus(QThread):
    current_sts = pyqtSignal(int)
    def __init__(self, PV):
        super().__init__()
        self.PV_name = PV
        self.pv_obj = None  # Will be created in run() to avoid blocking main thread

    def run(self):
        # Create PV object in background thread - doesn't block GUI
        try:
            self.pv_obj = EpicsPV(self.PV_name, connection_timeout=1.0, auto_monitor=False)
        except Exception as exc:
            print(f"  Warning: Could not create PV object for {self.PV_name}: {exc}")
            self.pv_obj = None
        
        while not self.isInterruptionRequested():
            try:
                # Only read if connected
                if self.pv_obj is not None and self.pv_obj.connected:
                    value = self.pv_obj.get(timeout=0.1)
                    if value is not None:
                        self.current_sts.emit(value)
                _interruptible_wait(self, 500)
            except Exception:
                # Silently continue if PV unavailable
                pass

class _ResultRelay(QObject):
    """Hands a result from a worker thread to the GUI thread (done(result))."""
    done = pyqtSignal(object)


class liveUpdate(QThread):

    current_positions = pyqtSignal(list)

    def __init__(self, pv_dict, update_interval_ms = 1000):
        super().__init__()
        self.pv_dict = pv_dict
        self.update_interval_ms = update_interval_ms
        self.pv_objects = []  # Will be created in run() to avoid blocking main thread

    def return_values(self):
        readings = []
        for pv_obj in self.pv_objects:
            try:
                # Only read if PV is connected, use short timeout for actual read
                if pv_obj is not None and pv_obj.connected:
                    value = pv_obj.get(timeout=0.5)
                    readings.append(value if value is not None else None)
                else:
                    # PV not connected, use None to indicate no data
                    readings.append(None)
            except Exception:
                # Read failed, use None to indicate no data
                readings.append(None)
        
        return readings

    #use moveToThread method later
    def run(self):
        # Create PV objects in background thread - doesn't block GUI
        print(f"  Creating {len(self.pv_dict)} PV objects in background...")
        for pv_name in self.pv_dict.values():
            try:
                pv_obj = EpicsPV(pv_name, connection_timeout=1.0, auto_monitor=False)
                self.pv_objects.append(pv_obj)
            except Exception as exc:
                print(f"  Warning: Could not create PV object for {pv_name}: {exc}")
                self.pv_objects.append(None)
        print(f"  PV objects created, starting update loop...")
        
        while not self.isInterruptionRequested():
            try:
                positions = self.return_values()
                self.current_positions.emit(positions)
                _interruptible_wait(self, self.update_interval_ms)
            except:
                pass


class liveThresholdUpdate(QThread):

    current_sts = pyqtSignal(bool)
    def __init__(self, PV, threshold):
        super().__init__()
        self.PV_name = PV
        self.threshold = threshold
        self.pv_obj = None  # Will be created in run() to avoid blocking main thread

    def run(self):
        # Create PV object in background thread - doesn't block GUI
        try:
            self.pv_obj = EpicsPV(self.PV_name, connection_timeout=1.0, auto_monitor=False)
        except Exception as exc:
            print(f"  Warning: Could not create PV object for {self.PV_name}: {exc}")
            self.pv_obj = None
        
        while not self.isInterruptionRequested():
            try:
                # Only read if connected
                if self.pv_obj is not None and self.pv_obj.connected:
                    value = self.pv_obj.get(timeout=0.1)
                    if value is not None and value > self.threshold:
                        self.current_sts.emit(True)
                    else:
                        self.current_sts.emit(False)
                else:
                    # Not connected, emit False
                    self.current_sts.emit(False)
            except Exception:
                # PV unavailable, emit False
                self.current_sts.emit(False)

            _interruptible_wait(self, 60000)

class updateScanProgress(QThread):

    tot_scan_points = pyqtSignal(int)
    completed_points = pyqtSignal(int)

    def __init__(self, tot_pv, update_pv, update_interval_ms):
        super().__init__()
        self.tot_pv_name = tot_pv
        self.update_pv_name = update_pv
        self.update_interval_ms = update_interval_ms
        self.tot_pv_obj = None  # Will be created in run() to avoid blocking main thread
        self.update_pv_obj = None

    def run(self):
        # Create PV objects in background thread - doesn't block GUI
        try:
            self.tot_pv_obj = EpicsPV(self.tot_pv_name, connection_timeout=1.0, auto_monitor=False)
            self.update_pv_obj = EpicsPV(self.update_pv_name, connection_timeout=1.0, auto_monitor=False)
        except Exception as exc:
            print(f"  Warning: Could not create scan progress PV objects: {exc}")
            self.tot_pv_obj = None
            self.update_pv_obj = None
        
        #signal total points to collect
        try:
            if self.tot_pv_obj is not None and self.tot_pv_obj.connected:
                tot = self.tot_pv_obj.get(timeout=0.1)
                self.tot_scan_points.emit(tot if tot is not None else 0)
            else:
                self.tot_scan_points.emit(0)
        except:
            self.tot_scan_points.emit(0)

        while not self.isInterruptionRequested():
            try:
                if self.update_pv_obj is not None and self.update_pv_obj.connected:
                    points = self.update_pv_obj.get(timeout=0.1)
                    self.completed_points.emit(points if points is not None else 0)
            except:
                pass
            _interruptible_wait(self, self.update_interval_ms)
            if caget(self.tot_pv) == caget(self.update_pv):
                break

        self.finished.emit()



#in use
class PumpingThread(QThread):

    pressure_change = pyqtSignal(int)

    start_slow_pump = pyqtSignal()
    start_fast_pump = pyqtSignal()
    finished = pyqtSignal()


    def __init__(self, pressure_pv, fast_pump_start_p, target_p):

        super().__init__()
        self.pressure_pv = pressure_pv
        self.fast_pump_start_p = fast_pump_start_p
        self.target_p = target_p


    def run(self):

        self.start_slow_pump.emit()

        if self.target_p<self.fast_pump_start_p:

            while caget(self.pressure_pv)>self.fast_pump_start_p:
                #keep emitting the pressure value for progress bar
                self.pressure_change.emit(int((760-caget(self.pressure_pv))/7.6))
                QtTest.QTest.qWait(5000)

            self.start_fast_pump.emit()
            print("fast_triggered")

        while caget(self.pressure_pv)>self.target_p:

            #if pressure is below threshold open fast
            self.pressure_change.emit(int((760-caget(self.pressure_pv))/7.6))
            QtTest.QTest.qWait(5000)

        self.finished.emit()


class VentingThread(QThread):

    pressure_change = pyqtSignal(int)
    open_vent = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, pressure_pv, target_p):

        #make edits to trigger fast vent open from here

        super().__init__()
        self.pressure_pv = pressure_pv
        self.target_p = target_p
        print(self.target_p)

    def run(self):

        self.open_vent.emit()

        while caget(self.pressure_pv)<self.target_p:
            self.pressure_change.emit(int(caget(self.pressure_pv)))
            QtTest.QTest.qWait(5000)
            #print(f"{self.pressure_change=}")

        self.finished.emit()


class HeBackFillThread(QThread):

    pressure_change = pyqtSignal(int)
    start_he_backfill = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, pressure_pv, target_p):

        super().__init__()
        self.pressure_pv = pressure_pv
        self.target_p = target_p

    def run(self):

        self.start_he_backfill.emit()

        while caget(self.pressure_pv)<248.0:
            QtTest.QTest.qWait(1000)
            self.pressure_change.emit(int(caget(self.pressure_pv)))


        self.finished.emit()


class LivePressureValueThread(QThread):

    current_time_pressure = pyqtSignal(tuple)

    def __init__(self, pressure_pv, wait_time):

        #make edits to trigger fast vent open from here

        super().__init__()
        self.pressure_pv = pressure_pv
        self.wait_time = wait_time
        self.pv_obj = None  # Will be created in run() to avoid blocking main thread

    def run(self):
        # Create PV object in background thread - doesn't block GUI
        try:
            self.pv_obj = EpicsPV(self.pressure_pv, connection_timeout=1.0, auto_monitor=False)
        except Exception as exc:
            print(f"  Warning: Could not create pressure PV object: {exc}")
            self.pv_obj = None
        
        start_time = 0
        while not self.isInterruptionRequested():
            try:
                if self.pv_obj is not None and self.pv_obj.connected:
                    pressure = self.pv_obj.get(timeout=0.1)
                    if pressure is not None:
                        self.current_time_pressure.emit((start_time, pressure))
                else:
                    # PV not connected, emit default value
                    self.current_time_pressure.emit((start_time, 0.0))
            except Exception:
                self.current_time_pressure.emit((start_time, 0.0))
            
            _interruptible_wait(self, int(self.wait_time))
            start_time += self.wait_time


class WorkerThread(QThread):
    finished = pyqtSignal()

    def __init__(self, task, *args, **kwargs):
        super().__init__()
        self.task = task
        self.args = args
        self.kwargs = kwargs

    def run(self):
        print("task try")
        self.task(*self.args, **self.kwargs)
        print("task done")
        self.finished.emit()
        print("finish emitted")

if __name__ == "__main__":
    # Name the terminal tab (xterm title escape; gnome-terminal and macOS Terminal honor it).
    if sys.stdout.isatty():
        sys.stdout.write("\033]0;HXN_GUI\007")
        sys.stdout.flush()
    print("Starting HXN GUI application...")
    
    # Check for an existing instance to avoid the Singleton error
    app = QtWidgets.QApplication.instance()
    if not app:
        print("Creating QApplication instance...")
        app = QtWidgets.QApplication(sys.argv)
    else:
        print("Using existing QApplication instance...")

    print("Creating main window...")
    window = Ui()
    
    # Force a final processEvents before entering event loop
    print("Processing pending events...")
    QApplication.processEvents()
    
    print("Starting event loop...")
    
    # Disabled: periodic status message clutters output
    # from qtpy.QtCore import QTimer
    # status_timer = QTimer()
    # status_timer.timeout.connect(lambda: print("Event loop is running..."))
    # status_timer.start(5000)  # Print every 5 seconds
    
    # PySide6 uses exec() not exec_()
    sys.exit(app.exec())



