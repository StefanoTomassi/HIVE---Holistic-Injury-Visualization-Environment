"""Read run metadata from an LS-DYNA ``d3hsp`` and keep the project's run records.

Writes ``simulation_meta.json`` (same keys as the VIVA+ validation catalog
cases) next to the outputs and appends to the study's ``validation_history.csv``.
"""

import csv
import datetime as _dt
import getpass
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Union

from core.project.layout import SimulationFolder, StudyLayout

PathLike = Union[str, Path]
SCHEMA_VERSION = 1
HISTORY_COLUMNS = ["Version", "Date", "Simulation", "Performed by", "LS-Dyna",
                   "lsdyna_version"]

_BOX_FIELDS = {
    "lsdyna_version": r"\|\s*Version\s*:\s*(.+?)\s*\|",
    "lsdyna_revision": r"\|\s*Revision\s*:\s*(.+?)\s*\|",
    "platform": r"\|\s*Platform\s*:\s*(.+?)\s*\|",
    "os_level": r"\|\s*OS Level\s*:\s*(.+?)\s*\|",
    "compiler": r"\|\s*Compiler\s*:\s*(.+?)\s*\|",
    "precision": r"\|\s*Precision\s*:\s*(.+?)\s*\|",
}
_TIME_FORMATS = ("%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S")


def _iso(text: str) -> Optional[str]:
    for fmt in _TIME_FORMATS:
        try:
            return _dt.datetime.strptime(text.strip(), fmt).isoformat()
        except ValueError:
            continue
    return None


def _head_and_tail(path: Path, head_lines: int = 400, tail_bytes: int = 64 * 1024):
    with path.open("r", encoding="latin-1", errors="replace") as handle:
        head = [next(handle, "") for _ in range(head_lines)]
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - tail_bytes))
        tail = handle.read().decode("latin-1", errors="replace")
    return "".join(head), tail


def read_d3hsp(path: PathLike) -> Dict[str, Any]:
    """Solver, platform, CPU count, start/end time and termination of one run."""
    path = Path(path)
    head, tail = _head_and_tail(path)
    meta: Dict[str, Any] = {"source": path.name}
    for key, pattern in _BOX_FIELDS.items():
        match = re.search(pattern, head)
        if match:
            meta[key] = match.group(1).strip()
    title = re.search(r"^\s*\*TITLE\s*\n\s*(\S.*)$", head, re.MULTILINE)
    if title:
        meta["title"] = title.group(1).strip()
    for key, label in (("start_time", "Start time"), ("end_time", "End time")):
        match = re.search(label + r"\s+(\d\d/\d\d/\d{4}\s+\d\d:\d\d:\d\d)", tail)
        if match:
            meta[key] = _iso(match.group(1))
    elapsed = re.search(r"Elapsed time\s+(\d+)\s+seconds", tail)
    if elapsed:
        meta["elapsed_seconds"] = int(elapsed.group(1))
    cpus = re.search(r"using\s+(\d+)\s+(?:MPP procs|threads|processors)", tail)
    if cpus:
        meta["n_cpu"] = int(cpus.group(1))
    squeezed = re.sub(r"(?<=\w) (?=\w)", "", tail)  # "N o r m a l" -> "Normal"
    if re.search(r"Normal\s+termination", squeezed, re.IGNORECASE):
        meta["termination"] = "normal"
    elif re.search(r"Error\s+termination", squeezed, re.IGNORECASE):
        meta["termination"] = "error"
    else:
        meta["termination"] = "unknown (still running or killed)"
    return meta


def record_run(study: StudyLayout, sim: SimulationFolder,
               d3hsp: Optional[PathLike] = None, performed_by: Optional[str] = None,
               model_version: str = "") -> Dict[str, Any]:
    """Write ``simulation_meta.json`` of one analysis and log it in the study.

    The file goes next to the outputs (``<simulation>/data/processed``); one row
    per analysed simulation and date is appended to the study's
    ``data/validation_history.csv``.
    """
    date = _dt.date.today().isoformat()
    source = sim.source_dir
    d3hsp = Path(d3hsp) if d3hsp else (source / "d3hsp" if source else None)
    run_meta: Dict[str, Any] = (read_d3hsp(d3hsp) if d3hsp is not None and d3hsp.is_file()
                                else {"source": None, "termination": "unknown (no d3hsp)"})
    if run_meta.get("source"):
        run_meta["source"] = str(d3hsp)
    if model_version:
        run_meta["model_version"] = model_version

    meta = {
        "schema_version": SCHEMA_VERSION,
        "date": date,
        "name": performed_by or getpass.getuser(),
        "runs": {sim.name: run_meta},
    }
    sim.processed.mkdir(parents=True, exist_ok=True)
    (sim.processed / "simulation_meta.json").write_text(json.dumps(meta, indent=4),
                                                        encoding="utf-8")
    _append_history(study, {
        "Version": model_version,
        "Date": date,
        "Simulation": sim.name,
        "Performed by": meta["name"],
        "LS-Dyna": run_meta.get("lsdyna_revision", ""),
        "lsdyna_version": run_meta.get("lsdyna_version", ""),
    })
    return run_meta


def _append_history(study: StudyLayout, row: Dict[str, str]) -> None:
    path = study.validation_history
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.is_file() and path.stat().st_size > 0
    if exists:
        with path.open("r", encoding="utf-8", newline="") as handle:
            if any(r.get("Date") == row["Date"] and r.get("Simulation") == row["Simulation"]
                   for r in csv.DictReader(handle)):
                return
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=HISTORY_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow(row)
