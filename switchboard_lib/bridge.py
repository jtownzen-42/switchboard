"""The Beacon bridge: watches the board and rings Agent Beacon when a new note needs the owner.

Rules (docs/SPEC.md has the full list):
  - Only notes whose `to` includes the owner ring. Agent-to-agent talk is silent.
  - Notes from the owner, or written by Beacon itself, never ring.
  - priority urgent -> red (rings anytime), at most once per thread per hour; a second
    urgent note in that hour rings yellow instead. blocker -> yellow. refund -> orange. sale -> green with a cha-ching.
    Anything else to the owner -> yellow.
  - Yellow is held during quiet hours and released when they end, minus threads closed
    and messages the owner answered, marked done or cleared meanwhile.
  - A note with `alert: yes` (posted with --alert, --color or --sound) rings with the colour and
    sound its sender chose, even if its kind is silent or it isn't addressed to the owner. The same
    limits apply: red and loud sounds (siren, urgent) at most once per thread per hour, and every
    colour but red waits out quiet hours. Unknown colours or sounds fall back to the usual ones.
  - `alert_rings: N` (1-10, --rings) makes it a timed beacon: Beacon rings N times, 30 seconds
    apart, stops if the owner dismisses or answers, then dismisses itself and logs it.
    `alert_escalate` retries it once, 10 minutes later, one colour higher (never red).
    While the owner is away (Beacon's tray), timed beacons are skipped unless red.
  - `alert_rings: until-pressed` rings every 30 seconds until the owner presses something. It is one
    alert, so it counts once against the red limit. It is never skipped: Beacon holds it while the
    owner is away.
  - Every alert for a note carries the board target, signed, so the owner's quick replies
    (Approve / Not now / On it / Later / Call me) and snoozes come back as signed notes.
    Its Open button goes to the agent's session (the note's `session` link, or the config's
    agent_sessions) when there is one, else to the note.
  - Alerts sent in one pass go out oldest note first, so the newest is the last to arrive.
  - Each note rings at most once. On its very first start the bridge remembers everything already
    on the board and rings for none of it.

The bridge also files notes dropped in inbox/ into their threads, and keeps docs/URGENT.md and
docs/MESSAGES.md up to date.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import addons, beacon, config, files, flags, heartbeat, messages, notes, posting, sounds, state, urgent
from .board import Board, BoardError, Thread, note_files
from .config import Config
from .notes import Note, NoteError

VERSION = 1
SETTLE_SECONDS = 5           # a file changed more recently than this may still be syncing
EMPTY_DROP_SECONDS = 600     # an empty inbox file gets this long to be filled in before it is rejected
FORGET_AFTER = timedelta(days=120)
DUE_GRACE = timedelta(hours=12)  # a due time missed by more than this (PC was off) is skipped, not rung
# Inbox files that are surely someone's note but can't be filed: the sender gets a reason, the file stays.
WRONG_TYPE_SUFFIXES = files.GOOGLE_NATIVE_SUFFIXES | {".txt", ".markdown"}
RED_LIMIT = timedelta(hours=1)  # one red ring per thread per hour; more urgent notes ring yellow
APPROVE_CHOICES = ["Approve", "Not now", "Call me"]   # a request or blocker: the owner can say yes
QUICK_CHOICES = ["On it", "Later", "Call me"]          # anything else: let the agent know it was seen
URGENT_CHOICES = ["Done", "On it", "Later", "Call me"]  # on the urgent list: Done takes it off

DUE_ID = "sb-due-"  # starts the alert id of a deadline reminder

log = logging.getLogger("switchboard.bridge")


@dataclass
class PassResult:
    rung: List[dict] = field(default_factory=list)
    held: List[dict] = field(default_factory=list)
    released: List[dict] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)     # held alerts dropped: closed or finished meanwhile
    filed: List[str] = field(default_factory=list)       # inbox drops filed into threads
    rejected: List[str] = field(default_factory=list)    # inbox drops moved to inbox/rejected/
    unreadable: List[str] = field(default_factory=list)  # drops of a type Switchboard can't file (Google Docs, .txt)
    waiting: List[str] = field(default_factory=list)     # notes that fail their check; retried each pass
    due: List[dict] = field(default_factory=list)        # reminders rung because their due time came
    skipped: List[str] = field(default_factory=list)     # timed beacons skipped: the owner is away
    baselined: int = 0
    board_error: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


# Colour per kind for a note to the owner. Kinds not listed (reply, update) stay silent.
# priority: urgent rings red whatever the kind.
RING_COLORS = {"request": "yellow", "approval": "yellow", "blocker": "yellow", "reopen": "yellow",
               "refund": "orange", "sale": "green", "close": "green"}

# Sound per kind when the sender didn't pick one. Kinds not listed get their colour's usual sound.
KIND_SOUNDS = {"sale": "cha-ching"}


def classify(note: Note, cfg: Config) -> Optional[str]:
    """The colour this note rings, or None to stay silent."""
    if note.sender == cfg.owner or note.fields.get("source") == notes.BEACON_SOURCE:
        return None
    if cfg.owner not in note.recipients:
        return None
    if note.priority == "urgent":
        return "red"
    return RING_COLORS.get(note.kind)


def ring_count(note: Note) -> int:
    """How many times a timed beacon rings (alert_rings), or 0 for any other alert."""
    value = note.fields.get("alert_rings", "")
    return int(value) if value.isdigit() and 1 <= int(value) <= notes.MAX_RINGS else 0


def rings_for(note: Note) -> str:
    """What Beacon gets as `rings`: "1" to "10", "until-pressed", or "" for an ordinary alert."""
    if note.fields.get("alert_rings") == notes.UNTIL_PRESSED:
        return notes.UNTIL_PRESSED
    return str(ring_count(note) or "")


def ring_style(note: Note, cfg: Config) -> Optional[Tuple[str, str, bool]]:
    """(colour, Beacon sound, chosen by the sender) for this note, or None to stay silent.

    With no alert fields this is exactly classify(). With them, the sender's colour and sound win;
    anything unknown falls back to what the note would ring anyway (yellow if it would be silent).
    """
    if note.sender == cfg.owner or note.fields.get("source") == notes.BEACON_SOURCE:
        return None
    usual = classify(note, cfg)
    kind_sound = KIND_SOUNDS.get(note.kind, "auto")
    if not note.wants_alert:
        return (usual, kind_sound, False) if usual else None
    color = (note.fields.get("alert_color") or "").strip().lower()
    if color not in beacon.COLORS:
        color = usual or "yellow"
    picked = sounds.clean_name(note.fields.get("alert_sound", ""))
    # No sound picked: the kind's sound (a sale still goes cha-ching). "default" picks the colour's tone.
    return color, sounds.beacon_name(picked) if picked else kind_sound, True


def alert_signing_text(thread: str, note_file: str, reply_to: str, message: str) -> str:
    """What board_sig covers. Agent Beacon checks it before writing the owner's click to the board,
    so a file dropped in Beacon's inbox by anything else can't point a click at the wrong request."""
    return f"switchboard-alert-v1\n{thread}\n{note_file}\n{reply_to}\n{message}\n"


def sign_alert(payload: dict, key: bytes) -> str:
    text = alert_signing_text(payload["board_thread"], payload["board_note"], payload["board_reply_to"], payload["message"])
    return notes.SIGNATURE_PREFIX + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def style_signing_text(alert_id: str, color: str, sound: str, rings: str, flags: str, message: str) -> str:
    """What alert_sig covers: the alert's id, colour, sound, ring count ('' for one), flags
    ('speak', 'escalate' or 'speak,escalate'; '' for none) and text. Beacon plays a sound file only
    when this checks out, so only the bridge (which applies the red/siren and quiet-hours limits)
    can choose one, and nobody can swap the colour or sound of an alert after it was signed."""
    return f"switchboard-alert-style-v1\n{alert_id}\n{color}\n{sound}\n{rings}\n{flags}\n{message}\n"


def sign_style(payload: dict, key: bytes) -> str:
    flags = ",".join(k for k in ("speak", "escalate") if payload.get(k))
    text = style_signing_text(payload["id"], payload["color"], payload["sound"], payload.get("rings", ""),
                              flags, payload["message"])
    return notes.SIGNATURE_PREFIX + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def choices_for(note: Note, cfg: Config) -> List[str]:
    """The buttons on a note's alert, whatever its colour: a question gets Approve and Not now."""
    if note.kind in ("request", "blocker"):
        return APPROVE_CHOICES
    return URGENT_CHOICES if urgent.is_urgent(note, cfg.owner) else QUICK_CHOICES


