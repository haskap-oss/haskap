# adapters/gastown_adapter/shim/haskap_gastown_collaborate.py
# Purpose: "Builders collaborate" with Gas Town, inside the entry's jail, through Gas Town's own
#   documented commands only (gt install, gt rig add, gt polecat pool-init, gt daemon start,
#   gt rig boot, gt mayor start, gt nudge, gt mq list, gt down):
#   1. the working copy, as it is, becomes the one commit of a bare repository in the run's
#      scratch: the rig's upstream (the person's repository and its own git configuration
#      and hooks are never used);
#   2. a town is made (`gt install --git`, which starts its Dolt server on loopback) and the
#      snapshot added as a rig; Gas Town's own files are kept out of the rig's commits by
#      its standard ignore patterns in the rig repository's info/exclude;
#   3. the town's settings put its wall-clock thresholds
#      past the longest pause and turn its extra patrols (the Deacon, Boot) off; the rig's
#      merge queue merges directly (the run's test command, checked by Haskap first, as its
#      verifier when one is given, run through Haskap's tool shell: confined, without the
#      run's grant); a pool of polecats is made and every role's folder is
#      trusted by Claude Code first (trust); then Gas Town's daemon, the rig's Witness and
#      Refinery (`gt rig boot`) and the Mayor are started, each a controlled Claude Code
#      session in a tmux pane, and the task is given to the Mayor with `gt nudge mayor`: the
#      Mayor files the beads (at most --max-beads) and slings them to the rig; a polecat
#      takes each in its own worktree and finishes with `gt done` (a merge request), and the
#      Refinery merges each from its queue into the rig's main. This program never files
#      or splits the beads itself.
#   4. it takes each new session past Claude Code's first-run screens, if it shows them
#      (first_run), and waits until every task bead is closed and no merge request is open,
#      the Mayor files more beads than allowed, an agent is answered by another model than
#      the run's (ANTHROPIC_MODEL; every session's model is also pinned by the wrapper), the
#      run's request bound (summed from each session's meter,
#      shim/haskap_gastown_meter.py) is passed, or its time runs out (time while the run is
#      paused, its whole jail stopped, is not counted: Clock);
#   5. everything of Gas Town's is stopped (`gt down --all --polecats`, the Dolt server,
#      every tmux server), and the merged change (the snapshot to the main of the rig's
#      upstream, where the Refinery pushes merged work) is written into the working copy, file
#      by file; the record goes to collaborate.json.
#   Every file it writes into the town is written through a temporary file and a rename,
#   never through a link (write_json).
#   Exits 0 only when every bead was closed and a change was merged.
# Used by: adapters/gastown_adapter/runner.py (the program it starts in the jail).
#   Standard library only, run with the system python and -I.

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

RIG = "work"
# Gas Town's own ignore patterns (internal/rig/overlay.go, gasTownLocalExcludePatterns): the
# files it writes into each worktree. Gas Town v1.2.1 writes them to the worktree's private
# info/exclude, which git does not read, so `gt done` would find them uncommitted; the
# rig repository's own info/exclude, which every worktree reads, holds them here.
GT_IGNORED = (".runtime/", ".claude/", ".opencode/", ".logs/", "__pycache__/", "state.json",
              "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md", ".beads/")
POLL = 5.0
# git run on the snapshot: no hooks, no signing, the same identity everywhere.
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
       "-c", "init.defaultBranch=main")

_log = None


# Writes ``text`` to the program's log (gastown.log in its work folder) and to stderr.
def say(text: str) -> None:
    line = time.strftime("%H:%M:%S ") + text
    print(line, file=sys.stderr, flush=True)
    if _log is not None:
        _log.write(line + "\n")
        _log.flush()


