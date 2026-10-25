# harness/specialists/deps.py
# Purpose: Dependency preparation under check: the sandbox's npm registry proxy, log diagnosis, the lockfile.
# Used by: harness.specialists.browser, harness.specialists.browser_worker, harness.specialists.launch,
#   harness.specialists.runners, harness.runtime.isolation.

# Dependency preparation for an application under check: the npm registry a preparation
# step may reach, what a failed step's log says, and the lockfile it installed from.
# The application's steps run in a sandbox with no network besides its own loopback.
# With network "registry", harness.specialists.browser starts a RegistryProxy outside
# the sandbox on a Unix socket (mode 0600) that is bound into it, and the browser worker
# relays 127.0.0.1:LOCAL_PORT to it (Forwarder) for the preparation step only. The proxy
# answers only GET and HEAD of package-document and tarball paths (never pnpm itself),
# from a host cache and one upstream registry; it forwards no credentials and adds none.
# It does not check integrity itself: npm checks each tarball against the lockfile's
# hash. npm_environment turns install scripts off and points npm at empty user and global
# configuration.
# diagnose separates a dependency that is not available (not in the registry, no such
# version, not cached, not pinned by the lockfile) from a step that needed the network
# and from any other failure, so a missing package does not read as broken code.

from __future__ import annotations

import contextlib
import hashlib
import http.server
import json
import os
import re
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness.paths import cache_dir, env

UPSTREAM = env("NPM_UPSTREAM", "https://registry.npmjs.org")
# Inside the sandbox, the preparation step's registry.
LOCAL_PORT = 4873
MAX_BYTES = 256 * 1024 * 1024

_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
# pnpm itself, as a package: never served, so no step fetches a pnpm other
# than the pinned one (a project's packageManager or devEngines names one).
_PNPM_ITSELF = re.compile(r"^/(pnpm|@pnpm(%2[fF]|/)(exe|(linux|linuxstatic|macos|win)-[a-z0-9]+))"
                          r"(/|$)")
_PACKAGE = re.compile(rf"^/(@{_NAME}(%2[fF]|/))?{_NAME}$")
_TARBALL = re.compile(rf"^/(@{_NAME}/)?{_NAME}/-/{_NAME}\.tgz$")


# Returns the host cache npm packages are served from: HASKAP_NPM_CACHE, else <cache dir>/npm.
def cache_root() -> Path:
    return Path(env("NPM_CACHE") or cache_dir() / "npm")


# ------------------------------------------------------------------ the log

_NETWORK = re.compile(
    r"Network is unreachable|Temporary failure in name resolution|Name or service not known|"
    r"Failed to establish a new connection|getaddrinfo|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|"
    r"Could not resolve host|network access", re.IGNORECASE)
_MISSING = (
    re.compile(r"No matching distribution found for ([A-Za-z0-9._\-\[\]]+(?:[=<>!~]=?[^\s;]+)?)"),
    re.compile(r"404 Not Found - GET \S+?/(@[^/\s]+(?:%2[fF]|/)[^/\s]+|[^/@\s]+)(?:/-/\S+)?"
               r"(?: - |\s|$)"),
    re.compile(r"'(\S+?)' is not in this registry"),
    re.compile(r"No matching version found for (\S+?)\.?$", re.MULTILINE),
    re.compile(r"ETARGET.*?for (\S+?)\.?$", re.MULTILINE),
    re.compile(r"Missing: (\S+) from lock file"),
    # pnpm: "ERR_PNPM_FETCH_404  GET http://127.0.0.1:4873/<name>/-/<file>.tgz: Not Found - 404"
    re.compile(r"ERR_PNPM_FETCH_404\s+GET \S+?/(@[^/\s]+(?:%2[fF]|/)[^/\s:]+|[^/@\s:]+)"
               r"(?:/-/[^\s:]+)?:? Not Found"),
)
_NOT_CACHED = re.compile(r"ENOTCACHED|cache mode is 'only-if-cached'")
_LOCK_MISMATCH = re.compile(r"can only install packages when your package\.json and "
                            r"package-lock\.json[\s\S]{0,40}are in sync|Missing: \S+ from lock file|"
                            r"ERR_PNPM_OUTDATED_LOCKFILE|ERR_PNPM_LOCKFILE_CONFIG_MISMATCH")


