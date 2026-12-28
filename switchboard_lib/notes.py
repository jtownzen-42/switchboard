"""The note format: one Markdown file per post, with a short header on top.

    ---
    id: 20261201-213012Z-nyx-request-a1f3
    thread: 20261201-ship-ebook
    from: nyx
    to: jason
    kind: request
    priority: normal
    created: 2026-12-01T21:30:12.000Z
    ---
    Ship the ebook to Gumroad today?

docs/SPEC.md is the full description. This module parses, checks and writes notes.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

KINDS = ("request", "reply", "approval", "update", "blocker", "sale", "refund", "close", "reopen")
PRIORITIES = ("low", "normal", "urgent")
REQUIRED = ("id", "thread", "from", "to", "kind", "priority", "created")
OPTIONAL = ("in_reply_to", "due", "session", "session_id", "alert", "alert_color", "alert_sound", "alert_rings", "alert_speak",
            "alert_escalate", "source", "signature")
FIELD_ORDER = REQUIRED + OPTIONAL

BEACON_SOURCE = "agent-beacon-tray"
SIGNATURE_PREFIX = "hmac-sha256:"
MAX_BODY_BYTES = 20_000

THREAD_RE = re.compile(r"^\d{8}-[a-z0-9]+(?:-[a-z0-9]+)*$")
NOTE_ID_RE = re.compile(r"^\d{8}-\d{6}Z-[a-z][a-z0-9_-]{0,31}-[a-z]+-[0-9a-f]{4}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
ALERT_WORD_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")  # alert_color / alert_sound values
MAX_THREAD_LEN = 80
# The agent's own chat link: https, or a desktop-app link from this short list (Agent Beacon opens
# only these too), so a note can never point the Open button at some other program.
APP_SCHEMES = ("grokbot",)
SESSION_RE = re.compile(r"^(?:https://[^\s<>\"]{1,292}|(?:" + "|".join(APP_SCHEMES) + r")://[A-Za-z0-9/?=&._~%:-]{1,300})$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")  # an app's chat id when it has no link (Muse)
MAX_RINGS = 10  # a timed beacon rings at most this many times, then dismisses itself
UNTIL_PRESSED = "until-pressed"  # alert_rings value: ring every 30 seconds until the owner presses something


class NoteError(ValueError):
    """A note broke a rule. The message is one plain sentence saying which."""


@dataclass
class Note:
    fields: Dict[str, str]
    body: str
    path: Optional[Path] = None
    problems: List[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.fields.get("id", "")

    @property
    def thread(self) -> str:
        return self.fields.get("thread", "")

    @property
    def sender(self) -> str:
        return self.fields.get("from", "")

    @property
    def kind(self) -> str:
        return self.fields.get("kind", "")

    @property
    def priority(self) -> str:
        return self.fields.get("priority", "")

    @property
    def recipients(self) -> List[str]:
        return [n.strip() for n in self.fields.get("to", "").split(",") if n.strip()]

    @property
    def created(self) -> Optional[datetime]:
        return parse_time(self.fields.get("created", ""))

    @property
    def due(self) -> Optional[datetime]:
        return parse_time(self.fields.get("due", ""))

    @property
    def wants_alert(self) -> bool:
        """The sender asked for a Beacon ring (--alert, --color or --sound)."""
        return any(self.fields.get(k) for k in ("alert", "alert_color", "alert_sound", "alert_rings", "alert_speak",
                                                "alert_escalate"))

    @property
    def summary(self) -> str:
        """The first non-blank body line, without Markdown heading marks."""
        for line in self.body.splitlines():
            text = line.strip().lstrip("#").strip()
            if text:
                return text[:200]
        return ""

    def sort_key(self) -> tuple:
        when = self.created
        return (when.timestamp() if when else 0.0, self.id)

    def to_dict(self) -> dict:
        out = dict(self.fields)
        out["body"] = self.body
        out["summary"] = self.summary
        if self.path:
            out["path"] = str(self.path)
        if self.problems:
            out["problems"] = list(self.problems)
        return out


# ------------------------------------------------------------------ reading

def parse(text: str, path: Optional[Path] = None) -> Note:
    """Reads a note. Never raises: a broken header gives a Note with .problems filled in."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return Note({}, text, path, ["the file does not start with a '---' header line"])
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return Note({}, text, path, ["the header has no closing '---' line"])
    fields: Dict[str, str] = {}
    problems: List[str] = []
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        key = key.strip().lower()
        if not sep or not re.fullmatch(r"[a-z_]+", key):
            problems.append(f"header line '{line.strip()[:40]}' is not 'key: value'")
            continue
        if key in fields:
            problems.append(f"header field '{key}' appears twice")
            continue
        fields[key] = value.strip()
    body = "\n".join(lines[end + 1:]).strip("\n")
    return Note(fields, body, path, problems)


