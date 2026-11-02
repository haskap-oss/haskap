# harness/runtime/macos_net.py
# Purpose: macOS counterpart of the Linux Z.ai-only network sandbox: a loopback allow-listing CONNECT proxy plus the Seatbelt settings that make it the confined process's only way out.
# Used by: the macOS confinement layer (harness.runtime.macos_seatbelt callers); tests/native_runtime/test_macos_net.py.
#
# On Linux the GLM Coding Plan runs Claude Code in a bubblewrap sandbox with an empty
# network namespace whose one way out is a forwarder to harness.subscription.zai_gate
# (a CONNECT allow-list on a Unix socket). macOS has no network namespaces, but
# Seatbelt can allow outbound TCP to exactly one loopback endpoint and nothing else
# (macos_seatbelt.profile(net="registries", proxy=URL) emits
# ``(allow network-outbound (remote tcp "localhost:PORT"))`` under ``(deny default)``,
# so DNS, other loopback ports, the LAN and the internet are all refused by the
# kernel). This module supplies the other half: ``ZaiGate``, the same allow-list as
# ``zai_gate.Gate`` (CONNECT to the listed hosts on port 443 only, 403 otherwise,
# ``admit`` switch, ``seen`` record) listening on 127.0.0.1 instead of a Unix socket.
# The confined process resolves no names and opens no sockets of its own: it sends
# ``CONNECT api.z.ai:443`` to the gate (HTTPS_PROXY), and the gate dials the host from
# outside the sandbox. TLS stays end to end with Z.ai's real certificate.
#
# Integration point for the Seatbelt owner (see ``seatbelt_args`` and ``environment``):
#   gate = macos_net.ZaiGate(hosts, admit=...)
#   argv = macos_seatbelt.command(argv, writable, **macos_net.seatbelt_args(gate), ...)
#   env  = macos_net.environment(gate)   # HTTPS_PROXY etc. for the confined process
# Nothing else in the profile may grant network (no ``indexes``, no ``app``, net must
# stay "registries"); ``verify_profile`` checks a finished profile text for that.
# Standard library only apart from zai_gate (itself standard library only).

from __future__ import annotations

import re
import socket
import threading

from harness.subscription import zai_gate

LOOPBACK = "127.0.0.1"
# The proxy variables a confined client honours; all name the gate.
PROXY_ENV = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")


# The Z.ai allow-list gate on a loopback TCP port. Same behaviour and record as
# zai_gate.Gate (``seen``, ``refused``, ``reached``, ``close``); only the listening
# socket differs.
class ZaiGate(zai_gate.Gate):
    # Binds 127.0.0.1 on an ephemeral port and starts accepting.
    # Inputs: as zai_gate.Gate.
    def __init__(self, hosts: tuple[str, ...], *, resolve=None, admit=None):
        self.hosts = frozenset(h.lower() for h in hosts)
        self.admit = admit
        self.resolve = resolve or (lambda host, port: (host, port))
        self.seen: list[dict] = []
        self.dropped = 0
        self._lock = threading.Lock()
        self._stop = False
        self._dir = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.sock.bind((LOOPBACK, 0))
            self.sock.listen(32)
        except OSError:
            self.sock.close()
            raise
        self.port = self.sock.getsockname()[1]
        self.path = None
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True).start()

    # The proxy URL a confined client is given (and the one endpoint Seatbelt allows).
    @property
    def url(self) -> str:
        return f"http://{LOOPBACK}:{self.port}"

    # Stops accepting and ends the open tunnels.
    def close(self) -> None:
        from harness.runtime import served

        self._stop = True
        served.close(self.sock)
        self._conns.end()


# Returns: keyword arguments for macos_seatbelt.command/profile that confine a
#   process to gate: net="registries" and the gate's URL as the only endpoint.
def seatbelt_args(gate: ZaiGate) -> dict:
    return {"net": "registries", "proxy": gate.url}


# Returns: the proxy environment for the confined process (and NO_PROXY empty, so
#   nothing is sent around the gate).
def environment(gate: ZaiGate) -> dict[str, str]:
    env = {name: gate.url for name in PROXY_ENV}
    env["NO_PROXY"] = env["no_proxy"] = ""
    return env


_ALLOW = re.compile(r'^\(allow network[^\n]*$', re.M)


# Returns: the reasons profile_text (a finished Seatbelt profile) grants network
#   beyond the gate at url; [] when the only network grant is
#   ``network-outbound (remote tcp "localhost:PORT")`` for it. A guard for the
#   integration, not a substitute for the kernel enforcement it describes.
def verify_profile(profile_text: str, gate: ZaiGate) -> list[str]:
    want = f'(allow network-outbound (remote tcp "localhost:{gate.port}"))'
    problems = []
    found = False
    for line in _ALLOW.findall(profile_text):
        if line.strip() == want:
            found = True
        elif "(literal" in line or "(subpath" in line:
            # A Unix socket grant is a file path, not an internet route.
            continue
        else:
            problems.append(f"extra network grant: {line.strip()}")
    if not found:
        problems.append("the gate's endpoint is not allowed")
    return problems
