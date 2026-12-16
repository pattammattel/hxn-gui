"""Ask at GUI start what this session is: alignment / maintenance / beamline time, or a user experiment.

Step 1: two buttons, "Alignment / maintenance / beamline time" or "User experiment (proposal)".
Alignment: asks who is working (default "HXN staff"); the previous user's proposal and PI are not used.
Step 2 (user experiment): shows the proposal now set in the bluesky session (RE.md), a field for the proposal
number (filled from RE.md when known), and "Use this proposal" / "I'll add it later". With a number, the
proposal details are looked up (NSLS-II proposal API, get_proposal_info); "later" leaves the fields empty
until someone fills them in the User Setup tab.

Example:
    choice = ask_session_type(main_window, RE.md, get_proposal_info)
    # {"session_type": "user", "proposal_num": "312345", "proposal_info": {...} or None, "operator": "", "note": "..."}
"""
import re

from qtpy import QtWidgets

import notes_details

ALIGNMENT_LABEL = "Alignment / maintenance / beamline time"
DEFAULT_OPERATOR = "HXN staff"


def describe_md(re_md):
    """
    What the bluesky session says about the current proposal.

    Returns:
        (proposal number or "", one line for the dialog)
    """
    context = notes_details.proposal_context({}, None, re_md)
    parts = [f"proposal {context['proposal_num']}" if context["proposal_num"] else "",
             context["title"], f"PI {context['pi']}" if context["pi"] else "",
             f"sample {context['sample_or_title']}" if context["sample_or_title"] else ""]
    text = " · ".join(p for p in parts if p)
    return context["proposal_num"], (f"In the bluesky session now: {text}" if text
                                     else "No proposal is set in the bluesky session.")


def look_up(number, fetch):
    """
    Proposal details for a 6-digit number (None if the lookup fails; the number is kept anyway).

    Returns:
        (info dict or None, note for the log)
    """
    try:
        info = fetch(number) if fetch else None
    except Exception as exc:  # no network, unknown proposal, ...
        return None, f"proposal {number}: details could not be looked up ({exc})"
    if not info:
        return None, f"proposal {number}: details could not be looked up"
    return info, f"proposal {number}: {info.get('title', '')} (PI {info.get('pi_lastname') or '?'})"


def ask_session_type(parent, re_md=None, fetch=None):
    """
    The two questions at GUI start.

    Args:
        parent: main window (dialog parent)
        re_md: RE.md of the bsui session (or None)
        fetch: get_proposal_info(number) -> dict or None

    Returns:
        {"session_type": "alignment" / "user", "proposal_num": str, "proposal_info": dict or None,
         "operator": who works (alignment only), "note": str}
    """
    # 1. alignment or user experiment
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle("HXN GUI: what is this session?")
    box.setIcon(QtWidgets.QMessageBox.Question)
    box.setText("What is this session for?\n\nThis is saved in the activity log and decides the title of the "
                "beamline notes.")
    align = box.addButton(ALIGNMENT_LABEL, QtWidgets.QMessageBox.AcceptRole)
    user = box.addButton("User experiment (proposal)", QtWidgets.QMessageBox.AcceptRole)
    box.setDefaultButton(user)
    box.exec_()
    if box.clickedButton() is align:
        name, ok = QtWidgets.QInputDialog.getText(parent, "HXN GUI: who is working?",
                                                  "Name(s) of the people working at the beamline:",
                                                  QtWidgets.QLineEdit.Normal, DEFAULT_OPERATOR)
        operator = (name.strip() if ok else "") or DEFAULT_OPERATOR
        return {"session_type": "alignment", "proposal_num": "", "proposal_info": None, "operator": operator,
                "note": f"{ALIGNMENT_LABEL.lower()} ({operator})"}

    # 2. which proposal (or later)
    md_number, md_text = describe_md(re_md)
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle("HXN GUI: proposal")
    layout = QtWidgets.QVBoxLayout(dialog)
    layout.addWidget(QtWidgets.QLabel(md_text))
    layout.addWidget(QtWidgets.QLabel("Proposal number (6 digits):"))
    field = QtWidgets.QLineEdit(md_number)
    field.setPlaceholderText("e.g. 312345")
    layout.addWidget(field)
    buttons = QtWidgets.QDialogButtonBox()
    use = buttons.addButton("Use this proposal", QtWidgets.QDialogButtonBox.AcceptRole)
    later = buttons.addButton("I'll add it later", QtWidgets.QDialogButtonBox.RejectRole)
    use.clicked.connect(dialog.accept)
    later.clicked.connect(dialog.reject)
    layout.addWidget(buttons)
    while dialog.exec_() == QtWidgets.QDialog.Accepted:
        number = field.text().strip()
        if re.fullmatch(r"\d{6}", number):
            info, note = look_up(number, fetch)
            if info is None:
                QtWidgets.QMessageBox.warning(parent, "Proposal", f"The details of proposal {number} could not be "
                                              "looked up now. The number is kept; load the details later in the "
                                              "User Setup tab.")
            return {"session_type": "user", "proposal_num": number, "proposal_info": info, "operator": "",
                    "note": note}
        QtWidgets.QMessageBox.warning(parent, "Proposal", "The proposal number has 6 digits, e.g. 312345.")
    return {"session_type": "user", "proposal_num": "", "proposal_info": None, "operator": "",
            "note": "user experiment, proposal to be added later"}
