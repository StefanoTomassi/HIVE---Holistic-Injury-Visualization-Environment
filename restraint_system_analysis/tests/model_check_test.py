"""What HIVE says when model files are missing, and that adding them is noticed."""

import json
from pathlib import Path

from restraint_system_analysis.context import SimulationFiles
from restraint_system_analysis.hbm_criteria import NO_IDS_DEF
from restraint_system_analysis.model_check import (
    check_model,
    list_file_missing,
    list_file_name,
)
from restraint_system_analysis.project_results import _list_file_added

STATUS = {"statuses": [{"name": "Rib strain / fracture risk", "available": False,
                        "missing_reason": "rib part groups not found: " + NO_IDS_DEF}]}


def _run(tmp_path: Path) -> Path:
    # deep folders, so that the search around the HBM files stays inside this test
    hbm = tmp_path / "project" / "a" / "b" / "vivaplus" / "model" / "50M"
    hbm.mkdir(parents=True)
    (hbm / "vivaplus-test.key").write_text("*KEYWORD\n*END\n")
    main = hbm.parents[1] / "main.key"
    main.write_text("*KEYWORD\n*INCLUDE\nmodel/50M/vivaplus-test.key\n*END\n")
    return main


def test_list_file_is_reported_and_then_found(tmp_path: Path):
    main = _run(tmp_path)
    check = check_model(main, [])
    assert check.hbm and not check.missing and not check.complete
    assert list_file_name() in check.advice() and "1. " in check.advice()

    files = SimulationFiles(simulation_dir=main.parent, main_keyword=main)
    assert not _list_file_added(files, STATUS)
    complete = tmp_path / "download" / "vivaplus"
    complete.mkdir(parents=True)
    (complete / list_file_name()).write_text(json.dumps({"OBJECTS": []}))
    assert check_model(main, [complete]).complete
    assert check_model(main, [complete]).advice() == ""
    added = SimulationFiles(simulation_dir=main.parent, main_keyword=main,
                            model_dirs=(complete,))
    assert _list_file_added(added, STATUS)
    assert not _list_file_added(added, {"statuses": []})


def test_missing_include_and_missing_human_model(tmp_path: Path):
    main = tmp_path / "main.key"
    main.write_text("*KEYWORD\n*INCLUDE\nbelt.k\n*END\n")
    check = check_model(main, [])
    assert not check.hbm and len(check.missing) == 1
    assert "belt.k" in check.advice() and "VIVA+" in check.advice()


def test_only_a_missing_list_file_counts():
    assert list_file_missing(STATUS)
    other = f"{list_file_name()} has none that exist in this model's *PART cards"
    assert not list_file_missing({"statuses": [
        {"available": False, "missing_reason": other}]})
