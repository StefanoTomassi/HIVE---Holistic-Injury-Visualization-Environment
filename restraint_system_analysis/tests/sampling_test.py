"""Output rate check: CFC filters need enough samples (SAE J211-1 sec. 9.2)."""

import json

import pytest

from restraint_system_analysis import compare as c
from restraint_system_analysis import sampling as s

VALUES = {"HIC15": 2400.0, "HIC15_risk_AIS3+": 0.3, "NIC_max": 20.0, "BrIC": 0.8,
          "pelvis_peak_resultant_acceleration": 60.0, "Nij": 1.5,
          "Nij_method_measured": 0.0, "neck_tension_max": 2.0}


def _status(nodout, secforc=None, **values):
    return {"criteria": {}, "derived": dict(VALUES, **values),
            s.STATUS_KEY: {"nodout": nodout, "secforc": secforc}}


def test_max_period_follows_j211():
    assert s.max_period_ms(1000) == pytest.approx(0.1)
    assert s.max_period_ms(600) == pytest.approx(1 / 6)
    assert s.max_period_ms(180) == pytest.approx(1 / 1.8)


def test_fine_output_is_valid():
    assert s.invalid_keys(_status(0.1, 0.1)) == {}
    assert s.invalid_keys(_status(0.1001, 0.10009)) == {}  # LS-DYNA output rounding


def test_coarse_nodout_invalidates_filtered_criteria_only():
    bad = s.invalid_keys(_status(1.0001))
    assert {"HIC15", "HIC15_risk_AIS3+", "NIC_max", "pelvis_peak_resultant_acceleration",
            "Nij", "neck_tension_max"} <= set(bad)
    assert "BrIC" not in bad and "Nij_method_measured" not in bad
    assert "SAE J211-1" in bad["HIC15"] and "every 1 ms" in bad["HIC15"]


def test_measured_nij_depends_on_secforc_not_nodout():
    status = _status(1.0, 0.1, Nij_method_measured=1.0, Nij_calculated=2.0)
    bad = s.invalid_keys(status)
    assert "Nij" not in bad and "neck_tension_max" not in bad
    assert "Nij_calculated" in bad


def test_unknown_periods_check_nothing():
    status = _status(1.0)
    del status[s.STATUS_KEY]
    assert s.problems(status) == []


def test_drop_and_rows():
    status = _status(1.0)
    kept = s.drop_invalid(status["derived"], status)
    assert "HIC15" not in kept and "BrIC" in kept
    rows = s.status_rows(status, "HEAD")
    assert [r["name"] for r in rows] == ["HIC15 and head acceleration"]


def test_ensure_checked_skips_missing_run(tmp_path):
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"simulation_dir": str(tmp_path / "gone")}), encoding="utf-8")
    s.ensure_checked(path)
    assert s.STATUS_KEY not in json.loads(path.read_text(encoding="utf-8"))


def test_compare_marks_invalid_values_not_comparable():
    a = _status(1.0)
    b = _status(0.1, 0.1, HIC15=11700.0)
    rows = c.compare_values(c.values_of(a), c.values_of(b),
                            invalid_a=s.invalid_keys(a, short=True),
                            invalid_b=s.invalid_keys(b, short=True))
    hic = next(r for r in rows if r.item.key == "HIC15")
    assert hic.verdict == c.NOT_COMPARABLE and hic.note.startswith("not valid in A")
    assert hic.b == 11700.0 and c.format_change(hic) == ""
