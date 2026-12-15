"""What kind of simulation a run is: the "Simulation" tab of the restraint page and
the "Simulation" page of the compare table.

Everything shown comes from the stored ``restraint_run_settings.json`` (written by
``restraint_system_analysis.run_settings``) and ``simulation_meta.json`` (d3hsp);
nothing is typed in here.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import dash_bootstrap_components as dbc
from dash import html

from restraint_system_analysis import run_settings as rs

MUTED = "small text-muted"
NO_SETTINGS = ("This run was analysed before HIVE read the simulation settings. "
               "Press \"Analyse again\" to see them.")


def load(store: Optional[dict]) -> Optional[dict]:
    """Settings of the run in the results store, with the d3hsp facts added."""
    folder = Path((store or {}).get("output_dir") or ".")
    settings = rs.load_run_settings(folder)
    if settings is None:
        return None
    settings = dict(settings, facts=list(settings.get("facts", [])) + meta_facts(folder))
    return settings


def meta_facts(folder: Path) -> List[dict]:
    """LS-DYNA version, CPUs and run time from ``simulation_meta.json`` (d3hsp)."""
    try:
        runs = json.loads((folder / "simulation_meta.json").read_text(encoding="utf-8"))
        meta = list(runs.get("runs", {}).values())[-1]
    except (OSError, ValueError, IndexError, AttributeError):
        return []
    facts = []
    version = " ".join(str(meta[k]) for k in ("lsdyna_version", "lsdyna_revision")
                       if meta.get(k))
    for label, value, meaning in (
            ("LS-DYNA", version, "Solver version and revision."),
            ("Precision", meta.get("precision"), ""),
            ("CPUs", meta.get("n_cpu"), ""),
            ("Run time", _duration(meta.get("elapsed_seconds")), "Wall-clock time of the run."),
            ("Termination", meta.get("termination"), "How LS-DYNA ended."),
            ("Started", str(meta.get("start_time") or "").replace("T", " "), "")):
        if value:
            facts.append(dict(rs.fact(rs.RUN, label, str(value), meaning, "d3hsp"),
                              always_differs=label in ("Run time", "Started")))
    return facts


def _duration(seconds) -> str:
    if not seconds:
        return ""
    hours, rest = divmod(int(seconds), 3600)
    return f"{hours} h {rest // 60:02d} min"


# --- one run -------------------------------------------------------------------
def _fact_row(fact: dict) -> html.Tr:
    meaning = [html.Div(fact.get("meaning") or "", className="small")]
    if fact.get("source"):
        meaning.append(html.Div(f"from {fact['source']}", className=MUTED))
    return html.Tr([html.Td(fact["label"], style={"width": "28%"}),
                    html.Td(html.B(fact["value"]), style={"width": "24%"}),
                    html.Td(meaning)])


def _parameters_table(parameters: Sequence[dict]) -> dbc.Table:
    rows = []
    for row in parameters:
        value = row.get("value")
        rows.append(html.Tr([
            html.Td(html.Code(row["name"])),
            html.Td("-" if value is None else f"{value:.6g}"),
            html.Td(html.Code(row["expression"]) if row.get("expression") else ""),
            html.Td(row.get("comment") or "", className="small",
                    style={"whiteSpace": "pre-wrap"}),
            html.Td(row.get("file") or "", className=MUTED),
        ]))
    return dbc.Table([html.Thead(html.Tr([html.Th(t) for t in (
        "Parameter", "Value", "Expression", "Comment above it in the file", "File")])),
        html.Tbody(rows)], size="sm", bordered=True, hover=True, responsive=True)


def view(store: Optional[dict]) -> list:
    """The "Simulation" tab of one run."""
    settings = load(store)
    if settings is None:
        return [html.P(NO_SETTINGS, className="text-muted")] if store else []
    content: list = []
    if settings.get("title"):
        content.append(html.H5(settings["title"], className="mb-3"))
    facts = settings.get("facts", [])
    for group in rs.GROUPS:
        rows = [_fact_row(f) for f in facts if f["group"] == group]
        if rows:
            content += [html.H5(group, className="mt-3"),
                        dbc.Table(html.Tbody(rows), size="sm", bordered=True,
                                  className="mb-2")]
    if settings.get("explained_by"):
        content.append(html.P(
            f"The meaning of the cockpit's parameters comes from the cockpit dictionary "
            f"({settings['explained_by']}); the values come from this run's keyword files.",
            className=MUTED))
    items = []
    if settings.get("notes"):
        items.append(dbc.AccordionItem(
            html.Pre("\n".join(settings["notes"]), className="small mb-0",
                     style={"whiteSpace": "pre-wrap"}),
            title=f"Notes written in {settings.get('main_file') or 'the main keyword file'}"))
    if settings.get("parameters"):
        items.append(dbc.AccordionItem(
            _parameters_table(settings["parameters"]),
            title=f"All parameters of the model ({len(settings['parameters'])})"))
    if items:
        content.append(dbc.Accordion(items, start_collapsed=True, always_open=True,
                                     className="mt-3"))
    return content


# --- several runs ----------------------------------------------------------------
def compare_rows(stores: Sequence[Optional[dict]], row_class: str, cell) -> List[html.Tr]:
    """Rows of the compare table: one per setting, one cell per run.

    ``cell(text, differs, index)`` makes the cell of run ``index``. Settings that differ between the
    runs come first and are marked; the rest follow per group."""
    settings = [load(store) for store in stores]
    if all(s is None for s in settings):
        return [html.Tr(html.Td(NO_SETTINGS, colSpan=len(stores) + 1, className=MUTED),
                        className=row_class)]
    by_run: List[Dict[str, dict]] = [{f["label"]: f for f in (s or {}).get("facts", [])}
                                     for s in settings]
    differ = set(rs.differing(settings))
    labels: List[str] = []
    for run in by_run:
        labels += [label for label in run if label not in labels]
    group = {label: next(run[label]["group"] for run in by_run if label in run)
             for label in labels}
    order = sorted(labels, key=lambda l: (l not in differ, rs.GROUPS.index(group[l])
                                          if group[l] in rs.GROUPS else len(rs.GROUPS)))
    rows = []
    heading = None
    for label in order:
        title = "Different between the runs" if label in differ else group[label]
        if title != heading:
            heading = title
            rows.append(html.Tr(html.Td(html.B(title), colSpan=len(stores) + 1),
                                className=row_class))
        meaning = next((run[label].get("meaning") for run in by_run if label in run), "")
        rows.append(html.Tr(
            [html.Td(label, title=meaning or None)]
            + [cell(run[label]["value"] if label in run else "-", label in differ, i)
               for i, run in enumerate(by_run)],
            className=row_class))
    parameters = _differing_parameters(settings)
    if parameters:
        rows.append(html.Tr(html.Td(html.B("Other parameters that differ"),
                                    colSpan=len(stores) + 1), className=row_class))
        for name, values in parameters:
            rows.append(html.Tr([html.Td(html.Code(name))]
                                + [cell(v, True, i) for i, v in enumerate(values)], className=row_class))
    return rows


def _differing_parameters(settings: Sequence[Optional[dict]]) -> List[tuple]:
    """``*PARAMETER`` values that differ and are not already a setting above."""
    shown = set()
    for s in settings:
        for f in (s or {}).get("facts", []):
            shown.update(n.strip().upper() for n in
                         str(f.get("source", "")).replace("*PARAMETER", "").split(",")
                         if f.get("source", "").startswith("*PARAMETER"))
    values: List[Dict[str, str]] = []
    for s in settings:
        run: Dict[str, str] = {}
        for row in (s or {}).get("parameters", []):
            if row.get("expression"):
                continue            # derived from the others: they show the difference
            v = row.get("value")
            run[row["name"]] = "-" if v is None else f"{v:.6g}"
        values.append(run)
    names: List[str] = []
    for run in values:
        names += [n for n in run if n not in names]
    return [(n, [run.get(n, "-") for run in values]) for n in names
            if n not in shown and len({run.get(n, "-") for run in values}) > 1]
