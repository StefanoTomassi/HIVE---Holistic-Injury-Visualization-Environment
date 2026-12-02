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
derived here: pretensioner pull-in and work (counted from the firing time in
the keywords), and per load limiter (``belt_hardware``, force and pay-out from
deforc or sbtout) the peak force, pay-out, energy and the time its nominal
level was reached.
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
from restraint_system_analysis.belt_hardware import BeltHardware, Limiter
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


# --- Keyword reading ---------------------------------------------------------
@dataclass
class BeltSystem:
    """Belt entities found in the keyword files (IDs with offsets applied)."""

    elements: Dict[int, Tuple[int, Tuple[int, ...]]] = field(default_factory=dict)
    sliprings: Dict[int, dict] = field(default_factory=dict)
    retractors: Dict[int, dict] = field(default_factory=dict)
    pretensioners: Dict[int, dict] = field(default_factory=dict)
    node_sets: Dict[int, List[int]] = field(default_factory=dict)
    #: ``*SET_SHELL`` lists: a 2D slip ring names its two belt sides by shell set.
    shell_sets: Dict[int, List[int]] = field(default_factory=dict)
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
            or keyword.startswith("*SET_NODE")
            or keyword.startswith("*SET_SHELL_LIST"))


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
            elif keyword.startswith(("*SET_NODE", "*SET_SHELL_LIST")):
                data = [line for line in lines if line.strip()]
                if keyword.endswith("_TITLE") and data:
                    data = data[1:]
                if not data:
                    continue
                sid = _int(_field(data[0], 0, 10))
                if sid is None:
                    continue
                shell = keyword.startswith("*SET_SHELL")
                shift = off.element if shell else off.node
                members = [n + shift for line in data[1:]
                           for n in (_int(_field(line, i, 10)) for i in range(8)) if n]
                (system.shell_sets if shell else system.node_sets)[sid + off.set] = members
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
        # (the peak belt forces are taken from these histories in compute_belt_derived)
        bundle.visualizations += build_seatbelt_commands(rings, retractors, belts)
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


def _pull_in_episode(pull_out: np.ndarray, start: int = 0) -> Optional[Tuple[int, int]]:
    """``(first, last)`` sample of the fastest pull-in after ``start``.

    A pretensioner pulls the belt in within a few ms, much faster than the
    retractor winding in slack while the occupant settles or rebounds. The
    episode is the run of falling pull-out samples around the steepest one.
    """
    d_pull = np.diff(pull_out[start:])
    if d_pull.size == 0:
        return None
    k = int(np.argmin(d_pull))
    if d_pull[k] >= 0:
        return None
    first, last = k, k + 1
    while first > 0 and d_pull[first - 1] < 0:
        first -= 1
    while last < d_pull.size and d_pull[last] < 0:
        last += 1
    return start + first, start + last


def retractor_metrics(time: np.ndarray, force: np.ndarray, pull_out: np.ndarray,
                      firing_time: Optional[float] = None
                      ) -> Dict[str, Tuple[str, float]]:
    """Pretensioner values and the retractor peak force.

    ``pull_out`` is negative while the belt is pulled in. ``firing_time`` is
    the pretensioner firing time from the keywords
    (:func:`belt_hardware.read_belt_hardware`). The pull-in is the fastest
    pull-in episode after firing, counted from the belt position at firing, so
    slack wound in while the occupant settles or rebounds is left out. Without
    a firing time, the firing is the start of the fastest pull-in episode of
    the whole run. Force in kN, length in mm, so force x length is in J.
    The load limiter is assessed separately (:func:`belt_hardware.limiter_metrics`).
    """
    out: Dict[str, Tuple[str, float]] = {}
    if time.size < 2:
        return out
    from_keywords = firing_time is not None
    out["pretensioner_firing_from_keywords"] = ("-", float(from_keywords))
    start = int(np.searchsorted(time, firing_time)) if from_keywords else 0
    if start >= time.size - 1:
        return out
    episode = _pull_in_episode(pull_out, start)
    if episode is None:
        return out
    first, i_min = episode
    if not from_keywords:
        start = first
    out["pretensioner_firing_time"] = ("ms", float(firing_time if from_keywords
                                                   else time[start]))
    out["pretensioner_pull_in"] = ("mm", float(pull_out[start] - pull_out[i_min]))
    out["pretensioner_pull_in_time"] = ("ms", float(time[i_min]))
    out["payout_after_pretensioning"] = ("mm", float(pull_out[i_min:].max() - pull_out[i_min]))
    d_pull = np.diff(pull_out[start:i_min + 1])
    f_mid = 0.5 * (force[start + 1:i_min + 1] + force[start:i_min])
    out["pretensioner_work"] = ("J", float(np.sum(f_mid * np.clip(-d_pull, 0, None))))
    return out


def cumulative_limiter_energy(time: np.ndarray, force: np.ndarray,
                              pull_out: np.ndarray) -> np.ndarray:
    """Running limiter energy [J] (force times belt paid out)."""
    d_pull = np.clip(np.diff(pull_out), 0, None)
    f_mid = 0.5 * (force[1:] + force[:-1])
    return np.concatenate([[0.0], np.cumsum(f_mid * d_pull)])


