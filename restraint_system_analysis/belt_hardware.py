"""Load limiters and pretensioner firing read from the keyword files.

The values come from the model definition, not from the shape of the force
curves:

- **Load limiters.** A limiter is either
  - a discrete spring (``*ELEMENT_DISCRETE``) whose part title contains
    "limiter", with a ``*MAT_SPRING_GENERAL_NONLINEAR`` (loading curve LCDL),
    ``*MAT_SPRING_INELASTIC`` (LCFD) or ``*MAT_SPRING_NONLINEAR_ELASTIC`` (LCD)
    force/deflection curve, as in the Generic cockpit; or
  - a retractor whose loading curve (``*ELEMENT_SEATBELT_RETRACTOR`` LLCID) has
    a knee.

  The ``"limiters"`` block of the belt dictionary (``{label: element id}``)
  overrides the title search. The nominal limiter level is the force at the
  knee of the curve: the point where the slope drops the most.
- **Pretensioner firing.** ``*ELEMENT_SEATBELT_PRETENSIONER`` names up to four
  sensors and a delay (TIME). Time sensors (``*ELEMENT_SEATBELT_SENSOR``
  SBSTYP = 3) trigger at their TIME, so the firing time is the earliest sensor
  time plus the delay. Other sensor types depend on the simulation, so the
  firing time is then not known from the keywords.

``*PARAMETER`` and ``*PARAMETER_EXPRESSION`` values (``&NAME``) are resolved.
Card layouts: LS-DYNA Keyword User's Manual Vol. I (R13), ``*DEFINE_CURVE``,
``*ELEMENT_DISCRETE``, ``*ELEMENT_SEATBELT_PRETENSIONER``,
``*ELEMENT_SEATBELT_RETRACTOR``, ``*ELEMENT_SEATBELT_SENSOR``, ``*MAT_S06``,
``*MAT_S08``, ``*MAT_S04``, ``*PARAMETER``.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from restraint_system_analysis.context import ResolvedInclude
from restraint_system_analysis.include_resolver import iter_keyword_blocks

#: ``*MAT_SPRING_...`` keywords and the field index of their loading curve.
SPRING_MATERIALS = {
    "*MAT_SPRING_GENERAL_NONLINEAR": 1,   # MID, LCDL, LCDU, ...
    "*MAT_SPRING_INELASTIC": 1,           # MID, LCFD, KU, CTF
    "*MAT_SPRING_NONLINEAR_ELASTIC": 1,   # MID, LCD, LCR
    "*MAT_S06": 1,
    "*MAT_S08": 1,
    "*MAT_S04": 1,
}
#: ``*ELEMENT_SEATBELT_SENSOR`` type of a time sensor.
TIME_SENSOR = 3
LIMITER_TITLE = re.compile(r"limiter", re.IGNORECASE)

_WANTED = ("*PARAMETER", "*DEFINE_CURVE", "*PART", "*MAT_SPRING", "*MAT_S0",
           "*ELEMENT_DISCRETE", "*ELEMENT_SEATBELT_PRETENSIONER",
           "*ELEMENT_SEATBELT_RETRACTOR", "*ELEMENT_SEATBELT_SENSOR")


@dataclass
class Limiter:
    """One load limiter and its nominal force/deflection curve."""

    label: str
    kind: str                       # "discrete" or "retractor"
    element: int                    # discrete element or retractor ID
    deflection: np.ndarray          # mm (pay-out)
    force: np.ndarray               # kN
    nodes: Tuple[int, ...] = ()     # discrete element nodes (for the belt diagram)

    def knee(self) -> Optional[Tuple[float, float]]:
        """``(pay-out, force)`` where the curve's slope drops the most."""
        x, y = self.deflection, self.force
        keep = x >= 0
        x, y = x[keep], y[keep]
        if x.size < 3:
            return None
        slope = np.diff(y) / np.where(np.diff(x) > 0, np.diff(x), np.nan)
        ratios = slope[1:] / np.where(slope[:-1] > 0, slope[:-1], np.nan)
        if not np.isfinite(ratios).any():
            return None
        k = int(np.nanargmin(ratios)) + 1
        if not ratios[k - 1] < 0.5:      # no clear knee: not a limiter curve
            return None
        return float(x[k]), float(y[k])

    @property
    def level(self) -> Optional[float]:
        knee = self.knee()
        return None if knee is None else knee[1]

    @property
    def top_level(self) -> float:
        return float(np.max(self.force)) if self.force.size else float("nan")


