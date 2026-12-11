"""Scan autolog: record every RunEngine run (fly scans and other RE plans) with all its parameters and scan ID.

Subscribes to the RunEngine documents, so the scan ID is the one bluesky assigns when the run starts, and adds a
RunEngine preprocessor that sees every RE(plan) call: from the plan generator it rebuilds the call that was run
(function name and arguments, e.g. "fly2dpd(dets=[fs, xspress3], ...)"). The GUI can add its own context for the
next run (fly scans: the plan line and Scan Info text); otherwise the last GUI click (within GUI_ACTION_S) is noted.
For each run:
    start -> Log-tab entry with a table of scan ID, plan, RE script, GUI context, all plan / metadata parameters
    stop  -> Log-tab entry with exit status, events and duration
Both are also appended at once to LOG_DIR/<YYYY-MM-DD>/scans_<YYYY-MM-DD>.jsonl (one JSON line per start/stop),
the source for an automatic logbook.

With pv_names (the list in training_mode.json: MLL motors, IC3, energy, slits, filters, ...) each entry also has a
beamline snapshot: before the run (taken at the RE call) and after it, at QServer submission, and when a finished
QServer item is seen. The Log tab shows it compactly; the scans file keeps every value.

QServer plans run in another process, so they are covered separately (watch_qserver): every RM.item_add /
RM.item_execute from this session (GUI, ROI Planner, startup senders) is logged with the submitted script and the
QServer status at that moment; a background thread watches the QServer plan history and logs each newly finished
item (exit status, scan IDs, run UIDs, times, error), marked if it was submitted from here.

Example:
    state = start_scan_log(activity_log, RE)
    ...
    stop_scan_log(state)
"""
import datetime
import json
import os
import re
import threading
import time

import gui_activity_log
import training_mode

SKIP_KEYS = {"uid", "time", "scan_id", "plan_name", "plan_args", "hints", "versions"}  # shown separately / noise
TABLE_SKIP_KEYS = {"plan_pattern_args"}  # repeats the plan arguments; kept in the scans file only
OPHYD_REPR = re.compile(r"\w+\(prefix='[^']*', name='([^']+)'[^)]*\)")  # "EpicsMotor(prefix=..., name='dssx', ...)"
MAX_VALUE_CHARS = 150
GUI_ACTION_S = 10  # a GUI click this recent before a run is recorded as what started it
QSERVER_POLL_S = 10  # how often the QServer plan-history ID is checked for finished items
SNAPSHOT_TIMEOUT_S = 0.5  # PV read limit; disconnected PVs are recorded as null
QSERVER_STATUS_KEYS = ("manager_state", "worker_environment_exists", "re_state", "items_in_queue",
                       "items_in_history", "running_item_uid", "queue_stop_pending")


def describe_value(value):
    """
    Short readable form of a plan argument: ophyd objects by name, lists element-wise, numbers as is.

    Args:
        value: any plan argument

    Returns:
        str
    """
    if hasattr(value, "name") and not isinstance(value, (str, bytes)) and type(value).__module__.split(".")[0] in ("ophyd", "nslsii", "hxntools"):
        return str(value.name)
    if isinstance(value, (list, tuple)):
        inner = ", ".join(describe_value(v) for v in value)
        return f"[{inner}]" if isinstance(value, list) else f"({inner})"
    if hasattr(value, "tolist"):
        return repr(value.tolist())
    if hasattr(value, "name") and hasattr(value, "read"):
        return str(value.name)  # other ophyd-like devices
    return repr(value)


def plan_call(plan):
    """
    Rebuild the call that created a plan generator, e.g. 'fly2dpd(dets=[fs, xspress3], ..., dwell=0.005)'.

    Args:
        plan: generator passed to RE (not started yet, so its frame holds only the arguments)

    Returns:
        str, or None if it is not a plain generator
    """
    frame = getattr(plan, "gi_frame", None)
    name = getattr(plan, "__qualname__", None) or getattr(plan, "__name__", None)
    if frame is None or name is None:
        return None
    args = ", ".join(f"{k}={describe_value(v)}" for k, v in frame.f_locals.items())
    return f"{name}({args})"


