"""Read and rewrite the ``*INCLUDE`` references of LS-DYNA keyword files.

A main keyword does not hold the whole model: it points to other files, often
with *relative* paths such as ``*INCLUDE_PATH ../../../vivaplus/model/``. When
HIVE copies a key into a project folder those relative paths would point to a
different place, so the copied key gets its references rewritten to reach the
same files from the new location. The original line is kept as a ``$`` comment.

The look-up rules follow ``restraint_system_analysis/include_resolver.py``:
an include is searched next to the including file first, then in every
``*INCLUDE_PATH`` folder (relative to the main keyword folder).
"""

import mmap
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

PathLike = Union[str, Path]
ENCODING = "latin-1"
_INCLUDE = re.compile(rb"\*[Ii][Nn][Cc][Ll][Uu][Dd][Ee]")


def might_include(path: PathLike) -> bool:
    """False when ``path`` certainly has no ``*INCLUDE`` keyword (any case): a
    byte search, so large mesh or state files need not be read line by line."""
    path = Path(path)
    if path.stat().st_size == 0:
        return False
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0,
                                              access=mmap.ACCESS_READ) as data:
        return _INCLUDE.search(data) is not None
#: LS-DYNA reads 80 columns of a file name card.
MAX_CARD_WIDTH = 80
COMMENT_PREFIX = "$ HIVE copy, was: "


def _clean(entry: str) -> str:
    return entry.strip().strip('"').replace("\\", "/")


def _is_path_keyword(keyword: str) -> bool:
    return keyword.startswith("*INCLUDE_PATH")


def _is_file_keyword(keyword: str) -> bool:
    return keyword.startswith("*INCLUDE") and not _is_path_keyword(keyword)


def _folder(entry: str, base_dir: Path) -> Path:
    path = Path(_clean(entry))
    return path if path.is_absolute() else base_dir / path


def scan_includes(path: PathLike) -> Tuple[List[str], List[str]]:
    """Return ``(include file entries, include path entries)`` of one file."""
    files: List[str] = []
    folders: List[str] = []
    if not might_include(path):
        return files, folders
    keyword = ""
    first_card = False
    with Path(path).open("r", encoding=ENCODING, errors="replace") as handle:
        for raw in handle:
            line = raw.rstrip("\r\n")
            if line.startswith("*"):
                keyword = line.strip().upper()
                first_card = _is_file_keyword(keyword)
                continue
            if line.startswith("$") or not line.strip():
                continue
            if _is_path_keyword(keyword):
                folders.append(line.strip())
            elif first_card:
                files.append(line.strip())
                first_card = False
    return files, folders


def locate(entry: str, key_dir: Path, include_dirs: Sequence[Path]) -> Optional[Path]:
    """Find an include entry next to the key or in one of the include folders."""
    relative = _clean(entry)
    candidates = [Path(relative)] if Path(relative).is_absolute() else []
    candidates += [key_dir / relative] + [folder / relative for folder in include_dirs]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def _locate_planned(entry: str, key_dir: Path, include_dirs: Sequence[Path],
                    planned: Dict[str, Path]) -> Optional[Path]:
    """Like :func:`locate`, but also finds copies that are about to be written."""
    relative = _clean(entry)
    for candidate in [key_dir / relative] + [folder / relative for folder in include_dirs]:
        hit = planned.get(str(candidate.resolve()).lower())
        if hit is not None:
            return hit
    return locate(entry, key_dir, include_dirs)


def path_from(base_dir: Path, target: Path) -> str:
    """``target`` as seen from ``base_dir``: the shorter of relative and absolute.

    Relative paths are used when the target is near (they survive moving the
    whole tree); a far-away target (e.g. the human body model) gets the
    absolute path, which keeps the card within LS-DYNA's 80 columns more often.
    """
    absolute = Path(target).as_posix()
    try:
        relative = Path(os.path.relpath(str(target), str(base_dir))).as_posix()
    except ValueError:  # different drive on Windows
        return absolute
    return relative if len(relative) <= len(absolute) else absolute


@dataclass
class RewriteReport:
    """What happened to the references of one copied key."""

    rewritten: List[Tuple[str, str]] = field(default_factory=list)
    unresolved: List[str] = field(default_factory=list)
    long_lines: List[str] = field(default_factory=list)


