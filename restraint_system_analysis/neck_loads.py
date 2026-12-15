"""Upper-neck loads and Nij, measured (load cell) and calculated (head inverse dynamics).

Two ways to get the force and moment the head puts on the neck at the
occipital condyles (OC):

* **measured**: the cross sections 9200105 (neck muscle beams) and 9200106
  (all other neck parts) of ``runs/common/hbm_sections.k`` cut the neck on one
  plane; their ``secforc`` output (global axes, moment about each section's
  centroid) is summed and the moment moved to the OC point.
* **calculated**: Newton-Euler for the head as one rigid body,
  ``F_neck = m (a_CoG - g)`` and
  ``M_neck = I alpha + omega x (I omega) - (r_OC - r_CoG) x F_neck``.
  The head mass, centre of mass and inertia are summed from the VIVA+ head
  parts listed in d3hsp ("m a s s   p r o p e r t i e s"), so no literature
  value is needed. It ignores any contact on the head (airbag, chin on chest),
  so it is indicative only.

Both are expressed in the head's anatomical frame: x forward, y left, z up at
t = 0 (the model's global frame is x rearward, y right, z up, and the head is
assumed level at t = 0), rotated with the triad OC_L, OC_R, head CoG.
Signs follow SAE J211 load-cell use in FMVSS 208: tension and flexion positive.

Nij (FMVSS 208 S6.6(a), 49 CFR 571.208): ``Fz/Fzc + My/Myc`` with the critical
values of the 50th percentile male in ``reference_values.NIJ_CRITICAL``; forces
and moments are filtered with CFC 600 (SAE J211-1) before Nij is formed.

Units: model mm, ms, kg -> forces kN, moments kN*mm (= N*m).

Data: the nodout and secforc channels are read by Dynasaur (region ``LOADS``,
see :func:`build_load_requests`); this module only computes with them. The
head mass properties come from d3hsp, which Dynasaur does not read.
"""

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from restraint_system_analysis.reference_values import NIJ_CRITICAL

NECK = "NECK"
LOWER = "LOWER"
NECK_LOADS_CSV = "restraint_neck_loads.csv"
G_MM_MS2 = 9.80665e-3  # standard gravity in mm/ms^2
MEASURED, CALCULATED = "measured", "calculated"
#: Load-cell section IDs as written in the keyword file that defines them
#: (hbm_sections.k of the TestModel runs). Results are keyed by these IDs.
#: Inside an *INCLUDE_TRANSFORM file LS-DYNA adds the include's ID offset to
#: such IDs too (the VIVA+ contact written as 300000 is 10300000 in d3hsp), so
#: the ID LS-DYNA used is looked up in d3hsp / secforc (:func:`section_ids`).
NECK_SECTIONS = (9200105, 9200106)
LUMBAR_SECTION = 9200102
FEMUR_SECTIONS = {"femur_left": 9200103, "femur_right": 9200104}
ALL_SECTIONS = tuple(NECK_SECTIONS) + (LUMBAR_SECTION,) + tuple(FEMUR_SECTIONS.values())
#: Global -> anatomical axes at t = 0 (rows: forward, left, up).
ANATOMICAL_AT_START = np.array([[-1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]])


