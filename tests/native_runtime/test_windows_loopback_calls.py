# tests/native_runtime/test_windows_loopback_calls.py
# Purpose: Checks how a Windows jail's programs reach a confirmed target app on this computer's
#   loopback by its real address (harness.runtime.windows_mail_calls MailCalls loopback, plan
#   "loopback" from harness.runtime.windows_jail, adapters/_shared/injail/target_forward.py
#   listening where the jail serves the target): the connect and ConnectEx stubs stop for an
#   IPv4 or IPv6 address on a mapped port and for no other port; the debugger carries a
#   connection to 127.0.0.1 or ::1 on a mapped port to the port it is served on, and leaves any
#   other address on that port, and the web's and mail's own carrying, as they were; too many
#   ports or a non-port is refused; the broker gives a Windows launch with a loopback target the
#   forwarder on the target's real port and the plan's map; and, in a real AppContainer,
#   Windows' own curl and a Python program run with -I (no sitecustomize: the debugger alone
#   carries them) reach the target at 127.0.0.1:PORT and [::1]:PORT, by connect and by
#   ConnectEx, only through the gate, which records each, while a loopback port the plan does
#   not map reaches nothing.
# Used by: pytest (scripts/run_tests.py collects it). The real ones run on Windows only.

from __future__ import annotations

import ctypes
import os
import socket
import struct
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import way_out
from harness.runtime import windows_mail_calls as wmc

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own calls")
CURL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
FORWARD = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / \
    "target_forward.py"


# Returns: Where the near conditional jump (0f 8x) at ``i`` of ``code`` goes.
def _near(code: bytes, i: int) -> int:
    assert code[i] == 0x0F and 0x80 <= code[i + 1] <= 0x8F
    return i + 6 + struct.unpack_from("<i", code, i + 2)[0]


# Returns: ``port`` of ::1 as a sockaddr_in6 (flow 0, scope 0).
def _six(port: int, address: bytes = bytes(15) + b"\x01") -> bytes:
    return struct.pack("<H", 23) + struct.pack("!H", port) + bytes(4) + address + bytes(4)


# The stubs stop for a mapped port of an IPv4 address and of an IPv6 one (28 bytes or more),
# and for the web's or mail's ports of an IPv4 one alone.
def test_the_stubs_stop_for_a_mapped_port_of_either_family():
    for make, rest in ((wmc.connect_code, "real"), (wmc.connectex_code, "own")):
        code, at = make((80,), (8080,))
        v4 = [i for i in range(len(code) - 5) if code[i:i + 4] == bytes.fromhex("66817a02")]
        ports = [struct.unpack("!H", code[i + 4:i + 6])[0] for i in v4]
        # IPv4: 80 and 8080; then, past AF_INET6's check and its length's (28), 8080 alone.
        assert ports == [80, 8080, 8080], ports
        assert all(_near(code, i + 6) == at["go"] for i in v4)
        six = code.index(bytes.fromhex("66833a17"))             # cmp word [rdx], AF_INET6
        assert v4[1] < six < v4[2] and _near(code, six + 4) == at[rest]
        assert code[six + 10:six + 14] == bytes.fromhex("4183f81c")   # cmp r8d, 28
        assert _near(code, six + 14) == at[rest]
        family = code.index(bytes.fromhex("66833a02"))
        assert _near(code, family + 4) == six
    # Many ports still fit their places in the page.
    many = tuple(range(9000, 9000 + wmc.MAX_LOOPBACK))
    for kind, make in (("connect", wmc.connect_code), ("connectex", wmc.connectex_code)):
        wmc._fits(kind, make((25, 80, 443), many)[0])


