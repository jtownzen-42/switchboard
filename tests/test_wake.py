"""The wake add-on: off until configured, one wake for many notes, never two for one."""
from datetime import timedelta
from unittest import mock

from switchboard_lib import posting
from switchboard_lib.bridge import Bridge
from tests.helpers import DAYTIME, BoardTestCase

URL = "https://api.anthropic.com/v1/claude_code/routines/trig_test/fire"


class WakeTests(BoardTestCase):
    def start(self, settings=None, token="test-token"):  # secret-scan: ignore (fake)
        self.write_config(addons={"wake": settings if settings is not None else {"claude": {"url": URL}}})
        self.bridge = Bridge(self.cfg)
        self.bridge.settle_seconds = 0
        self.addon = next(a for a in self.bridge.addons.items if a.name == "wake")
        self.clock = DAYTIME
        self.addon.now = lambda: self.clock
        if token:
            (self.addon.local_folder() / "claude.token").write_text(token)
        self.sent = []
        self.answer = (200, 0)
        self.addon.module.send = self.fake_send
        self.run_bridge()

    def fake_send(self, url, token, text):
        self.sent.append((url, token, text))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def run_bridge(self, seconds=0):
        self.clock += timedelta(seconds=seconds)
        self.bridge.run_once(self.clock)

    def post(self, to="claude", kind="request", sender="nyx", title="Secret plan"):
        return posting.post(self.board, sender=sender, to=[to], kind=kind, title=title, now=self.clock)

    def test_nothing_happens_without_settings(self):
        self.start(settings={})
        self.post()
        self.run_bridge()
        self.assertEqual(self.sent, [])

    def test_sends_only_the_note_id_and_only_for_that_agent(self):
        self.start()
        self.post(to="gemini")
        self.post(kind="update")
        note = self.post()
        self.run_bridge()
        self.run_bridge(300)
        self.assertEqual(self.sent, [(URL, "test-token", f"New Switchboard note for claude: {note.id}")])

    def test_notes_close_together_share_the_next_wake(self):
        self.start()
        self.post()
        self.run_bridge()
        self.post()
        last = self.post()
        self.run_bridge(30)
        self.assertEqual(len(self.sent), 1)
        self.run_bridge(100)
        self.assertEqual(len(self.sent), 2)
        self.assertIn(last.id, self.sent[1][2])

    def test_unclear_result_is_not_repeated_but_a_refusal_is(self):
        self.start()
        self.answer = TimeoutError()
        self.post()
        self.run_bridge()
        self.run_bridge(4000)
        self.assertEqual(len(self.sent), 1)
        self.answer = (429, 600)
        self.post()
        self.run_bridge()
        self.run_bridge(599)
        self.assertEqual(len(self.sent), 2)
        self.answer = (200, 0)
        self.run_bridge(2)
        self.run_bridge(4000)
        self.assertEqual(len(self.sent), 3)

    def test_daily_cap(self):
        self.start({"claude": {"url": URL, "daily_cap": 2, "min_gap_seconds": 0}})
        for _ in range(4):
            self.post()
            self.run_bridge(1)
        self.assertEqual(len(self.sent), 2)

    def test_token_never_goes_to_another_address(self):
        self.start({"claude": {"url": "https://example.com/fire"}})
        self.post()
        self.run_bridge()
        self.assertEqual(self.sent, [])

    def test_missing_token_keeps_the_note_pending(self):
        self.start(token="")
        with mock.patch.object(self.addon, "warn"):
            self.post()
            self.run_bridge()
        self.assertEqual(self.sent, [])
        self.assertIn("claude", self.addon.data["pending"])
