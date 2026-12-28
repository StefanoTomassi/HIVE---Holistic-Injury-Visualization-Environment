"""Generic export of Dynasaur time series for every binout channel group.

The GUI dictionary (:mod:`core.io.dynasaur_dictionary`) lists the selectable
channels per output group. This module maps each group onto the Dynasaur
object type that reads its binout file, discovers the entities (nodes, parts,
contacts, ...) that the simulation actually wrote, generates the Dynasaur
object/calculation-procedure definition files and runs the
:class:`DataVisualizationController` to export the requested time series.

Entity discovery is hybrid:

* ``keyword`` groups parse their IDs and names from LS-DYNA keyword cards
  (e.g. ``*DATABASE_HISTORY_NODE_ID``), like the original Nodout export.
* ``binout`` groups read the IDs (and legends, when present) directly from
  the binout file, so no keyword file is required.
* ``global`` groups (Glstat) expose a single fixed entity with ID 0.

Groups that Dynasaur 1.3.53 cannot serve are marked ``unsupported`` with a
human-readable reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from core.io.create_criteria import write_criteria_file
from core.io.create_objects import write_object_file
from core.io.dynasaur_compat import enable_rcforc_resultant_force
from core.io.hive_folder import run_folder_for
from core.io.keyword_reader import (
    get_dyna_history_node_id,
    read_keywords,
    resolve_include_files,
)

# dynasaur and lasso are imported lazily on first use: dynasaur 1.3.53
# requires an older scipy than some HIVE environments provide, and the pure
# definition-building logic should stay importable without them. Both names
# are module-level so tests can replace them with fakes.
Binout = None
DataVisualizationController = None


def _binout_reader(source: str) -> Binout:
    """Open a lasso binout reader, importing lasso on first use."""
    global Binout
    if Binout is None:
        from lasso.dyna.Binout import Binout as binout_class

        Binout = binout_class
    return Binout(source)


def _data_visualization_controller(**kwargs) -> DataVisualizationController:
    """Create the Dynasaur controller, importing dynasaur on first use."""
    global DataVisualizationController
    if DataVisualizationController is None:
        from dynasaur.plugins.data_visualization_controller import (
            DataVisualizationController as controller_class,
        )

        DataVisualizationController = controller_class
    return DataVisualizationController(**kwargs)

# Legend entries in the binout are fixed-width 80-character strings, the same
# convention Dynasaur's own Helpers.create_default_object_definitions uses.
_LEGEND_WIDTH = 80


@dataclass(frozen=True)
class GroupSpec:
    """How one dictionary group maps onto Dynasaur object definitions.

    Attributes:
        dynasaur_type: Object type written to the object .def file and
            referenced by the data-visualization vectors.
        id_source: ``"keyword"`` (IDs parsed from keyword cards),
            ``"binout"`` (IDs read from the binout file), ``"global"``
            (single fixed entity) or ``"unsupported"``.
        keyword_card: Card prefix parsed when ``id_source == "keyword"``.
        binout_roots: Candidate root paths searched for the ID channel when
            ``id_source == "binout"``; the first path containing
            ``ids_name`` wins.
        ids_name: Name of the ID channel inside the binout path.
        id_transform: Optional post-processing of raw binout IDs.
            ``"rcforc_ms"`` replicates the master/slave suffixes Dynasaur
            applies to rcforc IDs (``"1000m"``, ``"1000s"``, ...).
        single_entity: Keep only the first discovered entity. Used for
            Dynasaur classes that cannot serve per-entity data (Sleout
            always returns the first data column).
        unsupported_reason: Explanation shown when the group is requested.
    """

    dynasaur_type: str = ""
    id_source: str = "binout"
    keyword_card: str = ""
    binout_roots: Tuple[Tuple[str, ...], ...] = ()
    ids_name: str = "ids"
    id_transform: str = ""
    single_entity: bool = False
    unsupported_reason: str = ""


def _unsupported(reason: str) -> GroupSpec:
    return GroupSpec(id_source="unsupported", unsupported_reason=reason)


GROUP_SPECS: Dict[str, GroupSpec] = {
    "DEFFOrc": GroupSpec(
        dynasaur_type="DISCRETE",
        binout_roots=(("deforc",),),
    ),
    "RBDout": _unsupported(
        "the Dynasaur 1.3.53 RBDout class is not wired to a data container; "
        "use the 'RigidBody' group (rbdout file) instead"
    ),
    "BDNout": _unsupported(
        "the Dynasaur 1.3.53 BDNout class is not wired to a data container; "
        "use the 'BoundaryCondition' group (bndout file) instead"
    ),
    "Disbout": GroupSpec(
        dynasaur_type="DISBOUT",
        binout_roots=(("disbout",),),
        ids_name="nelb",
    ),
    "PartDisbout": _unsupported(
        "Dynasaur 1.3.53 flattens per-part disbout element data into a "
        "single vector, which produces invalid time series; use the "
        "'Disbout' group for per-element data instead"
    ),
    "Elout": GroupSpec(
        dynasaur_type="ELEMENT",
        id_source="keyword",
        keyword_card="*DATABASE_HISTORY_BEAM_ID",
    ),
    "Abstat": GroupSpec(
        dynasaur_type="AIRBAG",
        binout_roots=(("abstat",),),
    ),
    "AbstatCPM": GroupSpec(
        dynasaur_type="AIRBAG_CPM",
        binout_roots=(("abstat_cpm",), ("abstat_pbm",)),
    ),
    "Glstat": GroupSpec(
        dynasaur_type="ENERGY_GLOBAL",
        id_source="global",
    ),
    "Matsum": GroupSpec(
        dynasaur_type="ENERGY_PART",
        binout_roots=(("matsum",),),
    ),
    "RigidBody": GroupSpec(
        dynasaur_type="RIGID_BODY",
        binout_roots=(("rbdout",),),
    ),
    "BoundaryCondition": GroupSpec(
        dynasaur_type="BOUNDARY_CONDITION",
        binout_roots=(("bndout",), ("bdnout",)),
    ),
    "Nodout": GroupSpec(
        dynasaur_type="NODE",
        id_source="keyword",
        keyword_card="*DATABASE_HISTORY_NODE_ID",
    ),
    "JointForc": GroupSpec(
        dynasaur_type="JOINT",
        binout_roots=(("jntforc", "joints"), ("jntforc",)),
    ),
    "JointType": GroupSpec(
        dynasaur_type="JOINT_TYPE",
        binout_roots=(("jntforc", "type1"), ("jntforc",)),
    ),
    "RCForc": GroupSpec(
        dynasaur_type="CONTACT",
        binout_roots=(("rcforc",),),
        id_transform="rcforc_ms",
    ),
    "SBTout": GroupSpec(
        dynasaur_type="SEAT_BELT",
        id_source="keyword",
        keyword_card="*DATABASE_HISTORY_SEATBELT_ID",
    ),
    "SlipringOut": GroupSpec(
        dynasaur_type="SLIP_RING",
        id_source="keyword",
        keyword_card="*DATABASE_HISTORY_SEATBELT_SLIPRING_ID",
    ),
    "RetractorOut": GroupSpec(
        dynasaur_type="RETRACTOR",
        id_source="keyword",
        keyword_card="*DATABASE_HISTORY_SEATBELT_RETRACTOR_ID",
    ),
    "Secforc": GroupSpec(
        dynasaur_type="CROSS_SECTION",
        binout_roots=(("secforc",),),
    ),
    "Sleout": GroupSpec(
        dynasaur_type="SLEOUT",
        binout_roots=(("sleout",),),
        single_entity=True,
    ),
}

@dataclass
class TimeSeriesExportResult:
    """Outcome of one time-series export run."""

    csv_path: Path
    object_definition_path: Path
    criteria_definition_path: Path
    entity_counts: Dict[str, int]
    failed_visualizations: List[str]


def discover_keyword_entities(
    spec: GroupSpec,
    cards: Mapping[str, Sequence[str]],
) -> Dict[str, int]:
    """Parse entity names and IDs from the keyword cards of one group.

    Args:
        spec: Group specification with ``id_source == "keyword"``.
        cards: Keyword cards returned by :func:`read_keywords`.

    Returns:
        Mapping from entity name to integer entity ID.
    """
    entities: Dict[str, int] = {}
    for card, lines in cards.items():
        if not card.startswith(spec.keyword_card):
            continue
        nonempty_lines = [line for line in lines if line.strip()]
        for name, entity_id in get_dyna_history_node_id(nonempty_lines).items():
            entities[name] = int(entity_id)
    return entities


def _read_directory_listing(binout: Binout, path: Sequence[str]) -> Optional[List[str]]:
    """Return the sub-directory names at ``path``, or None for leaf data."""
    try:
        elements = binout.read(*path)
    except Exception:
        return None
    if isinstance(elements, list):
        return list(elements)
    return None


def _search_ids_path(
    binout: Binout,
    path: List[str],
    ids_name: str,
    max_depth: int = 8,
) -> Optional[List[str]]:
    """Recursively find the binout path that contains the ``ids_name`` channel."""
    elements = _read_directory_listing(binout, path)
    if elements is None:
        return None
    if ids_name in elements:
        return path
    if len(path) >= max_depth:
        return None
    for element in elements:
        found = _search_ids_path(binout, path + [element], ids_name, max_depth)
        if found is not None:
            return found
    return None


def find_ids_path(
    binout: Binout,
    spec: GroupSpec,
) -> Optional[List[str]]:
    """Find the binout path holding the ID channel for one group."""
    for root in spec.binout_roots:
        path = _search_ids_path(binout, list(root), spec.ids_name)
        if path is not None:
            return path
    return None


def _read_raw_ids(binout: Binout, path: Sequence[str], ids_name: str) -> np.ndarray:
    """Read the ID channel, mirroring Dynasaur's base __init_data__ flattening."""
    raw = np.asarray(binout.read(*path, ids_name))
    if raw.ndim > 1:
        raw = raw[0]
    return raw.flatten()


