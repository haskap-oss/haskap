# harness/runtime/run_control.py
# Purpose: Identifies a run's process tree safely (pidfd, start time, boot id, token) and ends it.
# Used by: harness.install, harness.runtime.confined_driver, harness.runtime.switchgate,
#   harness.runtime.untrusted, harness.subscription.kimi_runtime, harness.subscription.kimi_server
#   and 4 other modules.
# A detached run outlives the UI that started it, so stopping it cannot depend on that UI's
# Popen. Identity: a run's root pid is trusted only together with its kernel start time
# (/proc stat field 22), the boot id and a random token in the run's environment (TOKEN_ENV);
# the other processes of its tree by start time and boot id (Tree). Every check opens a pidfd
# first and signals through it, so a pid reused between check and signal is never signalled.
# Nothing here writes a run's record.

from __future__ import annotations

import contextlib
import ctypes
import errno
import json
import os
import re
import select
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TOKEN_ENV = "HASKAP_RUN_TOKEN"
# The signal that ends a process at once (Windows has no SIGKILL: harness.platform.windows.windows_process
# ends a process for any signal but its pause and resume).
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")

# Run states a person reads.
ACTIVE, PAUSED, STOPPING, STOPPED, ORPHANED, ENDED = (
    "active", "paused", "stopping", "stopped", "orphaned", "ended")
# Outcomes that leave a run paused: resumable where it stopped.
PAUSED_STATUSES = frozenset({"paused_scope", "paused_budget", "paused_limit", "paused_by_owner",
                             "escalated_deadline", "escalated_request_bound"})


# Returns: This boot's id from /proc/sys/kernel/random/boot_id, or "" when unreadable.
def boot_id() -> str:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return windows_process.boot_id()
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
        return macos_process.boot_id()
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# Parses /proc/<pid>/stat after the last ")" (so a command name with spaces or ")" is safe).
# Returns: {"state", "ppid", "pgrp", "session", "start"} with start as the decimal string of
#   field 22, or None when the process does not exist or the line cannot be parsed.
def proc_stat(pid: int) -> dict | None:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return windows_process.stat(pid)
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
        return macos_process.stat(pid)
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        f = raw.rsplit(")", 1)[1].split()
        return {"state": f[0], "ppid": int(f[1]), "pgrp": int(f[2]), "session": int(f[3]),
                "start": f[19]}
    except (OSError, ValueError, IndexError):
        return None


# Returns: The arguments process ``pid`` was started with, its program first ([] when it has ended or
#   they cannot be read: another user's process).
def arguments(pid: int) -> list[bytes]:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return [os.fsencode(a) for a in windows_process.argv(pid)]
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
        return macos_process.args_environment(pid)[0]
    try:
        return Path(f"/proc/{int(pid)}/cmdline").read_bytes().split(b"\0")[:-1]
    except OSError:
        return []


# Returns: Whether process ``pid`` runs (one that ended and is not reaped yet does not) and its
#   arguments are those ``fits`` takes. A program just started has none for an instant: it is looked
#   at again.
def runs(pid: int, fits) -> bool:
    end = time.monotonic() + 0.5
    while pid > 1:
        st = proc_stat(pid)
        if st is None or st["state"] in ("Z", "X"):
            return False
        if args := arguments(pid):
            return bool(fits(args))
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return False


# Returns: True when /proc/<pid>/environ holds exactly TOKEN_ENV=token; False for an empty
#   token or an unreadable environment (another user's process, an ended one).
def carries(pid: int, token: str) -> bool:
    if sys.platform in ("darwin", "win32"):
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
        from harness.platform.macos import macos_process
        if token and not carries(pid, token):
            return None
        return macos_process.pin(pid, start, boot, zombie=zombie)
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        if token and not carries(pid, token):
            return None
        return windows_process.pin(pid, start, boot, zombie=zombie)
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
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return windows_process.table()          # one snapshot, not one per process
    out = {}
    for name in _pid_names():
        if name.isdigit():
            st = proc_stat(int(name))
            if st is not None:
                out[int(name)] = st
    return out


# Sets process ``pid`` apart as ``name`` (in place of the one set apart so before): it outlives the run
#   that happened to start it, as other runs use it too (this computer's Linux VM:
#   harness.machines.*_vm), so ending that run's tree leaves it running (Tree.gather).
# Errors: OSError when it cannot be recorded.
def set_apart(name: str, pid: int) -> None:
    from harness.paths import state_dir
    from harness.runtime import file_lock

    ident = identify(pid)
    if ident is None:                   # it has ended already
        return
    folder = state_dir() / "apart"
    file_lock.mkdir_private(folder, parents=True, exist_ok=True)
    new = folder / f"{name}.json.{os.getpid()}"
    new.write_text(json.dumps(ident.as_dict()), encoding="utf-8")
    file_lock.replace(new, folder / f"{name}.json")


