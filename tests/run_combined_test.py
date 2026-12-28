"""Unit tests for the combined time-series export + criteria run."""

import json
from pathlib import Path

import pytest

import core.io.export_time_series as ets
import core.io.run_combined as combined
import core.io.run_criteria as rc
from core.io.run_combined import _merge_objects, run_export_and_criteria
from core.io.run_criteria import (
    ChannelRef,
    channel_node,
    channel_object_entry,
    channel_object_name,
    function_node,
)


HEAD_REF = ChannelRef("Nodout", "HE-Head-CoG", 1090010, "x_acceleration")


def _channel_objects(*refs):
    return {channel_object_name(ref): channel_object_entry(ref) for ref in refs}


def _entry(name="hic", part_of="HEAD", type_of_criteria="injury", ref=HEAD_REF):
    return {
        "name": name,
        "part_of": part_of,
        "type_of_criteria": type_of_criteria,
        "function": function_node("max", {"data_vector": channel_node(ref)})[
            "function"
        ],
    }


class FakeVisualizationController:
    """Stand-in for dynasaur's DataVisualizationController."""

    instances = []

    def __init__(self, calculation_procedure_def_file, object_def_file, data_source):
        self.calculation_procedure_def_file = calculation_procedure_def_file
        self.object_def_file = object_def_file
        self.data_source = data_source
        self.calculated = []
        self.data = {}
        FakeVisualizationController.instances.append(self)

    def calculate(self, command):
        self.calculated.append(command)
        visualization = command["visualization"]
        part_of, _, name = visualization.partition("_")
        self.data.setdefault(part_of, {})[name] = {
            "X": [0.0, 1.0],
            "Y": [2.0, 3.0],
        }

    def get_data(self):
        return self.data

    def write_CSV(self, directory, filename=None):
        path = Path(directory) / (filename or "out.csv")
        path.write_text("x;y\n0;2\n1;3\n", encoding="utf-8")


class FakeCriteriaController:
    """Stand-in for dynasaur's CriteriaController."""

    instances = []

    def __init__(
        self,
        calculation_procedure_def_file,
        object_def_file,
        data_source,
        volume_def_file=None,
    ):
        self.calculation_procedure_def_file = calculation_procedure_def_file
        self.object_def_file = object_def_file
        self.data_source = data_source
        self.volume_def_file = volume_def_file
        self.commands = []
        self.data = {}
        FakeCriteriaController.instances.append(self)

    def calculate(self, command):
        self.commands.append(command)
        key = command["criteria"]
        definition = json.loads(
            Path(self.calculation_procedure_def_file).read_text(encoding="utf-8")
        )
        criteria = next(item["CRITERIA"] for item in definition if "CRITERIA" in item)
        entry = next(
            item
            for item in criteria
            if f"{item['part_of']}_{item['name']}" == key
        )
        self.data.setdefault(entry["part_of"], {}).setdefault(
            entry["type_of_criteria"], {}
        )[entry["name"]] = {"Value": 42.0, "unit": "dimensionless"}

    def get_data(self):
        return self.data

    def write_CSV(self, directory, filename=None):
        path = Path(directory) / (filename or "out.csv")
        path.write_text("part_of;type;name\nunit;value\n", encoding="utf-8")


def _write_keyword_file(directory: Path, nodes=(("1090010", "HE-Head-CoG"),)) -> Path:
    lines = ["*KEYWORD", "*DATABASE_HISTORY_NODE_ID"]
    lines += [f"   {node_id}{name}" for node_id, name in nodes]
    keyword_file = directory / "model.k"
    keyword_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return keyword_file


def _patch_controllers(monkeypatch):
    monkeypatch.setattr(ets, "DataVisualizationController", FakeVisualizationController)
    monkeypatch.setattr(rc, "CriteriaController", FakeCriteriaController)
    monkeypatch.setattr(combined, "enable_rcforc_resultant_force", lambda: None)
    FakeVisualizationController.instances.clear()
    FakeCriteriaController.instances.clear()


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_combined_rejects_empty_input(tmp_path):
    with pytest.raises(ValueError, match="at least one time series"):
        run_export_and_criteria(tmp_path, [], {}, {}, [], [])


