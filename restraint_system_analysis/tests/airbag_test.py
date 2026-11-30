"""Airbag module: unit system, names, contact matching and the series CSV."""

import numpy as np

from restraint_system_analysis import airbag


def test_unit_system_from_atmospheric_pressure():
    assert airbag.unit_system(1.013e-4) == "mm-ms-kg"   # GPa
    assert airbag.unit_system(0.1013) == "mm-s-t"       # MPa
    assert airbag.unit_system(101325.0) == "m-s-kg"     # Pa
    assert airbag.unit_system(0.0) is None


def test_conversion_to_kpa():
    kpa = airbag.UNIT_SYSTEMS["mm-ms-kg"][0]
    assert abs(1.013e-4 * kpa - 101.3) < 1e-6


def test_short_name():
    assert airbag.short_name("DAB - AIRBAG_WANG_NEFSKE_JETTING", "x") == "DAB"
    assert airbag.short_name("", "Airbag 7") == "Airbag 7"


def test_airbags_and_contacts_from_keywords(tmp_path):
    from restraint_system_analysis.context import IdOffsets, ResolvedInclude

    key = tmp_path / "bags.key"
    key.write_text("*KEYWORD\n*AIRBAG_WANG_NEFSKE_ID\n"
                   "   1001001DAB - AIRBAG_WANG_NEFSKE_JETTING\n"
                   "   1000059         1\n"
                   "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n"
                   "       120Occupant to DAB\n"
                   "   1000058   1000056\n*END\n")
    bundle, objects = airbag.build_airbag([ResolvedInclude(key, IdOffsets(), 0)])
    assert objects == {"DAB": "bag-DAB"}
    ids = {o["name"]: o["id"] for o in bundle.objects}
    assert ids == {"bag-DAB": [1001001], "occ-DAB": ["120m"]}


def test_match_contacts_by_title():
    titles = ["Seatbelt to Occupant", "Occupant to DAB", "DAB Self Contact",
              "DAB TO Steering Wheel", "Occupant to SAB", "Occupant to IC"]
    found = airbag.match_contacts(["DAB", "SAB", "IC"], titles)
    assert found == {"DAB": "Occupant to DAB", "SAB": "Occupant to SAB",
                     "IC": "Occupant to IC"}
    # the dictionary override wins
    assert airbag.match_contacts(["DAB"], titles, {"DAB": "My contact"}) == {
        "DAB": "My contact"}


def test_series_csv_round_trip(tmp_path):
    path = tmp_path / "series.csv"
    airbag.write_series_csv({"a": (np.array([0.0, 1.0]), np.array([2.0, 3.0])),
                             "b": (np.array([0.0, 0.5, 1.0]), np.array([1.0, 1.0, 1.0]))},
                            path)
    back = airbag.read_series_csv(path)
    assert list(back) == ["a", "b"]
    assert np.allclose(back["b"][0], [0.0, 0.5, 1.0])
    assert airbag.read_series_csv(tmp_path / "missing.csv") == {}
