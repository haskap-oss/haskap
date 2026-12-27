# adapters/bernstein_adapter/shim/haskap_bernstein_compete.py
# Purpose: "Builders compete" with Bernstein, unmodified, through its documented Python API
#   (docs/concepts/best-of-n.md: "drive the fan-out with BestOfNRunner directly"; its
#   orchestrator and CLI do not fan out a task themselves): several agents attempt the same
#   task at once, each in its own git worktree; each attempt is scored by Bernstein's
#   blended score (tests first, then its other signals and an LLM review of the diff); the
#   winner's change is applied to the workspace. Everything Bernstein-specific is
#   Bernstein's own:
#   * its task server (`bernstein serve`, its documented foreground command), where the task
#     and each attempt's subtask are filed and claimed, and which the agents report to;
#   * its agent prompt (spawn_prompt.render_prompt with its packaged role templates);
#   * its agent adapters (adapters.registry.get_adapter), which start the CLI agent by name
#     from PATH: Haskap's pinned Claude Code, Codex, OpenCode, pi, goose, Gemini CLI, Qwen
#     Code, Aider, GitHub Copilot CLI or Kimi CLI, through the wrappers its adapter writes (adapters/_shared/host_agents.py), with
#     Haskap's controls;
#   * its best-of-N runner, score and winner selection (core.orchestration.best_of_n), its
#     default review rubric, and its command evaluator for the tests
#     (core.tournament.evaluators.command_status_output).
#   The test command comes from the person, so Haskap's safety check sees it before it runs
#   (adapters/_shared/injail/risk_client.py), like every command an agent runs; it, git and
#   Bernstein's task server run through Haskap's tool shell (confined): in a Landlock domain
#   of their own, without the run's grant.
# Used by: adapters/bernstein_adapter/runner.py (run inside the entry's jail on its
#   installed environment: python -m haskap_bernstein_compete ...).
#
# Exit codes: 0 the winner's change is in the workspace; 2 no attempt made a change (or,
# with tests, none passed them); 1 anything else. Its record is OUT/compete.json.

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

# Haskap's in-jail helpers, beside every adapter's own.
sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))
import limit_watch

# Bernstein's own runtime folders in a worktree, never part of an attempt's change.
OWN = (".sdd", ".claude/settings.local.json")
SERVER_PORT = 8052
# How long its task server may take to answer: on Windows, where its Python modules are compiled
# at each start (its installation is read-only and nothing is cached) and a busy PC's files are
# slow, minutes.
SERVER_WAIT = 900 if sys.platform == "win32" else 90
# The most of an attempt's change kept in the record of a run stopped at its limit.
MAX_KEPT = 200_000
# What every git command of its own is run with: its own name, no signing or hooks, and no line
# end conversion (Git for Windows' own settings turn core.autocrlf on, which would give the
# attempts, and then the working copy, each changed text file with CRLF line ends it never had).
GIT_ID = ("-c", "user.name=Haskap", "-c", "user.email=haskap@localhost",
          "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
          "-c", "core.autocrlf=false")


# Returns: ``argv`` started through Haskap's tool shell (HASKAP_INJAIL/tool_shell.py): in a
#   Landlock domain of its own and without the run's grant (the variables HASKAP_CLIENT_ONLY
#   names), so a program this starts on what its agents wrote (the person's test command,
#   git in their worktrees, which a repository's own configuration could make run a command
#   of theirs, Bernstein's task server) can neither be given the grant nor read it from this
#   process or another's. Outside a jail of Haskap's (no HASKAP_INJAIL), ``argv`` itself.
def confined(argv: list[str]) -> list[str]:
    shared = os.environ.get("HASKAP_INJAIL", "")
    if not shared:
        return list(argv)
    # (Its native form, haskap-helper, where the run has it: injail/helper_bin.py.)
    sys.path.insert(0, shared)
    import helper_bin

    # (On Windows, where there is no /usr/bin/python3, on this process's own interpreter.)
    python = {"python": sys.executable} if sys.platform == "win32" else {}
    return helper_bin.argv(os.path.join(shared, "tool_shell.py"), *argv, **python)


