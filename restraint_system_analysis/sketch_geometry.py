"""Keyword readers for the chart sketches: airbag fabric, load cell planes, part sets.

Everything here is read from the run's keyword files (no simulation output), like
the bone outlines of :mod:`~restraint_system_analysis.body_layout`:

* the parts of each airbag (``*AIRBAG_..._ID``, its ``SID`` with ``SIDTYP`` = 1, a
  ``*SET_PART``), with the ``*NODE_TRANSFORM`` moves of the cockpit applied
  (``*DEFINE_TRANSFORMATION``: TRANSL, SCALE and ROTATE, ``&`` parameters resolved);
* the plane of a ``*DATABASE_CROSS_SECTION_PLANE`` load cell: its centre and normal.
  With RADIUS < 0 the centre (XCT) and the head of the normal (XCH) are node IDs
  (LS-DYNA Keyword Manual Vol. I, ``*DATABASE_CROSS_SECTION_PLANE``).
"""

import math
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from restraint_system_analysis.context import ResolvedInclude
from restraint_system_analysis.include_resolver import iter_keyword_blocks


def _fields(line: str, width: int = 10, count: int = 8) -> List[str]:
    return [line[i * width:(i + 1) * width].strip() for i in range(count)]


def _int(text: str) -> Optional[int]:
    try:
        return int(float(text))
    except ValueError:
        return None


def _float(text: str) -> Optional[float]:
    try:
        return float(text)
    except ValueError:
        return None


def read_part_sets(files: Sequence[ResolvedInclude], set_ids: Set[int]) -> Dict[int, List[int]]:
    """``{set ID: part IDs}`` of ``*SET_PART`` / ``*SET_PART_LIST`` cards (offsets applied)."""
    found: Dict[int, List[int]] = {}
    for include in files:
        offsets = include.offsets
        try:
            blocks = iter_keyword_blocks(
                include.path, lambda k: k.startswith("*SET_PART")
                and not k.startswith(("*SET_PART_ADD", "*SET_PART_TREE", "*SET_PART_GENERAL")))
            for keyword, lines in blocks:
                data = [line for line in lines if line.strip()]
                if keyword.endswith("_TITLE") and data:
                    data = data[1:]
                if not data:
                    continue
                sid = _int(_fields(data[0])[0])
                if sid is None or sid + offsets.set not in set_ids:
                    continue
                parts = [_int(f) for line in data[1:] for f in _fields(line) if f]
                found[sid + offsets.set] = [p + offsets.part for p in parts if p]
        except OSError:
            continue
    return found


def read_airbag_parts(files: Sequence[ResolvedInclude]) -> Dict[int, Tuple[str, List[int]]]:
    """``{airbag ID: (title, part IDs)}`` of the airbags defined by a part set."""
    bags: Dict[int, Tuple[str, int]] = {}
    for include in files:
        offsets = include.offsets
        try:
            for _keyword, lines in iter_keyword_blocks(
                    include.path, lambda k: k.startswith("*AIRBAG_") and k.endswith("_ID")):
                data = [line for line in lines if line.strip()]
                if len(data) < 2:
                    continue
                airbag_id = _int(data[0][:10])
                sid, sidtyp = (_int(f) for f in _fields(data[1], 10, 2))
                if airbag_id is not None and sid and sidtyp == 1:   # 1: part set
                    bags[airbag_id] = (data[0][10:].strip(), sid + offsets.set)
        except OSError:
            continue
    sets = read_part_sets(files, {sid for _title, sid in bags.values()})
    return {aid: (title, sets[sid]) for aid, (title, sid) in bags.items() if sid in sets}


def _transform(operations: Sequence[Tuple[str, List[float]]], xyz: np.ndarray) -> np.ndarray:
    """Apply ``*DEFINE_TRANSFORMATION`` operations in their order to rows of points."""
    out = np.array(xyz, dtype=float)
    for name, values in operations:
        if name == "TRANSL":
            out = out + np.array(values[:3])
        elif name == "SCALE":
            out = out * np.array(values[:3])
        elif name == "ROTATE":
            axis = np.array(values[:3])
            norm = np.linalg.norm(axis)
            if norm == 0:
                continue
            k = axis / norm
            point, angle = np.array(values[3:6]), math.radians(values[6])
            p = out - point
            # Rodrigues' rotation formula
            p = (p * math.cos(angle) + np.cross(k, p) * math.sin(angle)
                 + np.outer(p @ k, k) * (1 - math.cos(angle)))
            out = p + point
    return out


