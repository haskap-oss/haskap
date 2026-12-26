# harness/entries/signals.py
# Purpose: A run's live signals, the same for every entry: one stream per run, made from the
#   run's own records (never a log of its own), of every model request (its connection, model,
#   tokens in and out, how long it took), every tool call its adapter can see (a program its
#   jail started, a search or a page, a call of a pack's server, one of the project's own log
#   lines its manifest maps), every command check (allowed or refused, and why), every file
#   written or changed in its outputs or its working copy (its path, size and lines added and
#   removed), every one of Haskap's checks and its verdict, and every steering note; each
#   mapped to a step of the entry's own graph (its manifest's ``graph:``) by the rules its
#   manifest declares (``signals:``), so the live graph shows each step Planned, Working,
#   Done. The adapter mostly declares: by tool name, by a pattern of a command or a log line,
#   by a glob of the files it writes, by its model requests, by what the instructions of a request
#   say (``asks``: which of its agents makes it), or by its host agent's own word (``told``: when it
#   says so with Haskap's tool starting_step, adapters/_shared/ask_tool.py); what no rule names goes
#   to the step working now (the entry's first agent step to begin with). A step that nothing can
#   show says so, with why (``unseen``). gaps() lists the steps a manifest says nothing of. When an
#   entry ends, a step that would have been seen and was not is Not reached; one that could not be
#   seen is Not seen, never Not reached.
#   Also: FileWatch, which a running entry's run uses to see the files it writes (recorded as
#   adapter_signal events).
# Used by: harness.entries.manifest (EntryManifest.signals), harness.entries.run (FileWatch),
#   harness.ui.host_runs (GET /api/entry-runs/<id>/live), tests/entries/test_signals.py.
#
# The stream's sources, in the run folder: audit.jsonl (adapter_*, host_* events: steps,
# Haskap's checks, steering notes, files, log lines), proxy.jsonl (model requests),
# risk-checks.jsonl (command checks), execve-audit.jsonl (programs started, checked at the
# kernel), searches.jsonl (searches and pages), browser.jsonl (a browser's pages). Each event
# has a stable id (<source>:<line>), so a page polling with ``after`` (the cursor it was given)
# gets only what is new.

from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

# What a live event is, as the run page's Activity names it.
KINDS = ("model", "tool", "command", "file", "check", "note", "step", "told", "control")
# The sources a stream reads, by their name in an event's id and the cursor.
SOURCES = {"audit": "audit.jsonl", "proxy": "proxy.jsonl", "risk": "risk-checks.jsonl",
           "exec": "execve-audit.jsonl", "search": "searches.jsonl",
           "browser": "browser.jsonl"}
# The most lines read of one source, and the most events one answer gives.
MAX_LINES = 50000
MAX_EVENTS = 500


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# One rule of an entry's signal mapping: the signals it names go to its graph's step
# ``step``. A rule names one or more of: its model requests (``model``), tools or programs by
# name (``tool``: a name, or a name's beginning and "*"), a pattern a command, a program's
# command line or a tool call's words match (``command``), a glob of the files it writes
# (``output``: a path under its outputs folder, or workspace/<path>), a pattern of the project's
# own log lines (``log``: only lines a rule names are recorded), its searches and pages
# (``web``). ``second`` narrows ``model`` to the requests on its second connection (an
# orchestrator whose agents come from two model families), and ``after`` makes the rule hold
# only once step ``after`` has worked (agents that take turns on one connection).
class Rule(_Strict):
    step: str
    model: bool = False
    second: bool = False
    after: str = ""
    tool: tuple[str, ...] = ()
    command: str = ""
    output: str = ""
    log: str = ""
    web: bool = False
    # Its host agent says so (starting_step): when, in the adapter's words ("when you open
    # agents/writer.md"), which its instructions give it.
    told: str = ""
    # A pattern of the instructions (and first message) of the model request one of its agents makes.
    asks: str = ""
    # Nothing shows this step: why, in plain words.
    unseen: str = ""

    @model_validator(mode="after")
    def _sound(self) -> Rule:
        if not (self.model or self.tool or self.command or self.output or self.log
                or self.web or self.told or self.asks or self.unseen):
            raise ValueError(f"signal rule for {self.step!r} names no signal")
        if self.unseen and len(self.unseen.split()) < 4:
            raise ValueError(f"signal rule for {self.step!r}: unseen gives its reason in plain words")
        for what in ("command", "log", "asks"):
            pat = getattr(self, what)
            if pat:
                try:
                    re.compile(pat)
                except re.error as exc:
                    raise ValueError(f"signal rule for {self.step!r}: its {what} is not a "
                                     f"pattern: {exc}") from exc
        return self


