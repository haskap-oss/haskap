# harness/runtime/run_control.py
# Purpose: Identifies a run's process tree safely (pidfd, start time, boot id, token) and which UI window controls and may stop it.
# Used by: harness.ui.server, harness.subscription.kimi_server, harness.subscription.kimi_runtime,
#   harness.runtime.switchgate, harness.runtime.untrusted, harness.specialists.browser,
#   harness.specialists.browser_worker, harness.install; tests under tests/security,
#   tests/journeys and tests/execution.
# A detached run outlives the UI that started it, so stopping it cannot depend on that UI's
# Popen. Identity: a run's root pid is trusted only together with its kernel start time
# (/proc stat field 22), the boot id and a random token in the run's environment (TOKEN_ENV);
# the other processes of its tree by start time and boot id (Tree). Every check opens a pidfd
# first and signals through it, so a pid reused between check and signal is never signalled. A run is started under its keeper (harness.runtime.run_keeper,
# keeper_argv): the leader of the run's own session and its child subreaper, so the whole run
# stays its descendant, and the writer of the run's member list (Registry.members), the
# evidence a later window uses when the keeper itself was killed. Control: one UI process
# controls a run at a time by holding an exclusive flock on the run's lock file; the kernel
# drops it when that process ends, so another window can take over a crashed UI's runs. Lock
# files are never removed.
# The only write into a run's record here is append_event (one audit line).

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import select
import signal
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TOKEN_ENV = "HASKAP_RUN_TOKEN"
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")

# Run states a person reads (``classify``).
ACTIVE, PAUSED, STOPPING, STOPPED, ORPHANED, ENDED = (
    "active", "paused", "stopping", "stopped", "orphaned", "ended")
# Outcomes that leave a run paused: resumable where it stopped.
PAUSED_STATUSES = frozenset({"paused_scope", "paused_budget", "paused_limit", "paused_by_owner",
                             "escalated_deadline", "escalated_request_bound"})


# Returns: A new random 32-hex-character token for a run's process (TOKEN_ENV).
def new_token() -> str:
    return secrets.token_hex(16)


# Returns: This boot's id from /proc/sys/kernel/random/boot_id, or "" when unreadable.
def boot_id() -> str:
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        return macos_process.boot_id()
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


# Parses /proc/<pid>/stat after the last ")" (so a command name with spaces or ")" is safe).
# Returns: {"state", "ppid", "pgrp", "session", "start"} with start as the decimal string of
#   field 22, or None when the process does not exist or the line cannot be parsed.
def proc_stat(pid: int) -> dict | None:
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        return macos_process.stat(pid)
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
        f = raw.rsplit(")", 1)[1].split()
        return {"state": f[0], "ppid": int(f[1]), "pgrp": int(f[2]), "session": int(f[3]),
                "start": f[19]}
    except (OSError, ValueError, IndexError):
        return None


# Returns: True when /proc/<pid>/environ holds exactly TOKEN_ENV=token; False for an empty
#   token or an unreadable environment (another user's process, an ended one).
def carries(pid: int, token: str) -> bool:
    if sys.platform == "darwin":
        return _native_receipt(pid, token)
    if not token:
        return False
    try:
        env = Path(f"/proc/{int(pid)}/environ").read_bytes()
    except (OSError, ValueError):
        return False
    return f"{TOKEN_ENV}={token}".encode() in env.split(b"\0")


# One process as no other can be: pid, kernel start time, boot id and (optional) token.
# Immutable; stored in a run's control record via as_dict.
@dataclass(frozen=True)
class Identity:
    pid: int
    start: str
    boot: str
    token: str = ""

    # Returns: {"pid", "start", "boot", "token"} for the control record.
    def as_dict(self) -> dict:
        return {"pid": self.pid, "start": self.start, "boot": self.boot, "token": self.token}

    # Rebuilds an Identity from as_dict's dict.
    # Returns: The Identity, or None when pid, start or boot is missing or of the wrong type,
    #   pid <= 1, start is not all digits, or boot is empty.
    @classmethod
    def from_dict(cls, body) -> Identity | None:
        try:
            pid, start, boot = int(body["pid"]), str(body["start"]), str(body["boot"])
        except (KeyError, TypeError, ValueError):
            return None
        if pid <= 1 or not start.isdigit() or not boot:
            return None
        return cls(pid, start, boot, str(body.get("token") or ""))


