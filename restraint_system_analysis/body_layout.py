"""Simplified outlines of the run's human body model and airbags, for the chart sketches.

The sketches explain where the plotted quantities are in the body. They are drawn
from the model itself (``*ELEMENT_SHELL`` / ``*ELEMENT_SOLID`` / ``*ELEMENT_BEAM``
and ``*NODE`` cards), so they show the occupant's posture at the start of the run
and need no outside artwork. Coordinates are where the model places the nodes at
the start (``*INCLUDE_TRANSFORM`` and ``*NODE_TRANSFORM`` applied, see
:mod:`~restraint_system_analysis.sketch_geometry`), so the occupant and the
airbags of the cockpit are drawn in one frame. Which parts are drawn is set in the
dictionary blocks ``body_sketches``, ``rib_groups`` and ``bone_strain_groups``;
the landmark nodes are those of the block ``nodes``; the load cells are the
cross sections that :mod:`~restraint_system_analysis.neck_loads` reads.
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
#: Longest triangle side of an airbag outline [mm]: airbag fabric elements are
#: larger than bone elements. Drawing choice only.
AIRBAG_EDGE_MM = 40.0
#: A part that reaches less than this past the body's midline [mm] is taken as
#: modelled on one side only, and mirrored in the front view. Drawing choice only.
MIDLINE_MM = 5.0
#: Landmark nodes drawn in the sketches (roles of the dictionary block ``nodes``).
POINT_ROLES = ("head_accel_global", "oc_left", "oc_right", "t1", "sternum_mid",
               "chest_spine_reference", "pelvis")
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
    """Geometry of the chart sketches; {} without parts.

    * ``spine`` (side view) and ``knee`` (side and front view);
    * ``head``, ``sternum``, and ``ribs`` / ``bones`` / ``airbags`` by name: outlines
      ``{"side": [[x, z], ...], "front": [[y, z], ...]}``;
    * ``ligaments``: centre of each neck ligament part; ``points``: landmark nodes;
    * ``load_cells``: centre and unit normal of each load cell plane;
    * ``forward``: +1 / -1, the x direction the body faces."""
    from restraint_system_analysis.sketch_geometry import read_global_coordinates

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

    groups = sketch_parts(model, dictionary)
    wanted = set().union(*levels.values(), *bones.values()) if levels or bones else set()
    wanted |= {p for parts in groups.values() for ps in parts.values() for p in ps}
    nodes = part_nodes(model, wanted)
    ids = set().union(*nodes.values()) if nodes else set()
    ids |= {n for pair in beam_nodes.values() for n in pair}
    ids |= {n for strand in knee_strands for n in strand.nodes}
    landmarks = {role: model.nodes[name]
                 for role, name in dict(dictionary.get("nodes", {})).items()
                 if role in POINT_ROLES and name in model.nodes}
    planes = _load_cell_planes(model)
    ids |= set(landmarks.values())
    ids |= {ref[1] for plane in planes.values() for ref in plane.values() if ref[0] == "node"}
    coords = read_global_coordinates(model.files, sorted(ids))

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

    oc = [coords[landmarks[k]] for k in ("oc_left", "oc_right")
          if k in landmarks and landmarks[k] in coords]
    middle = float(np.mean([p[1] for p in oc])) if len(oc) == 2 else None

    def views(parts: Sequence[int], edge: float = OUTLINE_EDGE_MM,
              mirror: bool = False) -> Optional[dict]:
        points = cloud(set(parts))
        if not len(points):
            return None
        flat = points[:, [1, 2]]
        if mirror and middle is not None and (
                min(flat[:, 0]) > middle - MIDLINE_MM or max(flat[:, 0]) < middle + MIDLINE_MM):
            # a part modelled on one side of the midline only (the VIVA+ head)
            flat = np.vstack([flat, np.c_[2 * middle - flat[:, 0], flat[:, 1]]])
        side, front = outline(points[:, [0, 2]], edge), outline(flat, edge)
        if not side:
            return None
        return {"side": [rounded(p) for p in side], "front": [rounded(p) for p in front]}

    for key in ("head", "sternum"):
        drawn = views(groups[key][key], mirror=True) if groups[key].get(key) else None
        if drawn:
            layout[key] = drawn
    for key, edge in (("ribs", OUTLINE_EDGE_MM), ("bones", OUTLINE_EDGE_MM),
                      ("airbags", AIRBAG_EDGE_MM)):
        drawn = {name: views(parts, edge) for name, parts in groups[key].items()}
        drawn = {name: d for name, d in drawn.items() if d}
        if drawn:
            layout[key] = drawn
    ligaments = {}
    for name, parts in groups["ligaments"].items():
        points = cloud(set(parts))
        if len(points):
            ligaments[name] = rounded(points.mean(axis=0))
    if ligaments:
        layout["ligaments"] = ligaments
    found = {role: rounded(coords[n]) for role, n in landmarks.items() if n in coords}
    if found:
        layout["points"] = found
    cells = {}
    for key, plane in planes.items():
        ends = [np.asarray(coords[ref[1]]) if ref[0] == "node" and ref[1] in coords
                else (np.asarray(ref[1], dtype=float) if ref[0] == "xyz" else None)
                for ref in (plane["centre"], plane["towards"])]
        if ends[0] is not None and ends[1] is not None and np.linalg.norm(ends[1] - ends[0]):
            normal = (ends[1] - ends[0]) / np.linalg.norm(ends[1] - ends[0])
            cells[key] = {"centre": rounded(ends[0]),
                          "normal": [round(float(v), 4) for v in normal]}
    if cells:
        layout["load_cells"] = cells
    forward = _forward(layout)
    if forward:
        layout["forward"] = forward
    return layout


def _forward(layout: dict) -> Optional[int]:
    """+1 / -1: the x direction the body faces (the knees, else the sternum, lie in
    front of the spine); None when neither can be told."""
    spine = layout.get("spine", {}).get("vertebrae")
    knees = layout.get("knee")
    if spine and knees:
        spine_x = np.mean([p[0] for v in spine for p in v["outline"]])
        knee_x = np.mean([k["centre"][0] for k in knees.values()])
        return 1 if knee_x > spine_x else -1
    points = layout.get("points", {})
    if "sternum_mid" in points and "chest_spine_reference" in points:
        return 1 if points["sternum_mid"][0] > points["chest_spine_reference"][0] else -1
    return None


#: Load cells drawn in the sketches: ``{name: section ID}``, the sections of
#: :mod:`~restraint_system_analysis.neck_loads` (the two upper-neck cuts share
#: one plane, so one is enough).
def _load_cell_ids() -> Dict[str, int]:
    from restraint_system_analysis import neck_loads

    out = {"upper_neck": neck_loads.NECK_SECTIONS[-1], "lumbar": neck_loads.LUMBAR_SECTION}
    out.update(neck_loads.FEMUR_SECTIONS)
    return out


def _load_cell_planes(model: HbmModel) -> Dict[str, dict]:
    from restraint_system_analysis.sketch_geometry import read_section_planes

    ids = _load_cell_ids()
    planes = read_section_planes(model.files, set(ids.values()))
    return {name: planes[sid] for name, sid in ids.items() if sid in planes}


def sketch_parts(model: HbmModel, dictionary: Mapping[str, object]
                 ) -> Dict[str, Dict[str, List[int]]]:
    """Parts of the extra sketches, by group: ``{group: {name: part IDs}}``.

    * ``head`` / ``sternum``: one entry each, the parts matching the dictionary's
      ``body_sketches`` patterns;
    * ``ribs``: the parts of ``rib_groups``; ``bones``: those of ``bone_strain_groups``
      (as the strain charts), each by its part name;
    * ``ligaments``: the neck ligament parts (``body_sketches.neck_ligaments``);
    * ``airbags``: the fabric parts of each airbag, by its short name."""
    spec = dict(dictionary.get("body_sketches", {}))

    def matching(key: str) -> List[int]:
        return [part for name, part in model.parts.items()
                if any(re.search(p, name) for p in spec.get(key, []))]

    groups: Dict[str, Dict[str, List[int]]] = {
        "head": {"head": matching("head_bones")},
        "sternum": {"sternum": matching("sternum")},
        "ligaments": {name: [part] for name, part in model.parts.items()
                      if any(re.search(p, name) for p in spec.get("neck_ligaments", []))},
    }
    ribs = dict(dictionary.get("rib_groups", {}))
    groups["ribs"] = {}
    for rib in ribs.get("ribs", []):
        for side in ribs.get("sides", []):
            name = str(ribs.get("pattern", "")).format(rib=rib, side=side)
            if name in model.parts:
                groups["ribs"][name] = [model.parts[name]]
    strain = dict(dictionary.get("bone_strain_groups", {}))
    groups["bones"] = {}
    for region in strain.values():
        if not isinstance(region, dict):
            continue
        for names in region.values():
            for pattern in names:
                for side in (strain.get("sides", []) if "{side}" in pattern else [""]):
                    name = pattern.format(side=side)
                    # a group of the HBM ID file (as the strain criteria), else a part
                    parts = model.part_groups.get(name) or (
                        [model.parts[name]] if name in model.parts else [])
                    if parts:
                        groups["bones"][name] = list(parts)
    groups["airbags"] = {}
    try:
        from restraint_system_analysis.airbag import short_name
        from restraint_system_analysis.sketch_geometry import read_airbag_parts

        for aid, (title, parts) in read_airbag_parts(model.files).items():
            groups["airbags"][short_name(title, f"Airbag {aid}")] = parts
    except OSError:
        pass
    return groups


def write_body_layout(layout: dict, output_dir: Path) -> Optional[Path]:
    """The layout as JSON next to the other results; None when there is nothing."""
    import json

    if not layout:
        return None
    path = Path(output_dir) / BODY_LAYOUT_JSON
    path.write_text(json.dumps(layout), encoding="utf-8")
    return path
