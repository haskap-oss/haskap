# harness/runtime/macos_exec.py
# Purpose: The scoped host-side child executor for Darwin's non-nestable Seatbelt: a fresh, narrowed policy per launched target.
# Used by: harness.agents.confined_terminal, harness.runtime.confine, harness.runtime.confine_check, harness.runtime.macos_sandbox.

"""Scoped host-side child executor for Darwin's non-nestable Seatbelt.

The trusted outer supervisor owns this server outside its worker's sandbox.
Only the worker can read its private authorization file. A child tool receives
neither that file nor its key. Every launched target still gets a fresh native
Seatbelt policy, built here and narrowed to this run's declared filesystem.
The stdlib-only client relays streams; it cannot execute a target locally.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import importlib.util
import json
import os
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

AUTH_ENV = "HASKAP_MACOS_EXEC_AUTH"
# Headless Chrome under a leased worker UID was never run: the worker cannot read the
# owner-installed Chrome bundle and the Chrome grants were measured for the owner UID only.
WORKER_CHROME = "headless Chrome is not verified under a worker identity"
MAX_LINE = 1024 * 1024
HERE = Path(__file__).resolve()


def sibling(name):
    spec = importlib.util.spec_from_file_location(
        "_haskap_native_" + name, HERE.with_name(name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def authorization():
    path = os.environ.get(AUTH_ENV, "")
    if not path:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as file:
        st = os.fstat(file.fileno())
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("native executor authorization has unsafe permissions")
        record = json.load(file)
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("key"), str)
        or not record.get("socket")
    ):
        raise ValueError("invalid native executor authorization")
    return record


def ask(body):
    auth = authorization()
    if auth is None:
        raise ValueError("native executor is not present")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(30)
        sock.connect(auth["socket"])
        with sock.makefile("rwb") as file:
            file.write(json.dumps({**body, "key": auth["key"]}).encode() + b"\n")
            file.flush()
            return json.loads(file.readline(MAX_LINE))


# chrome (True or "webgl"): the broker's Chrome tool policy controls
# (macos_seatbelt.chrome_probe) instead.
def probe(chrome=False):
    try:
        result = ask({"action": "probe", **({"chrome": chrome} if chrome else {})})
        return result.get("summary", ""), result.get(
            "problems", ["native executor did not attest its boundary"]
        )
    except (OSError, ValueError, TypeError):
        return "", ["the native child executor could not be reached"]


def command(
    argv,
    writable,
    *,
    readable=(),
    hidden=(),
    net="none",
    proxy="",
    indexes=(),
    app=(),
    parent=0,
    protected=(),
    chrome=False,
):
    auth = authorization()
    if auth is None:
        return None
    confine = sibling("confine")
    env = confine.untrusted_environment(os.environ)
    if net == "registries":
        env.update({name: proxy for name in confine.PROXY_ENV})
        env.update(NO_PROXY=confine.NO_PROXY, no_proxy=confine.NO_PROXY)
    body = {
        "key": auth["key"],
        "action": "run",
        "argv": list(map(str, argv)),
        "writable": list(map(str, writable)),
        "readable": list(map(str, readable)),
        "hidden": list(map(str, hidden)),
        "protected": list(map(str, protected)),
        "net": net,
        "proxy": proxy,
        "indexes": list(indexes),
        "app": list(app),
        "chrome": chrome if chrome == "webgl" else bool(chrome),
        "cwd": os.getcwd(),
        "env": env,
    }
    place = Path(os.environ[AUTH_ENV]).parent / "requests"
    place.mkdir(mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="exec-", suffix=".json", dir=place)
    with os.fdopen(fd, "w") as file:
        json.dump({**body, "socket": auth["socket"]}, file)
    return [sys.executable, "-I", "-S", str(HERE), "--client", path]


class Service:
    # Owner-UID execution unless a worker lease is supplied.
    worker = None
    # With a lease: the staged copies of this run's trees (macos_staging.Workspace),
    # the worker-readable system places, and what the final return reported.
    staging = None
    worker_defaults = None
    staging_problems = ()

    def __init__(
        self,
        private,
        *,
        readable,
        writable,
        hidden=(),
        denied=(),
        registry_proxy="",
        approved_indexes=(),
        approved_app=(),
        worker=None,
    ):
        # worker: a macos_worker.Lease. Each target then runs as that slot's
        # worker UID under the same fresh per-tool Seatbelt policy, and every
        # grant must be staged beneath the lease's work root.
        self.worker = worker
        self.private = Path(private)
        self.allowed_read = [Path(p).resolve() for p in [*readable, *writable]]
        self.allowed_write = [Path(p).resolve() for p in writable]
        self.hidden = list(hidden)
        self.denied = list(denied)
        seatbelt = sibling("macos_seatbelt")
        self.registry_proxy = (
            seatbelt._endpoint(registry_proxy, url=True) if registry_proxy else ""
        )
        self.approved_indexes = frozenset(
            seatbelt._endpoint(x) for x in approved_indexes
        )
        self.approved_app = frozenset(seatbelt._endpoint(x) for x in approved_app)
        self.key = secrets.token_urlsafe(32)
        self.path = self.private / "native-exec.sock"
        self.auth = self.private / "native-exec.json"
        # A plain refusal where ``private`` is too deep for the socket's path on macOS.
        sibling("socket_path").check_mac(self.path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(16)
        self.sock.settimeout(0.5)
        fd = os.open(self.auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as file:
            json.dump({"key": self.key, "socket": str(self.path)}, file)
        self.children = set()
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.slots = threading.BoundedSemaphore(16)
        self.jobs = {}
        self.handlers = set()
        if worker is not None:
            # Workspace staging: a worker UID cannot reach the owner's real
            # paths, so every authorised tree is copied into the lease's run
            # root and changes return validated (harness.runtime.macos_staging).
            # The broker's own key, socket, requests and proofs and the run's
            # credential denials are never copied.
            staging = sibling("macos_staging")
            system, owner_only = staging.split_defaults(seatbelt.default_readable())
            self.worker_defaults = system
            self.staging = staging.Workspace(
                Path(worker.work) / "stage",
                exclude=[
                    *self.denied,
                    self.auth,
                    self.path,
                    self.private / "requests",
                    self.private / "tool-proofs",
                ],
                system=system,
                runtime_roots=owner_only,
            )
        self.server_thread = threading.Thread(
            target=self.serve, daemon=True, name="native-execution-broker"
        )
        self.server_thread.start()

    @property
    def environment(self):
        return {AUTH_ENV: str(self.auth)}

    def close(self):
        # Spawn and registration share this lock: close cannot overlook a
        # process which is waiting to attest, or admit a process after stopping.
        with self.lock:
            self.stopped.set()
            children = list(self.children)
            handlers = list(self.handlers)
        self.sock.close()
        for proc in children:
            with contextlib.suppress(OSError):
                proc.terminate()
        for proc in children:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=3)
        if threading.current_thread() is not self.server_thread:
            self.server_thread.join(timeout=1)
        for thread in handlers:
            if threading.current_thread() is not thread:
                thread.join(timeout=1)
        if self.staging is not None:
            # After every tool ended: the final validated return, then the
            # staged copies are removed before the lease is released.
            self.staging_problems = self.staging.close()
        self.path.unlink(missing_ok=True)
        self.auth.unlink(missing_ok=True)

    def serve(self):
        while not self.stopped.is_set():
            try:
                connection, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            thread = threading.Thread(
                target=self.handle, args=(connection,), daemon=True
            )
            with self.lock:
                if self.stopped.is_set():
                    connection.close()
                    return
                self.handlers.add(thread)
                thread.start()

    @staticmethod
    def under(path, roots):
        return any(path == root or path.is_relative_to(root) for root in roots)

    def validate(self, body, *, probe_read=None, probe_deny=None):
        """Owner-UID launch: the supervisor argv, environment and cwd."""
        argv, writes, options, env, cwd = self._checked(
            body, probe_read=probe_read, probe_deny=probe_deny
        )
        return sibling("macos_seatbelt").command(argv, writes, **options), env, cwd

    def validate_worker(self, body, *, probe_read=None, probe_deny=None, jobs=None):
        """Worker-UID launch: the identical per-tool policy, target argv, env, cwd.

        A slot UID can reach only its lease's run root and worker-readable
        system places. The request is first authorised against this run's
        grants on the owner's real paths (``_checked``, unchanged). With
        staging, those paths are then replaced by their staged copies; without
        it, any grant outside the run root is refused. ``jobs`` (a list)
        receives the staging job, which the caller must ``finish``.
        """
        if self.worker is None:
            raise ValueError("native executor has no worker lease")
        argv, writes, options, env, cwd = self._checked(
            body, probe_read=probe_read, probe_deny=probe_deny
        )
        if options.get("chrome"):
            raise ValueError(WORKER_CHROME)
        seatbelt = sibling("macos_seatbelt")
        system = self.worker_defaults
        if system is None:
            system = sibling("macos_staging").split_defaults(seatbelt.default_readable())[0]
        job = None
        if self.staging is not None:
            job, argv, staged_writes, readable, hidden, protected, env, cwd = (
                self.staging.prepare(
                    argv=argv,
                    writes=[str(p) for p in writes],
                    readable=[str(p) for p in options["readable"]],
                    hidden=[str(p) for p in options["hidden"]],
                    protected=[str(p) for p in options["protected"]],
                    env=env,
                    cwd=cwd,
                    run_root=self.worker.root,
                )
            )
            writes = [Path(p) for p in staged_writes]
            options.update(readable=readable, hidden=hidden, protected=protected)
        try:
            run = [Path(self.worker.root).resolve()]
            defaults = [Path(p) for p in system]
            if any(not self.under(Path(p).resolve(), run) for p in writes) or any(
                not self.under(Path(p).resolve(), [*run, *defaults])
                for p in [cwd, *options["readable"], *options["protected"]]
            ):
                raise ValueError("native worker grants must be staged in the worker run")
            # The root-owned attestation script itself, read-only (not its folder).
            options["readable"] = [*options["readable"], Path(self.worker.tool_probe)]
            policy = seatbelt.profile(writes, defaults=system, **options)
        except BaseException:
            if job is not None:
                with contextlib.suppress(OSError, ValueError):
                    self.staging.finish(job)
            raise
        if jobs is not None:
            jobs.append(job)
        elif job is not None:
            self.staging.finish(job)
        return policy, argv, env, cwd

    def _checked(self, body, *, probe_read=None, probe_deny=None):
        argv = body.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or len(argv) > 512
            or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
        ):
            raise ValueError("invalid native command")
        if sum(map(len, argv)) > 262144:
            raise ValueError("native command is too large")
        for field in ("writable", "readable", "hidden", "protected"):
            if not isinstance(body.get(field), list) or len(body[field]) > 1024:
                raise ValueError("invalid native path scope")
            if not all(
                isinstance(p, str) and os.path.isabs(p) and "\0" not in p
                for p in body[field]
            ):
                raise ValueError("invalid native path")
        writes = [Path(p).resolve() for p in body["writable"]]
        reads = [Path(p).resolve() for p in body["readable"]]
        if any(not self.under(p, self.allowed_write) for p in writes):
            raise ValueError("native write scope exceeds this run")
        seatbelt = sibling("macos_seatbelt")
        defaults = [Path(p) for p in seatbelt.default_readable()]
        if any(not self.under(p, [*self.allowed_read, *defaults]) for p in reads):
            raise ValueError("native read scope exceeds this run")
        cwd = Path(body.get("cwd", "")).resolve()
        if not self.under(cwd, [*self.allowed_read, *defaults]):
            raise ValueError("native cwd is outside this run")
        if body.get("net") not in ("none", "registries", "app"):
            raise ValueError("native network mode is unavailable")
        for field in ("indexes", "app"):
            values = body.get(field, ())
            if (
                not isinstance(values, (tuple, list))
                or len(values) > 128
                or not all(isinstance(x, str) for x in values)
            ):
                raise ValueError("invalid native network endpoints")
        requested_indexes = {seatbelt._endpoint(x) for x in body.get("indexes", ())}
        requested_app = {seatbelt._endpoint(x) for x in body.get("app", ())}
        if not requested_indexes.issubset(self.approved_indexes):
            raise ValueError("native index endpoint is not approved for this run")
        if not requested_app.issubset(self.approved_app):
            raise ValueError("native app endpoint is not approved for this run")
        if body["net"] == "none" and (
            body.get("proxy") or requested_indexes or requested_app
        ):
            raise ValueError("no-network request contains network endpoints")
        if body["net"] == "registries":
            requested_proxy = seatbelt._endpoint(body.get("proxy", ""), url=True)
            if not self.registry_proxy or requested_proxy != self.registry_proxy:
                raise ValueError("native registry proxy is not approved for this run")
            if requested_app:
                raise ValueError("registry request contains app endpoints")
        if body["net"] == "app" and (
            body.get("proxy") or requested_indexes or not requested_app
        ):
            raise ValueError("invalid app network request")
        chrome = body.get("chrome", False)
        if chrome not in (False, True, "webgl") or type(chrome) not in (bool, str):
            raise ValueError("invalid native Chrome grant")
        env = body.get("env")
        if not isinstance(env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            raise ValueError("invalid native environment")
        confine = sibling("confine")
        env = confine.untrusted_environment(env)
        if body["net"] == "registries":
            seatbelt._endpoint(body["proxy"], url=True)
            env.update({name: body["proxy"] for name in confine.PROXY_ENV})
            env.update(NO_PROXY=confine.NO_PROXY, no_proxy=confine.NO_PROXY)
        options = {
            "readable": [*reads, *([probe_read] if probe_read else [])],
            "hidden": [*self.hidden, *body["hidden"]],
            "net": body["net"],
            "proxy": body.get("proxy", ""),
            "indexes": body.get("indexes", ()),
            "app": body.get("app", ()),
            "protected": body["protected"],
            "chrome": chrome,
            "denied": [
                *self.denied,
                self.auth,
                self.path,
                self.private / "requests",
                *([probe_deny] if probe_deny else []),
            ],
        }
        return argv, writes, options, env, str(cwd)

    def handle(self, connection):
        proc = None
        acquired = False
        # The staging job of a worker tool (macos_staging): synced before each
        # output chunk is relayed and finished after the tool ends.
        jobs = []
        refused = []
        write_lock = threading.Lock()
        file = None

        def send(body):
            with write_lock:
                connection.sendall(json.dumps(body).encode() + b"\n")

        try:
            connection.settimeout(30)
            file = connection.makefile("rwb", buffering=0)
            line = file.readline(MAX_LINE + 1)
            if len(line) > MAX_LINE:
                raise ValueError("oversized native request")
            body = json.loads(line)
            if not isinstance(body, dict) or not hmac.compare_digest(
                str(body.pop("key", "")), self.key
            ):
                raise ValueError("native executor authorization refused")
            if body.get("action") == "probe" and body.get("chrome") in (True, "webgl"):
                if self.worker is not None:
                    summary, problems = "", [WORKER_CHROME]
                else:
                    summary, problems = sibling("macos_seatbelt").chrome_probe(
                        webgl=body["chrome"] == "webgl")
                send({"summary": summary, "problems": problems})
                return
            if body.get("action") == "probe":
                if self.worker is not None:
                    # The same kernel controls, as this run's worker UID.
                    from harness.runtime import macos_worker

                    summary, problems = macos_worker.run_slot_controls(self.worker)
                else:
                    summary, problems = sibling("macos_seatbelt").probe()
                send({"summary": summary, "problems": problems})
                return
            if body.get("action") == "status":
                with self.lock:
                    record = self.jobs.get(body.get("id"))
                send(
                    {
                        "ready": bool(
                            record
                            and record["verified"]
                            and record["process"].poll() is None
                        )
                    }
                )
                return
            if body.get("action") != "run":
                raise ValueError("unknown native operation")
            acquired = self.slots.acquire(False)
            if not acquired or self.stopped.is_set():
                raise ValueError("native executor is busy or stopping")
            ident = secrets.token_hex(16)
            if self.worker is not None:
                # The slot UID must be able to read its proof; the owner's
                # private directory stays unreachable for it.
                proof = Path(self.worker.proofs) / ident
            else:
                proof = self.private / "tool-proofs" / ident
            proof.mkdir(parents=True, mode=0o700)
            value = secrets.token_hex(24)
            readonly, denied = proof / "readonly", proof / "denied"
            readonly.write_text(value)
            denied.write_text(value)
            read_fd, write_fd = os.pipe()
            try:
                if self.worker is not None:
                    proc = self._launch_worker(
                        body, ident, readonly, denied, value, write_fd, jobs
                    )
                else:
                    proc = self._launch_owner(
                        body, ident, readonly, denied, value, write_fd
                    )
            except BaseException:
                os.close(read_fd)
                raise
            finally:
                os.close(write_fd)
            try:
                if not select.select([read_fd], [], [], 10)[0]:
                    raise ValueError("native tool did not attest confinement")
                attestation = json.loads(os.read(read_fd, 4096))
            finally:
                os.close(read_fd)
            if (
                attestation.get("nonce") != ident
                or attestation.get("verified") is not True
            ):
                raise ValueError("native tool confinement was not verified")
            with self.lock:
                if self.stopped.is_set() or proc.poll() is not None:
                    raise ValueError("native executor stopped before tool readiness")
                self.jobs[ident] = {"process": proc, "verified": True}
                send({"ready": True, "id": ident})
            connection.settimeout(None)

            def read_input():
                try:
                    while True:
                        raw = file.readline(MAX_LINE + 1)
                        if not raw or len(raw) > MAX_LINE:
                            if proc.poll() is None:
                                proc.terminate()
                            return
                        item = json.loads(raw)
                        if "stdin" in item:
                            proc.stdin.write(
                                base64.b64decode(item["stdin"], validate=True)
                            )
                            proc.stdin.flush()
                        elif item.get("eof"):
                            proc.stdin.close()
                        elif item.get("signal") in (
                            signal.SIGINT,
                            signal.SIGTERM,
                            signal.SIGHUP,
                        ):
                            proc.send_signal(item["signal"])
                except (OSError, ValueError):
                    if proc.poll() is None:
                        with contextlib.suppress(OSError):
                            proc.terminate()

            threading.Thread(target=read_input, daemon=True).start()

            def drain(pipe, field):
                try:
                    while chunk := os.read(pipe.fileno(), 32768):
                        if jobs and jobs[0] is not None:
                            # What the owner side reads after this output
                            # already holds the tool's validated changes.
                            try:
                                self.staging.sync(jobs[0])
                            except (OSError, ValueError) as error:
                                refused.append(error)
                                with contextlib.suppress(OSError):
                                    proc.kill()
                                return
                        send({field: base64.b64encode(chunk).decode()})
                except OSError:
                    pass

            threads = [
                threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
                threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True),
            ]
            for thread in threads:
                thread.start()
            code = proc.wait()
            for thread in threads:
                thread.join(timeout=5)
            if jobs and jobs[0] is not None:
                job, jobs[0] = jobs[0], None
                try:
                    self.staging.finish(job)
                except (OSError, ValueError) as error:
                    refused.append(error)
            if refused:
                error = refused[0]
                why = str(error) if type(error).__name__ == "StagingError" else type(error).__name__
                send({"error": "Native execution refused: staged results were not returned: " + why})
                return
            send({"exit": code})
        except (OSError, ValueError, TypeError, KeyError) as error:
            if file is not None:
                with contextlib.suppress(OSError):
                    # Staging refusals carry a fixed reason (never a path),
                    # e.g. why a venv cannot run in a worker slot.
                    why = (str(error) if type(error).__name__ == "StagingError"
                           else type(error).__name__)
                    send({"error": "Native execution refused: " + why})
        finally:
            if proc is not None:
                if proc.poll() is None:
                    with contextlib.suppress(OSError):
                        proc.terminate()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=3)
                    if proc.poll() is None:
                        with contextlib.suppress(OSError):
                            proc.kill()
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            proc.wait(timeout=3)
                with self.lock:
                    self.children.discard(proc)
                    self.jobs = {
                        key: value
                        for key, value in self.jobs.items()
                        if value["process"] is not proc
                    }
            if jobs and jobs[0] is not None:
                with contextlib.suppress(OSError, ValueError):
                    self.staging.finish(jobs[0])
                jobs[0] = None
            if proc is not None:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        with contextlib.suppress(OSError):
                            pipe.close()
            if acquired:
                self.slots.release()
            with self.lock:
                self.handlers.discard(threading.current_thread())
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            if file is not None:
                file.close()
            connection.close()

    def _launch_owner(self, body, ident, readonly, denied, value, write_fd):
        argv, env, cwd = self.validate(body, probe_read=readonly, probe_deny=denied)
        separator = argv.index("--")
        argv = [
            *argv[: separator + 1],
            sys.executable,
            "-I",
            "-S",
            str(HERE.with_name("macos_tool_probe.py")),
            str(write_fd),
            ident,
            str(readonly),
            str(denied),
            value,
            "--",
            *argv[separator + 1 :],
        ]
        with self.lock:
            if self.stopped.is_set():
                raise ValueError("native executor is stopping")
            proc = subprocess.Popen(
                argv,
                env=env,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(write_fd,),
            )
            self.children.add(proc)
        return proc

    def _launch_worker(self, body, ident, readonly, denied, value, write_fd, jobs=None):
        """Run the attested target as the leased slot UID, never the owner.

        The launcher applies this exact per-tool policy with sandbox-exec as
        the worker UID; the root-owned copy of macos_tool_probe.py attests its
        denials over the passed pipe before the target is executed.
        """
        from harness.runtime import macos_worker

        jobs = [] if jobs is None else jobs
        policy, argv, env, cwd = self.validate_worker(
            body, probe_read=readonly, probe_deny=denied, jobs=jobs
        )
        argv = [
            self.worker.python,
            "-I",
            "-S",
            self.worker.tool_probe,
            macos_worker.FD_TOKEN.format(0),
            ident,
            str(readonly),
            str(denied),
            value,
            "--",
            *argv,
        ]
        pipes = [os.pipe() for _ in range(3)]
        child = (pipes[0][0], pipes[1][1], pipes[2][1])
        owner = (
            os.fdopen(pipes[0][1], "wb"),
            os.fdopen(pipes[1][0], "rb"),
            os.fdopen(pipes[2][0], "rb"),
        )
        try:
            with self.lock:
                if self.stopped.is_set():
                    raise ValueError("native executor is stopping")
                proc = self.worker.launch(
                    argv,
                    policy,
                    env=env,
                    cwd=cwd,
                    stdin=child[0],
                    stdout=child[1],
                    stderr=child[2],
                    extra_fds=(write_fd,),
                    owner_pipes=owner,
                )
                self.children.add(proc)
        except BaseException:
            for pipe in owner:
                pipe.close()
            raise
        finally:
            for fd in child:
                os.close(fd)
        return proc


def client(path):
    request = Path(path)
    fd = os.open(request, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as file:
        st = os.fstat(file.fileno())
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return 126
        body = json.load(file)
    request.unlink()
    body["cwd"] = os.getcwd()
    confine = sibling("confine")
    body["env"] = confine.untrusted_environment(os.environ)
    target = body.pop("socket")
    lock = threading.Lock()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(target)
        with sock.makefile("rwb", buffering=0) as file:

            def send(data):
                with lock:
                    sock.sendall(json.dumps(data).encode() + b"\n")

            send(body)

            def input_thread():
                try:
                    while chunk := os.read(0, 32768):
                        send({"stdin": base64.b64encode(chunk).decode()})
                    send({"eof": True})
                except OSError:
                    pass

            threading.Thread(target=input_thread, daemon=True).start()
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, lambda value, _frame: send({"signal": value}))
            try:
                for line in file:
                    record = json.loads(line)
                    if record.get("ready"):
                        ready = request.with_suffix(".ready")
                        fd = os.open(
                            ready,
                            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                            0o600,
                        )
                        with os.fdopen(fd, "w") as output:
                            json.dump({"id": record["id"]}, output)
                    for field, out in (
                        ("out", sys.stdout.buffer),
                        ("err", sys.stderr.buffer),
                    ):
                        if field in record:
                            out.write(base64.b64decode(record[field], validate=True))
                            out.flush()
                    if "exit" in record:
                        return (
                            record["exit"]
                            if record["exit"] >= 0
                            else 128 - record["exit"]
                        )
                    if record.get("error"):
                        print(record["error"], file=sys.stderr)
                        return 126
            finally:
                request.with_suffix(".ready").unlink(missing_ok=True)
    return 126


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--client":
        raise SystemExit(client(sys.argv[2]))
    raise SystemExit(126)


def session_problems(pid):
    mp = sibling("macos_process")
    arguments, _ = mp.args_environment(pid)
    names = [os.fsdecode(arg) for arg in arguments]
    if str(HERE) not in names or "--client" not in names:
        return ["the native terminal is not the fixed execution client"]
    try:
        request = Path(names[names.index("--client") + 1])
    except (ValueError, IndexError):
        return ["native terminal request is missing"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            fd = os.open(request.with_suffix(".ready"), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as file:
                record = json.load(file)
            if ask({"action": "status", "id": record["id"]}).get("ready") is True:
                return []
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.05)
    return ["the host executor did not verify the actual terminal sandbox"]
