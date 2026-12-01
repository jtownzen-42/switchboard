import unittest
from datetime import datetime, timezone
from pathlib import Path

from switchboard_lib import notes

NAMES = ["jason", "martha", "nyx"]
WHEN = datetime(2026, 12, 1, 21, 30, 12, tzinfo=timezone.utc)


def sample(**changes) -> notes.Note:
    note = notes.build(thread="20261201-ship-ebook", sender="nyx", to=["jason"], kind="request",
                       body="Ship the ebook?", when=WHEN)
    note.fields.update(changes)
    return note


class NoteFormatTests(unittest.TestCase):
    def test_round_trip(self):
        note = sample()
        again = notes.parse(notes.render(note))
        self.assertEqual(again.fields, note.fields)
        self.assertEqual(again.body, "Ship the ebook?")
        self.assertEqual(notes.check(again, NAMES), [])

    def test_id_shape(self):
        note = sample()
        self.assertRegex(note.id, r"^20261201-213012Z-nyx-request-[0-9a-f]{4}$")
        self.assertEqual(note.fields["created"], "2026-12-01T21:30:12.000Z")

    def test_windows_line_endings_and_bom(self):
        text = "﻿" + notes.render(sample()).replace("\n", "\r\n")
        self.assertEqual(notes.check(notes.parse(text), NAMES), [])

    def test_summary_skips_heading_marks(self):
        self.assertEqual(notes.parse(notes.render(sample())).summary, "Ship the ebook?")
        self.assertEqual(notes.Note({}, "\n# Title here\nmore").summary, "Title here")

    def test_bad_values_are_named(self):
        cases = {
            "kind": ("chat", "kind 'chat'"),
            "priority": ("asap", "priority 'asap'"),
            "from": ("stranger", "from 'stranger'"),
            "to": ("jason, bob", "to 'bob'"),
            "created": ("yesterday", "created 'yesterday'"),
            "thread": ("Has Spaces", "thread 'Has Spaces'"),
            "source": ("me", "source may only be"),
            "in_reply_to": ("nope", "in_reply_to 'nope'"),
        }
        for key, (value, expected) in cases.items():
            with self.subTest(key=key):
                problems = notes.check(sample(**{key: value}), NAMES)
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_missing_fields_and_body(self):
        note = sample()
        del note.fields["priority"]
        note.body = "  "
        problems = notes.check(note, NAMES)
        self.assertIn("missing 'priority'", problems)
        self.assertIn("the body is empty", problems)

    def test_unknown_field_and_huge_body(self):
        note = sample(mood="happy")
        note.body = "x" * (notes.MAX_BODY_BYTES + 1)
        problems = notes.check(note, NAMES)
        self.assertIn("unknown field 'mood'", problems)
        self.assertTrue(any("over 20 KB" in p for p in problems))

    def test_header_problems(self):
        self.assertTrue(notes.parse("no header").problems)
        self.assertTrue(notes.parse("---\nid: x\nbody").problems)
        self.assertIn("header field 'id' appears twice", notes.parse("---\nid: a\nid: b\n---\nhi").problems)

    def test_folder_and_file_name_must_match(self):
        note = sample()
        note.path = Path("x/other-name.md")
        problems = notes.check(note, NAMES, folder_thread="20261201-other")
        self.assertTrue(any("does not match its folder" in p for p in problems))
        self.assertTrue(any("file name" in p for p in problems))

    def test_slugify(self):
        self.assertEqual(notes.slugify("Ship the eBook!! (v2)"), "ship-the-ebook-v2")
        self.assertEqual(notes.slugify("???"), "thread")
        self.assertLessEqual(len(notes.slugify("word " * 30)), 40)


class SignatureTests(unittest.TestCase):
    KEY = b"ab" * 32

    def beacon_note(self) -> notes.Note:
        note = sample(source=notes.BEACON_SOURCE)
        note.fields["from"] = "jason"
        note.fields["kind"] = "approval"
        note.fields["signature"] = notes.sign(note, self.KEY)
        return notes.parse(notes.render(note))

    def test_signed_note_is_owner_reply(self):
        self.assertTrue(notes.is_owner_reply(self.beacon_note(), self.KEY))

    def test_any_change_breaks_the_signature(self):
        note = self.beacon_note()
        note.body = "Ship it twice"
        self.assertFalse(notes.is_owner_reply(note, self.KEY))

    def test_wrong_or_missing_key_fails(self):
        self.assertFalse(notes.is_owner_reply(self.beacon_note(), b"cd" * 32))
        self.assertFalse(notes.is_owner_reply(self.beacon_note(), None))

    def test_marker_without_signature_fails(self):
        note = self.beacon_note()
        del note.fields["signature"]
        self.assertFalse(notes.is_owner_reply(note, self.KEY))

    def test_shared_vector_with_agent_beacon(self):
        """Agent Beacon's self-test checks the same note, key and signature (SwitchboardReplyWriter.cs).
        If this changes, Beacon's writeback breaks: change both together."""
        note = notes.Note({"id": "20261201-231000Z-jason-approval-5d0a", "thread": "20261201-ship-ebook",
                           "from": "jason", "to": "nyx", "kind": "approval", "priority": "normal",
                           "created": "2026-12-01T23:10:00.000Z",
                           "in_reply_to": "20261201-213012Z-nyx-request-a1f3", "source": notes.BEACON_SOURCE},
                          'Jason pressed "Approve" on Agent Beacon at 5:10 PM on Dec 1.')
        key = ("0123456789abcdef" * 4).encode("ascii")
        self.assertEqual(notes.sign(note, key),
                         "hmac-sha256:b05eac16b6bb59a9fe5ef3a6b78739314350b08f664ffc40ba7cdc20f621a7ed")  # secret-scan: ignore

    def test_load_key(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "beacon.key"
            path.write_text("ab" * 32 + "\n")
            self.assertEqual(notes.load_key(path), self.KEY)
            path.write_text("too short")
            self.assertIsNone(notes.load_key(path))
            self.assertIsNone(notes.load_key(Path(d) / "missing.key"))


if __name__ == "__main__":
    unittest.main()
