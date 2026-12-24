"""The split of the occupant's kinetic energy between the parts of the car."""

import numpy as np
import pytest

from restraint_system_analysis import occupant_energy as oe
from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude
from restraint_system_analysis.hbm_criteria import LOADS, MOTION, VEHICLE_REFERENCE

MASS, SPEED, STOP = 80.0, 15.0, 100.0  # kg, m/s, ms
DICTIONARY = {"hbm_part_range": {"ids": [1, 999]}}
GROUPS = {"occupant_energy": {"groups": [
    {"label": "Seatbelt", "match": "belt"}, {"label": "Airbags", "match": r"\bDAB\b"}]}}


def _point_mass():
    """A mass at rest in a car pushed to SPEED; two constant forces (3 : 1) bring
    it to the car's speed in STOP ms, starting at 20 ms."""
    time = np.arange(0.0, 151.0)
    on = (time >= 20) & (time <= 20 + STOP)
    total = MASS * SPEED / STOP  # kN
    force = np.zeros((time.size, 3))
    force[on, 0] = total
    momentum = np.zeros((time.size, 3))
    momentum[:, 0] = MASS * SPEED * np.clip((time - 20) / STOP, 0, 1)
    return time, momentum, {"Seatbelt": 0.75 * force, "Airbags": 0.25 * force}


def test_two_known_forces_give_the_exact_split():
    time, momentum, forces = _point_mass()
    result = oe.balance(time, momentum, MASS, np.array([SPEED, 0, 0]), forces, 20.0)
    start = 0.5 * MASS * SPEED ** 2  # 9000 J
    assert result.start == pytest.approx(start)
    assert result.time[result.stop_index] == pytest.approx(STOP)
    assert result.taken["Seatbelt"][result.stop_index] == pytest.approx(0.75 * start)
    assert result.taken["Airbags"][result.stop_index] == pytest.approx(0.25 * start)
    assert result.unexplained == pytest.approx(0.0, abs=1e-6)


def test_missing_contact_raises_the_unexplained_share():
    time, momentum, forces = _point_mass()
    del forces["Airbags"]
    result = oe.balance(time, momentum, MASS, np.array([SPEED, 0, 0]), forces, 20.0)
    assert result.unexplained == pytest.approx(25.0)


def test_small_contacts_are_summed():
    result = oe.EnergyBalance(np.arange(2.0), np.array([100.0, 0.0]), {
        "Seatbelt": np.array([0.0, 99.5]), "Door": np.array([0.0, 0.3]),
        "Wheel": np.array([0.0, 0.2])})
    folded = oe.fold_small(result)
    assert set(folded.taken) == {"Seatbelt", oe.OTHER}
    assert folded.taken[oe.OTHER][-1] == pytest.approx(0.5)


def _files(tmp_path):
    """Human model (offset 1000, parts 1-999) and car (part 5000) with contacts."""
    human = tmp_path / "human.k"
    human.write_text(
        "*KEYWORD\n*SET_PART_LIST\n        10\n         1         2\n"
        "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n         7inside the body\n"
        "        10        10         2         2\n"
        "*CONTACT_TIED_NODES_TO_SURFACE_ID\n         8ligament to bone\n"
        "        10        10         4         2\n*END\n")
    car = tmp_path / "car.k"
    car.write_text(
        "*KEYWORD\n*SET_PART_LIST\n        20\n      5000\n"
        "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n         1Seatbelt to Occupant\n"
        "        20      1010         2         2\n"
        "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n         2Occupant to DAB\n"
        "      1010      5000         2         3\n"
        "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n         3belt to seat\n"
        "        20      5000         2         3\n"
        "*CONTACT_FORCE_TRANSDUCER_PENALTY_ID\n         4measures only\n"
        "      1010         0         2         0\n"
        "*SET_PART_LIST_TITLE\nfingers\n        30\n      1003\n"
        "*SET_PART_ADD_TITLE\nskin and fingers\n        31\n      1010        30\n"
        "*SET_PART_LIST_GENERATE\n        32\n      5000      5010\n"
        "*CONTACT_AUTOMATIC_SURFACE_TO_SURFACE_ID\n         5Occupant to DAB, added set\n"
        "        31        32         2         2\n*END\n")
    return [ResolvedInclude(car, IdOffsets(), 0),
            ResolvedInclude(human, IdOffsets(part=1000, set=1000), 1)]


def _model(tmp_path):
    return HbmModel(offsets=IdOffsets(part=1000, set=1000), files=_files(tmp_path))


