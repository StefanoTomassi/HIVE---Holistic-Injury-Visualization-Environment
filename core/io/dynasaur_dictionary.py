"""Loader for the Dynasaur output-channel dictionary.

The dictionary file lists every binout output group HIVE can offer, with the
description, the binout file name and the selectable time-series channels.
It is shared by the GUI (channel selection) and the export engine (group and
channel validation).
"""

import ast
import re
from pathlib import Path
from typing import Dict, TypedDict, Union

_DICTIONARY_PATH = (
    Path(__file__).resolve().parents[1] / "dynasaurdata_viz_dictionary.txt"
)


class DynasaurGroup(TypedDict):
    """Metadata and measurements for one Dynasaur output file."""

    description: str
    filename: str
    measurements: Dict[str, str]


def load_dynasaur_dictionary(
    path: Union[Path, str] = _DICTIONARY_PATH,
) -> Dict[str, DynasaurGroup]:
    """Load the Dynasaur output groups and measurements from the project dictionary."""
    dictionary_path = Path(path)
    if not dictionary_path.is_file():
        raise FileNotFoundError(f"Dynasaur dictionary not found: {dictionary_path}")

    dictionary_text = dictionary_path.read_text(encoding="utf-8")
    dictionary_text = re.sub(
        r"\n}\n(?=[A-Za-z0-9_]+\s*:)",
        "\n},\n",
        dictionary_text,
    )
    dictionary_text = re.sub(
        r"^([A-Za-z0-9_]+)\s*:",
        r"'\1':",
        dictionary_text,
        flags=re.MULTILINE,
    )
    parsed_dictionary = ast.literal_eval(f"{{\n{dictionary_text}\n}}")
    measurements: Dict[str, DynasaurGroup] = {}
    for group_name, group in parsed_dictionary.items():
        if not isinstance(group, dict):
            raise ValueError(f"Invalid Dynasaur group '{group_name}'.")
        description = group.get("description")
        filename = group.get("filename")
        channels = group.get("measurements")
        if (
            not isinstance(description, str)
            or not isinstance(filename, str)
            or not isinstance(channels, dict)
            or not all(
                isinstance(channel, str) and isinstance(channel_description, str)
                for channel, channel_description in channels.items()
            )
        ):
            raise ValueError(f"Invalid metadata for Dynasaur group '{group_name}'.")
        measurements[group_name] = {
            "description": description,
            "filename": filename,
            "measurements": channels,
        }

    if not measurements:
        raise ValueError(
            f"No Dynasaur measurement groups found in {dictionary_path}."
        )
    return measurements
