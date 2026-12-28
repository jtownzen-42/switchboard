"""The message list: newest first, the owner's flags, and the page the bridge keeps."""
import unittest
from datetime import timedelta
from unittest import mock

from switchboard_lib import audit, bridge, files, flags, messages, notes, posting, tidy
from tests.helpers import DAYTIME, QUIET, BoardTestCase
from tests.test_tidy import age

MIN = timedelta(minutes=1)


class SignatureTests(unittest.TestCase):
    def test_flag_signature_matches_beacons_shared_vector(self):
        key = ("0123456789abcdef" * 4).encode("ascii")
        note, at = "20261228-192902Z-nyx-reply-048e", "2026-12-28T19:40:00.000Z"
        # Agent Beacon's self-test checks the same value.
        want = "hmac-sha256:75f0e100571fc394d6fe84d644ea24d7a2e4df62fb3a313200f93d7295fa87d5"  # secret-scan: ignore (public test vector)
        self.assertEqual(flags.sign(note, "follow-up", "jason", at, key), want)
        text = f"note: {note}\nflag: follow-up\nby: jason\nat: {at}\nsignature: {want}\n"
        self.assertEqual(flags.parse(text, note, "jason", key).flag, "follow-up")


class MessageCase(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.key = self.make_key()

    def post(self, title, when=DAYTIME, **more):
        return posting.post(self.board, sender=more.pop("sender", "nyx"), to=more.pop("to", ["jason"]),
                            kind=more.pop("kind", "update"), title=title, now=when, **more)

    def press(self, note, what, when, *, sign=True, kind="reply"):
        """What Agent Beacon writes into the thread when the owner presses a button."""
        reply = notes.build(thread=note.thread, sender="jason", to=["nyx"], kind=kind, when=when, in_reply_to=note.id,
                            body=f'jason pressed "{what}" on Agent Beacon at 2:01 PM on Dec 1.')
        reply.fields["source"] = notes.BEACON_SOURCE
        reply.fields["signature"] = notes.sign(reply, self.key if sign else b"cd" * 32)
        self.board.write_note(reply, self.board.find_folder(note.thread))

    def state(self, note):
        found = messages.collect(self.board, everyone=True, archived=True)
        return next(m.state for m in found if m.note.id == note.id)


class StateTests(MessageCase):
    def test_newest_first_across_threads(self):
        a = self.post("zebra")
        self.post("apple", DAYTIME + MIN)
        posting.reply(self.board, a.thread, sender="claude", to=["all"], body="newest", now=DAYTIME + 2 * MIN)
        self.post("between agents", DAYTIME + 3 * MIN, to=["claude"])
        posting.reply(self.board, a.thread, sender="jason", to=["nyx"], body="mine", now=DAYTIME + 4 * MIN)
        titles = lambda **k: [m.note.summary for m in messages.collect(self.board, **k)]
        self.assertEqual(titles(), ["newest", "apple", "zebra"])
        self.assertEqual(titles(everyone=True), ["between agents", "newest", "apple", "zebra"])

    def test_archived_threads_only_when_asked(self):
        note = self.post("old one")
        posting.close(self.board, note.thread, sender="nyx", now=DAYTIME + MIN)
        self.assertEqual(self.state(note), "new")
        self.assertTrue(messages.collect(self.board))  # closed, but not moved yet
        age(self.board_path / "threads" / note.thread, 120)  # tidy waits for a quiet folder
        self.assertEqual(len(tidy.apply(self.cfg).moves), 1)
        self.assertEqual(messages.collect(self.board), [])
        self.assertIn(note.id, [m.note.id for m in messages.collect(self.board, archived=True)])

    def test_every_flag_counts(self):
        note = self.post("a")
        for value in ("follow-up", "done", "cleared", "new"):
            self.flag(note.id, value, DAYTIME + MIN)
            self.assertEqual(self.state(note), value)

    def test_bad_flags_leave_a_message_new(self):
        note, other = self.post("a"), self.post("b")
        at = DAYTIME + MIN
        good = self.flag(note.id, "done", at).read_text(encoding="utf-8")
        cases = {
            "wrong key": lambda: self.flag(note.id, "done", at, key=b"cd" * 32),
            "unsigned": lambda: self.flag(note.id, "done", at, signature=None),
            "empty signature": lambda: self.flag(note.id, "done", at, signature=""),
            "odd signature": lambda: self.flag(note.id, "done", at, signature="hmac-sha256:\u00e9"),
            "not the owner": lambda: self.flag(note.id, "done", at, by="nyx"),
            "flag changed after signing": lambda: self.flag(note.id, "follow-up", at, flag="done"),
            "unknown flag": lambda: self.flag(note.id, "gone", at),
            "bad time": lambda: self.flag(note.id, "done", at, at="yesterday"),
            "extra line": lambda: files.write_atomic(good_path, good + "more: x\n", overwrite=True),
            "empty": lambda: files.write_atomic(good_path, "", overwrite=True),
            "not text": lambda: files.write_atomic(good_path, b"\xff\xfe\x00", overwrite=True),
        }
        good_path = flags.folder(self.board) / f"{note.id}.txt"
        for name, write in cases.items():
            with self.subTest(name):
                write()
                self.assertEqual(self.state(note), "new")
        with self.subTest("another note's flag copied over"):
            files.write_atomic(flags.folder(self.board) / f"{other.id}.txt", good, overwrite=True)
            self.assertEqual(self.state(other), "new")
        with self.subTest("hidden file"):
            files.write_atomic(good_path, "", overwrite=True)
            files.write_atomic(flags.folder(self.board) / f".{note.id}.txt", good)
            self.assertEqual(self.state(note), "new")

    def test_no_key_means_no_flag_counts(self):
        note = self.post("a")
        self.flag(note.id, "done", DAYTIME + MIN)
        self.cfg.beacon_key_path.unlink()
        self.assertEqual(self.state(note), "new")

    def test_baseline_clears_older_messages_without_their_own_flag(self):
        old, kept, back = self.post("old"), self.post("kept"), self.post("back")
        answered = self.post("answered")
        self.press(answered, "Later", DAYTIME + MIN)
        self.flag(kept.id, "follow-up", DAYTIME + MIN)
        self.flag(back.id, "new", DAYTIME + MIN)
        fresh = self.post("fresh", DAYTIME + 3 * MIN)
        self.flag("baseline", "cleared", DAYTIME + 2 * MIN)
        self.assertEqual([self.state(n) for n in (old, kept, back, answered, fresh)],
                         ["cleared", "follow-up", "new", "follow-up", "new"])
        self.flag("baseline", "cleared", DAYTIME + 9 * MIN, key=b"cd" * 32)  # forged: hides nothing
        self.assertEqual(self.state(old), "new")
        self.flag("baseline", "done", DAYTIME + 9 * MIN)
        self.assertEqual(self.state(old), "new")

    def test_answers_set_the_state(self):
        for what, want in (("Done", "done"), ("Not now", "done"), ("Later", "follow-up"), ("On it", "follow-up"),
                           ("Call me", "follow-up")):
            with self.subTest(what):
                note = self.post(what)
                self.press(note, what, DAYTIME + MIN)
                self.assertEqual(self.state(note), want)
        typed = self.post("typed")
        posting.reply(self.board, typed.thread, sender="jason", to=["nyx"], body="Sure.", in_reply_to=typed.id,
                      now=DAYTIME + MIN)
        self.assertEqual(self.state(typed), "new")  # not signed: anyone could have written it
        loose = self.post("not named by the reply")
        posting.reply(self.board, loose.thread, sender="jason", to=["nyx"], body="Sure.", now=DAYTIME + MIN)
        self.assertEqual(self.state(loose), "new")

    def test_an_unsigned_button_press_hides_nothing(self):
        note = self.post("a")
        self.press(note, "Done", DAYTIME + MIN, sign=False)
        self.press(note, "Approve", DAYTIME + MIN, sign=False, kind="approval")
        self.assertEqual(self.state(note), "new")

    def test_a_message_that_only_claims_to_be_from_beacon_still_shows(self):
        fake = notes.build(thread="20261201-x", sender="nyx", to=["jason"], kind="reply", body="hi", when=DAYTIME)
        fake.fields["source"] = notes.BEACON_SOURCE
        self.board.write_note(fake, self.board.threads_dir / "20261201-x")
        self.assertEqual(self.state(fake), "new")

    def test_the_newer_of_flag_and_answer_wins(self):
        note = self.post("a")
        self.flag(note.id, "follow-up", DAYTIME + MIN)
        self.press(note, "Done", DAYTIME + 2 * MIN)
        self.assertEqual(self.state(note), "done")
        self.flag(note.id, "new", DAYTIME + 3 * MIN)
        self.assertEqual(self.state(note), "new")

    def test_audit_reports_flags_that_do_not_count(self):
        good, forged, damaged = self.post("a"), self.post("b"), self.post("c")
        self.flag(good.id, "done", DAYTIME)
        self.flag(forged.id, "done", DAYTIME, key=b"cd" * 32)
        (flags.folder(self.board) / f"{damaged.id}.txt").write_bytes(b"\xff\xfe")
        bad = lambda: sorted(i.where for i in audit.run(self.cfg, DAYTIME + MIN) if i.category == "bad_flag")
        self.assertEqual(bad(), sorted(f"docs/flags/{n.id}.txt" for n in (forged, damaged)))
        listing = files.visible_children

        def busy(folder):
            if folder == flags.folder(self.board):
                raise PermissionError("in use")
            return listing(folder)
        with mock.patch.object(files, "visible_children", busy):  # the rest of the audit still runs
            self.assertEqual(bad(), [])
        self.cfg.beacon_key_path.unlink()  # nothing can be checked, so nothing is reported
        self.assertEqual(bad(), [])

    def test_held_alerts_the_owner_finished_do_not_ring(self):
        quiet, after = QUIET + MIN, QUIET + timedelta(hours=10)
        watcher = bridge.Bridge(self.cfg)
        watcher.settle_seconds = 0
        watcher.run_once(QUIET)
        names = ("open", "answered", "on it", "forged", "done", "cleared", "follow-up")
        asked = {name: self.post(name, quiet, kind="request") for name in names}
        self.assertEqual(len(watcher.run_once(quiet).held), len(names))
        self.press(asked["answered"], "Approve", quiet + MIN, kind="approval")
        self.press(asked["on it"], "On it", quiet + MIN)
        self.press(asked["forged"], "Approve", quiet + MIN, sign=False, kind="approval")
        for name in ("done", "cleared", "follow-up"):
            self.flag(asked[name].id, name, quiet + MIN)
        result = watcher.run_once(after)
        self.assertEqual(sorted(result.dropped), sorted(asked[n].id for n in ("answered", "done", "cleared")))
        self.assertEqual({r["message"].split("\n")[0] for r in result.released}, {"open", "on it", "forged", "follow-up"})

    def test_clearing_a_message_does_not_cancel_its_held_deadline(self):
        self.write_config(due_rings_in_quiet_hours=False)
        watcher = bridge.Bridge(self.cfg)
        watcher.settle_seconds = 0
        watcher.run_once(QUIET - timedelta(hours=2))
        kept, finished = (self.post(t, QUIET - timedelta(hours=1), due=QUIET) for t in ("kept", "finished"))
        watcher.run_once(QUIET + MIN)
        self.flag(kept.id, "cleared", QUIET + 2 * MIN)
        self.flag(finished.id, "done", QUIET + 2 * MIN)
        result = watcher.run_once(QUIET + timedelta(hours=10))
        self.assertEqual([r["id"] for r in result.released], [f"sb-due-{kept.id}"])

    def test_audit_and_tidy_leave_flags_alone(self):
        note = self.post("a")
        self.flag(note.id, "done", DAYTIME)
        self.flag("baseline", "cleared", DAYTIME)
        self.assertEqual([i for i in audit.run(self.cfg, DAYTIME + MIN) if i.category != "quiet_agent"], [])
        posting.close(self.board, note.thread, sender="nyx", now=DAYTIME)
        age(self.board_path / "threads" / note.thread, 120)  # tidy waits for a quiet folder
        self.assertEqual(len(tidy.apply(self.cfg).moves), 1)
        self.assertEqual(len(list(flags.folder(self.board).iterdir())), 2)
        self.assertEqual(self.state(note), "done")


class CliTests(MessageCase):
    def test_default_view_and_what_is_hidden(self):
        done = self.post("finished")
        self.flag(done.id, "done", DAYTIME + MIN)
        self.post("older", DAYTIME + MIN)
        self.post("chatter", DAYTIME + MIN, to=["claude"])
        self.post("newest", DAYTIME + 2 * MIN, body="line two")
        code, out, _ = self.run_cli("messages")
        self.assertEqual(code, 0)
        self.assertLess(out.index("newest"), out.index("older"))
        self.assertNotIn("finished", out)
        self.assertNotIn("line two", out)
        self.assertIn("Tue Dec 1, 2:02 PM", out)
        self.assertIn("Not shown: 1 done (--state done); 1 between agents (--everyone).", out)
        _, out, _ = self.run_cli("messages", "--limit", "1", "--full")
        self.assertIn("line two", out)
        self.assertIn("1 older (--limit 2)", out)
        _, out, _ = self.run_cli("messages", "--state", "all", "--everyone", "--archived")
        self.assertIn("4 messages", out)
        self.assertIn("nyx -> claude", out)
        self.assertIn("Not shown: none.", out)

    def test_json(self):
        note = self.post("hello", body="there")
        code, data = self.run_json("messages")
        got = data["messages"][0]
        self.assertEqual((code, got["id"], got["state"], got["summary"]), (0, note.id, "new", "hello"))
        self.assertIn("there", got["body"])
        self.assertTrue(got["path"].endswith(f"{note.id}.md"))
        self.assertEqual(data["hidden"], {"over_limit": 0, "between_agents": 0, "done": 0, "cleared": 0})

    def test_bad_limit_is_refused(self):
        with self.assertRaises(SystemExit):
            self.run_cli("messages", "--limit", "0")

    def test_says_when_flags_cannot_be_checked(self):
        self.cfg.beacon_key_path.unlink()
        self.assertIn("No Beacon key", self.run_cli("messages")[1])


class PageTests(MessageCase):
    def setUp(self):
        super().setUp()
        self.bridge = bridge.Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME - MIN)

    def page(self, minutes=0):
        self.bridge.run_once(DAYTIME + minutes * MIN)
        return (self.board_path / "docs" / messages.FILE_NAME).read_text(encoding="utf-8")

    def test_newest_first_in_full_then_new_then_follow_up_then_finished(self):
        self.assertIn("No messages yet.", self.page())
        done, follow = self.post("finished"), self.post("chase it")
        self.flag(done.id, "done", DAYTIME)
        self.flag(follow.id, "follow-up", DAYTIME)
        self.post("still new", DAYTIME + MIN)
        self.post("the latest", DAYTIME + 2 * MIN, body="word " * 400 + "END")
        text = self.page(3)
        self.assertIn("# Messages (2 new, 1 to follow up)", text)
        self.assertIn("END", text)
        order = [text.index(s) for s in ("## Latest", "the latest", "## Also new (1)", "still new", "## Follow up (1)",
                                         "chase it", "## Done or cleared (latest 1 of 1)", "finished")]
        self.assertEqual(order, sorted(order))

    def test_a_body_cannot_hide_later_messages(self):
        self.post("under it")
        self.post("<!-- trick", DAYTIME + MIN, body="```\nnever closed\n<details>\n<https://example.com>\u2028# Fake")
        text = self.page(2)
        block = text[text.index("## Latest"):text.index("## Also new")]
        for line in block.splitlines()[4:]:
            self.assertTrue(line == "" or line.startswith(">"), line)
        self.assertNotIn("<!--", text)
        self.assertNotIn("<details", text)
        self.assertIn("<https://example.com>", text)

    def test_every_new_message_is_on_the_page(self):
        for i in range(messages.PAGE_ENTRIES + 5):
            self.post(f"item {i:02d}", DAYTIME + i * MIN)
        text = self.page(60)
        for i in range(messages.PAGE_ENTRIES + 5):
            self.assertIn(f"item {i:02d}", text)

    def test_rewritten_when_a_flag_changes_and_board_not_read_otherwise(self):
        note = self.post("hello")
        self.assertIn("(1 new,", self.page())
        with mock.patch.object(self.bridge.board, "threads", wraps=self.bridge.board.threads) as read:
            self.page(1)
            self.assertEqual(read.call_count, 0)
            self.flag(note.id, "follow-up", DAYTIME)
            self.assertIn("(0 new, 1 to follow up)", self.page(2))
            self.assertEqual(read.call_count, 1)
            self.flag(note.id, "done", DAYTIME + MIN)
            self.assertIn("(0 new, 0 to follow up)", self.page(3))
            (flags.folder(self.board) / f"{note.id}.txt").unlink()
            self.assertIn("(1 new,", self.page(4))
            read.reset_mock()
            self.page(5)
            self.assertEqual(read.call_count, 0)

    def test_a_failed_write_is_tried_again(self):
        self.post("hello")
        with mock.patch.object(messages, "write", side_effect=PermissionError("Drive")):
            self.bridge.run_once(DAYTIME)
        self.assertIn("hello", self.page(1))

    def test_a_dry_run_writes_no_page(self):
        path = self.board_path / "docs" / messages.FILE_NAME
        path.unlink()
        bridge.Bridge(self.cfg).run_once(DAYTIME, dry_run=True)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
