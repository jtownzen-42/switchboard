"""Add-ons: drop a Python file in the addons/ folder and Switchboard picks it up.

An add-on is one .py file (or a folder with an __init__.py) in addons/ next to switchboard.py,
or in the folder the config's `addons_dir` names. It needs no imports and no registration:
Switchboard looks for functions with these names and calls the ones it finds.

    on_load(sb)            once, when the add-on is loaded
    on_note(sb, note)      the bridge saw a new note on the board (each note once)
    on_ring(sb, alert)     the bridge is about to ring Beacon for a note; edit `alert`
                           (a dict) or return False to keep it quiet
    on_tick(sb)            every bridge pass (every 30 seconds by default); keep it quick
    on_daily(sb)           once a day, after the daily task's digest, tidy and backup
    command_NAME(sb, args) adds `python switchboard.py NAME`; the docstring is its help
    options_NAME(parser)   optional: add argparse options for that command

`sb` is an Addon (below): the add-on's own settings, saved data, and a few helpers
(post, reply, ring, log). docs/ADDONS.md is the plain-English guide.

Safety rules the loader keeps:
  - A broken add-on never stops Switchboard. Errors are logged and listed by `addons`;
    the other add-ons and every built-in feature keep working.
  - Names starting with '_' or '.' are skipped, and so is anything in a subfolder without
    an __init__.py (addons/examples/ holds examples that are not turned on).
  - An add-on can't replace a built-in command, and can't write approvals: posts go through
    the same checks as the CLI.
  - Turn one off without deleting it: "addons": {"NAME": false} in the config.
"""
from __future__ import annotations

import argparse
import importlib.util
import logging
import re
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import beacon, files, notes, posting, state
from .board import Board
from .config import REPO_DIR, Config

EVENTS = ("on_load", "on_note", "on_ring", "on_tick", "on_daily")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
COMMAND_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
DEFAULT_DIR = REPO_DIR / "addons"

log = logging.getLogger("switchboard.addons")


class AddonError(Exception):
    """Raised by an add-on helper when something it was asked to do isn't allowed."""


@dataclass
class Addon:
    """What an add-on's functions get as `sb`. Everything an add-on needs is here."""
    name: str
    path: Path
    config: Config
    settings: Dict[str, Any] = field(default_factory=dict)
    module: Optional[ModuleType] = None
    error: str = ""
    description: str = ""
    _data: Optional[dict] = None

    # -- the board and the people on it

    @property
    def board(self) -> Board:
        return Board(self.config)

    @property
    def owner(self) -> str:
        return self.config.owner

    @property
    def names(self) -> List[str]:
        """Every name allowed on the board: the owner first, then the agents."""
        return self.config.known_names()

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def local_time(self, when: Optional[datetime] = None) -> datetime:
        """A UTC time on the board's clock (the config's timezone)."""
        return self.config.local(when or self.now())

    # -- saved data (kept on this PC, never on the board)

    @property
    def data(self) -> dict:
        """A dict that survives restarts. Change it, then call sb.save()."""
        if self._data is None:
            loaded = state.load(self._data_path(), {})
            self._data = loaded if isinstance(loaded, dict) else {}
        return self._data

    def save(self) -> None:
        state.save(self._data_path(), self.data)

    def _data_path(self) -> Path:
        return self.config.local_dir / "addons" / f"{self.name}.json"

    def board_folder(self, *parts: str) -> Path:
        """This add-on's own folder on the board (<board>/<name>/...), made on first use.
        Everything in it syncs through Drive like the rest of the board."""
        folder = self.config.board_path / self.name
        for part in parts:
            folder = folder / part
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def local_folder(self, *parts: str) -> Path:
        """This add-on's own folder on this PC (<local_dir>/addons/<name>/...), made on first use."""
        folder = self.config.local_dir / "addons" / self.name
        for part in parts:
            folder = folder / part
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # -- doing things

    def log(self, message: str, *args: Any) -> None:
        logging.getLogger(f"switchboard.addon.{self.name}").info(message, *args)

    def warn(self, message: str, *args: Any) -> None:
        logging.getLogger(f"switchboard.addon.{self.name}").warning(message, *args)

    def post(self, *, sender: str, to: Any, title: str, body: str = "", kind: str = "update",
             priority: str = "normal") -> notes.Note:
        """Start a thread, exactly as `switchboard.py post` would (same checks, same rules)."""
        return posting.post(self.board, sender=sender, to=_names(to), kind=kind, title=title,
                            body=body, priority=priority)

    def reply(self, thread: str, *, sender: str, to: Any, body: str, kind: str = "reply",
              priority: str = "normal") -> notes.Note:
        """Add a note to an open thread, exactly as `switchboard.py reply` would."""
        return posting.reply(self.board, thread, sender=sender, to=_names(to), kind=kind,
                             body=body, priority=priority)

    def ring(self, message: str, *, color: str = "yellow", sound: str = "auto", key: str = "",
             title: str = "") -> str:
        """Ring the owner's Agent Beacon. Every colour but red waits out quiet hours (it is
        saved and rung by the bridge when they end). Returns 'rang', 'held' or 'off'
        (no beacon_inbox in the config). `key` makes it ring once only: the same key twice
        is ignored."""
        if color not in beacon.COLORS:
            raise AddonError(f"colour must be one of {', '.join(beacon.COLORS)}")
        now = self.now()
        alert_id = f"addon-{self.name}-{key or now.strftime('%Y%m%d%H%M%S%f')}"
        payload = beacon.alert(alert_id=alert_id, color=color, sound=sound, message=message,
                               agent=title or f"Switchboard add-on: {self.name}")
        if not self.config.beacon_inbox:
            return "off"
        if color != "red" and self.config.in_quiet_hours(now):
            held = self.data.setdefault("_held", [])
            if all(h.get("id") != payload["id"] for h in held):
                held.append(payload)
                self.save()
            return "held"
        beacon.send(self.config, payload, now)
        return "rang"

    def _release_held(self) -> None:
        if self._data is None and not self._data_path().exists():
            return
        held = self.data.get("_held") or []
        if not held or self.config.in_quiet_hours(self.now()):
            return
        for payload in held:
            beacon.send(self.config, payload, self.now())
        self.data["_held"] = []
        self.save()

    def call(self, event: str, *args: Any) -> Any:
        func = getattr(self.module, event, None) if self.module else None
        if not callable(func):
            return None
        return func(self, *args)

    def commands(self) -> Dict[str, Tuple[Callable, Optional[Callable]]]:
        found = {}
        if self.module is None:
            return found
        for attr in dir(self.module):
            if attr.startswith("command_"):
                func = getattr(self.module, attr)
                if callable(func):
                    name = attr[len("command_"):].replace("_", "-")
                    found[name] = (func, getattr(self.module, "options_" + attr[len("command_"):], None))
        return found

    def events(self) -> List[str]:
        return [e for e in EVENTS if self.module is not None and callable(getattr(self.module, e, None))]

    def to_dict(self) -> dict:
        return {"name": self.name, "path": str(self.path), "loaded": self.module is not None,
                "error": self.error, "description": self.description, "events": self.events(),
                "commands": sorted(self.commands())}


