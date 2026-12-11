"""Scan autolog: record every RunEngine run (fly scans and other RE plans) with all its parameters and scan ID.

Subscribes to the RunEngine documents, so the scan ID is the one bluesky assigns when the run starts, and adds a
RunEngine preprocessor that sees every RE(plan) call: from the plan generator it rebuilds the call that was run
(function name and arguments, e.g. "fly2dpd(dets=[fs, xspress3], ...)"). The GUI can add its own context for the
next run (fly scans: the plan line and Scan Info text); otherwise the last GUI click (within GUI_ACTION_S) is noted.
For each run:
    start -> Log-tab entry with a table of scan ID, plan, RE script, GUI context, all plan / metadata parameters
    stop  -> Log-tab entry with exit status, events and duration
Both are also appended at once to LOG_DIR/<YYYY-MM-DD>/scans_<YYYY-MM-DD>.jsonl (one JSON line per start/stop),
the source for an automatic logbook. Runs from QServer (a separate process) are not seen here.

Example:
    state = start_scan_log(activity_log, RE)
    ...
    stop_scan_log(state)
"""
import datetime
import json
import os
import re
import time

import gui_activity_log

SKIP_KEYS = {"uid", "time", "scan_id", "plan_name", "plan_args", "hints", "versions"}  # shown separately / noise
TABLE_SKIP_KEYS = {"plan_pattern_args"}  # repeats the plan arguments; kept in the scans file only
OPHYD_REPR = re.compile(r"\w+\(prefix='[^']*', name='([^']+)'[^)]*\)")  # "EpicsMotor(prefix=..., name='dssx', ...)"
MAX_VALUE_CHARS = 150
GUI_ACTION_S = 10  # a GUI click this recent before a run is recorded as what started it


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


def start_scan_log(activity_log, RE, log_dir=None):
    """
    Subscribe to the RunEngine and log every run.

    Args:
        activity_log: state from gui_activity_log.start_activity_log()
        RE: the bluesky RunEngine of this session (None: nothing to subscribe to)
        log_dir: top folder for scans_<date>.jsonl (default gui_activity_log.LOG_DIR)

    Returns:
        state dict (pass to stop_scan_log), or None if there is no RunEngine
    """
    if RE is None:
        print("[SCAN LOG] no RunEngine in this session; scans are not logged")
        return None
    state = {"RE": RE, "log": activity_log, "log_dir": log_dir or gui_activity_log.LOG_DIR, "runs": {},
             "re_script": None, "gui_context": None}

    def preprocessor(plan):
        # Every RE(...) call: note the call; every run it produces (also multi-run plans) gets it.
        try:
            state["re_script"] = plan_call(plan)
        except Exception as exc:
            state["re_script"] = None
            print(f"[SCAN LOG] cannot describe the plan: {exc}")
        return plan
    state["preprocessor"] = preprocessor
    RE.preprocessors.insert(0, preprocessor)  # first, so it sees the plan as the caller passed it

    def on_document(name, doc):
        try:
            if name == "start":
                _on_start(state, doc)
            elif name == "stop":
                _on_stop(state, doc)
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
    gui_activity_log.log_event(state["log"], "scan_start", f"SCAN {sid} started: {plan}", table=format_table(rows),
                               scan_id=sid, plan=plan, uid=doc.get("uid"), **context)
    _append(state, {"event": "start", "scan_id": sid, "plan": plan, "uid": doc.get("uid"),
                    "time": rows[2][1], **context, "plan_args": doc.get("plan_args"),
                    "metadata": {k: v for k, v in doc.items() if k not in SKIP_KEYS}})


def _on_stop(state, doc):
    run = state["runs"].pop(doc.get("run_start"), {"scan_id": "?", "plan": "?", "t0": doc.get("time", time.time())})
    duration_s = doc.get("time", time.time()) - run["t0"]
    events = sum((doc.get("num_events") or {}).values())
    rows = [("scan_id", run["scan_id"]), ("plan", run["plan"]), ("exit_status", doc.get("exit_status")),
            ("reason", doc.get("reason") or "-"), ("events", events), ("duration", f"{duration_s / 60:.2f} min")]
    status = doc.get("exit_status", "?")
    gui_activity_log.log_event(state["log"], "scan_stop", f"SCAN {run['scan_id']} {status}: {run['plan']}",
                               table=format_table(rows), scan_id=run["scan_id"], exit_status=status)
    _append(state, {"event": "stop", "scan_id": run["scan_id"], "plan": run["plan"], "uid": doc.get("run_start"),
                    "time": datetime.datetime.fromtimestamp(doc.get("time", time.time())).isoformat(timespec="seconds"),
                    "exit_status": status, "reason": doc.get("reason"), "num_events": doc.get("num_events"),
                    "duration_s": round(duration_s, 1)})


def stop_scan_log(state):
    """Unsubscribe from the RunEngine and remove the preprocessor."""
    if state is not None:
        try:
            state["RE"].unsubscribe(state["token"])
            if state["preprocessor"] in state["RE"].preprocessors:
                state["RE"].preprocessors.remove(state["preprocessor"])
        except Exception as exc:
            print(f"[SCAN LOG] unsubscribe failed: {exc}")