@dataclass
class BeltHardware:
    """Limiters and pretensioner firing found in the keyword files."""

    limiters: List[Limiter] = field(default_factory=list)
    #: Pretensioner ID -> firing time [ms] (``None``: not a time sensor).
    pretensioner_firing: Dict[int, Optional[float]] = field(default_factory=dict)

    @property
    def firing_time(self) -> Optional[float]:
        times = [t for t in self.pretensioner_firing.values() if t is not None]
        return min(times) if times else None


# --- Small parsers ------------------------------------------------------------
def _fields(line: str, width: int, count: int) -> List[str]:
    return [line[i * width:(i + 1) * width].strip() for i in range(count)]


def _number(text: str, params: Mapping[str, float]) -> Optional[float]:
    text = text.strip()
    if not text:
        return None
    sign = 1.0
    if text.startswith("-&"):
        sign, text = -1.0, text[1:]
    if text.startswith("&"):
        value = params.get(text[1:].upper())
        return None if value is None else sign * value
    try:
        return float(text)
    except ValueError:
        return None


def _int(text: str, params: Mapping[str, float]) -> Optional[int]:
    value = _number(text, params)
    return None if value is None else int(value)


def _evaluate(expression: str, params: Mapping[str, float]) -> Optional[float]:
    """Evaluate a ``*PARAMETER_EXPRESSION`` with the known parameters only."""
    names = {k: v for k, v in params.items()}
    names.update({n: getattr(math, n) for n in ("sin", "cos", "tan", "sqrt", "exp",
                                                "log", "pi", "atan", "asin", "acos")})
    expression = expression.replace("&", "").strip()
    tokens = re.findall(r"(?<![\d.])[A-Za-z_][A-Za-z0-9_]*", expression)  # not the e of 1e-6
    scope = {}
    for token in tokens:
        key = token.upper() if token.upper() in params else token.lower()
        if key not in names:
            return None
        scope[token] = names[key]
    try:
        return float(eval(expression, {"__builtins__": {}}, scope))  # noqa: S307
    except Exception:
        return None


def read_parameters(blocks: Sequence[Tuple[str, List[str]]]) -> Dict[str, float]:
    """``*PARAMETER`` values (4 pairs of 10-character fields per line) and
    ``*PARAMETER_EXPRESSION`` results, by upper-case name."""
    params: Dict[str, float] = {}
    expressions: List[Tuple[str, str]] = []
    for keyword, lines in blocks:
        if keyword.startswith("*PARAMETER_EXPRESSION"):
            for line in lines:
                head = line[:10].split()
                if len(head) >= 2 and head[0].upper() in ("R", "I"):
                    expressions.append((head[1].upper(), line[10:].strip()))
                elif expressions and line.strip() and not line[:10].strip():
                    name, text = expressions[-1]          # continuation line
                    expressions[-1] = (name, text + line.strip())
        elif keyword.startswith("*PARAMETER") and "DUPLICATION" not in keyword:
            for line in lines:
                for i in range(0, 80, 20):
                    head = line[i:i + 10].split()
                    value = line[i + 10:i + 20].strip()
                    if len(head) == 2 and head[0].upper() in ("R", "I") and value:
                        try:
                            params[head[1].upper()] = float(value)
                        except ValueError:
                            pass
    for _ in range(3):                       # expressions may use each other
        for name, text in expressions:
            value = _evaluate(text, params)
            if value is not None:
                params[name] = value
    return params


