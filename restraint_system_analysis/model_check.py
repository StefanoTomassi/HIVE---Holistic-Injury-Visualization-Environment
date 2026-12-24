"""What the selected model folders lack, in words any HIVE user can act on.

Three things are checked before an analysis: the ``*INCLUDE`` files, the VIVA+
human body model itself, and its list file, which says which parts form a rib or a
bone. The keyword files do not include the list file, so it is easily left out when
VIVA+ is copied into a project.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence

from restraint_system_analysis.hbm_model import find_ids_def, has_hbm, load_hbm_dictionary
from restraint_system_analysis.include_resolver import resolve_includes

#: Where VIVA+ can be downloaded (its README).
VIVAPLUS_URL = "https://openvt.eu/fem/viva/vivaplus"
#: Folder of the list file inside the VIVA+ download.
LIST_FOLDER = "model/postprocess/Dynasaur"
#: Results that need the list file.
NEEDS_LIST = "rib fracture risk and bone strain"


def list_file_name() -> str:
    return str(load_hbm_dictionary().get("dynasaur_ids_def", ""))


def list_file_steps() -> List[str]:
    """What to do when the VIVA+ list file is missing."""
    return [
        f"Find {list_file_name()} in the folder {LIST_FOLDER} of the complete VIVA+ "
        f"model. If you do not have it, download VIVA+ from {VIVAPLUS_URL} (the same "
        "version as in your simulation).",
        "Add that VIVA+ folder under 'Model folders' in the input window, or copy "
        f"its {LIST_FOLDER} folder to the same place in the VIVA+ copy you use.",
        "Start the analysis again. The simulation does not have to be run again.",
    ]


def list_file_missing(status: dict) -> bool:
    """Whether stored results lack values because the list file was not found."""
    name = list_file_name()
    reasons = [s.get("missing_reason", "") for s in status.get("statuses", [])
               if not s.get("available")]
    # other reasons also name the file, when it was read but does not fit the model
    return any(name in r and "is not in the model folders" in r for r in reasons)


@dataclass
class ModelCheck:
    found: int = 0
    missing: List[str] = field(default_factory=list)
    hbm: bool = False
    list_file: Optional[Path] = None

    @property
    def complete(self) -> bool:
        return not self.missing and self.hbm and self.list_file is not None

    def lines(self) -> List[str]:
        """The state of each item, one line each."""
        if self.missing:
            names = ", ".join(self.missing[:3]) + (" …" if len(self.missing) > 3 else "")
            lines = [f"✗ {len(self.missing)} include file(s) missing: {names}"]
        else:
            lines = [f"✓ All {self.found} include files found."]
        if not self.hbm:
            return lines + ["✗ VIVA+ human body model not found."]
        lines.append("✓ VIVA+ human body model found.")
        lines.append("✓ VIVA+ list file found." if self.list_file is not None else
                     f"✗ VIVA+ list file {list_file_name()} missing "
                     f"(needed for {NEEDS_LIST}).")
        return lines

    def advice(self) -> str:
        """What is missing, what it costs and how to fix it; "" when complete."""
        parts = []
        if self.missing:
            more = "\n…" if len(self.missing) > 10 else ""
            parts.append(
                f"{len(self.missing)} model file(s) were not found:\n"
                + "\n".join(self.missing[:10]) + more
                + "\n\nAdd the folder that contains them under 'Model folders'. Without "
                  "them some results will be missing.")
        if not self.hbm:
            parts.append(
                "The VIVA+ human body model was not found in this simulation. Head, neck, "
                "chest, spine and leg results need it; other human models and dummies "
                "are not supported. If the simulation does use VIVA+, add its folder "
                "under 'Model folders'.")
        elif self.list_file is None:
            parts.append(
                f"The VIVA+ list file {list_file_name()} was not found. It says which "
                f"parts form each rib and bone, so {NEEDS_LIST} will be missing. All "
                "other results are not affected.\n\n"
                + "\n".join(f"{i}. {step}" for i, step in enumerate(list_file_steps(), 1)))
        return "\n\n".join(parts)


def check_model(main_keyword: Path, model_dirs: Sequence[Path]) -> ModelCheck:
    files, missing = resolve_includes(main_keyword, model_dirs)
    return ModelCheck(found=len(files), missing=list(missing), hbm=has_hbm(files),
                      list_file=find_ids_def(files, model_dirs))
