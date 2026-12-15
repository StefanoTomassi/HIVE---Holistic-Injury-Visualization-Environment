"""Folder layout of HIVE working folders.

HIVE keeps its own files (the keys that define a simulation, the Dynasaur
``.def`` files and all outputs) in a *workspace*, one folder per study and one
subfolder per analysed simulation, following the VIVA+ validation cases
(Kroell-1971, CP550 qualification)::

    <workspace>/<study>/
      hive_project.json                 study description
      data/experiment/<source>/          measured reference data of the study
      data/validation_history.csv        one line per analysis date
      <YYYY-MM-DD>_<simulation>/         one folder per simulation
        simulation.json                  where the simulation is, model folders, ...
        dyna/<main>.key                  copied main key (include paths re-pointed)
        dyna/env/                        copied environment keys (cockpit, belts, ...)
        _env/<YYYY-MM-DD_HHMM>/          Dynasaur .def files of one analysis
        data/processed/                  outputs of the latest analysis
        data/processed/_previous/<YYYY-MM-DD_HHMM>/   outputs of earlier analyses
        data/processed/figures/

The human body model and the LS-DYNA results (binout, d3plot) are *not*
copied: the copied keys point to the model, and ``simulation.json`` records the
simulation folder whose results are read in place.
"""

import datetime as _dt
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

PathLike = Union[str, Path]

PROJECT_FILE = "hive_project.json"
SIMULATION_FILE = "simulation.json"
SCHEMA_VERSION = 2
_INVALID = re.compile(r'[<>:"/\\|?*]')
_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})_")


def timestamp() -> str:
    """``YYYY-MM-DD_HHMM``: one analysis' definition files / earlier outputs."""
    return _dt.datetime.now().strftime("%Y-%m-%d_%H%M")


def today() -> str:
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


def _clear_read_only(function, path, _info) -> None:
    """``shutil.rmtree`` helper: Windows refuses to delete read-only files."""
    import os
    import stat
    os.chmod(path, stat.S_IWRITE)
    function(path)


@dataclass(frozen=True)
class SimulationFolder:
    """HIVE's folder for one simulation inside a study."""

    root: Path

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def info_file(self) -> Path:
        return self.root / SIMULATION_FILE

    @property
    def dyna(self) -> Path:
        return self.root / "dyna"

    @property
    def env_keys(self) -> Path:
        return self.dyna / "env"

    @property
    def definitions(self) -> Path:
        return self.root / "_env"

    def definition_dir(self, stamp: Optional[str] = None) -> Path:
        return self.definitions / (stamp or timestamp())

    @property
    def processed(self) -> Path:
        return self.root / "data" / "processed"

    @property
    def previous(self) -> Path:
        return self.processed / "_previous"

    @property
    def figures(self) -> Path:
        return self.processed / "figures"

    def read_info(self) -> Dict[str, Any]:
        return _read_json(self.info_file)

    def write_info(self, info: Dict[str, Any]) -> None:
        _write_json(self.info_file, info)

    def update_info(self, **changes: Any) -> Dict[str, Any]:
        info = self.read_info()
        info.update(changes)
        self.write_info(info)
        return info

    @property
    def source_dir(self) -> Optional[Path]:
        """The simulation folder whose binout*/d3plot* are analysed."""
        value = self.read_info().get("simulation_dir")
        return Path(value) if value else None

    @property
    def main_keyword(self) -> Optional[Path]:
        value = self.read_info().get("main_keyword")
        return self.root / value if value else None

    def model_dirs(self) -> List[Path]:
        return [Path(p) for p in self.read_info().get("model_dirs", [])]

    def has_outputs(self) -> bool:
        return self.processed.is_dir() and any(
            p.is_file() for p in self.processed.iterdir())

    def archive_outputs(self) -> Optional[Path]:
        """Move the outputs of the previous analysis to ``_previous/<date_time>``.

        Only HIVE's own output files inside this folder are moved; nothing is
        deleted. Returns the archive folder (``None`` when there was nothing).
        """
        if not self.has_outputs():
            return None
        files = [p for p in self.processed.iterdir() if p.is_file()]
        status = [p for p in files if p.name.endswith("status.json")]
        anchor = status[0] if status else max(files, key=lambda p: p.stat().st_mtime)
        stamp = _dt.datetime.fromtimestamp(anchor.stat().st_mtime).strftime("%Y-%m-%d_%H%M")
        target = self.previous / stamp
        index = 2
        while target.exists():
            target = self.previous / f"{stamp}_{index}"
            index += 1
        target.mkdir(parents=True)
        for path in files:
            shutil.move(str(path), str(target / path.name))
        return target