# --- small numerical helpers ---------------------------------------------------
def cfc_filter(values: np.ndarray, dt_ms: float, cfc: int = 600) -> np.ndarray:
    """SAE J211-1 phaseless 4-pole Butterworth (CFC) filter along axis 0.

    Same coefficients as Dynasaur's ``calc/cfc.py``; the start is padded with
    the point-mirrored first 10 ms, as SAE J211-1 Appendix C recommends."""
    values = np.asarray(values, dtype=float)
    if values.shape[0] < 4 or not dt_ms > 0:
        return values
    t = dt_ms * 1e-3
    wd = 2.0 * math.pi * cfc * 2.0775
    wa = math.tan(wd * t / 2.0)
    den = 1.0 + math.sqrt(2.0) * wa + wa * wa
    a0 = wa * wa / den
    a1, a2 = 2.0 * a0, a0
    b1 = -2.0 * (wa * wa - 1.0) / den
    b2 = (-1.0 + math.sqrt(2.0) * wa - wa * wa) / den
    pad = max(1, min(values.shape[0] - 1, int(round(10.0 / dt_ms))))

    def run(x: np.ndarray) -> np.ndarray:
        y = np.empty_like(x)
        y[:2] = x[:2]
        for i in range(2, x.shape[0]):
            y[i] = a0 * x[i] + a1 * x[i - 1] + a2 * x[i - 2] + b1 * y[i - 1] + b2 * y[i - 2]
        return y

    start = 2.0 * values[0] - values[1:pad + 1][::-1]
    end = 2.0 * values[-1] - values[-pad - 1:-1][::-1]
    padded = np.concatenate([start, values, end])
    forward = run(padded)
    both = run(forward[::-1])[::-1]
    return both[pad:pad + values.shape[0]]


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def head_frames(oc_left: np.ndarray, oc_right: np.ndarray, cog: np.ndarray) -> np.ndarray:
    """Anatomical head axes per time step, shape (n, 3, 3), rows forward/left/up.

    The triad of the three nodes is followed from t = 0, and the axes start as
    ``ANATOMICAL_AT_START`` (head level at t = 0)."""
    lateral = _unit(oc_left - oc_right)
    mid = 0.5 * (oc_left + oc_right)
    towards_cog = cog - mid
    second = _unit(towards_cog - np.sum(towards_cog * lateral, axis=1, keepdims=True) * lateral)
    third = np.cross(lateral, second)
    triad = np.stack([lateral, second, third], axis=1)  # rows: triad axes in global
    rotation = np.einsum("nji,jk->nik", triad, triad[0])  # global rotation since t = 0
    return np.einsum("ij,nkj->nik", ANATOMICAL_AT_START, rotation)


def angular_velocity(frames: np.ndarray, time_ms: np.ndarray) -> np.ndarray:
    """Global angular velocity [rad/ms] from the rotating frames (skew of R' R^T)."""
    rot = np.transpose(frames, (0, 2, 1))  # columns = axes in global -> body to global
    rate = np.gradient(rot, time_ms, axis=0)
    skew = np.einsum("nij,nkj->nik", rate, rot)
    return np.stack([skew[:, 2, 1] - skew[:, 1, 2], skew[:, 0, 2] - skew[:, 2, 0],
                     skew[:, 1, 0] - skew[:, 0, 1]], axis=1) / 2.0


def fit_sensor_rotation(omega_frame: np.ndarray, omega_sensor: np.ndarray
                        ) -> Tuple[np.ndarray, float]:
    """Constant rotation Q with ``omega_frame ~ Q omega_sensor`` (Kabsch / Wahba).

    Both are angular velocities in body-fixed axes: of the head frame built from
    nodes, and of the VIVA+ local head sensor. Returns Q and the relative RMS
    residual (0 = perfect fit)."""
    weight = np.linalg.norm(omega_frame, axis=1)
    keep = weight > 0.25 * weight.max() if weight.max() > 0 else weight >= 0
    a, b = omega_frame[keep], omega_sensor[keep]
    u, _s, vt = np.linalg.svd(b.T @ a)
    d = np.sign(np.linalg.det(vt.T @ u.T))
    q = vt.T @ np.diag([1.0, 1.0, d]) @ u.T
    residual = np.linalg.norm(a - b @ q.T) / max(np.linalg.norm(a), 1e-12)
    return q, float(residual)


# --- head mass properties from d3hsp ------------------------------------------
@dataclass
class MassProperties:
    mass: float  # kg
    centre: np.ndarray  # mm, global at t = 0
    inertia: np.ndarray  # kg*mm^2 about the centre, global axes at t = 0
    parts_found: int = 0


_BLOCK = re.compile(r"m a s s\s+p r o p e r t i e s\s+o f\s+(?:p a r t|rigid body material)"
                    r"\s*#\s*(\d+)(.*?)\*{10}", re.S)
