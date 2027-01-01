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
#   harness.ui.host_runs (GET /api/entry-runs/<id>/live; now: its graph), harness.haskap_agents.run_tools
#   (steps), tests/entries/test_signals.py.
#
# The stream's sources, in the run folder: audit.jsonl (adapter_*, host_* events: steps,
# Haskap's checks, steering notes, files, log lines), proxy.jsonl (model requests),
# risk-checks.jsonl (command checks), execve-audit.jsonl (programs started, checked at the
# kernel), searches.jsonl (searches and pages), browser.jsonl (a browser's pages). Each event
# has a stable id (<source>:<line>), so a page polling with ``after`` (the cursor it was given)
# gets only what is new. A page that opens is given the last of them first (newest), then all before
# them (older).
#
# What the records say, whose each event is and where a run is among its steps is worked out in Rust
# (harness/platform/shared/native/src/entries/signals.rs and steps.rs), which reads each line of a
# record once; this module gives it the catalog's graphs and rules.

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from harness.platform import native

_RULES = native.part("signals")
_MANIFEST = native.part("manifest")

# What a live event is, as the run page's Activity names it.
KINDS = ("model", "tool", "command", "file", "check", "note", "step", "told", "control")
# The sources a stream reads, by their name in an event's id and the cursor.
SOURCES = dict(_RULES.sources())


# One rule of an entry's signal mapping, and the mapping: rules in order (the first that matches decides), and
# rules of their own for entry points whose graph is their own (what each field means and what is refused are
# Rust: harness/platform/shared/native/src/entries/signal_rules.rs).
Rule, Signals = _MANIFEST.Rule, _MANIFEST.Signals


# Returns: The problems of manifest ``m``'s signal mapping against its graph: each rule's step
#   must be a step of the graph its entry point is drawn with, and every entry point named
#   must be one it has.
def problems(m) -> list[str]:
    return _MANIFEST.signal_problems(m)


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


# Returns: The cursor ``after`` (stream's "next") read: {"from" ({source: lines already given}), "to" (the lines the events
#   being given a part at a time go up to, None for all there are), "given" (how many of those were)}.
def read_cursor(after: str) -> dict:
    def lines(text: str) -> dict[str, int]:
        got = ((name, number(n)) for name, _, n in (part.partition(".") for part in text.split(",")))
        return {name: n for name, n in got if name in SOURCES and n is not None}

    def number(text: str) -> int | None:
        return min(int(text), sys.maxsize) if text.isdecimal() else None

    first, _, rest = str(after or "").partition("~")
    upto, _, given = rest.partition("~")
    return {"from": lines(first), "to": lines(upto) if rest else None, "given": number(given) or 0}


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


# Returns: What the records of run folder ``run_dir`` say: its "events" ``since`` (read_cursor; None: all of it, however
#   much), or the "newest" of them, or only what "notes" are made of, or only its "steps", or those and what each is
#   doing "now".
def _read(run_dir: Path, since: dict | None = None, what: str = "events") -> dict:
    from harness.ui.words import saying_text

    return _RULES.read(os.fspath(run_dir), since, what, _helpers(), _graph_of, saying_text)


# Returns: Every live event of run folder ``run_dir``, oldest first, each mapped to its
#   workflow step (``node``), entry and own graph step, and the steps' states: {"events",
#   "steps" ({node: {"entry", "entry_point", "state", "own": {step: state}, "current", "rounds"}}),
#   "counts" (lines read of each source)}.
def collect(run_dir: Path) -> dict:
    got = _read(run_dir)
    return {k: got[k] for k in ("events", "steps", "counts")}


# Returns: collect's "steps" alone: where each entry run is, without what it did.
def steps(run_dir: Path) -> dict[str, dict]:
    return _read(run_dir, what="steps")["steps"]


# Returns: What the run's graph shows of it on every poll, without its events: {"steps" (collect's), "doing"
#   ({workflow step: the last five lines of what it is doing: {"text"}, or for requests to one model in a row
#   {"model" (its name, "" for one without), "n", "tin", "tout" (their tokens), "refused" (the last one was)}}),
#   "used" ({workflow step: the tool it used last})}.
def now(run_dir: Path) -> dict:
    got = _read(run_dir, what="now")
    return {k: got[k] for k in ("steps", "doing", "used")}


