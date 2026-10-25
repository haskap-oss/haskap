# harness/context/records_tool.py
# Purpose: The run_records tool: an agent reads its own run's records by reference.
# Used by: harness.agents.roles, harness.loop.calls.

# run_records: an agent reads its own run's records by reference when it needs them,
# instead of being given every log. Commands: list (readable records under a prefix,
# with sizes), read (one record by rec:<path>[#<selector>], at most MAX_READ characters
# from offset) and find (where a text occurs, at most MAX_FIND places, each a line
# reference with the text around it).
# Scope (enforced by parse_ref and resolve): the run's own directory and the runs it
# continues (sandbox.lineage); another run, absolute or home paths, ".." and anything
# that resolves outside the run directory are refused. Inside a run only the
# allow-list in readable() is served: state/, loop/ (loop/protected only by digest,
# never listed), research.jsonl, audit.jsonl (parsed, only declared event fields),
# delegations/*.json, specialists/<x>/results.json and report.md, completeness/, and
# conversations/<key>/plan.json (role, model, provider, status and answer only). Any
# path part containing "billing" and the names in REFUSED_NAMES are refused. A symbolic
# link is judged by where it really leads.
# Each scope is registered with its caller's role (Scope). A writer's (anyone but a
# reviewer, the Evaluator and their helpers) never reads the independent agents' records:
# their research.jsonl rows, answers (plan.json), review verdicts and helpers' delegation
# records and events. A reviewer's reads its own and its helpers' but not the other
# review's or the Evaluator's; the Evaluator's reads all. read and find show a withheld
# record as a placeholder line (HIDDEN), so line numbers stay those of the file. Nothing
# else is filtered: the Evaluator's scores and evidence in state/, loop/ and completeness/
# stay readable to a loop's producer (the loop's feedback). A confirming evaluation
# (harness.loop.calls._fresh_evaluation) is given no run_records at all.
# What read and find return passes through the record redaction
# (harness.record.redaction), with digit groups treated as sign-in codes only on
# sign-in lines; list returns only paths and sizes. The tool changes nothing. It runs in the run's own process: an SDK tool on the API route, and
# the same tool served to plan runtimes with the agent's other tools.
# References: rec:<path> is in the current run, rec:<run_id>/<path> in a run of its
# lineage; a selector is L<n>, L<n>-L<m> (lines from 1) or a JSON pointer (/a/0/b).

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

# What makes a line about a sign-in code.
from harness.record.redaction import SIGN_IN_LINE as _SIGN_IN_LINE

TOOL_NAME = "run_records"
RECORDS_TOOL = "HaskapRunRecordsTool"
MAX_READ = 20_000
MAX_FIND = 50
MAX_LIST = 500
MAX_FILE_BYTES = 32 * 1024 * 1024
PREFIX = "rec:"

# Refused by name, with the reason the agent is told.
REFUSED_NAMES = {
    "proxy.jsonl": "the request log is not readable",
    "requests.jsonl": "the request log is not readable",
    "authorisations.jsonl": "authorisations are not readable",
    "continuation.json": "the continuation record is not readable",
    "heartbeat.json": "the heartbeat is not readable",
}


# The line an independent agent's record reads as for a scope that may not see it
# (Scope.sees).
HIDDEN = "(a reviewer's or the Evaluator's own record: not shown to this agent)"
# The reviewers whose review is blind: each reads only its own and its helpers' records of
# the independent agents (catalogue: never what the other review said).
BLIND_ROLES = frozenset({"security_reviewer", "architecture_reviewer"})


# Raised when a reference or request is outside what this run's agents may read, or
# names nothing there; run() turns it into an error result.
class Refused(Exception):
    pass


