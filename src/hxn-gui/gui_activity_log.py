"""Record what users do in the GUI: show it in the Log tab and save it as JSON Lines when the GUI closes.

Every named button, combo box, spin box, line edit, tab bar and menu action is watched (user actions only,
not programmatic changes), plus status-bar messages (motor moves etc.). The GUI adds its own entries for
important actions, e.g. fly scans with their parameters. Errors are recorded with their traceback (error
dialogs, uncaught exceptions in Qt slots and threads), and Python warnings with their source line.

File: LOG_DIR/<YYYY-MM-DD>/hxn_gui_<YYYYMMDD_HHMMSS>.jsonl (session start time). The first line is the session
(times, login user, host, proposal details); each further line is one event.

Example:
    log = start_activity_log(text_widget, context_fn=lambda: {"proposal_num": "123456"})
    watch_widgets(log, main_window)
    log_event(log, "scan", "fly2d started", params={"dwell": 0.01})
    save_activity_log(log)
"""
import atexit
import datetime
import getpass
import json
import os
import socket
import sys
import threading
import traceback
import warnings

from qtpy import QtCore, QtGui, QtWidgets

LOG_DIR = "/nsls2/data/hxn/legacy/users/hxn-control-gui_log"
FALLBACK_LOG_DIR = os.path.expanduser("~/hxn-control-gui_log")  # used when LOG_DIR cannot be written
MAX_LOG_LINES = 5000  # lines kept in the Log tab (the saved file keeps everything)
SKIP_PROPERTY = "activity_log_skip"  # widgets with this Qt property set are not watched by watch_widgets()


class _TextRelay(QtCore.QObject):
    """Delivers Log-tab lines on the GUI thread (errors and warnings can come from background threads)."""
    line = QtCore.Signal(str)


def start_activity_log(text_widget=None, context_fn=None):
    """
    Create the log state.

    Args:
        text_widget: QPlainTextEdit that shows the entries (optional)
        context_fn: callable returning a dict of session details (proposal etc.), read at save time

    Returns:
        dict with the log state; pass it to the other functions
    """
    relay = None
    if text_widget is not None:
        text_widget.setReadOnly(True)
        text_widget.setMaximumBlockCount(MAX_LOG_LINES)
        relay = _TextRelay(text_widget)  # created on the GUI thread, so emits from other threads are queued
        relay.line.connect(text_widget.appendPlainText)
    log = {"records": [], "start": datetime.datetime.now(), "text": text_widget, "relay": relay,
           "context_fn": context_fn, "values": {}, "path": None, "saved_count": 0,
           "listeners": []}  # callables(record) called for every new entry, e.g. training mode
    atexit.register(save_activity_log, log)  # also covers the bsui session exiting without closing the window
    log_event(log, "session", "GUI started")
    return log


def log_event(log, kind, message, where="", **details):
    """
    Add one entry.

    Args:
        log: state from start_activity_log()
        kind: short category, e.g. "click", "value", "status", "scan"
        message: one-line description shown in the Log tab
        where: GUI location, e.g. "Data Aquisition > FlyScans"
        **details: extra JSON-serialisable fields saved with the entry
    """
    now = datetime.datetime.now()
    record = {"time": now.isoformat(timespec="seconds"), "kind": kind, "message": message}
    if where:
        record["where"] = where
    record.update(details)
    log["records"].append(record)
    for listener in list(log.get("listeners", [])):
        try:
            listener(record)
        except Exception as exc:  # a listener must never break logging
            print(f"[LOG] listener failed: {exc}")
    if log["relay"] is not None:
        prefix = f"[{where}] " if where else ""
        text = f"{now:%H:%M:%S}  {prefix}{message}"
        for block in ("table", "traceback"):  # multi-line details, indented under the entry
            if details.get(block):
                text += "\n" + "\n".join("        " + line for line in details[block].rstrip().splitlines())
        log["relay"].line.emit(text)


def log_error(log, message, tb_text="", where="", kind="error", save=True):
    """
    Record an error with its traceback, and save the log right away (from the GUI thread) so the traceback
    is on disk even if the session never closes cleanly.

    Args:
        log: state from start_activity_log()
        message: one-line description, e.g. "run_fly_scan: ValueError: ..."
        tb_text: formatted traceback
        where: GUI location or source (optional)
        kind: "error" (caught, shown in a dialog) or "uncaught"
        save: save the log file after recording
    """
    log_event(log, kind, message, where, traceback=tb_text)
    if save and threading.current_thread() is threading.main_thread():
        save_activity_log(log)  # context_fn reads widgets, so only from the GUI thread


