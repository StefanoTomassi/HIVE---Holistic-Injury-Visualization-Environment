"""Where each keyword block of a keyword file is, so a file is scanned once.

Every part of the restraint analysis (belts, airbags, knee ligaments, sketches,
settings, ...) looks for a few keywords in the model. Streaming every file for
each of them read the whole model about twenty times, ~0.5 GB each time for a
settled VIVA+ run (its ``*INITIAL_STRESS`` file alone is 400 MB and holds
nothing any reader wants).

Here one fast byte scan per file records the keyword lines and where each
block's data lies; readers then read only the blocks they want. The index and
the ``*NODE`` coordinates of a file are kept in memory while the file is
unchanged (same size and modification time).
"""

import mmap
from collections import OrderedDict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

ENCODING = "latin-1"
#: Files kept in memory (indexes are small; node tables of a VIVA+ model ~20 MB).
_MAX_FILES = 64

Block = Tuple[str, int, int]   # (keyword in upper case, data start, data end)
_indexes: "OrderedDict[tuple, List[Block]]" = OrderedDict()
_nodes: "OrderedDict[tuple, Tuple[np.ndarray, np.ndarray]]" = OrderedDict()


def _key(path: Path) -> tuple:
    stat = path.stat()
    return str(path.resolve()).lower(), stat.st_size, stat.st_mtime_ns


def _remember(cache: OrderedDict, key: tuple, value):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _MAX_FILES:
        cache.popitem(last=False)
    return value


def _scan(path: Path) -> List[Block]:
    """Keyword lines are the lines that start with ``*``."""
    size = path.stat().st_size
    if size == 0:
        return []
    starts: List[int] = []
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0,
                                              access=mmap.ACCESS_READ) as data:
        if data[:1] == b"*":
            starts.append(0)
        position = data.find(b"\n*")
        while position >= 0:
            starts.append(position + 1)
            position = data.find(b"\n*", position + 1)
        blocks: List[Block] = []
        for index, start in enumerate(starts):
            line_end = data.find(b"\n", start)
            line_end = size if line_end < 0 else line_end
            keyword = data[start:line_end].decode(ENCODING).strip().upper()
            data_start = min(line_end + 1, size)
            data_end = starts[index + 1] if index + 1 < len(starts) else size
            blocks.append((keyword, data_start, max(data_start, data_end)))
    return blocks


def blocks(path) -> List[Block]:
    """``[(keyword, data start, data end)]`` of every keyword block of ``path``."""
    path = Path(path)
    key = _key(path)
    if key in _indexes:
        _indexes.move_to_end(key)
        return _indexes[key]
    return _remember(_indexes, key, _scan(path))


def keywords(path) -> List[str]:
    return [keyword for keyword, _start, _end in blocks(path)]


def _lines(raw: bytes) -> List[str]:
    """Lines of a block, as reading the file in text mode gives them."""
    if not raw:
        return []
    text = raw.decode(ENCODING)
    if text.endswith("\n"):
        text = text[:-1]
    return [line.rstrip("\r") for line in text.split("\n")]


def read_blocks(path, wanted) -> Iterable[Tuple[str, List[str]]]:
    """``(keyword, data lines without $ comments)`` of the blocks ``wanted`` accepts."""
    path = Path(path)
    chosen = [b for b in blocks(path) if wanted(b[0])]
    if not chosen:
        return
    with path.open("rb") as handle:
        for keyword, start, end in chosen:
            handle.seek(start)
            yield keyword, [line for line in _lines(handle.read(end - start))
                            if not line.startswith("$")]


def _int(text: str) -> Optional[int]:
    text = text.strip()
    try:
        return int(float(text)) if text else None
    except ValueError:
        return None


def node_table(path) -> Tuple[np.ndarray, np.ndarray]:
    """``(sorted node IDs, coordinates)`` of the ``*NODE`` cards of ``path``
    (IDs as written, without include offsets; a later card of the same node wins)."""
    path = Path(path)
    key = _key(path)
    if key in _nodes:
        _nodes.move_to_end(key)
        return _nodes[key]
    found: Dict[int, Tuple[float, float, float]] = {}
    for _keyword, lines in read_blocks(path, lambda k: k == "*NODE"):
        for line in lines:
            nid = _int(line[:8])
            if nid is None:
                continue
            try:
                found[nid] = (float(line[8:24]), float(line[24:40]), float(line[40:56]))
            except ValueError:
                continue
    ids = np.array(sorted(found), dtype=np.int64)
    xyz = np.array([found[i] for i in ids.tolist()], dtype=float).reshape(-1, 3)
    return _remember(_nodes, key, (ids, xyz))


def node_coordinates(path, node_ids: Iterable[int]) -> Dict[int, np.ndarray]:
    """``{node ID: xyz}`` of the ``node_ids`` (as written in ``path``) found there."""
    ids, xyz = node_table(path)
    wanted = np.array(sorted(set(int(n) for n in node_ids)), dtype=np.int64)
    if not len(ids) or not len(wanted):
        return {}
    at = np.clip(np.searchsorted(ids, wanted), 0, len(ids) - 1)
    hit = ids[at] == wanted
    return {int(n): xyz[i].copy() for n, i in zip(wanted[hit].tolist(), at[hit].tolist())}


def clear() -> None:
    _indexes.clear()
    _nodes.clear()