# Says whether a path relative to a run directory is on the allow-list (see the module
# description); "", ".", "..", any "billing" part and REFUSED_NAMES are never readable.
def readable(rel: PurePosixPath) -> bool:
    parts = rel.parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return False
    if any("billing" in p.lower() for p in parts) or parts[-1] in REFUSED_NAMES:
        return False
    head = parts[0]
    if head == "state":
        return len(parts) >= 2
    if head == "loop":
        if len(parts) >= 2 and parts[1] == "protected":
            # Pristine copies of protected inputs: read by their digest only.
            return len(parts) == 3
        return len(parts) >= 2
    if head in ("research.jsonl", "audit.jsonl"):
        return len(parts) == 1
    if head == "delegations":
        return len(parts) == 2 and parts[1].endswith(".json")
    if head == "specialists":
        return len(parts) == 3 and parts[2] in ("results.json", "report.md")
    if head == "completeness":
        return len(parts) >= 2
    if head == "conversations":
        return len(parts) == 3 and parts[2] == "plan.json"
    return False


# What one agent's run_records may read: its run directory and the directories of the
# runs it continues, under one runs root. role is the calling agent's engine role; an
# independent scope (a reviewer's or the Evaluator's) may read independent agents' records:
# the Evaluator's (and a scope registered independent without a role) all of them, a
# reviewer's only its own and its helpers' (BLIND_ROLES: never what the other review
# said). Any other scope reads none of them (they read as HIDDEN).
@dataclass
class Scope:
    run_dir: Path
    runs_root: Path
    # The runs it continues, where each is (the runs folder or the archive).
    lineage: list[Path] = field(default_factory=list)
    independent: bool = False
    role: str = ""

    # Returns the scope of run_dir: its runs root (default: its parent), its lineage
    # (sandbox.lineage), and independent and role as given.
    @classmethod
    def of(cls, run_dir: Path, runs_root: Path | None = None, *,
           independent: bool = False, role: str = "") -> Scope:
        from harness.runtime.sandbox import lineage

        run_dir = Path(run_dir)
        root = Path(runs_root) if runs_root is not None else run_dir.parent
        return cls(run_dir=run_dir, runs_root=root, lineage=lineage(root, run_dir.name),
                   independent=independent, role=role)

    # Whether the scope reads every record unfiltered: independent and not a blind reviewer.
    @property
    def full(self) -> bool:
        return self.independent and self.role not in BLIND_ROLES

    # Whether the scope may read a record whose owner is owner (records_tool owners: ""
    # anyone's, an independent role, or UNKNOWN).
    def sees(self, owner: str) -> bool:
        return not owner or self.full or (self.independent and owner == self.role)

    # Returns the current run's id (its directory name).
    @property
    def run_id(self) -> str:
        return self.run_dir.name

    # Returns the readable run ids: the current run first, then its lineage.
    def runs(self) -> list[str]:
        return [self.run_id, *[d.name for d in self.lineage if d.name != self.run_id]]

    # Returns the directory of run_id: the run's own, a lineage entry's, else under the
    # runs root. Callers check run_id against runs() first.
    def dir_of(self, run_id: str) -> Path:
        if run_id == self.run_id:
            return self.run_dir
        return next((d for d in self.lineage if d.name == run_id), self.runs_root / run_id)


# Parses a reference ("rec:" optional).
# Returns: (run_id, path in that run, selector); a leading "run-..." part names a run of
#   the lineage.
# Errors: Refused for an empty, absolute, home or backslash path, a "." or ".." part,
#   or a run outside the lineage.
def parse_ref(ref: str, scope: Scope) -> tuple[str, PurePosixPath, str]:
    raw = (ref or "").strip()
    raw = raw.removeprefix(PREFIX)
    raw, _, selector = raw.partition("#")
    if not raw or raw.startswith(("/", "~")) or "\\" in raw:
        raise Refused(f"{ref!r}: give a reference like rec:state/index.jsonl, inside this run")
    rel = PurePosixPath(raw)
    if any(p in ("..", ".") for p in rel.parts):
        raise Refused(f"{ref!r}: '..' and '.' are not part of a reference")
    run_id = scope.run_id
    if rel.parts[0].startswith("run-") and len(rel.parts) > 1:
        if rel.parts[0] not in scope.runs():
            raise Refused(f"{ref!r}: {rel.parts[0]} is another run; only this run and the runs "
                          "it continues are readable")
        run_id, rel = rel.parts[0], PurePosixPath(*rel.parts[1:])
    return run_id, rel, selector


