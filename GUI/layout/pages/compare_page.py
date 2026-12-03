"""Compare two simulations, A and B (``/compare``; opened from the HIVE workspace page).

The numbers come from ``restraint_system_analysis.compare``. The charts reuse the
restraint page's figure helpers, drawn for A and B on the same axes (A solid,
B dashed).

A simulation is picked from the open HIVE study. A run without results can be
analysed from the picker: either a simulation of the study ("Analyse now") or a
new run folder ("Analyse a new run…", the same input window as on the main page).
"""

import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update, register_page
from dash.exceptions import PreventUpdate

from GUI.layout.pages import restraint_page as rp
from GUI.layout.pages import restraint_style as style
from restraint_system_analysis import compare as cmp
from restraint_system_analysis import sampling

COMPARE_PAGE_PATH = "/compare"
COMPARE_STORE_ID = "compare-store"
PAGE = "compare"  # id prefix of the two pickers
A_COLOR, B_COLOR = style.colorway()[0], style.WARNING
A_SHADES = (A_COLOR, "#5b9bd5", "#0b2e59", "#9cc3ee")
B_SHADES = (B_COLOR, "#f2a65a", "#8a4b00", "#f8cf9c")
SIDES = (("A", A_COLOR, "solid lines in the charts"),
         ("B", B_COLOR, "dashed lines in the charts"))
VERDICT_LOOK = {  # text, colour, symbol
    cmp.BETTER: ("better", style.SUCCESS, "▼"),
    cmp.WORSE: ("worse", style.DANGER, "▲"),
    cmp.SIMILAR: ("similar", style.NEUTRAL, "="),
    "mixed": ("mixed", style.WARNING, "▲▼"),
    cmp.NOT_COMPARABLE: ("not comparable", "#9aa5ae", "–"),
    cmp.INFO: ("for information", "#9aa5ae", "i"),
}
OVERVIEW = "overview"
TABS = ((OVERVIEW, "All values"), (cmp.HEAD, "Head"), (cmp.NECK, "Neck"),
        (cmp.THORAX, "Chest"), (cmp.LOWER, "Lower body"), (cmp.SPINE, "Spine"),
        (cmp.BELT, "Seatbelt"), (cmp.AIRBAG, "Airbags"),
        (cmp.QUALITY, "Simulation quality"), ("motion", "Occupant motion"))
SIMILAR_HELP = (
    f"Changes smaller than {100 * cmp.SIMILAR_RELATIVE:.0f} % (or, for risks, smaller "
    f"than {cmp.SIMILAR_RISK_POINTS:g} percentage points) count as similar. This band "
    "is a display choice of HIVE, not an injury threshold. For injury values and "
    "risks lower is better; belt values describe the restraint, so they get no verdict.")
_CARD = {"borderRadius": "10px"}
# flex set here, not with Bootstrap's d-flex: that class would beat display: none
_BAR_ROW = {"display": "flex", "flexWrap": "wrap", "alignItems": "center"}
_NO_WORKSPACE_STYLE = dict(_CARD, **_BAR_ROW, justifyContent="space-between",
                           background="#eef5fb", border="1px dashed #0173b2")


# --- pickers (page and main-page card) ---------------------------------------------
def _picker(prefix: str, side: str, color: str, hint: str) -> dbc.Card:
    key = side.lower()
    return dbc.Card(dbc.CardBody([
        html.Div([
            html.Span(side, style={
                "background": color, "color": "white", "borderRadius": "50%",
                "width": "1.9rem", "height": "1.9rem", "display": "inline-flex",
                "alignItems": "center", "justifyContent": "center", "fontWeight": 700}),
            html.Span(hint, className="small text-muted ms-2"),
        ], className="d-flex align-items-center mb-2"),
        dcc.Dropdown(id=f"{prefix}-{key}", clearable=False,
                     placeholder=f"Choose simulation {side}", optionHeight=44),
        html.Div(id=f"{prefix}-{key}-info", className="small mt-2",
                 style={"minHeight": "1.4rem"}),
        html.Div([
            dbc.Button("Analyse now", id=f"{prefix}-analyse-{key}", color="primary",
                       size="sm", className="me-2", style={"display": "none"}),
            dbc.Button("+ Analyse a new run…", id=f"{prefix}-new-{key}", color="link",
                       size="sm", className="px-0"),
        ], className="d-flex align-items-center mt-1"),
    ]), className="h-100 shadow-sm",
        style=dict(_CARD, borderTop=f"4px solid {color}"))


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


