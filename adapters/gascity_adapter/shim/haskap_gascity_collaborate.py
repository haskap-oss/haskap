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
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

POLL = 5.0
# git run on the snapshot: no hooks, no signing, the same identity everywhere.
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
       "-c", "init.defaultBranch=main")
IDENTITY = (("user.name", "Haskap Gas City"), ("user.email", "gascity@haskap.invalid"))
MAYOR = "gastown.mayor"
# The pack's agents that would start more agent sessions than the run needs: the Deacon
# (its patrol), Boot (the Deacon's watchdog) and the dog pools (Dolt and recovery chores).
SUSPENDED = ("gastown.deacon", "gastown.boot", "gastown.dog", "bd.dog")
# Orders that start agent work (formula orders for the dogs) or reach outside the city (Dolt
# remotes and backups): skipped by Gas City's documented [orders] skip.
SKIPPED_ORDERS = ("digest-generate", "mol-dog-stale-db", "mol-dog-backup",
                  "dolt-remotes-patrol", "mol-dog-doctor", "mol-dog-compactor",
                  "mol-dog-phantom-db", "jsonl-export")
# Each role's wall-clock limits, past the longest pause.
IDLE = "4h"
RIG_ROLES = ("witness", "refinery", "polecat")

# The names Gas City gives the polecats of its pool, in the order it takes them (runner.py
# POLECATS): the first is the graph's first polecat.
POLECATS = ("furiosa", "nux", "slit", "rictus", "capable")

_log = None


# Writes ``text`` to the program's log (gascity.log in its work folder) and to stderr.
def say(text: str) -> None:
    line = time.strftime("%H:%M:%S ") + text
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


