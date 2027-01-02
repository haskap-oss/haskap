# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_build.py
# Purpose: Ralph Orchestrator, unmodified, in the working copy (writable), in one of its three
#   ways: "build" runs its loop once on the task (`ralph run`), with the project's own ralph.yml
#   and hats, a hat collection the task names, or one of its built-in ones (code-assist by
#   default: a Planner that writes the plan and a task queue of milestones, a Builder that
#   builds each test-first, a Fresh-Eyes Critic that reviews each and advances the queue, a
#   Finalizer that checks the whole request); "terminal" takes its commands from the person one
#   after another in the run's terminal (run with its live screen, plan, code-task, loops,
#   hooks, bot, ...); "web" opens its dashboard in the run's live preview (haskap_ralph_web.py).
#   Ralph is always started through haskap_ralph.py, which keeps its agents this run's and its
#   own commands checked.
#   Ralph keeps its state (plan, progress, task queue, memories, events) in the working copy's
#   .ralph folder. A project's own .ralph (its hats, specs, notes) is used as it is; the state
#   of the last run is laid beside it when the task says to go on; and once this ends the state
#   is moved out into the folder Haskap keeps for the project, the project's own files staying
#   as Ralph left them, so the change is only the work. A run stopped before that is put right by
#   the next one. Its plan and progress become the report (OUT/report.md), its iterations
#   OUT/loop.json.
#   What a hat asks the person (Ralph's human.interact, its "web" way of asking: a file in
#   .ralph/api) is asked on the run's page; their answer goes back the same way.
# Used by: adapters/ralph_orchestrator_adapter/runner.py (run inside the entry's jail with
#   the system Python: python3 -I haskap_ralph_build.py ...).
#
# Exit codes: 0 the loop ended as complete (or the terminal or the page was closed); 2 it ended
# without completing; 1 anything else. Its record (Ralph's exit status, why it failed) is RECORD.

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path

# Haskap's in-jail helpers, beside every adapter's own.
sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))
sys.path.append(str(Path(__file__).resolve().parent))
import haskap_ralph
import haskap_ralph_state
import limit_watch

# The hat collection of a task that names none, in a project with no hats of its own.
HATS = "builtin:code-assist"
# The longest question Haskap shows (harness.entries.ask_person: MAX_QUESTION).
MAX_QUESTION = 4000


# Returns: What each of this run's iterations reported (its hat's backend, model requests, tokens), and whether its loop
#   published its completion (one of ``ends``), from Ralph's files of events past their lengths as it began (``had``).
def iterations(ralph_dir: Path, had: dict[str, int], ends: Collection[str] = haskap_ralph_state.ENDS) -> tuple[list[dict], bool]:
    rows, done = [], False
    for events in sorted(ralph_dir.glob("events-*.jsonl")):
        with open(events, "rb") as f:
            f.seek(had.get(events.name, 0))
            new = f.read().decode("utf-8", "replace")
        for line in new.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            if isinstance(e.get("topic"), str) and e["topic"] in ends:
                done = True     # (its record; Ralph's exit status 0 is what decides)
            if e.get("topic") != "iteration.summary":
                continue
            try:
                p = json.loads(e.get("payload") or "{}")
            except (ValueError, TypeError):
                continue
            rows.append({"iteration": e.get("iteration"), "backend": p.get("backend"),
                         **{k: p[k] for k in ("hat", "num_turns", "input_tokens",
                                              "output_tokens", "duration_ms") if k in p}})
    return rows, done


# Returns: What the loop that Ralph's arguments ``argv`` start in ``folder`` ends on, as Ralph finds it: its option, the word at
#   the top of its configuration, that of its hat collection, the configuration's own, else Ralph's; and what gives it up.
def closing(argv: list[str], settings: dict, folder: Path) -> tuple[str, str]:
    config: dict = {}
    with contextlib.suppress(haskap_ralph.Bad):
        config = haskap_ralph.resolve(argv, settings, folder, set())[1] or {}
    loop = config.get("event_loop")
    loop = loop if isinstance(loop, dict) else {}
    hats, word = haskap_ralph.split(argv)[2], ""
    for at, w in enumerate(argv):
        flag, sep, value = w.partition("=")
        if flag == "--completion-promise":
            word = value if sep else argv[min(at + 1, len(argv) - 1)]
    if hats.startswith("builtin:"):
        name = hats.removeprefix("builtin:")
        loop = {**loop, "completion_promise": haskap_ralph_state.BUILT_IN.get(name, haskap_ralph_state.COMPLETE)}
    return (str(word or config.get("completion_promise") or loop.get("completion_promise") or haskap_ralph_state.COMPLETE),
            str(loop.get("cancellation_promise") or ""))


