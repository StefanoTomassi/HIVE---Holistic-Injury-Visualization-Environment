"""Visual settings of the restraint page, following ``Style instructions.md``.

The global look comes from the active HIVE theme (``GUI/theme/hive_theme.py``):
fonts, backgrounds, grid, legend, hover and the Plotly template are inherited
automatically. This module only holds what that theme does not provide, so that
no colour is hard-coded inside ``restraint_page.py``:

* semantic status colours (style guide, "HIVE Clinical" / "Safety Assessment"):
  green, amber and red are used **only** to express risk, never as decoration;
* a sequential palette for injury severity (AIS 1 -> 4+, light -> dark);
* the section and body-part colours, taken from the same colour-blind-safe
  palette as the whiplash page;
* graph configuration with SVG export from the modebar.
"""

from typing import Dict, List

import plotly.io as pio

# --- Semantic status colours (style guide, palette of proposal 1) ------------
SUCCESS = "#1f9d55"
WARNING = "#d97706"
DANGER = "#d64545"
NEUTRAL = "#5f6b76"

#: Transparent fills for risk bands drawn behind bar charts.
BAND_FILL = {
    "low": "rgba(31, 157, 85, 0.10)",
    "medium": "rgba(217, 119, 6, 0.10)",
    "high": "rgba(214, 69, 69, 0.10)",
}

#: Limit lines: regulatory/tolerance = red, lower performance = amber,
#: higher performance = green.
LIMIT_COLORS = {
    "regulatory": DANGER,
    "tolerance": DANGER,
    "lower_performance": WARNING,
    "higher_performance": SUCCESS,
}

#: Sequential severity palette (light -> dark) so that worse = darker. One hue
#: family (ColorBrewer BuPu), so the bars never look like the green / orange /
#: red risk bands drawn behind them.
AIS_COLORS = {
    "AIS1+": "#9ebcda",
    "AIS2+": "#8c96c6",
    "AIS3+": "#8856a7",
    "AIS4+": "#810f7c",
}

# --- Categorical colours (same Okabe-Ito based set as the whiplash page) -----
SECTION_COLORS = {
    "overview": "#0173b2",
    "simulation": "#882255",
    "motion": "#56b4e9",
    "head": "#d55e00",
    "neck": "#029e73",
    "thorax": "#cc78bc",
    "lower": "#ca9161",
    "belt": "#e69f00",
    "spine": "#009e73",
    "airbag": "#0072b2",
    "quality": "#949494",
    "details": NEUTRAL,
}

#: Simulation quality: one colour per energy channel (Okabe-Ito, colour-blind safe).
ENERGY_COLORS = {
    "total_energy": "#7570b3",
    "internal_energy": "#0072b2",
    "kinetic_energy": "#56b4e9",
    "hourglass_energy": "#d55e00",
    "sliding_interface_energy": "#cc79a7",
    "external_work": "#009e73",
    "system_damping_energy": "#e69f00",
    "spring_and_damper_energy": "#f0e442",
    "joint_internal_energy": "#999999",
}
#: Laboratory failure range of a neck ligament (translucent danger colour).
LIGAMENT_BAND = "rgba(214, 69, 69, 0.25)"
#: Neck ligament status colours (green: below limits, amber: between, red: above upper).
LIGAMENT_STATUS_COLORS = {
    "below limits": SUCCESS,
    "between limits": WARNING,
    "above upper limit": DANGER,
    "no limit": NEUTRAL,
}

#: Seatbelt charts: shaded load-limiter plateau and pretensioner phase.
#: Load limiters (shoulder, lap, ...): Okabe-Ito vermillion, bluish green, purple.
LIMITER_COLORS = ("#d55e00", "#009e73", "#cc79a7")
#: Main limiter level on the belt force chart (neutral: the lines there are belts).
LIMITER_MARK_COLOR = "#555555"
BELT_COLORS = {
    "plateau": "rgba(217, 119, 6, 0.10)",
    "pretension": "rgba(0, 87, 184, 0.08)",
}
BODY_COLORS = {
    "Spine": "#0173b2",
    "Chest": "#cc78bc",
    "Arm": "#029e73",
    "Pelvis": "#ca9161",
    "Leg": "#d55e00",
    "Head": "#d55e00",
}
HEAD_FILL = "rgba(213, 94, 0, 0.35)"
OVERLAY_BACKDROP = "rgba(23, 34, 43, 0.45)"
ANNOTATION_BG = "rgba(255, 255, 255, 0.85)"

#: Monospace font for numeric values (style guide: "Numeric values: mono").
NUMERIC_FONT = '"JetBrains Mono", Consolas, monospace'


def colorway() -> List[str]:
    """Trace colour cycle of the active HIVE Plotly template."""
    template = pio.templates[pio.templates.default]
    colors = list(template.layout.colorway or [])
    return colors or ["#0057b8", "#00a3a3", "#1f9d55", "#d97706", "#d64545"]


def side_colors() -> Dict[str, str]:
    """Colours for left/right comparisons, taken from the theme colour cycle."""
    colors = colorway()
    return {"L": colors[0], "R": colors[1 % len(colors)]}


def graph_config(filename: str) -> dict:
    """dcc.Graph config: modebar with SVG export (style guide requirement)."""
    return {
        "displayModeBar": True,
        "responsive": True,
        "displaylogo": False,
        "modeBarButtonsToRemove": ["lasso2d", "select2d"],
        "toImageButtonOptions": {"format": "svg", "filename": filename, "scale": 2},
    }

#: One line per airbag (Okabe-Ito, colour-blind safe), in the order found.
AIRBAG_COLORS = ("#0072b2", "#d55e00", "#009e73", "#cc79a7", "#e69f00")
