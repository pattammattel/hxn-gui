"""Start the auto-beamline-notetaker (separate repo, own pixi environment) on the activity log.

The notetaker runs as its own program, so the GUI never waits for it and the two environments do not mix:
    pixi run --manifest-path <repo>/pixi.toml python -m notetaker <current log> --collect <log root>
        --out-dir <notes folder> --link-images --image-dir ...
It makes one notebook per proposal (all GUI sessions, so it continues after a restart), or per day for
alignment time / no proposal, named e.g. notes_proposal_312345.html.
If pixi is not found, the GUI's own Python runs it from the repo folder (it needs only the standard library).

Two ways (see hxn_gui_v3.py):
    "Make beamline notes" button and the refresh timer: run in a background thread (button: then open them)
    GUI close / restart: start it detached, so it finishes after the GUI has gone

Example:
    params = load_launcher_config("notetaker.json")
    run_notes(params, "/nsls2/.../hxn_gui_20261215_103056.jsonl")   # -> (ok, notes path, output)
"""
import json
import os
import shutil
import subprocess
import sys


def make_relay(parent=None):
    """QObject whose signal done(ok, notes path, output) hands the result to the GUI thread."""
    from qtpy import QtCore

    class NotesRelay(QtCore.QObject):
        done = QtCore.Signal(bool, str, str)

    return NotesRelay(parent)


def load_launcher_config(path):
    """
    Args:
        path: notetaker.json

    Returns:
        params dict
    """
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def notes_dir(params):
    """
    Folder for the notebooks: output_dir, or fallback_output_dir if it cannot be written.

    Returns:
        str folder (created)
    """
    for folder in (params["output_dir"], params["fallback_output_dir"]):
        folder = os.path.expanduser(folder)
        try:
            os.makedirs(folder, exist_ok=True)
            if os.access(folder, os.W_OK):
                return folder
        except OSError as exc:
            print(f"[NOTES] cannot use {folder}: {exc}")
    raise OSError(f"No writable folder for notes ({params['output_dir']} or {params['fallback_output_dir']})")


def notebook_from_output(output):
    """The notebook path printed by the notetaker ('[NOTES] notebook -> <path>'), or ''."""
    for line in reversed(output.splitlines()):
        if line.startswith("[NOTES] notebook -> "):
            return line[len("[NOTES] notebook -> "):].strip()
    return ""


def build_command(params, log_path, out_dir):
    """
    Command line and working folder for the notetaker: this session's log, the other logs of the same
    notebook (from the log root, <root>/<date>/<log>), written to out_dir.

    Returns:
        (list of arguments, working folder)

    Raises:
        FileNotFoundError if the notetaker repo is not there
    """
    repo = os.path.expanduser(params["repo"])
    if not os.path.isfile(os.path.join(repo, "notetaker", "__main__.py")):
        raise FileNotFoundError(f"auto-beamline-notetaker not found in {repo} (set 'repo' in notetaker.json)")
    log_root = os.path.dirname(os.path.dirname(os.path.abspath(log_path)))
    args = ["-m", "notetaker", log_path, "--collect", log_root, "--out-dir", out_dir,
            "--days", str(params.get("collect_days", 30))]
    if params.get("link_images", True):
        args.append("--link-images")
    for folder in params.get("image_dirs", []):
        args += ["--image-dir", folder]
    pixi = shutil.which(params.get("pixi") or "pixi")
    manifest = os.path.join(repo, "pixi.toml")
    if pixi and os.path.isfile(manifest):
        return [pixi, "run", "--manifest-path", manifest, "python"] + args, repo
    return [sys.executable] + args, repo


def run_notes(params, log_path):
    """
    Make the notes and wait for them (call from a background thread).

    Args:
        params: from load_launcher_config()
        log_path: saved activity log (.jsonl)

    Returns:
        (True, notes path, program output) or (False, notes path or "", error text)
    """
    try:
        command, folder = build_command(params, log_path, notes_dir(params))
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=params["timeout_s"])
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)
    output = (done.stdout + done.stderr).strip()
    out_path = notebook_from_output(output)
    if done.returncode != 0 or not out_path or not os.path.isfile(out_path):
        return False, out_path, output or f"notetaker exited with code {done.returncode}"
    return True, out_path, output


def start_notes_detached(params, log_path):
    """
    Start the notetaker and do not wait (GUI closing): it keeps running after the GUI exits.

    Returns:
        notes folder, or None if it could not be started
    """
    try:
        out_path = notes_dir(params)
        command, folder = build_command(params, log_path, out_path)
        subprocess.Popen(command, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[NOTES] not started: {exc}")
        return None
    print(f"[NOTES] making notes in the background -> {out_path}")
    return out_path
