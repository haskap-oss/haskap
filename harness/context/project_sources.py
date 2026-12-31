# harness/context/project_sources.py
# Purpose: Turns one host run's records into project context items: short, redacted, source-linked facts with their kind and verification status.
# Used by: harness.context.project_index, harness.context.project_context.
# The unit of project context is an Item: one fact (a person's decision, a confirmed goal or
# "done when", a check Haskap ran, a reviewer's account, what a step made, ...) with where it
# comes from (conversation, run, candidate, artifact) and how far it is verified (STATUSES,
# LABELS). Items are read from Haskap's own records only: no model, no network and no git. A
# run is a LangGraph host run (harness.host) of a conversation with Haskap: it is read from its
# audit log (only the wanted events, by a substring prefilter), how it was started
# (host/run.json), the workflow as run (host/workflow.json), where it stopped
# (host/status.json), its latest checked change (host/candidates/<id>/checks.json) and this
# window's record of its start and of the reasons the person typed with a decision
# (<host runs>/.ui/<run id>/started.json, decisions.jsonl). Which conversation a run belongs to
# is the conversation's own record of the runs its plan started (planner_runs). Never read:
# billing records, request and proxy logs, keys and grants, searches and pages fetched, the
# content of outputs, a step's working copy and page text.
# Every text passes through redact() (secret shapes, known secret values, credential
# assignments, the user part of URLs); an item whose text is empty after it is dropped.
# Status rules (no model decides them): what an agent wrote is its account; a reviewer's
# account (the review by another model family) is never a verified result; what a step made is
# not verified; a result is completed work only when it was approved (by the person, or the
# approval mode they set) or published. Supersession (Item.supersedes) is deterministic: a
# later run's task items (goal, "done when", when to stop, the steps) replace those of the
# conversation's earlier runs.
# A record this version cannot read yields no items and a source state ("unsupported",
# "missing"), never a converted record. Records of the deleted loop engine are not read.
# The records are read, and the items made, in Rust
# (harness/platform/shared/native/src/context/project_sources.rs); what a text is redacted by is here.

from __future__ import annotations

import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from harness.platform import native

_RULES = native.part("project_sources")
# The extractor version: a change of what items are made bumps it, and every source is
# extracted again (harness.context.project_index). 3: words of any script count, so items in
# Chinese, Japanese, Korean or Hindi are kept. 4: host runs are read (the loop engine's records
# no longer are).
EXTRACTOR = 4

KINDS = ("goal", "user_instruction", "user_decision", "user_feedback", "requirement",
         "constraint", "acceptance_criterion", "plan", "model_suggestion", "open_question",
         "research_finding", "research_hypothesis", "measured_result", "test_passed",
         "test_failed", "failed_attempt", "completed_work", "unapproved_candidate",
         "known_issue", "run_summary", "artifact_ref")
STATUSES = ("user_said", "user_confirmed", "proposed", "haskap_verified", "haskap_measured",
            "reviewer_claim", "model_claim", "unverified", "failed", "approved", "published",
            "not_approved")
# How a status is said to a model and to the person (one table for prompt, page and tests).
LABELS = {"user_said": "your words", "user_confirmed": "confirmed by you",
          "proposed": "proposed by Haskap, not accepted",
          "haskap_verified": "checked by Haskap", "haskap_measured": "measured by Haskap",
          "reviewer_claim": "a reviewer's account, not checked",
          "model_claim": "an agent's account, not checked", "unverified": "not verified",
          "failed": "failed", "approved": "approved by you", "published": "published",
          "not_approved": "not approved"}
# How a kind is said.
KIND_LABELS = {"goal": "goal", "user_instruction": "your instruction",
               "user_decision": "your decision", "user_feedback": "your feedback",
               "requirement": "requirement", "constraint": "constraint",
               "acceptance_criterion": "acceptance criterion", "plan": "plan",
               "model_suggestion": "Haskap's or agent's words",
               "open_question": "open question", "research_finding": "research finding",
               "research_hypothesis": "research hypothesis",
               "measured_result": "measured result", "test_passed": "passing test result",
               "test_failed": "failing test result", "failed_attempt": "failed attempt",
               "completed_work": "completed work",
               "unapproved_candidate": "unapproved candidate", "known_issue": "known issue",
               "run_summary": "run outcome", "artifact_ref": "reference"}


# One fact of a project's records with its provenance (see the module description).
# key is stable across rebuilds and restarts ("r:<run id>:<locator>");
# conversation_id is the list entry that owns the source; supersedes names the keys it
# replaces.
@dataclass(frozen=True)
class Item:
    key: str
    conversation_id: str
    source: str
    kind: str
    status: str
    title: str
    text: str
    ts: str
    run_id: str = ""
    candidate_id: str = ""
    message_id: str = ""
    ticket: str = ""
    artifact: str = ""
    repo: str = ""
    conditions: str = ""
    supersedes: tuple[str, ...] = ()

    # Returns: The item as a dict (supersedes as a list).
    def as_dict(self) -> dict:
        d = asdict(self)
        d["supersedes"] = list(self.supersedes)
        return d


# ------------------------------------------------------------------ redaction

# The user part of a URL ("https://user:pw@host").
_URL_USER = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
# A credential written as a plain assignment in prose ("password=hunter2", "token: abcd"),
# which the record redaction leaves when the name is lower case and the value unquoted.
_BARE_SECRET = re.compile(
    r"(?i)\b(password|passwd|passphrase|secret|client[_-]?secret|api[_-]?key|apikey|"
    r"access[_-]?token|auth[_-]?token|refresh[_-]?token|token)(\s*[:=]\s*)"
    r"(?!\[redacted)([^\s\"',;]{4,})")
