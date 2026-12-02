"""HIVE workspace page (``/project``): analysed simulations, results, comparison.

HIVE keeps its own files in a workspace: one folder per study, one subfolder
``<date>_<simulation>`` per analysed simulation, holding a copy of the main and
environment keys, the Dynasaur ``.def`` files and the results (see
``core.project``). New simulations are added by running an analysis from the
main page. This page lists what is there: "Show results" opens the stored
results at once (no new Dynasaur run), "Analyse again" re-runs an analysis,
and two ticked simulations are compared on the compare page. The main page
only links here (:func:`home_card`). All work is done in Python; the page only
shows it.
"""

import os
import time
from pathlib import Path
from typing import List, Optional

import dash_bootstrap_components as dbc
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update, register_page
from dash.exceptions import PreventUpdate

PROJECT_PAGE_PATH = "/project"
PROJECT_STORE_ID = "project-store"

FOLDER_HELP = [
    ("dyna/", "copy of the main key that was run in LS-DYNA"),
    ("dyna/env/", "copies of the environment keys it includes (cockpit, belts, "
                  "contacts, cross-sections, ...)"),
    ("_env/<date_time>/", "Dynasaur definition files (.def) of each analysis"),
    ("data/processed/", "results of the latest analysis (CSV, run information)"),
    ("data/processed/_previous/", "results of earlier analyses, kept"),
    ("simulation.json", "where the simulation and the model folders are"),
]


#: Look of the main-page home card: accent border and a light tint of the theme's
#: primary colour (``--hive-primary`` from ``GUI/theme/hive_theme.py``), so it
#: stands apart from the plain module cards in every theme, light or dark.
HOME_CARD_STYLE = {
    "border": "2px solid var(--hive-primary)",
    "borderLeftWidth": "8px",
    "background": "color-mix(in srgb, var(--hive-primary) 9%, transparent)",
}


def home_card() -> dbc.Card:
    """Main-page 'home' card: the workspace, its current study, and a way in."""
    return dbc.Card(dbc.CardBody([
        html.H3("HIVE workspace", className="card-title mb-2"),
        html.P("Every simulation you analysed is kept here with its results: open them "
               "at once, analyse them again, or compare two of them.",
               className="card-text mb-2"),
        html.Div(id="home-workspace-summary", className="small mb-3"),
        dbc.Button("Open HIVE workspace", href=PROJECT_PAGE_PATH, color="primary",
                   size="lg"),
    ]), className="mb-4 shadow-sm", style=HOME_CARD_STYLE)


def _home_summary(store: Optional[dict]) -> list:
    """One line on the main page: current study, its simulations, last analysis."""
    if _workspace(store) is None:
        return [html.B("No workspace chosen yet."), " Open the workspace to choose one."]
    study = _study(store)
    if study is None:
        return ["No study chosen yet. Open the workspace to pick or create one."]
    sims = list(study.simulations())
    stamps = [(sim.processed / "restraint_hbm_status.json") for sim in sims]
    done = [p.stat().st_mtime for p in stamps if p.is_file()]
    parts = [html.Span("Study ", className="text-muted"), html.B(study.name),
             f" \u00b7 {len(sims)} simulation{'s' if len(sims) != 1 else ''}, "
             f"{len(done)} analysed"]
    if done:
        parts.append(" \u00b7 last analysis " + time.strftime(
            "%d %b %Y, %H:%M", time.localtime(max(done))))
    return parts


