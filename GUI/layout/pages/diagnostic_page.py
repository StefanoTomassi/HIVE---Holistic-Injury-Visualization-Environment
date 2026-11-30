"""Whiplash diagnostic page: upper-body map of soft-tissue exceedances."""

import re
from html import escape
from typing import Dict, List, Optional, Tuple

import pandas as pd
import plotly.graph_objects as go  # noqa: F401  (kept for parity with sibling pages)
from dash import Dash, Input, Output, dcc, html, register_page

from GUI.layout.Plots.criteria_plots import read_criteria_data
from GUI.layout.Plots.signal_plots import (
    SignalData,
    find_measurement_pairs,
    read_csv_data,
)
from whiplash_analysis.reference_values import (
    intervertebral_discs_force_limits,
    sigma_max_muscle,
)
from whiplash_analysis.whiplash import (
    VIVAPLUS_DICTIONARY_PATH,
    read_vivaplus_categories,
)

DIAGNOSTIC_PAGE_PATH = "/diagnostic"
DIAGNOSTIC_BODY_ID = "whiplash-diagnostic-body"
WHIPLASH_CRITERIA_STORE_ID = "whiplash-criteria-csv-selection"
WHIPLASH_BEAM_STORE_ID = "whiplash-beam-csv-selection"

AREA_NEUTRAL = "#e9ecef"
AREA_YELLOW = "#ffd966"
AREA_RED = "#d62728"
AREA_STROKE = "#6c757d"

# Simplified posterior view of the upper body. Coordinates are in a
# 400x520 viewBox; x grows to the patient's left on screen (mirrored).
BODY_AREAS: Dict[str, dict] = {
    "head": {
        "shape": (
            "path",
            {
                "d": (
                    "M 200 14 C 232 14 244 40 242 66 C 240 92 226 112 "
                    "200 112 C 174 112 160 92 158 66 C 156 40 168 14 "
                    "200 14 Z"
                )
            },
        ),
        "label": (200, 66),
    },
    "neck-center": {
        "shape": (
            "path",
            {"d": "M 182 106 L 218 106 L 218 166 Q 200 176 182 166 Z"},
        ),
        "label": (200, 192),
    },
    "neck-left": {
        "shape": (
            "path",
            {"d": "M 148 116 L 182 108 L 182 166 Q 162 172 148 160 Z"},
        ),
        "label": (138, 196),
    },
    "neck-right": {
        "shape": (
            "path",
            {"d": "M 252 116 L 218 108 L 218 166 Q 238 172 252 160 Z"},
        ),
        "label": (262, 196),
    },
    "left-shoulder": {
        "shape": ("ellipse", {"cx": 98, "cy": 212, "rx": 66, "ry": 42}),
        "label": (58, 272),
    },
    "right-shoulder": {
        "shape": ("ellipse", {"cx": 302, "cy": 212, "rx": 66, "ry": 42}),
        "label": (342, 272),
    },
    "upper-back": {
        "shape": (
            "path",
            {
                "d": (
                    "M 148 164 Q 200 148 252 164 L 292 204 "
                    "Q 301 258 288 304 L 112 304 Q 99 258 108 204 Z"
                )
            },
        ),
        "label": (200, 322),
    },
    "mid-back": {
        "shape": ("rect", {"x": 122, "y": 304, "width": 156, "height": 130, "rx": 12}),
        "label": (200, 448),
    },
}

AREA_TITLES = {
    "head": "Head",
    "neck-center": "Neck (center)",
    "neck-left": "Neck (left)",
    "neck-right": "Neck (right)",
    "left-shoulder": "Left shoulder",
    "right-shoulder": "Right shoulder",
    "upper-back": "Upper back",
    "mid-back": "Mid back",
}

# Decorative spine hint drawn behind the areas.
SPINE_PATH = "M 200 112 L 200 434"

LIGAMENT_NAMES = {
    "ALL": "anterior longitudinal ligament",
    "PLL": "posterior longitudinal ligament",
    "CL": "capsular ligament",
    "LF": "ligamentum flavum",
    "ISL": "interspinous ligament",
    "AAAM": "anterior atlanto-axial membrane",
    "PAAM": "posterior atlanto-axial membrane",
    "AAOM": "anterior atlanto-occipital membrane",
    "PAOM": "posterior atlanto-occipital membrane",
}


def _area_for_level(level: str, side: Optional[str]) -> str:
    """Map a cervical level and side to a body area key."""
    if level in ("OC-C1", "C1-C2", "C2-C3", "C3-C4", "C4-C5"):
        if side == "L":
            return "neck-left"
        if side == "R":
            return "neck-right"
        return "neck-center"
    if side == "L":
        return "left-shoulder"
    if side == "R":
        return "right-shoulder"
    return "upper-back"


