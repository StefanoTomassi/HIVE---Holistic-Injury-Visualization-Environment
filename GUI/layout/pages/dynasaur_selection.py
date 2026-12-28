"""Dynasaur measurement page: data sources, time series, criteria, one run.

The page follows the analysis order, all visible in sequence:

1. **Data sources** — the simulation folder (binout*) and the keyword
   file(s) are selected once; the selection is shared by the time-series
   export and the criteria generation. *INCLUDE cards are resolved
   automatically, with a clickable report of included and missing files.
2. **Extract time series** — pick the channels from the output groups; the
   list of the selected time series updates live.
3. **Generate criteria** — the criterion builder of
   :mod:`GUI.layout.pages.criteria_panel`, running on the same data sources.
4. **Run** — one button at the end exports the selected time series and
   generates the defined criteria together (:mod:`core.io.run_combined`);
   both definition files are written as one shared pair.
"""

from typing import Any, Dict, List

import dash_bootstrap_components as dbc
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update, register_page

from core.io.dynasaur_dictionary import DynasaurGroup, load_dynasaur_dictionary
from core.io.keyword_reader import resolve_include_files
from core.io.run_combined import run_export_and_criteria
from core.io.run_criteria import discover_criteria_entities
from core.io.select_folder import choose_files, choose_folder
from GUI.layout.pages.criteria_panel import (
    DISCOVERY_STORE_ID,
    SOURCE_STORE_ID,
    component_entries,
    criteria_panel,
    criteria_run_arguments,
    register_criteria_panel_callbacks,
)

MEASUREMENTS = load_dynasaur_dictionary()


def _include_report_body(details: List[dict]) -> List[Any]:
    """Detail list behind the "Message report" toggle of the keyword picker.

    One line per include entry: the resolved file (and where it was
    referenced from, plus a note when the name search found it) or the
    missing entry. Repeated references to the same file are listed once.
    """
    included: List[dict] = []
    seen_files = set()
    missing: List[dict] = []
    seen_missing = set()
    for item in details:
        if item.get("file"):
            if item["file"] not in seen_files:
                seen_files.add(item["file"])
                included.append(item)
        else:
            key = (item.get("entry"), item.get("referenced_by"))
            if key not in seen_missing:
                seen_missing.add(key)
                missing.append(item)
    children: List[Any] = []
    if included:
        children.append(html.B(f"Included files ({len(included)}):"))
        children.append(
            html.Ul(
                [
                    html.Li(
                        f"{item['file']} — referenced in {item['referenced_by']}"
                        + (" (found by name search)" if item.get("searched") else "")
                    )
                    for item in included
                ]
            )
        )
    if missing:
        children.append(html.B(f"Missing include files ({len(missing)}):"))
        children.append(
            html.Ul(
                [
                    html.Li(
                        f"{item['entry']} — referenced in {item['referenced_by']}"
                    )
                    for item in missing
                ]
            )
        )
    return children or [html.Span("No *INCLUDE cards found in the selected files.")]


def _data_sources_section() -> html.Div:
    """Section 1: the data sources shared by the export and the criteria."""
    return html.Div(
        [
            html.H4("1. Data sources"),
            html.P(
                "Select the simulation folder and the keyword file(s) once: the "
                "selection is used both for the time-series export (section 2) "
                "and for the criteria generation (section 3). *INCLUDE cards "
                "are resolved automatically.",
                className="small text-muted",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Button(
                                "Simulation folder (binout*)",
                                id="dynasaur-btn-simdir",
                                color="secondary",
                                size="sm",
                            ),
                            html.Div(
                                "no folder selected",
                                id="dynasaur-label-simdir",
                                className="small text-muted",
                            ),
                        ],
                        md=6,
                    ),
                    dbc.Col(
                        [
                            dbc.Button(
                                "Keyword file(s)",
                                id="dynasaur-btn-keywords",
                                color="secondary",
                                size="sm",
                            ),
                            html.Div(
                                "no keyword files selected",
                                id="dynasaur-label-keywords",
                                className="small text-muted",
                            ),
                            html.Div(
                                dbc.Button(
                                    "Message report",
                                    id="dynasaur-btn-include-report",
                                    color="link",
                                    size="sm",
                                    className="small p-0",
                                ),
                                id="dynasaur-include-report-link",
                                style={"display": "none"},
                            ),
                        ],
                        md=6,
                    ),
                ],
                className="mb-2",
            ),
            dbc.Collapse(
                html.Div(
                    id="dynasaur-include-report-body", className="small text-muted"
                ),
                id="dynasaur-include-report",
                is_open=False,
            ),
            html.P(
                "Results and Dynasaur definition files are stored automatically "
                "in HIVE's run folder next to the simulation folder "
                "(<date>_<run>/_env/<date_time> and data/processed); earlier "
                "outputs are kept in data/processed/_previous.",
                className="small text-muted",
            ),
            dbc.Button(
                "Load data sources",
                id="dynasaur-btn-load",
                color="secondary",
                size="sm",
                className="mb-2",
            ),
            html.Div(id="dynasaur-load-status"),
            dcc.Store(id=SOURCE_STORE_ID, data={}),
        ],
        className="mb-4",
    )


