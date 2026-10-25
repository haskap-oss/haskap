# harness/research/evidence_gate.py
# Purpose: Holds research to search evidence when the task needs it; records the limitation otherwise.
# Used by: harness.agents.sdk_stages, harness.record.resume_identity.

# Holds research to search evidence when the run requires search (search_required), so
# that it never ends as repository-only research. When a research call answers and no
# search by its agent in the run's lineage returned results:
# first, EvidenceCheck (the caller's follow-up check, harness.agents.roles.ask_followup)
# asks once, in the same conversation, for a search before the answer; this also applies
# when a resumed run takes the call up from the run it continues, and the lineage is
# counted (lineage_dirs), so a search several resumes back still counts; the resume
# preview applies the same rule (continues_on_take_up);
# then, after the call, gate raises plan_role.SearchPaused when there is still no search
# with results. The run is not resumed by itself.
# For an optional search whose last attempt failed, the call goes on and gate records a
# "limitation" in research.jsonl. Only whether results exist is read, never what they
# say.

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

FILE = "research.jsonl"
NOTE = ("This task needs current information from the web, and no search of yours in this "
        "task has returned results. Search now with your search tool before you answer, and "
        "answer from what the searches return. Do not answer from the repository alone; if "
        "search does not work, say so.")
CODE = "haskapSearchEvidence"
SAID_FOR = ("the search the task needs: no search of it in this run or the runs it continues "
            "had returned results")


# Returns every research record of the given run directories; None entries and
# unreadable files are skipped.
def _rows(run_dirs: Iterable[Path | None]) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    out: list[dict] = []
    for d in run_dirs:
        if d is None:
            continue
        try:
            out += [r for r in read_jsonl(Path(d) / FILE) if isinstance(r, dict)]
        except (OSError, ValueError):
            continue
    return out


# Returns (the number of search records by agent that returned results, the last failure
# kind of its web searches or ""). Agents are compared on the part before " of " (a
# helper's label names its lead).
def evidence(run_dirs: Iterable[Path | None], agent: str) -> tuple[int, str]:
    found, last = 0, ""
    for r in _rows(run_dirs):
        if str(r.get("agent") or "").split(" of ")[0] != agent.split(" of ")[0]:
            continue
        if r.get("kind") == "search":
            n = r.get("result_count")
            n = n if isinstance(n, int) and not isinstance(n, bool) else len(r.get("results") or [])
            found += 1 if n > 0 else 0
        elif r.get("kind") == "failure" and str(r.get("tool") or "") in ("web_search", "search"):
            last = str(r.get("failure") or "failed")
    return found, last


# Returns the runs whose research records count for a call: run_dir, origin (the run a
# resumed call is taken up from) and every run each of them continues
# (harness.record.lineage.before), each once. An unreadable lineage adds nothing.
def lineage_dirs(run_dir: Path | None, origin: Path | None = None) -> list[Path]:
    from harness.record import lineage as runs

    out: list[Path] = []
    for d in (run_dir, origin):
        if d is None:
            continue
        try:
            more = runs.before(Path(d))
        except Exception:  # noqa: BLE001 - an unreadable lineage: the run alone
            more = []
        for x in (Path(d), *more):
            if x not in out:
                out.append(x)
    return out


# Whether a call of role is held to search evidence: the run requires search
# (selection.required and not selection.off) and the role's tools include web_search.
# Used by sdk_stages and the resume preview.
def held(selection: Any, roles: Any, role: str) -> bool:
    return bool(selection is not None and getattr(selection, "required", False)
                and not getattr(selection, "off", False)
                and "web_search" in ((roles or {}).get(role) or ()))


# Whether agent has a search with results in these runs' records.
def searched(run_dirs: Iterable[Path | None], agent: str) -> bool:
    return evidence(run_dirs, agent)[0] > 0


# Whether a resume that takes up agent's finished call continues it to ask for a search
# (EvidenceCheck): the call is held to evidence and no run of the lineage has a search by
# the agent with results. Shared by the run and its resume preview.
def continues_on_take_up(run_dir: Path, agent: str, *, selection: Any, roles: Any,
                         role: str) -> bool:
    return held(selection, roles, role) and not searched(lineage_dirs(run_dir), agent)


# Returns the run a resumed call is taken up from (the parent of replay_from, its
# conversations folder), or None.
def origin_dir(replay_from: Any) -> Path | None:
    return Path(replay_from).parent if replay_from else None


