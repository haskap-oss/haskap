# adapters/hermes_agent_adapter/runner.py
# Purpose: How Haskap starts Hermes Agent (NousResearch/hermes-agent, unmodified, from the
#   pinned source with its own locked dependencies on the pinned Python 3.14) and reads how it
#   ended. It runs with all of its features: nothing it can do is taken away; what it may do is
#   said by its risk tier (High), and its jail is the boundary for whatever no check sees.
#   Everything is set through its documented command line, configuration and variables
#   (website/docs in catalog_upstream/hermes-agent: reference/cli-commands.md,
#   user-guide/features/hooks.md, user-guide/features/web-search.md,
#   user-guide/features/browser.md, reference/mcp-config-reference.md,
#   user-guide/security.md, reference/environment-variables.md):
#   * solve, headless: `hermes chat --oneshot -Q --query-file TASK --format stream-json`, its
#     JSON events kept whole in its scratch for ``interpret``; its finite chat run answers the
#     task and exits with the turn's outcome (0 completed, 1 failed or stopped partway, 130
#     interrupted); "options:" and "environment:" lines above the task (choices.py) give its own
#     chat options and where its commands run (the working copy, a container of Haskap's
#     container daemon, or a sandbox in the person's own Modal or Daytona account).
#     batch: its own batch runner (batch_runner.py) on many prompts side by side, their
#     trajectories kept (startup/haskap_batch.py, choices.batch).
#     terminal: `hermes chat` (or another command of it) in a terminal in the person's browser.
#     Their local gateway (which every chat turn runs through) starts inside the jail, on
#     loopback, and ends with it. gateway: `hermes gateway run`, its messaging gateway
#     as a long-lived service Haskap runs while a bot is connected with who may message it
#     (harness.entries.services), answering through the bots connected.
#     cron: `hermes cron tick`, its due scheduled jobs, started by Haskap at each one's time
#     (harness.entries.schedules). extras: one Python extra installed into the home Haskap
#     keeps for it (extras.py, run by its own Python in its jail), started by its page's Setup.
#     Its editor and browser surfaces (surfaces.py, each upstream's own command, served while
#     the person uses it): acp, `hermes acp`, its ACP server, one for each editor connection
#     reaching the run through its preview (acp_connect.py is the command the editor starts on
#     this computer); dashboard, `hermes dashboard`, its web UI on its own port 9119; webapp,
#     its gateway serving the Webapp (webapp.enabled: the browser-hosted Desktop), opened signed
#     in through a one-use launch link its gateway mints, as `hermes webapp` opens it. Their
#     browser products (the dashboard's web UI, its Chat tab's TUI, the Webapp's renderer) are
#     built (by its extras entry point, before the run: first) by its own builders with its package manager's pinned Node and pnpm from its
#     pnpm-lock.yaml (each package checked against its integrity) once per pinned commit, kept
#     beside the home Haskap keeps for it (added.py: frontends/), and named by its prebuilt-bundle variables
#     (HERMES_WEB_DIST, HERMES_TUI_DIR, HERMES_WEBAPP_DIST); its messaging bots are left out of
#     those runs' .env, so their gateway never answers a bot its gateway service answers;
#   * every tool of its default toolsets (its CLI's own: files, terminal and background
#     processes, code execution, browser, web search and extraction, vision, image and speech,
#     memory, skills, session search, to-do, sub-agents, cron, its tool-search bridge
#     and the rest, each where its own availability checks let it; its clarify in its terminal
#     alone, as it has it, Haskap's question to the person in every run), and Haskap's page reading
#     and search as an MCP server (adapters/_shared/web_tool.py) on the run's search grant;
#   * what it learns and keeps persists across runs, as it intends ("grows with you"): its
#     memory (memories/), the skills it writes and improves (skills/), its scheduled jobs (cron/)
#     and session transcripts (sessions/) live in the home Haskap keeps for it
#     (harness.entries.homes, under Haskap's data root, bound read-write by the broker: manifest
#     sandbox.home), linked from its Hermes home; its session store (state.db, which it refuses
#     to open through a link) is copied in before a run and what the run added or changed is
#     merged back after it, so overlapping runs both keep theirs (sessions.py). The programs its own
#     processes run (which hold the run's grant and its bots' keys) are kept beside that home, where
#     only its extras entry point writes them (added.py), started by its page's Setup or by Haskap
#     before a run that needs one (first): its package manager's in packages/
#     (HERMES_RUNTIME_DIR: each artifact checked against its own lock's sha256), its Python extras in
#     python-extras/ (extras.py: a layer on its PYTHONPATH over its read-only environment, filled
#     only from its own uv.lock, each wheel checked against the sha256 there, those it pins only
#     as source built from that source in its jail). What its package manager installs on first use
#     in a run, and an extra one of its tools asks its own installer for (pm.ensure_import), works
#     in that run at once, in its scratch, as it intends (its environment records the pinned source
#     as its install: manifest install.record_source; it builds an environment of its own with its
#     uv, --frozen: every file checked against its uv.lock's hash, with no index, UV_NO_INDEX, and
#     a source build's build tools only from its installation's pinned copies, UV_FIND_LINKS:
#     build-wheels/); the next run has it from Haskap's step. `pip install` in a run (the pip on its
#     PATH is extras.py; anything not in its lock is refused, saying why, to it and in the run's
#     outcome, and listed in Setup) installs for its project: its later runs' commands and code have
#     it, its own processes never. The rest of its Hermes home (its configuration, gateway state,
#     logs, other caches) and HOME are the run's own, in its scratch, so two runs never share a
#     gateway;
#   * its one provider a custom endpoint at Haskap's proxy (the run's grant token as its key,
#     named by key_env, never a key), on every connection: Chat Completions on an API key,
#     OpenRouter, a local model and a plan re-hosted (harness.entries.rehost), Anthropic
#     Messages on an Anthropic key (api_mode);
#   * its own web_search through Haskap's recorded search: its SearXNG backend pointed at
#     Haskap's SearXNG-shaped search on the run's grant (search_service.SEARXNG_PATH), its
#     keyless rescue off so no search leaves that way; its web_extract on its own keyless
#     extract services and anything else it reads on the public web, through the jail's one way
#     out (manifest network.web: public: public addresses, ports 80 and 443, each connection
#     recorded and counted against the run's web limit);
#   * its browser tools on the browser Haskap runs for the run (manifest sandbox.needs:
#     browser: the relay's pinned browser on every platform), reached through the relay at its
#     CDP address (browser.cdp_url), each page checked, recorded and logins and payments held
#     for the person (harness.runtime.browser_relay);
#   * its computer use on the pinned desktop driver (install.toolchains: cua_driver, first on
#     its PATH and named by HERMES_CUA_DRIVER_CMD), on the virtual display of its own jail
#     (sandbox.needs: display);
#   * every source build (an extra its lock pins only as source, by extras.py or by its own
#     installer's uv) on the pinned build toolchain (install.toolchains: zig, cmake, ninja;
#     build_toolchain): its cc and c++ are the pinned Zig's, CMake's generator the pinned
#     Ninja, its toolchain file build-toolchain.cmake; in its extras run the computer's own
#     compilers and build tools are hidden from its jail (LaunchPlan.system_build_tools);
#   * every terminal command, any text it types into a process its terminal started
#     (process_manage), and the Python its code execution and browser tools run (execute_code,
#     browser_exec: shown to the check as `python3 -c ...`) checked first by Haskap's safety
#     check through its own pre_tool_call shell hook (the shared PreToolUse hook,
#     adapters/_shared/injail: exit 2 blocks), set fail_closed and pre-approved; calls through
#     its tool-search bridge fire the hook as the tool they call. Haskap's check is the
#     approval (its own approval prompts off, as no person is there to answer them; its
#     hard-coded blocklist still applies). Programs a script starts are inside the jail, which
#     reaches only Haskap's proxy, the browser relay and the public web through its way out;
#   * the run's grant kept from all of them: the bash its terminal runs (the first on its PATH,
#     pm/shell.py, and its SHELL for background processes) is Haskap's confined shell, sealed
#     read-only, which runs each command without the grant in a Landlock domain of its own;
#     and Haskap's start-up guard, first on its PYTHONPATH (startup/sitecustomize.py), makes
#     each of its processes holding the grant (its chat, gateway and workers) start every
#     program given no grant (its code execution's kernel, its browser code's harness, an MCP
#     server) in a domain of its own too, so none can read a holder's /proc environ or memory;
#   * its passive update checks, model-catalogue download and plugin update checks off, its
#     shared-metrics telemetry off (as by default), NVIDIA NeMo Relay given an empty plugins
#     file; the Python backends it would install on first use into its own (here read-only)
#     environment are installed with it (its lock's extras);
#   * its image generation on OpenAI's Images API at Haskap's proxy (image_gen.openai: the run's
#     grant; network.images: paid by the connection that makes images, inside the run's limit),
#     or on fal.ai when the person connected it;
#   * its own accounts (its Telegram, Discord and Slack bots, Nous Portal, fal.ai), connected on
#     its page's Setup (harness.entries.accounts), written into its .env for the run only (0600,
#     emptied when the run ends); its gateway answers only each bot's allowed users (never
#     everyone: GATEWAY_ALLOW_ALL_USERS false), and ignores anyone else, never sending a
#     pairing code (unauthorized_dm_behavior: ignore); with its GitHub token connected, what its
#     git commits is by the person (harness.github.person);
#   * its configuration, its hook allowlist and its .env bound read-only (LaunchPlan.sealed),
#     so nothing it does while it runs can change its settings or switch off its hook.
#   On Windows (sys.platform == "win32"), in Windows' sandbox, the same, said Windows' way:
#   * the bash it runs its commands with (HERMES_GIT_BASH_PATH, its own override) is
#     windows_bash.py, as upstream's, Git for Windows', cannot start there (its header says why):
#     each command without the grant, and no process holding it open to the jail's others
#     (confine.protect_process, in the start-up guard, agent_start.py and that bash);
#   * what names the way out, the browser relay or one of Haskap's sockets is a ${VARIABLE} in its
#     configuration, which it fills in (hermes_cli/config.py), as the jail puts their real
#     place in an environment, never in a file (_placed);
#   * what it keeps is reached by junctions (a symbolic link needs an administrator there), and
#     its pip and the pinned compilers are programs (harness.platform.windows.windows_launcher).
# Used by: harness.entries.run (loaded from this file as RUNNER), harness.entries.setup (its
#   Setup and what it keeps: home_listing, home_items, home_item_text, home_forget,
#   check_extra).

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