# Classifies a failed step's output.
# Returns: {kind, missing, needs_network}. kind is "lockfile_mismatch" (the manifest names
#   what the lockfile does not pin), "dependency_unavailable" (a missing package or
#   version, or not cached), "network_needed", or "failed"; missing lists at most 20
#   dependency names the log says could not be had; needs_network is set whenever the log
#   shows a network error.
def diagnose(log: str) -> dict:
    missing: list[str] = []
    for rx in _MISSING:
        for m in rx.finditer(log):
            name = m.group(1).replace("%2f", "/").replace("%2F", "/").rstrip(".:,")
            if name and name not in missing:
                missing.append(name)
    if _LOCK_MISMATCH.search(log):
        # `npm ci` installs only what the lockfile pins: a dependency the
        # manifest names and the lockfile lacks is not available to it.
        kind = "lockfile_mismatch"
    elif missing or _NOT_CACHED.search(log):
        kind = "dependency_unavailable"
    elif _NETWORK.search(log):
        kind = "network_needed"
    else:
        kind = "failed"
    return {"kind": kind, "missing": missing[:20], "needs_network": kind == "network_needed"
            or bool(_NETWORK.search(log))}


_ERROR_LINE = re.compile(r"\berror\b|\[ERROR\]|Error:|ERR!|not found|Could not|Cannot|"
                         r"No matching|failed", re.IGNORECASE)


# Returns the lines of a log that say what went wrong (error-like lines, not stack frames,
# at most 8, without repeats), else its last 8 lines, cut to limit characters.
def excerpt(log: str, limit: int = 900) -> str:
    lines = [ln.rstrip() for ln in log.splitlines() if ln.strip()]
    picked = [ln for ln in lines if _ERROR_LINE.search(ln) and not ln.lstrip().startswith("at ")]
    out = "\n".join(dict.fromkeys(picked[:8]))
    return (out or "\n".join(lines[-8:]))[:limit]


# Returns text cut to about size characters: its start and end with "[...]" between,
# or text unchanged when it fits.
def head_and_tail(text: str, size: int = 4000) -> str:
    if len(text) <= size:
        return text
    half = size // 2
    return text[:half] + "\n[...]\n" + text[-half:]


# Returns the directory a pnpm step in cwd installs and runs from (its workspace root, or
# cwd with its own pnpm-lock.yaml, as dep_files.pnpm_root decides), or None for a project
# that is not pnpm's or a cwd outside app_dir.
def pnpm_root(app_dir: Path, cwd: Path) -> Path | None:
    from harness.runtime import dep_files, dep_set

    app_dir = Path(app_dir)
    try:
        rel = Path(cwd).resolve().relative_to(app_dir.resolve()).as_posix()
    except ValueError:
        return None
    root, _ws = dep_files.pnpm_root(dep_set.text_reader(app_dir), "" if rel == "." else rel)
    return None if root is None else app_dir / root


# Describes the lockfile a preparation in cwd (default app_dir) installs from, so the check
# can be repeated with the same dependencies.
# Returns: {file, sha256, lockfile_version, packages} of the first of package-lock.json,
#   npm-shrinkwrap.json, pnpm-lock.yaml or requirements.txt found (importers for a pnpm
#   workspace, unreadable when it cannot be parsed); for a pnpm workspace member, the
#   root's lockfile with its path relative to app_dir; {} when there is none.
# Errors: OSError when a lockfile cannot be read.
def lockfile(app_dir: Path, cwd: Path | None = None) -> dict:
    app_dir = Path(app_dir)
    root = pnpm_root(app_dir, cwd) if cwd is not None else None
    if root is not None:
        out = lockfile(root)
        if out.get("file") == "pnpm-lock.yaml" and root.resolve() != Path(cwd).resolve():
            rel = root.resolve().relative_to(app_dir.resolve()).as_posix()
            out = {**out, "file": "pnpm-lock.yaml" if rel == "." else f"{rel}/pnpm-lock.yaml"}
        return out
    app_dir = Path(cwd) if cwd is not None else app_dir
    for name in ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "requirements.txt"):
        p = app_dir / name
        if not p.is_file():
            continue
        data = p.read_bytes()
        out = {"file": name, "sha256": hashlib.sha256(data).hexdigest()}
        if name.endswith(".json"):
            try:
                doc = json.loads(data)
                out["lockfile_version"] = doc.get("lockfileVersion")
                out["packages"] = sum(1 for k in (doc.get("packages") or {}) if k)
            except ValueError:
                out["unreadable"] = True
        elif name == "pnpm-lock.yaml":
            from harness.runtime import dep_files

            try:
                lock = dep_files.pnpm_lock(data.decode("utf-8", "replace"))
                out["lockfile_version"] = lock.version
                out["packages"] = len(lock.packages)
                if lock.workspace:
                    out["importers"] = len(lock.importer_paths)
            except dep_files.Unreadable:
                out["unreadable"] = True
        return out
    return {}


