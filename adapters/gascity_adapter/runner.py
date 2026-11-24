# adapters/gascity_adapter/runner.py
# Purpose: How Haskap starts Gas City (unmodified: its project's own pinned release build, with
#   the pinned beads, Dolt, tmux, jq and lsof it needs) for "Builders collaborate", and reads
#   how it ended. The program is shim/haskap_gascity_collaborate.py, which makes a city with
#   Gas City's own Gastown pack and drives it by Gas City's documented commands only (its
#   Mayor files the beads; its Refinery merges them), at most MAX_BEADS beads and as many
#   polecats.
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
#   * Codex on the ChatGPT plan (the plan's own client): Gas City drives Codex's terminal,
#     whose "!command" escape runs a command with no hook through the login shell. Its
#     wrapper is made ``interactive`` and the launch names Haskap's checked shell as the
#     jail's login shell (LaunchPlan.login_shell; adapters/_shared/injail/checked_shell.py),
#     so that command is checked too, and its tool commands both by its own PreToolUse hook
#     as in `codex exec` and by that shell. The terminal runs only in the city's work
#     folders; its configuration file is read-only. On a machine the launch is refused
#     (the checked shell is given only on this computer so far).
#   The Deacon, Boot and the dog pools of the pack are suspended, and the orders that would
#   start more agent work or reach outside the city are skipped (Gas City's documented
#   [[patches.agent]] suspended and [orders] skip). Its supervisor runs in the foreground in
#   the jail (`gc supervisor run`), its state in the run's scratch (GC_HOME); nothing of it
#   is installed as a service (a `systemctl` that refuses is first on its PATH).
#   tmux, jq and lsof are the computer's own when it has all three, else the installation's
#   pinned Ubuntu packages (unpacked when it was installed), each through a script that finds
#   its pinned libraries. Telemetry of Gas City, beads and Dolt is off by their documented
#   switches; the jail's only way out is the run's anyway.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from adapters._shared import host_agents
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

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
# make requests of their own, their patrols). Past the bound Haskap stops the city.
PER_BEAD = 25
# The most beads the Mayor may file for one run, and the polecats pooled for it.
MAX_BEADS = 2
HOOK_TIMEOUT = 120
# The city's rig (the person's working copy, as a clone of its snapshot).
RIG = "work"
# The polecat names of the Gastown pack's name pool that a pool of MAX_BEADS can take (its
# agents/polecat/namepool.txt, in the order Gas City takes them), and so the folders Codex
# may be started in: each role's work_dir (the pack's agent.toml files).
POLECATS = ("furiosa", "nux", "slit", "rictus", "capable")
# The tools Gas City needs from the computer (`gc init`'s hard dependencies), beside those
# pinned here.
SYSTEM_TOOLS = ("git", "flock", "pgrep")
PINNED_TOOLS = ("tmux", "jq", "lsof")
# The git identity of the city's commits, in every home its programs and agents have.
GITCONFIG = ("[user]\n\tname = Haskap Gas City\n\temail = gascity@haskap.invalid\n"
             "[init]\n\tdefaultBranch = main\n")


# Returns: Gas City's own Claude hooks from its pinned source ``source``, only those of events
#   an orchestrator's adapter may add (host_agents.EXTRA_HOOK_EVENTS), each run by the pinned
#   ``gc`` by its own path, plus Haskap's meter hook on PostToolUse and Stop reporting to
#   ``meter``, Haskap's meter socket in the jail (harness.entries.meter_service).
# Errors: ValueError when the template is missing, not the JSON it should be, or a command
#   of it does not run gc.
def hooks(source: Path, gc: Path, meter: Path) -> dict:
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
    own = [{"matcher": "", "hooks": [{
        "type": "command", "timeout": 30,
        "command": f"/usr/bin/python3 -I {METER} {meter}"}]}]
    for event in ("PostToolUse", "Stop"):
        out[event] = [*out.get(event, []), *own]
    return out


