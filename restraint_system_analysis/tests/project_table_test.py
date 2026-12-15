"""Table of simulations on the workspace page."""

import json
from pathlib import Path

import dash

dash.Dash(__name__, use_pages=True, pages_folder="")  # register_page needs an app

from core.project.layout import SimulationFolder  # noqa: E402
from GUI.layout.pages import project_table as table  # noqa: E402
from restraint_system_analysis import run_settings as rs  # noqa: E402

HBM = {"model": "Test HBM", "hbm_main_file_glob": "hbm-*.key",
       "occupant_variants": [{"match": "50F", "label": "female"},
                             {"match": "50M", "label": "male"}]}
COCKPIT = {"run_settings": {"items": [
    {"group": rs.CRASH, "parameter": "DV", "label": "Speed change", "unit": "km/h",
     "summary": "Delta-v"}]}}


def _sim(tmp_path: Path) -> SimulationFolder:
    sim = SimulationFolder(tmp_path / "2026-12-11_crash_DV50")
    (sim.env_keys).mkdir(parents=True)
    (sim.dyna / "main.key").write_text("*KEYWORD\n*CONTROL_TERMINATION\n     150.0\n*END\n")
    (sim.env_keys / "cockpit.key").write_text("*KEYWORD\n*PARAMETER\nR DV             50.\n*END\n")
    sim.write_info({"main_keyword": "dyna/main.key",
                    "environment_keys": {"dyna/env/hbm-50F_settled.key": "x"}})
    return sim


def test_summary_tiles_from_copied_keys(tmp_path: Path) -> None:
    sim = _sim(tmp_path)
    tiles = {t["label"]: t["value"] for t in table.summary_tiles(sim, {}, COCKPIT, HBM)}
    assert tiles == {"Delta-v": "50 km/h", "End time": "150 ms", "Airbags": "none",
                     "Human body model": "Test HBM, female"}
    cached = json.loads((sim.root / table.SUMMARY_CACHE).read_text(encoding="utf-8"))
    assert cached["summary"][0]["value"] == "50 km/h"
    # stored settings of an analysis come first
    sim.processed.mkdir(parents=True)
    rs.write_run_settings({"facts": [rs.fact(rs.CRASH, "Speed change", "56 km/h")]},
                          sim.processed)
    tiles = {t["label"]: t["value"] for t in table.summary_tiles(
        sim, {"occupant": {"model": "Test HBM", "file": "hbm-50M.key"}}, COCKPIT, HBM)}
    assert tiles == {"Delta-v": "56 km/h", "Human body model": "Test HBM, male"}


def test_rows_and_empty_detail(tmp_path: Path) -> None:
    sim = _sim(tmp_path)
    row, more = table.run_rows(sim, [], {}, "kept", [])
    assert row.id == {"type": "project-row", "sim": sim.name}
    assert more.id == {"type": "project-detail", "sim": sim.name}
    assert more.style == {"display": "none"}
    assert "No settings" in str(table.detail([]))


def test_display_name_drops_the_date() -> None:
    assert table.display_name("2026-12-11_crash_rest50_DV56") == ("crash_rest50_DV56",
                                                                  "2026-12-11")
    assert table.display_name("my_run") == ("my_run", "")


def test_restraint_page_run_name() -> None:
    from GUI.layout.pages.restraint_page import run_name
    assert run_name(r"D:\ws\Study\2026-12-04_ref_DV50\data\processed") == "ref_DV50"
    assert run_name(r"D:\runs\hive_output") == "" and run_name(None) == ""