# Returns: The completed process of ``argv`` (its output captured and logged).
# Errors: RuntimeError when ``check`` and it fails, naming its last lines.
def run(argv, *, cwd=None, check=True, timeout=600, quiet=False) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        if check:
            raise RuntimeError(f"{argv[0]} {' '.join(argv[1:3])} did not finish in {timeout}s")
        return subprocess.CompletedProcess(argv, 124, "", "timed out")
    if not quiet:
        say(f"$ {' '.join(str(a) for a in argv)[:300]} -> {p.returncode}")
        tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
        for t in tail:
            say("    " + t[:300])
    if check and p.returncode != 0:
        last = (p.stderr or p.stdout).strip().splitlines()[-3:]
        raise RuntimeError(f"`{' '.join(str(a) for a in argv[:3])}` failed: " + " | ".join(last))
    return p


# Makes ``bare`` (a bare repository) hold the working copy ``ws`` as it is, as one commit.
# Returns: That commit's id.
def snapshot(ws: Path, base: Path, bare: Path) -> str:
    shutil.copytree(ws, base, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    run([*GIT, "init", "-q", "-b", "main", str(base)])
    run([*GIT, "-C", str(base), "add", "-A"])
    run([*GIT, "-C", str(base), "commit", "-q", "--allow-empty", "-m",
         "The working copy, as Haskap gave it"])
    run([*GIT, "clone", "-q", "--bare", str(base), str(bare)])
    return run([*GIT, "--git-dir", str(bare), "rev-parse", "main"]).stdout.strip()


# Returns: Haskap's count of every session's requests, from its meter at ``meter`` (its socket:
#   harness.entries.meter_service, which only the sessions' hook adds to): (requests, usage,
#   sessions); (0, {}, []) while it cannot be read.
def metered(meter: Path) -> tuple[int, dict, list]:
    import socket

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(20)
            s.connect(str(meter))
            s.sendall(b'{"op": "total"}\n')
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data or b"{}")
    except (OSError, ValueError):
        return 0, {}, []
    return int(got.get("requests") or 0), dict(got.get("usage") or {}), list(
        got.get("sessions") or [])


# Returns: Each bead's {"id", "title", "status", "assignee"}, as beads reports it now.
def beads_now(town: Path, ids: list[str], titles: dict) -> list[dict]:
    out = []
    for i in ids:
        p = run(["bd", "show", i, "--json"], cwd=town, check=False, quiet=True, timeout=60)
        try:
            got = json.loads(p.stdout)
            got = got[0] if isinstance(got, list) else got
        except (ValueError, IndexError):
            got = {}
        out.append({"id": i, "title": titles.get(i, ""), "status": got.get("status", "unknown"),
                    "assignee": got.get("assignee", "")})
    return out


# Claude Code's first-run screens, by what each shows, and the keys that take the session on.
# Gas Town v1.2.1 presses Enter on the workspace-trust screen when it starts a session, but
# only if that screen is already up, and on Claude Code 2.1.296 Enter there means "No, exit".
# These screens show where Claude Code has only ever run headless (the Claude plan's
# sign-in, which Haskap does not write to). Their defaults are taken, except on the trust
# screen, where "Yes" is chosen only for a folder of the town's own (a polecat's worktree):
# with no setting sources, trusting it loads nothing of the folder's. Nothing else in a pane
# is ever answered.
FIRST_RUN = (("Choose the text style", ("Enter",)), ("Press Enter to continue", ("Enter",)),
             ("terminal setup", ("Enter",)), ("Yes, I trust this folder", ("Down", "Enter")))
# The most first-run screens one session is taken past.
FIRST_RUN_MAX = 6
_answered: dict[str, int] = {}


# Returns: The tmux servers' sockets of this jail.
def _sockets() -> list[Path]:
    d = Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"
    return sorted(d.glob("*")) if d.is_dir() else []


# Returns: Whether the trust screen in ``pane`` asks about the town's folder or a folder in
#   it: the path shown between "Accessing workspace:" and "Quick safety check", wrapped
#   across the pane's lines.
def _in_town(pane: str) -> bool:
    lines = [ln.strip() for ln in pane.splitlines()]
    at = next((i for i, ln in enumerate(lines) if ln.startswith("Accessing workspace:")), None)
    if at is None or not _town:
        return False
    parts = [lines[at][len("Accessing workspace:"):].strip()]
    for ln in lines[at + 1:]:
        if ln.startswith("Quick safety check") or len(parts) > 12:
            break
        parts.append(ln)
    shown = "".join(parts)
    return shown == _town or shown.startswith(_town + "/")


