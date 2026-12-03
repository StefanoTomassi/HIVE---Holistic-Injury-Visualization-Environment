"""Simulation outputs kept in the HIVE workspace, so a run can be analysed again
after its own folder was cleaned up.

``<simulation>/data/simulation_outputs/`` holds the output files that the
analysis reads (:data:`KEPT`): the binout files and d3hsp. The one thing the analysis takes from the d3plot, the neck
ligament strain, is stored next to them in
:data:`~restraint_system_analysis.neck_ligaments.HISTORY_FILE`. The keys are
already in ``<simulation>/dyna``; subfolders of the run folder are not kept.

* On the same drive the files are hard links: they take no extra space, and they
  stay when the run folder is deleted. On another drive they are copied.
* :data:`MANIFEST` is written last; without it, or with a file missing or of
  another size, the set does not count as complete.
* Files are only dropped from the set when the run folder holds other binout
  files, i.e. the simulation was run again; never because they were deleted there.
"""

import fnmatch
import json
import os
import shutil
from pathlib import Path
from typing import Callable, Dict, List

from core.project.layout import SimulationFolder

FOLDER = "simulation_outputs"
MANIFEST = "kept_outputs.json"
#: Output files read by the analysis. Add a file here when a criterion needs it.
KEPT = ("binout*", "d3hsp")

#: Whether the neck ligament strain can be read without the d3plot
#: (manifest entry "ligaments").
LIGAMENTS_KEPT = "kept"
LIGAMENTS_MISSING = "missing"


def kept_folder(sim: SimulationFolder) -> Path:
    return sim.root / "data" / FOLDER


def is_kept_type(name: str) -> bool:
    """Whether a file of the run folder belongs to the kept outputs."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in KEPT)


def _state(path: Path) -> List[int]:
    stat = path.stat()
    return [stat.st_size, int(stat.st_mtime)]


def _outputs(folder: Path) -> Dict[str, List[int]]:
    if not Path(folder).is_dir():
        return {}
    return {p.name: _state(p) for p in sorted(Path(folder).iterdir())
            if p.is_file() and is_kept_type(p.name)}


def _binouts(files: Dict[str, List[int]]) -> Dict[str, List[int]]:
    return {name: state for name, state in files.items() if name.startswith("binout")}


def read_manifest(sim: SimulationFolder) -> dict:
    try:
        return json.loads((kept_folder(sim) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_manifest(sim: SimulationFolder, manifest: dict) -> None:
    (kept_folder(sim) / MANIFEST).write_text(json.dumps(manifest, indent=2),
                                             encoding="utf-8")


def is_complete(sim: SimulationFolder) -> bool:
    """Every file of the manifest is there with its size, binout included."""
    files = read_manifest(sim).get("files", {})
    folder = kept_folder(sim)
    try:
        return bool(_binouts(files)) and all(
            (folder / name).stat().st_size == state[0] for name, state in files.items())
    except OSError:
        return False


def kept_size(sim: SimulationFolder) -> int:
    """Size of the kept files [bytes]."""
    return sum(int(state[0]) for state in read_manifest(sim).get("files", {}).values())


def ligaments(sim: SimulationFolder) -> str:
    """:data:`LIGAMENTS_KEPT`, :data:`LIGAMENTS_MISSING`, or "" before an analysis
    has looked for them."""
    return str(read_manifest(sim).get("ligaments", ""))


def record_ligaments(sim: SimulationFolder, available: bool) -> None:
    manifest = read_manifest(sim)
    if manifest:
        manifest["ligaments"] = LIGAMENTS_KEPT if available else LIGAMENTS_MISSING
        _write_manifest(sim, manifest)


def holds_run(sim: SimulationFolder, simulation_dir: Path) -> bool:
    """The kept outputs are complete and of the run in ``simulation_dir``: the
    binout files still there, if any, are among the kept ones."""
    if not is_complete(sim):
        return False
    kept = _binouts(read_manifest(sim)["files"])
    return all(kept.get(name) == state
               for name, state in _binouts(_outputs(simulation_dir)).items())


def drop_unused(sim: SimulationFolder, simulation_dir: Path) -> List[str]:
    """Remove files that an earlier HIVE kept but no analysis reads.

    Only files that are still unchanged in the run folder are removed, so the last
    copy of a file is never deleted. Returns the removed names."""
    manifest = read_manifest(sim)
    files = dict(manifest.get("files", {}))
    removed = []
    for name in [n for n in files if not is_kept_type(n)]:
        original, copy = Path(simulation_dir) / name, kept_folder(sim) / name
        if not original.is_file() or not copy.is_file() or _state(original) != _state(copy):
            continue
        copy.unlink()
        del files[name]
        removed.append(name)
    if removed:
        _write_manifest(sim, dict(manifest, files=files))
    return removed


def keep_outputs(sim: SimulationFolder, simulation_dir: Path,
                 report: Callable[[str], None] = lambda _text: None) -> Path:
    """Bring the kept outputs up to date with the run folder; returns their folder.

    The run folder itself is only read. Files are written under a temporary name
    first, so an interrupted copy never looks like a finished one."""
    folder = kept_folder(sim)
    sources = _outputs(simulation_dir)
    if not _binouts(sources):
        raise FileNotFoundError(f"No binout* files in {simulation_dir}")
    drop_unused(sim, simulation_dir)
    manifest = read_manifest(sim)
    kept = _binouts(manifest.get("files", {}))
    folder.mkdir(parents=True, exist_ok=True)
    if not kept or any(kept.get(n) != s for n, s in _binouts(sources).items()):
        # a new run, or a first copy that was not finished: start again
        manifest = {}
        for path in sorted(folder.iterdir(), key=lambda p: p.name != MANIFEST):
            if path.is_file():
                path.unlink()
    files = dict(manifest.get("files", {}))
    present = _outputs(folder)
    changed = [name for name, state in sources.items()
               if files.get(name) != state or present.get(name) != state]
    if not changed and files:
        return folder
    for name in changed:
        report(name)
        source, part = Path(simulation_dir) / name, folder / (name + ".part")
        try:
            try:
                os.link(str(source), str(part))
            except OSError:          # another drive, or no hard links there
                shutil.copy2(str(source), str(part))
            os.replace(str(part), str(folder / name))
        finally:
            if part.exists():
                part.unlink()
        files[name] = _state(folder / name)
    manifest.update(simulation_dir=str(simulation_dir), files=files)
    _write_manifest(sim, manifest)
    return folder


def delete_kept(sim: SimulationFolder) -> None:
    """Delete the kept outputs; the run folder and the results are not touched.

    The manifest goes first, so a half deleted set never counts as complete."""
    folder = kept_folder(sim)
    if not folder.is_dir():
        return
    for path in sorted(folder.iterdir(), key=lambda p: p.name != MANIFEST):
        path.unlink()
    folder.rmdir()


def can_analyse(sim: SimulationFolder) -> bool:
    """The run can be analysed, from its folder or from the kept outputs."""
    source = sim.source_dir
    return (source is not None and any(source.glob("binout*"))) or is_complete(sim)


__all__ = ["LIGAMENTS_KEPT", "LIGAMENTS_MISSING", "can_analyse", "delete_kept", "drop_unused",
           "holds_run", "is_complete", "keep_outputs", "kept_folder", "kept_size", "ligaments", "read_manifest",
           "record_ligaments"]
