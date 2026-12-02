"""HIVE working folders and stored results for the restraint analysis.

* With a study selected, the run gets its own HIVE folder
  ``<workspace>/<study>/<YYYY-MM-DD>_<simulation>/`` (see ``core.project``):
  the main key and the environment keys are copied to ``dyna/``, the ``.def``
  files go to ``_env/<YYYY-MM-DD_HHMM>`` and the outputs to ``data/processed``.
  binout/d3plot are read in the simulation folder; the VIVA+ model is not copied.
* Before Dynasaur runs, earlier results of the same run are looked up. When
  their fingerprint (size and modification time of every ``binout*`` and
  ``d3plot*`` file, plus :data:`ANALYSIS_VERSION`) still matches, the stored
  CSVs are shown instead of running Dynasaur again.
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.project.layout import SimulationFolder, StudyLayout, create_study, timestamp
from restraint_system_analysis.context import SimulationFiles
from restraint_system_analysis.hbm import CRITERIA_CSV, DERIVED_CSV, STATUS_JSON, HbmResults
from restraint_system_analysis.hbm_criteria import REGIONS
from restraint_system_analysis.neck_ligaments import LIGAMENT_CSV
from restraint_system_analysis.neck_loads import NECK_LOADS_CSV
from restraint_system_analysis.sampling import ensure_checked

#: Bump when criteria, channels or derived values change, so that results
#: computed by an older HIVE are not reused.
ANALYSIS_VERSION = "restraint-7"  # 2: Nij, femur and lumbar loads; 3: airbags,
# belt anchors and fabric energy, occupant age from the model; 4: limiters,
# belt layout; 5: one time-history CSV pass, ligament strain from elout; 6: bone
# strain, femur risk, quality checks without ~0 reference energy; 7: knee ligaments,
# body sketches

MATCH = "match"
UNKNOWN = "unknown"  # stored before fingerprints existed


def fingerprint(simulation_dir: Path) -> Dict[str, List[int]]:
    """``{file name: [size, mtime]}`` of the run's binout* and d3plot* files."""
    out: Dict[str, List[int]] = {}
    for pattern in ("binout*", "d3plot*"):
        for path in sorted(Path(simulation_dir).glob(pattern)):
            if path.is_file():
                stat = path.stat()
                out[path.name] = [stat.st_size, int(stat.st_mtime)]
    return out


def load_results(folder: Path) -> HbmResults:
    """Stored results (CSV + status JSON) of one analysis folder."""
    folder = Path(folder)
    if not (folder / STATUS_JSON).is_file():
        raise FileNotFoundError(f"No {STATUS_JSON} in {folder}")
    ensure_checked(folder / STATUS_JSON)  # sample periods for older results
    region_csvs = {}
    for region in REGIONS:
        path = folder / f"restraint_hbm_{region.lower()}.csv"
        if path.is_file():
            region_csvs[region] = str(path)
    ligaments = folder / LIGAMENT_CSV
    return HbmResults(
        output_dir=folder,
        criteria_csv=folder / CRITERIA_CSV,
        derived_csv=folder / DERIVED_CSV,
        region_csvs=region_csvs,
        status_json=folder / STATUS_JSON,
        ligament_csv=ligaments if ligaments.is_file() else None,
        neck_loads_csv=(folder / NECK_LOADS_CSV) if (folder / NECK_LOADS_CSV).is_file() else None,
    )


def _is_model_file():
    from core.project.prepare import default_is_model_file
    from restraint_system_analysis.hbm_model import load_hbm_dictionary

    markers = load_hbm_dictionary().get("hbm_library_markers", ["vivaplus"])
    return default_is_model_file(markers)


