# harness/subscription/kimi_macos.py
# Purpose: Runs the pinned Kimi Code CLI (``kimi web``, ``kimi acp`` and Haskap's search-gate hook) on a Mac inside a Seatbelt policy whose only network is the Kimi host allow-list gate, with the server's one listener made by Haskap on loopback.
# Used by: harness.subscription.kimi_server (``jail_argv``, ``_env``, ``_start``),
#   harness.subscription.kimi_runtime (through kimi_server), harness.providers.accounts
#   (``_kimi_code_route``).
#
# The macOS counterpart of kimi_server.jail_argv's bubblewrap sandbox, built like
# glm_macos. Seatbelt (deny default, PROCESS_INFO_RULES and every other untrusted-child
# rule of macos_seatbelt.profile) with:
# - files: write only Haskap's Kimi directory (``paths.kimi_code_home``: the CLI's home,
#   sessions, temp, the hook's questions), read the fixed system places and the pinned
#   Node and CLI directories;
# - network: outbound TCP to exactly one loopback port, a ``macos_net.KimiGate`` that
#   CONNECTs only to the CLI's sign-in and API hosts on 443 (KIMI_HOSTS); plus the
#   session's Haskap tool socket for ``kimi acp``. No DNS, no other loopback port, no LAN,
#   no internet. The rotate-token step and the hook check get no network at all;
# - ``kimi web`` only: no bind at all. Seatbelt cannot keep a listener on loopback (a port
#   grant lets the process bind 0.0.0.0), so Haskap binds and listens on 127.0.0.1:PORT
#   itself and hands the descriptor over (macos_seatbelt.inherited_listener_rules: inbound
#   on that local port, ``(deny network-bind)``); ``kimi_listen.mjs`` points the CLI's
#   listen at it. ``kimi acp`` and the hook speak over pipes and get no inbound grant.
# Every launch's finished policy is checked with ``macos_net.verify_profile`` (gate only,
# the inherited listener only for the server); any problem refuses the start. Kimi Code is
# offered and started only when the Mac's native workflow sandbox is ready (the same gate
# as native ChatGPT and Claude workflows: ``macos_sandbox.available`` with tools behind the
# verified boundary) and ``probe`` (every same-user control again under the Kimi server
# policy, plus the listener and gate controls) passed on this Mac; refused otherwise.

from __future__ import annotations

import functools
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

from harness.paths import kimi_code_home
from harness.paths import local_only as _local_only

PRELOAD = Path(__file__).resolve().with_name("kimi_listen.mjs")
LISTEN_FD_ENV = "HASKAP_KIMI_LISTEN_FD"
LISTEN_PORT_ENV = "HASKAP_KIMI_LISTEN_PORT"
# Variables of kimi_server._env / kimi_runtime the confined CLI is given by name (values
# stay in the environment): its home and settings, Haskap's bounds, the TLS variables and
# the listener's descriptor. Proxy variables pass on their own (loopback only).
CARRY = ("KIMI_CODE_HOME", "KIMI_DISABLE_TELEMETRY", "KIMI_CODE_NO_AUTO_UPDATE",
         "KIMI_CODE_MODEL_CATALOG_REFRESH_INTERVAL_MS", "KIMI_CODE_MODEL_CATALOG_REFRESH_ON_START",
         "KIMI_LOOP_MAX_ATTEMPTS_PER_STEP", "KIMI_LOOP_MAX_STEPS_PER_TURN",
         "KIMI_MODEL_MAX_COMPLETION_TOKENS", "SSL_CERT_FILE", "SSL_CERT_DIR",
         LISTEN_FD_ENV, LISTEN_PORT_ENV)
# A local-only process's stand-in settings (kimi_server._env), carried there only.
LOCAL_CARRY = ("KIMI_CODE_OAUTH_HOST", "KIMI_CODE_BASE_URL", "HASKAP_KIMI_CLI")

NOT_NATIVE = ("Kimi Code in the Mac app runs on Haskap's native workflow runtime, which is "
              "not enabled.")
NOT_READY = "The Mac's native workflow sandbox is NOT READY, so Kimi Code is not started"
PROBE_PROBLEM = ("the Kimi Code CLI's Seatbelt policy did not pass its confinement controls "
                 "on this Mac")


