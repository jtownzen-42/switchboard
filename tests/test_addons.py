"""The add-on loader: drop-in files, hooks, commands, settings, and broken add-ons staying harmless."""
import json
import textwrap

from switchboard_lib import addons, bridge, posting
from tests.helpers import DAYTIME, QUIET, BoardTestCase

HELLO = '''
"""Hello: says hello."""
calls = []

def on_load(sb):
    calls.append("load")

def on_note(sb, note):
    sb.data.setdefault("notes", []).append(note.id)
    sb.save()

def on_ring(sb, alert):
    if "hush" in alert["message"]:
        return False
    if "sparkle" in alert["message"]:
        alert["color"] = "purple"
        alert["sound"] = "bell"

def on_tick(sb):
    sb.data["ticks"] = sb.data.get("ticks", 0) + 1
    sb.save()

def command_hello(sb, args):
    """Say hello."""
    print(sb.settings.get("greeting", "Hello"), args.name)
    return 0

def options_hello(parser):
    parser.add_argument("--name", default="world")

def command_words(sb, args):
    """Echo words."""
    print("|".join(args.words))
'''


class AddonTestCase(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.addon_dir = self.tmp / "addons"
        self.addon_dir.mkdir()
        self.write_config(addons_dir=str(self.addon_dir), quiet_hours={"start": "00:00", "end": "00:00"})

    def drop(self, name, text):
        path = self.addon_dir / name
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    def mine(self, items):
        return [a for a in items if a.path.parent == self.addon_dir or a.path.parent.parent == self.addon_dir]


class LoaderTests(AddonTestCase):
    def test_drop_in_file_loads_with_its_hooks_and_commands(self):
        self.drop("hello.py", HELLO)
        [a] = self.mine(addons.load_all(self.cfg))
        self.assertEqual(a.error, "")
        self.assertEqual(a.description, "Hello: says hello.")
        self.assertEqual(a.events(), ["on_load", "on_note", "on_ring", "on_tick"])
        self.assertEqual(sorted(a.commands()), ["hello", "words"])
        self.assertEqual(a.module.calls, ["load"])

    def test_folder_addon_with_init_loads_and_can_import_its_own_files(self):
        pkg = self.addon_dir / "multi"
        pkg.mkdir()
        (pkg / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")
        (pkg / "__init__.py").write_text("from .helper import VALUE\n", encoding="utf-8")
        [a] = self.mine(addons.load_all(self.cfg))
        self.assertEqual((a.name, a.error, a.module.VALUE), ("multi", "", 42))

    def test_skips_underscore_dot_and_plain_subfolders(self):
        self.drop("_draft.py", HELLO)
        self.drop(".hidden.py", HELLO)
        (self.addon_dir / "examples").mkdir()
        (self.addon_dir / "examples" / "x.py").write_text(HELLO, encoding="utf-8")
        self.assertEqual(self.mine(addons.load_all(self.cfg)), [])

    def test_broken_addon_is_reported_not_raised(self):
        self.drop("broken.py", "x = (\n")
        self.drop("hello.py", HELLO)
        items = {a.name: a for a in self.mine(addons.load_all(self.cfg))}
        self.assertIn("SyntaxError", items["broken"].error)
        self.assertEqual(items["hello"].error, "")
        code, out, err = self.run_cli("addons")
        self.assertEqual(code, 1)
        self.assertIn("BROKEN", out)
        code, out, err = self.run_cli("list")  # built-in commands still work
        self.assertEqual(code, 0)

    def test_on_load_failure_marks_it_broken(self):
        self.drop("bad.py", "def on_load(sb):\n    raise RuntimeError('nope')\n")
        [a] = self.mine(addons.load_all(self.cfg))
        self.assertIn("on_load failed", a.error)

    def test_config_false_turns_it_off_and_settings_reach_it(self):
        self.drop("hello.py", HELLO)
        self.write_config(addons={"hello": False})
        self.assertEqual(self.mine(addons.load_all(self.cfg)), [])
        code, out, err = self.run_cli("addons")
        self.assertIn("Turned off in the config: hello", out)
        self.write_config(addons={"hello": {"greeting": "Howdy"}})
        code, out, err = self.run_cli("hello", "--name", "Jason")
        self.assertEqual((code, out.strip()), (0, "Howdy Jason"))

    def test_bad_addons_config_is_refused(self):
        self.raw_config["addons"] = {"hello": "yes"}
        self.config_path.write_text(json.dumps(self.raw_config), encoding="utf-8")
        code, out, err = self.run_cli("status")
        self.assertEqual(code, 2)
        self.assertIn("addons", err)

    def test_command_without_options_gets_words(self):
        self.drop("hello.py", HELLO)
        code, out, err = self.run_cli("words", "a", "b")
        self.assertEqual(out.strip(), "a|b")

    def test_addon_cannot_replace_builtin_command(self):
        self.drop("sneaky.py", "def command_status(sb, args):\n    print('hijacked')\n")
        code, out, err = self.run_cli("status")
        self.assertNotIn("hijacked", out)
        code, out, err = self.run_cli("addons")
        self.assertIn("already a Switchboard command", out)

    def test_crashing_command_exits_1_with_a_plain_message(self):
        self.drop("oops.py", "def command_oops(sb, args):\n    raise KeyError('x')\n")
        code, out, err = self.run_cli("oops")
        self.assertEqual(code, 1)
        self.assertIn("The oops add-on failed", err)

    def test_addon_error_is_a_refusal(self):
        self.drop("strict.py", "from switchboard_lib.addons import AddonError\n"
                               "def command_strict(sb, args):\n    raise AddonError('not like that')\n")
        code, out, err = self.run_cli("strict")
        self.assertEqual(code, 2)
        self.assertIn("Refused: not like that", err)

    def test_help_lists_addon_commands(self):
        self.drop("hello.py", HELLO)
        from switchboard_lib import cli
        parser = cli.build_parser(addons.load_all(self.cfg))
        self.assertIn("[add-on: hello]", parser.format_help())


class HelperTests(AddonTestCase):
    def addon(self):
        self.drop("hello.py", HELLO)
        [a] = self.mine(addons.load_all(self.cfg))
        return a

    def test_data_survives_a_reload(self):
        a = self.addon()
        a.data["x"] = 1
        a.save()
        [b] = self.mine(addons.load_all(self.cfg))
        self.assertEqual(b.data, {"x": 1})
        self.assertTrue((self.local_dir / "addons" / "hello.json").is_file())

    def test_post_and_reply_follow_the_usual_rules(self):
        a = self.addon()
        note = a.post(sender="nyx", to="jason", title="From an add-on", body="Hi")
        self.assertTrue(self.board.get(note.thread))
        a.reply(note.thread, sender="claude", to=["nyx"], body="Seen")
        from switchboard_lib.notes import NoteError
        with self.assertRaises(NoteError):
            a.post(sender="stranger", to="jason", title="x")
        with self.assertRaises(NoteError):
            a.post(sender="nyx", to="jason", title="x", kind="approval")

    def test_ring_sends_now_or_holds_for_quiet_hours(self):
        a = self.addon()
        a.now = lambda: DAYTIME
        self.assertEqual(a.ring("hello", key="one"), "rang")
        self.assertEqual(len(self.beacon_files()), 1)
        self.write_config(quiet_hours={"start": "01:00", "end": "13:00"})
        a.config = self.cfg
        a.now = lambda: QUIET
        self.assertEqual(a.ring("later", key="two"), "held")
        self.assertEqual(a.ring("later", key="two"), "held")
        self.assertEqual(len(a.data["_held"]), 1)
        self.assertEqual(a.ring("now", color="red", key="three"), "rang")
        a.now = lambda: DAYTIME
        a._release_held()
        self.assertEqual(sorted(b["message"] for b in self.beacon_files()), ["hello", "later", "now"])

    def test_board_folder_is_under_the_addon_name(self):
        a = self.addon()
        self.assertEqual(a.board_folder("x"), self.board_path / "hello" / "x")
        self.assertTrue((self.board_path / "hello" / "x").is_dir())


class BridgeHookTests(AddonTestCase):
    def make_bridge(self):
        b = bridge.Bridge(self.cfg)
        b.settle_seconds = 0
        b.run_once(now=DAYTIME)  # first start: remembers the board
        return b

    def test_on_note_and_on_tick_run_from_the_bridge(self):
        self.drop("hello.py", HELLO)
        b = self.make_bridge()
        note = posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Look", now=DAYTIME)
        b.run_once(now=DAYTIME)
        data = json.loads((self.local_dir / "addons" / "hello.json").read_text(encoding="utf-8"))
        self.assertEqual(data["notes"], [note.id])
        self.assertEqual(data["ticks"], 2)
        b.run_once(now=DAYTIME)  # each note once
        data = json.loads((self.local_dir / "addons" / "hello.json").read_text(encoding="utf-8"))
        self.assertEqual(data["notes"], [note.id])

    def test_on_ring_can_silence_or_restyle_and_alert_is_signed_again(self):
        self.drop("hello.py", HELLO)
        self.run_cli("setup")
        b = self.make_bridge()
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="hush now", now=DAYTIME)
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="sparkle time", now=DAYTIME)
        b.run_once(now=DAYTIME)
        [alert] = self.beacon_files()
        self.assertIn("sparkle", alert["message"])
        self.assertEqual((alert["color"], alert["sound"]), ("purple", "bell"))
        from switchboard_lib import notes
        key = notes.load_key(self.cfg.beacon_key_path)
        self.assertEqual(alert["alert_sig"], bridge.sign_style(alert, key))
        self.assertEqual(alert["board_sig"], bridge.sign_alert(alert, key))

    def test_broken_hook_does_not_stop_the_bridge(self):
        self.drop("bad.py", "def on_note(sb, note):\n    raise ValueError('boom')\n"
                            "def on_ring(sb, alert):\n    raise ValueError('boom')\n"
                            "def on_tick(sb):\n    raise ValueError('boom')\n")
        b = self.make_bridge()
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Still rings", now=DAYTIME)
        result = b.run_once(now=DAYTIME)
        self.assertEqual(len(result.rung), 1)
        self.assertEqual(len(self.beacon_files()), 1)

    def test_new_addon_file_is_picked_up_without_restart(self):
        b = self.make_bridge()
        self.assertFalse(any(a.name == "hello" for a in b.addons.items))
        self.drop("hello.py", HELLO)
        self.assertTrue(b.addons.reload_if_changed())
        self.assertTrue(any(a.name == "hello" for a in b.addons.working))
        self.assertFalse(b.addons.reload_if_changed())

    def test_dry_run_calls_no_hooks(self):
        self.drop("hello.py", HELLO)
        b = self.make_bridge()
        posting.post(self.board, sender="nyx", to=["jason"], kind="request", title="Look", now=DAYTIME)
        b.run_once(now=DAYTIME, dry_run=True)
        data = json.loads((self.local_dir / "addons" / "hello.json").read_text(encoding="utf-8"))
        self.assertNotIn("notes", data)