from adapters._shared import (
    grant_env,
    jail_path,
    model_env,
    own_sessions,
    passed_on,
    skills,
    terminal,
)
from adapters._shared.injail import plain_file
from adapters.hermes_agent_adapter import added, job_changes
from adapters.hermes_agent_adapter import choices as chosen
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored, run_database

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared" / "injail"
# Its JSON events (--format stream-json), kept whole in its scratch for ``interpret``.
EVENTS = "hermes-events.jsonl"
# What of its Hermes home persists across runs, in the home Haskap keeps for it: its memory
# and its skills.
KEPT = ("memories", "skills", "cron", "sessions")
# Its Python extras' layer and the pip on its PATH that fills it (extras.py).
EXTRAS_BIN = "extras-bin"
# What a run's own installs make in its scratch, new for each start of it and taken away when it ends:
# where its own installer (pm: pm/environments.py, pm/packages.py) works for an extra a tool asks for,
# under its Hermes home (its dependency state and environments, its uv cache and its download
# partials); its package manager's programs (STORE); the compilers' cache; what its sandbox elsewhere
# needs (AWAY_EXTRAS); its browser products, where the home has none, and the copy of its source they
# are built in. What is kept of them for later runs: added.py.
STORE = "tools"
AWAY_EXTRAS = "away-extras"
FRONTEND_TREE = "frontend-tree"
ZIG_CACHE = "zig-cache"
OF_THE_RUN = ("hermes-home/installs", "hermes-home/cache/uv", "hermes-home/cache/partials", STORE,
              ZIG_CACHE, AWAY_EXTRAS, "frontends", FRONTEND_TREE)
# The folder of its installation holding the build tools of the extras its lock pins only as
# source (manifest install.data and install.extra: each wheel by its pin).
BUILD_WHEELS = "build-wheels"
# The folder of the run's compiler programs (the pinned Zig's: build_toolchain).
BUILD_BIN = "build-bin"
# Its entry point that installs one Python extra (its page's Setup starts it).
EXTRAS_POINT = "extras"
# Its own terminal program, opened in the run's live preview (adapters/_shared/terminal.py).
TERMINAL = "terminal"
# Its batch runner on many prompts (startup/haskap_batch.py), and how that says it went.
BATCH = "batch"
BATCH_SAID = "batch-said.json"
EXTRAS_LOG = "extras-refused.jsonl"
# Its session store (session search over past runs), kept there too: it refuses to open its
# database through a link, so each run works on a copy, and what it added or changed is merged
# back when it ends, never copied over another run's (adapters/hermes_agent_adapter/sessions.py).
STATE_DB = "state.db"
# What is to be said of that history as the run began (in the run's scratch, sealed).
HISTORY_SAID = "history-said.txt"
# The run's baseline copy of it, in its scratch (what its merge compares against).
STATE_BASE = "state.base.db"
# The folder of the home Haskap keeps for it that is its package manager's store.
PACKAGES = "packages"
# The lines of a request to its extras entry point that name browser products to build and programs of
# its package manager to install (_Runner.first); its other words are for its pip.
ALSO = ("products:", "tools:")
# Its tools that run a command, those that type into one its terminal started (with the
# argument holding the text), and those that run Python (with the argument holding the code),
# each checked by Haskap first.
SHELL_TOOLS = ("terminal",)
INPUT_TOOLS = {"process_manage": "data"}
CODE_TOOLS = {"execute_code": "code", "browser_exec": "code"}
# The time its hook may take to answer (Haskap's check waits up to 90 seconds).
HOOK_TIMEOUT = 120
# The folder of its scratch holding the bash its terminal runs (Haskap's confined shell).
CONFINED_SHELL_DIR = "confined-shell"
# Haskap's start-up guard for its processes holding the grant (startup/sitecustomize.py), first
# on its PYTHONPATH, in this adapter's folder (read-only in its jail).
STARTUP = HERE / "startup"
# Its editor and browser surfaces (surfaces.py), each served while the person uses it, through
# Haskap's preview (manifest sandbox.preview): its ACP listener's port, its dashboard's own
# default port, and its Webapp's (upstream's default 9120) with the inner port its gateway
# serves it on behind surfaces.py (its own plumbing, not listed as a preview).
SURFACES = ("acp", "dashboard", "webapp")
ACP_PORT = 9118
DASHBOARD_PORT = 9119
WEBAPP_PORT = 9120
WEBAPP_INNER = 9130
# The browser products each surface needs (surfaces.PRODUCTS), kept per pinned commit in the
# home Haskap keeps for it, and the folder of its installation holding the workspace packages
# its import leaves out (apps/shared, apps/desktop: manifest install.data).
PRODUCTS = {"dashboard": ("web", "tui"), "webapp": ("web", "tui", "webapp"), "terminal": ("tui",)}
FRONTENDS = "frontends"
# The folders of that home its runs are given to write, each by itself: its session history beside
# them (STATE_DB) is Haskap's alone to write, once a run has ended, and no run can put a link in the
# place of it or of one of them. (And its project's own packages: added.project_home. The programs its
# own processes run are written by its extras entry point alone: added.SHARED.)
WRITTEN = KEPT
UPSTREAM_APPS = "upstream-apps/apps"
# Windows: the variable its configuration reads its provider's address from (see the header).
BASE_ENV = "HASKAP_HERMES_BASE"


# Returns: ``value`` as its configuration names it: on Windows the variable ``name`` that holds
#   it, as the jail puts a place's real address in the environment only.
def _placed(name: str, value: str) -> str:
    return "${" + name + "}" if sys.platform == "win32" else value


# Returns: The transport it speaks to the proxy for ``ctx`` (its api_mode): Anthropic Messages
#   on an Anthropic key (the proxy serves only that for Anthropic; its Anthropic SDK adds
#   /v1/messages to the proxy's root), Chat Completions on every other connection, re-hosted
#   plans among them (the proxy serves it for every other provider; its OpenAI SDK adds
#   /chat/completions).
def api_mode(ctx) -> str:
    from harness import providers
    from harness.providers import wire

    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return "anthropic_messages"
    return "chat_completions"


# Returns: The context window Haskap's catalogue records for ``ctx.model``, or None.
def _context(ctx) -> int | None:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:
        return None
    return int(c.context) if c is not None and c.context else None


# Returns: The command line of its pre_tool_call hook (split by it with shlex, or on Windows as
#   Windows splits one, and run without a shell): the shared PreToolUse hook with the system
#   Python (on Windows Haskap's own: a name is never aliased in a file).
def hook_command() -> str:
    from adapters._shared.injail import helper_bin

    if sys.platform == "win32":
        from harness.subscription import codex_runtime

        return subprocess.list2cmdline([codex_runtime.system_python(), "-I",
                                        str(SHARED / "pretooluse_hook.py"), str(SHARED)])
    return shlex.join(helper_bin.argv(SHARED / "pretooluse_hook.py", SHARED))


