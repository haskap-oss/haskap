# tests/entries/test_lychee_mail.py
# Purpose: Checks lychee's mail checks (its check-web entry point with lychee: --include-mail),
#   which ask each address's mail server whether it takes the address as lychee does itself
#   (its mailify-lib: the domain's MX look-up, then EHLO, MAIL FROM and RCPT TO on port 25, no
#   message sent): its runner refuses them while its way out cannot carry them (manifest
#   network.mail); where it can, the way out answers an MX query by its own resolver, looks up
#   only the mail servers that answer named, lets port 25 through only to their addresses, and
#   records each (harness.entries.way_out "mail": true); and, jailed through Haskap's real run
#   path, lychee finds a taken address, a refused one and a domain with no mail servers as it
#   does without Haskap, against a stand-in mail server: on Linux through the jail's
#   transparent way out, on Windows through the jail's mail relay and the launch's debugger
#   (harness.runtime.windows_mail_calls).
# Used by: pytest (scripts/run_tests.py collects it). The way out's and jailed checks are
#   skipped where this harness has no network.mail yet, lychee is not installed, or this
#   computer cannot start a sandbox (bubblewrap and its network on Linux, an AppContainer on
#   Windows).

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from adapters.lychee_adapter import runner as lychee
from harness.entries import broker, install, registry, way_out
from harness.entries.contract import RunContext
from harness.entries.manifest import Network
from tests.entries.test_web_way_out import _lychee_ready, _run_lychee

# Whether this harness's way out carries mail checks (manifest network.mail).
HARNESS_MAIL = "mail" in Network.model_fields
# A stand-in mail domain, its mail server's name and its documentation address (TEST-NET-3:
# never a real host); a domain with no mail servers.
DOMAIN, MX, MX_ADDRESS = "mail.haskap-stand-in.org", "mx.haskap-stand-in.org", "203.0.113.25"
NO_MX = "nomx.haskap-stand-in.org"
TAKEN = f"team@{DOMAIN}"
# A domain literal's address (user@[address]: no MX look-up), another documentation address the
# stand-ins treat as public, and an address at it the stand-in server takes.
LITERAL = "203.0.113.26"
LITERAL_TAKEN = f"post@[{LITERAL}]"


def _ctx(tmp_path: Path, task: str, point: str = "check-web") -> RunContext:
    # A launch context over a stand-in installation (the program is only named, never run).
    e = registry.entries()["lychee"]
    inst = tmp_path / "install"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if p.id == point),
                      install_dir=inst, workspace=ws, outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"},
                      connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


# ------------------------------------------------------------------ its runner and manifest

def test_its_mail_checks_run_only_where_its_way_out_carries_them(tmp_path):
    ctx = _ctx(tmp_path, "lychee: --include-mail\n")
    if lychee.mail_ready(ctx.entry.manifest):
        assert "--include-mail" in lychee.RUNNER.prepare(ctx).argv
    else:
        with pytest.raises(ValueError, match="mail checks"):
            lychee.RUNNER.prepare(ctx)
    # Turned off, or offline (where lychee checks only files), it is lychee's as given.
    off = _ctx(tmp_path / "off", "lychee: --include-mail=false\n")
    assert "--include-mail=false" in lychee.RUNNER.prepare(off).argv
    offline = _ctx(tmp_path / "offline", "lychee: --include-mail\n", point="check")
    assert "--include-mail" in lychee.RUNNER.prepare(offline).argv


@pytest.mark.skipif(not HARNESS_MAIL, reason="this harness's way out has no mail checks yet")
def test_its_manifest_names_its_mail_checks():
    m = registry.entries()["lychee"].manifest
    assert m.network.mail is True and lychee.mail_ready(m)


# ------------------------------------------------------------------ the way out

def _mail_gate(tmp_path: Path, **kw) -> way_out.HostsGate:
    return way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="lychee", **kw)


@pytest.fixture
def stand_ins(monkeypatch):
    # The way out's MX answers and its address check for the stand-in names, and its port-25
    # connections to the stand-in mail server's address sent to a stand-in SMTP server here.
    from harness.runtime import browser_gate

    server = _Smtp()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host.rstrip(".").lower() == MX:
            return ((socket.AF_INET, (MX_ADDRESS, port)),), ""
        if host.strip("[]") == LITERAL:
            return ((socket.AF_INET, (LITERAL, port)),), ""
        return real(host, port, local=False)

    def mx_records(name, *, local):
        return {DOMAIN: [(10, MX)], NO_MX: []}.get(name, None)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    monkeypatch.setattr(way_out, "mx_records", mx_records)
    monkeypatch.setattr(way_out.HostsGate, "_mail_server",
                        lambda self, host: ("127.0.0.1", server.port)
                        if host in (MX_ADDRESS, LITERAL) else (host, 25))
    yield server
    server.close()


