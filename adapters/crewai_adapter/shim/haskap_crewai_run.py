# adapters/crewai_adapter/shim/haskap_crewai_run.py
# Purpose: Runs one crewAI project (unmodified crewAI, its pinned release) headless through its own
#   library API, in the project's folder: a JSON crew (crewai.project.crew_loader.load_crew), a
#   Python crew (crewai.utilities.project_utils.get_crews, its own discovery), a declarative flow
#   (Flow.from_declaration), a Python flow (get_flows) or a standalone agent (load_agent_project),
#   then kickoff(inputs=...); a conversational flow or an agent may talk with the person instead
#   (converse), and a "command:" line runs one of crewAI's commands (run_command,
#   haskap_crewai_cli). Around it, through crewAI's own extension points only:
#   * every model is the run's connection's: crewAI's llm_overlay maps every LLM built from any
#     model name ("model:*") to its OpenAI-compatible client at Haskap's proxy
#     (HASKAP_CREWAI_MODEL, its hosted_vllm provider: VLLM_BASE_URL, VLLM_API_KEY, the run's
#     grant); a "models:" task line adds one model key per model it named, so a person's crew may
#     give its agents, its manager and its function-calling LLM different models, each a model the
#     run's connection serves (the grant's role models) and kept by the before-call hook;
#   * a before-call hook (crewai.hooks) gives each of those LLMs the model's context window and
#     the proxy's own wait;
#   * its default embedder is answered on loopback (haskap_crewai_embed), and its common web
#     tools go through Haskap's search (haskap_crewai_tools);
#   * a task with human_input, a flow's @human_feedback and flow.ask() ask the person through
#     Haskap (the run's ask socket); with no answer the run stops, it never answers for them;
#   * an event listener (crewai.events) keeps what happened: tasks, tools, delegations, model
#     calls.
#   * it says on its output as each of its steps begins, from the same events (say_steps): who
#     works, which tool, which coworker is asked; Haskap's live graph reads these lines
#     (manifest.yaml signals).
#   What it leaves in the outputs folder: the result (report.md or result.md), result.json for a
#   structured one, made/ (each file the crew wrote in its project, sorted by kind) and run.json.
# Used by: adapters/crewai_adapter/runner.py (`python -m haskap_crewai_run SETTINGS.json` in the
#   entry's jail, under its own Python, with Haskap's grant guard in the process);
#   adapters/crewai_adapter/shim/haskap_crewai_cli.py (world, restore, keep, snapshot, keep_made).
#
# Exit status: 0 with a result; 2 for a project or inputs it cannot run (said); 3 without a
# result; 4 when the person did not answer; 1 when crewAI failed.

from __future__ import annotations

import contextlib
import datetime
import json
import os
import shutil
import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

# The inputs a person's words can be given to, in order, when a crew or flow has one.
WORDS = ("topic", "request", "task", "question", "query", "prompt", "subject", "input",
         "message", "goal", "idea", "brief")
# What of the files a crew wrote is kept, by kind; the rest is named in the record.
KINDS = {"text": {".md", ".txt", ".html", ".htm", ".rst", ".py", ".js", ".ts", ".css", ".yaml",
                  ".yml", ".toml", ".xml", ".sql", ".sh", ".csv", ".tsv", ".log", ""},
         "images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"},
         "pdf": {".pdf"}, "data": {".json"}}
SKIPPED = {".git", ".venv", "venv", "__pycache__", "node_modules", ".crewai"}
MAX_ROWS = 5000
# The longest question Haskap asks a person (harness.entries.ask_person.MAX_QUESTION).
MAX_QUESTION = 4000
# The choice that ends a chat asked on the run's page.
END_CHAT = "End the chat"


class Refused(Exception):
    """A project or input this entry cannot run, said in plain words."""


# Not an Exception: crewAI tries a step again on those, which would ask the person again.
class NoAnswer(BaseException):
    """The person did not answer a question the crew asked them."""


# ---------------------------------------------------------------- what happened

class Record:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: list[dict] = []
        self.calls = {"started": 0, "completed": 0, "failed": 0}
        self.dropped = 0

    def add(self, **row) -> None:
        with self.lock:
            if len(self.rows) >= MAX_ROWS:
                self.dropped += 1
            else:
                self.rows.append(row)

    def count(self, what: str) -> None:
        with self.lock:
            self.calls[what] += 1


def _short(v, n: int = 300) -> str:
    return " ".join(str(v or "").split())[:n]