# Returns: {name: its MCP server entry} for Haskap's web tools on a run that holds a grant
#   for them (web_tool.servers), as its mcp_servers setting takes them; {} otherwise.
def _web(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    # Haskap's question to the person too (ask_tool), its call allowed as long as it waits.
    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform == "win32":
        from adapters.gemini_cli_adapter import runner as gemini

        # (Each value a variable of its environment: gemini.mcp_values, given in prepare.)
        own = gemini.windows_servers(own)
    return {name: {"command": s["command"], "args": list(s["args"]), "env": dict(s["env"]),
                   "enabled": True, "timeout": max(180, int(s.get("tool_timeout_s") or 0))}
            for name, s in own.items()}


# Returns: The address of Haskap's SearXNG-shaped search on the run's grant inside its jail
#   (its SEARXNG_URL), or "" for a run that may not search.
def searxng_url(ctx) -> str:
    from harness.entries import search_service

    if not ctx.search_token or ctx.search_refusal:
        return ""
    return model_env.base_url(ctx) + search_service.SEARXNG_PATH + ctx.search_token


# Returns: The CDP address of the browser Haskap runs for the run, inside its jail.
def cdp_url() -> str:
    from harness.runtime import browser_relay

    return f"http://127.0.0.1:{browser_relay.CDP_PORT}"


# The name of the preset its advisors are given in.
ADVISED = "advisors"


# Returns: The models that advise ``ctx``'s own (``names``), as its connection names them.
def advisors_of(ctx, names: list[str]) -> list[str]:
    route = ctx.model.split("/", 1)[0] + "/"
    return [n.removeprefix(route) for n in names]


# Returns: The run's whole Hermes configuration (its config.yaml; the person's is never read).
#   ``where``: its "terminal" section (choices.terminal_config), {} for the working copy itself;
#   ``given``: its task's lines (choices.choices), whose advisors are its Mixture of Agents' preset.
def config(ctx, where: dict | None = None, given: dict | None = None) -> dict:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    context = _context(ctx)
    base = _placed(BASE_ENV, model_env.base_url(ctx))
    model = {"default": bare, "provider": "custom", "base_url": base,
             # The grant token is read from this variable (never written here).
             "key_env": "HASKAP_GRANT", "api_mode": api_mode(ctx),
             **({"context_length": context} if context else {})}
    web = _web(ctx)
    return {
        "model": model,
        "approvals": {"mode": "off", "single_query_mode": "deny", "unattended_mode": "deny"},
        "hooks_auto_accept": True,
        "hooks": {"pre_tool_call": [{
            "matcher": "|".join((*SHELL_TOOLS, *INPUT_TOOLS, *CODE_TOOLS)),
            "command": hook_command(), "timeout": HOOK_TIMEOUT, "fail_closed": True}]},
        # Its web search is Haskap's recorded search (its SearXNG backend), and only that.
        "web": {"search_backend": "searxng", "keyless_rescue": False},
        "browser": {"cdp_url": _placed("BROWSER_CDP_URL", cdp_url())},
        # Its image generation: OpenAI's Images API at Haskap's proxy on the run's grant, paid by
        # the connection that makes images (manifest network.images); with fal.ai connected, its
        # own default (FAL) is used first.
        "image_gen": {"provider": "openai",
                      "openai": {"base_url": base, "key_env": "HASKAP_GRANT"}},
        "updates": {"check": False},
        "model_catalog": {"enabled": False},
        "plugins": {"auto_update_check_hours": 0, "auto_apply": False},
        # What it installs on first use goes to its store in the home Haskap keeps for it.
        "security": {"allow_lazy_installs": True},
        "telemetry": {"shared_metrics": {"enabled": False, "send": False}},
        # Its messaging gateway answers only the people the person allowed on each bot (the
        # account's who-may-talk-to-it field): anyone else is ignored, never sent a pairing
        # code (its default "pair" would let an allowed user, or the agent itself, approve a
        # stranger with `hermes pairing approve`).
        "unauthorized_dm_behavior": "ignore",
        **({"mcp_servers": web} if web else {}),
        # Where its terminal, files and code work, when the task says so (choices.py).
        **({"terminal": where} if where else {}),
        # The models that advise the run's own, each on its connection (role_models).
        **({"moa": {"presets": {ADVISED: {
            "reference_models": [{"provider": "custom", "model": n}
                                 for n in advisors_of(ctx, given["advisors"])],
            "aggregator": {"provider": "custom", "model": bare}, "fanout": given["advice"]}}}}
           if given and given["advisors"] else {}),
        # Its Webapp (the webapp entry point): served by its gateway on loopback, behind the
        # listener surfaces.py keeps on its outer port.
        **({"webapp": {"enabled": True, "host": "127.0.0.1", "port": WEBAPP_INNER}}
           if getattr(ctx.entry_point, "id", "") == "webapp" else {}),
    }


# Returns: The home Haskap keeps for it across runs (harness.entries.homes), as added.ready leaves it,
#   with the folders its runs write (WRITTEN) made.
def kept_home(ctx) -> Path:
    from harness.entries import homes

    home = added.ready(homes.home(ctx.entry.id), ctx.entry.source_dir)
    for name in WRITTEN:
        anchored.folder(home, name)
    return home


# What it keeps of its own work in skills/, and never reads as a skill (tools/skill_usage.py, tools/skills_sync.py,
# agent/curator.py, agent/skill_utils.py EXCLUDED_SKILL_DIRS).
BOOKS = frozenset((".usage.json", ".bundled_manifest", ".curator_state", ".curator_suppressed", ".curator_ledger.jsonl",
                   ".hub", ".archive", ".curator_backups", ".locks"))
# What of a scheduled job says what it does (cron/job_definition.py), and how the person is told it; the rest is when it
# ran and how that went.
JOB = (("script", "runs the script "), ("monitor_script", "looks with the script "), ("monitor_url", "looks at "),
       ("prompt", "is told "), ("schedule", "at "), ("skills", "with the skills "), ("skill", "with the skill "),
       ("workdir", "in "), ("deliver", "sends to "), ("failure_deliver", "sends failures to "), ("model", "model "),
       ("provider", "provider "), ("base_url", "model service "), ("enabled_toolsets", "tools "),
       ("context_from", "reads the output of "), ("origin", "origin "), ("no_agent", "without an agent: "),
       ("attach_to_session", "in the session "), ("reasoning_effort", "effort "), ("timezone", "time zone "),
       ("grace_minutes", "grace minutes "), ("catch_up", "catch up "), ("wrap_response", "wrap "),
       ("schedule_display", "shown as "))
JOBS_MOST, JOBS_COUNT = 4 << 20, 10_000


# Returns: The places of its home ``kept`` whose words its runs on every project read, what acts by itself first: its
#   scheduled jobs, its skills (one it brought itself, as it is in its pinned source, is not told) and its memory.
def _for_all(ctx, kept: Path) -> tuple:
    # (A file that is of no skill is told by its path: it reads some of those too, as DESCRIPTION.md.)
    def skill(rel: str, files: set[str]) -> str:
        if rel.split("/")[1] in BOOKS:
            return ""
        return next((p.name for p in Path(rel).parents if f"{p.as_posix()}/SKILL.md" in files), rel)

    def ours(rel: str, size: int) -> bool:
        with contextlib.suppress(OSError):
            return (ctx.entry.source_dir / rel).stat().st_size == size \
                and anchored.digest(kept, rel) == anchored.digest(ctx.entry.source_dir, rel)
        return False

    return (passed_on.Words("What Hermes Agent does at its times", lambda _room: _jobs_said(kept), acts=True),
            passed_on.Things("skills of Hermes Agent", kept, "skills", skill, ours),
            passed_on.Files("What Hermes Agent remembers", kept, "memories"))


# Returns: {all that says what one of its scheduled jobs does: that in short}.
# Errors: ValueError when that cannot be read.
def _jobs_said(kept: Path) -> dict[str, str]:
    data = anchored.read_bytes(kept, "cron/jobs.json", JOBS_MOST + 1)
    if data is None:
        return {}
    if len(data) > JOBS_MOST:
        raise ValueError("more jobs than are read")
    doc, out = json.loads(data), {}
    jobs = doc.get("jobs") or () if isinstance(doc, dict) else doc
    if len(jobs) > JOBS_COUNT:
        raise ValueError("more jobs than are read")
    for job in jobs:
        does = {k: v for k, _say in JOB if (v := job.get(k))}
        short = [f"{say}{cut}" for k, say in JOB if k in does and (
            cut := _cut(does[k].get("display") or does[k].get("expr") or does[k] if k == "schedule" and isinstance(does[k], dict)
                        else does[k], 100 if k == "prompt" else 40))]
        off = job.get("enabled") is False
        name = str(job.get("name") or job.get("id") or "")
        times = (job.get("repeat") or {}).get("times") if isinstance(job.get("repeat"), dict) else None
        out[json.dumps([name, off, times, does], sort_keys=True)] = \
            f"{_cut(name, 40)}{' (off)' if off else ''}: {'; '.join(short)}"
    return out


# Returns: The JSON value ``value`` in one line of at most ``most`` characters.
def _cut(value, most: int) -> str:
    line = " ".join((value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).split())
    return line if len(line) <= most else line[:most].rstrip() + "\u2026"


# Returns: What makes its git's commits the person's (harness.github.person), once their GitHub account
#   is connected here: its GitHub skill pushes them with it. {} without one.
def _by_the_person(ctx) -> dict[str, str]:
    from harness.entries import accounts
    from harness.github import person

    return person.variables() if accounts.env_for(ctx.entry.manifest).get("GITHUB_TOKEN") else {}


# Returns: Its .env's text for ``ctx``: the accounts the person connected for it
#   (harness.entries.accounts.env_for), one KEY="value" a line, its documented variables; and
#   never everyone allowed on its gateway (GATEWAY_ALLOW_ALL_USERS false: only each bot's
#   allowed users). On Windows its webhook servers' ports and hosts are left to its environment,
#   where Haskap gives each a port of the jail's own on loopback (harness.entries.inbound
#   .inside; its .env would be read over them).
def dotenv_text(ctx) -> str:
    from harness.entries import accounts

    lines = ['GATEWAY_ALLOW_ALL_USERS="false"']
    if ctx.entry_point.id == EXTRAS_POINT:
        return lines[0] + "\n"    # (It builds and installs programs: it needs no account.)
    bots = bot_variables(ctx.entry.manifest) if ctx.entry_point.id in SURFACES else set()
    if sys.platform == "win32":
        bots |= {name for i in ctx.entry.manifest.network.inbound
                 for name in (i.port_env, i.host_env)}
    for k, v in sorted(accounts.env_for(ctx.entry.manifest).items()):
        if k not in bots:
            lines.append(k + "=" + json.dumps(v))
    return "".join(line + "\n" for line in lines)


# Returns: The variables of its messaging bots' accounts (those its gateway service runs
#   with), which its editor and browser surfaces leave out of their .env.
def bot_variables(m) -> set[str]:
    from harness.entries import accounts

    ids = {i for p in m.entry_points for i in (p.service_accounts or ())}
    return {name for i in ids if i in accounts.ACCOUNTS
            for f in accounts.ACCOUNTS[i].fields for name in (f.env, *f.also)}


# Returns: The command its entry point ``point`` runs (after its Python and its `hermes`).
#   ``given``: its task's own options and first command (choices.choices).
def command_of(point: str, task: Path | None, given: dict | None = None) -> list[str]:
    given = given or {"options": [], "command": [], "advisors": []}
    # (Its Mixture of Agents is a model of its own by its preset's name.)
    chat = [*given["options"], *(("-m", f"moa:{ADVISED}") if given["advisors"] else ())]
    if point in ("gateway", "webapp"):
        return ["gateway", "run", "--quiet"]
    if point == "acp":
        return ["acp"]
    if point == "dashboard":
        return ["dashboard", "--no-open", "--host", "127.0.0.1", "--port", str(DASHBOARD_PORT),
                "--skip-build"]
    if point == "cron":
        return ["cron", "tick"]
    if point == TERMINAL:
        return given["command"] or ["chat", *chat,
                                    *(("--query-file", str(task)) if task else ())]
    return ["chat", "--oneshot", "-Q", "--query-file", str(task), "--format", "stream-json", *chat]


# Returns: The command line of its batch on the prompts ``given`` (choices.batch) names, its plan
#   written to the run's scratch.
# Errors: ValueError when the file a prompts: line names is not in the working copy.
def batch_command(ctx, python: Path, given: dict) -> list[str]:
    ws = ctx.workspace.resolve()
    if given["file"] and not ((p := (ws / given["file"]).resolve()).is_relative_to(ws)
                              and p.is_file()):
        raise ValueError(f"prompts: {given['file']} is not a file of your project")
    where, image = given["place"]
    plan = ctx.scratch / "batch.json"
    plan.write_text(json.dumps({
        "prompts": given["prompts"], "file": given["file"], "options": given["options"],
        "model": ctx.model.split("/", 1)[-1], "base_url": model_env.base_url(ctx),
        "api_mode": api_mode(ctx), "service": chosen.SERVICES.get(where, ("",))[0], "image": image,
        "outputs": str(ctx.outputs_dir), "scratch": str(ctx.scratch)}), encoding="utf-8")
    return [str(python), str(STARTUP / "haskap_batch.py"), str(plan)]


# The longest a sandbox in the person's Modal or Daytona account lives: a day, Modal's own limit.
AWAY_LIFE = 86400


# Returns: (the variables of its processes, what its Python needs from its uv.lock) for work at
#   ``place`` (choices.choices), nothing for the working copy or a container here.
# Errors: ValueError when the person connected no account with the service.
def away_of(ctx, place: tuple[str, str]) -> tuple[dict[str, str], tuple[str, ...]]:
    from harness.entries import accounts

    if place[0] not in chosen.SERVICES:
        return {}, ()
    name, account, needs = chosen.SERVICES[place[0]]
    names = [f.env for f in accounts.ACCOUNTS[account].fields]
    if not set(names) & accounts.env_for(ctx.entry.manifest).keys():
        raise ValueError(f"a {name} sandbox needs your own {name} account: connect {name} in "
                         "Hermes Agent's Setup")
    # (In its batch each prompt's sandbox is its own, empty, as upstream has it.)
    return {**({} if ctx.entry_point.id == BATCH else {"HASKAP_HERMES_SEND": str(ctx.workspace)}),
            "HASKAP_HERMES_LIFE": str(min(ctx.entry_point.timeout_s, AWAY_LIFE))}, needs


# Returns: Where the browser products of its pinned commit are kept in the home ``kept``.
def frontends(entry, kept: Path) -> Path:
    return added.programs(kept) / FRONTENDS / str(entry.manifest.upstream.commit)[:12]


# Returns: The products entry point ``point`` opened with ``given`` (choices.choices) needs.
def products_of(point: str, given: dict) -> tuple[str, ...]:
    if point == TERMINAL and "--tui" not in (*given["options"], *given["command"]):
        return ()
    return PRODUCTS.get(point, ())


# Returns: The options of surfaces.py that name ``products``, kept in ``cache`` and, those that are not,
#   built there from a writable copy of its source in the run's scratch.
def _product_options(ctx, products: tuple[str, ...], cache: Path) -> list[str]:
    return ["--products", ",".join(products), "--cache", str(cache),
            "--tree", str(ctx.scratch / FRONTEND_TREE),
            "--apps", str(ctx.install_dir / UPSTREAM_APPS), "--src", str(ctx.entry.source_dir)]


# Returns: The command line that starts surface ``point`` (acp, dashboard or webapp) through
#   surfaces.py (its terminal's TUI too) with Hermes' own Python, ``inner`` (its `hermes` command)
#   after it: the browser ``products`` it needs from ``kept``'s FRONTENDS, where Haskap's step built
#   them (_Runner.first), or built for this run alone where it did not; and its listener's settings.
def surface_command(ctx, point: str, python: Path, inner: list[str], kept: Path,
                    products: tuple[str, ...]) -> list[str]:
    from adapters.hermes_agent_adapter import surfaces

    s = ctx.scratch
    own = [str(python), str(HERE / "surfaces.py"),
           "acp" if point == "acp" else ("webapp" if point == "webapp" else "build")]
    if products:
        cache = frontends(ctx.entry, kept)
        own += _product_options(ctx, products, cache if all(surfaces.built(cache, p) for p in products)
                                else s / FRONTENDS)
    if point == "acp":
        own += ["--port", str(ACP_PORT), "--workspace", str(ctx.workspace),
                "--log", str(s / "acp-stderr.log")]
    if point == "webapp":
        own += ["--port", str(WEBAPP_PORT), "--inner", str(WEBAPP_INNER),
                "--home", str(s / "hermes-home")]
    return [*own, "--", *inner]


# Returns: (the folder of the run's pip, which runs extras.py with its own Python on its uv.lock and
#   installs in ``home``'s layer; its settings), for ``ctx``: beside what its environment and the folders
#   ``there`` have, with the compilers' cache ``zig``.
def extras_pip(ctx, python: Path, scratch: Path, home: Path, there: tuple[Path, ...],
               zig: Path) -> tuple[Path, dict]:
    pip_bin = scratch / EXTRAS_BIN
    pip_bin.mkdir(parents=True, exist_ok=True)
    env = {"HASKAP_EXTRAS_HOME": str(home), "HASKAP_EXTRAS_LOCK": str(lock_path(ctx.entry)),
           "HASKAP_EXTRAS_BASE": os.pathsep.join(map(str, (base_site(ctx.install_dir), *there))),
           "HASKAP_EXTRAS_LOG": str(scratch / EXTRAS_LOG),
           "HASKAP_EXTRAS_BUILD_WHEELS": str(ctx.install_dir / BUILD_WHEELS),
           "ZIG_GLOBAL_CACHE_DIR": str(zig), "ZIG_LOCAL_CACHE_DIR": str(zig)}
    # Its settings in the script itself, so a tool that trims its environment still has them.
    if sys.platform == "win32":
        from harness.platform.windows import windows_launcher

        own = str(HERE / "extras.py")
        source = "\n".join([
            "# Written by Haskap (adapters/hermes_agent_adapter/runner.py): extras.py's pip.",
            "import os", "import runpy", "import sys", f"os.environ.update({env!r})",
            f"sys.argv = [{own!r}, 'pip', *sys.argv[1:]]",
            f"runpy.run_path({own!r}, run_name='__main__')"]) + "\n"
        for name in ("pip", "pip3"):
            windows_launcher.write_program(pip_bin / f"{name}.exe", str(python), source)
        return pip_bin, env
    text = "#!/bin/sh\n" + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + \
        f" exec {shlex.quote(str(python))} -I {shlex.quote(str(HERE / 'extras.py'))} pip " \
        '"$@"\n'
    for name in ("pip", "pip3"):
        f = pip_bin / name
        f.write_text(text, encoding="utf-8")
        f.chmod(0o755)
    return pip_bin, env


# The pinned build toolchain of a source build (config/toolchains.yaml: zig, cmake, ninja;
# manifest install.toolchains): programs named as a build looks for them, each running Zig's.
ZIG_PROGRAMS = {"cc": "cc", "gcc": "cc", "clang": "cc", "c++": "c++", "g++": "c++",
                "clang++": "c++", "ar": "ar", "ranlib": "ranlib"}


# Returns: (the folders for its PATH: the run's compiler programs, each `zig cc`, `zig c++`,
#   `zig ar` or `zig ranlib` of the pinned Zig, then the pinned CMake's and Ninja's; the
#   variables that name them to a build: CC, CXX, AR, LDSHARED for setuptools; CMake's
#   generator Ninja; Zig's cache ``cache``, where its libc and libc++ are built once), for ``ctx``
#   with its scratch ``scratch``. Nothing when the entry names no pinned Zig.
def build_toolchain(ctx, scratch: Path, cache: Path) -> tuple[list[str], dict]:
    from harness.runtime import toolchains

    names = ctx.entry.manifest.install.toolchains
    if "zig" not in names:
        return [], {}
    decl = toolchains.declared()

    def program(name: str) -> Path:
        return toolchains.pinned_tool_home(name) / str((decl.get(name) or {}).get("binary", name))

    zig = program("zig")
    bin_dir = scratch / BUILD_BIN
    bin_dir.mkdir(parents=True, exist_ok=True)
    windows = sys.platform == "win32"
    for name, sub in ZIG_PROGRAMS.items():
        f = bin_dir / name
        if windows:
            from harness.platform.windows import windows_launcher
            from harness.subscription import codex_runtime

            windows_launcher.write_command(f.with_name(f"{name}.exe"), [str(zig), sub],
                                           codex_runtime.system_python())
            continue
        f.write_text(f"#!/bin/sh\nexec {shlex.quote(str(zig))} {sub} \"$@\"\n", encoding="utf-8")
        f.chmod(0o755)
    folders, end = [str(bin_dir)], ".exe" if windows else ""
    env = {"CC": str(bin_dir / f"cc{end}"), "CXX": str(bin_dir / f"c++{end}"),
           "AR": str(bin_dir / f"ar{end}"), "HASKAP_RANLIB": str(bin_dir / f"ranlib{end}"),
           # CMake's toolchain file (it reads this variable from the environment): the same
           # programs, and the build option a pinned package needs with them.
           "CMAKE_TOOLCHAIN_FILE": str(HERE / "build-toolchain.cmake"),
           **({} if windows else {"LDSHARED": f"{bin_dir / 'cc'} -pthread -shared",
                                  "LDCXXSHARED": f"{bin_dir / 'c++'} -pthread -shared"}),
           "ZIG_GLOBAL_CACHE_DIR": str(cache), "ZIG_LOCAL_CACHE_DIR": str(cache)}
    if "cmake" in names:
        folders.append(str(program("cmake").parent))
    if "ninja" in names:
        folders.append(str(program("ninja").parent))
        env.update(CMAKE_GENERATOR="Ninja", CMAKE_MAKE_PROGRAM=str(program("ninja")))
    return folders, env


# Returns: The lines of text file ``path`` ([] when there is none).
def _lines(path: Path) -> list[str]:
    try:
        return [x for x in path.read_text(encoding="utf-8", errors="replace").splitlines()
                if x.strip()]
    except OSError:
        return []


# Returns: Its own uv.lock (in its pinned source), what its extras are installed from.
def lock_path(entry) -> Path:
    return entry.source_dir / "uv.lock"


# Returns: The site-packages of its read-only environment in installation ``install_dir``.
def base_site(install_dir: Path) -> Path:
    from harness.entries import install

    venv = install_dir / "venv"
    return next(iter(install.venv_site_packages(venv)),
                venv / ("Lib" if sys.platform == "win32" else "lib/python3.14") / "site-packages")


# Makes ``place`` lead to the folder ``target`` (skills.link_to: a symbolic link, on Windows a
#   junction), unless it does already.
def _keep(target: Path, place: Path) -> None:
    if not (place.is_symlink() or (sys.platform == "win32" and place.is_junction())):
        skills.link_to(target, place)


# Returns: What its pip refused to install in this run, [(request, why)] (at most 20), from the log it
#   wrote in the run's scratch.
def _refusals(ctx) -> list[tuple[str, str]]:
    try:
        lines = plain_file.read_text(ctx.scratch / EXTRAS_LOG, within=ctx.scratch).splitlines()
    except (OSError, ValueError):
        return []
    said = []
    for line in lines[:20]:
        try:
            row = json.loads(line)
            said.append((str(row["request"])[:500], str(row["why"])[:2000]))
        except (ValueError, KeyError, TypeError):
            continue
    return said


# Returns: What Haskap refused to install for it in this run (its pip's refusals), as a
#   sentence for its outcome, or "".
def refused_in_run(ctx) -> str:
    said = [f"{request} ({why})" for request, why in _refusals(ctx)]
    return (" Haskap refused to install: " + "; ".join(said) + ".") if said else ""


# Returns: The name of the project ``ctx`` works on in what it keeps (harness.entries.project_names): its
#   working copy's where none was said.
def project_of(ctx) -> str:
    from harness.entries import project_names

    return ctx.project or project_names.of(ctx.workspace)


# Makes ``shell`` (the bash its terminal runs) give each command the packages of its project in ``own`` too,
#   after all it has: their programs last on its PATH, their modules last on its PYTHONPATH.
# Returns: ``shell``.
def _with_project(shell: Path, own: Path) -> Path:
    if sys.platform == "win32":
        return shell  # windows_bash.py does it, by HASKAP_PROJECT_EXTRAS.
    lines = plain_file.read_text(shell, within=shell.parent).splitlines()
    for name, part in (("PATH", "bin"), ("PYTHONPATH", "site-packages")):
        place = shlex.quote(str(own / part))
        lines.insert(-1, f'case ":${name}:" in *:{place}:*) ;; '
                        f'*) export {name}="${{{name}:+${name}:}}"{place} ;; esac')
    from adapters._shared import host_agents

    return host_agents.safe_write_program(shell, "\n".join(lines) + "\n")


# Returns: (the words of request ``text`` for its pip, the browser products to build, the programs of its
#   package manager to install).
def setup_request(text: str) -> tuple[list[str], list[str], list[str]]:
    words: list[str] = []
    also: dict[str, list[str]] = {k: [] for k in ALSO}
    for line in text.splitlines():
        head, *rest = line.split() or [""]
        if head in ALSO:
            also[head] += rest
        else:
            words += line.split()
    return words, *(also[k] for k in ALSO)


# Returns: The command its extras entry point runs for the request in ``task``: extras.py's pip on it, or,
#   for one that names products or programs too, each part after the other (extras.py steps).
def extras_command(ctx, python: Path, task: Path, kept: Path) -> list[str]:
    own = [str(python), "-I", str(HERE / "extras.py")]
    words, products, tools = setup_request(task.read_text(encoding="utf-8"))
    if not products and not tools and len(words) < 2:
        return [*own, "pip", "install", "--haskap-request-file", str(task)]
    hermes = [str(python), str(ctx.entry.source_dir / "hermes")]
    products = tuple(p for p in PRODUCTS["webapp"] if p in products)
    # (One that fails keeps none of the others from being installed.)
    steps = [*([[*own, "each", *words]] if words else []),
             *([*hermes, "pm", "install", t] for t in tools),
             *([[str(python), str(HERE / "surfaces.py"), "build",
                 *_product_options(ctx, products, frontends(ctx.entry, kept)), "--",
                 str(python), "-c", ""]] if products else [])]
    plan = ctx.scratch / "steps.json"
    plan.write_text(json.dumps(steps), encoding="utf-8")
    return [*own, "steps", str(plan)]


# Checks Python extra ``request`` (hermes-agent[NAME] or a package its uv.lock pins) for its
# page's Setup, before Setup starts its extras entry point, which installs it in its jail.
# Returns: {"packages": [the names it brings], "source": [those its lock pins only as source,
#   built in the run]}.
# Errors: ValueError (extras.Refused, recorded in its home), saying why, for anything its lock
#   does not pin.
def check_extra(entry, home: Path, request: str) -> dict:
    from adapters.hermes_agent_adapter import extras

    pkgs = extras.check(added.programs(home), lock_path(entry), request)
    tags = extras.supported_tags()
    return {"packages": [p["name"] for p in pkgs],
            "source": [p["name"] for p in pkgs if extras.wheel_for(p, tags).get("source")]}


# Returns: The bash its commands run in on Windows, written as ``folder``/bash.exe: a program
#   (harness.platform.windows.windows_launcher) that runs windows_bash.py on Haskap's own Python.
# Errors: ValueError when the pinned BusyBox, whose bash it is, is not installed.
def write_windows_bash(folder: Path) -> Path:
    from harness.platform.windows import windows_launcher
    from harness.subscription import codex_runtime

    source = "\n".join([
        "# Written by Haskap (adapters/hermes_agent_adapter/runner.py): windows_bash.py.",
        "import sys",
        f"sys.path[:0] = [{str(SHARED)!r}, {str(HERE)!r}]",
        "import windows_bash",
        f"sys.exit(windows_bash.main(sys.argv[1:], {str(_busybox())!r}))"]) + "\n"
    return windows_launcher.write_program(Path(folder) / "bash.exe",
                                          codex_runtime.system_python(), source)


# Returns: The pinned BusyBox.
# Errors: ValueError when it is not installed.
def _busybox() -> Path:
    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        raise ValueError("Hermes Agent's commands need a bash on Windows, Haskap's pinned BusyBox, "
                         "which is not installed yet: .\\setup.ps1 install busybox installs it")
    return found


# Returns: What its jail must also read on Windows: its bash's BusyBox, and this PC's git.
def _windows_ro() -> tuple[Path, ...]:
    return (_busybox().parent, *jail_path.git_folder())


# Returns: On Windows, the values of Haskap's MCP servers, which its configuration names (_web).
def _mcp_values(ctx) -> dict[str, str]:
    from adapters.gemini_cli_adapter import runner as gemini

    return gemini.mcp_values(ctx)


class _Runner:

    # Returns: The LaunchPlan of its entry point: solve (its CLI on the task, its JSON events
    #   written to its scratch), gateway (its messaging gateway, until stopped) or cron (its due
    #   scheduled jobs), with the run's configuration in its Hermes home, what it keeps linked to
    #   the home Haskap keeps for it, and its connected accounts in its sealed .env.
    # Errors: ValueError when it is not installed as pinned, or solve has no task.
    def prepare(self, ctx):
        point = ctx.entry_point.id
        task = ctx.inputs.get("task")
        if point == "solve" and task is None:
            raise ValueError("Hermes Agent needs a task")
        opened = point == TERMINAL
        text = Path(task).read_text(encoding="utf-8") if task else ""
        many = chosen.batch(text) if point == BATCH else None
        given = chosen.choices(text, opened) if point in ("solve", TERMINAL) \
            else chosen.choices("", True)
        if many:
            given["place"] = many["place"]
        if point == "solve" and not given["task"]:
            raise ValueError("Hermes Agent needs a task below its options: and environment: lines")
        away, needs = away_of(ctx, given["place"])
        from harness.entries import install

        windows = sys.platform == "win32"
        python = install.venv_python(ctx.install_dir / "venv")
        if not python.exists():
            raise ValueError("the pinned Hermes Agent is not installed")
        # (Its own installer adds an extra a tool asks for only where the record names this source.)
        install.name_source(ctx.entry, ctx.install_dir)
        src = ctx.entry.source_dir
        s = ctx.scratch
        home, hermes, tmp = s / "home", s / "hermes-home", s / "tmp"
        for d in (home, hermes, tmp):
            d.mkdir(parents=True, exist_ok=True)
        kept = kept_home(ctx)
        for name in KEPT:
            _keep(kept / name, hermes / name)
        # (Of an earlier start of this run nothing is obeyed that its agent could write.)
        for rel in OF_THE_RUN:
            anchored.remove(s, rel)
        ours = point == EXTRAS_POINT
        store = added.programs(kept) / PACKAGES if ours else s / STORE
        if not ours:
            added.seed(kept, store, skills.link_to)
        if not (hermes / STATE_DB).exists():
            from adapters.hermes_agent_adapter import sessions

            try:
                began = sessions.start_copy(kept / STATE_DB, hermes / STATE_DB, s / STATE_BASE,
                                            ctx.workspace)
            except run_database.NoSandbox as exc:
                raise ValueError(f"its session history is kept as it is, but cannot be given to this run: {exc.strerror}") \
                    from None
            anchored.put_bytes(s, HISTORY_SAID, began.encode())
        if not ours:
            # Which scheduled jobs there are, for its end to name what this run made of them.
            job_changes.begins(kept, s)
        conf, allow, dotenv = (hermes / "config.yaml", hermes / "shell-hooks-allowlist.json",
                               hermes / ".env")
        conf.write_text(yaml.safe_dump(config(ctx, chosen.terminal_config(
            given["place"], min(ctx.entry_point.timeout_s, AWAY_LIFE), each=many is not None), given), sort_keys=False),
            encoding="utf-8")
        # Its hook approved ahead (hooks.md, manual allowlisting), so it never waits to ask.
        allow.write_text(json.dumps({"approvals": [
            {"event": "pre_tool_call", "command": hook_command()}]}, indent=2) + "\n",
            encoding="utf-8")
        # Its connected accounts, only for this run: 0600, read-only in its jail, emptied when
        # the run ends (interpret).
        fd = os.open(dotenv, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(dotenv_text(ctx))
        relay = s / "relay-plugins.toml"
        relay.write_text("", encoding="utf-8")
        # The bash its terminal runs every command with (it takes the first bash on its PATH,
        # pm/shell.py; its background processes its SHELL, tools/environments/local.py
        # _find_shell): Haskap's confined shell, in a folder sealed read-only, so no command
        # can read its environment or memory, nor its gateway's, through /proc.
        from adapters._shared import host_agents

        shell = write_windows_bash(s / CONFINED_SHELL_DIR) if windows else \
            host_agents.write_confined_shell(s / CONFINED_SHELL_DIR)
        # Its Python extras, which Setup added: read by its own processes. What its agent installs
        # with pip is its project's (own), for the programs its agent starts: its shell and its code
        # name it after all else (_with_project, startup/sitecustomize.py), its own processes never.
        from adapters.hermes_agent_adapter import extras

        layer = extras.site_dir(added.programs(kept))
        own = None if ours else added.project_home(kept, project_of(ctx)) / extras.LAYER
        zig = layer.parent / ZIG_CACHE if ours else s / ZIG_CACHE
        pip_bin, extras_env = extras_pip(
            ctx, python, s, added.programs(kept) if ours else own.parent, () if ours else (layer,),
            zig if ours else own / ZIG_CACHE)
        if own is not None:
            shell = _with_project(shell, own)
        if ours:
            # Its extras entry point: what Setup asked for, or a run needs (first), installed (and
            # built from its source where its lock pins only that) with its own Python, here.
            if task is None:
                raise ValueError("Hermes Agent's extras entry point needs the extra to add")
            inner = extras_command(ctx, python, Path(task), kept)
        elif many:
            inner = batch_command(ctx, python, many)
        else:
            asked = None
            if given["task"]:
                asked = s / "task.md"
                asked.write_text(given["task"] + "\n", encoding="utf-8")
            inner = [str(python), str(src / "hermes"), *command_of(point, asked, given)]
        if given["command"] and given["command"][0] != "chat" and "--tui" not in given["command"]:
            # Its commands, one after another, until the person leaves (commands.py).
            inner = ["/usr/bin/python3", "-I", str(HERE / "commands.py"),
                     shlex.join(given["command"]), "--", str(python), str(src / "hermes")]
        products = products_of(point, given)
        if point in SURFACES or products:
            inner = surface_command(ctx, point, python, inner, kept, products)
        away_site = None
        if needs and not added.present(extras.load_lock(lock_path(ctx.entry)), list(needs),
                                       base_site(ctx.install_dir), layer):
            # What its Python needs for a sandbox elsewhere, from its own uv.lock (extras.py), where
            # Haskap's step did not add it (first): for this run alone, before anything else starts.
            away_site = extras.site_dir(s / AWAY_EXTRAS)
            inner = ["/bin/sh", "-c", ('p="$1"; h="$2"; n="$3"; shift 3; '
                                       'HASKAP_EXTRAS_HOME="$h" "$p" -I "$HASKAP_EXTRAS" pip install '
                                       '-q $n >&2 || exit 1; exec "$@"'), "sh", str(python),
                     str(s / AWAY_EXTRAS), " ".join(needs), *inner]
        # A shell started as `exec`, the arguments passed as arguments: its output kept whole
        # (on Windows, which has no /bin/sh, agent_start.py does that).
        # (Its batch prints how far it is, which the run's log and graph show.)
        argv = list(terminal.command(ctx, inner, "Hermes Agent")) if opened \
            else ["/usr/bin/python3", "-I", str(SHARED / "agent_start.py"), *inner] if windows \
            else inner if many \
            else ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        searx = searxng_url(ctx)
        from harness.runtime import toolchains

        tools = [toolchains.pinned_tool_home(n) for n in ctx.entry.manifest.install.toolchains]
        build_bin, build_env = build_toolchain(ctx, s, zig)
        env = {
            "HOME": str(home), "TMPDIR": str(tmp), "LANG": "C.UTF-8",
            **({"TERM": "xterm-256color", "COLORTERM": "truecolor"} if opened
               else {"TERM": "dumb", "NO_COLOR": "1"}),
            **({"HERMES_GIT_BASH_PATH": str(shell), BASE_ENV: model_env.base_url(ctx),
                **_mcp_values(ctx)} if windows else {"SHELL": str(shell)}),
            # Haskap's confined shell first: the bash its terminal finds (see above).
            # Its pip (installing its Python extras from its uv.lock) and the scripts its
            # extras brought next; its pinned tools (computer use's desktop driver).
            # Then the pinned build toolchain (its cc and c++ are Zig's; CMake and Ninja).
            "PATH": jail_path.jail_path(shell.parent, pip_bin, layer.parent / "bin", *tools,
                                        *build_bin, git=True),
            # Computer use's desktop driver: the pinned one (its documented override).
            **({"HERMES_CUA_DRIVER_CMD": str(toolchains.pinned_tool_home("cua_driver")
                                             / ("cua-driver.exe" if windows else "cua-driver"))}
               if "cua_driver" in ctx.entry.manifest.install.toolchains else {}),
            # Haskap's start-up guard first (STARTUP: every program a process of its holding
            # the grant starts without it is confined), then its source, then its Python
            # extras' layer (over its read-only environment).
            "PYTHONPATH": os.pathsep.join(map(str, (STARTUP, src, layer,
                                                    *((away_site,) if away_site else ())))),
            "PYTHONDONTWRITEBYTECODE": "1",
            "HERMES_HOME": str(hermes), "HERMES_ACCEPT_HOOKS": "1",
            # Its package manager's store: what the home Haskap keeps for it has, and what it
            # installs on first use (each artifact checked against its own lock's sha256).
            "HERMES_RUNTIME_DIR": str(store),
            "HERMES_NEMO_RELAY_PLUGINS_TOML": str(relay),
            "BROWSER_CDP_URL": cdp_url(),
            **({"SEARXNG_URL": searx} if searx else {}),
            "HASKAP_STREAM": str(s / EVENTS),
            # The grant token, named only in its configuration's key_env (never a key); its
            # confined shell leaves it out of every command (HASKAP_CLIENT_ONLY), as its own
            # scrubbing does.
            "HASKAP_GRANT": ctx.proxy_token,
            **grant_env.kept("HASKAP_GRANT"),
            # Read by its hook (which inherits its environment).
            "HASKAP_SHELL_TOOLS": json.dumps(list(SHELL_TOOLS)),
            "HASKAP_INPUT_TOOLS": json.dumps(INPUT_TOOLS),
            "HASKAP_CODE_TOOLS": json.dumps(CODE_TOOLS),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            **extras_env, "HASKAP_EXTRAS": str(HERE / "extras.py"),
            **({"HASKAP_PROJECT_EXTRAS": str(own)} if own is not None else {}),
            # Its own installer (an extra a tool asks for): every file from its uv.lock as it
            # pins it (uv --frozen checks each against the lock's hash), and a source build's
            # build tools only from its installation's pinned copies, never an index (both are
            # uv settings its installer passes on: pm/index_config.py).
            "UV_NO_INDEX": "1", "UV_FIND_LINKS": str(ctx.install_dir / BUILD_WHEELS),
            # A source build's compilers and build programs: the pinned toolchain, never the
            # computer's own (build_toolchain).
            **build_env,
            **_by_the_person(ctx),
            **away,
        }
        if not ours:
            passed_on.started(own_sessions.place(ctx), *_for_all(ctx, kept))
        interpreter = install.interpreter_root(ctx.install_dir)
        shared = tuple(added.programs(kept) / n for n in added.SHARED)
        # (Its extras entry point works on nothing of the project's, and none of its agent's memory.)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=s if ours else ctx.workspace,
                          ro=(ctx.install_dir, src, SHARED, HERE, *(() if ours else shared),
                              *((Path(task),) if task else ()),
                              *tools, *((interpreter,) if interpreter else ()),
                              *(_windows_ro() if windows else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, s,
                              *(shared if ours else (*(kept / n for n in WRITTEN), own))),
                          sealed=(conf, allow, dotenv, shell.parent,
                                  *(p for p in (s / HISTORY_SAID, s / job_changes.BEGAN) if p.is_file())),
                          # Its Webapp's inner port (behind surfaces.py's listener).
                          preview_exclude=(WEBAPP_INNER,) if point == "webapp" else (),
                          # Its extras are built with the pinned toolchain alone: the
                          # computer's own compilers are hidden from that jail.
                          system_build_tools=not ours or not setup_request(text)[0],
                          # Its advisors, each a model of the run's own connection, which the
                          # proxy checks and holds to the run's limits as the run's model.
                          role_models={n: n for n in advisors_of(ctx, given["advisors"])
                                       if n != advisors_of(ctx, [ctx.model])[0]},
                          container_daemon=given["place"][0] == chosen.DOCKER)

    # Returns: What Haskap's own step (its extras entry point, harness.entries.run) must do before a run of
    #   entry point ``point`` starts, as a request to it: the browser products it opens, what its sandbox
    #   elsewhere needs, and what was installed before and is to be installed again (added.due). "" for none.
    def first(self, entry, point, inputs) -> str:
        from adapters.hermes_agent_adapter import extras, surfaces
        from harness.entries import homes, install

        root = install.installed(entry)
        if point.id == EXTRAS_POINT or root is None:
            return ""
        kept = added.ready(homes.home(entry.id), entry.source_dir)
        text = Path(inputs["task"]).read_text(encoding="utf-8") if inputs.get("task") else ""
        given = {"options": [], "command": [], "place": ("", "")}
        if point.id in ("solve", TERMINAL):
            given = chosen.choices(text, point.id == TERMINAL)
        elif point.id == BATCH:
            given = {**given, "place": chosen.batch(text)["place"]}
        base, lock = base_site(root), lock_path(entry)
        requests, tools = added.due(kept, entry.source_dir, base)
        needs = list(chosen.SERVICES[given["place"][0]][2]) if given["place"][0] in chosen.SERVICES else []
        if needs and not added.present(extras.load_lock(lock), needs, base,
                                       extras.site_dir(added.programs(kept))):
            requests = [*needs, *(r for r in requests if r not in needs)]
        products = [p for p in products_of(point.id, given) if not surfaces.built(frontends(entry, kept), p)]
        return "\n".join([*([" ".join(requests)] if requests else []), *([f"products: {' '.join(products)}"] if products else []),
                          *([f"tools: {' '.join(tools)}"] if tools else [])])

    # Empties its .env (its connected accounts' tokens, written for this run only), notes what its own
    #   installer added, for Haskap's step to add again (added.note), lists what its pip refused in
    #   Setup, and takes away the programs the run had for itself, however the run ended:
    #   harness.entries.run calls it after a stop, a refusal or a failure too.
    def ended(self, ctx):
        # (Never through a link its jail left in the place of the file or of its folder.)
        with contextlib.suppress(anchored.UnsafePath):
            if anchored.read_bytes(ctx.scratch, "hermes-home/.env") is not None:
                anchored.write_bytes(ctx.scratch, "hermes-home/.env", b"")
        if ctx.entry_point.id == EXTRAS_POINT:
            with contextlib.suppress(OSError, ValueError):
                added.settled(kept_home(ctx), ctx.entry.source_dir, base_site(ctx.install_dir))
            return
        from adapters.hermes_agent_adapter import extras

        s = ctx.scratch
        with contextlib.suppress(OSError):
            kept = kept_home(ctx)
            added.note(kept, ctx.entry.source_dir, s, "hermes-home", STORE)
            for request, why in _refusals(ctx):
                extras.record_refusal(added.programs(kept), request, why, "run")
        for rel in OF_THE_RUN:
            with contextlib.suppress(OSError):
                anchored.remove(s, rel)

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    # Returns: For solve, completed when it exited 0 and its last event is a result with exit
    #   code 0 and no error, every output present; for gateway and cron, completed when it
    #   exited 0; failed otherwise, saying what it reported. Its .env is emptied first.
    def interpret(self, ctx, returncode, outputs, problems):
        self.ended(ctx)
        # What its run added to its session history, merged into the home Haskap keeps for it.
        db, left = ctx.scratch / "hermes-home" / STATE_DB, []
        with contextlib.suppress(OSError):
            left += (anchored.read_bytes(ctx.scratch, HISTORY_SAID, 2000) or b"").decode(errors="replace").splitlines()
        if db.is_file() and not db.is_symlink() and not db.parent.is_symlink():
            from adapters.hermes_agent_adapter import sessions

            try:
                sessions.merge_back(db, ctx.scratch / STATE_BASE, kept_home(ctx) / STATE_DB, left,
                                    hashlib.sha256(str(ctx.scratch).encode()).hexdigest()[:20])
            except run_database.NoSandbox as exc:
                problems = (*problems, ("the sessions of this run were not added to the history Haskap keeps "
                                        f"for it: {exc.strerror}. They are still in {db}"))
            except Exception as exc:
                problems = (*problems, f"its session history could not be merged back ({exc}). It is still in {db}")
        point = ctx.entry_point.id
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            left += job_changes.ended(kept_home(ctx), ctx.scratch)
        refused = refused_in_run(ctx) + "".join(f" {what}" for what in left)
        if point == EXTRAS_POINT:
            said = " ".join(line.strip() for line in _lines(ctx.scratch / EVENTS)[-12:])
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail=said or "Its Python extra is installed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=(f"Its Python extra was not installed (status {returncode})."
                                   + refused + (f" {said}" if said and not refused else "")))
        if point == TERMINAL and not problems and returncode in (0, 130, -15, 143):
            return Outcome(status="completed", outputs=outputs,
                           detail="Hermes Agent's terminal was closed." + refused)
        if point == BATCH:
            try:
                told = json.loads((ctx.scratch / BATCH_SAID).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                told = {"kept": 0, "discarded": 0}
            left = (f" It left out {told['discarded']} in which the model showed no reasoning."
                    if told["discarded"] else "")
            if returncode == 0 and not problems and (told["kept"] or told["discarded"]):
                return Outcome(status="completed", outputs=outputs, detail=(
                    f"Its batch kept {told['kept']} trajectories.{left}{refused}"))
            return Outcome(status="failed", outputs=outputs, problems=problems, detail=(
                f"Hermes Agent's batch exited with status {returncode} and kept "
                f"{told['kept']} trajectories.{left}{refused}"))
        if point in ("gateway", "cron", TERMINAL, *SURFACES):
            what = {"gateway": "Its gateway stopped", "cron": "Its due scheduled jobs ran",
                    "acp": "Its ACP server stopped", "dashboard": "Its dashboard stopped",
                    "webapp": "Its Webapp stopped", TERMINAL: ""}[point]
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs, detail=what + "." + refused)
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Hermes Agent's {point} exited with status {returncode}."
                                  + refused)
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), None)
        tools = sum(1 for e in seen if e.get("type") == "tool_use")
        said = f" after {tools} tool calls" if tools else ""
        ok = (result is not None and result.get("exit_code") == 0
              and not result.get("error"))
        if returncode == 0 and not problems and ok:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Hermes Agent finished its task{said}." + refused)
        why = str((result or {}).get("error") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Hermes Agent exited with status {returncode}{said}"
                              + (f": {why}" if why else ".") + refused)


