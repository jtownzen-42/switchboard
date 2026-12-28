"""Adding notes to the board: post, reply, close, reopen, and filing notes dropped in inbox/.

Each function checks every rule first and writes nothing if one fails (raising NoteError).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from . import files, notes
from .board import Board, Thread
from .notes import Note, NoteError

log = logging.getLogger("switchboard.posting")

# Only Agent Beacon writes approvals (and it signs them); close and reopen have their own commands.
CLI_KINDS = tuple(k for k in notes.KINDS if k not in ("approval", "close", "reopen"))


def _now(now: Optional[datetime]) -> datetime:
    return now or datetime.now(timezone.utc)


def _check_or_raise(board: Board, note: Note, folder_thread: str) -> None:
    problems = notes.check(note, board.cfg.known_names(), folder_thread)
    if problems:
        raise NoteError("; ".join(problems))


def _recipients(to: List[str]) -> List[str]:
    names = []
    for item in to:
        names += [n.strip().lower() for n in item.split(",") if n.strip()]
    if not names:
        raise NoteError("say who the note is to (--to)")
    return names


def post(board: Board, *, sender: str, to: List[str], kind: str, title: str, body: str = "",
         priority: str = "normal", due: Optional[datetime] = None, now: Optional[datetime] = None,
         alert: Optional[Dict[str, str]] = None, session: str = "") -> Note:
    """Starts a new thread. The title becomes the first line of the first note."""
    now = _now(now)
    if kind not in CLI_KINDS:
        raise NoteError(f"kind '{kind}' can't start a thread; use one of {', '.join(CLI_KINDS)}")
    title = " ".join(title.split())
    if not title:
        raise NoteError("give the thread a title (--title)")
    text = f"# {title}\n\n{body.strip()}" if body.strip() else f"# {title}"
    thread_id = board.new_thread_id(title, now)
    note = notes.build(thread=thread_id, sender=sender.lower(), to=_recipients(to), kind=kind,
                       body=text, when=now, priority=priority, due=due, alert=alert, session=session)
    _check_or_raise(board, note, thread_id)
    board.write_note(note, board.threads_dir / thread_id)
    return note


def reply(board: Board, thread_id: str, *, sender: str, to: List[str], kind: str = "reply", body: str,
          priority: str = "normal", in_reply_to: str = "", due: Optional[datetime] = None,
          now: Optional[datetime] = None, alert: Optional[Dict[str, str]] = None, session: str = "") -> Note:
    if kind not in CLI_KINDS:
        raise NoteError(f"kind '{kind}' can't be used in a reply; use one of {', '.join(CLI_KINDS)}"
                        " (close and reopen have their own commands)")
    thread = _open_thread(board, thread_id)
    return _add(board, thread, sender=sender, to=_recipients(to), kind=kind, body=body,
                priority=priority, in_reply_to=in_reply_to, due=due, now=now, alert=alert, session=session)


def close(board: Board, thread_id: str, *, sender: str, body: str = "", now: Optional[datetime] = None) -> Note:
    sender = sender.lower()
    thread = _open_thread(board, thread_id)
    author = thread.first.sender if thread.first else ""
    if not board.cfg.can_close(sender, author):
        who = [board.cfg.owner] + ([board.cfg.lead_agent] if board.cfg.lead_agent else [])
        if board.cfg.author_can_close and author:
            who.append(f"the thread's author ({author})")
        raise NoteError(f"only {', '.join(who[:-1])} or {who[-1]} can close this thread" if len(who) > 1
                        else f"only {who[0]} can close this thread")
    to = _participants(thread, sender)
    return _add(board, thread, sender=sender, to=to, kind="close", body=body or "Closed.", now=now)


def reopen(board: Board, thread_id: str, *, sender: str, body: str = "", now: Optional[datetime] = None) -> Note:
    """Opens a closed thread again. A thread tidy already moved to done/ comes back to threads/."""
    sender = sender.lower()
    if not board.cfg.can_close(sender):
        raise NoteError(f"only {board.cfg.owner}" + (f" or {board.cfg.lead_agent}" if board.cfg.lead_agent else "")
                        + " can reopen a thread")
    thread = board.get(thread_id)
    if thread is None:
        raise NoteError(f"no thread '{thread_id}'")
    if not thread.is_closed:
        raise NoteError(f"thread '{thread_id}' is already open")
    if thread.archived:
        target = board.threads_dir / thread.id
        files.move(thread.folder, target)
        thread = board.load_thread(target)
    to = _participants(thread, sender)
    return _add(board, thread, sender=sender, to=to, kind="reopen", body=body or "Reopened.", now=now)


def _participants(thread: Thread, sender: str) -> List[str]:
    """Everyone who wrote in or was written to in the thread, except the sender (or 'all')."""
    names = {n.sender for n in thread.notes} | {r for n in thread.notes for r in n.recipients}
    return sorted(names - {sender, "all", ""}) or ["all"]


def _open_thread(board: Board, thread_id: str) -> Thread:
    thread = board.get(thread_id)
    if thread is None:
        raise NoteError(f"no thread '{thread_id}' (see: python switchboard.py list)")
    if thread.is_closed:
        raise NoteError(f"thread '{thread_id}' is closed; the owner or lead agent can reopen it first")
    return thread


def _add(board: Board, thread: Thread, *, sender: str, to: List[str], kind: str, body: str,
         priority: str = "normal", in_reply_to: str = "", due: Optional[datetime] = None,
         now: Optional[datetime] = None, alert: Optional[Dict[str, str]] = None, session: str = "") -> Note:
    if in_reply_to and in_reply_to not in {n.id for n in thread.notes}:
        raise NoteError(f"in_reply_to '{in_reply_to}' is not a note in thread '{thread.id}'")
    note = notes.build(thread=thread.id, sender=sender.lower(), to=to, kind=kind, body=body,
                       when=_now(now), priority=priority, in_reply_to=in_reply_to, due=due, alert=alert, session=session)
    _check_or_raise(board, note, thread.id)
    board.write_note(note, thread.folder)
    return note


# ------------------------------------------------------------------ inbox drops

def file_drop(board: Board, path: Path) -> Note:
    """Checks a note an agent dropped in inbox/ and moves it into its thread folder.

    A drop with a new thread id (any kind but reply) creates the thread folder.
    Raises NoteError (with every problem) if the note can't be filed.
    """
    note = notes.read(path)
    note.path = None  # a dropped file may have any name; it is renamed to <id>.md when filed
    problems = notes.check(note, board.cfg.known_names())
    if notes.claims_beacon(note):
        problems.append("only Agent Beacon writes approvals or 'source: agent-beacon-tray' notes")
    thread = board.get(note.thread) if notes.valid_thread_id(note.thread) else None
    if note.kind in ("close", "reopen"):
        author = thread.first.sender if thread and thread.first and note.kind == "close" else ""
        if not board.cfg.can_close(note.sender, author):
            problems.append(f"'{note.sender}' may not {note.kind} this thread")
    if problems:
        raise NoteError("; ".join(problems))
    if thread is None:
        if note.kind not in CLI_KINDS or note.kind == "reply":
            raise NoteError(f"thread '{note.thread}' does not exist (a reply can't start a thread)")
        folder = board.threads_dir / note.thread
    else:
        if thread.archived or (thread.is_closed and note.kind != "reopen"):
            raise NoteError(f"thread '{note.thread}' is closed")
        if note.id in {n.id for n in thread.notes}:
            raise NoteError(f"thread '{note.thread}' already has a note with id '{note.id}'")
        folder = thread.folder
    files.move(path, folder / f"{note.id}.md")
    note.path = folder / f"{note.id}.md"
    return note


def reject_drop(board: Board, path: Path, reason: str, now: Optional[datetime] = None) -> Path:
    """Moves a bad drop to inbox/rejected/ with <name>.err.txt beside it saying why."""
    now = _now(now)
    target = board.rejected / path.name
    if target.exists():
        target = board.rejected / f"{path.stem}-{now.strftime('%Y%m%d%H%M%S')}{path.suffix}"
    files.move(path, target)
    try:
        files.write_atomic(target.with_name(target.name + ".err.txt"),
                           f"Rejected {notes.iso(now)}: {reason}\n\nFix the note and drop it in inbox/ again.\n",
                           overwrite=True)
    except OSError as e:  # the drop has already moved, so the caller must still hear it was rejected
        log.warning("could not write the reason beside %s: %s", target.name, e)
    return target
