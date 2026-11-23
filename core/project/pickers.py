"""Folder and file pickers that are safe to open from Dash callbacks.

``core.io.select_folder`` creates a tkinter window in the calling thread. Dash
runs callbacks in worker threads, and tkinter then fails with "main thread is
not in main loop" after the first dialog. These helpers open the same dialogs in
a short-lived Python process instead, so every call starts with a clean tkinter.
"""

import json
import subprocess
import sys
from typing import List, Optional

_SCRIPT = r"""
import json, sys, tkinter as tk
from tkinter import filedialog
kind, title, initial = sys.argv[1], sys.argv[2], sys.argv[3] or None
root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
if kind == "folder":
    result = filedialog.askdirectory(title=title, initialdir=initial) or None
else:
    result = list(filedialog.askopenfilenames(title=title, initialdir=initial)) or []
root.destroy()
sys.stdout.write(json.dumps(result))
"""


def _ask(kind: str, title: str, initial: Optional[str]):
    completed = subprocess.run(
        [sys.executable, "-c", _SCRIPT, kind, title, initial or ""],
        capture_output=True, text=True, check=False)
    try:
        return json.loads(completed.stdout.strip() or "null")
    except ValueError:
        return None


def pick_folder(title: str = "Select a folder", initial: Optional[str] = None) -> Optional[str]:
    """Open a folder dialog; ``None`` when cancelled."""
    return _ask("folder", title, initial)


def pick_files(title: str = "Select files", initial: Optional[str] = None) -> List[str]:
    """Open a multi-file dialog; empty list when cancelled."""
    return _ask("files", title, initial) or []