# The Setup its page shows (harness.entries.setup reads these): what of its home it keeps.
# Returns: {"memory": [relative .md files], "skills": [relative SKILL.md files], "schedules":
#   [{"id", "name", "schedule", "next", "enabled"}], "packages": [{"name", "version",
#   "sha256"}]} from the home Haskap keeps for it.
def home_listing(home: Path) -> dict:
    def mds(folder: Path, pattern: str) -> list[str]:
        if not folder.is_dir():
            return []
        return sorted(p.relative_to(home).as_posix() for p in folder.rglob(pattern)
                      if p.is_file() and not p.is_symlink())[:200]

    from adapters.hermes_agent_adapter import extras
    from harness.entries import registry

    entry = registry.get("hermes-agent")
    lock = lock_path(entry) if entry is not None else None
    return {"memory": mds(home / "memories", "*.md"),
            "skills": [p for p in mds(home / "skills", "SKILL.md")
                       if not p.startswith("skills/.")],
            "schedules": schedules(home), "packages": packages(home),
            "extras": extras.listing(added.programs(home), lock,
                                     added.waiting(home, entry.source_dir) if lock is not None and lock.is_file()
                                     else ())}


# What it keeps, as a person reads it, for Settings > Memory and its Setup
# (harness.entries.setup.kept; kept.py): each thing by kind with a readable name, its text as
# Markdown, and Forget one at a time.
def home_items(home: Path) -> list[dict]:
    from adapters.hermes_agent_adapter import kept

    return kept.items(home)


