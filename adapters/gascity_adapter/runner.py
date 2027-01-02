# adapters/gascity_adapter/runner.py
# Purpose: How Haskap starts Gas City (unmodified: its project's own pinned release build, with
#   the pinned beads, Dolt, tmux, jq and lsof it needs) for "Builders collaborate", and reads
#   how it ended. The program is shim/haskap_gascity_collaborate.py, which makes a city with
#   Gas City's own Gastown pack and drives it by Gas City's documented commands only (its
#   Mayor files the beads; its Refinery merges them), two beads and as many polecats unless the
#   task says otherwise; or, as the entry point "city", opens the same city in a terminal in the
#   person's browser: the Mayor's own session, then Gas City's commands (adapters/_shared/
#   terminal.py). Its dashboard, which its supervisor serves, is in the run's live preview.
#   A task's first lines may say more (settings_of): "beads: 5" or "beads: any", "polecats: 3",
#   "crew: full" (the Deacon, Boot, the dogs and every order at work too), "var: NAME=VALUE" (a
#   variable of its formulas, a command of one checked first), "pack: FOLDER" (the project's own
#   pack beside Gastown's, with its agents, formulas, orders, commands, doctor checks, services
#   and MCP servers, and the packs it imports: own_pack.py, pack_imports.py).
#   Gas City runs every agent as a provider's command from its PATH (`claude`, `codex`), in a
#   tmux pane, interactively, with its own flags; the first folder on that PATH holds Haskap's
#   wrapper for the host agent that serves the connection (adapters/_shared/host_agents.py),
#   made with ``interactive`` so a session in a pane gets exactly the controls the agent's
#   own adapter gives a headless one, and with Gas City's options that would replace a
#   control dropped:
#   * Claude Code (every connection but the ChatGPT plan): its PreToolUse hook checks every
#     command; every session's model is the run's (``pin_model``: Gas City's own --model is
#     dropped). Gas City's own Claude hooks, which its workflow needs (`gc prime --hook` at
#     session start, `gc handoff` before compaction, its nudge and mail delivery on each
#     prompt), come from THIS adapter, read from Gas City's pinned source
#     (internal/hooks/config/claude.json), each run by the pinned gc's own path, never from
#     the city or the person's repository; they are added after Haskap's own hooks in the
#     wrapper's one --settings, with Haskap's meter hook (adapters/_shared/injail/
#     meter_hook.py) on PostToolUse and Stop, so the city is held to its request bound.
#     The city's own Claude settings (its .claude/settings.json, which Gas City merges over
#     its defaults into every Claude Code session's settings, internal/hooks/hooks.go
#     installClaude) are read by Haskap before the city starts (city_claude) and given to
#     every session only through Haskap's controls: each of its hooks (of the events an
#     orchestrator may add) after Gas City's own, run by Haskap's checked shell (its command
#     line checked first, run confined and without the grant); its rules that only take away
#     (permissions deny and ask) after Haskap's own, its allow rules where they allow nothing
#     Haskap's controls do not already (host_agents.claude_allow_rules); the project MCP
#     servers it approves (Gas City's own defaults approve all: enableAllProjectMcpServers,
#     with enabledMcpjsonServers and disabledMcpjsonServers, as Claude Code decides), read at
#     each session's start from the .mcp.json files Claude Code reads for its folder, each
#     started by Haskap's checked server (checked, confined, without the grant, every program
#     it starts checked at exec) or reached on this computer only
#     (adapters/_shared/injail/claude_project_mcp.py); its other settings, Gas City's defaults
#     under them, given under Haskap's own as host_agents.with_settings gives them (how a
#     session looks and talks as they are, a status line's command by Haskap's checked shell,
#     its env but what would change Haskap's controls; never its model, plugins, sign-in or
#     sandbox settings, nor one that turns hooks off). What is not given is named in the run's
#     outcome. The file is
#     kept read-only to the whole jail (Gas City only reads it): a city without one is given
#     Gas City's empty override, {}, so none can be added while it runs (seed_city_settings).
#   * Codex on the ChatGPT plan (the plan's own client): Gas City drives Codex's terminal,
#     whose "!command" escape runs a command with no hook through the login shell. Its
#     wrapper is made ``interactive`` and the launch names Haskap's checked shell as the
#     jail's login shell (LaunchPlan.login_shell; adapters/_shared/injail/checked_shell.py),
#     so that command is checked too, and its tool commands both by its own PreToolUse hook
#     as in `codex exec` and by that shell. The terminal runs only in the city's work
#     folders; its configuration file is read-only. On a machine that shell is named in the
#     passwd written there, and asks home through the run's tunnel.
#   * Codex's and GitHub Copilot CLI's terminals trust their folders themselves, so what each
#     folder would load stays covered there (Codex's .codex, Copilot CLI's REPO_CONFIG): what
#     the rig's one commit holds of it is read on Haskap's side (rig_files, sealed; the
#     snapshot takes it from there too, as the working copy's .codex is covered in the jail),
#     and each session in a worktree folder is given it by Haskap's session-start step through
#     the controls a hosted Codex or Copilot CLI gets (project_from, project_for); the premade
#     worktrees' checkout skips the covered paths (skip-worktree: the shim's premade_worktrees).
#   * Gemini CLI, OpenCode, pi, GitHub Copilot CLI or Kimi CLI when a task names one: its
#     terminal with its own adapter's controls, Gas City's own hooks for it from THIS adapter
#     (read from Gas City's pinned source, run by the pinned gc), never from a session's
#     folder. GitHub Copilot CLI runs as a standalone provider of the city's (no overlay in
#     its sessions' folders), only in the city's work folders, each trusted with what would
#     run unchecked covered; every command line it runs goes through Haskap's checked shell
#     but its own user hooks'. Kimi CLI's sessions are its ACP server, Gas City's default
#     transport for it (`kimi acp`, which takes none of Kimi CLI's options): Haskap's wrapper
#     starts it with its terminal's controls (its configuration and Haskap's check, its agent
#     file, its MCP servers, its grant guard) as every session's defaults.
#   Unless the task asks for the full crew, the Deacon, Boot and the dog pools of the pack are
#   suspended, and the orders of theirs are skipped (Gas City's documented [[patches.agent]]
#   suspended and [orders] skip). Its supervisor runs in the foreground in
#   the jail (`gc supervisor run`), its state in the run's scratch (GC_HOME); nothing of it
#   is installed as a service (a `systemctl` that refuses is first on its PATH).
#   tmux, jq and lsof are the computer's own when it has all three, else the installation's
#   pinned Debian 13 packages (unpacked when it was installed; built for glibc 2.41, needing at
#   most 2.39), each through a script that finds its pinned libraries. On a machine that is
#   decided there, as each starts: the machine's own when it has all three, else the pinned
#   ones, which the run ships there. Telemetry of Gas City, beads and Dolt is off by their documented
#   switches; the jail's only way out is the run's anyway.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from adapters._shared import host_agents, project_home, terminal
from adapters._shared.injail import confine, helper_bin
from adapters._shared.project_copy import copy_files
from adapters.gascity_adapter import kept_by_project, own_pack, pack_folders
from adapters.gascity_adapter.shim.haskap_gascity_collaborate import (
    POLECATS,
    STANDALONE,
    apart_provider,
)
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import file_lock, request_limit

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_gascity_collaborate.py"
SHARED = HERE.parent / "_shared" / "injail"
METER = SHARED / "meter_hook.py"
# Gas City's Claude hooks in its pinned source.
TEMPLATE = Path("internal/hooks/config/claude.json")
# The PATH prefix its hook commands set (folders of the session's own HOME), left out: a
# program there would run in place of the pinned gc.
_HOOK_PATH = 'export PATH="$HOME/go/bin:$HOME/.local/bin:$PATH" && '
# The model requests each bead's agents may make while the limit is at Recommended (the
# manifest's limits.requests is the least for a run: the Mayor, the Witness and the Refinery
# make requests of their own, their patrols; one bead took 99 in all, measured 2026-11-23). Past
# the bound Haskap stops the city.
PER_BEAD = 100
# The beads the Mayor may file for one run, and the polecats that work at once, when the task
# does not say.
BEADS = 2
HOOK_TIMEOUT = 120
# The city's rig (the person's working copy, as a clone of its snapshot).
RIG = "work"
# How many polecats work at once when the pack says it itself (its agents/polecat/agent.toml).
PACK_POLECATS = 5
# The tools Gas City needs from the computer (`gc init`'s hard dependencies), beside those
# pinned here.
SYSTEM_TOOLS = ("git", "flock", "pgrep")
PINNED_TOOLS = ("tmux", "jq", "lsof")
# Where Linux distributions keep their terminal descriptions, for the programs in the pinned
# tmux's panes; tmux itself reads its own build's, beside it (its folders are named by number, 78/,
# where Linux's are by letter, x/).
TERMINFO = "/etc/terminfo:/lib/terminfo:/usr/share/terminfo:/usr/lib/terminfo"
# The git identity of the city's commits, in every home its programs and agents have.
GITCONFIG = ("[user]\n\tname = Haskap Gas City\n\temail = gascity@haskap.invalid\n"
             "[init]\n\tdefaultBranch = main\n")


