# adapters/codex_security_adapter/runner.py
# Purpose: How Haskap starts Codex Security (unmodified, from its pinned npm installation) and
#   reads how it ended. Everything is set through its documented options and environment:
#   the workspace scanned, its model through OPENAI_BASE_URL/OPENAI_API_KEY at Haskap's proxy
#   with the run's grant token, its output directory for SARIF, telemetry off (DO_NOT_TRACK),
#   --fail-on-severity to gate the exit code on medium or above. Its Codex runs with no sandbox of
#   its own (Haskap's jail is its sandbox), each command checked first (shim/codex). The task's
#   "codex-security:" lines give its other scan options (--path, --diff <base>, --working-tree,
#   --mode deep, --validate, --knowledge-base, --max-time, --max-cost, --effort, --rubric,
#   --scan-prompt-file, --owner-suggestions, --fail-on-severity...); every file of its scan's
#   results (its report, findings, coverage and threat model) is kept with the run, and its
#   scan history (CODEX_SECURITY_STATE_DIR) is kept across runs in the home Haskap keeps for it,
#   each project's own (kept_by_project.py), so its scans can be listed, rerun, resumed, deduplicated and
#   exported later. Its "command" entry point runs any other of its local commands, the task's
#   "command:" line naming it (policy, export, validate, verify, scans, classify-severity,
#   suggest-owners, the importers...), on the same model and controls.
#   Its integrations, each on the person's own account and reaching only its own host
#   (LaunchPlan.hosts): `import github` and `import github-advisories` (its GitHub alert and
#   advisory collectors, through GitHub's own gh, pinned, signed in by the person's GitHub
#   token, api.github.com; or, with the task's "github: enterprise" line or as their only
#   GitHub, on their GitHub Enterprise Server account: GH_HOST and GH_ENTERPRISE_TOKEN, its
#   server's own host on 443, a private-network name too), `publish scan --to linear`, `publish check --to linear` and
#   `patch --linear-*` (the person's Linear API key, api.linear.app), `import sonar` (its
#   SonarQube Cloud collector, through SonarSource's own SonarQube CLI, pinned and run from a
#   private copy in the run, signed in by the person's user token and organization by the
#   CLI's own variables instead of its `sonar auth login`, their region's two hosts; a saved
#   capture's replay needs neither). Its Codex Security Cloud publication (`publish scan --to
#   cloud`, with --csv too; `publish findings --to cloud`; `import sonar --to cloud`) on the
#   person's ChatGPT plan sign-in, which never enters the jail: its own Cloud sign-in file
#   (auth.json in its credential home, which its readCloudCredentials reads first) holds the
#   run's grant as its access token and a marker of the account as its account id, and its
#   CODEX_SECURITY_CLOUD_BASE_URL is Haskap's proxy (harness.runtime.proxy AARDVARK_ROUTE),
#   which checks each request against those its CLI makes and sends it to
#   chatgpt.com/backend-api/aardvark with the person's ChatGPT token and account id. Each
#   upload is first shown to the person and sent only on their yes (shim/haskap_cloud_gate.mjs,
#   in front of its fetch); reads go as they are. Its "cloud-findings" entry point runs its
#   $cloud-findings skill in its own pinned Codex as Haskap runs Codex, reading Codex Security
#   Cloud through ChatGPT's Apps connector at Haskap's proxy (harness.runtime.proxy APPS_ROUTE),
#   which passes only that skill's reads on the person's ChatGPT sign-in (cloud_findings_plan).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import contextlib
import glob
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

from adapters._shared import host_agents, model_env, scanner
from adapters._shared import outputs as collect_outputs
from adapters._shared.jail_path import git_folder, jail_path
from adapters.codex_adapter.runner import (
    CONFINED_SHELL_DIR,
    HOOK_TIMEOUT,
    WINDOWS_SETTINGS,
    helper_python,
)
from adapters.codex_security_adapter import kept_by_project
from harness.entries.contract import KeptDatabase, LaunchPlan
from harness.runtime import anchored, file_lock

HERE = Path(__file__).resolve().parent


# (On Windows each program of its installation is an .exe, Node's at its zip's top.)
WINDOWS = sys.platform == "win32"
EXE = ".exe" if WINDOWS else ""
NODE = "node/node.exe" if WINDOWS else "node/bin/node"
CS_ENTRY = "node_modules/@openai/codex-security/bin/codex-security.mjs"


# The folder of its scratch holding its Codex's program on Windows (codex_cli), sealed.
CODEX_CLI_DIR = "codex-cli"


# Returns: The Codex Codex Security starts (its CODEX_CLI_PATH): shim/codex, which gives its
#   pinned Codex Haskap's settings; on Windows, where that must name an .exe, a program of the
#   run's own that runs it (harness/platform/windows/windows_launcher.py, on Haskap's own interpreter,
#   which the Windows jail trusts), in a folder of its scratch sealed read-only in its jail.
def codex_cli(ctx) -> Path:
    shim = HERE / "shim" / "codex"
    if sys.platform != "win32":
        return shim
    from harness.platform.windows import windows_launcher
    from harness.subscription import codex_runtime

    return windows_launcher.write_program(ctx.scratch / CODEX_CLI_DIR / "codex.exe",
                                          codex_runtime.system_python(),
                                          shim.read_text(encoding="utf-8"))


# The Codex its installation holds (@openai/codex's package for this platform).
CODEX = "node_modules/@openai/codex-*/vendor/*/bin/codex" + EXE


