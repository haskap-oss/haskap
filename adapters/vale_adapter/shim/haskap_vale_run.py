# adapters/vale_adapter/shim/haskap_vale_run.py
# Purpose: Standalone in-jail program (standard library only, run with the system Python and
#   -I) that runs Vale's commands for one run, in its working folder, in order:
#   * with --sync, `vale sync` first (its own command: the packages the project's .vale.ini
#     names under Packages, fetched from their publishers through the jail's one way out into
#     its StylesPath in the run's copy of the project), its progress on stderr; a failed sync
#     ends the run with its status;
#   * then the command after "--" (its lint or `fix --apply`), its stdout
#     written whole to OUT (its JSON);
#   * with --back WORKSPACE, every file of the copy its command changed (not its StylesPath,
#     where sync installed the packages) written back to the same path in WORKSPACE: the
#     change of `vale fix --apply` made in a copy, the working copy's own.
#   Its status is the command's.
# Used by: adapters/vale_adapter/runner.py.
#
#   python3 -I haskap_vale_run.py --out OUT [--sync] [--styles DIR] [--back WORKSPACE]
#       -- VALE ARGS...

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys


# Returns: {path relative to ``root``: sha256} of every regular file under ``root`` (no
#   links, nothing under ``skip``).
def _hashes(root: str, skip: str) -> dict[str, str]:
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not os.path.islink(os.path.join(d, x))
                   and os.path.join(d, x) != skip]
        for f in files:
            p = os.path.join(d, f)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: haskap_vale_run.py --out OUT [--sync] [--styles DIR] [--back WS] -- "
              "VALE ARGS...", file=sys.stderr)
        return 2
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    out = back = styles = ""
    sync = False
    i = 0
    while i < len(opts):
        if opts[i] in ("--out", "--back", "--styles") and i + 1 < len(opts):
            value = opts[i + 1]
            if opts[i] == "--out":
                out = value
            elif opts[i] == "--back":
                back = value
            else:
                styles = os.path.abspath(value)
            i += 2
        elif opts[i] == "--sync":
            sync, i = True, i + 1
        else:
            print(f"haskap_vale_run.py: unknown option {opts[i]!r}", file=sys.stderr)
            return 2
    if not out or not command:
        print("haskap_vale_run.py: --out and a command are needed", file=sys.stderr)
        return 2
    if sync:
        # Its own sync, by the project's configuration (the folder's .vale.ini), each package
        # a line of its own.
        print("Haskap: Vale syncs the packages your configuration names", flush=True)
        done = subprocess.run([command[0], "--no-global", "--plain-progress", "sync"],
                              stdout=sys.stderr, check=False)
        if done.returncode != 0:
            print(f"vale sync exited with status {done.returncode}", file=sys.stderr)
            return done.returncode
    print("Haskap: Vale reads your text files", flush=True)
    before = _hashes(".", styles) if back else {}
    with open(out, "wb") as fh:
        status = subprocess.run(command, stdout=fh, check=False).returncode
    if status == 0:
        print("Haskap: Vale applied its styles", flush=True)
        if not back:
            print("Haskap: Vale wrote its findings", flush=True)
    if back:
        after = _hashes(".", styles)
        for rel, digest in sorted(after.items()):
            if before.get(rel) not in (None, digest):
                dest = os.path.join(back, rel)
                if os.path.islink(dest) or not os.path.isfile(dest):
                    continue
                shutil.copyfile(rel, dest)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
