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
import re
import time
from pathlib import Path
from typing import List, Optional, Sequence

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
    ("data/simulation_outputs/", "binout files, d3hsp and neck ligament strain, when "
                                 "they are kept"),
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
    dcc.Store(id="project-sort", data=None),        # {"key": column, "desc": bool}
    dcc.Store(id="project-delete-name", data=None),
    dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Delete the kept simulation outputs?")),
        dbc.ModalBody(id="project-delete-text"),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="project-delete-cancel", color="secondary", outline=True),
            dbc.Button("Delete", id="project-delete-confirm", color="danger"),
        ]),
    ], id="project-delete-dialog", is_open=False),
    dcc.Store(id="project-keep-name", data=None),
    dcc.Store(id="project-run", data=None),     # {"study", "sim", "keep"}: starts an analysis
    dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Save the simulation outputs?")),
        dbc.ModalBody(id="project-keep-text"),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="project-keep-cancel", color="secondary", outline=True),
            dbc.Button("Analyse without saving", id="project-keep-no", color="secondary",
                       outline=True),
            dbc.Button("Save and analyse", id="project-keep-yes", color="primary"),
        ]),
    ], id="project-keep-dialog", is_open=False),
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
        html.Div(id="project-analyse-message", className="mt-2"),
        html.P("HIVE keeps a copy of the input keys that describe each simulation, the "
               "files Dynasaur needs, and all results. Your simulation files are never "
               "changed, and the d3plot files and the human body model are not copied.",
               className="small text-muted mb-0 mt-2"),
    ]), className="mb-3"),
])

register_page(__name__, path=PROJECT_PAGE_PATH, layout=layout, title="HIVE workspace")


# --- helpers -------------------------------------------------------------------------
def _workspace(store: Optional[dict]) -> Optional[Path]:
    from core.project import workspace as hive_workspace

    value = (store or {}).get("workspace") or hive_workspace.load_settings().get("workspace")
    return Path(value) if value and Path(value).is_dir() else None


def _ask_to_keep(sim) -> bool:
    """No outputs are kept yet, and the simulation folder still has them."""
    from restraint_system_analysis.kept_outputs import read_manifest

    source = sim.source_dir
    return (not read_manifest(sim) and source is not None
            and any(source.glob("binout*")))


def _keep_text(sim) -> List:
    """What saving the outputs of ``sim`` means."""
    from restraint_system_analysis.kept_outputs import is_kept_type

    size = sum(p.stat().st_size for p in sim.source_dir.iterdir()
               if p.is_file() and is_kept_type(p.name))
    return [
        html.P(["No outputs of ", html.B(sim.name), " are saved in the workspace."]),
        html.P(f"Saving them (binout files and d3hsp, {size / 1e9:.1f} GB) lets you analyse "
               "again when the simulation folder is gone. The d3plot files are not saved; "
               "the 3D animation needs them.", className="mb-0"),
    ]


def analyse_simulation(study, name: str, reuse: bool = True, keep: Optional[bool] = None):
    """Run (or reuse) the restraint analysis of one simulation folder of ``study``.

    ``keep``: save the simulation outputs in the workspace; by default only when
    they were saved before.
    The progress overlay follows it; errors are raised after the overlay closes."""
    from core.project.layout import SimulationFolder
    from restraint_system_analysis import progress
    from restraint_system_analysis.context import SimulationFiles
    from restraint_system_analysis.kept_outputs import read_manifest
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
        keep_outputs=bool(read_manifest(sim)) if keep is None else keep,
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


def _analysis_time(sim) -> float:
    """Time stamp of the stored results, 0 without any."""
    status = sim.processed / "restraint_hbm_status.json"
    return status.stat().st_mtime if status.is_file() else 0.0


def _last_analysis(sim) -> str:
    stamp = _analysis_time(sim)
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp \
        else "not analysed yet"


def _kept_bytes(sim) -> int:
    """Size of the files in the folder of the kept outputs (0: nothing there)."""
    from restraint_system_analysis import kept_outputs

    folder = kept_outputs.kept_folder(sim)
    return sum(p.stat().st_size for p in folder.iterdir() if p.is_file()) \
        if folder.is_dir() else 0


