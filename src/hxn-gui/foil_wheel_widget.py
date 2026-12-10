"""Calibration foil wheel for the Energy Change tab: nine round buttons on a drawn wheel, like the real one.

Clicking a slot moves foil_wheel.motor to that slot number without RE and without waiting (the GUI stays
responsive); when the move ends, foil_wheel.current() confirms the foil is really in the beam.

Colours: green = confirmed in the beam, amber = moving, red = failed / between slots, grey = other slots.

Example:
    wheel = FoilWheelWidget(lambda: globals().get("foil_wheel"), status_label, position_label)
    layout.addWidget(wheel)
    wheel.refresh()          # read where the wheel is
    wheel.move_to(4)         # Fe
"""
import math

from qtpy import QtCore, QtGui, QtWidgets
from qtpy.QtCore import Qt

# slot : (element, description), as labelled on the wheel. Only used when foil_wheel is not loaded (offline);
# otherwise the labels come from foil_wheel.foils and are re-read on Read Position / when the Energy tab opens.
DEFAULT_FOILS = {
    1: ("open", "open"),
    2: ("Cr", "Cr 2um on Al"),
    3: ("Mn", "Mn ~400 mesh"),
    4: ("Fe", "Fe 7.5um"),
    5: ("Ni", "Ni 6um"),
    6: ("Pt", "Pt 7.5um"),
    7: ("Au", "Au 5um"),
    8: ("user1", "user1"),
    9: ("user2", "user2"),
}
WHEEL_SIZE = 330          # px
BUTTON_SIZE = 62          # px
MOVE_TIMEOUT_MS = 60000   # give up waiting for the motor after this

COLORS = {"in_beam": ("#2e7d32", "white"), "moving": ("#f9a825", "black"),
          "error": ("#c62828", "white"), "idle": ("#e0e0e0", "black"), "unknown": ("#9e9e9e", "white")}


class _Relay(QtCore.QObject):
    """Brings the ophyd move-finished callback (another thread) back to the GUI thread."""
    done = QtCore.Signal(int, bool, str)


