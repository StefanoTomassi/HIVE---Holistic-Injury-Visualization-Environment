"""Compare up to six simulations (``/compare``; opened from the HIVE workspace page).

Every simulation is judged against a reference simulation that the user chooses. The
overview is drawn: an occupant per simulation, and a card per body region with a curve
and the main values as bars. Every body region has its own page with all its values (a
column per simulation) and its charts, one chart at a time.

The numbers come from ``restraint_system_analysis.compare``. The charts reuse the
restraint page's figure helpers, drawn for all simulations on the same axes.
``compare_highlight.js`` fades or hides simulations in the table and the charts.

Simulations are picked from the open HIVE study. A run without results can be
analysed from here: either a simulation of the study ("Analyse now") or a new run
folder ("Analyse a new run…", the same input window as on the main page).
"""

import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import dash_bootstrap_components as dbc
import numpy as np
import plotly.graph_objects as go
from dash import ALL, Dash, MATCH, Input, Output, State, ctx, dcc, html, no_update, register_page
from dash.exceptions import PreventUpdate
from plotly.subplots import make_subplots

from GUI.layout.pages import restraint_page as rp
from GUI.layout.pages import restraint_style as style
from GUI.layout.pages import body_sketches as sketches
from GUI.layout.pages import energy_view
from GUI.layout.pages import run_settings_view as settings_view
from GUI.layout.pages.project_table import display_name
from restraint_system_analysis import compare as cmp
from restraint_system_analysis import reference_values as ref
from restraint_system_analysis import sampling

COMPARE_PAGE_PATH = "/compare"
COMPARE_STORE_ID = "compare-store"
PAGE = "compare"  # id prefix
MAX_SIMS = 6
REFERENCE_COLOR = "#111111"
#: One per simulation. Chosen so that every pair (and black) stays apart for
#: colour-blind readers, without the green and red of the verdicts.
SIM_COLORS = ("#0f41cc", "#f8935d", "#892c63", "#47c5d1", "#a170eb", "#787618")
VERDICT_LOOK = {  # text, colour, symbol, cell background
    cmp.BETTER: ("better", style.SUCCESS, "▼", "rgba(31, 157, 85, 0.13)"),
    cmp.WORSE: ("worse", style.DANGER, "▲", "rgba(214, 69, 69, 0.13)"),
    cmp.SIMILAR: ("similar", style.NEUTRAL, "=", None),
}
MOTION = "Occupant motion"
SIMULATION = "Simulation"
OVERVIEW = "Overview"
SIMILAR_HELP = (
    f"Changes smaller than {100 * cmp.SIMILAR_RELATIVE:.0f} % (or, for risks, smaller "
    f"than {cmp.SIMILAR_RISK_POINTS:g} percentage points) count as similar. This band "
    "is a display choice of HIVE, not an injury threshold. For injury values and "
    "risks lower is better; belt and airbag values describe the restraint, so they get "
    "no verdict.")
_CARD = {"borderRadius": "10px"}
# flex set here, not with Bootstrap's d-flex: that class would beat display: none
_BAR_ROW = {"display": "flex", "flexWrap": "wrap", "alignItems": "center"}
_NO_WORKSPACE_STYLE = dict(_CARD, **_BAR_ROW, justifyContent="space-between",
                           background="#eef5fb", border="1px dashed #0173b2")


# --- pickers (page and main-page card) ---------------------------------------------
def _study_bar(prefix: str) -> html.Div:
    """Where HIVE looks for analysed simulations: workspace folder and study."""
    return html.Div([
        # no workspace yet: one clear first step
        html.Div([
            html.Div([html.B("First choose your HIVE workspace"), html.Br(),
                      html.Span("the folder that holds your studies. HIVE lists the "
                                "simulations analysed in it.", className="text-muted")],
                     className="me-3"),
            dbc.Button("Choose workspace…", id=f"{prefix}-pick-workspace", color="primary"),
        ], id=f"{prefix}-no-workspace", className="gap-2 p-3",
            style=dict(_NO_WORKSPACE_STYLE, display="none")),
        # workspace known: pick or create the study
        html.Div([
            html.Span("Study", className="fw-semibold me-2"),
            html.Div(dcc.Dropdown(id=f"{prefix}-study", clearable=False,
                                  placeholder="Choose a study"),
                     style={"minWidth": "220px", "flex": "1 1 220px"}),
            dbc.InputGroup([
                dbc.Input(id=f"{prefix}-new-study", placeholder="new study name",
                          size="sm"),
                dbc.Button("Create", id=f"{prefix}-create-study", color="secondary",
                           outline=True, size="sm"),
            ], size="sm", style={"maxWidth": "260px"}),
            html.Span([html.Span(id=f"{prefix}-workspace-path", className="text-muted"),
                       dbc.Button("Change workspace…", id=f"{prefix}-change-workspace",
                                  color="link", size="sm", className="py-0")],
                      className="small"),
        ], id=f"{prefix}-has-workspace", className="gap-2",
            style=dict(_BAR_ROW, display="none")),
        html.Div(id=f"{prefix}-study-message", className="small mt-1"),
    ], className="mb-3")


SHIFT_RANGE_MS = 500
SHIFT_HELP = ("Moves a run's curves along the time axis, e.g. +150 ms when another run "
              "settles the occupant for 150 ms before the crash starts. Only the charts "
              "move: peak values and verdicts do not depend on time. "
              "Occupant motion uses it for 'Play together'.")


layout = html.Div([
    html.H2("Compare simulations", className="mb-1"),
    html.P(["Every simulation is compared with the reference ★. ",
            html.Span("▼ green", style={"color": style.SUCCESS, "fontWeight": 600}),
            " is better (lower injury value), ",
            html.Span("▲ red", style={"color": style.DANGER, "fontWeight": 600}),
            " is worse.", rp._info(SIMILAR_HELP, "compare-info-page")],
           className="text-muted mb-3"),
    _study_bar(PAGE),
    html.Div([
        html.Div(dcc.Dropdown(id=f"{PAGE}-sims", multi=True, optionHeight=36,
                              placeholder=f"Choose 2 to {MAX_SIMS} simulations to compare"),
                 style={"flex": "1 1 420px"}),
        dbc.Button("+ Analyse a new run…", id=f"{PAGE}-new", color="link", size="sm"),
    ], className="d-flex flex-wrap align-items-center gap-2"),
    html.Div(id=f"{PAGE}-message", className="small mt-2"),
    html.Div(id=f"{PAGE}-notes", className="small mt-2"),
    html.Div([
        dbc.Button("Align the runs in time…", id="compare-shift-toggle", color="link",
                   size="sm", className="p-0 small"),
        rp._info(SHIFT_HELP, "compare-info-shift"),
        dbc.Collapse(html.Div(id="compare-shifts", className="d-flex flex-wrap gap-3 pt-2"),
                     id="compare-shift-collapse", is_open=False),
    ], id="compare-shift-box", style={"display": "none"}, className="mt-2"),
    dcc.Store(id="compare-analysed", data=None),  # time of the last analysis from here
    dcc.Store(id="compare-drawn", data=None),     # time the table was last drawn
    dcc.Store(id="compare-view", data={}),        # {"region": page, "charts": {region: key}}
    html.Div(id="compare-table", className="mt-3"),
], id="compare-root")

register_page(__name__, path=COMPARE_PAGE_PATH, name="Compare simulations",
              title="Compare simulations", layout=layout)


# --- data -------------------------------------------------------------------------
def _study_sims(project_store: Optional[dict]):
    from GUI.layout.pages.project_page import _study

    study = _study(project_store)
    return study, (study.simulations() if study is not None else [])


