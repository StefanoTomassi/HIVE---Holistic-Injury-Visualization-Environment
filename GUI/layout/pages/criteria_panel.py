"""Criteria definition panel for the Dynasaur page (section 3).

Four tabs build scalar criteria as Dynasaur function trees (channel math,
stress/strain on part objects, named injury indices, risk curves). The data
sources are selected once in section 1 of the page
(:mod:`GUI.layout.pages.dynasaur_selection`), shared with the time-series
export; this panel keeps the time window, the criterion builder and the
defined-criteria list. The single run button at the end of the page turns
the specs into run arguments (:func:`criteria_run_arguments`) and executes
them together with the time-series export through
:mod:`core.io.run_combined`. All calculation happens inside Dynasaur.
"""

import json
from typing import Any, Dict, Iterator, List, Optional, Tuple

import dash_bootstrap_components as dbc
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update

from core.io.dynasaur_dictionary import load_dynasaur_dictionary
from core.io.run_criteria import (
    CHANNEL_MATH_OPERATIONS,
    CRITERIA_TYPES,
    INJURY_INDEX_SPECS,
    REDUCERS,
    RISK_CURVE_LIBRARY,
    RISK_FUNCTION_SPECS,
    STRESS_STRAIN_FUNCTION_SPECS,
    ChannelRef,
    ParamSpec,
    build_channel_math_tree,
    build_index_tree,
    build_risk_tree,
    build_stress_strain_tree,
    channel_node,
    channel_object_entry,
    channel_object_name,
    channel_value,
    constant_node,
    parse_steps,
    split_channel_value,
)

MEASUREMENTS = load_dynasaur_dictionary()

#: Store of the data sources selected in section 1 of the page (owned by
#: :mod:`GUI.layout.pages.dynasaur_selection`; defined here so both modules
#: share one constant without a circular import).
SOURCE_STORE_ID = "dynasaur-source-store"
#: Store of the entity discovery produced by "Load data sources" (section 1).
DISCOVERY_STORE_ID = "crit-discovery-store"

_BINARY_OPERATIONS = ("add", "sub", "mult", "div", "abs_add", "abs_sub", "abs_sub_res")


# ---------------------------------------------------------------------------
# Layout helpers
# ---------------------------------------------------------------------------


def _alert(message: str, color: str = "warning") -> dbc.Alert:
    return dbc.Alert(message, color=color, className="mb-0 mt-2")


def _metadata_inputs(tab: str, default_type: str) -> dbc.Row:
    """Name / part_of / type_of_criteria inputs shared by all tabs."""
    return dbc.Row(
        [
            dbc.Col(
                dcc.Input(
                    id={"type": "crit-name", "tab": tab},
                    placeholder="Criterion name",
                    type="text",
                ),
                md=4,
            ),
            dbc.Col(
                dcc.Input(
                    id={"type": "crit-partof", "tab": tab},
                    placeholder="part_of (e.g. HEAD — no underscores)",
                    type="text",
                ),
                md=4,
            ),
            dbc.Col(
                dcc.Dropdown(
                    id={"type": "crit-type", "tab": tab},
                    options=[{"label": t, "value": t} for t in CRITERIA_TYPES],
                    value=default_type,
                    clearable=False,
                ),
                md=4,
            ),
        ],
        className="mb-2",
    )


def _channel_dropdown(
    tab: str,
    slot: str,
    options: Optional[List[dict]] = None,
    placeholder: str = "group / entity / channel",
) -> dcc.Dropdown:
    return dcc.Dropdown(
        id={"type": "crit-channel", "tab": tab, "slot": slot},
        options=options or [],
        placeholder=placeholder,
        searchable=True,
    )


def _reducer_dropdown(tab: str, value: str) -> dcc.Dropdown:
    options = [{"label": "none (raw function result)", "value": "none"}] + [
        {"label": reducer, "value": reducer} for reducer in REDUCERS
    ]
    return dcc.Dropdown(
        id={"type": "crit-reducer", "tab": tab},
        options=options,
        value=value,
        clearable=False,
    )


def _param_input(
    tab: str,
    param: ParamSpec,
    prefix: str,
    default: Any = None,
) -> Any:
    """Render one parameter input from its ParamSpec."""
    base_id = {"type": prefix, "tab": tab, "param": param.name}
    value = default if default is not None else param.default
    if param.kind in ("number", "integer"):
        return dbc.Input(
            id={**base_id, "field": "value"},
            type="number",
            value=value,
            step=1 if param.kind == "integer" else "any",
            placeholder=param.label,
        )
    if param.kind == "choice":
        return dcc.Dropdown(
            id={**base_id, "field": "value"},
            options=[{"label": choice, "value": choice} for choice in param.choices],
            value=value,
            clearable=False,
        )
    if param.kind == "steps":
        text = ""
        if value:
            text = "\n".join(f"{x}, {probability}" for x, probability in value)
        return dcc.Textarea(
            id={**base_id, "field": "value"},
            value=text,
            placeholder="x, probability — one pair per line",
            style={"width": "100%", "minHeight": "110px"},
        )
    if param.kind == "constant_node":
        return dbc.Row(
            [
                dbc.Col(
                    dbc.Input(
                        id={**base_id, "field": "value"},
                        type="number",
                        placeholder="Value",
                    ),
                    md=6,
                ),
                dbc.Col(
                    dbc.Input(
                        id={**base_id, "field": "unit"},
                        type="text",
                        value=param.unit,
                        placeholder="Unit",
                    ),
                    md=6,
                ),
            ],
            className="mb-1",
        )
    raise ValueError(f"Unsupported parameter kind {param.kind!r}.")