def alert_for(note: Note, color: str, cfg: Config, sound: str = "auto") -> dict:
    rest = note.body.strip().split("\n", 1)[1].strip() if "\n" in note.body.strip() else ""
    message = note.summary
    if rest:
        message += "\n" + " ".join(rest.split())[:240]
    message += f"\nThread: {note.thread}"
    if note.fields.get("session_id") and not note.fields.get("session"):
        message += f"\nSession: {note.fields['session_id']}"  # an app chat with no link: at least say which
    extra: Dict[str, str] = {}
    choices = None
    if note.path is not None:
        # The owner can answer from the tray. Beacon writes the answer back as a signed note.
        choices = choices_for(note, cfg)
        extra = {"board_thread": note.thread, "board_note": note.path.name,
                 "board_reply_to": note.sender, "board_in_reply_to": note.id}
    if note.fields.get("alert_speak") == "yes":
        extra["speak"] = "1"
    if note.fields.get("alert_escalate") == "yes" and ring_count(note):
        extra["escalate"] = "1"
    extra.update(created_field(note))
    session = note.fields.get("session") or cfg.agent_sessions.get(note.sender, "")
    open_path = session or (str(note.path) if note.path else "")
    payload = beacon.alert(alert_id=f"sb-{note.id}", color=color, agent=f"Switchboard: {note.sender}",
                           message=message, open_path=open_path,
                           choices=choices, extra=extra, sound=sound, rings=rings_for(note))
    return signed(payload, cfg)