def _has_results(folder: Path) -> bool:
    return (Path(folder) / "restraint_hbm_status.json").is_file()


def _options(project_store: Optional[dict], extra: Sequence[Optional[str]] = ()
             ) -> List[dict]:
    """Every simulation of the open study; those without results say so."""
    _study, sims = _study_sims(project_store)
    folders = [(sim.name, str(sim.processed), _has_results(sim.processed)) for sim in sims]
    known = {value for _name_, value, _done in folders}
    for folder in extra:  # e.g. a run analysed into another study
        if folder and folder not in known:
            folders.append((_name(folder), folder, True))
            known.add(folder)
    # names without the date the folders start with; the date only where two names meet
    split = [display_name(name) for name, _value, _done in folders]
    count = Counter(shown for shown, _date in split)
    options = []
    for (shown, date), (_name_, value, done) in zip(split, folders):
        label = f"{shown}  ({date})" if count[shown] > 1 and date else shown
        options.append({"label": label if done else f"{label}  (not analysed yet)",
                        "value": value})
    return options


def _name(folder: Optional[str]) -> str:
    """Simulation folder name of a ``<sim>/data/processed`` folder."""
    if not folder:
        return "?"
    path = Path(folder)
    return path.parent.parent.name if path.name == "processed" else path.name


def _store_of(folder: Optional[str]) -> Optional[dict]:
    """The restraint page's results store for one processed folder."""
    if not folder or not _has_results(Path(folder)):
        return None
    from restraint_system_analysis.project_results import load_results

    try:
        return load_results(Path(folder)).to_store()
    except (OSError, ValueError):
        return None


def _side(folder: Optional[str]) -> Optional[dict]:
    store = _store_of(folder)
    if store is None:
        return None
    status = rp._load_status(store)
    return {"name": _name(folder), "folder": folder, "store": store, "status": status,
            "values": cmp.values_of(status),
            "chart_values": sampling.drop_invalid(cmp.values_of(status), status),
            "invalid": sampling.invalid_keys(status, short=True),
            "problems": sampling.problems(status)}


def _wanted(store: Optional[dict]) -> List[str]:
    """Simulations of the compare store, also of one saved by an older HIVE."""
    store = store or {}
    folders = store.get("sims") or [store.get("a"), store.get("b")]
    return list(dict.fromkeys(f for f in folders if f))[:MAX_SIMS]


def _updated_store(store: Optional[dict], sims: Sequence[str],
                   reference: Optional[str] = None) -> dict:
    """The store for ``sims``: a simulation keeps its colour as long as it is chosen."""
    store = store or {}
    colors = {f: c for f, c in (store.get("colors") or {}).items() if f in sims}
    for folder in sims:
        if folder not in colors:
            colors[folder] = next(i for i in range(MAX_SIMS) if i not in colors.values())
    reference = reference or store.get("reference")
    if reference not in sims:
        reference = sims[0] if sims else None
    return {"sims": list(sims), "reference": reference, "colors": colors,
            "shifts": {f: s for f, s in (store.get("shifts") or {}).items() if f in sims}}


def _runs(store: Optional[dict]) -> List[dict]:
    """The analysed simulations of the store, with short name, colour and time shift.
    The reference is the chosen one, else the first."""
    store = _updated_store(store, _wanted(store))
    runs = [run for run in map(_side, store["sims"]) if run is not None]
    if not runs:
        return []
    folders = [run["folder"] for run in runs]
    reference = store["reference"] if store["reference"] in folders else folders[0]
    for run, short in zip(runs, cmp.short_names([run["name"] for run in runs])):
        folder = run["folder"]
        run.update(short=short, reference=folder == reference,
                   id="s" + hashlib.md5(folder.encode("utf-8")).hexdigest()[:8],
                   color=(REFERENCE_COLOR if folder == reference
                          else SIM_COLORS[store["colors"][folder]]),
                   shift=store["shifts"].get(folder) or 0)
    return runs


def _analysed_on(run: dict) -> str:
    from restraint_system_analysis.hbm import CRITERIA_CSV

    stamp = Path(run["folder"]) / CRITERIA_CSV  # the status file is updated later on
    if not stamp.is_file():
        stamp = Path(run["folder"]) / "restraint_hbm_status.json"
    return time.strftime("%d %b %Y, %H:%M", time.localtime(stamp.stat().st_mtime))


# --- notes above the table ------------------------------------------------------------
def _waiting_notes(folders: Sequence[str]) -> List[html.Div]:
    """One line with 'Analyse now' per chosen simulation that cannot be compared yet."""
    return [html.Div([
        html.B(display_name(_name(folder))[0], title=_name(folder)),
        " has no results that can be read. " if _has_results(Path(folder))
        else " is not analysed yet. ",
        dbc.Button("Analyse now", id={"type": "compare-analyse", "sim": folder},
                   color="primary", size="sm", className="py-0 ms-1"),
        html.Span(" takes a few minutes", className="text-muted ms-1"),
    ], className="mb-1") for folder in folders]


def _sampling_note(runs: Sequence[dict]) -> Optional[html.Div]:
    """One line on values left out because a run saved its data too rarely."""
    affected = [run for run in runs if run["problems"]]
    if not affected:
        return None
    detail = []
    for run in affected:
        names = ", ".join(dict.fromkeys(p.check.name for p in run["problems"]))
        detail += [html.B(f"{run['short']}: "), names, html.Br()]
    detail.append("A filter of class CFC n needs a sample every 1/(10 n) s, e.g. every "
                  "0.1 ms for HIC (CFC 1000), per SAE J211-1 sec. 9.2.")
    return html.Div([
        html.Span("⚠ ", style={"color": style.WARNING}),
        f"Some values of {', '.join(run['short'] for run in affected)} are not compared: "
        "the data was saved too rarely for them.",
        rp._info(detail, "compare-sampling-info", placement="bottom"),
    ], className="mb-1")


# --- table -------------------------------------------------------------------------
def _slug(region: str) -> str:
    return re.sub(r"\W+", "-", region)


def _cell(row: cmp.ManyRow, cell: cmp.Row, run: dict, alone: bool) -> html.Td:
    """Value with the verdict as symbol and tint; the rest is in the tooltip."""
    text, color, symbol, background = VERDICT_LOOK.get(cell.verdict, ("", None, "", None))
    if alone:
        symbol = ""
    value = cmp.format_value(cell.b, replace(row.item, unit=""))
    tip = [run["name"]]
    css = {"fontFamily": style.NUMERIC_FONT}
    if cell.verdict == cmp.NOT_COMPARABLE:
        css.update(color="#8a949c")
        if cell.b is not None:
            css.update(textDecoration="underline dotted", cursor="help")
            tip.append("Not compared: " + (cell.note or "the reference has no value"))
    else:
        if text:
            tip.append(f"{text} than the reference" if cell.verdict != cmp.SIMILAR
                       else "similar to the reference")
        if cell.verdict != cmp.REFERENCE and cmp.format_change(cell):
            tip.append(f"{cmp.format_change(cell)} from the reference")
        if cell.note:
            tip.append(cell.note)
    if background:
        css["backgroundColor"] = background
    return html.Td([value, html.Span(symbol, className="cmp-mark", style={"color": color})],
                   title="\n".join(tip), className="text-end", style=css,
                   **{"data-sim": run["id"]})


