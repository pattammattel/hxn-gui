"""Attenuator plots for the Filters tab (pyqtgraph), laid out like the XrayDB web app:
left, transmitted/attenuated fraction vs energy for the inserted filters; right, 1/e length of each filter material.

A toolbar above the plots saves them as an image, copies them to the clipboard, saves the raw data as CSV,
and pops out a copy in its own window that follows the embedded plots.

Example:
    panel = make_attenuation_panel()
    layout.addWidget(panel)
    panel.update_plot({"al_filter": [400], "si_filter": []}, energy_ev=9000)
"""
import os

import numpy as np
import pyqtgraph as pg
from qtpy import QtWidgets
from qtpy.QtCore import Qt

import attenuator_calc as calc

ENERGY_RANGE_EV = (5000, 30000)
ENERGY_STEP_EV = 50
LOG_FLOOR = 1e-30  # keeps the log axis finite for very thick stacks at low energy
PLOT_MIN_HEIGHT = 150  # px; below the attenuator group's height, so the plots never make the page taller


def make_attenuation_panel(banks=calc.FILTER_BANKS, parent=None, allow_popout=True):
    """
    Build the plot panel; call panel.update_plot(inserted, energy_ev, suggested) to redraw.

    Args:
        banks: filter bank definitions, see attenuator_calc.FILTER_BANKS
        parent: optional parent widget
        allow_popout: add a "Pop Out" button that opens a copy in its own window, kept in sync with this panel

    Returns:
        QWidget with a toolbar and the two plots
    """
    panel = QtWidgets.QWidget(parent)
    vbox = QtWidgets.QVBoxLayout(panel)
    vbox.setContentsMargins(0, 0, 0, 0)

    # 1. toolbar
    bar = QtWidgets.QHBoxLayout()
    cb_log = QtWidgets.QCheckBox("Log scale")
    cb_log.setObjectName("cb_atten_plot_log")
    pb_save_img = QtWidgets.QPushButton("Save Image")
    pb_save_img.setObjectName("pb_atten_plot_save_image")
    pb_copy = QtWidgets.QPushButton("Copy to Clipboard")
    pb_copy.setObjectName("pb_atten_plot_copy")
    pb_save_data = QtWidgets.QPushButton("Save Data (CSV)")
    pb_save_data.setObjectName("pb_atten_plot_save_data")
    for w in (cb_log, pb_save_img, pb_copy, pb_save_data):
        bar.addWidget(w)
    pb_popout = None
    if allow_popout:
        pb_popout = QtWidgets.QPushButton("Pop Out")
        pb_popout.setObjectName("pb_atten_plot_popout")
        bar.addWidget(pb_popout)
    bar.addStretch()
    vbox.addLayout(bar)

    # 2. plots
    plots = pg.GraphicsLayoutWidget()
    plots.setBackground("w")
    # Ignored: the plots fill whatever height the tab has instead of asking for more (titles/axes/legends
    # otherwise raise the minimum height of the whole Data Acquisition page).
    plots.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Ignored)
    plots.setMinimumHeight(PLOT_MIN_HEIGHT)
    vbox.addWidget(plots)
    p_trans = plots.addPlot()
    legend = p_trans.addLegend(offset=(-10, 10))  # top right: curves start at the left edge
    p_trans.showGrid(x=True, y=True, alpha=0.3)
    p_trans.setLabel("bottom", "Energy (eV)")
    p_trans.setLabel("left", "fraction")  # short: the plots can be only ~150 px tall
    c_trans = p_trans.plot(pen=pg.mkPen("#1f77b4", width=2), name="transmitted")
    c_att = p_trans.plot(pen=pg.mkPen("#ff7f0e", width=2), name="attenuated")
    c_sugg = p_trans.plot(pen=pg.mkPen("#2ca02c", width=2, style=Qt.DashLine))
    p_len = plots.addPlot(title="1/e length")
    p_len.addLegend(offset=(10, 10))
    p_len.showGrid(x=True, y=True, alpha=0.3)
    p_len.setLabel("bottom", "Energy (eV)")
    p_len.setLabel("left", "1/e length (µm)")
    colors = ("#1f77b4", "#d62728", "#9467bd", "#8c564b")
    c_len = [p_len.plot(pen=pg.mkPen(c, width=2), name=b["material"]) for c, b in zip(colors, banks.values())]
    markers = [pg.InfiniteLine(angle=90, pen=pg.mkPen("k", style=Qt.DotLine)) for _ in (p_trans, p_len)]
    for p, m in zip((p_trans, p_len), markers):
        p.addItem(m)

    state = {"inserted": None, "energy_ev": None, "suggested": None, "curves": None,
             "dir": os.path.expanduser("~"), "popups": []}

    def update_plot(inserted, energy_ev=None, suggested=None):
        """Redraw for a filter combination; energy_ev marks the beam energy, suggested is drawn dashed."""
        for popup in state["popups"]:  # pop-out copies follow the embedded panel
            popup.update_plot(inserted, energy_ev, suggested)
        curves = calc.attenuation_curves(inserted, ENERGY_RANGE_EV, ENERGY_STEP_EV, suggested, banks)
        state.update(inserted=inserted, energy_ev=energy_ev, suggested=suggested, curves=curves)
        e = curves["energy_eV"]
        c_trans.setData(e, np.clip(curves["transmitted"], LOG_FLOOR, 1))
        c_att.setData(e, curves["attenuated"])
        legend.removeItem(c_sugg)
        if suggested is not None:
            c_sugg.setData(e, np.clip(curves["suggested_transmitted"], LOG_FLOOR, 1))
            legend.addItem(c_sugg, f"suggested: {calc.describe(suggested, banks)}")
        else:
            c_sugg.setData([], [])
        for curve, bank in zip(c_len, banks.values()):
            curve.setData(e, curves[f"{bank['material']}_1e_length_um"])
        title = calc.describe(inserted, banks)
        if energy_ev:
            title += f": T = {calc.stack_transmission(inserted, energy_ev, banks):.3g} at {energy_ev / 1000:.3f} keV"
        p_trans.setTitle(title)
        for m in markers:
            m.setVisible(bool(energy_ev))
            if energy_ev:
                m.setValue(energy_ev)

    def set_log(on):
        # The attenuated curve is ~1 on a log axis and hides the transmitted one, so only show it in linear.
        c_att.setVisible(not on)
        if on:
            legend.removeItem(c_att)
        else:
            legend.addItem(c_att, "attenuated")
        p_trans.setLogMode(y=on)
        p_trans.enableAutoRange()

    def ask_path(title, filters, suffix):
        name = f"attenuation_{calc.describe(state['inserted'] or {}, banks)}".replace(" ", "").replace(",", "_")
        name = name.replace("µm", "um").replace("+", "-")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(panel, title, os.path.join(state["dir"], name + suffix), filters)
        if path:
            state["dir"] = os.path.dirname(path)
        return path

    def save_image():
        path = ask_path("Save Attenuation Plot", "PNG (*.png);;JPEG (*.jpg);;All (*)", ".png")
        if path and not plots.grab().save(path):
            QtWidgets.QMessageBox.warning(panel, "Save Image", f"Could not save {path}")
        elif path:
            print(f"[ATTEN] plot saved -> {path}")

    def copy_image():
        QtWidgets.QApplication.clipboard().setPixmap(plots.grab())
        print("[ATTEN] plot copied to clipboard")

    def save_data():
        if state["curves"] is None:
            return
        path = ask_path("Save Attenuation Data", "CSV (*.csv);;All (*)", ".csv")
        if not path:
            return
        try:
            calc.save_curves_csv(path, state["curves"], state["inserted"], state["energy_ev"], state["suggested"], banks)
        except OSError as exc:
            QtWidgets.QMessageBox.warning(panel, "Save Data", f"Could not save {path}: {exc}")

    def pop_out():
        # Top-level window (no parent) so it can be moved to another screen; deleted when closed.
        popup = make_attenuation_panel(banks, allow_popout=False)
        popup.setWindowTitle("Attenuator Transmission")
        popup.setAttribute(Qt.WA_DeleteOnClose)
        popup.resize(1200, 550)
        state["popups"].append(popup)
        popup.destroyed.connect(lambda *_: state["popups"].remove(popup) if popup in state["popups"] else None)
        if state["curves"] is not None:
            popup.update_plot(state["inserted"], state["energy_ev"], state["suggested"])
        popup.findChild(QtWidgets.QCheckBox, "cb_atten_plot_log").setChecked(cb_log.isChecked())
        popup.show()

    cb_log.toggled.connect(set_log)
    pb_save_img.clicked.connect(save_image)
    pb_copy.clicked.connect(copy_image)
    pb_save_data.clicked.connect(save_data)
    if pb_popout is not None:
        pb_popout.clicked.connect(pop_out)
    panel.update_plot = update_plot
    return panel