# Resolves a reference to its file and judges it twice: the name as given against
# REFUSED_NAMES and readable(), then the real path (symlinks resolved) must lie inside
# the run directory and be readable too.
# Returns: (run_id, path as given, real path, selector). Errors: Refused (through
#   parse_ref, or for any failed check).
def resolve(ref: str, scope: Scope) -> tuple[str, PurePosixPath, Path, str]:
    run_id, rel, selector = parse_ref(ref, scope)
    name = rel.parts[-1]
    if name in REFUSED_NAMES:
        raise Refused(f"{ref!r}: {REFUSED_NAMES[name]}")
    if not readable(rel):
        raise Refused(f"{ref!r}: not one of the run's readable records (state/, loop/, "
                      "research.jsonl, delegations/, specialists/, completeness/, audit.jsonl, "
                      "conversations/<key>/plan.json)")
    base = scope.dir_of(run_id)
    real_base = Path(os.path.realpath(base))
    real = Path(os.path.realpath(base / rel))
    try:
        real_rel = PurePosixPath(real.relative_to(real_base).as_posix())
    except ValueError:
        raise Refused(f"{ref!r}: it leads outside the run's records") from None
    if not readable(real_rel) or real_rel.parts[-1] in REFUSED_NAMES:
        raise Refused(f"{ref!r}: it leads to {real_rel}, which is not readable")
    return run_id, rel, real, selector


# Returns path (a real path resolve accepted) relative to run_id's real directory, or None
# when it is not inside it.
def _real_rel(scope: Scope, run_id: str, path: Path) -> PurePosixPath | None:
    try:
        return PurePosixPath(Path(path).relative_to(
            Path(os.path.realpath(scope.dir_of(run_id)))).as_posix())
    except ValueError:
        return None


# Returns the rec: reference of a path in run_id, with an optional selector.
def _ref(run_id: str, rel: PurePosixPath | str, scope: Scope, selector: str = "") -> str:
    path = str(rel) if run_id == scope.run_id else f"{run_id}/{rel}"
    return PREFIX + path + (f"#{selector}" if selector else "")


# Returns a record as the agent sees it, one entry per line: audit.jsonl lines as
# declared events (_audit_line), a plan.json as its role, model, provider, status and
# answer only, any other file as its text lines. A record of an independent agent (a
# reviewer, the Evaluator or one of their helpers) whose owner the scope does not see
# (Scope.sees) reads as HIDDEN: research.jsonl rows marked independent (by the name given
# or the real one), review answers and their helpers' delegation events in audit.jsonl,
# their helpers' delegation records and their calls' plan.json.
# Inputs: path is the record's real path; rel its path as given; real, when given, its real
#   path relative to its run directory, which decides how it is shown (a link reads as what
#   it leads to). scope None sees everything.
# Errors: Refused for a file over MAX_FILE_BYTES; OSError from reading.
def _lines(path: Path, rel: PurePosixPath, scope: Scope | None = None,
           real: PurePosixPath | None = None) -> list[str]:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise Refused(f"{rel} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB; use find")
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = real if real is not None else rel
    full = scope is None or scope.full
    # The run directory the record is in (rel is relative to it).
    base = path.parents[len(rel.parts) - 1] if len(rel.parts) <= len(path.parents) else path
    if rel.parts == ("audit.jsonl",):
        if full:
            return [_audit_line(line) for line in text.splitlines()]
        owners = _node_owners(base, text)
        return [HIDDEN if not scope.sees(_event_owner(line, owners)) else _audit_line(line)
                for line in text.splitlines()]
    # By the name it really has too: a link to research.jsonl is filtered as it is.
    if not full and "research.jsonl" in (rel.parts[-1], path.name):
        return [_research_line(line, scope) for line in text.splitlines()]
    if rel.parts[0] == "delegations" and not full:
        return _delegation_lines(base, rel, text, scope)
    if rel.parts[0] == "conversations":
        try:
            rec = json.loads(text)
        except ValueError:
            return ["(unreadable)"] if full else [HIDDEN]
        if not full and not scope.sees(_call_owner(rec)):
            return [HIDDEN]
        keep = {k: rec.get(k) for k in ("role", "model", "provider", "status", "answer")}
        return json.dumps(keep, indent=1, ensure_ascii=False).splitlines()
    return text.splitlines()


