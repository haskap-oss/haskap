#!/usr/bin/python3 -I
# adapters/_shared/injail/nested_codex.py
# Purpose: The `codex` command a skill pack's scripts start inside its host's jail (Trail of
#   Bits' second-opinion runs `codex exec` for an independent review; academic-research-
#   skills' citation transport runs `codex login status` and `codex app-server`): the pinned
#   Codex (HASKAP_NESTED_CODEX, bound read-only by the broker for a pack whose manifest names
#   "codex" in pack.clients), started under the same controls as Haskap's own Codex entry
#   (adapters/codex_adapter/runner.py):
#   * no user config: a CODEX_HOME and HOME of its own, made fresh for each start in the
#     jail's TMPDIR, holding only a placeholder sign-in (``placeholder_auth``: no token, no
#     secret) so `codex login status` reports how the run reaches OpenAI's models, "Logged in
#     using ChatGPT" on the ChatGPT plan, an API key's line on a key; `codex exec` also gets
#     --ignore-user-config and --ignore-rules, and whatever CODEX_HOME its caller names is
#     never read;
#   * its model requests through Haskap's proxy on a grant of the run (the pack's "openai"
#     tool route: its key in the variable named by HASKAP_NESTED_CODEX_ROUTE, the provider's
#     address and the rest of its settings in HASKAP_NESTED_CODEX_CONFIG, written by the
#     broker): on the ChatGPT plan answered by the plan's own client, re-hosted
#     (ToolRoute.plan), else on the person's OpenAI key connection; never the host's sign-in;
#   * every shell command checked first by Haskap's PreToolUse hook (on the run's risk
#     socket), its hooks run without asking for trust, the features Haskap's Codex entry turns
#     off off, its own sub-agents off and HASKAP_NESTED_DEPTH set in its shells, so neither
#     it nor a command it runs can start another nested client;
#   * web search: its provider's own (a caller's `-c web_search=...`) goes through Haskap's
#     proxy, which records and counts each search on the run's grant or refuses it; Haskap's
#     recorded search and fetch are given as MCP tools when the run holds a search grant
#     (HASKAP_SEARCH_URL, HASKAP_FETCH_URL, HASKAP_SEARCH_TOKEN, as adapters/_shared/
#     web_tool.py gives them).
#   Only these uses are taken: `codex --version` and `--help`; `codex login status`;
#   `codex exec` with the options a caller needs (its prompt, model, effort, sandbox, output
#   file and schema, images, working folder); `codex app-server` on stdio, through a relay
#   that passes the requests a client needs to start a thread and run its turns and refuses
#   every other (sign-in, configuration writes, plugins, commands run outside the model's
#   shell...), adding the hook-trust bypass to each thread it starts. A `-c` setting is taken
#   only when it chooses the model or its effort, the provider's web search, or turns
#   something off, and never one of Haskap's controls (PROTECTED); Haskap's own settings are
#   given after a caller's, so they win.
#   On Windows its hook is the line PowerShell runs (HASKAP_NESTED_HOOK, which the broker writes
#   with its settings), its grant and Haskap's tools' values kept out of what it starts by the
#   jail's launcher too (HASKAP_CLIENT_PROGRAM, harness.runtime.windows_private); Haskap's web
#   tools are served to it over HTTP by the Codex entry's shim (HASKAP_NESTED_CODEX_MCP: the
#   folder the broker copies it into), as Codex starts no stdio MCP server in Windows' sandbox;
#   this process, which holds the grant, is closed to the jail's other programs first
#   (confine.protect_process), and Codex is started and waited for (Windows has no exec), its
#   status this one's. A caller that starts it with a bare environment has Haskap's settings
#   (and Windows' own variables) taken from the nearest process above it that holds them, past
#   the launcher programs between, as a Linux caller's come from its /proc environ.
# Used by: harness.entries.broker (a link to this file named `codex`, first on the host's
#   PATH, for a pack with pack.clients ["codex"]; on Windows a program of that name that runs
#   it); ``placeholder_auth`` by the broker for the read-only placeholder home it names as
#   CODEX_HOME. Standard library only.

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
WINDOWS = sys.platform == "win32"
# On Windows: Windows' own variables a program there needs, kept beside the rest; the folder
# holding the Codex entry's HTTP shim for its MCP servers (with the bridge it runs), the
# interpreter that runs it, and the variable holding the token Codex sends them
# (adapters/codex_adapter/runner.py MCP_TOKEN_ENV).
WINDOWS_KEEP = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")
MCP_ENV = "HASKAP_NESTED_CODEX_MCP"
PYTHON_ENV = "HASKAP_NESTED_PYTHON"
MCP_SHIM = "codex_mcp_stdio_http.py"
MCP_TOKEN_ENV = "HASKAP_MCP_TOKEN"
# Its MCP servers served over HTTP on Windows ({name: the shim's spec of it}), by
# _haskap_settings, for _served.
_SERVED: dict[str, dict] = {}
# The `-c` settings a caller may give with any value: the model, its effort and the like, and
# the provider's own web search (which Haskap's proxy records or refuses).
TAKEN = frozenset({"model", "model_reasoning_effort", "model_reasoning_summary",
                   "model_verbosity", "model_supports_reasoning_summaries", "service_tier",
                   "web_search", "tools.web_search", "hide_agent_reasoning",
                   "show_raw_agent_reasoning", "model_context_window",
                   "model_auto_compact_token_limit"})