def _pickers(prefix: str, swap: bool) -> dbc.Row:
    middle = (dbc.Col(dbc.Button("⇄", id=f"{prefix}-swap", color="light",
                                 title="Swap A and B", className="rounded-circle border",
                                 style={"width": "2.6rem", "height": "2.6rem"}),
                      xs=12, md="auto", className="d-flex align-items-center "
                                                   "justify-content-center")
              if swap else None)
    cols = [dbc.Col(_picker(prefix, *SIDES[0]), xs=12, md=True), middle,
            dbc.Col(_picker(prefix, *SIDES[1]), xs=12, md=True)]
    return dbc.Row([c for c in cols if c is not None], className="g-2 align-items-stretch")


SHIFT_RANGE_MS = 500
SHIFT_HELP = ("Moves a run's curves along the time axis, e.g. +150 ms when the other run "
              "settles the occupant for 150 ms before the crash starts. Only the charts "
              "move: peak values, verdicts and the table do not depend on time. "
              "The occupant motion views are not moved.")


def _shift_slider(side: str, color: str) -> dbc.Row:
    key = side.lower()
    marks = {t: str(t) for t in range(-SHIFT_RANGE_MS, SHIFT_RANGE_MS + 1, 100)}
    return dbc.Row([
        dbc.Col(html.Span(f"Move {side} by", className="fw-bold small",
                          style={"color": color}), width="auto",
                style={"minWidth": "90px"}),
        dbc.Col(dcc.Slider(id=f"compare-shift-{key}", min=-SHIFT_RANGE_MS,
                           max=SHIFT_RANGE_MS, step=5, value=0, marks=marks,
                           updatemode="mouseup"),
                style={"minWidth": "200px"}),
        dbc.Col(dbc.InputGroup([
            dbc.Input(id=f"compare-shift-{key}-ms", type="number", value=0, step=1,
                      min=-SHIFT_RANGE_MS, max=SHIFT_RANGE_MS, debounce=True,
                      style={"width": "80px"}),
            dbc.InputGroupText("ms")], size="sm"), width="auto"),
    ], className="align-items-center g-2 mb-1")


def _shift_controls() -> html.Div:
    """Folded away under one link: most comparisons need no time shift."""
    return html.Div([
        dbc.Button(["Align the runs in time… ", rp._info(SHIFT_HELP, "compare-info-shift")],
                   id="compare-shift-toggle", color="link", size="sm",
                   className="p-0 small"),
        dbc.Collapse(dbc.Card(dbc.CardBody([
            _shift_slider("A", A_COLOR),
            _shift_slider("B", B_COLOR),
        ], className="py-2"), className="mt-1"), id="compare-shift-collapse", is_open=False),
    ], className="mt-2")


layout = html.Div([
    html.Div([
        html.H2("Compare simulations", className="mb-1"),
        html.P(["B is compared with A. ",
                html.Span("▼ green", style={"color": style.SUCCESS, "fontWeight": 600}),
                " means B is better (lower injury value), ",
                html.Span("▲ red", style={"color": style.DANGER, "fontWeight": 600}),
                " means B is worse.", rp._info(SIMILAR_HELP, "compare-info-page")],
               className="text-muted mb-3"),
    ]),
    _study_bar(PAGE),
    _pickers(PAGE, swap=True),
    html.Div(id=f"{PAGE}-message", className="small mt-2"),
    dcc.Loading(html.Div([
        html.Div(id="compare-verdict", className="mt-3"),
        html.Div([
            dbc.Tabs([dbc.Tab(label=label, tab_id=key) for key, label in TABS],
                     id="compare-tab", active_tab=OVERVIEW, className="mt-4"),
            _shift_controls(),
            html.Div(id="compare-tab-content", className="pt-3"),
        ], id="compare-details", style={"display": "none"}),
    ]), type="default"),
])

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
    options = []
    for sim in sims:
        done = _has_results(sim.processed)
        options.append({"label": sim.name if done else f"{sim.name}  (not analysed yet)",
                        "value": str(sim.processed)})
    known = {o["value"] for o in options}
    for folder in extra:  # e.g. a run analysed into another study
        if folder and folder not in known:
            options.append({"label": _name(folder), "value": folder})
            known.add(folder)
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
    return {"name": _name(folder), "store": store, "status": status,
            "values": cmp.values_of(status),
            "chart_values": sampling.drop_invalid(cmp.values_of(status), status),
            "invalid": sampling.invalid_keys(status, short=True),
            "problems": sampling.problems(status)}


