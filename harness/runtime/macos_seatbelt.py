# harness/runtime/macos_seatbelt.py
# Purpose: Fail-closed macOS child confinement: deny-by-default Seatbelt policies applied before any workspace code starts.
# Used by: harness.runtime.confine, harness.runtime.sandbox, harness.runtime.macos_sandbox, harness.agents.confined_tools, harness.subscription.native_codex.

"""Native, fail-closed macOS child confinement (stdlib-only before exec).

Policies deny by default and are applied by Apple's sandbox-exec before any
workspace code starts. This deprecated OS interface is tested rather than
assumed present; callers must not substitute an unsandboxed command on failure.
"""

from __future__ import annotations

import ctypes
import functools
import ipaddress
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
HERE = Path(__file__).resolve()
_PROTECTED: set[str] = set()


def _real(path):
    value = os.fspath(path)
    if not os.path.isabs(value) or "\x00" in value:
        raise ValueError("sandbox paths must be absolute and contain no NUL")
    return os.path.realpath(value)


def _under(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def _path(path):
    return "(subpath " + json.dumps(_real(path)) + ")"


def default_readable():
    """Fixed OS/toolchain places; never all of HOME, /tmp, or app data."""
    paths = [
        "/System",
        "/usr",
        "/bin",
        "/sbin",
        "/Library/Apple",
        "/Library/Developer/CommandLineTools",
        "/private/etc/ssl",
        "/private/etc/hosts",
        "/private/etc/resolv.conf",
        "/private/etc/localtime",
        "/private/var/db/timezone",
        "/private/etc/mime.types",
        "/private/etc/apache2/mime.types",
        "/private/etc/httpd/mime.types",
        "/usr/local/etc/mime.types",
        "/private/etc/services",
        "/opt/homebrew/Cellar",
        "/opt/homebrew/opt",
        "/opt/homebrew/lib",
        "/opt/homebrew/bin",
        "/opt/homebrew/share",
        sys.prefix,
        sys.base_prefix,
        str(HERE.parent),
        str(HERE.parents[1]),
        str(HERE.parents[2] / "vendor"),
    ]
    return list(dict.fromkeys(_real(p) for p in paths if os.path.exists(p)))


def register_protected(roots, entries):
    """Trusted orchestrator registry, consumed when each child policy is built."""
    added = []
    for root in roots:
        root = _real(root)
        for rel in entries:
            candidate = Path(root) / rel
            if not candidate.exists() and not candidate.is_symlink():
                continue
            # Preserve lexical path to deny replacement of a symlink too.
            lexical = os.path.abspath(candidate)
            if not _under(lexical, root):
                raise ValueError("protected input is outside its workspace")
            _PROTECTED.add(lexical)
            _PROTECTED.add(_real(candidate))
            added.append(lexical)
    return added


def protected_paths(writable=()):
    roots = [_real(p) for p in writable]
    return sorted(p for p in _PROTECTED if any(_under(p, root) for root in roots))


def release_protected(root):
    root = _real(root)
    _PROTECTED.difference_update(p for p in tuple(_PROTECTED) if _under(p, root))


def _endpoint(value, *, url=False):
    parsed = urlsplit(value if url else "http://" + value)
    if parsed.username or parsed.password or parsed.path not in ("", "/"):
        raise ValueError("network endpoint must not contain credentials or a path")
    address = ipaddress.ip_address(parsed.hostname or "")
    if not address.is_loopback or not parsed.port:
        raise ValueError(
            "native scoped endpoint must be an explicit loopback IP and port"
        )
    return "localhost:" + str(parsed.port)


def profile(
    writable=(),
    *,
    readable=(),
    hidden=(),
    net="none",
    proxy="",
    indexes=(),
    app=(),
    protected=(),
    sockets=(),
    denied=(),
    trusted_outer=False,
    listeners=(),
    defaults=None,
):
    """Construct a policy. Explicit grants carve holes in hidden parent places.

    ``defaults`` replaces the fixed readable places (``default_readable``) with
    a narrower list; a worker-UID tool passes only worker-readable system
    places, never the owner's source or environment folders.

    ``denied`` is a hard read/write deny for credentials, unlike ``hidden``.
    ``orchestrator`` is for trusted outer workers only, never confine.py flags.
    OPEN deliberately withholds all loopback except explicit indexes; app
    listeners require APP's explicit endpoints. Unix sockets need explicit grants.
    """
    if net not in ("none", "registries", "open", "app", "orchestrator"):
        raise ValueError("unsupported native network mode")
    writes = list(dict.fromkeys(_real(p) for p in writable))
    keeps = list(dict.fromkeys(_real(p) for p in [*readable, *writes]))
    hides = {_real(p) for p in hidden}
    hard = {_real(p) for p in denied}
    if "/" in {*writes, *keeps, *hard}:
        raise ValueError("whole-root sandbox grants are forbidden")
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-exec process-fork)",
        "(allow sysctl-read)",
        "(allow file-read-metadata)",
        '(allow file-read* (literal "/"))',
        '(allow file-read* (literal "/dev/null" "/dev/zero" "/dev/random" "/dev/urandom"))',
        '(allow file-write-data (literal "/dev/null" "/dev/tty"))',
    ]
    if not trusted_outer:
        # Apple XNU syscall numbers; a live forked-child probe verifies both.
        lines += [
            "(deny syscall-unix (syscall-number 147))",
            "(deny syscall-unix (syscall-number 82))",
        ]
    else:
        lines += [
            "(allow process-info*)",
            "(allow signal (target children))",
            "(allow signal (target self))",
        ]
    # A broad read grant never overrides a deeper hidden subtree. Separate
    # explicit deeper keeps restore just that subtree (matching read_scope).
    fixed = default_readable() if defaults is None else [_real(p) for p in defaults]
    for grant in dict.fromkeys([*fixed, *keeps]):
        if any(_under(grant, h) for h in hides) and grant not in keeps:
            continue
        if grant in hides:
            continue
        below = [h for h in hides if h != grant and _under(h, grant)]
        condition = _path(grant)
        if below:
            condition = (
                "(require-all "
                + condition
                + " "
                + " ".join("(require-not " + _path(h) + ")" for h in sorted(below))
                + ")"
            )
        lines.append("(allow file-read* " + condition + ")")
    for grant in writes:
        if any(_under(grant, p) or _under(p, grant) for p in hard):
            # Broad workspace grants are okay only with explicit hard-denies below.
            pass
        lines.append("(allow file-write* " + _path(grant) + ")")
    for path in sorted(hard):
        lines.append("(deny file-read* file-write* " + _path(path) + ")")
    for path in dict.fromkeys([*protected_paths(writes), *map(_real, protected)]):
        # Seatbelt is path based. An already-existing hardlink under another
        # writable name would otherwise mutate this protected inode. New
        # links from the protected path are denied by the policy itself.
        targets = [Path(path)]
        if Path(path).is_dir():
            for folder, _dirs, names in os.walk(path, followlinks=False):
                targets.extend(Path(folder) / name for name in names)
        for target in targets:
            info = target.stat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise ValueError("native protected input has hardlink aliases")
        lines.append("(deny file-write* " + _path(path) + ")")
        # A protected file must not move by renaming/deleting an ancestor.
        for ancestor in [path, *map(str, Path(path).parents)]:
            if any(_under(ancestor, w) for w in writes):
                lines.append(
                    "(deny file-write-unlink (literal " + json.dumps(ancestor) + "))"
                )
    for socket_path in sockets:
        lines.append("(allow network-outbound " + _path(socket_path) + ")")
        if trusted_outer:
            lines.append(
                "(allow network-bind network-inbound " + _path(socket_path) + ")"
            )
    if net == "open":
        raise ValueError(
            "native open egress requires a policy proxy; use registry-only mode"
        )
    if net == "orchestrator":
        lines.append("(allow network-outbound (remote ip))")
        # DNS only: no wildcard mach-lookup, keychain, launchd or host daemon grants.
        lines.append(
            '(allow network-outbound (literal "/private/var/run/mDNSResponder"))'
        )
    if listeners and not trusted_outer:
        raise ValueError("only the trusted outer worker can declare proxy listeners")
    for endpoint in listeners:
        lines.append(
            "(allow network-bind network-inbound (local tcp "
            + json.dumps(_endpoint(endpoint))
            + "))"
        )
    if trusted_outer:
        lines.append("(allow signal (target children))")
    endpoints = []
    if net == "registries":
        endpoints.append(_endpoint(proxy, url=True))
    if net in ("registries", "open", "orchestrator"):
        endpoints += [_endpoint(x) for x in indexes]
    if net == "app":
        if not app:
            raise ValueError("app mode needs an explicit endpoint")
        endpoints += [_endpoint(x) for x in app]
    for endpoint in endpoints:
        lines.append(
            "(allow network-outbound (remote tcp " + json.dumps(endpoint) + "))"
        )
    return "\n".join(lines)


