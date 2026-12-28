"""The urgent list: what is on it, what takes it off, and the page the bridge keeps."""
import os
import unittest
from datetime import timedelta
from unittest import mock

from switchboard_lib import bridge, digest, notes, posting, urgent
from tests.helpers import DAYTIME, BoardTestCase

KEY = "ab" * 32
MIN = timedelta(minutes=1)


class UrgentTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = bridge.Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME - timedelta(hours=1))

    def post(self, title, when=DAYTIME, **more):
        return posting.post(self.board, sender="nyx", to=more.pop("to", ["jason"]), kind=more.pop("kind", "request"),
                            title=title, now=when, **more)

    def press(self, note, what, when, kind="reply"):
        """What Agent Beacon writes when the owner presses a button (or snoozes)."""
        said = "jason snoozed this alert on Agent Beacon at 2:01 PM. It comes back at 3:01 PM." if what == "Snooze" \
            else f'jason pressed "{what}" on Agent Beacon at 2:01 PM on Dec 1.'
        reply = notes.build(thread=note.thread, sender="jason", to=["nyx"], kind=kind, body=said, when=when,
                            in_reply_to=note.id)
        reply.fields["source"] = notes.BEACON_SOURCE
        self.board.write_note(reply, self.board.find_folder(note.thread))
        return reply

    def titles(self, now=DAYTIME):
        return [i.note.summary for i in urgent.find(self.board, now)]

    def test_what_is_on_the_list_and_in_what_order(self):
        self.post("Plain ask")
        self.post("On fire", priority="urgent")
        self.post("Drafts", when=DAYTIME - MIN, alert={"rings": "until-pressed"})
        self.post("Later deadline", due=DAYTIME + timedelta(days=2))
        self.post("Soon", due=DAYTIME + MIN, to=["all"])
        self.post("For martha", priority="urgent", to=["martha"])
        self.assertEqual(self.titles(), ["Soon", "Later deadline", "Drafts", "On fire"])

    def test_seen_is_not_finished(self):
        for what in ("On it", "Later", "Call me", "Snooze"):
            with self.subTest(what):
                note = self.post(f"Item {what}", priority="urgent")
                self.press(note, what, DAYTIME + MIN)
                self.assertIn(f"Item {what}", self.titles())
                self.assertIsNotNone(self.board.get(note.thread).waiting_on("jason"))
        self.assertIn("snoozed this alert", urgent.render(self.cfg, urgent.find(self.board, DAYTIME), DAYTIME))

    def test_answers_and_closing_take_it_off(self):
        self.press(self.post("a", priority="urgent"), "Done", DAYTIME + MIN)
        self.press(self.post("b", priority="urgent"), "Approve", DAYTIME + MIN, kind="approval")
        self.press(self.post("c", priority="urgent"), "Not now", DAYTIME + MIN)
        typed = self.post("d", priority="urgent")
        posting.reply(self.board, typed.thread, sender="jason", to=["nyx"], body="Sent them.", now=DAYTIME + MIN)
        closed = self.post("e", priority="urgent")
        posting.close(self.board, closed.thread, sender="nyx", now=DAYTIME + MIN)
        self.assertEqual(self.titles(), [])

    def test_only_a_signed_done_flag_takes_it_off(self):
        self.make_key()
        note = self.post("PT", due=DAYTIME + timedelta(hours=1))
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], kind="update", body="SNAP call",
                      due=DAYTIME + timedelta(hours=2), now=DAYTIME + MIN)
        for value in ("follow-up", "cleared", "new"):
            self.flag(note.id, value, DAYTIME + MIN)
            self.assertEqual(self.titles(), ["PT", "SNAP call"])
        self.flag(note.id, "done", DAYTIME + MIN, key=b"cd" * 32)  # forged
        self.assertEqual(self.titles(), ["PT", "SNAP call"])
        self.bridge.run_once(DAYTIME + 2 * MIN)
        self.flag(note.id, "done", DAYTIME + 3 * MIN)
        self.assertEqual(self.titles(), ["SNAP call"])  # the other deadline stays
        self.bridge.run_once(DAYTIME + 4 * MIN)
        self.assertIn("(1)", (self.board_path / "docs" / urgent.FILE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(hours=1, minutes=1)).due, [])

    def test_only_beacons_own_words_hold_an_item_open(self):
        note = self.post("Ship it?", priority="urgent")
        posting.reply(self.board, note.thread, sender="jason", to=["nyx"], now=DAYTIME + MIN,
                      body='jason pressed "Later" on Agent Beacon at 2:01 PM.')  # typed, not from Beacon
        self.assertEqual(self.titles(), [])

    def test_one_answer_does_not_clear_other_deadlines(self):
        first = self.post("PT", due=DAYTIME + timedelta(hours=1))
        posting.reply(self.board, first.thread, sender="nyx", to=["jason"], kind="update", body="SNAP call",
                      due=DAYTIME + timedelta(hours=2), now=DAYTIME + MIN)
        self.press(first, "Done", DAYTIME + 2 * MIN)
        self.assertEqual(self.titles(), ["SNAP call"])
        self.bridge.run_once(DAYTIME + 3 * MIN)
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(hours=1, minutes=1)).due, [])  # done early
        self.assertEqual(len(self.bridge.run_once(DAYTIME + timedelta(hours=2, minutes=1)).due), 1)
        posting.reply(self.board, first.thread, sender="jason", to=["nyx"], body="Both done.",
                      now=DAYTIME + timedelta(hours=3))
        self.assertEqual(self.titles(), [])

    def test_due_alert_is_signed_and_goes_back_to_the_thread(self):
        (self.local_dir / "beacon.key").write_text(KEY, encoding="utf-8")
        note = self.post("PT", kind="update", due=DAYTIME + MIN)
        alert = self.bridge.run_once(DAYTIME + 2 * MIN).due[0]
        self.assertEqual((alert["color"], alert["rings"]), ("red", "until-pressed"))
        self.assertEqual(alert["choices"], ["Done", "On it", "Later", "Call me"])
        self.assertEqual((alert["board_thread"], alert["board_in_reply_to"]), (note.thread, note.id))
        self.assertEqual(alert["alert_sig"], bridge.sign_style(alert, KEY.encode("ascii")))
        self.assertEqual(alert["board_sig"], bridge.sign_alert(alert, KEY.encode("ascii")))

    def test_done_button_only_on_urgent_alerts(self):
        self.post("On fire", kind="update", priority="urgent")
        self.post("Sold", kind="sale")
        choices = {a["color"]: a["choices"][0] for a in self.bridge.run_once(DAYTIME).rung}
        self.assertEqual(choices, {"red": "Done", "green": "On it"})

    def test_urgent_and_due_requests_keep_approve(self):
        self.post("Refund?", priority="urgent")
        self.post("Launch?", due=DAYTIME + MIN)
        rung = self.bridge.run_once(DAYTIME).rung + self.bridge.run_once(DAYTIME + 2 * MIN).due
        self.assertEqual([a["choices"] for a in rung], [bridge.APPROVE_CHOICES] * 3)

    def test_page_is_rewritten_after_a_config_change(self):
        self.post("On fire", priority="urgent")
        self.bridge.run_once(DAYTIME)
        self.bridge._reload_config_if_changed()
        path = self.cfg.source_file
        path.write_text(path.read_text(encoding="utf-8").replace("jason", "dana"), encoding="utf-8")
        os.utime(path, (1, 1))
        self.bridge._reload_config_if_changed()
        self.bridge.run_once(DAYTIME + MIN)
        self.assertIn("(0)", (self.board_path / "docs" / urgent.FILE_NAME).read_text(encoding="utf-8"))

    def test_bridge_keeps_the_page_and_writes_only_on_change(self):
        page = self.board_path / "docs" / urgent.FILE_NAME
        self.assertIn("Nothing urgent is open.", page.read_text(encoding="utf-8"))
        note = self.post("SNAP call", kind="update", due=DAYTIME + 10 * MIN)
        self.bridge.run_once(DAYTIME)
        self.assertIn("SNAP call (nyx, due Tue Dec 1, 2:10 PM)", page.read_text(encoding="utf-8"))
        with mock.patch.object(urgent, "write", wraps=urgent.write) as write:
            self.bridge.run_once(DAYTIME + MIN)
            self.assertEqual(write.call_count, 0)
            self.bridge.run_once(DAYTIME + 11 * MIN)  # now overdue
            self.assertEqual(write.call_count, 1)
        self.assertIn("OVERDUE since", page.read_text(encoding="utf-8"))
        posting.close(self.board, note.thread, sender="nyx", now=DAYTIME + 12 * MIN)
        self.bridge.run_once(DAYTIME + 13 * MIN)
        self.assertIn("(0)", page.read_text(encoding="utf-8"))

    def test_a_failed_page_write_is_tried_again_and_stops_nothing(self):
        self.post("On fire", priority="urgent")
        with mock.patch.object(urgent, "write", side_effect=PermissionError("Drive")):
            self.assertEqual(len(self.bridge.run_once(DAYTIME).rung), 1)
        self.bridge.run_once(DAYTIME + MIN)
        self.assertIn("On fire", (self.board_path / "docs" / urgent.FILE_NAME).read_text(encoding="utf-8"))

    def test_cli_and_digest(self):
        self.post("On fire", priority="urgent")
        code, out, _ = self.run_cli("urgent")
        self.assertEqual(code, 0)
        self.assertIn("1 urgent and open:", out)
        code, data = self.run_json("urgent")
        self.assertEqual([d["summary"] for d in data], ["On fire"])
        d = digest.build(self.cfg, DAYTIME)
        self.assertIn("## Open and urgent (1)", digest.render(self.cfg, d))
        self.assertEqual(digest.short(d).count("On fire"), 1)


if __name__ == "__main__":
    unittest.main()