_NUMBER = r"([-+]?\d*\.?\d+(?:[EeDd][-+]?\d+)?)"


def read_part_mass_properties(d3hsp: Path, part_ids: Sequence[int]) -> Dict[int, MassProperties]:
    """Mass, centre and inertia tensor of the given parts, as printed in d3hsp."""
    wanted = set(int(p) for p in part_ids)
    text = Path(d3hsp).read_text(encoding="latin-1", errors="replace")
    found: Dict[int, MassProperties] = {}
    for match in _BLOCK.finditer(text):
        pid = int(match.group(1))
        if pid not in wanted or pid in found:
            continue
        body = match.group(2)
        mass = re.search(r"mass of (?:part|rigid body)\s*=\s*" + _NUMBER, body)
        centre = [re.search(c + r"-coordinate of mass center\s*=\s*" + _NUMBER, body)
                  for c in "xyz"]
        rows = re.findall(r"row\d=\s*" + r"\s*".join([_NUMBER] * 3), body)[:3]
        if mass is None or None in centre or len(rows) < 3:
            continue
        found[pid] = MassProperties(
            float(mass.group(1)), np.array([float(c.group(1)) for c in centre]),
            np.array([[float(v) for v in row] for row in rows]))
    return found


def combine(parts: Sequence[MassProperties]) -> Optional[MassProperties]:
    """One body from several parts (parallel-axis theorem)."""
    if not parts:
        return None
    mass = sum(p.mass for p in parts)
    centre = sum(p.mass * p.centre for p in parts) / mass
    inertia = np.zeros((3, 3))
    for p in parts:
        d = p.centre - centre
        inertia += p.inertia + p.mass * (d.dot(d) * np.eye(3) - np.outer(d, d))
    return MassProperties(mass, centre, inertia, len(parts))


# --- loads ---------------------------------------------------------------------
@dataclass
class NeckLoads:
    """Upper-neck loads in the head frame (head on neck), CFC 600."""

    method: str
    time: np.ndarray  # ms
    fx: np.ndarray  # shear, kN (positive: head pushes neck forward)
    fz: np.ndarray  # axial, kN (positive: tension)
    my: np.ndarray  # N*m (positive: flexion)
    notes: List[str] = field(default_factory=list)


def to_neck_load(time: np.ndarray, force: np.ndarray, moment: np.ndarray,
                 frames: np.ndarray, method: str, notes: List[str],
                 filtered: bool = True) -> NeckLoads:
    """Force/moment ON THE HEAD from the neck (global) -> load of the head on the neck.

    The head's load on the neck is the opposite of the neck's on the head.
    Tension: the head pulls the neck up (+z). Flexion: the head bends the neck
    forward, a rotation about +y (left) that turns forward (+x) towards -z.
    A head at rest with its CoG in front of OC gives compression and flexion."""
    local_f = -np.einsum("nij,nj->ni", frames, force)
    local_m = -np.einsum("nij,nj->ni", frames, moment)
    dt = float(np.median(np.diff(time))) if time.size > 1 else 0.0
    fx, fz, my = local_f[:, 0], local_f[:, 2], local_m[:, 1]
    if filtered:
        fx, fz, my = (cfc_filter(v, dt) for v in (fx, fz, my))
    return NeckLoads(method, time, fx, fz, my, notes)


