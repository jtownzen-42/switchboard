import json
import unittest
from datetime import timedelta

from switchboard_lib import notes, posting
from switchboard_lib.bridge import Bridge, SingleInstance, AlreadyRunning
from tests.helpers import DAYTIME, QUIET, BoardTestCase


class BridgeTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0

    def start(self):
        """The bridge's first pass, which only remembers what's there."""
        return self.bridge.run_once(DAYTIME)

    def post(self, sender="nyx", to=("jason",), kind="request", priority="normal", title="Ship it"):
        return posting.post(self.board, sender=sender, to=list(to), kind=kind, title=title, priority=priority)

    def test_first_start_rings_nothing_for_history(self):
        self.post()
        self.post(priority="urgent")
        result = self.start()
        self.assertEqual(result.baselined, 2)
        self.assertEqual(self.beacon_files(), [])
        self.assertEqual(self.bridge.run_once(DAYTIME).rung, [])

    def test_note_to_owner_rings_exactly_once(self):
        self.start()
        note = self.post()
        first = self.bridge.run_once(DAYTIME)
        second = self.bridge.run_once(DAYTIME + timedelta(minutes=1))
        self.assertEqual(len(first.rung), 1)
        self.assertEqual(second.rung, [])
        files = self.beacon_files()
        self.assertEqual(len(files), 1)
        alert = files[0]
        self.assertEqual(alert["color"], "yellow")
        self.assertEqual(alert["id"], f"sb-{note.id}")
        self.assertEqual(alert["choices"], ["Approve", "Not now", "Call me"])
        self.assertEqual(alert["board_in_reply_to"], note.id)
        self.assertIn("Ship it", alert["message"])
        self.assertEqual(list(self.beacon_inbox.glob(".tmp.*")), [])

    def test_alert_signature_matches_beacons_shared_vector(self):
        from switchboard_lib import bridge
        key = ("0123456789abcdef" * 4).encode("ascii")
        payload = {"board_thread": "20261201-ship-ebook", "board_note": "20261201-213012Z-nyx-request-a1f3.md",
                   "board_reply_to": "nyx",
                   "message": "Ship the ebook\nThe cover and PDF are final.\nThread: 20261201-ship-ebook"}
        # Agent Beacon's --self-test-board checks the same value (SwitchboardReplyWriter.AlertSignatureOk).
        self.assertEqual(bridge.sign_alert(payload, key),
                         "hmac-sha256:cd83e961968a7c2f89f9b2ab5a80c4f3259e9dcc715625af318feae3535471eb")  # secret-scan: ignore (public test vector)

    def test_alerts_with_buttons_are_signed_when_the_key_exists(self):
        from switchboard_lib import bridge
        self.start()
        self.post()
        self.bridge.run_once(DAYTIME)
        self.assertNotIn("board_sig", self.beacon_files()[0])  # no key yet: Beacon won't write the click
        self.local_dir.mkdir(parents=True, exist_ok=True)
        key = "ab" * 32
        (self.local_dir / "beacon.key").write_text(key, encoding="utf-8")
        self.post(title="Second ask")
        self.bridge.run_once(DAYTIME + timedelta(minutes=1))
        signed = [a for a in self.beacon_files() if "Second ask" in a["message"]][0]
        self.assertEqual(signed["board_sig"], bridge.sign_alert(signed, key.encode("ascii")))

    def test_message_is_what_beacon_will_keep(self):
        from switchboard_lib import beacon
        self.assertEqual(beacon.plain("a\tb\u200b c\x07\r\nd"), "a b c\nd")
        self.assertEqual(beacon.plain("\n".join("123456789")).count("\n"), 7)

    def test_agent_to_agent_is_silent(self):
        self.start()
        self.post(sender="nyx", to=("claude",))
        self.post(sender="nyx", to=("all",))
        self.assertEqual(self.bridge.run_once(DAYTIME).rung, [])

    def test_owner_and_beacon_notes_never_ring(self):
        self.start()
        self.post(sender="jason", to=("nyx", "jason"))
        self.assertEqual(self.bridge.run_once(DAYTIME).rung, [])

    def test_colours(self):
        self.start()
        cases = [("request", "normal", "yellow"), ("blocker", "normal", "yellow"), ("refund", "normal", "orange"),
                 ("sale", "normal", "green"), ("blocker", "urgent", "red"), ("sale", "urgent", "red"),
                 ("update", "urgent", "red")]
        for i, (kind, priority, _) in enumerate(cases):
            self.post(kind=kind, priority=priority, title=f"case {i}")
        rung = self.bridge.run_once(DAYTIME).rung
        by_title = {r["message"].split("\n")[0]: r["color"] for r in rung}
        for i, (kind, priority, color) in enumerate(cases):
            with self.subTest(kind=kind, priority=priority):
                self.assertEqual(by_title[f"case {i}"], color)

    def test_red_at_most_once_per_thread_per_hour(self):
        self.start()
        note = self.post(priority="urgent", title="on fire")
        self.assertEqual([r["color"] for r in self.bridge.run_once(DAYTIME).rung], ["red"])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], kind="update", body="still on fire",
                      priority="urgent")
        self.assertEqual([r["color"] for r in self.bridge.run_once(DAYTIME + timedelta(minutes=20)).rung], ["yellow"])
        self.post(priority="urgent", title="other fire")  # another thread still rings red
        self.assertEqual([r["color"] for r in self.bridge.run_once(DAYTIME + timedelta(minutes=21)).rung], ["red"])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], kind="update", body="worse",
                      priority="urgent")
        self.assertEqual([r["color"] for r in self.bridge.run_once(DAYTIME + timedelta(minutes=61)).rung], ["red"])

    def test_quiet_hours_hold_yellow_but_not_red_or_green(self):
        self.bridge.run_once(QUIET)
        self.post(title="needs a yes")
        self.post(kind="sale", title="sold one")
        self.post(priority="urgent", title="on fire")
        result = self.bridge.run_once(QUIET)
        self.assertEqual(sorted(r["color"] for r in result.rung), ["green", "red"])
        self.assertEqual(len(result.held), 1)
        self.assertEqual(len(self.beacon_files()), 2)

        later = self.bridge.run_once(QUIET + timedelta(hours=10))  # 14:00 Chicago, quiet hours over
        self.assertEqual([r["color"] for r in later.released], ["yellow"])
        self.assertEqual(len(self.beacon_files()), 3)
        self.assertEqual(self.bridge.run_once(QUIET + timedelta(hours=11)).released, [])

    def test_alerts_in_one_pass_go_oldest_first_and_say_when_they_were_written(self):
        self.bridge.run_once(QUIET)
        minute = timedelta(minutes=1)
        for i, title in enumerate(("zebra", "mango", "apple")):  # thread folders sort the other way round
            posting.post(self.board, sender="nyx", to=["jason"], kind="request", title=title, now=QUIET + i * minute)
        self.assertEqual(len(self.bridge.run_once(QUIET + 3 * minute).held), 3)
        state = json.loads(self.bridge.state_path.read_text(encoding="utf-8"))
        del state["held"][0]["alert"]["created"]  # held by an older version
        self.bridge.state_path.write_text(json.dumps(state), encoding="utf-8")
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="aardvark", now=DAYTIME)
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual((len(result.released), len(result.rung)), (3, 1))
        sent = self.beacon_files()  # in file name order, as Beacon lists them
        self.assertEqual([a["message"].split("\n")[0] for a in sent], ["zebra", "mango", "apple", "aardvark"])
        self.assertEqual(sent[0]["created"], "2026-12-01T10:00:00.000Z")
        self.assertEqual(sent[3]["created"], "2026-12-01T20:00:00.000Z")

    def test_reply_and_update_are_silent_close_is_green(self):
        self.start()
        note = self.post(title="ship it")
        self.bridge.run_once(DAYTIME)
        later = DAYTIME + timedelta(minutes=1)
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], kind="update", body="halfway", now=later)
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], body="answer", now=later)
        self.assertEqual(self.bridge.run_once(later).rung, [])
        posting.close(self.board, note.thread, sender="nyx", now=later + timedelta(minutes=1))
        rung = self.bridge.run_once(later + timedelta(minutes=1)).rung
        self.assertEqual([r["color"] for r in rung], ["green"])

    def test_close_during_quiet_hours_drops_the_held_yellow(self):
        self.bridge.run_once(QUIET)
        note = self.post(title="needs a yes")
        self.bridge.run_once(QUIET)
        posting.close(self.board, note.thread, sender="martha", now=QUIET + timedelta(hours=1))
        later = self.bridge.run_once(QUIET + timedelta(hours=10))
        self.assertEqual(later.released, [])
        self.assertEqual(later.dropped, [note.id])
        # Only the close itself rings (green); Beacon holds it until quiet hours end.
        self.assertEqual([(f["color"], "-close-" in f["id"]) for f in self.beacon_files()], [("green", True)])

    def test_broken_note_never_rings(self):
        self.start()
        note = self.post()
        folder = self.board_path / "threads" / note.thread
        (folder / "20261201-000000Z-nyx-request-beef.md").write_text("---\nfrom: nyx\nto: jason\n---\nhi")
        self.post(title="good one")
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual(len(rung), 2)  # the two good notes; the broken file is left for the audit

    def test_note_from_new_agent_rings_once_agent_is_added(self):
        # An agent posts before the owner adds it to the config: hold off, then ring once it's known.
        self.start()
        late = self.post()
        newcomer_text = (f"---\nid: 20261201-200100Z-martha2-request-ab12\nthread: {late.thread}\n"
                         "from: martha2\nto: jason\nkind: request\npriority: normal\n"
                         "created: 2026-12-01T20:01:00.000Z\n---\nDid this ring?\n")
        (self.board_path / "threads" / late.thread / "20261201-200100Z-martha2-request-ab12.md").write_text(
            newcomer_text, encoding="utf-8")
        first = self.bridge.run_once(DAYTIME)
        self.assertEqual(first.waiting, ["20261201-200100Z-martha2-request-ab12"])
        self.assertEqual([a["id"] for a in first.rung], ["sb-" + late.id])
        again = self.bridge.run_once(DAYTIME + timedelta(minutes=1))
        self.assertEqual(again.rung, [])  # still unknown: not rung, not forgotten
        self.write_config(agents=["martha", "nyx", "claude", "gemini", "martha2"])
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        fixed = self.bridge.run_once(DAYTIME + timedelta(minutes=2))
        self.assertEqual([a["id"] for a in fixed.rung], ["sb-20261201-200100Z-martha2-request-ab12"])
        self.assertEqual(fixed.waiting, [])
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(minutes=3)).rung, [])

    def test_watch_reloads_config_when_the_file_changes(self):
        self.start()
        self.assertNotIn("martha2", self.bridge.cfg.known_names())
        self.bridge._reload_config_if_changed()  # remembers the current file
        import os, time as _t
        self.write_config(agents=["martha", "nyx", "claude", "gemini", "martha2"])
        st = self.config_path.stat()
        os.utime(self.config_path, (st.st_atime, st.st_mtime + 5))
        self.bridge._reload_config_if_changed()
        self.assertIn("martha2", self.bridge.cfg.known_names())

    def test_broken_config_edit_keeps_the_old_config(self):
        self.start()
        self.bridge._reload_config_if_changed()
        import os
        self.config_path.write_text("{ not json", encoding="utf-8")
        st = self.config_path.stat()
        os.utime(self.config_path, (st.st_atime, st.st_mtime + 5))
        with self.assertLogs("switchboard", level="WARNING"):
            self.bridge._reload_config_if_changed()
        self.assertIn("nyx", self.bridge.cfg.known_names())

    def test_conflict_copies_and_temp_files_are_ignored(self):
        self.start()
        note = self.post()
        self.bridge.run_once(DAYTIME)
        folder = self.board_path / "threads" / note.thread
        text = (folder / f"{note.id}.md").read_text()
        (folder / f"{note.id} (1).md").write_text(text)
        (folder / f".tmp.{note.id}.md.abc").write_text(text)
        self.assertEqual(self.bridge.run_once(DAYTIME).rung, [])

    def test_unreadable_board_rings_red_once(self):
        self.start()
        self.write_config(board_path=str(self.tmp / "gone"))
        bridge = Bridge(self.cfg)
        first = bridge.run_once(DAYTIME)
        second = bridge.run_once(DAYTIME + timedelta(minutes=1))
        self.assertTrue(first.board_error)
        reds = [a for a in self.beacon_files() if a["color"] == "red"]
        self.assertEqual(len(reds), 1)
        self.assertTrue(second.board_error)

    def test_no_beacon_inbox_means_no_files_but_no_crash(self):
        self.write_config(beacon_inbox="")
        bridge = Bridge(self.cfg)
        bridge.settle_seconds = 0
        bridge.run_once(DAYTIME)
        self.post()
        self.assertEqual(len(bridge.run_once(DAYTIME).rung), 1)
        self.assertFalse(self.beacon_inbox.exists())

    def test_dry_run_writes_nothing(self):
        self.start()
        self.post()
        result = self.bridge.run_once(DAYTIME, dry_run=True)
        self.assertEqual(len(result.rung), 1)
        self.assertEqual(self.beacon_files(), [])
        self.assertEqual(len(self.bridge.run_once(DAYTIME).rung), 1)  # still rings for real later


class InboxTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)

    def drop(self, name, **changes):
        note = notes.build(thread="20261201-from-inbox", sender="gemini", to=["jason"], kind="request",
                           body="# Dropped by hand", when=DAYTIME)
        note.fields.update(changes)
        (self.board_path / "inbox" / name).write_text(notes.render(note), encoding="utf-8")
        return note

    def test_good_drop_is_filed_and_rings(self):
        note = self.drop("anything.md")
        first = self.bridge.run_once(DAYTIME)
        self.assertEqual(first.filed, [note.id])
        self.assertTrue((self.board_path / "threads" / note.thread / f"{note.id}.md").is_file())
        self.assertFalse((self.board_path / "inbox" / "anything.md").exists())
        self.assertEqual(len(first.rung), 1)

    def test_bad_drop_goes_to_rejected_with_reason(self):
        self.drop("bad.md", kind="chat")
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual(result.rejected, ["bad.md"])
        rejected = self.board_path / "inbox" / "rejected"
        self.assertTrue((rejected / "bad.md").is_file())
        self.assertIn("kind 'chat'", (rejected / "bad.md.err.txt").read_text())
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, [])  # not re-read every pass

    def test_drop_cannot_pretend_to_be_beacon(self):
        self.drop("fake.md", source=notes.BEACON_SOURCE)
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, ["fake.md"])
        self.drop("fake2.md", kind="approval")
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, ["fake2.md"])

    def test_reply_drop_needs_existing_thread(self):
        self.drop("orphan.md", kind="reply")
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, ["orphan.md"])

    def test_author_can_close_by_drop_but_others_cannot(self):
        first = self.drop("start.md")
        self.bridge.run_once(DAYTIME)
        later = DAYTIME.replace(minute=5)
        stranger = notes.build(thread=first.thread, sender="nyx", to=["gemini"], kind="close", body="Done.", when=later)
        (self.board_path / "inbox" / "x.md").write_text(notes.render(stranger), encoding="utf-8")
        self.assertEqual(self.bridge.run_once(DAYTIME).rejected, ["x.md"])
        own = notes.build(thread=first.thread, sender="gemini", to=["jason"], kind="close", body="Done.", when=later)
        (self.board_path / "inbox" / "y.md").write_text(notes.render(own), encoding="utf-8")
        self.assertEqual(self.bridge.run_once(DAYTIME).filed, [own.id])

    def test_hidden_drop_is_left_alone_until_renamed(self):
        self.drop(".writing.md")
        self.assertEqual(self.bridge.run_once(DAYTIME).filed, [])


