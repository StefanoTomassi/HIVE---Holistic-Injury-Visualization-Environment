"""Sketches in the chart tooltips: where in the body (or the car) a chart's values are.

Every sketch is drawn from the run's own model at the start of the run
(``restraint_body_layout.json``, written by
``restraint_system_analysis.body_layout``), so it shows that occupant and that
cockpit. A builder takes the page's results store and the chart's figure and
returns the sketch, or None when there is nothing to draw (the tooltip then shows
its text only). The places in the sketch get the colour of their line or bar in the
chart; :func:`neutral_figure` gives every line one colour, for the compare page,
where the colours mark the runs instead.
"""

import json
import math
import re
from html import escape
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from dash import html

from restraint_system_analysis.body_layout import BODY_LAYOUT_JSON
from GUI.layout.pages import restraint_style as style

BONE_FILL, BONE_LINE = "#efe6d0", "#a89a78"
#: Fabric of the airbags that have no line in the chart.
FABRIC_FILL = "#dfe6ee"
#: Colour of the marks in a sketch on the compare page (one for all runs).
NEUTRAL_MARK = "#d55e00"
Point = Tuple[float, float]


# --- shared helpers -----------------------------------------------------------------
def body_layout(store: Optional[dict]) -> dict:
    path = Path((store or {}).get("output_dir") or ".") / BODY_LAYOUT_JSON
    if not store or not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def svg_image(parts: Sequence[str], width: int, height: int) -> html.Img:
    import base64

    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
           f'width="{width}" height="{height}" font-family="Arial, sans-serif">'
           + "".join(parts) + "</svg>")
    return html.Img(src="data:image/svg+xml;base64,"
                        + base64.b64encode(svg.encode("utf-8")).decode(),
                    style={"width": "100%", "maxWidth": f"{width}px", "background": "white",
                           "borderRadius": "4px"})


def polygon(points: Sequence[str], fill: str = BONE_FILL) -> str:
    return (f'<polygon points="{" ".join(points)}" fill="{fill}" stroke="{BONE_LINE}" '
            'stroke-width="0.8" stroke-linejoin="round"/>')


def text(x: float, y: float, words: str, size: int = 10, anchor: str = "start",
         color: str = "#444444") -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
            f'fill="{color}" stroke="white" stroke-width="2.5" paint-order="stroke">'
            f'{escape(words)}</text>')


def trace_colors(figure: Optional[dict]) -> List[Tuple[str, str, dict]]:
    """``[(name, colour, trace)]`` of a figure's traces, as the chart draws them:
    the trace's own colour, else the template's colour cycle."""
    cycle = style.colorway()
    out = []
    for index, trace in enumerate((figure or {}).get("data", [])):
        color = (trace.get("line") or {}).get("color")
        marker = (trace.get("marker") or {}).get("color")
        if not color and isinstance(marker, str):
            color = marker
        name = trace.get("meta") if isinstance(trace.get("meta"), str) else trace.get("name")
        out.append((name or "", color or cycle[index % len(cycle)], trace))
    return out


def neutral_figure(figure: Optional[dict]) -> Optional[dict]:
    """A copy of ``figure`` with every line and bar in :data:`NEUTRAL_MARK`."""
    if not figure:
        return figure
    out = json.loads(json.dumps(figure, default=str))
    for trace in out.get("data", []):
        trace.setdefault("line", {})["color"] = NEUTRAL_MARK
        trace.setdefault("marker", {})["color"] = NEUTRAL_MARK
    return out


class Frame:
    """Model coordinates (u, z) of one view -> pixels of a box, aspect kept, z up.

    ``flip`` = -1 mirrors u (so the body faces left in a side view)."""

    def __init__(self, points: Sequence[Point], box: Tuple[float, float, float, float],
                 flip: float = 1.0) -> None:
        left, top, width, height = box
        us = [flip * u for u, _z in points] or [0.0]
        zs = [z for _u, z in points] or [0.0]
        self.flip, self.u0, self.z1 = flip, min(us), max(zs)
        self.scale = min(width / max(max(us) - min(us), 1.0),
                         height / max(max(zs) - min(zs), 1.0))
        self.left = left + (width - (max(us) - min(us)) * self.scale) / 2
        self.top = top + (height - (max(zs) - min(zs)) * self.scale) / 2

    def px(self, u: float, z: float) -> Point:
        return (self.left + (self.flip * u - self.u0) * self.scale,
                self.top + (self.z1 - z) * self.scale)

    def shape(self, outline: Sequence[Sequence[float]], fill: str = BONE_FILL,
              opacity: float = 1.0, stroke: str = BONE_LINE, width: float = 0.8) -> str:
        points = " ".join(f"{a:.1f},{b:.1f}" for a, b in (self.px(*p) for p in outline))
        return (f'<polygon points="{points}" fill="{fill}" fill-opacity="{opacity:.2f}" '
                f'stroke="{stroke}" stroke-width="{width}" stroke-linejoin="round"/>')


