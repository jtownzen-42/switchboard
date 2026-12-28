"""Shared test setup: every test gets its own throwaway board, local folder and Beacon inbox."""
from __future__ import annotations

import io
import logging
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from switchboard_lib import cli, config, files, flags, notes
from switchboard_lib.board import TOP_FOLDERS, Board

files._sleep = lambda seconds: None  # retries run instantly in tests
logging.getLogger("switchboard").addHandler(logging.NullHandler())  # keep test output clean

# 2026-12-01 20:00 UTC is 14:00 in Chicago: outside the default quiet hours (01:00-13:00).
DAYTIME = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)
# 2026-12-01 10:00 UTC is 04:00 in Chicago: inside quiet hours.
QUIET = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


class BoardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="switchboard-test-"))
        self.board_path = self.tmp / "board"
        for name in TOP_FOLDERS:
            (self.board_path / name).mkdir(parents=True)
        self.beacon_inbox = self.tmp / "beacon-inbox"
        self.local_dir = self.tmp / "local"
        self.raw_config = {
            "board_path": str(self.board_path),
            "owner": "jason",
            "lead_agent": "martha",
            "agents": ["martha", "nyx", "claude", "gemini"],
            "timezone": "America/Chicago",
            "quiet_hours": {"start": "01:00", "end": "13:00"},
            "beacon_inbox": str(self.beacon_inbox),
            "local_dir": str(self.local_dir),
            "expected_heartbeat_hours": {"martha": 24},
        }
        self.config_path = self.tmp / "switchboard.config.json"
        self.write_config()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, **changes) -> None:
        self.raw_config.update(changes)
        self.config_path.write_text(json.dumps(self.raw_config), encoding="utf-8")
        self.cfg = config.load(str(self.config_path))
        self.board = Board(self.cfg)

    def make_key(self) -> bytes:
        """The Beacon key, as setup would make it."""
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.beacon_key_path.write_text("ab" * 32, encoding="utf-8")
        return b"ab" * 32

    def flag(self, note_id: str, value: str, when: datetime, *, key: bytes = b"ab" * 32, by: str = "jason", **changes):
        """What Agent Beacon writes when the owner presses a flag. `changes` breaks a line on purpose."""
        fields = {"note": note_id, "flag": value, "by": by, "at": notes.iso(when, millis=True)}
        fields["signature"] = flags.sign(*fields.values(), key)
        fields.update(changes)
        text = "".join(f"{k}: {v}\n" for k, v in fields.items() if v is not None)
        return files.write_atomic(flags.folder(self.board) / f"{note_id}.txt", text, overwrite=True)

    def run_cli(self, *argv: str, stdin: str = ""):
        """Runs the CLI like a user would. Returns (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        import sys
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(list(argv) + ["--config", str(self.config_path)])
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def run_json(self, *argv: str):
        code, out, err = self.run_cli(*argv, "--json")
        return code, json.loads(out) if out.strip() else None

    def beacon_files(self):
        if not self.beacon_inbox.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.beacon_inbox.glob("*.json"))]