def install_error_capture(log):
    """
    Also record uncaught exceptions (Qt slots, background threads) and Python warnings.
    The previous hooks still run, so tracebacks and warnings are printed as before.

    Args:
        log: state from start_activity_log()
    """
    old_excepthook, old_thread_hook, old_showwarning = sys.excepthook, threading.excepthook, warnings.showwarning

    def excepthook(exc_type, exc, tb):
        try:
            log_error(log, f"uncaught {exc_type.__name__}: {exc}",
                      "".join(traceback.format_exception(exc_type, exc, tb)), kind="uncaught")
        finally:
            old_excepthook(exc_type, exc, tb)

    def thread_hook(args):
        try:
            name = args.thread.name if args.thread else "?"
            log_error(log, f"uncaught {args.exc_type.__name__} in thread {name}: {args.exc_value}",
                      "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
                      kind="uncaught")
        finally:
            old_thread_hook(args)

    def showwarning(message, category, filename, lineno, file=None, line=None):
        try:
            log_event(log, "warning", f"{category.__name__}: {message}", f"{os.path.basename(filename)}:{lineno}",
                      file=filename, line=lineno)
        finally:
            old_showwarning(message, category, filename, lineno, file, line)

    sys.excepthook, threading.excepthook, warnings.showwarning = excepthook, thread_hook, showwarning


def widget_location(widget):
    """
    Where a widget sits in the GUI, from its tab pages and group box.

    Args:
        widget: any QWidget

    Returns:
        e.g. "Data Aquisition > MLL Module > Navigation" (outermost first), or ""
    """
    parts, group, w = [], None, widget.parentWidget()
    while w is not None:
        if group is None and isinstance(w, QtWidgets.QGroupBox) and w.title().strip():
            group = w.title().strip()
        parent = w.parentWidget()
        tabs = parent.parentWidget() if isinstance(parent, QtWidgets.QStackedWidget) else None
        if isinstance(tabs, QtWidgets.QTabWidget) and tabs.indexOf(w) >= 0:
            parts.append(tabs.tabText(tabs.indexOf(w)).strip())
        w = parent
    parts.reverse()
    if group:
        parts.append(group)
    return " > ".join(parts)


def _label(widget):
    text = widget.text() if isinstance(widget, QtWidgets.QAbstractButton) else ""
    text = " ".join(text.split())  # some .ui texts have newlines/padding
    if len(text) <= 3:  # "+", "-", "IN": add the widget name so the entry says which one
        return f"{text} ({widget.objectName()})" if text else widget.objectName()
    return text


def _value(widget):
    if isinstance(widget, QtWidgets.QAbstractSpinBox):
        return widget.text().strip()
    return widget.text()


