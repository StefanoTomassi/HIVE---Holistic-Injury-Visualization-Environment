"""Restraint analysis with a HIVE working folder, and reuse of stored results."""

import json
import os
from pathlib import Path

from core.project.layout import SimulationFolder
from restraint_system_analysis.context import SimulationFiles
from restraint_system_analysis.hbm import CRITERIA_CSV, DERIVED_CSV, STATUS_JSON
from restraint_system_analysis.project_results import (
    ANALYSIS_VERSION,
    MATCH,
    UNKNOWN,
    archive_previous,
    find_stored_results,
    fingerprint,
    in_working_folder,
)


def _run(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "binout0000").write_bytes(b"b" * 10)
    (folder / "d3plot").write_bytes(b"d")
    (folder / "main.key").write_text("*INCLUDE\nenv.k\n*CONTROL_TERMINATION\n",
                                     encoding="latin-1")
    (folder / "env.k").write_text("*KEYWORD\n", encoding="latin-1")
    return folder


def _store(folder: Path, status: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CRITERIA_CSV).write_text("x", encoding="utf-8")
    (folder / DERIVED_CSV).write_text("x", encoding="utf-8")
    (folder / "restraint_hbm_head.csv").write_text("x", encoding="utf-8")
    (folder / STATUS_JSON).write_text(json.dumps(status), encoding="utf-8")


def test_without_study_nothing_changes(tmp_path: Path):
    run = _run(tmp_path / "run")
    files = SimulationFiles(simulation_dir=run, main_keyword=run / "main.key")
    assert in_working_folder(files) == (files, [])


def test_study_gets_keys_and_outputs(tmp_path: Path):
    run = _run(tmp_path / "sims" / "belt")
    files, notes = in_working_folder(SimulationFiles(
        simulation_dir=run, main_keyword=run / "main.key",
        project_root=tmp_path / "ws" / "Belt study"))
    assert not notes
    sim = SimulationFolder(Path(files.project_root) / files.run_name)
    assert files.run_name.endswith("_belt")
    assert files.main_keyword == sim.dyna / "main.key"
    assert (sim.env_keys / "env.k").is_file()
    assert files.resolved_output_dir == sim.processed
    assert files.resolved_definition_dir.parent == sim.definitions
    assert files.simulation_dir == run  # results are read where they are
    assert not (sim.root / "binout0000").exists()


def test_matching_results_are_reused(tmp_path: Path):
    run = _run(tmp_path / "run")
    files = SimulationFiles(simulation_dir=run, main_keyword=run / "main.key")
    assert find_stored_results(files) is None
    _store(run / "hive_restraint", {"fingerprint": fingerprint(run),
                                   "hive_analysis_version": ANALYSIS_VERSION})
    stored = find_stored_results(files)
    assert stored is not None and stored.state == MATCH
    assert "HEAD" in stored.results.region_csvs

    binout = run / "binout0000"
    binout.write_bytes(b"new result")
    os.utime(binout, (1, 1))
    assert find_stored_results(files) is None


def test_old_results_without_fingerprint_are_offered(tmp_path: Path):
    run = _run(tmp_path / "run")
    _store(run / "hive_restraint", {"criteria": {}})
    stored = find_stored_results(SimulationFiles(simulation_dir=run))
    assert stored is not None and stored.state == UNKNOWN
    assert "older HIVE" in stored.note


def test_rerun_keeps_previous_outputs(tmp_path: Path):
    run = _run(tmp_path / "run")
    files, _ = in_working_folder(SimulationFiles(
        simulation_dir=run, main_keyword=run / "main.key", project_root=tmp_path / "ws" / "S"))
    _store(files.resolved_output_dir, {"fingerprint": fingerprint(run),
                                       "hive_analysis_version": ANALYSIS_VERSION})
    assert find_stored_results(files).state == MATCH
    archived = archive_previous(files)
    assert archived is not None and (archived / STATUS_JSON).is_file()
    assert find_stored_results(files) is None


def test_long_include_paths_give_one_note():
    from restraint_system_analysis.project_results import _short_warnings

    long_path = "dyna/main.key: include path longer than 80 characters: ../a.k"
    notes = _short_warnings([long_path, "Include files not found: b.k", long_path + "2"])
    assert len(notes) == 2 and notes[0] == "Include files not found: b.k"
    assert ": 2." in notes[1] and "not affected" in notes[1]
    assert _short_warnings([]) == []
