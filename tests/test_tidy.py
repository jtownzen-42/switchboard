import json
import os
import time
import unittest
from datetime import timedelta

from switchboard_lib import notes, posting, tidy
from tests.helpers import DAYTIME, BoardTestCase


def age(folder, minutes):
    """Pretend every file in folder was last changed `minutes` ago."""
    then = time.time() - minutes * 60
    for root, dirs, names in os.walk(folder):
        for name in dirs + names:
            os.utime(os.path.join(root, name), (then, then))
    os.utime(folder, (then, then))


class TidyTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.closed = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Closed one",
                                   now=DAYTIME)
        posting.close(self.board, self.closed.thread, sender="jason", now=DAYTIME + timedelta(minutes=5))
        self.open = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Old but open",
                                 now=DAYTIME - timedelta(days=60))
        for t in (self.closed.thread, self.open.thread):
            age(self.board_path / "threads" / t, 120)

    def snapshot(self):
        return sorted(str(p.relative_to(self.board_path)) for p in self.board_path.rglob("*")
                      if ".ledger" not in p.parts)

    def test_default_is_a_dry_run(self):
        before = self.snapshot()
        moves = tidy.plan(self.cfg)
        self.assertEqual([m.thread for m in moves], [self.closed.thread])
        self.assertEqual(moves[0].dst, f"done/2026-12/{self.closed.thread}")
        self.assertEqual(self.snapshot(), before)

    def test_apply_moves_only_closed_and_writes_ledger(self):
        result = tidy.apply(self.cfg, DAYTIME)
        self.assertEqual([m.thread for m in result.moves if m.done], [self.closed.thread])
        self.assertTrue((self.board_path / "done" / "2026-12" / self.closed.thread).is_dir())
        self.assertTrue((self.board_path / "threads" / self.open.thread).is_dir())
        ledger = json.loads((self.board_path / result.ledger).read_text())
        self.assertEqual(ledger["kind"], "tidy")
        self.assertEqual(ledger["moves"][0]["src"], f"threads/{self.closed.thread}")

    def test_recent_changes_are_skipped(self):
        age(self.board_path / "threads" / self.closed.thread, 5)
        result = tidy.apply(self.cfg, DAYTIME)
        self.assertFalse(result.moves[0].done)
        self.assertIn("changed 5 minutes ago", result.moves[0].skipped)
        self.assertEqual(result.ledger, "")

    def test_undo_puts_it_back_and_is_not_repeated(self):
        tidy.apply(self.cfg, DAYTIME)
        result = tidy.undo(self.cfg, DAYTIME + timedelta(minutes=1))
        self.assertEqual([m.done for m in result.moves], [True])
        self.assertTrue((self.board_path / "threads" / self.closed.thread).is_dir())
        self.assertFalse((self.board_path / "done" / "2026-12" / self.closed.thread).exists())
        self.assertEqual(tidy.undo(self.cfg, DAYTIME + timedelta(minutes=2)).message, "Nothing to undo.")
        ledgers = sorted(p.name for p in (self.board_path / "done" / ".ledger").iterdir())
        self.assertEqual(len(ledgers), 2)  # one tidy file, one undo file; neither edited

    def test_undo_leaves_threads_written_to_after_the_tidy(self):
        tidy.apply(self.cfg, DAYTIME)
        moved = self.board_path / "done" / "2026-12" / self.closed.thread
        time.sleep(0.01)
        later = time.time() + 5
        (moved / "late.md").write_text("x")
        os.utime(moved / "late.md", (later, later))
        result = tidy.undo(self.cfg, DAYTIME + timedelta(minutes=1))
        self.assertIn("changed after the tidy", result.moves[0].skipped)
        self.assertTrue(moved.is_dir())

    def test_never_deletes(self):
        before = {p.name for p in self.board_path.rglob("*.md")}
        tidy.apply(self.cfg, DAYTIME)
        tidy.undo(self.cfg, DAYTIME)
        self.assertEqual({p.name for p in self.board_path.rglob("*.md")}, before)

    def test_reopen_brings_a_tidied_thread_back(self):
        tidy.apply(self.cfg, DAYTIME)
        posting.reopen(self.board, self.closed.thread, sender="martha")
        self.assertTrue((self.board_path / "threads" / self.closed.thread).is_dir())

    def test_cli(self):
        code, out, err = self.run_cli("tidy")
        self.assertIn("Would move 1 closed thread", out)
        code, data = self.run_json("tidy", "--apply")
        self.assertEqual(code, 0)
        self.assertTrue(data["ledger"].startswith("done/.ledger/"))
        code, data = self.run_json("tidy", "--undo")
        self.assertEqual(code, 0)
        self.assertTrue(data["moves"][0]["done"])


if __name__ == "__main__":
    unittest.main()
