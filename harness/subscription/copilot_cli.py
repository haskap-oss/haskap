# harness/subscription/copilot_cli.py
# Purpose: The pinned GitHub Copilot CLI as Haskap runs it: where it is, its own configuration
#   folder, its environment and sandbox, and what its documented SDK server reports of the
#   signed-in account (the plan, the model list, the usage).
# Used by: harness.subscription (copilot_signin, copilot_runtime), harness.providers
#   (accounts, client_models, quota_copilot), tests/subscriptions/test_copilot_*.
#
# The CLI is GitHub's own program, run unmodified (config/toolchains.yaml ``copilot``), in a
# bubblewrap sandbox of its own (``jail_argv``): an empty home, the host's system places
# read-only, its package read-only, and only Haskap's folder for it (``paths.copilot_home``)
# writable. Its configuration folder (COPILOT_HOME, ``config_home``) holds its settings, its
# sessions and the sign-in it keeps itself: no system keyring reaches its sandbox, so its
# documented ``storeTokenPlaintext`` setting has it keep the credential in its own
# ``config.json`` there, which Haskap never reads, copies or sends. Its environment is
# Haskap's (``env``): no GitHub token variable, no proxy or configuration of the person's,
# updates and plugins off, so only the device-flow sign-in made in it is ever used.
#
# What it reports of the account comes from its own SDK server (``copilot --headless --stdio``,
# the JSON-RPC protocol of GitHub's Copilot SDK: ``connect``, ``models.list``,
# ``account.getQuota``, ``account.getCurrentAuth``), read by ``Headless``. The account's
# Copilot record (``copilotUser``) names the plan (``copilot_plan``, ``access_type_sku``)
# exactly as GitHub reports it: Haskap keeps those words and never maps them to a ladder of its
# own (``account_facts``). ``account.getAllUsers`` and ``gitHubToken`` parameters are never
# used: an answer that could carry a credential is not asked for, and of an account record
# only the named fields of an OAuth user (``type`` "user", whose token the CLI keeps out of
# it) are read.
#
# In a local-only process (tests, the demo) the real CLI would reach GitHub, so it is refused;
# a stand-in script named by ``STANDIN_ENV`` runs instead (tests/support/copilot_standin.py).

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.paths import copilot_home, local_only
from harness.runtime import file_lock, run_control
from harness.runtime.language import kept
from harness.ui.words import saying

ROUTE = "copilot"
# The plan session's provider (harness.subscription.broker.PROVIDERS).
PROVIDER = "copilot"
STANDIN_ENV = "HASKAP_COPILOT_CLI"
# The port of the CLI's way out in its sandbox on Windows (``windows_way``).
PROXY_PORT = 3128
STANDIN_PREFIX = "HASKAP_COPILOT_STANDIN_"
# The SDK protocol versions this reader speaks (the SDK's own MIN..SDK_PROTOCOL_VERSION).
PROTOCOL = (2, 3)
TIMEOUT_S = 30.0
DOCS_URL = "https://docs.github.com/en/copilot/how-tos/copilot-cli"
# The settings Haskap writes at every start (``copilot help config``): the sign-in kept in its
# own folder (no keyring reaches its sandbox), no updates, no history sync to the account, no
# banner. Everything else it runs with is on its command line.
SETTINGS = {"storeTokenPlaintext": True, "autoUpdate": False, "remoteExport": False,
            "banner": "never"}
# What would add instructions, tools, hooks, skills, plugins or servers of its own to what
# Haskap gives it: removed from its configuration folder at every start.
OWN_FILES_REMOVED = ("mcp-config.json", "copilot-instructions.md", "instructions", "skills",
                     "hooks", "installed-plugins", "plugins", "permissions-config.json",
                     "providers.json")
# The fields of the account's Copilot record Haskap keeps: the plan in GitHub's own words, its
# billing kind and reset date. Nothing else of it is read.
USER_FIELDS = ("copilot_plan", "access_type_sku", "token_based_billing", "quota_reset_date_utc",
               "chat_enabled")


class Unavailable(RuntimeError):
    pass


# ------------------------------------------------------------------ where things are

# Returns: The CLI's configuration folder (its COPILOT_HOME).
def config_home() -> Path:
    return copilot_home() / "config"


