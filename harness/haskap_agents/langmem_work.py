# harness/haskap_agents/langmem_work.py
# Purpose: LangMem's work for Haskap's recall (harness.haskap_agents.recall), in a process of its own that ends with the
#   work: LangMem comes with LangChain, LangGraph and LangSmith, 60 MB and most of a second that the window would keep
#   from then on. The process is given messages' texts or a search, and nothing else: the model's answers, the archive
#   and what is kept are asked of the window (``ask`` here, ``answer`` there), so it has no connection, no key and no
#   file of the person's; its environment holds no more than a program needs to start.
# Used by: harness.haskap_agents.recall (work, Searcher), tests/haskap_agents/test_recall.py.
#
#   work(job, answer)       the result of job {"do": "fold" | "search", ...} (fold, search below), in a new process;
#                           answer(name, given) answers what it asks
#   Searcher().work(...)    the same in one process kept LINGER seconds for the next search
#
# Between the two: one JSON document a line on its input and output. The window sends the job, then an answer to each
# {"ask": name, "given": ...}; {"done": result} or {"error": words} ends the job.

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from harness.runtime.run_env import subprocess_env

ROOT = Path(__file__).resolve().parents[2]
# How long the process may take for one thing of its own (it asks for all that can take long).
STEP_SECONDS = 300.0
# How long the process of a search is kept for the next.
LINGER = 60.0
# What of the window's environment the process is given.
_ENV = ("PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "TEMP",
        "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "HASKAP_HOME", "PYTHONPYCACHEPREFIX", "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH")


# ------------------------------------------------------------------ the window's side

class _Process:

    def __init__(self) -> None:
        env = {name: value for name, value in subprocess_env().items() if name in _ENV}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "harness.haskap_agents.langmem_work"], cwd=ROOT, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    # Stops the process when what is done with it meanwhile takes too long.
    @contextlib.contextmanager
    def _in_time(self):
        late = threading.Timer(STEP_SECONDS, self.proc.kill)
        late.daemon = True
        late.start()
        try:
            yield
        finally:
            late.cancel()

    # (One that reads nothing any more would hold a long conversation's words back for good.)
    def _send(self, what) -> None:
        with self._in_time():
            self.proc.stdin.write(json.dumps(what).encode() + b"\n")
            self.proc.stdin.flush()

    # Returns: The next line it writes; one that takes too long is stopped.
    def _next(self) -> dict:
        with self._in_time():
            line = self.proc.stdout.readline()
        if not line.endswith(b"\n"):
            raise RuntimeError("the process that works with LangMem ended")
        return json.loads(line)

    def work(self, job: dict, answer: Callable[[str, dict], object]):
        self._send(job)
        while True:
            said = self._next()
            if "ask" in said:
                self._send(answer(said["ask"], said["given"]))
            elif "done" in said:
                return said["done"]
            else:
                raise RuntimeError(str(said.get("error")))

    def end(self) -> None:
        self.proc.kill()
        self.proc.wait()
        for pipe in (self.proc.stdin, self.proc.stdout):
            with contextlib.suppress(OSError):    # what it was not given any more
                pipe.close()


def work(job: dict, answer: Callable[[str, dict], object]):
    process = _Process()
    try:
        return process.work(job, answer)
    finally:
        process.end()