_town = ""


# Takes each agent's session past Claude Code's first-run screens (FIRST_RUN), as a person
# starting it for the first time would, so its task (given as its first prompt) starts.
# Returns: The screens answered this time, as (session, screen) pairs.
def first_run() -> list[tuple[str, str]]:
    done = []
    for sock in _sockets():
        ls = run(["tmux", "-S", str(sock), "list-sessions", "-F", "#{session_name}"],
                 check=False, quiet=True, timeout=15)
        for name in ls.stdout.split():
            if _answered.get(name, 0) >= FIRST_RUN_MAX:
                continue
            pane = run(["tmux", "-S", str(sock), "capture-pane", "-p", "-t", name],
                       check=False, quiet=True, timeout=15).stdout
            for shown, keys in FIRST_RUN:
                if shown not in pane:
                    continue
                if shown.startswith("Yes, I trust") and not _in_town(pane):
                    break
                for key in keys:
                    run(["tmux", "-S", str(sock), "send-keys", "-t", name, key],
                        check=False, quiet=True, timeout=15)
                    time.sleep(0.3)
                _answered[name] = _answered.get(name, 0) + 1
                done.append((name, shown))
                say(f"{name}: past Claude Code's first-run screen {shown!r}")
                break
    return done


# Has Claude Code trust ``folder`` (a polecat's worktree, in the town), as a person would
# the first time they start it there, before Gas Town starts an agent in it: one interactive
# session of the controlled `claude` (Haskap's wrapper) there, taken past its first-run
# screens (first_run, which chooses "Yes" on the trust screen only for the town's folders),
# then ended with /exit before any prompt, so it makes no model request. Claude Code keeps
# the trust in its own state. A git worktree is a project of its own to Claude Code (the
# town's trust does not reach it), so each polecat's worktree is trusted, and without it
# its session would stop at that screen, where Gas Town's own Enter means "No, exit".
# Returns: Whether the session reached its prompt.
def trust(folder: Path, timeout: float = 120.0) -> bool:
    sock = f"haskap-trust-{os.getpid()}"
    tm = ["tmux", "-L", sock]
    run([*tm, "new-session", "-d", "-s", "trust", "-x", "160", "-y", "50", "-c", str(folder),
         "claude"], check=False, timeout=30)
    ready = False
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            time.sleep(1.0)
            if first_run():
                continue
            pane = run([*tm, "capture-pane", "-p", "-t", "trust"], check=False, quiet=True,
                       timeout=15)
            if pane.returncode != 0:
                break
            lines = [ln.strip() for ln in pane.stdout.splitlines() if ln.strip()]
            if any(ln.startswith("\u276f") for ln in lines) and not any(
                    shown in pane.stdout for shown, _ in FIRST_RUN):
                ready = True
                break
        if ready:
            # (Claude Code records the trust as the session settles.)
            time.sleep(3)
            run([*tm, "send-keys", "-t", "trust", "/exit", "Enter"], check=False, quiet=True)
            time.sleep(3)
        else:
            pane = run([*tm, "capture-pane", "-p", "-t", "trust"], check=False, quiet=True)
            for ln in [x for x in pane.stdout.splitlines() if x.strip()][-15:]:
                say("    | " + ln[:200])
    finally:
        run([*tm, "kill-server"], check=False, quiet=True, timeout=30)
    _answered.pop("trust", None)
    say(f"Claude Code {'trusts' if ready else 'did not reach its prompt in'} {folder}")
    return ready


_panes: dict[str, str] = {}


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


