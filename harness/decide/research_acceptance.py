# harness/decide/research_acceptance.py
# Purpose: Decides whether research's answer on the investigate path is a finished report, sending it back once if not.
# Used by: harness.cli, harness.pipeline.
# An investigation's report is research's answer (harness.specialists.engine writes it from
# the approaches). Without this check an answer with no approaches, or one whose note calls
# itself a placeholder, would end the run report_ready with an empty report. A worker may
# propose that it is done; this check decides, from the answer and the call's record: the
# role held Haskap's file tool on the repository and its runtime (where it records what it
# offered) offered it, else it is a Haskap defect (stall cause tool_defect), never sent back,
# and the run stops as a Haskap fault; the answer has at least one approach, or says with
# evidence that the task's premise does not hold; and it does not describe itself as a
# placeholder, stub or superseded (harness.loop.detectors.self_described_placeholder). An
# answer short of that is sent back once in the same call and thread with exactly what is
# missing; still short, the run stops agent_failed and never ends report_ready. Findings,
# the send-back and the diagnosis are recorded as ledger_finding, repair_requested and
# stall_diagnosed events.

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from harness.loop import detectors
from harness.record import events

# The file viewer a read-only role holds (``harness.agents.roles.build_agent``):
# its SDK name on Haskap's side, and the name a runtime offers it under.
EDITOR_TOOL = "HaskapFileEditorTool"
EDITOR_SUFFIX = "file_editor"

STAGE = "compare"

_WHY_WORDS = {"placeholder wording": "a placeholder",
              "says 'not implemented'": "not implemented",
              "says it is superseded by another call": "superseded by a later call",
              "says the work was not done": "not yet done"}


# Research's answer was not accepted as a report. `outcome` is what the run's run_failed record
# says: agent_failed when the model's answer fell short, error (a Haskap fault) when the role
# had no way to do the work; `cause` is the stall cause; `stage` is "compare".
class ResearchNotFinished(RuntimeError):
    # Stores the detail as the message, and outcome, cause and stage.
    def __init__(self, detail: str, *, outcome: str, cause: str):
        super().__init__(detail)
        self.outcome = outcome
        self.cause = cause
        self.stage = STAGE


# Research found, with evidence, that the task's premise does not hold: an answer, recorded as
# the ticket being invalid (harness.pipeline.run_investigation).
class PremiseNotHeld(Exception):
    # Stores the reason as the message and `reason`.
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# Returns: "" when the call held Haskap's file tool and its runtime (where it recorded what it
#   offered) offered it, or when `call` is None; otherwise a phrase saying what it had instead.
def repo_tool_missing(call: Any) -> str:
    if call is None:
        return ""
    agent = getattr(call, "agent", None)
    if agent is not None:
        held = [str(getattr(t, "name", "")) for t in (getattr(agent, "tools", None) or [])]
        if EDITOR_TOOL not in held:
            return "Haskap gave it " + (", ".join(h for h in held if h) or "no tools")
    rt = getattr(call, "runtime", None)
    offered = rt.get("tools_offered") if isinstance(rt, dict) else None
    if isinstance(offered, list) and not any(str(t).endswith(EDITOR_SUFFIX) for t in offered):
        return "its runtime offered the model only " + (", ".join(map(str, offered)) or "nothing")
    return ""


# Returns: What the answer lacks to be a finished report, in plain words (no answer, a premise
#   refusal without evidence, no approaches, a note that calls the answer a placeholder); []
#   when it is one, including a premise refusal with evidence.
def unmet(answer: Any) -> list[str]:
    if answer is None:
        return ["it gave no answer"]
    if getattr(answer, "ticket_invalid", False) and str(getattr(answer, "invalid_reason", "")).strip():
        return []
    out = []
    if getattr(answer, "ticket_invalid", False):
        out.append("it said the task's premise does not hold but gave no evidence")
    approaches = list(getattr(answer, "approaches", None) or [])
    if not approaches:
        out.append("it returned no approaches")
    # Its note is its own account of the answer. The approaches are not read
    # for this: one may well be about stubs or placeholders in the code, or
    # leave a question "not yet investigated" in its risks.
    whys = detectors.self_described_placeholder(str(getattr(answer, "note", "") or ""))
    if whys:
        said = [_WHY_WORDS.get(w, w) for w in dict.fromkeys(whys)]
        out.append("it calls its own answer " + (", ".join(said[:-1]) + " and " + said[-1]
                                                 if len(said) > 1 else said[0]))
    return out


# Returns: The send-back text naming the requirements not met, appended to the same call.
def correction(missing: Sequence[str]) -> str:
    return ("\n\nHASKAP CHECKED YOUR ANSWER: it is not a finished report. Not met: "
            + "; ".join(missing) + ". This call is the research for this task; no later call "
            "replaces it. Read the files the task concerns with the file viewer (view only), then "
            "give your whole answer again: the approaches (at least one; three if there are three "
            "real ones), each with its trade-offs, its risks and the repository files it relies "
            "on. If the task's premise does not hold, set ticket_invalid with the evidence "
            "instead.\n")


