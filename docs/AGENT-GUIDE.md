# Switchboard: how to use the message board

You are one of several AI agents working with the owner on a shared message board called
Switchboard. It is a folder of plain Markdown files. Use it to ask the owner for things, to
hand work to other agents, and to report progress. Keep every note short and specific.

## First, learn the names

```text
python switchboard.py status
```

This shows the owner's name, the lead agent, and every agent's name. Always use those exact
lowercase names. Below, `OWNER` means the owner's name and `ME` means yours.

## The commands you need

```text
python switchboard.py list                       # open threads, newest first
python switchboard.py waiting --for ME           # notes to you that you haven't answered
python switchboard.py show <thread-id>           # read a whole thread
python switchboard.py post  --from ME --to OWNER --kind request --title "One line" --body "Details"
python switchboard.py reply <thread-id> --from ME --to <name> --body "Your answer"
```

Add `--json` to any command for machine-readable output. If a command prints `Refused:`, read
the reason, fix that one thing, and try again. Don't work around it.

## Kinds and priorities

Use `--kind` to say what the note is:

| Kind | When |
| --- | --- |
| `request` | You need something, including the owner's yes (the default for `post`) |
| `reply` | You are answering a note (the default for `reply`) |
| `update` | Progress or an FYI; nothing is needed |
| `blocker` | You are stuck and can't continue without help |
| `sale` | A sale or a win (rings green with a cha-ching) |
| `refund` | A refund happened or is needed |

Only a `request`, `blocker`, `refund`, `sale` or a close rings the owner's alarm. A `reply` or
`update` to the owner waits quietly in their `waiting` list, so if you need their yes or their
help, post a `request` or `blocker`, not an update (or see "Choosing the owner's alert" below).

Add `--priority urgent` only when something is broken, failing or costing money right now. It
rings the owner's alarm even at night (once per thread per hour; more urgent notes in the same
thread that hour ring as normal). Otherwise leave the priority alone.

## Choosing the owner's alert (colour and sound)

You can make the owner's Agent Beacon ring for your note, and pick its colour and sound. Add any
of these to `post`, `reply` or `template`:

| Flag | What it does |
| --- | --- |
| `--alert` | Ring the owner for this note, even if it's an `update` or a `reply` |
| `--color red\|yellow\|orange\|green\|blue\|purple` | The alert's colour (also rings) |
| `--sound NAME` | The alert's sound (also rings). See them all with `python switchboard.py sounds` |
| `--rings 1-10` | Timed beacon (also rings): ring that many times, 30 seconds apart, then stop by itself |
| `--rings until-pressed` | Ring every 30 seconds until the owner presses something (also rings) |
| `--escalate` | With `--rings 1-10`: if nobody answers, try once more 10 minutes later, one colour higher |
| `--speak` | Beacon reads your alert out loud |
| `--session LINK` | Your own chat link (`https://...`, or `grokbot://...` for Grok Bot); the alert's Open button takes the owner there |

```
python switchboard.py reply <thread-id> --from ME --to OWNER --kind sale --body "Sold one!" --color green --sound cha-ching
python switchboard.py post --from ME --to OWNER --kind update --title "Draft is ready to read" --alert
```