# An entry's signal mapping: rules in order (the first that matches decides), and rules of
# their own for entry points whose graph is their own (by entry point id).
class Signals(_Strict):
    rules: tuple[Rule, ...] = ()
    entry_points: dict[str, tuple[Rule, ...]] = Field(default_factory=dict)

    # Returns: The rules for entry point ``point_id``.
    def for_point(self, point_id: str) -> tuple[Rule, ...]:
        return self.entry_points.get(point_id, self.rules)



# Returns: The problems of manifest ``m``'s signal mapping against its graph: each rule's step
#   must be a step of the graph its entry point is drawn with, and every entry point named
#   must be one it has.
def problems(m) -> list[str]:
    sig = getattr(m, "signals", None)
    if sig is None:
        return []
    out = []
    points = {p.id for p in m.entry_points}
    bad = sorted(set(sig.entry_points) - points)
    if bad:
        out.append(f"signals.entry_points names entry points it does not have: {bad}")
    if m.graph is None:
        return [*out, "signals map to the steps of its graph, and it has none"]
    for p in m.entry_points:
        steps = set(m.graph.flow(p.id).step_ids())
        for r in sig.for_point(p.id):
            if r.told and m.pack is None:
                out.append(f"signal rule for {r.step!r}: only a skill pack's host agent is told to "
                           "say which step begins")
            for name in (r.step, r.after):
                if name and name not in steps:
                    out.append(f"signal rule names {name!r}, which is not a step of the graph "
                               f"of {p.id}")
    return sorted(set(out))


# Returns: {entry point: its steps manifest ``m`` says nothing of} (neither how they are seen nor that
#   they are not), entry points with none left out.
def gaps(m) -> dict[str, list[str]]:
    if m.graph is None:
        return {}
    sig, out = getattr(m, "signals", None), {}
    for p in m.entry_points:
        said = {r.step for r in (sig.for_point(p.id) if sig is not None else ())}
        ids = list(m.graph.flow(p.id).step_ids())
        left = [s for s in ids if s not in said]
        # An entry point of one step: the run is that step.
        if left and len(ids) > 1:
            out[p.id] = left
    return out


# Returns: {step: when it begins} of the steps of manifest ``m``'s entry point ``point_id`` its host
#   agent says it begins (the rules' ``told``), in the graph's order.
def told(m, point_id: str) -> dict[str, str]:
    sig = getattr(m, "signals", None)
    if sig is None or m.graph is None:
        return {}
    by = {r.step: r.told for r in sig.for_point(point_id) if r.told}
    return {s: by[s] for s in m.graph.flow(point_id).step_ids() if s in by}


# ------------------------------------------------------------------ the mapping

def _tool_matches(names: tuple[str, ...], tool: str) -> bool:
    tool = tool.lower()
    return any(tool == n.lower() or (n.endswith("*") and tool.startswith(n[:-1].lower()))
               for n in names)


# Returns: Whether rule ``r`` names signal ``ev`` (a live event).
def matches(r: Rule, ev: dict) -> bool:
    kind = ev.get("kind")
    tool = str(ev.get("tool") or "")
    text = str(ev.get("command") or ev.get("text") or "")
    if kind == "told":
        return bool(r.told) and ev.get("step") == r.step
    if kind == "model" and r.asks:
        return r.step in (ev.get("asked") or ())
    if kind == "model":
        return r.model and (not r.second or bool(ev.get("second")))
    if kind == "file":
        path = str(ev.get("path") or "")
        bare = path.split("/", 1)[1] if path.startswith("outputs/") else path
        return bool(r.output) and (fnmatch.fnmatch(bare, r.output)
                                   or fnmatch.fnmatch(path, r.output))
    if ev.get("web") and r.web:
        return True
    if kind == "tool" and ev.get("log"):
        return bool(r.log) and re.search(r.log, text) is not None
    if kind in ("tool", "command"):
        if r.tool and tool and _tool_matches(r.tool, tool):
            return True
        if r.command and text and re.search(r.command, text) is not None:
            return True
    return False


