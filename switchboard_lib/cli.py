"""The `switchboard.py` command line. Each command is one small function near the bottom.

Exit codes: 0 worked, 1 something needs attention (audit found issues, a step failed),
2 refused (a bad note or bad input; the reason is printed on one line).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import __version__, addons, beacon, config, forms, heartbeat, messages, notes, posting, sounds, urgent
from .board import Board, BoardError
from .flags import Flags

OK, ATTENTION, REFUSED = 0, 1, 2


class Refused(Exception):
    """Stops a command with exit code 2 and a one-line reason."""


# ------------------------------------------------------------------ output helpers

def emit(args: argparse.Namespace, data: object, text: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    else:
        print(text)


def ago(when: Optional[datetime], now: Optional[datetime] = None) -> str:
    if when is None:
        return "?"
    seconds = ((now or datetime.now(timezone.utc)) - when).total_seconds()
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return "just now"


def read_body(args: argparse.Namespace) -> str:
    if getattr(args, "body", None):
        return args.body
    if getattr(args, "body_file", None) == "-":
        return sys.stdin.read()  # only when asked: an agent's shell may have a stdin that never ends
    if getattr(args, "body_file", None):
        return Path(args.body_file).read_text(encoding="utf-8-sig")
    return ""


def count(text: str) -> int:
    """An argparse type: a whole number, 1 or more."""
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"'{text}' is not a whole number, 1 or more")
    return int(text)


def open_board(args: argparse.Namespace) -> Board:
    cfg = config.load(args.config)
    board = Board(cfg)
    board.check_readable()
    return board


# ------------------------------------------------------------------ board commands

def due_from(args: argparse.Namespace, cfg: config.Config) -> Optional[datetime]:
    """--due as a UTC time, or None. Refuses text it can't read and times already past."""
    text = getattr(args, "due", None)
    if not text:
        return None
    when = cfg.parse_when(text)
    if when is None:
        raise Refused(f"--due '{text}' is not a time; use like 2026-12-04 08:00 or 2026-12-04 8:00 AM "
                      f"(board clock, {cfg.timezone or 'this PC'}) or 2026-12-04T14:00:00Z")
    if when < datetime.now(timezone.utc) - timedelta(minutes=1):
        raise Refused(f"--due {text} is already past")
    return when


def alert_from(args: argparse.Namespace, cfg: config.Config) -> Optional[Dict[str, str]]:
    """--alert / --color / --sound as note fields, or None when the agent gave none of them.
    An unknown sound is allowed (Beacon falls back to the usual one) but gets a warning."""
    color = getattr(args, "color", None) or ""
    raw_sound = getattr(args, "sound", None) or ""
    rings = getattr(args, "rings", None)
    speak, escalate = getattr(args, "speak", False), getattr(args, "escalate", False)
    if escalate and rings == notes.UNTIL_PRESSED:
        raise Refused(f"--escalate doesn't go with --rings {notes.UNTIL_PRESSED} (it never stops, so there is no retry)")
    if escalate and not rings:
        raise Refused("--escalate goes with --rings (it retries a timed beacon nobody answered)")
    if not (getattr(args, "alert", False) or color or raw_sound or rings or speak):
        return None
    sound = sounds.clean_name(raw_sound)
    if raw_sound and not sound:
        raise Refused(f"--sound '{raw_sound}' is not a sound name; use letters, digits, - or _ "
                      "(see: python switchboard.py sounds)")
    if sound == "auto":
        sound = "default"
    if sound and not sounds.known(cfg, sound):
        print(f"Note: no sound called '{sound}' on this PC (see: python switchboard.py sounds); "
              "Beacon will play the usual sound unless the owner adds it.", file=sys.stderr)
    if rings and rings != notes.UNTIL_PRESSED and color != "red":
        board = Board(cfg)
        away = heartbeat.owner_away(board)
        if away is not None:
            print(f"Note: {cfg.owner} is away until {cfg.local(away).strftime('%I:%M %p').lstrip('0')} "
                  "(Agent Beacon's tray), so this timed beacon will not ring. The note is still posted.",
                  file=sys.stderr)
    return {"color": color, "sound": sound, "rings": str(rings) if rings else "",
            "speak": "yes" if speak else "", "escalate": "yes" if escalate else ""}


def session_from(args: argparse.Namespace, cfg: config.Config) -> str:
    link = (getattr(args, "session", None) or "").strip()
    if link and not notes.valid_session(link):
        raise Refused(f"--session must be one https:// link or app link ({', '.join(s + '://' for s in notes.APP_SCHEMES)}), "
                      f"like your chat's address (got '{link[:60]}')")
    return link


