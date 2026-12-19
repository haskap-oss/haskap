# tests/native_runtime/test_windows_mail_calls.py
# Purpose: Checks how a native program's mail checks are carried in a Windows jail
#   (harness.runtime.windows_mail_calls, harness.runtime.windows_forward --mail): the stubs
#   put in its calls' places stop where the debugger answers and call through their pointers; a
#   look-up asks the gate only for a host name; the adapters' list names the jail's mail relay
#   alone; a datagram to the relay's port 53 goes to its DNS server's UDP port, and one from
#   there is said to be from port 53; the import table is found by name and by ordinal; the
#   launcher reads where the relay is from its "ready" line; the relay answers an MX query from
#   the gate and joins a port-25 connection to where the debugger says it was made to; and, in
#   a real AppContainer, Windows' own curl reaches a stand-in mail server by its name and by a
#   domain literal's address only through the gate, a name the gate refuses not at all.
# Used by: pytest (scripts/run_tests.py collects it). The real ones run on Windows only.

from __future__ import annotations

import ctypes
import os
import socket
import struct
import sys
from pathlib import Path

import pytest

from harness.entries import way_out
from harness.runtime import windows_forward
from harness.runtime import windows_mail_calls as wmc
from tests.entries.test_lychee_mail import (
    DOMAIN,
    LITERAL,
    MX,
    MX_ADDRESS,
    _ask,
    _mail_gate,
    stand_ins,  # noqa: F401 - the fixture
)

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own calls")
CURL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"


# Returns: Where the call or jump through a pointer at ``i`` of ``code`` (ff 15 / ff 25, rip
#   relative) reads its pointer.
def _through(code: bytes, i: int) -> int:
    assert code[i] == 0xFF and code[i + 1] in (0x15, 0x25)
    return i + 6 + struct.unpack_from("<i", code, i + 2)[0]


def test_the_stubs_stop_where_the_debugger_answers_and_call_through_their_pointers():
    code, at = wmc.connect_code()
    assert code[at["trap"]] == 0xCC
    # Only an IPv4 sockaddr's port 25, whole, stops: anything else is connect's own.
    assert code.startswith(bytes.fromhex("4183f810"))
    assert bytes.fromhex("66833a02") in code and bytes.fromhex("66817a020019") in code
    # (jl and jne by 32-bit offsets, at 4 and 14; then, past port 25's check, jmp.)
    for jump in (4, 14):
        assert code[jump:jump + 2] in (b"\x0f\x8c", b"\x0f\x85") and jump + 6 + struct.unpack_from(
            "<i", code, jump + 2)[0] == at["real"]
    assert code[32] == 0xE9 and 37 + struct.unpack_from("<i", code, 33)[0] == at["real"]
    assert code[26:28] == b"\x0f\x84" and 32 + struct.unpack_from("<i", code, 28)[0] == at["go"]
    # Written nothing by the debugger, it binds nothing and connects to no address (length 0).
    assert bytes.fromhex("66c74424200000") in code
    assert bytes.fromhex("c744244c00000000") in code and bytes.fromhex("448b44244c") in code
    calls = [i for i in range(len(code) - 1) if code[i:i + 2] == b"\xff\x15"]
    assert [_through(code, i) for i in calls] == [at["bind"], at["connect"]]
    assert _through(code, at["real"]) == at["connect"]
    # It binds to the address at [rsp+20h] and connects to the one at [rsp+30h].
    assert bytes.fromhex("488d542420") in code and bytes.fromhex("488d542430") in code
    for make, size in ((wmc.lookup_code, 0x48), (wmc.adapters_code, 0x38)):
        code, at = make()
        assert code[at["trap"]] == 0xCC and _through(code, code.index(b"\xff\x15")) == at["real"]
        # Its own frame, given back before it returns.
        assert bytes([0x48, 0x83, 0xEC, size]) in code
        assert code.endswith(bytes([0x48, 0x83, 0xC4, size, 0xC3]) + b"\0" * 8)
    # The adapters' stub stops after the call, the look-up's before it.
    code, at = wmc.adapters_code()
    assert at["trap"] > code.index(b"\xff\x15")
    code, at = wmc.lookup_code()
    assert at["trap"] < code.index(b"\xff\x15")
    # sendto stops only for an IPv4 sockaddr's port 53, before its own call.
    code, at = wmc.send_code()
    assert code[at["trap"]] == 0xCC and at["real"] == at["trap"] + 1
    assert bytes.fromhex("488b442428") in code and bytes.fromhex("668178020035") in code
    assert _through(code, at["real"]) == at["real_fn"]
    # recvfrom stops after its own call, only for a datagram received from "port", with where
    # the sender's address went kept in its frame.
    code, at = wmc.receive_code()
    assert code[at["trap"]] == 0xCC and at["trap"] > code.index(b"\xff\x15")
    assert _through(code, code.index(b"\xff\x15")) == at["real"]
    assert code[at["port"] - 4:at["port"]] == bytes.fromhex("66817902")
    assert bytes.fromhex("4889442430") in code and bytes.fromhex("488b4c2430") in code
    assert code.endswith(bytes.fromhex("4883c438c3") + b"\0" * 8)


