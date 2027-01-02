# adapters/gascity_adapter/shim/haskap_gascity_collaborate.py
# Purpose: "Builders collaborate" with Gas City, inside the entry's jail, through Gas City's own
#   documented commands only (gc init, gc rig add, gc supervisor run, gc register, gc sling,
#   gc session nudge, gc bd list, gc stop):
#   1. the working copy, as it is, becomes the one commit of a bare repository in the run's
#      scratch (the rig's upstream), and the rig is a clone of it: the person's repository
#      and its own git configuration and hooks are never used, and what Gas City writes into
#      its rig (.beads) never reaches the working copy;
#   2. a city is made with Gas City's Gastown template (`gc init --template gastown`), and
#      its documented settings are added to its city.toml: the Deacon, Boot and the dog
#      pools suspended, the orders that would start more agent work or reach outside the city
#      skipped, the polecat pool held to --max-beads, every role's idle and age limits past
#      the longest pause (an hour: harness.entries.run.PAUSE_MAX_S), the provider's model the
#      run's; then the clone is added as the rig, its Refinery's formula variables set (the
#      run's test command, checked by Haskap first, when one is given);
#   3. Gas City's supervisor is started in the foreground (`gc supervisor run`, its state in
#      GC_HOME) and the city registered with it; every role is then a controlled agent
#      session in a tmux pane. The task is slung to the Mayor as a bead (`gc sling
#      gastown.mayor --stdin`) and the Mayor told how to file it (`gc session nudge`): it
#      files the beads (at most --max-beads) and slings each to the rig's polecat pool; a
#      polecat takes each in its own worktree and hands its branch to the Refinery, which
#      merges it into main of the rig's upstream and closes the bead. This program never
#      files, splits or merges anything itself.
#   4. it waits until every bead the Mayor filed is closed, the Mayor files more than
#      allowed, an agent is answered by another model than the run's (--model), the run's
#      request bound (summed by Haskap's meter, harness.entries.meter_service; Codex's
#      requests read from its sessions' own records and reported there too) is passed, or
#      its time runs out (time while the run is paused, its whole jail stopped, is not
#      counted: Clock);
#   5. everything of Gas City's is stopped (`gc stop`, the supervisor, every tmux server),
#      and the merged change (the snapshot to the main of the rig's upstream) is written into
#      the working copy, file by file; the record goes to collaborate.json.
#   Every file it writes into the city is written through a temporary file and a rename,
#   never through a link (write_text_safe).
#   Exits 0 only when every bead was closed and a change was merged.
# Used by: adapters/gascity_adapter/runner.py (the program it starts in the jail).
#   Standard library only, run with the system python and -I.

import argparse
import contextlib
import errno
import importlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

POLL = 5.0
# What Gas City says when its beads' database took over its 15 seconds to start; when it stopped a
# command of beads, two minutes being over; and when it stopped the one that adds its own kinds of
# bead, without which no session can start, but calls all well (exit 0). How often it is asked again.
SLOW_START = "waiting for proxy"
STOPPED = ("deadline exceeded", "timed out after")
UNTYPED = "custom bead types not registered"
START_TRIES = 6
# git run on the snapshot: no hooks, no signing, the same identity everywhere.
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
       "-c", "init.defaultBranch=main")
IDENTITY = (("user.name", "Haskap Gas City"), ("user.email", "gascity@haskap.invalid"))
MAYOR = "gastown.mayor"
# The pack's agents that would start more agent sessions than the run needs: the Deacon
# (its patrol), Boot (the Deacon's watchdog) and the dog pools (Dolt and recovery chores).
SUSPENDED = ("gastown.deacon", "gastown.boot", "gastown.dog", "bd.dog")
# Orders that start agent work (formula orders for the dogs) or keep a long-lived city's store
# (Dolt remotes, backups, compaction): skipped by Gas City's documented [orders] skip, unless
# the task asks for the full crew ("crew: full"), whose dogs and orders they are.
SKIPPED_ORDERS = ("digest-generate", "mol-dog-stale-db", "mol-dog-backup",
                  "dolt-remotes-patrol", "mol-dog-doctor", "mol-dog-compactor",
                  "mol-dog-phantom-db", "jsonl-export")
# Each role's wall-clock limits, past the longest pause.
IDLE = "4h"
RIG_ROLES = ("witness", "refinery", "polecat")

# The names Gas City gives the polecats of its pool, in the order it takes them (the Gastown
# pack's agents/polecat/namepool.txt in the pinned gc): the first is the graph's first polecat.
POLECATS = (
    "furiosa", "nux", "slit", "rictus", "capable", "toast", "dag", "cheedo", "angharad",
    "keeper", "ace", "morsov", "valkyrie", "max", "corpus", "rictus-prime", "organic", "prime",
    "imperator", "warboy", "buzzard", "rock-rider", "vuvalini", "splendid", "many-mothers",
    "bullet-farmer", "people-eater", "immortan", "doof", "coma", "flambe", "pike", "tendril",
    "ridge", "flare", "scrap", "chrome", "nitro", "guzzle", "razor", "blight", "ember", "drift",
    "rattler", "forge", "shard", "dune", "wrecka", "havoc", "salvage",
)

_log = None
# Set while a person has this program's terminal (open_city).
_quiet_log: list[bool] = []


# Writes ``text`` to the program's log (gascity.log in its work folder) and to stderr.
def say(text: str) -> None:
    line = time.strftime("%H:%M:%S ") + text
    if not _quiet_log:
        print(line, file=sys.stderr, flush=True)
    if _log is not None:
        _log.write(line + "\n")
        _log.flush()


# Returns: ``text`` without Gas City's repeated configuration warnings.
def _quiet(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.startswith("named_session "))


# Returns: The completed process of ``argv`` (its output captured and logged).
# Errors: RuntimeError when ``check`` and it fails, naming its last lines.
def run(argv, *, cwd=None, check=True, timeout=600, quiet=False, stdin=None,
        env=None) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, input=stdin,
                           stdin=None if stdin is not None else subprocess.DEVNULL,
                           check=False, env=env)
    except subprocess.TimeoutExpired:
        if check:
            raise RuntimeError(f"{argv[0]} {' '.join(argv[1:3])} did not finish in {timeout}s")
        return subprocess.CompletedProcess(argv, 124, "", "timed out")
    p.stderr = _quiet(p.stderr or "")
    if not quiet:
        say(f"$ {' '.join(str(a) for a in argv)[:300]} -> {p.returncode}")
        for t in (p.stdout + p.stderr).strip().splitlines()[-6:]:
            say("    " + t[:300])
    if check and p.returncode != 0:
        last = (p.stderr or p.stdout).strip().splitlines()[-3:]
        raise RuntimeError(f"`{' '.join(str(a) for a in argv[:3])}` failed: " + " | ".join(last))
    return p


# Returns: haskap_gascity_placed.py, or haskap_gascity_hidden.py, beside this program, as a module.
def _placed():
    return _beside("haskap_gascity_placed")


def _hidden():
    return _beside("haskap_gascity_hidden")


def _beside(name: str):
    at = str(Path(__file__).resolve().parent)
    if at not in sys.path:
        sys.path.insert(0, at)
    return importlib.import_module(name)


# Makes ``bare`` (a bare repository) hold the working copy ``ws`` as it is, as one commit, and
# ``rig`` a clone of it; with ``files`` (Haskap's copy of the working copy's files that its jail
# covers in ``ws`` too, Codex's .codex: what the commit holds of them, read on Haskap's side),
# those files as the copy holds them. The links to Gas City's skills that an earlier city left in the
# project are in neither, and are named in ``left`` (haskap_gascity_placed.py). ``covered``: the
# paths Haskap covers in the rig's own folder too, which is there already with them: its files are
# put in it but those (without_covered). What of the project cannot be read is in neither, and is named in ``unread``.
# Returns: That commit's id.
def snapshot(ws: Path, base: Path, bare: Path, rig: Path, files: str = "",
             covered: list[str] | None = None, left: list[str] | None = None, unread: list[str] | None = None) -> str:
    could_not = _copied(ws, base, lambda folder, names: _placed().own_state(ws, folder, names))
    if unread is not None:
        unread += could_not
    if files and Path(files).is_dir():
        shutil.copytree(files, base, dirs_exist_ok=True)
    gone = _placed().left_over(base)
    if left is not None:
        left += gone
    run([*GIT, "init", "-q", "-b", "main", str(base)])
    run([*GIT, "-C", str(base), "add", "-A"])
    run([*GIT, "-C", str(base), "commit", "-q", "--allow-empty", "-m",
         "The working copy, as Haskap gave it"])
    run([*GIT, "clone", "-q", "--bare", str(base), str(bare)])
    if covered is None:
        run([*GIT, "clone", "-q", f"file://{bare}", str(rig)])
    else:
        side = rig.with_name(".rig.haskap-new")
        run([*GIT, "clone", "-q", "--no-checkout", f"file://{bare}", str(side)])
        shutil.copytree(side / ".git", rig / ".git", symlinks=True)
        shutil.rmtree(side)
        without_covered(rig, "HEAD", covered)
    # (bd reads the person's own formulas there, and makes its store beside them.)
    if (own := ws / ".beads" / "formulas").is_dir():
        _copied(own, rig / ".beads" / "formulas")
    return run([*GIT, "--git-dir", str(bare), "rev-parse", "main"]).stdout.strip()


