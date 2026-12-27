# tests/support/live_page.py
# Purpose: What a test does on a project's own page as the person would (adapters/_shared/page.py),
#   through its preview's bridge: its bar's addresses asked, a file saved in "Edit files", Done
#   pressed, and the page opened in the pinned Chrome with its scripts running (chrome_on: the
#   jail's port served on this computer as Haskap's previews serve it).
# Used by: tests/entries/test_own_pages.py.

from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
from pathlib import Path

from tests.support import preview_run

PRESS_DONE = """
  await page.getByRole("button", { name: "Done" }).click();
  await page.getByRole("button", { name: "Yes, I am done" }).click();
  await page.getByText("Finished. You can close this page").waitFor();
"""


# Returns: (status, body) of the raw HTTP answer ``raw``, a body sent in chunks put together.
def parts(raw: bytes) -> tuple[int, bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    if b"transfer-encoding: chunked" in head.lower():
        rest, body = body, b""
        while (size := int(rest.partition(b"\r\n")[0] or b"0", 16)):
            rest = rest.partition(b"\r\n")[2]
            body, rest = body + rest[:size], rest[size + 2:]
    return int(head.split(b" ")[1]), body


# Returns: (status, body) of ``path`` on ``port``, asked as a browser that opens it in a tab
#   (``tab``) or reads it from a page; a POST of ``body`` as the run's own page sends one.
def ask(page: preview_run.Served, port: int, path: str, body: dict | None = None,
        tab: bool = False) -> tuple[int, bytes]:
    s = preview_run.bridge_socket(page.where)
    s.settimeout(60)
    data = b"" if body is None else json.dumps(body).encode()
    s.sendall(f"{port}\n{'GET' if body is None else 'POST'} {path} HTTP/1.1\r\n"
              f"Host: localhost:{port}\r\nSec-Fetch-Dest: {'document' if tab else 'empty'}\r\n"
              f"Accept: text/html\r\nX-Haskap: 1\r\nContent-Length: {len(data)}\r\n\r\n".encode()
              + data)
    got = b""
    with contextlib.suppress(OSError):
        while chunk := s.recv(65536):
            got += chunk
    s.close()
    return parts(got)


# Saves ``text`` to the working copy's file ``path`` as "Edit files" does.
def save(page: preview_run.Served, port: int, path: str, text: str) -> None:
    code, got = ask(page, port, "/__haskap/file?path=" + path)
    mark = json.loads(got)["mark"] if code == 200 else ""
    code, got = ask(page, port, "/__haskap/file", {"path": path, "text": text, "mark": mark})
    assert code == 200, got


# Waits for the run to end once Done was pressed.
def ended(page: preview_run.Served) -> None:
    page.run.join(90)
    assert not page.run.is_alive()


# Serves the jail's ``port`` on the same port of this computer, as an open preview does, and gives
# a page of the pinned Chrome (``chrome``: its program) through playwright-core (``modules``: a
# node_modules that holds it): run(script) runs ``script`` (JavaScript with ``page`` in it, which
# may return a value) there. PRESS_DONE is what a script says to press Done as the person does.
@contextlib.contextmanager
def chrome_on(served: preview_run.Served, port: int, node: Path, modules: Path, chrome: Path):
    import subprocess

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)

    # Sends all ``a`` says to ``b``.
    def pipe(a, b):
        with contextlib.suppress(OSError):
            while data := a.recv(65536):
                b.sendall(data)
        for s in (a, b):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)

    # Joins each connection to the bridge.
    def take():
        while True:
            try:
                conn, _ = srv.accept()
                up = preview_run.bridge_socket(served.where)
            except OSError:
                return
            up.sendall(f"{port}\n".encode())
            threading.Thread(target=pipe, args=(conn, up), daemon=True).start()
            threading.Thread(target=pipe, args=(up, conn), daemon=True).start()

    threading.Thread(target=take, daemon=True).start()

    # Returns: What ``script`` returned, run in a new page of the browser.
    def run(script: str):
        program = f"""
import {{ createRequire }} from "node:module";
const {{ chromium }} = createRequire({json.dumps(str(modules) + '/')})("playwright-core");
const browser = await chromium.launch({{ executablePath: {json.dumps(str(chrome))},
  args: ["--no-sandbox", "--autoplay-policy=no-user-gesture-required"] }});
try {{
  const page = await (await browser.newContext()).newPage();
  const said = [];
  page.on("pageerror", (e) => said.push("page error: " + e.message));
  const base = "http://localhost:{port}";
  const got = await (async () => {{ {script} }})();
  console.log("RESULT " + JSON.stringify({{ got: got ?? null, said }}));
}} finally {{ await browser.close(); }}
"""
        done = subprocess.run([str(node), "--input-type=module", "-"], input=program, text=True,
                              capture_output=True, timeout=300, check=False)
        found = re.search(r"^RESULT (.*)$", done.stdout, re.MULTILINE)
        assert found, done.stdout[-2000:] + done.stderr[-4000:]
        return json.loads(found.group(1))

    try:
        yield run
    finally:
        srv.close()
