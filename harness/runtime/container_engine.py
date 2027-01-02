# harness/runtime/container_engine.py
# Purpose: A rootless, Haskap-controlled container engine for an entry that starts containers
#   of its own (Strix, usestrix/strix, which drives a Docker daemon through docker-py): a
#   subset of the Docker Engine HTTP API, served by Haskap over a Unix socket the entry's
#   jail sees as its Docker socket (DOCKER_HOST=unix:///run/haskap-docker.sock). Every
#   container the entry asks for is itself one of Haskap's container sandboxes:
#   * its image is pinned (only an image whose ref is on the run's allow-list, pulled by
#     digest and checked layer by layer: harness.runtime.container); an unpinned image, or a
#     pull of one, is refused;
#   * it runs as the root of its own bubblewrap jail, an overlay thrown away when it stops;
#   * it has no network of its own but the run's single way out (the model proxy relay or an
#     allow-list gate, bound in behind the in-jail forwarder); the entry's own request to add
#     capabilities, host networking or extra hosts is dropped, not honoured;
#   * a folder or file the entry asks to have mounted in it is given only when it is in the
#     entry's own places (its jail's), no more writable than there and with the same covers;
#   * every command the entry runs in it (docker exec) is checked by Haskap's risk check
#     before it runs, the same check as every entry's;
#   * it is held to a memory limit (harness.runtime.memory_limit);
#   * it is torn down when the run ends, whatever the entry did.
#   A container here is a persistent writable overlay over its pinned image, mounted once
#   (harness.runtime.container_mount), not a long-lived process: each ``docker exec`` runs one
#   checked command in a fresh bubblewrap jail on that overlay, so writes persist across execs,
#   commands that run at once see each other's, and the entry can exec into a "running"
#   container as it would a real one.
#   On a machine (harness.entries.remote) the same engine runs there, started by the machine's
#   agent (harness.entries.remote_agent) before the run's jail: its pinned images pulled there
#   by digest into the entry's own image store (kept between its runs), its containers' way
#   out and every exec's check the run's tunnels home, each exec in a systemd user scope there.
# Used by: harness.entries.run / broker for an entry whose manifest declares the engine
#   (sandbox.needs "container-engine"), and for a skill pack whose programs run on pinned
#   images (pack.container_tools: its host asks through adapters/_shared/injail/
#   container_tool.py, its containers given no network and only its host's own writable
#   places); tests/entries/test_container_engine.py, tests/entries/test_pack_containers.py.
#
# This serves only what Strix v1.7.1 (docker-py 7.1.0, openai-agents 0.19.0) calls: GET
# /version and /_ping; GET /images/<ref>/json and POST /images/create (pinned only);
# POST /containers/create, /start, /kill, DELETE; GET /containers/<id>/json; the exec API
# (/containers/<id>/exec, /exec/<id>/start with the hijacked multiplexed stream,
# /exec/<id>/json); and PUT//GET /containers/<id>/archive. Anything else answers 501.

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import tarfile
import threading
import uuid
from dataclasses import dataclass, field
from http.client import responses as HTTP_REASONS
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from harness.runtime import (
    container,
    container_files,
    container_mount,
    jail,
    jail_tie,
    memory_limit,
    sock_compat,
)

# The API version Haskap reports; docker-py uses it verbatim as the path prefix. 1.44 is new
# enough for Mounts (>= 1.30) and exec WorkingDir (>= 1.35) that Strix sends.
API_VERSION = "1.44"
# The entry's own container command (Strix sends "tail -f /dev/null") is ignored: a container
# here is a persistent overlay, not a keep-alive process; each ``docker exec`` runs on it.
MAX_BODY = 64 * 1024 * 1024
# The request head's bounds: one line (the request line, a header, a chunk size, a
# trailer), the whole head, and how many header/trailer lines. docker-py's are a
# few hundred bytes; these only refuse a client filling this process's memory a
# line at a time.
MAX_HEAD_LINE = 64 * 1024
MAX_HEAD = 256 * 1024
MAX_HEAD_LINES = 100
# How long a connection may sit idle between (or inside) requests before it is
# dropped, and how many connections are served at once (a thread each): the entry
# behind this socket is jailed code, and neither its silence nor its connection
# count may hold this process without bound. An exec's hijacked stream is exempt
# from the idle bound (a command may print nothing for as long as it runs):
# _exec_start clears it.
IDLE_SECONDS = 300
MAX_CONNECTIONS = 64
# The multiplexed exec stream's frame header: stream (1 stdout, 2 stderr), then a big-endian
# length (docker/utils/socket.py).
_STDOUT, _STDERR = 1, 2


class EngineError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


# One container the engine is holding: its id, the image it is on, the jail it runs in and
# the process of its agent, and the exec requests outstanding against it.
@dataclass
class _Container:
    cid: str
    image_ref: str
    rootfs: Path
    image_env: dict
    labels: dict
    work: Path
    running: bool = False
    proc: object = None
    unit: str = ""
    watch: object = None
    exec_specs: dict = field(default_factory=dict)
    exec_procs: list = field(default_factory=list)
    binds: list = field(default_factory=list)
    exposed: tuple = ()
    # Where something is mounted in it, as (path inside, whether a folder), and every folder
    # on the way there, each mounted over itself (_places).
    places: tuple = ()
    ways: tuple = ()
    # What is bound in it, as bwrap argument groups in order (its binds, the engine's covers,
    # what it asked for), and those held open as a jail's are (harness.runtime.jail.hold) while
    # the container is there: ``lock`` is held to start a command with them and to let them go.
    groups: tuple = ()
    layout: object = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Its files mounted, from the first time they are needed until it is removed (_mounted_once).
    mount: container_mount.Mount | None = None


