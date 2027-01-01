# harness/subscription/claude_code.py
# Purpose: Runs the pinned, unmodified Claude Code in a bubblewrap sandbox of its own, for the Claude subscription and the GLM Coding Plan.
# Used by: adapters.claude_code_adapter.runner, harness.entries.broker,
#   harness.entries.signin_hold, harness.haskap_agents.gateway, harness.install,
#   harness.providers.accounts and 11 other modules.
# Anthropic permits running Claude Code in another product on conditions
# (code.claude.com/docs/en/legal-and-compliance): the binary installed and run as
# published, no built-in authentication method removed or restricted, each person
# signing in with their own subscription or key, and sign-in completing through
# Anthropic's own flow; docs/models/providers-policy.md maps each condition to what Haskap
# does. Here: the pinned npm build (``config/toolchains.yaml``) is run as it is, its
# binary's sha256 checked before each start (``binary_refusal``), with only flags and
# environment variables Claude Code documents. Claude Code signs in, renews and signs
# out itself and keeps its credential in Haskap's own directory for it (``signin_dir``, 0700,
# apart from any configuration folder: harness.subscription.signin_home, hidden from run
# sandboxes but a plan run's own Claude Code). Haskap reads one part of it in one case: the access
# token (never the refresh token), which Haskap's model proxy sends with the pinned Claude Code's
# own requests when that Claude Code runs as a catalog entry on a machine
# (harness.subscription.claude_relay); it never leaves this computer, and is renewed by Claude
# Code itself. ``jail_argv`` gives it a sandbox of its own: an empty home, host system files
# read-only, its binary read-only, read-write only its own directory and its session's tool
# sockets, and a network namespace whose one way out is a forwarder (``claude_forward.py``) to
# an allow-list gate: Anthropic's hosts for the Claude subscription, the plan's for the GLM
# Coding Plan, or the stand-in of a local-only instance. No credential variable reaches it (``env``; an
# ``ANTHROPIC_API_KEY`` it could see would be used instead of the subscription), and
# updates, telemetry, claude.ai connectors, auto memory and built-in agent types are
# off through documented variables (``QUIET``).

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.paths import claude_code_home, glm_coding_home, local_only
from harness.platform import native
from harness.runtime import anchored, file_lock, toolchains
from harness.runtime.run_env import subprocess_env
from harness.subscription import signin_home

_RULES = native.part("claude_code")

PROVIDER = "claude-code"
# Claude Code's variable for the folder of its stored sign-in, where that is not its
# configuration folder.
STORED_ENV = "CLAUDE_SECURESTORAGE_CONFIG_DIR"
# The stand-in recorder of a local-only instance: its proxy's Unix socket
# and its certificate authority (tests/support/claude_standin.py).
STANDIN_ENV = "HASKAP_CLAUDE_STANDIN"
STANDIN_CA_ENV = "HASKAP_CLAUDE_STANDIN_CA"
# Inside the sandbox's own network namespace, where the forwarder listens.
STANDIN_PORT = 3128
FORWARD = Path(__file__).resolve().with_name("claude_forward.py")
# Claude Code's documented switches for what Haskap does not use. Set on
# every start, whatever the environment says.
QUIET = {
    "DISABLE_AUTOUPDATER": "1",
    # And no update by any path (`claude update`, `claude install`): "Use
    # this when you distribute Claude Code through your own channels and need
    # users to stay on the version you provide" (code.claude.com/docs/en/setup,
    # read 2026-10-13). The version is the pin's; an update could only land in
    # the sandbox's own emptied home anyway, never on the read-only binary.
    "DISABLE_UPDATES": "1",
    # Auto-updates, telemetry, error reporting and feature-flag fetching.
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    # MCP servers from the person's claude.ai account would be tools Haskap
    # does not serve.
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    # Memory carried between sessions would be context Haskap did not give.
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    # None of Claude Code's own sub-agents.
    "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
}


# Claude Code is not installed, would not start, or may not run here.
class Unavailable(RuntimeError):
    pass


