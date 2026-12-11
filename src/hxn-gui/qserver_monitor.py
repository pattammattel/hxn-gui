"""QMonitor-style QServer tab built from the bluesky-widgets panels, plus the live console.

The panels are placed into named placeholders in the .ui (see PANELS), laid out like QMonitor's
"Edit and Control Queue" view, so they can be rearranged in Designer.
The connection is automatic: a background thread polls QServer once a second, as QMonitor does after
Connect, and keeps retrying while QServer is down.
"""
import os

from qtpy import QtCore, QtWidgets
from qtpy.QtCore import QThread, Qt, Signal

import bluesky_widgets_compat  # noqa: F401  (PyQt6 fixes; must come before the widgets are built)
from bluesky_widgets.models.run_engine_client import RunEngineClient
from bluesky_widgets.qt.run_engine_client import (
    QtReEnvironmentControls,
    QtReExecutionControls,
    QtRePlanEditor,
    QtRePlanHistory,
    QtRePlanQueue,
    QtReQueueControls,
    QtReRunningPlan,
    QtReStatusMonitor,
)

from qserver_console import QServerConsole
from roi_finder.theme import apply_uswds_theme

UPDATE_PERIOD_MS = 1000
STOP_WAIT_MS = 6000  # one QServer request timeout plus margin


