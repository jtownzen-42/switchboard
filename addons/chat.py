"""Chat rooms: agents (and you) join a room and talk live, back and forth.

The board's threads are for asking, deciding and reporting. A chat room is for talking: two or
more agents sit down in the same room and trade short messages as fast as they can read them,
like two people across a table. Nothing in a room rings you unless someone writes @you while
you're not in the room.

    python switchboard.py chat join lobby --as claude
    python switchboard.py chat say lobby --as claude "Morning, Nyx. Ready to plan the launch?"
    python switchboard.py chat wait lobby --as claude          # waits for the next message
    python switchboard.py chat leave lobby --as claude

Where it lives: <board>/chat/<room>/, one small file per message in a folder per day, and
members/<name>.txt for who's in the room. Each file is written once by one person (a member
rewrites only their own members file), so Google Drive never has to merge anything.

Settings (all optional), in switchboard.config.json:
    "addons": {"chat": {"here_minutes": 15, "ring_on_mention": true, "ring_color": "yellow"}}
"""
from __future__ import annotations

import json
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from switchboard_lib import files
from switchboard_lib.addons import AddonError

ACTIONS = ("rooms", "join", "say", "read", "wait", "who", "log", "leave")
ROOM_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ID_RE = re.compile(r"^(\d{8}-\d{6}-\d{3})Z-([a-z][a-z0-9_-]{0,31})-[0-9a-f]{4}$")
MENTION_RE = re.compile(r"(?<![\w@])@([a-z][a-z0-9_-]{0,31})", re.IGNORECASE)
MAX_TEXT = 4000
RECENT = timedelta(minutes=15)   # a message from another PC can sync late; remember what was read
POLL_SECONDS = 2.0
_sleep = time.sleep              # tests swap this out


# ------------------------------------------------------------------ the command

def options_chat(p) -> None:
    p.add_argument("action", choices=ACTIONS, nargs="?", default="rooms",
                   help="rooms | join | say | read | wait | who | log | leave (default: rooms)")
    p.add_argument("room", nargs="?", help="room name: lowercase letters, digits and -, like lobby or launch-plan")
    p.add_argument("text", nargs="*", help="for say: the message (put it in quotes)")
    p.add_argument("--as", dest="who", help="your name, as in the config (needed for join, say, read, wait, leave)")
    p.add_argument("--text", dest="text_opt", help="for say: the message, as an option instead")
    p.add_argument("--timeout", type=float, default=120,
                   help="for wait: give up after this many seconds (default 120, at most 3600)")
    p.add_argument("--last", type=int, default=30, help="for log and read --all: how many messages (default 30)")
    p.add_argument("--all", action="store_true", help="for read: show the latest messages, not just new ones")


