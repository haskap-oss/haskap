# tests/entries/test_service_ports.py
# Purpose: Checks the way out to the person's own service hosts their accounts name (manifest
#   network.account_ports: Hermes Agent's mail server and IRC network): the hosts are read
#   from the connected accounts (with a port the account itself names), the gate looks up
#   exactly those names and lets their addresses be reached on exactly their ports, nothing
#   else; the jail's network sends those ports to the way out (netjail --ports); a port DNS's
#   or out of range is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import socket

import pytest

from adapters._shared.injail import unix_client
from harness.entries import registry, way_out

ADDRESS = "203.0.113.25"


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


@pytest.fixture
def gate(tmp_path, monkeypatch):
    from harness.runtime import browser_gate

    monkeypatch.setattr(browser_gate, "vetted", lambda host, port, local: (
        ((socket.AF_INET, (ADDRESS, port)),), "") if host == "imap.example.org"
        else ((), "not a public address"))
    g = way_out.HostsGate((), services={"imap.example.org": (993,)}, local=False,
                          parent=tmp_path, record=tmp_path / way_out.RECORD,
                          entry_id="hermes-agent")
    yield g
    g.close()


def test_a_service_host_is_looked_up_and_reached_only_on_its_ports(gate, monkeypatch):
    # Before its look-up its address is not one it may reach.
    got, s = _ask(gate, f"CONNECT {ADDRESS}:993 HTTP/1.1\r\n\r\n".encode())
    s.close()
    assert got.startswith(b"HTTP/1.1 403"), got
    got, s = _ask(gate, b"RESOLVE imap.example.org HTTP/1.1\r\n\r\n")
    body = got.split(b"\r\n\r\n", 1)[1] or s.recv(4096)
    s.close()
    assert got.startswith(b"HTTP/1.1 200") and json.loads(body) == [ADDRESS]
    here, there = socket.socketpair()
    seen: list = []
    monkeypatch.setattr(way_out.socket, "create_connection",
                        lambda addr, timeout=None: seen.append(addr) or there)
    got, s = _ask(gate, f"CONNECT {ADDRESS}:993 HTTP/1.1\r\n\r\n".encode())
    assert got.startswith(b"HTTP/1.1 200 Connection established"), got
    assert seen == [(ADDRESS, 993)]
    s.close()
    here.close()
    # Its address on another port, another name: refused.
    for request in (f"CONNECT {ADDRESS}:25 HTTP/1.1\r\n\r\n",
                    "RESOLVE mail.example.org HTTP/1.1\r\n\r\n"):
        got, s = _ask(gate, request.encode())
        s.close()
        assert not got.startswith(b"HTTP/1.1 200"), (request, got)


# A program that asks for the service by its name, as through a proxy, reaches the same port there.
def test_a_service_host_asked_for_by_name_is_reached_on_its_port(gate, monkeypatch):
    here, there = socket.socketpair()
    seen: list = []
    monkeypatch.setattr(way_out.socket, "create_connection", lambda addr, timeout=None: seen.append(addr) or there)
    got, s = _ask(gate, b"CONNECT imap.example.org:993 HTTP/1.1\r\n\r\n")
    assert got.startswith(b"HTTP/1.1 200 Connection established") and seen == [(ADDRESS, 993)]
    s.close()
    here.close()


# The hosts come from the person's connected accounts, by the variables the manifest names,
# with the port the account itself names beside its host; none without an account.
def test_the_hosts_are_the_connected_accounts(monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    m = registry.get("hermes-agent").manifest
    assert m.network.account_ports["IRC_SERVER"] == (6697, 6667)
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    assert entry_run.account_services(m) == {}
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "EMAIL_SMTP_HOST": "smtp.example.org", "EMAIL_SMTP_PORT": "2525",
        "EMAIL_IMAP_HOST": "IMAP.example.org.", "IRC_SERVER": "irc.libera.chat",
        "IRC_PORT": "53"})
    assert entry_run.account_services(m) == {
        "smtp.example.org": (465, 587, 2525), "imap.example.org": (993,),
        "irc.libera.chat": (6667, 6697)}