# ------------------------------------------------------------------ the registry

# Threaded HTTP server on a Unix stream socket, with daemon request threads.
class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


# npm's registry for one preparation step, served from outside the sandbox on
# socket_path. Every request is recorded in requests and, when given, in log_path.
# Lifecycle: the server thread starts in __init__; stop() shuts it down and removes the
# socket.
class RegistryProxy:
    # Starts the registry server on socket_path in a daemon thread.
    # Inputs: cache_dir defaults to cache_root(); upstream to UPSTREAM (HASKAP_NPM_UPSTREAM, else
    #   registry.npmjs.org); offline serves from the cache only; log_path receives each
    #   request as a JSON line.
    # Side effects: removes any old socket file, binds the socket and sets it to mode 0600
    #   (after bind).
    def __init__(self, socket_path: Path, *, cache_dir: Path | None = None,
                 upstream: str = "", offline: bool = False, log_path: Path | None = None):
        self.socket_path = Path(socket_path)
        self.cache = Path(cache_dir or cache_root())
        self.upstream = (upstream or UPSTREAM).rstrip("/")
        self.offline = offline
        self.log_path = log_path
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        proxy = self

        # Request handler: answers package and tarball downloads and refuses everything else.
        class Handler(http.server.BaseHTTPRequestHandler):
            # Writes nothing to stderr; each request is recorded by RegistryProxy._note.
            def log_message(self, *a):
                pass        # nothing on stderr: each request is recorded by _note

            # Returns "sandbox": every client is the sandbox.
            def address_string(self):
                return "sandbox"

            # Answers a HEAD of a package or tarball path (headers only).
            def do_HEAD(self):
                self._answer(head=True)

            # Answers a GET of a package or tarball path.
            def do_GET(self):
                self._answer(head=False)

            # Answers code with the reason as JSON and records the request as refused.
            def _refuse(self, code: int, why: str) -> None:
                proxy._note(self.command, self.path, code, "refused", 0, why)
                body = json.dumps({"error": why}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            # Refuses POST (and PUT, DELETE and PATCH) with 405: only downloads are served.
            def do_POST(self):
                self._refuse(405, "only package and tarball downloads are served")

            do_PUT = do_DELETE = do_PATCH = do_POST

            # Serves a package document or tarball through RegistryProxy.fetch, with the query string
            # dropped. Refuses (403) a path that is not package- or tarball-shaped and any request for
            # pnpm itself. A package document is asked for in npm's abbreviated form when the client
            # accepts it.
            def _answer(self, head: bool) -> None:
                path = self.path.split("?", 1)[0]
                tarball = bool(_TARBALL.match(path))
                if not tarball and not _PACKAGE.match(path):
                    return self._refuse(403, "not a package or tarball path")
                if _PNPM_ITSELF.match(path):
                    return self._refuse(403, "pnpm itself is not served: Haskap runs the pnpm "
                                             "config/toolchains.yaml pins")
                corgi = "application/vnd.npm.install-v1+json" in (self.headers.get("Accept") or "")
                code, body, source = proxy.fetch(path, tarball=tarball, corgi=corgi)
                proxy._note(self.command, path, code, source, len(body))
                self.send_response(code)
                self.send_header("Content-Type", "application/octet-stream" if tarball
                                 else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        self.socket_path.unlink(missing_ok=True)
        self.server = _UnixHTTPServer(str(self.socket_path), Handler)
        os.chmod(self.socket_path, 0o600)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # Records one request in memory and, when set, appends it to log_path (write errors
    # ignored).
    def _note(self, method: str, path: str, code: int, source: str, size: int,
              why: str = "") -> None:
        row = {"ts": time.time(), "method": method, "path": path[:300], "status": code,
               "source": source, "bytes": size, **({"why": why} if why else {})}
        with self._lock:
            self.requests.append(row)
            if self.log_path is not None:
                with contextlib.suppress(OSError), open(self.log_path, "a") as fh:
                    fh.write(json.dumps(row) + "\n")

    # Returns the cache file for a path (SHA-256 of the path and the document form), under
    # tarballs/ or packages/.
    def _cached(self, path: str, tarball: bool, corgi: bool) -> Path:
        key = hashlib.sha256(f"{path}|{'corgi' if corgi else 'full'}".encode()).hexdigest()
        return self.cache / ("tarballs" if tarball else "packages") / key[:2] / key

    # Gets a package document or tarball.
    # Returns: (status, body, source), source being "cache", "upstream", "missing" or
    #   "error". A cached tarball is served from the cache; offline, only the cache is read
    #   (404 "missing" otherwise). Otherwise one GET to the upstream registry without
    #   credentials (60 s timeout); a body over MAX_BYTES gives 502; an upstream 404 gives 404
    #   "missing"; another upstream error or an unreachable upstream falls back to the cache,
    #   else 502.
    # Side effects: network request to the upstream registry; writes the cache file through a
    #   temporary file and rename.
    def fetch(self, path: str, *, tarball: bool, corgi: bool) -> tuple[int, bytes, str]:
        spot = self._cached(path, tarball, corgi)
        if tarball and spot.is_file():
            return 200, spot.read_bytes(), "cache"
        if self.offline:
            return ((200, spot.read_bytes(), "cache") if spot.is_file()
                    else (404, b'{"error":"not in the host cache"}', "missing"))
        req = urllib.request.Request(self.upstream + path, method="GET", headers={
            "Accept": ("application/vnd.npm.install-v1+json" if corgi else "application/json")
            if not tarball else "application/octet-stream",
            "User-Agent": "haskap-registry-proxy"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = resp.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                return 502, b'{"error":"too large"}', "error"
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, b'{"error":"Not found"}', "missing"
            return (200, spot.read_bytes(), "cache") if spot.is_file() else (
                502, json.dumps({"error": f"upstream answered {exc.code}"}).encode(), "error")
        except (urllib.error.URLError, OSError) as exc:
            return (200, spot.read_bytes(), "cache") if spot.is_file() else (
                502, json.dumps({"error": f"upstream unreachable: {exc}"[:300]}).encode(), "error")
        spot.parent.mkdir(parents=True, exist_ok=True)
        tmp = spot.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(body)
        tmp.replace(spot)
        return 200, body, "upstream"

    # Returns the requests served: their count, counts by source, the upstream, offline, and
    # up to 20 paths that were missing or refused.
    def summary(self) -> dict:
        with self._lock:
            rows = list(self.requests)
        by = {}
        for r in rows:
            by[r["source"]] = by.get(r["source"], 0) + 1
        return {"requests": len(rows), "by_source": by, "upstream": self.upstream,
                "offline": self.offline,
                "missing": sorted({r["path"] for r in rows if r["source"] == "missing"})[:20],
                "refused": sorted({r["path"] for r in rows if r["source"] == "refused"})[:20]}

    # Shuts the server down, closes it and removes its socket.
    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.socket_path.unlink(missing_ok=True)


# ------------------------------------------------------------------ inside the sandbox

# Inside the sandbox, listens on 127.0.0.1:port and relays each connection to the
# registry's Unix socket; started for the preparation step and stopped after it.
class Forwarder:
    # Binds 127.0.0.1:port and starts the accept loop in a daemon thread.
    # Errors: OSError when the port cannot be bound.
    def __init__(self, socket_path: str, port: int = LOCAL_PORT):
        self.socket_path = socket_path
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", port))
        self.listener.listen(32)
        self.port = port
        self._stop = False
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections until the listener closes, relaying each in its own thread.
    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            if self._conns.add(conn):
                threading.Thread(target=self._conns.serving(self._relay), args=(conn,),
                                 daemon=True).start()

    # Relays one connection to the registry's Unix socket in both directions, then closes
    # both ends; a connection is dropped when the socket cannot be reached.
    def _relay(self, conn: socket.socket) -> None:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(self.socket_path)
        except OSError:
            up.close()
            conn.close()
            return
        if not self._conns.add(up):       # stopped meanwhile: up is closed
            conn.close()
            return

        # Copies a to b until a ends or fails, then shuts b's writing side.
        def pipe(a: socket.socket, b: socket.socket) -> None:
            try:
                while chunk := a.recv(65536):
                    b.sendall(chunk)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    b.shutdown(socket.SHUT_WR)

        t = threading.Thread(target=pipe, args=(up, conn), daemon=True)
        t.start()
        pipe(conn, up)
        t.join(timeout=300)
        self._conns.done(up)
        conn.close()
        up.close()

    # Stops accepting connections (shuts the listener down and closes it, ending the accept
    # loop) and ends the relays still open (harness.runtime.served).
    def stop(self) -> None:
        from harness.runtime import served

        self._stop = True
        served.close(self.listener)
        self._conns.end()


# Returns npm's settings for the preparation step inside the sandbox: the registry at
# 127.0.0.1:port, empty user and global configuration (so no credential from either), a
# cache in /tmp, install scripts off, and audit, fund, update notifier and progress off.
# pnpm reads these too (pnpm_environment adds its own).
# Side effects: writes the empty /tmp/.haskap-npmrc-user and -global files.
def npm_environment(port: int = LOCAL_PORT) -> dict[str, str]:
    for name in ("user", "global"):
        Path(f"/tmp/.haskap-npmrc-{name}").write_text("")
    return {"npm_config_registry": f"http://127.0.0.1:{port}/",
            "npm_config_userconfig": "/tmp/.haskap-npmrc-user",
            "npm_config_globalconfig": "/tmp/.haskap-npmrc-global",
            "npm_config_cache": "/tmp/npm-cache", "npm_config_ignore_scripts": "true",
            "npm_config_audit": "false", "npm_config_fund": "false",
            "npm_config_update_notifier": "false", "npm_config_progress": "false",
            "npm_config_loglevel": "warn"}


# What a preparation's `pnpm install` is given on its command line (where
# pnpm takes it over a project's .npmrc and pnpm-workspace.yaml, which take
# over the environment): install scripts off, the project's pnpmfile (its
# code, which pnpm would otherwise run) not loaded, and never another pnpm.
PNPM_INSTALL_FLAGS = ("--ignore-scripts", "--ignore-pnpmfile",
                      "--config.manage-package-manager-versions=false")
_PNPM_IN = re.compile(r"(^|[\s/;&|(`'\"])(pnpm|pnpx)($|[\s;&|)`'\"])")


# Whether a step that is not itself pnpm runs pnpm or pnpx (a shell line, npx,
# corepack), where PNPM_INSTALL_FLAGS cannot be given.
def runs_pnpm_inside(argv: list[str]) -> bool:
    return bool(argv) and argv[0] != "pnpm" and any(_PNPM_IN.search(a) for a in argv)


# Returns pnpm's own settings for every step of a pnpm project inside the sandbox: its
# store, cache and state under /tmp, and manage-package-manager-versions off, so pnpm
# never fetches and runs the pnpm a project's packageManager names instead of the pinned
# one. pnpm 10 reads these from npm_config_* variables (not pnpm_config_*). A project's
# pnpm-workspace.yaml overrides the environment, so a preparation's pnpm install also
# gets PNPM_INSTALL_FLAGS on its command line, which is above both
# (tests/execution/test_pnpm_toolchain.py).
def pnpm_environment() -> dict[str, str]:
    return {"npm_config_store_dir": "/tmp/pnpm-store", "npm_config_cache_dir": "/tmp/pnpm-cache",
            "npm_config_state_dir": "/tmp/pnpm-state",
            "npm_config_manage_package_manager_versions": "false"}
