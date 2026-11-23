"""Tests for the seatbelt part of the restraint analysis."""

from pathlib import Path

import numpy as np
import pytest

from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude
from restraint_system_analysis.hbm_criteria import BELT
from restraint_system_analysis.seatbelt import (
    BeltSystem,
    build_seatbelt,
    build_seatbelt_commands,
    cumulative_limiter_energy,
    read_belt_system,
    retractor_metrics,
)

# Retractor -> 1D chain (101, 102, 103) -> D-ring between 102 and 103 -> 2D webbing (201).
BELT_KEY = """*KEYWORD
*ELEMENT_SEATBELT
     101     500      11      12       0              0.
     102     500      12      13       0              0.
     103     500      13      14       0              0.
     201     510      14      15       0              0.      16      17
*ELEMENT_SEATBELT_SLIPRING
       301       102       103      0.02        13                0.02
*ELEMENT_SEATBELT_RETRACTOR
       401        11       101         0         0
      11.2                   1         1       15.
*ELEMENT_SEATBELT_PRETENSIONER
       501         4       601
*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID
100       Seatbelt to Occupant
       510        20         2         2
*END
"""

DICTIONARY = {
    "belt_elements": {"shoulder": {"id": 103, "label": "Shoulder"},
                      "webbing": {"id": 101, "label": "Webbing"}},
    "sliprings": {"dring": {"id": 301, "label": "D-ring"}},
    "retractors": {"retractor": {"id": 401, "label": "Retractor"}},
    "contacts": {"occupant": {"title": "Seatbelt to Occupant", "label": "Belt to occupant",
                              "webbing_parts": [510]}},
}


def _files(tmp_path: Path, offset: int = 0):
    path = tmp_path / "belt.k"
    path.write_text(BELT_KEY, encoding="latin-1")
    offsets = IdOffsets(offset, offset, offset, 0, 0, 0, 0)
    return [ResolvedInclude(path=path, offsets=offsets, depth=0)]


def test_belt_elements_slipring_and_retractor_are_read(tmp_path: Path) -> None:
    system = read_belt_system(_files(tmp_path))
    assert set(system.one_d) == {101, 102, 103}
    assert system.two_d[201] == (510, (14, 15, 16, 17))
    assert system.sliprings[301] == {"elements": (102, 103), "node": 13}
    assert system.retractors[401] == {"node": 11, "element": 101}
    assert 501 in system.pretensioners


def test_include_offsets_are_applied(tmp_path: Path) -> None:
    system = read_belt_system(_files(tmp_path, offset=1000))
    assert set(system.one_d) == {1101, 1102, 1103}
    assert system.one_d[1101] == (1500, (1011, 1012))
    assert system.sliprings[1301]["node"] == 1013


def test_commands_keep_supervisor_channels_in_region_belt() -> None:
    items = build_seatbelt_commands({"dring": 1}, {"retractor": 2}, {"shoulder": 3})
    names = [v.name for v in items]
    assert names == ["shoulder_belt_force", "shoulder_belt_length", "dring_ring_slip",
                     "retractor_retractor_pull_out", "retractor_retractor_force"]
    assert all(v.part_of == BELT and "_" not in v.part_of for v in items)
    assert all("[J]" not in v.y_label for v in items)


def test_build_seatbelt_without_sbtout_reports_it(tmp_path: Path) -> None:
    model = HbmModel(files=_files(tmp_path))
    bundle = build_seatbelt(model, DICTIONARY, has_sbtout=False)
    reasons = {s.name: s.missing_reason for s in bundle.statuses if not s.available}
    assert "SBTOUT" in reasons["Belt forces / retractor"].upper()
    # the contact force still works without sbtout
    assert any(o["type"] == "CONTACT" and o["id"] == ["100m"] for o in bundle.objects)


def test_build_seatbelt_with_sbtout(tmp_path: Path) -> None:
    model = HbmModel(files=_files(tmp_path))
    bundle = build_seatbelt(model, DICTIONARY, has_sbtout=True)
    types = {(o["type"], o["name"]) for o in bundle.objects}
    assert ("SEAT_BELT", "shoulder") in types and ("RETRACTOR", "retractor") in types
    assert {c["name"] for c in bundle.criteria} == {"shoulder_peak_belt_force",
                                                    "webbing_peak_belt_force"}


def test_retractor_metrics_on_synthetic_curves() -> None:
    time = np.arange(0.0, 100.0, 1.0)
    pull = np.where(time < 5, 0.0, np.maximum(-60.0, -(time - 5) * 4.0))   # pull-in to -60 mm by 20 ms
    pull = np.where(time > 60, -60.0 + (time - 60) * 0.5, pull)            # payout 0.5 mm/ms from 60 ms
    force = np.clip(time * 0.1, 0, 5.0)                                     # plateau 5 kN from 50 ms
    out = retractor_metrics(time, force, pull)
    assert out["pretensioner_firing_time"][1] == pytest.approx(6.0)
    assert out["pretensioner_pull_in"][1] == pytest.approx(60.0)
    assert out["load_limiter_level"][1] == pytest.approx(5.0)
    assert out["load_limiter_onset"][1] == pytest.approx(48.0)
    payout = out["payout_after_pretensioning"][1]
    assert payout == pytest.approx(19.5)
    # limiter energy = plateau force x payout = 5 kN x 19.5 mm
    assert out["limiter_energy"][1] == pytest.approx(5.0 * 19.5, rel=1e-3)
    assert cumulative_limiter_energy(time, force, pull)[-1] == pytest.approx(out["limiter_energy"][1])


def test_peak_belt_force_anywhere_without_binout(tmp_path: Path) -> None:
    from restraint_system_analysis.seatbelt import peak_belt_force_anywhere
    assert peak_belt_force_anywhere(tmp_path) == {}


def test_belt_system_hardware_node_from_node_set() -> None:
    system = BeltSystem(sliprings={7: {"elements": (1, 2), "node": -9}},
                        node_sets={9: [100, 101, 102]})
    assert system.hardware_node("slipring", 7) == 101
