"""Restraint-system analysis page (v1: VIVA+ HBM injury criteria).

Written for two audiences:

* everyone - a plain-language summary with traffic-light risk cards, an
  "injury risk by severity (AIS)" chart and an occupant-motion animation;
* engineers - per-region time histories, limits with sources and a table
  of every computed value.
"""

import json
import math
import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

import dash_bootstrap_components as dbc
import numpy as np
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, ctx, dcc, html, no_update, register_page
from dash.exceptions import PreventUpdate
from plotly.colors import sample_colorscale

from restraint_system_analysis.hbm import METADATA_ROWS, read_dynasaur_csv
from restraint_system_analysis.hbm_criteria import (
    BELT,
    HEAD,
    LOWER,
    MOTION,
    NECK,
    QUALITY,
    THORAX,
    VEHICLE_REFERENCE,
)
from restraint_system_analysis.body_layout import BODY_LAYOUT_JSON
from restraint_system_analysis.knee_ligaments import KNEE_CSV, ligament_labels
from restraint_system_analysis.neck_ligaments import read_ligament_table
from restraint_system_analysis.quality import ENERGY_LABELS
from restraint_system_analysis.hbm_model import load_hbm_dictionary
from restraint_system_analysis import model_check, model_requirements, sampling
from restraint_system_analysis.seatbelt import (
    BELT_EXTRA_CSV,
    BELT_SECTIONS_CSV,
    BELT_LAYOUT_JSON,
    cumulative_limiter_energy,
)
from restraint_system_analysis.airbag import AIRBAG_CSV, read_series_csv
from restraint_system_analysis.project_results import ANALYSIS_VERSION
from GUI.layout.pages import restraint_style as style
from GUI.layout.pages import body_sketches as sketches
from GUI.layout.pages import energy_view
from GUI.layout.pages import run_settings_view as settings_view
from GUI.layout.Plots.signal_plots import find_measurement_pairs, read_csv_data
from GUI.layout.pages.whiplash_page import SECTION_BUTTON_STYLE, SECTION_DOT_STYLE
from restraint_system_analysis.reference_values import (
    AIS_DESCRIPTIONS,
    BRIC_LIMITS,
    CHEST_DEFLECTION_LIMITS,
    FEMUR_LIMITS,
    HIC15_LIMITS,
    HIC_RISK_LOGNORMAL,
    NECK_LIMITS,
    NIC_LIMITS,
    QUALITY_LIMITS,
    DEFAULT_OCCUPANT_AGE,
    BAND_MEANINGS,
    SOURCE_URLS,
    SOURCES,
    Limit,
    hic_risk,
)

RESTRAINT_PAGE_PATH = "/restraint"
RESTRAINT_RESULTS_STORE_ID = "restraint-hbm-results"
RESTRAINT_BUTTON_ID = "restraint-system-analysis-button"
RESTRAINT_STATUS_ID = "restraint-analysis-status"
#: Page-only sections (no Dynasaur region of their own: the spine values come
#: from the LOWER region, the airbag values from abstat/rcforc read directly).
SPINE, AIRBAG = "SPINE", "AIRBAG"
SECTION_IDS = {
    "overview": "restraint-overview-section",
    "simulation": "restraint-simulation-section",
    MOTION: "restraint-motion-section",
    HEAD: "restraint-head-section",
    NECK: "restraint-neck-section",
    THORAX: "restraint-thorax-section",
    SPINE: "restraint-spine-section",
    LOWER: "restraint-lower-section",
    BELT: "restraint-belt-section",
    AIRBAG: "restraint-airbag-section",
    QUALITY: "restraint-quality-section",
    "details": "restraint-details-section",
}
SECTION_LABELS = {
    "overview": "Summary",
    "simulation": "Simulation",
    MOTION: "Occupant motion",
    HEAD: "Head",
    NECK: "Neck",
    THORAX: "Chest",
    SPINE: "Spine",
    LOWER: "Lower body",
    BELT: "Seatbelt",
    AIRBAG: "Airbags",
    QUALITY: "Simulation quality",
    "details": "Engineering details",
}
LIMIT_COLORS = style.LIMIT_COLORS
AIS_COLORS = style.AIS_COLORS
#: Traffic light: (upper bound of probability, label, bootstrap colour).
RISK_BANDS = ((0.10, "Low", "success"), (0.50, "Medium", "warning"),
              (1.01, "High", "danger"))
G = 9.80665
INDICATIVE_NOTE = (
    "Regulatory and Euro NCAP limits are Hybrid III 50M (crash-test dummy) limits "
    "and are shown for the human body model as indicative values only. VIVA+ risk "
    "functions are the primary HBM measure where available."
)
#: Legend below the chart, anchored to the bottom edge of the figure (not to the
#: plot area): a legend placed at a fraction below the plot area landed on the
#: x-axis title whenever the chart height changed.
GRAPH_LAYOUT = dict(
    legend=dict(orientation="h", yref="container", yanchor="bottom", y=0,
                xanchor="left", x=0),
    margin=dict(l=60, r=20, t=50, b=80),
)

PROGRESS_OVERLAY_ID = "restraint-progress-overlay"
_OVERLAY_HIDDEN = {"display": "none"}
_OVERLAY_SHOWN = {
    "alignItems": "center", "backgroundColor": style.OVERLAY_BACKDROP,
    "display": "flex", "inset": "0", "justifyContent": "center",
    "position": "fixed", "zIndex": 2000,
}


def progress_overlay() -> html.Div:
    """Full-screen progress card shown while the analysis runs (any page)."""
    return html.Div([
        dcc.Interval(id="restraint-progress-interval", interval=800),
        html.Div(dbc.Card(dbc.CardBody([
            html.H4("Restraint system analysis running", className="mb-3"),
            dbc.Progress(id="restraint-progress-bar", value=0, striped=True,
                         animated=True, style={"height": "22px"}, className="mb-3"),
            html.Div(id="restraint-progress-message", className="mb-1"),
            html.Div(id="restraint-progress-elapsed", className="text-muted small"),
        ]), style={"maxWidth": "560px", "width": "90%"}),
            id=PROGRESS_OVERLAY_ID, style=_OVERLAY_HIDDEN),
    ])


# --- Layout helpers -----------------------------------------------------------
def _button(key: str) -> html.Button:
    """Section button, same look as the whiplash page."""
    color = style.SECTION_COLORS[key.lower()]
    return html.Button(
        [html.Span(className="whiplash-section-dot",
                   style=dict(SECTION_DOT_STYLE, backgroundColor=color)),
         SECTION_LABELS[key]],
        id=f"restraint-{key.lower()}-button",
        className="whiplash-section-button",
        n_clicks=0,
        style=SECTION_BUTTON_STYLE,
    )


# Circled "i" (outline circle, rounded stem with a curl), drawn as SVG.
_INFO_SVG = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>"
    "<circle cx='12' cy='12' r='10.2' fill='none' stroke='%236c757d' stroke-width='1.8'/>"
    "<circle cx='12.2' cy='7.2' r='1.7' fill='%236c757d'/>"
    "<path d='M9.9 11.6 Q11.6 10 12.3 11.4 L12.3 16.4 Q12.3 17.9 14.2 16.8' fill='none' "
    "stroke='%236c757d' stroke-width='2.6' stroke-linecap='round' stroke-linejoin='round'/>"
    "</svg>")


def _info(text, icon_id: str, tip_id: Optional[str] = None,
          placement: str = "right", wide: bool = False) -> html.Span:
    """An (i) icon; hovering it shows ``text`` (extra explanation, kept out of sight).

    ``tip_id`` names the tooltip so a callback can fill its text."""
    tip_kwargs = {"id": tip_id} if tip_id else {}
    return html.Span([
        html.Img(src=_INFO_SVG, id=icon_id, alt="More information",
                 style={"width": "0.95em", "height": "0.95em", "cursor": "help",
                        "verticalAlign": "-0.1em"}),
        dbc.Tooltip(text, target=icon_id, placement=placement,
                    # Bootstrap caps the tooltip body at 200 px unless this variable is set
                    style={"maxWidth": "520px" if wide else "420px", "textAlign": "left",
                           **({"--bs-tooltip-max-width": "440px"} if wide else {})},
                    **tip_kwargs),
    ], className="ms-2", style={"fontSize": "1rem", "fontWeight": "normal"})


#: Every chart made by :func:`_graph`; each is hidden while its figure has no data.
GRAPH_IDS: List[str] = []


#: Charts whose (i) tooltip also shows a sketch of where the plotted quantity is:
#: ``{graph id: kind}``: "belt", "spine", "knee" or a kind of ``body_sketches.BUILDERS``.
SKETCH_GRAPH_IDS: Dict[str, str] = {}


def _graph(graph_id: str, caption: str = "", height: Optional[str] = None,
           sketch: Union[bool, str] = False) -> html.Div:
    """A chart; its caption sits behind an (i) icon in the top-left corner.
    The chart is hidden while it has no data (see ``hide_empty_charts``).
    ``sketch``: the tooltip also shows where the chart's lines are: True in the belt
    system (:func:`_belt_sketch`), "spine" / "knee" or a kind of
    ``body_sketches.BUILDERS`` in the body.

    ``height`` fixes the chart height (e.g. "450px"): a responsive chart in a
    container without a height can otherwise collapse and draw over the content
    below it."""
    GRAPH_IDS.append(graph_id)
    extra = {"style": {"height": height}} if height else {}
    children = [dcc.Graph(id=graph_id, figure=go.Figure(), **extra,
                          config=style.graph_config(graph_id.replace("restraint-", "hive_")))]
    if not caption:
        return html.Div(children, id=f"{graph_id}-box", className="mb-3")
    # the icon sits in a narrow left margin, level with the chart title
    text = caption
    if sketch:
        SKETCH_GRAPH_IDS[graph_id] = sketch if isinstance(sketch, str) else "belt"
        text = [caption, html.Div(id=f"{graph_id}-sketch", className="mt-2")]
    children.append(html.Div(_info(text, f"{graph_id}-info", wide=bool(sketch)), className="ms-0",
                             style={"position": "absolute", "top": "10px", "left": "-6px",
                                    "zIndex": 5}))
    return html.Div(children, id=f"{graph_id}-box",
                    style={"position": "relative", "paddingLeft": "20px"}, className="mb-3")


def _plain(text: str) -> str:
    """Plain-words explanation; shown in the tooltip of a section title."""
    return text


def _heading(title: str, info, key: str, tip_id: Optional[str] = None,
             level=html.H3):
    """A section title with an (i) icon that shows a plain-words explanation."""
    return level([title, _info(info, f"restraint-info-{key}", tip_id)])


def _ais_explainer() -> dbc.Accordion:
    rows = [html.Tr([html.Td(f"AIS {level}"), html.Td(name), html.Td(example)])
            for level, (name, example) in AIS_DESCRIPTIONS.items()]
    return dbc.Accordion([dbc.AccordionItem([
        html.P("Doctors grade injuries on the Abbreviated Injury Scale (AIS) from 1 "
               "(minor) to 6 (maximal). 'AIS 3+' means an injury of grade 3 or worse. "
               "The percentages on this page are the estimated chance that such an "
               "injury happens in this crash."),
        dbc.Table([html.Thead(html.Tr([html.Th("Grade"), html.Th("Severity"),
                                       html.Th("Examples")])),
                   html.Tbody(rows)], size="sm", bordered=True),
    ], title="What is AIS? (injury severity scale)")], start_collapsed=True,
        className="mb-3")


