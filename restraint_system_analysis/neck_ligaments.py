"""Neck ligament strain compared with published failure strains.

The ligament parts and their strain limits [%] are the supervisor's whiplash
module data (``whiplash_analysis/VIVAplus_dictionary.txt``, category
"ligaments": Yoganandan 2000 for C2-T1, Mattucci for the craniovertebral
ligaments). VIVA+ models the ligaments as membrane shells. Their strain
(maximum principal strain, lower surface = d3plot integration point 1) is
read from the binout ``elout`` when
the model writes the ligament shells there (``*DATABASE_HISTORY_SHELL_SET``);
elout elements are matched to the ligament parts by element ID, from the
``*ELEMENT_SHELL`` cards. Without them in elout it is read from the ``d3plot``
with ``lsreader``. When the run's outputs are kept in the workspace
(:mod:`~restraint_system_analysis.kept_outputs`), the strain of every ligament
element is stored there once (:data:`HISTORY_FILE`), so the d3plot can be deleted.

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
#: Element strain of the ligaments from the d3plot, next to the kept binout files.
HISTORY_FILE = "hive_neck_ligament_strain.npz"
#: ``(times [ms], {ligament: strain[state, element]})``, strain as a fraction.
Histories = Tuple[np.ndarray, Dict[str, np.ndarray]]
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


#: Share of a ligament's shells that must be in elout to read it from there.
ELOUT_COVERAGE = 0.9

#: ``*ELEMENT_SHELL`` options that add a second card per element.
_SECOND_CARD = ("THICKNESS", "BETA", "MCID", "OFFSET")


def ligament_shell_elements(model: HbmModel, part_ids: Mapping[str, int]) -> Dict[int, int]:
    """``{shell element ID: part ID}`` of the given parts, from the keyword files
    (IDs with the ``*INCLUDE_TRANSFORM`` offsets, as written to binout)."""
    from restraint_system_analysis.include_resolver import iter_keyword_blocks

    wanted = {int(pid) for pid in part_ids.values()}
    elements: Dict[int, int] = {}
    for resolved in model.files:
        offsets = resolved.offsets
        for keyword, lines in iter_keyword_blocks(
                resolved.path, lambda k: k.startswith("*ELEMENT_SHELL")):
            step = 2 if any(option in keyword for option in _SECOND_CARD) else 1
            for line in lines[::step]:
                fields = line.split(",") if "," in line else [line[0:8], line[8:16]]
                try:
                    eid = int(fields[0]) + offsets.element
                    pid = int(fields[1]) + offsets.part
                except (ValueError, IndexError):
                    continue
                if pid in wanted:
                    elements[eid] = pid
    return elements


def _elout_shells(run_dir: Path):
    """The binout of the run that holds elout shells, or None."""
    from lasso.dyna import Binout

    for path in sorted(Path(run_dir).glob("binout*")):
        if "%" in path.name:  # continuation files are read with their main file
            continue
        try:
            binout = Binout(str(path))
            if "elout" in binout.read() and "shell" in binout.read("elout"):
                return binout
        except Exception:  # not a binout / unreadable: try the next file
            continue
    return None


def elout_ligament_columns(run_dir: Path, elements: Mapping[int, int]):
    """``(binout, ids, {part ID: elout columns})`` when elout holds at least
    ``ELOUT_COVERAGE`` of every ligament's shells, else None."""
    binout = _elout_shells(run_dir)
    if binout is None or not elements:
        return None
    ids = np.asarray(binout.read("elout", "shell", "ids"))
    first = (ids[0] if ids.ndim > 1 else ids).astype(int)
    columns: Dict[int, List[int]] = {}
    for column, eid in enumerate(first):
        pid = elements.get(int(eid))
        if pid is not None:
            columns.setdefault(pid, []).append(column)
    totals: Dict[int, int] = {}
    for pid in elements.values():
        totals[pid] = totals.get(pid, 0) + 1
    if any(len(columns.get(pid, [])) < ELOUT_COVERAGE * n for pid, n in totals.items()):
        return None
    return binout, {pid: np.asarray(cols) for pid, cols in columns.items()}


