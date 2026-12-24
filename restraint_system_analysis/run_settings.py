"""What kind of simulation a run is: crash, belt, airbags, timing and outputs.

Everything is read from the run's own keyword files (kept with the run in the
workspace, so no binout is needed) and written to ``restraint_run_settings.json``:

- ``facts``: settings with a label, value, meaning and the keyword they come
  from. Two kinds:

  - model-independent ones read straight from LS-DYNA keywords (LS-DYNA
    Keyword User's Manual Vol. I, R13): end time (``*CONTROL_TERMINATION``),
    time step and mass scaling (``*CONTROL_TIMESTEP``), output intervals
    (``*DATABASE_<file>``, ``*DATABASE_BINARY_D3PLOT``), gravity
    (``*LOAD_BODY_X/Y/Z``), global damping (``*DAMPING_GLOBAL``), the belt
    limiter levels and pretensioner firing time (``belt_hardware``) and the
    airbags (``airbag.read_airbags``);
  - cockpit ones that exist only as ``*PARAMETER`` names (speed change, pulse,
    limiter levels, airbag pressure ...). What they mean is not in the
    keywords, so it is written once per cockpit model in the ``run_settings``
    block of the cockpit dictionary, with the keyword each one feeds.

- ``parameters``: every ``*PARAMETER`` and ``*PARAMETER_EXPRESSION`` of the
  run with its value, its expression, the ``$`` comment lines written just
  above it and its file, with no interpretation.
- ``title`` (``*TITLE``) and ``notes``: the ``$`` comment lines of the main
  keyword file, where runs are usually described.

Curve abscissas follow LS-DYNA: time = SFA * (value + OFFA) (``*DEFINE_CURVE``).
"""

import json
import re
from pathlib import Path
from functools import lru_cache
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from restraint_system_analysis.belt_hardware import _evaluate, _fields, _number, read_parameters
from restraint_system_analysis.context import ResolvedInclude
from restraint_system_analysis.include_resolver import _ENCODING

RUN_SETTINGS_JSON = "restraint_run_settings.json"
#: Standard gravity in mm/ms^2 (model units mm-ms-kg): 9.80665 m/s^2 (ISO 80000-3).
G_MM_MS2 = 9.80665e-3
CRASH, BELT, AIRBAGS, RUN = ("Crash and timing", "Seatbelt", "Airbags and interior",
                             "Run and outputs")
GROUPS = (CRASH, BELT, AIRBAGS, RUN)
#: ASCII / binout output files: *DATABASE_<name>, first field = DT (ms).
OUTPUT_FILES = ("NODOUT", "SECFORC", "ELOUT", "ABSTAT", "SBTOUT", "RCFORC", "GLSTAT",
                "MATSUM", "DEFORC", "JNTFORC", "RBDOUT", "SLEOUT", "SPCFORC", "BNDOUT")
_WANTED = ("*TITLE", "*CONTROL_TERMINATION", "*CONTROL_TIMESTEP", "*DATABASE_",
           "*LOAD_BODY_", "*DAMPING_GLOBAL", "*DEFINE_CURVE")
_MAX_NOTES = 200
#: Copied keys larger than this are skipped by ``quick_settings`` (node and
#: state files of a settled occupant reach several hundred MB; the settings
#: live in the small main and cockpit files).
QUICK_MAX_BYTES = 20_000_000
#: Short labels of the facts HIVE builds itself, for the workspace drop-down. The
#: cockpit's own settings get theirs from its dictionary ("summary").
CRASH_START = "Crash pulse starts at"
CODE_SUMMARY = {CRASH_START: "Crash at", "Airbags in the model": "Airbags",
                "Simulated time": "End time"}


# ---------------------------------------------------------------- reading
def _parameter_rows(keyword: str, line: str) -> List[Tuple[str, str]]:
    """``(name, text)`` pairs of one *PARAMETER(_EXPRESSION) data line."""
    if keyword.startswith("*PARAMETER_EXPRESSION"):
        head = line[:10].split()
        if len(head) >= 2 and head[0].upper() in ("R", "I"):
            return [(head[1].upper(), line[10:].strip())]
        return []
    rows = []
    for i in range(0, 80, 20):
        head = line[i:i + 10].split()
        value = line[i + 10:i + 20].strip()
        if len(head) == 2 and head[0].upper() in ("R", "I") and value:
            rows.append((head[1].upper(), value))
    return rows


