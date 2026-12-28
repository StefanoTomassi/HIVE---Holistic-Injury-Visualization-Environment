"""Automatic injury report (PDF) for a completed whiplash analysis.

After :func:`whiplash_analysis.whiplash.main` finishes, this module reads the
whiplash CSVs of the run folder and builds a PDF report containing **only the
parts that exceed their injury limits**:

1. cervical segments driven beyond their range of motion (Panjabi et al.,
   1999) — hyperextension / hyperflexion,
2. ligaments whose peak strain exceeds the VIVA+ dictionary limits,
3. muscles whose peak beam force exceeds ``sigma_max_muscle`` times their
   cross-section area (Martynenko et al., 2023),
4. articular processes (facet joints) and intervertebral discs whose contact
   force or absorbed energy exceeds their limits.

The report is an HTML document (Poppins fonts embedded from
``report_assets/fonts``, HIVE logo top-right at 60 % opacity) printed to PDF
with headless Microsoft Edge / Chrome. Conventions (units, limit comparisons,
sign of the segmental angulation) match the HIVE dashboard
(:mod:`GUI.layout.pages.whiplash_page`).
"""

from __future__ import annotations

import base64
import datetime as _dt
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

import matplotlib
from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from core.io.hive_folder import RunFolder
from whiplash_analysis.reference_values import (
    ROM_labels,
    ROMs,
    intervertebral_discs_force_limits,
    sigma_max_muscle,
)
from whiplash_analysis.whiplash import (
    VIVAPLUS_DICTIONARY_PATH,
    find_whiplash_outputs,
    read_vivaplus_categories,
)

REPORT_FILENAME = "injury_report.pdf"
CSV_SEPARATOR = ";"
METADATA_ROWS = 4

MODULE_DIR = Path(__file__).resolve().parent
REPO_ROOT = MODULE_DIR.parent
FONTS_DIR = MODULE_DIR / "report_assets" / "fonts"
LOGO_PATH = REPO_ROOT / "pictures_and_logo" / "HIVE_logo.svg"

# Severity colors shared with the HIVE dashboard.
COLOR_BLUE = "#0173b2"
COLOR_MINOR = "#b8860b"
COLOR_MAJOR = "#cc5500"
COLOR_RUPTURE = "#8b0000"
COLOR_TEXT = "#1f2933"
COLOR_MUTED = "#5f6b76"
COLOR_BORDER = "#d9e2ec"

POPPINS_WEIGHTS = {"Regular": 400, "Medium": 500, "SemiBold": 600, "Bold": 700}

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


# ---------------------------------------------------------------------------
# Dynasaur CSV readers (four metadata rows + data), lightweight counterparts
# of the dashboard readers in GUI/layout/Plots.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnMeta:
    """Metadata of one CSV column (the four Dynasaur header rows)."""

    part: str
    name: str
    variable: str
    unit: str


@dataclass(frozen=True)
class SignalTable:
    """A signal CSV: data rows plus per-column metadata."""

    dataframe: pd.DataFrame
    columns: Tuple[ColumnMeta, ...]


@dataclass(frozen=True)
class Criterion:
    """One scalar criterion result from a criteria CSV."""

    area: str
    criterion_type: str
    name: str
    dimension: str
    value: float


def read_signal_csv(path: Union[Path, str]) -> SignalTable:
    """Read a Dynasaur signal CSV keeping its four metadata rows."""
    path = Path(path)
    header = pd.read_csv(
        path, sep=CSV_SEPARATOR, header=None, nrows=METADATA_ROWS, dtype=str
    ).fillna("")
    dataframe = pd.read_csv(
        path, sep=CSV_SEPARATOR, skiprows=METADATA_ROWS, header=None
    )
    columns = tuple(
        ColumnMeta(
            part=str(header.iloc[0, c]).strip(),
            name=str(header.iloc[1, c]).strip(),
            variable=str(header.iloc[2, c]).strip(),
            unit=str(header.iloc[3, c]).strip(),
        )
        for c in range(header.shape[1])
    )
    return SignalTable(dataframe=dataframe, columns=columns)


def read_criteria_csv(path: Union[Path, str]) -> List[Criterion]:
    """Read a Dynasaur criteria CSV (one result row) into criteria list."""
    path = Path(path)
    header = pd.read_csv(
        path, sep=CSV_SEPARATOR, header=None, nrows=METADATA_ROWS, dtype=str
    ).fillna("")
    values = pd.read_csv(
        path, sep=CSV_SEPARATOR, skiprows=METADATA_ROWS, header=None
    )
    if values.shape[0] != 1:
        return []
    criteria: List[Criterion] = []
    for c in range(header.shape[1]):
        value = pd.to_numeric(values.iloc[0, c], errors="coerce")
        name = str(header.iloc[2, c]).strip()
        if pd.isna(value) or not name:
            continue
        criteria.append(
            Criterion(
                area=str(header.iloc[0, c]).strip(),
                criterion_type=str(header.iloc[1, c]).strip(),
                name=name,
                dimension=str(header.iloc[3, c]).strip(),
                value=float(value),
            )
        )
    return criteria


def measurement_pairs(table: SignalTable) -> List[Tuple[int, int]]:
    """Return ``(time_column, value_column)`` index pairs of a signal CSV."""
    return [
        (i, i + 1)
        for i in range(len(table.columns) - 1)
        if table.columns[i].variable.lower().startswith("time")
    ]


def column_values(table: SignalTable, index: int) -> np.ndarray:
    """Numeric values of one column, NaN where not parseable."""
    return pd.to_numeric(table.dataframe.iloc[:, index], errors="coerce").to_numpy(
        dtype=float
    )


def _valid_pair(
    time: np.ndarray, values: np.ndarray
) -> Tuple[np.ndarray, np.ndarray]:
    mask = np.isfinite(time) & np.isfinite(values)
    return time[mask], values[mask]


