# tests/entries/test_whois_way_out.py
# Purpose: Checks an entry's WHOIS look-ups through its way out (manifest network.whois): only a
#   WHOIS server's name is looked up for it, and a port-43 connection reaches only an address the
#   gate gave for one (harness.entries.way_out); each look-up and connection is recorded; its
#   jail redirects port 43 to its way out (harness.platform.linux.netjail, jail.Forward ``whois``), a
#   jail command the confinement check accepts; GuardDog asks for it.
# Used by: pytest (scripts/run_tests.py collects it). Live: GuardDog's domain rules, checked by
#   hand against real WHOIS servers.

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.entries import registry, way_out

ADDRESS = "203.0.113.7"


def _ask(gate: way_out.HostsGate, request: bytes) -> tuple[bytes, socket.socket]:
    s = unix_client.connect(str(gate.path), 5)
    s.sendall(request)
    got = b""
    while b"\r\n\r\n" not in got:
        chunk = s.recv(4096)
        if not chunk:
            break
        got += chunk
    return got, s


@pytest.mark.parametrize("name,ok", [
    ("whois.iana.org", True), ("com.whois-servers.net", True), ("whois.nic.ai", True),
    ("whois.markmonitor.com.", True), ("pypi.org", False), ("whoisevil.com", False),
    ("whois", False), ("example.whois", False)])
def test_only_a_whois_servers_name_counts_as_one(name, ok):
    assert way_out._whois_name(name) is ok


@pytest.fixture
def gate(tmp_path, monkeypatch):
    from harness.runtime import browser_gate

    monkeypatch.setattr(browser_gate, "vetted", lambda host, port, local: (
        ((socket.AF_INET, (ADDRESS, port)),), "") if host == "whois.example.org"
        else ((), "not a public address"))
    g = way_out.HostsGate(("pypi.org",), whois=True, local=False, parent=tmp_path,
                          record=tmp_path / way_out.RECORD, entry_id="guarddog")
    yield g
    g.close()


def test_a_whois_servers_name_is_looked_up_and_only_its_address_reached_on_43(
        gate, tmp_path, monkeypatch):
    # A port-43 connection before any look-up, or to another address: refused.
    got, s = _ask(gate, b"CONNECT 203.0.113.7:43 HTTP/1.1\r\n\r\n")
    s.close()
    assert got.startswith(b"HTTP/1.1 403"), got
    # Another name: not looked up for it (it reads no public web).
    got, s = _ask(gate, b"RESOLVE example.org HTTP/1.1\r\n\r\n")
    s.close()
    assert not got.startswith(b"HTTP/1.1 200"), got
    got, s = _ask(gate, b"RESOLVE whois.example.org HTTP/1.1\r\n\r\n")
    body = got.split(b"\r\n\r\n", 1)[1] or s.recv(4096)
    s.close()
    assert got.startswith(b"HTTP/1.1 200") and json.loads(body) == [ADDRESS]
    # Its address on port 43, joined (a stand-in server for the real one); another port, no.
    here, there = socket.socketpair()
    seen: list = []
    monkeypatch.setattr(way_out.socket, "create_connection",
                        lambda addr, timeout=None: seen.append(addr) or there)
    got, s = _ask(gate, b"CONNECT 203.0.113.7:43 HTTP/1.1\r\n\r\nexample.org\r\n")
    assert got.startswith(b"HTTP/1.1 200 Connection established"), got
    assert here.recv(100) == b"example.org\r\n" and seen == [(ADDRESS, 43)]
    here.sendall(b"Domain Name: EXAMPLE.ORG\r\n")
    assert s.recv(100) == b"Domain Name: EXAMPLE.ORG\r\n"
    s.close()
    here.close()
    got, s = _ask(gate, b"CONNECT 198.51.100.9:43 HTTP/1.1\r\n\r\n")
    s.close()
    assert got.startswith(b"HTTP/1.1 403"), got
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("whois")]
    assert rows == [("203.0.113.7:43", False), ("whois.example.org:dns", True),
                    ("203.0.113.7:43", True), ("198.51.100.9:43", False)]


def test_its_jail_redirects_port_43_and_the_confinement_check_accepts_it():
    from harness.platform.linux import netjail, netjail_forward
    from harness.runtime import confine_check, jail

    fwd = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=Path(netjail_forward.__file__),
                       port=18080, python="/usr/bin/python3", transparent=True, whois=True)
    argv = fwd.launcher(["/usr/bin/bwrap", "--die-with-parent", "--", "/bin/true"])
    assert argv[:6] == ["/usr/bin/python3", "-I", netjail.__file__, str(jail.WEB_TCP_PORT),
                        str(jail.WEB_DNS_PORT), "--whois"] and argv[6] == "--"
    # What follows it is checked as any jail (this stand-in bubblewrap command, not netjail).
    with pytest.raises(confine_check.ConfinementRefused) as got:
        confine_check.jailed(argv)
    assert "lacks --unshare-pid" in str(got.value) and "not bubblewrap" not in str(got.value)
    plain = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=Path(netjail_forward.__file__),
                         port=18080, python="/usr/bin/python3", transparent=True)
    assert "--whois" not in plain.launcher(["/usr/bin/bwrap", "--", "/bin/true"])
    rules = netjail.RULES.format(tcp=1, dns=2, ports="80, 443, 43")
    assert "tcp dport { 80, 443, 43 } redirect to :1;" in rules


