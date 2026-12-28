"""Finding things on the board: threads, their notes, and whether a thread is open or closed.

    <board>/inbox/                 drop slot for agents without the CLI (bad drops go to inbox/rejected/)
    <board>/threads/<thread-id>/   open threads, and closed ones waiting for tidy
    <board>/done/YYYY-MM/<id>/     threads tidy has moved
    <board>/backups/  <board>/docs/
    <board>/heartbeats/<agent>.txt   each agent's latest check-in
    <board>/<add-on name>/         an add-on's own files, like chat/<room>/ (Switchboard itself ignores them)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional

from . import files, notes
from .config import Config

TOP_FOLDERS = ("inbox", "threads", "done", "backups", "docs")
# Created by setup but not required to read the board (older boards don't have it yet).
EXTRA_FOLDERS = ("heartbeats",)


class BoardError(Exception):
    """The board can't be used (missing folder, unreadable drive). The message says what to check."""


@dataclass
class Thread:
    id: str
    folder: Path
    notes: List[notes.Note] = field(default_factory=list)
    archived: bool = False  # True when it sits under done/

    def next_due(self, now: datetime) -> Optional[notes.Note]:
        """The note with the soonest due time still ahead, if any."""
        ahead = [n for n in self.notes if n.due is not None and n.due >= now]
        return min(ahead, key=lambda n: n.due) if ahead else None

    @property
    def is_closed(self) -> bool:
        """Closed when the latest close/reopen note is a close."""
        for note in reversed(self.notes):
            if note.kind == "close":
                return True
            if note.kind == "reopen":
                return False
        return False

    @property
    def state(self) -> str:
        return "closed" if self.is_closed else "open"

    @property
    def first(self) -> Optional[notes.Note]:
        return self.notes[0] if self.notes else None

    @property
    def last(self) -> Optional[notes.Note]:
        return self.notes[-1] if self.notes else None

    @property
    def title(self) -> str:
        return self.first.summary if self.first else ""

    def last_activity(self) -> Optional[datetime]:
        times = [n.created for n in self.notes if n.created]
        return max(times) if times else None

    def closed_at(self) -> Optional[datetime]:
        for note in reversed(self.notes):
            if note.kind in ("close", "reopen"):
                return note.created if note.kind == "close" else None
        return None

    def waiting_on(self, name: str) -> Optional[notes.Note]:
        """The oldest note to `name` that `name` hasn't answered yet (posted nothing after), or None.
        "On it", "Later", "Call me" and a snooze on Beacon are not answers: the note still waits.

        An answer that names a note (in_reply_to) covers that note and the ones before it, not
        whatever sorts before the answer: a note can arrive while the answer is being written, and
        some agents stamp their notes minutes ahead of the clock. Without in_reply_to, an answer
        covers everything before it.

        Closed threads wait on nobody.
        """
        if self.is_closed:
            return None
        place = {n.id: i for i, n in enumerate(self.notes)}
        answered = -1
        for i, note in enumerate(self.notes):
            if note.sender != name or notes.is_holding_reply(note):
                continue
            named = place.get(note.fields.get("in_reply_to", ""))
            if named is None or name not in self.notes[named].recipients:
                named = i
            answered = max(answered, named)
        for note in self.notes[answered + 1:]:
            if note.sender != name and name in note.recipients:
                return note
        return None

    def after(self, note: notes.Note) -> List[notes.Note]:
        """The notes after this one, plus any that name it in in_reply_to but sort before it
        (its sender's clock was ahead)."""
        at = self.notes.index(note)
        return [n for i, n in enumerate(self.notes)
                if i > at or (i < at and n.fields.get("in_reply_to") == note.id)]

    def to_dict(self, with_notes: bool = False) -> dict:
        last = self.last
        out = {
            "id": self.id,
            "state": self.state,
            "archived": self.archived,
            "title": self.title,
            "notes": len(self.notes),
            "last_from": last.sender if last else "",
            "waiting_on": last.fields.get("to", "") if last else "",
            "last_activity": notes.iso(self.last_activity()) if self.last_activity() else "",
            "folder": str(self.folder),
        }
        if with_notes:
            out["notes"] = [n.to_dict() for n in self.notes]
        return out


class Board:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.root = cfg.board_path

    # -- folders

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def rejected(self) -> Path:
        return self.inbox / "rejected"

    @property
    def threads_dir(self) -> Path:
        return self.root / "threads"

    @property
    def done_dir(self) -> Path:
        return self.root / "done"

    @property
    def heartbeats_dir(self) -> Path:
        return self.root / "heartbeats"

    @property
    def ledger_dir(self) -> Path:
        return self.done_dir / ".ledger"

    def check_readable(self) -> None:
        missing = [name for name in TOP_FOLDERS if not (self.root / name).is_dir()]
        if not self.root.is_dir():
            raise BoardError(f"Board folder not found: {self.root} (is Google Drive for desktop running?)")
        if missing:
            raise BoardError(f"Board folder {self.root} is missing: {', '.join(missing)}. "
                             "Run: python switchboard.py setup")

    # -- threads

    def thread_folders(self, include_done: bool = False) -> Iterator[Path]:
        for folder in files.visible_children(self.threads_dir):
            if folder.is_dir():
                yield folder
        if include_done:
            for month in files.visible_children(self.done_dir):
                if month.is_dir():
                    for folder in files.visible_children(month):
                        if folder.is_dir():
                            yield folder

    def find_folder(self, thread_id: str) -> Optional[Path]:
        if not notes.valid_thread_id(thread_id):
            return None
        live = self.threads_dir / thread_id
        if live.is_dir():
            return live
        for folder in self.thread_folders(include_done=True):
            if folder.name == thread_id:
                return folder
        return None

    def load_thread(self, folder: Path) -> Thread:
        loaded = [notes.read(p) for p in note_files(folder)]
        loaded.sort(key=lambda n: n.sort_key())
        archived = files.is_inside(folder, self.done_dir)
        return Thread(folder.name, folder, loaded, archived)

    def get(self, thread_id: str) -> Optional[Thread]:
        folder = self.find_folder(thread_id)
        return self.load_thread(folder) if folder else None

    def threads(self, include_done: bool = False) -> List[Thread]:
        return [self.load_thread(f) for f in self.thread_folders(include_done)]

    def new_thread_id(self, title: str, when: datetime) -> str:
        base = f"{self.cfg.local(when).strftime('%Y%m%d')}-{notes.slugify(title)}"
        candidate, n = base, 2
        while self.find_folder(candidate):
            candidate, n = f"{base}-{n}", n + 1
        return candidate

    # -- writing

    def write_note(self, note: notes.Note, folder: Path) -> Path:
        path = folder / f"{note.id}.md"
        return files.write_atomic(path, notes.render(note))


def note_files(folder: Path) -> List[Path]:
    """The note files in a thread folder (hidden files and conflict copies are left to the audit)."""
    return [p for p in files.visible_children(folder)
            if p.is_file() and p.suffix == ".md" and not files.is_conflict_copy(p)]
