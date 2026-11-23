"""Comparison of two simulations: verdicts, tolerance, summary."""

from restraint_system_analysis import compare as c

A = {"HIC15": 1000.0, "HIC15_risk_AIS3+": 0.40, "chest_deflection_max": 40.0,
     "Nij": 0.5, "quality_hourglass_ok": 1.0, "shoulder_belt_peak_force": 6.0}


def _row(rows, key):
    return next(r for r in rows if r.item.key == key)


def test_lower_is_better_and_risk_points():
    b = dict(A, HIC15=700.0, **{"HIC15_risk_AIS3+": 0.20}, chest_deflection_max=50.0)
    rows = c.compare_values(A, b)
    assert _row(rows, "HIC15").verdict == c.BETTER
    risk = _row(rows, "HIC15_risk_AIS3+")
    assert risk.verdict == c.BETTER and c.format_change(risk) == "-20 pts"
    assert _row(rows, "chest_deflection_max").verdict == c.WORSE


def test_similar_band():
    b = dict(A, HIC15=1030.0, **{"HIC15_risk_AIS3+": 0.415})
    rows = c.compare_values(A, b)
    assert _row(rows, "HIC15").verdict == c.SIMILAR  # 3 %
    assert _row(rows, "HIC15_risk_AIS3+").verdict == c.SIMILAR  # 1.5 pts


def test_missing_and_descriptive_values():
    b = {k: v for k, v in A.items() if k != "Nij"}
    rows = c.compare_values(A, b)
    assert _row(rows, "Nij").verdict == c.NOT_COMPARABLE
    assert c.format_value(_row(rows, "Nij").b, _row(rows, "Nij").item) == "n/a"
    assert _row(rows, "shoulder_belt_peak_force").verdict == c.INFO


def test_pass_fail():
    rows = c.compare_values(A, dict(A, quality_hourglass_ok=0.0))
    assert _row(rows, "quality_hourglass_ok").verdict == c.WORSE


def test_same_run_is_similar_everywhere():
    rows = c.compare_values(A, A)
    verdicts = c.region_verdicts(rows)
    assert set(verdicts.values()) <= {c.SIMILAR, c.INFO}
    assert c.summary_sentence(verdicts) == "A and B give similar results."


def test_summary_sentence():
    b = dict(A, HIC15=500.0, **{"HIC15_risk_AIS3+": 0.1}, Nij=0.9)
    verdicts = c.region_verdicts(c.compare_values(A, b))
    assert verdicts[c.HEAD] == c.BETTER and verdicts[c.NECK] == c.WORSE
    assert c.summary_sentence(verdicts).startswith("B is better in head; worse in neck")


def test_suffix_lookup():
    assert c.lookup({"HEAD_HIC15": 3.0}, "HIC15") == 3.0
    assert c.lookup({"HIC15": 1.0}, "HIC") is None


def test_measured_and_calculated_neck_loads_are_not_mixed():
    a = {"Nij": 1.5, "Nij_method_measured": 0.0, "neck_tension_max": 4.0}
    b = {"Nij": 0.3, "Nij_method_measured": 1.0, "Nij_calculated": 2.0,
         "neck_tension_max": 1.9}
    rows = c.compare_values(a, b)
    nij = _row(rows, "Nij")
    assert (nij.a, nij.b, nij.verdict) == (1.5, 2.0, c.WORSE) and nij.note
    assert _row(rows, "neck_tension_max").verdict == c.NOT_COMPARABLE