def _comment(line: str) -> Optional[str]:
    """Text of a ``$`` line worth showing (not a field header or tool tag)."""
    text = line[1:].strip()
    if not text or line.startswith("$#") or text.startswith(("ANSA_", "HIVE copy")) \
            or set(text) <= set("-=*$ ") or text.count("|") >= 2:
        return None
    return text


def scan(files: Sequence[ResolvedInclude]):
    """One pass over the model: wanted blocks, parameter lines with their
    comments, the title and the main file's comments."""
    blocks: List[Tuple[str, List[str], ResolvedInclude]] = []
    parameters: List[dict] = []
    notes: List[str] = []
    main = files[0] if files else None
    from restraint_system_analysis.keyword_index import keywords

    for include in files:
        try:
            if include is not main and not any(
                    k.startswith(_WANTED) or k.startswith("*PARAMETER")
                    for k in keywords(include.path)):
                continue   # e.g. the mesh or the settled state: nothing to read
            handle = include.path.open("r", encoding=_ENCODING)
        except OSError:
            continue
        keyword, keep, lines, comments = None, False, [], []
        with handle:
            for raw in handle:
                line = raw.rstrip("\r\n")
                if line.startswith("$"):
                    text = _comment(line)
                    if text is not None:
                        comments.append(text)
                        if include is main and len(notes) < _MAX_NOTES:
                            notes.append(text)
                    continue
                if line.startswith("*"):
                    if keep:
                        blocks.append((keyword, lines, include))
                    keyword = line.strip().upper()
                    keep = keyword.startswith(_WANTED) or keyword.startswith("*PARAMETER")
                    lines, comments = [], []
                    continue
                if not keep:
                    continue
                lines.append(line)
                if keyword.startswith("*PARAMETER") and "DUPLICATION" not in keyword:
                    rows = _parameter_rows(keyword, line)
                    if not rows and keyword.startswith("*PARAMETER_EXPRESSION") \
                            and parameters and not line[:10].strip() and line.strip():
                        parameters[-1]["expression"] += line.strip()   # continuation
                    for name, text in rows:
                        expression = keyword.startswith("*PARAMETER_EXPRESSION")
                        parameters.append({
                            "name": name, "value": None,
                            "expression": text if expression else "",
                            "comment": "\n".join(comments), "file": include.path.name})
                        comments = []
            if keep:
                blocks.append((keyword, lines, include))
    return blocks, parameters, notes


def _curves(blocks, params: Mapping[str, float]) -> Dict[object, dict]:
    """``*DEFINE_CURVE`` by lcid (with offset) and by title: x, y, title."""
    curves: Dict[object, dict] = {}
    for keyword, lines, include in blocks:
        if not keyword.startswith("*DEFINE_CURVE") or keyword.startswith(
                ("*DEFINE_CURVE_FUNCTION", "*DEFINE_CURVE_SMOOTH", "*DEFINE_CURVE_TRIM")):
            continue
        data = [l for l in lines if l.strip()]
        title = ""
        if keyword.endswith("_TITLE") and data:
            title, data = data[0].strip(), data[1:]
        if not data:
            continue
        head = _fields(data[0], 10, 6)
        lcid = _number(head[0], params)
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
                xs.append(sfa * (a + offa))
                ys.append(sfo * o + offo)
        curve = {"x": xs, "y": ys, "title": title}
        curves[int(lcid) + include.offsets.function] = curve
        if title:
            curves.setdefault(title.lower(), curve)
    return curves


def _first(blocks, prefix: str) -> Optional[Tuple[str, List[str], ResolvedInclude]]:
    return next((b for b in blocks if b[0].startswith(prefix) and b[1]), None)


def _card(block, params, width: int = 10, count: int = 8) -> List[Optional[float]]:
    lines = [l for l in block[1] if l.strip()]
    if block[0].endswith("_TITLE") or block[0].endswith("_ID"):
        lines = lines[1:]
    return [_number(t, params) for t in _fields(lines[0], width, count)] if lines else []


# ---------------------------------------------------------------- formatting
def _num(value: float) -> str:
    return f"{value:.4g}"


def fact(group: str, label: str, value: str, meaning: str = "", source: str = "",
         number: Optional[float] = None) -> dict:
    return {"group": group, "label": label, "value": value, "meaning": meaning,
            "source": source, "number": number}