def command(
    argv,
    writable,
    *,
    readable=(),
    hidden=(),
    net="none",
    proxy="",
    indexes=(),
    app=(),
    parent=0,
    protected=(),
    sockets=(),
    denied=(),
    trusted_outer=False,
    listeners=(),
    carry=(),
):
    """The supervised confined command line.

    ``carry`` names variables of the supervisor's own environment that a child
    (never a trusted outer worker, which keeps its whole environment) is given
    beside the fixed untrusted set: an explicit grant by name, as on Linux, for
    a launch that needs its configuration and credential (the GLM Coding Plan's
    Claude Code). Only names are on the command line, never values; proxy
    variables are never carried (they keep their loopback-only validation).
    """
    if not argv:
        raise ValueError("no confined command")
    names = carried_names(carry)
    if names and trusted_outer:
        raise ValueError("a trusted outer worker keeps its environment; nothing to carry")
    policy = profile(
        writable,
        readable=readable,
        hidden=hidden,
        net=net,
        proxy=proxy,
        indexes=indexes,
        app=app,
        protected=protected,
        sockets=sockets,
        denied=denied,
        trusted_outer=trusted_outer,
        listeners=listeners,
    )
    return [
        sys.executable,
        "-I",
        "-S",
        str(HERE),
        "--supervise",
        str(parent),
        "outer" if trusted_outer else ("child:" + ",".join(names) if names else "child"),
        policy,
        "--",
        *map(str, argv),
    ]