# One use of the pinned Claude Code: whose account it serves, where its configuration
# and sessions live, and how it reaches its service. ``CLAUDE`` (the Claude
# subscription: its own sign-in, calls Anthropic directly) and ``GLM_CODING`` (the GLM
# Coding Plan as Z.ai documents it for Claude Code, docs.z.ai/devpack/tool/claude:
# ``ANTHROPIC_BASE_URL`` at Z.ai's Anthropic-compatible coding endpoint, the key as
# ``ANTHROPIC_AUTH_TOKEN`` in the process environment only; its own configuration
# directory with no sign-in; a confined network whose only way out is the allow-list
# for ``allowed_hosts``, ``zai_gate``). The profiles share the binary and nothing else.
@dataclass(frozen=True)
class Profile:
    route: str
    home_fn: object = field(default=claude_code_home, compare=False)
    # Fixed environment, non-secret: the endpoint, never the key.
    endpoint: str = ""
    allowed_hosts: tuple[str, ...] = ()
    confined_network: bool = False

    # The profile's own directory.
    def home(self) -> Path:
        return self.home_fn()


CLAUDE = Profile(route="claude-code")
GLM_CODING = Profile(route="glm-coding", home_fn=glm_coding_home,
                     endpoint="https://api.z.ai/api/anthropic", allowed_hosts=("api.z.ai",),
                     confined_network=True)


# The GLM Coding Plan's profile for the region its key was saved with: that region's
# coding endpoint (from the ``glm-coding`` adapter) and an allow-list of that host
# alone, so the key is never sent to another region's endpoint.
# Errors: Unavailable when the region has no endpoint.
def glm_coding_profile(region: str = "") -> Profile:
    from urllib.parse import urlsplit

    from harness import providers

    a = providers.adapter("glm-coding")
    endpoint = a.endpoint(region) if a is not None else ""
    if not endpoint:
        raise Unavailable(f"no GLM Coding Plan endpoint for the region {region!r}")
    if endpoint == GLM_CODING.endpoint:
        return GLM_CODING
    return Profile(route="glm-coding", home_fn=glm_coding_home, endpoint=endpoint,
                   allowed_hosts=(urlsplit(endpoint).hostname or "",), confined_network=True)


# The installed pinned Claude Code (``toolchains.claude_code``), or None.
def installed() -> dict | None:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return native_claude.installed()
    return toolchains.claude_code()


# The version pinned in ``config/toolchains.yaml``, or "".
def pinned_version() -> str:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return native_claude.SUPPORTED_VERSION
    return str((toolchains.declared().get("claude_code") or {}).get("version") or "")


# Why the binary about to be started is not the published one, or "": its sha256
# against the pinned ``binary_sha256`` (checked against Anthropic's signed manifest
# when pinned). "" too when nothing is pinned or the file is missing. Hashed again only
# when the file changes (``toolchains.file_sha256``).
def binary_refusal(found: dict) -> str:
    if found.get("native_macos"):
        from harness.subscription import native_claude
        return native_claude.binary_refusal(found)
    expected = str((toolchains.declared().get("claude_code") or {}).get("binary_sha256") or "")
    binary = Path(found["binary"])
    if not expected or not binary.is_file():
        return ""
    got = toolchains.file_sha256(binary)
    if got == expected:
        return ""
    return (f"the installed Claude Code ({binary}) is not the published build (sha256 {got}, "
            f"pinned {expected}); not starting it: run ./setup.sh install claude-code")


# The profile's own directory.
def home(profile: Profile = CLAUDE) -> Path:
    return profile.home()


# Claude Code's configuration directory in Haskap's own sessions, with those sessions. On the
# Claude subscription no catalog entry is ever given it (harness.subscription.signin_home).
def config_dir(profile: Profile = CLAUDE) -> Path:
    from harness.subscription import native_claude
    if profile.route != PROVIDER:
        return home(profile) / "config"
    if native_claude.enabled():
        return Path.home() / ".claude"
    signin_home.arranged(home(profile))
    return home(profile) / signin_home.OWN


# Where the Claude subscription's sign-in is stored, and nothing else: what a catalog entry's
# Claude Code on the plan is given to write in, beside a configuration folder of its own.
def signin_dir() -> Path:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return config_dir()
    signin_home.arranged(home())
    return home() / signin_home.STORED


# The configuration directory of the sign-in a person makes in their own terminal, made: that
# sign-in alone writes there, so the program, in no sandbox there, finds nothing planted.
def terminal_dir() -> Path:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return config_dir()
    file_lock.mkdir_private(home(), parents=True, exist_ok=True)
    signin_home.arranged(home())
    for name in (signin_home.EARLIER, signin_home.TERMINAL):
        file_lock.mkdir_private(home() / name, exist_ok=True)
    return home() / signin_home.TERMINAL