layout = html.Div([
    html.H2("HIVE workspace"),
    # Fires the page's callbacks when the page opens (the project store lives in
    # the app layout, so it alone does not trigger them).
    dcc.Store(id="project-page-opened", data=True),
    dbc.Card(dbc.CardBody([
        html.P("The simulations you analyse are kept here with their results, so you "
               "can open them again or compare them.", className="card-text"),
        dbc.Row([
            dbc.Col(html.Span("Workspace", className="fw-bold small"), width="auto",
                    style={"minWidth": "80px"}),
            dbc.Col(html.Div(id="project-workspace-path", className="small"), md=7),
            dbc.Col(dbc.Button("Choose workspace…", id="project-choose-workspace",
                               color="secondary", outline=True, size="sm"),
                    width="auto"),
        ], className="g-2 align-items-center mb-2"),
        dbc.Row([
            dbc.Col(html.Span("Study", className="fw-bold small"), width="auto",
                    style={"minWidth": "80px"}),
            dbc.Col(dcc.Dropdown(id="project-study", placeholder="Choose a study",
                                 clearable=False), md=4),
            dbc.Col(dbc.Input(id="project-new-study", placeholder="or a new study name",
                              type="text", size="sm"), md=3),
            dbc.Col(dbc.Button("Create", id="project-create-study", color="secondary",
                               outline=True, size="sm"), width="auto"),
        ], className="g-2 align-items-center"),
        html.Div(id="project-message", className="mt-2"),
        html.Div(id="project-study-view", className="mt-3"),
        html.P("HIVE keeps a copy of the input keys that describe each simulation, the "
               "files Dynasaur needs, and all results. Your simulation files are never "
               "changed, and the large result files (binout, d3plot) and the human body "
               "model are not copied.", className="small text-muted mb-0 mt-2"),
    ]), className="mb-3"),
])

register_page(__name__, path=PROJECT_PAGE_PATH, layout=layout, title="HIVE workspace")


# --- helpers -------------------------------------------------------------------------
def _workspace(store: Optional[dict]) -> Optional[Path]:
    from core.project import workspace as hive_workspace

    value = (store or {}).get("workspace") or hive_workspace.load_settings().get("workspace")
    return Path(value) if value and Path(value).is_dir() else None


def analyse_simulation(study, name: str, reuse: bool = True):
    """Run (or reuse) the restraint analysis of one simulation folder of ``study``.

    The progress overlay follows it; errors are raised after the overlay closes."""
    from core.project.layout import SimulationFolder
    from restraint_system_analysis import progress
    from restraint_system_analysis.context import SimulationFiles
    from restraint_system_analysis.pipeline import run as run_restraint

    sim = SimulationFolder(study.root / name)
    original = sim.read_info().get("original_main_keyword")
    files = SimulationFiles(
        simulation_dir=sim.source_dir,
        main_keyword=Path(original) if original and Path(original).is_file()
        else sim.main_keyword,
        model_dirs=tuple(sim.model_dirs()),
        reuse_results=reuse,
        project_root=study.root,
    )
    progress.start(f"Restraint analysis of '{name}'")
    try:
        results = run_restraint(files)
    except Exception as error:
        progress.finish(f"{type(error).__name__}: {error}")
        raise
    progress.finish()
    return results


def _study(store: Optional[dict]):
    from core.project.layout import StudyLayout

    from core.project import workspace as hive_workspace

    space = _workspace(store)
    # the study remembered on disk counts until another one is picked in the browser
    name = (store or {}).get("study") or hive_workspace.last_study()
    if space is None or not name:
        return None
    study = StudyLayout(space / name)
    return study if study.project_file.is_file() else None


def _last_analysis(sim) -> str:
    status = sim.processed / "restraint_hbm_status.json"
    if status.is_file():
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(status.stat().st_mtime))
    return "not analysed yet"


def _simulation_rows(study) -> List:
    rows = []
    # newest first: folder names start with the analysis date
    for sim in sorted(study.simulations(), key=lambda s: s.name, reverse=True):
        source = sim.source_dir
        info = sim.read_info()
        envs = info.get("environment_keys", {})
        has_results = (sim.processed / "restraint_hbm_status.json").is_file()
        source_ok = source is not None and any(source.glob("binout*"))
        rows.append(html.Tr([
            html.Td(dbc.Checkbox(id={"type": "project-pick", "sim": sim.name}, value=False,
                                 disabled=not has_results),
                    title="Tick two analysed simulations to compare them",
                    style={"width": "2em"}),
            html.Td([html.B(sim.name),
                     html.Div(html.Code(str(source) if source else "?"), className="small",
                              style={"wordBreak": "break-all"})]),
            html.Td([html.Div(html.Code(Path(info.get("main_keyword", "?")).name)),
                     html.Div(f"{len(envs)} environment keys", className="small text-muted")]),
            html.Td(_last_analysis(sim), className="small"),
            html.Td(dbc.ButtonGroup([
                dbc.Button("Show results", id={"type": "project-show", "sim": sim.name},
                           size="sm", color="primary", disabled=not has_results),
                dbc.Button("Analyse again", id={"type": "project-rerun", "sim": sim.name},
                           size="sm", color="secondary", outline=True,
                           disabled=not source_ok,
                           title=None if source_ok else "The simulation folder or its "
                                                        "binout files are missing"),
                dbc.Button("Open folder", id={"type": "project-open", "sim": sim.name},
                           size="sm", color="secondary", outline=True),
            ], size="sm"), className="text-end"),
        ]))
    return rows