# Settings that are Haskap's controls (or would point it elsewhere): never a caller's,
# whatever the value, even one that turns something off (an empty hooks list would turn off
# Haskap's command check).
PROTECTED = ("hooks", "features.hooks", "model_provider", "model_providers", "mcp_servers",
             "shell_environment_policy", "project_root_markers", "projects", "profile",
             "profiles", "chatgpt_base_url", "openai_base_url", "experimental", "notify",
             "otel", "zsh_path", "model_catalog_json", "bypass_hook_trust",
             "sandbox_workspace_write", "permissions", "marketplaces",
             "cli_auth_credentials_store", "forced_login_method", "forced_chatgpt_workspace_id",
             "environments")
# Values that turn a setting off.
_OFF = ("false", '"disabled"', "'disabled'", '"none"', "'none'", "[]", "{}")
# `codex exec` options taken: those that take a value, and those that do not.
EXEC_VALUED = {"-m", "--model", "-C", "--cd", "-o", "--output-last-message",
               "--output-schema", "-s", "--sandbox", "-i", "--image", "--add-dir", "--color",
               "-c", "--config"}
EXEC_FLAGS = {"--ephemeral", "--json", "--skip-git-repo-check", "--strict-config",
              "--dangerously-bypass-approvals-and-sandbox", "--full-auto"}
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
# `codex exec` subcommands not taken (a first positional argument that names one).
EXEC_SUBCOMMANDS = ("resume", "review", "fork", "help")
# The app-server requests a client may send (and its one notification); every other is
# refused with a JSON-RPC error.
APP_METHODS = frozenset({"initialize", "initialized", "thread/start", "turn/start",
                         "turn/interrupt", "turn/steer", "thread/unsubscribe", "thread/read",
                         "model/list", "account/read", "experimentalFeature/list",
                         "collaborationMode/list"})
WEB_SERVER = "haskap-web"


# Returns: The placeholder sign-in a nested Codex's home holds for ``account`` ("chatgpt" on
#   the ChatGPT plan, else "apikey"): Codex's own auth.json shape, holding no token and no
#   secret (a ChatGPT one's tokens are unsigned placeholders, never sent anywhere: its model
#   requests go to Haskap's provider with the run's grant), so that `codex login status`
#   reports the way the run reaches OpenAI's models.
def placeholder_auth(account: str) -> dict:
    if account != "chatgpt":
        return {"auth_mode": "apikey", "OPENAI_API_KEY": "haskap-run-grant"}

    def jwt(claims: dict) -> str:
        part = [base64.urlsafe_b64encode(json.dumps(x).encode()).rstrip(b"=").decode()
                for x in ({"alg": "none", "typ": "JWT"}, claims)]
        return f"{part[0]}.{part[1]}.haskap-placeholder"

    auth = {"https://api.openai.com/auth": {"chatgpt_account_id": "haskap-run"}}
    return {"auth_mode": "chatgpt", "OPENAI_API_KEY": None,
            "tokens": {"id_token": jwt(auth), "access_token": jwt({**auth, "exp": 4102444800}),
                       "refresh_token": "haskap-placeholder", "account_id": "haskap-run"},
            "last_refresh": "2026-11-21T00:00:00Z"}