layout = html.Div([
    html.H2("Restraint system analysis — injury assessment"),
    html.Div([
        html.Div(id=RESTRAINT_STATUS_ID, className="text-muted",
                 style={"flex": "1 1 320px", "minWidth": 0, "overflowWrap": "anywhere"}),
        html.Div([
            dbc.Button("Load example results", id="restraint-load-example",
                       color="secondary", outline=True, size="sm",
                       title="Pre-computed VIVA+ frontal crash (no simulation needed)"),
            dbc.Button("HIVE workspace", href="/project", color="secondary", outline=True,
                       size="sm",
                       title="Your studies and the simulations HIVE has analysed"),
            dbc.Button("Compare with…", id="restraint-compare", color="secondary",
                       outline=True, size="sm",
                       title="Compare these results with another analysed simulation"),
        ], style={"flex": "0 0 auto", "whiteSpace": "nowrap", "display": "flex",
                  "flexWrap": "wrap", "gap": "6px"}),
    ], style={"alignItems": "center", "display": "flex", "flexWrap": "wrap", "gap": "8px"},
        className="mb-3"),
    html.Div([_button(key) for key in SECTION_IDS], className="mb-3"),
    html.Div([
        _heading("Summary", "This page estimates how likely the occupant (the human body "
               "model in the simulation, named at the top of the page) is to be injured "
               "in this simulated frontal crash. Green means a low chance, orange a medium "
               "chance and red a high chance of the injury named on the card.", "summary"),
        html.Div(id="restraint-summary-cards"),
        _ais_explainer(),
        _graph("restraint-ais-graph", height="460px", caption=
               "Each bar is the estimated chance of an injury of at least the given "
               "severity. The bar colour shows the severity, from light blue (AIS 1+, "
               "minor) to dark purple (AIS 4+, severe). The shaded background shows the "
               "risk level: green < 10 %, orange 10-50 %, red > 50 %. Each body region "
               "is its own group, e.g. 'Head (HIC)' next to 'Brain (DAMAGE)'; a "
               "group is missing when its value could not be assessed. Drag to pan, "
               "scroll on the axis or use the toolbar to zoom."),
        _heading("How the occupant was stopped", energy_view.HELP, "energy", level=html.H4),
        html.Div(id="restraint-energy-text"),
        html.Div([
            dcc.RadioItems(
                id="restraint-energy-unit", value=energy_view.KJ, inline=True,
                inputStyle={"marginRight": "6px", "marginLeft": "12px"},
                options=[energy_view.KJ, energy_view.PERCENT]),
            _graph("restraint-energy-graph", height="460px"),
            html.Details([
                html.Summary("Show details"),
                _graph("restraint-energy-window-graph", energy_view.WORK_HELP),
                html.Div(id="restraint-energy-table"),
            ], className="mb-3"),
        ], id="restraint-energy-charts"),
        _heading("Compared with crash-test dummy limits", INDICATIVE_NOTE, "dummy",
                 level=html.H4),
        html.Div(id="restraint-overview-table"),
        html.H4("What could not be assessed"),
        html.Div(id="restraint-unavailable"),
    ], id=SECTION_IDS["overview"]),
    html.Div([
        _heading("Simulation", "What was simulated: the crash, the belt, the airbags and "
                 "the run itself, read from this run's keyword files and d3hsp. Each row "
                 "says which keyword its value comes from.", "simulation"),
        html.Div(id="restraint-simulation-settings"),
    ], id=SECTION_IDS["simulation"], style={"display": "none"}),
    html.Div([
        _heading("Occupant motion", "A side view of the occupant's skeleton during the crash, drawn from "
               "the simulation. Press play or drag the slider to see how the head, "
               "spine, arm and leg move.", "motion"),
        dcc.RadioItems(
            id="restraint-motion-frame", value="vehicle", inline=True,
            inputStyle={"marginRight": "6px", "marginLeft": "12px"},
            options=[{"label": "Seen from inside the car", "value": "vehicle"},
                     {"label": "Seen from the road (global coordinates)",
                      "value": "global"}]),
        _graph("restraint-motion-graph",
               "Points are anatomical landmarks of the human body model (history "
               "nodes named in the HBM dictionary). "
               "x: fore-aft position, z: height, both in mm. 'Inside the car' "
               "subtracts the motion of a vehicle-body node, so you see how the "
               "occupant moves relative to the seat and belt."),
    ], id=SECTION_IDS[MOTION], style={"display": "none"}),
    html.Div([
        _heading("Head", "", "head", tip_id="restraint-head-plain"),
        html.Div(id="restraint-head-metrics"),
        _graph("restraint-head-risk-graph",
               "The curves show how the chance of head injury grows with HIC "
               "(NHTSA risk curves). The solid grey line is this crash. Background: "
               "green below 500 (Euro NCAP best rating), orange 500-700, red above "
               "700 (fails FMVSS 208 and Euro NCAP). A limit is not "
               "the point where injury becomes certain: it is the value regulators "
               "accept as low enough risk (about 11 % chance of a serious head "
               "injury at HIC 700). The risk keeps rising above the limit and gets "
               "close to, but never exactly, 100 %.", sketch="head"),
        _graph("restraint-head-acceleration-graph",
               "How hard the head was accelerated over time, in g (1 g = gravity). "
               "HIC is computed from this curve.", sketch="head"),
        _graph("restraint-head-omega-graph",
               "How fast the head rotated. Fast rotation strains the brain; BrIC "
               "and the VIVA+ DAMAGE metric are computed from this.", sketch="head"),
    ], id=SECTION_IDS[HEAD], style={"display": "none"}),
    html.Div([
        _heading("Neck", "", "neck", tip_id="restraint-neck-plain"),
        html.Div(id="restraint-neck-metrics"),
        _graph("restraint-neck-loads-graph",
               "Force and bending moment between head and neck at the skull base "
               "(occipital condyles). Measured: the neck load cell of the simulation "
               "(two cross sections summed). Calculated: from the head's motion and "
               "mass (Newton-Euler); it cannot see contact on the head (airbag, chin "
               "on chest), so it is indicative only and too high while the head hits "
               "something. Nij combines both against the FMVSS 208 intercepts "
               "(tension 6806 N, compression 6160 N, flexion 310 Nm, extension 135 Nm); "
               "Nij above 1 fails FMVSS 208.", sketch="neck_loads"),
        _graph("restraint-neck-nic-graph",
               "NIC = 0.2 × relative acceleration + relative velocity² between the "
               "upper back (T1) and the head (Bostrom 1996). Dashed lines: Euro NCAP "
               "rear-impact limits (green: higher performance, orange: lower "
               "performance; Rear Impact Protocol v1.2, high severity pulse). NIC was "
               "developed for rear impacts, so in a frontal crash it is indicative only.",
               sketch="neck_points"),
        _graph("restraint-neck-acceleration-graph",
               "Fore-aft acceleration of the head and the upper back (T1 vertebra).",
               sketch="neck_points"),
        _graph("restraint-neck-vertebra-graph",
               "Stretch of the outer (cortical) bone of each neck vertebra, C1 at the top. "
               "Bars: 99th percentile of the element strains (robust), diamonds: the "
               "highest single element. As in the VIVA+ post-processing "
               "(21_neck_vertebrae_strains.def); there is no injury risk function for "
               "them in the human body model.", sketch="neck_vertebrae"),
        _heading("Neck ligaments", "", "neck-ligament", tip_id="restraint-neck-ligament-plain", level=html.H4),
        _graph("restraint-neck-ligament-graph",
               "Bars: highest stretch of each ligament during the crash (median over the "
               "ligament's elements, as in the whiplash module). Shaded band: range of "
               "stretch at which such ligaments tore in laboratory tests (Yoganandan 2000 "
               "for C2-T1, Mattucci for the upper neck). Diamond: the most stretched single "
               "element (diamonds far to the right are cut off; see the table). Green: "
               "below the band, orange: inside it, red: above it.", sketch="neck_ligaments"),
        html.Div(id="restraint-neck-ligament-table"),
    ], id=SECTION_IDS[NECK], style={"display": "none"}),
    html.Div([
        _heading("Chest", "", "thorax", tip_id="restraint-thorax-plain"),
        html.Div(id="restraint-thorax-metrics"),
        _graph("restraint-thorax-nfr-graph",
               "Chance of the number of broken ribs. 1 broken rib is AIS 1, 2 ribs "
               "AIS 2, 3 or more ribs AIS 3 (serious).", sketch="ribs"),
        _graph("restraint-thorax-deflection-graph",
               "How much the chest was compressed (breastbone towards the spine) "
               "over time, with crash-test dummy limits.", sketch="chest_deflection"),
        _graph("restraint-thorax-rib-strain-graph",
               "Highest stretch of the bone in each rib. Higher strain means a "
               "higher chance that the rib breaks.", sketch="ribs"),
        _graph("restraint-thorax-rib-risk-graph",
               "Chance that each rib breaks (Larsson 2021) at the occupant age set in "
               "the model (*PARAMETER AGE).", sketch="ribs"),
    ], id=SECTION_IDS[THORAX], style={"display": "none"}),
    html.Div([
        _heading("Spine", "", "spine", tip_id="restraint-spine-plain"),
        html.Div(id="restraint-spine-metrics"),
        _graph("restraint-spine-graph",
               "Force through each disc of the upper/middle back (thoracic spine). "
               "Positive: the spine is pulled apart, negative: it is compressed. There "
               "is no injury limit for these forces in the human body model.", sketch="spine"),
    ], id=SECTION_IDS[SPINE], style={"display": "none"}),
    html.Div([
        _heading("Lower body", "", "lower", tip_id="restraint-lower-plain"),
        html.Div(id="restraint-lower-metrics"),
        _graph("restraint-lower-pelvis-graph",
               "How hard the pelvis was accelerated, in g (pelvis history node, "
               "CFC 1000). The peak is in the Lower body summary card.", sketch="pelvis"),
        _graph("restraint-lower-knee-graph",
               "Highest stretch of each knee ligament since the start of the run, left and "
               "right. Bars: mean of the ligament's springs; diamonds: its most stretched "
               "spring. Elongation (deforc) over the distance of the spring's ends at the "
               "start. A ligament that only shortens has no bar. VIVA+ has no injury risk "
               "function for the knee ligaments, so there is no limit.", sketch="knee"),
        _graph("restraint-lower-knee-time-graph",
               "Stretch of each knee ligament over time (mean of its springs), one panel "
               "per ligament; negative: shorter than at the start.", height="620px",
               sketch="knee"),
        _graph("restraint-lower-bone-graph",
               "Stretch of the outer (cortical) bone of the pelvis and leg bones, left "
               "and right. Bars: 99th percentile of the element strains (robust), "
               "diamonds: the highest single element (one element, often at a contact; "
               "diamonds far above the bars are cut off, hover shows the value); as in "
               "the VIVA+ post-processing (92_Strain_Cortical_Bones.def). The femur "
               "fracture risk uses the bar value (Schubert 2021).", sketch="bones"),
    ], id=SECTION_IDS[LOWER], style={"display": "none"}),
    html.Div([
        _heading("Seatbelt", "", "belt", tip_id="restraint-belt-plain"),
        html.Div(id="restraint-belt-metrics"),
        _graph("restraint-belt-layout-graph",
               "The belt system of this run at the start of the simulation, from its "
               "keywords: 1D belt elements (lines), 2D belt webbing (filled), the "
               "retractor, slip rings (D-ring, buckle ...), anchor elements, load-limiter "
               "springs and the measuring elements whose forces are shown below. The "
               "grey stick figure is the occupant at the first output time (landmark "
               "nodes, nodout). Left: front view as seen from in front of the occupant "
               "(the model y axis is reversed when the occupant faces -x), right: side "
               "view. Names of the slip rings, retractor and anchor are written on the "
               "chart; hover a marker for the name of a measuring element or load "
               "limiter. Axes in mm, in the model's coordinates.",
               height="620px"),
        html.H4("Retractor and pretensioner", className="mt-3"),
        _graph("restraint-belt-retractor-graph",
               "Belt pulled into (negative) or paid out of (positive) the retractor. The "
               "pretensioner fires at the time set in the model (*ELEMENT_SEATBELT_"
               "PRETENSIONER and its sensors); the pull-in is counted from there, so "
               "slack wound in while the occupant settles is left out.", sketch=True),
        html.H4("Belt forces", className="mt-3"),
        _graph("restraint-belt-force-graph",
               "Tension along the belt, from the retractor to the anchor: the retractor "
               "force, the standard measuring elements, both sides of the buckle tongue "
               "(sbtout ring force) and the anchor element. The anchors are the belt ends "
               "that do not continue through a slip ring (fixed element ids can be set in "
               "the belt dictionary, 'anchors'). The dashed line is the nominal level of "
               "the main load limiter (from its curve in the model); a dotted line marks "
               "when the limiter reached it.", sketch=True),
        html.H4("Load limiters", className="mt-3"),
        _graph("restraint-belt-limiter-curve-graph",
               "Limiter force against its pay-out in this run (solid), on top of the "
               "force/pay-out curve defined in the model (dashed). The circle is the "
               "nominal limiter level. A run that stays left of the circle never reached "
               "the limiter level. The legend gives the energy each limiter absorbed "
               "(force × pay-out, the area under its curve). HIVE finds a limiter as a "
               "discrete spring whose part title contains 'limiter', or a retractor "
               "whose loading curve has a knee (fixed ids: belt dictionary, 'limiters').", sketch=True),
        html.H4("Belt sections, from the retractor to the anchor", className="mt-3"),
        _graph("restraint-belt-sections-length-graph",
               "Change of length of each 1D belt section since the start (sum of its "
               "element lengths, sbtout). It grows when webbing is pulled out of the "
               "retractor or slides in through a slip ring, and when the belt stretches.", sketch=True),
        _graph("restraint-belt-sections-slip-graph",
               "The 2D webbing has no length output; instead: how much webbing slid "
               "through the slip ring at its end (sbtout ring slip).", sketch=True),
        _graph("restraint-belt-sections-energy-graph",
               "Internal energy of each belt section. 1D sections: work done on their "
               "elements, force × change of length (sbtout); at a slip ring this also "
               "includes webbing sliding through the ring, not only stretch. 2D webbing: "
               "internal energy of the part (matsum).", sketch=True),
        html.H4("Belt on the occupant", className="mt-3"),
        _graph("restraint-belt-contact-graph",
               "Contact force between the belt and the occupant, as computed by LS-DYNA "
               "for each belt contact (rcforc). It is larger than the tension in any "
               "single belt element: the belt wraps around the chest and pelvis, so the "
               "body carries the tension of the shoulder and the lap belt, on both sides "
               "of each wrap (about 2 × tension × sin(wrap angle / 2) per wrap), plus "
               "friction.", sketch=True),
        html.H4("What could not be assessed"),
        html.Div(id="restraint-belt-unavailable"),
    ], id=SECTION_IDS[BELT], style={"display": "none"}),
    html.Div([
        _heading("Airbags", "", "airbag", tip_id="restraint-airbag-plain"),
        html.Div(id="restraint-airbag-metrics"),
        _graph("restraint-airbag-pressure-graph",
               "Gas pressure inside each airbag (abstat), one line per airbag. When the gas "
               "starts to flow before a bag opens, it is squeezed into the tiny volume of the "
               "folded bag and the pressure can spike. Zoom in to see the inflated bag.",
               height="450px", sketch="airbag"),
        _graph("restraint-airbag-volume-graph",
               "Volume of each airbag (abstat): how far it has inflated.", height="450px",
               sketch="airbag"),
        _graph("restraint-airbag-energy-graph",
               "Internal energy of the gas in each airbag (abstat).", height="450px",
               sketch="airbag"),
        _graph("restraint-airbag-contact-graph",
               "Contact force between each airbag and the whole occupant (rcforc of the "
               "'Occupant to …' contacts). rcforc is often saved less often than "
               "abstat (e.g. every 1 ms), so short peaks may be missed.", height="450px",
               sketch="airbag"),
    ], id=SECTION_IDS[AIRBAG], style={"display": "none"}),
    html.Div([
        _heading("Simulation quality", "Before trusting the injury numbers, check that the simulation itself is "
               "sound. A crash simulation must keep its energy balance: energy that "
               "appears or disappears for numerical reasons (hourglass energy, added "
               "mass) must stay small. The pass/fail limits are those Euro NCAP uses for "
               "human body model simulations (CP 551).", "quality"),
        html.Div(id="restraint-quality-checks"),
        _graph("restraint-quality-energy-graph",
               "Where the crash energy goes: the car's motion (kinetic energy) is turned "
               "into deformation (internal energy). Total energy should follow the work "
               "done on the model without jumps."),
        _graph("restraint-quality-numerical-graph",
               "Numerical energies compared with the internal energy. The dashed line is "
               "10 % of the highest internal energy: hourglass energy must stay below it "
               "(Euro NCAP CP 551). Negative contact sliding energy can point to "
               "contact problems."),
        _graph("restraint-quality-ratio-graph",
               "Energy ratio = total energy / (initial energy + external work). It "
               "should stay close to 1. A peak means energy was created numerically at "
               "that moment (often a contact or an element problem): check the model "
               "at that time. CP 551 gives no limit for it."),
        html.H4("What could not be assessed"),
        html.Div(id="restraint-quality-unavailable"),
    ], id=SECTION_IDS[QUALITY], style={"display": "none"}),
    html.Div([
        html.H3("Engineering details"),
        html.Div(id="restraint-details-files", className="mb-3"),
        html.H4("All computed values"),
        html.Div(id="restraint-details-table"),
        html.H4(["Signal browser", _info(
            "Plot any time history HIVE computed for this run. Pick a group, then one "
            "or more channels; accelerations are shown in g and forces in kN.",
            "restraint-info-signals")], className="mt-4"),
        dbc.Row([
            dbc.Col(dcc.Dropdown(id="restraint-signal-region", clearable=False,
                                 placeholder="Group"), md=3),
            dbc.Col(dcc.Dropdown(id="restraint-signal-channels", multi=True,
                                 placeholder="Channels"), md=9),
        ], className="mb-2"),
        dcc.Graph(id="restraint-signal-graph", figure=go.Figure(),
                  config=style.graph_config("hive_signal"), style={"height": "460px"}),
        dbc.Accordion([dbc.AccordionItem(
            dbc.Table([html.Tbody([html.Tr([html.Td(key), html.Td(text)])
                                   for key, text in SOURCES.items()])],
                      size="sm", bordered=True),
            title="References for limits and risk functions")],
            start_collapsed=True, className="mt-3"),
    ], id=SECTION_IDS["details"], style={"display": "none"}),
])
register_page(__name__, path=RESTRAINT_PAGE_PATH, layout=layout)