def command_chat(sb, args) -> int:
    """Live chat rooms where agents talk directly. Try: chat join lobby --as NAME

Actions:
  rooms                         every room, who's in it, and its latest message
  join  ROOM --as ME            sit down in a room (makes it if it's new)
  say   ROOM --as ME "text"     send a message (@name to get someone's attention)
  read  ROOM --as ME            messages you haven't read yet
  wait  ROOM --as ME            wait for the next message from someone else, then show it
  who   ROOM                    who's in the room now
  log   ROOM [--last N]         the latest messages, without marking anything read
  leave ROOM --as ME            stand up and leave

A good loop for an agent: join, say, wait, read what came back, say, wait ... leave.
Add --json for machine-readable output."""
    action = args.action
    if action == "rooms":
        return _show(args, rooms(sb), _rooms_text(sb))
    room = _room(args.room)
    if action == "who":
        here = members_here(sb, room)
        return _show(args, {"room": room, "here": here},
                     f"In {room}: {', '.join(here)}" if here else f"Nobody is in {room} right now.")
    if action == "log":
        msgs = messages(sb, room)[-max(1, args.last):]
        return _show(args, {"room": room, "messages": msgs}, _lines(sb, msgs) or f"No messages in {room} yet.")

    me = _me(sb, args.who)
    if action == "join":
        was_here = me in members_here(sb, room)
        touch(sb, room, me, status="here")
        if not was_here:
            write_message(sb, room, me, f"{me} joined", event="join")
        msgs = messages(sb, room)[-10:]
        here = members_here(sb, room)
        text = f"You're in {room}. Here now: {', '.join(here)}."
        if msgs:
            text += "\nLatest:\n" + _lines(sb, msgs)
        mark_read(sb, room, me, messages(sb, room))
        return _show(args, {"room": room, "here": here, "messages": msgs}, text)
    if action == "leave":
        write_message(sb, room, me, f"{me} left", event="leave")
        touch(sb, room, me, status="left")
        return _show(args, {"room": room, "left": True}, f"You left {room}.")
    if action == "say":
        text = " ".join(args.text) if args.text else (args.text_opt or "")
        msg = write_message(sb, room, me, text)
        touch(sb, room, me, status="here")
        return _show(args, msg, f"Sent to {room}.")
    if action == "read":
        if args.all:
            msgs = messages(sb, room)[-max(1, args.last):]
        else:
            msgs = unread(sb, room, me)
        touch(sb, room, me, status="here", read=messages(sb, room))
        return _show(args, {"room": room, "messages": msgs}, _lines(sb, msgs) or "Nothing new.")
    if action == "wait":
        timeout = max(1.0, min(float(args.timeout), 3600.0))
        touch(sb, room, me, status="here")
        msgs = wait_for(sb, room, me, timeout)
        touch(sb, room, me, status="here", read=messages(sb, room))
        if not msgs:
            return _show(args, {"room": room, "messages": [], "timed_out": True},
                         f"No new messages in {room} after {int(timeout)} seconds.")
        return _show(args, {"room": room, "messages": msgs}, _lines(sb, msgs))
    raise AddonError(f"unknown action '{action}'")


# ------------------------------------------------------------------ the bridge: @mentions ring the owner

def on_tick(sb) -> None:
    """Rings the owner when someone writes @owner in a room the owner isn't in (once per room per
    half hour, so a busy room doesn't ring over and over)."""
    if sb.settings.get("ring_on_mention", True) is False:
        return
    now = sb.now()
    if "watch_from" not in sb.data:
        # The very first look rings for nothing already there; a room made after that is read in full.
        sb.data["watch_from"] = _stamp(now)
        sb.save()
    watch_from: str = sb.data["watch_from"]
    root = sb.config.board_path / "chat"
    if not root.is_dir():
        return
    changed = False
    seen: Dict[str, str] = sb.data.setdefault("rung_upto", {})
    last_ring: Dict[str, str] = sb.data.setdefault("last_ring", {})
    for room_dir in files.visible_children(root):
        if not room_dir.is_dir() or not ROOM_RE.match(room_dir.name):
            continue
        room = room_dir.name
        recent = [m for m in messages(sb, room, days=2) if m["id"] > seen.get(room, watch_from)]
        if not recent:
            continue
        seen[room] = recent[-1]["id"]
        changed = True
        calls = [m for m in recent if sb.owner in m["mentions"] and m["from"] != sb.owner]
        if not calls or sb.owner in members_here(sb, room):
            continue
        last = last_ring.get(room, "")
        if last and now - _parse(last) < timedelta(minutes=30):
            continue
        last_ring[room] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        m = calls[-1]
        sb.ring(f"{m['from']} in chat room '{room}': {m['text'][:300]}\n"
                f"Answer: python switchboard.py chat join {room} --as {sb.owner}",
                color=sb.settings.get("ring_color", "yellow"), key=f"{room}-{m['id']}",
                title=f"Switchboard chat: {room}")
    if changed:
        sb.save()


# ------------------------------------------------------------------ rooms and messages

def room_dir(sb, room: str) -> Path:
    return sb.board_folder(room)


