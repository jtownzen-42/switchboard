"""Agent-chosen alerts: --alert, --color and --sound, the sounds list, and their safety limits."""
import struct
import unittest
import wave
from datetime import timedelta
from unittest import mock

from switchboard_lib import bridge, notes, posting, sounds
from switchboard_lib.bridge import Bridge
from tests.helpers import DAYTIME, QUIET, BoardTestCase

KEY = "ab" * 32


def write_wav(path, seconds=0.5, rate=8000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<h", 0) * int(rate * seconds))


class AlertFlagTests(BoardTestCase):
    """Part 1 and 2: the flags, and what they put in the note."""

    def test_post_with_colour_and_sound_stores_them(self):
        code, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--kind", "sale",
                                   "--title", "Sold one", "--color", "purple", "--sound", "cha-ching")
        self.assertEqual(code, 0)
        self.assertEqual((data["alert"], data["alert_color"], data["alert_sound"]), ("yes", "purple", "cha-ching"))
        text = (self.board_path / "threads" / data["thread"] / f"{data['id']}.md").read_text(encoding="utf-8")
        self.assertIn("\nalert: yes\nalert_color: purple\nalert_sound: cha-ching\n", text)

    def test_reply_alert_only(self):
        _, first = self.run_json("post", "--from", "nyx", "--to", "jason", "--title", "Ship it")
        code, data = self.run_json("reply", first["thread"], "--from", "nyx", "--to", "jason",
                                   "--kind", "update", "--body", "Shipped", "--alert")
        self.assertEqual(code, 0)
        self.assertEqual(data["alert"], "yes")
        self.assertNotIn("alert_color", data)
        self.assertNotIn("alert_sound", data)

    def test_no_flags_means_no_alert_fields(self):
        _, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--title", "Ship it")
        for key in ("alert", "alert_color", "alert_sound"):
            self.assertNotIn(key, data)

    def test_sound_name_with_wav_is_accepted(self):
        _, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--title", "x", "--sound", "Bell.wav")
        self.assertEqual(data["alert_sound"], "bell")

    def test_bad_colour_or_sound_is_refused(self):
        with self.assertRaises(SystemExit) as stop:  # argparse refuses colours it doesn't list
            self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--color", "pink")
        self.assertEqual(stop.exception.code, 2)
        code, _, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x",
                                    "--sound", "..\\..\\evil")
        self.assertEqual(code, 2)
        self.assertIn("not a sound name", err)

    def test_unknown_sound_is_allowed_with_a_warning(self):
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--sound", "kazoo")
        self.assertEqual(code, 0)
        self.assertIn("no sound called 'kazoo'", err)

    def test_template_carries_the_alert(self):
        code, data = self.run_json("template", "--from", "nyx", "--to", "jason", "--title", "Sold one",
                                   "--kind", "sale", "--color", "green", "--sound", "cha-ching")
        self.assertEqual(code, 0)
        self.assertIn("alert_sound: cha-ching", data["text"])

    def test_check_rules_for_alert_fields(self):
        note = notes.build(thread="20261201-x", sender="nyx", to=["jason"], kind="update", body="hi",
                           when=DAYTIME, alert={"color": "green", "sound": "bell"})
        self.assertEqual(notes.check(note, self.cfg.known_names()), [])
        note.fields["alert"] = "loud"
        note.fields["alert_sound"] = "../x"
        problems = " ".join(notes.check(note, self.cfg.known_names()))
        self.assertIn("alert 'loud' may only be 'yes'", problems)
        self.assertIn("alert_sound '../x'", problems)