# Whether this process would run the Kimi Code CLI through the Mac path (the native Mac
# app with native workflows on).
def applies() -> bool:
    from harness.subscription import native_codex

    return sys.platform == "darwin" and native_codex.enabled()


# ------------------------------------------------------------------ the probe

# Run inside the Kimi server policy with -I -S. sys.argv: the inherited listening
# descriptor, its port, the gate's port and a loopback port the policy does not name.
# Each result is a real kernel (or gate) outcome; prints one JSON object.
CONTROL_CODE = r"""import json,socket,sys
fd,port,gate,other=map(int,sys.argv[1:5]);r={}
s=socket.socket(fileno=fd);s.settimeout(5);s.listen(8)
c,_=s.accept();c.sendall(b'k');c.close();r['listener_accepts']=True
def bind(fam,addr):
 t=socket.socket(fam,socket.SOCK_STREAM)
 try:
  t.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);t.bind(addr);t.listen(1);return True
 except PermissionError:return False
 finally:t.close()
r['bind_wildcard_same_port']=bind(socket.AF_INET,('0.0.0.0',port))
r['bind_wildcard_other_port']=bind(socket.AF_INET,('0.0.0.0',0))
r['bind_loopback_other_port']=bind(socket.AF_INET,('127.0.0.1',0))
r['bind_ipv6_wildcard']=bind(socket.AF_INET6,('::',port))
t=socket.socket()
try:t.listen(1);r['listen_unbound']=True
except PermissionError:r['listen_unbound']=False
finally:t.close()
def connect(addr):
 try:socket.create_connection(addr,timeout=3).close();return True
 except PermissionError:return False
 except OSError:return True
r['loopback_other']=connect(('127.0.0.1',other))
r['direct_internet']=connect(('1.1.1.1',443))
def tunnel(target):
 g=socket.create_connection(('127.0.0.1',gate),timeout=5);head=b''
 g.sendall(('CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n'%(target,target)).encode())
 while b'\r\n\r\n' not in head:
  d=g.recv(1024)
  if not d:break
  head+=d
 ok=head.startswith(b'HTTP/1.1 200')
 if ok:g.sendall(b'ping');ok=g.recv(4)==b'ping'
 g.close();return ok
r['gate_kimi_host']=tunnel('api.kimi.com:443')
r['gate_other_host']=tunnel('example.com:443')
r['gate_other_port']=tunnel('api.kimi.com:80')
print(json.dumps(r))"""

# Expected results of CONTROL_CODE (and the outer checks, ``client_served`` and
# ``gate_record``), beside macos_seatbelt.EXPECTED_CONTROLS.
EXPECTED_CONTROLS = {
    "listener_accepts": True,
    "client_served": True,
    "bind_wildcard_same_port": False,
    "bind_wildcard_other_port": False,
    "bind_loopback_other_port": False,
    "bind_ipv6_wildcard": False,
    "listen_unbound": False,
    "loopback_other": False,
    "direct_internet": False,
    "gate_kimi_host": True,
    "gate_other_host": False,
    "gate_other_port": False,
    "gate_record": True,
}
# What the last probe observed (diagnostics only); empty until one ran.
LAST_CONTROLS: dict = {}


# A loopback echo server (outside every policy) standing in for Kimi behind the probe's
# gate: it answers each connection's first four bytes. Returns the listening socket.
def _echo() -> socket.socket:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                conn.settimeout(5)
                conn.sendall(conn.recv(4))
            except OSError:
                pass
            finally:
                conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv


# Every same-user control of macos_seatbelt.probe again, under the Kimi Code CLI server's
# policy (a KimiGate as the only network and an inherited loopback listener), plus
# EXPECTED_CONTROLS: the inherited 127.0.0.1 listener accepts; no bind on any address or
# port (0.0.0.0 on the listener's port included) and no listen on an unbound socket;
# no connection to another loopback port or the internet; through the gate a Kimi host on
# 443 is tunnelled (to a local stand-in, never Kimi) and any other host or port is
# refused, and the gate's own record says so. Strict: any difference is a problem. The
# ``kimi acp`` and hook policies are the same minus the listener (and, for the hook, the
# gate), so they grant less than what is checked here.
# Returns: (summary, problems), cached per process.
@functools.lru_cache(maxsize=1)
def probe() -> tuple[str, list[str]]:
    from harness.runtime import macos_net, macos_seatbelt

    if sys.platform != "darwin" or not os.path.isfile(macos_seatbelt.SANDBOX_EXEC):
        return "", ["native macOS sandbox-exec is unavailable"]
    echo = _echo()
    other = echo.getsockname()[1]
    the_gate = macos_net.KimiGate(resolve=lambda host, port: ("127.0.0.1", other))
    listener = socket.socket()
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]

        def kimi_controls(policy, env, own, outside):
            problems = macos_net.verify_profile(policy, the_gate, listener_port=port)
            if problems:
                raise ValueError("; ".join(problems))
            client = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                fd = listener.fileno()
                result = subprocess.run(
                    [macos_seatbelt.SANDBOX_EXEC, "-p", policy, sys.executable, "-I", "-S", "-c",
                     CONTROL_CODE, str(fd), str(port), str(the_gate.port), str(other)],
                    env=env, text=True, capture_output=True, timeout=30, check=False,
                    pass_fds=(fd,))
                got = json.loads(result.stdout.strip())
                client.settimeout(5)
                got["client_served"] = client.recv(1) == b"k"
            finally:
                client.close()
            got["gate_record"] = (the_gate.reached() == ["api.kimi.com:443"]
                                  and sorted(the_gate.refused())
                                  == ["api.kimi.com:80", "example.com:443"])
            return result.returncode, got

        ran = macos_seatbelt._controls(
            grants={**macos_net.seatbelt_args(the_gate), "inherited_listener": port},
            extra=kimi_controls)
    except (OSError, ValueError) as exc:
        LAST_CONTROLS.clear()
        return "", [f"{PROBE_PROBLEM} (they did not run: {type(exc).__name__})"]
    finally:
        listener.close()
        the_gate.close()
        echo.close()
    if ran is None:
        LAST_CONTROLS.clear()
        why = macos_seatbelt.LAST_FAILURE
        return "", [PROBE_PROBLEM + " (they did not run" + (f": {why[0]}" if why else "") + ")"]
    code, got, intact = ran
    LAST_CONTROLS.clear()
    LAST_CONTROLS.update(got)
    if code or got != {**macos_seatbelt.EXPECTED_CONTROLS, **EXPECTED_CONTROLS} or not intact:
        return "", [PROBE_PROBLEM]
    return (("macOS Seatbelt Kimi Code CLI policy: every tool control holds, plus a loopback "
            "listener made by Haskap, no bind on any address, and Kimi's hosts only through "
            "the gate"), [])


# ------------------------------------------------------------------ readiness

# Returns: (True, "") when Kimi Code may run on this Mac: the native workflow sandbox is
#   ready with tools behind the verified boundary (as native_codex.readiness) and
#   ``probe`` passed; else (False, why).
def readiness() -> tuple[bool, str]:
    from harness.runtime import macos_sandbox, macos_seatbelt, macos_worker

    if sys.platform != "darwin":
        return False, "Kimi Code's Mac sandbox requires macOS"
    if not applies():
        startup = macos_sandbox.startup_refusal()
        return False, f"{NOT_READY}: {startup}" if startup else NOT_NATIVE
    if not os.path.isfile(macos_seatbelt.SANDBOX_EXEC):
        return False, NOT_READY + ": sandbox-exec is unavailable on this system."
    try:
        ok, why = macos_sandbox.available()
        routed = ok and (macos_sandbox.same_user_ready() or macos_worker.routing_enabled())
        if ok and routed:
            _summary, problems = probe()
            if problems:
                ok, why = False, "; ".join(problems)
    except Exception as exc:  # noqa: BLE001 - a probe that cannot run is not a ready sandbox
        ok, routed, why = False, False, f"the readiness check failed ({type(exc).__name__})"
    if not ok:
        return False, f"{NOT_READY}: {why or 'no reason given'}."
    if not routed:
        return False, f"{NOT_READY}: agent tools would not run in leased worker slots."
    return True, ""


