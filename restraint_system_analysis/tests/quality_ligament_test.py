"""Unit tests for the simulation quality check and the neck ligament strain."""

import json
from pathlib import Path

import pytest

from restraint_system_analysis.context import HbmModel, IdOffsets
from restraint_system_analysis.hbm_criteria import QUALITY, REGIONS
from restraint_system_analysis.neck_ligaments import (
    classify,
    describe,
    load_ligament_limits,
)
from restraint_system_analysis.quality import build_quality, compute_quality

DICTIONARY = json.loads((Path(__file__).parents[1] / "vivaplus_hbm_dictionary.json")
                        .read_text(encoding="utf-8"))


def _quality_csv(path: Path, columns) -> Path:
    """Dynasaur-style CSV: 4 header rows, then (time, value) column pairs."""
    names, rows = [], []
    for name, time, values in columns:
        names += [name, name]
        rows.append(time)
        rows.append(values)
    lines = [";".join([QUALITY] * len(names)), ";".join(names),
             ";".join(["time [ms]", "energy [J]"] * len(columns)),
             ";".join(["millisecond", "J"] * len(columns))]
    for k in range(len(rows[0])):
        lines.append(";".join(str(series[k]) for series in rows))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_quality_region_and_objects() -> None:
    assert QUALITY in REGIONS and "_" not in QUALITY
    bundle = build_quality(HbmModel(offsets=IdOffsets(part=10000000)), DICTIONARY)
    objects = {o["type"]: o for o in bundle.objects}
    assert objects["ENERGY_GLOBAL"]["id"] == [0]
    assert objects["ENERGY_PART"]["id_range"] == [10100001, 10756210]
    names = {v.name for v in bundle.visualizations}
    # the supervisor's global energy channels plus the CP 551 added-mass percentage
    assert {"energy_ratio", "hourglass_energy", "internal_energy", "percent_increase",
            "hbm_hourglass_energy"} <= names
    assert all(v.region == QUALITY for v in bundle.visualizations)


def test_quality_checks_against_cp551(tmp_path: Path) -> None:
    time = [0.0, 50.0, 100.0]
    csv = _quality_csv(tmp_path / "q.csv", [
        ("internal_energy", time, [0.0, 800.0, 1000.0]),
        ("hbm_internal_energy", time, [0.0, 100.0, 200.0]),
        ("hourglass_energy", time, [0.0, 120.0, 90.0]),
        ("hbm_hourglass_energy", time, [0.0, 10.0, 20.0]),
        ("percent_increase", time, [0.0, 1.0, 6.0]),
        ("energy_ratio", time, [1.0, 1.01, 1.02]),
    ])
    derived = compute_quality(str(csv))
    assert derived["quality_hourglass_ratio"][2] == pytest.approx(12.0)  # max/max
    assert derived["quality_hourglass_ok"][2] == 0.0                     # > 10 %
    assert derived["quality_added_mass_percent"][2] == pytest.approx(6.0)
    assert derived["quality_added_mass_ok"][2] == 0.0                    # > 5 %
    assert derived["quality_hbm_hourglass_ratio"][2] == pytest.approx(10.0)
    assert derived["quality_energy_ratio_final"][2] == pytest.approx(1.02)
    assert derived["quality_end_time"][2] == pytest.approx(100.0)
    # exact names: "internal_energy" must not pick up "hbm_internal_energy"
    assert compute_quality(None) == {}


def test_ligament_limits_come_from_the_whiplash_dictionary() -> None:
    limits = load_ligament_limits(DICTIONARY)
    assert limits["NE-ligaments-C4-C5-ISL-M"] == (59.7, 72.1)
    assert limits["NE-ligament-C1-C2-ALL-L"] is None  # listed without a limit
    assert all(name.startswith("NE") for name in limits)


def test_ligament_names_and_status() -> None:
    assert describe("NE-ligaments-C4-C5-ISL-M") == ("C4-C5", "interspinous")
    assert describe("NE-ligament-OC-C1-PAOM-C") == ("OC-C1", "posterior atlanto-occipital membrane")
    assert classify(50.0, (59.7, 72.1)) == "below limits"
    assert classify(65.0, (59.7, 72.1)) == "between limits"
    assert classify(80.0, (59.7, 72.1)) == "above upper limit"
    assert classify(80.0, None) == "no limit"