def _view(xyz: Sequence[float], view: str, left_sign: float = 1.0) -> Point:
    """(u, z) of a 3D point in the side (x) or front (y) view."""
    return (xyz[0], xyz[2]) if view == "side" else (left_sign * xyz[1], xyz[2])


def side_flip(layout: dict) -> float:
    """Mirror of a side view so the body faces left."""
    return -1.0 if layout.get("forward", 1) > 0 else 1.0


def left_sign(layout: dict) -> float:
    """+1 when the occupant's left is at +y. In the front view the occupant faces
    the viewer, so the left side is drawn on the right."""
    knees = layout.get("knee") or {}
    if "L" in knees and "R" in knees:
        return 1.0 if knees["L"]["centre"][1] > knees["R"]["centre"][1] else -1.0
    sides = {}
    for name, bone in (layout.get("bones") or {}).items():
        if name[-2:] in ("-L", "-R") and bone.get("front"):
            sides[name[-1]] = np.mean([p[0] for p in bone["front"]])
    if "L" in sides and "R" in sides:
        return 1.0 if sides["L"] > sides["R"] else -1.0
    return 1.0


def dot(x: float, y: float, color: str, radius: float = 5.0) -> str:
    return (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{color}" '
            'stroke="white" stroke-width="1.2"/>')


def arrow(start: Point, end: Point, color: str, width: float = 2.0,
          both: bool = False) -> str:
    """A line with a head at ``end`` (and at ``start`` too when ``both``)."""
    def head(tip: Point, tail: Point) -> str:
        dx, dy = tip[0] - tail[0], tip[1] - tail[1]
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        size = 7.0
        a = (tip[0] - size * ux + 0.5 * size * uy, tip[1] - size * uy - 0.5 * size * ux)
        b = (tip[0] - size * ux - 0.5 * size * uy, tip[1] - size * uy + 0.5 * size * ux)
        return (f'<polygon points="{tip[0]:.1f},{tip[1]:.1f} {a[0]:.1f},{a[1]:.1f} '
                f'{b[0]:.1f},{b[1]:.1f}" fill="{color}"/>')

    out = (f'<line x1="{start[0]:.1f}" y1="{start[1]:.1f}" x2="{end[0]:.1f}" '
           f'y2="{end[1]:.1f}" stroke="{color}" stroke-width="{width}"/>')
    return out + head(end, start) + (head(start, end) if both else "")


def turn(centre: Point, radius: float, color: str, label: str = "") -> str:
    """A curved arrow around ``centre``: a moment or a rotation."""
    cx, cy = centre
    a0, a1 = math.radians(200), math.radians(-40)
    start = (cx + radius * math.cos(a0), cy - radius * math.sin(a0))
    end = (cx + radius * math.cos(a1), cy - radius * math.sin(a1))
    tangent = (end[0] + 6 * math.sin(a1), end[1] + 6 * math.cos(a1))
    out = (f'<path d="M{start[0]:.1f} {start[1]:.1f} A{radius:.1f} {radius:.1f} 0 1 1 '
           f'{end[0]:.1f} {end[1]:.1f}" fill="none" stroke="{color}" stroke-width="2"/>')
    out += arrow(tangent, end, color, 0.1)
    if label:
        out += text(cx + radius + 4, cy - radius, label, 9, "start", color)
    return out


def caption(words: str) -> html.Div:
    return html.Div(words, className="small fst-italic mt-1")


def legend(items: Sequence[Tuple[str, str]]) -> html.Div:
    return html.Div([html.Div([html.Span(style={
        "display": "inline-block", "width": "12px", "height": "12px", "background": color,
        "marginRight": "6px", "verticalAlign": "-1px"}), label], className="small")
        for label, color in items], className="mt-1")