# Owners of records (Scope.sees): "" for anyone's, an independent role (INDEPENDENT_ROLES)
# for a record of that agent or its helpers, UNKNOWN for an independent agent's record
# whose role cannot be told.
UNKNOWN = "?"


# Returns the independent role a label names: a call's label begins with its role
# ("security_reviewer of <candidate>"), and a helper's with its lead's ("<lead's
# label>.<node id>"); "" when it names none.
def _label_owner(label) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    head = re.split(r"[ .]", str(label or ""), maxsplit=1)[0]
    return head if head in INDEPENDENT_ROLES else ""


# Returns the owner of a delegation record (tree.json's node, a delegations/<id>.json, a
# DelegationRequested event): the independent role its lead runs as (billing_role), its
# parent's role, the owner of the helper that asked for it (owners: node id -> owner), the
# role its parent's label names; UNKNOWN for a helper serving a reviewer otherwise; "" for
# any other.
def _node_owner(rec: dict, owners: Mapping[str, str] | None = None) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    for key in ("billing_role", "parent_role"):
        if rec.get(key) in INDEPENDENT_ROLES:
            return str(rec[key])
    parent_node = str(rec.get("parent_node") or "")
    if parent_node and (owners or {}).get(parent_node):
        return owners[parent_node]
    return _label_owner(rec.get("parent")) or (UNKNOWN if rec.get("serves") == "reviewer"
                                                else "")


# Returns node id -> owner (_node_owner) for the helpers named in run_dir's
# delegations/tree.json and in the DelegationRequested lines of audit_text, nested ones
# included; helpers that are anyone's are left out.
def _node_owners(run_dir: Path, audit_text: str = "") -> dict[str, str]:
    recs: list[dict] = []
    try:
        tree = json.loads((Path(run_dir) / "delegations" / "tree.json").read_text(
            encoding="utf-8"))
        recs += [n for n in tree.get("nodes") or () if isinstance(n, dict)]
    except (OSError, ValueError, AttributeError):
        pass
    for line in audit_text.splitlines():
        if '"delegation_requested"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            recs.append({**rec, "id": rec.get("node_id") or rec.get("id")})
    owners: dict[str, str] = {}
    while True:
        more = {str(r["id"]): o for r in recs if r.get("id") and str(r["id"]) not in owners
                and (o := _node_owner(r, owners))}
        if not more:
            return owners
        owners.update(more)


# Review answers (a reviewer's verdict and its rejected answers): the reviewer's own.
_REVIEW_EVENTS = frozenset({"verdict", "review_invalid"})


# Returns the owner of an audit line: a review answer's (_REVIEW_EVENTS) reviewer role
# (UNKNOWN when it names none), a delegation event's helper's (by node_id in owners, else
# _node_owner), "" for any other line and for one that does not parse (_audit_line shows it
# as not a declared event).
def _event_owner(line: str, owners: Mapping[str, str]) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    try:
        rec = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(rec, dict):
        return ""
    name = str(rec.get("event") or "")
    if name in _REVIEW_EVENTS:
        return str(rec["role"]) if rec.get("role") in INDEPENDENT_ROLES else UNKNOWN
    if name.startswith("delegation_"):
        return owners.get(str(rec.get("node_id") or "")) or _node_owner(rec, owners)
    return ""