def _names(to: Any) -> List[str]:
    return [to] if isinstance(to, str) else list(to)


# ------------------------------------------------------------------ finding and loading

def folders(cfg: Config) -> List[Path]:
    """Where add-ons are looked for: addons/ next to switchboard.py, then the config's addons_dir."""
    found = [DEFAULT_DIR]
    extra = getattr(cfg, "addons_dir", None)
    if extra:
        found.append(Path(extra))
    return found


def candidates(folder: Path) -> List[Tuple[str, Path]]:
    """(name, path) of every add-on in one folder: x.py files, and folders with __init__.py."""
    out = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.iterdir()):
        if path.name.startswith(("_", ".")):
            continue
        if path.is_file() and path.suffix == ".py":
            out.append((path.stem, path))
        elif path.is_dir() and (path / "__init__.py").is_file():
            out.append((path.name, path / "__init__.py"))
    return out


def fingerprint(cfg: Config) -> Tuple:
    """Changes whenever an add-on file is added, removed or edited (the bridge reloads then)."""
    marks = []
    for folder in folders(cfg):
        for name, path in candidates(folder):
            root = path.parent if path.name == "__init__.py" else path
            marks.append((str(path), files.newest_mtime(root, files_only=True) if root.is_dir()
                          else _mtime(path)))
    return tuple(marks)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def load_all(cfg: Config) -> List[Addon]:
    """Loads every add-on that is turned on. Never raises: a broken one comes back with .error."""
    settings_all = getattr(cfg, "addons", {}) or {}
    loaded: List[Addon] = []
    seen = set()
    for folder in folders(cfg):
        for name, path in candidates(folder):
            if name in seen:
                log.warning("add-on '%s' at %s skipped: one with that name is already loaded", name, path)
                continue
            seen.add(name)
            settings = settings_all.get(name, {})
            if settings is False:
                continue
            addon = Addon(name=name, path=path, config=cfg,
                          settings=settings if isinstance(settings, dict) else {})
            if not NAME_RE.match(name):
                addon.error = "name must be lowercase letters, digits or _ (and start with a letter)"
            else:
                _import(addon)
            loaded.append(addon)
    return loaded


