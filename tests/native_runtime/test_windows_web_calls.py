# tests/native_runtime/test_windows_web_calls.py
# Purpose: Checks how a native program's own public web connections are carried in a Windows
#   jail, for a program that takes no proxy setting (manifest sandbox.windows_web_calls:
#   SteamCMD; harness.runtime.windows_mail_calls MailCalls web, harness.runtime.windows_forward's
#   relay): the connect stub stops for each port it carries and for no other; the
#   gethostbyname stub answers nothing for a name the gate refuses; WSAIoctl's stub stops only
#   after an extension's function was handed out, and hands out ConnectEx's stub for ConnectEx,
#   which asks its socket's port and connects to where the debugger says; the relay reads the
#   port and the name of a web connection, and a ConnectEx connection's line by its port, used
#   once; a web connection tells the relay its port and the name the gate gave its address for; ws2_32.dll's exports are found where this Windows has them; the
#   manifest field needs network.web public, and the broker gives such a launch's way out its web
#   carried; and, in a real AppContainer with no network, Windows' own curl (its import table)
#   and a Python program (bound to ws2_32.dll's exports as it loads _socket, and by ConnectEx
#   through asyncio) reach a stand-in site by its name only through the gate, which records each, a private address refused.
# Used by: pytest (scripts/run_tests.py collects it). The real ones run on Windows only.

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import way_out
from harness.runtime import windows_forward
from harness.runtime import windows_mail_calls as wmc
from tests.entries.test_web_way_out import (
    NAME,
    SITE,
    _Pages,
    site,  # noqa: F401 - the fixture
)

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own calls")
CURL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"


# Returns: Where the call or jump through a pointer at ``i`` of ``code`` (ff 15 / ff 25, rip
#   relative) reads its pointer.
def _through(code: bytes, i: int) -> int:
    assert code[i] == 0xFF and code[i + 1] in (0x15, 0x25)
    return i + 6 + struct.unpack_from("<i", code, i + 2)[0]


# Returns: Where the short jump at ``i`` of ``code`` goes.
def _short(code: bytes, i: int) -> int:
    return i + 2 + struct.unpack_from("<b", code, i + 1)[0]


# Returns: Where the near conditional jump (0f 8x) at ``i`` of ``code`` goes.
def _near(code: bytes, i: int) -> int:
    assert code[i] == 0x0F and 0x80 <= code[i + 1] <= 0x8F
    return i + 6 + struct.unpack_from("<i", code, i + 2)[0]


# The connect stub stops for the ports it carries, and any other call is connect's own.
def test_the_connect_stub_stops_for_each_port_it_carries_and_no_other():
    # Mail checks' alone: as it always was.
    mail, _at = wmc.connect_code()
    assert mail == wmc.connect_code((25,))[0] and bytes.fromhex("66817a020019") in mail
    code, at = wmc.connect_code((80, 443))
    assert code[at["trap"]] == 0xCC
    first = code.index(bytes.fromhex("66817a020050"))           # htons 80
    second = code.index(bytes.fromhex("66817a0201bb"))          # htons 443
    # Ports 80 and 443 go on to the breakpoint; any other after them is connect's own.
    assert _near(code, first + 6) == at["go"] and _near(code, second + 6) == at["go"]
    assert code[second + 12] == 0xE9 and second + 17 + struct.unpack_from(
        "<i", code, second + 13)[0] == at["real"]
    assert at["go"] == second + 17 and at["go"] < at["trap"]
    # An IPv6 address is none of them: no check for one without loopback ports.
    assert bytes.fromhex("66833a17") not in code
    calls = [i for i in range(len(code) - 1) if code[i:i + 2] == b"\xff\x15"]
    assert [_through(code, i) for i in calls] == [at["bind"], at["connect"]]
    assert _through(code, at["real"]) == at["connect"]
    # Mail and web together: all three ports.
    both, _at = wmc.connect_code((25, 80, 443))
    assert all(bytes.fromhex(h) in both for h in ("66817a020019", "66817a020050", "66817a0201bb"))