def compute_belt_derived(region_csv: Optional[str], belt_dictionary: Mapping[str, object],
                         firing_time: Optional[float] = None
                         ) -> Dict[str, Tuple[str, str, float]]:
    """``{name: (region, unit, value)}`` for the seatbelt. ``firing_time``: the
    pretensioner firing time from the keywords, if known."""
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
            for name, (unit, value) in retractor_metrics(force[0], force[1], pull[1],
                                                         firing_time).items():
                derived[name] = (BELT, unit, value)
    for role in dict(belt_dictionary.get("contacts", {})):
        sig = _signal(meta, values, f"{_contact_name(role)}_resultant_force")
        if sig:
            k = int(np.argmax(sig[1]))
            derived[f"belt_contact_{role}_peak_force"] = (BELT, "kN", float(sig[1][k]))
            derived[f"belt_contact_{role}_peak_time"] = (BELT, "ms", float(sig[0][k]))
    return {k: v for k, v in derived.items() if not math.isnan(v[2])}


# --- Anchor forces and fabric energy -----------------------------------------
#: Belt ends closer than this to another belt end are joined (two coincident
#: nodes), not anchored. HIVE geometric tolerance, not an engineering limit.
JOINED_END_TOL_MM = 2.0
#: Belt ends closer than this to a 2D webbing node are the 1D-2D transition of
#: a mixed belt, not an anchor. HIVE geometric tolerance (the webbing in the
#: generic cockpit is about 50 mm wide).
TRANSITION_TOL_MM = 30.0
#: Time histories of the anchor forces and the fabric energy.
BELT_EXTRA_CSV = "restraint_belt_extra.csv"


def read_node_coordinates(files: Sequence[ResolvedInclude],
                          node_ids: Sequence[int]) -> Dict[int, np.ndarray]:
    """Coordinates of ``node_ids`` (offset IDs) from the ``*NODE`` cards."""
    wanted = set(node_ids)
    found: Dict[int, np.ndarray] = {}
    for include in files:
        off = include.offsets.node
        try:
            blocks = iter_keyword_blocks(include.path, lambda k: k == "*NODE")
            for _keyword, lines in blocks:
                for line in lines:
                    nid = _int(line[:8])
                    if nid is None or nid + off not in wanted:
                        continue
                    try:
                        found[nid + off] = np.array(
                            [float(line[8:24]), float(line[24:40]), float(line[40:56])])
                    except ValueError:
                        continue
        except OSError:
            continue
        if len(found) == len(wanted):
            break
    return found


def belt_anchor_elements(system: BeltSystem, files: Sequence[ResolvedInclude],
                         belt_dictionary: Mapping[str, object]) -> Dict[str, int]:
    """``{label: 1D belt element}`` of the elements attached to an anchor.

    The belt dictionary's ``anchors`` block ({role: {"id", "label"}}) wins.
    Otherwise the anchors are the free ends of the 1D belt chains: an end node
    used by one 1D element only, that is not joined to another end and is not
    the transition to the 2D webbing. The retractor element is left out (its
    force is the retractor force of sbtout).
    """
    fixed = dict(belt_dictionary.get("anchors", {}))
    if fixed:
        return {str(entry.get("label", role)): int(entry["id"])
                for role, entry in fixed.items()}
    ends = free_belt_ends(system)
    retractor_elements = {r.get("element") for r in system.retractors.values()}
    two_d_nodes = {n for _pid, nodes in system.two_d.values() for n in nodes}
    coords = read_node_coordinates(files, [n for _e, n in ends] + list(two_d_nodes))
    return classify_anchors(ends, coords, two_d_nodes, retractor_elements)


def free_belt_ends(system: BeltSystem) -> List[Tuple[int, int]]:
    """(element, node) of the 1D belt nodes used by one 1D element only."""
    use: Dict[int, int] = {}
    for _pid, nodes in system.one_d.values():
        for node in nodes:
            use[node] = use.get(node, 0) + 1
    return [(eid, node) for eid, (_pid, nodes) in system.one_d.items()
            for node in nodes if use[node] == 1]


def classify_anchors(ends: Sequence[Tuple[int, int]], coords: Mapping[int, np.ndarray],
                     two_d_nodes, retractor_elements) -> Dict[str, int]:
    """The free ends that are neither joined to another end nor the 2D transition."""
    fabric = np.array([coords[n] for n in two_d_nodes if n in coords])
    anchors: Dict[str, int] = {}
    for eid, node in ends:
        if eid in retractor_elements or node not in coords:
            continue
        point = coords[node]
        joined = any(other != node and other in coords
                     and np.linalg.norm(coords[other] - point) <= JOINED_END_TOL_MM
                     for _e, other in ends)
        near_fabric = bool(fabric.size) and float(np.min(
            np.linalg.norm(fabric - point, axis=1))) <= TRANSITION_TOL_MM
        if not joined and not near_fabric:
            anchors[f"Anchor (element {eid})"] = eid
    return anchors