class AlertRingTests(BoardTestCase):
    """Part 2 and 6: what the bridge rings, signed, within the limits."""

    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)  # first start

    def post(self, alert=None, kind="request", to=("jason",), title="Ship it", priority="normal"):
        return posting.post(self.board, sender="nyx", to=list(to), kind=kind, title=title,
                            priority=priority, alert=alert)

    def colours(self, result, field="color"):
        return [r[field] for r in result.rung]

    def test_chosen_colour_and_sound_ring(self):
        self.post({"color": "purple", "sound": "cha-ching"}, kind="sale")
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("purple", "cha-ching")])

    def test_alert_makes_a_silent_kind_ring(self):
        self.post(kind="update")  # silent as always
        self.post({"color": "", "sound": ""}, kind="update", title="Heads up")
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("yellow", "auto")])
        self.assertIn("Heads up", rung[0]["message"])

    def test_alert_rings_the_owner_even_for_agent_to_agent_notes(self):
        self.post({"color": "blue", "sound": ""}, kind="update", to=("claude",))
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME)), ["blue"])

    def test_sound_alone_keeps_the_usual_colour(self):
        self.post({"color": "", "sound": "bell"}, kind="refund")
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("orange", "bell")])

    def test_default_sound_means_auto(self):
        self.post({"color": "green", "sound": "default"}, kind="sale")
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME), "sound"), ["auto"])

    def test_unknown_colour_in_a_dropped_note_falls_back(self):
        note = self.post(kind="refund")
        self.bridge.run_once(DAYTIME)
        drop = notes.build(thread=note.thread, sender="nyx", to=["jason"], kind="refund", body="again",
                           when=DAYTIME + timedelta(minutes=1), alert={"color": "pink", "sound": "kazoo"})
        (self.board_path / "inbox" / "drop.md").write_text(notes.render(drop), encoding="utf-8")
        rung = self.bridge.run_once(DAYTIME + timedelta(minutes=2)).rung
        # Unknown colour: the note's usual colour. Unknown sound: passed on; Beacon plays the usual one.
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("orange", "kazoo")])

    def test_request_with_chosen_colour_keeps_the_buttons(self):
        self.post({"color": "purple", "sound": ""})
        self.assertEqual(self.bridge.run_once(DAYTIME).rung[0]["choices"], ["Approve", "Not now", "Call me"])

    def test_chosen_red_counts_toward_once_per_hour(self):
        note = self.post({"color": "red", "sound": ""}, kind="update")
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME)), ["red"])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], kind="update", body="again",
                      alert={"color": "red", "sound": ""})
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME + timedelta(minutes=10))), ["yellow"])

    def test_siren_at_most_once_per_thread_per_hour(self):
        note = self.post({"color": "orange", "sound": "siren"})
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME), "sound"), ["siren"])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], body="again",
                      alert={"color": "orange", "sound": "siren"})
        rung = self.bridge.run_once(DAYTIME + timedelta(minutes=30)).rung
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("orange", "auto")])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], body="an hour on",
                      alert={"color": "orange", "sound": "siren"})
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME + timedelta(minutes=61)), "sound"), ["siren"])

    def test_siren_after_urgent_red_in_the_same_hour_is_quietened(self):
        note = self.post(priority="urgent")
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME)), ["red"])
        posting.reply(self.board, note.thread, sender="nyx", to=["jason"], body="siren too",
                      alert={"color": "", "sound": "siren"})
        rung = self.bridge.run_once(DAYTIME + timedelta(minutes=5)).rung
        self.assertEqual([(r["color"], r["sound"]) for r in rung], [("yellow", "auto")])

    def test_quiet_hours_hold_every_chosen_colour_but_red(self):
        for i, color in enumerate(("green", "purple", "orange", "blue")):
            self.post({"color": color, "sound": "laugh"}, kind="update", title=f"case {i}")
        self.post({"color": "red", "sound": ""}, kind="update", title="fire")
        result = self.bridge.run_once(QUIET)
        self.assertEqual(self.colours(result), ["red"])
        self.assertEqual(sorted(h["color"] for h in result.held), ["blue", "green", "orange", "purple"])
        later = self.bridge.run_once(QUIET + timedelta(hours=10))
        self.assertEqual(len(later.released), 4)

    def test_default_rules_unchanged_without_flags(self):
        # Quiet hours still let green and orange through as before; only the flags change that.
        self.post(kind="sale", title="sold")
        self.post(kind="refund", title="refund")
        self.post(kind="reply", title="silent")
        result = self.bridge.run_once(QUIET)
        self.assertEqual(sorted(self.colours(result)), ["green", "orange"])
        self.assertEqual(sorted(r["sound"] for r in result.rung), ["auto", "cha-ching"])

    def test_a_sale_goes_cha_ching_without_flags(self):
        self.post(kind="sale", title="sold one")
        self.assertEqual([(r["color"], r["sound"]) for r in self.bridge.run_once(DAYTIME).rung],
                         [("green", "cha-ching")])

    def test_a_sale_with_only_a_colour_still_goes_cha_ching(self):
        self.post({"color": "purple", "sound": ""}, kind="sale")
        self.assertEqual([(r["color"], r["sound"]) for r in self.bridge.run_once(DAYTIME).rung],
                         [("purple", "cha-ching")])

    def test_other_kinds_keep_the_colours_usual_sound(self):
        self.post({"color": "green", "sound": ""}, kind="update")
        self.assertEqual(self.colours(self.bridge.run_once(DAYTIME), "sound"), ["auto"])

    def test_every_alert_is_style_signed_when_the_key_exists(self):
        self.local_dir.mkdir(parents=True, exist_ok=True)
        (self.local_dir / "beacon.key").write_text(KEY, encoding="utf-8")
        self.post({"color": "green", "sound": "cha-ching"}, kind="sale")
        self.post(kind="refund", title="no flags")
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual(len(rung), 2)
        for alert in rung:
            self.assertEqual(alert["alert_sig"], bridge.sign_style(alert, KEY.encode("ascii")))
        tampered = dict(rung[0], sound="siren")
        self.assertNotEqual(rung[0]["alert_sig"], bridge.sign_style(tampered, KEY.encode("ascii")))

    def test_style_signature_matches_beacons_shared_vector(self):
        key = ("0123456789abcdef" * 4).encode("ascii")
        payload = {"id": "sb-20261201-213012Z-nyx-sale-a1f3", "color": "green", "sound": "cha-ching",
                   "message": "Sold one!\nThread: 20261201-ship-ebook"}
        # Agent Beacon's --self-test-board checks the same values (SwitchboardReplyWriter.StyleSignatureOk).
        self.assertEqual(bridge.sign_style(payload, key),
                         "hmac-sha256:78e38ac9531c9572bb87526d63a2a2d0ef1c31541e7bf85c577463a6d30ddcb0")  # secret-scan: ignore (public test vector)
        self.assertEqual(bridge.sign_style(dict(payload, rings="3", speak="1", escalate="1"), key),
                         "hmac-sha256:e2a0bb0d19c6ab7623744cc1e7bdeda0c10db2d1f4415c2fe2039c64280ca01b")  # secret-scan: ignore (public test vector)