# Returns: The step of ``flow`` (an entry's graph) a signal with no rule goes to at first: its
#   first agent step, else its first step.
def first_step(flow) -> str:
    for row in flow.rows:
        for s in row.steps:
            if s.kind == "agent":
                return s.id
    return flow.rows[0].steps[0].id


# A step of one entry run's own graph, followed live: each signal moves the run to its step
# (Working); the step before it is then Done; when the entry ends, its last step is Done (or
# Failed, Stopped) and a step it never reached says so.
class StepMap:

    def __init__(self, flow, rules: tuple[Rule, ...]) -> None:
        self.flow = flow
        # As its adapter says (every catalog adapter does, tests/entries/test_told_steps.py): of steps
        # it says nothing of, Haskap guesses nothing.
        self.rules = tuple(rules)
        self.order = flow.step_ids()
        self.states = dict.fromkeys(self.order, "planned")
        self.current = ""
        self.rounds = dict.fromkeys(self.order, 0)
        self._told = False
        self._after = {s: self._reach(s) for s in self.order}
        # Where what is seen before any rule matched goes: its first agent, else its first step when
        # nothing says how that one is seen ("": to no step, as what shows it has not been seen).
        self.first = first_step(flow)
        kinds = {s.id: s.kind for r in flow.rows for s in r.steps}
        self._opens = self.first if kinds.get(self.first) == "agent" or all(
            r.step != self.first for r in self.rules) else ""

    # Returns: The steps that come after ``step`` in its graph (its moves back left out).
    def _reach(self, step: str) -> set[str]:
        on: dict[str, list[str]] = {}
        for e in self.flow.edges:
            if not e.back:
                on.setdefault(e.from_, []).extend(e.to)
        if not on:
            row = {s.id: i for i, r in enumerate(self.flow.rows) for s in r.steps}
            return {s for s in self.order if row[s] > row[step]}
        seen: set[str] = set()
        todo = list(on.get(step, ()))
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += on.get(x, [])
        return seen

    # Begins ``step``. Of the steps working, those it follows are done, and so are those it goes back
    # before; one beside it (neither after the other) works on when ``beside``.
    def _begin(self, step: str, beside: bool) -> None:
        for s, st in self.states.items():
            if st == "working" and s != step and not (
                    beside and step not in self._after[s] and s not in self._after[step]):
                self.states[s] = "completed"
        if self.states[step] == "completed":
            self.rounds[step] += 1
        self.states[step] = "working"
        self.current = step

    # Returns: The step signal ``ev`` goes to (and moves the map there); "" before the first is seen.
    def take(self, ev: dict) -> str:
        self._told = self._told or ev.get("kind") == "told"
        rule = next((r for r in self.rules if matches(r, ev) and (
            not r.after or self.states.get(r.after, "planned") != "planned")), None)
        step = rule.step if rule is not None else ""
        if not step or step not in self.states:
            step = self.current or self._opens
        if not step:
            return ""
        if step != self.current or self.states[step] != "working":
            self._begin(step, rule is not None and bool(rule.told or rule.asks))
        return step

    # Returns: The steps something would have shown: those with a rule its manifest declares, one its
    #   host agent is to say only when it said any.
    def _seen(self) -> set[str]:
        return {r.step for r in self.rules if not r.unseen and (not r.told or self._told)}

    # The entry ended with ``status`` (completed, failed or stopped).
    def end(self, status: str) -> None:
        if not self.current and status != "completed":
            # (It ended before anything showed a step: at its first.)
            self.states[self.first] = "working"
        for s, st in self.states.items():
            if st == "working":
                self.states[s] = ("completed" if status == "completed"
                                  else "failed" if status == "failed" else "stopped")
        seen = self._seen()
        for s, st in self.states.items():
            if st == "planned":
                self.states[s] = "not_reached" if s in seen else "not_seen"


def _iso(v) -> str:
    if isinstance(v, int | float):
        return datetime.fromtimestamp(float(v), UTC).isoformat()
    return str(v or "")


def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0.0


# Returns: When something recorded with ``ts`` (seconds, or an ISO time) happened, in seconds.
def moment(ts) -> float:
    return _epoch(_iso(ts))


# Returns: The entry and the plan's step a row of the programs started names ("<entry>/<step>", as
#   the broker writes it; a record made before that names only the entry).
def _started_by(row: dict) -> tuple[str, str]:
    entry, _, step = str(row.get("agent") or "").partition("/")
    return entry, step


