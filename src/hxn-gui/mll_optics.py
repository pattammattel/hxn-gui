"""MLL optics (OSA, beamstop, lenses) IN/OUT through ophyd, without the RunEngine, in a background thread.

The focused (IN) position of every MLL optic motor is 0. Moving in and out does not bring a motor back
exactly, so:
    OUT: every motor must read within zero_tolerance_um (10 um) of 0. That reading is set as the new 0
         (set_current_position, as zero_mll_optics in the profile) and the motor moves to its out position.
         A motor further away is NOT moved (it would mean moving the optics away from the focus) and the
         failure is reported.
    IN:  refused if any motor already reads within zero_tolerance_um of 0 (already IN). Otherwise move to 0
         and check the readback is within in_tolerance_um (1 um); up to in_tries (3) tries, then report the
         failure. The out position itself does not need to be accurate.
Refusals (nothing moved) raise Refused, so the GUI can show a plain warning instead of an error report.

Moves are followed on the readback, not on the motor's 'done' (which can come while it still moves): progress
is reported every progress_s, a move ends when the readback reaches the target or stops changing. A motor
whose PV does not answer, or that does not start moving, is stopped and flagged with its ANC350 controller.

Sequences: osa / bs / lens out and in, and the MLL "to cam11 view" / "to nanobeam" sequences of
90-alignment.py (same checks, slit moves and XRF detector moves; motors moved with ophyd).
Motors are looked up by their profile names ("mllbs.bsx") in the bsui namespace.

Example (GUI):
    params = load_optics_config("mll_optics.json")
    reporter = Reporter()
    reporter.message.connect(statusbar.showMessage)
    run_in_thread(lambda report: move_out(globals(), params, ["osa"], report), reporter)
"""
import json
import os
import threading
import time

from qtpy import QtCore


class Refused(ValueError):
    """A move was refused by a safety check before anything moved."""


class Reporter(QtCore.QObject):
    """Hands progress and the result from the worker thread to the GUI thread."""
    message = QtCore.Signal(str)
    done = QtCore.Signal(object)
    failed = QtCore.Signal(object)


def load_optics_config(path):
    """
    Args:
        path: mll_optics.json

    Returns:
        params dict
    """
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def resolve(ns, name):
    """
    Profile object from its name, e.g. "mllbs.bsx" -> ns["mllbs"].bsx.

    Args:
        ns: namespace with the bsui devices (the GUI module globals)
        name: dotted name

    Returns:
        the ophyd object
    """
    first, *rest = name.split(".")
    if first not in ns:
        raise NameError(f"{first} is not defined in this session")
    obj = ns[first]
    for part in rest:
        obj = getattr(obj, part)
    return obj


def controller_of(name):
    """ANC350 controller of a profile motor, e.g. 'ANC350-6' for 'mllbs.bsx' (from anc350.json), or ''."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "anc350.json"), encoding="utf-8") as f:
            controllers = json.load(f)["controllers"]
    except (OSError, ValueError, KeyError):
        return ""
    for ctl in controllers:
        for motor in ctl["motors"]:
            if name == motor.split(" (")[0] or f"= {name})" in motor:
                return ctl["name"]
    return ""


def not_responding(name, what):
    ctl = controller_of(name)
    hint = f" Check {ctl} (IOC and power) on the ANC-350 tab." if ctl else ""
    return f"{name} {what}.{hint}"


def check_responding(motors, params):
    """Raise Refused if a motor's PVs do not answer within connect_timeout_s (nothing is moved then)."""
    silent = []
    for name, m in motors.items():
        wait = getattr(m, "wait_for_connection", None)
        if wait is None:
            continue
        try:
            wait(timeout=params["connect_timeout_s"])
        except Exception:
            silent.append(name)
    if silent:
        raise Refused(" ".join(not_responding(n, "is not responding (PV does not answer)") for n in silent) +
                      " Nothing was moved.")


def follow_move(motor, name, target, tol, params, report):
    """
    Move and follow the readback until it is within tol of target, or has stopped changing.

    Returns:
        final readback

    Raises:
        RuntimeError if the motor does not start moving within start_s, or the move takes over move_timeout_s
        (the motor is stopped first)
    """
    start = motor.position
    motor.move(target, wait=False)
    t0 = last_report = time.time()
    last, last_change, moved = start, t0, False
    while True:
        time.sleep(params["poll_s"])
        pos, now = motor.position, time.time()
        if abs(pos - target) <= tol:
            return pos
        if abs(pos - last) > params["still_um"]:
            last, last_change = pos, now
            moved = moved or abs(pos - start) > params["still_um"]
        if moved and now - last_change >= params["settle_s"]:
            return pos  # stopped short of the target; the caller decides
        problem = None
        if not moved and now - t0 >= params["start_s"]:
            problem = not_responding(name, f"did not move (readback stays at {pos:.2f} um)")
        elif now - t0 >= params["move_timeout_s"]:
            problem = f"{name} still not at {target:g} um after {params['move_timeout_s']} s (at {pos:.2f} um)"
        if problem:
            try:
                motor.stop()
            except Exception:
                pass
            raise RuntimeError(f"{problem} The motor was stopped.")
        if now - last_report >= params["progress_s"]:
            report(f"{name} moving: at {pos:.1f} um, going to {target:g} um")
            last_report = now


