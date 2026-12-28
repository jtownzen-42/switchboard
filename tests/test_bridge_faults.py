"""One bad file or one failed write must not lose, repeat or block anyone else's notes."""
import os
import time
from datetime import timedelta
from unittest import mock

from switchboard_lib import beacon, files, notes, posting, urgent
from switchboard_lib.bridge import EMPTY_DROP_SECONDS, Bridge
from tests.helpers import DAYTIME, QUIET, BoardTestCase


class BridgeFaultTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)

    def drop(self, name, title="Hello", encoding="utf-8", strip_first_line=False, **changes):
        note = notes.build(thread="20261201-faults", sender="nyx", to=["jason"], kind="request",
                           body=f"# {title}", when=DAYTIME)
        note.fields.update(changes)
        text = notes.render(note)
        if strip_first_line:
            text = text.split("\n", 1)[1]
        (self.board_path / "inbox" / name).write_bytes(text.encode(encoding))
        return note

    def later(self, minutes=1):
        return self.bridge.run_once(DAYTIME + timedelta(minutes=minutes))

    def test_utf16_drop_is_rejected_and_the_next_one_is_still_filed(self):
        self.drop("a.md", encoding="utf-16")
        good = self.drop("b.md")
        result = self.later()
        self.assertEqual(result.rejected, ["a.md"])
        self.assertEqual(result.filed, [good.id])
        self.assertEqual(len(result.rung), 2)  # the good note, and word that the other didn't arrive

    def test_unreadable_text_in_a_thread_does_not_stop_the_pass(self):
        folder = self.board_path / "threads" / "20261201-faults"
        folder.mkdir()
        (folder / "20261201-200000Z-nyx-request-00a1.md").write_bytes("---\n".encode("utf-16"))
        good = self.drop("b.md")
        result = self.later()
        self.assertEqual(result.filed, [good.id])
        self.assertEqual(len(result.rung), 1)
        self.assertEqual(result.waiting, ["20261201-200000Z-nyx-request-00a1"])

    def test_failed_ring_is_retried_alone(self):
        first, second = self.drop("a.md", "One"), self.drop("b.md", "Two")
        real, calls = beacon.send, []

        def flaky(cfg, payload, now=None, order=0):
            calls.append(payload["id"])
            if len(calls) == 2:
                raise PermissionError("locked")
            return real(cfg, payload, now, order)
        with mock.patch.object(beacon, "send", flaky):
            self.assertEqual(len(self.later().rung), 1)
        self.bridge = Bridge(self.cfg)  # survives a restart
        self.bridge.settle_seconds = 0
        self.assertEqual(len(self.later(2).rung), 1)
        self.assertEqual(self.later(3).rung, [])
        self.assertEqual(sorted(a["id"] for a in self.beacon_files()), sorted([f"sb-{first.id}", f"sb-{second.id}"]))

    def test_a_retried_ring_goes_before_this_pass_s_newer_ones(self):
        first = self.drop("a.md", "One")
        with mock.patch.object(beacon, "send", side_effect=PermissionError("locked")):
            self.assertEqual(self.later().rung, [])
        second = self.drop("b.md", "Two")
        self.assertEqual(len(self.later(2).rung), 2)
        self.assertEqual([a["id"] for a in self.beacon_files()], [f"sb-{first.id}", f"sb-{second.id}"])

    def test_rejected_note_with_an_odd_to_line_still_rings(self):
        for i, line in enumerate(("To: jason", "to : Jason", "  TO:nyx, jason")):
            (self.board_path / "inbox" / f"odd{i}.md").write_text(f"from: nyx\n{line}\n\nHello\n", encoding="utf-8")
        self.assertEqual(len(self.later().rung), 3)

    def test_locked_bad_drop_does_not_block_the_others(self):
        self.drop("a.md", kind="chat")
        good = self.drop("b.md")
        with mock.patch.object(posting, "reject_drop", side_effect=PermissionError("locked")):
            self.assertEqual(self.later().filed, [good.id])
        self.assertEqual(self.later(2).rejected, ["a.md"])

    def test_rejected_note_to_the_owner_rings_once(self):
        self.drop("a.md", strip_first_line=True)
        result = self.later()
        self.assertEqual(result.rejected, ["a.md"])
        self.assertEqual([a["color"] for a in self.beacon_files()], ["yellow"])
        self.assertIn("couldn't be filed", self.beacon_files()[0]["message"])
        self.assertEqual(self.later(2).rung, [])

    def test_owner_still_hears_when_the_reason_file_cannot_be_written(self):
        self.drop("a.md", kind="chat")
        real = files.write_atomic

        def no_reason_file(path, data, **kwargs):
            if path.name.endswith(".err.txt"):
                raise PermissionError("locked")
            return real(path, data, **kwargs)
        with mock.patch.object(files, "write_atomic", no_reason_file):
            result = self.later()
        self.assertEqual(result.rejected, ["a.md"])
        self.assertEqual(len(result.rung), 1)

    def test_rejected_note_between_agents_stays_silent(self):
        self.drop("a.md", to="claude", kind="chat")
        self.assertEqual(self.later().rejected, ["a.md"])
        self.assertEqual(self.beacon_files(), [])

    def test_rejected_note_waits_out_quiet_hours(self):
        self.drop("a.md", kind="chat")
        self.assertEqual(len(self.bridge.run_once(QUIET).held), 1)
        self.assertEqual(self.beacon_files(), [])
        self.assertEqual(len(self.later().released), 1)

    def test_empty_drop_gets_time_to_be_filled_in(self):
        path = self.board_path / "inbox" / "a.md"
        path.write_text("")
        self.assertEqual(self.later().rejected, [])
        old = time.time() - EMPTY_DROP_SECONDS - 1
        os.utime(path, (old, old))
        self.assertEqual(self.later(2).rejected, ["a.md"])

    def test_answer_stamped_before_its_question_still_answers_it(self):
        ask = posting.post(self.board, sender="claude", to=["nyx"], kind="request", title="Q",
                           now=DAYTIME + timedelta(minutes=8))
        self.assertEqual(self.board.get(ask.thread).waiting_on("nyx").id, ask.id)
        posting.reply(self.board, ask.thread, sender="nyx", to=["claude"], body="A", in_reply_to=ask.id,
                      now=DAYTIME + timedelta(minutes=6))
        self.assertIsNone(self.board.get(ask.thread).waiting_on("nyx"))

    def test_urgent_note_stamped_ahead_leaves_the_list_once_answered(self):
        ask = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Q", priority="urgent",
                           now=DAYTIME + timedelta(minutes=40))
        self.assertEqual(len(urgent.find(self.board, DAYTIME)), 1)
        posting.reply(self.board, ask.thread, sender="jason", to=["nyx"], body="Done", in_reply_to=ask.id, now=DAYTIME)
        self.assertEqual(urgent.find(self.board, DAYTIME), [])