# Returns a delegation record's lines for a scope that does not see everything: tree.json
# with each helper whose owner it does not see replaced by {"id", "hidden"}; such a
# helper's own record, and any record that does not parse, as HIDDEN.
def _delegation_lines(run_dir: Path, rel: PurePosixPath, text: str, scope: Scope) -> list[str]:
    try:
        rec = json.loads(text)
    except ValueError:
        return [HIDDEN]
    if not isinstance(rec, dict):
        return [HIDDEN]
    owners = _node_owners(run_dir)

    # Whether the scope may see helper record n.
    def shown(n) -> bool:
        return isinstance(n, dict) and scope.sees(
            owners.get(str(n.get("id"))) or _node_owner(n, owners))

    if rel.parts[-1] == "tree.json":
        nodes = [n if shown(n) else {"id": n.get("id") if isinstance(n, dict) else None,
                                     "hidden": HIDDEN} for n in rec.get("nodes") or ()]
        rec = {**rec, "nodes": nodes} if "nodes" in rec else rec
        return json.dumps(rec, sort_keys=True, ensure_ascii=False, default=str).splitlines()
    return text.splitlines() if shown(rec) else [HIDDEN]


# Returns the owner of a call's plan.json: its role when independent (INDEPENDENT_ROLES),
# else the independent role it serves as harness.subscription.plan_role records it
# (independent_role); UNKNOWN for an independent call without one and for a helper's call
# not recorded as independent False (an older record); "" otherwise.
def _call_owner(rec) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    if not isinstance(rec, dict):
        return UNKNOWN
    role = str(rec.get("role") or "")
    if role in INDEPENDENT_ROLES:
        return role
    if rec.get("independent_role") in INDEPENDENT_ROLES:
        return str(rec["independent_role"])
    if rec.get("independent") is True or (role == "helper"
                                          and rec.get("independent") is not False):
        return UNKNOWN
    return ""


# Returns a research.jsonl line as scope sees it: HIDDEN for a row marked independent whose
# owner (its role, else the role its agent label names, else UNKNOWN) the scope does not
# see, and for a line that is not a JSON object (it cannot be shown to be anyone's); the
# line unchanged otherwise.
def _research_line(line: str, scope: Scope) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    if not line.strip():
        return line
    try:
        rec = json.loads(line)
    except ValueError:
        return HIDDEN
    if not isinstance(rec, dict):
        return HIDDEN
    if not rec.get("independent"):
        return line
    owner = (str(rec["role"]) if rec.get("role") in INDEPENDENT_ROLES
             else _label_owner(rec.get("agent")) or UNKNOWN)
    return line if scope.sees(owner) else HIDDEN


# Returns an audit line re-serialized from its declared event model (only declared
# fields), or "(not a declared event)" for a line that does not parse as one.
def _audit_line(line: str) -> str:
    from harness.record import events

    try:
        ev = events.parse(json.loads(line))
    except Exception:  # noqa: BLE001 - an undeclared or damaged line is not shown
        return "(not a declared event)"
    return json.dumps({"event": getattr(ev, "EVENT", type(ev).__name__),
                       **ev.model_dump(mode="json")}, ensure_ascii=False)