# The engine for one entry run. ``images`` maps each allowed image ref to its pinned digest
# (the manifest's pinned images); ``work_root`` is a writable folder for the containers'
# overlays and sockets; ``way_out`` is the run's single way out as (socket path, port) bound
# into every container, or None; ``risk`` checks every exec (a callable
# (command, cwd) -> (allowed, reason)); ``memory_mb`` is each container's limit; ``emit``
# records what the engine did.
class Engine:

    def __init__(self, images: dict[str, str], work_root: Path, *,
                 way_out: tuple[Path, int] | None = None, risk=None, memory_mb: int = 2048,
                 emit=None, socket_dir: Path | None = None, binds=(), image_binds=None,
                 covers=(), socket_path: Path | None = None, forwarder: Path | None = None,
                 scope_argv=None, env=None, given=(), given_covers=(), shared=()) -> None:
        import tempfile

        self.images = dict(images)
        # What every container is given beside what it asks for, decided by Haskap, never by
        # the caller: ``binds`` as (host path, path inside, read-only) in each container;
        # ``image_binds`` more of them for containers of one image ref; ``covers``, bwrap
        # argument groups put after every bind (folders kept hidden or read-only, as in the
        # caller's own jail). For a skill pack's container tools (harness.entries.broker):
        # its host's own writable places with its host's covers, and the pack's read-only
        # files. None for Strix's, whose containers ask for theirs (``give``).
        self.binds = [(Path(s), str(t), bool(r)) for s, t, r in binds]
        self.image_binds = {str(k): [(Path(s), str(t), bool(r)) for s, t, r in v]
                            for k, v in (image_binds or {}).items()}
        self.covers = [tuple(str(a) for a in g) for g in covers]
        self.give(given, given_covers, shared)
        # Settings every container is given after its image's (on a machine whose run holds
        # placeholders for account keys: its TLS clients pointed at the run's authority, bound
        # in by ``binds``: harness.entries.intercept), an exec's own over them.
        self.env = {str(k): str(v) for k, v in (env or {}).items()}
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.way_out, self.risk = way_out, risk
        self.memory_mb, self.emit = memory_mb, (emit or (lambda _e: None))
        # On a machine (harness.entries.remote_agent): the in-jail forwarder's copy there, and
        # the command prefix that holds an exec to its memory limit in a systemd user scope
        # there ((memory_mb, unit) -> argv); a ``memory_mb`` of 0 sets no scope (the limit is
        # held by the Incus instance the run is in). None here: broker.FORWARDER and
        # harness.runtime.memory_limit.argv.
        self.forwarder, self.scope_argv = forwarder, scope_argv
        # The socket goes in a short-pathed folder of its own (an AF_UNIX path must be under
        # ~108 characters), apart from the overlays, which can be anywhere; on a machine at
        # the path its run's jail binds (``socket_path``, its folder the engine's own).
        if socket_path is not None:
            self._dir = Path(socket_path).parent
            from harness.runtime import file_lock
            file_lock.mkdir_private(self._dir, parents=True, exist_ok=True)
            self.path = Path(socket_path)
        else:
            self._dir = Path(tempfile.mkdtemp(prefix="hce-", dir=socket_dir))
            self.path = self._dir / "d.sock"
        os.chmod(self._dir, 0o700)
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.path))
        os.chmod(self.path, 0o600)
        sock_compat.no_files(self._srv)
        self._srv.listen(16)
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._containers: dict[str, _Container] = {}
        self._closed = threading.Event()
        threading.Thread(target=self._accept, daemon=True, name="container-engine").start()

    # Stops every container still running and removes the socket.
    def close(self) -> None:
        self._closed.set()
        # Shut down first: a closed listener does not wake a thread blocked in accept().
        from harness.runtime import served

        served.close(self._srv)
        with self._lock:
            cons = list(self._containers.values())
            self._containers.clear()
        for c in cons:
            self._end(c)
            # Its overlay (written as fake-root) is removed the way an image is removed.
            self._remove(c.work)
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)

    # Removes a container's work tree. Its overlay is unmounted with the last of its commands'
    # jails, which lags the process's exit, so the workdir can be busy for a moment: this
    # retries briefly.
    @staticmethod
    def _remove(work: Path) -> None:
        import time
        for _ in range(20):
            try:
                container._rmtree(work)
                return
            except Exception:  # noqa: BLE001 - the overlay may still be settling
                time.sleep(0.1)
        with contextlib.suppress(Exception):
            container._rmtree(work)

    # ---- the resolved pinned digest of an image ref, or a refusal -----------------

    # Returns: The pinned digest for ``ref`` (as the entry names it, tag stripped), or raises.
    def _pin(self, ref: str) -> container.Pin:
        name = ref.split("@")[0]
        repo = name.rsplit(":", 1)[0] if ":" in name.rsplit("/", 1)[-1] else name
        digest = self.images.get(name) or self.images.get(repo)
        if digest is None:
            raise EngineError(404, f"no such image: {ref} (only Haskap's pinned images run)")
        return container.Pin(ref=repo, digest=digest)

    # ---- serving ------------------------------------------------------------------

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                # Every slot busy: refused at once, not queued behind a thread
                # of its own (MAX_CONNECTIONS).
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            with conn:
                conn.settimeout(IDLE_SECONDS)
                with conn.makefile("rb") as rf:
                    try:
                        while True:
                            req = _read_request(rf)
                            if req is None:
                                return
                            if not self._dispatch(conn, req):
                                return
                    except EngineError as exc:
                        with contextlib.suppress(OSError):
                            _send_json(conn, exc.status, {"message": exc.message})
        except OSError:
            pass  # gone, reset, or idle past IDLE_SECONDS: nothing to answer
        finally:
            self._slots.release()

    # Returns: Whether the connection may carry another request.
    def _dispatch(self, conn: socket.socket, req: dict) -> bool:
        method, path, body = req["method"], req["path"], req["body"]
        p = urlsplit(path)
        # Strip the /v1.xx prefix docker-py adds.
        route = re.sub(r"^/v[0-9.]+", "", p.path)
        q = parse_qs(p.query)
        try:
            if route == "/version" and method == "GET":
                return _send_json(conn, 200, self._version())
            if route == "/_ping":
                return _send_text(conn, 200, "OK")
            if route == "/info" and method == "GET":
                return _send_json(conn, 200, {"ID": "haskap", "ServerVersion": "haskap",
                                              "OSType": "linux"})
            m = re.fullmatch(r"/images/(.+)/json", route)
            if m and method == "GET":
                return self._image_json(conn, unquote(m.group(1)))
            if route == "/images/create" and method == "POST":
                return self._images_create(conn, q)
            if route == "/containers/create" and method == "POST":
                return self._container_create(conn, q, body)
            m = re.fullmatch(r"/containers/([^/]+)/json", route)
            if m and method == "GET":
                return self._container_json(conn, unquote(m.group(1)))
            m = re.fullmatch(r"/containers/([^/]+)/start", route)
            if m and method == "POST":
                return self._container_start(conn, unquote(m.group(1)))
            m = re.fullmatch(r"/containers/([^/]+)/(kill|stop)", route)
            if m and method == "POST":
                return self._container_kill(conn, unquote(m.group(1)))
            m = re.fullmatch(r"/containers/([^/]+)", route)
            if m and method == "DELETE":
                return self._container_delete(conn, unquote(m.group(1)))
            m = re.fullmatch(r"/containers/([^/]+)/archive", route)
            if m and method == "PUT":
                return self._put_archive(conn, unquote(m.group(1)), q, body)
            if m and method == "GET":
                return self._get_archive(conn, unquote(m.group(1)), q)
            m = re.fullmatch(r"/containers/([^/]+)/exec", route)
            if m and method == "POST":
                return self._exec_create(conn, unquote(m.group(1)), body)
            m = re.fullmatch(r"/exec/([^/]+)/start", route)
            if m and method == "POST":
                return self._exec_start(conn, unquote(m.group(1)), body)
            m = re.fullmatch(r"/exec/([^/]+)/json", route)
            if m and method == "GET":
                return self._exec_json(conn, unquote(m.group(1)))
        except EngineError as exc:
            return _send_json(conn, exc.status, {"message": exc.message})
        return _send_json(conn, 501, {"message": f"Haskap's container engine does not serve "
                                                 f"{method} {route}"})

    def _version(self) -> dict:
        return {"Version": "haskap-1.0", "ApiVersion": API_VERSION, "MinAPIVersion": "1.24",
                "Os": "linux", "Arch": container._ARCH.get(os.uname().machine,
                                                           os.uname().machine)}

    def _image_json(self, conn, ref: str) -> bool:
        pin = self._pin(ref)
        if container.installed(pin) is None:
            raise EngineError(404, f"no such image: {ref}")
        return _send_json(conn, 200, {"Id": pin.digest, "RepoTags": [ref],
                                      "Config": {"Env": (self._pin_env(pin))}})

    def _pin_env(self, pin) -> list:
        got = container.installed(pin)
        return (got[1].get("config") or {}).get("Env") or [] if got else []

    def _images_create(self, conn, q) -> bool:
        ref = (q.get("fromImage") or [""])[0]
        tag = (q.get("tag") or [""])[0]
        full = f"{ref}:{tag}" if tag and "@" not in ref else ref
        pin = self._pin(full)
        if container.installed(pin) is None:
            # Pinned, so pulled by digest and checked (never the tag the entry asked for).
            container.pull(pin)
        self.emit({"event": "adapter_control", "control": "container_image", "ref": pin.ref,
                   "digest": pin.digest})
        # Docker streams newline-delimited progress; one final status is enough for docker-py.
        body = json.dumps({"status": f"Pulled {pin.ref}@{pin.digest}"}).encode() + b"\n"
        return _send_raw(conn, 200, body, "application/json")

    # ---- what a container may ask to be given -------------------------------------

    # Sets what a container may ask to have mounted: files and folders in ``places``, the caller's
    #   own as (path the caller sees, real path, read-only), behind the ``covers`` of the caller's
    #   jail (bwrap argument groups, made after its places). ``shared``: the folders programs of
    #   other jails may be writing in meanwhile (jail.hold).
    def give(self, places, covers=(), shared=()) -> None:
        self.given = [(os.path.normpath(str(n)), os.path.normpath(str(p)), bool(ro))
                      for n, p, ro in places]
        self.given_covers = [tuple(str(a) for a in g) for g in covers]
        self.shared = tuple(Path(s) for s in shared)

    # Returns: The bwrap argument groups of the mounts ``host`` (a container's HostConfig) asks
    #   for and may have, each with the caller's covers inside it at its place in the container.
    #   One it may not have is left out and recorded. One inside another is left out too: what it
    #   names is there already, or is the container's to make.
    def _asked(self, host: dict, taken: list) -> list[tuple]:
        out: list[tuple] = []
        there = [*(t for t, _folder in _places(taken, self.covers)[0]), "/sys", "/usr", "/etc",
                 "/bin", "/sbin", "/lib", "/lib64"]
        for source, inside, ro in sorted(_mounts_of(host), key=lambda m: m[1].count("/")):
            groups, why = self._mounted(source, inside, ro, there)
            self.emit({"event": "adapter_control", "source": source, "inside": inside,
                       "control": "container_mount" + ("_refused" if why else ""),
                       **({"reason": why} if why else {})})
            if not why:
                there.append(inside)
                out += groups
        return out

    # Returns: (the groups that mount ``source``, a path of the caller's, at ``inside``, "") or
    #   ([], why it is not mounted).
    def _mounted(self, source: str, inside: str, ro: bool, there: list) -> tuple[list, str]:
        if any(not p.startswith("/") or "\0" in p or os.path.normpath(p) != p or p == "/"
               for p in (source, inside)):
            return [], "it is not a whole, plain path"
        if any(_in(inside, t) or _in(t, inside) for t in there):
            return [], "something else is mounted there"
        found = [g for g in self.given if _in(source, g[0])]
        if not found:
            return [], "it is not in the run's own folders"
        named, real, only_read = max(found, key=lambda g: len(g[0]))
        real, ro = _below(real, named, source), ro or only_read
        within = []
        for g in self.given_covers:
            at = g[-1]
            if _in(source, at):
                # (The last of them is the one the caller sees.)
                if g[0] == "--tmpfs":
                    return [], "it is in a folder the run does not see"
                ro = ro or g[0] in ("--ro-bind", "--remount-ro")
                if len(g) == 3:
                    real, within = _below(g[1], at, source), []
            elif _in(at, source):
                within.append((*g[:-1], _below(inside, source, at)))
        work = os.path.realpath(self.work_root)
        if _in(os.path.realpath(real), work) or _in(work, os.path.realpath(real)):
            # (A container that can write to another's layer can make any folder of it a link.)
            return [], "the containers' own files are there"
        if not os.path.exists(real):
            return [], "it is not there"
        return [("--ro-bind" if ro else "--bind", real, inside), *within], ""

    # ---- containers ---------------------------------------------------------------

    def _container_create(self, conn, q, body: bytes) -> bool:
        doc = _json_body(body)
        pin = self._pin(str(doc.get("Image") or ""))
        got = container.installed(pin)
        if got is None:
            raise EngineError(404, f"no such image: {doc.get('Image')}")
        rootfs, image_cfg = got
        cid = uuid.uuid4().hex
        work = self.work_root / f"c-{cid[:12]}"
        (work / "upper").mkdir(parents=True)
        (work / "overlay-work").mkdir()
        _name_localhost(Path(rootfs), work / "upper")
        labels = {k: str(v) for k, v in (doc.get("Labels") or {}).items()}
        exposed = tuple(sorted(int(k.split("/")[0]) for k in (doc.get("ExposedPorts") or {})
                               if k.split("/")[0].isdigit()))
        binds = [*self.binds, *self.image_binds.get(pin.ref, ())]
        asked = self._asked(doc.get("HostConfig") or {}, binds)
        c = _Container(cid=cid, image_ref=pin.ref, rootfs=rootfs, image_env=image_cfg,
                       labels=labels, work=work, binds=binds, exposed=exposed, groups=(
                           *(("--ro-bind" if ro else "--bind", str(src), tgt)
                             for src, tgt, ro in binds), *self.covers, *asked))
        c.places, c.ways = _places((), c.groups)
        self._hold(c)
        try:
            # What is bound is what was just looked at, whatever a program puts in its place.
            c.layout = jail.hold(jail.JailSpec(chdir=Path("/"), mounts=c.groups), self.shared)
        except OSError as exc:
            raise EngineError(400, f"a folder of the container cannot be used: {exc}") from exc
        with self._lock:
            self._containers[cid] = c
        self.emit({"event": "adapter_control", "control": "container_created", "id": cid,
                   "image": pin.ref})
        return _send_json(conn, 201, {"Id": cid, "Warnings": []})

    def _get(self, cid: str) -> _Container:
        with self._lock:
            c = self._containers.get(cid)
        if c is None:
            raise EngineError(404, f"no such container: {cid}")
        return c

    def _container_json(self, conn, cid: str) -> bool:
        c = self._get(cid)
        ports = {f"{p}/tcp": [{"HostIp": "127.0.0.1", "HostPort": "0"}] for p in c.exposed}
        return _send_json(conn, 200, {
            "Id": cid, "Name": "/" + (c.labels.get("strix-run-id") or cid[:12]),
            "Image": c.image_ref, "Config": {"Labels": c.labels},
            "State": {"Running": c.running, "Status": "running" if c.running else "created",
                      "Pid": getattr(c.proc, "pid", 0) or 0, "ExitCode": 0},
            "NetworkSettings": {"Ports": ports, "Networks": {}}})

    def _container_start(self, conn, cid: str) -> bool:
        c = self._get(cid)
        if c.running:
            return _send_text(conn, 304, "")
        self._start(c)
        return _send_text(conn, 204, "")

    def _container_kill(self, conn, cid: str) -> bool:
        c = self._get(cid)
        self._stop(c)
        return _send_text(conn, 204, "")

    def _container_delete(self, conn, cid: str) -> bool:
        c = self._get(cid)
        with self._lock:
            self._containers.pop(cid, None)
        self._end(c)
        self._remove(c.work)
        self.emit({"event": "adapter_control", "control": "container_removed", "id": cid})
        return _send_text(conn, 204, "")

    # ---- the jail of a container --------------------------------------------------
    #
    # A container is not a long-lived process here: it is a persistent writable overlay layer
    # (c.work/upper over the pinned image, with c.work/overlay-work), mounted once, when it is
    # first needed, and kept until the container is removed. "start" only makes it runnable;
    # each ``docker exec`` runs one bwrap command on that mount, so writes persist across execs
    # as they would in a real container, with no long-lived process to keep alive. Each exec is
    # held to the memory limit in a scope of its own and reaches only the run's single way out.

    def _start(self, c: _Container) -> None:
        if self.memory_mb and self.scope_argv is None and memory_limit.problem():
            raise EngineError(500, f"a container needs a memory limit: {memory_limit.problem()}")
        if container.problem():
            raise EngineError(500, f"containers cannot run here: {container.problem()}")
        if container_mount.problem():
            raise EngineError(500, f"containers cannot run here: {container_mount.problem()}")
        c.running = True
        self.emit({"event": "adapter_control", "control": "container_started", "id": c.cid,
                   "image": c.image_ref, "memory_mb": self.memory_mb})

    # Closes what ``c`` holds of the places bound in it and of its mount, which is gone with the
    #   last of its commands; none starts after that.
    @staticmethod
    def _let_go(c: _Container) -> None:
        with c.lock:
            if c.layout is not None:
                jail.release(c.layout)
                c.layout = None
            if c.mount is not None:
                c.mount.close()
                c.mount = None

    # Ends ``c`` for good. (Its commands are stopped twice: one may be starting at this very moment,
    #   and none can start once it is let go.)
    def _end(self, c: _Container) -> None:
        self._stop(c)
        self._let_go(c)
        self._stop(c)

    def _stop(self, c: _Container) -> None:
        c.running = False
        for p in list(c.exec_procs):
            if p.poll() is None:
                with contextlib.suppress(Exception):
                    p.terminate()
                    p.wait(timeout=3)
                if p.poll() is None:
                    with contextlib.suppress(Exception):
                        p.kill()

    # Returns: ``c``'s files mounted (its pinned image with its own layer over it, its own /tmp in
    #   it), which is done the first time and never again: the kernel takes one overlay for a
    #   layer, and a second one on the same layer empties the folder the first works in, whose
    #   commands can then change no file of the image. ``c.lock`` is held.
    # Errors: EngineError when it was removed, or they cannot be mounted.
    @staticmethod
    def _mounted_once(c: _Container) -> container_mount.Mount:
        if c.layout is None:
            raise EngineError(409, f"container {c.cid} was removed")
        if c.mount is None:
            try:
                tmp = container_files.own_tmp(c.work / "upper")
            except OSError as exc:
                raise EngineError(500, f"the container's /tmp cannot be used: {exc.strerror}") \
                    from exc
            at = c.work / "mounted"
            at.mkdir(exist_ok=True)
            try:
                c.mount = container_mount.make(
                    c.rootfs, c.work / "upper", c.work / "overlay-work", at,
                    ["--bind", str(tmp), str(at / "tmp"), *Engine._through_links(c, at)],
                    started=c.exec_procs.append)
            except container_mount.MountError as exc:
                raise EngineError(500, f"the container's files cannot be mounted: {exc}") from exc
        return c.mount

    # Returns: The bwrap arguments that keep what the image has in a folder on the way to a mounted
    #   place where the image has a link for it: ``_hold`` made a real folder of the layer in its
    #   place, which is given what the link leads to, with what is in that folder over it.
    @staticmethod
    def _through_links(c: _Container, at: Path) -> list[str]:
        out: list[str] = []
        for i, way in enumerate(c.ways):
            image = container._resolve(Path(c.rootfs), way.split("/"))
            if way.startswith("/tmp/") or image == Path(c.rootfs, way.lstrip("/")) or not image.is_dir():
                continue
            work = c.work / f"overlay-work-{i}"
            work.mkdir(exist_ok=True)
            out += ["--overlay-src", str(image), "--overlay", str(c.work / "upper" / way.lstrip("/")),
                    str(work), str(at / way.lstrip("/"))]
        return out

    # Makes every place something is mounted at in ``c``, and each folder on the way, a real one
    #   of its layer before the layer is mounted. They stay so while its commands run: each is
    #   mounted over in every command's jail, and what is mounted on cannot be moved or removed
    #   there; nor is a copied file ever put in the place of one (container_files.put).
    # Errors: EngineError when something else is there.
    @staticmethod
    def _hold(c: _Container) -> None:
        try:
            for path, folder in c.places:
                container_files.hold(c.work / "upper", c.rootfs, path, folder=folder)
        except OSError as exc:
            raise EngineError(500, f"{exc.filename} of the container cannot be used: "
                                   f"{exc.strerror}") from exc

    # Returns: The bwrap arguments mounting each folder of ``c`` on the way to a mounted place
    #   over itself: those under its /tmp (``tmp``) or the others; ``at`` is where its files are
    #   mounted.
    @staticmethod
    def _over_ways(c: _Container, at: Path, tmp: bool) -> list[str]:
        return [a for way in c.ways if way.startswith("/tmp/") == tmp
                for a in ("--bind", str(at / way.lstrip("/")), way)]

    # Returns: The bwrap command running ``argv`` in container ``c``'s jail: its files, mounted
    #   at ``at``, as the root, its binds, and its one way out (or no network). It is checked as
    #   a jail (confine_check.jailed). It is to be started where they are mounted
    #   (container_mount.Inside), and given what ``c`` holds (jail.held_fds).
    def _exec_argv(self, c: _Container, at: Path, argv: list[str], cwd: str,
                   env: dict) -> list[str]:
        import shutil

        from harness.runtime.confine_check import jailed

        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise EngineError(500, "bubblewrap is not installed")
        root = container.root_for(c.rootfs, "/usr/bin/python3")
        # Its environment is its image's and the exec's alone (as a Docker container's is),
        # never the environment of the Haskap process that serves the engine.
        base = [bwrap, "--clearenv", "--unshare-user", "--uid", "0", "--gid", "0",
                "--bind", str(at), "/", *self._over_ways(c, at, tmp=False),
                *jail.BASE_FLAGS, *root.after(),
                *jail.tmpfs(Path(os.path.expanduser("~"))), *jail.setenv("HOME", "/root")]
        for k, v in container.image_env(c.image_env).items():
            base += [*jail.setenv(k, v)]
        for k, v in self.env.items():
            base += [*jail.setenv(k, v)]
        for k, v in env.items():
            base += [*jail.setenv(k, v)]
        # Its /tmp is kept from one exec to the next, as a container's is (Strix puts a program
        # of its own there, then runs it): the layer's own, where a copied-in file goes too.
        base += ["--bind", str(at / "tmp"), "/tmp", *self._over_ways(c, at, tmp=True)]
        for group in c.groups:
            base += [*group]
        # The command is the image's own binary, run directly. With a way out, the host's
        # forwarder (host python, through the host loader) sets up the relay and then execs
        # that same image binary.
        if self.way_out is not None:
            sock, port = self.way_out
            fwd = jail.Forward(socket=sock, forwarder=self.forwarder or container_forwarder(),
                               port=port, python=_host_python(),
                               inside="/run/haskap-proxy.sock")
            base += [*fwd.mounts()]
            run = root.through_host(fwd.wrap(list(argv)))
        else:
            base += ["--unshare-net"]
            run = list(argv)
        base += jail_tie.bind()
        run = [*root.through_host(jail_tie.started(())), *run]
        rest = ["--chdir", cwd or "/", "--", *run]
        jailed([*base, *rest])
        # (What was checked names each place; what is run binds the places held: every bubblewrap that
        # has the overlay above, 0.11, binds by a descriptor too.)
        return [*jail.by_fd(c.layout, base), *rest]

    # ---- exec ---------------------------------------------------------------------

    def _exec_create(self, conn, cid: str, body: bytes) -> bool:
        c = self._get(cid)
        if not c.running:
            raise EngineError(409, f"container {cid} is not running")
        doc = _json_body(body)
        cmd = [str(a) for a in doc.get("Cmd") or []]
        if not cmd:
            raise EngineError(400, "exec needs a command")
        exec_id = uuid.uuid4().hex
        c.exec_specs[exec_id] = {
            "cmd": cmd, "cwd": str(doc.get("WorkingDir") or "/") or "/",
            "env": _env_list(doc.get("Env")), "tty": bool(doc.get("Tty")),
            "attach": bool(doc.get("AttachStdout") or doc.get("AttachStderr")),
            "code": None}
        return _send_json(conn, 201, {"Id": exec_id})

    def _exec_start(self, conn, exec_id: str, body: bytes) -> bool:
        # The hijacked stream that follows may sit silent for as long as the
        # command runs: no idle bound on it (IDLE_SECONDS is for requests).
        conn.settimeout(None)
        c, ex = self._find_exec(exec_id)
        cwd, cmd = ex["cwd"], ex["cmd"]
        # Checked by Haskap's risk check before it runs, the same as every entry's command.
        if self.risk is not None:
            allowed, reason = self.risk(_shell_join(cmd), cwd)
            if not allowed:
                self.emit({"event": "adapter_control", "control": "container_exec_refused",
                           "id": c.cid, "command": _shell_join(cmd)[:200], "reason": reason})
                # Docker hijacks the connection, so a refusal is a one-frame stream then close.
                _send_hijack_head(conn)
                _write_frame(conn, _STDERR, f"Haskap refused this command: {reason}\n".encode())
                ex["code"] = 126
                return False
        _send_hijack_head(conn)
        ex["code"] = self._run_exec(c, ex, conn)
        return False

    # Runs one exec in container ``c``'s jail, one bwrap command on its persistent overlay,
    # held to the memory limit in a scope of its own (without a limit too, where it needs one), its output framed to ``conn``.
    def _run_exec(self, c: _Container, ex: dict, conn) -> int:
        import subprocess

        unit = memory_limit.unit_name(f"exec-{c.cid[:6]}")
        watch = memory_limit.Watch(unit, self.memory_mb) if self.memory_mb else None
        scope = []
        if self.memory_mb:
            scope = (self.scope_argv or memory_limit.argv)(self.memory_mb, unit)
        elif self.scope_argv is None:
            # (Not on another machine, whose kit has no such file.)
            from harness.runtime import jail_scope

            scope = jail_scope.prefix()
        inside = None
        try:
            with c.lock:
                mount = self._mounted_once(c)
                inside = mount.inside()
                jailed = self._exec_argv(c, mount.at, ex["cmd"], ex["cwd"], ex["env"])
                p = subprocess.Popen([*scope, *inside.argv(), *jailed],
                                     # Nothing of this process's environment: the jail's own pid
                                     # 1 keeps what it was started with, where a command in the
                                     # container could read it.
                                     env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                          **memory_limit.bus_env()},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, pass_fds=jail.held_fds(c.layout))
                # (Before the lock is let go: whoever ends the container next finds it.)
                c.exec_procs.append(p)
        except (EngineError, OSError) as exc:
            if inside is not None:
                inside.close()
            _write_frame(conn, _STDERR, f"{exc.message}\n".encode() if isinstance(exc, EngineError)
                         else f"the command could not start: {exc}\n".encode())
            return 126

        def pump(pipe, stream: int) -> None:
            # (What is there now, at most 32 KiB, so an interactive program's output is sent on
            # as it comes, not held until a block fills.)
            for chunk in iter(lambda: pipe.read1(1 << 15), b""):
                _write_frame(conn, stream, chunk)

        threads = [threading.Thread(target=pump, args=(p.stdout, _STDOUT), daemon=True),
                   threading.Thread(target=pump, args=(p.stderr, _STDERR), daemon=True)]
        for t in threads:
            t.start()
        code = p.wait()
        inside.close()
        for t in threads:
            t.join(timeout=5)
        info = watch.ended() if watch is not None else {}
        if info.get("oom"):
            self.emit({"event": "adapter_control", "control": "container_oom", "id": c.cid,
                       "limit_mb": self.memory_mb})
            _write_frame(conn, _STDERR,
                         f"the command used more than {self.memory_mb} MB and was ended\n"
                         .encode())
        with contextlib.suppress(ValueError):
            c.exec_procs.remove(p)
        return code

    def _exec_json(self, conn, exec_id: str) -> bool:
        _c, ex = self._find_exec(exec_id)
        return _send_json(conn, 200, {"ID": exec_id, "Running": ex["code"] is None,
                                      "ExitCode": ex["code"] or 0,
                                      "ProcessConfig": {"entrypoint": ex["cmd"][0],
                                                        "arguments": ex["cmd"][1:]}})

    def _find_exec(self, exec_id: str):
        with self._lock:
            for c in self._containers.values():
                if exec_id in c.exec_specs:
                    return c, c.exec_specs[exec_id]
        raise EngineError(404, f"no such exec: {exec_id}")

    # ---- archive ------------------------------------------------------------------

    # Both work on the container's files while its commands may be changing them
    # (harness.runtime.container_files): no path is used after it was checked, only open
    # folders are. What is copied in goes where the commands see it: into the mount, never
    # beneath it, where the kernel would go on saying that it is not there. What is copied out
    # is the container's own, from its layer.

    def _put_archive(self, conn, cid: str, q, body: bytes) -> bool:
        c = self._get(cid)
        with c.lock:
            root = os.dup(self._mounted_once(c).root)
        try:
            container_files.put(c.work / "upper", (q.get("path") or ["/"])[0], body, mounted=root,
                                image=Path(c.rootfs),
                                held=frozenset(x.strip("/") for x in
                                               (*c.ways, *(p for p, _folder in c.places))))
        except container_files.Refused as exc:
            raise EngineError(400, f"{exc.strerror}: {exc.filename}") from exc
        except (tarfile.TarError, KeyError, OSError) as exc:
            raise EngineError(400, f"the archive could not be unpacked: {exc}") from exc
        finally:
            os.close(root)
        return _send_text(conn, 200, "")

    def _get_archive(self, conn, cid: str, q) -> bool:
        c = self._get(cid)
        path = (q.get("path") or ["/"])[0]
        try:
            got = container_files.get(c.work / "upper", path)
        except FileNotFoundError:
            raise EngineError(404, f"no such path: {path}") from None
        except container_files.Refused as exc:
            raise EngineError(400, f"{exc.strerror}: {exc.filename}") from exc
        except (tarfile.TarError, OSError) as exc:
            raise EngineError(400, f"{path} could not be copied out: {exc}") from exc
        return _send_raw(conn, 200, got, "application/x-tar")


