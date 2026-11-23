"""Prepare HIVE's folder for one simulation: copy the keys that define it.

Only the files needed to (re)generate the Dynasaur ``.def`` files and to see
how the simulation was set up are copied, as in the VIVA+ validation cases:

* the main keyword file  -> ``dyna/<main>.key``
* the environment keys it includes (vehicle/cockpit, belts, contacts,
  cross-sections, gravity, ...)  -> ``dyna/env/``

The human body model (selected by ``is_model_file``) and the LS-DYNA results
(binout, d3plot) are *not* copied: the copied keys point to the model, and the
results are read where they are. Original files are never changed.
"""

import datetime as _dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Union

from core.project.includes import include_tree, rewrite_includes
from core.project.layout import SimulationFolder, StudyLayout

PathLike = Union[str, Path]


@dataclass
class PrepareReport:
    simulation: SimulationFolder
    main_keyword: Path
    environment: List[Path] = field(default_factory=list)
    model_files: List[Path] = field(default_factory=list)
    include_changes: Dict[str, List[str]] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def default_is_model_file(markers: Sequence[str] = ("vivaplus",)) -> Callable[[Path], bool]:
    """Files inside a folder whose name contains one of ``markers`` are model files."""
    lowered = [m.lower() for m in markers]

    def check(path: Path) -> bool:
        return any(m in part.lower() for part in Path(path).parent.parts for m in lowered)

    return check


def _free(target: Path, used: set) -> Path:
    candidate, index = target, 2
    while str(candidate).lower() in used:
        candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")
        index += 1
    used.add(str(candidate).lower())
    return candidate


def default_name(simulation_dir: PathLike, main_keyword: PathLike) -> str:
    """Name of a run's folder when the user gives none (HIVE adds the date).

    The run folder's name; for results in a subfolder of the main key
    (02_reference/run_2104316) both names, so it differs from a run next to
    the main key."""
    main_keyword = Path(main_keyword).resolve()
    run_dir = Path(simulation_dir).resolve()
    if main_keyword.parent in run_dir.parents:
        inner = run_dir.relative_to(main_keyword.parent).parts
        return "_".join((main_keyword.parent.name,) + inner)
    return run_dir.name


def prepare_simulation(study: StudyLayout, simulation_dir: PathLike,
                       main_keyword: PathLike, model_dirs: Sequence[PathLike] = (),
                       is_model_file: Optional[Callable[[Path], bool]] = None,
                       name: Optional[str] = None) -> PrepareReport:
    """Create or open the study's folder for ``simulation_dir`` and copy its keys.

    ``name`` is the user's name for the analysis: the folder becomes
    ``<date>_<name>`` (an existing folder of the run is renamed). Without it the
    folder is named by :func:`default_name`.

    The keys are copied again on every call (they are HIVE's mirror of the
    simulation set-up), so later edits of the originals are picked up.
    """
    is_model_file = is_model_file or default_is_model_file()
    main_keyword = Path(main_keyword).resolve()
    sim = study.simulation_folder(simulation_dir,
                                  name or default_name(simulation_dir, main_keyword),
                                  rename=bool(name))
    files, known, missing = include_tree(
        main_keyword, model_dirs, descend=lambda p: not is_model_file(p))

    environment = [f for f in files[1:] if not is_model_file(f)]
    model_files = [f for f in files[1:] if is_model_file(f)]
    used: set = set()
    copied: Dict[Path, Path] = {main_keyword: _free(sim.dyna / main_keyword.name, used)}
    for path in environment:
        copied[path] = _free(sim.env_keys / path.name, used)

    report = PrepareReport(simulation=sim, main_keyword=copied[main_keyword],
                           environment=environment, model_files=model_files,
                           missing=missing)
    for original, copy in copied.items():
        rewrite = rewrite_includes(original, copy, copied=copied,
                                   old_base=main_keyword.parent, new_base=sim.dyna,
                                   known=known)
        relative = copy.relative_to(sim.root).as_posix()
        if rewrite.rewritten:
            report.include_changes[relative] = [f"{old} -> {new}"
                                                for old, new in rewrite.rewritten]
        for line in rewrite.long_lines:
            report.warnings.append(f"{relative}: include path longer than 80 "
                                   f"characters: {line}")
    if missing:
        report.warnings.append("Include files not found: " + ", ".join(missing)
                               + ". Add the folder that holds them as a model folder.")

    sim.update_info(
        simulation_dir=str(Path(simulation_dir).resolve()),
        main_keyword=copied[main_keyword].relative_to(sim.root).as_posix(),
        original_main_keyword=str(main_keyword),
        model_dirs=[str(Path(d)) for d in model_dirs],
        environment_keys={copied[p].relative_to(sim.root).as_posix(): str(p)
                          for p in environment},
        model_files_referenced=[str(p) for p in model_files],
        keys_copied=_dt.datetime.now().isoformat(timespec="seconds"),
    )
    return report