# Returns: The settings every start of its Codex is given last (shim/codex): its model requests
#   at Haskap's proxy ``base``, each shell command checked first by Haskap's hook (in ``shared``)
#   and run without the grant, no web search of its own.
def codex_settings(base: str, shared: Path) -> list[str]:
    from adapters._shared.injail import helper_bin

    if WINDOWS:
        # Codex runs a hook there in Windows PowerShell, as the Codex entry gives its own.
        from harness.subscription import search_gate_check

        hook = search_gate_check.hook_command(
            (helper_python(), "-I", str(shared / "pretooluse_hook.py"), str(shared)),
            windows_shell="powershell")
    else:
        hook = helper_bin.command(shared / "pretooluse_hook.py", shared,
                                  python=shlex.quote(str(helper_python())))
    return [f'openai_base_url="{base}"', 'web_search="disabled"', "features.hooks=true",
            ('hooks.PreToolUse=[{matcher="^Bash$", hooks=[{type="command", '
             f'command={json.dumps(hook)}, timeout={HOOK_TIMEOUT}}}]}}]'),
            ('shell_environment_policy.exclude=["OPENAI_API_KEY", "CODEX_API_KEY", '
             '"GH_TOKEN", "GH_ENTERPRISE_TOKEN", "CODEX_SECURITY_LINEAR_API_KEY", '
             '"SONARQUBE_CLI_TOKEN"]'),
            # (Windows: no login shell, Codex's shell there being Windows PowerShell.)
            *(WINDOWS_SETTINGS if WINDOWS else ())]


# Its scan options the task may not give: what Haskap sets for the run.
REFUSED = ("--output-dir", "--auth", "--model", "--codex", "--headless", "--host",
           "--llms", "--cyber-access-program", "--linear-api-key")
# The run's controls each of its other commands takes (its pinned CLI's own `--help` for
# each): its model and auth for those that run its model, nothing for the rest (an option a
# command does not take stops it: "Unknown flag").
TAKES = {("policy",): ("--auth", "--model", "--codex", "--headless"),
         ("scan-components",): ("--auth", "--model", "--codex", "--headless"),
         ("validate",): ("--auth", "--model", "--codex"),
         ("verify-fix",): ("--auth", "--model", "--codex"),
         ("patch",): ("--auth", "--model", "--codex"),
         ("bulk-scan",): ("--model", "--codex"),
         ("suggest-owners",): ("--model",), ("classify-severity",): ("--model",),
         ("scans", "match"): ("--model",), ("scans", "compare"): ("--model",)}


# Returns: The pairs of ``controls`` (flag, value pairs, then lone flags) the command
#   ``args`` takes (TAKES).
def controls_for(args: list[str], controls: tuple[str, ...]) -> list[str]:
    takes = TAKES.get(tuple(args[:2])) or TAKES.get(tuple(args[:1])) or ()
    out, i = [], 0
    while i < len(controls):
        flag = controls[i]
        pair = i + 1 < len(controls) and not controls[i + 1].startswith("--")
        if flag in takes:
            out += controls[i:i + 2] if pair else [flag]
        i += 2 if pair else 1
    return out


# The person's account keys its integrations read (passed through SEALED, never the jail's
# environment) and the run's file they are read from.
SECRETS = ("GH_TOKEN", "GH_ENTERPRISE_TOKEN", "CODEX_SECURITY_LINEAR_API_KEY",
           "SONARQUBE_CLI_TOKEN")
SEALED = "haskap-accounts.env"
# What the shell that starts such a command runs. (Windows has no exec, and BusyBox's sh loses
# what a program it ends in writes there, unless something follows it.)
READ_KEYS = '. "$0" && rm -f "$0" && ' + ('"$@"; exit $?' if WINDOWS else 'exec "$@"')


# GitHub's own CLI (install.extra), which its GitHub collectors sign in through.
GH = "gh/bin/gh" + EXE
GITHUB_API = "api.github.com"
LINEAR_API = "api.linear.app"
# Its GitHub collectors (`import <name>`).
GITHUB_IMPORTS = ("github", "github-advisories")
# SonarSource's SonarQube CLI (install.extra), which its Sonar collector runs (`sonar auth
# status`, `sonar api get`), and the run's private copy of it: its download is kept
# read-only, and its collector runs only a program it may execute, found on PATH.
SONAR = "sonar/sonar" + EXE
SONAR_COPY = "sonar-bin"
# The SonarQube Cloud regions its collector accepts (sonar-collector.ts
# activeSonarConnection: no other server, so not SonarQube Server or the AU region), each
# with the two hosts the CLI reaches for it: its web API (/api/...) and its API host (the
# rest, such as the repository bindings it looks up).
SONAR_REGIONS = {"https://sonarcloud.io": ("sonarcloud.io", "api.sonarcloud.io"),
                 "https://sonarqube.us": ("sonarqube.us", "api.sonarqube.us")}
# The options of `import sonar` that take a value, and the CLI framework's own
# (FRAMEWORK_VALUE_OPTIONS in its cli.ts): any other word after it is a saved capture.
SONAR_VALUES = ("--sonar-project", "--sonar-branch", "--sonar-pull-request", "--sonar-issue",
                "--source-repository-url", "--to", "--format", "--filter-output",
                "--token-limit", "--token-offset")


# Returns: Why this computer has no SonarQube CLI for its Sonar import ("" when the manifest
#   pins one for it): SonarSource publishes it for Linux, Apple silicon Macs and Windows on x64 only.
def sonar_cli_missing(m) -> str:
    from harness.entries import install

    plat = install.platform_key()
    if any(d.to.startswith("sonar/") for d in (m.install.extra or {}).get(plat, ())):
        return ""
    where = {"darwin-x64": "an Intel Mac", "windows-arm64": "Windows on Arm"}.get(plat, plat)
    return ("its Sonar import is not available on " + where + ": it runs SonarSource's "
            "SonarQube CLI, which SonarSource publishes for Linux, for Macs with Apple "
            "silicon and for Windows on x64 only. Run it on one of those, or "
            "replay a saved capture (import sonar with a capture), which needs no Sonar "
            "server")


