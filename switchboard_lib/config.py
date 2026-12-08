"""Loads switchboard.config.json and checks it, so every other module can trust its values.

Everything personal (paths, names, hours) lives in the config file, never in the code.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timezone, tzinfo
from pathlib import Path
from typing import Dict, List, Optional

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
CONFIG_NAME = "switchboard.config.json"
ENV_VAR = "SWITCHBOARD_CONFIG"
REPO_DIR = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """The config file is missing or has a bad value. The message says which and how to fix it."""


@dataclass
class Config:
    board_path: Path
    owner: str
    agents: List[str]
    lead_agent: str = ""
    timezone: str = ""
    quiet_start: str = "01:00"
    quiet_end: str = "13:00"
    beacon_inbox: Optional[Path] = None
    local_dir: Path = field(default_factory=lambda: default_local_dir())
    backup_dir: Optional[Path] = None
    beacon_key_path: Optional[Path] = None
    sounds_dir: Optional[Path] = None
    agent_sessions: Dict[str, str] = field(default_factory=dict)
    keep_daily: int = 14
    keep_weekly: int = 8
    stale_days: float = 7
    expected_heartbeat_hours: Dict[str, float] = field(default_factory=dict)
    tidy_min_age_minutes: float = 30
    author_can_close: bool = True
    daily_digest: bool = True
    due_rings_in_quiet_hours: bool = True
    bridge_interval_seconds: float = 30
    addons_dir: Optional[Path] = None
    addons: Dict[str, object] = field(default_factory=dict)
    source_file: Optional[Path] = None

    def __post_init__(self) -> None:
        if self.backup_dir is None:
            self.backup_dir = self.local_dir / "backups"
        if self.beacon_key_path is None:
            self.beacon_key_path = self.local_dir / "beacon.key"

    # -- names

    def known_names(self) -> List[str]:
        return [self.owner] + [a for a in self.agents if a != self.owner]

    def can_close(self, name: str, author: str = "") -> bool:
        """Owner and lead agent may close any thread; the thread's author may close their own
        (unless author_can_close is false). Reopening is for the owner and lead agent only."""
        if name == self.owner or (bool(self.lead_agent) and name == self.lead_agent):
            return True
        return self.author_can_close and bool(author) and name == author

    # -- time

    def tz(self) -> tzinfo:
        """The configured time zone, or this computer's own clock if it can't be loaded."""
        if self.timezone:
            try:
                from zoneinfo import ZoneInfo
                return ZoneInfo(self.timezone)
            except Exception:  # zoneinfo missing, or Windows without the free tzdata package
                pass
        return datetime.now(timezone.utc).astimezone().tzinfo or timezone.utc

    def timezone_note(self) -> str:
        if not self.timezone:
            return "using this computer's clock (no timezone set)"
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(self.timezone)
            return self.timezone
        except Exception:
            return (f"{self.timezone} could not be loaded, so this computer's clock is used "
                    "(on Windows: pip install tzdata)")

    def parse_when(self, text: str) -> Optional[datetime]:
        """A time someone typed: ISO with a zone (2026-12-04T14:00:00Z), or a date and time on this
        board's clock (2026-12-04 08:00, 2026-12-04 8:00 AM). None if it can't be read."""
        text = " ".join(text.split())
        try:
            when = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            when = None
            for fmt in ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %I %p", "%Y-%m-%d %H:%M"):
                try:
                    when = datetime.strptime(text.upper(), fmt)
                    break
                except ValueError:
                    continue
            if when is None:
                return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=self.tz())
        return when.astimezone(timezone.utc)

    def local(self, when: datetime) -> datetime:
        return when.astimezone(self.tz())

    def in_quiet_hours(self, when: datetime) -> bool:
        start, end = _clock(self.quiet_start), _clock(self.quiet_end)
        if start == end:
            return False
        now = self.local(when).time()
        return start <= now < end if start < end else (now >= start or now < end)

    def quiet_hours_end(self, when: datetime) -> datetime:
        """The next moment quiet hours end, at or after `when`."""
        from datetime import timedelta
        local = self.local(when)
        end = _clock(self.quiet_end)
        candidate = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
        if candidate < local:
            candidate += timedelta(days=1)
        return candidate


def default_local_dir() -> Path:
    """Where Switchboard keeps its own state, logs, key and backups: never on the synced board."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "Switchboard"
    return Path.home() / ".local" / "share" / "switchboard"


def find_config(explicit: Optional[str] = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR]).expanduser()
    return REPO_DIR / CONFIG_NAME


def load(explicit: Optional[str] = None) -> Config:
    path = find_config(explicit)
    if not path.is_file():
        raise ConfigError(f"No config file at {path}. Copy switchboard.config.example.json to "
                          f"{CONFIG_NAME} next to switchboard.py and fill it in (or run: python switchboard.py setup).")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ConfigError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must hold one JSON object.")
    return from_dict(raw, source=path)


