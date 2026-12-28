"""Unit tests for the Dynasaur criteria runner."""

import json
from pathlib import Path

import pytest

import core.io.run_criteria as run_module
from core.io.run_criteria import (
    CRITERIA_TYPES,
    INJURY_INDEX_SPECS,
    RISK_CURVE_LIBRARY,
    RISK_FUNCTION_SPECS,
    STRESS_STRAIN_FUNCTION_SPECS,
    ChannelRef,
    build_channel_math_tree,
    build_index_tree,
    build_risk_tree,
    build_stress_strain_tree,
    channel_node,
    channel_object_entry,
    channel_object_name,
    channel_value,
    constant_node,
    discover_criteria_entities,
    function_node,
    object_data_node,
    parse_steps,
    run_criteria,
    split_channel_value,
    validate_criterion_entry,
)


HEAD_REF = ChannelRef("Nodout", "HE-Head-CoG", 1090010, "x_acceleration")
NECK_REF = ChannelRef("Nodout", "NE-C1_COG", 2091010, "x_acceleration")


def _channel_objects(*refs):
    return {channel_object_name(ref): channel_object_entry(ref) for ref in refs}


def _entry(name="crit", part_of="HEAD", type_of_criteria="injury", tree=None):
    return {
        "name": name,
        "part_of": part_of,
        "type_of_criteria": type_of_criteria,
        "function": (tree or function_node("max", {"data_vector": channel_node(HEAD_REF)}))["function"],
    }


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

    def _entry_for(self, key):
        definition = json.loads(Path(self.calculation_procedure_def_file).read_text())
        criteria = next(item["CRITERIA"] for item in definition if "CRITERIA" in item)
        return next(
            entry
            for entry in criteria
            if f"{entry['part_of']}_{entry['name']}" == key
        )

    def calculate(self, command):
        self.commands.append(command)
        key = command["criteria"]
        if "boom" in key:
            raise AssertionError("assert(len(value) == 1)")
        if "ghost" in key:
            return
        entry = self._entry_for(key)
        self.data.setdefault(entry["part_of"], {}).setdefault(
            entry["type_of_criteria"], {}
        )[entry["name"]] = {"Value": 42.0, "unit": "dimensionless"}

    def get_data(self):
        return self.data

    def write_CSV(self, directory, filename=None):
        path = Path(directory) / (filename or "out.csv")
        path.write_text("part_of;type;name\nunit;value\n", encoding="utf-8")


class FakeBinout:
    """Mimics lasso.dyna.Binout.read for directory listings and channels."""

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


# ---------------------------------------------------------------------------
# Node builders
# ---------------------------------------------------------------------------


def test_channel_value_round_trip():
    value = channel_value("Nodout", "HE-Head-CoG", "x_acceleration")
    assert split_channel_value(value) == ("Nodout", "HE-Head-CoG", "x_acceleration")


def test_split_channel_value_rejects_malformed():
    with pytest.raises(ValueError, match="Invalid channel value"):
        split_channel_value("Nodout|HE-Head-CoG")


def test_channel_object_entry_matches_export_convention():
    entry = channel_object_entry(HEAD_REF)
    assert entry == {
        "type": "NODE",
        "name": "Nodout__HE-Head-CoG",
        "id": [1090010],
    }


def test_channel_node_single_and_multi_channel():
    node = channel_node(HEAD_REF)
    assert node == {
        "type": "NODE",
        "ID": "Nodout__HE-Head-CoG",
        "array": ["(0, x_acceleration)"],
    }
    multi = channel_node(
        HEAD_REF, channels=["x_acceleration", "y_acceleration", "z_acceleration"]
    )
    assert multi["array"] == [
        "(0, x_acceleration)",
        "(0, y_acceleration)",
        "(0, z_acceleration)",
    ]


def test_constant_node_with_and_without_unit():
    assert constant_node(5) == {"value": 5}
    assert constant_node(5, "N") == {"value": 5, "unit": "N"}


def test_object_data_node_validates_strain_stress():
    node = object_data_node("Ribs", "Strain")
    assert node == {"type": "OBJECT", "ID": "Ribs", "strain_stress": "Strain"}
    with pytest.raises(ValueError, match="strain_stress"):
        object_data_node("Ribs", "Shear")


# ---------------------------------------------------------------------------
# Tree builders
# ---------------------------------------------------------------------------


def test_build_channel_math_tree_binary_with_reducer():
    tree = build_channel_math_tree(
        channel_node(HEAD_REF),
        operation="add",
        operand_node=channel_node(NECK_REF),
        reducer="absmax",
    )
    assert tree["function"]["name"] == "absmax"
    add = tree["function"]["param"]["data_vector"]
    assert add["function"]["name"] == "add"
    assert add["function"]["param"]["data_vector_1"]["array"] == ["(0, x_acceleration)"]
    assert add["function"]["param"]["data_vector_2"]["ID"] == "Nodout__NE-C1_COG"