def _add_button(tab: str) -> dbc.Button:
    return dbc.Button(
        "Add criterion",
        id={"type": "crit-add", "tab": tab},
        color="secondary",
        className="mt-2",
    )


def _feedback(tab: str) -> html.Div:
    return html.Div(id={"type": "crit-feedback", "tab": tab})


# ---------------------------------------------------------------------------
# Tab layouts
# ---------------------------------------------------------------------------


def _tab1_layout() -> html.Div:
    return html.Div(
        [
            html.P(
                "Build a scalar criterion from channels: pick a channel, an "
                "optional operation with a second channel or a constant, an "
                "optional CFC filter, and the reducer on top."
            ),
            html.Label("Channel A"),
            html.Div(id="crit-tab1-channel-a-container"),
            html.Label("Operation"),
            dcc.Dropdown(
                id={"type": "crit-op", "tab": "1"},
                options=[
                    {"label": operation, "value": operation}
                    for operation in CHANNEL_MATH_OPERATIONS
                ],
                value="none",
                clearable=False,
            ),
            html.Label("Operand for binary operations"),
            dbc.RadioItems(
                id={"type": "crit-operand-kind", "tab": "1"},
                options=[
                    {"label": "Channel B", "value": "channel"},
                    {"label": "Constant", "value": "constant"},
                ],
                value="channel",
                inline=True,
            ),
            html.Div(id="crit-tab1-channel-b-container"),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Input(
                            id={"type": "crit-operand-value", "tab": "1"},
                            type="number",
                            placeholder="Constant value",
                        ),
                        md=6,
                    ),
                    dbc.Col(
                        dbc.Input(
                            id={"type": "crit-operand-unit", "tab": "1"},
                            type="text",
                            placeholder="Unit (e.g. N)",
                        ),
                        md=6,
                    ),
                ],
                className="mb-2",
            ),
            html.Label("CFC filter (optional)"),
            dbc.Checkbox(
                id={"type": "crit-cfc-enabled", "tab": "1"},
                label="Apply CFC filter",
                className="mb-1",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Input(
                            id={"type": "crit-cfc-value", "tab": "1"},
                            type="number",
                            placeholder="CFC class (e.g. 180)",
                        ),
                        md=6,
                    ),
                    dbc.Col(
                        dbc.Checkbox(
                            id={"type": "crit-cfc-mirroring", "tab": "1"},
                            label="Mirroring",
                        ),
                        md=6,
                    ),
                ],
                className="mb-2",
            ),
            html.Label("Reducer (required — channel math returns curves)"),
            _reducer_dropdown("1", "max"),
            html.Hr(),
            _metadata_inputs("1", "kinematic"),
            _add_button("1"),
            _feedback("1"),
        ]
    )


def _tab2_layout() -> html.Div:
    function_options = []
    for key, spec in STRESS_STRAIN_FUNCTION_SPECS.items():
        option = {"label": spec.label, "value": key}
        if spec.requires_volume:
            option["disabled"] = True
        function_options.append(option)
    return html.Div(
        [
            html.P(
                "Stress/strain criteria on a part object. Load the data "
                "sources first, then pick parts from the keyword *PART cards."
            ),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Input(
                            id={"type": "crit-objname", "tab": "2"},
                            type="text",
                            placeholder="Object name (e.g. Ribs)",
                        ),
                        md=6,
                    ),
                    dbc.Col(
                        html.Div(id="crit-tab2-parts-container"),
                        md=6,
                    ),
                ],
                className="mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.RadioItems(
                            id={"type": "crit-strainstress", "tab": "2"},
                            options=[
                                {"label": "Strain", "value": "Strain"},
                                {"label": "Stress", "value": "Stress"},
                            ],
                            value="Strain",
                            inline=True,
                        ),
                        md=6,
                    ),
                    dbc.Col(
                        dcc.Dropdown(
                            id={"type": "crit-ip", "tab": "2"},
                            options=[
                                {"label": label, "value": label}
                                for label in ("Max", "Mean", "Min")
                            ],
                            value="Mean",
                            clearable=False,
                        ),
                        md=3,
                    ),
                    dbc.Col(
                        dcc.Dropdown(
                            id={"type": "crit-tc", "tab": "2"},
                            options=[
                                {"label": label, "value": label}
                                for label in (
                                    "Overall",
                                    "Tension",
                                    "Compression",
                                    "vonMises",
                                )
                            ],
                            value="Overall",
                            clearable=False,
                        ),
                        md=3,
                    ),
                ],
                className="mb-2",
            ),
            html.Label("Function"),
            dcc.Dropdown(
                id={"type": "crit-ssfunc", "tab": "2"},
                options=function_options,
                value="percentile",
                clearable=False,
            ),
            html.Div(id="crit-ssparams-container"),
            html.Label("Reducer (required for curve-returning functions)"),
            _reducer_dropdown("2", "none"),
            html.Hr(),
            _metadata_inputs("2", "injury"),
            _add_button("2"),
            _feedback("2"),
        ]
    )