def out_targets(params, groups):
    """{motor name: out position} for the groups ("bs", "osa", "lens"), in the order given."""
    return {name: pos for group in groups for name, pos in params["out_positions"][group].items()}


def check_at_zero(ns, params, groups):
    """
    Raise Refused if any motor of the groups reads more than zero_tolerance_um from 0 (focused position).

    Returns:
        {motor name: motor}
    """
    motors = {name: resolve(ns, name) for name in out_targets(params, groups)}
    tol = params["zero_tolerance_um"]
    far = {name: m.position for name, m in motors.items() if abs(m.position) > tol}
    if far:
        listing = ", ".join(f"{name} = {pos:.2f} um" for name, pos in far.items())
        raise Refused(f"Not moved: more than {tol} um from 0 (focused position): {listing}. "
                      "Bring them to 0 first.")
    return motors


def check_not_in(ns, params, groups):
    """
    Raise Refused if any motor of the groups already reads within zero_tolerance_um of 0 (already IN).

    Returns:
        {motor name: motor}
    """
    motors = {name: resolve(ns, name) for name in out_targets(params, groups)}
    tol = params["zero_tolerance_um"]
    near = {name: m.position for name, m in motors.items() if abs(m.position) <= tol}
    if near:
        listing = ", ".join(f"{name} = {pos:+.2f} um" for name, pos in near.items())
        raise Refused(f"Already IN, cannot move: within {tol} um of 0 (focused position): {listing}.")
    return motors


def move_out(ns, params, groups, report):
    """
    Zero the motors (each must read within zero_tolerance_um of 0), then move each to its out position.

    Args:
        ns: namespace with the bsui devices
        params: from load_optics_config()
        groups: list of "bs", "osa", "lens"
        report: callable(str) for progress messages

    Returns:
        {motor name: final position}

    Raises:
        Refused if any motor is too far from 0 (nothing is moved or zeroed then)
    """
    # 1. all motors must answer and be at the focused position (0) before anything moves
    targets = out_targets(params, groups)
    check_responding({n: resolve(ns, n) for n in targets}, params)
    motors = check_at_zero(ns, params, groups)

    # 2. the current reading becomes the new 0
    for name, m in motors.items():
        was = m.position
        m.set_current_position(0)
        report(f"{name} zeroed (read {was:+.2f} um)")

    # 3. move out, one motor at a time
    final = {}
    for i, (name, m) in enumerate(motors.items()):
        if i:
            time.sleep(params["pause_s"])
        final[name] = follow_move(m, name, targets[name], params["out_tolerance_um"], params, report)
        if abs(final[name] - targets[name]) > params["out_tolerance_um"]:
            raise RuntimeError(f"{name} move FAILED: stopped at {final[name]:.1f} um, out position is "
                               f"{targets[name]:g} um")
        report(f"{name} moved to {final[name]:.1f} um (OUT, reached)")
    return final


def move_to_zero(motor, name, params, report):
    """
    Move one motor to 0 and check it is within in_tolerance_um; up to in_tries tries.

    Returns:
        final position

    Raises:
        RuntimeError after the last failed try
    """
    tol, tries = params["in_tolerance_um"], params["in_tries"]
    last_error = None
    for attempt in range(1, tries + 1):
        try:
            pos = follow_move(motor, name, 0, tol, params, report)
        except RuntimeError as exc:
            if "did not move" in str(exc) and attempt == 1:
                raise  # not responding: retrying does not help
            last_error, pos = exc, motor.position
        if abs(pos) <= tol:
            report(f"{name} moved to {pos:+.2f} um (IN, reached on try {attempt})")
            return pos
        report(f"{name} at {pos:+.2f} um after try {attempt} of {tries} (needs within {tol} um of 0)")
    detail = f" Last error: {last_error}" if last_error else ""
    raise RuntimeError(f"{name} move FAILED: at {motor.position:+.2f} um, not within {tol} um of 0 "
                       f"after {tries} tries.{detail}")


def move_in(ns, params, groups, report):
    """
    Move every motor of the groups back to 0 (focused position), one at a time, with retries.
    Refused (nothing moved) if any of them is already IN.

    Args:
        ns: namespace with the bsui devices
        params: from load_optics_config()
        groups: list of "bs", "osa", "lens"
        report: callable(str) for progress messages

    Returns:
        {motor name: final position}
    """
    check_responding({n: resolve(ns, n) for n in out_targets(params, groups)}, params)
    motors = check_not_in(ns, params, groups)
    final = {}
    for i, (name, motor) in enumerate(motors.items()):
        if i:
            time.sleep(params["pause_s"])
        final[name] = move_to_zero(motor, name, params, report)
    return final