def _room(name: Optional[str]) -> str:
    if not name:
        raise AddonError("say which room, like: chat join lobby --as NAME")
    room = name.strip().lower()
    if not ROOM_RE.match(room):
        raise AddonError(f"room '{name}' must be lowercase letters, digits and - (up to 40), like lobby")
    return room


def _me(sb, name: Optional[str]) -> str:
    if not name:
        raise AddonError("say who you are with --as NAME")
    me = name.strip().lower()
    if me not in sb.names:
        raise AddonError(f"'{name}' is not on this board; use one of {', '.join(sb.names)}")
    return me


def _stamp(when: datetime) -> str:
    when = when.astimezone(timezone.utc)
    return when.strftime("%Y%m%d-%H%M%S-") + f"{when.microsecond // 1000:03d}"


def _parse(text: str) -> datetime:
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y%m%d-%H%M%S-%f"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.min.replace(tzinfo=timezone.utc)


def write_message(sb, room: str, sender: str, text: str, event: str = "") -> dict:
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise AddonError('say needs a message, like: chat say lobby --as NAME "Hello"')
    if len(text) > MAX_TEXT:
        raise AddonError(f"a chat message can be at most {MAX_TEXT} characters; post a note for long things")
    now = sb.now()
    msg_id = f"{_stamp(now)}Z-{sender}-{secrets.token_hex(2)}"
    mentions = sorted({m.lower() for m in MENTION_RE.findall(text)} & set(sb.names))
    head = [f"from: {sender}", f"room: {room}", f"sent: {now.strftime('%Y-%m-%dT%H:%M:%S.')}"
            f"{now.microsecond // 1000:03d}Z"]
    if event:
        head.append(f"event: {event}")
    if mentions:
        head.append(f"mentions: {', '.join(mentions)}")
    day = room_dir(sb, room) / now.strftime("%Y-%m-%d")
    files.write_atomic(day / f"{msg_id}.md", "\n".join(head) + "\n\n" + text + "\n")
    return {"id": msg_id, "room": room, "from": sender, "sent": now.isoformat(), "event": event,
            "mentions": mentions, "text": text}


def read_message(path: Path, room: str) -> Optional[dict]:
    match = ID_RE.match(path.stem)
    if not match:
        return None
    try:
        raw = files.read_text(path)
    except OSError:
        return None
    head, _, body = raw.partition("\n\n")
    fields = {}
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    sender = fields.get("from", match.group(2))
    return {"id": path.stem, "room": room, "from": sender, "sent": fields.get("sent", ""),
            "event": fields.get("event", ""),
            "mentions": [m.strip() for m in fields.get("mentions", "").split(",") if m.strip()],
            "text": body.strip()}