# Registers the listener that fills ``rec`` (crewAI's own event bus).
def listen(rec: Record) -> None:
    from crewai.events import BaseEventListener
    from crewai.events.types import llm_events as le
    from crewai.events.types import task_events as te
    from crewai.events.types import tool_usage_events as tu

    class Listener(BaseEventListener):
        def setup_listeners(self, bus):
            @bus.on(te.TaskStartedEvent)
            def _started(_source, e):
                t = e.task
                rec.add(what="task started", task=_short(getattr(t, "name", "") or
                                                         getattr(t, "description", ""), 120),
                        agent=_short(getattr(getattr(t, "agent", None), "role", ""), 120))

            @bus.on(te.TaskCompletedEvent)
            def _done(_source, e):
                t = e.task
                rec.add(what="task completed", task=_short(getattr(t, "name", "") or
                                                           getattr(t, "description", ""), 120),
                        agent=_short(getattr(e.output, "agent", ""), 120))

            @bus.on(te.TaskFailedEvent)
            def _failed(_source, e):
                rec.add(what="task failed", error=_short(e.error))

            @bus.on(tu.ToolUsageStartedEvent)
            def _tool(_source, e):
                args = e.tool_args if isinstance(e.tool_args, dict) else {}
                to = args.get("coworker") or args.get("co_worker")
                row = {"what": "handed to a coworker" if to else "tool",
                       "agent": _short(e.agent_role, 120), "tool": _short(e.tool_name, 80)}
                if to:
                    row.update(to=_short(to, 120),
                               work=_short(args.get("task") or args.get("question")))
                rec.add(**row)

            @bus.on(tu.ToolUsageErrorEvent)
            def _tool_error(_source, e):
                rec.add(what="tool failed", agent=_short(e.agent_role, 120),
                        tool=_short(e.tool_name, 80), error=_short(e.error))

            @bus.on(le.LLMCallStartedEvent)
            def _call(_source, _e):
                rec.count("started")

            @bus.on(le.LLMCallCompletedEvent)
            def _answered(_source, _e):
                rec.count("completed")

            @bus.on(le.LLMCallFailedEvent)
            def _unanswered(_source, e):
                rec.count("failed")
                rec.add(what="model request failed", error=_short(e.error))

    globals()["_LISTENER"] = Listener()


# ---------------------------------------------------------------- what it says as it works

# Says ``line`` on its output, at once: which of its steps begins.
def say(line: str) -> None:
    print(f"crewAI: {line}", flush=True)


# The line each event of crewAI's bus gives, one at a time as it happens. While a coworker answers
# for an agent (never its manager, who hands out every task so), the asking step is still the one at
# work: the coworker's own requests give no line.
class Lines:
    MANAGER = "Crew Manager"

    def __init__(self) -> None:
        self.asked = 0
        self.last = ""

    # Returns: The line for event ``e``, "" for one that begins no step or repeats the last line.
    def line_of(self, e) -> str:
        what, role = getattr(e, "type", ""), _short(getattr(e, "agent_role", ""), 100)
        line = ""
        if what == "llm_call_started" and role and not self.asked:
            line = f"{role} is working"
        elif what == "method_execution_started":
            line = f"flow step {_short(e.method_name, 100)}"
        elif what == "knowledge_search_query_started" and not self.asked:
            line = f"{role or 'An agent'} looks in your documents"
        elif what in ("tool_usage_started", "tool_usage_finished", "tool_usage_error"):
            args = e.tool_args if isinstance(e.tool_args, dict) else {}
            to = _short(args.get("coworker") or args.get("co_worker"), 100)
            if to and role != self.MANAGER:
                self.asked = max(0, self.asked + (1 if what == "tool_usage_started" else -1))
            if what == "tool_usage_started" and to and role != self.MANAGER:
                line = f"{role or 'An agent'} asks a coworker, {to}"
            elif what == "tool_usage_started" and not to and not self.asked:
                line = f"{role or 'An agent'} uses {_short(e.tool_name, 80)}"
        if not line or line == self.last:
            return ""
        self.last = line
        return line