# Returns: How long each file of events in ``ralph_dir`` is.
def lengths(ralph_dir: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in ralph_dir.glob("events*.jsonl") if p.is_file()}


# Leaves in the files of events ``laid`` in ``ralph_dir``, which an earlier run left, the steps its agents reported alone. Ralph
#   takes up what was reported after its last loop ended: that the work is done or given up (``ends``, as its configuration calls
#   it) would end this loop by a word that was said of another state of the project, and one of a person's would be no person's.
def only_steps(ralph_dir: Path, laid: list[str], ends: set[str]) -> None:
    for name in laid:
        path, new = ralph_dir / name, ralph_dir / f"{name}.haskap"
        with open(path, "rb") as src, open(new, "wb") as out:
            for line in src:
                try:
                    topic = json.loads(line)["topic"]
                except (ValueError, LookupError, TypeError, RecursionError):
                    continue
                if isinstance(topic, str) and topic not in ends and not topic.startswith("human."):
                    out.write(line.rstrip(b"\r\n") + b"\n")
        os.replace(new, path)


# Prints each line Ralph writes to ``log`` as one of its hats begins (" ITERATION 2 | ... builder
# | ..."), as it comes, until ``ended`` is set, so the run's graph follows its hats.
def say_iterations(log: Path, ended: threading.Event) -> None:
    rest = ""
    with open(log, encoding="utf-8", errors="replace") as f:
        while True:
            last = ended.wait(0.5)
            *lines, rest = (rest + f.read()).split("\n")
            for line in lines:
                if line.startswith(" ITERATION "):
                    print(line.strip(), flush=True)
            if last:
                return


# Returns: The report: Ralph's own plan and progress files (each spec folder's plan.md,
#   progress.md and context.md), else a note that it left none.
def report_text(ralph_dir: Path, task: str, title: str = "Build in milestones") -> str:
    parts = [f"# {title}", "", *(("What was asked:", "", task.strip(), "") if task.strip() else ())]
    head = len(parts)
    for spec in sorted((ralph_dir / "specs").glob("*")) if (ralph_dir / "specs").is_dir() \
            else []:
        for name in ("plan.md", "progress.md"):
            p = spec / name
            if p.is_file():
                parts += [f"## {spec.name}: {name}", "",
                          p.read_text(encoding="utf-8", errors="replace").strip(), ""]
    if len(parts) == head:
        parts += ["_Ralph left no plan or progress file._", ""]
    return "\n".join(parts) + "\n"


# Returns: Every file (or link) in folder ``top``, relative to it.
def _files(top: Path) -> list[Path]:
    return [Path(d, n).relative_to(top) for d, dirs, names in os.walk(top)
            for n in (*names, *(x for x in dirs if Path(d, x).is_symlink()))]


# Puts ``a`` (a file or a link) at ``b``, making its folder.
def _put(a: Path, b: Path) -> None:
    b.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(b):
        b.unlink()
    shutil.copy2(a, b, follow_symlinks=False)