def _curve_start(curve: dict) -> Optional[float]:
    """Last time the curve still has its starting value before it changes."""
    xs, ys = curve["x"], curve["y"]
    for i in range(len(ys) - 1):
        if ys[i + 1] != ys[0]:
            return xs[i]
    return None


def _curve_summary(curve: dict, unit: str = "") -> str:
    ys = curve["y"]
    if not ys:
        return ""
    top = max(ys, key=abs)
    text = f"max {_num(top)}{unit}"
    zero_from = next((x for i, x in enumerate(curve["x"])
                      if all(abs(y) < 1e-12 for y in ys[i:])), None)
    if zero_from is not None and any(abs(y) > 0 for y in ys):
        text += f", zero from {_num(zero_from)} ms"
    return text


# ---------------------------------------------------------------- facts
def model_facts(blocks, params, curves) -> List[dict]:
    """Settings any LS-DYNA model has (no dictionary needed)."""
    facts = []
    block = _first(blocks, "*CONTROL_TERMINATION")
    if block:
        end = _card(block, params)[0]
        if end is not None:
            facts.append(fact(CRASH, "Simulated time", f"{_num(end)} ms",
                              "How long the simulation runs.",
                              "*CONTROL_TERMINATION ENDTIM", end))
    for keyword, lines, include in blocks:
        if not keyword.startswith("*LOAD_BODY_") or keyword[-1] not in "XYZ" or not lines:
            continue
        lcid, sf = (_number(t, params) for t in _fields(lines[0], 10, 2))
        curve = curves.get(int(lcid) + include.offsets.function) if lcid else None
        if not curve or not curve["y"]:
            continue
        top = max(curve["y"], key=abs) * (sf if sf is not None else 1.0)
        full = next(x for x, y in zip(curve["x"], curve["y"])
                    if abs(y * (sf or 1.0)) >= abs(top) - 1e-12)
        value = f"{abs(top) / G_MM_MS2:.2f} g along {keyword[-1].lower()}"
        if full > 0:
            value += f", full after {_num(full)} ms"
        facts.append(fact(CRASH, "Gravity", value,
                          "Body load on the whole model (mm/ms² taken as model units).",
                          f"{keyword} curve {int(lcid)}", abs(top) / G_MM_MS2))
    block = _first(blocks, "*DAMPING_GLOBAL")
    if block:
        lcid, valdmp = (_number(t, params) for t in _fields(block[1][0], 10, 2))
        curve = curves.get(int(lcid) + block[2].offsets.function) if lcid else None
        if curve:
            value = _curve_summary(curve)
            if curve["title"]:
                value = f"{curve['title']}: {value}"
            number = max(curve["y"]) if curve["y"] else None
        else:
            value, number = _num(valdmp or 0.0), valdmp
        facts.append(fact(CRASH, "Global mass damping", value,
                          "Damping of the absolute velocity of every node; usually only "
                          "while the occupant settles.", "*DAMPING_GLOBAL", number))
    block = _first(blocks, "*CONTROL_TIMESTEP")
    if block:
        card = _card(block, params)
        tssfac = card[1] if len(card) > 1 and card[1] else 0.9
        dt2ms = card[4] if len(card) > 4 else None
        if dt2ms and dt2ms < 0:
            value = f"on: time step ≥ {_num(tssfac * abs(dt2ms))} ms"
        else:
            value = "off"
        facts.append(fact(RUN, "Mass scaling", value,
                          "Mass added to small elements so the time step stays at "
                          "TSSFAC × |DT2MS| (LS-DYNA manual, *CONTROL_TIMESTEP).",
                          f"*CONTROL_TIMESTEP TSSFAC {_num(tssfac)}, DT2MS "
                          f"{_num(dt2ms) if dt2ms is not None else '-'}",
                          tssfac * abs(dt2ms) if dt2ms and dt2ms < 0 else 0.0))
    outputs = []
    for name in OUTPUT_FILES + ("BINARY_D3PLOT",):
        block = next((b for b in blocks if b[0] == f"*DATABASE_{name}" and b[1]), None)
        card = _card(block, params) if block else []
        if card and card[0]:
            outputs.append(f"{name.replace('BINARY_', '').lower()} {_num(card[0])}")
    if outputs:
        facts.append(fact(RUN, "Output intervals (ms)", ", ".join(outputs),
                          "Time between two saved values in each output file; injury "
                          "filters need 0.1 ms (SAE J211) for nodout.",
                          "*DATABASE_<file> DT"))
    return facts