# A stand-in mail server on loopback: greets, takes EHLO and MAIL FROM, takes RCPT TO for
# TAKEN and LITERAL_TAKEN alone (550 for any other), and records every command it was given.
class _Smtp:

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.commands: list[str] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn, conn.makefile("rb") as f:
            conn.sendall(b"220 mx.haskap-stand-in.org ESMTP stand-in\r\n")
            for raw in f:
                line = raw.decode("ascii", "replace").strip()
                self.commands.append(line)
                verb = line.split(" ", 1)[0].upper()
                if verb == "EHLO":
                    conn.sendall(b"250-mx.haskap-stand-in.org\r\n250 8BITMIME\r\n")
                elif verb == "MAIL":
                    conn.sendall(b"250 2.1.0 Ok\r\n")
                elif verb == "RCPT":
                    conn.sendall(b"250 2.1.5 Ok\r\n"
                                 if f"<{TAKEN}>" in line or f"<{LITERAL_TAKEN}>" in line
                                 else b"550 5.1.1 <x>: Recipient address rejected: "
                                      b"User unknown in virtual mailbox table\r\n")
                elif verb == "QUIT":
                    conn.sendall(b"221 2.0.0 Bye\r\n")
                    return
                else:
                    conn.sendall(b"502 5.5.2 Error: command not recognized\r\n")

    def close(self) -> None:
        self.sock.close()


def _ask(gate: way_out.HostsGate, request: bytes) -> bytes:
    with unix_client.connect(str(gate.path), 10) as s:
        s.sendall(request)
        got = b""
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
                if got.startswith(b"HTTP/1.1 200 Connection") and b"220 " in got:
                    break
        except TimeoutError:
            pass
        return got


@pytest.mark.skipif(not HARNESS_MAIL, reason="this harness's way out has no mail checks yet")
def test_the_way_out_reaches_only_the_mail_servers_a_domains_mx_names(tmp_path, stand_ins):
    gate = _mail_gate(tmp_path, mail=True)
    try:
        # Port 25 before any look-up: refused.
        early = _ask(gate, f"CONNECT {MX_ADDRESS}:25 HTTP/1.1\r\n\r\n".encode())
        mx = _ask(gate, f"MX {DOMAIN} HTTP/1.1\r\n\r\n".encode())
        none = _ask(gate, f"MX {NO_MX} HTTP/1.1\r\n\r\n".encode())
        failed = _ask(gate, b"MX unreachable.haskap-stand-in.org HTTP/1.1\r\n\r\n")
        address = _ask(gate, f"RESOLVE {MX} HTTP/1.1\r\n\r\n".encode())
        smtp = _ask(gate, f"CONNECT {MX_ADDRESS}:25 HTTP/1.1\r\n\r\n".encode())
        # Another address on port 25, and the mail server's on another port: refused.
        other = _ask(gate, b"CONNECT 198.51.100.9:25 HTTP/1.1\r\n\r\n")
        port = _ask(gate, f"CONNECT {MX_ADDRESS}:587 HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert early.startswith(b"HTTP/1.1 403")
    assert mx.startswith(b"HTTP/1.1 200") and mx.endswith(f'[[10, "{MX}"]]'.encode())
    assert none.startswith(b"HTTP/1.1 200") and none.endswith(b"[]")
    assert failed.startswith(b"HTTP/1.1 502")
    assert address.endswith(f'["{MX_ADDRESS}"]'.encode())
    assert smtp.startswith(b"HTTP/1.1 200 Connection established") and b"220 mx." in smtp
    assert other.startswith(b"HTTP/1.1 403") and port.startswith(b"HTTP/1.1 403")
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("mail")]
    assert rows == [(f"{MX_ADDRESS}:25", False), (f"{DOMAIN}:mx", True), (f"{NO_MX}:mx", True),
                    ("unreachable.haskap-stand-in.org:mx", False), (f"{MX}:dns", True),
                    (f"{MX_ADDRESS}:25", True), ("198.51.100.9:25", False)]


@pytest.mark.skipif(not HARNESS_MAIL, reason="this harness's way out has no mail checks yet")
def test_the_way_out_reaches_a_domain_literals_public_address_without_a_look_up(tmp_path,
                                                                                stand_ins):
    # An address's domain literal (user@[address]) names its mail server's address itself, so
    # no MX look-up comes first: port 25 reaches that address when it is public, and no other.
    gate = _mail_gate(tmp_path, mail=True)
    try:
        literal = _ask(gate, f"CONNECT {LITERAL}:25 HTTP/1.1\r\n\r\n".encode())
        private = _ask(gate, b"CONNECT 10.0.0.25:25 HTTP/1.1\r\n\r\n")
        loopback = _ask(gate, b"CONNECT 127.0.0.1:25 HTTP/1.1\r\n\r\n")
        named = _ask(gate, b"CONNECT mx.example.org:25 HTTP/1.1\r\n\r\n")
    finally:
        gate.close()
    assert literal.startswith(b"HTTP/1.1 200 Connection established") and b"220 mx." in literal
    for refused in (private, loopback, named):
        assert refused.startswith(b"HTTP/1.1 403"), refused
    rows = [(r["target"], r["allowed"], r.get("why", "")) for r in way_out.rows(tmp_path)
            if r.get("mail")]
    assert rows[0] == (f"{LITERAL}:25", True, "a domain literal's address")
    assert [(t, ok) for t, ok, _why in rows[1:]] == [
        ("10.0.0.25:25", False), ("127.0.0.1:25", False), ("mx.example.org:25", False)]
    assert all("domain literal" in why for _t, _ok, why in rows[1:3])