# Returns: The empty folder its sessions run in (nothing of the person's is there).
def work_dir() -> Path:
    return copilot_home() / "work"


# Returns: The custom agents folder the CLI reads (``agents/`` in its COPILOT_HOME).
def agents_dir() -> Path:
    return config_home() / "agents"


# Returns: The pinned version (config/toolchains.yaml).
def pinned_version() -> str:
    from harness.runtime import toolchains

    return str((toolchains.declared().get("copilot") or {}).get("version") or "")


# Returns: The stand-in script named by ``STANDIN_ENV``, or None.
# Errors: Unavailable when it is set outside a local-only process.
def _standin() -> Path | None:
    raw = os.environ.get(STANDIN_ENV, "")
    if not raw:
        return None
    if not local_only():
        raise Unavailable("a stand-in GitHub Copilot CLI is only used in a local-only process")
    return Path(raw).resolve()


# Returns: What would run: the pinned CLI ({version, home, binary}), or a stand-in in a
#   local-only process ({version, standin, script}); None when neither is there.
def installed() -> dict | None:
    s = _standin()
    if s is not None:
        return {"version": pinned_version(), "standin": True, "script": s}
    from harness.runtime import toolchains

    found = toolchains.copilot()
    return {**found, "standin": False} if found else None


# Returns: Whether the CLI (or a stand-in) is simply not installed here, where it could be.
def missing() -> bool:
    if sys.platform == "darwin":
        return False
    try:
        return installed() is None
    except Unavailable:
        return False


# Returns: Why the CLI cannot run here, or "": not installed, not the pinned build (its binary's
#   sha256), not this platform, or the real CLI in a local-only process.
def refusal() -> str:
    if sys.platform == "darwin":
        return kept(saying("GitHub Copilot is not built for macOS in Haskap yet"))
    try:
        found = installed()
    except Unavailable as exc:
        return str(exc)
    if found is None:
        return kept(saying("GitHub Copilot needs the GitHub Copilot CLI {version} on this "
                           "computer; run ./setup.sh install copilot", version=pinned_version()))
    if found.get("standin"):
        return ""
    if local_only():
        return kept(saying("this instance only reaches local stand-ins, and no stand-in GitHub "
                           "Copilot CLI is set"))
    from harness.runtime import toolchains

    check = toolchains.verify_binary("copilot")
    if check is not None and check["ok"] is False:
        return kept(saying("the installed GitHub Copilot CLI is not the pinned build (its sha256 "
                           "differs); run ./setup.sh install copilot"))
    return ""


# ------------------------------------------------------------------ its folder and process