@dataclass(frozen=True)
class StudyLayout:
    """A study folder in the HIVE workspace."""

    root: Path

    @property
    def name(self) -> str:
        return self.read_info().get("name", self.root.name)

    @property
    def project_file(self) -> Path:
        return self.root / PROJECT_FILE

    @property
    def experiment(self) -> Path:
        return self.root / "data" / "experiment"

    @property
    def validation_history(self) -> Path:
        return self.root / "data" / "validation_history.csv"

    def read_info(self) -> Dict[str, Any]:
        return _read_json(self.project_file)

    def write_info(self, info: Dict[str, Any]) -> None:
        _write_json(self.project_file, info)

    def _free_folder(self, base: str, keep: Optional[Path] = None) -> Path:
        """``base`` in the study, with ``_2``, ``_3``... when that name is taken."""
        folder, index = self.root / base, 2
        while folder.exists() and folder != keep:
            folder = self.root / f"{base}_{index}"
            index += 1
        return folder

    def _renamed(self, sim: "SimulationFolder", name: str) -> "SimulationFolder":
        match = _DATE_PREFIX.match(sim.name)
        date = match.group(1) if match else today()
        target = self._free_folder(f"{date}_{safe_name(name)}", keep=sim.root)
        if target == sim.root:
            return sim
        try:
            sim.root.rename(target)
        except OSError:  # e.g. the folder is open in another program: keep its name
            return sim
        return SimulationFolder(target)

    def simulations(self) -> List[SimulationFolder]:
        """Simulation folders of the study, newest first."""
        if not self.root.is_dir():
            return []
        found = [SimulationFolder(p) for p in self.root.iterdir()
                 if (p / SIMULATION_FILE).is_file()]
        return sorted(found, key=lambda s: s.name, reverse=True)

    def delete_simulation(self, sim: SimulationFolder) -> None:
        """Delete HIVE's folder of ``sim``: copied keys, .def files, results, kept outputs.

        The simulation folder (binout, d3plot) and the study's
        ``validation_history.csv`` are not touched. ``simulation.json`` goes
        first, so a half deleted folder no longer counts as a simulation.
        """
        root = sim.root.resolve()
        if root.parent != self.root.resolve() or not sim.info_file.is_file():
            raise ValueError(f"{sim.root} is not a simulation folder of {self.root}")
        source = sim.source_dir
        if source is not None and (source.resolve() == root or root in source.resolve().parents):
            raise ValueError(f"The simulation results themselves are in {sim.root}")
        sim.info_file.unlink()
        shutil.rmtree(str(root), onerror=_clear_read_only)

    def find_simulation(self, simulation_dir: PathLike) -> Optional[SimulationFolder]:
        """The folder already made for ``simulation_dir`` (same source path)."""
        wanted = str(Path(simulation_dir).resolve()).lower()
        for sim in self.simulations():
            source = sim.source_dir
            if source is not None and str(source.resolve()).lower() == wanted:
                return sim
        return None

    def simulation_folder(self, simulation_dir: PathLike, name: Optional[str] = None,
                          rename: bool = False) -> SimulationFolder:
        """Open the folder of ``simulation_dir`` or create ``<today>_<name>``.

        With ``rename``, an existing folder of the run is renamed to
        ``<its date>_<name>`` (the date it was created stays)."""
        existing = self.find_simulation(simulation_dir)
        if existing is not None:
            if rename and name:
                return self._renamed(existing, name)
            return existing
        sim = SimulationFolder(self._free_folder(
            f"{today()}_{safe_name(name or Path(simulation_dir).name)}"))
        for path in (sim.dyna, sim.env_keys, sim.definitions, sim.processed):
            path.mkdir(parents=True, exist_ok=True)
        sim.write_info({
            "schema_version": SCHEMA_VERSION,
            "created": _dt.datetime.now().isoformat(timespec="seconds"),
            "simulation_dir": str(Path(simulation_dir).resolve()),
        })
        return sim


def create_study(workspace: PathLike, name: str) -> StudyLayout:
    """Create (or open) the study folder ``<workspace>/<name>``."""
    study = StudyLayout(Path(workspace) / safe_name(name))
    study.experiment.mkdir(parents=True, exist_ok=True)
    info = study.read_info()
    if not info:
        study.write_info({
            "schema_version": SCHEMA_VERSION,
            "name": name.strip(),
            "created": _dt.datetime.now().isoformat(timespec="seconds"),
        })
    return study


def list_studies(workspace: PathLike) -> List[StudyLayout]:
    folder = Path(workspace)
    if not folder.is_dir():
        return []
    return sorted((StudyLayout(p) for p in folder.iterdir()
                   if (p / PROJECT_FILE).is_file()), key=lambda s: s.root.name.lower())


def find_simulation_folder(path: PathLike) -> Optional[SimulationFolder]:
    """The HIVE simulation folder that contains ``path`` (walking upwards)."""
    current = Path(path).resolve()
    for folder in [current] + list(current.parents):
        if (folder / SIMULATION_FILE).is_file():
            return SimulationFolder(folder)
    return None
