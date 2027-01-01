# adapters/bernstein_adapter/shim/haskap_bernstein_run.py
# Purpose: Bernstein's whole orchestration, unmodified, on the person's project: `bernstein run`
#   with their goal, plan file or bernstein.yaml, where its manager (one agent) splits the goal
#   into tasks, an agent works on each in a git worktree of its own, and Bernstein verifies each
#   and merges it. It works on a copy of the working copy that is a git repository of its own on
#   a branch (Bernstein merges into the branch that is checked out), kept with Bernstein's state
#   in the home Haskap keeps for the project, so a later run can go on from it (--resume) and its
#   terminal can look at it. When it ends, what was merged is put in the working copy.
#   It says on its output what Bernstein's tasks do as its task server tells it; Haskap's live
#   graph reads these lines (manifest.yaml signals).
#   With --terminal, in place of one `bernstein run`: Bernstein's own commands, typed by the
#   person in the run's terminal (adapters/_shared/injail/command_prompt.py) on that same
#   project: `run --goal "..."` opens its live dashboard, then status, approve, cost, recap...
#   What Bernstein's processes start goes by haskap_bernstein_guard.py.
#   With --auto-pr (or a `run --auto-pr` typed in the terminal), when a task was done and something was
#   merged, the pull request is asked of Haskap at the end (haskap_bernstein_pull.py).
#   Outputs: orchestration.json (its tasks and what became of each), retrospective.md (its own), not-merged/*.patch (the work
#   of a task that is not in the working copy: haskap_bernstein_unmerged.py).
# Used by: adapters/bernstein_adapter/runner.py (`python -m haskap_bernstein_run`, in the jail,
#   on the entry's own Python).
#
# Exit status: 0 when a task was done and its work brought back, 2 when none was (said in orchestration.json).

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import haskap_bernstein_compete as compete
import haskap_bernstein_own as own
import haskap_bernstein_port
import haskap_bernstein_pull as pull
import haskap_bernstein_unmerged as unmerged

sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))
import command_prompt
import limit_watch

# (Its git runs without the grant and confined as every program of these processes does:
# haskap_bernstein_guard.py.)
compete.confined = list

PORT = 8052
URL = f"http://127.0.0.1:{PORT}"
BRANCH = "haskap"
# Bernstein starts no agent it finds no key or sign-in of; each has the run's connection through
# its wrapper, which puts its own in place of these.
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "DASHSCOPE_API_KEY", "MOONSHOT_API_KEY", "KIMI_API_KEY")
DONE = unmerged.DONE
# Seconds Bernstein's own watchdog has to start an orchestrator that died again.
GONE = 45
HELLO = ("Bernstein on your project. Type its commands as you would after `bernstein`: run "
         "--goal \"your goal\" (its\nlive dashboard opens), status, plan, approve, cost, recap, "
         "replay... `help` lists them, `exit` leaves.\nWhat it merged is put in your working "
         "copy when you leave.")


# Says ``line`` on its output, at once (manifest.yaml signals).
def say(line: str) -> None:
    print(f"Bernstein: {line}", flush=True)


# Copies ``workspace``'s files into ``project`` (its history left out), in place of those
#   there, Bernstein's own state kept.
def _refresh(workspace: Path, project: Path) -> None:
    kept = {".git", ".sdd"}
    for p in project.iterdir():
        if p.name not in kept:
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    shutil.copytree(workspace, project, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda where, names: {n for n in names if n == ".git" or (
                        n == ".sdd" and Path(where) == workspace)})