# The directory a session runs in when it has no placeholder: kept empty, so Claude
# Code finds no project file, setting or instruction there.
def work_dir(profile: Profile = CLAUDE) -> Path:
    return home(profile) / "work"


# ``workspace`` (the repository or worktree the role's tools work in) as the
# directory a session runs in, or None where it cannot be one. Claude Code tells the
# model its working directory in every request; run in its own ``work`` directory it
# named that one, and models read it first and were refused by the path guard. So the
# session runs in an empty ``tmpfs`` at the workspace's path inside the sandbox: the
# model is told the repository's path, and nothing of the repository is in the
# sandbox, so no ``CLAUDE.md``, rules or settings there are read (Claude Code reads
# those from its working directory and above, code.claude.com/docs/en/memory).
# Returns: None for a path that is not absolute, has a control character, is the
#   root, or lies in a host system directory, the profile's home or the installation, and
#   on a Mac or Windows (``shown_folder.place``): the instructions name it there.
def placeholder_dir(workspace, profile: Profile = CLAUDE) -> Path | None:
    from harness.subscription import shown_folder

    found = installed() or {}
    return shown_folder.place(workspace, [home(profile),
                                          *([found["home"]] if found.get("home") else [])])


# The profile's directory for a turn's input files.
def inputs_dir(profile: Profile = CLAUDE) -> Path:
    return home(profile) / "inputs"


# ``HOME`` inside the sandbox: a directory of its own, emptied at each start.
def jail_home(profile: Profile = CLAUDE) -> Path:
    return home(profile) / "home"


# Creates the profile's directories (mode 0700) and empties its ``work`` and sandbox
# ``HOME`` directories.
def prepare(profile: Profile = CLAUDE) -> None:
    from harness.subscription import native_claude
    home(profile).mkdir(parents=True, exist_ok=True)
    places = (home(profile), work_dir(profile), inputs_dir(profile), jail_home(profile))
    if not native_claude.enabled():
        places += (config_dir(profile),)
        if renews(profile):
            places += (signin_dir(),)
    for d in places:
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for d in (work_dir(profile), jail_home(profile)):
        for child in d.iterdir():
            if child.is_dir() and not child.is_symlink():
                file_lock.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)


# The stand-in a local-only instance runs Claude Code against ({"socket", "ca"} from
# ``STANDIN_ENV`` and ``STANDIN_CA_ENV``), or None; always None in an instance that is
# not local-only.
def standin() -> dict | None:
    if not local_only():
        return None
    sock, ca = os.environ.get(STANDIN_ENV, ""), os.environ.get(STANDIN_CA_ENV, "")
    if sock and ca and Path(sock).exists() and Path(ca).is_file():
        return {"socket": Path(sock), "ca": Path(ca)}
    return None


# Raises Unavailable in a local-only instance with no stand-in set.
def refuse_outside_standins() -> None:
    if local_only() and standin() is None:
        raise Unavailable("This instance only reaches local stand-ins, and no Claude stand-in "
                          f"is set ({STANDIN_ENV}, {STANDIN_CA_ENV}).")


# A minimal environment for Claude Code: PATH, its sandbox ``HOME`` and
# ``CLAUDE_CONFIG_DIR``, ``QUIET``, the profile's endpoint, and the proxy and
# certificate variables for a confined network or stand-in (``net``). Passed through
# ``subprocess_env``, which strips every credential name, so a profile that carries
# a key (the GLM Coding Plan) adds it later through a grant, nowhere else.
def env(profile: Profile = CLAUDE, net: dict | None = None, **extra: str) -> dict[str, str]:
    from harness.subscription import native_claude
    if native_claude.enabled() and profile.route == "claude-code":
        return native_claude.environment(**extra)
    out = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(jail_home(profile)),
           "CLAUDE_CONFIG_DIR": str(config_dir(profile)), "LANG": os.environ.get("LANG", "C.UTF-8"),
           "TERM": "dumb", "NO_COLOR": "1", **QUIET}
    if renews(profile):
        out[STORED_ENV] = str(signin_dir())
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(name):
            out[name] = os.environ[name]
    if profile.endpoint:
        out["ANTHROPIC_BASE_URL"] = profile.endpoint
    s = _way_out(profile, net)
    if s is not None:
        proxy = f"http://127.0.0.1:{STANDIN_PORT}"
        out.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy)
        if s.get("ca"):
            out["NODE_EXTRA_CA_CERTS"] = str(s["ca"])
    return subprocess_env({**out, **extra}, harness_tools=False)