# Returns: The processes set apart (set_apart), pid -> start time, as recorded in this boot.
def _apart() -> dict[int, str]:
    from harness.paths import state_dir
    from harness.runtime import file_lock

    out: dict[int, str] = {}
    for path in (state_dir() / "apart").glob("*.json"):
        try:
            ident = Identity.from_dict(json.loads(file_lock.read_text(path)))
        except (OSError, ValueError, TypeError):
            continue
        if ident is not None and ident.boot == boot_id():
            out[ident.pid] = ident.start
    return out


# A run's processes, each kept as pid -> start time. members only grows: gather() is called
# repeatedly while the run stops, so processes it starts while stopping and those its exit leaves
# behind (reparented) are still ended.
# Inputs: seed is a list of the run's processes already known, pid -> start time; an
#   entry counts only while that pid shows that start time, no earlier than the root's. leader
#   says the root was seen leading a session of its own when it started (the control record's
#   "session"): then every session a process of the run is in was made by a process of the run.
class Tree:
    # Starts an empty member set for root.
    # ``pinned``: the caller holds the root open (end_group's pin) all through, so on Windows,
    # where an ended process holds no place in the process table but its number is no other's
    # while a handle to it is open, and nothing is given another parent when its parent ends,
    # the ended root's children are still known by it (Linux finds them by their session).
    def __init__(self, root: Identity, seed: dict[int, str] | None = None, *,
                 leader: bool = False, pinned: bool = False) -> None:
        self.root = root
        self.members: dict[int, str] = {}
        self.seed = {int(p): str(s) for p, s in (seed or {}).items()}
        self.leader = leader
        self.pinned = pinned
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
    # Zombies are skipped for session and token matches. One set apart (set_apart: a VM other runs
    # use) is never the run's, nor what it started.
    def gather(self) -> None:
        if self.root.boot != boot_id():
            return
        table = _table()
        for pid, start in _apart().items():
            if table.get(pid, {}).get("start") == start:
                del table[pid]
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
        if self.pinned and not root_alive and sys.platform == "win32":
            # (The ended root, held open by the caller: its number is its own, so a process
            # that names it as its parent and started after it is its child.)
            st = proc_stat(self.root.pid)
            if st is not None and st.get("start") == self.root.start:
                todo.append((self.root.pid, self.root.start))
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
                signal_pin(fd, KILL)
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


# Returns: Whether process ``pid`` runs on this computer: signal 0 on Linux and macOS (any
#   OSError, PermissionError too, is no), and on Windows an open handle to it that has not been
#   signalled (windows_sandbox.process_alive). Never os.kill(pid, 0) on Windows: there os.kill
#   ends the process (TerminateProcess) whatever the signal.
def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if sys.platform == "win32":
        from harness.platform.windows import windows_sandbox

        return windows_sandbox.process_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# Sends ``sig`` to the process group that ``proc`` (a subprocess.Popen started in a session of
#   its own) leads: os.killpg. Windows has neither process groups nor any signal but a process's
#   end: there a pause or resume (SIGSTOP, SIGCONT) suspends or resumes proc and what it started,
#   and any other signal ends them (harness.runtime.switchgate.kill_tree), each through the
#   handle proc's Popen holds, never whatever holds its pid.
# Errors: ProcessLookupError (POSIX) when the group has ended, as os.killpg.
def signal_popen_group(proc, sig: int) -> None:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        from harness.runtime import switchgate

        if sig in (windows_process.STOP, windows_process.CONT):
            handle = getattr(proc, "_handle", None)
            st = windows_process.handle_stat(int(handle)) if handle is not None else None
            if st is not None and st["pid"] == proc.pid:
                windows_process.send(proc.pid, st["start"], sig)
            return
        switchgate.kill_tree(proc, wait=0.5)
        return
    os.killpg(proc.pid, sig)


# Windows: a new job object that ends every process in it, and every process those start, when
# its last handle is closed (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE): what a process group and
# killpg are on Linux. Its handle is the caller's to close (close_job).
# Errors: windows_sandbox.WindowsSandboxError off Windows or when Windows refuses.
def kill_on_close_job() -> int:
    from harness.platform.windows import windows_sandbox as ws

    api = ws._api()
    job = api.CreateJobObjectW(None, None)
    info = ws.limit_info(ws.Limits())
    try:
        api.SetInformationJobObject(job, ws.JobObjectExtendedLimitInformation,
                                    ctypes.byref(info), ctypes.sizeof(info))
    except BaseException:
        api.CloseHandle(job)
        raise
    return job


