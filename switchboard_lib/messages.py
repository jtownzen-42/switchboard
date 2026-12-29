"""The message list: every message, newest first, each new, follow-up, done or cleared.

A message is a note the owner or Agent Beacon didn't write. Its state comes from, in this order:

  1. the owner's flag on it (flags.py), unless they answered it after setting the flag
  2. their signed answer (Agent Beacon) to that very note (`in_reply_to`): done, or follow-up if all they pressed was
     On it, Later, Call me or a snooze
  3. the baseline Agent Beacon wrote when it first started with Messages: cleared, if the message is older
  4. otherwise it is new

`messages` prints the list. The bridge keeps docs/MESSAGES.md on the board up to date (rewritten
only when it changes), with the newest message on top in full.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from . import files, notes, urgent
from .board import Board, Thread
from .config import Config
from .flags import CLEARED, DONE, FOLLOW_UP, NEW, Flags

FILE_NAME = "MESSAGES.md"
STATES = (NEW, FOLLOW_UP, DONE, CLEARED)
OPEN_STATES = (NEW, FOLLOW_UP)
PAGE_ENTRIES = 20    # per section of the page, messages shown with their text; the rest get one line
PAGE_TEXT = 600      # characters of text for those; the newest message is always whole
PAGE_FINISHED = 20   # done or cleared messages on the page


@dataclass
class Message:
    thread: Thread
    note: notes.Note
    state: str
    to_owner: bool  # to the owner or `all`; False when agents wrote it to each other

    def to_dict(self) -> dict:
        out = self.note.to_dict()
        out.update(state=self.state, to_owner=self.to_owner, title=self.thread.title,
                   thread_state=self.thread.state, archived=self.thread.archived)
        return out


def is_message(note: notes.Note, owner: str, key: Optional[bytes]) -> bool:
    return note.sender != owner and not notes.is_owner_reply(note, key)


def state_of(note: notes.Note, replies: List[notes.Note], flags: Flags) -> str:
    """`replies` is the owner's genuine notes in reply to this one, oldest first."""
    answers = [n for n in replies if not notes.is_holding_reply(n)]
    last = answers[-1] if answers else replies[-1] if replies else None
    flag = flags.get(note.id)
    if flag is not None and (last is None or last.created is None or flag.at > last.created):
        return flag.flag
    if last is not None:
        return DONE if answers else FOLLOW_UP
    if flags.baseline is not None and note.created is not None and note.created <= flags.baseline:
        return CLEARED
    return NEW


def answers_in(thread: Thread, key: Optional[bytes]) -> Dict[str, List[notes.Note]]:
    """The owner's genuine replies in a thread, by the id of the note they answer, oldest first.
    Only signed answers count: anyone can write `from: <owner>`, and that must not hide a message."""
    replies: Dict[str, List[notes.Note]] = {}
    for note in thread.notes:
        if notes.is_owner_reply(note, key) and note.fields.get("in_reply_to"):
            replies.setdefault(note.fields["in_reply_to"], []).append(note)
    return replies


def collect(board: Board, *, everyone: bool = False, archived: bool = False, flags: Optional[Flags] = None,
            threads: Optional[List[Thread]] = None) -> List[Message]:
    """Newest first. Closed threads count until tidy moves them to done/; `archived` adds those too.
    `everyone` adds what agents wrote to each other."""
    owner = board.cfg.owner
    flags = flags or Flags(board)
    found = []
    for thread in board.threads(include_done=archived) if threads is None else threads:
        replies = answers_in(thread, flags.key)
        for note in thread.notes:
            to_owner = owner in note.recipients or "all" in note.recipients
            if is_message(note, owner, flags.key) and (everyone or to_owner):
                found.append(Message(thread, note, state_of(note, replies.get(note.id, []), flags), to_owner))
    found.sort(key=lambda m: m.note.sort_key(), reverse=True)
    return found


# ------------------------------------------------------------------ docs/MESSAGES.md

def _tame(text: str) -> str:
    """Raw HTML in a note, like an unclosed <!--, could hide the rest of the page, so show it as text."""
    return re.sub(r"<(?=[A-Za-z/!?])(?!https?://)", "&lt;", text)


def _quote(body: str) -> List[str]:
    """In a block quote, an unclosed code fence or list ends with the quote."""
    return [f"> {line}".rstrip() for line in _tame(body.strip()).splitlines()]


def _entry(cfg: Config, m: Message, limit: Optional[int] = None) -> List[str]:
    n = m.note
    body = n.body.strip()
    urgent_tag = ", urgent" if n.priority == "urgent" else ""
    lines = [_tame(f"**{urgent.clock(cfg, n.created)}, {n.sender}** ({n.kind}{urgent_tag}, {m.state}) in `{m.thread.id}`"), ""]
    if limit is not None and len(body) > limit:
        return lines + _quote(body[:limit].rstrip() + "…") + ["", f"_Shortened. All of it: `{n.id}.md`_", ""]
    return lines + _quote(body) + [""]


def _line(cfg: Config, m: Message) -> str:
    return _tame(f"- {urgent.clock(cfg, m.note.created)}, {m.note.sender}: {m.note.summary} "
                 f"({m.state}, `{m.thread.id}`)")


def render(cfg: Config, found: List[Message]) -> str:
    """The page, without the time it was written, so an unchanged list gives the same text."""
    count = {s: sum(m.state == s for m in found) for s in STATES}
    lines = [f"# Messages ({count[NEW]} new, {count[FOLLOW_UP]} to follow up)", "", "## Latest", ""]
    lines += _entry(cfg, found[0]) if found else ["No messages yet.", ""]
    rest = found[1:]
    for title, state in (("Also new", NEW), ("Follow up", FOLLOW_UP)):
        items = [m for m in rest if m.state == state]
        if items:
            lines += [f"## {title} ({len(items)})", ""]
            for m in items[:PAGE_ENTRIES]:
                lines += _entry(cfg, m, PAGE_TEXT)
            if items[PAGE_ENTRIES:]:
                lines += [_line(cfg, m) for m in items[PAGE_ENTRIES:]] + [""]
    finished = [m for m in rest if m.state in (DONE, CLEARED)]
    if finished:
        shown = finished[:PAGE_FINISHED]
        lines += [f"## Done or cleared (latest {len(shown)} of {len(finished)})", ""]
        lines += [_line(cfg, m) for m in shown] + [""]
    lines.append("_Newest first. Flag a message follow-up, done or cleared in Agent Beacon. Switchboard rewrites this "
                 "page when a message or a flag changes; editing it does nothing. Threads already moved to `done/` "
                 "aren't here: `python switchboard.py messages --archived --state all` lists those too._")
    return "\n".join(lines) + "\n"


def write(cfg: Config, text: str, now: datetime) -> Path:
    target = cfg.board_path / "docs" / FILE_NAME
    return files.write_atomic(target, text + f"\nUpdated {urgent.clock(cfg, now)}.\n", overwrite=True)
