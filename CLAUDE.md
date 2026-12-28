# Switchboard: notes for AI coding agents

File-based message board (folders + Markdown) with a CLI, Agent Beacon bridge, audit, tidy, backup.
Python 3.9+ standard library only. Windows 11 first; macOS and Linux should also work.

## Commands

```text
python -m unittest                       # all tests (fast, use throwaway boards)
python -m unittest tests.test_bridge     # one module
python scripts/secret_scan.py            # run before every push
python switchboard.py --help             # every CLI command; each has --help and --json
```

## Layout

- `switchboard.py` entry point -> `switchboard_lib/cli.py` (argparse; one `cmd_*` per command)
- `notes.py` format, checks, HMAC signing. `board.py` paths and thread state. `posting.py` writes notes
- `bridge.py` Beacon rules + inbox filing. `audit.py`, `tidy.py`, `backup.py`, `setup.py`, `status.py`
- `forms.py` thread templates. `heartbeat.py` check-ins. `digest.py` daily digest (docs/DIGEST.md + one ring)
- `urgent.py` the urgent list (`urgent`, docs/URGENT.md; the bridge rewrites it when it changes)
- `flags.py` reads the owner's signed flags (docs/flags/, written only by Beacon). `messages.py` the message
  list, newest first (`messages`, docs/MESSAGES.md; the bridge rewrites it when a note or flag changes)
- `addons.py` add-on loader: drop-in `addons/*.py`, hooks `on_load/on_note/on_ring/on_tick/on_daily`,
  `command_NAME` + `options_NAME`; errors are isolated. `addons/chat.py` chat rooms (board `chat/`).
  `addons/wake.py` starts a cloud agent when a note for it is filed (off until it has a link).
  `addons/examples/` is not loaded. Guide: `docs/ADDONS.md`
- `demo/` a made-up board for trying it; rebuild with `python scripts/make_demo.py` (tests check it)
- `files.py` atomic writes, retries, hidden-file rules. `config.py` config loading and quiet hours
- `docs/SPEC.md` is the source of truth for the note format; `docs/AGENT-GUIDE.md` is for agents
- `scripts/install.ps1` / `uninstall.ps1` per-user scheduled tasks (no admin)

## Config

`switchboard.config.json` next to `switchboard.py` (git-ignored), or `--config`, or
`SWITCHBOARD_CONFIG`. Example: `switchboard.config.example.json`. Local state lives in
`local_dir` (default `%LOCALAPPDATA%\Switchboard`): `bridge_state.json`, `audit_state.json`,
`beacon.key`, `logs/`, `backups/`.

## Conventions

- Never edit or delete board files in place. `files.write_atomic` (temp `.tmp.*` in the same
  folder, then `os.replace`) and `files.move` only. Tidy never deletes; backups prune only their own zips.
- Ignore every dot-prefixed file or folder when reading the board (`files.visible_children`).
- Wrap reads and moves on the board in `files.retry` (Drive locks files briefly).
- Owner answers are recognized ONLY by `source: agent-beacon-tray` + valid HMAC `signature`
  (`notes.is_owner_reply`). Nothing but Agent Beacon may write them; the CLI refuses `kind: approval`.
- Never write docs/flags/ from Switchboard; an invalid flag is ignored, so the message stays visible.
- Thread is closed iff its latest close/reopen note is `close`. Tidy moves only closed threads.
- No hard-coded paths, names or drive letters. Everything personal comes from config.
- Times: note ids in UTC (`YYYYMMDD-HHMMSSZ-...`), `created` in UTC with milliseconds; display in config timezone.
- Tests: `tests/helpers.BoardTestCase` gives a temp board, config, local dir and Beacon inbox.
  Pass `now=` for time; set `bridge.settle_seconds = 0` in bridge tests.

## Gotchas

- `G:` (Drive) and `%TEMP%` are different volumes: a temp file must be in the target folder or `os.replace` fails.
- Drive makes conflict copies named `name (1).md`; they are never read as notes, the audit reports them.
- Windows has no time zone database: install `tzdata` or config falls back to the PC clock.
- Don't read stdin unless `--body-file -`; agent shells may have a stdin that never closes.
- Agent Beacon is a separate repo (jtownzen-42/AgentBeacon). Never push to its main; propose changes on a branch.