def _head(runs: Sequence[dict]) -> html.Thead:
    cells = [html.Th("", className="cmp-label")]
    for run in runs:
        star = (html.Span("★", title="This is the reference", className="cmp-star")
                if run["reference"] else
                html.Button("☆", id={"type": "compare-ref", "sim": run["folder"]},
                            title="Make this the reference", className="cmp-star"))
        cells.append(html.Th(html.Div([
            html.Button([html.Span(className="cmp-swatch", style={"background": run["color"]}),
                         # a long name may break after its underscores
                         html.Span(run["short"].replace("_", "_\u200b"))],
                        className="cmp-chip", **{"data-chip": run["id"]},
                        title=f"{run['name']}\nAnalysed {_analysed_on(run)}\n"
                              "Point: highlight · click: hide or show"),
            star,
        ], className="cmp-name"), **{"data-sim": run["id"]}))
    return html.Thead(html.Tr(cells))


def _table(runs: Sequence[dict]) -> html.Div:
    """One table for all pages: ``compare_highlight.js`` shows the rows of the open one
    (the overview has its own two), so changing the page is immediate."""
    reference = next(i for i, run in enumerate(runs) if run["reference"])
    rows = cmp.compare_many([cmp.Run(r["short"], r["values"], r["invalid"]) for r in runs],
                            reference)
    energy = energy_view.compare_row(runs, f"cmp-of-{OVERVIEW}")
    body = (([_occupants(rows, runs)] if len(runs) > 1 else [])
            + ([energy] if energy is not None else []) + [_cards(rows, runs)])
    pages = [OVERVIEW]
    for region in cmp.REGIONS + (MOTION,):
        region_rows = [r for r in rows if r.item.region == region]
        if not region_rows and region != MOTION:
            continue
        slug = _slug(region)
        pages.append(region)
        for row in sorted(region_rows, key=lambda r: not r.item.main):
            unit = f" [{row.item.unit}]" if row.item.unit else ""
            body.append(html.Tr(
                [html.Td(row.item.label + unit)]
                + [_cell(row, cell, run, len(runs) == 1) for cell, run in zip(row.cells, runs)],
                className=f"cmp-of-{slug}"))
        body.append(html.Tr(html.Td(
            html.Div(id={"type": "compare-charts", "region": region},
                     className="cmp-charts"),
            colSpan=len(runs) + 1), className=f"cmp-of-{slug}"))
    pages.append(SIMULATION)
    body += settings_view.compare_rows(
        [run["store"] for run in runs], f"cmp-of-{_slug(SIMULATION)}",
        lambda text, differs, i: _setting_cell(text, differs, runs[i]))
    buttons = [html.Button(page, id={"type": "compare-region", "region": page, "from": "tab"},
                           className="cmp-tab", **{"data-page": _slug(page)}) for page in pages]
    return html.Div([
        html.Div(buttons, className="cmp-tabs"),
        html.Div(html.Table([_head(runs), html.Tbody(body)], className="cmp-table",
                            style={"minWidth": f"{260 + 110 * len(runs)}px"}),
                 className="cmp-wrap"),
    ])


def _setting_cell(text: str, differs: bool, run: dict) -> html.Td:
    """A run's value of a simulation setting; tinted when the runs differ."""
    css = {"fontFamily": style.NUMERIC_FONT}
    if differs:
        css["backgroundColor"] = "#fff3cd"
    return html.Td(text, title=run["name"], style=css,
                   **{"data-sim": run["id"]})


# --- charts -----------------------------------------------------------------------
@dataclass(frozen=True)
class Chart:
    key: str
    label: str
    make: Callable[[dict], go.Figure]   # results store of one run -> its figure
    columns: int = 3                    # panels side by side when a run has several lines
    shift: bool = True                  # False: not over time
    panel: Optional[Callable[[str], str]] = None    # line name -> panel name


def _signal_chart(key: str, label: str, region: str, pattern: str, title: str, y_title: str,
                  columns: int = 3) -> Chart:
    def make(store: dict) -> go.Figure:
        # arrays: Plotly checks every single number of a list
        return rp._time_figure([(name, np.asarray(x), np.asarray(y), unit) for name, x, y, unit
                                in rp._signals(store, region, pattern)], title, y_title)

    return Chart(key, label, make, columns)


def _neck_chart(key: str, label: str, channel: str, factor: float, y_title: str) -> Chart:
    def make(store: dict) -> go.Figure:
        from restraint_system_analysis.neck_loads import read_neck_load_series

        series = read_neck_load_series(store.get("neck_loads_csv"))
        method = "measured" if "measured" in series else "calculated"
        figure = go.Figure()
        if series.get(method):
            figure.add_trace(go.Scattergl(x=series[method]["time"],
                                          y=series[method][channel] * factor, mode="lines",
                                          name=f"{label} ({method})"))
        figure.update_layout(title=f"Upper neck: {label.lower()}", xaxis_title="time [ms]",
                             yaxis_title=y_title, **rp.GRAPH_LAYOUT)
        return figure

    return Chart(key, label, make)


def _all_values(store: dict) -> Dict[str, float]:
    return rp._values(rp._load_status(store))


#: Charts per region, most important first. "hic_risk" is drawn from the values.
CHARTS: Dict[str, Tuple[Chart, ...]] = {
    cmp.HEAD: (
        _signal_chart("head_acc", "Acceleration", rp.HEAD, r"resultant_acceleration",
                      "Head acceleration", "acceleration"),
        _signal_chart("head_omega", "Rotation speed", rp.HEAD, r"head_r[xyz]_velocity",
                      "Head rotation speed", "angular velocity"),
        Chart("hic_risk", "HIC risk curve", lambda s: go.Figure(), shift=False),
    ),
    cmp.NECK: (
        _neck_chart("neck_force", "Axial force", "Fz", 1000.0, "force [N], tension +"),
        _neck_chart("neck_moment", "Bending moment", "My", 1.0, "moment [Nm], flexion +"),
        _signal_chart("nic", "NIC", rp.NECK, r"(^|_)NIC$", "Neck Injury Criterion", "NIC"),
    ),
    cmp.THORAX: (Chart("deflection", "Chest deflection",
                       lambda s: rp._deflection_figure(s, {})),),
    cmp.LOWER: (
        _signal_chart("pelvis", "Pelvis acceleration", rp.LOWER, r"pelvis",
                      "Pelvis acceleration", "acceleration"),
        Chart("knee", "Knee ligament strain", lambda s: rp._knee_time_figure(s), 4),
    ),
    cmp.SPINE: (_signal_chart("spine", "Thoracic disc forces", rp.LOWER, r"_axial$",
                              "Thoracic spine disc forces", "force", 4),),
    cmp.BELT: (
        Chart("belt_force", "Belt forces", lambda s: rp._belt_force_figure(s, {})),
        Chart("retractor", "Retractor", lambda s: rp._retractor_figure(s, {})),
        Chart("limiter_curve", "Load limiter",
              lambda s: rp._limiter_curve_figure(s, _all_values(s)), shift=False,
              panel=lambda name: name.rsplit(": ", 1)[0]),
        Chart("section_length", "Change of length",
              lambda s: rp._belt_section_figures(s, _all_values(s))[0]),
        Chart("section_energy", "Section energy",
              lambda s: rp._belt_section_figures(s, _all_values(s))[1]),
    ),
    cmp.AIRBAG: tuple(
        Chart(f"airbag_{i}", label, lambda s, i=i: rp._airbag_figures(s)[i])
        for i, label in enumerate(("Pressure", "Volume", "Gas internal energy",
                                   "Contact force"))),
    cmp.QUALITY: (
        Chart("energy", "Energy balance", lambda s: rp._quality_figure(
            s, ("total_energy", "kinetic_energy", "internal_energy"),
            "Energy balance of the whole model", "energy [kJ]", scale=1e-3)),
        Chart("hourglass", "Hourglass energy", lambda s: rp._quality_figure(
            s, ("hourglass_energy", "hbm_hourglass_energy"), "Hourglass energy",
            "energy [J]")),
        Chart("ratio", "Energy ratio", lambda s: rp._quality_figure(
            s, ("energy_ratio",), "Energy ratio", "energy ratio [-]")),
    ),
}