# Returns: What a row of the programs started shows of the entry's work, as a rule reads it; None
#   for its own launch and Haskap's own helpers.
def _program_event(row: dict) -> dict | None:
    ok = row.get("decision") == "allow"
    if not row or row.get("via") == "launch" or (
            ok and _own_helper(row.get("argv") or row.get("program"))):
        return None
    name, line = _program(row.get("argv") or row.get("program"))
    return {"kind": "tool", "tool": name, "command": line} if ok else {
        "kind": "command", "allowed": False, "tool": name, "command": line}


# The programs the plan's step ``step`` starts, read from the record as it grows (from its end now:
# what an earlier run of the step started stays out).
class ProgramWatch:

    def __init__(self, record: str, step: str) -> None:
        self.record, self.step = Path(record), step
        try:
            self._at = self.record.stat().st_size
        except OSError:
            self._at = 0

    # Returns: What it started since the last look: (when, the event a rule reads) each. A line
    #   still being written waits for the next look.
    def scan(self) -> list[tuple[object, dict]]:
        try:
            with open(self.record, "rb") as f:
                f.seek(self._at)
                data = f.read()
        except OSError:
            return []
        data = data[:data.rfind(b"\n") + 1]
        self._at += len(data)
        got = []
        for ln in data.splitlines():
            try:
                row = json.loads(ln)
            except ValueError:
                continue
            if isinstance(row, dict) and _started_by(row)[1] == self.step \
                    and (ev := _program_event(row)) is not None:
                got.append((row.get("ts"), ev))
        return got


def _lines(path: Path) -> list[dict]:
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, ln in enumerate(f):
                if i >= MAX_LINES:
                    break
                try:
                    r = json.loads(ln)
                except ValueError:
                    r = None
                out.append(r if isinstance(r, dict) else {})
    except OSError:
        return []
    return out


# Returns: The cursor ``after`` read: {source: lines already given}.
def read_cursor(after: str) -> dict[str, int]:
    got: dict[str, int] = {}
    for part in str(after or "").split(","):
        name, _, n = part.partition(".")
        if name in SOURCES and n.isdigit():
            got[name] = int(n)
    return got


def _cursor(counts: dict[str, int]) -> str:
    return ",".join(f"{k}.{v}" for k, v in sorted(counts.items()))


def _tokens(usage: dict) -> tuple[int, int]:
    u = usage if isinstance(usage, dict) else {}
    return (int(u.get("prompt") or 0) + int(u.get("cache_read") or 0)
            + int(u.get("cache_write") or 0), int(u.get("output") or 0))


# Returns: The connection a proxy row's request went on, in words.
def _connection(row: dict) -> str:
    provider = str(row.get("provider") or "")
    plan = row.get("billing") == "subscription"
    return {"chatgpt": "ChatGPT plan", "claude-code": "Claude plan", "anthropic": "Anthropic key",
            "openai": "OpenAI key", "openrouter": "OpenRouter", "local": "Local model"}.get(
        provider, provider + (" plan" if plan else ""))


# Returns: ``text`` on one line, shortened for the stream's words.
def _one_line(text: str, n: int = 200) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= n else flat[:n - 1] + "…"


def _program(argv) -> tuple[str, str]:
    words = [str(a) for a in argv or []] if isinstance(argv, list) else str(argv or "").split()
    name = os.path.basename(words[0]) if words else ""
    return name, " ".join(words)[:300]


