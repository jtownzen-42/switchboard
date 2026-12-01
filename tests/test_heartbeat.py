import os
import unittest
from datetime import timedelta

from switchboard_lib import audit, heartbeat, posting
from switchboard_lib.notes import NoteError
from tests.helpers import DAYTIME, BoardTestCase


class HeartbeatTests(BoardTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.board_path / "heartbeats").mkdir()

    def quiet(self, now):
        return [i for i in audit.run(self.cfg, now) if i.category == "quiet_agent"]

    def test_checkin_keeps_martha_from_being_quiet(self):
        self.assertEqual(len(self.quiet(DAYTIME)), 1)
        heartbeat.beat(self.board, "martha", "reviewing listings", now=DAYTIME - timedelta(hours=2))
        self.assertEqual(self.quiet(DAYTIME), [])
        self.assertEqual(len(self.quiet(DAYTIME + timedelta(hours=23))), 1)

    def test_post_or_checkin_whichever_is_later(self):
        heartbeat.beat(self.board, "martha", now=DAYTIME - timedelta(days=3))
        posting.post(self.board, sender="martha", to=["nyx"], kind="update", title="hi", now=DAYTIME - timedelta(hours=1))
        self.assertEqual(self.quiet(DAYTIME), [])

    def test_touched_file_counts_by_modified_time(self):
        path = self.board_path / "heartbeats" / "martha.txt"
        path.write_text("alive", encoding="utf-8")
        stamp = (DAYTIME - timedelta(hours=1)).timestamp()
        os.utime(path, (stamp, stamp))
        self.assertEqual(heartbeat.read_all(self.board, DAYTIME)["martha"].timestamp(), stamp)
        self.assertEqual(self.quiet(DAYTIME), [])

    def test_only_agents_check_in_and_strays_are_ignored(self):
        with self.assertRaises(NoteError):
            heartbeat.beat(self.board, "jason")
        with self.assertRaises(NoteError):
            heartbeat.beat(self.board, "bob")
        (self.board_path / "heartbeats" / "bob.txt").write_text("last: 2026-12-01T00:00:00Z", encoding="utf-8")
        (self.board_path / "heartbeats" / ".tmp.nyx.txt").write_text("x", encoding="utf-8")
        self.assertEqual(heartbeat.read_all(self.board, DAYTIME), {})

    def test_cli_heartbeat_and_alive(self):
        code, data = self.run_json("heartbeat", "--from", "nyx", "--note", "drafting copy")
        self.assertEqual(code, 0)
        code, data = self.run_json("alive")
        self.assertEqual(code, 1)  # martha is expected daily and has never been seen
        rows = {r["agent"]: r for r in data}
        self.assertTrue(rows["nyx"]["last_checkin"])
        self.assertEqual(rows["nyx"]["note"], "drafting copy")
        self.assertTrue(rows["martha"]["quiet"])
        code, data = self.run_json("heartbeat", "--from", "martha")
        code, data = self.run_json("alive")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
