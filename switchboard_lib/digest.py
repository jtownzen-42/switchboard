"""The daily digest: one page saying what's waiting on the owner, what closed in the last day,
who has gone quiet and anything else the audit found.

`daily` writes it to the board as docs/DIGEST.md (replaced each day) and rings Agent Beacon once
with the short version. The scheduled task runs at 12:45 PM, so with the default quiet hours
the alert shows at 1 PM. It is not a note: the board's notes come only from the owner and named
agents, and the digest is neither.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from . import audit, beacon, files, notes, state
from .board import Board, BoardError, Thread
from .config import Config

FILE_NAME = "DIGEST.md"
WINDOW = timedelta(days=1)


@dataclass
class Digest:
    when: datetime
    waiting: List[Tuple[Thread, notes.Note]] = field(default_factory=list)
    closed: List[Thread] = field(default_factory=list)
    coming: List[Tuple[Thread, notes.Note]] = field(default_factory=list)  # due in the next day
    issues: List[audit.Issue] = field(default_factory=list)
    unreadable: str = ""

    @property
    def quiet(self) -> List[audit.Issue]:
        return [i for i in self.issues if i.category == "quiet_agent"]

    @property
    def other_issues(self) -> List[audit.Issue]:
        return [i for i in self.issues if i.category != "quiet_agent"]

    def headline(self) -> str:
        if self.unreadable:
            return "The board can't be read: " + self.unreadable
        parts = []
        if self.waiting:
            parts.append(f"{len(self.waiting)} waiting on you")
        if self.closed:
            parts.append(f"{len(self.closed)} closed")
        if self.quiet:
            parts.append(", ".join(i.where.capitalize() for i in self.quiet) + " quiet")
        if self.other_issues:
            parts.append(f"{len(self.other_issues)} other thing{'s' if len(self.other_issues) != 1 else ''} to fix")
        return "; ".join(parts) + "." if parts else "Nothing waiting on you, nothing closed, everyone's fine."

    def needs_owner(self) -> bool:
        return bool(self.unreadable or self.waiting or self.issues)

    def worth_ringing(self) -> bool:
        return self.needs_owner() or bool(self.closed)

    def color(self) -> str:
        return "red" if self.unreadable else "yellow" if self.needs_owner() else "blue"

    def to_dict(self) -> dict:
        return {
            "when": notes.iso(self.when), "headline": self.headline(), "unreadable": self.unreadable,
            "waiting": [{"thread": t.id, "title": t.title, "from": n.sender, "kind": n.kind,
                         "since": n.fields.get("created", "")} for t, n in self.waiting],
            "closed": [{"thread": t.id, "title": t.title} for t in self.closed],
            "issues": [i.to_dict() for i in self.issues],
        }


def build(cfg: Config, now: Optional[datetime] = None) -> Digest:
    now = now or datetime.now(timezone.utc)
    result = Digest(when=now)
    issues = audit.run(cfg, now)
    if issues and issues[0].category == "unreadable":
        result.unreadable = issues[0].detail
        return result
    result.issues = issues
    board = Board(cfg)
    for thread in board.threads(include_done=True):
        note = thread.waiting_on(cfg.owner)
        if note is not None:
            result.waiting.append((thread, note))
        if not thread.is_closed and not thread.archived:
            for n in thread.notes:
                if n.due is not None and now <= n.due < now + WINDOW and (
                        cfg.owner in n.recipients or "all" in n.recipients):
                    result.coming.append((thread, n))
        closed = thread.closed_at() if thread.is_closed else None
        if closed and now - WINDOW < closed <= now:
            result.closed.append(thread)
    result.waiting.sort(key=lambda pair: pair[1].sort_key())
    result.closed.sort(key=lambda t: t.closed_at())
    result.coming.sort(key=lambda pair: pair[1].due)
    return result


def render(cfg: Config, d: Digest) -> str:
    local = cfg.local(d.when)
    day = f"{local.strftime('%A')} {local.strftime('%b')} {local.day}"
    when = local.strftime("%I:%M %p").lstrip("0")
    lines = [f"# Switchboard digest, {day}", "",
             f"Snapshot from {when} {day}. {d.headline()}", "",
             "_This page is rewritten once a day and does not update in between. "
             "For right now, run `python switchboard.py status` or `alive`._", ""]
    if d.unreadable:
        return "\n".join(lines).rstrip() + "\n"

    def ago(t: Optional[datetime]) -> str:
        if t is None:
            return "?"
        hours = (d.when - t).total_seconds() / 3600
        return f"{int(hours // 24)}d" if hours >= 24 else f"{int(hours)}h" if hours >= 1 else "<1h"

    lines.append(f"## Waiting on you ({len(d.waiting)})")
    lines.append("")
    lines += [f"- {t.title} ({n.kind} from {n.sender}, {ago(n.created)}): `{t.id}`" for t, n in d.waiting] or ["- Nothing."]
    if d.coming:
        lines += ["", f"## Due in the next day ({len(d.coming)})", ""]
        lines += [f"- {cfg.local(n.due).strftime('%a %I:%M %p').replace(' 0', ' ')}: {n.summary} (`{t.id}`)"
                  for t, n in d.coming]
    lines += ["", f"## Closed in the last day ({len(d.closed)})", ""]
    lines += [f"- {t.title}: `{t.id}`" for t in d.closed] or ["- Nothing."]
    lines += ["", "## Agents gone quiet", ""]
    lines += [f"- {i.where}: {i.detail}" for i in d.quiet] or ["- Nobody."]
    if d.other_issues:
        lines += ["", "## Also needs fixing", ""]
        lines += [f"- {audit.CATEGORIES[i.category]}: {i.where}: {i.detail}" for i in d.other_issues]
        lines += ["", "Details: `python switchboard.py audit`"]
    return "\n".join(lines).rstrip() + "\n"


def write(cfg: Config, d: Digest) -> Optional[Path]:
    """Replaces docs/DIGEST.md on the board. Returns None if the board can't be written."""
    if d.unreadable:
        return None
    target = cfg.board_path / "docs" / FILE_NAME
    files.write_atomic(target, render(cfg, d), overwrite=True)
    return target


def short(d: Digest) -> str:
    lines = [d.headline()]
    for t, n in d.waiting[:5]:
        lines.append(f"- {t.title[:70]} ({n.sender})")
    if len(d.waiting) > 5:
        lines.append(f"- and {len(d.waiting) - 5} more")
    return "\n".join(lines)


def send(cfg: Config, d: Digest, path: Optional[Path]) -> bool:
    """Rings Beacon once per local day, and only when there is something to say."""
    state_path = cfg.local_dir / "digest_state.json"
    st = state.load(state_path, {})
    today = cfg.local(d.when).strftime("%Y-%m-%d")
    if st.get("last_ring_day") == today or not d.worth_ringing():
        return False
    payload = beacon.alert(alert_id=f"switchboard-digest-{today}", color=d.color(), agent="Switchboard digest",
                           message=short(d), open_path=str(path) if path else "")
    try:
        rang = beacon.send(cfg, payload, d.when) is not None
    except OSError:
        return False
    if rang:
        st["last_ring_day"] = today
        state.save(state_path, st)
    return rang