def _short(value):
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = OPHYD_REPR.sub(lambda m: m.group(1), text).replace('"', "")  # device reprs -> names
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS - 3] + "..."


def format_table(rows):
    """
    Two-column text table.

    Args:
        rows: list of (key, value)

    Returns:
        str, one 'key : value' line per row with the keys padded to the same width
    """
    width = max((len(str(k)) for k, _ in rows), default=0)
    return "\n".join(f"{str(k):<{width}} : {_short(v)}" for k, v in rows)


def take_snapshot(state):
    """
    Read the beamline PVs (training_mode.json list).

    Args:
        state: from start_scan_log()

    Returns:
        {name: value}, or None if no PV list was given
    """
    if not state.get("pv_names"):
        return None
    return training_mode.read_pvs(state["pv_names"], timeout=SNAPSHOT_TIMEOUT_S)


def format_snapshot(title, values, width=110):
    """
    Compact multi-line text for the Log tab: 'title :' then 'name=value' pairs wrapped at width.

    Args:
        title: e.g. "beamline before"
        values: {name: value} or None

    Returns:
        str ('' if values is None)
    """
    if not values:
        return ""
    pairs = [f"{k}={v:.5g}" if isinstance(v, float) else f"{k}={v}" for k, v in values.items()]
    lines, line = [], ""
    for pair in pairs:
        if line and len(line) + len(pair) + 2 > width:
            lines.append(line)
            line = ""
        line = f"{line}, {pair}" if line else pair
    lines.append(line)
    return f"{title} :\n" + "\n".join("  " + l for l in lines)


def _table(rows, *snapshots):
    """format_table(rows) followed by the non-empty snapshot blocks."""
    return "\n".join([format_table(rows)] + [b for b in snapshots if b])


def start_rows(doc):
    """
    Table rows for a start document: scan ID, plan, start time, each plan argument, then the other metadata.

    Args:
        doc: bluesky start document

    Returns:
        list of (key, value)
    """
    rows = [("scan_id", doc.get("scan_id")), ("plan", doc.get("plan_name")),
            ("start", datetime.datetime.fromtimestamp(doc.get("time", time.time())).isoformat(timespec="seconds")),
            ("uid", doc.get("uid", "")[:8])]
    rows += [(f"arg.{k}", v) for k, v in (doc.get("plan_args") or {}).items()]
    rows += [(k, v) for k, v in sorted(doc.items()) if k not in SKIP_KEYS | TABLE_SKIP_KEYS]
    return rows


def _scans_file(log_dir):
    day = f"{datetime.date.today():%Y-%m-%d}"
    for top in (log_dir, gui_activity_log.FALLBACK_LOG_DIR):
        try:
            os.makedirs(os.path.join(top, day), exist_ok=True)
            return os.path.join(top, day, f"scans_{day}.jsonl")
        except OSError as exc:
            print(f"[SCAN LOG] cannot use {top}: {exc}")
    return None


def _append(state, record):
    path = _scans_file(state["log_dir"])
    if path is None:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except OSError as exc:
        print(f"[SCAN LOG] cannot write {path}: {exc}")


