"""Extra details for the activity log, used to write beamline notes: proposal / session type, and XRF plots.

Proposal: the User Setup fields come first; empty fields are filled from the bluesky session metadata (RE.md:
PI, experimenters, sample from setup_new_user(); proposal / data_session / cycle where the NSLS-II tools set
them). The "Alignment / maintenance / beamline time" tick box marks sessions that are not a user experiment.

XRF plots: each Plot / Erf fit / Line center click is one log entry with the scan ID(s), element, monitor and
result; the figures the plot opened are saved as PNG next to the activity log
(<log dir>/<YYYY-MM-DD>/plots/<HHMMSS>_<scan>_<element>_<kind>.png).

Example:
    context = proposal_context({"proposal_num": "312345", "pi": "Doe"}, proposal_info, RE.md)
    before = open_figures()
    plot_data(452233, "Fe", "sclr1_ch4")
    log_xrf_plot(activity_log, "map", [452233], "Fe", "sclr1_ch4", figures_before=before)
"""
import datetime
import os
import re

import gui_activity_log

PLOT_NAMES = {"map": "XRF plot", "erf_fit": "Erf fit (edge)", "line_center": "Line center"}


def proposal_context(fields, proposal_info=None, re_md=None):
    """
    Proposal and session details for the top of the activity log.

    Args:
        fields: User Setup values {"proposal_num", "pi", "experimenters", "sample_or_title"} (may be empty)
        proposal_info: dict from get_proposal_info() if "load from proposal" was used, else None
        re_md: RE.md of the bsui session (or None)

    Returns:
        {"proposal_num", "title", "pi", "cycle", "experimenters", "sample_or_title"} (empty strings where unknown)
    """
    info, md = proposal_info or {}, dict(re_md or {})
    md_proposal = md.get("proposal") if isinstance(md.get("proposal"), dict) else {}

    # 1. proposal number: field, loaded proposal, then the session metadata ('pass-312345')
    number = fields.get("proposal_num") or info.get("proposal_id") or md_proposal.get("proposal_id") or ""
    if not number:
        match = re.search(r"(\d{6})", str(md.get("data_session") or md.get("proposal_id") or ""))
        number = match.group(1) if match else ""

    # 2. the rest, same order of preference
    users = ", ".join(u.get("name", "") for u in info.get("users", []) if u.get("name"))
    context = {
        "proposal_num": str(number),
        "title": info.get("title") or md_proposal.get("title") or "",
        "pi": fields.get("pi") or info.get("pi_lastname") or md_proposal.get("pi_name") or md.get("PI") or "",
        "cycle": info.get("cycle") or md.get("cycle") or "",
        "experimenters": fields.get("experimenters") or users or md.get("experimenters") or "",
        "sample_or_title": fields.get("sample_or_title") or md.get("sample") or "",
    }
    return {k: (v.strip() if isinstance(v, str) else v) for k, v in context.items()}


def open_figures():
    """Numbers of the matplotlib figures open now (to find the ones a plot opens)."""
    import matplotlib.pyplot as plt
    return set(plt.get_fignums())


def save_new_figures(figures_before, label):
    """
    Save the figures opened since figures_before as PNG next to the activity log.

    Args:
        figures_before: from open_figures()
        label: file name part, e.g. "452233_Fe_map"

    Returns:
        list of saved paths
    """
    import matplotlib.pyplot as plt
    new = [n for n in plt.get_fignums() if n not in figures_before]
    if not new:
        return []
    now = datetime.datetime.now()
    safe = re.sub(r"[^\w.-]+", "_", label)
    for top in (gui_activity_log.LOG_DIR, gui_activity_log.FALLBACK_LOG_DIR):
        folder = os.path.join(top, f"{now:%Y-%m-%d}", "plots")
        try:
            os.makedirs(folder, exist_ok=True)
            paths = []
            for i, n in enumerate(new):
                suffix = f"_{i + 1}" if len(new) > 1 else ""
                path = os.path.join(folder, f"{now:%H%M%S}_{safe}{suffix}.png")
                plt.figure(n).savefig(path, dpi=110, bbox_inches="tight")
                paths.append(path)
            return paths
        except OSError as exc:
            print(f"[PLOT LOG] cannot use {top}: {exc}")
    return []


def log_xrf_plot(log, kind, scan_ids, element, monitor, result=None, figures_before=None, where=""):
    """
    One activity-log entry for an XRF plot (kind "plot"), with its saved figures.

    Args:
        log: state from gui_activity_log.start_activity_log()
        kind: "map", "erf_fit" or "line_center"
        scan_ids: list of scan IDs plotted
        element: e.g. "Fe" or "Pt_L"
        monitor: normalization channel, e.g. "sclr1_ch4"
        result: dict of results, e.g. {"edge": 12.3, "fwhm_nm": 85.0} or {"center": 4.2}
        figures_before: from open_figures() before plotting (None: do not save figures)
        where: GUI location of the plot buttons

    Returns:
        the log record
    """
    scans = ", ".join(str(s) for s in scan_ids)
    text = f"{PLOT_NAMES.get(kind, kind)}: scan {scans}, {element}, normalized by {monitor}"
    if result:
        text += " -> " + ", ".join(f"{k} = {v:.4g}" if isinstance(v, (int, float)) else f"{k} = {v}"
                                   for k, v in result.items())
    label = f"{scan_ids[0] if scan_ids else 'scan'}_{element}_{kind}"
    figures = save_new_figures(figures_before, label) if figures_before is not None else []
    gui_activity_log.log_event(log, "plot", text, where, plot=kind,
                               scan_ids=[int(s) for s in scan_ids], element=element, monitor=monitor,
                               result=result or {}, figures=figures)
    return log["records"][-1]