# Makes ``bare`` (a bare repository) hold the working copy ``ws`` as it is, as one commit, and
# ``rig`` a clone of it; with ``files`` (Haskap's copy of the working copy's files that its jail
# covers in ``ws`` too, Codex's .codex: what the commit holds of them, read on Haskap's side),
# those files as the copy holds them. Returns: That commit's id.
def snapshot(ws: Path, base: Path, bare: Path, rig: Path, files: str = "") -> str:
    shutil.copytree(ws, base, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    if files and Path(files).is_dir():
        shutil.copytree(files, base, dirs_exist_ok=True)
    run([*GIT, "init", "-q", "-b", "main", str(base)])
    run([*GIT, "-C", str(base), "add", "-A"])
    run([*GIT, "-C", str(base), "commit", "-q", "--allow-empty", "-m",
         "The working copy, as Haskap gave it"])
    run([*GIT, "clone", "-q", "--bare", str(base), str(bare)])
    run([*GIT, "clone", "-q", f"file://{bare}", str(rig)])
    return run([*GIT, "--git-dir", str(bare), "rev-parse", "main"]).stdout.strip()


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


# Returns: The settings this program adds to the city's city.toml (Gas City's documented
#   keys: docs/reference/config.md): the pack's extra agents suspended, the orders that would
#   start more agent work or reach outside skipped, the Mayor's idle limit past a pause, and
#   the provider's model the run's ``model`` (for Codex, its standalone provider:
#   CODEX_PROVIDER).
def city_settings(provider: str, model: str) -> str:
    out = ["", "# Added by Haskap (adapters/gascity_adapter/shim/haskap_gascity_collaborate.py)",
           "[orders]", f"skip = [{', '.join(toml_str(o) for o in SKIPPED_ORDERS)}]", ""]
    for name in SUSPENDED:
        out += ["[[patches.agent]]", f"name = {toml_str(name)}", "suspended = true", ""]
    out += ["[[patches.agent]]", f"name = {toml_str(MAYOR)}", f"idle_timeout = {toml_str(IDLE)}",
            ""]
    if provider == "codex":
        # Its approvals off, as in `codex exec` (Haskap's jail is its sandbox), on the run's
        # model.
        out += [f"[providers.{CODEX_PROVIDER}]", 'base = ""', 'display_name = "Codex CLI"',
                'command = "codex"',
                f'args = ["--ask-for-approval", "never", "--model", {toml_str(model)}]',
                'prompt_mode = "arg"', 'ready_prompt_prefix = "\u203a "', "ready_delay_ms = 3000",
                'process_names = ["codex", "codex-raw"]', "supports_hooks = false",
                'instructions_file = "AGENTS.md"']
    elif provider == "copilot":
        # Its approvals Haskap's check (--yolo, as Gas City's built-in copilot); its model the
        # run's (its wrapper's own).
        out += [f"[providers.{COPILOT_PROVIDER}]", 'base = ""', 'display_name = "GitHub Copilot"',
                'command = "copilot"', 'args = ["--yolo"]', 'prompt_mode = "none"',
                'ready_prompt_prefix = "\u276f "', "ready_delay_ms = 5000",
                'process_names = ["copilot"]', "supports_hooks = true",
                'instructions_file = "AGENTS.md"', 'resume_flag = "--resume"',
                'resume_style = "flag"']
    elif provider == "claude":
        out += [f"[providers.{provider}.option_defaults]", f"model = {toml_str(model)}"]
    # (Gemini CLI's model is its adapter's own, the run's: its wrapper drops any other.)
    out.append("")
    return "\n".join(out)


# Returns: ``toml`` (a city.toml `gc init` wrote) with its workspace's provider ``provider``
#   for Codex and Copilot CLI their standalone providers (STANDALONE).
# Errors: RuntimeError when it names no such provider.
def with_provider(toml: str, provider: str) -> str:
    if provider in ACP_OFF:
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
        run([*GIT, "-C", str(wt), "read-tree", branch])
        tracked = run([*GIT, "-C", str(wt), "ls-files", "-z"], quiet=True).stdout.split("\0")
        skip = [f for f in tracked if f and any(f == c or f.startswith(c.rstrip("/") + "/")
                                               for c in covered)]
        if skip:
            run([*GIT, "-C", str(wt), "update-index", "--skip-worktree", "-z", "--stdin"],
                stdin="\0".join(skip) + "\0")
        run([*GIT, "-C", str(wt), "checkout-index", "-a", "-f"])


# Returns: The settings added for the rig ``rig`` once it is registered: its agents' limits
#   past a pause, its polecat pool held to ``max_beads``, and its Refinery's formula
#   variables (main as the target; the test command ``tests`` when given).
def rig_settings(rig: str, max_beads: int, tests: str) -> str:
    out = ["", "# Added by Haskap for the rig", "[[patches.rigs]]", f"name = {toml_str(rig)}", "",
           "[patches.rigs.formula_vars]", 'target_branch = "main"',
           f"run_tests = {toml_str('true' if tests else 'false')}",
           f"test_command = {toml_str(tests)}", ""]
    # (Each [[rigs.patches]] is the last [[rigs]] table's: the rig `gc rig add` wrote.)
    for name in RIG_ROLES:
        out += ["[[rigs.patches]]", f"agent = {toml_str(name)}",
                f"idle_timeout = {toml_str(IDLE)}"]
        if name == "polecat":
            out += [f"max_active_sessions = {int(max_beads)}"]
        out.append("")
    return "\n".join(out)


# Returns: The Mayor's instructions for ``task`` (its bead ``bead``): file it as at most
#   ``max_beads`` beads of rig ``rig`` and sling each to the rig's polecat pool (whose
#   Refinery merges each), without doing the work itself.
def mayor_brief(task: str, max_beads: int, rig: str, bead: str) -> str:
    return (f"A person asks Gas City for this change to the rig `{rig}` (your task bead "
            f"{bead or 'is this one'}). Split it into at most {max_beads} beads yourself: "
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
#   molecules, wisps, sessions, mail).
def task_beads(city: Path, rig: str) -> dict[str, dict]:
    p = run(["gc", "bd", "list", "--rig", rig, "--all", "--json", "--limit", "200"], cwd=city,
            check=False, quiet=True, timeout=120)
    try:
        got = json.loads(p.stdout or "[]")
    except ValueError:
        return {}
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
def say_hands(before: dict[str, dict], now: dict[str, dict]) -> None:
    for key, bead in now.items():
        who = bead["assignee"]
        if bead["status"] == "closed" or who == (before.get(key) or {}).get("assignee", ""):
            continue
        name = who.rsplit("/", 1)[-1].rsplit(".", 1)[-1]
        if name == "refinery":
            say(f"The Refinery has: {bead['title'][:120]}")
        elif name in POLECATS:
            say(f"Polecat {POLECATS.index(name) + 1} works on: {bead['title'][:120]}")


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


# Writes the change from ``base`` to ``final`` of repository ``git_dir`` into the working
# copy ``ws``, file by file (added and changed files written with their mode, deleted ones
# removed); nothing of the repository's configuration is involved.
# Returns: The paths changed.
def write_back(git_dir: Path, base: str, final: str, ws: Path) -> list[str]:
    g = [*GIT, "--git-dir", str(git_dir)]
    rows = run([*g, "diff", "--no-renames", "--name-status", "-z", base, final],
               quiet=True).stdout.split("\0")
    changed = []
    for status, path in zip(rows[::2], rows[1::2]):
        if not path or ".." in Path(path).parts or path.startswith("/"):
            continue
        target = ws / path
        if status == "D":
            if target.is_file() or target.is_symlink():
                target.unlink()
        else:
            mode = run([*g, "ls-tree", final, "--", path], quiet=True).stdout.split(" ", 1)[0]
            data = subprocess.run([*g, "cat-file", "blob", f"{final}:{path}"],
                                  capture_output=True, check=True).stdout
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            if mode == "120000":
                os.symlink(data.decode(), target)
            else:
                target.write_bytes(data)
                target.chmod(0o755 if mode == "100755" else 0o644)
        changed.append(path)
    return changed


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


# Makes the city at ``city`` for ``a`` (the run's arguments) and starts it: `gc init` with the
# Gastown template, Haskap's settings, the rig, the supervisor and the registration.
# Returns: The supervisor's process.
# Errors: RuntimeError when a step fails or the test command is refused.
def city_start(city: Path, rig: Path, a, work: Path) -> subprocess.Popen:
    acp_home(a.provider)
    run(["gc", "init", "--template", "gastown", "--default-provider", a.provider,
         "--no-start", "--skip-provider-readiness", str(city)], cwd=work, timeout=300)
    toml = city / "city.toml"
    write_text_safe(toml, with_provider(toml.read_text(encoding="utf-8"), a.provider)
                    + city_settings(a.provider, a.model))
    tests = Path(a.tests).read_text(encoding="utf-8").strip() if a.tests else ""
    if tests:
        sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
        import risk_client  # Haskap's in-jail check, bound read-only

        allowed, why = risk_client.ask(tests, str(rig))
        if not allowed:
            raise RuntimeError(f"Haskap refused the test command: {why}")
    run(["gc", "rig", "add", str(rig), "--name", a.rig], cwd=city, timeout=300)
    premade_worktrees(rig, list(getattr(a, "worktree", None) or ()),
                      list(getattr(a, "covered", None) or ()))
    write_text_safe(toml, toml.read_text(encoding="utf-8")
                    + rig_settings(a.rig, a.max_beads, tests))
    run(["gc", "config", "show"], cwd=city, check=False, timeout=120, quiet=True)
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
def teardown(city: Path, sup, places=()) -> None:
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
    keep_home()
    # (The city folder is a place of its own, bound over it with its .claude folder, which holds
    # Haskap's sealed settings.)
    relative_links(city.parent, (city, city / ".claude", *places))


def main() -> int:
    global _log
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--meter", required=True)
    ap.add_argument("--provider", choices=("claude", "codex", "gemini", "opencode", "pi",
                                           "copilot", "kimi"),
                    default="claude")
    ap.add_argument("--model", required=True)
    ap.add_argument("--rig", default="work")
    ap.add_argument("--max-beads", type=int, default=2)
    ap.add_argument("--tests", default="")
    ap.add_argument("--codex-home", default="")
    # A Codex session's folder Gas City makes a worktree of the rig (premade_worktrees).
    ap.add_argument("--worktree", action="append", default=[])
    # A path (relative to each of those folders) Haskap covers there: not checked out.
    ap.add_argument("--covered", action="append", default=[])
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
                    "usage": {}, "why": "", "ok": False}
    signal.signal(signal.SIGTERM, _stopped)
    sup = None
    try:
        task = Path(a.task).read_text(encoding="utf-8")
        for k, v in (*IDENTITY, ("init.defaultBranch", "main")):
            run(["git", "config", "--global", k, v], quiet=True)
        for k, v in (*IDENTITY, ("metrics.disabled", "true"), ("versioncheck.disabled", "true")):
            run(["dolt", "config", "--global", "--add", k, v], quiet=True)
        bare = work / "upstream.git"
        record["base"] = snapshot(ws, work / "snapshot", bare, rig, a.rig_files)
        sup = city_start(city, rig, a, work)
        record["task_bead"] = give_task(city, task, a)
        say("The Mayor has the task")
        record.update(roles=["mayor", "witness", "refinery", "polecat"], bound=a.min_bound)
        seen: dict[str, dict] = {}
        clock = Clock(a.timeout)
        idle = 0
        while True:
            record_panes(work / "panes.log")
            if a.codex_home:
                meter_codex(Path(a.codex_home), meter)
            # The beads are the Mayor's: every task bead of the rig it has filed so far.
            beads = task_beads(city, a.rig)
            say_hands(seen, beads)
            seen.update(beads)
            bound = max(a.min_bound, a.per_bead * max(1, len(seen)))
            record["bound"] = bound
            used, usage, sessions = metered(meter)
            record.update(beads=list(seen.values()), requests=used, usage=usage,
                          sessions=sessions)
            if len(seen) > a.max_beads:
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
        # The sessions' last requests are metered as they stop.
        time.sleep(3)
    except KeyboardInterrupt:
        record["why"] = "stopped"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        record["why"] = str(exc)[:1000]
    finally:
        teardown(city, sup, a.place)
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
            record["changed"] = write_back(repo, record["base"], final, ws)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        record["why"] = record["why"] or f"its merged change could not be read: {exc}"[:1000]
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
