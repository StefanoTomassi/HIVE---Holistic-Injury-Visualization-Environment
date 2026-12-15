"""Tests of HIVE working folders (``core.project``)."""

import json
from pathlib import Path

import pytest

from core.project import (
    create_study,
    include_tree,
    list_studies,
    prepare_simulation,
    read_d3hsp,
    record_run,
    rewrite_includes,
    scan_includes,
)
from core.project.includes import COMMENT_PREFIX, locate
from core.project.layout import SimulationFolder, find_simulation_folder

# A study laid out like TestModel/runs/02_reference: the main key next to its
# own environment keys, shared keys in ../common, the HBM in a vivaplus folder,
# and the results in a subfolder.
MAIN_KEY_TEXT = """*KEYWORD
*INCLUDE_PATH
../../model/vivaplus/50M/
../common/
/cluster/only/path/
*INCLUDE_TRANSFORM
vivaplus-50M.key
  10000000  10000000  10000000
*INCLUDE
cockpit.key
*INCLUDE
gravity.k
*CONTROL_TERMINATION
     50.00
*END
"""

D3HSP_TEXT = """
     |  Version : mpp s R13                              |
     |  Revision: R13.1-138-g8429c8a10f                  |
     |  Platform   : Open-MPI 4.0.0 Xeon64               |
     |  Precision  : Single precision (I4R4)             |
 Start time   11/05/2026 06:07:16
 End time     11/05/2026 14:21:20
 Elapsed time   29644 seconds for  500501 cycles using    16 MPP procs

 N o r m a l    t e r m i n a t i o n                          11/05/26 14:21:20
"""


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="latin-1")
    return path


@pytest.fixture()
def study_files(tmp_path: Path) -> Path:
    root = tmp_path / "TestModel"
    _write(root / "model" / "vivaplus" / "50M" / "vivaplus-50M.key",
           "*KEYWORD\n*INCLUDE\nvivaplus-mesh.k\n*END\n")
    _write(root / "model" / "vivaplus" / "50M" / "vivaplus-mesh.k", "*KEYWORD\n*END\n")
    case = root / "runs" / "02_reference"
    _write(case / "ref_main.key", MAIN_KEY_TEXT)
    _write(case / "cockpit.key", "*KEYWORD\n*INCLUDE\nbelts.k\n*END\n")
    _write(root / "runs" / "common" / "gravity.k", "*KEYWORD\n*END\n")
    _write(root / "runs" / "common" / "belts.k", "*KEYWORD\n*END\n")
    _write(case / "run_1" / "binout0000", "b" * 10)
    _write(case / "run_1" / "d3hsp", D3HSP_TEXT)
    return root


def _snapshot(folder: Path):
    return {p: (p.stat().st_size, p.stat().st_mtime, p.read_bytes())
            for p in folder.rglob("*") if p.is_file()}


def test_create_study_and_list(tmp_path: Path):
    study = create_study(tmp_path / "ws", "Frontal belt study")
    assert study.experiment.is_dir()
    assert json.loads(study.project_file.read_text(encoding="utf-8"))["name"] == \
        "Frontal belt study"
    assert [s.root.name for s in list_studies(tmp_path / "ws")] == ["Frontal belt study"]
    with pytest.raises(ValueError):
        create_study(tmp_path / "ws", "  ")


def test_include_tree_stops_at_model(study_files: Path):
    main = study_files / "runs" / "02_reference" / "ref_main.key"
    files, known, missing = include_tree(main, descend=lambda p: "vivaplus" not in str(p))
    names = [p.name for p in files]
    assert names[0] == "ref_main.key"
    assert {"vivaplus-50M.key", "cockpit.key", "gravity.k", "belts.k"} <= set(names)
    assert "vivaplus-mesh.k" not in names  # the model file was not opened
    assert not missing and not known


