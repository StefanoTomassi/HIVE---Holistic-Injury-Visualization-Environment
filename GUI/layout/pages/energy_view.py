"""How the occupant was stopped: the energy section of the Summary and its bar on
the compare page. The numbers come from ``restraint_system_analysis.occupant_energy``."""

import math
import re
from functools import lru_cache
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import dash_bootstrap_components as dbc
import numpy as np
import plotly.graph_objects as go
from dash import html

from GUI.layout.pages import restraint_style as style
from restraint_system_analysis import occupant_energy as oe

KJ, PERCENT = "kJ", "%"
HELP = (
    "Seen from the road, the occupant travels at the car's speed before the crash and "
    "has to be stopped. The chart shows the kinetic energy still in the occupant (grey) "
    "and what each part of the car has taken out of it so far, until the occupant has "
    "stopped. 'Taken' is the work of the contact force on the occupant: it then goes "
    "into stretching the belt, deforming the panel or pushing the car, so it is not the "
    "energy the belt itself absorbs. The airbag passes part of its force on to the "
    "steering wheel; 'Steering wheel' is only direct contact. Movement of the limbs "
    "relative to the body is not included. 'Not assigned' is what no contact explains "
    "(gravity, the time between two outputs).")
WORK_HELP = (
    "When each part was slowing the occupant down: the bar runs from 5 % to 95 % of the "
    "energy the part took, the diamond marks when it took energy fastest.")


@lru_cache(maxsize=1)
def _known_groups() -> Tuple[str, ...]:
    from restraint_system_analysis.seatbelt import load_belt_dictionary

    groups = load_belt_dictionary().get("occupant_energy", {}).get("groups", [])
    return tuple(str(group["label"]) for group in groups)


def colors(labels: Sequence[str]) -> Dict[str, str]:
    """One colour per group, the same in every run."""
    palette, known = style.OCCUPANT_ENERGY_COLORS, _known_groups()
    unknown = [label for label in labels if label not in known and label != oe.OTHER]
    order = list(known) + sorted(unknown)
    return {label: style.OCCUPANT_ENERGY_OTHER if label == oe.OTHER
            else palette[order.index(label) % len(palette)] for label in labels}


def _named(values: Mapping[str, float], key: str) -> Dict[str, float]:
    """``{group: value}`` of the stored ``occupant_energy_<key>[group]`` values."""
    pattern = re.compile(rf"occupant_energy_{key}\[(.+)\]")
    return {m.group(1): float(v) for m, v in
            ((pattern.fullmatch(k), v) for k, v in values.items()) if m}


def shares(values: Mapping[str, float]) -> Dict[str, float]:
    """Share of the starting energy taken by each group (%), largest first, "other" last."""
    found = _named(values, "share")
    return dict(sorted(found.items(), key=lambda kv: (kv[0] == oe.OTHER, -kv[1])))


def why_missing(status: Mapping[str, object]) -> str:
    """Why a run has no energy split."""
    for entry in status.get("statuses", []):
        if entry.get("name") == oe.STATUS_NAME:
            return str(entry.get("missing_reason") or "")
    if status.get("example"):
        return "the example results do not include it."
    return ("These results were stored before HIVE had this chart. 'Analyse again' in the "
            "HIVE workspace adds it, if the binout files are kept.")