# Makes Haskap's folders for the CLI (0700) and writes its settings; removes what would add
#   to Haskap's configuration (``OWN_FILES_REMOVED``). The sign-in (``config.json``) and the
#   sessions are left as they are.
# Returns: The configuration folder.
def prepare_home() -> Path:

    root = copilot_home()
    for d in (root, config_home(), work_dir(), agents_dir(), root / "home", root / "cache"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for name in OWN_FILES_REMOVED:
        p = config_home() / name
        if p.is_dir() and not p.is_symlink():
            file_lock.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    settings = config_home() / "settings.json"
    tmp = settings.with_name(".settings.json.tmp")
    tmp.write_text(json.dumps(SETTINGS, indent=1) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    file_lock.replace(tmp, settings)
    return config_home()


# Returns: The CLI's whole environment: its folders, updates, plugins, telemetry and the
#   login-shell read off, no credential, proxy or configuration of the person's. In a
#   local-only process the stand-in's variables pass and every request past 127.0.0.1 goes to
#   a proxy that is not there.
def env(**extra: str) -> dict[str, str]:
    root = copilot_home()
    path = "/usr/local/bin:/usr/bin:/bin"
    if sys.platform == "win32":
        # Windows' own System32, never a person's PATH.
        path = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32")
    out = {"PATH": path, "HOME": str(root / "home"),
           "COPILOT_HOME": str(config_home()), "COPILOT_CACHE_HOME": str(root / "cache"),
           "XDG_CACHE_HOME": str(root / "cache"), "XDG_CONFIG_HOME": str(root / "home"),
           "COPILOT_AUTO_UPDATE": "false", "COPILOT_PLUGIN_DIR_ONLY": "true",
           "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_DISABLE_DESKTOP_NOTIFICATIONS": "1",
           "NO_COLOR": "1", "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(name):
            out[name] = os.environ[name]
    if local_only():
        if os.environ.get(STANDIN_ENV):
            out.update({k: v for k, v in os.environ.items() if k.startswith(STANDIN_PREFIX)})
        out.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                   ALL_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost")
    elif sys.platform == "win32":
        # Its way out on Windows: the gate's forwarder in its sandbox (``windows_way``).
        proxy = f"http://127.0.0.1:{PROXY_PORT}"
        out.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, NO_PROXY="127.0.0.1,localhost")
    from harness.runtime.run_env import subprocess_env

    return subprocess_env({**out, **extra}, harness_tools=False)


# Returns: The system ``python3`` (for the stand-in and Haskap's MCP bridge in the sandbox).
# Errors: Unavailable when there is none.
def system_python() -> str:
    if sys.platform == "win32":
        # Haskap's own interpreter: the Windows jail grants its folder (and a virtual
        # environment's pyvenv.cfg and base interpreter) read to the container.
        return sys.executable
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise Unavailable("no system python3 for Haskap's MCP bridge (/usr/bin/python3)")


# Returns: (the command that runs the CLI, or its stand-in, with ``args``; the paths it needs
#   read-only in the sandbox).
# Errors: Unavailable when it cannot run here (``refusal``).
def cli_argv(*args: str) -> tuple[list[str], list[Path]]:
    why = refusal()
    if why:
        raise Unavailable(why)
    found = installed()
    assert found is not None
    if found.get("standin"):
        script = Path(found["script"])
        ro = [script.parent]
        # The stand-in's account and switches (tests), read where the test keeps them.
        for name in (STANDIN_PREFIX + "WORLD", STANDIN_PREFIX + "SWITCHES"):
            raw = os.environ.get(name, "")
            if raw:
                where = Path(raw) if name.endswith("SWITCHES") else Path(raw).parent
                where.mkdir(parents=True, exist_ok=True)
                ro.append(where)
        return [system_python(), "-I", str(script), *args], ro
    return [str(found["binary"]), *args], [Path(found["home"])]


# GitHub's hosts the CLI reaches on Windows, whose sandbox has no network of its own: through an
#   allow-list gate (``_github_gate``), on 443. GitHub's sign-in and API, and Copilot's API for
#   each plan with the hosts its token names beside it.
HOSTS = ("github.com", "api.github.com", "api.githubcopilot.com",
         "api.individual.githubcopilot.com", "api.business.githubcopilot.com",
         "api.enterprise.githubcopilot.com", "copilot-proxy.githubusercontent.com",
         "origin-tracker.githubusercontent.com")
# This process's gate to HOSTS, once made, and its lock.
_GATE: list = []
_GATE_LOCK = threading.Lock()


# Returns: This process's allow-list gate to HOSTS, made at its first use and closed when the
#   process ends; one for every CLI started on Windows. Its TLS passes through untouched.
# Errors: OSError when its socket cannot be made.
def _github_gate():
    with _GATE_LOCK:
        if not _GATE:
            import atexit

            from harness.subscription import zai_gate

            gate = zai_gate.Gate(HOSTS)
            atexit.register(gate.close)
            _GATE.append(gate)
        return _GATE[0]


# Returns: The CLI's way out on Windows (a jail.Forward to ``_github_gate``, a proxy at
#   127.0.0.1:PROXY_PORT in its sandbox); None elsewhere, where it shares the host's network,
#   and in a local-only process, which reaches no host.
def windows_way():
    if sys.platform != "win32" or local_only():
        return None
    from harness.runtime import jail
    from harness.subscription import claude_code as cc

    return jail.Forward(socket=Path(_github_gate().path), forwarder=cc.FORWARD,
                        port=PROXY_PORT, python=system_python())


# Returns: ``workspace`` (the folder the session's tools work in) as the folder the CLI runs in, or
#   None where it cannot be one (``shown_folder.place``). The CLI tells the model its working
#   directory in every request, beside any custom agent's instructions; run in its own ``work``
#   folder it named that one, and a model made its work there. So it runs in an empty folder at the
#   workspace's path inside its sandbox: nothing of the workspace is there.
def placeholder_dir(workspace) -> Path | None:
    from harness.subscription import shown_folder

    try:
        found = installed() or {}
    except Unavailable:
        found = {}
    return shown_folder.place(workspace, [copilot_home(),
                                          *([found["home"]] if found.get("home") else [])])


# Returns: ``argv`` in a bubblewrap sandbox of its own: an empty home, the host's system places
#   read-only, ``ro`` read-only, Haskap's folder for the CLI and ``sockets`` read-write, run in
#   ``workdir``, or in an empty folder at ``workspace``'s path (``placeholder_dir``). It shares
#   the network (it signs in and calls GitHub) and dies with its parent; on Windows its one way
#   out is the gate to GitHub's HOSTS (``windows_way``), and the folders above its places are
#   listed (JailSpec.ways_down): its module loader looks at each of them.
# Errors: Unavailable without bwrap; through ``confine_check.jailed``.
def jail_argv(argv: list[str], *, ro: list[Path], workdir: Path | None = None,
              sockets: list[Path] = (), workspace=None) -> list[str]:
    from harness.runtime import jail

    root = copilot_home()
    shown = placeholder_dir(workspace) if workspace else None
    # (First, so what the CLI needs is still there when it lies in that folder.)
    mounts = [*([jail.tmpfs(shown)] if shown is not None else []),
              *(jail.ro(p) for p in ro), jail.rw(root), jail.setenv("HOME", root / "home"),
              *(jail.rw(s) for s in sockets)]
    return jail.argv(jail.JailSpec(chdir=Path(shown or workdir or work_dir()),
                                   mounts=tuple(mounts),
                                   forward=windows_way(), ways_down=True),
                     argv, missing=Unavailable("bubblewrap (bwrap) is not installed, so the "
                                               "GitHub Copilot CLI cannot be kept in a sandbox "
                                               "of its own; not starting it"))


# Returns: The sandboxed command for the CLI with ``args`` (``cli_argv`` in ``jail_argv``).
# Errors: Unavailable.
def command(*args: str, workdir: Path | None = None, sockets: list[Path] = (),
            ro: list[Path] = (), workspace=None) -> list[str]:
    argv, need = cli_argv(*args)
    return jail_argv(argv, ro=[*need, *ro], workdir=workdir, sockets=sockets, workspace=workspace)


# ------------------------------------------------------------------ the SDK server

# One ``copilot --headless --stdio`` process, spoken to as GitHub's Copilot SDK does
# (Content-Length framed JSON-RPC 2.0), for reads only: ``start``, ``call``, ``close``. A
# request the server makes of Haskap is refused (method not found); a notification is ignored.
class Headless:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._next = 0
        self._inbox: queue.Queue = queue.Queue()
        self.version = ""
        self.protocol = 0

    # Starts the server and checks its protocol version (``connect``, as the SDK does).
    # Errors: Unavailable when it cannot start or speaks another protocol.
    def start(self) -> Headless:
        from harness.runtime.run_env import subprocess_env

        prepare_home()
        argv = command("--headless", "--stdio", "--no-auto-update", "--log-level", "error")
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL,
                                         env=subprocess_env(env(), harness_tools=False),
                                         cwd=str(work_dir()), start_new_session=True)
        except OSError as exc:
            raise Unavailable(f"the GitHub Copilot CLI did not start: {exc}") from exc
        threading.Thread(target=self._reader, daemon=True).start()
        try:
            got = self.call("connect", {"supportedTaskKinds": ["agent"]})
        except RpcError as exc:
            self.close()
            raise Unavailable(f"the GitHub Copilot CLI did not answer as expected: {exc}") from exc
        self.protocol = int((got or {}).get("protocolVersion") or 0)
        self.version = str((got or {}).get("version") or "")
        if not PROTOCOL[0] <= self.protocol <= PROTOCOL[1]:
            self.close()
            raise Unavailable(f"the GitHub Copilot CLI speaks protocol {self.protocol}, which "
                              f"Haskap does not ({PROTOCOL[0]}-{PROTOCOL[1]})")
        return self

    def _send(self, msg: dict) -> None:
        body = json.dumps(msg).encode()
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    # Reads the server's messages into ``_inbox`` until it ends (None marks the end, an
    # RpcError a bad frame).
    def _reader(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        out = self.proc.stdout
        try:
            while True:
                length = None
                while True:
                    line = out.readline()
                    if not line:
                        self._inbox.put(None)
                        return
                    text = line.decode("ascii", "replace").strip()
                    if not text and length is not None:
                        break
                    name, _, value = text.partition(":")
                    if name.strip().lower() == "content-length":
                        length = int(value.strip())
                body = out.read(length)
                msg = json.loads(body)
                self._inbox.put(msg if isinstance(msg, dict) else {})
        except (ValueError, OSError) as exc:
            self._inbox.put(RpcError("frame", {"message": f"a bad answer ({type(exc).__name__})"}))

    # Returns: The next message from the server, or None when nothing came by ``deadline``.
    # Errors: RpcError when the server ended or framed a message wrongly.
    def _read(self, deadline: float) -> dict | None:
        try:
            msg = self._inbox.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            return None
        if msg is None:
            self._inbox.put(None)
            raise RpcError("exit", {"message": "the GitHub Copilot CLI ended"})
        if isinstance(msg, RpcError):
            raise msg
        return msg

    # Calls ``method`` and returns its result.
    # Errors: RpcError for an error answer, no answer in ``timeout`` or the server ending.
    def call(self, method: str, params: dict, timeout: float = TIMEOUT_S):
        self._next += 1
        rid = self._next
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except OSError as exc:
            raise RpcError(method, {"message": f"the GitHub Copilot CLI ended ({exc})"}) from exc
        deadline = time.monotonic() + timeout
        while True:
            msg = self._read(deadline)
            if msg is None:
                raise RpcError(method, {"message": "no answer in time"})
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    err = msg["error"] if isinstance(msg["error"], dict) else {}
                    raise RpcError(method, {"message": str(err.get("message") or "")[:400],
                                            "code": err.get("code")})
                return msg.get("result")
            if "method" in msg and "id" in msg:
                # A request of the server's (a permission, a credential, a decision): Haskap
                # answers none of them here.
                with contextlib.suppress(OSError):
                    self._send({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32601, "message": "not offered by Haskap"}})

    # Ends the server (its process group), waiting briefly.
    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        with contextlib.suppress(OSError):
            p.stdin.close()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError, ProcessLookupError):
                run_control.signal_popen_group(p, signal.SIGTERM)
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError, ProcessLookupError):
                    run_control.signal_popen_group(p, run_control.KILL)
                p.wait(timeout=3)

    def __enter__(self) -> Headless:  # noqa: PYI034 - starts the server, then is self
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()


