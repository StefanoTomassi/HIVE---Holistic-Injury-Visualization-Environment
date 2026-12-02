"""Strain of the knee ligaments of the human body model.

VIVA+ models each knee ligament as one or more discrete springs (strands); each
spring has its own titled part (dictionary block ``knee_ligaments``). Dynasaur
reads the spring elongation from deforc (``DISCRETE`` / ``displacement``, the same
channel as VIVA+'s ``70_Knee_Ligaments.def``). The strain is that elongation over
the distance of the spring's end nodes at the start of the run, from the
``*ELEMENT_DISCRETE`` and ``*NODE`` cards (an ``*INCLUDE_TRANSFORM`` that only
moves and turns the model does not change it).

* VIVA+'s ``.def`` adds the elongations of the strands; that sum is not the
  elongation of the ligament. Here a ligament's strain is the mean over its
  strands, and the most stretched strand is reported too.
* Strands with the same two end nodes (the anterior and posterior bundle of a
  cruciate) always have the same elongation and count once.
* There is no injury risk: VIVA+ ships no risk function for the knee ligaments.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from restraint_system_analysis.context import CriterionStatus, HbmModel
from restraint_system_analysis.hbm_criteria import LOWER, CriteriaBundle, visualization
from restraint_system_analysis.include_resolver import iter_keyword_blocks

KNEE_CSV = "restraint_knee_ligaments.csv"
STATUS_NAME = "Knee ligament strain"
#: Name prefix of the Dynasaur objects and time histories.
PREFIX = "knee-"


@dataclass(frozen=True)
class Strand:
    """One discrete spring of a knee ligament."""

    name: str       # e.g. "MCL1-L"
    ligament: str   # key of the dictionary block, e.g. "MCL"
    side: str       # "L" / "R"
    element: int
    length: float   # distance of the end nodes at the start [mm]
    nodes: Tuple[int, ...] = ()


def ligament_labels(dictionary: Mapping[str, object]) -> Dict[str, str]:
    """``{ligament key: label}`` in the order of the dictionary."""
    spec = dict(dictionary.get("knee_ligaments", {}))
    return {key: str(entry.get("label", key))
            for key, entry in dict(spec.get("ligaments", {})).items()}


def find_strands(model: HbmModel, dictionary: Mapping[str, object]) -> List[Strand]:
    """The knee ligament springs of the model, each pair of end nodes once."""
    from restraint_system_analysis.seatbelt import read_node_coordinates

    spec = dict(dictionary.get("knee_ligaments", {}))
    pattern = str(spec.get("part_pattern", ""))
    parts: Dict[int, Tuple[str, str, str]] = {}       # part -> (name, ligament, side)
    for key, entry in dict(spec.get("ligaments", {})).items():
        for strand in entry.get("strands", []):
            for side in spec.get("sides", ["L", "R"]):
                part = model.parts.get(pattern.format(strand=strand, side=side))
                if part is not None:
                    parts[part] = (f"{strand}-{side}", key, side)
    if not parts:
        return []
    springs: List[Tuple[int, int, Tuple[int, int]]] = []   # (element, part, end nodes)
    for include in model.files:
        offsets = include.offsets
        for _keyword, lines in iter_keyword_blocks(
                include.path, lambda k: k.startswith("*ELEMENT_DISCRETE")):
            for line in lines:
                try:
                    eid, pid, a, b = (int(line[i:i + 8]) for i in (0, 8, 16, 24))
                except ValueError:
                    continue
                if pid + offsets.part in parts:
                    springs.append((eid + offsets.element, pid + offsets.part,
                                    (a + offsets.node, b + offsets.node)))
    coords = read_node_coordinates(model.files, sorted({n for _e, _p, ends in springs
                                                        for n in ends}))
    strands, seen = [], set()
    for eid, pid, (a, b) in springs:
        if a not in coords or b not in coords or frozenset((a, b)) in seen:
            continue
        length = float(np.linalg.norm(coords[a] - coords[b]))
        if length <= 0:
            continue
        seen.add(frozenset((a, b)))
        name, ligament, side = parts[pid]
        strands.append(Strand(name, ligament, side, eid, length, (a, b)))
    return strands


def build_knee_ligaments(strands: Sequence[Strand]) -> CriteriaBundle:
    """Dynasaur requests: elongation of every strand over time (deforc)."""
    bundle = CriteriaBundle()
    for strand in strands:
        name = PREFIX + strand.name
        bundle.objects.append({"type": "DISCRETE", "name": name, "id": [strand.element]})
        bundle.visualizations.append(visualization(
            f"{name}_displacement", LOWER,
            {"type": "DISCRETE", "ID": name, "array": ["(0, time)"]},
            {"type": "DISCRETE", "ID": name, "array": ["(0, displacement)"]},
            "elongation [mm]"))
    return bundle


def assess_knee_ligaments(lower_csv: Optional[str], strands: Sequence[Strand],
                          output_dir: Path) -> Tuple[Dict[str, Tuple[str, str, float]],
                                                     CriterionStatus]:
    """Strain histories (:data:`KNEE_CSV`, mean of the strands in %) and peaks."""
    from restraint_system_analysis.airbag import write_series_csv
    from restraint_system_analysis.hbm import csv_series

    if not strands:
        return {}, CriterionStatus(STATUS_NAME, LOWER, False,
                                   "knee ligament springs not found in the model")
    series = csv_series(lower_csv)
    grouped: Dict[Tuple[str, str], List[Tuple[Strand, np.ndarray, np.ndarray]]] = {}
    for strand in strands:
        data = series.get(f"{PREFIX}{strand.name}_displacement")
        if data is not None and data[1].size:
            grouped.setdefault((strand.ligament, strand.side), []).append((strand, *data))
    if not grouped:
        return {}, CriterionStatus(
            STATUS_NAME, LOWER, False, "no spring elongation in the output: add "
            "*DATABASE_DEFORC and the springs to *DATABASE_HISTORY_DISCRETE_SET")
    columns: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    derived: Dict[str, Tuple[str, str, float]] = {}
    for (ligament, side), found in grouped.items():
        n = min(values.size for _s, _t, values in found)
        time = found[0][1][:n]
        strains = np.array([100.0 * values[:n] / strand.length for strand, _t, values in found])
        mean = strains.mean(axis=0)
        k = int(np.argmax(mean))
        key = f"{ligament}_{side}"
        columns[f"{ligament}|{side}"] = (time, mean)
        derived[f"knee_strain_{key}"] = (LOWER, "%", float(mean[k]))
        derived[f"knee_strain_time_{key}"] = (LOWER, "ms", float(time[k]))
        derived[f"knee_strand_strain_{key}"] = (LOWER, "%", float(strains.max()))
        derived[f"knee_elongation_{key}"] = (
            LOWER, "mm", float(max(values[:n].max() for _s, _t, values in found)))
    write_series_csv(columns, Path(output_dir) / KNEE_CSV)
    return derived, CriterionStatus(STATUS_NAME, LOWER, True)
