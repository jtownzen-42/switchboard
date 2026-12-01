"""Log files for the jobs that run on their own (bridge, daily audit and backup).

Logs go to <local folder>/logs/switchboard.log, rotating at 1 MB with 5 old files kept,
and also to the screen when there is one.
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from .config import Config

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup(cfg: Config, to_screen: bool = True) -> logging.Logger:
    root = logging.getLogger("switchboard")
    for old in list(root.handlers):  # calling setup again (tests, a new config) starts fresh
        if not isinstance(old, logging.NullHandler):
            root.removeHandler(old)
            old.close()
    root.setLevel(logging.INFO)
    folder = cfg.local_dir / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(folder / "switchboard.log", maxBytes=1_000_000, backupCount=5,
                                      encoding="utf-8")
        handler.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(handler)
    except OSError:
        pass
    if to_screen and sys.stderr is not None:  # pythonw (hidden tasks) has no screen
        screen = logging.StreamHandler(sys.stderr)
        screen.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(screen)
    return root