class RpcError(RuntimeError):
    # Keeps ``method`` and ``error``; the message names both.
    def __init__(self, method: str, error: dict):
        super().__init__(f"{method}: {error.get('message') or error}")
        self.method, self.error = method, error


# ------------------------------------------------------------------ what it reports

# Returns: Whether an error from the server says no account is signed in.
def unauthenticated(exc: Exception) -> bool:
    text = str(exc).lower()
    return "not authenticated" in text or "authenticate first" in text or "no authentication" in text


# Returns: Of an ``account.getCurrentAuth`` answer, only what Haskap keeps: {"signed_in",
#   "login", "host", "kind", and USER_FIELDS of the Copilot record as strings or booleans}. An
#   account that is not an OAuth user of the CLI's own sign-in (an environment token, gh's) is
#   {"signed_in": True, "kind": "other"} and nothing of it is read.
def account_facts(answer) -> dict:
    info = (answer or {}).get("authInfo") if isinstance(answer, dict) else None
    if not isinstance(info, dict):
        return {"signed_in": False}
    kind = info.get("type")
    if kind != "user":
        return {"signed_in": True, "kind": "other"}
    out: dict = {"signed_in": True, "kind": "user",
                 "login": str(info.get("login") or "")[:80],
                 "host": str(info.get("host") or "")[:120]}
    user = info.get("copilotUser") if isinstance(info.get("copilotUser"), dict) else {}
    for k in USER_FIELDS:
        v = user.get(k)
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, str) and v:
            out[k] = v[:80]
    return out