def _read_ring_forces(run_dir: Path, slipring_id: int
                      ) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Belt force on both sides of one slip ring (sbtout ``ring_fb1``/``ring_fb2``).

    Read here because Dynasaur's SLIP_RING object offers only ``ring_slip``
    (checked: "has no data with the identifier : ring_fb1")."""
    try:
        from lasso.dyna import Binout
    except ImportError:
        return None
    for path in sorted(glob.glob(str(Path(run_dir) / "binout*"))):
        try:
            binout = Binout(path)
            if "sbtout" not in binout.read():
                continue
            time = np.asarray(binout.read("sbtout", "time"), dtype=float).reshape(-1)
            ids = np.asarray(binout.read("sbtout", "slipring_ids"), dtype=int).reshape(-1)
            column = np.where(ids == int(slipring_id))[0]
            if not column.size:
                return None
            j = int(column[0])
            sides = [np.asarray(binout.read("sbtout", key), dtype=float)
                     .reshape(time.size, -1)[:, j] for key in ("ring_fb1", "ring_fb2")]
            return time, sides[0], sides[1]
        except Exception:  # unreadable split file: try the next one
            continue
    return None


#: Dynasaur object with every 1D belt element (highest force over all of them).
ALL_BELTS = "allbelts"
#: Name prefixes of the extra BELT visualizations.
ANCHOR_PREFIX, FABRIC_PREFIX, LIMITER_PREFIX = "anchor-", "fabric-", "limiter-"
#: Force and length of every 1D element of the belt sections (sbtout).
SEGMENT_PREFIX = "seg-"
#: Length, energy and slip of each belt section over time.
BELT_SECTIONS_CSV = "restraint_belt_sections.csv"
MAX_ANYWHERE = "belt_max_force_anywhere"


def build_belt_extras(system: Optional[BeltSystem], files: Sequence[ResolvedInclude],
                      belt_dictionary: Mapping[str, object], has_sbtout: bool = True,
                      hardware: Optional[BeltHardware] = None,
                      sections: Sequence["BeltSection"] = ()) -> CriteriaBundle:
    """Dynasaur requests (region ``BELT``): anchor element forces, the highest
    force over all 1D belt elements (``max_in_row``), the internal energy of
    each webbing part (matsum) and the force and pay-out of each discrete-spring
    load limiter (deforc)."""
    bundle = CriteriaBundle()
    for index, limiter in enumerate(hardware.limiters if hardware else []):
        if limiter.kind != "discrete":
            continue                       # retractor limiters: sbtout channels
        name = f"{LIMITER_PREFIX}{index}"
        bundle.objects.append({"type": "DISCRETE", "name": name, "id": [limiter.element]})
        bundle.visualizations.append(visualization(
            f"{name}_force", BELT, _channel("DISCRETE", name, "time"),
            _channel("DISCRETE", name, "resultant_force"), f"force [kN]|{limiter.label}"))
        bundle.visualizations.append(visualization(
            f"{name}_payout", BELT, _channel("DISCRETE", name, "time"),
            _channel("DISCRETE", name, "displacement"), f"pay-out [mm]|{limiter.label}"))
    if system is not None and system.one_d and has_sbtout:
        anchors = belt_anchor_elements(system, files, belt_dictionary)
        for index, (label, eid) in enumerate(anchors.items()):
            name = f"{ANCHOR_PREFIX}{index}"
            bundle.objects.append({"type": "SEAT_BELT", "name": name, "id": [eid]})
            bundle.visualizations.append(visualization(
                f"{name}_force", BELT, _channel("SEAT_BELT", name, "time"),
                _channel("SEAT_BELT", name, "belt_force"), f"belt force [kN]|{label}"))
        bundle.objects.append({"type": "SEAT_BELT", "name": ALL_BELTS,
                               "id": sorted(system.one_d)})
        bundle.visualizations.append(visualization(
            MAX_ANYWHERE, BELT, _channel("SEAT_BELT", ALL_BELTS, "time"),
            {"function": {"name": "max_in_row", "param": {"data_vector": {
                "type": "SEAT_BELT", "ID": ALL_BELTS, "array": ["(all, belt_force)"]}}}},
            "belt force [kN]"))
        # every 1D element of the belt sections: force and length (sbtout)
        for eid in sorted({e for s in sections if s.kind == "1D" for e in s.elements}):
            name = f"{SEGMENT_PREFIX}{eid}"
            bundle.objects.append({"type": "SEAT_BELT", "name": name, "id": [eid]})
            for channel, label in (("belt_force", "belt force [kN]"),
                                   ("belt_length", "belt length [mm]")):
                bundle.visualizations.append(visualization(
                    f"{name}_{channel}", BELT, _channel("SEAT_BELT", name, "time"),
                    _channel("SEAT_BELT", name, channel), label))
    for pid, label in dict(belt_dictionary.get("webbing_parts", {})).items():
        name = f"{FABRIC_PREFIX}{pid}"
        bundle.objects.append({"type": "ENERGY_PART", "name": name, "id": [int(pid)]})
        bundle.visualizations.append(visualization(
            f"{name}_internal_energy", BELT, _channel("ENERGY_PART", name, "time"),
            _channel("ENERGY_PART", name, "internal_energy"), f"internal energy [J]|{label}"))
    return bundle


def _limiter_series(limiter: Limiter, index: int, series: Mapping[str, tuple],
                    belt_dictionary: Mapping[str, object]):
    """``(time, force, pay-out)`` of one limiter from the Dynasaur BELT CSV."""
    if limiter.kind == "discrete":
        force = series.get(f"{LIMITER_PREFIX}{index}_force")
        payout = series.get(f"{LIMITER_PREFIX}{index}_payout")
    else:
        role = next((r for r, e in dict(belt_dictionary.get("retractors", {})).items()
                     if int(e.get("id", -1)) == limiter.element), None)
        force = series.get(f"{role}_retractor_force")
        payout = series.get(f"{role}_retractor_pull_out")
    if force is None or payout is None:
        return None
    n = min(force[1].size, payout[1].size)
    return force[0][:n], force[1][:n], payout[1][:n]


def assess_limiters(series: Mapping[str, tuple], hardware: Optional[BeltHardware],
                    belt_dictionary: Mapping[str, object],
                    columns: Dict[str, Tuple[np.ndarray, np.ndarray]]
                    ) -> Dict[str, Tuple[str, str, float]]:
    """Limiter values per limiter (``limiter_<value>[label]``) and, for the
    limiter carrying the highest force, the page summary keys
    (``load_limiter_*``, ``limiter_energy``). Adds force, pay-out and the
    model's force/pay-out curve to ``columns``."""
    from restraint_system_analysis.belt_hardware import limiter_metrics

    derived: Dict[str, Tuple[str, str, float]] = {}
    main: Optional[Dict[str, Tuple[str, float]]] = None
    for index, limiter in enumerate(hardware.limiters if hardware else []):
        data = _limiter_series(limiter, index, series, belt_dictionary)
        if data is None:
            continue
        time, force, payout = data
        metrics = limiter_metrics(limiter, time, force, payout)
        columns[f"limiter|{limiter.label}"] = (time, force)
        columns[f"limiterpayout|{limiter.label}"] = (time, payout)
        columns[f"limitercurve|{limiter.label}"] = (limiter.deflection, limiter.force)
        for key, (unit, value) in metrics.items():
            derived[f"limiter_{key}[{limiter.label}]"] = (BELT, unit, value)
        if main is None or metrics["peak_force"][1] > main["peak_force"][1]:
            main = metrics
    if main is not None:
        for key, name in (("level", "load_limiter_level"), ("top_level", "load_limiter_top_level"),
                          ("reached", "load_limiter_reached"), ("onset", "load_limiter_onset"),
                          ("peak_force", "load_limiter_peak_force"),
                          ("payout", "load_limiter_payout"), ("energy", "limiter_energy")):
            if key in main:
                derived[name] = (BELT, main[key][0], main[key][1])
    return derived


