# adapters/browser_use_adapter/runner.py
# Purpose: How Haskap starts browser-use (browser-use/browser-use 1.0.5, unmodified, run from
#   the pinned source on its pinned installation by shim/haskap_browser_use_run.py, through its
#   documented library API) and reads how it ended. Everything is set through its own options
#   and environment:
#   * its browser: Browser(cdp_url=...) at the browser relay Haskap serves in its jail
#     (HASKAP_BROWSER_CDP, harness.runtime.browser_relay): the pinned Chrome Headless Shell of
#     its installation, in a jail of its own, every page it opens checked, counted against the
#     run's page-visit limit and recorded, logins, payments and purchases stopped for the
#     person's approval;
#   * its model: the run's, at Haskap's proxy with the run's grant token, on its
#     OpenAI-compatible client (ChatOpenAI with a base_url: Chat Completions) on every
#     connection (re-hosted on the plans), or Pydantic AI's Anthropic model for an Anthropic
#     model on an API key;
#   * its telemetry and update check off (ANONYMIZED_TELEMETRY=false, which browser-harness
#     reads too; BROWSER_USE_NO_UPDATE_CHECK=1); its own web search (search()) is on with a
#     search grant, answered by Haskap's search service (the shim: each search recorded, as
#     every entry's), in place of Browser Use's paid one; its judge runs on the run's model,
#     as by default;
#   * the REPL its model writes Python in runs inside its jail, which has no network but the
#     proxy and the relay; every program it starts is checked at the kernel first;
#   * a task may start with settings lines (OPTIONS): ``steps: N`` (its max_steps), and its
#     Agent's and Browser's own options: ``mode: default|ultrafast``, ``reasoning:
#     low|medium|high``, ``judge: off``, ``judge-context: ...`` (its ground truth), ``vision:
#     off``, ``system: ...`` (extend_system_message), ``highlight: off``, ``max-context: N``,
#     ``allowed-domains: a.com, *.b.org``, ``prohibited-domains: ...``, ``block-ip: on``;
#     and ``answer-schema: FILE.json`` (its output_model_schema, a JSON schema: the answer in that
#     shape, answer.json), ``tools-file: FILE.py`` (its Agent's tools: functions of the person's own,
#     run without the run's grant, reaching only the addresses of ``tools-hosts: a.com, b.org``),
#     both files of the person's Library, ``chat: on`` (it asks what to do next after each answer) and
#     ``timeout: MINUTES`` (its run's own time for one task, 28 minutes unless told);
#   * the person's Library files are put in its workspace's library/ folder, which its
#     browser may be given files from (LaunchPlan.browser_uploads: its upload_file());
#   * secret values for the run (its Agent's sensitive_data) come from the ``sensitive`` input,
#     a JSON mapping (sensitive_of), never the task: the task names each secret, its model
#     types one with type_secret and only ever sees <secret:name>; the values reach the
#     browser's REPL worker over that worker's own loopback channel, never the model's proxy;
#   * a task line ``profile: <name>`` keeps its browser's profile (its user_data_dir: cookies,
#     logins, local storage, history) across runs, under that name, in the home Haskap keeps
#     for it (manifest sandbox.home), given to its browser's own jail by the relay
#     (LaunchPlan.browser_profile), never to the entry's;
#   * a task line ``browser: chrome`` gives it the Chrome the person has open, with their sign-ins
#     (upstream's Browser('chrome')), through a relay of its own on this computer
#     (person_chrome.py, started by its sender, sender.py), which asks the person before each
#     change unless their approval mode is Full auto.
#   Its answer (result.md) and its record (run.json) are written to the outputs folder, with
#   what it wrote in its workspace (files/); what its browser downloaded is handed on by the run
#   as ``downloads``.
#
#   Its CLI (entry point ``cli``: `browser-use`, browser_use/cli.py, run unmodified by
#   shim/haskap_browser_use_cli.py) runs the Python the task gives (the whole task, or its
#   ```python block) piped on its stdin, as `browser-use <<'PY' ... PY` does, in its persistent
#   browser session with the browser-harness helpers pre-imported, against the same relay; no
#   model. A first line ``command: <its arguments>`` runs one of its own commands instead
#   (--doctor, --version, --help, skill show...). Its output is output.txt.
#
#   Browser Use Cloud on the person's own account (browser-use-cloud: its API key): its CLI's
#   sign-in (``command: login``, upstream's `login --api-key-stdin` with the account's key
#   piped, checked against api.browser-use.com, the one host that run reaches), sign-in
#   status and sign-out, and its feedback (``command: feedback "..."``, sent by upstream to
#   eu.i.posthog.com, the one host that run reaches, only after the person says yes to exactly
#   what it sends: feedback.json). Its cloud browsers on that account (``browser: cloud``, its
#   default Browser(), with its cloud options: CLOUD_OPTIONS): created by its API
#   (api.browser-use.com) and driven at the DevTools address each is given when it starts
#   (<its id>.cdpN.browser-use.com), both reached through its one way out on 443, the latter
#   by its account's host pattern for that run alone (LaunchPlan.host_patterns), each
#   connection recorded; its pages are then Browser Use's browser's, not Haskap's relay's
#   (CLOUD_BROWSER_NOTE).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, search_env
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent
# The folder of its home holding its kept browser profiles, one folder each.
PROFILES = "browser-profiles"
# The most steps a task may ask for while the person leaves the limit at Recommended.
MOST_STEPS = 100
_STEPS = re.compile(r"^\s*steps:\s*(\d+)\s*$", re.IGNORECASE)
# Its Agent's and Browser's own options a task's first lines may set: (kind, its own name).
OPTIONS = {"mode": ("choice", "mode"), "reasoning": ("choice", "reasoning"),
           "judge": ("switch", "judge"), "judge-context": ("text", "judge_context"),
           "vision": ("switch", "use_vision"), "system": ("text", "extend_system_message"),
           "highlight": ("switch", "highlight_actions"),
           "max-context": ("number", "max_context_chars"),
           "allowed-domains": ("list", "allowed_domains"),
           "prohibited-domains": ("list", "prohibited_domains"),
           "block-ip": ("switch", "block_ip_addresses")}
