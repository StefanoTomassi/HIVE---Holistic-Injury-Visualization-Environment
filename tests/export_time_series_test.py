"""Unit tests for the generic Dynasaur time-series export."""

import json
from pathlib import Path

import numpy as np
import pytest

import core.io.export_time_series as export_module
from core.io.dynasaur_dictionary import load_dynasaur_dictionary
from core.io.export_time_series import (
    GROUP_SPECS,
    GroupSpec,
    build_time_series_definitions,
    discover_binout_entities,
    discover_keyword_entities,
    export_time_series_data,
    find_ids_path,
)


class FakeBinout:
    """Mimics lasso.dyna.Binout.read for directory listings and channels.

    Nested dicts represent binout directories (read returns the key list),
    every other value is returned as-is (leaf channel data).
    """

    def __init__(self, tree):
        self.tree = tree

    def read(self, *path):
        node = self.tree
        for part in path:
            if not isinstance(node, dict) or part not in node:
                raise KeyError(part)
            node = node[part]
        if isinstance(node, dict):
            return list(node.keys())
        return node


class FakeController:
    """Stand-in for DataVisualizationController."""

    instances = []

    def __init__(self, calculation_procedure_def_file, object_def_file, data_source):
        self.calculation_procedure_def_file = calculation_procedure_def_file
        self.object_def_file = object_def_file
        self.data_source = data_source
        self.calculated = []
        self.data = {}
        FakeController.instances.append(self)

    def calculate(self, command):
        self.calculated.append(command)
        visualization = command["visualization"]
        if "fail_channel" in visualization:
            return
        part_of, _, name = visualization.partition("_")
        self.data.setdefault(part_of, {})[name] = {"X": [0.0, 1.0], "Y": [2.0, 3.0]}

    def get_data(self):
        return self.data

    def write_CSV(self, directory, filename=None):
        path = Path(directory) / (filename or "out.csv")
        path.write_text("x;y\n0;2\n1;3\n", encoding="utf-8")


def test_every_dictionary_group_has_a_spec():
    dictionary = load_dynasaur_dictionary()
    assert set(GROUP_SPECS) == set(dictionary)


def test_unsupported_groups_carry_a_reason():
    for group in ("RBDout", "BDNout", "PartDisbout"):
        spec = GROUP_SPECS[group]
        assert spec.id_source == "unsupported"
        assert spec.unsupported_reason
    supported = [
        group
        for group, spec in GROUP_SPECS.items()
        if spec.id_source != "unsupported"
    ]
    assert "Nodout" in supported
    assert "Glstat" in supported
    assert "Matsum" in supported


def test_discover_keyword_entities_reads_history_cards():
    spec = GROUP_SPECS["Nodout"]
    cards = {
        "*KEYWORD_1": [],
        "*DATABASE_HISTORY_NODE_ID_1": [
            "   1090010HE-Head-CoG-Accelerometer-Global",
            "",
            "   2091010NE-C1_COG",
        ],
        "*DATABASE_HISTORY_NODE_ID_2": ["   2091020NE-C2_COG"],
        "*DATABASE_HISTORY_BEAM_ID_1": ["   2116298-Muscle-Iliocostalis"],
    }
    entities = discover_keyword_entities(spec, cards)
    assert entities == {
        "HE-Head-CoG-Accelerometer-Global": 1090010,
        "NE-C1_COG": 2091010,
        "NE-C2_COG": 2091020,
    }


def test_discover_keyword_entities_seatbelt_cards():
    cards = {
        "*DATABASE_HISTORY_SEATBELT_ID_1": ["         1belt_driver"],
        "*DATABASE_HISTORY_SEATBELT_SLIPRING_ID_1": ["         2ring_left"],
        "*DATABASE_HISTORY_SEATBELT_RETRACTOR_ID_1": ["         3retractor_left"],
    }
    assert discover_keyword_entities(GROUP_SPECS["SBTout"], cards) == {
        "belt_driver": 1
    }
    assert discover_keyword_entities(GROUP_SPECS["SlipringOut"], cards) == {
        "ring_left": 2
    }
    assert discover_keyword_entities(GROUP_SPECS["RetractorOut"], cards) == {
        "retractor_left": 3
    }


def test_find_ids_path_top_level_and_nested():
    binout = FakeBinout(
        {
            "nodout": {"ids": np.array([1]), "time": np.array([0.0])},
            "jntforc": {
                "joints": {"ids": np.array([7])},
                "type1": {"ids": np.array([8])},
            },
        }
    )
    nodout_spec = GroupSpec(dynasaur_type="NODE", binout_roots=(("nodout",),))
    assert find_ids_path(binout, nodout_spec) == ["nodout"]
    assert find_ids_path(binout, GROUP_SPECS["JointForc"]) == ["jntforc", "joints"]
    assert find_ids_path(binout, GROUP_SPECS["JointType"]) == ["jntforc", "type1"]


