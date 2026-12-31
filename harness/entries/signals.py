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
#   harness.ui.host_runs (GET /api/entry-runs/<id>/live), harness.haskap_agents.run_tools (steps),
#   tests/entries/test_signals.py.
#
# The stream's sources, in the run folder: audit.jsonl (adapter_*, host_* events: steps,
# Haskap's checks, steering notes, files, log lines), proxy.jsonl (model requests),
# risk-checks.jsonl (command checks), execve-audit.jsonl (programs started, checked at the
# kernel), searches.jsonl (searches and pages), browser.jsonl (a browser's pages). Each event
# has a stable id (<source>:<line>), so a page polling with ``after`` (the cursor it was given)
# gets only what is new.
#
# What the records say, whose each event is and where a run is among its steps is worked out in Rust
# (harness/platform/shared/native/src/entries/signals.rs and steps.rs), which reads each line of a
# record once; this module gives it the catalog's graphs and rules.

from __future__ import annotations

import difflib
import os
import re
import stat
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harness.platform import native

_RULES = native.part("signals")

# What a live event is, as the run page's Activity names it.
KINDS = ("model", "tool", "command", "file", "check", "note", "step", "told", "control")
# The sources a stream reads, by their name in an event's id and the cursor.
SOURCES = dict(_RULES.sources())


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

# Returns: Rule ``r`` as the Rust follows it: its patterns made ready (they are Python's, so Python matches them).
def _rule(r: Rule) -> dict:
    return {**{k: getattr(r, k) for k in ("step", "model", "second", "after", "output", "web")}, "tool": list(r.tool),
            **{k: re.compile(getattr(r, k)).search if getattr(r, k) else None for k in ("command", "log")},
            **{k: bool(getattr(r, k)) for k in ("told", "asks", "unseen")}}


# Returns: Whether rule ``r`` names signal ``ev`` (a live event).
def matches(r: Rule, ev: dict) -> bool:
    return _RULES.matches(_rule(r), ev)


# Returns: The step of ``flow`` (an entry's graph) a signal with no rule goes to at first: its
#   first agent step, else its first step.
def first_step(flow) -> str:
    for row in flow.rows:
        for s in row.steps:
            if s.kind == "agent":
                return s.id
    return flow.rows[0].steps[0].id


# Returns: Graph ``flow`` (an entry point's own) with its ``rules``, ready to follow runs through. As its adapter
#   says (every catalog adapter does, tests/entries/test_told_steps.py): of steps it says nothing of, Haskap
#   guesses nothing.
def _graph(flow, rules: tuple[Rule, ...]):
    rows = [[(s.id, s.kind) for s in row.steps] for row in flow.rows]
    edges = [(e.from_, list(e.to), bool(e.back)) for e in flow.edges]
    return _RULES.Graph((rows, edges), list(flow.step_ids()), [_rule(r) for r in rules])


# A step of one entry run's own graph, followed live: each signal moves the run to its step
# (Working); the step before it is then Done; when the entry ends, its last step is Done (or
# Failed, Stopped) and a step it never reached says so.
class StepMap:

    # ``current``: the step it is at ("" before the first); ``states`` and ``rounds``: each step's
    # state and how often it was gone back to.
    def __init__(self, flow, rules: tuple[Rule, ...]) -> None:
        self.order = flow.step_ids()
        self._at = _RULES.Follow(_graph(flow, rules))
        self.states: dict[str, str] = {}
        self.rounds: dict[str, int] = {}
        self._keep()

    def _keep(self) -> None:
        self.current = self._at.current
        self.states.update(self._at.states)
        self.rounds.update(self._at.rounds)

    # Returns: The step signal ``ev`` goes to (and moves the map there); "" before the first is seen.
    def take(self, ev: dict) -> str:
        step = self._at.take(ev)
        self._keep()
        return step

    # The entry ended with ``status`` (completed, failed or stopped).
    def end(self, status: str) -> None:
        self._at.end(status)
        self._keep()