# Copies the folder ``top`` to ``to``, links as links, but what is no file, such as a pipe or a socket, which git holds none of.
# Returns: The paths in it that cannot be read. Errors: OSError for what else could not be copied, and when ``top`` is one.
def _copied(top: Path, to: Path, ignore=None) -> list[str]:
    try:
        shutil.copytree(top, to, symlinks=True, ignore=ignore, dirs_exist_ok=True)
        return []
    except shutil.Error as exc:
        failed = exc.args[0]
    unread = []
    for at, _, why in failed:
        try:
            mode = os.lstat(at).st_mode
        except FileNotFoundError:
            continue        # (It went meanwhile.)
        except PermissionError:
            mode = 0
        if mode == 0 or stat.S_ISREG(mode) and not os.access(at, os.R_OK) or stat.S_ISDIR(mode) and not os.access(at, os.R_OK | os.X_OK):
            unread.append(os.path.relpath(at, top))
        elif stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode):
            raise OSError(f"{os.path.relpath(at, top)} of your project could not be copied: {why}")
    return sorted(unread)


# Writes ``text`` to ``path`` through a temporary file of its own and a rename, never through a
# link (a link there is refused, not followed).
# Errors: RuntimeError for a link.
def write_text_safe(path: Path, text: str) -> None:
    if path.is_symlink() or os.path.realpath(path) != os.path.abspath(path):
        raise RuntimeError(f"refused to write {path}: it is, or is reached through, a link")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.haskap-tmp")
    tmp.unlink(missing_ok=True)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# Returns: ``value`` as a TOML basic string.
def toml_str(value: str) -> str:
    return json.dumps(str(value))


# The provider Gas City runs Codex's terminal as: Gas City's documented standalone provider
# spec (docs/reference/config.md, ProviderSpec, base = "" with no built-in ancestor) with the
# launch facts of its built-in codex (internal/worker/builtin/profiles.go). A standalone
# provider stages no per-provider overlay into its sessions' folders: Gas City's codex
# overlay writes .codex/hooks.json there, and Haskap gives each folder Codex works in no
# .codex of its own (adapters/_shared/host_agents.py), so no session can add hooks that
# run unchecked. Its role's context reaches it in its first prompt, as for any provider.
CODEX_PROVIDER = "haskap-codex"
# The provider Gas City runs GitHub Copilot CLI's terminal as, the same way: the launch facts of
# its built-in copilot (`copilot --yolo`, its prompt typed once its "❯ " prompt shows, its
# session resumed by --resume), staging no overlay into its sessions' folders. Gas City's
# copilot overlay writes .github/hooks/gascity.json there; Haskap's adapter gives Copilot CLI
# those very hooks from Gas City's pinned source as its user hooks instead
# (adapters/gascity_adapter/runner.py), so each runs once, by the pinned gc.
COPILOT_PROVIDER = "haskap-copilot"
# The provider each --provider is run as in the city's configuration, when not its own.
STANDALONE = {"codex": CODEX_PROVIDER, "copilot": COPILOT_PROVIDER}

# Returns: What the city calls the provider a pack's agent runs as when it is another coding agent
#   than the city's own, in a jail of its own.
def apart_provider(provider: str) -> str:
    return f"haskap-own-{provider}"


# The process a pane shows for an agent in a jail of its own: the program that passes the pane on.
APART_PROCESS = "python3"
# The built-in providers Gas City would start as ACP servers by default, kept on tmux (their
# terminals): OpenCode's `opencode acp` is not what Haskap's wrapper offers it (`opencode run`
# and its terminal, every shell checked by Haskap's plugin). Kimi CLI's sessions are its ACP
# server, Gas City's default for it (`kimi --yolo --no-thinking acp`): Haskap's wrapper starts
# it with its terminal's controls as every session's defaults (adapters/_shared/host_agents.py,
# adapters/kimi_cli_adapter/shim/haskap_kimi_acp.py).
ACP_OFF = ("opencode",)
# The providers whose sessions are on Gas City's ACP transport here (its default for a built-in
# provider with ACP arguments: internal/config/provider.go ProviderSessionCreateTransport).
ACP_SESSIONS = ("kimi",)


# Returns: The lines of the city's configuration for provider ``provider`` on ``model``; ``apart``:
#   for the agents of a pack that run as it in jails of their own (apart_provider), whose panes show
#   the program that passes them on.
def provider_table(provider: str, model: str, apart: bool = False) -> list[str]:
    shown = f', {toml_str(APART_PROCESS)}]' if apart else "]"
    if provider == "codex":
        # Its approvals off, as in `codex exec` (Haskap's jail is its sandbox), on the run's
        # model.
        name = apart_provider(provider) if apart else CODEX_PROVIDER
        return [f"[providers.{name}]", 'base = ""', 'display_name = "Codex CLI"',
                'command = "codex"',
                f'args = ["--ask-for-approval", "never", "--model", {toml_str(model)}]',
                'prompt_mode = "arg"', 'ready_prompt_prefix = "\u203a "', "ready_delay_ms = 3000",
                'process_names = ["codex", "codex-raw"' + shown, "supports_hooks = false",
                'instructions_file = "AGENTS.md"']
    if provider == "copilot":
        # Its approvals Haskap's check (--yolo, as Gas City's built-in copilot); its model the
        # run's (its wrapper's own).
        name = apart_provider(provider) if apart else COPILOT_PROVIDER
        return [f"[providers.{name}]", 'base = ""', 'display_name = "GitHub Copilot"',
                'command = "copilot"', 'args = ["--yolo"]', 'prompt_mode = "none"',
                'ready_prompt_prefix = "\u276f "', "ready_delay_ms = 5000",
                'process_names = ["copilot"' + shown, "supports_hooks = true",
                'instructions_file = "AGENTS.md"', 'resume_flag = "--resume"',
                'resume_style = "flag"']
    if apart:
        # Gas City's own, by another name, always in a pane.
        name = apart_provider(provider)
        return [f"[providers.{name}]", f'base = "builtin:{provider}"', "supports_acp = false",
                f'process_names = ["node", {toml_str(provider)}' + shown,
                *([f"[providers.{name}.option_defaults]", f"model = {toml_str(model)}"]
                  if provider == "claude" else [])]
    return [f"[providers.{provider}.option_defaults]", f"model = {toml_str(model)}"] \
        if provider == "claude" else []


# Returns: The settings this program adds to the city's city.toml (Gas City's documented
#   keys: docs/reference/config.md): the pack's extra agents suspended and the orders of theirs
#   skipped unless ``full`` (the whole crew: the Deacon, Boot, the dogs and every order), the
#   Mayor's idle limit past a pause, and the provider's model the run's ``model`` (for Codex, its
#   standalone provider: CODEX_PROVIDER); ``pack``: the project's own pack, imported by every rig;
#   ``apart``: the coding agents of its agents that are not the city's own, "provider=model" each.
def city_settings(provider: str, model: str, full: bool = False, pack: str = "",
                  apart: tuple[str, ...] = ()) -> str:
    out = ["", "# Added by Haskap (adapters/gascity_adapter/shim/haskap_gascity_collaborate.py)"]
    if pack:
        out += [f"[defaults.rig.imports.{OWN_PACK}]", f"source = {toml_str(pack)}", ""]
    if not full:
        out += ["[orders]", f"skip = [{', '.join(toml_str(o) for o in SKIPPED_ORDERS)}]", ""]
        for name in SUSPENDED:
            out += ["[[patches.agent]]", f"name = {toml_str(name)}", "suspended = true", ""]
    out += ["[[patches.agent]]", f"name = {toml_str(MAYOR)}", f"idle_timeout = {toml_str(IDLE)}",
            ""]
    out += provider_table(provider, model)
    for named in apart:
        name, _, its_model = named.partition("=")
        out += ["", *provider_table(name, its_model, apart=True)]
    # (Gemini CLI's model is its adapter's own, the run's: its wrapper drops any other.)
    out.append("")
    return "\n".join(out)


# The name the project's own pack is imported by (adapters/gascity_adapter/own_pack.py BINDING).
OWN_PACK = "own"


# Returns: ``toml`` (a city.toml `gc init` wrote) with its workspace's provider ``provider``
#   for Codex and Copilot CLI their standalone providers (STANDALONE); with ``panes`` every
#   session in a tmux pane, a provider's of ACP_SESSIONS too (a person opens it there, and no
#   command line of the city's starts an agent); ``apart`` as city_settings takes it.
# Errors: RuntimeError when it names no such provider.
def with_provider(toml: str, provider: str, panes: bool = False,
                  apart: tuple[str, ...] = ()) -> str:
    if provider != "codex" and any(a.startswith("codex=") for a in apart):
        # (An agent of a pack that is Codex: as below.)
        toml, n = re.subn(r"(?m)^\[daemon\]$", "[daemon]\nmax_wakes_per_tick = 1", toml, count=1)
        if n != 1:
            raise RuntimeError("the city's configuration names no daemon")
    if provider in ACP_OFF or (panes and provider in ACP_SESSIONS):
        # Its sessions on the city's own transport, tmux, in its terminal (its built-in
        # provider's documented setting supports_acp): Gas City would start them as its ACP
        # server instead (ACP_OFF says why each is not).
        out, n = re.subn(rf'(?m)^(\[providers\.{provider}\]\n(?:[a-z_]+ = .*\n)*?'
                         rf'base = "builtin:{provider}")$', r"\1\nsupports_acp = false", toml,
                         count=1)
        if n != 1:
            raise RuntimeError(f"the city's configuration names no {provider} provider")
        return out
    if provider not in STANDALONE:
        return toml
    out, n = re.subn(rf'(?m)^provider = "{provider}"$', f'provider = "{STANDALONE[provider]}"',
                     toml, count=1)
    if provider == "copilot":
        if n != 1:
            raise RuntimeError("the city's configuration names no Copilot provider")
        return out
    # One session started at a time (its documented [daemon] max_wakes_per_tick): Codex
    # sessions share one Codex home, whose state database the first one makes.
    out, m = re.subn(r"(?m)^\[daemon\]$", "[daemon]\nmax_wakes_per_tick = 1", out, count=1)
    if n != 1 or m != 1:
        raise RuntimeError("the city's configuration names no Codex provider or daemon")
    return out


