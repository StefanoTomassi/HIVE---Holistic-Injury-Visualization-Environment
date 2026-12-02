"""Tests of the analysis speed-ups: DAMAGE risks, one time-history reader,
the elout limit and the neck ligament strain from elout."""

from pathlib import Path

import numpy as np
import pytest

from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude
from restraint_system_analysis import dynasaur_speedups as speed
from restraint_system_analysis import neck_ligaments as nl


def test_damage_risks_from_one_value_follow_dynasaur() -> None:
    from dynasaur.calc.standard_functions import StandardFunction

    from restraint_system_analysis.hbm import damage_risk
    from restraint_system_analysis.reference_values import HEAD_DAMAGE_RISK

    for level, params in HEAD_DAMAGE_RISK.items():
        expected = StandardFunction.extended_ccdf_weibull(x=0.3, **params)
        assert damage_risk(0.3, level) == pytest.approx(expected)
    # higher AIS level -> lower risk for the same DAMAGE
    risks = [damage_risk(0.3, level) for level in HEAD_DAMAGE_RISK]
    assert risks == sorted(risks, reverse=True)


def test_head_bundle_has_one_damage_criterion() -> None:
    from restraint_system_analysis.hbm_criteria import build_head

    model = HbmModel(nodes={"head": 1, "local": 2})
    bundle = build_head(model, {"head_accel_global": "head", "head_cog_local": "local"})
    names = [item["name"] for item in bundle.criteria]
    assert names.count("DAMAGE") == 1
    assert not [n for n in names if n.startswith("DAMAGE_risk")]


def test_elout_needs_follow_the_criteria() -> None:
    objects = [{"type": "OBJECT", "name": "rib", "id": [5, 6]},
               {"type": "NODE", "name": "head", "id": [1]}]
    strain = [{"param": {"object_data": {"type": "OBJECT", "ID": "rib",
                                         "strain_stress": "Strain"}}}]
    assert speed.elout_needs(objects, strain) == ({5, 6}, False)
    # a stress criterion added later turns stresses back on
    stress = strain + [{"param": {"object_data": {"strain_stress": "Stress"}}}]
    assert speed.elout_needs(objects, stress) == ({5, 6}, True)


class _FakeBinout:
    def __init__(self, parts):
        self.parts = parts

    def read(self, _name, element_type, channel):
        return [np.asarray(self.parts[element_type])]


class _FakeElout:
    """Stands in for Dynasaur's EloutObject: records what is decoded."""

    def __init__(self, parts):
        self._binout = _FakeBinout(parts)
        self._name = "elout"
        self.decoded = []

    def _assign_stresses(self, elout_elem):
        self.decoded.append(("stress", elout_elem))

    def _assign_strains(self, elout_elem):
        self.decoded.append(("strain", elout_elem))


def test_limit_elout_skips_unused_types_and_stresses(monkeypatch) -> None:
    import dynasaur.data.ls_dyna as ls_dyna

    monkeypatch.setattr(ls_dyna, "EloutObject", _FakeElout)
    monkeypatch.setattr(speed, "_LIMIT", {"parts": None, "stress": True})
    speed.limit_elout({5}, need_stress=False)
    reader = _FakeElout({"shell": [5, 9], "solid": [7, 8]})
    for element_type in ("shell", "solid"):
        reader._assign_stresses(element_type)
        reader._assign_strains(element_type)
    assert reader.decoded == [("strain", "shell")]

    speed.limit_elout({5, 7}, need_stress=True)
    reader.decoded = []
    for element_type in ("shell", "solid"):
        reader._assign_stresses(element_type)
        reader._assign_strains(element_type)
    assert len(reader.decoded) == 4

    speed.limit_elout(None)
    reader.decoded = []
    reader._assign_strains("solid")
    assert reader.decoded == [("strain", "solid")]


def test_ligament_shell_elements_from_keywords(tmp_path: Path) -> None:
    key = tmp_path / "mesh.k"
    key.write_text(
        "*KEYWORD\n*ELEMENT_SHELL\n"
        "       1     100       1       2       3       4\n"
        "       2     200       1       2       3       4\n"
        "*ELEMENT_SHELL_THICKNESS\n"
        "       3     100       1       2       3       4\n"
        "     0.5     0.5     0.5     0.5\n*END\n", encoding="utf-8")
    model = HbmModel(files=[ResolvedInclude(key, IdOffsets(element=1000, part=10), 0)])
    elements = nl.ligament_shell_elements(model, {"lig": 110})
    assert elements == {1001: 110, 1003: 110}


class _FakeShellBinout:
    def __init__(self, ids, strain_xx):
        self.data = {"ids": ids, "time": np.array([0.0, 1.0, 2.0])}
        for c in ("eps_xx", "eps_yy", "eps_zz", "eps_xy", "eps_yz", "eps_zx"):
            self.data["lower_" + c] = strain_xx if c == "eps_xx" else np.zeros_like(strain_xx)

    def read(self, _db, _element, channel):
        return self.data[channel]


def test_ligament_strains_from_elout() -> None:
    ids = np.array([[11, 12, 13, 99]] * 3)
    strain = np.array([[0.0, 0.0, 0.0, 0.0],
                       [0.1, 0.2, 0.3, 5.0],
                       [0.05, 0.1, 0.4, 5.0]])
    binout = _FakeShellBinout(ids, strain)
    columns = {100: np.array([0, 1, 2])}
    result = nl.read_ligament_strains_elout(binout, columns, {"lig": 100})
    median, time, element = result["lig"]
    assert median == pytest.approx(0.2) and time == 1.0 and element == pytest.approx(0.4)