# The working copy's .ralph folder (``own``) while Ralph works in it, and the state kept of it
# in ``kept`` (this run's folder of those Haskap keeps for the project) between runs.
class State:

    # Its note of what of .ralph is the project's own while Ralph works there, beside the kept state, never in the working
    # copy, where a project could bring one: a run on this working copy (``mark``) that was stopped left it.
    NOTE = "open.json"

    def __init__(self, workspace: Path, kept: Path, mark: str) -> None:
        self.own, self.kept, self.mark = workspace / ".ralph", kept / "ralph", mark
        self.note, self.words = kept / self.NOTE, kept / haskap_ralph_state.WORDS
        # The files of events of an earlier run that it laid there.
        self.events: list[str] = []

    # Returns: What the note says is the project's own, None when Ralph's state is not in this working copy.
    def _mine(self) -> list[Path] | None:
        try:
            doc = json.loads(self.note.read_text(encoding="utf-8"))
            return [Path(p) for p in doc["mine"]] if doc["of"] == self.mark else None
        except (OSError, ValueError, LookupError, TypeError):
            return None

    # Writes the note: ``mine`` is the project's own, and ``ends`` what a loop here ends on, so that an agent's saying so is taken
    #   for no work of its (../kept_by_project.py). (Whole or not at all: a run can be stopped at any moment.)
    def noted(self, mine: list[Path] | None = None, ends: Collection[str] = ()) -> None:
        if (mine := self._mine() if mine is None else mine) is None:
            return
        new = self.note.with_name(f"{self.NOTE}.new")
        new.write_text(json.dumps({"of": self.mark, "mine": [p.as_posix() for p in mine], "ends": sorted(ends)}), encoding="utf-8")
        os.replace(new, self.note)

    # Keeps what the note says a loop ends on beside the state that holds its events, with the words kept there.
    def _keep_words(self) -> None:
        said: set[str] = set()
        for path in (self.words, self.note):
            with contextlib.suppress(OSError, ValueError, LookupError, TypeError):
                doc = json.loads(path.read_text(encoding="utf-8"))
                said |= {w for w in (doc["ends"] if path == self.note else doc) if isinstance(w, str)}
        if said:
            self.words.write_text(json.dumps(sorted(said)), encoding="utf-8")

    # Makes .ralph ready for Ralph: a run that was stopped is put away first, its record of the work alone, as of every
    # earlier run; the kept state is laid beside the project's own files when ``resume``. Returns: whether there was any.
    def open(self, resume: bool) -> bool:
        if self.own.is_symlink():
            raise ValueError("the working copy's .ralph is a link; Ralph's state is not kept "
                             "through one")
        if self.close():
            haskap_ralph_state.only_data(self.kept)
        for at in (self.own, *((self.kept,) if resume else ())):
            haskap_ralph_state.readable(at)
        mine = _files(self.own) if self.own.is_dir() else []
        self.noted(mine)
        self.own.mkdir(exist_ok=True)
        found = self.kept.is_dir()
        if resume and found:
            for rel in set(_files(self.kept)) - set(mine):
                _put(self.kept / rel, self.own / rel)
                if rel.match("events*.jsonl") and len(rel.parts) == 1 and (self.own / rel).is_file():
                    self.events.append(rel.name)
            # (`ralph run --continue` refuses to start without its scratchpad, which hats need not have written.)
            pad = self.own / "agent" / "scratchpad.md"
            if not os.path.lexists(pad):
                pad.parent.mkdir(parents=True, exist_ok=True)
                pad.touch()
        return resume and found

    # Moves Ralph's state, if it is in the working copy, out of it and leaves the project's own files there.
    # Returns: whether it was.
    def close(self) -> bool:
        mine, moved = self._mine(), False
        if mine is None:
            self.note.unlink(missing_ok=True)
            return False
        if self.own.is_symlink():
            self.own.unlink()
        elif self.own.is_dir():
            # (Both: what stayed of the last state would have this one put in it, not in its place.)
            for at in (self.own, self.kept):
                haskap_ralph_state.readable(at)
            shutil.rmtree(self.kept, ignore_errors=True)
            shutil.move(str(self.own), str(self.kept))
            moved = True
            # (Which of it is the project's own, so that it is not taken for work of Ralph's: ../kept_by_project.py.)
            (self.kept.parent / "project-files.json").write_text(json.dumps([p.as_posix() for p in mine]), encoding="utf-8")
            self._keep_words()
            for rel in mine:
                if os.path.lexists(self.kept / rel):
                    _put(self.kept / rel, self.own / rel)
        self.note.unlink(missing_ok=True)
        return moved


# Returns: What Ralph's question ``doc`` (its robot-question.json) asks, and the choices it gives.
def question_of(doc: dict) -> tuple[str, list[str]]:
    text, more, choices = str(doc.get("payload") or ""), doc.get("payload_json"), []
    if isinstance(more, dict):
        text = str(more.get("question") or more.get("message") or more.get("text") or text)
        given = more.get("options") or more.get("choices")
        if isinstance(given, list):
            choices = [str(c.get("label") if isinstance(c, dict) else c)[:200] for c in given][:8]
    return text.strip()[:MAX_QUESTION] or "Ralph asks for your word to go on.", choices


# Asks the person on the run's page what Ralph's hats ask in ``api`` (.ralph/api), one question
# at a time, and writes each answer where Ralph reads it, until ``ended``.
def answer_questions(api: Path, ended: threading.Event) -> None:
    import haskap_ask_mcp

    seen: set[str] = set()
    while not ended.wait(0.3):
        try:
            doc = json.loads((api / "robot-question.json").read_text(encoding="utf-8"))
            token = str(doc["response_token"])
        except (OSError, ValueError, LookupError, TypeError):
            continue
        if token in seen:
            continue
        seen.add(token)
        text, choices = question_of(doc)
        got = haskap_ask_mcp.ask(text, choices or None)
        said = str(got.get("answer") or "") if got.get("answered") else (
            "No answer came from the person. Go on with what you can do without it, and say in "
            "your report what is still theirs to decide.")
        new = api / "robot-response.json.haskap"
        with contextlib.suppress(OSError):
            new.write_text(json.dumps({
                "id": doc.get("id"), "loop_id": doc.get("loop_id"), "response_token": token,
                "response": said, "timestamp": datetime.now(UTC).isoformat()}), encoding="utf-8")
            os.replace(new, api / "robot-response.json")