# Returns: Whether `import sonar` ``args`` (after its two words) name a saved capture to
#   replay, which reaches no Sonar server.
def sonar_capture(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return i + 1 < len(args)
        if not a.startswith("-"):
            return True
        i += 2 if a in SONAR_VALUES else 1
    return False


# Its commands behind its external-imports opt-in (CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS):
# naming one in a command: line is the person's opt-in.
OPT_IN = (("import", "github-advisories"), ("import", "sonar"), ("publish", "findings"),
          ("findings", "imported"))


# Its Codex Security Cloud (cloud-endpoint.ts): the path on Haskap's proxy its API is reached
# at (harness.runtime.proxy.AARDVARK_ROUTE), and the hosted app its results link to, as its
# default API's (cloudFindingsUrl names it only for that API or CODEX_SECURITY_CLOUD_WEB_URL).
CLOUD_ROUTE = "/aardvark"
CLOUD_WEB = "https://chatgpt.com/mcp-app/connector_openai_defense_factory/open_defense_factory"
# Its own credential home in its state folder (runtime.ts codexSecurityCredentialHome), whose
# auth.json its Cloud publishers read first (cloud-publish.ts readCloudCredentials), and the
# account id the run's file there names: a marker of the person's ChatGPT account (never the
# id itself, nor any of their tokens), so its saved Cloud submissions stay per account.
CRED_HOME = "codex-home"
# What Codex reads in its CODEX_HOME of what it is to do and may do, beside its settings file.
INSTRUCTIONS = ("AGENTS.md", "AGENTS.override.md", "hooks.json", "rules", "prompts", "agents")
MARKER = "haskap-chatgpt-"
# The gate in front of its fetch that asks the person before each Cloud upload (node --import).
GATE = HERE / "shim" / "haskap_cloud_gate.mjs"
# What answers its check of its private folders in Haskap's Windows jail (node --require), and
# the sealed file it is given the access lists of the folders above them in (_windows_folders).
FOLDERS = HERE / "shim" / "haskap_private_folders.cjs"
FOLDERS_RECORD = "folders.json"
CONNECT_CHATGPT = ("its Cloud publication uses your ChatGPT plan: connect it (Sign in with "
                   "ChatGPT in Settings, Models), then run it again")


# Returns: Whether the command ``args`` reaches Codex Security Cloud: any `--to cloud` but a
#   dry run of `publish scan` (which previews offline, signed in or not).
def reaches_cloud(args: list[str]) -> bool:
    to = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--to"] + [
        a.split("=", 1)[1] for a in args if a.startswith("--to=")]
    return "cloud" in to and not (args[:2] == ["publish", "scan"] and "--dry-run" in args)


# Returns: (the hosts the command ``args`` reaches beyond Haskap's proxy, the environment
#   that signs it in: the person's GitHub token for its GitHub collectors, their SonarQube
#   Cloud token, organization and region for its Sonar collector, their Linear key for its
#   Linear publication and patching, its external-imports opt-in for the commands behind it)
#   and the pinned program it runs ("gh", "sonar" or ""). (Its Cloud is reached through
#   Haskap's proxy: cloud_signin.)
# Errors: ValueError for a Sonar server its collector does not accept, or an account it
#   needs that the person has not connected.
def integrations(ctx, args: list[str]) -> tuple[tuple[str, ...], dict[str, str], str]:
    from harness.entries import accounts

    hosts: list[str] = []
    env: dict[str, str] = {}
    to = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--to"] + [
        a.split("=", 1)[1] for a in args if a.startswith("--to=")]
    dry = "--dry-run" in args
    if tuple(args[:2]) in OPT_IN:
        env["CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS"] = "1"
    saved = accounts.env_for(ctx.entry.manifest)
    gh = args[:1] == ["import"] and args[1:2] and args[1] in GITHUB_IMPORTS
    if gh:
        host, signin = github_signin(ctx, saved)
        env.update(signin)
        hosts.append(host)
    linear = "linear" in to or (args[:1] == ["patch"]
                                and any(a.startswith("--linear") for a in args))
    key = saved.get("CODEX_SECURITY_LINEAR_API_KEY")
    # (Its dry run previews offline, and its publish check needs a key only to check access.)
    if linear and not key and not dry and args[:2] != ["publish", "check"]:
        raise ValueError("its Linear publication needs your Linear account: connect it on "
                         "Codex Security's page")
    if linear and key and not dry:
        env["CODEX_SECURITY_LINEAR_API_KEY"] = key
        hosts.append(LINEAR_API)
    sonar = args[:2] == ["import", "sonar"] and not sonar_capture(args[2:])
    if sonar:
        # Said first, before it asks for an account it could not use on this computer.
        no_cli = sonar_cli_missing(ctx.entry.manifest)
        if no_cli:
            raise ValueError(no_cli)
        if not (saved.get("SONARQUBE_CLI_TOKEN") and saved.get("SONARQUBE_CLI_ORG")):
            raise ValueError("its Sonar import needs your SonarQube Cloud account: connect it "
                             "on Codex Security's page (a saved capture needs none)")
        server = (saved.get("SONARQUBE_CLI_SERVER") or "").strip().rstrip("/").lower() \
            or "https://sonarcloud.io"
        if server not in SONAR_REGIONS:
            raise ValueError("Codex Security imports from SonarQube Cloud only "
                             "(https://sonarcloud.io, or https://sonarqube.us for the US "
                             "region): set your Sonar account's region to one of them")
        env.update(SONARQUBE_CLI_TOKEN=saved["SONARQUBE_CLI_TOKEN"],
                   SONARQUBE_CLI_ORG=saved["SONARQUBE_CLI_ORG"].strip(),
                   SONARQUBE_CLI_SERVER=server)
        hosts += SONAR_REGIONS[server]
    return tuple(hosts), env, "gh" if gh else "sonar" if sonar else ""
# The task's line that picks the GitHub its GitHub collectors read: "github: enterprise" (the
# person's GitHub Enterprise Server account) or "github: github.com" (their GitHub account).
GITHUB_LINE = r"^\s*github:\s*(\S+)\s*$"
# GitHub Enterprise Cloud with data residency's hosts (<subdomain>.ghe.com: its API at
# api.<host>, its token read by gh as for github.com; git-remote.ts isGitHubCloudHost).
GHE_CLOUD = ".ghe.com"


