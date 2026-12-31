# tests/support/preview_run.py
# Purpose: Runs an entry point that serves a page for the person (manifest sandbox.preview) in
#   its real jail, waits for its page's port in its preview bridge's list, and lets a test ask
#   it through the bridge as Haskap's previews do (harness.ui.previews), then stops the run as
#   the person would (Controls.stop). On Windows the bridge's socket is reached as
#   harness.ui.previews reaches it there (winsock_unix), and the broker's folder is made in the
#   system's temporary folder (there is no /tmp).
# Used by: tests/entries/test_videolingo_adapter.py, tests/entries/test_promptfoo_adapter.py,
#   tests/entries/test_shinka_evolve_adapter.py, tests/entries/test_bambooai_adapter.py,
#   tests/support/agent_runs.py.

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.entries import broker
from harness.entries import run as entry_run
from harness.runtime import risk_checker

# The person's project the runs of a test work on (harness.entries.project_names), each in a working
# copy of its own, as a real one has.
PROJECT = "a-project-0123456789abcdef0123"


class _NoModel(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


class _Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Returns: A socket connected to the preview bridge of run folder ``where`` (its bridge.sock;
#   on Windows, whose Python names no AF_UNIX, through Winsock's: harness.runtime.winsock_unix).
def bridge_socket(where: Path) -> socket.socket:
    if sys.platform == "win32":
        from harness.runtime import winsock_unix

        return winsock_unix.unix_connect(str(where / "bridge.sock"), 20)
    s = socket.socket(socket.AF_UNIX)
    if sys.platform == "linux":
        # Its folder by a descriptor: a short path, and no change of folder another thread sees.
        fd = os.open(where, os.O_PATH | os.O_DIRECTORY)
        try:
            s.connect(f"/proc/self/fd/{fd}/bridge.sock")
        finally:
            os.close(fd)
        return s
    here = Path.cwd()
    os.chdir(where)        # its socket's path, relative: a short one
    try:
        s.connect("bridge.sock")
    finally:
        os.chdir(here)
    return s


# The page being served: its bridge's port list, a GET through the bridge, and, once the
# block ends, the run's outcome.
class Served:
    def __init__(self, where: Path) -> None:
        self.where = where
        self.ports: list[int] = []
        self.outcome = None
        # The run's thread, for a program that ends by itself.
        self.run: threading.Thread | None = None

    # Returns: The raw HTTP answer to GET ``path`` on loopback ``port`` in the jail (b"" when
    #   the bridge refuses the port); with ``body`` (JSON), to a POST of it; ``cookie`` sent
    #   with either; ``accept``: what a browser asks a page with.
    def get(self, port: int, path: str, body: dict | None = None, cookie: str = "",
            accept: str = "") -> bytes:
        s = bridge_socket(self.where)
        s.settimeout(20)
        data = json.dumps(body).encode() if body is not None else b""
        s.sendall(f"{port}\n{'POST' if body is not None else 'GET'} {path} HTTP/1.1\r\n"
                  f"Host: localhost:{port}\r\nConnection: close\r\n".encode()
                  + (f"Cookie: {cookie}\r\n".encode() if cookie else b"")
                  + (f"Accept: {accept}\r\n".encode() if accept else b"")
                  + (f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n"
                     .encode() if body is not None else b"") + b"\r\n" + data)
        got = b""
        try:
            while chunk := s.recv(65536):
                got += chunk
        except OSError:
            pass
        s.close()
        return got


# Runs ``entry_id``'s ``point`` with ``task_text`` (None for no task; and ``inputs``; ``runner`` in place of its
# own, ``on_event`` given its events, ``model`` a request handler standing in for the provider,
# ``checker`` for Haskap's safety check; ``provider`` and ``named``, or ``via`` for both: the run's
# provider and model, by an API key; ``scratch`` its scratch folder in place of ``tmp_path``'s; ``project`` the
# name of the project it is told)
# until ``port`` is listed by its bridge, yields a Served, then stops the run and records its
# outcome on it.
@contextmanager
def serving(entry_id: str, point: str, tmp_path: Path, task_text: str, port: int,
            inputs: dict[str, Path] | None = None, runner=None, on_event=None, model=None,
            checker=None, provider: str = "openai", named: str = "openai/gpt-4.1-mini",
            via: tuple[str, str] | None = None, scratch: Path | None = None,
            project: str = PROJECT):
    from harness.runtime import proxy

    scratch = scratch or tmp_path / "scratch"

    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    provider, named = via or (provider, named)
    task.write_text(task_text or "", encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), model or _NoModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    controls = entry_run.Controls()
    served = Served(scratch / entry_run.PREVIEW_DIR)
    box: dict = {}

    def go():
        box["outcome"] = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider, workspace=ws,
            outputs_dir=tmp_path / "out", scratch=scratch,
            inputs={**({"task": task} if task_text is not None else {}), **(inputs or {})},
            connection="api_key", model=named, checker=checker or _Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, controls=controls, runner=runner, on_event=on_event,
            project=project)

    run = threading.Thread(target=go, daemon=True)
    run.start()
    try:
        # (Up to half an hour: on Windows a jail's start waits for the access-list lock every
        # launch on the PC shares, behind every other launch there, and its access lists are
        # put on a large installation, as ZAP's release and Java are, before its program
        # starts. It ends as soon as the page listens, or the run ends.)
        deadline = time.monotonic() + 1800
        while port not in served.ports and time.monotonic() < deadline and run.is_alive():
            try:
                served.ports = json.loads((served.where / "ports.json").read_text(encoding="utf-8")).get(
                    "ports", [])
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        served.run = run
        yield served
    finally:
        controls.stop.set()
        run.join(120)
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        served.outcome = box.get("outcome")
