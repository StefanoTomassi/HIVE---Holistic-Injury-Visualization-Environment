"""Keyword readers of the chart sketches: transforms, load cell planes, airbag parts."""

from pathlib import Path

import numpy as np

from restraint_system_analysis import body_layout as body
from restraint_system_analysis import sketch_geometry as geometry
from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude


def _node(nid: int, x: float, y: float, z: float) -> str:
    return f"{nid:8d}{x:16.3f}{y:16.3f}{z:16.3f}\n"


def test_transform_operations() -> None:
    point = np.array([[1.0, 0.0, 0.0]])
    turned = geometry._transform([("ROTATE", [0, 0, 1, 0, 0, 0, 90.0])], point)
    assert np.allclose(turned, [[0.0, 1.0, 0.0]])
    moved = geometry._transform([("SCALE", [2, 2, 2]), ("TRANSL", [0, 0, 5])], point)
    assert np.allclose(moved, [[2.0, 0.0, 5.0]])
    # a turn about a point that is not the origin
    about = geometry._transform([("ROTATE", [0, 0, 1, 1, 1, 0, 180.0])], point)
    assert np.allclose(about, [[1.0, 2.0, 0.0]])


def test_include_and_node_transforms(tmp_path: Path) -> None:
    """The occupant file is placed by *INCLUDE_TRANSFORM (180 deg about z, then 1 mm
    in x); the airbag nodes are moved by *NODE_TRANSFORM with a parameter."""
    body_file = tmp_path / "body.k"
    body_file.write_text("*KEYWORD\n*NODE\n" + _node(1, 10.0, 2.0, 3.0) + "*END\n",
                         encoding="latin-1")
    main = tmp_path / "main.k"
    main.write_text(
        "*KEYWORD\n*PARAMETER\nR DX             5.0\n"
        "*DEFINE_TRANSFORMATION_TITLE\nplace body\n         7\n"
        "ROTATE           0.0       0.0       1.0       0.0       0.0       0.0     180.0\n"
        "TRANSL           1.0       0.0       0.0\n"
        "*DEFINE_TRANSFORMATION\n         8\nTRANSL    &DX       0.0       0.0\n"
        "*INCLUDE_TRANSFORM\nbody.k\n       100\n\n\n         7\n"
        "*NODE\n" + _node(50, 0.0, 0.0, 0.0) + _node(51, 1.0, 0.0, 0.0)
        + "*SET_NODE_LIST\n        20\n        50\n"
        "*NODE_TRANSFORM\n         8        20\n*END\n", encoding="latin-1")
    files = [ResolvedInclude(main, IdOffsets(), 0),
             ResolvedInclude(body_file, IdOffsets(node=100), 1)]
    coords = geometry.read_global_coordinates(files, [101, 50, 51])
    assert np.allclose(coords[101], [-9.0, -2.0, 3.0])      # turned, then moved
    assert np.allclose(coords[50], [5.0, 0.0, 0.0])          # node set moved by &DX
    assert np.allclose(coords[51], [1.0, 0.0, 0.0])          # not in the set


def test_section_planes_and_airbag_parts(tmp_path: Path) -> None:
    path = tmp_path / "car.k"
    path.write_text(
        "*KEYWORD\n*DATABASE_CROSS_SECTION_PLANE_ID\n       900Neck load cell\n"
        "       901        11        0.        0.        12        0.        0.    -100.0\n"
        "\n*DATABASE_CROSS_SECTION_PLANE_ID\n       902Femur\n"
        "       903        1.        2.        3.        1.        2.        4.     50.0\n\n"
        "*AIRBAG_WANG_NEFSKE_ID\n      2001DAB - driver bag\n"
        "        30         1         0\n"
        "*AIRBAG_SIMPLE_AIRBAG_MODEL_ID\n      2002SEG - segment bag\n"
        "        31         0         0\n"
        "*SET_PART_LIST_TITLE\nbag parts\n        30\n        41        42\n*END\n",
        encoding="latin-1")
    files = [ResolvedInclude(path, IdOffsets(node=1000), 0)]
    planes = geometry.read_section_planes(files, {900, 902})
    assert planes[900]["centre"] == ("node", 1011) and planes[900]["towards"] == ("node", 1012)
    assert planes[902]["centre"] == ("xyz", [1.0, 2.0, 3.0])
    # the segment-set bag is left out: only part sets are drawn
    assert geometry.read_airbag_parts(files) == {2001: ("DAB - driver bag", [41, 42])}


def test_layout_has_points_and_load_cells(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "body.k"
    path.write_text(
        "*KEYWORD\n*NODE\n" + _node(1, 0.0, 0.0, 600.0) + _node(2, 0.0, 0.0, 620.0)
        + _node(3, 50.0, 0.0, 400.0) + _node(4, -60.0, 0.0, 380.0)
        + "*DATABASE_CROSS_SECTION_PLANE_ID\n    920010neck\n"
        "    920011         1        0.        0.         2        0.        0.    -100.0\n\n"
        "*END\n", encoding="latin-1")
    monkeypatch.setattr(body, "_load_cell_ids", lambda: {"upper_neck": 920010})
    model = HbmModel(nodes={"Sternum": 3, "T8": 4},
                     files=[ResolvedInclude(path, IdOffsets(), 0)])
    dictionary = {"nodes": {"sternum_mid": "Sternum", "chest_spine_reference": "T8"}}
    layout = body.build_body_layout(model, dictionary)
    assert layout["points"] == {"sternum_mid": [50.0, 0.0, 400.0],
                                "chest_spine_reference": [-60.0, 0.0, 380.0]}
    assert layout["load_cells"]["upper_neck"] == {"centre": [0.0, 0.0, 600.0],
                                                  "normal": [0.0, 0.0, 1.0]}
    assert layout["forward"] == 1                  # the sternum lies in front of T8
