import json
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unittest import mock

from switchboard_lib import backup, files, posting
from tests.helpers import DAYTIME, BoardTestCase


class BackupTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.note = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Keep me", now=DAYTIME)
        (self.board_path / "done" / ".ledger").mkdir(parents=True)
        (self.board_path / "done" / ".ledger" / "x-tidy.json").write_text("{}")
        (self.board_path / "threads" / ".tmp.half-written").write_text("skip me")
        self.make_key()
        self.flag(self.note.id, "done", DAYTIME)
        self.note_rel = f"threads/{self.note.thread}/{self.note.id}.md"

    def test_backup_is_verified_and_complete(self):
        result = backup.backup(self.cfg, DAYTIME)
        self.assertEqual(result.error, "")
        self.assertTrue(result.verified)
        path = Path(result.zip_path)
        self.assertEqual(path.parent, self.local_dir / "backups")  # local disk by default, not Drive
        self.assertRegex(path.name, r"^switchboard-20261201-140000\.zip$")
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        self.assertIn(self.note_rel, names)
        self.assertIn("done/.ledger/x-tidy.json", names)
        self.assertIn(f"docs/flags/{self.note.id}.txt", names)
        self.assertNotIn("threads/.tmp.half-written", names)
        self.assertEqual(list(path.parent.glob(".tmp.*")), [])

    def test_google_docs_are_skipped_not_fatal(self):
        # Drive shows a Google Doc as a .gdoc that can't be opened on the PC ("Invalid argument").
        gdoc = self.board_path / "heartbeats" / "gemini.gdoc"
        gdoc.parent.mkdir(parents=True, exist_ok=True)
        gdoc.write_text("{}")
        real_read = files.read_bytes

        def read(path):
            if path.suffix == ".gdoc":
                raise OSError(22, "Invalid argument")
            return real_read(path)

        with mock.patch.object(files, "read_bytes", read):
            result = backup.backup(self.cfg, DAYTIME, ring_on_failure=False)
        self.assertEqual(result.error, "")
        self.assertEqual(result.skipped, ["heartbeats/gemini.gdoc"])
        with zipfile.ZipFile(result.zip_path) as zf:
            self.assertNotIn("heartbeats/gemini.gdoc", zf.namelist())
            manifest = json.loads(zf.read(backup.MANIFEST))
        self.assertEqual(manifest["skipped_google_files"], ["heartbeats/gemini.gdoc"])
        self.assertIn("Skipped 1 Google Doc", backup.describe(result))

    def test_a_failed_backup_leaves_no_half_written_zip(self):
        backup_dir = self.local_dir / "backups"
        backup_dir.mkdir(parents=True)
        (backup_dir / ".tmp.switchboard-20261130-124500.zip").write_bytes(b"left by an old failure")
        with mock.patch.object(files, "read_bytes", side_effect=OSError(22, "Invalid argument")):
            result = backup.backup(self.cfg, DAYTIME, ring_on_failure=False)
        self.assertIn("Invalid argument", result.error)
        self.assertEqual(list(backup_dir.glob(".tmp.*")), [])

    def test_backup_inside_board_does_not_zip_itself(self):
        self.write_config(backup_dir=str(self.board_path / "backups"))
        first = backup.backup(self.cfg, DAYTIME)
        second = backup.backup(self.cfg, DAYTIME + timedelta(hours=1))
        with zipfile.ZipFile(second.zip_path) as zf:
            self.assertFalse(any(n.startswith("backups/") for n in zf.namelist()))
        self.assertEqual(first.files, second.files)

    def test_retention_keeps_14_daily_and_8_weekly(self):
        folder = self.local_dir / "backups"
        folder.mkdir(parents=True)
        start = datetime(2026, 6, 1, 12, 0)
        for day in range(120):
            for hour in (1, 13):
                when = start + timedelta(days=day, hours=hour - 12)
                (folder / f"switchboard-{when:%Y%m%d-%H%M%S}.zip").write_bytes(b"")
        (folder / "my-own-file.zip").write_bytes(b"")
        backup.prune(self.cfg, DAYTIME)
        kept = sorted(p.name for p in folder.glob("switchboard-*.zip"))
        last = start + timedelta(days=119)
        daily = {f"switchboard-{last - timedelta(days=d):%Y%m%d}-130000.zip" for d in range(14)}
        self.assertTrue(daily <= set(kept))
        weeks = {datetime.strptime(n[12:20], "%Y%m%d").isocalendar()[:2] for n in kept}
        self.assertEqual(len(weeks), 8)
        self.assertLessEqual(len(kept), 14 + 8)
        self.assertTrue((folder / "my-own-file.zip").exists())  # never touches other files

    def test_restore_one_file_and_everything(self):
        result = backup.backup(self.cfg, DAYTIME)
        one = self.tmp / "restore-one"
        written = backup.restore(self.cfg, Path(result.zip_path), one, only=self.note_rel)
        self.assertEqual(written, [self.note_rel])
        original = (self.board_path / self.note_rel).read_bytes()
        self.assertEqual((one / self.note_rel).read_bytes(), original)

        everything = self.tmp / "restore-all"
        written = backup.restore(self.cfg, Path(result.zip_path), everything)
        self.assertEqual(len(written), result.files)
        self.assertEqual((everything / self.note_rel).read_bytes(), original)

    def test_restore_refuses_the_live_board_and_existing_files(self):
        result = backup.backup(self.cfg, DAYTIME)
        for target in (self.board_path, self.board_path / "threads", self.tmp):
            with self.subTest(target=target):
                with self.assertRaises(backup.BackupError):
                    backup.restore(self.cfg, Path(result.zip_path), target)
        out = self.tmp / "out"
        backup.restore(self.cfg, Path(result.zip_path), out, only=self.note_rel)
        with self.assertRaises(backup.BackupError):
            backup.restore(self.cfg, Path(result.zip_path), out, only=self.note_rel)

    def test_restore_detects_a_damaged_file(self):
        result = backup.backup(self.cfg, DAYTIME)
        damaged = self.tmp / "damaged.zip"
        with zipfile.ZipFile(result.zip_path) as src, zipfile.ZipFile(damaged, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                dst.writestr(name, b"changed" if name == self.note_rel else data)
        with self.assertRaises(backup.BackupError):
            backup.restore(self.cfg, damaged, self.tmp / "out", only=self.note_rel)

    def test_failure_rings_red(self):
        self.write_config(board_path=str(self.tmp / "gone"))
        result = backup.backup(self.cfg, DAYTIME)
        self.assertIn("not found", result.error)
        self.assertEqual([a["color"] for a in self.beacon_files()], ["red"])

    def test_cli_backup_list_restore_daily(self):
        code, data = self.run_json("backup")
        self.assertEqual(code, 0, data)
        code, listed = self.run_json("backup", "--list")
        self.assertEqual(len(listed), 1)
        out = self.tmp / "cli-restore"
        code, data = self.run_json("restore", "latest", "--to", str(out), "--file", self.note_rel)
        self.assertEqual(code, 0)
        self.assertTrue((out / self.note_rel).is_file())
        code, out_text, err = self.run_cli("restore", "latest", "--to", str(self.board_path))
        self.assertEqual(code, 2)
        self.assertIn("overlaps the live board", err)
        code, data = self.run_json("daily")
        self.assertEqual(code, 0)
        self.assertTrue(data["backup"]["verified"])
        self.assertTrue(data["tidy"]["applied"])

    def test_daily_tidies_closed_threads_before_the_backup(self):
        import os, time
        posting.close(self.board, self.note.thread, sender="jason")
        old = time.time() - 3600
        folder = self.board_path / "threads" / self.note.thread
        for p in list(folder.iterdir()) + [folder]:
            os.utime(p, (old, old))
        code, data = self.run_json("daily")
        self.assertEqual(code, 0)
        self.assertEqual([m["thread"] for m in data["tidy"]["moves"] if m["done"]], [self.note.thread])
        import zipfile
        with zipfile.ZipFile(data["backup"]["zip_path"]) as zf:
            self.assertTrue(any(n.startswith("done/") and self.note.thread in n for n in zf.namelist()))


if __name__ == "__main__":
    unittest.main()
