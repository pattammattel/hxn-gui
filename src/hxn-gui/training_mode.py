"""Training mode: record user actions with beamline state and screenshots, to train a self-alignment model.

Off by default (Options > Training Mode). When on, every activity-log entry (click, value, tab, status, scan,
comment, error) is written to events.jsonl together with a snapshot of the PVs in training_mode.json
(MLL motors + beamline readings). After a motor motion (status message or click matching the config) and a
quiet period of settle_s, all displays are captured as a JPEG. Every poll_s, changed PV values are recorded
too, so motion done outside the GUI is also in the data. Files are written as they happen (crash-safe).

Session folder: <activity log dir>/training/<YYYY-MM-DD>/session_<HHMMSS>/
    events.jsonl          one JSON record per line: kind, time, message, ..., "pvs": {...} or "changed": {...};
                          user comments carry "after_screenshot" (full path of the latest screenshot)
    screenshots/NNNN_<HHMMSS>.jpg   (records refer to them by full path: "path" / "after_screenshot")

Example:
    params = load_training_config("training_mode.json")
    state = start_training(activity_log, params)
    ...
    stop_training(state)
"""
import datetime
import json
import os
import queue
import re
import threading
import time

from qtpy import QtCore

import gui_activity_log
import screenshots

FALLBACK_DIR = os.path.expanduser("~/hxn-control-gui_log")


def load_training_config(path):
    """
    Args:
        path: training_mode.json

    Returns:
        params dict with "pvs" flattened to {name: pv}
    """
    with open(path, encoding="utf-8") as f:
        params = json.load(f)
    params["pv_names"] = {name: pv for group in params["pvs"].values() for name, pv in group.items()}
    return params


def read_pvs(pv_names, timeout=1.0):
    """
    Read all PVs at once (pyepics caget_many); unreadable PVs are None.

    Args:
        pv_names: {name: pv}
        timeout: seconds for the whole read

    Returns:
        {name: value}
    """
    try:
        from epics import caget_many
        values = caget_many(list(pv_names.values()), timeout=timeout)
    except Exception as exc:
        print(f"[TRAINING] PV read failed: {exc}")
        values = [None] * len(pv_names)
    out = {}
    for name, value in zip(pv_names, values):
        try:
            out[name] = None if value is None else (float(value) if not isinstance(value, str) else value)
        except (TypeError, ValueError):
            out[name] = str(value)
    return out


def _session_dir():
    """Create and return the session folder (fallback to the home folder if the log dir is not writable)."""
    now = datetime.datetime.now()
    for top in (gui_activity_log.LOG_DIR, FALLBACK_DIR):
        path = os.path.join(top, "training", f"{now:%Y-%m-%d}", f"session_{now:%H%M%S}")
        try:
            os.makedirs(os.path.join(path, "screenshots"), exist_ok=True)
            return path
        except OSError as exc:
            print(f"[TRAINING] cannot use {top}: {exc}")
    raise OSError("[TRAINING] no writable folder for training data")


def _writer(state):
    """Background thread: read PVs for each queued record and append it to events.jsonl."""
    last = {}
    while True:
        try:
            record = state["queue"].get(timeout=state["params"]["poll_s"])
        except queue.Empty:
            record = {"kind": "poll"}
        if record is None:
            break
        values = read_pvs(state["params"]["pv_names"])
        if record["kind"] == "poll":
            changed = {k: v for k, v in values.items() if last.get(k, object()) != v}
            last = values
            if not changed:
                continue
            record = {"time": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": "poll",
                      "message": f"{len(changed)} value(s) changed", "changed": changed}
        else:
            record["pvs"] = values
            last = values
        with open(state["events_path"], "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
        state["n_records"] += 1


def _is_motion(params, record):
    """True for a click on a motion button or a status message about a finished/failed motion."""
    if record.get("kind") == "click":
        return any(str(record.get("widget", "")).startswith(p) for p in params["motion_click_prefixes"])
    if record.get("kind") == "status":
        return any(p in record.get("message", "") for p in params["motion_patterns"])
    return False


def start_training(activity_log, params):
    """
    Start recording.

    Args:
        activity_log: state from gui_activity_log.start_activity_log()
        params: from load_training_config()

    Returns:
        state dict (pass to stop_training)
    """
    # 1. session folder and first record
    path = _session_dir()
    state = {"params": params, "dir": path, "events_path": os.path.join(path, "events.jsonl"),
             "queue": queue.Queue(), "n_records": 0, "n_shots": 0, "log": activity_log}
    with open(os.path.join(path, "config.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in params.items() if k != "pv_names"}, f, indent=2)

    # 2. writer thread (PV reads and file writes off the GUI thread)
    state["thread"] = threading.Thread(target=_writer, args=(state,), name="training_writer", daemon=True)
    state["thread"].start()

    # 3. screenshot after motion has been quiet for settle_s (restarted by each new motion)
    state["timer"] = QtCore.QTimer(singleShot=True, interval=int(params["settle_s"] * 1000))
    state["timer"].timeout.connect(lambda: _take_screenshot(state))

    # 4. every activity-log entry -> training record
    def on_entry(record):
        if record.get("training_internal"):
            return  # our own Log-tab line for a screenshot; already in events.jsonl
        entry = {**record, "time": datetime.datetime.now().isoformat(timespec="milliseconds")}
        if record.get("kind") == "comment" and state.get("last_shot"):
            entry["after_screenshot"] = state["last_shot"]  # links the user's note to what was on screen
        state["queue"].put(entry)
        if _is_motion(params, record):
            state["pending_motion"] = record.get("message", "")
            QtCore.QMetaObject.invokeMethod(state["timer"], "start", QtCore.Qt.ConnectionType.QueuedConnection)
    state["listener"] = on_entry
    activity_log["listeners"].append(on_entry)
    state["queue"].put({"time": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": "session",
                        "message": "training mode started"})
    print(f"[TRAINING] recording -> {path}")
    return state


def _take_screenshot(state):
    """All displays as JPEG in the session folder, recorded with the PV snapshot (GUI thread)."""
    state["n_shots"] += 1
    name = f"{state['n_shots']:04d}_{datetime.datetime.now():%H%M%S}.jpg"
    path = os.path.join(state["dir"], "screenshots", name)
    try:
        image = screenshots.grab_display(None)
        if not image.save(path, "JPG", state["params"]["screenshot_quality"]):
            raise OSError(f"could not write {path}")
    except Exception as exc:
        print(f"[TRAINING] screenshot failed: {exc}")
        return
    state["queue"].put({"time": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": "screenshot",
                        "message": f"after: {state.get('pending_motion', '')}", "path": path,
                        "size": [image.width(), image.height()]})
    state["last_shot"] = path
    # 1. show it in the Log tab so the user can add a comment about it (not recorded twice)
    gui_activity_log.log_event(state["log"], "training", f"Training screenshot saved: {path} "
                               f"(after: {state.get('pending_motion', '')}); add a comment below if useful",
                               path=path, training_internal=True)


def stop_training(state):
    """
    Stop recording and flush the file.

    Returns:
        (session folder, number of records, number of screenshots)
    """
    if state is None:
        return None
    log = state["log"]
    if state["listener"] in log["listeners"]:
        log["listeners"].remove(state["listener"])
    state["timer"].stop()
    state["queue"].put({"time": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": "session",
                        "message": "training mode stopped"})
    state["queue"].put(None)
    state["thread"].join(timeout=10)
    print(f"[TRAINING] stopped: {state['n_records']} records, {state['n_shots']} screenshots -> {state['dir']}")
    return state["dir"], state["n_records"], state["n_shots"]
