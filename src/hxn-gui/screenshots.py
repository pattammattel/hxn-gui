"""Screenshots of the beamline displays, without the system screenshot tool.

Displays are numbered left to right (1, 2, 3, ...). Qt grabs each screen directly (X11). Where Qt cannot read
the screen (Wayland returns black images) the whole desktop is taken with gnome-screenshot and the display
is cropped from it.

Files: <folder>/<prefix>_<dd-mm-YYYY-HH-MM-SS>.png, folder created if needed (fallback ~/screenshots).

Example:
    path = take_screenshot(1, prefix="Radiation_survey_step_9")   # display 1
    path = take_screenshot(None)                                  # all displays stacked vertically
"""
import datetime
import os
import re
import shutil
import subprocess
import tempfile

from qtpy import QtCore, QtGui, QtWidgets

SCREENSHOT_DIR = "/data/users/current_user/screenshots"
FALLBACK_SCREENSHOT_DIR = os.path.expanduser("~/screenshots")


def list_displays():
    """
    Connected screens, left to right (then top to bottom).

    Returns:
        list of QScreen; display n is list_displays()[n - 1]
    """
    return sorted(QtWidgets.QApplication.screens(), key=lambda s: (s.geometry().x(), s.geometry().y()))


def _is_blank(image):
    """True if the image is null or all black (what Qt returns where it cannot read the screen, e.g. Wayland)."""
    if image.isNull():
        return True
    small = image.scaled(64, 64).convertToFormat(QtGui.QImage.Format.Format_RGB32)
    return all(QtGui.QColor(small.pixel(x, y)).value() < 8 for x in range(64) for y in range(64))


def _desktop_with_gnome_screenshot():
    """Whole desktop via gnome-screenshot, as a QImage (None if the tool is missing or fails)."""
    tool = shutil.which("gnome-screenshot")
    if tool is None:
        return None
    path = os.path.join(tempfile.mkdtemp(), "desktop.png")
    try:
        subprocess.run([tool, "--file", path], check=True, timeout=30)
        image = QtGui.QImage(path)
        return None if image.isNull() else image
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"[SCREENSHOT] gnome-screenshot failed: {exc}")
        return None
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def grab_display(display=None):
    """
    Image of one display, or of all displays side by side.

    Args:
        display: 1-based number from the left, or None for all displays

    Returns:
        QImage

    Raises:
        ValueError if the display does not exist; RuntimeError if the screen cannot be read
    """
    screens = list_displays()
    if display is not None and not 1 <= display <= len(screens):
        raise ValueError(f"Display {display} is not connected ({len(screens)} display(s) found).")
    chosen = screens if display is None else [screens[display - 1]]
    area = chosen[0].geometry()
    for s in chosen[1:]:
        area = area.united(s.geometry())

    # 1. Qt: grab each screen and paste it at its place on the desktop
    ratio = chosen[0].devicePixelRatio()
    canvas = QtGui.QImage(int(area.width() * ratio), int(area.height() * ratio), QtGui.QImage.Format.Format_RGB32)
    canvas.fill(QtCore.Qt.GlobalColor.black)
    painter = QtGui.QPainter(canvas)
    blank = True
    for s in chosen:
        shot = s.grabWindow(0).toImage()
        blank = blank and _is_blank(shot)
        offset = s.geometry().topLeft() - area.topLeft()
        painter.drawImage(QtCore.QPoint(int(offset.x() * ratio), int(offset.y() * ratio)), shot)
    painter.end()
    if not blank:
        return canvas

    # 2. Wayland etc.: whole desktop from gnome-screenshot, cropped to the display(s)
    desktop = _desktop_with_gnome_screenshot()
    if desktop is None:
        raise RuntimeError("Cannot read the screen (Wayland session without gnome-screenshot?).")
    virtual = screens[0].virtualGeometry()
    scale = desktop.width() / max(virtual.width(), 1)
    crop = QtCore.QRect(int((area.x() - virtual.x()) * scale), int((area.y() - virtual.y()) * scale),
                        int(area.width() * scale), int(area.height() * scale))
    return desktop.copy(crop)


def _stack_displays(image, screens):
    """Stack the captured displays from left to right, without resizing them."""
    area = screens[0].geometry()
    for screen in screens[1:]:
        area = area.united(screen.geometry())
    scale_x = image.width() / area.width()
    scale_y = image.height() / area.height()
    crops = []
    for screen in screens:
        geometry = screen.geometry()
        left = round((geometry.x() - area.x()) * scale_x)
        top = round((geometry.y() - area.y()) * scale_y)
        right = round((geometry.x() - area.x() + geometry.width()) * scale_x)
        bottom = round((geometry.y() - area.y() + geometry.height()) * scale_y)
        crops.append(image.copy(left, top, right - left, bottom - top))

    stacked = QtGui.QImage(max(crop.width() for crop in crops), sum(crop.height() for crop in crops),
                           QtGui.QImage.Format.Format_RGB32)
    stacked.fill(QtCore.Qt.GlobalColor.black)
    painter = QtGui.QPainter(stacked)
    y = 0
    for crop in crops:
        painter.drawImage(0, y, crop)
        y += crop.height()
    painter.end()
    return stacked


def grab_stacked():
    """All displays stacked vertically (leftmost first, no resizing) as a QImage; easy to paste into notes."""
    return _stack_displays(grab_display(None), list_displays())


def screenshot_path(prefix="", folder=SCREENSHOT_DIR, display=None):
    """
    File path for a new screenshot; the folder is created (fallback FALLBACK_SCREENSHOT_DIR if not writable).

    Args:
        prefix: optional name, e.g. "sample_A" (characters unsafe in file names become '_')
        folder: target folder
        display: display number (added to the name) or None for all

    Returns:
        str path ending in .png
    """
    prefix = re.sub(r"[^\w.-]+", "_", prefix.strip()).strip("_")
    parts = [p for p in (prefix, f"display{display}" if display else "", f"{datetime.datetime.now():%d-%m-%Y-%H-%M-%S}") if p]
    name = "_".join(parts) + ".png"
    for target in (folder, FALLBACK_SCREENSHOT_DIR):
        try:
            os.makedirs(target, exist_ok=True)
            if os.access(target, os.W_OK):
                return os.path.join(target, name)
        except OSError as exc:
            print(f"[SCREENSHOT] cannot use {target}: {exc}")
    raise OSError(f"No writable screenshot folder ({folder} or {FALLBACK_SCREENSHOT_DIR})")


def take_screenshot(display=None, prefix="", folder=SCREENSHOT_DIR, copy_to_clipboard=True):
    """
    Save a screenshot of one display (or all stacked vertically) as PNG and copy it to the clipboard.

    Args:
        display: 1-based display number from the left, or None for all displays
        prefix: optional file-name prefix
        folder: target folder (created if needed)
        copy_to_clipboard: also put the image on the clipboard

    Returns:
        str path of the saved file
    """
    image = grab_stacked() if display is None else grab_display(display)
    path = screenshot_path(prefix, folder, display)
    if not image.save(path):
        raise OSError(f"Could not write {path}")
    if copy_to_clipboard:
        QtWidgets.QApplication.clipboard().setImage(image)
    print(f"[SCREENSHOT] {'all displays' if display is None else f'display {display}'} "
          f"({image.width()}x{image.height()}) -> {path}")
    return path
