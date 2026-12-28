"""Whiplash data-source selection page.

Clicking "Run whiplash analysis" on the main page navigates here. The user
picks the simulation folder (binout*) and the main keyword file — *INCLUDE
cards are resolved automatically — then runs the analysis. Outputs go to
HIVE's run folder next to the simulation folder (:mod:`core.io.hive_folder`).
"""

from typing import List, Optional, Tuple

import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, State, ctx, dcc, html, register_page

from core.io.keyword_reader import resolve_include_files
from core.io.select_folder import choose_files, choose_folder
from whiplash_analysis.whiplash import (
    find_whiplash_outputs,
    main as run_whiplash_analysis,
)
from GUI.layout.pages.whiplash_page import (
    WHIPLASH_BEAM_STORE_ID,
    WHIPLASH_CRITERIA_STORE_ID,
    WHIPLASH_CSV_STORE_ID,
    WHIPLASH_PART_ENERGY_STORE_ID,
)

WHIPLASH_SETUP_PAGE_PATH = "/whiplash-setup"
WHIPLASH_SOURCE_STORE_ID = "whiplash-source-store"

layout = html.Div(
    className="app-div",
    children=[
        html.H2("Whiplash analysis — data sources"),
        html.P(
            "Select the simulation folder and the main keyword file. "
            "*INCLUDE cards are resolved automatically. Results are stored "
            "in HIVE's run folder next to the simulation folder. "
            "Alternatively, load a previous analysis directly from its run "
            "folder — no Dynasaur re-computation needed.",
            className="text-muted mb-3",
        ),
        dbc.Row(
            [
                dbc.Col(
                    [
                        dbc.Button(
                            "Simulation folder (binout*)",
                            id="whiplash-setup-btn-simdir",
                            color="secondary",
                        ),
                        html.Div(
                            "no folder selected",
                            id="whiplash-setup-label-simdir",
                            className="small text-muted mt-1",
                        ),
                    ],
                    md=6,
                ),
                dbc.Col(
                    [
                        dbc.Button(
                            "Keyword file",
                            id="whiplash-setup-btn-keywords",
                            color="secondary",
                        ),
                        html.Div(
                            "no keyword file selected",
                            id="whiplash-setup-label-keywords",
                            className="small text-muted mt-1",
                        ),
                    ],
                    md=6,
                ),
            ],
            className="mb-3",
        ),
        dbc.Button(
            "Run whiplash analysis",
            id="whiplash-setup-btn-run",
            color="primary",
            className="me-2",
        ),
        dbc.Button(
            "Load existing analysis",
            id="whiplash-setup-btn-load",
            color="secondary",
            className="me-2",
        ),
        dcc.Link(
            dbc.Button("Back to data selection", color="secondary"),
            href="/",
            refresh=False,
        ),
        html.Div(id="whiplash-setup-status", className="mt-3"),
        dcc.Store(id=WHIPLASH_SOURCE_STORE_ID, data={}),
    ],
)
register_page(__name__, path=WHIPLASH_SETUP_PAGE_PATH, layout=layout)