def _read_legends(
    binout: Binout,
    path: Sequence[str],
    expected_count: int,
) -> Optional[List[str]]:
    """Read fixed-width legend names; return None when unusable."""
    try:
        legend = binout.read(*path, "legend")
    except Exception:
        return None
    if isinstance(legend, np.ndarray):
        legend = legend.flatten()
        if legend.size == 0:
            return None
        if isinstance(legend[0], (str, bytes)):
            names = [
                (item.decode() if isinstance(item, bytes) else str(item)).strip()
                for item in legend
            ]
        else:
            return None
    elif isinstance(legend, str):
        names = [
            legend[index : index + _LEGEND_WIDTH].strip()
            for index in range(0, len(legend), _LEGEND_WIDTH)
        ]
    else:
        return None
    names = [name for name in names if name]
    if len(names) != expected_count:
        return None
    return names


def discover_binout_entities(
    spec: GroupSpec,
    binout: Binout,
    group_name: str,
) -> Dict[str, Union[int, str]]:
    """Read entity names and IDs for one group directly from the binout.

    Args:
        spec: Group specification with ``id_source == "binout"``.
        binout: Open lasso binout reader.
        group_name: Dictionary group name, used in error messages.

    Returns:
        Mapping from entity name to entity ID. IDs are integers, except for
        groups with the ``rcforc_ms`` transform whose IDs are strings such
        as ``"1000m"``.

    Raises:
        ValueError: When no ID channel for the group exists in the binout.
    """
    path = find_ids_path(binout, spec)
    if path is None:
        raise ValueError(
            f"No '{spec.ids_name}' channel found in the binout for group "
            f"'{group_name}'; the simulation may not write this output."
        )

    raw_ids = _read_raw_ids(binout, path, spec.ids_name)
    if raw_ids.size == 0:
        raise ValueError(
            f"The binout contains no entities for group '{group_name}'."
        )

    ids: List[Union[int, str]] = [int(value) for value in raw_ids]
    if spec.id_transform == "rcforc_ms":
        # Replicates Dynasaur's RCForc.__init_data__: even positions are
        # master sides ("m"), odd positions slave sides ("s").
        ids = [
            f"{int(value)}s" if index % 2 else f"{int(value)}m"
            for index, value in enumerate(raw_ids)
        ]

    if spec.single_entity:
        ids = ids[:1]

    legends = _read_legends(binout, path, len(ids))
    entities: Dict[str, Union[int, str]] = {}
    for index, entity_id in enumerate(ids):
        if legends is not None:
            entity_name = legends[index]
        else:
            entity_name = str(entity_id)
        name = entity_name
        if name in entities:
            name = f"{entity_name}_{entity_id}"
        entities[name] = entity_id
    return entities