# Has crewAI say who works, on what, as its events are made (before its own handlers' threads, so in
#   their order), and when a crew's tasks begin.
def say_steps() -> None:
    from crewai.crew import Crew
    from crewai.events.event_bus import CrewAIEventsBus

    lines, lock = Lines(), threading.Lock()
    emit, begin = CrewAIEventsBus.emit, Crew._execute_tasks

    # An event, said and then given to its handlers as before.
    def told(self, source, event):
        with lock:
            line = lines.line_of(event)
            if line:
                say(line)
        return emit(self, source, event)

    # A crew's tasks begin (its planner, when it has one, is done).
    def tasks(self, *args, **kwargs):
        say("the crew's tasks begin")
        return begin(self, *args, **kwargs)

    CrewAIEventsBus.emit, Crew._execute_tasks = told, tasks


# ---------------------------------------------------------------- asking the person

# Returns: The person's answer to ``question``.
# Errors: NoAnswer saying why there is none.
def ask(question: str, choices=None) -> str:
    sys.path.append(os.environ.get("HASKAP_SHARED", ""))
    import haskap_ask_mcp

    say("asking you")
    got = haskap_ask_mcp.ask(question[:MAX_QUESTION], list(choices or ()), True)
    if not got.get("answered"):
        raise NoAnswer(str(got.get("why") or "no answer came"))
    return str(got.get("answer") or "")


def ask_the_person_instead_of_the_terminal() -> None:
    from crewai.core.providers import human_input as hi
    from crewai.flow.flow_config import flow_config

    # What the model answered last: the result a task's feedback is asked about (its first
    # answer, then each one its feedback brought; crewAI runs those turns in threads of its own).
    last = SimpleNamespace(text="")

    def answered(context):
        if isinstance(context.response, str) and context.response.strip():
            last.text = context.response

    from crewai.hooks import register_after_llm_call_hook

    register_after_llm_call_hook(answered)

    class Person(hi.SyncHumanInputProvider):
        def handle_feedback(self, formatted_answer, context):
            last.text = self._get_output_string(formatted_answer)
            return super().handle_feedback(formatted_answer, context)

        def _prompt_input(self, crew):
            text = ask("A task of this crew asks for your feedback on its result:\n\n"
                       + str(getattr(last, "text", "")), ["Accept it as it is"])
            return "" if text.strip() == "Accept it as it is" else text

        async def handle_feedback_async(self, formatted_answer, context):
            last.text = self._get_output_string(formatted_answer)
            return await super().handle_feedback_async(formatted_answer, context)

        async def _prompt_input_async(self, crew):
            import asyncio

            text = await asyncio.to_thread(self._prompt_input, crew)
            return text

    class FlowPerson:
        def request_feedback(self, context, flow):
            return ask(f"{context.message}\n\n{context.method_output}",
                       list(getattr(context, "emit", None) or ()))

        def request_input(self, message, flow, metadata=None):
            return ask(str(message))

    hi.set_provider(Person())
    flow_config.hitl_provider = FlowPerson()
    flow_config.input_provider = FlowPerson()


# ---------------------------------------------------------------- the model

# Gives each LLM of the run, before its first request, a model at the proxy (whatever class or
# endpoint a project gave it), the model's context window, the proxy's own wait and the transport
# that makes its structured answers hold on every connection (haskap_crewai_model): each its own
# field, its client then made again with them. The model is the run's own, except that a role the
# task listed in "models:" (an agent's, the manager's or the function-calling LLM's) keeps its own
# name (``allowed``), which the grant's role models stand for; a model a crew names that the task
# did not list is sent on the run's own model.
def tune_models(window: int, wait: float, allowed: list[str]) -> None:
    import haskap_crewai_model
    from crewai.hooks import register_before_llm_call_hook
    from crewai.llms.providers.openai.completion import OpenAICompletion

    run_model = os.environ["HASKAP_CREWAI_MODEL"].split("/", 1)[1]
    allow = {run_model, *allowed}
    done: set[int] = set()
    keep: list = []

    def hook(context):
        llm = context.llm
        if llm is None or id(llm) in done:
            return
        done.add(id(llm))
        keep.append(llm)
        if window and hasattr(llm, "context_window_size"):
            llm.context_window_size = window
        if isinstance(llm, OpenAICompletion):
            # Every LLM asks a model at the proxy: a model a role the task named kept as itself,
            # and the run's own model for anything else (one a project built with its own endpoint
            # and OpenAI's class, or a model the task did not list).
            current = llm.model or ""
            bare = current.split("/", 1)[1] if "/" in current else current
            llm.model = bare if bare in allow else run_model
            llm.base_url, llm.api_base = os.environ["VLLM_BASE_URL"], None
            llm.api_key, llm.api = os.environ["VLLM_API_KEY"], "completions"
            if not llm.timeout:
                llm.timeout = wait or None
            if llm.interceptor is None:
                llm.interceptor = haskap_crewai_model.Structured(wait)
            llm._client = llm._async_client = None
        return

    register_before_llm_call_hook(hook)


