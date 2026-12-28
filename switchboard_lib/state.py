"""Small JSON files Switchboard keeps for itself in the local folder (never on the synced board)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import files


def load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_strict(path: Path) -> Any:
    """The saved data, or None if there is no file. Raises OSError or ValueError if it can't be read,
    for state where "unreadable" must not look like "never saved"."""
    try:
        return json.loads(files.read_text(path))
    except FileNotFoundError:
        return None


def save(path: Path, data: Any) -> None:
    files.write_atomic(path, json.dumps(data, indent=1, sort_keys=True, default=str) + "\n", overwrite=True)
