"""HIVE's own folder for one simulation run, created next to the run folder.

When the user picks a simulation folder (the one holding ``binout*``), HIVE
keeps everything it generates in a sibling folder instead of asking for an
output folder::

    <run parent>/<YYYY-MM-DD>_<run name>/
        simulation.json                 HIVE's record: where the run is
        _env/<YYYY-MM-DD_HHMM>/         Dynasaur .def files of one analysis
        data/processed/                 outputs of the latest analysis
        data/processed/_previous/<YYYY-MM-DD_HHMM>/  earlier analyses, kept

The organization follows the HIVE workspace layout of the
``restraint-analysis`` branch (``core/project/layout.py``), without the
workspace/study management: the folder of a run is found again through the
``simulation_dir`` recorded in ``simulation.json``. The LS-DYNA results
themselves are never copied or modified.
"""

import datetime as _dt
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Union

PathLike = Union[str, Path]

SIMULATION_FILE = "simulation.json"
SCHEMA_VERSION = 1
_INVALID = re.compile(r'[<>:"/\\|?*]')


def timestamp() -> str:
    """``YYYY-MM-DD_HHMM``: one analysis' definition files / earlier outputs."""
    return _dt.datetime.now().strftime("%Y-%m-%d_%H%M")


def today() -> str:
    """``YYYY-MM-DD``: the date prefix of a run folder."""
    return _dt.date.today().isoformat()


def safe_name(name: str) -> str:
    """A folder name made from free text (invalid characters become ``_``)."""
    cleaned = _INVALID.sub("_", name.strip()).strip(". ")
    if not cleaned:
        raise ValueError(f"Invalid name: {name!r}")
    return cleaned


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


@dataclass(frozen=True)
class RunFolder:
    """HIVE's folder for one simulation run, next to the run folder."""

    root: Path

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def info_file(self) -> Path:
        return self.root / SIMULATION_FILE

    @property
    def definitions(self) -> Path:
        return self.root / "_env"

    def definition_dir(self, stamp: Optional[str] = None) -> Path:
        """The ``_env/<stamp>`` folder receiving the .def files of one analysis."""
        path = self.definitions / (stamp or timestamp())
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def processed(self) -> Path:
        return self.root / "data" / "processed"

    @property
    def previous(self) -> Path:
        return self.processed / "_previous"

    def read_info(self) -> Dict[str, Any]:
        return _read_json(self.info_file)

    def source_dir(self) -> Optional[Path]:
        """The simulation folder whose ``binout*``/d3plot are analysed."""
        value = self.read_info().get("simulation_dir")
        return Path(value) if value else None

    def has_outputs(self) -> bool:
        return self.processed.is_dir() and any(
            p.is_file() for p in self.processed.iterdir()
        )

    def archive_outputs(self) -> Optional[Path]:
        """Move the outputs of the previous analysis to ``_previous/<date_time>``.

        Only the files directly inside ``data/processed`` are moved; nothing
        is deleted. Returns the archive folder (``None`` when there was
        nothing to archive).
        """
        if not self.has_outputs():
            return None
        files = [p for p in self.processed.iterdir() if p.is_file()]
        status = [p for p in files if p.name.endswith("status.json")]
        anchor = (
            status[0] if status else max(files, key=lambda p: p.stat().st_mtime)
        )
        stamp = _dt.datetime.fromtimestamp(anchor.stat().st_mtime).strftime(
            "%Y-%m-%d_%H%M"
        )
        target = self.previous / stamp
        index = 2
        while target.exists():
            target = self.previous / f"{stamp}_{index}"
            index += 1
        target.mkdir(parents=True)
        for path in files:
            shutil.move(str(path), str(target / path.name))
        return target


def find_run_folder(simulation_dir: PathLike) -> Optional[RunFolder]:
    """The HIVE folder already made for ``simulation_dir`` (same source path)."""
    run_dir = Path(simulation_dir).resolve()
    parent = run_dir.parent
    if not parent.is_dir():
        return None
    wanted = str(run_dir).lower()
    for child in parent.iterdir():
        if not child.is_dir():
            continue
        info_file = child / SIMULATION_FILE
        if not info_file.is_file():
            continue
        source = _read_json(info_file).get("simulation_dir")
        if source and str(Path(source).resolve()).lower() == wanted:
            return RunFolder(child)
    return None


def run_folder_for(simulation_dir: PathLike, name: Optional[str] = None) -> RunFolder:
    """Open the HIVE folder of ``simulation_dir`` or create ``<today>_<name>``.

    The folder is a sibling of the simulation folder, so the LS-DYNA results
    stay untouched. An existing folder of the same run is reused, so later
    analyses land in the same place; the name gets a ``_2``, ``_3`` suffix
    when the plain name is already taken by a different run.
    """
    run_dir = Path(simulation_dir).resolve()
    existing = find_run_folder(run_dir)
    if existing is not None:
        return existing
    base = f"{today()}_{safe_name(name or run_dir.name)}"
    root, index = run_dir.parent / base, 2
    while root.exists():
        root = run_dir.parent / f"{base}_{index}"
        index += 1
    folder = RunFolder(root)
    for path in (folder.definitions, folder.processed):
        path.mkdir(parents=True, exist_ok=True)
    _write_json(
        folder.info_file,
        {
            "schema_version": SCHEMA_VERSION,
            "created": _dt.datetime.now().isoformat(timespec="seconds"),
            "simulation_dir": str(run_dir),
            "name": name or run_dir.name,
        },
    )
    return folder