# The gethostbyname stub returns no answer when the debugger puts an error in eax.
def test_the_byname_stub_answers_nothing_for_a_refused_name():
    code, at = wmc.byname_code()
    assert code[at["trap"]] == 0xCC and at["trap"] < code.index(b"\xff\x15")
    assert _through(code, code.index(b"\xff\x15")) == at["real"]
    # An error put in eax goes to "fail", which returns no answer (xor eax, eax); the call's
    # own answer goes past it.
    test = code.index(b"\x85\xc0", at["trap"])
    assert code[test + 2] == 0x75 and _short(code, test + 2) == at["fail"]
    assert code[at["fail"]:at["fail"] + 2] == b"\x31\xc0"
    jump = code.index(b"\xeb", code.index(b"\xff\x15"))
    assert _short(code, jump) == at["done"] == at["fail"] + 2
    assert bytes.fromhex("4883ec48") in code and code.endswith(
        bytes.fromhex("4883c448c3") + b"\0" * 8)


# WSAIoctl's stub makes the call, and stops after it only when an extension's function was
# asked for and handed out (eax 0); ConnectEx's stub stops for its ports, after asking
# getsockname, and then calls ConnectEx with the address the debugger wrote.
def test_the_ioctl_and_connectex_stubs_stop_where_the_debugger_hands_out_connectex():
    code, at = wmc.ioctl_code()
    calls = [i for i in range(len(code) - 1) if code[i:i + 2] == b"\xff\x15"]
    assert [_through(code, i) for i in calls] == [at["real"]]
    ask = code.index(bytes.fromhex("817c2468") + struct.pack("<I", wmc.SIO_EXTENSION))
    assert calls[0] < ask < at["trap"] and code[at["trap"]] == 0xCC
    assert code[ask + 8] == 0x75 and _short(code, ask + 8) == at["done"] == at["trap"] + 1
    assert code.startswith(bytes.fromhex("4883ec58")) and bytes.fromhex("4883c458c3") in code
    # Its five stack arguments passed on: [rsp+80h..a0h] to [rsp+20h..40h].
    for i in range(5):
        assert bytes.fromhex("488b8424") + struct.pack("<i", 0x80 + 8 * i) + bytes.fromhex(
            "48894424") + bytes([0x20 + 8 * i]) in code
    code, at = wmc.connectex_code((80, 443))
    calls = [i for i in range(len(code) - 1) if code[i:i + 2] == b"\xff\x15"]
    assert [_through(code, i) for i in calls] == [at["getsockname"], at["real"]]
    assert calls[0] < at["trap"] < calls[1] and code[at["trap"]] == 0xCC
    assert _through(code, at["own"]) == at["real"]
    second = code.index(bytes.fromhex("66817a0201bb"))
    assert _near(code, second + 6) == at["go"]
    assert at["own"] == second + 17 and at["go"] == at["own"] + 6
    assert bytes.fromhex("488d542450") in code                   # lea rdx, [rsp+50h]
    assert bytes.fromhex("448b44246c") in code                   # r8d = [rsp+6Ch]
    assert len(wmc.WSAID_CONNECTEX) == 16 and wmc.WSAID_CONNECTEX.hex().startswith("b907a225")


