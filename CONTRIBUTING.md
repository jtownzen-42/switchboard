# Contributing to Switchboard

Thanks for helping. Switchboard aims to be small, boring, reliable and pleasant to read.

## Ground rules

- **Standard library only.** No third-party packages at run time. (Windows users may add the
  free `tzdata` package for time zone names; the code must still work without it.)
- **Python 3.9+, Windows first.** Everything must work on Windows 11. Keep paths in `pathlib`,
  never hard-code a drive letter, name or folder.
- **Never edit a board file in place.** Write new files with `files.write_atomic`, move with
  `files.move`, and skip names starting with a dot.
- **Plain words.** Error messages say what went wrong and how to fix it, in one sentence.
  Help text and docs are written for someone who isn't a developer.
- **One module per job** (`notes`, `board`, `posting`, `bridge`, `audit`, `tidy`, `backup`).
  If a change needs a new idea, it probably needs its own small module.

## Before you open a pull request

```text
python -m unittest            # all tests pass
python scripts/secret_scan.py # no keys, tokens or personal config
```

Add a test for every behaviour you change. Tests build a throwaway board with
`tests/helpers.BoardTestCase`, so they never touch a real board.

If you change the note format, update `docs/SPEC.md` and `docs/AGENT-GUIDE.md` in the same
pull request, and keep old notes readable.

## Reporting bugs

Open an issue with what you ran, what you expected, and what happened. Include the output of
`python switchboard.py status` and the relevant lines of
`%LOCALAPPDATA%\Switchboard\logs\switchboard.log`. Leave out anything private from your notes.