def hardware_facts(hardware, airbags: Optional[Mapping[int, str]]) -> List[dict]:
    """Limiter levels, pretensioner firing and airbags HIVE already reads."""
    facts = []
    if hardware is not None:
        for limiter in hardware.limiters:
            level, top = limiter.level, limiter.top_level
            if level is None and top is None:
                continue
            value = " → ".join(f"{v:.2f} kN" for v in (level, top) if v is not None
                               ) if level is not None and top is not None and abs(
                top - level) > 0.05 else f"{(level if level is not None else top):.2f} kN"
            facts.append(fact(BELT, f"Load limiter level: {limiter.label}", value,
                              "Force at which the belt starts paying out (first knee of "
                              "the loading curve), then its highest level.",
                              f"{limiter.kind} {limiter.element} loading curve",
                              level if level is not None else top))
        if hardware.firing_time is not None:
            facts.append(fact(BELT, "Pretensioner fires at", f"{_num(hardware.firing_time)} ms",
                              "Earliest time sensor of a pretensioner plus its delay.",
                              "*ELEMENT_SEATBELT_PRETENSIONER / _SENSOR",
                              hardware.firing_time))
    if airbags is not None:
        names = [name for _aid, name in sorted(airbags.items())]
        facts.append(fact(AIRBAGS, "Airbags in the model",
                          ", ".join(names) if names else "none",
                          "Control-volume airbags (*AIRBAG_...) found in the keywords.",
                          "*AIRBAG_..._ID", float(len(names))))
    return facts


def cockpit_facts(settings: Optional[Mapping[str, object]], params: Mapping[str, float],
                  curves) -> List[dict]:
    """``*PARAMETER`` settings explained by the cockpit dictionary."""
    if not settings:
        return []
    facts = []
    start = settings.get("crash_start")
    needs = str((start or {}).get("only_if_nonzero", "")).upper() if isinstance(
        start, Mapping) else ""
    if isinstance(start, Mapping) and not (needs and params.get(needs) == 0):
        selector = params.get(str(start.get("selector", "")).upper())
        titles = start.get("curves", {})
        title = titles.get(str(int(selector)) if selector is not None else "0")
        curve = curves.get(str(title).lower()) if title else None
        begin = _curve_start(curve) if curve else None
        if begin is not None:
            facts.append(fact(CRASH, CRASH_START, f"{_num(begin)} ms",
                              str(start.get("meaning", "")), f"curve '{title}'", begin))
    for item in settings.get("items", []):
        names = item.get("parameters") or [item.get("parameter")]
        values = [params.get(str(n).upper()) for n in names]
        if all(v is None for v in values):
            continue
        units = [u.strip().strip("-") for u in str(item.get("unit", "")).split(" / ")]
        if len(units) != len(values):
            units = [""] * (len(values) - 1) + [" / ".join(u for u in units if u)]
        text = " / ".join(("-" if v is None else _num(v)) + (f" {u}" if u else "")
                          for v, u in zip(values, units))
        facts.append(fact(item.get("group", CRASH), item["label"],
                          text, item.get("meaning", ""),
                          "*PARAMETER " + ", ".join(names),
                          values[0] if len(values) == 1 else None))
    return facts


def crash_start(settings: Mapping[str, object]) -> Optional[float]:
    """Output time (ms) at which the crash pulse starts; None when not known."""
    return next((f.get("number") for f in settings.get("facts", [])
                 if f.get("label") == CRASH_START), None)


def _mark_after_end(facts: List[dict]) -> None:
    """Times later than the end of the run never happen in it: say so."""
    end = next((f["number"] for f in facts if f["label"] == "Simulated time"), None)
    if end is None:
        return
    for f in facts:
        if (f["label"] != "Simulated time" and f["value"].endswith(" ms")
                and isinstance(f.get("number"), (int, float)) and f["number"] > end):
            f["value"] += " (after the end: not reached)"