def _tab3_layout() -> html.Div:
    return html.Div(
        [
            html.P(
                "Named injury indices. The parameter form follows the selected "
                "index; curve-returning indices need a reducer on top."
            ),
            html.Label("Injury index"),
            dcc.Dropdown(
                id={"type": "crit-index", "tab": "3"},
                options=[
                    {"label": spec.label, "value": key}
                    for key, spec in INJURY_INDEX_SPECS.items()
                ],
                value="HIC_15",
                clearable=False,
            ),
            html.Div(id="crit-indexparams-container"),
            html.Label("Reducer"),
            _reducer_dropdown("3", "max"),
            html.Hr(),
            _metadata_inputs("3", "injury"),
            _add_button("3"),
            _feedback("3"),
        ]
    )


def _tab4_layout() -> html.Div:
    return html.Div(
        [
            html.P(
                "Injury risk curves. Curve parameters come from the predefined "
                "library or from custom entry; x is a typed constant."
            ),
            html.Label("Risk function"),
            dcc.Dropdown(
                id={"type": "crit-riskfunc", "tab": "4"},
                options=[
                    {"label": spec.label, "value": key}
                    for key, spec in RISK_FUNCTION_SPECS.items()
                ],
                value="ccdf_weibull",
                clearable=False,
            ),
            html.Label("Predefined parameters (optional)"),
            dcc.Dropdown(
                id={"type": "crit-risklib", "tab": "4"},
                options=[
                    {"label": entry["label"], "value": key}
                    for key, entry in RISK_CURVE_LIBRARY.items()
                ],
                value=None,
                placeholder="Custom parameters",
                clearable=True,
            ),
            html.Div(id="crit-riskparams-container"),
            html.Label("x — criterion value (typed constant)"),
            dbc.Input(
                id={"type": "crit-riskx", "tab": "4"},
                type="number",
                placeholder="e.g. 700",
                className="mb-2",
            ),
            html.Hr(),
            _metadata_inputs("4", "risk"),
            _add_button("4"),
            _feedback("4"),
        ]
    )


# ---------------------------------------------------------------------------
# Panel layout
# ---------------------------------------------------------------------------


def criteria_panel() -> html.Div:
    """Render the criteria generation panel (section 3 of the Dynasaur page)."""
    return html.Div(
        [
            html.P(
                "Uses the data sources selected in section 1 of this page. Click "
                "\"Load data sources\" there first, so the channel pickers offer "
                "the entities of this run.",
                className="small text-muted",
            ),
            html.H5("Time window (ms, optional)"),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Input(
                            id="crit-t-start",
                            type="number",
                            placeholder="t_start",
                        ),
                        md=3,
                    ),
                    dbc.Col(
                        dbc.Input(
                            id="crit-t-end",
                            type="number",
                            placeholder="t_end",
                        ),
                        md=3,
                    ),
                ],
                className="mb-3",
            ),
            html.H5("Criterion builder"),
            dbc.Tabs(
                [
                    dbc.Tab(_tab1_layout(), label="1. Channel math", tab_id="tab1"),
                    dbc.Tab(_tab2_layout(), label="2. Stress/strain", tab_id="tab2"),
                    dbc.Tab(_tab3_layout(), label="3. Injury indices", tab_id="tab3"),
                    dbc.Tab(_tab4_layout(), label="4. Risk curves", tab_id="tab4"),
                ],
                id="crit-tabs",
                className="mb-3",
            ),
            html.H5("Defined criteria"),
            html.Div(id="crit-list-table"),
            dcc.Store(id=DISCOVERY_STORE_ID, data={}),
            dcc.Store(id="crit-list-store", data=[]),
        ]
    )


# ---------------------------------------------------------------------------
# Callback helpers
# ---------------------------------------------------------------------------


def _channel_options(discovered: Optional[dict]) -> List[dict]:
    """Flattened channel picker options from the discovery store."""
    entities = (discovered or {}).get("entities", {})
    options: List[dict] = []
    for group, group_entities in entities.items():
        if group not in MEASUREMENTS:
            continue
        channels = dict(MEASUREMENTS[group]["measurements"])
        channels.setdefault("time", "Time")
        for entity_name in group_entities:
            for channel, description in channels.items():
                options.append(
                    {
                        "label": f"{group} / {entity_name} / {channel} ({description})",
                        "value": channel_value(group, entity_name, channel),
                    }
                )
    return options


def component_entries(entries: List[Any]) -> Iterator[Dict[str, Any]]:
    """Yield the per-component ``{id, property, value}`` dicts of a context list.

    Dash sends one entry per declared Input/State argument in
    ``ctx.inputs_list`` / ``ctx.states_list``: a plain argument's entry is a
    single dict, a wildcard (ALL) argument's entry is a *list* of
    per-component dicts. This flattens both cases.
    """
    for entry in entries:
        if isinstance(entry, list):
            yield from entry
        else:
            yield entry


