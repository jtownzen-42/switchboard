import json
import shutil
import unittest

from switchboard_lib import notes
from tests.helpers import BoardTestCase


class SetupTests(BoardTestCase):
    def test_setup_makes_folders_key_and_docs_and_is_repeatable(self):
        shutil.rmtree(self.board_path / "inbox")
        code, data = self.run_json("setup")
        self.assertEqual(code, 0, data)
        self.assertTrue((self.board_path / "inbox").is_dir())
        key_file = self.local_dir / "beacon.key"
        key = notes.load_key(key_file)
        self.assertIsNotNone(key)
        self.assertTrue((self.board_path / "docs" / "SPEC.md").is_file())
        self.assertTrue((self.local_dir / "backups").is_dir())
        code, data = self.run_json("setup")
        self.assertEqual(code, 0)
        self.assertEqual(notes.load_key(key_file), key)  # never replaced
        self.assertEqual(sorted(p.name for p in self.board_path.iterdir()),
                         ["backups", "docs", "done", "heartbeats", "inbox", "threads"])

    def test_setup_without_config_creates_one_from_the_example(self):
        self.config_path.unlink()
        code, data = self.run_json("setup")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(self.config_path.read_text())["owner"], "alex")

    def test_setup_refuses_a_missing_board(self):
        self.write_config(board_path=str(self.tmp / "nowhere"))
        code, out, err = self.run_cli("setup")
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)


if __name__ == "__main__":
    unittest.main()
