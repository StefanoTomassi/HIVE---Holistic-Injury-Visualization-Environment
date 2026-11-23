"""The HIVE workspace: the folder that holds all study folders (chosen once)."""

import json
from pathlib import Path
from typing import Any, Dict, Optional

SETTINGS_FILE = Path.home() / ".hive" / "hive_workspace.json"


def load_settings() -> Dict[str, Any]:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(**changes: Any) -> Dict[str, Any]:
    settings = load_settings()
    settings.update({k: v for k, v in changes.items() if v is not None})
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass
    return settings


def workspace() -> Optional[Path]:
    """The remembered workspace folder, if it still exists."""
    value = load_settings().get("workspace")
    return Path(value) if value and Path(value).is_dir() else None


def last_study() -> Optional[str]:
    return load_settings().get("last_study")