def register_callbacks(app: Dash) -> None:
    """Register the data-source selection and analysis callbacks."""

    @app.callback(
        Output(WHIPLASH_SOURCE_STORE_ID, "data"),
        Output("whiplash-setup-label-simdir", "children"),
        Output("whiplash-setup-label-keywords", "children"),
        Input("whiplash-setup-btn-simdir", "n_clicks"),
        Input("whiplash-setup-btn-keywords", "n_clicks"),
        State(WHIPLASH_SOURCE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def pick_source(
        n_sim: Optional[int],
        n_keywords: Optional[int],
        store: Optional[dict],
    ) -> Tuple[dict, str, str]:
        """Store the selected data sources and update their labels."""
        del n_sim, n_keywords
        store = dict(store or {})
        triggered = ctx.triggered_id
        if triggered == "whiplash-setup-btn-simdir":
            folder = choose_folder(
                "Select folder containing binout* simulation files"
            )
            if folder:
                store["simulation_dir"] = folder
        elif triggered == "whiplash-setup-btn-keywords":
            files = choose_files(
                "Select the main keyword file (*INCLUDE cards are resolved automatically)",
                filetypes=(("Keyword files", "*.k*"), ("All files", "*.*")),
            )
            if files:
                include_warnings: List[str] = []
                resolved = resolve_include_files(files, include_warnings)
                store["keyword_files"] = resolved
                store["keyword_files_selected"] = len(files)
                store["include_warnings"] = include_warnings
        sim_label = store.get("simulation_dir") or "no folder selected"
        keyword_files = store.get("keyword_files") or []
        if keyword_files:
            selected_count = store.get(
                "keyword_files_selected", len(keyword_files)
            )
            included_count = len(keyword_files) - selected_count
            keyword_label = f"{len(keyword_files)} file(s)"
            if included_count > 0:
                keyword_label += (
                    f" ({selected_count} selected + {included_count} via *INCLUDE)"
                )
            if store.get("include_warnings"):
                keyword_label += (
                    f" — {len(store['include_warnings'])} *INCLUDE file(s) not found"
                )
        else:
            keyword_label = "no keyword file selected"
        return store, sim_label, keyword_label

    @app.callback(
        Output("whiplash-setup-status", "children"),
        Output(WHIPLASH_CSV_STORE_ID, "data"),
        Output(WHIPLASH_CRITERIA_STORE_ID, "data"),
        Output(WHIPLASH_PART_ENERGY_STORE_ID, "data"),
        Output(WHIPLASH_BEAM_STORE_ID, "data"),
        Output("whiplash-navigation-request", "data"),
        Input("whiplash-setup-btn-run", "n_clicks"),
        Input("whiplash-setup-btn-load", "n_clicks"),
        State(WHIPLASH_SOURCE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def run_or_load(
        n_run: Optional[int],
        n_load: Optional[int],
        source: Optional[dict],
    ) -> Tuple[
        str,
        Optional[str],
        Optional[str],
        Optional[str],
        Optional[str],
        bool,
    ]:
        """Run a new analysis or load a previous one from its run folder."""
        triggered = ctx.triggered_id

        if triggered == "whiplash-setup-btn-load":
            return _load_existing_analysis()

        # --- run a new analysis on the selected data sources ---
        if not n_run:
            return "Analysis not started.", None, None, None, None, False
        source = source or {}
        simulation_dir = source.get("simulation_dir")
        keyword_files = source.get("keyword_files")
        if not simulation_dir:
            return (
                "Select the simulation folder first.",
                None,
                None,
                None,
                None,
                False,
            )
        if not keyword_files:
            return (
                "Select the keyword file first.",
                None,
                None,
                None,
                None,
                False,
            )
        try:
            csv_path = run_whiplash_analysis(
                simulation_files_dir=simulation_dir,
                keyword_files=keyword_files,
            )
        except (
            AttributeError,
            ImportError,
            KeyError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as error:
            return (
                f"Whiplash analysis failed: {error}",
                None,
                None,
                None,
                None,
                False,
            )
        if csv_path is None:
            return "Whiplash analysis cancelled.", None, None, None, None, False
        node_csv_path, criteria_csv_path, part_energy_csv_path, beam_csv_path = csv_path
        return (
            f"Whiplash analysis completed: {node_csv_path}",
            str(node_csv_path),
            str(criteria_csv_path),
            str(part_energy_csv_path),
            str(beam_csv_path),
            True,
        )


def _load_existing_analysis() -> Tuple[
    str,
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    bool,
]:
    """Load CSVs from a previous analysis folder without re-running Dynasaur.

    Searches ``data/processed/`` (HIVE run folder layout) and the selected
    folder itself (legacy layout where CSVs were written directly into the
    simulation folder).
    """
    run_folder = choose_folder(
        "Select the HIVE run folder of a previous whiplash analysis"
    )
    if not run_folder:
        return "Load cancelled.", None, None, None, None, False
    outputs = find_whiplash_outputs(run_folder)
    missing = [
        key
        for key in ("node", "criteria", "part_energy", "beam")
        if outputs[key] is None
    ]
    if missing:
        return (
            f"No whiplash results found in: {run_folder}\n"
            f"Missing: {', '.join(missing)}. "
            "Expected CSVs (whiplash_node_trajectories.csv, "
            "whiplash_criteria.csv, whiplash_part_energies.csv, "
            "whiplash_beam_axial.csv) in data/processed/ or directly in "
            "the selected folder. Run the whiplash analysis first to "
            "generate them.",
            None,
            None,
            None,
            None,
            False,
        )
    return (
        f"Loaded existing analysis from {run_folder}",
        str(outputs["node"]),
        str(outputs["criteria"]),
        str(outputs["part_energy"]),
        str(outputs["beam"]),
        True,
    )