# Applies a selector to a record's lines.
# Returns: (selected lines, number of the first line); a JSON pointer returns the value
#   pretty-printed, numbered from 1.
# Errors: Refused for a malformed selector, missing lines, a non-JSON record or a
#   pointer to nothing.
def _select(lines: list[str], selector: str, ref: str) -> tuple[list[str], int]:
    if not selector:
        return lines, 1
    if selector.startswith("L"):
        a, _, b = selector[1:].partition("-")
        try:
            start = int(a)
            end = int(b.removeprefix("L")) if b else start
        except ValueError:
            raise Refused(f"{ref!r}: a line selector is L<n> or L<n>-L<m>") from None
        if start < 1 or end < start:
            raise Refused(f"{ref!r}: no such lines")
        return lines[start - 1:end], start
    if selector.startswith("/"):
        try:
            value = json.loads("\n".join(lines))
        except ValueError:
            raise Refused(f"{ref!r}: a JSON pointer needs a JSON record") from None
        for token in selector.split("/")[1:]:
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list) and token.isdigit() and int(token) < len(value):
                value = value[int(token)]
            elif isinstance(value, dict) and token in value:
                value = value[token]
            else:
                raise Refused(f"{ref!r}: nothing at {selector}")
        return json.dumps(value, indent=1, ensure_ascii=False).splitlines(), 1
    raise Refused(f"{ref!r}: a selector is L<n>, L<n>-L<m> or a JSON pointer")


# Returns a redaction.Redactor for run records (_Records).
def _redactor():
    from harness.record import redaction

    # Run records hold criteria, measurements and code full of numbers, so a standalone
    # digit group is treated as a sign-in code only on a line that is about signing in.
    # Every other redaction (secret shapes, named credentials, sign-in phrasing) applies as
    # everywhere.
    class _Records(redaction.Redactor):
        # Applies the base class's sign-in code redaction only when the original line matches
        # _SIGN_IN_LINE or the mail cue; otherwise returns text unchanged.
        def _sign_in_codes(self, original: str, text: str) -> str:
            if not (_SIGN_IN_LINE.search(original) or redaction._MAIL_CUE.search(original)):
                return text
            return super()._sign_in_codes(original, text)

    return _Records()


# Returns text redacted line by line with _redactor().
def _redact(text: str) -> str:
    # Line by line: a sign-in word on one line says nothing about another's numbers.
    r = _redactor()
    return "\n".join(r.text(line) for line in text.split("\n"))


# The read command: the record ref names, lines numbered for JSONL files and line
# selectors, redacted, then at most limit (capped at MAX_READ) characters from offset,
# under a header with the total size and how to read on.
# Returns: the header and excerpt. Errors: Refused for a reference outside the scope
#   or a missing record (also through _lines and _select); OSError from reading.
def read(scope: Scope, ref: str, *, offset: int = 0, limit: int = MAX_READ) -> str:
    run_id, rel, path, selector = resolve(ref, scope)
    if not path.is_file():
        raise Refused(f"{ref!r}: no such record")
    lines, first = _select(_lines(path, rel, scope, _real_rel(scope, run_id, path)),
                           selector, ref)
    numbered = rel.suffix == ".jsonl" or rel.parts[0] == "audit.jsonl" or selector.startswith("L")
    body = "\n".join(f"{first + i}: {x}" if numbered else x for i, x in enumerate(lines))
    body = _redact(body)
    limit = max(1, min(int(limit or MAX_READ), MAX_READ))
    offset = max(0, int(offset or 0))
    part = body[offset:offset + limit]
    more = len(body) - (offset + len(part))
    head = f"{_ref(run_id, rel, scope, selector)} ({len(body)} characters"
    head += f", showing {offset}-{offset + len(part)}" if more > 0 or offset else ""
    head += f"; {more} more: read again with offset={offset + len(part)})" if more > 0 else ")"
    return head + "\n" + part