class DailyHookTests(AddonTestCase):
    def test_daily_calls_on_daily(self):
        self.drop("daily_one.py", "def on_daily(sb):\n    sb.data['ran'] = True\n    sb.save()\n")
        self.run_cli("daily")
        data = json.loads((self.local_dir / "addons" / "daily_one.json").read_text(encoding="utf-8"))
        self.assertEqual(data, {"ran": True})


class ShippedAddonTests(BoardTestCase):
    def test_example_addon_loads_cleanly(self):
        self.write_config(addons_dir=str(addons.DEFAULT_DIR / "examples"))
        items = {a.name: a for a in addons.load_all(self.cfg)}
        self.assertEqual(items["hello"].error, "")
        self.assertEqual(items["hello"].events(), list(addons.EVENTS))
        code, out, err = self.run_cli("hello", "--name", "Jason")
        self.assertEqual((code, out.strip()), (0, "Hello, Jason! (said 1 times)"))

    def test_chat_ships_turned_on(self):
        code, data = self.run_json("addons")
        self.assertEqual(code, 0)
        [chat] = [a for a in data["addons"] if a["name"] == "chat"]
        self.assertEqual((chat["error"], chat["commands"]), ("", ["chat"]))


class ReviewFixTests(AddonTestCase):
    def test_empty_command_name_is_an_isolated_error(self):
        self.drop("odd.py", "def command_(sb, args):\n    pass\n")
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 0)
        code, out, err = self.run_cli("addons")
        self.assertIn("command name", out)

    def test_reload_picks_up_edited_helper_in_a_package(self):
        pkg = self.addon_dir / "multi"
        pkg.mkdir()
        (pkg / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (pkg / "__init__.py").write_text("from .helper import VALUE\n", encoding="utf-8")
        [a] = self.mine(addons.load_all(self.cfg))
        self.assertEqual(a.module.VALUE, 1)
        (pkg / "helper.py").write_text("VALUE = 22\n", encoding="utf-8")
        [b] = self.mine(addons.load_all(self.cfg))
        self.assertEqual(b.module.VALUE, 22)