# Returns: The models of a ``models.list`` answer as rows, in the client's order, without
#   those its policy turns off for the account: {"id", "name", "vendor", "vision", "tools",
#   "context", "max_output", "max_prompt", "efforts", "default_effort", "multiplier",
#   "category"} (absent facts left out).
def model_rows(answer) -> list[dict]:
    items = (answer or {}).get("models") if isinstance(answer, dict) else None
    rows = []
    for m in items if isinstance(items, list) else []:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
            continue
        state = ((m.get("policy") or {}).get("state") if isinstance(m.get("policy"), dict)
                 else None)
        if state == "disabled":
            continue
        caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
        sup = caps.get("supports") if isinstance(caps.get("supports"), dict) else {}
        lim = caps.get("limits") if isinstance(caps.get("limits"), dict) else {}
        row: dict = {"id": m["id"][:120], "name": str(m.get("name") or m["id"])[:120]}
        if isinstance(m.get("vendor"), str):
            row["vendor"] = m["vendor"][:60]
        for key, name in (("vision", "vision"), ("toolCalls", "tools")):
            if isinstance(sup.get(key), bool):
                row[name] = sup[key]
        for key, name in (("max_context_window_tokens", "context"),
                          ("max_output_tokens", "max_output"), ("max_prompt_tokens", "max_prompt")):
            v = lim.get(key)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                row[name] = v
        efforts = [str(e) for e in m.get("supportedReasoningEfforts") or [] if isinstance(e, str)]
        if efforts:
            row["efforts"] = efforts
            row["default_effort"] = str(m.get("defaultReasoningEffort") or "")
        bill = m.get("billing") if isinstance(m.get("billing"), dict) else {}
        if isinstance(bill.get("multiplier"), (int, float)) and not isinstance(bill.get("multiplier"), bool):
            row["multiplier"] = bill["multiplier"]
        if isinstance(m.get("modelPickerCategory"), str):
            row["category"] = m["modelPickerCategory"][:40]
        if state == "unconfigured":
            row["needs_enabling"] = True
        rows.append(row)
    return rows


