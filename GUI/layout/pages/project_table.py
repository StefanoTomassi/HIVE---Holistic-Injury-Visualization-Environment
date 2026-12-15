"""Table of simulations on the workspace page (``/project``).

One row per simulation with icon buttons, and a hidden detail row under it that a
click on the row opens: a few tiles that say what the run is (crash, restraint,
occupant, run). Paging, search and opening rows run in the browser
(``project_table.js``), so browsing never waits for the server.

Icons are drawn here (16 x 16 SVG strokes) and painted with a CSS mask in the
button's text colour: no icon font or internet connection needed.
"""

import json
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence
from urllib.parse import quote

import dash_bootstrap_components as dbc
from dash import html

#: Cached drop-down summary of runs analysed before HIVE stored their settings.
SUMMARY_CACHE = "run_summary.json"
PAGE_SIZES = (10, 20, 50)
#: Simulation folders start with the date they were added (core.project.layout);
#: the page shows the name without it, the folder keeps it for the Explorer.
_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})_(.+)$")


def display_name(folder_name: str):
    """``(name, date)`` of a simulation folder: ``2026-12-11_crash`` -> ``(crash, 2026-12-11)``."""
    match = _DATE_PREFIX.match(folder_name)
    return (match.group(2), match.group(1)) if match else (folder_name, "")

_ICONS: Dict[str, str] = {
    "eye": '<path d="M1 8C3 4.2 5.4 3 8 3s5 1.2 7 5c-2 3.8-4.4 5-7 5s-5-1.2-7-5z"/>'
           '<circle cx="8" cy="8" r="2.2"/>',
    "play": '<path d="M5 3l8 5-8 5z" fill="#000"/>',
    "restart": '<path d="M13 8a5 5 0 1 1-1.5-3.55"/><path d="M8.6 4.6h3.1V1.5"/>',
    "folder": '<path d="M1.5 3.5h4.3l1.5 2h7.2v7.5h-13z"/>',
    "database-x": '<ellipse cx="7" cy="3.5" rx="5" ry="1.8"/>'
                  '<path d="M2 3.5v8.3c0 1 2.2 1.8 5 1.8M12 3.5v4.3M2 7.7c0 1 2.2 1.8 5 1.8"/>'
                  '<path d="M10.5 10.5l4 4M14.5 10.5l-4 4"/>',
    "trash": '<path d="M2 4h12M6 4V2.5h4V4M3.5 4l1 10h7l1-10M6.5 6.5v5M9.5 6.5v5"/>',
    "chevron": '<path d="M6 3l5 5-5 5"/>',
}


def icon(name: str, size: str = "1rem") -> html.Span:
    """A drawn icon in the current text colour."""
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
           'stroke="#000" stroke-width="1.5" stroke-linecap="round" '
           f'stroke-linejoin="round">{_ICONS[name]}</svg>')
    url = f'url("data:image/svg+xml,{quote(svg)}")'
    return html.Span(className="hive-icon", style={
        "width": size, "height": size, "WebkitMaskImage": url, "maskImage": url})


def icon_button(name: str, button_id: dict, title: str, color: str = "secondary",
                disabled: bool = False, hidden: bool = False) -> dbc.Button:
    return dbc.Button(icon(name), id=button_id, title=title, color=color, outline=True,
                      size="sm", disabled=disabled, className="hive-icon-button",
                      style={"display": "none"} if hidden else None)


def pill(text: str, kind: str, title: Optional[str] = None) -> html.Span:
    """Status pill: kind is ok, warn, off or info."""
    return html.Span(text, className=f"hive-pill hive-pill-{kind}", title=title)