# Returns (run_id, path, real path) for every file under prefix in the scope's runs
# that resolve() accepts, in sorted order; loop/protected is never listed. Directory
# symlinks are not followed.
def _walk(scope: Scope, prefix: str) -> list[tuple[str, PurePosixPath, Path]]:
    out: list[tuple[str, PurePosixPath, Path]] = []
    want = (prefix or "").strip().removeprefix(PREFIX).strip("/")
    for run_id in scope.runs():
        base = scope.dir_of(run_id)
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            for name in sorted(filenames):
                rel = PurePosixPath(Path(dirpath, name).relative_to(base).as_posix())
                shown = str(rel) if run_id == scope.run_id else f"{run_id}/{rel}"
                if want and not shown.startswith(want):
                    continue
                if rel.parts[:2] == ("loop", "protected"):
                    continue          # read by digest only, never listed
                try:
                    _, _, real, _ = resolve(PREFIX + shown, scope)
                except Refused:
                    continue
                out.append((run_id, rel, real))
    return out


# The list command. Returns up to MAX_LIST readable records under prefix with their
# sizes, a count of the rest, or a "No readable records" line.
def list_records(scope: Scope, prefix: str = "") -> str:
    found = _walk(scope, prefix)
    rows = [f"{_ref(r, rel, scope)}  {p.stat().st_size} bytes" for r, rel, p in found[:MAX_LIST]]
    if len(found) > MAX_LIST:
        rows.append(f"... {len(found) - MAX_LIST} more: give a longer prefix")
    return "\n".join(rows) if rows else f"No readable records under {prefix or 'this run'}."


# The find command: up to limit (capped at MAX_FIND) case-insensitive matches of text
# in the readable records, each as a line reference with a redacted excerpt. Records
# that cannot be read are skipped.
# Returns: the matches, or a line saying there are none. Errors: Refused for an empty text.
def find(scope: Scope, text: str, prefix: str = "", *, limit: int = MAX_FIND) -> str:
    needle = (text or "").strip().lower()
    if not needle:
        raise Refused("find needs a text to look for")
    limit = max(1, min(int(limit or MAX_FIND), MAX_FIND))
    hits: list[str] = []
    for run_id, rel, path in _walk(scope, prefix):
        try:
            lines = _lines(path, rel, scope, _real_rel(scope, run_id, path))
        except (Refused, OSError):
            continue
        for i, line in enumerate(lines, 1):
            if needle in line.lower():
                at = line.lower().index(needle)
                excerpt = line[max(0, at - 80):at + len(needle) + 120]
                hits.append(f"{_ref(run_id, rel, scope, f'L{i}')}: {_redact(excerpt)}")
                if len(hits) >= limit:
                    return "\n".join(hits) + f"\n(first {limit}; give a prefix to narrow it)"
    return "\n".join(hits) if hits else f"{text!r} does not occur in the readable records."


# Runs one command. Returns: (text, is_error); Refused and OSError become error text,
# and an unknown command is an error.
def run(scope: Scope, command: str, *, ref: str = "", prefix: str = "", text: str = "",
        offset: int = 0, limit: int = 0) -> tuple[str, bool]:
    try:
        if command == "list":
            return list_records(scope, prefix), False
        if command == "read":
            return read(scope, ref, offset=offset, limit=limit or MAX_READ), False
        if command == "find":
            return find(scope, text, prefix, limit=limit or MAX_FIND), False
        return f"Unknown command {command!r}: list, read or find.", True
    except Refused as exc:
        return f"Refused: {exc}", True
    except OSError as exc:
        return f"Could not read it: {exc.strerror or exc}", True


# ------------------------------------------------------------------ handles

_SCOPES: dict[str, Scope] = {}
_LOCK = threading.Lock()


# Registers a scope for run_dir and returns its "rec-..." handle, which the tool spec
# carries (build_agent(records=...)). role is the calling agent's engine role (its helpers
# share the handle); independent defaults to whether it is a reviewer's or the
# Evaluator's (INDEPENDENT_ROLES). See Scope for what each reads.
def register(run_dir: Path, runs_root: Path | None = None, *, role: str = "",
             independent: bool | None = None) -> str:
    from harness.catalog.enforcement import INDEPENDENT_ROLES

    handle = "rec-" + uuid.uuid4().hex[:12]
    if independent is None:
        independent = role in INDEPENDENT_ROLES
    with _LOCK:
        _SCOPES[handle] = Scope.of(run_dir, runs_root, independent=independent, role=role)
    return handle


