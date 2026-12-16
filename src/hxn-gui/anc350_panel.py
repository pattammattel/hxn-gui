"""ANC-350 tab: reboot the IOC or switch the power of each ANC350 controller (MLL / ZP stage motions).

Uses the profile devices (12-endstation.py):
    anc350_iocs.ioc<n>.reboot()       SysReset = 1; the IOC restarts, so its PVs disconnect for a while
    anc350_pdu.outlet<n>.on() / off()  APC switched PDU 'PDU1 ANC350s', confirmed by the readback
Each action asks for confirmation and lists the motors on that controller. PV reads and writes run in a
background thread (an IOC that is down would otherwise freeze the GUI for the timeout). Results go to the
status bar, so they are also in the activity log.

Status is read (no polling, to keep the GUI light): when the tab opens, with Refresh status, when an action
has finished, and a few times later (refresh_after_*_s: a controller or IOC takes time to come back), the
later ones only while the tab is on screen.

Example:
    params = load_anc350_config("anc350.json")
    panel = Anc350Panel(params, lambda: (globals().get("anc350_iocs"), globals().get("anc350_pdu")), main_window)
    panel.message.connect(statusbar.showMessage)
"""
import json
import threading

from qtpy import QtCore, QtWidgets

STYLE = {"good": "background-color: #2e7d32; color: white;", "bad": "background-color: #c62828; color: white;",
         "busy": "background-color: #f9a825; color: black;", "unknown": "background-color: #9e9e9e; color: white;"}


def load_anc350_config(path):
    """
    Args:
        path: anc350.json

    Returns:
        params dict
    """
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_status(iocs, pdu, controllers, timeout=1.0):
    """
    IOC and power state of every controller (call from a background thread).

    Args:
        iocs: anc350_iocs device (or None if not loaded)
        pdu: anc350_pdu device (or None)
        controllers: params["controllers"]
        timeout: connection timeout per IOC, s

    Returns:
        {name: {"ioc": True / False / None, "power": "On" / "Off" / None}}  (None = unknown)
    """
    status = {}
    for ctl in controllers:
        ioc_ok, power = None, None
        if iocs is not None:
            try:
                ioc_ok = bool(getattr(iocs, f"ioc{ctl['ioc']}").is_running(timeout=timeout))
            except Exception as exc:
                print(f"[ANC350] {ctl['name']} IOC status: {exc}")
        if pdu is not None and ctl.get("outlet"):
            try:
                power = getattr(pdu, f"outlet{ctl['outlet']}").sel.get(timeout=timeout)
            except Exception as exc:
                print(f"[ANC350] {ctl['name']} power status: {exc}")
        status[ctl["name"]] = {"ioc": ioc_ok, "power": power}
    return status


def motors_text(ctl):
    return ", ".join(ctl["motors"]) if ctl["motors"] else "no motors listed in the profile"


def ask(parent, title, text, warning=False):
    """Yes/No question, No by default. Returns True for Yes."""
    box = QtWidgets.QMessageBox.warning if warning else QtWidgets.QMessageBox.question
    yes, no = QtWidgets.QMessageBox.Yes, QtWidgets.QMessageBox.No
    return box(parent, title, text, yes | no, no) == yes


class _Relay(QtCore.QObject):
    """Hands results from the worker threads to the GUI thread."""
    status = QtCore.Signal(object)
    done = QtCore.Signal(str, str, bool)  # controller name, message, success