def _delete_text(sim) -> List:
    """What deleting the kept outputs of ``sim`` means."""
    from restraint_system_analysis import kept_outputs

    folder, source = kept_outputs.kept_folder(sim), sim.source_dir
    in_run = source is not None and any(source.glob("binout*"))
    linked = any(p.stat().st_nlink > 1 for p in folder.glob("binout*"))
    text = [
        html.P([html.B(sim.name), f": {_kept_bytes(sim) / 1e9:.1f} GB in ",
                html.Code(str(folder), style={"wordBreak": "break-all"})]),
        html.P("The results stay and can still be opened and compared. The simulation folder "
               "is not touched. This cannot be undone."),
    ]
    if not in_run:
        text.append(dbc.Alert("The simulation folder has no binout files any more. These are "
                              "the last ones HIVE knows of: without them this simulation "
                              "cannot be analysed again.", color="danger", className="mb-0"))
    elif linked:
        text.append(html.P("The files are shared with the simulation folder, so the disk space "
                           "is only freed when they are deleted there, too.",
                           className="text-muted mb-0"))
    return text


def _not_kept(sim) -> List[str]:
    """What could not be kept of a run, apart from the d3plot files (never kept)."""
    from restraint_system_analysis import kept_outputs

    missing = []
    if "d3hsp" not in kept_outputs.read_manifest(sim).get("files", {}):
        missing.append("d3hsp: not in the simulation folder.")
    if kept_outputs.ligaments(sim) == kept_outputs.LIGAMENTS_MISSING:
        missing.append("Neck ligament strain: not in the outputs of this run (neither elout "
                       "nor d3plot).")
    source = sim.source_dir
    if source is not None and any(source in Path(p).parents for p in
                                  sim.read_info().get("model_files_referenced", [])):
        missing.append("Human body model: its files are in the simulation folder and are not "
                       "copied. Keep that folder.")
    return missing


def _kept_cell(sim) -> html.Td:
    """What the workspace keeps of the simulation outputs; an (i) says what is missing."""
    from GUI.layout.pages.restraint_page import _info
    from restraint_system_analysis import kept_outputs

    delete = dbc.Button("Delete…", id={"type": "project-delete", "sim": sim.name}, size="sm",
                        color="link", className="p-0 text-danger",
                        title="Delete the outputs kept in the workspace") \
        if kept_outputs.kept_folder(sim).is_dir() else None
    if kept_outputs.is_complete(sim):
        text, missing = f"kept, {kept_outputs.kept_size(sim) / 1e9:.1f} GB", _not_kept(sim)
    else:
        text = "incomplete" if kept_outputs.read_manifest(sim) else "not kept"
        missing = ["Another analysis needs the files in the simulation folder."]
    info = _info([html.Div(line) for line in missing],
                 {"type": "project-kept-info", "sim": sim.name}) if missing else None
    return html.Td([html.Div([text, info]), delete], className="small")


#: Columns that can be sorted: (key, header, value to sort by).
SORT_COLUMNS = (
    ("name", "Simulation", lambda sim: re.sub(r"^\d{4}-\d\d-\d\d_", "", sim.name).lower()),
    ("keys", "Keys", lambda sim: Path(sim.read_info().get("main_keyword", "")).name.lower()),
    ("analysed", "Last analysis", lambda sim: _analysis_time(sim)),
    ("outputs", "Simulation outputs", lambda sim: _kept_bytes(sim)),
)


def _sorted_simulations(study, sort: Optional[dict]) -> List:
    # newest first: folder names start with the analysis date
    sims = sorted(study.simulations(), key=lambda s: s.name, reverse=True)
    for key, _header, value in SORT_COLUMNS:
        if sort and sort.get("key") == key:
            sims.sort(key=value, reverse=bool(sort.get("desc")))
    return sims


def _header_row(sort: Optional[dict]) -> html.Tr:
    cells = [html.Th("")]
    for key, header, _value in SORT_COLUMNS:
        active = bool(sort) and sort.get("key") == key
        arrow = " \u2195" if not active else " \u25bc" if sort.get("desc") else " \u25b2"
        cells.append(html.Th(dbc.Button(
            [header, html.Span(arrow, className="" if active else "text-muted")],
            id={"type": "project-sort-by", "key": key}, color="link", title="Sort by this column",
            className="p-0 fw-bold text-reset text-decoration-none")))
    return html.Tr(cells + [html.Th("")])


