"""Simulation settings read from the keywords: the "Simulation" tab."""

from pathlib import Path

from restraint_system_analysis import run_settings as rs
from restraint_system_analysis.belt_hardware import _evaluate
from restraint_system_analysis.context import IdOffsets, ResolvedInclude

MAIN = """*KEYWORD
*TITLE
Reference run: settle, then crash
$ This run settles the occupant, then the crash starts.
$#  endtim    endcyc
*CONTROL_TERMINATION
    400.00         0
*CONTROL_TIMESTEP
       0.0       0.9         0       0.0   -3.3E-4
*DATABASE_NODOUT
       0.1         2
*DATABASE_BINARY_D3PLOT
       2.0
*DEFINE_CURVE
     10000         0       1.0       1.0       0.0       0.0
                 0.0                 0.0
                10.0             0.00981
              5000.0             0.00981
*LOAD_BODY_Z
     10000       1.0
*DAMPING_GLOBAL
   9300050        0.
*DEFINE_CURVE_TITLE
Settle damping
   9300050         0        1.        1.        0.        0.
                  0.                0.05
                170.                0.05
              170.10                  0.
              1000.0                  0.
*INCLUDE
cockpit.k
*END
"""

COCKPIT = """*KEYWORD
*PARAMETER
I LAT_IMP         0
$ DV 50 km/h: the limiter reaches its second level
R DV             50.
R DUR           100.
R BELTLL1         4.
R BELTLL2         6.
*PARAMETER_EXPRESSION
R DVX     -(DV/3.6)+1E-7
R SMALL   0.92e-6+DV*0.085e-6
*DEFINE_CURVE_TITLE
Frontal pulse shape
   9990002         0&DUR              1.       2.2        0.
           -2.200000                 0.0
                  0.                  0.
                0.02              0.0023
*END
"""

DICTIONARY = {
    "model": "Test cockpit",
    "run_settings": {
        "crash_start": {"selector": "LAT_IMP", "curves": {"0": "Frontal pulse shape"}},
        "items": [
            {"group": rs.CRASH, "parameter": "DV", "label": "Speed change", "unit": "km/h"},
            {"group": rs.BELT, "parameters": ["BELTLL1", "BELTLL2"],
             "label": "Limiter", "unit": "kN"},
            {"group": rs.BELT, "parameter": "NOT_THERE", "label": "Missing"},
        ],
    },
}


def _files(tmp_path: Path):
    (tmp_path / "main.k").write_text(MAIN, encoding="latin-1")
    (tmp_path / "cockpit.k").write_text(COCKPIT, encoding="latin-1")
    return [ResolvedInclude(tmp_path / "main.k", IdOffsets(), 0),
            ResolvedInclude(tmp_path / "cockpit.k", IdOffsets(), 1)]


def test_settings_from_keywords(tmp_path: Path) -> None:
    settings = rs.read_run_settings(_files(tmp_path), DICTIONARY)
    facts = {f["label"]: f["value"] for f in settings["facts"]}
    assert settings["title"] == "Reference run: settle, then crash"
    assert "This run settles the occupant, then the crash starts." in settings["notes"]
    assert facts["Speed change"] == "50 km/h"
    assert facts["Limiter"] == "4 / 6 kN"     # one unit for all
    assert "Missing" not in facts
    # SFA * (value + OFFA) = 100 * (0 + 2.2): the pulse of a shifted copy
    assert facts["Crash pulse starts at"] == "220 ms"
    assert facts["Simulated time"] == "400 ms"
    assert facts["Gravity"] == "1.00 g along z, full after 10 ms"
    assert facts["Global mass damping"] == "Settle damping: max 0.05, zero from 170.1 ms"
    assert facts["Mass scaling"].startswith("on: time step")
    assert facts["Output intervals (ms)"] == "nodout 0.1, d3plot 2"
    assert settings["explained_by"] == "Test cockpit"
    rows = {p["name"]: p for p in settings["parameters"]}
    assert rows["DV"]["comment"] == "DV 50 km/h: the limiter reaches its second level"
    assert rows["DV"]["file"] == "cockpit.k" and rows["DV"]["value"] == 50.0
    assert abs(rows["DVX"]["value"] + 50 / 3.6) < 1e-5
    assert abs(rows["SMALL"]["value"] - (0.92e-6 + 50 * 0.085e-6)) < 1e-12


