# harness/subscription/antigravity_cli.py
# Purpose: The pinned Antigravity CLI (Google's `agy`) as Haskap runs it: where it is, its own
#   folder, its settings, environment and sandbox, and what its own commands report of the
#   signed-in account (whether it is signed in, the model list, the usage), and its sign-out.
# Used by: harness.subscription (antigravity_signin, antigravity_runtime), harness.providers
#   (accounts, connections, client_models), tests/subscriptions/test_antigravity*.
#
# The CLI is Google's own program, run unmodified (config/toolchains.yaml ``antigravity``), in a
# bubblewrap sandbox of its own (``jail_argv``): the host's system places read-only, its program
# read-only, and only Haskap's folder for it (``paths.antigravity_home``) writable. Its HOME is
# ``home`` there, so its settings (``.gemini/antigravity-cli/settings.json``), its conversations
# and the sign-in it keeps itself are Haskap's folder's, never the person's own ``~/.gemini``. No
# system keyring reaches its sandbox, so ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE`` has it keep the
# credential in a file in its own folder, which Haskap never reads, copies or sends (the terms
# forbid "using entitlements or credentials (such as OAuth tokens) directly within third-party
# software ... outside the official Antigravity runtime": docs/models/providers-policy.md). Its
# environment is Haskap's (``env``): no Gemini or Google key, no Application Default Credentials,
# no proxy or configuration of the person's, updates off (``AGY_CLI_DISABLE_AUTO_UPDATE``), and
# its settings turn its telemetry off (``telemetryEnabled``), so only the sign-in made in it is used.
# Its sandbox has no network of its own: its one way out is an allow-list gate (``way``) to the
# Google hosts its sign-in and its models are on (``HOSTS``); Google's telemetry host is not one of
# them, so nothing reaches it whatever the CLI's settings say.
#
# In a local-only process (tests, the demo) the real CLI would reach Google, so it is refused unless
# a stand-in model is named: ``STANDIN_MODEL_ENV`` (a loopback address serving the Gemini API) runs
# the real CLI against it, in its documented Gemini API key mode (``modelProvider: "gemini"``, a
# stand-in key, ``GOOGLE_GEMINI_BASE_URL``); ``STANDIN_ENV`` runs a stand-in script instead of the
# CLI (tests/support/antigravity_standin.py).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from harness.paths import antigravity_home, is_loopback, local_only
from harness.runtime.language import kept
from harness.subscription import own_folder
from harness.ui.words import saying

ROUTE = "antigravity"
# The plan session's provider (harness.subscription.broker.PROVIDERS).
PROVIDER = "antigravity"
STANDIN_ENV = "HASKAP_ANTIGRAVITY_CLI"
STANDIN_MODEL_ENV = "HASKAP_ANTIGRAVITY_STANDIN_MODEL"
STANDIN_PREFIX = "HASKAP_ANTIGRAVITY_STANDIN_"
TIMEOUT_S = 30.0
DOCS_URL = "https://antigravity.google/docs/cli/acp"
TERMS_URL = "https://antigravity.google/terms"
# The hosts the CLI's way out reaches (``way``), on 443: Google's Code Assist service, which serves a
# Google sign-in's models (cloudcode-pa, daily-cloudcode-pa, aicode, and businessaicode for a Google
# Workspace account: the production endpoints the pinned 1.6.1 names), Google's sign-in token service
# and account, and the Gemini API. Not antigravity.google.com (its remote agents and remote control,
# which Haskap does not use), not play.googleapis.com (its telemetry) and not lh3.googleusercontent.com
# (the account's profile picture). Seen live on 2026-12-21 with a Google AI Pro sign-in: a turn used
# oauth2, www, daily-cloudcode-pa and aicode, and completed with the other two refused by the gate.
HOSTS = ("cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com",
         "aicode.googleapis.com", "businessaicode.googleapis.com", "oauth2.googleapis.com",
         "www.googleapis.com", "generativelanguage.googleapis.com")
# The port of the CLI's way out in its sandbox.
PROXY_PORT = 3128
# The settings Haskap writes at every start: its telemetry off. Everything else it runs with is on
# its command line or in the session Haskap opens.
SETTINGS = {"telemetryEnabled": False}
# What would add instructions, rules, skills, plugins, hooks or servers of its own to what Haskap
# gives it: removed from its HOME at every start (the sign-in and the conversations are kept).
OWN_FILES_REMOVED = (".gemini/GEMINI.md", ".gemini/AGENTS.md", ".gemini/config/GEMINI.md",
                     ".gemini/config/AGENTS.md", ".gemini/config/mcp_config.json",
                     ".gemini/antigravity-cli/plugins", ".gemini/antigravity-cli/skills",
                     ".gemini/antigravity-cli/agents", ".gemini/antigravity-cli/hooks.json",
                     ".gemini/antigravity-cli/keybindings.json", ".agents")