BELT_LAYOUT_JSON = "restraint_belt_layout.json"


def belt_layout(system: Optional[BeltSystem], files: Sequence[ResolvedInclude],
                belt_dictionary: Mapping[str, object],
                hardware: Optional[BeltHardware] = None,
                sections: Sequence["BeltSection"] = ()) -> dict:
    """Initial belt geometry and its labelled points, for the belt diagram.

    Everything comes from the keywords of the run: 1D belt elements (lines),
    2D belt elements (quads), the retractor, slip rings, anchor elements,
    load-limiter springs and the measuring elements of the belt dictionary.
    Coordinates in mm. (The occupant is drawn on the page from the nodout
    positions at t = 0, because the HBM is often moved by *INCLUDE_TRANSFORM.)

    The element and part of each line and quad, the belt sections, the part
    names and the webbing parts of each belt contact are kept too, so a chart's
    illustration can highlight the belt pieces its lines belong to.
    """
    if system is None or not system.elements:
        return {}
    points = []                       # (label, kind, node ids)
    for role, entry in dict(belt_dictionary.get("belt_elements", {})).items():
        element = system.elements.get(int(entry.get("id", -1)))
        if element:
            points.append((str(entry.get("label", role)), "measuring", element[1]))
    for kind, table in (("retractor", system.retractors), ("slipring", system.sliprings)):
        names = {int(e.get("id", -1)): str(e.get("label", r)) for r, e in
                 dict(belt_dictionary.get(kind + "s", {})).items()}
        for entity in table:
            node = system.hardware_node(kind, entity)
            if node is not None:
                points.append((names.get(entity, f"{kind} {entity}"), kind, (node,)))
    for label, eid in belt_anchor_elements(system, files, belt_dictionary).items():
        element = system.elements.get(eid)
        if element:
            points.append((label, "anchor", element[1]))
    for limiter in (hardware.limiters if hardware else []):
        if limiter.nodes:
            points.append((limiter.label, "limiter", limiter.nodes))

    wanted = {n for _pid, nodes in system.elements.values() for n in nodes}
    wanted |= {n for _l, _k, nodes in points for n in nodes}
    coords = read_node_coordinates(files, sorted(wanted))

    def xyz(nodes) -> Optional[List[float]]:
        found = [coords[n] for n in nodes if n in coords]
        return [round(float(v), 2) for v in np.mean(found, axis=0)] if found else None

    lines = [(eid, pid, a, b) for eid, (pid, (a, b)) in system.one_d.items()
             if a in coords and b in coords]
    quads = [(eid, pid, nodes) for eid, (pid, nodes) in system.two_d.items()
             if all(n in coords for n in nodes)]
    part_labels = {str(k): str(v) for k, v in dict(belt_dictionary.get("webbing_parts", {})).items()}
    return {
        "lines": [[xyz([a]), xyz([b])] for _e, _p, a, b in lines],
        "line_elements": [eid for eid, _p, _a, _b in lines],
        "line_parts": [pid for _e, pid, _a, _b in lines],
        "quads": [[xyz([n]) for n in nodes] for _e, _p, nodes in quads],
        "quad_parts": [pid for _e, pid, _n in quads],
        "points": [{"label": label, "kind": kind, "xyz": xyz(nodes)}
                   for label, kind, nodes in points if xyz(nodes) is not None],
        "part_labels": part_labels,
        "sections": [{"label": s.label, "kind": s.kind, "elements": list(s.elements),
                      "part": s.part} for s in sections],
        "contacts": {str(entry.get("label", role)): [int(p) for p in entry.get("webbing_parts", [])]
                     for role, entry in dict(belt_dictionary.get("contacts", {})).items()},
    }