def test_expression_with_exponent() -> None:
    assert abs(_evaluate("0.92e-6+SEX*0.085e-6", {"SEX": 1.0}) - 1.005e-6) < 1e-15


def test_without_dictionary_and_differences(tmp_path: Path) -> None:
    plain = rs.read_run_settings(_files(tmp_path))
    labels = {f["label"] for f in plain["facts"]}
    assert "Speed change" not in labels and "Simulated time" in labels
    assert plain["explained_by"] == ""
    rs.write_run_settings(plain, tmp_path)
    assert rs.load_run_settings(tmp_path)["title"] == plain["title"]
    other = {"facts": [dict(f, value="500 ms") if f["label"] == "Simulated time" else f
                       for f in plain["facts"]]}
    assert rs.differing([plain, other]) == ["Simulated time"]
    assert rs.differing([plain, None]) != []


def test_no_crash_and_times_after_the_end(tmp_path: Path) -> None:
    """A settling run (DV = 0) has no crash start; a trigger after the end is marked."""
    files = _files(tmp_path)
    cockpit = files[1].path
    cockpit.write_text(cockpit.read_text(encoding="latin-1").replace(
        "R DV             50.", "R DV              0.").replace(
        "R BELTLL2         6.", "R BELTLL2         6.\nR FTRIGG       1000."), encoding="latin-1")
    dictionary = {"run_settings": dict(DICTIONARY["run_settings"], items=[
        {"group": rs.BELT, "parameter": "FTRIGG", "label": "Trigger", "unit": "ms"}])}
    dictionary["run_settings"]["crash_start"] = dict(
        DICTIONARY["run_settings"]["crash_start"], only_if_nonzero="DV")
    facts = {f["label"]: f["value"] for f in rs.read_run_settings(files, dictionary)["facts"]}
    assert "Crash pulse starts at" not in facts
    assert facts["Trigger"] == "1000 ms (after the end: not reached)"


SUMMARY_DICTIONARY = {"run_settings": dict(DICTIONARY["run_settings"], items=[
    {"group": rs.CRASH, "parameter": "DV", "label": "Speed change", "unit": "km/h",
     "summary": "Delta-v"},
    {"group": rs.CRASH, "parameter": "LAT_IMP", "label": "Side pulse", "summary": "Crash",
     "values": {"0": "Frontal", "1": "Side"}},
    {"group": rs.CRASH, "parameter": "DUR", "label": "Pulse duration", "unit": "ms"},
])}


def test_summary_picks_short_labels(tmp_path: Path) -> None:
    settings = rs.read_run_settings(_files(tmp_path), SUMMARY_DICTIONARY)
    tiles = {t["label"]: t["value"] for t in rs.summary(settings, SUMMARY_DICTIONARY)}
    assert tiles == {"Delta-v": "50 km/h", "Crash": "Frontal", "Crash at": "220 ms",
                     "End time": "400 ms"}
    assert rs.summary(None, SUMMARY_DICTIONARY) == []


def test_quick_settings_skips_huge_files(tmp_path: Path, monkeypatch) -> None:
    main = tmp_path / "dyna" / "main.k"
    env = tmp_path / "dyna" / "env"
    env.mkdir(parents=True)
    main.write_text(MAIN, encoding="latin-1")
    (env / "cockpit.k").write_text(COCKPIT, encoding="latin-1")
    # a settled state file: huge in a real run, and it must not count
    (env / "state.k").write_text("*KEYWORD\n*PARAMETER\nR DV            99.\n*END\n"
                                 + "$\n" * 3000, encoding="latin-1")
    monkeypatch.setattr(rs, "QUICK_MAX_BYTES", 3000)
    assert [p.name for p in rs.copied_keys(main, env)] == ["main.k", "cockpit.k"]
    settings = rs.quick_settings(main, env, SUMMARY_DICTIONARY)
    tiles = {t["label"]: t["value"] for t in rs.summary(settings, SUMMARY_DICTIONARY)}
    assert tiles["Delta-v"] == "50 km/h" and tiles["Crash at"] == "220 ms"