# The debugger moves 127.0.0.1 and ::1 on a mapped port to the port it is served on, and
# nothing else.
def test_only_the_loopback_on_a_mapped_port_is_moved():
    calls = wmc.MailCalls(dns="", relay=("", 0), gate="", tell=lambda line: None, mail=False,
                          loopback={8080: 50001})
    assert calls.kinds == wmc.LOOPBACK_KINDS and calls.everywhere and calls.ports == ()
    assert calls.served(wmc.sockaddr("127.0.0.1", 8080)) == wmc.sockaddr("127.0.0.1", 50001)
    assert calls.served(_six(8080)) == _six(50001)
    for other in (wmc.sockaddr("127.0.0.2", 8080), wmc.sockaddr("10.0.0.1", 8080),
                  wmc.sockaddr("127.0.0.1", 8081), _six(8081), _six(8080, bytes(16)),
                  _six(8080)[:16]):
        assert calls.served(other) is None, other
    with pytest.raises(ValueError):
        wmc.MailCalls(dns="", relay=("", 0), gate="", tell=print, mail=False,
                      loopback={p: p + 1 for p in range(9000, 9000 + wmc.MAX_LOOPBACK + 1)})
    with pytest.raises(ValueError):
        wmc.MailCalls(dns="", relay=("", 0), gate="", tell=print, mail=False, loopback={0: 1})
    # No map: nothing of it carried, and the web's calls as they were.
    web = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="", tell=print,
                        mail=False, web=True)
    assert web.kinds == wmc.WEB_KINDS and web.served(wmc.sockaddr("127.0.0.1", 80)) is None


# A stand-in for a held thread's registers.
class _Regs(dict):
    def save(self):
        pass


# The frames the debugger writes for connect (bind address, address, its length) and for
# ConnectEx (address, its length): a mapped loopback port moved with nothing bound; another
# address on it as asked; a web connection still to the relay. (Its memory is this test's own.)
@windows
def test_the_debugger_writes_where_a_connection_goes():
    told: list[str] = []
    calls = wmc.MailCalls(dns="127.53.1.2", relay=("127.53.1.2", 4000), gate="",
                          tell=told.append, mail=False, web=True, loopback={8080: 50001})
    proc = wmc._Process(ctypes.c_void_p(-1).value, 0)
    frame = ctypes.create_string_buffer(0xB0)
    regs = _Regs({wmc._RSP: ctypes.addressof(frame), wmc._RAX: 0})
    cases = [(wmc.sockaddr("127.0.0.1", 8080), wmc.sockaddr("127.0.0.1", 50001)),
             (_six(8080), _six(50001)),
             (wmc.sockaddr("10.0.0.1", 8080), wmc.sockaddr("10.0.0.1", 8080)),
             (_six(8080, b"\xfe\x80" + bytes(13) + b"\x01"),
              _six(8080, b"\xfe\x80" + bytes(13) + b"\x01"))]
    for given, to in cases:
        asked = ctypes.create_string_buffer(given, len(given))
        regs[wmc._RDX] = ctypes.addressof(asked)
        calls._connect(proc, regs)
        raw = frame.raw
        assert raw[0x20:0x22] == b"\0\0", given                      # nothing bound
        assert raw[0x30:0x30 + len(to)] == to and struct.unpack_from("<I", raw, 0x4C)[0] == len(to)
        struct.pack_into("<Q", frame, 0x88, ctypes.addressof(asked))
        calls._connectex(proc, regs)
        raw = frame.raw
        assert raw[0x50:0x50 + len(to)] == to and struct.unpack_from("<I", raw, 0x6C)[0] == len(to)
    assert told == []
    # Port 80 of a public address: still the web's, through the relay.
    asked = ctypes.create_string_buffer(wmc.sockaddr("203.0.113.10", 80), 16)
    regs[wmc._RDX] = ctypes.addressof(asked)
    calls._connect(proc, regs)
    assert frame.raw[0x30:0x40] == wmc.sockaddr("127.53.1.2", 4000)
    assert frame.raw[0x20:0x22] == struct.pack("<H", 2) and len(told) == 1