def test_only_a_host_name_is_asked_of_the_gate():
    assert wmc.asked_name(b"mx.Example.org.") == "mx.example.org"
    assert wmc.asked_name(b"mail-1.example_x.org") == "mail-1.example_x.org"
    for node in (None, b"", b"localhost", b"LOCALHOST.", b"a.localhost", b"203.0.113.7",
                 b"::1", b"[2001:db8::1]", b"fe80::1%3", b"bad name", b"a..b",
                 b"x" * 64 + b".org", "\u00e9.org".encode()):
        assert wmc.asked_name(node) is None, node


def test_a_sockaddr_is_an_ipv4_one():
    assert wmc.sockaddr("127.53.1.2", 53) == b"\x02\x00\x00\x35\x7f\x35\x01\x02" + b"\0" * 8


@windows
def test_the_adapters_name_the_relay_alone():
    ip = ctypes.WinDLL("iphlpapi")
    size = ctypes.c_ulong(16384)
    while True:
        buf = ctypes.create_string_buffer(size.value)
        got = ip.GetAdaptersAddresses(0, 0x90, None, buf, ctypes.byref(size))
        if got != 111:                                  # ERROR_BUFFER_OVERFLOW
            break
    assert got == 0
    server = ctypes.create_string_buffer(0x40)

    def read(at, n):
        return ctypes.string_at(at, n)

    def write(at, data):
        ctypes.memmove(at, data, len(data))

    wmc.one_dns_server(read, write, ctypes.addressof(buf), ctypes.addressof(server))
    naming, at = [], ctypes.addressof(buf)
    while at:
        dns, = struct.unpack("<Q", read(at + 0x30, 8))
        state, = struct.unpack("<I", read(at + 0x68, 4))
        if dns:
            naming.append((dns, state))
        at, = struct.unpack("<Q", read(at + 8, 8))
    assert naming == [(ctypes.addressof(server), 1)]


# A context's registers, as the debugger reads them (only those used).
class _Registers(dict):

    def save(self) -> None:
        pass