# --- Data helpers ------------------------------------------------------------
def _load_status(store: Optional[dict]) -> dict:
    if not store or not store.get("status_json"):
        return {}
    try:
        return json.loads(Path(store["status_json"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _unit_factor(unit: str) -> Tuple[float, str]:
    """Factor and display unit converting model units (mm, ms, kg) for people."""
    unit = unit.strip()
    if unit == "millimeter / millisecond ** 2":
        return 1000.0 / G, "g"
    if unit == "radian / millisecond":
        return 1000.0, "rad/s"
    if unit == "kilogram * millimeter / millisecond ** 2":
        return 1.0, "kN"
    if unit == "millimeter":
        return 1.0, "mm"
    if unit in ("dimensionless", ""):
        return 1.0, ""
    return 1.0, unit


def _signals(store: Optional[dict], region: str,
             pattern: str) -> List[Tuple[str, List[float], List[float], str]]:
    """Return (name, time, values, display unit) for matching visualizations."""
    path = (store or {}).get("region_csvs", {}).get(region)
    if not path or not Path(path).is_file():
        return []
    metadata, values = read_dynasaur_csv(path)
    regex = re.compile(pattern)
    found = []
    for column in range(1, metadata.shape[1]):
        name = str(metadata.iloc[1, column])
        label = str(metadata.iloc[2, column])
        if "time" in label.lower() or not regex.search(name):
            continue
        factor, unit = _unit_factor(str(metadata.iloc[METADATA_ROWS - 1, column]))
        found.append((name,
                      values.iloc[:, column - 1].tolist(),
                      [v * factor for v in values.iloc[:, column].tolist()],
                      unit))
    return found


_ROTATION_NAMES = {"x": "roll (tilting sideways)", "y": "pitch (nodding)",
                   "z": "yaw (turning)"}


def _friendly(name: str) -> str:
    """Readable legend label for a Dynasaur visualization name."""
    match = re.match(r"(.+)_(\d+)_axial$", name)
    if match:
        labels = load_hbm_dictionary().get("beam_set_labels", {}).get(match.group(1), [])
        index = int(match.group(2)) - 1
        level = labels[index] if index < len(labels) else f"#{index + 1}"
        return f"{level} disc"
    match = re.match(r"head_r([xyz])_velocity$", name)
    if match:
        return f"Head {_ROTATION_NAMES[match.group(1)]}"
    return {
        "head_resultant_acceleration_CFC1000": "Head (CFC 1000 filtered)",
        "pelvis_resultant_acceleration_CFC1000": "Pelvis (CFC 1000 filtered)",
        "head_x_acceleration": "Head",
        "T1_x_acceleration": "Upper back (T1 vertebra)",
        "NIC": "NIC",
    }.get(name, name.replace("_", " "))


def _time_figure(series, title: str, y_title: str,
                 colors: Optional[Sequence[str]] = None) -> go.Figure:
    figure = go.Figure()
    for index, (name, time, values, _unit) in enumerate(series):
        line = {"color": colors[index]} if colors else {}
        figure.add_trace(go.Scattergl(x=time, y=values, mode="lines",
                                      name=_friendly(name), line=line))
    unit = series[0][3] if series else ""
    figure.update_layout(title=title, xaxis_title="time [ms]",
                         yaxis_title=f"{y_title} [{unit}]" if unit else y_title,
                         **GRAPH_LAYOUT)
    if not series:
        figure.add_annotation(text="No data available", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _metric_cards(items: Sequence[Tuple[str, Optional[float], str, str]]) -> dbc.Row:
    """Cards of (label, value, unit, plain-language hint)."""
    cards = []
    for label, value, unit, hint in items:
        if value is None:
            text = "n/a"
        elif unit == "%":
            text = f"{100 * value:.0f} %"
        else:
            text = f"{value:.3g} {unit}".strip()
        cards.append(dbc.Col(dbc.Card(dbc.CardBody([
            html.Div(label, className="text-muted small"),
            html.H4(text, className="mb-0",
                    style={"fontFamily": style.NUMERIC_FONT}),
            html.Div(hint, className="small text-muted") if hint else None,
        ]), className="h-100"), md=3, className="mb-2"))
    return dbc.Row(cards, className="mb-3")


def _values(status: dict) -> Dict[str, float]:
    """Stored values. When the output rate makes a value not valid, the value
    itself stays (it is shown flagged, see :func:`_invalid`), but the risks and
    verdicts built on it are removed."""
    merged = dict(status.get("criteria", {}))
    merged.update(status.get("derived", {}))
    bad = sampling.invalid_keys(status)
    return {k: v for k, v in merged.items() if k not in bad or "risk" not in k}


def _invalid(status: dict) -> Dict[str, str]:
    """``{value key: short reason}`` of the values the output rate makes not valid."""
    return sampling.invalid_keys(status, short=True)


def _flagged(text: str, key: str, invalid: Dict[str, str]) -> str:
    """``text`` with a 'not valid' note when ``key`` is not valid."""
    reason = next((r for name, r in invalid.items()
                   if name == key or name.endswith(f"_{key}")), None)
    return f"{text} (not valid: {reason})" if reason else text


#: Overview table row -> stored value key.
_OVERVIEW_KEYS = {"NIC max": "NIC_max", "Chest deflection": "chest_deflection_max",
                  "Nij (load cell)": "Nij", "Nij (from head motion, indicative)": "Nij"}


def _sampling_alert(status: dict) -> Optional[dbc.Alert]:
    """Warn when some criteria are not valid because the output was too coarse."""
    fixes = model_requirements.fixes(status)
    if not fixes:
        return None
    problems = sampling.problems(status)
    names = ", ".join(dict.fromkeys(p.check.name for p in problems))
    head = ([html.B("Some results are not valid: "), names, ". The values are shown, "
             "but no risk or verdict is given for them. "] if names else
            [html.B("Some results could not be assessed. ")])
    return dbc.Alert(head + [
        html.Span("Change the simulation output and run it again:"),
        html.Ul([html.Li([html.Code(fix.keyword), ": ", fix.change,
                          html.Span(f" (needed for {fix.needed_for})",
                                    className="text-muted")])
                 for fix in fixes], className="mb-0 mt-1 small"),
    ], color="warning", className="py-2")


def _list_file_alert(status: dict) -> Optional[dbc.Alert]:
    """What to do when the VIVA+ list file was missing: the simulation is fine."""
    if not model_check.list_file_missing(status):
        return None
    return dbc.Alert([
        html.B("One VIVA+ file is missing. "),
        f"The simulation is fine, but {model_check.NEEDS_LIST} could not be computed. "
        "All other results are not affected. To get them:",
        html.Ol([html.Li(step) for step in model_check.list_file_steps()],
                className="mb-0 mt-1 small"),
    ], color="warning", className="py-2")


def _get(values: Dict[str, float], key: str) -> Optional[float]:
    for name, value in values.items():
        if name == key or name.endswith(f"_{key}"):
            return value
    return None


#: Colour of "not assessed / no limit": the theme's "secondary" is HIVE's accent
#: (salmon red, used for outline buttons), so it would read as "exceeded".
NOT_ASSESSED = "light"


def _badge(text: str, color: str, **kwargs) -> dbc.Badge:
    """A badge; the light "not assessed" one gets dark text and a border."""
    if color == NOT_ASSESSED:
        kwargs["text_color"] = "dark"
        kwargs["className"] = (kwargs.get("className", "") + " border").strip()
    return dbc.Badge(text, color=color, **kwargs)


def _band(probability: Optional[float]) -> Tuple[str, str]:
    if probability is None:
        return "Not assessed", NOT_ASSESSED
    for upper, label, color in RISK_BANDS:
        if probability < upper:
            return label, color
    return RISK_BANDS[-1][1], RISK_BANDS[-1][2]


def _unavailable(status: dict, region: Optional[str] = None) -> html.Div:
    rows = [s for s in status.get("statuses", [])
            if not s.get("available") and (region is None or s.get("region") == region)]
    rows += sampling.status_rows(status, region)
    if not rows:
        return html.Div("All criteria in this section were evaluated.",
                        className="text-success")
    return dbc.Table(
        [html.Thead(html.Tr([html.Th("Region"), html.Th("Criterion"),
                             html.Th("Why / what to add to the simulation")]))]
        + [html.Tbody([html.Tr([html.Td(s["region"].title()), html.Td(s["name"]),
                                html.Td(s["missing_reason"])]) for s in rows])],
        bordered=True, size="sm",
    )


def _limit_badges(row: int, value: Optional[float],
                  limits: Dict[str, Limit]) -> html.Div:
    """Limits as badges: red when exceeded, green when met. Hover explains the
    limit and this run's verdict; a click opens the source in a new tab."""
    badges = []
    for column, (label, limit) in enumerate(limits.items()):
        badge_id = f"restraint-limit-{row}-{column}"
        unit = "" if limit.unit in ("-", "") else f" {limit.unit}".replace("^2", "²")
        if limit.band == "reference":
            color = NOT_ASSESSED
            verdict = ("this run: not evaluated" if value is None
                       else f"this run: {value:.3g}{unit} (for reference only)")
        elif value is None:
            color, verdict = NOT_ASSESSED, ("this run: not evaluated (no value, or not "
                                            "valid because the output was saved too rarely)")
        elif value > limit.value:
            color, verdict = "danger", f"this run: {value:.3g}{unit}, above the limit"
        else:
            color, verdict = "success", f"this run: {value:.3g}{unit}, within the limit"
        meaning = BAND_MEANINGS.get(limit.band, "{value}").format(
            value=f"{limit.value:g}{unit}")
        url = SOURCE_URLS.get(limit.source)
        tip = [html.B(f"{label}: {limit.value:g}{unit}"), html.Br(), meaning, html.Br(),
               html.I(verdict)]
        if limit.note:
            tip += [html.Br(), limit.note]
        tip += [html.Hr(className="my-1"), html.Span(SOURCES.get(limit.source, limit.source),
                                                     className="small")]
        if url:
            tip += [html.Br(), html.B("Click the badge to open the source.",
                                      className="small")]
        text = label if f"{limit.value:g}" in label else f"{label}: {limit.value:g}"
        badge = _badge(text, color, className="me-1 mb-1",
                       style={"cursor": "pointer" if url else "help", "fontSize": "0.85rem"})
        badges.append(html.A(badge, id=badge_id, href=url, target="_blank",
                             rel="noopener noreferrer", style={"textDecoration": "none"})
                      if url else html.Span(badge, id=badge_id))
        badges.append(dbc.Tooltip(tip, target=badge_id, placement="top",
                                  style={"maxWidth": "420px", "textAlign": "left"}))
    return html.Div(badges)


def _rib_figure(values: Dict[str, float], suffix: str, title: str,
                y_title: str, percent: bool = False) -> go.Figure:
    figure = go.Figure()
    sides = style.side_colors()
    for side, label, color in (("L", "left ribs", sides["L"]),
                               ("R", "right ribs", sides["R"])):
        ribs, numbers = [], []
        for rib in range(1, 13):
            value = _get(values, f"TX-Ribcage-R{rib}-Cortical-{side}{suffix}")
            if value is not None:
                ribs.append(f"Rib {rib}")
                numbers.append(100 * value if percent else value)
        if ribs:
            figure.add_trace(go.Bar(x=ribs, y=numbers, name=label,
                                    marker_color=color))
    figure.update_layout(title=title, yaxis_title=y_title, barmode="group",
                         **GRAPH_LAYOUT)
    return figure


# --- Risk summaries ----------------------------------------------------------
def _age(values: Dict[str, float]) -> int:
    """Occupant age of the rib risk: the model's *PARAMETER AGE (stored by the
    analysis); older results stored 25/50/75 years, of which 50 is used."""
    age = values.get("occupant_age")
    return int(round(age)) if age is not None else DEFAULT_OCCUPANT_AGE


def _age_text(values: Dict[str, float]) -> str:
    from_model = values.get("occupant_age_from_model")
    return (f"{_age(values)} years (from the model's *PARAMETER AGE)" if from_model
            else f"{_age(values)} years (HIVE default; the model sets no AGE)")


def _risk_rows(values: Dict[str, float],
               age: Optional[int] = None) -> List[Tuple[str, Dict[str, float]]]:
    """(body-region label, {AIS level: probability}) for the AIS chart."""
    age = _age(values) if age is None else age
    rows = []
    head = {level: _get(values, f"HIC15_risk_{level}") for level in HIC_RISK_LOGNORMAL}
    rows.append(("Head (HIC)", head))
    rows.append(("Brain (DAMAGE)", {
        "AIS1+": _get(values, "DAMAGE_risk_AIS1"),
        "AIS2+": _get(values, "DAMAGE_risk_AIS2"),
        "AIS4+": _get(values, "DAMAGE_risk_AIS4+"),
    }))
    rows.append(("Neck (NIC, whiplash)", {"AIS1+": _get(values, "NIC_risk")}))
    rows.append((f"Chest (broken ribs, {age} y)", {
        f"AIS{level}+": _get(values, f"thorax_risk_AIS{level}+_{age}YO")
        for level in (1, 2, 3)}))
    return [(label, {k: v for k, v in risks.items() if v is not None})
            for label, risks in rows]


def _ais_figure(values: Dict[str, float], age: Optional[int] = None) -> go.Figure:
    rows = _risk_rows(values, age)
    figure = go.Figure()
    for low, high, color in ((0, 10, style.BAND_FILL["low"]),
                             (10, 50, style.BAND_FILL["medium"]),
                             (50, 100, style.BAND_FILL["high"])):
        figure.add_hrect(y0=low, y1=high, fillcolor=color, line_width=0, layer="below")
    for level, color in AIS_COLORS.items():
        x = [label for label, risks in rows if level in risks]
        y = [100 * risks[level] for _label, risks in rows if level in risks]
        if not x:
            continue
        number = int(level[3])
        name = f"{level} {AIS_DESCRIPTIONS[number][0].lower()} or worse"
        figure.add_trace(go.Bar(
            x=x, y=y, name=name, marker_color=color,
            text=[f"{v:.0f} %" for v in y], textposition="outside",
            hovertemplate="%{x}<br>" + name + ": %{y:.1f} %<extra></extra>"))
    figure.update_layout(title="Injury risk by severity (AIS)", barmode="group",
                         dragmode="pan",
                         xaxis=dict(categoryorder="array",
                                    categoryarray=[label for label, _r in rows]),
                         yaxis=dict(title="chance of injury [%]", range=[0, 112]),
                         **GRAPH_LAYOUT)
    return figure


def _summary_card(title: str, probability: Optional[float], headline: str,
                  details: Sequence[str]) -> dbc.Col:
    band, color = _band(probability)
    value = "–" if probability is None else f"{100 * probability:.0f} %"
    return _card(title, band, color, value, headline, details)


def _card(title: str, badge: Optional[str], color: str, value: str, headline: str,
          details: Sequence[str]) -> dbc.Col:
    """A summary card: title with badge, big value, one-line meaning, details."""
    header = [html.B(title)]
    if badge:
        header.append(_badge(badge, color, className="ms-2"))
    text_color = f"text-{color}" if color not in ("", "light") else ""
    return dbc.Col(dbc.Card([
        dbc.CardHeader(html.Div(header)),
        dbc.CardBody([
            html.H2(value, className=f"{text_color} mb-1",
                    style={"fontFamily": style.NUMERIC_FONT}),
            html.Div(headline, className="mb-2"),
            html.Ul([html.Li(d, className="small text-muted") for d in details if d],
                    className="mb-0 ps-3"),
        ]),
    ], color=None if color in ("", NOT_ASSESSED) else color, outline=True,
        className="h-100"), md=6, lg=3, className="mb-3")


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{100 * value:.0f} %"


def _summary_cards(values: Dict[str, float], age: Optional[int] = None,
                   invalid: Optional[Dict[str, str]] = None,
                   labels: Optional[Mapping[str, dict]] = None) -> dbc.Row:
    invalid = invalid or {}
    age = _age(values) if age is None else age
    hic = _get(values, "HIC15")
    hic_text = (_flagged(f"HIC15 = {hic:.0f} (dummy limit 700)", "HIC15", invalid)
                if hic is not None else "HIC15 n/a")
    head_acc = _get(values, "head_peak_resultant_acceleration")
    head_acc_text = (_flagged(f"Peak head acceleration: {head_acc:.0f} g",
                              "head_peak_resultant_acceleration", invalid)
                     if head_acc is not None else "Peak head acceleration n/a")
    expected_ribs = _get(values, f"expected_fractured_ribs_{age}YO")
    pelvis = _get(values, "pelvis_peak_resultant_acceleration")
    pelvis_text = (_flagged(f"Pelvis peak acceleration: {pelvis:.0f} g",
                            "pelvis_peak_resultant_acceleration", invalid)
                   if pelvis is not None else "Pelvis acceleration n/a")
    return dbc.Row([
        _summary_card(
            "Head", _get(values, "HIC15_risk_AIS3+"),
            "chance of a serious head injury (AIS 3+, e.g. skull fracture)",
            [hic_text, head_acc_text,
             f"Brain injury AIS 4+ (VIVA+): {_pct(_get(values, 'DAMAGE_risk_AIS4+'))}"]),
        _neck_card(values, invalid),
        _summary_card(
            "Chest", _get(values, f"thorax_risk_AIS3+_{age}YO"),
            f"chance of a serious chest injury (3+ broken ribs, AIS 3+) at age {age}",
            [f"Expected number of broken ribs: {expected_ribs:.1f}"
             if expected_ribs is not None else "Rib fractures n/a",
             f"Occupant age: {_age_text(values)}" if expected_ribs is not None else None,
             f"Chest compression: {_get(values, 'chest_deflection_max') or 0:.0f} mm"]),
        _lower_body_card(values, pelvis_text),
        _spine_card(values),
        _restraint_card(values, labels),
        _airbag_card(values),
        _quality_card(values),
    ])


def _nic_text(values: Dict[str, float], invalid: Dict[str, str]) -> str:
    nic = _get(values, "NIC_max")
    if nic is None:
        return "NIC n/a"
    limits = " / ".join(f"{limit.value:g}" for limit in NIC_LIMITS.values())
    return _flagged(f"NIC = {nic:.0f} m²/s² (Euro NCAP rear-impact limits {limits}; "
                    "indicative in a frontal crash)", "NIC_max", invalid)


def _neck_card(values: Dict[str, float], invalid: Dict[str, str]) -> dbc.Col:
    """Nij (FMVSS 208, frontal) is the verdict; NIC is a rear-impact measure."""
    nij = values.get("Nij")
    nic_risk = _get(values, "NIC_risk")
    nic_line = _nic_text(values, invalid)
    if nij is None or _get(invalid, "Nij"):
        nij_line = (_flagged(_nij_line(values), "Nij", invalid) if nij is not None
                    else _nij_line(values))
        return _summary_card(
            "Neck", nic_risk, "chance of a minor neck injury (AIS 1, whiplash-type, NIC)",
            [nic_line, "NIC is a rear-impact measure: indicative only in a frontal crash",
             _ligament_line(values), nij_line])
    limit = NECK_LIMITS["Nij FMVSS 208"].value
    label, color = ("Within limit", "success") if nij <= limit else ("Over limit", "danger")
    how = ("measured (neck load cell)" if values.get("Nij_method_measured")
           else "calculated from head motion (indicative)")
    return _card("Neck", label, color, f"Nij {nij:.2f}",
                 f"neck force and bending (Nij), {how}; FMVSS 208 limit {limit:g}",
                 [nic_line, f"Minor neck injury from NIC (AIS 1, VIVA+): {_pct(nic_risk)}",
                  _ligament_line(values)])


def _spine_card(values: Dict[str, float]) -> dbc.Col:
    """Thoracic and lumbar spine forces (engineering values, no injury limit)."""
    tension = values.get("spine_beam_max_tension")
    compression = values.get("spine_beam_max_compression")
    lumbar = values.get("lumbar_peak_force")
    peak = max([v for v in (tension, compression) if v is not None], default=None)
    return _card("Spine", "No limit" if peak is not None else None, NOT_ASSESSED,
                 "n/a" if peak is None else f"{peak:.1f} kN",
                 "highest thoracic disc force (no injury limit for the human model)",
                 [f"Thoracic spine: max tension {tension:.1f} kN, max compression "
                  f"{compression:.1f} kN" if tension is not None and compression is not None
                  else "Thoracic spine forces n/a",
                  "Lumbar (L2) n/a" if lumbar is None
                  else f"Lumbar (L2) peak force: {lumbar:.1f} kN"])


def _lower_body_card(values: Dict[str, float], pelvis_line: str) -> dbc.Col:
    """No risk curve for the lower body: judge the femur force against dummy limits."""
    femur = [values[k] for k in ("femur_left_peak_force", "femur_right_peak_force")
             if k in values]
    if not femur:
        return _summary_card("Lower body", None,
                             "no femur load cell, so no verdict for the lower body",
                             [pelvis_line,
                              "Femur forces need load cells in the simulation "
                              "(*DATABASE_CROSS_SECTION + *DATABASE_SECFORC)"])
    peak = max(femur)
    exceeded = [label for label, limit in FEMUR_LIMITS.items() if peak > limit.value]
    if not exceeded:
        label, color = "Within limits", "success"
    elif "FMVSS 208" in exceeded:
        label, color = "Over limit", "danger"
    else:
        label, color = "Near limit", "warning"
    limits = ", ".join(f"{name} {limit.value:g} kN" for name, limit in FEMUR_LIMITS.items())
    return _card("Lower body", label, color, f"{peak:.1f} kN",
                 "peak femur force; no injury risk curve, so compared with "
                 "crash-test dummy limits",
                 [f"Femur limits: {limits}"
                  + (f" (exceeded: {', '.join(exceeded)})" if exceeded else " (all met)"),
                  pelvis_line])


def _limiter_line(values: Dict[str, float]) -> str:
    """One line on the load limiter: nominal level and whether it was reached."""
    level = _get(values, "load_limiter_level")
    peak = _get(values, "load_limiter_peak_force")
    payout = _get(values, "load_limiter_payout")
    if level is None:
        return ("Load limiter: none found in the model" if peak is None
                else f"Load limiter: peak {peak:.2f} kN (no nominal level in the model)")
    if peak is None or _get(values, "load_limiter_reached") is None:
        # results of an analysis before "restraint-4" (level guessed from the curve)
        return (f"Load limiter: {level:.2f} kN (older analysis, estimated from the "
                "retractor force; press \"Analyse again\" for the model's limiter)")
    onset = _get(values, "load_limiter_onset")
    if _get(values, "load_limiter_reached") and onset is not None:
        return (f"Load limiter: {level:.1f} kN level reached at {onset:.0f} ms"
                + (f", pay-out {payout:.0f} mm" if payout is not None else ""))
    return (f"Load limiter: {level:.1f} kN level not reached (peak {peak:.2f} kN"
            + (f", pay-out {payout:.0f} mm" if payout is not None else "") + ")")


def _occupant_text(status: Optional[dict]) -> str:
    """'Occupant model: <name> (<HBM main file>)', from the results of this run."""
    occupant = dict((status or {}).get("occupant", {}))
    name, file = occupant.get("model", ""), occupant.get("file", "")
    if not name and not file:
        return ""
    return "Occupant model: " + (f"{name} ({file})" if name and file else name or file)


def _restraint_card(values: Dict[str, float],
                    labels: Optional[Mapping[str, dict]] = None) -> dbc.Col:
    """Engineering summary of the seatbelt (no injury risk, so no traffic light)."""
    peaks = _role_peaks(values, r"^([a-z]+)_belt_peak_force$")
    role, shoulder = max(peaks, key=lambda item: item[1]) if peaks else ("", None)
    where = str((labels or {}).get(role, {}).get("label", role))
    level = _get(values, "load_limiter_level")
    pull_in = _get(values, "pretensioner_pull_in")
    if shoulder is None and level is None:
        lines = ["No seatbelt outputs in this run (needs *DATABASE_SBTOUT)"]
    else:
        lines = [_limiter_line(values),
                 f"Pretensioner pull-in: {pull_in:.0f} mm" if pull_in is not None
                 else "Pretensioner n/a"]
    return dbc.Col(dbc.Card([
        dbc.CardHeader(html.B("Seatbelt")),
        dbc.CardBody([
            html.H2("n/a" if shoulder is None else f"{shoulder:.2f} kN",
                    className="mb-1", style={"fontFamily": style.NUMERIC_FONT}),
            html.Div(f"highest peak belt force{f' ({where})' if where else ''} "
                     "(engineering value, no injury limit)", className="mb-2"),
            html.Ul([html.Li(line, className="small text-muted") for line in lines],
                    className="mb-0 ps-3"),
        ]),
    ], className="h-100"), md=6, lg=3, className="mb-3")


def _hic_risk_figure(hic: Optional[float]) -> go.Figure:
    figure = go.Figure()
    top = max(2000.0, 1.25 * hic) if hic else 2000.0
    xs = [top * i / 300 for i in range(1, 301)]
    for level, (_mu, _sigma) in HIC_RISK_LOGNORMAL.items():
        figure.add_trace(go.Scatter(
            x=xs, y=[100 * hic_risk(x, level) for x in xs], mode="lines",
            name=f"{level} {AIS_DESCRIPTIONS[int(level[3])][0].lower()} or worse",
            line=dict(color=AIS_COLORS[level], width=3)))
    # Limit zones instead of overlapping vertical labels.
    good = HIC15_LIMITS["Euro NCAP higher"].value
    limit = HIC15_LIMITS["FMVSS 208"].value
    for x0, x1, fill in ((0, good, style.BAND_FILL["low"]),
                         (good, limit, style.BAND_FILL["medium"]),
                         (limit, top, style.BAND_FILL["high"])):
        figure.add_vrect(x0=x0, x1=x1, fillcolor=fill, line_width=0, layer="below")
    # What the limit itself means in terms of risk.
    at_limit = [f"{level}: {100 * hic_risk(limit, level):.0f} %"
                for level in HIC_RISK_LOGNORMAL]
    figure.add_vline(x=limit, line_dash="dot", line_color=style.DANGER)
    figure.add_annotation(
        x=limit, y=100 * hic_risk(limit, "AIS3+"), xanchor="left", ax=40, ay=-60,
        text="Risk at the 700 limit<br>" + "<br>".join(at_limit),
        showarrow=True, arrowcolor=style.DANGER, font=dict(size=11),
        bgcolor=style.ANNOTATION_BG, align="left")
    if hic:
        figure.add_vline(x=hic, line_color=style.NEUTRAL, line_width=2,
                         annotation_text=f"this crash: HIC {hic:.0f}",
                         annotation_position="top left")
        for level in HIC_RISK_LOGNORMAL:
            risk = 100 * hic_risk(hic, level)
            figure.add_trace(go.Scatter(
                x=[hic], y=[risk], mode="markers+text", showlegend=False,
                marker=dict(size=11, color=AIS_COLORS[level],
                            line=dict(color=style.NEUTRAL, width=1)),
                text=[f"{risk:.0f} %"], textposition="middle right"))
    figure.update_layout(title="Head injury risk curves (HIC15)",
                         xaxis_title="HIC15 [-]",
                         yaxis=dict(title="chance of injury [%]", range=[0, 105]),
                         **GRAPH_LAYOUT)
    return figure


def _nfr_figure(values: Dict[str, float], age: int) -> go.Figure:
    """P(at least k broken ribs) with AIS bands."""
    figure = go.Figure()
    xs, ys, colors = [], [], []
    for level in (1, 2, 3):
        probability = _get(values, f"thorax_risk_AIS{level}+_{age}YO")
        if probability is None:
            continue
        xs.append(f"≥ {level} broken rib{'s' if level > 1 else ''}<br>(AIS {level}+)")
        ys.append(100 * probability)
        colors.append(AIS_COLORS[f"AIS{level}+"])
    figure.add_trace(go.Bar(x=xs, y=ys, marker_color=colors,
                            text=[f"{v:.0f} %" for v in ys], textposition="outside"))
    figure.update_layout(title=f"Broken ribs and chest injury severity (age {age})",
                         yaxis=dict(title="chance [%]", range=[0, 112]),
                         showlegend=False, **GRAPH_LAYOUT)
    return figure


def _deflection_figure(store: Optional[dict], status: dict) -> go.Figure:
    figure = go.Figure()
    coordinates = {name: (time, values)
                   for name, time, values, _unit in _signals(store, THORAX, r"_coordinate$")}
    roles = load_hbm_dictionary().get("nodes", {})
    sternum, spine = roles.get("sternum_mid"), roles.get("chest_spine_reference")
    try:
        time = coordinates[f"{sternum}_x_coordinate"][0]
        a = [coordinates[f"{sternum}_{axis}_coordinate"][1] for axis in "xyz"]
        b = [coordinates[f"{spine}_{axis}_coordinate"][1] for axis in "xyz"]
    except KeyError:
        figure.add_annotation(text="No data available", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
        return figure
    distance = [math.sqrt(sum((a[i][k] - b[i][k]) ** 2 for i in range(3)))
                for k in range(len(time))]
    deflection = [distance[0] - d for d in distance]
    figure.add_trace(go.Scatter(x=time, y=deflection, mode="lines",
                                name="Chest compression (mid-sternum to T8)",
                                line=dict(width=3, color=style.SECTION_COLORS["thorax"])))
    for label, limit in CHEST_DEFLECTION_LIMITS.items():
        figure.add_hline(y=limit.value, line_dash="dash",
                         line_color=LIMIT_COLORS.get(limit.band, style.NEUTRAL),
                         annotation_text=f"{label} ({limit.value:g} mm)",
                         annotation_position="top left")
    figure.update_layout(title="Chest compression", xaxis_title="time [ms]",
                         yaxis_title="compression [mm]", **GRAPH_LAYOUT)
    return figure


def _motion_figure(store: Optional[dict], frame: str = "vehicle") -> go.Figure:
    """Side-view stick-figure animation from landmark coordinates."""
    # side view: x and z only (y is also stored, for the belt diagram's front view)
    signals = {name: (time, values)
               for name, time, values, _unit in _signals(store, MOTION, r"_[xz]_coordinate$")}
    reference = {axis: signals.pop(f"{VEHICLE_REFERENCE}_{axis}_coordinate", None)
                 for axis in "xz"}
    relative = frame == "vehicle" and all(reference.values())
    if relative:
        for name, (time_, values_) in list(signals.items()):
            axis = name.rsplit("_", 2)[-2]
            ref = reference[axis][1]
            signals[name] = (time_, [v - (r - ref[0]) for v, r in zip(values_, ref)])
    chains = load_hbm_dictionary().get("motion_chains", {})
    figure = go.Figure()
    if not signals:
        figure.add_annotation(
            text="No motion data. Re-run the analysis to create it.",
            showarrow=False, xref="paper", yref="paper", x=0.5, y=0.5)
        return figure

    def track(node: str, axis: str) -> Optional[List[float]]:
        entry = signals.get(f"{node}_{axis}_coordinate")
        return entry[1] if entry else None

    time = next(iter(signals.values()))[0]
    steps = list(range(0, len(time), max(1, len(time) // 60)))
    if steps and steps[-1] != len(time) - 1:    # the last output step: the run's end time
        steps.append(len(time) - 1)
    chain_tracks = {}
    for chain, nodes in chains.items():
        points = [(track(n, "x"), track(n, "z")) for n in nodes]
        chain_tracks[chain] = [p for p in points if p[0] and p[1]]
    colors = style.BODY_COLORS
    head = (track(chains.get("Spine", [""])[0], "x"),
            track(chains.get("Spine", [""])[0], "z"))

    def frame_traces(k: int) -> List[go.Scatter]:
        traces = [go.Scatter(
            x=[p[0][k] for p in points], y=[p[1][k] for p in points],
            mode="lines+markers", name=chain,
            line=dict(color=colors.get(chain, style.NEUTRAL), width=4),
            marker=dict(size=6)) for chain, points in chain_tracks.items()]
        if head[0]:
            traces.append(go.Scatter(x=[head[0][k]], y=[head[1][k]], mode="markers",
                                     name="Head", marker=dict(size=34,
                                     color=style.HEAD_FILL,
                                     line=dict(color=colors["Head"], width=2))))
        return traces

    for trace in frame_traces(0):
        figure.add_trace(trace)
    if head[0]:
        figure.add_trace(go.Scatter(x=head[0], y=head[1], mode="lines",
                                    name="Head path", line=dict(color=colors["Head"],
                                                                dash="dot", width=1)))
    figure.frames = [go.Frame(name=f"{time[k]:.0f}", data=frame_traces(k),
                              traces=list(range(len(chain_tracks) + (1 if head[0] else 0))))
                     for k in steps]
    all_x = [v for points in chain_tracks.values() for p in points for v in p[0]]
    all_z = [v for points in chain_tracks.values() for p in points for v in p[1]]
    pad = 80
    figure.update_layout(
        title="Occupant motion (side view, "
              + ("relative to the car)" if relative else "global coordinates)"),
        xaxis=dict(title="x [mm]", range=[min(all_x) - pad, max(all_x) + pad]),
        yaxis=dict(title="z [mm]", range=[min(all_z) - pad, max(all_z) + pad],
                   scaleanchor="x", scaleratio=1),
        height=650,
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0),
        updatemenus=[dict(type="buttons", showactive=False, x=0, y=-0.08,
                          xanchor="left", yanchor="top", direction="left", buttons=[
            dict(label="▶ Play", method="animate",
                 args=[None, dict(frame=dict(duration=80, redraw=True),
                                  transition=dict(duration=0), fromcurrent=True)]),
            dict(label="❚❚ Pause", method="animate",
                 args=[[None], dict(frame=dict(duration=0, redraw=False),
                                    mode="immediate")]),
        ])],
        sliders=[dict(active=0, x=0.18, len=0.82, y=-0.06,
                      currentvalue=dict(prefix="time: ", suffix=" ms"),
                      steps=[dict(method="animate", label=frame.name,
                                  args=[[frame.name], dict(mode="immediate",
                                        frame=dict(duration=0, redraw=True))])
                             for frame in figure.frames])],
        margin=dict(l=60, r=20, t=80, b=110),
    )
    return figure


def _all_values_table(store: Optional[dict]) -> html.Div:
    rows = []
    for key in ("criteria_csv", "derived_csv"):
        path = (store or {}).get(key)
        if not path or not Path(path).is_file():
            continue
        metadata, values = read_dynasaur_csv(path)
        for column in range(metadata.shape[1]):
            value = values.iloc[0, column] if not values.empty else None
            rows.append(html.Tr([
                html.Td(str(metadata.iloc[0, column]).title()),
                html.Td(str(metadata.iloc[2, column])),
                html.Td("n/a" if value is None or value != value else f"{value:.5g}"),
                html.Td(str(metadata.iloc[3, column]).replace("dimensionless", "-")),
                html.Td("Dynasaur" if key == "criteria_csv" else "HIVE (Python)"),
            ]))
    if not rows:
        return html.Div("No values available.")
    return dbc.Table([html.Thead(html.Tr([html.Th("Region"), html.Th("Name"),
                                          html.Th("Value"), html.Th("Unit"),
                                          html.Th("Computed by")])),
                      html.Tbody(rows)], size="sm", bordered=True, striped=True)


# --- Seatbelt -----------------------------------------------------------------
# All seatbelt numbers and figures are computed here, in Python on the user's
# computer; the browser only draws them (Scattergl uses WebGL).


def _belt_labels(store: Optional[dict]) -> Dict[str, dict]:
    """``{role: {"label", "sensor"}}`` stored with the results of this run."""
    return dict((_load_status(store) or {}).get("belt_labels", {}))


def _belt_role(name: str) -> str:
    match = re.match(r"(?:contact-)?([a-z]+)_", name)
    return match.group(1) if match else name


def _belt_label(name: str, labels: Mapping[str, dict]) -> str:
    """Readable label for a BELT visualization name (role label of this run)."""
    role = _belt_role(name)
    entry = labels.get(role)
    return str(entry.get("label", role)) if entry else role


def _role_peaks(values: Dict[str, float], pattern: str) -> List[Tuple[str, float]]:
    """``[(role, value)]`` for derived keys like ``<role>_belt_peak_force``."""
    regex = re.compile(pattern)
    return [(m.group(1), v) for k, v in values.items()
            for m in [regex.match(k)] if m and v is not None]


def _belt_card(label: str, value: Optional[float], unit: str, hint: str) -> dbc.Col:
    text = "n/a" if value is None else f"{value:.3g} {unit}".strip()
    return dbc.Col(dbc.Card(dbc.CardBody([
        html.Div(label, className="text-muted small"),
        html.H4(text, className="mb-0", style={"fontFamily": style.NUMERIC_FONT}),
        html.Div(hint, className="small text-muted") if hint else None,
    ]), className="h-100"), md=4, lg=3, className="mb-2")


def _belt_cards(values: Dict[str, float], labels: Mapping[str, dict]) -> dbc.Row:
    peak_element = _get(values, "belt_max_force_element")
    peak_t = _get(values, "belt_max_force_time")
    fired = _get(values, "pretensioner_firing_time")
    fired_from = ("from the keywords" if _get(values, "pretensioner_firing_from_keywords")
                  else "estimated from the fastest pull-in")
    payout = _get(values, "payout_after_pretensioning")
    level = _get(values, "load_limiter_level")
    top = _get(values, "load_limiter_top_level")
    contacts = _role_peaks(values, r"^belt_contact_([a-z]+)_peak_force$")
    contact = max(contacts, key=lambda item: item[1]) if contacts else None

    def label(role: str) -> str:
        return str(labels.get(role, {}).get("label", role))

    def belt_hint(role: str) -> str:
        time = _get(values, f"{role}_belt_peak_time")
        sensor = labels.get(role, {}).get("sensor", "")
        return ", ".join(part for part in (
            f"at {time:.0f} ms" if time is not None else "",
            f"{sensor} position" if sensor else "") if part)

    return dbc.Row([
        _belt_card(f"Belt force (peak): {label(role)}", value, "kN", belt_hint(role))
        for role, value in _role_peaks(values, r"^([a-z]+)_belt_peak_force$")
    ] + [
        _belt_card("Highest belt force anywhere", _get(values, "belt_max_force"), "kN",
                   f"tension in element {peak_element:.0f} at {peak_t:.0f} ms (highest "
                   "over all 1D belt elements, sbtout)"
                   if peak_element is not None and peak_t is not None
                   else "tension, highest over all 1D belt elements"),
        _belt_card("Load-limiter force (peak)", _get(values, "load_limiter_peak_force"), "kN",
                   _limiter_line(values).replace("Load limiter: ", "")
                   + (f"; model curve {level:.1f} \u2192 {top:.1f} kN"
                      if level is not None and top is not None else "")),
        _belt_card("Load-limiter pay-out", _get(values, "load_limiter_payout"), "mm",
                   "limiter deflection (deforc) or retractor pull-out"),
        _belt_card("Pretensioner pull-in", _get(values, "pretensioner_pull_in"), "mm",
                   f"fires at {fired:.1f} ms ({fired_from})" if fired is not None else ""),
        _belt_card("Load-limiter energy", _get(values, "limiter_energy"), "J",
                   "force \u00d7 pay-out of the limiter"
                   + (f"; retractor paid out {payout:.1f} mm after pretensioning"
                      if payout is not None else "")),
        _belt_card("Pretensioner work", _get(values, "pretensioner_work"), "J",
                   "energy spent pulling the slack in"),
        _belt_card("Belt contact with the body (peak)",
                   contact[1] if contact else None, "kN",
                   (f"{label(contact[0])}; " if contact else "")
                   + "resultant contact force (rcforc), the largest of the belt contacts; "
                   "larger than any belt tension because the belt wraps around the body"),
        _belt_card("Belt fabric energy (peak)", _get(values, "belt_fabric_energy_max"), "J",
                   "internal energy of the 2D webbing parts (matsum, summed)"),
    ] + [
        _belt_card(f"Anchor force: {label}", value, "kN", "peak (sbtout)")
        for label, value in _anchor_peaks(values)
    ], className="mb-3")



def _anchor_peaks(values: Dict[str, float]) -> List[Tuple[str, float]]:
    prefix = "belt_anchor_peak_force["
    return [(name[len(prefix):-1], value) for name, value in values.items()
            if name.startswith(prefix)]


def _series_figure(series: Dict[str, Tuple[np.ndarray, np.ndarray]], title: str,
                   y_title: str, colors: Sequence[str] = (),
                   dashed: Sequence[str] = ()) -> go.Figure:
    """Line chart of ``{name: (time, values)}``."""
    figure = go.Figure()
    for index, (name, (time, data)) in enumerate(series.items()):
        line = dict(width=3 if name in dashed else 2)
        if colors:
            line["color"] = colors[index % len(colors)]
        if name in dashed:
            line["dash"] = "dash"
        figure.add_trace(go.Scattergl(x=time, y=data, mode="lines", name=name, line=line))
    figure.update_layout(title=title, xaxis_title="time [ms]", yaxis_title=y_title,
                         **GRAPH_LAYOUT)
    if not series:
        figure.add_annotation(text="no data in this run", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _extra_series(store: Optional[dict],
                  file_name: str) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    if not store or not store.get("output_dir"):
        return {}
    return read_series_csv(Path(store["output_dir"]) / file_name)


# --- Belt sketches in the chart tooltips ---------------------------------------------
def _sketch_matches(name: str, layout: dict) -> Tuple[set, set, set]:
    """(line indices, quad indices, point indices) of the belt pieces a chart
    line called ``name`` is about: a belt section, a webbing part, a belt
    contact (its webbing parts) or a labelled point (retractor, slip ring,
    anchor, load limiter, measuring element). Matched by the names HIVE gives
    them, which all come from the run's keywords and the belt dictionary."""
    lines, quads, points = set(), set(), set()
    head = name.split(": ", 1)[0]
    tail = name.split(": ", 1)[1] if ": " in name else ""
    line_elements = layout.get("line_elements", [])
    line_parts = layout.get("line_parts", [])
    quad_parts = layout.get("quad_parts", [])
    part_labels = {int(k): v for k, v in layout.get("part_labels", {}).items()}

    def add_parts(parts) -> None:
        parts = set(parts)
        quads.update(i for i, pid in enumerate(quad_parts) if pid in parts)
        lines.update(i for i, pid in enumerate(line_parts) if pid in parts)

    for section in layout.get("sections", []):
        if section["label"] in (name, head):
            if section.get("part") is not None:
                add_parts([section["part"]])
            wanted = set(section.get("elements", []))
            lines.update(i for i, eid in enumerate(line_elements) if eid in wanted)
    for pid, label in part_labels.items():
        if label in (name, head) or (tail and tail.replace(" side", "") == label):
            add_parts([pid])
    for label, parts in layout.get("contacts", {}).items():
        if label == name:
            add_parts(parts)
    if not (lines or quads) or tail:
        short = {head.split(" (")[0], name.split(" (")[0]}
        if tail.startswith("through "):
            short.add(tail[len("through "):])
        for i, point in enumerate(layout.get("points", [])):
            if point["label"] in (name, head) or point["label"].split(" (")[0] in short:
                points.add(i)
    return lines, quads, points


def _belt_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Front view of the belt system (as seen from in front of the occupant)
    with the pieces of each line of ``figure`` drawn in that line's colour."""
    import base64
    import json
    from html import escape

    path = Path((store or {}).get("output_dir") or ".") / BELT_LAYOUT_JSON
    if not store or not figure or not path.is_file():
        return None
    layout = json.loads(path.read_text(encoding="utf-8"))
    occupant = _occupant_at_start(store)
    forward = _occupant_forward(occupant)
    sign = -1.0 if forward is not None and forward < 0 else 1.0
    cycle = style.colorway()
    legend, colored = [], []          # (name, colour), (lines, quads, points, colour)
    for index, trace in enumerate(figure.get("data", [])):
        # a chart may show extra numbers in the legend; ``meta`` keeps the name
        meta = trace.get("meta")
        name = meta if isinstance(meta, str) and meta else trace.get("name")
        if not name or trace.get("showlegend") is False:
            continue
        color = (trace.get("line") or {}).get("color") or (trace.get("marker") or {}).get(
            "color") or cycle[index % len(cycle)]
        if not isinstance(color, str):
            color = cycle[index % len(cycle)]
        found = _sketch_matches(name, layout)
        if any(found):
            colored.append((*found, color))
            legend.append((name, color))
    if not colored:
        return None
    pts = [p for line in layout.get("lines", []) for p in line]
    pts += [p for quad in layout.get("quads", []) for p in quad]
    pts += [p["xyz"] for p in layout.get("points", [])]
    pts += [p for chain in occupant for p in chain]
    xs = [sign * p[1] for p in pts]
    zs = [p[2] for p in pts]
    width, height, pad = 380.0, 300.0, 14.0
    scale = min((width - 2 * pad) / max(max(xs) - min(xs), 1.0),
                (height - 2 * pad) / max(max(zs) - min(zs), 1.0))
    x0 = min(xs) - (width - 2 * pad) / scale / 2 + (max(xs) - min(xs)) / 2

    def xy(p) -> str:
        return (f"{pad + (sign * p[1] - x0) * scale:.1f},"
                f"{height - pad - (p[2] - min(zs)) * scale:.1f}")

    out = []
    for chain in occupant:
        out.append(f'<polyline points="{" ".join(xy(p) for p in chain)}" fill="none" '
                   'stroke="#c8c8c8" stroke-width="5" stroke-linecap="round"/>')
    for quad in layout.get("quads", []):
        out.append(f'<polygon points="{" ".join(xy(p) for p in quad)}" fill="#d9d9d9" '
                   'stroke="#bdbdbd" stroke-width="0.3"/>')
    for a, b in layout.get("lines", []):
        out.append(f'<polyline points="{xy(a)} {xy(b)}" stroke="#9e9e9e" stroke-width="1.2"/>')
    for lines, quads, _points, color in colored:
        for i in quads:
            quad = layout["quads"][i]
            out.append(f'<polygon points="{" ".join(xy(p) for p in quad)}" fill="{color}" '
                       f'fill-opacity="0.8" stroke="{color}" stroke-width="0.4"/>')
        for i in lines:
            a, b = layout["lines"][i]
            out.append(f'<polyline points="{xy(a)} {xy(b)}" stroke="{color}" '
                       'stroke-width="3.5" stroke-linecap="round"/>')
    for _lines, _quads, points, color in colored:     # markers on top of the belt
        for i in points:
            out.append(f'<circle cx="{xy(layout["points"][i]["xyz"]).split(",")[0]}" '
                       f'cy="{xy(layout["points"][i]["xyz"]).split(",")[1]}" r="6" '
                       f'fill="{color}" stroke="white" stroke-width="1.5"/>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" '
           f'width="{width:.0f}" height="{height:.0f}">' + "".join(out) + "</svg>")
    image = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode()
    return html.Div([
        html.Img(src=image, style={"width": "100%", "maxWidth": "380px",
                                   "background": "white", "borderRadius": "4px"}),
        html.Div([html.Div([html.Span(style={"display": "inline-block", "width": "12px",
                                             "height": "12px", "background": color,
                                             "marginRight": "6px", "verticalAlign": "-1px"}),
                            escape(name)], className="small")
                  for name, color in legend], className="mt-1"),
        html.Div("Front view, seen from in front of the occupant (grey: the rest of "
                 "the belt and the occupant)." if forward is not None else
                 "Front view of the belt system (grey: the rest of the belt).",
                 className="small fst-italic mt-1"),
    ])


# --- Body sketches in the chart tooltips ----------------------------------------------
#: Colour of each knee ligament in the knee sketch (colour-blind-safe, Wong 2011).
KNEE_COLORS = ("#0072b2", "#d55e00", "#009e73", "#cc79a7", "#e69f00")
# the drawing helpers are shared with the other sketches (body_sketches.py)
_body_layout, _svg_image, _polygon, _text = (sketches.body_layout, sketches.svg_image,
                                             sketches.polygon, sketches.text)
BONE_FILL, BONE_LINE = sketches.BONE_FILL, sketches.BONE_LINE


def _spine_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side view of the model's spine, body facing left, with every disc of the
    chart as a dot in its line's colour."""
    layout = _body_layout(store)
    spine = layout.get("spine")
    if not spine or not figure:
        return None
    colors = {t.get("name"): (t.get("line") or {}).get("color") for t in figure.get("data", [])}
    sign = -1.0 if layout.get("forward", 1) > 0 else 1.0      # facing left
    xs = [sign * x for v in spine["vertebrae"] for x, _z in v["outline"]]
    zs = [z for v in spine["vertebrae"] for _x, z in v["outline"]]
    width, height, pad = 360, 480, 12
    scale = min((height - 2 * pad) / max(max(zs) - min(zs), 1.0),
                (width - 190) / max(max(xs) - min(xs), 1.0))

    def xy(x: float, z: float) -> Tuple[float, float]:
        return pad + (sign * x - min(xs)) * scale, height - pad - (z - min(zs)) * scale

    out, ranges = [], {}
    column = pad + (max(xs) - min(xs)) * scale + 10           # level names behind the spine
    for vertebra in spine["vertebrae"]:
        pixels = [xy(x, z) for x, z in vertebra["outline"]]
        out.append(_polygon([f"{a:.1f},{b:.1f}" for a, b in pixels]))
        level = vertebra["level"]
        front = min(pixels)                                   # the vertebral body
        body = [b for a, b in pixels if a <= front[0] + 25 * scale]
        middle = sum((min(body), max(body))) / 2
        back = max(a for a, _b in pixels)
        out.append(f'<line x1="{back + 2:.1f}" y1="{middle:.1f}" x2="{column - 2:.1f}" '
                   f'y2="{middle:.1f}" stroke="#d0d0d0" stroke-width="0.6"/>')
        # the neck levels are close together: smaller type
        out.append(_text(column, middle + 3, level, 7 if level[0] == "C" else 9))
        low, high = ranges.get(level[0], (middle, middle))
        ranges[level[0]] = (min(low, middle), max(high, middle))
    bracket = column + 46
    for letter, text in (("C", "Cervical (neck)"), ("T", "Thoracic (chest)"),
                         ("L", "Lumbar (lower back)")):
        if letter in ranges:
            low, high = ranges[letter]
            out.append(f'<path d="M{bracket - 5:.1f} {low - 4:.1f}H{bracket:.1f}V{high + 4:.1f}'
                       f'H{bracket - 5:.1f}" fill="none" stroke="#888888"/>')
            out.append(_text(bracket + 5, (low + high) / 2 + 3, text, 10))
    shown = 0
    for disc in spine["discs"]:
        color = colors.get(f"{disc['label']} disc")
        if color:
            a, b = xy(*disc["xz"])
            out.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4.5" fill="{color}" '
                       'stroke="white" stroke-width="1"/>')
            shown += 1
    if not shown:
        return None
    return html.Div([
        _svg_image(out, width, height),
        html.Div("Spine of this run's human body model at the start, from the side, facing "
                 "left. Each dot is a disc of the chart, in its line's colour.",
                 className="small fst-italic mt-1")])


def _knee_sketch(store: Optional[dict], figure: Optional[dict]) -> Optional[html.Div]:
    """Side and front view of one knee of the model with its ligaments."""
    layout = _body_layout(store)
    knees = layout.get("knee") or {}
    if not knees or not (figure or {}).get("data"):
        return None
    side = "L" if "L" in knees else next(iter(knees))
    knee = knees[side]
    labels = ligament_labels(load_hbm_dictionary())
    colors = {key: KNEE_COLORS[i % len(KNEE_COLORS)] for i, key in enumerate(labels)}
    sign = -1.0 if layout.get("forward", 1) > 0 else 1.0
    outer = 1.0 if knee["centre"][1] > 0 else -1.0            # away from the midline
    out, panel, height = [], 210, 250
    for index, (view, axis, flip, title) in enumerate((
            ("side", 0, sign, "From the side, facing left"),
            ("front", 1, outer, "From the front"))):
        flat = [(flip * a, z) for bone in knee["bones"] for a, z in bone[view]]
        flat += [(flip * e[axis], e[2]) for s in knee["strands"] for e in s["ends"]]
        us, zs = [u for u, _z in flat], [z for _u, z in flat]
        scale = min((panel - 20) / max(max(us) - min(us), 1.0),
                    (height - 60) / max(max(zs) - min(zs), 1.0))
        left = index * panel + (panel - (max(us) - min(us)) * scale) / 2

        def xy(a: float, z: float) -> Tuple[float, float]:
            return left + (flip * a - min(us)) * scale, 24 + (max(zs) - z) * scale

        out.append(_text(index * panel + panel / 2, 14, title, 10, "middle"))
        for bone in knee["bones"]:
            if bone[view]:
                out.append(_polygon([f"{a:.1f},{b:.1f}" for a, b in
                                     (xy(*p) for p in bone[view])]).replace(
                                         'stroke-width="0.8"', 'stroke-width="0.8" '
                                                               'fill-opacity="0.6"'))
        # the cruciates last: the collateral ligaments lie in front of them
        for strand in sorted(knee["strands"], key=lambda k: k["ligament"] in ("ACL", "PCL")):
            (a, b), (c, d) = (xy(e[axis], e[2]) for e in strand["ends"])
            out.append(f'<line x1="{a:.1f}" y1="{b:.1f}" x2="{c:.1f}" y2="{d:.1f}" '
                       f'stroke="{colors.get(strand["ligament"], "#555555")}" '
                       f'stroke-width="{4 if strand["ligament"] in ("ACL", "PCL") else 1.8}" '
                       'stroke-linecap="round"/>')
        if view == "side":
            middle = np.mean([xy(e[axis], e[2]) for s in knee["strands"] for e in s["ends"]],
                             axis=0)
            for bone in knee["bones"]:
                if bone[view]:
                    # in the bone, on the side away from the ligaments
                    pixels = np.array([xy(*p) for p in bone[view]])
                    far = pixels[np.argmax(np.linalg.norm(pixels - middle, axis=1))]
                    a, b = 0.45 * pixels.mean(axis=0) + 0.55 * far
                    out.append(_text(a, b + 3, bone["bone"], 9, "middle"))
        else:
            out.append(_text(panel + 6, height - 8, "inner side", 9))
            out.append(_text(2 * panel - 6, height - 8, "outer side", 9, "end"))
    present = {s["ligament"] for s in knee["strands"]}
    legend = [html.Div([html.Span(style={
        "display": "inline-block", "width": "12px", "height": "12px",
        "background": colors[key], "marginRight": "6px", "verticalAlign": "-1px"}), label],
        className="small") for key, label in labels.items() if key in present]
    return html.Div([
        _svg_image(out, 2 * panel, height), html.Div(legend, className="mt-1"),
        html.Div(f"The {'left' if side == 'L' else 'right'} knee of this run's human body model "
                 "at the start. The colours mark the ligaments here; in the chart they mark "
                 "left and right.", className="small fst-italic mt-1")])


# --- Belt sections ----------------------------------------------------------------
def _section_value(values: Dict[str, float], kind: str, label: str) -> Optional[float]:
    return values.get(f"belt_section_{kind}[{label}]")


def _belt_sections(values: Dict[str, float]) -> List[str]:
    """Section labels in belt order (retractor to anchor), from the stored values."""
    order = {name[len("belt_section_order["):-1]: v for name, v in values.items()
             if name.startswith("belt_section_order[")}
    return sorted(order, key=order.get)


def _section_colors(values: Dict[str, float]) -> Dict[str, str]:
    """One fixed colour per belt section (and its webbing part), the same in
    every chart and in the belt sketches; colour-blind-safe palette (Plotly
    "Safe"), long enough that sections do not share a colour."""
    from plotly.colors import qualitative

    palette = qualitative.Safe
    return {label: palette[i % len(palette)]
            for i, label in enumerate(_belt_sections(values))}


def _colors_for(names, colors: Mapping[str, str], fallback: str = "#555555") -> List[str]:
    return [colors.get(name, colors.get(name.split(": ", 1)[0], fallback)) for name in names]


def _belt_section_figures(store: Optional[dict], values: Dict[str, float]
                          ) -> List[go.Figure]:
    """Length change (1D), energy (all) and ring slip (2D) of the belt sections."""
    series = _extra_series(store, BELT_SECTIONS_CSV)
    order = {label: i for i, label in enumerate(_belt_sections(values))}
    colors = _section_colors(values)

    def pick(kind: str) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
        chosen = {name.split("|", 1)[1]: data for name, data in series.items()
                  if name.startswith(kind + "|")}
        return dict(sorted(chosen.items(),
                           key=lambda item: order.get(item[0].split(": ", 1)[0], 99)))

    starts = {name: v[0] for name, (_t, v) in pick("length").items() if v.size}
    lengths = {name: (t, v - v[0]) for name, (t, v) in pick("length").items() if v.size}
    energy, slip = pick("energy"), pick("slip")
    figures = [
        _series_figure(lengths, "Belt sections: change of length", "length change [mm]",
                       colors=_colors_for(lengths, colors)),
        _series_figure(energy, "Internal energies of belt sections", "internal energy [J]",
                       colors=_colors_for(energy, colors)),
        _series_figure(slip, "2D webbing: slip through its slip ring", "slip [mm]",
                       colors=_colors_for(slip, colors)),
    ]
    # the key number of each section in its legend entry (the section name
    # itself stays in ``meta``, for the belt sketch)
    notes = [lambda n: f"{starts[n]:.0f} mm at start" if n in starts else "",
             lambda n: f"{energy[n][1][-1]:.1f} J at the end" if n in energy else "",
             lambda n: (f"largest {slip[n][1][np.argmax(np.abs(slip[n][1]))]:+.0f} mm"
                        if n in slip and slip[n][1].size else "")]
    for figure, note in zip(figures, notes):
        for trace in figure.data:
            text = note(trace.name)
            trace.meta = trace.name
            if text:
                trace.name = f"{trace.name} · {text}"
    return figures


# --- Airbags ------------------------------------------------------------------
def _airbag_names(values: Dict[str, float]) -> List[str]:
    return [name[len("airbag_"):-len("_peak_volume")] for name in values
            if name.startswith("airbag_") and name.endswith("_peak_volume")]


def _airbag_card(values: Dict[str, float]) -> Optional[dbc.Col]:
    """Airbag summary (engineering values, no injury limit)."""
    names = _airbag_names(values)
    if not names:
        return None
    deployed = [n for n in names if values.get(f"airbag_{n}_deployed")]
    forces = [(values[f"airbag_{n}_peak_contact_force"], n) for n in names
              if f"airbag_{n}_peak_contact_force" in values]
    peak, which = max(forces) if forces else (None, "")
    lines = [f"Deployed: {', '.join(deployed) if deployed else 'none'} "
             f"(of {', '.join(names)})"]
    for n in deployed:
        energy = values.get(f"airbag_{n}_peak_internal_energy")
        lines.append(f"{n}: peak pressure {values.get(f'airbag_{n}_peak_pressure', 0):.0f} "
                     f"kPa (absolute), volume {values.get(f'airbag_{n}_peak_volume', 0):.0f} L"
                     + ("" if energy is None else f", gas energy {energy / 1000:.3g} kJ"))
    headline = "highest airbag-to-occupant contact force"
    if which:
        headline += f" ({which})"
    return _card("Airbags", None, "", "n/a" if peak is None else f"{peak:.2f} kN",
                 headline + "; engineering value, no injury limit", lines)


#: (series suffix in the airbag CSV, chart title, y-axis title)
AIRBAG_CHARTS = (
    ("_pressure [kPa]", "Airbag pressure (absolute)", "pressure [kPa]"),
    ("_volume [L]", "Airbag volume", "volume [L]"),
    ("_internal_energy [J]", "Gas internal energy", "energy [J]"),
    ("_contact_force [kN]", "Airbag to occupant contact force", "force [kN]"),
)


def _airbag_figures(store: Optional[dict]) -> List[go.Figure]:
    series = _extra_series(store, AIRBAG_CSV)
    out = []
    for suffix, title, unit in AIRBAG_CHARTS:
        chosen = {name[:-len(suffix)]: data for name, data in series.items()
                  if name.endswith(suffix)}
        out.append(_series_figure(chosen, title, unit, colors=style.AIRBAG_COLORS))
    return out


#: Marker colour and symbol of each kind of point on the belt diagram.
BELT_POINT_STYLE = {
    "measuring": ("#0173b2", "diamond", "measuring element"),
    "anchor": ("#d55e00", "square", "anchor"),
    "retractor": ("#de8f05", "triangle-up", "retractor"),
    "slipring": ("#029e73", "circle", "slip ring"),
    "limiter": ("#cc78bc", "x", "load limiter"),
}


def _occupant_at_start(store: Optional[dict]) -> List[List[Tuple[float, float, float]]]:
    """The occupant's landmark chains (HBM dictionary) at the first output time,
    from the nodout positions of the MOTION region; [] without y coordinates."""
    signals = {name: values for name, _time, values, _unit
               in _signals(store, MOTION, r"_coordinate$")}
    chains = []
    for nodes in load_hbm_dictionary().get("motion_chains", {}).values():
        chain = []
        for node in nodes:
            xyz = [signals.get(f"{node}_{axis}_coordinate") for axis in "xyz"]
            if all(v is not None and len(v) for v in xyz):
                chain.append(tuple(float(v[0]) for v in xyz))
        if len(chain) > 1:
            chains.append(chain)
    return chains


def _layout_coordinates(layout: dict, occupant) -> List[Sequence[float]]:
    points = [p["xyz"] for p in layout.get("points", [])]
    points += [p for line in layout.get("lines", []) for p in line]
    points += [p for quad in layout.get("quads", []) for p in quad]
    return points + [p for chain in occupant for p in chain]


#: Point kinds whose names are written next to the marker; the others (measuring
#: elements, load limiters) show their names on hover only, to keep the view readable.
BELT_LABELLED_KINDS = ("slipring", "retractor", "anchor")


def _occupant_forward(occupant: List[List[Tuple[float, float, float]]]) -> Optional[float]:
    """+1 / -1: the model x direction the occupant faces (the lowest landmark,
    the feet, lies in front of the body); None without occupant data."""
    points = [p for chain in occupant for p in chain]
    if len(points) < 3:
        return None
    feet = min(points, key=lambda p: p[2])
    centre = sum(p[0] for p in points) / len(points)
    return 1.0 if feet[0] > centre else -1.0


def _belt_layout_figure(store: Optional[dict]) -> go.Figure:
    """Front and side view of the belt system of this run. The front view is
    drawn as seen from in front of the occupant (mirrored when needed)."""
    import json

    from plotly.subplots import make_subplots

    path = Path((store or {}).get("output_dir") or ".") / BELT_LAYOUT_JSON
    figure = go.Figure()
    if not store or not path.is_file():
        return figure
    layout = json.loads(path.read_text(encoding="utf-8"))
    occupant = _occupant_at_start(store)
    forward = _occupant_forward(occupant)
    # Seen from in front of an occupant facing -x, model +y is on the viewer's
    # left: the horizontal axis of the front view is then reversed.
    mirror = forward is not None and forward < 0
    figure = make_subplots(
        rows=1, cols=2, horizontal_spacing=0.08,
        subplot_titles=("Front view, seen from in front of the occupant"
                        if forward is not None else "Front view (y-z)",
                        "Side view (x-z)"))
    # Labels go on the outer side of their marker (away from the middle of the
    # front view), so they do not lie across the belt and the occupant.
    ys_all = sorted(p["xyz"][1] for p in layout.get("points", []))
    middle = ys_all[len(ys_all) // 2] if ys_all else 0.0

    def outward(point: dict) -> str:
        right = (point["xyz"][1] < middle) if mirror else (point["xyz"][1] > middle)
        return "middle right" if right else "middle left"

    for col, (h, v) in ((1, (1, 2)), (2, (0, 2))):
        show = col == 1
        xs, ys = [], []
        for chain in occupant:
            xs += [p[h] for p in chain] + [None]
            ys += [p[v] for p in chain] + [None]
        if xs:
            figure.add_trace(go.Scatter(x=xs, y=ys, mode="lines", name="occupant (at start)",
                                        legendgroup="occupant", showlegend=show,
                                        line=dict(color="rgba(160,160,160,0.6)", width=5),
                                        hoverinfo="skip"), row=1, col=col)
        xs, ys = [], []
        for quad in layout.get("quads", []):
            xs += [p[h] for p in quad] + [quad[0][h], None]
            ys += [p[v] for p in quad] + [quad[0][v], None]
        if xs:
            figure.add_trace(go.Scatter(x=xs, y=ys, mode="lines", fill="toself",
                                        fillcolor="rgba(40,40,40,0.45)",
                                        line=dict(color="rgba(40,40,40,0.6)", width=0.5),
                                        name="2D webbing", legendgroup="webbing",
                                        showlegend=show, hoverinfo="skip"), row=1, col=col)
        xs, ys = [], []
        for a, b in layout.get("lines", []):
            xs += [a[h], b[h], None]
            ys += [a[v], b[v], None]
        if xs:
            figure.add_trace(go.Scatter(x=xs, y=ys, mode="lines", name="1D belt",
                                        legendgroup="1d", showlegend=show,
                                        line=dict(color="black", width=1.5),
                                        hoverinfo="skip"), row=1, col=col)
        for kind, (color, symbol, name) in BELT_POINT_STYLE.items():
            points = [p for p in layout.get("points", []) if p["kind"] == kind]
            if not points:
                continue
            labelled = show and kind in BELT_LABELLED_KINDS
            figure.add_trace(go.Scatter(
                x=[p["xyz"][h] for p in points], y=[p["xyz"][v] for p in points],
                mode="markers+text" if labelled else "markers",
                text=[p["label"].split(" (")[0] for p in points],
                customdata=[p["label"] for p in points],
                textposition=[outward(p) for p in points],
                textfont=dict(size=11, color=color),
                marker=dict(color=color, symbol=symbol, size=10,
                            line=dict(width=1, color="white")),
                hovertemplate="%{customdata}<extra></extra>", name=name, legendgroup=kind,
                showlegend=show), row=1, col=col)
        values = [c[h] for c in _layout_coordinates(layout, occupant)]
        if values:
            low, high = min(values), max(values)
            # room for the labels on both sides of the front view
            pad = (0.25 if show else 0.08) * (high - low)
            span = [low - pad, high + pad]
            figure.update_xaxes(range=span[::-1] if (mirror and show) else span,
                                row=1, col=col)
        axis = "y" if col == 1 else "x"
        figure.update_xaxes(title_text=f"model {axis} [mm]"
                            + (" (axis reversed)" if mirror and show else ""),
                            row=1, col=col)
        figure.update_yaxes(title_text="z [mm]", row=1, col=col,
                            scaleanchor="x" if col == 1 else "x2", scaleratio=1)
    if forward is not None:   # which way the occupant faces in the side view
        figure.add_annotation(text="occupant faces " + ("→" if forward > 0 else "←"),
                              xref="x2 domain", yref="y2 domain", x=0.02, y=0.98,
                              showarrow=False, font=dict(size=11, color=style.NEUTRAL),
                              xanchor="left", yanchor="top")
    figure.update_layout(title="Belt system of this run", height=620, **GRAPH_LAYOUT)
    return figure


def _along_belt(names: Sequence[str], layout: Optional[dict]) -> List[str]:
    """``names`` in the order their belt pieces come from the retractor to the
    anchor (the order of the belt sections they are in or next to); names that
    cannot be placed keep their order, at the end."""
    layout = layout or {}
    sections = layout.get("sections", [])
    line_elements = layout.get("line_elements", [])
    quad_parts = layout.get("quad_parts", [])
    of_element = {e: i for i, s in enumerate(sections) for e in s.get("elements", [])}
    of_part = {s["part"]: i for i, s in enumerate(sections) if s.get("part") is not None}
    # every belt piece (line or quad) with its centre and its section
    pieces = []
    for i, (a, b) in enumerate(layout.get("lines", [])):
        if i < len(line_elements) and line_elements[i] in of_element:
            pieces.append((np.mean([a, b], axis=0), of_element[line_elements[i]]))
    for i, quad in enumerate(layout.get("quads", [])):
        if i < len(quad_parts) and quad_parts[i] in of_part:
            pieces.append((np.mean(quad, axis=0), of_part[quad_parts[i]]))

    def nearest_section(xyz) -> Optional[int]:
        if not pieces:
            return None
        distances = [float(np.linalg.norm(np.asarray(xyz) - centre)) for centre, _s in pieces]
        return pieces[int(np.argmin(distances))][1]

    rank: Dict[str, float] = {}
    for name in names:
        lines, quads, points = _sketch_matches(name, layout)
        found = [of_element[line_elements[i]] for i in lines
                 if line_elements[i] in of_element]
        found += [of_part[quad_parts[i]] for i in quads if quad_parts[i] in of_part]
        if not found:                      # a point: the section of the belt next to it
            found = [s for s in (nearest_section(layout["points"][i]["xyz"]) for i in points)
                     if s is not None]
        if found:
            rank[name] = float(min(found))
    return sorted(names, key=lambda n: (rank.get(n, len(sections) + 1), names.index(n)))


def _belt_force_figure(store: Optional[dict], values: Dict[str, float]) -> go.Figure:
    """Tension along the belt: retractor, measuring elements, buckle sides, anchors."""
    import json

    labels = _belt_labels(store)
    series = {_belt_label(name, labels): (time, data) for name, time, data, _unit in
              _signals(store, BELT, r"_retractor_force$") + _signals(store, BELT, r"_belt_force$")}
    for name, data in _extra_series(store, BELT_EXTRA_CSV).items():
        label = name.split("|", 1)[1]
        # the retractor force is already in (sbtout); the rest: anchors, buckle sides
        if name.startswith("anchor|") and "(retractor force)" not in label:
            series[label] = data
    path = Path((store or {}).get("output_dir") or ".") / BELT_LAYOUT_JSON
    layout = json.loads(path.read_text(encoding="utf-8")) if store and path.is_file() else {}
    figure = go.Figure()
    for name in _along_belt(list(series), layout):
        time, data = series[name]
        figure.add_trace(go.Scattergl(x=time, y=data, mode="lines", name=name))
    _mark_limiter(figure, values)
    figure.update_layout(title="Belt forces along the belt, from the retractor to the anchor",
                         xaxis_title="time [ms]", yaxis_title="force [kN]", **GRAPH_LAYOUT)
    if not series:
        figure.add_annotation(text="No seatbelt outputs (needs *DATABASE_SBTOUT)",
                              showarrow=False, xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _retractor_figure(store: Optional[dict], values: Dict[str, float]) -> go.Figure:
    series = _signals(store, BELT, r"_retractor_pull_out$")
    labels = _belt_labels(store)
    figure = go.Figure()
    for name, time, data, _unit in series:
        figure.add_trace(go.Scattergl(x=time, y=data, mode="lines",
                                      name=f"{_belt_label(name, labels)}: pull-out"))
    fired = _get(values, "pretensioner_firing_time")
    pulled = _get(values, "pretensioner_pull_in_time")
    if fired is not None and pulled is not None:
        figure.add_vrect(x0=fired, x1=pulled, line_width=0, layer="below",
                         fillcolor=style.BELT_COLORS["pretension"],
                         annotation_text="pretensioner pulls belt in",
                         annotation_position="bottom left")
    figure.update_layout(title="Retractor: belt pulled in / paid out", xaxis_title="time [ms]",
                         yaxis_title="pull-out [mm]", **GRAPH_LAYOUT)
    return figure


def _belt_contact_figure(store: Optional[dict]) -> go.Figure:
    series = _signals(store, BELT, r"^contact-.*_resultant_force$")
    labels = _belt_labels(store)
    figure = go.Figure()
    quiet, loaded = [], []
    for name, time, data, _unit in series:
        label = _belt_label(name, labels)
        figure.add_trace(go.Scattergl(x=time, y=data, mode="lines", name=label))
        finite = [v for v in data if v == v]
        (quiet if not finite or max(finite) < 0.05 else loaded).append(label)
    figure.update_layout(title="Belt-to-body contact force", xaxis_title="time [ms]",
                         yaxis_title="contact force [kN]", **GRAPH_LAYOUT)
    if quiet:
        figure.add_annotation(
            text="Near zero: " + ", ".join(quiet) + "."
                 + (" The belt load goes through: " + ", ".join(loaded) + "."
                    if loaded else ""),
            showarrow=False, xref="paper", yref="paper", x=0, y=1.08, xanchor="left",
            font=dict(size=11))
    return figure


def _mark_limiter(figure: go.Figure, values: Dict[str, float]) -> None:
    """Dashed line at the nominal limiter level; a dotted line where it was reached."""
    level = _get(values, "load_limiter_level")
    if level is None:
        return
    reached = _get(values, "load_limiter_reached")
    figure.add_hline(y=level, line_dash="dash", line_color=style.LIMITER_MARK_COLOR,
                     annotation_text=f"limiter level {level:.1f} kN"
                     + ("" if reached else " (not reached)"),
                     annotation_position="top left")
    onset = _get(values, "load_limiter_onset")
    if reached and onset is not None:
        figure.add_vline(x=onset, line_dash="dot", line_color=style.LIMITER_MARK_COLOR,
                         annotation_text=f"limiter engaged {onset:.0f} ms",
                         annotation_position="bottom right")


def run_name(output_dir: Optional[str]) -> str:
    """Name of a workspace simulation (``<date>_<name>/data/processed``) without the
    date its folder starts with; empty for results outside a workspace."""
    from GUI.layout.pages.project_table import display_name

    path = Path(output_dir or "")
    if path.name != "processed" or path.parent.name != "data":
        return ""
    return display_name(path.parent.parent.name)[0]


def _outdated_version(status: Optional[dict]) -> Optional[str]:
    """The HIVE analysis version of stored results older than this HIVE, else None."""
    if not status or status.get("example"):
        return None
    version = str(status.get("hive_analysis_version") or "unknown")
    return None if version == ANALYSIS_VERSION else version


def _outdated_text(version: str) -> str:
    return (f"These results come from an older HIVE analysis ({version}; this HIVE writes "
            f"{ANALYSIS_VERSION}), so newer values and charts are missing. Press "
            "'Analyse again' in the HIVE workspace to update them.")


def _limiter_parts(store: Optional[dict]) -> Dict[str, Dict[str, Tuple[np.ndarray, np.ndarray]]]:
    """``{kind: {label: (x, y)}}`` for kind limiter / limiterpayout / limitercurve."""
    out: Dict[str, Dict[str, Tuple[np.ndarray, np.ndarray]]] = {}
    for name, data in _extra_series(store, BELT_EXTRA_CSV).items():
        kind, _sep, label = name.partition("|")
        if kind.startswith("limiter"):
            out.setdefault(kind, {})[label] = data
    return out


def _limiter_curve_figure(store: Optional[dict], values: Dict[str, float]) -> go.Figure:
    """Force against pay-out: the run (solid) on the model's curve (dashed)."""
    parts = _limiter_parts(store)
    figure = go.Figure()
    for index, (label, (_time, force)) in enumerate(parts.get("limiter", {}).items()):
        color = style.LIMITER_COLORS[index % len(style.LIMITER_COLORS)]
        payout = parts.get("limiterpayout", {}).get(label)
        curve = parts.get("limitercurve", {}).get(label)
        knee_x = _get(values, f"limiter_level_payout[{label}]")
        knee_y = _get(values, f"limiter_level[{label}]")
        if curve is not None and curve[0].size:
            keep = curve[0] >= 0
            x, y = curve[0][keep], curve[1][keep]
            reach = float(np.nanmax(payout[1])) if payout is not None else 0.0
            limit = max(2.0 * reach, 1.5 * (knee_x or 0.0), 1.0)
            if x.size and x[-1] > limit:                # cut the long tail of the curve
                k = int(np.argmax(x > limit))
                x, y = np.append(x[:k], limit), np.append(y[:k], np.interp(limit, x, y))
            figure.add_trace(go.Scatter(x=x, y=y, mode="lines", name=f"{label}: model curve",
                                        line=dict(color=color, dash="dash")))
        if payout is not None:
            n = min(payout[1].size, force.size)
            absorbed = cumulative_limiter_energy(_time[:n], force[:n], payout[1][:n])
            note = f" · {absorbed[-1]:.1f} J absorbed" if absorbed.size else ""
            figure.add_trace(go.Scattergl(x=payout[1][:n], y=force[:n], mode="lines",
                                          name=f"{label}: this run{note}",
                                          meta=f"{label}: this run", line=dict(color=color)))
        if knee_x is not None and knee_y is not None:
            figure.add_trace(go.Scatter(
                x=[knee_x], y=[knee_y], mode="markers+text", showlegend=False,
                marker=dict(size=10, symbol="circle-open", color=color, line=dict(width=2)),
                text=[f"limiter level {knee_y:.1f} kN"], textposition="bottom right"))
    figure.update_layout(title="Load limiters: force vs pay-out", xaxis_title="pay-out [mm]",
                         yaxis_title="force [kN]", **GRAPH_LAYOUT)
    return figure


# --- Neck ligaments -------------------------------------------------------------
def _nij_line(values: Dict[str, float]) -> str:
    nij = values.get("Nij")
    if nij is None:
        return "Neck forces (Nij) not assessed: no neck load cell or head mass"
    how = "measured" if values.get("Nij_method_measured") else "calculated, indicative"
    return f"Nij = {nij:.2f} ({how}; FMVSS 208 limit 1.0)"


def _load_cell_line(values: Dict[str, float]) -> str:
    femur = [values[k] for k in ("femur_left_peak_force", "femur_right_peak_force")
             if k in values]
    lumbar = values.get("lumbar_peak_force")
    if not femur and lumbar is None:
        return "Femur and lumbar forces need load cells in the simulation"
    parts = []
    if femur:
        parts.append(f"femur max {max(femur):.1f} kN (FMVSS 208 limit 10 kN)")
    if lumbar is not None:
        parts.append(f"lumbar (L2) {lumbar:.1f} kN")
    return "Load cells: " + ", ".join(parts)


def _neck_loads_figure(store: Optional[dict]) -> go.Figure:
    """Upper-neck axial force and moment; measured solid, calculated dashed."""
    from restraint_system_analysis.neck_loads import read_neck_load_series

    series = read_neck_load_series((store or {}).get("neck_loads_csv"))
    figure = go.Figure()
    colors = style.colorway()
    for method, dash in (("measured", None), ("calculated", "dash")):
        data = series.get(method)
        if not data:
            continue
        figure.add_trace(go.Scattergl(x=data["time"], y=data["Fz"] * 1000.0, mode="lines",
                                      name=f"Axial force, {method} [N]",
                                      line=dict(color=colors[0], dash=dash)))
        figure.add_trace(go.Scattergl(x=data["time"], y=data["My"], mode="lines", yaxis="y2",
                                      name=f"Bending moment, {method} [Nm]",
                                      line=dict(color=colors[3 % len(colors)], dash=dash)))
    figure.update_layout(title="Upper-neck loads (tension +, flexion +)",
                         xaxis_title="time [ms]", yaxis_title="axial force [N]",
                         yaxis2=dict(title="bending moment [Nm]", overlaying="y",
                                     side="right"), **GRAPH_LAYOUT)
    if not figure.data:
        figure.add_annotation(text="No neck loads (no load cell output and no head mass "
                                   "in d3hsp)", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _knee_peak_figure(values: Dict[str, float]) -> go.Figure:
    """Peak strain per knee ligament, left and right."""
    labels = ligament_labels(load_hbm_dictionary())
    figure = go.Figure()
    colors = style.side_colors()
    for side, name in (("L", "Left"), ("R", "Right")):
        keys = [k for k in labels if f"knee_strain_{k}_{side}" in values]
        if not keys:
            continue
        figure.add_trace(go.Bar(
            x=[labels[k] for k in keys],
            y=[values[f"knee_strain_{k}_{side}"] for k in keys],
            name=name, marker_color=colors[side], offsetgroup=side,
            customdata=[[values.get(f"knee_elongation_{k}_{side}", math.nan),
                         values.get(f"knee_strain_time_{k}_{side}", math.nan)] for k in keys],
            hovertemplate=name + ", %{x}: %{y:.1f} % at %{customdata[1]:.0f} ms<br>largest "
                                 "elongation of a spring %{customdata[0]:.1f} mm<extra></extra>"))
        figure.add_trace(go.Scatter(
            x=[labels[k] for k in keys],
            y=[values.get(f"knee_strand_strain_{k}_{side}") for k in keys],
            name=f"{name}: most stretched spring", mode="markers", offsetgroup=side,
            marker=dict(symbol="diamond-open", size=9, color=colors[side]),
            hovertemplate=name + ", most stretched spring: %{y:.1f} %<extra></extra>"))
    figure.update_layout(title="Knee ligament strain, peak", yaxis_title="strain [%]",
                         barmode="group", scattermode="group", **GRAPH_LAYOUT)
    return figure


def _knee_time_figure(store: Optional[dict]) -> go.Figure:
    """Strain over time, one panel per knee ligament with left and right."""
    from plotly.subplots import make_subplots

    labels = ligament_labels(load_hbm_dictionary())
    series = _extra_series(store, KNEE_CSV)
    keys = [k for k in labels if any(n.split("|", 1)[0] == k for n in series)]
    if not keys:
        return go.Figure()
    columns = 3
    rows = (len(keys) + columns - 1) // columns
    figure = make_subplots(rows=rows, cols=columns, shared_xaxes="all", shared_yaxes="all",
                           subplot_titles=[labels[k] for k in keys],
                           horizontal_spacing=0.04, vertical_spacing=0.14)
    colors, named = style.side_colors(), set()
    for index, key in enumerate(keys):
        for side, text in (("L", "Left"), ("R", "Right")):
            if f"{key}|{side}" not in series:
                continue
            time, strain = series[f"{key}|{side}"]
            figure.add_trace(go.Scattergl(
                x=time, y=strain, mode="lines", name=text, legendgroup=side,
                showlegend=side not in named, line=dict(color=colors[side], width=2),
                meta=f"{labels[key]}, {text.lower()}"),   # panel name on the compare page
                row=index // columns + 1, col=index % columns + 1)
            named.add(side)
    for row in range(1, rows + 1):
        figure.update_yaxes(title_text="strain [%]", row=row, col=1)
    figure.update_xaxes(showticklabels=True)
    for index in range(max(0, len(keys) - columns), len(keys)):   # lowest panel per column
        figure.update_xaxes(title_text="time [ms]", row=index // columns + 1,
                            col=index % columns + 1)
    figure.update_annotations(font_size=12)
    figure.update_layout(title="Knee ligament strain over time", height=240 * rows + 140,
                         **GRAPH_LAYOUT)
    return figure


def _max_side(values: Dict[str, float], key: str) -> Optional[float]:
    """The higher of ``{key}_L`` and ``{key}_R`` (None when neither exists)."""
    found = [values[f"{key}_{side}"] for side in ("L", "R") if f"{key}_{side}" in values]
    return max(found) if found else None


def _femur_curve_note(status: Optional[dict]) -> str:
    """The femur risk curves were calibrated on the VIVA+ 50F femur; say so when
    this run's occupant model file does not name a 50F model."""
    occupant = dict((status or {}).get("occupant", {}))
    name = f"{occupant.get('model', '')} {occupant.get('file', '')}"
    if "50f" in name.lower():
        return ""
    return "; curve made for the VIVA+ 50F femur, indicative here"


def _bone_label(name: str) -> str:
    """'LX-Bone-Femur-Cortical-Proximal-L' -> 'Femur proximal L'."""
    words = [w for w in re.sub(r"^(LX-Bone|PE-Pelvic|PE-Bone|NE-Vertebra)-", "", name)
             .split("-") if w not in ("Cortical", "M")]
    if not words:
        return name
    # first word as written (Femur, Ilium, C3), then lower case; side letter as is
    return " ".join([words[0]] + [w if w in ("L", "R") else w.lower() for w in words[1:]])


def _bone_strain_figure(values: Dict[str, float], pattern: str, title: str) -> go.Figure:
    """Bars: 99th percentile cortical strain per bone, diamonds: max element."""
    names = [k[:-len("_99PS")] for k in values
             if k.endswith("_99PS") and re.search(pattern, k)]
    figure = go.Figure()
    if not names:
        return figure
    labels = [_bone_label(n) for n in names]
    figure.add_trace(go.Bar(
        x=labels, y=[100 * values[f"{n}_99PS"] for n in names],
        name="99th percentile of the elements", marker_color=style.NEUTRAL,
        hovertemplate="%{x}: %{y:.2f} %<extra></extra>"))
    figure.add_trace(go.Scatter(
        x=labels, y=[100 * values[n + "_MPS"] if n + "_MPS" in values else None
                     for n in names],
        mode="markers", marker=dict(symbol="diamond-open", size=9, color=style.NEUTRAL),
        name="Highest single element", hovertemplate="%{x}: %{y:.2f} %<extra></extra>"))
    figure.update_layout(title=title, yaxis_title="max principal strain [%]",
                         **GRAPH_LAYOUT)
    # Keep the bars readable: single elements far above them (often one
    # element at a contact) are cut off; hover still shows their value.
    top = 2.5 * max(100 * values[f"{n}_99PS"] for n in names)
    if top > 0 and any(100 * values.get(n + "_MPS", 0) > top for n in names):
        figure.update_yaxes(range=[0, top])
    return figure


def _ligament_line(values: Dict[str, float]) -> str:
    assessed = _get(values, "neck_ligaments_assessed")
    if not assessed:
        return "Neck ligament strain n/a (no output file contains it)"
    reached = (_get(values, "neck_ligaments_between_limits") or 0) + (
        _get(values, "neck_ligaments_above_upper") or 0)
    source = _get(values, "neck_ligaments_from_elout")
    read_from = ("" if source is None
                 else " (read from the binout, elout)" if source else " (read from the d3plot)")
    return (f"Neck ligaments: {reached:.0f} of {assessed:.0f} stretched into the "
            f"laboratory failure range{read_from}")


_LEVEL_ORDER = ("OC-C1", "C1-C2", "C2-C3", "C3-C4", "C4-C5", "C5-C6", "C6-C7", "C7-T1")


def _ligament_rows(store: Optional[dict]) -> List[dict]:
    rows = read_ligament_table((store or {}).get("ligament_csv"))
    order = {level: index for index, level in enumerate(_LEVEL_ORDER)}
    return sorted(rows, key=lambda r: (order.get(r["level"], 99), r["ligament_type"]))


def _ligament_label(row: dict) -> str:
    return f"{row['level']} {row['ligament_type']}".strip()


def _ligament_figure(rows: List[dict]) -> go.Figure:
    figure = go.Figure()
    rows = [r for r in rows if r["lower_limit_pct"] is not None]
    if not rows:
        figure.add_annotation(text="No ligament strain available",
                              showarrow=False, xref="paper", yref="paper", x=0.5, y=0.5)
        return figure
    labels = [_ligament_label(r) for r in rows]
    band_x: List[Optional[float]] = []
    band_y: List[Optional[str]] = []
    for row, label in zip(rows, labels):
        band_x += [row["lower_limit_pct"], row["upper_limit_pct"], None]
        band_y += [label, label, None]
    figure.add_trace(go.Scatter(x=band_x, y=band_y, mode="lines",
                                line=dict(color=style.LIGAMENT_BAND, width=14),
                                name="Laboratory failure range", hoverinfo="skip"))
    figure.add_trace(go.Bar(
        x=[r["peak_median_strain_pct"] for r in rows], y=labels, orientation="h",
        marker_color=[style.LIGAMENT_STATUS_COLORS[r["status"]] for r in rows],
        name="Peak strain (median of elements)", width=0.5, showlegend=False,
        customdata=[[r["peak_time_ms"], r["lower_limit_pct"], r["upper_limit_pct"],
                     r["status"]] for r in rows],
        hovertemplate="%{y}<br>%{x:.1f} % at %{customdata[0]:.0f} ms<br>failure range "
                      "%{customdata[1]:g}-%{customdata[2]:g} %<br>%{customdata[3]}"
                      "<extra></extra>"))
    figure.add_trace(go.Scatter(
        x=[r["peak_element_strain_pct"] for r in rows], y=labels, mode="markers",
        marker=dict(symbol="diamond-open", size=8, color=style.NEUTRAL),
        name="Most stretched single element",
        hovertemplate="%{y}<br>single element %{x:.1f} %<extra></extra>"))
    # Legend entries for the bar colours (the bars themselves have one colour each).
    for status, text in (("below limits", "Peak strain: below the failure range"),
                         ("between limits", "Peak strain: inside the failure range"),
                         ("above upper limit", "Peak strain: above the failure range")):
        figure.add_trace(go.Bar(x=[None], y=[None], orientation="h", name=text,
                                marker_color=style.LIGAMENT_STATUS_COLORS[status]))
    # Keep the bars readable: single elements far beyond the limits are clipped
    # (their values are in the table below).
    top = max(max(r["peak_median_strain_pct"] for r in rows),
              max(r["upper_limit_pct"] for r in rows))
    layout = dict(GRAPH_LAYOUT, margin=dict(GRAPH_LAYOUT["margin"], l=270))
    figure.update_layout(
        title="Neck ligament stretch vs laboratory failure strain",
        xaxis=dict(title="strain [%]", range=[0, 1.25 * top]), barmode="overlay",
        height=max(360, 22 * len(rows) + 200), yaxis=dict(autorange="reversed"), **layout)
    return figure


def _ligament_table(rows: List[dict]) -> html.Div:
    if not rows:
        return html.Div()
    def table(selected: List[dict]) -> dbc.Table:
        return dbc.Table(
            [html.Thead(html.Tr([html.Th(h) for h in (
                "Ligament", "Peak strain [%]", "Time [ms]", "Single element [%]",
                "Failure range [%]", "Result")]))]
            + [html.Tbody([html.Tr([
                html.Td(_ligament_label(r), title=r["ligament"]),
                html.Td(f"{r['peak_median_strain_pct']:.1f}"),
                html.Td(f"{r['peak_time_ms']:.0f}"),
                html.Td(f"{r['peak_element_strain_pct']:.1f}"),
                html.Td("-" if r["lower_limit_pct"] is None
                        else f"{r['lower_limit_pct']:g}-{r['upper_limit_pct']:g}"),
                html.Td(r["status"], style={"color": style.LIGAMENT_STATUS_COLORS[r["status"]]}),
            ]) for r in selected])], bordered=True, size="sm")
    reached = [r for r in rows if r["status"] in ("between limits", "above upper limit")]
    return html.Div([
        html.H5("Ligaments stretched into the failure range"),
        table(reached) if reached else html.Div("None.", className="text-success mb-2"),
        dbc.Accordion([dbc.AccordionItem(table(rows), title="All neck ligaments")],
                      start_collapsed=True, className="mb-3"),
    ])


# --- Simulation quality -----------------------------------------------------------
def _quality_card(values: Dict[str, float]) -> dbc.Col:
    hourglass = _get(values, "quality_hourglass_ratio")
    added = _get(values, "quality_added_mass_percent")
    checks = [v for v in (_get(values, "quality_hourglass_ok"),
                          _get(values, "quality_added_mass_ok")) if v is not None]
    if not checks:
        label, color = "Not assessed", NOT_ASSESSED
    elif all(checks):
        label, color = "Pass", "success"
    else:
        label, color = "Check", "danger"
    return dbc.Col(dbc.Card([
        dbc.CardHeader(html.Div([html.B("Simulation quality"),
                                 _badge(label, color, className="ms-2")])),
        dbc.CardBody([
            html.H2(label, className=("" if color == NOT_ASSESSED else f"text-{color}")
                    + " mb-1",
                    style={"fontFamily": style.NUMERIC_FONT}),
            html.Div("numerical checks of Euro NCAP CP 551", className="mb-2"),
            html.Ul([html.Li(line, className="small text-muted") for line in (
                f"Hourglass energy: {hourglass:.1f} % of internal energy (limit 10 %)"
                if hourglass is not None else "Hourglass energy n/a",
                f"Added mass: {added:.3f} % of model mass (limit 5 %)"
                if added is not None else "Added mass n/a")], className="mb-0 ps-3"),
        ]),
    ], color=None if color == NOT_ASSESSED else color, outline=True, className="h-100"),
        md=6, lg=3, className="mb-3")


def _check_badge(ok: Optional[float]) -> dbc.Badge:
    if ok is None:
        return _badge("n/a", NOT_ASSESSED)
    return dbc.Badge("Pass", color="success") if ok else dbc.Badge("Fail", color="danger")


def _quality_checks(values: Dict[str, float]) -> html.Div:
    def number(key: str, fmt: str) -> str:
        value = _get(values, key)
        return "n/a" if value is None else fmt.format(value)
    hourglass, added = QUALITY_LIMITS["hourglass"], QUALITY_LIMITS["added_mass"]
    spikes = _get(values, "quality_energy_spikes") or 0
    internal = _get(values, "quality_internal_energy_max")
    # no ratio although internal energy exists: it stayed ~0 (e.g. settling run)
    no_reference = (f"n/a: internal energy stays near zero (max {internal:.2g} J), "
                    "so a share of it means nothing" if internal is not None else "n/a")
    ratio_from = _get(values, "quality_energy_ratio_from")

    def hourglass_text(key: str) -> str:
        return no_reference if _get(values, key) is None else number(key, "{:.1f} %")

    rows = [
        ("Hourglass energy (full model)", hourglass_text("quality_hourglass_ratio"),
         f"< {hourglass.value:g} {hourglass.unit}",
         _check_badge(_get(values, "quality_hourglass_ok"))),
        ("Mass added by mass scaling", number("quality_added_mass_percent", "{:.3f} %"),
         f"< {added.value:g} {added.unit}",
         _check_badge(_get(values, "quality_added_mass_ok"))),
        ("Hourglass energy (human body model only)",
         hourglass_text("quality_hbm_hourglass_ratio"),
         "monitored, no limit", dbc.Badge("Info", color="info")),
        ("Energy ratio at the end", number("quality_energy_ratio_final", "{:.3f}"),
         "close to 1", dbc.Badge("Info", color="info")),
        ("Energy ratio furthest from 1" + (" (one-sample spikes left out)" if spikes else ""),
         number("quality_energy_ratio_extreme", "{:.2f}") + " at "
         + number("quality_energy_ratio_extreme_time", "{:.0f} ms")
         + ("" if ratio_from is None else
            f" (from {ratio_from:.0f} ms: before, the energy it is divided by is still ~0)"),
         "close to 1", dbc.Badge("Info", color="info")),
        ("One-sample energy spikes",
         "none" if not spikes else
         f"{spikes:.0f}, first at " + number("quality_energy_spike_time", "{:.0f} ms")
         + (", kinetic energy " + number("quality_energy_spike_kinetic", "{:.3g} J")
            if _get(values, "quality_energy_spike_kinetic") is not None else ""),
         "none; else check d3hsp and the model at that time",
         dbc.Badge("Check", color="warning") if spikes else _check_badge(
             None if _get(values, "quality_energy_spikes") is None else 1.0)),
        ("Lowest contact sliding energy", number("quality_sliding_energy_min", "{:.0f} J"),
         "should not be clearly negative", dbc.Badge("Info", color="info")),
        ("Simulation end time", number("quality_end_time", "{:.0f} ms"),
         "at least the protocol end time", dbc.Badge("Info", color="info")),
    ]
    return html.Div([
        dbc.Table(
            [html.Thead(html.Tr([html.Th("Check"), html.Th("Value"), html.Th("Requirement"),
                                 html.Th("Result")]))]
            + [html.Tbody([html.Tr([html.Td(a), html.Td(b), html.Td(c), html.Td(d)])
                           for a, b, c, d in rows])], bordered=True, size="sm"),
        html.Div(["Limits: Euro NCAP CP 551", _info(
            "Euro NCAP CP 551 v1.1, sec. 5.2.1. CP 551 also asks for less than 10 mm "
            "H-point settling in the first 5 ms; that needs an H-point history node, "
            "which HIVE does not look for, so that check is not made here. A one-sample spike is a single output value "
            "more than 10 times off the median of the 5 samples on each side (HIVE's "
            "screening rule, no standard). A real energy change builds up over several "
            "output steps, so a spike points at an output glitch or a sudden model event "
            "(e.g. a prescribed curve ending).", "restraint-info-cp551")],
            className="text-muted small mb-3"),
    ])


def _quality_series(store: Optional[dict], names: Sequence[str],
                    scale: float = 1.0) -> List[go.Scattergl]:
    traces = []
    path = (store or {}).get("region_csvs", {}).get(QUALITY)
    if not path or not Path(path).is_file():
        return traces
    metadata, values = read_dynasaur_csv(path)
    columns = {str(metadata.iloc[1, c]).strip(): c for c in range(1, metadata.shape[1])
               if "time" not in str(metadata.iloc[2, c]).lower()}
    for name in names:
        column = columns.get(name)
        if column is None:
            continue
        label = ENERGY_LABELS.get(name.replace("hbm_", ""), name.replace("_", " "))
        if name.startswith("hbm_"):
            label = "Human body model: " + label.split(" (")[0].lower()
        traces.append(go.Scattergl(
            x=values.iloc[:, column - 1], y=values.iloc[:, column] * scale, mode="lines",
            name=label, line=dict(color=style.ENERGY_COLORS.get(name.replace("hbm_", "")),
                                  dash="dot" if name.startswith("hbm_") else None)))
    return traces


def _quality_figure(store: Optional[dict], names: Sequence[str], title: str, y_title: str,
                    scale: float = 1.0) -> go.Figure:
    figure = go.Figure(_quality_series(store, names, scale))
    figure.update_layout(title=title, xaxis_title="time [ms]", yaxis_title=y_title,
                         **GRAPH_LAYOUT)
    if not figure.data:
        figure.add_annotation(text="No data available", showarrow=False,
                              xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


# --- Signal browser ---------------------------------------------------------------
def _signal_channels(path: str) -> List[Tuple[int, int, str, float, str]]:
    """(time column, value column, label, factor, unit) of every time history in a CSV."""
    data = read_csv_data(None, path)
    metadata, _values = read_dynasaur_csv(path)
    channels = []
    for time_index, value_index in find_measurement_pairs(data):
        factor, unit = _unit_factor(str(metadata.iloc[METADATA_ROWS - 1, value_index]))
        name = str(metadata.iloc[1, value_index]).strip()
        channels.append((time_index, value_index, _friendly(name), factor,
                         unit or data.metadata[value_index]["unit"]))
    return channels


def register_callbacks(app: Dash) -> None:
    # the filter icon in the toolbar of the time charts
    script = Path(__file__).with_name("chart_filter.js").read_text(encoding="utf-8")
    app.index_string = app.index_string.replace(
        "</head>", f"<script>{script}</script></head>")

    # A chart without data (output missing in the run, or values not computed by
    # the HIVE version that analysed it) is not shown at all.
    for graph_id in GRAPH_IDS:
        app.clientside_callback(
            "function (figure) { return (figure && figure.data && figure.data.length)"
            " ? 'mb-3' : 'd-none'; }",
            Output(f"{graph_id}-box", "className"),
            Input(graph_id, "figure"),
        )

    """Connect the main-page button and the restraint page plots."""

    @app.callback(
        Output(RESTRAINT_RESULTS_STORE_ID, "data"),
        Output("url", "pathname", allow_duplicate=True),
        Input(RESTRAINT_BUTTON_ID, "n_clicks"),
        prevent_initial_call=True,
    )
    def start_restraint_analysis(n_clicks: Optional[int]):
        if not n_clicks:
            return no_update, no_update
        from restraint_system_analysis.pipeline import main as run_pipeline
        try:
            results = run_pipeline()
        except Exception as error:  # report any backend failure on the page
            return {"error": f"{type(error).__name__}: {error}"}, RESTRAINT_PAGE_PATH
        if results is None:
            return no_update, no_update
        return results.to_store(), RESTRAINT_PAGE_PATH

    @app.callback(
        Output(RESTRAINT_RESULTS_STORE_ID, "data", allow_duplicate=True),
        Input("restraint-load-example", "n_clicks"),
        prevent_initial_call=True,
    )
    def load_example(n_clicks: Optional[int]):
        if not n_clicks:
            raise PreventUpdate
        from restraint_system_analysis.example import example_results
        try:
            return example_results().to_store()
        except OSError as error:
            return {"error": f"{type(error).__name__}: {error}"}

    @app.callback(
        Output(PROGRESS_OVERLAY_ID, "style"),
        Output("restraint-progress-bar", "value"),
        Output("restraint-progress-bar", "label"),
        Output("restraint-progress-message", "children"),
        Output("restraint-progress-elapsed", "children"),
        Input("restraint-progress-interval", "n_intervals"),
        State(PROGRESS_OVERLAY_ID, "style"),
    )
    def poll_progress(_n, current_style):
        from restraint_system_analysis import progress
        state = progress.snapshot()
        if not state["active"]:
            if current_style == _OVERLAY_HIDDEN:
                raise PreventUpdate
            return _OVERLAY_HIDDEN, 0, "", "", ""
        percent = round(100 * float(state["fraction"]))
        minutes, seconds = divmod(int(state["elapsed"]), 60)
        elapsed = f"Elapsed {minutes:d}:{seconds:02d}"
        step = int(state.get("step_elapsed") or 0)
        if step >= 10:  # a long step: show that it is still working
            step_minutes, step_seconds = divmod(step, 60)
            elapsed += f" (this step {step_minutes:d}:{step_seconds:02d})"
        return (_OVERLAY_SHOWN, percent, f"{percent} %", state["message"], elapsed)

    @app.callback(
        [Output(section_id, "style") for section_id in SECTION_IDS.values()],
        [Input(f"restraint-{key.lower()}-button", "n_clicks") for key in SECTION_IDS],
    )
    def show_section(*_clicks):
        triggered = str(ctx.triggered_id or "restraint-overview-button")
        visible = next((key for key in SECTION_IDS
                        if triggered == f"restraint-{key.lower()}-button"), "overview")
        return [{"display": "block"} if key == visible else {"display": "none"}
                for key in SECTION_IDS]

    @app.callback(
        Output(RESTRAINT_STATUS_ID, "children"),
        Output("restraint-summary-cards", "children"),
        Output("restraint-ais-graph", "figure"),
        Output("restraint-overview-table", "children"),
        Output("restraint-unavailable", "children"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_overview(store: Optional[dict]):
        if not store:
            return ("No analysis run yet. Start it from the main page.",
                    None, go.Figure(), None, None)
        if store.get("error"):
            return (dbc.Alert(f"Analysis failed: {store['error']}", color="danger"),
                    None, go.Figure(), None, None)
        status = _load_status(store)
        values = _values(status)
        invalid = _invalid(status)
        age = _age(values)
        rows = [
            ("HIC15", _get(values, "HIC15"), "", HIC15_LIMITS),
            ("BrIC", _get(values, "BrIC"), "", BRIC_LIMITS),
            ("Nij (load cell)" if values.get("Nij_method_measured")
             else "Nij (from head motion, indicative)", values.get("Nij"), "",
             {"FMVSS 208": NECK_LIMITS["Nij FMVSS 208"]}),
            ("NIC max", _get(values, "NIC_max"), "m²/s²", NIC_LIMITS),
            ("Chest deflection", _get(values, "chest_deflection_max"), "mm",
             CHEST_DEFLECTION_LIMITS),
        ]
        table = html.Div([
            dbc.Table(
                [html.Thead(html.Tr([html.Th("Criterion"), html.Th("Value"),
                                     html.Th("Limits (indicative)")]))]
                + [html.Tbody([html.Tr([
                    html.Td(name),
                    html.Td("n/a" if value is None else
                            f"{value:.3g} {unit} (not valid)".replace("  ", " ")
                            if _get(invalid, _OVERVIEW_KEYS.get(name, name))
                            else f"{value:.3g} {unit}".strip()),
                    html.Td(_limit_badges(
                        index, None if _get(invalid, _OVERVIEW_KEYS.get(name, name))
                        else value, limits)),
                ]) for index, (name, value, unit, limits) in enumerate(rows)])],
                bordered=True, size="sm",
            ),
            html.Div(["Red: limit exceeded · green: limit met · grey: not evaluated "
                      "(no value, or not valid because the output was saved too rarely), "
                      "or a reference value without pass/fail (BrIC = 1)",
                      _info(
                "Hover a limit badge to see where the limit comes from.",
                "restraint-info-badges")], className="text-muted small mb-3"),
        ])
        if status.get("example"):
            message = html.Span([html.B("Example results: "),
                                 status.get("simulation_dir", "")],
                                className="text-info")
        else:
            reused = bool(store.get("reused"))
            note = [store["note"], html.Br()] if store.get("note") else []
            message = html.Span(
                ["Earlier results loaded" if reused else "Results ready", _info(
                    note + [f"Results folder: {store.get('output_dir')}"],
                    "restraint-info-results", placement="bottom")],
                className="text-info" if reused else None)
            name = run_name(store.get("output_dir"))
            if name:
                message = html.Span([html.B(name, className="fs-5 text-body"), html.Br(),
                                     message])
        version = _outdated_version(status)
        if version:
            message = html.Span([message, html.Br(), html.Span(
                _outdated_text(version), className="small text-warning")])
        occupant = _occupant_text(status)
        if occupant:
            message = html.Span([message, html.Br(), html.Span(occupant, className="small")])
        return (message, [_list_file_alert(status), _sampling_alert(status),
                          _summary_cards(values, age, invalid, _belt_labels(store))],
                _ais_figure(values, age), table, _unavailable(status))

    @app.callback(
        Output("restraint-energy-text", "children"),
        Output("restraint-energy-window-graph", "figure"),
        Output("restraint-energy-table", "children"),
        Output("restraint-energy-charts", "style"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_energy(store: Optional[dict]):
        status = _load_status(store)
        if not status:
            return None, go.Figure(), None, {"display": "none"}
        values = _values(status)
        return (energy_view.sentence(values, status), energy_view.window_figure(values),
                energy_view.table(values),
                {} if energy_view.shares(values) else {"display": "none"})

    @app.callback(
        Output("restraint-energy-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
        Input("restraint-energy-unit", "value"),
    )
    def update_energy_stack(store: Optional[dict], unit: str):
        return energy_view.stack_figure((store or {}).get("output_dir"), unit)

    @app.callback(
        Output("restraint-motion-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
        Input("restraint-motion-frame", "value"),
    )
    def update_motion(store: Optional[dict], frame: str):
        return _motion_figure(store, frame)

    @app.callback(
        Output("restraint-head-plain", "children"),
        Output("restraint-head-metrics", "children"),
        Output("restraint-head-risk-graph", "figure"),
        Output("restraint-head-acceleration-graph", "figure"),
        Output("restraint-head-omega-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_head(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        hic = _get(values, "HIC15")
        risk = _get(values, "HIC15_risk_AIS3+")
        invalid = _invalid(status)
        hic_valid = not _get(invalid, "HIC15")
        plain = _plain(
            "HIC measures how violently the head is shaken by a blow; crash-test "
            "dummies must stay below 700. "
            + ("HIC was not evaluated." if hic is None else
               f"Here HIC is {hic:.0f}, which corresponds to a {_pct(risk)} chance of a "
               "serious head injury." if hic_valid else
               _flagged(f"Here HIC is {hic:.0f}, but it is not valid", "HIC15", invalid)
               + ", so no injury risk is given.")
            + " BrIC and DAMAGE describe brain strain from head rotation.")
        cards = _metric_cards([
            ("HIC15", hic, "", _flagged("head impact severity (limit 700)", "HIC15",
                                        invalid)),
            ("Serious head injury (AIS 3+)", risk, "%", "from HIC (NHTSA)"),
            ("BrIC", _get(values, "BrIC"), "",
             "brain rotation; 1.0 is a reference value, not an injury limit"),
            ("Peak head acceleration",
             _get(values, "head_peak_resultant_acceleration"), "g",
             _flagged("CFC 1000, 1 g = gravity", "head_peak_resultant_acceleration",
                      invalid)),
            ("Brain injury AIS 1+ (DAMAGE)", _get(values, "DAMAGE_risk_AIS1"), "%",
             "VIVA+ risk function"),
            ("Brain injury AIS 2+ (DAMAGE)", _get(values, "DAMAGE_risk_AIS2"), "%",
             "VIVA+ risk function"),
            ("Brain injury AIS 4+ (DAMAGE)", _get(values, "DAMAGE_risk_AIS4+"), "%",
             "VIVA+ risk function"),
            ("DAMAGE", _get(values, "DAMAGE"), "", "maximum brain strain proxy"),
        ])
        return (
            plain,
            html.Div([cards, _unavailable(status, HEAD)]),
            _hic_risk_figure(hic if hic_valid else None),
            _time_figure(_signals(store, HEAD, r"resultant_acceleration"),
                         "Head acceleration", "acceleration"),
            _time_figure(_signals(store, HEAD, r"head_r[xyz]_velocity"),
                         "Head rotation speed (head-fixed axes)", "angular velocity"),
        )

    @app.callback(
        Output("restraint-neck-plain", "children"),
        Output("restraint-neck-metrics", "children"),
        Output("restraint-neck-loads-graph", "figure"),
        Output("restraint-neck-nic-graph", "figure"),
        Output("restraint-neck-acceleration-graph", "figure"),
        Output("restraint-neck-vertebra-graph", "figure"),
        Output("restraint-neck-ligament-plain", "children"),
        Output("restraint-neck-ligament-graph", "figure"),
        Output("restraint-neck-ligament-table", "children"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_neck(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        nic = _get(values, "NIC_max")
        invalid = _invalid(status)
        higher, lower = (limit.value for limit in NIC_LIMITS.values())
        plain = _plain(
            "NIC measures the whip-like motion between head and upper back. It was "
            "made for rear impacts (whiplash): Euro NCAP rates it good below "
            f"{higher:g} and poor above {lower:g} m²/s² in its rear-impact test. In a "
            "frontal crash it is indicative only, and it jumps when the head hits "
            "something, because it adds 0.2 × the head-to-T1 acceleration. "
            + (_flagged(f"Here NIC is {nic:.0f}.", "NIC_max", invalid)
               if nic is not None else "NIC was not evaluated."))
        nij = values.get("Nij")
        measured = values.get("Nij_method_measured")
        method = ("measured (load cell)" if measured else "calculated from head motion "
                  "(indicative)") if nij is not None else ""
        cards = _metric_cards([
            ("Nij", nij, "", _flagged(f"limit 1.0 (FMVSS 208), {method}", "Nij", invalid)
             if method else "needs a neck load cell or the head mass (d3hsp)"),
            ("NIC max", nic, "m²/s²",
             _flagged(f"Euro NCAP rear impact {higher:g} / {lower:g}; frontal: "
                      "indicative", "NIC_max", invalid)),
            ("Minor neck injury (AIS 1)", _get(values, "NIC_risk"), "%",
             "VIVA+ risk function"),
        ] + ([("Nij, calculated (cross-check)", values["Nij_calculated"], "",
               "from head motion; higher when the head hits something")]
             if "Nij_calculated" in values else []))
        if nij is not None:
            plain += (f" Nij combines the neck force and bending moment; here it is "
                      f"{nij:.2f} ({method}); above 1 fails FMVSS 208.")
        vertebrae = _bone_strain_figure(values, r"^NE-Vertebra-", "Neck vertebra strain")
        nic_series = _signals(store, NECK, r"(^|_)NIC$")
        figure = _time_figure(nic_series, "Neck Injury Criterion over time", "NIC")
        for label, limit in NIC_LIMITS.items():
            figure.add_hline(y=limit.value, line_dash="dash",
                             line_color=LIMIT_COLORS.get(limit.band, style.DANGER),
                             annotation_text=f"{label} ({limit.value:g}, rear impact)")
        return (
            plain,
            html.Div([cards, _unavailable(status, NECK)]),
            _neck_loads_figure(store),
            figure,
            _time_figure(_signals(store, NECK, r"x_acceleration"),
                         "Head and upper-back acceleration (fore-aft)", "acceleration"),
            vertebrae,
            _plain("Ligaments hold the neck vertebrae together. In a frontal crash the "
                   "head swings forward and the ligaments at the back of the neck are "
                   "stretched. " + _ligament_line(values) + ". The failure strains come "
                   "from tests on isolated ligaments, so they are indicative for the human "
                   "body model."),
            _ligament_figure(_ligament_rows(store)),
            _ligament_table(_ligament_rows(store)),
        )

    @app.callback(
        Output("restraint-thorax-plain", "children"),
        Output("restraint-thorax-metrics", "children"),
        Output("restraint-thorax-nfr-graph", "figure"),
        Output("restraint-thorax-deflection-graph", "figure"),
        Output("restraint-thorax-rib-strain-graph", "figure"),
        Output("restraint-thorax-rib-risk-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_thorax(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        age = _age(values)
        expected = _get(values, f"expected_fractured_ribs_{age}YO")
        serious = _get(values, f"thorax_risk_AIS3+_{age}YO")
        plain = _plain(
            "The seat belt loads the chest. Older bones break more easily, so the "
            f"risk depends on age; here it is {_age_text(values)}. The age is an "
            "input of the simulation, so HIVE does not change it. "
            + (f"For a {age}-year-old about {expected:.1f} ribs are expected to break; "
               f"the chance of 3 or more broken ribs (serious, AIS 3) is "
               f"{_pct(serious)}." if expected is not None else ""))
        cards = _metric_cards([
            ("Chest compression", _get(values, "chest_deflection_max"), "mm",
             "mid-sternum to T8"),
            ("Expected broken ribs", expected, "", f"age {age} (model)"),
            ("At least 1 broken rib", _get(values, f"thorax_risk_AIS1+_{age}YO"), "%",
             "AIS 1+"),
            ("3 or more broken ribs", serious, "%", "AIS 3+ (serious)"),
        ])
        return (
            plain,
            html.Div([cards, _unavailable(status, THORAX)]),
            _nfr_figure(values, age),
            _deflection_figure(store, status),
            _rib_figure(values, "_max_strain", "Peak tensile strain per rib",
                        "strain [-]"),
            _rib_figure(values, f"_fracture_risk_{age}YO",
                        f"Chance of fracture per rib, age {age}", "chance [%]",
                        percent=True),
        )

    @app.callback(
        Output("restraint-lower-plain", "children"),
        Output("restraint-lower-metrics", "children"),
        Output("restraint-lower-pelvis-graph", "figure"),
        Output("restraint-lower-knee-graph", "figure"),
        Output("restraint-lower-knee-time-graph", "figure"),
        Output("restraint-lower-bone-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_lower(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        invalid = _invalid(status)
        pelvis = _get(values, "pelvis_peak_resultant_acceleration")
        femur = {region: _max_side(values, f"femur_{region}_fracture_risk")
                 for region in ("proximal", "shaft")}
        text = ("The femur fracture risk comes from the strain of the thigh bone, with "
                "risk curves made for this human body model family (VIVA+, Schubert "
                "2021). " if any(v is not None for v in femur.values()) else
                "No injury risk function is available here for the pelvis and legs. ")
        text += ("The femur force is compared with crash-test dummy limits when the "
                 "simulation has femur load cells; the pelvis acceleration is shown for "
                 "engineers.")
        note = _femur_curve_note(status)
        cards = _metric_cards([
            ("Pelvis peak acceleration", pelvis, "g",
             _flagged("pelvis history node, 1 g = gravity",
                      "pelvis_peak_resultant_acceleration", invalid)),
            ("Femur left peak force", values.get("femur_left_peak_force"), "kN",
             "load cell (secforc)"),
            ("Femur right peak force", values.get("femur_right_peak_force"), "kN",
             "load cell (secforc)"),
        ] + [(f"Femur {region} fracture", risk, "%",
              "higher of left and right, cortical strain" + note)
             for region, risk in femur.items() if risk is not None])
        return (
            _plain(text),
            html.Div([cards, _unavailable(status, LOWER)]),
            _time_figure(_signals(store, LOWER, r"pelvis"),
                         "Pelvis acceleration", "acceleration"),
            _knee_peak_figure(values),
            _knee_time_figure(store),
            _bone_strain_figure(values, r"^(LX|PE)-", "Pelvis and leg bone strain"),
        )

    @app.callback(
        Output("restraint-spine-plain", "children"),
        Output("restraint-spine-metrics", "children"),
        Output("restraint-spine-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_spine(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        plain = _plain(
            "The forces through the discs of the back show how the belt and the seat "
            "load the spine. There is no injury limit for them in the human body "
            "model, so they are engineering values.")
        cards = _metric_cards([
            ("Thoracic spine max tension", _get(values, "spine_beam_max_tension"), "kN",
             "discs pulled apart"),
            ("Thoracic spine max compression",
             _get(values, "spine_beam_max_compression"), "kN", "discs pressed together"),
            ("Lumbar (L2) peak force", values.get("lumbar_peak_force"), "kN",
             "load cell (secforc)"),
        ])
        spine = _signals(store, LOWER, r"_axial$")
        colors = sample_colorscale("Viridis", [i / max(len(spine) - 1, 1)
                                               for i in range(len(spine))])
        spine_figure = _time_figure(spine, "Thoracic spine disc forces (top to bottom)",
                                    "axial force", colors=colors)
        spine_figure.update_layout(legend_title_text="Disc level:")
        return plain, cards, spine_figure

    @app.callback(
        Output("restraint-details-files", "children"),
        Output("restraint-details-table", "children"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_details(store: Optional[dict]):
        if not store or store.get("error"):
            return None, None
        files = [store.get("criteria_csv"), store.get("derived_csv"),
                 store.get("status_json"), store.get("ligament_csv")] + list(
                     store.get("region_csvs", {}).values())
        listing = html.Div([
            html.Div("Output files (open in Excel / Python):", className="small"),
            html.Ul([html.Li(html.Code(f), className="small") for f in files if f]),
        ])
        return listing, _all_values_table(store)

    @app.callback(Output("restraint-simulation-settings", "children"),
                  Input(RESTRAINT_RESULTS_STORE_ID, "data"))
    def update_simulation(store: Optional[dict]):
        if not store or store.get("error"):
            return None
        return settings_view.view(store)

    def register_sketch(graph_id: str, kind: str) -> None:
        build = dict(sketches.BUILDERS, belt=_belt_sketch, spine=_spine_sketch,
                     knee=_knee_sketch)[kind]

        @app.callback(Output(f"{graph_id}-sketch", "children"),
                      Input(graph_id, "figure"),
                      State(RESTRAINT_RESULTS_STORE_ID, "data"))
        def update_sketch(figure, store):
            return build(store, figure)

    for graph_id, kind in SKETCH_GRAPH_IDS.items():
        register_sketch(graph_id, kind)

    @app.callback(
        Output("restraint-belt-plain", "children"),
        Output("restraint-belt-metrics", "children"),
        Output("restraint-belt-layout-graph", "figure"),
        Output("restraint-belt-retractor-graph", "figure"),
        Output("restraint-belt-force-graph", "figure"),
        Output("restraint-belt-limiter-curve-graph", "figure"),
        Output("restraint-belt-sections-length-graph", "figure"),
        Output("restraint-belt-sections-slip-graph", "figure"),
        Output("restraint-belt-sections-energy-graph", "figure"),
        Output("restraint-belt-contact-graph", "figure"),
        Output("restraint-belt-unavailable", "children"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_belt(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        plain = _plain(
            "The belt holds the occupant to the seat. When the crash starts the "
            "pretensioner pulls the slack out of the belt; when the belt force reaches "
            "the load limiter's level the limiter lets belt out so the force stays "
            "capped instead of rising further.")
        length, energy, slip = _belt_section_figures(store, values)
        return (plain, _belt_cards(values, _belt_labels(store)),
                _belt_layout_figure(store), _retractor_figure(store, values),
                _belt_force_figure(store, values), _limiter_curve_figure(store, values),
                length, slip, energy, _belt_contact_figure(store),
                _unavailable(status, BELT))

    @app.callback(
        Output("restraint-airbag-plain", "children"),
        Output("restraint-airbag-metrics", "children"),
        Output("restraint-airbag-pressure-graph", "figure"),
        Output("restraint-airbag-volume-graph", "figure"),
        Output("restraint-airbag-energy-graph", "figure"),
        Output("restraint-airbag-contact-graph", "figure"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_airbag(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        names = _airbag_names(values)
        plain = _plain(
            "The airbags inflate with gas when the crash sensor fires and catch the "
            "occupant. Pressure, volume and gas energy come from the airbag output "
            "(abstat); the force on the occupant from the airbag contacts (rcforc). "
            "There is no injury limit for these values.")
        cards = _metric_cards([
            (f"{n} peak pressure", values.get(f"airbag_{n}_peak_pressure"), "kPa",
             "absolute" + (" (not deployed)" if not values.get(f"airbag_{n}_deployed")
                           else f", at {values.get(f'airbag_{n}_peak_pressure_time', 0):.0f} ms"))
            for n in names
        ] + [
            (f"{n} contact force (peak)", values.get(f"airbag_{n}_peak_contact_force"), "kN",
             f"at {values[f'airbag_{n}_peak_contact_force_time']:.0f} ms"
             if f"airbag_{n}_peak_contact_force_time" in values else "no contact output")
            for n in names
        ]) if names else html.Div("No airbag output (abstat) in this run.",
                                  className="text-muted mb-2")
        return (plain, html.Div([cards, _unavailable(status, "AIRBAG")]),
                *_airbag_figures(store))

    @app.callback(
        Output("restraint-quality-checks", "children"),
        Output("restraint-quality-energy-graph", "figure"),
        Output("restraint-quality-numerical-graph", "figure"),
        Output("restraint-quality-ratio-graph", "figure"),
        Output("restraint-quality-unavailable", "children"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def update_quality(store: Optional[dict]):
        status = _load_status(store)
        values = _values(status)
        balance = _quality_figure(
            store, ("total_energy", "kinetic_energy", "internal_energy", "external_work"),
            "Energy balance of the whole model", "energy [kJ]", scale=1e-3)
        numerical = _quality_figure(
            store, ("internal_energy", "hourglass_energy", "sliding_interface_energy",
                    "hbm_internal_energy", "hbm_hourglass_energy"),
            "Hourglass and contact energy vs internal energy", "energy [J]")
        internal = [t for t in numerical.data if t.name.startswith("Internal")]
        if internal:
            limit = QUALITY_LIMITS["hourglass"].value / 100.0 * float(max(internal[0].y))
            numerical.add_hline(y=limit, line_dash="dash", line_color=style.DANGER,
                                annotation_text=f"10 % of max. internal energy ({limit:.0f} J)")
        ratio = _quality_figure(store, ("energy_ratio",), "Energy ratio", "energy ratio [-]")
        ratio.add_hline(y=1.0, line_dash="dot", line_color=style.NEUTRAL)
        return (_quality_checks(values), balance, numerical, ratio,
                _unavailable(status, QUALITY))

    @app.callback(
        Output("restraint-signal-region", "options"),
        Output("restraint-signal-region", "value"),
        Input(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def signal_groups(store: Optional[dict]):
        regions = [r for r in (store or {}).get("region_csvs", {})
                   if Path(store["region_csvs"][r]).is_file()]
        options = [{"label": SECTION_LABELS.get(r, r.title()), "value": r} for r in regions]
        return options, (regions[0] if regions else None)

    @app.callback(
        Output("restraint-signal-channels", "options"),
        Output("restraint-signal-channels", "value"),
        Input("restraint-signal-region", "value"),
        State(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def signal_channels(region: Optional[str], store: Optional[dict]):
        path = (store or {}).get("region_csvs", {}).get(region or "")
        if not path or not Path(path).is_file():
            return [], []
        channels = _signal_channels(path)
        options = [{"label": f"{label} [{unit}]" if unit else label, "value": value}
                   for _t, value, label, _f, unit in channels]
        return options, [options[0]["value"]] if options else []

    @app.callback(
        Output("restraint-signal-graph", "figure"),
        Input("restraint-signal-channels", "value"),
        State("restraint-signal-region", "value"),
        State(RESTRAINT_RESULTS_STORE_ID, "data"),
    )
    def signal_plot(selected: Optional[List[int]], region: Optional[str],
                    store: Optional[dict]):
        figure = go.Figure()
        path = (store or {}).get("region_csvs", {}).get(region or "")
        if not path or not Path(path).is_file() or not selected:
            figure.update_layout(**GRAPH_LAYOUT)
            return figure
        _metadata, values = read_dynasaur_csv(path)
        units = set()
        for time_index, value_index, label, factor, unit in _signal_channels(path):
            if value_index not in selected:
                continue
            units.add(unit)
            figure.add_trace(go.Scattergl(
                x=values.iloc[:, time_index], y=values.iloc[:, value_index] * factor,
                mode="lines", name=f"{label} [{unit}]" if unit else label))
        unit = next(iter(units)) if len(units) == 1 else ""
        figure.update_layout(
            title=SECTION_LABELS.get(region, region), xaxis_title="time [ms]",
            yaxis_title=(f"value [{unit}]" if unit else "value (units in the legend)"),
            **GRAPH_LAYOUT)
        return figure

    @app.callback(
        Output("compare-store", "data", allow_duplicate=True),
        Output("url", "pathname", allow_duplicate=True),
        Input("restraint-compare", "n_clicks"),
        State(RESTRAINT_RESULTS_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def compare_with(clicks, store):
        if not clicks:
            raise PreventUpdate
        folder = (store or {}).get("output_dir")
        return ({"sims": [folder]} if folder else None), "/compare"
