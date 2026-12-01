"""`switchboard.py tidy`: moves closed threads from threads/ to done/YYYY-MM/.

  - Shows what it would do unless --apply is given.
  - Moves only closed threads (never open ones, however old) and never deletes anything.
  - Skips a thread if any file in it changed in the last `tidy_min_age_minutes` (30 by default).
  - Writes one ledger file per run in done/.ledger/, so `tidy --undo` can put the moves back.
    Ledger files are never edited: an undo writes its own file naming the run it undid.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from . import files, notes
from .board import Board
from .config import Config


@dataclass
class Move:
    thread: str
    src: str     # board-relative, with forward slashes
    dst: str
    done: bool = False
    skipped: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class TidyResult:
    applied: bool
    moves: List[Move] = field(default_factory=list)
    ledger: str = ""
    message: str = ""

    def to_dict(self) -> dict:
        return {"applied": self.applied, "moves": [m.to_dict() for m in self.moves], "ledger": self.ledger,
                "message": self.message}


def _rel(board: Board, path: Path) -> str:
    return str(path.relative_to(board.root)).replace("\\", "/")


def _abs(board: Board, rel: str) -> Path:
    return board.root.joinpath(*rel.split("/"))


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")


def plan(cfg: Config, now: Optional[datetime] = None) -> List[Move]:
    now = now or datetime.now(timezone.utc)
    board = Board(cfg)
    board.check_readable()
    min_age = cfg.tidy_min_age_minutes * 60
    moves = []
    for thread in board.threads():
        if not thread.is_closed:
            continue
        closed = thread.closed_at() or now
        month = cfg.local(closed).strftime("%Y-%m")
        move = Move(thread.id, _rel(board, thread.folder), f"done/{month}/{thread.id}")
        age = time.time() - files.newest_mtime(thread.folder)
        if age < min_age:
            move.skipped = f"changed {int(age // 60)} minutes ago; tidy waits {cfg.tidy_min_age_minutes:g}"
        elif _abs(board, move.dst).exists():
            move.skipped = f"{move.dst} already exists"
        moves.append(move)
    return moves


def apply(cfg: Config, now: Optional[datetime] = None) -> TidyResult:
    now = now or datetime.now(timezone.utc)
    board = Board(cfg)
    result = TidyResult(applied=True, moves=plan(cfg, now))
    for move in result.moves:
        if move.skipped:
            continue
        try:
            files.move(_abs(board, move.src), _abs(board, move.dst))
            move.done = True
        except OSError as e:
            move.skipped = f"could not move: {e}"
    done = [m for m in result.moves if m.done]
    if done:
        name = f"{_stamp(now)}-tidy.json"
        record = {"kind": "tidy", "at": notes.iso(now), "clock": time.time(), "moves": [m.to_dict() for m in done]}
        files.write_atomic(board.ledger_dir / name, json.dumps(record, indent=2) + "\n")
        result.ledger = f"done/.ledger/{name}"
    result.message = f"Moved {len(done)} closed thread{'s' if len(done) != 1 else ''} to done/."
    return result


def undo(cfg: Config, now: Optional[datetime] = None) -> TidyResult:
    """Puts back the moves of the latest tidy run that hasn't been undone yet."""
    now = now or datetime.now(timezone.utc)
    board = Board(cfg)
    board.check_readable()
    ledgers = sorted(p for p in board.ledger_dir.glob("*.json")) if board.ledger_dir.is_dir() else []
    undone = set()
    for path in ledgers:
        record = json.loads(files.read_text(path))
        if record.get("kind") == "undo":
            undone.add(record.get("undoes"))
    target = next((p for p in reversed(ledgers) if p.name.endswith("-tidy.json") and p.name not in undone), None)
    result = TidyResult(applied=True)
    if target is None:
        result.message = "Nothing to undo."
        return result

    record = json.loads(files.read_text(target))
    tidied_clock = float(record.get("clock", 0))  # this computer's clock when the tidy ran
    for item in record.get("moves", []):
        move = Move(item["thread"], src=item["dst"], dst=item["src"])  # backwards
        here, back = _abs(board, move.src), _abs(board, move.dst)
        if not here.is_dir():
            move.skipped = f"{move.src} is gone"
        elif back.exists():
            move.skipped = f"{move.dst} exists again"
        elif tidied_clock and files.newest_mtime(here, files_only=True) > tidied_clock + 1:
            move.skipped = f"{move.src} changed after the tidy; left where it is"
        else:
            try:
                files.move(here, back)
                move.done = True
            except OSError as e:
                move.skipped = f"could not move: {e}"
        result.moves.append(move)

    name = f"{_stamp(now)}-undo.json"
    files.write_atomic(board.ledger_dir / name, json.dumps(
        {"kind": "undo", "at": notes.iso(now), "undoes": target.name,
         "moves": [m.to_dict() for m in result.moves]}, indent=2) + "\n")
    result.ledger = f"done/.ledger/{name}"
    back = sum(1 for m in result.moves if m.done)
    result.message = f"Undid {target.name}: moved {back} thread{'s' if back != 1 else ''} back to threads/."
    return result


def describe(result: TidyResult) -> str:
    lines = []
    if not result.applied:
        ready = [m for m in result.moves if not m.skipped]
        lines.append(f"Would move {len(ready)} closed thread{'s' if len(ready) != 1 else ''}. "
                     "Run with --apply to do it." if ready else "Nothing to tidy.")
    else:
        lines.append(result.message)
    for m in result.moves:
        mark = "moved" if m.done else ("skip " if m.skipped else "would")
        lines.append(f"  {mark}  {m.src} -> {m.dst}" + (f"  ({m.skipped})" if m.skipped else ""))
    if result.ledger:
        lines.append(f"Ledger: {result.ledger}")
    return "\n".join(lines)