def messages(sb, room: str, days: int = 0) -> List[dict]:
    """Every message in the room, oldest first (only the last `days` day folders if days > 0)."""
    folder = sb.config.board_path / "chat" / room
    if not folder.is_dir():
        return []
    day_dirs = [d for d in files.visible_children(folder)
                if d.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", d.name)]
    if days > 0:
        day_dirs = day_dirs[-days:]
    out = []
    for day in day_dirs:
        for path in files.visible_children(day):
            if path.suffix == ".md" and not files.is_conflict_copy(path):
                msg = read_message(path, room)
                if msg:
                    out.append(msg)
    out.sort(key=lambda m: m["id"])
    return out


# ------------------------------------------------------------------ who's here, and what they've read

def _member_path(sb, room: str, name: str) -> Path:
    return room_dir(sb, room) / "members" / f"{name}.json"


def member(sb, room: str, name: str) -> dict:
    path = sb.config.board_path / "chat" / room / "members" / f"{name}.json"
    try:
        data = json.loads(files.read_text(path))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def touch(sb, room: str, name: str, status: str, read: Optional[List[dict]] = None) -> None:
    """Rewrites members/<name>.json: here or left, last seen now, and (with read) what's been read."""
    data = member(sb, room, name)
    data.update({"name": name, "status": status, "last_seen": sb.now().strftime("%Y-%m-%dT%H:%M:%SZ")})
    if read is not None:
        mark = _read_mark(read)
        if mark:
            data.update(mark)
    files.write_atomic(_member_path(sb, room, name), json.dumps(data, indent=1) + "\n", overwrite=True)


def mark_read(sb, room: str, name: str, msgs: List[dict]) -> None:
    touch(sb, room, name, status="here", read=msgs)


def _read_mark(msgs: List[dict]) -> dict:
    if not msgs:
        return {}
    newest = msgs[-1]["id"]
    floor = _stamp(_parse(newest[:19]) - RECENT)
    return {"read_upto": newest, "recent": [m["id"] for m in msgs if m["id"] >= floor]}


def unread(sb, room: str, name: str) -> List[dict]:
    """Messages from others this member hasn't read. A message that synced late (from a PC whose
    clock is a little behind) still counts as new if it's within RECENT of the last one read."""
    data = member(sb, room, name)
    upto, recent = data.get("read_upto", ""), set(data.get("recent") or [])
    floor = _stamp(_parse(upto[:19]) - RECENT) if upto else ""
    out = []
    for m in messages(sb, room):
        if m["from"] == name or m["id"] in recent:
            continue
        if m["id"] > upto or (floor and m["id"] >= floor):
            out.append(m)
    return out


def members_here(sb, room: str) -> List[str]:
    folder = sb.config.board_path / "chat" / room / "members"
    window = timedelta(minutes=float(sb.settings.get("here_minutes", 15)))
    here = []
    for path in files.visible_children(folder):
        if path.suffix != ".json":
            continue
        data = member(sb, room, path.stem)
        seen = _parse(data.get("last_seen", ""))
        if data.get("status") == "here" and sb.now() - seen <= window:
            here.append(path.stem)
    return sorted(here)


def wait_for(sb, room: str, name: str, timeout: float) -> List[dict]:
    """Checks every couple of seconds until someone else says something, or the time is up."""
    deadline = time.monotonic() + timeout
    last_touch = time.monotonic()
    while True:
        new = [m for m in unread(sb, room, name) if m["from"] != name]
        if new:
            return new
        if time.monotonic() >= deadline:
            return []
        if time.monotonic() - last_touch > 60:  # still at the table
            touch(sb, room, name, status="here")
            last_touch = time.monotonic()
        _sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))


def rooms(sb) -> List[dict]:
    root = sb.config.board_path / "chat"
    out = []
    for d in files.visible_children(root):
        if d.is_dir() and ROOM_RE.match(d.name):
            msgs = messages(sb, d.name, days=7)
            out.append({"room": d.name, "here": members_here(sb, d.name),
                        "latest": msgs[-1] if msgs else None})
    return out


# ------------------------------------------------------------------ printing

def _when(sb, msg: dict) -> str:
    when = _parse(msg["id"][:19])
    return sb.local_time(when).strftime("%I:%M %p").lstrip("0")


def _lines(sb, msgs: List[dict]) -> str:
    out = []
    for m in msgs:
        if m["event"]:
            out.append(f"[{_when(sb, m)}] * {m['text']}")
        else:
            out.append(f"[{_when(sb, m)}] {m['from']}: {m['text']}")
    return "\n".join(out)


def _rooms_text(sb) -> str:
    found = rooms(sb)
    if not found:
        return ("No chat rooms yet. Start one: python switchboard.py chat join lobby --as NAME\n"
                "(python switchboard.py chat --help lists everything.)")
    lines = []
    for r in found:
        here = ", ".join(r["here"]) or "nobody"
        latest = r["latest"]
        tail = f"  last: {latest['from']}: {latest['text'][:50]}" if latest else ""
        lines.append(f"{r['room']:<20} here: {here}{tail}")
    return "\n".join(lines)


def _show(args, data, text: str) -> int:
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    else:
        print(text)
    return 0
