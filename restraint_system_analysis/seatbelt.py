"""Seatbelt analysis of the restraint system.

This module merges the seatbelt module written by Stefano Tomassi
(formerly ``seatbelt_analysis/``): his ``get_seatbelt_commands`` lives on as
:func:`build_seatbelt_commands`, and his use of
``core.io.keyword_reader.get_dyna_seatbelt`` is kept as the first way to find
the belt entities. Changes made while merging:

* belt, slip-ring and retractor IDs also come from the ``*ELEMENT_SEATBELT*``
  cards when the model has no ``*DATABASE_HISTORY_SEATBELT*`` cards (the
  generic cockpit has none), with the ``*INCLUDE_TRANSFORM`` offsets applied;
* Dynasaur ``part_of`` is the region ``BELT``: Dynasaur splits command names
  at the first underscore, so names such as ``belt_1`` cannot be used there;
* the y labels carry the right units (kN, mm) instead of ``[J]``;
* the matplotlib plots are replaced by the Dash restraint page.

Measured quantities (``*DATABASE_SBTOUT`` and ``*DATABASE_RCFORC``): belt
force at the shoulder and lap measuring elements, retractor force and
pull-out, slip-ring slip, and the belt-to-occupant contact forces. Values
derived here: pretensioner firing time and pull-in, load-limiter level, onset
and duration, payout, limiter energy and pretensioner work.
"""

import glob
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from core.io.create_objects import create_objects
from core.io.keyword_reader import get_dyna_contact, get_dyna_seatbelt
from restraint_system_analysis.context import CriterionStatus, HbmModel, ResolvedInclude
from restraint_system_analysis.hbm_criteria import (
    BELT,
    CriteriaBundle,
    Visualization,
    criterion,
    visualization,
)
from restraint_system_analysis.include_resolver import iter_keyword_blocks

MODULE_NAME = "seatbelt"
BELT_DICTIONARY_PATH = Path(__file__).with_name("generic_cockpit_belt_dictionary.json")
SBTOUT_HINT = "add *DATABASE_SBTOUT to the run (belt, retractor and slip-ring outputs)"
PULL_IN_THRESHOLD_MM = 1.0   # pretensioner counted as fired below -1 mm pull-out
PLATEAU_FRACTION = 0.95      # load-limiter plateau: retractor force >= 95 % of its max


