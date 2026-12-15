"""The keyword index gives the same blocks as reading the file line by line."""

from pathlib import Path

import numpy as np

from restraint_system_analysis import keyword_index
from restraint_system_analysis.include_resolver import _ENCODING

TEXT = ("$ header\r\n*KEYWORD\r\n*PART\r\nhead\r\n$ comment\r\n   1   2\r\n\r\n"
        "*NODE\n       1             1.0             2.0             3.0\n"
        "       2             4.0             5.0             6.0\n"
        "       1             7.0             8.0             9.0\n"
        "  *NOT A KEYWORD\n*EMPTY\n*set_part_list\n 5\n*END")


def _streamed(path: Path, wanted):
    """The line-by-line reader HIVE used before the index."""
    keyword, keep, lines, out = None, False, [], []
    with path.open("r", encoding=_ENCODING) as handle:
        for raw in handle:
            line = raw.rstrip("\r\n")
            if line.startswith("*"):
                if keyword is not None and keep:
                    out.append((keyword, lines))
                keyword = line.strip().upper()
                keep = wanted(keyword)
                lines = []
            elif keep and keyword is not None and not line.startswith("$"):
                lines.append(line)
    if keyword is not None and keep:
        out.append((keyword, lines))
    return out


def test_same_blocks_as_streaming(tmp_path: Path) -> None:
    path = tmp_path / "model.k"
    path.write_bytes(TEXT.encode(_ENCODING))
    for wanted in (lambda k: True, lambda k: k == "*NODE", lambda k: k.startswith("*SET"),
                   lambda k: k == "*EMPTY", lambda k: False):
        assert list(keyword_index.read_blocks(path, wanted)) == _streamed(path, wanted)
    path.write_bytes((TEXT + "\n").encode(_ENCODING))   # with a final newline
    assert list(keyword_index.read_blocks(path, lambda k: True)) == \
        _streamed(path, lambda k: True)


def test_nodes_and_changed_files(tmp_path: Path) -> None:
    path = tmp_path / "model.k"
    path.write_bytes(TEXT.encode(_ENCODING))
    found = keyword_index.node_coordinates(path, [1, 2, 3])
    assert sorted(found) == [1, 2]
    assert np.allclose(found[1], [7.0, 8.0, 9.0])   # the later card wins
    path.write_bytes(TEXT.replace("4.0", "4.5").encode(_ENCODING) + b"\n\n")
    assert np.allclose(keyword_index.node_coordinates(path, [2])[2], [4.5, 5.0, 6.0])


def test_include_check(tmp_path: Path) -> None:
    from core.project.includes import might_include
    (tmp_path / "a.k").write_text("*KEYWORD\n*Include_path\nx/\n")
    (tmp_path / "b.k").write_text("*KEYWORD\n*INITIAL_STRESS_SOLID\n 1\n")
    (tmp_path / "c.k").write_text("")
    assert might_include(tmp_path / "a.k")
    assert not might_include(tmp_path / "b.k") and not might_include(tmp_path / "c.k")
