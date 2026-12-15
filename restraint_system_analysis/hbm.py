"""Human Body Model (HBM) injury analysis for restraint-system simulations.

Workflow (same pattern as ``whiplash_analysis.whiplash``):
keywords -> named entities -> Dynasaur object/criteria definition files ->
``CriteriaController`` / ``DataVisualizationController`` on ``binout*`` ->
CSV files -> derived metrics computed in Python (chest deflection, DAMAGE and
rib and femur fracture risks, peak forces).
"""

import json
import math
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from core.io.create_criteria import write_criteria_file
from core.io.create_objects import write_object_file
from restraint_system_analysis import progress
from restraint_system_analysis.context import CriterionStatus, HbmModel, SimulationFiles
from restraint_system_analysis.hbm_criteria import (
    HEAD,
    LOWER,
    NECK,
    REGIONS,
    THORAX,
    CriteriaBundle,
    Visualization,
    build_all,
)
from restraint_system_analysis.hbm_model import load_hbm_dictionary, read_hbm_model
from restraint_system_analysis.reference_values import (
    HIC_RISK_LOGNORMAL,
    DEFAULT_OCCUPANT_AGE,
    FEMUR_FRACTURE_RISK_PS99,
    HEAD_DAMAGE_RISK,
    femur_fracture_risk,
    fractured_rib_distribution,
    hic_risk,
    rib_fracture_risk,
)

MODULE_NAME = "hbm"
CSV_SEPARATOR = ";"
METADATA_ROWS = 4
G = 9.80665  # m/s^2

CRITERIA_CSV = "restraint_hbm_criteria.csv"
DERIVED_CSV = "restraint_hbm_derived.csv"
STATUS_JSON = "restraint_hbm_status.json"


@dataclass
class HbmResults:
    """Paths and summary of one HBM analysis."""

    output_dir: Path
    criteria_csv: Optional[Path] = None
    derived_csv: Optional[Path] = None
    region_csvs: Dict[str, str] = field(default_factory=dict)
    status_json: Optional[Path] = None
    statuses: List[CriterionStatus] = field(default_factory=list)
    derived: Dict[str, float] = field(default_factory=dict)
    ligament_csv: Optional[Path] = None
    neck_loads_csv: Optional[Path] = None
    #: What the user should know about these results (``None``: nothing).
    note: Optional[str] = None
    #: Stored results were loaded instead of running Dynasaur.
    reused: bool = False

    def to_store(self) -> dict:
        """JSON-serialisable summary for a Dash ``dcc.Store``."""
        return {
            "output_dir": str(self.output_dir),
            "criteria_csv": str(self.criteria_csv) if self.criteria_csv else None,
            "derived_csv": str(self.derived_csv) if self.derived_csv else None,
            "region_csvs": self.region_csvs,
            "status_json": str(self.status_json) if self.status_json else None,
            "ligament_csv": str(self.ligament_csv) if self.ligament_csv else None,
            "neck_loads_csv": str(self.neck_loads_csv) if self.neck_loads_csv else None,
            "note": self.note,
            "reused": self.reused,
        }