def _simulation_rows(study, sort: Optional[dict] = None, picked: Sequence[str] = ()) -> List:
    from restraint_system_analysis.kept_outputs import can_analyse
    from restraint_system_analysis.project_results import why_analyse

    rows = []
    for sim in _sorted_simulations(study, sort):
        info = sim.read_info()
        envs = info.get("environment_keys", {})
        has_results = (sim.processed / "restraint_hbm_status.json").is_file()
        source_ok = can_analyse(sim)
        reason = why_analyse(sim)
        rows.append(html.Tr([
            html.Td(dbc.Checkbox(id={"type": "project-pick", "sim": sim.name},
                                 value=has_results and sim.name in picked,
                                 disabled=not has_results),
                    title="Tick two analysed simulations to compare them",
                    style={"width": "2em"}),
            html.Td(html.B(sim.name)),
            html.Td([html.Div(html.Code(Path(info.get("main_keyword", "?")).name)),
                     html.Div(f"{len(envs)} environment keys", className="small text-muted")]),
            html.Td([html.Div(_last_analysis(sim)),
                     html.Div(reason, className="text-warning")
                     if reason and has_results else None], className="small"),
            _kept_cell(sim),
            html.Td(dbc.ButtonGroup([
                dbc.Button("Show results", id={"type": "project-show", "sim": sim.name},
                           size="sm", color="primary", disabled=not has_results),
                # only when the stored results are outdated or not valid for the run
                dbc.Button("Analyse again" if has_results else "Analyse",
                           id={"type": "project-rerun", "sim": sim.name},
                           size="sm", color="secondary", outline=True,
                           disabled=not source_ok,
                           style=None if reason else {"display": "none"},
                           title=reason if source_ok else "The binout files are neither in "
                                                        "the simulation folder nor kept in "
                                                        "the workspace"),
                dbc.Button("Open folder", id={"type": "project-open", "sim": sim.name},
                           size="sm", color="secondary", outline=True),
            ], size="sm"), className="text-end"),
        ]))
    return rows


