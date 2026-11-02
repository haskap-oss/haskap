#!/usr/bin/env python3
"""Explicitly install the pinned local Python API runtime; no VM or system daemon.

Requires an installed `uv` command. This does not call setup.sh (which installs
Linux execution tools), install browser binaries, or start Haskap. Native agent
execution is still unavailable until the macOS confinement port is complete.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess


def commands(uv: str, source: Path, environment: Path, python: str) -> list[list[str]]:
    executable = environment / "bin" / "python"
    return [
        [uv, "venv", "--python", python, str(environment)],
        [uv, "pip", "sync", "--python", str(executable), "--require-hashes",
         str(source / "requirements.lock")],
        [uv, "pip", "install", "--python", str(executable), "--no-deps",
         "--no-build-isolation",
         "-e", str(source / "vendor/openhands-sdk/openhands-sdk"),
         "-e", str(source / "vendor/openhands-sdk/openhands-tools"),
         "-e", str(source / "vendor/openhands-sdk/openhands-workspace"),
         "-e", str(source / "vendor/openhands-sdk/openhands-agent-server"),
         "-e", str(source)],
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", required=True,
                        help="explicitly allow downloads and environment creation")
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[3])
    parser.add_argument("--environment", type=Path,
                        default=Path.home() / "Library/Application Support/Haskap Native/runtime")
    parser.add_argument("--python", default="3.12", help="uv interpreter name or absolute executable")
    args = parser.parse_args(argv)
    source, environment = args.source_root.expanduser().resolve(), args.environment.expanduser().resolve()
    if not (source / "requirements.lock").is_file():
        parser.error("source root must contain Haskap's requirements.lock")
    uv = shutil.which("uv")
    if not uv:
        parser.error("Install uv first (brew install uv), then run this command again.")
    # uv venv must not erase an unrelated existing environment. Updates of a
    # previously installed native runtime use its existing interpreter.
    marker = environment / ".haskap-native-runtime"
    if environment.exists() and not marker.is_file():
        parser.error("refusing an existing environment without a Haskap Native marker; choose a new folder")
    calls = commands(uv, source, environment, args.python)
    if marker.is_file():
        calls = calls[1:]
    env = dict(os.environ)
    env.setdefault("UV_CACHE_DIR", str(environment.parent / "download-cache"))
    for call in calls:
        subprocess.run(call, cwd=source, env=env, check=True)
        if call[1] == "venv":
            marker.write_text("Haskap Native local API runtime, protocol 1\n")
    print("Local API runtime installed. Agent execution is not yet supported on macOS.")
    print("Python: " + str(environment / "bin" / "python"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