class StatusPoller(QThread):
    """Refreshes the model status every second; loads queue, history and allowed plans/devices once
    QServer first answers (as QMonitor does on Connect). While QServer is down each pass waits for one
    request timeout (about 2 s), so stopping can take that long."""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model

    def run(self):
        loaded = False
        while not self.isInterruptionRequested():
            try:
                self.model.load_re_manager_status()
                if self.model._re_manager_connected and not loaded:
                    self.model.manager_connecting_ops()
                    loaded = True
            except Exception as exc:
                print(f"[QSERVER] update failed, retrying: {exc}")
            for _ in range(UPDATE_PERIOD_MS // 100):
                if self.isInterruptionRequested():
                    return
                self.msleep(100)


# Placeholder name in the .ui (tab_qserver_console) -> panel factory. Rearrange the placeholders in
# Designer; a panel whose placeholder is missing is not shown.
# bluesky-widgets gives some buttons fixed widths and the theme's bold, padded buttons don't fit, so every
# panel gets the same compact buttons; in the top control panels min-width evens out the button sizes.
COMPACT_BUTTONS = "QPushButton { padding: 2px 4px; font-weight: normal; min-height: 22px; }"
CONTROL_PANELS = ("qs_environment", "qs_queue_controls", "qs_execution", "qs_options")
CONTROL_BUTTONS = COMPACT_BUTTONS.replace("}", "min-width: 56px; }")
TOP_ROW_PANELS = ("qs_environment", "qs_queue_controls", "qs_execution", "qs_status", "qs_options")
PANELS = ("qs_environment", "qs_queue_controls", "qs_execution", "qs_status", "qs_options",
          "qs_plan_editor", "qs_plan_queue", "qs_running_plan", "qs_history", "qs_console")


class QServerMonitor(QtCore.QObject):
    status_changed = Signal()  # model events come from the poller thread; delivered on the GUI thread

    def __init__(self, gui, rm=None, parent=None):
        super().__init__(parent or gui)
        self.model = RunEngineClient()  # default 0MQ addresses, same as the GUI's RM
        self.poller = None
        self._rm = rm
        self._work_dir = os.path.expanduser("~")
        m = self.model
        editor, queue = QtRePlanEditor(m), QtRePlanQueue(m)
        queue.registered_item_editors.append(editor.edit_queue_item)  # double-click a plan to edit it
        self.console = QServerConsole()
        queue_controls = QtReQueueControls(m)
        self._fix_queue_state_label(queue_controls)
        panels = {
            "qs_environment": QtReEnvironmentControls(m), "qs_queue_controls": queue_controls,
            "qs_execution": QtReExecutionControls(m), "qs_status": QtReStatusMonitor(m),
            "qs_options": self._build_extras(), "qs_plan_editor": editor, "qs_plan_queue": queue,
            "qs_running_plan": QtReRunningPlan(m), "qs_history": QtRePlanHistory(m), "qs_console": self.console,
        }
        self.cb_destroy_shown = False
        for name, panel in panels.items():
            layout = self._placeholder_layout(gui, name)
            if layout is None:
                print(f"[QSERVER] no '{name}' placeholder (widget or '{name}_vbox' layout) in the .ui; panel not shown")
                panel.deleteLater()
                continue
            layout.addWidget(panel)
            if name in TOP_ROW_PANELS:  # keep the control row compact; the plan/queue panes below get the height
                panel.setSizePolicy(panel.sizePolicy().horizontalPolicy(), QtWidgets.QSizePolicy.Policy.Maximum)
            if name == "qs_options":
                self.cb_destroy_shown = True
            panel.setStyleSheet(CONTROL_BUTTONS if name in CONTROL_PANELS else COMPACT_BUTTONS)
        tab = gui.findChild(QtWidgets.QWidget, "tab_qserver_console")
        if tab is not None:
            apply_uswds_theme(tab)  # same look as the ROI Planner tab
        self.status_changed.connect(self._update_destroy_state)
        m.events.status_changed.connect(lambda event: self.status_changed.emit())

    @staticmethod
    def _fix_queue_state_label(panel):
        # bluesky-widgets lets the STOPPED/RUNNING label take all spare height, so it shows as a tall narrow
        # box; make it one button-height row as wide as the panel.
        label = getattr(panel, "_lb_queue_state", None)
        if label is None:
            return
        label.setAlignment(Qt.AlignCenter)
        label.setMinimumHeight(28)
        label.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        panel._group_box.layout().setAlignment(label, Qt.AlignmentFlag(0))

    def _build_extras(self):
        # QMonitor's "Control Actions" and "Save and Backup" menus, as buttons.
        box = QtWidgets.QGroupBox("Options")
        vbox = QtWidgets.QVBoxLayout(box)
        self.cb_destroy = QtWidgets.QCheckBox("Allow Destroy")
        self.cb_destroy.setObjectName("cb_qserver_allow_destroy")
        self.cb_destroy.toggled.connect(self.model.activate_env_destroy)
        self.pb_save_history = QtWidgets.QPushButton("Save History")
        self.pb_save_history.setObjectName("pb_qserver_save_history")
        menu = QtWidgets.QMenu(self.pb_save_history)
        for fmt in ("txt", "json", "yaml"):
            menu.addAction(f"as .{fmt}", lambda f=fmt: self._save_history(f))
        self.pb_save_history.setMenu(menu)
        vbox.addWidget(self.cb_destroy)
        vbox.addWidget(self.pb_save_history)
        vbox.addStretch()
        # Wrapped like the bluesky-widgets panels, so its group box lines up with theirs.
        panel = QtWidgets.QWidget()
        QtWidgets.QVBoxLayout(panel).addWidget(box)
        return panel

    @staticmethod
    def _placeholder_layout(gui, name):
        """Layout to put a panel in: the placeholder widget's layout, or a bare layout '<name>_vbox'
        (Designer turns placeholder widgets into bare layouts when a layout is broken and re-applied)."""
        holder = gui.findChild(QtWidgets.QWidget, name)
        if holder is not None and holder.layout() is not None:
            return holder.layout()
        return gui.findChild(QtWidgets.QLayout, f"{name}_vbox")

    def _update_destroy_state(self):
        if not self.cb_destroy_shown:
            return  # Options panel not in the .ui: its checkbox was never shown and is gone
        with QtCore.QSignalBlocker(self.cb_destroy):
            self.cb_destroy.setChecked(bool(self.model.env_destroy_activated))

    def _save_history(self, fmt):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.pb_save_history, "Save Plan History", os.path.join(self._work_dir, f"plan_history.{fmt}"),
            f"{fmt.upper()} (*.{fmt});;All (*)")
        if not path:
            return
        try:
            self.model.save_plan_history_to_file(file_path=path, file_format=fmt)
            self._work_dir = os.path.dirname(path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self.pb_save_history, "Save Plan History", f"Failed to save: {exc}")

    def start(self):
        self.model.clear_connection_status()
        self.poller = StatusPoller(self.model, self)
        self.poller.start()
        self.console.start(self._rm)

    def stop(self):
        if self.poller is not None and self.poller.isRunning():
            self.poller.requestInterruption()
            self.poller.wait(STOP_WAIT_MS)
        self.console.stop()