# Returns: The folder of the run's own tools, after the agent wrapper on PATH, and the folders
#   the jail must read for them: tmux, jq and lsof, the computer's own when it has all three,
#   else the installation's pinned packages (install_dir/tools, unpacked when installed), each
#   through a script that finds its pinned libraries; and a `systemctl` that refuses, so Gas
#   City never installs a service of its own.
# Errors: ValueError when a tool is neither here nor pinned for this computer.
def tools(install_dir: Path, scratch: Path) -> tuple[Path, tuple[Path, ...]]:
    bin_dir = scratch / "tools-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    missing = [t for t in SYSTEM_TOOLS if not shutil.which(t, path="/usr/bin:/bin")]
    if missing:
        raise ValueError(f"Gas City needs {', '.join(missing)} on this computer (the git, "
                         "util-linux and procps packages)")
    host_agents.safe_write_program(bin_dir / "systemctl", (
        "#!/bin/sh\n# Gas City's supervisor runs in this sandbox only, never as a service.\n"
        "echo 'systemctl is not offered in this sandbox' >&2\nexit 1\n"))
    if all(shutil.which(t, path="/usr/bin:/bin") for t in PINNED_TOOLS):
        return bin_dir, ()
    tree = install_dir / "tools"
    if not all((tree / "usr" / "bin" / t).is_file() for t in PINNED_TOOLS):
        raise ValueError("Gas City needs tmux, jq and lsof: install them (the tmux, jq and "
                         "lsof packages), or install the entry again for its pinned ones")
    lib = next((p.parent for p in tree.glob("usr/lib/*/libevent_core-*.so*")), tree / "usr/lib")
    for t in PINNED_TOOLS:
        # A program of its own, not a link: a link to an absolute path is refused when what
        # the city wrote is brought back from a machine.
        host_agents.safe_write_program(bin_dir / t, (
            f"#!/bin/sh\n# The pinned {t}, with its pinned libraries.\n"
            f"LD_LIBRARY_PATH={lib} exec {os.path.realpath(tree / 'usr' / 'bin' / t)} \"$@\"\n"))
    return bin_dir, (tree,)


# Returns: The city folder of a run (the shim's --work folder's city).
def city_dir(ctx) -> Path:
    return ctx.scratch / "gascity" / "city"


# Returns: The folders Gas City starts its agents in, for a city at ``city``: each role's
#   work_dir in the Gastown pack (agents/*/agent.toml), the polecats' by POLECATS.
def workdirs(city: Path) -> tuple[Path, ...]:
    gc_dir = city / ".gc"
    return (gc_dir / "agents" / "mayor", gc_dir / "agents" / RIG / "witness",
            gc_dir / "worktrees" / RIG / "refinery",
            *(gc_dir / "worktrees" / RIG / "polecats" / f"gastown.{n}" for n in POLECATS))


# Returns: Codex made ready for ``ctx`` as Gas City's terminal agent: its wrapper starts the
#   terminal only where the jail's login shell is Haskap's checked shell (``login_shell``,
#   which the launch names), only in the city's work folders (``workdirs``), and refuses its
#   subcommands (adapters/_shared/host_agents.py).
# Errors: ValueError when host_agents gives no checked shell (the terminal would run its
#   "!command" escape with no check).
def codex_terminal(ctx, bin_dir: Path):
    hosted = host_agents.prepare(ctx, "codex", bin_dir, interactive=True,
                                 workdirs=workdirs(city_dir(ctx)))
    if hosted.login_shell is None:
        raise ValueError("Gas City runs Codex's terminal, which Haskap offers only with its "
                         "checked shell as the login shell")
    return hosted


# Returns: (the least requests a run may make, those each bead adds) for the program and
#   Haskap's meter: the recommended ones, or the person's own number (no limit: one past any
#   run's) for the whole run.
def bounds(ctx) -> tuple[int, int]:
    n = request_bound(ctx) or request_limit.NO_LIMIT
    return n, PER_BEAD if ctx.request_limit == request_limit.RECOMMENDED else 0


