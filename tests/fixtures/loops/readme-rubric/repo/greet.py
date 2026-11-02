"""Print a greeting (synthetic fixture for Refine against a rubric)."""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="greet", description="Print a greeting.")
    ap.add_argument("--name", default="world", help="who to greet")
    ap.add_argument("--times", type=int, default=1, help="how many times to greet")
    ap.add_argument("--shout", action="store_true", help="greet in capitals")
    args = ap.parse_args(argv)
    line = f"Hello, {args.name}!"
    for _ in range(args.times):
        print(line.upper() if args.shout else line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
