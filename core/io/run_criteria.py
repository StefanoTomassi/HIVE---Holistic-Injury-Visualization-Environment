"""Build and run scalar Dynasaur criteria from HIVE criterion specs.

The criteria page of the GUI collects criterion definitions (channel math,
stress/strain functions, named injury indices, risk curves) as plain data.
This module turns them into Dynasaur definition files (OBJECTS + CRITERIA),
runs the :class:`CriteriaController` once per criterion and returns the
scalar results. All calculation happens inside Dynasaur; HIVE only builds
the JSON function trees and reads the results back.

Function-tree nodes follow the Dynasaur definition format:

* channel data: ``{"type": ..., "ID": ..., "array": ["(0, channel)"]}``
* object data:  ``{"type": "OBJECT", "ID": ..., "strain_stress": ...}``
* constants:    ``{"value": ..., "unit": ...}`` (plain JSON numbers are
  also accepted for scalar function parameters)
* functions:    ``{"function": {"name": ..., "param": {...}}}`` (nested
  recursively)

Dynasaur and lasso are imported lazily on first use, so the pure
definition-building logic stays importable and testable without them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from core.io.create_criteria import write_criteria_file
from core.io.create_objects import write_object_file
from core.io.dynasaur_compat import enable_rcforc_resultant_force
from core.io.export_time_series import (
    GROUP_SPECS,
    discover_binout_entities,
    discover_keyword_entities,
)
from core.io.hive_folder import run_folder_for
from core.io.keyword_reader import (
    get_dyna_parts,
    read_keywords,
    resolve_include_files,
)

# Lazy imports: dynasaur 1.3.53 requires an older scipy than some HIVE
# environments provide. Both names are module-level so tests can replace
# them with fakes.
Binout = None
CriteriaController = None


def _binout_reader(source: str) -> Binout:
    """Open a lasso binout reader, importing lasso on first use."""
    global Binout
    if Binout is None:
        from lasso.dyna.Binout import Binout as binout_class

        Binout = binout_class
    return Binout(source)


def _criteria_controller(**kwargs) -> CriteriaController:
    """Create the Dynasaur criteria controller, importing dynasaur lazily."""
    global CriteriaController
    if CriteriaController is None:
        from dynasaur.plugins.criteria_controller import (
            CriteriaController as controller_class,
        )

        CriteriaController = controller_class
    return CriteriaController(**kwargs)


CRITERIA_TYPES: Tuple[str, ...] = (
    "kinematic",
    "load",
    "injury",
    "energy",
    "metadata",
    "time",
    "risk",
)
"""Allowed ``type_of_criteria`` values (Dynasaur JsonConstants)."""

REDUCERS: Tuple[str, ...] = ("max", "min", "absmax")
"""Scalar reducers offered on top of curve-returning function trees."""

_CHANNEL_VALUE_SEPARATOR = "||"


# ---------------------------------------------------------------------------
# Function-tree node builders
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelRef:
    """One channel of one discovered entity of one binout group.

    Attributes:
        group: Dictionary group name (e.g. ``"Nodout"``).
        entity_name: Discovered entity name (e.g. ``"HE-Head-CoG"``).
        entity_id: Entity ID as written to the OBJECTS definition.
        channel: Channel name (e.g. ``"x_acceleration"`` or ``"time"``).
    """

    group: str
    entity_name: str
    entity_id: Union[int, str]
    channel: str


def channel_value(group: str, entity_name: str, channel: str) -> str:
    """Flattened dropdown value identifying one channel pick."""
    return _CHANNEL_VALUE_SEPARATOR.join((group, entity_name, channel))


def split_channel_value(value: str) -> Tuple[str, str, str]:
    """Split a flattened dropdown value into (group, entity, channel)."""
    parts = value.split(_CHANNEL_VALUE_SEPARATOR)
    if len(parts) != 3:
        raise ValueError(f"Invalid channel value: {value!r}")
    return parts[0], parts[1], parts[2]


def channel_object_name(ref: ChannelRef) -> str:
    """Object name under which the entity is declared in the OBJECTS file."""
    return f"{ref.group}__{ref.entity_name}"


def channel_object_entry(ref: ChannelRef) -> dict:
    """OBJECTS entry declaring the entity of a channel reference."""
    return {
        "type": GROUP_SPECS[ref.group].dynasaur_type,
        "name": channel_object_name(ref),
        "id": [ref.entity_id],
    }


def channel_node(
    ref: ChannelRef,
    channels: Optional[Sequence[str]] = None,
    index: int = 0,
) -> dict:
    """Data node reading one or more channels of the referenced entity."""
    requested = list(channels) if channels else [ref.channel]
    return {
        "type": GROUP_SPECS[ref.group].dynasaur_type,
        "ID": channel_object_name(ref),
        "array": [f"({index}, {channel})" for channel in requested],
    }


def constant_node(value: Any, unit: Optional[str] = None) -> dict:
    """Constant node; required where Dynasaur expects a pint Quantity."""
    node: Dict[str, Any] = {"value": value}
    if unit:
        node["unit"] = unit
    return node


def function_node(name: str, params: Mapping[str, Any]) -> dict:
    """Function node calling a Dynasaur StandardFunction by name."""
    return {"function": {"name": name, "param": dict(params)}}


def object_data_node(object_name: str, strain_stress: str) -> dict:
    """Data node reading principal strain/stress of a defined OBJECT."""
    if strain_stress not in ("Strain", "Stress"):
        raise ValueError(f"strain_stress must be 'Strain' or 'Stress', got {strain_stress!r}")
    return {"type": "OBJECT", "ID": object_name, "strain_stress": strain_stress}


# ---------------------------------------------------------------------------
# Parameter specs driving the GUI forms (shared between GUI and core)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParamSpec:
    """One parameter of a criteria function.

    Attributes:
        name: Parameter name as expected by the Dynasaur function.
        kind: ``"channel"`` (single channel pick), ``"channels"`` (several
            channels of one entity), ``"number"``, ``"integer"``,
            ``"choice"``, ``"steps"`` (risk-curve table) or
            ``"constant_node"`` (value + unit, for functions that call
            pint conversions on the parameter).
        label: Human-readable label for the GUI.
        required: Whether the parameter must be filled.
        default: Default value (choice default or number default).
        choices: Allowed values for ``kind == "choice"``.
        channels: Default channel names for ``kind == "channels"``.
        unit: Prefilled unit for ``kind == "constant_node"``.
    """

    name: str
    kind: str
    label: str
    required: bool = True
    default: Any = None
    choices: Tuple[str, ...] = ()
    channels: Tuple[str, ...] = ()
    unit: str = ""


@dataclass(frozen=True)
class FunctionSpec:
    """A criteria function offered by the page.

    Attributes:
        function: Dynasaur StandardFunction name (installed 1.3.53 names).
        label: Human-readable label.
        params: Parameter specs rendered by the GUI.
        returns_curve: True when the raw function returns a time series or
            array and therefore needs a reducer to become a scalar criterion.
        common_params: True when the function takes the stress/strain
            ``selection_tension_compression`` / ``integration_point``
            parameters (stress/strain functions except csdm).
        requires_volume: True when the function needs a volume definition
            file (csdm), which this first build does not provide.
        note: Extra hint shown in the GUI.
    """

    function: str
    label: str
    params: Tuple[ParamSpec, ...] = ()
    returns_curve: bool = False
    common_params: bool = True
    requires_volume: bool = False
    note: str = ""


STRESS_STRAIN_FUNCTION_SPECS: Dict[str, FunctionSpec] = {
    "percentile": FunctionSpec(
        function="percentile",
        label="Percentile over elements (scalar)",
        params=(
            ParamSpec("percentile", "number", "Percentile (0-1, e.g. 0.95)"),
        ),
        returns_curve=False,
    ),
    "stress_strain_part_max": FunctionSpec(
        function="stress_strain_part_max",
        label="Part maximum (one value per part — reducer recommended)",
        params=(
            ParamSpec("nr_largest_elements", "integer", "n-th largest element", default=1),
        ),
        returns_curve=True,
        note="Returns one value per part of the object; wrap with a reducer for multi-part objects.",
    ),
    "stress_strain_time_history": FunctionSpec(
        function="stress_strain_time_history",
        label="Percentile over elements per time step (curve — reducer required)",
        params=(
            ParamSpec("percentile", "number", "Percentile (0-100)", default=95.0),
            ParamSpec(
                "interpolation",
                "choice",
                "Interpolation",
                default="linear",
                choices=("linear", "lower", "higher", "midpoint", "nearest"),
            ),
        ),
        returns_curve=True,
    ),
    "stress_strain_elem_history": FunctionSpec(
        function="stress_strain_elem_history",
        label="Single element history (curve — reducer required)",
        params=(
            ParamSpec("element_id", "integer", "Element ID"),
        ),
        returns_curve=True,
    ),
    "object_strain_stress_hist": FunctionSpec(
        function="object_strain_stress_hist",
        label="Histogram against a limit (curve — reducer required)",
        params=(
            ParamSpec("limit", "number", "Limit (e.g. failure strain)"),
            ParamSpec("bins", "integer", "Number of bins", default=10),
        ),
        returns_curve=True,
        note="Wiki name: 'universal'. Histogram of element maxima relative to the limit.",
    ),
    "csdm": FunctionSpec(
        function="csdm",
        label="CSDM (needs a volume definition file — not in this build)",
        params=(
            ParamSpec("limit", "number", "Strain limit (0-1)", default=0.2),
        ),
        returns_curve=False,
        common_params=False,
        requires_volume=True,
    ),
}

INJURY_INDEX_SPECS: Dict[str, FunctionSpec] = {
    "HIC_15": FunctionSpec(
        function="HIC_15",
        label="HIC15 (curve — reducer required, usually max)",
        params=(
            ParamSpec("time", "channel", "Time channel"),
            ParamSpec("a_res", "channel", "Resultant acceleration channel"),
        ),
        returns_curve=True,
    ),
    "HIC_36": FunctionSpec(
        function="HIC_36",
        label="HIC36 (curve — reducer required, usually max)",
        params=(
            ParamSpec("time", "channel", "Time channel"),
            ParamSpec("a_res", "channel", "Resultant acceleration channel"),
        ),
        returns_curve=True,
    ),
    "NIC": FunctionSpec(
        function="NIC",
        label="NIC (curve — reducer required)",
        params=(
            ParamSpec("a_t1", "channel", "T1 acceleration channel"),
            ParamSpec("a_head", "channel", "Head acceleration channel"),
            ParamSpec("time_", "channel", "Time channel"),
        ),
        returns_curve=True,
    ),
    "nij": FunctionSpec(
        function="nij",
        label="Nij (curve — reducer required)",
        params=(
            ParamSpec("force_x", "channel", "Force X channel"),
            ParamSpec("force_z", "channel", "Force Z channel"),
            ParamSpec("moment_y", "channel", "Moment Y channel"),
            ParamSpec("distance_occipital_condyle", "constant_node", "Occipital condyle distance", unit="m"),
            ParamSpec("nij_fzc_te", "constant_node", "Fz critical tension", unit="N"),
            ParamSpec("nij_fzc_co", "constant_node", "Fz critical compression", unit="N"),
            ParamSpec("nij_myc_fl", "constant_node", "My critical flexion", unit="Nm"),
            ParamSpec("nij_myc_ex", "constant_node", "My critical extension", unit="Nm"),
        ),
        returns_curve=True,
        note="Constant parameters need units: Dynasaur converts them with pint.",
    ),
    "BrIC": FunctionSpec(
        function="BrIC",
        label="BrIC (scalar)",
        params=(
            ParamSpec(
                "r_vel",
                "channels",
                "Rotational velocity channels (one entity)",
                channels=("rx_velocity", "ry_velocity", "rz_velocity"),
            ),
            ParamSpec("crit_rx_velocity", "number", "Critical rx velocity [rad/s]"),
            ParamSpec("crit_ry_velocity", "number", "Critical ry velocity [rad/s]"),
            ParamSpec("crit_rz_velocity", "number", "Critical rz velocity [rad/s]"),
        ),
        returns_curve=False,
    ),
    "uBRIC": FunctionSpec(
        function="uBRIC",
        label="uBRIC (scalar)",
        params=(
            ParamSpec(
                "r_vel",
                "channels",
                "Rotational velocity channels (one entity)",
                channels=("rx_velocity", "ry_velocity", "rz_velocity"),
            ),
            ParamSpec(
                "r_acc",
                "channels",
                "Rotational acceleration channels (one entity)",
                channels=("rx_acceleration", "ry_acceleration", "rz_acceleration"),
            ),
            ParamSpec("crit_rx_velocity", "number", "Critical rx velocity [rad/s]"),
            ParamSpec("crit_ry_velocity", "number", "Critical ry velocity [rad/s]"),
            ParamSpec("crit_rz_velocity", "number", "Critical rz velocity [rad/s]"),
            ParamSpec("crit_rx_acceleration", "number", "Critical rx acceleration [rad/s²]"),
            ParamSpec("crit_ry_acceleration", "number", "Critical ry acceleration [rad/s²]"),
            ParamSpec("crit_rz_acceleration", "number", "Critical rz acceleration [rad/s²]"),
        ),
        returns_curve=False,
    ),
    "tibia_index": FunctionSpec(
        function="tibia_index",
        label="Tibia index (curve — reducer required)",
        params=(
            ParamSpec("Mx", "channel", "Moment X channel"),
            ParamSpec("My", "channel", "Moment Y channel"),
            ParamSpec("Fz", "channel", "Force Z channel"),
            ParamSpec("critical_bending_moment", "number", "Critical bending moment [Nm]"),
            ParamSpec("critical_compression_force", "number", "Critical compression force [N]"),
        ),
        returns_curve=True,
    ),
    "vc": FunctionSpec(
        function="vc",
        label="VC (curve — reducer required)",
        params=(
            ParamSpec("y", "channel", "Deformation channel"),
            ParamSpec("time", "channel", "Time channel"),
            ParamSpec("scaling_factor", "number", "Scaling factor"),
            ParamSpec("deformation_constant", "number", "Deformation constant"),
        ),
        returns_curve=True,
    ),
    "a3ms": FunctionSpec(
        function="a3ms",
        label="3ms criterion (curve — reducer required, usually max)",
        params=(
            ParamSpec("time", "channel", "Time channel"),
            ParamSpec("a_res", "channel", "Resultant acceleration channel"),
        ),
        returns_curve=True,
    ),
    "ASI": FunctionSpec(
        function="ASI",
        label="ASI (curve — reducer required)",
        params=(
            ParamSpec("time_", "channel", "Time channel"),
            ParamSpec("acc_x", "channel", "Acceleration X channel"),
            ParamSpec("acc_y", "channel", "Acceleration Y channel"),
            ParamSpec("acc_z", "channel", "Acceleration Z channel"),
            ParamSpec("limit_acc_x", "number", "Limit acceleration X [g]"),
            ParamSpec("limit_acc_y", "number", "Limit acceleration Y [g]"),
            ParamSpec("limit_acc_z", "number", "Limit acceleration Z [g]"),
            ParamSpec(
                "filter_option",
                "choice",
                "Filter",
                default="butter",
                choices=("butter", "mean"),
            ),
        ),
        returns_curve=True,
    ),
}

RISK_FUNCTION_SPECS: Dict[str, FunctionSpec] = {
    "ccdf_weibull": FunctionSpec(
        function="ccdf_weibull",
        label="Weibull CCDF: 1 - exp(-(x/lambda)^k)",
        params=(
            ParamSpec("lambda_", "number", "lambda (scale)"),
            ParamSpec("k", "number", "k (shape)"),
        ),
    ),
    "extended_ccdf_weibull": FunctionSpec(
        function="extended_ccdf_weibull",
        label="Extended Weibull CCDF",
        params=(
            ParamSpec("a", "number", "a"),
            ParamSpec("b", "number", "b"),
            ParamSpec("c", "number", "c"),
            ParamSpec("d", "number", "d"),
        ),
    ),
    "ccdf_sigmoid": FunctionSpec(
        function="ccdf_sigmoid",
        label="Sigmoid (logistic) CCDF",
        params=(
            ParamSpec("x0", "number", "x0 (midpoint)"),
            ParamSpec("k", "number", "k (steepness)"),
        ),
    ),
    "ccdf_normal_dist": FunctionSpec(
        function="ccdf_normal_dist",
        label="Normal distribution CDF",
        params=(
            ParamSpec("mean", "number", "Mean"),
            ParamSpec("standard_deviation", "number", "Standard deviation"),
        ),
    ),
    "ecdf": FunctionSpec(
        function="ecdf",
        label="Empirical CDFF from a table (one [x, probability] pair per line)",
        params=(
            ParamSpec("steps", "steps", "Risk table [x, probability]"),
        ),
        note="Table rows are [x, probability] pairs, ascending in x.",
    ),
}

RISK_CURVE_LIBRARY: Dict[str, dict] = {
    "forman_rib_dcdf": {
        "label": "Forman et al. (2012) rib fracture DCDF (from Dynasaur wiki)",
        "function": "ecdf",
        "params": {
            # Wiki table is [probability, x]; ecdf expects [x, probability].
            "steps": [
                [0.0, 0.0],
                [1.654, 0.086],
                [2.012, 0.169],
                [2.119, 0.254],
                [2.227, 0.337],
                [2.382, 0.420],
                [2.983, 0.501],
                [3.212, 0.582],
                [3.293, 0.667],
                [3.434, 0.751],
                [3.590, 0.836],
                [4.089, 0.920],
                [4.102, 1.0],
            ]
        },
        "source": "Dynasaur wiki, Rib Fracture page (Forman et al. 2012)",
    },
}
"""Predefined risk-curve parameter sets. Extend with published curves."""


# ---------------------------------------------------------------------------
# Tree builders for the four criteria tabs
# ---------------------------------------------------------------------------

_BINARY_OPS: Dict[str, Tuple[str, str]] = {
    "add": ("data_vector_1", "data_vector_2"),
    "sub": ("data_vector_1", "data_vector_2"),
    "mult": ("data_vector_1", "data_vector_2"),
    "div": ("data_vector_1", "data_vector_2"),
    "abs_add": ("data_vector_1", "data_vector_2"),
    "abs_sub": ("data_vector_1", "data_vector_2"),
    "abs_sub_res": ("data_vector_1", "data_vector_2"),
}

_UNARY_OPS: Dict[str, Tuple[str, ...]] = {
    "abs": ("data_vector",),
    "res": ("data_vector",),
    "transform2origin": ("data_vector",),
}

CHANNEL_MATH_OPERATIONS: Tuple[str, ...] = (
    "none",
    "add",
    "sub",
    "mult",
    "div",
    "abs",
    "res",
    "abs_add",
    "abs_sub",
    "abs_sub_res",
    "transform2origin",
)


def _apply_reducer(tree: dict, reducer: Optional[str]) -> dict:
    """Wrap a tree in a scalar reducer (max/min/absmax)."""
    if reducer is None or reducer == "none":
        return tree
    if reducer not in REDUCERS:
        raise ValueError(f"Unknown reducer {reducer!r}; choose from {REDUCERS}.")
    return function_node(reducer, {"data_vector": tree})


def build_channel_math_tree(
    base_node: dict,
    operation: str = "none",
    operand_node: Optional[dict] = None,
    cfc_value: Optional[float] = None,
    cfc_mirroring: bool = False,
    time_node: Optional[dict] = None,
    reducer: Optional[str] = "max",
) -> dict:
    """Build the function tree for tab 1 (channel math).

    Args:
        base_node: Data node of the first channel.
        operation: Channel-math operation (``CHANNEL_MATH_OPERATIONS``).
        operand_node: Second operand for binary operations (channel data
            node or constant node).
        cfc_value: Optional CFC filter class (e.g. 60, 180, 600); when set
            the tree is wrapped in a ``cfc`` call.
        cfc_mirroring: Mirroring flag for the CFC filter.
        time_node: Time data node required by the CFC filter.
        reducer: Scalar reducer on top (``REDUCERS`` or ``"none"``).

    Returns:
        The root node of the function tree.
    """
    tree = base_node
    if operation and operation != "none":
        if operation in _BINARY_OPS:
            if operand_node is None:
                raise ValueError(f"Operation {operation!r} needs a second operand.")
            first, second = _BINARY_OPS[operation]
            tree = function_node(operation, {first: tree, second: operand_node})
        elif operation in _UNARY_OPS:
            (param,) = _UNARY_OPS[operation]
            tree = function_node(operation, {param: tree})
        else:
            raise ValueError(f"Unknown channel-math operation {operation!r}.")
    if cfc_value is not None:
        if time_node is None:
            raise ValueError("The CFC filter needs a time channel node.")
        tree = function_node(
            "cfc",
            {
                "time": time_node,
                "sampled_array": tree,
                "cfc": cfc_value,
                "mirroring": bool(cfc_mirroring),
            },
        )
    return _apply_reducer(tree, reducer)


def build_stress_strain_tree(
    object_name: str,
    strain_stress: str,
    function: str,
    integration_point: str = "Mean",
    selection: str = "Overall",
    params: Optional[Mapping[str, Any]] = None,
    reducer: Optional[str] = None,
) -> dict:
    """Build the function tree for tab 2 (stress/strain on a part OBJECT)."""
    if function not in STRESS_STRAIN_FUNCTION_SPECS:
        raise ValueError(f"Unknown stress/strain function {function!r}.")
    spec = STRESS_STRAIN_FUNCTION_SPECS[function]
    if spec.requires_volume:
        raise ValueError(
            f"{function} requires a volume definition file, which this build "
            "does not provide."
        )
    param_dict: Dict[str, Any] = {
        "object_data": object_data_node(object_name, strain_stress)
    }
    if spec.common_params:
        param_dict["selection_tension_compression"] = selection
        param_dict["integration_point"] = integration_point
    param_dict.update(params or {})
    tree = function_node(function, param_dict)
    return _apply_reducer(tree, reducer)


def build_index_tree(
    function: str,
    params: Mapping[str, Any],
    reducer: Optional[str] = None,
) -> dict:
    """Build the function tree for tab 3 (named injury indices)."""
    if function not in INJURY_INDEX_SPECS:
        raise ValueError(f"Unknown injury index {function!r}.")
    tree = function_node(function, dict(params))
    return _apply_reducer(tree, reducer)


def build_risk_tree(
    function: str,
    x_value: float,
    params: Optional[Mapping[str, Any]] = None,
) -> dict:
    """Build the function tree for tab 4 (risk curves, typed constant x)."""
    if function not in RISK_FUNCTION_SPECS:
        raise ValueError(f"Unknown risk function {function!r}.")
    # ecdf iterates over x, so it needs a one-element list.
    x: Any = [x_value] if function == "ecdf" else x_value
    param_dict: Dict[str, Any] = {"x": x}
    param_dict.update(params or {})
    return function_node(function, param_dict)


def parse_steps(text: str) -> List[List[float]]:
    """Parse a risk-table textarea into ``[[x, probability], ...]`` rows.

    Accepts one pair per line (``x, probability`` or ``[x, probability]``)
    or a JSON list of pairs.
    """
    import json

    stripped = text.strip()
    if not stripped:
        raise ValueError("The risk table is empty.")
    if stripped.startswith("["):
        rows = json.loads(stripped)
    else:
        rows = []
        for line in stripped.splitlines():
            line = line.strip().strip("[]")
            if not line:
                continue
            rows.append([float(field) for field in line.split(",")])
    parsed: List[List[float]] = []
    for row in rows:
        if len(row) != 2:
            raise ValueError(f"Risk-table row must have 2 columns: {row!r}")
        parsed.append([float(row[0]), float(row[1])])
    if not parsed:
        raise ValueError("The risk table contains no rows.")
    return parsed


# ---------------------------------------------------------------------------
# Entity discovery for the criteria page
# ---------------------------------------------------------------------------


def discover_criteria_entities(
    simulation_files_dir: Union[Path, str],
    keyword_files: Sequence[Union[Path, str]],
) -> dict:
    """Discover channels entities and parts for the criteria page.

    Args:
        simulation_files_dir: Folder containing the ``binout*`` files.
        keyword_files: Keyword files parsed for keyword-sourced groups and
            ``*PART`` cards.

    Returns:
        Dictionary with ``entities`` (group -> {name: id}), ``parts``
        (name -> id) and ``warnings`` (groups that could not be read).
    """
    simulation_dir = Path(simulation_files_dir)
    # *INCLUDE cards are resolved so the whole keyword deck is read.
    keyword_files = resolve_include_files(keyword_files)
    cards_per_file = [read_keywords(str(keyword_file)) for keyword_file in keyword_files]

    entities: Dict[str, Dict[str, Union[int, str]]] = {}
    warnings: List[str] = []
    binout: Optional[Binout] = None
    binout_failed = False

    for group, spec in GROUP_SPECS.items():
        if spec.id_source == "unsupported":
            continue
        if spec.id_source == "keyword":
            found: Dict[str, Union[int, str]] = {}
            for cards in cards_per_file:
                found.update(discover_keyword_entities(spec, cards))
            if found:
                entities[group] = found
        elif spec.id_source == "global":
            entities[group] = {"global": 0}
        else:
            if binout_failed:
                continue
            if binout is None:
                try:
                    binout = _binout_reader(str(simulation_dir / "binout*"))
                except Exception as error:  # noqa: BLE001 - report and continue
                    binout_failed = True
                    warnings.append(f"binout could not be opened: {error}")
                    continue
            try:
                entities[group] = discover_binout_entities(spec, binout, group)
            except ValueError:
                # Group not written by this simulation; skip silently.
                continue

    parts: Dict[str, int] = {}
    for cards in cards_per_file:
        parts.update(get_dyna_parts(cards))

    return {"entities": entities, "parts": parts, "warnings": warnings}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _walk_nodes(node: Any) -> Iterator[dict]:
    """Yield every dict node inside a function tree."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_nodes(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk_nodes(item)


def validate_criterion_entry(
    entry: Mapping[str, Any],
    channel_objects: Mapping[str, Mapping[str, Any]],
    part_object_names: Sequence[str],
) -> None:
    """Validate one criteria entry against the declared objects.

    Raises:
        ValueError: For missing metadata, underscores in ``part_of``
            (Dynasaur derives the stored name by splitting on the first
            underscore), unknown channel/object references, or a tree that
            does not end in a function call.
    """
    name = entry.get("name")
    part_of = entry.get("part_of")
    type_of_criteria = entry.get("type_of_criteria")
    if not name:
        raise ValueError("Criterion name is required.")
    if not part_of:
        raise ValueError("part_of is required.")
    if "_" in part_of:
        raise ValueError(
            f"part_of {part_of!r} must not contain underscores: Dynasaur "
            "derives the stored criterion name by splitting on the first "
            "underscore."
        )
    if type_of_criteria not in CRITERIA_TYPES:
        raise ValueError(
            f"type_of_criteria must be one of {CRITERIA_TYPES}, got {type_of_criteria!r}."
        )
    tree = {key: value for key, value in entry.items() if key not in (
        "name",
        "part_of",
        "type_of_criteria",
    )}
    if "function" not in tree:
        raise ValueError(
            "The criterion tree must end in a function call (e.g. a reducer); "
            "bare channel data returns a curve, not a scalar."
        )
    for node in _walk_nodes(tree):
        if "array" in node:
            object_name = node.get("ID")
            if object_name not in channel_objects:
                raise ValueError(
                    f"Channel object {object_name!r} is not declared; reload "
                    "the data sources and pick the channel again."
                )
            expected_type = channel_objects[object_name]["type"]
            if node.get("type") != expected_type:
                raise ValueError(
                    f"Channel node type {node.get('type')!r} does not match "
                    f"the declared object type {expected_type!r}."
                )
        elif "strain_stress" in node:
            if node.get("ID") not in part_object_names:
                raise ValueError(
                    f"OBJECT {node.get('ID')!r} is not defined; add the "
                    "stress/strain criterion with its part selection first."
                )


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