# --- Definition files --------------------------------------------------------
def write_definitions(bundle: CriteriaBundle, output_dir: Path) -> Tuple[Path, Path]:
    """Write the object and criteria definition files for Dynasaur into ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    object_def = output_dir / "object_definition_restraint_hbm.def"
    criteria_def = output_dir / "criteria_definition_restraint_hbm.def"
    write_object_file(dir=object_def, objects=bundle.objects)
    write_criteria_file(
        dir=criteria_def,
        data_visualization=[v.definition for v in bundle.visualizations],
        criteria=bundle.criteria,
    )
    return object_def, criteria_def


#: All time histories in one definition file, read by one Dynasaur controller.
HISTORIES_DEF = "criteria_definition_restraint_hbm_histories.def"


def _histories_definition(output_dir: Path,
                          visualizations: Sequence[Visualization]) -> Path:
    path = output_dir / HISTORIES_DEF
    write_criteria_file(dir=path,
                        data_visualization=[v.definition for v in visualizations],
                        criteria=[])
    return path



def damage_risk(damage: float, level: str) -> float:
    """AIS risk of one head DAMAGE value: Dynasaur's extended Weibull CCDF with
    the VIVA+ parameters of 10_head.def (``HEAD_DAMAGE_RISK``)."""
    from dynasaur.calc.standard_functions import StandardFunction

    return float(StandardFunction.extended_ccdf_weibull(
        x=float(damage), **HEAD_DAMAGE_RISK[level]))


# --- Dynasaur execution ------------------------------------------------------
def _binout_size(data_source: str) -> str:
    """Total size of the binout files of a ``<run>/binout*`` pattern, e.g. "1.5 GB"."""
    path = Path(data_source)
    size = sum(f.stat().st_size for f in path.parent.glob(path.name) if f.is_file())
    if size >= 1e9:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.0f} MB"


def run_criteria(bundle: CriteriaBundle, object_def: Path, criteria_def: Path,
                 data_source: str, output_dir: Path) -> Tuple[Path, List[str]]:
    """Evaluate every criterion; failures are collected, not raised."""
    from dynasaur.plugins.criteria_controller import CriteriaController

    progress.update(0.18, f"Dynasaur is reading {_binout_size(data_source)} of binout "
                          "output. It reports no progress inside this step, which "
                          "takes minutes on large runs and longer while the PC is busy.")
    controller = CriteriaController(
        calculation_procedure_def_file=str(criteria_def),
        object_def_file=str(object_def),
        data_source=data_source,
    )
    failures: List[str] = []
    total = max(len(bundle.criteria), 1)
    for index, item in enumerate(bundle.criteria):
        name = f"{item['part_of']}_{item['name']}"
        progress.update(0.35 + 0.25 * index / total,
                        f"Criterion {index + 1}/{total}: {name}")
        try:
            controller.calculate({"criteria": name})
        except Exception as error:  # Dynasaur raises many error types
            failures.append(f"{name}: {type(error).__name__}: {error}")
    controller.write_CSV(str(output_dir), filename=CRITERIA_CSV)
    return output_dir / CRITERIA_CSV, failures


def run_visualizations(bundle: CriteriaBundle, object_def: Path, data_source: str,
                       output_dir: Path, definition_dir: Optional[Path] = None,
                       ) -> Tuple[Dict[str, str], List[str]]:
    """Write one time-history CSV per body region.

    The ``.def`` file goes to ``definition_dir`` (default: ``output_dir``).
    """
    from dynasaur.plugins.data_visualization_controller import (
        DataVisualizationController,
    )

    csvs: Dict[str, str] = {}
    failures: List[str] = []
    items = [v for region in REGIONS for v in bundle.visualizations if v.region == region]
    if not items:
        return csvs, failures
    total = len(items)
    # One controller for every region: each controller re-opens all binout
    # files (and Dynasaur waits 1 s per controller), so one per region was slow.
    progress.update(0.60, "Time histories: Dynasaur is reading the binout files again")
    definition = _histories_definition(definition_dir or output_dir, items)
    controller = DataVisualizationController(
        calculation_procedure_def_file=str(definition),
        object_def_file=str(object_def),
        data_source=data_source,
    )
    for done, item in enumerate(items, start=1):
        progress.update(0.60 + 0.30 * done / total,
                        f"Time history {done}/{total}: "
                        f"{item.command['visualization']}")
        try:
            controller.calculate(item.command)
        except Exception as error:
            failures.append(f"{item.command['visualization']}: "
                            f"{type(error).__name__}: {error}")
    # One CSV per region, written exactly as a controller of that region alone
    # would (Dynasaur pads the histories of the written regions to one length).
    computed = dict(controller._data_dict)
    try:
        for region in REGIONS:
            if not computed.get(region):
                continue
            controller._data_dict = {region: computed[region]}
            filename = f"restraint_hbm_{region.lower()}.csv"
            controller.write_CSV(str(output_dir), filename=filename)
            csvs[region] = str(output_dir / filename)
    finally:
        controller._data_dict = computed
    return csvs, failures


# --- CSV helpers -------------------------------------------------------------
def read_dynasaur_csv(path: str) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Return (metadata rows, numeric values) of a Dynasaur CSV."""
    metadata = pd.read_csv(path, sep=CSV_SEPARATOR, header=None,
                           nrows=METADATA_ROWS, dtype=str).fillna("")
    values = pd.read_csv(path, sep=CSV_SEPARATOR, header=None,
                         skiprows=METADATA_ROWS).apply(pd.to_numeric, errors="coerce")
    return metadata, values


