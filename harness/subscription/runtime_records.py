# harness/subscription/runtime_records.py
# Purpose: Lets a resumed run take up an answer a plan runtime recorded in its own session record but Haskap did not collect.
# Used by: harness.subscription.plan_role (``recover``), harness.agents.sdk_stages and harness.loop.calls
#   (``WORK_KEPT``), harness.cli (``ensure_prepared``), harness.record.resume_identity,
#   harness.record.resume_preview (``preview``).
# A call's runtime can record a complete answer that Haskap's collector lost. A
# resume reads the runtime's own record instead of asking again, once per call, under
# these rules. Whose record: only the runtime's record of the call's own thread (the
# Kimi Code CLI's ``sessions/<dir>/<id>/agents/main/wire.jsonl``, Claude Code's
# ``projects/<dir>/<id>.jsonl`` for either profile, Codex's
# ``sessions/YYYY/MM/DD/rollout-*-<id>.jsonl``); the session's first prompt must begin
# with the task the call recorded, and only turns inside the call's own time count. A
# turn's answer is what the collector should have delivered, recorded whole, never
# pieced together, from a turn the runtime recorded as completed (Kimi: the turn's one
# message with text; Codex: the last assistant message, equal to the turn's
# ``last_agent_message``; Claude Code: the one accepted ``StructuredOutput`` call). The
# call's answer is the first such answer that passes the role's validation
# (``schema.parse``), as the call itself would have accepted it; later valid answers
# are counted, never used. Otherwise the call goes on in its session or is asked
# again, and the record says why. The runtimes' homes are hidden from a sandboxed
# run, so the supervisor reads them first (``prepare``) into the new run's
# ``runtime_records.json``; the run validates and takes up (``recover``). The run being
# resumed is only read. API-key calls have no runtime record; their ``finish`` is
# replayed from the SDK's event log (``roles._replay``).

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

PREPARED = "runtime_records.json"
VERSION = 1
MAX_BYTES = 64 * 1024 * 1024
# How far outside a call's own recorded start and end a turn may lie and
# still be the call's (clocks of the runtime and of Haskap's record).
SLACK_MS = 5000
RULE = ("the first turn the runtime recorded as completed whose single final answer passes the "
        "role's answer validation (the answer the call would have accepted); later valid answers "
        "are counted, never used")
NAMES = {"kimi-code-signin": "the Kimi Code CLI's session journal",
         "claude-code": "Claude Code's session transcript",
         "glm-coding": "Claude Code's session transcript (GLM Coding Plan)",
         "openai": "Codex's session rollout"}

_ATTEMPTED: set[tuple[str, str]] = set()
# Set by the build stage around a resumed builder's call, and by a loop around a call asking
# a builder about a commit it made (harness.loop.calls): whether the run being resumed kept
# that builder's edits (a commit the resume adopts, or that commit). None outside them.
WORK_KEPT: contextvars.ContextVar[bool | None] = contextvars.ContextVar("work_kept", default=None)
_LOCK = threading.Lock()


# ------------------------------------------------------------------ where

# Another state folder to read the runtimes' records from (a dry run of a
# copy); None: Haskap's own (``harness.paths``).
STATE_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar("runtime_state_dir",
                                                                         default=None)


# Where ``provider``'s runtime keeps its session records (under ``STATE_DIR`` when
# set), or None for a provider without one.
def homes(provider: str) -> Path | None:
    other = STATE_DIR.get()
    if provider == "kimi-code-signin":
        from harness.subscription import kimi_server as ks

        return (other / "kimi-code" / "cli" if other else ks.cli_home()) / "sessions"
    if provider in ("claude-code", "glm-coding"):
        from harness.subscription import claude_code as cc

        profile = cc.GLM_CODING if provider == "glm-coding" else cc.CLAUDE
        return (other / provider / "config" if other else cc.config_dir(profile)) / "projects"
    if provider == "openai":
        from harness.paths import codex_home

        return (other / "codex" if other else codex_home()) / "openai" / "sessions"
    return None


_PATTERN = {"kimi-code-signin": "*/{t}/agents/main/wire.jsonl", "claude-code": "*/{t}.jsonl",
            "glm-coding": "*/{t}.jsonl", "openai": "*/*/*/rollout-*-{t}.jsonl"}