# Returns the scope registered under handle. Errors: KeyError for an unknown handle.
def scope_of(handle: str) -> Scope:
    with _LOCK:
        found = _SCOPES.get(handle)
    if found is None:
        raise KeyError(f"no records scope {handle!r}")
    return found


# ------------------------------------------------------------------ the SDK tool

_DESCRIPTION = f"""Read this run's own records by reference: its versioned state, the loop's
records and measurements, sources, delegation and specialist results, completeness,
audit events and each call's answer, and those of the runs it continues.

* `list`: the readable records under `prefix` (for example `state/` or `loop/measurements/`).
* `read`: one record by `ref`, like `rec:state/v000003.json` or `rec:audit.jsonl#L40-L60`
  (`#L<n>`, `#L<n>-L<m>` or a JSON pointer such as `#/ledger/items/0`), at most
  {MAX_READ} characters from `offset`.
* `find`: where `text` occurs, at most {MAX_FIND} places, each as a reference.

Only this run and the runs it continues are readable; nothing is changed."""


from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field


# Module-level classes: the SDK refuses to read back events of a class
# defined inside a function ("local classes"), for every conversation.
# The run_records tool's arguments (schema read by the model through Field descriptions).
class HaskapRunRecordsAction(Action):
    command: Literal["list", "read", "find"] = Field(
        description="`list` records, `read` one by reference, or `find` a text.")
    ref: str = Field(default="", description="For `read`: the reference, e.g. "
                                             "rec:state/v000002.json#/goal.")
    prefix: str = Field(default="", description="For `list` and `find`: only records "
                                                "under this path.")
    text: str = Field(default="", description="For `find`: the text to look for.")
    offset: int = Field(default=0, description="For `read`: the first character to show.")
    limit: int = Field(default=0, description=f"For `read`: at most {MAX_READ} characters; "
                                              f"for `find`: at most {MAX_FIND} places.")


# What run_records returns: text, with is_error for refusals.
class HaskapRunRecordsObservation(Observation):
    pass


# Runs run_records calls in the scope registered under one handle.
class RecordsExecutor(ToolExecutor[HaskapRunRecordsAction, HaskapRunRecordsObservation]):
    # Keeps the handle (resolved on each call).
    def __init__(self, handle: str) -> None:
        self.handle = handle

    # Runs one command in the handle's scope. Returns: the observation; an unknown handle
    # or a refusal is an error observation.
    def __call__(self, action: HaskapRunRecordsAction,
                 conversation=None) -> HaskapRunRecordsObservation:
        try:
            scope = scope_of(self.handle)
        except KeyError as exc:
            return HaskapRunRecordsObservation.from_text(text=str(exc), is_error=True)
        text, error = run(scope, action.command, ref=action.ref, prefix=action.prefix,
                          text=action.text, offset=action.offset, limit=action.limit)
        return HaskapRunRecordsObservation.from_text(text=text, is_error=error)


# The read-only run_records tool definition, registered under RECORDS_TOOL.
class HaskapRunRecordsTool(ToolDefinition[HaskapRunRecordsAction, HaskapRunRecordsObservation]):
    name = TOOL_NAME

    # Returns the run_records tool bound to the records handle (register()).
    @classmethod
    def create(cls, conv_state, handle: str = "", **_params) -> Sequence[ToolDefinition]:  # type: ignore[override]
        return [cls(description=_DESCRIPTION, action_type=HaskapRunRecordsAction,
                    observation_type=HaskapRunRecordsObservation,
                    annotations=ToolAnnotations(title=TOOL_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=RecordsExecutor(handle))]


register_tool(RECORDS_TOOL, HaskapRunRecordsTool)