# Windows: its agents' wrappers read the grant from the environment Bernstein gives them, as no
# process of the jail can read another's start environment there (injail/host_grant.py reads
# /proc): the grant's variable is let through Bernstein's allow-list of its agents' variables
# (bernstein.adapters.env_isolation, its _BASE_ALLOWLIST, read at each spawn), and this process,
# which holds it, is closed to every other process of the jail (confine.protect_process). What
# it starts through Haskap's tool shell still gets none of it (HASKAP_CLIENT_ONLY). So are the
# variables naming the sockets of the jail's /run (adapters/_shared/host_agents.JAIL_PLACES),
# which a Windows jail has where its environment says, and its way out's address (the port the
# jail picks there, adapters/_shared/host_agents.PROXY_ADDR_ENV): the wrappers read them there.
JAIL_PLACES = frozenset({"HASKAP_RISK_SOCKET", "HASKAP_METER_SOCKET", "HASKAP_SIGNIN_SOCKET",
                         "HASKAP_SKILLS_SOCKET", "HASKAP_PROXY_ADDR"})


def _windows_grant() -> None:
    from bernstein.adapters import env_isolation

    shared = os.environ.get("HASKAP_INJAIL", "")
    if shared:
        sys.path.insert(0, shared)
        import confine

        confine.protect_process()
    env_isolation._BASE_ALLOWLIST = (env_isolation._BASE_ALLOWLIST
                                     | {"HASKAP_HOST_GRANT", "HASKAP_HOST_SEARCH"} | JAIL_PLACES)


def _git(*args: str, cwd: Path, check: bool = True) -> str:
    out = subprocess.run(confined(["git", *GIT_ID, *args]), cwd=cwd, capture_output=True,
                         text=True, check=False)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()[:500]}")
    return out.stdout


# Returns: The output of git ``args`` in ``cwd`` exactly as git wrote it, as text: its bytes
#   read as UTF-8, any other byte kept as itself (surrogateescape, so ``exact_bytes`` gives them
#   back), its line endings as they are. A patch read as _git reads text would lose a file's
#   own carriage returns (on Windows each CRLF becomes LF) and be written back with CRLF line
#   ends, which git apply cannot read.
# Errors: RuntimeError when git fails.
def _git_exact(*args: str, cwd: Path) -> str:
    out = subprocess.run(confined(["git", *GIT_ID, *args]), cwd=cwd, capture_output=True,
                         check=False)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: "
                           f"{out.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return out.stdout.decode("utf-8", "surrogateescape")


# Returns: ``text`` (_git_exact's) as the bytes git wrote.
def exact_bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


# Makes BASE a git repository holding the workspace's files (its own history left out) and
# returns its one commit.
def make_base(workspace: Path, base: Path) -> str:
    shutil.copytree(workspace, base, symlinks=True, ignore=_left_out, dirs_exist_ok=True)
    _git("init", "-q", "-b", "main", cwd=base)
    _git("add", "-A", cwd=base)
    _git("commit", "-q", "--allow-empty", "-m", "the workspace as given", cwd=base)
    return _git("rev-parse", "HEAD", cwd=base).strip()


# Returns: What of folder ``where``'s ``names`` the base leaves out: its .git; on Windows also
#   each folder Haskap's jail covers there (the repository skill and agent folders Codex would
#   read, adapters/_shared/host_agents.py ``workdirs``: empty, and closed to the jail by their
#   access lists there), which cannot be listed.
def _left_out(where: str, names: list[str]) -> set[str]:
    out = {n for n in names if n == ".git"}
    if sys.platform == "win32":
        for n in names:
            path = os.path.join(where, n)
            if n not in out and os.path.isdir(path) and not os.path.islink(path):
                try:
                    os.listdir(path)
                except PermissionError:
                    out.add(n)
    return out


