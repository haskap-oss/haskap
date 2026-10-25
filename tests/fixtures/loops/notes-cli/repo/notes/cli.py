"""A small note-taking command line. Notes are kept in the file named by
$NOTES_FILE (default: notes.jsonl), one JSON object per line."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def store() -> Path:
    return Path(os.environ.get("NOTES_FILE") or "notes.jsonl")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="notes")
    parser.add_subparsers(dest="command")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
