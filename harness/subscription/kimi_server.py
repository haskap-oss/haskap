# harness/subscription/kimi_server.py
# Purpose: Runs and talks to Haskap's own sandboxed Kimi Code CLI server (``kimi web``) and prepares the CLI's home.
# Used by: harness.install, harness.providers.accounts, harness.providers.connections,
#   harness.providers.kimi_usage, harness.subscription.kimi_macos, harness.subscription.kimi_runtime
#   and 2 other modules.
# Kimi documents one way for another program to sign a Kimi Code account in and read
# its usage: the Kimi Code CLI's local server (``kimi web``), whose REST API starts,
# polls, cancels and ends a managed device-code login and reports the account and its
# quota (kimi.com/code/docs/en/kimi-code-cli/reference/server-api.html). Haskap runs
# that server itself. Pinned: the CLI is the version ``config/toolchains.yaml``
# declares; before use the running server's version (``/api/v1/meta``) and schema
# (``/openapi.json``) are compared with ``config/kimi-code/server-contract.json`` (Kimi
# marks the interface experimental), and a mismatch is refused. Its own data:
# ``KIMI_CODE_HOME`` is Haskap's directory (``paths.kimi_code_home()``, 0700, hidden from
# run sandboxes), so the OAuth credential and the server token stay there. Its own
# sandbox: bubblewrap with an empty home, host system files read-only and only that
# directory read-write; it binds 127.0.0.1, never with ``--dangerous-bypass-auth``,
# telemetry off. On a Mac (harness.subscription.kimi_macos) a Seatbelt policy instead,
# whose only network is the Kimi host allow-list gate, and the server binds nothing:
# Haskap makes its 127.0.0.1 listener and hands it over. Its own token: rotated before each start (``kimi web rotate-token``),
# read from the CLI's file per request and sent only when the connection's server side
# belongs to the process Haskap started (``_owned_by``, through ``/proc``; on macOS
# libproc's socket tables, harness.runtime.macos_sockets; on Windows its TCP table). One
# instance: started on demand under a lock, recorded with its pid, start time, boot id
# and port, reused by this user's Haskap processes, stopped when idle (``IDLE_SECONDS``)
# or when its starting process exits; only the recorded process is ever signalled
# (``_kill``). Only the routes in the contract are called; none is
# proxied to the page. ``HASKAP_KIMI_CLI`` (a stand-in script) is honoured only in a
# local-only process, where the real CLI starts only against loopback stand-ins.

from __future__ import annotations

import atexit
import contextlib
import hashlib
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.paths import (
    harness_root,
    is_loopback,
    kimi_code_home,
    kimi_code_runtime_path,
)
from harness.paths import local_only as _local_only
from harness.runtime import file_lock, run_control, toolchains

CONTRACT_FILE = "config/kimi-code/server-contract.json"
PROVIDER = "managed:kimi-code"
STANDIN_ENV = "HASKAP_KIMI_CLI"
STANDIN_PREFIX = "HASKAP_KIMI_STANDIN_"
# Where a stand-in's sign-in host and model API are, for the real CLI in a
# local-only process: the CLI's own documented variables.
OAUTH_HOST_ENV = "KIMI_CODE_OAUTH_HOST"
BASE_URL_ENV = "KIMI_CODE_BASE_URL"
IDLE_SECONDS = 900
# Seconds a sandboxed start (its token's rotation, its server's first healthy answer) may take.
# On Windows a jail's launch first waits for the one lock every Haskap process on the computer
# takes to change an access list (windows_sandbox), which other launches may hold for a minute.
START_SECONDS = 180 if sys.platform == "win32" else 60
# Seconds the server has to end after SIGTERM before SIGKILL (``_kill``).
KILL_GRACE = 5.0
TIMEOUT_S = 15.0
DOCS_URL = "https://www.kimi.com/code/docs/en/kimi-code-cli/reference/server-api.html"


# Why the Kimi Code CLI server could not be used: ``code``, a sentence a person can act
# on, and ``detail`` lines for Help. Never contains a token.
class ServerError(Exception):
    # Keeps ``code`` and ``detail``; ``message`` is the exception text.
    def __init__(self, code: str, message: str, detail: list[str] | None = None):
        super().__init__(message)
        self.code, self.detail = code, list(detail or [])

    # The error as the page shows it (at most 20 detail lines).
    def view(self) -> dict:
        return {"code": self.code, "message": str(self), "detail": self.detail[:20]}


# ------------------------------------------------------------------ where

# The CLI's ``KIMI_CODE_HOME``: its credential and server token.
def cli_home() -> Path:
    return kimi_code_home() / "cli"


# Creates (0700) and returns the CLI's home, the sandbox ``HOME`` and the working
# directory.
def _dirs() -> tuple[Path, Path, Path]:
    root = kimi_code_home()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    out = (cli_home(), root / "home", root / "work")
    # On a Mac the CLI's temp directory is in here too (kimi_macos.tmp_dir).
    for d in (*out, *([root / "tmp"] if sys.platform == "darwin" else [])):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    return out


# Haskap's tools are the only ones a model on Kimi sign-in may be offered:
# the global tool policy of the CLI's config (``[tools] enabled``, AND-ed
# with each agent's own allow-list), written at every start.
TOOLS_ENABLED = ("mcp__haskap__*",)
# The CLI's own web search (``WebSearch``), added to both allow-lists (this
# policy and the session's agent file) only for a session granted search
# (harness.providers.search.routes). The CLI sends it to its provider's own search
# endpoint (``<base>/search``) with the membership sign-in; ``[services]`` is
# removed from its configuration, so no other search service, URL or key
# applies. ``FetchURL`` is never enabled: Haskap's fetch_url reads pages.
SEARCH_TOOL = "WebSearch"
# Haskap's one hook, written at every start (the person's own ``hooks`` are
# removed): before each ``WebSearch`` call the CLI runs
# ``search_gate_hook.py``, which asks Haskap and blocks the call unless it is
# allowed (``kimi_runtime.AcpRuntime._gate``), so a search past the session's
# allowance is refused before it is sent. The CLI 2.1.1 approves
# ``WebSearch`` by default and does not apply ``[permission]`` rules from its
# configuration, so its ``PreToolUse`` hook is where it can be asked; a hook
# that fails or times out would let the call run, which the runtime's record
# check then refuses (``AcpRuntime._result``: a search Haskap was not asked
# about fails the turn).
GATE_HOOK = Path(__file__).resolve().with_name("search_gate_hook.py")
GATE_HOOK_TIMEOUT = 120


