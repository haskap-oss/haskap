# adapters/hermes_agent_adapter/surfaces.py
# Purpose: Hermes Agent's editor and browser surfaces, started in its jail by its own Python with
#   its source on the path: its ACP server (`hermes acp`, for editors), its dashboard (`hermes
#   dashboard`, the browser web UI) and its Webapp (the browser-hosted Desktop its gateway serves
#   with webapp.enabled), each as upstream runs it, unmodified:
#   * its browser products (the dashboard's web UI, the TUI its Chat tab runs, the Webapp's
#     renderer) are built as its own `hermes dashboard` / `hermes webapp` build them (its
#     hermes_cli.source_build: its package manager's pinned Node and pnpm, each checked against
#     the sha256 its pm/lock.json records; its pnpm-lock.yaml installed --frozen-lockfile, every
#     package checked against its integrity; its own build scripts), in a writable copy of its
#     source in the run's scratch (its source is read-only in the jail) with its two workspace
#     packages its release keeps in apps/ (apps/shared, apps/desktop: install.data, by sha256);
#     each product is kept in the home Haskap keeps for it, per pinned commit, and built only
#     when missing; the command then runs with HERMES_WEB_DIST, HERMES_TUI_DIR and
#     HERMES_WEBAPP_DIST naming them (its documented prebuilt-bundle variables);
#   * `acp`: its ACP server speaks JSON-RPC on stdio to the editor that starts it. Here each
#     editor connection reaches it through Haskap's preview (only a browser or connector holding
#     the preview's cookie): a loopback listener in the jail answers a plain GET with how to
#     connect an editor (acp_connect.py on this computer, the preview's address), and an
#     `Upgrade: hermes-acp` request with 101, then starts one `hermes acp` for that connection
#     and joins the connection to its stdin and stdout (each session's cwd given as the run's
#     working copy, the folder its jail has; the connector maps it back to the editor's);
#   * `webapp`: its gateway serves the Webapp on an inner loopback port; a listener on its
#     outer port joins every connection to it, except a top-level visit to "/" from outside the
#     page (as Haskap's preview opens it) or to /__haskap/launch, which is sent on to a fresh
#     one-use launch link the gateway mints over its control socket (its own `hermes webapp`
#     link: /webapp/launch#ticket=..., spent once, within 60 seconds, by a connection of the
#     gateway's own user), so the preview opens the Webapp signed in as `hermes webapp` would.
#
#   python surfaces.py build --cache DIR --tree DIR --apps DIR --products web,tui -- CMD...
#   python surfaces.py acp --port P --workspace W -- CMD...
#   python surfaces.py webapp --port P --inner Q --home H [build options] -- CMD...
#
# Used by: adapters/hermes_agent_adapter/runner.py (its acp, dashboard and webapp entry points),
#   tests/entries/test_hermes_agent_adapter.py. Standard library, and upstream's own modules.

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

# Each product: (the folder its build writes in the source tree, the file that shows it is
#   built, relative to it; the variable naming it to Hermes, and whether that variable names
#   the folder holding it, as HERMES_TUI_DIR names the folder holding dist/).
PRODUCTS = {
    "web": ("hermes_cli/web_dist", "index.html", "HERMES_WEB_DIST", False),
    "tui": ("ui-tui/dist", "entry.js", "HERMES_TUI_DIR", True),
    "webapp": ("apps/desktop/dist-webapp", "index.html", "HERMES_WEBAPP_DIST", False),
}
# Its workspace packages its import leaves out and its frontends need (install.data).
APPS = ("shared", "desktop")
# The upgrade an editor connection asks for (acp_connect.py).
ACP_UPGRADE = "hermes-acp"
# Its ACP methods whose params name the session's working directory.
CWD_METHODS = ("session/new", "session/load", "session/resume", "session/list", "session/fork")
MAX_HEAD = 65536


# Returns: Where product ``name`` is kept in ``cache`` (the folder its variable names).
def kept_at(cache: Path, name: str) -> Path:
    return cache / name


# Returns: Whether product ``name`` is built and kept in ``cache``.
def built(cache: Path, name: str) -> bool:
    _out, marker, _var, nested = PRODUCTS[name]
    return (kept_at(cache, name) / ("dist" if nested else "") / marker).is_file()