# The redactor and when it was made: known secret values are read again after _FRESH seconds,
# so a key saved after indexing started is still removed.
_FRESH = 30.0
_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_LOCK = threading.Lock()


# Returns: A record redactor (harness.record.redaction) holding the installation's known
#   secret values; digit groups count as sign-in codes only on lines about signing in, as
#   the run records tool treats records full of numbers.
def _redactor():
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get("r")
        if hit and now - hit[0] < _FRESH:
            return hit[1]
    from harness.record import redaction
    from harness.record.redaction import SIGN_IN_LINE as _SIGN_IN_LINE

    # Sign-in code redaction only on a line about signing in.
    class _Records(redaction.Redactor):
        # Applies the base class's sign-in code redaction only on a sign-in or mail line.
        def _sign_in_codes(self, original: str, text: str) -> str:
            if not (_SIGN_IN_LINE.search(original) or redaction._MAIL_CUE.search(original)):
                return text
            return super()._sign_in_codes(original, text)

    try:
        known = redaction.known_secrets()
    except Exception:  # noqa: BLE001 - a store that cannot be read adds no values
        known = ()
    r = _Records(known)
    with _CACHE_LOCK:
        _CACHE["r"] = (now, r)
    return r


# Drops the cached redactor (tests that add a known secret).
def reset_redactor() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# Returns: text with secrets removed: known secret values and secret shapes (line by line,
#   harness.record.redaction), credential assignments and the user part of every URL.
def redact(text: str) -> str:
    text = str(text or "")
    if not text:
        return ""
    r = _redactor()
    out = "\n".join(r.text(line) for line in text.split("\n"))
    out = _URL_USER.sub(r"\1", out)
    return _BARE_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted credential]", out)


# ------------------------------------------------------------------ helpers

# Returns: The repository label of a working folder: "owner/name" for a Haskap clone
#   (<clones>/<owner>/<name>), else the folder as recorded; "" for none. No git is asked.
def repo_label(path: str) -> str:
    from harness import paths as _paths

    if not path:
        return ""
    try:
        rel = Path(path).resolve().relative_to(_paths.clones_root().resolve())
        if len(rel.parts) >= 2:
            return "/".join(rel.parts[:2])
    except (OSError, ValueError):
        pass
    return str(path)



# ------------------------------------------------------------------ host runs

# Returns: What a host run's records say it is, for discovery: {"start" (its run_start is
#   recorded), "goal", "started", "conversation" (the conversation with Haskap whose plan
#   started it, from started.json), "purpose" (what Haskap started it for in the background,
#   "" for a run the person started), "unsupported" (its run_start records another
#   schema_version)}; {} for a folder that is not a host run.
def run_facts(run_dir: Path) -> dict:
    from harness.record.events import SCHEMA

    return _RULES.run_facts(run_dir, SCHEMA)


# Returns: Where each conversation with Haskap keeps its record
#   (harness.haskap_agents.conversation.store: <config>/haskap-agents).
def planners_folder() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / "haskap-agents"


# Returns: {run id: conversation id} of the runs each conversation with Haskap records as
#   started from its plan (its record's "runs", harness.haskap_agents.planner.record_run).
def planner_runs(folder: Path | None = None) -> dict[str, str]:
    return _RULES.planner_runs(planners_folder() if folder is None else folder)


# Extracts a host run's items (module description): its outcome; the task its plan gave it
#   (goal, what a finished result shows, when to stop, the steps), confirmed by the person who
#   started it; the person's decisions with the reason they typed, their answers to a step's
#   questions and their notes to a running step; the result's approval and publication;
#   Haskap's checks (of each result, of a code change: its tests and the gate), the reviews of
#   a change; what each step made, a step that failed, a step moved to another model, and a
#   step's own closing words.
# Inputs: owner_cid is the conversation the run belongs to (owners_of()); earlier are the ids
#   of that conversation's runs started before it, whose task items this run's replace.
# Returns: (items, state): "ok", "missing" (no audit log, or no run_start) or "unsupported"
#   (another schema version, or not a host run); no items unless "ok".
def extract_run(run_dir: Path, owner_cid: str, earlier: tuple[str, ...] | list[str] = ()
                ) -> tuple[list[Item], str]:
    from harness.host import deliverables
    from harness.record.events import SCHEMA

    run_dir = Path(run_dir)

    # The repository of the folder the run worked on, "" for one of Haskap's own run folders.
    def repo(where: str) -> str:
        return "" if Path(where).is_relative_to(run_dir.parent) else repo_label(where)
    rows, state = _RULES.extract_run(run_dir, owner_cid, list(earlier), SCHEMA,
                                     (redact, repo, deliverables.order))
    return [Item(*row[:-1], tuple(row[-1])) for row in rows], state


# ------------------------------------------------------------------ ownership

# Returns: {run id: owner conversation id}: a host run belongs to the conversation with Haskap
#   whose plan started it (planners: planner_runs(); else the conversation its started.json
#   names). Left out: a run of no conversation (started in the background, or by Haskap's own
#   agents), a run an unsupported version made, and a run whose conversation was deleted
#   permanently (gone): never resurrected.
def owners_of(facts: dict[str, dict], gone: set[str],
              planners: dict[str, str] | None = None) -> dict[str, str]:
    return _RULES.owners_of(facts, gone, planners)