# Returns: Why ``setting`` (a `-c` key=value) is refused, or "".
def setting_refusal(setting: str) -> str:
    key, eq, value = setting.partition("=")
    key, value = key.strip(), value.strip()
    if not eq or not key:
        return f"-c {setting!r} is not key=value"
    if any(key == p or key.startswith(p + ".") for p in PROTECTED):
        return f"-c {key} is one of Haskap's controls for this run"
    if key in TAKEN or value in _OFF:
        return ""
    return (f"-c {key} is not a setting Haskap's nested Codex takes (only the model, its "
            "effort, the provider's web search, or turning something off)")


# Returns: Why the thread or turn setting ``key`` = ``value`` (an app-server request's
#   ``config``) is refused, or "".
def _config_refusal(key: str, value) -> str:
    off = value is False or value is None or value == [] or value == {}
    return setting_refusal(f"{key}={'false' if off else json.dumps(value)}")


# Returns: (the -c settings Haskap gives before a caller's, those it gives after them), from
#   HASKAP_NESTED_CODEX_CONFIG, with Haskap's web tools when the run holds a search grant.
def _haskap_settings() -> tuple[list[str], list[str]]:
    try:
        given = json.loads(os.environ.get("HASKAP_NESTED_CODEX_CONFIG") or "{}")
    except ValueError:
        given = {}
    before = [str(s) for s in given.get("before") or []]
    after = [str(s) for s in given.get("after") or []]
    token = os.environ.get("HASKAP_SEARCH_TOKEN", "")
    fetch = os.environ.get("HASKAP_FETCH_URL", "")
    if token and fetch:
        search = os.environ.get("HASKAP_SEARCH_URL", "")
        env = {"HASKAP_FETCH_URL": fetch, "HASKAP_SEARCH_TOKEN": token,
               **({"HASKAP_SEARCH_URL": search} if search else {})}
        tools = ["fetch", *(["search"] if search else [])]
        k = f"mcp_servers.{WEB_SERVER}"
        if WINDOWS:
            # Served over HTTP by the shim (_served), its values in variables of their own.
            port = _free_port()
            holders = {e: f"HASKAP_MCP_0_{i}" for i, e in enumerate(sorted(env))}
            _SERVED[WEB_SERVER] = {
                "port": port, "command": os.environ.get(PYTHON_ENV) or sys.executable,
                "args": ["-I", os.path.join(HERE, "haskap_web_mcp.py")], "cwd": HERE,
                "env": holders, "pass": [], "values": {holders[e]: v for e, v in env.items()}}
            after += [f"{k}.url={_toml(f'http://127.0.0.1:{port}/mcp')}",
                      f"{k}.bearer_token_env_var={_toml(MCP_TOKEN_ENV)}"]
        else:
            after += [f"{k}.command={_toml('/usr/bin/python3')}",
                      f"{k}.args={_toml_list(['-I', os.path.join(HERE, 'haskap_web_mcp.py')])}",
                      *(f"{k}.env.{e}={_toml(v)}" for e, v in sorted(env.items()))]
        after += [f"{k}.required=true", f"{k}.enabled_tools={_toml_list(tools)}",
                  *(f'{k}.tools.{t}.approval_mode="approve"' for t in tools)]
    if WINDOWS:
        # (What it starts holds none of its key, its tools' values or their token.)
        _base, key_var = _route()
        after.append("shell_environment_policy.exclude="
                     + _toml_list([key_var, "HASKAP_MCP_*", MCP_TOKEN_ENV]))
    return before, after


# Returns: The variables of the pack's openai tool route (base address, key), ("", "") for none.
def _route() -> tuple[str, str]:
    try:
        base, key = json.loads(os.environ.get("HASKAP_NESTED_CODEX_ROUTE") or "[]")
    except ValueError:
        return "", ""
    return str(base), str(key)


