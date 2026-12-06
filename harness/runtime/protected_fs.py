# harness/runtime/protected_fs.py
# Purpose: Mounts the task's protected inputs read-only in every workspace inside a run's sandbox.
# Used by: harness.runtime.untrusted, harness.runtime.sandbox, harness.runtime.git_ops,
#   harness.agents.confined_tools, harness.review.snapshot, harness.documents.attachments,
#   harness.decide.completeness, harness.decide.criterion_checks, harness.delegation.workspaces,
#   harness.loop.measure, harness.specialists.engine, harness.specialists.runners.
# Ticket.protected_files (the run's list: harness.decide.protected) names inputs the
# task must not change. The path guard and the gate refuse changes by tool call and
# by diff; this module makes the refusal hold for any program: before a terminal,
# the file editor or a check starts in a workspace, the orchestrator (ensure) asks the
# sandbox supervisor's service (start_service, on the host) to mount each protected
# path there read-only, with the folders above it made mount points, and every other
# place in the sandbox that shows the same file the same way
# (harness.runtime.protect_mounts). Processes in the sandbox hold no capability in its
# mount namespace, so none can undo the mounts. The request goes over a 0600 Unix
# socket in the sandbox's private /tmp with a random key (HASKAP_PROTECT_KEY, one of
# harness.runtime.credentials' names, so subprocess_env strips it). The service only
# protects workspaces beneath the sandbox's writable places or /tmp, and only
# releases mounts it made. Outside the sandbox nothing is mounted (the path guard and
# the gate are all that protect). Inside, ensure raises ProtectionUnavailable rather
# than let a workspace start with its protected inputs writable.

from __future__ import annotations

import contextlib
import hmac
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

SOCKET_NAME = "haskap-protect.sock"
SOCKET_ENV = "HASKAP_PROTECT_SOCKET"
KEY_ENV = "HASKAP_PROTECT_KEY"
HELPER = Path(__file__).resolve().with_name("protect_mounts.py")
# Why a workspace was not protected: not beneath the sandbox's writable places.
NOT_OURS = "the workspace is not one of the sandbox's own places"   # = protect_mounts.NOT_OURS


# Raised inside the sandbox when the task's protected inputs could not be made read-only;
# the caller must not start anything in that workspace.
class ProtectionUnavailable(RuntimeError):
    pass


# --------------------------------------------------------------------------
# Inside the sandbox: the orchestrator's side
# --------------------------------------------------------------------------

_lock = threading.Lock()
# (workspace, protected entry) pairs made read-only in this process's sandbox,
# and the workspaces with mounts in them (to release before deleting one).
_DONE: set[tuple[str, str]] = set()
_ROOTS: set[str] = set()


# Whether this process runs inside the run sandbox (sandbox.MARKER is "1"). The marker
# is an environment variable, so this is not proof (sandbox.verify is).
def _in_sandbox() -> bool:
    from harness.runtime.sandbox import MARKER

    return os.environ.get(MARKER) == "1"


# Sends one request, with the key, to the supervisor's service and returns its JSON answer.
# Returns: The parsed answer, a JSON object.
# Errors: ProtectionUnavailable when HASKAP_PROTECT_SOCKET is not set; OSError (the
#   socket timeout included) from the exchange; ValueError for malformed JSON, an answer
#   that is not an object, or none (the service closed the connection without answering,
#   for example after an exception in its handler).
# The key comes from HASKAP_PROTECT_KEY or credentials.secret_for.
def _ask(msg: dict, timeout: float = 60.0) -> dict:
    path = os.environ.get(SOCKET_ENV)
    if not path:
        raise ProtectionUnavailable("the task's protected files could not be made read-only "
                                    "(this sandbox has no supervisor to do it); not starting")
    from harness.runtime.credentials import secret_for

    key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        f = s.makefile("rw", encoding="utf-8")
        f.write(json.dumps({**msg, "key": key}) + "\n")
        f.flush()
        line = f.readline()
    if not line.strip():
        raise ValueError("the service closed the connection without answering")
    answer = json.loads(line)
    if not isinstance(answer, dict):
        # ValueError, as ensure reads every unusable answer.
        raise ValueError("the service's answer is not a JSON object")  # noqa: TRY004
    return answer