# Has Ralph's bot know whom it writes to: the first person allowed (a private chat's number is
# its person's), as it learns it from their first message otherwise.
def know_chat(own: Path, allowed: set[str]) -> None:
    path = own / "telegram-state.json"
    who = next((a for a in sorted(allowed) if a.isdigit()), "")
    if who and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"chat_id": int(who), "last_seen": None}), encoding="utf-8")


# Runs `ralph run` once on the task. Returns: this program's exit status.
def build(args, front: list[str], record: dict, env: dict, state: State) -> int:
    settings = json.loads(args.settings.read_text(encoding="utf-8"))
    task = args.task.read_text(encoding="utf-8")
    prompt = args.scratch / "PROMPT.md"
    prompt.write_text(task.strip() + "\n", encoding="utf-8")
    hats = args.hats
    if not hats:
        # The project's own hats, where its configuration has some.
        path = args.workspace / (args.config or "ralph.yml")
        own = haskap_ralph.read(path) if path.is_file() else {}
        hats = "" if own.get("hats") else HATS
    record["hats"] = hats or "the project's own"
    log = args.record.with_name("ralph.log")
    more = shlex.split(args.options)
    words = [*front, "run", *(("-c", args.config) if args.config else ()),
             *(("-H", hats) if hats and hats != "none" else ()), "-a",
             *(("--max-iterations", str(args.max_iterations)) if args.max_iterations else ()),
             *(("--continue",) if record["resumed"] else ()), *more, "-P", str(prompt)]
    if "--" in more:
        at = words.index("--")
        words = [*words[:at], *words[-2:], *words[at:-2]]
    done, given_up = closing(words[len(front):], settings, args.workspace)
    args.ends = {done}
    state.noted(ends=args.ends)
    if args.laid:
        only_steps(args.workspace / ".ralph", args.laid, {haskap_ralph_state.COMPLETE, "loop.cancel", done, given_up})
        args.had = lengths(args.workspace / ".ralph")
    record["limit"] = args.max_iterations or settings["base"]["event_loop"]["max_iterations"]
    with open(log, "wb") as out:
        ended = threading.Event()
        teller = threading.Thread(target=say_iterations, args=(log, ended), daemon=True)
        teller.start()
        try:
            record["exit"], limited = limit_watch.run(
                words, args.meter, args.timeout, cwd=args.workspace, env=env,
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        finally:
            ended.set()
            teller.join(timeout=10)
    # Ralph's own exit status: 0 when its completion promise ended the loop.
    if record["exit"] == 0:
        return 0
    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    record["why"] = limited or (
        f"the loop ended without completing (Ralph exited with {record['exit']})"
        + (f": {' / '.join(tail)[:400]}" if tail else ""))
    return 2


# The terminal's window was closed.
class Closed(BaseException):
    pass


# Ends the terminal's commands when its window is closed (a signal's handler), once.
def closed(_number, _frame) -> None:
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)
    os.killpg(os.getpgrp(), signal.SIGTERM)
    raise Closed


# Takes Ralph's commands from the person until they leave.
def terminal(args, front: list[str], record: dict, env: dict, state: State) -> int:
    import command_prompt

    os.chdir(args.workspace)
    hello = ("Ralph's own commands, in your project. For example:\n"
             "  run -p 'what to build'    its loop, with its live screen (q leaves it)\n"
             "  plan 'an idea'            plan it with your agent; code-task 'a task' likewise\n"
             "  plan --teams 'an idea'    with a team of helper agents (Claude Code)\n"
             "  hats list, loops, events, init, tutorial, hooks validate\n"
             "help lists them all; exit ends the run.")
    first = shlex.split(args.options) or None
    # (Closed at the run's limit, or with its window: what was made is kept all the same.)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, closed)
    try:
        record["commands"] = command_prompt.prompt("ralph", front, hello=hello, first=first,
                                                   env=env)
    except Closed:
        time.sleep(1)       # (for what it had started to end)
        record["why"] = "its terminal was closed while it was open"
        return 1
    return 0