def ligament_area_and_name(name: str) -> Optional[Tuple[str, str]]:
    """Return (area, friendly label) for a ligament criterion name."""
    match = re.search(r"(OC-C1|C\d-C\d)-([A-Za-z]+)", name)
    if not match:
        return None
    level, ligament = match.group(1), match.group(2).upper()
    side_match = re.search(r"-(L|R)$", name)
    side = side_match.group(1) if side_match else None
    friendly = LIGAMENT_NAMES.get(ligament, ligament.lower())
    return _area_for_level(level, side), f"{level} {friendly}"


def disc_area(name: str) -> Optional[Tuple[str, str]]:
    """Return (area, label) for an intervertebral disc contact criterion."""
    match = re.search(r"C([2-7])[_-]?(?:INF|SUP)?[_-]?DISC", name.upper())
    if not match:
        return None
    level = {
        "2": "C2C3",
        "3": "C3C4",
        "4": "C4C5",
        "5": "C5C6",
        "6": "C6C7",
        "7": "C7T1",
    }[match.group(1)]
    area = "upper-back" if level in ("C6C7", "C7T1") else "neck-center"
    return area, f"{level} intervertebral disc"


def muscle_area(component: str) -> str:
    """Map a muscle component to a shoulder/neck area by its side suffix."""
    if component.endswith("-L"):
        return "left-shoulder"
    if component.endswith("-R"):
        return "right-shoulder"
    return "neck-center"


def muscle_exceedances(signal_data: SignalData) -> List[Tuple[str, str, float, float]]:
    """Return (area, label, max force N, injury limit N) per muscle component."""
    muscle_parts = read_vivaplus_categories(VIVAPLUS_DICTIONARY_PATH)["muscles"]
    forces: Dict[str, float] = {}
    for _time_index, value_index in find_measurement_pairs(signal_data):
        beam_name = signal_data.metadata[value_index]["part"].strip().lstrip("-")
        component = beam_name if beam_name in muscle_parts else None
        if component is None and beam_name.startswith("Muscle-"):
            candidate = "NE-" + beam_name
            component = candidate if candidate in muscle_parts else None
        if component is None:
            continue
        values = pd.to_numeric(
            signal_data.dataframe.iloc[:, value_index],
            errors="coerce",
        ).dropna()
        if values.empty:
            continue
        maximum = float(values.abs().max()) * 1000.0  # kN -> N
        forces[component] = max(forces.get(component, 0.0), maximum)
    results = []
    for component, maximum_force in sorted(forces.items()):
        area_mm2 = muscle_parts[component].get("area")
        if not isinstance(area_mm2, (int, float)) or area_mm2 <= 0:
            continue
        limit = float(sigma_max_muscle) * 1000.0 * float(area_mm2)
        label = component.replace("NE-Muscle-", "").replace("-", " ").lower()
        results.append((muscle_area(component), f"muscle: {label}", maximum_force, limit))
    return results


def collect_findings(
    criteria_csv_path: Optional[str],
    beam_csv_path: Optional[str],
) -> Dict[str, List[Tuple[str, str]]]:
    """Collect (severity, label) findings per body area.

    severity is "red" when a component exceeds its upper threshold and
    "yellow" when it only exceeds the warning threshold.
    """
    findings: Dict[str, List[Tuple[str, str]]] = {}

    def add(area: str, severity: str, label: str) -> None:
        findings.setdefault(area, []).append((severity, label))

    if criteria_csv_path:
        categories = read_vivaplus_categories(VIVAPLUS_DICTIONARY_PATH)
        ligament_parts = categories.get("ligaments", {})
        for criterion in read_criteria_data(None, criteria_csv_path).criteria:
            name = criterion.name
            if criterion.criterion_type.lower() == "injury":
                mapped = ligament_area_and_name(name)
                if mapped is None:
                    continue
                area, label = mapped
                part_name = name[: -len("_stress")] if name.endswith("_stress") else name
                limits = (
                    ligament_parts.get(part_name, {}).get("limits")
                    if isinstance(ligament_parts.get(part_name), dict)
                    else None
                )
                if not isinstance(limits, dict):
                    continue
                lower, upper = limits.get("lower"), limits.get("upper")
                if not isinstance(lower, (int, float)) or not isinstance(
                    upper, (int, float)
                ):
                    continue
                strain = criterion.value * 100.0
                if strain > float(upper):
                    add(area, "red", f"injured ligament: {label}")
                elif strain > float(lower):
                    add(area, "yellow", f"strained ligament: {label}")
            elif criterion.criterion_type.lower() == "contact":
                mapped = disc_area(name)
                if mapped is None:
                    continue
                area, label = mapped
                level_match = re.search(r"C([2-7])", name.upper())
                if not level_match:
                    continue
                level = {
                    "2": "C2C3",
                    "3": "C3C4",
                    "4": "C4C5",
                    "5": "C5C6",
                    "6": "C6C7",
                    "7": "C7T1",
                }[level_match.group(1)]
                limit = intervertebral_discs_force_limits.get(level)
                if not isinstance(limit, (int, float)):
                    continue
                force = criterion.value * 1000.0
                if force > float(limit):
                    add(area, "red", f"injured disc: {label}")
                elif force > 0.8 * float(limit):
                    add(area, "yellow", f"loaded disc: {label}")

    if beam_csv_path:
        for area, label, maximum_force, limit in muscle_exceedances(
            read_csv_data(None, beam_csv_path)
        ):
            if maximum_force > limit:
                add(area, "red", f"injured {label}")
            elif maximum_force > 0.9 * limit:
                add(area, "yellow", f"loaded {label}")

    return findings