# Returns: Gas City's own Claude hooks from its pinned source ``source``, only those of events
#   an orchestrator's adapter may add (host_agents.EXTRA_HOOK_EVENTS), each run by the pinned
#   ``gc`` by its own path, plus Haskap's meter hook on PostToolUse and Stop reporting to
#   ``meter``, Haskap's meter socket in the jail (harness.entries.meter_service), if there is one.
# Errors: ValueError when the template is missing, not the JSON it should be, or a command
#   of it does not run gc.
def hooks(source: Path, gc: Path, meter: Path | None) -> dict:
    try:
        template = json.loads((source / TEMPLATE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Gas City's hooks template could not be read: {exc}") from exc
    theirs = {e: v for e, v in (template.get("hooks") or {}).items()
              if e in host_agents.EXTRA_HOOK_EVENTS}
    out: dict = {}
    for event, entries in theirs.items():
        for entry in entries:
            kept = []
            for h in entry.get("hooks", []):
                command = str(h.get("command") or "").replace(_HOOK_PATH, "")
                # Its own variables, then gc by name: the pinned gc instead.
                command, n = re.subn(r"^((?:[A-Z_]+=\S+ )*)gc ", rf"\g<1>{gc} ", command)
                if n != 1:
                    raise ValueError(f"a Gas City hook does not run gc: {h.get('command')!r}")
                kept.append({"type": "command", "command": command,
                             "timeout": int(h.get("timeout") or HOOK_TIMEOUT)})
            out.setdefault(event, []).append({"matcher": str(entry.get("matcher") or ""),
                                              "hooks": kept})
    if meter is None:
        return out
    own = [{"matcher": "", "hooks": [{
        "type": "command", "timeout": 30,
        "command": helper_bin.command(METER, meter)}]}]
    for event in ("PostToolUse", "Stop"):
        out[event] = [*out.get(event, []), *own]
    return out


# Returns: The folder of the run's own tools, after the agent wrapper on PATH, and the folders
#   the jail must read for them: tmux, jq and lsof, the computer's own when it has all three,
#   else the installation's pinned ones (install_dir/tools, unpacked when installed), each
#   through a script that says where the system's terminal descriptions are (tmux's build names
#   only its builder's); and a `systemctl` that refuses, so Gas
#   City never installs a service of its own. On a machine (``compute`` "machine") the scripts
#   decide there, as each tool starts: the machine's own when it has all three, else the
#   pinned one (its tree is among the folders, so the run ships it).
# Errors: ValueError when a tool is neither here nor pinned for this computer.
def tools(install_dir: Path, scratch: Path,
          compute: str = "local") -> tuple[Path, tuple[Path, ...]]:
    bin_dir = scratch / "tools-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    missing = [t for t in SYSTEM_TOOLS if not shutil.which(t, path="/usr/bin:/bin")]
    if missing:
        raise ValueError(f"Gas City needs {', '.join(missing)} on this computer (the git, "
                         "util-linux and procps packages)")
    host_agents.safe_write_program(bin_dir / "systemctl", (
        "#!/bin/sh\n# Gas City's supervisor runs in this sandbox only, never as a service.\n"
        "echo 'systemctl is not offered in this sandbox' >&2\nexit 1\n"))
    machine = compute == "machine"
    if not machine and all(shutil.which(t, path="/usr/bin:/bin") for t in PINNED_TOOLS):
        return bin_dir, ()
    tree = install_dir / "tools"
    if not all((tree / "bin" / t).is_file() for t in PINNED_TOOLS):
        raise ValueError("Gas City needs tmux, jq and lsof: install them (the tmux, jq and "
                         "lsof packages), or install the entry again for its pinned ones")
    # On a machine: its own three when it has them all (as on this computer), found where this
    # computer looks for them.
    own = ("for d in /usr/bin /bin; do\n"
           "  if " + " && ".join(f"[ -x $d/{x} ]" for x in PINNED_TOOLS) + "; then "
           "exec \"$d/{t}\" \"$@\"; fi\ndone\n") if machine else ""
    for t in PINNED_TOOLS:
        # A program of its own, not a link: a link to an absolute path is refused when what
        # the city wrote is brought back from a machine.
        host_agents.safe_write_program(bin_dir / t, (
            f"#!/bin/sh\n# The pinned {t}, its libraries beside it"
            + (" (the machine's own when it has tmux, jq and lsof).\n" if machine else ".\n")
            + own.replace("{t}", t)
            + f"TERMINFO_DIRS=\"{os.path.realpath(tree / 'share' / 'terminfo')}:"
            + f"${{TERMINFO_DIRS:-{TERMINFO}}}\" "
            + f"exec {os.path.realpath(tree / 'bin' / t)} \"$@\"\n"))
    return bin_dir, (tree,)


# Returns: The city folder of a run (the shim's --work folder's city).
def city_dir(ctx) -> Path:
    return ctx.scratch / "gascity" / "city"


# The folders of the full crew's agents (the Deacon's, Boot's, each dog's of the Gastown pack's
# pool and of the Dolt pack's), under .gc/agents.
CREW_DIRS = ("deacon", "boot", *(f"dogs/gastown.dog-{n}" for n in (1, 2, 3)),
             *(f"bd.dog-{n}" for n in (1, 2)))


# Returns: The folders Gas City starts its agents in, for a city at ``city``: each role's
#   work_dir in the Gastown pack (agents/*/agent.toml), those of the ``polecats`` its pool can
#   have at once (at least the pack's own number) by their names, in the order Gas City takes them
#   (past its name pool, by number), and with ``full`` the full crew's.
def workdirs(city: Path, polecats: int = 0, full: bool = False) -> tuple[Path, ...]:
    gc_dir = city / ".gc"
    n = max(polecats, PACK_POLECATS)
    names = [*POLECATS[:n], *(f"polecat-{i}" for i in range(len(POLECATS) + 1, n + 1))]
    return (gc_dir / "agents" / "mayor", gc_dir / "agents" / RIG / "witness",
            *(gc_dir / "agents" / d for d in (CREW_DIRS if full else ())),
            gc_dir / "worktrees" / RIG / "refinery",
            *(gc_dir / "worktrees" / RIG / "polecats" / f"gastown.{name}" for name in names))


# The paths of each of its Codex or GitHub Copilot CLI terminals' folders that Haskap covers
# (read-only and empty: what the agent, trusting the folder, would load from it unchecked),
# relative to the folder: never checked out in a premade worktree (the shim's
# premade_worktrees), what they hold given by each session's start step instead.
def covered(host: str) -> tuple[str, ...]:
    if host == "codex":
        return (".codex",)
    if host == "copilot-cli":
        from adapters.copilot_cli_adapter import runner as copilot

        return tuple(copilot.REPO_CONFIG)
    return ()


# Returns: The city's worktree folders (the Refinery's, each polecat's: a worktree of the rig).
def worktree_dirs(city: Path, polecats: int = 0) -> tuple[Path, ...]:
    return tuple(d for d in workdirs(city, polecats) if "worktrees" in d.parts)


# How long git may take to list the rig's files.
RIG_FILES_S = 120


# Writes into ``dest`` the files under ``rels`` (relative paths) that the rig's one commit holds,
# read on Haskap's side from the working copy ``workspace`` as the shim's snapshot commits it
# (`git add -A` of a copy without its .git: what its .gitignore files leave), links not
# followed. Returns: ``dest``.
# Errors: ValueError when git cannot list them in time.
def rig_files(workspace: Path, rels, dest: Path) -> Path:
    import subprocess

    file_lock.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    present = [r for r in rels if (Path(workspace) / r).exists()
               and not (Path(workspace) / r).is_symlink()]
    if not present:
        return dest
    with file_lock.temporary_folder() as tmp:
        env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "XDG_CONFIG_HOME": tmp,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_DIR": str(Path(tmp) / "git"),
               "GIT_WORK_TREE": str(workspace)}
        subprocess.run(["git", "init", "-q"], env=env, check=True, capture_output=True)
        try:
            listed = subprocess.run(["git", "ls-files", "-z", "--others", "--exclude-standard",
                                     "--", *present], env=env, check=True, capture_output=True,
                                    text=True, timeout=RIG_FILES_S).stdout.split("\0")
        except subprocess.TimeoutExpired:
            # (git reads each .gitignore it meets, and waits for ever at a pipe.)
            raise ValueError("the project's files could not be listed within "
                             f"{RIG_FILES_S} seconds: is a .gitignore of it a pipe?") from None
    copy_files(workspace, dest, lambda _rel: True, only=filter(None, listed))
    return dest


# Returns: Codex made ready for ``ctx`` as Gas City's terminal agent: its wrapper starts the
#   terminal only where the jail's login shell is Haskap's checked shell (``login_shell``,
#   which the launch names), only in the city's work folders (``workdirs``), and refuses its
#   subcommands (adapters/_shared/host_agents.py). Its worktree folders' .codex (covered there)
#   is read from the rig's commit on Haskap's side and given to each session there by its
#   start step, through the controls hosted Codex gets (project_from, project_for). ``more``:
#   the folders of a pack's agents besides, ``trees``: those of them that hold the rig's files.
# Errors: ValueError when host_agents gives no checked shell (the terminal would run its
#   "!command" escape with no check).
def codex_terminal(ctx, bin_dir: Path, polecats: int = 0, full: bool = False,
                   more: tuple[Path, ...] = (), trees: tuple[Path, ...] = ()):
    city = city_dir(ctx)
    return _codex(ctx, bin_dir, (*workdirs(city, polecats, full), *more),
                  (*worktree_dirs(city, polecats), *trees))


# Returns: Codex as codex_terminal says, for a session's ``folders`` and those of them that hold
#   the rig's files (``trees``).
# Errors: ValueError when host_agents gives no checked shell.
def _codex(ctx, bin_dir: Path, folders: tuple[Path, ...], trees: tuple[Path, ...]):
    hosted = host_agents.prepare(
        ctx, "codex", bin_dir, interactive=True, workdirs=folders,
        project_from=rig_files(ctx.workspace, covered("codex"),
                               ctx.scratch / "hosts" / "codex" / "rig-commit"),
        project_for=trees)
    if hosted.login_shell is None:
        raise ValueError("Gas City runs Codex's terminal, which Haskap offers only with its "
                         "checked shell as the login shell")
    return hosted


# The first lines a task may have, for each entry point (settings_of); "agent:" is
# host_agents.named_agent's.
SETTINGS = {"collaborate": ("beads", "polecats", "crew", "var", "pack"),
            "city": ("polecats", "crew", "var", "pack")}
# The variables of its formulas Haskap sets itself (the shim's rig_settings), and why.
VARS_KEPT = {"target_branch": "its work is merged into the branch your working copy is taken from",
             "run_tests": "give a test command instead (test_command)"}


# Returns: {"task" (the text without its settings), "beads" (0: as many as the Mayor finds
#   right), "polecats" (0: the pack's own number), "full", "vars", "pack"} from the first lines
#   of ``text``, "key: value" in any order, for entry point ``point``.
# Errors: ValueError for a value that cannot be.
def settings_of(text: str, point: str = "collaborate") -> dict:
    out = {"task": "", "beads": BEADS, "polecats": None, "full": False, "vars": {}, "pack": ""}
    lines = text.strip().splitlines()
    while lines:
        key, sep, value = lines[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep or key not in (*SETTINGS[point], "agent"):
            break
        lines = lines[1:]
        if key in ("beads", "polecats"):
            if value.lower() != "any" and (not value.isdigit() or int(value) < 1):
                raise ValueError(f"the task's {key} line must give a number, 1 or more, or any")
            out[key] = 0 if value.lower() == "any" else int(value)
        elif key == "crew":
            if value.lower() not in ("full", "small"):
                raise ValueError("crew: is full (the Deacon, Boot, the dogs and every order at "
                                 "work too) or small")
            out["full"] = value.lower() == "full"
        elif key == "var":
            name, eq, given = value.partition("=")
            if not eq or not re.fullmatch(r"[a-z][a-z0-9_]*", name.strip()):
                raise ValueError("var: is NAME=VALUE, a variable of Gas City's formulas")
            if name.strip() in VARS_KEPT:
                raise ValueError(f"var: {name.strip()} is not given here: "
                                 f"{VARS_KEPT[name.strip()]}")
            out["vars"][name.strip()] = given.strip()
        elif key == "pack":
            out["pack"] = value
    if out["polecats"] is None:
        # (As many as there are beads; in its own terminal, the pack's own number.)
        out["polecats"] = 0 if point == "city" else out["beads"]
    out["task"] = "\n".join(lines).strip()
    return out


# Returns: (the least requests a run may make, those each bead adds) for the program and
#   Haskap's meter: the recommended ones, or the person's own number (no limit: one past any
#   run's) for the whole run.
def bounds(ctx) -> tuple[int, int]:
    n = request_bound(ctx) or request_limit.NO_LIMIT
    return n, PER_BEAD if ctx.request_limit == request_limit.RECOMMENDED else 0


# Gas City's commands for an agent in a jail of its own.
RELAY = HERE / "shim" / "haskap_gc_relay.py"
# The Gas City provider each host agent is run as.
PROVIDERS = {"claude-code": "claude", "codex": "codex", "gemini-cli": "gemini",
             "opencode": "opencode", "pi": "pi", "copilot-cli": "copilot", "kimi-cli": "kimi"}
# Gas City's GitHub Copilot CLI hooks in its pinned source (the overlay it writes into each
# session's folder as .github/hooks/gascity.json).
COPILOT_HOOKS = Path("internal/bootstrap/packs/core/overlay/per-provider/copilot/.github/hooks/"
                     "gascity.json")
# The PATH its Copilot hook commands set first (folders of the session's own HOME), and how they
# name gc: left out, and the pinned gc by its own path instead.
_COPILOT_HOOK_PATH = 'export PATH="$PATH:$HOME/go/bin:$HOME/.local/bin" && '
_COPILOT_HOOK_GC = '"${GC_BIN:-gc}" '
# Gas City's Kimi CLI configuration in its pinned source (the overlay it writes into each
# session's folder as .kimi/config.toml, which it names by --config-file: its hooks).
KIMI_OVERLAY = Path("internal/bootstrap/packs/core/overlay/per-provider/kimi/.kimi/config.toml")
# Gas City's own city-wide Claude settings (the city folder's .claude/, where it merges its
# packs' settings): never covered for Copilot CLI's sessions, whose folders are below it (its
# settings.json is Haskap's read-only one: seed_city_settings).
CITY_CLAUDE_SETTINGS = ("settings.json", "settings.local.json")
# The city's own Claude settings file, which Gas City reads first of its overrides
# (internal/citylayout ClaudeSettings) and merges over its defaults.
CITY_SETTINGS = Path(".claude") / "settings.json"
# What Gas City is given when the city has none: an override that adds nothing.
EMPTY_OVERRIDE = "{}\n"
# The file in a run's scratch naming what of the city's Claude settings Haskap did not give.
CITY_NOT_GIVEN = "city-claude-not-given.json"


# Returns: The city's own Claude settings file for ``ctx``'s city, made ready before the jail
#   starts: kept as it is when the city has one (a plain file), else Gas City's empty override
#   written there; the adapter keeps it read-only to the whole jail.
# Errors: ValueError when it is a link or not a file (Haskap could not keep it as it is).
def seed_city_settings(ctx) -> Path:
    path = city_dir(ctx) / CITY_SETTINGS
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("the city's .claude/settings.json is not a plain file, so Haskap "
                         "cannot keep it as it is")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(EMPTY_OVERRIDE, encoding="utf-8")
    return path


# The Claude settings that approve a project's .mcp.json servers (Claude Code's).
PROJECT_MCP_KEYS = ("enableAllProjectMcpServers", "enabledMcpjsonServers",
                    "disabledMcpjsonServers")
# The permission settings Haskap gives (host_agents.with_permissions).
CITY_PERMISSIONS = ("deny", "ask", "allow", "additionalDirectories",
                    "disableBypassPermissionsMode")


# Returns: The city's own Claude settings at ``path`` as Haskap gives them to each Claude Code
#   session, over Gas City's defaults from its pinned source ``source`` (its TEMPLATE but its
#   hooks, which Haskap gives itself: ``hooks``), each key the city sets replacing its default
#   as Gas City merges them (overlay.MergeSettingsJSON): {"hooks": each of its hooks of an
#   event an orchestrator may add (host_agents.EXTRA_HOOK_EVENTS) run by Haskap's checked shell
#   ``shell`` (`shell -c '<its command>'`: checked first, run confined and without the grant),
#   in Claude Code's form, its matcher and timeout kept; "permissions": its CITY_PERMISSIONS;
#   "project_mcp": how its sessions' project MCP servers are approved ({"all", "enabled",
#   "disabled"}), or None when none is; "settings": every other setting (host_agents
#   .with_settings decides which it gives); "left": what is not given here, each said, for the
#   person}.
# Errors: ValueError when it is not a JSON object (Gas City itself refuses such a file).
def city_claude(path: Path, shell: Path, source: Path | None = None) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"the city's .claude/settings.json could not be read as JSON ({exc})") \
            from exc
    if not isinstance(doc, dict):
        raise ValueError("the city's .claude/settings.json is not a JSON object")  # noqa: TRY004
    base: dict = {}
    if source is not None:
        try:
            base = json.loads((Path(source) / TEMPLATE).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Gas City's Claude settings template could not be read: {exc}") \
                from exc
    merged = {**{k: v for k, v in base.items() if k != "hooks"}, **doc}
    hooks: dict = {}
    left: list[str] = []
    for event, entries in (doc.get("hooks") or {}).items():
        if event not in host_agents.EXTRA_HOOK_EVENTS:
            left.append(f"its {event} hooks (an orchestrator's hooks never decide a tool call)")
            continue
        for entry in entries or []:
            # (Gas City wraps a bare hook into an entry of its own: overlay WithWrapBareHooks.)
            items = entry.get("hooks") if isinstance(entry, dict) and "hooks" in entry \
                else [entry]
            kept = [{"type": "command",
                     "command": f"{shlex.quote(str(shell))} -c {shlex.quote(str(h['command']))}",
                     **({"timeout": int(h["timeout"])} if "timeout" in h else {})}
                    for h in items or []
                    if isinstance(h, dict) and h.get("type", "command") == "command"
                    and isinstance(h.get("command"), str) and h["command"]]
            left += [f"its {event} hook of type {h.get('type')!r} (only command hooks are run)"
                     for h in items or [] if isinstance(h, dict)
                     and h.get("type", "command") != "command"]
            if kept:
                hooks.setdefault(event, []).append(
                    {"matcher": str((entry.get("matcher") if isinstance(entry, dict) else "")
                                    or ""), "hooks": kept})
    perms = merged.get("permissions") if isinstance(merged.get("permissions"), dict) else {}
    permissions = {k: ([r for r in perms.get(k) or [] if isinstance(r, str) and r]
                       if k != "disableBypassPermissionsMode" else perms[k])
                   for k in CITY_PERMISSIONS if perms.get(k)}
    if permissions.get("disableBypassPermissionsMode") not in (None, "disable"):
        left.append("its disableBypassPermissionsMode (not \"disable\")")
        permissions.pop("disableBypassPermissionsMode")
    left += [f"its {k} permissions (Haskap's are kept)" for k in perms
             if k not in CITY_PERMISSIONS]
    lists = {k: [str(n) for n in merged.get(k) or [] if isinstance(n, str)]
             for k in ("enabledMcpjsonServers", "disabledMcpjsonServers")}
    every = merged.get("enableAllProjectMcpServers") is True
    # (Whether it sets one: a session's own project settings then do not change it, as Claude
    # Code keeps a flag setting's over a project's.)
    told = isinstance(merged.get("enableAllProjectMcpServers"), bool)
    project_mcp = ({"all": every, "enabled": lists["enabledMcpjsonServers"],
                    "disabled": lists["disabledMcpjsonServers"],
                    **({"all_set": True} if told else {})}
                   if every or told or lists["enabledMcpjsonServers"] else None)
    settings = {k: v for k, v in merged.items()
                if k not in ("hooks", "permissions", *PROJECT_MCP_KEYS)}
    return {"hooks": hooks, "permissions": permissions, "project_mcp": project_mcp,
            "settings": settings, "left": left}


# The folders of its HOME that Gas City's Kimi session-start script puts first on the PATH it
# finds gc by: kept empty and read-only, so the pinned gc is the one it runs.
KIMI_HOOK_PATH = ("go/bin", ".local/bin")


# Returns: Gas City's GitHub Copilot CLI hooks from its pinned source (Copilot CLI's own form),
#   each command's gc the pinned ``gc``'s own path and the PATH it sets first left out.
# Errors: ValueError when its pinned source has no such hooks, or one does not run gc.
def copilot_hooks(source: Path, gc: Path) -> dict:
    try:
        doc = json.loads((source / COPILOT_HOOKS).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Gas City's pinned source has no Copilot CLI hooks ({exc})") from exc
    out: dict = {}
    for event, entries in (doc.get("hooks") or {}).items():
        for h in entries or []:
            line = str(h.get("bash") or "").replace(_COPILOT_HOOK_PATH, "", 1)
            if not line.startswith(_COPILOT_HOOK_GC):
                raise ValueError(f"a Gas City Copilot CLI hook does not run gc: {h.get('bash')!r}")
            line = shlex.quote(str(gc)) + " " + line[len(_COPILOT_HOOK_GC):]
            out.setdefault(event, []).append(
                {"type": "command", "bash": line,
                 **({"timeoutSec": int(h["timeoutSec"])} if "timeoutSec" in h else {})})
    return out


# Returns: Gas City's Kimi CLI hooks from its pinned source (Kimi CLI's own form), each running
#   its script from the pinned source (read-only) by the system's Python, the pinned gc's folder
#   first on its PATH.
# Errors: ValueError when its pinned source has no such hooks, or one is not a script of it.
def kimi_hooks(source: Path, gc: Path) -> list:
    import tomllib

    try:
        doc = tomllib.loads((source / KIMI_OVERLAY).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Gas City's pinned source has no Kimi CLI hooks ({exc})") from exc
    out = []
    for h in doc.get("hooks") or []:
        m = re.fullmatch(r"python3 (\.kimi/hooks/[A-Za-z0-9_.-]+\.py)", str(h.get("command")))
        script = (source / KIMI_OVERLAY).parent.parent / m.group(1) if m else None
        if script is None or not script.is_file():
            raise ValueError(f"a Gas City Kimi CLI hook is not a script of its own: "
                             f"{h.get('command')!r}")
        out.append({"event": str(h.get("event")),
                    "command": (f'PATH={shlex.quote(str(gc.parent))}:"$PATH" /usr/bin/python3 -I '
                                f"{shlex.quote(str(script))}"),
                    **({"matcher": str(h["matcher"])} if "matcher" in h else {}),
                    **({"timeout": int(h["timeout"])} if "timeout" in h else {})})
    return out


# Gas City's pi extension (its hooks) in its pinned source.
PI_HOOKS = Path("internal/bootstrap/packs/core/overlay/per-provider/pi/.pi/extensions/"
                "gc-hooks.js")
# Gas City's Gemini settings in its pinned source (the overlay it writes into each session's
# folder: its hooks).
GEMINI_OVERLAY = Path("internal/bootstrap/packs/core/overlay/per-provider/gemini/.gemini/"
                      "settings.json")


# Returns: (Gas City's Gemini hooks from its pinned source, each command's `gc` the pinned
#   ``gc``'s own path; the commands as Gas City writes them into each session's folder).
# Errors: ValueError when its pinned source has no such settings.
def gemini_hooks(source: Path, gc: Path) -> tuple[dict, tuple[str, ...]]:
    try:
        doc = json.loads((source / GEMINI_OVERLAY).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Gas City's pinned source has no Gemini hooks ({exc})") from exc
    added, written = {}, []
    for event, entries in (doc.get("hooks") or {}).items():
        out = []
        for e in entries:
            hooks = []
            for h in e.get("hooks") or []:
                cmd = str(h.get("command") or "")
                written.append(cmd)
                if cmd.startswith("gc "):
                    cmd = f"{gc} {cmd[3:]}"
                hooks.append({"type": "command", "command": cmd,
                              **({"timeout": h["timeout"]} if "timeout" in h else {})})
            out.append({"matcher": str(e.get("matcher") or ""), "hooks": hooks})
        added[event] = out
    return added, tuple(dict.fromkeys(written))


# Returns: (host agent ``host`` made ready for ``ctx`` as Gas City's terminal agent, its wrapper in
#   ``bin_dir``; what of its folders the jail must keep read-only besides; what of the city's
#   Claude settings it is not given, each said). ``gc``: the gc its hooks run.
# Errors: ValueError when it cannot be.
def host_ready(ctx, host: str, bin_dir: Path, gc: Path, seat: pack_folders.Seat):
    source = ctx.entry.source_dir
    if host == "codex":
        return _codex(ctx, bin_dir, seat.folders, seat.trees), (), []
    if host == "gemini-cli":
        # Gemini CLI in a pane, interactively, with its adapter's controls; Gas City's own
        # Gemini hooks (its prime at session start and before compression, its nudge and
        # mail on each turn) from THIS adapter, read from Gas City's pinned source and run
        # by the pinned gc's own path, and the copies Gas City writes into each session's
        # folder turned off, so each runs once and none from a session's folder runs.
        added, written = gemini_hooks(source, gc)
        return host_agents.prepare(ctx, host, bin_dir, interactive=True, hooks=added,
                                   disable_hooks=written), (), []
    if host == "copilot-cli":
        # GitHub Copilot CLI's terminal in a pane, interactively, with its adapter's controls,
        # only in the city's work folders, each trusted (it asks nothing) with what a trusted
        # folder would load that runs unchecked covered; every command line it runs (its
        # tool's, a project's hooks', its "!" lines) through Haskap's checked shell; Gas
        # City's own Copilot hooks from THIS adapter, read from its pinned source and run by
        # the pinned gc's path, as its user hooks (its sessions are a standalone provider of
        # the city's, so none is written into a session's folder).
        # Its worktree folders' configuration (covered there) is read from the rig's commit
        # on Haskap's side and given to each session there by its start step, through the
        # controls hosted Copilot CLI gets (project_from, project_for).
        return host_agents.prepare(
            ctx, host, bin_dir, interactive=True, hooks=copilot_hooks(source, gc),
            workdirs=seat.folders,
            not_covered=tuple(seat.city / ".claude" / n for n in CITY_CLAUDE_SETTINGS),
            project_from=rig_files(ctx.workspace, covered(host),
                                   ctx.scratch / "hosts" / host / "rig-commit"),
            project_for=seat.trees), (), []
    if host == "kimi-cli":
        # Kimi CLI with its adapter's controls (its Shell tool checked by its PreToolUse
        # hook), as Gas City's ACP server by default (Haskap's wrapper starts `kimi acp` with
        # them as its sessions' defaults), or its terminal in a pane (its shell mode's lines
        # through Haskap's checked shell); Gas City's own Kimi hooks from THIS adapter, read
        # from its pinned source, in Haskap's configuration (Gas City's --config-file naming
        # the copy it writes into a session's folder is dropped, so that copy is never read).
        return host_agents.prepare(ctx, host, bin_dir, interactive=True,
                                   hooks=kimi_hooks(source, gc)), (), []
    if host in ("opencode", "pi"):
        # OpenCode's or pi's terminal in a pane, interactively, with its adapter's controls
        # (every shell it starts, its "!" mode's too, checked by Haskap's plugin or
        # extension); for pi, Gas City's own hooks extension from its pinned source, read
        # only, in place of the copy it writes into each session's folder (its -e dropped).
        ext = source / PI_HOOKS if host == "pi" else None
        if ext is not None and not ext.is_file():
            raise ValueError("Gas City's pinned source has no pi hooks extension")
        return host_agents.prepare(ctx, host, bin_dir, interactive=True,
                                   extensions=(ext,) if ext is not None else ()), (), []
    # Every session (the Mayor's, the Witness's, the Refinery's and each polecat's)
    # on the run's own model, pinned; the city's own Claude settings given through
    # Haskap's controls (city_claude): its hooks after Gas City's, each by Haskap's
    # checked shell, its deny and ask rules after Haskap's, its allow rules that allow
    # nothing more, the project MCP servers it approves through Haskap's checked
    # server, its other settings over Gas City's defaults as host_agents gives them.
    hook_shell = host_agents.write_checked_shell(ctx.scratch / "city-hook-shell")
    city = city_claude(seat.settings, hook_shell, source)
    added = hooks(source, gc, seat.meter)
    for event, entries in city["hooks"].items():
        added[event] = [*added.get(event, []), *entries]
    hosted = host_agents.prepare(ctx, host, bin_dir, interactive=True,
                                 hooks=added, pin_model=_bare(ctx.model),
                                 permissions=city["permissions"] or None,
                                 settings=city["settings"] or None,
                                 project_mcp=city["project_mcp"],
                                 # (The Mayor's session, in the city folder, would read
                                 # them again as its project's.)
                                 own_settings=(seat.settings,))
    config = hosted.env.get("CLAUDE_CONFIG_DIR")
    if config:
        # A fresh Claude Code configuration (never the person's): an interactive
        # session would otherwise stop at its first-run screens. (On the Claude plan its
        # adapter wrote it, with whose the sign-in is.)
        state = Path(config) / ".claude.json"
        if not state.exists():
            state.write_text(json.dumps({"hasCompletedOnboarding": True, "theme": "dark"}),
                             encoding="utf-8")
    return hosted, (hook_shell.parent,), [*city["left"], *hosted.withheld]


# Returns: ``model`` without its provider's name.
def _bare(model: str) -> str:
    return model.split("/", 1)[1] if "/" in model else model


# Gives host ``hosted`` of ``ctx`` the git identity of the city's commits, in its own home.
# Returns: that home.
def _identity(ctx, hosted) -> Path:
    home = Path(hosted.env.get("HOME") or ctx.scratch / "home")
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitconfig").write_text(GITCONFIG, encoding="utf-8")
    return home


# Returns: The connection of ``ctx``'s run agent ``name``'s host ``host`` runs on: the one whose
#   own client it is, else one it reaches as it is, else one it is re-hosted on.
# Errors: ValueError, said of the agent, when it works on none.
def connection_for(ctx, host: str, name: str):
    from harness.entries import registry

    entry = registry.get(host)
    routes = entry.manifest.models.connections if entry is not None else {}
    held = (ctx, *getattr(ctx, "more", ()))
    for way in ("native", "proxy", "rehost"):
        for conn in held:
            if routes.get(conn.connection) == way:
                return conn
    called = entry.manifest.name if entry is not None else host
    raise ValueError(f"agent {name} of the pack is {called}, which works on none of this run's "
                     f"connections ({', '.join(c.connection for c in held)}); give the run a "
                     "second connection it works on")


# The names of Gas City's own variables an agent in a jail of its own is given, and those that
# say what its pane can show.
AGENT_ENV = ("GC_*", "BD_*", "BEADS_*", "TERM", "COLORTERM", "TERMINFO_DIRS")


# Returns: ([the jail of each coding agent a pack's agents ask for that is not the city's own], the
#   words its wrapper is started by the city's program with, what each is not given).
#   Each has its own scratch, wrapper and grant; of the city's folders its session's own, the rig
#   and its upstream to write (its branches are pushed there) and the packs to read; and Gas
#   City's own commands by a relay (shim/haskap_gc_relay.py).
# Errors: ValueError, naming the agent, when one cannot run.
def apart(ctx, own: pack_folders.Own, host: str, city: pack_folders.City, bin_dir: Path,
          meter: Path, settings: Path, tool_ro: tuple[Path, ...]) -> tuple[list, list[str], list[str]]:
    from harness.entries import registry

    wanted = [h for h in dict.fromkeys(own.hosts.values()) if h != host]
    if not wanted:
        return [], [], []
    if not sys.platform.startswith("linux"):
        raise ValueError("an agent of a pack has a coding agent of its own on Linux only so far")
    if confine.abi() < 4:
        raise ValueError("an agent of a pack has a coding agent of its own on Linux 6.7 or newer "
                         "only: Haskap keeps its commands from the city's own programs with it")
    work = city.root.parent
    relay = work / "relay"
    programs = own.at / "relay-bin"
    for name in ("gc", "bd"):
        host_agents.safe_write_program(programs / name, (
            f"#!/bin/sh\n# Written by Haskap: {name} runs in the city, for this agent beside it.\n"
            f"exec /usr/bin/python3 -I {shlex.quote(str(RELAY))} call {shlex.quote(str(relay))} "
            f'{name} "$@"\n'))
    jails, words, left = [], ["--relay", str(relay), "--relay-shell", str(own.shell)], []
    for other in wanted:
        names = [a.name for a in own.agents if own.hosts[a.name] == other]
        said = f"agent {names[0]} of the pack"
        folders, trees = own.places(other, city)
        kept = (city.root / ".gc" / "agents", city.root / ".gc" / "worktrees")
        for f in folders:
            if f != city.rig_root and not any(k in f.parents for k in kept):
                raise ValueError(f"{said} has a coding agent of its own, so it may write only a "
                                 f"folder of its own, not {f.relative_to(work)}, where the city "
                                 'keeps its settings; give it a work_dir, for example '
                                 f'".gc/agents/{names[0]}"')
        conn = connection_for(ctx, other, names[0])
        mine = host_agents.terminal_ctx(ctx, other, conn)
        try:
            hosted, sealed, not_given = host_ready(
                mine, other, mine.scratch / "bin", programs / "gc",
                pack_folders.Seat(folders, trees, city.root, settings,
                     # (Any other's requests are counted at the proxy.)
                     meter if conn.connection == "claude_sub" else None))
        except ValueError as exc:
            raise ValueError(f"{said}: {exc}") from exc
        home = _identity(mine, hosted)
        left += [f"{', '.join(names)}: {x}" for x in not_given]
        env_names = {str(k) for a in own.agents if a.name in names for k in a.get("env") or {}}
        jail = host_agents.own_terminal(
            hosted, mine, bin_dir, folders=folders, programs=programs,
            # (Gas City's own hooks for these two are files of its pinned source.)
            ro=(relay, RELAY.parent, city.root / "packs", *tool_ro,
                *(mine.entry.source_dir / x.parent for h, x in (
                    ("kimi-cli", KIMI_OVERLAY), ("pi", PI_HOOKS)) if h == other)),
            rw=(city.rig_root, work / "upstream.git"),
            passes=(*AGENT_ENV, *sorted(env_names)), env={"GC_BIN": str(programs / "gc")})
        jail = replace(jail, sealed=(*jail.sealed, *sealed), hidden=(
            *jail.hidden, *((home / d for d in KIMI_HOOK_PATH) if other == "kimi-cli" else ())))
        jails.append(jail)
        words += ["--apart", f"{PROVIDERS[other]}={_bare(conn.model)}"]
    for a in own.agents:
        if own.hosts[a.name] != host:
            entry = registry.get(own.hosts[a.name])
            words += ["--pack-agent", f"{a.name}={entry.manifest.name}"]
    return jails, words, left


# The agents of the project's own pack that name a coding agent of their own, for the plan before
# Start (harness.ui.plan_runs.own_agents): ``task`` as the plan gives it, ``project`` the person's
# folder, only read. Returns: [(agent's name, the entry that coding agent is, "" for one Haskap has no
#   adapter for, as the pack calls it)]; [] without a pack there, or one its run will refuse.
def own_agents(task: str, project: Path) -> list[tuple[str, str, str]]:
    from adapters._shared import agent_project

    try:
        named = settings_of(agent_project.without_trust_lines(task))["pack"]
    except ValueError:
        return []
    if not named or not own_pack.inside(Path(project), named):
        return []
    entries = {v: k for k, v in PROVIDERS.items()}
    return [(a.name, entries.get(str(a.get("provider")), ""), str(a.get("provider")))
            for a in pack_folders.agents(Path(project) / named, Path(project)) if a.get("provider")]


# The beads each city now open was given, by its run's private folder.
_HAD: dict[str, dict] = {}


class _Runner:

    # Returns: The launch of the collaborate program, with the agent wrapper (interactive
    #   sessions controlled) first on its PATH, then Gas City, beads, Dolt and the tools.
    # Errors: ValueError without a task, when no host agent can serve the connection here,
    #   or a tool Gas City needs is missing.
    def prepare(self, ctx):
        from adapters._shared import agent_project

        least, per_bead = bounds(ctx)
        opened, task, text = ctx.entry_point.id == "city", ctx.inputs.get("task"), ""
        if task is not None:
            # (Its agents' trust lines are Haskap's to read for each session's own folder, never
            # the Mayor's prompt: the task without them.)
            text = agent_project.without_trust_lines(Path(task).read_text(encoding="utf-8"))
        elif not opened:
            raise ValueError("Gas City needs a task")
        asked = settings_of(text, ctx.entry_point.id)
        if not asked["task"] and not opened:
            raise ValueError("the task is empty")
        if opened and not sys.platform.startswith("linux"):
            raise ValueError("Gas City's city opens on Linux only so far")
        task = ctx.scratch / "gascity-task.md"
        task.write_text(asked["task"] + "\n", encoding="utf-8")
        host = host_agents.choose(ctx, ctx.entry.manifest.agents)
        gc = ctx.install_dir / ctx.entry.manifest.install.program
        bare = _bare(ctx.model)
        # Haskap's count of the sessions' requests, kept outside the jail; its hook only adds
        # to it, and past the city's bound Haskap stops the city (harness.entries.meter_service).
        from harness.entries import meter_service

        meter = Path(meter_service.SOCKET_INSIDE)
        bin_dir = ctx.scratch / "bin"
        # The city's own Claude settings, which Gas City merges into its Claude Code
        # sessions' settings: read by Haskap now, read-only to the whole jail.
        city_settings = seed_city_settings(ctx)
        tool_bin, tool_ro = tools(ctx.install_dir, ctx.scratch,
                                  getattr(ctx, "compute", "local"))
        city = pack_folders.City(city_dir(ctx), RIG, city_dir(ctx).parent / "rig",
                                 own_pack.BINDING)
        own = _own_pack(ctx, asked["pack"], host, city) if asked["pack"] else None
        dirs = (*workdirs(city.root, asked["polecats"], asked["full"]),
                *(own.folders if own is not None else ()))
        trees = (*worktree_dirs(city.root, asked["polecats"]),
                 *(own.trees if own is not None else ()))
        hosted, extra, left = host_ready(ctx, host, bin_dir, gc,
                                         pack_folders.Seat(dirs, trees, city.root, city_settings, meter))
        # Each agent of the pack that is another coding agent, in a jail of its own.
        jails, others, more_left = apart(ctx, own, host, city, bin_dir, meter, city_settings,
                                         tool_ro) if own is not None else ([], [], [])
        if host == "claude-code" or more_left:
            # What of them is not given, named in the run's outcome (interpret).
            (ctx.scratch / CITY_NOT_GIVEN).write_text(json.dumps([*left, *more_left]),
                                                      encoding="utf-8")
        # Its agents' sessions have their host's own home: the commits they make there need
        # the same git identity as the program's.
        agent_home = _identity(ctx, hosted)
        # (Copies of what the project's last city left, this one's own: what it leaves is put back as it ends.)
        kept = ctx.scratch / "kept" if opened else None
        if kept is not None:
            kept.mkdir(exist_ok=True)
            _HAD[str(ctx.scratch)] = kept_by_project.given(project_home.folder(ctx, kept_by_project.CITY), kept)
        work = city_dir(ctx).parent
        tests = ctx.inputs.get("tests")
        provider = PROVIDERS[host]
        # (Gas City's sessions wait for their person as long as they like: the run's time is
        # its own limit.)
        argv = ["/usr/bin/python3", "-I", str(SHIM), "--task", str(task),
                "--workspace", str(ctx.workspace), "--work", str(work),
                "--out", str(ctx.outputs_dir), "--meter", str(meter),
                "--provider", provider, "--model", bare, "--rig", RIG,
                "--max-beads", str(asked["beads"]), "--polecats", str(asked["polecats"]),
                "--per-bead", str(per_bead),
                *(["--full"] if asked["full"] else []),
                *(x for k, v in asked["vars"].items() for x in ("--var", f"{k}={v}")),
                *(["--pack", str(own.at / "pack"), "--panes"] if own is not None else []),
                *others,
                *(["--open", "--panes", "--kept", str(kept)] if opened else []),
                "--min-bound", str(least),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 180)),
                *(["--codex-home", hosted.env["CODEX_HOME"]] if host == "codex" else []),
                *(x for d in trees if d != city.rig_root
                  if host in ("codex", "copilot-cli") for x in ("--worktree", str(d))),
                *(["--rig-covered"] if covered(host) and city.rig_root in trees else []),
                *(x for c in covered(host) for x in ("--covered", c)),
                # Its writable places under the work folder (its sessions' folders: the city
                # folder the shim knows), each brought back from a machine on its own: a link
                # in one must stay in it (the shim's relative_links).
                *(x for p in hosted.rw if Path(p).is_relative_to(work)
                  for x in ("--place", str(p))),
                # (What of them the rig's commit holds, read on Haskap's side: the working
                # copy's own are covered in the jail too, Codex's .codex.)
                *(["--rig-files", str(ctx.scratch / "hosts" / host / "rig-commit")]
                  if covered(host) else []),
                *(["--tests", str(tests)] if tests is not None else [])]
        # With a pack of the project's own, the shell Gas City finds is Haskap's checked one.
        path = [hosted.bin_dir, *([own.at / "confined"] if jails else []),
                *([own.at / "sh" / "bin"] if own is not None else []),
                tool_bin, gc.parent, ctx.install_dir / "beads",
                ctx.install_dir / "dolt" / "bin"]
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {
            # The grant token its agents' wrapper reads (never written into it).
            **hosted.orchestrator_env,
            "HOME": str(home), "GC_HOME": str(work / "gc-home"), "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "PATH": ":".join(str(p) for p in path) + ":/usr/bin:/bin",
            # tmux's sockets and Gas City's temporary files in the jail's own /tmp: a socket's
            # path must be short.
            "TMPDIR": "/tmp", "TMUX_TMPDIR": "/tmp",
            # Nothing of theirs reaches out: Gas City's usage metrics off by its documented
            # switch, beads' metrics off by its own, no OpenTelemetry export, the usual opt-out
            # for the rest; Dolt's metrics and version check are off in its configuration (the
            # program). (Its dashboard is on, on the jail's own loopback: the live preview.)
            "GC_DISABLE_USAGE_METRICS": "1",
            "OTEL_SDK_DISABLED": "true", "BD_DISABLE_METRICS": "1", "DO_NOT_TRACK": "1",
            # The run's model for every Claude Code session.
            **({"ANTHROPIC_MODEL": bare} if host == "claude-code" else {}),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            # Haskap's in-jail helpers (the check of a test command), bound read-only.
            "HASKAP_SHARED": str(SHARED),
        }
        # (Kimi CLI's Gas City hooks are scripts of its pinned source, read-only.)
        hook_ro = ((ctx.entry.source_dir / KIMI_OVERLAY).parent,) if host == "kimi-cli" else ()
        ro = [Path(task), *((Path(tests),) if tests is not None else ()), ctx.install_dir,
              HERE / "shim", SHARED, *tool_ro, *hosted.ro, *hook_ro]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch,
              *(p for p in hosted.rw if p not in (ctx.workspace, ctx.outputs_dir))]
        # Codex's terminal: Haskap's checked shell as the jail's login shell.
        login = hosted.login_shell if host == "codex" else None
        # Kimi CLI's: the folders of its HOME its Gas City hook finds gc in first, empty.
        kimi_path = tuple(agent_home / d for d in KIMI_HOOK_PATH) if host == "kimi-cli" else ()
        if opened:
            argv = list(terminal.command(ctx, argv, "Gas City"))
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its agents' wrapper, the tool programs Haskap wrote and the pinned
                          # tools they start are read-only to the city and every session in it.
                          hidden=(*hosted.hidden, *kimi_path),
                          sealed=(*hosted.sealed, hosted.bin_dir, tool_bin, *tool_ro,
                                  city_settings, *extra, *([own.at] if own is not None else [])),
                          agent_jails=tuple(jails),
                          agents=({ctx.connection: host, **{
                              j.connection: j.host for j in jails if j.connection != ctx.connection}}
                                  if jails else {}),
                          # A hosted Copilot CLI's sealed session homes and plugin copies,
                          # written by Haskap (host_agents.offered_skills).
                          offered_skills=host_agents.offered_skills((hosted,)),
                          # Its agent when it runs in this jail, whose manifest's Windows needs
                          # the jail is given (a hosted Copilot CLI's pipes by their names).
                          hosted=host_agents.in_jail((hosted,)),
                          # The most requests the whole city may make, counted by Haskap: its
                          # own program stops it sooner, at its bound for the beads filed.
                          # (With no number of beads, by its own count of them alone.)
                          meter_bound=(least if opened or not per_bead else
                                       max(least, per_bead * asked["beads"]) if asked["beads"]
                                       else request_limit.NO_LIMIT),
                          login_shell=login,
                          # Its agents' names for the run's model, and whether they speak
                          # Gemini's API (Gemini CLI's sessions).
                          model_names=dict(hosted.model_names),
                          gemini_client=hosted.gemini_client,
                          plan_rehosted=hosted.rehosted,
                          # The city's project MCP servers (Claude Code's sessions), marked by
                          # Haskap's checked server: every program they start checked at exec.
                          exec_check_marked=hosted.exec_check_marked,
                          # A hosted Claude Code's project MCP servers' hosts (Hosted.hosts).
                          hosts=hosted.hosts, http_hosts=hosted.http_hosts)

    # Returns: Completed when every bead was done and their merged change is in the working
    #   copy; failed with the program's reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        rec = _record(ctx.outputs_dir / "collaborate.json")
        if ctx.entry_point.id == "city":
            return _city_outcome(ctx, rec, returncode, outputs, problems)
        beads = rec.get("beads") or []
        said = (f"{len(beads)} beads, {len(rec.get('merged') or [])} commits merged, "
                f"{len(rec.get('changed') or [])} files changed, "
                f"{rec.get('requests', 0)} model requests")
        left = not_given(ctx.scratch) + host_agents.not_given_said(
            ctx.scratch, hosts=host_agents.SESSION_HOSTS) + _of_the_files(ctx, rec)
        if returncode == 0 and not problems and rec.get("ok"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Gas City's polecats collaborated: {said}.{left}")
        why = rec.get("why") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Gas City ({said}): {why}.{left}")

    # (Of a run that did not come to interpret. A city that was stopped, or never opened, left what it was given as it was.)
    def ended(self, ctx):
        _brought(ctx)


# Keeps what ``ctx``'s city did in the project's beads, once. Returns: what the person is to know of it, after a space.
def _brought(ctx) -> str:
    had = _HAD.pop(str(ctx.scratch), None)
    if had is None:
        return ""
    try:
        said = kept_by_project.brought(ctx.scratch / "kept", project_home.folder(ctx, kept_by_project.CITY), had)
    except (OSError, ValueError) as exc:
        said = f"What this city did in its beads could not be kept: {exc}."
    return f" {said}" if said else ""


# Returns: What the person is to know of the project's files after the run whose record is ``rec``, after a space: the links
#   to Gas City's skills that an earlier run left there, which lead nowhere now (Haskap deletes none of theirs), what
#   could not come back (a repository within the project, what an agent made where Gas City has git hide it), and that a city
#   does not work with beads of their own, nor the state of a Gas City of their own.
def _of_the_files(ctx, rec: dict) -> str:
    def named(key: str) -> list[str]:
        got = rec.get(key)
        return [x for x in got if isinstance(x, str) and x] if isinstance(got, list) else []

    ws, said = Path(ctx.workspace), ""
    dead = [x for x in named("left_over") if ".." not in Path(x).parts and not os.path.isabs(x)
            and (ws / x).is_symlink() and not (ws / x).exists()]
    if dead:
        one = len(dead) == 1
        said += (f" An earlier city left {len(dead)} {'link' if one else 'links'} to Gas City's own skills in your project "
                 f"that {'leads' if one else 'lead'} nowhere now; you can delete {'it' if one else 'them'}: "
                 f"{', '.join(dead[:12])}{' and more' if len(dead) > 12 else ''}.")
    if got := named("repositories"):
        said += (" Not put in your working copy, as each is a git repository of its own: "
                 f"{', '.join(got[:8])}{' and more' if len(got) > 8 else ''}.")
    failed = rec.get("failed") if isinstance(rec.get("failed"), dict) else {}
    if failed:
        said += (f" Could not be put in your project, which keeps what it has there: "
                 f"{', '.join(f'{f} ({why})' for f, why in list(failed.items())[:8])}{' and more' if len(failed) > 8 else ''}. "
                 "New and changed ones are in left-by-agents/merged of the run's outputs.")
    if got := named("unread"):
        said += (" The city was not given these of your project, as they cannot be read: "
                 f"{', '.join(got[:8])}{' and more' if len(got) > 8 else ''}.")
    if (ws / ".beads").is_dir():
        said += " The city keeps beads of its own: it was not given those in your project's .beads folder, which is as it was."
    if (ws / ".gc").is_dir():
        said += " Nor was it given your project's .gc folder, which is as it was." if (ws / ".beads").is_dir() else (
            " The city was not given your project's .gc folder, which is as it was.")
    if got := named("hidden"):
        said += (" Not in your project, as Gas City has git leave out new files in a coding agent's folder (.claude and the like) "
                 f"and its own (.gc): {', '.join(got[:12])}{' and more' if len(got) > 12 else ''}. They are in the folder "
                 "left-by-agents of the run's outputs.")
    return said


# Returns: The outcome of a city the person had open (the entry point "city"): completed once
#   they left it, with what was done there.
def _city_outcome(ctx, rec: dict, returncode, outputs, problems) -> Outcome:
    beads = rec.get("beads", [])
    # (None: what earlier cities had done could not be read, so this one's own is not known.)
    done = ("how many beads were done is not known" if beads is None else
            f"{sum(1 for b in beads if b.get('status') == 'closed')} of {len(beads)} beads done")
    said = f"{len(rec.get('changed') or [])} files changed, {done}, {rec.get('requests', 0)} model requests"
    if rec.get("kept_merged"):
        said += ("; changed in the rig's folder too, where the merged version was kept: "
                 + ", ".join(str(x) for x in rec["kept_merged"][:8]))
    left = not_given(ctx.scratch) + host_agents.not_given_said(
        ctx.scratch, hosts=host_agents.SESSION_HOSTS) + _of_the_files(ctx, rec) + _brought(ctx)
    if rec.get("ok") and not problems:
        return Outcome(status="completed", outputs=outputs, detail=f"Your city is closed: {said}.{left}")
    why = rec.get("why") or f"it ended with status {returncode}"
    return Outcome(status="failed", outputs=outputs, problems=problems,
                   detail=f"Gas City ({said}): {why}.{left}")


# Returns: The project's own pack ``named`` as the city is given it (Own), its folder holding the
#   pack (pack/), Haskap's checked shell as the city's `sh` (sh/bin/sh), its formulas' check scripts
#   (checks/) and, where an agent has a coding agent of its own, the git and bd the city's own
#   programs run confined (confined/): what such an agent wrote into the rig or its folder has them
#   run nothing that could read the city's grant. Sealed read-only by the launch.
# Errors: ValueError when it is not a pack, or has what cannot be taken.
def _own_pack(ctx, named: str, host: str, city: pack_folders.City) -> pack_folders.Own:
    if not own_pack.inside(Path(ctx.workspace), named):
        raise ValueError(f"pack: there is no folder {named!r} in the working copy")
    out = ctx.scratch / "own-pack"
    grants = host_agents.orchestrator_grant_env(ctx)
    shell = own_pack.checked_sh(out / "sh", grants, ctx.risk_socket or "")
    said = own_pack.take(Path(ctx.workspace) / named, out / "pack", shell, out / "checks",
                         Path(ctx.workspace), host)
    own = pack_folders.Own(out, shell, agents=pack_folders.agents(out / "pack"))
    by_provider = {v: k for k, v in PROVIDERS.items()}
    for a in own.agents:
        asked = str(a.get("provider") or PROVIDERS[host])
        if asked not in by_provider:
            raise ValueError(f"agent {a.name} of the pack asks for the coding agent {asked}, which "
                             f"Haskap has no adapter for here; it can be {', '.join(by_provider)}")
        own.hosts[a.name] = by_provider[asked]
    hosts = tuple(dict.fromkeys((host, *own.hosts.values())))
    said += own_pack.fit(
        out / "pack", own.hosts,
        {PROVIDERS[h]: (STANDALONE.get(PROVIDERS[h], PROVIDERS[h]) if h == host
                        else apart_provider(PROVIDERS[h])) for h in hosts},
        {h: covered(h) for h in hosts}, city.root / "packs" / own_pack.BINDING)
    if covered(host):
        own.folders, own.trees = own.places(host, city)
    if len(hosts) > 1:
        confined = host_agents.write_confined_shell(out / "confined-shell")
        for name, real in (("git", "/usr/bin/git"), ("bd", ctx.install_dir / "beads" / "bd")):
            host_agents.safe_write_program(out / "confined" / name, (
                "#!/bin/sh\n# Written by Haskap: another agent's settings may be read by it, so it "
                f"has none of the run's grant.\nHASKAP_CLIENT_ONLY={shlex.quote(','.join(grants))} "
                f"exec {shlex.quote(str(confined))} -c "
                f"{shlex.quote(f'exec {shlex.quote(str(real))} ' + chr(34) + '$@' + chr(34))} "
                f'{name} "$@"\n'))
    # (In the run's record: which packs it imports were given, at which commit.)
    (out / "imports.json").write_text(json.dumps(said, indent=1) + "\n", encoding="utf-8")
    return own


# Returns: What of the city's Claude settings Haskap did not give in the run whose scratch is
#   ``scratch`` (CITY_NOT_GIVEN, each project MCP server a session was not given, and what of
#   a session's own folder's project settings it was not given), as a sentence after the
#   outcome's, or "".
def not_given(scratch: Path) -> str:
    try:
        said = [str(s) for s in json.loads((scratch / CITY_NOT_GIVEN).read_text(
            encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        said = []
    log = scratch / "hosts" / "claude-code" / "project-mcp.jsonl"
    try:
        for line in log.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            said += [f"project MCP server {s}" for s in entry.get("not_given") or []]
            said += [f"in a session's own folder: {s}"
                     for s in entry.get("settings_not_given") or []]
    except (OSError, ValueError, AttributeError):
        pass
    said = list(dict.fromkeys(said))
    return (" Not given from the city's Claude settings: " + "; ".join(said) + ".") if said \
        else ""


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()

# What its Setup shows of what it keeps, by project.
_SHOWN = project_home.Shown(kept_by_project.CITY, "projects")
home_listing, home_items, home_item_text, home_forget = _SHOWN.listing, _SHOWN.items, _SHOWN.text, _SHOWN.forget
