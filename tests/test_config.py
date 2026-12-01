import unittest
from datetime import datetime, timezone

from switchboard_lib import config
from tests.helpers import DAYTIME, QUIET

BASE = {"board_path": "/tmp/b", "owner": "jason", "agents": ["martha", "nyx"], "timezone": "America/Chicago",
        "local_dir": "/tmp/local"}


def make(**changes):
    raw = dict(BASE)
    raw.update(changes)
    return config.from_dict(raw)


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = make()
        self.assertEqual(cfg.keep_daily, 14)
        self.assertEqual(cfg.keep_weekly, 8)
        self.assertEqual(str(cfg.backup_dir).replace("\\", "/"), "/tmp/local/backups")
        self.assertEqual(cfg.known_names(), ["jason", "martha", "nyx"])

    def test_bad_values_are_explained(self):
        for changes, words in [
            ({"owner": ""}, "missing 'owner'"),
            ({"agents": []}, "'agents'"),
            ({"agents": ["Has Space"]}, "not a usable name"),
            ({"agents": ["nyx", "nyx"]}, "twice"),
            ({"lead_agent": "zed"}, "lead_agent"),
            ({"quiet_hours": {"start": "25:99"}}, "not a time"),
            ({"stale_days": -1}, "stale_days"),
            ({"expected_heartbeat_hours": {"zed": 24}}, "not in 'agents'"),
            ({"expected_heartbeat_hours": {"nyx": 0}}, "above 0"),
            ({"agents": ["jason", "nyx"]}, "owner should not"),
        ]:
            with self.subTest(changes=changes):
                with self.assertRaises(config.ConfigError) as ctx:
                    make(**changes)
                self.assertIn(words, str(ctx.exception))

    def test_quiet_hours(self):
        cfg = make()
        self.assertTrue(cfg.in_quiet_hours(QUIET))
        self.assertFalse(cfg.in_quiet_hours(DAYTIME))
        end = cfg.quiet_hours_end(QUIET)
        self.assertEqual((end.hour, end.minute), (13, 0))

    def test_quiet_hours_across_midnight(self):
        cfg = make(quiet_hours={"start": "22:00", "end": "06:00"})
        at = lambda h: datetime(2026, 12, 1, h, 0, tzinfo=cfg.tz()).astimezone(timezone.utc)
        self.assertTrue(cfg.in_quiet_hours(at(23)))
        self.assertTrue(cfg.in_quiet_hours(at(3)))
        self.assertFalse(cfg.in_quiet_hours(at(12)))

    def test_close_permission(self):
        cfg = make(lead_agent="martha")
        self.assertTrue(cfg.can_close("jason"))
        self.assertTrue(cfg.can_close("martha"))
        self.assertFalse(cfg.can_close("nyx"))
        self.assertFalse(make().can_close("martha"))

    def test_example_config_is_valid(self):
        import json
        raw = json.loads((config.REPO_DIR / "switchboard.config.example.json").read_text(encoding="utf-8"))
        cfg = config.from_dict(raw)
        self.assertEqual(cfg.owner, "alex")


if __name__ == "__main__":
    unittest.main()