def _sketch(parts: Sequence[str], width: int, height: int, words: str,
            items: Sequence[Tuple[str, str]] = ()) -> html.Div:
    return html.Div([svg_image(parts, width, height)]
                    + ([legend(items)] if items else []) + [caption(words)])


def _vertebrae(layout: dict, levels: Callable[[str], bool]) -> List[dict]:
    return [v for v in (layout.get("spine") or {}).get("vertebrae", []) if levels(v["level"])]


def _shade(value: Optional[float], top: float) -> float:
    """Fill opacity of a place by its value: pale for small values, full at the top."""
    if value is None or not top or value != value:
        return 0.0
    return 0.15 + 0.85 * max(0.0, min(1.0, value / top))


#: Colours of a value from low to high (ColorBrewer OrRd, colour-blind safe).
VALUE_SCALE = "OrRd"


def value_color(value: float, top: float) -> str:
    """Colour of a place by its value relative to the highest one."""
    from plotly.colors import sample_colorscale

    share = 0.0 if not top else max(0.0, min(1.0, value / top))
    return sample_colorscale(VALUE_SCALE, [0.2 + 0.8 * share])[0]


def value_legend(top: float, unit: str) -> html.Div:
    """A small bar from low to the highest value, for the value colours."""
    from plotly.colors import sample_colorscale

    colors = sample_colorscale(VALUE_SCALE, [0.2, 0.6, 1.0])
    return html.Div([
        html.Span("low", className="me-1"),
        html.Span(style={"display": "inline-block", "width": "90px", "height": "10px",
                         "verticalAlign": "-1px",
                         "background": f"linear-gradient(to right, {', '.join(colors)})"}),
        html.Span(f" {top:.3g} {unit}".rstrip(), className="ms-1")], className="small mt-1")


def _bars(figure: Optional[dict]) -> List[Tuple[str, str, Dict[str, float], dict]]:
    """``[(trace name, colour, {category: value}, trace)]`` of the bar traces."""
    out = []
    for name, color, trace in trace_colors(figure):
        if trace.get("type") != "bar":
            continue
        horizontal = trace.get("orientation") == "h"
        cats = trace.get("y" if horizontal else "x") or []
        vals = trace.get("x" if horizontal else "y") or []
        values = {}
        for cat, val in zip(cats, vals):
            try:
                values[str(cat)] = float(val)
            except (TypeError, ValueError):
                continue
        if values:
            out.append((name, color, values, trace))
    return out


# --- head ---------------------------------------------------------------------------
_AXES = (("roll", "fore-aft axis"), ("pitch", "side-to-side axis"), ("yaw", "vertical axis"))