# Returns: The way out of Claude Code's sandbox ({"socket", "ca"}): ``net`` when given (a
#   confined profile's allow-list gate); for the Claude subscription the stand-in of a
#   local-only instance, else the allow-list gate to Anthropic (``_anthropic_gate``). None
#   for a confined profile without ``net``, a local-only instance without a stand-in, and on a
#   Mac, whose own form it is not (native_claude).
def _way_out(profile: Profile, net: dict | None) -> dict | None:
    if net is not None:
        return net
    if profile.confined_network:
        return None
    s = standin()
    if s is not None or sys.platform == "darwin" or local_only():
        return s
    return {"socket": _anthropic_gate().path, "ca": None}


# This process's gate to Anthropic (``_anthropic_gate``), once made, and its lock.
_GATE: list = []
_GATE_LOCK = threading.Lock()


# Returns: This process's allow-list gate to the Claude subscription's hosts (the hosts a
#   catalog entry's gate admits for it, harness.entries.support.NATIVE_HOSTS: Anthropic's API
#   and the sign-in's renewal, on 443), made at its first use and closed when the process
#   ends; one for every Claude Code started, turns and sign-in alike. Claude Code's TLS
#   session passes through it untouched (zai_gate). So one that was made to send elsewhere
#   what it holds, or to ask this computer's own services, reaches neither.
# Errors: OSError when its socket cannot be made.
def _anthropic_gate():
    with _GATE_LOCK:
        if not _GATE:
            import atexit

            from harness.entries.support import NATIVE_HOSTS
            from harness.subscription import zai_gate

            gate = zai_gate.Gate(NATIVE_HOSTS["claude_sub"])
            atexit.register(gate.close)
            _GATE.append(gate)
        return _GATE[0]


# The system ``python3`` that runs Haskap's standalone helpers in the sandbox (the
# bridge, the forwarder).
# Errors: Unavailable when there is none.
def system_python() -> str:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return str(Path(sys.executable).resolve())
    if sys.platform == "win32":
        # Haskap's own interpreter: the Windows jail grants its folder (and a virtual
        # environment's pyvenv.cfg and base interpreter) read to the container.
        return sys.executable
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise Unavailable("no system python3 for Haskap's MCP bridge (/usr/bin/python3)")


# ``argv`` (Claude Code's arguments) inside a bubblewrap sandbox of its own, checked by
# ``confine_check.jailed``.
# Inputs: ``sockets`` are bound into the sandbox; ``workspace`` makes the session run
#   in an empty directory at that path (``placeholder_dir``); ``net`` is the confined
#   profile's way out (the allow-list's socket or the stand-in's).
# Returns: The full command line to start.
# Errors: Unavailable when Claude Code is not installed or not the published build,
#   bwrap is missing, a local-only instance has no stand-in, a confined profile has no
#   way out, or there is no system python for the forwarder; through ``jailed``.
def jail_argv(argv: list[str], *, sockets: list[Path] = (), profile: Profile = CLAUDE,
              net: dict | None = None, workspace=None) -> list[str]:
    from harness.subscription import native_claude
    if native_claude.enabled():
        return native_claude.command(argv, profile=profile, sockets=sockets, net=net)
    found = installed()
    if found is None:
        raise Unavailable(f"Claude Code {pinned_version()} is not installed: run ./setup.sh install claude-code")
    changed = binary_refusal(found)
    if changed:
        raise Unavailable(changed)
    refuse_outside_standins()
    from harness.runtime import jail

    mounts: list[tuple[str, ...]] = []
    cwd = placeholder_dir(workspace, profile) if workspace is not None else None
    if cwd is not None:
        mounts.append(jail.tmpfs(cwd))
    mounts += [jail.ro(found["home"]), jail.rw(home(profile))]
    if renews(profile) and sys.platform.startswith("linux"):
        # (The person's sign-in in their terminal is no session's to write in: after the folder both are
        # in, which would show them again, and before the sockets, which could be in either. Nor are the
        # projects' sign-ins to tool servers, or what is put aside, which may hold such: made, as one made while a
        # session goes on would be seen in it.)
        hidden = (terminal_dir(), home() / signin_home.EARLIER,
                  *(home() / d for d in (signin_home.TOOLS_APART, signin_home.ASIDE)))
        for d in hidden:
            file_lock.mkdir_private(d, exist_ok=True)
        mounts += [jail.tmpfs(d) for d in hidden]
    mounts += [jail.rw(sock) for sock in sockets]
    s = _way_out(profile, net)
    if profile.confined_network and s is None:
        raise Unavailable(f"the {profile.route} sandbox has no allow-listed way out, so it is "
                          "not started")
    forward = None
    if s is not None:
        # Its only way out: the forwarder to the allow-list gate's (or the stand-in's)
        # socket, bound at a fixed path.
        forward = jail.Forward(socket=Path(s["socket"]), forwarder=FORWARD, port=STANDIN_PORT,
                               python=system_python(), inside="/run/haskap-standin.sock",
                               ca=Path(s["ca"]) if s.get("ca") else None)
    return jail.argv(
        jail.JailSpec(chdir=Path(cwd or work_dir(profile)), mounts=tuple(mounts),
                      forward=forward),
        [str(found["binary"]), *argv],
        missing=Unavailable("bubblewrap (bwrap) is not installed, so Claude Code cannot be "
                            "kept in a sandbox of its own; not starting it"))


# ------------------------------------------------------------------ one renewal at a time
#
# Claude Code renews an expired sign-in itself, when it next needs it (its refresh token
# rotates: a spent one is refused). Two Claude Code processes of one account that find it
# expired at the same time can both try, and the pinned version then fails the one that
# waited ("Failed to refresh OAuth token: another Claude Code process is refreshing it or
# exited mid-refresh"), Haskap's turn with it, even with no other process left: seen with two
# turns on the stand-in (tests/subscriptions/test_claude_refresh.py) and once on the Claude plan.
# So Haskap lets one process of an account at a time be where it may renew: from its start
# until it has been answered with the sign-in it holds (``SignInHold``). A process that waited
# starts after that one stored the renewed sign-in, and reads it at its start, as Claude Code
# does: it never renews again. Nothing of the credential is read here; the lock is a file of
# its own beside it, held with ``flock`` (across processes, and across threads: each hold
# opens it), so the kernel frees it when a holder dies.

# The lock file, in the profile's own directory beside Claude Code's configuration.
SIGNIN_LOCK = "sign-in.lock"
# The longest one process holds it: past this its first answer is so late that waiting for it
# would hold every other start of the account back; the lock is then let go.
SIGNIN_HOLD_SECONDS = 120.0
# The longest a start waits for it before starting anyway (as it would without the lock).
SIGNIN_WAIT_SECONDS = 150.0
# Claude Code's own mark of a renewal under way: a folder beside its stored sign-in, with an
# owner record beside it naming the renewing process (its pid and its pid namespace,
# "pidDomain"). A Claude Code that ends mid-renewal leaves it: `claude auth status`, Haskap's
# check before each turn, starts renewing an expired sign-in and exits at once (seen on the
# stand-in: tests/subscriptions/test_claude_refresh.py). Every Claude Code started in the next
# minute or so then waits on it and fails ("another Claude Code process is refreshing it or
# exited mid-refresh"): each runs in a sandbox of its own, so none can see that the owner's
# process has gone, and Retry later works. So a start, once it holds the sign-in, waits for the
# mark to go, and lets go of one whose owner has ended (``_mark_left``): the folder and its
# owner record are removed, nothing else, and the credential is never read. At most
# CLAUDE_MARK_WAIT seconds; then it starts as it would have.
CLAUDE_MARK = ".oauth_refresh.lock"
CLAUDE_MARK_OWNER = CLAUDE_MARK + ".owner"
# A mark with no owner record this long after it was made: its maker ended between the two.
CLAUDE_MARK_UNOWNED = 2.0
CLAUDE_MARK_WAIT = 15.0
# A renewal is one short request: a mark older than this is no renewal's any more.
CLAUDE_MARK_OLDEST = 120.0


# Returns: Whether Claude Code's renewal mark ``mark`` was left by a process that has ended: its
#   owner record names a pid namespace no process is in any more (or this one's, and its pid is
#   gone; on Windows this computer, and its pid is gone), or it has had no owner record for
#   CLAUDE_MARK_UNOWNED seconds; or, whatever it is and names (a run on the plan can write there),
#   it is not of the last CLAUDE_MARK_OLDEST seconds. False while it may still be someone's, or
#   when that cannot be told (no /proc).
def _mark_left(mark: Path) -> bool:
    try:
        age = time.time() - mark.lstat().st_mtime
    except OSError:
        return False
    if abs(age) > CLAUDE_MARK_OLDEST:
        return True
    try:
        # (Read without waiting: a pipe there would never answer.)
        raw = anchored.read_bytes(mark.parent, CLAUDE_MARK_OWNER, 4096)
    except OSError:
        return False
    if raw is None:
        return age > CLAUDE_MARK_UNOWNED
    try:
        rec = json.loads(raw)
        domain, pid = str(rec.get("pidDomain") or ""), int(rec.get("pid"))
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return False
    if domain.startswith("win32:"):
        return _windows_owner_left(domain, pid)
    if not domain.startswith("linux::") or not os.path.isdir("/proc"):
        return False
    ns = domain[len("linux::"):]
    try:
        mine = os.readlink("/proc/self/ns/pid")
    except OSError:
        return False
    if ns == mine:
        return not os.path.exists(f"/proc/{pid}")
    return not _RULES.namespace_alive(ns)