def _info_line(prefix: str, side: str, folder: Optional[str]) -> Tuple[list, dict]:
    """Small text under a picker and the style of its 'Analyse now' button."""
    hidden, shown = {"display": "none"}, {}
    if not folder:
        return [], hidden
    if not _has_results(Path(folder)):
        return [html.Span("Not analysed yet. ", className="fw-semibold"),
                "Analyse it to compare (takes a few minutes)."], shown
    data = _side(folder)
    if data is None:
        return [html.Span("The stored results could not be read.", className="text-danger")], shown
    from restraint_system_analysis.hbm import CRITERIA_CSV

    stamp = Path(folder) / CRITERIA_CSV  # the status file is updated later on
    if not stamp.is_file():
        stamp = Path(folder) / "restraint_hbm_status.json"
    when = time.strftime("%d %b %Y, %H:%M", time.localtime(stamp.stat().st_mtime))
    parts: list = [f"Analysed {when}",
                   rp._info(f"Run folder: {data['status'].get('simulation_dir', '?')}",
                            f"{prefix}-{side}-folder-info")]
    if data["problems"]:
        names = ", ".join(dict.fromkeys(p.check.name for p in data["problems"]))
        parts += [html.Span(" · ", className="text-muted"),
                  html.Span("⚠ some values not valid", style={"color": style.WARNING}),
                  rp._info([html.B(names), html.Br(),
                            sampling.status_rows(data["status"])[0]["missing_reason"]],
                           f"{prefix}-{side}-sampling-info")]
    else:
        parts += [html.Span(" · ", className="text-muted"),
                  html.Span("✓ data checks passed", style={"color": style.SUCCESS})]
    return parts, hidden


# --- verdict ---------------------------------------------------------------------------
def _headline(rows: Sequence[cmp.Row], verdict: Optional[str] = None) -> Optional[cmp.Row]:
    """The row behind a region's verdict: of the rows with that verdict (for
    "mixed": the worse ones), the one that changed most; else the first row
    that has a value on both sides."""
    wanted = cmp.WORSE if verdict == "mixed" else verdict
    deciding = [r for r in rows if r.verdict == wanted and r.change is not None]
    if deciding:
        return max(deciding, key=lambda r: abs(r.relative) if r.relative is not None
                   else abs(r.change) / 100.0)
    for row in rows:
        if row.a is not None and row.b is not None and row.verdict != cmp.NOT_COMPARABLE:
            return row
    return None


def _tile(region: str, verdict: str, rows: Sequence[cmp.Row]) -> dbc.Col:
    text, color, symbol = VERDICT_LOOK.get(verdict, VERDICT_LOOK[cmp.NOT_COMPARABLE])
    head = _headline(rows, verdict)
    detail = ([html.Div(head.item.label, className="text-muted text-truncate",
                        title=head.item.label),
               html.Div([html.Span(cmp.format_value(head.a, head.item),
                                   style={"color": A_COLOR}),
                         html.Span(" → ", className="text-muted"),
                         html.Span(cmp.format_value(head.b, head.item),
                                   style={"color": B_COLOR})],
                        style={"fontFamily": style.NUMERIC_FONT})]
              if head else [html.Div("no value to compare", className="text-muted")])
    return dbc.Col(html.Div([
        html.Div(region, className="small text-uppercase fw-semibold text-muted",
                 style={"letterSpacing": "0.04em"}),
        html.Div([html.Span(symbol, className="me-2"), text],
                 style={"color": color, "fontWeight": 700, "fontSize": "1.15rem"}),
        html.Div(detail, className="small mt-1"),
    ], id={"type": "compare-tile", "region": region}, n_clicks=0,
        title=f"Show the {region.lower()} values and charts",
        className="h-100 p-2 border bg-body shadow-sm",
        style=dict(_CARD, cursor="pointer", borderLeft=f"4px solid {color}")),
        xs=6, md=4, xl=True)   # wide screens: all regions in one row


def _verdict(rows: Sequence[cmp.Row], a: dict, b: dict) -> html.Div:
    verdicts = cmp.region_verdicts(rows)
    tiles = [_tile(region, verdicts[region], [r for r in rows if r.item.region == region])
             for region in cmp.REGIONS if region in verdicts]
    return html.Div([
        html.H4(cmp.summary_sentence(verdicts), className="mb-2"),
        _sampling_note(a, b),
        dbc.Row(tiles, className="g-2"),
    ])


def _sampling_note(a: dict, b: dict) -> Optional[html.Div]:
    """One line on values left out because a run saved its data too rarely."""
    sides = [(side, data) for side, data in (("A", a), ("B", b)) if data["problems"]]
    if not sides:
        return None
    detail = []
    for side, data in sides:
        names = ", ".join(dict.fromkeys(p.check.name for p in data["problems"]))
        detail += [html.B(f"{side}: "), names, html.Br()]
    detail.append("A filter of class CFC n needs a sample every 1/(10 n) s, e.g. every "
                  "0.1 ms for HIC (CFC 1000), per SAE J211-1 sec. 9.2.")
    who = " and ".join(side for side, _d in sides)
    return html.Div([
        html.Span("⚠ ", style={"color": style.WARNING}),
        f"Some values of {who} are not compared: that simulation saved its data too "
        "rarely for them.", rp._info(detail, "compare-sampling-info", placement="bottom"),
    ], className="small mb-2")