def _extract_section() -> html.Div:
    """Section 2: pick the channels to export with the run button."""
    return html.Div(
        [
            html.H4("2. Extract time series"),
            html.P(
                "Expand an output group and select the time series you want to "
                "export. The list below shows the current selection; the run "
                "button at the end of the page exports it.",
                className="small text-muted",
            ),
            dbc.Accordion(
                [
                    _measurement_group(group_name, group)
                    for group_name, group in MEASUREMENTS.items()
                ],
                start_collapsed=True,
                always_open=True,
                className="mb-3",
            ),
            html.Div(id="dynasaur-selected-list", className="mb-2"),
        ],
        className="mb-4",
    )


def register_callbacks(app: Dash) -> None:
    """Register callbacks for the Dynasaur module page."""
    register_criteria_panel_callbacks(app)

    @app.callback(
        Output(SOURCE_STORE_ID, "data"),
        Output("dynasaur-label-simdir", "children"),
        Output("dynasaur-label-keywords", "children"),
        Output("dynasaur-include-report-link", "style"),
        Input("dynasaur-btn-simdir", "n_clicks"),
        Input("dynasaur-btn-keywords", "n_clicks"),
        State(SOURCE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def pick_source(n_sim, n_keywords, store):
        """Store the section-1 data sources and update their labels."""
        store = dict(store or {})
        triggered = ctx.triggered_id
        if triggered == "dynasaur-btn-simdir":
            folder = choose_folder("Select folder containing binout* simulation files")
            if folder:
                store["simulation_dir"] = folder
        elif triggered == "dynasaur-btn-keywords":
            files = choose_files(
                "Select keyword files (*INCLUDE cards are resolved automatically)",
                filetypes=(("Keyword files", "*.k*"), ("All files", "*.*")),
            )
            if files:
                include_warnings: List[str] = []
                include_details: List[dict] = []
                resolved = resolve_include_files(files, include_warnings, include_details)
                store["keyword_files"] = resolved
                store["keyword_files_selected"] = len(files)
                store["include_warnings"] = include_warnings
                store["include_details"] = include_details
        keyword_files = store.get("keyword_files", [])
        if keyword_files:
            selected_count = store.get("keyword_files_selected", len(keyword_files))
            included_count = len(keyword_files) - selected_count
            keyword_label = f"{len(keyword_files)} file(s)"
            if included_count > 0:
                keyword_label += f" ({selected_count} selected + {included_count} via *INCLUDE)"
            if store.get("include_warnings"):
                keyword_label += f" — {len(store['include_warnings'])} *INCLUDE file(s) not found"
        else:
            keyword_label = "no keyword files selected"
        report_style = (
            {"display": "block"} if store.get("include_details") else {"display": "none"}
        )
        return (
            store,
            store.get("simulation_dir", "no folder selected"),
            keyword_label,
            report_style,
        )

    @app.callback(
        Output("dynasaur-include-report", "is_open"),
        Output("dynasaur-include-report-body", "children"),
        Input("dynasaur-btn-include-report", "n_clicks"),
        Input(SOURCE_STORE_ID, "data"),
        State("dynasaur-include-report", "is_open"),
        prevent_initial_call=True,
    )
    def toggle_include_report(n_clicks, store, is_open):
        """Show/hide the include detail report under the keyword button."""
        details = (store or {}).get("include_details") or []
        body = _include_report_body(details)
        if not details:
            return False, body
        if ctx.triggered_id == "dynasaur-btn-include-report":
            return not is_open, body
        return is_open, body

    @app.callback(
        Output(DISCOVERY_STORE_ID, "data"),
        Output("dynasaur-load-status", "children"),
        Input("dynasaur-btn-load", "n_clicks"),
        State(SOURCE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def load_sources(n_clicks, store):
        """Run the entity discovery on the section-1 data sources.

        The discovery feeds the channel pickers of the criteria builder
        (section 3); the time-series export discovers entities itself when
        the data is requested.
        """
        store = store or {}
        simulation_dir = store.get("simulation_dir")
        keyword_files = store.get("keyword_files") or []
        if not simulation_dir:
            return no_update, dbc.Alert(
                "Select the simulation folder first (section 1).",
                color="warning",
                className="mb-0 mt-2",
            )
        try:
            discovered = discover_criteria_entities(simulation_dir, keyword_files)
        except Exception as error:  # noqa: BLE001 - shown in the page
            return no_update, dbc.Alert(
                f"Discovery failed: {error}", color="danger", className="mb-0 mt-2"
            )
        entity_count = sum(len(v) for v in discovered["entities"].values())
        message = (
            f"Loaded {len(discovered['entities'])} groups "
            f"({entity_count} entities) and {len(discovered['parts'])} parts. "
            "The channel pickers of section 3 can now offer these entities."
        )
        if discovered["warnings"]:
            message += " Warnings: " + "; ".join(discovered["warnings"])
        include_warnings = store.get("include_warnings") or []
        if include_warnings:
            message += " *INCLUDE warnings: " + "; ".join(include_warnings)
        return discovered, message

    @app.callback(
        Output("dynasaur-selected-list", "children"),
        Input({"type": "dynasaur-measurement-dropdown", "group": ALL}, "value"),
    )
    def render_selected_list(_values):
        """List the time series selected so far, above the run button."""
        selected: Dict[str, List[str]] = {}
        for entry in component_entries(ctx.inputs_list):
            component_id = entry.get("id")
            if not isinstance(component_id, dict):
                continue
            if component_id.get("type") != "dynasaur-measurement-dropdown":
                continue
            values = [value for value in (entry.get("value") or []) if value]
            if values:
                selected[component_id["group"]] = values
        if not selected:
            return html.Span(
                "No time series selected yet.", className="text-muted"
            )
        items: List[Any] = []
        total = 0
        for group, channels in selected.items():
            measurements = MEASUREMENTS.get(group, {}).get("measurements", {})
            for channel in channels:
                total += 1
                description = measurements.get(channel, channel)
                items.append(html.Li(f"{group} / {channel} ({description})"))
        return html.Div(
            [html.B(f"Selected time series ({total}):"), html.Ul(items)],
            className="small",
        )

    @app.callback(
        Output("dynasaur-run-status", "children"),
        Output("dynasaur-run-results", "children"),
        Input("dynasaur-btn-run", "n_clicks"),
        State({"type": "dynasaur-measurement-dropdown", "group": ALL}, "value"),
        State(SOURCE_STORE_ID, "data"),
        State("crit-list-store", "data"),
        State("crit-t-start", "value"),
        State("crit-t-end", "value"),
        prevent_initial_call=True,
    )
    def run_all(n_clicks, _values, source, specs, t_start, t_end):
        """One run: export the selected time series and generate the criteria.

        Both flows share one pair of Dynasaur definition files, written
        together to HIVE's run folder (:mod:`core.io.run_combined`).
        """
        if not n_clicks:
            return "", []

        # ctx.states_list holds one entry per declared State argument; the
        # wildcard dropdown argument is a list of per-component dicts, so the
        # entries are flattened before reading ids and values.
        selected_groups = {}
        for entry in component_entries(ctx.states_list):
            component_id = entry.get("id")
            if not isinstance(component_id, dict):
                continue
            if component_id.get("type") != "dynasaur-measurement-dropdown":
                continue
            values = [value for value in (entry.get("value") or []) if value]
            if values:
                selected_groups[component_id["group"]] = values

        source = source or {}
        specs = specs or []
        if not selected_groups and not specs:
            return (
                dbc.Alert(
                    "Select at least one time series (section 2) or define at "
                    "least one criterion (section 3) first.",
                    color="warning",
                    className="mb-0 mt-2",
                ),
                [],
            )
        simulation_dir = source.get("simulation_dir")
        if not simulation_dir:
            return (
                dbc.Alert(
                    "Select the simulation folder in the data sources (section 1) first.",
                    color="warning",
                    className="mb-0 mt-2",
                ),
                [],
            )

        keyword_files = source.get("keyword_files") or []
        try:
            channel_objects, part_objects, entries = criteria_run_arguments(specs)
            result = run_export_and_criteria(
                simulation_files_dir=simulation_dir,
                keyword_files=keyword_files,
                selected_groups=selected_groups,
                channel_objects=channel_objects,
                part_objects=part_objects,
                criteria=entries,
                t_start=t_start,
                t_end=t_end,
            )
        except (OSError, ValueError, RuntimeError) as error:
            return (
                dbc.Alert(f"Run failed: {error}", color="danger", className="mb-0 mt-2"),
                [],
            )

        parts = [f"Run complete — outputs in {result.run_folder}."]
        if result.time_series_csv_path is not None:
            parts.append(f"Time series exported to {result.time_series_csv_path}")
            if result.entity_counts:
                parts.append(
                    "entities per group: "
                    + ", ".join(
                        f"{group} ({count})"
                        for group, count in result.entity_counts.items()
                    )
                )
        if result.criteria_csv_path is not None:
            parts.append(f"criteria results written to {result.criteria_csv_path}")
        parts.append(
            "shared definition files: "
            f"{result.object_definition_path} and {result.criteria_definition_path}"
        )
        message = ". ".join(parts) + "."
        if result.failed_visualizations:
            shown = result.failed_visualizations[:5]
            message += (
                f" Warning: {len(result.failed_visualizations)} "
                "visualization(s) produced no data: "
                + ", ".join(shown)
                + (
                    " ..."
                    if len(result.failed_visualizations) > len(shown)
                    else ""
                )
                + "."
            )
        if result.failed:
            message += (
                f" {len(result.failed)} criterion/a produced no value — see table."
            )
        include_warnings = source.get("include_warnings") or []
        if include_warnings:
            message += " *INCLUDE warnings: " + "; ".join(include_warnings)
        table = (
            results_table(result.results, result.failed)
            if (result.results or result.failed)
            else []
        )
        return dbc.Alert(message, color="success", className="mb-0 mt-2"), table


def results_table(results: List[Any], failed: List[Dict[str, str]]) -> dbc.Table:
    """Render the criteria results of a run as a table."""
    rows = [
        html.Tr(
            [
                html.Th("Criterion"),
                html.Th("part_of"),
                html.Th("Type"),
                html.Th("Value"),
                html.Th("Unit"),
                html.Th("Status"),
            ]
        )
    ]
    for item in results:
        rows.append(
            html.Tr(
                [
                    html.Td(item.key),
                    html.Td(item.part_of),
                    html.Td(item.type_of_criteria),
                    html.Td(str(item.value)),
                    html.Td(item.unit),
                    html.Td("ok"),
                ]
            )
        )
    for failure in failed:
        rows.append(
            html.Tr(
                [
                    html.Td(failure["criteria"]),
                    html.Td(""),
                    html.Td(""),
                    html.Td(""),
                    html.Td(""),
                    html.Td(f"failed: {failure['reason']}"),
                ]
            )
        )
    return dbc.Table(rows, bordered=True, size="sm")


def _measurement_group(group_name: str, group: DynasaurGroup) -> dbc.AccordionItem:
    """Render one collapsible output group and its measurement selector."""
    channels = group["measurements"]
    options = [
        {"label": f"{description} ({channel})", "value": channel}
        for channel, description in channels.items()
    ]
    return dbc.AccordionItem(
        dcc.Dropdown(
            id={"type": "dynasaur-measurement-dropdown", "group": group_name},
            options=options,
            multi=True,
            placeholder="Select one or more measurements",
            clearable=True,
        ),
        title=(
            f"{group['description']} "
            f"({group['filename']} - {len(channels)} measurements)"
        ),
    )


def _run_section() -> html.Div:
    """Section 4: the single run button for both flows."""
    return html.Div(
        [
            html.H4("4. Run"),
            html.P(
                "One run exports the selected time series (section 2) and "
                "generates the defined criteria (section 3). The Dynasaur "
                "definition files are written together as one shared pair in "
                "HIVE's run folder (_env/<date_time>).",
                className="small text-muted",
            ),
            dbc.Button(
                "Export time series & generate criteria",
                id="dynasaur-btn-run",
                color="primary",
                size="lg",
            ),
            html.Div(id="dynasaur-run-status", className="mt-3"),
            html.Div(id="dynasaur-run-results", className="mt-2"),
        ],
        className="mb-4",
    )


def dynasaur_selection() -> html.Div:
    """Render the Dynasaur measurement page."""
    return html.Div(
        className="app-div",
        children=[
            html.Div(
                [
                    html.Div(
                        [
                            html.H2("Select Dynasaur measurements"),
                            html.P(
                                "Work through the page in order: select the data "
                                "sources once, pick the time series and define "
                                "the criteria, then press the run button at the "
                                "end — it does both in one run.",
                                className="mb-0",
                            ),
                        ],
                    ),
                    html.Img(
                        src="/assets/dynasaur_logo.svg",
                        alt="Dynasaur logo",
                        style={
                            "height": "109px",
                            "maxWidth": "408px",
                            "objectFit": "contain",
                        },
                    ),
                ],
                style={
                    "alignItems": "center",
                    "display": "flex",
                    "gap": "24px",
                    "justifyContent": "flex-start",
                    "marginBottom": "16px",
                },
            ),
            _data_sources_section(),
            _extract_section(),
            html.Div(
                [html.H4("3. Generate criteria"), criteria_panel()],
                className="mb-4",
            ),
            _run_section(),
            dcc.Link(
                dbc.Button("Back to data selection", color="secondary"),
                href="/",
                refresh=False,
            ),
        ],
    )


layout = dynasaur_selection()
register_page(__name__, path="/dynasaur-selection", layout=layout)
