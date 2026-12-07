"""Alert sounds an agent can pick for its Beacon ring (`--sound`), and where they come from.

Agent Beacon plays the sound. It knows two kinds:
  - built in: the tones Beacon has always made, plus short sound files that ship with Beacon
    (cha-ching, siren, bell, laugh). Every one is free to share; Beacon's sounds/CREDITS.md says why.
  - the owner's own: any .wav dropped in Beacon's sounds folder (%APPDATA%\\AgentBeacon\\sounds on
    Windows). An agent picks it by file name without .wav: chime-2.wav is `--sound chime-2`.

An unknown name never fails a note: Beacon plays the colour's usual sound instead.
Safety lives in two places. The bridge rings a loud sound (siren, urgent) at most once per thread
per hour, like red. Beacon plays a sound once at the owner's volume, cuts it at 3 seconds, and plays
a sound file only when the alert carries Switchboard's signature (so only the bridge, which applies
these limits, can choose one).
"""
from __future__ import annotations

import os
import re
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .config import Config

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
MAX_SECONDS = 3.0
MAX_BYTES = 1_000_000

# name -> what it sounds like. "default" means: the colour's usual sound.
BUILTIN = {
    "default": "the colour's usual sound (what you get with no --sound)",
    "cha-ching": "cash register, for a sale or money in",
    "siren": "short siren; loud, so it rings at most once per thread per hour",
    "bell": "one clear bell strike",
    "laugh": "a playful little laugh",
    "chime": "three rising notes",
    "success": "four rising notes (green's usual sound)",
    "question": "three rising notes, asking (yellow's usual sound)",
    "warning": "falling two-note warble (orange's usual sound)",
    "info": "two soft notes (blue's usual sound)",
    "urgent": "fast high alarm (red's usual sound); loud, at most once per thread per hour",
    "silent": "no sound: the light only",
}
LOUD = frozenset({"siren", "urgent"})  # capped like red: once per thread per hour


def clean_name(text: Optional[str]) -> str:
    """The sound name as Beacon expects it (lowercase, no .wav), or '' if it can't be a name."""
    name = (text or "").strip().lower()
    if name.endswith(".wav"):
        name = name[:-4]
    return name if NAME_RE.match(name) else ""


def beacon_name(name: str) -> str:
    """What goes in the alert's `sound` field: 'auto' means the colour's usual sound."""
    name = clean_name(name)
    return "auto" if name in ("", "default", "auto") else name


def sounds_dir(cfg: Config) -> Optional[Path]:
    """The owner's sounds folder: config `sounds_dir`, else Agent Beacon's (on Windows)."""
    if cfg.sounds_dir is not None:
        return cfg.sounds_dir
    base = os.environ.get("APPDATA")
    return Path(base) / "AgentBeacon" / "sounds" if base else None


@dataclass
class Sound:
    name: str
    source: str          # built-in or the file's path
    about: str = ""
    seconds: float = 0.0
    problem: str = ""    # why Beacon won't play it (it falls back to the default instead)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def check_file(path: Path) -> Sound:
    name = clean_name(path.name)
    sound = Sound(name=name or path.stem, source=str(path))
    if not name:
        sound.problem = "file name must be letters, digits, - or _ (max 40) then .wav"
        return sound
    try:
        size = path.stat().st_size
        if size > MAX_BYTES:
            sound.problem = f"over {MAX_BYTES // 1000} KB"
            return sound
        with wave.open(str(path), "rb") as w:
            if w.getcomptype() != "NONE" or w.getsampwidth() not in (1, 2):
                sound.problem = "not plain 8- or 16-bit PCM .wav"
                return sound
            sound.seconds = round(w.getnframes() / float(w.getframerate() or 1), 2)
    except (OSError, wave.Error, EOFError) as e:
        sound.problem = f"not a readable .wav ({e})"
        return sound
    if sound.seconds > MAX_SECONDS:
        sound.about = f"longer than {MAX_SECONDS:g} s: Beacon plays the first {MAX_SECONDS:g} s"
    return sound


def user_sounds(cfg: Config) -> List[Sound]:
    folder = sounds_dir(cfg)
    if folder is None or not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() == ".wav" and not path.name.startswith((".", "~")):
            found.append(check_file(path))
    return found


def available(cfg: Config) -> List[Sound]:
    """Every sound name an agent can use: built in first, then the owner's own files."""
    builtin = [Sound(name=n, source="built-in", about=a) for n, a in BUILTIN.items()]
    return builtin + user_sounds(cfg)


def known(cfg: Config, name: str) -> bool:
    name = clean_name(name)
    return name in BUILTIN or any(s.name == name and not s.problem for s in user_sounds(cfg))