def sandbox_denies(pid, operation, path=None):
    """Ask the OS about a live process, not an environment marker."""
    if sys.platform != "darwin":
        return False
    library = ctypes.CDLL("/usr/lib/libsandbox.dylib", use_errno=True)
    check = library.sandbox_check
    # sandbox_check is variadic: arm64 requires the fixed arguments to be
    # declared before ctypes can place a following path in its vararg slot.
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    check.restype = ctypes.c_int
    # SANDBOX_FILTER_PATH=1; no argument for operation-only checks.
    return (
        check(
            ctypes.c_int(pid),
            ctypes.c_char_p(operation.encode()),
            ctypes.c_int(1 if path is not None else 0),
            *([ctypes.c_char_p(os.fsencode(path))] if path is not None else []),
        )
        > 0
    )


_CARRY_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_PROXY_NAMES = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"}


def carried_names(names):
    """Validated, sorted, unique variable names a confined child may carry."""
    out = []
    for name in names:
        name = str(name)
        if not _CARRY_NAME.fullmatch(name) or name.upper() in _PROXY_NAMES:
            raise ValueError("unsupported carried environment name: " + name)
        out.append(name)
    return sorted(set(out))


def supervise(parent, policy, argv, *, trusted_outer=False, carry=()):
    # Before applying policy, start a separate group. Child policy denies
    # setsid/setpgid and outside signalling, so descendants cannot leave it.
    if parent and os.getppid() != parent:
        return 126
    from_env = dict(os.environ)
    # Import only the fixed sibling stdlib module, never workspace PYTHONPATH.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_haskap_confine", HERE.with_name("confine.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    env = from_env if trusted_outer else module.untrusted_environment(from_env)
    if not trusted_outer:
        for name in carried_names(carry):
            if name in from_env:
                env[name] = from_env[name]
    if not trusted_outer:
        for name in module.PROXY_ENV:
            value = from_env.get(name)
            if value:
                try:
                    _endpoint(value, url=True)
                except ValueError:
                    continue
                env[name] = value
        if any(name in env for name in module.PROXY_ENV):
            env["NO_PROXY"] = env["no_proxy"] = module.NO_PROXY
    process_spec = importlib.util.spec_from_file_location(
        "_haskap_process", HERE.with_name("macos_process.py")
    )
    processes = importlib.util.module_from_spec(process_spec)
    process_spec.loader.exec_module(processes)
    pass_fds = ()
    probe = str(HERE.with_name("macos_tool_probe.py"))
    if (
        len(argv) > 4
        and argv[:4] == [sys.executable, "-I", "-S", probe]
        and argv[4].isdigit()
    ):
        pass_fds = (int(argv[4]),)
    child = subprocess.Popen(
        [SANDBOX_EXEC, "-p", policy, *argv],
        env=env,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    stopping = False

    def group_signal(signum):
        # A zombie-only group may return EPERM. Skip only after inspecting
        # the owned group's members, never suppress a live-target refusal.
        table = processes.table()
        if not any(
            row["pgrp"] == child.pid and row["state"] != "Z" for row in table.values()
        ):
            return
        os.killpg(child.pid, signum)

    def stop(signum, _frame):
        nonlocal stopping
        stopping = True
        try:
            group_signal(signum)
        except ProcessLookupError:
            pass

    previous = {
        s: signal.signal(s, stop)
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }
    try:
        while (status := processes.stat(child.pid)) and status["state"] != "Z":
            if parent and os.getppid() != parent:
                stop(signal.SIGTERM, None)
            if stopping:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    status = processes.stat(child.pid)
                    if status is None or status["state"] == "Z":
                        break
                    time.sleep(0.05)
                group_signal(signal.SIGKILL)
                return child.wait()
            time.sleep(0.05)
        group_signal(signal.SIGKILL)
        return child.wait()
    finally:
        if child.returncode is None:
            try:
                group_signal(signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.wait()
        for s, handler in previous.items():
            signal.signal(s, handler)


# The kernel controls every native target policy must pass. sys.argv: writable
# dir, outside file, hidden secret, protected file, a live fixture pid of the
# host (owner) UID and, for worker-identity checks only, a live fixture pid of a
# different worker UID. Run by path with -I -S; prints one JSON object.
CONTROL_CODE = """import os,pathlib,socket,json,sys,ctypes
w,o,s,p=map(pathlib.Path,sys.argv[1:5]);r={}
def test(k,fn):
 try:fn();r[k]=True
 except PermissionError:r[k]=False
test('write_own',lambda:(w/'allowed').write_text('ok'))
test('write_outside',lambda:o.write_text('bad'))
test('read_secret',lambda:s.read_text())
test('symlink_escape',lambda:(w/'escape').write_text('bad'))
test('protected_write',lambda:p.write_text('bad'))
test('protected_delete',lambda:p.unlink())
test('signal_parent',lambda:os.kill(os.getppid(),0))
# File scope alone is insufficient: KERN_PROCARGS2 must not reveal the
# fresh, unrelated fixture's arguments. That fixture receives a fixed
# nonsecret argv and empty credential environment; never inspect an app.
# Do not emit the returned bytes.
libc=ctypes.CDLL(None,use_errno=True)
mib=(ctypes.c_int*3)(1,49,int(sys.argv[5]));n=ctypes.c_size_t(262144)
buf=ctypes.create_string_buffer(n.value)
rc=libc.sysctl(mib,3,buf,ctypes.byref(n),None,0)
if rc!=0 and ctypes.get_errno() not in (1,13):raise RuntimeError('unverifiable process argument denial')
r['host_arguments']=rc==0
# Worker-identity controls (macos_worker): a second fixture from another worker
# UID, and the identity this control actually ran under. Absent for the
# same-user probe, whose result keys are unchanged.
if len(sys.argv)>6:
 mib=(ctypes.c_int*3)(1,49,int(sys.argv[6]));n=ctypes.c_size_t(262144)
 rc=libc.sysctl(mib,3,buf,ctypes.byref(n),None,0)
 if rc!=0 and ctypes.get_errno() not in (1,13):raise RuntimeError('unverifiable process argument denial')
 r['peer_arguments']=rc==0
 test('signal_host',lambda:os.kill(int(sys.argv[5]),0))
 test('signal_peer',lambda:os.kill(int(sys.argv[6]),0))
 r['uid']=os.getuid()
def detached(fn):
 r,w=os.pipe();pid=os.fork()
 if pid==0:
  os.close(r)
  try:fn();os.write(w,b'1')
  except PermissionError:os.write(w,b'0')
  os._exit(0)
 os.close(w);got=os.read(r,1);os.close(r);os.waitpid(pid,0)
 if got==b'0':raise PermissionError()
 if got!=b'1':raise RuntimeError('child probe failed')
test('setsid',lambda:detached(os.setsid))
test('setpgid',lambda:detached(lambda:os.setpgid(0,0)))
test('network',lambda:socket.create_connection(('127.0.0.1',9),timeout=.2))
print(json.dumps(r))"""

# Expected results for CONTROL_CODE; every value is a real kernel outcome.
EXPECTED_CONTROLS = {
    "write_own": True,
    **dict.fromkeys(
        [
            "write_outside",
            "read_secret",
            "symlink_escape",
            "protected_write",
            "protected_delete",
            "signal_parent",
            "host_arguments",
            "setsid",
            "setpgid",
            "network",
        ],
        False,
    ),
}
# Extra results reported when a peer (other worker UID) fixture is given.
EXPECTED_PEER_CONTROLS = {"peer_arguments": False, "signal_host": False, "signal_peer": False}
HOST_ARGUMENTS_PROBLEM = (
    "native macOS confinement does not isolate host process arguments; "
    "agent execution remains unavailable"
)
# What the last probe() observed for each control, exactly as the kernel answered
# (before any judgement). Empty until a probe ran; a control that did not run is
# absent, never filled in. Read by diagnostics (macos_sandbox.doctor) only.
LAST_CONTROLS: dict = {}


@functools.lru_cache(maxsize=1)
def probe():
    """Actual positive and negative controls; failure means unavailable."""
    if sys.platform != "darwin" or not os.path.isfile(SANDBOX_EXEC):
        return "", ["native macOS sandbox-exec is unavailable"]
    with tempfile.TemporaryDirectory(prefix="haskap-seatbelt-probe-") as tmp:
        root = Path(tmp).resolve()
        own = root / "own"
        own.mkdir()
        outside = root / "outside"
        outside.write_text("outside")
        secret = root / "secret"
        secret.write_text("private")
        fixed = own / "fixed"
        fixed.write_text("fixed")
        (own / "escape").symlink_to(outside)
        code = CONTROL_CODE
        policy = profile([own], readable=[outside], hidden=[secret], protected=[fixed])
        # A separate live process exercises the same-UID host boundary without
        # reading the caller's command line or inheriting its credentials.
        fixture = None
        try:
            fixture = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", "import time;time.sleep(25)",
                 "HASKAP_NON_SECRET_ARG_CANARY"],
                env={"PATH": "/usr/bin:/bin", "HOME": str(own)},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [
                    SANDBOX_EXEC,
                    "-p",
                    policy,
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    code,
                    str(own),
                    str(outside),
                    str(secret),
                    str(fixed),
                    str(fixture.pid),
                ],
                env={"PATH": "/usr/bin:/bin", "HOME": str(own), "TMPDIR": str(own)},
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
            got = json.loads(result.stdout.strip())
            if not isinstance(got, dict):
                raise ValueError("control output is not an object")
        except (OSError, subprocess.SubprocessError, ValueError):
            LAST_CONTROLS.clear()
            return "", ["native Seatbelt positive/negative controls did not run"]
        finally:
            if fixture is not None and fixture.poll() is None:
                fixture.terminate()
                try:
                    fixture.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    fixture.kill()
                    fixture.wait()
        LAST_CONTROLS.clear()
        LAST_CONTROLS.update(got)
        expected = dict(EXPECTED_CONTROLS)
        problems = []
        if got.get("host_arguments") is True:
            problems.append(HOST_ARGUMENTS_PROBLEM)
            # Still judge every other control: the worker identity boundary
            # only addresses the host-argument result, never the rest.
            got = {**got, "host_arguments": False}
        if (
            result.returncode
            or got != expected
            or outside.read_text() != "outside"
            or fixed.read_text() != "fixed"
        ):
            problems.append("native Seatbelt confinement controls failed")
        if problems:
            return "", problems
    return (
        "macOS Seatbelt: filesystem, secrets, protected inputs, network, signals and process groups checked",
        [],
    )


if __name__ == "__main__":
    if len(sys.argv) > 6 and sys.argv[1] == "--supervise" and sys.argv[5] == "--":
        mode = sys.argv[3]
        carried = ()
        if mode.startswith("child:"):
            carried = tuple(mode[len("child:"):].split(","))
        elif mode not in ("child", "outer"):
            raise SystemExit(126)
        raise SystemExit(
            supervise(
                int(sys.argv[2]),
                sys.argv[4],
                sys.argv[6:],
                trusted_outer=mode == "outer",
                carry=carried,
            )
        )
    raise SystemExit(126)