# --- table -------------------------------------------------------------------------
def _verdict_text(row: cmp.Row) -> html.Span:
    text, color, symbol = VERDICT_LOOK.get(row.verdict, VERDICT_LOOK[cmp.NOT_COMPARABLE])
    if row.verdict == cmp.INFO:
        return html.Span()
    return html.Span(f"{symbol} {text}", style={"color": color, "fontWeight": 600,
                                                "whiteSpace": "nowrap"})


def _table(rows: Sequence[cmp.Row], a_name: str, b_name: str,
           regions: Sequence[str]) -> html.Div:
    def dot(side: str, color: str, name: str) -> html.Th:
        return html.Th([html.Span("●", style={"color": color}), f" {side}"],
                       title=name, className="text-end")

    body = []
    for region in regions:
        region_rows = [r for r in rows if r.item.region == region]
        if not region_rows:
            continue
        if len(regions) > 1:
            body.append(html.Tr(html.Td(region, colSpan=5, className="fw-semibold pt-3",
                                        style={"borderBottom": "2px solid #dee2e6"})))
        for row in region_rows:
            label = [row.item.label]
            if row.note:
                label.append(rp._info(row.note, f"compare-note-{row.item.key}"))
            muted = row.verdict == cmp.NOT_COMPARABLE
            body.append(html.Tr([
                html.Td(label),
                html.Td(cmp.format_value(row.a, row.item), className="text-end",
                        style={"color": A_COLOR, "opacity": 0.55 if muted else 1,
                               "fontFamily": style.NUMERIC_FONT}),
                html.Td(cmp.format_value(row.b, row.item), className="text-end",
                        style={"color": B_COLOR, "opacity": 0.55 if muted else 1,
                               "fontFamily": style.NUMERIC_FONT}),
                html.Td(cmp.format_change(row), className="text-end text-muted",
                        style={"fontFamily": style.NUMERIC_FONT}),
                html.Td(_verdict_text(row)),
            ]))
    head = html.Thead(html.Tr([html.Th(""), dot("A", A_COLOR, a_name),
                               dot("B", B_COLOR, b_name),
                               html.Th("B − A", className="text-end"), html.Th("")]))
    return html.Div(dbc.Table([head, html.Tbody(body)], size="sm", borderless=True,
                              hover=True, className="mb-0 align-middle",
                              style={"fontSize": "0.92rem"}),
                    className="border rounded-3 px-2 py-1 mb-3",
                    style={"overflowX": "auto"})


# --- charts -----------------------------------------------------------------------
def _shifted(x, shift: float):
    """``x`` moved by ``shift`` (numbers only; anything else is left as is)."""
    if not shift or x is None:
        return x
    try:
        return [value + shift for value in x]
    except TypeError:
        return x


def overlay(figure_a: go.Figure, figure_b: go.Figure,
            shift_a: float = 0.0, shift_b: float = 0.0) -> go.Figure:
    """One chart with A's traces solid and B's dashed, matched colours.

    Limit lines and annotations are taken from A's figure only."""
    # A always in blues, B always in oranges (B also dashed); with several lines
    # per run, the shade tells them apart
    out = go.Figure(layout=figure_a.layout)
    if shift_a:  # limit lines / markers drawn on A's time axis move with A
        for shape in out.layout.shapes or ():
            if shape.xref in (None, "x") and shape.x0 is not None:
                shape.update(x0=shape.x0 + shift_a, x1=shape.x1 + shift_a)
    shifts = {"A": shift_a, "B": shift_b}
    for side, figure, dash in (("A", figure_a, None), ("B", figure_b, "dash")):
        shades = A_SHADES if side == "A" else B_SHADES
        for index, trace in enumerate(figure.data):
            trace = go.Figure(trace).data[0]  # copy
            trace.x = _shifted(trace.x, shifts[side])
            color = shades[index % len(shades)]
            trace.update(name=f"{side} · {trace.name or ''}".strip(" ·"),
                         legendgroup=side,
                         line=dict(color=color, dash=dash,
                                   width=2 if side == "A" else 2.5))
            out.add_trace(trace)
    if not figure_a.data and figure_b.data:
        out.layout.annotations = ()
    return out


