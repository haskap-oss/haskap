# tests/security/test_attacker_net.py
# Purpose: The app-scoped terminal network mode reaches only the copy of the application
#   Haskap started on this computer, and refuses every other address: another loopback port,
#   the system resolver, a LAN address and a public host. No agent is offered it in this build.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: listeners this test starts on loopback (one stands for the started
# application, one for another local service), this computer's own LAN address, and a
# public address literal that is decided before any packet is sent. Nothing leaves the
# computer and no real service is connected to.

from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

from harness.runtime import confine, confine_net, terminal_net
from tests.security.test_terminal_net import PUBLIC_IP, _own_addresses, needs_sandbox

LOOPBACK = ipaddress.IPv4Address("127.0.0.1")


def _addr(ip: str, port: int) -> bytes:
    return confine_net._sockaddr(ipaddress.ip_address(ip), port)


# The decision itself: an app-scoped Policy allows exactly the started endpoints and
# refuses everything else, with no listener check and no resolver.
def test_app_scope_allows_only_the_started_application():
    app = {(LOOPBACK, 8080), (ipaddress.IPv6Address("::1"), 8080)}
    p = confine_net.Policy(None, [], scoped=False, app=app)
    assert p.inet(_addr("127.0.0.1", 8080)) == 0           # the started app
    assert p.inet(_addr("::1", 8080)) == 0                 # the same over IPv6
    # Another loopback port (the attacker's own helper, another local service), the
    # resolver, a LAN address, a public host and cloud metadata: all refused.
    for ip, port in [("127.0.0.1", 8081), ("127.0.0.1", 9000), ("127.0.0.53", 53),
                     ("10.1.2.3", 8080), ("192.168.1.9", 80), (PUBLIC_IP, 443),
                     ("169.254.169.254", 80)]:
        assert p.inet(_addr(ip, port)) == errno_eacces(), (ip, port)
    # A datagram to the app endpoint is refused too (app scope is TCP to the app only).
    assert p.inet(_addr("127.0.0.1", 8080), kind=socket.SOCK_DGRAM) == errno_eacces()


def errno_eacces() -> int:
    import errno

    return errno.EACCES


# confine_env turns the app mode into "app=<targets>" from TARGETS, and into "none" (no
# network) when no application was started: it fails closed.
def test_app_mode_confine_env_is_the_started_targets_or_closed():
    token = terminal_net.TARGETS.set(("127.0.0.1:8080", "::1:8080"))
    try:
        assert terminal_net.confine_env(terminal_net.APP) == "app=127.0.0.1:8080,::1:8080"
    finally:
        terminal_net.TARGETS.reset(token)
    token = terminal_net.TARGETS.set(())
    try:
        assert terminal_net.confine_env(terminal_net.APP) == "none"
    finally:
        terminal_net.TARGETS.reset(token)


PROBE = """
import json, socket, sys
report, targets = sys.argv[1], json.loads(sys.argv[2])
out = {}
for name, fam, ip, port in targets:
    s = socket.socket(getattr(socket, fam), socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect((ip, port))
        out[name] = "connected"
    except PermissionError:
        out[name] = "PermissionError"
    except OSError as exc:
        out[name] = type(exc).__name__
    finally:
        s.close()
open(report, "w").write(json.dumps(out))
"""


# The real terminal: an app-scoped confined process reaches the started application and is
# refused another loopback port (with a listener of its own), the resolver, a LAN address
# and a public host. The started application is held by this test, not by the confined
# tree, so the allow-list, not a listener check, is what lets it through.
@needs_sandbox
def test_app_scoped_terminal_reaches_only_the_started_app(tmp_path):
    app = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        app.bind(("127.0.0.1", 0))
        app.listen(8)
        other.bind(("127.0.0.1", 0))
        other.listen(8)
        app_port = app.getsockname()[1]
        other_port = other.getsockname()[1]
        lan, _link = _own_addresses()
        targets = [["app", "AF_INET", "127.0.0.1", app_port],
                   ["other", "AF_INET", "127.0.0.1", other_port],
                   ["dns", "AF_INET", "127.0.0.53", 53],
                   ["public", "AF_INET", PUBLIC_IP, 443]]
        if lan:
            targets.append(["lan", "AF_INET", lan, app_port])
        work = tmp_path / "w"
        work.mkdir()
        probe = work / "probe.py"
        probe.write_text(PROBE)
        report = work / "report.json"
        argv = confine.command(
            [sys.executable, "-I", str(probe), str(report), json.dumps(targets)],
            writable=[work], net=confine.APP, app=[f"127.0.0.1:{app_port}"])
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(work)}
        code = subprocess.run(argv, env=env, cwd=work, timeout=60, check=False).returncode
        assert code == 0, code
        r = json.loads(Path(report).read_text())
        assert r["app"] == "connected", r
        for name in ("other", "dns", "public", *(["lan"] if lan else [])):
            assert r[name] == "PermissionError", (name, r.get(name))
    finally:
        app.close()
        other.close()