def test_combined_rejects_empty_channel_lists(tmp_path):
    with pytest.raises(ValueError, match="At least one channel"):
        run_export_and_criteria(tmp_path, [], {"Nodout": []}, {}, [], [])


def test_combined_rejects_unknown_group(tmp_path):
    with pytest.raises(ValueError, match="Unknown Dynasaur groups"):
        run_export_and_criteria(tmp_path, [], {"Nope": ["x"]}, {}, [], [])


def test_merge_objects_deduplicates_identical_entries():
    obj = {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [1090010]}
    assert _merge_objects([obj], [dict(obj)]) == [obj]


def test_merge_objects_rejects_conflicting_entries():
    first = {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [1090010]}
    second = {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [5]}
    with pytest.raises(ValueError, match="defined differently"):
        _merge_objects([first], [second])


# ---------------------------------------------------------------------------
# Single-flow runs
# ---------------------------------------------------------------------------


def test_combined_time_series_only(tmp_path, monkeypatch):
    _patch_controllers(monkeypatch)
    keyword_file = _write_keyword_file(
        tmp_path, nodes=(("1090010", "HE-Head-CoG"), ("2091010", "NE-C1_COG"))
    )
    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    result = run_export_and_criteria(
        simulation_files_dir=simulation_dir,
        keyword_files=[keyword_file],
        selected_groups={"Nodout": ["x_displacement"], "Glstat": ["kinetic_energy"]},
        channel_objects={},
        part_objects=[],
        criteria=[],
    )

    assert result.time_series_csv_path.is_file()
    assert result.time_series_csv_path.name == "time_series_channels.csv"
    assert result.time_series_csv_path.parent.name == "processed"
    assert result.criteria_csv_path is None
    assert result.entity_counts == {"Nodout": 2, "Glstat": 1}
    assert result.failed_visualizations == []
    assert result.results == []
    assert result.failed == []

    # One shared pair of definition files in _env/<date_time>.
    assert result.object_definition_path.name == "object_definition.def"
    assert result.criteria_definition_path.name == "criteria_definition.def"
    assert result.object_definition_path.parent == result.criteria_definition_path.parent
    assert result.object_definition_path.parent.parent.name == "_env"

    objects = json.loads(result.object_definition_path.read_text())["OBJECTS"]
    assert {item["type"] for item in objects} == {"NODE", "ENERGY_GLOBAL"}
    definition = json.loads(result.criteria_definition_path.read_text())
    assert next(item["CRITERIA"] for item in definition if "CRITERIA" in item) == []
    visualizations = next(
        item["DATA VISUALIZATION"] for item in definition if "DATA VISUALIZATION" in item
    )
    assert len(visualizations) == 3

    controller = FakeVisualizationController.instances[0]
    assert len(controller.calculated) == 3
    assert controller.calculation_procedure_def_file == str(
        result.criteria_definition_path
    )
    assert controller.object_def_file == str(result.object_definition_path)
    assert FakeCriteriaController.instances == []


def test_combined_criteria_only(tmp_path, monkeypatch):
    _patch_controllers(monkeypatch)
    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    result = run_export_and_criteria(
        simulation_files_dir=simulation_dir,
        keyword_files=[],
        selected_groups={},
        channel_objects=_channel_objects(HEAD_REF),
        part_objects=[],
        criteria=[_entry()],
        t_start=10.0,
        t_end=200.0,
    )

    assert result.criteria_csv_path.is_file()
    assert result.criteria_csv_path.name == "criteria_results.csv"
    assert result.criteria_csv_path.parent.name == "processed"
    assert result.time_series_csv_path is None
    assert [item.name for item in result.results] == ["hic"]
    assert result.results[0].value == 42.0
    assert result.failed == []

    objects = json.loads(result.object_definition_path.read_text())["OBJECTS"]
    assert objects == [
        {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [1090010]}
    ]
    definition = json.loads(result.criteria_definition_path.read_text())
    criteria = next(item["CRITERIA"] for item in definition if "CRITERIA" in item)
    assert [item["name"] for item in criteria] == ["hic"]
    assert next(
        item["DATA VISUALIZATION"] for item in definition if "DATA VISUALIZATION" in item
    ) == []

    controller = FakeCriteriaController.instances[0]
    assert controller.commands == [
        {"criteria": "HEAD_hic", "t_start": 10.0, "t_end": 200.0}
    ]
    assert controller.calculation_procedure_def_file == str(
        result.criteria_definition_path
    )
    assert controller.object_def_file == str(result.object_definition_path)
    assert FakeVisualizationController.instances == []