# Reads the identity of the process at pid now.
# Inputs: token, when given, must be in the process's environment; settle is how long to wait
#   for it, applied only when the process is a child of this one.
# Returns: An Identity, or None for no process, a zombie, a process without the token (after
#   the wait), or an unreadable boot id.
# A child just started may not show its environment yet: Popen returns while its exec is still
# under way, and environ may read empty, be unreadable, or briefly lack the token. Polls every
# 10 ms.
def identify(pid: int, token: str = "", *, settle: float = 2.0) -> Identity | None:
    st = proc_stat(pid)
    if st is None or st["state"] in ("Z", "X"):
        return None
    if token:
        # Only a child of ours can be that new; anything else has shown it.
        end = time.monotonic() + (settle if st["ppid"] == os.getpid() else 0)
        while not carries(pid, token):
            if proc_stat(pid) is None or time.monotonic() >= end:
                return None
            time.sleep(0.01)
        st = proc_stat(pid)
        if st is None or st["state"] in ("Z", "X"):
            return None
    boot = boot_id()
    return Identity(int(pid), st["start"], boot, token) if boot else None


# Opens a pidfd for the process with exactly this identity.
# Inputs: zombie=True also accepts a process that ended and is not reaped yet.
# Returns: An open pidfd (the caller closes it), or None when the boot id differs, the pid
#   cannot be opened, or the process is a zombie (unless zombie), has another start time or
#   lacks the token.
# The pidfd is opened before the check, so when the check passes the descriptor refers to the
# checked process: a pid reused afterwards cannot be reached through it.
def _pidfd(pid: int, start: str, boot: str, token: str = "", *,
           zombie: bool = False) -> int | None:
    if not boot or boot != boot_id():
        return None
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        if token and not carries(pid, token):
            return None
        return macos_process.pin(pid, start, boot, zombie=zombie)
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return None
    st = proc_stat(pid)
    if st is None or (st["state"] in ("Z", "X") and not zombie) or st["start"] != start \
            or (token and not carries(pid, token)):
        os.close(fd)
        return None
    return fd


# Returns: True when the process with this identity (token included) is running and not a
#   zombie; False for None or any mismatch.
def alive(ident: Identity | None) -> bool:
    if ident is None:
        return False
    fd = _pidfd(ident.pid, ident.start, ident.boot, ident.token)
    if fd is None:
        return False
    os.close(fd)
    return True


# Returns: True when the process at the identity's pid matches its start time and boot but
#   its token cannot be seen in its environment: it may be the run's and cannot be shown to be,
#   so callers neither signal it nor treat it as gone. False without a token.
def unverified(ident: Identity | None) -> bool:
    if ident is None or not ident.token:
        return False
    st = proc_stat(ident.pid)
    return (st is not None and st["state"] not in ("Z", "X") and st["start"] == ident.start
            and ident.boot == boot_id() and not carries(ident.pid, ident.token))


# Sends sig to the process with this identity through a pidfd verified right before.
# Returns: True when the signal was delivered; False when the identity does not match (any
#   process now holding the pid is left alone) or the process ended meanwhile.
# Errors: Through signal.pidfd_send_signal other than ProcessLookupError.
# Side effects: Signals the process.
def send(ident: Identity, sig: int) -> bool:
    fd = _pidfd(ident.pid, ident.start, ident.boot, ident.token)
    if fd is None:
        return False
    try:
        signal_pin(fd, sig)
        return True
    except ProcessLookupError:
        return False
    finally:
        os.close(fd)


# Finds the run's root by token, for a control record its UI did not live to complete.
# Returns: The identity of the single process carrying token whose parent does not carry it;
#   None for an empty token, no such process, or more than one candidate.
# Side effects: Scans every /proc entry.
def find(token: str) -> Identity | None:
    if not token:
        return None
    found = []
    for name in _pid_names():
        if name.isdigit() and carries(int(name), token):
            st = proc_stat(int(name))
            if st is not None and not carries(st["ppid"], token):
                found.append(int(name))
    return identify(found[0], token) if len(found) == 1 else None


