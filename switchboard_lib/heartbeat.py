"""Agent check-ins: each agent keeps one small file, heartbeats/<name>.txt, and rewrites it
whenever it checks in. "Who's alive" is then one folder listing instead of a board search.

The file's `last:` line is the check-in time; if it is missing or unreadable, the file's
modified time is used, so an agent that can only touch the file still counts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional

from . import files, notes
from .board import Board
from .notes import NoteError


def path_for(board: Board, name: str) -> Path:
    return board.heartbeats_dir / f"{name}.txt"


def beat(board: Board, name: str, note: str = "", now: Optional[datetime] = None) -> Path:
    name = name.lower()
    if name not in board.cfg.agents:
        raise NoteError(f"'{name}' is not an agent in the config")
    if not board.heartbeats_dir.is_dir():
        raise NoteError(f"{board.heartbeats_dir} does not exist; the owner runs: python switchboard.py setup")
    now = now or datetime.now(timezone.utc)
    text = f"agent: {name}\nlast: {notes.iso(now, millis=True)}\n"
    if note.strip():
        text += f"note: {' '.join(note.split())[:200]}\n"
    path = path_for(board, name)
    files.write_atomic(path, text, overwrite=True)
    return path


def owner_away(board: Board, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the owner is away (Agent Beacon's tray: "Away for 2 hours"), the time they're back.
    None when they're not away. Beacon writes heartbeats/<owner>.txt with an `away_until:` line."""
    now = now or datetime.now(timezone.utc)
    path = path_for(board, board.cfg.owner)
    try:
        text = files.read_text(path)
    except OSError:
        return None
    for line in text.splitlines():
        if line.lower().startswith("away_until:"):
            until = notes.parse_time(line.split(":", 1)[1].strip())
            if until is not None and until > now:
                return min(until, now + timedelta(days=2))  # a stale or silly value can't mean "away forever"
    return None


def read_one(path: Path) -> Optional[datetime]:
    try:
        text = files.read_text(path)
    except OSError:
        return None
    for line in text.splitlines():
        if line.lower().startswith("last:"):
            when = notes.parse_time(line.split(":", 1)[1].strip())
            if when is not None:
                return when
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def note_of(path: Path) -> str:
    try:
        for line in files.read_text(path).splitlines():
            if line.lower().startswith("note:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def read_all(board: Board, now: Optional[datetime] = None) -> Dict[str, datetime]:
    """Each configured agent's latest check-in. Times in the future count as now."""
    now = now or datetime.now(timezone.utc)
    out: Dict[str, datetime] = {}
    if not board.heartbeats_dir.is_dir():
        return out
    for path in files.visible_children(board.heartbeats_dir):
        name = path.stem.lower()
        if path.is_file() and path.suffix.lower() == ".txt" and name in board.cfg.agents:
            when = read_one(path)
            if when is not None:
                out[name] = min(when, now)
    return out


def activity(board: Board, now: Optional[datetime] = None) -> Dict[str, dict]:
    """For every agent: last post, last check-in, latest of the two, and the check-in note."""
    posts: Dict[str, datetime] = {}
    for thread in board.threads(include_done=True):
        for n in thread.notes:
            if n.sender and n.created:
                posts[n.sender] = max(n.created, posts.get(n.sender, n.created))
    beats = read_all(board, now)
    out: Dict[str, dict] = {}
    for agent in board.cfg.agents:
        seen = [t for t in (posts.get(agent), beats.get(agent)) if t is not None]
        out[agent] = {"last_post": posts.get(agent), "last_checkin": beats.get(agent),
                      "last_seen": max(seen) if seen else None,
                      "note": note_of(path_for(board, agent)) if agent in beats else ""}
    return out