# Builds each of ``products`` missing from ``cache`` with Hermes' own builders, in a writable copy
#   ``tree`` of its source ``src`` with its apps/ packages from ``apps``, and keeps each in
#   ``cache``.
# Errors: RuntimeError (or its builders' own errors) when a build fails.
def build(products: list[str], cache: Path, tree: Path, apps: Path, src: Path) -> None:
    want = [p for p in products if not built(cache, p)]
    if not want:
        return
    if not (tree / "package.json").is_file():
        shutil.copytree(src, tree, symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".haskap-upstream.json"))
        for name in APPS:
            if (apps / name).is_dir():
                shutil.copytree(apps / name, tree / "apps" / name, symlinks=True,
                                dirs_exist_ok=True)
        for d in tree.rglob("*"):
            if d.is_dir() and not d.is_symlink():
                d.chmod(0o755)
    from hermes_cli.source_build import (
        build_source_tui,
        build_source_web,
        build_source_webapp,
        prepare_source_dependencies,
        source_build_env,
    )

    print(f"Building Hermes Agent's {', '.join(want)} (once, kept for later runs)...",
          flush=True)
    env = source_build_env(explicit=True)
    spaces = tuple(w for w, p in (("ui-tui", "tui"), ("web", "web")) if p in want)
    if spaces:
        prepare_source_dependencies(tree, spaces, env=env, explicit=True)
    if "web" in want:
        build_source_web(tree, env=env)
    if "tui" in want:
        build_source_tui(tree, env=env)
    if "webapp" in want:
        build_source_webapp(tree, env=env, explicit=True)
    for name in want:
        out, marker, _var, nested = PRODUCTS[name]
        made = tree / out
        if not (made / marker).is_file():
            raise RuntimeError(f"its {name} build made no {out}/{marker}")
        dest = kept_at(cache, name)
        tmp = dest.with_name(dest.name + ".part")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(made, tmp / "dist" if nested else tmp, symlinks=True)
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)


# Returns: The environment naming each of ``products`` kept in ``cache`` to Hermes.
def product_env(products: list[str], cache: Path) -> dict[str, str]:
    return {PRODUCTS[p][2]: str(kept_at(cache, p)) for p in products}


# Returns: (the request line's method and target, its headers by lower-case name, what came
#   after its head) read from ``conn``; None when it closed first or sent no HTTP head.
def read_head(conn: socket.socket):
    buf = b""
    while b"\r\n\r\n" not in buf:
        got = conn.recv(4096)
        if not got or len(buf) > MAX_HEAD:
            return None
        buf += got
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    return parts[0].upper(), parts[1], headers, head + b"\r\n\r\n", rest


def _reply(conn: socket.socket, status: str, body: bytes = b"", kind: str = "text/plain",
           extra: dict | None = None) -> None:
    head = f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in (extra or {}).items())
    conn.sendall((head + f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                  "Connection: close\r\n\r\n").encode() + body)
    conn.close()


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Serves ``handle(conn)`` for each connection to 127.0.0.1:``port`` while ``alive()`` holds.
def serve(port: int, handle, alive) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # (On Windows SO_REUSEADDR would let another program take the port while it is served.)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if sys.platform == "win32"
                   else socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(32)
    srv.settimeout(1.0)
    while alive():
        try:
            conn, _ = srv.accept()
        except TimeoutError:
            continue
        except OSError:
            break
        threading.Thread(target=_guarded, args=(handle, conn), daemon=True).start()
    srv.close()


def _guarded(handle, conn: socket.socket) -> None:
    try:
        handle(conn)
    except OSError:
        try:
            conn.close()
        except OSError:
            pass


# ------------------------------------------------------------------ acp


# Returns: The JSON-RPC line ``line`` (bytes) from an editor with each session's cwd given as
#   ``workspace`` (the run's working copy; an editor's folder is not in the jail).
def editor_line(line: bytes, workspace: str) -> bytes:
    try:
        msg = json.loads(line)
    except ValueError:
        return line
    if isinstance(msg, dict) and msg.get("method") in CWD_METHODS \
            and isinstance(msg.get("params"), dict) and "cwd" in msg["params"]:
        msg["params"]["cwd"] = workspace
        return (json.dumps(msg, ensure_ascii=False) + "\n").encode()
    return line


