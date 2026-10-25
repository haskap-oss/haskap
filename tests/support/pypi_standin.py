# tests/support/pypi_standin.py
# Purpose: A package index stand-in: a PEP 503 simple index of tiny wheels served on 127.0.0.1.
# Used by: tests/execution/test_candidate_environments.py, tests/execution/test_launch_contract.py,
#   tests/security/test_python_index.py, tests/security/test_run_python_env.py,
#   tests/support/approval_path.py and 6 other test modules.
# Built in a scratch folder, so installs into a run's Python environment are tested without
# reaching PyPI. Each wheel is a pure-Python package `<name>` whose VALUE is "<name>-ok" and whose
# __version__ is its version, made by hand (a zip with its dist-info): nothing is built or
# downloaded. A name given as "<name>==<version>" adds that version (several versions of one
# package, for candidates that pin different ones). `requests` lists every path the index was
# asked for.

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import socket
import threading
import zipfile
from pathlib import Path


# The unpadded base64url SHA-256 of `data`, as a wheel's RECORD lists it.
def _digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


# Writes a wheel of package `name` at `version` in `folder`.
# Inputs: requires are the names it depends on, written as Requires-Dist.
# Returns: the wheel's path.
def wheel(folder: Path, name: str, version: str = "1.0", requires=()) -> Path:
    files = {
        f"{name}/__init__.py": f"VALUE = {name + '-ok'!r}\n__version__ = {version!r}\n",
        f"{name}-{version}.dist-info/METADATA":
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {r}\n" for r in requires),
        f"{name}-{version}.dist-info/WHEEL":
            "Wheel-Version: 1.0\nGenerator: haskap-test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = [f"{p},sha256={_digest(c.encode())},{len(c.encode())}" for p, c in files.items()]
    files[f"{name}-{version}.dist-info/RECORD"] = "\n".join(
        [*record, f"{name}-{version}.dist-info/RECORD,,"]) + "\n"
    out = Path(folder) / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(out, "w") as z:
        for path, text in files.items():
            z.writestr(path, text)
    return out


# The simple index, used as a context manager: `with Index(folder, ["tinypkg", ...]) as idx`;
# `idx.url` is the simple index. Entering builds the wheels and pages and starts the server on
# the first port of `ports` that binds (port 0, a free one, by default); exiting stops it.
class Index:
    # Stores the folder, the package entries, what each package requires and the ports to try.
    def __init__(self, folder: Path, names: list[str], *, ports=(0,),
                 requires: dict[str, list[str]] | None = None):
        self.folder = Path(folder)
        self.names = list(names)
        # What a package depends on (its wheels' Requires-Dist), by name.
        self.requires = dict(requires or {})
        self.ports = ports
        self.requests: list[str] = []
        self._server: http.server.ThreadingHTTPServer | None = None

    # Writes every wheel under files/ and the simple pages (with sha256 fragments) under simple/.
    def _build(self) -> None:
        files = self.folder / "files"
        files.mkdir(parents=True, exist_ok=True)
        simple = self.folder / "simple"
        simple.mkdir(exist_ok=True)
        links = []
        versions: dict[str, list[str]] = {}
        for entry in self.names:
            name, _, version = entry.partition("==")
            versions.setdefault(name, []).append(version or "1.0")
        for name, vs in versions.items():
            anchors = []
            for v in vs:
                w = wheel(files, name, v, self.requires.get(name, ()))
                sha = hashlib.sha256(w.read_bytes()).hexdigest()
                anchors.append(f'<a href="../../files/{w.name}#sha256={sha}">{w.name}</a>')
            (simple / name).mkdir(exist_ok=True)
            (simple / name / "index.html").write_text(
                "<html><body>" + "".join(anchors) + "</body></html>\n")
            links.append(f'<a href="{name}/">{name}</a>')
        (simple / "index.html").write_text("<html><body>" + "".join(links) + "</body></html>\n")

    # Builds the index and starts serving it on a daemon thread.
    # Returns: self.
    # Errors: OSError when none of the ports can be bound.
    # Side effects: records the port with testroot.note_port when that is available.
    def __enter__(self):
        self._build()
        folder, seen = str(self.folder), self.requests

        # Serves the index folder and records each GET path in `requests`.
        class Handler(http.server.SimpleHTTPRequestHandler):
            # Serves files from the index folder.
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=folder, **kw)

            # Records the path, then serves it.
            def do_GET(self):
                seen.append(self.path)
                return super().do_GET()

            # Silences the default request log.
            def log_message(self, *a):
                return None

        for port in self.ports:
            with contextlib.suppress(OSError):
                self._server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
                break
        if self._server is None:
            raise OSError(f"no free port in {self.ports}")
        with contextlib.suppress(Exception):
            from tests.support import testroot

            testroot.note_port(self.port)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    # The port it listens on.
    # Errors: AssertionError when it is not serving.
    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.server_address[1]

    # The simple index URL.
    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/simple"

    # Stops the server, if it runs.
    def __exit__(self, *exc) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


# Whether something accepts connections on 127.0.0.1:`port` (1 s timeout).
def reachable(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0
