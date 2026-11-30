"""Airbags: pressure, volume, gas internal energy and occupant contact force.

First implementation (supervisor's to-do list of 2026-11-26). HIVE only finds
the airbags and contacts in the keyword files and computes with the results;
Dynasaur reads the binout (region ``AIRBAG``):

* the airbags are the ``*AIRBAG_..._ID`` cards (ID and title, e.g.
  ``1001001 DAB - AIRBAG_WANG_NEFSKE_JETTING``); Dynasaur's ``AIRBAG`` object
  reads their ``abstat`` channels (``*DATABASE_ABSTAT``);
* the occupant contact of each airbag is the ``*CONTACT_..._ID`` whose title
  names the occupant and the airbag's short name (``Occupant to DAB``), or the
  one in the belt dictionary's ``airbag_contacts`` block; Dynasaur's
  ``CONTACT`` object reads its ``rcforc`` force (``*DATABASE_RCFORC``).

Dynasaur reports the abstat pressure without a unit, so the model unit system
is recognised from the initial (atmospheric) pressure, and the values are
converted to kPa, litres, J and kN.
"""

import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from restraint_system_analysis.context import ResolvedInclude
from restraint_system_analysis.hbm_criteria import AIRBAG, CriteriaBundle, visualization
from restraint_system_analysis.include_resolver import iter_keyword_blocks

MODULE_NAME = "airbag"
REGION = AIRBAG
#: Converted time histories of all airbags, next to the other result CSVs.
AIRBAG_CSV = "restraint_airbags.csv"
#: abstat channels shown on the page.
ABSTAT_CHANNELS = ("pressure", "volume", "internal_energy")

#: Standard atmosphere, 101.325 kPa (ISO 2533:1975). The airbags start at
#: ambient pressure, so the first abstat pressure tells the pressure unit.
STANDARD_ATMOSPHERE_KPA = 101.325
#: Unit systems: (pressure unit in kPa, volume unit in litres, energy unit in J,
#: force unit in kN). LS-DYNA consistent units (LS-DYNA Keyword User's Manual,
#: vol. I, "General card format / units"): mm-ms-kg -> GPa, mm^3, kN*mm (= J), kN;
#: mm-s-t -> MPa, mm^3, N*mm (= mJ), N; m-s-kg -> Pa, m^3, J, N.
UNIT_SYSTEMS = {
    "mm-ms-kg": (1.0e6, 1.0e-6, 1.0, 1.0),
    "mm-s-t": (1.0e3, 1.0e-6, 1.0e-3, 1.0e-3),
    "m-s-kg": (1.0e-3, 1.0e3, 1.0, 1.0e-3),
}
#: Words that name the occupant in a contact title.
_OCCUPANT_WORDS = ("occupant", "hbm", "viva", "dummy", "human")


def short_name(title: str, fallback: str) -> str:
    """``DAB - AIRBAG_WANG_NEFSKE_JETTING`` -> ``DAB``."""
    name = title.split(" - ")[0].strip()
    return name or fallback


def unit_system(initial_pressure: float) -> Optional[str]:
    """Unit system whose atmospheric pressure is closest to ``initial_pressure``."""
    if not initial_pressure or initial_pressure <= 0:
        return None
    best, error = None, None
    for name, (kpa, _v, _e, _f) in UNIT_SYSTEMS.items():
        e = abs(np.log10(initial_pressure * kpa / STANDARD_ATMOSPHERE_KPA))
        if error is None or e < error:
            best, error = name, e
    # Initial pressure within a factor of 3 of one atmosphere.
    return best if error is not None and error < np.log10(3.0) else None


def read_airbags(files: Sequence[ResolvedInclude]) -> Dict[int, str]:
    """``{airbag ID: title}`` of the ``*AIRBAG_..._ID`` cards."""
    found: Dict[int, str] = {}
    for include in files:
        try:
            blocks = iter_keyword_blocks(include.path, lambda k: k.startswith("*AIRBAG_")
                                         and k.endswith("_ID"))
            for _keyword, lines in blocks:
                data = [line for line in lines if line.strip()]
                if not data:
                    continue
                try:
                    airbag_id = int(data[0][:10])
                except ValueError:
                    continue
                found[airbag_id] = data[0][10:].strip()
        except OSError:
            continue
    return found


