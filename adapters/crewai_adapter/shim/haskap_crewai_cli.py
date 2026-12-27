# adapters/crewai_adapter/shim/haskap_crewai_cli.py
# Purpose: Runs crewAI's own command line (unmodified crewai_cli, its pinned release) in this
#   process, on the project in the current folder, where haskap_crewai_run.world has put every
#   model on the run's connection. crewAI's commands start a project through uv ("uv run python
#   -c ...", "uv run run_crew", "uv sync"): here the project's environment is this one, its
#   packages installed by Haskap before the run (adapters/_shared/project_deps.py), so what they
#   would start through uv (or Poetry) runs in this process instead, and any other program they
#   start is started as they ask. The commands that work on a CrewAI AMP account need crewAI's own
#   sign-in, a token its project's code could read here, so they are answered with why not.
#
#   Also, as `python -m haskap_crewai_cli SETTINGS`, the terminal entry point: crewAI's commands
#   typed by the person one after another in the project's copy (`run` opens its screen, `chat`
#   talks with a crew, `memory` and `checkpoint` open theirs), the task's "command:" line first.
#   Each command runs in a process of its own (a fork), so each reads the project afresh.
# Used by: adapters/crewai_adapter/shim/haskap_crewai_run.py (a "command:" line);
#   adapters/crewai_adapter/runner.py (the terminal entry point), adapters/_shared/terminal.py.

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import traceback
from pathlib import Path

# The commands that need crewAI's own sign-in (crewai login), with the words that name one.
AMP = {"login", "logout", "deploy", "org", "triggers", "enterprise", "eval", "traces"}
AMP_PARTS = {"tool": {"publish", "install", "add", "setup"},
             "skill": {"publish", "install", "search"}}
# What of "deploy" works with no account.
LOCAL_PARTS = {"deploy": {"validate"}}
AMP_WHY = ("this crewAI command works on your CrewAI AMP account through crewAI's own sign-in, "
           "which is not given to a run: your project's code could read it here. Run it in your "
           "own terminal.")
PROMPT = "crewai> "


# Returns: Why ``args`` (a command of crewAI's) is not run here, "" when it is.
def refused(args: list[str]) -> str:
    name, part = args[0] if args else "run", args[1] if len(args) > 1 else ""
    if "--help" in args or part in LOCAL_PARTS.get(name, ()):
        return ""
    return AMP_WHY if name in AMP or part in AMP_PARTS.get(name, ()) else ""


# Runs ``f`` as a program of its own would run here.
# Returns: Its exit status.
def _status(f) -> int:
    try:
        f()
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0
        print(exc.code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 - what a program does with an error of its own
        traceback.print_exc()
        return 1
    return 0


# Runs the project's own script ``name`` (its pyproject.toml's [project.scripts]) with ``args``.
def _script(name: str, args: list[str]) -> None:
    import importlib

    from crewai_cli.kickoff_flow import (
        _prepare_project_import_path,
        _project_script_target,
    )

    target = _project_script_target(name)
    if not target or ":" not in target:
        raise SystemExit(f"the project's pyproject.toml names no script {name!r}")
    _prepare_project_import_path()
    module, _, function = target.partition(":")
    sys.argv = [name, *args]
    getattr(importlib.import_module(module), function)()


# Runs ``command`` (uv's or Poetry's, as crewAI writes it) in this process.
# Returns: Its exit status.
def _uv(command: list[str]) -> int:
    words = [str(w) for w in command[1:]]
    if words[:1] != ["run"]:
        print("Haskap installed your project's packages when this run began: name a new one in "
              "its pyproject.toml, then start another run.")
        return 0
    words = [w for w in words[1:] if w != "--no-sync"]
    if words[:2] == ["python", "-c"]:
        return _status(lambda: exec(  # noqa: S102 - the code crewAI runs a project with
            compile(words[2], "<crewai>", "exec"), {"__name__": "__main__"}))
    if words[:1] == ["crewai"]:
        # (What crewAI reads to know that it runs in the project's environment.)
        os.environ["UV_RUN_RECURSION_DEPTH"] = "1"
        return _status(lambda: _click(words[1:]))
    return _status(lambda: _script(words[0], words[1:]))


# Has what crewAI starts through uv or Poetry run in this process (_uv).
def in_process() -> None:
    start = subprocess.run

    def run(command, *args, **kw):
        if not (isinstance(command, (list, tuple)) and command
                and Path(str(command[0])).name in ("uv", "poetry")):
            return start(command, *args, **kw)
        was = dict(os.environ)
        # (What the caller adds for it: every value is a setting, never the run's grant, which
        # is not among a process's own variables.)
        for k, v in (kw.get("env") or {}).items():
            os.environ[k] = v
        code = _uv(list(command))
        for k in set(kw.get("env") or {}) - set(was):
            os.environ.pop(k, None)
        if code and kw.get("check"):
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code, "", "")

    subprocess.run = run