# Runs ``argv`` (Gas Town's sling, which waits for each session it starts) while taking its
# sessions past Claude Code's first-run screens and recording their panes.
# Errors: RuntimeError when it fails or takes longer than ``timeout``, with its first lines.
def run_watching(argv, *, cwd: Path, work: Path, timeout: float) -> None:
    out = work / "sling.log"
    with out.open("w", encoding="utf-8") as f:
        proc = subprocess.Popen(list(argv), cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + timeout
        while proc.poll() is None and time.monotonic() < deadline:
            first_run()
            record_panes(work / "panes.log")
            time.sleep(1.0)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    text = out.read_text(encoding="utf-8", errors="replace")
    say(f"$ {' '.join(argv)[:300]} -> {proc.returncode}")
    for ln in text.strip().splitlines()[:20]:
        say("    " + ln[:300])
    if proc.returncode != 0:
        first = [ln for ln in text.splitlines() if ln.strip()][:3]
        raise RuntimeError(f"`{' '.join(argv[:3])}` failed: " + " | ".join(first))


# Stops everything of Gas Town's this program started: its agents and services (gt down),
# its Dolt server, and every tmux server under this jail's tmux folder.
def teardown(town: Path) -> None:
    if (town / "mayor").is_dir():
        # (Its --nuke would ask for an acknowledgement; this jail's tmux servers are killed
        # below.)
        run(["gt", "down", "--all", "--polecats"], cwd=town, check=False, timeout=120)
        run(["gt", "dolt", "stop"], cwd=town, check=False, timeout=60)
    for sock in _sockets():
        run(["tmux", "-S", str(sock), "kill-server"], check=False, timeout=30, quiet=True)


# Returns: How many `gt done` are still running in this jail (its pid namespace is the run's
#   own): a polecat closes its bead before it has pushed its work.
def finishing() -> int:
    n = 0
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            argv = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) > 1 and argv[0].rsplit(b"/", 1)[-1] == b"gt" and argv[1] == b"done":
            n += 1
    return n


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


# Turns a stop (SIGTERM) into KeyboardInterrupt, so the town is still torn down.
def _stopped(*_) -> None:
    raise KeyboardInterrupt


# Makes a pool of ``n`` idle polecats (Gas Town's documented pool), each worktree trusted by
# Claude Code before a session starts there; records their worktrees in ``record``.
# Errors: RuntimeError when Gas Town makes fewer, or Claude Code does not start in one.
def pool(town: Path, n: int, record: dict) -> None:
    run(["gt", "polecat", "pool-init", RIG, "--size", str(n)], cwd=town, timeout=300)
    trees = sorted(p for p in (town / RIG / "polecats").glob(f"*/{RIG}") if p.is_dir())
    record["worktrees"] = [str(t.relative_to(town)) for t in trees]
    if len(trees) < n:
        raise RuntimeError(f"Gas Town made {len(trees)} polecats for {n} beads")
    for tree in trees:
        if not trust(tree):
            raise RuntimeError(f"Claude Code did not start in {tree} (see gastown.log)")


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


# Writes ``data`` as JSON to ``path``, through a temporary file of its own and a rename, never
# through a link (a link there is refused, not followed).
# Errors: RuntimeError for a link.
def write_json(path: Path, data: dict) -> None:
    if path.is_symlink() or os.path.realpath(path) != os.path.abspath(path):
        raise RuntimeError(f"refused to write {path}: it is, or is reached through, a link")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.haskap-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# Returns: The JSON object at ``path``, or {}.