# Adds BASE's worktree WT on a new BRANCH at SHA. WT may already hold the empty, read-only
# folders Haskap's jail covers there before anything runs (the repository skill folders
# Codex would read, adapters/_shared/host_agents.py ``workdirs``), and `git worktree add`
# adds only into an empty folder: the worktree is then added beside it without its files,
# its .git file moved into WT (copied: WT is a mount point of its own) and git told
# (`git worktree repair`), and its files checked out in WT.
def add_worktree(base: Path, wt: Path, branch: str, sha: str) -> None:
    if not wt.exists() or not any(wt.iterdir()):
        _git("worktree", "add", "-q", "-b", branch, str(wt), sha, cwd=base)
        return
    beside = wt.with_name(wt.name + ".new")
    _git("worktree", "add", "-q", "--no-checkout", "-b", branch, str(beside), sha, cwd=base)
    (wt / ".git").write_bytes((beside / ".git").read_bytes())
    (beside / ".git").unlink()
    beside.rmdir()
    _git("worktree", "repair", str(wt), cwd=base)
    _git("reset", "-q", "--hard", cwd=wt)


# Returns: The port of its task server: SERVER_PORT, on Windows a free one of the loopback (an
#   AppContainer's loopback ports are the PC's, so another run's or program's may hold it).
def _server_port() -> int:
    if sys.platform != "win32":
        return SERVER_PORT
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Bernstein's task server for this run: `bernstein serve` in BASE on the jail's own loopback
# (no other process can reach it), its bearer check off because nothing else is there.
class Server:

    def __init__(self, base: Path, env: dict[str, str]) -> None:
        port = _server_port()
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(base.parent / "bernstein-serve.log", "wb")  # noqa: SIM115 (closed by close())
        self.proc = subprocess.Popen(
            # Its console script names the interpreter of the folder it was installed in, so
            # it is started as its module (bernstein/__main__.py).
            # Through Haskap's tool shell (confined): it needs no grant.
            confined([sys.executable, "-m", "bernstein", "serve", "--port", str(port),
                      "--log-level", "warning"]),
            cwd=base, env={**env, "BERNSTEIN_AUTH_DISABLED": "1"}, stdout=self.log,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + SERVER_WAIT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("Bernstein's task server exited at start: "
                                   + self._said(base.parent / "bernstein-serve.log"))
            try:
                self.call("GET", "/health")
                return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("Bernstein's task server did not start")

    # Returns: The end of what the server wrote (its log ``path``), one line.
    @staticmethod
    def _said(path: Path) -> str:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "(no log)"
        return " | ".join(ln.strip() for ln in text.splitlines()[-12:] if ln.strip())[-1500:]

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


# Returns: (allowed, why) from Haskap's safety check for COMMAND run in CWD.
def checked(command: str, cwd: Path) -> tuple[bool, str]:
    shared = os.environ.get("HASKAP_INJAIL", "")
    if shared:
        sys.path.insert(0, shared)
    from risk_client import ask

    return ask(command, str(cwd))


# Returns: The attempt's change against BASE_SHA, as a binary git patch exactly as git wrote it
#   (_git_exact), Bernstein's own runtime files left out.
def change_of(worktree: Path, base_sha: str) -> str:
    _git("add", "-A", "--", ".", *(f":(exclude){p}" for p in OWN), cwd=worktree)
    return _git_exact("diff", "--cached", "--binary", base_sha, "--", ".",
                      *(f":(exclude){p}" for p in OWN), cwd=worktree)


# Puts the winning change into WORKSPACE: PATCH applied to a fresh worktree of BASE at
# BASE_SHA (the attempt's own worktree may have been touched since, by its review), then each
# file it adds or changes copied over and each it removes removed. The workspace's own git
# folder is never used (it may not be in the jail).
def apply_winner(base: Path, base_sha: str, patch: str, work: Path, workspace: Path) -> None:
    fresh = work / "winner"
    _git("worktree", "add", "-q", "--detach", str(fresh), base_sha, cwd=base)
    (work / "winner.patch").write_bytes(exact_bytes(patch))
    _git("apply", "--binary", "--whitespace=nowarn", str(work / "winner.patch"), cwd=fresh)
    _git("add", "-A", cwd=fresh)
    rows = _git("diff", "--cached", "--name-status", "--no-renames", base_sha,
                cwd=fresh).splitlines()
    for row in rows:
        state, _, name = row.partition("\t")
        target = workspace / name
        if state.startswith("D"):
            if target.is_symlink() or target.is_file():
                target.unlink()
            continue
        source = fresh / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.is_file():
            target.unlink()
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        else:
            shutil.copy2(source, target)


# Returns: What a session SID reported when it finished (Claude Code's completion marker in
#   Bernstein's runtime folder: its model requests and cost), or {}.
def reported(workdir: Path, sid: str) -> dict:
    marker = workdir / ".sdd" / "runtime" / "completed" / sid
    try:
        got = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: got[k] for k in ("turns", "cost_usd", "subtype") if k in got}