# Returns: proc_stat of every readable process, by pid.
def _table() -> dict[int, dict]:
    out = {}
    for name in _pid_names():
        if name.isdigit():
            st = proc_stat(int(name))
            if st is not None:
                out[int(name)] = st
    return out


# A run's processes, each kept as pid -> start time. members only grows: gather() is called
# repeatedly while the run stops, so processes it starts while stopping and those its exit leaves
# behind (reparented) are still ended.
# Inputs: seed is the list the run's keeper wrote (Registry.members), pid -> start time; an
#   entry counts only while that pid shows that start time, no earlier than the root's. leader
#   says the root was seen leading a session of its own when it started (the control record's
#   "session"): then every session a process of the run is in was made by a process of the run.
class Tree:
    # Starts an empty member set for root.
    def __init__(self, root: Identity, seed: dict[int, str] | None = None, *,
                 leader: bool = False) -> None:
        self.root = root
        self.members: dict[int, str] = {}
        self.seed = {int(p): str(s) for p, s in (seed or {}).items()}
        self.leader = leader
        # Members known only by the token they carry: they prove no session and no descendant.
        self._by_token: set[int] = set()

    # Adds the tree's current processes to members.
    # Side effects: Scans /proc; nothing when the boot id changed since the root was identified.
    # A process qualifies only when it started no earlier than the root, and:
    # * it descends from a process of the run (the root, a seed entry or a member, by pid and
    #   start time) verified running right after the scan, so all through it: while that process
    #   runs its pid is its own, and a process the scan showed as its child is;
    # * or it is in a session provably the run's: with leader, any session a process of the run
    #   is in as itself (a zombie too: it holds its session's number), since a session holds only
    #   descendants of the process that made it; always, the session numbered by the root's pid
    #   while the root runs, or while a process of the run or a carrier of the root's token is
    #   in it;
    # * or it carries the root's token.
    # Zombies are skipped for session and token matches.
    def gather(self) -> None:
        if self.root.boot != boot_id():
            return
        table = _table()
        floor = int(self.root.start)
        token = self.root.token
        known = {**self.seed, **{p: s for p, s in self.members.items() if p not in self._by_token}}
        known[self.root.pid] = self.root.start
        # The run's processes the scan shows as themselves.
        shown = {p: s for p, s in known.items()
                 if s.isdigit() and int(s) >= floor and table.get(p, {}).get("start") == s}
        root_alive = alive(self.root)
        kids: dict[int, list[int]] = {}
        for pid, st in table.items():
            kids.setdefault(st["ppid"], []).append(pid)
        todo = [(p, s) for p, s in shown.items()
                if (root_alive if p == self.root.pid else alive(Identity(p, s, self.root.boot)))]
        done: set[int] = set()
        while todo:
            p, s = todo.pop()
            if p in done:
                continue
            done.add(p)
            self.members[p] = s
            self._by_token.discard(p)
            shown[p] = s
            for c in kids.get(p, []):
                cs = table[c]["start"]
                if int(cs) >= max(floor, int(s)):
                    todo.append((c, cs))
        sessions = {table[p]["session"] for p in shown} if self.leader else set()
        # The root's session number is the root's own only while something shows it: the root
        # alive, or a process of the run (a zombie too) or a carrier of its token in it. No
        # process at the root's pid shows nothing: the session may have ended and its number be
        # another's (a daemon's, its leader gone).
        if root_alive or any(
                st["session"] == self.root.pid and int(st["start"]) >= floor
                and (shown.get(pid) == st["start"] or (token and carries(pid, token)))
                for pid, st in table.items()):
            sessions.add(self.root.pid)
        for pid, st in table.items():
            if int(st["start"]) < floor or st["state"] in ("Z", "X"):
                continue
            if st["session"] in sessions:
                if self.members.get(pid) != st["start"]:
                    self.members[pid] = st["start"]
                self._by_token.discard(pid)
            elif token and carries(pid, token) and pid not in self.members:
                self.members[pid] = st["start"]
                self._by_token.add(pid)

    # Sends SIGKILL to every member still running as itself (pid, start and boot checked through
    # a pidfd before each signal; the token is not required here), the root last.
    # Inputs: spare, a pid not signalled this time (the root, so what the others leave becomes
    #   its own to end: a run keeper does).
    # Returns: The pids signalled.
    # Side effects: Kills processes.
    def kill(self, spare: int | None = None) -> list[int]:
        done = []
        for pid, start in sorted(self.members.items(), key=lambda m: (m[0] == self.root.pid, m[0])):
            if pid == spare:
                continue
            fd = _pidfd(pid, start, self.root.boot)
            if fd is None:
                continue
            try:
                signal_pin(fd, signal.SIGKILL)
                done.append(pid)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)
        return done

    # Returns: The member pids still running with their recorded start time.
    def running(self) -> list[int]:
        return [p for p, s in self.members.items()
                if alive(Identity(p, s, self.root.boot))]