# On Windows the target's forwarder listens where the jail serves the target's port
# (HASKAP_LOOPBACK_PORTS), on 127.0.0.1 and ::1, and CONNECTs to the target's own.
@windows
def test_the_forwarder_listens_where_the_jail_serves_the_target():
    seen: list[str] = []
    way = socket.socket()
    way.bind(("127.0.0.1", 0))
    way.listen(8)

    def answer():
        while True:
            try:
                c, _ = way.accept()
            except OSError:
                return
            seen.append(c.recv(1024).split(b"\r\n", 1)[0].decode())
            c.sendall(b"HTTP/1.1 200 OK\r\n\r\nthere")
            c.close()
    threading.Thread(target=answer, daemon=True).start()
    from harness.runtime import windows_jail

    served = windows_jail.free_port(both=True)
    client = (f"import socket\n"
              f"for h in ('127.0.0.1', '::1'):\n"
              f"    s = socket.create_connection((h, {served})); print(s.recv(100).decode())\n")
    done = subprocess.run(
        [sys.executable, "-I", str(FORWARD), "--way-out", f"127.0.0.1:{way.getsockname()[1]}",
         "--target", "127.0.0.1:9880", "--", sys.executable, "-c", client],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "HASKAP_LOOPBACK_PORTS": f"9880={served}"})
    way.close()
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["there", "there"]
    assert seen == ["CONNECT 127.0.0.1:9880 HTTP/1.1"] * 2


# Returns: Whether a Windows jail can be made here.
def _jail_ready() -> bool:
    if sys.platform != "win32":
        return False
    from harness.runtime import windows_jail

    return not windows_jail.problem()


# The broker gives a Windows launch whose run names a target app on this computer's loopback
# the forwarder, told the target's real port alone, and the plan's map of it to the port the
# jail serves it on, which the launch's debugger carries connections to.
@pytest.mark.skipif(not _jail_ready(), reason="Windows' sandbox")
def test_the_broker_serves_a_loopback_target_by_its_real_port(tmp_path, monkeypatch):
    from harness.entries import broker, install

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst / "bin", ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    (ws / "true.exe").write_bytes(b"MZ")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    b.command({"op": "launch", "entry": "claude-code", "proxy_socket": "/tmp/relay.sock",
               "target_forward": [["127.0.0.1", 9880]],
               "plan": {"argv": [str(ws / "true.exe"), "http://127.0.0.1:9880/"], "env": {},
                        "chdir": str(ws), "ro": [], "rw": [str(ws)]}})
    win = b._commanded[-1].win
    served = win.plan["loopback"]["9880"]
    assert served != 9880 and win.loopback[9880] == served
    argv = win.plan["argv"]
    assert argv[argv.index("--target") + 1] == "127.0.0.1:9880" and "--as" not in argv
    assert argv[-1] == "http://127.0.0.1:9880/"            # (the real address, as it was)
    assert win.plan["env"]["HASKAP_LOOPBACK_PORTS"] == f"9880={served}"


# The target app: answers every GET with its path, and records them.
class _Target(BaseHTTPRequestHandler):
    paths: ClassVar[list[str]] = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        _Target.paths.append(self.path)
        body = f"TARGET {self.path}\n".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# A Python program run with -I (no sitecustomize, so the debugger alone carries it): the target