@dataclass
class BeltSection:
    """One stretch of the belt system between two pieces of hardware.

    ``kind`` "1D": a chain of 1D seatbelt elements (``elements``), cut at slip
    rings, at the retractor, at anchors and where it joins the 2D webbing.
    ``kind`` "2D": one webbing part (``part``). ``rings``: slip-ring roles of the
    belt dictionary at the ends of the section (their slip moves webbing in or out).
    """

    label: str
    kind: str
    elements: List[int] = field(default_factory=list)
    part: Optional[int] = None
    rings: List[str] = field(default_factory=list)
    #: what is at the ends / joined to it, in walking order (makes ``label``)
    names: List[str] = field(default_factory=list)


def belt_sections(system: Optional[BeltSystem], files: Sequence[ResolvedInclude],
                  belt_dictionary: Mapping[str, object]) -> List[BeltSection]:
    """The belt system cut into sections, ordered from the retractor to the anchor.

    Everything comes from the keywords: 1D elements are joined through shared
    nodes, except across a slip ring (its two side elements); each connected
    chain is a 1D section, named after what is at its ends (retractor, slip
    rings, anchors, 2D webbing parts). Each 2D webbing part is a 2D section.
    Names come from the belt dictionary (``retractors``, ``sliprings``,
    ``webbing_parts``), else from the IDs."""
    if system is None or not system.one_d:
        return []
    one_d = system.one_d
    ring_roles = {int(e.get("id", -1)): role for role, e in
                  dict(belt_dictionary.get("sliprings", {})).items()}
    ring_names = {int(e.get("id", -1)): str(e.get("label", role)) for role, e in
                  dict(belt_dictionary.get("sliprings", {})).items()}
    part_names = {int(k): str(v) for k, v in dict(belt_dictionary.get("webbing_parts", {})).items()}
    retractor_names = {int(e.get("id", -1)): str(e.get("label", role)) for role, e in
                       dict(belt_dictionary.get("retractors", {})).items()}

    def ring_side_members(entity: int) -> List[int]:
        if entity in system.elements:
            return [entity]
        return [e for e in system.shell_sets.get(entity, []) if e in system.elements]

    cut = set()                                  # element pairs not joined (slip rings)
    for ring in system.sliprings.values():
        sides = ring.get("elements") or ()
        if len(sides) == 2:
            cut.add(frozenset(sides))
    by_node: Dict[int, List[int]] = {}
    for eid, (_pid, nodes) in one_d.items():
        for node in nodes:
            by_node.setdefault(node, []).append(eid)
    # Free ends lying on another free end (two coincident nodes) are joined too.
    ends = free_belt_ends(system)
    two_d_nodes: Dict[int, set] = {}
    for eid, (pid, nodes) in system.two_d.items():
        two_d_nodes.setdefault(pid, set()).update(nodes)
    coords = read_node_coordinates(
        files, [n for _e, n in ends] + [n for ns in two_d_nodes.values() for n in ns])
    for i, (ea, na) in enumerate(ends):
        for eb, nb in ends[i + 1:]:
            if (na in coords and nb in coords and ea != eb
                    and np.linalg.norm(coords[na] - coords[nb]) <= JOINED_END_TOL_MM):
                by_node.setdefault(na, []).append(eb)
                by_node.setdefault(nb, []).append(ea)
    # 1D chains: connected components through shared nodes, not across a ring
    component: Dict[int, int] = {}
    chains: List[List[int]] = []
    for start in sorted(one_d):
        if start in component:
            continue
        chain, queue = [], [start]
        component[start] = len(chains)
        while queue:
            eid = queue.pop()
            chain.append(eid)
            for node in one_d[eid][1]:
                for near in by_node.get(node, []):
                    if near not in component and frozenset((eid, near)) not in cut:
                        component[near] = len(chains)
                        queue.append(near)
        chains.append(sorted(chain))

    part_points = {pid: np.array([coords[n] for n in ns if n in coords])
                   for pid, ns in two_d_nodes.items()}
    anchors = belt_anchor_elements(system, files, belt_dictionary)
    anchor_of = {eid: label.split(" (")[0] for label, eid in anchors.items()}
    retractor_of = {r.get("element"): retractor_names.get(rid, f"retractor {rid}")
                    for rid, r in system.retractors.items()}

    sections: List[BeltSection] = []
    links: Dict[int, set] = {}                   # section index -> joined sections
    part_index: Dict[int, int] = {}
    for pid in sorted(two_d_nodes):
        part_index[pid] = len(sections)
        sections.append(BeltSection(part_names.get(pid, f"part {pid}"), "2D", part=pid))
    for chain in chains:
        index = len(sections)
        nodes = {n for e in chain for n in one_d[e][1]}
        start_names, end_names, middle, rings = [], [], [], []
        for eid in chain:
            if eid in retractor_of:
                start_names.append(retractor_of[eid])
            if eid in anchor_of and anchor_of[eid] not in start_names:
                end_names.append(anchor_of[eid])
        for rid, ring in system.sliprings.items():
            sides = ring.get("elements") or ()
            if any(e in chain for e in sides):
                middle.append(ring_names.get(rid, f"slip ring {rid}"))
                if rid in ring_roles:
                    rings.append(ring_roles[rid])
                for e in sides:              # the section on the other side of the ring
                    other = component.get(e)
                    if other is not None and e not in chain:
                        links.setdefault(index, set()).add(other + len(two_d_nodes))
        chain_ends = [n for e, n in ends if e in chain and n in coords]
        for pid, pnodes in two_d_nodes.items():
            points = part_points[pid]
            # joined to the 2D webbing: a shared node, or an end lying on it
            near = bool(points.size) and any(
                float(np.min(np.linalg.norm(points - coords[n], axis=1))) <= TRANSITION_TOL_MM
                for n in chain_ends)
            if nodes & pnodes or near:
                middle.append(part_names.get(pid, f"part {pid}"))
                links.setdefault(index, set()).add(part_index[pid])
                links.setdefault(part_index[pid], set()).add(index)
        names = list(dict.fromkeys(start_names + middle + end_names))
        sections.append(BeltSection(" → ".join(names) if names else f"1D belt {chain[0]}",
                                    "1D", elements=chain, rings=rings, names=names))
    # 2D parts joined to each other (shared nodes) or through a 2D slip ring
    for a, na in two_d_nodes.items():
        for b, nb in two_d_nodes.items():
            if a < b and na & nb:
                links.setdefault(part_index[a], set()).add(part_index[b])
                links.setdefault(part_index[b], set()).add(part_index[a])
    for rid, ring in system.sliprings.items():
        parts = [{system.elements[e][0] for e in ring_side_members(s)
                  if len(system.elements[e][1]) == 4} for s in ring.get("elements") or ()]
        touched = set().union(*parts) if parts else set()
        for pid in touched:
            if rid in ring_roles:
                sections[part_index[pid]].rings.append(ring_roles[rid])
        if len(parts) == 2:
            for a in parts[0]:
                for b in parts[1]:
                    links.setdefault(part_index[a], set()).add(part_index[b])
                    links.setdefault(part_index[b], set()).add(part_index[a])
    # order: walk the belt from the retractor's section (else the first one)
    first = next((i for i, s in enumerate(sections)
                  if s.kind == "1D" and any(e in retractor_of for e in s.elements)), 0)
    order, seen, queue = [], {first}, [first]
    while queue:
        index = queue.pop(0)
        order.append(index)
        for near in sorted(links.get(index, ())):
            if near not in seen:
                seen.add(near)
                queue.append(near)
    order += [i for i in range(len(sections)) if i not in seen]
    ordered = [sections[i] for i in order]
    # name each 1D section in walking order: what it shares with the section
    # before it comes first ("D-ring → guide" becomes "guide → D-ring")
    for before, section in zip(ordered, ordered[1:]):
        if section.kind == "1D" and len(section.names) > 1:
            shared = set(section.names) & (set(before.names) | {before.label})
            first_names = [n for n in section.names if n in shared]
            if first_names:
                section.names = first_names + [n for n in section.names if n not in shared]
                section.label = " → ".join(section.names)
    return ordered


