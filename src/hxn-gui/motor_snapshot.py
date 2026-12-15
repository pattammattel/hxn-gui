"""Motor snapshots: after a motor move, record ALL motors of the current tab in the activity log.

When the user moves a motor on a watched tab (Alignment, Energy Change, Data Aquisition), every PV listed
for that tab in motor_snapshot.json is read once motion has been quiet for settle_s, together with the
energy and ion chamber readings ("always"), and written to the activity log as one entry. This gives the
full state of the setup after each change, e.g. to write a descriptive log later.

A "motion" is a click on a motion button (motion_click_prefixes) or a status-bar message about a move
(motion_patterns), as in training mode. PVs are read in a background thread (the GUI never waits);
unreadable PVs are None.

Log entry (kind "positions"), positions grouped by device as in the bluesky profile:
    {"kind": "positions", "where": "Energy Change", "message": "Energy Change positions after: ...",
     "trigger": "clicked Move Energy (pb_move_energy)",
     "positions": {"dcm": {"p": 0.12, "r": -0.03, ...}, "m2_hfm": {...}, "beam": {"energy_kev": 12.0, ...}},
     "table": "dcm         th=... x=... p=... r=...\n..."}

Example:
    params = load_snapshot_config("motor_snapshot.json")
    state = start_motor_snapshots(activity_log, main_tabs, params)
"""
import json
import threading

from qtpy import QtCore

import gui_activity_log


def load_snapshot_config(path):
    """
    Args:
        path: motor_snapshot.json

    Returns:
        params dict
    """
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def is_motion(params, record):
    """True for a click on a motion button or a status message about a motor move."""
    if record.get("kind") == "click":
        return any(str(record.get("widget", "")).startswith(p) for p in params["motion_click_prefixes"])
    if record.get("kind") == "status":
        return any(p in record.get("message", "") for p in params["motion_patterns"])
    return False


def read_pvs(pvs, timeout=2.0):
    """
    Read PVs in one go (pyepics caget_many); unreadable PVs are None.

    Args:
        pvs: list of PV names
        timeout: seconds for the whole read

    Returns:
        list of values (float, str or None), same order as pvs
    """
    try:
        from epics import caget_many
        values = caget_many(pvs, timeout=timeout)
    except Exception as exc:
        print(f"[SNAPSHOT] PV read failed: {exc}")
        values = [None] * len(pvs)
    out = []
    for value in values:
        try:
            out.append(None if value is None else (value if isinstance(value, str) else float(value)))
        except (TypeError, ValueError):
            out.append(str(value))
    return out


def snapshot_groups(params, tab_name):
    """
    Devices to record for a tab: the tab's own groups, then the "always" groups (energy, ion chambers).

    Args:
        params: from load_snapshot_config()
        tab_name: objectName of the tab page, e.g. "energy"

    Returns:
        {group: {motor: pv}}
    """
    return {**params["tabs"].get(tab_name, {}), **params["always"]}


def _format_value(value):
    """'not read' for None, whole numbers (scan ID, filter in/out, counts) as integers, others to 4 decimals."""
    if value is None:
        return "not read"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.4f}"
    return str(value)


def format_table(positions):
    """One line per device, e.g. 'dcm          th=12.3456  p=0.1200  r=not read'."""
    lines = []
    for group, motors in positions.items():
        values = [f"{name}={_format_value(v)}" for name, v in motors.items()]
        lines.append(f"{group:<16} " + "  ".join(values))
    return "\n".join(lines)


def take_snapshot(log, groups, title, trigger, read=read_pvs):
    """
    Read every PV in groups and add one "positions" entry to the log (call from a background thread).

    Args:
        log: state from gui_activity_log.start_activity_log()
        groups: from snapshot_groups()
        title: tab title for the log, e.g. "Alignment"
        trigger: the log message that started the snapshot
        read: PV reader (read_pvs; replaced in tests)

    Returns:
        positions {group: {motor: value}}
    """
    # 1. read all PVs at once
    flat = [(group, name, pv) for group, motors in groups.items() for name, pv in motors.items()]
    values = read([pv for _, _, pv in flat])

    # 2. regroup the values by device
    positions = {}
    for (group, name, _), value in zip(flat, values):
        positions.setdefault(group, {})[name] = value

    # 3. one log entry; the table shows under it in the Log tab and in the copied text
    gui_activity_log.log_event(log, "positions", f"{title} positions after: {trigger}", title,
                               trigger=trigger, positions=positions, table=format_table(positions))
    return positions


def start_motor_snapshots(activity_log, tabs, params, read=read_pvs):
    """
    Watch the activity log for motor moves and log all motor positions of the tab after each.

    Args:
        activity_log: state from gui_activity_log.start_activity_log()
        tabs: the main QTabWidget (HXN_GUI_tabs); its pages' objectNames are the keys of params["tabs"]
        params: from load_snapshot_config()
        read: PV reader (read_pvs; replaced in tests)

    Returns:
        state dict
    """
    state = {"log": activity_log, "tabs": tabs, "params": params, "read": read, "threads": []}

    # 1. after motion has been quiet for settle_s (restarted by each new motion), read the PVs off the GUI thread
    def fire():
        page, trigger = state.pop("pending_page", None), state.pop("pending_trigger", "")
        if page is None:
            return
        title = tabs.tabText(tabs.indexOf(page)).strip()
        groups = snapshot_groups(params, page.objectName())
        thread = threading.Thread(target=take_snapshot, args=(activity_log, groups, title, trigger, read),
                                  name="motor_snapshot", daemon=True)
        state["threads"] = [t for t in state["threads"] if t.is_alive()] + [thread]
        thread.start()

    state["fire"] = fire
    state["timer"] = QtCore.QTimer(singleShot=True, interval=int(params["settle_s"] * 1000))
    state["timer"].timeout.connect(fire)

    # 2. a motion on a watched tab (re)starts the timer; remember the tab and what moved
    def on_entry(record):
        if threading.current_thread() is not threading.main_thread() or not is_motion(params, record):
            return  # clicks and move messages come from the GUI thread
        page = tabs.currentWidget()
        if page is None or page.objectName() not in params["tabs"]:
            return
        if state.get("pending_page") not in (None, page):
            fire()  # the user went on to another watched tab: record the first tab now
        state["pending_page"], state["pending_trigger"] = page, record.get("message", "")
        state["timer"].start()

    state["listener"] = on_entry
    activity_log["listeners"].append(on_entry)
    return state
