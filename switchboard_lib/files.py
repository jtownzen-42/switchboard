"""Safe file helpers for a board that lives in a synced folder (Google Drive for desktop).

Three rules keep the board healthy:
  1. Never edit a file in place. New content goes to a hidden temp file in the SAME folder,
     then os.replace() swaps it in. (A temp file on another drive can't be renamed onto G:.)
  2. Ignore anything whose name starts with a dot: temp files, the tidy ledger, Drive's own files.
  3. Retry reads and moves a few times, because Drive briefly locks files while it indexes them.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Callable, Iterator, TypeVar

T = TypeVar("T")

RETRY_DELAYS = (0.1, 0.3, 0.9)  # seconds between attempts; four tries in all
TEMP_PREFIX = ".tmp."
# How Drive for desktop shows Google Docs, Sheets, Slides and the like. They live only in the
# cloud: opening one on the PC fails (Windows says "Invalid argument"), so nothing can read them.
GOOGLE_NATIVE_SUFFIXES = frozenset({".gdoc", ".gsheet", ".gslides", ".gform", ".gdraw", ".gmap",
                                    ".gsite", ".gjam", ".gtable", ".gscript"})


def is_google_native(path: Path) -> bool:
    return path.suffix.lower() in GOOGLE_NATIVE_SUFFIXES

# Drive for desktop names a conflict copy like "note (1).md".
CONFLICT_RE = re.compile(r" \(\d+\)(\.[^.]+)?$")

_sleep: Callable[[float], None] = time.sleep  # tests swap this out to run fast


def is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def is_conflict_copy(path: Path) -> bool:
    return bool(CONFLICT_RE.search(path.name))


def retry(action: Callable[[], T]) -> T:
    """Runs action, retrying on transient errors. A missing or already-existing file fails at once."""
    for delay in RETRY_DELAYS:
        try:
            return action()
        except (FileNotFoundError, FileExistsError, IsADirectoryError, NotADirectoryError):
            raise
        except OSError:  # includes PermissionError (WinError 32: file in use)
            _sleep(delay)
    return action()


def read_text(path: Path) -> str:
    return retry(lambda: path.read_text(encoding="utf-8-sig"))


def read_bytes(path: Path) -> bytes:
    return retry(path.read_bytes)


def write_atomic(path: Path, data: str | bytes, *, overwrite: bool = False) -> Path:
    """Writes the whole file at once, so a reader never sees half of it.

    With overwrite=False (the default) an existing file is never replaced.
    """
    if isinstance(data, str):
        data = data.replace("\r\n", "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and path.exists():
        raise FileExistsError(f"{path} already exists")
    tmp = path.parent / f"{TEMP_PREFIX}{path.name}.{secrets.token_hex(3)}"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        retry(lambda: os.replace(tmp, path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def move(src: Path, dst: Path) -> Path:
    """Moves a file or folder, refusing to land on something that already exists."""
    if dst.exists():
        raise FileExistsError(f"{dst} already exists")
    dst.parent.mkdir(parents=True, exist_ok=True)
    retry(lambda: shutil.move(str(src), str(dst)))
    return dst


def visible_children(folder: Path) -> Iterator[Path]:
    """Files and folders directly inside folder, sorted, skipping hidden ones."""
    if not folder.is_dir():
        return iter(())
    return iter(sorted(p for p in folder.iterdir() if not is_hidden(p)))


def newest_mtime(folder: Path, files_only: bool = False) -> float:
    """The latest modification time of the folder or anything in it (0 if empty or missing)."""
    latest = 0.0
    for root, dirs, names in os.walk(folder):
        for name in names if files_only else dirs + names:
            try:
                latest = max(latest, os.stat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    if not files_only:
        try:
            latest = max(latest, folder.stat().st_mtime)
        except OSError:
            pass
    return latest


def is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False