# Serves Ralph's dashboard until the run is stopped.
def web(args, front: list[str], record: dict, env: dict, state: State) -> int:
    import haskap_ralph_web

    os.environ.clear()
    os.environ.update(env, HASKAP_RALPH_NO_INPUT="1")     # (haskap_ralph.py: run)
    with open(args.record.with_name("ralph.log"), "wb") as log:
        status = haskap_ralph_web.serve(
            args.web, args.port, [*front, "mcp", "serve", "--workspace-root", str(args.workspace)],
            args.workspace, log,
            lambda: print("Ralph's dashboard is ready in the live preview", flush=True))
    record["why"] = f"Ralph's control plane ended (status {status})"
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("build", "terminal", "web"), default="build")
    ap.add_argument("--settings", required=True, type=Path)
    ap.add_argument("--task", type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--kept", required=True, type=Path)
    ap.add_argument("--mark", required=True)
    ap.add_argument("--stopped", type=Path)
    ap.add_argument("--scratch", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--record", required=True, type=Path)
    ap.add_argument("--max-iterations", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=3500)
    ap.add_argument("--meter", default="")
    ap.add_argument("--agent-program", action="append", default=[])
    ap.add_argument("--hats", default="")
    ap.add_argument("--config", default="")
    ap.add_argument("--options", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--web", type=Path)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--teams", type=Path)
    args = ap.parse_args(argv)
    sys.path.append(str(args.settings.parent))
    record: dict = {"exit": None, "mode": args.mode}
    status = 1
    ended = threading.Event()
    state, watch, helpers = State(args.workspace, args.kept, args.mark), None, None
    task = args.task.read_text(encoding="utf-8") if args.task else ""
    front = [sys.executable, "-I", str(Path(haskap_ralph.__file__)), str(args.settings), "--"]
    env = dict(os.environ)
    try:
        if args.stopped:
            State(args.workspace, args.stopped, args.mark).close()
        record["resumed"] = state.open(args.resume)
        args.laid, args.had = state.events, lengths(state.own)
        # (In its terminal and dashboard a loop can have any of Ralph's own hats, or the project's.)
        args.ends = haskap_ralph_state.ENDS
        if args.mode != "build":
            args.ends |= {closing(["run"], json.loads(args.settings.read_text(encoding="utf-8")), args.workspace)[0]}
            state.noted(ends=args.ends)
        allowed = {a.strip() for a in env.pop("HASKAP_RALPH_ALLOWED", "").split(",") if a.strip()}
        if allowed:
            import haskap_ralph_telegram

            env["RALPH_TELEGRAM_API_URL"], _server = haskap_ralph_telegram.start(allowed)
            know_chat(state.own, allowed)
        threading.Thread(target=answer_questions, args=(state.own / "api", ended),
                         daemon=True).start()
        if args.teams:
            import haskap_ralph_team

            helpers = threading.Thread(daemon=True, args=(ended,), target=haskap_ralph_team.Team(
                args.teams, args.out).follow)
            helpers.start()
        if args.mode != "build" and args.meter:
            # (Its sessions are ended at the person's limit of model requests, and its terminal
            # closed, so what was made is kept before Haskap stops the run.)
            def stop() -> None:
                limit_watch.end(*(p for prog in args.agent_program
                                  for p in limit_watch.running(prog)))
                if args.mode == "terminal":
                    os.kill(os.getpid(), signal.SIGTERM)

            watch = limit_watch.Watch(args.meter, stop)
        try:
            status = {"build": build, "terminal": terminal, "web": web}[args.mode](
                args, front, record, env, state)
        finally:
            ended.set()
            if helpers is not None:
                helpers.join(30)
            state.close()
            if watch is not None:
                watch.close()
                if watch.hit.is_set():
                    record["why"], status = watch.why, 2
        rows, done = iterations(state.kept, args.had, args.ends) if state.kept.is_dir() else ([], False)
        record.update(iterations=rows, complete=done)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.md").write_text(report_text(
            state.kept, task, "Build in milestones" if args.mode == "build" else "Ralph's work"),
            encoding="utf-8")
        (args.out / "loop.json").write_text(json.dumps(
            {"hats": record.get("hats"), "ralph_exit": record["exit"], "complete": done,
             "iterations": rows, **({"commands": record["commands"]} if "commands" in record
                                    else {})}, indent=2), encoding="utf-8")
    except Exception as exc:    # noqa: BLE001 (said to the person as why it failed)
        record["why"], status = f"{type(exc).__name__}: {exc}"[:2000], 1
    finally:
        args.record.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps({k: record.get(k) for k in ("exit", "complete", "why") if k in record}))
    return status


if __name__ == "__main__":
    sys.exit(main())
