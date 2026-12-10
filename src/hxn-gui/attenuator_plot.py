"""Pop-up pyqtgraph plot of the attenuator filters, laid out like the XrayDB web app:
left, transmitted/attenuated fraction vs energy for a filter combination; right, 1/e length of each filter material.
"""
import numpy as np
import pyqtgraph as pg
from qtpy import QtWidgets

import attenuator_calc as calc

ENERGY_RANGE_EV = (5000, 30000)
ENERGY_STEP_EV = 50


def make_attenuation_window(inserted, energy_ev=None, suggested=None, energy_range=ENERGY_RANGE_EV,
                            banks=calc.FILTER_BANKS):
    """
    Build the attenuation plot window (call .show() on it).

    Args:
        inserted: dict bank name -> inserted thicknesses (um) to plot, e.g. {"al_filter": [400]}
        energy_ev: beam energy in eV, marked with a vertical line (None: no marker)
        suggested: optional second combination, drawn dashed for comparison
        energy_range: (start, stop) in eV
        banks: filter bank definitions, see attenuator_calc.FILTER_BANKS

    Returns:
        QWidget with the two plots and a log-scale checkbox
    """
    energy = np.arange(energy_range[0], energy_range[1] + ENERGY_STEP_EV, ENERGY_STEP_EV, dtype=float)
    trans = np.clip(calc.stack_transmission(inserted, energy, banks), 1e-30, 1)  # floor keeps the log axis finite

    win = QtWidgets.QWidget()
    win.setWindowTitle("Attenuator Transmission")
    win.resize(1100, 500)
    layout = QtWidgets.QVBoxLayout(win)
    cb_log = QtWidgets.QCheckBox("Log scale (transmission)")
    layout.addWidget(cb_log)
    plots = pg.GraphicsLayoutWidget()
    plots.setBackground("w")
    layout.addWidget(plots)

    # 1. transmitted / attenuated fraction for the combination
    title = calc.describe(inserted, banks)
    if energy_ev:
        title += f": T = {calc.stack_transmission(inserted, energy_ev, banks):.3g} at {energy_ev / 1000:.3f} keV"
    p_trans = plots.addPlot(title=title)
    legend = p_trans.addLegend()
    p_trans.showGrid(x=True, y=True, alpha=0.3)
    p_trans.setLabel("bottom", "Energy (eV)")
    p_trans.setLabel("left", "transmitted / attenuated fraction")
    p_trans.plot(energy, trans, pen=pg.mkPen("#1f77b4", width=2), name="transmitted")
    attenuated = p_trans.plot(energy, 1 - trans, pen=pg.mkPen("#ff7f0e", width=2), name="attenuated")
    if suggested is not None:
        p_trans.plot(energy, np.clip(calc.stack_transmission(suggested, energy, banks), 1e-30, 1),
                     pen=pg.mkPen("#2ca02c", width=2, style=pg.QtCore.Qt.DashLine),
                     name=f"suggested: {calc.describe(suggested, banks)}")

    # 2. 1/e length of each material
    p_len = plots.addPlot(title="1/e length")
    p_len.addLegend()
    p_len.showGrid(x=True, y=True, alpha=0.3)
    p_len.setLabel("bottom", "Energy (eV)")
    p_len.setLabel("left", "1/e length (µm)")
    colors = ("#1f77b4", "#d62728", "#9467bd", "#8c564b")
    for color, bank in zip(colors, banks.values()):
        p_len.plot(energy, calc.attenuation_length_um(bank["material"], bank["density"], energy),
                   pen=pg.mkPen(color, width=2), name=bank["material"])

    if energy_ev:
        for p in (p_trans, p_len):
            p.addItem(pg.InfiniteLine(energy_ev, angle=90, pen=pg.mkPen("k", style=pg.QtCore.Qt.DotLine)))

    def set_log(on):
        # The attenuated curve is ~1 on a log axis and hides the transmitted one, so only show it in linear.
        attenuated.setVisible(not on)
        if on:
            legend.removeItem(attenuated)
        else:
            legend.addItem(attenuated, "attenuated")
        p_trans.setLogMode(y=on)
        p_trans.enableAutoRange()

    cb_log.toggled.connect(set_log)
    return win