# Ends a run's process tree.
# Inputs: deadline is wall-clock time (time.time()), so a stop recorded by one window keeps its
#   deadline in the next; term=False skips the SIGTERM (it was sent already); on_term is called
#   only when the SIGTERM was delivered; seed and leader as for Tree.
# Returns: The pids sent SIGKILL.
# Side effects: SIGTERM to the verified root, then gathers the tree every poll seconds until the
#   root ends or the deadline passes. Then SIGKILL to every member still running as itself but
#   the root, gathering again, for up to 5 s while any of them runs (what they leave becomes the
#   root's own while it runs: a run keeper's children), then to the root and the rest; then
#   waits up to 5 s for them to end. Blocks the calling thread for that time.
def end_tree(root: Identity, *, deadline: float, term: bool = True,
             on_term: Callable[[], None] | None = None, poll: float = 0.1,
             seed: dict[int, str] | None = None, leader: bool = False) -> list[int]:
    tree = Tree(root, seed, leader=leader)
    tree.gather()
    if term and send(root, signal.SIGTERM) and on_term is not None:
        on_term()
    while alive(root) and time.time() < deadline:
        tree.gather()            # what it starts while stopping, too
        time.sleep(poll)
    tree.gather()
    killed: list[int] = []
    end = time.monotonic() + 5
    while True:
        killed += [p for p in tree.kill(spare=root.pid) if p not in killed]
        if time.monotonic() >= end or not [p for p in tree.running() if p != root.pid]:
            break
        time.sleep(poll)
        tree.gather()
    tree.gather()
    killed += [p for p in tree.kill() if p not in killed]
    end = time.monotonic() + 5
    while tree.running() and time.monotonic() < end:
        time.sleep(0.05)
    return killed


