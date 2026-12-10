"""X-ray transmission of the HXN attenuator filters (Al and Si banks), using XrayDB.

T = exp(-mu * t), with mu from xraydb.material_mu (1/cm), as in
https://xraypy.github.io/XrayDB/examples.html#x-ray-attenuation-by-elements

Example:
    inserted = {"al_filter": [400], "si_filter": [110]}
    stack_transmission(inserted, 9000)            # -> 0.0065 at 9 keV
    suggest_filters(1e-2, 9000)[0]                # -> (closest combination, its transmission)
"""
import itertools

import numpy as np
import xraydb

# Filter bank name (ophyd object in the bsui session) -> material and slots, thickest first as in HxnFilterBank.
FILTER_BANKS = {
    "al_filter": {"material": "Al", "density": 2.70, "thicknesses_um": [1600, 800, 400, 200]},
    "si_filter": {"material": "Si", "density": 2.329, "thicknesses_um": [1200, 600, 300, 110]},
}

MIN_TRANSMISSION = 1e-300  # floor so log10 works for very thick stacks


def attenuation_length_um(material, density, energy_ev):
    """
    1/e attenuation length of a material.

    Args:
        material: chemical formula, e.g. "Al"
        density: g/cm^3
        energy_ev: photon energy in eV (float or array)

    Returns:
        1/e length in um (same shape as energy_ev)
    """
    mu_per_cm = xraydb.material_mu(material, energy_ev, density=density)
    return 1e4 / np.asarray(mu_per_cm)


def filter_transmission(material, density, thickness_um, energy_ev):
    """
    Transmitted fraction through one filter.

    Args:
        material: chemical formula, e.g. "Si"
        density: g/cm^3
        thickness_um: filter thickness in um
        energy_ev: photon energy in eV (float or array)

    Returns:
        transmission between 0 and 1 (same shape as energy_ev)
    """
    return np.exp(-thickness_um / attenuation_length_um(material, density, energy_ev))


def stack_transmission(inserted, energy_ev, banks=FILTER_BANKS):
    """
    Transmitted fraction through all inserted filters.

    Args:
        inserted: dict bank name -> list of inserted thicknesses (um), e.g. {"al_filter": [400]}
        energy_ev: photon energy in eV (float or array)
        banks: filter bank definitions, see FILTER_BANKS

    Returns:
        transmission between 0 and 1 (same shape as energy_ev); 1 when nothing is inserted
    """
    trans = np.ones_like(np.asarray(energy_ev, dtype=float))
    for bank_name, thicknesses in inserted.items():
        bank = banks[bank_name]
        total_um = sum(thicknesses)
        if total_um:
            trans = trans * filter_transmission(bank["material"], bank["density"], total_um, energy_ev)
    return trans if trans.ndim else float(trans)


def all_combinations(banks=FILTER_BANKS):
    """
    Every in/out combination of the filters (2^n for n slots).

    Args:
        banks: filter bank definitions, see FILTER_BANKS

    Returns:
        list of dicts bank name -> list of inserted thicknesses (um)
    """
    slots = [(name, t) for name, bank in banks.items() for t in bank["thicknesses_um"]]
    combos = []
    for states in itertools.product((False, True), repeat=len(slots)):
        combo = {name: [] for name in banks}
        for (name, t), is_in in zip(slots, states):
            if is_in:
                combo[name].append(t)
        combos.append(combo)
    return combos


def suggest_filters(target, energy_ev, banks=FILTER_BANKS, n_best=3):
    """
    Filter combinations whose transmission is closest to a target.

    Closeness is measured in log10 (a factor of 2 too high counts as much as a factor of 2 too low);
    ties go to the combination with fewer filters.

    Args:
        target: desired transmission, 0 < target <= 1
        energy_ev: photon energy in eV
        banks: filter bank definitions, see FILTER_BANKS
        n_best: number of combinations to return

    Returns:
        list of (combination dict, transmission), best first

    Example:
        best, trans = suggest_filters(0.01, 9000)[0]
    """
    if not 0 < target <= 1:
        raise ValueError(f"[ATTEN] target transmission must be between 0 and 1, got {target}")
    if energy_ev <= 0:
        raise ValueError(f"[ATTEN] energy must be positive, got {energy_ev} eV")
    # One transmission per filter, then each combination is a product (256 combinations, no new xraydb calls).
    single = {(name, t): filter_transmission(bank["material"], bank["density"], t, energy_ev)
              for name, bank in banks.items() for t in bank["thicknesses_um"]}
    scored = []
    for combo in all_combinations(banks):
        trans = 1.0
        for name, thicknesses in combo.items():
            for t in thicknesses:
                trans *= single[(name, t)]
        error = abs(np.log10(max(trans, MIN_TRANSMISSION)) - np.log10(target))
        n_filters = sum(len(v) for v in combo.values())
        scored.append((error, n_filters, combo, float(trans)))
    scored.sort(key=lambda s: (round(s[0], 6), s[1]))
    return [(combo, trans) for _, _, combo, trans in scored[:n_best]]


def describe(inserted, banks=FILTER_BANKS):
    """
    Short text for a filter combination.

    Args:
        inserted: dict bank name -> list of inserted thicknesses (um)
        banks: filter bank definitions, see FILTER_BANKS

    Returns:
        e.g. "Al 400+200 µm, Si 110 µm", or "no filters"
    """
    parts = [f"{banks[name]['material']} {'+'.join(str(t) for t in sorted(ts, reverse=True))} µm"
             for name, ts in inserted.items() if ts]
    return ", ".join(parts) if parts else "no filters"