def build_time_series_definitions(
    selected_groups: Mapping[str, Sequence[str]],
    entities_per_group: Mapping[str, Mapping[str, Union[int, str]]],
) -> Tuple[List[dict], List[dict], List[dict]]:
    """Build Dynasaur object and data-visualization definitions.

    Args:
        selected_groups: Mapping from group name to requested channels.
        entities_per_group: Mapping from group name to entity name/ID mapping.

    Returns:
        A tuple ``(objects, definitions, commands)``: the object definitions
        for the object .def file, the data-visualization definitions for the
        calculation-procedure .def file, and the controller commands (one per
        entity/channel combination).
    """
    objects: List[dict] = []
    definitions: List[dict] = []
    commands: List[dict] = []
    for group, channels in selected_groups.items():
        spec = GROUP_SPECS[group]
        for entity_name, entity_id in entities_per_group[group].items():
            # Object names are prefixed with the group so that names stay
            # unique across Dynasaur data containers that share one binout
            # file (e.g. SEAT_BELT/SLIP_RING/RETRACTOR all read sbtout).
            object_name = f"{group}__{entity_name}"
            objects.append(
                {
                    "type": spec.dynasaur_type,
                    "name": object_name,
                    "id": [entity_id],
                }
            )
            for channel in channels:
                visualization_name = f"{entity_name}__{channel}"
                definitions.append(
                    {
                        "name": visualization_name,
                        "part_of": group,
                        "x": {
                            "type": spec.dynasaur_type,
                            "ID": object_name,
                            "array": ["(0, time)"],
                        },
                        "y": {
                            "type": spec.dynasaur_type,
                            "ID": object_name,
                            "array": [f"(0, {channel})"],
                        },
                    }
                )
                commands.append(
                    {
                        "visualization": f"{group}_{visualization_name}",
                        "x_label": "time [ms]",
                        "y_label": channel,
                    }
                )
    return objects, definitions, commands