def overlay_panels(figure_a: go.Figure, figure_b: go.Figure, shift_a: float = 0.0,
                   shift_b: float = 0.0, columns: int = 3) -> go.Figure:
    """Small multiples for charts with many lines: one panel per line name, A
    solid (blue) and B dashed (orange) in it, shared time axis. Fourteen lines
    in one chart (seven per run) cannot be told apart; seven panels can."""
    from plotly.subplots import make_subplots

    def by_name(figure):
        # the name without the numbers some charts add to it ("label · 514 mm at start")
        return {(t.meta if isinstance(t.meta, str) and t.meta else t.name): t
                for t in figure.data if t.name}

    lines_a, lines_b = by_name(figure_a), by_name(figure_b)
    names = list(lines_a) + [n for n in lines_b if n not in lines_a]
    if not names:
        return overlay(figure_a, figure_b, shift_a, shift_b)
    rows = (len(names) + columns - 1) // columns
    out = make_subplots(rows=rows, cols=columns, shared_xaxes=True,
                        subplot_titles=names, vertical_spacing=0.12 / max(rows - 1, 1) + 0.04,
                        horizontal_spacing=0.06)
    for index, name in enumerate(names):
        row, col = index // columns + 1, index % columns + 1
        for side, lines, color, dash, shift in (("A", lines_a, A_COLOR, None, shift_a),
                                                ("B", lines_b, B_COLOR, "dash", shift_b)):
            trace = lines.get(name)
            if trace is None:
                continue
            out.add_trace(go.Scattergl(
                x=_shifted(trace.x, shift), y=trace.y, mode="lines", name=side,
                legendgroup=side, showlegend=index == 0,
                line=dict(color=color, dash=dash, width=2 if side == "A" else 2.5),
                hovertemplate=f"{side} · %{{y:.3g}}<extra>{name}</extra>"), row=row, col=col)
    for annotation in out.layout.annotations:      # the panel titles
        annotation.font = dict(size=11)
    title = figure_a.layout.title.text or figure_b.layout.title.text
    y_title = figure_a.layout.yaxis.title.text or figure_b.layout.yaxis.title.text
    x_title = figure_a.layout.xaxis.title.text or figure_b.layout.xaxis.title.text or "time [ms]"
    out.update_layout(title=title, height=(230 if columns <= 3 else 190) * rows + 140,
                      **rp.GRAPH_LAYOUT)
    for row in range(1, rows + 1):
        out.update_yaxes(title_text=y_title, row=row, col=1)
    out.update_xaxes(title_text=x_title, row=rows)
    return out


def _hic_compare(values_a: Dict[str, float], values_b: Dict[str, float]) -> go.Figure:
    hics = [rp._get(v, "HIC15") for v in (values_a, values_b)]
    figure = rp._hic_risk_figure(max([h for h in hics if h] or [0]) or None)
    # keep the curves and the limit zones, replace "this crash" by A and B
    figure.data = [t for t in figure.data if t.mode == "lines"]
    for trace, dash in zip(figure.data, ("dot", "solid")):  # grey: blue/orange are A/B
        trace.line.color, trace.line.dash = style.NEUTRAL, dash
    figure.layout.shapes = [s for s in figure.layout.shapes
                            if not (s.type == "line" and s.line.color == style.NEUTRAL)]
    figure.layout.annotations = [a for a in figure.layout.annotations
                                 if "this crash" not in str(a.text)]
    for side, hic, color, dash in (("A", hics[0], A_COLOR, "solid"),
                                   ("B", hics[1], B_COLOR, "dash")):
        if hic:
            figure.add_vline(x=hic, line_color=color, line_dash=dash, line_width=2,
                             annotation_text=f"{side}: HIC {hic:.0f}",
                             annotation_position="top left" if side == "A" else "top right")
    return figure