def test_prepare_copies_only_keys(study_files: Path, tmp_path: Path):
    before = _snapshot(study_files)
    case = study_files / "runs" / "02_reference"
    study = create_study(tmp_path / "ws", "S")
    report = prepare_simulation(study, case / "run_1", case / "ref_main.key",
                                model_dirs=[study_files])
    sim = report.simulation
    assert sim.name.endswith("_02_reference_run_1")  # main key folder + run folder
    assert sim.root.parent == study.root
    assert report.main_keyword == sim.dyna / "ref_main.key"
    assert sorted(p.name for p in sim.env_keys.iterdir()) == \
        ["belts.k", "cockpit.key", "gravity.k"]
    assert [p.name for p in report.model_files] == ["vivaplus-50M.key"]
    # nothing of the results or the model is copied, originals untouched
    copied = {p.name for p in sim.root.rglob("*") if p.is_file()}
    assert not copied & {"binout0000", "d3hsp", "vivaplus-50M.key"}
    assert _snapshot(study_files) == before
    info = sim.read_info()
    assert Path(info["simulation_dir"]) == (case / "run_1").resolve()
    assert info["main_keyword"] == "dyna/ref_main.key"

    # the copied main key finds every file: copies for the environment, the
    # original folder for the model
    text = report.main_keyword.read_text(encoding="latin-1")
    assert COMMENT_PREFIX + "cockpit.key" in text and "env/cockpit.key" in text
    assert "/cluster/only/path/" in text
    files, _known, missing = include_tree(report.main_keyword,
                                          descend=lambda p: "vivaplus" not in str(p))
    assert not missing
    found = {p.name: p for p in files}
    assert found["cockpit.key"].parent == sim.env_keys.resolve()
    assert found["belts.k"].parent == sim.env_keys.resolve()
    assert found["vivaplus-50M.key"].parent.name == "50M"


def test_same_simulation_reuses_its_folder(study_files: Path, tmp_path: Path):
    case = study_files / "runs" / "02_reference"
    study = create_study(tmp_path / "ws", "S")
    first = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    again = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    assert first.root == again.root
    assert len(study.simulations()) == 1
    assert find_simulation_folder(first.env_keys) == first


def test_two_runs_of_one_key_get_their_own_folders(study_files: Path, tmp_path: Path):
    case = study_files / "runs" / "02_reference"
    _write(case / "binout0000", "b")  # a second run next to the main key
    study = create_study(tmp_path / "ws", "S")
    first = prepare_simulation(study, case, case / "ref_main.key").simulation
    second = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    assert first.root != second.root
    assert first.name.endswith("_02_reference")
    assert second.name.endswith("_02_reference_run_1")
    assert prepare_simulation(study, case / "run_1",
                              case / "ref_main.key").simulation == second


def test_archive_keeps_earlier_outputs(tmp_path: Path):
    sim = SimulationFolder(tmp_path / "2026-11-17_run")
    _write(sim.processed / "restraint_hbm_status.json", "{}")
    _write(sim.processed / "restraint_hbm_head.csv", "a")
    archived = sim.archive_outputs()
    assert archived is not None and archived.parent == sim.previous
    assert sorted(p.name for p in archived.iterdir()) == \
        ["restraint_hbm_head.csv", "restraint_hbm_status.json"]
    assert not sim.has_outputs()
    assert sim.archive_outputs() is None


def test_include_rewrite_other_drive_falls_back_to_absolute(tmp_path: Path, monkeypatch):
    import core.project.includes as includes

    def no_relpath(*_args):
        raise ValueError("path is on mount 'C:', start on mount 'D:'")

    _write(tmp_path / "lib" / "inc.key", "*KEYWORD\n")
    source = _write(tmp_path / "a" / "main.key", "*INCLUDE\n../lib/inc.key\n")
    monkeypatch.setattr(includes.os.path, "relpath", no_relpath)
    report = rewrite_includes(source, tmp_path / "b" / "c" / "main.key")
    assert report.rewritten[0][1] == (tmp_path / "lib" / "inc.key").resolve().as_posix()


