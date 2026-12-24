"""HIVE working folders and stored results for the restraint analysis.

* With a study selected, the run gets its own HIVE folder
  ``<workspace>/<study>/<YYYY-MM-DD>_<simulation>/`` (see ``core.project``):
  the main key and the environment keys are copied to ``dyna/``, the ``.def``
  files go to ``_env/<YYYY-MM-DD_HHMM>`` and the outputs to ``data/processed``.
  binout/d3plot are read in the simulation folder; the VIVA+ model is not copied.
  On request the outputs without the d3plot are kept too and read from there
  (:mod:`~restraint_system_analysis.kept_outputs`).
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
from restraint_system_analysis import kept_outputs
from restraint_system_analysis.context import SimulationFiles
from restraint_system_analysis.hbm import CRITERIA_CSV, DERIVED_CSV, STATUS_JSON, HbmResults
from restraint_system_analysis.hbm_criteria import REGIONS
from restraint_system_analysis.model_check import check_model, list_file_missing
from restraint_system_analysis.neck_ligaments import LIGAMENT_CSV
from restraint_system_analysis.neck_loads import NECK_LOADS_CSV
from restraint_system_analysis.sampling import ensure_checked

#: Bump when criteria, channels or derived values change, so that results
#: computed by an older HIVE are not reused.
ANALYSIS_VERSION = "restraint-11"  # 2: Nij, femur and lumbar loads; 3: airbags,
# belt anchors and fabric energy, occupant age from the model; 4: limiters,
# belt layout; 5: one time-history CSV pass, ligament strain from elout; 6: bone
# strain, femur risk, quality checks without ~0 reference energy; 7: knee ligaments,
# body sketches
# 8: sketch geometry of head, neck, chest, pelvis, bones, airbags, load cells
# 9: simulation settings (crash, belt, airbags, timing, outputs, parameters)
# 10: occupant energy taken by each part of the car
# 11: occupant contacts through *SET_PART_ADD / _LIST_GENERATE sets

MATCH = "match"
UNKNOWN = "unknown"  # stored before fingerprints existed


def fingerprint(simulation_dir: Path, run_folder: Optional[Path] = None
                ) -> Dict[str, List[int]]:
    """``{file name: [size, mtime]}`` of the run's binout* and d3plot* files.

    ``run_folder`` holds the d3plot files when ``simulation_dir`` is the folder of
    the kept outputs."""
    out: Dict[str, List[int]] = {}
    for folder, pattern in ((simulation_dir, "binout*"),
                            (run_folder or simulation_dir, "d3plot*")):
        for path in sorted(Path(folder).glob(pattern)):
            if path.is_file():
                stat = path.stat()
                out[path.name] = [stat.st_size, int(stat.st_mtime)]
    return out


def same_run(stored: Dict[str, List[int]], current: Dict[str, List[int]]) -> bool:
    """The binout files are the same and no d3plot file is new or changed (deleted
    d3plot files do not make stored results wrong)."""
    def binouts(files):
        return {n: s for n, s in files.items() if n.startswith("binout")}

    return (binouts(stored) == binouts(current)
            and all(stored.get(name) == state for name, state in current.items()))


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
        reused=True,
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
    existing = study.find_simulation(files.simulation_dir)
    if existing is not None and _needs_key_copies(existing, files):
        # The run folder was cleaned up: the keys in the workspace are all there is.
        return _with_kept_outputs(replace(
            files, main_keyword=existing.main_keyword, project_root=study.root,
            run_name=existing.name, output_dir=existing.processed,
            definition_dir=existing.definition_dir(timestamp())), existing, [])
    is_model = _is_model_file()
    report = prepare_simulation(study, files.simulation_dir, files.main_keyword,
                                files.model_dirs, is_model_file=is_model,
                                name=files.run_name)
    notes = _short_warnings(report.warnings)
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
    return _with_kept_outputs(updated, sim, notes)


def _short_warnings(warnings: List[str]) -> List[str]:
    """One note for all include paths that are too long (``prepare_simulation`` gives
    one per path); the other warnings as they are."""
    long_paths = [w for w in warnings if ": include path longer than 80 characters" in w]
    notes = [w for w in warnings if w not in long_paths]
    if long_paths:
        notes.append(f"Include paths too long for LS-DYNA in the workspace copy of the keys: "
                     f"{len(long_paths)}. The analysis is not affected; to run the simulation "
                     "again, use the original keys.")
    return notes


def _needs_key_copies(sim: SimulationFolder, files: SimulationFiles) -> bool:
    """Original keys are gone; copying again would damage the copies in ``dyna/``."""
    if sim.main_keyword is None or not sim.main_keyword.is_file():
        return False
    main = Path(files.main_keyword)
    if not main.is_file() or sim.dyna.resolve() in main.resolve().parents:
        return True
    info = sim.read_info()
    return (kept_outputs.is_complete(sim)
            and str(main.resolve()) == info.get("original_main_keyword")
            and not all(Path(p).is_file()
                        for p in info.get("environment_keys", {}).values()))


def _with_kept_outputs(files: SimulationFiles, sim: SimulationFolder, notes: List[str]
                       ) -> Tuple[SimulationFiles, List[str]]:
    """Keep the outputs if asked to, and read them from there when they are this run's."""
    from restraint_system_analysis import progress

    run_folder = Path(files.simulation_dir)
    has_binout = any(run_folder.glob("binout*"))
    if files.keep_outputs and has_binout:
        try:
            kept_outputs.keep_outputs(sim, run_folder, lambda name: progress.update(
                0.015, f"Keeping the simulation outputs in the workspace: {name}"))
        except OSError as error:    # e.g. disk full: analyse the run folder as usual
            notes.append(f"The simulation outputs could not be kept in the workspace: {error}")
    if not kept_outputs.holds_run(sim, run_folder):
        return files, notes
    if not has_binout:
        notes.append("The run folder has no binout files any more: the outputs kept in "
                     "the workspace were analysed.")
    return replace(files, simulation_dir=kept_outputs.kept_folder(sim),
                   run_folder=run_folder), notes