# The runtime's own record file of ``thread_id``, or None when there is none, more
# than one matches, or the id has glob or path characters.
def locate(provider: str, thread_id: str) -> Path | None:
    if not thread_id or any(c in thread_id for c in "/*?[]") or thread_id.startswith("."):
        return None
    found: list[Path] = []
    with contextlib.suppress(Exception):
        root = homes(provider)
        if root is not None:
            found = sorted(root.glob(_PATTERN[provider].format(t=thread_id)))
    return found[0] if len(found) == 1 else None


# ------------------------------------------------------------------ reading

# (line number, object) for each JSON object line of ``path``; other lines skipped.
def _rows(path: Path) -> list[tuple[int, dict]]:
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            with contextlib.suppress(ValueError):
                d = json.loads(line)
                if isinstance(d, dict):
                    out.append((i, d))
    return out


# A timestamp (milliseconds, or ISO 8601 text) as milliseconds, or None.
def _ms(ts) -> int | None:
    if isinstance(ts, int | float):
        return int(ts)
    if isinstance(ts, str) and ts:
        with contextlib.suppress(ValueError):
            return int(datetime.fromisoformat(ts).timestamp() * 1000)
    return None


# The text of a message's content (a string, or its text blocks joined).
def _texts(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(c.get("text") or "") for c in content or []
                   if isinstance(c, dict) and c.get("type") in ("text", "output_text", "input_text"))


# A new turn entry with its default fields.
def _turn(turn: str, **kw) -> dict:
    return {"turn": turn, "index": None, "complete": False, "prompt": "", "text": None,
            "problem": "", "started_ms": None, "ended_ms": None, **kw}


# Each turn of a Kimi Code CLI session journal. A turn begins with its
# ``agent.turn.started`` or ``turn.prompt`` and ends with its ``turn.ended``; its
# answer is its one assistant message with text, which must be final (no tool calls).
# Returns: Turn entries in order, each with ``text`` or a ``problem``.
# Errors: OSError through reading the file.
def kimi_turns(path: Path) -> list[dict]:
    turns: dict[str, dict] = {}
    order: list[str] = []
    answers: dict[str, list[tuple[int, str, bool]]] = {}
    pending_prompt = ""
    current = None

    # Starts (or returns to) turn ``tid``, giving a new one the pending user prompt.
    def begin(tid: str, r: dict) -> None:
        nonlocal current, pending_prompt
        current = tid
        if tid not in turns:
            order.append(tid)
            turns[tid] = _turn(tid, started_ms=_ms(r.get("time")), prompt=pending_prompt)
            pending_prompt = ""

    for i, r in _rows(path):
        kind = r.get("type")
        if kind == "agent.message.appended":
            msg = (r.get("message") or {}).get("message") or {}
            meta = (r.get("message") or {}).get("meta") or {}
            if msg.get("role") == "user" and meta.get("source") == "input":
                pending_prompt = _texts(msg.get("content"))
            elif msg.get("role") == "assistant" and current is not None:
                text = _texts(msg.get("content"))
                finished = ((meta.get("finish") or {}).get("finishReason") in (None, "completed")
                            and not msg.get("toolCalls"))
                if text.strip():
                    answers.setdefault(current, []).append((i, text, finished))
        elif kind in ("agent.turn.started", "turn.prompt") and r.get("turnId") is not None:
            begin(str(r.get("turnId")), r)
            if kind == "turn.prompt":
                turns[current]["prompt"] = _texts(r.get("input")) or turns[current]["prompt"]
        elif kind == "turn.ended" and str(r.get("turnId")) in turns:
            t = turns[str(r.get("turnId"))]
            t["ended_ms"] = _ms(r.get("time"))
            t["complete"] = r.get("reason") == "completed"
            if not t["complete"]:
                t["problem"] = f"the runtime recorded the turn as {r.get('reason') or 'not completed'}"
            if current == str(r.get("turnId")):
                current = None
    for tid in order:
        t = turns[tid]
        got = answers.get(tid, [])
        if t["problem"]:
            continue
        if not t["complete"]:
            t["problem"] = "the runtime recorded no end of the turn"
        elif len(got) != 1:
            t["problem"] = (f"the turn holds {len(got)} messages with text, and the turn's answer "
                            "would be all of them together: not one recorded answer"
                            if got else "the turn holds no message with text")
        elif not got[0][2]:
            t["problem"] = "the turn's message with text was not its final one"
        else:
            t["index"], t["text"] = got[0][0], got[0][1]
    return [turns[t] for t in order]


