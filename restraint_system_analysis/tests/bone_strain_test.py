"""Tests of the VIVA+ cortical bone strain criteria and the femur fracture risk."""

import json
import math
from pathlib import Path

import pytest

from restraint_system_analysis.context import HbmModel
from restraint_system_analysis.hbm_criteria import LOWER, NECK, build_bone_strain
from restraint_system_analysis.reference_values import (
    FEMUR_FRACTURE_RISK_PS99,
    femur_fracture_risk,
)

DICTIONARY = json.loads((Path(__file__).parents[1] / "vivaplus_hbm_dictionary.json")
                        .read_text(encoding="utf-8"))


def _model() -> HbmModel:
    groups = {"LX-Bone-Femur-Cortical-Proximal-L": [11], "LX-Bone-Femur-Cortical-Shaft-L": [12],
              "PE-Pelvic-Ilium-Cortical-L": [21], "NE-Vertebra-C3-Cortical-M": [31]}
    return HbmModel(part_groups=groups)


def test_bone_criteria_only_for_parts_in_elout() -> None:
    bundle = build_bone_strain(_model(), DICTIONARY, elout_parts={11, 12, 99})
    names = {c["name"] for c in bundle.criteria}
    assert names == {"LX-Bone-Femur-Cortical-Proximal-L_99PS",
                     "LX-Bone-Femur-Cortical-Proximal-L_MPS",
                     "LX-Bone-Femur-Cortical-Shaft-L_99PS",
                     "LX-Bone-Femur-Cortical-Shaft-L_MPS"}
    # as in the VIVA+ post-processing: strain, mean of integration points, overall
    params = bundle.criteria[0]["function"]["param"]
    assert params["object_data"]["strain_stress"] == "Strain"
    assert params["integration_point"] == "Mean"
    # MPS over a group of parts: percentile 1.0 (one value for the whole group)
    mps = [c for c in bundle.criteria if c["name"].endswith("_MPS")][0]
    assert mps["function"]["name"] == "percentile"
    assert mps["function"]["param"]["percentile"] == 1.0
    missing = {s.name: s for s in bundle.statuses if not s.available}
    assert "elout" in missing["Pelvis bone strain"].missing_reason
    assert missing["Neck vertebra strain"].region == NECK
    assert all(o["type"] == "OBJECT" for o in bundle.objects)


def test_bone_criteria_without_elout_check() -> None:
    bundle = build_bone_strain(_model(), DICTIONARY, elout_parts=None)
    regions = {c["part_of"] for c in bundle.criteria}
    assert regions == {LOWER, NECK}


def test_femur_risk_is_the_schubert_weibull() -> None:
    for region, (shape, scale) in FEMUR_FRACTURE_RISK_PS99.items():
        # at the scale parameter a Weibull CDF is 1 - 1/e
        assert femur_fracture_risk(scale, region) == pytest.approx(1 - math.exp(-1))
        assert femur_fracture_risk(0.0, region) == 0.0
    assert femur_fracture_risk(0.01, "proximal") > femur_fracture_risk(0.01, "shaft")