def ligaments_to_keep(files: SimulationFiles) -> bool:
    """The outputs are kept, but no analysis has stored the ligament strain yet."""
    sim = simulation_folder(files)
    return (sim is not None and files.keep_outputs and files.run_folder is not None
            and not kept_outputs.ligaments(sim))


def record_kept_ligaments(files: SimulationFiles, available: bool) -> None:
    sim = simulation_folder(files)
    if sim is not None and files.run_folder is not None:
        kept_outputs.record_ligaments(sim, available)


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


def _list_file_added(files: SimulationFiles, status: dict) -> bool:
    """The stored results lack the VIVA+ list file, and it can be found now."""
    return (list_file_missing(status) and files.main_keyword is not None
            and Path(files.main_keyword).is_file()
            and check_model(files.main_keyword, files.model_dirs).list_file is not None)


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
    current = fingerprint(files.simulation_dir, files.run_folder)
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
        if (same_run(stored, current)
                and status.get("hive_analysis_version") == ANALYSIS_VERSION
                and not _list_file_added(files, status)):
            return StoredResults(load_results(folder), MATCH, folder)
    if unknown is not None:
        return StoredResults(load_results(unknown), UNKNOWN, unknown)
    return None


def why_analyse(sim: SimulationFolder) -> str:
    """Why a simulation of the workspace should be analysed (again); "" when its stored
    results are complete, of this HIVE's analysis version and of the run's files."""
    if not (sim.processed / STATUS_JSON).is_file():
        return "not analysed yet"
    try:
        status = json.loads((sim.processed / STATUS_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "results cannot be read"
    if not _complete(sim.processed):
        return "results are incomplete"
    version = status.get("hive_analysis_version")
    if version != ANALYSIS_VERSION:
        return f"older HIVE analysis ({version or 'unknown'}, now {ANALYSIS_VERSION})"
    stored = status.get("fingerprint")
    if stored is None:
        return "saved without a check of the simulation files"
    # deleted files do not make the results wrong, new or changed ones do
    source = sim.source_dir
    if source is not None and any(stored.get(name) != state
                                  for name, state in fingerprint(source).items()):
        return "simulation files changed since"
    if kept_outputs.read_manifest(sim):
        if not kept_outputs.is_complete(sim):
            return "kept outputs are incomplete"
        if not kept_outputs.ligaments(sim):
            return "neck ligament strain not stored yet"
    return ""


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
           "fingerprint", "in_working_folder", "ligaments_to_keep", "load_results",
           "record_in_project", "record_kept_ligaments", "same_run", "why_analyse"]