def _validate_selected_groups(
    selected_groups: Mapping[str, Sequence[str]],
) -> Dict[str, List[str]]:
    """Normalize and validate the requested groups and channels."""
    normalized = {
        group: list(dict.fromkeys(channels))
        for group, channels in selected_groups.items()
        if channels
    }
    if not normalized:
        raise ValueError("At least one channel must be selected.")

    unknown = [group for group in normalized if group not in GROUP_SPECS]
    if unknown:
        raise ValueError(f"Unknown Dynasaur groups: {', '.join(unknown)}.")

    unsupported = [
        group
        for group in normalized
        if GROUP_SPECS[group].id_source == "unsupported"
    ]
    if unsupported:
        reasons = "; ".join(
            f"'{group}': {GROUP_SPECS[group].unsupported_reason}"
            for group in unsupported
        )
        raise ValueError(
            f"Groups not supported by Dynasaur 1.3.53 — {reasons}. "
            "Clear these selections and request the data again."
        )
    return normalized


def export_time_series_data(
    simulation_files_dir: Union[Path, str],
    keyword_files: Optional[Sequence[Union[Path, str]]],
    selected_groups: Mapping[str, Sequence[str]],
) -> TimeSeriesExportResult:
    """Export the requested channel time series from an LS-DYNA simulation.

    Args:
        simulation_files_dir: Folder containing the ``binout*`` files. HIVE's
            own run folder is created next to it (see
            :mod:`core.io.hive_folder`): the generated Dynasaur definition
            files go to ``_env/<date_time>`` and the exported CSV to
            ``data/processed``; earlier outputs are archived to
            ``data/processed/_previous``.
        keyword_files: Keyword files parsed for ``keyword``-sourced groups.
            May be empty when only binout/global groups are requested.
        selected_groups: Mapping from dictionary group name to the list of
            requested channel names.

    Returns:
        A :class:`TimeSeriesExportResult` with the produced file paths, the
        number of exported entities per group and the visualizations that
        produced no data.

    Raises:
        ValueError: For unknown, unsupported or empty selections, and when
            no entities can be discovered for a requested group.
        RuntimeError: When Dynasaur produces no output at all.
    """
    selected = _validate_selected_groups(selected_groups)
    simulation_dir = Path(simulation_files_dir)

    # *INCLUDE cards are resolved here so every caller (GUI or script)
    # automatically reads the whole keyword deck.
    keyword_files = resolve_include_files(keyword_files or [])

    # Card counters restart in every keyword file, so cards are kept per
    # file instead of being merged into one dictionary.
    keyword_cards = [
        read_keywords(str(keyword_file)) for keyword_file in keyword_files
    ]

    binout: Optional[Binout] = None
    if any(GROUP_SPECS[group].id_source == "binout" for group in selected):
        binout = _binout_reader(str(simulation_dir / "binout*"))

    entities_per_group: Dict[str, Mapping[str, Union[int, str]]] = {}
    for group in selected:
        spec = GROUP_SPECS[group]
        if spec.id_source == "keyword":
            entities: Dict[str, Union[int, str]] = {}
            for cards in keyword_cards:
                entities.update(discover_keyword_entities(spec, cards))
            if not entities:
                raise ValueError(
                    f"No entities found for group '{group}' in the selected "
                    f"keyword files (expected card {spec.keyword_card})."
                )
        elif spec.id_source == "global":
            # Glstat has no IDs in the binout; Dynasaur exposes it as the
            # single entity with ID 0.
            entities = {"global": 0}
        else:
            assert binout is not None
            entities = discover_binout_entities(spec, binout, group)
        entities_per_group[group] = entities

    objects, definitions, commands = build_time_series_definitions(
        selected, entities_per_group
    )

    folder = run_folder_for(simulation_dir)
    folder.archive_outputs()
    definitions_dir = folder.definition_dir()
    destination = folder.processed
    object_definition = definitions_dir / "object_definition_time_series.def"
    criteria_definition = definitions_dir / "criteria_definition_time_series.def"
    write_object_file(dir=object_definition, objects=objects)
    write_criteria_file(
        dir=criteria_definition,
        data_visualization=definitions,
        criteria=[],
    )

    if "RCForc" in selected:
        enable_rcforc_resultant_force()

    controller = _data_visualization_controller(
        calculation_procedure_def_file=str(criteria_definition),
        object_def_file=str(object_definition),
        data_source=str(simulation_dir / "binout*"),
    )

    failed_visualizations: List[str] = []
    for command in commands:
        try:
            controller.calculate(command)
        except Exception:
            failed_visualizations.append(command["visualization"])
            continue
        data = controller.get_data()
        part_of, _, visualization = command["visualization"].partition("_")
        if visualization not in data.get(part_of, {}):
            failed_visualizations.append(command["visualization"])

    destination.mkdir(parents=True, exist_ok=True)
    csv_path = destination / "time_series_channels.csv"
    controller.write_CSV(str(destination), filename=csv_path.name)

    if not csv_path.is_file():
        detail = ""
        if failed_visualizations:
            detail = "; failed visualizations: " + ", ".join(
                failed_visualizations[:10]
            )
        raise RuntimeError(
            f"Dynasaur produced no data for the requested channels{detail}."
        )

    return TimeSeriesExportResult(
        csv_path=csv_path,
        object_definition_path=object_definition,
        criteria_definition_path=criteria_definition,
        entity_counts={
            group: len(entities) for group, entities in entities_per_group.items()
        },
        failed_visualizations=failed_visualizations,
    )