# A process's WSAIoctl that handed out ConnectEx hands out its stub instead (ConnectEx kept for
# the stub to call); a ConnectEx from a bound port tells the relay that port's line and is made
# to the relay; from no known port, as it was asked. (Its memory is this test's own.)
@windows
def test_connectex_is_handed_out_as_its_stub_and_tells_the_relay_its_port():
    told: list[str] = []
    calls = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="",
                          tell=told.append, mail=False, web=True)
    calls._names["203.0.113.10"] = NAME
    me = ctypes.c_void_p(-1).value
    proc = wmc._Process(me, 0)
    stub, slot = ctypes.create_string_buffer(16), ctypes.create_string_buffer(8)
    proc.connectex = (ctypes.addressof(stub), ctypes.addressof(slot))
    guid, out = ctypes.create_string_buffer(wmc.WSAID_CONNECTEX, 16), ctypes.c_uint64(0x1234)
    frame = ctypes.create_string_buffer(0xB0)
    struct.pack_into("<QQQ", frame, 0x70, ctypes.addressof(guid), 16, ctypes.addressof(out))

    # A stand-in for a held thread's registers.
    class Regs(dict):
        def save(self):
            pass

    regs = Regs({wmc._RSP: ctypes.addressof(frame), wmc._RAX: 0})
    calls._ioctl(proc, regs)
    assert out.value == ctypes.addressof(stub) and struct.unpack("<Q", slot.raw)[0] == 0x1234
    asked = ctypes.create_string_buffer(wmc.sockaddr("203.0.113.10", 443), 16)
    struct.pack_into("<Q", frame, 0x88, ctypes.addressof(asked))
    struct.pack_into("!HH", frame, 0x40, 2, 50123)
    calls._connectex(proc, regs)
    assert told == [f"port 50123 203.0.113.10 443 {NAME}\n"]
    assert frame.raw[0x50:0x60] == wmc.sockaddr("127.53.1.2", 4000)
    assert struct.unpack_from("<I", frame.raw, 0x6C)[0] == 16
    regs[wmc._RAX] = 0xFFFFFFFF
    calls._connectex(proc, regs)
    assert len(told) == 1 and frame.raw[0x50:0x60] == asked.raw[:16]


# The relay reads where each connection was made to: by the address it was made from, or for a
# ConnectEx connection by its port, a line used once.
def test_the_relay_reads_where_a_web_connection_was_made_to(monkeypatch):
    assert windows_forward._mapped("port 50123 203.0.113.10 443 cm.steamserver.net") == (
        ":50123", "203.0.113.10", 443, "cm.steamserver.net")
    for bad in ("port 0 203.0.113.10 443 a", "port x 203.0.113.10 443 a",
                "port 50123 203.0.113.10 443"):
        assert windows_forward._mapped(bad) is None, bad
    import threading

    relay = object.__new__(windows_forward.MailRelay)
    relay.to, relay.named = {}, threading.Condition()
    monkeypatch.setattr(windows_forward, "MAP_WAIT", 0.2)
    relay.to[":50123"] = ("203.0.113.10", 443, "a")
    relay.to["127.77.0.1"] = ("203.0.113.7", 25, "")
    assert relay.where("127.0.0.1", 50123) == ("203.0.113.10", 443, "a")
    assert relay.where("127.0.0.1", 50123) is None
    assert relay.where("127.77.0.1", 50123) == ("203.0.113.7", 25, "")
    assert windows_forward._mapped("map 127.77.0.1 203.0.113.7") == (
        "127.77.0.1", "203.0.113.7", 25, "")
    assert windows_forward._mapped("map 127.77.0.2 203.0.113.10 443 cm.steamserver.net\n") == (
        "127.77.0.2", "203.0.113.10", 443, "cm.steamserver.net")
    assert windows_forward._mapped("map 127.77.0.3 203.0.113.10 80 -") == (
        "127.77.0.3", "203.0.113.10", 80, "")
    for bad in ("map 127.77.0.1", "map x 203.0.113.7", "map 127.77.0.1 203.0.113.7 0 a",
                "map 127.77.0.1 203.0.113.7 80 bad\\name", "map 127.77.0.1 203.0.113.7 80",
                "put 127.77.0.1 203.0.113.7", "map 127.77.0.1 203.0.113.7 99999 a"):
        assert windows_forward._mapped(bad) is None, bad


