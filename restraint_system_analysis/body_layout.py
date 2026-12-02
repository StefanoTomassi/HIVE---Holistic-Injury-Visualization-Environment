"""Simplified bone outlines of the run's human body model, for the chart sketches.

The sketches explain where the plotted quantities are in the body. They are drawn
from the model itself (``*ELEMENT_SHELL`` / ``*ELEMENT_SOLID`` / ``*ELEMENT_BEAM``
and ``*NODE`` cards), so they show the occupant's posture at the start of the run
and need no outside artwork. Coordinates are those of the keyword files: an
``*INCLUDE_TRANSFORM`` that places the body in the car is not applied, the page
only needs the shape. Which parts are drawn is set in the dictionary block
``body_sketches`` (regular expressions on the part names).
"""

import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from restraint_system_analysis.context import HbmModel
from restraint_system_analysis.include_resolver import iter_keyword_blocks

BODY_LAYOUT_JSON = "restraint_body_layout.json"
#: Longest triangle side kept in an outline [mm]: above the mesh size of the
#: bones, below the gaps that give them their shape. Drawing choice only.
OUTLINE_EDGE_MM = 12.0
#: The knee sketch shows the bones up to this distance from the knee [mm].
KNEE_RADIUS_MM = 75.0
#: ``*ELEMENT_SHELL`` options that add a second card per element.
_SECOND_CARD = ("THICKNESS", "BETA", "MCID", "OFFSET")


def _ids(line: str, first: int, count: int) -> List[int]:
    out = []
    for i in range(first, first + count):
        text = line[8 * i:8 * i + 8].strip()
        if text:
            out.append(int(text))
    return out


def part_nodes(model: HbmModel, parts: Set[int]) -> Dict[int, Set[int]]:
    """``{part: node ids}`` of shell and solid parts, offsets applied."""
    found: Dict[int, Set[int]] = {}
    for include in model.files:
        offsets = include.offsets
        for keyword, lines in iter_keyword_blocks(
                include.path, lambda k: k.startswith(("*ELEMENT_SHELL", "*ELEMENT_SOLID"))):
            solid = keyword.startswith("*ELEMENT_SOLID")
            # solids: element and part on one card, the nodes on the next one,
            # or everything on one card (old format)
            split = solid and bool(lines) and len(lines[0].split()) <= 2
            step = 2 if split or any(o in keyword for o in _SECOND_CARD) else 1
            for i in range(0, len(lines) - step + 1, step):
                try:
                    part = int(lines[i][8:16]) + offsets.part
                    if part not in parts:
                        continue
                    nodes = (_ids(lines[i + 1], 0, 8) if split
                             else _ids(lines[i], 2, 8 if solid else 4))
                except ValueError:
                    continue
                found.setdefault(part, set()).update(n + offsets.node for n in nodes if n)
    return found


def outline(points: np.ndarray, max_edge: float = OUTLINE_EDGE_MM) -> List[List[float]]:
    """The outer contour of a 2D point cloud that follows its hollows: the border
    of the Delaunay triangles whose sides are all shorter than ``max_edge``.
    Only the largest closed contour is returned; [] when there is none."""
    from scipy.spatial import Delaunay, QhullError

    points = np.unique(np.round(np.asarray(points, dtype=float)), axis=0)   # 1 mm grid
    if len(points) < 4:
        return []
    try:
        triangles = Delaunay(points).simplices
    except QhullError:          # all points on one line
        return []
    corners = points[triangles]
    sides = np.linalg.norm(corners - np.roll(corners, -1, axis=1), axis=2)
    count: Dict[Tuple[int, int], int] = {}
    for a, b, c in triangles[sides.max(axis=1) <= max_edge]:
        for i, j in ((a, b), (b, c), (c, a)):
            edge = (int(min(i, j)), int(max(i, j)))
            count[edge] = count.get(edge, 0) + 1
    links: Dict[int, List[int]] = {}
    for (i, j), n in count.items():
        if n == 1:
            links.setdefault(i, []).append(j)
            links.setdefault(j, []).append(i)
    best, best_area = [], 0.0
    while links:
        start = next(iter(links))
        loop, here = [start], start
        while links.get(here):
            after = links[here].pop()
            links[after].remove(here)
            if after == start:
                break
            loop.append(after)
            here = after
        links = {k: v for k, v in links.items() if v}
        xy = points[loop]
        area = 0.5 * abs(float(np.dot(xy[:, 0], np.roll(xy[:, 1], 1))
                               - np.dot(xy[:, 1], np.roll(xy[:, 0], 1))))
        if area > best_area:
            best, best_area = xy.tolist(), area
    return best