# Returns: The seconds since 1970 of ISO time ``iso`` (0 for what is none).
def _epoch(iso: str) -> float:
    return _RULES.epoch(native.text(iso))


# Returns: When something recorded with ``ts`` (seconds, or an ISO time) happened, in seconds.
def moment(ts) -> float:
    return _RULES.moment(ts)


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
        return _RULES.programs(data, self.step, _helpers())


# Returns: The cursor ``after`` read: {source: lines already given}.
def read_cursor(after: str) -> dict[str, int]:
    got: dict[str, int] = {}
    for part in str(after or "").split(","):
        name, _, n = part.partition(".")
        if name in SOURCES and n.isdigit():
            got[name] = min(int(n), sys.maxsize)
    return got


def _cursor(counts: dict[str, int]) -> str:
    return ",".join(f"{k}.{v}" for k, v in sorted(counts.items()))


# Haskap's own helpers in a jail (its pre-tool hook, its meter, its bridges): programs it starts
# there for its controls, not the agent's tool calls. The folder is mounted read-only.
_OWN_HELPERS = str(Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail") + os.sep


# Returns: Where they are, and the places injail/helper_bin.py finds their native form.
def _helpers() -> dict:
    from adapters._shared.injail import helper_bin

    return {"folder": _OWN_HELPERS, "native": helper_bin.candidates()}


# The graphs made ready, by entry and entry point, each with the manifest it was made of.
_READY: dict[tuple[str, str], tuple] = {}


# Returns: The graph entry ``entry``'s entry point ``point`` is followed through, or None.
def _graph_of(entry: str, point: str):
    from harness.entries import registry

    try:
        e = registry.get(entry)
    except ValueError:
        e = None
    m = e.manifest if e is not None else None
    if m is None or m.graph is None:
        return None
    had = _READY.get((entry, point))
    if had is not None and had[0] is m:
        return had[1]
    p = next((p for p in m.entry_points if p.id == point), None) or m.entry_points[0]
    sig = getattr(m, "signals", None)
    made = _graph(m.graph.flow(p.id), sig.for_point(p.id) if sig is not None else ())
    _READY[entry, point] = m, made
    return made


# Returns: What the records of run folder ``run_dir`` say since ``seen`` ({source: lines already given}; None: all
#   of it, however much), or without ``events`` only the steps.
def _read(run_dir: Path, seen: dict[str, int] | None = None, events: bool = True) -> dict:
    from harness.ui.words import saying_text

    return _RULES.read(os.fspath(run_dir), seen, events, _helpers(), _graph_of, saying_text)


# Returns: Every live event of run folder ``run_dir``, oldest first, each mapped to its
#   workflow step (``node``), entry and own graph step, and the steps' states: {"events",
#   "steps" ({node: {"entry", "entry_point", "state", "own": {step: state}, "current", "rounds"}}),
#   "counts" (lines read of each source)}.
def collect(run_dir: Path) -> dict:
    got = _read(run_dir)
    return {k: got[k] for k in ("events", "steps", "counts")}


# Returns: collect's "steps" alone: where each entry run is, without what it did.
def steps(run_dir: Path) -> dict[str, dict]:
    return _read(run_dir, events=False)["steps"]


# Returns: GET /api/entry-runs/<id>/live of run folder ``run_dir``: {"events" (what is new
#   since cursor ``after``, oldest first, at most 500: each {"id", "at", "kind",
#   "node", "entry", "own_step", "text", ...its details}), "next" (the cursor to pass next
#   time), "more" (whether more is waiting), "steps" (each workflow step's state and its own
#   steps' states), "notes" (steering notes still waiting for their request), "held" (the
#   steps held now)}.
def stream(run_dir: Path, after: str = "") -> dict:
    from harness.entries import steering

    got = _read(run_dir, read_cursor(after))
    return {"events": got["events"], "next": _cursor(got["counts"]), "more": got["more"], "steps": got["steps"],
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