def test_a_web_connection_tells_the_relay_its_port_and_name():
    told: list[str] = []
    calls = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="",
                          tell=told.append, mail=False, web=True)
    assert calls.ports == (80, 443) and calls.kinds == wmc.WEB_KINDS
    calls._names["203.0.113.10"] = NAME
    one = calls._source("203.0.113.10", 443)
    again = calls._source("203.0.113.10", 443)
    other = calls._source("203.0.113.10", 80)
    unnamed = calls._source("203.0.113.11", 443)
    assert one == again and len({one, other, unnamed}) == 3
    assert told == [f"map {one} 203.0.113.10 443 {NAME}\n",
                    f"map {other} 203.0.113.10 80 {NAME}\n",
                    f"map {unnamed} 203.0.113.11 443 -\n"]
    # A mail check's line is as it was.
    mail = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="",
                         tell=told.append)
    assert mail.ports == (25,) and mail.kinds == wmc.MAIL_KINDS
    source = mail._source("203.0.113.7")
    assert told[-1] == f"map {source} 203.0.113.7\n"


@windows
def test_ws2_32s_exports_are_found_where_this_windows_has_them():
    k = ctypes.WinDLL("kernel32")
    k.LoadLibraryW.restype = ctypes.c_void_p
    k.LoadLibraryW.argtypes = [ctypes.c_wchar_p]
    me = ctypes.c_void_p(-1)                                   # (this process's own memory)
    base = k.LoadLibraryW("ws2_32.dll")
    assert wmc._module_name(me, base) == "ws2_32.dll" and wmc._is_ws2(me, base)
    assert not wmc._is_ws2(me, k.LoadLibraryW("kernel32.dll"))
    table, count = wmc._export_table(me, base)
    found = ctypes.string_at(table, 4 * count)
    offsets = wmc._ws2_offsets(*wmc.EXPORTED)
    for name in wmc.EXPORTED:
        assert struct.pack("<I", offsets[name]) in [found[4 * i:4 * i + 4] for i in range(count)]


# SteamCMD asks for its calls to be carried, which only an entry that reads the public web may.
def test_the_field_needs_the_public_web():
    from harness.entries import registry

    raw = registry.get("steamcmd").manifest.model_dump(by_alias=True, mode="json")
    assert raw["sandbox"]["windows_web_calls"] is True and raw["network"]["web"] == "public"
    raw["network"]["web"] = "none"
    with pytest.raises(ValueError, match="windows_web_calls"):
        type(registry.get("steamcmd").manifest).model_validate(raw)


# Returns: Whether a Windows jail can be made here.
def _jail_ready() -> bool:
    if sys.platform != "win32":
        return False
    from harness.runtime import windows_jail

    return not windows_jail.problem()


# The broker gives a host's launch for a pack whose programs take no proxy setting (SteamCMD) a
# way out that carries their web connections (jail.Forward web, its plan's forward "web").
@pytest.mark.skipif(not _jail_ready(), reason="Windows' sandbox")
def test_the_broker_carries_the_web_of_a_pack_that_takes_no_proxy(tmp_path, monkeypatch):
    from harness.entries import broker, install, licence_accept, registry

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst / "bin", ws, ptmp):
        d.mkdir(parents=True)
    (inst / "bin" / "steamcmd").write_text("#!/bin/sh\n", encoding="utf-8")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    # (Steam's terms are taken as accepted: this test's Haskap has no person to accept them.)
    monkeypatch.setattr(licence_accept, "require", lambda pack: None)
    (ws / "true.exe").write_bytes(b"MZ")
    plans = {}
    for pack in ("steamcmd", "premortem"):
        b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
        req = {"op": "launch", "entry": "claude-code", "pack": pack,
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": [str(ws / "true.exe")], "env": {}, "chdir": str(ws),
                        "ro": [], "rw": [str(ws)]}}
        b.command(req)
        plans[pack] = b._commanded[-1].win.plan.get("forward") or {}
    assert registry.get("premortem").manifest.network.web != "public"
    assert plans["steamcmd"].get("web") is True and not plans["premortem"].get("web")