# Checks out ``commit`` in the working tree ``wt``, which has nothing of its own, but its files under
# ``covered`` (paths relative to it), each marked skip-worktree in its index.
def without_covered(wt: Path, commit: str, covered: list[str]) -> None:
    run([*GIT, "-C", str(wt), "read-tree", commit])
    tracked = run([*GIT, "-C", str(wt), "ls-files", "-z"], quiet=True).stdout.split("\0")
    skip = [f for f in tracked if f and any(f == c or f.startswith(c.rstrip("/") + "/")
                                           for c in covered)]
    if skip:
        run([*GIT, "-C", str(wt), "update-index", "--skip-worktree", "-z", "--stdin"],
            stdin="\0".join(skip) + "\0")
    run([*GIT, "-C", str(wt), "checkout-index", "-a", "-f"])


# Makes each folder of ``worktrees`` (a Codex or Copilot CLI session's folder that Gas City
# makes a git worktree of the rig ``rig`` in its pre_start: the Refinery's, each polecat's) that
# worktree before the city starts, by git alone, so Gas City's own worktree-setup.sh finds it
# made and only syncs it (its documented idempotent path). Haskap has already given each such
# folder its read-only covers (Codex: no .codex of its own; Copilot CLI: none of the
# configuration a folder it trusts would load that runs unchecked), so the folder is not empty
# and `git worktree add` cannot make it in place: the worktree is added beside it without a
# checkout, its .git file copied in, `git worktree repair` points it there, and its files are
# checked out but those under ``covered`` (the folder's covered paths, relative to it: Codex's
# .codex, Copilot CLI's configuration a folder it trusts loads), each marked skip-worktree in
# its index (git's own "assume this file is as committed" bit), so git neither writes them into
# the covers nor sees them deleted: its status is clean, a commit there keeps them, and
# Haskap gives what they hold through its controls instead (each session's start step, read
# from the rig's commit on Haskap's side).
def premade_worktrees(rig: Path, worktrees: list[str], covered: list[str] = ()) -> None:
    for i, wt in enumerate(map(Path, worktrees)):
        if (wt / ".git").exists():
            continue
        wt.mkdir(parents=True, exist_ok=True)
        side = wt.parent / f".{wt.name}.haskap-new"
        branch = f"gc-{wt.name}-haskap-{i}"
        run([*GIT, "-C", str(rig), "worktree", "add", "--no-checkout", "-b", branch, str(side),
             "origin/main"])
        # (Copied, not renamed: Haskap's covers make the folder a mount of its own.)
        (wt / ".git").write_bytes((side / ".git").read_bytes())
        (side / ".git").unlink()
        side.rmdir()
        run([*GIT, "-C", str(rig), "worktree", "repair", str(wt)])
        without_covered(wt, branch, covered)


# Returns: The settings added for the rig ``rig`` once it is registered: its agents' limits
#   past a pause, its polecat pool held to ``polecats`` at once (0: the pack's own number), and
#   its formulas' variables: main as the target, the test command ``tests`` when given, and
#   ``more`` ({name: value}, the task's "var:" lines).
def rig_settings(rig: str, polecats: int, tests: str, more: dict[str, str] | None = None) -> str:
    named = {"target_branch": "main", "run_tests": "true" if tests else "false",
             "test_command": tests, **(more or {})}
    out = ["", "# Added by Haskap for the rig", "[[patches.rigs]]", f"name = {toml_str(rig)}", "",
           "[patches.rigs.formula_vars]", *(f"{k} = {toml_str(v)}" for k, v in named.items()), ""]
    # (Each [[rigs.patches]] is the last [[rigs]] table's: the rig `gc rig add` wrote.)
    for name in RIG_ROLES:
        out += ["[[rigs.patches]]", f"agent = {toml_str(name)}",
                f"idle_timeout = {toml_str(IDLE)}"]
        if name == "polecat" and polecats:
            out += [f"max_active_sessions = {int(polecats)}"]
        out.append("")
    return "\n".join(out)


# Returns: The Mayor's instructions for ``task`` (its bead ``bead``): file it as at most
#   ``max_beads`` beads of rig ``rig`` (0: as many as it finds right) and sling each to the
#   rig's polecat pool (whose Refinery merges each), without doing the work itself.
def mayor_brief(task: str, max_beads: int, rig: str, bead: str) -> str:
    split = (f"at most {max_beads} beads" if max_beads else
             "as many beads as its parts need")
    return (f"A person asks Gas City for this change to the rig `{rig}` (your task bead "
            f"{bead or 'is this one'}). Split it into {split} yourself: "
            f"file each with `gc bd create --rig {rig} \"<title>\" -t task -d \"<what to do>\" "
            "--json` (it prints the bead's id); each bead's description gives the person's "
            "own words for its part unchanged, every step of it (the whole task when it is "
            "one part), so the polecat does exactly what was asked; then sling each to the "
            f"rig's polecats with `gc sling {rig}/gastown.polecat <bead-id>` (its Refinery "
            "merges each polecat's work). Do not make the change yourself, do not create "
            "other rigs or crew, and say \"filed\" when every bead is slung.\n\n"
            "The task (quoted):\n\n" + quoted(task) + "\n")


# Returns: ``text`` with every line quoted ("> "): a line that starts with "-" (a list item)
#   is never taken for an option of a command it passes through.
def quoted(text: str) -> str:
    return "\n".join("> " + ln for ln in text.strip().splitlines())


# Returns: Haskap's count of every session's requests, from its meter at ``meter``:
#   (requests, usage, sessions); (0, {}, []) while it cannot be read.
def metered(meter: Path) -> tuple[int, dict, list]:
    got = _meter(meter, {"op": "total"})
    return (int(got.get("requests") or 0), dict(got.get("usage") or {}),
            list(got.get("sessions") or []))


# Returns: The meter's answer to ``req`` ({} when it cannot be reached).
def _meter(meter: Path, req: dict) -> dict:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(20)
            s.connect(str(meter))
            s.sendall(json.dumps(req).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data or b"{}")
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Reports each Codex session's model requests to Haskap's meter: one per token count Codex
# records for a model response in its session file (``home``/sessions/**/rollout-*.jsonl),
# with the model its turn context names. Haskap's meter only adds, so a file rewritten or
# removed lowers nothing.
def meter_codex(home: Path, meter: Path) -> None:
    for f in sorted((home / "sessions").glob("**/rollout-*.jsonl")):
        session = re.sub(r"[^A-Za-z0-9_-]", "", f.stem)[-120:]
        ids, models, n = [], set(), 0
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            payload = row.get("payload") if isinstance(row, dict) else None
            if not isinstance(payload, dict):
                continue
            if row.get("type") == "turn_context" and isinstance(payload.get("model"), str):
                models.add(payload["model"])
            if payload.get("type") == "token_count" and payload.get("info"):
                n += 1
                ids.append(f"{session}-{n}")
        if ids:
            _meter(meter, {"op": "add", "session": session, "role": "codex", "ids": ids,
                           "usage": {}, "models": sorted(models)})


# Returns: The task beads of rig ``rig`` the Mayor has filed, by id with their status: issues
#   of the rig that are work (task, bug, feature, chore), not Gas City's own (convoys,
#   molecules, wisps, sessions, mail). None when it could not be had.
def task_beads(city: Path, rig: str) -> dict[str, dict] | None:
    p = run(["gc", "bd", "list", "--rig", rig, "--all", "--json", "--limit", "0"], cwd=city,
            check=False, quiet=True, timeout=120)
    try:
        got = json.loads(p.stdout or "[]")
    except ValueError:
        return None
    if p.returncode != 0:
        return None
    out = {}
    for it in got if isinstance(got, list) else []:
        if not isinstance(it, dict):
            continue
        kind = str(it.get("issue_type") or it.get("type") or "")
        labels = {str(x) for x in it.get("labels") or []}
        if kind not in ("task", "bug", "feature", "chore"):
            continue
        if any(lb.startswith("gc:") for lb in labels):
            continue
        out[str(it.get("id"))] = {"id": str(it.get("id")), "title": str(it.get("title") or ""),
                                  "status": str(it.get("status") or "unknown"),
                                  "assignee": str(it.get("assignee") or "")}
    return out


# Returns: Whether the Mayor's own task bead ``bead`` (in the city's store) is closed.
def mayor_done(city: Path, bead: str) -> bool:
    if not bead:
        return False
    p = run(["gc", "bd", "show", bead, "--json"], cwd=city, check=False, quiet=True, timeout=120)
    try:
        got = json.loads(p.stdout or "null")
    except ValueError:
        return False
    one = got[0] if isinstance(got, list) and got else got
    return isinstance(one, dict) and one.get("status") == "closed"


# Says who has each bead of ``now`` that changed hands since ``before`` (both by id), so
# the run's graph follows the city: a polecat that took one, the Refinery it was handed to.
# ``agents``: the coding agent of each agent of the project's pack that is not the city's own.
def say_hands(before: dict[str, dict], now: dict[str, dict], agents: dict[str, str]) -> None:
    for key, bead in now.items():
        who = bead["assignee"]
        if bead["status"] == "closed" or who == (before.get(key) or {}).get("assignee", ""):
            continue
        name = who.rsplit("/", 1)[-1].rsplit(".", 1)[-1]
        if who.rsplit("/", 1)[-1].startswith(OWN_PACK + "."):
            agent = next((a for n, a in agents.items() if name == n or re.fullmatch(
                re.escape(n) + r"-\d+", name)), "")
            say(f"Your pack's {name}{f' ({agent})' if agent else ''} has: {bead['title'][:120]}")
        elif name == "refinery":
            say(f"The Refinery has: {bead['title'][:120]}")
        elif name in POLECATS:
            say(f"Polecat {POLECATS.index(name) + 1} works on: {bead['title'][:120]}")
        elif name == "mayor":
            say(f"The Mayor has: {bead['title'][:120]}")


