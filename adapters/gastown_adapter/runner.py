# adapters/gastown_adapter/runner.py
# Purpose: How Haskap starts Gas Town (unmodified: its project's own pinned release build, with
#   the pinned beads, Dolt, tmux and sqlite3 it needs) for "Builders collaborate", and reads
#   how it ended. The program is shim/haskap_gastown_collaborate.py, which drives the whole
#   town by Gas Town's documented commands (its Mayor files the beads; its Refinery merges
#   them), at most MAX_BEADS beads, with every session's model pinned to the run's (the
#   wrapper's ``pin_model``). Gas Town runs every agent as `claude` from its PATH, in a tmux
#   pane, interactively, with its own flags (--dangerously-skip-permissions, --settings <its
#   hooks file>): the first folder on that PATH holds Haskap's wrapper for the pinned Claude
#   Code (adapters/_shared/host_agents.py), made with ``interactive`` so a session in a pane
#   gets exactly the flags and environment Claude Code's own adapter gives a headless one,
#   and with Gas Town's options that would replace a control dropped (its permission mode,
#   its settings file). Gas Town's own hooks, which its workflow needs (`gt prime --hook` at
#   session start and before compaction, its mail check on each prompt, its cost record on
#   stop), come from THIS adapter, read from Gas Town's pinned source (its Claude template,
#   internal/hooks/templates/claude/settings-autonomous.json), never from the town or the
#   person's repository; they are added after Haskap's own hooks in the wrapper's one
#   --settings. Its PreToolUse guards are left out: an orchestrator's adapter may not add
#   PreToolUse hooks, and Haskap's check sees every command. A meter hook of this adapter
#   (shim/haskap_gastown_meter.py) counts each session's model requests, so the run is held
#   to its request bound.
#   tmux and sqlite3 are the computer's own when it has them, else the pinned Ubuntu
#   packages of the installation, unpacked into the run's scratch with dpkg-deb -x (nothing
#   in them runs to unpack them). Its merge queue's test command, which Gas Town runs itself on
#   its polecats' work, runs through Haskap's tool shell: in a Landlock domain of its own,
#   without the run's grant (host_agents.orchestrator_commands_env). bd is the pinned beads
#   through a two-line script that unsets one variable Gas Town passes it (``tools``: the one
#   version skew between the two
#   pinned projects, worked around without changing either). Telemetry and update checks
#   of Gas Town, beads and Dolt are off by their documented switches; the jail's only way
#   out is the run's anyway.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from adapters._shared import host_agents
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_gastown_collaborate.py"
METER = HERE / "shim" / "haskap_gastown_meter.py"
# Gas Town's Claude hooks template in its pinned source, and its gt placeholder.
TEMPLATE = Path("internal/hooks/templates/claude/settings-autonomous.json")
GT_PLACEHOLDER = "{{GT_BIN}}"
# The model requests each bead's agent may make while the limit is at Recommended; past the
# bound the program stops the town. The least for the whole town (the Mayor, the Witness and the
# Refinery make requests of their own, their patrols) is the manifest's limits.requests.
PER_BEAD = 20
# The most beads the Mayor may file for one run (and so the polecats pooled for it).
MAX_BEADS = 2
HOOK_TIMEOUT = 120
# The pinned packages of the installation and the program each provides.
DEBS = ("tmux.deb", "libevent-core.deb", "sqlite3.deb")
# The git identity of Gas Town's commits, in every home its programs and agents have.
GITCONFIG = ("[user]\n\tname = Haskap Gas Town\n\temail = gastown@haskap.invalid\n"
             "[init]\n\tdefaultBranch = main\n")