def read_curves(blocks: Sequence[Tuple[str, List[str], int]],
                params: Mapping[str, float]) -> Dict[int, Tuple[np.ndarray, np.ndarray]]:
    """``*DEFINE_CURVE`` data with SFA/SFO/OFFA/OFFO applied: ``{lcid: (x, y)}``."""
    curves: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
    for keyword, lines, offset in blocks:
        if not keyword.startswith("*DEFINE_CURVE") or keyword.startswith(
                ("*DEFINE_CURVE_FUNCTION", "*DEFINE_CURVE_SMOOTH", "*DEFINE_CURVE_TRIM")):
            continue
        data = list(lines)
        if keyword.endswith("_TITLE") and data:
            data = data[1:]
        if not data:
            continue
        head = _fields(data[0], 10, 6)
        lcid = _int(head[0], params)
        if lcid is None:
            continue
        sfa = _number(head[2], params) or 1.0
        sfo = _number(head[3], params) or 1.0
        offa = _number(head[4], params) or 0.0
        offo = _number(head[5], params) or 0.0
        xs, ys = [], []
        for line in data[1:]:
            a, o = (_number(t, params) for t in _fields(line, 20, 2))
            if a is not None and o is not None:
                xs.append(sfa * a + offa)
                ys.append(sfo * o + offo)
        curves[lcid + offset] = (np.array(xs), np.array(ys))
    return curves


