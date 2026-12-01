import unittest

from switchboard_lib import notes, posting
from switchboard_lib.bridge import Bridge
from tests.helpers import DAYTIME, BoardTestCase


class TemplateTests(BoardTestCase):
    def test_new_thread_template_files_cleanly_from_inbox(self):
        bridge = Bridge(self.cfg)
        bridge.settle_seconds = 0
        bridge.run_once(DAYTIME)
        code, data = self.run_json("template", "--from", "gemini", "--to", "jason", "--title", "Need a logo")
        self.assertEqual(code, 0)
        self.assertTrue(data["file_name"].endswith("-gemini-request-" + data["file_name"][-7:-3] + ".md"))
        (self.board_path / "inbox" / data["file_name"]).write_text(data["text"], encoding="utf-8")
        result = bridge.run_once(DAYTIME)
        self.assertEqual(len(result.filed), 1)
        self.assertEqual(len(result.rung), 1)

    def test_reply_template_for_existing_thread(self):
        first = posting.post(self.board, sender="nyx", to=["gemini"], kind="request", title="Draft copy")
        code, data = self.run_json("template", "--from", "gemini", "--to", "nyx", "--kind", "reply",
                                   "--thread", first.thread)
        self.assertEqual(code, 0)
        note = notes.parse(data["text"])
        self.assertEqual(note.thread, first.thread)
        self.assertEqual(notes.check(note, self.cfg.known_names(), first.thread), [])

    def test_refusals(self):
        code, out, err = self.run_cli("template", "--from", "gemini", "--to", "jason", "--thread", "20990101-none")
        self.assertEqual(code, 2)
        code, out, err = self.run_cli("template", "--from", "gemini", "--to", "jason", "--kind", "reply")
        self.assertEqual(code, 2)
        code, out, err = self.run_cli("template", "--from", "bob", "--to", "jason")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