# Each turn of a Codex session rollout: from ``task_started`` to ``task_complete``
# (``turn_aborted`` is a problem); its answer is the last assistant message, taken
# only when it equals the turn's own ``last_agent_message``.
# Returns: Turn entries in order. Errors: OSError through reading the file.
def codex_turns(path: Path) -> list[dict]:
    turns: dict[str, dict] = {}
    order: list[str] = []
    last: dict[str, tuple[int, str]] = {}
    prompts: dict[str, str] = {}
    for i, r in _rows(path):
        p = r.get("payload") or {}
        kind, ptype = r.get("type"), p.get("type")
        if kind == "event_msg" and ptype == "task_started":
            tid = str(p.get("turn_id"))
            if tid not in turns:
                order.append(tid)
                turns[tid] = _turn(tid, started_ms=_ms(r.get("timestamp")))
        elif kind == "response_item" and ptype == "message":
            tid = str(((p.get("internal_chat_message_metadata_passthrough") or {}).get("turn_id"))
                      or (((r.get("metadata") or {}).get("retained_source") or {}).get("id") or {})
                      .get("turn_id") or (order[-1] if order else ""))
            if p.get("role") == "user" and tid and tid not in prompts:
                prompts[tid] = _texts(p.get("content"))
            elif p.get("role") == "assistant" and tid:
                last[tid] = (i, _texts(p.get("content")))
        elif kind == "event_msg" and ptype == "task_complete":
            tid = str(p.get("turn_id"))
            t = turns.setdefault(tid, _turn(tid))
            if tid not in order:
                order.append(tid)
            t["complete"], t["ended_ms"] = True, _ms(r.get("timestamp"))
            t["last_agent_message"] = p.get("last_agent_message")
        elif kind == "event_msg" and ptype == "turn_aborted":
            tid = str(p.get("turn_id") or (order[-1] if order else ""))
            if tid in turns:
                turns[tid]["problem"] = f"the runtime recorded the turn as aborted ({p.get('reason')})"
    for tid in order:
        t = turns[tid]
        t["prompt"] = prompts.get(tid, "")
        if t["problem"]:
            continue
        if not t["complete"]:
            t["problem"] = "the runtime recorded no end of the turn"
            continue
        got = last.get(tid)
        if got is None or not got[1].strip():
            t["problem"] = "the turn holds no agent message"
        elif t.get("last_agent_message") != got[1]:
            t["problem"] = ("the turn's last agent message differs from the turn's own record of it, "
                            "so neither is taken")
        else:
            t["index"], t["text"] = got
        t.pop("last_agent_message", None)
    for t in turns.values():
        t.pop("last_agent_message", None)
    return [turns[t] for t in order]


# Each turn of a Claude Code session transcript: a prompt and what followed it until
# the next (side chains, meta lines, compaction summaries and synthetic messages
# skipped); its answer is its one ``StructuredOutput`` call Claude Code accepted.
# Returns: Turn entries in order. Errors: OSError through reading the file.
def claude_turns(path: Path) -> list[dict]:
    turns: dict[str, dict] = {}
    order: list[str] = []
    calls: dict[str, list[tuple[int, str, str]]] = {}   # turn -> (line, tool_use id, answer)
    ok: dict[str, set[str]] = {}
    failed: dict[str, set[str]] = {}
    current = None
    for i, r in _rows(path):
        if r.get("isSidechain"):
            continue
        msg = r.get("message") or {}
        content = msg.get("content")
        if r.get("type") == "user":
            blocks = content if isinstance(content, list) else []
            results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            if results:
                for b in results:
                    (failed if b.get("is_error") else ok).setdefault(current or "", set()).add(
                        str(b.get("tool_use_id")))
                continue
            if r.get("isMeta") or r.get("isCompactSummary"):
                # Claude Code's own lines, not a prompt: after a compaction its
                # summary is a user line (``isCompactSummary``, Claude Code 2.1.285
                # and the pinned 2.1.296) inside the turn that was compacted.
                continue
            current = str(r.get("promptId") or r.get("uuid"))
            if current not in turns:
                order.append(current)
                turns[current] = _turn(current, started_ms=_ms(r.get("timestamp")),
                                       prompt=_texts(content))
        elif r.get("type") == "assistant" and current is not None:
            if msg.get("model") == "<synthetic>":
                continue
            turns[current]["ended_ms"] = _ms(r.get("timestamp"))
            for b in content or [] if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" \
                        and b.get("name") == "StructuredOutput":
                    calls.setdefault(current, []).append(
                        (i, str(b.get("id")), json.dumps(b.get("input"), ensure_ascii=False)))
    for tid in order:
        t = turns[tid]
        good = [c for c in calls.get(tid, []) if c[1] in ok.get(tid, set())]
        if len(good) == 1:
            t["complete"], (t["index"], _, t["text"]) = True, good[0]
        elif good:
            t["problem"] = (f"the turn holds {len(good)} accepted StructuredOutput calls: not one "
                            "recorded answer")
        else:
            t["problem"] = ("the turn holds no StructuredOutput call Claude Code accepted"
                            + (" (it refused the ones made)" if calls.get(tid) else ""))
    return [turns[t] for t in order]