@lru_cache(maxsize=200)
def _cached_figure(folder: str, _stamp: float, region: str, key: str) -> go.Figure:
    chart = next(c for c in CHARTS[region] if c.key == key)
    return chart.make(_store_of(folder))


def _figure_of(run: dict, region: str, chart: Chart) -> go.Figure:
    """One run's own figure; read again only after a new analysis."""
    stamp = (Path(run["folder"]) / "restraint_hbm_status.json").stat().st_mtime
    return _cached_figure(run["folder"], stamp, region, chart.key)


def _lines(figure: go.Figure) -> list:
    return [t for t in figure.data
            if t.name and "lines" in (t.mode or "") and t.x is not None and len(t.x)]


#: What a line name says in brackets: the filter, how the neck loads were found.
_BRACKETS = re.compile(r"\([^()]*\)$")


def _line_name(trace) -> str:
    # the name without the numbers some charts add to it ("label · 514 mm at start")
    return trace.meta if isinstance(trace.meta, str) and trace.meta else trace.name


def _draw_order(runs: Sequence[dict]) -> List[dict]:
    """The reference last, so it lies on top."""
    return sorted(runs, key=lambda run: run["reference"])


def _trace(run: dict, trace, chart: Chart, label: str, legend: bool) -> go.Scattergl:
    return go.Scattergl(
        x=np.asarray(trace.x, dtype=float) + (run["shift"] if chart.shift else 0),
        y=np.asarray(trace.y, dtype=float), mode="lines",
        name=run["short"], legendgroup=run["id"], showlegend=legend,
        legendrank=1001 if run["reference"] else 1002,
        line=dict(color=run["color"], width=2.5 if run["reference"] else 2,
                  dash=trace.line.dash if chart.panel else None),
        hovertemplate=f"{run['short']}: %{{y:.4g}}<extra>{label}</extra>")