def test_contacts_and_the_side_of_the_occupant(tmp_path):
    _bundle, contacts = oe.build_occupant_energy(_model(tmp_path), DICTIONARY)
    assert [(c.contact_id, c.side) for c in contacts] == [(1, "s"), (2, "m"), (5, "m")]
    groups = GROUPS["occupant_energy"]["groups"]
    assert [oe.group_of(c.title, groups) for c in contacts[:2]] == ["Seatbelt", "Airbags"]
    assert oe.group_of("Occupant to shelf", groups) == "Occupant to shelf"


def test_added_and_generated_part_sets(tmp_path):
    """*SET_PART_ADD of the occupant's skin set, *SET_PART_LIST_GENERATE of the car."""
    sets = oe.part_sets(_files(tmp_path))
    assert sets[31] == [(1001, 1001), (1002, 1002), (1003, 1003)]
    assert sets[32] == [(5000, 5010)]




def _assess(tmp_path, monkeypatch, leave_out=(), pushed=True):
    time, momentum, forces = _point_mass()
    series = {f"{oe.OBJECT}_{a}_momentum": (time, momentum[:, i]) for i, a in enumerate(oe.AXES)}
    for cid, label in ((1, "Seatbelt"), (2, "Airbags")):
        for i, axis in enumerate(oe.AXES):
            series[f"{oe.OBJECT}-{cid}_{axis}_force"] = (time, forces[label][:, i])
    loads = {k: v for k, v in series.items() if not any(text in k for text in leave_out)}
    place = np.where(time < 20, 0.0, np.clip(time - 20, 0, 40) ** 2 * SPEED / 80
                     + np.clip(time - 60, 0, None) * SPEED) if pushed else time * 0.0
    motion = {f"{VEHICLE_REFERENCE}_{a}_coordinate": (time, place if a == "x" else time * 0)
              for a in oe.AXES}
    monkeypatch.setattr("restraint_system_analysis.hbm.csv_series",
                        {"loads": loads, "motion": motion}.get)
    monkeypatch.setattr(oe, "occupant_mass", lambda *_a: MASS)
    model = _model(tmp_path)
    _bundle, contacts = oe.build_occupant_energy(model, DICTIONARY)
    return oe.assess_occupant_energy({LOADS: "loads", MOTION: "motion"}, tmp_path, model,
                                     DICTIONARY, GROUPS, contacts, tmp_path, 20.0)


def test_values_and_stored_curves(tmp_path, monkeypatch):
    values, status = _assess(tmp_path, monkeypatch)
    assert status.available
    assert values["occupant_energy_share[Seatbelt]"][2] == pytest.approx(75, abs=0.1)
    assert values["occupant_energy_stop_time"][2] == pytest.approx(STOP)
    stored = oe.read_energy_csv(tmp_path)
    assert set(stored.taken) == {"Seatbelt", "Airbags"}
    assert stored.start == pytest.approx(0.5 * MASS * SPEED ** 2, rel=1e-3)


def test_missing_outputs_are_named(tmp_path, monkeypatch):
    _values, status = _assess(tmp_path, monkeypatch, leave_out=("momentum",))
    assert not status.available and "DATABASE_MATSUM" in status.missing_reason
    _values, status = _assess(tmp_path, monkeypatch, leave_out=("force",))
    assert not status.available and "DATABASE_RCFORC" in status.missing_reason
    _values, status = _assess(tmp_path, monkeypatch, pushed=False)
    assert not status.available and "no crash" in status.missing_reason


def test_no_split_when_too_much_is_unexplained(tmp_path, monkeypatch):
    values, status = _assess(tmp_path, monkeypatch, leave_out=(f"{oe.OBJECT}-2_",))
    assert not status.available and "Occupant to DAB" in status.missing_reason
    assert values["occupant_energy_unexplained"][2] == pytest.approx(25, abs=0.2)
    assert not any("share" in key for key in values)
    assert oe.read_energy_csv(tmp_path) is None


def test_page_text_and_charts(tmp_path, monkeypatch):
    from GUI.layout.pages import energy_view

    raw, status = _assess(tmp_path, monkeypatch)
    values = {name: value for name, (_r, _u, value) in raw.items()}
    stored = {"statuses": [vars(status)]}
    text = str(energy_view.sentence(values, stored))
    assert "Seatbelt took the most: 75 %" in text and "54 km/h" in text
    figure = energy_view.stack_figure(str(tmp_path), energy_view.PERCENT)
    assert [trace.name for trace in figure.data][0] == oe.LEFT
    assert sum(trace.y[0] for trace in figure.data) == pytest.approx(100)
    assert len(energy_view.window_figure(values).data) == 2
    assert energy_view.stack_figure(None, energy_view.KJ).data == ()
    assert "Analyse again" in str(energy_view.sentence({}, {}))
    run = {"values": values, "status": stored, "id": "s1"}
    assert energy_view.compare_row([run, dict(run, values={})], "x") is not None
    assert energy_view.compare_row([dict(run, values={})], "x") is None