# The caller's follow-up check of a research answer when search is required. The inner
# check is asked first; otherwise it asks once (sent) for a search while the lineage has
# no search with results. said_for records what its last request was for. Applies on a
# replayed call too (on_replay); reads the run's records, not the answer.
class EvidenceCheck:
    reads_call = True

    # Inputs: inner is the caller's own check (may be None); origin is the run a resumed
    #   call is taken up from.
    def __init__(self, inner, *, run_dir: Path, agent: str, origin: Path | None = None):
        self.inner, self.run_dir, self.agent, self.origin = inner, Path(run_dir), agent, origin
        self.sent = False
        self.on_replay = True
        # What its last request was for, as a resumed run's record says it.
        self.said_for = ""

    # Returns the follow-up to send for answer: the inner check's when it has one, else NOTE
    # once while the lineage has no search with results; None when there is nothing to ask.
    # Side effects: sets sent and said_for; reads the research records.
    def __call__(self, answer: Any, call: Any = None) -> str | None:
        if self.inner is not None:
            from harness.agents.roles import ask_followup

            said = ask_followup(self.inner, answer, call)
            if said:
                self.said_for = getattr(self.inner, "said_for", "")
                return said
        if self.sent or searched(lineage_dirs(self.run_dir, self.origin), self.agent):
            return None
        self.sent = True
        self.said_for = SAID_FOR
        return NOTE


# Returns followup wrapped in an EvidenceCheck, except a check marked on_replay False,
# which is returned unchanged (gate still applies after the call).
def wrap(followup, *, run_dir: Path, agent: str, origin: Path | None):
    if followup is not None and not getattr(followup, "on_replay", True):
        return followup
    return EvidenceCheck(followup, run_dir=run_dir, agent=agent, origin=origin)


# Returns the search-unavailable code for a recorded failure kind
# (search_policy.FAILURE_CODES, NO_CONNECTION for an unknown kind, "" for none).
def code_of(failure: str) -> str:
    from harness.research import search_policy as sp

    return sp.FAILURE_CODES.get(failure, sp.NO_CONNECTION if failure else "")


# Applies the evidence rule after a research call.
# Inputs: required is whether the run requires search; granted whether the call had
#   web_search at all; model, role and stage describe the call for the pause.
# Returns: nothing when the lineage has a search with results, or when search is optional
#   (a failed last attempt is then recorded as a limitation).
# Errors: raises plan_role.SearchPaused (failure code haskapSearchEvidence) for a
#   required search with no result, with the reason and its search_policy code
#   (PROFILE_RESTRICTED when the call had no web_search).
# Side effects: writes a limitation record to research.jsonl.
def gate(*, run_dir: Path, agent: str, origin: Path | None, required: bool, granted: bool,
         model: str, role: str, stage: str | None = None) -> None:
    from harness.research import search_policy as sp

    # A search with results anywhere in the lineage settles it; what failed
    # is this call's (the run and the run it takes the call up from).
    if searched(lineage_dirs(run_dir, origin), agent):
        return
    _, last = evidence((run_dir, origin), agent)
    if not required:
        if last:
            code = code_of(last)
            _limit(run_dir, agent, code, sp.UNAVAILABLE.get(code, ""))
        return
    from harness import providers
    from harness.subscription import classify, plan_role

    code = code_of(last) if last else ""
    why = (sp.UNAVAILABLE[code] if code else
           "The agent answered without a search that returned results.")
    message = ("This task needs current information from the web, and the research has no "
               "search result to rest on. " + why)
    if not granted:
        message = ("This task needs current information from the web, and this agent was "
                   "given no web search in this run. " + sp.UNAVAILABLE[sp.PROFILE_RESTRICTED])
        code = sp.PROFILE_RESTRICTED
    _limit(run_dir, agent, code or "no_result", message)
    failure = classify.Failure(classify.REFUSED, message, code=CODE)
    raise plan_role.SearchPaused(
        failure, provider=providers.split(model)[0] if model else "", model=model, role=role,
        stage=stage, note="this task needs web search: put the search right, then resume",
        search={"connection": "", "reason": message, "code": code or "no_result",
                "alternatives": []})


# Writes the call's limitation (code, message cut to 400 characters) to the run's
# research records; errors are suppressed.
def _limit(run_dir: Path, agent: str, code: str, message: str) -> None:
    import contextlib

    from harness.research.records import ResearchLog

    with contextlib.suppress(Exception):
        ResearchLog(run_dir, agent=agent)._write("limitation", {"code": code,
                                                              "message": message[:400]})