class Unavailable(RuntimeError):
    pass


# ------------------------------------------------------------------ where things are

# Returns: The CLI's HOME in Haskap's folder.
def home_dir() -> Path:
    return antigravity_home() / "home"


# Returns: The CLI's own settings folder (``~/.gemini/antigravity-cli`` in its HOME).
def config_home() -> Path:
    return home_dir() / ".gemini" / "antigravity-cli"


# Returns: The folder each session runs in: ``work/<id>``, holding only the session's agent file.
def work_root() -> Path:
    return antigravity_home() / "work"


# Returns: The pinned version (config/toolchains.yaml).
def pinned_version() -> str:
    from harness.runtime import toolchains

    return str((toolchains.declared().get("antigravity") or {}).get("version") or "")


# Returns: The stand-in script named by ``STANDIN_ENV``, or None.
# Errors: Unavailable when it is set outside a local-only process.
def _standin() -> Path | None:
    raw = os.environ.get(STANDIN_ENV, "")
    if not raw:
        return None
    if not local_only():
        raise Unavailable("a stand-in Antigravity CLI is only used in a local-only process")
    return Path(raw).resolve()


# Returns: The loopback address of a stand-in Gemini API the real CLI is pointed at, or "".
# Errors: Unavailable when it is set outside a local-only process or is not loopback.
def standin_model() -> str:
    raw = os.environ.get(STANDIN_MODEL_ENV, "")
    if not raw:
        return ""
    if not local_only() or not is_loopback(raw):
        raise Unavailable("a stand-in Gemini API is only used in a local-only process, on loopback")
    return raw


# Returns: What would run: the pinned CLI ({version, home, binary}), or a stand-in in a
#   local-only process ({version, standin, script}); None when neither is there.
def installed() -> dict | None:
    s = _standin()
    if s is not None:
        return {"version": pinned_version(), "standin": True, "script": s}
    from harness.runtime import toolchains

    found = toolchains.antigravity()
    return {**found, "standin": False} if found else None


# Returns: Whether the CLI (or a stand-in) is simply not installed here, where it could be.
def missing() -> bool:
    if sys.platform in ("darwin", "win32"):
        return False
    try:
        return installed() is None
    except Unavailable:
        return False


# Returns: Why the CLI cannot run here, or "": not this platform, not installed, not the pinned
#   build (its binary's sha256), or the real CLI in a local-only process with no stand-in model.
def refusal() -> str:
    if sys.platform == "darwin":
        return kept(saying("Antigravity is not built for macOS in Haskap yet"))
    if sys.platform == "win32":
        return kept(saying("Antigravity is not built for Windows in Haskap yet"))
    try:
        found = installed()
        model = standin_model()
    except Unavailable as exc:
        return str(exc)
    if found is None:
        return kept(saying("Antigravity needs the Antigravity CLI {version} on this computer; "
                           "run ./setup.sh install antigravity", version=pinned_version()))
    if found.get("standin"):
        return ""
    if local_only() and not model:
        return kept(saying("this instance only reaches local stand-ins, and no stand-in "
                           "Antigravity is set"))
    from harness.runtime import toolchains

    check = toolchains.verify_binary("antigravity")
    if check is not None and check["ok"] is False:
        return kept(saying("the installed Antigravity CLI is not the pinned build (its sha256 "
                           "differs); run ./setup.sh install antigravity"))
    return ""


# ------------------------------------------------------------------ its folder and process

# Makes Haskap's folders for the CLI (0700) and writes its settings (``SETTINGS``, and in a
#   local-only process pointed at a stand-in model, its Gemini API key mode); removes what would
#   add to Haskap's configuration (``OWN_FILES_REMOVED``). The sign-in and the conversations are
#   left as they are.
# Returns: The CLI's settings folder.
def prepare_home() -> Path:
    root, config = antigravity_home(), config_home()
    own_folder.made(root, [d.relative_to(root).as_posix() for d in (
        home_dir(), home_dir() / ".gemini", config, work_root())])
    own_folder.without(home_dir(), OWN_FILES_REMOVED)
    want = dict(SETTINGS)
    if standin_model():
        want["modelProvider"] = "gemini"
    own_folder.put(root, f"{config.relative_to(root).as_posix()}/settings.json",
                   json.dumps(want, indent=1) + "\n", mode=0o600)
    return config


