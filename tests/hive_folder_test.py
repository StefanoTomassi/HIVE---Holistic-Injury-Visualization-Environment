"""Unit tests for HIVE's automatic run folder (core.io.hive_folder)."""

from core.io.hive_folder import (
    find_run_folder,
    run_folder_for,
    safe_name,
)


def test_run_folder_created_next_to_simulation(tmp_path):
    sim = tmp_path / "run_1"
    sim.mkdir()
    folder = run_folder_for(sim)
    assert folder.root.parent == tmp_path
    assert folder.root.name.endswith("_run_1")
    assert folder.info_file.is_file()
    assert folder.definitions.is_dir()
    assert folder.processed.is_dir()
    assert folder.source_dir() == sim.resolve()


def test_run_folder_is_reused_for_same_simulation(tmp_path):
    sim = tmp_path / "run_1"
    sim.mkdir()
    first = run_folder_for(sim)
    second = run_folder_for(sim)
    assert first.root == second.root
    assert find_run_folder(sim).root == first.root


def test_run_folder_distinguishes_simulations(tmp_path):
    first = run_folder_for(tmp_path / "run_1")
    second = run_folder_for(tmp_path / "run_2")
    assert first.root != second.root


def test_run_folder_name_collision_gets_suffix(tmp_path):
    sim = tmp_path / "run_1"
    sim.mkdir()
    folder = run_folder_for(sim)
    # A different run whose plain name is already taken gets "_2".
    other = tmp_path / "run_1_copy"
    other.mkdir()
    taken = run_folder_for(other, name=folder.root.name.split("_", 1)[1])
    assert taken.root != folder.root


def test_definition_dir_is_timestamped(tmp_path):
    sim = tmp_path / "run_1"
    sim.mkdir()
    folder = run_folder_for(sim)
    first = folder.definition_dir("2026-01-01_1200")
    second = folder.definition_dir("2026-01-01_1300")
    assert first.parent == folder.definitions
    assert first != second
    assert first.is_dir() and second.is_dir()


def test_archive_outputs_moves_files_to_previous(tmp_path):
    sim = tmp_path / "run_1"
    sim.mkdir()
    folder = run_folder_for(sim)
    csv = folder.processed / "criteria_results.csv"
    csv.write_text("data", encoding="utf-8")
    archive = folder.archive_outputs()
    assert archive is not None
    assert archive.parent == folder.previous
    assert (archive / "criteria_results.csv").is_file()
    assert not csv.exists()
    # Nothing left to archive on a second call.
    assert folder.archive_outputs() is None


def test_safe_name_replaces_invalid_characters():
    assert safe_name('a<b>:c"d/e\\f|g?h*i') == "a_b__c_d_e_f_g_h_i"