class Anc350Panel(QtCore.QObject):
    """
    Drives the ANC-350 tab widgets of the .ui (one row per controller n):
        lbl_anc350_<n>_motors, lbl_anc350_<n>_ioc, lbl_anc350_<n>_power,
        pb_anc350_<n>_reboot, pb_anc350_<n>_power_on, pb_anc350_<n>_power_off, and pb_anc350_refresh.

    Args:
        params: from load_anc350_config()
        get_devices: callable returning (anc350_iocs, anc350_pdu); either may be None if not loaded
        root: widget holding the tab widgets (the main window); also the parent of the dialogs
        confirm: callable(parent, title, text, warning) -> bool (ask() by default; replaced in tests)

    Raises:
        AttributeError if a widget of a controller in anc350.json is missing from the .ui
    """
    message = QtCore.Signal(str)  # one-line result for the status bar (and so the activity log)

    def __init__(self, params, get_devices, root, confirm=ask):
        super().__init__(root)
        self.params, self.get_devices, self.root, self.confirm = params, get_devices, root, confirm
        self.relay = _Relay(self)
        self.relay.status.connect(self._show_status)
        self.relay.done.connect(self._action_done)
        self.rows, self.threads, self.reading = {}, [], False
        self.page = root.findChild(QtWidgets.QWidget, params.get("tab", "tab_det_anc350"))

        def widget(cls, name):
            w = root.findChild(cls, name)
            if w is None:
                raise AttributeError(f"{name} is not in the .ui (ANC-350 tab)")
            return w

        # 1. one row of .ui widgets per controller; motors text and buttons follow anc350.json
        for ctl in params["controllers"]:
            n = ctl["ioc"]
            motors = widget(QtWidgets.QLabel, f"lbl_anc350_{n}_motors")
            motors.setText(motors_text(ctl))
            if not ctl["motors"]:
                motors.setStyleSheet("color: #c62828;")  # e.g. ANC350-2 and -7: nothing known on them
            buttons = {key: widget(QtWidgets.QPushButton, f"pb_anc350_{n}_{key}")
                       for key in ("reboot", "power_on", "power_off")}
            buttons["reboot"].clicked.connect(lambda _=False, c=ctl: self.reboot(c))
            buttons["power_on"].clicked.connect(lambda _=False, c=ctl: self.set_power(c, True))
            buttons["power_off"].clicked.connect(lambda _=False, c=ctl: self.set_power(c, False))
            power_label = widget(QtWidgets.QLabel, f"lbl_anc350_{n}_power")
            if not ctl.get("outlet"):
                for key in ("power_on", "power_off"):
                    buttons[key].setEnabled(False)
                power_label.setText("not on PDU")
            self.rows[ctl["name"]] = {"ctl": ctl, "ioc": widget(QtWidgets.QLabel, f"lbl_anc350_{n}_ioc"),
                                      "power": power_label, "buttons": buttons}

        # 2. refresh button
        widget(QtWidgets.QPushButton, "pb_anc350_refresh").clicked.connect(self.refresh)

    # ---- status ----
    def _start(self, target, *args):
        thread = threading.Thread(target=target, args=args, name="anc350", daemon=True)
        self.threads = [t for t in self.threads if t.is_alive()] + [thread]
        thread.start()

    def visible(self):
        """True while the ANC-350 tab is on screen."""
        return self.page is None or self.page.isVisible()

    def refresh(self, show_reading=True):
        """Read the IOC and power state of all controllers in the background (not while a read is running)."""
        if self.reading:
            return
        iocs, pdu = self.get_devices()
        if show_reading:
            for row in self.rows.values():
                self._set_label(row["ioc"], "reading...", "busy")
                if row["ctl"].get("outlet"):
                    self._set_label(row["power"], "reading...", "busy")
        self.reading = True
        self._start(lambda: self.relay.status.emit(
            read_status(iocs, pdu, self.params["controllers"], self.params["connect_timeout_s"])))

    def _set_label(self, label, text, style):
        label.setText(text)
        label.setStyleSheet(STYLE[style])

    def _show_status(self, status):
        self.reading = False
        for name, st in status.items():
            row = self.rows[name]
            ioc = {True: ("running", "good"), False: ("NOT responding", "bad"), None: ("?", "unknown")}[st["ioc"]]
            self._set_label(row["ioc"], *ioc)
            if row["ctl"].get("outlet"):
                power = {"On": ("ON", "good"), "Off": ("OFF", "bad")}.get(st["power"], ("?", "unknown"))
                self._set_label(row["power"], *power)

    def _refresh_later(self, delays_s):
        """Re-read after an action (e.g. while an IOC restarts), but only if the tab is still on screen."""
        for delay in delays_s:
            QtCore.QTimer.singleShot(int(delay * 1000), lambda: self.visible() and self.refresh(show_reading=False))

    # ---- actions ----
    def _device(self, ctl, kind):
        iocs, pdu = self.get_devices()
        device, name = (iocs, self.params["iocs_device"]) if kind == "ioc" else (pdu, self.params["pdu_device"])
        if device is None:
            QtWidgets.QMessageBox.warning(self.root, "ANC-350", f"{name} is not defined in this session "
                                          "(it comes from 12-endstation.py in the profile).")
            return None
        return getattr(device, f"ioc{ctl['ioc']}" if kind == "ioc" else f"outlet{ctl['outlet']}")

    def _busy(self, ctl, busy):
        for b in self.rows[ctl["name"]]["buttons"].values():
            b.setEnabled(not busy and bool(ctl.get("outlet") or b.objectName().endswith("_reboot")))

    def reboot(self, ctl):
        """Ask, then reboot the controller's IOC."""
        text = (f"Reboot the IOC of {ctl['name']}?\n\nIts motors stop responding while the IOC restarts "
                f"(about a minute):\n{motors_text(ctl)}\n\nDo not reboot during a scan or while these motors move.")
        if not self.confirm(self.root, "Reboot ANC350 IOC", text, False):
            return
        ioc = self._device(ctl, "ioc")
        if ioc is None:
            return
        self._busy(ctl, True)
        self._set_label(self.rows[ctl["name"]]["ioc"], "rebooting...", "busy")

        def work():
            try:
                ioc.reboot()
            except Exception as exc:
                self.relay.done.emit(ctl["name"], f"{ctl['name']} IOC reboot FAILED: {exc}", False)
            else:
                self.relay.done.emit(ctl["name"], f"{ctl['name']} IOC reboot requested; it is restarting", True)
        self._start(work)
        self._refresh_later(self.params["refresh_after_reboot_s"])

    def set_power(self, ctl, on):
        """Ask (with a warning for OFF), then switch the controller's PDU outlet and confirm the readback."""
        word = "ON" if on else "OFF"
        if on:
            text = (f"Power ON {ctl['name']} (PDU outlet {ctl['outlet']})?\n\n"
                    "If its motors do not respond afterwards, reboot its IOC.")
        else:
            text = (f"Power OFF {ctl['name']} (PDU outlet {ctl['outlet']})?\n\n"
                    f"This switches off this one controller. Its motors cannot move until it is powered on "
                    f"again:\n{motors_text(ctl)}\n\nMake sure no scan is running and none of these motors move.")
        if not self.confirm(self.root, f"Power {word} ANC350", text, not on):
            return
        outlet = self._device(ctl, "outlet")
        if outlet is None:
            return
        self._busy(ctl, True)
        self._set_label(self.rows[ctl["name"]]["power"], "switching...", "busy")

        def work():
            try:
                outlet.on() if on else outlet.off()
            except Exception as exc:
                self.relay.done.emit(ctl["name"], f"{ctl['name']} power {word} FAILED: {exc}", False)
            else:
                self.relay.done.emit(ctl["name"], f"{ctl['name']} power is {word} (PDU outlet {ctl['outlet']})",
                                     True)
        self._start(work)
        self._refresh_later(self.params["refresh_after_power_s"])

    def _action_done(self, name, text, ok):
        self._busy(self.rows[name]["ctl"], False)
        self.message.emit(text)
        if self.visible():
            self.refresh(show_reading=False)  # the state right after the action
        if not ok:
            QtWidgets.QMessageBox.critical(self.root, "ANC-350", text)
