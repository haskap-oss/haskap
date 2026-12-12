# adapters/_shared/injail/limit_watch.py
# Purpose: Ends an orchestrator's agents when the run has made more model requests than it may,
#   as Haskap counts them outside the jail (harness.entries.meter_service, which every Claude
#   Code session of it reports to): its program watches the count, so it stops its agents, keeps
#   what they made and says why, before Haskap stops the whole jail (LaunchPlan.meter_grace_s).
#   Watching changes nothing in the count, and Haskap's own stop does not depend on it.
# Used by: adapters/bernstein_adapter/shim, adapters/ralph_orchestrator_adapter/shim. Standard
#   library only.

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

EVERY = 0.25


# Returns: The meter's answer to a read ({} when it cannot be reached).
def total(sock: str) -> dict:
    try:
        with unix_client.connect(sock, 10) as s:
            s.sendall(b'{"op": "total"}\n')
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data or b"{}")
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Watches the count at ``sock`` ("" for no limit: never hit) and calls ``stop()`` once it is
# over the run's limit. ``hit`` says it was; ``why`` in words.
class Watch:

    def __init__(self, sock: str, stop) -> None:
        self.sock, self.stop = sock, stop
        self.hit = threading.Event()
        self.why = ""
        self._ended = threading.Event()
        if sock:
            threading.Thread(target=self._run, daemon=True, name="limit-watch").start()

    def _run(self) -> None:
        while not self._ended.wait(EVERY):
            got = total(self.sock)
            if not got.get("over"):
                continue
            self.why = (f"stopped: its agents made more than the {got.get('bound')} model "
                        "requests this run allows (counted by Haskap)")
            self.hit.set()
            # Until it is closed: one that was just being started is ended too.
            while not self._ended.is_set():
                with contextlib.suppress(Exception):
                    self.stop()
                self._ended.wait(EVERY)
            return

    def close(self) -> None:
        self._ended.set()


# Sends ``sig`` to process ``pid`` and its group (when the group is not this program's own).
def _send(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        group = os.getpgid(pid)
        if group != os.getpgid(0):
            os.killpg(group, sig)
        else:
            os.kill(pid, sig)


# Returns: Whether ``pid`` still runs (one that ended and waits to be reaped does not).
def _runs(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


# Ends every process of ``pids`` and its group at once: all asked, then, when ``grace`` seconds
# have passed, killed. A group outlives its first process: it is killed whatever that one did.
def end(*pids: int, grace: float = 3.0) -> None:
    groups = []
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            groups.append(os.getpgid(pid))
        _send(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(_runs(p) for p in pids):
        time.sleep(0.05)
    for pid in pids:
        _send(pid, signal.SIGKILL)
    for group in set(groups) - {os.getpgid(0)}:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


# Returns: The processes of this jail that run ``program`` (an agent's own binary), however they
#   were started: an agent still being started, a retry or a resumed session too.
def running(program: str) -> list:
    want = os.path.realpath(program)
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != os.getpid():
            with contextlib.suppress(OSError):
                if os.path.realpath(f"/proc/{d}/exe") == want and _runs(int(d)):
                    out.append(int(d))
    return out


# Runs ``argv`` as subprocess.run does (``kw`` its Popen arguments), ended at ``timeout`` seconds
# or when ``sock``'s count is over the run's limit.
# Returns: (its exit status, "timeout" or "limit", why it was stopped at the limit or "").
def run(argv: list, sock: str, timeout: float, **kw) -> tuple:
    proc = subprocess.Popen(argv, start_new_session=True, **kw)
    ended = threading.Event()

    def stop() -> None:
        # (One that had just ended by itself was not stopped.)
        if proc.poll() is None:
            ended.set()
            end(proc.pid)

    watch = Watch(sock, stop)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        end(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        code = "timeout"
    finally:
        watch.close()
    return ("limit", watch.why) if ended.is_set() else (code, "")