def _import(addon: Addon) -> None:
    module_name = f"switchboard_addon_{addon.name}"
    for cached in [m for m in sys.modules if m == module_name or m.startswith(module_name + ".")]:
        del sys.modules[cached]  # a reload must pick up edited helper files too, not old copies
    try:
        is_package = addon.path.name == "__init__.py"
        spec = importlib.util.spec_from_file_location(
            module_name, addon.path,
            submodule_search_locations=[str(addon.path.parent)] if is_package else None)
        if spec is None or spec.loader is None:
            raise ImportError("not a Python file")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module  # lets a package import its own files
        spec.loader.exec_module(module)
        addon.module = module
        doc = (module.__doc__ or "").strip()
        addon.description = doc.splitlines()[0] if doc else ""
    except Exception as e:  # anything at all: a typo must not stop Switchboard
        sys.modules.pop(module_name, None)
        addon.error = f"{type(e).__name__}: {e}"
        log.warning("add-on '%s' could not load: %s (see: python switchboard.py addons)", addon.name, addon.error)
        log.debug("%s", traceback.format_exc())
        return
    try:
        addon.call("on_load")
    except Exception as e:
        addon.error = f"on_load failed: {type(e).__name__}: {e}"
        log.warning("add-on '%s' on_load failed: %s", addon.name, e, exc_info=True)


class Addons:
    """The loaded add-ons, and the one way the rest of Switchboard talks to them."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._mark = fingerprint(cfg)
        self.items = load_all(cfg)

    @property
    def working(self) -> List[Addon]:
        return [a for a in self.items if a.module is not None and not a.error.startswith("on_load")]

    def reload_if_changed(self, cfg: Optional[Config] = None) -> bool:
        """Picks up a new, edited or removed add-on without restarting the bridge."""
        cfg = cfg or self.cfg
        mark = fingerprint(cfg)
        if mark == self._mark and cfg is self.cfg:
            return False
        self.cfg, self._mark = cfg, mark
        self.items = load_all(cfg)
        log.info("add-ons reloaded: %s", ", ".join(a.name for a in self.working) or "none")
        return True

    def fire(self, event: str, *args: Any) -> List[Any]:
        """Calls event on every add-on that has it. Errors are logged, never raised."""
        results = []
        for addon in self.working:
            try:
                results.append(addon.call(event, *args))
            except Exception as e:
                log.warning("add-on '%s' %s failed: %s", addon.name, event, e, exc_info=True)
        return results

    def tick(self) -> None:
        for addon in self.working:
            try:
                addon._release_held()
            except Exception as e:
                log.warning("add-on '%s' held alerts: %s", addon.name, e)
        self.fire("on_tick")

    def allow_ring(self, alert: dict) -> bool:
        """on_ring: False from any add-on keeps the alert quiet; edits to the dict stick."""
        return all(result is not False for result in self.fire("on_ring", alert))


# ------------------------------------------------------------------ commands

def add_commands(sub: argparse._SubParsersAction, common: argparse.ArgumentParser,
                 items: List[Addon], taken: Dict[str, Any],
                 into: Dict[str, Callable[[argparse.Namespace], int]]) -> None:
    """Adds each add-on's command_NAME as `switchboard.py NAME`."""
    for addon in items:
        if addon.module is None:
            continue
        for name, (func, options) in sorted(addon.commands().items()):
            if not COMMAND_RE.match(name):
                addon.error = addon.error or f"command name '{name}' must be lowercase letters, digits or _"
                log.warning("add-on '%s': bad command name '%s', skipped", addon.name, name)
                continue
            if name in taken:
                addon.error = addon.error or f"command '{name}' is already a Switchboard command"
                log.warning("add-on '%s': command '%s' is already taken, skipped", addon.name, name)
                continue
            help_text = ((func.__doc__ or "").strip().splitlines() or [f"From the {addon.name} add-on."])[0]
            p = sub.add_parser(name, parents=[common], help=f"{help_text} [add-on: {addon.name}]",
                               description=(func.__doc__ or help_text).strip(),
                               formatter_class=argparse.RawDescriptionHelpFormatter)
            if callable(options):
                try:
                    options(p)
                except Exception as e:
                    addon.error = f"options_{name} failed: {e}"
                    continue
            else:
                p.add_argument("words", nargs="*", help="anything after the command name")
            into[name] = _runner(addon, func)
            taken[name] = func


def _runner(addon: Addon, func: Callable) -> Callable[[argparse.Namespace], int]:
    def run(args: argparse.Namespace) -> int:
        try:
            result = func(addon, args)
        except (AddonError, notes.NoteError, FileExistsError):
            raise  # printed as "Refused: <reason>", exit code 2
        except Exception as e:
            log.warning("add-on '%s' command failed", addon.name, exc_info=True)
            print(f"The {addon.name} add-on failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        return result if isinstance(result, int) else 0
    return run