class LockTests(BoardTestCase):
    def test_second_bridge_exits(self):
        lock = self.local_dir / "bridge.lock"
        with SingleInstance(lock):
            with self.assertRaises(AlreadyRunning):
                with SingleInstance(lock):
                    pass
        with SingleInstance(lock):
            pass  # free again

    def test_status_says_whether_the_bridge_is_running(self):
        from switchboard_lib import status
        lock = self.local_dir / "bridge.lock"
        self.assertFalse(status.collect(self.cfg)["bridge_running"])
        with SingleInstance(lock):
            data = status.collect(self.cfg)
            self.assertTrue(data["bridge_running"])
            self.assertTrue(data["bridge_python"])
            self.assertIn("running (pid", status.describe(data))
        data = status.collect(self.cfg)
        self.assertFalse(data["bridge_running"])
        self.assertIn("NOT RUNNING", status.describe(data))


class DueTests(BoardTestCase):
    """Notes with a due time ring the owner when that time comes."""

    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME - timedelta(hours=1))  # first start

    def remind(self, due, to=("jason",), kind="update", title="PT at 11"):
        return posting.post(self.board, sender="nyx", to=list(to), kind=kind, title=title,
                            body="Leave by 10.", due=due, now=DAYTIME - timedelta(minutes=30))

    def test_rings_once_when_due_not_before(self):
        note = self.remind(DAYTIME + timedelta(minutes=10))
        self.assertEqual(self.bridge.run_once(DAYTIME).rung, [])  # an update is silent on arrival
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(minutes=9)).due, [])
        rang = self.bridge.run_once(DAYTIME + timedelta(minutes=10)).due
        self.assertEqual([(a["id"], a["color"]) for a in rang], [(f"sb-due-{note.id}", "red")])
        self.assertIn("Due now: PT at 11", rang[0]["message"])
        self.assertEqual((rang[0]["rings"], rang[0]["choices"][0]), ("until-pressed", "Done"))
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(minutes=20)).due, [])

    def test_in_quiet_hours_it_rings_through_as_red(self):
        self.remind(QUIET + timedelta(days=1))
        self.bridge.run_once(DAYTIME)
        rang = self.bridge.run_once(QUIET + timedelta(days=1, minutes=1)).due
        self.assertEqual([a["color"] for a in rang], ["red"])

    def test_quiet_hours_can_hold_it_instead(self):
        self.write_config(due_rings_in_quiet_hours=False)
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.remind(QUIET + timedelta(days=1))
        self.bridge.run_once(DAYTIME)
        quiet = self.bridge.run_once(QUIET + timedelta(days=1, minutes=1))
        self.assertEqual(quiet.due, [])
        self.assertEqual(len(quiet.held), 1)
        later = self.bridge.run_once(DAYTIME + timedelta(days=1))
        self.assertEqual([a["color"] for a in later.released], ["red"])

    def test_closed_thread_or_other_recipient_does_not_ring(self):
        closed = self.remind(DAYTIME + timedelta(minutes=5), title="closed one")
        self.remind(DAYTIME + timedelta(minutes=5), to=("martha",), title="for martha")
        self.bridge.run_once(DAYTIME)
        posting.close(self.board, closed.thread, sender="jason", now=DAYTIME + timedelta(minutes=1))
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(minutes=6)).due, [])

    def test_to_all_rings_the_owner(self):
        self.remind(DAYTIME + timedelta(minutes=5), to=("all",))
        self.bridge.run_once(DAYTIME)
        self.assertEqual(len(self.bridge.run_once(DAYTIME + timedelta(minutes=5)).due), 1)

    def test_long_missed_due_time_is_skipped(self):
        self.remind(DAYTIME + timedelta(minutes=5))
        self.bridge.run_once(DAYTIME)
        self.assertEqual(self.bridge.run_once(DAYTIME + timedelta(days=1)).due, [])

    def test_due_times_survive_a_fresh_start(self):
        note = self.remind(DAYTIME + timedelta(hours=2))
        (self.local_dir / "bridge_state.json").unlink()
        fresh = Bridge(self.cfg)
        fresh.settle_seconds = 0
        fresh.run_once(DAYTIME)  # first start: remembers the due time while baselining
        rang = fresh.run_once(DAYTIME + timedelta(hours=2)).due
        self.assertEqual([a["id"] for a in rang], [f"sb-due-{note.id}"])

    def test_list_and_digest_show_what_is_coming(self):
        from switchboard_lib import digest
        self.remind(DAYTIME + timedelta(hours=3), title="SNAP call")
        page = digest.render(self.cfg, digest.build(self.cfg, DAYTIME))
        self.assertIn("## Due in the next day (1)", page)
        self.assertIn("5:00 PM: SNAP call", page)

    def test_bad_due_value_is_refused(self):
        note = notes.build(thread="20261201-x", sender="nyx", to=["jason"], kind="update", body="# x",
                           when=DAYTIME)
        note.fields["due"] = "friday morning"
        self.assertTrue(any("due" in p for p in notes.check(note, self.cfg.known_names(), "20261201-x")))

    def test_cli_due_on_board_clock(self):
        code, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--kind", "update",
                                   "--title", "SNAP call", "--due", "2099-12-04 12:30 PM")
        self.assertEqual(code, 0)
        self.assertEqual(data["due"], "2099-12-04T18:30:00Z")
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--due", "friday")
        self.assertNotEqual(code, 0)
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--due", "2020-01-01 08:00")
        self.assertIn("already past", out + err)