def _shape_path(kind: str, attrs: dict) -> str:
    """Convert a BODY_AREAS shape into a plotly path-shape `d` string."""
    if kind == "path":
        return attrs["d"]
    if kind == "rect":
        x, y = attrs["x"], attrs["y"]
        w, h = attrs["width"], attrs["height"]
        return f"M {x} {y} H {x + w} V {y + h} H {x} Z"
    if kind == "ellipse":
        cx, cy, rx, ry = attrs["cx"], attrs["cy"], attrs["rx"], attrs["ry"]
        return (
            f"M {cx - rx} {cy} "
            f"a {rx} {ry} 0 1 0 {2 * rx} 0 "
            f"a {rx} {ry} 0 1 0 {-2 * rx} 0 Z"
        )
    raise ValueError(f"Unknown shape kind: {kind}")


def render_body_map(
    findings: Dict[str, List[Tuple[str, str]]],
) -> dcc.Graph:
    """Render the upper-body map as a plotly figure with colored areas."""
    figure = go.Figure()
    figure.add_shape(
        type="line",
        x0=200,
        y0=112,
        x1=200,
        y1=434,
        line={"color": "#ced4da", "width": 8},
    )
    for area_key, area in BODY_AREAS.items():
        kind, attrs = area["shape"]
        area_findings = findings.get(area_key, [])
        if any(severity == "red" for severity, _ in area_findings):
            fill = AREA_RED
        elif any(severity == "yellow" for severity, _ in area_findings):
            fill = AREA_YELLOW
        else:
            fill = AREA_NEUTRAL
        figure.add_shape(
            type="path",
            path=_shape_path(kind, attrs),
            fillcolor=fill,
            line={"color": AREA_STROKE, "width": 2},
        )
        label_x, label_y = area["label"]
        lines = [label for _, label in area_findings]
        if lines:
            figure.add_annotation(
                x=label_x,
                y=label_y,
                xref="x",
                yref="y",
                text="<br>".join(escape(line) for line in lines[:6]),
                showarrow=False,
                xanchor="center",
                font={"size": 11, "color": "#212529"},
            )
            figure.add_scatter(
                x=[label_x],
                y=[label_y],
                mode="markers",
                marker={"size": 160, "color": fill, "opacity": 0.02},
                hoverinfo="text",
                hovertext=(
                    f"<b>{escape(AREA_TITLES.get(area_key, area_key))}</b><br>"
                    + "<br>".join(escape(line) for line in lines)
                ),
                showlegend=False,
            )
    figure.update_layout(
        width=480,
        height=624,
        margin={"l": 10, "r": 10, "t": 10, "b": 10},
        xaxis={"visible": False, "range": [0, 400]},
        yaxis={"visible": False, "range": [520, 0]},
        plot_bgcolor="white",
    )
    return dcc.Graph(
        figure=figure,
        config={"displayModeBar": False},
        style={"maxWidth": "480px"},
    )


layout = html.Div(
    [
        html.H2("Whiplash diagnostic"),
        html.Div(
            "Upper-body map of soft-tissue structures exceeding their injury "
            "thresholds. Yellow marks warning-level exceedance, red marks "
            "injury-level exceedance.",
            className="text-muted mb-3",
        ),
        html.Div(id=DIAGNOSTIC_BODY_ID, children=render_body_map({})),
    ]
)
register_page(__name__, path=DIAGNOSTIC_PAGE_PATH, layout=layout)
