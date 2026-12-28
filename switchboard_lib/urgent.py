"""The urgent list: everything urgent or with a deadline that the owner hasn't finished.

An item is one note to the owner in an open thread that is `priority: urgent`, rings red, rings
until pressed, or has a `due` time. Seeing it is not finishing it: Dismiss, Silence, a snooze,
"On it", "Later" and "Call me" all leave it on the list (notes.is_holding_reply). It leaves when
the owner answers (Done, Approve, Not now or a reply of their own), flags that note done (flags.py)
or the thread is closed.

A deadline is stricter, because one thread often holds several: only an answer to that very note
(`in_reply_to`), or a done flag on it, settles it early. Once its time has passed, any answer from the owner does.

`urgent` prints the list. The bridge keeps docs/URGENT.md on the board up to date, so it can be
opened from Google Drive on a phone; it is rewritten only when the list changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from . import files, notes
from .board import Board, Thread
from .config import Config
from .flags import Flags

FILE_NAME = "URGENT.md"


@dataclass
class Item:
    thread: Thread
    note: notes.Note
    held: Optional[notes.Note] = None  # the owner's latest "Later", "On it", "Call me" or snooze on it

    def overdue(self, now: datetime) -> bool:
        return self.note.due is not None and self.note.due <= now

    def to_dict(self, now: datetime) -> dict:
        n = self.note
        return {"thread": self.thread.id, "title": self.thread.title, "note": n.id, "from": n.sender,
                "kind": n.kind, "summary": n.summary, "since": n.fields.get("created", ""),
                "due": n.fields.get("due", ""), "overdue": self.overdue(now),
                "seen": self.held.summary if self.held else ""}


def is_urgent(note: notes.Note, owner: str) -> bool:
    if owner not in note.recipients and not (note.due and "all" in note.recipients):
        return False
    return bool(note.due) or note.priority == "urgent" or note.fields.get("alert_color") == "red" \
        or note.fields.get("alert_rings") == notes.UNTIL_PRESSED


def after(thread: Thread, note: notes.Note) -> List[notes.Note]:
    """The notes after this one in its thread, plus any that name it in `in_reply_to`: an answer still
    counts when the asker's clock ran ahead and the question sorts after it."""
    at = thread.notes.index(note)
    return thread.notes[at + 1:] + [n for n in thread.notes[:at] if n.fields.get("in_reply_to") == note.id]


def settled(note: notes.Note, later: List[notes.Note], owner: str, flags: Flags) -> bool:
    """Did the owner finish this one? `later` is every note after it in its thread."""
    if flags.is_done(note.id):
        return True
    for n in later:
        if n.sender != owner or notes.is_holding_reply(n):
            continue
        if note.due is None or n.fields.get("in_reply_to") == note.id:
            return True
        if n.created is not None and n.created >= note.due:
            return True
    return False


def find(board: Board, now: Optional[datetime] = None, *, flags: Optional[Flags] = None,
         threads: Optional[List[Thread]] = None) -> List[Item]:
    """Open items: deadlines first, soonest first, then the rest, longest waiting first."""
    owner = board.cfg.owner
    flags = flags or Flags(board)
    items = []
    for thread in board.threads() if threads is None else threads:
        if thread.is_closed:
            continue
        for note in thread.notes:
            later = after(thread, note)
            if note.sender == owner or not is_urgent(note, owner) or settled(note, later, owner, flags):
                continue
            held = [n for n in later if n.sender == owner and notes.is_holding_reply(n)
                    and n.fields.get("in_reply_to") in (None, "", note.id)]
            items.append(Item(thread, note, held[-1] if held else None))
    items.sort(key=lambda i: (i.note.due is None, i.note.due or now or datetime.now(timezone.utc), i.note.sort_key()))
    return items


def clock(cfg: Config, when: Optional[datetime]) -> str:
    if when is None:
        return "?"
    local = cfg.local(when)
    return f"{local.strftime('%a %b')} {local.day}, {local.strftime('%I:%M %p').lstrip('0')}"


def line(cfg: Config, item: Item, now: datetime) -> str:
    n = item.note
    when = f"OVERDUE since {clock(cfg, n.due)}" if item.overdue(now) else f"due {clock(cfg, n.due)}" if n.due \
        else f"waiting since {clock(cfg, n.created)}"
    text = f"{n.summary} ({n.sender}, {when})"
    return text + (f". {item.held.summary}" if item.held else "")


def render(cfg: Config, items: List[Item], now: datetime) -> str:
    """The page, without the time it was written, so an unchanged list gives the same text."""
    lines = [f"# Open and urgent ({len(items)})", ""]
    lines += [f"- [ ] {line(cfg, i, now)}: `{i.thread.id}`" for i in items] or ["Nothing urgent is open."]
    lines += ["", "_An item leaves this list when you press Done, Approve or Not now, flag it done, reply to it, or its thread is "
                  "closed. Dismiss, Later, On it, Call me and a snooze leave it here. Switchboard rewrites this page "
                  "when the list changes; ticking a box does nothing._"]
    return "\n".join(lines) + "\n"


def write(cfg: Config, text: str, now: datetime) -> Path:
    target = cfg.board_path / "docs" / FILE_NAME
    return files.write_atomic(target, text + f"\nUpdated {clock(cfg, now)}.\n", overwrite=True)