def inverse_dynamics(time: np.ndarray, oc_left: np.ndarray, oc_right: np.ndarray,
                     cog_node: np.ndarray, cog_accel: np.ndarray, head: MassProperties,
                     gravity: bool, sensor_omega: Optional[np.ndarray] = None,
                     sensor_alpha: Optional[np.ndarray] = None) -> NeckLoads:
    """Neck loads from the head's motion (Newton-Euler).

    With the VIVA+ local head sensor (angular velocity/acceleration in a frame
    that moves with the head), its axes are aligned to the node frame by a
    best-fit constant rotation and its clean signals are used; otherwise the
    rotation rate comes from differentiating the node frame (noisier)."""
    frames = head_frames(oc_left, oc_right, cog_node)
    rot = np.einsum("nji,jk->nik", frames, ANATOMICAL_AT_START)  # rotation since t = 0
    dt = float(np.median(np.diff(time)))
    omega = cfc_filter(angular_velocity(frames, time), dt)
    notes: List[str] = []
    if sensor_omega is not None and sensor_alpha is not None:
        omega_body = np.einsum("nij,nj->ni", frames, omega)
        q, residual = fit_sensor_rotation(omega_body, sensor_omega)
        to_global = np.einsum("nji,jk->nik", frames, q)  # sensor axes -> global
        omega = cfc_filter(np.einsum("nij,nj->ni", to_global, sensor_omega), dt)
        alpha = cfc_filter(np.einsum("nij,nj->ni", to_global, sensor_alpha), dt)
        notes.append(f"head rotation from the local head sensor node "
                     f"(axis fit residual {100 * residual:.0f} %)")
    else:
        alpha = np.gradient(omega, time, axis=0)
        notes.append("head rotation from the OC/CoG node triad (no local head sensor)")
    inertia = np.einsum("nij,jk,nlk->nil", rot, head.inertia, rot)
    oc = 0.5 * (oc_left + oc_right)
    oc0 = oc[0]
    centre = oc + np.einsum("nij,j->ni", rot, head.centre - oc0)
    g = np.array([0.0, 0.0, -G_MM_MS2]) if gravity else np.zeros(3)
    accel = cfc_filter(cog_accel, dt)
    force = head.mass * (accel - g)  # kN, neck on head
    i_omega = np.einsum("nij,nj->ni", inertia, omega)
    euler = np.einsum("nij,nj->ni", inertia, alpha) + np.cross(omega, i_omega)
    moment = euler - np.cross(oc - centre, force)  # kN*mm = N*m, neck on head at OC
    notes = [f"head mass {head.mass:.2f} kg from {head.parts_found} head parts (d3hsp)",
             "ignores contact on the head (airbag, chin on chest)"] + notes
    if not gravity:
        notes.append("no *LOAD_BODY found: gravity not included")
    # inputs are already CFC 600 filtered
    return to_neck_load(time, force, moment, frames, CALCULATED, notes, filtered=False)


def measured_loads(time: np.ndarray, forces: np.ndarray, moments: np.ndarray,
                   centroids: np.ndarray, oc: np.ndarray, frames: np.ndarray,
                   sign: float = 1.0) -> NeckLoads:
    """Sum of the neck sections, moment moved to OC. Arrays: (n, sections, 3).

    ``sign`` converts LS-DYNA's section force to "neck on head"."""
    force = forces.sum(axis=1)
    moment = (moments + np.cross(centroids - oc[:, None, :], forces)).sum(axis=1)
    return to_neck_load(time, sign * force, sign * moment, frames, MEASURED,
                        ["upper-neck load cell (sections 9200105 + 9200106)"])


# --- Nij -----------------------------------------------------------------------
def nij(loads: NeckLoads) -> Dict[str, float]:
    """The four Nij combinations (max over time) and the overall maximum."""
    fz_n = loads.fz * 1000.0  # kN -> N
    my = loads.my
    tension, compression = fz_n >= 0, fz_n < 0
    flexion, extension = my >= 0, my < 0
    crit = NIJ_CRITICAL
    value = (np.abs(fz_n) / np.where(tension, crit["Fz_tension"].value, crit["Fz_compression"].value)
             + np.abs(my) / np.where(flexion, crit["My_flexion"].value, crit["My_extension"].value))
    result = {}
    for name, mask in (("NTE", tension & extension), ("NTF", tension & flexion),
                       ("NCE", compression & extension), ("NCF", compression & flexion)):
        result[name] = float(value[mask].max()) if mask.any() else 0.0
    result["Nij"] = max(result.values())
    result["Fz_tension_max"] = float(max(fz_n.max(), 0.0)) / 1000.0
    result["Fz_compression_max"] = float(max(-fz_n.min(), 0.0)) / 1000.0
    result["My_flexion_max"] = float(max(my.max(), 0.0))
    result["My_extension_max"] = float(max(-my.min(), 0.0))
    return result


