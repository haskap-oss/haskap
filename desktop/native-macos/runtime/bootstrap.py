#!/usr/bin/env python3
"""Explicitly install the pinned local Python API runtime for a source checkout; no VM or daemon.

Packaged Haskap apps carry their own pinned Python and need none of this. For a source
checkout it downloads the uv that config/toolchains.yaml pins for this Mac (darwin-arm64 or
darwin-x64), checked against its pinned sha256, and lets that uv make the environment with
its own managed CPython (uv checks the Python it downloads against digests built into it),
never Homebrew's or another system Python. Packages come from requirements.lock with
--require-hashes. This does not call setup.sh (which installs Linux execution tools), install
browser binaries, or start Haskap. The OpenHands SDK is installed from the checkout's pinned
copy, system_upstream/openhands-sdk (fetched at its record's commit and used only when its tree
hash is the record's), built from a copy of it beside the environment so the pinned tree is
never written to.
Native agent execution is still unavailable until the macOS confinement port is complete.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


SDK = Path("system_upstream/openhands-sdk")
SDK_PACKAGES = ("openhands-sdk", "openhands-tools", "openhands-workspace",
                "openhands-agent-server")


def sdk_build(environment: Path) -> Path:
    """Where the SDK's packages are copied to be built (prepare_sdk)."""
    return environment.parent / "openhands-sdk-build"


def commands(uv: str, source: Path, environment: Path, python: str) -> list[list[str]]:
    executable = environment / "bin" / "python"
    build = sdk_build(environment)
    return [
        [uv, "venv", "--python", python, "--python-preference", "only-managed",
         str(environment)],
        [uv, "pip", "sync", "--python", str(executable), "--require-hashes",
         str(source / "requirements.lock")],
        [uv, "pip", "install", "--python", str(executable), "--no-deps",
         "--no-build-isolation",
         *(str(build / name) for name in SDK_PACKAGES),
         "-e", str(source)],
    ]


def prepare_sdk(source: Path, executable: Path, environment: Path, env: dict) -> None:
    """Before the SDK is installed: its pinned copy restored (left alone when unchanged),
    and its packages copied to sdk_build(environment) to be built there."""
    subprocess.run([str(executable), "-I", str(source / "scripts/upstream_restore.py"),
                    "--system", SDK.name], cwd=source, env=env, check=True)
    build = sdk_build(environment)
    shutil.rmtree(build, ignore_errors=True)
    for name in SDK_PACKAGES:
        shutil.copytree(source / SDK / name, build / name)


def _staging(source: Path):
    """desktop/electron/stage_runtime.py, which reads the pins without PyYAML."""
    spec = importlib.util.spec_from_file_location(
        "haskap_stage_runtime", source / "desktop" / "electron" / "stage_runtime.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pinned_uv(source: Path, folder: Path) -> Path:
    """The uv pinned for this Mac, installed under folder after its sha256 matched the pin."""
    staging = _staging(source)
    tag = staging.host_tag()
    pin = staging.read_pin("uv", tag)
    if pin.get("unavailable") or not (pin.get("url") and pin.get("sha256") and pin.get("binary")):
        raise SystemExit(f"config/toolchains.yaml pins no uv for {tag}")
    home = folder / f"uv-{pin['version']}-{tag}"
    binary = home / pin["binary"]
    marker = home / ".haskap-sha256"
    if binary.is_file() and marker.is_file() and marker.read_text().strip() == pin["sha256"]:
        return binary
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        archive = staging.fetch_verified(pin["url"], pin["sha256"], Path(temporary))
        unpacked = Path(temporary) / "unpacked"
        with tarfile.open(archive) as tar:
            tar.extractall(unpacked, filter="data")
        if not (unpacked / pin["binary"]).is_file():
            raise SystemExit(f"{archive.name} does not hold {pin['binary']}")
        (unpacked / ".haskap-sha256").write_text(pin["sha256"] + "\n")
        shutil.rmtree(home, ignore_errors=True)
        unpacked.rename(home)
    return binary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", required=True,
                        help="explicitly allow downloads and environment creation")
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[3])
    parser.add_argument("--environment", type=Path,
                        default=Path.home() / "Library/Application Support/Haskap Native/runtime")
    parser.add_argument("--python", default="3.12", help="uv managed interpreter request")
    args = parser.parse_args(argv)
    source, environment = args.source_root.expanduser().resolve(), args.environment.expanduser().resolve()
    if not (source / "requirements.lock").is_file():
        parser.error("source root must contain Haskap's requirements.lock")
    # uv venv must not erase an unrelated existing environment. Updates of a
    # previously installed native runtime use its existing interpreter.
    marker = environment / ".haskap-native-runtime"
    if environment.exists() and not marker.is_file():
        parser.error("refusing an existing environment without a Haskap Native marker; choose a new folder")
    uv = str(pinned_uv(source, environment.parent / "toolchains"))
    calls = commands(uv, source, environment, args.python)
    if marker.is_file():
        calls = calls[1:]
    env = dict(os.environ)
    env.setdefault("UV_CACHE_DIR", str(environment.parent / "download-cache"))
    env["UV_PYTHON_INSTALL_DIR"] = str(environment.parent / "python")
    for call in calls:
        if "-e" in call:
            prepare_sdk(source, environment / "bin" / "python", environment, env)
        subprocess.run(call, cwd=source, env=env, check=True)
        if "-e" in call:
            shutil.rmtree(sdk_build(environment), ignore_errors=True)
        if call[1] == "venv":
            marker.write_text("Haskap Native local API runtime, protocol 1\n")
    print("Local API runtime installed. Agent execution is not yet supported on macOS.")
    print("Python: " + str(environment / "bin" / "python"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
