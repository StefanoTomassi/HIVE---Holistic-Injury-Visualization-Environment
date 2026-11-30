"""Load limiters and pretensioner firing from keywords; energy spike screening."""

import numpy as np
import pytest

from restraint_system_analysis import belt_hardware as bh
from restraint_system_analysis.context import IdOffsets, ResolvedInclude
from restraint_system_analysis.quality import spike_indices

# Generic cockpit layout: parameters in one file, belt hardware in another.
PARAMS = """*KEYWORD
*PARAMETER
R BELTLL1         6.
R BELTLL2         9.
R FTRIGG        210.
*PARAMETER_EXPRESSION
R BELTLSC BELTLL2/BELTLL1
*END
"""
BELT = """*KEYWORD
*PART
Belt - Shoulder Force limiter
   1011800   1011800   1011800
*PART
Belt - Outer slack
   1011900   1011900   1011900
*MAT_SPRING_GENERAL_NONLINEAR_TITLE
Load limiter
   1011800   1000049   1000048        0.        0.        0.
*MAT_SPRING_INELASTIC_TITLE
Lap belt slack
   1011900   1000050        0.      -1.0
*DEFINE_CURVE_TITLE
Shoulder force limiter loading
   1000049         0        1.&BELTLL1          0.        0.
                -10.                  0.
                  0.                  0.
                10.6                 0.5
                18.7                 0.8
                 25.                  1.
                500.&BELTLSC
*DEFINE_CURVE_TITLE
Lap belt slack
   1000050         0       0.8        1.        0.        0.
                  0.                  0.
                 4.8                  1.
                 8.8                 20.
*ELEMENT_DISCRETE
 1039402 1011900 1062319 1022281                      1.       0              0.
 1039404 1011800 1075471 1074932                      1.       0              0.
*ELEMENT_SEATBELT_PRETENSIONER
   1000001         4   1000003   1000004
   1000002        0.   1000016
*ELEMENT_SEATBELT_SENSOR
   1000003         3         0
&FTRIGG
   1000004         3         0
      1000.
*END
"""


def _files(tmp_path):
    a, b = tmp_path / "params.key", tmp_path / "belt.key"
    a.write_text(PARAMS)
    b.write_text(BELT)
    return [ResolvedInclude(a, IdOffsets(), 0), ResolvedInclude(b, IdOffsets(), 1)]


def test_parameters_and_expressions():
    blocks = [("*PARAMETER", ["R BELTLL1         6.", "R BELTLL2         9."]),
              ("*PARAMETER_EXPRESSION", ["R BELTLSC BELTLL2/BELTLL1"])]
    params = bh.read_parameters(blocks)
    assert params["BELTLSC"] == pytest.approx(1.5)


def test_limiter_and_firing_from_keywords(tmp_path):
    hardware = bh.read_belt_hardware(_files(tmp_path))
    assert hardware.firing_time == pytest.approx(210.0)
    assert [lim.element for lim in hardware.limiters] == [1039404]   # slack spring skipped
    limiter = hardware.limiters[0]
    assert limiter.knee() == pytest.approx((25.0, 6.0))
    assert limiter.top_level == pytest.approx(9.0)


def test_dictionary_overrides_limiters(tmp_path):
    hardware = bh.read_belt_hardware(_files(tmp_path), {"limiters": {"Slack": 1039402}})
    assert [lim.label for lim in hardware.limiters] == ["Slack"]


def test_non_time_sensor_gives_no_firing_time(tmp_path):
    files = _files(tmp_path)
    text = BELT.replace("   1000004         3         0\n      1000.",
                        "   1000004         1         0\n   1000100         1")
    files[1].path.write_text(text)
    assert bh.read_belt_hardware(files).firing_time is None


def test_limiter_metrics_reached_and_not_reached():
    limiter = bh.Limiter("L", "discrete", 1, np.array([0.0, 10.0, 25.0, 500.0]),
                         np.array([0.0, 3.0, 6.0, 9.0]))
    time = np.arange(0.0, 100.0, 1.0)
    payout = np.clip(time - 20.0, 0, 40.0)          # 0.. 40 mm
    force = np.interp(payout, limiter.deflection, limiter.force)
    out = bh.limiter_metrics(limiter, time, force, payout)
    assert out["level"][1] == pytest.approx(6.0)
    assert out["reached"][1] == 1.0
    assert out["onset"][1] == pytest.approx(45.0)
    short = np.clip(time - 20.0, 0, 17.0)
    out = bh.limiter_metrics(limiter, time, np.interp(short, limiter.deflection,
                                                      limiter.force), short)
    assert out["reached"][1] == 0.0
    assert "onset" not in out
    assert out["payout"][1] == pytest.approx(17.0)


def test_curve_without_knee_is_not_a_limiter():
    stiff = bh.Limiter("R", "retractor", 1, np.array([0.0, 1.0]), np.array([0.01, 100.0]))
    assert stiff.knee() is None


def test_one_sample_spike_found_but_not_a_ramp():
    values = np.full(40, 1.0e5)
    values[20] = 9.9e8
    values[19] = 2.0e5                     # a smaller neighbour is not a spike
    assert list(spike_indices(values)) == [20]
    ramp = np.linspace(1.0e5, 5.0e5, 40)
    assert spike_indices(ramp).size == 0
