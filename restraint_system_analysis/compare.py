"""Compare analysed simulations with a reference: the numbers behind ``/compare``.

Pure logic, no Dash. Every compared value comes from the stored status JSON of
each run (``criteria`` + ``derived``). Injury values and risks: lower is
better. Quality checks: pass beats fail. Belt and limiter values describe the
restraint, not the outcome, so they are shown without a verdict.

The "similar" band is a display choice of HIVE, not an injury threshold:
changes smaller than ``SIMILAR_RELATIVE`` (relative) or, for risks, smaller
than ``SIMILAR_RISK_POINTS`` percentage points count as similar.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SIMILAR_RELATIVE = 0.05
SIMILAR_RISK_POINTS = 2.0

BETTER, WORSE, SIMILAR, NOT_COMPARABLE, INFO = (
    "better", "worse", "similar", "not comparable", "info")
REFERENCE = "reference"  # the run the others are judged against
MIXED = "mixed"          # a body region with better and worse values
#: kinds of value
RISK, LOWER_IS_BETTER, PASS_FAIL, DESCRIPTIVE = "risk", "lower", "pass", "info"

HEAD, NECK, THORAX, SPINE, LOWER, BELT, AIRBAG, QUALITY = (
    "Head", "Neck", "Chest", "Spine", "Lower body", "Seatbelt", "Airbags",
    "Simulation quality")
REGIONS = (HEAD, NECK, THORAX, SPINE, LOWER, BELT, AIRBAG, QUALITY)
#: The values shown first on the compare page, the others open with their region.
MAIN_VALUES = re.compile(
    r"HIC15|BrIC|Nij|NIC_max|thorax_risk_AIS3\+_\d+YO|chest_deflection_max|"
    r"femur_(left|right)_peak_force|lumbar_peak_force|shoulder_belt_peak_force|"
    r"airbag_.+_peak_contact_force|quality_hourglass_(ok|ratio)")

#: Default occupant age of results stored before the age was read from the model.
DEFAULT_AGE = 50


@dataclass(frozen=True)
class Item:
    region: str
    label: str
    key: str  # exact key or suffix (as on the restraint page)
    unit: str
    kind: str
    scale: float = 1.0  # stored value * scale = shown value

    @property
    def main(self) -> bool:
        return MAIN_VALUES.fullmatch(self.key) is not None


def catalogue(age: int = DEFAULT_AGE, airbags: Sequence[str] = ()) -> List[Item]:
    """The values compared, region by region, most important first."""
    return [
        Item(HEAD, "Serious head injury (AIS 3+), from HIC", "HIC15_risk_AIS3+", "%", RISK, 100),
        Item(HEAD, "HIC15", "HIC15", "", LOWER_IS_BETTER),
        Item(HEAD, "Brain injury AIS 4+ (DAMAGE)", "DAMAGE_risk_AIS4+", "%", RISK, 100),
        Item(HEAD, "BrIC", "BrIC", "", LOWER_IS_BETTER),
        Item(HEAD, "Peak head acceleration", "head_peak_resultant_acceleration", "g",
             LOWER_IS_BETTER),
        Item(NECK, "Nij", "Nij", "", LOWER_IS_BETTER),
        Item(NECK, "Neck tension", "neck_tension_max", "kN", LOWER_IS_BETTER),
        Item(NECK, "Neck extension moment", "neck_extension_moment_max", "Nm", LOWER_IS_BETTER),
        Item(NECK, "Minor neck injury (AIS 1), from NIC", "NIC_risk", "%", RISK, 100),
        Item(NECK, "NIC", "NIC_max", "m²/s²", LOWER_IS_BETTER),
        Item(NECK, "Worst ligament stretch / failure onset", "neck_ligament_worst_ratio", "",
             LOWER_IS_BETTER),
        Item(THORAX, f"Serious chest injury (AIS 3+), age {age}",
             f"thorax_risk_AIS3+_{age}YO", "%", RISK, 100),
        Item(THORAX, f"Expected broken ribs, age {age}", f"expected_fractured_ribs_{age}YO",
             "", LOWER_IS_BETTER),
        Item(THORAX, "Chest deflection", "chest_deflection_max", "mm", LOWER_IS_BETTER),
        Item(LOWER, "Proximal femur fracture, left", "femur_proximal_fracture_risk_L", "%",
             RISK, 100),
        Item(LOWER, "Proximal femur fracture, right", "femur_proximal_fracture_risk_R", "%",
             RISK, 100),
        Item(LOWER, "Femur shaft fracture, left", "femur_shaft_fracture_risk_L", "%", RISK, 100),
        Item(LOWER, "Femur shaft fracture, right", "femur_shaft_fracture_risk_R", "%", RISK, 100),
        *[Item(LOWER, f"Knee {key} strain, {name}", f"knee_strain_{key}_{side}", "%", DESCRIPTIVE)
          for key in ("MCL", "LCL", "ACL", "PCL", "PL")
          for side, name in (("L", "left"), ("R", "right"))],
        Item(LOWER, "Femur force, left", "femur_left_peak_force", "kN", LOWER_IS_BETTER),
        Item(LOWER, "Femur force, right", "femur_right_peak_force", "kN", LOWER_IS_BETTER),
        Item(LOWER, "Peak pelvis acceleration", "pelvis_peak_resultant_acceleration", "g",
             LOWER_IS_BETTER),
        Item(SPINE, "Lumbar force (L2)", "lumbar_peak_force", "kN", LOWER_IS_BETTER),
        Item(SPINE, "Thoracic spine max tension", "spine_beam_max_tension", "kN",
             LOWER_IS_BETTER),
        Item(SPINE, "Thoracic spine max compression", "spine_beam_max_compression", "kN",
             LOWER_IS_BETTER),
        Item(BELT, "Shoulder belt peak force", "shoulder_belt_peak_force", "kN", DESCRIPTIVE),
        Item(BELT, "Lap belt peak force", "lap_belt_peak_force", "kN", DESCRIPTIVE),
        Item(BELT, "Load limiter level (model)", "load_limiter_level", "kN", DESCRIPTIVE),
        Item(BELT, "Load limiter peak force", "load_limiter_peak_force", "kN", DESCRIPTIVE),
        Item(BELT, "Load limiter pay-out", "load_limiter_payout", "mm", DESCRIPTIVE),
        Item(BELT, "Energy absorbed by the limiter", "limiter_energy", "J", DESCRIPTIVE),
        Item(BELT, "Pretensioner pull-in", "pretensioner_pull_in", "mm", DESCRIPTIVE),
        Item(BELT, "Belt to occupant contact force", "belt_contact_occupant_peak_force",
             "kN", DESCRIPTIVE),
        Item(BELT, "Belt fabric internal energy", "belt_fabric_energy_max", "J",
             DESCRIPTIVE),
        # the contact groups of the belt dictionary are named like these regions
        Item(BELT, "Share of the occupant's energy taken by the belt",
             f"occupant_energy_share[{BELT}]", "%", DESCRIPTIVE),
        Item(AIRBAG, "Share of the occupant's energy taken by the airbags",
             f"occupant_energy_share[{AIRBAG}]", "%", DESCRIPTIVE),
    ] + [
        item for name in airbags for item in (
            Item(AIRBAG, f"{name} peak pressure", f"airbag_{name}_peak_pressure", "kPa",
                 DESCRIPTIVE),
            Item(AIRBAG, f"{name} peak volume", f"airbag_{name}_peak_volume", "L",
                 DESCRIPTIVE),
            Item(AIRBAG, f"{name} contact force on the occupant",
                 f"airbag_{name}_peak_contact_force", "kN", DESCRIPTIVE))
    ] + [
        Item(QUALITY, "Hourglass energy check", "quality_hourglass_ok", "", PASS_FAIL),
        Item(QUALITY, "Hourglass energy / internal energy", "quality_hourglass_ratio", "%",
             LOWER_IS_BETTER),
        Item(QUALITY, "Hourglass energy / internal energy, human body model",
             "quality_hbm_hourglass_ratio", "%", LOWER_IS_BETTER),
        Item(QUALITY, "Added mass check", "quality_added_mass_ok", "", PASS_FAIL),
        Item(QUALITY, "Final energy ratio", "quality_energy_ratio_final", "", DESCRIPTIVE),
    ]


@dataclass
class Row:
    item: Item
    a: Optional[float]
    b: Optional[float]
    verdict: str  # of B relative to A
    note: str = ""

    @property
    def change(self) -> Optional[float]:
        """B - A in shown units (percentage points for risks)."""
        if self.a is None or self.b is None:
            return None
        return self.b - self.a

    @property
    def relative(self) -> Optional[float]:
        if self.change is None or not self.a:
            return None
        return self.change / abs(self.a)


def lookup(values: Dict[str, float], key: str) -> Optional[float]:
    """Exact key, else the first key ending in ``_<key>`` (as the restraint page)."""
    if key in values:
        return values[key]
    for name, value in values.items():
        if name.endswith(f"_{key}"):
            return value
    return None


def values_of(status: dict) -> Dict[str, float]:
    merged = dict(status.get("criteria", {}))
    merged.update(status.get("derived", {}))
    return {k: float(v) for k, v in merged.items()
            if isinstance(v, (int, float)) and v == v}  # drop NaN


def load_status(folder: Path) -> dict:
    from restraint_system_analysis.hbm import STATUS_JSON

    return json.loads((Path(folder) / STATUS_JSON).read_text(encoding="utf-8"))


def verdict(item: Item, a: Optional[float], b: Optional[float]) -> str:
    if item.kind == DESCRIPTIVE:
        return INFO
    if a is None or b is None:
        return NOT_COMPARABLE
    if item.kind == PASS_FAIL:
        if bool(a) == bool(b):
            return SIMILAR
        return BETTER if b else WORSE
    change = b - a
    if item.kind == RISK and abs(change) < SIMILAR_RISK_POINTS:
        return SIMILAR
    base = max(abs(a), abs(b))
    if base == 0 or abs(change) / base < SIMILAR_RELATIVE:
        return SIMILAR
    return BETTER if change < 0 else WORSE


#: Neck values that depend on how the neck loads were obtained.
NECK_LOAD_KEYS = ("Nij", "neck_tension_max", "neck_extension_moment_max")


def _calculated_nij(values: Dict[str, float]) -> Optional[float]:
    if "Nij" not in values:
        return None
    if values.get("Nij_method_measured"):
        return values.get("Nij_calculated")
    return values["Nij"]


def _calculated_nij_key(values: Dict[str, float]) -> str:
    return "Nij_calculated" if values.get("Nij_method_measured") else "Nij"


def compare_values(values_a: Dict[str, float], values_b: Dict[str, float],
                   age: Optional[int] = None, invalid_a: Optional[Dict[str, str]] = None,
                   invalid_b: Optional[Dict[str, str]] = None,
                   calculated_nij: bool = False,
                   names: Tuple[str, str] = ("A", "B")) -> List[Row]:
    """Rows of B against A.

    * Neck loads measured in one run and calculated in the other are not mixed:
      Nij is then compared on the calculated values of both (when available),
      the neck force and moment are marked not comparable.
    * ``invalid_a`` / ``invalid_b`` (``{key: reason}``, see
      :func:`restraint_system_analysis.sampling.invalid_keys`): values that are not
      valid in a run, e.g. HIC from output saved too rarely, are not comparable.
    * ``calculated_nij``: use the calculated Nij of both runs in any case, because
      another run of the comparison has no measured one.
    * ``names`` of A and B in the notes."""
    invalid_a, invalid_b = invalid_a or {}, invalid_b or {}
    methods = [v.get("Nij_method_measured") for v in (values_a, values_b)]
    mixed = None not in methods and bool(methods[0]) != bool(methods[1])
    rows = []
    # Rib risk at the occupant age each model was built for (*PARAMETER AGE).
    ages = [age if age is not None else int(round(v.get("occupant_age", DEFAULT_AGE)))
            for v in (values_a, values_b)]
    airbags = sorted({name[len("airbag_"):-len("_peak_volume")]
                      for v in (values_a, values_b) for name in v
                      if name.startswith("airbag_") and name.endswith("_peak_volume")})
    for item in catalogue(ages[0], airbags):
        key_b = item.key.replace(f"_{ages[0]}YO", f"_{ages[1]}YO")
        a, b = lookup(values_a, item.key), lookup(values_b, key_b)
        keys = (item.key, key_b)
        note = ""
        if key_b != item.key and (a is not None or b is not None):
            rows.append(Row(item, a if a is None else a * item.scale,
                            b if b is None else b * item.scale, NOT_COMPARABLE,
                            f"different occupant age in the models ({names[0]}: "
                            f"{ages[0]}, {names[1]}: {ages[1]} years)"))
            continue
        if (mixed and item.key in NECK_LOAD_KEYS) or (calculated_nij and item.key == "Nij"):
            if item.key == "Nij":
                a, b = _calculated_nij(values_a), _calculated_nij(values_b)
                keys = (_calculated_nij_key(values_a), _calculated_nij_key(values_b))
                note = ("calculated from head motion in all runs (not every run has a "
                        "load cell)")
            else:
                rows.append(Row(item, a, b, NOT_COMPARABLE,
                                "measured in one run, calculated in the other"))
                continue
        a = None if a is None else a * item.scale
        b = None if b is None else b * item.scale
        if a is None and b is None:
            continue
        reasons = [f"not valid in {side}: {reason}" for side, reason in
                   ((names[0], lookup(invalid_a, keys[0])),
                    (names[1], lookup(invalid_b, keys[1])))
                   if reason]
        if reasons:
            rows.append(Row(item, a, b, NOT_COMPARABLE, "; ".join(reasons)))
            continue
        rows.append(Row(item, a, b, verdict(item, a, b), note))
    return rows


@dataclass
class Run:
    """One simulation of a comparison."""
    name: str
    values: Dict[str, float]
    invalid: Dict[str, str] = field(default_factory=dict)


@dataclass
class ManyRow:
    """One value of several runs: a cell per run, each judged against the reference."""
    item: Item
    cells: List[Row]


def compare_many(runs: Sequence[Run], reference: int = 0) -> List[ManyRow]:
    """Every run against ``runs[reference]``. The reference's own cell has the
    verdict :data:`REFERENCE`. Values that no run has are left out."""
    base = runs[reference]
    methods = {bool(r.values["Nij_method_measured"]) for r in runs
               if "Nij_method_measured" in r.values}
    columns = []
    for index, run in enumerate(runs):
        rows = compare_values(base.values, run.values, invalid_a=base.invalid,
                              invalid_b={} if index == reference else run.invalid,
                              calculated_nij=len(methods) > 1, names=(base.name, run.name))
        columns.append({row.item.key: row for row in rows})
    airbags = sorted({key[len("airbag_"):-len("_peak_volume")] for run in runs
                      for key in run.values
                      if key.startswith("airbag_") and key.endswith("_peak_volume")})
    age = int(round(base.values.get("occupant_age", DEFAULT_AGE)))
    out = []
    for item in catalogue(age, airbags):
        cells = [column.get(item.key) or Row(item, None, None, NOT_COMPARABLE)
                 for column in columns]
        if all(cell.a is None and cell.b is None for cell in cells):
            continue
        own = cells[reference]
        if own.verdict != NOT_COMPARABLE:       # else missing or not valid in the reference
            own.verdict = REFERENCE
        out.append(ManyRow(item, cells))
    return out


def region_basis(rows: Sequence[ManyRow], index: int, region: str) -> List[ManyRow]:
    """The values that judge run ``index`` in one body region: the main ones, or the
    region's others when no main value can be compared (e.g. no load cell)."""
    judged = [row for row in rows if row.item.region == region
              and row.cells[index].verdict in (BETTER, WORSE, SIMILAR)]
    return [row for row in judged if row.item.main] or judged


