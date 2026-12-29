"""`switchboard.py audit`: a read-only health check of the board.

It never changes the board. With --ring it may ring Beacon yellow, at most once a day, and only
when something needs the owner.
"""
from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from . import beacon, files, flags, heartbeat, notes, state
from .board import Board, BoardError, note_files
from .config import Config

INBOX_GRACE = timedelta(minutes=10)   # a drop older than this means the bridge isn't filing
CLOSED_GRACE = timedelta(days=1)
# How Drive for desktop shows files converted to Google Docs, Sheets or Slides. Switchboard can't read them.
GOOGLE_DOC_SUFFIXES = files.GOOGLE_NATIVE_SUFFIXES      # closed threads get a day before "not moved" is reported

# Shown in this order, with these plain names.
CATEGORIES = {
    "unreadable": "Board can't be read",
    "bad_note": "Notes with missing or bad fields",
    "fake_owner": "Notes that claim to be the owner's answer but aren't signed by Beacon",
    "bad_flag": "Message flags that don't count (not signed by Beacon, or damaged)",
    "duplicate": "Duplicates",
    "broken_link": "Broken thread links",
    "conflict": "Google Drive conflict copies",
    "google_doc": "Google Docs instead of plain Markdown",
    "stale": "Open threads with no activity",
    "not_moved": "Closed threads not moved to done/",
    "inbox": "Inbox drops not filed",
    "quiet_agent": "Agents gone quiet",
}


@dataclass
class Issue:
    category: str
    where: str
    detail: str

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def run(cfg: Config, now: Optional[datetime] = None) -> List[Issue]:
    now = now or datetime.now(timezone.utc)
    board = Board(cfg)
    try:
        board.check_readable()
    except BoardError as e:
        return [Issue("unreadable", str(cfg.board_path), str(e))]

    issues: List[Issue] = []
    key = notes.load_key(cfg.beacon_key_path)
    rel = lambda p: str(Path(p).relative_to(board.root)).replace("\\", "/")
    names = cfg.known_names()

    note_places: Dict[str, List[str]] = defaultdict(list)
    thread_places: Dict[str, List[str]] = defaultdict(list)
    last_seen: Dict[str, datetime] = {}

    for folder in board.thread_folders(include_done=True):
        thread_places[folder.name].append(rel(folder))
        thread = board.load_thread(folder)
        ids = {n.id for n in thread.notes}
        if not thread.notes:
            issues.append(Issue("broken_link", rel(folder), "thread folder has no notes"))
        for extra in files.visible_children(folder):
            if extra.is_dir() or (extra.suffix != ".md" and not files.is_conflict_copy(extra)):
                issues.append(Issue("broken_link", rel(extra), "not a note; thread folders hold only .md notes"))
        for note in thread.notes:
            where = rel(note.path)
            note_places[note.path.stem].append(where)
            problems = notes.check(note, names, folder.name)
            if problems:
                issues.append(Issue("bad_note", where, "; ".join(problems)))
            if notes.claims_beacon(note) and not notes.is_owner_reply(note, key):
                why = "no Beacon key on this computer" if key is None else "signature missing or wrong"
                issues.append(Issue("fake_owner", where, f"not a verified Beacon note ({why})"))
            reply_to = note.fields.get("in_reply_to")
            if reply_to and reply_to not in ids:
                issues.append(Issue("broken_link", where, f"in_reply_to {reply_to} is not in this thread"))
            if note.created and note.sender:
                last_seen[note.sender] = max(note.created, last_seen.get(note.sender, note.created))

        activity = thread.last_activity()
        if not thread.archived and not thread.is_closed and activity:
            idle = now - activity
            if idle > timedelta(days=cfg.stale_days):
                issues.append(Issue("stale", rel(folder),
                                    f"open, last note {idle.days} days ago from {thread.last.sender} "
                                    f"to {thread.last.fields.get('to', '')}: close it or nudge it"))
        if not thread.archived and thread.is_closed:
            closed = thread.closed_at()
            if closed and now - closed > CLOSED_GRACE:
                issues.append(Issue("not_moved", rel(folder), "closed over a day ago; run: switchboard.py tidy --apply"))

    for note_id, places in note_places.items():
        if len(places) > 1:
            issues.append(Issue("duplicate", places[0], f"note id also at {', '.join(places[1:])}"))
    for thread_id, places in thread_places.items():
        if len(places) > 1:
            issues.append(Issue("duplicate", places[0], f"thread also at {', '.join(places[1:])}"))

    for path in walk_visible(board.root):
        if files.is_conflict_copy(path):
            issues.append(Issue("conflict", rel(path), "compare it with the original, keep one, delete the other"))
        if path.suffix.lower() in GOOGLE_DOC_SUFFIXES:
            issues.append(Issue("google_doc", rel(path), "Drive converted this to a Google Doc; save it as a plain .md file"))

    # Without the key no flag can be checked, so there is nothing to say about any one of them.
    try:
        flag_files = list(files.visible_children(flags.folder(board))) if key is not None else []
    except OSError:  # Drive is busy with the folder: the next audit looks again
        flag_files = []
    for path in flag_files:
        if path.suffix != ".txt" or files.is_conflict_copy(path):
            continue
        try:
            good = flags.parse(files.read_text(path), path.stem, cfg.owner, key) is not None
        except UnicodeDecodeError:
            good = False
        except OSError:  # Drive is busy with it: the next audit looks again
            continue
        if not good:
            issues.append(Issue("bad_flag", rel(path), "ignored, so its message still shows; press the flag again in Agent Beacon"))

    for path in files.visible_children(board.inbox):
        if path.is_file() and now.timestamp() - path.stat().st_mtime > INBOX_GRACE.total_seconds():
            issues.append(Issue("inbox", rel(path), "waiting over 10 minutes; is the bridge running?"))
    for path in files.visible_children(board.rejected):
        if path.is_file() and not path.name.endswith(".err.txt"):
            issues.append(Issue("inbox", rel(path), "rejected; see the .err.txt beside it, fix and drop again"))

    for agent, when_beat in heartbeat.read_all(board, now).items():
        last_seen[agent] = max(when_beat, last_seen.get(agent, when_beat))
    for agent, hours in cfg.expected_heartbeat_hours.items():
        seen = last_seen.get(agent)
        if seen is None or now - seen > timedelta(hours=hours):
            when = (f"last post or check-in {cfg.local(seen).strftime('%b %d %I:%M %p').replace(' 0', ' ')}"
                    if seen else "no post or check-in on the board yet")
            issues.append(Issue("quiet_agent", agent, f"{when}; expected at least every {hours:g} hours"))

    order = list(CATEGORIES)
    issues.sort(key=lambda i: (order.index(i.category), i.where))
    return issues


