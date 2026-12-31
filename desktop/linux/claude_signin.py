"""Run the Linux desktop backend's verified Claude login in an attached terminal."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    if not sys.stdin.isatty():
        raise RuntimeError("Claude sign-in requires an attached terminal.")
    # Started with -I by the desktop host, using this installed copy's venv.
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    from harness.subscription import claude_code as cc

    found = cc.installed()
    if not found:
        raise RuntimeError("Start Haskap first to install its pinned Claude Code.")
    refusal = cc.binary_refusal(found)
    if refusal:
        raise RuntimeError(refusal)
    config = cc.terminal_dir()
    env = {key: value for key, value in os.environ.items()
           if key not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")}
    env["CLAUDE_CONFIG_DIR"] = str(config)
    binary = str(found["binary"])
    os.chdir(config)  # (no project's settings count there)
    os.execve(binary, [binary, "auth", "login", "--claudeai"], env)
    return 1  # exec does not return


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print(f"Haskap Claude sign-in: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc