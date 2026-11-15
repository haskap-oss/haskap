# harness/ui/troubleshooting.py
# Purpose: Builds the troubleshooting summary and downloadable report of a run or a conversation from its records.
# Used by: harness.ui.server, harness.ui.reader, harness.ui.story, harness.ui.run_graph,
#   harness.cli, and 5 other modules.
#
# The troubleshooting summary of a run or a conversation, read from what was recorded.
# One builder serves both the page's Troubleshooting entry and the report a person
# downloads (harness.ui.server), so what is read and what is handed over cannot differ.
# For a run it says what failed, which agent on which model and connection, what work
# was saved, what can be done about it, which fallbacks happened and why, which limits
# were hit, what spending was approved and spent, how a picture was read, the tree of
# helpers with each one's model and connection, and whether the record itself is whole.
# Only recorded history: every fact comes from the run's own files (audit log, spans,
# proxy and request logs, billing records, checkpoints, delegation tree, saved
# definition); nothing is taken from today's profiles, connections, catalogue or
# configuration to describe what ran. The exceptions are labelled where they appear:
# "now" (what can be done from here, as of the report) and the checkout's current
# branch. Display names of models and agent profiles come from this version's catalogue
# and profiles (an id they do not know is shown in words). Records are read as plain
# dicts, so another schema version, an unknown event or a missing field reads as what it
# is; a damaged line is skipped and named; a file that is missing, unreadable or too
# large is listed under "gaps". Nothing here writes a run's files; a read refused because
# an agent changed a file's mode restores owner access first (harness.record.jsonl
# through harness.record.reclaim), the content untouched. Secrets are removed afterwards
# by the caller over the whole result (UIState applies harness.record.redaction.Redactor
# to the report).

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import re
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from harness.record import jsonl, operations

REPORT_VERSION = 2

# What the run directory may hold, for the evidence list: (file, what it is).
EVIDENCE = (
    ("audit.jsonl", "decision trail"), ("spans.jsonl", "model calls and tool use (hash-chained)"),
    ("proxy.jsonl", "every model request the egress proxy made"),
    ("requests.jsonl", "what each request was admitted to send"),
    ("request_ledger.jsonl", "the run's model-request limit and every request counted against it"),
    ("hooks.jsonl", "guard decisions on tool calls"), ("billing.jsonl", "billing transitions"),
    ("research.jsonl", "web searches"), ("workflow.json", "the definition the run started with"),
    ("prices.json", "the prices the run charged at"), ("heartbeat.json", "liveness"),
    ("archive.json", "the archive marker"), ("continuation.json", "how a plan-limit pause continues"),
    ("authorisations.jsonl", "approvals of more spending or a continuation"),
    ("delegations/tree.json", "the helper tree"),
    ("evidence_reruns.jsonl", "each evidence re-run's output (bounded, redacted)"),
)
# Files hashed for the evidence list and summarised from; above this size a
# file is listed but not read into the summary (and said not to be).
SUMMARY_CAP = 64 << 20
SPANS_CAP = 48 << 20
# Entries kept per list, so one runaway log cannot make an unreadable report.
LIST_CAP = 200

# A connection (an adapter id) as a person names it. Static words, not state.
CONNECTION = {
    "anthropic": "Anthropic API", "claude-code": "Claude subscription",
    "openai": "OpenAI API", "chatgpt": "ChatGPT plan",
    "glm": "GLM API", "glm-coding": "GLM Coding Plan",
    "kimi": "Kimi Platform API", "kimi-code": "Kimi Code",
    "local": "Local model",
}
# Kimi Code reached through the Kimi sign-in (Kimi's own CLI, ``kimi_via``
# ``signin``), not a membership key: a plan call names it by its runtime, and a
# run that used it says so in ``billing_routes`` (``SIGNED_IN``).
KIMI_SIGNIN = "Kimi Code (Kimi sign-in)"
# The routes of the run being described that it reached through a sign-in, set
# while one run's report or page is built (``signed_in_routes``).
SIGNED_IN: ContextVar[frozenset[str]] = ContextVar("haskap_signed_in_routes", default=frozenset())
# The plan runtime a plan call names, as the connection that served it.
PLAN_RUNTIME_ROUTE = {"claude-code": "claude-code", "openai": "chatgpt", "chatgpt": "chatgpt",
                      "glm-coding": "glm-coding", "kimi-code": "kimi-code",
                      "kimi-code-signin": "kimi-code"}

# The failure kinds that are a limit: a connection that will take work again.
LIMIT_KINDS = frozenset({"allowance_exhausted", "usage_limit", "rate_limited", "rate_limit",
                         "rate_limit_unknown"})
PROBLEM_RANK = {"request_bound": 0, "run_failed": 1, "chain_exhausted": 2, "plan_limit": 3, "spending": 4, "context": 5,
                "agent_failed": 6, "provider_error": 7, "helper": 8, "integrity": 9, "record": 10,
                # A composed plan's chain (``workflows_of``).
                "workflow_handoff": 1, "workflow_chain": 11}

# --- plain words: what a person reads instead of the harness's own identifiers.
# Static words keyed by the identifiers records use; they describe, they do not
# read any setting.

# Why a connection could not take the work (a failure kind, as classified).
KIND_WORDS = {
    "allowance_exhausted": "the usage allowance was reached",
    "usage_limit": "the usage limit was reached",
    "rate_limited": "requests stayed rate-limited",
    "rate_limit": "requests stayed rate-limited",
    "rate_limit_unknown": "a rate limit of an unknown kind persisted",
    "auth_expired": "the credentials were refused",
    "model_unsupported": "the connection does not offer this model",
    "permission_refused": "the connection refused permission",
    "provider_outage": "the provider's service failed",
    "connection_ambiguous": "the connection was interrupted",
    "role_failed": "the agent's own work failed",
    "request_bound": "the agent used all the requests it was allowed",
    "allowance_insufficient": "the API spending limit left could not take the call",
    "allowance_used": "the API spending limit was used up",
    "plan_limit": "a usage limit was reached",
    "not_admitted": "the API spending limit did not admit the calls",
    "route_unavailable": "the connection could not be used",
    "constraint": "a check ruled the entry out",
    "credentials_refused": "no connection in the agent's chain could be used",
}
# Where an agent's work is billed, as the billing records name it.
BILLING_WORDS = {"plan": "the plan", "subscription": "the plan", "paused": "paused", "api": "API keys",
                 "api_fallback": "API keys within the approved allowance"}
BILLING_MOVES = {
    ("plan", "paused"): "Moved from the plan to paused",
    ("paused", "api_fallback"): "Continued on API keys within the approved allowance",
    ("plan", "api_fallback"): "Moved from the plan to API keys within the approved allowance",
    ("api_fallback", "paused"): "Moved from API keys to paused",
    ("api", "paused"): "Moved from API keys to paused",
    ("", "paused"): "Paused before any call of this agent",
}
# What a chain move had to check about the entry it moved to.
CHECK_WORDS = {"capability": "the model can do this agent's work", "availability": "the connection is available",
               "permitted": "the connection is turned on (Use this connection)", "spending": "the allowance admits the call",
               "independence": "the reviewer stays independent of the work it reviews"}
# How a role ended, as a person says it.
OUTCOME_WORDS = {"ok": "finished", "error": "failed", "stuck": "stopped (stuck)", "interrupted": "interrupted",
                 "paused": "paused with its work saved", "handed_off": "handed to another connection",
                 "replayed": "replayed, no new model call"}
# A model family as a person reads it.
FAMILY_WORDS = {"anthropic": "Anthropic", "openai": "OpenAI", "zai": "Z.ai (GLM)", "moonshot": "Moonshot (Kimi)",
                "deepseek": "DeepSeek", "qwen": "Qwen", "unknown": "an unknown family"}
# The agents a run names by slot, for a record with no saved definition.
SLOT_NAMES = {"research": "Research", "coordinator": "Coordinator", "security-reviewer": "Security reviewer",
              "design-reviewer": "Architecture reviewer", "dependency-check": "Dependency check",
              "escalation": "Escalation summary", "test-engineer": "Test engineer",
              "browser-acceptance": "Browser acceptance", "visual-inspector": "Visual inspector",
              "spec": "Task Planner", "evaluator": "Evaluator", "documentation": "Documentation"}


# ---------------------------------------------------------------- small helpers

# Returns v as text (JSON when not a string, "" for None), cut to cap characters.
def _s(v: Any, cap: int = 600) -> str:
    return "" if v is None else (v if isinstance(v, str) else json.dumps(v, default=str))[:cap]