def node_transforms(files: Sequence[ResolvedInclude],
                    transforms: Optional[Dict[int, list]] = None
                    ) -> List[Tuple[Set[int], List[Tuple[str, List[float]]]]]:
    """``[(node IDs, operations)]`` of the ``*NODE_TRANSFORM`` cards, in file order.

    A transformation with a value that cannot be resolved (an unknown ``&``
    parameter) is left out."""
    transforms = _transformations(files) if transforms is None else transforms
    node_sets: Dict[int, Set[int]] = {}
    uses: List[Tuple[int, int]] = []                      # (transformation, node set)
    for include in files:
        off = include.offsets
        try:
            blocks = list(iter_keyword_blocks(
                include.path, lambda k: k.startswith(("*NODE_TRANSFORM", "*SET_NODE"))))
        except OSError:
            continue
        for keyword, lines in blocks:
            data = [line for line in lines if line.strip()]
            if keyword.startswith("*NODE_TRANSFORM"):
                for line in data:
                    tid, sid = (_int(f) for f in _fields(line, 10, 2))
                    if tid and sid:
                        uses.append((tid + off.define, sid + off.set))
            elif not keyword.startswith(("*SET_NODE_ADD", "*SET_NODE_GENERAL")):
                if keyword.endswith("_TITLE") and data:
                    data = data[1:]
                sid = _int(_fields(data[0])[0]) if data else None
                if sid is not None:
                    nodes = (_int(f) for line in data[1:] for f in _fields(line) if f)
                    node_sets[sid + off.set] = {n + off.node for n in nodes if n}
    return [(node_sets[sid], transforms[tid]) for tid, sid in uses
            if transforms.get(tid) and sid in node_sets]


def apply_node_transforms(coords: Mapping[int, np.ndarray],
                          transforms: Sequence[Tuple[Set[int], list]]) -> Dict[int, np.ndarray]:
    """The coordinates after the ``*NODE_TRANSFORM`` moves of the nodes they touch."""
    out = dict(coords)
    for nodes, operations in transforms:
        ids = [n for n in nodes if n in out]
        if ids:
            moved = _transform(operations, np.array([out[n] for n in ids]))
            out.update(zip(ids, moved))
    return out


def _transformations(files: Sequence[ResolvedInclude]) -> Dict[int, list]:
    """``{transformation ID: operations}`` of all ``*DEFINE_TRANSFORMATION`` cards."""
    from restraint_system_analysis.belt_hardware import _number, read_parameters

    blocks = []
    for include in files:
        try:
            blocks += [(k, lines, include) for k, lines in iter_keyword_blocks(
                include.path, lambda k: k.startswith(("*PARAMETER", "*DEFINE_TRANSFORMATION")))]
        except OSError:
            continue
    params = read_parameters([(k, lines) for k, lines, _i in blocks])
    out: Dict[int, list] = {}
    for keyword, lines, include in blocks:
        if not keyword.startswith("*DEFINE_TRANSFORMATION"):
            continue
        data = [line for line in lines if line.strip()]
        if keyword.endswith("_TITLE") and data:
            data = data[1:]
        tid = _int(data[0][:10]) if data else None
        operations: Optional[list] = []
        for line in data[1:]:
            values = [_number(f, params) if f else 0.0 for f in _fields(line[10:], 10, 7)]
            if None in values:
                operations = None
                break
            operations.append((line[:10].strip().upper(), values))
        if tid is not None and operations:
            out[tid + include.offsets.define] = operations
    return out


def include_transforms(files: Sequence[ResolvedInclude],
                       definitions: Optional[Dict[int, list]] = None) -> Dict[str, List[list]]:
    """``{file path: [operations, ...]}``: the ``*INCLUDE_TRANSFORM`` moves (TRANID)
    that place each file, its own first, then those of the files around it.

    ``files`` are in include order with their depth (as ``include_resolver`` lists
    them), so a file's parent is the last file one level up before it. The
    length factor FCTLEN is not applied (a sketch only needs the shape)."""
    definitions = _transformations(files) if definitions is None else definitions
    chains: Dict[str, List[list]] = {}
    parents: List[ResolvedInclude] = []
    own: Dict[str, Dict[str, int]] = {}                  # parent -> {child name: TRANID}
    for include in files:
        while parents and parents[-1].depth >= include.depth:
            parents.pop()
        parent = parents[-1] if parents else None
        chain: List[list] = []
        if parent is not None:
            tranid = own.get(str(parent.path), {}).get(include.path.name.lower())
            if tranid and tranid in definitions:
                chain.append(definitions[tranid])
            chain += chains.get(str(parent.path), [])
        chains[str(include.path)] = chain
        own[str(include.path)] = _transform_ids(include)
        parents.append(include)
    return chains