# --- reading the run ------------------------------------------------------------
#: Region of the raw load-cell and head-node channels (one Dynasaur CSV).
LOADS = "LOADS"
NODE_CHANNELS = ("x_coordinate", "y_coordinate", "z_coordinate",
                 "x_acceleration", "y_acceleration", "z_acceleration",
                 "rx_velocity", "ry_velocity", "rz_velocity",
                 "rx_acceleration", "ry_acceleration", "rz_acceleration")
SECTION_CHANNELS = ("x_force", "y_force", "z_force", "x_moment", "y_moment", "z_moment",
                    "x_centroid", "y_centroid", "z_centroid")
#: Kinds of node data and their nodout channels.
NODE_KINDS = {
    "position": ("x_coordinate", "y_coordinate", "z_coordinate"),
    "acceleration": ("x_acceleration", "y_acceleration", "z_acceleration"),
    "angular_velocity": ("rx_velocity", "ry_velocity", "rz_velocity"),
    "angular_acceleration": ("rx_acceleration", "ry_acceleration", "rz_acceleration"),
}
#: What each neck node is used for (only these channels are requested).
NODE_ROLE_KINDS = {
    "oc_left": ("position",), "oc_right": ("position",),
    "head_cog": ("position", "acceleration"),
    "head_sensor_local": ("angular_velocity", "angular_acceleration"),
}
#: Section kinds: the neck needs force, moment and centroid; the femur and
#: lumbar load cells only the force.
SECTION_KINDS = {"force": ("x_force", "y_force", "z_force"),
                 "moment": ("x_moment", "y_moment", "z_moment"),
                 "centroid": ("x_centroid", "y_centroid", "z_centroid")}


def _node_name(node_id: int) -> str:
    return f"n{int(node_id)}"


def _section_name(section_id: int) -> str:
    return f"s{int(section_id)}"


_D3HSP_SECTION = re.compile(rb"cross section ID[^=\n]*=\s*(\d+)")


def run_section_ids(run_dir) -> Optional[Set[int]]:
    """Cross-section IDs the run used: from d3hsp, else from secforc in binout;
    None when neither can be read."""
    run_dir = Path(run_dir)
    d3hsp = run_dir / "d3hsp"
    if d3hsp.is_file():
        found = {int(m) for m in _D3HSP_SECTION.findall(d3hsp.read_bytes())}
        if found:
            return found
    try:
        from lasso.dyna import Binout
    except ImportError:
        return None
    for path in sorted(run_dir.glob("binout*")):
        if "%" in path.name:   # continuation files are read with their main file
            continue
        try:
            binout = Binout(str(path))
            if "secforc" in binout.read():
                return {int(i) for i in np.atleast_1d(binout.read("secforc", "ids"))}
        except Exception:  # not a binout / unreadable: try the next file
            continue
    return None


def _defining_offsets(model_files: Sequence[object]) -> Dict[int, List[int]]:
    """``{written section ID: distinct non-zero ID offsets of its include}``
    for the titled cross sections (``*DATABASE_CROSS_SECTION_..._ID``)."""
    from restraint_system_analysis.include_resolver import iter_keyword_blocks

    out: Dict[int, List[int]] = {}
    for item in model_files:
        path = Path(getattr(item, "path", item))
        offsets = getattr(item, "offsets", None)
        shifts = sorted({int(v) for v in (vars(offsets).values() if offsets else ())} - {0})
        try:
            for keyword, lines in iter_keyword_blocks(
                    path, lambda k: k.startswith("*DATABASE_CROSS_SECTION") and k.endswith("_ID")):
                data = [line for line in lines if line.strip()]
                try:
                    out.setdefault(int(float(data[0][:10])), shifts)
                except (IndexError, ValueError):
                    continue
        except OSError:
            continue
    return out


