"""Neck ligament strain compared with published failure strains.

The ligament parts and their strain limits [%] are the supervisor's whiplash
module data (``whiplash_analysis/VIVAplus_dictionary.txt``, category
"ligaments": Yoganandan 2000 for C2-T1, Mattucci for the craniovertebral
ligaments). VIVA+ models the ligaments as membrane shells; their elements are
not in the ``elout`` history sets, so the strain is read from ``d3plot``
(maximum principal strain, mid-surface) with ``lsreader`` here, in Python.

Following the whiplash module (median element strain, ``percentile 0.5``),
each ligament's strain at a state is the median over its elements; the
reported value is the peak of that median over time. The highest single
element is reported as well.
"""

import csv
import json
import math
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np

from restraint_system_analysis.context import CriterionStatus, HbmModel
from restraint_system_analysis.hbm_criteria import NECK

LIGAMENT_CSV = "restraint_neck_ligaments.csv"
REPO_ROOT = Path(__file__).resolve().parents[1]
COLUMNS = ("ligament", "level", "ligament_type", "peak_median_strain_pct", "peak_time_ms",
           "peak_element_strain_pct", "lower_limit_pct", "upper_limit_pct", "status")
#: Short names of the ligament types used in the VIVA+ part names.
LIGAMENT_TYPES = {
    "ALL": "anterior longitudinal", "PLL": "posterior longitudinal",
    "ISL": "interspinous", "LF": "ligamentum flavum", "CL": "capsular",
    "AAAM": "anterior atlanto-axial membrane", "PAAM": "posterior atlanto-axial membrane",
    "AAOM": "anterior atlanto-occipital membrane", "PAOM": "posterior atlanto-occipital membrane",
    "Alar": "alar", "Apical": "apical", "Cruciform": "cruciform", "Tectoria": "tectorial membrane",
    "Transverse": "transverse", "IL": "cruciform (inferior)",
}


def load_ligament_limits(dictionary: Mapping[str, object]) -> Dict[str, Optional[Tuple[float, float]]]:
    """``{VIVA+ part name: (lower, upper) [%] or None}`` from the whiplash dictionary."""
    spec = dict(dictionary.get("neck_ligaments", {}))
    path = REPO_ROOT / str(spec.get("source_dictionary", "whiplash_analysis/VIVAplus_dictionary.txt"))
    data = json.loads(path.read_text(encoding="utf-8"))
    limits: Dict[str, Optional[Tuple[float, float]]] = {}
    for name, entry in dict(data.get(str(spec.get("category", "ligaments")), {})).items():
        if not name.startswith("NE"):
            continue
        bounds = entry.get("limits") if isinstance(entry, dict) else None
        if isinstance(bounds, dict) and all(isinstance(bounds.get(k), (int, float))
                                            for k in ("lower", "upper")):
            limits[name] = (float(bounds["lower"]), float(bounds["upper"]))
        else:
            limits[name] = None
    return limits


def describe(name: str) -> Tuple[str, str]:
    """(level, type) from a VIVA+ ligament part name, e.g. NE-ligaments-C4-C5-ISL-M."""
    pieces = name.replace("NE-ligaments-", "").replace("NE-ligament-", "").split("-")
    level = "-".join(pieces[:2]) if len(pieces) >= 3 else ""
    kind = pieces[2] if len(pieces) >= 3 else name
    return level, LIGAMENT_TYPES.get(kind, kind)


def classify(strain_pct: float, limits: Optional[Tuple[float, float]]) -> str:
    if limits is None or math.isnan(strain_pct):
        return "no limit"
    lower, upper = limits
    if strain_pct > upper:
        return "above upper limit"
    if strain_pct > lower:
        return "between limits"
    return "below limits"


def find_d3plot(run_dir: Path) -> Optional[Path]:
    path = Path(run_dir) / "d3plot"
    return path if path.is_file() else None