class TimedBeaconTests(BoardTestCase):
    """The timed beacon: --rings 1-10, signed, within the usual limits."""

    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)

    def test_rings_flag_stores_the_count_and_rings(self):
        code, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--kind", "update",
                                   "--title", "Are you home?", "--rings", "3")
        self.assertEqual(code, 0)
        self.assertEqual((data["alert"], data["alert_rings"]), ("yes", "3"))
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual([(r["color"], r["rings"]) for r in rung], [("yellow", "3")])

    def test_until_pressed_from_the_command_line(self):
        (self.local_dir / "beacon.key").write_text(KEY, encoding="utf-8")
        code, out, _ = self.run_cli("post", "--from", "nyx", "--to", "jason", "--kind", "request",
                                    "--title", "Drafts ready", "--rings", "until-pressed")
        self.assertEqual(code, 0)
        rung = self.bridge.run_once(DAYTIME).rung
        self.assertEqual([(r["color"], r["rings"]) for r in rung], [("yellow", "until-pressed")])
        self.assertEqual(rung[0]["alert_sig"], bridge.sign_style(rung[0], KEY.encode("ascii")))
        code, _, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x",
                                    "--rings", "until-pressed", "--escalate")
        self.assertNotEqual(code, 0)
        self.assertIn("--escalate", err)

    def test_until_pressed_red_counts_once_and_waits_out_quiet_hours_unless_red(self):
        first = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Deadline",
                             now=QUIET, alert={"color": "red", "rings": "until-pressed"})
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Drafts",
                     now=QUIET, alert={"rings": "until-pressed"})
        result = self.bridge.run_once(QUIET)
        self.assertEqual([(r["color"], r["rings"]) for r in result.rung], [("red", "until-pressed")])
        self.assertEqual([(h["color"], h["rings"]) for h in result.held], [("yellow", "until-pressed")])
        posting.reply(self.board, first.thread, sender="nyx", to=["jason"], body="again",
                      now=QUIET, alert={"color": "red", "rings": "until-pressed"})
        self.assertEqual(self.bridge.run_once(QUIET).rung, [])  # the hourly limit: this one is yellow, so held

    def test_rings_must_be_1_to_10(self):
        for bad in ("0", "11", "two"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--rings", bad)
        code, _, _ = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--rings", "10")
        self.assertEqual(code, 0)

    def test_check_refuses_a_bad_count_in_a_dropped_note(self):
        note = notes.build(thread="20261201-x", sender="nyx", to=["jason"], kind="update", body="hi",
                           when=DAYTIME, alert={"rings": "3"})
        self.assertEqual(notes.check(note, self.cfg.known_names()), [])
        note.fields["alert_rings"] = "50"
        self.assertIn("alert_rings '50' must be a whole number from 1 to 10",
                      " ".join(notes.check(note, self.cfg.known_names())))

    def test_ordinary_alerts_have_no_ring_count(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Ship it")
        self.assertNotIn("rings", self.bridge.run_once(DAYTIME).rung[0])

    def test_ring_count_is_signed(self):
        self.local_dir.mkdir(parents=True, exist_ok=True)
        (self.local_dir / "beacon.key").write_text(KEY, encoding="utf-8")
        posting.post(self.board, sender="nyx", to=["jason"], kind="update", title="Home?",
                     alert={"color": "blue", "rings": "5"})
        alert = self.bridge.run_once(DAYTIME).rung[0]
        self.assertEqual(alert["alert_sig"], bridge.sign_style(alert, KEY.encode("ascii")))
        self.assertNotEqual(alert["alert_sig"], bridge.sign_style(dict(alert, rings="10"), KEY.encode("ascii")))

    def test_timed_beacon_still_waits_out_quiet_hours(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="update", title="Home?",
                     alert={"color": "green", "rings": "4"})
        result = self.bridge.run_once(QUIET)
        self.assertEqual(result.rung, [])
        self.assertEqual([h["rings"] for h in result.held], ["4"])


class SoundListTests(BoardTestCase):
    """Part 4 and 5: built-in sounds and the owner's own .wav files."""

    def setUp(self):
        super().setUp()
        self.sounds = self.tmp / "sounds"
        self.sounds.mkdir()
        self.write_config(sounds_dir=str(self.sounds))

    def test_lists_built_ins(self):
        code, data = self.run_json("sounds")
        self.assertEqual(code, 0)
        names = [s["name"] for s in data["sounds"]]
        for name in ("default", "cha-ching", "siren", "bell", "laugh"):
            self.assertIn(name, names)
        self.assertIn("purple", data["colors"])

    def test_dropped_wav_is_listed_and_usable(self):
        write_wav(self.sounds / "Woohoo.wav", 1.0)
        write_wav(self.sounds / "long-one.wav", 4.0)
        (self.sounds / "broken.wav").write_bytes(b"not a wav")
        (self.sounds / ".hidden.wav").write_bytes(b"x")
        (self.sounds / "readme.txt").write_text("x")
        code, data = self.run_json("sounds")
        mine = {s["name"]: s for s in data["sounds"] if s["source"] != "built-in"}
        self.assertEqual(sorted(mine), ["broken", "long-one", "woohoo"])
        self.assertEqual(mine["woohoo"]["seconds"], 1.0)
        self.assertEqual(mine["woohoo"]["problem"], "")
        self.assertIn("first 3 s", mine["long-one"]["about"])
        self.assertIn("not a readable .wav", mine["broken"]["problem"])
        self.assertTrue(sounds.known(self.cfg, "woohoo"))
        self.assertFalse(sounds.known(self.cfg, "broken"))
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--sound", "woohoo")
        self.assertEqual((code, err), (0, ""))

    def test_text_output_explains_the_folder(self):
        code, out, _ = self.run_cli("sounds")
        self.assertIn(str(self.sounds), out)
        self.assertIn("cha-ching", out)

    def test_default_folder_is_beacons(self):
        self.write_config(sounds_dir="")
        with mock.patch.dict("os.environ", {"APPDATA": str(self.tmp / "roaming")}):
            self.assertEqual(sounds.sounds_dir(self.cfg), self.tmp / "roaming" / "AgentBeacon" / "sounds")

    def test_names(self):
        self.assertEqual(sounds.clean_name(" Cha-Ching.WAV "), "cha-ching")
        self.assertEqual(sounds.clean_name("a/b"), "")
        self.assertEqual(sounds.clean_name("x" * 41), "")
        self.assertEqual(sounds.beacon_name("default"), "auto")
        self.assertEqual(sounds.beacon_name(""), "auto")


if __name__ == "__main__":
    unittest.main()


class FollowUpTests(BoardTestCase):
    """Session links, quick replies, spoken alerts, escalation and the owner's away mode."""

    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(DAYTIME)

    def ring(self, when=DAYTIME):
        return self.bridge.run_once(when).rung

    def test_session_link_is_the_open_button(self):
        code, data = self.run_json("post", "--from", "claude", "--to", "jason", "--title", "Ship it",
                                   "--session", "https://claude.ai/code/session_abc")
        self.assertEqual((code, data["session"]), (0, "https://claude.ai/code/session_abc"))
        self.assertEqual(self.ring()[0]["open"], "https://claude.ai/code/session_abc")

    def test_without_a_session_the_button_opens_the_note(self):
        note = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Ship it")
        opened = self.ring()[0]["open"]
        self.assertTrue(opened.endswith(f"{note.id}.md"), opened)

    def test_config_gives_each_agent_a_default_session(self):
        self.write_config(agent_sessions={"gemini": "https://gemini.google.com/app"})
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        posting.post(self.board, sender="gemini", to=["jason"], kind="request", title="Ship it")
        self.assertEqual(self.ring()[0]["open"], "https://gemini.google.com/app")

    def test_bad_session_links_are_refused(self):
        code, _, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x",
                                    "--session", "file:///C:/evil.exe")
        self.assertEqual(code, 2)
        self.assertIn("https://", err)
        with self.assertRaises(Exception):
            self.write_config(agent_sessions={"nyx": "http://plain.example"})

    def test_quick_replies_on_every_note_alert(self):
        posting.post(self.board, sender="nyx", to=["jason"], kind="sale", title="Sold one")
        alert = self.ring()[0]
        self.assertEqual(alert["choices"], ["On it", "Later", "Call me"])
        self.assertEqual(alert["board_reply_to"], "nyx")

    def test_speak_and_escalate(self):
        code, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--kind", "update", "--title", "Home?",
                                   "--rings", "3", "--escalate", "--speak")
        self.assertEqual((data["alert_speak"], data["alert_escalate"]), ("yes", "yes"))
        alert = self.ring()[0]
        self.assertEqual((alert["speak"], alert["escalate"], alert["rings"]), ("1", "1", "3"))

    def test_escalate_needs_rings(self):
        code, _, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "x", "--escalate")
        self.assertEqual(code, 2)
        self.assertIn("--rings", err)
        note = notes.build(thread="20261201-x", sender="nyx", to=["jason"], kind="update", body="hi",
                           when=DAYTIME, alert={"escalate": "yes"})
        self.assertIn("alert_escalate needs alert_rings", " ".join(notes.check(note, self.cfg.known_names())))

    def set_away(self, until):
        self.board.heartbeats_dir.mkdir(parents=True, exist_ok=True)
        (self.board.heartbeats_dir / "jason.txt").write_text(
            f"owner: jason\naway_until: {notes.iso(until)}\n", encoding="utf-8")

    def test_away_skips_timed_beacons_but_not_red(self):
        self.set_away(DAYTIME + timedelta(hours=2))
        posting.post(self.board, sender="nyx", to=["jason"], kind="update", title="Home?", alert={"rings": "3"})
        posting.post(self.board, sender="nyx", to=["jason"], kind="update", title="Fire",
                     alert={"color": "red", "rings": "3"})
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Plain ask")
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(sorted(r["color"] for r in result.rung), ["red", "yellow"])
        self.assertEqual(sum(1 for r in result.rung if "rings" in r), 1)

    def test_until_pressed_is_not_skipped_while_away(self):
        self.set_away(DAYTIME + timedelta(hours=2))
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Drafts",
                     now=DAYTIME, alert={"rings": "until-pressed"})
        result = self.bridge.run_once(DAYTIME)
        self.assertEqual(result.skipped, [])
        self.assertEqual(len(result.rung) + len(result.held), 1)

    def test_away_ends_by_itself(self):
        self.set_away(DAYTIME - timedelta(minutes=1))
        posting.post(self.board, sender="nyx", to=["jason"], kind="update", title="Home?", alert={"rings": "3"})
        self.assertEqual(len(self.ring()), 1)

    def test_away_command_and_warning(self):
        code, data = self.run_json("away")
        self.assertEqual((code, data["away"]), (0, False))
        from datetime import datetime, timezone
        self.set_away(datetime.now(timezone.utc) + timedelta(hours=2))
        code, data = self.run_json("away")
        self.assertTrue(data["away"])
        code, _, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "Home?", "--rings", "2")
        self.assertEqual(code, 0)
        self.assertIn("is away until", err)