# Returns: The files a patch touches.
def files_of(patch: str) -> list[str]:
    return sorted({m.group(1) for m in re.finditer(r"^diff --git a/(\S+) b/", patch, re.MULTILINE)})


_SCORE = r"(0(?:\.\d+)?|1(?:\.0+)?)"


# Returns: The score (0 to 1) a reviewer session SID in WORKDIR answered with, from what
#   Bernstein keeps of it: Codex's last message (-o), Claude Code's completion marker, else
#   the last line of its log that is only a score or a structured summary of one; or None.
def review_score(workdir: Path, sid: str, log: Path) -> float | None:
    runtime = workdir / ".sdd" / "runtime"
    texts: list[str] = []
    for p in (runtime / f"{sid}.last-message.txt",):
        if p.is_file():
            texts.append(p.read_text(encoding="utf-8", errors="replace"))
    marker = runtime / "completed" / sid
    if marker.is_file():
        try:
            texts.append(str(json.loads(marker.read_text(encoding="utf-8")).get("result") or ""))
        except ValueError:
            pass
    for t in texts:
        m = re.fullmatch(r"\s*" + _SCORE + r"\s*", t)
        if m:
            return float(m.group(1))
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    for line in reversed(lines):
        m = (re.fullmatch(r"\s*" + _SCORE + r"\s*", line)
             or re.search(r"['\"]summary['\"]:\s*['\"]\s*" + _SCORE + r"\s*['\"]", line))
        if m:
            return float(m.group(1))
    return None