def read_ligament_strains(d3plot: Path, parts: Mapping[str, int]
                          ) -> Dict[str, Tuple[float, float, float]]:
    """``{name: (peak median strain, time of it [ms], peak element strain)}`` as fractions."""
    import lsreader as lr

    # lsreader needs a native Windows path (forward slashes crash the reader)
    reader = lr.D3plotReader(str(Path(d3plot).resolve()))
    states = int(reader.get_data(lr.DataType.D3P_NUM_STATES))
    times = np.asarray(reader.get_data(lr.DataType.D3P_TIMES, ask_for_numpy_array=True),
                       dtype=float).reshape(-1)[:states]
    # Element positions of every ligament in the all-shell arrays (read once).
    all_ids = np.asarray(reader.get_data(lr.DataType.D3P_SHELL_IDS, ist=0,
                                         ask_for_numpy_array=True)).reshape(-1)
    order = np.argsort(all_ids)
    positions: Dict[str, np.ndarray] = {}
    for name, part_id in parts.items():
        try:
            ids = np.asarray(reader.get_data(lr.DataType.D3P_SHELL_IDS, ist=0,
                                             ipart_user=int(part_id),
                                             ask_for_numpy_array=True)).reshape(-1)
        except Exception:  # part without shells in the d3plot: skip it
            continue
        index = np.searchsorted(all_ids, ids, sorter=order)
        index = order[np.clip(index, 0, all_ids.size - 1)]
        index = index[all_ids[index] == ids]
        if index.size:
            positions[name] = index
    # One read of all shell strains per state, then the median per ligament.
    medians = {name: [] for name in positions}
    peaks = {name: [] for name in positions}
    for state in range(states):
        strain = np.asarray(reader.get_data(
            lr.DataType.D3P_SHELL_MAX_PRINCIPAL_STRAIN, ist=state, ipt=1,
            ask_for_numpy_array=True), dtype=float).reshape(-1)
        for name, index in positions.items():
            medians[name].append(float(np.median(strain[index])))
            peaks[name].append(float(np.max(strain[index])))

    results: Dict[str, Tuple[float, float, float]] = {}
    for name in positions:
        if all(math.isnan(m) for m in medians[name]):
            continue
        k = int(np.nanargmax(medians[name]))
        results[name] = (medians[name][k],
                         float(times[k]) if k < times.size else float("nan"),
                         float(np.nanmax(peaks[name])))
    return results


def assess_neck_ligaments(run_dir: Path, model: HbmModel, dictionary: Mapping[str, object],
                          output_dir: Path) -> Tuple[Dict[str, Tuple[str, str, float]],
                                                     Optional[Path], CriterionStatus]:
    """Strain of every VIVA+ neck ligament in the run, written to ``LIGAMENT_CSV``."""
    name = "Neck ligament strain"
    limits = load_ligament_limits(dictionary)
    parts = {lig: model.parts[lig] for lig in limits if lig in model.parts}
    if not parts:
        return {}, None, CriterionStatus(name, NECK, False,
                                         "VIVA+ neck ligament parts not found in the model")
    d3plot = find_d3plot(run_dir)
    if d3plot is None:
        # The VIVA+ ligament shells are not in the HBM's elout history sets and
        # their nodes are not in nodout, so binout cannot replace the d3plot.
        return {}, None, CriterionStatus(
            name, NECK, False,
            "needs the d3plot of the run (*DATABASE_BINARY_D3PLOT): the VIVA+ ligament "
            "shells are not in the binout history (elout) and their nodes are not in "
            "nodout")
    strains = read_ligament_strains(d3plot, parts)
    if not strains:
        return {}, None, CriterionStatus(name, NECK, False,
                                         "no ligament shell strain in the d3plot")

    rows: List[dict] = []
    for lig, (median, time, element) in strains.items():
        level, kind = describe(lig)
        bounds = limits.get(lig)
        pct = 100.0 * median
        rows.append({
            "ligament": lig, "level": level, "ligament_type": kind,
            "peak_median_strain_pct": round(pct, 2), "peak_time_ms": round(time, 1),
            "peak_element_strain_pct": round(100.0 * element, 2),
            "lower_limit_pct": "" if bounds is None else bounds[0],
            "upper_limit_pct": "" if bounds is None else bounds[1],
            "status": classify(pct, bounds),
        })
    path = Path(output_dir) / LIGAMENT_CSV
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    with_limits = [r for r in rows if r["status"] != "no limit"]
    derived = {
        "neck_ligaments_assessed": (NECK, "-", float(len(with_limits))),
        "neck_ligaments_between_limits": (
            NECK, "-", float(sum(r["status"] == "between limits" for r in rows))),
        "neck_ligaments_above_upper": (
            NECK, "-", float(sum(r["status"] == "above upper limit" for r in rows))),
    }
    if with_limits:
        worst = max(with_limits, key=lambda r: r["peak_median_strain_pct"] / r["lower_limit_pct"])
        derived["neck_ligament_worst_strain"] = (NECK, "%", worst["peak_median_strain_pct"])
        derived["neck_ligament_worst_ratio"] = (
            NECK, "-", worst["peak_median_strain_pct"] / worst["lower_limit_pct"])
    return derived, path, CriterionStatus(name, NECK, True)


def read_ligament_table(path: Optional[str]) -> List[dict]:
    """Rows of ``LIGAMENT_CSV`` with numbers converted (for the page)."""
    if not path or not Path(path).is_file():
        return []
    rows = []
    with Path(path).open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            for key in ("peak_median_strain_pct", "peak_time_ms", "peak_element_strain_pct",
                        "lower_limit_pct", "upper_limit_pct"):
                row[key] = float(row[key]) if row.get(key) not in (None, "") else None
            rows.append(row)
    return rows