# Returns: The last ``most`` commands and tool calls of the workflow steps ``nodes`` in run folder ``run_dir``, oldest
#   first, each as in collect's "events": what a command itself started is left out, unless there is nothing else.
def did(run_dir: Path, nodes, most: int) -> list[dict]:
    from harness.ui.words import saying_text

    return _RULES.did(os.fspath(run_dir), [str(n) for n in nodes], most, _helpers(), _graph_of, saying_text)


# Returns: (collect's "steps"; {node: how it goes} of each of them at work that did something: {"began" (how often it
#   began), "since" (when it last began, in seconds), "last" (when it last did anything), "asked" (the more of its
#   model requests and its commands since it began)}).
def going(run_dir: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    from harness.ui.words import saying_text

    return _RULES.going(os.fspath(run_dir), _helpers(), _graph_of, saying_text)


# Returns: GET /api/entry-runs/<id>/live of run folder ``run_dir``: {"events" (what is new
#   since cursor ``after``, oldest first, at most 500: each {"id", "at", "kind",
#   "node", "entry", "own_step", "text", ...its details}), "next" (the cursor to pass next
#   time), "more" (whether more is waiting), "steps" (each workflow step's state and its own
#   steps' states), "notes" (steering notes still waiting for their request), "held" (the
#   steps held now)}.
def stream(run_dir: Path, after: str = "") -> dict:
    since = read_cursor(after)
    got = _read(run_dir, since)
    # (Where there are more of them, the cursor says which they are and how many were given.)
    upto = _cursor(got["counts"])
    after = "~".join([_cursor(since["from"]), upto, str(got["given"])]) if got["given"] else upto
    return {"events": got["events"], "next": after, "more": got["more"], **_standing(run_dir, got)}


# Returns: Where a run stands, of ``got`` (_read): stream's "steps", "notes" and "held".
def _standing(run_dir: Path, got: dict) -> dict:
    from harness.entries import steering

    return {"steps": got["steps"],
            "notes": [{k: n.get(k) for k in ("id", "text", "by", "step", "posted")}
                      for n in steering.notes(run_dir, steering.PENDING)
                      + steering.notes(run_dir, steering.TAKEN)],
            "held": steering.holds(run_dir)}


# What a page asks first of a run: stream's answer with the last events of it, at most 500, so that how it stands now is
#   seen at once however long it is. "next" goes on after all there are.
# Returns: stream's, and "early" (of the events before those the few a conversation's notes and the steps' times are made
#   of) and "earlier" (what older() takes for them all; "" when there are none).
def newest(run_dir: Path) -> dict:
    got = _read(run_dir, what="newest")
    upto = _cursor(got["counts"])
    return {"events": got["events"], "early": got["early"], "earlier": f"{upto}~{got['given']}" if got["given"] else "",
            "next": upto, "more": False, **_standing(run_dir, got)}


# Returns: The events before those a page has, ``before`` ("earlier" of newest or of this) says which, as the JSON text
#   sent to it: {"events" (the last of them, at most 2,000, oldest first), "earlier" ("" when none are left)}. They
#   are the same however much is written meanwhile. ``clean``: the Redactor that takes the secrets out of their texts.
def older(run_dir: Path, before: str, clean=None) -> bytes:
    from harness.ui.words import saying_text

    upto, _, given = before.partition("~")
    since = read_cursor(f"~{upto}~{given}")
    events, given = _RULES.older(os.fspath(run_dir), (since["to"], since["given"]), _helpers(), _graph_of, saying_text,
                                 clean)
    return b'{"events":%b,"earlier":"%b"}' % (events, f"{_cursor(since['to'])}~{given}".encode() if given else b"")


# Returns: The events of run folder ``run_dir`` a conversation's notes about it are made of (its steps, Haskap's checks,
#   what was decided, steering notes), every one, oldest first.
def noted(run_dir: Path) -> list[dict]:
    return _read(run_dir, what="notes")["events"]


# ------------------------------------------------------------------ files a running entry writes

# The files under some folders, seen again and again: what was added, changed or removed since
# the last look, with each text file's lines added and removed (what is looked at, and how much of it is kept, is
# Rust: harness/platform/shared/native/src/entries/file_watch.rs).
class FileWatch:

    def __init__(self, roots: dict[str, Path]) -> None:
        self._look = native.part("file_watch").FileWatch([(k, Path(v)) for k, v in roots.items() if v])

    # Returns: What changed since the last look: [{"path", "change", "size", "lines_added",
    #   "lines_removed"}].
    def scan(self) -> list[dict]:
        return self._look.scan()