# Says ``line`` on its output, at once: which of its steps begins, as Haskap's live graph reads
#   it (manifest.yaml signals).
def say(line: str) -> None:
    print(line, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, type=Path)
    ap.add_argument("--tests", type=Path, default=None)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--agent", required=True,
                    choices=("claude", "codex", "opencode", "pi", "goose", "gemini", "qwen", "aider",
                             "copilot", "kimi"))
    ap.add_argument("--model", required=True)
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--review", choices=("on", "off"), default="on")
    ap.add_argument("--attempt-timeout", type=int, default=1800)
    ap.add_argument("--meter", default="")
    ap.add_argument("--agent-program", default="")
    # (Windows: BusyBox, whose sh runs the test command in place of /bin/sh.)
    ap.add_argument("--sh", default="")
    args = ap.parse_args(argv)

    if sys.platform == "win32":
        _windows_grant()
    import bernstein
    from bernstein.adapters.registry import get_adapter
    from bernstein.core.agents.spawn_prompt import render_prompt
    from bernstein.core.orchestration import best_of_n
    from bernstein.core.tasks.models import ModelConfig, Task
    from bernstein.core.tournament.evaluators import command_status_output

    task_text = args.task.read_text(encoding="utf-8").strip()
    test_cmd = args.tests.read_text(encoding="utf-8").strip() if args.tests else ""
    title = (task_text.splitlines() or ["The task"])[0].lstrip("# ").strip()[:120]
    args.out.mkdir(parents=True, exist_ok=True)
    base = args.work / "base"
    base_sha = make_base(args.workspace, base)
    templates = Path(bernstein.__file__).resolve().parent / "_default_templates"
    env = dict(os.environ)
    say("Starting the task server")
    server = Server(base, env)
    os.environ["BERNSTEIN_SERVER_URL"] = server.url
    record: dict = {"bernstein": bernstein.__version__ if hasattr(bernstein, "__version__")
                    else "", "agent": args.agent, "model": args.model,
                    "attempts": args.attempts, "tests": test_cmd, "review": args.review,
                    "candidates": [], "winner": None}
    attempts: dict[str, dict] = {}
    # Past the run's limit of model requests every agent is ended, whoever started it.
    watch = limit_watch.Watch(args.meter, lambda: limit_watch.end(
        *limit_watch.running(args.agent_program)))

    def adapter():
        a = get_adapter(args.agent)
        if args.agent == "codex":
            # Bernstein's documented host-isolation declaration (#5341): Haskap's jail is
            # the boundary, so Codex runs without a sandbox of its own inside it (nested
            # sandboxes cannot start there). (OpenCode runs unattended by its own strategy;
            # its permission policy and --auto are replaced by its adapter's own rules in
            # Haskap's wrapper, every command checked.)
            a.host_isolation = "container"
            a.host_isolation_evidence = "Haskap's bubblewrap jail for this entry"
        return a

    def spawn(workdir: Path, role: str, prompt: str) -> tuple[str, object, object]:
        sid = f"{role}-{uuid.uuid4().hex[:8]}"
        a = adapter()
        result = a.spawn(prompt=prompt, workdir=workdir,
                         model_config=ModelConfig(model=args.model, effort="high"),
                         session_id=sid, timeout_seconds=args.attempt_timeout)
        return sid, a, result

    def spawner(parent: Task, n: int) -> list[str]:
        ids = []
        for i in range(n):
            if watch.hit.is_set():
                raise RuntimeError(watch.why)
            sub = server.call("POST", "/tasks", {
                "title": title, "description": task_text, "role": parent.role,
                "parent_task_id": parent.id})
            tid = sub["id"]
            server.call("POST", f"/tasks/{tid}/claim")
            wt = args.work / f"attempt-{i + 1}"
            add_worktree(base, wt, f"agent/attempt-{i + 1}", base_sha)
            t = Task(id=tid, title=title, description=task_text, role=parent.role)
            sid = f"{parent.role}-{uuid.uuid4().hex[:8]}"
            prompt = render_prompt([t], templates, wt, session_id=sid)
            a = adapter()
            started = time.monotonic()
            say(f"Attempt {i + 1} starts")
            result = a.spawn(prompt=prompt, workdir=wt,
                             model_config=ModelConfig(model=args.model, effort="high"),
                             session_id=sid, timeout_seconds=args.attempt_timeout)
            attempts[tid] = {"n": i + 1, "session": sid, "worktree": wt, "result": result,
                             "started": started}
            ids.append(tid)
        return ids

    def awaiter(ids: list[str]) -> list:
        out = []
        for tid in ids:
            at = attempts[tid]
            proc = at["result"].proc
            if proc is not None and proc.poll() is None:
                say(f"Attempt {at['n']} is working")
            code = proc.wait() if proc is not None else None
            at["runtime"] = time.monotonic() - at["started"]
            at["exit"] = code
            at["reported"] = reported(at["worktree"], at["session"])
            patch = change_of(at["worktree"], base_sha)
            at["patch"] = patch
            passed = False
            if test_cmd:
                say(f"Running your tests on attempt {at['n']}")
                ok, why = checked(test_cmd, at["worktree"])
                if ok:
                    # Through Haskap's tool shell: confined, without the run's grant.
                    sh = [args.sh, "sh"] if args.sh else ["/bin/sh"]
                    got = command_status_output(name="tests",
                                                command=confined([*sh, "-c", test_cmd]),
                                                cwd=at["worktree"],
                                                timeout=float(args.attempt_timeout))
                    passed = got.value >= 1.0
                    at["tests"] = got.detail[-2000:] if isinstance(got.detail, str) else ""
                else:
                    at["tests"] = f"not run: Haskap's safety check did not allow it: {why}"
            out.append(best_of_n.CandidateResult(
                task_id=tid, diff=patch, tests_passing=passed, lint_score=0.0,
                runtime_s=at["runtime"], worktree_path=str(at["worktree"])))
        return out

    def judge(cands: list, rubric: str) -> list:
        scored = []
        for c in cands:
            at = attempts[c.task_id]
            if watch.hit.is_set():
                # No more requests: the attempt stays as it is, unreviewed.
                scored.append(c)
                continue
            prompt = (f"{rubric}\n\nThe task:\n{task_text}\n\nThe candidate diff:\n"
                      f"```diff\n{c.diff[:60000]}\n```\n")
            say(f"Reviewing attempt {at['n']}")
            sid, _a, result = spawn(at["worktree"], "reviewer", prompt)
            if result.proc is not None:
                result.proc.wait()
            s = review_score(at["worktree"], sid, Path(result.log_path))
            at["review"] = {"session": sid, "score": s,
                            "reported": reported(at["worktree"], sid)}
            scored.append(best_of_n.CandidateResult(
                task_id=c.task_id, diff=c.diff, tests_passing=c.tests_passing,
                lint_score=c.lint_score, runtime_s=c.runtime_s,
                judge_score=s if s is not None else 0.5, worktree_path=c.worktree_path))
        return scored

    parent = server.call("POST", "/tasks", {"title": title, "description": task_text,
                                             "role": "backend"})
    runner = best_of_n.BestOfNRunner(spawner=spawner, awaiter=awaiter,
                                     judge=judge if args.review == "on" else None)
    status = 1
    try:
        outcome = runner.run(Task(id=parent["id"], title=title, description=task_text,
                                  role="backend"), args.attempts)
        say("Picking the winner")
        for c in outcome.candidates:
            at = attempts[c.task_id]
            record["candidates"].append({
                "attempt": at["n"], "task_id": c.task_id, "session": at["session"],
                "exit": at.get("exit"), "reported": at.get("reported") or {},
                "runtime_s": round(c.runtime_s, 1),
                "tests_passing": c.tests_passing, "tests": at.get("tests", ""),
                "review": at.get("review"), "files": files_of(c.diff),
                "score": round(best_of_n.score_candidate(c, runner.weights), 4)})
        win = outcome.winner
        record["winner"] = attempts[win.task_id]["n"]
        if watch.hit.is_set():
            status = 2
        elif not win.diff:
            record["why"] = "no attempt made a change"
            status = 2
        elif test_cmd and not win.tests_passing:
            record["why"] = "no attempt passed the tests"
            status = 2
        else:
            apply_winner(base, base_sha, win.diff, args.work, args.workspace)
            status = 0
    except Exception as exc:  # noqa: BLE001 (any failure is the run's record)
        record["error"] = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        if watch.hit.is_set() and status != 0:
            # Stopped at the run's limit: none is applied, and what each attempt changed by then,
            # in its own worktree, is kept in the record (Bernstein may have ended with an error
            # of its own, an agent it was starting being ended).
            limit_watch.end(*limit_watch.running(args.agent_program))
            rows = {c["attempt"]: c for c in record["candidates"]}
            record.pop("error", None)
            record.update(winner=None, why=watch.why, candidates=[])
            for n in range(1, args.attempts + 1):
                wt = args.work / f"attempt-{n}"
                if wt.is_dir():
                    with contextlib.suppress(Exception):
                        patch = change_of(wt, base_sha)
                        record["candidates"].append({
                            "attempt": n, **rows.get(n, {}), "files": files_of(patch),
                            "patch": patch[:MAX_KEPT]})
        watch.close()
        server.close()
        (args.out / "compete.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps({k: record[k] for k in ("winner", "candidates")} | (
        {"why": record["why"]} if "why" in record else {}) | (
        {"error": record["error"]} if "error" in record else {}))[:4000])
    return status


if __name__ == "__main__":
    sys.exit(main())
