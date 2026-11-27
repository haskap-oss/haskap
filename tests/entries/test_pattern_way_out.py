# tests/entries/test_pattern_way_out.py
# Purpose: Checks the way out's hosts named only when the run makes them (LaunchPlan
#   .host_patterns, way_out.ACCOUNT_PATTERNS: a Browser Use Cloud browser's
#   <id>.cdpN.browser-use.com): a host matching the run's pattern is reached on port 443 only,
#   by its name (CONNECT, as a proxy client asks) or at an address of it the jail's
#   transparent connection names it at, each look-up and connection recorded with its pattern;
#   nothing else matches (another label count, another domain, an address alone); and run.py
#   giving a pattern only for an account of the manifest's the person connected, and a pack's
#   MCP server's account-only tools their account's hosts and patterns.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import threading
from types import SimpleNamespace

import pytest

from harness.entries import way_out

PATTERN = "*.cdp*.browser-use.com"
HOST, ADDRESS = "3f2a9c1e-77b0-4d1e-9a52-0c6e1b2d4f80.cdp3.browser-use.com", "203.0.113.41"


# A stand-in server on loopback that answers "hello" to each connection, counting them.
@pytest.fixture
def echo():
    seen: list[bytes] = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                seen.append(c.recv(100))
                c.sendall(b"hello")

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1], seen
    srv.close()


def _ask(gate: way_out.HostsGate, request: bytes) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect(str(gate.path))
        s.sendall(request)
        got = b""
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
        except TimeoutError:
            pass
        return got


def test_its_patterns_match_one_label_each():
    rx = way_out.pattern_matcher(PATTERN)
    patterns = [(PATTERN, rx)]
    assert way_out.matching(HOST, patterns) == PATTERN
    assert way_out.matching(HOST.upper() + ".", patterns) == PATTERN
    for other in ("a.b.cdp3.browser-use.com", "x.cdp.browser-use.com", "x.cdp3.browser-use.org",
                  "api.browser-use.com", "x.cdp3.browser-use.com.evil.org", "203.0.113.41",
                  "x.cdp3.browser-usexcom"):
        assert way_out.matching(other, patterns) == "", other
    for bad in ("*.com", "x.*.com", "*.example.*", "a..b.com", "*.cdp/.x.com", "**.a.b.com"):
        with pytest.raises(ValueError):
            way_out.pattern_matcher(bad)
    assert set(way_out.ACCOUNT_PATTERNS) <= set(__import__(
        "harness.entries.accounts", fromlist=["ACCOUNTS"]).ACCOUNTS)


def test_a_host_by_its_pattern_is_reached_on_443_and_recorded(tmp_path, echo):
    port, seen = echo
    gate = way_out.HostsGate(("api.browser-use.com",), host_patterns=(PATTERN,), local=False,
                             parent=tmp_path, record=tmp_path / way_out.RECORD,
                             entry_id="browser-use",
                             resolve=lambda host, _p: ("127.0.0.1", port))
    try:
        ok = _ask(gate, f"CONNECT {HOST}:443 HTTP/1.1\r\n\r\nping".encode())
        port_80 = _ask(gate, f"CONNECT {HOST}:80 HTTP/1.1\r\n\r\n".encode())
        deeper = _ask(gate, f"CONNECT a.{HOST}:443 HTTP/1.1\r\n\r\n".encode())
        other = _ask(gate, b"CONNECT x.cdp3.browser-use.org:443 HTTP/1.1\r\n\r\n")
    finally:
        gate.close()
    assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"hello"), ok
    for refused in (port_80, deeper, other):
        assert refused.startswith(b"HTTP/1.1 403"), refused
    assert seen == [b"ping"]
    rows = way_out.rows(tmp_path)
    assert [(r["target"], r["allowed"]) for r in rows if r.get("pattern") == PATTERN] \
        == [(f"{HOST}:443", True), (f"{HOST}:80", False)], rows
    assert gate.reached() == [f"{HOST}:443"]