# Haskap's own helpers in a jail (its pre-tool hook, its meter, its bridges): programs it starts
# there for its controls, not the agent's tool calls. The folder is mounted read-only.
_OWN_HELPERS = str(Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail") + os.sep


# Returns: Whether argv started one of Haskap's own helpers (_OWN_HELPERS), directly, through
#   Python (python3 -I <helper> ...) or their native form (haskap-helper <helper> ...: one of the
#   places injail/helper_bin.py finds it, exactly), or as a shell's whole command (sh -c
#   "python3 -I <helper> ..." with no other command in it).
def _own_helper(argv) -> bool:
    from adapters._shared.injail import helper_bin

    words = [str(a) for a in argv or []] if isinstance(argv, list) else str(argv or "").split()
    if len(words) == 3 and os.path.basename(words[0]) in ("sh", "bash", "dash") \
            and words[1] == "-c":
        if any(c in words[2] for c in ";&|`$<>()\n"):
            return False
        words = words[2].split()
    if words and (os.path.basename(words[0]).startswith("python")
                  or words[0] in helper_bin.candidates()):
        words = [w for w in words[1:] if not w.startswith("-")][:1]
    return bool(words) and words[0].startswith(_OWN_HELPERS) and "/../" not in words[0]


# Returns: Every live event of run folder ``run_dir``, oldest first, each mapped to its
#   workflow step (``node``), entry and own graph step, and the steps' states: {"events",
#   "steps" ({node: {"entry", "entry_point", "state", "own": {step: state}, "current"}}),
#   "counts" (lines read of each source)}.
def collect(run_dir: Path) -> dict:
    from harness.entries import registry

    run_dir = Path(run_dir)
    rows = {name: _lines(run_dir / f) for name, f in SOURCES.items()}
    counts = {name: len(r) for name, r in rows.items()}
    # Each entry run: its node, entry, entry point, grants and when it ran.
    runs: list[dict] = []
    grant_of: dict[str, dict] = {}
    for r in rows["audit"]:
        if r.get("event") == "adapter_started":
            run = {"node": str(r.get("state") or ""), "entry": str(r.get("entry_id") or ""),
                   "host": str(r.get("host") or ""),
                   "entry_point": str(r.get("entry_point") or ""), "start": str(r.get("ts")),
                   "end": "", "status": ""}
            runs.append(run)
            run["second"] = {str(c.get("grant_id")) for c in (r.get("connections") or [])[1:]
                             if isinstance(c, dict) and c.get("grant_id")}
            for g in [r.get("grant_id"), *(c.get("grant_id") for c in r.get("connections") or ()
                                           if isinstance(c, dict))]:
                if g:
                    grant_of[str(g)] = run
        elif r.get("event") == "adapter_finished":
            run = next((x for x in reversed(runs) if x["node"] == r.get("state")
                        and not x["end"]), None)
            if run is not None:
                run["end"], run["status"] = str(r.get("ts")), str(r.get("status") or "")

    def running_at(at: str, entry: str = "", node: str = "") -> dict | None:
        t = _epoch(at)
        hit = [x for x in runs if (not node or x["node"] == node) and _epoch(x["start"]) <= t + 1
               and (not x["end"] or t <= _epoch(x["end"]) + 1)
               and (node or not entry or entry in (x["entry"], x["host"]))]
        if hit:
            return hit[-1]
        return next((x for x in reversed(runs) if not entry or entry in (x["entry"], x["host"])),
                    None)

    events: list[dict] = []

    def add(src: str, i: int, run: dict | None, **ev) -> None:
        ev.setdefault("node", run["node"] if run else "")
        ev.setdefault("entry", run["entry"] if run else "")
        events.append({"id": f"{src}:{i}", **ev, "_run": run})

    for i, r in enumerate(rows["audit"]):
        e, at = r.get("event"), str(r.get("ts") or "")
        node = str(r.get("state") or r.get("node") or "")
        run = next((x for x in reversed(runs) if x["node"] == node
                    and _epoch(x["start"]) <= _epoch(at) + 0.001), None) \
            if r.get("state") else None
        if e == "adapter_signal":
            sig = r.get("signal")
            if sig == "file":
                ch = r.get("change")
                words = {"added": "Wrote", "changed": "Changed", "removed": "Removed"}.get(
                    str(ch), "Wrote")
                stat = (f" (+{r.get('lines_added')} −{r.get('lines_removed')})"
                        if r.get("lines_added") or r.get("lines_removed") else "")
                add("audit", i, run, at=at, kind="file", path=str(r.get("path") or ""),
                    change=str(ch or ""), size=int(r.get("size") or 0),
                    lines_added=int(r.get("lines_added") or 0),
                    lines_removed=int(r.get("lines_removed") or 0),
                    text=f"{words} {r.get('path')}{stat}")
            elif sig == "step":
                add("audit", i, run, at=at, kind="told", step=str(r.get("step") or ""),
                    text=str(r.get("text") or ""))
            else:
                add("audit", i, run, at=at, kind="tool", tool=str(r.get("tool") or ""),
                    log=sig == "log", text=str(r.get("text") or ""))
        elif e == "adapter_steering":
            add("audit", i, run, at=at, kind="note", by=str(r.get("by") or ""),
                note_id=str(r.get("note_id") or ""), via=str(r.get("via") or ""),
                request_id=str(r.get("request_id") or ""),
                text=(("Your note" if r.get("by") == "person" else "Haskap's note")
                      + (f", added to its model request {r.get('request_id')}"
                         if r.get("via") == "proxy" else
                         ", given as a message in its own session" if r.get("via") == "session"
                         else ", given before its next command")
                      + f": “{str(r.get('text') or '')[:300]}”"), note=str(r.get("text") or ""))
        elif e == "adapter_question":
            # A question it asked the person with its tool (harness.entries.ask_person), and
            # how it ended.
            status, q = str(r.get("status") or ""), str(r.get("question") or "")
            words = {"asked": f"It asked you: “{q[:300]}”",
                     "answered": f"You answered: “{str(r.get('answer') or '')[:300]}”",
                     "unanswered": f"No answer came to “{q[:200]}”",
                     "withdrawn": f"Its question “{q[:200]}” was withdrawn"}.get(status, q)
            add("audit", i, run, at=at, kind="control", control="question", status=status,
                question_id=str(r.get("question_id") or ""), question=q,
                choices=[str(c) for c in r.get("choices") or ()],
                answer=str(r.get("answer") or ""), why=str(r.get("why") or ""),
                text=words + (f" ({r.get('why')})" if r.get("why") else ""))
        elif e == "adapter_started":
            add("audit", i, run, at=at, kind="step", state="working",
                text=f"{r.get('entry_id')} started in its sandbox")
        elif e == "adapter_finished":
            add("audit", i, run, at=at, kind="step", state=str(r.get("status") or ""),
                text=f"{r.get('entry_id')} ended {r.get('status')}")
        elif e == "adapter_control" and r.get("control") in ("pause", "resume", "stop",
                                                              "gate_refused", "step_boundary",
                                                              "spending_cap", "web_limit"):
            add("audit", i, run, at=at, kind="control", control=str(r.get("control")),
                text=f"{r.get('control')}: {str(r.get('reason') or '')[:300]}".rstrip(": "))
        elif e == "host_step_moved":
            # A step its model did not do, given to another one or asked about
            # (harness.host.subcycle), in the reader's language.
            from harness.ui.words import saying_text

            add("audit", i, None, node=str(r.get("node") or ""), entry=str(r.get("entry") or ""),
                at=at, kind="control", control="model_moved",
                from_model=str(r.get("from_model") or ""), to_model=str(r.get("to_model") or ""),
                why=str(r.get("kind") or ""), act=str(r.get("act") or ""),
                text=((saying_text(r["say"]) if isinstance(r.get("say"), dict) else "")
                      or str(r.get("words") or ""))[:900])
        elif e == "host_result_check":
            add("audit", i, None, node=str(r.get("node") or ""), entry="", at=at, kind="check",
                check=str(r.get("check") or ""), verdict=str(r.get("status") or ""),
                text=f"Haskap's {r.get('check')} check: {r.get('status')}: "
                     f"{str(r.get('detail') or '')[:300]}")
        elif e == "host_step" and r.get("node_type") == "check":
            add("audit", i, None, node=str(r.get("node") or ""), entry="", at=at, kind="check",
                check="checks", verdict=str(r.get("outcome") or ""),
                text=f"Haskap's checks {'passed' if r.get('outcome') == 'passed' else 'did not pass'}")
    for i, r in enumerate(rows["proxy"]):
        if not r or r.get("route") == "/rehost/turn-end" or r.get("provider") == "haskap-search":
            continue
        run = grant_of.get(str(r.get("grant_id") or ""))
        safety = r.get("role") == "risk-checker"
        if run is None:
            run = running_at(str(r.get("ts") or "")) if safety else None
        tin, tout = _tokens(r.get("usage") or {})
        secs = round(int(r.get("elapsed_ms") or 0) / 1000, 1)
        ok = int(r.get("status") or 0) < 400
        add("proxy", i, run, at=str(r.get("ts") or ""), kind="model",
            connection=_connection(r), model=str(r.get("model") or ""), tokens_in=tin,
            tokens_out=tout, seconds=secs, status=int(r.get("status") or 0),
            request_id=str(r.get("request_id") or ""), safety=safety,
            second=str(r.get("grant_id") or "") in ((run or {}).get("second") or ()),
            steering=[s for s in r.get("steering") or [] if isinstance(s, dict)],
            asked=[str(s) for s in r.get("own_steps") or []],
            text=(("Safety check · " if safety else "") + f"{_connection(r)} · "
                  f"{str(r.get('model') or '').split('/', 1)[-1]} · {tin:,} in / {tout:,} out"
                  + (f" · {secs} s" if secs else "")
                  + ("" if ok else f" · refused: {str(r.get('reason') or '')[:200]}")))
    for i, r in enumerate(rows["risk"]):
        if not r:
            continue
        at = _iso(r.get("ts"))
        run = running_at(at, str(r.get("agent") or ""))
        cmd = str((r.get("action") or {}).get("command") or "")
        allowed = r.get("decision") == "allow"
        add("risk", i, run, at=at, kind="command", allowed=allowed, command=cmd[:2000],
            tool=_program(cmd)[0], reason=str(r.get("reason") or "")[:500],
            text=f"{'Allowed' if allowed else 'Refused'}: {_one_line(cmd)} "
                 f"({str(r.get('reason') or '')[:200]})")
    for i, r in enumerate(rows["exec"]):
        did = _program_event(r)
        if did is None:
            continue
        at = _iso(r.get("ts"))
        run = running_at(at, *_started_by(r))
        line = did["command"]
        if r.get("decision") == "allow":
            add("exec", i, run, at=at, **did, text=f"Started {_one_line(line)}")
        else:
            add("exec", i, run, at=at, **did,
                reason=str(r.get("reason") or "")[:500],
                text=f"Refused at the kernel: {_one_line(line)} "
                     f"({str(r.get('reason') or '')[:200]})")
    for i, r in enumerate(rows["search"]):
        if not r:
            continue
        at = str(r.get("ts") or "")
        what = (f"Read the page {str(r.get('url') or '')[:300]}" if r.get("kind") == "fetch"
                else f"Searched the web for “{str(r.get('query') or '')[:200]}”")
        add("search", i, running_at(at), at=at, kind="tool", web=True,
            tool="fetch" if r.get("kind") == "fetch" else "search",
            text=f"{what} ({r.get('status')})")
    for i, r in enumerate(rows["browser"]):
        if not r or r.get("kind") != "page" or r.get("status") != "opened":
            continue
        at = str(r.get("ts") or "")
        add("browser", i, running_at(at), at=at, kind="tool", web=True, tool="browser",
            text=f"Its browser opened {str(r.get('url') or '')[:300]}")
    events.sort(key=lambda ev: (_epoch(ev["at"]), ev["id"]))
    # Each entry run's own steps, followed through its signals.
    maps: dict[int, StepMap] = {}
    flows: dict[int, object] = {}
    for run in runs:
        try:
            e = registry.get(run["entry"])
        except ValueError:
            e = None
        m = e.manifest if e is not None else None
        if m is None or m.graph is None:
            continue
        point = next((p for p in m.entry_points if p.id == run["entry_point"]), None) \
            or m.entry_points[0]
        flow = m.graph.flow(point.id)
        sig = getattr(m, "signals", None)
        maps[id(run)] = StepMap(flow, sig.for_point(point.id) if sig is not None else ())
        flows[id(run)] = flow
    for ev in events:
        run = ev.pop("_run", None)
        sm = maps.get(id(run)) if run is not None else None
        if sm is None or ev["kind"] in ("step", "check", "control"):
            ev["own_step"] = ""
            if sm is not None and ev["kind"] == "step" and ev.get("state") in (
                    "completed", "failed", "stopped"):
                sm.end(str(ev["state"]))
            continue
        if ev["kind"] == "note":
            ev["own_step"] = sm.current
            continue
        ev["own_step"] = sm.take(ev)
    steps: dict[str, dict] = {}
    for run in runs:
        sm = maps.get(id(run))
        steps[run["node"]] = {
            "entry": run["entry"], "entry_point": run["entry_point"],
            "state": "working" if not run["end"] else run["status"] or "completed",
            "own": dict(sm.states) if sm else {}, "current": sm.current if sm else "",
            "rounds": {k: v for k, v in (sm.rounds if sm else {}).items() if v}}
    return {"events": events, "steps": steps, "counts": counts}


# Returns: GET /api/entry-runs/<id>/live of run folder ``run_dir``: {"events" (what is new
#   since cursor ``after``, oldest first, at most MAX_EVENTS: each {"id", "at", "kind",
#   "node", "entry", "own_step", "text", ...its details}), "next" (the cursor to pass next
#   time), "more" (whether more is waiting), "steps" (each workflow step's state and its own
#   steps' states), "notes" (steering notes still waiting for their request), "held" (the
#   steps held now)}.
def stream(run_dir: Path, after: str = "") -> dict:
    from harness.entries import steering

    got = collect(run_dir)
    seen = read_cursor(after)
    new = [ev for ev in got["events"]
           if int(ev["id"].rsplit(":", 1)[1]) >= seen.get(ev["id"].split(":", 1)[0], 0)]
    more = len(new) > MAX_EVENTS
    new = new[:MAX_EVENTS]
    counts = dict(got["counts"])
    if more:
        # Only as far as what was given, for each source.
        given: dict[str, int] = {}
        for ev in new:
            src, line = ev["id"].split(":", 1)
            given[src] = max(given.get(src, seen.get(src, 0)), int(line) + 1)
        counts = {k: given.get(k, seen.get(k, 0)) for k in counts}
    return {"events": new, "next": _cursor(counts), "more": more, "steps": got["steps"],
            "notes": [{k: n.get(k) for k in ("id", "text", "by", "step", "posted")}
                      for n in steering.notes(run_dir, steering.PENDING)
                      + steering.notes(run_dir, steering.TAKEN)],
            "held": steering.holds(run_dir)}


# ------------------------------------------------------------------ files a running entry writes

# The files under some folders, seen again and again: what was added, changed or removed since
# the last look, with each text file's lines added and removed. Bounded: at most MAX_FILES files
# looked at, text kept (for the line counts) only for files up to TEXT_BYTES, TEXT_TOTAL in all.
class FileWatch:

    MAX_FILES = 5000
    TEXT_BYTES = 512 * 1024
    TEXT_TOTAL = 32 * 1024 * 1024
    SKIP = frozenset({".git", "node_modules", "__pycache__", ".venv", ".haskap"})

    def __init__(self, roots: dict[str, Path]) -> None:
        self.roots = {k: Path(v) for k, v in roots.items() if v}
        self.seen: dict[str, tuple[int, int]] = {}
        self.text: dict[str, list[str]] = {}
        self._kept = 0
        self.scan(record=False)

    def _files(self):
        n = 0
        for label, root in self.roots.items():
            for here, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d not in self.SKIP)
                for name in sorted(files):
                    p = Path(here) / name
                    n += 1
                    if n > self.MAX_FILES:
                        return
                    yield f"{label}/{p.relative_to(root).as_posix()}", p

    def _read_text(self, p: Path, size: int) -> list[str] | None:
        if size > self.TEXT_BYTES or p.is_symlink():
            return None
        try:
            # (Never waits: a file its program replaces with a pipe meanwhile opens as empty.)
            fd = os.open(p, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                         | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as f:
                raw = f.read() or b""
        except OSError:
            return None
        if b"\0" in raw[:4096]:
            return None
        try:
            return raw.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            return None

    # Returns: What changed since the last look: [{"path", "change", "size", "lines_added",
    #   "lines_removed"}] (with ``record`` False, only takes the first look).
    def scan(self, record: bool = True) -> list[dict]:
        now: dict[str, tuple[int, int]] = {}
        out: list[dict] = []
        for rel, p in self._files():
            try:
                st = p.lstat()
            except OSError:
                continue
            # A pipe, socket or device a program keeps there is not a file it wrote, and opening a
            # pipe would wait for its other end forever.
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            now[rel] = (st.st_size, st.st_mtime_ns)
            before = self.seen.get(rel)
            if before == now[rel]:
                continue
            lines = self._read_text(p, st.st_size)
            old = self.text.get(rel)
            added = removed = 0
            if lines is not None:
                if old is None:
                    added = len(lines) if before is None else 0
                else:
                    ops = difflib.SequenceMatcher(None, old, lines).get_opcodes()
                    for tag, i1, i2, j1, j2 in ops:
                        if tag in ("replace", "delete"):
                            removed += i2 - i1
                        if tag in ("replace", "insert"):
                            added += j2 - j1
                if self._kept + st.st_size <= self.TEXT_TOTAL:
                    self.text[rel] = lines
                    self._kept += st.st_size
            if record:
                out.append({"path": rel, "change": "added" if before is None else "changed",
                            "size": int(st.st_size), "lines_added": added,
                            "lines_removed": removed})
        for rel in sorted(set(self.seen) - set(now)):
            self.text.pop(rel, None)
            if record:
                out.append({"path": rel, "change": "removed", "size": 0, "lines_added": 0,
                            "lines_removed": 0})
        self.seen = now
        return out