# Makes the protected inputs read-only in each workspace of roots where they exist,
# before something starts writing there.
# Inputs: protected defaults to the run's list (harness.decide.protected.current()).
# Returns: The "<root>/<rel>" paths newly made read-only; [] when there is nothing to
#   do, outside the sandbox, or when every pair was done before.
# Errors: ProtectionUnavailable inside the sandbox when there is no service, it does not
#   answer (OSError, ValueError), a workspace is not one of the sandbox's places
#   (NOT_OURS), or the answer holds an error (a refused key, a mount failure).
# Side effects: Records done pairs and their workspaces in _DONE and _ROOTS. Pairs
#   skipped for any reason but "not there" (for example a path that leads outside its
#   workspace) are recorded as done and not asked again. An input created after the
#   call is not protected until ensure runs again.
def ensure(roots: Iterable[Path | str], protected: Iterable[str] | None = None) -> list[str]:
    if protected is None:
        from harness.checks import protected as registry

        protected = registry.current()
    entries = [str(p).strip().strip("/") for p in protected if str(p).strip().strip("/")]
    if not entries:
        return []
    if sys.platform == 'darwin':
        from harness.runtime import macos_seatbelt
        return macos_seatbelt.register_protected(roots, entries)
    with _lock:
        todo = []
        for root in dict.fromkeys(str(Path(r).resolve()) for r in roots if r):
            for rel in entries:
                if (root, rel) not in _DONE and os.path.lexists(os.path.join(root, rel)):
                    todo.append([root, rel])
        if not todo or not _in_sandbox():
            return []
        try:
            answer = _ask({"op": "protect", "items": todo})
        except (OSError, ValueError) as exc:
            raise ProtectionUnavailable("the task's protected files could not be made "
                                        f"read-only (the supervisor did not answer: {exc}); "
                                        "not starting") from exc
        for root, rel, _target in answer.get("protected") or []:
            _DONE.add((root, rel))
            _ROOTS.add(root)
        # A path that leads outside its workspace is not mounted over: a write
        # through it lands outside, where the agent's Landlock confinement
        # refuses it unless that place is writable for the agent too.
        for root, rel, why in answer.get("skipped") or []:
            if why == NOT_OURS:
                raise ProtectionUnavailable(
                    f"the task's protected files could not be made read-only in {root}: "
                    "it is not one of the run's own places; not starting")
            if why != "not there":
                _DONE.add((root, rel))
        if answer.get("error"):
            raise ProtectionUnavailable("the task's protected files could not be made "
                                        f"read-only ({answer['error']}); not starting")
        return [f"{root}/{rel}" for root, rel, _t in answer.get("protected") or []]


# Asks the service to unmount this process's protection mounts beneath path (a workspace
# about to be deleted: a mount point cannot be removed). A no-op outside the sandbox or
# when this process made none there.
# Side effects: Forgets the workspaces and pairs under path in _ROOTS and _DONE even when
#   the release fails (its errors are suppressed), so a later delete may still fail.
def release_under(path: Path | str) -> None:
    real = str(Path(path).resolve())
    if sys.platform == 'darwin':
        from harness.runtime import macos_seatbelt
        macos_seatbelt.release_protected(real)
        return
    with _lock:
        mine = [r for r in _ROOTS if r == real or r.startswith(real + "/")]
        if not mine or not _in_sandbox():
            return
        with contextlib.suppress(OSError, ValueError, ProtectionUnavailable):
            _ask({"op": "release", "root": real})
        for r in mine:
            _ROOTS.discard(r)
        for pair in [p for p in _DONE if p[0] in mine]:
            _DONE.discard(pair)


# Context manager yielding a new temporary directory (prefix as given) for a throwaway
# copy the candidate's code runs in (untrusted.run protects inputs there too).
# Side effects: On exit, releases its protection mounts and removes it, ignoring every
#   error: what cannot be removed stays in the temporary directory (the sandbox's
#   private /tmp inside the sandbox) and never fails the run.
@contextlib.contextmanager
def temporary_tree(prefix: str):
    import shutil
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield tmp
    finally:
        with contextlib.suppress(Exception):
            release_under(tmp)
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# Outside: the supervisor's service
# --------------------------------------------------------------------------