def close_c_shutter(params, report, caput=None):
    """Close the C-hutch shutter (as the profile does before moving MLL optics)."""
    if caput is None:
        from epics import caput
    caput(params["c_shutter_pv"], 0)
    report("C shutter closed")


def move_relative(ns, params, steps, report):
    """Move several motors by steps {name: step} at the same time and wait for all."""
    moves = []
    for name, step in steps.items():
        m = resolve(ns, name)
        moves.append((name, m, m.move(m.position + step, wait=False)))
    for name, m, status in moves:
        status.wait(params["move_timeout_s"])
        report(f"{name} moved by {steps[name]:+g} to {m.position:.3f}")


def lens_out(ns, params, report):
    """Lenses OUT; the XRF detector must be clear of the horizontal MLL (as mll_lens_out)."""
    fdet_x = resolve(ns, "fdet1.x").position
    if abs(fdet_x) <= params["lens_out_min_fdet1_x_mm"]:
        raise Refused(f"Not moved: XRF detector too close to the horizontal MLL (fdet1.x = {fdet_x:.2f} mm, "
                         f"needs |x| > {params['lens_out_min_fdet1_x_mm']} mm).")
    return move_out(ns, params, ["lens"], report)


def to_cam11_view(ns, params, report):
    """
    MLL microscope to the cam11 view (as mll_to_cam11_view, without go_det: the GUI runs that afterwards).

    Steps: optics at 0 (checked by move_out) and slits closed -> XRF detector back -> C shutter closed ->
    beamstop, OSA, lenses OUT -> slits opened.
    """
    check_at_zero(ns, params, ["bs", "osa", "lens"])  # before anything moves
    checks = resolve(ns, "do_motor_position_checks")
    slits = {resolve(ns, name): pos for name, pos in params["slit_open_by"].items()}
    try:
        checks(slits, rel_tol_per=300, message_string="Slits are not in closed positions")
    except ValueError as exc:
        raise Refused(str(exc)) from exc

    fdet = resolve(ns, "fdet1.x")
    near, step = params["cam11"]["fdet1_near_mm"], params["cam11"]["fdet1_step_mm"]
    if abs(fdet.position) < near:
        fdet.move(fdet.position + step, wait=True, timeout=params["move_timeout_s"])
        report(f"fdet1.x moved by {step:+g} to {fdet.position:.3f} mm")
        time.sleep(params["pause_s"])
    if abs(fdet.position) <= near - 0.1:
        raise RuntimeError(f"Fluorescence detector motion failed (fdet1.x = {fdet.position:.2f} mm)")

    close_c_shutter(params, report, ns.get("caput"))
    final = move_out(ns, params, ["bs", "osa", "lens"], report)
    move_relative(ns, params, params["slit_open_by"], report)
    return final


def to_nanobeam(ns, params, report):
    """
    MLL microscope to nanobeam (as mll_to_nanobeam).

    Steps: optics OUT and slits open (checked) -> C shutter closed -> slits closed -> beamstop, OSA,
    lenses to 0 with retries -> XRF detector forward (if near) -> final slit/optics check.
    """
    checks = resolve(ns, "do_motor_position_checks")
    targets = out_targets(params, ["bs", "osa", "lens"])
    before = {resolve(ns, name): pos for name, pos in {**targets, **params["slit_open_by"]}.items()}
    try:
        checks(before, abs_tol=10, message_string="This works only when the optics are in OUT position for safety")
    except ValueError as exc:
        raise Refused(str(exc)) from exc

    close_c_shutter(params, report, ns.get("caput"))
    move_relative(ns, params, {name: -step for name, step in params["slit_open_by"].items()}, report)
    final = move_in(ns, params, ["bs", "osa", "lens"], report)

    nano = params["nanobeam"]
    hx, fdet = resolve(ns, "hmll.hx"), resolve(ns, "fdet1.x")
    if abs(hx.position) >= nano["hx_near_um"]:
        raise RuntimeError(f"HMLL HX motion failed (hx = {hx.position:.2f} um)")
    if abs(fdet.position) <= nano["fdet1_far_mm"]:
        fdet.move(fdet.position + nano["fdet1_step_mm"], wait=True, timeout=params["move_timeout_s"])
        report(f"fdet1.x moved by {nano['fdet1_step_mm']:+g} to {fdet.position:.3f} mm")
    else:
        report(f"fdet1.x left at {fdet.position:.2f} mm (not near the sample)")

    after = {resolve(ns, name): 0 for name in targets}
    after.update({resolve(ns, name): pos for name, pos in nano["slits_after"].items()})
    checks(after, abs_tol=5, message_string="Failed to go to nanobeam position")
    return final


def run_in_thread(task, reporter):
    """
    Run task(report) in a background thread; progress via reporter.message, then reporter.done(result)
    or reporter.failed(exception).

    Returns:
        the started threading.Thread
    """
    def work():
        try:
            result = task(reporter.message.emit)
        except Exception as exc:
            reporter.failed.emit(exc)
        else:
            reporter.done.emit(result)

    thread = threading.Thread(target=work, name="mll_optics", daemon=True)
    thread.start()
    return thread