def _states() -> Dict[str, Any]:
    """Map stringified component id -> value from ``ctx.states_list``."""
    result: Dict[str, Any] = {}
    for state in component_entries(ctx.states_list):
        result[json.dumps(state["id"], sort_keys=True)] = state.get("value")
    return result


def _get(states: Dict[str, Any], component_id: Any) -> Any:
    return states.get(json.dumps(component_id, sort_keys=True))


def _metadata(states: Dict[str, Any], tab: str) -> Tuple[str, str, str]:
    name = (_get(states, {"type": "crit-name", "tab": tab}) or "").strip()
    part_of = (_get(states, {"type": "crit-partof", "tab": tab}) or "").strip()
    type_of_criteria = _get(states, {"type": "crit-type", "tab": tab})
    return name, part_of, type_of_criteria


def _validate_metadata(name: str, part_of: str, type_of_criteria: str) -> Optional[str]:
    if not name:
        return "Criterion name is required."
    if not part_of:
        return "part_of is required."
    if "_" in part_of:
        return "part_of must not contain underscores (Dynasaur name derivation)."
    if type_of_criteria not in CRITERIA_TYPES:
        return f"type_of_criteria must be one of {CRITERIA_TYPES}."
    return None


def _resolve_channel(
    states: Dict[str, Any],
    discovered: Optional[dict],
    tab: str,
    slot: str,
) -> Tuple[Optional[ChannelRef], Optional[str]]:
    value = _get(states, {"type": "crit-channel", "tab": tab, "slot": slot})
    if not value:
        return None, "Pick a channel first (load the data sources)."
    group, entity_name, channel = split_channel_value(value)
    entities = (discovered or {}).get("entities", {})
    entity_id = entities.get(group, {}).get(entity_name)
    if entity_id is None:
        return None, (
            f"Entity {entity_name!r} was not found in group {group!r}; "
            "reload the data sources."
        )
    return ChannelRef(group, entity_name, entity_id, channel), None


def _append_spec(states: Dict[str, Any], spec: dict) -> Any:
    """Append a spec to the list store, rejecting duplicate name/part_of."""
    specs = list(_get(states, "crit-list-store") or [])
    duplicate = any(
        existing["name"] == spec["name"] and existing["part_of"] == spec["part_of"]
        for existing in specs
    )
    if duplicate:
        return no_update
    specs.append(spec)
    return specs


def _duplicate_feedback(states: Dict[str, Any], spec: dict) -> bool:
    specs = list(_get(states, "crit-list-store") or [])
    return any(
        existing["name"] == spec["name"] and existing["part_of"] == spec["part_of"]
        for existing in specs
    )


# ---------------------------------------------------------------------------
# Callback registration
# ---------------------------------------------------------------------------