def test_build_channel_math_tree_unary_and_constant_operand():
    tree = build_channel_math_tree(
        channel_node(HEAD_REF), operation="res", reducer="max"
    )
    assert tree["function"]["param"]["data_vector"]["function"]["name"] == "res"

    tree = build_channel_math_tree(
        channel_node(HEAD_REF),
        operation="sub",
        operand_node=constant_node(5000, "N"),
        reducer="max",
    )
    sub = tree["function"]["param"]["data_vector"]
    assert sub["function"]["param"]["data_vector_2"] == {"value": 5000, "unit": "N"}


def test_build_channel_math_tree_cfc_wrap():
    time_ref = ChannelRef("Nodout", "HE-Head-CoG", 1090010, "time")
    tree = build_channel_math_tree(
        channel_node(HEAD_REF),
        operation="none",
        cfc_value=180,
        time_node=channel_node(time_ref),
        reducer="max",
    )
    cfc = tree["function"]["param"]["data_vector"]
    assert cfc["function"]["name"] == "cfc"
    assert cfc["function"]["param"]["cfc"] == 180
    assert cfc["function"]["param"]["mirroring"] is False
    assert cfc["function"]["param"]["time"]["array"] == ["(0, time)"]


def test_build_channel_math_tree_errors():
    with pytest.raises(ValueError, match="second operand"):
        build_channel_math_tree(channel_node(HEAD_REF), operation="add")
    with pytest.raises(ValueError, match="Unknown channel-math operation"):
        build_channel_math_tree(channel_node(HEAD_REF), operation="sqrt")
    with pytest.raises(ValueError, match="time channel"):
        build_channel_math_tree(channel_node(HEAD_REF), cfc_value=180)
    with pytest.raises(ValueError, match="Unknown reducer"):
        build_channel_math_tree(channel_node(HEAD_REF), reducer="mean")


def test_build_stress_strain_tree_percentile():
    tree = build_stress_strain_tree(
        "Ribs",
        "Strain",
        "percentile",
        integration_point="Mean",
        selection="Overall",
        params={"percentile": 0.95},
    )
    assert tree["function"]["name"] == "percentile"
    params = tree["function"]["param"]
    assert params["object_data"] == {
        "type": "OBJECT",
        "ID": "Ribs",
        "strain_stress": "Strain",
    }
    assert params["selection_tension_compression"] == "Overall"
    assert params["integration_point"] == "Mean"
    assert params["percentile"] == 0.95


def test_build_stress_strain_tree_reducer_and_csdm_blocked():
    tree = build_stress_strain_tree(
        "Ribs",
        "Stress",
        "stress_strain_part_max",
        params={"nr_largest_elements": 3},
        reducer="max",
    )
    assert tree["function"]["name"] == "max"
    assert tree["function"]["param"]["data_vector"]["function"]["name"] == (
        "stress_strain_part_max"
    )

    with pytest.raises(ValueError, match="volume definition file"):
        build_stress_strain_tree("Brain", "Strain", "csdm", params={"limit": 0.2})
    with pytest.raises(ValueError, match="Unknown stress/strain function"):
        build_stress_strain_tree("Ribs", "Strain", "nope")


def test_build_index_tree():
    tree = build_index_tree(
        "HIC_15",
        {"time": channel_node(HEAD_REF), "a_res": channel_node(HEAD_REF)},
        reducer="max",
    )
    assert tree["function"]["name"] == "max"
    hic = tree["function"]["param"]["data_vector"]
    assert hic["function"]["name"] == "HIC_15"
    with pytest.raises(ValueError, match="Unknown injury index"):
        build_index_tree("nope", {})


def test_build_risk_tree():
    tree = build_risk_tree("ccdf_weibull", 700.0, {"lambda_": 1000.0, "k": 2.0})
    params = tree["function"]["param"]
    assert params["x"] == 700.0
    assert params["lambda_"] == 1000.0

    ecdf_tree = build_risk_tree("ecdf", 2.5, {"steps": [[0.0, 0.0], [3.0, 1.0]]})
    assert ecdf_tree["function"]["param"]["x"] == [2.5]
    with pytest.raises(ValueError, match="Unknown risk function"):
        build_risk_tree("nope", 1.0)


