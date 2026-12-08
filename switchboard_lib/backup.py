"""`switchboard.py backup` and `restore`.

Backup: one dated zip of the whole board in backup_dir, checked file by file after writing.
Keeps the newest zip of each of the last 14 days and of each of the last 8 weeks.
Restore: copies one file or everything out of a zip into a separate folder, never onto the board.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional

from . import beacon, files, notes
from .board import Board, BoardError
from .config import Config

NAME_RE = re.compile(r"^switchboard-(\d{8})-(\d{6})\.zip$")
MANIFEST = "switchboard-manifest.json"


class BackupError(Exception):
    pass


@dataclass
class BackupResult:
    zip_path: str = ""
    files: int = 0
    bytes: int = 0
    verified: bool = False
    skipped: List[str] = field(default_factory=list)  # Google Docs etc.: cloud-only, nothing to copy
    pruned: List[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def board_files(board: Board, backup_dir: Path, skipped: Optional[List[str]] = None) -> List[Path]:
    """Every file on the board except temp files, anything inside the backup folder itself and
    Google Docs/Sheets/Slides (Drive keeps those in the cloud; they can't be read from the PC).
    Skipped Google files are added to `skipped` as board-relative paths."""
    found = []
    for path in sorted(board.root.rglob("*")):
        if not path.is_file() or path.name.startswith(files.TEMP_PREFIX):
            continue
        if files.is_inside(path, backup_dir):
            continue
        if files.is_google_native(path):
            if skipped is not None:
                skipped.append(path.relative_to(board.root).as_posix())
            continue
        found.append(path)
    return found


def backup(cfg: Config, now: Optional[datetime] = None, ring_on_failure: bool = True) -> BackupResult:
    now = now or datetime.now(timezone.utc)
    result = BackupResult()
    try:
        _backup(cfg, now, result)
    except (BackupError, BoardError, OSError, zipfile.BadZipFile) as e:
        result.error = str(e)
        if ring_on_failure:
            beacon.ring_problem(cfg, "backup-failed", f"Switchboard backup failed: {e}", now)
    return result


def _backup(cfg: Config, now: datetime, result: BackupResult) -> None:
    board = Board(cfg)
    board.check_readable()
    backup_dir = cfg.backup_dir
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = cfg.local(now).strftime("%Y%m%d-%H%M%S")
    final = backup_dir / f"switchboard-{stamp}.zip"
    tmp = backup_dir / f"{files.TEMP_PREFIX}{final.name}"

    # A backup that failed before (an older Switchboard) may have left its half-written zip.
    for old in backup_dir.glob(f"{files.TEMP_PREFIX}switchboard-*.zip"):
        if NAME_RE.match(old.name[len(files.TEMP_PREFIX):]):
            try:
                old.unlink()
            except OSError:
                pass
    try:
        _write_and_verify(board, backup_dir, tmp, now, result)
        files.retry(lambda: tmp.replace(final))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    result.zip_path = str(final)
    result.verified = True
    result.pruned = prune(cfg, now)


def _write_and_verify(board: Board, backup_dir: Path, tmp: Path, now: datetime, result: BackupResult) -> None:
    expected: Dict[str, str] = {}
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in board_files(board, backup_dir, result.skipped):
            data = files.read_bytes(path)
            name = path.relative_to(board.root).as_posix()
            zf.writestr(name, data)
            expected[name] = _sha256(data)
            result.bytes += len(data)
        zf.writestr(MANIFEST, json.dumps({"created": notes.iso(now), "board": str(board.root),
                                          "files": expected, "skipped_google_files": result.skipped},
                                         indent=1))
    result.files = len(expected)

    # Verify: reopen the zip and check every file against what was read from the board.
    with zipfile.ZipFile(tmp) as zf:
        bad = zf.testzip()
        if bad:
            raise BackupError(f"zip is damaged at {bad}")
        names = set(zf.namelist()) - {MANIFEST}
        if names != set(expected):
            raise BackupError("zip does not list the same files that were read")
        for name, digest in expected.items():
            if _sha256(zf.read(name)) != digest:
                raise BackupError(f"{name} in the zip does not match the board")


def prune(cfg: Config, now: datetime) -> List[str]:
    """Deletes old backup zips (only Switchboard's own zips) beyond the daily and weekly keep counts."""
    zips = []
    for path in cfg.backup_dir.glob("switchboard-*.zip"):
        m = NAME_RE.match(path.name)
        if m:
            zips.append((datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"), path))
    zips.sort(reverse=True)  # newest first
    keep = set()
    days, weeks = [], []
    for when, path in zips:
        day = when.date()
        week = day.isocalendar()[:2]
        if day not in days and len(days) < cfg.keep_daily:
            days.append(day)
            keep.add(path)
        if week not in weeks and len(weeks) < cfg.keep_weekly:
            weeks.append(week)
            keep.add(path)
    removed = []
    for _, path in zips:
        if path not in keep:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def list_backups(cfg: Config) -> List[Path]:
    if not cfg.backup_dir or not cfg.backup_dir.is_dir():
        return []
    return sorted(p for p in cfg.backup_dir.glob("switchboard-*.zip") if NAME_RE.match(p.name))


def restore(cfg: Config, zip_path: Path, target: Path, only: Optional[str] = None) -> List[str]:
    """Extracts the zip (or one file of it) into target. Refuses to write into the live board
    or over a file that already exists. Returns the board-relative paths written."""
    if files.is_inside(target, cfg.board_path) or files.is_inside(cfg.board_path, target):
        raise BackupError(f"restore target {target} overlaps the live board; pick a separate folder")
    with zipfile.ZipFile(zip_path) as zf:
        manifest = json.loads(zf.read(MANIFEST)) if MANIFEST in zf.namelist() else {"files": {}}
        names = [n for n in zf.namelist() if n != MANIFEST and not n.endswith("/")]
        if only:
            wanted = only.replace("\\", "/").strip("/")
            names = [n for n in names if n == wanted]
            if not names:
                raise BackupError(f"{only} is not in {zip_path.name}")
        written = []
        for name in names:
            parts = PurePosixPath(name).parts
            if PurePosixPath(name).is_absolute() or ".." in parts or ":" in parts[0]:
                raise BackupError(f"unsafe path in zip: {name}")
            dest = target.joinpath(*parts)
            if dest.exists():
                raise BackupError(f"{dest} already exists; restore into an empty folder")
            data = zf.read(name)
            digest = manifest["files"].get(name)
            if digest and _sha256(data) != digest:
                raise BackupError(f"{name} in the zip is damaged")
            files.write_atomic(dest, data)
            written.append(name)
    return written


def describe(result: BackupResult) -> str:
    if result.error:
        return f"Backup FAILED: {result.error}"
    mb = result.bytes / 1_000_000
    text = f"Backed up {result.files} files ({mb:.1f} MB) to {result.zip_path}. Verified: every file matches."
    if result.skipped:
        n = len(result.skipped)
        text += (f"\nSkipped {n} Google Doc{'s' if n != 1 else ''} (they live in Google Drive, not on this PC): "
                 + ", ".join(result.skipped))
    if result.pruned:
        text += f"\nRemoved {len(result.pruned)} old backup{'s' if len(result.pruned) != 1 else ''}: {', '.join(result.pruned)}"
    return text
