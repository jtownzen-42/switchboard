"""The wake add-on: one wake per burst, limits, and never two sessions for one note."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import timedelta
from unittest import mock

from switchboard_lib import addons, posting
from tests.helpers import DAYTIME, BoardTestCase


class WakeTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.load()
        self.now = DAYTIME
        self.sent = []
        self.outcome = "sent"

    def load(self):
        self.sb = next(a for a in addons.load_all(self.cfg) if a.name == "wake")
        self.sb.now = lambda: self.now

        def post(link, text):
            self.sent.append(text)
            return self.outcome
        self.real_post, self.sb.module._post = self.sb.module._post, post

    def link(self, **changes):
        data = {"url": "https://example.invalid/fire", "token": "t"}
        data.update(changes)
        (self.sb.local_folder() / "claude.json").write_text(json.dumps(data), encoding="utf-8")

    def note(self, sender="nyx", to=("claude",), kind="request"):
        note = posting.post(self.board, sender=sender, to=list(to), kind=kind, title="private words")
        self.sb.call("on_note", note)
        return note

    def tick(self, minutes=0):
        self.now += timedelta(minutes=minutes)
        self.sb.call("on_tick")

    def test_off_without_a_link(self):
        self.note()
        self.tick()
        self.assertEqual(self.sent, [])

    def test_burst_is_one_wake_with_ids_only(self):
        self.link()
        first, second = self.note(), self.note()
        self.tick()
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn(first.id, self.sent[0])
        self.assertIn(second.id, self.sent[0])
        self.assertNotIn("private words", self.sent[0])

    def test_note_inside_the_gap_waits_and_is_not_lost(self):
        self.link()
        self.note()
        self.tick()
        late = self.note()
        self.tick(5)
        self.assertEqual(len(self.sent), 1)
        self.load()  # the bridge restarted meanwhile
        self.tick(5)
        self.assertEqual(len(self.sent), 2)
        self.assertIn(late.id, self.sent[1])

    def test_refused_is_retried_but_unclear_is_not(self):
        self.link()
        self.outcome = "refused"
        self.note()
        self.tick()
        self.outcome = "unknown"
        self.tick(10)
        self.tick(10)
        self.assertEqual(len(self.sent), 2)

    def test_daily_limit(self):
        self.write_config(addons={"wake": {"max_per_day": 1}})
        self.load()
        self.link()
        self.note()
        self.tick()
        self.note()
        self.tick(20)
        self.assertEqual(len(self.sent), 1)
        self.tick(24 * 60)
        self.assertEqual(len(self.sent), 2)

    def test_a_redirect_is_refused_and_the_token_is_not_passed_on(self):
        hits = []

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                hits.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        module = next(a for a in addons.load_all(self.cfg) if a.name == "wake").module
        link = {"url": f"http://127.0.0.1:{server.server_port}/fire", "token": "t"}
        self.assertEqual(module._post(link, "x"), "refused")
        self.assertEqual(hits, ["/fire"])

    def test_updates_other_agents_and_plain_http_do_not_wake(self):
        self.link()
        self.note(kind="update")
        self.note(to=("gemini",))
        self.note(sender="claude", to=("claude",))
        self.link(url="http://example.invalid/fire")
        self.note()
        self.tick()
        self.assertEqual(self.sent, [])

    def test_note_to_all_wakes_everyone_with_a_link_but_the_sender(self):
        self.link()
        self.note(to=("all",))
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.note(sender="claude", to=("all",))
        self.tick(20)
        self.assertEqual(len(self.sent), 1)

    def test_request_carries_the_headers_the_wake_endpoint_requires(self):
        with mock.patch("urllib.request.OpenerDirector.open") as send:
            self.assertEqual(self.real_post({"url": "https://example.invalid/fire", "token": "t"}, "ids"), "sent")
        request = send.call_args[0][0]
        self.assertEqual(request.get_header("Authorization"), "Bearer t")
        self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")
        self.assertTrue(request.get_header("Anthropic-beta"))