def cmd_post(args: argparse.Namespace) -> int:
    board = open_board(args)
    kind, body = args.kind, read_body(args)
    if args.form:
        form = forms.get(args.form)
        kind, body = form.kind, forms.fill(form, forms.parse_fields(args.field), body)
    elif args.field:
        raise Refused("--field goes with --form (see: python switchboard.py forms)")
    note = posting.post(board, sender=args.sender, to=args.to, kind=kind, title=args.title,
                        body=body, priority=args.priority, due=due_from(args, board.cfg),
                        alert=alert_from(args, board.cfg), session=session_from(args, board.cfg))
    emit(args, note.to_dict(), f"Posted {note.id}\nThread: {note.thread}")
    return OK


def cmd_reply(args: argparse.Namespace) -> int:
    board = open_board(args)
    body = read_body(args)
    if not body.strip():
        raise Refused("the reply needs a body (--body, or --body-file)")
    note = posting.reply(board, args.thread, sender=args.sender, to=args.to, kind=args.kind, body=body,
                         priority=args.priority, in_reply_to=args.in_reply_to or "",
                         due=due_from(args, board.cfg), alert=alert_from(args, board.cfg),
                         session=session_from(args, board.cfg))
    emit(args, note.to_dict(), f"Replied {note.id}\nThread: {note.thread}")
    return OK


def cmd_close(args: argparse.Namespace) -> int:
    board = open_board(args)
    note = posting.close(board, args.thread, sender=args.sender, body=args.note or "")
    emit(args, note.to_dict(), f"Closed {note.thread} ({note.id}). Tidy will move it to done/.")
    return OK


def cmd_reopen(args: argparse.Namespace) -> int:
    board = open_board(args)
    note = posting.reopen(board, args.thread, sender=args.sender, body=args.note or "")
    emit(args, note.to_dict(), f"Reopened {note.thread} ({note.id}).")
    return OK