def test_find_ids_path_returns_none_when_missing():
    binout = FakeBinout({"glstat": {"time": np.array([0.0])}})
    assert find_ids_path(binout, GROUP_SPECS["Matsum"]) is None


def test_discover_binout_entities_with_legends():
    legend = "PartA".ljust(80) + "PartB".ljust(80)
    binout = FakeBinout(
        {"matsum": {"ids": np.array([11, 12]), "legend": legend}}
    )
    entities = discover_binout_entities(GROUP_SPECS["Matsum"], binout, "Matsum")
    assert entities == {"PartA": 11, "PartB": 12}


def test_discover_binout_entities_generates_names_without_legends():
    binout = FakeBinout({"matsum": {"ids": np.array([[11, 12]])}})
    entities = discover_binout_entities(GROUP_SPECS["Matsum"], binout, "Matsum")
    assert entities == {"11": 11, "12": 12}


def test_discover_binout_entities_rcforc_master_slave_suffixes():
    binout = FakeBinout({"rcforc": {"ids": np.array([1000, 1000, 2000, 2000])}})
    entities = discover_binout_entities(GROUP_SPECS["RCForc"], binout, "RCForc")
    assert entities == {
        "1000m": "1000m",
        "1000s": "1000s",
        "2000m": "2000m",
        "2000s": "2000s",
    }


def test_discover_binout_entities_single_entity_keeps_first():
    binout = FakeBinout({"sleout": {"ids": np.array([5, 6, 7])}})
    entities = discover_binout_entities(GROUP_SPECS["Sleout"], binout, "Sleout")
    assert entities == {"5": 5}


def test_discover_binout_entities_uses_group_ids_name():
    binout = FakeBinout({"disbout": {"nelb": np.array([101, 102])}})
    entities = discover_binout_entities(GROUP_SPECS["Disbout"], binout, "Disbout")
    assert entities == {"101": 101, "102": 102}


def test_discover_binout_entities_raises_when_channel_missing():
    binout = FakeBinout({"matsum": {"time": np.array([0.0])}})
    with pytest.raises(ValueError, match="Matsum"):
        discover_binout_entities(GROUP_SPECS["Matsum"], binout, "Matsum")


def test_build_time_series_definitions_structure():
    selected = {"Nodout": ["x_displacement"], "Glstat": ["kinetic_energy"]}
    entities = {
        "Nodout": {"NE-C1_COG": 2091010},
        "Glstat": {"global": 0},
    }
    objects, definitions, commands = build_time_series_definitions(
        selected, entities
    )

    assert objects == [
        {
            "type": "NODE",
            "name": "Nodout__NE-C1_COG",
            "id": [2091010],
        },
        {
            "type": "ENERGY_GLOBAL",
            "name": "Glstat__global",
            "id": [0],
        },
    ]
    assert len(definitions) == 2
    node_definition = definitions[0]
    assert node_definition["part_of"] == "Nodout"
    assert node_definition["x"] == {
        "type": "NODE",
        "ID": "Nodout__NE-C1_COG",
        "array": ["(0, time)"],
    }
    assert node_definition["y"]["array"] == ["(0, x_displacement)"]
    assert [command["visualization"] for command in commands] == [
        "Nodout_NE-C1_COG__x_displacement",
        "Glstat_global__kinetic_energy",
    ]


def test_export_rejects_empty_selection(tmp_path):
    with pytest.raises(ValueError, match="At least one channel"):
        export_time_series_data(tmp_path, [], {})


def test_export_rejects_unknown_group(tmp_path):
    with pytest.raises(ValueError, match="Unknown Dynasaur groups"):
        export_time_series_data(tmp_path, [], {"Nope": ["x"]})


def test_export_rejects_unsupported_group_with_reason(tmp_path):
    with pytest.raises(ValueError, match="RBDout"):
        export_time_series_data(tmp_path, [], {"RBDout": ["x_force"]})


def test_export_keyword_group_without_cards_raises(tmp_path):
    with pytest.raises(ValueError, match="Nodout"):
        export_time_series_data(
            tmp_path, [], {"Nodout": ["x_displacement"]}
        )


def _write_keyword_file(directory: Path) -> Path:
    keyword_file = directory / "model.k"
    keyword_file.write_text(
        "*KEYWORD\n"
        "*DATABASE_HISTORY_NODE_ID\n"
        "   1090010HE-Head-CoG-Accelerometer-Global\n"
        "   2091010NE-C1_COG\n",
        encoding="utf-8",
    )
    return keyword_file


