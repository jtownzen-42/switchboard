"""Wake: starts a cloud agent when a note for it is filed, instead of leaving it to its next check.

Off until you give an agent a wake link. For Claude that is a scheduled task's API trigger
(claude.ai/code/routines, Edit, Trigger, +, API). Save the link and token on this PC, never on the
board, as <local_dir>/addons/wake/<agent>.json:

    {"url": "https://api.anthropic.com/v1/claude_code/routines/trig_.../fire", "token": "sk-ant-oat01-..."}

Only note ids are sent, never what a note says. Optional settings, in the config's "addons":

    "wake": {"min_minutes": 10, "max_per_day": 40, "kinds": ["request", "blocker", "reply"]}

A burst of notes makes one wake. A wake that may have gone through is never repeated, because each
one starts a new session: keep the agent's own scheduled check as the safety net.
"""
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta

KINDS = ("request", "blocker", "reply")
TIMEOUT_SECONDS = 10
BETA = "experimental-cc-routine-2026-04-01"  # Claude's wake endpoint requires it; other servers ignore it


def on_note(sb, note):
    if note.kind not in sb.settings.get("kinds", KINDS):
        return
    for agent in sb.names if "all" in note.recipients else note.recipients:
        if agent != note.sender and _link(sb, agent):
            waiting = _state(sb, agent)["waiting"]
            if note.id not in waiting:
                waiting.append(note.id)
                sb.save()


def on_tick(sb):
    now = sb.now()
    for agent, st in sb.data.get("agents", {}).items():
        link = _link(sb, agent)
        if not st["waiting"] or not link or not _allowed(sb, st, now):
            continue
        ids = st["waiting"]
        # Saved before sending: if the PC stops here we lose one wake, not start two sessions.
        st["waiting"], st["last"] = [], now.isoformat()
        st["today"] = [_day(sb, now), _count(sb, st, now) + 1]
        sb.save()
        outcome = _post(link, "New Switchboard notes: " + ", ".join(ids[-50:]))
        if outcome == "refused":
            st["waiting"] = ids + [i for i in st["waiting"] if i not in ids]
            sb.save()
        sb.log("wake %s for %d note(s): %s", agent, len(ids), outcome)


def _allowed(sb, st, now):
    gap = timedelta(minutes=float(sb.settings.get("min_minutes", 10)))
    if st["last"] and now - datetime.fromisoformat(st["last"]) < gap:
        return False
    return _count(sb, st, now) < int(sb.settings.get("max_per_day", 40))


def _day(sb, now):
    return sb.local_time(now).strftime("%Y-%m-%d")


def _count(sb, st, now):
    day, count = st["today"]
    return count if day == _day(sb, now) else 0


def _state(sb, agent):
    return sb.data.setdefault("agents", {}).setdefault(agent, {"waiting": [], "last": "", "today": ["", 0]})


def _link(sb, agent):
    """The agent's wake link, or None. Only names in the config count, and only https links."""
    if agent not in sb.names:
        return None
    try:
        link = json.loads((sb.local_folder() / f"{agent}.json").read_text(encoding="utf-8-sig"))
        good = link["url"].startswith("https://") and link["token"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return link if good else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # a redirect would carry the token to another address


def _post(link, text):
    """'sent'; 'refused' (the server said no, so trying again is safe); or 'unknown' (no clear answer)."""
    request = urllib.request.Request(link["url"], data=json.dumps({"text": text}).encode("utf-8"), headers={
        "Authorization": f"Bearer {link['token']}", "Content-Type": "application/json",
        "anthropic-version": "2023-06-01", "anthropic-beta": BETA})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT_SECONDS):
            return "sent"
    except urllib.error.HTTPError as e:
        return "refused" if 300 <= e.code < 500 else "unknown"
    except OSError:
        return "unknown"