def _transform_ids(include: ResolvedInclude) -> Dict[str, int]:
    """``{included file name: TRANID}`` of a file's ``*INCLUDE_TRANSFORM`` cards
    (card 1: file name; card 5: TRANID; blank cards count)."""
    out: Dict[str, int] = {}
    try:
        for _keyword, lines in iter_keyword_blocks(
                include.path, lambda k: k.startswith("*INCLUDE_TRANSFORM")):
            if len(lines) >= 5:
                tranid = _int(lines[4][:10])
                name = lines[0].strip().strip('"').replace("\\", "/").rsplit("/", 1)[-1]
                if tranid:
                    out[name.lower()] = tranid + include.offsets.define
    except OSError:
        pass
    return out


def read_global_coordinates(files: Sequence[ResolvedInclude], node_ids: Sequence[int]
                            ) -> Dict[int, np.ndarray]:
    """Coordinates of ``node_ids`` where the model places them at the start: the
    ``*NODE`` cards with the ``*NODE_TRANSFORM`` moves, then the
    ``*INCLUDE_TRANSFORM`` moves of their file."""
    wanted = set(node_ids)
    raw: Dict[int, np.ndarray] = {}
    home: Dict[int, str] = {}
    for include in files:
        off = include.offsets.node
        try:
            for _keyword, lines in iter_keyword_blocks(include.path, lambda k: k == "*NODE"):
                for line in lines:
                    nid = _int(line[:8])
                    if nid is None or nid + off not in wanted:
                        continue
                    try:
                        raw[nid + off] = np.array(
                            [float(line[8:24]), float(line[24:40]), float(line[40:56])])
                    except ValueError:
                        continue
                    home[nid + off] = str(include.path)
        except OSError:
            continue
    definitions = _transformations(files)
    moved = apply_node_transforms(raw, node_transforms(files, definitions)) if raw else raw
    chains = include_transforms(files, definitions)
    out: Dict[int, np.ndarray] = {}
    by_file: Dict[str, List[int]] = {}
    for nid in moved:
        by_file.setdefault(home[nid], []).append(nid)
    for path, ids in by_file.items():
        xyz = np.array([moved[n] for n in ids])
        for operations in chains.get(path, []):
            xyz = _transform(operations, xyz)
        out.update(zip(ids, xyz))
    return out


def read_section_planes(files: Sequence[ResolvedInclude], section_ids: Set[int]
                        ) -> Dict[int, dict]:
    """``{section ID: {"title", "centre", "towards"}}`` of plane load cells.

    ``centre`` / ``towards`` are ``("node", id)`` when RADIUS < 0, else
    ``("xyz", [x, y, z])``. The section IDs are taken as written."""
    found: Dict[int, dict] = {}
    for include in files:
        try:
            for keyword, lines in iter_keyword_blocks(
                    include.path, lambda k: k.startswith("*DATABASE_CROSS_SECTION_PLANE")):
                data = [line for line in lines if line.strip()]
                titled = keyword.endswith("_ID")
                if len(data) < (2 if titled else 1):
                    continue
                sid = _int(data[0][:10]) if titled else None
                card = _fields(data[1] if titled else data[0], 10, 8)
                if sid is None or sid not in section_ids:
                    continue
                values = [_float(f) if f else 0.0 for f in card[1:8]]
                if None in values:
                    continue
                if values[6] < 0:                         # RADIUS < 0: XCT, XCH are nodes
                    centre = ("node", int(values[0]) + include.offsets.node)
                    towards = ("node", int(values[3]) + include.offsets.node)
                else:
                    centre, towards = ("xyz", values[0:3]), ("xyz", values[3:6])
                found[sid] = {"title": data[0][10:].strip(), "centre": centre,
                              "towards": towards}
        except OSError:
            continue
    return found