# Whether path is root or lies beneath it, compared as strings (no resolution).
def _beneath(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


# The supervisor's half, on the host: answers the orchestrator's requests on a Unix socket
# and runs protect_mounts.py in the sandbox whose init process pid() names.
# State: key (compared in constant time), allowed (the sandbox's writable places, as
# absolute host paths), mounts (every mount the helper reported making, so release only
# touches those) and owner (the workspace each was made for: a mount at another place
# that shows the same file lies outside it). Lifecycle: the constructor binds the socket and starts a daemon
# accept thread; stop closes and removes the socket. Requests run one at a time.
class Service:

    # Binds and listens on the socket at path (chmod 0600 after bind) and starts serving.
    # Inputs: pid returns the sandbox's init pid, or None/0 while it is not running.
    # Errors: OSError through bind (for example an existing file at path).
    def __init__(self, path: Path, key: str, pid: Callable[[], int | None],
                 allowed: Iterable[Path | str]):
        self.path, self.key, self.pid = Path(path), key, pid
        self.allowed = sorted({os.path.abspath(str(a)) for a in allowed})
        self.mounts: list[str] = []
        self.owner: dict[str, str] = {}
        self._run_lock = threading.Lock()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(16)
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True, name="haskap-protect-service").start()

    # Accept loop (daemon thread): one handler thread per connection; returns when the
    # socket is closed (accept raises OSError).
    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self._conns.add(conn):
                threading.Thread(target=self._conns.serving(self._one), args=(conn,),
                                 daemon=True).start()

    # Answers one connection: one JSON line in, one JSON line out, 60 s timeout.
    # A helper that does not finish in time, or a request answer cannot read (TypeError,
    # AttributeError), is answered with an error. On OSError or ValueError it closes the
    # connection without an answer, which the orchestrator also reads as a failure (ensure).
    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(60)
                f = conn.makefile("rw", encoding="utf-8")
                msg = json.loads(f.readline() or "{}")
                try:
                    out = self.answer(msg)
                except subprocess.TimeoutExpired:
                    out = {"error": "the mount helper did not finish in time"}
                except (TypeError, AttributeError) as exc:
                    out = {"error": f"malformed request ({type(exc).__name__})"}
                f.write(json.dumps(out) + "\n")
                f.flush()
            except (OSError, ValueError):
                return

    # Runs protect_mounts.py with -I -S against the sandbox's init pid, request on stdin.
    # Returns: The helper's JSON answer; {"error": ...} when the sandbox is not running,
    #   the output is not JSON, or it is empty.
    # Errors: subprocess.TimeoutExpired after 60 s (not caught here).
    # Side effects: Starts a process that mounts or unmounts inside the sandbox.
    def _helper(self, request: dict) -> dict:
        pid = self.pid()
        if not pid:
            return {"error": "the sandbox is not running"}
        # A process of its own: joining a namespace needs a single thread. Its
        # environment is the system PATH and nothing else (subprocess_env of
        # that alone: no credential, none of Haskap's tools).
        from harness.runtime.run_env import subprocess_env

        proc = subprocess.run([sys.executable, "-I", "-S", str(HELPER), str(pid)],
                              input=json.dumps(request), capture_output=True, text=True,
                              timeout=60, check=False,
                              env=subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False))
        try:
            return json.loads(proc.stdout or "{}") or {"error": proc.stderr.strip()[:300]}
        except ValueError:
            return {"error": (proc.stderr or proc.stdout).strip()[:300] or "no answer"}

    # Handles one request from the orchestrator; a wrong key is refused with an error.
    # protect: items whose workspace (as an absolute path, not resolved) is outside
    #   allowed are skipped as NOT_OURS; the rest go to the helper, which resolves and
    #   checks them again inside the sandbox; the mounts it reports are remembered.
    # release: unmounts only remembered mounts beneath root or made for a workspace beneath
#   it, and forgets those released.
    # Returns: The answer dict; {"error": "unknown request"} for another op.
    # Errors: subprocess.TimeoutExpired through _helper; TypeError or ValueError for
    #   items that are not pairs.
    def answer(self, msg: dict) -> dict:
        if not hmac.compare_digest(str(msg.get("key") or ""), self.key):
            return {"error": "refused: not this sandbox's orchestrator"}
        op = msg.get("op")
        with self._run_lock:
            if op == "protect":
                given = [[str(r), str(p)] for r, p in (msg.get("items") or [])]
                items = [i for i in given
                         if any(_beneath(os.path.abspath(i[0]), a) for a in self.allowed)]
                elsewhere = [[*i, NOT_OURS] for i in given if i not in items]
                if not items:
                    return {"protected": [], "skipped": elsewhere, "mounts": []}
                out = self._helper({"op": "protect", "allowed": self.allowed, "items": items})
                self.mounts += [str(m) for m in out.get("mounts") or []]
                self.owner.update({str(m): os.path.abspath(str(r))
                                   for m, r in out.get("owners") or []})
                return {**out, "skipped": [*(out.get("skipped") or []), *elsewhere]}
            if op == "release":
                root = os.path.abspath(str(msg.get("root") or "/"))
                mine = [m for m in self.mounts
                        if _beneath(m, root) or _beneath(self.owner.get(m) or "", root)]
                if not mine:
                    return {"released": [], "left": []}
                out = self._helper({"op": "release", "mounts": mine})
                gone = set(out.get("released") or [])
                self.mounts = [m for m in self.mounts if m not in gone]
                for m in gone:
                    self.owner.pop(m, None)
                return out
        return {"error": "unknown request"}

    # Shuts the socket down and closes it (ending the accept loop), removes its file and ends
    # the connections still open (harness.runtime.served); errors ignored.
    def stop(self) -> None:
        from harness.runtime import served

        served.close(self.sock)
        with contextlib.suppress(OSError):
            self.path.unlink()
        self._conns.end()


# Starts the protection service for one sandbox with a fresh random key.
# Inputs: private_tmp is the host path of the sandbox's /tmp (the socket goes there);
#   allowed are the sandbox's writable places; "/tmp" is added.
# Returns: The environment for the sandboxed command (HASKAP_PROTECT_SOCKET as seen
#   inside, HASKAP_PROTECT_KEY) and the service's stop function.
# Side effects: Creates the socket and its serving thread.
def start_service(private_tmp: Path, pid: Callable[[], int | None],
                  allowed: Iterable[Path | str]) -> tuple[dict[str, str], Callable[[], None]]:
    import secrets

    key = secrets.token_urlsafe(32)
    # The sandbox's private /tmp is its own too (a check may run in a tree there).
    svc = Service(Path(private_tmp) / SOCKET_NAME, key, pid, [*allowed, "/tmp"])
    return {SOCKET_ENV: "/tmp/" + SOCKET_NAME, KEY_ENV: key}, svc.stop