# Where a session's search questions and Haskap's answers are kept, one directory per
# CLI session (``search_gate_hook``).
def gate_root() -> Path:
    return kimi_code_home() / "search-gate"


# The ``[[hooks]]`` lines of config.toml: Haskap's search hook on ``PreToolUse`` for
# ``WebSearch``, run with the system Python.
# Errors: ServerError through ``_system_python``.
def _gate_hook() -> list[str]:
    from harness.subscription import search_gate_check

    hook = kimi_code_home() / GATE_HOOK.name
    command = search_gate_check.hook_command((hook_python(), "-I", str(hook),
                                              str(gate_root())))
    return ["[[hooks]]", 'event = "PreToolUse"', f"matcher = {json.dumps('^' + SEARCH_TOOL + '$')}",
            f"command = {json.dumps(command)}", f"timeout = {GATE_HOOK_TIMEOUT}", ""]


# Returns: What the CLI's environment holds for its search hook to start: on Windows the
#   hook's program on PATH (search_gate_check.cmd_env: the CLI runs hooks through cmd.exe);
#   elsewhere nothing.
def hook_env() -> dict[str, str]:
    if sys.platform != "win32":
        return {}
    from harness.subscription import search_gate_check

    return search_gate_check.cmd_env(hook_python())


# Returns: The interpreter the search hook runs with: on Windows the base one, whose folder
#   can be on the CLI's PATH (a virtual environment's folder never is: run_env.subprocess_env
#   leaves Haskap's own folders out of a runtime's), elsewhere the system one.
# Errors: ServerError through ``_system_python``.
def hook_python() -> str:
    if sys.platform == "win32":
        return getattr(sys, "_base_executable", "") or sys.executable
    return _system_python()


# The CLI's tool allow-list: Haskap's tools, plus ``WebSearch`` when granted.
def tools_enabled(search: bool = False) -> tuple[str, ...]:
    return (*TOOLS_ENABLED, SEARCH_TOOL) if search else TOOLS_ENABLED
# Configuration that would add instructions, agents, skills, plugins, hooks,
# MCP servers or permission rules to what Haskap gives the CLI: removed from
# its home at every start (Haskap's directory; nobody else edits it).
OWN_FILES_REMOVED = ("agents", "skills", "plugins", "hooks", "mcp.json", "AGENTS.md",
                     "SYSTEM.md", "CLAUDE.md", ".agents", ".mcp.json", ".kimi-code")
# ``identity`` too: its ``slug`` changes the CLI's User-Agent product token,
# and Kimi counts an altered client identity as a violation
# (docs/models/providers-policy.md); the CLI always sends its own.
CONFIG_TABLES_REMOVED = ("tools", "mcp", "hooks", "plugins", "permission", "agents", "skills",
                         "identity", "services")
CONFIG_KEYS_REMOVED = ("extra_agent_dirs", "extra_skill_dirs", "telemetry",
                       "default_permission_mode")
# The CLI's loop settings (2.1.1 ``LoopControlSchema``): written by Haskap
# for its compaction (``_config_text``), whatever was there before.
LOOP_CONTROL = "loop_control"
# The one loop setting Haskap writes, documented by Kimi
# (harness.runtime.context_strategy.KIMI_RESERVE).
LOOP_SETTINGS = ("reserved_context_size",)


# config.toml with the tables and keys Haskap does not allow removed, telemetry off,
# the tool policy and the search hook set, and ``[loop_control]`` only with the
# documented setting from ``compaction`` (absent: the CLI's own default). The CLI's
# own sections (providers, models, default model) are kept.
def _config_text(text: str, search: bool = False, compaction: dict | None = None) -> str:
    blocks: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and not s.startswith("[ "):
            blocks.append((s.strip("[] ").split(".", 1)[0].strip('"'), [line]))
        else:
            blocks[-1][1].append(line)
    head = [ln for ln in blocks[0][1]
            if ln.split("=", 1)[0].strip() not in CONFIG_KEYS_REMOVED]
    kept = [ln for name, lines in blocks[1:]
            if name not in CONFIG_TABLES_REMOVED and name != LOOP_CONTROL for ln in lines]
    while kept and not kept[-1].strip():
        kept.pop()
    out = ["telemetry = false", *[ln for ln in head if ln.strip()], ""] + kept
    out += ["", "[tools]", "enabled = " + json.dumps(list(tools_enabled(search))), ""]
    out += _gate_hook()
    # Where the CLI compacts: the documented setting of the session's context
    # strategy, when it sets one (harness.runtime.context_strategy); none, and
    # the CLI keeps its own default (a 50,000-token reserve, 2.1.1).
    loop = {k: int(v) for k, v in (compaction or {}).items() if k in LOOP_SETTINGS}
    if loop:
        out += [f"[{LOOP_CONTROL}]", *(f"{k} = {v}" for k, v in sorted(loop.items())), ""]
    return "\n".join(out)


# Puts the CLI's home in the state Haskap allows before any process of it starts:
# removes files and configuration that would add instructions, tools or hooks,
# rewrites config.toml (0600) for ``search`` and ``compaction``, and writes the search
# hook script.
# Returns: The CLI's home.
# Errors: ServerError ``start_failed`` when the parsed configuration is not the policy
#   Haskap set; ServerError ``unavailable`` through ``_system_python`` (the hook's command).
def prepare_home(search: bool = False, compaction: dict | None = None) -> Path:
    import tomllib

    cli, home, _ = _dirs()
    for root in (cli, home):
        for name in OWN_FILES_REMOVED:
            target = root / name
            if target.is_dir() and not target.is_symlink():
                file_lock.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)
    cfg = cli / "config.toml"
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        text = ""
    new = _config_text(text, search, compaction)
    parsed = tomllib.loads(new)
    if (parsed.get("tools") or {}).get("enabled") != list(tools_enabled(search)) \
            or "services" in parsed or "permission" in parsed \
            or [h.get("matcher") for h in parsed.get("hooks") or []] != [f"^{SEARCH_TOOL}$"]:
        raise ServerError("start_failed", "Haskap could not set the Kimi Code CLI's tool policy.")
    if (parsed.get(LOOP_CONTROL) or {}) != {k: int(v) for k, v in (compaction or {}).items()
                                            if k in LOOP_SETTINGS}:
        raise ServerError("start_failed", "Haskap could not set where the Kimi Code CLI compacts.")
    hook = kimi_code_home() / GATE_HOOK.name
    if not hook.is_file() or hook.read_text(encoding="utf-8") != GATE_HOOK.read_text(encoding="utf-8"):
        hook.write_text(GATE_HOOK.read_text(encoding="utf-8"), encoding="utf-8")
    file_lock.mkdir_private(gate_root(), exist_ok=True)
    if new != text:
        tmp = cfg.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.BINARY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(new)
        # (On Windows the running CLI may have it open for a moment: file_lock.replace.)
        file_lock.replace(tmp, cfg)
    return cli


# The pinned version's server contract (``CONTRACT_FILE``).
def contract() -> dict:
    return json.loads((harness_root() / CONTRACT_FILE).read_text(encoding="utf-8"))


# The Kimi Code CLI version pinned in ``config/toolchains.yaml``, or "".
def pinned_version() -> str:
    return str((toolchains.declared().get("kimi_code") or {}).get("version") or "")


# The stand-in script named by ``HASKAP_KIMI_CLI``, or None.
# Errors: ServerError ``refused`` when it is set outside a local-only process.
def _standin() -> Path | None:
    raw = os.environ.get(STANDIN_ENV, "")
    if not raw:
        return None
    if not _local_only():
        raise ServerError("refused", "A stand-in Kimi Code CLI is only used in a local-only process.")
    return Path(raw).resolve()


# What would run: the pinned CLI, or a stand-in in a local-only process; None when
# neither is there.
def installed() -> dict | None:
    s = _standin()
    if s is not None:
        return {"version": pinned_version(), "standin": True, "script": s}
    found = toolchains.kimi_code()
    if found is None:
        return None
    return {**found, "standin": False}


# The system ``python3`` (for the stand-in CLI and Haskap's hook); on Windows Haskap's own
# interpreter, as codex_runtime.system_python: the Windows jail grants its folder (and a virtual
# environment's pyvenv.cfg and base interpreter) read to the container.
# Errors: ServerError ``unavailable`` when there is none.
def _system_python() -> str:
    if sys.platform == "win32":
        return sys.executable
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise ServerError("unavailable", "No system python3 for the stand-in Kimi Code CLI.")


# ------------------------------------------------------------------ the process

# A minimal environment for the CLI: its home, telemetry and auto-update off, model
# catalogue refresh off, no credential, proxy or configuration of the person's. In a
# local-only process the stand-in variables pass and every request past 127.0.0.1
# goes to a proxy that is not there. Stripped through ``subprocess_env``.
def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
           "KIMI_CODE_HOME": str(cli_home()), "KIMI_DISABLE_TELEMETRY": "1",
           "KIMI_CODE_NO_AUTO_UPDATE": "1", "KIMI_CODE_MODEL_CATALOG_REFRESH_INTERVAL_MS": "0",
           "LANG": os.environ.get("LANG", "C.UTF-8"), "NO_COLOR": "1"}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    if _local_only():
        for name in (OAUTH_HOST_ENV, BASE_URL_ENV):
            if os.environ.get(name):
                env[name] = os.environ[name]
        if os.environ.get(STANDIN_ENV):
            env.update({k: v for k, v in os.environ.items() if k.startswith(STANDIN_PREFIX)})
        env.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                   ALL_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost")
    if sys.platform == "darwin":
        # Its temp directory and the Kimi gate as its proxy (none in a local-only process).
        from harness.subscription import kimi_macos

        env.update(kimi_macos.environment())
    if sys.platform == "win32":
        # Windows' own folders (Node and Python need SystemRoot's) and the hook's program
        # (``hook_env``), and outside a local-only process the Kimi gate as its proxy
        # (``_windows_way``).
        env.update(hook_env())
        env.update(_windows_way()[1])
    from harness.runtime.run_env import subprocess_env

    return subprocess_env({**env, **extra}, harness_tools=False)


# In a local-only process without a stand-in CLI, refuses the real CLI unless its
# sign-in host and model API variables name loopback stand-ins.
# Errors: ServerError ``refused``.
def _refuse_outside_standins() -> None:
    if not _local_only() or os.environ.get(STANDIN_ENV):
        return
    for name in (OAUTH_HOST_ENV, BASE_URL_ENV):
        value = os.environ.get(name, "")
        if not value or not is_loopback(value):
            raise ServerError("refused", f"This instance only reaches local stand-ins, and {name} "
                                         "does not name one.")


# ``argv`` in a bubblewrap sandbox of its own: an empty home, host system places
# read-only, ``ro`` paths read-only, only Haskap's Kimi directory and ``sockets``
# read-write. It shares the network (it signs in and calls Kimi) and dies with its
# parent thread. On macOS: kimi_macos.jail_argv's Seatbelt policy (the Kimi gate as the
# only network, none without ``network``; ``listener`` is (descriptor, port) of the
# server's inherited loopback listener). Linux ignores ``listener`` and ``network``.
# Returns: The command, checked by ``confine_check.jailed`` (on macOS by
#   ``macos_net.verify_profile``).
# Errors: ServerError ``unavailable`` without bwrap, or on macOS while its sandbox is not
#   ready; through ``jailed``.
def jail_argv(argv: list[str], *, ro: list[Path], home: Path, workdir: Path,
              sockets: list[Path] = (), listener: tuple[int, int] | None = None,
              network: bool = True) -> list[str]:
    if sys.platform == "darwin":
        from harness.subscription import kimi_macos

        return kimi_macos.jail_argv(argv, ro=ro, home=home, workdir=workdir, sockets=sockets,
                                    listener=listener, network=network)
    from harness.runtime import jail

    root = kimi_code_home()
    mounts = [*(jail.ro(p) for p in ro), jail.rw(root), jail.setenv("HOME", home),
              *(jail.rw(sock) for sock in sockets)]
    forward = _windows_way()[0] if network and sys.platform == "win32" else None
    return jail.argv(jail.JailSpec(chdir=Path(workdir), mounts=tuple(mounts), forward=forward),
                     argv,
                     missing=ServerError("unavailable", "Bubblewrap (bwrap) is not installed, "
                                                        "so the Kimi Code CLI cannot be kept in a "
                                                        "sandbox of its own."))


# The command that runs the CLI (or its stand-in) with ``args``, and the paths it needs
# read-only in the sandbox.
def cli_argv(found: dict, *args: str) -> tuple[list[str], list[Path]]:
    if found.get("standin"):
        script = Path(found["script"])
        ro = [script.parent, harness_root() / "config" / "kimi-code"]
        switches = os.environ.get(STANDIN_PREFIX + "SWITCHES")
        if switches:
            Path(switches).mkdir(parents=True, exist_ok=True)
            ro.append(Path(switches))
        return [_system_python(), "-I", str(script), *args], ro
    # (On Windows the sandbox gives every Node program the flags it needs there: NODE_OPTIONS,
    # windows_jail.WinJail.rewrite_env.)
    return ([str(found["node"]), str(found["entry"]), *args],
            [Path(found["node_home"]), Path(found["home"])])


# A process's start time (/proc/<pid>/stat field 22; on macOS libproc's and on Windows its
# creation time, through run_control.proc_stat), so a reused pid is not taken for ours; ""
# when gone.
def _start_time(pid: int) -> str:
    if sys.platform in ("darwin", "win32"):
        return str((run_control.proc_stat(pid) or {}).get("start") or "")
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return ""
    return raw.rsplit(")", 1)[-1].split()[19] if ")" in raw else ""