def home_item_text(home: Path, item: str) -> str:
    from adapters.hermes_agent_adapter import kept

    return kept.text(home, item)


def home_forget(home: Path, item: str) -> None:
    from adapters.hermes_agent_adapter import kept

    kept.forget(home, item)


# Turns one of its scheduled jobs off or on (harness.entries.schedules.turn_job; kept.py).
def home_turn_job(home: Path, job_id: str, on: bool) -> str:
    from adapters.hermes_agent_adapter import kept

    return kept.turn_job(home, job_id, on)


# Returns: What Haskap saw happen to its scheduled jobs: {"changed": {a job's id: {"at", "before", "now"}}, "taken": [{"name",
#   "at", "before"}]} (job_changes.py; harness.entries.schedules.jobs_view).
def home_jobs_changed(home: Path) -> dict:
    return job_changes.look(home)


# Returns: Its scheduled jobs as it keeps them (cron/jobs.json in the home Haskap keeps), each look noting what changed.
def schedules(home: Path) -> list[dict]:
    from adapters.hermes_agent_adapter import kept

    with contextlib.suppress(OSError):
        job_changes.look(home)
    out = []
    for j in kept._jobs_doc(home)[1]:
        sched = j.get("schedule")
        if isinstance(sched, dict):
            words = str(sched.get("display") or sched.get("expr") or "")
        else:
            words = str(sched or "")
        nxt = j.get("next_run_at")
        out.append({"id": str(j.get("id") or ""), "name": str(j.get("name") or j.get("prompt")
                                                              or "")[:120],
                    "schedule": words,
                    "next": "" if nxt is None or nxt == "" else str(nxt),
                    "enabled": j.get("enabled", True) is not False})
    return out


# Returns: The packages its package manager installed beside the home Haskap keeps (its own
#   record, facts.json in its store: added.py), each with its version and sha256.
def packages(home: Path) -> list[dict]:
    try:
        own = added.programs(home)
        data = json.loads(plain_file.read_text(own / PACKAGES / "facts.json", within=own))
    except (OSError, ValueError):
        return []
    rows = data.get("packages") if isinstance(data, dict) and "packages" in data else data
    out = []
    for name, info in (rows.items() if isinstance(rows, dict) else ()):
        if not isinstance(info, dict) or name in ("venv",):
            continue
        sha = info.get("sha256") or info.get("digest") or ""
        if isinstance(sha, (list, tuple)):
            sha = ",".join(str(x) for x in sha)
        out.append({"name": str(name), "version": str(info.get("version") or ""),
                    "sha256": str(sha)})
    return sorted(out, key=lambda r: r["name"])


# Returns: The JSON events of a `--format stream-json` record, in order ([] when unreadable).
def events(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


RUNNER = _Runner()