def read_contact_titles(files: Sequence[ResolvedInclude]) -> Dict[str, str]:
    """``{contact title: contact ID}`` of the ``*CONTACT`` cards."""
    from core.io.keyword_reader import get_dyna_contact

    cards: Dict[str, List[str]] = {}
    for include in files:
        try:
            for index, (keyword, lines) in enumerate(
                    iter_keyword_blocks(include.path, lambda k: k.startswith("*CONTACT"))):
                cards[f"{keyword}#{include.path.name}#{index}"] = lines
        except OSError:
            continue
    return {title.strip(): str(cid) for title, cid in get_dyna_contact(cards).items()}


def match_contacts(names: Sequence[str], titles: Sequence[str],
                   overrides: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """``{airbag short name: contact title}`` of the airbag-occupant contacts."""
    overrides = dict(overrides or {})
    out = {}
    for name in names:
        if name in overrides:
            out[name] = overrides[name]
            continue
        word = re.compile(rf"(^|[^a-z0-9]){re.escape(name.lower())}([^a-z0-9]|$)")
        for title in titles:
            low = title.lower()
            if word.search(low) and any(w in low for w in _OCCUPANT_WORDS) \
                    and "self" not in low:
                out[name] = title
                break
    return out


def _object_name(name: str, kind: str) -> str:
    """Dynasaur object name without underscores, e.g. ``bag-DAB``."""
    return f"{kind}-{re.sub(r'[^A-Za-z0-9]+', '-', name)}"


def build_airbag(files: Sequence[ResolvedInclude],
                 belt_dictionary: Optional[Mapping[str, object]] = None
                 ) -> Tuple[CriteriaBundle, Dict[str, str]]:
    """Dynasaur requests (region ``AIRBAG``) and ``{short name: object prefix}``."""
    bundle = CriteriaBundle()
    airbags = read_airbags(files)
    names = {short_name(title, f"Airbag {aid}"): aid for aid, title in airbags.items()}
    contacts = read_contact_titles(files)
    overrides = (belt_dictionary or {}).get("airbag_contacts", {})
    matched = match_contacts(list(names), list(contacts), overrides)

    def channel(kind: str, obj: str, key: str) -> dict:
        return {"type": kind, "ID": obj, "array": [f"(0, {key})"]}

    for name, aid in names.items():
        bag = _object_name(name, "bag")
        bundle.objects.append({"type": "AIRBAG", "name": bag, "id": [aid]})
        for key in ABSTAT_CHANNELS:
            bundle.visualizations.append(visualization(
                f"{bag}_{key}", AIRBAG, channel("AIRBAG", bag, "time"),
                channel("AIRBAG", bag, key), f"{key}|{name}"))
        title = matched.get(name)
        if title and title in contacts:
            occ = _object_name(name, "occ")
            # master side, as for the belt contacts
            bundle.objects.append({"type": "CONTACT", "name": occ,
                                   "id": [f"{contacts[title]}m"]})
            bundle.visualizations.append(visualization(
                f"{occ}_resultant_force", AIRBAG, channel("CONTACT", occ, "time"),
                channel("CONTACT", occ, "resultant_force"), f"contact force|{name}"))
    return bundle, {name: _object_name(name, "bag") for name in names}


def assess_airbags(airbag_csv: Optional[str], output_dir: Path, names: Sequence[str]
                   ) -> Tuple[Dict[str, Tuple[str, str, float]], List[Tuple[str, bool, str]]]:
    """Converted airbag histories (written to :data:`AIRBAG_CSV`) and peak values
    from the Dynasaur AIRBAG CSV.

    Returns ``(derived, statuses)``: derived ``{key: (region, unit, value)}`` and
    ``(name, available, reason)`` rows for the "not evaluated" list.
    """
    from restraint_system_analysis.hbm import csv_series

    if not names:
        return {}, []
    series = csv_series(airbag_csv)
    pressures = [series.get(f"{_object_name(n, 'bag')}_pressure") for n in names]
    first = [p[1][0] for p in pressures if p is not None and p[1].size]
    if not first:
        return {}, [("Airbag pressure / volume / energy", False,
                     "no abstat output: add *DATABASE_ABSTAT (control-volume airbags)")]
    units = unit_system(float(np.median(first))) or "mm-ms-kg"
    kpa, litre, joule, kilonewton = UNIT_SYSTEMS[units]
    scale = {"pressure": (kpa, "kPa"), "volume": (litre, "L"),
             "internal_energy": (joule, "J")}
    columns: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    derived: Dict[str, Tuple[str, str, float]] = {}
    statuses: List[Tuple[str, bool, str]] = [("Airbag pressure / volume / energy", True, "")]
    for name in names:
        bag = _object_name(name, "bag")
        converted = {}
        for key, (factor, unit) in scale.items():
            data = series.get(f"{bag}_{key}")
            if data is None or not data[1].size:
                continue
            converted[key] = (data[0], data[1] * factor)
            columns[f"{name}_{key} [{unit}]"] = converted[key]
        if "pressure" in converted:
            time, pressure = converted["pressure"]
            k = int(np.nanargmax(pressure))
            derived[f"airbag_{name}_peak_pressure"] = (REGION, "kPa", float(pressure[k]))
            derived[f"airbag_{name}_peak_pressure_time"] = (REGION, "ms", float(time[k]))
        if "volume" in converted:
            volume = converted["volume"][1]
            derived[f"airbag_{name}_peak_volume"] = (REGION, "L", float(np.nanmax(volume)))
            # Deployed: the volume grew by more than 10 % of its initial value
            # (HIVE display choice, separates folded bags from inflated ones).
            derived[f"airbag_{name}_deployed"] = (
                REGION, "-", float(np.nanmax(volume) > 1.1 * max(volume[0], 1e-12)))
        if "internal_energy" in converted:
            derived[f"airbag_{name}_peak_internal_energy"] = (
                REGION, "J", float(np.nanmax(converted["internal_energy"][1])))
        force = series.get(f"{_object_name(name, 'occ')}_resultant_force")
        if force is None or not force[1].size:
            statuses.append((f"Airbag {name} to occupant contact force", False,
                             f"no rcforc contact between the occupant and {name}: add "
                             "*DATABASE_RCFORC and give the contact a title naming both "
                             f"(e.g. 'Occupant to {name}')"))
            continue
        t, f = force[0], force[1] * kilonewton
        columns[f"{name}_contact_force [kN]"] = (t, f)
        k = int(np.nanargmax(f))
        derived[f"airbag_{name}_peak_contact_force"] = (REGION, "kN", float(f[k]))
        derived[f"airbag_{name}_peak_contact_force_time"] = (REGION, "ms", float(t[k]))
    write_series_csv(columns, Path(output_dir) / AIRBAG_CSV)
    return derived, statuses


def write_series_csv(columns: Mapping[str, Tuple[np.ndarray, np.ndarray]], path: Path) -> None:
    """Long CSV: series, time [ms], value (series may have different time bases)."""
    frames = [pd.DataFrame({"series": name, "time": t, "value": v})
              for name, (t, v) in columns.items()]
    table = pd.concat(frames, ignore_index=True) if frames else \
        pd.DataFrame(columns=["series", "time", "value"])
    table.to_csv(path, index=False)


def read_series_csv(path) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """``{series: (time, value)}`` of a CSV written by :func:`write_series_csv`."""
    if not path or not Path(path).is_file():
        return {}
    table = pd.read_csv(path)
    return {name: (group["time"].to_numpy(), group["value"].to_numpy())
            for name, group in table.groupby("series", sort=False)}


__all__ = ["AIRBAG_CSV", "MODULE_NAME", "REGION", "assess_airbags", "build_airbag",
           "match_contacts", "read_airbags", "read_series_csv", "short_name",
           "unit_system", "write_series_csv"]