# ---------------------------------------------------------------------------
# Combined run
# ---------------------------------------------------------------------------


def test_combined_run_shares_one_definition_pair(tmp_path, monkeypatch):
    """Both flows write one OBJECTS file and one procedure file with both sections."""
    _patch_controllers(monkeypatch)
    # The keyword deck and the criteria channel reference the same node, so
    # the object definitions of the two flows are identical and merge into one.
    keyword_file = _write_keyword_file(tmp_path)
    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    result = run_export_and_criteria(
        simulation_files_dir=simulation_dir,
        keyword_files=[keyword_file],
        selected_groups={"Nodout": ["x_displacement"]},
        channel_objects=_channel_objects(HEAD_REF),
        part_objects=[],
        criteria=[_entry()],
    )

    assert result.time_series_csv_path.is_file()
    assert result.criteria_csv_path.is_file()
    assert result.time_series_csv_path.parent == result.criteria_csv_path.parent
    assert result.time_series_csv_path.parent.name == "processed"
    assert result.failed_visualizations == []
    assert result.failed == []
    assert [item.name for item in result.results] == ["hic"]

    # The shared object file holds the node exactly once (deduplicated).
    objects = json.loads(result.object_definition_path.read_text())["OBJECTS"]
    assert objects == [
        {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [1090010]}
    ]

    # The shared procedure file holds BOTH sections.
    definition = json.loads(result.criteria_definition_path.read_text())
    criteria = next(item["CRITERIA"] for item in definition if "CRITERIA" in item)
    assert [item["name"] for item in criteria] == ["hic"]
    visualizations = next(
        item["DATA VISUALIZATION"] for item in definition if "DATA VISUALIZATION" in item
    )
    assert len(visualizations) == 1
    assert visualizations[0]["part_of"] == "Nodout"

    # Both controllers read the same pair of definition files.
    visualization_controller = FakeVisualizationController.instances[0]
    criteria_controller = FakeCriteriaController.instances[0]
    assert visualization_controller.calculation_procedure_def_file == str(
        result.criteria_definition_path
    )
    assert criteria_controller.calculation_procedure_def_file == str(
        result.criteria_definition_path
    )
    assert visualization_controller.object_def_file == str(
        result.object_definition_path
    )
    assert criteria_controller.object_def_file == str(result.object_definition_path)
    assert visualization_controller.data_source == str(simulation_dir / "binout*")
    assert criteria_controller.data_source == str(simulation_dir / "binout*")


def test_combined_run_rejects_conflicting_object_definitions(tmp_path, monkeypatch):
    """Same object name with different content in the two flows is an error."""
    _patch_controllers(monkeypatch)
    keyword_file = _write_keyword_file(tmp_path)  # node 1090010 HE-Head-CoG
    other_ref = ChannelRef("Nodout", "HE-Head-CoG", 5, "x_acceleration")
    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    with pytest.raises(ValueError, match="defined differently"):
        run_export_and_criteria(
            simulation_files_dir=simulation_dir,
            keyword_files=[keyword_file],
            selected_groups={"Nodout": ["x_displacement"]},
            channel_objects=_channel_objects(other_ref),
            part_objects=[],
            criteria=[_entry(ref=other_ref)],
        )
