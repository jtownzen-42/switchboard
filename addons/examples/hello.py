"""Hello: a tiny example add-on. Copy it up one folder (into addons/) to turn it on.

It shows every kind of hook an add-on can have. Delete the parts you don't need.
"""


# Runs once when Switchboard loads this file.
def on_load(sb):
    sb.log("hello add-on loaded")


# A new command: python switchboard.py hello --name Jason
# The first line of the docstring is what `switchboard.py --help` shows.
def command_hello(sb, args):
    """Say hello and count how many times you have."""
    sb.data["count"] = sb.data.get("count", 0) + 1   # sb.data is kept between runs...
    sb.save()                                        # ...once you call sb.save()
    greeting = sb.settings.get("greeting", "Hello")  # from "addons": {"hello": {"greeting": "Howdy"}}
    print(f"{greeting}, {args.name}! (said {sb.data['count']} times)")


# Optional: the options your command takes (standard Python argparse).
def options_hello(parser):
    parser.add_argument("--name", default="world", help="who to greet")


# The bridge saw a new note on the board. `note` has .sender, .recipients, .kind,
# .thread, .summary (its first line) and .body.
def on_note(sb, note):
    if note.kind == "sale":
        sb.log("a sale from %s: %s", note.sender, note.summary)


# The bridge is about to ring Agent Beacon. Change alert["message"], alert["color"] or
# alert["sound"], or return False to keep it quiet.
def on_ring(sb, alert):
    if "cha-ching" in alert["message"].lower():
        alert["sound"] = "cha-ching"


# Every bridge pass (every 30 seconds). Keep it quick: the bridge waits for it.
def on_tick(sb):
    pass


# Once a day, after the daily digest, tidy and backup.
def on_daily(sb):
    sb.log("hello add-on: another day")
