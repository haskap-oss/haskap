# harness/runtime/run_keeper.py
# Purpose: Keeps a detached run's whole process tree under one process: the run's session leader and child
#   subreaper, which ends what the run leaves behind and writes down the tree's members as they change.
# Used by: launched by path, never imported: harness.runtime.run_control.keeper_argv names it
#   (Path(__file__).with_name("run_keeper.py")) and harness.ui.server's UIState.popen runs that
#   argv for a run spawn_run starts with a control token; run_control.Registry.members and
#   Registry.closed read the list it writes.
# Run as a script with the standard library only, in isolated mode:
#     python -I -S run_keeper.py MEMBERS -- ARGV...
# so it imports nothing from the run's working tree and hands the run its environment unchanged.
# The UI starts it in a new session, so its pid numbers the run's session and process group, and
# the run's control record names it (pid, start time, boot id, token). It is the child subreaper
# (PR_SET_CHILD_SUBREAPER): a process of the run whose parent ends (a double fork, a `setsid`
# daemon, the run itself ending first) becomes its child, not init's, so every process of the run
# stays its descendant while it runs. ARGV (the run) is its only direct child at first and dies
# with it (PR_SET_PDEATHSIG, SIGKILL). SIGTERM, SIGINT and SIGHUP go on to the run through a
# pidfd. Once the run ends, each process left gets SIGTERM, then SIGKILL after LEFT_GRACE
# seconds; each is this process's own unreaped child when signalled (only this process reaps its
# children), so no pid another process took since is hit. While the run lives, MEMBERS (0600,
# replaced atomically) lists the tree's processes by pid and kernel start time, with the run's
# token and the boot id, each time the tree changes (checked every SNAPSHOT_SECONDS): what a
# restarted UI uses when this process itself was killed. Exits as the run did (its exit code, or
# the signal that ended it).

import ctypes
import json
import os
import signal
import sys
import time

PR_SET_PDEATHSIG, PR_SET_CHILD_SUBREAPER = 1, 36
TOKEN_ENV = "HASKAP_RUN_TOKEN"          # run_control.TOKEN_ENV
SNAPSHOT_SECONDS = 0.5
LEFT_GRACE = 3.0
# How long it goes on ending what is left (a process stuck in the kernel cannot be ended).
LEFT_LIMIT = 60.0
FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


# Returns: (ppid, start, state) from /proc/<pid>/stat (start is field 22 as a decimal string),
#   or None when the process is gone or the line does not parse.
def _stat(pid: int):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            f = fh.read().rsplit(")", 1)[1].split()
        return int(f[1]), f[19], f[0]
    except (OSError, ValueError, IndexError):
        return None


# Returns: The boot id, or "" when unreadable.
def _boot() -> str:
    try:
        with open("/proc/sys/kernel/random/boot_id") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# Returns: The pids whose parent is pid, by a scan of every /proc entry.
def _children_by_scan(pid: int) -> list[int]:
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = _stat(int(name))
            if st is not None and st[0] == pid:
                out.append(int(name))
    return out


# Returns: The pids whose parent is pid, from /proc/<pid>/task/*/children, or by a full scan
#   when one of those files cannot be read; [] when /proc/<pid>/task cannot be listed.
def _children(pid: int) -> list[int]:
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return []
    out = []
    for tid in tasks:
        try:
            with open(f"/proc/{pid}/task/{tid}/children") as fh:
                out.extend(int(x) for x in fh.read().split())
        except FileNotFoundError:
            continue                      # that thread ended
        except (OSError, ValueError):
            return _children_by_scan(pid)
    return out


# Returns: Every descendant of pid now, as pid -> start time.
def _tree(pid: int) -> dict[int, str]:
    seen: dict[int, str] = {}
    todo = [pid]
    while todo:
        for c in _children(todo.pop()):
            st = _stat(c)
            if st is not None and c not in seen:
                seen[c] = st[1]
                todo.append(c)
    return seen