# --- drop-down summary -----------------------------------------------------------
def _occupant(sim, status: dict, hbm: dict) -> Optional[str]:
    """Human body model and its variant (variants named in the HBM dictionary)."""
    occupant = status.get("occupant") or {}
    model, file = occupant.get("model") or "", occupant.get("file") or ""
    if not file:
        from fnmatch import fnmatch
        pattern = str(hbm.get("hbm_main_file_glob", "")).lower()
        names = [Path(k).name for k in sim.read_info().get("environment_keys", {})]
        file = next((n for n in names if pattern and fnmatch(n.lower(), pattern)), "")
        model = model or (str(hbm.get("model", "")) if file else "")
    variant = next((v["label"] for v in hbm.get("occupant_variants", [])
                    if v.get("match") and v["match"].lower() in file.lower()), "")
    text = ", ".join(t for t in (model, variant) if t)
    return text or None


def _cached_summary(sim, cockpit: dict) -> Optional[List[dict]]:
    """Summary read from the copied keys, kept in ``run_summary.json`` of the
    simulation folder until the keys or the dictionary change."""
    from restraint_system_analysis import run_settings as rs

    main = sim.main_keyword
    if main is None or not main.is_file():
        return None
    files = rs.copied_keys(main, sim.env_keys)
    stamp = [[p.name, p.stat().st_size, int(p.stat().st_mtime)] for p in files]
    dictionary = (cockpit or {}).get("run_settings") or {}
    path = sim.root / SUMMARY_CACHE
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("stamp") == stamp and cached.get("dictionary") == dictionary:
            return cached["summary"]
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    summary = rs.summary(rs.quick_settings(main, sim.env_keys, cockpit), cockpit)
    try:
        path.write_text(json.dumps({"stamp": stamp, "dictionary": dictionary,
                                    "summary": summary}, indent=1), encoding="utf-8")
    except OSError:
        pass
    return summary


def summary_tiles(sim, status: Optional[dict] = None, cockpit: Optional[dict] = None,
                  hbm: Optional[dict] = None) -> List[dict]:
    """``[{"label", "value", "group"}]`` of the drop-down, in reading order."""
    from GUI.layout.pages.run_settings_view import meta_facts
    from restraint_system_analysis import run_settings as rs

    settings = rs.load_run_settings(sim.processed)
    tiles = rs.summary(settings, cockpit) if settings else _cached_summary(sim, cockpit) or []
    occupant = _occupant(sim, status or {}, hbm or {})
    if occupant:
        tiles.append({"label": "Human body model", "value": occupant, "group": "Occupant"})
    for f in meta_facts(sim.processed):
        if f["label"] in ("Termination", "Run time", "CPUs"):
            tiles.append({"label": f["label"], "value": f["value"], "group": rs.RUN})
    return [t for t in tiles if str(t.get("value", "")).strip()]


def detail(tiles: Sequence[dict]) -> html.Div:
    if not tiles:
        return html.Div("No settings could be read for this simulation. Press Analyse "
                        "to read them.", className="small text-muted")
    groups: Dict[str, list] = {}
    for tile in tiles:
        groups.setdefault(tile["group"], []).append(html.Div([
            html.Div(tile["label"], className="hive-tile-label"),
            html.Div(tile["value"], className="hive-tile-value", title=tile["value"]),
        ], className="hive-tile"))
    return html.Div([
        html.Div([html.Div([html.Div(group, className="hive-tile-group"),
                            html.Div(items, className="hive-tiles")])
                  for group, items in groups.items()], className="hive-groups"),
        html.Div("Every setting: open the results (eye) and the Simulation tab.",
                 className="small text-muted mt-2"),
    ])


# --- rows ------------------------------------------------------------------------
def _expand_cell(sim_name: str, cell: str, children, **kwargs) -> html.Td:
    return html.Td(children, id={"type": "project-expand", "sim": sim_name, "cell": cell},
                   className="hive-expand", **kwargs)