# Makes ``project`` ready: a git repository of the working copy's files on its own branch; with
#   ``resume``, the one its last run left, the working copy as it is now committed on top.
#   ``skills``: for Codex, the project's own skills, which Haskap checks before each call where
#   they are put here (.codex/skills); None for its other agents, which find them where they are.
# Returns: The commit its work starts from.
def prepare(workspace: Path, project: Path, *, resume: bool, skills: Path | None) -> str:
    again = resume and (project / ".git").is_dir()
    if not again:
        shutil.rmtree(project, ignore_errors=True)
        project.mkdir(parents=True)
        compete._git("init", "-q", "-b", "main", cwd=project)
        compete._git("commit", "-q", "--allow-empty", "-m", "start", cwd=project)
        compete._git("checkout", "-q", "-b", BRANCH, cwd=project)
    else:
        # (Its settings are not kept. Without what git itself writes there, git takes none a worktree has of its own,
        # by which Bernstein keeps what it writes for an agent out of the agent's change.)
        compete._git("init", "-q", cwd=project)
    # (Of the last run's, git's history alone is left: ../kept_by_project.py.)
    for key, value in (("user.name", "Haskap"), ("user.email", "haskap@localhost"),
                       ("commit.gpgsign", "false")):
        compete._git("config", key, value, cwd=project)
    (project / ".git" / own.TOLD).unlink(missing_ok=True)
    shutil.rmtree(project / ".git" / own.LEFT, ignore_errors=True)
    (project / ".git" / "info").mkdir(exist_ok=True)
    with open(project / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
        f.write("".join(f"/{p}\n" for p in own.OWN))
    if again:
        compete._git("checkout", "-q", "-f", BRANCH, cwd=project)
    _refresh(workspace, project)
    # (Verified work is merged, not sent as a pull request to a remote the copy has not.)
    (project / ".sdd" / "runtime").mkdir(parents=True, exist_ok=True)
    (project / ".sdd" / "runtime" / "run_config.json").write_text(
        json.dumps({"merge_strategy": "direct"}) + "\n", encoding="utf-8")
    if skills is not None:
        for rel in (".agents/skills", ".codex/skills"):
            shutil.rmtree(project / rel, ignore_errors=True)
        if skills.is_dir():
            shutil.copytree(skills, project / ".codex" / "skills", symlinks=True)
    compete._git("add", "-A", cwd=project)
    compete._git("commit", "-q", "--allow-empty", "-m", "the working copy as given", cwd=project)
    base = compete._git("rev-parse", "HEAD", cwd=project).strip()
    # (Bernstein's quality gates look at what an agent changed since "main", where bernstein.yaml names no other.)
    compete._git("branch", "-q", "-f", "main", base, cwd=project)
    own.both_sides(project, base)
    return base


# Puts what was merged since ``base`` in the working copy.
# Returns: The files changed.
def bring_back(project: Path, base: str, work: Path, workspace: Path) -> list[str]:
    try:
        own.settled(project, BRANCH, base)
    except Exception as exc:  # noqa: BLE001 - what was merged is the person's whatever went wrong here
        own.tell(project, f"{own.ORDERS} and {own.TIMES} are as Bernstein left them: {exc!r}.")
    patch = compete._git_exact("diff", "--binary", base, BRANCH, "--", ".",
                               *(f":(exclude){p}" for p in own.OWN), cwd=project)
    if not patch.strip():
        return []
    work.mkdir(parents=True, exist_ok=True)
    compete.apply_winner(project, base, patch, work, workspace)
    with contextlib.suppress(RuntimeError):
        compete._git("worktree", "remove", "--force", str(work / "winner"), cwd=project)
    return compete.files_of(patch)


# Returns: Its tasks, as its task server lists them, or None when it does not answer.
def tasks_now() -> list[dict] | None:
    try:
        with urllib.request.urlopen(f"{URL}/tasks?limit=500&offset=0", timeout=10) as r:
            got = json.loads(r.read())
    except (OSError, ValueError):
        return None
    rows = got.get("tasks") if isinstance(got, dict) else got
    return [t for t in rows or [] if isinstance(t, dict)]


# Follows its tasks while it runs, saying what each does as it begins and ends.
class Follow(threading.Thread):

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.over = threading.Event()
        self.tasks: list[dict] = []
        self.told: dict[str, str] = {}

    # One look at the tasks.
    def look(self) -> None:
        rows = tasks_now()
        if rows is None:
            return
        self.tasks = rows or self.tasks
        for t in rows:
            tid, state = str(t.get("id")), str(t.get("status"))
            if self.told.get(tid) == state:
                continue
            self.told[tid] = state
            title = " ".join(str(t.get("title") or "").split())[:160]
            role = str(t.get("role") or "agent")
            if state in ("claimed", "in_progress"):
                say("the manager plans the tasks" if role == "manager"
                    else f"{role} works on {title}")
            elif state in DONE:
                say(f"the plan is made: {title}" if role == "manager" else f"done: {title}")
            elif state == "failed":
                why = " ".join(str(t.get("result_summary") or "").split())[:200]
                say(f"not done: {title}" + (f" ({why})" if why else ""))

    def run(self) -> None:
        while not self.over.wait(1.0):
            self.look()


# Returns: Each task as it ended: a task tried again is one row, its last try's, with how many
#   tries it took.
def ended(rows: list[dict]) -> list[dict]:
    out: dict[tuple, dict] = {}
    for t in sorted(rows, key=lambda t: float(t.get("created_at") or 0)):
        meta = t.get("metadata") if isinstance(t.get("metadata"), dict) else {}
        title = " ".join(str(t.get("title") or "").split())
        root = str(t.get("original_task_id") or meta.get("original_task_id") or title)
        key = (t.get("role"), root if root != str(t.get("id")) else title)
        before = out.pop((t.get("role"), title), None) or out.pop(key, None)
        out[(t.get("role"), title)] = {
            "id": t.get("id"), "title": title, "role": t.get("role"), "status": t.get("status"),
            "summary": str(t.get("result_summary") or "")[:2000],
            "description": str(t.get("description") or ""),
            "tries": (before["tries"] if before else 0) + 1}
    return list(out.values())


# Waits until Bernstein's orchestrator, which goes on by itself when `bernstein run` returns, has
#   merged its last agents' work and ended; or it is gone and nothing started it again; or
#   ``until`` (time.monotonic) has passed. (Its own `--wait` stops its task server as soon as the
#   last task is reported, before that task's work is merged.)
def settle(project: Path, until: float) -> None:
    runtime = project / ".sdd" / "runtime"
    seen = time.monotonic()
    while time.monotonic() < until and not (runtime / ".finalized").exists():
        with contextlib.suppress(OSError, ValueError, IndexError):
            os.kill(int((runtime / "spawner.pid").read_text(encoding="utf-8").split()[0]), 0)
            seen = time.monotonic()
        if time.monotonic() - seen > GONE:
            return
        time.sleep(0.5)


# Ends every process of Bernstein's still running (its agents save nothing more).
def stop(project: Path) -> None:
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run([sys.executable, "-m", "bernstein", "stop", "--force"], cwd=project,
                       timeout=60, capture_output=True, check=False)


# Asks for the pull request of what was merged since ``base`` (``files``) by the done ones of ``rows``.
# Returns: {"sent", "text"} (haskap_bernstein_pull.ask).
def _pull(args, base: str, rows: list[dict], files: list[str], word: str) -> dict:
    done = [t for t in rows if t["status"] in DONE and t.get("merged", True) in (True, "part")]
    if not done or not files:
        return {"sent": False, "text": "nothing was merged, so there is no pull request to open"}
    say("asking you about the pull request")
    try:
        got = pull.ask(args.project, BRANCH, base, done, args.out, word)
    except Exception as exc:  # noqa: BLE001 - its work is in the working copy whatever went wrong here
        got = {"sent": False, "text": f"it could not be prepared ({exc})"}
    say(f"the pull request is open: {got['text']}" if got["sent"] else f"no pull request: {got['text']}")
    return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", type=Path, default=None)
    ap.add_argument("--plan", default="")
    ap.add_argument("--options", default="")
    ap.add_argument("--first", default="")
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--project", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--wait", type=int, default=28800)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--skills", type=Path, default=None)
    ap.add_argument("--terminal", action="store_true")
    ap.add_argument("--share", type=Path, default=None)
    ap.add_argument("--auto-pr", action="store_true")
    ap.add_argument("--meter", default="")
    ap.add_argument("--agent-program", action="append", default=[])
    args = ap.parse_args(argv)

    # (No program it starts is given what asks for the pull request.)
    word = os.environ.pop("HASKAP_BERNSTEIN_PULL", "")
    os.environ.update(dict.fromkeys(KEYS, "haskap-gives-the-agent-its-own"))
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.terminal:
        say("preparing the project")
    base = prepare(args.workspace, args.project, resume=args.resume, skills=args.skills)
    before = unmerged.branches(args.project)
    # Past the run's limit of model requests every agent is ended, whoever started it.
    watch = limit_watch.Watch(args.meter, lambda: limit_watch.end(
        *(p for a in args.agent_program for p in limit_watch.running(a))))
    if args.share is not None:
        # (An agent in a sandbox of its own reports to the task server through it.)
        haskap_bernstein_port.serve(args.share, PORT)
    record: dict = {"agent": args.agent, "model": args.model, "tasks": [], "files": []}
    follow = Follow()
    status = 2
    try:
        if args.terminal:
            os.chdir(args.project)
            record["commands"] = command_prompt.prompt(
                "bernstein", [sys.executable, "-m", "bernstein"], hello=HELLO,
                first=shlex.split(args.first))
            follow.look()
        else:
            goal = args.task.read_text(encoding="utf-8").strip() if args.task else ""
            cmd = [sys.executable, "-m", "bernstein", "run",
                   *([args.plan] if args.plan else []), *(["--goal", goal] if goal else []),
                   "--cli", args.agent, "--model", args.model, "--port", str(PORT),
                   "--auto-approve", *shlex.split(args.options)]
            until = time.monotonic() + args.wait
            (args.project / ".sdd" / "runtime" / ".finalized").unlink(missing_ok=True)
            follow.start()
            # (Its own output with nobody to type: it never waits for a key.)
            record["exit"] = subprocess.run(cmd, cwd=args.project, check=False,
                                            stdin=subprocess.DEVNULL).returncode
            settle(args.project, until)
            follow.over.set()
            follow.join(15)
            follow.look()
    finally:
        rows = [t for t in ended(follow.tasks) if t["role"] != "manager"]
        record["tasks"] = rows
        record["planned"] = any(t.get("role") == "manager" for t in follow.tasks)
        if not args.terminal:
            say("putting what was merged in your working copy")
        stop(args.project)
        record["files"] = bring_back(args.project, base, args.work, args.workspace)
        try:
            own.look_at_both(args.project, BRANCH, base)
            lost = unmerged.put_by(args.project, BRANCH, base, before, follow.tasks, rows, args.out)
        except Exception as exc:  # noqa: BLE001 - what was merged is the person's whatever went wrong here
            lost = [f"It could not be seen whether all of its agents' work was merged ({exc!r})."]
        if (left := args.project / ".git" / own.LEFT).is_dir():
            shutil.copytree(left, args.out / own.LEFT, symlinks=True, dirs_exist_ok=True)
        record["told"] = [*lost, *own.told(args.project)]
        for sentence in record["told"]:
            say(sentence)
        retro = args.project / ".sdd" / "runtime" / "retrospective.md"
        if retro.is_file():
            shutil.copyfile(retro, args.out / "retrospective.md")
        if watch.hit.is_set():
            record["why"] = watch.why
        watch.close()
        done = sum(t["status"] in DONE and t.get("merged", True) in (True, "part") for t in rows)
        if args.terminal or (done and "why" not in record):
            status = 0
        elif "why" not in record:
            record["why"] = ("it ended with no task" if not rows else "no work of its tasks is in your project"
                             if any(t["status"] in DONE for t in rows) else "none of its tasks was done"
                             + "".join(f"; {t['title']}: {t['summary'][:200]}" for t in rows
                                       if t["summary"])[:600])
        if (args.auto_pr or pull.typed(record.get("commands") or [])) and status == 0:
            record["pull_request"] = _pull(args, base, rows, record["files"], word)
        for t in rows:
            del t["description"]
        (args.out / "orchestration.json").write_text(json.dumps(record, indent=1) + "\n",
                                                     encoding="utf-8")
    if not args.terminal:
        whole = sum(t["status"] in DONE and t.get("merged", True) is True for t in rows)
        say(f"ended: {whole} of {len(rows)} tasks done and merged, {len(record['files'])} files changed")
    time.sleep(0.2)
    return status


if __name__ == "__main__":
    sys.exit(main())