# ------------------------------------------------------------------ HTTP, minimally

# Returns: One head line from rf, at most MAX_HEAD_LINE bytes, or b"" at a clean
# end of the connection before any of it.
# Errors: EngineError(400) for a line past the bound or cut off mid-line.
def _head_line(rf) -> bytes:
    line = rf.readline(MAX_HEAD_LINE + 1)
    if len(line) > MAX_HEAD_LINE:
        raise EngineError(400, "a request line is too long")
    if line and not line.endswith(b"\n"):
        raise EngineError(400, "the request ended mid-line")
    return line


# Returns: Exactly n bytes from rf.
# Errors: EngineError(400) when the connection ends first: a short body is never
# handed on as a whole one.
def _exact(rf, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        chunk = rf.read(min(n - len(out), 1024 * 1024))
        if not chunk:
            raise EngineError(400, "the request body ended early")
        out += chunk
    return bytes(out)


# Returns: The request as {"method", "path", "body"}, or None at the end of the connection.
# The body is bounded by MAX_BODY, checked from its declared length (or each
# chunk's) before those bytes are read: a negative or oversized length is refused
# outright, never read to the end of the connection hoping the cap catches it.
# Errors: EngineError(400/413) for a malformed or oversized head or body.
def _read_request(rf) -> dict | None:
    line = _head_line(rf)
    if not line:
        return None
    parts = line.decode("latin-1").split()
    if len(parts) < 2:
        raise EngineError(400, "bad request line")
    method, path = parts[0], parts[1]
    length: int | None = None
    chunked = False
    head = len(line)
    for _ in range(MAX_HEAD_LINES):
        h = _head_line(rf)
        head += len(h)
        if head > MAX_HEAD:
            raise EngineError(400, "the request head is too large")
        if h in (b"\r\n", b"\n"):
            break
        if not h:
            raise EngineError(400, "the request head ended early")
        name, sep, value = h.decode("latin-1").partition(":")
        if not sep:
            raise EngineError(400, "bad header line")
        name, value = name.strip().lower(), value.strip()
        if name == "content-length":
            try:
                got = int(value)
            except ValueError:
                raise EngineError(400, "bad Content-Length") from None
            if length is not None and got != length:
                raise EngineError(400, "two Content-Lengths disagree")
            length = got
        elif name == "transfer-encoding" and "chunked" in value.lower():
            chunked = True
    else:
        raise EngineError(400, "too many header lines")
    if chunked and length is not None:
        raise EngineError(400, "a request with both chunked encoding and a length")
    if chunked:
        body = _read_chunked(rf)
    else:
        length = length or 0
        if length < 0:
            raise EngineError(400, "bad Content-Length")
        if length > MAX_BODY:
            raise EngineError(413, "request too large")
        body = _exact(rf, length) if length else b""
    return {"method": method, "path": path, "body": body}


# Returns: A chunked body decoded, at most MAX_BODY bytes: each chunk's size is
# checked against what is left of the bound before the chunk is read, and the
# framing after it (its line ending, the trailers) must be there and bounded.
# Errors: EngineError(400/413) as _read_request.
def _read_chunked(rf) -> bytes:
    out = bytearray()
    while True:
        size_line = _head_line(rf)
        if not size_line:
            raise EngineError(400, "the chunked body ended early")
        try:
            size = int(size_line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            raise EngineError(400, "bad chunk size") from None
        if size < 0:
            raise EngineError(400, "bad chunk size")
        if size > MAX_BODY - len(out):
            raise EngineError(413, "request too large")
        if size == 0:
            for _ in range(MAX_HEAD_LINES):
                trailer = _head_line(rf)
                if trailer in (b"\r\n", b"\n"):
                    return bytes(out)
                if not trailer:
                    break
            raise EngineError(400, "the chunked body's trailers ended early")
        out += _exact(rf, size)
        if _head_line(rf) not in (b"\r\n", b"\n"):
            raise EngineError(400, "a chunk is not followed by its line ending")


def _send_raw(conn, status: int, body: bytes, ctype: str) -> bool:
    reason = HTTP_REASONS.get(status, "")
    head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\n\r\n").encode()
    conn.sendall(head + body)
    return True


def _send_json(conn, status: int, obj) -> bool:
    return _send_raw(conn, status, json.dumps(obj).encode(), "application/json")


def _send_text(conn, status: int, text: str) -> bool:
    return _send_raw(conn, status, text.encode(), "text/plain")


# The hijacked stream head docker-py expects for an exec it attaches to.
def _send_hijack_head(conn) -> None:
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: "
                 b"application/vnd.docker.multiplexed-stream\r\n\r\n")


def _write_frame(conn, stream: int, data: bytes) -> None:
    import struct
    if not data:
        return
    conn.sendall(struct.pack(">BxxxL", stream, len(data)) + data)


def _json_body(body: bytes) -> dict:
    try:
        got = json.loads(body or b"{}")
    except ValueError as exc:
        raise EngineError(400, "the body is not JSON") from exc
    return got if isinstance(got, dict) else {}


def _env_list(env) -> dict:
    out = {}
    for item in env or []:
        k, _, v = str(item).partition("=")
        if k:
            out[k] = v
    return out


def _shell_join(cmd: list[str]) -> str:
    import shlex
    return " ".join(shlex.quote(c) for c in cmd)


# Returns: The bind mounts a container's HostConfig ``host`` asks for, as (path of the caller's,
#   path inside, read-only), from Docker's two forms (Binds, Mounts).
def _mounts_of(host: dict) -> list[tuple[str, str, bool]]:
    out = []
    for row in host.get("Binds") or ():
        source, _, rest = str(row).partition(":")
        inside, _, how = rest.partition(":")
        out.append((source, inside, "ro" in how.split(",")))
    for m in host.get("Mounts") or ():
        if isinstance(m, dict) and str(m.get("Type") or "").lower() == "bind":
            out.append((str(m.get("Source") or ""), str(m.get("Target") or ""),
                        bool(m.get("ReadOnly"))))
    return out


# Returns: Whether path ``p`` is ``top`` or inside it (both normal).
def _in(p: str, top: str) -> bool:
    return p == top or p.startswith(top.rstrip("/") + "/")


# Returns: ``path``, which is ``top`` or inside it, at the same place below ``root``.
def _below(root: str, top: str, path: str) -> str:
    return os.path.normpath(os.path.join(root, os.path.relpath(path, top)))


# Returns: (where a container with ``binds`` and ``covers`` has something mounted, as (path,
#   whether a folder); the folders on the way there, outer ones first). A place inside another
#   mounted one is left out: its way is in that one, not in the container's layer (in /tmp it
#   is, which is the layer's).
def _places(binds, covers) -> tuple[tuple, tuple]:
    asked = [(d, True) for d in ("/proc", "/dev", "/run", "/tmp", os.path.expanduser("~"))]
    asked += [(tgt, Path(src).is_dir()) for src, tgt, _ro in binds]
    for group in covers:
        if group and group[0] == "--tmpfs" and len(group) > 1:
            asked.append((group[1], True))
        elif group and group[0] in ("--bind", "--ro-bind", "--dev-bind") and len(group) > 2:
            asked.append((group[2], Path(group[1]).is_dir()))
    places: dict[str, bool] = {}
    ways: dict[str, None] = {}
    for raw, folder in asked:
        path = os.path.normpath("/" + raw.lstrip("/"))
        above = [str(x) for x in reversed(Path(path).parents)][1:]
        if path == "/" or any(x in places and x != "/tmp" for x in above):
            continue
        places.setdefault(path, folder)
        ways.update(dict.fromkeys(x for x in above if x != "/tmp"))
    return tuple(places.items()), tuple(sorted(ways, key=lambda w: w.count("/")))


# Gives a new container, its image unpacked at ``rootfs`` and its own layer ``upper`` still empty, the
# /etc/hosts a container engine gives every one: an image ships an empty one or none, and "localhost" is
# then no name inside it (ZAP's scan scripts reach ZAP by it). One of the image's own stays.
def _name_localhost(rootfs: Path, upper: Path) -> None:
    from harness.runtime.service_stack import HOSTS

    etc = rootfs / "etc"
    own = etc / "hosts"
    if etc.is_symlink() or own.is_symlink() or (own.is_file() and own.stat().st_size):
        return
    (upper / "etc").mkdir(parents=True, exist_ok=True)
    (upper / "etc" / "hosts").write_text(HOSTS, encoding="utf-8")


def _host_python() -> str:
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise EngineError(500, "no host python3 for a container's way out")


def container_forwarder() -> Path:
    from harness.entries.broker import FORWARDER

    return FORWARDER