# Every process's children by parent pid, read from ``/proc`` (on macOS from libproc's
# process table, macos_process.table; on Windows from its process snapshot,
# windows_process.parents).
def _children() -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    if sys.platform == "win32":
        from harness.runtime import windows_process

        for pid, ppid in windows_process.parents().items():
            out.setdefault(int(ppid), []).append(int(pid))
        return out
    if sys.platform == "darwin":
        from harness.runtime import macos_process

        for pid, row in macos_process.table().items():
            out.setdefault(int(row["ppid"]), []).append(pid)
        return out
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            raw = Path(f"/proc/{d}/stat").read_text(encoding="utf-8")
            ppid = int(raw.rsplit(")", 1)[-1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        out.setdefault(ppid, []).append(int(d))
    return out


# ``pid`` and every process below it.
def tree(pid: int) -> set[int]:
    kids = _children()
    seen, todo = set(), [pid]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo += kids.get(p, [])
    return seen


# The module that reads which process holds a socket where there is no /proc: macOS's
# libproc tables (harness.runtime.macos_sockets) or Windows' TCP table
# (harness.runtime.windows_process), which offer the same listening_ports and owner_problem.
def _socket_tables():
    if sys.platform == "win32":
        from harness.runtime import windows_process

        return windows_process
    from harness.runtime import macos_sockets

    return macos_sockets


# The socket inodes the processes ``pids`` hold open.
def _inodes(pids: set[int]) -> set[int]:
    found = set()
    for pid in pids:
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            with contextlib.suppress(OSError):
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
                if link.startswith("socket:["):
                    found.add(int(link[8:-1]))
    return found


# Loopback ports a process of ``pid``'s tree listens on (on macOS and Windows from their
# socket tables, ``_socket_tables``, in place of /proc/net).
def listening_ports(pid: int) -> list[int]:
    if sys.platform in ("darwin", "win32"):
        sockets = _socket_tables()
        return sockets.listening_ports(tree(pid))
    from harness.providers.kimi_usage import _proc_address

    mine = _inodes(tree(pid))
    ports = []
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/net/{name}").read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 10 or f[3] != "0A" or not f[9].isdigit() or int(f[9]) not in mine:
                continue
            local = _proc_address(f[1])
            if local and local[0].is_loopback:
                ports.append(local[1])
    return sorted(set(ports))


# Whether the server side of this loopback connection belongs to the process Haskap
# started (or one below it), waiting up to 2 s for it to be accepted.
# Returns: "" when it does; otherwise why the token is not sent.
def _owned_by(sock, pid: int) -> str:
    port = sock.getpeername()[1]
    if sys.platform in ("darwin", "win32"):
        # libproc's socket tables (Windows': its TCP table with each row's process) in place
        # of /proc/net and /proc/<pid>/fd.
        found = _socket_tables().owner_problem(sock, lambda: tree(pid))
        if found == "not_found":
            return f"Haskap could not tell which program answered on port {port}, so nothing was sent."
        if found:
            return (f"Another program answered on port {port}, not the Kimi Code CLI Haskap "
                    "started, so nothing was sent.")
        return ""
    from harness.providers.kimi_usage import _accepted_inode

    deadline = time.monotonic() + 2.0
    inode = _accepted_inode(port, sock.getsockname()[1])
    while not inode and time.monotonic() < deadline:
        time.sleep(0.01)
        inode = _accepted_inode(port, sock.getsockname()[1])
    if not inode:
        return f"Haskap could not tell which program answered on port {port}, so nothing was sent."
    if inode not in _inodes(tree(pid)):
        return (f"Another program answered on port {port}, not the Kimi Code CLI Haskap "
                "started, so nothing was sent.")
    return ""


# ------------------------------------------------------------------ one instance

_LOCK = threading.RLock()
_last_used = [0.0]
_owned: dict[str, subprocess.Popen] = {}


# Context manager serialising server starts and stops across this user's Haskap
# processes (``flock``) and threads.
@contextlib.contextmanager
def _locked():
    p = kimi_code_runtime_path().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(p, "a", encoding="utf-8") as fh:
        os.chmod(p, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# The running server's record, or {} when none or unreadable.
def _record() -> dict:
    try:
        rec = json.loads(kimi_code_runtime_path().read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


# Writes the server's record as a private file.
def _save_record(rec: dict) -> None:
    from harness.runtime.provider_keys import _write_private

    _write_private(kimi_code_runtime_path(), rec)


# A process's state letter from ``/proc/<pid>/stat`` (on macOS and Windows run_control.proc_stat's),
# or "" when gone.
def _state_of(pid: int) -> str:
    if sys.platform in ("darwin", "win32"):
        return str((run_control.proc_stat(pid) or {}).get("state") or "")
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return ""
    return raw.rsplit(")", 1)[-1].split()[0] if ")" in raw else ""


# Whether the recorded process still runs: same pid and start time, not a zombie (a
# child of this process that exited is reaped here).
def _alive(rec: dict) -> bool:
    pid = int(rec.get("pid") or 0)
    if not pid:
        return False
    own = _owned.get(str(pid))
    if own is not None and own.poll() is not None:
        _owned.pop(str(pid), None)
        return False
    return _start_time(pid) not in ("", None) and _start_time(pid) == rec.get("start_time") \
        and _state_of(pid) not in ("Z", "X", "")


# The server's bearer token from the CLI's own file. For requests to the server only;
# never returned to a page or logged.
# Errors: ServerError ``no_token`` when there is none.
def token() -> str:
    try:
        value = (cli_home() / "server.token").read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise ServerError("no_token", "The Kimi Code CLI server has no token yet. Try again.")
    return value


# Makes the CLI issue a new server token (``kimi web rotate-token``), so a token from
# an earlier start stops working. Its printed output is not read.
# Errors: ServerError ``start_failed`` when it fails; subprocess.TimeoutExpired after
#   START_SECONDS.
def _rotate(found: dict, home: Path, workdir: Path) -> None:
    argv, ro = cli_argv(found, "web", "rotate-token")
    from harness.runtime.run_env import subprocess_env

    # No network: it only writes the token file.
    proc = subprocess.run(jail_argv(argv, ro=ro, home=home, workdir=workdir, network=False),
                          env=subprocess_env(_env(home), harness_tools=False),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=START_SECONDS,
                          check=False, stdin=subprocess.DEVNULL, cwd=workdir)
    # The token is printed; it is not read from here, and never logged.
    if proc.returncode != 0 or not (cli_home() / "server.token").is_file():
        raise ServerError("start_failed", "The Kimi Code CLI could not make a server token.",
                          [f"kimi web rotate-token exited {proc.returncode}"])


# Starts the server: prepares the CLI's home, rotates its token, starts ``kimi web`` in
# its sandbox on a free loopback port (stderr to a private 0600 log, since its banner
# carries the token) and waits up to ``START_SECONDS`` for a healthy port. The caller
# holds ``_locked``.
# Returns: The saved record {version, pid, start_time, port, started_at, owner, ...}.
# Errors: ServerError ``not_installed`` or ``start_failed``; through the helpers.
def _start() -> dict:
    found = installed()
    if found is None:
        raise ServerError("not_installed", f"Haskap needs Kimi Code CLI {pinned_version()} on this "
                                           "computer. Run ./setup.sh install kimi-code.")
    _refuse_outside_standins()
    cli, home, workdir = _dirs()
    prepare_home()
    _rotate(found, home, workdir)
    del cli
    lsock, extra, spawn_kw = None, {}, {}
    if sys.platform == "darwin":
        # Haskap's own 127.0.0.1 listener, handed to the server (kimi_macos): its policy
        # allows no bind, so the server cannot listen anywhere else.
        from harness.subscription import kimi_macos

        lsock = kimi_macos.listener()
        argv, ro = cli_argv(found, "web", "--no-open", "--port", str(lsock.getsockname()[1]))
        if not found.get("standin"):
            argv = kimi_macos.with_preload(argv)
        extra = kimi_macos.listener_env(lsock)
        spawn_kw = {"pass_fds": (lsock.fileno(),)}
    elif sys.platform == "win32":
        # Reached through the relay in its sandbox (kimi_relay): Windows lets nothing outside
        # an AppContainer connect to a listener inside it.
        wanted = _free_port()
        inner, ro = cli_argv(found, "web", "--no-open", "--port", str(wanted))
        relay = _relay_ready()
        argv = [_system_python(), "-I", str(relay / "kimi_relay.py"), str(relay),
                str(relay / RELAY_SOCKET), str(wanted), "--", *inner]
    else:
        argv, ro = cli_argv(found, "web", "--no-open", "--port", str(_free_port()))
    log = None
    try:
        jailed = jail_argv(argv, ro=ro, home=home, workdir=workdir,
                           sockets=[_relay_dir()] if sys.platform == "win32" else (),
                           listener=(lsock.fileno(), lsock.getsockname()[1]) if lsock else None)
        log = (kimi_code_home() / "server.log").open("ab")
        os.chmod(kimi_code_home() / "server.log", 0o600)
        # Its output carries the token in its banner: it goes to Haskap's own
        # private log file only, never to Haskap's output or records.
        proc = _spawn(jailed, env=_env(home, **extra), stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=log, start_new_session=True,
                      cwd=str(workdir), **spawn_kw)
    finally:
        if log is not None:
            log.close()
        if lsock is not None:
            # The server holds the listener now; Haskap keeps no copy.
            lsock.close()
    # Its identity, read while it cannot have been reaped (nothing has waited for it).
    own = {"pid": proc.pid, "start_time": _start_time(proc.pid), "boot": run_control.boot_id()}
    _owned[str(proc.pid)] = proc
    deadline = time.monotonic() + START_SECONDS
    port = 0
    while time.monotonic() < deadline and proc.poll() is None:
        # The port the CLI bound (it moves on when the one asked for is
        # taken), found among its own listening sockets by the documented
        # liveness probe.
        if sys.platform == "win32":
            # The port it was asked for, the one its relay carries to.
            port = wanted if wanted in listening_ports(proc.pid) and _healthy(wanted) else 0
        else:
            port = next((p for p in listening_ports(proc.pid) if _healthy(p)), 0)
        if port:
            break
        time.sleep(0.1)
    if not port:
        _kill(own)
        raise ServerError("start_failed", "The Kimi Code CLI server did not start.",
                          [f"exit status {proc.poll()}" if proc.poll() is not None
                           else f"no answer within {START_SECONDS} seconds"])
    rec = {"version": 1, **own, "port": port,
           "started_at": time.time(), "owner": os.getpid(), "standin": bool(found.get("standin")),
           "cli_version": found["version"]}
    _save_record(rec)
    return rec


# Starts the process through ``launcher.spawn``, on a thread that lives as long as this
# process: the sandbox dies with the thread that started it, and page request threads
# end after each request. The environment is stripped there.
def _spawn(argv: list[str], **kw) -> subprocess.Popen:
    from harness.subscription import launcher

    # Its environment stripped there (run_env.subprocess_env, harness_tools=False).
    return launcher.spawn(argv, base_env=kw.pop("env", None), **kw)


# A loopback port free at the moment of asking.
def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------ Windows: in and out
#
# Windows' sandbox (an AppContainer) has no network of its own and lets nothing outside it
# connect to a listener inside it. Haskap reaches the server through a relay in the same
# sandbox (kimi_relay: a Unix socket in a folder of this user's alone, carried to the
# server's port), and the CLI reaches out through one way (``_windows_way``).

# The relay's socket file, in the folder the relay's code is copied to.
RELAY_SOCKET = "w.sock"


# Returns: The relay's folder: in the CLI's own folder when its socket's path fits a Unix
#   socket's 107 bytes, else a short one of this user's own local application data.
def _relay_dir() -> Path:
    home = kimi_code_home()
    if len(str(home / "relay" / RELAY_SOCKET).encode()) <= 107:
        return home / "relay"
    from harness.runtime import socket_path

    tag = hashlib.sha256(str(home).encode()).hexdigest()[:10]
    return Path(socket_path.SHORT_DIR) / f"hk-kimi-{tag}"


# Returns: The relay's folder, this user's alone, with a fresh copy of the relay and of the
#   Winsock module it listens with, and no socket left from an earlier server.
# Errors: OSError when it cannot be made.
def _relay_ready() -> Path:
    import shutil

    from harness.runtime import windows_sandbox

    d = _relay_dir()
    d.mkdir(parents=True, exist_ok=True)
    windows_sandbox.make_owner_only(str(d))
    here = Path(__file__).resolve().parent
    shutil.copyfile(here / "kimi_relay.py", d / "kimi_relay.py")
    shutil.copyfile(here.parent / "runtime" / "winsock_unix.py", d / "winsock_unix.py")
    (d / RELAY_SOCKET).unlink(missing_ok=True)
    return d


# This process's way out of the CLI's sandbox on Windows ({key: gate}) and its lock.
_WAY: dict = {}
_WAY_LOCK = threading.Lock()


# The name the pinned CLI is given for a loopback stand-in on Windows (``_windows_way``).
STANDIN_HOST = "kimi-standin.invalid"


# Returns: (the jail.Forward of the CLI's way out on Windows, the environment that sends it
#   there). Outside a local-only process an allow-list gate to the CLI's sign-in and API
#   hosts on 443 (macos_net.KIMI_HOSTS, as on a Mac), as its proxy. In a local-only one, the
#   stand-in on this computer's loopback (its sign-in host and API share one port): the
#   stand-in CLI reaches it through a relay to that port alone, at its own address, which the
#   Windows jail rewrites to its forwarder's; the pinned CLI through a gate for that port
#   alone, as its proxy, naming it ``STANDIN_HOST``. The pinned CLI keys its sign-in by its
#   sign-in host and API addresses, and a forwarder's port differs in each sandbox: the name
#   keeps both the same in every one, so a turn finds the sign-in the server made. (None, {})
#   when a local-only process names no loopback stand-in. One per process, remade when the
#   stand-in moves, closed when the process ends.
# Errors: ServerError ``unavailable`` for stand-ins on two ports.
def _windows_way() -> tuple[object, dict[str, str]]:
    from urllib.parse import urlsplit

    from harness.runtime import jail
    from harness.subscription import claude_code as cc
    from harness.subscription import zai_gate

    env: dict[str, str] = {}
    if _local_only():
        named = {n: urlsplit(os.environ.get(n, "")) for n in (OAUTH_HOST_ENV, BASE_URL_ENV)}
        named = {n: u for n, u in named.items() if u.hostname in zai_gate.LOOPBACK}
        ends = {(u.hostname, u.port or (443 if u.scheme == "https" else 80))
                for u in named.values()}
        if not ends:
            return None, {}
        if len(ends) > 1:
            raise ServerError("unavailable", "The Kimi stand-ins' sign-in host and API are on "
                                             "two ports; Windows' sandbox reaches one.")
        host, port = ends.pop()
        if os.environ.get(STANDIN_ENV):
            key = ("relay", host, port)
        else:
            key = ("named", host, port)
            env = {n: u._replace(netloc=f"{STANDIN_HOST}:{port}").geturl()
                   for n, u in named.items()}
    else:
        key = ("gate",)
    with _WAY_LOCK:
        if key not in _WAY:
            for old in _WAY.values():
                old.close()
            _WAY.clear()
            if key[0] == "relay":
                _WAY[key] = zai_gate.LoopbackRelay(key[1], key[2])
            elif key[0] == "named":
                target = (key[1], key[2])
                _WAY[key] = zai_gate.Gate((STANDIN_HOST,), port=key[2],
                                          resolve=lambda _host, _port: target)
            else:
                from harness.runtime.macos_net import KIMI_HOSTS

                _WAY[key] = zai_gate.Gate(KIMI_HOSTS)
        way = _WAY[key]
    port = key[2] if key[0] == "relay" else cc.STANDIN_PORT
    forward = jail.Forward(socket=Path(way.path), forwarder=cc.FORWARD, port=port,
                           python=_system_python())
    if key[0] == "relay":
        return forward, {}
    proxy = f"http://127.0.0.1:{port}"
    return forward, {**env, "HTTPS_PROXY": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy,
                     "http_proxy": proxy, "ALL_PROXY": proxy, "all_proxy": proxy,
                     "NO_PROXY": "", "no_proxy": ""}


# Closes this process's Windows way out (``_windows_way``), if one was made.
def _close_way() -> None:
    with _WAY_LOCK:
        for way in _WAY.values():
            way.close()
        _WAY.clear()


atexit.register(_close_way)


# An HTTP connection to the server: on Windows through the relay's socket (its folder is
# this user's and the server's sandbox's alone, so whoever answers there is the server),
# elsewhere to its loopback port.
def _connection(port: int, timeout: float) -> http.client.HTTPConnection:
    if sys.platform != "win32":
        return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    path = str(_relay_dir() / RELAY_SOCKET)

    # An HTTPConnection that connects to the relay's socket.
    class Relayed(http.client.HTTPConnection):
        def connect(self):
            from adapters._shared.injail import unix_client

            self.sock = unix_client.connect(path, self.timeout)

    return Relayed("127.0.0.1", port, timeout=timeout)


# The documented liveness probe (``/api/v1/healthz``, no token).
def _healthy(port: int) -> bool:
    conn = _connection(port, 2)
    try:
        conn.request("GET", "/api/v1/healthz")
        resp = conn.getresponse()
        body = json.loads(resp.read(10_000) or b"{}")
        return resp.status == 200 and (body.get("data") or {}).get("ok") is True
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


# The process a server record names: its pid, start time and boot id (this boot's for a
# record written without one); None without a pid or start time.
def _identity(rec: dict) -> run_control.Identity | None:
    try:
        pid, start = int(rec.get("pid") or 0), str(rec.get("start_time") or "")
    except (TypeError, ValueError):
        return None
    if pid <= 1 or not start.isdigit():
        return None
    return run_control.Identity(pid, start, str(rec.get("boot") or run_control.boot_id()))


# Ends the server a record names (run_control.end_group): SIGTERM to its process group,
# SIGKILL after ``KILL_GRACE`` seconds to the group and to what it started, each signal only
# while the process is the recorded one (pid, start time and boot id, pinned by a pidfd), so a
# pid or group number another process took since is never signalled. Everything in its
# sandbox ends with it (bwrap's own PID namespace, ``jail_argv``). The ``Popen`` of a server
# this process started is reaped.
def _kill(rec: dict) -> None:
    ident = _identity(rec)
    pinned = ident is not None and run_control.end_group(ident, grace=KILL_GRACE)
    key = str(rec.get("pid"))
    proc = _owned.get(key)
    if proc is not None and (pinned or proc.poll() is not None):
        _owned.pop(key, None)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)


_validated: dict[str, dict] = {}


# The running server, started and validated when it is not running (or not listening
# on its recorded port).
# Returns: The server's record.
# Errors: ServerError through ``_start`` or ``validate`` (a version or schema that is
#   not the pinned one).
# Side effects: Marks the server used now and starts the idle watcher.
def ensure() -> dict:
    with _locked():
        rec = _record()
        if not (_alive(rec) and rec.get("port") in listening_ports(int(rec["pid"]))):
            if rec.get("pid") and _alive(rec):
                _kill(rec)
            _validated.clear()
            rec = _start()
        key = f"{rec['pid']}:{rec['start_time']}"
        if key not in _validated:
            _validated[key] = validate(rec)
        _last_used[0] = time.monotonic()
        _watch_idle()
        return rec


# The server's record while it runs, without starting it; None otherwise.
def running() -> dict | None:
    rec = _record()
    return rec if _alive(rec) else None


# Shuts the server down: the documented shutdown route, then its process group.
# ``reason`` is unused.
# Returns: True when one was running.
# Side effects: Removes the server's record.
def stop(reason: str = "") -> bool:
    with _locked():
        rec = _record()
        if not _alive(rec):
            kimi_code_runtime_path().unlink(missing_ok=True)
            return False
        pid = int(rec["pid"])
        with contextlib.suppress(ServerError):
            _call(rec, "POST", "/api/v1/shutdown", {}, timeout=5)
        deadline = time.monotonic() + 5
        # Not reaped here: until ``_kill`` it holds its pid, and so its group's number.
        while time.monotonic() < deadline and _start_time(pid) == rec.get("start_time") \
                and _state_of(pid) not in ("Z", "X", ""):
            time.sleep(0.05)
        _kill(rec)
        kimi_code_runtime_path().unlink(missing_ok=True)
        _validated.clear()
        return True


# At interpreter exit, stops the server this process started.
def _stop_own_at_exit() -> None:
    rec = _record()
    if _alive(rec) and int(rec.get("owner") or 0) == os.getpid():
        with contextlib.suppress(Exception):
            stop("exit")


atexit.register(_stop_own_at_exit)
_idle_thread: list[threading.Thread] = []
# Something that must keep the server up (a sign-in in progress).
_holds: set[str] = set()


# Keeps the server from idling out while ``name`` is held (``on``), or releases it.
def hold(name: str, on: bool) -> None:
    (_holds.add if on else _holds.discard)(name)
    _last_used[0] = time.monotonic()


# Starts (once) the thread that stops this process's server after ``IDLE_SECONDS``
# unused with nothing held.
def _watch_idle() -> None:
    if _idle_thread and _idle_thread[0].is_alive():
        return

    # The idle loop: ends when the server is gone or owned by another process, or stops it
    # when idle.
    def watch() -> None:
        while True:
            time.sleep(min(30.0, IDLE_SECONDS / 4))
            rec = _record()
            if not _alive(rec):
                return
            if int(rec.get("owner") or 0) != os.getpid():
                return
            if not _holds and time.monotonic() - _last_used[0] > IDLE_SECONDS:
                with contextlib.suppress(Exception):
                    stop("idle")
                return

    t = threading.Thread(target=watch, daemon=True, name="kimi-server-idle")
    _idle_thread[:] = [t]
    t.start()


# ------------------------------------------------------------------ requests

# One request to the server Haskap started; no redirect is followed. The token is sent
# only after ``_owned_by`` shows the connection's server side is the server's tree.
# Returns: The envelope's ``data``, or the whole document with ``raw``.
# Errors: ServerError ``unreachable``, ``unverified_server``, ``token_rejected`` (401),
#   ``malformed``, ``server_error`` (a non-zero envelope code), ``no_token``.
def _call(rec: dict, method: str, path: str, body: dict | None = None, *,
          timeout: float = TIMEOUT_S, raw: bool = False):
    from harness.providers import wire

    port, pid = int(rec["port"]), int(rec["pid"])
    conn = _connection(port, timeout)
    conn.auto_open = 0
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise ServerError("unreachable", "The Kimi Code CLI server stopped answering. Try "
                                             "again.", [type(exc).__name__]) from None
        # (On Windows the relay's socket, in a folder of this user's and the server's
        # sandbox's alone, is the server's: ``_connection``.)
        why = "" if sys.platform == "win32" else _owned_by(conn.sock, pid)
        if why:
            raise ServerError("unverified_server", why)
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token()}", "Accept": "application/json",
                   "User-Agent": wire.user_agent()}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        status, data = resp.status, resp.read(4_000_000)
    except (OSError, http.client.HTTPException) as exc:
        raise ServerError("unreachable", "The Kimi Code CLI server stopped answering. Try again.",
                          [type(exc).__name__]) from None
    finally:
        conn.close()
    if status == 401:
        raise ServerError("token_rejected", "The Kimi Code CLI server refused Haskap's token. "
                                            "Try again; Haskap starts it again with a new one.")
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None
    if raw:
        if status != 200 or not isinstance(doc, dict):
            raise ServerError("malformed", f"The Kimi Code CLI server answered {path} with HTTP "
                                           f"{status}.")
        return doc
    if not isinstance(doc, dict) or not isinstance(doc.get("code"), int):
        raise ServerError("malformed", f"The Kimi Code CLI server did not answer {path} as "
                                       f"documented (HTTP {status}).")
    if doc["code"] != 0:
        raise ServerError("server_error", f"The Kimi Code CLI server refused {method} {path}.",
                          [f"code {doc['code']}: {str(doc.get('msg') or '')[:200]}"])
    return doc.get("data")


# A request to the running server, started if needed; tried once more after killing a
# server that stopped answering or refused the token.
# Errors: ServerError through ``ensure`` and ``_call``.
def request(method: str, path: str, body: dict | None = None, *, timeout: float = TIMEOUT_S):
    for attempt in (0, 1):
        rec = ensure()
        try:
            return _call(rec, method, path, body, timeout=timeout)
        except ServerError as exc:
            if attempt == 0 and exc.code in ("unreachable", "token_rejected"):
                with _locked():
                    if _record().get("pid") == rec.get("pid"):
                        _kill(rec)
                        kimi_code_runtime_path().unlink(missing_ok=True)
                continue
            raise
    raise AssertionError("unreachable")


# ------------------------------------------------------------------ the schema

# Canonical JSON text (sorted keys, no spaces), for comparison.
def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


# What differs between a running server and the pinned contract, for a person: the
# version, the schema's version, and each operation Haskap uses that is missing or
# answers in another shape.
# Returns: The differences; empty when compatible.
def compare(meta: dict, served: dict, pinned: dict | None = None) -> list[str]:
    pinned = pinned or contract()
    want = pinned["version"]
    out = []
    got = meta.get("server_version") if isinstance(meta, dict) else None
    if got != want:
        out.append(f"the server reports version {str(got)[:40]!r}, not {want}")
    info = (served or {}).get("info") or {}
    if info.get("version") != want:
        out.append(f"its schema is for version {str(info.get('version'))[:40]!r}, not {want}")
    paths = (served or {}).get("paths") or {}
    for name, op in sorted(pinned["operations"].items()):
        method, path = name.split(" ", 1)
        have = (paths.get(path) or {}).get(method.lower())
        if have is None:
            out.append(f"{name} is not served")
        elif _canon(have) != _canon(op):
            out.append(f"{name} answers in another shape than {want}'s")
    return out


# Checks the running server's version and schema against the pinned contract.
# Returns: {server_version, paths, schema_sha256}.
# Errors: ServerError ``bypass_auth`` (it runs without authentication) or
#   ``incompatible`` (with the differences); through ``_call``.
def validate(rec: dict) -> dict:
    meta = _call(rec, "GET", "/api/v1/meta")
    if isinstance(meta, dict) and meta.get("dangerous_bypass_auth") is True:
        raise ServerError("bypass_auth", "The Kimi Code CLI server runs without authentication; "
                                         "Haskap does not use it.")
    served = _call(rec, "GET", "/openapi.json", raw=True)
    diff = compare(meta if isinstance(meta, dict) else {}, served)
    if diff:
        raise ServerError("incompatible", f"Haskap needs Kimi Code CLI {pinned_version()}. Run "
                                          "./setup.sh install kimi-code on this computer.", diff)
    raw = _canon(served).encode()
    return {"server_version": meta.get("server_version"), "paths": len(served.get("paths") or {}),
            "schema_sha256": hashlib.sha256(raw).hexdigest()}


# For the page and Help: what is declared and installed, whether a server runs, and
# its last compatibility check. No secret.
def describe() -> dict:
    try:
        found = installed()
    except ServerError:
        found = None
    rec = running()
    key = f"{rec['pid']}:{rec['start_time']}" if rec else ""
    return {"declared": pinned_version(), "installed": bool(found),
            "version": found["version"] if found else "", "standin": bool(found and found.get("standin")),
            "running": bool(rec), "checked": _validated.get(key) if key else None,
            "docs_url": DOCS_URL}


if __name__ == "__main__":  # pragma: no cover - a person's check
    print(json.dumps(describe(), indent=1), file=sys.stdout)
