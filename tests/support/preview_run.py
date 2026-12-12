# tests/support/preview_run.py
# Purpose: Runs an entry point that serves a page for the person (manifest sandbox.preview) in
#   its real jail, waits for its page's port in its preview bridge's list, and lets a test ask
#   it through the bridge as Haskap's previews do (harness.ui.previews), then stops the run as
#   the person would (Controls.stop).
# Used by: tests/entries/test_videolingo_adapter.py, tests/entries/test_promptfoo_adapter.py.

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.entries import broker
from harness.entries import run as entry_run
from harness.runtime import risk_checker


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


# The page being served: its bridge's port list, a GET through the bridge, and, once the
# block ends, the run's outcome.
class Served:
    def __init__(self, where: Path) -> None:
        self.where = where
        self.ports: list[int] = []
        self.outcome = None

    # Returns: The raw HTTP answer to GET ``path`` on loopback ``port`` in the jail (b"" when
    #   the bridge refuses the port); with ``body`` (JSON), to a POST of it.
    def get(self, port: int, path: str, body: dict | None = None) -> bytes:
        s = socket.socket(socket.AF_UNIX)
        here = Path.cwd()
        os.chdir(self.where)        # its socket's path, relative: a short one
        try:
            s.connect("bridge.sock")
        finally:
            os.chdir(here)
        s.settimeout(20)
        data = json.dumps(body).encode() if body is not None else b""
        s.sendall(f"{port}\n{'POST' if body is not None else 'GET'} {path} HTTP/1.1\r\n"
                  f"Host: localhost:{port}\r\nConnection: close\r\n".encode()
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


# Runs ``entry_id``'s ``point`` with ``task_text`` (and ``inputs``; ``runner`` in place of its
# own, ``on_event`` given its events) until ``port`` is listed by its bridge, yields a Served,
# then stops the run and records its outcome on it.
@contextmanager
def serving(entry_id: str, point: str, tmp_path: Path, task_text: str, port: int,
            inputs: dict[str, Path] | None = None, runner=None, on_event=None):
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(task_text, encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _NoModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    controls = entry_run.Controls()
    served = Served(tmp_path / "scratch" / entry_run.PREVIEW_DIR)
    box: dict = {}

    def go():
        box["outcome"] = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, **(inputs or {})}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            controls=controls, runner=runner, on_event=on_event)

    run = threading.Thread(target=go, daemon=True)
    run.start()
    try:
        deadline = time.monotonic() + 180
        while port not in served.ports and time.monotonic() < deadline and run.is_alive():
            try:
                served.ports = json.loads((served.where / "ports.json").read_text(encoding="utf-8")).get(
                    "ports", [])
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        yield served
    finally:
        controls.stop.set()
        run.join(120)
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        served.outcome = box.get("outcome")