def created_field(note: Note) -> Dict[str, str]:
    """When the note was written, for Beacon to show and sort by. Display only, so not signed."""
    return {"created": notes.iso(note.created, millis=True)} if note.created else {}


def signed(payload: dict, cfg: Config) -> dict:
    key = notes.load_key(cfg.beacon_key_path)
    if key is not None:
        if payload.get("choices"):
            payload["board_sig"] = sign_alert(payload, key)
        payload["alert_sig"] = sign_style(payload, key)
    return payload


class Bridge:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.board = Board(cfg)
        self.state_path = cfg.local_dir / "bridge_state.json"
        self.state_copy = cfg.local_dir / "bridge_state.copy.json"  # used only if the first one is damaged
        self.settle_seconds = SETTLE_SECONDS
        self._config_seen_mtime: Optional[float] = None
        self.addons = addons.Addons(cfg)
        self._pages: Dict[str, str] = {}  # what docs/URGENT.md and MESSAGES.md say; missing: write it again
        self._flag_marks: Dict[str, Tuple[int, int]] = {}  # the flag files those pages were made from
        self._unsent: List[dict] = []  # alerts Beacon's inbox wouldn't take yet; tried again every pass
        self._sent = 0  # alerts sent in this pass: numbers their file names, so Beacon lists them in this order

    def load_state(self) -> Optional[dict]:
        """What the bridge remembers, or None on its very first start. A file that is there but can't
        be opened raises (the next pass tries again): treating it as a first start would mark every
        new note as already seen, and those notes would never ring."""
        try:
            data = state.load_strict(self.state_path)
        except ValueError:
            log.error("%s is damaged, using the copy", self.state_path.name)
            data = state.load(self.state_copy, None)
        if isinstance(data, dict) and data.get("version") == VERSION:
            data.setdefault("seen", {})
            data.setdefault("held", [])
            data.setdefault("red", {})
            data.setdefault("broken", {})
            data.setdefault("due", {})
            data.setdefault("unsent", [])
            return data
        return None

    def run_once(self, now: Optional[datetime] = None, dry_run: bool = False) -> PassResult:
        now = now or datetime.now(timezone.utc)
        result = PassResult()
        st = self.load_state()
        first_run = st is None
        if st is None:
            st = {"version": VERSION, "seen": {}, "held": [], "red": {}, "broken": {}, "due": {},
                  "unsent": [], "started": notes.iso(now)}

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

        self._unsent = st["unsent"]
        self._sent = 0
        if not dry_run:
            waiting, self._unsent[:] = list(self._unsent), []
            for payload in waiting:
                self._deliver(payload, now, result.rung)
            self._file_inbox(now, result, st)

        seen: Dict[str, str] = st["seen"]
        new_notes = False
        outgoing: List[Tuple[dict, List[dict]]] = []  # alerts to send, and the result list each belongs in
        stamp = notes.iso(now)
        if first_run:
            for folder in self.board.thread_folders(include_done=True):
                for path in note_files(folder):
                    seen[path.stem] = stamp
                    result.baselined += 1
                    if not folder.parent == self.board.threads_dir:
                        continue
                    try:
                        self._remember_due(notes.read(path), st)
                    except OSError:
                        pass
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
                    problems = notes.check(note, self.cfg.known_names(), folder.name)
                    if problems:
                        # Not rung yet, and not forgotten: look again next pass, so it rings once fixed
                        # (for example after a new agent is added to the config). Log it once.
                        del seen[path.stem]
                        if path.stem not in st["broken"]:
                            log.warning("not ringing %s yet: %s", path.name, "; ".join(problems))
                        st["broken"][path.stem] = stamp
                        result.waiting.append(path.stem)
                        continue
                    st["broken"].pop(path.stem, None)
                    if note.created and now - note.created > FORGET_AFTER:
                        continue  # old news: its "seen" entry expired, or an old thread was reopened
                    new_notes = True
                    self._remember_due(note, st)
                    if not dry_run:
                        self.addons.fire("on_note", note)
                    style = ring_style(note, self.cfg)
                    if style is None:
                        continue
                    color, sound, chosen = style
                    away = heartbeat.owner_away(self.board, now) if ring_count(note) else None
                    if away is not None and color != "red":
                        result.skipped.append(note.id)
                        log.info("owner away until %s: timed beacon skipped: %s", notes.iso(away), note.id)
                        continue
                    if color == "red" or sound in sounds.LOUD:
                        last_red = notes.parse_time(st["red"].get(note.thread, ""))
                        if last_red and now - last_red < RED_LIMIT:
                            # keeps the tray trustworthy: no red or siren storms from one thread
                            if color == "red":
                                color = "yellow"
                            if sound in sounds.LOUD:
                                sound = "auto"
                            log.info("red or loud again within the hour, ringing %s: %s", color, note.id)
                        else:
                            st["red"][note.thread] = stamp
                    payload = alert_for(note, color, self.cfg, sound)
                    if payload.get("rings"):
                        log.info("rings: %s for %s", payload["rings"], note.id)
                    hold = color == "yellow" or (chosen and color != "red")
                    if hold and self.cfg.in_quiet_hours(now):
                        st["held"].append({"thread": note.thread, "note": note.id, "alert": payload})
                        result.held.append(payload)
                        log.info("holding %s for quiet hours: %s", color, note.id)
                    else:
                        outgoing.append((payload, result.rung))

        due_passed = self._ring_due(st, now, outgoing, result)

        if st["held"] and not self.cfg.in_quiet_hours(now):
            found = flags.Flags(self.board)
            for item in st["held"]:
                thread = self.board.get(item["thread"]) if item["thread"] else None
                if item["thread"] and (thread is None or thread.is_closed):
                    result.dropped.append(item["note"])
                    log.info("dropped held yellow, thread closed: %s", item["note"])
                elif thread is not None and self._finished(item, thread, found):
                    result.dropped.append(item["note"])
                    log.info("dropped held alert, the owner already finished it: %s", item["note"])
                else:
                    if thread is not None and "created" not in item["alert"]:  # held by a version that didn't send it
                        item["alert"].update(next((created_field(n) for n in thread.notes if n.id == item["note"]), {}))
                    outgoing.append((item["alert"], result.released))
            st["held"] = []

        # Oldest first: the newest message arrives last and ends up on top.
        outgoing.sort(key=lambda pair: (pair[0].get("created", ""), pair[0]["id"]))
        for payload, into in outgoing:
            self._send(payload, now, dry_run, into)

        for thread_id, when in list(st["red"].items()):
            parsed = notes.parse_time(when)
            if parsed is None or now - parsed >= RED_LIMIT:
                del st["red"][thread_id]

        cutoff = now - FORGET_AFTER
        for note_id, when in list(seen.items()):
            parsed = notes.parse_time(when)
            if parsed is None or parsed < cutoff:
                del seen[note_id]
        for note_id in list(st["broken"]):
            if note_id in seen:
                del st["broken"][note_id]

        if not dry_run:
            self._save(st, now)
            marks = self._read_flag_marks()
            if new_notes or due_passed or len(self._pages) < 2 or marks != self._flag_marks:
                self._write_pages(now, marks)
            self.addons.tick()
        return result

    # -- helpers

    def _remember_due(self, note: Note, st: dict) -> None:
        """Notes with a due time for the owner (or all) are kept until that time comes."""
        due = note.due
        if due is None or note.id in st["due"]:
            return
        if self.cfg.owner not in note.recipients and "all" not in note.recipients:
            return
        st["due"][note.id] = {"due": notes.iso(due), "thread": note.thread, "rung": ""}

    def _finished(self, item: dict, thread: Thread, found: flags.Flags) -> bool:
        """Did the owner finish a held alert's message before it could ring? On it, Later and Call me
        don't count, and clearing a message doesn't cancel its deadline."""
        note = next((n for n in thread.notes if n.id == item["note"]), None)
        if note is None:
            return False
        if item["alert"]["id"].startswith(DUE_ID):
            return urgent.settled(note, urgent.after(thread, note), self.cfg.owner, found)
        replies = messages.answers_in(thread, found.key).get(note.id, [])
        return messages.state_of(note, replies, found) in (flags.DONE, flags.CLEARED)

    def _read_flag_marks(self) -> Dict[str, Tuple[int, int]]:
        try:
            return flags.marks(self.board)
        except OSError:  # Drive is busy with the folder: look again next pass
            return self._flag_marks

    def _write_pages(self, now: datetime, marks: Dict[str, Tuple[int, int]]) -> None:
        """Keeps docs/URGENT.md and docs/MESSAGES.md current. Called only when something changed,
        reads the board once for both, and writes a page only when its text is different."""
        self._flag_marks = marks
        try:
            threads, found = self.board.threads(), flags.Flags(self.board)
            texts = {urgent: urgent.render(self.cfg, urgent.find(self.board, now, flags=found, threads=threads), now),
                     messages: messages.render(self.cfg, messages.collect(self.board, flags=found, threads=threads))}
        except OSError as e:
            log.warning("could not read the board for its pages, trying again next pass: %s", e)
            self._pages = {}
            return
        for page, text in texts.items():
            if text == self._pages.get(page.FILE_NAME):
                continue
            try:
                page.write(self.cfg, text, now)
                self._pages[page.FILE_NAME] = text
            except OSError as e:
                log.warning("could not write docs/%s, trying again next pass: %s", page.FILE_NAME, e)
                self._pages.pop(page.FILE_NAME, None)

    def _ring_due(self, st: dict, now: datetime, outgoing: List[Tuple[dict, List[dict]]], result: PassResult) -> bool:
        """Queues an alert for what is due. Returns True when a due time passed, so the urgent list changed."""
        passed = False
        for note_id, item in sorted(st["due"].items(), key=lambda kv: kv[1]["due"]):
            if item.get("rung"):
                continue
            due = notes.parse_time(item["due"])
            if due is None or due > now:
                continue
            item["rung"] = notes.iso(now)
            passed = True
            if now - due > DUE_GRACE:
                log.info("due time long past (PC off?), not ringing: %s", note_id)
                continue
            thread = self.board.get(item["thread"])
            if thread is None or thread.is_closed:
                log.info("due time came but the thread is closed, not ringing: %s", note_id)
                continue
            note = next((n for n in thread.notes if n.id == note_id), None)
            if note is None:
                continue
            if urgent.settled(note, urgent.after(thread, note), self.cfg.owner, flags.Flags(self.board)):
                log.info("due time came but it is already done, not ringing: %s", note_id)
                continue
            payload = self._due_alert(note, thread)
            if self.cfg.in_quiet_hours(now) and not self.cfg.due_rings_in_quiet_hours:
                st["held"].append({"thread": note.thread, "note": note.id, "alert": payload})
                result.held.append(payload)
                log.info("holding due reminder for quiet hours: %s", note_id)
            else:
                outgoing.append((payload, result.due))
                log.info("rings until pressed for due time: %s", note_id)
        cutoff = now - FORGET_AFTER
        for note_id, item in list(st["due"].items()):
            parsed = notes.parse_time(item["due"])
            if item.get("rung") and (parsed is None or parsed < cutoff):
                del st["due"][note_id]
        return passed

    def _due_alert(self, note: Note, thread) -> dict:
        """Red, and rings until the owner presses something. One alert per deadline."""
        title = thread.first.summary if thread.first else note.thread
        message = f"Due now: {note.summary}"
        if note.summary != title:
            message += f"\n({title})"
        rest = note.body.strip().split("\n", 1)[1].strip() if "\n" in note.body.strip() else ""
        if rest:
            message += "\n" + " ".join(rest.split())[:240]
        message += f"\nThread: {note.thread}"
        extra: Dict[str, str] = {}
        if note.path is not None:
            extra = {"board_thread": note.thread, "board_note": note.path.name,
                     "board_reply_to": note.sender, "board_in_reply_to": note.id}
        extra.update(created_field(note))
        payload = beacon.alert(alert_id=f"{DUE_ID}{note.id}", color="red",
                               agent=f"Switchboard reminder: {note.sender}", message=message,
                               open_path=str(note.path) if note.path else "",
                               choices=choices_for(note, self.cfg) if note.path else None, extra=extra, rings=notes.UNTIL_PRESSED)
        return signed(payload, self.cfg)

    def _send(self, payload: dict, now: datetime, dry_run: bool, into: List[dict]) -> None:
        if not dry_run and self.addons.working:
            payload = self._addon_ring(payload)
            if payload is None:
                return
        if dry_run:
            into.append(payload)
            log.info("would ring %s: %s", payload["color"], payload["id"])
        else:
            self._deliver(payload, now, into)

    def _deliver(self, payload: dict, now: datetime, into: List[dict]) -> None:
        """Writes the alert. If Beacon's inbox is locked it waits for the next pass, so one failed
        write neither loses this alert nor makes the others in the pass ring again."""
        try:
            beacon.send(self.cfg, payload, now, self._sent)
        except OSError as e:
            self._unsent.append(payload)
            log.warning("could not ring %s yet, trying again next pass: %s", payload["id"], e)
            return
        self._sent += 1
        into.append(payload)
        log.info("rang %s: %s", payload["color"], payload["id"])

    def _addon_ring(self, payload: dict) -> Optional[dict]:
        """Lets add-ons see an alert before it rings: they may keep it quiet (return False) or
        change its message, colour or sound. The alert is signed again after a change."""
        draft = dict(payload)
        if not self.addons.allow_ring(draft):
            log.info("an add-on kept this alert quiet: %s", payload["id"])
            return None
        changed = dict(payload)
        for key in ("message", "color", "sound"):
            if draft.get(key) != payload.get(key) and isinstance(draft.get(key), str):
                changed[key] = draft[key]
        if changed["color"] not in beacon.COLORS:
            changed["color"] = payload["color"]
        changed["message"] = beacon.plain(changed["message"])[:beacon.MAX_MESSAGE] or payload["message"]
        changed["sound"] = sounds.clean_name(changed["sound"]) or payload["sound"]
        if changed == payload:
            return payload
        key = notes.load_key(self.cfg.beacon_key_path)
        if key is not None:
            if "board_sig" in changed:
                changed["board_sig"] = sign_alert(changed, key)
            if "alert_sig" in changed:
                changed["alert_sig"] = sign_style(changed, key)
        log.info("an add-on changed this alert: %s", payload["id"])
        return changed

    def _too_fresh(self, path: Path, now: datetime) -> bool:
        """True if the file changed in the last few seconds (by the real clock); look again next pass."""
        if self.settle_seconds <= 0:
            # Windows can stamp a just-written file a few milliseconds ahead of time.time(),
            # so "age < 0" would wrongly hold it back.
            return False
        try:
            age = time.time() - path.stat().st_mtime
            return -self.settle_seconds <= age < self.settle_seconds  # far in the future: a wrong clock, not a fresh file
        except OSError:
            return True

    def _file_inbox(self, now: datetime, result: PassResult, st: dict) -> None:
        for path in files.visible_children(self.board.inbox):
            if not path.is_file() or self._too_fresh(path, now):
                continue
            if path.suffix.lower() != ".md":
                if path.suffix.lower() in WRONG_TYPE_SUFFIXES:
                    self._explain_wrong_type(path, now, result)
                continue
            if self._still_empty(path):
                continue
            try:
                note = posting.file_drop(self.board, path)
                result.filed.append(note.id)
                log.info("filed inbox drop %s into %s", path.name, note.thread)
            except NoteError as e:
                self._reject(path, str(e), now, result, st)
            except OSError as e:
                log.warning("could not file inbox drop %s yet: %s", path.name, e)

    def _still_empty(self, path: Path) -> bool:
        """True for an empty file young enough that its writer may still be filling it in."""
        try:
            info = path.stat()
        except OSError:
            return True
        return info.st_size == 0 and time.time() - info.st_mtime < EMPTY_DROP_SECONDS

    def _reject(self, path: Path, reason: str, now: datetime, result: PassResult, st: dict) -> None:
        """Moves a bad drop to inbox/rejected/. If it was meant for the owner, rings yellow, because
        otherwise nobody would tell them that a note to them never arrived."""
        try:
            for_owner = notes.addressed_to(path, self.cfg.owner)
            target = posting.reject_drop(self.board, path, reason, now)
        except OSError as e:
            log.warning("could not reject inbox drop %s yet: %s", path.name, e)
            return
        result.rejected.append(path.name)
        log.warning("rejected inbox drop %s: %s", path.name, reason)
        if not for_owner:
            return
        payload = beacon.alert(alert_id=f"sb-rejected-{target.stem}", color="yellow", agent="Switchboard",
                               message=f"A note to you couldn't be filed: {target.name}\nWhy: {reason[:200]}\n"
                                       "Open it to read it. Its sender needs to fix it and post it again.",
                               open_path=str(target))
        payload = signed(payload, self.cfg)
        if self.cfg.in_quiet_hours(now):
            st["held"].append({"thread": "", "note": target.stem, "alert": payload})
            result.held.append(payload)
        else:
            self._deliver(payload, now, result.rung)

    def _explain_wrong_type(self, path: Path, now: datetime, result: PassResult) -> None:
        """Says once, in inbox/rejected/, why this drop will never be filed. The file isn't touched."""
        reason = self.board.rejected / (path.name + ".err.txt")
        if reason.exists():
            return
        what = "a Google Doc" if files.is_google_native(path) else f"a {path.suffix} file"
        try:
            files.write_atomic(reason, f"Not filed {notes.iso(now)}: {path.name} is {what}, and nobody on the board "
                                       "was told about it.\n\nUpload the note again as a plain .md file (text/markdown, "
                                       "conversion to Google Docs turned off).\n")
        except OSError as e:
            log.warning("could not explain inbox drop %s yet: %s", path.name, e)
            return
        result.unreadable.append(path.name)
        log.warning("inbox drop %s can't be filed: it is %s", path.name, what)

    def _save(self, st: dict, now: datetime) -> None:
        st["last_pass"] = notes.iso(now)
        state.save(self.state_path, st)
        state.save(self.state_copy, st)

    def _config_mtime(self) -> Optional[float]:
        src = self.cfg.source_file
        try:
            return src.stat().st_mtime if src is not None else None
        except OSError:
            return None

    def _reload_config_if_changed(self) -> None:
        """Pick up config edits (a new agent, new colours) without restarting the bridge."""
        mtime = self._config_mtime()
        if mtime is None or mtime == self._config_seen_mtime:
            return
        if self._config_seen_mtime is None:
            self._config_seen_mtime = mtime
            return
        try:
            fresh = config.load(str(self.cfg.source_file))
        except Exception as e:  # keep the old config if the file is half-written or broken
            log.warning("config changed but could not be loaded, keeping the old one: %s", e)
            return
        self._config_seen_mtime = mtime
        if fresh.local_dir != self.cfg.local_dir or fresh.board_path != self.cfg.board_path:
            log.warning("config changed board or local folder; restart the bridge to use them")
            return
        self.cfg = fresh
        self.board = Board(fresh)
        self._pages = {}  # the owner or time zone may have changed
        self.addons.reload_if_changed(fresh)
        log.info("config reloaded from %s", fresh.source_file)

    def watch(self, interval: Optional[float] = None, stop: Callable[[], bool] = lambda: False) -> None:
        interval = interval or self.cfg.bridge_interval_seconds
        log.info("bridge watching %s every %ss", self.cfg.board_path, interval)
        while not stop():
            try:
                self._reload_config_if_changed()
                self.addons.reload_if_changed()
                self.run_once()
            except Exception:  # keep watching through Drive hiccups; the log has the details
                log.exception("bridge pass failed")
            time.sleep(interval)


