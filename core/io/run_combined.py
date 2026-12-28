"""Combined run: export time series and generate criteria in one pass.

The Dynasaur page ends with a single button that triggers both flows. The
definition files are written once, together: one OBJECTS file and one
calculation-procedure file holding **both** the DATA VISUALIZATION and the
CRITERIA sections. Each Dynasaur controller reads only its own section
(``Plugin.get_required_datatypes(name)`` selects CRITERIA or DATA VISUALIZATION),
so both controllers can share the same two files. Outputs go to HIVE's run
folder as usual (:mod:`core.io.hive_folder`).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from core.io import export_time_series as ets
from core.io import run_criteria as rc
from core.io.create_criteria import write_criteria_file
from core.io.create_objects import write_object_file
from core.io.dynasaur_compat import enable_rcforc_resultant_force
from core.io.hive_folder import run_folder_for
from core.io.keyword_reader import read_keywords, resolve_include_files


@dataclass
class CombinedRunResult:
    """Outcome of one combined time-series export + criteria run."""

    run_folder: Path
    object_definition_path: Path
    criteria_definition_path: Path
    time_series_csv_path: Optional[Path]
    criteria_csv_path: Optional[Path]
    entity_counts: Dict[str, int]
    failed_visualizations: List[str]
    results: List[rc.CriterionResult]
    failed: List[Dict[str, str]]


def _merge_objects(*object_lists: Sequence[Mapping[str, Any]]) -> List[dict]:
    """Merge object definitions, deduplicating by name.

    Both flows name objects ``<group>__<entity>``, so an entity used by a
    time series and a criterion yields one identical entry. Raises
    ValueError when the same name is defined with different content.
    """
    merged: Dict[str, dict] = {}
    for objects in object_lists:
        for obj in objects:
            name = obj["name"]
            existing = merged.get(name)
            if existing is None:
                merged[name] = dict(obj)
            elif existing != obj:
                raise ValueError(
                    f"Object {name!r} is defined differently in the time "
                    "series and the criteria."
                )
    return list(merged.values())


def run_export_and_criteria(
    simulation_files_dir: Union[Path, str],
    keyword_files: Optional[Sequence[Union[Path, str]]],
    selected_groups: Mapping[str, Sequence[str]],
    channel_objects: Mapping[str, Mapping[str, Any]],
    part_objects: Sequence[Mapping[str, Any]],
    criteria: Sequence[Mapping[str, Any]],
    t_start: Optional[float] = None,
    t_end: Optional[float] = None,
    volume_def_file: Optional[Union[Path, str]] = None,
) -> CombinedRunResult:
    """Export the selected time series and run the defined criteria together.

    Either input may be empty (time series only or criteria only), but not
    both. The keyword deck is resolved once and shared by both flows.

    Args:
        simulation_files_dir: Folder containing the ``binout*`` files. HIVE's
            run folder is created next to it (:mod:`core.io.hive_folder`).
        keyword_files: Keyword files parsed for ``keyword``-sourced groups.
        selected_groups: Mapping from dictionary group name to requested
            channel names (time-series export); may be empty.
        channel_objects: Mapping of channel object name to OBJECTS entry
            (criteria flow); may be empty.
        part_objects: OBJECTS entries of type ``OBJECT`` (criteria flow).
        criteria: Criteria entries with ``name``, ``part_of``,
            ``type_of_criteria`` and the function tree at the top level.
        t_start: Optional start time for the criteria commands.
        t_end: Optional end time for the criteria commands.
        volume_def_file: Optional volume definition file (needed by csdm).

    Returns:
        A :class:`CombinedRunResult` with the shared definition file paths,
        the produced CSVs, and the failures of both flows.

    Raises:
        ValueError: For empty input, invalid groups or criteria entries, and
            conflicting object definitions.
        RuntimeError: When Dynasaur produces no output file for a flow that
            was requested.
    """
    if not selected_groups and not criteria:
        raise ValueError(
            "Select at least one time series or define at least one criterion."
        )

    simulation_dir = Path(simulation_files_dir)
    selected = ets._validate_selected_groups(selected_groups) if selected_groups else {}

    # The keyword deck is resolved once and shared by both flows.
    resolved_keywords = resolve_include_files(keyword_files or [])
    keyword_cards = [read_keywords(str(keyword_file)) for keyword_file in resolved_keywords]

    # --- time-series entities and definitions ---------------------------------
    ts_objects: List[dict] = []
    ts_definitions: List[dict] = []
    ts_commands: List[dict] = []
    entity_counts: Dict[str, int] = {}
    if selected:
        binout = None
        if any(ets.GROUP_SPECS[group].id_source == "binout" for group in selected):
            binout = ets._binout_reader(str(simulation_dir / "binout*"))
        entities_per_group: Dict[str, Mapping[str, Union[int, str]]] = {}
        for group in selected:
            spec = ets.GROUP_SPECS[group]
            if spec.id_source == "keyword":
                entities: Dict[str, Union[int, str]] = {}
                for cards in keyword_cards:
                    entities.update(ets.discover_keyword_entities(spec, cards))
                if not entities:
                    raise ValueError(
                        f"No entities found for group '{group}' in the selected "
                        f"keyword files (expected card {spec.keyword_card})."
                    )
            elif spec.id_source == "global":
                entities = {"global": 0}
            else:
                assert binout is not None
                entities = ets.discover_binout_entities(spec, binout, group)
            entities_per_group[group] = entities
            entity_counts[group] = len(entities)
        ts_objects, ts_definitions, ts_commands = ets.build_time_series_definitions(
            selected, entities_per_group
        )

    # --- criteria validation ---------------------------------------------------
    entries: List[dict] = []
    part_object_names = [obj["name"] for obj in part_objects]
    for entry in criteria:
        rc.validate_criterion_entry(entry, channel_objects, part_object_names)
        entries.append(dict(entry))
    criteria_objects = [dict(obj) for obj in channel_objects.values()]
    seen_names = {obj["name"] for obj in criteria_objects}
    for obj in part_objects:
        if obj["name"] in seen_names:
            raise ValueError(f"Duplicate object name {obj['name']!r}.")
        criteria_objects.append(dict(obj))
        seen_names.add(obj["name"])

    # --- one run folder, one shared pair of definition files -------------------
    folder = run_folder_for(simulation_dir)
    folder.archive_outputs()
    definitions_dir = folder.definition_dir()
    destination = folder.processed
    object_definition = definitions_dir / "object_definition.def"
    criteria_definition = definitions_dir / "criteria_definition.def"
    objects = _merge_objects(ts_objects, criteria_objects)
    write_object_file(dir=object_definition, objects=objects)
    write_criteria_file(
        dir=criteria_definition,
        data_visualization=ts_definitions,
        criteria=entries,
    )

    if "RCForc" in selected or any(obj.get("type") == "CONTACT" for obj in objects):
        enable_rcforc_resultant_force()

    # --- time-series export (reads only the DATA VISUALIZATION section) -------
    time_series_csv_path: Optional[Path] = None
    failed_visualizations: List[str] = []
    if ts_commands:
        controller = ets._data_visualization_controller(
            calculation_procedure_def_file=str(criteria_definition),
            object_def_file=str(object_definition),
            data_source=str(simulation_dir / "binout*"),
        )
        for command in ts_commands:
            try:
                controller.calculate(command)
            except Exception:  # noqa: BLE001 - Dynasaur raises various types
                failed_visualizations.append(command["visualization"])
                continue
            data = controller.get_data()
            part_of, _, visualization = command["visualization"].partition("_")
            if visualization not in data.get(part_of, {}):
                failed_visualizations.append(command["visualization"])
        destination.mkdir(parents=True, exist_ok=True)
        time_series_csv_path = destination / "time_series_channels.csv"
        controller.write_CSV(str(destination), filename=time_series_csv_path.name)
        if not time_series_csv_path.is_file():
            raise RuntimeError("Dynasaur produced no time-series output file.")

    # --- criteria (reads only the CRITERIA section) ----------------------------
    results: List[rc.CriterionResult] = []
    failed: List[Dict[str, str]] = []
    criteria_csv_path: Optional[Path] = None
    if entries:
        controller = rc._criteria_controller(
            calculation_procedure_def_file=str(criteria_definition),
            object_def_file=str(object_definition),
            data_source=str(simulation_dir / "binout*"),
            volume_def_file=str(volume_def_file) if volume_def_file else None,
        )
        for entry in entries:
            key = f"{entry['part_of']}_{entry['name']}"
            command: Dict[str, Any] = {"criteria": key}
            if t_start is not None:
                command["t_start"] = t_start
            if t_end is not None:
                command["t_end"] = t_end
            try:
                controller.calculate(command)
            except Exception as error:  # noqa: BLE001 - Dynasaur raises various types
                failed.append({"criteria": key, "reason": str(error)})
        data = controller.get_data() or {}
        for entry in entries:
            key = f"{entry['part_of']}_{entry['name']}"
            stored = (
                data.get(entry["part_of"], {})
                .get(entry["type_of_criteria"], {})
                .get(entry["name"])
            )
            if stored is None:
                if not any(item["criteria"] == key for item in failed):
                    failed.append({
                        "criteria": key,
                        "reason": (
                            "no value stored — check the Dynasaur log (sampling "
                            "frequency mismatch, non-scalar result, unknown channel)"
                        ),
                    })
                continue
            results.append(
                rc.CriterionResult(
                    key=key,
                    name=entry["name"],
                    part_of=entry["part_of"],
                    type_of_criteria=entry["type_of_criteria"],
                    value=stored.get("Value"),
                    unit=str(stored.get("unit", "")),
                )
            )
        destination.mkdir(parents=True, exist_ok=True)
        criteria_csv_path = destination / "criteria_results.csv"
        controller.write_CSV(str(destination), filename=criteria_csv_path.name)
        if not criteria_csv_path.is_file():
            raise RuntimeError("Dynasaur produced no criteria output file.")

    return CombinedRunResult(
        run_folder=folder.root,
        object_definition_path=object_definition,
        criteria_definition_path=criteria_definition,
        time_series_csv_path=time_series_csv_path,
        criteria_csv_path=criteria_csv_path,
        entity_counts=entity_counts,
        failed_visualizations=failed_visualizations,
        results=results,
        failed=failed,
    )
