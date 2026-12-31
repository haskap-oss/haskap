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
import ctypes
import fcntl
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

# The records of one folder of beads are files beside each other: .lock (held by the process that runs
# its `bd init`), .said (its words), .exit (its exit code, until an asker took it), .took (that code
# once taken, for those who asked at the same time) and .ready (beads set aside).


# Has the kernel end the process that calls it with the one that started it (Linux).
def _with_parent() -> None:
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)     # PR_SET_PDEATHSIG


# Runs ``argv`` in a process of its own, away from this one's group, which holds the caller's lock until it
# is done and then leaves its exit code and its words in ``one``'s records. If that process is killed
# so is what it runs: two never write the same beads.
def _start(argv: list[str], one: Path) -> None:
    ended, said = one.with_suffix(".exit"), one.with_suffix(".said")
    one.with_suffix(".took").unlink(missing_ok=True)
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
                                  check=False, preexec_fn=_with_parent).returncode
    finally:
        new = ended.with_suffix(".new")
        new.write_text(str(code), encoding="utf-8")
        new.replace(ended)
        os._exit(0)


# Returns: The exit code of `bd init` (``argv``) for ``beads``, started now or by one before this that
#   was stopped, its words written to stderr; 0 where they were set aside, now put back; 1 when it
#   was killed. ``one``: its records, without their ending.
def init(argv: list[str], beads: Path, one: Path) -> int:
    ready, ended, took, said = (one.with_suffix(x) for x in (".ready", ".exit", ".took", ".said"))
    started = waited = False
    while True:
        with one.with_suffix(".lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:        # One is running, or another asker looks.
                waited = True
                time.sleep(0.1)
                continue
            if ready.is_dir():
                shutil.rmtree(beads, ignore_errors=True)
                shutil.move(ready, beads)
                return 0
            if ended.exists():
                ended.replace(took)
                waited = True
            if waited and took.exists():
                sys.stderr.write(said.read_text(encoding="utf-8", errors="replace"))
                return int(took.read_text(encoding="utf-8"))
            if started:
                sys.stderr.write("bd init was killed before it was done\n")
                return 1
            _start(argv, one)
            started = True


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
        for x in (".exit", ".took", ".said"):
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