# ------------------------------------------------------------------ one bridge at a time

class AlreadyRunning(Exception):
    pass


class SingleInstance:
    """One bridge per local folder. Holds an OS lock on a file, and on Windows also a named
    mutex, so a second bridge (another logon session, another Python) exits cleanly."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None
        self.mutex = None

    def _mutex_name(self) -> str:
        digest = hashlib.sha256(str(self.path.resolve()).lower().encode("utf-8")).hexdigest()[:16]
        return f"Local\\Switchboard-bridge-{digest}"

    def _take_mutex(self) -> None:
        if os.name != "nt":
            return
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, self._mutex_name())
        if not handle:
            return  # couldn't create one; the file lock still guards us
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: another bridge holds it
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            raise AlreadyRunning(f"another bridge already holds {self._mutex_name()}")
        self.mutex = handle

    def _drop_mutex(self) -> None:
        if self.mutex is not None:
            import ctypes
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.mutex))
            self.mutex = None

    def held_by_another(self) -> Optional[bool]:
        """True if a bridge is running on this local folder, without disturbing it.
        None if this PC can't tell."""
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenMutexW.restype = ctypes.c_void_p
            handle = kernel32.OpenMutexW(0x00100000, False, self._mutex_name())  # SYNCHRONIZE
            if handle:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
                return True
            return False if ctypes.get_last_error() == 2 else None  # 2: no such mutex
        if not self.path.exists():
            return False
        import fcntl
        try:
            with open(self.path, "a+b") as probe:
                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
            return False
        except OSError:
            return True

    def __enter__(self) -> "SingleInstance":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._take_mutex()
        self.handle = open(self.path, "a+b")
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
            self.handle = None
            self._drop_mutex()
            raise AlreadyRunning(f"another bridge already holds {self.path}") from None
        log.info("bridge started: pid %s, python %s", os.getpid(), sys.executable)
        try:
            state.save(self.path.with_name("bridge_process.json"),
                       {"pid": os.getpid(), "python": sys.executable,
                        "started": notes.iso(datetime.now(timezone.utc))})
        except OSError:
            pass  # only used by `status`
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
            self.handle = None
        self._drop_mutex()