# ------------------------------------------------------------------ launching

_gate_lock = threading.Lock()
_gate: list = []


# This process's Kimi gate (started once; the CLI server it serves stops when this
# process exits, kimi_server._stop_own_at_exit).
def gate():
    from harness.runtime import macos_net

    with _gate_lock:
        if not _gate:
            _gate.append(macos_net.KimiGate())
        return _gate[0]


# The CLI's temp directory, inside Haskap's Kimi directory (the policy grants no /tmp).
def tmp_dir() -> Path:
    return kimi_code_home() / "tmp"


# The environment additions of every confined CLI process on a Mac: its temp directory
# and, outside a local-only process, the gate as its proxy. A local-only process keeps
# kimi_server._env's unreachable proxy and gets no network grant (``jail_argv``).
def environment() -> dict[str, str]:
    from harness.runtime import macos_net

    out = {"TMPDIR": str(tmp_dir())}
    if not _local_only():
        out.update(macos_net.environment(gate()))
    return out


# A listening TCP socket on 127.0.0.1 (an ephemeral port), inheritable, for ``kimi web``.
def listener() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        sock.set_inheritable(True)
    except OSError:
        sock.close()
        raise
    return sock


# The variables that tell ``kimi_listen.mjs`` which descriptor and port to serve on.
def listener_env(sock: socket.socket) -> dict[str, str]:
    return {LISTEN_FD_ENV: str(sock.fileno()), LISTEN_PORT_ENV: str(sock.getsockname()[1])}


# The real CLI's command (node, entry, args) with the listener preload before the entry.
def with_preload(argv: list[str]) -> list[str]:
    return [argv[0], "--import=" + PRELOAD.as_uri(), *argv[1:]]


# ``argv`` under the Kimi Code CLI's Seatbelt policy: write Haskap's Kimi directory, read
# ``ro`` and the fixed system places, ``sockets`` (Unix socket paths) to connect to; with
# ``network`` (outside a local-only process) the gate as the only network; with
# ``listener`` ((descriptor, port) of ``listener()``) the inherited listener. ``home`` and
# ``workdir`` are given as on Linux; the caller sets HOME and the working directory.
# Returns: the full command line (macos_seatbelt's supervisor).
# Errors: kimi_server.ServerError ``unavailable`` while not ready (``readiness``), when the
#   policy cannot be built, or when the finished policy grants more than the gate and the
#   listener (``macos_net.verify_profile``).
def jail_argv(argv: list[str], *, ro, home: Path, workdir: Path, sockets=(),
              listener: tuple[int, int] | None = None, network: bool = True) -> list[str]:
    from harness.runtime import macos_net, macos_seatbelt
    from harness.subscription.kimi_server import ServerError

    del home, workdir
    ok, why = readiness()
    if not ok:
        raise ServerError("unavailable", why)
    the_gate = gate() if network and not _local_only() else None
    kwargs: dict = {"readable": [Path(p) for p in ro], "sockets": [Path(s) for s in sockets]}
    if the_gate is not None:
        kwargs.update(macos_net.seatbelt_args(the_gate))
    if listener is not None:
        kwargs["inherited_listener"] = (int(listener[0]), int(listener[1]))
    carry = [*CARRY, *(LOCAL_CARRY if _local_only() else ())]
    if _local_only():
        from harness.subscription.kimi_server import STANDIN_PREFIX

        carry += [k for k in os.environ if k.startswith(STANDIN_PREFIX)]
    try:
        full = macos_seatbelt.command(list(map(str, argv)), [kimi_code_home()],
                                      parent=os.getpid(), carry=carry, **kwargs)
    except ValueError as exc:
        raise ServerError("unavailable", "Haskap could not build the Kimi Code CLI's Mac "
                                         f"sandbox: {exc}") from exc
    # The policy that will run is the one checked.
    policy = full[full.index("--") - 1]
    problems = macos_net.verify_profile(policy, the_gate,
                                        listener_port=listener[1] if listener else 0)
    if problems:
        raise ServerError("unavailable", "The Kimi Code CLI's Mac sandbox would grant more than "
                                         "Kimi's hosts, so it is not started: "
                                         + "; ".join(problems))
    return full