# --- Model reading ------------------------------------------------------------
def read_belt_hardware(files: Sequence[ResolvedInclude],
                       belt_dictionary: Optional[Mapping[str, object]] = None
                       ) -> BeltHardware:
    """Limiters and pretensioner firing times of the model."""
    raw: List[Tuple[str, List[str], ResolvedInclude]] = []
    for include in files:
        try:
            for keyword, lines in iter_keyword_blocks(include.path,
                                                      lambda k: k.startswith(_WANTED)):
                raw.append((keyword, lines, include))
        except OSError:
            continue
    params = read_parameters([(k, l) for k, l, _ in raw])
    curves = read_curves([(k, l, inc.offsets.function) for k, l, inc in raw], params)

    parts: Dict[int, Tuple[str, int]] = {}            # pid -> (title, mid)
    materials: Dict[int, int] = {}                    # mid -> loading curve
    discretes: Dict[int, int] = {}                    # eid -> pid
    discrete_nodes: Dict[int, Tuple[int, ...]] = {}   # eid -> (n1, n2)
    sensors: Dict[int, Optional[float]] = {}          # sensor -> trigger time
    pretensioners: Dict[int, Tuple[List[int], float]] = {}
    retractors: Dict[int, int] = {}                   # retractor -> LLCID
    for keyword, lines, inc in raw:
        off = inc.offsets
        data = [line for line in lines if line.strip()]
        if keyword.startswith("*PART") and not keyword.startswith(("*PART_", "*PARTS")) \
                or keyword in ("*PART_TITLE",):
            for i in range(0, len(data) - 1, 2):      # title line + card 1
                card = _fields(data[i + 1], 10, 3)
                pid, mid = _int(card[0], params), _int(card[2], params)
                if pid is not None and mid is not None:
                    parts[pid + off.part] = (data[i].strip(), mid + off.material)
        elif keyword.startswith(tuple(SPRING_MATERIALS)):
            base = next(k for k in SPRING_MATERIALS if keyword.startswith(k))
            rows = data[1:] if keyword.endswith("_TITLE") else data
            if rows:
                card = _fields(rows[0], 10, 3)
                mid = _int(card[0], params)
                lcid = _int(card[SPRING_MATERIALS[base]], params)
                if mid is not None and lcid:
                    materials[mid + off.material] = lcid + off.function
        elif keyword.startswith("*ELEMENT_DISCRETE"):
            for line in data:
                eid, pid = _int(line[0:8], params), _int(line[8:16], params)
                if eid is not None and pid is not None:
                    discretes[eid + off.element] = pid + off.part
                    ends = [_int(line[i:i + 8], params) for i in (16, 24)]
                    discrete_nodes[eid + off.element] = tuple(
                        n + off.node for n in ends if n)
        elif keyword.startswith("*ELEMENT_SEATBELT_SENSOR"):
            i = 0
            while i < len(data):
                card = _fields(data[i], 10, 2)
                sid, kind = _int(card[0], params), _int(card[1], params)
                second = data[i + 1] if i + 1 < len(data) else ""
                if sid is not None:
                    sensors[sid + off.element] = (
                        _number(_fields(second, 10, 1)[0], params)
                        if kind == TIME_SENSOR else None)
                i += 2
        elif keyword.startswith("*ELEMENT_SEATBELT_PRETENSIONER"):
            for i in range(0, len(data) - 1, 2):
                card1 = _fields(data[i], 10, 6)
                card2 = _fields(data[i + 1], 10, 2)
                pid = _int(card1[0], params)
                ids = [_int(t, params) for t in card1[2:6]]
                delay = _number(card2[1], params) or 0.0
                if pid is not None:
                    pretensioners[pid + off.element] = (
                        [s + off.element for s in ids if s], delay)
        elif keyword.startswith("*ELEMENT_SEATBELT_RETRACTOR"):
            for i in range(0, len(data) - 1, 2):
                rid = _int(_fields(data[i], 10, 1)[0], params)
                llcid = _int(_fields(data[i + 1], 10, 3)[2], params)
                if rid is not None and llcid:
                    retractors[rid + off.element] = llcid + off.function

    hardware = BeltHardware()
    for pid, (sensor_ids, delay) in pretensioners.items():
        times = [sensors.get(s) for s in sensor_ids]
        known = [t for t in times if t is not None]
        # Any non-time sensor makes the firing depend on the simulation.
        hardware.pretensioner_firing[pid] = (
            min(known) + delay if known and len(known) == len(times) else None)

    chosen = dict((belt_dictionary or {}).get("limiters", {}))
    if chosen:
        wanted = {int(eid): str(label) for label, eid in chosen.items()}
    else:
        wanted = {eid: parts[pid][0] for eid, pid in discretes.items()
                  if pid in parts and LIMITER_TITLE.search(parts[pid][0])}
    for eid, label in sorted(wanted.items()):
        pid = discretes.get(eid)
        mid = parts.get(pid, ("", None))[1] if pid is not None else None
        curve = curves.get(materials.get(mid, -1))
        if curve is not None and curve[0].size:
            hardware.limiters.append(Limiter(label, "discrete", eid, *curve,
                                             nodes=discrete_nodes.get(eid, ())))
    for rid, lcid in sorted(retractors.items()):
        curve = curves.get(lcid)
        if curve is None:
            continue
        limiter = Limiter(f"Retractor {rid}", "retractor", rid, *curve)
        if limiter.knee() is not None:
            hardware.limiters.append(limiter)
    return hardware


# --- Results ------------------------------------------------------------------
def limiter_metrics(limiter: Limiter, time: np.ndarray, force: np.ndarray,
                    payout: np.ndarray) -> Dict[str, Tuple[str, float]]:
    """Peak force, pay-out, energy and (when reached) the time the nominal
    limiter level was reached."""
    out: Dict[str, Tuple[str, float]] = {}
    if time.size < 2:
        return out
    out["peak_force"] = ("kN", float(np.nanmax(force)))
    out["peak_force_time"] = ("ms", float(time[int(np.nanargmax(force))]))
    out["payout"] = ("mm", float(np.nanmax(payout)))
    d_pay = np.clip(np.diff(payout), 0, None)
    out["energy"] = ("J", float(np.sum(0.5 * (force[1:] + force[:-1]) * d_pay)))
    out["top_level"] = ("kN", limiter.top_level)
    knee = limiter.knee()
    if knee is not None:
        out["level"] = ("kN", knee[1])
        out["level_payout"] = ("mm", knee[0])
        reached = np.nonzero(payout >= knee[0])[0]
        out["reached"] = ("-", float(reached.size > 0))
        if reached.size:
            out["onset"] = ("ms", float(time[reached[0]]))
    return out