def start_scan_log(activity_log, RE, log_dir=None, pv_names=None):
    """
    Subscribe to the RunEngine and log every run.

    Args:
        activity_log: state from gui_activity_log.start_activity_log()
        RE: the bluesky RunEngine of this session (None: nothing to subscribe to)
        log_dir: top folder for scans_<date>.jsonl (default gui_activity_log.LOG_DIR)
        pv_names: {name: pv} for the beamline snapshots (None: no snapshots)

    Returns:
        state dict (pass to stop_scan_log), or None if there is no RunEngine
    """
    state = {"RE": RE, "log": activity_log, "log_dir": log_dir or gui_activity_log.LOG_DIR, "runs": {},
             "re_script": None, "gui_context": None, "RM": None, "pv_names": pv_names, "before": None}
    if RE is None:
        print("[SCAN LOG] no RunEngine in this session; local RE scans are not logged")
        return state

    def preprocessor(plan):
        # Every RE(...) call: note the call; every run it produces (also multi-run plans) gets it.
        try:
            state["re_script"] = plan_call(plan)
        except Exception as exc:
            state["re_script"] = None
            print(f"[SCAN LOG] cannot describe the plan: {exc}")
        try:
            state["before"] = take_snapshot(state)  # state before the plan moves anything
        except Exception as exc:
            state["before"] = None
            print(f"[SCAN LOG] beamline snapshot failed: {exc}")
        return plan
    state["preprocessor"] = preprocessor
    RE.preprocessors.insert(0, preprocessor)  # first, so it sees the plan as the caller passed it

    def on_document(name, doc):
        try:
            if name == "start":
                _on_start(state, doc)
            elif name == "stop":  # off the RunEngine thread: the after-snapshot reads PVs
                threading.Thread(target=_on_stop, args=(state, dict(doc)), daemon=True).start()
        except Exception as exc:  # never disturb the scan
            print(f"[SCAN LOG] {name} document not logged: {exc}")

    state["token"] = RE.subscribe(on_document)
    print("[SCAN LOG] logging RunEngine scans")
    return state


def set_gui_context(state, **context):
    """
    Context from the GUI for the next run, e.g. set_gui_context(state, gui_script="fly2dpd(...)", scan_info="...").

    Args:
        state: from start_scan_log() (None: ignored)
        **context: readable fields added to the next start entry
    """
    if state is not None:
        state["gui_context"] = {k: v for k, v in context.items() if v not in (None, "")}


def _last_gui_action(state):
    """The last GUI click if it was within GUI_ACTION_S seconds, else None."""
    for r in reversed(state["log"]["records"][-50:]):
        if r.get("kind") == "click":
            age = (datetime.datetime.now() - datetime.datetime.fromisoformat(r["time"])).total_seconds()
            return f"{r.get('where', '')} > {r['message']}".strip(" >") if age <= GUI_ACTION_S else None
    return None


def _on_start(state, doc):
    # 1. remember the run so the stop entry can name it
    sid, plan = doc.get("scan_id"), doc.get("plan_name", "?")
    state["runs"][doc["uid"]] = {"scan_id": sid, "plan": plan, "t0": doc.get("time", time.time())}
    # 2. how it was started: RE script, GUI context (fly scans) or the last GUI click
    context = {"re_script": state["re_script"]}
    context.update(state.pop("gui_context", None) or {})
    state["gui_context"] = None
    if "gui_script" not in context:
        context["gui_action"] = _last_gui_action(state)
    context = {k: v for k, v in context.items() if v}
    # 3. Log tab table + scans file
    rows = start_rows(doc)
    rows = rows[:4] + list(context.items()) + rows[4:]
    before = state["before"]
    gui_activity_log.log_event(state["log"], "scan_start", f"SCAN {sid} started: {plan}",
                               table=_table(rows, format_snapshot("beamline before", before)),
                               scan_id=sid, plan=plan, uid=doc.get("uid"), **context)
    _append(state, {"event": "start", "scan_id": sid, "plan": plan, "uid": doc.get("uid"),
                    "time": rows[2][1], **context, "plan_args": doc.get("plan_args"),
                    "metadata": {k: v for k, v in doc.items() if k not in SKIP_KEYS}, "beamline_before": before})