def section_ids(model_files: Sequence[object], used: Optional[Set[int]]) -> Dict[int, int]:
    """``{written ID: ID in the run's output}`` of the load-cell sections.

    Candidates are the written ID and the written ID plus each ID offset of the
    include file that defines it; the one the run used (``used``, from
    :func:`run_section_ids`) wins. Without ``used`` the offset one is taken,
    as LS-DYNA applies the include offsets."""
    defined = _defining_offsets(model_files)
    out: Dict[int, int] = {}
    for sid in ALL_SECTIONS:
        candidates = [sid + shift for shift in defined.get(sid, [])] + [sid]
        hits = [c for c in candidates if used is not None and c in used]
        out[sid] = hits[0] if hits else candidates[0]
    return out


def build_load_requests(nodes: Mapping[str, int],
                        sections: Optional[Mapping[int, int]] = None):
    """Dynasaur objects and raw time histories (region ``LOADS``) of the head
    nodes (nodout) and the load cells (secforc) the neck loads are built from.

    ``sections`` maps each written section ID to the ID in the run's output
    (:func:`section_ids`); channels keep the written ID in their name."""
    from restraint_system_analysis.hbm_criteria import CriteriaBundle, visualization

    sections = dict(sections or {})

    def channel(kind: str, name: str, key: str) -> dict:
        return {"type": kind, "ID": name, "array": [f"(0, {key})"]}

    bundle = CriteriaBundle()
    wanted: Dict[int, List[str]] = {}
    for role, node in nodes.items():
        for kind in NODE_ROLE_KINDS.get(role, tuple(NODE_KINDS)):
            for key in NODE_KINDS[kind]:
                if key not in wanted.setdefault(int(node), []):
                    wanted[int(node)].append(key)
    entities = [("NODE", _node_name(n), n, tuple(keys)) for n, keys in wanted.items()]
    entities += [("CROSS_SECTION", _section_name(s), s, SECTION_CHANNELS) for s in NECK_SECTIONS]
    entities += [("CROSS_SECTION", _section_name(s), s, SECTION_KINDS["force"])
                 for s in [LUMBAR_SECTION] + list(FEMUR_SECTIONS.values())]
    for kind, name, entity_id, channels in entities:
        if kind == "CROSS_SECTION":
            entity_id = sections.get(entity_id, entity_id)
        bundle.objects.append({"type": kind, "name": name, "id": [entity_id]})
        for key in channels:
            bundle.visualizations.append(visualization(
                f"{name}_{key}", LOADS, channel(kind, name, "time"),
                channel(kind, name, key), key))
    return bundle


def _loads_series(loads_csv: Optional[str]) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    from restraint_system_analysis.hbm import csv_series

    return csv_series(loads_csv)


def _stack(series, name: str, kinds: Mapping[str, Sequence[str]]
           ) -> Tuple[Optional[np.ndarray], Dict[str, np.ndarray]]:
    """(time, {kind: n x 3}) of the kinds whose three channels are in ``series``."""
    time, out = None, {}
    for kind, keys in kinds.items():
        cols = [series.get(f"{name}_{key}") for key in keys]
        if any(c is None for c in cols):
            continue
        n = min(c[1].size for c in cols)
        out[kind] = np.stack([c[1][:n] for c in cols], axis=1)
        time = cols[0][0][:n] if time is None or n < time.size else time
    return time, out


def _trim(time: np.ndarray, data: Dict[int, Dict[str, np.ndarray]]):
    n = min([time.size] + [a.shape[0] for d in data.values() for a in d.values()])
    return time[:n], {k: {kk: a[:n] for kk, a in d.items()} for k, d in data.items()}


def read_nodout(loads_csv: Optional[str], node_ids: Sequence[int]
                ) -> Optional[Tuple[np.ndarray, Dict[int, Dict[str, np.ndarray]]]]:
    """Time and the requested node data (position, acceleration, angular velocity
    and acceleration; see :data:`NODE_ROLE_KINDS`) from the Dynasaur LOADS CSV
    (nodout read by Dynasaur); None when a node is missing."""
    series = _loads_series(loads_csv)
    out: Dict[int, Dict[str, np.ndarray]] = {}
    time = None
    for node in node_ids:
        t, kinds = _stack(series, _node_name(node), NODE_KINDS)
        if not kinds:
            return None
        out[int(node)] = kinds
        time = t if time is None or t.size < time.size else time
    return None if time is None else _trim(time, out)


