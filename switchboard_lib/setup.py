"""`switchboard.py setup`: everything Switchboard needs before its first run. Safe to run again."""
from __future__ import annotations

import secrets
import shutil
from pathlib import Path
from typing import List

from . import files
from .board import EXTRA_FOLDERS, TOP_FOLDERS, BoardError
from .config import REPO_DIR, Config

DOCS = ("SPEC.md", "AGENT-GUIDE.md")


def copy_example(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REPO_DIR / "switchboard.config.example.json", target)


def run(cfg: Config) -> List[str]:
    steps = []
    board = cfg.board_path
    if not board.is_dir():
        raise BoardError(f"Board folder {board} does not exist. Create it (or start Google Drive "
                                "for desktop), then run setup again.")
    made = []
    for name in TOP_FOLDERS + EXTRA_FOLDERS:
        if not (board / name).is_dir():
            (board / name).mkdir()
            made.append(name)
    steps.append(f"Board: {board}" + (f" (created {', '.join(made)})" if made else " (all folders present)"))

    for folder in (cfg.local_dir, cfg.local_dir / "logs", cfg.backup_dir):
        folder.mkdir(parents=True, exist_ok=True)
    steps.append(f"Local folder: {cfg.local_dir} (state, logs; backups in {cfg.backup_dir})")

    key = cfg.beacon_key_path
    if key.is_file():
        steps.append(f"Beacon key: already at {key}")
    else:
        files.write_atomic(key, secrets.token_hex(32) + "\n")
        steps.append(f"Beacon key: created {key} (keep it private; Agent Beacon reads the same file)")

    for name in DOCS:
        source = REPO_DIR / "docs" / name
        if source.is_file():
            files.write_atomic(board / "docs" / name, files.read_bytes(source), overwrite=True)
    steps.append("Docs: copied SPEC.md and AGENT-GUIDE.md to the board's docs/ folder")

    if cfg.beacon_inbox and not cfg.beacon_inbox.is_dir():
        steps.append(f"Warning: Beacon inbox {cfg.beacon_inbox} does not exist yet; nothing will ring until it does")
    steps.append(f"Time zone: {cfg.timezone_note()}")
    return steps