def _study_view(study) -> html.Div:
    rows = _simulation_rows(study)
    if rows:
        table = html.Div([
            html.P([html.B("Show results"), " opens a simulation's stored results at once, "
                    "without running Dynasaur again."], className="small mb-2"),
            dbc.Table([html.Thead(html.Tr([html.Th(""), html.Th("Simulation"), html.Th("Keys"),
                                           html.Th("Last analysis"), html.Th("")])),
                       html.Tbody(rows)], size="sm", bordered=True),
        ])
    else:
        table = dbc.Alert([
            html.Div("No simulations here yet.", className="fw-bold mb-1"),
            html.Div(["To add one, press ", html.I("Run restraint system analysis"),
                      " on the main page and choose this workspace and the study '",
                      study.name, "' in step 4. It appears here when the analysis is done."]),
        ], color="light", className="small border mb-2")
    # Comparing needs two analysed simulations: the controls stay hidden until then.
    compare_style = {"display": "flex" if len(rows) >= 2 else "none", "alignItems": "center"}
    return html.Div([
        html.H5(f"Simulations in '{study.name}'", className="mb-0"),
        html.Div(html.Code(str(study.root)), className="small text-muted mb-2"),
        html.Div([
            table,
            html.Div([
                dbc.Button("Compare selected", id="project-compare", color="primary",
                           size="sm", disabled=True),
                html.Span("Tick two simulations to put them side by side.",
                          className="small text-muted ms-2"),
            ], className="mb-2", style=compare_style),
            html.Div(id="project-analyse-message", className="mt-2"),
            dbc.Accordion([dbc.AccordionItem(
                dbc.Table(html.Tbody([html.Tr([html.Td(html.Code(name)), html.Td(text)])
                                      for name, text in FOLDER_HELP]),
                          size="sm", bordered=True, className="mb-0"),
                title="What is in a simulation folder")], start_collapsed=True,
                className="mt-2"),
        ]),
    ])