class InboxDropAlertTests(BoardTestCase):
    """Agents that only drop files (like a Muse agent through Drive) get every option too."""

    def test_dropped_note_with_every_alert_field(self):
        bridge_ = Bridge(self.cfg)
        bridge_.settle_seconds = 0
        bridge_.run_once(DAYTIME)
        drop = notes.build(thread="20261207-home", sender="nyx", to=["jason"], kind="update", body="# Home?",
                           when=DAYTIME, alert={"color": "purple", "sound": "laugh", "rings": "3", "speak": "yes",
                                                "escalate": "yes"})
        drop.fields["session_id"] = "5de49158-ddf4-4c1b-b814-68b492703083"
        (self.board_path / "inbox" / "drop.md").write_text(notes.render(drop), encoding="utf-8")
        result = bridge_.run_once(DAYTIME + timedelta(minutes=1))
        self.assertEqual(len(result.filed), 1)
        alert = result.rung[0]
        self.assertEqual((alert["color"], alert["sound"], alert["rings"], alert["speak"], alert["escalate"]),
                         ("purple", "laugh", "3", "1", "1"))
        self.assertIn("Session: 5de49158-ddf4-4c1b-b814-68b492703083", alert["message"])

    def test_bad_session_id_is_rejected(self):
        drop = notes.build(thread="20261207-home", sender="nyx", to=["jason"], kind="update", body="x", when=DAYTIME)
        drop.fields["session_id"] = "../../x y"
        self.assertIn("session_id must be", " ".join(notes.check(drop, self.cfg.known_names())))


class AppLinkTests(BoardTestCase):
    def test_grokbot_links_are_sessions(self):
        link = "grokbot://app/v1/agent?id=f3e7bb21-6584-4cf0-8b6a-39f63a88c220"
        code, data = self.run_json("post", "--from", "martha", "--to", "jason", "--title", "x", "--session", link)
        self.assertEqual((code, data["session"]), (0, link))
        self.write_config(agent_sessions={"martha": link})
        self.assertEqual(self.cfg.agent_sessions["martha"], link)

    def test_other_schemes_and_tricks_are_refused(self):
        for bad in ("ms-settings://x", "calc://x", "grokbot://app/../x", 'grokbot://app?id=1" --evil', "file:///C:/x.exe"):
            with self.subTest(bad=bad):
                code, _, _ = self.run_cli("post", "--from", "martha", "--to", "jason", "--title", "x", "--session", bad)
                self.assertEqual(code, 2)
