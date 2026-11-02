"""Real-kernel checks of the macOS Z.ai-only network sandbox (harness.runtime.macos_net).

A real Seatbelt child (sandbox-exec, the profile macos_seatbelt builds for
net="registries") may reach the allow-list gate and nothing else: not another
loopback listener, not an address of this Mac, not by name. Through the gate it
reaches only the allowed host on 443 (the "upstream" is a local stand-in listener
the gate dials in place of the real name), and an unlisted host or port is refused.
"""
import json
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness.runtime import macos_net, macos_seatbelt  # noqa: E402

PROBE = r"""
import json, socket, sys
a = json.loads(sys.argv[1])
out = {}
def tcp(addr, fam=socket.AF_INET):
    s = socket.socket(fam); s.settimeout(3)
    try:
        s.connect(addr); return "connected"
    except OSError as e:
        return type(e).__name__ + ":" + str(e.errno)
    finally:
        s.close()
def connect(host, port):
    s = socket.create_connection(("127.0.0.1", a["gate"]), timeout=5)
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    line = s.recv(200).split(b"\r\n", 1)[0].decode()
    if " 200 " in line:
        s.sendall(b"ping"); line += " | " + s.recv(20).decode()
    s.close(); return line
out["other_loopback"] = tcp(("127.0.0.1", a["other"]))
out["other_localhost"] = tcp(("::1", a["other"]), socket.AF_INET6)
out["lan_direct"] = tcp((a["lan"], a["other"]))
out["internet_direct"] = tcp(("1.1.1.1", 443))
try:
    socket.getaddrinfo("example.com", 443); out["dns"] = "resolved"
except OSError:
    out["dns"] = "refused"
out["allowed"] = connect("api.z.ai", 443)
out["other_host"] = connect("example.com", 443)
out["other_port"] = connect("api.z.ai", 8443)
print(json.dumps(out))
"""


def _lan():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.2"
    finally:
        s.close()


def _server(handler):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(8)
    def run():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(c,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return s


def _echo(c):
    try:
        c.sendall(b"pong:" + c.recv(10))
    finally:
        c.close()


@unittest.skipUnless(sys.platform == "darwin" and Path(macos_seatbelt.SANDBOX_EXEC).exists(),
                     "needs macOS sandbox-exec")
class ZaiGateSandbox(unittest.TestCase):
    def setUp(self):
        self.upstream = _server(_echo)
        self.other = _server(_echo)
        self.gate = macos_net.ZaiGate(
            ("api.z.ai",), resolve=lambda h, p: ("127.0.0.1", self.upstream.getsockname()[1]))
        for closer in (self.gate.close, self.upstream.close, self.other.close):
            self.addCleanup(closer)

    def run_probe(self):
        policy = macos_seatbelt.profile((), **macos_net.seatbelt_args(self.gate))
        self.assertEqual(macos_net.verify_profile(policy, self.gate), [])
        arg = json.dumps({"gate": self.gate.port, "other": self.other.getsockname()[1],
                          "lan": _lan()})
        done = subprocess.run(
            [macos_seatbelt.SANDBOX_EXEC, "-p", policy, sys.executable, "-I", "-S", "-c", PROBE, arg],
            capture_output=True, text=True, timeout=60,
            env={**macos_net.environment(self.gate), "PATH": "/usr/bin:/bin"})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_only_the_gate_is_reachable_and_only_for_the_allowed_host(self):
        out = self.run_probe()
        for name in ("other_loopback", "other_localhost", "lan_direct", "internet_direct"):
            self.assertTrue(out[name].startswith(("PermissionError", "OSError")), (name, out[name]))
        self.assertNotEqual(out["dns"], "resolved")
        self.assertIn("200", out["allowed"])
        self.assertTrue(out["allowed"].endswith("pong:ping"), out["allowed"])
        self.assertIn("403", out["other_host"])
        self.assertIn("403", out["other_port"])
        self.assertEqual(self.gate.reached(), ["api.z.ai:443"])
        self.assertEqual(self.gate.refused(), ["example.com:443", "api.z.ai:8443"])

    def test_admit_switch_cuts_new_connections(self):
        self.gate.admit = lambda: False
        out = self.run_probe()
        self.assertIn("403", out["allowed"])
        self.assertEqual(self.gate.reached(), [])


class Fragment(unittest.TestCase):
    def test_environment_and_args_name_only_the_gate(self):
        gate = macos_net.ZaiGate(("api.z.ai",))
        self.addCleanup(gate.close)
        env = macos_net.environment(gate)
        self.assertEqual({v for k, v in env.items() if "PROXY" in k.upper() and "NO_" not in k.upper()},
                         {gate.url})
        self.assertEqual(macos_net.seatbelt_args(gate), {"net": "registries", "proxy": gate.url})
        self.assertTrue(gate.url.startswith("http://127.0.0.1:"))

    def test_verify_profile_flags_extra_grants(self):
        gate = macos_net.ZaiGate(("api.z.ai",))
        self.addCleanup(gate.close)
        good = f'(deny default)\n(allow network-outbound (remote tcp "localhost:{gate.port}"))'
        self.assertEqual(macos_net.verify_profile(good, gate), [])
        self.assertTrue(macos_net.verify_profile(good + "\n(allow network-outbound (remote ip))", gate))
        self.assertTrue(macos_net.verify_profile("(deny default)", gate))


if __name__ == "__main__":
    unittest.main()