# Runs crewAI's command line on ``args``.
def _click(args: list[str]) -> None:
    from crewai_cli.cli import crewai

    crewai.main(args=args, prog_name="crewai")


# Runs crewAI's command ``args`` in this process. Returns: its exit status.
def cli(args: list[str]) -> int:
    why = refused(args)
    if why:
        print(why, file=sys.stderr)
        return 2
    in_process()
    return _status(lambda: _click(args))


# ---------------------------------------------------------------- the terminal

# Runs crewAI's command ``args`` in a process of its own, in the project with settings ``s``.
# Returns: its exit status.
def _forked(args: list[str], s: dict) -> int:
    import contextlib
    import termios

    sys.stdout.flush()
    was = None
    with contextlib.suppress(termios.error, OSError, ValueError):
        was = termios.tcgetattr(sys.stdin.fileno())
    pid = os.fork()
    if pid:
        while True:
            try:
                code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
                break
            except KeyboardInterrupt:
                pass        # The command's own to answer.
        # (A screen that ended badly leaves the terminal without echo.)
        if was is not None:
            with contextlib.suppress(termios.error, OSError, ValueError):
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, was)
        return code
    code = 1
    try:
        import haskap_crewai_run as run

        rec = run.Record()
        with run.world(s, rec, terminal=True):
            code = cli(args)
        events = sys.modules.get("crewai.events.event_bus")
        if events is not None:
            events.crewai_event_bus.flush(timeout=10)
        with open(s["calls"], "a", encoding="utf-8") as f:
            f.write(json.dumps({"command": " ".join(args), "status": code,
                                "calls": rec.calls}) + "\n")
    except BaseException:  # noqa: BLE001 - said on the terminal, as a program's would be
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)


# Returns: The next command the person types (its words), or None when they leave.
def _typed() -> list[str] | None:
    while True:
        try:
            line = input(PROMPT).strip()
        except EOFError:
            return None
        except KeyboardInterrupt:
            print()
            continue
        try:
            words = shlex.split(line)
        except ValueError as exc:
            print(f"not read: {exc}")
            continue
        words = words[1:] if words[:1] == ["crewai"] else words
        if words[:1] in (["exit"], ["quit"]):
            return None
        if words:
            return ["--help"] if words == ["help"] else words


# The terminal entry point: the project at settings ``argv[1]``.
def main(argv: list[str]) -> int:
    import contextlib

    import haskap_crewai_run as run

    with contextlib.suppress(ImportError):
        import readline  # noqa: F401 - the prompt's line editing and its history

    s = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    project, out = Path(s["project"]), Path(s["out"])
    storage = Path(s["storage"]) if s.get("storage") else None
    if storage is not None:
        run.restore(project, storage)
    s["served"] = run.serve_embedder(s)
    s["calls"] = str(Path(argv[1]).with_name("haskap-crewai-calls.jsonl"))
    os.chdir(project)
    before = run.snapshot(project)
    print("crewAI on your project. Type its commands as you would after `crewai`: run, chat, "
          "memory, checkpoint,\ntrain, test, replay, flow, create... `help` lists them, `exit` "
          "leaves.\n")
    ran: list[str] = []
    args: list[str] | None = list(s.get("command") or []) or None
    while args or (args := _typed()):
        ran.append(" ".join(args))
        _forked(args, s)
        if storage is not None:
            run.keep(project, storage)
        args = None
    made, left = run.keep_made(project, before, out)
    rows = []
    if Path(s["calls"]).is_file():
        rows = [json.loads(x) for x in Path(s["calls"]).read_text(encoding="utf-8").splitlines()]
    calls = {k: sum(r["calls"][k] for r in rows) for k in ("started", "completed", "failed")}
    (out / "run.json").write_text(json.dumps(
        {"kind": "terminal", "status": "completed", "error": "", "commands": ran, "made": made,
         "not_kept": left, "model_calls": calls}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.stdout.flush()
    status = main(sys.argv)
    sys.stdout.flush()
    os._exit(status)