def cmd_list(args: argparse.Namespace) -> int:
    board = open_board(args)
    threads = board.threads(include_done=args.which == "all")
    if args.which == "open":
        threads = [t for t in threads if not t.is_closed]
    elif args.which == "closed":
        threads = [t for t in threads if t.is_closed]
    if args.to:
        threads = [t for t in threads if t.last and args.to.lower() in t.last.recipients]
    if args.sender:
        threads = [t for t in threads if any(n.sender == args.sender.lower() for n in t.notes)]
    threads.sort(key=lambda t: t.last_activity() or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    lines = []
    now = datetime.now(timezone.utc)
    for t in threads:
        last = t.last
        who = f"{last.sender} -> {last.fields.get('to', '')}" if last else "empty"
        due = t.next_due(now) if not t.is_closed else None
        when = f"  [due {board.cfg.local(due.due).strftime('%a %b %d %I:%M %p').replace(' 0', ' ')}]" if due else ""
        lines.append(f"{t.id:<42} {t.state:<6} {ago(t.last_activity()):>9}  {who}  {t.title[:50]}{when}")
    text = "\n".join(lines) if lines else f"No {args.which} threads."
    emit(args, [t.to_dict() for t in threads], text)
    return OK


def cmd_urgent(args: argparse.Namespace) -> int:
    board = open_board(args)
    now = datetime.now(timezone.utc)
    items = urgent.find(board, now)
    lines = [f"{len(items)} urgent and open" + (":" if items else ".")]
    lines += [f"  {urgent.line(board.cfg, i, now)}  [{i.thread.id}]" for i in items]
    emit(args, [i.to_dict(now) for i in items], "\n".join(lines))
    return OK


def cmd_messages(args: argparse.Namespace) -> int:
    board = open_board(args)
    flags = Flags(board)
    everything = messages.collect(board, everyone=True, archived=args.archived, flags=flags)
    states = messages.STATES if args.state == "all" else (args.state,) if args.state else messages.OPEN_STATES
    in_scope = [m for m in everything if m.to_owner or args.everyone]
    matching = [m for m in in_scope if m.state in states]
    shown = matching[:args.limit]
    # Say what is left out, so a filter never makes a message look missing.
    hidden = {"over_limit": len(matching) - len(shown), "between_agents": len(everything) - len(in_scope),
              **{s: sum(m.state == s for m in in_scope) for s in messages.STATES if s not in states}}
    lines = [f"{len(shown)} message{'s' if len(shown) != 1 else ''} ({', '.join(states)})"
             + (", newest first:" if shown else ".")]
    for m in shown:
        n = m.note
        who = n.sender if m.to_owner else f"{n.sender} -> {n.fields.get('to', '')}"
        tag = " URGENT" if n.priority == "urgent" else ""
        lines.append(f"  {m.state:<9} {urgent.clock(board.cfg, n.created):<21} {who}{tag}: {n.summary}  [{m.thread.id}]")
        if args.full:
            lines += [f"      {line}".rstrip() for line in n.body.strip().splitlines()] + [""]
    notes_out = [f"{hidden['over_limit']} older (--limit {len(matching)})"] if hidden["over_limit"] else []
    notes_out += [f"{hidden[s]} {s} (--state {s})" for s in messages.STATES if hidden.get(s)]
    if hidden["between_agents"]:
        notes_out.append(f"{hidden['between_agents']} between agents (--everyone)")
    lines.append("Not shown: " + ("; ".join(notes_out) if notes_out else "none")
                 + ("." if args.archived else ". Threads already in done/ aren't counted (--archived)."))
    if flags.key is None:
        lines.append("No Beacon key on this computer, so the owner's flags and button presses can't be checked here.")
    emit(args, {"messages": [m.to_dict() for m in shown], "hidden": hidden, "archived_included": args.archived,
                "flags_checked": flags.key is not None}, "\n".join(lines))
    return OK


def cmd_waiting(args: argparse.Namespace) -> int:
    board = open_board(args)
    name = (args.who or board.cfg.owner).lower()
    if name not in board.cfg.known_names():
        raise Refused(f"'{name}' is not the owner or a configured agent")
    found = []
    for thread in board.threads():
        note = thread.waiting_on(name)
        if note is not None:
            found.append((thread, note))
    found.sort(key=lambda pair: pair[1].sort_key())  # longest waiting first
    lines = [f"{len(found)} thread{'s' if len(found) != 1 else ''} waiting on {name}"
             + (", longest waiting first:" if found else ".")]
    for thread, note in found:
        tag = " URGENT" if note.priority == "urgent" else ""
        lines.append(f"  {ago(note.created):>9}  {note.sender:<8} {note.kind:<8}{tag}  {thread.id}  {note.summary[:60]}")
    data = [{"thread": t.id, "title": t.title, "waiting_since": n.fields.get("created", ""), "note": n.to_dict()}
            for t, n in found]
    emit(args, data, "\n".join(lines))
    return OK


def cmd_template(args: argparse.Namespace) -> int:
    """Prints a complete, valid note to fill in and drop in inbox/ (for agents without Python)."""
    from datetime import datetime, timezone
    board = open_board(args)
    now = datetime.now(timezone.utc)
    kind, details = args.kind, "Write the details here."
    if args.form:
        form = forms.get(args.form)
        kind, details = form.kind, forms.blank(form)
    if args.thread:
        if board.get(args.thread) is None:
            raise Refused(f"no thread '{args.thread}'")
        thread, body = args.thread, details if args.form else "Write your note here."
    else:
        if kind == "reply":
            raise Refused("a reply goes in an existing thread; give --thread")
        title = " ".join((args.title or "").split()) or "One line saying what this is about"
        thread, body = board.new_thread_id(title, now), f"# {title}\n\n{details}"
    note = notes.build(thread=thread, sender=args.sender.lower(), to=posting._recipients(args.to),
                       kind=kind, body=body, when=now, priority=args.priority, due=due_from(args, board.cfg),
                       alert=alert_from(args, board.cfg), session=session_from(args, board.cfg))
    problems = notes.check(note, board.cfg.known_names(), thread)
    if problems:
        raise Refused("; ".join(problems))
    name = f"{note.id}.md"
    text = notes.render(note)
    emit(args, {"file_name": name, "text": text},
         f"Save as inbox/{name} (write it as .{name} first, then rename):\n\n{text}")
    return OK


def cmd_heartbeat(args: argparse.Namespace) -> int:
    board = open_board(args)
    path = heartbeat.beat(board, args.sender, args.note or "")
    emit(args, {"agent": args.sender.lower(), "file": str(path)}, f"Checked in: {path}")
    return OK


def cmd_alive(args: argparse.Namespace) -> int:
    board = open_board(args)
    now = datetime.now(timezone.utc)
    rows = heartbeat.activity(board, now)
    lines, data = [], []
    for agent, row in rows.items():
        hours = board.cfg.expected_heartbeat_hours.get(agent)
        quiet = bool(hours) and (row["last_seen"] is None or (now - row["last_seen"]).total_seconds() > hours * 3600)
        lines.append(f"  {agent:<10} seen {ago(row['last_seen'], now):>9}   post {ago(row['last_post'], now):>9}   "
                     f"check-in {ago(row['last_checkin'], now):>9}{'   QUIET' if quiet else ''}"
                     + (f"   ({row['note'][:50]})" if row["note"] else ""))
        data.append({"agent": agent, "quiet": quiet, "note": row["note"],
                     **{k: notes.iso(row[k]) if row[k] else "" for k in ("last_seen", "last_post", "last_checkin")}})
    emit(args, data, "Agents (? = never):\n" + "\n".join(lines))
    return ATTENTION if any(d["quiet"] for d in data) else OK


def cmd_digest(args: argparse.Namespace) -> int:
    from . import digest
    cfg = config.load(args.config)
    d = digest.build(cfg)
    data = d.to_dict()
    if args.send:
        path = digest.write(cfg, d)
        data.update(file=str(path) if path else "", rang=digest.send(cfg, d, path))
    emit(args, data, digest.render(cfg, d).rstrip()
         + (f"\n\nWrote {data['file']}" + (" and rang Beacon." if data["rang"] else " (no ring: already today, or nothing to say).")
            if args.send else ""))
    return ATTENTION if d.needs_owner() else OK


def cmd_forms(args: argparse.Namespace) -> int:
    data = [{"name": f.name, "kind": f.kind, "use": f.use,
             "fields": [{"key": k, "hint": h, "required": r} for k, h, r in f.fields]} for f in forms.FORMS.values()]
    emit(args, data, forms.describe() + "\n\nExample: python switchboard.py post --from nova --to alex --form approval "
         "--title \"Publish the ebook at $9?\" --field price=$9 --field link=https://... --field deadline=Friday")
    return OK


def cmd_away(args: argparse.Namespace) -> int:
    board = open_board(args)
    away = heartbeat.owner_away(board)
    owner = board.cfg.owner
    if away is None:
        emit(args, {"owner": owner, "away": False, "until": ""}, f"{owner} is not marked away.")
    else:
        when = board.cfg.local(away).strftime("%I:%M %p").lstrip("0")
        emit(args, {"owner": owner, "away": True, "until": notes.iso(away)},
             f"{owner} is away until {when} (set on Agent Beacon's tray). Timed beacons (--rings) are "
             "skipped until then; other alerts wait on Beacon. Red still rings.")
    return OK


def cmd_sounds(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    found = sounds.available(cfg)
    folder = sounds.sounds_dir(cfg)
    lines = ["Sounds for --sound (Beacon plays the colour's usual sound for any other name):", ""]
    for s in found:
        if s.source == "built-in":
            lines.append(f"  {s.name:<12} built in   {s.about}")
        else:
            note = f"NOT PLAYABLE: {s.problem}" if s.problem else f"{s.seconds:g} s" + (f", {s.about}" if s.about else "")
            lines.append(f"  {s.name:<12} your file  {note}")
    lines.append("")
    if folder is None:
        lines.append("Your own sounds: set sounds_dir in the config to Agent Beacon's sounds folder.")
    elif not folder.is_dir():
        lines.append(f"Your own sounds: make the folder {folder} and drop .wav files in it (under 3 s).")
    else:
        lines.append(f"Your own sounds: drop a .wav (under 3 s) in {folder}; its name without .wav is the sound name.")
    lines.append("Colours for --color: " + ", ".join(beacon.COLORS))
    lines.append("Example: python switchboard.py reply <thread> --from nyx --to jason --body \"Sold one!\" "
                 "--color green --sound cha-ching")
    emit(args, {"sounds": [s.to_dict() for s in found], "folder": str(folder) if folder else "",
                "colors": list(beacon.COLORS)}, "\n".join(lines))
    return OK


def cmd_show(args: argparse.Namespace) -> int:
    board = open_board(args)
    thread = board.get(args.thread)
    if thread is None:
        raise Refused(f"no thread '{args.thread}'")
    parts = [f"Thread {thread.id} ({thread.state}{', in done/' if thread.archived else ''})", ""]
    for n in thread.notes:
        when = board.cfg.local(n.created).strftime("%Y-%m-%d %H:%M") if n.created else "?"
        tag = f" [{n.priority}]" if n.priority == "urgent" else ""
        if n.wants_alert:
            bits = [v for v in (n.fields.get("alert_color"), n.fields.get("alert_sound")) if v]
            if n.fields.get("alert_rings"):
                rings = n.fields["alert_rings"]
                bits.append("rings until pressed" if rings == notes.UNTIL_PRESSED else f"{rings} rings")
            tag += f" [alert {' / '.join(bits)}]" if bits else " [alert]"
        parts.append(f"--- {when}  {n.sender} -> {n.fields.get('to', '')}  {n.kind}{tag}  ({n.id})")
        parts.append(n.body)
        parts.append("")
    emit(args, thread.to_dict(with_notes=True), "\n".join(parts).rstrip())
    return OK


def cmd_status(args: argparse.Namespace) -> int:
    from . import status
    cfg = config.load(args.config)
    data = status.collect(cfg)
    emit(args, data, status.describe(data))
    return OK


def cmd_bridge(args: argparse.Namespace) -> int:
    from . import bridge, logs
    cfg = config.load(args.config)
    b = bridge.Bridge(cfg)
    if args.once or args.dry_run:
        result = b.run_once(dry_run=args.dry_run)
        lines = [f"{'Would ring' if args.dry_run else 'Rang'} {len(result.rung) + len(result.released)}, "
                 f"held {len(result.held)} for quiet hours, filed {len(result.filed)} inbox drops, "
                 f"rejected {len(result.rejected)}."]
        if result.baselined:
            lines.append(f"First start: remembered {result.baselined} notes already on the board without ringing.")
        if result.board_error:
            lines.append(f"Board problem: {result.board_error}")
        emit(args, result.to_dict(), "\n".join(lines))
        return ATTENTION if result.board_error else OK
    logs.setup(cfg, to_screen=not args.json)
    try:
        with bridge.SingleInstance(cfg.local_dir / "bridge.lock"):
            b.watch()
    except bridge.AlreadyRunning as e:
        emit(args, {"already_running": True}, f"Bridge is already running ({e}); exiting.")
    return OK


def cmd_audit(args: argparse.Namespace) -> int:
    from . import audit
    cfg = config.load(args.config)
    issues = audit.run(cfg)
    rang = audit.ring_if_needed(cfg, issues) if args.ring else False
    if not args.ring:
        audit.record(cfg, issues)
    data = {"summary": audit.summary(issues), "issues": [i.to_dict() for i in issues], "rang": rang}
    emit(args, data, audit.report(issues) + ("\n\nRang Agent Beacon." if rang else ""))
    return ATTENTION if issues else OK


def cmd_tidy(args: argparse.Namespace) -> int:
    from . import tidy
    cfg = config.load(args.config)
    if args.undo:
        result = tidy.undo(cfg)
    elif args.apply:
        result = tidy.apply(cfg)
    else:
        result = tidy.TidyResult(applied=False, moves=tidy.plan(cfg))
    emit(args, result.to_dict(), tidy.describe(result))
    return OK


def cmd_backup(args: argparse.Namespace) -> int:
    from . import backup
    cfg = config.load(args.config)
    if args.list:
        zips = backup.list_backups(cfg)
        emit(args, [str(z) for z in zips], "\n".join(z.name for z in zips) or f"No backups in {cfg.backup_dir}.")
        return OK
    result = backup.backup(cfg)
    emit(args, result.to_dict(), backup.describe(result))
    return ATTENTION if result.error else OK


def cmd_restore(args: argparse.Namespace) -> int:
    from . import backup
    cfg = config.load(args.config)
    zips = backup.list_backups(cfg)
    if args.zip == "latest":
        if not zips:
            raise Refused(f"no backups in {cfg.backup_dir}")
        zip_path = zips[-1]
    else:
        zip_path = Path(args.zip)
        if not zip_path.is_file():
            zip_path = cfg.backup_dir / args.zip
        if not zip_path.is_file():
            raise Refused(f"no backup named {args.zip} (see: python switchboard.py backup --list)")
    try:
        written = backup.restore(cfg, zip_path, Path(args.to), only=args.file)
    except backup.BackupError as e:
        raise Refused(str(e)) from None
    emit(args, {"zip": str(zip_path), "to": args.to, "files": written},
         f"Restored {len(written)} file{'s' if len(written) != 1 else ''} from {zip_path.name} into {args.to}")
    return OK


def cmd_daily(args: argparse.Namespace) -> int:
    """What the 12:45 PM scheduled task runs: audit (ringing if needed), tidy, then backup."""
    from . import audit, backup, logs, tidy
    cfg = config.load(args.config)
    log = logs.setup(cfg, to_screen=not args.json)
    issues = audit.run(cfg)
    if cfg.daily_digest:
        # The digest includes the audit's findings, so it rings instead of the audit (once, not twice).
        from . import digest
        audit.record(cfg, issues)
        d = digest.build(cfg)
        try:
            path = digest.write(cfg, d)
        except OSError as e:
            path = None
            log.warning("daily digest: could not write %s: %s", digest.FILE_NAME, e)
        rang = digest.send(cfg, d, path)
        log.info("daily digest: %s%s", d.headline(), " (rang Beacon)" if rang else "")
    else:
        rang = audit.ring_if_needed(cfg, issues)
    log.info("daily audit: %s%s", audit.summary(issues), " (rang Beacon)" if rang else "")
    try:
        tidied = tidy.apply(cfg)
        tidy_text = tidied.message
    except (BoardError, OSError) as e:  # an unreadable board is already reported by the audit
        tidied, tidy_text = None, f"Tidy skipped: {e}"
    log.info("daily tidy: %s", tidy_text)
    result = backup.backup(cfg)
    log.info("daily backup: %s", backup.describe(result))
    loaded = addons.Addons(cfg)
    loaded.fire("on_daily")
    data = {"audit": audit.summary(issues), "issues": len(issues), "rang": rang,
            "tidy": tidied.to_dict() if tidied else {"error": tidy_text}, "backup": result.to_dict()}
    emit(args, data, f"{audit.summary(issues)}\n{tidy_text}\n{backup.describe(result)}")
    return ATTENTION if result.error else OK


def cmd_addons(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    # The add-ons main() loaded (they also hold command name clashes found while building --help).
    items = getattr(args, "_addon_items", None)
    if items is None:
        items = addons.load_all(cfg)
    lines = []
    for a in items:
        state = "BROKEN" if a.error else "on"
        bits = []
        if a.commands():
            bits.append("commands: " + ", ".join(sorted(a.commands())))
        if a.events():
            bits.append("events: " + ", ".join(a.events()))
        lines.append(f"{a.name:<16} {state:<7} {a.description}")
        if bits:
            lines.append(f"{'':<24} {'; '.join(bits)}")
        if a.error:
            lines.append(f"{'':<24} problem: {a.error}")
    off = [name for name, s in (cfg.addons or {}).items() if s is False]
    if off:
        lines.append(f"Turned off in the config: {', '.join(off)}")
    where = ", ".join(str(f) for f in addons.folders(cfg))
    text = "\n".join(lines) if lines else f"No add-ons yet. Drop a .py file in {where} (see docs/ADDONS.md)."
    emit(args, {"folders": [str(f) for f in addons.folders(cfg)], "addons": [a.to_dict() for a in items],
                "off": off}, text)
    return ATTENTION if any(a.error for a in items) else OK


def cmd_setup(args: argparse.Namespace) -> int:
    from . import setup
    path = config.find_config(args.config)
    if not path.is_file():
        setup.copy_example(path)
        emit(args, {"created_config": str(path), "next": "edit it, then run setup again"},
             f"Created {path} from the example.\nOpen it, set your board path, your name and your agents, "
             "then run: python switchboard.py setup")
        return ATTENTION
    cfg = config.load(args.config)
    steps = setup.run(cfg)
    emit(args, {"steps": steps}, "\n".join(steps))
    return OK


# ------------------------------------------------------------------ argument parsing

COMMANDS: Dict[str, Callable[[argparse.Namespace], int]] = {}
BUILTIN_COMMANDS: set = set()


def build_parser(addon_items: Optional[list] = None) -> argparse.ArgumentParser:
    COMMANDS.clear()  # built fresh each time: the add-on commands depend on the config
    BUILTIN_COMMANDS.clear()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the result as JSON")
    common.add_argument("--config", help="path to switchboard.config.json (default: next to switchboard.py, "
                                         "or the SWITCHBOARD_CONFIG environment variable)")

    parser = argparse.ArgumentParser(
        prog="switchboard.py",
        description="Switchboard: a file-based message board for you and your AI agents.",
        epilog="Run 'python switchboard.py <command> --help' for details on one command.")
    parser.add_argument("--version", action="version", version=f"Switchboard {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, func: Callable[[argparse.Namespace], int], help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        COMMANDS[name] = func
        return p

    def body_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--body", help="the note text (Markdown)")
        p.add_argument("--body-file", help="read the note text from this file, or '-' to read piped text")
        p.add_argument("--priority", default="normal", choices=notes.PRIORITIES)
        due_option(p)
        alert_options(p)
        session_option(p)

    def alert_options(p: argparse.ArgumentParser) -> None:
        g = p.add_argument_group("ring the owner your way (optional; without these the usual rules apply)")
        g.add_argument("--alert", action="store_true",
                       help="ring the owner's Agent Beacon for this note, even if it would normally be silent")
        g.add_argument("--color", choices=beacon.COLORS,
                       help="the alert's colour (implies --alert). Red is for real emergencies: at most once "
                            "per thread per hour, and it is the only colour that rings during quiet hours")
        g.add_argument("--sound", help="the alert's sound (implies --alert): a name from "
                                       "'python switchboard.py sounds', like cha-ching, bell, laugh or siren")
        g.add_argument("--speak", action="store_true",
                       help="ask Beacon to read the alert out loud (Windows voice), for when the owner is "
                            "across the room")
        g.add_argument("--escalate", action="store_true",
                       help="with --rings: if nobody answers, Beacon tries once more 10 minutes later, one "
                            "colour higher (never red)")
        g.add_argument("--rings", choices=[str(n) for n in range(1, notes.MAX_RINGS + 1)] + [notes.UNTIL_PRESSED],
                       metavar=f"1-{notes.MAX_RINGS}|{notes.UNTIL_PRESSED}",
                       help="timed beacon (implies --alert): ring this many times, 30 seconds apart, then "
                            "dismiss itself. Stops early if the owner dismisses or answers. For when you "
                            "aren't sure the owner is around. until-pressed: ring every 30 seconds until the "
                            "owner answers, dismisses, silences or snoozes it, for things that must not be missed")

    def session_option(p: argparse.ArgumentParser) -> None:
        p.add_argument("--session", help="https link to your own chat or session; the alert's Open "
                                         "button takes the owner there (default: the config's agent_sessions)")

    def due_option(p: argparse.ArgumentParser) -> None:
        p.add_argument("--due", help="when this is due, on the board's clock (2026-12-04 08:00 or "
                                     "2026-12-04 8:00 AM); Beacon rings the owner then")

    p = add("post", cmd_post, "Start a new thread.")
    p.add_argument("--from", dest="sender", required=True, help="your name, as in the config")
    p.add_argument("--to", required=True, action="append", help="who it is for (repeat or comma-separate)")
    p.add_argument("--kind", default="request", choices=posting.CLI_KINDS)
    p.add_argument("--title", required=True, help="one line saying what this thread is about")
    p.add_argument("--form", choices=list(forms.FORMS), help="use a thread template (see: forms)")
    p.add_argument("--field", action="append", help="a form field, key=value (repeat)")
    body_options(p)

    p = add("reply", cmd_reply, "Add a note to an open thread.")
    p.add_argument("thread", help="thread id, like 20261201-ship-ebook")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--to", required=True, action="append")
    p.add_argument("--kind", default="reply", choices=posting.CLI_KINDS)
    p.add_argument("--in-reply-to", help="id of the note you are answering")
    body_options(p)

    p = add("close", cmd_close, "Close a thread (owner or lead agent only).")
    p.add_argument("thread")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--note", help="one line on why it's closed")

    p = add("reopen", cmd_reopen, "Reopen a closed thread (owner or lead agent only).")
    p.add_argument("thread")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--note", help="one line on why it's reopened")

    p = add("list", cmd_list, "List threads, newest activity first.")
    group = p.add_mutually_exclusive_group()
    for which in ("open", "closed", "all"):
        group.add_argument(f"--{which}", dest="which", action="store_const", const=which,
                           help=f"show {which} threads" + (" (default)" if which == "open" else
                                                           " (including done/)" if which == "all" else ""))
    p.set_defaults(which="open")
    p.add_argument("--to", help="only threads whose latest note is to this name")
    p.add_argument("--from", dest="sender", help="only threads this name posted in")

    p = add("messages", cmd_messages, "Messages to the owner, newest first, with their flags (new, follow-up, done, "
                                      "cleared). The bridge keeps the same list in docs/MESSAGES.md.")
    p.add_argument("--state", choices=messages.STATES + ("all",), help="only these (default: new and follow-up)")
    p.add_argument("--everyone", action="store_true", help="also what agents wrote to each other")
    p.add_argument("--archived", action="store_true", help="also threads already moved to done/")
    p.add_argument("--limit", type=count, default=20, help="how many to show (default 20)")
    p.add_argument("--full", action="store_true", help="show each whole message, not just its first line")

    p = add("waiting", cmd_waiting, "Open threads with a note to you that you haven't answered yet.")
    p.add_argument("--for", dest="who", help="whose list (default: the owner); agents use their own name")

    add("urgent", cmd_urgent, "Everything urgent or with a deadline that the owner hasn't finished. The bridge keeps "
                              "the same list in docs/URGENT.md.")

    p = add("template", cmd_template, "Print a ready-to-fill note for agents that can only drop files in inbox/.")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--to", required=True, action="append")
    p.add_argument("--kind", default="request", choices=posting.CLI_KINDS)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--thread", help="an existing thread to add to")
    group.add_argument("--title", help="title for a new thread")
    p.add_argument("--form", choices=list(forms.FORMS), help="lay the body out as a thread template (see: forms)")
    p.add_argument("--priority", default="normal", choices=notes.PRIORITIES)
    due_option(p)
    alert_options(p)
    session_option(p)

    p = add("heartbeat", cmd_heartbeat, "Check in: rewrite heartbeats/<you>.txt so the owner sees you're alive.")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--note", help="one line on what you're doing")

    add("alive", cmd_alive, "Each agent's last post and last check-in. Exit code 1 if one expected is quiet.")

    p = add("digest", cmd_digest, "What's waiting on you, what closed today, who's quiet. The daily task sends it.")
    p.add_argument("--send", action="store_true", help="also write docs/DIGEST.md and ring Beacon (once a day)")

    add("away", cmd_away, "Is the owner away (set on Agent Beacon's tray)? Timed beacons are skipped while they are.")

    add("sounds", cmd_sounds, "List the alert sounds and colours agents can pick with --sound and --color.")

    add("forms", cmd_forms, "List the thread templates for post --form and template --form.")

    p = add("show", cmd_show, "Show a whole thread in order.")
    p.add_argument("thread")

    add("setup", cmd_setup, "First-time setup: config, board folders, local folder, Beacon key, docs. Safe to re-run.")

    p = add("bridge", cmd_bridge, "Watch the board and ring Agent Beacon (runs until stopped).")
    p.add_argument("--once", action="store_true", help="look once and exit")
    p.add_argument("--dry-run", action="store_true", help="look once and print what would ring; write nothing")

    p = add("audit", cmd_audit, "Check the board for problems (read-only). Exit code 1 if anything needs you.")
    p.add_argument("--ring", action="store_true", help="ring Agent Beacon (at most once a day) if something needs you")

    p = add("tidy", cmd_tidy, "Move closed threads to done/YYYY-MM/. Shows the plan unless --apply.")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true", help="actually move them (and write a ledger)")
    group.add_argument("--undo", action="store_true", help="put back the moves of the last tidy")

    p = add("backup", cmd_backup, "Zip the board to the backup folder and check the zip.")
    p.add_argument("--list", action="store_true", help="list existing backups instead")

    p = add("restore", cmd_restore, "Copy files out of a backup into a separate folder (never onto the board).")
    p.add_argument("zip", help="backup file name or path, or 'latest'")
    p.add_argument("--to", required=True, help="an empty folder outside the board")
    p.add_argument("--file", help="restore just this file, e.g. threads/20261201-ship-ebook/<note>.md")

    add("daily", cmd_daily, "Run the daily digest (or audit), tidy and backup. The scheduled task uses this.")

    add("status", cmd_status, "Show board health: counts, bridge, last audit and backup, quiet hours.")

    add("addons", cmd_addons, "List add-ons (from the addons folder): what each adds, and any that are broken.")

    BUILTIN_COMMANDS.update(sub.choices)
    if addon_items:
        addons.add_commands(sub, common, addon_items, dict(sub.choices), COMMANDS)
    return parser


def load_addons_for(argv: Optional[List[str]]) -> list:
    """Add-ons that add commands, loaded before parsing so their commands show up in --help.
    A missing or broken config just means no add-on commands; the built-ins still work."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config")
    known, _ = pre.parse_known_args(argv)
    try:
        cfg = config.load(known.config)
    except config.ConfigError:
        return []
    return addons.load_all(cfg)


def main(argv: Optional[List[str]] = None) -> int:
    addon_items = load_addons_for(argv)
    parser = build_parser(addon_items)
    args, extra = parser.parse_known_args(argv)
    if extra:
        # argparse can't take a command's free text after an option (chat say ROOM --as ME "hi"),
        # so an add-on command with a `text` list gets those words; anything else is an error as usual.
        words = isinstance(getattr(args, "text", None), list) and args.command not in BUILTIN_COMMANDS
        if words and not any(w.startswith("-") for w in extra):
            args.text += extra
        else:
            parser.error("unrecognized arguments: " + " ".join(extra))
    args._addon_items = addon_items
    if not args.command:
        parser.print_help()
        return OK
    try:
        return COMMANDS[args.command](args)
    except (Refused, notes.NoteError, config.ConfigError, BoardError, FileExistsError, addons.AddonError) as e:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(e)}))
        else:
            print(f"Refused: {e}", file=sys.stderr)
        return REFUSED
