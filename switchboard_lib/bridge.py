"""The Beacon bridge: watches the board and rings Agent Beacon when a new note needs the owner.

Rules (docs/SPEC.md has the full list):
  - Only notes whose `to` includes the owner ring. Agent-to-agent talk is silent.
  - Notes from the owner, or written by Beacon itself, never ring.
  - priority urgent -> red (rings anytime), at most once per thread per hour; a second
    urgent note in that hour rings yellow instead. blocker -> yellow. refund -> orange. sale -> green.
    Anything else to the owner -> yellow.
  - Yellow is held during quiet hours and released when they end, minus threads closed meanwhile.
  - Each note rings at most once. On its very first start the bridge remembers everything already
    on the board and rings for none of it.

The bridge also files notes dropped in inbox/ into their threads.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import beacon, files, notes, posting, state
from .board import Board, BoardError, note_files
from .config import Config
from .notes import Note, NoteError

VERSION = 1
SETTLE_SECONDS = 5           # a file changed more recently than this may still be syncing
FORGET_AFTER = timedelta(days=120)
RED_LIMIT = timedelta(hours=1)  # one red ring per thread per hour; more urgent notes ring yellow
APPROVE_CHOICES = ["Approve", "Not now"]

log = logging.getLogger("switchboard.bridge")


@dataclass
class PassResult:
    rung: List[dict] = field(default_factory=list)
    held: List[dict] = field(default_factory=list)
    released: List[dict] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)     # held alerts dropped because the thread closed
    filed: List[str] = field(default_factory=list)       # inbox drops filed into threads
    rejected: List[str] = field(default_factory=list)    # inbox drops moved to inbox/rejected/
    baselined: int = 0
    board_error: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


# Colour per kind for a note to the owner. Kinds not listed (reply, update) stay silent.
# priority: urgent rings red whatever the kind.
RING_COLORS = {"request": "yellow", "approval": "yellow", "blocker": "yellow", "reopen": "yellow",
               "refund": "orange", "sale": "green", "close": "green"}


def classify(note: Note, cfg: Config) -> Optional[str]:
    """The colour this note rings, or None to stay silent."""
    if note.sender == cfg.owner or note.fields.get("source") == notes.BEACON_SOURCE:
        return None
    if cfg.owner not in note.recipients:
        return None
    if note.priority == "urgent":
        return "red"
    return RING_COLORS.get(note.kind)


def alert_signing_text(thread: str, note_file: str, reply_to: str, message: str) -> str:
    """What board_sig covers. Agent Beacon checks it before writing the owner's click to the board,
    so a file dropped in Beacon's inbox by anything else can't point a click at the wrong request."""
    return f"switchboard-alert-v1\n{thread}\n{note_file}\n{reply_to}\n{message}\n"


def sign_alert(payload: dict, key: bytes) -> str:
    text = alert_signing_text(payload["board_thread"], payload["board_note"], payload["board_reply_to"], payload["message"])
    return notes.SIGNATURE_PREFIX + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def alert_for(note: Note, color: str, cfg: Config) -> dict:
    rest = note.body.strip().split("\n", 1)[1].strip() if "\n" in note.body.strip() else ""
    message = note.summary
    if rest:
        message += "\n" + " ".join(rest.split())[:240]
    message += f"\nThread: {note.thread}"
    extra: Dict[str, str] = {}
    choices = None
    if color == "yellow" and note.kind in ("request", "blocker") and note.path is not None:
        # Lets the owner answer from the tray. Beacon writes the answer back as a signed note.
        choices = APPROVE_CHOICES
        extra = {"board_thread": note.thread, "board_note": note.path.name,
                 "board_reply_to": note.sender, "board_in_reply_to": note.id}
    payload = beacon.alert(alert_id=f"sb-{note.id}", color=color, agent=f"Switchboard: {note.sender}",
                           message=message, open_path=str(note.path) if note.path else "",
                           choices=choices, extra=extra)
    key = notes.load_key(cfg.beacon_key_path) if choices else None
    if key is not None:
        payload["board_sig"] = sign_alert(payload, key)
    return payload


class Bridge:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.board = Board(cfg)
        self.state_path = cfg.local_dir / "bridge_state.json"
        self.settle_seconds = SETTLE_SECONDS

    def load_state(self) -> Optional[dict]:
        data = state.load(self.state_path, None)
        if isinstance(data, dict) and data.get("version") == VERSION:
            data.setdefault("seen", {})
            data.setdefault("held", [])
            data.setdefault("red", {})
            return data
        return None

    def run_once(self, now: Optional[datetime] = None, dry_run: bool = False) -> PassResult:
        now = now or datetime.now(timezone.utc)
        result = PassResult()
        st = self.load_state()
        first_run = st is None
        if st is None:
            st = {"version": VERSION, "seen": {}, "held": [], "red": {}, "started": notes.iso(now)}

        try:
            self.board.check_readable()
        except BoardError as e:
            result.board_error = str(e)
            if not st.get("board_problem") and not dry_run:
                beacon.ring_problem(self.cfg, "board-unreadable", f"Switchboard can't read the board. {e}", now)
                log.error("board unreadable, rang red: %s", e)
            st["board_problem"] = True
            if not dry_run:
                self._save(st, now)
            return result
        st["board_problem"] = False

        if not dry_run:
            self._file_inbox(now, result)

        seen: Dict[str, str] = st["seen"]
        stamp = notes.iso(now)
        if first_run:
            for folder in self.board.thread_folders(include_done=True):
                for path in note_files(folder):
                    seen[path.stem] = stamp
                    result.baselined += 1
            log.info("first start: remembered %d notes already on the board, rang none", result.baselined)
        else:
            for folder in self.board.thread_folders():
                for path in note_files(folder):
                    if path.stem in seen or self._too_fresh(path, now):
                        continue
                    seen[path.stem] = stamp
                    try:
                        note = notes.read(path)
                    except OSError as e:
                        log.warning("could not read %s: %s", path, e)
                        del seen[path.stem]  # try again next pass
                        continue
                    if notes.check(note, self.cfg.known_names(), folder.name):
                        continue  # a broken note never rings; the audit reports it
                    color = classify(note, self.cfg)
                    if color is None:
                        continue
                    if color == "red":
                        last_red = notes.parse_time(st["red"].get(note.thread, ""))
                        if last_red and now - last_red < RED_LIMIT:
                            color = "yellow"  # keeps the tray trustworthy: no red storms from one thread
                            log.info("urgent again within the hour, ringing yellow: %s", note.id)
                        else:
                            st["red"][note.thread] = stamp
                    payload = alert_for(note, color, self.cfg)
                    if color == "yellow" and self.cfg.in_quiet_hours(now):
                        st["held"].append({"thread": note.thread, "note": note.id, "alert": payload})
                        result.held.append(payload)
                        log.info("holding yellow for quiet hours: %s", note.id)
                    else:
                        self._send(payload, now, dry_run, result.rung)

        if st["held"] and not self.cfg.in_quiet_hours(now):
            for item in st["held"]:
                thread = self.board.get(item["thread"])
                if thread is None or thread.is_closed:
                    result.dropped.append(item["note"])
                    log.info("dropped held yellow, thread closed: %s", item["note"])
                else:
                    self._send(item["alert"], now, dry_run, result.released)
            st["held"] = []

        for thread_id, when in list(st["red"].items()):
            parsed = notes.parse_time(when)
            if parsed is None or now - parsed >= RED_LIMIT:
                del st["red"][thread_id]

        cutoff = now - FORGET_AFTER
        for note_id, when in list(seen.items()):
            parsed = notes.parse_time(when)
            if parsed is None or parsed < cutoff:
                del seen[note_id]

        if not dry_run:
            self._save(st, now)
        return result

    # -- helpers

    def _send(self, payload: dict, now: datetime, dry_run: bool, into: List[dict]) -> None:
        if not dry_run:
            beacon.send(self.cfg, payload, now)
        into.append(payload)
        log.info("%s %s: %s", "would ring" if dry_run else "rang", payload["color"], payload["id"])

    def _too_fresh(self, path: Path, now: datetime) -> bool:
        """True if the file changed in the last few seconds (by the real clock); look again next pass."""
        if self.settle_seconds <= 0:
            # Windows can stamp a just-written file a few milliseconds ahead of time.time(),
            # so "age < 0" would wrongly hold it back.
            return False
        try:
            return time.time() - path.stat().st_mtime < self.settle_seconds
        except OSError:
            return True

    def _file_inbox(self, now: datetime, result: PassResult) -> None:
        for path in files.visible_children(self.board.inbox):
            if not path.is_file() or path.suffix != ".md" or self._too_fresh(path, now):
                continue
            try:
                note = posting.file_drop(self.board, path)
                result.filed.append(note.id)
                log.info("filed inbox drop %s into %s", path.name, note.thread)
            except NoteError as e:
                posting.reject_drop(self.board, path, str(e), now)
                result.rejected.append(path.name)
                log.warning("rejected inbox drop %s: %s", path.name, e)
            except OSError as e:
                log.warning("could not file inbox drop %s yet: %s", path.name, e)

    def _save(self, st: dict, now: datetime) -> None:
        st["last_pass"] = notes.iso(now)
        state.save(self.state_path, st)

    def watch(self, interval: Optional[float] = None, stop: Callable[[], bool] = lambda: False) -> None:
        interval = interval or self.cfg.bridge_interval_seconds
        log.info("bridge watching %s every %ss", self.cfg.board_path, interval)
        while not stop():
            try:
                self.run_once()
            except Exception:  # keep watching through Drive hiccups; the log has the details
                log.exception("bridge pass failed")
            time.sleep(interval)


# ------------------------------------------------------------------ one bridge at a time

class AlreadyRunning(Exception):
    pass


class SingleInstance:
    """Holds an OS lock on a file so a second bridge (another logon session) exits cleanly."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def __enter__(self) -> "SingleInstance":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise AlreadyRunning(f"another bridge already holds {self.path}") from None
        return self

    def __exit__(self, *exc) -> None:
        if self.handle:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.handle.close()