def test_parse_steps_line_and_json_formats():
    assert parse_steps("0.0, 0.0\n1.5, 0.5\n[2.0, 1.0]") == [
        [0.0, 0.0],
        [1.5, 0.5],
        [2.0, 1.0],
    ]
    assert parse_steps("[[0.0, 0.0], [2.0, 1.0]]") == [[0.0, 0.0], [2.0, 1.0]]
    with pytest.raises(ValueError, match="empty"):
        parse_steps("   ")
    with pytest.raises(ValueError, match="2 columns"):
        parse_steps("1.0, 2.0, 3.0")


def test_spec_tables_are_consistent():
    for spec in list(STRESS_STRAIN_FUNCTION_SPECS.values()) + list(
        INJURY_INDEX_SPECS.values()
    ) + list(RISK_FUNCTION_SPECS.values()):
        assert spec.function
        for param in spec.params:
            assert param.kind in (
                "channel",
                "channels",
                "number",
                "integer",
                "choice",
                "steps",
                "constant_node",
            )
            if param.kind == "choice":
                assert param.choices
            if param.kind == "channels":
                assert param.channels
    for key, entry in RISK_CURVE_LIBRARY.items():
        assert entry["function"] in RISK_FUNCTION_SPECS
        assert entry["params"]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_validate_criterion_entry_accepts_valid_entry():
    entry = _entry()
    validate_criterion_entry(entry, _channel_objects(HEAD_REF), [])


def test_validate_criterion_entry_rejects_underscore_part_of():
    entry = _entry(part_of="HEAD_NECK")
    with pytest.raises(ValueError, match="underscores"):
        validate_criterion_entry(entry, _channel_objects(HEAD_REF), [])


def test_validate_criterion_entry_rejects_bad_type():
    entry = _entry(type_of_criteria="banana")
    with pytest.raises(ValueError, match="type_of_criteria"):
        validate_criterion_entry(entry, _channel_objects(HEAD_REF), [])


def test_validate_criterion_entry_rejects_unknown_channel_object():
    entry = _entry()
    with pytest.raises(ValueError, match="not declared"):
        validate_criterion_entry(entry, {}, [])


def test_validate_criterion_entry_rejects_bare_channel_tree():
    entry = {
        "name": "crit",
        "part_of": "HEAD",
        "type_of_criteria": "injury",
        "type": "NODE",
        "ID": "Nodout__HE-Head-CoG",
        "array": ["(0, x_acceleration)"],
    }
    with pytest.raises(ValueError, match="must end in a function"):
        validate_criterion_entry(entry, _channel_objects(HEAD_REF), [])


def test_validate_criterion_entry_rejects_unknown_object_data():
    tree = build_stress_strain_tree(
        "Ribs", "Strain", "percentile", params={"percentile": 0.9}
    )
    entry = _entry(tree=tree)
    with pytest.raises(ValueError, match="OBJECT 'Ribs' is not defined"):
        validate_criterion_entry(entry, _channel_objects(HEAD_REF), [])
    validate_criterion_entry(entry, _channel_objects(HEAD_REF), ["Ribs"])


def test_criteria_types_match_dynasaur_constants():
    assert set(CRITERIA_TYPES) == {
        "kinematic",
        "load",
        "injury",
        "energy",
        "metadata",
        "time",
        "risk",
    }


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _write_keyword_file(directory: Path) -> Path:
    keyword_file = directory / "model.k"
    keyword_file.write_text(
        "*KEYWORD\n"
        "*PART\n"
        "Rib_left\n"
        "         1         1         1\n"
        "Rib_right\n"
        "         2         1         1\n"
        "*DATABASE_HISTORY_NODE_ID\n"
        "   1090010HE-Head-CoG\n",
        encoding="utf-8",
    )
    return keyword_file


def test_discover_criteria_entities_keyword_parts_and_global(tmp_path, monkeypatch):
    keyword_file = _write_keyword_file(tmp_path)
    monkeypatch.setattr(
        run_module, "Binout", lambda source: FakeBinout({"matsum": {"ids": [11]}})
    )
    discovered = discover_criteria_entities(tmp_path, [keyword_file])
    assert discovered["entities"]["Nodout"] == {"HE-Head-CoG": 1090010}
    assert discovered["entities"]["Glstat"] == {"global": 0}
    assert discovered["entities"]["Matsum"] == {"11": 11}
    assert discovered["parts"] == {"Rib_left": 1, "Rib_right": 2}
    assert discovered["warnings"] == []


def test_discover_criteria_entities_warns_when_binout_missing(tmp_path, monkeypatch):
    keyword_file = _write_keyword_file(tmp_path)

    def failing_reader(source):
        raise OSError("no binout here")

    monkeypatch.setattr(run_module, "Binout", failing_reader)
    discovered = discover_criteria_entities(tmp_path, [keyword_file])
    assert discovered["entities"]["Nodout"] == {"HE-Head-CoG": 1090010}
    assert "Matsum" not in discovered["entities"]
    assert any("binout" in warning for warning in discovered["warnings"])


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def test_run_criteria_rejects_empty_criteria(tmp_path):
    with pytest.raises(ValueError, match="At least one criterion"):
        run_criteria(tmp_path, {}, [], [])