READERS = {"kimi-code-signin": kimi_turns, "openai": codex_turns,
           "claude-code": claude_turns, "glm-coding": claude_turns}


# The turns ``provider``'s record at ``path`` holds, each answer with its sha256.
# Errors: ValueError for a provider with no reader; OSError through the reader.
def turns_of(provider: str, path: Path) -> list[dict]:
    reader = READERS.get(provider)
    if reader is None:
        raise ValueError(f"no reader for {provider}")
    out = reader(path)
    for t in out:
        if t.get("text") is not None:
            t["sha256"] = hashlib.sha256(t["text"].encode("utf-8")).hexdigest()
    return out


# ------------------------------------------------------------------ the supervisor's half

# The sha256 of the file at ``path``.
def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# From the run being resumed: the last ``plan_call`` audit event by conversation, the
# prompt each root span recorded by conversation, and the last time on the record.
# Unreadable files give empty results.
def _origin_calls(origin_dir: Path) -> tuple[dict[str, dict], dict[str, str], float | None]:
    from harness.record.jsonl import read_jsonl

    ends: dict[str, dict] = {}
    last = None
    with contextlib.suppress(Exception):
        for e in read_jsonl(origin_dir / "audit.jsonl"):
            ts = _ms(e.get("ts"))
            last = ts if ts is not None else last
            if e.get("event") == "plan_call" and e.get("conversation_id"):
                ends[str(e["conversation_id"])] = e
    prompts: dict[str, str] = {}
    with contextlib.suppress(Exception):
        for s in read_jsonl(origin_dir / "spans.jsonl"):
            if s.get("parent_span_id") is None and s.get("conversation_id") and s.get("prompt"):
                prompts.setdefault(str(s["conversation_id"]), str(s["prompt"]))
    return ends, prompts, last


# What the runtime's own record holds for one call the origin left without an answer:
# the lookup outcome, the record file and its sha256, whether the session's first
# prompt matches the call's task, and the turns marked ``in_call`` by the call's time
# (with ``SLACK_MS``).
def examine(origin_dir: Path, key_hex: str, rec: dict, *, ends: dict, prompts: dict,
            last_ms: int | None) -> dict:
    provider = str(rec.get("provider") or "")
    thread = str(rec.get("thread_id") or "")
    out = {"conversation_id": key_hex, "provider": provider, "thread_id": thread,
           "origin_status": rec.get("status"), "role": rec.get("role"),
           "runtime_record": NAMES.get(provider, provider), "lookup": "", "reason": "",
           "record_file": "", "record_sha256": "", "task_matches": None, "turns": []}
    if provider not in READERS:
        out.update(lookup="unsupported", reason=f"Haskap reads no session record of {provider!r}")
        return out
    if not thread:
        out.update(lookup="no_thread", reason="the call recorded no runtime session")
        return out
    path = locate(provider, thread)
    if path is None:
        out.update(lookup="not_found", reason=f"{NAMES[provider]} for session {thread} was not "
                   "found (the runtime may have removed it, or it is on another computer)")
        return out
    try:
        size = path.stat().st_size
        if size > MAX_BYTES:
            out.update(lookup="too_large", record_file=str(path),
                       reason=f"{NAMES[provider]} is {size} bytes, more than Haskap reads")
            return out
        out["record_sha256"] = _sha256_file(path)
        turns = turns_of(provider, path)
    except (OSError, ValueError) as exc:
        out.update(lookup="unreadable", record_file=str(path),
                   reason=f"{NAMES[provider]} could not be read: {exc}")
        return out
    out.update(lookup="found", record_file=str(path))
    end = ends.get(key_hex) or {}
    lo = int(float(rec.get("started") or 0) * 1000) - SLACK_MS if rec.get("started") else None
    hi_ts = _ms(end.get("ts")) if end else last_ms
    hi = hi_ts + SLACK_MS if hi_ts is not None else None
    task = prompts.get(key_hex, "")
    for n, t in enumerate(turns):
        inside = not ((lo is not None and t.get("started_ms") is not None and t["started_ms"] < lo)
                      or (hi is not None and t.get("started_ms") is not None and t["started_ms"] > hi))
        t["in_call"] = inside
        if n == 0:
            out["task_matches"] = bool(task) and str(t.get("prompt") or "").startswith(task)
        t["prompt"] = (t.get("prompt") or "")[:400]
    out["turns"] = turns
    if not task:
        out["reason"] = "the call's task is not on the record (no span prompt), so the session cannot be matched to it"
    elif not out["task_matches"]:
        out["reason"] = "the session's first prompt is not the call's recorded task"
    return out


