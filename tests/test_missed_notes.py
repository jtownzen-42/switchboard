"""Ways a note could go missing, look answered when it wasn't, or ring twice."""
import os
import time
from datetime import timedelta
from unittest import mock

from switchboard_lib import posting, state, urgent
from switchboard_lib.bridge import Bridge
from tests.helpers import DAYTIME, BoardTestCase

THREAD = "20261201-burn-queue"
FIRST = "20261201-192454Z-nyx-request-098a"
SECOND = "20261201-192902Z-nyx-reply-048e"
ANSWER = "20261201-192930Z-claude-reply-8e41"
DROP = "20261201-195500Z-nyx-request-aaaa"


def text(note_id, to, created, reply_to="", extra="", thread=THREAD):
    sender, kind = note_id.split("-")[2:4]
    return (f"---\nid: {note_id}\nthread: {thread}\nfrom: {sender}\nto: {to}\nkind: {kind}\npriority: normal\n"
            f"created: {created}\n" + (f"in_reply_to: {reply_to}\n" if reply_to else "") + extra + "---\nHello\n")


class AnsweredTests(BoardTestCase):
    def put(self, *args, **kw):
        folder = self.board.threads_dir / THREAD
        folder.mkdir(exist_ok=True)
        (folder / f"{args[0]}.md").write_text(text(*args, **kw), encoding="utf-8")

    def waiting(self, name="claude"):
        note = self.board.get(THREAD).waiting_on(name)
        return note.id if note else None

    def test_note_that_crossed_with_the_answer_still_waits(self):
        # The live board, Dec 28: the answer to FIRST was stamped 33 seconds ahead of the clock, so
        # SECOND, filed after it, sorted before it and looked answered.
        self.put(FIRST, "claude", "2026-12-01T19:24:54Z")
        self.put(ANSWER, "nyx", "2026-12-01T19:29:30Z", FIRST)
        self.assertIsNone(self.waiting())
        self.put(SECOND, "claude", "2026-12-01T19:29:02Z")
        self.assertEqual(self.waiting(), SECOND)

    def test_answer_stamped_before_the_note_it_names_counts(self):
        self.put(FIRST, "claude", "2026-12-01T19:24:54Z")
        self.put("20261201-192400Z-claude-reply-1111", "nyx", "2026-12-01T19:24:00Z", FIRST)
        self.assertIsNone(self.waiting())

    def test_answer_without_a_name_covers_everything_before_it(self):
        self.put(FIRST, "claude", "2026-12-01T19:24:54Z")
        self.put(SECOND, "claude", "2026-12-01T19:29:02Z")
        self.put(ANSWER, "nyx", "2026-12-01T19:29:30Z")
        self.assertIsNone(self.waiting())

    def test_urgent_item_clears_when_the_note_was_stamped_ahead(self):
        self.put(FIRST, "jason", "2026-12-01T19:24:54Z", extra="alert_rings: until-pressed\n")
        self.assertEqual(len(urgent.find(self.board, DAYTIME)), 1)
        self.put("20261201-192400Z-jason-reply-2222", "nyx", "2026-12-01T19:24:00Z", FIRST)
        self.assertEqual(urgent.find(self.board, DAYTIME), [])


class BridgeSurvivalTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)

    def drop(self, name=DROP + ".md", data=None):
        path = self.board.inbox / name
        path.write_bytes(data if data is not None else text(DROP, "jason", "2026-12-01T19:55:00Z").encode())
        return path

    def test_utf16_drop_is_rejected_and_others_still_file(self):
        self.drop("a.md", text(FIRST, "jason", "2026-12-01T19:24:54Z").encode("utf-16"))
        self.drop()
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual((result.rejected, result.filed), (["a.md"], [DROP]))
        self.assertIn("UTF-8", (self.board.rejected / "a.md.err.txt").read_text())

    def test_locked_reject_does_not_stop_the_pass(self):
        bad = self.drop("a.md", b"no header")
        self.drop()
        with mock.patch.object(posting, "reject_drop", side_effect=PermissionError("locked")):
            self.assertEqual(self.bridge.run_once(DAYTIME).filed, [DROP])
        self.assertTrue(bad.exists())
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, ["a.md"])

    def test_google_doc_drop_is_explained_once_and_left_alone(self):
        path = self.drop(DROP + ".md.gdoc", b"{}")
        self.assertEqual(self.bridge.run_once(DAYTIME).unreadable, [path.name])
        self.assertEqual(self.bridge.run_once(DAYTIME).unreadable, [])
        self.assertTrue(path.exists())
        self.assertIn("Google Doc", (self.board.rejected / (path.name + ".err.txt")).read_text())

    def test_uppercase_extension_and_wrong_file_clock(self):
        self.bridge.settle_seconds = 5
        path = self.drop(DROP + ".MD")
        self.assertEqual(self.bridge.run_once(DAYTIME).filed, [])  # just written: may still be syncing
        os.utime(path, (time.time() + 3600,) * 2)
        self.assertEqual(self.bridge.run_once(DAYTIME).filed, [DROP])

    def test_old_note_in_an_open_thread_does_not_ring_again(self):
        self.drop()
        self.assertEqual(len(self.bridge.run_once(DAYTIME).rung), 1)
        for minutes in (0, 1, 2):
            later = DAYTIME + timedelta(days=121, minutes=minutes)
            self.assertEqual(self.bridge.run_once(later).rung, [])

    def test_damaged_state_uses_the_copy_so_a_new_note_rings(self):
        self.drop()
        self.bridge.state_path.write_text('{"cut off', encoding="utf-8")
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual((result.baselined, len(result.rung)), (0, 1))

    def test_locked_state_is_not_a_first_start(self):
        with mock.patch.object(state, "load_strict", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                self.bridge.run_once(DAYTIME)
        self.drop()
        self.assertEqual(len(self.bridge.run_once(DAYTIME).rung), 1)