def _list(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def sentence(values: Mapping[str, float], status: Mapping[str, object]) -> html.Div:
    """The result in words."""
    split = shares(values)
    if not split:
        return html.Div(["Not available: ", why_missing(status)], className="text-muted")
    start, mass = values["occupant_energy_start"], values["occupant_mass"]
    speed = 3.6 * math.sqrt(2.0 * start / mass)  # J, kg -> m/s -> km/h
    named = [(label, share) for label, share in split.items() if label != oe.OTHER]
    parts: List = [
        f"The occupant ({mass:.0f} kg) had {start / 1000:.1f} kJ at {speed:.0f} km/h. "]
    if named:
        parts += [html.B(f"{named[0][0]} took the most: {named[0][1]:.0f} %"),
                  ", followed by " + _list([f"{label.lower()} ({share:.0f} %)"
                                            for label, share in named[1:3]])
                  if len(named) > 1 else "", ". "]
    parts.append(f"The occupant had stopped {values['occupant_energy_stop_time']:.0f} ms "
                 "after the start of the crash.")
    unexplained = values["occupant_energy_unexplained"]
    note = f"Up to {unexplained:.1f} % of the energy is not explained by the contacts."
    if unexplained > oe.UNEXPLAINED_WARN:
        shown = dbc.Alert(f"{note} Read the shares as rough values.", color="warning",
                          className="py-2 mt-2 mb-0")
    else:
        shown = html.Div(note, className="small text-muted")
    missing = next((s.get("missing_reason") for s in status.get("statuses", [])
                    if s.get("name") == oe.STATUS_NAME), "")
    return html.Div([html.Div(parts), shown,
                     html.Div(f"Note: {missing}", className="small text-muted")
                     if missing else None], className="mb-2")


def stack_figure(output_dir: Optional[str], unit: str) -> go.Figure:
    """Energy still in the occupant, and above it what each part has taken."""
    result = oe.read_energy_csv(output_dir) if output_dir else None
    figure = go.Figure()
    if result is None:
        return figure
    end = result.stop_index + 1
    time, scale = result.time[:end], (100.0 / result.start if unit == PERCENT else 0.001)
    digits = ".0f" if unit == PERCENT else ".2f"

    def begins(label: str) -> int:
        energy = result.taken[label][:end]
        return int(np.argmax(energy >= oe.WINDOW[0] * energy.max()))

    order = sorted(result.taken, key=lambda label: (label == oe.OTHER, begins(label)))
    look = colors(order)
    bands = [(oe.LEFT, result.left[:end], style.OCCUPANT_ENERGY_LEFT)]
    bands += [(label, result.taken[label][:end], look[label]) for label in order]
    bands.append((oe.NOT_ASSIGNED, result.not_assigned[:end],
                  style.OCCUPANT_ENERGY_NOT_ASSIGNED))
    total = 0.0
    for label, energy, color in bands:
        shown = np.maximum(energy, 0.0) * scale  # a band cannot be drawn below zero
        figure.add_trace(go.Scatter(
            x=time, y=shown, name=label, stackgroup="energy", mode="lines",
            line=dict(width=0.8, color="#ffffff"), fillcolor=color,
            customdata=energy * scale,
            hovertemplate=f"%{{customdata:{digits}}} {unit}"))
        last = float(shown[-1])
        if label not in (oe.LEFT, oe.NOT_ASSIGNED) and last >= 0.04 * result.start * scale:
            figure.add_annotation(
                x=time[-1], y=total + last / 2, xanchor="left", xshift=6, showarrow=False,
                text=f"{label} {last:{digits}} {unit}", font=dict(size=12))
        total += last
    figure.update_layout(
        title="Where the occupant's kinetic energy went", hovermode="x unified",
        xaxis=dict(title="Time after the start of the crash [ms]",
                   range=[0, float(time[-1])]),
        yaxis=dict(title=f"Energy [{unit}]", rangemode="tozero"),
        legend=dict(orientation="h", yref="container", yanchor="bottom", y=0,
                    xanchor="left", x=0, traceorder="normal"),
        margin=dict(l=60, r=210, t=50, b=100))
    return figure


def window_figure(values: Mapping[str, float]) -> go.Figure:
    """When each part was braking the occupant."""
    figure = go.Figure()
    start, end = _named(values, "from"), _named(values, "to")
    peak = _named(values, "peak_time")
    labels = sorted(start, key=lambda label: start[label], reverse=True)  # first on top
    if not labels:
        return figure
    look = colors(labels)
    figure.add_trace(go.Bar(
        y=labels, x=[end[n] - start[n] for n in labels], base=[start[n] for n in labels],
        orientation="h", width=0.5, marker_color=[look[n] for n in labels], showlegend=False,
        customdata=[[start[n], end[n]] for n in labels],
        hovertemplate="%{y}: %{customdata[0]:.0f} to %{customdata[1]:.0f} ms<extra></extra>"))
    figure.add_trace(go.Scatter(
        y=labels, x=[peak[n] for n in labels], mode="markers", showlegend=False,
        marker=dict(symbol="diamond", size=11, color="#ffffff",
                    line=dict(color="#222222", width=1.5)),
        hovertemplate="%{y}: strongest at %{x:.0f} ms<extra></extra>"))
    figure.update_layout(
        title="Who is braking when", height=110 + 38 * len(labels),
        xaxis=dict(title="Time after the start of the crash [ms]", rangemode="tozero"),
        yaxis=dict(automargin=True), margin=dict(l=20, r=20, t=50, b=50))
    return figure


def table(values: Mapping[str, float]) -> Optional[dbc.Table]:
    """The numbers behind both charts."""
    split, taken = shares(values), _named(values, "taken")
    if not split:
        return None
    columns = [_named(values, key) for key in ("from", "to", "peak_power")]
    rows = []
    for label, share in split.items():
        cells = [f"{taken[label] / 1000:.2f}", f"{share:.0f}"]
        cells += [f"{column[label]:.0f}" if label in column else "" for column in columns]
        rows.append(html.Tr([html.Td(label)] + [
            html.Td(cell, style={"fontFamily": style.NUMERIC_FONT}) for cell in cells]))
    head = ("", "Energy taken [kJ]", "Share of the start energy [%]",
            "From [ms]", "To [ms]", "Peak power [kW]")
    return dbc.Table([html.Thead(html.Tr([html.Th(text) for text in head])),
                      html.Tbody(rows)], size="sm", bordered=True, className="mt-2")


def compare_row(runs: Sequence[dict], class_name: str) -> Optional[html.Tr]:
    """Compare page: one stacked column per run, under its name."""
    splits = [shares(run["values"]) for run in runs]
    labels = [label for label in _known_groups() if any(label in s for s in splits)]
    labels += sorted({label for s in splits for label in s} - set(labels) - {oe.OTHER})
    if any(oe.OTHER in s for s in splits):
        labels.append(oe.OTHER)
    if not labels:
        return None
    look = colors(labels)
    key = [html.Div([html.Span(style={
        "display": "inline-block", "width": "10px", "height": "10px", "borderRadius": "2px",
        "marginRight": "6px", "background": look[label]}), label]) for label in labels]
    cells = [html.Td([html.Div("What took the occupant's energy [%]", className="fw-bold mb-1"),
                      *key], className="small", title=HELP)]
    for run, split in zip(runs, splits):
        if not split:
            cells.append(html.Td("no value", className="small text-muted text-end",
                                 title=why_missing(run["status"]), **{"data-sim": run["id"]}))
            continue
        # grey: what is left or not assigned
        total = max(100.0, sum(max(share, 0.0) for share in split.values()))
        blocks = []
        for label in labels:
            share = max(split.get(label, 0.0), 0.0)
            if not share:
                continue
            blocks.append(html.Div(
                f"{share:.0f}" if share >= 7 else "", title=f"{label}: {share:.1f} %",
                style={"height": f"{100 * share / total:.2f}%", "background": look[label],
                       "display": "flex", "alignItems": "center", "justifyContent": "center",
                       "borderBottom": "1px solid #ffffff", "color": "#111111",
                       "overflow": "hidden", "boxSizing": "border-box"}))
        cells.append(html.Td(html.Div(blocks, style={
            "height": "190px", "width": "56px", "marginLeft": "auto", "borderRadius": "4px",
            "background": style.OCCUPANT_ENERGY_NOT_ASSIGNED, "overflow": "hidden"}), className="small", **{"data-sim": run["id"]}))
    return html.Tr(cells, className=class_name)