def _neck_figure(store_a: Optional[dict], store_b: Optional[dict],
                 shift_a: float = 0.0, shift_b: float = 0.0) -> go.Figure:
    from restraint_system_analysis.neck_loads import read_neck_load_series

    figure = go.Figure()
    for side, store, dash in (("A", store_a, None), ("B", store_b, "dash")):
        series = read_neck_load_series((store or {}).get("neck_loads_csv"))
        method = "measured" if "measured" in series else "calculated"
        data = series.get(method)
        if not data:
            continue
        time = _shifted(list(data["time"]), shift_a if side == "A" else shift_b)
        figure.add_trace(go.Scattergl(x=time, y=data["Fz"] * 1000.0, mode="lines",
                                      name=f"{side} · axial force [N] ({method})",
                                      line=dict(color=A_COLOR if side == "A" else B_COLOR,
                                                dash=dash)))
        figure.add_trace(go.Scattergl(x=time, y=data["My"], mode="lines", yaxis="y2",
                                      name=f"{side} · bending moment [Nm] ({method})",
                                      line=dict(color=style.NEUTRAL, dash=dash, width=1.5)))
    figure.update_layout(title="Upper-neck loads (tension +, flexion +)",
                         xaxis_title="time [ms]", yaxis_title="axial force [N]",
                         yaxis2=dict(title="moment [Nm]", overlaying="y", side="right"),
                         **rp.GRAPH_LAYOUT)
    if not figure.data:
        figure.add_annotation(text="No neck loads in either run", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _graph(figure: go.Figure, key: str) -> dcc.Graph:
    # a fixed height: a responsive chart without one can collapse (see rp._graph)
    return dcc.Graph(figure=figure, config=style.graph_config(f"hive_compare_{key}"),
                     style={"height": f"{figure.layout.height or 450}px"})


def _tab_content(tab: str, a: dict, b: dict, shift_a: float = 0.0,
                 shift_b: float = 0.0) -> List:
    sa, sb = a["store"], b["store"]
    va, vb = a["chart_values"], b["chart_values"]  # without values that are not valid
    pair = lambda make: overlay(make(sa), make(sb), shift_a, shift_b)  # noqa: E731
    panels = lambda make, columns=3: overlay_panels(  # noqa: E731
        make(sa), make(sb), shift_a, shift_b, columns)
    # charts against something else than time (pay-out): the time shift does not apply
    unshifted = lambda make: overlay(make(sa), make(sb))  # noqa: E731
    if tab == "head":
        return [
            _graph(_hic_compare(va, vb), "hic"),
            _graph(pair(lambda s: rp._time_figure(
                rp._signals(s, rp.HEAD, r"resultant_acceleration"),
                "Head acceleration", "acceleration")), "head_acc"),
            _graph(panels(lambda s: rp._time_figure(
                rp._signals(s, rp.HEAD, r"head_r[xyz]_velocity"),
                "Head rotation speed", "angular velocity")), "head_omega"),
        ]
    if tab == "neck":
        return [
            _graph(_neck_figure(sa, sb, shift_a, shift_b), "neck_loads"),
            _graph(pair(lambda s: rp._time_figure(
                rp._signals(s, rp.NECK, r"(^|_)NIC$"), "Neck Injury Criterion", "NIC")),
                "nic"),
        ]
    if tab == "chest":
        return [_graph(pair(lambda s: rp._deflection_figure(s, {})), "deflection")]
    if tab == "lower":
        return [
            _graph(pair(lambda s: rp._time_figure(rp._signals(s, rp.LOWER, r"pelvis"),
                                                  "Pelvis acceleration", "acceleration")),
                   "pelvis"),
            _graph(panels(rp._knee_time_figure, columns=4), "knee"),
        ]
    if tab == "spine":
        return [
            _graph(panels(lambda s: rp._time_figure(rp._signals(s, rp.LOWER, r"_axial$"),
                                                    "Thoracic spine disc forces", "force"),
                          columns=4), "spine"),
        ]
    if tab == "airbag":
        figures = [pair(lambda s, i=i: rp._airbag_figures(s)[i])
                   for i in range(len(rp.AIRBAG_CHARTS))]
        return [_graph(figure, f"airbag_{i}") for i, figure in enumerate(figures)]
    if tab == "belt":
        return [
            _graph(pair(lambda s: rp._retractor_figure(s, {})), "retractor"),
            _graph(panels(lambda s: rp._belt_force_figure(s, {})), "belt_force"),
            _graph(unshifted(lambda s: rp._limiter_curve_figure(
                s, rp._values(rp._load_status(s)))), "limiter_curve"),
            _graph(panels(lambda s: rp._belt_section_figures(
                s, rp._values(rp._load_status(s)))[0]), "section_length"),
            _graph(panels(lambda s: rp._belt_section_figures(
                s, rp._values(rp._load_status(s)))[1]), "section_energy"),
        ]
    if tab == "quality":
        return [
            _graph(panels(lambda s: rp._quality_figure(
                s, ("total_energy", "kinetic_energy", "internal_energy"),
                "Energy balance of the whole model", "energy [kJ]", scale=1e-3)), "energy"),
            _graph(pair(lambda s: rp._quality_figure(s, ("energy_ratio",), "Energy ratio",
                                                      "energy ratio [-]")), "ratio"),
        ]
    if tab == "motion":
        return [dbc.Row([
            dbc.Col([html.Div(f"A · {a['name']}", className="fw-bold",
                              style={"color": A_COLOR}),
                     _graph(rp._motion_figure(sa), "motion_a")], xs=12, lg=6),
            dbc.Col([html.Div(f"B · {b['name']}", className="fw-bold",
                              style={"color": B_COLOR}),
                     _graph(rp._motion_figure(sb), "motion_b")], xs=12, lg=6),
        ])]
    return []


def _has_lines(figure) -> bool:
    """A chart with at least one curve that has data (others are left out)."""
    for trace in getattr(figure, "data", ()) or ():
        if trace.x is not None and len(trace.x):
            return True
    return False


#: tab -> chart group of :func:`_tab_content`
_CHART_KEYS = {cmp.HEAD: "head", cmp.NECK: "neck", cmp.THORAX: "chest", cmp.LOWER: "lower",
               cmp.SPINE: "spine", cmp.BELT: "belt", cmp.AIRBAG: "airbag",
               cmp.QUALITY: "quality", "motion": "motion"}


def _tab(tab: str, a: dict, b: dict, rows: Sequence[cmp.Row],
         shift_a: float = 0.0, shift_b: float = 0.0) -> List:
    if tab == OVERVIEW:
        return [_table(rows, a["name"], b["name"], cmp.REGIONS)]
    content = []
    if tab in cmp.REGIONS and any(r.item.region == tab for r in rows):
        content.append(_table(rows, a["name"], b["name"], (tab,)))
    charts = [c for c in _tab_content(_CHART_KEYS.get(tab, ""), a, b, shift_a, shift_b)
              if not isinstance(c, dcc.Graph) or _has_lines(c.figure)]
    if not charts and tab != OVERVIEW and _CHART_KEYS.get(tab):
        content.append(html.Div("Neither run has time histories for this part.",
                                className="small text-muted"))
    if charts:
        moved = [f"{side} moved by {shift:+g} ms" for side, shift in
                 (("A", shift_a), ("B", shift_b)) if shift and tab != "motion"]
        content.append(html.Div([html.Span("●", style={"color": A_COLOR}), " A solid  ",
                                 html.Span("●", style={"color": B_COLOR}), " B dashed",
                                 ("  ·  " + ", ".join(moved)) if moved else ""],
                                className="small text-muted mb-1"))
    return content + charts


def _rows(a: dict, b: dict) -> List[cmp.Row]:
    return cmp.compare_values(a["values"], b["values"],
                              invalid_a=a["invalid"], invalid_b=b["invalid"])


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
def _register_picker(app: Dash, prefix: str, project_store_id: str) -> None:
    """Info line, 'Analyse now' and 'Analyse a new run…' of both pickers."""
    for key, other in (("a", "b"), ("b", "a")):
        @app.callback(
            Output(f"{prefix}-{key}-info", "children"),
            Output(f"{prefix}-analyse-{key}", "style"),
            Input(f"{prefix}-{key}", "value"),
        )
        def show_info(folder, _key=key):
            return _info_line(prefix, _key, folder)

        @app.callback(
            Output(f"{prefix}-a", "options", allow_duplicate=True),
            Output(f"{prefix}-b", "options", allow_duplicate=True),
            Output(f"{prefix}-{key}", "value", allow_duplicate=True),
            Output(f"{prefix}-message", "children", allow_duplicate=True),
            Input(f"{prefix}-analyse-{key}", "n_clicks"),
            Input(f"{prefix}-new-{key}", "n_clicks"),
            State(f"{prefix}-{key}", "value"), State(f"{prefix}-{other}", "value"),
            State(project_store_id, "data"),
            prevent_initial_call=True,
        )
        def analyse(_now, _new, folder, other_folder, project_store, _key=key):
            trigger = ctx.triggered_id
            if not ctx.triggered or not ctx.triggered[0]["value"]:
                raise PreventUpdate
            try:
                if trigger == f"{prefix}-analyse-{_key}":
                    if not folder:
                        raise PreventUpdate
                    results = _analyse_in_study(folder)
                else:
                    results = _analyse_new()
            except PreventUpdate:
                raise
            except Exception as error:  # show any backend failure next to the pickers
                return no_update, no_update, no_update, dbc.Alert(
                    f"Analysis failed: {type(error).__name__}: {error}", color="danger",
                    className="py-2 mb-0")
            if results is None:
                raise PreventUpdate
            new = str(results.output_dir)
            options = _options(project_store, [new, other_folder])
            return options, options, new, None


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
    @app.callback(Output("compare-shift-collapse", "is_open"),
                  Input("compare-shift-toggle", "n_clicks"),
                  State("compare-shift-collapse", "is_open"), prevent_initial_call=True)
    def toggle_shift(_clicks, is_open):
        return not is_open

    from GUI.layout.pages.project_page import PROJECT_STORE_ID

    _register_study_bar(app, PAGE, PROJECT_STORE_ID)
    _register_picker(app, PAGE, PROJECT_STORE_ID)

    # --- compare page ---
    @app.callback(
        Output(f"{PAGE}-a", "options"), Output(f"{PAGE}-b", "options"),
        Output(f"{PAGE}-a", "value"), Output(f"{PAGE}-b", "value"),
        Output(f"{PAGE}-message", "children"),
        Input("url", "pathname"), Input(f"{PAGE}-swap", "n_clicks"),
        Input(PROJECT_STORE_ID, "data"), State(COMPARE_STORE_ID, "data"),
        State(f"{PAGE}-a", "value"), State(f"{PAGE}-b", "value"),
    )
    def fill_pickers(path, _swap, project_store, wanted, value_a, value_b):
        if path != COMPARE_PAGE_PATH:
            raise PreventUpdate
        if ctx.triggered_id == f"{PAGE}-swap":
            return no_update, no_update, value_b, value_a, no_update
        wanted = {} if ctx.triggered_id == PROJECT_STORE_ID else (wanted or {})
        options = _options(project_store, [wanted.get("a"), wanted.get("b")])
        return (options, options) + _initial_pair(options, wanted) + (
            _empty_message(options),)

    @app.callback(
        Output("compare-verdict", "children"),
        Output(COMPARE_STORE_ID, "data"),
        Output("compare-details", "style"),
        Input(f"{PAGE}-a", "value"), Input(f"{PAGE}-b", "value"),
        Input(f"{PAGE}-a-info", "children"), Input(f"{PAGE}-b-info", "children"),
    )
    def show_comparison(folder_a, folder_b, _info_a, _info_b):
        hidden = {"display": "none"}
        if not folder_a or not folder_b:
            return None, no_update, hidden
        a, b = _side(folder_a), _side(folder_b)
        waiting = [side for side, data in (("A", a), ("B", b)) if data is None]
        if waiting:
            return (html.Div(f"Analyse {' and '.join(waiting)} first ('Analyse now' "
                             "above) to see the comparison.",
                             className="text-muted mt-2"),
                    {"a": folder_a, "b": folder_b}, hidden)
        same = (dbc.Alert("A and B are the same simulation.", color="info", className="py-2")
                if folder_a == folder_b else None)
        return [same, _verdict(_rows(a, b), a, b)], {"a": folder_a, "b": folder_b}, {}

    @app.callback(
        Output("compare-tab-content", "children"),
        Input("compare-tab", "active_tab"), Input(f"{PAGE}-a", "value"),
        Input(f"{PAGE}-b", "value"), Input("compare-verdict", "children"),
        Input("compare-shift-a", "value"), Input("compare-shift-b", "value"),
    )
    def show_tab(tab, folder_a, folder_b, _verdict_children, shift_a, shift_b):
        a, b = _side(folder_a), _side(folder_b)
        if a is None or b is None:
            return None
        return _tab(tab or OVERVIEW, a, b, _rows(a, b), shift_a or 0, shift_b or 0)

    for key in ("a", "b"):
        @app.callback(
            Output(f"compare-shift-{key}", "value", allow_duplicate=True),
            Output(f"compare-shift-{key}-ms", "value", allow_duplicate=True),
            Input(f"compare-shift-{key}", "value"),
            Input(f"compare-shift-{key}-ms", "value"),
            prevent_initial_call=True,
        )
        def sync_shift(slider, typed, _key=key):
            """Slider and number box always show the same shift."""
            value = typed if ctx.triggered_id == f"compare-shift-{_key}-ms" else slider
            if value is None:
                return no_update, no_update
            value = max(-SHIFT_RANGE_MS, min(SHIFT_RANGE_MS, float(value)))
            value = int(value) if value == int(value) else value
            return value, value

    @app.callback(
        Output("compare-tab", "active_tab"),
        Input({"type": "compare-tile", "region": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def open_region(clicks):
        if not ctx.triggered_id or not any(clicks or []):
            raise PreventUpdate
        return ctx.triggered_id["region"]


def _initial_pair(options: List[dict], wanted: dict) -> Tuple[Optional[str], Optional[str]]:
    """A and B to show first: the requested pair, else two analysed simulations."""
    analysed = [o["value"] for o in options if _has_results(Path(o["value"]))]
    a = wanted.get("a") or (analysed[0] if analysed else None)
    b = wanted.get("b") or next((v for v in analysed if v != a), None)
    return a, b


def _empty_message(options: List[dict]):
    if options:
        return None
    return html.Div("No simulation in this study yet: choose another study above, or "
                    "use '+ Analyse a new run…'.", className="text-muted")