# ---------------------------------------------------------------------------
# Section 1 — segmental angulation vs range of motion
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SegmentResult:
    """Segmental angulation of one motion segment against its ROM limits."""

    segment: str
    time_ms: np.ndarray
    angle_deg: np.ndarray
    rom_min_deg: float
    rom_max_deg: float
    min_deg: float
    min_time_ms: float
    max_deg: float
    max_time_ms: float

    @property
    def hyperextension(self) -> bool:
        """Angle below the ROM minimum (dashboard sign convention)."""
        return bool(self.min_deg < self.rom_min_deg)

    @property
    def hyperflexion(self) -> bool:
        """Angle above the ROM maximum (dashboard sign convention)."""
        return bool(self.max_deg > self.rom_max_deg)

    @property
    def exceeded(self) -> bool:
        return self.hyperextension or self.hyperflexion


def rom_limit_map() -> Dict[str, Tuple[float, float]]:
    """ROM limits per segment label, zipped exactly like the dashboard."""
    return {
        label: (float(limits[0]), float(limits[1]))
        for label, limits in zip(ROM_labels, ROMs[1:])
    }


def load_segmental_series(
    node_csv_path: Union[Path, str],
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Extract ``segment -> (time_ms, angle_deg)`` from the node CSV."""
    table = read_signal_csv(node_csv_path)
    series: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for time_index, value_index in measurement_pairs(table):
        meta = table.columns[value_index]
        if meta.part.upper() != "SEGMENTAL":
            continue
        segment = meta.variable.strip()
        if not re.fullmatch(r"[A-Z]\d+-[A-Z]?\d+", segment):
            continue
        time, angle = _valid_pair(
            column_values(table, time_index),
            column_values(table, value_index) * (180.0 / np.pi),
        )
        if time.size:
            series[segment] = (time, angle)
    return series


def evaluate_segments(
    series: Mapping[str, Tuple[np.ndarray, np.ndarray]],
    rom_limits: Mapping[str, Tuple[float, float]],
) -> List[SegmentResult]:
    """Compare every available segmental angulation with its ROM limits."""
    results: List[SegmentResult] = []
    for segment, (time, angle) in series.items():
        if segment not in rom_limits or time.size == 0:
            continue
        rom_min, rom_max = rom_limits[segment]
        min_index = int(np.argmin(angle))
        max_index = int(np.argmax(angle))
        results.append(
            SegmentResult(
                segment=segment,
                time_ms=time,
                angle_deg=angle,
                rom_min_deg=rom_min,
                rom_max_deg=rom_max,
                min_deg=float(angle[min_index]),
                min_time_ms=float(time[min_index]),
                max_deg=float(angle[max_index]),
                max_time_ms=float(time[max_index]),
            )
        )
    return results


# ---------------------------------------------------------------------------
# Section 2 — ligament strain criteria vs dictionary limits
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LigamentResult:
    """Peak strain of one ligament against its dictionary limits."""

    name: str
    strain_percent: float
    lower_limit: float
    upper_limit: float

    @property
    def over_lower(self) -> bool:
        return bool(self.strain_percent > self.lower_limit)

    @property
    def over_upper(self) -> bool:
        return bool(self.strain_percent > self.upper_limit)


def evaluate_ligaments(
    criteria: Sequence[Criterion],
    ligament_parts: Mapping[str, object],
) -> Tuple[List[LigamentResult], int]:
    """Evaluate injury criteria against the VIVA+ ligament limits.

    Returns the evaluated ligaments and the number of injury criteria that
    could not be evaluated because the dictionary lists no limits for them.
    Strain values are dimensionless in the CSV and compared in percent, like
    the dashboard.
    """
    results: List[LigamentResult] = []
    unevaluated = 0
    for criterion in criteria:
        if criterion.criterion_type.lower() != "injury":
            continue
        part_name = (
            criterion.name[: -len("_stress")]
            if criterion.name.endswith("_stress")
            else criterion.name
        )
        part_data = ligament_parts.get(part_name)
        limits = part_data.get("limits") if isinstance(part_data, dict) else None
        if not isinstance(limits, dict):
            unevaluated += 1
            continue
        lower, upper = limits.get("lower"), limits.get("upper")
        if not isinstance(lower, (int, float)) or not isinstance(upper, (int, float)):
            unevaluated += 1
            continue
        results.append(
            LigamentResult(
                name=criterion.name,
                strain_percent=criterion.value * 100.0,
                lower_limit=float(lower),
                upper_limit=float(upper),
            )
        )
    return results, unevaluated


# ---------------------------------------------------------------------------
# Section 3 — muscle beam forces vs sigma_max * area
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MuscleResult:
    """Peak axial force of one muscle component against its injury limit."""

    component: str
    max_force_N: float
    peak_time_ms: float
    limit_N: float

    @property
    def ratio(self) -> float:
        return self.max_force_N / self.limit_N if self.limit_N > 0 else 0.0

    @property
    def severity(self) -> str:
        """Severity band, same thresholds as the dashboard."""
        ratio = self.ratio
        if ratio >= 3.0:
            return "rupture"
        if ratio >= 2.4:
            return "major"
        if ratio >= 0.9:
            return "minor"
        return ""


def load_beam_forces(
    beam_csv_path: Union[Path, str],
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Extract ``beam name -> (time_ms, axial_force_kN)`` from the beam CSV."""
    table = read_signal_csv(beam_csv_path)
    forces: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for time_index, value_index in measurement_pairs(table):
        beam_name = table.columns[value_index].part.strip().lstrip("-")
        time, axial = _valid_pair(
            column_values(table, time_index), column_values(table, value_index)
        )
        if time.size:
            forces[beam_name] = (time, axial)
    return forces


def map_beam_to_muscle(
    beam_name: str, muscle_parts: Mapping[str, object]
) -> Optional[str]:
    """Map a beam history name to its VIVA+ muscle component (dashboard logic)."""
    if beam_name in muscle_parts:
        return beam_name
    if beam_name.startswith("Muscle-"):
        candidate = "NE-" + beam_name
        if candidate in muscle_parts:
            return candidate
    match = re.search(r"(Muscle-.+)$", beam_name)
    if match:
        candidate = "NE-" + match.group(1)
        if candidate in muscle_parts:
            return candidate
    return None


def evaluate_muscles(
    beam_forces: Mapping[str, Tuple[np.ndarray, np.ndarray]],
    muscle_parts: Mapping[str, object],
    sigma_max_gpa: float = sigma_max_muscle,
) -> List[MuscleResult]:
    """Aggregate beam axial forces per muscle component and compare to limits.

    Dynasaur reports beam axial force in kN; the injury limit is
    ``sigma_max [GPa] * 1000 * area [mm²]`` in N, like the dashboard.
    """
    component_peak: Dict[str, Tuple[float, float]] = {}
    for beam_name, (time, axial) in beam_forces.items():
        component = map_beam_to_muscle(beam_name, muscle_parts)
        if component is None or time.size == 0:
            continue
        abs_axial = np.abs(axial)
        index = int(np.argmax(abs_axial))
        peak_kN = float(abs_axial[index])
        peak_time = float(time[index])
        previous = component_peak.get(component)
        if previous is None or peak_kN > previous[0]:
            component_peak[component] = (peak_kN, peak_time)
    results: List[MuscleResult] = []
    for component, (peak_kN, peak_time) in component_peak.items():
        part_data = muscle_parts.get(component)
        area = part_data.get("area") if isinstance(part_data, dict) else None
        if not isinstance(area, (int, float)) or area <= 0:
            continue
        limit_N = float(sigma_max_gpa) * 1000.0 * float(area)
        results.append(
            MuscleResult(
                component=component,
                max_force_N=peak_kN * 1000.0,
                peak_time_ms=peak_time,
                limit_N=limit_N,
            )
        )
    return results


# ---------------------------------------------------------------------------
# Section 4 — facet joint / intervertebral disc contact forces and energies
# ---------------------------------------------------------------------------


def contact_category(name: str) -> Optional[str]:
    """Classify a contact name as ``articular`` or ``discs`` (dashboard logic)."""
    normalized = name.lower()
    if "_disc_" in normalized or "intervertebral" in normalized:
        return "discs"
    if "_art_cart_" in normalized or "articular-process" in normalized:
        return "articular"
    return None


def disc_contact_level(name: str) -> Optional[str]:
    """Map a disc contact name to its level key (``C2C3`` ... ``C7T1``)."""
    match = re.search(
        r"(?:^|[_-])C([2-7])[_-]?(?:INF|SUP)[_-]?DISC(?:$|[_-])",
        name.upper(),
    )
    if not match:
        return None
    return {
        "2": "C2C3",
        "3": "C3C4",
        "4": "C4C5",
        "5": "C5C6",
        "6": "C6C7",
        "7": "C7T1",
    }[match.group(1)]


@dataclass(frozen=True)
class ContactForceResult:
    """Peak resultant contact force against its limit."""

    name: str
    category: str
    max_force_N: float
    peak_time_ms: Optional[float]
    limit_N: float

    @property
    def ratio(self) -> float:
        return self.max_force_N / self.limit_N if self.limit_N > 0 else 0.0


@dataclass(frozen=True)
class EnergyResult:
    """Final absorbed internal energy of a part/group against its limit."""

    name: str
    kind: str
    final_energy_J: float
    limit_J: float

    @property
    def ratio(self) -> float:
        return self.final_energy_J / self.limit_J if self.limit_J > 0 else 0.0


def load_contact_series(
    contact_csv_path: Union[Path, str],
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Extract ``visualization name -> (time_ms, resultant_force_kN)``."""
    table = read_signal_csv(contact_csv_path)
    series: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for time_index, value_index in measurement_pairs(table):
        name = table.columns[value_index].name.strip()
        time, force = _valid_pair(
            column_values(table, time_index), column_values(table, value_index)
        )
        if time.size:
            series[name] = (time, force)
    return series


def evaluate_contact_forces(
    criteria: Sequence[Criterion],
    contact_series: Mapping[str, Tuple[np.ndarray, np.ndarray]],
    facet_load_limit_N: float,
    disc_force_limits_N: Mapping[str, float],
) -> List[ContactForceResult]:
    """Evaluate contact criteria (kN in the CSV) against force limits in N."""
    results: List[ContactForceResult] = []
    for criterion in criteria:
        if criterion.criterion_type.lower() != "contact":
            continue
        category = contact_category(criterion.name)
        if category is None:
            continue
        if category == "articular":
            limit_N = float(facet_load_limit_N)
        else:
            level = disc_contact_level(criterion.name)
            if level is None or level not in disc_force_limits_N:
                continue
            limit_N = float(disc_force_limits_N[level])
        peak_time: Optional[float] = None
        for series_name, (time, force) in contact_series.items():
            if criterion.name in series_name and time.size:
                peak_time = float(time[int(np.argmax(force))])
                break
        results.append(
            ContactForceResult(
                name=criterion.name,
                category=category,
                max_force_N=criterion.value * 1000.0,
                peak_time_ms=peak_time,
                limit_N=limit_N,
            )
        )
    return results


def load_part_energies(
    part_energy_csv_path: Union[Path, str],
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Extract ``part/group name -> (time_ms, internal_energy_J)``."""
    table = read_signal_csv(part_energy_csv_path)
    energies: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for time_index, value_index in measurement_pairs(table):
        label = table.columns[value_index].part or table.columns[value_index].name
        name = label.replace("Part Energy", "").strip()
        time, energy = _valid_pair(
            column_values(table, time_index), column_values(table, value_index)
        )
        if time.size:
            energies[name] = (time, energy)
    return energies


def _energy_limit(
    name: str, categories: Mapping[str, Mapping[str, object]]
) -> Tuple[Optional[float], str]:
    """Look up the energy limit of a part/group in the VIVA+ categories."""
    for category, kind in (
        ("facet joints", "facet joint"),
        ("articular processes", "articular process group"),
        ("intervertebral disc bodies", "intervertebral disc body"),
    ):
        entry = categories.get(category, {}).get(name)
        if isinstance(entry, dict):
            limits = entry.get("limits")
            if isinstance(limits, dict) and isinstance(
                limits.get("energy"), (int, float)
            ):
                return float(limits["energy"]), kind
    return None, ""


def evaluate_energies(
    energies: Mapping[str, Tuple[np.ndarray, np.ndarray]],
    categories: Mapping[str, Mapping[str, object]],
) -> List[EnergyResult]:
    """Compare final absorbed internal energy with the dictionary limits.

    The final value of the series is used, matching the dashboard.
    """
    results: List[EnergyResult] = []
    for name, (time, energy) in energies.items():
        if time.size == 0:
            continue
        limit_J, kind = _energy_limit(name, categories)
        if limit_J is None:
            continue
        results.append(
            EnergyResult(
                name=name,
                kind=kind,
                final_energy_J=float(energy[-1]),
                limit_J=limit_J,
            )
        )
    return results


def facet_load_limit(categories: Mapping[str, Mapping[str, object]]) -> float:
    """Uniform facet-joint load limit from the dictionary (dashboard logic)."""
    for entry in categories.get("facet joints", {}).values():
        if isinstance(entry, dict):
            limits = entry.get("limits")
            if isinstance(limits, dict) and isinstance(limits.get("load"), (int, float)):
                return float(limits["load"])
    return float("nan")


# ---------------------------------------------------------------------------
# Plots (matplotlib, Poppins when available) as base64 PNG
# ---------------------------------------------------------------------------


def poppins_available() -> bool:
    """True when all Poppins TTFs are present in ``report_assets/fonts``."""
    return all(
        (FONTS_DIR / f"Poppins-{weight}.ttf").is_file() for weight in POPPINS_WEIGHTS
    )


def _register_poppins() -> None:
    for weight in POPPINS_WEIGHTS:
        font_path = FONTS_DIR / f"Poppins-{weight}.ttf"
        if font_path.is_file():
            font_manager.fontManager.addfont(str(font_path))


def _font_family() -> str:
    return "Poppins" if poppins_available() else "DejaVu Sans"


def _fig_to_base64(figure: Figure) -> str:
    canvas = FigureCanvasAgg(figure)
    buffer = io.BytesIO()
    canvas.print_figure(buffer, format="png", dpi=200)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    buffer.close()
    return encoded


def _style_axis(axis) -> None:
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)
    axis.spines["left"].set_color(COLOR_BORDER)
    axis.spines["bottom"].set_color(COLOR_BORDER)
    axis.tick_params(colors=COLOR_MUTED, labelsize=8)
    axis.grid(True, axis="y", color="#eef2f6", linewidth=0.8)
    axis.set_axisbelow(True)


def plot_segmental_results(results: Sequence[SegmentResult]) -> str:
    """One subplot per exceeding segment: angulation curve vs ROM limits."""
    _register_poppins()
    count = len(results)
    columns = 2 if count > 1 else 1
    rows = math.ceil(count / columns)
    with matplotlib.rc_context({"font.family": _font_family()}):
        figure = Figure(figsize=(7.0, 1.75 * rows + 0.5), facecolor="white")
        FigureCanvasAgg(figure)
        axes = figure.subplots(rows, columns, squeeze=False)
        for index, result in enumerate(results):
            axis = axes[index // columns][index % columns]
            axis.plot(
                result.time_ms,
                result.angle_deg,
                color=COLOR_BLUE,
                linewidth=1.4,
            )
            axis.axhline(
                result.rom_max_deg,
                color=COLOR_RUPTURE,
                linestyle="--",
                linewidth=1.0,
            )
            axis.axhline(
                result.rom_min_deg,
                color=COLOR_RUPTURE,
                linestyle="--",
                linewidth=1.0,
            )
            if result.hyperflexion:
                axis.fill_between(
                    result.time_ms,
                    result.rom_max_deg,
                    result.angle_deg,
                    where=result.angle_deg > result.rom_max_deg,
                    color=COLOR_RUPTURE,
                    alpha=0.15,
                    interpolate=True,
                )
                axis.plot(
                    result.max_time_ms,
                    result.max_deg,
                    marker="o",
                    color=COLOR_RUPTURE,
                    markersize=4,
                )
            if result.hyperextension:
                axis.fill_between(
                    result.time_ms,
                    result.rom_min_deg,
                    result.angle_deg,
                    where=result.angle_deg < result.rom_min_deg,
                    color=COLOR_RUPTURE,
                    alpha=0.15,
                    interpolate=True,
                )
                axis.plot(
                    result.min_time_ms,
                    result.min_deg,
                    marker="o",
                    color=COLOR_RUPTURE,
                    markersize=4,
                )
            directions = [
                direction
                for direction, flag in (
                    ("hyperextension", result.hyperextension),
                    ("hyperflexion", result.hyperflexion),
                )
                if flag
            ]
            axis.set_title(
                f"{result.segment} — {' + '.join(directions)}",
                fontsize=9,
                color=COLOR_TEXT,
                loc="left",
            )
            axis.set_xlabel("Time [ms]", fontsize=8, color=COLOR_MUTED)
            axis.set_ylabel("Angle [deg]", fontsize=8, color=COLOR_MUTED)
            _style_axis(axis)
        for index in range(count, rows * columns):
            axes[index // columns][index % columns].set_visible(False)
        figure.tight_layout(pad=1.2)
        return _fig_to_base64(figure)


def _limit_bar_plot(
    rows: Sequence[Tuple[str, float, float, float, str]],
    x_label: str,
    figsize_height: float,
) -> str:
    """Horizontal bars with per-row lower/upper limit ticks.

    ``rows`` items are ``(label, value, lower, upper, color)``; ``lower`` and
    ``upper`` may be NaN when a single limit applies (then ``lower`` is the
    limit and ``upper`` NaN).
    """
    _register_poppins()
    with matplotlib.rc_context({"font.family": _font_family()}):
        figure = Figure(figsize=(7.0, figsize_height), facecolor="white")
        FigureCanvasAgg(figure)
        axis = figure.subplots()
        positions = list(range(len(rows)))
        axis.barh(
            positions,
            [row[1] for row in rows],
            color=[row[4] for row in rows],
            height=0.6,
            zorder=2,
        )
        for position, (_label, _value, lower, upper, _color) in zip(positions, rows):
            if np.isfinite(lower):
                axis.plot(
                    [lower, lower],
                    [position - 0.32, position + 0.32],
                    color=COLOR_TEXT,
                    linewidth=1.4,
                    zorder=3,
                )
            if np.isfinite(upper):
                axis.plot(
                    [upper, upper],
                    [position - 0.32, position + 0.32],
                    color=COLOR_RUPTURE,
                    linewidth=1.4,
                    zorder=3,
                )
        axis.set_yticks(positions)
        axis.set_yticklabels([row[0] for row in rows], fontsize=8)
        axis.invert_yaxis()
        axis.set_xlabel(x_label, fontsize=9, color=COLOR_MUTED)
        _style_axis(axis)
        axis.grid(True, axis="x", color="#eef2f6", linewidth=0.8)
        axis.grid(False, axis="y")
        figure.tight_layout(pad=1.0)
        return _fig_to_base64(figure)


def plot_ligament_results(results: Sequence[LigamentResult]) -> str:
    """Bar chart of exceeding ligament strains with lower/upper limit ticks."""
    ordered = sorted(results, key=lambda r: -r.strain_percent)
    rows = [
        (
            result.name,
            result.strain_percent,
            result.lower_limit,
            result.upper_limit,
            COLOR_RUPTURE if result.over_upper else COLOR_MINOR,
        )
        for result in ordered
    ]
    return _limit_bar_plot(
        rows,
        "Peak strain [%]   (black tick = lower limit, red tick = upper limit)",
        max(1.8, 0.30 * len(rows) + 0.9),
    )


def plot_muscle_results(results: Sequence[MuscleResult]) -> str:
    """Bar chart of exceeding muscle forces with limit ticks."""
    ordered = sorted(results, key=lambda r: -r.ratio)
    color_by_severity = {
        "rupture": COLOR_RUPTURE,
        "major": COLOR_MAJOR,
        "minor": COLOR_MINOR,
        "": COLOR_MINOR,
    }
    rows = [
        (
            result.component,
            result.max_force_N,
            result.limit_N,
            float("nan"),
            color_by_severity[result.severity],
        )
        for result in ordered
    ]
    return _limit_bar_plot(
        rows,
        "Peak axial force [N]   (black tick = injury limit)",
        max(1.8, 0.30 * len(rows) + 0.9),
    )


def plot_contact_force_results(results: Sequence[ContactForceResult]) -> str:
    """Bar chart of exceeding contact forces with limit ticks."""
    ordered = sorted(results, key=lambda r: -r.ratio)
    rows = [
        (
            result.name,
            result.max_force_N,
            result.limit_N,
            float("nan"),
            COLOR_RUPTURE,
        )
        for result in ordered
    ]
    return _limit_bar_plot(
        rows,
        "Peak resultant force [N]   (black tick = limit)",
        max(1.8, 0.30 * len(rows) + 0.9),
    )


def plot_energy_results(results: Sequence[EnergyResult]) -> str:
    """Bar chart of exceeding absorbed energies with limit ticks."""
    ordered = sorted(results, key=lambda r: -r.ratio)
    rows = [
        (
            result.name,
            result.final_energy_J,
            result.limit_J,
            float("nan"),
            COLOR_RUPTURE,
        )
        for result in ordered
    ]
    return _limit_bar_plot(
        rows,
        "Final absorbed internal energy [J]   (black tick = limit)",
        max(1.8, 0.30 * len(rows) + 0.9),
    )


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportData:
    """Everything the HTML template needs."""

    run_name: str
    simulation_dir: str
    generated: str
    logo_svg: str
    font_faces: str
    segments: List[SegmentResult]
    ligaments: List[LigamentResult]
    ligaments_unevaluated: int
    muscles: List[MuscleResult]
    contact_forces: List[ContactForceResult]
    energies: List[EnergyResult]
    segment_plot: Optional[str]
    ligament_plot: Optional[str]
    muscle_plot: Optional[str]
    contact_plot: Optional[str]
    energy_plot: Optional[str]


def _font_face_css() -> str:
    """@font-face rules with the Poppins TTFs embedded as base64."""
    rules = []
    for weight_name, weight in POPPINS_WEIGHTS.items():
        font_path = FONTS_DIR / f"Poppins-{weight_name}.ttf"
        if not font_path.is_file():
            continue
        encoded = base64.b64encode(font_path.read_bytes()).decode("ascii")
        rules.append(
            "@font-face {"
            "font-family: 'Poppins';"
            f"src: url(data:font/ttf;base64,{encoded}) format('truetype');"
            f"font-weight: {weight};"
            "font-style: normal;"
            "}"
        )
    return "\n".join(rules)


def _logo_svg() -> str:
    """The HIVE logo SVG, cleaned for inlining into HTML."""
    if not LOGO_PATH.is_file():
        return ""
    text = LOGO_PATH.read_text(encoding="utf-8")
    text = re.sub(r"<\?xml[^>]*\?>", "", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(
        r"<sodipodi:namedview.*?</sodipodi:namedview>", "", text, flags=re.DOTALL
    )
    return text.strip()


def _fmt(value: float, decimals: int = 1) -> str:
    return f"{value:,.{decimals}f}"


def _segment_rows(segments: Sequence[SegmentResult]) -> str:
    rows = []
    for result in segments:
        if result.hyperextension:
            rows.append(
                "<tr>"
                f"<td>{result.segment}</td>"
                "<td class='status-over'>Hyperextension</td>"
                f"<td class='num'>{_fmt(result.min_deg, 2)}</td>"
                f"<td class='num'>{_fmt(result.min_time_ms, 0)}</td>"
                f"<td class='num'>{_fmt(result.rom_min_deg, 2)}</td>"
                f"<td class='num'>{_fmt(result.rom_min_deg - result.min_deg, 2)}</td>"
                "</tr>"
            )
        if result.hyperflexion:
            rows.append(
                "<tr>"
                f"<td>{result.segment}</td>"
                "<td class='status-over'>Hyperflexion</td>"
                f"<td class='num'>{_fmt(result.max_deg, 2)}</td>"
                f"<td class='num'>{_fmt(result.max_time_ms, 0)}</td>"
                f"<td class='num'>{_fmt(result.rom_max_deg, 2)}</td>"
                f"<td class='num'>{_fmt(result.max_deg - result.rom_max_deg, 2)}</td>"
                "</tr>"
            )
    return "\n".join(rows)


def _ligament_rows(ligaments: Sequence[LigamentResult]) -> str:
    rows = []
    for result in sorted(ligaments, key=lambda r: -r.strain_percent):
        status = (
            "<span class='status-over'>Over upper limit</span>"
            if result.over_upper
            else "<span class='status-warn'>Over lower limit</span>"
        )
        rows.append(
            "<tr>"
            f"<td>{result.name}</td>"
            f"<td class='num'>{_fmt(result.strain_percent, 2)}</td>"
            f"<td class='num'>{_fmt(result.lower_limit, 1)}</td>"
            f"<td class='num'>{_fmt(result.upper_limit, 1)}</td>"
            f"<td>{status}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _muscle_rows(muscles: Sequence[MuscleResult]) -> str:
    rows = []
    for result in sorted(muscles, key=lambda r: -r.ratio):
        rows.append(
            "<tr>"
            f"<td>{result.component}</td>"
            f"<td class='num'>{_fmt(result.max_force_N, 1)}</td>"
            f"<td class='num'>{_fmt(result.peak_time_ms, 0)}</td>"
            f"<td class='num'>{_fmt(result.limit_N, 1)}</td>"
            f"<td class='num'>{_fmt(result.ratio * 100.0, 0)}</td>"
            f"<td class='status-over'>{result.severity.capitalize()}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _contact_rows(contacts: Sequence[ContactForceResult]) -> str:
    rows = []
    for result in sorted(contacts, key=lambda r: -r.ratio):
        peak = (
            _fmt(result.peak_time_ms, 0)
            if result.peak_time_ms is not None
            else "—"
        )
        category = "Facet joint" if result.category == "articular" else "Disc"
        rows.append(
            "<tr>"
            f"<td>{result.name}</td>"
            f"<td>{category}</td>"
            f"<td class='num'>{_fmt(result.max_force_N, 1)}</td>"
            f"<td class='num'>{peak}</td>"
            f"<td class='num'>{_fmt(result.limit_N, 0)}</td>"
            f"<td class='num'>{_fmt(result.ratio * 100.0, 0)}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _energy_rows(energies: Sequence[EnergyResult]) -> str:
    rows = []
    for result in sorted(energies, key=lambda r: -r.ratio):
        rows.append(
            "<tr>"
            f"<td>{result.name}</td>"
            f"<td>{result.kind.capitalize()}</td>"
            f"<td class='num'>{_fmt(result.final_energy_J, 3)}</td>"
            f"<td class='num'>{_fmt(result.limit_J, 1)}</td>"
            f"<td class='num'>{_fmt(result.ratio * 100.0, 1)}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _chip(label: str, count: int) -> str:
    css_class = "chip alert" if count > 0 else "chip ok"
    return (
        f"<div class='{css_class}'>"
        f"<div class='chip-num'>{count}</div>"
        f"<div class='chip-label'>{label}</div>"
        "</div>"
    )


def _plot_tag(encoded: Optional[str], alt: str) -> str:
    if not encoded:
        return ""
    return f"<img class='plot' alt='{alt}' src='data:image/png;base64,{encoded}'>"


def build_html(data: ReportData) -> str:
    """Render the full report HTML document."""
    exceeding_segments = [s for s in data.segments if s.exceeded]
    exceeding_ligaments = [r for r in data.ligaments if r.over_lower]
    exceeding_muscles = [m for m in data.muscles if m.ratio > 1.0]
    exceeding_contacts = [c for c in data.contact_forces if c.ratio > 1.0]
    exceeding_energies = [e for e in data.energies if e.ratio > 1.0]
    facet_disc_count = len(exceeding_contacts) + len(exceeding_energies)

    if exceeding_segments:
        segment_body = (
            "<table><thead><tr>"
            "<th>Segment</th><th>Direction</th><th class='num'>Peak angle [deg]</th>"
            "<th class='num'>Time [ms]</th><th class='num'>ROM limit [deg]</th>"
            "<th class='num'>Beyond limit [deg]</th>"
            "</tr></thead><tbody>"
            + _segment_rows(exceeding_segments)
            + "</tbody></table>"
            + _plot_tag(data.segment_plot, "Segmental angulation plot")
        )
    else:
        segment_body = (
            "<p class='note'>No segment exceeded its range of motion.</p>"
        )

    if exceeding_ligaments:
        ligament_body = (
            "<table><thead><tr>"
            "<th>Ligament</th><th class='num'>Peak strain [%]</th>"
            "<th class='num'>Lower limit [%]</th><th class='num'>Upper limit [%]</th>"
            "<th>Status</th>"
            "</tr></thead><tbody>"
            + _ligament_rows(exceeding_ligaments)
            + "</tbody></table>"
            + _plot_tag(data.ligament_plot, "Ligament strain plot")
        )
    else:
        ligament_body = (
            "<p class='note'>No ligament exceeded its strain limits.</p>"
        )
    if data.ligaments_unevaluated:
        ligament_body += (
            f"<p class='note'>{data.ligaments_unevaluated} ligament(s) have no "
            "strain limits in the VIVA+ dictionary and were not evaluated.</p>"
        )

    if exceeding_muscles:
        muscle_body = (
            "<table><thead><tr>"
            "<th>Muscle component</th><th class='num'>Peak force [N]</th>"
            "<th class='num'>Time [ms]</th><th class='num'>Limit [N]</th>"
            "<th class='num'>Utilization [%]</th><th>Severity</th>"
            "</tr></thead><tbody>"
            + _muscle_rows(exceeding_muscles)
            + "</tbody></table>"
            + _plot_tag(data.muscle_plot, "Muscle force plot")
        )
    else:
        muscle_body = "<p class='note'>No muscle exceeded its injury limit.</p>"

    facet_disc_parts = []
    if exceeding_contacts:
        facet_disc_parts.append(
            "<h3>Contact forces</h3>"
            "<table><thead><tr>"
            "<th>Contact</th><th>Type</th><th class='num'>Peak force [N]</th>"
            "<th class='num'>Time [ms]</th><th class='num'>Limit [N]</th>"
            "<th class='num'>Utilization [%]</th>"
            "</tr></thead><tbody>"
            + _contact_rows(exceeding_contacts)
            + "</tbody></table>"
            + _plot_tag(data.contact_plot, "Contact force plot")
        )
    if exceeding_energies:
        facet_disc_parts.append(
            "<h3>Absorbed energy</h3>"
            "<table><thead><tr>"
            "<th>Part / group</th><th>Type</th>"
            "<th class='num'>Final energy [J]</th><th class='num'>Limit [J]</th>"
            "<th class='num'>Utilization [%]</th>"
            "</tr></thead><tbody>"
            + _energy_rows(exceeding_energies)
            + "</tbody></table>"
            + _plot_tag(data.energy_plot, "Energy plot")
        )
    if facet_disc_parts:
        facet_disc_body = "\n".join(facet_disc_parts)
    else:
        facet_disc_body = (
            "<p class='note'>No articular process or intervertebral disc "
            "exceeded its force or energy limit.</p>"
        )

    logo = (
        f"<div class='logo'>{data.logo_svg}</div>" if data.logo_svg else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>HIVE injury report — {data.run_name}</title>
<style>
{data.font_faces}
@page {{ size: A4; margin: 15mm 14mm 15mm 14mm; }}
* {{ box-sizing: border-box; }}
body {{
  font-family: 'Poppins', 'Segoe UI', sans-serif;
  color: {COLOR_TEXT};
  font-size: 10.5px;
  line-height: 1.45;
  margin: 0;
}}
header {{
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  border-bottom: 2.5px solid {COLOR_BLUE};
  padding-bottom: 8px;
}}
h1 {{ font-size: 21px; font-weight: 600; margin: 0; }}
.subtitle {{ color: {COLOR_MUTED}; font-size: 9.5px; margin-top: 5px; }}
.logo {{ opacity: 0.6; margin-left: 16px; }}
.logo svg {{ height: 58px; width: auto; }}
/* The logo wordmark is SVG text/tspan with a generic sans-serif family;
   render it in the embedded Poppins so it matches the report typography. */
.logo svg text,
.logo svg tspan {{
  font-family: 'Poppins', sans-serif !important;
  font-weight: 600 !important;
}}
.summary {{ display: flex; gap: 8px; margin: 12px 0 4px 0; }}
.chip {{
  flex: 1;
  border: 1px solid {COLOR_BORDER};
  border-left: 4px solid {COLOR_BLUE};
  border-radius: 5px;
  padding: 6px 9px;
}}
.chip.alert {{ border-left-color: {COLOR_RUPTURE}; }}
.chip.ok {{ border-left-color: #1f9d55; }}
.chip-num {{ font-size: 17px; font-weight: 600; }}
.chip-label {{ color: {COLOR_MUTED}; font-size: 8.5px; }}
section {{ margin-top: 16px; }}
h2 {{
  font-size: 14px;
  font-weight: 600;
  margin: 0 0 6px 0;
  padding-bottom: 3px;
  border-bottom: 1px solid {COLOR_BORDER};
  page-break-after: avoid;
}}
h2 .sec-num {{ color: {COLOR_BLUE}; margin-right: 6px; }}
h3 {{ font-size: 11.5px; font-weight: 600; margin: 10px 0 4px 0; }}
table {{ width: 100%; border-collapse: collapse; margin: 6px 0; font-size: 9.5px; page-break-inside: avoid; }}
th {{
  background: #f0f4f8;
  text-align: left;
  padding: 5px 7px;
  border-bottom: 2px solid {COLOR_BLUE};
  font-weight: 600;
}}
td {{ padding: 4px 7px; border-bottom: 1px solid #e4eaf0; vertical-align: top; }}
tbody tr:nth-child(even) td {{ background: #fafbfc; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
th.num {{ text-align: right; }}
.status-over {{ color: {COLOR_RUPTURE}; font-weight: 600; }}
.status-warn {{ color: {COLOR_MINOR}; font-weight: 600; }}
.plot {{ width: 100%; margin: 8px 0 2px 0; page-break-inside: avoid; }}
.note {{ color: {COLOR_MUTED}; font-style: italic; margin: 4px 0; }}
.references {{
  margin-top: 18px;
  padding-top: 6px;
  border-top: 1px solid {COLOR_BORDER};
  color: {COLOR_MUTED};
  font-size: 8px;
}}
</style>
</head>
<body>
<header>
  <div>
    <h1>Whiplash injury report</h1>
    <div class="subtitle">
      Run: <strong>{data.run_name}</strong> &nbsp;·&nbsp; Source: {data.simulation_dir}<br>
      Generated automatically by HIVE on {data.generated}
    </div>
  </div>
  {logo}
</header>

<div class="summary">
  {_chip("Segments beyond ROM", len(exceeding_segments))}
  {_chip("Ligaments over limit", len(exceeding_ligaments))}
  {_chip("Muscles over limit", len(exceeding_muscles))}
  {_chip("Facet / disc over limit", facet_disc_count)}
</div>

<section>
  <h2><span class="sec-num">1</span>Segmental angulation beyond range of motion</h2>
  {segment_body}
</section>

<section>
  <h2><span class="sec-num">2</span>Ligaments exceeding strain limits</h2>
  {ligament_body}
</section>

<section>
  <h2><span class="sec-num">3</span>Injured muscles</h2>
  {muscle_body}
</section>

<section>
  <h2><span class="sec-num">4</span>Injured articular processes and intervertebral discs</h2>
  {facet_disc_body}
</section>

<div class="references">
  Limit references: range of motion — Panjabi et al., 1999; cervical ligament
  strain — Yoganandan et al., 2000; craniovertebral ligament strain — Mattucci
  et al., 2011; facet joint load/energy — Yoganandan et al., 1989; disc
  force/energy — Yoganandan et al., 1996; muscle stress — Martynenko et al.,
  2023. Limits are taken from the HIVE VIVA+ dictionary and
  <em>reference_values.py</em>. Segmental angulation sign convention (positive =
  flexion, negative = extension) matches the HIVE dashboard. Only parts
  exceeding their limits are listed.
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# PDF printing with headless Edge / Chrome
# ---------------------------------------------------------------------------


def find_browser(explicit: Optional[Union[Path, str]] = None) -> Optional[Path]:
    """Locate a headless-capable browser for HTML to PDF printing.

    The ``HIVE_PDF_BROWSER`` environment variable overrides the search.
    """
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_browser = os.environ.get("HIVE_PDF_BROWSER")
    if env_browser:
        candidates.append(Path(env_browser))
    candidates.extend(Path(path) for path in EDGE_CANDIDATES)
    for name in ("msedge", "chrome", "msedge.exe", "chrome.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def print_html_to_pdf(
    html_path: Path, pdf_path: Path, browser: Path, timeout: int = 180
) -> None:
    """Print an HTML file to PDF with headless Edge/Chrome."""
    with tempfile.TemporaryDirectory(prefix="hive_pdf_profile_") as profile:
        command = [
            str(browser),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--user-data-dir={profile}",
            "--virtual-time-budget=5000",
            f"--print-to-pdf={pdf_path}",
            html_path.as_uri(),
        ]
        subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
        raise RuntimeError(
            f"Browser did not produce a PDF: {pdf_path} "
            f"(browser: {browser})"
        )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def generate_injury_report(
    run_folder: Union[Path, str],
    browser: Optional[Union[Path, str]] = None,
) -> Optional[Path]:
    """Build the injury report PDF for a completed whiplash analysis.

    Args:
        run_folder: HIVE run folder containing ``simulation.json`` and the
            whiplash CSVs in ``data/processed`` (legacy layout: CSVs directly
            in the folder).
        browser: Optional explicit Edge/Chrome executable for the HTML to PDF
            step; discovered automatically when omitted.

    Returns:
        The path of ``injury_report.pdf`` written next to ``simulation.json``,
        or ``None`` when required inputs or a browser are missing (the HTML
        report is kept next to the run folder in that case).
    """
    root = Path(run_folder)
    outputs = find_whiplash_outputs(root)
    node_path = outputs.get("node")
    criteria_path = outputs.get("criteria")
    if node_path is None or criteria_path is None:
        print(
            "Warning: injury report skipped — whiplash node/criteria CSVs "
            f"not found in {root}"
        )
        return None

    info = RunFolder(root).read_info()
    run_name = str(info.get("name") or root.name)
    simulation_dir = str(info.get("simulation_dir") or "")
    generated = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    categories = read_vivaplus_categories(VIVAPLUS_DICTIONARY_PATH)
    criteria = read_criteria_csv(criteria_path)

    # Section 1 — segments.
    segments: List[SegmentResult] = evaluate_segments(
        load_segmental_series(node_path), rom_limit_map()
    )
    exceeding_segments = [s for s in segments if s.exceeded]

    # Section 2 — ligaments.
    ligaments, ligaments_unevaluated = evaluate_ligaments(
        criteria, categories.get("ligaments", {})
    )
    exceeding_ligaments = [r for r in ligaments if r.over_lower]

    # Section 3 — muscles.
    muscles: List[MuscleResult] = []
    if outputs.get("beam") is not None:
        muscles = evaluate_muscles(
            load_beam_forces(outputs["beam"]), categories.get("muscles", {})
        )
    exceeding_muscles = [m for m in muscles if m.ratio > 1.0]

    # Section 4 — facet joints and discs.
    contact_forces: List[ContactForceResult] = []
    if outputs.get("contact") is not None:
        contact_forces = evaluate_contact_forces(
            criteria,
            load_contact_series(outputs["contact"]),
            facet_load_limit(categories),
            intervertebral_discs_force_limits,
        )
    energies: List[EnergyResult] = []
    if outputs.get("part_energy") is not None:
        energies = evaluate_energies(
            load_part_energies(outputs["part_energy"]), categories
        )
    exceeding_contacts = [c for c in contact_forces if c.ratio > 1.0]
    exceeding_energies = [e for e in energies if e.ratio > 1.0]

    data = ReportData(
        run_name=run_name,
        simulation_dir=simulation_dir,
        generated=generated,
        logo_svg=_logo_svg(),
        font_faces=_font_face_css(),
        segments=segments,
        ligaments=ligaments,
        ligaments_unevaluated=ligaments_unevaluated,
        muscles=muscles,
        contact_forces=contact_forces,
        energies=energies,
        segment_plot=(
            plot_segmental_results(exceeding_segments) if exceeding_segments else None
        ),
        ligament_plot=(
            plot_ligament_results(exceeding_ligaments) if exceeding_ligaments else None
        ),
        muscle_plot=(
            plot_muscle_results(exceeding_muscles) if exceeding_muscles else None
        ),
        contact_plot=(
            plot_contact_force_results(exceeding_contacts)
            if exceeding_contacts
            else None
        ),
        energy_plot=(
            plot_energy_results(exceeding_energies) if exceeding_energies else None
        ),
    )
    html = build_html(data)

    browser_path = find_browser(browser)
    pdf_path = root / REPORT_FILENAME
    if browser_path is None:
        html_path = root / "injury_report.html"
        html_path.write_text(html, encoding="utf-8")
        print(
            "Warning: no Edge/Chrome browser found for PDF printing; "
            f"HTML report kept at {html_path}"
        )
        return None

    with tempfile.TemporaryDirectory(prefix="hive_report_") as temp_dir:
        html_path = Path(temp_dir) / "injury_report.html"
        html_path.write_text(html, encoding="utf-8")
        print_html_to_pdf(html_path, pdf_path, browser_path)
    print(f"Injury report written to: {pdf_path}")
    return pdf_path