# ---------------------------------------------------------------- the project

# Returns: (what it is, its crew, flow or agent, its own default inputs) for the project in the
#   current folder, found the way crewAI's own command line finds it; ``named``: the class of
#   the flow meant, where its files hold several.
# Errors: Refused when there is none, or it cannot be loaded.
def load(named: str = "") -> tuple[str, object, dict]:
    from crewai_core.project import (
        ProjectDefinitionError,
        configured_project_definition,
        get_crewai_project_config,
        read_toml,
    )

    config: dict = {}
    if Path("pyproject.toml").is_file():
        try:
            toml = read_toml()
        except Exception as exc:  # noqa: BLE001 - whatever its reader raises for a bad file
            raise Refused(f"its pyproject.toml cannot be read: {exc}") from None
        config = get_crewai_project_config(toml)
    kind = config.get("type")
    if kind == "agent":
        from crewai.project import load_agent_project

        try:
            return "agent", load_agent_project(), {}
        except (ProjectDefinitionError, ValueError, ImportError) as exc:
            raise Refused(f"its agent cannot be loaded: {exc}") from None
    try:
        crew_file = configured_project_definition("crew") if kind == "crew" else None
        flow_file = configured_project_definition("flow") if kind == "flow" else None
    except ProjectDefinitionError as exc:
        raise Refused(str(exc)) from None
    if flow_file is None and kind != "flow" and crew_file is None:
        from crewai.project.json_loader import find_crew_json_file

        crew_file = find_crew_json_file(".")
    if crew_file is not None:
        from crewai.project.crew_loader import load_crew

        crew, defaults = load_crew(Path(crew_file))
        return "crew", crew, dict(defaults or {})
    if flow_file is not None:
        from crewai.flow.flow import Flow

        return "flow", Flow.from_declaration(path=Path(flow_file)), {}
    from crewai.utilities.project_utils import get_crews, get_flows

    if kind != "crew":
        flows = {type(f).__name__: f for f in get_flows()
                 if type(f).__module__ == "flow_module"}
        if named and named not in flows:
            raise Refused(f"it has no flow {named!r}"
                          + (" (it has " + ", ".join(sorted(flows)) + ")" if flows else ""))
        if len(flows) > 1 and not named:
            raise Refused("it has more than one flow: say which with a first line like \"flow: "
                          + min(flows) + "\" (it has " + ", ".join(sorted(flows)) + ")")
        if flows:
            return "flow", flows[named] if named else next(iter(flows.values())), {}
    if kind != "flow":
        crews = get_crews()
        if crews:
            return "crew", crews[0], {}
    raise Refused("no crewAI crew or flow was found here: it needs a crew.jsonc, a crew.py with "
                  "a crew, a main.py with a flow, or a pyproject.toml whose [tool.crewai] names "
                  "a definition (what its own loader said is in the run's log)")


# Returns: The inputs for a crew: the given ones over its defaults; the person's words for its
#   one missing placeholder, or for those whose name is one of WORDS; dates for the usual date
#   placeholders.
# Errors: Refused naming the placeholders still missing.
def crew_inputs(crew, defaults: dict, given: dict, words: str) -> dict:
    from crewai_cli.run_crew import _missing_input_names

    out = {**defaults, **given}
    today = datetime.date.today()
    for name, value in (("current_year", str(today.year)), ("year", str(today.year)),
                        ("current_date", today.isoformat()), ("date", today.isoformat()),
                        ("today", today.isoformat())):
        if name in _missing_input_names(crew, out):
            out[name] = value
    missing = _missing_input_names(crew, out)
    if words and len(missing) == 1:
        out[missing[0]] = words
    elif words:
        for name in missing:
            if name in WORDS:
                out[name] = words
        # With nothing missing, words replace the default of the crew's own subject.
        if not missing:
            for name in WORDS:
                if name in defaults and name not in given:
                    out[name] = words
                    break
    missing = _missing_input_names(crew, out)
    if missing:
        raise Refused("it needs " + ", ".join(missing) + ": give them in the task as JSON, like "
                      + json.dumps(dict.fromkeys(missing, "...")))
    return out


