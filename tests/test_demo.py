"""The demo board in the repo must stay valid: every note passes the checks, and the only
things the audit finds are the two it is meant to show off."""
import shutil
import tempfile
import unittest
from pathlib import Path

from switchboard_lib import audit, config
from switchboard_lib.board import Board

REPO = Path(__file__).resolve().parent.parent


class DemoBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="switchboard-demo-"))
        shutil.copytree(REPO / "demo", self.tmp / "demo", ignore=shutil.ignore_patterns(".local"))
        self.cfg = config.load(str(self.tmp / "demo" / "switchboard.demo.json"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_relative_paths_count_from_the_config_file(self):
        self.assertEqual(self.cfg.board_path, (self.tmp / "demo" / "board").resolve())
        self.assertEqual(self.cfg.local_dir, (self.tmp / "demo" / ".local").resolve())

    def test_demo_board_is_valid(self):
        board = Board(self.cfg)
        board.check_readable()
        self.assertEqual(len(board.threads(include_done=True)), 5)
        found = {i.category for i in audit.run(self.cfg)}
        self.assertLessEqual(found, {"not_moved", "quiet_agent"})


if __name__ == "__main__":
    unittest.main()