def walk_visible(root: Path):
    """Every file under root, skipping hidden files and folders (and not following links)."""
    for here, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if not name.startswith("."):
                yield Path(here) / name


def summary(issues: List[Issue]) -> str:
    if not issues:
        return "All clear. Nothing on the board needs you."
    counts: Dict[str, int] = defaultdict(int)
    for issue in issues:
        counts[issue.category] += 1
    head = f"{len(issues)} thing{'s' if len(issues) != 1 else ''} need{'' if len(issues) != 1 else 's'} you: "
    return head + ", ".join(f"{n} {CATEGORIES[c].lower()}" for c, n in counts.items()) + "."


def report(issues: List[Issue]) -> str:
    lines = [summary(issues)]
    current = None
    for issue in issues:
        if issue.category != current:
            current = issue.category
            lines += ["", CATEGORIES[current] + ":"]
        lines.append(f"  - {issue.where}: {issue.detail}")
    return "\n".join(lines)


def record(cfg: Config, issues: List[Issue], now: Optional[datetime] = None) -> None:
    """Notes when the audit last ran (shown by `status`) without ringing."""
    now = now or datetime.now(timezone.utc)
    path = cfg.local_dir / "audit_state.json"
    st = state.load(path, {})
    st.update(last_run=notes.iso(now), issues=len(issues))
    state.save(path, st)


def ring_if_needed(cfg: Config, issues: List[Issue], now: Optional[datetime] = None) -> bool:
    """Rings yellow at most once per local day when there are issues. Returns True if it rang."""
    now = now or datetime.now(timezone.utc)
    path = cfg.local_dir / "audit_state.json"
    st = state.load(path, {})
    today = cfg.local(now).strftime("%Y-%m-%d")
    st.update(last_run=notes.iso(now), issues=len(issues))
    rang = False
    if issues and st.get("last_ring_day") != today:
        unreadable = any(i.category == "unreadable" for i in issues)
        payload = beacon.alert(alert_id=f"switchboard-audit-{today}", color="red" if unreadable else "yellow",
                               agent="Switchboard audit",
                               message=summary(issues) + "\nRun: python switchboard.py audit")
        try:
            rang = beacon.send(cfg, payload, now) is not None
        except OSError:
            rang = False
        if rang:
            st["last_ring_day"] = today
    state.save(path, st)
    return rang
