"""Knee ligament strain: springs from the keywords, strain from their elongation."""

from pathlib import Path

import numpy as np
import pytest

from restraint_system_analysis import knee_ligaments as knee
from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude
from restraint_system_analysis.hbm_model import load_hbm_dictionary

KEY = """*KEYWORD
*NODE
{nodes}*ELEMENT_DISCRETE
       1      11       1       2                      1.       0              0.
       2      12       1       3                      1.       0              0.
       3      21       4       5                      1.       0              0.
       4      22       4       5                      1.       0              0.
       5      99       1       5                      1.       0              0.
*END
"""


def _model(tmp_path: Path) -> HbmModel:
    points = {1: (0, 0, 0), 2: (50, 0, 0), 3: (0, 100, 0), 4: (0, 0, 10), 5: (0, 0, 30)}
    nodes = "".join(f"{n:8d}{x:16.3f}{y:16.3f}{z:16.3f}\n" for n, (x, y, z) in points.items())
    path = tmp_path / "knee.k"
    path.write_text(KEY.format(nodes=nodes), encoding="latin-1")
    parts = {"LX-Knee-Ligament-MCL1-L": 1011, "LX-Knee-Ligament-MCL2-L": 1012,
             "LX-Knee-Ligament-aACL-L": 1021, "LX-Knee-Ligament-pACL-L": 1022,
             "LX-Knee-Muscle-Quadriceps-Femoris-L": 1099}
    offsets = IdOffsets(node=1000, element=1000, part=1000)
    return HbmModel(parts=parts, files=[ResolvedInclude(path, offsets, 0)])


def test_strands_from_keywords(tmp_path: Path) -> None:
    strands = knee.find_strands(_model(tmp_path), load_hbm_dictionary())
    # offsets applied; the two ACL bundles share their end nodes and count once;
    # the quadriceps spring is no ligament
    assert [(s.name, s.ligament, s.side, s.element) for s in strands] == [
        ("MCL1-L", "MCL", "L", 1001), ("MCL2-L", "MCL", "L", 1002), ("aACL-L", "ACL", "L", 1003)]
    assert [s.length for s in strands] == pytest.approx([50.0, 100.0, 20.0])
    bundle = knee.build_knee_ligaments(strands)
    assert {o["type"] for o in bundle.objects} == {"DISCRETE"}
    assert len(bundle.visualizations) == 3


def test_strain_is_the_mean_of_the_strands_not_their_sum(tmp_path: Path, monkeypatch) -> None:
    from restraint_system_analysis import hbm
    from restraint_system_analysis.airbag import read_series_csv

    strands = knee.find_strands(_model(tmp_path), load_hbm_dictionary())
    time = np.array([0.0, 1.0, 2.0])
    series = {"knee-MCL1-L_displacement": (time, np.array([0.0, 5.0, 1.0])),     # 10 % of 50
              "knee-MCL2-L_displacement": (time, np.array([0.0, 2.0, 4.0]))}     # 2 %, 4 %
    monkeypatch.setattr(hbm, "csv_series", lambda _path: series)
    derived, status = knee.assess_knee_ligaments("x", strands, tmp_path)
    assert status.available
    assert derived["knee_strain_MCL_L"][2] == pytest.approx(6.0)
    assert derived["knee_strain_time_MCL_L"][2] == 1.0
    assert derived["knee_strand_strain_MCL_L"][2] == pytest.approx(10.0)
    assert derived["knee_elongation_MCL_L"][2] == pytest.approx(5.0)
    assert "knee_strain_ACL_L" not in derived                # no output for that spring
    assert list(read_series_csv(tmp_path / knee.KNEE_CSV)) == ["MCL|L"]


def test_missing_model_or_output_is_reported(tmp_path: Path) -> None:
    derived, status = knee.assess_knee_ligaments(None, [], tmp_path)
    assert derived == {} and not status.available
    strands = knee.find_strands(_model(tmp_path), load_hbm_dictionary())
    derived, status = knee.assess_knee_ligaments(None, strands, tmp_path)
    assert derived == {} and "*DATABASE_DEFORC" in status.missing_reason