@windows
def test_a_datagram_to_the_relays_port_53_goes_to_its_dns_servers_udp_port():
    calls = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="",
                          tell=lambda line: None, dns_port=5300)
    proc = wmc._Process(ctypes.c_void_p(-1), 0)          # (this process's own memory)
    to = ctypes.create_string_buffer(wmc.sockaddr("127.53.1.2", 53), 16)
    calls._datagram(proc, _Registers({wmc._RAX: ctypes.addressof(to)}), "send")
    assert to.raw == wmc.sockaddr("127.53.1.2", 5300)
    # Another server's port 53 is left as it is.
    other = ctypes.create_string_buffer(wmc.sockaddr("8.8.8.8", 53), 16)
    calls._datagram(proc, _Registers({wmc._RAX: ctypes.addressof(other)}), "send")
    assert other.raw == wmc.sockaddr("8.8.8.8", 53)
    # An answer from its UDP port is said to be from port 53, where it was asked.
    came = ctypes.create_string_buffer(wmc.sockaddr("127.53.1.2", 5300), 16)
    frame = ctypes.create_string_buffer(0x40)            # (the stub's frame: [rsp+30h] = from)
    struct.pack_into("<Q", frame, 0x30, ctypes.addressof(came))
    calls._datagram(proc, _Registers({wmc._RSP: ctypes.addressof(frame)}), "receive")
    assert came.raw == wmc.sockaddr("127.53.1.2", 53)


def test_the_launcher_reads_where_the_mail_relay_is():
    from harness.runtime import windows_launch

    mail = {"fd": -1}
    assert windows_launch._relay_said(b"ready 127.53.1.2 4000 5300", mail)
    assert (mail["dns"], mail["port"], mail["dns_port"]) == ("127.53.1.2", 4000, 5300)
    for said in (b"ready", b"ready 127.53.1.2 4000", b"ready 127.53.1.2 4000 x"):
        assert not windows_launch._relay_said(said, {"fd": -1})


@windows
def test_the_calls_are_found_in_the_import_table_by_name_and_by_ordinal():
    import _socket

    k = ctypes.WinDLL("kernel32")
    k.GetModuleHandleW.restype = ctypes.c_void_p
    k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    k.GetProcAddress.restype = ctypes.c_void_p
    k.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    found = wmc.imports(ctypes.c_void_p(-1), k.GetModuleHandleW(_socket.__file__))
    ws2 = k.GetModuleHandleW("ws2_32.dll")
    assert {("ws2_32.dll", b"connect"), ("ws2_32.dll", b"getaddrinfo")} <= set(found)
    assert {dll for dll, _fn in found} == {"ws2_32.dll"}
    for (_dll, fn), slot in found.items():
        assert ctypes.c_uint64.from_address(slot).value == k.GetProcAddress(ws2, fn)
    names = wmc.export_names("ws2_32.dll")
    assert names[4] == b"connect" and names[2] == b"bind"


@pytest.mark.skipif(sys.platform == "darwin", reason="only 127.0.0.1 is on a Mac's loopback")
def test_the_mail_relay_answers_mx_queries_and_relays_port_25_as_it_is_told(
        tmp_path, stand_ins, monkeypatch):  # noqa: F811 - the fixture
    import dns.message
    import dns.rdatatype

    monkeypatch.setattr(windows_forward, "MAP_WAIT", 1.0)
    gate = _mail_gate(tmp_path, mail=True)
    r, w = os.pipe()
    try:
        relay = windows_forward.MailRelay(str(gate.path), windows_forward._relay(
            None, windows_forward._unix()))
        assert relay.address.startswith(windows_forward.MAIL_RANGE)
        relay.start(os.fdopen(r, "rb"))
        # An MX query, answered from the address it was asked at (its DNS server's UDP port:
        # an AppContainer may not take port 53).
        q = dns.message.make_query(DOMAIN, "MX")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.settimeout(20)
            u.sendto(q.to_wire(), (relay.address, relay.dns_port))
            data, peer = u.recvfrom(4096)
        assert peer == (relay.address, relay.dns_port) and relay.dns_port != 53
        [rrset] = dns.message.from_wire(data).answer
        assert rrset.rdtype == dns.rdatatype.MX and [r.exchange.to_text() for r in rrset] == [
            f"{MX}."]
        # A connection from an address it was told of reaches where it was made to (a domain
        # literal's public address), through the gate.
        os.write(w, f"map 127.77.0.1 {LITERAL}\n".encode())
        with socket.socket() as s:
            s.settimeout(20)
            s.bind(("127.77.0.1", 0))
            s.connect((relay.address, relay.port))
            banner = s.recv(100)
        assert banner.startswith(b"220 mx.haskap-stand-in.org")
        # One from an address it was not told of is closed, and nothing is asked of the gate.
        with socket.socket() as s:
            s.settimeout(20)
            s.bind(("127.77.0.9", 0))
            s.connect((relay.address, relay.port))
            assert s.recv(100) == b""
    finally:
        os.close(w)
        gate.close()
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("mail")]
    assert rows == [(f"{DOMAIN}:mx", True), (f"{LITERAL}:25", True)]