# A container registry's authority (the container-registry account's, Trivy's and Syft's
# network.account_ports): its host on its own port too, given as host:port or a URL; a bare
# host on the manifest's ports, as before; a loopback or link-local one as before (a loopback
# one by name reached at its address, as an account's URL is).
@pytest.mark.parametrize("entry", ["trivy", "syft"])
def test_a_registry_authority_names_its_host_and_port(monkeypatch, entry):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    m = registry.get(entry).manifest
    defaults = (80, 443, 5000)
    for given, want in (
            ("registry.lan:5000", {"registry.lan": defaults}),
            ("10.0.0.5:5001", {"10.0.0.5": (80, 443, 5000, 5001)}),
            ("https://registry.lan/", {"registry.lan": defaults}),
            ("https://Registry.LAN:8443/v2/", {"registry.lan": (80, 443, 5000, 8443)}),
            ("registry.lan", {"registry.lan": defaults}),
            ("127.0.0.1", {"127.0.0.1": defaults}),
            ("localhost:5000", {"127.0.0.1": defaults}),
            ("169.254.10.1", {"169.254.10.1": defaults}),
            ("registry.lan:53", {"registry.lan": defaults}),
            ("registry.lan:99999", {}), ("user@registry.lan:x", {}), ("", {})):
        monkeypatch.setattr(accounts, "env_for",
                            lambda _m, g=given: {"SYFT_REGISTRY_AUTH_AUTHORITY": g})
        assert entry_run.account_services(m) == want, given


def test_a_manifest_names_only_tcp_ports_other_than_dns():
    from pydantic import ValidationError

    from harness.entries.manifest import Network

    assert Network(account_ports={"MAIL_HOST": (993,)}).account_ports == {"MAIL_HOST": (993,)}
    for bad in ({"MAIL_HOST": (53,)}, {"MAIL_HOST": ()}, {"mail": (993,)},
                {"MAIL_HOST": (70000,)}):
        with pytest.raises(ValidationError):
            Network(account_ports=bad)


# The jail's network: those ports redirected to its way out too.
def test_the_jails_network_sends_those_ports_to_its_way_out():
    from harness.runtime import jail

    f = jail.Forward(socket="/tmp/x.sock", forwarder="/tmp/f.py", port=18080,
                     python="/usr/bin/python3", inside="/run/x", transparent=True,
                     extra_ports=(993, 6697))
    argv = f.launcher(["bwrap", "--version"])
    at = argv.index("--ports")
    assert argv[at + 1] == "993,6697" and argv[argv.index("--") + 1:] == ["bwrap", "--version"]


# An address an account gives as a URL (Signal's REST API, SimpleX's WebSocket): its host on
# its own port; the person's own address (this computer's loopback, their network) reached as
# given, a loopback one listened for in the jail.
def test_an_account_url_names_its_host_and_port(monkeypatch, tmp_path):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    m = registry.get("hermes-agent").manifest
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "SIGNAL_HTTP_URL": "http://127.0.0.1:8080", "SIMPLEX_WS_URL": "ws://192.168.1.20:5225"})
    assert entry_run.account_services(m) == {"127.0.0.1": (8080,), "192.168.1.20": (5225,)}
    g = way_out.HostsGate((), services={"192.168.1.20": (5225,)}, local=False, parent=tmp_path)
    try:
        here, there = socket.socketpair()
        seen: list = []
        monkeypatch.setattr(way_out.socket, "create_connection",
                            lambda addr, timeout=None: seen.append(addr) or there)
        got, s = _ask(g, b"CONNECT 192.168.1.20:5225 HTTP/1.1\r\n\r\n")
        assert got.startswith(b"HTTP/1.1 200"), got
        assert seen == [("192.168.1.20", 5225)]
        s.close()
        here.close()
        got, s = _ask(g, b"CONNECT 192.168.1.21:5225 HTTP/1.1\r\n\r\n")
        s.close()
        assert not got.startswith(b"HTTP/1.1 200")
    finally:
        g.close()