# Returns: (the host its GitHub collectors reach, the environment that points gh and its
#   Octokit there and signs them in) for the GitHub the task picks (GITHUB_LINE), else the
#   person's GitHub account when it is connected, else their GitHub Enterprise Server
#   (github_enterprise).
# Errors: ValueError when the GitHub it needs is not connected, or the line names neither.
def github_signin(ctx, saved: dict[str, str]) -> tuple[str, dict[str, str]]:
    import re

    task = ctx.inputs.get("target") or ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(GITHUB_LINE, text, re.MULTILINE | re.IGNORECASE)
    which = m.group(1).lower() if m else ""
    if which not in ("", "enterprise", "ghe", "github.com"):
        raise ValueError("a github: line picks enterprise (your GitHub Enterprise Server "
                         f"account) or github.com, not {m.group(1)!r}")
    ghe = which in ("enterprise", "ghe") or (not which and not saved.get("GH_TOKEN")
                                            and saved.get("GH_ENTERPRISE_TOKEN"))
    if ghe:
        return github_enterprise(saved)
    if not saved.get("GH_TOKEN"):
        raise ValueError("its GitHub import needs your GitHub account: connect it on "
                         "Codex Security's page")
    return GITHUB_API, {"GH_TOKEN": saved["GH_TOKEN"], "GH_HOST": "github.com"}


# Returns: (the host its GitHub collectors reach on the person's GitHub Enterprise Server
#   account, their environment): upstream reads the server from GH_HOST (github.ts
#   githubImportHost) and signs in by `gh auth token --hostname <host>`, which gives
#   GH_ENTERPRISE_TOKEN for a server's host (GH_TOKEN for a <name>.ghe.com one); its Octokit
#   then calls https://<host>/api/v3 (https://api.<host> for .ghe.com). That host is reached
#   on 443 by its name, as the way out looks it up (one on the person's private network
#   too), recorded.
# Errors: ValueError when the account is not connected, its host is not a plain host name,
#   or it names a port other than 443.
def github_enterprise(saved: dict[str, str]) -> tuple[str, dict[str, str]]:
    import re

    host = (saved.get("GH_HOST") or "").strip().lower()
    token = saved.get("GH_ENTERPRISE_TOKEN") or ""
    if not host or not token:
        raise ValueError("its GitHub import on your GitHub Enterprise Server needs your "
                         "GitHub Enterprise account: connect it on Codex Security's page")
    host = re.sub(r"^https?://", "", host).rstrip("/").rstrip(".")
    host, _, port = host.partition(":")
    port = port or (saved.get("GH_PORT") or "").strip()
    if port and port != "443":
        raise ValueError("Codex Security reaches your GitHub Enterprise Server on port 443 "
                         f"only, not {port}")
    if host == "github.com" or not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
                                                r"(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", host):
        raise ValueError("your GitHub Enterprise account's host is your server's name "
                         f"(github.example.com), not {host[:80]!r}")
    if host.endswith(GHE_CLOUD):
        return f"api.{host}", {"GH_HOST": host, "GH_TOKEN": token}
    return host, {"GH_HOST": host, "GH_ENTERPRISE_TOKEN": token}


# Its commands the command entry point does not run: its sign-in, its own installs and its
# MCP registration (Haskap's model and tools are given by the run), its shell completions.
NOT_OFFERED = ("auth", "login", "logout", "mcp", "skills", "completions", "update", "upgrade",
               "scan")


# Returns: The command the task's "command:" line names, as its arguments.
# Errors: ValueError when there is none, or it is one not offered here.
def task_command(ctx) -> list[str]:
    import re
    import shlex

    task = ctx.inputs.get("target") or ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*command:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        raise ValueError("its command entry point needs a command: line (policy, export, "
                         "validate, verify, scans list...)")
    args = shlex.split(m.group(1))
    if args[:1] == ["codex-security"]:
        args = args[1:]
    if not args or args[0] in NOT_OFFERED:
        raise ValueError(f"codex-security {args[0] if args else ''} is not offered here")
    if any(a.split("=", 1)[0] in REFUSED for a in args):
        raise ValueError("its command: line gives an option Haskap sets for the run")
    return args


# Its $cloud-findings skill (its bundled Security plugin's), which reads Codex Security Cloud
# through ChatGPT's Apps connector (connector_openai_defense_factory) in Codex: run in its own
# pinned Codex (@openai/codex 0.166.0, its lockfile's) as Haskap runs Codex
# (adapters/codex_adapter, the same settings), the skill offered as its one skill, its Apps
# connection on (features.apps) at Haskap's proxy (its chatgpt_base_url is
# harness.runtime.proxy.APPS_ROUTE, from which it reaches <that>/ps/mcp) with the run's grant as
# its connectors token (CODEX_CONNECTORS_TOKEN, its own variable for it, which no command it
# runs sees). Its Apps connection needs a ChatGPT sign-in in its home: Codex's own auth.json
# shape with no token or secret in it (nested_codex.placeholder_auth), never sent anywhere (its
# model is Haskap's provider, its Apps requests carry the grant); the person's ChatGPT token and
# account id are added outside the jail, by Haskap's proxy, which passes only the skill's reads.
SKILL = "node_modules/@openai/codex-security/_bundled_plugin/skills/cloud-findings"
APPS_ROUTE = "/chatgpt-apps/backend-api"
CONNECTORS_TOKEN = "CODEX_CONNECTORS_TOKEN"
CONNECT_FINDINGS = ("its $cloud-findings skill reads Codex Security Cloud on your ChatGPT plan: "
                    "connect it (Sign in with ChatGPT in Settings, Models), then run it again")


