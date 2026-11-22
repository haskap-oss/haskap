# harness/runtime/macos_net.py
# Purpose: macOS counterpart of the Linux Z.ai-only network sandbox: a loopback allow-listing CONNECT proxy plus the Seatbelt settings that make it the confined process's only way out (the GLM Coding Plan's Z.ai hosts; the Kimi Code CLI's hosts).
# Used by: the macOS confinement layer (harness.runtime.macos_seatbelt callers: glm_macos, kimi_macos); tests/native_runtime/test_macos_net.py, test_kimi_macos.py.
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


# An allow-list gate on a loopback TCP port. Same behaviour and record as
# zai_gate.Gate (``seen``, ``refused``, ``reached``, ``close``); only the listening
# socket differs.
class HostGate(zai_gate.Gate):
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
        # Never held here (zai_gate.Gate holds a paused entry's gate; a Mac session has none).
        self.held = threading.Event()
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


# The GLM Coding Plan's gate (the plan's Z.ai hosts).
class ZaiGate(HostGate):
    pass


# The Kimi Code CLI's hosts, from the pinned @moonshot-ai/kimi-code 2.1.1 (dist/main.mjs,
# tarball sha512 equal to config/toolchains.yaml's pin): its two documented regions'
# ``KIMI_REGION_PROFILES`` name ``oauthHost`` https://auth.kimi.com (mainland-cn, also
# ``DEFAULT_KIMI_CODE_OAUTH_HOST``) and https://auth.kimi.ai (global) for the device-code
# sign-in, and ``baseUrl`` https://api.kimi.com/coding/v1 and https://api.kimi.ai/coding/v1
# for the model, usage (``managed-usage``: ``kimiCodeBaseUrl``) and the membership's web
# search (``<baseUrl>/search``). Left out on purpose: the CDN hosts (code.kimi.com,
# code.kimi.ai, cdn.kimi.com: self-update, ripgrep, plugin, computer-use and WebBridge
# downloads), telemetry-logs.kimi.com (telemetry, off), code-rc.kimi.com/.ai (Remote
# Control, never started) and the www sites (pages a person opens in their browser).
KIMI_HOSTS = ("auth.kimi.com", "api.kimi.com", "auth.kimi.ai", "api.kimi.ai")


# The Kimi Code CLI's gate: HostGate limited to KIMI_HOSTS (or fewer).
# Errors: ValueError for a host outside KIMI_HOSTS.
class KimiGate(HostGate):
    def __init__(self, hosts: tuple[str, ...] = KIMI_HOSTS, *, resolve=None, admit=None):
        outside = sorted({h.lower() for h in hosts} - set(KIMI_HOSTS))
        if outside or not hosts:
            raise ValueError("the Kimi gate admits only the Kimi Code CLI's hosts")
        super().__init__(tuple(hosts), resolve=resolve, admit=admit)


# Returns: keyword arguments for macos_seatbelt.command/profile that confine a
#   process to gate: net="registries" and the gate's URL as the only endpoint.
def seatbelt_args(gate: HostGate) -> dict:
    return {"net": "registries", "proxy": gate.url}


# Returns: the proxy environment for the confined process (and NO_PROXY empty, so
#   nothing is sent around the gate).
def environment(gate: HostGate) -> dict[str, str]:
    env = {name: gate.url for name in PROXY_ENV}
    env["NO_PROXY"] = env["no_proxy"] = ""
    return env


_ALLOW = re.compile(r'^\(allow network[^\n]*$', re.MULTILINE)


# Returns: the reasons profile_text (a finished Seatbelt profile) grants network
#   beyond the gate at url; [] when the only network grant is
#   ``network-outbound (remote tcp "localhost:PORT")`` for it. With gate None the
#   policy must grant no internet route at all (Unix socket grants only). With
#   listener_port, the Kimi Code CLI server's inherited listener
#   (macos_seatbelt.inherited_listener_rules) must be there exactly, ending the
#   policy, and is the one inbound grant; without it no inbound grant may appear.
#   A guard for the integration, not a substitute for the kernel enforcement it
#   describes.
def verify_profile(profile_text: str, gate: HostGate | None, *,
                   listener_port: int = 0) -> list[str]:
    from harness.runtime import macos_seatbelt

    want = f'(allow network-outbound (remote tcp "localhost:{gate.port}"))' if gate else None
    inbound = ""
    if listener_port:
        rules = macos_seatbelt.inherited_listener_rules(listener_port)
        inbound = rules[0]
    problems = []
    found = False
    for line in _ALLOW.findall(profile_text):
        if want is not None and line.strip() == want:
            found = True
        elif inbound and line.strip() == inbound:
            continue
        elif ("(literal" in line or "(subpath" in line) and "network-bind" not in line \
                and "network-inbound" not in line:
            # A Unix socket grant is a file path, not an internet route.
            continue
        else:
            problems.append(f"extra network grant: {line.strip()}")
    if want is not None and not found:
        problems.append("the gate's endpoint is not allowed")
    if listener_port and profile_text.splitlines()[-2:] != rules:
        problems.append("the inherited listener's rules do not end the policy")
    return problems