def region_verdict(rows: Sequence[ManyRow], index: int, region: str) -> str:
    """Run ``index`` in one body region, from :func:`region_basis`. The values are not
    weighed against each other: some better and some worse is :data:`MIXED`."""
    found = {row.cells[index].verdict for row in region_basis(rows, index, region)}
    if {BETTER, WORSE} <= found:
        return MIXED
    return next((v for v in (BETTER, WORSE, SIMILAR) if v in found), NOT_COMPARABLE)


def short_names(names: Sequence[str]) -> List[str]:
    """The names without the analysis date and the parts they all share; full
    names when that leaves nothing or two equal ones."""
    plain = [re.sub(r"^\d{4}-\d\d-\d\d_", "", name) or name for name in names]
    parts = [name.split("_") for name in plain]
    common = set(parts[0]).intersection(*parts[1:]) if len(parts) > 1 else set()
    short = ["_".join(p for p in name if p not in common) for name in parts]
    for candidate in (short, plain):
        if all(candidate) and len(set(candidate)) == len(names):
            return candidate
    return list(names)


def format_value(value: Optional[float], item: Item) -> str:
    if value is None:
        return "n/a"
    if item.kind == PASS_FAIL:
        return "pass" if value else "fail"
    if item.kind == RISK and 0 < abs(value) < 0.01:   # no "4.04e-08 %"
        return f"<0.01 {item.unit}".strip()
    text = f"{value:.0f}" if abs(value) >= 100 else f"{value:.3g}"
    return f"{text} {item.unit}".strip()


def format_change(row: Row) -> str:
    if row.change is None or row.item.kind == PASS_FAIL or row.verdict == NOT_COMPARABLE:
        return ""
    if row.item.kind == RISK:
        # "±0 pts" rather than "-0 pts" for a change too small to show
        return "±0 pts" if abs(row.change) < 0.5 else f"{row.change:+.0f} pts"
    text = f"{row.change:+.3g} {row.item.unit}".strip()
    if row.relative is not None:
        text += f" ({100 * row.relative:+.0f} %)"
    return text


def find_runs(folders: Sequence[Path]) -> List[Tuple[Path, dict]]:
    """(folder, status) of each folder that has stored results."""
    out = []
    for folder in folders:
        try:
            out.append((Path(folder), load_status(folder)))
        except (OSError, ValueError):
            continue
    return out