@pytest.mark.skipif(not HARNESS_MAIL, reason="this harness's way out has no mail checks yet")
def test_without_mail_checks_an_mx_query_is_refused_and_port_25_never_reached(tmp_path,
                                                                              stand_ins):
    gate = _mail_gate(tmp_path)
    try:
        mx = _ask(gate, f"MX {DOMAIN} HTTP/1.1\r\n\r\n".encode())
        smtp = _ask(gate, f"CONNECT {MX_ADDRESS}:25 HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert mx.startswith(b"HTTP/1.1 403") and smtp.startswith(b"HTTP/1.1 403")
    assert stand_ins.commands == []


@pytest.mark.skipif(not HARNESS_MAIL, reason="this harness's way out has no mail checks yet")
@pytest.mark.skipif(sys.platform == "win32", reason="the Linux jail's resolver "
                    "(netjail_forward) reaches its way out through socket.AF_UNIX, which "
                    "Windows' Python has not")
def test_the_jails_resolver_answers_an_mx_query_with_the_way_outs_mail_servers(tmp_path,
                                                                               stand_ins):
    import dns.message
    import dns.rcode
    import dns.rdatatype

    from harness.runtime import netjail_forward

    gate = _mail_gate(tmp_path, mail=True)
    (tmp_path / "plain").mkdir()
    plain = _mail_gate(tmp_path / "plain")
    try:
        def ask(g, name):
            q = dns.message.make_query(name, "MX")
            return dns.message.from_wire(netjail_forward._answer(str(g.path), q.to_wire()))

        found, empty, failed, off = (ask(gate, DOMAIN), ask(gate, NO_MX),
                                     ask(gate, "unreachable.haskap-stand-in.org"),
                                     ask(plain, DOMAIN))
    finally:
        gate.close()
        plain.close()
    [rrset] = found.answer
    assert rrset.rdtype == dns.rdatatype.MX
    assert [(r.preference, r.exchange.to_text()) for r in rrset] == [(10, f"{MX}.")]
    assert empty.rcode() == dns.rcode.NOERROR and not empty.answer
    assert failed.rcode() == dns.rcode.SERVFAIL
    # An entry without mail checks: no records, as before.
    assert off.rcode() == dns.rcode.NOERROR and not off.answer


# ------------------------------------------------------------------ lychee, jailed

# Returns: Whether lychee can run jailed here with its mail checks: installed, and a sandbox
#   that carries them (Linux's with its own network, or Windows' AppContainer).
def _jailed_ready() -> bool:
    if sys.platform != "win32":
        return _lychee_ready()
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("lychee")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not (HARNESS_MAIL and _jailed_ready()),
                    reason="no mail checks in this harness, lychee is not installed, or no "
                           "sandbox")
def test_lychee_checks_mail_addresses_through_the_way_out(tmp_path, stand_ins):
    import json

    readme = (f"# Contacts\n\n[team](mailto:{TAKEN})\n[gone](mailto:nobody@{DOMAIN})\n"
              f"[no mail](mailto:someone@{NO_MX})\n[literal](mailto:{LITERAL_TAKEN})\n")
    outcome, _events = _run_lychee(tmp_path, limit=20, readme=readme,
                                   task="lychee: --include-mail\n")
    assert outcome.status == "completed", outcome
    report = json.loads((tmp_path / "out" / lychee.REPORT).read_text(encoding="utf-8"))
    assert report["total"] == 4 and report["successful"] == 2 and report["errors"] == 2, report
    broken = {link["url"]: str(link["status"]) for links in report["error_map"].values()
              for link in links}
    assert set(broken) == {f"mailto:nobody@{DOMAIN}", f"mailto:someone@{NO_MX}"}, broken
    assert "rejects the address" in broken[f"mailto:nobody@{DOMAIN}"]
    assert "No MX records" in broken[f"mailto:someone@{NO_MX}"]
    # It asked as SMTP does before a message, and sent none.
    verbs = [c.split(" ", 1)[0].upper() for c in stand_ins.commands]
    assert "EHLO" in verbs and "RCPT" in verbs and "DATA" not in verbs
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("mail")]
    assert (f"{DOMAIN}:mx", True) in rows and (f"{NO_MX}:mx", True) in rows
    assert (f"{MX}:dns", True) in rows and (f"{MX_ADDRESS}:25", True) in rows
    # Its domain literal's address reached on port 25 with no look-up first.
    assert (f"{LITERAL}:25", True) in rows and not any(LITERAL in t for t, _ok in rows
                                                       if t.endswith((":mx", ":dns")))
    assert all(t.endswith((":mx", ":dns")) or t in (f"{MX_ADDRESS}:25", f"{LITERAL}:25")
               for t, _ok in rows)
    # The SARIF findings name both broken addresses.
    sarif = json.loads((tmp_path / "out" / "findings.sarif.json").read_text(encoding="utf-8"))
    assert len(sarif["runs"][0]["results"]) == 2
