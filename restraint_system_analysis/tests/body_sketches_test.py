"""Sketches of the head, neck, chest, pelvis, bone and airbag charts."""

import json
from pathlib import Path

import pytest

dash = pytest.importorskip("dash")


@pytest.fixture(scope="module")
def sketches():
    dash.Dash(__name__, use_pages=True, pages_folder="")   # register_page needs an app
    from GUI.layout.pages import body_sketches, restraint_page  # noqa: F401
    return body_sketches


def _square(x: float, z: float, size: float = 20.0) -> list:
    return [[x, z], [x + size, z], [x + size, z + size], [x, z + size]]


LAYOUT = {
    "forward": 1,
    "head": {"side": _square(0, 600, 150), "front": _square(-75, 600, 150)},
    "spine": {"vertebrae": [{"level": "C3", "outline": _square(-20, 560)},
                            {"level": "T1", "outline": _square(-30, 500)},
                            {"level": "T8", "outline": _square(-40, 350)}], "discs": []},
    "points": {"head_accel_global": [50, 0, 680], "t1": [-20, 0, 510],
               "sternum_mid": [60, 0, 380], "chest_spine_reference": [-30, 0, 360],
               "pelvis": [0, 0, 10], "oc_left": [10, 15, 610], "oc_right": [10, -15, 610]},
    "load_cells": {"upper_neck": {"centre": [0, 0, 600], "normal": [0, 0, 1]}},
    "ribs": {"TX-Ribcage-R1-Cortical-L": {"side": _square(0, 400), "front": _square(10, 400)},
             "TX-Ribcage-R1-Cortical-R": {"side": _square(0, 400), "front": _square(-30, 400)}},
    "bones": {"LX-Bone-Femur-Cortical-Shaft-L": {"side": _square(100, 50, 200),
                                                 "front": _square(80, 50)},
              "PE-Pelvic-Ilium-Cortical-L": {"side": _square(0, 0, 60), "front": _square(30, 0)}},
    "airbags": {"DAB": {"side": _square(300, 350, 60), "front": _square(-30, 350, 60)}},
}


@pytest.fixture
def store(tmp_path: Path) -> dict:
    (tmp_path / "restraint_body_layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
    return {"output_dir": str(tmp_path)}


def _figure(*traces: dict) -> dict:
    return {"data": list(traces), "layout": {}}


def _line(name: str, color: str = "#123456") -> dict:
    return {"type": "scatter", "name": name, "line": {"color": color}}


def test_nothing_without_layout_or_lines(sketches, tmp_path: Path) -> None:
    empty = {"output_dir": str(tmp_path)}
    for build in sketches.BUILDERS.values():
        assert build(empty, _figure(_line("x"))) is None
        assert build(None, None) is None


def test_marks_in_the_line_colours(sketches, store: dict) -> None:
    import base64

    def svg(div) -> str:
        return base64.b64decode(div.children[0].src.split(",", 1)[1]).decode()

    head = sketches.head_sketch(store, _figure(_line("Head (CFC 1000 filtered)", "#aa0000")))
    assert "#aa0000" in svg(head)
    axes = sketches.head_sketch(store, _figure(_line("Head roll (tilting)", "#0000aa"),
                                               _line("Head yaw (turning)", "#00aa00")))
    assert "roll axis" in svg(axes) and "#00aa00" in svg(axes)
    loads = sketches.neck_loads_sketch(store, _figure(_line("Axial force, measured [N]"),
                                                      _line("Bending moment, measured [Nm]")))
    assert "load cell" in svg(loads)
    nic = sketches.neck_points_sketch(store, _figure(_line("NIC", "#cc00cc")))
    assert svg(nic).count("#cc00cc") >= 3                    # arrow and two dots
    chest = sketches.chest_deflection_sketch(store, _figure(_line("Chest", "#0a0a0a")))
    assert "mid-sternum" in svg(chest)
    ribs = sketches.ribs_sketch(store, _figure(
        {"type": "bar", "name": "left ribs", "x": ["Rib 1"], "y": [0.02],
         "marker": {"color": "#636efa"}}))
    assert "#636efa" in svg(ribs)
    assert sketches.pelvis_sketch(store, _figure(_line("Pelvis"))) is not None
    bones = sketches.bones_sketch(store, _figure(
        {"type": "bar", "name": "99th", "x": ["Femur shaft L"], "y": [0.5],
         "marker": {"color": "#5f6b76"}}))
    assert "Left side" in svg(bones)
    bag = sketches.airbag_sketch(store, _figure(_line("DAB", "#0072b2")))
    assert "#0072b2" in svg(bag)


def test_neutral_figure(sketches) -> None:
    figure = sketches.neutral_figure(_figure(_line("a", "#111111"), {"type": "bar", "name": "b"}))
    colors = [c for _n, c, _t in sketches.trace_colors(figure)]
    assert colors == [sketches.NEUTRAL_MARK, sketches.NEUTRAL_MARK]