def _on_stop(state, doc):
    try:
        after = take_snapshot(state)
    except Exception as exc:
        after = None
        print(f"[SCAN LOG] beamline snapshot failed: {exc}")
    run = state["runs"].pop(doc.get("run_start"), {"scan_id": "?", "plan": "?", "t0": doc.get("time", time.time())})
    duration_s = doc.get("time", time.time()) - run["t0"]
    events = sum((doc.get("num_events") or {}).values())
    rows = [("scan_id", run["scan_id"]), ("plan", run["plan"]), ("exit_status", doc.get("exit_status")),
            ("reason", doc.get("reason") or "-"), ("events", events), ("duration", f"{duration_s / 60:.2f} min")]
    status = doc.get("exit_status", "?")
    gui_activity_log.log_event(state["log"], "scan_stop", f"SCAN {run['scan_id']} {status}: {run['plan']}",
                               table=_table(rows, format_snapshot("beamline after", after)),
                               scan_id=run["scan_id"], exit_status=status)
    _append(state, {"event": "stop", "scan_id": run["scan_id"], "plan": run["plan"], "uid": doc.get("run_start"),
                    "time": datetime.datetime.fromtimestamp(doc.get("time", time.time())).isoformat(timespec="seconds"),
                    "exit_status": status, "reason": doc.get("reason"), "num_events": doc.get("num_events"),
                    "duration_s": round(duration_s, 1), "beamline_after": after})


def stop_scan_log(state):
    """Unsubscribe from the RunEngine, remove the preprocessor and stop watching QServer."""
    if state is None:
        return
    _unwatch_qserver(state)
    if state["RE"] is not None and "token" in state:
        try:
            state["RE"].unsubscribe(state["token"])
            if state["preprocessor"] in state["RE"].preprocessors:
                state["RE"].preprocessors.remove(state["preprocessor"])
        except Exception as exc:
            print(f"[SCAN LOG] unsubscribe failed: {exc}")


# ---- QServer ----

def item_script(item):
    """
    Readable call for a QServer item, e.g. 'recover_pos_and_scan("roi1", [...], dwell=0.01)'.

    Args:
        item: BPlan / BItem, or a dict with name, args, kwargs

    Returns:
        str
    """
    d = item.to_dict() if hasattr(item, "to_dict") else dict(item)
    args = [repr(a) for a in d.get("args", [])] + [f"{k}={v!r}" for k, v in (d.get("kwargs") or {}).items()]
    return f"{d.get('name', '?')}({', '.join(args)})"


def _qserver_status(RM):
    try:
        st = RM.status()
        return {k: st.get(k) for k in QSERVER_STATUS_KEYS}
    except Exception as exc:
        return {"error": f"status not available: {exc}"}


def watch_qserver(state, RM, poll_s=QSERVER_POLL_S):
    """
    Log QServer submissions from this session and finished QServer items.

    Args:
        state: from start_scan_log()
        RM: the session's REManagerAPI (None: nothing to watch)
        poll_s: seconds between plan-history checks
    """
    if state is None or RM is None:
        print("[SCAN LOG] no RM in this session; QServer plans are not logged")
        return
    state.update(RM=RM, submitted={}, stop_event=threading.Event(), wrapped=[])

    # 1. wrap item_add / item_execute on this RM object (call sites unchanged)
    for method in ("item_add", "item_execute"):
        original = getattr(RM, method)

        def wrapper(item, *args, _original=original, _method=method, **kwargs):
            status = _qserver_status(RM)
            try:
                before = take_snapshot(state)
            except Exception as exc:
                before = None
                print(f"[SCAN LOG] beamline snapshot failed: {exc}")
            response = _original(item, *args, **kwargs)
            try:
                _log_submission(state, _method, item, status, response, before)
            except Exception as exc:
                print(f"[SCAN LOG] QServer submission not logged: {exc}")
            return response
        setattr(RM, method, wrapper)
        state["wrapped"].append(method)

    # 2. history watcher: items already in the history are not logged again
    try:
        state["seen"] = {i.get("item_uid") for i in RM.history_get().get("items", [])}
        state["history_uid"] = RM.status().get("plan_history_uid")
    except Exception as exc:
        print(f"[SCAN LOG] QServer history not available yet: {exc}")
        state["seen"], state["history_uid"] = None, None
    state["qs_thread"] = threading.Thread(target=_watch_history, args=(state, poll_s), name="qserver_history",
                                          daemon=True)
    state["qs_thread"].start()
    print("[SCAN LOG] logging QServer submissions and finished items")