# Returns: The CLI's whole environment: its HOME, updates off and its sign-in kept in a file in its
#   own folder, no credential, proxy or configuration of the person's. In a local-only process the
#   stand-in's variables pass, the stand-in model is its Gemini API (with a stand-in key), and every
#   request past 127.0.0.1 goes to a proxy that is not there.
def env(**extra: str) -> dict[str, str]:
    out = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home_dir()),
           "XDG_CONFIG_HOME": str(home_dir() / ".config"),
           "XDG_CACHE_HOME": str(home_dir() / ".cache"),
           "AGY_CLI_DISABLE_AUTO_UPDATE": "1", "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
           "NO_COLOR": "1", "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(name):
            out[name] = os.environ[name]
    if local_only():
        if os.environ.get(STANDIN_ENV):
            out.update({k: v for k, v in os.environ.items() if k.startswith(STANDIN_PREFIX)})
        model = standin_model()
        if model:
            out["GOOGLE_GEMINI_BASE_URL"] = model
        out.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                   ALL_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost")
    else:
        # Its one way out: the gate's forwarder in its sandbox (``way``).
        proxy = f"http://127.0.0.1:{PROXY_PORT}"
        out.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, NO_PROXY="127.0.0.1,localhost")
    from harness.runtime.run_env import subprocess_env

    # (The stand-in model's key, a placeholder, is the only credential that passes: subprocess_env
    # removes every other.)
    grant = {"GEMINI_API_KEY": "standin-key"} if local_only() and standin_model() else None
    return subprocess_env({**out, **extra}, harness_tools=False, grant=grant)


# Returns: The system ``python3`` (for the stand-in and Haskap's MCP bridge in the sandbox).
# Errors: Unavailable when there is none.
def system_python() -> str:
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
        raw = os.environ.get(STANDIN_PREFIX + "WORLD", "")
        if raw:
            Path(raw).parent.mkdir(parents=True, exist_ok=True)
            ro.append(Path(raw).parent)
        return [system_python(), "-I", str(script), *args], ro
    return [str(found["binary"]), *args], [Path(found["home"])]


# This process's gate to HOSTS, once made, and its lock.
_GATE: list = []
_GATE_LOCK = threading.Lock()


# Returns: This process's allow-list gate to HOSTS (harness.subscription.zai_gate), made at its first
#   use and closed when the process ends; refused hosts are recorded in its ``seen``. Its TLS passes
#   through untouched.
# Errors: OSError when its socket cannot be made.
def gate():
    with _GATE_LOCK:
        if not _GATE:
            import atexit

            from harness.subscription import zai_gate

            g = zai_gate.Gate(HOSTS)
            atexit.register(g.close)
            _GATE.append(g)
        return _GATE[0]


# Returns: The CLI's way out (a jail.Forward to ``gate``, a proxy at 127.0.0.1:PROXY_PORT in its
#   sandbox); None in a local-only process, which reaches only loopback stand-ins through the
#   host's network, every other request going to a proxy that is not there (``env``).
def way():
    if local_only():
        return None
    from harness.runtime import jail
    from harness.subscription import claude_code as cc

    return jail.Forward(socket=Path(gate().path), forwarder=cc.FORWARD, port=PROXY_PORT,
                        python=system_python())


# Returns: The sandboxed form of ``argv``: the CLI's own folder writable (``antigravity_home``),
#   ``ro`` read-only, the sockets it reaches, ``workdir`` its working folder, and no network but its
#   way out (``way``).
# Errors: Unavailable when bubblewrap is not there.
def jail_argv(argv: list[str], *, ro: list[Path], workdir: Path | None = None,
              sockets: list[Path] = ()) -> list[str]:
    from harness.runtime import jail

    root = antigravity_home()
    mounts = [*(jail.ro(p) for p in ro), jail.rw(root), jail.setenv("HOME", home_dir()),
              *(jail.rw(s) for s in sockets)]
    return jail.argv(jail.JailSpec(chdir=Path(workdir or work_root()), mounts=tuple(mounts),
                                   forward=way()),
                     argv, missing=Unavailable("bubblewrap (bwrap) is not installed, so the "
                                               "Antigravity CLI cannot be kept in a sandbox of "
                                               "its own; not starting it"))