def test_run_criteria_rejects_duplicate_object_names(tmp_path):
    entry = _entry()
    with pytest.raises(ValueError, match="Duplicate object name"):
        run_criteria(
            tmp_path,
            _channel_objects(HEAD_REF),
            [{"type": "OBJECT", "name": "Nodout__HE-Head-CoG", "id": [1]}],
            [entry],
        )


def test_run_criteria_end_to_end_with_fake_controller(tmp_path, monkeypatch):
    monkeypatch.setattr(run_module, "CriteriaController", FakeCriteriaController)
    monkeypatch.setattr(run_module, "enable_rcforc_resultant_force", lambda: None)
    FakeCriteriaController.instances.clear()

    simulation_dir = tmp_path / "sim"
    simulation_dir.mkdir()

    good = _entry(name="hic", part_of="HEAD", type_of_criteria="injury")
    boom = _entry(name="boom", part_of="HEAD", type_of_criteria="injury")
    ghost = _entry(name="ghost", part_of="NECK", type_of_criteria="load")

    result = run_criteria(
        simulation_files_dir=simulation_dir,
        channel_objects=_channel_objects(HEAD_REF),
        part_objects=[],
        criteria=[good, boom, ghost],
        t_start=10.0,
        t_end=200.0,
    )

    assert result.csv_path.is_file()
    # Outputs follow the automatic run-folder organization next to the run.
    assert result.csv_path.parent.name == "processed"
    assert result.object_definition_path.parent.parent.name == "_env"
    assert result.csv_path.parent.parent.parent.parent == tmp_path
    assert [r.name for r in result.results] == ["hic"]
    assert result.results[0].value == 42.0
    assert result.results[0].unit == "dimensionless"
    assert {item["criteria"] for item in result.failed} == {
        "HEAD_boom",
        "NECK_ghost",
    }
    assert any("AssertionError" in item["reason"] or "len" in item["reason"]
               for item in result.failed if item["criteria"] == "HEAD_boom")

    controller = FakeCriteriaController.instances[0]
    assert [command["criteria"] for command in controller.commands] == [
        "HEAD_hic",
        "HEAD_boom",
        "NECK_ghost",
    ]
    assert all(command["t_start"] == 10.0 for command in controller.commands)
    assert all(command["t_end"] == 200.0 for command in controller.commands)
    assert controller.data_source == str(simulation_dir / "binout*")

    objects = json.loads(result.object_definition_path.read_text())["OBJECTS"]
    assert objects == [
        {"type": "NODE", "name": "Nodout__HE-Head-CoG", "id": [1090010]}
    ]
    definition = json.loads(result.criteria_definition_path.read_text())
    criteria = next(item["CRITERIA"] for item in definition if "CRITERIA" in item)
    assert [entry["name"] for entry in criteria] == ["hic", "boom", "ghost"]
    assert all("function" in entry for entry in criteria)


def test_run_criteria_enables_rcforc_resultant_for_contact_objects(
    tmp_path, monkeypatch
):
    calls = []
    monkeypatch.setattr(run_module, "CriteriaController", FakeCriteriaController)
    monkeypatch.setattr(
        run_module, "enable_rcforc_resultant_force", lambda: calls.append(1)
    )
    FakeCriteriaController.instances.clear()

    contact_ref = ChannelRef("RCForc", "1000m", "1000m", "resultant_force")
    entry = _entry(name="force", part_of="CHEST", type_of_criteria="load")
    entry["function"] = function_node(
        "max", {"data_vector": channel_node(contact_ref)}
    )["function"]

    run_criteria(
        simulation_files_dir=tmp_path,
        channel_objects=_channel_objects(contact_ref),
        part_objects=[],
        criteria=[entry],
    )
    assert calls == [1]


def test_run_criteria_raises_when_no_csv(tmp_path, monkeypatch):
    class NoCsvController(FakeCriteriaController):
        def write_CSV(self, directory, filename=None):
            return

    monkeypatch.setattr(run_module, "CriteriaController", NoCsvController)
    monkeypatch.setattr(run_module, "enable_rcforc_resultant_force", lambda: None)
    NoCsvController.instances.clear()

    with pytest.raises(RuntimeError, match="no criteria output file"):
        run_criteria(
            simulation_files_dir=tmp_path,
            channel_objects=_channel_objects(HEAD_REF),
            part_objects=[],
            criteria=[_entry()],
        )