def read_json(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Gas Town's thresholds that judge a session by wall-clock time, set past the longest an
# entry may stay paused (harness.entries.run.PAUSE_MAX_S, an hour), so a paused and resumed
# town does not take its own sessions for stalled or dead; and its bd timeouts, so a bd
# command in flight when the jail is stopped is not killed when it goes on.
OPERATIONAL = {
    "polecat": {"heartbeat_stale_threshold": "2h"},
    "witness": {"startup_stall_threshold": "2h", "startup_activity_grace": "2h",
                "done_intent_stuck_timeout": "2h", "heartbeat_startup_grace": "2h"},
    "session": {"hung_session_threshold": "2h", "gupp_violation_timeout": "2h",
                "bd_command_timeout": "2h"},
    "daemon": {"polecat_idle_session_timeout": "2h", "stale_working_timeout": "4h"},
    "deacon": {"heartbeat_stale_threshold": "2h", "heartbeat_very_stale_threshold": "4h"},
}
# The daemon's patrols that would start more agent sessions than the run needs (the Deacon
# and Boot, which triage the Deacon) or reach outside the town, off by Gas Town's documented
# town setting. The Witness and Refinery patrols stay on: the daemon restarts them as Gas
# Town does.
DISABLED_PATROLS = ("deacon", "handler", "main_branch_test", "dolt_remotes", "dolt_backup",
                    "jsonl_git_backup", "scheduled_maintenance", "doctor_dog",
                    "compactor_dog", "checkpoint_dog", "wisp_reaper")


# Returns: The Mayor's instructions for ``task``: file it as at most ``max_beads`` beads of
#   rig RIG and sling each to the rig (whose Witness and Refinery merge the work through the
#   merge queue), without doing the work itself.
def mayor_brief(task: str, max_beads: int, town: Path) -> str:
    # The rig's beads by the rig's folder, named whole: a relative --repo is taken from the
    # Mayor's own folder, where it would file town-level (hq-) beads instead.
    return (f"A person asks Gas Town for this change to the rig `{RIG}` (its code is in "
            f"`{town / RIG}`). Split it into at most {max_beads} beads yourself: file each "
            f"with `bd create --repo {town / RIG} --silent \"<title>\" -d \"<what to do>\"`"
            f" (it prints the bead's id); each bead's description gives the person's own "
            "words for its part unchanged, every step of it (the whole task when it is one "
            "part), so the polecat does exactly what was asked; then sling each to "
            f"the rig with `gt sling <bead-id> {RIG}` (its default merge queue: the Refinery "
            "merges each polecat's work). Do not make the change yourself, do not create "
            "other rigs, crew or convoys, and say \"filed\" when every bead is slung.\n\n"
            "The task (quoted):\n\n" + quoted(task) + "\n")


# Returns: ``text`` with every line quoted ("> "): Gas Town v1.2.1's nudge hands each line to
#   `tmux send-keys`, which would take a line that starts with "-" (a list item) for one of
#   its own options and refuse the whole nudge.
def quoted(text: str) -> str:
    return "\n".join("> " + ln for ln in text.strip().splitlines())


# Returns: The shell command line that runs command line ``line`` through Haskap's tool shell
#   (HASKAP_SHARED/tool_shell.py): by bash, in a Landlock domain of its own, without the
#   variables HASKAP_CLIENT_ONLY names (the run's grant). Gas Town runs its merge queue's test
#   command itself (`sh -c`, internal/refinery/engineer.go) on what its polecats wrote.
def confined_line(line: str) -> str:
    import shlex

    shell = os.path.join(os.environ.get("HASKAP_SHARED", ""), "tool_shell.py")
    return shlex.join(["/usr/bin/python3", "-I", shell, "-c", line])


# Sets the town up for the "town" roles and starts it as Gas Town does: its thresholds past a
# pause and its extra patrols off (town settings), the rig's merge queue (direct merges,
# Gas Town's own judgement off, the run's test command when given, checked by Haskap first),
# a pool of polecats trusted by Claude Code, then the daemon, the rig's Witness and Refinery
# (`gt rig boot`) and the Mayor, every role's folder trusted first; then the task is given to
# the Mayor with `gt nudge mayor`, which makes the beads and slings them.
# Errors: RuntimeError when a step fails or the test command is refused.
def town_start(town: Path, task: str, a) -> None:
    settings = town / "settings" / "config.json"
    data = read_json(settings)
    ops = data.get("operational") if isinstance(data.get("operational"), dict) else {}
    for k, v in OPERATIONAL.items():
        ops[k] = {**(ops.get(k) or {}), **v}
    data["operational"] = ops
    data["disabled_patrols"] = sorted(set(data.get("disabled_patrols") or ()) |
                                      set(DISABLED_PATROLS))
    write_json(settings, data)
    rig_settings = town / RIG / "settings" / "config.json"
    rig = read_json(rig_settings)
    mq = rig.get("merge_queue") if isinstance(rig.get("merge_queue"), dict) else {}
    mq.update(enabled=True, merge_strategy="direct", judgment_enabled=False,
              delete_merged_branches=True)
    tests = Path(a.tests).read_text(encoding="utf-8").strip() if a.tests else ""
    if tests:
        sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
        import risk_client  # Haskap's in-jail check, bound read-only

        allowed, why = risk_client.ask(tests, str(town / RIG))
        if not allowed:
            raise RuntimeError(f"Haskap refused the test command: {why}")
        # Run through Haskap's tool shell (confined_line): whichever process of Gas Town's
        # runs it, it gets no grant and runs in a Landlock domain of its own.
        mq.update(run_tests=True, test_command=confined_line(tests))
    else:
        mq.update(run_tests=False)
    rig["merge_queue"] = mq
    write_json(rig_settings, rig)
    pool(town, a.max_beads, {})
    # Every role's folder trusted first: the daemon starts (and restarts) the Mayor, the
    # Witness and the Refinery itself, and Gas Town's own Enter on Claude Code's trust screen
    # would mean "No, exit".
    for role in (town / RIG / "witness" / "rig", town / RIG / "witness",
                 town / RIG / "refinery" / "rig", town / "mayor"):
        if role.is_dir() and not trust(role):
            raise RuntimeError(f"Claude Code did not start in {role} (see gastown.log)")
    # The daemon (Gas Town's own supervisor); it may refuse to start on a beads workspace it
    # judges newer than the beads it was built with, which the run then does without (the
    # Witness, Refinery and Mayor below are started directly either way).
    run(["gt", "daemon", "start"], cwd=town, check=False, timeout=120)
    run_watching(["gt", "rig", "boot", RIG], cwd=town, work=town.parent, timeout=600)
    try:
        run_watching(["gt", "mayor", "start"], cwd=town, work=town.parent, timeout=600)
    except RuntimeError as exc:
        # (The daemon may have started it already, as Gas Town's supervisor does.)
        if "already running" not in str(exc):
            raise
        say("the Mayor was already started by Gas Town's daemon")
    nudge = subprocess.Popen(["gt", "nudge", "mayor", "--stdin"], cwd=town,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
    out, _ = nudge.communicate(mayor_brief(task, a.max_beads, town), timeout=600)
    said = [ln for ln in (out or "").splitlines() if ln.strip()]
    say(f"$ gt nudge mayor --stdin -> {nudge.returncode}")
    for ln in said[:8]:
        say("    " + ln[:300])
    if nudge.returncode != 0:
        why = [ln for ln in said if ln.lower().startswith("error")] or said[:2]
        raise RuntimeError("`gt nudge mayor` failed: " + " | ".join(why[:2]))


# Returns: The task beads of rig RIG the Mayor has filed, by id with their titles: issues of
#   the rig that are not Gas Town's own (merge requests, agents, roles, molecules, messages).
def task_beads(town: Path) -> dict[str, str]:
    p = run(["bd", "list", "--all", "--json", "--limit", "200"], cwd=town / RIG, check=False,
            quiet=True, timeout=60)
    try:
        got = json.loads(p.stdout or "[]")
    except ValueError:
        return {}
    out = {}
    for it in got if isinstance(got, list) else []:
        if not isinstance(it, dict):
            continue
        i, kind = str(it.get("id") or ""), str(it.get("issue_type") or it.get("type") or "")
        labels = {str(x) for x in it.get("labels") or []}
        if not re.fullmatch(rf"{RIG}-[a-z0-9]+", i) or labels & {"gt:merge-request"}:
            continue
        if kind not in ("", "task", "bug", "feature", "chore"):
            continue
        if any(lb.startswith(("gt:agent", "gt:role", "gt:molecule", "gt:message",
                              "gt:wisp", "gt:convoy")) for lb in labels):
            continue
        out[i] = str(it.get("title") or "")
    return out


# Returns: How many merge requests of rig RIG are still open (the Refinery has not merged).
def open_merge_requests(town: Path) -> int:
    p = run(["gt", "mq", "list", RIG, "--json"], cwd=town, check=False, quiet=True, timeout=60)
    try:
        got = json.loads(p.stdout or "[]")
    except ValueError:
        return 0
    return sum(1 for it in got or [] if isinstance(it, dict)
               and str(it.get("status") or "open") != "closed")


def main() -> int:
    global _log
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--meter", required=True)
    ap.add_argument("--roles", choices=("town",), default="town")
    ap.add_argument("--max-beads", type=int, default=2)
    ap.add_argument("--tests", default="")
    ap.add_argument("--per-bead", type=int, default=20)
    ap.add_argument("--min-bound", type=int, default=40)
    ap.add_argument("--timeout", type=int, default=3600)
    a = ap.parse_args()
    work, ws, out, meter = Path(a.work), Path(a.workspace), Path(a.out), Path(a.meter)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    _log = (work / "gastown.log").open("a", encoding="utf-8")
    global _town
    town = work / "town"
    _town = str(town)
    record: dict = {"roles": [], "beads": [], "merged": [], "changed": [], "requests": 0,
                    "usage": {}, "why": "", "ok": False}
    signal.signal(signal.SIGTERM, _stopped)
    try:
        task = Path(a.task).read_text(encoding="utf-8")
        for k, v in (("user.name", "Haskap Gas Town"), ("user.email", "gastown@haskap.invalid"),
                     ("init.defaultBranch", "main")):
            run(["git", "config", "--global", k, v], quiet=True)
        for k, v in (("user.name", "Haskap Gas Town"), ("user.email", "gastown@haskap.invalid"),
                     ("metrics.disabled", "true"), ("versioncheck.disabled", "true")):
            run(["dolt", "config", "--global", "--add", k, v], quiet=True)
        bare = work / "upstream.git"
        base = snapshot(ws, work / "snapshot", bare)
        record["base"] = base
        run(["gt", "install", str(town), "--git"], cwd=work, timeout=300)
        run(["gt", "rig", "add", RIG, f"file://{bare}", "--prefix", RIG], cwd=town, timeout=300)
        repo = town / RIG / ".repo.git"
        exclude = repo / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as f:
            f.write("\n# Gas Town's own files (added by Haskap)\n" + "\n".join(GT_IGNORED) + "\n")
        ids, titles = [], {}
        town_start(town, task, a)
        record.update(roles=["mayor", "witness", "refinery"], bound=a.min_bound)
        bound = a.min_bound
        clock = Clock(a.timeout)
        while True:
            first_run()
            record_panes(work / "panes.log")
            # The beads are the Mayor's: every task bead of the rig it has filed so far.
            for i, t in task_beads(town).items():
                if i not in titles:
                    ids.append(i)
                    titles[i] = t
            bound = max(a.min_bound, a.per_bead * max(1, len(ids)))
            record["bound"] = bound
            if len(ids) > a.max_beads:
                record["why"] = (f"the Mayor filed {len(ids)} beads, more than the "
                                 f"{a.max_beads} this run allows")
                break
            now = beads_now(town, ids, titles)
            used, usage, sessions = metered(meter)
            record.update(beads=now, requests=used, usage=usage, sessions=sessions)
            if ids and all(b["status"] == "closed" for b in now) and not finishing() \
                    and not open_merge_requests(town):
                break
            wanted = os.environ.get("ANTHROPIC_MODEL", "")
            other = sorted({m for x in sessions for m in x["models"]
                            if wanted and not m.startswith(wanted)})
            if other:
                record["why"] = (f"an agent was answered by {', '.join(other)}, not the run's "
                                 f"model {wanted}")
                break
            if used > bound:
                record["why"] = (f"its agents made {used} model requests, more than its "
                                 f"bound {bound}")
                break
            if clock.expired():
                record["why"] = (f"not every bead was done in {a.timeout}s"
                                 if ids else f"the Mayor filed no bead in {a.timeout}s")
                break
            time.sleep(POLL)
        # The sessions' last requests are metered as they stop.
        time.sleep(3)
    except KeyboardInterrupt:
        record["why"] = "stopped"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        record["why"] = str(exc)[:1000]
    finally:
        teardown(town)
    used, usage, sessions = metered(meter)
    record.update(requests=used, usage=usage, sessions=sessions)
    # The merged work is on the rig's upstream's main: `gt done` (direct) and the Refinery
    # (mr) both push there.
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