def test_without_a_pattern_it_is_refused(tmp_path, echo):
    port, seen = echo
    gate = way_out.HostsGate(("api.browser-use.com",), local=False, parent=tmp_path,
                             resolve=lambda host, _p: ("127.0.0.1", port))
    try:
        got = _ask(gate, f"CONNECT {HOST}:443 HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 403") and seen == []


# A transparent jail's look-up of the host is answered with its public addresses, and its
# connection to one of them, named by its TLS server name, is let through; to another address
# under that name it is not.
def test_a_transparent_jail_reaches_it_by_its_address(tmp_path, echo, monkeypatch):
    from harness.runtime import browser_gate

    port, seen = echo
    real = browser_gate.vetted

    def vetted(host, p, *, local):
        host = host.strip("[]").lower().rstrip(".")
        if host == HOST:
            return ((socket.AF_INET, (ADDRESS, p)),), ""
        if host == ADDRESS:
            return ((socket.AF_INET, ("127.0.0.1", port)),), ""
        return real(host, p, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    gate = way_out.HostsGate((), host_patterns=(PATTERN,), local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="browser-use")
    try:
        looked = _ask(gate, f"RESOLVE {HOST} HTTP/1.1\r\n\r\n".encode())
        ok = _ask(gate, f"CONNECT {ADDRESS}:443 HTTP/1.1\r\nX-Haskap-Name: {HOST}\r\n\r\n"
                        "ping".encode())
        lied = _ask(gate, f"CONNECT 198.51.100.9:443 HTTP/1.1\r\nX-Haskap-Name: {HOST}"
                          "\r\n\r\n".encode())
        unnamed = _ask(gate, f"CONNECT {ADDRESS}:443 HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert looked.startswith(b"HTTP/1.1 200") and looked.endswith(f'["{ADDRESS}"]'.encode())
    assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"hello"), ok
    assert lied.startswith(b"HTTP/1.1 403") and unnamed.startswith(b"HTTP/1.1 403")
    assert seen == [b"ping"]
    marked = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("pattern")]
    assert marked[:2] == [(f"{HOST}:dns", True), (f"{HOST}:443", True)], marked


# run.py: a plan's pattern only on a connected account of its manifest's that declares it; a
# pack's MCP server's account-only tools their account's hosts and patterns, when connected.
def test_run_gives_patterns_only_for_a_connected_account(monkeypatch):
    from harness.entries import accounts, registry
    from harness.entries import run as entry_run

    saved: dict = {}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    e = registry.entries()["browser-use"]
    plan = SimpleNamespace(host_patterns=(PATTERN,))
    with pytest.raises(entry_run.EntryRefused, match="not connected"):
        entry_run._account_patterns(e.manifest, None, plan)
    saved["BROWSER_USE_API_KEY"] = "bu_" + "k" * 30
    patterns, hosts, why = entry_run._account_patterns(e.manifest, None, plan)
    assert patterns == (PATTERN,) and hosts == () and "Browser Use Cloud" in why
    with pytest.raises(entry_run.EntryRefused):
        entry_run._account_patterns(e.manifest, None,
                                    SimpleNamespace(host_patterns=("*.example.org",)))
    assert entry_run._account_patterns(e.manifest, None, SimpleNamespace()) == ((), (), "")
    pack = registry.entries()["browser-use-mcp"]
    host = registry.entries()["claude-code"]
    # (Its account's patterns: its cloud browsers' DevTools hosts and its downloads' S3 hosts.)
    from harness.entries import way_out

    assert entry_run._account_patterns(host.manifest, pack, SimpleNamespace()) \
        == (way_out.ACCOUNT_PATTERNS["browser-use-cloud"], ("api.browser-use.com",),
            entry_run._account_patterns(host.manifest, pack, SimpleNamespace())[2])
    assert PATTERN in way_out.ACCOUNT_PATTERNS["browser-use-cloud"]
    saved.clear()
    assert entry_run._account_patterns(host.manifest, pack, SimpleNamespace()) == ((), (), "")