def register_criteria_panel_callbacks(app: Dash) -> None:
    """Register all callbacks of the criteria generation panel."""

    @app.callback(
        Output("crit-tab1-channel-a-container", "children"),
        Output("crit-tab1-channel-b-container", "children"),
        Input(DISCOVERY_STORE_ID, "data"),
    )
    def render_tab1_channels(discovered):
        """Render the tab-1 channel pickers with options from the discovery.

        Rendering (instead of filling wildcard outputs) avoids counting
        matched components and always gives fresh dropdowns fresh options.
        """
        options = _channel_options(discovered)
        return (
            _channel_dropdown("1", "A", options=options),
            _channel_dropdown("1", "B", options=options),
        )

    @app.callback(
        Output("crit-tab2-parts-container", "children"),
        Input(DISCOVERY_STORE_ID, "data"),
    )
    def render_tab2_parts(discovered):
        parts = (discovered or {}).get("parts", {})
        options = [
            {"label": f"{name} (id {part_id})", "value": name}
            for name, part_id in parts.items()
        ]
        return dcc.Dropdown(
            id={"type": "crit-parts", "tab": "2"},
            options=options,
            multi=True,
            placeholder="Parts (*PART cards)",
        )

    @app.callback(
        Output("crit-ssparams-container", "children"),
        Input({"type": "crit-ssfunc", "tab": "2"}, "value"),
    )
    def render_ss_params(function):
        spec = STRESS_STRAIN_FUNCTION_SPECS.get(function)
        if spec is None:
            return []
        children = []
        if spec.note:
            children.append(html.P(spec.note, className="text-muted small"))
        for param in spec.params:
            children.append(html.Label(param.label))
            children.append(_param_input("2", param, "crit-ssparam"))
        return children

    @app.callback(
        Output("crit-indexparams-container", "children"),
        Input({"type": "crit-index", "tab": "3"}, "value"),
        State(DISCOVERY_STORE_ID, "data"),
    )
    def render_index_params(function, discovered):
        spec = INJURY_INDEX_SPECS.get(function)
        if spec is None:
            return []
        options = _channel_options(discovered)
        children = []
        if spec.note:
            children.append(html.P(spec.note, className="text-muted small"))
        for param in spec.params:
            if param.kind == "channel":
                children.append(html.Label(param.label))
                children.append(
                    _channel_dropdown("3", f"param:{param.name}", options=options)
                )
            elif param.kind == "channels":
                for channel in param.channels:
                    children.append(
                        html.Label(
                            f"{param.label} — {channel}", className="small"
                        )
                    )
                    children.append(
                        _channel_dropdown(
                            "3", f"param:{param.name}:{channel}", options=options
                        )
                    )
            else:
                children.append(html.Label(param.label))
                children.append(_param_input("3", param, "crit-iparam"))
        return children

    @app.callback(
        Output("crit-riskparams-container", "children"),
        Input({"type": "crit-riskfunc", "tab": "4"}, "value"),
        Input({"type": "crit-risklib", "tab": "4"}, "value"),
    )
    def render_risk_params(function, library_key):
        spec = RISK_FUNCTION_SPECS.get(function)
        if spec is None:
            return []
        preset = None
        if library_key and library_key in RISK_CURVE_LIBRARY:
            entry = RISK_CURVE_LIBRARY[library_key]
            if entry["function"] != function:
                return [
                    _alert(
                        f"Library entry '{entry['label']}' belongs to function "
                        f"'{entry['function']}'; select that function or clear "
                        "the library selection."
                    )
                ]
            preset = entry["params"]
        children = []
        if spec.note:
            children.append(html.P(spec.note, className="text-muted small"))
        for param in spec.params:
            children.append(html.Label(param.label))
            default = (preset or {}).get(param.name, param.default)
            children.append(_param_input("4", param, "crit-rparam", default=default))
        return children

    # -- Tab 1: channel math -------------------------------------------------

    @app.callback(
        Output("crit-list-store", "data", allow_duplicate=True),
        Output({"type": "crit-feedback", "tab": "1"}, "children"),
        Input({"type": "crit-add", "tab": "1"}, "n_clicks"),
        State({"type": "crit-name", "tab": ALL}, "value"),
        State({"type": "crit-partof", "tab": ALL}, "value"),
        State({"type": "crit-type", "tab": ALL}, "value"),
        State({"type": "crit-channel", "tab": ALL, "slot": ALL}, "value"),
        State({"type": "crit-op", "tab": ALL}, "value"),
        State({"type": "crit-operand-kind", "tab": ALL}, "value"),
        State({"type": "crit-operand-value", "tab": ALL}, "value"),
        State({"type": "crit-operand-unit", "tab": ALL}, "value"),
        State({"type": "crit-cfc-enabled", "tab": ALL}, "value"),
        State({"type": "crit-cfc-value", "tab": ALL}, "value"),
        State({"type": "crit-cfc-mirroring", "tab": ALL}, "value"),
        State({"type": "crit-reducer", "tab": ALL}, "value"),
        State(DISCOVERY_STORE_ID, "data"),
        State("crit-list-store", "data"),
        prevent_initial_call=True,
    )
    def add_tab1(n_clicks, *args):
        states = _states()
        discovered = _get(states, DISCOVERY_STORE_ID)
        name, part_of, type_of_criteria = _metadata(states, "1")
        error = _validate_metadata(name, part_of, type_of_criteria)
        if error:
            return no_update, _alert(error)

        base_ref, error = _resolve_channel(states, discovered, "1", "A")
        if error:
            return no_update, _alert(error)

        operation = _get(states, {"type": "crit-op", "tab": "1"}) or "none"
        operand_node = None
        channel_objects = {
            channel_object_name(base_ref): channel_object_entry(base_ref)
        }
        if operation in _BINARY_OPERATIONS:
            kind = _get(states, {"type": "crit-operand-kind", "tab": "1"}) or "channel"
            if kind == "channel":
                operand_ref, error = _resolve_channel(states, discovered, "1", "B")
                if error:
                    return no_update, _alert(error)
                operand_node = channel_node(operand_ref)
                channel_objects[channel_object_name(operand_ref)] = channel_object_entry(
                    operand_ref
                )
            else:
                value = _get(states, {"type": "crit-operand-value", "tab": "1"})
                unit = (
                    _get(states, {"type": "crit-operand-unit", "tab": "1"}) or ""
                ).strip()
                if value is None:
                    return no_update, _alert("Enter the constant operand value.")
                operand_node = constant_node(value, unit or None)

        cfc_value = None
        time_node = None
        if _get(states, {"type": "crit-cfc-enabled", "tab": "1"}):
            cfc_value = _get(states, {"type": "crit-cfc-value", "tab": "1"})
            if cfc_value is None:
                return no_update, _alert("Enter the CFC class.")
            time_ref = ChannelRef(
                base_ref.group, base_ref.entity_name, base_ref.entity_id, "time"
            )
            time_node = channel_node(time_ref)

        reducer = _get(states, {"type": "crit-reducer", "tab": "1"}) or "none"
        if reducer == "none":
            return no_update, _alert(
                "Channel math returns curves — pick a reducer (max/min/absmax)."
            )
        try:
            tree = build_channel_math_tree(
                channel_node(base_ref),
                operation=operation,
                operand_node=operand_node,
                cfc_value=cfc_value,
                cfc_mirroring=bool(
                    _get(states, {"type": "crit-cfc-mirroring", "tab": "1"})
                ),
                time_node=time_node,
                reducer=reducer,
            )
        except ValueError as build_error:
            return no_update, _alert(str(build_error))

        spec = {
            "tab": "1",
            "name": name,
            "part_of": part_of,
            "type_of_criteria": type_of_criteria,
            "tree": tree,
            "channel_objects": channel_objects,
            "part_objects": [],
            "summary": (
                f"{reducer}({operation}({base_ref.entity_name}/{base_ref.channel}))"
            ),
        }
        if _duplicate_feedback(states, spec):
            return no_update, _alert("A criterion with this name and part_of exists.")
        return _append_spec(states, spec), _alert(f"Added '{name}'.", "success")

    # -- Tab 2: stress/strain ------------------------------------------------

    @app.callback(
        Output("crit-list-store", "data", allow_duplicate=True),
        Output({"type": "crit-feedback", "tab": "2"}, "children"),
        Input({"type": "crit-add", "tab": "2"}, "n_clicks"),
        State({"type": "crit-name", "tab": ALL}, "value"),
        State({"type": "crit-partof", "tab": ALL}, "value"),
        State({"type": "crit-type", "tab": ALL}, "value"),
        State({"type": "crit-objname", "tab": ALL}, "value"),
        State({"type": "crit-parts", "tab": ALL}, "value"),
        State({"type": "crit-strainstress", "tab": ALL}, "value"),
        State({"type": "crit-ip", "tab": ALL}, "value"),
        State({"type": "crit-tc", "tab": ALL}, "value"),
        State({"type": "crit-ssfunc", "tab": ALL}, "value"),
        State({"type": "crit-ssparam", "tab": ALL, "param": ALL, "field": ALL}, "value"),
        State({"type": "crit-reducer", "tab": ALL}, "value"),
        State(DISCOVERY_STORE_ID, "data"),
        State("crit-list-store", "data"),
        prevent_initial_call=True,
    )
    def add_tab2(n_clicks, *args):
        states = _states()
        discovered = _get(states, DISCOVERY_STORE_ID)
        name, part_of, type_of_criteria = _metadata(states, "2")
        error = _validate_metadata(name, part_of, type_of_criteria)
        if error:
            return no_update, _alert(error)

        object_name = (_get(states, {"type": "crit-objname", "tab": "2"}) or "").strip()
        part_names = _get(states, {"type": "crit-parts", "tab": "2"}) or []
        parts = (discovered or {}).get("parts", {})
        if not object_name:
            return no_update, _alert("Enter an object name.")
        if not part_names:
            return no_update, _alert("Select at least one part (*PART cards).")
        missing = [part for part in part_names if part not in parts]
        if missing:
            return no_update, _alert(f"Parts not found: {', '.join(missing)}")

        function = _get(states, {"type": "crit-ssfunc", "tab": "2"})
        function_spec = STRESS_STRAIN_FUNCTION_SPECS.get(function)
        if function_spec is None:
            return no_update, _alert("Select a stress/strain function.")
        if function_spec.requires_volume:
            return no_update, _alert(
                f"{function} needs a volume definition file — not in this build."
            )

        params = {}
        for param in function_spec.params:
            raw = _get(
                states,
                {"type": "crit-ssparam", "tab": "2", "param": param.name, "field": "value"},
            )
            if raw is None and param.required:
                return no_update, _alert(f"Fill parameter: {param.label}.")
            if raw is None:
                continue
            params[param.name] = (
                int(raw) if param.kind == "integer" else float(raw)
            ) if param.kind in ("number", "integer") else raw

        reducer = _get(states, {"type": "crit-reducer", "tab": "2"}) or "none"
        if function_spec.returns_curve and reducer == "none":
            return no_update, _alert(
                "This function returns a curve — pick a reducer on top."
            )
        try:
            tree = build_stress_strain_tree(
                object_name,
                _get(states, {"type": "crit-strainstress", "tab": "2"}) or "Strain",
                function,
                integration_point=_get(states, {"type": "crit-ip", "tab": "2"}) or "Mean",
                selection=_get(states, {"type": "crit-tc", "tab": "2"}) or "Overall",
                params=params,
                reducer=reducer,
            )
        except ValueError as build_error:
            return no_update, _alert(str(build_error))

        spec = {
            "tab": "2",
            "name": name,
            "part_of": part_of,
            "type_of_criteria": type_of_criteria,
            "tree": tree,
            "channel_objects": {},
            "part_objects": [
                {
                    "type": "OBJECT",
                    "name": object_name,
                    "id": [parts[part] for part in part_names],
                }
            ],
            "summary": f"{function}({object_name}, {len(part_names)} parts)",
        }
        if _duplicate_feedback(states, spec):
            return no_update, _alert("A criterion with this name and part_of exists.")
        return _append_spec(states, spec), _alert(f"Added '{name}'.", "success")

    # -- Tab 3: injury indices ------------------------------------------------

    @app.callback(
        Output("crit-list-store", "data", allow_duplicate=True),
        Output({"type": "crit-feedback", "tab": "3"}, "children"),
        Input({"type": "crit-add", "tab": "3"}, "n_clicks"),
        State({"type": "crit-name", "tab": ALL}, "value"),
        State({"type": "crit-partof", "tab": ALL}, "value"),
        State({"type": "crit-type", "tab": ALL}, "value"),
        State({"type": "crit-index", "tab": ALL}, "value"),
        State({"type": "crit-channel", "tab": ALL, "slot": ALL}, "value"),
        State({"type": "crit-iparam", "tab": ALL, "param": ALL, "field": ALL}, "value"),
        State({"type": "crit-reducer", "tab": ALL}, "value"),
        State(DISCOVERY_STORE_ID, "data"),
        State("crit-list-store", "data"),
        prevent_initial_call=True,
    )
    def add_tab3(n_clicks, *args):
        states = _states()
        discovered = _get(states, DISCOVERY_STORE_ID)
        name, part_of, type_of_criteria = _metadata(states, "3")
        error = _validate_metadata(name, part_of, type_of_criteria)
        if error:
            return no_update, _alert(error)

        function = _get(states, {"type": "crit-index", "tab": "3"})
        function_spec = INJURY_INDEX_SPECS.get(function)
        if function_spec is None:
            return no_update, _alert("Select an injury index.")

        params: Dict[str, Any] = {}
        channel_objects: Dict[str, dict] = {}
        for param in function_spec.params:
            if param.kind == "channel":
                ref, error = _resolve_channel(
                    states, discovered, "3", f"param:{param.name}"
                )
                if error:
                    return no_update, _alert(f"{param.label}: {error}")
                params[param.name] = channel_node(ref)
                channel_objects[channel_object_name(ref)] = channel_object_entry(ref)
            elif param.kind == "channels":
                refs = []
                for channel in param.channels:
                    ref, error = _resolve_channel(
                        states, discovered, "3", f"param:{param.name}:{channel}"
                    )
                    if error:
                        return no_update, _alert(f"{param.label}: {error}")
                    refs.append(ref)
                if len({(ref.group, ref.entity_name) for ref in refs}) != 1:
                    return no_update, _alert(
                        f"{param.label}: all channels must come from the same entity."
                    )
                first = refs[0]
                params[param.name] = channel_node(
                    first, channels=[ref.channel for ref in refs]
                )
                channel_objects[channel_object_name(first)] = channel_object_entry(first)
            elif param.kind in ("number", "integer"):
                raw = _get(
                    states,
                    {"type": "crit-iparam", "tab": "3", "param": param.name, "field": "value"},
                )
                if raw is None and param.required:
                    return no_update, _alert(f"Fill parameter: {param.label}.")
                if raw is not None:
                    params[param.name] = (
                        int(raw) if param.kind == "integer" else float(raw)
                    )
            elif param.kind == "choice":
                params[param.name] = _get(
                    states,
                    {"type": "crit-iparam", "tab": "3", "param": param.name, "field": "value"},
                ) or param.default
            elif param.kind == "constant_node":
                raw = _get(
                    states,
                    {"type": "crit-iparam", "tab": "3", "param": param.name, "field": "value"},
                )
                unit = _get(
                    states,
                    {"type": "crit-iparam", "tab": "3", "param": param.name, "field": "unit"},
                ) or param.unit
                if raw is None:
                    return no_update, _alert(f"Fill parameter: {param.label}.")
                params[param.name] = constant_node(raw, unit or None)

        reducer = _get(states, {"type": "crit-reducer", "tab": "3"}) or "none"
        if function_spec.returns_curve and reducer == "none":
            return no_update, _alert(
                "This index returns a curve — pick a reducer on top."
            )
        tree = build_index_tree(function, params, reducer=reducer)

        spec = {
            "tab": "3",
            "name": name,
            "part_of": part_of,
            "type_of_criteria": type_of_criteria,
            "tree": tree,
            "channel_objects": channel_objects,
            "part_objects": [],
            "summary": f"{reducer}({function})",
        }
        if _duplicate_feedback(states, spec):
            return no_update, _alert("A criterion with this name and part_of exists.")
        return _append_spec(states, spec), _alert(f"Added '{name}'.", "success")

    # -- Tab 4: risk curves ---------------------------------------------------

    @app.callback(
        Output("crit-list-store", "data", allow_duplicate=True),
        Output({"type": "crit-feedback", "tab": "4"}, "children"),
        Input({"type": "crit-add", "tab": "4"}, "n_clicks"),
        State({"type": "crit-name", "tab": ALL}, "value"),
        State({"type": "crit-partof", "tab": ALL}, "value"),
        State({"type": "crit-type", "tab": ALL}, "value"),
        State({"type": "crit-riskfunc", "tab": ALL}, "value"),
        State({"type": "crit-rparam", "tab": ALL, "param": ALL, "field": ALL}, "value"),
        State({"type": "crit-riskx", "tab": ALL}, "value"),
        State("crit-list-store", "data"),
        prevent_initial_call=True,
    )
    def add_tab4(n_clicks, *args):
        states = _states()
        name, part_of, type_of_criteria = _metadata(states, "4")
        error = _validate_metadata(name, part_of, type_of_criteria)
        if error:
            return no_update, _alert(error)

        function = _get(states, {"type": "crit-riskfunc", "tab": "4"})
        function_spec = RISK_FUNCTION_SPECS.get(function)
        if function_spec is None:
            return no_update, _alert("Select a risk function.")
        x_value = _get(states, {"type": "crit-riskx", "tab": "4"})
        if x_value is None:
            return no_update, _alert("Enter the x value (typed constant).")

        params: Dict[str, Any] = {}
        for param in function_spec.params:
            raw = _get(
                states,
                {"type": "crit-rparam", "tab": "4", "param": param.name, "field": "value"},
            )
            if param.kind == "steps":
                try:
                    params[param.name] = parse_steps(raw or "")
                except ValueError as parse_error:
                    return no_update, _alert(str(parse_error))
            else:
                if raw is None and param.required:
                    return no_update, _alert(f"Fill parameter: {param.label}.")
                if raw is not None:
                    params[param.name] = float(raw)

        tree = build_risk_tree(function, float(x_value), params)
        spec = {
            "tab": "4",
            "name": name,
            "part_of": part_of,
            "type_of_criteria": type_of_criteria,
            "tree": tree,
            "channel_objects": {},
            "part_objects": [],
            "summary": f"{function}(x={x_value})",
        }
        if _duplicate_feedback(states, spec):
            return no_update, _alert("A criterion with this name and part_of exists.")
        return _append_spec(states, spec), _alert(f"Added '{name}'.", "success")

    # -- Criteria list ---------------------------------------------------------

    @app.callback(
        Output("crit-list-table", "children"),
        Input("crit-list-store", "data"),
    )
    def render_criteria_list(specs):
        specs = specs or []
        if not specs:
            return html.P("No criteria defined yet.", className="text-muted")
        rows = [
            html.Tr(
                [
                    html.Th("#"),
                    html.Th("Tab"),
                    html.Th("Name"),
                    html.Th("part_of"),
                    html.Th("Type"),
                    html.Th("Summary"),
                    html.Th(""),
                ]
            )
        ]
        for index, spec in enumerate(specs):
            rows.append(
                html.Tr(
                    [
                        html.Td(index + 1),
                        html.Td(spec["tab"]),
                        html.Td(spec["name"]),
                        html.Td(spec["part_of"]),
                        html.Td(spec["type_of_criteria"]),
                        html.Td(spec.get("summary", "")),
                        html.Td(
                            dbc.Button(
                                "Remove",
                                id={"type": "crit-delete", "index": index},
                                size="sm",
                                color="link",
                            )
                        ),
                    ]
                )
            )
        return dbc.Table(rows, bordered=True, size="sm")

    @app.callback(
        Output("crit-list-store", "data", allow_duplicate=True),
        Input({"type": "crit-delete", "index": ALL}, "n_clicks"),
        State("crit-list-store", "data"),
        prevent_initial_call=True,
    )
    def delete_criterion(n_clicks, specs):
        # The wildcard Input also fires when the table re-renders and fresh
        # "Remove" buttons enter the layout (prevent_initial_call does not
        # cover input-triggered fires on new layout chunks). A fresh button
        # has n_clicks = 0; only a genuine click — a triggered entry with a
        # truthy value — may delete a criterion.
        clicked = [entry for entry in ctx.triggered if entry.get("value")]
        if not clicked:
            return no_update
        prop_id = clicked[0]["prop_id"]  # e.g. '{"index":0,"type":"crit-delete"}.n_clicks'
        try:
            component_id = json.loads(prop_id.rsplit(".", 1)[0])
        except ValueError:
            return no_update
        index = component_id.get("index") if isinstance(component_id, dict) else None
        if index is None:
            return no_update
        specs = list(specs or [])
        if 0 <= index < len(specs):
            specs.pop(index)
        return specs

def criteria_run_arguments(
    specs: List[dict],
) -> Tuple[Dict[str, dict], List[dict], List[dict]]:
    """Turn the defined criterion specs into combined-run arguments.

    Returns ``(channel_objects, part_objects, entries)`` as expected by
    :func:`core.io.run_combined.run_export_and_criteria`. Raises ValueError
    when two criteria define the same part object with different parts.
    """
    channel_objects: Dict[str, dict] = {}
    part_objects: Dict[str, dict] = {}
    entries: List[dict] = []
    for spec in specs:
        channel_objects.update(spec.get("channel_objects", {}))
        for obj in spec.get("part_objects", []):
            existing = part_objects.get(obj["name"])
            if existing is not None and existing["id"] != obj["id"]:
                raise ValueError(
                    f"Object '{obj['name']}' is defined with different parts "
                    "in two criteria."
                )
            part_objects[obj["name"]] = obj
        entry = {
            "name": spec["name"],
            "part_of": spec["part_of"],
            "type_of_criteria": spec["type_of_criteria"],
        }
        entry.update(spec["tree"])
        entries.append(entry)
    return channel_objects, list(part_objects.values()), entries
