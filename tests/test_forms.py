import unittest

from switchboard_lib import forms, notes
from switchboard_lib.bridge import Bridge
from tests.helpers import DAYTIME, BoardTestCase


class FormTests(BoardTestCase):
    def test_post_with_approval_form(self):
        code, data = self.run_json("post", "--from", "nyx", "--to", "jason", "--form", "approval",
                                   "--title", "Publish the ebook at $9?", "--field", "price=$9",
                                   "--field", "link=https://example.com/ebook", "--field", "deadline=Friday",
                                   "--body", "Cover is final.")
        self.assertEqual(code, 0)
        self.assertEqual(data["kind"], "request")
        self.assertEqual(data["summary"], "Publish the ebook at $9?")
        body = data["body"]
        self.assertLess(body.index("**Price:** $9"), body.index("**Link:**"))
        self.assertLess(body.index("**Deadline:** Friday"), body.index("Cover is final."))

    def test_bug_form_is_a_blocker(self):
        code, data = self.run_json("post", "--from", "martha", "--to", "jason", "--form", "bug",
                                   "--title", "Checkout down", "--field", "what=500 errors",
                                   "--field", "since=9:10 PM", "--field", "impact=no sales")
        self.assertEqual(code, 0)
        self.assertEqual(data["kind"], "blocker")

    def test_missing_or_unknown_fields_refused(self):
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--form", "approval",
                                      "--title", "Yes?", "--field", "price=$9")
        self.assertEqual(code, 2)
        self.assertIn("link", err)
        self.assertIn("deadline", err)
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--form", "approval", "--title", "Yes?",
                                      "--field", "price=1", "--field", "link=x", "--field", "deadline=y",
                                      "--field", "colour=red")
        self.assertEqual(code, 2)
        self.assertIn("colour", err)
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "Yes?", "--field", "price=1")
        self.assertEqual(code, 2)

    def test_template_form_drop_files_cleanly(self):
        bridge = Bridge(self.cfg)
        bridge.settle_seconds = 0
        bridge.run_once(DAYTIME)
        code, data = self.run_json("template", "--from", "gemini", "--to", "jason", "--form", "bug",
                                   "--title", "Image server down")
        self.assertEqual(code, 0)
        note = notes.parse(data["text"])
        self.assertEqual(note.kind, "blocker")
        self.assertIn("**Impact:**", note.body)
        (self.board_path / "inbox" / data["file_name"]).write_text(data["text"], encoding="utf-8")
        result = bridge.run_once(DAYTIME)
        self.assertEqual(len(result.filed), 1)

    def test_forms_command_lists_every_form(self):
        code, data = self.run_json("forms")
        self.assertEqual(code, 0)
        self.assertEqual([f["name"] for f in data], list(forms.FORMS))


if __name__ == "__main__":
    unittest.main()
