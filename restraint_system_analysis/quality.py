"""Simulation quality check: energy balance, hourglass energy and added mass.

The global energy channels are the ones of the supervisor's
``global_energy.get_global_commands`` (glstat), evaluated through Dynasaur
like every other restraint time history. The HBM-only energies sum the VIVA+
parts (matsum) the same way as VIVA+'s own ``02_quality_criteria.def``. The
pass/fail limits are Euro NCAP CP 551 sec. 5.2.1 (see ``reference_values``).
"""

import math
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

import numpy as np

from restraint_system_analysis.context import CriterionStatus, HbmModel
from restraint_system_analysis.hbm_criteria import (
    QUALITY,
    CriteriaBundle,
    Visualization,
)
from restraint_system_analysis.reference_values import QUALITY_LIMITS

GLOBAL_ID = "Model"
HBM_ID = "HBM"

#: Channels shown on the page; the rest of the supervisor's list is kept in the CSV.
ENERGY_LABELS = {
    "total_energy": "Total energy",
    "internal_energy": "Internal energy (deformation)",
    "kinetic_energy": "Kinetic energy (motion)",
    "hourglass_energy": "Hourglass energy (numerical, should be small)",
    "sliding_interface_energy": "Contact sliding energy",
    "external_work": "External work",
    "system_damping_energy": "System damping energy",
    "spring_and_damper_energy": "Spring and damper energy",
    "joint_internal_energy": "Joint internal energy",
}


def _channel(kind: str, object_id: str, channel: str) -> dict:
    return {"type": kind, "ID": object_id, "array": [f"(0, {channel})"]}


def _row_sum(channel: str) -> dict:
    return {"function": {"name": "row_sum", "param": {"matrix": {
        "type": "ENERGY_PART", "ID": HBM_ID, "array": [f"(all, {channel})"]}}}}


def _visualization(name: str, x: dict, y: dict, y_label: str) -> Visualization:
    return Visualization(name=name, part_of=QUALITY, region=QUALITY, y_label=y_label,
                         definition={"name": name, "part_of": QUALITY, "x": x, "y": y})


def global_energy_channels() -> Tuple[str, ...]:
    """glstat channels of the supervisor's global energy module."""
    from global_energy.get_global_commands import get_global_commands

    definitions, _ = get_global_commands()
    return tuple(str(definition.y) for definition in definitions)


def build_quality(model: HbmModel, dictionary: Mapping[str, object]) -> CriteriaBundle:
    """Dynasaur objects and time histories for the simulation quality check."""
    bundle = CriteriaBundle()
    bundle.objects.append({"type": "ENERGY_GLOBAL", "name": GLOBAL_ID, "id": [0]})
    time = _channel("ENERGY_GLOBAL", GLOBAL_ID, "time")
    for channel in global_energy_channels() + ("percent_increase",):
        unit = {"energy_ratio": "-", "added_mass": "mass", "percent_increase": "%"}
        bundle.visualizations.append(_visualization(
            channel, time, _channel("ENERGY_GLOBAL", GLOBAL_ID, channel),
            f"{channel} [{unit.get(channel, 'J')}]"))
    bundle.statuses.append(CriterionStatus("Energy balance / hourglass / added mass",
                                           QUALITY, True))

    spec = dict(dictionary.get("hbm_part_range", {}))
    ids = spec.get("ids")
    if isinstance(ids, list) and len(ids) == 2:
        offset = model.offsets.part
        bundle.objects.append({"type": "ENERGY_PART", "name": HBM_ID,
                               "id_range": [int(ids[0]) + offset, int(ids[1]) + offset]})
        part_time = {"type": "ENERGY_PART", "ID": HBM_ID, "array": ["(0, time)"]}
        for channel in ("internal_energy", "hourglass_energy", "kinetic_energy"):
            bundle.visualizations.append(_visualization(
                f"hbm_{channel}", part_time, _row_sum(channel), f"HBM {channel} [J]"))
        bundle.statuses.append(CriterionStatus("HBM hourglass energy (monitored)", QUALITY, True))
    return bundle


