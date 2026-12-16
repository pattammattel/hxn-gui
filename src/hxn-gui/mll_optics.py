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
    # 1. all motors must be at the focused position (0) before anything moves
    targets = out_targets(params, groups)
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
        m.move(targets[name], wait=True, timeout=params["move_timeout_s"])
        final[name] = m.position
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
            motor.move(0, wait=True, timeout=params["move_timeout_s"])
        except Exception as exc:  # stalled, stopped, timeout: count it as a failed try
            last_error = exc
        pos = motor.position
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