# Returns v as a float, 0.0 when it is not a number.
def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# Returns v as an int, 0 when it is not one.
def _i(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


# Returns v when it is a list, else [].
def _list(v: Any) -> list:
    return v if isinstance(v, list) else []


# Returns v when it is a dict, else {}.
def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


# Returns a connection's name from its adapter id; an unknown id is shown as recorded.
# Kimi Code, in a run that reached it through the Kimi sign-in (the SIGNED_IN context
# variable, or the "kimi-code-signin" id), is named KIMI_SIGNIN.
def connection_of(route: str) -> str:
    if route == "kimi-code-signin" or (route == "kimi-code" and route in SIGNED_IN.get()):
        return KIMI_SIGNIN
    return CONNECTION.get(route, route)


# Returns the connection a plan call's runtime name stands for, by name.
def plan_connection(runtime: str) -> str:
    if runtime == "kimi-code-signin":
        return KIMI_SIGNIN
    return connection_of(PLAN_RUNTIME_ROUTE.get(runtime, runtime))


# Returns the routes a run reached through a sign-in rather than a key, from its own
# records only: billing_routes with kimi_via "signin", or a plan_call whose provider is
# "kimi-code-signin" (both give "kimi-code").
def signed_in_routes(records: Iterable[dict]) -> frozenset[str]:
    out: set[str] = set()
    for e in records:
        ev = e.get("event")
        if (ev == "billing_routes" and e.get("kimi_via") == "signin") or (
                ev == "plan_call" and e.get("provider") == "kimi-code-signin"):
            out.add("kimi-code")
    return frozenset(out)


# Returns an API connection by name from the provider, or else the model id's prefix;
# an unknown one is "<name> API", none at all "".
def api_connection(provider: str, model: str = "") -> str:
    name = provider or model.split("/", 1)[0]
    return connection_of(name) if name in CONNECTION else (f"{name} API" if name else "")


# Returns the model family of a model id (harness.review.families.model_family), or ""
# when it cannot be read.
def family_of(model: str) -> str:
    try:
        from harness.review.families import model_family

        return model_family(model or "")
    except Exception:  # noqa: BLE001 - a label
        return ""


# Returns an epoch time as ISO 8601 UTC to the second, or "" when it is not one.
def iso_of(epoch: Any) -> str:
    try:
        from datetime import UTC, datetime

        return datetime.fromtimestamp(float(epoch), UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


# Returns the file's SHA-256 hex digest, or "" when it cannot be read or is larger than
# cap bytes.
def sha256_of(path: Path, cap: int = 1 << 30) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            read = 0
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                read += len(chunk)
                if read > cap:
                    return ""
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


# ------------------------------------------------------------------ the files

# A run directory's records, read tolerantly and at most once each (jsonl.read_tolerant),
# remembering what was wrong with each so the summary can say what it could not see.
class Files:
    # Starts with no files read.
    def __init__(self, run_dir: Path) -> None:
        self.dir = Path(run_dir)
        self.read: dict[str, jsonl.Tolerant] = {}

    # Returns a JSONL file's tolerant read, read once and remembered (with the cap of the
    # first read).
    def lines(self, name: str, cap: int = SUMMARY_CAP) -> jsonl.Tolerant:
        if name not in self.read:
            self.read[name] = jsonl.read_tolerant(self.dir / name, cap=cap)
        return self.read[name]

    # Returns (object, problem): the file's JSON object (read up to 8 MiB) and "", or None
    # and why there is none (missing, unreadable, not JSON, not an object).
    def json(self, name: str) -> tuple[dict | None, str]:
        try:
            text = jsonl.read_text_safely(self.dir / name, cap=8 << 20)
        except FileNotFoundError:
            return None, "missing"
        except (OSError, ValueError) as exc:
            return None, f"unreadable ({exc})"
        try:
            body = json.loads(text)
        except ValueError:
            return None, "damaged (not JSON)"
        return (body, "") if isinstance(body, dict) else (None, "damaged (not an object)")


# Builds the evidence list: one row per EVIDENCE file (present or not, size, SHA-256,
# record count, damaged lines, unfinished last line, the spans chain result) and one
# per record folder present. A symlink or a non-regular file is listed, not read.
def _inventory(files: Files, spans_chain: dict | None) -> list[dict]:
    out = []
    for name, what in EVIDENCE:
        path = files.dir / name
        row: dict[str, Any] = {"file": name, "what": what, "present": False}
        try:
            st = path.lstat()
        except OSError:
            out.append(row)
            continue
        row["present"] = True
        row["bytes"] = st.st_size
        if path.is_symlink() or not path.is_file():
            row["problem"] = "not a regular file; not read"
            out.append(row)
            continue
        row["sha256"] = sha256_of(path)
        if name.endswith(".jsonl"):
            got = files.read.get(name) or jsonl.read_tolerant(path, cap=SUMMARY_CAP)
            row["records"] = len(got.records)
            if got.problems:
                row["damaged_lines"] = [p["line"] for p in got.problems[:20]]
            if got.incomplete:
                row["unfinished_last_line"] = True
            if got.unreadable:
                row["problem"] = got.unreadable
        elif name.endswith(".json"):
            _body, bad = files.json(name)
            if bad:
                row["problem"] = bad
        if name == "spans.jsonl" and spans_chain is not None:
            row["chain"] = spans_chain
        out.append(row)
    for sub, what in (("checkpoints", "pause checkpoints"), ("delegations", "helper records"),
                      ("specialists", "specialist evidence")):
        d = files.dir / sub
        if d.is_dir() and not d.is_symlink():
            names = sorted(p.name for p in d.iterdir() if p.is_file())
            out.append({"file": sub + "/", "what": what, "present": True, "files": len(names)})
    return out


# Checks spans.jsonl's hash chain (each record's _prev and _hash, recomputed with
# harness.record.observability's digest) without raising.
# Returns: {"ok", "detail"} with ok None when the file could not be read (too large,
#   not a regular file) and False on the first broken or damaged record; None when there
#   is no such file.
def verify_spans(files: Files) -> dict | None:
    from harness.record import observability as obs

    got = files.lines("spans.jsonl", cap=SPANS_CAP)
    if got.missing:
        return None
    if got.unreadable:
        return {"ok": None, "detail": f"not checked: {got.unreadable}"}
    if got.problems:
        return {"ok": False, "detail": f"line {got.problems[0]['line']} is not a JSON object"}
    prev = obs._GENESIS
    for i, rec in enumerate(got.records):
        body = {k: v for k, v in rec.items() if k not in ("_prev", "_hash")}
        try:
            expected = obs._digest(prev, obs.Span(**body).model_dump_json())
        except Exception:  # noqa: BLE001 - any decode failure is what tampering looks like
            return {"ok": False, "detail": f"record {i} is not a valid span"}
        if rec.get("_prev") != prev:
            return {"ok": False, "detail": f"record {i} does not chain to its predecessor"}
        if rec.get("_hash") != expected:
            return {"ok": False, "detail": f"record {i} has been modified since it was written"}
        prev = rec["_hash"]
    return {"ok": True, "detail": f"chain intact across {len(got.records)} spans"
            + (" (the last line is unfinished)" if got.incomplete else "")}


# ------------------------------------------------------------------ the audit

# The audit log as dicts, grouped by event name.
class Audit:
    # Groups the tolerant read's records by event name.
    def __init__(self, got: jsonl.Tolerant) -> None:
        self.got = got
        self.records = got.records
        self.by: dict[str, list[dict]] = {}
        for r in got.records:
            self.by.setdefault(_s(r.get("event")), []).append(r)

    # Returns the records of the given events; for more than one name, merged in timestamp order.
    def of(self, *names: str) -> list[dict]:
        out: list[dict] = []
        for n in names:
            out += self.by.get(n, [])
        return sorted(out, key=lambda r: _s(r.get("ts"))) if len(names) > 1 else out

    # Returns the first audit record, or {}.
    @property
    def head(self) -> dict:
        return self.records[0] if self.records else {}

    # Returns the last record of event name, or {}.
    def last(self, name: str) -> dict:
        got = self.by.get(name) or [{}]
        return got[-1]


# Returns the event names harness.record.events knows, or an empty set when they cannot be read.
def _known_event_names() -> frozenset[str]:
    try:
        from harness.record import events

        return frozenset(events.EVENTS)
    except Exception:  # noqa: BLE001
        return frozenset()


# ---------------------------------------------------------------- the sections

# Returns one "problems" row; empty extra values are left out and the message is cut
# to 800 characters.
def _problem(at: Any, kind: str, label: str, *, agent: str = "", role: str = "", model: str = "",
             connection: str = "", billing: str = "", message: str = "", source: str = "",
             **extra: Any) -> dict:
    return {"at": _s(at), "kind": kind, "label": label, "agent": agent, "role": role, "model": model,
            "connection": connection, "billing": billing, "message": _s(message, 800),
            "source": source, **{k: v for k, v in extra.items() if v not in (None, "", [], {})}}


# Returns who a record is about: (role, builder id, candidate id, round). The stage is
# left out: a proxy row carries none.
def _identity(r: dict) -> tuple:
    return (_s(r.get("role")), _s(r.get("builder_id")), _s(r.get("candidate_id")), _s(r.get("round")))


# One id per agent in a report: the id the run's saved definition gives it
# ("builder-a", "research"), whichever id a record names it by. A builder's calls are
# recorded under the builder id the run compiled (a function of its model) while its
# chain events name the agent; the two are joined from the records that carry both and
# from the saved definition, so a report never shows one agent under two names. A record
# that names nobody the definition knows keeps the name it was recorded with. It is also
# the one place that turns those ids into names a person reads (label, model) and cleans
# free text of them (text), so the readable summary carries no identifier; the ids stay
# in the technical details and the downloaded report.
class AgentIds:
    # Joins builder ids and roles to agent ids from the audit's call and chain records and
    # the saved definition (a role named by two agents is not joined), then names the agents.
    def __init__(self, audit: Audit, workflow: dict | None) -> None:
        self.by_builder: dict[str, str] = {}
        self.by_role: dict[str, str] = {}
        clash: set[str] = set()
        for e in audit.of("plan_call", "call_dispatched", "chain_transition", "chain_exhausted"):
            aid, bid, role = _s(e.get("agent_id")), _s(e.get("builder_id")), _s(e.get("role"))
            if aid and bid:
                self.by_builder.setdefault(bid, aid)
            elif aid and role and self.by_role.setdefault(role, aid) != aid:
                clash.add(role)
        params = _dict(_dict(workflow).get("parameters"))
        agents = _dict(params.get("agents"))
        with contextlib.suppress(Exception):      # names, not a dependency of the report
            from harness.workflow import agents as wa

            for bid, b in wa.builder_ids_of(params).items():
                self.by_builder.setdefault(bid, b["slot"])
            from harness.workflow.resolve import ROLE_SLOTS

            for role, slots in ROLE_SLOTS.items():
                mine = [s for s in slots if isinstance(agents.get(s), dict) and not agents[s].get("parent")]
                if len(mine) == 1:
                    self.by_role.setdefault(role, mine[0])
        for role in clash:
            self.by_role.pop(role, None)
        self._labels: dict[str, str] = {}
        self._models: dict[str, str] = {}
        self._subs_cache: list | None = None
        self._seen = {_s(r.get(k)) for r in audit.records for k in ("agent_id", "builder_id") if r.get(k)}
        # Who leads whom, for ``path``: an agent's (or a helper request's) lead
        # by id, or for a request a top-level agent made, (its role, its label).
        self._up: dict[str, str] = {}
        self._top: dict[str, tuple[str, str]] = {}
        self._node_of: dict[str, str] = {}
        self._template: dict[str, str] = {}
        self._name_the_agents(agents, audit)

    # Fills the labels and the lead links: top-level agents by profile name (told apart when
    # two share one, and a Lead Reviewer by which review it leads), declared helpers,
    # requested helpers by template (a second request of one template says so), and builder
    # ids by the helper they ran as. A record without agent definitions falls back to
    # SLOT_NAMES.
    def _name_the_agents(self, agents: dict, audit: Audit) -> None:
        profiles: dict = {}
        with contextlib.suppress(Exception):
            from harness.runtime.agent_profiles import BY_ID as profiles
        base = {aid: (profiles[_s(a.get("profile"))].name if _s(_dict(a).get("profile")) in profiles
                      else _pretty(aid)) for aid, a in agents.items()}
        top = [aid for aid, a in agents.items() if not _dict(a).get("parent")]
        same = Counter(base[a] for a in top)
        for aid in top:
            name, tail = base[aid], re.search(r"-([ab])$", aid)
            # A Lead Reviewer says which review it leads, as Activity names it.
            if same[name] > 1 or (_s(_dict(agents[aid]).get("profile")) == "lead-reviewer"
                                  and aid in ("security-reviewer", "design-reviewer")):
                name += (" " + tail.group(1).upper() if tail
                         else " (security)" if aid == "security-reviewer"
                         else " (architecture)" if aid == "design-reviewer"
                         else f" {1 + [x for x in top if base[x] == base[aid]].index(aid)}")
            self._labels[aid] = name
        kids: dict[tuple, list[str]] = {}
        for aid, a in agents.items():
            if _dict(a).get("parent"):
                kids.setdefault((_s(a.get("parent")), base[aid]), []).append(aid)
                self._up[aid] = _s(a.get("parent"))
        for (_parent, name), group in kids.items():
            for i, aid in enumerate(group, 1):
                self._labels[aid] = f"{name} {i}" if len(group) > 1 else name
        # The helpers a run asked for: each request is named for the template it
        # used, and a second request of one template says so. A request recorded
        # again (a resumed run takes it over) is the same request.
        used: Counter[str] = Counter()
        for e in audit.of("delegation_requested"):
            node, tmpl = _s(e.get("node_id")), _s(e.get("agent"))
            if not node or node in self._labels:
                continue
            nm = self._labels.get(tmpl) or _helper_name(node, tmpl)
            used[nm] += 1
            self._labels[node] = nm if used[nm] == 1 else f"{nm} (request {used[nm]})"
            self._template[node] = tmpl
            if _s(e.get("parent_node")):
                self._up[node] = _s(e.get("parent_node"))
            else:
                self._top[node] = (_s(e.get("parent_role")), _s(e.get("parent")))
        for e in audit.of("delegation_admitted", "delegation_routed"):
            bid, node = _s(e.get("builder_id")), _s(e.get("node_id"))
            if bid and node in self._labels:
                self._labels.setdefault(bid, self._labels[node])
                self._node_of.setdefault(bid, node)
        if not any(_dict(a) for a in agents.values()):
            seen_b = {i for i in self._seen if re.fullmatch(r"builder-[ab]", i)}
            for slot, nm in SLOT_NAMES.items():
                self._labels.setdefault(slot, nm)
            if "builder-b" in seen_b:
                self._labels.update({"builder-a": "Builder A", "builder-b": "Builder B"})
            else:
                self._labels.setdefault("builder-a", "Builder")

    # Returns the name a person reads for an agent id (a slot, a compiled builder id, a
    # helper's node id), else SLOT_NAMES' name, else the id in words ("" for none).
    def label(self, ident: Any) -> str:
        ident = _s(ident)
        if not ident:
            return ""
        got = self._labels.get(ident) or self._labels.get(self.by_builder.get(ident, ""))
        return got or SLOT_NAMES.get(ident) or _pretty(ident)

    # Returns the label for this role and builder id (the role's name when the definition
    # names no agent for it).
    def label_of(self, role: str, builder_id: str) -> str:
        if builder_id:
            return self.label(builder_id)
        aid = self.by_role.get(role)
        return self.label(aid) if aid else _role_name(role)

    # Returns an agent's name when shown on its own: its leads and each helper in between,
    # then its own ("Lead Reviewer (architecture) › Lead Reviewer › Review helper 1"); an agent
    # with no lead is its label.
    def path(self, ident: Any) -> str:
        cur = _s(ident)
        cur = self._node_of.get(cur, cur)
        parts: list[str] = []
        seen: set[str] = set()
        while cur and cur not in seen:
            seen.add(cur)
            parts.append(self.label(cur))
            if cur in self._top:
                parts.append(self.asker(*self._top[cur]))
                break
            cur = self._up.get(cur, "")
        return " › ".join(p for p in reversed(parts) if p)

    # Returns the top-level agent that asked for a helper, by the label its request recorded
    # (a builder id, an agent id, or "<role> of <candidate>") and its role.
    def asker(self, role: str, label: str) -> str:
        known = label in self._labels or label in self.by_builder
        return (self.label(label) if known else self.label_of(role, "") if role else "") or self.label(label)

    # Returns a helper's assignment as a person reads it: without the "[helper <id>]" tag and
    # with other identifiers replaced (text), cut to 4000 characters.
    def assignment(self, task: Any, node: Any) -> str:
        out, tmpl = _s(task, 4000), self._template.get(_s(node), "")
        # Its own tag, or for a request no template answered, the tag of what it asked for.
        out = re.sub(r"\s*\[helper " + (re.escape(tmpl) if tmpl else r"[^\]\s]+") + r"\]", "", out)
        return self.text(out, cap=4000)

    # Returns a model reference by the catalogue's name (_model_name), remembered so text()
    # replaces it too ("" for none).
    # Side effects: Invalidates the substitution cache on a new reference.
    def model(self, ref: Any) -> str:
        ref = _s(ref)
        if not ref:
            return ""
        if ref not in self._models:
            self._models[ref] = _model_name(ref)
            self._subs_cache = None
        return self._models[ref]

    # Returns free text (cut to cap) with the identifiers a person should not have to read
    # replaced by names: model references, agent ids, connection ids, failure kinds and
    # other snake_case words. Anything else is left as written.
    def text(self, value: Any, cap: int = 800) -> str:
        out = _s(value, cap)
        if not out:
            return ""
        for pat, repl in self._subs():
            out = pat.sub(repl, out)
        return out

    # Returns the (pattern, replacement) pairs text() applies, longest token first; built
    # once and rebuilt only after model() meets a new reference.
    def _subs(self) -> list:
        if self._subs_cache is not None:
            return self._subs_cache
        # An id is a whole token: not the start of a longer dotted one
        # (``design.claude`` in ``design.claude.writer``), though a sentence may end after it.
        lead, tail = r"(?<![\w/.-])", r"(?![\w/-]|\.[\w-])"
        subs: list[tuple[re.Pattern, Any]] = []
        known = {**{i: "" for i in self._seen}, **self._labels}

        # Replaces "no helper named '<x>'" with "no helper by the name it gave" unless x is a
        # known agent.
        def unknown_helper(m: re.Match) -> str:
            # The delegation tree's refusal of a helper nobody configured
            # (harness.delegation): the name the agent made up is not one to read.
            return m.group(0) if m.group(2) in known else "no helper by the name it gave"

        subs.append((re.compile(r"no helper named (['\"])([^'\"]+)\1"), unknown_helper))
        # A name under a lead's id that the definition does not declare
        # (``design.claude.writer``): what an agent asked for, not an agent.
        leads = {v for k, v in self._up.items() if k not in self._template and re.search(r"[-._]", v)}
        for lid in sorted(leads, key=len, reverse=True):
            # Replaces a name under a lead's id that the definition does not declare with "a helper
            # not configured under <lead>" unless it is known.
            def unconfigured(m: re.Match, lid: str = lid) -> str:
                return m.group(0) if m.group(0) in known else f"a helper not configured under {self.label(lid)}"
            subs.append((re.compile(lead + re.escape(lid) + r"(?:\.[\w-]+)+" + tail), unconfigured))

        # Adds a whole-token substitution of token by repl (ignored when either is empty).
        def add(token: str, repl: str, after: str = tail) -> None:
            if token and repl:
                subs.append((re.compile(lead + re.escape(token) + after), lambda _m, r=repl: r))

        refs = set(self._models) | _catalogue_refs()
        for ref in sorted(refs, key=len, reverse=True):
            add(ref, self.model(ref) if ref in self._models else _model_name(ref))
        bare: dict[str, set[str]] = {}
        for ref in refs:
            bare.setdefault(ref.split("/", 1)[-1], set()).add(self._models.get(ref) or _model_name(ref))
        for token, names in sorted(bare.items(), key=lambda kv: len(kv[0]), reverse=True):
            if re.search(r"[-.\d]", token):
                add(token, min(names, key=len))
        for ident, nm in sorted({**{i: self.label(i) for i in self._seen}, **self._labels}.items(),
                                key=lambda kv: len(kv[0]), reverse=True):
            if re.search(r"[-._]", ident):
                add(ident, nm)
        for route, nm in sorted(CONNECTION.items(), key=lambda kv: len(kv[0]), reverse=True):
            add(route, nm, tail if "-" in route else r"(?![\w/.-])")
        for kind, words in sorted(KIND_WORDS.items(), key=lambda kv: len(kv[0]), reverse=True):
            add(kind, words)
        for state, words in BILLING_WORDS.items():
            if "_" in state:
                add(state, words)
        subs.append((re.compile(r"(?<=GLM Coding Plan) plan\b"), lambda _m: ""))
        # A role's id (``security_reviewer``) as the agent this run gives it
        # to, or the role's name: before the snake_case words below.
        for role in sorted(_role_names(), key=len, reverse=True):
            add(role, self.label_of(role, ""))
        # What is left of the harness's own snake_case words reads as words.
        subs.append((re.compile(r"(?<![\w/.-])[a-z]+(?:_[a-z0-9]+)+(?![\w/.-])"), _unscore))
        self._subs_cache = subs
        return subs

    # Returns the agent's id in this report: the definition's id for a builder id or role,
    # else the builder id as recorded, else the role's name.
    def name(self, role: str, builder_id: str) -> str:
        if builder_id:
            return self.by_builder.get(builder_id, builder_id)
        return self.by_role.get(role) or _role_name(role)


# Returns a snake_case word with underscores as spaces.
def _spaced(value: Any) -> str:
    return re.sub(r"_", " ", _s(value))


# Returns a regex match's text with underscores as spaces.
def _unscore(match: re.Match) -> str:
    return _spaced(match.group(0))


# Returns an id nobody named, as words ("builder-a" as "Builder A").
def _pretty(ident: str) -> str:
    words = [w for w in re.split(r"[-_.\s]+", _s(ident)) if w]
    if not words:
        return _s(ident)
    return " ".join([words[0][:1].upper() + words[0][1:]] + [w.upper() if len(w) == 1 else w for w in words[1:]])


# Returns a helper's name from its place in the tree when its template is not named
# ("h2.1" is "Helper 2.1").
def _helper_name(node: str, template: str) -> str:
    num = re.sub(r"^[a-z]+", "", node)
    return f"Helper {num}" if num else "Helper"


# Returns a model as a person reads it: the catalogue's name (also for an id given
# without its connection), else the id's own words ("claude-sonnet-5" as "Claude Sonnet 5").
def _model_name(ref: str) -> str:
    with contextlib.suppress(Exception):      # a label, not a dependency
        from harness.catalog.enforcement import known_models, model_info

        named = model_info(ref).get("name")
        if not named and "/" not in ref:
            # A model a record names without its connection (a checkpoint's ``glm-5.3``):
            # the catalogue's shortest name for it.
            named = min((str(model_info(m).get("name")) for m in known_models()
                         if m.split("/", 1)[-1] == ref and model_info(m).get("name")), key=len, default="")
        if named:
            return str(named)
    toks = ref.split("/")[-1].split("-")
    out: list[str] = []
    i = 0
    while i < len(toks):
        w = toks[i]
        if w in ("gpt", "glm") and i + 1 < len(toks):
            out.append(w.upper() + "-" + toks[i + 1])
            i += 2
            continue
        if w.isdigit() and out and re.fullmatch(r"\d+", toks[i - 1] if i else ""):
            out[-1] += "." + w
        else:
            out.append(w if w[:1].isdigit() else w[:1].upper() + w[1:])
        i += 1
    return " ".join(out)


# Returns every model reference the catalogue knows (empty when it cannot be read).
def _catalogue_refs() -> set[str]:
    try:
        from harness.catalog.enforcement import known_models

        return set(known_models())
    except Exception:  # noqa: BLE001
        return set()


# Returns a role's display name (reader.ROLE_NAME), or the role itself.
def _role_name(role: str) -> str:
    try:
        from harness.ui import reader

        return reader.ROLE_NAME.get(role, role)
    except Exception:  # noqa: BLE001
        return role


# Returns ids.name(role, builder_id), or without ids the builder id or the role's name.
def _agent_name(role: str, builder_id: str, ids: AgentIds | None = None) -> str:
    if ids is not None:
        return ids.name(role, builder_id)
    return builder_id or _role_name(role)


# Returns AgentIds for a run, from its audit log and saved definition.
def agent_ids_of(run_dir: Path, workflow: dict | None = None) -> AgentIds:
    return AgentIds(Audit(jsonl.read_tolerant(Path(run_dir) / "audit.jsonl")), workflow)


# Stages with no budget line of their own (harness.ui.team.STAGES names the rest).
_STAGE_EXTRA = {"plan": "Planning", "spec": "Task planning"}


# Returns a budget stage ("review", "dependency_check") as a person reads it.
def stage_name(stage: Any) -> str:
    from harness.ui.team import STAGES

    st = _s(stage)
    return STAGES.get(st) or _STAGE_EXTRA.get(st) or _pretty(st)


# Returns a spending stop's recorded detail (harness.record.budget) as a person reads it:
# stages, agents and models by name (ids default to role and catalogue names) and
# "call(s)" counted; the record itself keeps the ids.
def budget_text(detail: Any, ids: AgentIds | None = None) -> str:
    out = _s(detail, 1200)
    if not out:
        return ""
    out = re.sub(r"(\bthe )?stage '(\w+)'", lambda m: (m.group(1) or "") + stage_name(m.group(2))
                 .lower() + " stage", out)
    if ids is None:          # no run's names to hand: the role and catalogue names
        ids = AgentIds(Audit(jsonl.parse_tolerant("")), None)
    out = ids.text(out, cap=1200)
    out = re.sub(r"\b(\d+) (.+?) call\(s\)",
                 lambda m: f"{m.group(1)} {m.group(2)} call{'' if m.group(1) == '1' else 's'}", out)
    return out[:1].upper() + out[1:]


# Returns the display names of roles whose ids contain an underscore ({} on error).
def _role_names() -> dict[str, str]:
    try:
        from harness.ui import reader

        return {k: v for k, v in reader.ROLE_NAME.items() if "_" in k}
    except Exception:  # noqa: BLE001
        return {}


# Collects every model call the run made, by call id, from what recorded it: its
# admission (call_dispatched), its charge (call_charged), a plan call's own record and
# the proxy's rows (the connection and billing that carried it, and how each request
# ended).
# Returns: {call id: call dict}.
def calls_of(audit: Audit, proxy: jsonl.Tolerant, spans: jsonl.Tolerant) -> dict[str, dict]:
    calls: dict[str, dict] = {}

    # Returns (creating it) the call record for cid, filling its identity fields from r.
    def get(cid: str, r: dict) -> dict:
        c = calls.setdefault(cid, {"call_id": cid, "role": "", "builder_id": "", "candidate_id": "",
                                   "round": "", "stage": "", "model": "", "connection": "",
                                   "billing": "", "outcome": "", "usd": None, "tokens": 0,
                                   "requests": 0, "failures": [], "status": [], "at": ""})
        for k in ("role", "builder_id", "candidate_id", "round", "stage"):
            if not c[k] and r.get(k) not in (None, ""):
                c[k] = _s(r.get(k))
        return c

    for r in audit.of("call_dispatched"):
        c = get(_s(r.get("call_id")), r)
        c["model"] = c["model"] or _s(r.get("model"))
        c["at"] = c["at"] or _s(r.get("ts"))
        c["dispatched"] = True
    for r in audit.of("call_charged"):
        c = get(_s(r.get("call_id")), r)
        c["usd"] = _f(r.get("calculated_usd"))
        c["tokens"] = max(c["tokens"], _i(r.get("tokens")))
        c["requests"] = max(c["requests"], _i(r.get("requests")))
        c["outcome"] = c["outcome"] or _s(r.get("outcome"))
        c["charged"] = True
    for r in audit.of("plan_call"):
        c = get(_s(r.get("call_id")), r)
        c["model"] = _s(r.get("model")) or c["model"]
        c["billing"] = "subscription"
        # The connection the call ran on, as the call recorded it; a record
        # without ``route`` names only the runtime, which names the plan.
        c["route"] = _s(r.get("route")) or PLAN_RUNTIME_ROUTE.get(_s(r.get("provider")), _s(r.get("provider")))
        c["connection"] = (plan_connection("kimi-code-signin") if _s(r.get("provider")) == "kimi-code-signin"
                           else connection_of(c["route"]))
        if r.get("agent_id"):
            c["agent_id"] = _s(r.get("agent_id"))
            c["entry_index"] = r.get("entry_index")
        c["outcome"] = _s(r.get("outcome")) or c["outcome"]
        c["tokens"] = max(c["tokens"], _i(r.get("input_tokens")) + _i(r.get("output_tokens")))
        c["requests"] = max(c["requests"], _i(r.get("requests")))
        c["at"] = c["at"] or _s(r.get("ts"))
        if r.get("failure"):
            c["failures"].append({"kind": _s(r.get("failure")), "source": "plan_call"})
        c["plan"] = True
        c["resumed"] = bool(r.get("resumed"))
        c["handoff"] = bool(r.get("handoff"))
    for row in proxy.records:
        cid = _s(row.get("call_id"))
        if not cid:
            continue
        c = get(cid, row)
        c["billing"] = c["billing"] or _s(row.get("billing"))
        if not c["connection"]:
            c["connection"] = api_connection(_s(row.get("provider")), _s(row.get("model")))
            c["route"] = _s(row.get("provider"))
        c["model"] = c["model"] or _s(row.get("model"))
        status = _i(row.get("status"))
        c["status"].append(status)
        fail = row.get("failure")
        if isinstance(fail, dict) and fail:
            c["failures"].append({"kind": _s(fail.get("kind")), "label": _s(fail.get("label")),
                                  "detail": _s(fail.get("detail"), 300), "code": _s(fail.get("code")),
                                  "http_status": status, "reset_at": fail.get("reset_at"),
                                  "source": "proxy"})
        elif status >= 400:
            c["failures"].append({"kind": f"http_{status}", "http_status": status,
                                  "detail": _s(row.get("reason"), 300), "source": "proxy"})
        c["at"] = c["at"] or _s(row.get("ts"))
    # Spans carry the model and provider of a call whose admission was lost.
    for sp in spans.records:
        if sp.get("tool_name") or not sp.get("model"):
            continue
        cid = _s(sp.get("call_id") or (sp.get("attributes") or {}).get("harness.call_id") or "")
        if cid and cid in calls and not calls[cid]["model"]:
            calls[cid]["model"] = _s(sp.get("model"))
    for c in calls.values():
        if not c["billing"]:
            c["billing"] = "api" if c.get("charged") or c.get("dispatched") else ""
        if not c["connection"] and c["model"]:
            c["connection"] = api_connection("", c["model"])
        c["recovered"] = bool(c["failures"]) and any(0 < s < 400 for s in c["status"])
    return calls


# Builds one row per agent identity (role, builder, candidate, round): what ran it
# (model and connection, in the order its calls used them), its calls and failures, how
# it ended and what it cost; spans fill an agent whose calls left no admission or plan
# record. A started agent with no end reads "no end recorded".
# Returns: the rows sorted by start time and name.
def agents_of(audit: Audit, calls: dict[str, dict], spans: jsonl.Tolerant,
              ids: AgentIds | None = None) -> list[dict]:
    rows: dict[tuple, dict] = {}

    # Returns (creating it) the row for record r's identity.
    def row(r: dict) -> dict:
        ident = _identity(r)
        if ident not in rows:
            role, builder, cand, rnd = ident
            rows[ident] = {"agent": _agent_name(role, builder, ids), "role": role, "stage": _s(r.get("stage")),
                           "builder_id": builder, "candidate_id": cand, "round": rnd,
                           "started": "", "ended": "", "outcome": "", "detail": "", "attempts": [],
                           "usd": 0.0, "tokens": 0, "calls": 0, "failures": 0, "invocations": 0}
        return rows[ident]

    for r in audit.of("role_started"):
        a = row(r)
        a["stage"] = a["stage"] or _s(r.get("stage"))
        a["started"] = a["started"] or _s(r.get("ts"))
        a["invocations"] += 1
    for r in audit.of("role_ended"):
        a = row(r)
        a["ended"] = _s(r.get("ts"))
        a["outcome"] = _s(r.get("outcome"))
        a["detail"] = _s(r.get("detail"))
    for c in sorted(calls.values(), key=lambda c: c["at"]):
        a = row(c)
        a["attempts"].append({"call_id": c["call_id"], "model": c["model"], "connection": c["connection"],
                              "billing": c["billing"], "outcome": c["outcome"], "at": c["at"],
                              "usd": c["usd"], "tokens": c["tokens"],
                              "failures": [f.get("kind") or f.get("label") for f in c["failures"]]
                              if c["failures"] else [],
                              "recovered": c["recovered"]})
        a["usd"] = round(a["usd"] + (c["usd"] or 0.0), 6)
        a["tokens"] += c["tokens"]
        a["calls"] += 1
        a["failures"] += len(c["failures"])
    # An agent whose calls left no admission or plan record still has its
    # model spans: the model and provider each agent's call used.
    for sp in spans.records:
        if sp.get("tool_name") or not sp.get("model"):
            continue
        a = row(sp)
        if not a["attempts"]:
            a["attempts"].append({"call_id": "", "model": _s(sp.get("model")),
                                  "connection": api_connection(_s(sp.get("provider")), _s(sp.get("model"))),
                                  "billing": "", "outcome": _s(sp.get("outcome")), "at": _s(sp.get("ts")),
                                  "usd": _f(sp.get("cost_usd")) or None, "tokens": _i(sp.get("tokens_in")) + _i(sp.get("tokens_out")),
                                  "failures": [], "recovered": False, "from": "span"})
            a["calls"] += 1
        if sp.get("error") and not a.get("error"):
            a["error"] = _s(sp.get("error"), 300)
    out = []
    for a in rows.values():
        last = a["attempts"][-1] if a["attempts"] else {}
        a["model"] = last.get("model", "")
        a["connection"] = last.get("connection", "")
        a["billing"] = last.get("billing", "")
        a["family"] = family_of(a["model"]) if a["model"] else ""
        used = []
        for t in a["attempts"]:
            pair = (t["model"], t["connection"])
            if pair not in used and any(pair):
                used.append(pair)
        a["ran_on"] = [{"model": m, "connection": c} for m, c in used]
        if a["started"] and not a["ended"]:
            a["outcome"] = a["outcome"] or "no end recorded"
        out.append(a)
    out.sort(key=lambda a: (a["started"] or "~", a["agent"]))
    return out


# Returns what each agent was set to run on, as the saved definition recorded it at
# Start (parameters.agents: the frozen chain, never today's profile): [{"agent",
# "profile", "parent", "edited", "chain"}]; [] when the definition records no agents.
def configured_of(workflow: dict | None) -> list[dict]:
    params = _dict((workflow or {}).get("parameters"))
    agents = _dict(params.get("agents"))
    out = []
    for agent_id, a in agents.items():
        a = _dict(a)
        chain = [{"route": _s(e.get("route")), "connection": connection_of(_s(e.get("route"))),
                  "model": _s(e.get("model")), "family": _s(e.get("family")) or family_of(_s(e.get("model")))}
                 for e in _list(a.get("chain")) if isinstance(e, dict)]
        out.append({"agent": _s(agent_id), "profile": _s(a.get("profile")),
                    "parent": a.get("parent"), "edited": bool(a.get("edited")), "chain": chain})
    return out


# Returns the stack the run's definition records, or its catalogue template
# (harness.workflow.stack.selected_of); {} when neither is recorded or the lookup fails.
def _selected(workflow: dict | None) -> dict:
    try:
        from harness.workflow import stack

        return stack.selected_of(workflow)
    except Exception:  # noqa: BLE001 - a courtesy, never a reason the report fails
        return {}


# Returns where each slot started, as the run's resolved_routes records said before its
# first call.
def routes_started_of(audit: Audit) -> list[dict]:
    out = []
    for e in audit.of("resolved_routes"):
        for r in _list(e.get("routes")):
            if isinstance(r, dict):
                out.append({"slot": _s(r.get("slot")), "role": _s(r.get("role")), "model": _s(r.get("model")),
                            "route": _s(r.get("route")), "connection": connection_of(_s(r.get("route")))})
    return out


# Returns one side of a transition from a nested {route, model} or from flat
# <which>_route / <which>_model fields, with the connection name and index when present.
def _endpoint(side: Any, e: dict, which: str) -> dict:
    side = _dict(side)
    route = _s(side.get("route") or e.get(f"{which}_route") or "")
    model = _s(side.get("model") or e.get(f"{which}_model") or "")
    out = {"route": route, "connection": connection_of(route) if route else "", "model": model}
    index = side.get("index", e.get(f"{which}_index"))
    if index is not None:
        out["index"] = index
    return out


# Returns the checks a move had to pass ({name: {"ok", "reason"}}), without those that
# did not apply to it.
def _constraints(raw: Any) -> dict[str, dict]:
    out = {}
    for name, c in _dict(raw).items():
        c = _dict(c)
        if c.get("applies", True) is False:
            continue
        out[_s(name)] = {"ok": c.get("ok", True) is not False, "reason": _s(c.get("reason"), 300)}
    return out


# Collects every change of where work ran, in time order, and every chain that ran out.
# Returns: (moves, exhausted). Moves are chain moves (chain_* events), billing moves,
#   reviewer substitutions for independence and helper reroutes; a billing move only
#   billing.jsonl records is added and marked "billing.jsonl only", and one the audit
#   also has gains its failure and route.
def transitions_of(audit: Audit, files: Files,
                   ids: AgentIds | None = None) -> tuple[list[dict], list[dict]]:
    rows: list[dict] = []
    exhausted: list[dict] = []
    for e in audit.records:
        name = _s(e.get("event"))
        if name == "billing_transition":
            rows.append({"at": _s(e.get("ts")), "kind": "billing", "agent": _of_role(_s(e.get("role")), ids),
                         "role": _s(e.get("role")), "model": _s(e.get("model")),
                         "from": {"label": _s(e.get("billed_from"))}, "to": {"label": _s(e.get("billed_to"))},
                         "cause": _s(e.get("reason")), "detail": _s(e.get("detail")),
                         "allowance_usd": _f(e.get("allowance_usd")), "policy": _s(e.get("policy"))})
        elif name == "reviewer_substituted":
            rows.append({"at": _s(e.get("ts")), "kind": "reviewer", "agent": _s(e.get("role")),
                         "role": _s(e.get("role")), "cause": "independence",
                         "detail": _s({k: v for k, v in e.items() if k not in ("ts", "run_id", "event")}, 500)})
        elif name == "delegation_routed" and _s(e.get("reason")) not in ("", "primary"):
            rows.append({"at": _s(e.get("ts")), "kind": "helper", "agent": _s(e.get("node_id")),
                         "role": _s(e.get("agent")), "to": {"route": _s(e.get("route")),
                                                             "connection": connection_of(_s(e.get("route"))),
                                                             "model": _s(e.get("model"))},
                         "cause": _s(e.get("reason")), "in_chain": e.get("in_chain", True),
                         "position": e.get("position")})
        elif name.startswith("chain_") and "exhaust" in name:
            exhausted.append(_exhausted_row(e))
        elif name.startswith("chain_"):
            checks = _constraints(e.get("constraints") or e.get("checks"))
            why = next((c["reason"] for c in checks.values() if not c["ok"] and c["reason"]), "")
            rows.append({"at": _s(e.get("ts")), "kind": "chain", "event": name,
                         "outcome": _s(e.get("outcome")),
                         "agent": _s(e.get("agent_id") or e.get("agent") or e.get("slot") or e.get("node_id")),
                         "role": _s(e.get("role")), "profile": _s(e.get("profile")),
                         "builder_id": _s(e.get("builder_id")), "candidate_id": _s(e.get("candidate_id")),
                         "round": e.get("round"),
                         "from": _endpoint(e.get("from") or e.get("previous"), e, "from"),
                         "to": _endpoint(e.get("to") or e.get("next"), e, "to"),
                         "cause": _cause_text(e.get("cause") or e.get("failure") or e.get("reason")),
                         "cause_detail": _dict(e.get("cause")),
                         "checks": checks, "ruled_out_because": why,
                         "allowance_admitted": e.get("allowance_admitted"),
                         "detail": _s(e.get("detail"), 400)})
    # A helper's move is recorded by its chain (chain_transition) and by the delegation
    # (delegation_routed): the chain's row says it, with its checks, once.
    chained = {(r["agent"], r.get("builder_id"), _s(r["to"].get("route")), _s(r["to"].get("model")))
               for r in rows if r["kind"] == "chain" and r.get("outcome") == "switched"}
    rows = [r for r in rows if r["kind"] != "helper" or not any(
        (agent == r.get("role") or builder.endswith("." + r["agent"]) or builder == r["agent"])
        and (route, model) == (r["to"].get("route"), r["to"].get("model"))
        for agent, builder, route, model in chained)]
    billing, _bad = files.lines("billing.jsonl"), None
    audited = {(_s(r.get("from", {}).get("label")), _s(r.get("to", {}).get("label")), r.get("model"))
               for r in rows if r["kind"] == "billing"}
    for b in billing.records:
        if _s(b.get("kind")).startswith("chain_") or not (b.get("from") or b.get("to")):
            continue          # the mirror of a chain event the audit already shows, not a billing move
        key = (_s(b.get("from")), _s(b.get("to")), _s(b.get("model")))
        failure = _dict(b.get("failure"))
        match = next((r for r in rows if r["kind"] == "billing" and (
            _s(r["from"].get("label")), _s(r["to"].get("label")), r.get("model")) == key), None)
        if match is not None:
            if failure:
                match["failure"] = {"kind": _s(failure.get("kind")), "label": _failure_label(failure),
                                    "reset_at": failure.get("reset_at")}
            match["route"] = _s(b.get("route"))
        elif key not in audited:
            rows.append({"at": iso_of(b.get("at")), "kind": "billing", "agent": _of_role(_s(b.get("role")), ids),
                         "role": _s(b.get("role")), "model": _s(b.get("model")),
                         "from": {"label": _s(b.get("from"))}, "to": {"label": _s(b.get("to"))},
                         "cause": _s(b.get("reason")), "detail": _s(b.get("detail")),
                         "allowance_usd": _f(b.get("allowance_usd")), "policy": _s(b.get("policy")),
                         "source": "billing.jsonl only"})
    rows.sort(key=lambda r: r.get("at") or "")
    return rows, exhausted


# Returns the agent a record that names only a role is about, when the definition has
# exactly one agent of that role; else the role as recorded.
def _of_role(role: str, ids: AgentIds | None) -> str:
    return ids.by_role.get(role, role) if ids is not None else role


# Returns a cause's label, kind or detail (or the value itself) as text.
def _cause_text(c: Any) -> str:
    if isinstance(c, dict):
        return _s(c.get("label") or c.get("kind") or c.get("detail"))
    return _s(c)


# The codes of a connection the person turned off or disconnected (harness.agents.chain); a
# failure recorded with one is said by its code's label, never by its kind's ("Sign-in expired").
OFF_CODES = frozenset({"permitted", "haskap_turned_off", "haskap_disconnected"})


# Returns a recorded failure's label: for a turned-off or disconnected connection its code's
# label (classify.CODE_LABELS), else the label recorded.
def _failure_label(fail: dict) -> str:
    from harness.subscription import classify

    code = _s(fail.get("code"))
    return classify.CODE_LABELS[code] if code in OFF_CODES else _s(fail.get("label"))


# Returns the reasons the entries of a chain that ran out were left, each once, joined: their
# recorded reasons ("Turned off in Model providers.") in lower case without the full stop.
def _left_reasons(entries: list[dict]) -> str:
    said = []
    for t in entries:
        r = _s(t.get("reason") or t.get("cause") or t.get("outcome")).strip().rstrip(".")
        r = r[:1].lower() + r[1:]
        if r and r not in said:
            said.append(r)
    return "; ".join(said) or "none could be used"


# Returns a chain that ran out as a row: each entry it tried with its outcome, reason and
# cause, the action taken, and whether a limit was among the reasons (the recorded reason, or
# for a record without one, a reset time or a limit among the entries' causes).
def _exhausted_row(e: dict) -> dict:
    entries = []
    for t in _list(e.get("entries")):
        t = _dict(t)
        entries.append({"index": t.get("index"), "route": _s(t.get("route")),
                        "connection": connection_of(_s(t.get("route"))), "model": _s(t.get("model")),
                        "outcome": _s(t.get("outcome")), "reason": _s(t.get("reason")),
                        "cause": _cause_text(t.get("cause")) if t.get("cause") else "",
                        "cause_class": _s(_dict(t.get("cause")).get("class")),
                        "cause_kind": _s(_dict(t.get("cause")).get("kind")),
                        "reset_at": _dict(t.get("cause")).get("reset_at"),
                        "failed_checks": _list(t.get("failed_checks"))})
    action = _s(e.get("action"))
    return {"at": _s(e.get("ts")), "agent": _s(e.get("agent_id") or e.get("agent")),
            "role": _s(e.get("role")), "profile": _s(e.get("profile")), "entries": entries,
            "action": action, "limit": _s(e.get("reason")) == "limit" or (
                not e.get("reason") and (bool(e.get("limit")) or bool(e.get("reset_at"))
                                         or any(t["cause_class"] == "limit" for t in entries))),
            "reset_at": e.get("reset_at"), "reason": _s(e.get("reason")),
            "builder_id": _s(e.get("builder_id")), "candidate_id": _s(e.get("candidate_id")),
            "round": e.get("round"), "detail": _s(e.get("detail"), 400)}


# Collects every limit or refusal a connection reported (plan usage limit, balance used
# up, a persisting rate limit, an expired sign-in): one row per connection, model and
# kind with its count and whatever any record of it knew (reset time, code). Helpers
# stopped, calls not admitted and rounds not admitted are rows of their own. A token
# limit recorded by its call gets the code its checkpoint kept.
# Returns: the rows in time order.
def limits_of(audit: Audit, calls: dict[str, dict], files: Files, checkpoints: list[dict],
              ids: AgentIds | None = None) -> list[dict]:
    out: dict[tuple, dict] = {}

    # Adds one occurrence to the row of its (connection, kind, model), keeping the first
    # non-empty value of each field and the earliest time.
    def add(**kw: Any) -> None:
        key = (kw.get("connection"), kw.get("kind"), kw.get("model"))
        row = out.get(key)
        if row is None:
            out[key] = {k: v for k, v in kw.items() if v not in (None, "", [], {})} | {"count": 1}
            return
        row["count"] += 1
        for k, v in kw.items():
            if v not in (None, "", [], {}) and not row.get(k):
                row[k] = v
        if kw.get("at") and (not row.get("at") or kw["at"] < row["at"]):
            row["at"] = kw["at"]

    for c in calls.values():
        for f in c["failures"]:
            add(at=c["at"], kind=f.get("kind"), label=f.get("label") or f.get("kind"),
                connection=c["connection"], model=c["model"], role=c["role"], agent=_agent_name(
                    c["role"], c["builder_id"], ids), message=f.get("detail"), code=f.get("code"),
                http_status=f.get("http_status"), reset_at=f.get("reset_at"),
                recovered=c["recovered"] or None, source=f.get("source"))
    for b in files.lines("billing.jsonl").records:
        fail = _dict(b.get("failure"))
        if fail:
            add(at=iso_of(b.get("at")), kind=_s(fail.get("kind")), label=_failure_label(fail),
                connection=connection_of(_s(b.get("route"))) if b.get("route") else "", model=_s(b.get("model")),
                role=_s(b.get("role")), message=_s(fail.get("detail"), 300), code=_s(fail.get("code")),
                http_status=fail.get("http_status"), reset_at=fail.get("reset_at"), source="billing.jsonl")
    for cp in checkpoints:
        content = _dict(cp.get("content"))
        fail = _dict(content.get("failure"))
        if fail:
            add(at=_s(cp.get("at")), kind=_s(fail.get("kind")), label=_failure_label(fail),
                connection=connection_of(PLAN_RUNTIME_ROUTE.get(_s(content.get("provider")), _s(content.get("provider")))),
                model=_s(content.get("model")), role=_s(content.get("role")), message=_s(fail.get("detail"), 300),
                code=_s(fail.get("code")), reset_at=fail.get("reset_at") or content.get("reset_at"), source="checkpoint")
    rows = list(out.values())
    # One stop at a token limit, recorded by its call (its kind only) and by its
    # checkpoint (with its code): the call's row names the token limit too.
    from harness.ui import token_pause

    tokens = {r.get("role"): r for r in rows
              if r.get("kind") == "request_bound" and _s(r.get("code")) in token_pause.LABEL}
    for r in rows:
        t = tokens.get(r.get("role"))
        if t is not None and r.get("kind") == "request_bound" and not r.get("code"):
            r["code"], r["label"] = t["code"], t["label"]
    for e in audit.of("delegation_halted"):
        rows.append({"at": _s(e.get("ts")), "kind": _s(e.get("kind")), "label": "helpers stopped",
                     "message": _s(e.get("detail")), "agent": _s(e.get("node_id") or e.get("where")),
                     "source": "delegation_halted", "count": 1})
    for e in audit.of("calls_not_admitted"):
        rows.append({"at": _s(e.get("ts")), "kind": "not_admitted", "label": "calls not admitted",
                     "role": _s(e.get("role")), "source": "calls_not_admitted", "count": 1,
                     "message": f"{e.get('admitted')} of {e.get('wanted')} wanted: {_s(e.get('detail'))}"})
    for e in audit.of("round_admission"):
        if e.get("admitted") is False:
            rows.append({"at": _s(e.get("ts")), "kind": "round_not_admitted", "label": "round not admitted",
                         "source": "round_admission", "count": 1,
                         "message": f"estimate ${_f(e.get('estimate_usd')):.2f}, ${_f(e.get('left_usd')):.2f} left"})
    rows.sort(key=lambda r: r.get("at") or "")
    return rows


# Says what the run was approved to spend (from the saved definition, else
# billing_routes; with agent chains, as the chains enforce it), what it spent
# (run_end), every later approval (authorisations.jsonl and budget_authorisation_applied),
# search costs and the pinned prices. Fields no record states are left out.
def spending_of(audit: Audit, workflow: dict | None, files: Files) -> dict:
    params = _dict(_dict(workflow).get("parameters"))
    usage = _dict(params.get("usage"))
    routes = audit.last("billing_routes")
    end = _dict(audit.last("run_end").get("spend"))
    approved = {
        "run_allowance_usd": params.get("run_usd"),
        "api_fallback_usd": usage.get("fallback_usd", routes.get("fallback_usd")),
        "fallback_on": usage.get("fallback_on", routes.get("fallback_on")),
        "on_limit": usage.get("on_limit"),
        "policy": usage.get("policy") or routes.get("policy"),
        "approved": params.get("allowance_approved", routes.get("allowance_approved_usd") or None),
    }
    if isinstance(params.get("agents"), dict) and params.get("agents"):
        # Each agent follows its own chain: when one is used up the run does what
        # ``on_chain_exhausted`` says, and only chain entries spend
        # (harness.subscription.policy.RunBilling.adopt_chains). Said as enforced,
        # beside the derived usage block kept as recorded for the evidence.
        exhausted = params.get("on_chain_exhausted") or "pause"
        from harness.agents import chain as chain_mod

        approved.update({
            # What the paid entries behind a primary may spend: the approval.
            "api_fallback_usd": chain_mod.approved_allowance(params),
            "on_chain_exhausted": exhausted,
            "when_chain_used_up": ("save the work and resume when the provider says the limit resets"
                                   if exhausted == "save_and_resume" else "pause and ask"),
            "fallback_on": list(routes.get("fallback_on") or []) if routes else [],
            "on_limit": "resume_automatically" if exhausted == "save_and_resume" else "ask_me",
            "usage_as_recorded": dict(usage) if usage else None,
        })
    approved = {k: v for k, v in approved.items() if v not in (None, "", [])}
    out: dict[str, Any] = {"approved_at_start": (
        {**approved, "source": "workflow.json" if workflow else "billing_routes"} if approved
        else {"recorded": False, "note": "this run recorded no approved allowance"})}
    if end:
        out["spent_usd"] = end.get("usd")
        out["ceiling_usd"] = end.get("usd_ceiling")
        out["envelope_usd"] = end.get("envelope_usd")
        out["by_role"] = end.get("usd_by_role")
        out["by_stage"] = end.get("usd_by_stage")
        out["unresolved_usd"] = end.get("unresolved_usd")
        # The part of spent_usd counted at a worst case for usage that was not reported.
        out["unreported_usd"] = end.get("unreported_usd") or 0.0
        out["spend_is"] = "calculated from token counts at the run's pinned prices, not a provider invoice"
    approvals = []
    for r in files.lines("authorisations.jsonl").records:
        approvals.append({k: r.get(k) for k in ("state", "kind", "how", "by", "approval_id", "checkpoint_id",
                                                "amount_usd", "fallback_usd", "envelope_before",
                                                "envelope_after", "new_run_id") if r.get(k) not in (None, "")}
                         | {"at": iso_of(r.get("ts"))})
    for e in audit.of("budget_authorisation_applied"):
        approvals.append({"state": "applied here", "approval_id": _s(e.get("approval_id")),
                          "amount_usd": e.get("amount_usd"), "envelope_usd": e.get("envelope_usd"),
                          "origin_run_id": _s(e.get("origin_run_id")), "at": _s(e.get("ts"))})
    out["approvals"] = approvals
    out["searches_usd"] = round(sum(_f(e.get("cost_usd")) for e in audit.of("research_charged")), 6) or None
    pinned = audit.last("prices_pinned")
    if pinned:
        out["prices"] = {"version": _s(pinned.get("version")), "taken_from": _s(pinned.get("taken_from")),
                         "differs_from_today": pinned.get("differs")}
    return {k: v for k, v in out.items() if v is not None}


# Says which pictures the run keeps (each shown to the Task Planner as an image, copied into the
# run: harness.decide.image_inspection.link_into_run), how many picture bytes each model was sent
# (requests.jsonl), and a warning when picture bytes went to a GLM model.
def vision_of(audit: Audit, files: Files) -> dict:
    reads = []
    for rec in sorted((files.dir / "attachments").glob("*/record.json")):
        try:
            att = json.loads(rec.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(att, dict) and att.get("kind") == "image":
            reads.append({"file": _s(att.get("name")), "attachment": _s(att.get("id")),
                          "state": "shown to the Task Planner", "sha256": _s(att.get("sha256"))})
    sent: Counter[str] = Counter()
    for r in files.lines("requests.jsonl").records:
        if _list(r.get("images")):
            sent[_s(r.get("model"))] += len(r["images"])
    out: dict[str, Any] = {"pictures": reads}
    if sent:
        out["request_images_by_model"] = dict(sent)
        text_only = [m for m in sent if family_of(m) == "zai"]
        if text_only:
            out["warning"] = ("requests carrying picture bytes went to " + ", ".join(sorted(text_only))
                              + ", a GLM model: Haskap sends pictures only to models recorded as "
                              "reading them, and records no GLM model as one")
    return out


# Builds the helper tree from the delegation_* events: who asked, what each helper ran
# as (model, connection, billing, family, chain), its moves, how it ended and what it
# changed, with the tree file (delegations/tree.json) adding each helper's state when
# the run ended and its checkpoint.
# Returns: {"count", "by_status", "deepest", "families", "tree", and "halted",
#   "checkpoint", "tree_file" (a tree file problem) when present}.
def delegation_of(audit: Audit, files: Files, ids: AgentIds | None = None) -> dict:
    nodes: dict[str, dict] = {}

    # Returns (creating it) the helper row of node id nid.
    def node(nid: str) -> dict:
        return nodes.setdefault(nid, {"id": nid, "children": []})

    for e in audit.records:
        name = _s(e.get("event"))
        nid = _s(e.get("node_id"))
        if not name.startswith("delegation_") or not nid or name == "delegation_halted":
            continue
        n = node(nid)
        if name == "delegation_requested":
            n.update(asked_by=_s(e.get("parent")), asker_role=_s(e.get("parent_role")),
                     parent_node=_s(e.get("parent_node")), depth=e.get("depth"), task=_s(e.get("task"), 300),
                     agent=_s(e.get("agent")), requested=_s(e.get("ts")), round=e.get("round"),
                     candidate_id=_s(e.get("candidate_id")), resumed_from=_s(e.get("resumed_from")))
            n.setdefault("status", "requested")
        elif name == "delegation_admitted":
            chain = [{"route": _s(x.get("route")), "connection": connection_of(_s(x.get("route"))),
                      "model": _s(x.get("model")), "family": _s(x.get("family"))}
                     for x in _list(e.get("chain")) if isinstance(x, dict)]
            n.update(status="running", permissions=_s(e.get("permissions")), model=_s(e.get("model")),
                     route=_s(e.get("route")), connection=connection_of(_s(e.get("route"))),
                     billing=_s(e.get("billing")), account=_s(e.get("account")), builder_id=_s(e.get("builder_id")),
                     profile=_s(e.get("profile")), agent=_s(e.get("agent")) or n.get("agent", ""),
                     family=_s(e.get("family")) or family_of(_s(e.get("model"))), chain=chain,
                     admitted=_s(e.get("ts")), branch=_s(e.get("branch")), depth=e.get("depth", n.get("depth")),
                     parent_node=_s(e.get("parent_node")) or n.get("parent_node", ""),
                     asked_by=_s(e.get("parent")) or n.get("asked_by", ""),
                     asker_role=_s(e.get("parent_role")) or n.get("asker_role", ""))
        elif name == "delegation_routed":
            n.setdefault("ran_on", []).append(
                {"route": _s(e.get("route")), "connection": connection_of(_s(e.get("route"))),
                 "model": _s(e.get("model")), "family": _s(e.get("family")), "billing": _s(e.get("billing")),
                 "reason": _s(e.get("reason")), "in_chain": e.get("in_chain", True), "at": _s(e.get("ts"))})
        elif name == "delegation_refused":
            n.update(status="refused", reason=_s(e.get("reason"), 400))
        elif name == "delegation_finished":
            n.update(status=_s(e.get("outcome")), summary=_s(e.get("summary"), 400), error=_s(e.get("error"), 400),
                     changed_files=_list(e.get("changed_files"))[:50], ended=_s(e.get("ts")),
                     families=_list(e.get("families")), incomplete=_list(e.get("incomplete"))[:20])
        elif name == "delegation_integrated":
            n.update(integrated=True, conflicts=_list(e.get("conflicts")),
                     families=_list(e.get("families")) or n.get("families", []))
    tree, bad = files.json("delegations/tree.json")
    checkpoint = None
    if tree:
        checkpoint = tree.get("checkpoint")
        for d in _list(tree.get("nodes")):
            d = _dict(d)
            n = nodes.get(_s(d.get("id")))
            if n is None:
                continue
            for k in ("account", "billing", "scope", "branch", "outstanding"):
                if d.get(k) not in (None, "", []) and not n.get(k):
                    n[k] = d[k]
            if d.get("status") in ("queued", "interrupted", "resumable", "dormant") or n.get("status") == "running":
                n["status"] = d.get("status") or n.get("status")
    # The tree of asking: a node hangs under the helper that asked, or under
    # the top-level agent that did.
    roots: dict[str, dict] = {}
    for n in nodes.values():
        n.setdefault("status", "unknown")
        if ids is not None and n.get("asked_by") in ids.by_builder:
            n["asked_by"] = ids.by_builder[n["asked_by"]]
        parent = nodes.get(_s(n.get("parent_node")))
        if parent is not None and parent is not n:
            parent["children"].append(n)
        else:
            top = _s(n.get("asked_by")) or "(unknown asker)"
            roots.setdefault(top, {"agent": top, "role": _s(n.get("asker_role")), "children": []})["children"].append(n)
    by_status = Counter(_s(n.get("status")) for n in nodes.values())
    fams = sorted({f for n in nodes.values() for f in ([n.get("family")] + _list(n.get("families"))) if f})
    depth = max((_i(n.get("depth")) for n in nodes.values()), default=0)
    out: dict[str, Any] = {"count": len(nodes), "by_status": dict(by_status), "deepest": depth,
                           "families": fams, "tree": list(roots.values())}
    halted = [{"at": _s(e.get("ts")), "kind": _s(e.get("kind")), "detail": _s(e.get("detail")),
               "node": _s(e.get("node_id")), "where": _s(e.get("where"))} for e in audit.of("delegation_halted")]
    if halted:
        out["halted"] = halted
    if checkpoint:
        out["checkpoint"] = {k: checkpoint.get(k) for k in ("reason", "finished", "remaining", "resumable",
                                                            "failed", "outstanding_calls", "halted")
                             if k in checkpoint}
    elif audit.of("delegation_checkpoint"):
        e = audit.last("delegation_checkpoint")
        out["checkpoint"] = {k: e.get(k) for k in ("reason", "finished", "remaining", "resumable", "failed",
                                                   "outstanding_calls", "halted")}
    if bad and bad != "missing":
        out["tree_file"] = bad
    return out


# Lists the pause checkpoints the run wrote (budget_checkpoint records), each verified
# against the SHA-256 its audit record holds, with selected content fields and the
# latest decision about it in authorisations.jsonl. A checkpoint path that is absolute or
# contains ".." is not read ("path outside the run"); files.json opens the file with
# O_NOFOLLOW (a symlink as its last component is refused, directories on the way are
# followed) and reads only a regular file (jsonl.read_text_safely); its digest is then
# taken by sha256_of, a plain open.
def checkpoints_of(files: Files, audit: Audit) -> list[dict]:
    out = []
    auth = files.lines("authorisations.jsonl").records
    for e in audit.of("budget_checkpoint"):
        path = _s(e.get("path"))
        row: dict[str, Any] = {"checkpoint_id": _s(e.get("checkpoint_id")), "at": _s(e.get("ts")),
                               "stage": _s(e.get("stage")), "round": e.get("round"), "detail": _s(e.get("detail")),
                               "recorded_usd": e.get("recorded_usd"), "unreported_usd": e.get("unreported_usd") or 0.0,
                               "envelope_usd": e.get("envelope_usd")}
        body, bad = files.json(path) if path and ".." not in Path(path).parts and not path.startswith("/") else (None, "path outside the run")
        if body is not None:
            digest = sha256_of(files.dir / path)
            row["verified"] = digest == e.get("sha256")
            row["content"] = {k: body.get(k) for k in ("kind", "failure", "provider", "model", "role", "reset_at",
                                                       "on_limit", "policy", "fallback_usd", "note", "chain",
                                                       "thread_id", "agent", "agent_name", "model_ref",
                                                       "requests", "bound", "bound_setting", "partial",
                                                       "resumable_session") if k in body}
        else:
            row["verified"] = False
            row["problem"] = bad
        mine = [a for a in auth if a.get("checkpoint_id") == e.get("checkpoint_id")]
        if mine:
            row["decision"] = {k: mine[-1].get(k) for k in ("state", "kind", "how", "by", "amount_usd",
                                                            "fallback_usd", "new_run_id") if mine[-1].get(k) not in (None, "")}
        out.append(row)
    return out


# Returns one row per recorded build, then one per build that abstained.
def candidates_of(audit: Audit, ids: AgentIds | None = None) -> list[dict]:
    out = []
    for e in audit.of("build"):
        out.append({"candidate_id": _s(e.get("candidate_id")), "builder_id": _s(e.get("builder_id")),
                    "agent": _agent_name("builder", _s(e.get("builder_id")), ids),
                    "branch": _s(e.get("branch")), "round": e.get("round"), "model": _s(e.get("model")),
                    "family": _s(e.get("family")) or family_of(_s(e.get("model"))),
                    "tests_passed": e.get("tests_passed"), "snapshot": _s(e.get("snapshot")),
                    "files": _list(e.get("files"))[:30], "diff_sha256": _s(e.get("diff_sha256"))})
    for e in audit.of("build_abstained"):
        out.append({"candidate_id": _s(e.get("candidate_id")), "builder_id": _s(e.get("builder_id")),
                    "agent": _agent_name("builder", _s(e.get("builder_id")), ids),
                    "branch": _s(e.get("branch")), "round": e.get("round"), "model": _s(e.get("model")),
                    "family": _s(e.get("family")), "abstained": True})
    return out


# Classifies a budget_exceeded record: "plan_limit" when the pause it ended in was a
# usage limit (its checkpoint's kind or chain, or the ticket's paused_limit outcome),
# else "spending" (the allowance refused the call).
# Returns: (cause, the checkpoint's content when it can be read, else {}).
def _stop_cause(audit: Audit, files: Files, e: dict) -> tuple[str, dict]:
    ticket = _s(e.get("ticket_id"))
    body: dict = {}
    mine = [c for c in audit.of("budget_checkpoint")
            if _s(c.get("ticket_id")) == ticket and _s(c.get("ts")) <= _s(e.get("ts"))]
    if mine:
        path = _s(mine[-1].get("path"))
        if path and ".." not in Path(path).parts and not path.startswith("/"):
            body = files.json(path)[0] or {}
    outcomes = [o for o in audit.of("ticket_outcome") if _s(o.get("ticket_id")) == ticket]
    paused_limit = bool(outcomes) and _s(outcomes[-1].get("status")) == "paused_limit"
    if body.get("kind") == "plan_limit" or body.get("chain") or paused_limit:
        return "plan_limit", body
    return "spending", body


# Where the request bound is set, as a person changes it.
BOUND_SETTING_WORDS = {
    "max_iterations_per_agent": "max_iterations_per_agent in config/pipeline.yaml",
    "HASKAP_PLAN_MAX_REQUESTS": "the HASKAP_PLAN_MAX_REQUESTS environment variable"}


# Finds the agent that used its whole request bound and so stopped the run: from a
# request_bound pause checkpoint or a plan call that failed on request_bound; else a
# run_failed with outcome request_bound; else a role_ended paused on
# MaxIterationsReached (an SDK call at its step bound).
# Returns: the bound row (with conversation, thread, partial work and token_limit when
#   recorded), or None when no agent did.
def bound_stop_of(audit: Audit, files: Files, calls: dict[str, dict],
                  ids: AgentIds | None = None) -> dict | None:
    body: dict = {}
    at = ""
    for c in audit.of("budget_checkpoint"):
        path = _s(c.get("path"))
        if path and ".." not in Path(path).parts and not path.startswith("/"):
            got = files.json(path)[0] or {}
            if got.get("kind") == "request_bound":
                body, at = got, _s(c.get("ts"))
    ended = {(_s(r.get("role")), _s(r.get("builder_id"))): r for r in audit.of("role_ended")}
    plan_calls = [r for r in audit.of("plan_call")]
    pc: dict = {}
    for r in reversed(plan_calls):
        if _s(r.get("failure")) == "request_bound" and (not body or _s(r.get("role")) == _s(body.get("role"))):
            pc = r
            break
    if not body and not pc:
        failed = [e for e in audit.of("run_failed") if _s(e.get("outcome")) == "request_bound"]
        if not failed:
            # An SDK call (API keys) at its step bound, as its role's end says.
            api = [r for r in audit.of("role_ended") if _s(r.get("outcome")) == "paused"
                   and _s(r.get("detail")).startswith("MaxIterationsReached")]
            if not api:
                return None
            r = api[-1]
            return _bound_row(r.get("ts"), _s(r.get("role")), _s(r.get("builder_id")), "", "", 0, None,
                              "", _s(r.get("stage")), _s(r.get("detail")), "role_ended", "", ids)
        e = failed[-1]
        return _bound_row(e.get("ts"), "", "", "", "", 0, None, "", _s(e.get("stage")),
                          _s(e.get("detail")), "run_failed", "", ids)
    role = _s(body.get("role")) or _s(pc.get("role"))
    builder = _s(pc.get("builder_id"))
    call = calls.get(_s(pc.get("call_id"))) or {}
    model = _s(body.get("model_ref")) or _s(pc.get("model"))
    connection = call.get("connection") or (plan_connection(_s(body.get("provider")))
                                            if body.get("provider") else "")
    requests = _i(body.get("requests")) or _i(pc.get("requests"))
    detail = _s((ended.get((role, builder)) or {}).get("detail")) or _s(body.get("failure", {}).get("detail")
                                                                        if isinstance(body.get("failure"), dict) else "")
    row = _bound_row(at or pc.get("ts"), role, builder, model, connection, requests,
                     body.get("bound") if body else None, _s(body.get("bound_setting")),
                     _s(pc.get("stage")) or _s(body.get("stage")), detail,
                     "budget_checkpoint" if body else "plan_call", _s(pc.get("call_id")), ids)
    row["conversation_id"] = _s(pc.get("conversation_id"))
    row["thread_id"] = _s(body.get("thread_id")) or _s(pc.get("thread_id"))
    row["partial"] = _dict(body.get("partial"))
    # Stopped at a token limit (harness.ui.token_pause): the checkpoint's code.
    from harness.ui import token_pause

    code = _s((body.get("failure") or {}).get("code")) if isinstance(body.get("failure"), dict) else ""
    if code in token_pause.LABEL:
        row["token_limit"] = code
    return row


# Returns a stop at a token limit in words ("a request is too large for its model"), or
# "" for a stop at the request bound.
def token_words(p: dict) -> str:
    from harness.ui import token_pause

    code = _s(p.get("token_limit"))
    return token_pause.LABEL[code].removeprefix("Paused: ") if code in token_pause.LABEL else ""


# Returns a request-bound stop row from its parts.
def _bound_row(at, role, builder, model, connection, requests, bound, setting, stage, detail, source,
               call_id, ids) -> dict:
    return {"at": _s(at), "agent": _agent_name(role, builder, ids) if role else "", "role": role,
            "builder_id": builder, "model": model, "connection": connection, "requests": _i(requests),
            "bound": _i(bound) or None, "bound_setting": setting, "stage": stage, "detail": detail,
            "source": source, "call_id": call_id}


# Returns one stop at the request bound as the headline says it: the agent, the requests
# it used, the model and connection, and the bound with where it is set.
def bound_sentence(p: dict) -> str:
    who = _s(p.get("agent_name")) or "An agent"
    model = _s(p.get("model_name")) or _s(p.get("model"))
    on = f" on {model}" if model else ""
    via = f", on the {p['connection']} connection" if p.get("connection") else ""
    n = _i(p.get("requests"))
    used = f"used all {n} requests" if n else "used all the requests it was allowed"
    bound = _i(p.get("bound"))
    where = BOUND_SETTING_WORDS.get(_s(p.get("bound_setting")), "")
    tail = (f"; its request bound was {bound}" + (f" ({where})" if where else "")) if bound else ""
    return f"{who} {used}{on} without finishing{via}{tail}."


# What the activity summary shows of each tool call: a short, redacted prefix.
ACTIVITY_PREFIX = 60
ACTIVITY_EDGE = 4


# Returns the start of what a tool call attempted, on one line, with the agent's working
# directory shown as <worktree> and the home directory as "~", secret-shaped text removed
# (harness.record.redaction.redact), at most ACTIVITY_PREFIX characters.
def _command_prefix(text: Any, working_dir: str = "") -> str:
    from harness.record import redaction

    line = " ".join(_s(text, 4000).split())
    if working_dir:
        line = "<worktree>".join(line.split(working_dir.rstrip("/")))
    home = str(Path.home())
    if len(home) > 1:
        line = "~".join(line.split(home))
    return redaction.redact(line)[:ACTIVITY_PREFIX]


# Returns an ISO time as epoch seconds, or None when it does not parse.
def _ts_seconds(ts: str) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return None


# Summarises what a failing agent spent its call on, from hooks.jsonl (its conversation's
# rows, else its role's) and its plan call: tool calls by tool, refusals, the time from
# first to last call and the longest gap, requests against its bound, whether it
# changed files in its worktree (names only, as the pause recorded them), short
# redacted prefixes of its first and last calls, and the commands it repeated most.
def activity_of(files: Files, agent: dict) -> dict:
    rows = [r for r in files.lines("hooks.jsonl").records if isinstance(r, dict)]
    conv = _s(agent.get("conversation_id"))
    mine = [r for r in rows if conv and _s(r.get("conversation_id")) == conv]
    if not mine:
        mine = [r for r in rows if agent.get("role") and _s(r.get("role")) == _s(agent.get("role"))]
    out: dict[str, Any] = {"agent": _s(agent.get("agent")), "role": _s(agent.get("role")),
                           "tool_calls": len(mine),
                           "by_tool": dict(Counter(_s(r.get("tool_name")) or "unknown" for r in mine).most_common()),
                           "refused": sum(1 for r in mine if _s(r.get("decision")) not in ("", "allow")),
                           "requests": _i(agent.get("requests")) or None, "bound": agent.get("bound")}
    times = [t for t in (_ts_seconds(_s(r.get("ts"))) for r in mine) if t is not None]
    if times:
        times.sort()
        gaps = [b - a for a, b in itertools.pairwise(times)]
        out.update(first=_s(mine[0].get("ts")), last=_s(mine[-1].get("ts")),
                   span_seconds=round(times[-1] - times[0], 1),
                   longest_gap_seconds=round(max(gaps), 1) if gaps else 0.0)
    partial = _dict(agent.get("partial"))
    if partial:
        out["worktree"] = {"changed": bool(partial.get("changed") or partial.get("files")),
                           "files": [_s(f, 200) for f in _list(partial.get("files"))[:30]],
                           "saved": bool(partial.get("commit"))}
    else:
        out["worktree"] = {"changed": None, "note": "not recorded for this stop"}
    calls = [{"tool": _s(r.get("tool_name")),
              "attempted": _command_prefix(r.get("attempted"), _s(r.get("working_dir"))),
              "decision": _s(r.get("decision"))} for r in mine]
    if len(calls) <= 2 * ACTIVITY_EDGE:
        out["calls"] = calls
    else:
        out["first_calls"], out["last_calls"] = calls[:ACTIVITY_EDGE], calls[-ACTIVITY_EDGE:]
    # The commands it ran most often, by their first two words in each part of
    # a command line (``cd x && pip install y`` counts ``pip install``).
    heads: Counter = Counter()
    for r in mine:
        if _s(r.get("tool_name")) != "terminal":
            continue
        for part in re.split(r"&&|\|\||;|\|", _s(r.get("attempted"), 4000)):
            words = part.split()
            if words and words[0] not in ("cd", "export", "echo", "set"):
                heads[_command_prefix(" ".join(words[:2]))] += 1
    out["repeated"] = [{"command": k, "count": v} for k, v in heads.most_common(5) if v >= 2]
    return out


# Returns the agent whose call stopped the run, for its activity summary: the one at its
# request bound, else the last whose role ended in error or stuck (with its last call's
# conversation and requests); None when no agent did.
def failing_agent_of(audit: Audit, files: Files, calls: dict[str, dict], agents: list[dict],
                     ids: AgentIds | None = None) -> dict | None:
    bound = bound_stop_of(audit, files, calls, ids)
    if bound is not None and bound.get("role"):
        return bound
    for a in reversed(agents):
        if a["outcome"] not in ("error", "stuck"):
            continue
        last = a["attempts"][-1] if a["attempts"] else {}
        pc = next((r for r in reversed(audit.of("plan_call"))
                   if _s(r.get("call_id")) == _s(last.get("call_id"))), {})
        return {"agent": a["agent"], "role": a["role"], "builder_id": a["builder_id"],
                "conversation_id": _s(pc.get("conversation_id")),
                "requests": _i(pc.get("requests")) or _i((calls.get(_s(last.get("call_id"))) or {}).get("requests")),
                "bound": None}
    return None


# Lists what went wrong from the records that say so (request bound, run failures,
# exhausted chains, limits, spending stops, agent and provider errors, helper and
# integrity problems), each naming the agent, model and connection where the records
# do. A failure a transition then handled is kept, marked "handled" with where the work
# went, so the summary can say the run recovered.
def problems_of(audit: Audit, calls: dict[str, dict], agents: list[dict], exhausted: list[dict],
                transitions: list[dict], files: Files, ids: AgentIds | None = None) -> list[dict]:
    out: list[dict] = []
    bound = bound_stop_of(audit, files, calls, ids)
    if bound is not None:
        tw = token_words(bound)
        out.append(_problem(bound["at"], "request_bound",
                            (tw[:1].upper() + tw[1:]) if tw else
                            f"Used all {bound['requests']} requests without finishing",
                            agent=bound["agent"], role=bound["role"], model=bound["model"],
                            connection=bound["connection"], message=bound["detail"],
                            source=bound["source"], stage=bound["stage"], requests=bound["requests"],
                            bound=bound["bound"], bound_setting=bound["bound_setting"],
                            call_id=bound.get("call_id"),
                            token_limit=bound.get("token_limit")))
    from harness.record.statuses import AGENT_RUN_FAILURES

    for e in audit.of("run_failed"):
        # A run that stopped because an agent's chain ran out is not a fault in
        # Haskap: the chain's own record says which connections refused it.
        chain_made_it = bool(exhausted) and _s(e.get("detail")).startswith("no model in ")
        # Nor is an agent that used its request bound, or one that could not
        # finish (``statuses.AGENT_RUN_FAILURES``): "harness fault" is kept for
        # the harness's own exceptions.
        at_bound = bound is not None and _s(e.get("outcome")) == "request_bound"
        agent_made_it = _s(e.get("outcome")) in AGENT_RUN_FAILURES
        out.append(_problem(e.get("ts"), "run_failed",
                            "The run stopped because an agent could not run on any of its connections"
                            if chain_made_it else
                            "The run paused because an agent used all the requests it was allowed"
                            if at_bound else
                            "The run stopped because an agent could not finish"
                            if agent_made_it else "The run stopped on a Haskap fault",
                            message="" if chain_made_it or at_bound else _s(e.get("detail")),
                            source="run_failed",
                            stage=_s(e.get("stage")), outcome=_s(e.get("outcome")),
                            covered_by="chain_exhausted" if chain_made_it else
                            "request_bound" if at_bound else None,
                            raw=_s(e.get("detail")) if chain_made_it or at_bound else None))
    for x in exhausted:
        tried = "; ".join(f"{t['model']} on {t['connection'] or t['route']}: {t['reason'] or t['outcome']}"
                          for t in x["entries"])
        # A limit among the reasons: each connection was tried or ruled out, and
        # the run waits for one to come back; credentials refused on every one
        # is not a limit; else nothing could run it.
        limited = x.get("reason") == "limit" or (not x.get("reason") and any(
            t.get("cause_class") == "limit" for t in x["entries"]))
        # Credentials refused only when every entry's were: a connection turned off, or an
        # entry the spending limit did not admit, is said as what it was.
        refused = bool(x["entries"]) and all(t.get("cause_kind") == "auth_expired" for t in x["entries"])
        needs_you = x.get("reason") == "credentials" and not refused
        unaffordable = x.get("reason") == "spending"
        say = ids.text if ids is not None else _s
        plain = "; ".join(
            f"{_on(ids.model(t['model']) if ids is not None else t['model'], t['connection'] or t['route'])}: "
            f"{'not tried. ' if t['outcome'] == 'skipped' else ''}{say(t['reason'] or t['outcome'])}"
            for t in x["entries"])
        out.append(_problem(x["at"], "chain_exhausted",
                            "Every connection in the agent's chain is used up" if limited
                            else "The credentials of every connection in the agent's chain were refused" if refused
                            else "No connection in the agent's chain can be used now: " + _left_reasons(x["entries"])
                            if needs_you
                            else "The approved allowance did not admit any connection left in the agent's chain"
                            if unaffordable else "No connection in the agent's chain could run it",
                            agent=x["agent"], role=x["role"], message=tried or x.get("detail", ""),
                            source="chain_exhausted", plain=plain or say(x.get("detail", "")),
                            action=x.get("action"), refused=refused or None,
                            pause_reason=x.get("reason") or None))
    covered: set[str] = set()
    ran_out = {x["agent"] for x in exhausted} | {x["builder_id"] for x in exhausted if x.get("builder_id")}
    for a in agents:
        if a["outcome"] in ("paused", "handed_off", "error") and ({a["agent"], a["builder_id"]} & ran_out):
            covered.update(t["call_id"] for t in a["attempts"])
            continue          # the exhausted chain says why, entry by entry
        if bound is not None and a["role"] == bound["role"] and a["outcome"] in ("paused", "error") \
                and _s(a["builder_id"]) == _s(bound.get("builder_id")):
            # The request bound says what stopped it. An entry its chain moved
            # past before (a refusal) keeps its own row, from its call.
            covered.add(bound.get("call_id") or "")
            continue
        if a["outcome"] in ("error", "stuck", "interrupted", "paused", "handed_off"):
            last = a["attempts"][-1] if a["attempts"] else {}
            failing = next((f for t in reversed(a["attempts"]) for f in t.get("failures") or []), "")
            kind = "plan_limit" if a["outcome"] == "paused" else "agent_failed"
            label = {"paused": ("Paused: the connection's credentials were refused" if failing == "auth_expired"
                                else "Paused at a usage limit" if failing in LIMIT_KINDS
                                # Not a limit: the connection dropped or the provider stopped responding.
                                else "Paused: the connection to the provider dropped"
                                if failing in ("connection_ambiguous", "provider_outage") else "Paused"),
                     "interrupted": "Interrupted",
                     "handed_off": "Handed off to another connection"}.get(a["outcome"], "The agent did not finish")
            msg = " ".join(x for x in (a["detail"], f"({failing})" if failing else "") if x)
            out.append(_problem(a["ended"], kind, label, agent=a["agent"], role=a["role"], model=a["model"],
                                connection=a["connection"], billing=a["billing"], message=msg,
                                source="role_ended", outcome=a["outcome"], call_id=last.get("call_id"),
                                plain=(ids.text(a["detail"]) if ids is not None else _s(a["detail"]))))
            covered.update(t["call_id"] for t in a["attempts"])
    moved = [t for t in transitions if t["kind"] in ("chain", "billing", "helper")]
    for e in audit.of("budget_exceeded"):
        # The harness records this event for a pause at a usage limit as well
        # as for a refusal of the allowance: which it was is in the checkpoint
        # the pause wrote (a plan limit's carries the failure and, for a chain
        # that ran out, each entry), never in the event's name.
        cause, body = _stop_cause(audit, files, e)
        if cause == "plan_limit":
            if not any(p["kind"] in ("chain_exhausted", "plan_limit") for p in out):
                fail = _dict(body.get("failure"))
                provider = _s(body.get("provider"))
                from harness.subscription.continuation import is_connection_pause

                # The pause keeps the ``plan_limit`` kind; a dropped connection or
                # a provider that stopped responding is said as what it was.
                dropped = is_connection_pause(body)
                label = ("A usage limit stopped the run" if not dropped
                         else "The provider stopped responding; the run paused with its work saved"
                         if _s(fail.get("code")) == "haskapStreamIdle"
                         else "The connection to the provider dropped; the run paused with its "
                              "work saved")
                # For a dropped connection, what Haskap saw (its own words) says more than the label.
                said = (fail.get("detail") if dropped else None) or fail.get("label") \
                    or fail.get("detail") or e.get("detail")
                out.append(_problem(e.get("ts"), "plan_limit", label,
                                    agent=_s(_dict(body.get("chain")).get("agent")), role=_s(body.get("role")),
                                    model=_s(body.get("model")),
                                    connection=plan_connection(provider) if provider else "",
                                    message=_s(said),
                                    source="budget_exceeded", stage=_s(e.get("stage"))))
            continue
        out.append(_problem(e.get("ts"), "spending", "A spending ceiling stopped the run",
                            message=_s(e.get("detail")), source="budget_exceeded", stage=_s(e.get("stage"))))
    for e in audit.of("context_overflow"):
        out.append(_problem(e.get("ts"), "context", "A prompt outgrew the model's context window",
                            message=_s(e.get("detail")), source="context_overflow"))
    for c in calls.values():
        if c["call_id"] in covered:
            continue
        for f in c["failures"]:
            handled = ""
            if c["recovered"]:
                handled = "the request was answered after it"
            else:
                nxt = next((t for t in moved if (t.get("at") or "") >= (c["at"] or "")
                            and (t.get("role") == c["role"] or t.get("agent") in (c["builder_id"], c["role"]))), None)
                if nxt is not None:
                    to = _dict(nxt.get("to"))
                    handled = "work moved to " + (to.get("model") or to.get("label") or "the next entry")
            out.append(_problem(c["at"], "provider_error", f.get("label") or f.get("kind") or "A model request failed",
                                agent=_agent_name(c["role"], c["builder_id"], ids), role=c["role"], model=c["model"],
                                connection=c["connection"], billing=c["billing"], message=f.get("detail"),
                                source=f.get("source"), code=f.get("code"), http_status=f.get("http_status"),
                                handled=handled))
    for e in audit.of("review_failed", "commit_failed", "claim_refused", "blindness_refusal", "ticket_rejected",
                      "archive_failed", "archive_refused"):
        out.append(_problem(e.get("ts"), "record" if _s(e.get("event")).startswith("archive") else "agent_failed",
                            " ".join(_s(e.get("event")).split("_")).capitalize(), role=_s(e.get("role")),
                            message=_s({k: v for k, v in e.items() if k not in ("ts", "run_id", "event")}, 500),
                            source=_s(e.get("event"))))
    for e in audit.of("delegation_refused"):
        out.append(_problem(e.get("ts"), "helper", "A helper was refused", agent=_s(e.get("node_id")),
                            message=_s(e.get("reason")), source="delegation_refused"))
    for e in audit.of("delegation_finished"):
        if _s(e.get("outcome")) in ("failed", "error"):
            out.append(_problem(e.get("ts"), "helper", "A helper failed", agent=_s(e.get("node_id")),
                                message=_s(e.get("error") or e.get("summary")), source="delegation_finished"))
    for e in audit.of("postrun_failed"):
        out.append(_problem(e.get("ts"), "integrity", "Post-run checks failed",
                            message="; ".join(f"{v.get('invariant')}: {v.get('detail')}" for v in _list(e.get("violations"))
                                              if isinstance(v, dict)), source="postrun_failed"))
    res = audit.last("postrun_result")
    if res and _s(res.get("state")) in ("failed", "indeterminate"):
        out.append(_problem(res.get("ts"), "integrity", f"Post-run validation: {res.get('state')}",
                            message="; ".join(f"{v.get('invariant')}: {v.get('detail')}"
                                              for v in _list(res.get("failed")) + _list(res.get("missing"))
                                              if isinstance(v, dict)), source="postrun_result"))
    out.sort(key=lambda p: (p["at"] or "~", PROBLEM_RANK.get(p["kind"], 99)))
    return out


# Describes the workflows of a composed run in order (harness.ui.composition.read): each
# with what it did, what it was handed and handed on and its verdict, the loop that
# stopped the chain and those that did not start, a hand-off Haskap could not carry, and
# "problems" holds the stop and the defect.
# Returns: that dict, or None for a run of one workflow or when the composition cannot
#   be read.
def workflows_of(run_dir: Path) -> dict | None:
    from harness.ui import composition

    try:
        info = composition.read(Path(run_dir))
    except Exception:  # noqa: BLE001 - a diagnosis, never a reason there is no report
        return None
    if not info:
        return None
    said = {"completed": "Completed", "handed_on": "Completed and handed on", "running": "Running",
            "paused": "Paused", "stopped": "Stopped", "planned": "Not reached yet",
            "not_started": "Did not start"}
    rows = []
    for p in info["phases"]:
        state = p["state"]
        head = (f"{p['outcome']['words']}" + (", handed on" if state == "handed_on" else "")
                if p.get("outcome") else said.get(state, state))
        rows.append({"blueprint": p["blueprint"], "name": p["name"], "kind": p["kind"],
                     "state": state, "said": head,
                     "detail": _s(p.get("reason") or (p.get("outcome") or {}).get("detail"), 600),
                     "handed_in": p.get("handed_in", ""), "handed_out": p.get("handed_out", ""),
                     "final": bool(p.get("final")), "verdict": list(p.get("verdict") or [])})
    problems = []
    stop = info.get("stopped")
    if stop:
        problems.append(_problem(
            stop.get("at", ""), "workflow_chain", f"The chain stopped at {stop['name']}",
            message=(f"{stop['name']} ended: {stop['outcome_words'] or 'not completed'}. "
                     + (stop["reason"] or f"{', '.join(stop['not_started'])} did not start.")),
            source="loop_handoff"))
    if info.get("defect"):
        problems.append(_problem(info.get("defect_at", ""), "workflow_handoff",
                                 "A Haskap defect blocked a workflow, so nothing was handed on"
                                 if info.get("defect_blocked") else
                                 "A hand-off between workflows could not be carried",
                                 message=info["defect"], source="loop_handoff"))
    return {"workflows": rows, "handoffs": [
                {k: h.get(k) for k in ("outcome", "from_name", "to_name", "label", "words",
                                       "taken_up_from")} for h in info["handoffs"]],
            "stopped_by": (stop or {}).get("name", ""), "not_started": (stop or {}).get("not_started", []),
            "defect": info.get("defect", ""), "problems": problems}


# Describes how the run is linked to others by resuming: the run it continues (its
# start's resumed_from), the runs that continued it (successors), helpers it took over,
# extra time granted, and what it took up from a runtime's record or asked again and why.
def resumed_of(audit: Audit, successors: Sequence[str]) -> dict:
    head = audit.head
    out: dict[str, Any] = {}
    if _s(head.get("resumed_from")):
        # The run it continues is its start's (harness.record.lineage's edge).
        out["from"] = _s(head.get("resumed_from"))
    for e in audit.of("run_resumed"):
        out["detail"] = _s(e.get("detail"), 400)
        out["conversations"] = _s(e.get("conversations"))
    if successors:
        out["resumed_by"] = list(successors)
    taken = [_s(e.get("node_id")) for e in audit.of("delegation_requested") if _s(e.get("resumed_from"))]
    if taken:
        out["helpers_taken_over"] = len(taken)
    for e in audit.of("deadline_extended"):
        out["more_time"] = {"extra_seconds": e.get("extra_seconds"), "by": _s(e.get("by"))}
    # What it took up instead of asking again, and what it asked again and why
    # (harness.agents.resume_notes, harness.subscription.runtime_records): an
    # answer recovered from a runtime's own record names exactly which one.
    taken = [{"kind": _s(e.get("kind")), "stage": _s(e.get("stage")), "role": _s(e.get("agent_role")),
              "round": e.get("round"), "detail": _s(e.get("detail"), 900),
              **{k: e.get(k) for k in ("record_file", "record_index", "turn_id", "text_sha256")
                 if e.get(k) not in (None, "")}}
             for e in audit.of("resume_take_up")
             if _s(e.get("kind")) in ("recovered_from_runtime_record", "asked_again")]
    if taken:
        out["taken_up"] = taken[:LIST_CAP]
    return out


# Returns the post-run validation as the run recorded it (postrun_result) beside the
# state of its evidence now (harness.decide.integrity.state; an error reading it is
# reported as "indeterminate"), and the spans chain result.
def integrity_of(run_dir: Path, audit: Audit, spans_chain: dict | None) -> dict:
    from harness.decide import integrity

    try:
        st = integrity.state(run_dir)
    except Exception as exc:  # noqa: BLE001 - never a reason there is no report
        st = {"state": "indeterminate", "reasons": [f"its record could not be read: {exc}"], "warnings": []}
    res = audit.last("postrun_result")
    out: dict[str, Any] = {"state": st.get("state"), "reasons": st.get("reasons") or [],
                           "warnings": st.get("warnings") or [], "candidate": st.get("candidate") or {}}
    if res:
        out["recorded"] = {"state": _s(res.get("state")), "at": _s(res.get("ts")),
                           "evidence_sha256": _s(res.get("evidence_sha256")),
                           "failed": _list(res.get("failed")), "missing": _list(res.get("missing"))}
    if spans_chain is not None:
        out["spans_chain"] = spans_chain
    return out


# Returns what work the run kept: candidates and their branches, the working copy and
# base, removed worktrees, the helpers' checkpoint counts, the roles that completed and
# the pause checkpoints.
def saved_work_of(audit: Audit, candidates: list[dict], delegation: dict, checkpoints: list[dict]) -> dict:
    wc = audit.of("working_copy")
    out: dict[str, Any] = {"candidates": len(candidates),
                           "checkpoint_candidates": sum(1 for c in candidates if c.get("snapshot") == "checkpoint"),
                           "branches": sorted({c["branch"] for c in candidates if c.get("branch")})[:20]}
    if wc:
        out["working_copy"] = _s(wc[0].get("path"))
        out["base_sha"] = _s(wc[0].get("base_sha"))
    removed = audit.of("worktrees_removed")
    if removed:
        out["worktrees_removed"] = sum(len(_list(e.get("paths"))) for e in removed)
    cp = delegation.get("checkpoint") or {}
    if cp:
        out["helpers"] = {"finished": len(_list(cp.get("finished"))), "remaining": len(_list(cp.get("remaining"))),
                          "resumable": len(_list(cp.get("resumable"))), "failed": len(_list(cp.get("failed")))}
    out["completed_roles"] = sum(1 for e in audit.of("role_ended") if _s(e.get("outcome")) in ("ok", "replayed"))
    if checkpoints:
        out["checkpoints"] = len(checkpoints)
    return out


# ------------------------------------------------------------ plain explanations

# Returns "<model> on <connection>", or whichever of the two is known.
def _on(model: str, connection: str) -> str:
    return f"{model} on {connection}" if model and connection else (model or connection)


# Returns one side of a move as a person reads it (model on connection, or the billing words).
def _side(names: AgentIds, side: dict) -> str:
    side = _dict(side)
    if side.get("model") or side.get("connection"):
        return _on(names.model(side.get("model")), _s(side.get("connection")))
    return BILLING_WORDS.get(_s(side.get("label")), names.text(side.get("label")))


# Returns where an agent's work was billed before a billing move to a pause, as its calls
# say: a run's billing starts at "plan", so a pause of an agent none of whose calls ran on a
# plan is recorded from "plan" too. Such a move is said from "api" when its calls ran on API
# keys, and from "" when it made no call; any other move keeps its recorded label.
def _billed_from(agents: Sequence[dict], t: dict, label: str) -> str:
    if label != "plan" or _s(_dict(t.get("to")).get("label")) != "paused" or not t.get("role"):
        return label
    ran = {_s(x.get("billing")) for a in agents if a.get("role") == t.get("role")
           for x in a.get("attempts", [])}
    if "subscription" in ran:
        return label
    return "api" if "api" in ran else ""


# Returns why a move or a limit happened: the kind in words, then what the provider or
# the harness called it when that adds something.
def _why(names: AgentIds, cause: str, detail: str = "") -> str:
    words = KIND_WORDS.get(cause) or names.text(cause)
    said = names.text(detail)
    return words + (f" ({said})" if said and said.lower() != words.lower() else "")


# Returns a row's heading as words: a failure kind's meaning, else the label cleaned of
# identifiers.
def _title(n: AgentIds, label: Any) -> str:
    words = KIND_WORDS.get(_s(label))
    return (words[:1].upper() + words[1:]) if words else n.text(label)


# Adds to every row of the summary the words a person reads (agent names, model names,
# plain sentences) beside the identifiers the row already carries: what failed, agents,
# configured chains, starting routes, transitions, exhausted chains, limits, the helper
# tree, candidates and spending. The page shows the words and keeps the ids in its
# technical details; the downloaded report keeps both.
# Side effects: Changes summary and candidates in place.
def explain(summary: dict, names: AgentIds, candidates: Sequence[dict] = ()) -> None:
    n = names
    for p in summary["what_failed"]:
        p["agent_name"] = n.path(p.get("agent"))
        p["title"] = _title(n, p.get("label"))
        p["model_name"] = n.model(p.get("model"))
        p["plain"] = _s(p.get("plain")) or n.text(p.get("message"))
        if p.get("handled"):
            p["handled_plain"] = n.text(p["handled"])
    for a in summary["agents"]:
        a["agent_name"] = n.path(a["builder_id"]) if a.get("builder_id") else n.label(a.get("agent"))
        a["model_name"] = n.model(a.get("model"))
        a["outcome_plain"] = OUTCOME_WORDS.get(_s(a.get("outcome")), n.text(a.get("outcome")))
        a["detail_plain"] = n.text(a.get("detail"))
        for t in a.get("attempts", []):
            t["model_name"] = n.model(t.get("model"))
        for x in a.get("ran_on", []):
            x["model_name"] = n.model(x.get("model"))
    for c in summary["configured_at_start"]:
        c["agent_name"] = n.label(c["agent"])
        if c.get("parent"):
            c["parent_name"] = n.path(c["parent"])
        for e in c["chain"]:
            e["model_name"] = n.model(e.get("model"))
    for r in summary["routes_started_on"]:
        r["agent_name"] = n.label(r.get("slot")) if r.get("slot") else n.label_of(r.get("role", ""), "")
        r["model_name"] = n.model(r.get("model"))
    for t in summary["transitions"]:
        t["agent_name"] = n.path(t.get("agent")) if t.get("agent") else n.label_of(t.get("role", ""), "")
        t["model_name"] = n.model(t.get("model"))
        frm, to = _dict(t.get("from")), _dict(t.get("to"))
        if t["kind"] == "billing":
            frm = {**frm, "label": _billed_from(summary["agents"], t, _s(frm.get("label")))}
        t["from_plain"], t["to_plain"] = _side(n, frm), _side(n, to)
        if t["kind"] == "billing":
            t["title"] = "Switched how this agent is billed"
            t["move_plain"] = BILLING_MOVES.get((_s(frm.get("label")), _s(to.get("label")))) or (
                f"Moved from {t['from_plain'] or 'its previous billing'} to {t['to_plain'] or 'its new billing'}")
            t["why_plain"] = _why(n, _s(t.get("cause")), _s(_dict(t.get("failure")).get("label")))
            t["detail_plain"] = n.text(t.get("detail"))
        elif t["kind"] == "chain":
            t["title"] = "Backup ruled out" if t.get("outcome") == "skipped" else "Moved to the next connection"
            t["move_plain"] = (t["from_plain"] + " → " if t["from_plain"] else "") + t["to_plain"]
            kind = _s(_dict(t.get("cause_detail")).get("kind"))
            t["why_plain"] = _why(n, kind, _s(t.get("cause"))) if kind else n.text(t.get("cause"))
            t["detail_plain"] = n.text(t.get("detail"))
            t["ruled_out_plain"] = n.text(t.get("ruled_out_because"))
            t["checks_plain"] = [{"what": CHECK_WORDS.get(k, n.text(k)), "ok": v.get("ok", True),
                                  "reason": n.text(v.get("reason"))} for k, v in _dict(t.get("checks")).items()]
        elif t["kind"] == "reviewer":
            t["title"] = "Reviewer replaced"
            t["why_plain"] = "to keep the review independent of the work it reviews"
            t["detail_plain"] = n.text(t.get("detail"))
        elif t["kind"] == "helper":
            t["title"] = "Helper moved to another connection"
            t["move_plain"] = t["to_plain"]
            t["why_plain"] = _why(n, _s(t.get("cause")))
    for x in summary["chain_exhausted"]:
        x["agent_name"] = n.label(x.get("agent"))
        x["left_plain"] = n.text(_left_reasons(x["entries"]))
        for e in x["entries"]:
            e["model_name"] = n.model(e.get("model"))
            said = n.text(e.get("reason") or e.get("cause") or e.get("outcome"))
            e["plain"] = (_on(e["model_name"], _s(e.get("connection"))) + ": "
                          + ("not tried. " if e.get("outcome") == "skipped" else "") + said)
    for lim in summary["limits"]:
        lim["agent_name"] = n.label(lim.get("agent")) if lim.get("agent") else (
            n.label_of(lim.get("role", ""), "") if lim.get("role") else "")
        lim["model_name"] = n.model(lim.get("model"))
        lim["title"] = _title(n, lim.get("label") or lim.get("kind"))
        lim["plain"] = n.text(lim.get("message"))
    d = summary["delegation"]
    for node in _walk(d.get("tree") or []):
        node["name"] = n.label(node["id"]) if node.get("id") else n.asker(_s(node.get("role")), _s(node.get("agent")))
        if node.get("asked_by"):
            # A top-level agent by the name its group has (its role's lead, never
            # the role's id); a helper's helper by its path.
            node["asked_by_name"] = (n.path(node["asked_by"]) if node.get("parent_node")
                                     else n.asker(_s(node.get("asker_role")), _s(node["asked_by"])))
        node["model_name"] = n.model(node.get("model"))
        node["status_plain"] = n.text(node.get("status"))
        for x in node.get("ran_on") or []:
            x["model_name"] = n.model(x.get("model"))
            x["reason_plain"] = _why(n, _s(x.get("reason"))) if x.get("reason") not in ("", "primary") else ""
        node["error_plain"] = n.text(node.get("error"))
        node["reason_plain"] = n.text(node.get("reason"))
        node["family_name"] = family_name(node.get("family"))
    d["family_names"] = [family_name(f) for f in _list(d.get("families"))]
    for h in d.get("halted") or []:
        h["plain"] = n.text(h.get("detail"))
    for c in candidates:
        c["agent_name"] = n.label(c.get("builder_id"))
        c["model_name"] = n.model(c.get("model"))
        c["family_name"] = family_name(c.get("family"))
    sp = _dict(summary["spending"].get("approved_at_start"))
    if sp.get("fallback_on"):
        sp["fallback_on_plain"] = [{"usage_limit": "usage limits", "rate_limit": "rate limits"}.get(
            _s(k), _spaced(k)) for k in _list(sp["fallback_on"])]


# Returns a model family as a person reads it (FAMILY_WORDS, else capitalised; "" for none).
def family_name(family: Any) -> str:
    f = _s(family)
    return FAMILY_WORDS.get(f, f[:1].upper() + f[1:]) if f else ""


# Returns a gate check's name as words ("required_check:tests" as "Required check: tests").
def _check_words(check: str) -> str:
    c = re.sub(r":", ": ", _spaced(check))
    return c[:1].upper() + c[1:]


# Adds to a pause the words for what it waits on: the agent, the model, its chain's
# models, the note and the next step.
# Side effects: Changes pause in place.
def explain_pause(pause: dict, n: AgentIds) -> None:
    chain = _dict(pause.get("chain"))
    pause["agent_name"] = (_s(chain.get("agent_label")) or n.path(chain.get("agent"))
                           or n.label_of(_s(pause.get("role")), ""))
    pause["model_name"] = n.model(pause.get("model"))
    for e in chain.get("entries") or []:
        e["model_name"] = n.model(e.get("model"))
    pause["note_plain"] = n.text(pause.get("note"))
    pause["next_plain"] = _spaced(pause.get("next"))


# Returns the identifiers the readable summary leaves out, with what each is called
# there: agents, connections, models, the failure kinds and codes behind a limit, and
# the events the summary was read from.
def technical_of(summary: dict, names: AgentIds, audit: Audit) -> dict:
    agents: dict[str, dict] = {}
    routes: dict[str, str] = {}
    failures: dict[tuple, dict] = {}

    # Records an agent id (not a bare role name) with its label and extra fields.
    def agent(ident: Any, **extra: Any) -> None:
        ident = _s(ident)
        # An id, not a role's name used where a record names no agent.
        if ident and (ident in names._labels or ident in names._seen or re.search(r"[-_.]", ident)):
            agents.setdefault(ident, {"id": ident, "name": names.label(ident)}).update(
                {k: v for k, v in extra.items() if v})

    # Records a route id with its connection name.
    def route(r: Any) -> None:
        r = _s(r)
        if r:
            routes.setdefault(r, connection_of(r))

    # Records a failure kind and code with what it means (a token limit's code means that
    # limit, not the agent's requests).
    def failure(kind: Any, code: Any = "", label: Any = "") -> None:
        kind, code = _s(kind), _s(code)
        if kind and kind != "none":
            from harness.ui import token_pause

            # A token limit's code means that limit, not the agent's requests.
            tw = token_pause.LABEL.get(code, "").removeprefix("Paused: ")
            failures.setdefault((kind, code), {"kind": kind, "code": code,
                                               "meaning": tw or KIND_WORDS.get(kind, ""),
                                               "label": names.text(label)})

    for c in summary["configured_at_start"]:
        agent(c["agent"], profile=c.get("profile"), parent=c.get("parent"))
        for e in c["chain"]:
            route(e.get("route"))
    for r in summary["routes_started_on"]:
        agent(r.get("slot"))
        route(r.get("route"))
    for a in summary["agents"]:
        agent(a.get("agent"))
        agent(a.get("builder_id"))
        for t in a.get("attempts", []):
            for f in t.get("failures") or []:
                failure(f)
    for t in summary["transitions"]:
        agent(t.get("agent"))
        for side in ("from", "to"):
            route(_dict(t.get(side)).get("route"))
        c = _dict(t.get("cause_detail"))
        failure(c.get("kind") or t.get("cause"), c.get("code"), c.get("label"))
        failure(_dict(t.get("failure")).get("kind"), "", _dict(t.get("failure")).get("label"))
    for x in summary["chain_exhausted"]:
        agent(x.get("agent"))
        for e in x["entries"]:
            route(e.get("route"))
            failure(e.get("cause_kind"), "", e.get("reason"))
    for lim in summary["limits"]:
        failure(lim.get("kind"), lim.get("code"), lim.get("label"))
        agent(lim.get("agent"))
    for p in summary["what_failed"]:
        agent(p.get("agent"))
    for node in _walk(summary["delegation"].get("tree") or []):
        agent(node.get("id"))
        route(node.get("route"))
        for x in node.get("ran_on") or []:
            route(x.get("route"))
    for rec in audit.records:
        for key in ("agent_id", "builder_id", "node_id", "parent", "agent"):
            agent(rec.get(key))
    models = {ref: names.model(ref) for ref in sorted(names._models)}
    messages = []
    for kind, rows in (("failure", summary["what_failed"]), ("limit", summary["limits"])):
        for r in rows[:LIST_CAP]:
            if r.get("message"):
                messages.append({"in": kind, "source": _s(r.get("source")), "text": _s(r.get("message"), 800)})
    for t in summary["transitions"]:
        if t.get("detail"):
            messages.append({"in": "move", "source": _s(t.get("event") or t.get("kind")), "text": _s(t["detail"], 800)})
    return {"agents": sorted(agents.values(), key=lambda a: a["id"]),
            "connections": [{"id": k, "name": v} for k, v in sorted(routes.items())],
            "models": [{"ref": k, "name": v} for k, v in models.items()],
            "failures": sorted(failures.values(), key=lambda f: (f["kind"], f["code"])),
            "events": dict(sorted(Counter(_s(r.get("event")) for r in audit.records).items())),
            "messages": messages[:60]}


# ------------------------------------------------------- validation and integrity

VALIDATION_LABELS = {"passed": "Passed", "failed": "Failed", "incomplete": "Incomplete",
                     "not_recorded": "Not recorded", "unknown": "Unknown", "pending": "Pending",
                     "sound": "Record sound; the task did not pass"}


# Returns a validation finding as "<invariant in words>: <detail>".
def _finding(v: Any) -> str:
    v = _dict(v)
    return f"{re.sub('-', ' ', _s(v.get('invariant')))}: {_s(v.get('detail'), 300)}".strip(": ")


# Says what happened to the run's post-run validation, from recorded evidence only.
# Inputs: integrity is integrity_of's result; schema and current the run's and this
#   version's schema numbers; damaged the audit's damaged line numbers; head_ok whether
#   the log opens with a run or spec start.
# Returns: {"state", "label", "reason", "what_to_do", ...}, state being "passed" or
#   "failed" (a recorded result; a pass only when its evidence is the evidence on record
#   now), "sound" (a pass that holds on a run whose status is not publishable),
#   "incomplete" (the run ended, paused or stopped with no result), "not_recorded"
#   (another schema, or damaged lines that may have held it), "unknown" (a result that cannot be relied on) or "pending". An
#   absent field is never read as "not finished".
def validation_of(audit: Audit, *, integrity: dict, schema: Any, current: Any, status: str,
                  running: bool, damaged: Sequence[int], head_ok: bool) -> dict:
    res = audit.last("postrun_result")
    reasons = [_s(r) for r in _list(integrity.get("reasons"))]

    # Returns one validation answer with its label.
    def out(state: str, reason: str, todo: str, **extra: Any) -> dict:
        return {"state": state, "label": VALIDATION_LABELS[state], "reason": reason, "what_to_do": todo, **extra}

    if res and damaged:
        shown = ", ".join(str(n) for n in list(damaged)[:6])
        return out("unknown", f"A result is recorded, but the decision trail has damaged line(s) ({shown}), so it "
                   "cannot be confirmed that the result describes what the run did.",
                   "Do not approve this run on that result. Run the task again.", recorded_at=_s(res.get("ts")))
    if res:
        failed = [_finding(v) for v in _list(res.get("failed"))]
        missing = [_finding(v) for v in _list(res.get("missing"))]
        at = _s(res.get("ts"))
        rec = _s(res.get("state"))
        if rec == "failed":
            return out("failed", "The run's post-run validation recorded a result: required checks found problems. "
                       "The reasons are listed.",
                       "Nothing can override a failed validation. Read the reasons, then run the task again.",
                       failed=failed, missing=missing, recorded_at=at)
        from harness.record.statuses import PUBLISHABLE

        if rec == "passed" and integrity.get("state") == "passed" and status not in PUBLISHABLE:
            # The record is consistent with what the run did; that is all it
            # says. A run that failed, stopped or paused has not passed its
            # task, and a green "Passed" here would read as if it had.
            from harness.subscription.continuation import paused_on_connection

            dropped = paused_on_connection(audit.of("billing_transition"))
            ended = {"run_failed": "stopped on a fault", "interrupted": "was interrupted",
                     "paused_limit": ("paused when the connection to the provider dropped" if dropped
                                      else "paused at a limit"),
                     "paused_budget": "paused at a spending threshold"
                     }.get(status, f"ended as {status!r}" if status else "ended without an outcome")
            return out("sound", "The run's post-run validation found its record consistent with what it did, "
                       f"and the evidence it checked is the evidence on record now. That is not a result for "
                       f"the task: the run {ended}, so the task has not passed.",
                       "Nothing to do for the validation; see how the run ended.", recorded_at=at)
        if rec == "passed" and integrity.get("state") == "passed":
            return out("passed", "The run's post-run validation recorded a pass, and the evidence it checked is "
                       "the evidence on record now.", "Nothing to do for the validation.", recorded_at=at)
        if rec == "passed":
            return out("unknown", "A pass was recorded, but it can no longer be relied on: "
                       + (" ".join(reasons) or "the evidence it checked has changed."),
                       "Do not approve this run on that result. Run the task again.", recorded_at=at)
        return out("unknown", "The validation ran but could not establish what it needed"
                   + (": " + "; ".join(missing) if missing else ".") + " So it neither passed nor failed.",
                   "Approval stays unavailable. Run the task again.", missing=missing, failed=failed, recorded_at=at)
    if damaged:
        shown = ", ".join(str(n) for n in list(damaged)[:6])
        return out("not_recorded", f"The decision trail has damaged line(s) ({shown}); a validation result may "
                   "have been written in them, so none can be read.",
                   "These records cannot be approved or published. Run the task again for a validated run.")
    if not head_ok:
        return out("unknown", "This log does not open with the start of a run this version recorded, so it cannot "
                   "say whether a validation ran.", "Treat it as a record only.")
    if isinstance(schema, int) and isinstance(current, int) and schema != current:
        return out("not_recorded", f"This run was written under schema {schema}; this version records its "
                   f"validation under schema {current}. Its records hold no validation result, and a field the "
                   "schema did not have is not read as a failure.",
                   "It is a historical record: it cannot be approved or published. Run the task again for a "
                   "validated run.")
    if running:
        return out("pending", "The run is still working; its post-run validation runs after it ends.",
                   "Wait for the run to end.")
    ended = bool(audit.of("run_end"))
    if ended and integrity.get("state") == "pending":
        return out("pending", "The run ended moments ago and its post-run validation is running.",
                   "Wait a moment and open this again.")
    from harness.subscription.continuation import paused_on_connection

    why = {"paused_limit": ("The run paused when the connection to the provider dropped"
                            if paused_on_connection(audit.of("billing_transition"))
                            else "The run paused at a limit")
                           + " before its post-run validation ran; validation runs when a run completes.",
           "paused_budget": "The run paused at a spending threshold before its post-run validation ran; validation "
                            "runs when a run completes.",
           "interrupted": "The run was stopped before its post-run validation ran.",
           "run_failed": "The run stopped on a fault before its post-run validation ran."}.get(status)
    if why:
        todo = ("Its work is saved. Continue the run from its page; validation runs when it completes."
                if status.startswith("paused") else
                "No result was recorded and none can be added to this run. Run the task again to get one.")
        return out("incomplete", why, todo)
    if ended or status:
        return out("incomplete", "The audit shows the run ended without a post-run validation result: the step "
                   "did not start or did not finish. That is not a failed check.",
                   "No result was recorded and none can be added to this run. Run the task again to get one.")
    return out("incomplete", "The run's record stops without an end and nothing is working on it, so its "
               "post-run validation never ran.", "What it finished is kept. Start the task again to continue.")


# Returns the span log's state with its sentence: "intact", "broken", "not_recorded" (no
# file) or "unknown" (not checked).
def span_log_of(spans_chain: dict | None, files: Files) -> dict:
    if spans_chain is None:
        return {"state": "not_recorded", "label": "Not recorded",
                "reason": "This run's directory has no span log, so its hash chain cannot be checked."}
    if spans_chain.get("ok") is True:
        return {"state": "intact", "label": "Intact", "reason": _s(spans_chain.get("detail"))}
    if spans_chain.get("ok") is False:
        return {"state": "broken", "label": "Broken", "reason": _s(spans_chain.get("detail"))}
    return {"state": "unknown", "label": "Unknown", "reason": _s(spans_chain.get("detail"))}


# Returns whether the pause checkpoints still match the digests the audit recorded
# ("intact" or "broken" with a sentence), or None without checkpoints.
def checkpoints_state(checkpoints: list[dict]) -> dict | None:
    if not checkpoints:
        return None
    bad = [c for c in checkpoints if not c.get("verified")]
    if not bad:
        return {"state": "intact", "label": "Match",
                "reason": f"{len(checkpoints)} pause checkpoint(s) match the digest recorded when they were written."}
    return {"state": "broken", "label": "Do not match",
            "reason": f"{len(bad)} of {len(checkpoints)} pause checkpoint(s) do not match the digest recorded "
                      "when they were written (changed, missing or unreadable)."}


# ------------------------------------------------------------------- the status

# Says how the run ended from its records alone, for a run whose live view cannot be
# built: its status (ticket_outcome, run_failed, interruption or a Task Planner
# ending), whether it still runs (by run_end and heartbeat.json) and its liveness and state.
def _status_from_records(audit: Audit, files: Files) -> dict:
    outcome = audit.last("ticket_outcome")
    failed = audit.last("run_failed")
    spec_end = {"spec_ticket": "spec_ticket_written", "spec_refused": "spec_refused", "spec_no_ticket": "spec_no_ticket",
                "spec_paused": "spec_paused"}
    spec = next((spec_end[n] for n in reversed([_s(r.get("event")) for r in audit.records]) if n in spec_end), "")
    status = _s(outcome.get("status")) or ("run_failed" if failed else
                                           ("spec_interrupted" if audit.head.get("event") == "spec_start" else "interrupted")
                                           if audit.of("run_interrupted") else spec)
    hb, _bad = files.json("heartbeat.json")
    age, ended = None, False
    if hb:
        try:
            from datetime import UTC, datetime

            age = max(0.0, time.time() - datetime.fromisoformat(_s(hb.get("ts"))).astimezone(UTC).timestamp())
        except ValueError:
            age = None
        ended = bool(hb.get("ended"))
    ended_ts = _s(audit.last("run_end").get("ts")) or (_s(audit.records[-1].get("ts")) if audit.records else "")
    running = not status and not audit.of("run_end") and bool(audit.records) and not ended
    liveness = operations.liveness(heartbeat_age=age, heartbeat_ended=ended) if running else operations.LIVE
    state = operations.state_of_status(status or ("running" if running else "unknown"), running=running,
                                       liveness=liveness)
    return {"status": status or ("running" if running else "unknown"), "state": state, "running": running,
            "liveness": liveness, "ended": "" if running else ended_ts}


# Returns one problem as a sentence in the words explain() gave it.
def _sentence(problem: dict) -> str:
    who = problem.get("agent_name") or ""
    on = ""
    if problem.get("model_name"):
        on = f" ({_on(problem['model_name'], _s(problem.get('connection')))})"
    msg = problem.get("plain") or ""
    head = f"{who}: " if who else ""
    return f"{head}{problem.get('title') or problem['label']}{on}" + (f". {msg}" if msg else "")


# Returns "<n> <thing>" with "s" unless n is 1.
def _count(n: int, thing: str) -> str:
    return f"{n} {thing}" + ("" if n == 1 else "s")


# Returns the execution model (harness.ui.execution.model) condensed for the report: the
# run's state and why it stopped, the fault, each round's candidates and the steps left
# undone; None when it cannot be built.
def _execution_summary(run_dir: Path) -> dict | None:
    from harness.ui import execution

    try:
        m = execution.model(run_dir)
    except Exception:  # noqa: BLE001 - the report without it, never a failed report
        return None
    run = m["run"]
    return {"state": run["state"], "stopped_because": run["stopped_because"],
            "fault": ({k: (m["fault"] or {}).get(k) for k in (
                "where", "established", "basis", "round", "candidate_id", "step", "execution",
                "detail", "paths", "at")} if m.get("fault") else None),
            "rounds": [{"number": r["number"], "state": r["state"],
                        "decision": (r.get("decision") or {}).get("action", ""),
                        "candidates": [{"key": c["key"], "state": c["state"],
                                        "verdicts": c["verdicts"]} for c in r["candidates"]]}
                       for r in m["rounds"]],
            "incomplete": [{"round": x["round"], "label": x["label"], "state": x["state"]}
                           for x in m["incomplete"]]}


# Returns one or two sentences: where the run stands and, when it did not end well, the
# first thing that stopped it (the most decisive open problem). A record that can be
# read but not acted on returns its own sentence first; a finished run says where it
# stands as the run page's header does.
def headline_of(status: dict, label: str, meaning: str, problems: list[dict], *, record: dict | None = None,
                phase: dict | None = None) -> str:
    if record:
        return _s(record.get("sentence"))
    s = status["state"]
    phase = phase or {}
    open_problems = [p for p in problems if not p.get("handled") and not p.get("covered_by")]
    ranked = sorted(open_problems, key=lambda p: (PROBLEM_RANK.get(p["kind"], 99), p["at"] or "~"))
    if s in (operations.RUNNING, operations.STARTING):
        return "Running. " + (f"{_count(len(open_problems), 'problem')} recorded so far." if open_problems
                              else "No problem recorded so far.")
    head = _s(phase.get("label") or label).rstrip(".")
    if s == operations.COMPLETED and not open_problems:
        handled = len([p for p in problems if p.get("handled")])
        return f"{head}." + (f" {_count(handled, 'failure')} on the way {'was' if handled == 1 else 'were'} "
                             "handled by the run." if handled else "")
    if s == operations.COMPLETED:
        return f"{head}, with {_count(len(open_problems), 'problem')} recorded along the way."
    if ranked:
        top = ranked[0]
        if top["kind"] == "request_bound":
            if tw := token_words(top):
                # A token limit, not the agent's requests (harness.ui.token_pause).
                return f"Paused with its work saved: {tw}."
            return "Paused with its work saved. " + bound_sentence(top)
        if top["kind"] == "chain_exhausted":
            return f"{'Paused with its work saved.' if top.get('action') == 'paused' else 'Stopped.'} {_sentence(top)}"
        if top["kind"] == "plan_limit":
            return _sentence(top)         # its own label says what it paused at
        return f"{label}: {_sentence(top)}"
    if s == operations.INTERRUPTED:
        return "The run ended without recording how. What it finished is kept."
    return f"{label}: {meaning}".rstrip(": ").strip() if meaning else label


# Builds the troubleshooting summary of one run directory (see the module paragraph).
# Inputs: live is the reader's live view when it could be built (phase, outcome,
#   continuation, spending checkpoint, running/state/liveness); live_error is why it
#   could not; checkout is the checkout's current state (reported as checkout_now);
#   successors are the runs that resumed this one; with_events adds every audit record,
#   for the download.
# Returns: _build_run's result.
# Side effects: Sets the SIGNED_IN context variable to this run's sign-in routes for the
#   duration of the build only.
def build_run(run_dir: Path, *, source: str = "", live: dict | None = None, live_error: str = "",
              checkout: dict | None = None, successors: Sequence[str] = (),
              with_events: bool = False) -> dict:
    files = Files(Path(run_dir))
    token = SIGNED_IN.set(signed_in_routes(files.lines("audit.jsonl").records))
    try:
        return _build_run(Path(run_dir), files, source=source, live=live, live_error=live_error,
                          checkout=checkout, successors=successors, with_events=with_events)
    finally:
        SIGNED_IN.reset(token)


# Does build_run's work: reads the run's files once (Files), lists what is missing or
# damaged under gaps, notes schema and unknown events, builds every section (calls,
# agents, routes, configuration, transitions, checkpoints, limits, spending, vision,
# delegation, candidates, spans chain, integrity, problems, composed workflows, resume
# links, the failing agent's activity), how it ended (from the live view when given,
# else the records, with the record restriction and token pause in the run page's
# words), what to do now, the validation and integrity facts, and the headline.
# Returns: {"run_id", "source", "binding", "summary", "candidates", "evidence",
#   "records"} plus "checkout_now" and "audit_records" (with "audit_damaged_lines")
#   when asked for. binding.ok is false when records in the directory name another run.
def _build_run(run_dir: Path, files: Files, *, source: str, live: dict | None, live_error: str,
               checkout: dict | None, successors: Sequence[str], with_events: bool) -> dict:
    audit = Audit(files.lines("audit.jsonl"))
    proxy = files.lines("proxy.jsonl")
    spans = files.lines("spans.jsonl", cap=SPANS_CAP)
    workflow, wf_bad = files.json("workflow.json")
    gaps: list[str] = []

    # --- what is missing or damaged, said before anything is read from it
    for name, got in (("audit.jsonl", audit.got), ("proxy.jsonl", proxy), ("spans.jsonl", spans)):
        if got.missing:
            gaps.append(f"{name} does not exist for this run; what it holds is not in this report.")
        elif got.unreadable:
            gaps.append(f"{name} could not be read ({got.unreadable}); what it holds is not in this report.")
        elif got.problems:
            lines = ", ".join(str(p["line"]) for p in got.problems[:8])
            gaps.append(f"{name}: {len(got.problems)} damaged line(s) ({lines}) were skipped and are not "
                        "in this report. The file itself is untouched.")
        if got.incomplete and not got.missing:
            gaps.append(f"{name} ends in an unfinished line: it is still being written, or the writer stopped "
                        "mid-write. The unfinished line is not a record and is not shown.")
    for name in ("requests.jsonl", "billing.jsonl", "authorisations.jsonl"):
        got = files.lines(name)
        if got.problems or got.unreadable:
            gaps.append(f"{name} is damaged or unreadable; its records are partly or wholly not in this report.")
    if wf_bad and wf_bad != "missing":
        gaps.append(f"workflow.json is {wf_bad}; the configuration the run started with cannot be shown.")
    elif wf_bad == "missing":
        gaps.append("This run saved no workflow definition (it was refused before it started, or the file "
                    "is missing); the models each agent used are read from its calls instead.")
    if spans.records and len(spans.records) and (files.dir / "spans.jsonl").stat().st_size > SPANS_CAP:
        gaps.append("spans.jsonl is larger than the report reads; model names in it were not used.")

    # --- schema and unknown events
    head = audit.head
    schema = head.get("schema_version")
    known = _known_event_names()
    unknown = Counter(n for n in audit.by if n and known and n not in known)
    try:
        from harness.record import events

        current = events.SCHEMA
    except Exception:  # noqa: BLE001
        current = None
    if audit.records and head.get("event") not in ("run_start", "spec_start"):
        gaps.append(f"The log opens with {head.get('event')!r}, not run_start: it is not a run this version "
                    "recorded (an evaluation trial, or a log with its start missing). It is shown as written.")
    elif schema is not None and current is not None and schema != current:
        gaps.append(f"Recorded under schema {schema}; this version reads schema {current} only. The record "
                    "was made by an unsupported development version and is not read as a run.")
    if unknown:
        gaps.append(f"{_count(sum(unknown.values()), 'record')} of {_count(len(unknown), 'kind')} this version "
                    "does not know are kept as written; their names are in the technical details.")

    for e in audit.of("incomplete_record_discarded"):
        gaps.append(f"A process restarted on this log cut {_i(e.get('bytes'))} bytes of an unfinished line a "
                    "predecessor never completed (recorded at the time; that line was never a record).")
    if audit.of("record_access_restored"):
        gaps.append("An agent changed the mode of some of this run's records and owner access was restored; "
                    "their content was not changed (the sandbox allows no write to them).")

    calls = calls_of(audit, proxy, spans)
    ids = AgentIds(audit, workflow)
    agents = agents_of(audit, calls, spans, ids)
    started = routes_started_of(audit)
    configured = configured_of(workflow)
    transitions, exhausted = transitions_of(audit, files, ids)
    checkpoints = checkpoints_of(files, audit)
    limits = limits_of(audit, calls, files, checkpoints, ids)
    spending = spending_of(audit, workflow, files)
    vision = vision_of(audit, files)
    delegation = delegation_of(audit, files, ids)
    candidates = candidates_of(audit, ids)
    spans_chain = verify_spans(files)
    integrity = integrity_of(run_dir, audit, spans_chain)
    problems = problems_of(audit, calls, agents, exhausted, transitions, files, ids)
    # A composed plan's workflows: a chain that stopped, or a
    # hand-off Haskap could not carry, is a problem of its own.
    workflows = workflows_of(run_dir)
    if workflows:
        problems += workflows.pop("problems")
        problems.sort(key=lambda p: (p["at"] or "~", PROBLEM_RANK.get(p["kind"], 99)))
    if spans_chain and spans_chain.get("ok") is False:
        problems.append(_problem("", "integrity", "The span log's hash chain does not verify",
                                 message=spans_chain["detail"], source="spans.jsonl"))
    resumed = resumed_of(audit, successors)
    failing = failing_agent_of(audit, files, calls, agents, ids)
    activity = activity_of(files, failing) if failing else None

    unresolved = [c["call_id"] for c in calls.values() if c.get("dispatched") and not c.get("charged")
                  and not c.get("plan")]
    if unresolved:
        spending["calls_without_a_recorded_charge"] = unresolved[:20]
    if not started and not configured and agents:
        gaps.append("No record of the routes the run started with: the models and connections shown are "
                    "those its calls recorded.")

    # --- how it ended
    st = _status_from_records(audit, files)
    if live:
        st["running"] = bool(live.get("running"))
        st["state"] = _s(live.get("state")) or st["state"]
        st["liveness"] = _s(live.get("liveness")) or st["liveness"]
        out_ = _dict(live.get("outcome"))
        st["status"] = _s(out_.get("status")) or st["status"]
    # What can be done with the record at all, from the files, in the words the
    # run list and the run page use: a damaged record, or one of another
    # version, is read-only whatever its last status line says.
    record = None
    try:
        from harness.ui import reader

        record = reader.record_restriction(run_dir)
    except Exception:  # noqa: BLE001 - a diagnosis, never a reason there is no report
        record = None
    if live_error:
        gaps.append("The run page cannot open this record" + (f" ({record['kind']})" if record else "")
                    + "; what is shown here is read from its files alone.")
    recorded_ending: dict[str, Any] = {}
    try:
        from harness.ui import reader

        label = reader.STATUS_LABEL.get(st["status"], st["status"] or "Unrecorded ending")
        meaning = reader.STATUS_MEANING.get(st["status"], "")
        ended = audit.last("loop_outcome")
        if ended.get("kind"):
            # A loop ended on its own recorded outcome: said in the words the run
            # page's header and the Graph's chip use (harness.ui.context_view).
            from harness.ui.context_view import (
                FINAL_CHECKS_FAILED,
                OUTCOME_WORDS,
                bp_outcome,
            )

            label = (FINAL_CHECKS_FAILED if _s(ended.get("status")) == "escalated_gate"
                     and _s(ended["kind"]) in ("resources_exhausted", "external_blocker") else
                     bp_outcome(_s(ended.get("blueprint")), _s(ended["kind"]))
                     or OUTCOME_WORDS.get(_s(ended["kind"]), label))
            meaning = _s(ended.get("detail"), 400)
        phase = _dict(live.get("phase")) if live else {}
        if record and record["kind"] in ("damaged", "unsupported", "unreadable"):
            # As the run list says it: the record cannot be opened as a run.
            recorded_ending = {"status": st["status"], "label": label,
                               "note": "as written in the record; it cannot be acted on here"}
            phase = reader.phase_of("unreadable", running=False, unreadable=record)
            recorded_ending["state"] = st["state"]
            st["status"], st["state"], label, meaning = "unreadable", operations.BLOCKED, record["label"], record["sentence"]
        elif not phase:
            phase = reader.phase_of(st["status"], running=st["running"], liveness=st["liveness"],
                                    record_only=bool(record), history=bool(record),
                                    code=reader.code_checks(run_dir))
            if not record:
                # A run Haskap itself stopped: with its resume, as the run page says it.
                phase = reader.fault_resume(run_dir, st["status"], phase)
            phase = reader.earlier_build(run_dir, phase)
        # Paused at a token limit, not at an agent's requests (harness.ui.token_pause).
        from harness.ui import token_pause

        if code := token_pause.code_of(run_dir) if st["status"] == token_pause.STATUS else "":
            label, meaning = token_pause.LABEL[code], token_pause.NEXT
    except Exception:  # noqa: BLE001 - labels
        label, meaning, phase = st["status"], "", {}

    explain({"what_failed": problems[:LIST_CAP], "agents": agents[:LIST_CAP], "configured_at_start": configured,
             "routes_started_on": started, "transitions": transitions[:LIST_CAP], "chain_exhausted": exhausted,
             "limits": limits[:LIST_CAP], "spending": spending, "delegation": delegation}, ids, candidates)
    recovery: dict[str, Any] = {"action": _s(phase.get("action")), "phase": _s(phase.get("phase")),
                                "what_to_do": ids.text(phase.get("next"), 800),
                                "as_of": "when this report was made"}
    cont = _dict((live or {}).get("continuation"))
    if cont:
        recovery["pause"] = {k: cont.get(k) for k in ("provider", "model", "role", "reset_at", "note", "next",
                                                       "account", "deadline_left", "chain") if cont.get(k) not in (None, "")}
        if cont.get("provider"):
            recovery["pause"]["connection"] = plan_connection(_s(cont.get("provider")))
        recovery["pause"]["intent"] = _dict(cont.get("intent"))
        recovery["pause"]["saved"] = _dict(cont.get("saved"))
        explain_pause(recovery["pause"], ids)
    cpv = _dict((live or {}).get("checkpoint"))
    if cpv:
        recovery["spending_checkpoint"] = {k: cpv.get(k) for k in ("state", "recorded_usd", "unreported_usd", "envelope_usd",
                                                                    "max_addition_usd", "detail") if cpv.get(k) not in (None, "")}
    if record:
        recovery["what_to_do"] = (f"{record['sentence']} Read what it recorded here and download the report; to "
                                  "carry the work on, start the task again. Its files are untouched.")
        recovery["action"] = ""
    elif audit.got.damaged:
        recovery["what_to_do"] = ("This run's record has damaged lines, so it is shown for reading only and cannot be "
                                  "approved, published or resumed from here. Its files are untouched.")
    else:
        stopped = next((p for p in sorted(problems, key=lambda p: PROBLEM_RANK.get(p["kind"], 99))
                        if p["kind"] == "chain_exhausted" and not p.get("handled")), None)
        if stopped is not None and st["state"] not in (operations.RUNNING, operations.COMPLETED):
            who = stopped.get("agent_name") or "the agent"
            if stopped.get("pause_reason") == "spending":
                recovery["what_to_do"] = (f"Its work is saved. {who}'s remaining connections are paid and the approved "
                                          "allowance did not admit them: approve more paid work from the run page, or "
                                          "wait for a connection that is free to come back.")
            elif stopped.get("refused"):
                recovery["what_to_do"] = (f"Update the credentials of the connections in {who}'s chain in Model "
                                          "providers, then retry from the run page. The work so far is kept.")
            elif any(x.get("limit") for x in exhausted):
                recovery["what_to_do"] = (f"Its work is saved. Continue it from the run page when a connection in "
                                          f"{who}'s chain is available again, or approve more paid work there.")
            else:
                recovery["what_to_do"] = (f"Check the connections in {who}'s chain in Model providers, then retry "
                                          "from the run page. The work so far is kept.")
    at_bound = next((p for p in problems if p["kind"] == "request_bound"), None)
    if at_bound is not None and not record and not audit.got.damaged \
            and st["state"] not in (operations.RUNNING, operations.COMPLETED):
        # Not a fault: the agent ran out of requests. Its work is saved and a
        # resume continues it, under the bound in force when it starts.
        where = BOUND_SETTING_WORDS.get(_s(at_bound.get("bound_setting")),
                                        BOUND_SETTING_WORDS["max_iterations_per_agent"]
                                        + " (or HASKAP_PLAN_MAX_REQUESTS for subscription plans)")
        who = at_bound.get("agent_name") or "the agent"
        recovery["action"] = recovery["action"] or "resume"
        # The run page gives more requests itself ("Continue with N more
        # requests"): no file to edit. Where the limit is configured stays in
        # the report as evidence (``bound_setting``), not as the step to take.
        from harness.ui import reader as _reader

        rbv = _reader.request_bound_view(Path(run_dir), "escalated_request_bound") or {}
        from harness.ui import token_pause

        recovery["what_to_do"] = token_pause.NEXT if token_words(at_bound) else (
                                  f"Its work is saved. On the run page, choose Continue with N more "
                                  f"requests and {who} continues where it stopped; the new limit applies "
                                  "to every agent call in the resumed run."
                                  + (" Resuming at the same limit is also offered there."
                                     if rbv.get("same_limit_ok") else
                                     f" {rbv['same_limit_why']}" if rbv.get("same_limit_why") else "")
                                  + " Completed calls are answered from the records, not made again.")
        recovery["bound_setting"] = where
    if resumed.get("resumed_by"):
        recovery["already_resumed_as"] = resumed["resumed_by"]
    if recorded_ending:
        recovery["recorded_ending"] = recorded_ending

    families: dict[str, set[str]] = {}
    for c in candidates:
        families.setdefault(c.get("builder_id") or c.get("candidate_id") or "", set()).add(_s(c.get("family")))
    for n in _walk(delegation.get("tree") or []):
        for f in [n.get("family")] + _list(n.get("families")):
            if f:
                families.setdefault("helpers", set()).add(f)
    contributing = sorted({f for fs in families.values() for f in fs if f})

    esc = audit.last("escalated")
    gate = audit.last("gate")
    decision: dict[str, Any] = {}
    if esc:
        decision = {"reason": _s(esc.get("reason")), "detail": _s(esc.get("detail"), 500), "rounds": esc.get("rounds")}
    if gate and gate.get("passed") is False:
        decision["gate_failures"] = [_s(f) for f in _list(gate.get("failures"))]
        decision["gate_findings"] = [{"check": _s(f.get("check")), "detail": _s(f.get("detail"), 300)}
                                     for f in _list(gate.get("findings")) if isinstance(f, dict) and f.get("passed") is False]

    if decision:
        decision["reason_plain"] = ids.text(_spaced(decision.get("reason")))
        decision["detail_plain"] = ids.text(decision.get("detail"), 500)
        for f in decision.get("gate_findings", []):
            f["check_plain"] = _check_words(f.get("check"))
            f["detail_plain"] = ids.text(f.get("detail"), 300)
    if vision.get("warning"):
        vision["warning_plain"] = ids.text(vision["warning"], 500)

    # The post-run validation and the other integrity facts, each with its
    # state and its one-sentence reason (never inferred from an absent field).
    validation = validation_of(
        audit, integrity=integrity, schema=schema, current=current,
        status=recorded_ending.get("status", st["status"]), running=st["running"],
        damaged=[p["line"] for p in audit.got.problems], head_ok=head.get("event") in ("run_start", "spec_start"))
    integrity["validation"] = validation
    integrity["span_log"] = span_log_of(spans_chain, files)
    cp_state = checkpoints_state(checkpoints)
    if cp_state:
        integrity["checkpoints_state"] = cp_state
    if (integrity.get("state") == "pending" and validation["state"] != "pending") or validation["state"] == "not_recorded":
        # The approval gate calls a run with no end record pending; only a run
        # that is working is. And a record that cannot hold a result is not one
        # whose validation "never completed". What the records show is said
        # once, in validation.
        integrity["state"] = "indeterminate" if integrity.get("state") == "pending" else integrity.get("state")
        integrity["reasons"] = [validation["reason"]]

    summary = {
        "headline": "", "decision": decision, "state": st["state"], "status": st["status"], "status_label": label, "meaning": meaning,
        "running": st["running"], "liveness": st["liveness"], "record": record,
        "started": _s(head.get("ts")), "ended": st["ended"], "objective": _s(head.get("objective"), 300),
        "what_failed": problems[:LIST_CAP], "agents": agents[:LIST_CAP], "configured_at_start": configured,
        "routes_started_on": started, "transitions": transitions[:LIST_CAP], "chain_exhausted": exhausted,
        "limits": limits[:LIST_CAP], "spending": spending, "vision": vision, "delegation": delegation,
        "saved_work": saved_work_of(audit, candidates, delegation, checkpoints), "recovery": recovery,
        "integrity": integrity, "resumed": resumed, "contributing_families": contributing,
        "contributing_family_names": [family_name(f) for f in contributing], "gaps": gaps,
        "checkpoints": checkpoints, "workflow_selected": _selected(workflow),
    }
    if workflows:
        summary["workflows"] = workflows
    if activity is not None:
        summary["failing_agent_activity"] = activity
    # What ran, round by round, where it stopped and what it left undone: the
    # account Graph, Activity, Review and the run header give (harness.ui.execution).
    summary["execution"] = _execution_summary(run_dir)
    # A milestone loop's verifications: the tests not yet due at each (never
    # failures) and the due ones that failed or had no result (harness.ui.due_view).
    with contextlib.suppress(Exception):
        from harness.ui import due_view

        if milestones := due_view.summary(run_dir):
            summary["milestone_checks"] = milestones
    summary["headline"] = headline_of(st, label, meaning, problems, record=record, phase=phase)
    summary["technical"] = technical_of(summary, ids, audit)
    if unknown:
        summary["technical"]["unknown_events"] = dict(sorted(unknown.items()))
    # A request-limit pause as the run page says it: without the counts an earlier
    # record wrote at the pause (the ledger's are on the page); audit_records stay as
    # written.
    from harness.ui import pause_words

    summary, candidates = pause_words.timeless(summary), pause_words.timeless(candidates)

    recorded_ids = Counter(_s(r.get("run_id")) for r in audit.records if r.get("run_id"))
    foreign = {k: v for k, v in recorded_ids.items() if k != run_dir.name}
    out: dict[str, Any] = {
        "run_id": run_dir.name, "source": source,
        "binding": {"directory": run_dir.name, "record_run_ids": sorted(recorded_ids),
                    "records_for_another_run": sum(foreign.values()), "ok": not foreign},
        "summary": summary, "candidates": candidates, "evidence": _inventory(files, spans_chain),
        "records": {"audit": {"count": len(audit.records), "damaged_lines": [p["line"] for p in audit.got.problems],
                              "unfinished_last_line": audit.got.incomplete, "schema": schema,
                              "by_event": dict(Counter(_s(r.get("event")) for r in audit.records))}},
    }
    if foreign:
        out["summary"]["gaps"].append(
            "Some records in this run's directory name another run (" + ", ".join(sorted(foreign)) + "). "
            "They are shown as written and not treated as this run's own.")
    if checkout is not None:
        out["checkout_now"] = checkout
    if with_events:
        out["audit_records"] = audit.records
        if audit.got.problems:
            out["audit_damaged_lines"] = audit.got.problems
    return out


# Returns a status's display label (reader.STATUS_LABEL), or the status itself.
def _role_status_label(status: str) -> str:
    try:
        from harness.ui import reader

        return reader.STATUS_LABEL.get(status, status)
    except Exception:  # noqa: BLE001 - a label
        return status


# Yields every node of a helper tree, depth first.
def _walk(nodes: Iterable[dict]):
    for n in nodes:
        yield n
        yield from _walk(n.get("children") or [])


# -------------------------------------------------------------- conversations

# What the page and the report say is removed, once, so the claim is one
# sentence in one place and matches what ``harness.record.redaction`` does.
REDACTION_CLAIM = (
    "Provider keys, sign-in tokens and links, emailed codes, session ids and authorization headers are removed "
    "from this report: by their recognisable shapes, by the name of the field that holds them, and, for any key "
    "this computer holds, wherever its exact value appears. A secret that has none of these, such as a password "
    "written in prose or inside your project's own files, cannot be found by shape: read the report before you "
    "share it.")


# Lists the pictures attached to a conversation (never the picture itself), each shown to the
# Task Planner as an image; [] when the attachments cannot be listed.
def _attachment_reads(tickets_root: Path, session: Any) -> list[dict]:
    from harness.decide import image_inspection

    out = []
    try:
        pairs = image_inspection.images_of(Path(tickets_root), session)
    except Exception:  # noqa: BLE001 - a conversation whose attachments cannot be listed
        return out
    for att, _turn in pairs:
        att = _dict(att) if isinstance(att, dict) else {k: getattr(att, k, "") for k in ("id", "name", "sha256")}
        out.append({"file": _s(att.get("filename") or att.get("name")), "attachment": _s(att.get("id")),
                    "state": "shown to the Task Planner", "sha256": _s(att.get("sha256"))})
    return out


# Returns a run as a conversation lists it: how it ended from its own records, what it
# ran on, the first problems, any fallback it made, any chain that ran out and, for a Task
# Planner turn, the repository readers it sent (harness.agents.repository_reader.turn_lines;
# empty fields left out). The full account is that run's own report.
def run_brief(run_dir: Path, *, source: str = "") -> dict:
    files = Files(run_dir)
    audit = Audit(files.lines("audit.jsonl"))
    proxy = files.lines("proxy.jsonl")
    st = _status_from_records(audit, files)
    calls = calls_of(audit, proxy, jsonl.Tolerant([], [], []))
    ids = AgentIds(audit, files.json("workflow.json")[0])
    agents = agents_of(audit, calls, jsonl.Tolerant([], [], []), ids)
    transitions, exhausted = transitions_of(audit, files, ids)
    problems = problems_of(audit, calls, agents, exhausted, transitions, files, ids)
    ran = []
    for a in agents:
        for x in a["ran_on"]:
            if x not in ran:
                ran.append(x)
    explain({"what_failed": problems, "agents": agents, "configured_at_start": [], "routes_started_on": [],
             "transitions": transitions, "chain_exhausted": exhausted, "limits": [], "spending": {},
             "delegation": {}}, ids)
    record = None
    with contextlib.suppress(Exception):
        from harness.ui import reader

        record = reader.record_restriction(run_dir)
    ending = _role_status_label(st["status"])
    out: dict[str, Any] = {
        "run_id": Path(run_dir).name, "source": source, "state": st["state"], "status": st["status"],
        "ending": record["label"] if record and record["kind"] != "historical" else ending,
        "record_note": record["sentence"] if record else "",
        "started": _s(audit.head.get("ts")), "ended": st["ended"],
        "ran_on": [{**x, "model_name": ids.model(x.get("model"))} for x in ran[:12]],
        "what_failed": [{**{k: p.get(k) for k in ("label", "title", "agent", "model", "connection", "message", "handled",
                                                  "agent_name", "model_name", "plain", "handled_plain") if p.get(k)}}
                        for p in problems[:5]],
        "fallbacks": [{"agent": t.get("agent"), "agent_name": t.get("agent_name"),
                       "from": _dict(t.get("from")).get("model"),
                       "to": _dict(t.get("to")).get("model") or _dict(t.get("to")).get("label"),
                       "from_plain": t.get("from_plain"), "to_plain": t.get("to_plain"),
                       "cause": t.get("cause"), "cause_plain": t.get("why_plain")}
                      for t in transitions if t["kind"] in ("chain", "billing")][:5],
        "chain_exhausted": [x["agent"] for x in exhausted],
        "chain_exhausted_names": [x["agent_name"] for x in exhausted]}
    if _s(audit.head.get("resumed_from")):
        out["resumed_from"] = _s(audit.head.get("resumed_from"))
    from harness.agents import repository_reader

    out["repository_readers"] = repository_reader.turn_lines(run_dir)
    return {k: v for k, v in out.items() if v not in ("", [], None)} | {"run_id": Path(run_dir).name}


# Builds the troubleshooting summary of a conversation from its stored record (view):
# the Task Planner's model and route as fixed when it opened, how its last turn ended,
# what it spent against the allowance it recorded at opening (none shown when it
# recorded none; today's configuration is not consulted), how its pictures were read
# and which runs it led to.
# Returns: {"conversation_id", "summary"}.
def build_session(view: dict, *, session: Any = None, tickets_root: Path | None = None,
                  runs: Sequence[dict] = ()) -> dict:
    turn = _dict(view.get("turn"))
    gaps: list[str] = []
    planner = _dict(view.get("planner"))
    failed = None
    if _s(turn.get("state")) in ("failed", "interrupted") or turn.get("error"):
        failed = {"state": _s(turn.get("state")), "failure": _s(turn.get("failure")),
                  "failure_plain": KIND_WORDS.get(_s(turn.get("failure")), _spaced(turn.get("failure"))),
                  "provider": _s(turn.get("provider")), "provider_name": connection_of(_s(turn.get("provider"))),
                  "message": _s(turn.get("error")),
                  "detail": _s(turn.get("detail"), 800), "recovery": _s(turn.get("recovery")),
                  "turn": _s(turn.get("id")), "started": _s(turn.get("started")), "ended": _s(turn.get("ended"))}
    images = _attachment_reads(tickets_root, session) if (session is not None and tickets_root) else []
    status = _s(view.get("status"))
    allowance = planner.get("allowance_usd")
    if not planner:
        gaps.append("This conversation recorded no Task Planner model or route when it opened; none is "
                    "shown, and no allowance.")
    running = bool(view.get("in_flight"))
    headline = (f"The agent's last turn {failed['state'] or 'failed'}: {failed['message'] or failed['failure_plain']}"
                if failed else ("The agent is working on a turn." if running else f"Conversation status: {status or 'unknown'}."))
    return {
        "conversation_id": _s(view.get("session_id")),
        "summary": {
            "headline": headline, "status": status, "running": running,
            "created": _s(view.get("created")), "updated": _s(view.get("updated")),
            "mode": _s(view.get("mode")) or None,
            "task_planner": {k: planner.get(k) for k in ("model", "name", "route", "route_name", "route_kind",
                                                          "allowance_usd", "authorized_at") if planner.get(k) not in (None, "")}
                            | ({"connection": connection_of(_s(planner.get("route")))} if planner.get("route") else {}),
            "last_turn_failure": failed,
            "spending": {k: v for k, v in {
                "spent_usd": view.get("spend_usd"), "allowance_usd": allowance,
                # The part of spent_usd held for requests whose usage was not reported.
                "unreported_usd": view.get("spend_unreported_usd") or None,
                "allowance_source": "recorded when the conversation opened" if allowance is not None else "",
                "spend_is": "calculated from token counts at pinned prices, not a provider invoice"}.items()
                if v not in (None, "")},
            "vision": {"pictures": images}, "runs": list(runs), "turns": {
                "count": len(view.get("turns") or []),
                "by": dict(Counter(_s(t.get("who")) for t in view.get("turns") or [] if isinstance(t, dict)))},
            "saved_work": {"ticket": _s(view.get("ticket_path")), "task_saved": bool(view.get("saved_task")),
                           "run_ids": list(view.get("run_ids") or [])},
            "recovery": ({"what_to_do": failed["recovery"] or "Retry this saved message.",
                          "as_of": "when this report was made"} if failed else {}),
            "unresolved_calls": view.get("unresolved_calls"), "gaps": gaps}}


# Returns the conversation's file under tickets_root for ident when it exists as a
# regular file that is not a symlink (readable or not), else None (also for an id
# spec_session refuses).
def session_file(tickets_root: Path, ident: str) -> Path | None:
    from harness.decide import spec_session

    try:
        path = spec_session.path_for(Path(tickets_root), ident)
    except spec_session.SessionError:
        return None
    return path if path.is_file() and not path.is_symlink() else None


# Describes a conversation file this version cannot open (another format, a damaged
# line): the header fields of its first line, its size and SHA-256, and that nothing
# else is shown. A file that disappeared meanwhile is described as not present.
def unreadable_session(ident: str, why: str, path: Path) -> dict:
    header: dict = {}
    try:
        size: int | None = path.stat().st_size
    except OSError:
        size = None
    try:
        with open(path, encoding="utf-8") as fh:
            first = json.loads(fh.readline())
        if isinstance(first, dict):
            header = {k: first.get(k) for k in ("v", "session_id", "status", "created", "updated", "run_ids", "spend_usd")
                      if k in first}
    except (OSError, ValueError):
        header = {}
    return {"conversation_id": ident,
            "binding": {"requested": ident, "record": _s(header.get("session_id")) or "unreadable",
                        "ok": not header.get("session_id") or header.get("session_id") == ident},
            "summary": {"headline": "This conversation's record cannot be opened by this version.",
                        "status": _s(header.get("status")), "running": False,
                        "last_turn_failure": None, "vision": {"pictures": []},
                        "runs": [{"run_id": r} for r in _list(header.get("run_ids"))],
                        "spending": {"spent_usd": header.get("spend_usd")} if header.get("spend_usd") is not None else {},
                        "recovery": {},
                        "gaps": [(f"The conversation file is not readable here: {why}. Only its header "
                                  "fields are shown; the file is untouched.")]},
            "evidence": [{"file": path.name, "present": size is not None, "bytes": size,
                          "sha256": sha256_of(path) if size is not None else ""}],
            "unreadable": why, "header": header}