# reached by connect and by ConnectEx (asyncio), on 127.0.0.1 and ::1, and a loopback port the
# plan does not map tried.
PROBE = '''
import asyncio, socket, sys
port, other = int(sys.argv[1]), int(sys.argv[2])
def get(host, port, path):
    try:
        with socket.create_connection((host, port), timeout=10) as s:
            s.sendall(f"GET {path} HTTP/1.0\\r\\nHost: t\\r\\n\\r\\n".encode())
            got = b""
            while chunk := s.recv(300):
                got += chunk
            return got.decode("latin-1").splitlines()[-1]
    except OSError as exc:
        return type(exc).__name__
async def by_connectex(host, path):
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
        w.write(f"GET {path} HTTP/1.0\\r\\nHost: t\\r\\n\\r\\n".encode())
        await w.drain()
        last = (await asyncio.wait_for(r.read(), 10)).decode("latin-1").splitlines()[-1]
        w.close()
        return last
    except (OSError, asyncio.TimeoutError) as exc:
        return type(exc).__name__
print("v4", get("127.0.0.1", port, "/v4"))
print("v6", get("::1", port, "/v6"))
print("unmapped", get("127.0.0.1", other, "/unmapped"))
print("connectex4", asyncio.run(by_connectex("127.0.0.1", "/cx4")))
print("connectex6", asyncio.run(by_connectex("::1", "/cx6")))
'''


# In a real AppContainer with no network, the target app this computer runs on its loopback is
# reached at its real address, 127.0.0.1:PORT and [::1]:PORT, by Windows' own curl (its import
# table's connect) and by a Python program (_socket bound to ws2_32.dll's exports, and asyncio's
# ConnectEx), each through the gate, which records it as the target; a loopback port the plan
# does not map (another server of this computer) is not reached.
@pytest.mark.skipif(not (_jail_ready() and CURL.is_file()), reason="Windows' sandbox and its curl")
def test_a_jailed_program_reaches_the_target_by_its_real_address(tmp_path):
    from harness.entries import broker
    from harness.runtime import jail

    target = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    other = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    for srv in (target, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    port, unmapped = target.server_address[1], other.server_address[1]
    _Target.paths = []
    gate = way_out.HostsGate((), parent=tmp_path, target=("127.0.0.1", port),
                             record=tmp_path / way_out.RECORD, entry_id="probe")
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")

    # Runs ``argv`` in a real jail whose way out is the gate and whose run's target is the app,
    # through its forwarder as the broker starts it.
    def jailed(argv: list[str]):
        fwd = jail.Forward(socket=gate.path, forwarder=broker.FORWARDER, port=broker.PROXY_PORT,
                           python="/usr/bin/python3")
        spec = jail.JailSpec(chdir=tmp_path, mounts=(jail.ro(tmp_path), jail.ro(FORWARD)),
                             forward=fwd, loopback_ports=(port,))
        cmd = jail.argv(spec, ["/usr/bin/python3", "-I", str(FORWARD), "--way-out",
                               f"127.0.0.1:{broker.PROXY_PORT}", "--target",
                               f"127.0.0.1:{port}", "--", *argv], missing=RuntimeError())
        env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
        return subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env,
                              check=False, stdin=subprocess.DEVNULL)
    try:
        curl = jailed([str(CURL), "-sS", "--noproxy", "*", "--max-time", "8",
                       f"http://127.0.0.1:{port}/curl4", f"http://[::1]:{port}/curl6"])
        python = jailed(["/usr/bin/python3", "-I", str(probe), str(port), str(unmapped)])
    finally:
        gate.close()
        target.shutdown()
        other.shutdown()
    assert curl.stdout.split("\n")[:2] == ["TARGET /curl4", "TARGET /curl6"], (
        curl.stdout, curl.stderr[-3000:])
    said = dict(line.split(" ", 1) for line in python.stdout.splitlines() if " " in line)
    assert said.get("v4") == "TARGET /v4" and said.get("v6") == "TARGET /v6", (
        python.stdout, python.stderr[-3000:])
    assert said["connectex4"] == "TARGET /cx4" and said["connectex6"] == "TARGET /cx6"
    assert not said["unmapped"].startswith("TARGET")
    assert sorted(_Target.paths) == sorted(["/curl4", "/curl6", "/v4", "/v6", "/cx4", "/cx6"])
    rows = [(r["target"], r["allowed"]) for r in way_out.rows(tmp_path)]
    assert rows.count((f"127.0.0.1:{port}", True)) == 6, rows