class Searcher:

    def __init__(self) -> None:
        self._mu, self._process, self._last = threading.Lock(), None, None

    def work(self, job: dict, answer: Callable[[str, dict], object]):
        with self._mu:
            if self._last is not None:
                self._last.cancel()
            if self._process is None or self._process.proc.poll() is not None:
                self._end()
                self._process = _Process()
            try:
                found = self._process.work(job, answer)
            except BaseException:
                self._end()
                raise
            self._last = threading.Timer(LINGER, self._idle)
            self._last.daemon = True
            self._last.start()
            return found

    def _idle(self) -> None:
        with self._mu:
            if threading.current_thread() is self._last:    # no search came meanwhile
                self._end()

    def _end(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.end()


# ------------------------------------------------------------------ the process itself

_INITIAL = ("Summarise the conversation above between the person and Haskap for Haskap to "
            "read later. Keep every decision, every request the person made (above all those "
            "meant to hold from now on), every fact they gave and every question still open, "
            "each with the date it was said. Plain sentences, at most 350 words.")
_EXTEND = ("This is the summary of the conversation so far: {existing_summary}\n\nExtend it "
           "with the messages above: keep everything it holds that still matters, and add "
           "every new decision, request, fact and open question with the date it was said. "
           "Plain sentences, at most 350 words.")


# Imports LangMem (without the deprecation notice its dependency trustcall prints for an import LangGraph 1.x moved).
def _langmem():
    import warnings

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Importing Send from langgraph.constants")
        import langmem
        import langmem.short_term
    return langmem


# Folds job["messages"] ([place in the conversation, whether Haskap said it, text]) from the first after job["through"]
# to the job["older"]th into the summary job["text"] ("" for none yet), LangMem's summarize_messages a chunk of at most
# job["chunk"] at a time, each extending the summary with only its own messages. Asks "model" for each summary's words
# and has each kept ("save": its text, and through which place).
def fold(job: dict, ask: Callable[[str, dict], object]) -> None:
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
    from langchain_core.messages.utils import count_tokens_approximately
    from langchain_core.prompts.chat import ChatPromptTemplate
    from langchain_core.runnables import RunnableLambda

    short_term = _langmem().short_term
    places = [i for i, _own, _text in job["messages"]]
    lc = [(AIMessage if own else HumanMessage)(content=text, id=f"m{i}") for i, own, text in job["messages"]]
    initial, extend = (ChatPromptTemplate.from_messages([("placeholder", "{messages}"), ("user", words)])
                       for words in (_INITIAL, _EXTEND))
    room = job["tokens"]

    # The approximate tokens of msgs, each counted on its own and summed (so the count of a list is the sum of its
    # parts' counts, as the chunks below need).
    def tokens(msgs) -> int:
        return sum(count_tokens_approximately([m]) for m in msgs)

    # The summarizer's model for LangMem: each call is one turn of a session on the conversation's own connection.
    def model(value) -> AIMessage:
        msgs = value.to_messages() if hasattr(value, "to_messages") else list(value)
        return AIMessage(content=ask("model", {"text": "\n\n".join(str(getattr(m, "content", m)) for m in msgs)}))

    rs = None
    if job["text"]:
        rs = short_term.RunningSummary(summary=job["text"], last_summarized_message_id=f"m{job['through']}",
                                       summarized_message_ids={f"m{i}" for i in places if i <= job["through"]})
    older = job["older"]
    pos = next(k for k, i in enumerate(places) if i > job["through"])
    while pos < older:
        # A chunk: as many messages as fit what LangMem passes the model.
        have = tokens([SystemMessage(content=rs.summary)]) if rs else 0
        stop = pos + 1
        while (stop < min(pos + job["chunk"], older)
               and tokens(lc[pos:stop + 1]) <= tokens(lc[stop + 1:]) + room - have):
            stop += 1
        # Everything after the chunk is kept as it is (LangMem's remaining budget), so it summarises exactly the chunk.
        res = short_term.summarize_messages(
            lc, running_summary=rs, model=RunnableLambda(model), max_tokens=tokens(lc[stop:]) + room + 1,
            max_tokens_before_summary=1, max_summary_tokens=room, token_counter=tokens, initial_summary_prompt=initial,
            existing_summary_prompt=extend)
        if res.running_summary is None or res.running_summary is rs:
            break
        rs = res.running_summary
        done = int(rs.last_summarized_message_id[1:])
        pos = next((k for k, i in enumerate(places) if i > done), older)
        ask("save", {"text": rs.summary, "through": done})


# The window's archive, searched over there (harness.haskap_agents.archive.Archive, what ArchiveStore uses of it).
class _Far:

    def __init__(self, ask: Callable[[str, dict], object]) -> None:
        self._ask = ask

    def near(self, _prefix, _query) -> None:    # (the window's search finds these itself)
        return None

    def held(self):
        return contextlib.nullcontext()

    def search(self, _db, prefix, query, _near=None, *, only=None, limit=10, offset=0) -> list:
        from harness.haskap_agents.archive import Kept

        found = self._ask("search", {"prefix": list(prefix), "query": query, "only": only, "limit": limit, "offset": offset})
        return [Kept(tuple(namespace), *more) for namespace, *more in found]


# Returns: What LangMem's memory search tool finds for job["query"] under job["namespace"], at most job["limit"].
def search(job: dict, ask: Callable[[str, dict], object]) -> list:
    from harness.haskap_agents.archive_store import ArchiveStore

    tool = _langmem().create_search_memory_tool(namespace=tuple(job["namespace"]),
                                                store=ArchiveStore(None, _Far(ask)))
    raw = tool.invoke({"query": job["query"], "limit": job["limit"]})
    return json.loads(raw) if isinstance(raw, str) else []


# LangSmith traces nothing of what is done in it.
def untraced() -> contextlib.AbstractContextManager:
    import langsmith

    return langsmith.tracing_context(enabled=False)


def main() -> None:
    import harness.runtime.late_parts  # noqa: F401 - before LangChain, which then loads less

    # Its lines go out on a copy of its output: whatever else a library prints is not one.
    lines, out = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    def say(what: dict) -> None:
        out.write(json.dumps(what).encode() + b"\n")
        out.flush()

    def ask(name: str, given: dict):
        say({"ask": name, "given": given})
        line = lines.readline()
        if not line:
            sys.exit(0)    # the window is gone
        return json.loads(line)

    for line in iter(lines.readline, b""):
        job = json.loads(line)
        try:
            with untraced():
                done = {"fold": fold, "search": search}[job["do"]](job, ask)
        except Exception as exc:  # noqa: BLE001 - said to the window, which knows what to do without it
            say({"error": f"{type(exc).__name__}: {exc}"})
        else:
            say({"done": done})


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        main()