# Returns: A port of this computer's loopback no program listens on now.
def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Returns: ``cmd`` as it starts on Windows with its MCP servers served over HTTP (_SERVED): the
#   Codex entry's shim, its spec written in the run's ``home``, starting ``cmd`` after them;
#   ``env`` given the servers' values and their token. ``cmd`` itself without any.
def _served(cmd: list[str], home: str, env: dict) -> list[str]:
    if not _SERVED:
        return cmd
    import secrets

    folder = os.environ.get(MCP_ENV, "")
    if not folder or not os.path.isfile(os.path.join(folder, MCP_SHIM)):
        sys.stderr.write("codex: Haskap's web tools cannot be served to this Codex here\n")
        raise SystemExit(2)
    servers = {}
    for name, s in _SERVED.items():
        env.update(s["values"])
        servers[name] = {k: v for k, v in s.items() if k != "values"}
    spec = os.path.join(home, "mcp-servers.json")
    with open(spec, "w", encoding="utf-8") as fh:
        json.dump({"servers": servers, "drop": [_route()[1]]}, fh)
    env[MCP_TOKEN_ENV] = secrets.token_hex(32)
    python = os.environ.get(PYTHON_ENV) or sys.executable
    return [python, "-I", os.path.join(folder, MCP_SHIM), spec, "--", *cmd]


# Runs ``argv`` with ``env`` in this process's place (os.execve); on Windows, which has no exec,
# started and waited for, this process ending with its status.
def _run(argv: list[str], env: dict) -> None:
    if WINDOWS:
        raise SystemExit(subprocess.call(argv, env=env))
    os.execve(argv[0], argv, env)