# Returns: Gas Town's own Claude hooks from its pinned source ``source`` (with ``gt`` for its
#   placeholder), only those of events an orchestrator's adapter may add
#   (host_agents.EXTRA_HOOK_EVENTS), plus the meter hook on PostToolUse and Stop reporting to
#   ``meter``, Haskap's meter socket in the jail (harness.entries.meter_service).
# Errors: ValueError when the template is missing or not the JSON it should be.
def hooks(source: Path, gt: Path, meter: Path) -> dict:
    try:
        template = json.loads((source / TEMPLATE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Gas Town's hooks template could not be read: {exc}") from exc
    text = json.dumps(template.get("hooks") or {}).replace(GT_PLACEHOLDER, str(gt))
    theirs = {e: v for e, v in json.loads(text).items() if e in host_agents.EXTRA_HOOK_EVENTS}
    for entries in theirs.values():
        for entry in entries:
            for h in entry.get("hooks", []):
                h.setdefault("timeout", HOOK_TIMEOUT)
    own = [{"matcher": "", "hooks": [{
        "type": "command", "timeout": 30,
        "command": f"/usr/bin/python3 -I {METER} {meter}"}]}]
    for event in ("PostToolUse", "Stop"):
        theirs[event] = [*theirs.get(event, []), *own]
    return theirs


# Returns: The folder of the run's own commands, first after the Claude Code wrapper on
#   PATH, and the folders the jail must read for them:
#   * bd: the pinned beads with one variable of Gas Town's unset. Gas Town v1.2.1 gives each
#     bd it starts BEADS_DOLT_DATA_DIR (the town's Dolt data folder), which beads 1.0.x takes
#     as "open that folder itself" instead of asking the town's Dolt server: it then reads a
#     stale copy (a polecat finds no work on its hook). Without it, bd asks the server, as
#     the bead folder's own metadata says;
#   * tmux and sqlite3: the computer's own when it has both; else the installation's pinned
#     packages unpacked into ``scratch`` (tmux through a script that finds its pinned
#     libevent).
# Errors: ValueError when tmux and sqlite3 are neither here nor pinned for this computer.
def tools(install_dir: Path, scratch: Path) -> tuple[Path, tuple[Path, ...]]:
    bin_dir = scratch / "tools-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    # A new program of this run's own, never written over the installed bd or through a
    # link (host_agents.safe_write_program); it runs the installed bd by its own path, so
    # it can never run itself.
    real_bd = Path(os.path.realpath(install_dir / "beads" / "bd"))
    if real_bd.parent == Path(os.path.realpath(bin_dir)):
        raise ValueError("refused: the bd wrapper would be the installed bd itself")
    host_agents.safe_write_program(bin_dir / "bd", (
        "#!/bin/sh\n# The pinned beads, asking the town's Dolt server (runner.py, tools).\n"
        f"unset BEADS_DOLT_DATA_DIR\nexec {real_bd} \"$@\"\n"))
    if shutil.which("tmux", path="/usr/bin:/bin") and shutil.which("sqlite3", path="/usr/bin:/bin"):
        return bin_dir, ()
    debs = [install_dir / "debs" / d for d in DEBS]
    dpkg = shutil.which("dpkg-deb")
    if not all(d.is_file() for d in debs) or not dpkg:
        raise ValueError("Gas Town needs tmux and sqlite3: install them (tmux and sqlite3 "
                         "packages), or install the entry on Ubuntu 26.04 with dpkg-deb")
    tree = scratch / "tools"
    for d in debs:
        subprocess.run([dpkg, "-x", str(d), str(tree)], check=True, capture_output=True,
                       timeout=120)
    lib = next((p.parent for p in tree.glob("usr/lib/*/libevent_core-*.so*")), tree / "usr/lib")
    host_agents.safe_write_program(bin_dir / "tmux", (
        "#!/bin/sh\n# The pinned tmux, with its pinned libevent.\n"
        f"LD_LIBRARY_PATH={lib} exec {os.path.realpath(tree / 'usr/bin/tmux')} \"$@\"\n"))
    # A program of its own, not a link: a link to an absolute path is refused when what the
    # town wrote is brought back from a machine.
    host_agents.safe_write_program(bin_dir / "sqlite3", (
        "#!/bin/sh\n# The pinned sqlite3.\n"
        f"exec {os.path.realpath(tree / 'usr/bin/sqlite3')} \"$@\"\n"))
    return bin_dir, (tree,)


# Returns: (the least requests a run may make, those each bead adds) for the program and
#   Haskap's meter: the recommended ones, or the person's own number (no limit: one past any
#   run's) for the whole run.
def bounds(ctx) -> tuple[int, int]:
    n = request_bound(ctx) or request_limit.NO_LIMIT
    return n, PER_BEAD if ctx.request_limit == request_limit.RECOMMENDED else 0


class _Runner:

    # Returns: The launch of the collaborate program, with the Claude Code wrapper (interactive
    #   sessions controlled, Gas Town's hooks added) first on its PATH, then Gas Town, beads,
    #   Dolt and the tools.
    # Errors: ValueError without a task, when Claude Code cannot serve the connection, or
    #   tmux and sqlite3 are not available.
    def prepare(self, ctx):
        least, per_bead = bounds(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Gas Town needs a task")
        if not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("the task is empty")
        host = host_agents.choose(ctx, ctx.entry.manifest.agents)
        gt = ctx.install_dir / ctx.entry.manifest.install.program
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Haskap's count of the sessions' requests, kept outside the jail; its hook only adds
        # to it, and past the town's bound Haskap stops the town (harness.entries.meter_service).
        from harness.entries import meter_service

        meter = Path(meter_service.SOCKET_INSIDE)
        # Every session (the Mayor's, the Witness's, the Refinery's and each polecat's) on the
        # run's own model, pinned: Gas Town's own --model (its cost tiers) is dropped.
        hosted = host_agents.prepare(ctx, host, ctx.scratch / "bin", interactive=True,
                                     hooks=hooks(ctx.entry.source_dir, gt, meter),
                                     pin_model=bare)
        config = hosted.env.get("CLAUDE_CONFIG_DIR")
        if ctx.connection != "claude_sub" and config:
            # A fresh Claude Code configuration (never the person's): an interactive session
            # would otherwise stop at its first-run screens.
            state = Path(config) / ".claude.json"
            if not state.exists():
                state.write_text(json.dumps({"hasCompletedOnboarding": True,
                                             "theme": "dark"}), encoding="utf-8")
        # Its agents' sessions have Claude Code's own home: the commits they make there (and
        # `gt done`'s) need the same git identity as the program's.
        agent_home = Path(hosted.env.get("HOME") or ctx.scratch / "home")
        agent_home.mkdir(parents=True, exist_ok=True)
        (agent_home / ".gitconfig").write_text(GITCONFIG, encoding="utf-8")
        tool_bin, tool_ro = tools(ctx.install_dir, ctx.scratch)
        work = ctx.scratch / "gastown"
        tests = ctx.inputs.get("tests")
        argv = ["/usr/bin/python3", "-I", str(SHIM), "--task", str(task),
                "--workspace", str(ctx.workspace), "--work", str(work),
                "--out", str(ctx.outputs_dir), "--meter", str(meter),
                "--roles", "town", "--max-beads", str(MAX_BEADS),
                "--per-bead", str(per_bead), "--min-bound", str(least),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 180)),
                *(["--tests", str(tests)] if tests is not None else [])]
        path = [hosted.bin_dir, tool_bin, gt.parent, ctx.install_dir / "dolt" / "bin"]
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {
            # The grant token its agents' wrapper reads (never written into it), and kept out
            # of its merge queue's test command (run through Haskap's tool shell: shim).
            **hosted.orchestrator_env,
            **host_agents.orchestrator_commands_env(ctx),
            "HOME": str(home), "LANG": "C.UTF-8", "TERM": "xterm-256color",
            "PATH": ":".join(str(p) for p in path) + ":/usr/bin:/bin",
            # tmux's sockets and Gas Town's temporary files in the jail's own /tmp: a socket's
            # path must be short.
            "TMPDIR": "/tmp", "TMUX_TMPDIR": "/tmp",
            # Nothing of theirs reaches out: no OpenTelemetry export (Gas Town), beads' usage
            # metrics off by its documented switch, the usual opt-out for the rest; Dolt's
            # metrics and version check are off in its configuration (the program).
            "OTEL_SDK_DISABLED": "true", "BD_DISABLE_METRICS": "1", "DO_NOT_TRACK": "1",
            # The run's model for every agent: Gas Town passes Claude Code no --model, and
            # without this each session would use its plan's or its own default.
            "ANTHROPIC_MODEL": bare,
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            # Haskap's in-jail helpers (the check of a test command), bound read-only.
            "HASKAP_SHARED": str(HERE.parent / "_shared" / "injail"),
        }
        shared = HERE.parent / "_shared" / "injail"
        ro = [Path(task), *((Path(tests),) if tests is not None else ()), ctx.install_dir,
              HERE / "shim", shared, *tool_ro, *hosted.ro]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch,
              *(p for p in hosted.rw if p not in (ctx.workspace, ctx.outputs_dir))]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its agents' wrapper, the bd, tmux and sqlite3 programs Haskap wrote
                          # and the pinned tmux and sqlite3 they start are read-only to the
                          # town and every session in it.
                          hidden=hosted.hidden,
                          sealed=(*hosted.sealed, hosted.bin_dir, tool_bin, *tool_ro),
                          # A Codex agent's login shell (Haskap's confined or checked shell).
                          login_shell=hosted.login_shell,
                          # The most requests the whole town may make, counted by Haskap:
                          # its own program stops it sooner, at its bound for the beads filed.
                          meter_bound=max(least, per_bead * MAX_BEADS))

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
                           detail=f"Gas Town's polecats collaborated: {said}.")
        why = rec.get("why") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Gas Town ({said}): {why}.")


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()
