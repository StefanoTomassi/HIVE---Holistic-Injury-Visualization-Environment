"""How the occupant was stopped: which part of the car took its kinetic energy.

Seen from the road, the occupant travels at the speed of the car before the
crash and comes to rest. Every contact between occupant and car slows it. With
the occupant's total momentum ``P`` and mass ``M`` (all human body model parts):

* energy of the body as a whole: ``E = |P|^2 / (2 M)``;
* work of one contact: integral of ``F . v`` dt, with ``F`` the contact force on
  the occupant and ``v = P / M``. The sum over all contacts is the change of
  ``E`` (Newton's second law for the centre of mass), so each contact gets the
  energy it took. The motion of the limbs relative to the body is not in ``E``.

The cockpit models start at rest and are pushed by the crash pulse. The speed
seen from the road is therefore the model speed minus the car's final speed.

What is left over (gravity, forces between two output times, contacts without
output) is reported as "not assigned", so a reader can judge the result.

Dynasaur reads the momentum (matsum, summed over the parts) and the contact
forces (rcforc). Only the part velocities, needed once for the mass, are read
with lasso: the ``mass`` channel of matsum holds the added mass only.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from restraint_system_analysis.context import CriterionStatus, HbmModel, ResolvedInclude
from restraint_system_analysis.hbm_criteria import (
    LOADS,
    MOTION,
    VEHICLE_REFERENCE,
    CriteriaBundle,
    visualization,
)
from restraint_system_analysis.include_resolver import iter_keyword_blocks

ENERGY_CSV = "restraint_occupant_energy.csv"
STATUS_NAME = "Occupant energy (how the occupant was stopped)"
OBJECT = "occupant-energy"
AXES = ("x", "y", "z")
OTHER, LEFT, NOT_ASSIGNED = "Other contacts", "Still moving", "Not assigned"

#: HIVE display rules, not from a standard: above WARN the page warns, above
#: LIMIT the split is not shown.
UNEXPLAINED_WARN = 5.0
UNEXPLAINED_LIMIT = 10.0
#: Contact groups below this share of the start energy are drawn as "Other contacts".
SMALL_SHARE = 0.01
#: A group "works" from 5 % to 95 % of the energy it takes.
WINDOW = (0.05, 0.95)
#: The car must have reached its final speed (this share of the speed change
#: may still follow over the last ``END_MS``), else the start speed is unknown.
END_MS, END_SHARE = 5.0, 0.02
#: Below this speed change (m/s = mm/ms) there is no crash, e.g. a settling run.
MIN_SPEED_CHANGE = 1.0


@dataclass(frozen=True)
class OccupantContact:
    """One contact between the occupant and the car."""

    contact_id: int
    title: str
    side: str  # rcforc side on the occupant: "m" = first surface, "s" = second

    @property
    def object_name(self) -> str:
        return f"{OBJECT}-{self.contact_id}"


# --- finding the contacts -----------------------------------------------------
def _int(text: str) -> Optional[int]:
    try:
        return int(float(text))
    except ValueError:
        return None


def _contact_cards(files: Sequence[ResolvedInclude]
                   ) -> List[Tuple[int, str, List[Tuple[int, int]], bool]]:
    """``(contact ID, title, [(set or part ID, type) of both surfaces], file is
    included with an ID offset)``; only the human body model is."""
    found = []
    for include in files:
        try:
            for keyword, lines in iter_keyword_blocks(
                    include.path, lambda k: k.startswith("*CONTACT") and k.endswith("_ID")):
                if "TRANSDUCER" in keyword:  # measures a force, does not add one
                    continue
                data = [line for line in lines if line.strip()]
                if len(data) < 2:
                    continue
                cid = _int(data[0][:10])
                fields = [_int(data[1][i * 10:(i + 1) * 10]) for i in range(4)]
                if cid is None or None in fields:
                    continue
                offsets = include.offsets
                shift = {2: offsets.set, 3: offsets.part}
                surfaces = [(fields[i] + shift.get(fields[i + 2], 0), fields[i + 2])
                            for i in (0, 1)]
                found.append((cid, data[0][10:].strip(), surfaces, offsets.part != 0))
        except OSError:
            continue
    return found


Ranges = List[Tuple[int, int]]


def _numbers(lines: Sequence[str]) -> List[int]:
    return [n for line in lines for n in
            (_int(line[i:i + 10]) for i in range(0, len(line.rstrip()), 10)) if n]


def part_sets(files: Sequence[ResolvedInclude]) -> Dict[int, Ranges]:
    """``{set ID: part ID ranges}`` of every part set, offsets applied.

    Understands ``*SET_PART`` / ``_LIST`` (part IDs), ``_LIST_GENERATE`` (from-to
    pairs) and ``_ADD`` (other part sets, resolved here)."""
    direct: Dict[int, Ranges] = {}
    added: Dict[int, List[int]] = {}
    for include in files:
        offsets = include.offsets
        try:
            for keyword, lines in iter_keyword_blocks(
                    include.path, lambda k: k.startswith("*SET_PART")):
                kind = keyword.replace("_TITLE", "")
                if kind not in ("*SET_PART", "*SET_PART_LIST", "*SET_PART_LIST_GENERATE",
                                "*SET_PART_ADD"):
                    continue  # e.g. _GENERAL, _TREE, _GENERATE_INCREMENT: not read
                data = [line for line in lines if line.strip()]
                if keyword.endswith("_TITLE"):
                    data = data[1:]
                sid = _int(data[0][:10]) if data else None
                if sid is None:
                    continue
                numbers = _numbers(data[1:])
                if kind == "*SET_PART_ADD":
                    added[sid + offsets.set] = [n + offsets.set for n in numbers]
                elif kind == "*SET_PART_LIST_GENERATE":
                    direct[sid + offsets.set] = [
                        (a + offsets.part, b + offsets.part)
                        for a, b in zip(numbers[::2], numbers[1::2])]
                else:
                    direct[sid + offsets.set] = [(p + offsets.part,) * 2 for p in numbers]
        except OSError:
            continue

    def resolve(sid: int, seen: Tuple[int, ...] = ()) -> Ranges:
        if sid in direct or sid in seen:
            return direct.get(sid, [])
        return [r for member in added.get(sid, []) for r in resolve(member, seen + (sid,))]

    return {sid: resolve(sid) for sid in set(direct) | set(added)}


def hbm_part_range(model: HbmModel, dictionary: Mapping[str, object]) -> Optional[Tuple[int, int]]:
    """Part ID range of the human body model in this run."""
    ids = dict(dictionary.get("hbm_part_range", {})).get("ids")
    if not isinstance(ids, list) or len(ids) != 2:
        return None
    return int(ids[0]) + model.offsets.part, int(ids[1]) + model.offsets.part


def occupant_contacts(files: Sequence[ResolvedInclude],
                      part_range: Tuple[int, int]) -> List[OccupantContact]:
    """Contacts with human body model parts on exactly one side.

    Surfaces given as a part set (type 2, see :func:`part_sets`) or a part
    (type 3) are understood. A
    contact of the human model's own files with another kind of surface joins
    two body parts (e.g. ligaments to bone) and is left out.
    """
    cards = _contact_cards(files)
    sets = part_sets(files)

    def on_occupant(surface: Tuple[int, int]) -> bool:
        sid, kind = surface
        ranges = sets.get(sid, []) if kind == 2 else [(sid, sid)] if kind == 3 else []
        return any(low <= part_range[1] and high >= part_range[0] for low, high in ranges)

    found = []
    for cid, title, (first, second), own in cards:
        if own and not {first[1], second[1]} <= {2, 3}:
            continue
        a, b = on_occupant(first), on_occupant(second)
        if a != b:
            found.append(OccupantContact(cid, title or f"Contact {cid}", "m" if a else "s"))
    return found


def group_of(title: str, groups: Sequence[Mapping[str, object]]) -> str:
    """Group label of a contact title (first match); its own title if none matches."""
    for group in groups:
        if re.search(str(group.get("match", "")), title, re.IGNORECASE):
            return str(group["label"])
    return title


# --- Dynasaur requests --------------------------------------------------------
def build_occupant_energy(model: HbmModel, dictionary: Mapping[str, object]
                          ) -> Tuple[CriteriaBundle, List[OccupantContact]]:
    """Momentum of the occupant and the force of each occupant contact."""
    bundle = CriteriaBundle()
    part_range = hbm_part_range(model, dictionary)
    contacts = occupant_contacts(model.files, part_range) if part_range else []
    if not contacts:
        return bundle, []
    bundle.objects.append({"type": "ENERGY_PART", "name": OBJECT, "id_range": list(part_range)})
    time = {"type": "ENERGY_PART", "ID": OBJECT, "array": ["(0, time)"]}
    for axis in AXES:
        total = {"function": {"name": "row_sum", "param": {"matrix": {
            "type": "ENERGY_PART", "ID": OBJECT, "array": [f"(all, {axis}_momentum)"]}}}}
        bundle.visualizations.append(visualization(
            f"{OBJECT}_{axis}_momentum", LOADS, time, total, "momentum"))
    for contact in contacts:
        name = contact.object_name
        bundle.objects.append({"type": "CONTACT", "name": name,
                               "id": [f"{contact.contact_id}{contact.side}"]})
        for axis in AXES:
            bundle.visualizations.append(visualization(
                f"{name}_{axis}_force", LOADS,
                {"type": "CONTACT", "ID": name, "array": ["(0, time)"]},
                {"type": "CONTACT", "ID": name, "array": [f"(0, {axis}_force)"]}, "force"))
    return bundle, contacts


# --- the balance --------------------------------------------------------------
def occupant_mass(run_dir, part_range: Tuple[int, int]) -> Optional[float]:
    """Mass of the occupant's parts (kg), from momentum = mass x velocity of
    each part (matsum, least squares over the whole run)."""
    from lasso.dyna import Binout

    for path in sorted(Path(run_dir).glob("binout*")):
        if "%" in path.name:  # continuation files are read with their main file
            continue
        try:
            binout = Binout(str(path))
            if "matsum" not in binout.read():
                continue
            ids = np.atleast_1d(binout.read("matsum", "ids")).astype(int)
            mine = (ids >= part_range[0]) & (ids <= part_range[1])
            if not mine.any():
                return None
            top, bottom = 0.0, 0.0
            for axis in AXES:
                p = np.asarray(binout.read("matsum", f"{axis}_momentum"), dtype=float)[:, mine]
                v = np.asarray(binout.read("matsum", f"{axis}_rbvelocity"), dtype=float)[:, mine]
                top, bottom = top + (p * v).sum(axis=0), bottom + (v * v).sum(axis=0)
            moving = bottom > 0
            mass = float((top[moving] / bottom[moving]).sum())
            return mass if mass > 0 else None
        except Exception:  # not a binout / channels missing: try the next file
            continue
    return None


@dataclass
class EnergyBalance:
    """Energies in J over ``time`` (ms after the crash start)."""

    time: np.ndarray
    left: np.ndarray
    taken: Dict[str, np.ndarray]

    @property
    def start(self) -> float:
        return float(self.left[0])

    @property
    def not_assigned(self) -> np.ndarray:
        return self.start - self.left - sum(self.taken.values(), np.zeros_like(self.left))

    @property
    def stop_index(self) -> int:
        """Sample with the least energy left: the occupant is stopped."""
        return int(np.argmin(self.left))

    @property
    def unexplained(self) -> float:
        """Largest part not assigned until the occupant is stopped (% of the start energy)."""
        return 100.0 * float(np.max(np.abs(self.not_assigned[:self.stop_index + 1]))) / self.start


def balance(time: np.ndarray, momentum: np.ndarray, mass: float, car_speed: np.ndarray,
            forces: Mapping[str, np.ndarray], start: float) -> EnergyBalance:
    """Split the occupant's energy by contact group.

    ``momentum`` and each force are n x 3 on ``time``; ``car_speed`` is the
    car's final velocity (3,). mm-ms-kg-kN units, so energies are in J.
    """
    speed = momentum / mass - car_speed
    left = 0.5 * mass * (speed ** 2).sum(axis=1)
    begin = min(int(np.searchsorted(time, start - 1e-6)), time.size - 1)
    taken = {}
    for label, force in forces.items():
        power = -(force * speed).sum(axis=1)
        work = np.concatenate([[0.0], np.cumsum(np.diff(time) * 0.5 * (power[1:] + power[:-1]))])
        taken[label] = (work - work[begin])[begin:]
    return EnergyBalance(time[begin:] - time[begin], left[begin:], taken)


def fold_small(result: EnergyBalance) -> EnergyBalance:
    """Contacts that took next to nothing are summed as "Other contacts"."""
    large, small = {}, []
    for label, energy in result.taken.items():
        if label != OTHER and float(np.max(energy)) >= SMALL_SHARE * result.start:
            large[label] = energy
        else:
            small.append(energy)
    if small:
        large[OTHER] = np.sum(small, axis=0)
    return EnergyBalance(result.time, result.left, large)


def _on(time: np.ndarray, series: Sequence[Tuple[np.ndarray, np.ndarray]]) -> np.ndarray:
    return np.stack([np.interp(time, t, v) for t, v in series], axis=1)


def car_motion(motion: Mapping[str, Tuple[np.ndarray, np.ndarray]]
               ) -> Tuple[Optional[np.ndarray], Optional[float], str]:
    """``(final car velocity, time the car starts to change speed, reason)``."""
    series = [motion.get(f"{VEHICLE_REFERENCE}_{axis}_coordinate") for axis in AXES]
    if any(s is None or s[0].size < 10 for s in series):
        return None, None, ("no history node on the car body "
                            "(vehicle_reference_nodes in the HBM dictionary)")
    time = np.arange(series[0][0][0], series[0][0][-1], 1.0)
    if time.size < 4 * END_MS:
        return None, None, "the run is too short"
    place = _on(time, series)
    step = int(END_MS)
    speed = (place[step:] - place[:-step]) / END_MS
    change = np.linalg.norm(speed - speed[0], axis=1)
    if change[-1] < MIN_SPEED_CHANGE:
        return None, None, "the car does not change speed in this run (no crash)"
    if np.linalg.norm(speed[-1] - speed[-1 - step]) > END_SHARE * change[-1]:
        return None, None, "the run ends before the crash pulse is over"
    first = int(np.argmax(change > 0.01 * change[-1]))
    return speed[-1], float(time[first]), ""


def _values(result: EnergyBalance) -> Dict[str, Tuple[str, str, float]]:
    stop = result.stop_index
    values = {
        "occupant_energy_start": (LOADS, "J", result.start),
        "occupant_energy_stop_time": (LOADS, "ms", float(result.time[stop])),
        "occupant_energy_left": (LOADS, "J", float(result.left[stop])),
        "occupant_energy_unexplained": (LOADS, "%", result.unexplained),
    }
    for label, energy in result.taken.items():
        taken = float(energy[stop])
        values[f"occupant_energy_taken[{label}]"] = (LOADS, "J", taken)
        values[f"occupant_energy_share[{label}]"] = (LOADS, "%", 100.0 * taken / result.start)
        if label == OTHER or taken <= 0:
            continue
        rising = energy[:stop + 1]
        power = np.gradient(rising, result.time[:stop + 1])
        for key, level in zip(("from", "to"), WINDOW):
            at = int(np.argmax(rising >= level * rising.max()))
            values[f"occupant_energy_{key}[{label}]"] = (LOADS, "ms", float(result.time[at]))
        values[f"occupant_energy_peak_power[{label}]"] = (LOADS, "kW", float(power.max()))
        values[f"occupant_energy_peak_time[{label}]"] = (
            LOADS, "ms", float(result.time[int(power.argmax())]))
    return values


def assess_occupant_energy(region_csvs: Mapping[str, str], run_dir, model: HbmModel,
                           dictionary: Mapping[str, object],
                           belt_dictionary: Optional[Mapping[str, object]],
                           contacts: Sequence[OccupantContact], output_dir: Path,
                           crash_start: Optional[float] = None,
                           ) -> Tuple[Dict[str, Tuple[str, str, float]], CriterionStatus]:
    """Derived values, the energy CSV and the status of this analysis."""
    from restraint_system_analysis.hbm import csv_series

    def missing(reason: str):
        return {}, CriterionStatus(STATUS_NAME, LOADS, False, reason)

    part_range = hbm_part_range(model, dictionary)
    if not contacts or part_range is None:
        return missing("no contact between the human body model and the car was found "
                       "in the keyword files")
    speed, moved, reason = car_motion(csv_series(region_csvs.get(MOTION)))
    if speed is None:
        return missing(reason)
    loads = csv_series(region_csvs.get(LOADS))
    momentum = [loads.get(f"{OBJECT}_{axis}_momentum") for axis in AXES]
    if any(m is None for m in momentum):
        return missing("no part momentum in the output: add *DATABASE_MATSUM (binary)")
    mass = occupant_mass(run_dir, part_range)
    if mass is None:
        return missing("the mass of the occupant could not be read from matsum")

    time = momentum[0][0]
    groups = list(dict((belt_dictionary or {}).get("occupant_energy", {})).get("groups", []))
    forces: Dict[str, np.ndarray] = {}
    without = []
    for contact in contacts:
        series = [loads.get(f"{contact.object_name}_{axis}_force") for axis in AXES]
        if any(s is None for s in series):
            without.append(contact.title)
            continue
        label = group_of(contact.title, groups)
        forces[label] = forces.get(label, 0.0) + _on(time, series)
    if not forces:
        return missing("no contact forces in the output: add *DATABASE_RCFORC (binary)")

    result = fold_small(balance(time, _on(time, momentum), mass, speed, forces,
                                moved if crash_start is None else crash_start))
    values = _values(result)
    values["occupant_mass"] = (LOADS, "kg", mass)
    note = ("no force output for: " + ", ".join(without)) if without else ""
    path = Path(output_dir) / ENERGY_CSV
    if result.unexplained > UNEXPLAINED_LIMIT:
        path.unlink() if path.exists() else None
        return ({k: values[k] for k in ("occupant_energy_start", "occupant_energy_unexplained",
                                        "occupant_mass")},
                CriterionStatus(STATUS_NAME, LOADS, False, (
                    f"{result.unexplained:.0f} % of the energy cannot be assigned to a contact "
                    f"(limit {UNEXPLAINED_LIMIT:.0f} %). {note}").strip()))
    table = pd.DataFrame({"time": result.time, LEFT: result.left, **result.taken,
                          NOT_ASSIGNED: result.not_assigned})
    table.round(3).to_csv(path, index=False, encoding="utf-8")
    return values, CriterionStatus(STATUS_NAME, LOADS, True, note)


def read_energy_csv(output_dir) -> Optional[EnergyBalance]:
    """The stored split of one run; None when it has none."""
    path = Path(output_dir) / ENERGY_CSV
    if not path.is_file():
        return None
    try:
        table = pd.read_csv(path, encoding="utf-8")
        return EnergyBalance(
            table["time"].to_numpy(float), table[LEFT].to_numpy(float),
            {c: table[c].to_numpy(float) for c in table.columns
             if c not in ("time", LEFT, NOT_ASSIGNED)})
    except (OSError, ValueError, KeyError):
        return None