# The help page a browser holding the preview's cookie sees: how to connect an editor.
def acp_page(port: int, headers: dict, here: str) -> bytes:
    import html
    import shlex

    # The preview's cookie (harness.ui.previews: haskap_preview_<its port on this computer>,
    # the same as the jail's), which its one-time address sets.
    token, at = "", port
    for c in headers.get("cookie", "").split(";"):
        k, _, v = c.strip().partition("=")
        if k.startswith("haskap_preview_") and k[15:].isdigit():
            token, at = v, int(k[15:])
            if at == port:
                break
    url = f"http://localhost:{at}/?__haskap_preview={token}"
    connect = str(Path(here) / "acp_connect.py")
    args = json.dumps(["-I", connect, url])
    # The editor's Python: the system's; on Windows, which may have none, Hermes' own.
    python, join = "python3", shlex.join
    if sys.platform == "win32":
        python, join = sys._base_executable, subprocess.list2cmdline
    return f"""<!doctype html><meta charset="utf-8"><title>Hermes Agent: ACP</title>
<body style="font-family: system-ui, sans-serif; max-width: 46em; margin: 2em auto; line-height: 1.5">
<h1>Hermes Agent's ACP server</h1>
<p>Your editor reaches Hermes Agent in its sandbox through this preview while the run is open.
Add it to your editor as an ACP agent with this command (it works until you close this
preview):</p>
<pre style="white-space: pre-wrap; background: #8881; padding: 1em">{html.escape(join([python, "-I", connect, url]))}</pre>
<p>Zed (settings.json):</p>
<pre style="white-space: pre-wrap; background: #8881; padding: 1em">"agent_servers": {{
  "Hermes Agent (Haskap)": {{"command": {html.escape(json.dumps(python))}, "args": {html.escape(args)}}}
}}</pre>
<p>Open the same project in your editor as this run's working copy: Hermes works on the
run's copy of it, and its changes are the run's change.</p>
</body>""".encode()


# Serves one connection to its ACP listener: a GET answered with ``acp_page``; an upgrade
#   joined to a `hermes acp` of its own (``command``) in ``workspace``, its stderr appended to
#   ``log``.
def acp_connection(conn: socket.socket, port: int, command: list[str], workspace: str,
                   here: str, log: Path) -> None:
    got = read_head(conn)
    if got is None:
        return conn.close()
    method, _target, headers, _head, rest = got
    if headers.get("upgrade", "").lower() != ACP_UPGRADE:
        if method in ("GET", "HEAD"):
            return _reply(conn, "200 OK", acp_page(port, headers, here), "text/html")
        return _reply(conn, "405 Method Not Allowed")
    conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: hermes-acp\r\n"
                  f"Connection: Upgrade\r\nX-Hermes-Workspace: {workspace}\r\n\r\n").encode())
    conn.settimeout(None)
    with open(log, "ab") as err:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=err, cwd=workspace)

    def editor_to_hermes():
        buf = rest
        try:
            while True:
                while b"\n" in buf:
                    line, _, buf = buf.partition(b"\n")
                    proc.stdin.write(editor_line(line + b"\n", workspace))
                    proc.stdin.flush()
                got = conn.recv(65536)
                if not got:
                    break
                buf += got
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    threading.Thread(target=editor_to_hermes, daemon=True).start()
    try:
        while True:
            data = proc.stdout.read1(65536)
            if not data:
                break
            conn.sendall(data)
    except OSError:
        pass
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


# ------------------------------------------------------------------ webapp


# Returns: Whether request ``target`` with ``headers`` is a top-level visit that should open
#   the Webapp through a fresh launch link: /__haskap/launch, or "/" reached from outside the
#   page (Haskap's preview, a bookmark, a reload), never the Webapp's own return to "/" after
#   its launch page (same-origin).
def wants_launch(method: str, target: str, headers: dict) -> bool:
    path = target.split("?", 1)[0]
    if method != "GET":
        return False
    if path == "/__haskap/launch":
        return True
    return (path == "/" and headers.get("sec-fetch-site", "none") != "same-origin"
            and headers.get("sec-fetch-dest", "document") == "document")