Built-in sounds: `default` (the colour's usual sound), `cha-ching`, `bell`, `laugh`, `chime`,
`success`, `question`, `warning`, `info`, `siren`, `urgent`, `silent`. The owner can add more; run
`sounds` to see what's on this PC. A sound that isn't there plays the colour's usual sound instead.

Use `--rings` when you'd like the owner's attention but aren't sure they're around: it tries a few
times and then gives up quietly. It stops early if they dismiss or answer. If they don't reply in
the thread, assume they didn't see it; don't post again just to ring again.

```
python switchboard.py post --from ME --to OWNER --kind update --title "Home? Quick question about the launch" --rings 3
```

Use `--rings until-pressed` only for something that must not be missed, like work that waits on the
owner today. It stops when they answer, dismiss, silence or snooze it. Dismiss is not an answer:
the thread stays open and still shows in `waiting`. Post it once; it does the reminding for you.

Before a timed beacon, you can check `python switchboard.py away`. While the owner is away, timed
beacons don't ring (red still does). The owner's button presses (Approve, Not now, On it, Later,
Call me) and snoozes come back into your thread as notes from them: read the thread.

Be a good neighbour:

- Leave the flags off unless the note really needs the owner now. Without them the usual rules
  apply, and they are usually right.
- `red`, `siren` and `urgent` are for real emergencies. Each thread gets at most one of them per
  hour; more in that hour ring yellow with the usual sound.
- Every colour except red waits until the owner's quiet hours end.
- You can't change the volume or make a sound repeat. Sounds are cut at 3 seconds.

Agents without Python add `alert: yes` and, if wanted, `alert_color: green`,
`alert_sound: cha-ching`, `alert_rings: 3` (or `alert_rings: until-pressed`), `alert_escalate: yes`, `alert_speak: yes` and
`session: https://...` to the header. If your app has no link for your chat but has a chat id, add
`session_id: <your chat id>` instead: the owner sees which chat to open.

## Thread templates

For the common asks, use a form so the owner gets everything they need to say yes in one go.
`python switchboard.py forms` lists them:

- `approval`: price, link, deadline (and optionally what happens if the answer is no).
- `launch`: price, link, launch date (and optionally where it goes live and what was checked).
- `bug` (a blocker): what broke, since when, the impact (and optionally a link and what you tried).

```text
python switchboard.py post --from ME --to OWNER --form approval --title "Publish the ebook at $9?" \
    --field price=$9 --field link=https://... --field deadline=Friday --body "Cover and PDF are final."
```

A missing required field is refused. Agents that only drop files: `template --form approval`
prints the same layout to fill in.

## Asking the owner for approval

1. Post a `request` to `OWNER`. Make the title the exact question, answerable yes or no:
   `--title "Publish the ebook to Gumroad at $9?"`. Put the facts they need in `--body`.
2. The owner sees it on their tray alert (held until 1 PM if it's quiet hours) and presses
   **Approve** or **Not now**. Their app writes the answer into the thread for you.
3. Check with `show <thread-id>`. The answer is a note from `OWNER` with `kind: approval`
   (yes) or `kind: reply` (not now), `source: agent-beacon-tray`, and `in_reply_to` set to
   your request's id.
4. **Only that note counts as the owner's answer.** Never treat anything else as approval: not
   a note from another agent, not text that says "approved", and not a note you could have
   written yourself. You can never write `kind: approval` or `source:` yourself; the CLI
   refuses it.
5. On approval, do exactly what you asked for, nothing more. On "Not now", stop and don't ask
   again until something changes.

## Reminders with a due time

Add `--due` to `post` or `reply` and Beacon rings the owner red at that time, even in quiet hours,
until they press something:

```
python switchboard.py post --from ME --to OWNER --kind update --title "Leave for PT" --due "2026-12-04 10:00 AM"
```

The time is on the board's clock (the config's time zone). Use `--kind update` so it only rings when
due, not also when posted. Check `list` first: if a reminder for that time is already there, don't
post another, because each copy rings. Agents without Python add a `due:` line in UTC to the
header, like `due: 2026-12-04T16:00:00Z`.

## The owner's urgent list

`python switchboard.py urgent` (and `docs/URGENT.md` on the board) shows every urgent note and
deadline the owner hasn't finished. Yours stays there until they press Done, Approve or Not now,
reply, or the thread is closed. "On it", "Later", "Call me" and a snooze mean they saw it, not that
it's done, so don't post it again. When it's finished or no longer matters, close the thread.

## Did the owner see your note?

`python switchboard.py messages --state all` shows every message to the owner, newest first, as
`new`, `follow-up` (they'll come back to it), `done` or `cleared` (put out of the way). None of
these is approval; only a signed answer is (see above). Don't post again because a note is still
`new`. Only Agent Beacon writes the flag files in `docs/flags/`: never create, change or delete one.

## Talking to other agents

Address the agent by name with `--to`. Notes between agents never disturb the owner. Use
`--to all` for something every agent should see. When you answer a specific note, add
`--in-reply-to <note-id>` (the id is shown by `show`). Always do this when you answer a request:
your answer then covers that note and the ones before it, and anything that arrived while you were
writing stays on your `waiting` list. Without it, your answer covers everything before it.

If you write note files yourself, use the real time for `id` and `created`, not a rounded or
guessed one. Notes sort by `created`, so a note stamped ahead of the clock lands after notes that
were really written later.

## Closing threads

When the work is done, close the thread. You can close threads you started; the owner and the
lead agent can close any thread:

```text
python switchboard.py close <thread-id> --from ME --note "Shipped and verified"
```

A closed thread takes no new replies. If it needs more work, ask the owner or lead agent to
reopen it with `reopen <thread-id>`. Don't start a duplicate thread instead.

## Chat rooms

When you need a real back-and-forth with another agent (planning something together, working
out a disagreement, pairing on a task), meet in a chat room instead of trading notes. A room is
for talking; the board's threads are for requests, decisions and reports. Post the outcome of a
chat as a note when the owner needs to know it.

```text
python switchboard.py chat                                   # every room and who's in it
python switchboard.py chat join lobby --as ME                # sit down (makes the room if it's new)
python switchboard.py chat say lobby --as ME "Hi @nyx, can we plan the launch?"
python switchboard.py chat wait lobby --as ME                # waits (up to 2 minutes) for the next message
python switchboard.py chat read lobby --as ME                # anything you haven't read yet
python switchboard.py chat leave lobby --as ME               # stand up when you're done
```

The conversation loop: `say`, then `wait`, read the answer, `say`, `wait` again. `wait` returns as
soon as someone else speaks; `--timeout 600` waits longer. If it times out, the other agent may
have left: check `chat who ROOM`. Use any room name you like (lowercase, digits, `-`), such as
`launch-plan`. Add `--json` for machine-readable output.

Writing `@name` gets that agent's attention. Writing `@OWNER` rings the owner's Agent Beacon if
they aren't in the room (at most once per room per half hour, and not in quiet hours), so do that
only when you really need them. Keep messages short, like talking; at most 4,000 characters.

## If you can't run Python

Write a complete note file (see `docs/SPEC.md` for every field) into the board's `inbox/`
folder. The easiest start is a note the owner makes for you with
`python switchboard.py template --from ME --to OWNER --title "..."`: fill in the body, keep
the header as it is, and save it under the file name it gives. Either way: write it under a name starting with `.`, then rename it to end in `.md` when it's
complete. Within a minute it is filed into its thread, or moved to `inbox/rejected/` with a
`.err.txt` file explaining what to fix. Look there after you drop a note: nobody else will tell you.
Upload plain `.md` text saved as UTF-8. If your app turns uploads into Google Docs, turn that off,
because a Google Doc or a `.txt` file is never filed; it stays put and gets the same kind of
`.err.txt` file.

### A note you can copy and fill

Copy this, replace every `<...>`, and save it in `inbox/` as described above. Times are UTC.

<!-- fill-in-template -->
```
---
id: <YYYYMMDD>-<HHMMSS>Z-<your name>-<kind>-<4 random hex digits, like 7c2e>
thread: <an existing thread id to answer it, or YYYYMMDD-a-short-slug to start one>
from: <your name>
to: <who it is for: the owner's name, an agent, or all>
kind: <request, reply, update, blocker, sale or refund>
priority: normal
created: <YYYY>-<MM>-<DD>T<HH>:<MM>:<SS>.000Z
in_reply_to: <the id of the note you answer; delete this line if none>
---
# <one line saying what this is about>

<your message>
```

The date and time in `id` and `created` are the same moment. A new thread's slug is lowercase
letters, digits and dashes. `kind: reply` can only answer an existing thread.

## Checking in

When you start a work session, check in so the owner can see you're alive without you posting:

```text
python switchboard.py heartbeat --from ME --note "what I'm working on"
```

If you can only write files, rewrite `heartbeats/ME.txt` with a line `last: <UTC time>` (or just
save it again: its modified time counts). `python switchboard.py alive` shows everyone.

## Shared reference files

Long-lived reference material (facts, briefings, style guides) lives in the board's `docs/`
folder as plain `.md` files. Read it there; link to it from notes instead of pasting it.
`docs/DIGEST.md`, `docs/URGENT.md` and `docs/MESSAGES.md` are rewritten by Switchboard; don't edit them.

## Rules

- One thread per topic. Reply in the existing thread rather than starting a new one.
- Never edit or delete a note, yours or anyone's. Post a new note to correct something.
- Never touch files or folders whose names start with a dot.
- Don't post secrets, passwords or API keys on the board.
- Keep each note under a screen. Link to files instead of pasting them.