# Returns: The quota snapshots of an ``account.getQuota`` answer, by type ("premium_interactions",
#   "chat", "completions", ...): {"entitlement", "used", "remaining_percent", "unlimited",
#   "overage", "overage_allowed", "reset"} each, as the client reported them.
def quota_rows(answer) -> dict:
    snaps = (answer or {}).get("quotaSnapshots") if isinstance(answer, dict) else None
    out = {}
    for k, v in (snaps or {}).items() if isinstance(snaps, dict) else ():
        if not isinstance(v, dict):
            continue
        out[str(k)[:60]] = {
            "entitlement": _num(v.get("entitlementRequests")),
            "used": _num(v.get("usedRequests")),
            "remaining_percent": _num(v.get("remainingPercentage")),
            "unlimited": bool(v.get("isUnlimitedEntitlement")),
            "overage": _num(v.get("overage")),
            "overage_allowed": bool(v.get("overageAllowedWithExhaustedQuota")),
            "reset": str(v.get("resetDate") or "")[:40]}
    return out


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# Reads what the signed-in account is now, from the CLI's own SDK server: the account
#   (``account_facts``), its models (``model_rows``) and its usage (``quota_rows``). Nothing is
#   sent to a model.
# Returns: {"account", "models", "quota", "version"}; "account" is {"signed_in": False} (and
#   nothing else is read) when the CLI holds no sign-in.
# Errors: Unavailable when the CLI cannot run here; RpcError for another failure.
def read_account(*, models: bool = True, quota: bool = True) -> dict:
    with Headless() as h:
        try:
            acc = account_facts(h.call("account.getCurrentAuth", {}))
        except RpcError as exc:
            if unauthenticated(exc):
                return {"account": {"signed_in": False}, "models": [], "quota": {},
                        "version": h.version}
            raise
        if not acc.get("signed_in"):
            return {"account": acc, "models": [], "quota": {}, "version": h.version}
        rows = model_rows(h.call("models.list", {})) if models else []
        q: dict = {}
        if quota:
            try:
                q = quota_rows(h.call("account.getQuota", {}))
            except RpcError:
                q = {}
        return {"account": acc, "models": rows, "quota": q, "version": h.version}


# Signs the CLI's account out, as its SDK server does it (``account.logout``: the credential it
#   keeps is discarded by the CLI itself).
# Errors: Unavailable; RpcError.
def logout() -> None:
    with Headless() as h:
        h.call("account.logout", {})


# Serialises sign-in, reads and sign-out of the one configuration folder.
LOCK = threading.RLock()