# Runs ``argv`` in a real jail whose way out is ``gate`` and carries its programs' own web
# connections (jail.Forward web), ``tmp_path`` readable.
# Returns: The finished process.
def _jailed(tmp_path: Path, gate, argv: list[str]):
    from harness.entries import broker
    from harness.runtime import jail

    fwd = jail.Forward(socket=gate.path, forwarder=broker.FORWARDER, port=broker.PROXY_PORT,
                       python="/usr/bin/python3", web=True)
    spec = jail.JailSpec(chdir=tmp_path, mounts=(jail.ro(tmp_path),), forward=fwd)
    cmd = jail.argv(spec, argv, missing=RuntimeError())
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env,
                          check=False, stdin=subprocess.DEVNULL)


# A Python program that sets no proxy: its names looked up (getaddrinfo, gethostbyname) and
# its connections made by Python's own _socket, which it loads after it starts (bound then to
# ws2_32.dll's exports).
PROBE = f'''
import socket
def get(host, port, path):
    try:
        with socket.create_connection((host, port), timeout=10) as s:
            s.sendall(f"GET {{path}} HTTP/1.0\\r\\nHost: {{host}}\\r\\n\\r\\n".encode())
            return s.recv(200).decode("latin-1").splitlines()[0]
    except OSError as exc:
        return type(exc).__name__
print("named", get("{NAME}", 80, "/two"))
try:
    print("byname", socket.gethostbyname_ex("{NAME}")[2])
except OSError as exc:
    print("byname", type(exc).__name__)
try:
    socket.getaddrinfo("nowhere.haskap-stand-in.org", 443)
    print("unknown found")
except OSError as exc:
    print("unknown", type(exc).__name__)
print("private", get("10.0.0.1", 443, "/"))
import asyncio
async def by_connectex(host, port, path):
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
        w.write(f"GET {{path}} HTTP/1.0\\r\\nHost: {{host}}\\r\\n\\r\\n".encode())
        await w.drain()
        line = (await asyncio.wait_for(r.readline(), 10)).decode("latin-1").strip()
        w.close()
        return line
    except (OSError, asyncio.TimeoutError) as exc:
        return type(exc).__name__
print("connectex", asyncio.run(by_connectex("{NAME}", 80, "/three")))
'''


# In a real AppContainer with no network, Windows' own curl (its calls in its import table)
# told to use no proxy reaches a stand-in site by its name through the gate, and a Python
# program (its calls bound to ws2_32.dll's exports) does too, by getaddrinfo and by
# gethostbyname, and by ConnectEx (asyncio's own way to connect on Windows); a name the gate refuses is not found, and a private address is refused. The
# gate records each as on Linux.
@pytest.mark.skipif(not (_jail_ready() and CURL.is_file()), reason="Windows' sandbox and its curl")
def test_a_native_programs_own_web_goes_only_through_the_gate(tmp_path, site):  # noqa: F811
    gate = way_out.HostsGate((), web=True, web_limit=10, local=False, parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="probe")
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    try:
        curl = _jailed(tmp_path, gate, [str(CURL), "-sS", "--noproxy", "*", "--max-time", "8",
                                        "-o", "-", "-w", "\ncode=%{http_code}",
                                        f"http://{NAME}/one"])
        python = _jailed(tmp_path, gate, ["/usr/bin/python3", "-I", str(probe)])
    finally:
        gate.close()
    assert "code=200" in curl.stdout and "ok" in curl.stdout, (curl.stdout, curl.stderr[-3000:])
    said = dict(line.split(" ", 1) for line in python.stdout.splitlines() if " " in line)
    assert said.get("named", "").startswith("HTTP/1.0 200"), (python.stdout,
                                                              python.stderr[-3000:])
    assert said["byname"] == str([SITE]) and said["unknown"] == "gaierror"
    assert not said["private"].startswith("HTTP")
    assert said.get("connectex", "").startswith("HTTP/1.0 200"), python.stdout
    assert _Pages.paths == ["/one", "/two", "/three"]
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path) if r.get("web")]
    assert rows.count((f"{NAME} ({SITE}):80", True)) == 3 and ("10.0.0.1:443", False) in rows
    assert not any(t.startswith(("10.", "127.")) and ok for t, ok in rows)
