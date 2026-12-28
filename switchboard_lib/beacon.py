"""Writes one Agent Beacon alert file: {id, color, agent, message, sound, ...} as JSON.

Beacon watches its inbox folder and rings the tray for each new file. It skips names that start
with '.' or '~' and the same id never rings twice, so a half-written file or a resync is safe.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from . import files
from .config import Config

COLORS = ("red", "yellow", "orange", "green", "blue", "purple")
MAX_MESSAGE = 480
SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._:-]")


def plain(text: str) -> str:
    """The message as Beacon will store it: tabs as spaces, no control or invisible formatting
    characters, at most 8 lines. Beacon's alert signature covers this exact text."""
    out = []
    for ch in text.replace("\r\n", "\n"):
        if ch == "\t":
            out.append(" ")
        elif ch == "\n" or not (unicodedata.category(ch) in ("Cc", "Cf")):
            out.append(ch)
    lines = "".join(out).strip().split("\n")
    return "\n".join(lines[:7] + ([" ".join(lines[7:])] if len(lines) > 7 else [])).strip()


def alert(*, alert_id: str, color: str, agent: str, message: str, open_path: str = "",
          choices: Optional[List[str]] = None, extra: Optional[dict] = None, sound: str = "auto",
          rings: str = "") -> dict:
    if color not in COLORS:
        raise ValueError(f"unknown colour {color}")
    message = plain(message) or "New Switchboard note."
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE - 1].rstrip() + "…"
    payload = {
        "id": SAFE_ID_RE.sub("-", alert_id)[:100],
        "color": color,
        "agent": agent[:80],
        "message": message,
        "sound": sound or "auto",
    }
    if rings:
        # "1" to "10": a timed beacon, ring this many times, then dismiss itself.
        # "until-pressed": ring every 30 seconds until the owner presses something.
        payload["rings"] = rings
    if open_path:
        payload["open"] = open_path
    if choices:
        payload["choices"] = list(choices)
    if extra:
        payload.update(extra)
    return payload


def send(cfg: Config, payload: dict, now: Optional[datetime] = None, order: int = 0) -> Optional[Path]:
    """Drops the alert in Beacon's inbox. Returns the file, or None when ringing is turned off.
    `order` keeps alerts sent together in order by file name, which is how Beacon lists the folder."""
    if not cfg.beacon_inbox:
        return None
    now = now or datetime.now(timezone.utc)
    name = f"switchboard-{now.astimezone(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{order:03d}-{payload['id'][-40:]}.json"
    path = cfg.beacon_inbox / name
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return files.write_atomic(path, text, overwrite=True)


def ring_problem(cfg: Config, key: str, message: str, now: Optional[datetime] = None) -> Optional[Path]:
    """A red ring for Switchboard's own failures (board unreadable, backup failed)."""
    now = now or datetime.now(timezone.utc)
    payload = alert(alert_id=f"switchboard-{key}-{now.strftime('%Y%m%d%H%M')}", color="red",
                    agent="Switchboard", message=message)
    try:
        return send(cfg, payload, now)
    except OSError:
        return None