# Returns: Its pinned Codex's launch for its cloud-findings entry point: the codex entry's own
#   (adapters/codex_adapter/runner.RUNNER, on its own Codex) with the bundled skill offered, its Apps
#   connection at Haskap's proxy on the run's grant, its placeholder sign-in in its home, and
#   the working copy read-only (the skill only reads).
# Errors: ValueError when the person's ChatGPT plan is not connected, or its skill or its
#   Codex is not in its installation.
def cloud_findings_plan(ctx) -> LaunchPlan:
    import dataclasses
    from datetime import UTC, datetime

    from adapters._shared.injail import nested_codex
    from adapters.codex_adapter import runner as codex
    from harness.entries import registry
    from harness.subscription import openai_signin

    if not openai_signin.account_id():
        raise ValueError(CONNECT_FINDINGS)
    skill = ctx.install_dir / SKILL
    if not (skill / "SKILL.md").is_file():
        raise ValueError("its $cloud-findings skill is not in its installation")
    task = ctx.inputs.get("task")
    words = Path(task).read_text(encoding="utf-8") if task is not None else ""
    if not words.strip():
        raise ValueError("its cloud-findings entry point needs what to read (a repository, a "
                         "finding link, a scan)")
    prompt = ctx.scratch / "cloud-findings-task.md"
    ctx.scratch.mkdir(parents=True, exist_ok=True)
    # (Its skill named, as its README asks for it.)
    prompt.write_text(words if "cloud-findings" in words
                      else "Use $cloud-findings: " + words, encoding="utf-8")
    sub = dataclasses.replace(ctx, entry=registry.get("codex"), pack="",
                              skills=(("cloud-findings", skill),),
                              inputs={**ctx.inputs, "task": prompt})
    # Its own pinned Codex (@openai/codex, in its lockfile), whose plugin the skill is.
    binaries = sorted(ctx.install_dir.glob(CODEX))
    if len(binaries) != 1:
        raise ValueError("its pinned Codex is not in its installation")
    plan = codex.RUNNER.prepare(sub, binary=binaries[0])
    home = Path(plan.env["CODEX_HOME"])
    auth = nested_codex.placeholder_auth("chatgpt")
    # (Recent, so Codex never tries to renew it.)
    auth["last_refresh"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = home / "auth.json"
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(auth, fh)
    # (What its launch already keeps from every command, a search grant's variable included, and
    # its connectors token.)
    kept = json.loads(next(a for a in plan.argv if a.startswith(
        "shell_environment_policy.exclude=")).split("=", 1)[1])
    extra = ("features.apps=true",
             f'chatgpt_base_url="http://127.0.0.1:{ctx.proxy_port}{APPS_ROUTE}"',
             "shell_environment_policy.exclude=" + json.dumps([*kept, CONNECTORS_TOKEN]))
    argv = list(plan.argv)
    argv = [*argv[:-1], *(x for o in extra for x in ("-c", o)), argv[-1]]
    return dataclasses.replace(
        plan, argv=tuple(argv), env={**plan.env, CONNECTORS_TOKEN: ctx.proxy_token},
        ro=(*plan.ro, ctx.workspace), rw=tuple(p for p in plan.rw if p != ctx.workspace))


class _Runner:

    def prepare(self, ctx):
        try:
            return self._prepare(ctx)
        except BaseException:
            forget_cloud_signin(ctx)  # (a sign-in it made, and its lock, never used)
            raise

    # Prepared but never launched, or launched and ended (harness.entries.run): its Cloud's
    # sign-in file and lock, should interpret not have run.
    def ended(self, ctx):
        forget_cloud_signin(ctx)

    def _prepare(self, ctx):
        if ctx.entry_point.id == "cloud-findings":
            return cloud_findings_plan(ctx)
        target = ctx.inputs.get("target") or ctx.inputs.get("task")
        if target is None:
            raise ValueError("Codex Security needs a target")
        for rel, what in ((NODE, "Node"), (CS_ENTRY, "codex-security")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        base = model_env.base_url(ctx)
        # It refuses an output folder under one that others may write (a group-writable umask).
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        ctx.scratch.chmod(0o700)
        scan_out = ctx.scratch / "scan-output"
        if sys.platform == "win32":
            # Windows: made here, empty, in the run's own scratch (which only the run's jail
            # and the person may open). Its own step would make it with a security descriptor of
            # the person's account alone (createPrivateWindowsDirectory), which Windows refuses
            # to a process in an AppContainer (error 5); one already there and empty it takes,
            # as it does on every platform.
            scan_out.mkdir(exist_ok=True)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        node_bin = ctx.install_dir / NODE
        binaries = sorted(ctx.install_dir.glob(CODEX))
        if len(binaries) != 1:
            raise ValueError("its pinned Codex is not in its installation")
        shared = HERE.parent / "_shared" / "injail"

        controls = ("--auth", "api-key",
                    # The run's model at Haskap's proxy (its Codex reads its address from its
                    # configuration, not from OPENAI_BASE_URL), and no other: its own default
                    # is a model of OpenAI's.
                    "--model", bare, "--codex", f'openai_base_url="{base}"', "--headless")
        private = _windows_folders(ctx) if WINDOWS else ()
        preload = ("--require", str(FOLDERS)) if WINDOWS else ()
        hosts, signed, tool = (), {}, ""
        cloud: dict[str, str] = {}
        # (A sign-in file of its Cloud an earlier run of it left, should it not have ended:
        # only when no run of it holds its Cloud now.)
        forget_stale_cloud_signin(ctx)
        if ctx.entry_point.id == "command":
            args = task_command(ctx)
            hosts, signed, tool = integrations(ctx, args)
            if reaches_cloud(args):
                cloud = cloud_signin(ctx)
                if args[:2] == ["publish", "findings"] and "--dry-run" not in args \
                        and "--yes" not in args:
                    # Its terminal question ("Publish these N findings?"), which a run has no
                    # terminal for: Haskap's gate asks the person before each upload instead.
                    args = [*args, "--yes"]
            argv = (str(node_bin), *preload, *(("--import", GATE.as_uri()) if cloud else ()),
                    str(ctx.install_dir / CS_ENTRY), *args, *controls_for(args, controls))
        else:
            options = scanner.task_options(ctx, "codex-security", REFUSED)
            gate = () if any(a.split("=", 1)[0] == "--fail-on-severity" for a in options) \
                else ("--fail-on-severity", "medium")
            argv = (str(node_bin), *preload, str(ctx.install_dir / CS_ENTRY),
                    "scan", str(ctx.workspace), "--output-dir", str(scan_out), *gate,
                    *controls, *options, "--json")
        before = _own_codex_home(ctx)
        gh = tool == "gh"
        sonar_dir = ctx.scratch / SONAR_COPY
        if tool == "sonar":
            sonar_dir = _sonar_copy(ctx)
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "OPENAI_BASE_URL": base,
            "OPENAI_API_KEY": ctx.proxy_token,
            "DO_NOT_TRACK": "1",
            # Its scan history, kept across runs (kept_by_project.py).
            "CODEX_SECURITY_STATE_DIR": str(_state(ctx)),
            "PATH": jail_path(node_bin.parent,
                              *(((ctx.install_dir / GH).parent,) if gh else ()),
                              *((sonar_dir,) if tool == "sonar" else ()), git=True),
            # (On Windows the Python its own helpers run on, the run's own (_windows_python):
            # its documented variable, the system's being on PATH elsewhere.)
            # And there the Node its plugin's MCP server starts on, and what shim/
            # haskap_private_folders.cjs answers its check of its private folders from.
            **({"PYTHON": str(_windows_python(ctx)), "CODEX_MCP_NODE_PATH": str(node_bin),
                "HASKAP_CS_FOLDERS": str(ctx.scratch / CODEX_CLI_DIR / FOLDERS_RECORD)}
               if WINDOWS else {}),
            # Its Codex, under Haskap's controls (shim/codex; on Windows its program: codex_cli).
            "CODEX_CLI_PATH": str(codex_cli(ctx)),
            "HASKAP_CS_CODEX": str(binaries[0]),
            "HASKAP_CS_SETTINGS": json.dumps(codex_settings(base, shared)),
            # Its integration's settings, for the command that needs one (its sign-in is read
            # from a private file below).
            **{k: v for k, v in signed.items() if k not in SECRETS},
            **({"GH_CONFIG_DIR": str(ctx.scratch / "gh")} if gh else {}),
            # Its Cloud at Haskap's proxy, signed in by the run's file (cloud_signin).
            **cloud,
            # Its integration's host through its one way out (Node's own fetch honours the
            # proxy settings with NODE_USE_ENV_PROXY); its model on loopback, never through it.
            **({"HTTPS_PROXY": f"http://127.0.0.1:{ctx.proxy_port}",
                "https_proxy": f"http://127.0.0.1:{ctx.proxy_port}",
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                "NODE_USE_ENV_PROXY": "1"} if hosts else {}),
        }
        secrets = {k: v for k, v in signed.items() if k in SECRETS}
        if secrets:
            # The person's account keys pass to its process as Haskap's sealed files do: a
            # private file of the run's, read into its environment by the shell that starts it
            # and removed at once (Haskap strips a key from a jail's environment), so neither
            # its command nor its Codex's commands can read it again.
            import shlex

            sealed = ctx.scratch / SEALED
            fd = os.open(sealed, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("".join(f"export {k}={shlex.quote(v)}\n" for k, v in secrets.items()))
            shell_of = (str(host_agents._busybox()), "sh") if WINDOWS else ("/bin/sh",)
            argv = (*shell_of, "-c", READ_KEYS, str(sealed), *argv)
        # Its Codex's login shell is Haskap's confined shell, as the Codex entry's is: no
        # command can read the grant from a process's start environment or memory.
        # (None on Windows, where a command runs in Windows PowerShell: WINDOWS_SETTINGS.)
        shell = None if WINDOWS \
            else host_agents.write_confined_shell(ctx.scratch / CONFINED_SHELL_DIR)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace, login_shell=shell,
                          sealed=((ctx.scratch / CODEX_CLI_DIR,) if WINDOWS
                                  else (shell.parent,)),
                          # (On Windows this PC's git and, for a key's file, BusyBox's sh.)
                          ro=(ctx.install_dir, ctx.workspace, HERE / "shim", shared, *before,
                              *git_folder(), *(host_agents._windows_ro() if secrets else ())),
                          rw=(ctx.outputs_dir, ctx.scratch, _state(ctx), *private),
                          # (Its history of scans; three of its tables count their rows.)
                          kept_databases=(KeptDatabase(_state(ctx) / "workbench.sqlite3", counted=(
                              "finding_locations", "finding_publications", "finding_issue_receipts")),),
                          hosts=hosts)

    def interpret(self, ctx, returncode, outputs, problems):
        # (Its account keys' file, should its shell not have removed it, and the run's copy
        # of the SonarQube CLI.)
        (ctx.scratch / SEALED).unlink(missing_ok=True)
        file_lock.rmtree(ctx.scratch / SONAR_COPY, ignore_errors=True)
        # (Its Cloud sign-in file, which held the run's grant.)
        forget_cloud_signin(ctx)
        if ctx.entry_point.id == "cloud-findings":
            from adapters.codex_adapter import runner as codex

            return codex.RUNNER.interpret(ctx, returncode, outputs, problems)
        if ctx.entry_point.id == "command":
            from harness.entries.contract import Outcome

            held, said = cloud_uploads(ctx)
            if held and not any(u.get("decision") == "uploaded" for u in said):
                # The person said no (or no answer came): nothing went to its Cloud, as asked.
                return Outcome(status="completed", outputs=outputs, problems=problems,
                               detail=f"Nothing was uploaded to Codex Security Cloud: {held}. "
                                      "What it would have uploaded is in the outputs "
                                      "(cloud/).")
            note = (f" {sum(u.get('decision') == 'uploaded' for u in said)} upload(s) to Codex "
                    "Security Cloud, each on your yes" + (f"; {held}" if held else "") + "."
                    if said else "")
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="Codex Security's command finished." + note)
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Codex Security's command exited with status {returncode}."
                                  + note)
        scan_out = ctx.scratch / "scan-output"
        # Every file of its scan's results, as it wrote them.
        # (Its jail could write there and in its outputs: no link out of either is followed.)
        if scan_out.is_dir():
            anchored.put_tree(scan_out, ctx.outputs_dir, "scan")
        for found in sorted(glob.glob(str(scan_out / "**" / "*.sarif"), recursive=True)):
            with contextlib.suppress(FileNotFoundError, anchored.UnsafePath):
                anchored.put_file(scan_out, Path(found).relative_to(scan_out).as_posix(),
                                  ctx.outputs_dir, scanner.FINDINGS)
                break
        outputs, problems = collect_outputs.collect(ctx)
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="Codex Security", noun="vulnerabilities",
                                 ran=frozenset({0, 1}),
                                 failed_why={2: "Codex Security could not complete the scan"})