def test_guarddog_looks_its_maintainers_domains_up_with_whois():
    m = registry.get("guarddog").manifest
    assert m.network.whois is True and m.network.web == "none"
    assert any("WHOIS" in r for r in m.risk.reasons)


def test_a_whois_gate_serves_its_hosts_as_before(gate):
    # Its own hosts are still its allow-list on 443; nothing else.
    got, s = _ask(gate, b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
    s.close()
    assert got.startswith(b"HTTP/1.1 403"), got


# A WHOIS server by its name, as a jail with no resolver of its own sends it (Windows': its
# way out carries port 43 by name, harness.platform.windows.windows_python's tunnel): looked up by the
# gate, connected at its public address, recorded; a name that is not a WHOIS server's, or one
# with no public address, is refused.
def test_a_whois_server_is_reached_by_its_name(gate, tmp_path, monkeypatch):
    here, there = socket.socketpair()
    seen: list = []
    monkeypatch.setattr(way_out.socket, "create_connection",
                        lambda addr, timeout=None: seen.append(addr) or there)
    got, s = _ask(gate, b"CONNECT whois.example.org:43 HTTP/1.1\r\n\r\nexample.org\r\n")
    assert got.startswith(b"HTTP/1.1 200 Connection established"), got
    assert here.recv(100) == b"example.org\r\n" and seen == [(ADDRESS, 43)]
    s.close()
    here.close()
    for name in (b"example.org", b"whois.private.test"):
        got, s = _ask(gate, b"CONNECT " + name + b":43 HTTP/1.1\r\n\r\n")
        s.close()
        assert got.startswith(b"HTTP/1.1 403"), (name, got)
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("whois")]
    assert rows[0] == ("whois.example.org:43", True)
    assert ("whois.private.test:43", False) in rows


# For real, in GuardDog's jail through the broker: python-whois (its own socket to a WHOIS
# server's port 43, as GuardDog's domain rules use it) reaches stand-in WHOIS servers through
# the run's way out, by their names (IANA's for the top-level domain's server, then that one),
# and reads the domain's answer; each connection is recorded as
# a WHOIS look-up. (On Linux its jail's network redirects port 43; on Windows its sitecustomize
# carries it, HASKAP_TUNNEL_PORTS.)
def test_in_guarddogs_jail_python_whois_reaches_a_whois_server(tmp_path, monkeypatch):
    import shutil
    import tempfile
    import threading

    from harness.entries import broker, install
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate
    from tests.entries.test_run_entry import _bwrap_works

    entry = registry.get("guarddog")
    if entry is None or install.installed(entry) is None or not _bwrap_works():
        pytest.skip("GuardDog or bubblewrap is missing")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    asked: list[str] = []

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            data = b""
            while not data.endswith(b"\r\n"):
                more = c.recv(1024)
                if not more:
                    break
                data += more
            asked.append(data.decode().strip())
            if "." not in asked[-1]:
                # Asked as IANA's server, for its top-level domain's own WHOIS server.
                c.sendall(b"refer:        whois.publicinterestregistry.org\n"
                          b"whois:        whois.publicinterestregistry.org\n")
            else:
                c.sendall(b"Domain Name: EXAMPLE.ORG\r\nRegistrar: Stand-in Registrar\r\n"
                          b"Creation Date: 1995-08-31T04:00:00Z\r\n")
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    # Every WHOIS server's name is the stand-in, at a public-looking address the gate connects
    # to on port 43, which here is the stand-in's own port.
    monkeypatch.setattr(browser_gate, "vetted", lambda host, port, local: (
        ((socket.AF_INET, (ADDRESS, port)),), "") if way_out._whois_name(host)
        else ((), "not a public address"))
    real = way_out.socket.create_connection
    monkeypatch.setattr(way_out.socket, "create_connection", lambda addr, timeout=None: real(
        ("127.0.0.1", srv.getsockname()[1]) if addr == (ADDRESS, 43) else addr, timeout))
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    gate = way_out.HostsGate((), whois=True, local=False, parent=ptmp,
                             record=tmp_path / way_out.RECORD, entry_id="guarddog")
    run_dir = tmp_path / "run"
    (run_dir / "out").mkdir(parents=True)
    inst = install.installed(entry)
    client = ("import whois; w = whois.whois('example.org'); "
              "print('registrar:', w.registrar)")
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": [str(install.venv_python(inst / "venv")), "-c", client],
                            "env": {}, "chdir": str(run_dir),
                            "ro": [str(inst), str(install.interpreter_root(inst))],
                            "rw": [str(run_dir)]},
                   "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
                   "signin": False, "risk_socket": ""}
        got: list = []
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            type("G", (), {"extend": lambda *a, **k: None})(),
                                            "", entry_run.Controls(), 120, got.append)
    finally:
        b.stop()
        gate.close()
        srv.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    out = "".join(str(e.get("text") or e.get("line") or "") for e in got) + json.dumps(exited)
    assert exited.get("returncode") == 0 and "registrar: Stand-in Registrar" in out, out[-3000:]
    assert asked[0] == "org" and "example.org" in asked[1:], asked
    rows = [r for r in way_out.rows(tmp_path) if r.get("whois")]
    # (Each look-up of a server's name is recorded beside its connection.)
    assert any(r["target"].endswith(":43") for r in rows), rows
    assert all(r["allowed"] and r["target"].endswith((":43", ":dns")) for r in rows), rows
