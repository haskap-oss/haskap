# adapters/gascity_adapter/shim/haskap_bd_init.py
#
# Purpose: Runs inside a Gas City run's jail as beads' program (BD_BIN) while Haskap makes the city
#   and adds its rig. Gas City stops `bd init` after two minutes, too few for beads to build its
#   database on a slow or busy computer, and beads can neither go on with nor use one half built (its
#   prefix is missing, writes are refused). Here `bd init` runs on by itself when what asked for it
#   is stopped, and the next one asked for the same beads waits for it and gives its result, or puts
#   back the beads that were built and set aside ("set-aside": a rig's, which Gas City makes only
#   where none are). "forget" ends with none of that kept: for beads that are about to be deleted.
#   Every other command is beads' own.
# Used by: haskap_gascity_collaborate.py (makes_beads, add_rig), as
#   haskap_bd_init.py <bd> <folder for its records> <bd's arguments>... or "set-aside" or "forget",
#   with the beads' folder in BEADS_DIR.
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


# Runs ``argv`` in a process of its own, away from this one's group, which holds ``lock`` until it
# is done and then leaves its exit code in ``ended`` and its words in ``said``.
def _start(argv: list[str], lock: int, ended: Path, said: Path) -> None:
    if os.fork():
        return
    code = 1
    try:
        os.setsid()
        nothing = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(nothing, fd)
        with said.open("wb") as out:
            code = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                  check=False).returncode
    finally:
        new = ended.with_suffix(".new")
        new.write_text(str(code), encoding="utf-8")
        new.replace(ended)
        os._exit(0)


# Returns: The exit code of `bd init` (``argv``) for ``beads``, started now or by one before this that
#   was stopped, its words written to stderr; 0 where they were set aside, now put back; 1 when it
#   was killed. ``one``: its records, without their ending.
def init(argv: list[str], beads: Path, one: Path) -> int:
    ready, ended, said = (one.with_suffix(x) for x in (".ready", ".exit", ".said"))
    if ready.is_dir():
        shutil.rmtree(beads, ignore_errors=True)
        shutil.move(ready, beads)
        return 0
    started = False
    while not ended.exists():
        lock = os.open(one.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not ended.exists():     # None is running.
                if started:
                    sys.stderr.write("bd init was killed before it was done\n")
                    return 1
                _start(argv, lock, ended, said)
                started = True
        except BlockingIOError:
            time.sleep(0.1)            # One is.
        finally:
            os.close(lock)
    code = int(ended.read_text(encoding="utf-8"))
    sys.stderr.write(said.read_text(encoding="utf-8", errors="replace"))
    ended.unlink()
    return code


# Waits for the `bd init` of ``beads`` that was stopped, and sets what it built aside for the next.
# Returns: Its exit code; 1 when there was none.
def set_aside(beads: Path, one: Path) -> int:
    ended = one.with_suffix(".exit")
    with one.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code = int(ended.read_text(encoding="utf-8")) if ended.exists() else 1
        ended.unlink(missing_ok=True)
        if code == 0:
            shutil.move(beads, one.with_suffix(".ready"))
    return code


# Waits for the `bd init` of beads that are to be deleted, and keeps nothing of it.
def forget(one: Path) -> int:
    with one.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        shutil.rmtree(one.with_suffix(".ready"), ignore_errors=True)
        for x in (".exit", ".said"):
            one.with_suffix(x).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    bd, records, args = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    if args[:1] not in (["init"], ["set-aside"], ["forget"]):
        os.execv(bd, [bd, *args])
    folder = Path(os.path.realpath(os.environ.get("BEADS_DIR") or ".beads"))
    mine = records / hashlib.sha256(str(folder).encode()).hexdigest()[:16]
    sys.exit(init([bd, *args], folder, mine) if args[0] == "init"
             else set_aside(folder, mine) if args[0] == "set-aside" else forget(mine))
