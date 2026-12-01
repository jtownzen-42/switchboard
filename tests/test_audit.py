import json
import os
import unittest
from datetime import timedelta

from switchboard_lib import audit, notes, posting
from tests.helpers import DAYTIME, BoardTestCase


class AuditTests(BoardTestCase):
    def post(self, sender="nyx", title="Ship it", when=DAYTIME, to=("jason",)):
        return posting.post(self.board, sender=sender, to=list(to), kind="request", title=title, now=when)

    def categories(self, now=DAYTIME):
        return sorted({i.category for i in audit.run(self.cfg, now)})

    def test_clean_board(self):
        self.post(sender="martha")
        self.assertEqual(audit.run(self.cfg, DAYTIME + timedelta(hours=1)), [])
        self.assertEqual(audit.summary([]), "All clear. Nothing on the board needs you.")

    def test_audit_changes_nothing_on_the_board(self):
        self.post()
        before = sorted((str(p), p.stat().st_mtime_ns) for p in self.board_path.rglob("*"))
        audit.run(self.cfg, DAYTIME + timedelta(days=30))
        after = sorted((str(p), p.stat().st_mtime_ns) for p in self.board_path.rglob("*"))
        self.assertEqual(before, after)

    def test_stale_open_thread(self):
        self.post(sender="martha", when=DAYTIME - timedelta(days=8))
        self.assertIn("stale", self.categories())

    def test_closed_not_moved(self):
        note = self.post(sender="martha")
        posting.close(self.board, note.thread, sender="jason", now=DAYTIME)
        self.assertNotIn("not_moved", self.categories(DAYTIME + timedelta(hours=2)))
        self.assertIn("not_moved", self.categories(DAYTIME + timedelta(days=2)))

    def test_bad_note_and_broken_link(self):
        note = self.post(sender="martha")
        folder = self.board_path / "threads" / note.thread
        bad = notes.build(thread="20261201-elsewhere", sender="martha", to=["jason"], kind="reply", body="x",
                          when=DAYTIME, in_reply_to="20261201-000000Z-nyx-request-0000")
        (folder / f"{bad.id}.md").write_text(notes.render(bad))
        (folder / "notes.txt").write_text("stray")
        issues = audit.run(self.cfg, DAYTIME)
        self.assertIn("bad_note", {i.category for i in issues})
        details = " ".join(i.detail for i in issues if i.category == "broken_link")
        self.assertIn("in_reply_to", details)
        self.assertIn("not a note", details)

    def test_duplicates(self):
        note = self.post(sender="martha")
        copy = self.board_path / "done" / "2026-11" / note.thread
        copy.mkdir(parents=True)
        src = self.board_path / "threads" / note.thread / f"{note.id}.md"
        (copy / src.name).write_text(src.read_text())
        details = [i.detail for i in audit.run(self.cfg, DAYTIME) if i.category == "duplicate"]
        self.assertTrue(any("note id also at" in d for d in details))
        self.assertTrue(any("thread also at" in d for d in details))

    def test_conflict_copies(self):
        note = self.post(sender="martha")
        src = self.board_path / "threads" / note.thread / f"{note.id}.md"
        (src.parent / f"{note.id} (1).md").write_text(src.read_text())
        (self.board_path / "docs" / "SPEC (2).md").write_text("x")
        conflicts = [i.where for i in audit.run(self.cfg, DAYTIME) if i.category == "conflict"]
        self.assertEqual(len(conflicts), 2)

    def test_google_docs_are_flagged(self):
        self.post(sender="martha")
        (self.board_path / "inbox" / "note.gdoc").write_text("{}")
        (self.board_path / "docs" / "FACTS.gsheet").write_text("{}")
        flagged = sorted(i.where for i in audit.run(self.cfg, DAYTIME) if i.category == "google_doc")
        self.assertEqual(flagged, ["docs/FACTS.gsheet", "inbox/note.gdoc"])

    def test_unsigned_owner_claim(self):
        note = self.post(sender="martha")
        fake = notes.build(thread=note.thread, sender="jason", to=["martha"], kind="approval", body="yes",
                           when=DAYTIME)
        fake.fields["source"] = notes.BEACON_SOURCE
        (self.board_path / "threads" / note.thread / f"{fake.id}.md").write_text(notes.render(fake))
        self.assertIn("fake_owner", self.categories())

    def test_signed_owner_reply_passes(self):
        key_hex = "ab" * 32
        self.local_dir.mkdir(parents=True, exist_ok=True)
        (self.local_dir / "beacon.key").write_text(key_hex)
        note = self.post(sender="martha")
        real = notes.build(thread=note.thread, sender="jason", to=["martha"], kind="approval", body="Approved.",
                           when=DAYTIME + timedelta(minutes=1), in_reply_to=note.id)
        real.fields["source"] = notes.BEACON_SOURCE
        real.fields["signature"] = notes.sign(real, key_hex.encode())
        (self.board_path / "threads" / note.thread / f"{real.id}.md").write_text(notes.render(real))
        self.assertEqual(audit.run(self.cfg, DAYTIME + timedelta(hours=1)), [])

    def test_inbox_waiting_and_rejected(self):
        drop = self.board_path / "inbox" / "waiting.md"
        drop.write_text("x")
        old = DAYTIME.timestamp() - 3600
        os.utime(drop, (old, old))
        (self.board_path / "inbox" / "rejected").mkdir()
        (self.board_path / "inbox" / "rejected" / "bad.md").write_text("x")
        (self.board_path / "inbox" / "rejected" / "bad.md.err.txt").write_text("why")
        issues = [i for i in audit.run(self.cfg, DAYTIME) if i.category == "inbox"]
        self.assertEqual(len(issues), 2)

    def test_quiet_agents_only_from_heartbeat_list(self):
        self.post(sender="nyx")  # nyx is not in expected_heartbeat_hours, so never flagged
        quiet = [i.where for i in audit.run(self.cfg, DAYTIME) if i.category == "quiet_agent"]
        self.assertEqual(quiet, ["martha"])
        self.post(sender="martha", title="checking in", when=DAYTIME)
        self.assertNotIn("quiet_agent", self.categories(DAYTIME + timedelta(hours=23)))
        self.assertIn("quiet_agent", self.categories(DAYTIME + timedelta(hours=25)))

    def test_unreadable_board(self):
        self.write_config(board_path=str(self.tmp / "gone"))
        self.assertEqual(self.categories(), ["unreadable"])

    def test_ring_at_most_once_a_day_and_silent_when_clean(self):
        self.post(sender="martha")
        self.assertFalse(audit.ring_if_needed(self.cfg, audit.run(self.cfg, DAYTIME), DAYTIME))
        issues = audit.run(self.cfg, DAYTIME + timedelta(days=9))
        self.assertTrue(issues)
        self.assertTrue(audit.ring_if_needed(self.cfg, issues, DAYTIME + timedelta(days=9)))
        self.assertFalse(audit.ring_if_needed(self.cfg, issues, DAYTIME + timedelta(days=9, hours=1)))
        self.assertTrue(audit.ring_if_needed(self.cfg, issues, DAYTIME + timedelta(days=10)))
        colours = [a["color"] for a in self.beacon_files()]
        self.assertEqual(colours, ["yellow", "yellow"])

    def test_cli_report(self):
        code, out, err = self.run_cli("audit")
        self.assertEqual(code, 1)  # martha has never posted
        self.assertTrue(out.startswith("1 thing needs you"))
        self.assertIn("Agents gone quiet:", out)
        code, data = self.run_json("audit")
        self.assertEqual(data["issues"][0]["category"], "quiet_agent")


if __name__ == "__main__":
    unittest.main()
