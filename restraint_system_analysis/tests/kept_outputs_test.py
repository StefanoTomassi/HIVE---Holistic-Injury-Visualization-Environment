"""Simulation outputs kept in the workspace, and analysis from them."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from core.project.layout import SimulationFolder
from restraint_system_analysis import kept_outputs, neck_ligaments
from restraint_system_analysis.context import SimulationFiles
from restraint_system_analysis.hbm import CRITERIA_CSV, DERIVED_CSV, STATUS_JSON
from restraint_system_analysis.project_results import (
    ANALYSIS_VERSION,
    fingerprint,
    in_working_folder,
    ligaments_to_keep,
    record_kept_ligaments,
    same_run,
    why_analyse,
)


def _files(tmp_path: Path) -> SimulationFiles:
    run = tmp_path / "runs" / "belt"
    run.mkdir(parents=True)
    for name in ("binout0000", "binout0001", "binout0001%001", "d3hsp", "dynain_ini",
                 "d3plot", "d3plot01", "d3dump01", "adptmp"):
        (run / name).write_bytes(name.encode())
    (run / "main.key").write_text("*INCLUDE\nenv.k\n*CONTROL_TERMINATION\n", encoding="latin-1")
    (run / "env.k").write_text("*KEYWORD\n", encoding="latin-1")
    return SimulationFiles(simulation_dir=run, main_keyword=run / "main.key",
                           project_root=tmp_path / "ws" / "Study", keep_outputs=True)


def _sim(files: SimulationFiles) -> SimulationFolder:
    return SimulationFolder(Path(files.project_root) / files.run_name)


def test_outputs_are_kept_without_d3plot(tmp_path: Path):
    files = _files(tmp_path)
    updated, notes = in_working_folder(files)
    assert not notes
    sim = _sim(updated)
    assert updated.simulation_dir == kept_outputs.kept_folder(sim)
    assert updated.run_folder == files.simulation_dir
    assert sorted(p.name for p in updated.simulation_dir.iterdir()) == [
        "binout0000", "binout0001", "binout0001%001", "d3hsp", kept_outputs.MANIFEST]
    assert kept_outputs.is_complete(sim)
    # the next analysis stores the ligament strain, so stored results do not do
    assert ligaments_to_keep(updated)
    record_kept_ligaments(updated, True)
    assert not ligaments_to_keep(updated)
    in_working_folder(files)    # unchanged run: the entry stays
    assert kept_outputs.ligaments(sim) == kept_outputs.LIGAMENTS_KEPT


def test_unused_files_of_an_earlier_hive_are_dropped(tmp_path: Path, monkeypatch):
    files = _files(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(kept_outputs, "KEPT", ("binout*", "d3hsp", "dynain*", "adptmp"))
        sim = _sim(in_working_folder(files)[0])
    folder = kept_outputs.kept_folder(sim)
    assert (folder / "adptmp").is_file()
    (files.simulation_dir / "dynain_ini").unlink()      # the kept one is the last copy
    in_working_folder(files)
    assert not (folder / "adptmp").exists() and (folder / "dynain_ini").is_file()
    assert (files.simulation_dir / "adptmp").is_file()
    assert kept_outputs.is_complete(sim)


def test_without_the_tick_nothing_is_kept(tmp_path: Path):
    files = replace(_files(tmp_path), keep_outputs=False)
    updated, _notes = in_working_folder(files)
    assert updated.simulation_dir == files.simulation_dir and updated.run_folder is None
    assert not kept_outputs.kept_folder(_sim(updated)).exists()


def test_run_folder_can_be_deleted(tmp_path: Path):
    files = _files(tmp_path)
    sim = _sim(in_working_folder(files)[0])
    key = (sim.dyna / "main.key").read_bytes()
    info = sim.read_info()
    shutil.rmtree(str(files.simulation_dir))
    assert kept_outputs.can_analyse(sim)
    updated, notes = in_working_folder(replace(files, main_keyword=sim.main_keyword))
    assert (updated.simulation_dir / "binout0000").read_bytes() == b"binout0000"
    assert updated.main_keyword == sim.main_keyword
    assert updated.run_name == sim.name
    assert len(notes) == 1
    assert (sim.dyna / "main.key").read_bytes() == key and sim.read_info() == info


def test_files_deleted_in_the_run_folder_stay_kept(tmp_path: Path):
    files = _files(tmp_path)
    sim = _sim(in_working_folder(files)[0])
    for name in ("d3hsp", "binout0001", "d3plot"):
        (files.simulation_dir / name).unlink()
    updated, _notes = in_working_folder(files)
    assert updated.run_folder == files.simulation_dir
    assert kept_outputs.is_complete(sim)
    assert (updated.simulation_dir / "d3hsp").is_file()
    assert (updated.simulation_dir / "binout0001").is_file()


def test_damaged_set_is_repaired_without_losing_the_rest(tmp_path: Path):
    files = _files(tmp_path)
    sim = _sim(in_working_folder(files)[0])
    folder = kept_outputs.kept_folder(sim)
    (folder / "d3hsp").unlink()
    (files.simulation_dir / "binout0001").unlink()
    assert not kept_outputs.is_complete(sim)
    in_working_folder(files)
    assert kept_outputs.is_complete(sim)
    assert (folder / "binout0001").is_file()


def test_another_run_in_the_folder_replaces_the_kept_one(tmp_path: Path):
    files = _files(tmp_path)
    sim = _sim(in_working_folder(files)[0])
    folder = kept_outputs.kept_folder(sim)
    record_kept_ligaments(replace(files, run_name=sim.name,
                                  run_folder=files.simulation_dir), True)
    (folder / neck_ligaments.HISTORY_FILE).write_bytes(b"old run")
    for path in files.simulation_dir.glob("binout*"):
        path.unlink()
    (files.simulation_dir / "binout0000").write_bytes(b"a new run")
    # without the tick the new run is analysed, not the kept one
    updated, _notes = in_working_folder(replace(files, keep_outputs=False))
    assert updated.simulation_dir == files.simulation_dir
    updated, _notes = in_working_folder(files)
    assert [p.name for p in sorted(folder.glob("binout*"))] == ["binout0000"]
    assert (folder / "binout0000").read_bytes() == b"a new run"
    assert not (folder / neck_ligaments.HISTORY_FILE).exists()
    assert ligaments_to_keep(updated)


def test_copy_when_hard_links_are_not_possible(tmp_path: Path, monkeypatch):
    def no_link(_source, _target):
        raise OSError("other drive")

    monkeypatch.setattr(kept_outputs.os, "link", no_link)
    files = _files(tmp_path)
    updated, notes = in_working_folder(files)
    assert not notes and kept_outputs.is_complete(_sim(updated))
    assert fingerprint(updated.simulation_dir, files.simulation_dir) == fingerprint(
        files.simulation_dir)


def test_failed_copy_falls_back_to_the_run_folder(tmp_path: Path, monkeypatch):
    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(kept_outputs.os, "link", fail)
    monkeypatch.setattr(kept_outputs.shutil, "copy2", fail)
    files = _files(tmp_path)
    updated, notes = in_working_folder(files)
    assert updated.simulation_dir == files.simulation_dir
    assert len(notes) == 1 and "disk full" in notes[0]
    assert not kept_outputs.is_complete(_sim(updated))


def test_deleted_d3plot_does_not_outdate_stored_results():
    stored = {"binout0000": [1, 1], "d3plot": [2, 2], "d3plot01": [3, 3]}
    assert same_run(stored, {"binout0000": [1, 1]})
    assert same_run(stored, dict(stored))
    assert not same_run(stored, {"binout0000": [1, 9], "d3plot": [2, 2]})
    assert not same_run({"binout0000": [1, 1]}, stored)     # a d3plot that is new
    assert not same_run(stored, {"d3plot": [2, 2]})


def test_ligament_histories_survive_the_round_trip(tmp_path: Path):
    strain = np.array([[0.1, 0.2, 0.4], [0.3, 0.5, 0.6], [0.0, 0.1, 0.9]], dtype=np.float32)
    histories = (np.array([0.0, 1.0, 2.0]), {"NE-A": strain.astype(float)})
    path = tmp_path / neck_ligaments.HISTORY_FILE
    neck_ligaments.write_histories(histories, path)
    assert [p.name for p in tmp_path.iterdir()] == [path.name]
    read = neck_ligaments.read_histories(path, {"NE-A": 1, "NE-B": 2})
    assert neck_ligaments.summarise_histories(read) == (
        neck_ligaments.summarise_histories(histories))
    median, time, peak = neck_ligaments.summarise_histories(read)["NE-A"]
    assert (median, time, peak) == (pytest.approx(0.5), 1.0, pytest.approx(0.9))


def test_deleting_the_kept_outputs_leaves_run_and_results(tmp_path: Path):
    files = _files(tmp_path)
    sim = _sim(in_working_folder(files)[0])
    sim.processed.mkdir(parents=True, exist_ok=True)
    (sim.processed / "result.csv").write_text("1")
    before = sorted(p.name for p in files.simulation_dir.iterdir())
    kept_outputs.delete_kept(sim)
    assert not kept_outputs.kept_folder(sim).exists()
    assert sorted(p.name for p in files.simulation_dir.iterdir()) == before
    assert (files.simulation_dir / "binout0000").read_bytes() == b"binout0000"
    assert (sim.processed / "result.csv").is_file() and sim.main_keyword.is_file()
    kept_outputs.delete_kept(sim)       # nothing there: no error
    in_working_folder(files)            # and they can be kept again
    assert kept_outputs.is_complete(sim)


def test_analyse_again_is_offered_only_when_needed(tmp_path: Path):
    files = _files(tmp_path)
    updated = in_working_folder(files)[0]
    sim = _sim(updated)
    assert why_analyse(sim) == "not analysed yet"
    sim.processed.mkdir(parents=True, exist_ok=True)

    def store(**changes):
        status = {"hive_analysis_version": ANALYSIS_VERSION,
                  "fingerprint": fingerprint(updated.simulation_dir, updated.run_folder)}
        status.update(changes)
        (sim.processed / STATUS_JSON).write_text(json.dumps(status), encoding="utf-8")

    store()
    assert why_analyse(sim) == "results are incomplete"
    for name in (CRITERIA_CSV, DERIVED_CSV):
        (sim.processed / name).write_text("")
    assert "ligament" in why_analyse(sim)
    record_kept_ligaments(updated, True)
    assert why_analyse(sim) == ""
    store(hive_analysis_version="restraint-1")
    assert "restraint-1" in why_analyse(sim)
    store()
    (files.simulation_dir / "d3plot").unlink()
    (files.simulation_dir / "binout0001").unlink()
    assert why_analyse(sim) == ""                       # deleted files are fine
    (files.simulation_dir / "binout0000").unlink()
    (files.simulation_dir / "binout0000").write_bytes(b"run again")
    assert why_analyse(sim) == "simulation files changed since"
