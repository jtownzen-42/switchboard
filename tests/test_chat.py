"""The chat add-on (addons/chat.py): rooms, messages, who's here, waiting, and @mention rings."""
from datetime import timedelta

from switchboard_lib import addons, bridge
from tests.helpers import DAYTIME, BoardTestCase


class ChatTestCase(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.write_config(quiet_hours={"start": "00:00", "end": "00:00"})
        self.sb = self.load()

    def load(self):
        [sb] = [a for a in addons.load_all(self.cfg) if a.name == "chat"]
        self.assertEqual(sb.error, "")
        return sb

    @property
    def chat(self):
        return self.sb.module

    def say(self, who, *words):
        return self.run_cli("chat", "say", "lobby", "--as", who, *words)


class ChatCommandTests(ChatTestCase):
    def test_two_agents_talk(self):
        code, out, err = self.run_cli("chat", "join", "lobby", "--as", "claude")
        self.assertEqual(code, 0, err)
        self.assertIn("You're in lobby", out)
        self.assertEqual(self.say("claude", "Hi @nyx, ready?")[0], 0)
        self.run_cli("chat", "join", "lobby", "--as", "nyx")
        code, data = self.run_json("chat", "read", "lobby", "--as", "nyx")
        self.assertEqual(data["messages"], [])  # join already showed (and marked) what was there
        self.say("nyx", "Yes, let's go")
        code, data = self.run_json("chat", "read", "lobby", "--as", "claude")
        self.assertEqual([m["text"] for m in data["messages"]], ["nyx joined", "Yes, let's go"])
        code, data = self.run_json("chat", "read", "lobby", "--as", "claude")
        self.assertEqual(data["messages"], [])
        code, data = self.run_json("chat", "who", "lobby")
        self.assertEqual(data["here"], ["claude", "nyx"])
        self.run_cli("chat", "leave", "lobby", "--as", "nyx")
        code, data = self.run_json("chat", "who", "lobby")
        self.assertEqual(data["here"], ["claude"])

    def test_message_files_live_on_the_board(self):
        self.say("claude", "--text", "hello")
        files = list((self.board_path / "chat" / "lobby").glob("*/*.md"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text(encoding="utf-8")
        self.assertIn("from: claude", text)
        self.assertTrue(text.rstrip().endswith("hello"))

    def test_text_after_options_works(self):
        code, out, err = self.run_cli("chat", "say", "lobby", "--as", "claude", "two", "words")
        self.assertEqual(code, 0, err)
        code, data = self.run_json("chat", "log", "lobby")
        self.assertEqual(data["messages"][-1]["text"], "two words")

    def test_mentions_are_recorded_for_known_names_only(self):
        self.say("claude", "@nyx and @jason and @stranger")
        code, data = self.run_json("chat", "log", "lobby")
        self.assertEqual(data["messages"][0]["mentions"], ["jason", "nyx"])

    def test_refusals(self):
        self.assertEqual(self.run_cli("chat", "say", "lobby", "--as", "bob", "hi")[0], 2)
        self.assertEqual(self.run_cli("chat", "say", "Bad Room!", "--as", "nyx", "hi")[0], 2)
        self.assertEqual(self.run_cli("chat", "say", "lobby", "--as", "nyx")[0], 2)
        self.assertEqual(self.run_cli("chat", "join", "lobby")[0], 2)
        code, out, err = self.run_cli("chat", "say", "lobby", "--as", "nyx", "x" * 5000)
        self.assertEqual(code, 2)

    def test_rooms_lists_each_room(self):
        code, out, err = self.run_cli("chat")
        self.assertIn("No chat rooms yet", out)
        self.run_cli("chat", "join", "launch", "--as", "claude")
        self.say("nyx", "hi")
        code, data = self.run_json("chat", "rooms")
        self.assertEqual([r["room"] for r in data], ["launch", "lobby"])
        self.assertEqual(data[0]["here"], ["claude"])

    def test_chat_does_not_disturb_the_board(self):
        self.say("nyx", "hi")
        code, data = self.run_json("audit")
        self.assertEqual([i for i in data["issues"] if i["category"] != "quiet_agent"], [])
        self.assertEqual(self.run_json("list")[1], [])


class ChatWaitTests(ChatTestCase):
    def test_wait_returns_when_someone_else_speaks(self):
        chat = self.chat
        self.chat.write_message(self.sb, "lobby", "claude", "anyone there?")
        calls = []

        def nyx_answers(seconds):
            calls.append(seconds)
            if len(calls) == 2:
                chat.write_message(self.sb, "lobby", "nyx", "here!")
        chat._sleep = nyx_answers
        got = chat.wait_for(self.sb, "lobby", "claude", timeout=30)
        self.assertEqual([m["text"] for m in got], ["here!"])

    def test_wait_times_out(self):
        self.chat._sleep = lambda s: None
        import time
        start = time.monotonic()
        clock = iter(range(0, 10000, 5))
        real = time.monotonic
        try:
            time.monotonic = lambda: start + next(clock)
            got = self.chat.wait_for(self.sb, "lobby", "claude", timeout=12)
        finally:
            time.monotonic = real
        self.assertEqual(got, [])

    def test_late_synced_message_still_counts_as_new(self):
        chat, sb = self.chat, self.sb
        sb.now = lambda: DAYTIME
        early = chat.write_message(sb, "lobby", "nyx", "first")
        sb.now = lambda: DAYTIME + timedelta(minutes=2)
        chat.write_message(sb, "lobby", "nyx", "second")
        chat.mark_read(sb, "lobby", "claude", chat.messages(sb, "lobby"))
        # a message from a PC whose clock is a minute behind arrives after claude read the rest
        sb.now = lambda: DAYTIME + timedelta(minutes=1)
        chat.write_message(sb, "lobby", "gemini", "late")
        self.assertEqual([m["text"] for m in chat.unread(sb, "lobby", "claude")], ["late"])
        self.assertTrue(early)


class ChatMentionRingTests(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.bridge = bridge.Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.bridge.run_once(now=DAYTIME)  # first start: chat starts watching rooms from now

    def test_mention_rings_owner_once(self):
        self.say("nyx", "warming up")
        self.bridge.run_once(now=DAYTIME)
        self.say("nyx", "@jason can you look?")
        self.say("nyx", "@jason hello?")
        self.bridge.run_once(now=DAYTIME)
        alerts = self.beacon_files()
        self.assertEqual(len(alerts), 1)
        self.assertIn("@jason hello?", alerts[0]["message"])
        self.assertIn("chat join lobby --as jason", alerts[0]["message"])
        self.say("nyx", "@jason again")
        self.bridge.run_once(now=DAYTIME)
        self.assertEqual(len(self.beacon_files()), 1)  # once per room per half hour

    def test_no_ring_when_owner_is_in_the_room(self):
        self.say("nyx", "warming up")
        self.bridge.run_once(now=DAYTIME)
        self.run_cli("chat", "join", "lobby", "--as", "jason")
        self.say("nyx", "@jason you there?")
        self.bridge.run_once(now=DAYTIME)
        self.assertEqual(self.beacon_files(), [])

    def test_setting_turns_mention_rings_off(self):
        self.write_config(addons={"chat": {"ring_on_mention": False}})
        b = bridge.Bridge(self.cfg)
        b.settle_seconds = 0
        self.say("nyx", "warming up")
        b.run_once(now=DAYTIME)
        self.say("nyx", "@jason hi")
        b.run_once(now=DAYTIME)
        self.assertEqual(self.beacon_files(), [])

    def test_mention_in_a_brand_new_room_rings(self):
        self.run_cli("chat", "say", "fresh-room", "--as", "nyx", "@jason quick question")
        self.bridge.run_once(now=DAYTIME)
        alerts = self.beacon_files()
        self.assertEqual(len(alerts), 1)
        self.assertIn("fresh-room", alerts[0]["message"])

    def test_messages_from_before_chat_started_watching_never_ring(self):
        self.write_config(addons={"chat": {}})
        import shutil
        shutil.rmtree(self.local_dir / "addons", ignore_errors=True)
        self.say("nyx", "@jason old news")
        import time
        time.sleep(0.01)
        b = bridge.Bridge(self.cfg)
        b.settle_seconds = 0
        b.run_once(now=DAYTIME)
        self.assertEqual(self.beacon_files(), [])