# Returns: Whether ``flow`` is a conversational one (it takes messages, not inputs).
def conversational(flow) -> bool:
    definition = getattr(flow, "_definition", None)
    return bool(getattr(getattr(definition, "conversational", None), "enabled", False)
                or getattr(type(flow), "conversational", False) is True)


# Returns: The kickoff argument that gives ``files`` (paths in the project) with the task,
#   crewAI's own input files, each named after itself; none for no files.
def attached(files: list[str]) -> dict:
    if not files:
        return {}
    from crewai_files import File

    out: dict = {}
    for name in files:
        stem = "".join(c if c.isalnum() else "_" for c in Path(name).stem) or "file"
        while stem in out:
            stem += "_2"
        out[stem] = File(source=str(Path(name).resolve()))
    return {"input_files": out}


# A standalone agent's kickoff on ``message`` with the project's ``files``. crewAI shows an agent
#   a picture or another kind its model takes, and drops the rest; a crew's agents read those
#   with its read_file tool, so an agent alone is given that tool too.
def agent_with_files(agent, message, files: list[str]):
    given = attached(files)
    if given and isinstance(message, str):
        from crewai.tools.agent_tools.read_file_tool import ReadFileTool

        reader = ReadFileTool()
        reader.set_files(given["input_files"])
        agent.tools = [*(agent.tools or []), reader]
        message += "\n\nYou are given these files (read_file reads one): " + ", ".join(
            given["input_files"])
    return agent.kickoff(message, **given)


# Talks with ``thing`` (a conversational flow or a standalone agent) through its own chat():
#   the first message is ``words``; with ``on``, each next one is asked of the person on the
#   run's page, until they end the chat or give no answer.
# Returns: The conversation, as Markdown (its one answer alone when there is one).
def converse(thing, words: str, on: bool) -> str:
    said: list[tuple[str, str]] = []
    waiting = [words]

    def next_message(_prompt: str) -> str:
        if waiting:
            said.append(("You", waiting.pop()))
            return said[-1][1]
        if not on:
            raise EOFError
        try:
            text = ask((said[-1][1] if said else "What do you want to say?"), [END_CHAT])
        except NoAnswer:
            raise EOFError from None
        if text.strip() == END_CHAT:
            raise EOFError
        said.append(("You", text))
        return text

    def answer(text: str) -> None:
        if str(text).strip():
            said.append(("Assistant", str(text).strip()))

    if not words and not on:
        raise Refused("it takes a message: write it in the task")
    if not words:
        waiting.clear()
    # (exit and quit are words like any other here: END_CHAT ends it.)
    thing.chat(input_fn=next_message, output_fn=answer, assistant_prefix="", exit_commands=())
    if len(said) == 2:
        return said[1][1]
    return "\n\n".join(f"**{who}:** {text}" for who, text in said)


# Returns: The inputs for a flow: the given ones, and the person's words for its state's field
#   whose name comes first in WORDS.
def flow_inputs(flow, given: dict, words: str) -> dict:
    out = dict(given)
    state = getattr(flow, "state", None)
    fields = set(getattr(type(state), "model_fields", {}) or {})
    if not fields:
        try:
            fields = set(dict(state or {}))
        except (TypeError, ValueError):
            fields = set()
    if words:
        for name in WORDS:
            if name in fields and name not in out:
                out[name] = words
                break
    return out


# ---------------------------------------------------------------- what it made

# Returns: {relative path: (size, mtime_ns)} of the files under ``root`` (links left out).
def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIPPED and not (Path(folder) / d).is_symlink()]
        for name in files:
            p = Path(folder) / name
            if p.is_symlink():
                continue
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return out


# Copies each file the crew made or changed under ``root`` into out/made/<kind>/.
# Returns: (the files kept, the ones not kept with why).
def keep_made(root: Path, before: dict, out: Path) -> tuple[list[str], list[str]]:
    kept, left = [], []
    for rel, stat in sorted(snapshot(root).items()):
        if before.get(rel) == stat:
            continue
        src = root / rel
        kind = next((k for k, ends in KINDS.items() if src.suffix.lower() in ends), "")
        if kind == "data":
            try:
                json.loads(src.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                kind = ""
        if not kind or not stat[0]:
            left.append(rel)
            continue
        dest = out / "made" / kind / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        kept.append(rel)
    return kept, left


# Returns: (the result as text, its structured form or None) of a crew's or flow's result.
def result_of(result) -> tuple[str, object]:
    doc = None
    pyd = getattr(result, "pydantic", None)
    if pyd is not None and hasattr(pyd, "model_dump"):
        doc = pyd.model_dump(mode="json")
    elif isinstance(getattr(result, "json_dict", None), dict):
        doc = result.json_dict
    elif hasattr(result, "model_dump") and not hasattr(result, "raw"):
        doc = result.model_dump(mode="json")
    elif isinstance(result, (dict, list)):
        doc = result
    raw = getattr(result, "raw", None)
    if not isinstance(raw, str):
        raw = "" if result is None else (
            json.dumps(doc, indent=2, default=str) if doc is not None else str(result))
    return raw, doc


# ---------------------------------------------------------------- main

# Returns: Whether ``exc`` or what caused it is a NoAnswer.
def _no_answer(exc: BaseException | None) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, NoAnswer):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