class FoilWheelWidget(QtWidgets.QWidget):
    """
    Args:
        get_device: callable returning the HxnFoilWheel (or None if not loaded)
        status_label: QLabel for the big coloured status line
        position_label: QLabel for the motor readback
        parent: optional parent widget
    """
    message = QtCore.Signal(str)  # one-line result for the status bar (and so the activity log)

    def __init__(self, get_device, status_label=None, position_label=None, parent=None):
        super().__init__(parent)
        self.get_device = get_device
        self.status_label, self.position_label = status_label, position_label
        self.target = None
        self.relay = _Relay(self)
        self.relay.done.connect(self._move_finished)
        self.timeout = QtCore.QTimer(self, singleShot=True, interval=MOVE_TIMEOUT_MS)
        self.timeout.timeout.connect(lambda: self._move_finished(self.target or 0, False, "no answer from the motor"))
        self.setFixedSize(WHEEL_SIZE, WHEEL_SIZE)

        dev = get_device()
        self.foils = dict(getattr(dev, "foils", None) or DEFAULT_FOILS)

        # 1. one round button per slot, placed like the large inner labels on the wheel:
        #    slot 1 at the bottom, then counterclockwise
        self.buttons = {}
        r = WHEEL_SIZE / 2 - BUTTON_SIZE / 2 - 8
        for i, (slot, (element, desc)) in enumerate(sorted(self.foils.items())):
            b = QtWidgets.QPushButton(self)
            b.setObjectName(f"pb_foil_{slot}")
            b.setFixedSize(BUTTON_SIZE, BUTTON_SIZE)
            angle = math.radians(-90 + i * 360 / len(self.foils))  # -90 = bottom; increasing = counterclockwise
            x = WHEEL_SIZE / 2 + r * math.cos(angle) - BUTTON_SIZE / 2
            y = WHEEL_SIZE / 2 - r * math.sin(angle) - BUTTON_SIZE / 2
            b.move(int(x), int(y))
            b.clicked.connect(lambda _, s=slot: self.move_to(s))
            self.buttons[slot] = b
        self._apply_labels()

        # 2. hub in the middle: the foil in the beam
        self.hub = QtWidgets.QLabel(self)
        self.hub.setAlignment(Qt.AlignCenter)
        hub = int(WHEEL_SIZE * 0.36)
        self.hub.setGeometry((WHEEL_SIZE - hub) // 2, (WHEEL_SIZE - hub) // 2, hub, hub)
        self._show(None, "unknown", "?", "Foil: unknown (click Read Position)")

    def paintEvent(self, event):
        # dark wheel like the 3D-printed one
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtGui.QPen(QtGui.QColor("#212121"), 2))
        p.setBrush(QtGui.QColor("#424242"))
        p.drawEllipse(2, 2, WHEEL_SIZE - 4, WHEEL_SIZE - 4)
        p.end()

    # ---- display ----
    def _show(self, slot, state, hub_text, status_text, rbv=None):
        """Colour the slot buttons, hub and status label for one state (see COLORS)."""
        bg, fg = COLORS[state]
        for s, b in self.buttons.items():
            b_bg, b_fg = (bg, fg) if s == slot else COLORS["idle"]
            border = "3px solid #000000" if s == slot else "1px solid #616161"
            b.setStyleSheet(f"QPushButton {{ background-color: {b_bg}; color: {b_fg}; border: {border}; "
                            f"border-radius: {BUTTON_SIZE // 2}px; font-weight: bold; }}"
                            f"QPushButton:disabled {{ color: #757575; }}")
        self.hub.setStyleSheet(f"background-color: {bg}; color: {fg}; border-radius: {self.hub.width() // 2}px; "
                               f"font-size: 15pt; font-weight: bold;")
        self.hub.setText(hub_text)
        if self.status_label is not None:
            self.status_label.setStyleSheet(f"background-color: {bg}; color: {fg}; font-size: 13pt; "
                                            f"font-weight: bold; border-radius: 6px; padding: 6px;")
            self.status_label.setText(status_text)
        if self.position_label is not None and rbv is not None:
            self.position_label.setText(f"Wheel position: {rbv:.3f}")

    def _apply_labels(self):
        """Button text and tooltip from self.foils (user slots can be relabelled in the startup file)."""
        for slot, b in self.buttons.items():
            element, desc = self.foils.get(slot, ("?", "not in foil_wheel.foils"))
            b.setText(f"{slot}\n{element}")
            b.setToolTip(f"<p>Slot {slot}: {desc}. Click to move it into the beam.</p>")

    def _reload_labels(self, dev):
        """Pick up label changes in foil_wheel.foils (same slots; a different slot count needs a GUI restart)."""
        foils = getattr(dev, "foils", None)
        if foils and dict(foils) != self.foils and set(foils) == set(self.buttons):
            self.foils = dict(foils)
            self._apply_labels()

    def _set_busy(self, busy):
        for b in self.buttons.values():
            b.setEnabled(not busy)

    # ---- actions ----
    def refresh(self):
        """Read the wheel and show which foil is in the beam."""
        dev = self.get_device()
        if dev is None:
            self._show(None, "unknown", "?", "foil_wheel is not defined in this session")
            return
        self._reload_labels(dev)
        try:
            rbv = dev.motor.position
            slot, element = dev.current()
        except Exception as exc:
            self._show(None, "error", "!", f"Cannot read the wheel: {exc}")
            return
        if slot is None:
            self._show(None, "error", "?", f"Wheel between slots (position {rbv:.3f})", rbv)
        else:
            self._show(slot, "in_beam", element, f"{self.foils[slot][1]}  IN BEAM", rbv)

    def move_to(self, slot):
        """Start moving slot into the beam; the result is shown when the motor reports done."""
        dev = self.get_device()
        if dev is None:
            self._show(None, "unknown", "?", "foil_wheel is not defined in this session")
            return
        if self.target is not None:
            return  # a move is already running (buttons are disabled, this is a safety net)
        element, desc = self.foils[slot]
        try:
            status = dev.motor.set(slot)  # no RE, no wait
        except Exception as exc:
            self._show(slot, "error", "!", f"Cannot move to {slot} {element}: {exc}")
            self.message.emit(f"Foil wheel: cannot move to {slot} {element}: {exc}")
            return
        self.target = slot
        self._set_busy(True)
        self._show(slot, "moving", "...", f"Moving to {slot} {element} ...")
        self.message.emit(f"Foil wheel: moving to slot {slot} ({desc})")
        self.timeout.start()
        status.add_callback(lambda st, s=slot: self.relay.done.emit(
            s, bool(getattr(st, "success", True)), str(getattr(st, "exception", lambda: "")() or "")))

    def _move_finished(self, slot, success, error):
        if self.target != slot:
            return  # late callback after a timeout or stop
        self.timeout.stop()
        self.target = None
        self._set_busy(False)
        element, desc = self.foils[slot]
        dev = self.get_device()
        try:
            rbv = dev.motor.position
            current, _ = dev.current()
        except Exception as exc:
            rbv, current, error = None, None, error or str(exc)
        if success and current == slot:
            self._show(slot, "in_beam", element, f"{desc}  IN BEAM", rbv)
            self.message.emit(f"Foil wheel: {desc} in the beam (position {rbv:.3f})")
        else:
            where = f"position {rbv:.3f}" if rbv is not None else "position unknown"
            reason = error or "did not reach the slot"
            self._show(current or slot, "error", "!", f"Move to {slot} {element} FAILED: {reason} ({where})", rbv)
            self.message.emit(f"Foil wheel: move to slot {slot} ({desc}) FAILED: {reason} ({where})")

    def stop(self):
        """Stop the wheel motor and show where it ended up."""
        dev = self.get_device()
        if dev is None:
            return
        try:
            dev.motor.stop()
        except Exception as exc:
            self.message.emit(f"Foil wheel: stop failed: {exc}")
        self.timeout.stop()
        self.target = None
        self._set_busy(False)
        self.message.emit("Foil wheel: stopped")
        self.refresh()