RUNNER = _Runner()


# Makes its state folder and those in it that Codex Security keeps to the person alone, each with
# an access list of its own (the person, SYSTEM and the Administrators, nothing inherited:
# Windows' form of mode 0700, which its own check of them wants: shim/haskap_private_folder.py),
# and records the lists of the folders above them, which its jail may not read, in the run's
# sealed folder. One that has its own list already is left as it is (another run may be on it).
# Returns: Those folders, each given to the jail by name: what they hold inherits from them alone.
# Errors: OSError when one cannot be made or read.
def _windows_folders(ctx) -> tuple[Path, ...]:
    from adapters.codex_security_adapter.shim import haskap_private_folder
    from harness.platform.windows import windows_sandbox

    state = _state(ctx)
    folders = (state, state / CRED_HOME, state / "imports" / "sonar")
    for folder in folders:
        if folder != state:
            anchored.folder(state, folder.relative_to(state).as_posix())
        if not windows_sandbox.dacl_sddl(str(folder)).startswith("D:P"):
            windows_sandbox.make_owner_only(str(folder))
    sealed = ctx.scratch / CODEX_CLI_DIR
    sealed.mkdir(parents=True, exist_ok=True)
    haskap_private_folder.record(str(state), sealed / FOLDERS_RECORD)
    return folders