# The commands of crewAI's this runs on the project it loaded itself; every other goes through
# its own command line.
COMMANDS = ("train", "test", "replay", "resume", "tasks", "plot")

# The project's checkpoints (its CheckpointConfig's default location) and trained agents file
# (its TRAINED_AGENTS_DATA_FILE), as its own commands find them in the project's folder.
CHECKPOINTS = ".checkpoints"
TRAINED = "trained_agents_data.pkl"


# Effect: What is kept for the project in ``storage`` given back before it runs: its
#   checkpoints into its folder (unless it has its own), and its trained agents (its
#   CREWAI_TRAINED_AGENTS_FILE, unless its folder has its own file).
def restore(project: Path, storage: Path) -> None:
    import shutil

    if (storage / "checkpoints").is_dir() and not (project / CHECKPOINTS).exists():
        shutil.copytree(storage / "checkpoints", project / CHECKPOINTS, symlinks=True)
    if (storage / TRAINED).is_file() and not (project / TRAINED).exists():
        os.environ.setdefault("CREWAI_TRAINED_AGENTS_FILE", str(storage / TRAINED))


# Effect: Its checkpoints kept in ``storage`` for its next run (in place of the last).
def keep(project: Path, storage: Path) -> None:
    import shutil

    if not (project / CHECKPOINTS).is_dir():
        return
    fresh = storage / "checkpoints.new"
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(project / CHECKPOINTS, fresh, symlinks=True)
    shutil.rmtree(storage / "checkpoints", ignore_errors=True)
    fresh.rename(storage / "checkpoints")


# Returns: Its last kickoff's stored task outputs (what replay starts from), as its
#   log-tasks-outputs command lists them: [{"task_id", "task", "index"}].
def stored_tasks() -> list[dict]:
    try:
        from crewai.memory.storage.kickoff_task_outputs_storage import (
            KickoffTaskOutputsSQLiteStorage,
        )

        rows = KickoffTaskOutputsSQLiteStorage().load() or []
    except Exception:  # noqa: BLE001 - nothing stored yet
        return []
    return [{"task_id": str(r.get("task_id")), "index": r.get("task_index"),
             "task": _short((r.get("output") or {}).get("description")
                            or r.get("expected_output") or "", 200)} for r in rows]