def read_run_settings(files: Sequence[ResolvedInclude],
                      cockpit: Optional[Mapping[str, object]] = None,
                      hardware=None, airbags: Optional[Mapping[int, str]] = None) -> dict:
    """All settings of one run (see the module docstring)."""
    blocks, parameters, notes = scan(files)
    params = read_parameters([(k, l) for k, l, _ in blocks])
    for row in parameters:
        value = params.get(row["name"])
        if value is None and row["expression"]:
            value = _evaluate(row["expression"], params)
        row["value"] = value
    curves = _curves(blocks, params)
    title_block = _first(blocks, "*TITLE")
    settings = (cockpit or {}).get("run_settings") if cockpit else None
    facts = (cockpit_facts(settings, params, curves) + model_facts(blocks, params, curves)
             + hardware_facts(hardware, airbags))
    _mark_after_end(facts)
    order = {g: i for i, g in enumerate(GROUPS)}
    facts.sort(key=lambda f: order.get(f["group"], len(GROUPS)))
    return {
        "title": title_block[1][0].strip() if title_block else "",
        "main_file": files[0].path.name if files else "",
        "notes": notes,
        "facts": facts,
        "parameters": parameters,
        "explained_by": (cockpit or {}).get("model", "") if settings else "",
    }


def write_run_settings(settings: dict, output_dir: Path) -> Path:
    path = Path(output_dir) / RUN_SETTINGS_JSON
    path.write_text(json.dumps(settings, indent=1), encoding="utf-8")
    return path


def load_run_settings(output_dir) -> Optional[dict]:
    path = Path(output_dir or ".") / RUN_SETTINGS_JSON
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def differing(settings: Iterable[Optional[dict]]) -> List[str]:
    """Labels of the facts whose value is not the same in every run."""
    runs = [{f["label"]: f["value"] for f in (s or {}).get("facts", [])
             if not f.get("always_differs")} for s in settings]
    labels = []
    for run in runs:
        labels += [label for label in run if label not in labels]
    return [label for label in labels if len({run.get(label) for run in runs}) > 1]


def summary(settings: Optional[dict], cockpit: Optional[Mapping[str, object]] = None
            ) -> List[dict]:
    """The few facts that say what a run is: ``[{"label", "value", "group"}]``.

    The short labels come from ``CODE_SUMMARY`` and from the cockpit dictionary
    items marked ``"summary"`` (matched by their long label, so stored settings of
    older analyses work too). An item's ``"values"`` names a coded value."""
    items = {}
    for item in ((cockpit or {}).get("run_settings") or {}).get("items", []):
        if item.get("summary"):
            items[item["label"]] = item
    out = []
    for f in (settings or {}).get("facts", []):
        item = items.get(f["label"])
        short = item["summary"] if item else CODE_SUMMARY.get(f["label"])
        if not short:
            continue
        value = f["value"]
        named = (item or {}).get("values") or {}
        if named and isinstance(f.get("number"), (int, float)):
            value = named.get(_num(f["number"]), value)
        out.append({"label": short, "value": value, "group": f["group"]})
    return out


def copied_keys(main: Path, env_dir: Path) -> List[Path]:
    """The run's copied main key and environment keys, without the huge ones."""
    files = [main] + sorted(p for p in Path(env_dir).glob("*") if p.is_file())
    return [p for p in files if p.is_file() and p.stat().st_size <= QUICK_MAX_BYTES]


def quick_settings(main: Path, env_dir: Path,
                   cockpit: Optional[Mapping[str, object]] = None) -> Optional[dict]:
    """Settings read from the copied keys only (no model, no binout), for runs
    analysed before HIVE stored them. Cached per set of files and their times."""
    files = copied_keys(Path(main), Path(env_dir))
    if not files:
        return None
    stamp = tuple((str(p), p.stat().st_mtime) for p in files)
    return _quick(stamp, json.dumps(cockpit or {}, sort_keys=True))


@lru_cache(maxsize=256)
def _quick(stamp: Tuple[Tuple[str, float], ...], cockpit_json: str) -> Optional[dict]:
    from restraint_system_analysis.airbag import read_airbags
    from restraint_system_analysis.context import IdOffsets

    files = [ResolvedInclude(Path(path), IdOffsets(), 0) for path, _ in stamp]
    try:
        return read_run_settings(files, json.loads(cockpit_json) or None, None,
                                 read_airbags(files))
    except (OSError, ValueError):
        return None