# Returns: The Python its helpers run on in the Windows jail: Haskap's own interpreter by a small
#   environment of the run's own, in its sealed folder, whose site makes a private folder
#   (mode 0700) one the jail can use. They start it with -I, so nothing of the jail's own
#   reaches it otherwise (harness.entries.install JAIL_HOOK says why it is needed).
def _windows_python(ctx) -> Path:
    import venv

    from harness.entries import install

    where = ctx.scratch / CODEX_CLI_DIR / "python"
    if not install.venv_python(where).is_file():
        venv.EnvBuilder(with_pip=False).create(where)
        install.jail_hook(where)
    return install.venv_python(where)


# Makes ``folder`` (and those above it) private to the person: its mode on Linux and macOS; on
# Windows the access list it inherits, as Haskap's own folders' is. (Python's 0700 there writes
# a list that would close the folder to the run's own jail too.)
def _private_folder(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True, **({} if WINDOWS else {"mode": 0o700}))


# Returns: The run's folder holding its private copy of the pinned SonarQube CLI (as `sonar`,
#   which only its owner may run), for its Sonar collector to find on PATH. Its installed
#   download stays read-only, and the copy is the download's own bytes.
# Errors: ValueError when its installation holds no SonarQube CLI (none is published for
#   this platform).
def _sonar_copy(ctx) -> Path:
    pinned = ctx.install_dir / SONAR
    if not pinned.is_file():
        raise ValueError(sonar_cli_missing(ctx.entry.manifest)
                         or "its Sonar import needs the SonarQube CLI, which is not installed")
    folder = ctx.scratch / SONAR_COPY
    file_lock.rmtree(folder, ignore_errors=True)
    _private_folder(folder)
    copy = folder / Path(SONAR).name
    shutil.copyfile(pinned, copy)
    if not WINDOWS:  # (there the mode is the read-only mark, which keeps it from being removed)
        copy.chmod(0o500)
    return folder


# Returns: The environment its Cloud publication is given (its Cloud API at Haskap's proxy,
#   its app's links as for its hosted Cloud, the folder its gate keeps what it was asked to
#   upload in), after writing the run's sign-in file in its credential home: Codex's own
#   auth.json shape, the run's grant as its access token and a marker of the person's ChatGPT
#   account as its account id (MARKER), private to its owner as it requires. Their ChatGPT
#   token and account id stay outside the jail, with Haskap's proxy.
# Errors: ValueError when the person's ChatGPT plan is not connected, or its credential home
#   is not a folder.
def cloud_signin(ctx) -> dict[str, str]:
    import hashlib

    from harness.subscription import openai_signin

    account = openai_signin.account_id()
    if not account:
        raise ValueError(CONNECT_CHATGPT)
    # Its one credential home is shared by its runs: one run at a time signs it in (the run's
    # grant in its file), a second waiting for the first to end.
    _hold_cloud(ctx)
    home = _state(ctx) / CRED_HOME
    if home.is_symlink() or (home.exists() and not home.is_dir()):
        raise ValueError(f"its credential home ({home}) is not a folder")
    # (Another run of it may write there now: a link it puts on the way at any moment is not followed.)
    anchored.folder(_state(ctx), CRED_HOME, mode=0o700, always=True)
    doc = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None,
           "tokens": {"access_token": ctx.proxy_token,
                      "account_id": MARKER + hashlib.sha256(account.encode()).hexdigest()[:16]}}
    anchored.remove(_state(ctx), f"{CRED_HOME}/auth.json")
    anchored.put_bytes(_state(ctx), f"{CRED_HOME}/auth.json", json.dumps(doc).encode(), mode=0o600)
    return {"CODEX_SECURITY_CLOUD_BASE_URL": f"http://127.0.0.1:{ctx.proxy_port}{CLOUD_ROUTE}",
            "CODEX_SECURITY_CLOUD_WEB_URL": CLOUD_WEB,
            "HASKAP_CLOUD_OUT": str(ctx.outputs_dir / "cloud")}