def _study_view(study, sort: Optional[dict] = None, picked: Sequence[str] = ()) -> html.Div:
    rows = _simulation_rows(study, sort, picked)
    if rows:
        table = html.Div([
            html.P([html.B("Show results"), " opens a simulation's stored results at once, "
                    "without running Dynasaur again. ", html.B("Analyse again"),
                    " appears when the results come from an older HIVE or do not belong to "
                    "the simulation files any more."], className="small mb-2"),
            dbc.Table([html.Thead(_header_row(sort)),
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
        Input("project-sort", "data"),
        State({"type": "project-pick", "sim": ALL}, "value"),
        State({"type": "project-pick", "sim": ALL}, "id"),
    )
    def show_study(store, value, sort, picked, ids):
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        if study is None:
            return None
        return _study_view(study, sort, [i["sim"] for i, v in zip(ids, picked) if v])

    @app.callback(
        Output("project-sort", "data"),
        Input({"type": "project-sort-by", "key": ALL}, "n_clicks"),
        State("project-sort", "data"),
        prevent_initial_call=True,
    )
    def sort_by(_clicks, sort):
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            raise PreventUpdate
        key = ctx.triggered_id["key"]
        # newest and largest first; names from A to Z; a second click turns it round
        desc = (not sort["desc"] if sort and sort.get("key") == key
                else key in ("analysed", "outputs"))
        return {"key": key, "desc": desc}

    @app.callback(
        Output("project-delete-dialog", "is_open"),
        Output("project-delete-text", "children"),
        Output("project-delete-name", "data"),
        Output("project-message", "children", allow_duplicate=True),
        Output(PROJECT_STORE_ID, "data", allow_duplicate=True),
        Input({"type": "project-delete", "sim": ALL}, "n_clicks"),
        Input("project-delete-cancel", "n_clicks"),
        Input("project-delete-confirm", "n_clicks"),
        State("project-delete-name", "data"),
        State(PROJECT_STORE_ID, "data"),
        State("project-study", "value"),
        prevent_initial_call=True,
    )
    def delete_outputs(_delete, _cancel, _confirm, asked, store, value):
        from restraint_system_analysis import kept_outputs, progress

        if not ctx.triggered or not ctx.triggered[0].get("value"):
            raise PreventUpdate
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        if ctx.triggered_id == "project-delete-cancel" or study is None:
            return False, None, None, no_update, no_update
        sims = {sim.name: sim for sim in study.simulations()}
        if ctx.triggered_id != "project-delete-confirm":
            sim = sims.get(ctx.triggered_id["sim"])
            if sim is None:
                raise PreventUpdate
            # the study goes along: the one on display may change in the meantime
            return (True, _delete_text(sim), {"study": str(study.root), "sim": sim.name},
                    None, no_update)
        if not asked or asked["study"] != str(study.root) or asked["sim"] not in sims:
            return False, None, None, no_update, no_update
        if progress.snapshot()["active"]:
            return False, None, None, dbc.Alert(
                "An analysis is running. Delete the outputs when it is done.",
                color="warning"), no_update
        try:
            kept_outputs.delete_kept(sims[asked["sim"]])
            message = dbc.Alert(f"The kept outputs of {asked['sim']} were deleted.",
                                color="success", dismissable=True)
        except OSError as error:
            message = dbc.Alert(f"The kept outputs of {asked['sim']} could not be deleted "
                                f"completely: {error}", color="danger")
        return False, None, None, message, dict(store or {}, rev=time.time())

    @app.callback(
        Output("restraint-hbm-results", "data", allow_duplicate=True),
        Output("url", "pathname", allow_duplicate=True),
        Output("project-analyse-message", "children"),
        Input({"type": "project-show", "sim": ALL}, "n_clicks"),
        Input({"type": "project-open", "sim": ALL}, "n_clicks"),
        State(PROJECT_STORE_ID, "data"),
        State("project-study", "value"),
        prevent_initial_call=True,
    )
    def act_on_simulation(_show, _open, store, value):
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
        from restraint_system_analysis.project_results import load_results

        results = load_results(sim.processed)
        results.note = f"Stored results of '{name}' in study '{study.name}'."
        return results.to_store(), "/restraint", None

    @app.callback(
        Output("project-keep-dialog", "is_open"),
        Output("project-keep-text", "children"),
        Output("project-keep-name", "data"),
        Output("project-run", "data"),
        Input({"type": "project-rerun", "sim": ALL}, "n_clicks"),
        Input("project-keep-cancel", "n_clicks"),
        Input("project-keep-no", "n_clicks"),
        Input("project-keep-yes", "n_clicks"),
        State("project-keep-name", "data"),
        State(PROJECT_STORE_ID, "data"),
        State("project-study", "value"),
        prevent_initial_call=True,
    )
    def ask_before_analysis(_rerun, _cancel, _no, _yes, asked, store, value):
        """'Analyse again': asks about the outputs when none are saved, then starts."""
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            raise PreventUpdate
        if isinstance(ctx.triggered_id, str):       # a button of the dialog
            start = asked and ctx.triggered_id != "project-keep-cancel"
            return False, None, None, dict(
                asked, keep=ctx.triggered_id == "project-keep-yes",
                started=time.time()) if start else no_update
        study = _study(dict(store or {}, study=value or (store or {}).get("study")))
        if study is None:
            raise PreventUpdate
        from core.project.layout import SimulationFolder

        name = ctx.triggered_id["sim"]
        sim = SimulationFolder(study.root / name)
        run = {"study": str(study.root), "sim": name}
        if _ask_to_keep(sim):
            return True, _keep_text(sim), run, no_update
        return False, None, None, dict(run, keep=None, started=time.time())

    @app.callback(
        Output("restraint-hbm-results", "data", allow_duplicate=True),
        Output("url", "pathname", allow_duplicate=True),
        Output("project-analyse-message", "children", allow_duplicate=True),
        Input("project-run", "data"),
        prevent_initial_call=True,
    )
    def run_analysis(run):
        if not run:
            raise PreventUpdate
        from core.project.layout import StudyLayout

        name = run["sim"]
        try:
            # 'Analyse again' always runs a fresh analysis ('Show results' opens the stored one)
            results = analyse_simulation(StudyLayout(Path(run["study"])), name, reuse=False,
                                         keep=run["keep"])
        except Exception as error:  # show any backend failure on the page
            return no_update, no_update, dbc.Alert(
                f"Analysis of {name} failed: {type(error).__name__}: {error}",
                color="danger", dismissable=True)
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