def rewrite_includes(source: PathLike, target: PathLike,
                     copied: Optional[Dict[Path, Path]] = None,
                     old_base: Optional[PathLike] = None,
                     new_base: Optional[PathLike] = None,
                     known: Optional[Dict[str, Path]] = None) -> RewriteReport:
    """Write ``source`` to ``target`` with its include references re-pointed.

    Args:
        source: Original key file (read only, never changed).
        target: Path of the copy.
        copied: Original file (resolved) -> its copy, for all files copied in
            the same operation, so that references follow the copies.
        old_base / new_base: Folder ``*INCLUDE_PATH`` entries are relative to
            (the main keyword folder) before and after copying. Default: the
            folder of ``source`` / ``target``.
        known: Include entry (lower case, as written) -> file, for includes
            found by searching the model folders rather than by path.

    ``*INCLUDE_PATH`` folders keep pointing to the original folders (only the
    relative path changes); include file names that should reach a *copy* are
    written out explicitly, e.g. ``env/cockpit.key``.
    """
    source = Path(source).resolve()
    target = Path(target)
    copied = {Path(k).resolve(): Path(v) for k, v in (copied or {}).items()}
    old_dir, new_dir = source.parent, target.parent.resolve()
    old_base = Path(old_base).resolve() if old_base else old_dir
    new_base = Path(new_base).resolve() if new_base else new_dir
    # Copies that may not exist yet (they are written after this key).
    planned = {str(Path(v).resolve()).lower(): Path(v).resolve() for v in copied.values()}
    known = {k.lower(): Path(v) for k, v in (known or {}).items()}

    if not might_include(source):   # nothing to re-point: a plain copy is much faster
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(source), str(target))
        return RewriteReport()

    lines = source.read_text(encoding=ENCODING, errors="replace").splitlines()
    report = RewriteReport()

    # Pass 1: include folders, before and after the copy.
    old_include_dirs: List[Path] = []
    new_include_dirs: List[Path] = []
    path_lines: Dict[int, str] = {}
    keyword = ""
    for index, line in enumerate(lines):
        if line.startswith("*"):
            keyword = line.strip().upper()
            continue
        if not _is_path_keyword(keyword) or line.startswith("$") or not line.strip():
            continue
        old_folder = _folder(line, old_base).resolve()
        old_include_dirs.append(old_folder)
        if old_folder.is_dir():
            if _folder(line, new_base).resolve() != old_folder:
                entry = path_from(new_base, old_folder)
                path_lines[index] = entry if entry.endswith("/") else entry + "/"
            new_include_dirs.append(old_folder)
        else:  # e.g. a cluster path; harmless, keep it as it is
            new_include_dirs.append(_folder(line, new_base).resolve())

    # Pass 2: write, re-pointing include file names.
    output: List[str] = []
    keyword = ""
    first_card = False
    for index, line in enumerate(lines):
        if line.startswith("*"):
            keyword = line.strip().upper()
            first_card = _is_file_keyword(keyword)
            output.append(line)
            continue
        if line.startswith("$") or not line.strip():
            output.append(line)
            continue
        replacement = None
        if index in path_lines:
            replacement = path_lines[index]
        elif first_card:
            first_card = False
            old_target = (locate(line, old_dir, old_include_dirs)
                          or known.get(_clean(line).lower()))
            if old_target is not None:
                old_target = old_target.resolve()
            if old_target is None:
                report.unresolved.append(line.strip())
            else:
                new_target = copied.get(old_target, old_target).resolve()
                if _locate_planned(line, new_dir, new_include_dirs, planned) != new_target:
                    replacement = path_from(new_dir, new_target)
        if replacement is None:
            output.append(line)
            continue
        output.append(COMMENT_PREFIX + line.strip())
        output.append(replacement)
        report.rewritten.append((line.strip(), replacement))
        if len(replacement) > MAX_CARD_WIDTH:
            report.long_lines.append(replacement)

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(output) + "\n", encoding=ENCODING, errors="replace")
    return report


def include_tree(main_keyword: PathLike, model_dirs: Sequence[PathLike] = (),
                 descend: Optional[Callable[[Path], bool]] = None,
                 ) -> Tuple[List[Path], Dict[str, Path], List[str]]:
    """All files reachable from ``main_keyword`` through ``*INCLUDE`` cards.

    Look-up order as in ``restraint_system_analysis/include_resolver.py``:
    next to the including file, the ``*INCLUDE_PATH`` folders (relative to the
    main keyword folder), then a search by file name in ``model_dirs``.

    Args:
        descend: Files for which this returns ``False`` are listed but not
            opened (e.g. the large human body model files).

    Returns:
        ``(files, known, missing)``: files in include order (main first), the
        entries that were found by the model-folder search (entry -> file), and
        entries that could not be found.
    """
    main = Path(main_keyword).resolve()
    base = main.parent
    include_dirs: List[Path] = []
    index: Optional[Dict[str, Path]] = None
    files: List[Path] = []
    known: Dict[str, Path] = {}
    missing: List[str] = []
    seen = set()

    def by_name(name: str) -> Optional[Path]:
        nonlocal index
        if index is None:
            index = {}
            for folder in model_dirs:
                for root, _dirs, names in os.walk(str(folder)):
                    for item in names:
                        index.setdefault(item.lower(), Path(root) / item)
        return index.get(name.lower())

    stack = [main]
    while stack:
        path = stack.pop(0)
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        files.append(path)
        if descend is not None and path != main and not descend(path):
            continue
        try:
            entries, folders = scan_includes(path)
        except OSError:
            continue
        for folder in folders:
            resolved = _folder(folder, base).resolve()
            if resolved not in include_dirs:
                include_dirs.append(resolved)
        children = []
        for entry in entries:
            child = locate(entry, path.parent, include_dirs)
            if child is None:
                child = by_name(Path(_clean(entry)).name)
                if child is not None:
                    child = child.resolve()
                    known[_clean(entry).lower()] = child
            if child is None:
                missing.append(entry.strip())
            else:
                children.append(child)
        stack = children + stack
    return files, known, missing