def head_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side view of the skull with the measuring point; on the rotation chart the
    head-fixed axes in the colours of their lines."""
    layout = body_layout(store)
    head, cog = layout.get("head"), (layout.get("points") or {}).get("head_accel_global")
    if not head or not cog:
        return None
    flip = side_flip(layout)
    width, height = 300, 260
    frame = Frame([tuple(p) for p in head["side"]], (40, 20, 220, 220), flip)
    out = [frame.shape(head["side"])]
    centre = frame.px(*_view(cog, "side"))
    lines = trace_colors(figure)
    axes = {key: next((c for n, c, _t in lines if key in n.lower()), None) for key, _l in _AXES}
    if any(axes.values()):
        length = 70
        if axes["roll"]:
            out.append(arrow(centre, (centre[0] - length, centre[1]), axes["roll"], 2.5))
            out.append(text(centre[0] - length, centre[1] + 16, "roll axis", 10, "start",
                            axes["roll"]))
        if axes["yaw"]:
            out.append(arrow(centre, (centre[0], centre[1] - length), axes["yaw"], 2.5))
            out.append(text(centre[0] + 6, centre[1] - length + 4, "yaw axis", 10, "start",
                            axes["yaw"]))
        if axes["pitch"]:
            out.append(f'<circle cx="{centre[0]:.1f}" cy="{centre[1]:.1f}" r="9" fill="white" '
                       f'stroke="{axes["pitch"]}" stroke-width="2.5"/>')
            out.append(dot(centre[0], centre[1], axes["pitch"], 3))
            out.append(text(centre[0] + 12, centre[1] + 20, "pitch axis (towards you)", 10,
                            "start", axes["pitch"]))
        return _sketch(out, width, height,
                       "The head of this run's human body model at the start, from the side, "
                       "facing left. The axes turn with the head: roll is a turn about the "
                       "fore-aft axis (tilting sideways), pitch about the side-to-side axis "
                       "(nodding), yaw about the vertical axis (turning).")
    color = lines[0][1] if len(lines) == 1 else style.NEUTRAL
    out.append(dot(*centre, color, 6))
    out.append(text(centre[0] + 9, centre[1] + 4, "centre of gravity", 10, "start", color))
    return _sketch(out, width, height,
                   "The head of this run's human body model at the start, from the side, "
                   "facing left. The acceleration (and HIC, computed from it) is measured at "
                   "the head's centre of gravity, the dot.")


# --- neck ---------------------------------------------------------------------------
def _neck_frame(layout: dict, width: int, height: int) -> Tuple[Optional[Frame], List[str]]:
    """Side view of the skull and the vertebrae C1 to T2."""
    vertebrae = _vertebrae(layout, lambda level: level[0] == "C" or level in ("T1", "T2"))
    head = (layout.get("head") or {}).get("side") or []
    if not vertebrae:
        return None, []
    # the lower part of the skull only: the neck is the subject
    low = min(p[1] for v in vertebrae for p in v["outline"])
    top = max(p[1] for v in vertebrae for p in v["outline"])
    points = [tuple(p) for v in vertebrae for p in v["outline"]]
    points += [tuple(p) for p in head if p[1] <= top + 0.35 * (top - low)]
    frame = Frame(points, (15, 15, width - 60, height - 30), side_flip(layout))
    out = [frame.shape(head)] if head else []         # its top runs out of the picture
    for vertebra in vertebrae:
        out.append(frame.shape(vertebra["outline"]))
    column = max(frame.px(*p)[0] for v in vertebrae for p in v["outline"]) + 8
    for vertebra in vertebrae:
        middle = np.mean([frame.px(*p)[1] for p in vertebra["outline"]])
        out.append(text(column, middle + 3, vertebra["level"], 8))
    return frame, out


def neck_loads_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Where the neck force and moment are: the load cell (measured) or the
    occipital condyles (calculated from the head's motion)."""
    layout = body_layout(store)
    points = layout.get("points") or {}
    cell = (layout.get("load_cells") or {}).get("upper_neck")
    lines = trace_colors(figure)
    measured = any("measured" in n.lower() for n, _c, _t in lines)
    calculated = any("calculated" in n.lower() for n, _c, _t in lines)
    if not lines or (measured and not cell) and not calculated:
        return None
    width, height = 300, 300
    frame, out = _neck_frame(layout, width, height)
    if frame is None:
        return None
    force = next((c for n, c, _t in lines if "force" in n.lower() or "fz" in n.lower()),
                 lines[0][1])
    moment = next((c for n, c, _t in lines if "moment" in n.lower() or "my" in n.lower()),
                  lines[-1][1])
    words = []
    flip = frame.flip
    if measured and cell:
        centre = frame.px(*_view(cell["centre"], "side"))
        nu, nz = cell["normal"][0] * flip, cell["normal"][2]
        norm = math.hypot(nu, nz) or 1.0
        nu, nz = nu / norm, -nz / norm                       # pixels: y down
        half = 34
        out.append(f'<line x1="{centre[0] - half * nz:.1f}" y1="{centre[1] + half * nu:.1f}" '
                   f'x2="{centre[0] + half * nz:.1f}" y2="{centre[1] - half * nu:.1f}" '
                   'stroke="#333333" stroke-width="2" stroke-dasharray="5 3"/>')
        out.append(arrow(centre, (centre[0] - 55 * nu, centre[1] - 55 * nz), force, 2.5))
        out.append(turn(centre, 18, moment))
        out.append(text(centre[0] + half * nz + 4, centre[1] - half * nu + 12,
                        "load cell", 10))
        words.append("The measured force and moment are those carried through the cut "
                     "(dashed line) through the top of the neck, the model's load cell: "
                     "the axial force along the neck (arrow) and the bending moment "
                     "(curved arrow).")
    if calculated:
        oc = [points[k] for k in ("oc_left", "oc_right") if k in points]
        if oc:
            centre = frame.px(*_view(np.mean(oc, axis=0), "side"))
            color = NEUTRAL_MARK if measured else force
            out.append(dot(*centre, color, 5))
            if not measured:
                out.append(arrow(centre, (centre[0], centre[1] - 55), force, 2.5))
                out.append(turn(centre, 18, moment))
            out.append(text(centre[0] - 8, centre[1] + 18, "occipital condyles", 10, "end",
                            color))
            words.append("The calculated force and moment are found at the joint between "
                         "skull and neck (occipital condyles, the dot) from the motion and "
                         "mass of the head; they are indicative.")
    if not words:
        return None
    return _sketch(out, width, height,
                   "The neck of this run's human body model at the start, from the side, "
                   "facing left. " + " ".join(words))


