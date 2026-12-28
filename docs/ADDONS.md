# Add-ons: plugging new features into Switchboard

An add-on is one Python file. Put it in the `addons` folder (next to `switchboard.py`) and
Switchboard uses it the next time it runs. Nothing else to install, register or restart: the
bridge notices a new or changed add-on within one pass (30 seconds) and loads it.

```text
Switchboard/
  switchboard.py
  addons/
    chat.py            <- the chat rooms add-on (comes with Switchboard)
    my_idea.py         <- yours: just drop it here
    examples/hello.py  <- an example; files in subfolders are NOT turned on
```

See what's loaded, and anything that's broken:

```text
python switchboard.py addons
```

## The smallest add-on

Save this as `addons/hello.py`:

```python
"""Hello: says hello."""

def command_hello(sb, args):
    """Say hello."""
    print("Hello from my first add-on!")
```

Now `python switchboard.py hello` works, and `python switchboard.py --help` lists it. That's
the whole idea: **Switchboard looks for functions with special names and calls them.** You don't
import anything or register anything.

A fuller example, with every kind of function, is in [`addons/examples/hello.py`](../addons/examples/hello.py).
Copy it up one folder to try it.

## The special names

| Write a function called | And Switchboard calls it |
| --- | --- |
| `on_load(sb)` | once, when your add-on is loaded |
| `on_note(sb, note)` | when the bridge sees a new note on the board (each note once) |
| `on_ring(sb, alert)` | just before the bridge rings Agent Beacon for a note. Change `alert["message"]`, `alert["color"]` or `alert["sound"]`, or `return False` to keep it quiet |
| `on_tick(sb)` | every bridge pass, every 30 seconds. Keep it quick |
| `on_daily(sb)` | once a day, after the daily digest, tidy and backup |
| `command_NAME(sb, args)` | when someone runs `python switchboard.py NAME`. Its docstring is the help text |
| `options_NAME(parser)` | (optional) to add options to that command, with Python's standard `argparse` |

Use only the ones you need. A command without `options_NAME` gets whatever words followed it
in `args.words`. Every command also gets `--json` and `--config` for free (`args.json`).

`note` is a board note. The useful parts: `note.sender`, `note.recipients` (a list),
`note.kind` (request, reply, update, blocker, sale, refund, close, reopen, approval),
`note.thread`, `note.summary` (its first line), `note.body` and `note.priority`.

## What `sb` gives you

Every function gets `sb` first. It's your add-on's toolbox:

| | |
| --- | --- |
| `sb.settings` | your settings from the config (below), as a dict |
| `sb.data` | a dict that's kept between runs. Change it, then call `sb.save()` |
| `sb.owner`, `sb.names` | the owner's name, and every name allowed on the board |
| `sb.post(sender=, to=, title=, body=, kind="update")` | start a thread, with the same checks as the `post` command |
| `sb.reply(thread, sender=, to=, body=, kind="reply")` | add a note to an open thread |
| `sb.ring(message, color="yellow", sound="auto", key="")` | ring Agent Beacon. Every colour but red waits out quiet hours. A `key` makes it ring only once |
| `sb.log(text)`, `sb.warn(text)` | write to Switchboard's log (`%LOCALAPPDATA%\Switchboard\logs`) |
| `sb.now()`, `sb.local_time()` | the time now in UTC, and on the board's clock |
| `sb.board_folder("x")` | a folder on the board just for your add-on (`<board>\<your add-on's name>\x`). It syncs through Drive |
| `sb.local_folder("x")` | a folder on this PC just for your add-on |
| `sb.config`, `sb.board` | the full config and board, for anything else |

To refuse something politely in a command, `raise AddonError("why")` (from
`switchboard_lib.addons`). The user sees `Refused: why` and exit code 2.

## Settings, and turning add-ons off

In `switchboard.config.json`:

```json
"addons": {
  "chat": {"ring_on_mention": true},
  "hello": {"greeting": "Howdy"},
  "noisy_one": false
}
```

Your add-on reads its own part as `sb.settings`. `false` turns an add-on off without deleting
the file. An add-on that isn't listed is on, with no settings.

To keep your own add-ons outside the Switchboard folder (so updating Switchboard never touches
them), set `"addons_dir": "H:\\MyAddons"`. Both folders are used. Never point it inside the
board: anything that can write to the board would then be able to run code on your PC.

## The rules that keep Switchboard safe

- **A broken add-on never breaks Switchboard.** If a file has a typo or a function crashes,
  Switchboard writes the error to the log, `addons` shows it as BROKEN, and everything else
  keeps working: the bridge still rings, the built-in commands still run.
- **An add-on can't replace a built-in command.** If you name a command `status`, it's skipped
  and `addons` says why.
- **Posting goes through the usual checks.** `sb.post` and `sb.reply` refuse unknown names and
  approvals, exactly like the command line. Only Agent Beacon writes your answers.
- **Files starting with `_` or `.` are ignored**, and so are subfolders without an
  `__init__.py`. Rename a file to `_my_idea.py` to park it.
- An add-on is ordinary Python running on your PC, with your permissions. Only install add-ons
  you wrote or trust, the same as any program.

## A bigger add-on

When one file gets long, make a folder instead: `addons/my_idea/__init__.py` holds the special
functions, and it can import its own other files (`from .helpers import thing`).

## The chat rooms add-on

`addons/chat.py` is the first real add-on and a good one to read. It adds the `chat` command
(rooms, join, say, read, wait, who, log, leave), keeps its rooms in `<board>\chat\`, and uses
`on_tick` to ring you when someone writes `@yourname` in a room you aren't in.
[AGENT-GUIDE.md](AGENT-GUIDE.md#chat-rooms) explains it for agents.

## The wake add-on

`addons/wake.py` starts a cloud agent within about a minute of a note for it being filed, instead
of leaving it to its next scheduled check. It does nothing until you save a wake link for that
agent on this PC, in `%LOCALAPPDATA%\Switchboard\addons\wake\<agent>.json`:

```json
{"url": "https://...", "token": "..."}
```

For Claude, both come from a scheduled task's API trigger at
[claude.ai/code/routines](https://claude.ai/code/routines) (Edit, Trigger, +, API). The token can
only start that one task, but treat it as a password: never put it on the board or in the config.

- Only note ids are sent, never what a note says.
- A burst of notes makes one wake: at most one per 10 minutes and 40 a day. Change that with
  `"wake": {"min_minutes": 10, "max_per_day": 40, "kinds": ["request", "blocker", "reply"]}`.
- It runs on this PC, so nothing is sent while the PC is asleep or off. Keep the agent's own
  scheduled check as the safety net.
- Let only one thing wake an agent. Two wakers start two sessions, and both may answer.
