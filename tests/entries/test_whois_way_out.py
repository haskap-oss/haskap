# tests/entries/test_whois_way_out.py
# Purpose: Checks an entry's WHOIS look-ups through its way out (manifest network.whois): only a
#   WHOIS server's name is looked up for it, and a port-43 connection reaches only an address the
#   gate gave for one (harness.entries.way_out); each look-up and connection is recorded; its
#   jail redirects port 43 to its way out (harness.runtime.netjail, jail.Forward ``whois``), a
#   jail command the confinement check accepts; GuardDog asks for it.
# Used by: pytest (scripts/run_tests.py collects it). Live: GuardDog's domain rules, checked by
#   hand against real WHOIS servers.

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from harness.entries import registry, way_out

ADDRESS = "203.0.113.7"


def _ask(gate: way_out.HostsGate, request: bytes) -> tuple[bytes, socket.socket]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(str(gate.path))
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
    from harness.runtime import confine_check, jail, netjail, netjail_forward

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