def _toml(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _toml_list(items) -> str:
    return "[" + ", ".join(_toml(i) for i in items) + "]"


# Returns: (the global -c settings a caller gave before its subcommand, the subcommand, the
#   arguments after it, why they are refused or "").
def _split(argv: list[str]) -> tuple[list[str], str, list[str], str]:
    settings, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("-c", "--config"):
            if i + 1 >= len(argv):
                return [], "", [], f"{a} needs a value"
            settings.append(argv[i + 1])
            i += 2
        elif a.startswith("--config="):
            settings.append(a.split("=", 1)[1])
            i += 1
        elif a in ("--version", "-V", "--help", "-h"):
            return settings, a, argv[i + 1:], ""
        elif a.startswith("-"):
            return [], "", [], (f"{a} is not one Haskap's nested Codex takes (it runs under "
                                "the run's own controls)")
        else:
            return settings, a, argv[i + 1:], ""
    return settings, "", [], ""


# Returns: (the `codex exec` arguments to pass on, the -c settings among them, why they are
#   refused or "").
def _exec_args(argv: list[str]) -> tuple[list[str], list[str], str]:
    out, settings, i, positional = [], [], 0, False
    while i < len(argv):
        a = argv[i]
        key = a.split("=", 1)[0]
        if positional or a == "-" or not a.startswith("-"):
            if not positional and not out_has_prompt(out) and a in EXEC_SUBCOMMANDS:
                return [], [], f"codex exec {a} is not offered (only codex exec <prompt>)"
            out.append(a)
        elif a == "--":
            positional = True
            out.append(a)
        elif key in EXEC_VALUED:
            if "=" in a and a.startswith("--"):
                value = a.split("=", 1)[1]
            elif i + 1 < len(argv):
                value = argv[i + 1]
                i += 1
            else:
                return [], [], f"{a} needs a value"
            if key in ("-c", "--config"):
                settings.append(value)
            elif key in ("-s", "--sandbox") and value not in SANDBOXES:
                return [], [], f"--sandbox {value} is not one of Codex's sandboxes"
            else:
                out += [key, value]
        elif a in EXEC_FLAGS:
            out.append(a)
        else:
            return [], [], (f"{a} is not one Haskap's nested Codex takes (it runs under the "
                            "run's own controls)")
        i += 1
    return out, settings, ""


# Says whether ``out`` already holds a positional argument (the prompt).
def out_has_prompt(out: list[str]) -> bool:
    i = 0
    while i < len(out):
        if out[i] in EXEC_VALUED:
            i += 2
            continue
        if not out[i].startswith("-") or out[i] == "-":
            return True
        i += 1
    return False


# Returns: (its private home, the environment it runs with). Errors: SystemExit(2) when the
#   run holds no grant for OpenAI's models.
def _home_and_env() -> tuple[str, dict]:
    try:
        _base, key_var = json.loads(os.environ.get("HASKAP_NESTED_CODEX_ROUTE") or "[]")
    except ValueError:
        key_var = ""
    key = os.environ.get(key_var or "-", "")
    if not key:
        sys.stderr.write("codex: this run has no grant for OpenAI's models (connect an OpenAI "
                         "key, or run on the ChatGPT plan)\n")
        raise SystemExit(2)
    binary = os.environ.get("HASKAP_NESTED_CODEX", "")
    if WINDOWS:
        # A folder made private by Python's own mode names no AppContainer (confine's header).
        import confine

        home = confine.private_folder("nested-codex-", os.environ.get("TMPDIR") or None)
    else:
        home = tempfile.mkdtemp(prefix="nested-codex-", dir=os.environ.get("TMPDIR") or None)
    account = os.environ.get("HASKAP_NESTED_CODEX_ACCOUNT", "apikey")
    auth = placeholder_auth(account)
    if "last_refresh" in auth:
        auth["last_refresh"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    fd = os.open(os.path.join(home, "auth.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(auth, fh)
    keep = ("PATH", "LANG", "TERM", "TMPDIR", "HASKAP_RISK_SOCKET", "SSL_CERT_FILE",
            "NO_COLOR", "DISPLAY", *(WINDOWS_KEEP if WINDOWS else ()))
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({"HOME": home, "CODEX_HOME": home, key_var: key, "HASKAP_NESTED_DEPTH": "1",
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
    if WINDOWS:
        # The jail's launcher told which program's children hold none of its grants.
        env.update({"HASKAP_CLIENT_PROGRAM": binary, "HASKAP_CLIENT_ONLY": key_var})
    env.setdefault("LANG", "C.UTF-8")
    return home, env


def _binary() -> str:
    binary = os.environ.get("HASKAP_NESTED_CODEX", "")
    if not binary or not os.path.isfile(binary):
        sys.stderr.write("codex: Haskap's pinned Codex is not given to this run\n")
        raise SystemExit(127)
    return binary


# Haskap's own variables a caller that starts `codex` with a bare environment drops (ARS's
# citation transport passes only PATH, HOME, CODEX_HOME and the locale to `codex --version`,
# `codex login status` and `codex app-server`), taken from the process that started it, which
# has them: only these, and the route's key variable they name.
ADOPTED = ("HASKAP_NESTED_CODEX", "HASKAP_NESTED_CODEX_ROUTE", "HASKAP_NESTED_CODEX_ACCOUNT",
           "HASKAP_NESTED_CODEX_CONFIG", "HASKAP_NESTED_DEPTH", "HASKAP_RISK_SOCKET",
           "HASKAP_SEARCH_URL", "HASKAP_FETCH_URL", "HASKAP_SEARCH_TOKEN")


# Puts Haskap's own variables (ADOPTED, and the route's key) into this process's environment
# from its caller's when its caller started it without them (on Windows Windows' own,
# WINDOWS_KEEP, too: a program there may not start without them, and a bare caller drops
# them). Nothing else of the caller's is taken, and nothing already set is replaced.
def _adopt_parent_env() -> None:
    if os.environ.get("HASKAP_NESTED_CODEX"):
        return
    parent = _windows_caller_env() if WINDOWS else _parent_env()
    if not parent:
        return
    try:
        _base, key_var = json.loads(parent.get("HASKAP_NESTED_CODEX_ROUTE") or "[]")
    except ValueError:
        key_var = ""
    names = (*ADOPTED, *((key_var,) if key_var else ()), *(WINDOWS_KEEP if WINDOWS else ()))
    for name in names:
        if name in parent and name not in os.environ:
            os.environ[name] = parent[name]


# Returns: The environment of the process that started this one, from its /proc environ ({}
#   when it cannot be read).
def _parent_env() -> dict:
    try:
        with open(f"/proc/{os.getppid()}/environ", "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    return dict(item.split("=", 1) for item in raw.decode("utf-8", "replace").split("\0")
                if "=" in item)


# How many processes up the caller is looked for on Windows: there, Haskap's program named
# `codex` (harness.runtime.windows_launcher: its launcher, the Python running its command, and a
# virtual environment's python.exe before each Python, which starts the real one) stands between
# this process and the one that ran `codex`.
WINDOWS_ANCESTORS = 8
# In a 64-bit process (x64 and arm64 alike): where its PEB holds its process parameters, and
# where those hold its environment and that environment's size; the longest one read.
_PEB_PARAMETERS, _ENVIRONMENT, _ENVIRONMENT_SIZE = 0x20, 0x80, 0x3F0
_LONGEST_ENV = 1 << 22


# Returns: On Windows, the environment of the nearest process above this one that holds
#   Haskap's settings (HASKAP_NESTED_CODEX): the caller that ran `codex`, past the launcher
#   programs between, read as every process of the jail may read another's that is not closed
#   to it (harness.runtime.windows_private); {} when there is none, or one cannot be read.
def _windows_caller_env() -> dict:
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("exit_status", ctypes.c_long), ("peb", ctypes.c_void_p),
                    ("affinity", ctypes.c_size_t), ("priority", ctypes.c_long),
                    ("pid", ctypes.c_size_t), ("parent", ctypes.c_size_t)]

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
    except OSError:
        return {}
    kernel.OpenProcess.restype = w.HANDLE
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.ReadProcessMemory.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    nt.NtQueryInformationProcess.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG,
                                             ctypes.c_void_p]
    nt.NtQueryInformationProcess.restype = ctypes.c_long

    # Returns: ``size`` bytes of process ``handle``'s memory at ``where``. Errors: OSError.
    def read(handle, where: int, size: int) -> bytes:
        buf, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
        if not kernel.ReadProcessMemory(handle, ctypes.c_void_p(where), buf, size,
                                        ctypes.byref(got)) or got.value != size:
            raise ctypes.WinError(ctypes.get_last_error())
        return buf.raw

    pid = os.getppid()
    for _ in range(WINDOWS_ANCESTORS):
        if not pid:
            return {}
        # (PROCESS_QUERY_INFORMATION and PROCESS_VM_READ.)
        handle = kernel.OpenProcess(0x0400 | 0x0010, False, pid)
        if not handle:
            return {}
        try:
            info = Basic()
            if nt.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info),
                                            None) != 0 or not info.peb:
                return {}
            params = int.from_bytes(read(handle, info.peb + _PEB_PARAMETERS, 8), "little")
            where = int.from_bytes(read(handle, params + _ENVIRONMENT, 8), "little")
            size = int.from_bytes(read(handle, params + _ENVIRONMENT_SIZE, 8), "little")
            text = read(handle, where, min(size, _LONGEST_ENV)).decode(
                "utf-16-le", "replace") if where and size else ""
        except OSError:
            return {}
        finally:
            kernel.CloseHandle(handle)
        env = {}
        for item in text.split("\0\0", 1)[0].split("\0"):
            name, eq, value = item.partition("=")
            if eq and name:
                env.setdefault(name.upper() if name.upper() in WINDOWS_KEEP else name, value)
        if env.get("HASKAP_NESTED_CODEX"):
            return env
        pid = int(info.parent)
    return {}


def main(argv: list[str]) -> int:
    if WINDOWS:
        sys.path.insert(0, HERE)
        import confine

        if not confine.protect_process():
            sys.stderr.write("codex: Haskap could not close this process to the run's other "
                             "programs; nothing was run\n")
            return 65
    _adopt_parent_env()
    binary = _binary()
    if os.environ.get("HASKAP_NESTED_DEPTH"):
        sys.stderr.write("codex: a nested client may not start another\n")
        return 2
    caller, sub, rest, why = _split(argv)
    if why:
        sys.stderr.write(f"codex: {why}\n")
        return 2
    if sub in ("--version", "-V", "--help", "-h"):
        _run([binary, sub], {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
                             **{k: v for k, v in os.environ.items()
                                if WINDOWS and k.upper() in WINDOWS_KEEP}})
    if sub == "login":
        if rest != ["status"]:
            sys.stderr.write("codex: signing in is the run's: Haskap gives this Codex the "
                             "run's grant (only `codex login status` is offered)\n")
            return 2
        _home, env = _home_and_env()
        _run([binary, "login", "status"], env)
    if sub in ("exec", "e"):
        args, more, why = _exec_args(rest)
        settings = [*caller, *more]
        why = why or next((w for w in map(setting_refusal, settings) if w), "")
        if why:
            sys.stderr.write(f"codex: {why}\n")
            return 2
        home, env = _home_and_env()
        before, after = _haskap_settings()
        cmd = [binary, "exec", "--ignore-user-config", "--ignore-rules",
               "--dangerously-bypass-hook-trust", "--skip-git-repo-check"]
        for s in (*before, *settings, *after):
            cmd += ["-c", s]
        _run(_served([*cmd, *args], home, env), env)
    if sub == "app-server":
        if rest not in ([], ["--listen", "stdio://"], ["--listen=stdio://"], ["--stdio"]):
            sys.stderr.write("codex: Haskap's nested Codex offers `codex app-server` on stdio "
                             "only\n")
            return 2
        why = next((w for w in map(setting_refusal, caller) if w), "")
        if why:
            sys.stderr.write(f"codex: {why}\n")
            return 2
        home, env = _home_and_env()
        before, after = _haskap_settings()
        cmd = [binary]
        for s in (*before, *caller, *after):
            cmd += ["-c", s]
        return relay(_served([*cmd, "app-server"], home, env), env)
    sys.stderr.write(f"codex: codex {sub or '(interactive)'} is not offered here: only codex "
                     "exec, codex app-server, codex login status and --version\n")
    return 2


# Returns: The JSON-RPC error answering request ``msg`` that is refused (None for one that
#   passes), the request changed in place where Haskap adds to it (each thread it starts runs
#   its hooks without asking for trust).
def checked(msg) -> dict | None:
    if not isinstance(msg, dict) or "method" not in msg:
        return None     # an answer to the server's own request (an approval)
    method = msg.get("method")
    why = ""
    if method not in APP_METHODS:
        why = f"{method} is not offered by Haskap's nested Codex"
    else:
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if params.get("modelProvider") not in (None, "haskap"):
            why = "another model provider is not offered: this run's grant is its only one"
        elif params.get("environments"):
            why = "another environment is not offered: it runs in this sandbox"
        config = params.get("config")
        if not why and isinstance(config, dict):
            why = next((w for w in (_config_refusal(k, v) for k, v in config.items()) if w), "")
        if not why and method == "thread/start":
            params["config"] = {**(config if isinstance(config, dict) else {}),
                                "bypass_hook_trust": True}
            msg["params"] = params
    if not why:
        return None
    if "id" not in msg:
        return {}
    return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": why}}


# Runs ``cmd`` (the app-server) with ``env``, relaying this process's stdin to it line by line
#   (each request checked first: ``checked``) and its stdout back, one whole line at a time.
# Returns: Its exit status.
def relay(cmd: list[str], env: dict) -> int:
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    lock = threading.Lock()
    out = sys.stdout.buffer

    def write(line: bytes) -> None:
        with lock:
            out.write(line if line.endswith(b"\n") else line + b"\n")
            out.flush()

    def back() -> None:
        for line in proc.stdout:
            write(line)

    t = threading.Thread(target=back, daemon=True)
    t.start()
    try:
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                msg = None
            answer = checked(msg) if msg is not None else None
            if answer is None:
                proc.stdin.write((json.dumps(msg) + "\n").encode() if msg is not None
                                 else line)
                proc.stdin.flush()
            elif answer:
                write(json.dumps(answer).encode())
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
    code = proc.wait()
    t.join(timeout=10)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