def in_working_folder(files: SimulationFiles) -> Tuple[SimulationFiles, List[str]]:
    """Set up the run's HIVE folder in the selected study and point the outputs there.

    Returns the updated files and notes for the user. Without a study
    (``files.project_root`` is ``None``) the files are returned unchanged and
    the outputs go to ``<run>/hive_restraint`` as before.
    """
    if files.project_root is None or files.main_keyword is None:
        return files, []
    from core.project.includes import include_tree
    from core.project.prepare import prepare_simulation

    study_dir = Path(files.project_root)
    study = create_study(study_dir.parent, study_dir.name)
    is_model = _is_model_file()
    report = prepare_simulation(study, files.simulation_dir, files.main_keyword,
                                files.model_dirs, is_model_file=is_model,
                                name=files.run_name)
    notes = list(report.warnings)
    main_keyword = report.main_keyword
    # The copied key must find the same files as the original; otherwise the
    # original is used for the analysis (the copy stays as a record).
    _files, _known, missing = include_tree(main_keyword, files.model_dirs,
                                           descend=lambda p: not is_model(p))
    if len(missing) > len(report.missing):
        notes.append("The copied main key does not find all includes ("
                     + ", ".join(sorted(set(missing) - set(report.missing)))
                     + "); the original main key was used for this analysis.")
        main_keyword = files.main_keyword
    sim = report.simulation
    updated = replace(
        files,
        main_keyword=main_keyword,
        project_root=study.root,
        run_name=sim.name,
        output_dir=sim.processed,
        definition_dir=sim.definition_dir(timestamp()),
    )
    return updated, notes


def _candidates(files: SimulationFiles) -> List[Path]:
    folders: List[Path] = []
    if files.output_dir is not None:
        folders.append(Path(files.output_dir))
    folders.append(Path(files.simulation_dir) / "hive_restraint")
    unique: List[Path] = []
    for folder in folders:
        if folder not in unique:
            unique.append(folder)
    return unique


def _complete(folder: Path) -> bool:
    return all((folder / name).is_file() for name in (STATUS_JSON, CRITERIA_CSV, DERIVED_CSV))


@dataclass
class StoredResults:
    results: HbmResults
    state: str  # MATCH or UNKNOWN
    folder: Path

    @property
    def note(self) -> str:
        if self.state == MATCH:
            return ("Earlier results were loaded: the simulation files have not "
                    "changed, so Dynasaur was not run again.")
        return ("Earlier results were loaded. They were saved by an "
                "older HIVE without a file check, so they may not match this run; "
                "untick 'Use earlier results' to compute them again.")


def find_stored_results(files: SimulationFiles) -> Optional[StoredResults]:
    """Stored results of this run that can be shown without Dynasaur."""
    current = fingerprint(files.simulation_dir)
    unknown: Optional[Path] = None
    for folder in _candidates(files):
        if not _complete(folder):
            continue
        try:
            status = json.loads((folder / STATUS_JSON).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        stored = status.get("fingerprint")
        if stored is None:
            unknown = unknown or folder
            continue
        if stored == current and status.get("hive_analysis_version") == ANALYSIS_VERSION:
            return StoredResults(load_results(folder), MATCH, folder)
    if unknown is not None:
        return StoredResults(load_results(unknown), UNKNOWN, unknown)
    return None


def simulation_folder(files: SimulationFiles) -> Optional[SimulationFolder]:
    if files.project_root is None or not files.run_name:
        return None
    return SimulationFolder(Path(files.project_root) / files.run_name)


def archive_previous(files: SimulationFiles) -> Optional[Path]:
    """Keep the outputs of the previous analysis in ``data/processed/_previous``."""
    sim = simulation_folder(files)
    return sim.archive_outputs() if sim is not None else None


def record_in_project(files: SimulationFiles) -> None:
    """Write ``simulation_meta.json`` and the study's validation history line."""
    sim = simulation_folder(files)
    if sim is None:
        return
    from core.project.d3hsp_meta import record_run

    record_run(StudyLayout(Path(files.project_root)), sim,
               d3hsp=Path(files.simulation_dir) / "d3hsp")


__all__ = ["ANALYSIS_VERSION", "StoredResults", "archive_previous", "find_stored_results",
           "fingerprint", "in_working_folder", "load_results", "record_in_project"]