def _series(meta, values, name: str) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """(time, value) of the visualization called exactly ``name``."""
    for column in range(1, meta.shape[1]):
        if (str(meta.iloc[1, column]).strip() == name
                and "time" not in str(meta.iloc[2, column]).lower()):
            time = values.iloc[:, column - 1].to_numpy(dtype=float)
            value = values.iloc[:, column].to_numpy(dtype=float)
            keep = ~np.isnan(time) & ~np.isnan(value)
            return (time[keep], value[keep]) if keep.any() else None
    return None


#: One-sample spike: a sample that differs from the median of its
#: ``SPIKE_WINDOW`` neighbours on each side by more than ``SPIKE_FACTOR`` times
#: that median. HIVE's own screening rule (no standard defines one): a real
#: energy change builds up over several output steps, a corrupt or transient
#: output value does not.
SPIKE_FACTOR = 10.0
SPIKE_WINDOW = 5
#: Channels screened for spikes.
SPIKE_CHANNELS = ("kinetic_energy", "total_energy", "energy_ratio")


def spike_indices(values: np.ndarray, factor: float = SPIKE_FACTOR,
                  window: int = SPIKE_WINDOW) -> np.ndarray:
    """Indices of isolated one-sample spikes in ``values``."""
    out = []
    for i in range(values.size):
        lo, hi = max(0, i - window), min(values.size, i + window + 1)
        neighbours = np.concatenate([values[lo:i], values[i + 1:hi]])
        if neighbours.size < 2:
            continue
        median = float(np.median(neighbours))
        scale = abs(median) if median != 0 else float(np.max(np.abs(neighbours)))
        if scale > 0 and abs(values[i] - median) > factor * scale:
            out.append(i)
    return np.array(out, dtype=int)


#: A reference energy (the denominator of a ratio) counts only above this share
#: of its own largest magnitude and of the energy divided by it; below it the
#: ratio is a division by ~0 (e.g. a settling run, whose internal energy stays
#: near zero or negative). HIVE's own rule, no standard defines one.
REFERENCE_FLOOR = 0.01
#: The energy ratio is used only from the first sample whose reference energy
#: (initial total energy + external work) exceeds this many joules: below it the
#: ratio of a vehicle-and-occupant model divides by numerical noise (the start of
#: a settling run, which has no initial energy). A fixed floor, because a run
#: can settle at a few J and then crash at 100 kJ. HIVE's own rule.
REFERENCE_MIN_J = 1.0


def _ratio_percent(numerator: np.ndarray, denominator: np.ndarray,
                   scale: float = 0.0) -> float:
    """100 * max(numerator) / max(denominator); NaN when the denominator's
    maximum is not above ``REFERENCE_FLOOR`` of the largest magnitude of either
    series (or not positive)."""
    top = float(np.max(denominator)) if denominator.size else 0.0
    scale = max(scale, float(np.max(np.abs(denominator))) if denominator.size else 0.0,
                float(np.max(np.abs(numerator))) if numerator.size else 0.0)
    if top <= 0 or top <= REFERENCE_FLOOR * scale:
        return float("nan")
    return 100.0 * float(np.max(numerator)) / top


