"""Comparison of simulations: verdicts, tolerance, several runs, short names."""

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
    assert {r.verdict for r in c.compare_values(A, A)} <= {c.SIMILAR, c.INFO}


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


def _cells(rows, key):
    return next(r for r in rows if r.item.key == key).cells


def test_many_gives_the_verdicts_of_each_pair():
    b, d = dict(A, HIC15=700.0, Nij=0.9), dict(A, HIC15=1500.0)
    rows = c.compare_many([c.Run("a", A), c.Run("b", b), c.Run("d", d)])
    for index, other in ((1, b), (2, d)):
        for pair in c.compare_values(A, other):
            cell = _cells(rows, pair.item.key)[index]
            assert (cell.a, cell.b, cell.verdict) == (pair.a, pair.b, pair.verdict)
    assert [x.verdict for x in _cells(rows, "HIC15")] == [c.REFERENCE, c.BETTER, c.WORSE]


def test_many_with_another_reference():
    runs = [c.Run("a", A), c.Run("b", dict(A, HIC15=700.0))]
    cells = _cells(c.compare_many(runs, 1), "HIC15")
    assert [(x.b, x.verdict) for x in cells] == [(1000.0, c.WORSE), (700.0, c.REFERENCE)]


def test_many_keeps_values_that_only_one_run_has():
    runs = [c.Run("a", {"BrIC": 0.5}), c.Run("b", {"BrIC": 0.5}),
            c.Run("d", {"BrIC": 0.5, "HIC15": 100.0, "airbag_X_peak_volume": 60.0})]
    rows = c.compare_many(runs)
    assert [x.b for x in _cells(rows, "HIC15")] == [None, None, 100.0]
    assert _cells(rows, "HIC15")[2].verdict == c.NOT_COMPARABLE
    assert _cells(rows, "airbag_X_peak_volume")[2].b == 60.0


def test_many_with_an_invalid_value():
    runs = [c.Run("a", A), c.Run("b", A, {"HIC15": "saved too rarely"}), c.Run("d", A)]
    cells = _cells(c.compare_many(runs), "HIC15")
    assert [x.verdict for x in cells] == [c.REFERENCE, c.NOT_COMPARABLE, c.SIMILAR]
    assert cells[1].note == "not valid in b: saved too rarely"
    cells = _cells(c.compare_many(runs, 1), "HIC15")      # the reference itself
    assert {x.verdict for x in cells} == {c.NOT_COMPARABLE}
    assert cells[1].note == "not valid in b: saved too rarely"


def test_many_uses_one_neck_method_for_nij():
    cell_1 = {"Nij": 0.3, "Nij_method_measured": 1.0, "Nij_calculated": 2.0,
              "neck_tension_max": 1.9}
    cell_2 = dict(cell_1, Nij=0.2, Nij_calculated=1.0)
    motion = {"Nij": 1.5, "Nij_method_measured": 0.0, "neck_tension_max": 4.0}
    runs = [c.Run("a", cell_1), c.Run("b", cell_2)]
    assert [x.b for x in _cells(c.compare_many(runs), "Nij")] == [0.3, 0.2]
    rows = c.compare_many(runs + [c.Run("d", motion)])
    assert [x.b for x in _cells(rows, "Nij")] == [2.0, 1.0, 1.5]
    assert [x.verdict for x in _cells(rows, "neck_tension_max")] == [
        c.REFERENCE, c.SIMILAR, c.NOT_COMPARABLE]


def test_many_with_different_occupant_ages():
    old = {"occupant_age": 65.0, "thorax_risk_AIS3+_65YO": 0.6}
    young = {"occupant_age": 50.0, "thorax_risk_AIS3+_50YO": 0.4}
    cells = _cells(c.compare_many([c.Run("a", young), c.Run("b", old)]),
                   "thorax_risk_AIS3+_50YO")
    assert [(x.b, x.verdict) for x in cells] == [(40.0, c.REFERENCE),
                                                 (60.0, c.NOT_COMPARABLE)]
    assert "a: 50, b: 65 years" in cells[1].note


def test_main_values():
    items = {i.key: i.main for i in c.catalogue(50, ["DAB"])}
    assert items["HIC15"] and items["thorax_risk_AIS3+_50YO"]
    assert items["airbag_DAB_peak_contact_force"] and items["quality_hourglass_ratio"]
    assert not items["HIC15_risk_AIS3+"] and not items["airbag_DAB_peak_volume"]


def test_region_verdict():
    runs = [c.Run("a", A), c.Run("b", dict(A, HIC15=500.0, BrIC=0.9)), c.Run("c", A),
            c.Run("d", dict(A, HIC15=500.0))]
    runs[0].values, runs[2].values = dict(A, BrIC=0.5), dict(A, BrIC=0.5)
    rows = c.compare_many(runs)
    assert [c.region_verdict(rows, i, c.HEAD) for i in range(4)] == [
        c.NOT_COMPARABLE, c.MIXED, c.SIMILAR, c.BETTER]
    assert c.region_verdict(rows, 1, c.SPINE) == c.NOT_COMPARABLE


def test_region_verdict_without_main_values():
    """Other values of the region are used only when no main one can be compared."""
    key = next(i.key for i in c.catalogue(50, []) if i.region == c.SPINE and not i.main
               and i.kind == c.LOWER_IS_BETTER)
    runs = [c.Run("a", {key: 1.0}), c.Run("b", {key: 2.0})]
    rows = c.compare_many(runs)
    assert c.region_verdict(rows, 1, c.SPINE) == c.WORSE
    assert [r.item.key for r in c.region_basis(rows, 1, c.SPINE)] == [key]
    runs = [c.Run("a", {key: 1.0, "lumbar_peak_force": 1.0}),
            c.Run("b", {key: 2.0, "lumbar_peak_force": 0.5})]
    assert c.region_verdict(c.compare_many(runs), 1, c.SPINE) == c.BETTER


def test_short_names():
    assert c.short_names(["2026-12-02_crash_DV70_LL4_damp", "2026-12-01_crash_DV50_LL4"]) == [
        "DV70_damp", "DV50"]
    assert c.short_names(["2026-12-02_crash_DV70"]) == ["crash_DV70"]
    assert c.short_names(["2026-12-02_a", "2026-12-02_a_b"]) == ["a", "a_b"]  # one left empty
    assert c.short_names(["2026-12-02_a", "2026-12-01_a"]) == ["2026-12-02_a", "2026-12-01_a"]