# Returns: Whether the owner of a renewal mark made on Windows ("win32:<computer name>", as
#   Claude Code names it there: Windows has one set of pids, every sandbox's included) has
#   ended: the mark is this computer's and process ``pid`` is gone or has exited. False for
#   another computer's mark or off Windows.
def _windows_owner_left(domain: str, pid: int) -> bool:
    import socket
    if sys.platform != "win32" or domain[len("win32:"):].lower() != socket.gethostname().lower():
        return False
    from harness.platform.windows import windows_process

    if pid not in windows_process.parents():
        return True
    st = windows_process.stat(pid)
    return st is not None and st["state"] == "Z"


# Waits (at most CLAUDE_MARK_WAIT seconds) until profile's Claude Code has no renewal under way,
# removing a mark its owner left (``_mark_left``).
def _settle_mark(profile: Profile) -> None:
    mark = signin_dir() / CLAUDE_MARK
    until = time.monotonic() + CLAUDE_MARK_WAIT
    while time.monotonic() < until and os.path.lexists(mark):
        if _mark_left(mark):
            for name in (CLAUDE_MARK_OWNER, CLAUDE_MARK):
                with contextlib.suppress(OSError):
                    signin_home.away(mark.parent, name, home(profile) / signin_home.ASIDE)
            return
        time.sleep(0.1)


# The longest a Claude Code that has given its answer is left to end the renewal it is in: past the 30 s
# it gives that request itself.
RENEWAL_WAIT = 35.0


# Waits until ``proc``, a Claude Code that is done and whose caller holds the sign-in, is in no renewal (its
#   mark is gone, or it is). One ended before Anthropic's answer to it came leaves the spent sign-in
#   stored, and the person signed out.
def renewal_ended(proc: subprocess.Popen) -> None:
    mark = signin_dir() / CLAUDE_MARK
    until = time.monotonic() + RENEWAL_WAIT
    while proc.poll() is None and os.path.lexists(mark) and time.monotonic() < until and not _mark_left(mark):
        time.sleep(0.05)


# Whether a profile's sign-in is one Claude Code renews (the Claude subscription's; a key or
# a grant token is never renewed).
def renews(profile: Profile = CLAUDE) -> bool:
    return profile.route == PROVIDER


