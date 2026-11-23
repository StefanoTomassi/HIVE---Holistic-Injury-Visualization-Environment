"""Upper-neck loads: frames, inverse dynamics, section sums, Nij."""

import numpy as np
import pytest

from restraint_system_analysis import neck_loads as nl

N = 400
TIME = np.linspace(0.0, 40.0, N)  # ms


def _head_nodes(angle=None):
    """OC_L, OC_R and CoG positions; optional rotation about global y."""
    angle = np.zeros(N) if angle is None else angle
    oc_l = np.tile([0.0, 15.0, 0.0], (N, 1))
    oc_r = np.tile([0.0, -15.0, 0.0], (N, 1))
    cog0 = np.array([-20.0, 0.0, 50.0])  # forward (-x) and up of OC
    c, s = np.cos(angle), np.sin(angle)
    cog = np.stack([c * cog0[0] + s * cog0[2], np.zeros(N), -s * cog0[0] + c * cog0[2]], axis=1)
    return oc_l, oc_r, cog


HEAD = nl.MassProperties(4.0, np.array([-20.0, 0.0, 50.0]), np.diag([20e3, 22e3, 15e3]), 1)


def test_frames_start_level_and_follow_rotation():
    angle = np.linspace(0.0, 0.3, N)
    frames = nl.head_frames(*_head_nodes(angle))
    np.testing.assert_allclose(frames[0], nl.ANATOMICAL_AT_START, atol=1e-12)
    omega = nl.angular_velocity(frames, TIME)
    np.testing.assert_allclose(omega[5:-5, 1], 0.3 / 40.0, rtol=1e-6)  # about global +y
    np.testing.assert_allclose(omega[5:-5, [0, 2]], 0.0, atol=1e-9)


def test_head_at_rest_gives_weight_and_flexion():
    oc_l, oc_r, cog = _head_nodes()
    loads = nl.inverse_dynamics(TIME, oc_l, oc_r, cog, np.zeros((N, 3)), HEAD, gravity=True)
    weight = HEAD.mass * nl.G_MM_MS2  # kN
    np.testing.assert_allclose(loads.fz, -weight, rtol=1e-6)  # compression
    # CoG 20 mm in front of OC: the weight bends the neck forward (flexion)
    np.testing.assert_allclose(loads.my, weight * 20.0, rtol=1e-6)
    np.testing.assert_allclose(loads.fx, 0.0, atol=1e-12)


def test_sensor_rotation_fit_recovers_axes():
    rng = np.random.default_rng(1)
    omega = rng.normal(size=(200, 3))
    angle = 0.7
    q = np.array([[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0], [0, 0, 1]])
    fitted, residual = nl.fit_sensor_rotation(omega @ q.T, omega)
    np.testing.assert_allclose(fitted, q, atol=1e-9)
    assert residual < 1e-9


def test_sections_are_summed_and_moved_to_oc():
    frames = np.tile(nl.ANATOMICAL_AT_START, (N, 1, 1))
    force = np.zeros((N, 2, 3))
    force[:, 0, 2], force[:, 1, 2] = 0.3, 0.2  # +z (up) on the head
    moment = np.zeros((N, 2, 3))
    centroid = np.zeros((N, 2, 3))
    centroid[:, :, 0] = -10.0  # 10 mm forward of OC
    loads = nl.measured_loads(TIME, force, moment, centroid, np.zeros((N, 3)), frames)
    np.testing.assert_allclose(loads.fz, -0.5, atol=1e-9)
    # the neck pushes the head up 10 mm in front of OC, so the head presses down
    # on the neck in front of OC: flexion, as for a head CoG in front of OC
    np.testing.assert_allclose(loads.my, 5.0, atol=1e-9)


def test_nij_quadrants():
    loads = nl.NeckLoads("measured", TIME, np.zeros(N), np.full(N, 3.403), np.full(N, -67.5))
    values = nl.nij(loads)
    assert values["NTE"] == pytest.approx(3403 / 6806 + 67.5 / 135)
    assert values["Nij"] == pytest.approx(1.0)
    assert values["NCF"] == 0.0


def test_cfc_keeps_constant_and_smooths_noise():
    flat = np.full(500, 2.0)
    np.testing.assert_allclose(nl.cfc_filter(flat, 0.1), 2.0, rtol=1e-6)
    noisy = np.sin(np.linspace(0, 6, 500)) + 0.2 * np.random.default_rng(0).normal(size=500)
    assert np.std(np.diff(nl.cfc_filter(noisy, 0.1))) < np.std(np.diff(noisy))