def csv_series(path: Optional[str]) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """``{visualization name: (time, value)}`` of a Dynasaur region CSV (NaN rows
    of shorter series removed); empty when the file is missing."""
    if not path or not Path(path).is_file():
        return {}
    try:
        metadata, values = read_dynasaur_csv(path)
    except (ValueError, pd.errors.EmptyDataError):  # empty or unreadable file
        return {}
    out: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for column in range(1, metadata.shape[1]):
        if "time" in str(metadata.iloc[2, column]).lower():
            continue
        time = values.iloc[:, column - 1].to_numpy(dtype=float)
        value = values.iloc[:, column].to_numpy(dtype=float)
        keep = ~np.isnan(time) & ~np.isnan(value)
        out[str(metadata.iloc[1, column]).strip()] = (time[keep], value[keep])
    return out


def find_signal(metadata: pd.DataFrame, values: pd.DataFrame,
                name: str) -> Optional[Tuple[np.ndarray, np.ndarray, str]]:
    """Find a visualization by name; return (time, value, unit-label)."""
    for column in range(1, metadata.shape[1]):
        header = " ".join(str(metadata.iloc[row, column]) for row in range(METADATA_ROWS))
        if name in header and "time" not in str(metadata.iloc[2, column]).lower():
            return (values.iloc[:, column - 1].to_numpy(dtype=float),
                    values.iloc[:, column].to_numpy(dtype=float),
                    header)
    return None


def read_criteria_values(path: Path) -> Dict[str, float]:
    """Map ``<criterion name>`` to its scalar value from the criteria CSV."""
    if not path.is_file():
        return {}
    metadata, values = read_dynasaur_csv(str(path))
    result: Dict[str, float] = {}
    if values.empty:
        return result
    for column in range(metadata.shape[1]):
        name = str(metadata.iloc[2, column]).strip()
        value = values.iloc[0, column]
        if name and not pd.isna(value):
            result[name] = float(value)
    return result


def _to_g(values: np.ndarray, header: str) -> np.ndarray:
    lowered = header.lower()
    if "g_0" in lowered or "[g]" in lowered or "standard_gravity" in lowered:
        return values
    if "m/s" in lowered or "meter / second" in lowered:
        return values / G
    return values * 1000.0 / G  # mm/ms^2 -> m/s^2 -> g


