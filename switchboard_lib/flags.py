"""The owner's flags on messages: follow-up, done, cleared, or new (a flag taken off).

    <board>/docs/flags/<note id>.txt

    note: 20261228-192902Z-nyx-reply-048e
    flag: follow-up
    by: jason
    at: 2026-12-28T19:40:00.000Z
    signature: hmac-sha256:...

Only Agent Beacon writes these, when the owner presses a flag; Switchboard only reads them. A file
that is missing, malformed, unsigned, wrongly signed, not by the owner or named for another note is
ignored, so the message stays new: an agent can't make a flag that hides a message from the owner.

`baseline.txt` (note: baseline, flag: cleared) is written once, when Agent Beacon first starts with
Messages: every message created at or before its `at` with no flag or answer of its own is cleared.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

from . import files, notes
from .board import Board

FOLLOW_UP, DONE, CLEARED, NEW = "follow-up", "done", "cleared", "new"
FLAGS = (FOLLOW_UP, DONE, CLEARED, NEW)
BASELINE = "baseline"
KEYS = ("note", "flag", "by", "at", "signature")


@dataclass
class Flag:
    note: str
    flag: str
    at: datetime


def folder(board: Board) -> Path:
    return board.root / "docs" / "flags"


def signing_text(note: str, flag: str, by: str, at: str) -> str:
    """What the signature covers. Agent Beacon signs exactly this text."""
    return f"switchboard-flag-v1\n{note}\n{flag}\n{by}\n{at}\n"


def sign(note: str, flag: str, by: str, at: str, key: bytes) -> str:
    text = signing_text(note, flag, by, at)
    return notes.SIGNATURE_PREFIX + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def parse(text: str, name: str, owner: str, key: Optional[bytes]) -> Optional[Flag]:
    """The flag in one file, or None if it breaks any rule. `name` is the file name without .txt."""
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n")
    pairs = [line.partition(": ") for line in lines]
    if key is None or tuple(p[0] for p in pairs) != KEYS:
        return None
    note, flag, by, at, signature = (p[2] for p in pairs)
    when = notes.parse_time(at)
    if note != name or flag not in FLAGS or by != owner or when is None:
        return None
    if note == BASELINE and flag != CLEARED:
        return None
    if not hmac.compare_digest(signature.encode("utf-8"), sign(note, flag, by, at, key).encode("utf-8")):
        return None
    return Flag(note, flag, when)


def marks(board: Board) -> Dict[str, Tuple[int, int]]:
    """Name, time and size of every flag file: one folder listing, so the bridge can tell cheaply
    whether the owner pressed a flag."""
    found = {}
    try:
        with os.scandir(folder(board)) as entries:
            for entry in entries:
                if not entry.name.startswith(".") and entry.name.endswith(".txt"):
                    info = entry.stat()
                    found[entry.name] = (info.st_mtime_ns, info.st_size)
    except (FileNotFoundError, NotADirectoryError):
        pass
    return found


class Flags:
    """The board's flags at this moment. Each file is read the first time its note is asked for."""

    def __init__(self, board: Board):
        self.folder = folder(board)
        self.owner = board.cfg.owner
        self.key = notes.load_key(board.cfg.beacon_key_path)
        self._names = {p.name for p in files.visible_children(self.folder)}
        self._read: Dict[str, Optional[Flag]] = {}

    def get(self, note_id: str) -> Optional[Flag]:
        if note_id not in self._read:
            self._read[note_id] = self._load(note_id)
        return self._read[note_id]

    def _load(self, note_id: str) -> Optional[Flag]:
        name = f"{note_id}.txt"
        if name not in self._names:  # also keeps an odd id (../x) inside the folder
            return None
        try:
            return parse(files.read_text(self.folder / name), note_id, self.owner, self.key)
        except (OSError, UnicodeDecodeError):
            return None

    @property
    def baseline(self) -> Optional[datetime]:
        found = self.get(BASELINE)
        return found.at if found else None

    def is_done(self, note_id: str) -> bool:
        found = self.get(note_id)
        return found is not None and found.flag == DONE
