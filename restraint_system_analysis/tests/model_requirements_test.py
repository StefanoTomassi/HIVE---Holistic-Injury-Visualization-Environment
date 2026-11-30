"""Model output fixes, occupant age from *PARAMETER and belt anchor detection."""

import numpy as np

from restraint_system_analysis import model_requirements, seatbelt
from restraint_system_analysis.hbm_model import parse_age


def test_coarse_nodout_gives_the_nodout_fix():
    status = {"sample_periods_ms": {"nodout": 1.0, "secforc": None},
              "criteria": {"HIC15": 900.0, "NIC_max": 10.0}, "derived": {},
              "statuses": []}
    fixes = model_requirements.fixes(status)
    assert fixes[0].keyword == "*DATABASE_NODOUT"
    assert "0.1 ms" in fixes[0].change and "1 ms" in fixes[0].change
    assert "HIC15" in fixes[0].needed_for


def test_missing_outputs_named_in_statuses():
    status = {"statuses": [
        {"name": "Femur axial force", "region": "LOWER", "available": False,
         "missing_reason": "no femur load cell: add *DATABASE_CROSS_SECTION at "
                           "mid-femur L/R and *DATABASE_SECFORC"},
        {"name": "Neck ligament strain", "region": "NECK", "available": False,
         "missing_reason": "needs the d3plot of the run (ligament strain)"},
        {"name": "HIC15", "region": "HEAD", "available": True, "missing_reason": ""},
    ]}
    keywords = [fix.keyword for fix in model_requirements.fixes(status)]
    assert keywords == ["*DATABASE_CROSS_SECTION", "*DATABASE_SECFORC",
                        "*DATABASE_BINARY_D3PLOT"]


def test_valid_run_needs_no_fix():
    status = {"sample_periods_ms": {"nodout": 0.1, "secforc": 0.1},
              "criteria": {"HIC15": 900.0}, "statuses": []}
    assert model_requirements.fixes(status) == []


def test_age_parameter():
    assert parse_age(["$#   prmr1      val1", "R AGE            50."]) == 50.0
    assert parse_age(["R AGE            70.0"]) == 70.0
    assert parse_age(["R HEIGHT         1.75"]) is None


def test_anchor_classification():
    # chain: retractor element 1 - 2 - 3 ends at a transition next to the fabric;
    # element 4 joins element 5 by coincident nodes; element 5 ends at the anchor.
    ends = [(1, 10), (3, 30), (4, 40), (5, 50), (5, 51)]
    coords = {10: np.array([0.0, 0, 0]), 30: np.array([100.0, 0, 0]),
              40: np.array([200.0, 0, 0]), 50: np.array([200.5, 0, 0]),
              51: np.array([300.0, 0, 0]), 99: np.array([110.0, 0, 0])}
    anchors = seatbelt.classify_anchors(ends, coords, {99}, {1})
    assert anchors == {"Anchor (element 5)": 5}


def test_free_belt_ends():
    system = seatbelt.BeltSystem(elements={1: (7, (10, 11)), 2: (7, (11, 12))})
    assert seatbelt.free_belt_ends(system) == [(1, 10), (2, 12)]


def test_fixed_anchors_from_dictionary():
    anchors = seatbelt.belt_anchor_elements(
        seatbelt.BeltSystem(), [], {"anchors": {"lap": {"id": 9, "label": "Lap anchor"}}})
    assert anchors == {"Lap anchor": 9}