class GuideTemplateTests(BoardTestCase):
    def test_agent_guide_fill_in_template_is_accepted(self):
        import re
        from pathlib import Path
        guide = (Path(__file__).resolve().parent.parent / "docs" / "AGENT-GUIDE.md").read_text(encoding="utf-8")
        block = guide.split("<!-- fill-in-template -->", 1)[1].split("```", 2)[1].strip("\n")
        filled = {
            "<YYYYMMDD>-<HHMMSS>Z-<your name>-<kind>-<4 random hex digits, like 7c2e>": "20261203-171500Z-gemini-request-7c2e",
            "<an existing thread id to answer it, or YYYYMMDD-a-short-slug to start one>": "20261203-new-cover-art",
            "<your name>": "gemini",
            "<who it is for: the owner's name, an agent, or all>": "jason",
            "<request, reply, update, blocker, sale or refund>": "request",
            "<YYYY>-<MM>-<DD>T<HH>:<MM>:<SS>.000Z": "2026-12-03T17:15:00.000Z",
            "<one line saying what this is about>": "New cover art",
            "<your message>": "Two options are in docs/.",
        }
        text = "\n".join(l for l in block.splitlines() if not l.startswith("in_reply_to:"))
        for k, v in filled.items():
            text = text.replace(k, v)
        self.assertNotRegex(text, r"<[^>]+>")
        drop = self.board_path / "inbox" / "cover.md"
        drop.write_text(text + "\n", encoding="utf-8")
        note = posting.file_drop(self.board, drop)
        self.assertEqual(note.thread, "20261203-new-cover-art")
        self.assertTrue((self.board_path / "threads" / "20261203-new-cover-art" / f"{note.id}.md").is_file())


class BridgeCliTests(BoardTestCase):
    def test_once_and_dry_run(self):
        code, data = self.run_json("bridge", "--once")
        self.assertEqual(code, 0)
        self.assertEqual(data["baselined"], 0)
        code, data = self.run_json("bridge", "--dry-run")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