def read_secforc(loads_csv: Optional[str]
                 ) -> Optional[Tuple[np.ndarray, Dict[int, Dict[str, np.ndarray]]]]:
    """Time and force (plus moment and centroid for the neck) of the load cells
    found in the Dynasaur LOADS CSV (secforc read by Dynasaur), or None."""
    series = _loads_series(loads_csv)
    sections: Dict[int, Dict[str, np.ndarray]] = {}
    time = None
    for sid in list(NECK_SECTIONS) + [LUMBAR_SECTION] + list(FEMUR_SECTIONS.values()):
        t, kinds = _stack(series, _section_name(sid), SECTION_KINDS)
        if "force" not in kinds:
            continue
        sections[sid] = kinds
        time = t if time is None or t.size < time.size else time
    return None if time is None else _trim(time, sections)


def has_body_load(files: Sequence[object]) -> bool:
    """True when a keyword file of the run defines gravity (*LOAD_BODY_...)."""
    from restraint_system_analysis.keyword_index import keywords

    for item in files:
        path = Path(getattr(item, "path", item))
        try:
            if any(k.startswith("*LOAD_BODY_") for k in keywords(path)):
                return True
        except OSError:
            continue
    return False


def _interp(time_to: np.ndarray, time_from: np.ndarray, values: np.ndarray) -> np.ndarray:
    return np.stack([np.interp(time_to, time_from, values[:, k])
                     for k in range(values.shape[1])], axis=1)


def _axial(section: Dict[str, np.ndarray], axis: np.ndarray) -> np.ndarray:
    """Force along a per-time unit axis, kN (positive = tension along it)."""
    return np.sum(section["force"] * axis, axis=1)


# Sign of LS-DYNA's section force relative to "neck on head" (see module docs):
# the plane normal points from C1 (XCT) to the head side (XCH); checked on the
# 02_reference run, where the measured and calculated forces agree in sign.
SECTION_SIGN = 1.0