def slipring_side_labels(system: Optional[BeltSystem], ring_id: int,
                         belt_dictionary: Mapping[str, object]) -> Dict[int, str]:
    """Name the two belt sides of a slip ring (sbtout ``ring_fb1`` / ``ring_fb2``)
    after the belt part each side leads to, e.g. ``{1: "Lap webbing", 2: ...}``.

    A side is given in ``*ELEMENT_SEATBELT_SLIPRING`` as a belt element (1D) or
    a shell set (2D belt). From its elements the belt mesh is followed outward
    (elements sharing nodes, never through the other side) to the first element
    of another belt part; that part's label (``webbing_parts`` of the belt
    dictionary, else "part <id>") names the side."""
    ring = (system.sliprings.get(ring_id) if system else None) or {}
    sides = ring.get("elements")
    if not sides:
        return {}

    def members(entity: int) -> List[int]:
        if entity in system.elements:
            return [entity]
        return [e for e in system.shell_sets.get(entity, []) if e in system.elements]

    start = [members(entity) for entity in sides]
    by_node: Dict[int, List[int]] = {}
    for eid, (_pid, nodes) in system.elements.items():
        for node in nodes:
            by_node.setdefault(node, []).append(eid)
    names = {int(k): str(v) for k, v in dict(belt_dictionary.get("webbing_parts", {})).items()}
    out: Dict[int, str] = {}
    for index, own in enumerate(start):
        other = set(start[1 - index]) if len(start) == 2 else set()
        if not own:
            continue
        home = {system.elements[e][0] for e in own}
        seen, queue, found = set(own) | other, list(own), None
        while queue and found is None:
            nxt = []
            for eid in queue:
                for node in system.elements[eid][1]:
                    for near in by_node.get(node, []):
                        if near in seen:
                            continue
                        seen.add(near)
                        if system.elements[near][0] not in home:
                            found = system.elements[near][0]
                            break
                        nxt.append(near)
                    if found is not None:
                        break
                if found is not None:
                    break
            queue = nxt
        if found is not None:
            out[index + 1] = names.get(found, f"part {found}")
    return out


