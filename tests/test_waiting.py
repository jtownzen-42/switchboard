import unittest
from datetime import timedelta

from switchboard_lib import posting
from tests.helpers import DAYTIME, BoardTestCase


class WaitingTests(BoardTestCase):
    def post(self, sender, to, title, when):
        return posting.post(self.board, sender=sender, to=[to], kind="request", title=title, now=when)

    def test_lists_unanswered_notes_oldest_first(self):
        old = self.post("nyx", "jason", "Old question", DAYTIME - timedelta(days=2))
        new = self.post("claude", "jason", "New question", DAYTIME - timedelta(hours=1))
        answered = self.post("gemini", "jason", "Answered already", DAYTIME - timedelta(days=3))
        posting.reply(self.board, answered.thread, sender="jason", to=["gemini"], body="Done.",
                      now=DAYTIME - timedelta(days=2, hours=12))
        self.post("nyx", "claude", "Not for jason", DAYTIME)
        code, data = self.run_json("waiting")
        self.assertEqual(code, 0)
        self.assertEqual([d["thread"] for d in data], [old.thread, new.thread])

    def test_a_later_note_to_you_waits_again(self):
        first = self.post("nyx", "jason", "Ship it?", DAYTIME - timedelta(days=1))
        posting.reply(self.board, first.thread, sender="jason", to=["nyx"], body="Yes.",
                      now=DAYTIME - timedelta(hours=20))
        again = posting.reply(self.board, first.thread, sender="nyx", to=["jason"], body="Price?",
                              now=DAYTIME - timedelta(hours=2))
        _, data = self.run_json("waiting")
        self.assertEqual([d["note"]["id"] for d in data], [again.id])

    def test_closed_threads_wait_on_nobody_and_agents_have_lists(self):
        note = self.post("nyx", "claude", "Review this", DAYTIME)
        _, data = self.run_json("waiting", "--for", "claude")
        self.assertEqual(len(data), 1)
        posting.close(self.board, note.thread, sender="martha")
        _, data = self.run_json("waiting", "--for", "claude")
        self.assertEqual(data, [])

    def test_text_and_unknown_name(self):
        self.post("nyx", "jason", "Ship it?", DAYTIME)
        code, out, err = self.run_cli("waiting")
        self.assertIn("1 thread waiting on jason", out)
        self.assertIn("Ship it?", out)
        code, out, err = self.run_cli("waiting", "--for", "bob")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
