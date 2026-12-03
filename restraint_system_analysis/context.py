"""Shared inputs and configuration for restraint-system analyses."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class SimulationFiles:
    """Paths belonging to one LS-DYNA simulation.

    Attributes:
        simulation_dir: Run folder containing the ``binout*`` files.
        main_keyword: Main ``.key`` file that was submitted to LS-DYNA.
        model_dirs: Folders searched for ``*INCLUDE`` files whose relative
            paths do not resolve on this machine (e.g. VIVA+ and the cockpit).
        output_dir: Folder for the generated ``.csv`` files (and the ``.def``
            files unless ``definition_dir`` is given).
        definition_dir: Folder for the Dynasaur ``.def`` files; in a HIVE
            working folder this is ``_env/<YYYY-MM-DD_HHMM>``.
        project_root: HIVE study folder (``<workspace>/<study>``) that keeps
            the keys and outputs of this run (see ``core.project``); ``None``
            writes to ``<run>/hive_restraint``.
        run_name: Name of the run's folder in the study
            (``<YYYY-MM-DD>_<simulation>``).
        reuse_results: Load earlier results of the same run instead of
            running Dynasaur again, when they still match the run's files.
        keep_outputs: Keep the run's binout files and d3hsp in its
            HIVE folder (see ``kept_outputs``).
        run_folder: The run's own folder, set when ``simulation_dir`` is the
            folder of the kept outputs; it may be cleaned up or gone.
    """

    simulation_dir: Path
    main_keyword: Optional[Path] = None
    model_dirs: Tuple[Path, ...] = field(default_factory=tuple)
    keyword_files: Tuple[Path, ...] = field(default_factory=tuple)
    binout_files: Tuple[Path, ...] = field(default_factory=tuple)
    d3plot_files: Tuple[Path, ...] = field(default_factory=tuple)
    output_dir: Optional[Path] = None
    definition_dir: Optional[Path] = None
    project_root: Optional[Path] = None
    run_name: Optional[str] = None
    reuse_results: bool = True
    keep_outputs: bool = False
    run_folder: Optional[Path] = None

    @property
    def data_source(self) -> str:
        """Glob pattern used by Dynasaur to read the binout files."""
        return str(self.simulation_dir / "binout*")

    @property
    def resolved_output_dir(self) -> Path:
        """Output folder, defaulting to ``<run>/hive_restraint``."""
        return self.output_dir or (self.simulation_dir / "hive_restraint")

    @property
    def resolved_definition_dir(self) -> Path:
        """Folder for the ``.def`` files, defaulting to the output folder."""
        return self.definition_dir or self.resolved_output_dir


@dataclass(frozen=True)
class AnalysisPlan:
    """Select the analysis areas to run for one simulation."""

    seatbelt: bool = True
    airbag: bool = True  # runs only when the binout has abstat
    hbm: bool = True
    vehicle_parts: bool = False
    #: Simulation quality check (energy balance, hourglass, added mass).
    quality: bool = True


@dataclass(frozen=True)
class IdOffsets:
    """ID offsets applied by ``*INCLUDE_TRANSFORM`` (accumulated when nested)."""

    node: int = 0
    element: int = 0
    part: int = 0
    material: int = 0
    set: int = 0
    function: int = 0
    define: int = 0

    def __add__(self, other: "IdOffsets") -> "IdOffsets":
        return IdOffsets(
            node=self.node + other.node,
            element=self.element + other.element,
            part=self.part + other.part,
            material=self.material + other.material,
            set=self.set + other.set,
            function=self.function + other.function,
            define=self.define + other.define,
        )


@dataclass(frozen=True)
class ResolvedInclude:
    """One keyword file of the model, with the offsets that apply to it."""

    path: Path
    offsets: IdOffsets
    depth: int


@dataclass
class HbmModel:
    """Named HBM entities with their IDs as seen in this run's binout.

    All IDs already include the ``*INCLUDE_TRANSFORM`` offsets.
    """

    nodes: Dict[str, int] = field(default_factory=dict)
    parts: Dict[str, int] = field(default_factory=dict)
    part_groups: Dict[str, List[int]] = field(default_factory=dict)
    beam_sets: Dict[str, List[int]] = field(default_factory=dict)
    offsets: IdOffsets = field(default_factory=IdOffsets)
    files: List[ResolvedInclude] = field(default_factory=list)
    missing_includes: List[str] = field(default_factory=list)
    #: Occupant age from the HBM's ``*PARAMETER AGE`` (VIVA+ sets the rib
    #: material from it); None when the model does not define one.
    age: Optional[float] = None
    #: HBM ID file (``00_vivaplus_IDs.def``) used for the part groups, if found.
    ids_def: Optional[Path] = None


@dataclass(frozen=True)
class CriterionStatus:
    """Whether a criterion could be evaluated with this run's outputs."""

    name: str
    region: str
    available: bool
    missing_reason: str = ""