def watch_widgets(log, root):
    """
    Log user actions on every named widget under root (call once, after the GUI is built).

    Buttons: clicked (with on/off for toggles). Combo boxes: user selection. Spin boxes and line edits:
    the value when the user finishes editing, only if it changed. Tab bars: user tab switches.
    Menu actions: triggered. Read-only fields and unnamed internal widgets are skipped.

    Args:
        log: state from start_activity_log()
        root: top widget, e.g. the main window

    Returns:
        number of widgets watched
    """
    count = 0
    for w in root.findChildren(QtWidgets.QWidget):
        name = w.objectName()
        if not name or name.startswith("qt_") or w is log["text"] or w.property(SKIP_PROPERTY):
            continue
        if isinstance(w, QtWidgets.QAbstractButton):
            def clicked(checked=False, w=w):
                state = (" (on)" if checked else " (off)") if w.isCheckable() and not isinstance(
                    w, QtWidgets.QRadioButton) else ""
                log_event(log, "click", f"clicked {_label(w)}{state}", widget_location(w), widget=w.objectName())
            w.clicked.connect(clicked)
        elif isinstance(w, QtWidgets.QComboBox):
            w.activated.connect(lambda _i, w=w: log_event(
                log, "value", f"{w.objectName()} = {w.currentText()}", widget_location(w),
                widget=w.objectName(), value=w.currentText()))
        elif isinstance(w, (QtWidgets.QAbstractSpinBox, QtWidgets.QLineEdit)):
            if w.isReadOnly() or isinstance(w.parentWidget(), (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
                continue  # read-backs, and the line edits inside spin/combo boxes
            log["values"][name] = _value(w)

            def edited(w=w):
                value = _value(w)
                if value != log["values"].get(w.objectName()):  # editingFinished also fires on focus loss
                    log["values"][w.objectName()] = value
                    log_event(log, "value", f"{w.objectName()} = {value}", widget_location(w),
                              widget=w.objectName(), value=value)
            w.editingFinished.connect(edited)
        elif isinstance(w, QtWidgets.QTabWidget):
            w.tabBarClicked.connect(lambda i, w=w: i >= 0 and log_event(
                log, "tab", f"opened tab {w.tabText(i).strip()}", widget_location(w.widget(i)) if w.widget(i) else ""))
        else:
            continue
        count += 1
    for action in root.findChildren(QtGui.QAction):
        if action.objectName() and action.text():
            action.triggered.connect(lambda _c=False, a=action: log_event(
                log, "click", f"menu: {a.text()}", widget=a.objectName()))
            count += 1
    return count


def watch_status_bar(log, status_bar):
    """Log every non-empty status-bar message (motor moves, scan status, ...), unless it repeats the entry
    just logged (e.g. a screenshot already logged with its path)."""
    def changed(msg):
        msg = msg.strip()
        if msg and not (log["records"] and log["records"][-1].get("status_text") == msg):
            log_event(log, "status", msg)
    status_bar.messageChanged.connect(changed)


def connect_comment_box(log, line_edit, button=None):
    """
    Let the user add a comment to the log (the log itself stays read-only).

    Args:
        log: state from start_activity_log()
        line_edit: QLineEdit for the comment; Enter adds it
        button: optional QPushButton that also adds it
    """
    def add():
        text = line_edit.text().strip()
        if text:
            log_event(log, "comment", f"COMMENT: {text}", comment=text)
            line_edit.clear()

    for w in (line_edit, button):
        if w is not None:
            w.setProperty(SKIP_PROPERTY, True)  # the comment itself is the entry; don't also log typing/clicks
    line_edit.returnPressed.connect(add)
    if button is not None:
        button.clicked.connect(add)


def _session_info(log):
    """Session details for the file header / copied text (context_fn errors are recorded, not raised)."""
    session = {"kind": "session", "start": log["start"].isoformat(timespec="seconds"),
               "end": datetime.datetime.now().isoformat(timespec="seconds"),
               "login_user": getpass.getuser(), "host": socket.gethostname(), "n_events": len(log["records"])}
    if log["context_fn"] is not None:
        try:
            session.update(log["context_fn"]())
        except Exception as exc:  # proposal fields are best effort; never lose the log because of them
            session["context_error"] = str(exc)
    return session


def log_as_text(log):
    """
    The whole session as plain text: session details, then one line per event (all events, not only those
    still shown in the Log tab).

    Args:
        log: state from start_activity_log()

    Returns:
        str, e.g. for the clipboard or an e-logbook
    """
    session = _session_info(log)
    lines = [f"HXN GUI activity log, session started {session['start']} by {session['login_user']} "
             f"on {session['host']} (copied {session['end']})"]
    for key, value in session.items():
        if isinstance(value, dict):
            lines += [f"  {k}: {v}" for k, v in value.items() if v]
        elif key not in ("kind", "start", "end", "login_user", "host") and value:
            lines.append(f"  {key}: {value}")
    lines.append("")
    for r in log["records"]:
        where = f"[{r['where']}] " if r.get("where") else ""
        lines.append(f"{r['time'].replace('T', ' ')}  {where}{r['message']}")
        for block in ("table", "traceback"):
            if r.get(block):
                lines += ["        " + line for line in r[block].rstrip().splitlines()]
    return "\n".join(lines)


def copy_log_to_clipboard(log):
    """Copy log_as_text(log) to the clipboard."""
    QtWidgets.QApplication.clipboard().setText(log_as_text(log))
    print(f"[LOG] {len(log['records'])} GUI events copied to the clipboard")


def save_activity_log(log, log_dir=None):
    """
    Write the whole session to its .jsonl file (rewritten on each call, so calling twice is safe).

    Args:
        log: state from start_activity_log()
        log_dir: top folder (default LOG_DIR); a <YYYY-MM-DD> sub-folder is made for the session start date

    Returns:
        path written, or None if there was nothing new to save
    """
    log_dir = log_dir or LOG_DIR
    if log["path"] is not None and len(log["records"]) == log["saved_count"]:
        return None
    session = _session_info(log)
    name = f"hxn_gui_{log['start']:%Y%m%d_%H%M%S}.jsonl"
    for folder in (log_dir, FALLBACK_LOG_DIR):
        path = os.path.join(folder, f"{log['start']:%Y-%m-%d}", name)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for record in [session] + log["records"]:
                    f.write(json.dumps(record, default=str) + "\n")
            os.replace(tmp, path)
        except OSError as exc:
            print(f"[LOG] cannot write {path}: {exc}")
            continue
        log["path"], log["saved_count"] = path, len(log["records"])
        print(f"[LOG] {len(log['records'])} GUI events saved -> {path}")
        return path
    print("[LOG] GUI activity log was NOT saved")
    return None
