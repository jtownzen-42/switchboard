"""Wake: starts an agent's cloud task when a note for it is filed. Off until configured.

Settings and limits: docs/ADDONS.md, "The wake add-on". Only the note's id leaves this PC.

A wake is not repeated when it's unclear whether it arrived (a timeout): the fire link has no
duplicate protection, and two sessions could answer the same note twice. The agent's own
scheduled check is the fallback for a wake that got lost.
"""
import json
import urllib.error
import urllib.request
from datetime import timedelta

from switchboard_lib import notes
from switchboard_lib.addons import AddonError

KINDS = ("request", "blocker", "reply")
URL_PREFIX = "https://api.anthropic.com/v1/claude_code/routines/"  # the token is never sent anywhere else
TIMEOUT = 15  # seconds; the bridge waits for it


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # a redirect would carry the token to another address


def send(url, token, text):
    """Fires once. Returns (HTTP status, seconds to wait from Retry-After). Raises OSError."""
    request = urllib.request.Request(url, data=json.dumps({"text": text}).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as answer:
            return answer.status, 0
    except urllib.error.HTTPError as e:
        after = (e.headers.get("Retry-After") or "") if e.headers else ""
        return e.code, int(after) if after.isdigit() else 0


def _agent(sb, name):
    settings = sb.settings.get(name)
    return settings if isinstance(settings, dict) and name in sb.names else None


def _token(sb, name):
    try:
        return (sb.local_folder() / f"{name}.token").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def _fire(sb, name, text):
    """(what happened, seconds until the next try). 0 seconds: done, don't try again."""
    url, token = str(_agent(sb, name).get("url", "")), _token(sb, name)
    if not url.startswith(URL_PREFIX) or not url.endswith("/fire"):
        return f"the url must look like {URL_PREFIX}trig_.../fire", 3600
    if not token:
        return f"no token in {sb.local_folder() / (name + '.token')}", 3600
    try:
        status, after = send(url, token, text)
    except OSError as e:
        reason = getattr(e, "reason", e)
        if isinstance(e, TimeoutError) or isinstance(reason, TimeoutError):
            return "no answer in time; it may have started, so not trying again", 0
        return f"could not connect ({type(reason).__name__})", 60
    if 200 <= status < 300:
        return "started", 0
    return f"refused with HTTP {status}", max(after, 300 if status == 429 or status >= 500 else 3600)


def on_note(sb, note):
    if note.kind not in KINDS:
        return
    for name in note.recipients:
        if name != note.sender and _agent(sb, name) is not None:
            sb.data.setdefault("pending", {})[name] = note.id
            sb.save()


def on_tick(sb):
    now = sb.now()
    for name, note_id in list(sb.data.get("pending", {}).items()):
        settings = _agent(sb, name)
        if settings is None:
            continue
        st = sb.data.setdefault("agents", {}).setdefault(name, {})
        wait_until = notes.parse_time(st.get("wait_until", ""))
        if wait_until and now < wait_until:
            continue
        today = now.strftime("%Y-%m-%d")
        if st.get("day") != today:
            st.update(day=today, count=0, capped=False)
        if st["count"] >= int(settings.get("daily_cap", 40)):
            if not st["capped"]:
                st["capped"] = True
                sb.warn("%s reached today's wake limit; notes wait for its scheduled check", name)
                sb.save()
            continue
        what, retry = _fire(sb, name, f"New Switchboard note for {name}: {note_id}")
        if not retry:
            del sb.data["pending"][name]
            st["count"] += 1
        st.update(last=notes.iso(now), last_note=note_id, last_result=what,
                  wait_until=notes.iso(now + timedelta(seconds=retry or int(settings.get("min_gap_seconds", 120)))))
        sb.save()
        (sb.warn if retry else sb.log)("wake %s for %s: %s", name, note_id, what)


def options_wake(parser):
    parser.add_argument("--test", metavar="NAME", help="fire this agent's wake once, now")


def command_wake(sb, args):
    """Show which agents get woken, or fire one test wake."""
    if args.test:
        if _agent(sb, args.test) is None:
            raise AddonError(f"'{args.test}' has no wake settings (see docs/ADDONS.md)")
        what, retry = _fire(sb, args.test, "Test wake from Switchboard. No note to answer.")
        print(json.dumps({"agent": args.test, "result": what}) if args.json else f"{args.test}: {what}")
        return 1 if retry else 0
    rows = {name: {"token": bool(_token(sb, name)), "pending": sb.data.get("pending", {}).get(name, ""),
                   **sb.data.get("agents", {}).get(name, {})} for name in sb.names if _agent(sb, name) is not None}
    if args.json:
        print(json.dumps(rows))
    elif not rows:
        print("Nobody is woken: no wake settings in the config (see docs/ADDONS.md).")
    for name, row in ({} if args.json else rows).items():
        print(f"{name}: token {'found' if row['token'] else 'MISSING'}, last {row.get('last', 'never')} "
              f"{row.get('last_result', '')}, waiting: {row['pending'] or 'nothing'}")