# Returns: (why an upload was held back, in words, or "" when none was; each upload its gate
#   asked about, from OUT/cloud/uploads.json: {"n", "method", "path", "what", "decision"
#   (uploaded, declined, stopped, unanswered), "status", "file"}).
def cloud_uploads(ctx) -> tuple[str, list[dict]]:
    try:
        doc = json.loads((ctx.outputs_dir / "cloud" / "uploads.json").read_text("utf-8"))
    except (OSError, ValueError):
        return "", []
    said = [u for u in doc.get("uploads") or [] if isinstance(u, dict)] \
        if isinstance(doc, dict) else []
    why = {"declined": "you said no", "stopped": "you said no",
           "unanswered": "no answer came to the question"}
    held = [why.get(str(u.get("decision")), "it was not approved") for u in said
            if u.get("decision") != "uploaded"]
    return (f"{len(held)} upload(s) held back ({held[0]})" if held else ""), said


# Removes the run's sign-in file from its credential home (cloud_signin), when the file there
# is the one this run wrote (its account id a MARKER, its token the run's grant); anything
# else is left as it is. Then lets the next run of it sign its Cloud in (_hold_cloud).
def forget_cloud_signin(ctx) -> None:
    try:
        _forget(ctx, own=True)
    finally:
        held = _CLOUD_HELD.pop(ctx.proxy_token, None)
        if held is not None:
            os.close(held)  # (closing it releases its lock)


# Removes a sign-in file of Haskap's an earlier run left (it did not end), when no run of it
# holds its Cloud now (_hold_cloud's lock free).
def forget_stale_cloud_signin(ctx) -> None:
    from harness.runtime import file_lock

    fd = _lock_file(ctx)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except BlockingIOError:
        os.close(fd)  # (a run of it holds its Cloud: its file is that run's)
        return
    try:
        _forget(ctx, own=False)
    finally:
        os.close(fd)


def _forget(ctx, *, own: bool) -> None:
    state, rel = _state(ctx), f"{CRED_HOME}/auth.json"
    try:
        doc = json.loads(anchored.read_bytes(state, rel) or b"{}")
    except (OSError, ValueError):
        return
    tokens = doc.get("tokens") if isinstance(doc, dict) else None
    if isinstance(tokens, dict) and str(tokens.get("account_id", "")).startswith(MARKER) \
            and (not own or tokens.get("access_token") == ctx.proxy_token):
        anchored.remove(state, rel)


# The lock a run holds on its Cloud from cloud_signin until it ends (forget_cloud_signin):
# {the run's grant: the open lock file}. A run's process holds it, so a run that dies frees it.
_CLOUD_HELD: dict[str, int] = {}
# How long a run waits for another run of it to end before its Cloud command is refused.
CLOUD_WAIT_S = 900


def _lock_file(ctx) -> int:
    return anchored.lock_file(_state(ctx), "cloud.lock")


# Takes the lock on its Cloud for the run, waiting up to CLOUD_WAIT_S for another run of it.
# Errors: ValueError when another run still holds it after that.
def _hold_cloud(ctx) -> None:
    import time

    from harness.runtime import file_lock

    if ctx.proxy_token in _CLOUD_HELD:
        return
    fd = _lock_file(ctx)
    deadline = time.monotonic() + CLOUD_WAIT_S
    while True:
        try:
            file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > deadline:
                os.close(fd)
                raise ValueError("another run of Codex Security is using its Cloud: run this "
                                 "again when it ends") from None
            time.sleep(0.5)
    _CLOUD_HELD[ctx.proxy_token] = fd


# Returns: Its state folder (its scan history), the project's own in the home Haskap keeps for it.
# Errors: ValueError when it cannot be made.
def _state(ctx) -> Path:
    from harness.entries import pack_kept

    # (Its jail writes there: a link it left in its place is replaced by a folder.)
    try:
        return anchored.folder(pack_kept.folder(ctx.entry, ctx.project), kept_by_project.STATE, mode=0o700, always=True)
    except OSError as exc:
        raise ValueError(f"what Codex Security keeps for this project cannot be read: {exc}") from exc


# Takes away what an earlier run left where its Codex reads what it is to do (CRED_HOME, its CODEX_HOME): Codex
#   Security puts none of it there, its settings file is its own each time, and its results are what a check goes by.
# Returns: The folder its history names files in that it had before each project had its own, for a project given that
#   history: one no run writes in any more.
def _own_codex_home(ctx) -> tuple[Path, ...]:
    from harness.entries import homes, pack_kept

    state = _state(ctx)
    # (Codex's own skills there are in a folder whose name starts with a dot.)
    skills = (f"skills/{n}" for n in pack_kept.names(state, f"{CRED_HOME}/skills") if not n.startswith("."))
    for name in (*INSTRUCTIONS, *skills):
        anchored.remove(state, f"{CRED_HOME}/{name}")
    # (It takes only folders nobody else may read, as it made them: a copy of them is as open as any.)
    for name in (CRED_HOME, "imports", "imports/sonar"):
        if (state / name).is_dir():
            anchored.folder(state, name, mode=0o700, always=True)
    old = homes.home(ctx.entry.id) / kept_by_project.STATE
    return (old,) if pack_kept.given(state.parent) and old.is_dir() and not old.is_symlink() else ()