def test_export_end_to_end_with_fakes(tmp_path, monkeypatch):
    keyword_file = _write_keyword_file(tmp_path)
    fake_binout = FakeBinout(
        {
            "matsum": {"ids": np.array([11, 12])},
            "rcforc": {"ids": np.array([1000, 1000])},
        }
    )
    monkeypatch.setattr(export_module, "Binout", lambda source: fake_binout)
    monkeypatch.setattr(
        export_module, "DataVisualizationController", FakeController
    )
    FakeController.instances.clear()

    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    result = export_time_series_data(
        simulation_files_dir=simulation_dir,
        keyword_files=[keyword_file],
        selected_groups={
            "Nodout": ["x_displacement"],
            "Matsum": ["internal_energy"],
            "Glstat": ["kinetic_energy"],
            "RCForc": ["resultant_force"],
        },
    )

    assert result.csv_path.is_file()
    # Outputs follow the automatic run-folder organization next to the run.
    assert result.csv_path.parent.name == "processed"
    assert result.object_definition_path.parent.parent.name == "_env"
    assert result.entity_counts == {
        "Nodout": 2,
        "Matsum": 2,
        "Glstat": 1,
        "RCForc": 2,
    }
    assert result.failed_visualizations == []

    objects = json.loads(result.object_definition_path.read_text())["OBJECTS"]
    object_types = {item["type"] for item in objects}
    assert object_types == {"NODE", "ENERGY_PART", "ENERGY_GLOBAL", "CONTACT"}
    contact_ids = [
        item["id"][0] for item in objects if item["type"] == "CONTACT"
    ]
    assert contact_ids == ["1000m", "1000s"]
    glstat_object = next(
        item for item in objects if item["type"] == "ENERGY_GLOBAL"
    )
    assert glstat_object["id"] == [0]

    criteria = json.loads(result.criteria_definition_path.read_text())
    data_visualization = next(
        item["DATA VISUALIZATION"]
        for item in criteria
        if "DATA VISUALIZATION" in item
    )
    assert len(data_visualization) == 2 + 2 + 1 + 2
    assert all(
        definition["x"]["array"] == ["(0, time)"]
        for definition in data_visualization
    )

    controller = FakeController.instances[0]
    assert len(controller.calculated) == 7
    assert controller.data_source == str(simulation_dir / "binout*")


def test_export_reads_entities_from_multiple_keyword_files(tmp_path, monkeypatch):
    """Card counters restart per file; entities from all files must survive."""
    first = tmp_path / "first.k"
    first.write_text(
        "*KEYWORD\n*DATABASE_HISTORY_NODE_ID\n   1090010HE-Head-CoG\n",
        encoding="utf-8",
    )
    second = tmp_path / "second.k"
    second.write_text(
        "*KEYWORD\n*DATABASE_HISTORY_NODE_ID\n   2091010NE-C1_COG\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(export_module, "Binout", lambda source: FakeBinout({}))
    monkeypatch.setattr(
        export_module, "DataVisualizationController", FakeController
    )
    FakeController.instances.clear()

    result = export_time_series_data(
        simulation_files_dir=tmp_path,
        keyword_files=[first, second],
        selected_groups={"Nodout": ["x_displacement"]},
    )

    assert result.entity_counts == {"Nodout": 2}
    controller = FakeController.instances[0]
    assert len(controller.calculated) == 2


def test_export_records_failed_visualizations(tmp_path, monkeypatch):
    keyword_file = _write_keyword_file(tmp_path)
    monkeypatch.setattr(
        export_module, "Binout", lambda source: FakeBinout({})
    )
    monkeypatch.setattr(
        export_module, "DataVisualizationController", FakeController
    )
    FakeController.instances.clear()

    result = export_time_series_data(
        simulation_files_dir=tmp_path,
        keyword_files=[keyword_file],
        selected_groups={
            "Nodout": ["x_displacement", "fail_channel"],
        },
    )

    assert result.csv_path.is_file()
    assert result.failed_visualizations == [
        "Nodout_HE-Head-CoG-Accelerometer-Global__fail_channel",
        "Nodout_NE-C1_COG__fail_channel",
    ]


def test_export_raises_when_nothing_produced(tmp_path, monkeypatch):
    keyword_file = _write_keyword_file(tmp_path)

    class EmptyController(FakeController):
        def calculate(self, command):
            return

        def write_CSV(self, directory, filename=None):
            return

    monkeypatch.setattr(
        export_module, "Binout", lambda source: FakeBinout({})
    )
    monkeypatch.setattr(
        export_module, "DataVisualizationController", EmptyController
    )

    with pytest.raises(RuntimeError, match="produced no data"):
        export_time_series_data(
            simulation_files_dir=tmp_path,
            keyword_files=[keyword_file],
            selected_groups={"Nodout": ["x_displacement"]},
        )