def _log_submission(state, method, item, status, response, before=None):
    d = item.to_dict() if hasattr(item, "to_dict") else dict(item)
    uid = ((response or {}).get("item") or {}).get("item_uid")
    mode = "run now" if method == "item_execute" else "queued"
    ok = (response or {}).get("success", False)
    script = item_script(item)
    if uid:
        state["submitted"][uid] = {"script": script, "time": datetime.datetime.now().isoformat(timespec="seconds")}
    rows = [("script", script), ("mode", mode), ("item_uid", uid or "-"), ("accepted", ok),
            ("reply", (response or {}).get("msg") or "-"), ("queue_size_after", (response or {}).get("qsize"))]
    rows += [(f"qserver.{k}", v) for k, v in status.items()]
    gui_activity_log.log_event(state["log"], "qserver_submit", f"QSERVER {mode}: {d.get('name', '?')}",
                               table=_table(rows, format_snapshot("beamline at submission", before)),
                               script=script, item_uid=uid, accepted=ok)
    _append(state, {"event": "qserver_submit", "time": datetime.datetime.now().isoformat(timespec="seconds"),
                    "mode": mode, "item_uid": uid, "accepted": ok, "script": script, "item": d,
                    "reply": response, "qserver_status": status, "beamline_at_submission": before})


def _watch_history(state, poll_s):
    RM = state["RM"]
    while not state["stop_event"].wait(poll_s):
        try:
            history_uid = RM.status().get("plan_history_uid")
            if history_uid == state["history_uid"]:
                continue
            items = RM.history_get().get("items", [])
            state["history_uid"] = history_uid
            if state["seen"] is None:  # QServer was down at start: take this history as the baseline
                state["seen"] = {i.get("item_uid") for i in items}
                continue
            for item in items:
                if item.get("item_uid") not in state["seen"]:
                    state["seen"].add(item.get("item_uid"))
                    _log_finished(state, item)
        except Exception as exc:
            print(f"[SCAN LOG] QServer history check failed: {exc}")


def _log_finished(state, item):
    try:
        seen = take_snapshot(state)
    except Exception as exc:
        seen = None
        print(f"[SCAN LOG] beamline snapshot failed: {exc}")
    result = item.get("result") or {}
    uid = item.get("item_uid")
    ours = state["submitted"].pop(uid, None)
    t0, t1 = result.get("time_start"), result.get("time_stop")
    fmt = lambda t: datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else "-"
    status = result.get("exit_status", "?")
    rows = [("script", item_script(item)), ("item_uid", uid), ("exit_status", status),
            ("scan_ids", result.get("scan_ids") or "-"), ("start", fmt(t0)), ("stop", fmt(t1)),
            ("duration", f"{(t1 - t0) / 60:.2f} min" if t0 and t1 else "-"),
            ("submitted_from_this_gui", f"yes, at {ours['time']}" if ours else "no"),
            ("message", result.get("msg") or "-")]
    traceback_text = result.get("traceback") or ""
    gui_activity_log.log_event(state["log"], "qserver_done",
                               f"QSERVER {status}: {item.get('name', '?')} (scans {result.get('scan_ids') or '-'})",
                               table=_table(rows, format_snapshot("beamline when finish seen", seen)),
                               item_uid=uid, exit_status=status,
                               scan_ids=result.get("scan_ids"), traceback=traceback_text)
    _append(state, {"event": "qserver_done", "time": fmt(t1), "item_uid": uid, "script": item_script(item),
                    "exit_status": status, "scan_ids": result.get("scan_ids"), "run_uids": result.get("run_uids"),
                    "time_start": fmt(t0), "time_stop": fmt(t1), "msg": result.get("msg"),
                    "traceback": traceback_text, "submitted_from_this_gui": bool(ours), "item": item,
                    "beamline_when_finish_seen": seen})


def _unwatch_qserver(state):
    RM = state.get("RM")
    if RM is None:
        return
    state["stop_event"].set()
    for method in state.get("wrapped", []):
        try:
            delattr(RM, method)  # the instance attribute hides the class method; removing it restores it
        except AttributeError:
            pass
    state["RM"] = None