def neck_points_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """The head and upper-back measuring points (NIC, fore-aft accelerations)."""
    layout = body_layout(store)
    points = layout.get("points") or {}
    lines = trace_colors(figure)
    if not lines or "head_accel_global" not in points or "t1" not in points:
        return None
    width, height = 300, 300
    frame, out = _neck_frame(layout, width, height)
    if frame is None:
        return None
    head = frame.px(*_view(points["head_accel_global"], "side"))
    t1 = frame.px(*_view(points["t1"], "side"))
    nic = [c for n, c, _t in lines if n.strip().upper() == "NIC"]
    if nic:
        out.append(arrow(t1, head, nic[0], 2, both=True))
        out += [dot(*head, nic[0]), dot(*t1, nic[0])]
        words = ("NIC compares the fore-aft motion of the head (top dot, its centre of "
                 "gravity) with that of the upper back (T1 vertebra).")
    else:
        head_color = next((c for n, c, _t in lines if "head" in n.lower()), style.NEUTRAL)
        t1_color = next((c for n, c, _t in lines if "t1" in n.lower()), style.NEUTRAL)
        out += [dot(*head, head_color), dot(*t1, t1_color)]
        words = ("The dots are the measuring points in the colours of their lines: the "
                 "head's centre of gravity and the T1 vertebra of the upper back.")
    out.append(text(head[0] - 8, head[1] - 8, "head", 10, "end"))
    out.append(text(t1[0] - 8, t1[1] + 14, "T1", 10, "end"))
    return _sketch(out, width, height,
                   "The neck of this run's human body model at the start, from the side, "
                   "facing left. " + words)


def neck_ligaments_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Every ligament of the chart as a dot in its bar's colour."""
    from restraint_system_analysis.neck_ligaments import read_ligament_table

    layout = body_layout(store)
    ligaments = layout.get("ligaments") or {}
    bars = _bars(figure)
    if not ligaments or not bars:
        return None
    name, _color, values, trace = bars[0]
    colors = trace.get("marker", {}).get("color")
    labels = list(values)
    rows = read_ligament_table((store or {}).get("ligament_csv"))
    by_label = {f"{r['level']} {r['ligament_type']}".strip(): r["ligament"] for r in rows}
    width, height = 300, 300
    frame, out = _neck_frame(layout, width, height)
    if frame is None:
        return None
    shown = 0
    for index, label in enumerate(labels):
        part = by_label.get(label)
        if part not in ligaments:
            continue
        color = colors[index] if isinstance(colors, list) else (colors or NEUTRAL_MARK)
        out.append(dot(*frame.px(*_view(ligaments[part], "side")), color, 4))
        shown += 1
    if not shown:
        return None
    return _sketch(out, width, height,
                   "The neck of this run's human body model at the start, from the side, "
                   "facing left. Each dot is the middle of a ligament of the chart, in its "
                   "bar's colour. Ligaments at the back of the neck are stretched when the "
                   "head swings forward.")


# --- chest --------------------------------------------------------------------------
def chest_deflection_sketch(store: Optional[dict], figure: Optional[dict]
                            ) -> Optional[html.Div]:
    """Side view of the rib cage with the two points whose distance is the deflection."""
    layout = body_layout(store)
    points = layout.get("points") or {}
    lines = trace_colors(figure)
    if not lines or "sternum_mid" not in points or "chest_spine_reference" not in points:
        return None
    ribs = [r["side"] for r in (layout.get("ribs") or {}).values()]
    spine = [v["outline"] for v in _vertebrae(layout, lambda level: level[0] == "T")]
    sternum = (layout.get("sternum") or {}).get("side")
    shapes = ribs + spine + ([sternum] if sternum else [])
    if not shapes:
        return None
    width, height = 320, 280
    frame = Frame([tuple(p) for s in shapes for p in s], (15, 15, width - 30, height - 30),
                  side_flip(layout))
    out = [frame.shape(s, opacity=0.55) for s in ribs]
    out += [frame.shape(s) for s in spine + ([sternum] if sternum else [])]
    front = frame.px(*_view(points["sternum_mid"], "side"))
    back = frame.px(*_view(points["chest_spine_reference"], "side"))
    color = lines[0][1]
    out.append(arrow(front, back, color, 2.5, both=True))
    out += [dot(*front, color), dot(*back, color)]
    out.append(text(front[0], front[1] - 10, "mid-sternum", 10, "middle", color))
    out.append(text(back[0], back[1] - 10, "T8 vertebra", 10, "middle", color))
    return _sketch(out, width, height,
                   "The chest of this run's human body model at the start, from the side, "
                   "facing left. The chest compression is how much the distance between the "
                   "middle of the breastbone and the T8 vertebra shortens.")


