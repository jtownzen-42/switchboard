import unittest
from datetime import timedelta

from switchboard_lib import digest, posting
from tests.helpers import DAYTIME, BoardTestCase


class DigestTests(BoardTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_config(expected_heartbeat_hours={})

    def test_waiting_closed_and_quiet(self):
        self.write_config(expected_heartbeat_hours={"martha": 24})
        ask = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Publish at $9?",
                           now=DAYTIME - timedelta(hours=3))
        done = posting.post(self.board, sender="gemini", to=["nyx"], kind="request", title="Logo",
                            now=DAYTIME - timedelta(hours=5))
        posting.close(self.board, done.thread, sender="gemini", now=DAYTIME - timedelta(hours=1))
        old = posting.post(self.board, sender="nyx", to=["gemini"], kind="request", title="Old one",
                           now=DAYTIME - timedelta(days=3))
        posting.close(self.board, old.thread, sender="nyx", now=DAYTIME - timedelta(days=2))
        d = digest.build(self.cfg, DAYTIME)
        self.assertEqual([t.id for t, _ in d.waiting], [ask.thread])
        self.assertEqual([t.id for t in d.closed], [done.thread])
        self.assertEqual([i.where for i in d.quiet], ["martha"])
        self.assertEqual(d.color(), "yellow")
        text = digest.render(self.cfg, d)
        self.assertIn("Publish at $9? (request from nyx, 3h)", text)
        self.assertIn("## Closed in the last day (1)", text)
        self.assertIn("- martha:", text)

    def test_newest_first(self):
        hour = timedelta(hours=1)
        asks = [posting.post(self.board, sender="nyx", to=["jason"], kind="request", title=f"ask {i}",
                             now=DAYTIME - (9 - i) * hour) for i in range(7)]
        d = digest.build(self.cfg, DAYTIME)
        self.assertEqual([t.id for t, _ in d.waiting], [a.thread for a in reversed(asks)])
        self.assertIn("ask 6", digest.short(d).split("\n")[1])
        for i, ask in enumerate(asks[:2]):
            posting.close(self.board, ask.thread, sender="nyx", now=DAYTIME - (2 - i) * hour)
        self.assertEqual([t.id for t in digest.build(self.cfg, DAYTIME).closed], [asks[1].thread, asks[0].thread])

    def test_send_writes_the_page_and_rings_once_a_day(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Yes?", now=DAYTIME)
        d = digest.build(self.cfg, DAYTIME)
        path = digest.write(self.cfg, d)
        self.assertEqual(path, self.board_path / "docs" / "DIGEST.md")
        self.assertTrue(digest.send(self.cfg, d, path))
        self.assertFalse(digest.send(self.cfg, digest.build(self.cfg, DAYTIME + timedelta(hours=2)), path))
        alerts = self.beacon_files()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["color"], "yellow")
        self.assertTrue(alerts[0]["message"].startswith("1 waiting on you."))
        self.assertTrue(alerts[0]["open"].endswith("DIGEST.md"))

    def test_quiet_day_writes_the_page_but_does_not_ring(self):
        d = digest.build(self.cfg, DAYTIME)
        digest.write(self.cfg, d)
        self.assertFalse(digest.send(self.cfg, d, None))
        self.assertIn("everyone's fine", (self.board_path / "docs" / "DIGEST.md").read_text(encoding="utf-8"))

    def test_only_closures_ring_blue(self):
        note = posting.post(self.board, sender="nyx", to=["gemini"], kind="request", title="x", now=DAYTIME - timedelta(hours=2))
        posting.close(self.board, note.thread, sender="nyx", now=DAYTIME - timedelta(hours=1))
        d = digest.build(self.cfg, DAYTIME)
        self.assertTrue(digest.send(self.cfg, d, None))
        self.assertEqual(self.beacon_files()[0]["color"], "blue")

    def test_daily_rings_the_digest_not_also_the_audit(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Yes?")
        (self.board_path / "threads" / "stray (1).md").write_text("x", encoding="utf-8")  # an audit issue
        code, data = self.run_json("daily")
        self.assertTrue(data["rang"])
        self.assertEqual([a["agent"] for a in self.beacon_files()], ["Switchboard digest"])
        self.assertTrue((self.board_path / "docs" / "DIGEST.md").is_file())

    def test_digest_off_falls_back_to_the_audit_ring(self):
        self.write_config(daily_digest=False)
        (self.board_path / "threads" / "stray (1).md").write_text("x", encoding="utf-8")
        self.run_json("daily")
        self.assertEqual([a["agent"] for a in self.beacon_files()], ["Switchboard audit"])
        self.assertFalse((self.board_path / "docs" / "DIGEST.md").exists())

    def test_cli(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Yes?")
        code, data = self.run_json("digest")
        self.assertEqual(code, 1)
        self.assertEqual(len(data["waiting"]), 1)
        self.assertEqual(self.beacon_files(), [])


if __name__ == "__main__":
    unittest.main()