def read_ligament_strains_elout(binout, columns: Mapping[int, np.ndarray],
                                parts: Mapping[str, int]
                                ) -> Dict[str, Tuple[float, float, float]]:
    """As :func:`summarise_histories`, from elout shell strains: the
    lower-surface strain tensor (shear terms as stored, as Dynasaur reads them)
    and its largest eigenvalue per element and state. Checked on rib cortical
    shells (in both outputs): identical to the d3plot reader's ``ipt=1``."""
    every = np.concatenate([columns[pid] for pid in parts.values() if pid in columns])
    if every.size == 0:
        return {}
    times = np.asarray(binout.read("elout", "shell", "time"), dtype=float).reshape(-1)

    def component(name: str) -> np.ndarray:
        return np.asarray(binout.read("elout", "shell", "lower_" + name), dtype=float)[:, every]

    xx, yy, zz = component("eps_xx"), component("eps_yy"), component("eps_zz")
    xy, yz, zx = component("eps_xy"), component("eps_yz"), component("eps_zx")
    tensor = np.stack([np.stack([xx, xy, zx], -1), np.stack([xy, yy, yz], -1),
                       np.stack([zx, yz, zz], -1)], -2)
    strain = np.linalg.eigvalsh(tensor)[..., -1]  # states x elements
    position = {int(column): index for index, column in enumerate(every)}
    results: Dict[str, Tuple[float, float, float]] = {}
    for name, pid in parts.items():
        if pid not in columns:
            continue
        values = strain[:, [position[int(c)] for c in columns[pid]]]
        median = np.median(values, axis=1)
        if np.all(np.isnan(median)):
            continue
        k = int(np.nanargmax(median))
        results[name] = (float(median[k]), float(times[k]) if k < times.size else float("nan"),
                         float(np.nanmax(values)))
    return results


def find_d3plot(run_dir: Path) -> Optional[Path]:
    path = Path(run_dir) / "d3plot"
    return path if path.is_file() else None


def read_ligament_histories(d3plot: Path, parts: Mapping[str, int]) -> Histories:
    """Lower-surface maximum principal strain of every ligament element and state."""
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
    # One read of all shell strains per state.
    rows: Dict[str, List[np.ndarray]] = {name: [] for name in positions}
    for state in range(states):
        strain = np.asarray(reader.get_data(
            lr.DataType.D3P_SHELL_MAX_PRINCIPAL_STRAIN, ist=state, ipt=1,
            ask_for_numpy_array=True), dtype=float).reshape(-1)
        for name, index in positions.items():
            rows[name].append(strain[index])
    return times, {name: np.array(values) for name, values in rows.items() if values}


def summarise_histories(histories: Histories) -> Dict[str, Tuple[float, float, float]]:
    """``{name: (peak median strain, time of it [ms], peak element strain)}`` as fractions."""
    times, strains = histories
    results: Dict[str, Tuple[float, float, float]] = {}
    for name, strain in strains.items():
        medians, peaks = np.median(strain, axis=1), np.max(strain, axis=1)
        if np.isnan(medians).all():
            continue
        k = int(np.nanargmax(medians))
        results[name] = (float(medians[k]),
                         float(times[k]) if k < times.size else float("nan"),
                         float(np.nanmax(peaks)))
    return results


def write_histories(histories: Histories, path: Path) -> None:
    """Store the histories; the d3plot holds single precision, so nothing is lost."""
    times, strains = histories
    part = Path(str(path) + ".part.npz")
    np.savez_compressed(str(part), time=times,
                        **{f"strain_{name}": strain.astype(np.float32)
                           for name, strain in strains.items()})
    part.replace(path)


def read_histories(path: Path, parts: Mapping[str, int]) -> Histories:
    with np.load(str(path)) as data:
        return data["time"], {name: data[f"strain_{name}"].astype(float)
                              for name in parts if f"strain_{name}" in data.files}


def assess_neck_ligaments(run_dir: Path, model: HbmModel, dictionary: Mapping[str, object],
                          output_dir: Path, d3plot_dir: Optional[Path] = None,
                          ) -> Tuple[Dict[str, Tuple[str, str, float]],
                                     Optional[Path], CriterionStatus]:
    """Strain of every VIVA+ neck ligament in the run, written to ``LIGAMENT_CSV``.

    ``d3plot_dir`` is given when ``run_dir`` holds the kept outputs: the strain is
    then read from ``HISTORY_FILE``, which is made from the d3plot when missing."""
    name = "Neck ligament strain"
    limits = load_ligament_limits(dictionary)
    parts = {lig: model.parts[lig] for lig in limits if lig in model.parts}
    if not parts:
        return {}, None, CriterionStatus(name, NECK, False,
                                         "VIVA+ neck ligament parts not found in the model")
    strains: Dict[str, Tuple[float, float, float]] = {}
    from_elout = False
    found = elout_ligament_columns(run_dir, ligament_shell_elements(model, parts))
    if found is not None:
        strains = read_ligament_strains_elout(found[0], found[1], parts)
        from_elout = True
    history = Path(run_dir) / HISTORY_FILE
    if not strains and d3plot_dir is not None and history.is_file():
        strains = summarise_histories(read_histories(history, parts))
    if not strains:
        d3plot = find_d3plot(d3plot_dir or run_dir)
        if d3plot is not None:
            histories = read_ligament_histories(d3plot, parts)
            strains = summarise_histories(histories)
            if strains and d3plot_dir is not None:
                write_histories(histories, history)
    if not strains:
        return {}, None, CriterionStatus(
            name, NECK, False, "no output file contains neck ligament strain")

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
    # 1: read from the binout (elout), 0: from the d3plot.
    derived["neck_ligaments_from_elout"] = (NECK, "-", 1.0 if from_elout else 0.0)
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