# Returns: The sandboxed command for the CLI with ``args`` (``cli_argv`` in ``jail_argv``).
# Errors: Unavailable.
def command(*args: str, workdir: Path | None = None, sockets: list[Path] = (),
            ro: list[Path] = ()) -> list[str]:
    argv, need = cli_argv(*args)
    return jail_argv(argv, ro=[*need, *ro], workdir=workdir, sockets=sockets)


# Runs one of the CLI's own commands (``args``) in its sandbox.
# Returns: (its exit code, its output).
# Errors: Unavailable when it cannot run or does not end within TIMEOUT_S.
def run(*args: str, timeout: float = TIMEOUT_S) -> tuple[int, str]:
    from harness.runtime.run_env import subprocess_env

    prepare_home()
    argv = command(*args)
    # (env() is built by subprocess_env already; passed through it at the spawn too.)
    grant = {"GEMINI_API_KEY": "standin-key"} if local_only() and standin_model() else None
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env=subprocess_env(env(), harness_tools=False, grant=grant),
                           cwd=str(work_root()), check=False)
    except subprocess.TimeoutExpired as exc:
        raise Unavailable(f"the Antigravity CLI did not answer `{' '.join(args)}` within "
                          f"{int(timeout)}s") from exc
    except OSError as exc:
        raise Unavailable(f"the Antigravity CLI did not start: {exc}") from exc
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ------------------------------------------------------------------ what it reports

# Returns: How the CLI is signed in, from its own ``login --status``: {"signed_in", "method"}
#   ("google" for Sign in with Google, "api_key" for a Gemini API key, "cloud" for Google Cloud
#   credentials). Nothing else of its answer (an address, a name) is kept.
# Errors: Unavailable.
def sign_in_status() -> dict:
    code, said = run("login", "--status")
    low = said.lower()
    if code != 0 or "not signed in" in low:
        return {"signed_in": False, "method": ""}
    method = ("api_key" if "api key" in low else "cloud" if "application default" in low
              or "adc" in low else "google")
    return {"signed_in": True, "method": method}


# Returns: The models the signed-in account may use, from the CLI's ``models``: [{id, name}] in its
#   order (a model id carries its thinking level, ``gemini-3.8-flash-high``).
# Errors: Unavailable.
def models() -> list[dict]:
    code, said = run("models")
    if code != 0:
        raise Unavailable(f"the Antigravity CLI could not list its models: {said.strip()[:200]}")
    return model_rows(said)


# Returns: [{id, name}] from the text of ``models``: one model a line, its id, a tab, its name.
def model_rows(said: str) -> list[dict]:
    out = []
    for line in said.splitlines():
        mid, _, name = line.partition("\t")
        mid = mid.strip()
        if mid and name.strip() and " " not in mid:
            out.append({"id": mid, "name": name.strip()})
    return out


# Returns: The account's quota as the CLI's ``usage --json`` reports it (its own fields, at most
#   2,000 characters of them), or {} when it reports none (a Gemini API key has none).
def usage() -> dict:
    try:
        code, said = run("usage", "--json")
    except Unavailable:
        return {}
    start = said.find("{")
    if code != 0 or start < 0:
        return {}
    try:
        got = json.loads(said[start:])
    except ValueError:
        return {}
    return got if isinstance(got, dict) and len(json.dumps(got)) <= 2000 else {}


# Signs the CLI out with its own ``logout`` (it discards the credential it keeps).
# Returns: Whether it said so.
def logout() -> bool:
    try:
        code, _said = run("logout")
    except Unavailable:
        return False
    return code == 0


# The sign-in command for a person at a terminal on this computer: the pinned CLI's own ``login``
#   with Haskap's HOME for it, its sign-in kept in a file there and updates off. It prints Google's
#   sign-in address and takes the code there; Haskap never sees either.
# Returns: The command, quoted for a POSIX shell.
def terminal_command() -> str:
    import shlex

    from harness.runtime import toolchains

    prepare_home()
    found = toolchains.antigravity()
    binary = str(found["binary"]) if found else "agy"
    return (f"HOME={shlex.quote(str(home_dir()))} AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 "
            f"AGY_CLI_DISABLE_AUTO_UPDATE=1 {shlex.quote(binary)} login --no-browser")