def _beam_centres(model: HbmModel, beams: Sequence[int]) -> Dict[int, Tuple[int, int]]:
    wanted, found = set(beams), {}
    for include in model.files:
        offsets = include.offsets
        for _keyword, lines in iter_keyword_blocks(
                include.path, lambda k: k.startswith("*ELEMENT_BEAM")):
            for line in lines:
                try:
                    eid, a, b = (int(line[i:i + 8]) for i in (0, 16, 24))
                except ValueError:
                    continue
                if eid + offsets.element in wanted:
                    found[eid + offsets.element] = (a + offsets.node, b + offsets.node)
    return found


def build_body_layout(model: HbmModel, dictionary: Mapping[str, object],
                      knee_strands: Sequence = ()) -> dict:
    """Spine (side view) and knee (side and front view) geometry; {} without parts.

    ``forward`` is +1 / -1: the x direction the body faces in these coordinates
    (the knees lie in front of the spine)."""
    from restraint_system_analysis.seatbelt import read_node_coordinates

    spec = dict(dictionary.get("body_sketches", {}))
    levels: Dict[str, Set[int]] = {}                    # vertebra -> parts
    for pattern in spec.get("vertebrae", []):
        for name, part in model.parts.items():
            match = re.search(pattern, name)
            if match:
                levels.setdefault(match.group(1), set()).add(part)
    bones: Dict[Tuple[str, str], Set[int]] = {}         # (bone, side) -> parts
    for pattern in spec.get("knee_bones", []):
        for name, part in model.parts.items():
            match = re.search(pattern, name)
            if match:
                bones.setdefault((match.group(1), match.group(2)), set()).add(part)
    discs: List[Tuple[str, int]] = []                   # (label, beam)
    for beam_set, labels in dict(dictionary.get("beam_set_labels", {})).items():
        discs += list(zip(labels, model.beam_sets.get(beam_set, [])))
    beam_nodes = _beam_centres(model, [beam for _label, beam in discs])

    wanted = set().union(*levels.values(), *bones.values()) if levels or bones else set()
    nodes = part_nodes(model, wanted)
    ids = set().union(*nodes.values()) if nodes else set()
    ids |= {n for pair in beam_nodes.values() for n in pair}
    ids |= {n for strand in knee_strands for n in strand.nodes}
    coords = read_node_coordinates(model.files, sorted(ids))

    def cloud(parts: Set[int]) -> np.ndarray:
        found = [coords[n] for p in parts for n in nodes.get(p, ()) if n in coords]
        return np.array(found) if found else np.empty((0, 3))

    def rounded(values) -> List[float]:
        return [round(float(v), 1) for v in values]

    vertebrae = []
    for level, parts in levels.items():
        points = cloud(parts)
        contour = outline(points[:, [0, 2]]) if len(points) else []
        if contour:
            vertebrae.append({"level": level, "outline": [rounded(p) for p in contour]})
    layout: dict = {}
    if vertebrae:
        layout["spine"] = {"vertebrae": vertebrae, "discs": [
            {"label": label, "xz": rounded(np.mean([coords[n] for n in beam_nodes[beam]],
                                                   axis=0)[[0, 2]])}
            for label, beam in discs
            if beam in beam_nodes and all(n in coords for n in beam_nodes[beam])]}

    knees: Dict[str, dict] = {}
    for side in sorted({s.side for s in knee_strands}):
        strands = [s for s in knee_strands if s.side == side
                   and all(n in coords for n in s.nodes)]
        if not strands:
            continue
        centre = np.mean([coords[n] for s in strands for n in s.nodes], axis=0)
        drawn = []
        for (bone, bone_side), parts in bones.items():
            points = cloud(parts) if bone_side == side else np.empty((0, 3))
            if len(points):
                points = points[np.linalg.norm(points - centre, axis=1) <= KNEE_RADIUS_MM]
            if len(points):
                drawn.append({"bone": bone,
                              "side": [rounded(p) for p in outline(points[:, [0, 2]])],
                              "front": [rounded(p) for p in outline(points[:, [1, 2]])]})
        knees[side] = {"centre": rounded(centre), "bones": drawn, "strands": [
            {"ligament": s.ligament, "ends": [rounded(coords[n]) for n in s.nodes]}
            for s in strands]}
    if knees:
        layout["knee"] = knees
    if vertebrae and knees:
        spine_x = np.mean([p[0] for v in vertebrae for p in v["outline"]])
        knee_x = np.mean([k["centre"][0] for k in knees.values()])
        layout["forward"] = 1 if knee_x > spine_x else -1
    return layout


def write_body_layout(layout: dict, output_dir: Path) -> Optional[Path]:
    """The layout as JSON next to the other results; None when there is nothing."""
    import json

    if not layout:
        return None
    path = Path(output_dir) / BODY_LAYOUT_JSON
    path.write_text(json.dumps(layout), encoding="utf-8")
    return path