def test_read_d3hsp_and_record_run(study_files: Path, tmp_path: Path):
    case = study_files / "runs" / "02_reference"
    meta = read_d3hsp(case / "run_1" / "d3hsp")
    assert meta["lsdyna_version"] == "mpp s R13"
    assert meta["n_cpu"] == 16
    assert meta["elapsed_seconds"] == 29644
    assert meta["start_time"] == "2026-11-05T06:07:16"
    assert meta["termination"] == "normal"

    study = create_study(tmp_path / "ws", "S")
    sim = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    record_run(study, sim, performed_by="tester")
    record_run(study, sim, performed_by="tester")
    saved = json.loads((sim.processed / "simulation_meta.json").read_text(encoding="utf-8"))
    assert saved["runs"][sim.name]["n_cpu"] == 16
    rows = study.validation_history.read_text(encoding="utf-8").strip().splitlines()
    assert len(rows) == 2 and sim.name in rows[1] and "tester" in rows[1]


def test_scan_and_locate_helpers(tmp_path: Path):
    _write(tmp_path / "inc" / "a.k", "*KEYWORD\n")
    main = _write(tmp_path / "main.key", "*INCLUDE_PATH\ninc/\n*INCLUDE\na.k\n")
    entries, folders = scan_includes(main)
    assert entries == ["a.k"] and folders == ["inc/"]
    assert locate("a.k", tmp_path, [tmp_path / "inc"]) == (tmp_path / "inc" / "a.k").resolve()


def test_own_name_and_rename(study_files: Path, tmp_path: Path):
    from core.project import default_name

    case = study_files / "runs" / "02_reference"
    assert default_name(case / "run_1", case / "ref_main.key") == "02_reference_run_1"
    assert default_name(case, case / "ref_main.key") == "02_reference"
    study = create_study(tmp_path / "ws", "S")
    first = prepare_simulation(study, case / "run_1", case / "ref_main.key",
                               name="Limiter 4 kN").simulation
    assert first.name.endswith("_Limiter 4 kN")
    _write(first.processed / "restraint_hbm_status.json", "{}")
    # a new name for the same run renames its folder, keeps date and contents
    renamed = prepare_simulation(study, case / "run_1", case / "ref_main.key",
                                 name="Limiter 3 kN").simulation
    assert renamed.name == first.name[:10] + "_Limiter 3 kN"
    assert not first.root.exists() and (renamed.processed / "restraint_hbm_status.json").is_file()
    # no name: the current name stays
    again = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    assert again.root == renamed.root and len(study.simulations()) == 1


def test_delete_simulation_keeps_run_folder(study_files: Path, tmp_path: Path):
    case = study_files / "runs" / "02_reference"
    study = create_study(tmp_path / "ws", "S")
    first = prepare_simulation(study, case / "run_1", case / "ref_main.key").simulation
    _write(first.processed / "restraint_hbm_status.json", "{}")
    kept = _write(first.root / "data" / "kept" / "binout0000", "b")
    kept.chmod(0o444)  # read-only files go, too
    before = _snapshot(study_files)
    study.delete_simulation(first)
    assert not first.root.exists()
    assert study.simulations() == []
    assert study.project_file.is_file()
    assert _snapshot(study_files) == before


def test_delete_simulation_refuses_other_folders(study_files: Path, tmp_path: Path):
    case = study_files / "runs" / "02_reference"
    study = create_study(tmp_path / "ws", "S")
    other = create_study(tmp_path / "ws", "T")
    sim = prepare_simulation(other, case / "run_1", case / "ref_main.key").simulation
    with pytest.raises(ValueError):
        study.delete_simulation(sim)  # not in this study
    with pytest.raises(ValueError):
        study.delete_simulation(SimulationFolder(study.root / "no_simulation"))
    inside = SimulationFolder(study.root / "2026-12-11_run")
    inside.write_info({"simulation_dir": str(inside.root / "dyna")})
    with pytest.raises(ValueError):
        study.delete_simulation(inside)  # the LS-DYNA results would go with it
    assert sim.root.is_dir() and inside.root.is_dir()