class _Runner:

    # Returns: The launch of the collaborate program, with the agent wrapper (interactive
    #   sessions controlled) first on its PATH, then Gas City, beads, Dolt and the tools.
    # Errors: ValueError without a task, when no host agent can serve the connection here,
    #   or a tool Gas City needs is missing.
    def prepare(self, ctx):
        least, per_bead = bounds(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Gas City needs a task")
        if not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("the task is empty")
        host = host_agents.choose(ctx, ctx.entry.manifest.agents)
        gc = ctx.install_dir / ctx.entry.manifest.install.program
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Haskap's count of the sessions' requests, kept outside the jail; its hook only adds
        # to it, and past the city's bound Haskap stops the city (harness.entries.meter_service).
        from harness.entries import meter_service

        meter = Path(meter_service.SOCKET_INSIDE)
        bin_dir = ctx.scratch / "bin"
        if host == "codex":
            hosted = codex_terminal(ctx, bin_dir)
        else:
            # Every session (the Mayor's, the Witness's, the Refinery's and each polecat's)
            # on the run's own model, pinned.
            hosted = host_agents.prepare(ctx, host, bin_dir, interactive=True,
                                         hooks=hooks(ctx.entry.source_dir, gc, meter),
                                         pin_model=bare)
            config = hosted.env.get("CLAUDE_CONFIG_DIR")
            if ctx.connection != "claude_sub" and config:
                # A fresh Claude Code configuration (never the person's): an interactive
                # session would otherwise stop at its first-run screens.
                state = Path(config) / ".claude.json"
                if not state.exists():
                    state.write_text(json.dumps({"hasCompletedOnboarding": True,
                                                 "theme": "dark"}), encoding="utf-8")
        # Its agents' sessions have their host's own home: the commits they make there need
        # the same git identity as the program's.
        agent_home = Path(hosted.env.get("HOME") or ctx.scratch / "home")
        agent_home.mkdir(parents=True, exist_ok=True)
        (agent_home / ".gitconfig").write_text(GITCONFIG, encoding="utf-8")
        tool_bin, tool_ro = tools(ctx.install_dir, ctx.scratch)
        work = city_dir(ctx).parent
        tests = ctx.inputs.get("tests")
        provider = "codex" if host == "codex" else "claude"
        argv = ["/usr/bin/python3", "-I", str(SHIM), "--task", str(task),
                "--workspace", str(ctx.workspace), "--work", str(work),
                "--out", str(ctx.outputs_dir), "--meter", str(meter),
                "--provider", provider, "--model", bare, "--rig", RIG,
                "--max-beads", str(MAX_BEADS), "--per-bead", str(per_bead),
                "--min-bound", str(least),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 180)),
                *(["--codex-home", hosted.env["CODEX_HOME"]] if host == "codex" else []),
                *(x for d in workdirs(city_dir(ctx)) if host == "codex" and "worktrees" in d.parts
                  for x in ("--worktree", str(d))),
                *(["--tests", str(tests)] if tests is not None else [])]
        path = [hosted.bin_dir, tool_bin, gc.parent, ctx.install_dir / "beads",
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
            # Nothing of theirs reaches out: Gas City's usage metrics and dashboard off by
            # its documented switches, beads' metrics off by its own, no OpenTelemetry export,
            # the usual opt-out for the rest; Dolt's metrics and version check are off in its
            # configuration (the program).
            "GC_DISABLE_USAGE_METRICS": "1", "GC_SUPERVISOR_DASHBOARD": "0",
            "OTEL_SDK_DISABLED": "true", "BD_DISABLE_METRICS": "1", "DO_NOT_TRACK": "1",
            # The run's model for every Claude Code session.
            **({"ANTHROPIC_MODEL": bare} if host == "claude-code" else {}),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            # Haskap's in-jail helpers (the check of a test command), bound read-only.
            "HASKAP_SHARED": str(SHARED),
        }
        ro = [Path(task), *((Path(tests),) if tests is not None else ()), ctx.install_dir,
              HERE / "shim", SHARED, *tool_ro, *hosted.ro]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch,
              *(p for p in hosted.rw if p not in (ctx.workspace, ctx.outputs_dir))]
        # Codex's terminal: Haskap's checked shell as the jail's login shell.
        login = hosted.login_shell if host == "codex" else None
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its agents' wrapper, the tool programs Haskap wrote and the pinned
                          # tools they start are read-only to the city and every session in it.
                          hidden=hosted.hidden,
                          sealed=(*hosted.sealed, hosted.bin_dir, tool_bin, *tool_ro),
                          # The most requests the whole city may make, counted by Haskap: its
                          # own program stops it sooner, at its bound for the beads filed.
                          meter_bound=max(least, per_bead * MAX_BEADS),
                          login_shell=login)

    # Returns: Completed when every bead was done and their merged change is in the working
    #   copy; failed with the program's reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        rec = _record(ctx.outputs_dir / "collaborate.json")
        beads = rec.get("beads") or []
        said = (f"{len(beads)} beads, {len(rec.get('merged') or [])} commits merged, "
                f"{len(rec.get('changed') or [])} files changed, "
                f"{rec.get('requests', 0)} model requests")
        if returncode == 0 and not problems and rec.get("ok"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Gas City's polecats collaborated: {said}.")
        why = rec.get("why") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Gas City ({said}): {why}.")


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()