CHOICES = {"mode": ("default", "ultrafast"), "reasoning": ("low", "medium", "high")}
# A kept browser profile's name (``profile: <name>``): its folder's name in the entry's home.
_PROFILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Its CLI's own commands that reach the person's own machine, which its jail does not: (its
# arguments' first word, why), said before anything starts.
CLI_REFUSED = {
    "install": "installs Playwright's Chromium; its browser here is Haskap's pinned one",
    "--update": "updates browser-use, which Haskap pins",
    "mac-approve": "approves a Mac Chrome's remote debugging; its browser is Haskap's",
    "--cli-mcp": "is its MCP server, given to a host agent, not run on its own",
    "--mcp": "is its MCP server, given to a host agent, not run on its own",
}
# Browser Use Cloud, on the person's Browser Use Cloud account (harness.entries.accounts
# "browser-use-cloud": its API key, BROWSER_USE_API_KEY, the key `browser-use login` stores):
# its CLI's sign-in (`login`, or `auth login`: the account's key piped to upstream's own
# `login --api-key-stdin`, which checks it against Browser Use Cloud's API, the one host it
# reaches, and stores it in the run's own configuration, removed when the run ends), its
# sign-in status (`auth status`) and sign-out (`logout`), and its feedback (`feedback "..."`:
# the person's own message to the Browser Use team, which upstream sends to its usage-stats
# service, PostHog's EU host, also with its usage stats off; Haskap asks the person first,
# with exactly what it sends, and records their answer in feedback.json). Its usage stats stay
# off, so a model's own report (report_issue(), browser_feedback) sends nothing, as upstream's
# rule for them is.
CLOUD_ACCOUNT = "browser-use-cloud"
CLOUD_KEY = "BROWSER_USE_API_KEY"
CLOUD_API = "api.browser-use.com"
FEEDBACK_HOST = "eu.i.posthog.com"
# Its cloud browsers (Browser(), its default; the CLI's and MCP server's
# start_remote_daemon()), on the person's Browser Use Cloud account: each is created by its API
# and reached at the DevTools address it is given when it starts
# (https://<its id>.cdpN.browser-use.com), the account's host pattern (harness.entries.way_out
# .ACCOUNT_PATTERNS), allowed for that run alone. Its pages are opened by Browser Use's browser
# on Browser Use's servers: Haskap's relay neither checks nor counts them, nor holds a login or
# payment there, which the run says (CLOUD_BROWSER_NOTE).
CLOUD_BROWSER_NOTE = ("its browser is a Browser Use Cloud browser on your account: the pages "
                      "it opens are Browser Use's browser's, which Haskap's relay neither "
                      "checks nor counts, nor holds a login or payment on; Haskap records each "
                      "connection to Browser Use")
# Its Browser's cloud options a task's first lines may set with ``browser: cloud`` (Browser()
# arguments): (kind, its own name).
CLOUD_OPTIONS = {"cloud-profile": ("text", "cloud_profile_id"),
                 "cloud-proxy": ("proxy", "cloud_proxy_country_code"),
                 "cloud-timeout": ("minutes", "cloud_timeout"),
                 "captcha-solver": ("switch", "captcha_solver"),
                 "live-view": ("switch", "live_view")}
# Haskap's own part of its run, from the same first lines: (kind, its name for the shim).
RUN_OPTIONS = {"answer-schema": ("file", "answer_schema"), "tools-file": ("file", "tools_file"),
               "tools-hosts": ("hosts", "tools_hosts"), "chat": ("switch", "chat"),
               "timeout": ("minutes", "timeout")}
_HOST = re.compile(r"^(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
# Its own time for one task (Agent.run(timeout=1700)), in seconds.
RUN_S = 1700
_COMMAND = re.compile(r"^\s*command\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
_FENCE = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.DOTALL | re.IGNORECASE)
BROWSER_OPTIONS = ("allowed_domains", "prohibited_domains", "block_ip_addresses")
_OPTION = re.compile(r"^\s*([a-z-]+)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)


# Returns: (the task without its option lines, {its own option name: value}) from the task's
#   first lines (OPTIONS, and "profile": a kept profile's name; ``steps:`` is task_of's).
# Errors: ValueError for a value an option does not take.
def options_of(text: str) -> tuple[str, dict]:
    lines, out, keep = text.strip().splitlines(), {}, []
    while lines:
        m = _OPTION.match(lines[0])
        key = m.group(1).lower() if m else ""
        if key == "steps":
            keep.append(lines[0])
        elif key == "profile":
            out["profile"] = profile_of(m.group(2))
        elif key == "browser":
            # Its browser: Haskap's (the relay's, by default), or a Browser Use Cloud one on
            # the person's account (its default Browser()).
            value = m.group(2).strip().lower()
            if value in ("cloud", "chrome"):
                out["browser"] = value
            elif value not in ("haskap", "local", "relay"):
                raise ValueError("browser: is haskap (its browser here, behind Haskap's "
                                 "relay), chrome (the Chrome you have open, with your sign-ins) or "
                                 "cloud (a Browser Use Cloud browser on your account)")
        elif key in CLOUD_OPTIONS:
            kind, name = CLOUD_OPTIONS[key]
            value = m.group(2).strip()
            if kind == "proxy":
                if value.lower() in ("off", "none", "no"):
                    out[name] = None
                elif re.fullmatch(r"[A-Za-z]{2}", value):
                    out[name] = value.lower()
                else:
                    raise ValueError(f"{key}: is a two-letter country code (us, de...) or off")
            elif kind == "minutes":
                if not value.isdigit() or not 1 <= int(value) <= 240:
                    raise ValueError(f"{key}: is whole minutes from 1 to 240")
                out[name] = int(value)
            elif kind == "switch":
                if value.lower() not in ("on", "off", "yes", "no", "true", "false"):
                    raise ValueError(f"{key}: is on or off")
                out[name] = value.lower() in ("on", "yes", "true")
            else:
                out[name] = value
        elif key in RUN_OPTIONS:
            kind, name = RUN_OPTIONS[key]
            value = m.group(2).strip()
            if kind == "minutes":
                if not value.isdigit() or int(value) < 1:
                    raise ValueError(f"{key}: is whole minutes, 1 or more")
                out[name] = int(value)
            elif kind == "switch":
                if value.lower() not in ("on", "off"):
                    raise ValueError(f"{key}: is on or off")
                out[name] = value.lower() == "on"
            elif kind == "hosts":
                out[name] = [x.strip().lower() for x in value.split(",") if x.strip()]
                if bad := next((h for h in out[name] if not _HOST.match(h)), ""):
                    raise ValueError(f"{key}: {bad} is not an address such as api.example.com")
            else:
                out[name] = value
        elif key in OPTIONS:
            kind, name = OPTIONS[key]
            value = m.group(2)
            if kind == "choice":
                if value.lower() not in CHOICES[key]:
                    raise ValueError(f"{key}: is {' or '.join(CHOICES[key])}")
                out[name] = value.lower()
            elif kind == "switch":
                if value.lower() not in ("on", "off", "yes", "no", "true", "false"):
                    raise ValueError(f"{key}: is on or off")
                out[name] = value.lower() in ("on", "yes", "true")
            elif kind == "number":
                if not value.isdigit() or int(value) < 1:
                    raise ValueError(f"{key}: is a whole number")
                out[name] = int(value)
            elif kind == "list":
                out[name] = [x.strip() for x in value.split(",") if x.strip()]
            else:
                out[name] = value
        else:
            break
        lines = lines[1:]
    cloud = [k for k, (_kind, name) in CLOUD_OPTIONS.items() if name in out]
    if cloud and out.get("browser") != "cloud":
        raise ValueError(f"{', '.join(cloud)}: are a Browser Use Cloud browser's options "
                         "(a line browser: cloud first)")
    return "\n".join([*keep, *lines]).strip(), out


# Returns: Whether the task ``text`` asks for the person's own Chrome in its first lines, as options_of
#   and cli_lines read them. (Asked by the sender of its relay, of the task itself: what its jail
#   says is no task of the person's.)
def wants_own_chrome(text: str) -> bool:
    for line in text.strip().splitlines():
        m = _OPTION.match(line)
        key = m.group(1).lower() if m else ""
        if key == "browser":
            return m.group(2).strip().lower() == "chrome"
        if key != "steps" and key != "profile" and not any(
                key in known for known in (OPTIONS, CLOUD_OPTIONS, RUN_OPTIONS)):
            return False
    return False


# Errors: ValueError where the person's own Chrome cannot be reached from: another machine, or a system
#   whose way to it is not built yet.
def own_chrome_ready(ctx) -> None:
    if sys.platform != "linux":
        raise ValueError("browser: chrome works on Linux so far. On this computer leave the line out: "
                         "it then works in Haskap's own browser")
    if ctx.compute != "local":
        raise ValueError("browser: chrome is the Chrome open on this computer: run this step here, "
                         "not on another machine")


# Returns: (the ``cli`` task ``text`` without its first lines ``browser:`` and ``profile:``, whether it
#   asks for the person's own Chrome, the kept profile's name or "").
# Errors: ValueError for another browser, or both lines.
def cli_lines(text: str) -> tuple[str, bool, str]:
    lines, chrome, profile = text.strip().splitlines(), False, ""
    while lines and (m := _OPTION.match(lines[0])) and m.group(1).lower() in ("browser", "profile"):
        if m.group(1).lower() == "profile":
            profile = profile_of(m.group(2))
        elif (value := m.group(2).strip().lower()) not in ("chrome", "haskap", "local", "relay"):
            raise ValueError("browser: is haskap or chrome here (its Python starts a Browser Use Cloud "
                             "browser itself: start_remote_daemon())")
        else:
            chrome = value == "chrome"
        lines = lines[1:]
    if chrome and profile:
        raise ValueError("profile: keeps Haskap's browser's profile; your own Chrome has yours")
    return "\n".join(lines), chrome, profile


# Returns: ``name``, a kept browser profile's name (letters, digits, ".", "_" and "-").
# Errors: ValueError for any other.
def profile_of(name: str) -> str:
    name = name.strip()
    if not _PROFILE.match(name) or name in (".", ".."):
        raise ValueError("profile: is a name of letters, digits, '.', '_' and '-' "
                         "(at most 64)")
    return name


# Returns: (its CLI's arguments, the Python piped on its stdin) from a ``cli`` task: a first
#   line ``command: <arguments>`` (and then no code), else no arguments and the code: the
#   task's ```python block, or the whole task.
# Errors: ValueError for one of its commands its jail cannot run (CLI_REFUSED), or no code.
def cli_of(text: str) -> tuple[list[str], str]:
    import shlex

    lines = text.strip().splitlines()
    if lines and (m := _COMMAND.match(lines[0])):
        args = shlex.split(m.group(1))
        first = args[0] if args else ""
        if first in CLI_REFUSED or any(a in ("--cli-mcp", "--mcp") for a in args):
            why = CLI_REFUSED.get(first) or CLI_REFUSED["--cli-mcp"]
            raise ValueError(f"browser-use {first} {why}")
        rest = "\n".join(lines[1:]).strip()
        # (Its feedback reads its message from its stdin when its command line gives none.)
        return args, (rest + "\n" if first == "feedback" and rest else "")
    fenced = _FENCE.search(text)
    code = (fenced.group(1) if fenced else text).strip("\n")
    if not code.strip():
        raise ValueError("browser-use's CLI needs the Python to run (a ```python block, or "
                         "the whole task), or a first line command: <its arguments>")
    return [], code + "\n"


# Returns: (what its CLI's command ``args`` does with Browser Use Cloud: "login", "status",
#   "logout", "feedback" or "" for anything else, the arguments it runs with): `login` (or
#   `auth login`) as `login --api-key-stdin`, the account's key piped to it (cloud_env).
# Errors: ValueError for a sign-in Haskap does not make (a device code: its account's key is
#   its sign-in).
def cloud_command(args: list[str]) -> tuple[str, list[str]]:
    if args[:1] == ["login"] or args[:2] == ["auth", "login"]:
        rest = args[2:] if args[0] == "auth" else args[1:]
        if any(a in ("-h", "--help") for a in rest):
            return "", ["login", *rest]
        if "--device-code" in rest:
            raise ValueError("browser-use login signs in here with your Browser Use Cloud "
                             "account's API key (connect it on browser-use's page), not with "
                             "a device code")
        return "login", ["login", "--api-key-stdin",
                         *(a for a in rest if a != "--api-key-stdin")]
    if args[:2] == ["auth", "status"]:
        return "status", args
    if args[:1] == ["logout"] or args[:2] == ["auth", "logout"]:
        return "logout", args
    if args[:1] == ["feedback"] and not any(a in ("-h", "--help") for a in args[1:]):
        return "feedback", args
    return "", args


# Returns: (the hosts its CLI's command reaches through the run's way out, its environment
#   there, its shim's own arguments) for Browser Use Cloud command ``kind`` (cloud_command):
#   its sign-in reaches Browser Use Cloud's API alone, with the person's key (given to its
#   shim, which pipes it to the command and takes it out of the command's environment); its
#   sign-in status reads the key alone, reaching nothing; its feedback reaches its usage-stats
#   service alone, once the person says yes (its shim asks).
# Errors: ValueError for its sign-in without the person's Browser Use Cloud account.
def cloud_env(ctx, kind: str) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...]]:
    from harness.entries import accounts

    if kind in ("login", "status"):
        key = accounts.env_for(ctx.entry.manifest).get(CLOUD_KEY, "")
        if kind == "login" and not key:
            raise ValueError("browser-use login signs in with your Browser Use Cloud account: "
                             "connect it on browser-use's page (its API key, from "
                             "cloud.browser-use.com)")
        env = {CLOUD_KEY: key} if key else {}
        return ((CLOUD_API,), env, ("--key-stdin",)) if kind == "login" else ((), env, ())
    if kind == "feedback":
        return (FEEDBACK_HOST,), {}, ("--ask-feedback",)
    if kind == "browser":
        # Its cloud browser (start_remote_daemon() in its Python): its API and that browser's
        # DevTools address (CLOUD_PATTERNS), on the person's key.
        key = accounts.env_for(ctx.entry.manifest).get(CLOUD_KEY, "")
        if not key:
            raise ValueError("start_remote_daemon() starts a Browser Use Cloud browser on your "
                             "account: connect it on browser-use's page (its API key, from "
                             "cloud.browser-use.com)")
        return (CLOUD_API,), {CLOUD_KEY: key}, ()
    return (), {}, ()


# The hosts its cloud browsers are reached at, made as each starts, and the S3 hosts of the
# presigned URLs their downloads are copied from when each stops: the account's own patterns
# (harness.entries.way_out.ACCOUNT_PATTERNS).
CLOUD_PATTERNS = ("*.cdp*.browser-use.com", "*.s3.amazonaws.com", "*.s3.*.amazonaws.com")


# Returns: Its environment's additions for a Browser Use Cloud browser (``browser: cloud``):
#   the person's key (BROWSER_USE_API_KEY, which its Browser() sends to its API), and the
#   run's one way out as its proxy (urllib for its API and each browser's DevTools address,
#   websockets for that browser's connection; Haskap's own addresses on loopback not).
# Errors: ValueError without the person's Browser Use Cloud account.
def cloud_browser_env(ctx) -> dict[str, str]:
    from harness.entries import accounts

    key = accounts.env_for(ctx.entry.manifest).get(CLOUD_KEY, "")
    if not key:
        raise ValueError("browser: cloud runs a Browser Use Cloud browser on your account: "
                         "connect it on browser-use's page (its API key, from "
                         "cloud.browser-use.com)")
    way = f"http://127.0.0.1:{ctx.proxy_port}"
    return {CLOUD_KEY: key, "HTTPS_PROXY": way, "https_proxy": way,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


# Returns: Whether Python ``code`` starts or stops a Browser Use Cloud browser
#   (start_remote_daemon / stop_remote_daemon called anywhere in it, as upstream's own
#   browser_use.harness_cloud.calls_cloud_admin reads it).
def starts_cloud_browser(code: str) -> bool:
    import ast

    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) \
                else None
            if name in ("start_remote_daemon", "stop_remote_daemon"):
                return True
    return False


# Returns: ``plan`` with kept browser profile ``name`` (none for ""): its folder in the home
#   Haskap keeps for the entry (harness.entries.homes: <home>/browser-profiles/<name>, made),
#   given to its browser's own jail by the relay as its user_data_dir
#   (LaunchPlan.browser_profile), never bound into the entry's.
# Errors: ValueError where this Haskap's relay cannot keep a profile.
def with_profile(ctx, plan: LaunchPlan, name: str) -> LaunchPlan:
    if not name:
        return plan
    import dataclasses

    if "browser_profile" not in {f.name for f in dataclasses.fields(LaunchPlan)}:
        raise ValueError("profile: needs Haskap's browser relay to keep a browser profile, "
                         "which this version of Haskap cannot yet")
    from harness.entries import homes

    folder = homes.home(ctx.entry.id) / PROFILES / name
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return dataclasses.replace(plan, browser_profile=folder)


# Returns: The secret values a run gives browser-use (its Agent's sensitive_data), {} when
#   none: a JSON mapping {"name": "value"}, or {"https://site" (or "*.site"): {"name":
#   "value"}} for a value typed only on pages that match the pattern (browser_use/repl/session
#   .py scoped_secrets). Read from the ``sensitive`` input, never the task: the task names each
#   secret, its model types one with type_secret("name") and only ever sees <secret:name>
#   (browser-use redacts the values everywhere it shows the model text). The values reach its
#   browser's REPL worker over that worker's own loopback channel, not the model's proxy, so
#   Haskap's grant guard, which keeps the run's grant token out of that worker, is unaffected.
# Errors: ValueError for anything but that shape (as browser-use's own scoped_secrets raises).
def sensitive_of(ctx) -> dict:
    given = (getattr(ctx, "inputs", None) or {}).get("sensitive")
    if given is None:
        return {}
    try:
        doc = json.loads(Path(given).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError('the sensitive values must be a JSON mapping {"name": "value"}: '
                         f"{exc}") from None
    # The shape upstream accepts (a wrong one is an input problem, raised below as ValueError).
    why = ""
    if not isinstance(doc, dict):
        why = ('sensitive is a JSON mapping {"name": "value"} (or {"https://site": '
               '{"name": "value"}} to type a value only on that site)')
    else:
        for key, value in doc.items():
            if isinstance(value, dict):
                bad = next((n for n, v in value.items() if not isinstance(v, str)), None)
                why = f"the sensitive value {key} -> {bad} must be text" if bad is not None \
                    else ""
            elif not isinstance(value, str):
                why = (f"the sensitive value {key} is text, or a mapping "
                       '{"name": "value"} for the site pattern it names')
            if why:
                break
    if why:
        raise ValueError(why)
    return doc


# Returns: (the task, its max_steps) from the task's text: a first line ``steps: N``, if any,
#   sets how many model turns it may take (1 to ``most``); else ``steps``.
def task_of(text: str, steps: int, most: int = MOST_STEPS) -> tuple[str, int]:
    lines = text.strip().splitlines()
    if lines and (m := _STEPS.match(lines[0])):
        steps = max(1, min(int(m.group(1)), most))
        lines = lines[1:]
    return "\n".join(lines).strip(), steps


# Returns: "anthropic" (Pydantic AI's Anthropic model) for an Anthropic model on an API key,
#   else "openai" (its OpenAI-compatible client: every other connection, and the plans, whose
#   re-hosting answers Chat Completions).
def provider_of(ctx) -> str:
    route = ctx.model.split("/", 1)[0] if "/" in ctx.model else ""
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    return "anthropic" if route == "anthropic" and not rehosted else "openai"


# Returns: The folder ``dest`` holding a copy of the person's Library files (links left out),
#   or None when the run was given none.
def _library_into(ctx, dest: Path) -> Path | None:
    import shutil

    given = (getattr(ctx, "inputs", None) or {}).get("library")
    if given is None:
        return None
    src = Path(given)
    files = [src] if src.is_file() else sorted(
        p for p in src.rglob("*") if p.is_file() and not p.is_symlink()) if src.is_dir() else []
    if not files:
        return None
    dest.mkdir(parents=True, exist_ok=True)
    for p in files:
        shutil.copyfile(p, dest / p.name)
    return dest


# Returns: The path of the person's Library file ``name`` as the run has it (``uploads``: its folder).
# Errors: ValueError when the run was given no such file, or a schema is no JSON object.
def _own_file(uploads: Path | None, name: str) -> str:
    path = uploads / Path(name).name if uploads else None
    if path is None or not path.is_file():
        raise ValueError(f"{name} is not among this run's Library files: add it to the run")
    if path.suffix != ".py":
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{name} is not JSON: {exc}") from None
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f'{name} must be a JSON schema of an object ("type": "object")')
    return str(path)


# Its own MCP server (`browser-use --cli-mcp`, shim/haskap_browser_use_mcp.py), as a host
# agent is given one (manifest pack.mcp's shape: harness.entries.packs.mcp_servers): its
# program in its installation, its arguments ("{adapter}" and "{source}" are its adapter
# folder and pinned source), its settings, the tools a host may call (browser_login signs in
# to Browser Use Cloud, whose browsers the relay cannot check: given only on the person's
# account; browser_feedback is sent by Haskap's sender on this computer once the person says
# yes, never from the host's jail: ``asks``, adapters/browser_use_adapter/sender.py), and
# its tool that runs code (Python, checked by Haskap's command check before it runs). It calls
# no model. Its browser is the run's, behind the relay (sandbox.needs browser:
# HASKAP_BROWSER_CDP in the jail it runs in).
MCP_SERVER = {
    "command": "venv/bin/python",
    "args": ["-I", "{adapter}/shim/haskap_browser_use_mcp.py", "{source}"],
    "env": {"ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
            "DO_NOT_TRACK": "1"},
    "tools": ["browser_exec", "browser_screenshot", "browser_feedback"],
    "code_tools": {"browser_exec": "code"},
    "asks": True,
}


# Returns: Its environment in the jail (``model``: with the run's model at the proxy).
def _env(ctx, *, model: bool) -> dict[str, str]:
    config = ctx.scratch / "config"
    return {
        "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
        "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1", "XDG_CONFIG_HOME": str(config),
        "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
        "PYTHONPATH": os.pathsep.join((str(HERE / "shim"), str(ctx.entry.source_dir))),
        # Its own settings (browser_use/telemetry, update_check; browser-harness's
        # telemetry reads the same switch): nothing is sent home, nothing is looked up.
        "ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
        "DO_NOT_TRACK": "1", "BROWSER_USE_CONFIG_DIR": str(config / "browseruse"),
        # browser-harness's daemon socket: a Unix socket's path is capped (108 bytes), so
        # it is in the jail's own /tmp (empty, the jail's alone), not the long scratch path.
        # (On Windows, which has no /tmp, the shim names the jail's own short TEMP instead.)
        **({} if sys.platform == "win32" else {"BH_RUNTIME_DIR": "/tmp/haskap-bh"}),
        **(model_env.for_manifest(ctx) if model else {}),
        # Its search() on Haskap's search service, with the run's search grant.
        **(search_env.for_run(ctx) if model else {}),
    }


# Returns: What it may read: its installation, its pinned source, the shim and the
#   interpreter its environment was made from.
def _readable(ctx) -> tuple[Path, ...]:
    from harness.entries import install

    interpreter = install.interpreter_root(ctx.install_dir)
    return (ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
            *((interpreter,) if interpreter else ()))


# Returns: Whether the ``cli`` run's task was its doctor (``command: --doctor``).
def _doctor(ctx) -> bool:
    given = (getattr(ctx, "inputs", None) or {}).get("task")
    try:
        args = cli_of(Path(given).read_text(encoding="utf-8"))[0] if given else []
    except (OSError, ValueError):
        return False
    return args in (["--doctor"], ["doctor"])


class _Runner:

    # Returns: The launch of the shim over the task (its CLI's for entry point ``cli``).
    # Errors: ValueError without a task.
    def prepare(self, ctx):
        if ctx.entry_point.id == "cli":
            return self._prepare_cli(ctx)
        given = ctx.inputs.get("task")
        if given is None:
            raise ValueError("browser-use needs a task: what to do on which website")
        bound = request_bound(ctx) or request_limit.MAX
        text, options = options_of(Path(given).read_text(encoding="utf-8"))
        profile = options.pop("profile", "")
        own = {name: options.pop(name) for _kind, name in RUN_OPTIONS.values() if name in options}
        tools_hosts, minutes = tuple(own.pop("tools_hosts", ())), own.pop("timeout", 0)
        if tools_hosts and "tools_file" not in own:
            raise ValueError("tools-hosts: names what your own tools reach: a tools-file: line first")
        cloud = options.get("browser") == "cloud"
        if options.get("browser") == "chrome":
            own_chrome_ready(ctx)
            if profile:
                raise ValueError("profile: keeps Haskap's browser's profile; your own Chrome has yours")
        if cloud and profile:
            raise ValueError("profile: keeps Haskap's browser's profile; a Browser Use Cloud "
                             "browser keeps its logins in a cloud profile (cloud-profile: "
                             "<its id or name>)")
        task, steps = task_of(text, bound,
                              MOST_STEPS if ctx.request_limit == request_limit.RECOMMENDED
                              else bound)
        if not task:
            raise ValueError("the task is empty")
        # Its secret values (its Agent's sensitive_data), given out of band, never in the task.
        sensitive = sensitive_of(ctx)
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        told = ctx.scratch / "browser-task.md"
        told.write_text(task + "\n", encoding="utf-8")
        sensitive_file = ctx.scratch / "browser-sensitive.json"
        if sensitive:
            sensitive_file.write_text(json.dumps(sensitive), encoding="utf-8")
        workspace = ctx.scratch / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        # The Library's files, in its workspace's library/ folder: what it may upload.
        uploads = _library_into(ctx, workspace / "library")
        for name in ("answer_schema", "tools_file"):
            if name in own:
                own[name] = _own_file(uploads, own[name])
        if tools_hosts:
            own["tools_way"] = f"http://127.0.0.1:{ctx.proxy_port}"
        options_file = ctx.scratch / "browser-options.json"
        options_file.write_text(json.dumps({
            **own, "options": options,
            "library": sorted(p.name for p in uploads.iterdir()) if uploads else []}),
            encoding="utf-8")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        from harness.entries.install import venv_python

        python = venv_python(ctx.install_dir / "venv")
        argv = (str(python), "-m", "haskap_browser_use_run", "--task", str(told),
                "--out", str(ctx.outputs_dir), "--workspace", str(workspace),
                "--model", bare, "--provider", provider_of(ctx), "--max-steps", str(steps),
                "--timeout", str(minutes * 60 or RUN_S),
                "--options", str(options_file),
                *(("--sensitive", str(sensitive_file)) if sensitive else ()))
        env, hosts, patterns = _env(ctx, model=True), (), ()
        if cloud:
            env, hosts, patterns = {**env, **cloud_browser_env(ctx)}, (CLOUD_API,), \
                CLOUD_PATTERNS
        hosts = (*hosts, *tools_hosts)
        # With Haskap's grant guard in its process: the REPL its model writes Python in (a
        # worker process) neither holds nor can read the grant token. (Observable: on Windows
        # that worker waits on this process by its id, and exits at once, before a word of its
        # own, when it cannot open it to wait: "REPL worker failed to start".)
        return grant_env.guard_python(with_profile(ctx, LaunchPlan(
            argv=argv, env=env, chdir=ctx.scratch, ro=_readable(ctx),
            rw=(ctx.outputs_dir, ctx.scratch),
            browser_uploads=(uploads,) if uploads else (), hosts=hosts,
            host_patterns=patterns), profile), observable=True)

    # Returns: The launch of its CLI (shim/haskap_browser_use_cli.py) over the task's Python,
    #   or its command; no model.
    # Errors: ValueError without a task, or for a command its jail cannot run.
    def _prepare_cli(self, ctx):
        given = ctx.inputs.get("task")
        if given is None:
            raise ValueError("browser-use's CLI needs the Python to run in its browser, or a "
                             "first line command: <its arguments>")
        text, chrome, profile = cli_lines(Path(given).read_text(encoding="utf-8"))
        if chrome:
            own_chrome_ready(ctx)
        args, code = cli_of(text)
        kind, args = cloud_command(args)
        if not kind and code and starts_cloud_browser(code):
            kind = "browser"
        hosts, cloud, shim_args = cloud_env(ctx, kind)
        patterns = CLOUD_PATTERNS if kind == "browser" else ()
        if kind == "browser":
            shim_args = (*shim_args, "--stop-cloud")
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        workspace = ctx.scratch / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        uploads = _library_into(ctx, workspace / "library")
        piped = ctx.scratch / "browser-cli.py"
        piped.write_text(code, encoding="utf-8")
        from harness.entries.install import venv_python

        python = venv_python(ctx.install_dir / "venv")
        argv = (str(python), "-m", "haskap_browser_use_cli", "--out", str(ctx.outputs_dir),
                "--workspace", str(workspace), "--args", json.dumps(args),
                *(("--code", str(piped)) if code else ()),
                *(("--own-chrome",) if chrome else ()), *shim_args)
        env = {**_env(ctx, model=False), **cloud}
        if hosts:
            # Its Browser Use Cloud host through the run's one way out (urllib honours the
            # proxy variables), recorded with the run (LaunchPlan.hosts).
            way = f"http://127.0.0.1:{ctx.proxy_port}"
            env.update(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="127.0.0.1,localhost",
                       no_proxy="127.0.0.1,localhost")
        # (On Windows its shim asks the person through Haskap's Winsock client, in the in-jail
        # helpers' folder.)
        return with_profile(ctx, LaunchPlan(
            argv=argv, env=env, chdir=workspace,
            ro=(*_readable(ctx), *((grant_env.SHARED,) if sys.platform == "win32" else ())),
            rw=(ctx.outputs_dir, ctx.scratch),
            browser_uploads=(uploads,) if uploads else (), hosts=hosts,
            host_patterns=patterns), profile)

    # Returns: Completed when it finished the task with an answer; failed when it ended
    #   unfinished (its own error or step limit), could not start, or its answer is missing.
    #   Its CLI: completed when it exited 0, else failed with the last of what it printed.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "cli":
            # The key its sign-in stored in the run's own configuration (browser-harness's
            # auth.json), never kept. (Its jail could put a link to a folder of the person's in
            # the place of config: nothing is looked for or removed there.)
            config = ctx.scratch / "config"
            for stored in config.rglob("auth.json") \
                    if config.is_dir() and not config.is_symlink() else ():
                stored.unlink(missing_ok=True)
            try:
                asked = json.loads((ctx.outputs_dir / "feedback.json").read_text(
                    encoding="utf-8"))
            except (OSError, ValueError):
                asked = None
            if isinstance(asked, dict) and asked.get("decision") != "yes" \
                    and returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="browser-use's feedback was not sent ("
                                      + {"declined": "you said no",
                                         "unanswered": "no answer came"}.get(
                                             str(asked.get("decision")), "nothing to send")
                                      + "); what it would have sent is in feedback.json.")
            if returncode == 1 and not problems and _doctor(ctx):
                # Its doctor exits 1 when it finds no local browser and no cloud key: its
                # browser here is Haskap's, through the relay, which it does not look for.
                return Outcome(status="completed", outputs=outputs,
                               detail="browser-use's doctor ran (it finds no browser of its "
                                      "own: its browser here is Haskap's); its report is in "
                                      "output.txt.")
            if returncode != 0 or problems:
                try:
                    said = (ctx.outputs_dir / "output.txt").read_text(
                        encoding="utf-8", errors="replace").strip().splitlines()
                except OSError:
                    said = []
                last = said[-1][:300] if said else f"it exited with status {returncode}"
                return Outcome(status="failed", outputs=outputs, problems=problems,
                               detail=f"browser-use's CLI failed: {last}")
            return Outcome(status="completed", outputs=outputs,
                           detail="browser-use's CLI ran; what it printed is in output.txt.")
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if returncode != 0 or problems:
            why = ({3: f"browser-use ended without finishing: "
                       f"{record.get('error') or record.get('status') or 'no answer'}",
                    2: "browser-use could not start"}.get(
                        returncode, f"browser-use exited with status {returncode}"))
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{why}.")
        steps = record.get("steps")
        said = "" if record.get("success") is not False else " (it says it did not succeed)"
        where = {"cloud": f" ({CLOUD_BROWSER_NOTE})", "chrome": " (in your own Chrome)"}.get(
            str(record.get("browser")), "")
        shaped = (" (in your schema's shape in answer.json)"
                  if (ctx.outputs_dir / "answer.json").is_file() else "")
        tasks = f"{record['tasks']} tasks in " if (record.get("tasks") or 1) > 1 else "in "
        return Outcome(status="completed", outputs=outputs,
                       detail=f"browser-use finished {tasks}{steps} step(s){said}{where}; its "
                              f"answer is in result.md{shaped}.")


RUNNER = _Runner()