def _chart_figure(runs: Sequence[dict], region: str, chart: Chart) -> go.Figure:
    """All runs in one chart; one panel per line when a run has several lines."""
    figures = {run["id"]: _figure_of(run, region, chart) for run in runs}
    first = next(f for f in figures.values() if _lines(f))
    single = max(len(_lines(f)) for f in figures.values()) == 1
    panels: Dict[str, list] = {}                 # panel name -> [(run id, line)]
    for run in runs:
        for trace in _lines(figures[run["id"]]):
            name = _line_name(trace)
            panels.setdefault(chart.panel(name) if chart.panel else name, []).append(
                (run["id"], trace))
    layout = dict(rp.GRAPH_LAYOUT)
    # the names above the table hide and show the runs, in all charts at once
    layout["legend"] = dict(layout["legend"], itemclick=False, itemdoubleclick=False)
    named = set()
    # the title names the line, unless the runs have different ones (e.g. neck methods)
    differ = single and len(panels) > 1

    def add(out: go.Figure, name: str, **position) -> None:
        for run in _draw_order(runs):
            for owner, trace in panels[name]:
                if owner == run["id"]:
                    out.add_trace(_trace(run, trace, chart, name if differ else "",
                                         owner not in named), **position)
                    named.add(owner)

    if single or len(panels) == 1:
        out = go.Figure(layout=first.layout)     # with the limit lines
        for name in panels:
            add(out, name)
        if not differ:
            out.layout.title.text = " ".join(
                [out.layout.title.text, *_BRACKETS.findall(next(iter(panels)))])
        out.update_layout(height=450, **layout)
        return out
    names = list(panels)
    columns = min(chart.columns, len(names))
    rows = (len(names) + columns - 1) // columns
    out = make_subplots(rows=rows, cols=columns, shared_xaxes=True, subplot_titles=names,
                        vertical_spacing=0.12 / max(rows - 1, 1) + 0.04,
                        horizontal_spacing=0.06)
    for index, name in enumerate(names):
        add(out, name, row=index // columns + 1, col=index % columns + 1)
    out.update_annotations(font_size=11)         # the panel titles
    out.update_layout(title=first.layout.title.text,
                      height=max(450, (230 if columns <= 3 else 190) * rows + 140), **layout)
    out.update_yaxes(title_text=first.layout.yaxis.title.text, col=1)
    out.update_xaxes(title_text=first.layout.xaxis.title.text or "time [ms]", row=rows)
    return out


def _hic_figure(runs: Sequence[dict]) -> Optional[go.Figure]:
    """The risk curves with the markers of every run."""
    hics = [(run, rp._get(run["chart_values"], "HIC15")) for run in _draw_order(runs)]
    hics = [(run, hic) for run, hic in hics if hic]
    if not hics:
        return None
    figure = rp._hic_risk_figure(max(hic for _run, hic in hics))
    figure.data = [t for t in figure.data if t.mode == "lines"]
    for trace, dash in zip(figure.data, ("dot", "solid")):
        trace.line.color, trace.line.dash, trace.line.width = "#9aa5ae", dash, 2
    figure.layout.shapes = [s for s in figure.layout.shapes
                            if not (s.type == "line" and s.line.color == style.NEUTRAL)]
    figure.layout.annotations = [a for a in figure.layout.annotations
                                 if "this crash" not in str(a.text)]
    levels = list(rp.HIC_RISK_LOGNORMAL)
    for run, hic in hics:
        figure.add_trace(go.Scatter(
            x=[hic] * len(levels), y=[100 * rp.hic_risk(hic, level) for level in levels],
            mode="markers", name=run["short"], legendgroup=run["id"], text=levels,
            legendrank=1001 if run["reference"] else 1002,
            marker=dict(size=11, color=run["color"], line=dict(color="white", width=2)),
            hovertemplate=f"{run['short']}: HIC %{{x:.0f}}, %{{text}} risk %{{y:.0f}} %"
                          "<extra></extra>"))
    figure.update_layout(height=450)
    return figure


# --- overview ---------------------------------------------------------------------------
#: Occupant drawing: colour and symbol per verdict of a body region.
BODY_LOOK = {
    cmp.BETTER: (style.SUCCESS, "▼"), cmp.WORSE: (style.DANGER, "▲"),
    cmp.MIXED: (style.WARNING, "±"), cmp.SIMILAR: ("#8d99a3", "="),
}
BODY_PLAIN = "#d5dbe0"          # the reference, and what cannot be compared
BODY_REGIONS = (cmp.HEAD, cmp.NECK, cmp.THORAX, cmp.SPINE, cmp.LOWER)
#: Limits drawn in the bars (same units as the values): FMVSS 208 and, for the
#: hourglass energy, Euro NCAP CP 551.
BAR_LIMITS = {
    "HIC15": ref.HIC15_LIMITS["FMVSS 208"], "Nij": ref.NECK_LIMITS["Nij FMVSS 208"],
    "chest_deflection_max": ref.CHEST_DEFLECTION_LIMITS["FMVSS 208"],
    "femur_left_peak_force": ref.FEMUR_LIMITS["FMVSS 208"],
    "femur_right_peak_force": ref.FEMUR_LIMITS["FMVSS 208"],
    "quality_hourglass_ratio": ref.QUALITY_LIMITS["hourglass"],
}
#: A limit further away than this many times the largest value is written, not drawn.
LIMIT_IN_VIEW = 3.0
#: The curve of a region's card: chart, start of the line's name (its first line).
MINI_CURVES = {
    cmp.HEAD: ("head_acc", ""), cmp.NECK: ("neck_force", ""), cmp.THORAX: ("deflection", ""),
    cmp.LOWER: ("pelvis", ""), cmp.BELT: ("belt_force", "Shoulder belt"),
    cmp.QUALITY: ("hourglass", "Hourglass energy"),
}


def _occupant(looks: Dict[str, Tuple[str, str]], tip: str) -> html.Img:
    """Seated occupant from the side, a colour and symbol per body region."""
    def color(region: str) -> str:
        return looks.get(region, (BODY_PLAIN, ""))[0]

    def limb(points: str, region: str, width: int) -> str:
        return (f'<polyline points="{points}" fill="none" stroke="{color(region)}" '
                f'stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>')

    parts = [
        '<path d="M24 38 L34 100 L82 100" fill="none" stroke="#edf0f2" stroke-width="13" '
        'stroke-linecap="round" stroke-linejoin="round"/>',
        limb("54,94 90,88 101,122 110,122", cmp.LOWER, 12),
        limb("42,47 48,86", cmp.SPINE, 6),
        f'<ellipse cx="60" cy="63" rx="13" ry="18" fill="{color(cmp.THORAX)}"/>',
        limb("53,36 52,40", cmp.NECK, 8),
        f'<circle cx="57" cy="18" r="14" fill="{color(cmp.HEAD)}"/>',
    ]
    for region, x, y in ((cmp.HEAD, 57, 23), (cmp.NECK, 69, 43), (cmp.THORAX, 60, 68),
                         (cmp.SPINE, 30, 70), (cmp.LOWER, 74, 96)):
        if region in looks:
            parts.append(rp._text(x, y, looks[region][1], 13, "middle", "#222222"))
    image = rp._svg_image(parts, 125, 132)
    image.alt = image.title = tip
    image.style = {"width": "100%", "maxWidth": "125px"}
    return image


def _occupants(rows: Sequence[cmp.ManyRow], runs: Sequence[dict]) -> html.Tr:
    """One occupant under every name: where it is loaded more or less."""
    def entry(verdict: str, text: str) -> html.Div:
        color, symbol = BODY_LOOK[verdict]
        return html.Div([html.Span(symbol, className="cmp-mark", style={"color": color}), text])

    cells = [html.Td([html.Div("Injury values compared with ★", className="fw-bold mb-1"),
                      entry(cmp.BETTER, "lower"), entry(cmp.WORSE, "higher"),
                      entry(cmp.MIXED, "some lower, some higher"),
                      entry(cmp.SIMILAR, "similar"),
                      html.Div("pale: no comparison", className="text-muted")],
                     className="small")]
    for index, run in enumerate(runs):
        looks, tip = {}, [run["name"]]
        for region in BODY_REGIONS:
            verdict = cmp.region_verdict(rows, index, region)
            if verdict in BODY_LOOK:
                looks[region] = BODY_LOOK[verdict]
            basis = [f"{row.item.label} {row.cells[index].verdict}"
                     for row in cmp.region_basis(rows, index, region)]
            if not run["reference"]:
                tip.append(f"{region}: {', '.join(basis) or 'no value to compare'}")
        cells.append(html.Td([
            _occupant(looks, "\n".join(tip)),
            html.Div("reference" if run["reference"] else "", className="small text-muted"),
        ], className="text-end", **{"data-sim": run["id"]}))
    return html.Tr(cells, className=f"cmp-of-{OVERVIEW}")


def _bars(row: cmp.ManyRow, runs: Sequence[dict]) -> html.Div:
    """One value: a bar per run, in the order of the names above."""
    item = row.item
    unit = f" [{item.unit}]" if item.unit else ""
    bad = [cmp.lookup(run["invalid"], item.key) for run in runs]
    values = [None if reason else cell.b for cell, reason in zip(row.cells, bad)]
    known = [value for value in values if value is not None]
    if not known:
        return html.Div([item.label, html.Span(": not valid in these runs",
                                               className="text-muted")],
                        title=next((r for r in bad if r), ""), className="cmp-value small")
    if item.kind == cmp.PASS_FAIL:
        marks = [html.Span([html.Span(className="cmp-swatch", style={"background": run["color"]}),
                            "n/a" if value is None else "✓ pass" if value else "✗ fail"],
                           className="cmp-sim", title=run["name"], **{"data-sim": run["id"]})
                 for run, value in zip(runs, values)]
        return html.Div([html.Div(item.label), html.Div(marks, className="cmp-checks")],
                        className="cmp-value small")
    if not any(known) and len(known) == len(runs) > 1:
        return html.Div([item.label, html.Span(f": 0{unit and ' ' + item.unit} in all runs",
                                               className="text-muted")],
                        className="cmp-value small")
    top, limit, note = max(known), BAR_LIMITS.get(item.key), None
    if item.kind == cmp.RISK:
        top = 100.0
    elif limit is not None:
        if limit.value <= LIMIT_IN_VIEW * top:
            top = max(top, limit.value)
        else:
            note, limit = f"far below the limit ({limit.value:g})", None
    lines, without = [], 0
    for run, cell, value, reason in zip(runs, row.cells, values, bad):
        if value is None and not reason:
            without += 1
            continue
        _text, color, symbol, _tint = VERDICT_LOOK.get(cell.verdict, ("", None, "", None))
        text = ("not valid" if reason else cmp.format_value(value, replace(item, unit="")))
        tip = [f"{run['name']}: {text}", cmp.format_change(cell)
               if cell.verdict != cmp.REFERENCE else "", reason or cell.note]
        track = [html.Span(className="cmp-fill", style={
            "width": f"{100 * max(value or 0, 0) / top if top > 0 else 0:.1f}%",
            "background": run["color"]})] if value is not None else []
        if limit is not None:
            track.append(html.Span(className="cmp-limit",
                                   style={"left": f"{100 * limit.value / top:.1f}%"}))
        lines.append(html.Div([
            html.Span(track, className="cmp-track"),
            html.Span([text, html.Span(symbol if len(runs) > 1 else "", className="cmp-mark",
                                       style={"color": color})], className="cmp-number"),
        ], className="cmp-sim cmp-bar", title="\n".join(filter(None, tip)),
            **{"data-sim": run["id"]}))
    if without:
        lines.append(html.Div(f"no value in {without} of {len(runs)} runs",
                              className="text-muted"))
    return html.Div([html.Div([item.label + unit, html.Span(note, className="text-muted ms-2")]),
                     *lines], className="cmp-value small")


def _missing_airbags(runs: Sequence[dict]) -> List[html.Div]:
    """Why runs with airbags in the model have no airbag data (the stored reason)."""
    reasons: Dict[str, List[str]] = {}
    for run in runs:
        for entry in run["status"].get("statuses", []):
            if entry.get("region") == rp.AIRBAG and not entry.get("available"):
                reasons.setdefault(entry.get("missing_reason") or "not evaluated",
                                   []).append(run["short"])
    return [html.Div([f"{'All runs' if len(names) == len(runs) > 1 else ', '.join(names)}: ",
                      reason], className="cmp-value small text-muted")
            for reason, names in reasons.items()]


def _cards(rows: Sequence[cmp.ManyRow], runs: Sequence[dict]) -> html.Tr:
    """One card per body region: its curve and its main values as bars."""
    cards = []
    for region in cmp.REGIONS:
        shown = [row for row in rows if row.item.region == region and row.item.main]
        if region in BODY_REGIONS:      # also what colours the occupants instead of them
            used = {row.item.key for index in range(len(runs))
                    for row in cmp.region_basis(rows, index, region)}
            shown += [row for row in rows if row.item.key in used and not row.item.main]
        missing = _missing_airbags(runs) if region == cmp.AIRBAG else []
        if not shown:
            if missing:                 # no page to open
                cards.append(html.Div([html.Div(region, className="cmp-region"), *missing],
                                      className="cmp-card cmp-empty"))
            continue
        cards.append(html.Div([
            html.Button([region, html.Span("›", className="cmp-arrow")], className="cmp-region",
                        title=f"All values and charts: {region}"),
            html.Div(id={"type": "compare-mini", "region": region}, className="cmp-mini")
            if region in MINI_CURVES else None,
            *[_bars(row, runs) for row in shown], *missing,
        ], id={"type": "compare-region", "region": region, "from": "card"}, n_clicks=0,
            className="cmp-card"))
    caption = html.Div([
        html.Span(className="cmp-limit-key"),
        "Limit: FMVSS 208 for crash-test dummies, indicative for the human body model; "
        "hourglass energy: Euro NCAP CP 551",
        rp._info(f"{rp.INDICATIVE_NOTE} Sources: {ref.SOURCES['FMVSS208']}; "
                 f"{ref.SOURCES['EuroNCAP_CP551']}",
                 "compare-info-limit"),
    ], className="small text-muted mt-2")
    return html.Tr(html.Td([html.Div(cards, className="cmp-cards"), caption],
                           colSpan=len(runs) + 1), className=f"cmp-of-{OVERVIEW}")


def _thin(x: np.ndarray, y: np.ndarray, bins: int = 200) -> Tuple[np.ndarray, np.ndarray]:
    """Smallest and largest point of every bin: a small curve that keeps its peaks."""
    size = len(x) // bins
    if size < 3:
        return x, y
    count = len(x) // size * size
    blocks = np.where(np.isfinite(y[:count]), y[:count], 0).reshape(-1, size)
    start = np.arange(0, count, size)
    keep = np.unique(np.concatenate([start + blocks.argmin(axis=1), start + blocks.argmax(axis=1),
                                     np.arange(count, len(x))]))
    return x[keep], y[keep]


def _mini_curve(runs: Sequence[dict], region: str):
    """The region's most important curve, small."""
    key, start = MINI_CURVES[region]
    chart = next(c for c in CHARTS[region] if c.key == key)
    figure, names, title = go.Figure(), set(), ""
    for run in _draw_order(runs):
        own = _figure_of(run, region, chart)
        trace = next((t for t in _lines(own) if _line_name(t).startswith(start)), None)
        if trace is None:
            continue
        names.add(_line_name(trace))
        title = " ".join([_line_name(trace) if start else own.layout.title.text,
                          *([] if start else _BRACKETS.findall(_line_name(trace))),
                          *re.findall(r"\[.*?\]", own.layout.yaxis.title.text or "")])
        x, y = _thin(np.asarray(trace.x, dtype=float), np.asarray(trace.y, dtype=float))
        figure.add_trace(go.Scatter(x=x + run["shift"], y=y, mode="lines",
                                    legendgroup=run["id"],
                                    line=dict(color=run["color"],
                                              width=2 if run["reference"] else 1.5)))
    if not figure.data:
        return None
    if region == cmp.NECK and len(names) > 1:
        return html.Div("Neck loads are measured in some runs and calculated in others, so "
                        "they are not drawn together here.", className="small text-muted")
    axis = dict(nticks=4, tickfont_size=10, showgrid=False, zeroline=False)
    figure.update_layout(
        title=dict(text=title, font_size=11, x=0, xref="paper", y=0.97, yanchor="top"),
        height=150, showlegend=False, margin=dict(l=40, r=8, t=24, b=22),
        xaxis=dict(axis, ticksuffix=" ms"), yaxis=axis)
    return dcc.Graph(figure=figure, responsive=True, style={"height": "150px"},
                     config={"staticPlot": True})


def _graph(figure: go.Figure, key: str) -> dcc.Graph:
    # a fixed height: a responsive chart without one can collapse (see rp._graph)
    return dcc.Graph(figure=figure, config=style.graph_config(f"hive_compare_{key}"),
                     style={"height": f"{figure.layout.height or 450}px"})


def _buttons(region: str, choices: Sequence[Tuple[str, str]], chosen: str) -> html.Div:
    return html.Div([
        dbc.Button(label, id={"type": "compare-chart", "region": region, "chart": key},
                   size="sm", color="primary", outline=key != chosen,
                   className="rounded-pill py-0 px-3") for key, label in choices
    ], className="d-flex flex-wrap gap-2 pt-2 pb-1")


def _play_together(shown: Sequence[dict], figures: Sequence[go.Figure]) -> Optional[html.Div]:
    """Button and time slider for both views (``compare_highlight.js``): one clock in
    ms, because the runs do not have the same frames. Both views get the same axes."""
    if len(figures) < 2 or not all(figure.frames for figure in figures):
        return None
    for axis in ("xaxis", "yaxis"):
        ranges = [figure.layout[axis].range for figure in figures]
        for figure in figures:
            figure.layout[axis].range = [min(r[0] for r in ranges), max(r[1] for r in ranges)]
    times = [float(frame.name) + run["shift"] for run, figure in zip(shown, figures)
             for frame in figure.frames]
    moved = [f"{run['short']} moved by {run['shift']:+g} ms" for run in shown if run["shift"]]
    return html.Div([
        html.Button("▶ Play together", className="cmp-play btn btn-primary btn-sm"),
        dcc.Input(type="range", min=min(times), max=max(times), step=1, value=min(times),
                  className="cmp-clock"),
        html.Span(f"{min(times):.0f} ms", className="cmp-time",
                  style={"fontFamily": style.NUMERIC_FONT}),
        html.Span(" · ".join(moved), className="small text-muted"),
    ], className="d-flex flex-wrap align-items-center gap-3 pt-2")


def _motion(runs: Sequence[dict], chosen: Optional[str]) -> list:
    """The reference next to one other run.

    The ids are new every time, so the browser builds new charts: one that is reused
    for another run loses its animation frames."""
    fresh = time.time_ns()
    reference = next(run for run in runs if run["reference"])
    others = [run for run in runs if run is not reference]
    other = next((run for run in others if run["id"] == chosen), others[0] if others else None)
    shown = [run for run in (reference, other) if run is not None]
    figures = [rp._motion_figure(run["store"]) for run in shown]
    together = _play_together(shown, figures)
    for figure in figures:      # half as wide as on the restraint page: keep the parts apart
        figure.update_layout(title=None, margin_t=60)
        figure.update_layout(sliders=[dict(x=0.32, len=0.68)] if figure.frames else [])
    return [
        _buttons(MOTION, [(r["id"], r["short"]) for r in others], other["id"])
        if len(others) > 1 else None,
        html.Div(together, id=f"compare-together-{fresh}"),
        dbc.Row([dbc.Col([
            html.Div([html.Span(className="cmp-swatch", style={"background": run["color"]}),
                      run["short"], " (reference)" if run["reference"] and others else ""],
                     className="fw-bold pt-2"),
            html.Div(_graph(figure, f"motion_{run['id']}"), className="cmp-motion",
                     **{"data-shift": run["shift"]}),
        ], xs=12, lg=6) for run, figure in zip(shown, figures)], id=f"compare-motion-{fresh}"),
    ]


def _region_charts(runs: Sequence[dict], region: str, chosen: Optional[str]) -> list:
    """Buttons for the charts that have data, and the chosen one."""
    if region == MOTION:
        return _motion(runs, chosen)
    hic = _hic_figure(runs) if region == cmp.HEAD else None
    charts = [chart for chart in CHARTS.get(region, ())
              if (hic is not None if chart.key == "hic_risk"
                  else any(_lines(_figure_of(run, region, chart)) for run in runs))]
    if not charts:
        return [html.Div("No time histories for this part.", className="small text-muted py-2")]
    chart = next((c for c in charts if c.key == chosen), charts[0])
    notes = []
    if chart.key == "hic_risk":
        figure = hic
    else:
        figure = _chart_figure(runs, region, chart)
        without = [run["short"] for run in runs if not _lines(_figure_of(run, region, chart))]
        if without:
            notes.append(f"No data in {', '.join(without)}")
        notes += [f"{run['short']} moved by {run['shift']:+g} ms" for run in runs
                  if run["shift"] and chart.shift]
    sketch = _sketch(runs, region, chart)
    return [_buttons(region, [(c.key, c.label) for c in charts], chart.key)
            if len(charts) > 1 else None,
            html.Div(" · ".join(notes), className="small text-muted") if notes else None,
            html.Div([sketch, _graph(figure, chart.key)], style={"position": "relative"})
            if sketch else _graph(figure, chart.key)]


#: Sketch of each chart (``restraint_page`` sketch kinds), as on the restraint page.
SKETCHES = {"head_acc": "head", "head_omega": "head", "hic_risk": "head",
            "neck_force": "neck_loads", "neck_moment": "neck_loads", "nic": "neck_points",
            "deflection": "chest_deflection", "pelvis": "pelvis", "knee": "knee",
            "spine": "spine", "belt_force": "belt", "retractor": "belt",
            "section_length": "belt", "section_energy": "belt",
            **{f"airbag_{i}": "airbag" for i in range(4)}}


def _sketch(runs: Sequence[dict], region: str, chart: Chart) -> Optional[html.Div]:
    """An (i) with the chart's sketch, drawn from the reference run's model (or the
    first run with this chart). The marks get one colour, as the chart's colours are
    runs here; the airbags keep theirs, and are named in the drawing."""
    kind = SKETCHES.get(chart.key)
    if not kind:
        return None
    build = dict(sketches.BUILDERS, belt=rp._belt_sketch, spine=rp._spine_sketch,
                 knee=rp._knee_sketch)[kind]
    ordered = sorted(runs, key=lambda run: not run["reference"])
    for run in ordered:
        figure = (go.Figure() if chart.key == "hic_risk"
                  else _figure_of(run, region, chart))
        if chart.key != "hic_risk" and not _lines(figure):
            continue
        try:
            figure = json.loads(figure.to_json())
            # the airbags keep their own colours: each has its own panel here
            drawn = build(run["store"], figure if kind == "airbag"
                          else sketches.neutral_figure(figure))
        except (OSError, ValueError, KeyError, TypeError):
            drawn = None
        if drawn is None:
            continue
        whose = "the reference" if run["reference"] else run["short"]
        tip = html.Div([drawn, html.Div(f"Drawn from the model of {whose}. In the chart "
                                        "the colours mark the runs.",
                                        className="small text-muted mt-1")])
        key = re.sub(r"[^A-Za-z0-9_]+", "-", f"{region}-{chart.key}")
        return html.Div(rp._info(tip, f"compare-sketch-{key}", wide=True),
                        style={"position": "absolute", "top": "10px", "left": "-6px",
                               "zIndex": 5})
    return None


# --- analysis from the picker -----------------------------------------------------------
def _analyse_in_study(folder: str):
    """Analyse the HIVE simulation folder that ``folder`` (its data/processed) belongs to."""
    from core.project.layout import StudyLayout
    from GUI.layout.pages.project_page import analyse_simulation

    sim_root = Path(folder).parent.parent
    return analyse_simulation(StudyLayout(sim_root.parent), sim_root.name, reuse=True)


def _analyse_new():
    """The restraint input window (as on the main page); None when cancelled."""
    from restraint_system_analysis.pipeline import main as run_pipeline

    return run_pipeline()


# --- callbacks ------------------------------------------------------------------------
def _register_study_bar(app: Dash, prefix: str, store_id: str) -> None:
    """Choose the workspace, pick or create the study (shared with the workspace page)."""
    from core.project import workspace as hive_workspace
    from core.project.layout import create_study, list_studies
    from GUI.layout.pages.project_page import _workspace

    @app.callback(
        Output(f"{prefix}-no-workspace", "style"), Output(f"{prefix}-has-workspace", "style"),
        Output(f"{prefix}-study", "options"), Output(f"{prefix}-study", "value"),
        Output(f"{prefix}-workspace-path", "children"),
        Input(store_id, "data"), Input("url", "pathname"),
    )
    def show_bar(store, _path):
        space = _workspace(store)
        if space is None:
            return _NO_WORKSPACE_STYLE, dict(_BAR_ROW, display="none"), [], None, ""
        options = [{"label": s.name, "value": s.root.name} for s in list_studies(space)]
        value = (store or {}).get("study") or hive_workspace.last_study()
        if value not in [o["value"] for o in options]:
            value = None
        return (dict(_NO_WORKSPACE_STYLE, display="none"), _BAR_ROW, options, value,
                html.Span(f"in {space}", title=str(space)))

    @app.callback(
        Output(store_id, "data", allow_duplicate=True),
        Output(f"{prefix}-study-message", "children"),
        Input(f"{prefix}-study", "value"), Input(f"{prefix}-create-study", "n_clicks"),
        Input(f"{prefix}-pick-workspace", "n_clicks"),
        Input(f"{prefix}-change-workspace", "n_clicks"),
        State(f"{prefix}-new-study", "value"), State(store_id, "data"),
        prevent_initial_call=True,
    )
    def change_study(value, _create, _pick, _change, new_name, store):
        store = dict(store or {})
        trigger = ctx.triggered_id
        if trigger in (f"{prefix}-pick-workspace", f"{prefix}-change-workspace"):
            if not ctx.triggered[0]["value"]:
                raise PreventUpdate
            from core.project.pickers import pick_folder

            current = _workspace(store)
            folder = pick_folder("HIVE workspace (folder for all studies)",
                                 str(current) if current else None)
            if not folder:
                raise PreventUpdate
            hive_workspace.save_settings(workspace=str(Path(folder)))
            store.update(workspace=str(Path(folder)), study=None, rev=time.time())
            return store, None
        if trigger == f"{prefix}-create-study":
            space = _workspace(store)
            if space is None or not (new_name or "").strip():
                return no_update, html.Span("Type a name for the new study first.",
                                            className="text-danger")
            try:
                value = create_study(space, new_name).root.name
            except (OSError, ValueError) as error:
                return no_update, html.Span(str(error), className="text-danger")
        if not value or value == store.get("study"):
            raise PreventUpdate
        hive_workspace.save_settings(last_study=value)
        store.update(study=value, rev=time.time())
        return store, None


def register_callbacks(app: Dash) -> None:
    # highlight and hide simulations, and the styles of the table
    script = Path(__file__).with_name("compare_highlight.js").read_text(encoding="utf-8")
    app.index_string = app.index_string.replace(
        "</head>", f"<script>{script}</script></head>")

    from GUI.layout.pages.project_page import PROJECT_STORE_ID

    _register_study_bar(app, PAGE, PROJECT_STORE_ID)

    @app.callback(
        Output(f"{PAGE}-sims", "options"), Output(f"{PAGE}-sims", "value"),
        Output(f"{PAGE}-message", "children"),
        Input("url", "pathname"), Input(PROJECT_STORE_ID, "data"),
        State(COMPARE_STORE_ID, "data"),
    )
    def fill_picker(path, project_store, store):
        """The simulations of the study; the chosen ones stay, also from another study."""
        if path != COMPARE_PAGE_PATH:
            raise PreventUpdate
        sims = [f for f in _wanted(store) if Path(f).is_dir()]
        options = _options(project_store, sims)
        return options, sims, _empty_message(options)

    @app.callback(
        Output(COMPARE_STORE_ID, "data"),
        Output(f"{PAGE}-sims", "value", allow_duplicate=True),
        Output(f"{PAGE}-message", "children", allow_duplicate=True),
        Input(f"{PAGE}-sims", "value"),
        Input({"type": "compare-ref", "sim": ALL}, "n_clicks"),
        Input({"type": "compare-shift", "sim": ALL}, "value"),
        State({"type": "compare-shift", "sim": ALL}, "id"),
        State(COMPARE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def choose(sims, _ref, shifts, shift_ids, store):
        trigger = ctx.triggered_id
        if sims is None:
            raise PreventUpdate
        if isinstance(trigger, dict) and trigger["type"] == "compare-ref":
            if not ctx.triggered[0]["value"]:
                raise PreventUpdate
            return _updated_store(store, sims, trigger["sim"]), no_update, no_update
        if isinstance(trigger, dict):
            new = _updated_store(store, sims)
            new["shifts"] = {i["sim"]: max(-SHIFT_RANGE_MS, min(SHIFT_RANGE_MS, value))
                             for i, value in zip(shift_ids, shifts) if value}
            if new["shifts"] == ((store or {}).get("shifts") or {}):
                raise PreventUpdate
            return new, no_update, no_update
        if len(sims) > MAX_SIMS:
            return (no_update, sims[:MAX_SIMS],
                    html.Span(f"At most {MAX_SIMS} simulations can be compared. Remove one "
                              "to add another.", style={"color": style.WARNING}))
        new = _updated_store(store, sims)
        if new == store:
            raise PreventUpdate
        return new, no_update, None if sims else no_update

    @app.callback(
        Output("compare-table", "children"), Output(f"{PAGE}-notes", "children"),
        Output("compare-shifts", "children"), Output("compare-shift-box", "style"),
        Output("compare-drawn", "data"),
        Input(COMPARE_STORE_ID, "data"), Input("compare-analysed", "data"),
    )
    def show_table(store, _analysed):
        runs = _runs(store)
        ready = {run["folder"] for run in runs}
        notes = _waiting_notes([f for f in _wanted(store) if f not in ready])
        hidden = {"display": "none"}
        if not runs:
            return None, notes, None, hidden, time.time()
        if len(runs) == 1:
            notes.append(html.Div("Add another simulation to compare."))
        shifts = [dbc.InputGroup([
            dbc.InputGroupText([html.Span(className="cmp-swatch",
                                          style={"background": run["color"]}), run["short"]]),
            dbc.Input(id={"type": "compare-shift", "sim": run["folder"]}, type="number",
                      value=run["shift"], step=1, min=-SHIFT_RANGE_MS, max=SHIFT_RANGE_MS,
                      debounce=True, style={"width": "80px"}),
            dbc.InputGroupText("ms"),
        ], size="sm", style={"width": "auto"}) for run in runs]
        return (_table(runs), notes + [_sampling_note(runs)], shifts,
                {} if len(runs) > 1 else hidden, time.time())

    @app.callback(Output("compare-shift-collapse", "is_open"),
                  Input("compare-shift-toggle", "n_clicks"),
                  State("compare-shift-collapse", "is_open"), prevent_initial_call=True)
    def toggle_shift(_clicks, is_open):
        return not is_open

    # Changing the page is done in the browser, so it is immediate; only the chart
    # comes from the server.
    app.clientside_callback(
        """function (_regions, _charts, view) {
            var t = window.dash_clientside.callback_context.triggered[0];
            if (!t || !t.value) { return window.dash_clientside.no_update; }
            var id = JSON.parse(t.prop_id.slice(0, t.prop_id.lastIndexOf(".")));
            view = {region: (view || {}).region,
                    charts: Object.assign({}, (view || {}).charts)};
            if (id.type === "compare-chart") { view.charts[id.region] = id.chart; }
            else { view.region = id.region; }
            return view;
        }""",
        Output("compare-view", "data"),
        Input({"type": "compare-region", "region": ALL, "from": ALL}, "n_clicks"),
        Input({"type": "compare-chart", "region": ALL, "chart": ALL}, "n_clicks"),
        State("compare-view", "data"), prevent_initial_call=True)
    app.clientside_callback(
        """function (view) {
            return view && view.region ? "cmp-open-" + view.region.replace(/\\W+/g, "-") : "";
        }""",
        Output("compare-root", "className"), Input("compare-view", "data"))

    @app.callback(
        Output({"type": "compare-charts", "region": ALL}, "children"),
        Input("compare-view", "data"), Input("compare-drawn", "data"),
        State({"type": "compare-charts", "region": ALL}, "id"),
        State(COMPARE_STORE_ID, "data"),
    )
    def show_charts(view, _drawn, ids, store):
        """Only the open page has charts."""
        if not store or not ids or None in ids:   # the table was just cleared
            raise PreventUpdate
        view = view or {}
        region = view.get("region")
        if region not in [i["region"] for i in ids]:
            return [None] * len(ids)
        content = _region_charts(_runs(store), region, (view.get("charts") or {}).get(region))
        return [content if i["region"] == region else None for i in ids]

    @app.callback(
        Output({"type": "compare-mini", "region": MATCH}, "children"),
        Input({"type": "compare-mini", "region": MATCH}, "id"),
        Input("compare-drawn", "data"),
        State(COMPARE_STORE_ID, "data"),
    )
    def show_mini(own, _drawn, store):
        """The small curves come after the rest of the overview."""
        if not own or not store:   # the table was just cleared
            raise PreventUpdate
        return _mini_curve(_runs(store), own["region"])

    @app.callback(
        Output(f"{PAGE}-sims", "options", allow_duplicate=True),
        Output(f"{PAGE}-sims", "value", allow_duplicate=True),
        Output(f"{PAGE}-message", "children", allow_duplicate=True),
        Output("compare-analysed", "data"),
        Input({"type": "compare-analyse", "sim": ALL}, "n_clicks"),
        Input(f"{PAGE}-new", "n_clicks"),
        State(f"{PAGE}-sims", "value"), State(PROJECT_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def analyse(_now, _new, sims, project_store):
        if not ctx.triggered or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        try:
            results = (_analyse_new() if ctx.triggered_id == f"{PAGE}-new"
                       else _analyse_in_study(ctx.triggered_id["sim"]))
        except Exception as error:  # show any backend failure next to the picker
            return no_update, no_update, dbc.Alert(
                f"Analysis failed: {type(error).__name__}: {error}", color="danger",
                className="py-2 mb-0"), no_update
        if results is None:
            raise PreventUpdate
        sims = list(dict.fromkeys((sims or []) + [str(results.output_dir)]))
        return _options(project_store, sims), sims, None, time.time()


def _empty_message(options: List[dict]):
    if options:
        return None
    return html.Div("No simulation in this study yet: choose another study above, or "
                    "use '+ Analyse a new run…'.", className="text-muted")