def assess_neck_loads(loads_csv: Optional[str], d3hsp: Optional[Path], nodes: Mapping[str, int],
                      head_part_ids: Sequence[int], model_files: Sequence[object],
                      output_dir: Path
                      ) -> Tuple[Dict[str, Tuple[str, str, float]], Optional[Path], List[str]]:
    """Measured and/or calculated neck loads, Nij and lumbar/femur peaks.

    Returns (derived values, CSV of the time histories, notes)."""
    notes: List[str] = []
    derived: Dict[str, Tuple[str, str, float]] = {}
    ids = [nodes.get(k) for k in ("oc_left", "oc_right", "head_cog")]
    if None in ids:
        return derived, None, ["OC or head CoG history nodes not found in the model"]
    sensor_id = nodes.get("head_sensor_local")
    kin = read_nodout(loads_csv, ids + ([sensor_id] if sensor_id else []))
    if kin is None and sensor_id:
        kin = read_nodout(loads_csv, ids)
        sensor_id = None
    if kin is None:
        return derived, None, ["OC or head CoG nodes are not in nodout"]
    k_time, k_nodes = kin
    oc_l, oc_r, cog = (k_nodes[int(i)] for i in ids)
    frames = head_frames(oc_l["position"], oc_r["position"], cog["position"])

    series: Dict[str, NeckLoads] = {}
    sections = read_secforc(loads_csv)
    if sections is not None and all(s in sections[1] and "moment" in sections[1][s]
                                    for s in NECK_SECTIONS):
        s_time, s_data = sections
        f = np.stack([s_data[s]["force"] for s in NECK_SECTIONS], axis=1)
        m = np.stack([s_data[s]["moment"] for s in NECK_SECTIONS], axis=1)
        c = np.stack([s_data[s]["centroid"] for s in NECK_SECTIONS], axis=1)
        oc = _interp(s_time, k_time, 0.5 * (oc_l["position"] + oc_r["position"]))
        s_frames = head_frames(_interp(s_time, k_time, oc_l["position"]),
                               _interp(s_time, k_time, oc_r["position"]),
                               _interp(s_time, k_time, cog["position"]))
        series[MEASURED] = measured_loads(s_time, f, m, c, oc, s_frames, SECTION_SIGN)
        # lumbar and femur: axial force along the bone (load cells only)
        if LUMBAR_SECTION in s_data:
            fz = s_data[LUMBAR_SECTION]["force"]
            derived["lumbar_peak_force"] = (LOWER, "kN", float(np.max(np.linalg.norm(fz, axis=1))))
        for name, sid in FEMUR_SECTIONS.items():
            if sid in s_data:
                force = cfc_filter(s_data[sid]["force"], float(np.median(np.diff(s_time))))
                derived[f"{name}_peak_force"] = (LOWER, "kN",
                                                 float(np.max(np.linalg.norm(force, axis=1))))
    else:
        notes.append("no upper-neck load cell output (secforc) in this run")

    head = None
    if d3hsp is not None and Path(d3hsp).is_file():
        head = combine(list(read_part_mass_properties(d3hsp, head_part_ids).values()))
    if head is None or head.mass <= 0:
        notes.append("head mass properties not found in d3hsp: no calculated neck loads")
    else:
        sensor = k_nodes.get(int(sensor_id)) if sensor_id else None
        series[CALCULATED] = inverse_dynamics(
            k_time, oc_l["position"], oc_r["position"], cog["position"],
            cog["acceleration"], head, has_body_load(model_files),
            sensor["angular_velocity"] if sensor else None,
            sensor["angular_acceleration"] if sensor else None)

    if not series:
        return derived, None, notes
    main = series.get(MEASURED) or series[CALCULATED]
    values = nij(main)
    derived["Nij"] = (NECK, "-", values["Nij"])
    derived["Nij_method_measured"] = (NECK, "-", 1.0 if main.method == MEASURED else 0.0)
    for key in ("NTE", "NTF", "NCE", "NCF"):
        derived[f"Nij_{key}"] = (NECK, "-", values[key])
    derived["neck_tension_max"] = (NECK, "kN", values["Fz_tension_max"])
    derived["neck_compression_max"] = (NECK, "kN", values["Fz_compression_max"])
    derived["neck_flexion_moment_max"] = (NECK, "Nm", values["My_flexion_max"])
    derived["neck_extension_moment_max"] = (NECK, "Nm", values["My_extension_max"])
    if MEASURED in series and CALCULATED in series:
        derived["Nij_calculated"] = (NECK, "-", nij(series[CALCULATED])["Nij"])
    for name in (MEASURED, CALCULATED):
        if name in series:
            notes.extend(f"{name}: {n}" for n in series[name].notes)

    path = Path(output_dir) / NECK_LOADS_CSV
    with path.open("w", encoding="utf-8") as handle:
        handle.write("method;time_ms;Fx_kN;Fz_kN;My_Nm\n")
        for name, s in series.items():
            for row in zip(s.time, s.fx, s.fz, s.my):
                handle.write(f"{name};{row[0]:.4f};{row[1]:.5f};{row[2]:.5f};{row[3]:.4f}\n")
    return derived, path, notes


def read_neck_load_series(path: Optional[str]) -> Dict[str, Dict[str, np.ndarray]]:
    """``{method: {time, Fx, Fz, My}}`` from ``NECK_LOADS_CSV`` (for the page)."""
    if not path or not Path(path).is_file():
        return {}
    out: Dict[str, Dict[str, list]] = {}
    with Path(path).open(encoding="utf-8") as handle:
        next(handle, None)
        for line in handle:
            parts = line.strip().split(";")
            if len(parts) != 5:
                continue
            s = out.setdefault(parts[0], {"time": [], "Fx": [], "Fz": [], "My": []})
            for key, value in zip(("time", "Fx", "Fz", "My"), parts[1:]):
                s[key].append(float(value))
    return {m: {k: np.asarray(v) for k, v in s.items()} for m, s in out.items()}