# --- Derived metrics ---------------------------------------------------------
def compute_derived(bundle: CriteriaBundle, region_csvs: Dict[str, str],
                    criteria: Dict[str, float]) -> Dict[str, Tuple[str, str, float]]:
    """Compute metrics not available as Dynasaur functions.

    Returns ``{name: (region, unit, value)}``.
    """
    derived: Dict[str, Tuple[str, str, float]] = {}

    if HEAD in region_csvs:
        meta, vals = read_dynasaur_csv(region_csvs[HEAD])
        accel = find_signal(meta, vals, "head_resultant_acceleration_CFC1000")
        if accel:
            derived["head_peak_resultant_acceleration"] = (
                HEAD, "g", float(np.nanmax(_to_g(accel[1], accel[2]))))

    if THORAX in region_csvs and "sternum_mid" in bundle.roles:
        meta, vals = read_dynasaur_csv(region_csvs[THORAX])
        sternum, spine = bundle.roles["sternum_mid"], bundle.roles["chest_spine_reference"]
        points = {}
        for node in (sternum, spine):
            coords = [find_signal(meta, vals, f"{node}_{axis}_coordinate") for axis in "xyz"]
            if all(coords):
                points[node] = np.vstack([c[1] for c in coords]).T
        if len(points) == 2:
            distance = np.linalg.norm(points[sternum] - points[spine], axis=1)
            deflection = distance[0] - distance
            derived["chest_deflection_max"] = (THORAX, "mm", float(np.nanmax(deflection)))

    # The rib risk uses the age the model was built for (VIVA+ *PARAMETER AGE,
    # which also sets the rib material): it is an input, not a page setting.
    model_age = bundle.occupant_age if bundle.occupant_age is not None else DEFAULT_OCCUPANT_AGE
    age = int(round(model_age))
    if bundle.rib_groups:
        derived["occupant_age"] = (THORAX, "years", float(model_age))
        derived["occupant_age_from_model"] = (
            THORAX, "-", 1.0 if bundle.occupant_age_from_model else 0.0)
    for rib in bundle.rib_groups:
        strain = criteria.get(f"{rib}_max_strain")
        if strain is None:
            continue
        derived[f"{rib}_fracture_risk_{age}YO"] = (
            THORAX, "-", rib_fracture_risk(strain, model_age))
    if bundle.rib_groups:
        risks = [derived[key][2] for key in derived
                 if key.endswith(f"_fracture_risk_{age}YO")]
        if risks:
            # Number of fractured ribs -> thorax AIS (AIS 2005).
            distribution = fractured_rib_distribution(risks)
            derived[f"expected_fractured_ribs_{age}YO"] = (
                THORAX, "-", float(sum(k * p for k, p in enumerate(distribution))))
            for level in (1, 2, 3):
                derived[f"thorax_risk_AIS{level}+_{age}YO"] = (
                    THORAX, "-", float(sum(distribution[level:])))

    damage = criteria.get("DAMAGE")
    if damage is not None:
        for level in HEAD_DAMAGE_RISK:
            derived[f"DAMAGE_risk_{level}"] = (HEAD, "-", damage_risk(damage, level))

    # Femur fracture risk (Schubert 2021) from the cortical PS99 of the proximal
    # femur and the shaft, per side.
    for region, group in (("proximal", "Proximal"), ("shaft", "Shaft")):
        if region not in FEMUR_FRACTURE_RISK_PS99:
            continue
        for side in ("L", "R"):
            ps99 = criteria.get(f"LX-Bone-Femur-Cortical-{group}-{side}_99PS")
            if ps99 is not None:
                derived[f"femur_{region}_fracture_risk_{side}"] = (
                    LOWER, "-", femur_fracture_risk(ps99, region))

    hic = criteria.get("HIC15")
    if hic is not None:
        for level in HIC_RISK_LOGNORMAL:
            derived[f"HIC15_risk_{level}"] = (HEAD, "-", hic_risk(hic, level))

    if LOWER in region_csvs:
        meta, vals = read_dynasaur_csv(region_csvs[LOWER])
        pelvis = find_signal(meta, vals, "pelvis_resultant_acceleration_CFC1000")
        if pelvis:
            derived["pelvis_peak_resultant_acceleration"] = (
                LOWER, "g", float(np.nanmax(_to_g(pelvis[1], pelvis[2]))))
        forces = [find_signal(meta, vals, f"{beam}_axial") for beam in bundle.spine_beams]
        forces = [f[1] for f in forces if f]
        if forces:
            stacked = np.concatenate(forces)
            derived["spine_beam_max_tension"] = (LOWER, "kN", float(np.nanmax(stacked)))
            derived["spine_beam_max_compression"] = (
                LOWER, "kN", float(-np.nanmin(stacked)))
    return {k: v for k, v in derived.items() if not math.isnan(v[2])}


def write_derived_csv(derived: Dict[str, Tuple[str, str, float]], path: Path) -> None:
    """Write derived metrics in the Dynasaur criteria CSV layout."""
    names = list(derived)
    rows = [
        [derived[n][0] for n in names],
        ["derived"] * len(names),
        names,
        [derived[n][1] for n in names],
        [repr(derived[n][2]) for n in names],
    ]
    path.write_text("\n".join(CSV_SEPARATOR.join(row) for row in rows) + "\n",
                    encoding="utf-8")


# --- Entry point -------------------------------------------------------------
def run_hbm_analysis(files: SimulationFiles,
                     regions: Optional[Sequence[str]] = None) -> HbmResults:
    """Run the HBM criteria and the seatbelt measurements for one simulation.

    Kept for the command line and existing callers; the work is done by
    :func:`restraint_system_analysis.analysis.run_restraint_analysis`.
    """
    from restraint_system_analysis.analysis import run_restraint_analysis
    from restraint_system_analysis.context import AnalysisPlan

    return run_restraint_analysis(files, AnalysisPlan(hbm=True, seatbelt=True), regions)


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Command-line entry: ``python -m restraint_system_analysis.hbm RUN KEY MODEL...``."""
    import sys

    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) < 2:
        print("usage: python -m restraint_system_analysis.hbm RUN_DIR MAIN_KEY [MODEL_DIR ...]")
        return
    files = SimulationFiles(simulation_dir=Path(args[0]), main_keyword=Path(args[1]),
                            model_dirs=tuple(Path(a) for a in args[2:]))
    try:
        results = run_hbm_analysis(files)
    except Exception:
        traceback.print_exc()
        raise
    print(json.dumps(results.to_store(), indent=2))
    print(json.dumps(results.derived, indent=2))


if __name__ == "__main__":
    main()