def assess_belt_extras(belt_csv: Optional[str], run_dir: Path, output_dir: Path,
                       belt_dictionary: Mapping[str, object],
                       hardware: Optional[BeltHardware] = None,
                       system: Optional[BeltSystem] = None
                       ) -> Dict[str, Tuple[str, str, float]]:
    """Anchor forces, highest belt force and fabric energy from the Dynasaur BELT
    CSV (plus the buckle slip-ring forces, which Dynasaur does not offer); writes
    the histories to :data:`BELT_EXTRA_CSV` and returns the peak values."""
    from restraint_system_analysis.airbag import write_series_csv
    from restraint_system_analysis.hbm import csv_series, read_dynasaur_csv

    series = csv_series(belt_csv)
    labels: Dict[str, str] = {}
    if belt_csv and Path(belt_csv).is_file():
        meta, _values = read_dynasaur_csv(belt_csv)
        for column in range(1, meta.shape[1]):
            text = str(meta.iloc[2, column])
            if "|" in text:
                labels[str(meta.iloc[1, column]).strip()] = text.split("|", 1)[1]
    columns: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    derived: Dict[str, Tuple[str, str, float]] = {}

    retractors = {str(entry.get("label", role)): role for role, entry in
                  dict(belt_dictionary.get("retractors", {})).items()}
    for name, data in series.items():
        if name.startswith(ANCHOR_PREFIX):
            columns["anchor|" + labels.get(name, name)] = data
    for label, role in retractors.items():
        data = series.get(f"{role}_retractor_force")
        if data is not None:
            columns[f"anchor|{label} (retractor force)"] = data
    buckle = dict(belt_dictionary.get("sliprings", {})).get("buckle")
    if buckle:
        ring = _read_ring_forces(run_dir, int(buckle["id"]))
        if ring is not None:
            sides = slipring_side_labels(system, int(buckle["id"]), belt_dictionary)
            for side, values in ((1, ring[1]), (2, ring[2])):
                where = (f"{sides[side]} side" if side in sides else f"belt side {side}")
                columns[f"anchor|{buckle.get('label', 'Buckle')}: {where}"] = (
                    ring[0], values)

    fabric = {labels.get(n, n): data for n, data in series.items()
              if n.startswith(FABRIC_PREFIX)}
    total = None
    for label, (time, values) in fabric.items():
        columns["fabric|" + label] = (time, values)
        if "1D" not in label:
            total = values.copy() if total is None else total[:values.size] + values[:total.size]
            total_time = time[:total.size]
    if total is not None:
        columns["fabric|Sum of the fabric (2D) parts"] = (total_time, total)
        derived["belt_fabric_energy_max"] = (BELT, "J", float(np.nanmax(total)))

    for name, (_time, values) in columns.items():
        kind, label = name.split("|", 1)
        if kind == "anchor" and values.size:
            derived["belt_anchor_peak_force[%s]" % label] = (
                BELT, "kN", float(np.nanmax(values)))
    derived.update(assess_limiters(series, hardware, belt_dictionary, columns))
    anywhere = series.get(MAX_ANYWHERE)
    if anywhere is not None and anywhere[1].size:
        k = int(np.nanargmax(anywhere[1]))
        derived["belt_max_force"] = (BELT, "kN", float(anywhere[1][k]))
        derived["belt_max_force_time"] = (BELT, "ms", float(anywhere[0][k]))
    write_series_csv(columns, Path(output_dir) / BELT_EXTRA_CSV)
    return derived