# Returns: The result of crewAI's own command ``command`` ([name, args...]) on ``thing`` (its
#   crew or flow) with ``inputs``, run as its command line runs it; for a command that gives no
#   result of its own, the text it printed.
# Errors: Refused for a command its kind has not (a flow's plot, a crew's train...).
def run_command(command: list[str], kind: str, thing, inputs: dict, out: Path,
                storage: Path | None):
    import asyncio
    import io

    name, args = command[0], command[1:]
    if name not in COMMANDS:
        # Any other of its command line's (checkpoint, reset-memories, create...), as it is.
        import haskap_crewai_cli

        why = haskap_crewai_cli.refused(command)
        if why:
            raise Refused(why)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = haskap_crewai_cli.cli(command)
        print(printed.getvalue(), end="")
        if code:
            raise Refused(f"crewai {name} ended with status {code}: "
                          + _short(printed.getvalue()[-1000:], 1000))
        return printed.getvalue().strip() or f"crewai {' '.join(command)} is done."
    crew_only, flow_only = ("train", "test", "replay", "tasks"), ("plot",)
    if (name in crew_only and kind != "crew") or (name in flow_only and kind != "flow"):
        raise Refused(f"{name} is a {'crew' if name in crew_only else 'flow'}'s command; "
                      f"this project is a {kind}")
    if name == "tasks":
        rows = stored_tasks()
        return "\n".join(f"{r['index']}. {r['task_id']}: {r['task']}" for r in rows) \
            or "No task outputs are stored yet: run the crew once first."
    if name == "replay":
        if len(args) != 1 or not args[0].strip():
            raise Refused("replay takes one task id (see the tasks command for them)")
        return thing.replay(task_id=args[0], inputs=inputs or None)
    if name == "plot":
        path = thing.plot(filename=str(out / "crewai_flow.html"), show=False)
        return f"Its flow's plot: {Path(path).name if path else 'crewai_flow.html'}"
    if name == "resume":
        from crewai.state.checkpoint_config import CheckpointConfig
        from crewai_cli.checkpoint_cli import (
            _entity_type_from_meta,
            _resolve_checkpoint,
        )

        meta = _resolve_checkpoint(CHECKPOINTS, args[0] if args else None)
        if meta is None:
            raise Refused("no checkpoint" + (f" {args[0]}" if args else "") + " is kept for "
                          "this project: a run with its checkpointing on keeps them")
        restore_path = meta.get("path") or meta.get("source", "")
        if meta.get("db"):
            restore_path = f"{meta['db']}#{meta['name']}"
        config = CheckpointConfig(restore_from=restore_path)
        given = meta.get("inputs") or None
        entity = _entity_type_from_meta(meta)
        if entity == "flow":
            from crewai.flow.flow import Flow

            return asyncio.run(Flow.from_checkpoint(config).kickoff_async(inputs=given))
        if entity == "agent":
            from crewai.agent import Agent

            return asyncio.run(Agent.from_checkpoint(config).akickoff(
                messages="Resume execution."))
        from crewai.crew import Crew

        return asyncio.run(Crew.from_checkpoint(config).akickoff(inputs=given))
    if name in ("train", "test"):
        if len(args) != 1 or not args[0].isdecimal() or int(args[0]) < 1:
            raise Refused(f"{name} takes one number of iterations, 1 or more")
    elif name != "resume":
        raise Refused(f"{name} is not a command this entry runs")
    n = int(args[0])
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        if name == "train":
            target = str(storage / TRAINED) if storage is not None else TRAINED
            thing.train(n_iterations=n, filename=target, inputs=inputs or None)
        else:
            thing.test(n_iterations=n, eval_llm=os.environ["HASKAP_CREWAI_MODEL"],
                       inputs=inputs or None)
    text = printed.getvalue()
    if name == "train" and storage is not None and (storage / TRAINED).is_file():
        import shutil

        shutil.copyfile(storage / TRAINED, out / TRAINED)
        text += f"\nIts trained agents ({TRAINED}) are kept for this project's next runs."
    (out / f"{name}.txt").write_text(text, encoding="utf-8")
    return text or f"crewAI's {name} ran {n} iteration(s)."


# Serves its default embedder's answers on loopback from the pinned model of settings ``s``, and
#   names it to crewAI, which reads it when it is imported.
# Returns: whether it is served.
def serve_embedder(s: dict) -> bool:
    import haskap_crewai_embed

    base = haskap_crewai_embed.serve(Path(s["embedder"]))
    for name in ("OPENAI_BASE_URL", "EMBEDDINGS_OPENAI_API_BASE"):
        os.environ[name] = base or "http://127.0.0.1:9"
    # Its embedder's client asks for a key; this one is nobody's (the jail is given no key).
    os.environ["OPENAI_API_KEY"] = "haskap-local"
    return bool(base)


# crewAI ready to run a project with settings ``s``, for as long as the block lasts: its models
#   on the run's connection, its web tools Haskap's, what happens kept in ``rec``. Off a
#   ``terminal`` it says each step on its output and asks the person on the run's page; in one it
#   shows and asks everything there itself.
@contextlib.contextmanager
def world(s: dict, rec: Record, *, terminal: bool = False):
    import haskap_crewai_tools
    from crewai.llm_overlay import llm_overlay

    listen(rec)
    if not terminal:
        say_steps()
        say("loading the project")
        ask_the_person_instead_of_the_terminal()
    tune_models(int(s.get("context") or 0), float(s.get("wait") or 0), s.get("allowed") or [])
    haskap_crewai_tools.stand_in()
    # model:* puts every model on the run's own; a "models:" task line adds a key per model it
    # named, so an agent, the manager or the function-calling LLM a crew gives one runs on it
    # (each at the proxy, on the run's connection).
    with llm_overlay({"model:*": os.environ["HASKAP_CREWAI_MODEL"], **(s.get("roles") or {})}):
        yield