def read(path: Path) -> Note:
    """Reads a note file. One that isn't UTF-8 text comes back with a problem instead of raising, so
    a single odd file (PowerShell's > writes UTF-16) can't stop everything else on the board."""
    from . import files
    try:
        return parse(files.read_text(path), path)
    except UnicodeDecodeError:
        return Note({}, "", path, ["the file is not UTF-8 text; save it again as UTF-8"])


def addressed_to(path: Path, name: str) -> bool:
    """True if a note that failed its checks still has a `to:` line naming `name`."""
    from . import files
    data = files.read_bytes(path)
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="replace")
    found = re.search(r"^[ \t]*to[ \t]*:(.*)$", text, re.MULTILINE | re.IGNORECASE)  # as loose as parse()
    return bool(found) and name in [n.strip().lower() for n in found.group(1).split(",")]


def parse_time(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None


# ------------------------------------------------------------------ checking

def check(note: Note, known_names: List[str], folder_thread: Optional[str] = None) -> List[str]:
    """Every rule the note breaks, as plain sentences. An empty list means the note is good."""
    f = note.fields
    problems = list(note.problems)
    for key in REQUIRED:
        if not f.get(key):
            problems.append(f"missing '{key}'")
    for key in f:
        if key not in FIELD_ORDER:
            problems.append(f"unknown field '{key}'")
    if f.get("id") and not NOTE_ID_RE.match(f["id"]):
        problems.append(f"id '{f['id']}' is not like 20261201-213012Z-nyx-request-a1f3")
    if f.get("thread") and not valid_thread_id(f["thread"]):
        problems.append(f"thread '{f['thread']}' is not like 20261201-ship-ebook")
    if folder_thread and f.get("thread") and f["thread"] != folder_thread:
        problems.append(f"thread '{f['thread']}' does not match its folder '{folder_thread}'")
    if f.get("from") and f["from"] not in known_names:
        problems.append(f"from '{f['from']}' is not the owner or a configured agent")
    for name in note.recipients:
        if name != "all" and name not in known_names:
            problems.append(f"to '{name}' is not the owner, a configured agent, or 'all'")
    if f.get("kind") and f["kind"] not in KINDS:
        problems.append(f"kind '{f['kind']}' is not one of {', '.join(KINDS)}")
    if f.get("priority") and f["priority"] not in PRIORITIES:
        problems.append(f"priority '{f['priority']}' is not one of {', '.join(PRIORITIES)}")
    if f.get("created") and parse_time(f["created"]) is None:
        problems.append(f"created '{f['created']}' is not an ISO time with a zone, like 2026-12-01T21:30:12Z")
    if f.get("in_reply_to") and not NOTE_ID_RE.match(f["in_reply_to"]):
        problems.append(f"in_reply_to '{f['in_reply_to']}' is not a note id")
    if f.get("due") and parse_time(f["due"]) is None:
        problems.append(f"due '{f['due']}' is not an ISO time with a zone, like 2026-12-04T14:00:00Z")
    if f.get("alert") and f["alert"] != "yes":
        problems.append(f"alert '{f['alert']}' may only be 'yes'")
    for key in ("alert_color", "alert_sound"):
        if f.get(key) and not ALERT_WORD_RE.match(f[key]):
            problems.append(f"{key} '{f[key][:40]}' must be a plain name like purple or cha-ching")
    if f.get("alert_rings") and f["alert_rings"] not in [str(n) for n in range(1, MAX_RINGS + 1)] + [UNTIL_PRESSED]:
        problems.append(f"alert_rings '{f['alert_rings'][:20]}' must be a whole number from 1 to {MAX_RINGS}, "
                        f"or {UNTIL_PRESSED}")
    for key in ("alert_speak", "alert_escalate"):
        if f.get(key) and f[key] != "yes":
            problems.append(f"{key} '{f[key][:20]}' may only be 'yes'")
    if f.get("alert_escalate") and not f.get("alert_rings"):
        problems.append("alert_escalate needs alert_rings (it retries a timed beacon nobody answered)")
    if f.get("alert_escalate") and f.get("alert_rings") == UNTIL_PRESSED:
        problems.append(f"alert_escalate doesn't go with alert_rings: {UNTIL_PRESSED} (it never stops, so there is no retry)")
    if f.get("session") and not valid_session(f["session"]):
        problems.append("session must be one https:// link or app link (" + ", ".join(s + "://" for s in APP_SCHEMES)
                        + "), no spaces, at most 300 characters")
    if f.get("session_id") and not SESSION_ID_RE.match(f["session_id"]):
        problems.append("session_id must be letters, digits, '.', '_', ':' or '-' (at most 100)")
    if f.get("source") and f["source"] != BEACON_SOURCE:
        problems.append(f"source may only be '{BEACON_SOURCE}'")
    if note.path is not None and f.get("id") and note.path.name != f["id"] + ".md":
        problems.append(f"file name '{note.path.name}' does not match id '{f['id']}'")
    if not note.body.strip():
        problems.append("the body is empty")
    if len(note.body.encode("utf-8")) > MAX_BODY_BYTES:
        problems.append(f"the body is over {MAX_BODY_BYTES // 1000} KB")
    return problems


def valid_session(link: str) -> bool:
    """An https link, or an app link with a listed scheme and plain characters (no '..')."""
    return bool(SESSION_RE.match(link)) and (link.startswith("https://") or ".." not in link)


def valid_thread_id(value: str) -> bool:
    return bool(THREAD_RE.match(value)) and len(value) <= MAX_THREAD_LEN


# ------------------------------------------------------------------ owner replies from Beacon

def is_owner_reply(note: Note, key: Optional[bytes]) -> bool:
    """True only for a note Agent Beacon wrote and signed when the owner clicked a button."""
    return note.fields.get("source") == BEACON_SOURCE and key is not None and signature_ok(note, key)


HOLDING_RE = re.compile(r'^\S+ (?:pressed "(?:On it|Later|Call me)"|snoozed this alert) on Agent Beacon\b')


def is_holding_reply(note: Note) -> bool:
    """Beacon's note that the owner saw an alert but hasn't finished with it (On it, Later, Call me
    or a snooze). It grants nothing, so it isn't an answer: what it replies to is still open."""
    return note.fields.get("source") == BEACON_SOURCE and note.kind == "reply" and bool(HOLDING_RE.match(note.summary))


def claims_beacon(note: Note) -> bool:
    return note.fields.get("source") == BEACON_SOURCE or note.kind == "approval"


def signing_text(note: Note) -> str:
    """What the signature covers: the whole note as rendered, minus the signature line."""
    fields = {k: v for k, v in note.fields.items() if k != "signature"}
    return render(Note(fields, note.body))


def sign(note: Note, key: bytes) -> str:
    digest = hmac.new(key, signing_text(note).encode("utf-8"), hashlib.sha256).hexdigest()
    return SIGNATURE_PREFIX + digest


def signature_ok(note: Note, key: bytes) -> bool:
    given = note.fields.get("signature", "")
    return bool(given) and hmac.compare_digest(given, sign(note, key))


def load_key(path: Optional[Path]) -> Optional[bytes]:
    """The shared Beacon key (hex text in a local file), or None if there is none yet."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text.encode("ascii") if re.fullmatch(r"[0-9a-f]{64}", text) else None


# ------------------------------------------------------------------ writing

def render(note: Note) -> str:
    lines = ["---"]
    for key in FIELD_ORDER:
        if note.fields.get(key):
            lines.append(f"{key}: {note.fields[key]}")
    for key, value in note.fields.items():  # keep anything unexpected visible rather than dropping it
        if key not in FIELD_ORDER and value:
            lines.append(f"{key}: {value}")
    lines.append("---")
    return "\n".join(lines) + "\n" + note.body.strip("\n") + "\n"


def new_id(sender: str, kind: str, when: datetime) -> str:
    stamp = when.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    return f"{stamp}-{sender}-{kind}-{secrets.token_hex(2)}"


def iso(when: datetime, millis: bool = False) -> str:
    """UTC time as text. Notes use milliseconds so two notes in the same second still sort correctly."""
    when = when.astimezone(timezone.utc)
    if millis:
        return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(title: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:limit].rstrip("-")
    return slug or "thread"


def build(*, thread: str, sender: str, to: List[str], kind: str, body: str, when: datetime,
          priority: str = "normal", in_reply_to: str = "", due: Optional[datetime] = None,
          alert: Optional[Dict[str, str]] = None, session: str = "") -> Note:
    fields = {
        "id": new_id(sender, kind, when),
        "thread": thread,
        "from": sender,
        "to": ", ".join(to),
        "kind": kind,
        "priority": priority,
        "created": iso(when, millis=True),
    }
    if in_reply_to:
        fields["in_reply_to"] = in_reply_to
    if due is not None:
        fields["due"] = iso(due)
    if session:
        fields["session"] = session
    if alert:
        # The sender's own ring: {"color": ..., "sound": ...}, either may be empty.
        fields["alert"] = "yes"
        if alert.get("color"):
            fields["alert_color"] = alert["color"]
        if alert.get("sound"):
            fields["alert_sound"] = alert["sound"]
        if alert.get("rings"):
            fields["alert_rings"] = str(alert["rings"])
        for key in ("speak", "escalate"):
            if alert.get(key):
                fields[f"alert_{key}"] = "yes"
    return Note(fields, body.strip("\n"))
