"""Runtime speed-ups of Dynasaur's elout reader, for the restraint analysis.

When a criterion uses part (OBJECT) stresses or strains, Dynasaur's
``EloutObject.read_binout_data`` decodes *every* element of elout (shells,
solids, beams) and computes principal stresses *and* strains for all of them
at every state. A VIVA+ run writes tens of thousands of elements there, while
HIVE's criteria only use the strain of a few parts (the rib cortical shells),
so most of that work is thrown away.

:func:`limit_elout` tells the reader what the criteria of this run need:

* the part IDs of the OBJECT definitions: an element type (shell / solid /
  beam) whose elements belong to none of these parts is skipped;
* whether any criterion asks for stresses: if none does, only strains are
  decoded.

Both are derived from the criteria HIVE builds for each run
(:func:`elout_needs`), so a future stress criterion or a criterion on solid
parts turns the skipped work back on by itself. The patch wraps two Dynasaur
methods, in the same way as ``core/io/dynasaur_compat.py``; the values that
are read stay exactly Dynasaur's.
"""

import json
from functools import wraps
from typing import Any, Iterable, Optional, Set, Tuple

#: What the elout reader decodes. ``parts`` None = no limit (Dynasaur default).
_LIMIT = {"parts": None, "stress": True}

#: elout channel holding each element's part ID, as Dynasaur's ``_info_matrix`` reads it.
_PART_CHANNEL = {"shell": "mat", "beam": "mat", "solid": "mtype"}


def elout_needs(objects: Iterable[dict], definitions: Iterable[Any]) -> Tuple[Set[int], bool]:
    """``(part IDs of the OBJECT definitions, whether any definition uses stresses)``.

    ``definitions`` are the criteria / visualisation definitions (any JSON-like
    structure); a ``"strain_stress": "Stress"`` anywhere in them means stresses.
    """
    parts = {int(pid) for item in objects if item.get("type") == "OBJECT"
             for pid in item.get("id", [])}
    text = json.dumps(list(definitions), default=str).replace(" ", "").lower()
    return parts, '"strain_stress":"stress"' in text


def limit_elout(part_ids: Optional[Iterable[int]], need_stress: bool = True) -> None:
    """Decode only the elout element types holding ``part_ids``, and stresses
    only when ``need_stress``. ``part_ids`` None removes the limit."""
    _install()
    _LIMIT["parts"] = None if part_ids is None else {int(p) for p in part_ids}
    _LIMIT["stress"] = bool(need_stress)


def _holds_needed_parts(reader: Any, element_type: str) -> bool:
    parts = _LIMIT["parts"]
    if parts is None:
        return True
    channel = _PART_CHANNEL.get(element_type)
    if channel is None:
        return True
    try:
        first = reader._binout.read(reader._name, element_type, channel)[0]
    except Exception:  # unknown layout: let Dynasaur decide
        return True
    try:
        present = {int(p) for p in list(first)}
    except TypeError:  # a single element
        present = {int(first)}
    return bool(present & parts)


def _note(message: str) -> None:
    """Show which elout decoding Dynasaur is in (the slow part of loading)."""
    from restraint_system_analysis import progress

    progress.note(message)


def _install() -> None:
    from dynasaur.data.ls_dyna import EloutObject

    if getattr(EloutObject, "_hive_elout_limit", False):
        return
    assign_stresses = EloutObject._assign_stresses
    assign_strains = EloutObject._assign_strains

    @wraps(assign_stresses)
    def limited_stresses(self: Any, elout_elem: str) -> None:
        if _LIMIT["stress"] and _holds_needed_parts(self, elout_elem):
            _note(f"Dynasaur: principal stresses of the {elout_elem} elements (elout)")
            assign_stresses(self, elout_elem)

    @wraps(assign_strains)
    def limited_strains(self: Any, elout_elem: str) -> None:
        if _holds_needed_parts(self, elout_elem):
            _note(f"Dynasaur: strains of the {elout_elem} elements (elout), "
                  "for every output step. Dynasaur shows no progress inside this.")
            assign_strains(self, elout_elem)

    EloutObject._assign_stresses = limited_stresses
    EloutObject._assign_strains = limited_strains
    EloutObject._hive_elout_limit = True


def elout_part_ids(run_dir) -> Optional[Set[int]]:
    """Part IDs of every element in the binout element output (elout) of the
    run, from the same channels Dynasaur takes them from; None without elout."""
    from pathlib import Path

    from lasso.dyna import Binout

    parts: Set[int] = set()
    found = False
    for path in sorted(Path(run_dir).glob("binout*")):
        if "%" in path.name:  # continuation files are read with their main file
            continue
        try:
            binout = Binout(str(path))
            if "elout" not in binout.read():
                continue
            for element_type in binout.read("elout"):
                channel = _PART_CHANNEL.get(element_type)
                if channel is None:
                    continue
                first = binout.read("elout", element_type, channel)[0]
                try:
                    parts.update(int(p) for p in list(first))
                except TypeError:  # a single element
                    parts.add(int(first))
                found = True
        except Exception:  # not a binout / unreadable: try the next file
            continue
    return parts if found else None