# Pins proc (a subprocess.Popen of this process) with a pidfd while it is still this process's
# child, running or ended but not reaped: only then is its pid surely its own.
# Returns: (the pidfd, which the caller closes, and the child's Identity), or None when it was
#   reaped already (its pid may be another process's now) or cannot be pinned.
# The start time is read after the pidfd is opened and before waitid shows the pinned process
# is still this process's child, so both refer to the child.
def pin_child(proc) -> tuple[int, Identity] | None:
    if sys.platform == "darwin":
        st, boot = proc_stat(proc.pid), boot_id()
        if st is None or st["ppid"] != os.getpid() or not boot or proc.returncode is not None:
            return None
        fd = _pidfd(proc.pid, st["start"], boot, zombie=True)
        if fd is None:
            return None
        now = proc_stat(proc.pid)
        if proc.returncode is not None or now is None or now["ppid"] != os.getpid() or now["start"] != st["start"]:
            os.close(fd); return None
        return fd, Identity(proc.pid, st["start"], boot)
    try:
        fd = os.pidfd_open(proc.pid)
    except OSError:
        return None
    st, boot = proc_stat(proc.pid), boot_id()
    try:
        os.waitid(os.P_PIDFD, fd, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except OSError:
        st = None                   # ECHILD: not (or no longer) this process's child
    if st is None or not boot:
        os.close(fd)
        return None
    return fd, Identity(int(proc.pid), st["start"], boot)


# Returns: argv run under the run keeper (harness/runtime/run_keeper.py, this interpreter in
#   isolated mode), which writes its list of the run's processes to members.
def keeper_argv(argv: list[str], members: Path) -> list[str]:
    import sys

    if sys.platform == "darwin":
        return [sys.executable, "-I", "-S", str(Path(__file__).with_name("macos_keeper.py")), str(members), "--", *argv]

    return [sys.executable, "-I", "-S", str(Path(__file__).with_name("run_keeper.py")),
            str(members), "--", *argv]


# Linux's pidfd_send_signal flag (6.9 and later) that signals the process group of the pidfd's
# process: that group itself, not whatever group has its number now.
PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2


# Returns: True when the process pinned by pidfd fd has ended (a pidfd is readable then),
#   waiting up to wait seconds. poll, not select: select cannot take a descriptor numbered
#   1024 or higher, which a long-running process has.
# Errors: OSError (EBADF) when fd is not open.
def _ended(fd: int, wait: float = 0) -> bool:
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        return macos_process.ended(fd, wait)
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    events = poller.poll(max(0.0, wait) * 1000)
    if any(ev & select.POLLNVAL for _fd, ev in events):
        raise OSError(errno.EBADF, os.strerror(errno.EBADF))
    return bool(events)


# Sends sig to the process group of the process pinned by fd (whose pid is pid), even after
# that process ended, while any member of the group is left. On a kernel without the group
# flag, os.killpg instead, only while the pinned process still runs (the group's number is its
# pid and cannot be another's then).
# Errors: None raised: a group that ended, a permission error and any other OSError but EINVAL
#   are ignored.
def signal_group(fd: int, pid: int, sig: int) -> None:
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        macos_process.signal_pin(fd, sig, group=True)
        return
    try:
        signal.pidfd_send_signal(fd, sig, None, PIDFD_SIGNAL_PROCESS_GROUP)
        return
    except (ProcessLookupError, PermissionError):
        return
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            return
    if not _ended(fd):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, sig)


# Ends a process that leads its own process group and session (started with
# start_new_session) and every process it started, never a process that took one of their
# pids or the group's number since.
# Inputs: grace is how many seconds the group has after SIGTERM; term=False sends no SIGTERM.
# Returns: True when root was found as itself (running, or ended and not reaped yet); False
#   when it was not (then nothing is signalled).
# Side effects: Pins root with a pidfd, checked against its start time and boot id. SIGTERM to
#   its process group through that pidfd; waits until root ends or grace passes, gathering its
#   tree meanwhile (Tree: its descendants while root runs, its session); then SIGKILL to
#   the group through the pidfd and to every gathered process still running as itself; waits
#   up to 5 s for those to end. Blocks the calling thread for that time. Reaps nothing.
def end_group(root: Identity, *, grace: float, term: bool = True, poll: float = 0.05) -> bool:
    fd = _pidfd(root.pid, root.start, root.boot, zombie=True)
    if fd is None:
        return False
    try:
        tree = Tree(root)
        tree.gather()
        if term:
            signal_group(fd, root.pid, signal.SIGTERM)
        end = time.monotonic() + grace
        while not _ended(fd) and time.monotonic() < end:
            tree.gather()            # what it starts while stopping, too
            _ended(fd, poll)
        tree.gather()
        signal_group(fd, root.pid, signal.SIGKILL)
        tree.kill()
        end = time.monotonic() + 5
        while tree.running() and time.monotonic() < end:
            time.sleep(poll)
    finally:
        os.close(fd)
    return True


# Classifies a run as a person reads it.
# Inputs: running is whether the run's record says it is running; process is "alive" or "gone"
#   (verified) or "unknown" (no identity to verify).
# Returns: STOPPING or ACTIVE for a live process (by stop_requested); for a record still
#   running, ORPHANED when its process is gone, else ACTIVE; otherwise PAUSED for a status in
#   PAUSED_STATUSES, STOPPED for status "interrupted" or state "stopped", ORPHANED for state
#   "interrupted", else ENDED.
def classify(*, running: bool, status: str, state: str, process: str,
             stop_requested: bool) -> str:
    if process == "alive":
        return STOPPING if stop_requested else ACTIVE
    if running:
        return ORPHANED if process == "gone" else ACTIVE
    if status in PAUSED_STATUSES:
        return PAUSED
    if status == "interrupted" or state == "stopped":
        return STOPPED
    if state == "interrupted":
        return ORPHANED
    return ENDED


