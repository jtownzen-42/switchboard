import unittest

from switchboard_lib import notes
from tests.helpers import BoardTestCase


class PostAndReplyTests(BoardTestCase):
    def post(self, **extra):
        args = ["post", "--from", "nyx", "--to", "jason", "--title", "Ship the ebook", "--body", "Cover is final."]
        for key, value in extra.items():
            args += [f"--{key}", value]
        return self.run_json(*args)

    def test_post_creates_thread_folder_and_valid_note(self):
        code, note = self.post()
        self.assertEqual(code, 0)
        folder = self.board_path / "threads" / note["thread"]
        self.assertTrue((folder / f"{note['id']}.md").is_file())
        self.assertRegex(note["thread"], r"^\d{8}-ship-the-ebook$")
        loaded = notes.read(folder / f"{note['id']}.md")
        self.assertEqual(notes.check(loaded, self.cfg.known_names(), note["thread"]), [])
        self.assertEqual(loaded.summary, "Ship the ebook")
        self.assertIn("Cover is final.", loaded.body)

    def test_same_title_twice_gets_a_new_thread(self):
        _, first = self.post()
        _, second = self.post()
        self.assertNotEqual(first["thread"], second["thread"])
        self.assertTrue(second["thread"].endswith("-2"))

    def test_no_temp_files_left_behind(self):
        _, note = self.post()
        leftovers = [p for p in self.board_path.rglob(".tmp.*")]
        self.assertEqual(leftovers, [])

    def test_refuses_unknown_sender_and_recipient(self):
        code, out, err = self.run_cli("post", "--from", "bob", "--to", "jason", "--title", "x", "--body", "y")
        self.assertEqual(code, 2)
        self.assertIn("from 'bob'", err)
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "bob", "--title", "x")
        self.assertEqual(code, 2)
        self.assertIn("to 'bob'", err)
        self.assertEqual(list((self.board_path / "threads").iterdir()), [])

    def test_cli_cannot_write_approvals(self):
        with self.assertRaises(SystemExit) as stop:  # argparse refuses the choice
            self.run_cli("post", "--from", "nyx", "--to", "jason", "--kind", "approval", "--title", "x")
        self.assertEqual(stop.exception.code, 2)

    def test_reply_close_and_reopen(self):
        _, first = self.post()
        thread = first["thread"]
        code, reply = self.run_json("reply", thread, "--from", "claude", "--to", "nyx", "--body", "On it.",
                                    "--in-reply-to", first["id"])
        self.assertEqual(code, 0)
        self.assertEqual(reply["in_reply_to"], first["id"])

        code, out, err = self.run_cli("close", thread, "--from", "claude")
        self.assertEqual(code, 2)
        self.assertIn("only jason, martha or the thread's author (nyx)", err)

        code, closed = self.run_json("close", thread, "--from", "martha", "--note", "Shipped.")
        self.assertEqual(code, 0)
        self.assertEqual(closed["kind"], "close")

        code, out, err = self.run_cli("reply", thread, "--from", "claude", "--to", "nyx", "--body", "late")
        self.assertEqual(code, 2)
        self.assertIn("closed", err)

        code, _ = self.run_json("reopen", thread, "--from", "jason")
        self.assertEqual(code, 0)
        code, _ = self.run_json("reply", thread, "--from", "claude", "--to", "nyx", "--body", "Back on it.")
        self.assertEqual(code, 0)

    def test_author_can_close_own_thread_but_not_reopen(self):
        _, first = self.post()
        code, _ = self.run_json("close", first["thread"], "--from", "nyx")
        self.assertEqual(code, 0)
        code, out, err = self.run_cli("reopen", first["thread"], "--from", "nyx")
        self.assertEqual(code, 2)

    def test_author_close_can_be_turned_off(self):
        self.write_config(author_can_close=False)
        _, first = self.post()
        code, out, err = self.run_cli("close", first["thread"], "--from", "nyx")
        self.assertEqual(code, 2)
        self.assertIn("only jason or martha", err)

    def test_reply_needs_body_and_real_thread(self):
        _, first = self.post()
        code, out, err = self.run_cli("reply", first["thread"], "--from", "claude", "--to", "nyx")
        self.assertEqual(code, 2)
        code, out, err = self.run_cli("reply", "20991231-nope", "--from", "claude", "--to", "nyx", "--body", "x")
        self.assertEqual(code, 2)
        self.assertIn("no thread", err)

    def test_reply_in_reply_to_must_exist(self):
        _, first = self.post()
        code, out, err = self.run_cli("reply", first["thread"], "--from", "claude", "--to", "nyx", "--body", "x",
                                      "--in-reply-to", "20261201-000000Z-nyx-request-ffff")
        self.assertEqual(code, 2)

    def test_body_from_stdin(self):
        code, out, err = self.run_cli("post", "--from", "nyx", "--to", "jason", "--title", "Piped", "--json", "--body-file", "-",
                                      stdin="Text from a pipe.")
        self.assertEqual(code, 0, err)
        self.assertIn("Text from a pipe.", out)


class ReadCommandTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        _, self.a = self.run_json("post", "--from", "nyx", "--to", "jason", "--title", "First", "--body", "a")
        _, self.b = self.run_json("post", "--from", "gemini", "--to", "claude", "--title", "Second", "--body", "b")
        self.run_json("close", self.b["thread"], "--from", "jason")

    def test_list_filters(self):
        code, open_threads = self.run_json("list")
        self.assertEqual([t["id"] for t in open_threads], [self.a["thread"]])
        _, closed = self.run_json("list", "--closed")
        self.assertEqual([t["id"] for t in closed], [self.b["thread"]])
        _, everything = self.run_json("list", "--all")
        self.assertEqual(len(everything), 2)
        _, to_jason = self.run_json("list", "--all", "--to", "jason")
        self.assertEqual([t["id"] for t in to_jason], [self.a["thread"]])
        _, by_gemini = self.run_json("list", "--all", "--from", "gemini")
        self.assertEqual([t["id"] for t in by_gemini], [self.b["thread"]])

    def test_list_text(self):
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn(self.a["thread"], out)
        self.assertIn("nyx -> jason", out)

    def test_show_orders_by_created_time(self):
        thread = self.a["thread"]
        folder = self.board_path / "threads" / thread
        # A note whose file name sorts first but whose time is later must still show last.
        late = notes.parse(notes.render(notes.build(thread=thread, sender="claude", to=["nyx"], kind="reply",
                                                    body="later", when=__import__("datetime").datetime(2099, 1, 1, tzinfo=__import__("datetime").timezone.utc))))
        late.fields["id"] = "19990101-000000Z-claude-reply-0000"
        (folder / "19990101-000000Z-claude-reply-0000.md").write_text(notes.render(late), encoding="utf-8")
        code, shown = self.run_json("show", thread)
        self.assertEqual(code, 0)
        self.assertEqual([n["body"] for n in shown["notes"]][-1], "later")

    def test_show_missing_thread(self):
        code, out, err = self.run_cli("show", "20990101-nothing")
        self.assertEqual(code, 2)

    def test_status(self):
        code, data = self.run_json("status")
        self.assertEqual(code, 0)
        self.assertEqual(data["open"], 1)
        self.assertEqual(data["closed_waiting_for_tidy"], 1)
        self.assertTrue(data["board_writable"])
        self.assertTrue(data["beacon_inbox_writable"])  # created on demand
        self.assertEqual(list(self.board_path.rglob(".tmp.*")), [])
        code, out, err = self.run_cli("status")
        self.assertIn("Quiet hours:", out)
        self.assertNotIn("NOT WRITABLE", out)

    def test_every_command_has_help(self):
        from switchboard_lib.cli import COMMANDS, build_parser
        build_parser()
        for name in list(COMMANDS):
            with self.subTest(command=name):
                with self.assertRaises(SystemExit) as stop:
                    self.run_cli(name, "--help")
                self.assertEqual(stop.exception.code, 0)


class BoardCheckTests(BoardTestCase):
    def test_missing_board_is_refused_clearly(self):
        self.write_config(board_path=str(self.tmp / "nowhere"))
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("Board folder not found", err)

    def test_missing_config_is_refused_clearly(self):
        self.config_path.unlink()
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("No config file", err)


if __name__ == "__main__":
    unittest.main()