def main(argv: list[str]) -> int:
    s = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    project, out = Path(s["project"]), Path(s["out"])
    out.mkdir(parents=True, exist_ok=True)
    storage = Path(s["storage"]) if s.get("storage") else None
    command = list(s.get("command") or [])
    if storage is not None:
        restore(project, storage)
    # Before crewAI is imported: where its OpenAI embedder finds its address.
    base = serve_embedder(s)
    os.chdir(project)
    before = snapshot(project)
    rec = Record()
    record = {"kind": "", "status": "failed", "error": "", "inputs": [], "made": [],
              "not_kept": []}
    code = 1
    try:
        with world(s, rec):
            words, given = s.get("words") or "", s.get("inputs") or {}
            alone = command and command[0] not in COMMANDS
            kind, thing, defaults = ("project", None, {}) if alone else load(s.get("flow") or "")
            record["kind"] = kind
            if alone:
                inputs = given
            elif kind == "crew":
                inputs = crew_inputs(thing, defaults, given, words)
                record["process"] = str(getattr(thing.process, "value", thing.process))
                record["planning"] = bool(thing.planning)
                record["memory"] = bool(thing.memory)
            elif kind == "agent":
                inputs = {"messages": given.get("messages") or words}
            else:
                inputs = flow_inputs(thing, given, words)
            record["inputs"] = sorted(inputs)
            if command:
                record["command"] = " ".join(command)
                result = run_command(command, kind, thing, inputs, out, storage)
            elif kind == "agent" and not s.get("chat"):
                if not inputs["messages"]:
                    raise Refused("it takes a message: write it in the task")
                result = agent_with_files(thing, inputs["messages"], s.get("files") or [])
            elif kind == "agent" or (kind == "flow" and conversational(thing)):
                result = converse(thing, str(inputs.get("messages") or words),
                                  bool(s.get("chat")))
            else:
                result = thing.kickoff(inputs=inputs or None, **attached(s.get("files") or []))
            if hasattr(result, "get_full_text") or type(result).__name__.endswith("StreamingOutput"):
                # A crew or flow that streams: its chunks read to the end, then its result.
                for _chunk in result:
                    pass
                result = result.result
        say("keeping the result")
        text, doc = result_of(result)
        if doc is not None:
            (out / "result.json").write_text(json.dumps(doc, indent=2, default=str) + "\n",
                                             encoding="utf-8")
        if text.strip():
            (out / s["result"]).write_text(text.rstrip() + "\n", encoding="utf-8")
            record["status"] = "completed"
            code = 0
        else:
            record["error"] = "it ended with no result"
            code = 3
    except Refused as exc:
        record["error"], code = str(exc), 2
        print(f"Haskap: {exc}", file=sys.stderr)
    except BaseException as exc:  # noqa: BLE001 - whatever crewAI or the project's code raised
        if _no_answer(exc):
            record["error"], code = f"it asked you a question and {exc}", 4
        elif isinstance(exc, SystemExit) and exc.code in (0, None):
            record["error"], code = "the project's code ended the program", 3
        else:
            record["error"], code = f"{type(exc).__name__}: {_short(exc, 1500)}", 1
            traceback.print_exc()
    finally:
        events = sys.modules.get("crewai.events.event_bus")
        if events is not None:
            # Its events are handled in threads of its own: wait for the ones under way.
            events.crewai_event_bus.flush(timeout=10)
        if storage is not None:
            keep(project, storage)
        if record.get("kind") == "crew":
            # Its stored task outputs, by id (what "command: replay <task id>" starts from).
            record["tasks"] = stored_tasks()
        record["made"], record["not_kept"] = keep_made(project, before, out)
        tools = sys.modules.get("haskap_crewai_tools")
        with rec.lock:
            record.update(model_calls=dict(rec.calls), steps=list(rec.rows),
                          steps_dropped=rec.dropped,
                          searches=list(getattr(tools, "SEARCHES", [])),
                          pages=list(getattr(tools, "PAGES", [])),
                          embeddings=bool(base))
        (out / "run.json").write_text(json.dumps(record, indent=1, default=str) + "\n",
                                      encoding="utf-8")
    print(f"crewAI finished: {record['status']} ({record['error'] or record['kind']}), "
          f"{record['model_calls']['completed']} model answers, {len(record['made'])} file(s) made")
    sys.stdout.flush()
    sys.stderr.flush()
    # Threads of a project (a server it started, a streaming reader) never hold the run open.
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
