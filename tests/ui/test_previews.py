# tests/ui/test_previews.py
# Purpose: Checks an entry's live preview (manifest sandbox.preview): the in-jail bridge
#   (adapters/_shared/injail/preview_bridge.py) lists the loopback ports listening and joins a
#   connection to the port its first line names, refusing Haskap's own and ports under 1024; the
#   broker starts it in front of the entry's command with its folder bound; the run's previews
#   are read from its steps' folders; and a preview served on this computer's same port is
#   refused without its cookie, sets it from its one-time address, and with it reaches the
#   bridge for that port; a port in use is said plainly.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The bridge runs here outside a jail, against a local server; the in-jail side of a preview is
# a stand-in bridge on a Unix socket.

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import paths
from harness.entries import broker, install
from harness.ui import previews
from tests.support.browser import CHROME, Page

BRIDGE = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / \
    "preview_bridge.py"
CONFINE = BRIDGE.parent / "confine.py"
# The broker's command line that starts the bridge is a Linux jail's (bubblewrap, a machine's,
# the Mac's Linux VM); on Windows the bridge runs in the AppContainer's job, checked below.
LINUX_JAIL = pytest.mark.skipif(sys.platform == "win32",
                                reason="a bubblewrap command line; Windows' jail is checked by "
                                       "test_on_windows_the_bridge_serves_a_page_from_its_jail")