# Windows: puts ``proc`` (a subprocess.Popen of this process, still running) in ``job``
# (kill_on_close_job); what it starts from then on is in the job too.
# Errors: windows_sandbox.WindowsSandboxError when Windows refuses (the process has ended).
def join_job(job: int, proc) -> None:
    from harness.platform.windows import windows_sandbox as ws

    api = ws._api()
    handle = api.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, proc.pid)
    if not handle:
        raise ws.WindowsSandboxError(ctypes.get_last_error(), "OpenProcess failed")
    try:
        api.AssignProcessToJobObject(job, handle)
    finally:
        api.CloseHandle(handle)


# Windows: the creation flag that starts a process suspended, so it can be put in a job
# (join_job) before it starts anything that would otherwise be outside it; then resume_started.
CREATE_SUSPENDED = 0x00000004


# Windows: lets ``proc`` (started with CREATE_SUSPENDED) run, through the handle its Popen holds.
# Errors: OSError when Windows refuses.
def resume_started(proc) -> None:
    from harness.platform.windows import windows_process

    status = windows_process._api().nt.NtResumeProcess(int(proc._handle))
    if status < 0:
        raise OSError(f"the process could not be resumed (status {status & 0xFFFFFFFF:#x})")


# Windows: closes ``job`` (kill_on_close_job), ending every process still in it.
def close_job(job: int) -> None:
    from harness.platform.windows import windows_sandbox as ws

    with contextlib.suppress(OSError):
        ws._api().CloseHandle(job)


_PROCESS_TERMINATE, _PROCESS_SET_QUOTA = 0x0001, 0x0100


# Pins proc (a subprocess.Popen of this process) with a pidfd while it is still this process's
# child, running or ended but not reaped: only then is its pid surely its own.
# Returns: (the pidfd, which the caller closes, and the child's Identity), or None when it was
#   reaped already (its pid may be another process's now) or cannot be pinned.
# The start time is read after the pidfd is opened and before waitid shows the pinned process
# is still this process's child, so both refer to the child. Windows has no pidfd and needs
# none: a Popen holds its process's handle until it is reaped, so the pid cannot be reused
# meanwhile; None there, and the caller signals the Popen itself.
def pin_child(proc) -> tuple[int, Identity] | None:
    if sys.platform == "win32":
        return None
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


# Linux's pidfd_send_signal flag (6.9 and later) that signals the process group of the pidfd's
# process: that group itself, not whatever group has its number now.
PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2


# Returns: True when the process pinned by pidfd fd has ended (a pidfd is readable then),
#   waiting up to wait seconds. poll, not select: select cannot take a descriptor numbered
#   1024 or higher, which a long-running process has.
# Errors: OSError (EBADF) when fd is not open.
def _ended(fd: int, wait: float = 0) -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return windows_process.ended(fd, wait)
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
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
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        with contextlib.suppress(OSError):
            windows_process.signal_pin(fd, sig, group=True)
        return
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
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
        tree = Tree(root, pinned=True)
        tree.gather()
        if term:
            signal_group(fd, root.pid, signal.SIGTERM)
        end = time.monotonic() + grace
        while not _ended(fd) and time.monotonic() < end:
            tree.gather()            # what it starts while stopping, too
            _ended(fd, poll)
        tree.gather()
        signal_group(fd, root.pid, KILL)
        tree.kill()
        end = time.monotonic() + 5
        while tree.running() and time.monotonic() < end:
            time.sleep(poll)
    finally:
        os.close(fd)
    return True


def signal_pin(fd: int, sig: int) -> None:
    """Platform exit-observed signal; Linux retains the atomic pidfd operation."""
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
        macos_process.signal_pin(fd, sig)
    elif sys.platform == "win32":
        from harness.platform.windows import windows_process
        windows_process.signal_pin(fd, sig)
    else:
        signal.pidfd_send_signal(fd, sig)


def _pid_names() -> list[str]:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process
        return [str(pid) for pid in windows_process.pids()]
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process
        return [str(pid) for pid in macos_process.pids()]
    return os.listdir("/proc")


def _native_receipt(pid: int, token: str) -> bool:
    if not token:
        return False
    from harness.paths import state_dir
    path = state_dir() / "native-processes" / f"{int(pid)}.json"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd) as fh:
            # (Windows: no owner or mode bits; the state folder is the person's own.)
            if sys.platform != "win32" and (os.fstat(fh.fileno()).st_uid != os.getuid()
                                            or os.fstat(fh.fileno()).st_mode & 0o077):
                return False
            row = json.load(fh)
        st = proc_stat(pid)
        return bool(st and row.get("pid") == pid and row.get("start") == st["start"]
                    and row.get("boot") == boot_id() and row.get("token") == token)
    except (OSError,ValueError,TypeError):
        return False