# Returns: Whether a Windows jail can be made here, with Windows' own curl in it.
def _curl_ready() -> bool:
    if sys.platform != "win32" or not CURL.is_file():
        return False
    from harness.runtime import windows_jail

    return not windows_jail.problem()


# Runs Windows' own curl in a real jail whose way out is ``gate`` and carries its mail checks,
# reaching port 25 of ``host`` (as a page of HTTP/0.9, so it prints what the server says first:
# a mail server's greeting).
# Returns: The finished process.
def _curl_jailed(tmp_path: Path, gate, host: str):
    import subprocess

    from harness.entries import broker
    from harness.runtime import jail

    fwd = jail.Forward(socket=gate.path, forwarder=broker.FORWARDER, port=broker.PROXY_PORT,
                       python="/usr/bin/python3", mail=True)
    spec = jail.JailSpec(chdir=tmp_path, mounts=(jail.ro(tmp_path),), forward=fwd)
    argv = jail.argv(spec, [str(CURL), "-sS", "--http0.9", "--max-time", "6",
                            f"http://{host}:25/"], missing=RuntimeError())
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    return subprocess.run(argv, capture_output=True, text=True, timeout=180, env=env,
                          check=False, stdin=subprocess.DEVNULL)


# In a real AppContainer with no network, Windows' own curl (its getaddrinfo by name, its
# connect by ordinal) reaches a mail server's port 25 by the name an MX look-up gave, and a
# domain literal's address, only through the gate, which records each as on Linux; a name the
# gate refuses is not found, and a private address is refused.
@pytest.mark.skipif(not _curl_ready(), reason="Windows' sandbox and its curl")
def test_a_native_programs_port_25_goes_only_through_the_gate(tmp_path, stand_ins):  # noqa: F811
    gate = _mail_gate(tmp_path, mail=True)
    try:
        # (As hickory's look-up through the relay would: the gate learns the mail server.)
        assert _ask(gate, f"MX {DOMAIN} HTTP/1.1\r\n\r\n".encode()).startswith(b"HTTP/1.1 200")
        named = _curl_jailed(tmp_path, gate, MX)
        literal = _curl_jailed(tmp_path, gate, LITERAL)
        unknown = _curl_jailed(tmp_path, gate, "nowhere.haskap-stand-in.org")
        private = _curl_jailed(tmp_path, gate, "10.0.0.25")
    finally:
        gate.close()
    for done in (named, literal):
        assert "220 mx.haskap-stand-in.org ESMTP stand-in" in done.stdout, (done.stdout,
                                                                           done.stderr[-3000:])
    assert unknown.returncode == 6, (unknown.stdout, unknown.stderr[-3000:])  # not resolved
    assert "220" not in private.stdout
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("mail")]
    assert (f"{MX}:dns", True) in rows and (f"{MX_ADDRESS}:25", True) in rows
    assert (f"{LITERAL}:25", True) in rows and ("10.0.0.25:25", False) in rows
    assert not any(t.startswith(("10.", "127.")) and ok for t, ok in rows)
    assert any(r["target"].startswith("nowhere.") and not r["allowed"]
               for r in way_out.rows(tmp_path))