# --- Keyword reading ---------------------------------------------------------
@dataclass
class BeltSystem:
    """Belt entities found in the keyword files (IDs with offsets applied)."""

    elements: Dict[int, Tuple[int, Tuple[int, ...]]] = field(default_factory=dict)
    sliprings: Dict[int, dict] = field(default_factory=dict)
    retractors: Dict[int, dict] = field(default_factory=dict)
    pretensioners: Dict[int, dict] = field(default_factory=dict)
    node_sets: Dict[int, List[int]] = field(default_factory=dict)
    history: Dict[str, Dict[str, str]] = field(default_factory=dict)

    @property
    def one_d(self) -> Dict[int, Tuple[int, Tuple[int, ...]]]:
        return {e: v for e, v in self.elements.items() if len(v[1]) == 2}

    @property
    def two_d(self) -> Dict[int, Tuple[int, Tuple[int, ...]]]:
        return {e: v for e, v in self.elements.items() if len(v[1]) == 4}

    def hardware_node(self, kind: str, entity_id: int) -> Optional[int]:
        """Node of a slip ring or retractor (first node of a node set if negative)."""
        table = self.sliprings if kind == "slipring" else self.retractors
        node = table.get(entity_id, {}).get("node")
        if node is None:
            return None
        if node < 0:
            members = self.node_sets.get(-node, [])
            return members[len(members) // 2] if members else None
        return node


def _int(text: str) -> Optional[int]:
    text = text.strip()
    try:
        return int(float(text)) if text else None
    except ValueError:
        return None


def _field(line: str, index: int, width: int) -> str:
    return line[index * width:(index + 1) * width]


def _belt_keyword(keyword: str) -> bool:
    return (keyword.startswith("*ELEMENT_SEATBELT")
            or keyword.startswith("*DATABASE_HISTORY_SEATBELT")
            or keyword.startswith("*SET_NODE"))


def read_belt_system(files: Sequence[ResolvedInclude]) -> BeltSystem:
    """Read seatbelt elements, slip rings, retractors and pretensioners."""
    system = BeltSystem()
    history_cards: Dict[str, List[str]] = {}
    for include in files:
        off = include.offsets
        try:
            blocks = list(iter_keyword_blocks(include.path, _belt_keyword))
        except OSError:
            continue
        for index, (keyword, lines) in enumerate(blocks):
            if keyword.startswith("*DATABASE_HISTORY_SEATBELT"):
                history_cards[f"{keyword}#{include.path.name}#{index}"] = lines
            elif keyword == "*ELEMENT_SEATBELT":
                for line in lines:
                    eid, pid = _int(_field(line, 0, 8)), _int(_field(line, 1, 8))
                    n1, n2 = _int(_field(line, 2, 8)), _int(_field(line, 3, 8))
                    if eid is None or pid is None or n1 is None or n2 is None:
                        continue
                    nodes = [n1, n2]
                    n3, n4 = _int(line[56:64]), _int(line[64:72])
                    if n3 and n4:
                        nodes += [n3, n4]
                    system.elements[eid + off.element] = (
                        pid + off.part, tuple(n + off.node for n in nodes))
            elif keyword == "*ELEMENT_SEATBELT_SLIPRING":
                for line in lines:
                    rid = _int(_field(line, 0, 10))
                    e1, e2 = _int(_field(line, 1, 10)), _int(_field(line, 2, 10))
                    node = _int(_field(line, 4, 10))
                    if rid is None or e1 is None:
                        continue
                    node_id = None if node is None else (
                        node + off.node if node > 0 else node - off.set)
                    system.sliprings[rid + off.element] = {
                        "elements": (e1 + off.element, (e2 or 0) + off.element),
                        "node": node_id,
                    }
            elif keyword == "*ELEMENT_SEATBELT_RETRACTOR":
                if lines:
                    rid = _int(_field(lines[0], 0, 10))
                    node = _int(_field(lines[0], 1, 10))
                    element = _int(_field(lines[0], 2, 10))
                    if rid is not None:
                        system.retractors[rid + off.element] = {
                            "node": None if node is None else node + off.node,
                            "element": None if element is None else element + off.element,
                        }
            elif keyword == "*ELEMENT_SEATBELT_PRETENSIONER":
                if lines:
                    pid = _int(_field(lines[0], 0, 10))
                    if pid is not None:
                        system.pretensioners[pid + off.element] = {
                            "type": _int(_field(lines[0], 1, 10))}
            elif keyword.startswith("*SET_NODE"):
                data = [line for line in lines if line.strip()]
                if keyword.endswith("_TITLE") and data:
                    data = data[1:]
                if not data:
                    continue
                sid = _int(_field(data[0], 0, 10))
                if sid is None:
                    continue
                members = [n + off.node for line in data[1:]
                           for n in (_int(_field(line, i, 10)) for i in range(8)) if n]
                system.node_sets[sid + off.set] = members
    if history_cards:
        seatbelts, retractors, sliprings, _pretensioners = get_dyna_seatbelt(history_cards)
        system.history = {"seatbelts": seatbelts, "retractors": retractors,
                          "sliprings": sliprings}
    return system


def read_belt_contacts(files: Sequence[ResolvedInclude],
                       wanted_titles: Mapping[str, str]) -> Dict[str, str]:
    """Map role -> rcforc contact ID for the belt contacts named in the dictionary."""
    cards: Dict[str, List[str]] = {}
    for include in files:
        try:
            for index, (keyword, lines) in enumerate(
                    iter_keyword_blocks(include.path, lambda k: k.startswith("*CONTACT"))):
                cards[f"{keyword}#{include.path.name}#{index}"] = lines
        except OSError:
            continue
    by_title = {title.strip().lower(): cid for title, cid in get_dyna_contact(cards).items()}
    return {role: by_title[title.strip().lower()]
            for role, title in wanted_titles.items() if title.strip().lower() in by_title}


def run_has_sbtout(run_dir: Path) -> bool:
    """True when one of the run's binout files holds the ``sbtout`` database."""
    try:
        from lasso.dyna import Binout
    except ImportError:  # cannot check: let Dynasaur report it
        return True
    for path in sorted(glob.glob(str(Path(run_dir) / "binout*"))):
        try:
            if "sbtout" in Binout(path).read():
                return True
        except Exception:  # unreadable split file: try the next one
            continue
    return False


def peak_belt_force_anywhere(run_dir: Path) -> Dict[str, Tuple[str, str, float]]:
    """Highest force over all 1D belt elements in sbtout: value, element and time."""
    try:
        from lasso.dyna import Binout
    except ImportError:
        return {}
    for path in sorted(glob.glob(str(Path(run_dir) / "binout*"))):
        try:
            binout = Binout(path)
            if "sbtout" not in binout.read():
                continue
            time = np.asarray(binout.read("sbtout", "time"), dtype=float)
            ids = np.asarray(binout.read("sbtout", "belt_ids"), dtype=int).reshape(-1)
            force = np.asarray(binout.read("sbtout", "belt_force"), dtype=float).reshape(time.size, -1)
        except Exception:  # unreadable split file: try the next one
            continue
        k, j = np.unravel_index(int(np.nanargmax(force)), force.shape)
        return {"belt_max_force": (BELT, "kN", float(force[k, j])),
                "belt_max_force_element": (BELT, "-", float(ids[j])),
                "belt_max_force_time": (BELT, "ms", float(time[k]))}
    return {}


# --- Dynasaur definitions ----------------------------------------------------
def load_belt_dictionary(path: Optional[Path] = None) -> dict:
    return json.loads(Path(path or BELT_DICTIONARY_PATH).read_text(encoding="utf-8"))


def _channel(kind: str, name: str, channel: str) -> dict:
    return {"type": kind, "ID": name, "array": [f"(0, {channel})"]}


def build_seatbelt_commands(sliprings: Mapping[str, int], retractors: Mapping[str, int],
                            belt_segments: Mapping[str, int]) -> List[Visualization]:
    """Time-history requests for belts, slip rings and retractors.

    Adapted from ``get_seatbelt_commands`` (Stefano Tomassi): same channels,
    one entry per named entity, region ``BELT`` and units in the labels.
    """
    items: List[Visualization] = []
    for name in belt_segments:
        for channel, label in (("belt_force", "belt force [kN]"),
                               ("belt_length", "belt length [mm]")):
            items.append(visualization(
                f"{name}_{channel}", BELT, _channel("SEAT_BELT", name, "time"),
                _channel("SEAT_BELT", name, channel), label))
    for name in sliprings:
        items.append(visualization(
            f"{name}_ring_slip", BELT, _channel("SLIP_RING", name, "time"),
            _channel("SLIP_RING", name, "ring_slip"), "slip [mm]"))
    for name in retractors:
        for channel, label in (("retractor_pull_out", "pull-out [mm]"),
                               ("retractor_force", "retractor force [kN]")):
            items.append(visualization(
                f"{name}_{channel}", BELT, _channel("RETRACTOR", name, "time"),
                _channel("RETRACTOR", name, channel), label))
    return items


def _contact_name(role: str) -> str:
    return f"contact-{role}"


def build_seatbelt(model: HbmModel, belt_dictionary: Mapping[str, object],
                   has_sbtout: bool = True,
                   system: Optional[BeltSystem] = None) -> CriteriaBundle:
    """Objects, criteria and time histories of the seatbelt (region ``BELT``)."""
    bundle = CriteriaBundle()
    system = system or read_belt_system(model.files)
    if not system.elements:
        bundle.statuses.append(CriterionStatus(
            "Seatbelt", BELT, False, "no *ELEMENT_SEATBELT found in the model files"))
        return bundle

    def present(section: str, table: Mapping[int, object]) -> Dict[str, int]:
        found = {}
        for role, spec in dict(belt_dictionary.get(section, {})).items():
            entity = int(spec["id"])
            if entity in table:
                found[role] = entity
            else:
                bundle.statuses.append(CriterionStatus(
                    f"Belt {spec.get('label', role)}", BELT, False,
                    f"ID {entity} not found in the belt keywords"))
        return found

    belts = present("belt_elements", system.elements)
    rings = present("sliprings", system.sliprings)
    retractors = present("retractors", system.retractors)

    if not has_sbtout:
        bundle.statuses.append(CriterionStatus("Belt forces / retractor", BELT, False,
                                               f"no sbtout in this run: {SBTOUT_HINT}"))
    elif belts or rings or retractors:
        bundle.objects += create_objects("SEAT_BELT", belts)
        bundle.objects += create_objects("SLIP_RING", rings)
        bundle.objects += create_objects("RETRACTOR", retractors)
        bundle.visualizations += build_seatbelt_commands(rings, retractors, belts)
        for name in belts:
            bundle.criteria.append(criterion(f"{name}_peak_belt_force", BELT, {
                "name": "max", "param": {"data_vector": _channel("SEAT_BELT", name, "belt_force")}}))
        bundle.statuses.append(CriterionStatus("Belt forces / retractor", BELT, True))

    contacts_spec = dict(belt_dictionary.get("contacts", {}))
    contacts = read_belt_contacts(model.files, {r: s["title"] for r, s in contacts_spec.items()})
    for role, contact_id in contacts.items():
        name = _contact_name(role)
        bundle.objects.append({"type": "CONTACT", "name": name, "id": [f"{contact_id}m"]})
        bundle.visualizations.append(visualization(
            f"{name}_resultant_force", BELT, _channel("CONTACT", name, "time"),
            _channel("CONTACT", name, "resultant_force"), "contact force [kN]"))
    missing = [s["title"] for r, s in contacts_spec.items() if r not in contacts]
    if missing:
        bundle.statuses.append(CriterionStatus(
            "Belt contact forces", BELT, False,
            "contacts not found in the keywords: " + ", ".join(missing)))
    elif contacts:
        bundle.statuses.append(CriterionStatus("Belt contact forces", BELT, True))
    return bundle


# --- Derived values ----------------------------------------------------------
def _signal(meta, values, name: str) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    from restraint_system_analysis.hbm import find_signal

    found = find_signal(meta, values, name)
    if not found:
        return None
    time, data, _header = found
    mask = ~(np.isnan(time) | np.isnan(data))
    return (time[mask], data[mask]) if mask.any() else None


def retractor_metrics(time: np.ndarray, force: np.ndarray,
                      pull_out: np.ndarray) -> Dict[str, Tuple[str, float]]:
    """Pretensioner, load limiter and energy values from retractor histories.

    ``pull_out`` is negative while the pretensioner pulls belt in and rises
    again when the load limiter pays belt out. Force in kN, length in mm, so
    force x length is in J.
    """
    out: Dict[str, Tuple[str, float]] = {}
    if time.size < 2:
        return out
    fired = np.nonzero(pull_out < -PULL_IN_THRESHOLD_MM)[0]
    i_min = int(np.argmin(pull_out))
    if fired.size:
        out["pretensioner_firing_time"] = ("ms", float(time[fired[0]]))
        out["pretensioner_pull_in"] = ("mm", float(-pull_out[i_min]))
        out["pretensioner_pull_in_time"] = ("ms", float(time[i_min]))
    out["payout_after_pretensioning"] = ("mm", float(pull_out[i_min:].max() - pull_out[i_min]))

    f_max = float(np.nanmax(force))
    out["retractor_peak_force"] = ("kN", f_max)
    plateau = force >= PLATEAU_FRACTION * f_max
    if plateau.any() and f_max > 0:
        idx = np.nonzero(plateau)[0]
        out["load_limiter_level"] = ("kN", float(np.median(force[plateau])))
        out["load_limiter_onset"] = ("ms", float(time[idx[0]]))
        out["load_limiter_duration"] = ("ms", float(time[idx[-1]] - time[idx[0]]))

    d_pull = np.diff(pull_out)
    f_mid = 0.5 * (force[1:] + force[:-1])
    out["limiter_energy"] = ("J", float(np.sum(f_mid * np.clip(d_pull, 0, None))))
    out["pretensioner_work"] = ("J", float(np.sum(f_mid * np.clip(-d_pull, 0, None))))
    return out


def cumulative_limiter_energy(time: np.ndarray, force: np.ndarray,
                              pull_out: np.ndarray) -> np.ndarray:
    """Running limiter energy [J] (force times belt paid out)."""
    d_pull = np.clip(np.diff(pull_out), 0, None)
    f_mid = 0.5 * (force[1:] + force[:-1])
    return np.concatenate([[0.0], np.cumsum(f_mid * d_pull)])


def compute_belt_derived(region_csv: Optional[str],
                         belt_dictionary: Mapping[str, object]) -> Dict[str, Tuple[str, str, float]]:
    """``{name: (region, unit, value)}`` for the seatbelt."""
    from restraint_system_analysis.hbm import read_dynasaur_csv

    derived: Dict[str, Tuple[str, str, float]] = {}
    if not region_csv or not Path(region_csv).is_file():
        return derived
    meta, values = read_dynasaur_csv(region_csv)
    for role in dict(belt_dictionary.get("belt_elements", {})):
        sig = _signal(meta, values, f"{role}_belt_force")
        if sig:
            k = int(np.argmax(sig[1]))
            derived[f"{role}_belt_peak_force"] = (BELT, "kN", float(sig[1][k]))
            derived[f"{role}_belt_peak_time"] = (BELT, "ms", float(sig[0][k]))
    for role in dict(belt_dictionary.get("retractors", {})):
        force = _signal(meta, values, f"{role}_retractor_force")
        pull = _signal(meta, values, f"{role}_retractor_pull_out")
        if force and pull and len(force[0]) == len(pull[0]):
            for name, (unit, value) in retractor_metrics(force[0], force[1], pull[1]).items():
                derived[name] = (BELT, unit, value)
    for role in dict(belt_dictionary.get("contacts", {})):
        sig = _signal(meta, values, f"{_contact_name(role)}_resultant_force")
        if sig:
            k = int(np.argmax(sig[1]))
            derived[f"belt_contact_{role}_peak_force"] = (BELT, "kN", float(sig[1][k]))
            derived[f"belt_contact_{role}_peak_time"] = (BELT, "ms", float(sig[0][k]))
    return {k: v for k, v in derived.items() if not math.isnan(v[2])}
