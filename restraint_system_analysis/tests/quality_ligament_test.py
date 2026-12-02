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


def test_settling_run_without_reference_energy(tmp_path: Path) -> None:
    """A settling run: internal energy never positive, energy ratio divided by ~0
    at the start. No absurd hourglass share, the start of the ratio left out."""
    time = [float(t) for t in range(12)]
    reference_work = [0.0, 1e-5, 1e-4, 0.2, 0.5, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5]
    csv = _quality_csv(tmp_path / "q.csv", [
        ("internal_energy", time, [2e-10] + [-1.3] * 11),
        ("hourglass_energy", time, [0.0] + [0.9] * 11),
        ("total_energy", time, [2e-10] + [w * 1.1 for w in reference_work[1:]]),
        ("external_work", time, reference_work),
        ("energy_ratio", time, [1.0, 14.6, 330.9, 79.8, 1.2, 1.1, 1.1, 1.1, 1.1, 1.1,
                                1.1, 1.1]),
    ])
    derived = compute_quality(str(csv))
    assert "quality_hourglass_ratio" not in derived      # not a 1e11 % fail
    assert "quality_hourglass_ok" not in derived
    assert derived["quality_internal_energy_max"][2] == pytest.approx(2e-10)
    assert derived["quality_energy_ratio_from"][2] == pytest.approx(5.0)  # first ref > 1 J
    assert derived["quality_energy_ratio_extreme"][2] == pytest.approx(1.1)
    assert derived["quality_energy_spikes"][2] == 0.0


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