def from_dict(raw: dict, source: Optional[Path] = None) -> Config:
    def need(key: str) -> object:
        if key not in raw or raw[key] in ("", None):
            raise ConfigError(f"Config is missing '{key}'.")
        return raw[key]

    def as_path(value: object) -> Path:
        # A relative path counts from the config file's folder (the demo board relies on this).
        path = Path(os.path.expandvars(str(value))).expanduser()
        return path if path.is_absolute() or source is None else Path(source).resolve().parent / path

    def path_or_none(key: str) -> Optional[Path]:
        value = raw.get(key)
        return as_path(value) if value else None

    def number(key: str, default: float) -> float:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ConfigError(f"Config '{key}' must be a number 0 or more.")
        return value

    owner = name(need("owner"), "owner")
    agents_raw = need("agents")
    if not isinstance(agents_raw, list) or not agents_raw:
        raise ConfigError("Config 'agents' must be a list of agent names, like [\"martha\", \"nyx\"].")
    agents = [name(a, "agents") for a in agents_raw]
    if len(set(agents)) != len(agents):
        raise ConfigError("Config 'agents' lists the same name twice.")
    if owner in agents:
        raise ConfigError("The owner should not also be in 'agents'.")
    lead = raw.get("lead_agent") or ""
    if lead:
        lead = name(lead, "lead_agent")
        if lead not in agents:
            raise ConfigError(f"lead_agent '{lead}' must also be in 'agents'.")

    quiet = raw.get("quiet_hours") or {}
    if not isinstance(quiet, dict):
        raise ConfigError("Config 'quiet_hours' must look like {\"start\": \"01:00\", \"end\": \"13:00\"}.")
    q_start, q_end = str(quiet.get("start", "01:00")), str(quiet.get("end", "13:00"))
    for v in (q_start, q_end):
        _clock(v)

    beats = raw.get("expected_heartbeat_hours") or {}
    if not isinstance(beats, dict):
        raise ConfigError("Config 'expected_heartbeat_hours' must map agent names to hours, like {\"martha\": 24}.")
    heartbeat: Dict[str, float] = {}
    for agent, hours in beats.items():
        agent = name(agent, "expected_heartbeat_hours")
        if agent not in agents:
            raise ConfigError(f"expected_heartbeat_hours names '{agent}', who is not in 'agents'.")
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
            raise ConfigError(f"expected_heartbeat_hours for '{agent}' must be a number above 0.")
        heartbeat[agent] = float(hours)

    sessions_raw = raw.get("agent_sessions") or {}
    if not isinstance(sessions_raw, dict):
        raise ConfigError("Config 'agent_sessions' must map agent names to https links, like {\"claude\": \"https://claude.ai\"}.")
    agent_sessions: Dict[str, str] = {}
    for agent, link in sessions_raw.items():
        agent = name(agent, "agent_sessions")
        if agent not in agents:
            raise ConfigError(f"agent_sessions names '{agent}', who is not in 'agents'.")
        from .notes import valid_session
        if not isinstance(link, str) or not valid_session(link):
            raise ConfigError(f"agent_sessions for '{agent}' must be one https:// or grokbot:// link.")
        agent_sessions[agent] = link

    addons_raw = raw.get("addons") or {}
    if not isinstance(addons_raw, dict):
        raise ConfigError("Config 'addons' must map add-on names to their settings, like "
                          "{\"chat\": {}, \"hello\": false} (false turns one off).")
    for addon_name, settings in addons_raw.items():
        if not (settings is False or settings is True or isinstance(settings, dict)):
            raise ConfigError(f"Config 'addons' for '{addon_name}' must be settings in {{ }}, or false to turn it off.")
    addons_cfg: Dict[str, object] = {k: ({} if v is True else v) for k, v in addons_raw.items()}

    local_dir = path_or_none("local_dir") or default_local_dir()
    cfg = Config(
        board_path=as_path(need("board_path")),
        owner=owner,
        agents=agents,
        lead_agent=lead,
        timezone=str(raw.get("timezone") or ""),
        quiet_start=q_start,
        quiet_end=q_end,
        beacon_inbox=path_or_none("beacon_inbox"),
        local_dir=local_dir,
        backup_dir=path_or_none("backup_dir"),
        beacon_key_path=path_or_none("beacon_key_path"),
        sounds_dir=path_or_none("sounds_dir"),
        agent_sessions=agent_sessions,
        keep_daily=int(number("keep_daily", 14)),
        keep_weekly=int(number("keep_weekly", 8)),
        stale_days=number("stale_days", 7),
        expected_heartbeat_hours=heartbeat,
        tidy_min_age_minutes=number("tidy_min_age_minutes", 30),
        author_can_close=bool(raw.get("author_can_close", True)),
        daily_digest=bool(raw.get("daily_digest", True)),
        due_rings_in_quiet_hours=bool(raw.get("due_rings_in_quiet_hours", True)),
        bridge_interval_seconds=max(5.0, number("bridge_interval_seconds", 30)),
        addons_dir=path_or_none("addons_dir"),
        addons=addons_cfg,
        source_file=source,
    )
    return cfg


def name(value: object, key: str) -> str:
    text = str(value).strip().lower()
    if not NAME_RE.match(text):
        raise ConfigError(f"'{value}' in '{key}' is not a usable name: use lowercase letters, digits, - or _, "
                          "starting with a letter (max 32).")
    return text


def _clock(value: str) -> time:
    try:
        hh, mm = value.split(":")
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        raise ConfigError(f"'{value}' is not a time like 13:00.") from None