def run_rows(sim, picked: Sequence[str], status: dict, kept_cell, tiles: List[dict]) -> list:
    """The row of ``sim`` and its hidden detail row."""
    from restraint_system_analysis.kept_outputs import can_analyse, kept_folder
    from restraint_system_analysis.project_results import why_analyse

    name = sim.name
    shown, added = display_name(name)
    info = sim.read_info()
    has_results = bool(status)
    reason = why_analyse(sim)
    source_ok = can_analyse(sim)
    stamp = (sim.processed / "restraint_hbm_status.json")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp.stat().st_mtime)) \
        if has_results else ""
    if not has_results:
        state = pill("Not analysed", "off")
    elif reason:
        state = pill("Older analysis", "warn", title=reason)
    else:
        state = pill("Analysed", "ok")
    rerun_title = (reason or "Analyse") if source_ok else (
        "The binout files are neither in the simulation folder nor kept in the workspace")
    actions = html.Div([
        icon_button("eye", {"type": "project-show", "sim": name}, "Show results",
                    color="primary", disabled=not has_results),
        icon_button("restart" if has_results else "play", {"type": "project-rerun", "sim": name},
                    ("Analyse again: " if has_results else "") + rerun_title,
                    disabled=not source_ok, hidden=not reason),
        icon_button("folder", {"type": "project-open", "sim": name}, "Open the folder"),
        icon_button("database-x", {"type": "project-delete", "sim": name},
                    "Delete the outputs kept in the workspace", color="danger",
                    hidden=not kept_folder(sim).is_dir()),
        icon_button("trash", {"type": "project-remove", "sim": name},
                    "Delete this simulation's folder from the workspace", color="danger"),
    ], className="hive-actions")
    row = html.Tr(id={"type": "project-row", "sim": name}, className="hive-run", children=[
        html.Td(dbc.Checkbox(id={"type": "project-pick", "sim": name},
                             value=has_results and name in picked, disabled=not has_results),
                title="Tick the analysed simulations to compare", style={"width": "2.2em"}),
        _expand_cell(name, "name", html.Div([
            html.Span(icon("chevron", "0.8rem"), id={"type": "project-chevron", "sim": name},
                      className="hive-chevron"),
            html.Div([html.Div(shown, className="fw-semibold", title=f"Folder: {name}"),
                      html.Div(" · ".join(t for t in (
                          f"added {added}" if added else "",
                          Path(info.get("main_keyword", "?")).name) if t),
                          className="small text-muted")]),
        ], className="d-flex align-items-center gap-2")),
        _expand_cell(name, "analysis", [state, html.Div(when, className="small text-muted")]),
        _expand_cell(name, "outputs", kept_cell),
        html.Td(actions, className="text-end"),
    ])
    more = html.Tr(html.Td(detail(tiles), colSpan=5, className="hive-detail-cell"),
                   id={"type": "project-detail", "sim": name}, className="hive-detail",
                   style={"display": "none"})
    return [row, more]


def toolbar() -> dbc.Row:
    from dash import dcc

    return dbc.Row([
        dbc.Col(dbc.Input(id="project-search", type="search",
                          placeholder="Search simulations by name, e.g. crash dv50"), md=5),
        dbc.Col(html.Div([
            html.Span("Show", className="small"),
            dbc.Select(id="project-page-size", value=str(PAGE_SIZES[0]), size="sm",
                       options=[{"label": str(n), "value": str(n)} for n in PAGE_SIZES],
                       style={"width": "5em"}),
            html.Span("entries", className="small"),
        ], className="d-flex align-items-center gap-2"), width="auto"),
        dcc.Store(id="project-open-rows", data=[]),
    ], className="g-2 align-items-center mt-3")


def pager() -> html.Div:
    return html.Div([
        html.Span(id="project-showing", className="small text-muted"),
        dbc.Pagination(id="project-pager", max_value=1, active_page=1, size="sm",
                       previous_next=True, fully_expanded=False, className="mb-0"),
    ], id="project-pager-bar",
        className="d-flex justify-content-between align-items-center mt-2")