# Returns: <state dir>/run-control/<first 16 hex of sha256 of the resolved runs_root>, the
#   directory for that runs root's control records (never inside a run).
def control_dir(runs_root: Path) -> Path:
    from harness import paths

    digest = hashlib.sha256(str(Path(runs_root).resolve()).encode()).hexdigest()[:16]
    return paths.state_dir() / "run-control" / digest


# Returns: True for a run key safe to use as a file name (letters, digits, ".", "_", "-",
#   starting with a letter or digit, at most 201 characters, no "..").
def valid_key(key: str) -> bool:
    return bool(_KEY.fullmatch(key or "")) and ".." not in key


# The control records (<key>.json), lock files (<key>.lock) and stderr files of one runs root,
# as one UI process sees them. _held maps each key this process controls to the open lock fd
# that holds its exclusive flock; control lasts until release() or the process ends. The
# directory is created 0700; lock files and records are created 0600 without following a
# symlink (O_NOFOLLOW), and the member list is read that way. read(), holder() and
# trim_stderr() open their files by ordinary path.
class Registry:
    # Inputs: directory overrides control_dir(runs_root). holder_info (set by the caller) returns
    #   extra fields written into a lock file this process takes.
    def __init__(self, runs_root: Path, directory: Path | None = None) -> None:
        self.dir = Path(directory) if directory is not None else control_dir(runs_root)
        self._held: dict[str, int] = {}
        self._lock = threading.Lock()
        self.holder_info: Callable[[], dict] = dict

    # Returns: The path of key's file with suffix.
    # Errors: ValueError for a key valid_key rejects (no path traversal through a key).
    def _path(self, key: str, suffix: str) -> Path:
        if not valid_key(key):
            raise ValueError(f"not a run key: {key!r}")
        return self.dir / f"{key}{suffix}"

    # Opens key's lock file, creating it 0600 (and the directory 0700) when missing.
    # Returns: The open fd.
    # Errors: OSError when the path is a symlink (O_NOFOLLOW) or not a regular file; ValueError
    #   through _path for an invalid key.
    def _open(self, key: str, flags: int) -> int:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self._path(key, ".lock"), flags | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(f"{self._path(key, '.lock')} is not a regular file")
        return fd

    # Takes control of key with a non-blocking exclusive flock on its lock file.
    # Returns: True when this process holds it (already or now); False while another process
    #   holds the lock.
    # Errors: Through _open (OSError, ValueError).
    # Side effects: Keeps the lock fd open; rewrites the lock file with this process's identity,
    #   the time and holder_info() (informational, read by holder()).
    def take(self, key: str) -> bool:
        with self._lock:
            if key in self._held:
                return True
            fd = self._open(key, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            os.ftruncate(fd, 0)
            me = identify(os.getpid())
            os.pwrite(fd, json.dumps({**(me.as_dict() if me else {"pid": os.getpid()}),
                                      "since": time.time(), **self.holder_info()}).encode(), 0)
            self._held[key] = fd
            return True

    # Returns: True when this process holds key's lock.
    def holds(self, key: str) -> bool:
        with self._lock:
            return key in self._held

    # Returns: True when another process holds key's lock (a shared non-blocking flock fails);
    #   False when this process holds it, no lock file exists, or the file cannot be opened.
    def held_elsewhere(self, key: str) -> bool:
        if self.holds(key) or not self._path(key, ".lock").exists():
            return False
        try:
            fd = self._open(key, os.O_RDONLY)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    # Returns: What key's holder wrote into the lock file, or {} when unreadable. For display
    #   only: it is not proof of who holds the lock.
    def holder(self, key: str) -> dict:
        try:
            return json.loads(self._path(key, ".lock").read_text() or "{}")
        except (OSError, ValueError):
            return {}

    # Unlocks and closes key's lock fd when this process holds it; the file stays.
    def release(self, key: str) -> None:
        with self._lock:
            fd = self._held.pop(key, None)
        if fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # Releases every key this process holds.
    def release_all(self) -> None:
        for key in list(self._held):
            self.release(key)

    # Returns: key's control record, or None for an invalid key, a missing or unreadable file,
    #   malformed JSON or a non-dict body.
    def read(self, key: str) -> dict | None:
        if not valid_key(key):
            return None
        try:
            body = json.loads(self._path(key, ".json").read_text())
        except (OSError, ValueError):
            return None
        return body if isinstance(body, dict) else None

    # Replaces key's control record atomically and durably (temp file 0600, fsync, os.replace,
    # directory fsync).
    # Errors: PermissionError when this process does not hold key's lock; OSError from the writes.
    def write(self, key: str, body: dict) -> None:
        if not self.holds(key):
            raise PermissionError(f"{key} is not controlled by this process")
        path = self._path(key, ".json")
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        try:
            os.write(fd, json.dumps(body).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        dfd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    # Merges fields into key's record and writes it.
    # Returns: The record as written.
    # Errors: Through write (PermissionError when not the controller).
    def update(self, key: str, **fields) -> dict:
        body = {**(self.read(key) or {}), **fields}
        self.write(key, body)
        return body

    # Returns: The stderr file path for the process started under key (creates the directory).
    def stderr_path(self, key: str) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self._path(key, ".stderr")

    # Returns: The path of the list key's run keeper writes (creates the directory).
    # Errors: ValueError through _path for an invalid key.
    def members_path(self, key: str) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self._path(key, ".members")

    # Reads the list key's run keeper wrote of its tree (harness.runtime.run_keeper).
    # Returns: (the keeper's Identity, each member's pid -> start time, whether the keeper led a
    #   session of its own); (None, {}, False) for an invalid key, a missing, unreadable,
    #   symlinked or malformed file, another boot's list, or a list whose token is not token (an
    #   empty token matches none). A list the keeper closed (its run ended) has no members.
    def members(self, key: str, token: str) -> tuple[Identity | None, dict[int, str], bool]:
        none: tuple[Identity | None, dict[int, str], bool] = (None, {}, False)
        keeper, body = self._member_list(key, token)
        if keeper is None:
            return none
        found = {int(p): s for p, s in body["members"].items()
                 if isinstance(p, str) and p.isdigit() and int(p) > 1
                 and isinstance(s, str) and s.isdigit() and int(s) >= int(keeper.start)}
        return keeper, found, body.get("leads_session") is True

    # Returns: The keeper's Identity when key's member list (read as members reads it) is the
    #   one its keeper writes last, after the run and every process it left have ended
    #   ("ended": true); None otherwise, as for any list members refuses.
    def closed(self, key: str, token: str) -> Identity | None:
        keeper, body = self._member_list(key, token)
        return keeper if keeper is not None and body.get("ended") is True \
            and body["members"] == {} else None

    # Reads and checks key's member list for members and closed.
    # Returns: (the keeper's Identity, the list's JSON object), or (None, {}) for an invalid
    #   key, an empty token, a missing, unreadable, symlinked or malformed file, another boot's
    #   list, a list whose token is not token or one naming no keeper.
    def _member_list(self, key: str, token: str) -> tuple[Identity | None, dict]:
        if not valid_key(key) or not token:
            return None, {}
        try:
            fd = os.open(self._path(key, ".members"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None, {}
        try:
            with os.fdopen(fd, "rb") as fh:
                body = json.loads(fh.read(4 << 20) or b"{}")
        except (OSError, ValueError):
            return None, {}
        if not isinstance(body, dict) or body.get("token") != token \
                or body.get("boot") != boot_id() or not isinstance(body.get("members"), dict):
            return None, {}
        keeper = Identity.from_dict({**(body.get("keeper") or {}), "boot": body["boot"],
                                     "token": token}) \
            if isinstance(body.get("keeper"), dict) else None
        return (keeper, body) if keeper is not None else (None, {})

    STDERR_MAX = 8 << 20

    # Empties key's stderr file once it is larger than STDERR_MAX (8 MiB) and writes a one-line
    # note in its place, so a chatty run cannot fill the disk. The run's writer appends, so it
    # continues at the new end. OSError is ignored.
    def trim_stderr(self, key: str) -> None:
        path = self._path(key, ".stderr")
        with contextlib.suppress(OSError):
            if path.stat().st_size > self.STDERR_MAX:
                with open(path, "r+b") as fh:
                    fh.truncate(0)
                    fh.write(b"[earlier output cut: more than 8 MB]\n")

    # Returns: The valid keys that have a <key>.json control record, sorted; [] when the directory
    #   cannot be listed.
    def recorded(self) -> list[str]:
        try:
            names = sorted(p.name for p in self.dir.iterdir())
        except OSError:
            return []
        return [n[:-5] for n in names if n.endswith(".json") and valid_key(n[:-5])]


# Returns: True when the run's audit.jsonl has a run_end event; False when it has none or cannot
#   be read.
def has_run_end(run_dir: Path) -> bool:
    from harness.record.jsonl import read_jsonl

    try:
        return any(e.get("event") == "run_end" for e in read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - unreadable: not an ending this can see
        return False


# Appends one of the UI's own events to a run's audit log; nothing else in the record changes.
# Inputs: event provides to_record(run_id); process_gone says whether the run's process ended.
# Returns: True when appended; False when audit.jsonl is a symlink, not a file, unreadable, or
#   does not start with run_start or spec_start.
# Errors: OSError from the append (open, write, fsync); through AuditLog.record.
# Side effects: While the run lives, one O_APPEND write plus fsync (the kernel places it after
#   the run's own complete writes). Once it is gone, through AuditLog.record, which first cuts a
#   line the run never finished.
def append_event(run_dir: Path, run_id: str, event, *, process_gone: bool) -> bool:
    from harness.record.audit import AuditLog

    path = Path(run_dir) / "audit.jsonl"
    if path.is_symlink() or not path.is_file():
        return False
    # Only after the run's own first line: a log opens with its start.
    try:
        with open(path, "rb") as fh:
            head = json.loads(fh.readline() or b"{}")
    except (OSError, ValueError):
        return False
    if not isinstance(head, dict) or head.get("event") not in ("run_start", "spec_start"):
        return False
    if process_gone:
        log = AuditLog(Path(run_dir).parent, run_id)
        try:
            log.record(event)
        finally:
            log.close()             # the UI lives on: never a descriptor per event
        return True
    line = (json.dumps(event.to_record(run_id), ensure_ascii=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def signal_pin(fd: int, sig: int) -> None:
    """Platform exit-observed signal; Linux retains the atomic pidfd operation."""
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        macos_process.signal_pin(fd, sig)
    else:
        signal.pidfd_send_signal(fd, sig)


def _pid_names() -> list[str]:
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        return [str(pid) for pid in macos_process.pids()]
    return os.listdir("/proc")


def register_spawn(pid: int, token: str) -> None:
    """Bind a known child to its UI-issued token without reading its credentials.

    Modern Darwin omits environment strings from KERN_PROCARGS2. A 0600 receipt
    outside every run sandbox binds the actual spawned child, boot and start time.
    Only the trusted UI creates receipts; agent code cannot reach this directory.
    """
    if sys.platform != "darwin" or not token:
        return
    st = proc_stat(pid)
    if st is None or st["ppid"] != os.getpid():
        return
    from harness.paths import state_dir
    place = state_dir() / "native-processes"
    place.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = place / f"{int(pid)}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"pid":pid,"start":st["start"],"boot":boot_id(),"token":token},fh)


def _native_receipt(pid: int, token: str) -> bool:
    if not token:
        return False
    from harness.paths import state_dir
    path = state_dir() / "native-processes" / f"{int(pid)}.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as fh:
            if os.fstat(fh.fileno()).st_uid != os.getuid() or os.fstat(fh.fileno()).st_mode & 0o077:
                return False
            row = json.load(fh)
        st = proc_stat(pid)
        return bool(st and row.get("pid") == pid and row.get("start") == st["start"]
                    and row.get("boot") == boot_id() and row.get("token") == token)
    except (OSError,ValueError,TypeError):
        return False