def ribs_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Front view of the rib cage; each rib of the chart in its side's colour, the
    darker the higher its value."""
    layout = body_layout(store)
    ribs = layout.get("ribs") or {}
    if not ribs:
        return None
    sign = left_sign(layout)
    sternum = (layout.get("sternum") or {}).get("front")
    shapes = [[_view((0, p[0], p[1]), "front", sign) for p in r["front"]]
              for r in ribs.values() if r.get("front")]
    if not shapes:
        return None
    width, height = 320, 300
    frame = Frame([p for s in shapes for p in s], (15, 25, width - 30, height - 45))

    def front(outline: Sequence[Sequence[float]]) -> List[Point]:
        return [_view((0, p[0], p[1]), "front", sign) for p in outline]

    bars = _bars(figure)
    values: Dict[str, Tuple[str, float]] = {}            # rib part -> (colour, value)
    top = max([v for _n, _c, vals, _t in bars for v in vals.values()] or [0.0])
    for name, color, vals, _trace in bars:
        side = "L" if "left" in name.lower() else "R" if "right" in name.lower() else None
        for category, value in vals.items():
            number = re.search(r"\d+", category)
            if side and number:
                part = next((p for p in ribs if re.search(rf"-R{number.group()}-", p)
                             and p.endswith(side)), None)
                if part:
                    values[part] = (color, value)
    out = []
    for part, rib in ribs.items():
        if not rib.get("front"):
            continue
        if part in values:
            color, value = values[part]
            out.append(frame.shape(front(rib["front"]), color, _shade(value, top), color, 0.6))
        else:
            out.append(frame.shape(front(rib["front"]), opacity=0.8))
    if sternum:
        out.append(frame.shape(front(sternum)))
    out.append(text(18, 14, "occupant's right", 10))
    out.append(text(width - 18, 14, "occupant's left", 10, "end"))
    if values:
        words = ("The rib cage of this run's human body model at the start, from the front. "
                 "Each rib of the chart has its side's colour; the darker, the higher its "
                 "value.")
    else:
        words = ("The rib cage of this run's human body model at the start, from the front. "
                 "The number of broken ribs is estimated from the strain of every rib "
                 "drawn here.")
    return _sketch(out, width, height, words)


# --- pelvis and bones ---------------------------------------------------------------
def pelvis_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side view of the pelvis with the measuring point."""
    layout = body_layout(store)
    point = (layout.get("points") or {}).get("pelvis")
    bones = layout.get("bones") or {}
    pelvis = [b["side"] for name, b in bones.items() if name.startswith("PE-")]
    pelvis += [v["outline"] for v in _vertebrae(layout, lambda level: level[0] == "L"
                                                 or level == "Sacrum")]
    lines = trace_colors(figure)
    if not point or not pelvis or not lines:
        return None
    width, height = 300, 260
    frame = Frame([tuple(p) for s in pelvis for p in s] + [_view(point, "side")],
                  (20, 20, width - 40, height - 40), side_flip(layout))
    out = [frame.shape(s, opacity=0.7) for s in pelvis]
    centre = frame.px(*_view(point, "side"))
    out.append(dot(*centre, lines[0][1], 6))
    out.append(text(centre[0] + 9, centre[1] + 4, "hip joint centre", 10, "start",
                    lines[0][1]))
    return _sketch(out, width, height,
                   "The pelvis and lower spine of this run's human body model at the start, "
                   "from the side, facing left. The acceleration is measured at the dot, "
                   "between the two hip joints.")