_panes: dict[str, str] = {}


# Returns: The tmux servers' sockets of this jail.
def _sockets() -> list[Path]:
    d = Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"
    return sorted(d.glob("*")) if d.is_dir() else []


# Appends each agent session's pane to ``log`` (panes.log in the work folder) when it has
# changed: what each session showed, kept after the session is gone.
def record_panes(log: Path) -> None:
    for sock in _sockets():
        ls = run(["tmux", "-S", str(sock), "list-sessions", "-F", "#{session_name}"],
                 check=False, quiet=True, timeout=15)
        for name in ls.stdout.split():
            pane = run(["tmux", "-S", str(sock), "capture-pane", "-p", "-t", name],
                       check=False, quiet=True, timeout=15).stdout
            shown = "\n".join(ln for ln in pane.splitlines() if ln.strip())
            if shown and _panes.get(name) != shown:
                _panes[name] = shown
                with log.open("a", encoding="utf-8") as f:
                    f.write(f"===== {time.strftime('%H:%M:%S')} {name}\n{shown[-4000:]}\n")


# What git repository ``git_dir`` holds, read by one process of git's.
class Blobs:

    def __init__(self, git_dir: Path) -> None:
        self._git = subprocess.Popen([*GIT, "--git-dir", str(git_dir), "cat-file", "--batch"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        self._git.stdin.close()
        self._git.stdout.close()
        self._git.wait()

    # Returns: What blob ``sha`` holds. Errors: RuntimeError when git does not give it.
    def read(self, sha: str) -> bytes:
        self._git.stdin.write(sha.encode() + b"\n")
        self._git.stdin.flush()
        said = self._git.stdout.readline().split()
        if len(said) != 3 or said[1] != b"blob":
            raise RuntimeError(f"git could not read {sha}")
        data = self._git.stdout.read(int(said[2]))
        self._git.stdout.read(1)
        if len(data) != int(said[2]):
            raise RuntimeError(f"git could not read {sha}")
        return data


# What git calls a file, one that can be run, and a link.
PLAIN, RUNS, LINK = "100644", "100755", "120000"


# Returns: What is at ``target``, as git holds it: a link's target, a file's bytes; None where neither is, or it cannot be read.
def _as_held(target: Path) -> bytes | None:
    try:
        return os.fsencode(os.readlink(target)) if target.is_symlink() else (_placed().plain(target) or (None,))[0]
    except OSError:
        return None


# Writes the change from ``base`` to ``final`` of repository ``git_dir`` into the working
# copy ``ws``, file by file (added and changed files written with their mode, deleted ones
# removed); nothing of the repository's configuration is involved. What Gas City itself put there
# (``placed``, a haskap_gascity_placed.Placed) is not written: where the project has something of
# its own at such a path (commit ``had``), that stays, and so does what was changed there meanwhile. (Named in ``placed``: a repository within it,
# as git holds none of its files; what could not be written, or what has something of the project's
# in its place, which costs no other file its way back.)
# ``only``: the paths written, when not all of them; ``look``: none is, they are only told.
# Returns: The paths changed.
def write_back(git_dir: Path, base: str, final: str, ws: Path, placed, had: str,
               only: set[str] | None = None, look: bool = False) -> list[str]:
    g = [*GIT, "--git-dir", str(git_dir)]
    rows = run([*g, "diff", "--raw", "--no-abbrev", "--no-renames", "-z", base, final], quiet=True).stdout.split("\0")
    rows = [(*row[1:].split(" "), path) for row, path in zip(rows[::2], rows[1::2])
            if path and ".." not in Path(path).parts and not path.startswith("/") and (only is None or path in only)]
    # (A file can come where a folder was, and the other way round.)
    rows.sort(key=lambda row: row[4] != "D")
    if not rows:
        return []
    listed = run([*g, "ls-tree", "-r", "-z", had], quiet=True).stdout.split("\0")
    was = {path: what.split(" ") for what, _, path in (x.partition("\t") for x in listed) if path}
    placed.look(run([*g, "diff", "--name-only", "-z", had, final, "--", ":(glob)**/" + _placed().OWNERSHIP],
                    quiet=True).stdout.split("\0"))
    changed = []
    with Blobs(git_dir) as blobs:
        for row in rows:
            path = row[-1]
            try:
                if _put(blobs, row, ws, placed, was.get(path, [""]), look, base != had):
                    changed.append(path)
                if not look:
                    placed.failed.pop(path, None)
            except (OSError, RuntimeError) as exc:
                why, what = getattr(exc, "strerror", None) or str(exc), None
                if row[1] in (PLAIN, RUNS, LINK):
                    with contextlib.suppress(OSError, RuntimeError):
                        what = blobs.read(row[3])
                        what = os.fsdecode(what) if row[1] == LINK else what
                placed.failed[path] = (f"{'it is still there: ' if row[4] == 'D' else ''}{why}", what)
    return changed


# Writes one ``row`` of write_back; ``mine``: what the project had there when the run started ([mode, "blob", sha] or [""]).
# ``more``: some of the change was written before. Returns: Whether the project is another for it.
# Errors: OSError, RuntimeError; the project has then what it had there.
def _put(blobs: Blobs, row: tuple, ws: Path, placed, mine: list[str], look: bool, more: bool) -> bool:
    old, mode, old_sha, sha, status, path = row
    target = ws / path
    if placed.state(path):
        if mode in (PLAIN, RUNS) and _hidden().in_its_folder(path):
            placed.apart[path] = blobs.read(sha)
        elif status == "D":
            placed.apart.pop(path, None)
        return False
    if mode not in (PLAIN, RUNS, LINK) and status != "D":
        if path not in placed.repositories:
            placed.repositories.append(path)
        return False
    there, mine_now = _as_held(target), placed.wrote.get(path)
    had = blobs.read(mine[2]) if mine[0] in (PLAIN, RUNS, LINK) else None
    unread = there is None and os.path.lexists(target) and not target.is_dir()
    if status == "D":
        # (A file that was the city's alone is not the one of that name that git ignores in the project.)
        if old not in (PLAIN, RUNS, LINK) or there is None and (not unread or had is None) or (
                had is None and there != blobs.read(old_sha) and (mine_now is None or there != mine_now.left)) or placed.gone(path, blobs.read(old_sha)):
            return False
        own = None
    else:
        if mode == LINK:
            to = placed.link(path, os.fsdecode(blobs.read(sha)))
            own = None if to is None else os.fsencode(to)
        else:
            own = placed.file(path, blobs.read(sha), had if mine[0] != LINK else None)
        if own is None:
            # Nothing but what the project had: so it is again, where an earlier part of the change was written.
            if look or mine_now is None or there != mine_now.left:
                return False
            (own, mode), status = mine_now.first, ""
    if look:
        return True
    if mine_now and own == mine_now.left != there:
        # (Nothing new since it was written: what was done with it there after that stays.)
        return True
    ignored = "your project has a file there that git ignores"
    if unread:
        raise OSError(errno.EACCES, ignored if had is None and mine_now is None else "what is there now cannot be read")
    if there != own and (there is not None or not target.is_dir()) and (why := placed.by_another(path, had, there)):
        raise OSError(errno.EEXIST, why)
    if had is None and mine_now is None and there not in (None, own):
        raise OSError(errno.EEXIST, ignored)
    first = mine_now.first if mine_now else (there, LINK if target.is_symlink() else RUNS if os.access(target, os.X_OK) else PLAIN)
    _not_by_link(ws, target)
    if own is None:
        target.unlink(missing_ok=True)
    else:
        _in_place(ws, target)
        _write(target, own, mode)
    placed.wrote[path] = _placed().Wrote(own, first)
    return more or status != ""


# Puts ``data``, a file's or a link's of git's ``mode``, at ``target`` in one step: what is there stays when that fails.
def _write(target: Path, data: bytes, mode: str) -> None:
    fd, new = tempfile.mkstemp(prefix=".haskap-", dir=target.parent)
    try:
        with open(fd, "wb") as f:
            if mode != LINK:
                f.write(data)
        if mode == LINK:
            os.unlink(new)
            os.symlink(os.fsdecode(data), new)
        else:
            os.chmod(new, 0o755 if mode == RUNS else 0o644)
        os.replace(new, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(new)
        raise


# Errors: OSError, where ``target`` of the project ``ws`` is reached by a link in it.
def _not_by_link(ws: Path, target: Path) -> None:
    if any((ws / folder).is_symlink() for folder in target.relative_to(ws).parents[:-1]):
        raise OSError(errno.ELOOP, "a link of your project is in the place of its folder")


# Makes room for ``target`` of the project ``ws``: its folder is made, and there is no folder with nothing left in it.
# Errors: OSError, where another thing of the project's is in its place, or in that of its folder.
def _in_place(ws: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir() and not target.is_symlink():
        kept = next((Path(folder, names[0]) for folder, _, names in os.walk(target) if names), None)
        if kept is not None:
            raise OSError(errno.ENOTEMPTY, f"your project has a folder there, with {kept.relative_to(ws)}")
        for folder, _, _ in os.walk(target, topdown=False):
            os.rmdir(folder)


# A time limit that counts only the time this program ran: a gap far longer than its poll
# (the run was paused, its whole jail stopped) is not counted.
class Clock:
    GAP = 30.0

    def __init__(self, limit: float) -> None:
        self.limit, self.used = float(limit), 0.0
        self.last = time.monotonic()

    # Returns: Whether the time limit has passed.
    def expired(self) -> bool:
        now = time.monotonic()
        step = now - self.last
        self.last = now
        if step < self.GAP:
            self.used += step
        return self.used > self.limit


# Turns a stop (SIGTERM) into KeyboardInterrupt, so the city is still torn down.
def _stopped(*_) -> None:
    raise KeyboardInterrupt


# Returns: The environment of a command that registers the city: HOME unset, so Gas City's
#   check for a platform service's home (which a jail's own HOME never passes) does not
#   apply; its state is GC_HOME's either way.
def _register_env() -> dict:
    return {k: v for k, v in os.environ.items() if k != "HOME"}


# The longest path a unix socket may have (sun_path, with its ending NUL), and how much of it
# Gas City's ACP sessions' control sockets add to GC_HOME's path
# (GC_HOME/acp/<8 hex>/s<8 hex>.sock: cmd/gc/providers.go providerStateDir,
# internal/runtime/acp).
SUN_PATH = 107
ACP_SOCKET_TAIL = len("/acp/01234567/s01234567.sock")
# Where GC_HOME was, while it is the jail's own (acp_home), for teardown.
_MOVED_HOME: list[Path] = []


# For a provider on Gas City's ACP transport (ACP_SESSIONS), whose
# sessions' control sockets under the run's GC_HOME would be past a socket's longest path:
# GC_HOME is a folder of the jail's own /tmp instead (as tmux's sockets are, TMUX_TMPDIR), its
# contents copied to the run's own at teardown (keep_home).
def acp_home(provider: str) -> None:
    home = os.environ.get("GC_HOME", "")
    if provider not in ACP_SESSIONS or not home \
            or len(os.path.abspath(home)) + ACP_SOCKET_TAIL <= SUN_PATH:
        return
    short = Path(tempfile.mkdtemp(prefix="gc-home-", dir="/tmp"))
    _MOVED_HOME.append(Path(home))
    os.environ["GC_HOME"] = str(short)


# Copies a GC_HOME acp_home moved back to the run's own (its sockets and locks left out).
def keep_home() -> None:
    while _MOVED_HOME:
        dest = _MOVED_HOME.pop()
        src = Path(os.environ.get("GC_HOME", ""))
        if src.is_dir():
            shutil.copytree(src, dest, dirs_exist_ok=True, symlinks=True,
                            ignore=lambda _d, names: [n for n in names
                                                      if n.endswith((".sock", ".lock"))])
        os.environ["GC_HOME"] = str(dest)


# Runs ``argv``, a Gas City command that makes a database for its beads, in ``cwd``: with beads'
# `init` going on by itself where Gas City stops it (haskap_bd_init.py, its records in ``work``).
# Returns: "" when it is done; else what it says of the database: SLOW_START, one of STOPPED, or
#   UNTYPED.
# Errors: RuntimeError when it fails for another reason.
def makes_beads(argv: list[str], cwd: Path, work: Path) -> str:
    bd = work / "beads-init" / "bd"
    bd.parent.mkdir(parents=True, exist_ok=True)
    write_text_safe(bd, "#!/bin/sh\nexec " + shlex.join([
        "/usr/bin/python3", "-I", str(Path(__file__).with_name("haskap_bd_init.py")),
        shutil.which("bd") or "bd", str(bd.parent)]) + ' "$@"\n')
    bd.chmod(0o755)
    try:
        p = run(argv, cwd=cwd, timeout=900, env={**os.environ, "BD_BIN": str(bd)})
        said, why = p.stdout + p.stderr, (UNTYPED,)
    except RuntimeError as exc:
        said, why = str(exc), (SLOW_START, *STOPPED)
        if not any(w in said for w in why):
            raise
    return next((w for w in why if w in said), "")


# Has haskap_bd_init.py do ``what`` ("set-aside" or "forget") with its records of ``beads``, once the
# `bd init` that goes on for them is done.
def bd_records(beads: Path, work: Path, what: str) -> None:
    run([str(work / "beads-init" / "bd"), what], check=False, timeout=1800,
        env={**os.environ, "BEADS_DIR": str(beads)})


# Makes the new city ``city`` from Gas City's Gastown template. On a busy computer or a slow machine
#   its beads' database can be too slow for Gas City, in two ways that no setting changes: over 15
#   seconds to start (dbproxy/proxy/endpoint.go, openDeadline), and the city is made again, from
#   none; or over two minutes to build (beads_provider_lifecycle.go, providerOpTimeout), and Gas
#   City is asked again for the same city, whose database is being built all the while.
# Errors: RuntimeError when it fails for another reason, or at those START_TRIES times.
def new_city(city: Path, provider: str, work: Path) -> None:
    for _ in range(START_TRIES):
        why = makes_beads(["gc", "init", "--template", "gastown", "--default-provider", provider,
                           "--no-start", "--skip-provider-readiness", str(city)], work, work)
        if not why:
            return
        if why == SLOW_START:
            say("Its database took too long to start: the city is made again")
            # (Its `bd init` may still be going on: the next city's is never answered by it.)
            bd_records(city / ".beads", work, "forget")
            shutil.rmtree(city, ignore_errors=True)
        else:
            say("Its database takes long to build: Gas City is asked again")
    raise RuntimeError(f"Gas City's database was too slow {START_TRIES} times on this computer: {why}")


# Adds the rig ``rig`` to ``city`` as ``name``, asked again where the rig's own database was too slow
#   (new_city). Gas City adds a rig only where no beads are, so those it stopped waiting for are set
#   aside once built, and what it runs next as `bd init` puts them back (haskap_bd_init.py); others
#   it left are taken away. (It deletes a .beads it made when it fails, never one that was there.)
# Errors: RuntimeError when it fails for another reason, or at that START_TRIES times.
def add_rig(city: Path, rig: Path, name: str, work: Path) -> None:
    beads, before = rig / ".beads", work / "beads-init" / "before"
    if os.path.lexists(beads) and not beads.is_dir():
        raise RuntimeError("the project holds a file named .beads, where Gas City keeps its tasks in a "
                           "folder of that name: rename the file")
    beads.mkdir(mode=0o700, exist_ok=True)
    shutil.copytree(beads, before, symlinks=True)
    for _ in range(START_TRIES):
        why = makes_beads(["gc", "rig", "add", str(rig), "--name", name], city, work)
        if not why:
            return
        say("The rig's database takes long: Gas City is asked again")
        if why != UNTYPED:
            if why in STOPPED:
                bd_records(beads, work, "set-aside")
            shutil.rmtree(beads, ignore_errors=True)
            shutil.copytree(before, beads, symlinks=True)
    raise RuntimeError(f"Gas City's database was too slow {START_TRIES} times on this computer: {why}")


# What of the city Gas City's commands write, under its folder's .gc: never its scripts, services or
# settings, which its supervisor starts programs by.
COMMANDS_WRITE = ("nudges", "runtime", "session-name-locks")


# Starts the program that runs Gas City's commands for the pack's agents in jails of their own
# (haskap_gc_relay.py), which may write only what such a command needs: the city's and its rig's
# beads, what sessions tell each other and the city's events.
def serve_relay(a, city: Path, rig: Path, work: Path) -> None:
    tmp = work / "relay-tmp"
    may = [tmp, *(city / ".gc" / d for d in COMMANDS_WRITE), city / ".beads", rig / ".beads"]
    for d in (Path(a.relay), *may):
        d.mkdir(parents=True, exist_ok=True)
    for one in (city / ".gc" / "events.jsonl", city / ".gc" / "events.jsonl.lock",
                city / ".beads.gate.lock", rig / ".beads.gate.lock",
                Path(os.environ["GC_HOME"]) / "cache" / "repos" / ".packman-cache.lock"):
        one.parent.mkdir(parents=True, exist_ok=True)
        one.touch()
        may.append(one)
    log = (work / "relay.log").open("a", encoding="utf-8")
    subprocess.Popen(["/usr/bin/python3", "-I",
                      str(Path(__file__).with_name("haskap_gc_relay.py")), "serve", a.relay,
                      a.relay_shell, *map(str, may), "/dev"], stdin=subprocess.DEVNULL,
                     stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "TMPDIR": str(tmp)})
    for named in a.pack_agent:
        name, _, agent = named.partition("=")
        say(f"Your pack's {name} is {agent}, in a sandbox of its own")


# Makes the city at ``city`` for ``a`` (the run's arguments) and starts it: `gc init` with the
# Gastown template, Haskap's settings, the rig, the supervisor and the registration.
# Returns: The supervisor's process.
# Errors: RuntimeError when a step fails or the test command is refused.
def city_start(city: Path, rig: Path, a, work: Path) -> subprocess.Popen:
    panes, pack = bool(getattr(a, "panes", False)), getattr(a, "pack", "")
    apart = tuple(getattr(a, "apart", None) or ())
    if not panes:
        acp_home(a.provider)
    new_city(city, a.provider, work)
    toml = city / "city.toml"
    if pack:
        shutil.copytree(pack, city / "packs" / OWN_PACK)
        main = city / "pack.toml"
        write_text_safe(main, main.read_text(encoding="utf-8")
                        + f"\n[imports.{OWN_PACK}]\nsource = \"./packs/{OWN_PACK}\"\n"
                        # (Its services, the city's alone: a rig's pack may have none.)
                        + (f"\n[imports.{OWN_PACK}-services]\n"
                           f"source = \"./packs/{OWN_PACK}/services\"\n"
                           if (Path(pack) / "services" / "pack.toml").is_file() else ""))
    write_text_safe(toml, with_provider(toml.read_text(encoding="utf-8"), a.provider, panes, apart)
                    + city_settings(a.provider, a.model, bool(getattr(a, "full", False)),
                                    f"./packs/{OWN_PACK}" if pack else "", apart))
    tests = Path(a.tests).read_text(encoding="utf-8").strip() if a.tests else ""
    more = dict(v.split("=", 1) for v in getattr(a, "var", None) or ())
    # The command lines its Refinery and polecats run by their formulas.
    for name, line in (("test command", tests),
                       *((k, v) for k, v in more.items() if k.endswith("_command") and v)):
        if not line:
            continue
        sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
        import risk_client  # Haskap's in-jail check, bound read-only

        allowed, why = risk_client.ask(line, str(rig))
        if not allowed:
            raise RuntimeError(f"Haskap refused the {name}: {why}")
    add_rig(city, rig, a.rig, work)
    premade_worktrees(rig, list(getattr(a, "worktree", None) or ()),
                      list(getattr(a, "covered", None) or ()))
    write_text_safe(toml, toml.read_text(encoding="utf-8")
                    + rig_settings(a.rig, getattr(a, "polecats", a.max_beads), tests, more))
    run(["gc", "config", "show"], cwd=city, check=False, timeout=120, quiet=True)
    if apart:
        serve_relay(a, city, rig, work)
    log = (work / "supervisor.log").open("a", encoding="utf-8")
    sup = subprocess.Popen(["gc", "supervisor", "run"], cwd=city, stdout=log,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           env={**os.environ, "GC_SUPERVISOR_LOG_TEE": "0"})
    # (Its socket's place depends on how long GC_HOME's path is: Gas City's own status says.)
    deadline = time.monotonic() + 120
    while sup.poll() is None and run(["gc", "supervisor", "status"], cwd=city, check=False,
                                     quiet=True, timeout=60).returncode != 0:
        if time.monotonic() > deadline:
            raise RuntimeError("Gas City's supervisor did not start (see supervisor.log)")
        time.sleep(1)
    if sup.poll() is not None:
        raise RuntimeError("Gas City's supervisor stopped as it started (see supervisor.log)")
    run(["gc", "register", str(city)], cwd=city, timeout=600, env=_register_env())
    return sup


# Gives the Mayor the task: slung to it as a bead that holds the whole brief (`gc sling
# gastown.mayor --stdin`), then the brief typed into its session too (`gc session nudge`), retried
# until its session is up. (Words typed as a session starts can be lost, and a Mayor that then
# finds a bead of the bare task makes the change itself, which nothing merges.)
# Returns: The task bead's id ("" when Gas City named none).
# Errors: RuntimeError when the Mayor's session never takes the brief.
def give_task(city: Path, task: str, a) -> str:
    first = next((ln.strip() for ln in task.splitlines() if ln.strip()), "The task")[:120]
    p = run(["gc", "sling", MAYOR, "--stdin"], cwd=city, check=False, timeout=300,
            stdin=first.lstrip("-# ").strip() + "\n" + mayor_brief(task, a.max_beads, a.rig, ""))
    m = re.search(r"Created (\S+)", p.stdout + p.stderr)
    bead = m.group(1) if m else ""
    brief = mayor_brief(task, a.max_beads, a.rig, bead)
    deadline = time.monotonic() + 600
    while True:
        p = run(["gc", "session", "nudge", MAYOR, "--delivery", "immediate", brief], cwd=city,
                check=False, timeout=300)
        if p.returncode == 0:
            return bead
        if time.monotonic() > deadline:
            raise RuntimeError("the Mayor's session did not take the task: "
                               + " | ".join((p.stderr or p.stdout).strip().splitlines()[-2:]))
        time.sleep(5)


# Makes each link under ``root`` one that can be brought back from a machine, where each
# writable place of the jail (``places``: those under ``root``, each brought back on its own,
# and ``root``) comes back alone, and a link that is absolute or leads out of its place is
# refused: one into the innermost place holding it relative, to the same file; one out of that
# place (a view Gas City makes again when a city starts: its rigs' formulas by their absolute
# paths, cmd/gc/formula_resolve.go ResolveFormulas; a session folder's .opencode/skills links
# into its own cache under GC_HOME) taken out. The city is stopped by now.
def relative_links(root: Path, places=()) -> None:
    base = os.path.abspath(root)
    inner = {os.path.abspath(p) for p in places}
    roots = sorted({base, *(r for r in inner if os.path.commonpath([base, r]) == base)},
                   key=len, reverse=True)
    for dirpath, dirs, files in os.walk(base):
        for name in (*dirs, *files):
            p = os.path.join(dirpath, name)
            try:
                target = os.readlink(p)
            except OSError:
                continue
            real = os.path.normpath(os.path.join(dirpath, target))
            own = next(r for r in roots if os.path.commonpath([r, p]) == r)
            stays = os.path.commonpath([own, real]) == own
            if stays and not os.path.isabs(target):
                continue
            try:
                os.unlink(p)
                if stays:
                    os.symlink(os.path.relpath(real, dirpath), p)
            except OSError as exc:
                say(f"a link in its work folder could not be made relative: {p}: {exc}")


# Stops everything of Gas City's this program started: the city's sessions and Dolt server
# (gc stop), the supervisor, and every tmux server under this jail's tmux folder; then its
# work folder's links made ones that can be brought back (relative_links: the city folder,
# and ``places``, the jail's other writable places under it).
# Returns: The tree of ``rig``'s files as the city left them, before those links were changed: a link
#   of the person's own that is taken out of the work folder is none they deleted. ("" without a
#   rig, or when it could not be had.)
def teardown(city: Path, sup, places=(), rig: Path | None = None, look=lambda: None, unread: list[str] | None = None) -> str:
    if (city / "city.toml").is_file():
        run(["gc", "stop", str(city)], cwd=city, check=False, timeout=180)
    if sup is not None and sup.poll() is None:
        sup.terminate()
        try:
            sup.wait(timeout=60)
        except subprocess.TimeoutExpired:
            sup.kill()
            sup.wait()
    for sock in _sockets():
        run(["tmux", "-S", str(sock), "kill-server"], check=False, timeout=30, quiet=True)
    after = ""
    try:
        after = tree_of(rig, unread) if rig is not None else ""
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        say(f"what was changed in the rig's folder could not be read: {exc}")
    look()
    keep_home()
    # (The city folder is a place of its own, bound over it with its .claude folder, which holds
    # Haskap's sealed settings.)
    relative_links(city.parent, (city, city / ".claude", *places))
    return after


# Waits, looking every POLL seconds at the city ``city`` (its work folder ``work``), until every
# bead the Mayor filed for the task is done, or a bound of ``a`` is reached; ``record`` is kept
# as it goes, with why it stopped short.
def until_done(city: Path, work: Path, sup, a, meter: Path, record: dict) -> None:
    seen: dict[str, dict] = {}
    clock = Clock(a.timeout)
    idle = 0
    while True:
        record_panes(work / "panes.log")
        if a.codex_home:
            meter_codex(Path(a.codex_home), meter)
        # The beads are the Mayor's: every task bead of the rig it has filed so far.
        beads = task_beads(city, a.rig) or {}
        say_hands(seen, beads, record["agents"])
        seen.update(beads)
        bound = max(a.min_bound, a.per_bead * max(1, len(seen)))
        record["bound"] = bound
        used, usage, sessions = metered(meter)
        record.update(beads=list(seen.values()), requests=used, usage=usage,
                      sessions=sessions)
        if a.max_beads and len(seen) > a.max_beads:
            record["why"] = (f"the Mayor filed {len(seen)} beads, more than the "
                             f"{a.max_beads} this run allows")
            break
        if seen and all(b["status"] == "closed" for b in seen.values()):
            break
        # (Looked at twice, so a bead it filed just before it closed its own is seen.)
        idle = idle + 1 if not seen and mayor_done(city, record["task_bead"]) else 0
        if idle >= 2:
            record["why"] = ("the Mayor closed its task without handing any work out, so there "
                             "is nothing to merge; start it again")
            break
        other = sorted({m for x in sessions for m in x.get("models") or []
                        if not m.startswith(a.model)})
        if other:
            record["why"] = (f"an agent was answered by {', '.join(other)}, not the run's "
                             f"model {a.model}")
            break
        if used > bound:
            record["why"] = (f"its agents made {used} model requests, more than its "
                             f"bound {bound}")
            break
        if sup.poll() is not None:
            record["why"] = "Gas City's supervisor stopped (see supervisor.log)"
            break
        if clock.expired():
            record["why"] = (f"not every bead was done in {a.timeout}s"
                             if seen else f"the Mayor filed no bead in {a.timeout}s")
            break
        time.sleep(POLL)


# What is merged while a person works in the city: the main of the rig's upstream ``bare``,
# written into the working copy ``ws`` each time it moves (from ``base`` on).
class Merges:

    def __init__(self, bare: Path, base: str, ws: Path, placed) -> None:
        self.bare, self.base, self.at, self.ws, self.placed = bare, base, base, ws, placed
        self.changed: set[str] = set()

    # Writes what was merged since the last look. Returns: whether anything was.
    def bring(self) -> bool:
        now = run([*GIT, "--git-dir", str(self.bare), "rev-parse", "main"],
                  quiet=True).stdout.strip()
        if now == self.at:
            return False
        got = write_back(self.bare, self.at, now, self.ws, self.placed, self.base)
        self.at = now
        self.changed |= set(got)
        say(f"Merged into your working copy: {', '.join(got[:8])}" if got else
            "Merged, with no file changed")
        return True


# Looks at what git hides in the agents' folders (``of``, a haskap_gascity_hidden.Hidden) while the city is at work: such a
# folder goes once its work is merged.
class Unseen:

    def __init__(self, of) -> None:
        self.of, self._ended = of, threading.Event()
        self._at_work = threading.Thread(target=self._follow, daemon=True)
        self._at_work.start()

    def _follow(self) -> None:
        while not self._ended.wait(POLL):
            self._look()

    def _look(self) -> None:
        try:
            self.of.look()
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            say(f"looking at the agents' folders: {exc}")

    # Looks once more, when all agents are ended, and no more after that.
    def last(self) -> None:
        self._ended.set()
        self._at_work.join()
        self._look()


# Returns: The tree of the files of repository ``rig`` as they are now (its own index left as it
#   is), but the state of Gas City there. (It has git hide what may be an agent's all the same, which
#   is in it too where the project does not hide it: the files it puts MCP servers in, by its lines in
#   the rig's .gitignore, and the coding agents' folders, by the exclude file of the rig's git: its
#   worktree-setup.sh.)
def tree_of(rig: Path, unread: list[str] | None = None) -> str:
    index = {**os.environ, "GIT_INDEX_FILE": str(rig / ".git" / "haskap-index")}
    run([*GIT, "-C", str(rig), "read-tree", "HEAD"], env=index, quiet=True)
    which = ["--", ".", *(f":(exclude){f}" for f in _placed().STATE)]
    got = run([*GIT, "-C", str(rig), "add", "-A", "--ignore-errors", *which], env=index, quiet=True, check=False)
    if got.returncode:
        # (One that cannot be read keeps no other out.)
        rest = {f for f in run([*GIT, "-C", str(rig), "ls-files", "-m", "-o", "-z", "--exclude-standard", *which],
                               env=index, quiet=True).stdout.split("\0") if f}
        if not rest or any(os.access(rig / f, os.R_OK) for f in rest):
            raise RuntimeError(f"git could not read the rig's folder: {got.stderr.strip()[-300:]}")
        if unread is not None:
            unread += sorted(rest)
    project = rig.with_name("snapshot")
    hidden = [f for f in _placed().MCP_FILES if (rig / f).is_file() and run(
        [*GIT, "-C", str(project), "check-ignore", "-q", "--no-index", "--", f], check=False, quiet=True).returncode == 1]
    hidden += [f for f in run([*GIT, "-C", str(rig), "ls-files", "-o", "-z", "--exclude-per-directory=.gitignore", "--",
                               *(f":(glob)**/{d}/**" for d in _hidden().FOLDERS)], quiet=True).stdout.split("\0")
               if f and f.split("/", 1)[0] not in _placed().STATE]
    if hidden:
        run([*GIT, "-C", str(rig), "--literal-pathspecs", "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
            env=index, quiet=True, stdin="\0".join(hidden))
    return run([*GIT, "-C", str(rig), "write-tree"], env=index, quiet=True).stdout.strip()


# The files of a city's stores the next city of the project starts with (its rig's beads, the
# city's own: its mail), kept in ``kept``, and the kinds of bead that are a person's: never a
# session, a formula's step or an order's run, which are the old city's own.
STORES = ("rig", "city")
KEPT_KINDS = ("task", "bug", "feature", "chore", "epic", "decision", "message")


# Returns: `gc bd ARGS` for the store ``which`` of the city at ``city`` (rig ``rig``).
def _bd(which: str, rig: str, *args: str) -> list[str]:
    return ["gc", "bd", *(["--rig", rig] if which == "rig" else []), *args]


# Keeps the beads and mail of the city at ``city`` in ``kept``, for the next one: a file with nothing in it is a city that
# has none; of one whose beads could not be had, the file stays as the city was given it.
def keep_beads(city: Path, rig: str, kept: Path) -> None:
    for which in STORES:
        got = run(_bd(which, rig, "export", "--all"), cwd=city, check=False, quiet=True,
                  timeout=180)
        rows = []
        for line in got.stdout.split("\n"):     # (splitlines would end a line at some signs within a text too.)
            try:
                row = json.loads(line)
            except ValueError:
                continue
            except RecursionError:
                row = {"_type": "memory"}
            # (A "memory" is what `bd remember` was told, theirs too.)
            if isinstance(row, dict) and (row.get("_type") == "memory" or (
                    row.get("issue_type") in KEPT_KINDS and not any(
                        str(x).startswith("gc:") for x in row.get("labels") or []))):
                rows.append(line)
        if got.returncode == 0:
            write_text_safe(kept / f"{which}-beads.jsonl", "".join(r + "\n" for r in rows))


# What became of the beads a city was given, in ``kept``: {store: what each bead is called (bead_name) that bd did not take}.
# A store that is not in it is one whose beads are not in the city.
TAKEN = "taken.json"
# How long bd may take over the beads of one store, in seconds.
TAKE_S = 300


# Returns: What the bead or memory ``row`` is called.
def bead_name(row: dict) -> str:
    return f"memory:{row.get('key')}" if row.get("_type") == "memory" else f"bead:{row.get('id')}"


# Gives the city at ``city`` the beads and mail of the project's last one, from ``kept``, and says in TAKEN what came of them.
# bd takes all of a file or nothing, for one bead it does not take: that one is looked for, and the others are taken.
# Returns: (how many it took, how many not).
def bring_beads(city: Path, rig: str, kept: Path) -> tuple[int, int]:
    n, left, taken = 0, 0, {}
    for which in STORES:
        path = kept / f"{which}-beads.jsonl"
        lines = [x for x in path.read_bytes().split(b"\n") if x] if path.is_file() else []
        refused = _taken(city, which, rig, lines, kept) if lines else []
        left += len(lines if refused is None else refused)
        if refused is not None:
            n += len(lines) - len(refused)
            taken[which] = [bead_name(json.loads(x)) for x in refused]
        write_text_safe(kept / TAKEN, json.dumps(taken))
    return n, left


# Returns: Those of ``lines`` that bd does not take in store ``which`` of the city, which has the others; None where it took
#   none, or had not the time.
def _taken(city: Path, which: str, rig: str, lines: list[bytes], kept: Path) -> list[bytes] | None:
    end, part = time.monotonic() + TAKE_S, kept / f"{which}-part.jsonl"

    def took(some: list[bytes]) -> bool | None:
        left = end - time.monotonic()
        part.unlink(missing_ok=True)
        with open(part, "xb") as f:
            f.write(b"\n".join(some) + b"\n")
        code = run(_bd(which, rig, "import", str(part)), cwd=city, check=False, timeout=left).returncode if left > 0 else 124
        return None if code == 124 else code == 0

    try:
        todo, good, refused = [lines], [], []
        while todo:
            some = todo.pop()
            ok = took(some)
            if ok is None:
                return None
            if ok:
                good += some
            elif len(some) == 1:
                refused += some
            else:
                todo += [some[len(some) // 2:], some[:len(some) // 2]]
        # (Once more together: a bead that stands on one of another part is told so only when both are there.)
        if refused and good:
            took(good)
        return refused if good else None
    finally:
        part.unlink(missing_ok=True)


# Gas City's own commands that mean nothing in this sandbox, and what to do instead.
NOT_HERE = {
    ("dashboard",): "its dashboard is in this run's live preview, beside this terminal",
    ("supervisor", "install"): "its supervisor runs in this sandbox only",
    ("supervisor", "uninstall"): "its supervisor runs in this sandbox only",
    ("supervisor", "stop"): "exit ends the city",
    ("stop",): "exit ends the city",
}
HELLO = """This is your city, on your project. For example:
  session attach gastown.mayor   back to the Mayor (Ctrl-b, then d, leaves it)
  session list                   who is at work; session peek NAME, session attach NAME
  sling gastown.mayor "add a health page"
  bd list --rig work             its beads; mail inbox, events --follow, formula list, order list
help lists them all; exit ends the run. What the Refinery merges is put in your working copy."""


# Returns: Why the command ``words`` is not run in this city's terminal ("" when it is).
def not_here(words: list[str]) -> str:
    for named, why in NOT_HERE.items():
        if tuple(words[:len(named)]) == named:
            return why
    return ""


# The beads of rig ``rig`` while a person works in the city at ``city``, for its ``record``: what earlier cities of the
# project closed is not this one's work, and what the person deletes is none of its beads. Where it is not known what was
# closed before, the record says none ("beads" is None).
class Hands:

    def __init__(self, city: Path, rig: str, record: dict) -> None:
        self.city, self.rig, self.record = city, rig, record
        self.now: dict[str, dict] = {}
        self.before: set[str] | None = None
        for _ in range(3):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                got = task_beads(city, rig)
                if got is not None:
                    self.before = {k for k, b in got.items() if b["status"] == "closed"}
                    break
        record["beads"] = [] if self.before is not None else None

    # Looks at them, and says who has which.
    def look(self) -> None:
        beads = task_beads(self.city, self.rig)
        if beads is None:
            return
        say_hands(self.now, beads, self.record["agents"])
        self.now = beads
        if self.before is not None:
            self.record["beads"] = [b for k, b in beads.items() if k not in self.before or b["status"] != "closed"]


# Opens the city at ``city`` in this terminal: the Mayor's own session first, with the person's
# ``task`` if they gave one, then Gas City's commands one after another until they leave; what
# is merged meanwhile is put in the working copy (``merges``).
def open_city(city: Path, work: Path, task: str, a, meter: Path, merges: Merges,
              record: dict) -> None:
    sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
    import command_prompt  # Haskap's prompt for a program of many commands, bound read-only

    say("Waiting for the Mayor")
    hands = Hands(city, a.rig, record)
    text = task.strip() and "The person's task for the city:\n\n" + quoted(task)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        up = ["gc", "session", *(("nudge", MAYOR, "--delivery", "immediate", text) if text else
                                 ("peek", MAYOR))]
        if run(up, cwd=city, check=False, quiet=True, timeout=300).returncode == 0:
            break
        time.sleep(2)
    say("The city is open")
    ended = threading.Event()

    def follow() -> None:
        while not ended.wait(POLL):
            try:
                record_panes(work / "panes.log")
                if a.codex_home:
                    meter_codex(Path(a.codex_home), meter)
                hands.look()
                merges.bring()
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                say(f"looking at the city: {exc}")

    look = threading.Thread(target=follow, daemon=True)
    look.start()
    os.chdir(city)
    # (What it says goes to its log from here: this terminal is the person's.)
    _quiet_log[:] = [True]
    try:
        record["commands"] = command_prompt.prompt(
            "gc", ["gc"], hello=HELLO, first=["session", "attach", MAYOR], refused=not_here)
    finally:
        ended.set()
        look.join(60)
        # (What was done since the last look too.)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            hands.look()
        _quiet_log.clear()


# Writes into the working copy ``ws`` what was changed in the rig's own folder ``rig`` from when the
# city started (its files' tree then: ``before``) to when it stopped (``after``, of teardown): the
# work of an agent, or of the person, that works there rather than in a worktree whose branch the
# Refinery merges, without what Gas City itself put there (``placed``). A file the merged change
# (``record``'s, of the upstream ``repo``) has too keeps the merged one, and is named.
# Returns: The paths changed.
def in_the_rig(rig: Path, before: str, after: str, repo: Path, record: dict, ws: Path, placed) -> list[str]:
    merged = set(record["changed"])
    g = [*GIT, "--git-dir", str(rig / ".git")]
    names = [n for n in run([*g, "diff", "--no-renames", "--name-only", "-z", before, after],
                            quiet=True).stdout.split("\0") if n]
    # (What the rig holds of the merged change itself is no change of its own.)
    run([*g, "fetch", "-q", str(repo), "main"], quiet=True, check=False)
    own = [n for n in names if n not in merged]
    unlike = set(run([*g, "diff", "--no-renames", "--name-only", "-z", after, record["final"]], quiet=True).stdout.split("\0"))
    both = {n for n in names if n in merged and n in unlike}
    both = both and write_back(rig / ".git", before, after, ws, placed, record["base"], only=both, look=True)
    if both:
        record["kept_merged"] = both
        say(f"changed in the rig's folder too, where the merged one was kept: {', '.join(both[:8])}")
    return write_back(rig / ".git", before, after, ws, placed, record["base"], only=set(own)) if own else []


def main() -> int:
    global _log
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--meter", required=True)
    ap.add_argument("--provider", choices=("claude", "codex", "gemini", "opencode", "pi",
                                           "copilot", "kimi"),
                    default="claude")
    ap.add_argument("--model", required=True)
    ap.add_argument("--rig", default="work")
    # The most beads the Mayor may file (0: as many as it finds right), and the polecats that
    # may work at once (0: the pack's own number).
    ap.add_argument("--max-beads", type=int, default=2)
    ap.add_argument("--polecats", type=int, default=2)
    # The whole crew: the Deacon, Boot, the dogs and every order (city_settings).
    ap.add_argument("--full", action="store_true")
    # A variable of its rig's formulas, NAME=VALUE.
    ap.add_argument("--var", action="append", default=[])
    # The project's own pack, as Haskap copied it (adapters/gascity_adapter/own_pack.py).
    ap.add_argument("--pack", default="")
    # Every session in a tmux pane (with_provider).
    ap.add_argument("--panes", action="store_true")
    # Opens the city in this terminal in place of running one task (open_city).
    ap.add_argument("--open", action="store_true")
    # The folder Haskap keeps for this project: its beads and mail, between its cities.
    ap.add_argument("--kept", default="")
    ap.add_argument("--tests", default="")
    ap.add_argument("--codex-home", default="")
    # A Codex session's folder Gas City makes a worktree of the rig (premade_worktrees).
    ap.add_argument("--worktree", action="append", default=[])
    # A path (relative to each of those folders) Haskap covers there: not checked out.
    ap.add_argument("--covered", action="append", default=[])
    # The rig's own folder has those covers too: an agent of the pack opens in it (snapshot).
    ap.add_argument("--rig-covered", action="store_true")
    # Another coding agent an agent of the pack runs as, PROVIDER=MODEL, in a jail of its own
    # (provider_table), which agent of the pack that is, NAME=AGENT, and the folder and the shell
    # Gas City's commands are run for them by (haskap_gc_relay.py).
    ap.add_argument("--apart", action="append", default=[])
    ap.add_argument("--pack-agent", action="append", default=[])
    ap.add_argument("--relay", default="")
    ap.add_argument("--relay-shell", default="")
    # The jail's writable places under --work, each brought back from a machine on its own.
    ap.add_argument("--place", action="append", default=[])
    # Haskap's copy of the working copy's files its jail covers in it (snapshot's ``files``).
    ap.add_argument("--rig-files", default="")
    ap.add_argument("--per-bead", type=int, default=25)
    ap.add_argument("--min-bound", type=int, default=90)
    ap.add_argument("--timeout", type=int, default=3600)
    a = ap.parse_args()
    work, ws, out, meter = Path(a.work), Path(a.workspace), Path(a.out), Path(a.meter)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    _log = (work / "gascity.log").open("a", encoding="utf-8")
    city, rig = work / "city", work / "rig"
    record: dict = {"roles": [], "beads": [], "merged": [], "changed": [], "requests": 0,
                    "usage": {}, "why": "", "ok": False, "left_over": [], "unread": [],
                    "agents": dict(x.split("=", 1) for x in a.pack_agent)}
    signal.signal(signal.SIGTERM, _stopped)
    sup, rig_tree, rig_after, placed, unseen = None, "", "", None, None
    closed: list[str] = []
    try:
        task = Path(a.task).read_text(encoding="utf-8") if a.task else ""
        for k, v in (*IDENTITY, ("init.defaultBranch", "main")):
            run(["git", "config", "--global", k, v], quiet=True)
        for k, v in (*IDENTITY, ("metrics.disabled", "true"), ("versioncheck.disabled", "true")):
            run(["dolt", "config", "--global", "--add", k, v], quiet=True)
        bare = work / "upstream.git"
        record["base"] = snapshot(ws, work / "snapshot", bare, rig, a.rig_files,
                                  a.covered if a.rig_covered else None, record["left_over"], record["unread"])
        say("Starting the city")
        sup = city_start(city, rig, a, work)
        rig_tree, placed = tree_of(rig), _placed().Placed(work, a.covered or ())
        unseen = Unseen(_hidden().Hidden(city / ".gc" / "worktrees" / a.rig, rig, placed, a.covered, out))
        if a.open and a.kept:
            n, left = bring_beads(city, a.rig, Path(a.kept))
            say(f"{n} beads and messages of your last city are here" if n else "A new city")
            if left:
                say(f"{left} of your last city could not be read here: they stay kept beside this one")
        if a.open:
            merges = Merges(bare, record["base"], ws, placed)
            open_city(city, work, task, a, meter, merges, record)
        else:
            record["task_bead"] = give_task(city, task, a)
            say("The Mayor has the task")
            record.update(roles=["mayor", "witness", "refinery", "polecat"], bound=a.min_bound)
            until_done(city, work, sup, a, meter, record)
        # The sessions' last requests are metered as they stop.
        time.sleep(3)
    except KeyboardInterrupt:
        record["why"] = "stopped"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        record["why"] = str(exc)[:1000]
    finally:
        if a.kept and sup is not None and sup.poll() is None:
            keep_beads(city, a.rig, Path(a.kept))
        rig_after = teardown(city, sup, a.place, rig if a.open and rig_tree else None, unseen.last if unseen else lambda: None, closed)
    if a.codex_home:
        meter_codex(Path(a.codex_home), meter)
    used, usage, sessions = metered(meter)
    record.update(requests=used, usage=usage, sessions=sessions)
    # The merged work is on main of the rig's upstream, where the Refinery pushes it.
    repo = work / "upstream.git"
    try:
        if record.get("base") and repo.is_dir():
            final = run([*GIT, "--git-dir", str(repo), "rev-parse", "main"],
                        quiet=True).stdout.strip()
            record["final"] = final
            record["merged"] = [ln for ln in run(
                [*GIT, "--git-dir", str(repo), "log", "--format=%h %s",
                 f"{record['base']}..{final}"], quiet=True).stdout.splitlines() if ln]
            placed = placed or _placed().Placed(work, a.covered or ())
            record["changed"] = write_back(repo, record["base"], final, ws, placed, record["base"])
            if rig_after:
                record["changed"] += in_the_rig(rig, rig_tree, rig_after, repo, record, ws, placed)
            elif a.open and rig_tree:
                record["why"] = record["why"] or "what was changed in the rig's folder could not be read"
            record.update(repositories=placed.repositories)
            placed.failed.update((path, ("what is in the rig's folder cannot be read", None)) for path in closed)
            if placed.failed:
                record["failed"] = {path: why for path, (why, _) in sorted(placed.failed.items())}
                n = len(placed.failed)
                record["why"] = record["why"] or f"{n} of its {'file' if n == 1 else 'files'} could not be put in your project"
            if unseen:
                record["hidden"] = unseen.of.ended(ws)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        record["why"] = record["why"] or f"its merged change could not be read: {exc}"[:1000]
    if a.open:
        # (What the person did there is theirs to judge: it ended well when they left it.)
        record["ok"] = not record["why"] or record["why"] == "stopped"
        (out / "collaborate.json").write_text(json.dumps(record, indent=2) + "\n",
                                              encoding="utf-8")
        return 0 if record["ok"] else 1
    done = bool(record["beads"]) and all(b["status"] == "closed" for b in record["beads"])
    if not record["why"] and not done:
        record["why"] = "not every bead was done"
    if not record["why"] and not record["changed"]:
        record["why"] = "every bead was closed, but no change was merged"
    record["ok"] = not record["why"]
    (out / "collaborate.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    say(f"collaborate: ok={record['ok']} why={record['why']!r} requests={record['requests']}")
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