@dataclass
class CriterionResult:
    """Scalar result of one calculated criterion."""

    key: str
    name: str
    part_of: str
    type_of_criteria: str
    value: Any
    unit: str


@dataclass
class CriteriaRunResult:
    """Outcome of one criteria run."""

    csv_path: Path
    object_definition_path: Path
    criteria_definition_path: Path
    results: List[CriterionResult]
    failed: List[Dict[str, str]]


def run_criteria(
    simulation_files_dir: Union[Path, str],
    channel_objects: Mapping[str, Mapping[str, Any]],
    part_objects: Sequence[Mapping[str, Any]],
    criteria: Sequence[Mapping[str, Any]],
    t_start: Optional[float] = None,
    t_end: Optional[float] = None,
    volume_def_file: Optional[Union[Path, str]] = None,
) -> CriteriaRunResult:
    """Run the defined criteria through the Dynasaur CriteriaController.

    Args:
        simulation_files_dir: Folder containing the ``binout*`` files. HIVE's
            own run folder is created next to it (see
            :mod:`core.io.hive_folder`): the generated definition files go
            to ``_env/<date_time>`` and the results CSV to
            ``data/processed``; earlier outputs are archived to
            ``data/processed/_previous``.
        channel_objects: Mapping of channel object name to OBJECTS entry
            (see :func:`channel_object_entry`).
        part_objects: OBJECTS entries of type ``OBJECT`` (part sets built
            from ``*PART`` cards).
        criteria: Criteria entries with ``name``, ``part_of``,
            ``type_of_criteria`` and the function tree at the top level.
        t_start: Optional start time in the definition file's time unit.
        t_end: Optional end time in the definition file's time unit.
        volume_def_file: Optional volume definition file (needed by csdm).

    Returns:
        A :class:`CriteriaRunResult` with the scalar results and the
        criteria that produced no value.

    Raises:
        ValueError: For invalid entries or empty criteria.
        RuntimeError: When Dynasaur produces no output file at all.
    """
    if not criteria:
        raise ValueError("At least one criterion must be defined.")

    part_object_names = [obj["name"] for obj in part_objects]
    entries: List[dict] = []
    for entry in criteria:
        validate_criterion_entry(entry, channel_objects, part_object_names)
        entries.append(dict(entry))

    objects: List[dict] = [dict(obj) for obj in channel_objects.values()]
    seen_names = {obj["name"] for obj in objects}
    for obj in part_objects:
        if obj["name"] in seen_names:
            raise ValueError(f"Duplicate object name {obj['name']!r}.")
        objects.append(dict(obj))
        seen_names.add(obj["name"])

    simulation_dir = Path(simulation_files_dir)
    folder = run_folder_for(simulation_dir)
    folder.archive_outputs()
    definitions = folder.definition_dir()
    destination = folder.processed
    object_definition = definitions / "object_definition_criteria.def"
    criteria_definition = definitions / "criteria_definition_criteria.def"
    write_object_file(dir=object_definition, objects=objects)
    write_criteria_file(
        dir=criteria_definition,
        data_visualization=[],
        criteria=entries,
    )

    if any(obj.get("type") == "CONTACT" for obj in objects):
        enable_rcforc_resultant_force()

    controller = _criteria_controller(
        calculation_procedure_def_file=str(criteria_definition),
        object_def_file=str(object_definition),
        data_source=str(simulation_dir / "binout*"),
        volume_def_file=str(volume_def_file) if volume_def_file else None,
    )

    failed: List[Dict[str, str]] = []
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
    results: List[CriterionResult] = []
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
            CriterionResult(
                key=key,
                name=entry["name"],
                part_of=entry["part_of"],
                type_of_criteria=entry["type_of_criteria"],
                value=stored.get("Value"),
                unit=str(stored.get("unit", "")),
            )
        )

    destination.mkdir(parents=True, exist_ok=True)
    csv_path = destination / "criteria_results.csv"
    controller.write_CSV(str(destination), filename=csv_path.name)
    if not csv_path.is_file():
        raise RuntimeError("Dynasaur produced no criteria output file.")

    return CriteriaRunResult(
        csv_path=csv_path,
        object_definition_path=object_definition,
        criteria_definition_path=criteria_definition,
        results=results,
        failed=failed,
    )