# A skill pack's own (Scientific Skills): the service hosts its accounts name (OMERO's Ice port,
# beside the one the account gives; an Open Notebook at a localhost URL) and the local servers
# its skills read on this computer (autoskill's Screenpipe and LM Studio), carried to its host's
# run: those off this computer by the jail's network, those on it each listened for in the jail.
def test_a_skill_packs_services_and_local_servers_reach_its_hosts_run(monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    host = registry.get("claude-code").manifest
    pack = registry.get("scientific-skills")
    assert pack.manifest.network.local_ports == (3030, 1234)
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    services = entry_run.run_services(host, pack)
    assert services == {"127.0.0.1": (1234, 3030)}
    assert entry_run.service_request(services, None) == {
        "target_forward": [["127.0.0.1", 1234], ["127.0.0.1", 3030]]}
    monkeypatch.setattr(accounts, "env_for", lambda m: {} if m is host else {
        "OMERO_HOST": "omero.example.org", "OMERO_PORT": "14064",
        "OPEN_NOTEBOOK_URL": "http://localhost:5055"})
    services = entry_run.run_services(host, pack)
    assert services == {"127.0.0.1": (1234, 3030, 5055),
                        "omero.example.org": (4064, 14064)}
    req = entry_run.service_request(services, ("127.0.0.1", 3030))
    assert req == {"service_ports": [4064, 14064],
                   "target_forward": [["127.0.0.1", 1234], ["127.0.0.1", 3030],
                                      ["127.0.0.1", 5055]]}
    # No pack: only the entry's own.
    assert entry_run.run_services(host, None) == {}
    # Its WebSocket address (wss://...) is no host name: reached as a web address instead.
    monkeypatch.setattr(accounts, "env_for", lambda m: {} if m is host else {
        "OMERO_HOST": "wss://omero.example.org/omero-ws"})
    assert entry_run.run_services(host, pack) == {"127.0.0.1": (1234, 3030)}


# A service host an account names by a private-network name (a GitHub Enterprise or LHCI server
# in the person's office): its private address is reached, as they named it; a name that
# resolves to loopback or link-local is not.
def test_a_service_host_on_the_persons_own_network_is_reached(monkeypatch):
    from harness.runtime import browser_gate

    monkeypatch.setattr(browser_gate, "vetted",
                        lambda h, p, local: ((), "resolves to a private address"))
    table = {"ghe.office": "10.1.2.3", "sneaky.example": "127.0.0.1",
             "link.example": "169.254.1.1"}
    monkeypatch.setattr(way_out.socket, "getaddrinfo", lambda h, p, type=0: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[h], p))])
    got, why = way_out.service_addresses("ghe.office", local=False)
    assert not why and got[0][1][0] == "10.1.2.3"
    for name in ("sneaky.example", "link.example"):
        got, why = way_out.service_addresses(name, local=False)
        assert got == () and why, name


# Each look-up and connection to a person's service host is recorded in the run's hosts.jsonl.
def test_a_service_hosts_connections_are_recorded(gate, monkeypatch):
    _got, s = _ask(gate, b"RESOLVE imap.example.org HTTP/1.1\r\n\r\n")
    s.close()
    here, there = socket.socketpair()
    monkeypatch.setattr(way_out.socket, "create_connection", lambda addr, timeout=None: there)
    _got, s = _ask(gate, f"CONNECT {ADDRESS}:993 HTTP/1.1\r\n\r\n".encode())
    s.close()
    here.close()
    rows = [json.loads(x) for x in gate.record.read_text(encoding="utf-8").splitlines()]
    assert {(r["target"], r["allowed"], r.get("service")) for r in rows} >= {
        ("imap.example.org:dns", True, True), (f"{ADDRESS}:993", True, True)}