# The supervisor's half: examines every plan call ``origin_dir`` left without an
# answer and writes the result to ``run_dir/runtime_records.json``.
# Returns: The document written.
# Side effects: Writes the file (0600, through a temporary file and rename).
def prepare(origin_dir: Path, run_dir: Path) -> dict:
    origin_dir, run_dir = Path(origin_dir), Path(run_dir)
    ends, prompts, last = _origin_calls(origin_dir)
    calls: dict[str, dict] = {}
    store = origin_dir / "conversations"
    for rec_path in sorted(store.glob("*/plan.json")) if store.is_dir() else []:
        try:
            rec = json.loads(rec_path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or (rec.get("status") == "completed"
                                         and rec.get("answer") is not None):
            continue
        key_hex = rec_path.parent.name
        calls[key_hex] = examine(origin_dir, key_hex, rec, ends=ends, prompts=prompts,
                                 last_ms=last)
    doc = {"version": VERSION, "origin_run_id": origin_dir.name, "prepared_at": time.time(),
           "rule": RULE, "calls": calls}
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / PREPARED
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
    tmp.replace(target)
    return doc


# Runs ``prepare`` when no supervisor did (a run outside any sandbox); never inside a
# sandbox (the homes are hidden there) and never fails the resume.
def ensure_prepared(origin_dir: Path, run_dir: Path) -> None:
    from harness.runtime import sandbox

    if os.environ.get(sandbox.MARKER) == "1":
        return          # the runtimes' homes are hidden in here: never "not found" for that
    if not (Path(run_dir) / PREPARED).exists():
        with contextlib.suppress(Exception):    # a resume never fails on this
            prepare(origin_dir, run_dir)


# ------------------------------------------------------------------ the run's half

# One recovery attempt: ``answer`` (taken up) or ``reason`` (not), with what the
# record shows and the ``action``: "recover", "continue" (the call's own session goes
# on) or "ask_again" (a new session).
class Recovery:
    # Inputs: ``call`` is what ``prepare`` found for the call; ``turn`` the turn the answer
    #   came from; ``action`` defaults from whether there is an answer.
    def __init__(self, *, answer=None, reason: str = "", call: dict | None = None,
                 turn: dict | None = None, later_valid: list[dict] | None = None,
                 notes: list[str] | None = None, action: str = ""):
        self.answer, self.reason, self.call, self.turn = answer, reason, call or {}, turn
        self.later_valid, self.notes = later_valid or [], notes or []
        # "recover" (the answer is taken up), "continue" (the call's own
        # session goes on) or "ask_again" (a new session): ``decide``.
        self.action = action or ("recover" if answer is not None else "ask_again")

    # Where a taken-up answer came from, for the call's record.
    def provenance(self) -> dict:
        t = self.turn or {}
        return {"kind": "recovered_from_runtime_record", "rule": RULE,
                "runtime_record": self.call.get("runtime_record"),
                "record_file": self.call.get("record_file"),
                "record_sha256": self.call.get("record_sha256"),
                "record_index": t.get("index"), "turn_id": t.get("turn"),
                "text_sha256": t.get("sha256"), "thread_id": self.call.get("thread_id"),
                "provider": self.call.get("provider"),
                "origin_status": self.call.get("origin_status"),
                "later_valid_answers": [{"turn_id": x.get("turn"), "record_index": x.get("index"),
                                         "text_sha256": x.get("sha256")} for x in self.later_valid],
                "notes": self.notes}

    # The ``resume_take_up`` fields that say what happened (recovered, continued in its
    # session, or asked again).
    def event(self) -> dict:
        if self.answer is not None:
            t = self.turn or {}
            later = (f" The record holds {len(self.later_valid)} later valid answer(s) of this "
                     "call (the reply to Haskap's request for the answer only); not used."
                     if self.later_valid else "")
            return {"kind": "recovered_from_runtime_record",
                    "detail": (f"The run being resumed ended this call without a usable answer "
                               f"({self.call.get('origin_status')}), but {self.call.get('runtime_record')} "
                               f"recorded its complete answer: turn {t.get('turn')}, line "
                               f"{(t.get('index') or 0) + 1}. It passed the role's validation and is "
                               f"taken up as the call's answer; no request is made. Rule: {RULE}."
                               + later),
                    "record_file": str(self.call.get("record_file") or ""),
                    "record_index": t.get("index"), "turn_id": str(t.get("turn") or ""),
                    "text_sha256": str(t.get("sha256") or ""),
                    "earlier": list(self.notes)}
        if self.action == "continue":
            return {"kind": "continued_in_session",
                    "detail": ("The run being resumed ended this call without a usable answer "
                               f"({self.call.get('origin_status')}); {self.reason}. The same "
                               "conversation goes on where it stopped (its requests are made on "
                               "its connection); it is not started over."),
                    "record_file": str(self.call.get("record_file") or ""),
                    "earlier": list(self.notes)}
        return {"kind": "asked_again",
                "detail": ("The run being resumed ended this call without a usable answer, and "
                           f"its runtime's own record gives none to take up: {self.reason}. "
                           "So it is asked again."),
                "record_file": str(self.call.get("record_file") or ""),
                "earlier": list(self.notes)}


# What the supervisor wrote for this run, or None when there is none of this
# ``VERSION``.
def load_prepared(run_dir: Path) -> dict | None:
    try:
        doc = json.loads((Path(run_dir) / PREPARED).read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("version") == VERSION else None


# The call's answer from what ``prepare`` found, by ``RULE``: the first in-call turn
# whose text matches its digest and passes ``schema.parse``; or why there is none.
# Returns: A Recovery.
def choose(model_cls, call: dict) -> Recovery:
    from harness.subscription import schema

    if call.get("lookup") != "found":
        return Recovery(reason=call.get("reason") or "no record of the session", call=call)
    if not call.get("task_matches"):
        return Recovery(reason=call.get("reason") or "the session is not the call's", call=call)
    notes: list[str] = []
    chosen, later = None, []
    for t in call.get("turns") or []:
        if not t.get("in_call"):
            notes.append(f"turn {t.get('turn')}: outside the call's recorded time, not the call's")
            continue
        if t.get("text") is None:
            notes.append(f"turn {t.get('turn')}: {t.get('problem') or 'no answer'}")
            continue
        if hashlib.sha256(t["text"].encode("utf-8")).hexdigest() != t.get("sha256"):
            notes.append(f"turn {t.get('turn')}: its text does not match its digest")
            continue
        answer = schema.parse(model_cls, t["text"])
        if answer is None:
            notes.append(f"turn {t.get('turn')}: its answer does not pass the role's validation")
            continue
        if chosen is None:
            chosen = (answer, t)
        else:
            later.append(t)
    if chosen is None:
        return Recovery(reason="no turn the runtime recorded as completed holds one final answer "
                               "that passes the role's validation (" + "; ".join(notes) + ")"
                        if notes else "the record holds no turn of the call", call=call, notes=notes)
    return Recovery(answer=chosen[0], call=call, turn=chosen[1], later_valid=later, notes=notes)


# A call left in one of these, with a session, goes on in that session
# (plan_role.CONTINUABLE).
_CONTINUABLE = frozenset({"started", "running", "waiting", "paused", "failed", "interrupted"})


# What a resume does with a call its origin ended without a usable answer, the one
# decision the resume (``recover``) applies and the dry run (``preview``) states:
# ``recover`` when the record holds its answer and, for a call that edits a workspace,
# the run being resumed kept those edits; else ``continue`` when the call has a session
# to go on in (status in ``_CONTINUABLE``); else ``ask_again``. An answer is never
# taken for a workspace-editing call whose edits were not known to be kept.
# Returns: A Recovery.
def decide(model_cls, call: dict | None, origin: dict, *, writes: bool,
           work_kept: bool | None) -> Recovery:
    status = str(origin.get("status") or "")
    can_continue = status in _CONTINUABLE and bool(origin.get("thread_id"))
    call = call or {"origin_status": status, "provider": origin.get("provider"),
                    "thread_id": origin.get("thread_id"),
                    "runtime_record": NAMES.get(str(origin.get("provider")), "the runtime's record"),
                    "lookup": "not_prepared",
                    "reason": "the runtime's record was not read before this run started"}
    if writes and work_kept is not True:
        why = ("its edits to the workspace were not kept by the run being resumed (no checkpoint "
               "commit of its work), so an answer describing them is not taken"
               if work_kept is False else
               "it edits a workspace, and whether its edits were kept is not known here, so an "
               "answer describing them is not taken")
        return Recovery(reason=why, call=call, action="continue" if can_continue else "ask_again")
    got = choose(model_cls, call) if call.get("lookup") != "not_prepared" else \
        Recovery(reason=call["reason"], call=call)
    if got.answer is None and can_continue:
        got.action = "continue"
    return got


# For a call of a resumed run whose origin recorded it without an answer: decides
# once per (store, call) and, when an answer is taken up, writes it into this run's
# store as a completed call with its provenance.
# Returns: The Recovery, or None when there is nothing to attempt (the origin
#   finished it or has no record of it) or it was attempted already.
# Side effects: Writes ``<own_store>/<key_hex>/plan.json`` through a temporary file.
def recover(model_cls, *, origin_store: Path, own_store: Path, found_hex: str,
            key_hex: str, writes: bool = False, work_kept: bool | None = None) -> Recovery | None:
    origin_store, own_store = Path(origin_store), Path(own_store)
    mark = (str(own_store), found_hex)
    with _LOCK:
        if mark in _ATTEMPTED:
            return None
    prepared = load_prepared(own_store.parent)
    call = ((prepared or {}).get("calls") or {}).get(found_hex)
    try:
        origin = json.loads((origin_store / found_hex / "plan.json").read_text())
    except (OSError, ValueError):
        origin = None
    if origin is None or (origin.get("status") == "completed" and origin.get("answer") is not None):
        return None
    with _LOCK:
        _ATTEMPTED.add(mark)
    got = decide(model_cls, call, origin, writes=writes, work_kept=work_kept)
    if got.answer is not None:
        dest = own_store / key_hex
        dest.mkdir(parents=True, exist_ok=True)
        rec = {**origin, "key": key_hex, "recorded_key": found_hex, "status": "completed",
               "answer": got.answer.model_dump(mode="json"), "items": [],
               "recovered_from_runtime_record": got.provenance()}
        tmp = dest / "plan.tmp"
        tmp.write_text(json.dumps(rec, indent=1, sort_keys=True))
        tmp.replace(dest / "plan.json")
    return got


# ------------------------------------------------------------------ dry run

# What a resume of ``origin_dir`` would do with each recorded plan call, from the
# runtimes' records as they are now; nothing is written or started.
# Inputs: ``schemas`` maps role to answer model (``role_schemas`` by default);
#   ``state_dir`` is another state folder to read the runtimes' records from.
def preview(origin_dir: Path, *, schemas: dict | None = None,
            state_dir: Path | None = None) -> dict:
    tok = STATE_DIR.set(Path(state_dir) if state_dir else None)
    try:
        return _preview(Path(origin_dir), schemas)
    finally:
        STATE_DIR.reset(tok)


# ``preview`` with the state folder already chosen: one row per recorded plan call
# (taken up, asked again, recovered or continued), with its turns' digests.
def _preview(origin_dir: Path, schemas: dict | None) -> dict:
    ends, prompts, last = _origin_calls(origin_dir)
    schemas = schemas if schemas is not None else role_schemas()
    rows = []
    store = origin_dir / "conversations"
    for rec_path in sorted(store.glob("*/plan.json")) if store.is_dir() else []:
        try:
            rec = json.loads(rec_path.read_text())
        except (OSError, ValueError):
            continue
        key_hex = rec_path.parent.name
        model = schemas.get(str(rec.get("role") or ""))
        if rec.get("status") == "completed" and rec.get("answer") is not None and model is not None:
            from harness.agents import resume_lineage
            from harness.specialists import selector_fix

            why = (resume_lineage.unreadable(store, key_hex, model)
                   or selector_fix.foreign_turn_record(origin_dir, key_hex))
            if why:
                rows.append({"conversation_id": key_hex, "role": rec.get("role"),
                             "origin_status": "completed", "action": "ask_again",
                             "detail": f"finished in the run being resumed, but {why}: the "
                                       "resume asks it again (the same reading it applies)"})
                continue
        if rec.get("status") == "completed" and rec.get("answer") is not None:
            rows.append({"conversation_id": key_hex, "role": rec.get("role"),
                         "origin_status": "completed", "action": "take_up",
                         "detail": "finished in the run being resumed: taken up when the resumed "
                                   "call is the same call (its identity matches)"})
            continue
        call = examine(origin_dir, key_hex, rec, ends=ends, prompts=prompts, last_ms=last)
        model = schemas.get(str(rec.get("role") or ""))
        writes, kept = work_of(origin_dir, key_hex, rec)
        if model is None:
            got = Recovery(reason=f"no answer schema known here for role {rec.get('role')!r}",
                           call=call)
        else:
            got = decide(model, call, rec, writes=writes, work_kept=kept)
        row = {"conversation_id": key_hex, "role": rec.get("role"),
               "origin_status": rec.get("status"), "provider": call.get("provider"),
               "thread_id": call.get("thread_id"), "record_file": call.get("record_file"),
               "record_sha256": call.get("record_sha256"), "lookup": call.get("lookup"),
               "turns": [{k: t.get(k) for k in ("turn", "index", "complete", "in_call", "sha256",
                                                 "problem")}
                         | {"chars": len(t["text"]) if t.get("text") is not None else None}
                         for t in call.get("turns") or []]}
        if got.answer is not None:
            row.update(action="recover", **{k: v for k, v in got.event().items()
                                            if k in ("detail", "turn_id", "record_index",
                                                     "text_sha256")})
        else:
            row.update(action=got.action, detail=got.event()["detail"])
        if writes:
            row["work_kept"] = kept
        rows.append(row)
    return {"origin_run_id": origin_dir.name, "rule": RULE, "calls": rows}


# Whether a call of ``role`` edits a workspace, so its answer describes edits: a
# builder, the test engineer, the documentation role, or a helper without reader or
# reviewer permissions.
def writes_workspace(role: str, permissions: str | None = None) -> bool:
    from harness.models import Role

    try:
        r = Role(role)
    except ValueError:
        return False
    if r is Role.HELPER:
        return permissions not in ("reader", "reviewer")
    # Reviewers and browser roles work on snapshots and pages: nothing they
    # change is what the run keeps.
    return r in (Role.BUILDER, Role.TEST_ENGINEER, Role.DOCUMENTATION)


# (whether the call edits a workspace, whether the run kept its edits): for a builder,
# whether the run recorded a kept commit of its work for its round and builder id
# (``workcopy_state``; False when unreadable), or, for a loop's call asking the builder about
# a commit it made (no round; harness.loop.calls sets WORK_KEPT for it), whether the loop's
# journal holds that candidate's finished build with its commit; for any other editing role,
# None (not known here).
def work_of(origin_dir: Path, key_hex: str, rec: dict) -> tuple[bool, bool | None]:
    role = str(rec.get("role") or "")
    if not writes_workspace(role):
        return False, None
    if role != "builder":
        return True, None
    from harness.record.jsonl import read_jsonl
    from harness.runtime import workcopy_state

    try:
        call = next((e for e in read_jsonl(Path(origin_dir) / "audit.jsonl")
                     if e.get("event") == "plan_call" and e.get("conversation_id") == key_hex), {})
        kept = workcopy_state.recorded(Path(origin_dir))["candidates"]
    except Exception:  # noqa: BLE001 - unreadable: not known to be kept
        return True, False
    if call.get("round") is None and call.get("candidate_id"):
        from harness.host import journal

        built = (r.get("result") for r in read_jsonl(Path(origin_dir) / journal.FILE)
                 if r.get("event") == "finished") if (Path(origin_dir) / journal.FILE).is_file() \
            else ()
        if any(isinstance(b, dict) and b.get("commit") and b.get("patch") is not None
               and b.get("candidate_id") == call["candidate_id"] for b in built):
            return True, True
    return True, any(c.get("commit") and c.get("kept", True) is not False
                     and c.get("round") == call.get("round")
                     and c.get("builder_id") == call.get("builder_id") for c in kept)


# The answer model of each pipeline role that runs on a plan, from
# ``harness.agents.schemas`` (missing names are skipped).
def role_schemas() -> dict:
    from harness.agents import schemas as S

    out = {}
    for role, name in (("rnd_compare", "CompareOut"), ("test_engineer", "AcceptanceTestsOut"),
                       ("builder", "BuilderOut"), ("security_reviewer", "VerdictOut"),
                       ("architecture_reviewer", "VerdictOut"), ("synthesizer", "SynthesisOut"),
                       ("planner", "PlanOut"), ("escalation", "EscalationOut"),
                       ("dependency_check", "DependencyOut"),
                       ("browser_acceptance", "BrowserAcceptanceOut"),
                       ("visual_inspector", "VisualInspectionOut"),
                       ("helper", "HelperOut"),
                       ("documentation", "DocumentationOut")):
        model = getattr(S, name, None)
        if model is not None:
            out[role] = model
    return out