def section_work(time: np.ndarray, force: np.ndarray, length: np.ndarray) -> np.ndarray:
    """Work done on one 1D belt element, cumulative: integral of force x d(length)
    (kN x mm = J). Next to a slip ring the length also changes because webbing
    slides through the ring, so this is the energy put into the element, not
    only its stretch energy."""
    if time.size < 2:
        return np.zeros_like(time)
    dl = np.diff(length)
    mean_force = 0.5 * (force[1:] + force[:-1])
    return np.concatenate([[0.0], np.cumsum(mean_force * dl)])


def assess_belt_sections(belt_csv: Optional[str], sections: Sequence[BeltSection],
                         belt_dictionary: Mapping[str, object], output_dir: Path
                         ) -> Dict[str, Tuple[str, str, float]]:
    """Length, energy and slip of every belt section over time.

    1D sections: length = sum of the element lengths, energy = sum of the work
    of their elements (:func:`section_work`), both from sbtout. 2D sections:
    energy = internal energy of the webbing part (matsum); their length is not
    in the binout, so the slip of the slip rings at their ends is given instead.
    Writes :data:`BELT_SECTIONS_CSV` and returns the summary values."""
    from restraint_system_analysis.airbag import write_series_csv
    from restraint_system_analysis.hbm import csv_series

    series = csv_series(belt_csv)
    ring_names = {role: str(e.get("label", role)) for role, e in
                  dict(belt_dictionary.get("sliprings", {})).items()}
    columns: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    derived: Dict[str, Tuple[str, str, float]] = {}
    for index, section in enumerate(sections):
        key = section.label
        derived[f"belt_section_order[{key}]"] = (BELT, "-", float(index))
        derived[f"belt_section_is_2d[{key}]"] = (BELT, "-", float(section.kind == "2D"))
        energy = None
        if section.kind == "1D":
            pairs = [(series.get(f"{SEGMENT_PREFIX}{e}_belt_force"),
                      series.get(f"{SEGMENT_PREFIX}{e}_belt_length")) for e in section.elements]
            pairs = [(f, l) for f, l in pairs if f is not None and l is not None]
            if pairs:
                time = pairs[0][1][0]
                n = min(min(f[1].size, l[1].size) for f, l in pairs)
                length = np.sum([l[1][:n] for _f, l in pairs], axis=0)
                energy = np.sum([section_work(time[:n], f[1][:n], l[1][:n])
                                 for f, l in pairs], axis=0)
                time = time[:n]
                columns[f"length|{key}"] = (time, length)
                derived[f"belt_section_length_start[{key}]"] = (BELT, "mm", float(length[0]))
                change = length - length[0]
                k = int(np.argmax(np.abs(change)))
                derived[f"belt_section_length_change[{key}]"] = (BELT, "mm", float(change[k]))
        else:
            data = series.get(f"{FABRIC_PREFIX}{section.part}_internal_energy")
            if data is not None:
                time, energy = data
        if energy is not None:
            columns[f"energy|{key}"] = (time, energy)
            derived[f"belt_section_energy[{key}]"] = (BELT, "J", float(energy[-1]))
            derived[f"belt_section_energy_peak[{key}]"] = (BELT, "J", float(np.max(energy)))
        for role in dict.fromkeys(section.rings):
            slip = series.get(f"{role}_ring_slip")
            if slip is not None and section.kind == "2D":
                label = ring_names.get(role, role)
                columns[f"slip|{key}: through {label}"] = slip
                k = int(np.argmax(np.abs(slip[1])))
                derived[f"belt_section_slip[{key}: through {label}]"] = (
                    BELT, "mm", float(slip[1][k]))
    if columns:
        write_series_csv(columns, Path(output_dir) / BELT_SECTIONS_CSV)
    drop_segment_columns(belt_csv)
    return derived


def drop_segment_columns(belt_csv: Optional[str]) -> None:
    """Remove the per-element force and length histories (only inputs of the
    belt sections) from the BELT CSV, which keeps it small and the signal
    browser readable. The CSV keeps Dynasaur's layout (``;``, header rows)."""
    if not belt_csv or not Path(belt_csv).is_file():
        return
    import pandas as pd

    table = pd.read_csv(belt_csv, sep=";", header=None, dtype=str, keep_default_na=False)
    if table.shape[0] < 2:
        return
    keep = [c for c in table.columns
            if not str(table.iloc[1, c]).startswith(SEGMENT_PREFIX)]
    if len(keep) < table.shape[1]:
        table[keep].to_csv(belt_csv, sep=";", header=False, index=False)