# Returns: A fresh one-use launch link's path and fragment from the gateway serving ``home``
#   (its control socket's webapp-launch, as `hermes webapp` asks for it).
# Errors: RuntimeError saying why when it gives none.
def launch_link(home: Path) -> str:
    from urllib.parse import urlsplit

    from hermes_cli.webapp_launcher import GatewayUnreachable, _control

    try:
        response = _control(home, "webapp-launch", {})
    except GatewayUnreachable as exc:
        raise RuntimeError(f"its gateway does not answer yet ({exc})") from exc
    if not response.get("ok"):
        raise RuntimeError(str(response.get("error") or "its gateway gave no launch link"))
    u = urlsplit(str(response["result"]["url"]))
    return u.path + (f"?{u.query}" if u.query else "") + (f"#{u.fragment}" if u.fragment else "")


# Waits (up to ``wait_s``) until the gateway's Webapp on loopback ``inner`` serves its pages
#   (it answers 503 "gateway_not_ready" while it starts), so a launch link is spent on a page
#   that opens.
# Errors: RuntimeError when it does not in time.
def ready(inner: int, wait_s: float = 90.0) -> None:
    import urllib.error
    import urllib.request

    end = time.monotonic() + wait_s
    why = "it does not answer"
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{inner}/webapp/launch", timeout=5):
                return
        except urllib.error.HTTPError as exc:
            if exc.code != 503:
                return
            why = "it is starting"
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError(why)


# Serves one connection to the Webapp's outer port: a launch visit sent on to a fresh launch
#   link; anything else joined to its gateway's inner port.
def webapp_connection(conn: socket.socket, inner: int, home: Path) -> None:
    got = read_head(conn)
    if got is None:
        return conn.close()
    method, target, headers, head, rest = got
    if wants_launch(method, target, headers):
        try:
            ready(inner)
            where = launch_link(home)
        except RuntimeError as exc:
            return _reply(conn, "503 Service Unavailable",
                          f"Hermes Agent's Webapp is starting: {exc}. Reload in a moment.\n"
                          .encode(), extra={"Retry-After": "2"})
        return _reply(conn, "302 Found", extra={"Location": where,
                                                "Referrer-Policy": "no-referrer"})
    up = socket.create_connection(("127.0.0.1", inner), timeout=10)
    up.settimeout(None)
    conn.settimeout(None)
    up.sendall(head + rest)
    threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
    _pipe(up, conn)


# ------------------------------------------------------------------ main


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("surfaces.py: no command after --", file=sys.stderr)
        return 2
    i = argv.index("--")
    own, command = argv[:i], argv[i + 1:]
    p = argparse.ArgumentParser(prog="surfaces.py")
    p.add_argument("mode", choices=("build", "acp", "webapp"))
    p.add_argument("--cache", default="")
    p.add_argument("--tree", default="")
    p.add_argument("--apps", default="")
    p.add_argument("--src", default="")
    p.add_argument("--products", default="")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--inner", type=int, default=0)
    p.add_argument("--home", default="")
    p.add_argument("--workspace", default="")
    p.add_argument("--log", default="")
    a = p.parse_args(own)
    products = [x for x in a.products.split(",") if x]
    env = dict(os.environ)
    if products:
        cache = Path(a.cache)
        cache.mkdir(parents=True, exist_ok=True)
        try:
            build(products, cache, Path(a.tree), Path(a.apps), Path(a.src))
        except Exception as exc:  # noqa: BLE001 - its builders raise several kinds
            import traceback

            # (In its output, which the run keeps, and on its stderr.)
            print(f"Hermes Agent's {', '.join(products)} could not be built: {exc}", flush=True)
            traceback.print_exc()
            return 1
        env.update(product_env(products, cache))
    if a.mode == "build":
        if sys.platform == "win32":
            # (Windows has no exec: os.execve would end this process at once.)
            return subprocess.call(command, env=env)
        os.execve(command[0], command, env)
    here = str(Path(__file__).resolve().parent)
    if a.mode == "acp":
        log = Path(a.log or os.devnull)
        print(f"Hermes Agent's ACP server is open for editors on port {a.port}.", flush=True)
        os.environ.update(env)
        serve(a.port, lambda c: acp_connection(c, a.port, command, a.workspace, here, log),
              lambda: True)
        return 0
    # webapp: its gateway, and the listener in front of it while it runs.
    proc = subprocess.Popen(command, env=env)
    os.environ.update(env)
    threading.Thread(target=serve, args=(a.port, lambda c: webapp_connection(
        c, a.inner, Path(a.home)), lambda: proc.poll() is None), daemon=True).start()
    print(f"Hermes Agent's Webapp is served on port {a.port}.", flush=True)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return proc.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