# Returns: The bridge's own options this platform needs (on Windows the module that makes its
#   Unix socket, its Python having no socket.AF_UNIX, and the one that closes it to the jail's
#   other programs).
def _bridge_opts() -> list[str]:
    if sys.platform != "win32":
        return []
    from harness.runtime import winsock_unix

    return ["--unix-module", str(Path(winsock_unix.__file__).resolve()),
            "--confine-module", str(CONFINE)]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_the_bridge_lists_ports_and_joins_a_connection_to_the_one_named(tmp_path):
    port, other = _free_port(), _free_port()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hello from the jail\n", encoding="utf-8")
    where = tmp_path / "preview"
    where.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-I", str(BRIDGE), str(where), "--exclude", str(other),
         *_bridge_opts(), "--",
         sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(site)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _until(lambda: port in previews.ports_in(where))
        c = previews.connect(where)
        c.sendall(f"{port}\nGET /index.html HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        got = b""
        while chunk := c.recv(65536):
            got += chunk
        assert b"200" in got.split(b"\r\n", 1)[0] and b"hello from the jail" in got
        # Haskap's own port and a port under 1024 are refused.
        for bad in (other, 80):
            c = previews.connect(where)
            c.sendall(f"{bad}\n".encode())
            assert c.recv(10) == b""
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# A server listening on [::1] alone (a "localhost" that resolved to IPv6 only, as DuckDB's UI
# does) is listed and reached too.
def test_the_bridge_reaches_a_server_on_ipv6_loopback(tmp_path):
    try:
        probe = socket.socket(socket.AF_INET6)
        probe.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback here")
    port = probe.getsockname()[1]
    probe.close()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hello over ipv6\n", encoding="utf-8")
    where = tmp_path / "preview"
    where.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-I", str(BRIDGE), str(where), *_bridge_opts(), "--", sys.executable,
         "-m", "http.server", str(port), "--bind", "::1", "--directory", str(site)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _until(lambda: port in previews.ports_in(where))
        c = previews.connect(where)
        c.sendall(f"{port}\nGET /index.html HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        got = b""
        while chunk := c.recv(65536):
            got += chunk
        assert b"200" in got.split(b"\r\n", 1)[0] and b"hello over ipv6" in got
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# On Windows the bridge runs in the entry's AppContainer (whose loopback only its own processes
# reach) beside the server it reaches; its launcher, outside the container, lists the ports the
# jail's job listens on (the plan's preview, as the broker gives it); Haskap reaches the page
# from outside through the bridge's Unix socket.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' jail")
def test_on_windows_the_bridge_serves_a_page_from_its_jail(tmp_path):
    from harness.platform.windows import windows_jail
    from harness.runtime import jail, winsock_unix

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    port = _free_port()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hello from the container\n", encoding="utf-8")
    where = tmp_path / "preview"
    where.mkdir()
    unix_py = str(Path(winsock_unix.__file__).resolve())
    layout = jail.JailSpec(chdir=site, mounts=(jail.ro(site), jail.rw(where), jail.ro(BRIDGE),
                                               jail.ro(Path(unix_py)), jail.ro(CONFINE)))
    made = windows_jail.build(layout, [sys.executable, "-I", str(BRIDGE), str(where),
                                       "--unix-module", unix_py, "--confine-module",
                                       str(CONFINE), "--", sys.executable, "-m",
                                       "http.server", str(port), "--bind", "127.0.0.1",
                                       "--directory", str(site)])
    made.plan.update(inherit_env=True, aliases=[list(a) for a in made.aliases],
                     preview={"dir": str(where), "exclude": [18080]})
    made.write_plan(None)
    env = {k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}
    proc = subprocess.Popen(made.argv, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        _until(lambda: port in previews.ports_in(where), timeout=240)
        c = previews.connect(where)
        c.sendall(f"{port}\nGET /index.html HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        got = b""
        while chunk := c.recv(65536):
            got += chunk
        assert b"200" in got.split(b"\r\n", 1)[0] and b"hello from the container" in got
        # From outside the container the page itself is not reached: only through the bridge.
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=3).close()
    finally:
        proc.kill()
        proc.wait(timeout=30)
        made.close()


# Returns: Where the bridge's command starts in the jail's command line ``cmd`` (after its own
#   read-only mount, which it must have whatever the entry binds).
def _bridge_at(cmd: list[str]) -> int:
    at = [k for k, c in enumerate(cmd) if c == str(BRIDGE.resolve())]
    assert cmd[at[0] - 1:at[0] + 2] == ["--ro-bind", str(BRIDGE.resolve()),
                                        str(BRIDGE.resolve())], cmd
    return at[-1]


@LINUX_JAIL
def test_the_broker_starts_the_bridge_before_an_entrys_command(tmp_path, monkeypatch):
    from tests.entries.test_impeccable_pack import _standin_install

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    _standin_install(inst)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    where = tmp_path / "run" / "scratch" / previews.DIR
    req = {"op": "launch", "entry": "claude-code", "pack": "impeccable",
           "proxy_socket": "/tmp/relay.sock", "preview_dir": str(where),
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    cmd, _env, _tok = b.command(req)
    i = _bridge_at(cmd)
    # Haskap's own ports in the jail: its proxy's and its web forwarder's and DNS answerer's.
    from harness.runtime import jail

    assert cmd[i + 1] == str(where.resolve()) and cmd[i + 2:i + 8] == [
        "--exclude", str(broker.PROXY_PORT), "--exclude", str(jail.WEB_TCP_PORT),
        "--exclude", str(jail.WEB_DNS_PORT)]
    assert cmd[i + 8:i + 10] == ["--", "/bin/true"]
    # Its own plumbing's ports (LaunchPlan.preview_exclude) too; a port that is not one, refused.
    req["plan"]["preview_exclude"] = [8880, 8000]
    cmd, _env, _tok = b.command(req)
    i = _bridge_at(cmd)
    assert cmd[i + 8:i + 14] == ["--exclude", "8880", "--exclude", "8000", "--", "/bin/true"]
    for bad in (80, "8880", True):
        req["plan"]["preview_exclude"] = [bad]
        with pytest.raises(broker.Refused, match="not a port"):
            b.command(req)
    del req["plan"]["preview_exclude"]
    j = cmd.index(str(where.resolve()))
    assert cmd[j - 1] == "--bind" and where.is_dir()
    # A preview folder it may not write is refused.
    req["preview_dir"] = str(tmp_path / "elsewhere")
    with pytest.raises(broker.Refused, match="preview folder"):
        b.command(req)


@LINUX_JAIL
def test_a_preview_dials_home_only_from_a_machine_or_the_macs_linux_vm(tmp_path, monkeypatch):
    from tests.entries.test_impeccable_pack import _standin_install

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    _standin_install(inst)
    (ptmp / "relay.sock").touch()
    (ptmp / "dial.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    where = tmp_path / "run" / "scratch" / previews.DIR
    req = {"op": "launch", "entry": "claude-code", "pack": "impeccable",
           "proxy_socket": "/tmp/relay.sock", "preview_dir": str(where),
           "preview_socket": "/tmp/dial.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    # On this computer a jail's preview is served here: a socket home is refused.
    here = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    with pytest.raises(broker.Refused, match="socket home"):
        here.command(req)
    # Haskap's broker in a Mac's Linux VM: its bridge dials the Mac through the forwarded socket.
    vm = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"],
                       dials_home=True)
    cmd, _env, _tok = vm.command(req)
    i = _bridge_at(cmd)
    assert cmd[cmd.index(broker.PREVIEW_DIAL_INSIDE) - 2:cmd.index(broker.PREVIEW_DIAL_INSIDE)
               + 1] == ["--bind", str((ptmp / "dial.sock").resolve()), broker.PREVIEW_DIAL_INSIDE]
    assert "--dial" in cmd[i:] and cmd[cmd.index("--dial", i) + 1] == broker.PREVIEW_DIAL_INSIDE
    # Without a socket home, the VM's broker serves no preview there (none would reach the Mac).
    del req["preview_socket"]
    cmd, _env, _tok = vm.command(req)
    assert str(BRIDGE.resolve()) not in cmd


class _StandinBridge:
    # A stand-in for the bridge in a jail: a Unix socket that answers each connection with the
    # port it was asked for and the request line it was given.
    def __init__(self, where: Path, ports):
        where.mkdir(parents=True, exist_ok=True)
        self.where = where
        self.ports = ports
        self.says()
        if sys.platform == "win32":
            # (Python names no AF_UNIX on Windows; Winsock has it, as previews reaches it.)
            from harness.runtime import winsock_unix

            self.srv = winsock_unix.unix_listen(str(where / "bridge.sock"), 8)
        else:
            self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            fd = os.open(where, os.O_PATH | os.O_DIRECTORY)
            try:
                self.srv.bind(f"/proc/self/fd/{fd}/bridge.sock")
            finally:
                os.close(fd)
            self.srv.listen(8)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            data = b""
            while b"\r\n\r\n" not in data:
                got = conn.recv(4096)
                if not got:
                    break
                data += got
            port, _, rest = data.partition(b"\n")
            body = b"jail port " + port + b": " + rest.split(b"\r\n", 1)[0]
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                         + b"\r\nConnection: close\r\n\r\n" + body)
            conn.close()

    # Says its ports again, as the bridge does while it runs.
    def says(self):
        doc = {"ports": self.ports, "at": time.time()}
        (self.where / "ports.json").write_text(json.dumps(doc), encoding="utf-8")

    def close(self):
        self.srv.close()


def test_a_preview_is_served_only_to_the_browser_that_opened_it(tmp_path):
    port = _free_port()
    run = tmp_path / "run"
    stand = _StandinBridge(run / "host" / "nodes" / "impeccable-1" / "scratch" / previews.DIR,
                           [port])
    try:
        assert previews.of_run(run) == [{"step": "impeccable-1", "port": port, "open": False,
                                          "url": f"http://localhost:{port}/"}]
        assert previews.open_preview(run, "impeccable-1", port + 1)[0] == 404
        status, got = previews.open_preview(run, "impeccable-1", port)
        assert status == 200 and got["url"].startswith(f"http://localhost:{port}/?")
        token = got["url"].split(previews.QUERY + "=", 1)[1]
        assert previews.of_run(run)[0]["open"] is True

        def ask(path, cookie=""):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()

        assert ask("/")[0] == 403
        assert ask(f"/?{previews.QUERY}=wrong")[0] == 403
        status, headers, _ = ask(f"/page?a=1&{previews.QUERY}={token}")
        assert status == 302 and headers["Location"] == "/page?a=1"
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        assert cookie == f"haskap_preview_{port}={token}" and "HttpOnly" in headers["Set-Cookie"]
        status, _, body = ask("/page?a=1", cookie)
        assert status == 200 and body == f"jail port {port}: GET /page?a=1 HTTP/1.1".encode()
        assert ask("/", f"haskap_preview_{port}=other")[0] == 403
        # Opened again: the same preview, its address given again.
        assert previews.open_preview(run, "impeccable-1", port)[1]["url"] == got["url"]
        assert previews.close_preview(port) and not previews.close_preview(port)
    finally:
        previews.close_preview(port)
        stand.close()


# A browser sends the cookies of one port of this computer to all of them, so a page a run shows can ask a
# preview of another run's anything, and the person's terminal of its own: by the page it says it is from,
# those are refused. A run's pages ask each other. No page's server is given a preview's cookie.
def test_a_page_of_one_run_asks_nothing_of_anothers(tmp_path):
    from harness.entries import terminal_words

    ports = {name: _free_port() for name in ("page", "server", "terminal", "other")}
    stands, cookies = [], {}
    scratch = {name: tmp_path / run / "host" / "nodes" / "s-1" / "scratch"
               for name, run in (("page", "one"), ("server", "one"), ("terminal", "one"), ("other", "two"))}
    stands.append(_StandinBridge(scratch["page"] / previews.DIR, [ports[n] for n in ("page", "server", "terminal")]))
    stands.append(_StandinBridge(scratch["other"] / previews.DIR, [ports["other"]]))
    terminal_words.begin_key(scratch["terminal"], ports["terminal"], "token")

    def ask(name, from_="", host="localhost"):
        c = http.client.HTTPConnection("127.0.0.1", ports[name], timeout=10)
        c.request("GET", "/", headers={"Cookie": "; ".join([*cookies.values(), "own=1"]), **(
            {"Origin": f"http://{host}:{ports[from_]}" if from_ in ports else from_} if from_ else {})})
        return c.getresponse().status

    try:
        for name, port in ports.items():
            url = previews.open_preview(scratch[name].parents[3], "s-1", port)[1]["url"]
            cookies[name] = f"haskap_preview_{port}=" + url.split(previews.QUERY + "=", 1)[1]
        assert [ask(n, n) for n in ports] == [200] * 4 and ask("terminal", "terminal", "127.0.0.1") == 200
        assert ask("server") == ask("server", "page") == ask("server", "http://localhost:1") == 200
        assert [ask("server", "other"), ask("other", "page"), ask("terminal", "other")] == [403] * 3
        assert [ask("terminal", x) for x in ("page", "http://localhost:1", "null", "http://[")] == [403] * 4
        previews.close_preview(ports["other"])
        assert ask("server", "other") == 403
        assert previews._without_ours(
            b"GET / HTTP/1.1\r\nCookie: haskap_preview_1=a; own=1; b=2\r\ncookie: haskap_preview_2=b\r\nX: y\r\n\r\nrest"
        ) == b"GET / HTTP/1.1\r\nCookie: own=1; b=2\r\nX: y\r\n\r\nrest"
    finally:
        for port in ports.values():
            previews.close_preview(port)
        for stand in stands:
            stand.close()


# What a browser says when it says no Origin: the page it is from (Referer), or, when that page keeps it back, only that
# it is on another port of this computer (Sec-Fetch-Site).
def test_a_page_that_says_no_origin_is_told_by_its_address(tmp_path):
    from harness.entries import terminal_words

    page, own, terminal, other = (_free_port() for _ in range(4))
    at = {run: tmp_path / run / "host" / "nodes" / "s-1" / "scratch" for run in ("one", "two")}
    stands = [_StandinBridge(at["one"] / previews.DIR, [page, own, terminal]),
              _StandinBridge(at["two"] / previews.DIR, [other])]
    terminal_words.begin_key(at["one"], terminal, "key")
    tokens = {}

    def ask(port: int, *fields: str, path="/", cookie="", method="GET") -> int:
        cookie = cookie or f"haskap_preview_{port}={tokens[port]}"
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall("\r\n".join([f"{method} {path} HTTP/1.1", f"Cookie: {cookie}", *fields, "", ""]).encode("latin-1"))
            # (Answered at once, whatever it says: a browser waits for ever.)
            return int(c.recv(4096).split(b" ")[1])

    def of(port: int) -> str:
        return f"Referer: http://localhost:{port}/a/page?q=1"

    near, nobody = "Sec-Fetch-Site: same-site", "Origin: null"
    opened = (near, "Sec-Fetch-Mode: navigate", "Sec-Fetch-Dest: document")
    try:
        for port in (page, own, terminal, other):
            run = tmp_path / ("two" if port == other else "one")
            tokens[port] = previews.open_preview(run, "s-1", port)[1]["url"].split(previews.QUERY + "=", 1)[1]
        for port in (page, terminal):
            # Its own page; Haskap's window, and a link from elsewhere; a page opened by itself.
            for fields in ([of(port)], [of(port), "Sec-Fetch-Site: same-origin"], [of(1), near], opened, [],
                           ["Referer: https://example.org/", "Sec-Fetch-Site: cross-site"], ["Sec-Fetch-Site: none"],
                           ["Sec-Fetch-Site: cross-site", *opened[1:]], ["Referer: ", *opened],
                           [nobody, "Sec-Fetch-Site: same-origin"], [nobody, of(port), near]):
                assert ask(port, *fields) == 200, (port, fields)
            assert ask(port, nobody, "Sec-Fetch-Site: same-origin", *opened[1:], method="POST") == 200
            # Another run's page, also of one that is closed; one that keeps back which it is; one that cannot be read.
            for fields in ([of(other)], [of(other), *opened], [of(port), of(other)], [nobody, of(other)],
                           [f"Referer: http://127.0.0.1:{other}/"], [of(other), "Sec-Fetch-Site: same-origin"],
                           [near], ["Sec-Fetch-Site: cross-site"], [nobody], [nobody, *opened], ["Origin: ", *opened],
                           [nobody, of(1), near], [nobody, "Referer: https://example.org/"],
                           [near, "Sec-Fetch-Mode: navigate", "Sec-Fetch-Dest: iframe"],
                           [near, "Sec-Fetch-Mode: no-cors", "Sec-Fetch-Dest: image"],
                           ["Referer: http://["], ["Referer: http://localhost:x/"], ["Origin: http://["]):
                assert ask(port, *fields) == 403, (port, fields)
            # The hidden form of a page that keeps back which it is.
            for dest in ("document", "iframe"):
                for by in ([nobody], []):
                    assert ask(port, *by, *opened[:2], f"Sec-Fetch-Dest: {dest}", method="POST") == 403
        # The run's other page: also with an Origin that says nothing. A terminal is not for it.
        assert ask(page, of(own), near) == ask(page, nobody, of(own), near, method="POST") == 200
        assert ask(terminal, of(own), near) == ask(terminal, nobody, of(own), near, method="POST") == 403
        previews.close_preview(other)
        assert ask(page, of(other)) == 403
        # A cookie or an address that cannot be read.
        assert ask(page, cookie=f"haskap_preview_{page}=\u00e9") == ask(page, path="http://[") == 403
        assert ask(page, path=f"/?{previews.QUERY}=%C3%A9") == ask(page, path="//[x/a") == 403
    finally:
        for port in (page, own, terminal, other):
            previews.close_preview(port)
        for stand in stands:
            stand.close()


# A page stays open in the browser when Haskap ends, and Haskap's next start still knows whose it is.
def test_a_page_left_open_from_before_a_restart_is_still_another_runs(tmp_path):
    kept = paths.state_dir() / previews.SHOWED
    kept.unlink(missing_ok=True)
    page, other = _free_port(), _free_port()
    at = {port: tmp_path / run / "host" / "nodes" / "s-1" / "scratch" / previews.DIR
          for port, run in ((page, "one"), (other, "two"))}
    stands = [_StandinBridge(where, [port]) for port, where in at.items()]

    def asked_by(port: int) -> int:
        for stand in stands:
            stand.says()
        # (A port that was closed is free a moment later.)
        url = _until(lambda: previews.open_preview(tmp_path / "one", "s-1", page)[1].get("url"))
        c = http.client.HTTPConnection("127.0.0.1", page, timeout=10)
        c.request("GET", "/", headers={"Cookie": f"haskap_preview_{page}=" + url.split(previews.QUERY + "=", 1)[1],
                                       "Referer": f"http://localhost:{port}/"})
        return c.getresponse().status

    try:
        # (Not there, and damaged, it is as if nothing was shown.)
        assert asked_by(other) == 200
        for damaged in ("[[", '{"a": 1}', "[1]", '[["x", 2], [70000, "/x"], [true, "/x"]]', "[" * 100000, "\0"):
            kept.write_text(damaged, encoding="utf-8")
            previews.close_preview(page)
            assert asked_by(other) == 200 and json.loads(kept.read_text(encoding="utf-8")) == [[page, str(at[page])]]
        # Haskap as it was before: another program, that has ended.
        opens = ("import sys; from pathlib import Path; from harness.ui import previews;"
                 "assert previews.open_preview(Path(sys.argv[1]), 's-1', int(sys.argv[2]))[0] == 200")
        subprocess.run([sys.executable, "-c", opens, str(tmp_path / "two"), str(other)], check=True, timeout=60,
                       cwd=Path(previews.__file__).resolve().parents[2])
        assert json.loads(kept.read_text(encoding="utf-8")) == [[page, str(at[page])], [other, str(at[other])]]
        previews.close_preview(page)
        assert asked_by(other) == 403 and asked_by(page) == 200
        # Written only when it changes, and the newest are kept.
        was = kept.stat().st_ino
        previews.close_preview(page)
        assert asked_by(page) == 200 and kept.stat().st_ino == was
        many = [[n, "/x"] for n in range(1, previews.MOST_SHOWED + 1) if n != page]
        kept.write_text(json.dumps(many), encoding="utf-8")
        previews.close_preview(page)
        assert asked_by(1) == 403
        now = json.loads(kept.read_text(encoding="utf-8"))
        assert len(now) == previews.MOST_SHOWED and now[-1] == [page, str(at[page])] and now[0] == [2, "/x"]
    finally:
        previews.close_preview(page)
        kept.unlink(missing_ok=True)
        for stand in stands:
            stand.close()


# The page's servers of a run's ports, for a browser: a script, a picture, a style or a page by what is asked for, each
# noted with who asked ([(port, address, head)]).
class _Pages(_StandinBridge):
    def __init__(self, where: Path, ports):
        self.asked: list[tuple[int, str, str]] = []
        self.kinds = {".js": ("text/javascript", b"window.ran = (window.ran || 0) + 1;"),
                      ".css": ("text/css", b"b { color: red }"),
                      ".svg": ("image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')}
        super().__init__(where, ports)
        self.srv.listen(64)

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        data = b""
        with conn, contextlib.suppress(OSError):
            while b"\r\n\r\n" not in data:
                got = conn.recv(4096)
                if not got:
                    return
                data += got
            port, _, head = data.decode().partition("\n")
            path = head.split(" ")[1]
            self.asked.append((int(port), path, head))
            kind, body = self.kinds.get(Path(path).suffix, ("text/html", b"<title>a run's page</title><b>x</b>"))
            conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
                         "Connection: close\r\n\r\n".encode() + body)


# Loads what a page can from the page on port arguments[0] without its Origin said: with the page it is from said, and
# with that kept back.
_LOADS = """
const [port, kept] = ASK, at = n => `http://localhost:${port}/${kept ? 'kept' : 'said'}-${n}`;
const add = (tag, set) => new Promise(done => { const e = document.createElement(tag);
  if (kept) e.setAttribute('referrerpolicy', 'no-referrer'), e.referrerPolicy = 'no-referrer';
  Object.assign(e, set); e.onload = () => done(true); e.onerror = () => done(false); setTimeout(() => done(false), 3000);
  document.body.append(e); });
const inner = `<meta name="referrer" content="${kept ? 'no-referrer' : 'unsafe-url'}"><script src="${at('inner.js')}"></`
  + `script><img src="${at('inner.svg')}">`;
const got = await Promise.all([add('img', {src: at('i.svg')}), add('script', {src: at('s.js')}),
  add('link', {rel: 'stylesheet', href: at('c.css')}), add('iframe', {src: at('frame')}),
  add('object', {data: at('object')}), add('iframe', {srcdoc: inner}),
  add('iframe', {srcdoc: inner.replaceAll('inner', 'sealed'), sandbox: 'allow-scripts'}),
  fetch(at('post'), {method: 'POST', body: 'x', mode: 'no-cors', credentials: 'include',
                     referrerPolicy: kept ? 'no-referrer' : 'unsafe-url'}).catch(() => 0)]);
const hidden = Object.assign(document.createElement('iframe'), {name: 'hidden'});
const form = Object.assign(document.createElement('form'), {method: 'POST', target: 'hidden', action: at('form')});
const meta = Object.assign(document.createElement('meta'), {name: 'referrer', content: kept ? 'no-referrer' : 'unsafe-url'});
document.head.append(meta); document.body.append(hidden, form); form.submit();
await new Promise(done => setTimeout(done, 300));
form.target = 'tab-' + at('form').replace(/\\W/g, ''); form.action = at('form-tab'); form.submit(); meta.remove();
await new Promise(done => setTimeout(done, 300));
return got.slice(0, 3);
"""


# A real browser says no Origin with a picture, a script, a style or a frame that a page loads, and it sends the cookie:
# so a page of another run ran a preview's scripts as its own, and asked it anything a plain address does.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_in_a_browser_a_page_of_one_run_loads_nothing_of_anothers(tmp_path):
    from harness.entries import terminal_words

    class Haskap(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"<title>Haskap</title>")

    haskap = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Haskap)
    threading.Thread(target=haskap.serve_forever, daemon=True).start()
    page, own, terminal, other = (_free_port() for _ in range(4))
    at = {run: tmp_path / run / "host" / "nodes" / "s-1" / "scratch" for run in ("one", "two")}
    one = _Pages(at["one"] / previews.DIR, [page, own, terminal])
    two = _Pages(at["two"] / previews.DIR, [other])
    terminal_words.begin_key(at["one"], terminal, "key")
    urls = {port: previews.open_preview(tmp_path / ("two" if port == other else "one"), "s-1", port)[1]["url"]
            for port in (page, own, terminal, other)}
    chrome = Page(tmp_path / "chrome", extra_args=("--disable-popup-blocking",))

    def loads(port: int, kept: bool) -> list[bool]:
        return chrome.js(_LOADS.replace("ASK", json.dumps([port, kept])))

    def seen(port: int) -> list[str]:
        return [path for asked, path, _ in one.asked + two.asked if asked == port]

    try:
        # Haskap's own window opens each in a new tab, as page/conversation_run.js does: also a terminal's.
        chrome.goto(f"http://localhost:{haskap.server_port}/")
        for port, url in urls.items():
            chrome.js("const tab = window.open('', '_blank'); await new Promise(r => setTimeout(r, 50));"
                      f"tab.location = {json.dumps(url)};")
            assert _until(lambda p=port: seen(p)), port
            assert seen(port)[0].startswith("/?key=" if port == terminal else "/")
        said = next(head for port, _, head in one.asked if port == page).lower()
        assert "sec-fetch-site: same-site" in said and "referer:" not in said
        # The run's other page, on another port, loads what it has.
        chrome.goto(f"http://localhost:{own}/")
        assert chrome.js("await until(() => document.title); return location.port") == str(own)
        assert loads(page, False) == [True] * 3 and chrome.js("return window.ran") == 1
        assert _until(lambda: {"/said-i.svg", "/said-s.js", "/said-c.css", "/said-frame", "/said-post", "/said-form",
                               "/said-form-tab"} <= set(seen(page)))
        # Not the terminal's, which is the person's alone; and another run's page nothing at all.
        before = [seen(port) for port in (page, own, terminal)]
        assert loads(terminal, False) == loads(terminal, True) == [False] * 3
        chrome.goto(f"http://localhost:{other}/")
        assert chrome.js("await until(() => document.title); return location.port") == str(other)
        for port in (page, own, terminal):
            for kept in (False, True):
                assert loads(port, kept) == [False] * 3
        assert not chrome.js("return window.ran")
        now = [[p for p in seen(port) if "favicon" not in p] for port in (page, own, terminal)]
        assert now == [[p for p in paths if "favicon" not in p] for paths in before]
        # (What it has of its own it loads.)
        assert loads(other, True) == [True] * 3
        assert _until(lambda: {"/kept-form", "/kept-form-tab", "/kept-frame"} <= set(seen(other)))
    finally:
        chrome.quit()
        for port in (page, own, terminal, other):
            previews.close_preview(port)
        one.close()
        two.close()
        haskap.shutdown()
        haskap.server_close()


# A run's page server that keeps every connection open, whatever it is told, and notes all it is sent on each. What it
# answers is up to ``answer`` (each head it is sent -> bytes); after a 101 it sends back what it is told.
class _KeepsOpen(_StandinBridge):
    def __init__(self, where: Path, ports):
        self.got: list[bytes] = []
        self.answer = lambda head: b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
        super().__init__(where, ports)

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.got.append(b"")
            threading.Thread(target=self._one, args=(conn, len(self.got) - 1), daemon=True).start()

    def _one(self, conn, n):
        held, opened = b"", False
        with contextlib.suppress(OSError):
            while data := conn.recv(65536):
                self.got[n] += data
                if opened:
                    conn.sendall(data)
                    continue
                held += data
                while b"\r\n\r\n" in held and not opened:
                    head, _, held = held.partition(b"\r\n\r\n")
                    answer = self.answer(head)
                    opened = b" 101 " in answer
                    conn.sendall(answer)


# A preview that is open, over a server that keeps connections: (its port, its server, a function that connects to it
# and sends what it is given, one that makes the head of a request with its cookie, another preview's and more fields).
@pytest.fixture
def kept_open(tmp_path):
    port, run = _free_port(), tmp_path / "run"
    stand = _KeepsOpen(run / "host" / "nodes" / "s-1" / "scratch" / previews.DIR, [port])
    token = previews.open_preview(run, "s-1", port)[1]["url"].split(previews.QUERY + "=", 1)[1]
    made = []

    def connect(data: bytes):
        made.append(socket.create_connection(("127.0.0.1", port), timeout=10))
        made[-1].sendall(data)
        return made[-1]

    def head(path: str, *fields: str, method: str = "GET", cookies="") -> bytes:
        cookies = cookies or f"haskap_preview_{port}={token}; haskap_preview_1=theirs; own=1"
        return "\r\n".join([f"{method} {path} HTTP/1.1", f"Host: localhost:{port}", f"Cookie: {cookies}", *fields, "",
                            ""]).encode()

    try:
        yield port, stand, connect, head
    finally:
        for c in made:
            c.close()
        previews.close_preview(port)
        stand.close()


# Returns: The next answer on ``c``: its status and body ("" where it ended).
def _answer(c) -> tuple[str, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        got = c.recv(4096)
        if not got:
            return "", b""
        data += got
    head, _, body = data.partition(b"\r\n\r\n")
    size = int(head.lower().partition(b"content-length:")[2].split(b"\r\n")[0] or 0)
    while len(body) < size:
        body += c.recv(4096)
    return head.split(b" ")[1].decode(), body


# A browser asks again on a connection that stays open, and only a connection's first request was looked at: the next
# ones reached the page's server from another run's page, and with the cookies that open previews.
def test_a_page_is_passed_only_the_requests_that_were_looked_at(kept_open, tmp_path):
    port, stand, connect, head = kept_open
    other = _free_port()
    theirs = _StandinBridge(tmp_path / "two" / "host" / "nodes" / "s-1" / "scratch" / previews.DIR, [other])
    try:
        assert previews.open_preview(tmp_path / "two", "s-1", other)[0] == 200
    finally:
        previews.close_preview(other)
        theirs.close()
    c = connect(head("/one", "Connection: keep-alive", "Keep-Alive: timeout=5"))
    assert _answer(c) == ("200", b"ok")
    c.sendall(head("/two", f"Origin: http://localhost:{other}"))
    assert _answer(c)[0] == "403" and _answer(c)[0] == ""
    c = connect(head("/one"))
    assert _answer(c)[0] == "200"
    c.sendall(head("/two", cookies="own=1"))
    assert _answer(c)[0] == "403" and b"/two" not in b"".join(stand.got)
    # From its own page it is passed on, also when it comes with the first, or after its body, however that is sent;
    # a body that looks like a request is none.
    own = head("/two", f"Origin: http://localhost:{port}")
    connect(head("/one") + own)
    assert _until(lambda: b"GET /two " in stand.got[-1])
    like = b"GET /in HTTP/1.1\r\nCookie: haskap_preview_1=body\r\n\r\n"
    chunks = b"5;a=b\r\nhello\r\n%x\r\n%s\r\n0\r\nX: y\r\n\r\n" % (len(like), like)
    for field, body in ((f"Content-Length: {len(like)}", like), ("Transfer-Encoding: chunked", chunks)):
        c = connect(head("/one", field, method="POST") + body[:4])
        time.sleep(0.1)
        c.sendall(body[4:] + own)
        # (Of a body in chunks only the sizes and what they hold, in this proxy's own words.)
        said = body.replace(b"5;a=b", b"5").replace(b"X: y\r\n", b"")
        assert _until(lambda b=said: stand.got[-1].count(b"\r\n\r\n" + b + b"GET /two ") == 1)
    assert _until(lambda: [got.count(b"GET /two ") for got in stand.got] == [0, 0, 1, 1, 1])
    for got in stand.got:
        assert b"theirs" not in got and f"haskap_preview_{port}".encode() not in got
        assert got.count(b"Cookie: own=1\r\n") == 1 + (b"/two" in got)


# What does not say clearly where it ends, or is too long to be looked at whole, does not reach the page's server.
def test_a_request_whose_end_is_not_clear_is_not_passed_on(kept_open):
    _port, stand, connect, head = kept_open
    for fields in (["Content-Length: 1", "Content-Length: 2"], ["Content-Length: +1"], ["Content-Length: "],
                   ["Content-Length: -3"], ["Content-Length: 3, 4"], ["Transfer-Encoding: gzip"],
                   ["Content-Length: 1", "Transfer-Encoding: chunked"], ["Transfer-Encoding: gzip, chunked"],
                   ["A: b\n\nGET /two HTTP/1.1"]):
        assert _answer(connect(head("/one", *fields, method="POST")))[0] == "400", fields
    # One longer than is read was cut, and its end passed on with the cookies in it.
    assert _answer(connect(head("/one", "X-Long: " + "x" * previews.MAX_HEAD)))[0] == "431"
    assert stand.got == []
    assert _answer(connect(head("/one", "X-Long: " + "x" * 60000)))[0] == "200"
    # (The server asks for the rest first.)
    stand.answer = lambda head: b"HTTP/1.1 100 Continue\r\n\r\n"
    c = connect(head("/one", "Expect: 100-continue", "Content-Length: 4", method="POST"))
    assert _answer(c)[0] == "100"
    c.sendall(b"rest")
    assert _until(lambda: stand.got[-1].endswith(b"rest"))


# The lines between the pieces of a body were passed on as they came: where some servers take half a line end for a whole
# one, what follows it was a request to them that nobody had looked at.
def test_no_request_hides_between_the_pieces_of_a_body(kept_open):
    port, stand, connect, head = kept_open
    hidden = b"GET /hidden HTTP/1.1\r\nCookie: haskap_preview_1=hidden\r\n\r\n"
    bodies = [b"%x;a\nx\r\n0\r\n\r\n%szz\r\n0\r\n\r\n" % (len(hidden) + 7, hidden), b"0;x\n\n" + hidden,
              b"0;x\r\r" + hidden, b"0\n\n" + hidden, b"0\r\nT: z\n\n" + hidden, b"0\r\n\n" + hidden,
              b"0\r\nT: z\r\r" + hidden, b"2;\nzz\r\nab\r\n0\r\n\r\n" + hidden, b"2\r\nab\n" + hidden,
              b"0x2\r\nab\r\n0\r\n\r\n" + hidden]
    for n, body in enumerate(bodies):
        c = connect(head("/one", "Transfer-Encoding: chunked", method="POST") + body)
        with contextlib.suppress(ConnectionResetError):
            while c.recv(4096):
                pass
        assert _until(lambda n=n: len(stand.got) == n + 1) and b"hidden" not in stand.got[n], body
    # The fields after a body say nothing to the page's server.
    after = b"0\r\nCookie: haskap_preview_1=hidden\r\n\r\n" + head("/two", f"Origin: http://localhost:{port}")
    connect(head("/one", "Transfer-Encoding: chunked", method="POST") + after)
    assert _until(lambda: b"\r\n\r\n0\r\n\r\nGET /two " in stand.got[-1]) and b"hidden" not in stand.got[-1]


# A page's WebSocket goes on both ways once its server has said yes to it, and only then: until that what comes next is
# a request, that is looked at.
@pytest.mark.parametrize("said", [b"101 Switching Protocols", b"103 Early Hints\r\n\r\nHTTP/1.1 101 Go on",
                                  b"200 OK\r\nContent-Length: 0"], ids=["yes", "hints, then yes", "no"])
def test_a_page_has_its_websocket_once_its_server_said_yes(kept_open, said):
    _port, stand, connect, head = kept_open
    stand.answer = lambda _: b"HTTP/1.1 " + said + b"\r\n\r\n"
    c = connect(head("/socket", "Connection: keep-alive, Upgrade", "Upgrade: websocket"))
    assert _answer(c)[0] == said[:3].decode()
    raw = b"GET /raw HTTP/1.1\r\nCookie: haskap_preview_1=raw\r\n\r\n"
    if b"101" in said:
        for n in range(3):
            c.sendall(b"frame %d" % n + raw)
            assert _until(lambda n=n: b"frame %d" % n + raw in stand.got[0])
        got = b""
        while not got.endswith(b"frame 2" + raw):
            got += c.recv(4096)
    else:
        c.sendall(raw)
        assert _answer(c)[0] == "403" and b"/raw" not in stand.got[0]
    assert b"\r\nConnection: keep-alive, Upgrade\r\n" in stand.got[0] and b"=theirs" not in stand.got[0]


def test_a_yes_that_nobody_asked_for_opens_nothing(kept_open):
    _port, stand, connect, head = kept_open
    stand.answer = lambda _: b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
    c = connect(head("/page"))
    assert _answer(c)[0] == "101"
    c.sendall(b"GET /raw HTTP/1.1\r\nCookie: haskap_preview_1=raw\r\n\r\n")
    assert _answer(c)[0] == "403" and b"/raw" not in stand.got[0]


def test_a_port_in_use_on_this_computer_is_said_plainly(tmp_path):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    run = tmp_path / "run"
    stand = _StandinBridge(run / "host" / "nodes" / "s-1" / "scratch" / previews.DIR, [port])
    try:
        status, got = previews.open_preview(run, "s-1", port)
        assert status == 409 and "in use on this computer" in got["error"]
    finally:
        busy.close()
        stand.close()


def test_an_old_list_of_ports_is_a_run_that_is_gone(tmp_path):
    where = tmp_path / "p"
    where.mkdir()
    (where / "bridge.sock").write_text("", encoding="utf-8")
    (where / "ports.json").write_text(json.dumps({"ports": [5173], "at": time.time() - 60}), encoding="utf-8")
    assert previews.ports_in(where) == []


# A program of the jail puts something else in the place of its bridge's list: the run's page is not held by it,
# nor kept from being shown.
@pytest.mark.skipif(sys.platform == "win32", reason="links and pipes as a Linux or Mac jail leaves them")
def test_what_a_jail_puts_in_the_place_of_its_list_does_not_hold_the_page(tmp_path):
    where = tmp_path / "scratch" / previews.DIR
    where.mkdir(parents=True)
    (where / "bridge.sock").write_text("", encoding="utf-8")
    listed = where / "ports.json"
    good = json.dumps({"ports": [5173, 5173, True, "x"], "at": time.time()})
    (tmp_path / "ports.json").write_text(good, encoding="utf-8")

    def read():
        got = []
        t = threading.Thread(target=lambda: got.append(previews.ports_in(where)), daemon=True)
        t.start()
        t.join(5)
        listed.unlink()
        return got

    os.mkfifo(listed)
    assert read() == [[]]
    listed.symlink_to(tmp_path / "ports.json")
    assert read() == [[]]
    run = tmp_path / "run"
    inside = run / "host" / "nodes" / "s-1" / "scratch" / previews.DIR
    inside.mkdir(parents=True)
    (inside / "bridge.sock").write_text("", encoding="utf-8")
    for odd in ('{"ports": [5173], "at": "now"}', json.dumps({"ports": 7, "at": time.time()})):
        (inside / "ports.json").write_text(odd, encoding="utf-8")
        assert previews.of_run(run) == []
    for text in ("[" * 200_000, "[]", '{"ports": 1, "at": 1}', '{"ports": [], "at": []}', '{"ports": [5173]}'):
        listed.write_text(text, encoding="utf-8")
        assert read() == [[]]
    listed.write_text(good, encoding="utf-8")
    assert read() == [[5173]]


# The ports a run exposes to this computer (harness.entries.inbound serve_exposed's file
# beside the step's scratch, said again every few seconds while it serves) are the run's while
# it is said, an address on this computer's loopback only; an old one, or another address, is
# none.
def test_a_runs_exposed_ports_are_read_while_they_are_served(tmp_path):
    from harness.entries import inbound

    run = tmp_path / "run"
    d = run / "host" / "nodes" / "zap-1" / "scratch" / previews.DIR
    d.mkdir(parents=True)
    doc = {"host": "127.0.0.1", "port": 8091, "inside": 8090, "what": "OWASP ZAP's proxy",
           "at": time.time()}
    inbound.exposed_file(d).write_text(json.dumps(doc), encoding="utf-8")
    assert previews.exposed_of(run) == [{"step": "zap-1", "what": "OWASP ZAP's proxy",
                                         "address": "127.0.0.1:8091", "port": 8091,
                                         "inside": 8090}]
    assert previews.exposed_of(run, now=time.time() + 60) == []
    inbound.exposed_file(d).write_text(json.dumps({**doc, "host": "0.0.0.0"}), encoding="utf-8")
    assert previews.exposed_of(run) == []
    # What a program of its jail writes there itself names none of the person's own ports.
    inbound.exposed_file(d).unlink()
    (d / "exposed.json").write_text(json.dumps({**doc, "port": 631}), encoding="utf-8")
    assert previews.exposed_of(run) == []


# serve_exposed names its address beside its scratch while it serves (said again every few
# seconds), and takes it away when it ends.
def test_an_exposed_port_is_named_beside_its_scratch_while_served(tmp_path, monkeypatch):
    from harness.entries import inbound

    monkeypatch.setattr(inbound, "SAID_EVERY", 0.2)
    srv = inbound.exposed(_free_port())
    host, port = srv.getsockname()[:2]
    where = tmp_path / "scratch" / previews.DIR
    with inbound.serve_exposed(srv, 8090, where, lambda e: None, "OWASP ZAP's proxy"):
        _until(lambda: inbound.exposed_file(where).exists())
        doc = json.loads(inbound.exposed_file(where).read_text(encoding="utf-8"))
        first = doc.pop("at")
        assert doc == {"host": host, "port": port, "inside": 8090, "what": "OWASP ZAP's proxy"}
        _until(lambda: json.loads(inbound.exposed_file(where).read_text(encoding="utf-8"))["at"] > first)
    assert not inbound.exposed_file(where).exists()


# The jail can write in its preview folder and put another in its place: a link there, to a socket or a
# file of the person's, is never followed.
@pytest.mark.skipif(sys.platform == "win32", reason="links as a Linux or Mac jail leaves them")
def test_a_link_left_in_the_preview_folder_is_not_followed(tmp_path, monkeypatch):
    from harness.entries import inbound

    # (A socket of this computer's own, as a key agent's is.)
    agent = _StandinBridge(tmp_path / "agent", [])
    where = tmp_path / "scratch" / previews.DIR
    where.mkdir(parents=True)
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes").write_text("the person's\n", encoding="utf-8")
    monkeypatch.setattr(inbound, "SAID_EVERY", 0.05)
    try:
        with previews.connect(agent.where) as c:
            c.sendall(b"1\nGET / HTTP/1.1\r\n\r\n")
            assert c.recv(99)
        (where / "bridge.sock").symlink_to(agent.where / "bridge.sock")
        with pytest.raises(OSError):
            previews.connect(where)
        assert (mine / "notes").read_text(encoding="utf-8") == "the person's\n"
        # The folder itself, with one of the person's in its place.
        where.rename(tmp_path / "moved")
        where.symlink_to(agent.where)
        with pytest.raises(OSError):
            previews.connect(where)
        where.unlink()
        where.symlink_to(mine)
        with inbound.serve_exposed(inbound.exposed(_free_port()), 8090, where, lambda e: None, "x"):
            time.sleep(0.3)
        assert [f.name for f in mine.iterdir()] == ["notes"]
    finally:
        agent.close()


# On a machine: each connection here is carried through the run's bridge here
# (inbound.serve_machine_bridge), joined to one of the connections the jail's bridge keeps open
# home (preview_bridge.py --dial, here outside a jail, against a local server), its first line
# the port; the ports listening there are said in the preview folder here.
@LINUX_JAIL
def test_an_exposed_port_reaches_a_jail_on_a_machine_through_the_bridges_dials(tmp_path):
    import shutil
    import tempfile

    from harness.entries import inbound

    port = _free_port()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hello from the machine\n", encoding="utf-8")
    short = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    where = tmp_path / "preview"
    where.mkdir()
    here = tmp_path / "here"
    events: list = []
    try:
        dial = inbound.dial_socket(short / "d.sock")
        srv = inbound.exposed(_free_port())
        host, at = srv.getsockname()[:2]
        with inbound.serve_machine_bridge(dial, here), \
                inbound.serve_exposed(srv, port, here, events.append, "A server", machine=True):
            proc = subprocess.Popen(
                [sys.executable, "-I", str(BRIDGE), str(where), "--dial", str(short / "d.sock"),
                 "--", sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                 "--directory", str(site)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                _until(lambda: port in previews.ports_in(here))
                for _ in range(12):
                    c = socket.create_connection((host, at), timeout=20)
                    c.sendall(b"GET /index.html HTTP/1.0\r\nHost: x\r\n\r\n")
                    got = b""
                    while chunk := c.recv(65536):
                        got += chunk
                    c.close()
                    assert b" 200 " in got.split(b"\r\n", 1)[0] and b"hello from the machine" in got
            finally:
                proc.terminate()
                proc.wait(timeout=10)
        assert events[0]["control"] == "exposed_port" and "on the machine" in events[0]["reason"]
        assert sum(e["control"] == "exposed_connection" for e in events) == 12
        # (Its stand-in and list here are taken away when it ends.)
        assert not (here / "bridge.sock").exists() and not (here / "ports.json").exists()
    finally:
        shutil.rmtree(short, ignore_errors=True)


# A page on a port and a server on another (one the bridge excludes), in the jail's network.
SERVE_TWO = r'''
import functools, socket, sys, threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

other = socket.socket()
other.bind(("127.0.0.1", int(sys.argv[2])))
other.listen(4)
h = functools.partial(SimpleHTTPRequestHandler, directory=sys.argv[3])
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), h).serve_forever()
'''


# A run's live preview on a machine: its step's preview folder here lists the ports listening
# in the jail there and, opened, serves the browser holding its cookie the page there, through
# the bridge's connections home; without the cookie it is refused, and a port the bridge there
# excludes is neither listed nor reached. A list said again keeps the run's preview there.
def test_a_preview_of_a_run_on_a_machine_is_served_here(tmp_path, monkeypatch):
    import shutil
    import tempfile

    from harness.entries import inbound

    if not shutil.which("bwrap"):
        pytest.skip("needs bubblewrap for a network of the jail's own")
    port, hidden = _free_port(), _free_port()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("a page on the machine\n", encoding="utf-8")
    short = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    where = tmp_path / "there"
    where.mkdir()
    run = tmp_path / "run"
    here = run / "host" / "nodes" / "zap-1" / "scratch" / previews.DIR
    try:
        dial = inbound.dial_socket(short / "d.sock")
        with inbound.serve_machine_bridge(dial, here):
            if os.name != "nt":  # Windows has no permission bits: its access lists decide
                assert oct((here / "bridge.sock").stat().st_mode & 0o777) == "0o600"
            # (In a network of its own, as a jail on a machine is: the same port here serves
            # the preview.)
            proc = subprocess.Popen(
                ["bwrap", "--unshare-net", "--unshare-pid", "--dev-bind", "/", "/",
                 "--die-with-parent",
                 sys.executable, "-I", str(BRIDGE), str(where), "--dial", str(short / "d.sock"),
                 "--exclude", str(hidden), "--", sys.executable, "-c", SERVE_TWO,
                 str(port), str(hidden), str(site)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                _until(lambda: port in previews.ports_in(here))
                assert hidden not in previews.ports_in(here)
                assert previews.open_preview(run, "zap-1", hidden)[0] == 404
                status, got = previews.open_preview(run, "zap-1", port)
                assert status == 200
                token = got["url"].split(previews.QUERY + "=", 1)[1]

                def ask(path, cookie=""):
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                    c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
                    r = c.getresponse()
                    return r.status, dict(r.getheaders()), r.read()

                assert ask("/index.html")[0] == 403
                status, headers, _ = ask(f"/index.html?{previews.QUERY}={token}")
                assert status == 302
                cookie = headers["Set-Cookie"].split(";", 1)[0]
                for _ in range(10):
                    status, _, body = ask("/index.html", cookie)
                    assert status == 200 and body == b"a page on the machine\n"
                # (Its list is said again while it stays the same: still listed later.)
                first = json.loads((here / "ports.json").read_text(encoding="utf-8"))["at"]
                _until(lambda: json.loads((here / "ports.json").read_text(encoding="utf-8"))["at"] > first)
                # The bridge there refuses a port it excludes, asked for through this one.
                s = previews.connect(here)
                s.settimeout(20)
                s.sendall(f"{hidden}\nGET / HTTP/1.0\r\n\r\n".encode())
                assert s.recv(100) == b""
                s.close()
            finally:
                previews.close_preview(port)
                proc.terminate()
                proc.wait(timeout=10)
        assert previews.of_run(run) == []
    finally:
        shutil.rmtree(short, ignore_errors=True)


# The bridge says its list of ports again every few seconds while they stay the same, so a
# preview open a while is not taken for a run that is gone.
@LINUX_JAIL
def test_the_bridge_says_its_ports_again_while_they_stay_the_same(tmp_path):
    port = _free_port()
    where = tmp_path / "p"
    where.mkdir()
    srv = socket.socket()
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    proc = subprocess.Popen([sys.executable, "-I", str(BRIDGE), str(where), "--",
                             sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _until(lambda: port in previews.ports_in(where))
        first = json.loads((where / "ports.json").read_text(encoding="utf-8"))["at"]
        _until(lambda: json.loads((where / "ports.json").read_text(encoding="utf-8"))["at"] > first)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        srv.close()