# One process's turn at the account's sign-in: taken (waiting for any other process's) when
# made, let go by ``release`` (once, any number of calls) or when ``SIGNIN_HOLD_SECONDS`` have
# passed since it was taken (``due``). A profile whose sign-in is never renewed takes nothing.
# Once taken, what the person's sign-in in their terminal stored is taken over (signin_home).
class SignInHold:
    def __init__(self, profile: Profile = CLAUDE, *, wait: float = SIGNIN_WAIT_SECONDS,
                 hold: float = SIGNIN_HOLD_SECONDS) -> None:
        self._fh = None
        self.waited = 0.0
        self._until = 0.0
        # Why the person's new sign-in from their terminal is not the one in use yet; "" when it is.
        self.fault = ""
        if not renews(profile):
            return
        path = home(profile) / SIGNIN_LOCK
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
        except OSError:
            return
        fh = os.fdopen(fd, "r+b")
        began = time.monotonic()
        while True:
            try:
                file_lock.flock(fh.fileno(), file_lock.LOCK_EX | file_lock.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - began > wait:
                    # Held far longer than any start takes: start as without the lock.
                    fh.close()
                    self.waited = time.monotonic() - began
                    return
                time.sleep(0.05)
            except OSError:
                fh.close()
                return
        self._fh = fh
        from harness.subscription import native_claude
        if native_claude.enabled():
            _settle_mark(profile)
        else:
            signin_home.writable(home(profile))
            _settle_mark(profile)
            self.fault = signin_home.taken(home(profile), CLAUDE_MARK)
        self.waited = time.monotonic() - began
        self._until = time.monotonic() + hold

    # Whether it is still held.
    @property
    def held(self) -> bool:
        return self._fh is not None

    # Whether it is held past its longest hold (the caller then releases it).
    def due(self) -> bool:
        return self._fh is not None and time.monotonic() > self._until

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            with contextlib.suppress(OSError):
                file_lock.flock(fh.fileno(), file_lock.LOCK_UN)
            fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.release()


# What a holder of the sign-in that Haskap cannot read the output of (a Claude Code a catalog
# entry runs in its own sandbox: harness.entries.signin_hold) has done since this was made, seen
# from outside its sandbox: ``renewed`` when the stored sign-in changed (its file's size, time
# or inode: the credential itself is never read), ``answered`` when a session of the account
# begun since then has a model answer in its transcript (Claude Code's own record of each
# session, CLAUDE_CONFIG_DIR/projects/<folder>/<session>.jsonl, written as it goes; ``config``:
# that folder, the run's own). ``done`` is either: a process that waits may start then, and
# reads whatever is stored.
class SignInWatch:
    def __init__(self, config: Path | None = None) -> None:
        self._cred = signin_dir() / signin_home.CREDENTIALS
        self._projects = Path(config or config_dir()) / "projects"
        self._was = self._stat(self._cred)
        self._since = time.time()
        self._known = set(self._sessions())
        self._seen: dict[Path, int] = {}

    @staticmethod
    def _stat(path: Path) -> tuple:
        try:
            st = path.lstat()
        except OSError:
            return ()
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    # Returns: The session transcripts of folders changed since ``after`` (every one for 0).
    def _sessions(self, after: float = 0.0) -> list[Path]:
        out = []
        try:
            folders = [d for d in self._projects.iterdir() if d.is_dir() and not d.is_symlink()]
        except OSError:
            return out
        for d in folders:
            try:
                if after and d.stat().st_mtime < after:
                    continue
                out += [f for f in d.iterdir() if f.suffix == ".jsonl" and not f.is_symlink()]
            except OSError:
                continue
        return out

    def renewed(self) -> bool:
        return self._stat(self._cred) != self._was

    def answered(self) -> bool:
        for f in self._sessions(self._since - 2):
            if f in self._known:
                continue
            try:
                size = f.stat().st_size
                if self._seen.get(f) == size:
                    continue
                self._seen[f] = size
            except OSError:
                continue
            if _RULES.has_answer(f):
                return True
        return False

    def done(self) -> bool:
        return self.renewed() or self.answered()


# Runs one short Claude Code command (``--version``, ``auth status``, ``auth
# logout``) with the Claude profile in its sandbox; its stdin is ``input`` or nothing.
# It holds the account's sign-in (``SignInHold``) while it runs: it may renew it.
# Returns: The CompletedProcess (not checked).
# Errors: Unavailable through ``jail_argv``, and to all but a sign-out while the person's new sign-in
#   is not the one in use (``SignInHold.fault``); subprocess.TimeoutExpired.
def run(args: list[str], *, timeout: float = 60, input: str | None = None
        ) -> subprocess.CompletedProcess:
    prepare()
    argv = jail_argv(args)
    with SignInHold() as held:
        if held.fault and "logout" not in args:
            raise Unavailable(held.fault[:1].upper() + held.fault[1:])
        if input is not None:
            return _asked(argv, input, timeout)
        return subprocess.run(argv, env=subprocess_env(env(), harness_tools=False), cwd=str(work_dir()),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)


# Starts ``argv``, a Claude Code, sends it ``input``, one control request, and ends its stdin once it has
#   answered and is in no renewal (renewal_ended).
# Returns: The CompletedProcess. Errors: subprocess.TimeoutExpired; OSError when it cannot start.
def _asked(argv: list[str], input: str, timeout: float) -> subprocess.CompletedProcess:
    until = time.monotonic() + timeout
    proc = subprocess.Popen(argv, env=subprocess_env(env(), harness_tools=False), cwd=str(work_dir()),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", start_new_session=True)
    said: dict[str, list[str]] = {"out": [], "err": []}
    answered = threading.Event()

    def read(pipe, lines: list[str], last: bool) -> None:
        with contextlib.suppress(OSError, ValueError):
            for line in pipe:
                lines.append(line)
                if last and '"control_response"' in line:
                    answered.set()
        if last:
            answered.set()

    readers = [threading.Thread(target=read, args=a, daemon=True, name="claude-asked")
               for a in ((proc.stdout, said["out"], True), (proc.stderr, said["err"], False))]
    try:
        for t in readers:
            t.start()
        with contextlib.suppress(OSError):         # (One that ended at once says why.)
            proc.stdin.write(input)
            proc.stdin.flush()
        if not answered.wait(timeout):
            renewal_ended(proc)
            raise subprocess.TimeoutExpired(argv, timeout)
        renewal_ended(proc)
        with contextlib.suppress(OSError):
            proc.stdin.close()
        code = proc.wait(max(1.0, until - time.monotonic()))
        for t in readers:
            t.join(5)
        return subprocess.CompletedProcess(argv, code, "".join(said["out"]), "".join(said["err"]))
    finally:
        if proc.poll() is None:
            from harness.runtime import switchgate

            switchgate.kill_tree(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            with contextlib.suppress(OSError, ValueError):
                pipe.close()


# What ``claude auth status`` reports as ``authMethod`` (the values Haskap
# knows: none, claude.ai, oauth_token, api_key, api_key_helper, third_party).
# Only a Claude sign-in is the subscription route.
SUBSCRIPTION_METHOD = "claude.ai"


# ``claude auth status --json`` as Claude Code reports it: whether, how and as whom
# it is signed in, from its own record; no credential is read here.
# Errors: Unavailable on a timeout or an answer without ``loggedIn``; through ``run``.
def auth_status() -> dict:
    try:
        proc = run(["auth", "status", "--json"], timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise Unavailable("Claude Code did not report its sign-in in time") from exc
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise Unavailable("Claude Code reported its sign-in in a shape Haskap does not know: "
                          + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:200]) from exc
    if not isinstance(data, dict) or "loggedIn" not in data:
        raise Unavailable("Claude Code reported its sign-in in a shape Haskap does not know")
    return data


# The running binary's own version (``claude --version``), or "" when it prints nothing.
# Errors: through ``run`` (Unavailable, subprocess.TimeoutExpired).
def version() -> str:
    proc = run(["--version"], timeout=60)
    return (proc.stdout.strip().split() or [""])[0]


# The control request Haskap sends to read the models (the Agent SDK's initialize, which
# answers with supportedModels), and the flags it is sent with: stream-json in and out, so the
# answer is the control protocol's. Standard input ends after it, so no user message is sent and
# no model turn runs.
MODELS_REQUEST = {"type": "control_request", "request_id": "haskap-models",
                  "request": {"subtype": "initialize"}}
MODELS_ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose"]


# The models this sign-in may use, as Claude Code answers ``initialize``: {"models": [{"value",
# "displayName", "description", "resolvedModel"?, "supportsEffort"?, "supportedEffortLevels"?}],
# "subscription": the account's subscription type as it reports it ("" when it does not)}. Only
# those fields are kept; nothing of the account but its subscription type.
# Errors: Unavailable when it does not answer in time or answers with an error or no list;
#   through ``run``.
def supported_models(timeout: float = 90) -> dict:
    try:
        proc = run(MODELS_ARGS, timeout=timeout, input=json.dumps(MODELS_REQUEST) + "\n")
    except subprocess.TimeoutExpired as exc:
        raise Unavailable("Claude Code did not list its models in time") from exc
    keep = ("value", "displayName", "description", "resolvedModel", "supportsEffort",
            "supportedEffortLevels")
    for line in (proc.stdout or "").splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or msg.get("type") != "control_response":
            continue
        resp = msg.get("response") if isinstance(msg.get("response"), dict) else {}
        if resp.get("request_id") != MODELS_REQUEST["request_id"]:
            continue
        if resp.get("subtype") != "success":
            raise Unavailable("Claude Code refused to list its models: "
                              + str(resp.get("error") or "no detail")[:200])
        body = resp.get("response") if isinstance(resp.get("response"), dict) else {}
        models = body.get("models")
        if not isinstance(models, list):
            break
        acct = body.get("account") if isinstance(body.get("account"), dict) else {}
        return {"models": [{k: m[k] for k in keep if k in m} for m in models
                           if isinstance(m, dict) and str(m.get("value") or "").strip()],
                "subscription": str(acct.get("subscriptionType") or "")}
    raise Unavailable("Claude Code did not answer with its models: "
                      + ((proc.stderr or "").strip().splitlines() or ["no detail"])[-1][:200])
