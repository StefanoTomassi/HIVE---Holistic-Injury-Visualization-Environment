"""Bone outlines for the chart sketches, from the keywords."""

from pathlib import Path

import numpy as np

from restraint_system_analysis import body_layout as body
from restraint_system_analysis.context import HbmModel, IdOffsets, ResolvedInclude
from restraint_system_analysis.knee_ligaments import Strand


def test_outline_follows_the_hollow() -> None:
    # an L of points 5 mm apart: the convex hull would fill the missing corner
    points = [(x, y) for x in range(0, 101, 5) for y in range(0, 101, 5) if x <= 30 or y <= 30]
    xy = np.array(body.outline(points))
    area = 0.5 * abs(np.dot(xy[:, 0], np.roll(xy[:, 1], 1)) - np.dot(xy[:, 1], np.roll(xy[:, 0], 1)))
    assert 5000 < area < 5300          # L: 100*30 + 70*30 = 5100; convex hull: 7550
    assert body.outline([(0, 0), (1, 1)]) == []
    assert body.outline([(0, 0), (5, 0), (10, 0), (15, 0)]) == []


def _grid(first: int, x0: float, z0: float):
    """4 x 4 nodes, 8 mm apart in x-z, and the 9 quads between them."""
    nodes = {first + 4 * i + j: (x0 + 8 * i, 0.0, z0 + 8 * j) for i in range(4) for j in range(4)}
    quads = [(first + 4 * i + j, first + 4 * i + j + 1, first + 4 * i + j + 5, first + 4 * i + j + 4)
             for i in range(3) for j in range(3)]
    return nodes, quads


def test_layout_from_keywords(tmp_path: Path) -> None:
    vertebra, quads = _grid(1, 0.0, 400.0)
    femur, bone_quads = _grid(101, 400.0, 0.0)
    ends = {201: (404.0, 0.0, 4.0), 202: (404.0, 0.0, 20.0)}
    text = "*KEYWORD\n*NODE\n" + "".join(
        f"{n:8d}{x:16.3f}{y:16.3f}{z:16.3f}\n" for n, (x, y, z) in {**vertebra, **femur, **ends}.items())
    text += "*ELEMENT_SHELL_THICKNESS\n" + "".join(
        f"{i:8d}{11:8d}" + "".join(f"{n:8d}" for n in q) + "\n" + f"{1.0:16.1f}" * 4 + "\n"
        for i, q in enumerate(quads, 1))
    text += "*ELEMENT_SOLID\n" + "".join(           # two-card format, degenerate solids
        f"{i:8d}{12:8d}\n" + "".join(f"{n:8d}" for n in q + q) + "\n"
        for i, q in enumerate(bone_quads, 50))
    text += "*ELEMENT_BEAM\n" + f"{90:8d}{13:8d}{1:8d}{2:8d}\n*END\n"
    path = tmp_path / "body.k"
    path.write_text(text, encoding="latin-1")
    model = HbmModel(
        parts={"TX-Spine-T1-Cortical-M": 1011, "LX-Bone-Femur-distal-x-Cortical-L": 1012},
        beam_sets={"discs": [1090]},
        files=[ResolvedInclude(path, IdOffsets(node=1000, element=1000, part=1000), 0)])
    dictionary = {"beam_set_labels": {"discs": ["T1-T2"]}, "body_sketches": {
        "vertebrae": [r"^TX-Spine-(T\d+)-"], "knee_bones": [r"^LX-Bone-(Femur)-.*-(L|R)$"]}}
    strand = Strand("ACL-L", "ACL", "L", 1, 16.0, (1201, 1202))
    layout = body.build_body_layout(model, dictionary, [strand])
    assert [v["level"] for v in layout["spine"]["vertebrae"]] == ["T1"]
    assert layout["spine"]["discs"] == [{"label": "T1-T2", "xz": [0.0, 404.0]}]
    assert layout["knee"]["L"]["bones"][0]["bone"] == "Femur"
    assert len(layout["knee"]["L"]["bones"][0]["side"]) >= 4
    assert layout["knee"]["L"]["strands"] == [
        {"ligament": "ACL", "ends": [[404.0, 0.0, 4.0], [404.0, 0.0, 20.0]]}]
    assert layout["forward"] == 1                   # the knee lies at +x of the spine
    assert body.write_body_layout(layout, tmp_path).is_file()


def test_nothing_to_draw(tmp_path: Path) -> None:
    assert body.build_body_layout(HbmModel(), {}) == {}
    assert body.write_body_layout({}, tmp_path) is None