# --- callbacks -----------------------------------------------------------------------
def register_callbacks(app: Dash) -> None:
    """Connect the workspace page."""

    @app.callback(
        Output(PROJECT_STORE_ID, "data"),
        Input("project-choose-workspace", "n_clicks"),
        State(PROJECT_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def choose_workspace(n_clicks, store):
        if not n_clicks:
            raise PreventUpdate
        from core.project import workspace as hive_workspace
        from core.project.pickers import pick_folder

        current = _workspace(store)
        folder = pick_folder("HIVE workspace (folder for all studies)",
                             str(current) if current else None)
        if not folder:
            raise PreventUpdate
        hive_workspace.save_settings(workspace=str(Path(folder)))
        return dict(store or {}, workspace=str(Path(folder)), study=None)

    @app.callback(
        Output("home-workspace-summary", "children"),
        Input("url", "pathname"),
        Input(PROJECT_STORE_ID, "data"),
    )
    def show_home_summary(path, store):
        if path != "/":
            raise PreventUpdate
        return _home_summary(store)

    @app.callback(
        Output("project-workspace-path", "children"),
        Output("project-study", "options"),
        Output("project-study", "value"),
        Input(PROJECT_STORE_ID, "data"),
        Input("project-page-opened", "data"),
    )
    def show_workspace(store, _opened):
        from core.project import workspace as hive_workspace
        from core.project.layout import list_studies

        space = _workspace(store)
        if space is None:
            return ("No workspace chosen yet.", [], None)
        studies = list_studies(space)
        options = [{"label": s.name, "value": s.root.name} for s in studies]
        value = (store or {}).get("study") or hive_workspace.last_study()
        if value not in [o["value"] for o in options]:
            value = None
        return html.Code(str(space)), options, value

    @app.callback(
        Output(PROJECT_STORE_ID, "data", allow_duplicate=True),
        Output("project-message", "children"),
        Input("project-study", "value"),
        Input("project-create-study", "n_clicks"),
        State("project-new-study", "value"),
        State(PROJECT_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def select_study(value, n_create, new_name, store):
        from core.project import workspace as hive_workspace
        from core.project.layout import create_study

        store = dict(store or {})
        if ctx.triggered_id == "project-create-study":
            if not n_create:
                raise PreventUpdate
            space = _workspace(store)
            if space is None or not (new_name or "").strip():
                return no_update, dbc.Alert("Choose a workspace and type a study name.",
                                            color="warning")
            try:
                study = create_study(space, new_name)
            except (OSError, ValueError) as error:
                return no_update, dbc.Alert(str(error), color="danger")
            value = study.root.name
        if not value or value == store.get("study"):
            raise PreventUpdate
        hive_workspace.save_settings(last_study=value)
        store.update(study=value, rev=time.time())
        return store, None

    @app.callback(
        Output("project-study-view", "children"),
        Input(PROJECT_STORE_ID, "data"),
        Input("project-study", "value"),
    )
    def show_study(store, value):
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        if study is None:
            return None
        return _study_view(study)

    @app.callback(
        Output("restraint-hbm-results", "data", allow_duplicate=True),
        Output("url", "pathname", allow_duplicate=True),
        Output("project-analyse-message", "children"),
        Input({"type": "project-show", "sim": ALL}, "n_clicks"),
        Input({"type": "project-rerun", "sim": ALL}, "n_clicks"),
        Input({"type": "project-open", "sim": ALL}, "n_clicks"),
        State(PROJECT_STORE_ID, "data"),
        State("project-study", "value"),
        prevent_initial_call=True,
    )
    def act_on_simulation(_show, _rerun, _open, store, value):
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            raise PreventUpdate
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        if study is None:
            raise PreventUpdate
        from core.project.layout import SimulationFolder

        action, name = ctx.triggered_id["type"], ctx.triggered_id["sim"]
        sim = SimulationFolder(study.root / name)
        if action == "project-open":
            os.startfile(str(sim.root))  # local app: open the folder in Explorer
            raise PreventUpdate
        if action == "project-show":
            from restraint_system_analysis.project_results import load_results

            results = load_results(sim.processed)
            results.note = f"Stored results of '{name}' in study '{study.name}'."
            return results.to_store(), "/restraint", None

        try:
            # 'Analyse again' always runs a fresh analysis ('Show results' opens the stored one)
            results = analyse_simulation(study, name, reuse=False)
        except Exception as error:  # show any backend failure on the page
            return no_update, no_update, dbc.Alert(
                f"Analysis of {name} failed: {type(error).__name__}: {error}",
                color="danger")
        if results is None:
            raise PreventUpdate
        return results.to_store(), "/restraint", None

    @app.callback(
        Output("project-compare", "disabled"),
        Input({"type": "project-pick", "sim": ALL}, "value"),
    )
    def enable_compare(picked):
        return sum(bool(v) for v in picked or []) != 2

    @app.callback(
        Output("compare-store", "data", allow_duplicate=True),
        Output("url", "pathname", allow_duplicate=True),
        Input("project-compare", "n_clicks"),
        State({"type": "project-pick", "sim": ALL}, "value"),
        State({"type": "project-pick", "sim": ALL}, "id"),
        State(PROJECT_STORE_ID, "data"),
        State("project-study", "value"),
        prevent_initial_call=True,
    )
    def compare_selected(clicks, picked, ids, store, value):
        if not clicks:
            raise PreventUpdate
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        names = [i["sim"] for i, v in zip(ids, picked) if v]
        if study is None or len(names) != 2:
            raise PreventUpdate
        from core.project.layout import SimulationFolder

        folders = [str(SimulationFolder(study.root / n).processed) for n in sorted(names)]
        return {"a": folders[0], "b": folders[1]}, "/compare"