def bones_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side views of the bones of a strain chart, one per body side, each bone in the
    bar colour, the darker the higher its strain."""
    from GUI.layout.pages.restraint_page import _bone_label

    layout = body_layout(store)
    bones = layout.get("bones") or {}
    bars = _bars(figure)
    if not bones or not bars:
        return None
    _name, color, values, _trace = bars[0]
    top = max(values.values()) if values else 0.0
    charted = {name: values[_bone_label(name)] for name in bones
               if _bone_label(name) in values}
    if not charted or not top:
        return None
    families = {name[:3] for name in charted}
    sides = sorted({name.rsplit("-", 1)[-1] for name in charted})
    panel, height = 230, 300
    flip = side_flip(layout)
    out = []
    for index, side in enumerate(sides):
        drawn = [name for name in bones
                 if name.rsplit("-", 1)[-1] == side and name[:3] in families]
        frame = Frame([tuple(p) for n in drawn for p in bones[n]["side"]],
                      (index * panel + 15, 30, panel - 30, height - 45), flip)
        for name in drawn:
            if name in charted:
                out.append(frame.shape(bones[name]["side"], value_color(charted[name], top)))
            else:
                out.append(frame.shape(bones[name]["side"], opacity=0.6))
        title = {"L": "Left side", "R": "Right side"}.get(side, "")
        if title:
            out.append(text(index * panel + panel / 2, 16, title, 10, "middle"))
    return html.Div([svg_image(out, panel * len(sides), height),
                     value_legend(top, "%"),
                     caption("These bones of this run's human body model at the start, from "
                             "the side, facing left, coloured by their strain in the chart "
                             "(the bar). Bones without a bar are pale.")])


# --- airbags ------------------------------------------------------------------------
def airbag_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side and front view of the occupant and the airbags of the cockpit."""
    layout = body_layout(store)
    bags = layout.get("airbags") or {}
    if not bags:
        return None
    colors = {name: color for name, color, _t in trace_colors(figure)}
    sign = left_sign(layout)
    body = []
    for key in ("head", "sternum"):
        if layout.get(key):
            body.append(layout[key])
    body += [r for r in (layout.get("ribs") or {}).values()]
    body += [b for n, b in (layout.get("bones") or {}).items() if n[:3] in ("PE-", "LX-")]
    panel, height = 260, 280
    out = []
    for index, (view, title) in enumerate((("side", "From the side, facing left"),
                                           ("front", "From the front"))):
        def flat(outline):
            return [(p[0] * (sign if view == "front" else 1.0), p[1]) for p in outline]

        shapes = [flat(b[view]) for b in body if b.get(view)]
        bag_shapes = {n: flat(b[view]) for n, b in bags.items() if b.get(view)}
        points = [p for s in shapes for p in s] + [p for s in bag_shapes.values() for p in s]
        if not points:
            continue
        frame = Frame(points, (index * panel + 10, 26, panel - 20, height - 40),
                      side_flip(layout) if view == "side" else 1.0)
        out.append(text(index * panel + panel / 2, 14, title, 10, "middle"))
        out += [frame.shape(s, opacity=0.5) for s in shapes]
        for name, shape in bag_shapes.items():
            color = colors.get(name)
            out.append(frame.shape(shape, color or FABRIC_FILL, 0.55, color or "#8a99a8", 1))
        for name, shape in bag_shapes.items():            # names on top of every bag
            pixels = [frame.px(*p) for p in shape]
            x = sum(a for a, _b in pixels) / len(pixels)
            y = sum(b for _a, b in pixels) / len(pixels)
            out.append(text(x, y + 4, name, 10, "middle", "#222222"))
    if not out:
        return None
    items = [(name, colors.get(name, FABRIC_FILL)) for name in bags]
    return _sketch(out, 2 * panel, height,
                   "The occupant and the airbags of this run at the start (folded or flat, "
                   "as the model holds them before they inflate), in the colours of their "
                   "lines.", items)


#: Sketch builders by kind, as named in the page's ``_graph(..., sketch=kind)``.
BUILDERS: Dict[str, Callable[[Optional[dict], Optional[dict]], Optional[html.Div]]] = {
    "head": head_sketch,
    "neck_loads": neck_loads_sketch,
    "neck_points": neck_points_sketch,
    "neck_vertebrae": bones_sketch,
    "neck_ligaments": neck_ligaments_sketch,
    "chest_deflection": chest_deflection_sketch,
    "ribs": ribs_sketch,
    "pelvis": pelvis_sketch,
    "bones": bones_sketch,
    "airbag": airbag_sketch,
}
