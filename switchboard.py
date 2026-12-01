#!/usr/bin/env python3
"""Switchboard command line. Run `python switchboard.py --help` to see every command."""
import sys

from switchboard_lib.cli import main

if __name__ == "__main__":
    sys.exit(main())
