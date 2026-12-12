#!/usr/bin/env python3
# scripts/macos_install_smoke.py
# Purpose: A light check, on a real Mac, that a catalog entry installs natively: one small
#   Mac-pinned release entry (gitleaks by default, about 7 MB) installed with Haskap's own
#   installer (harness.entries.install.install: its pinned source restored and checked, its
#   darwin download checked against its sha256, unpacked, its program checked as one macOS runs:
#   Mach-O for this processor and, on Apple silicon, code-signed), into a temporary data folder
#   that is removed afterwards. Nothing of the entry is run, and nothing outside the temporary
#   folder is written (the checkout's own catalog_upstream/ is copied, never changed). Prints
#   PASS or FAIL with the reason; exits 0 or 1.
# Used by: a person or CI on a Mac: python3 scripts/macos_install_smoke.py [entry-id]
#   (--any-platform runs it on Linux too, against the entry's Linux pin, to check the script).

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _checkout_copy(entry_id: str, at: Path) -> Path:
    """A minimal checkout holding only ``entry_id``'s adapter and upstream record (and its
    source when this checkout has it), so a restore writes into ``at``, never the checkout."""
    import yaml

    from harness.entries import registry

    entry = registry.get(entry_id)
    if entry is None:
        raise SystemExit(f"FAIL: no catalog entry named {entry_id!r}")
    (at / "adapters").mkdir(parents=True)
    (at / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": [entry_id]}), encoding="utf-8")
    shutil.copytree(entry.adapter_dir, at / "adapters" / entry.adapter_dir.name, symlinks=True)
    if entry.source_dir is not None:
        shutil.copytree(entry.source_dir, at / "catalog_upstream" / entry.source_dir.name,
                        symlinks=True)
    return at


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("entry", nargs="?", default="gitleaks")
    ap.add_argument("--any-platform", action="store_true",
                    help="run off a Mac too (checks the script, not macOS)")
    args = ap.parse_args()
    if sys.platform != "darwin" and not args.any_platform:
        print("FAIL: this smoke check is for macOS (use --any-platform to run it here)")
        return 1
    sys.path.insert(0, str(ROOT))
    # A short folder (/tmp, not /var/folders/...) so nothing in it nears a socket's limit.
    tmp = Path(tempfile.mkdtemp(prefix="haskap-smoke-", dir="/tmp")).resolve()
    os.environ["HASKAP_TOOLCHAINS"] = str(tmp / "toolchains")
    started = time.monotonic()
    try:
        from harness.entries import install, registry

        co = _checkout_copy(args.entry, tmp / "checkout")
        entry = registry.entries(co)[args.entry]
        key = install.platform_key()
        m = entry.manifest.install
        if m.method != "release" or key not in m.release:
            print(f"FAIL: {args.entry} has no {key} release pin to install")
            return 1
        print(f"installing {entry.manifest.name} {entry.manifest.upstream.tag} for {key} "
              f"into {tmp} ...", flush=True)
        line = install.install(entry)
        dest = install.installed(entry)
        if dest is None:
            print(f"FAIL: the installer said {line!r}, but the entry is not installed")
            return 1
        prog = install.program(entry, dest)
        if not prog.is_file() or not os.access(prog, os.X_OK):
            print(f"FAIL: {prog} is not an executable file")
            return 1
        if sys.platform == "darwin":
            procs = install.mach_o_processors(prog.read_bytes()[:4096])
            if procs is None or key.split("-", 1)[1] not in procs:
                print(f"FAIL: {prog.name} is not a Mach-O program for {key} ({procs})")
                return 1
            why = install._codesign_problem(prog)
            if why:
                print(f"FAIL: {prog.name} does not pass codesign --verify: {why}")
                return 1
        print(line)
        print(f"PASS: {entry.manifest.name} installed natively in "
              f"{time.monotonic() - started:.0f}s ({prog.relative_to(dest)}, not run)")
        return 0
    except Exception as exc:  # noqa: BLE001 - every failure is reported as FAIL
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