# Replaces path with body as JSON: a 0600 temporary file beside it (O_NOFOLLOW), then
# os.replace. OSError is ignored: the list is evidence for later, never a reason to stop the run.
def _write(path: str, body: dict) -> None:
    tmp = os.path.join(os.path.dirname(path) or ".",
                       f".{os.path.basename(path)}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(body))
        os.replace(tmp, path)
    except OSError:
        pass


# Reaps every child of this process that has ended.
# Returns: (the run's exit code when it was among them, else None; True when this process has
#   no child left at all).
def _reap(run: int):
    code = None
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return code, True
        if pid == 0:
            return code, False
        if pid == run:
            code = os.waitstatus_to_exitcode(status)


# Sends sig to pid, a child of this process not reaped since it was listed; a process that
# ended meanwhile is ignored.
def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


# Ends what the run left: SIGTERM to each child of this process when first seen, SIGKILL to
# each after LEFT_GRACE, until none is left or LEFT_LIMIT passes. A child's own children
# become this process's when it ends, and are ended the same way.
def _end_left(run: int) -> None:
    start = time.monotonic()
    termed: set[int] = set()
    while time.monotonic() - start < LEFT_LIMIT:
        _code, none_left = _reap(run)
        if none_left:
            return
        late = time.monotonic() - start >= LEFT_GRACE
        # Listed after the reap above and signalled before the next one: each is still this
        # process's child (a zombie at worst), so its pid is its own.
        for pid in _children(os.getpid()) or _children_by_scan(os.getpid()):
            if late:
                _signal(pid, signal.SIGKILL)
            elif pid not in termed:
                termed.add(pid)
                _signal(pid, signal.SIGTERM)
        signal.sigtimedwait({signal.SIGCHLD}, 0.05)


# Starts argv as the run and keeps it (see the module comment).
# Inputs: argv is [MEMBERS, "--", program, args...]; MEMBERS "" writes no list.
# Returns: The run's exit code (2 for a bad command line, 127 when the program cannot be run);
#   for a run ended by a signal this process ends itself with that signal.
def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        os.write(2, b"usage: run_keeper.py MEMBERS -- PROGRAM [ARG...]\n")
        return 2
    members, cmd = argv[0], argv[2:]
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    me = os.getpid()
    # SIGCHLD is waited for (sigtimedwait), never handled.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    run = os.fork()
    if run == 0:
        try:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
            libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            if os.getppid() != me:
                os._exit(1)              # the keeper ended before the setting took hold
            # As subprocess.Popen leaves them for a program it starts.
            for s in (signal.SIGPIPE, signal.SIGXFSZ):
                signal.signal(s, signal.SIG_DFL)
            os.execvp(cmd[0], cmd)
        except BaseException as exc:  # noqa: BLE001 - said on stderr, then 127
            with open(2, "w", closefd=False) as err:
                err.write(f"run keeper: could not start {cmd[0]!r}: {exc}\n")
        os._exit(127)
    pin = os.pidfd_open(run)

    # Passes a stop on to the run, through its pidfd (never a pid it no longer has).
    def forward(signum, _frame):
        try:
            signal.pidfd_send_signal(pin, signum)
        except OSError:
            pass

    for s in FORWARDED:
        signal.signal(s, forward)
    token, boot = os.environ.get(TOKEN_ENV, ""), _boot()
    mine = _stat(me)
    head = {"token": token, "boot": boot,
            "keeper": {"pid": me, "start": mine[1] if mine else ""},
            "leads_session": os.getsid(0) == me}
    write = bool(members and token and boot and mine)
    last: dict[int, str] | None = None
    code = None
    while code is None:
        code, _none = _reap(run)
        if code is not None:
            break
        if write:
            tree = _tree(me)
            if tree != last:
                _write(members, {**head, "members": {str(p): s for p, s in tree.items()}})
                last = tree
        signal.sigtimedwait({signal.SIGCHLD}, SNAPSHOT_SECONDS)
    os.close(pin)
    _end_left(run)
    if write:
        _write(members, {**head, "members": {}, "ended": True})
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
    if code < 0:
        for s in (*FORWARDED, -code):
            try:
                signal.signal(s, signal.SIG_DFL)
            except (OSError, ValueError):
                pass
        os.kill(me, -code)
        return 128 - code                # a signal whose default is not to end a process
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