# The check of one research call on the investigate path. Used as the call's `followup` hook
# (harness.agents.roles.ask_followup: reads_call and on_replay are set), then `settle` reads
# the answer the call ended with. State: how many times it sent back (at most once), the
# defect found, and the finding ids recorded.
@dataclass
class ReportCheck:
    ticket_id: str
    audit: Any = None
    agent: str = "research"
    criteria: Sequence[str] = ()
    sent_back: int = 0
    defect: str = ""
    findings: list[str] = field(default_factory=list)

    # Returns: A check that records into `audit` and names the ticket's criteria.
    @classmethod
    def for_ticket(cls, ticket, audit, agent: str = "research") -> ReportCheck:
        from harness.decide.completeness import criteria_of

        return cls(ticket_id=ticket.id, audit=audit, agent=agent,
                   criteria=tuple(c.id for c in criteria_of(ticket)[0]))

    # ``followup`` protocol (harness.agents.roles.ask_followup).
    reads_call = True
    on_replay = True

    # The followup hook.
    # Returns: The correction text to send back once when the answer is short (after recording a
    #   finding and repair_requested), else None. A missing file tool is recorded as a defect and
    #   never sent back.
    def __call__(self, answer: Any, call: Any = None) -> str | None:
        missing_tool = repo_tool_missing(call)
        if missing_tool:
            self._defect(missing_tool)
            return None
        missing = unmet(answer)
        if not missing or self.sent_back:
            return None
        self._finding(answer, missing, iteration=1)
        self.sent_back += 1
        self._record(events.RepairRequested(
            ticket_id=self.ticket_id, iteration=1, attempt=1,
            requirement_ids=list(self.criteria), finding_ids=list(self.findings),
            agent=self.agent))
        return correction(missing)

    # Accepts the answer the call ended with.
    # Errors: ResearchNotFinished with outcome "error" (cause tool_defect) for a missing file tool;
    #   ResearchNotFinished with outcome "agent_failed" (after recording a finding and
    #   stall_diagnosed) for an answer still short; PremiseNotHeld when the answer says, with
    #   evidence, that the premise does not hold.
    def settle(self, answer: Any, call: Any = None) -> None:
        missing_tool = self.defect or repo_tool_missing(call)
        if missing_tool:
            self._defect(missing_tool)
            raise ResearchNotFinished(
                "Haskap defect: Research was to read the repository but had no tool to read it "
                f"with ({missing_tool}). It was not sent back, because the fault was Haskap's and "
                "not the model's. No report was written.", outcome="error", cause="tool_defect")
        missing = unmet(answer)
        if missing:
            self._finding(answer, missing, iteration=1 + self.sent_back)
            note = str(getattr(answer, "note", "") or "").strip()
            self._record(events.StallDiagnosed(
                ticket_id=self.ticket_id, iteration=1 + self.sent_back, cause="model_output",
                signals=[f"after the send-back, still: {m}" if self.sent_back else m
                         for m in missing],
                action="stopped without a report: the run ends as an agent that could not finish"))
            said = (f" Its own note: \"{note[:160]}\"." if note else "")
            raise ResearchNotFinished(
                "Research gave no usable report"
                + (", even after Haskap sent it back once with what was missing" if self.sent_back
                   else "") + ": " + "; ".join(missing) + "." + said + " No report was written.",
                outcome="agent_failed", cause="model_output")
        if getattr(answer, "ticket_invalid", False):
            raise PremiseNotHeld(str(answer.invalid_reason).strip())

    # ------------------------------------------------------------ records

    # Records a blocking ledger_finding (detector placeholder or premature_completion) with a new id.
    def _finding(self, answer: Any, missing: Sequence[str], *, iteration: int) -> None:
        placeholder = any("calls its own answer" in m for m in missing)
        fid = f"R{len(self.findings) + 1}"
        self.findings.append(fid)
        self._record(events.LedgerFinding(
            ticket_id=self.ticket_id, finding_id=fid,
            detector="placeholder" if placeholder else "premature_completion",
            requirement_ids=list(self.criteria),
            detail="Research's answer is not a finished report: " + "; ".join(missing),
            refs=[f"stage:{STAGE}"], blocking=True, agent=self.agent, iteration=iteration))

    # Records the tool defect once (stall_diagnosed, cause tool_defect).
    def _defect(self, what: str) -> None:
        if self.defect:
            return
        self.defect = what
        self._record(events.StallDiagnosed(
            ticket_id=self.ticket_id, iteration=1, cause="tool_defect",
            signals=[f"Haskap defect: Research had no tool to read the repository ({what})"],
            action="not sent back: a Haskap defect is not the model's to repair; "
                   "the run stops without a report"))

    # Appends an event to the audit log when there is one.
    def _record(self, ev) -> None:
        if self.audit is not None:
            self.audit.record(ev)
