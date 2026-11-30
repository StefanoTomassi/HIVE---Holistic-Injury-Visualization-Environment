"""Is the output written often enough for the filters the criteria use?

A CFC filter only works when the signal is sampled often enough. SAE J211-1
(sec. 9.2) asks for at least ten samples per hertz of channel class. So a
CFC 1000 signal (HIC, pelvis acceleration) needs a sample every 0.1 ms or less.
A run that writes ``nodout`` every 1 ms gives HIC values that are far too low,
because the filter smears the short head-impact peak.

The check reads how often the run wrote ``nodout`` and ``secforc``. It then
marks each criterion whose filter needs denser samples as *not valid*. The
values stay in the results files: the restraint page shows them as not valid,
and the compare page marks them as not comparable.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from restraint_system_analysis.hbm_criteria import HEAD, LOWER, NECK
from restraint_system_analysis.reference_values import (
    HIC_RISK_LOGNORMAL,
    SAMPLES_PER_CFC_HZ,
)

#: Key in the status JSON: {"nodout": ms or None, "secforc": ms or None}.
STATUS_KEY = "sample_periods_ms"
NODOUT, SECFORC = "nodout", "secforc"
#: Keyword card that sets the output interval of each binout output.
OUTPUT_CARD = {NODOUT: "*DATABASE_NODOUT", SECFORC: "*DATABASE_SECFORC"}
_OUTPUT_CARD = OUTPUT_CARD

#: LS-DYNA writes at the first time step after each output interval, so the
#: measured interval is a little longer than DT (0.1001 ms for DT = 0.1). This
#: rounding margin is numerical, not part of the J211 rule.
ROUNDING_TOLERANCE = 0.02

_NECK_LOAD_KEYS = ("Nij", "Nij_NTE", "Nij_NTF", "Nij_NCE", "Nij_NCF", "neck_tension_max",
                   "neck_compression_max", "neck_flexion_moment_max",
                   "neck_extension_moment_max")


def max_period_ms(cfc: int) -> float:
    """Longest sample period (ms) for a CFC ``cfc`` signal (SAE J211-1 sec. 9.2)."""
    return 1000.0 / (SAMPLES_PER_CFC_HZ * cfc)


@dataclass(frozen=True)
class Check:
    name: str      # shown to people
    region: str
    keys: Tuple[str, ...]
    output: str    # NODOUT or SECFORC
    cfc: int
    signal: str    # what is filtered, in plain words
    #: None: always; True / False: only when Nij was measured / calculated
    nij_measured: Optional[bool] = None


CHECKS = (
    Check("HIC15 and head acceleration", HEAD,
          ("HIC15", "head_peak_resultant_acceleration")
          + tuple(f"HIC15_risk_{level}" for level in HIC_RISK_LOGNORMAL),
          NODOUT, 1000, "head acceleration"),
    Check("NIC", NECK, ("NIC_max", "NIC_risk"), NODOUT, 180, "head acceleration"),
    Check("Pelvis acceleration", LOWER, ("pelvis_peak_resultant_acceleration",),
          NODOUT, 1000, "pelvis acceleration"),
    Check("Nij, calculated from head motion", NECK, ("Nij_calculated",),
          NODOUT, 600, "head motion"),
    Check("Nij, calculated from head motion", NECK, _NECK_LOAD_KEYS,
          NODOUT, 600, "head motion", nij_measured=False),
    Check("Nij and neck loads (load cell)", NECK, _NECK_LOAD_KEYS,
          SECFORC, 600, "neck section force", nij_measured=True),
    Check("Femur and lumbar forces", LOWER,
          ("femur_left_peak_force", "femur_right_peak_force", "lumbar_peak_force"),
          SECFORC, 600, "section force"),
)


# --- reading -------------------------------------------------------------------------
def _period(time: np.ndarray) -> Optional[float]:
    time = np.asarray(time, dtype=float).reshape(-1)
    if time.size < 3:
        return None
    return float(np.median(np.diff(time)))


def read_sample_periods(region_csvs: Mapping[str, str]) -> Dict[str, Optional[float]]:
    """Median output interval (ms) of nodout and secforc, from the time vectors
    of the channels Dynasaur read (region CSVs: LOADS first, else HEAD)."""
    from restraint_system_analysis.hbm import csv_series
    from restraint_system_analysis.hbm_criteria import LOADS

    periods: Dict[str, Optional[float]] = {NODOUT: None, SECFORC: None}
    loads = csv_series((region_csvs or {}).get(LOADS))
    for name, (time, _value) in loads.items():
        output = NODOUT if name.startswith("n") else SECFORC if name.startswith("s") else None
        if output and periods[output] is None:
            periods[output] = _period(time)
    if periods[NODOUT] is None:
        head = csv_series((region_csvs or {}).get(HEAD))
        for time, _value in head.values():
            periods[NODOUT] = _period(time)
            break
    return periods


# --- checking ------------------------------------------------------------------------
@dataclass(frozen=True)
class Problem:
    check: Check
    period_ms: float

    @property
    def limit_ms(self) -> float:
        return max_period_ms(self.check.cfc)

    @property
    def reason(self) -> str:
        c = self.check
        return (f"Not valid: the run wrote {c.output} every {self.period_ms:.3g} ms. "
                f"The {c.signal} is filtered with CFC {c.cfc}, which needs a sample every "
                f"{self.limit_ms:.2g} ms or less (SAE J211-1 sec. 9.2). Set DT "
                f"<= {self.limit_ms:.2g} in {_OUTPUT_CARD[c.output]} and run it again.")

    @property
    def short(self) -> str:
        return (f"{self.check.output} saved every {self.period_ms:.3g} ms; "
                f"CFC {self.check.cfc} needs {self.limit_ms:.2g} ms or less")


def problems(status: dict) -> List[Problem]:
    """Checks failed by this run (empty when the periods are unknown)."""
    periods = status.get(STATUS_KEY) or {}
    values = dict(status.get("criteria", {}))
    values.update(status.get("derived", {}))
    measured = values.get("Nij_method_measured")
    found: List[Problem] = []
    for check in CHECKS:
        period = periods.get(check.output)
        if period is None or period <= max_period_ms(check.cfc) * (1 + ROUNDING_TOLERANCE):
            continue
        if check.nij_measured is not None and (
                measured is None or bool(measured) != check.nij_measured):
            continue
        if any(_has(values, key) for key in check.keys):
            found.append(Problem(check, period))
    return found


def _has(values: Dict[str, float], key: str) -> bool:
    return any(name == key or name.endswith(f"_{key}") for name in values)


def invalid_keys(status: dict, short: bool = False) -> Dict[str, str]:
    """``{value key: reason}`` for every stored value that is not valid."""
    values = dict(status.get("criteria", {}))
    values.update(status.get("derived", {}))
    out: Dict[str, str] = {}
    for problem in problems(status):
        for name in values:
            if any(name == key or name.endswith(f"_{key}") for key in problem.check.keys):
                out.setdefault(name, problem.short if short else problem.reason)
    return out


def drop_invalid(values: Dict[str, float], status: dict) -> Dict[str, float]:
    bad = invalid_keys(status)
    return {k: v for k, v in values.items() if k not in bad}


def status_rows(status: dict, region: Optional[str] = None) -> List[dict]:
    """Rows like the 'not evaluated' statuses (region, name, missing_reason)."""
    rows, seen = [], set()
    for problem in problems(status):
        check = problem.check
        if (region is None or check.region == region) and check.name not in seen:
            seen.add(check.name)
            rows.append({"region": check.region, "name": check.name, "available": False,
                         "missing_reason": problem.reason})
    return rows


# --- stored results ------------------------------------------------------------------
def ensure_checked(status_json: Path) -> None:
    """Add the sample periods to results stored before this check existed.

    The periods come from the stored Dynasaur CSVs and are then saved in the
    status JSON (HIVE's own output file)."""
    status_json = Path(status_json)
    try:
        status = json.loads(status_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if STATUS_KEY in status:
        return
    from restraint_system_analysis.hbm_criteria import REGIONS

    folder = status_json.parent
    csvs = {region: str(folder / f"restraint_hbm_{region.lower()}.csv") for region in REGIONS
            if (folder / f"restraint_hbm_{region.lower()}.csv").is_file()}
    if not csvs:
        return
    status[STATUS_KEY] = read_sample_periods(csvs)
    try:
        status_json.write_text(json.dumps(status, indent=2), encoding="utf-8")
    except OSError:
        pass


__all__ = ["CHECKS", "OUTPUT_CARD", "STATUS_KEY", "Check", "Problem", "drop_invalid", "ensure_checked",
           "invalid_keys", "max_period_ms", "problems", "read_sample_periods",
           "status_rows"]