def compute_quality(region_csv: Optional[str]) -> Dict[str, Tuple[str, str, float]]:
    """``{name: (region, unit, value)}``: CP 551 checks plus energy-balance facts."""
    from restraint_system_analysis.hbm import read_dynasaur_csv

    derived: Dict[str, Tuple[str, str, float]] = {}
    if not region_csv or not Path(region_csv).is_file():
        return derived
    meta, values = read_dynasaur_csv(region_csv)
    get = lambda name: _series(meta, values, name)  # noqa: E731

    total = get("total_energy")
    internal, hourglass = get("internal_energy"), get("hourglass_energy")
    if internal and hourglass:
        derived["quality_internal_energy_max"] = (QUALITY, "J", float(np.max(internal[1])))
        ratio = _ratio_percent(hourglass[1], internal[1])
        if not math.isnan(ratio):
            derived["quality_hourglass_ratio"] = (QUALITY, "%", ratio)
            derived["quality_hourglass_ok"] = (
                QUALITY, "-", float(ratio < QUALITY_LIMITS["hourglass"].value))
    added = get("percent_increase")
    if added:
        peak = float(np.max(added[1]))
        derived["quality_added_mass_percent"] = (QUALITY, "%", peak)
        derived["quality_added_mass_ok"] = (
            QUALITY, "-", float(peak < QUALITY_LIMITS["added_mass"].value))
    mass = get("added_mass")
    if mass:
        derived["quality_added_mass_max"] = (QUALITY, "kg", float(np.max(mass[1])))
    # Energy ratio = total / (initial total + external work) (LS-DYNA glstat):
    # the leading samples, while that denominator is still ~0 (the start of a
    # settling run, which has no initial energy), say nothing and are left out.
    ratio = get("energy_ratio")
    work = get("external_work")
    meaningful = None
    if ratio and total and work and work[1].size == ratio[1].size == total[1].size:
        reference = float(total[1][0]) + work[1]
        built_up = reference > REFERENCE_MIN_J
        first = int(np.argmax(built_up)) if built_up.any() else reference.size
        meaningful = np.arange(reference.size) >= first
    spike_times = set()
    for name in SPIKE_CHANNELS:
        data = get(name)
        if data:
            if name == "energy_ratio" and meaningful is not None:
                data = (data[0][meaningful], data[1][meaningful])
            spike_times.update(float(data[0][i]) for i in spike_indices(data[1]))
    derived["quality_energy_spikes"] = (QUALITY, "-", float(len(spike_times)))
    if spike_times:
        derived["quality_energy_spike_time"] = (QUALITY, "ms", min(spike_times))
        kinetic = get("kinetic_energy")
        if kinetic:
            k = int(np.argmin(np.abs(kinetic[0] - min(spike_times))))
            derived["quality_energy_spike_kinetic"] = (QUALITY, "J", float(kinetic[1][k]))
    if ratio:
        derived["quality_energy_ratio_final"] = (QUALITY, "-", float(ratio[1][-1]))
        # The extreme ignores one-sample spikes (reported on their own) and the
        # samples without a meaningful reference energy.
        clean = ~np.isin(ratio[0], sorted(spike_times))
        if meaningful is not None:
            clean &= meaningful
            if not meaningful.all():
                derived["quality_energy_ratio_from"] = (
                    QUALITY, "ms", float(ratio[0][int(np.argmax(meaningful))]))
        time, value = ratio[0][clean], ratio[1][clean]
        if value.size:
            k = int(np.argmax(np.abs(value - 1.0)))
            derived["quality_energy_ratio_extreme"] = (QUALITY, "-", float(value[k]))
            derived["quality_energy_ratio_extreme_time"] = (QUALITY, "ms", float(time[k]))
        derived["quality_end_time"] = (QUALITY, "ms", float(ratio[0][-1]))
    if total:
        derived["quality_total_energy_max"] = (QUALITY, "J", float(np.max(total[1])))
    sliding = get("sliding_interface_energy")
    if sliding:
        derived["quality_sliding_energy_min"] = (QUALITY, "J", float(np.min(sliding[1])))
        derived["quality_sliding_energy_max"] = (QUALITY, "J", float(np.max(sliding[1])))
    hbm_internal, hbm_hourglass = get("hbm_internal_energy"), get("hbm_hourglass_energy")
    if hbm_internal and hbm_hourglass:
        derived["quality_hbm_hourglass_ratio"] = (
            QUALITY, "%", _ratio_percent(hbm_hourglass[1], hbm_internal[1]))
    return {k: v for k, v in derived.items() if not math.isnan(v[2])}
