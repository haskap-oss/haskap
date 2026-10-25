# harness/loop/handoff.py
# Purpose: Typed hand-offs between the workflows of a composed plan: contracts, refusals and payloads.
# Used by: harness.loop.engine, harness.workflow.blueprints, harness.workflow.estimate,
#   harness.ui.composition, scripts.catalogue.
#
# What one phase of a composed plan gives the next, checked when the plan is
# compiled and carried by the engine at run time. A phase's outputs are typed
# (TYPES): a candidate is a commit with its identity, lineage, files and run
# environment; a plan or a sourced report is a document with the sources or
# verified citations it rests on; acceptance tests are the tests written first;
# measurements, comparisons, scores and milestones are evidence. A later workflow
# takes an artifact from an earlier one only through a contract listed here
# (CONTRACTS): which producers may hand it, the consumer state it lands in, and
# what it becomes there. A pair of workflows with no contract between them is
# refused before Start, with the reason in plain words (refusal).
# At run time (harness.loop.engine) the downstream loop starts from the actual
# upstream artifact (payload): for a candidate, its commit is the loop's base and
# the candidate is adopted as its first version, with its lineage on the record;
# the task's requirements and constraints come with it, and the evidence that
# verified them upstream is carried as evidence about that candidate only, so
# every downstream version is verified again. An upstream that did not complete
# stops the chain (continues), with what did not start and why.
# A later loop may also keep an earlier one's check as a required check of its own
# (KEEPS): Quality refinement after Measured optimization keeps the fixed
# evaluator. Delegated research and preparation hands its plan on only when its
# delegation condition was met (delegation_unmet). No SDK, no model, no network.

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

# What each artifact is when it is handed on: its type and what it carries.
TYPES: dict[str, tuple[str, str]] = {
    "candidate": ("candidate", ("a commit with its candidate identity and lineage, the files it "
                                "changed since the run's base and its own run environment")),
    "plan": ("document", ("the plan's approaches with their trade-offs, risks and the sources "
                          "each rests on")),
    "report": ("sourced report", ("the report's verified claims, each with its source and "
                                  "quotation, and what is still unresolved")),
    "acceptance-tests": ("tests", "the acceptance tests written first, run on every version"),
    "evaluator": ("fixed evaluator", "a protected command, metric and files"),
    "measurements": ("evidence", "recorded measurements"),
    "comparison": ("evidence", "the archive of scored candidates"),
    "scores": ("evidence", "rubric scores with their evidence"),
    "milestones": ("evidence", "verified milestones with their evidence"),
    "analysis": ("evidence", "confirmatory and exploratory results"),
    "preregistration": ("evidence", "the frozen preregistration"),
    "assessment": ("evidence", "a reproduction assessment"),
}

# (consumer blueprint, artifact) -> who may hand it, the consumer's state it
# lands in, and what it becomes there. Only these pairs are compatible.
CONTRACTS: dict[tuple[str, str], dict[str, Any]] = {
    ("quality-refinement", "candidate"): {
        "from": ("long-horizon", "measured-optimization"), "into": "produce",
        "how": "adopted as the first version to score; no rebuild, and every revision descends "
               "from it"},
    ("long-horizon", "plan"): {
        "from": ("prepare", "prepare-delegated"), "into": "plan",
        "how": "the approaches and their sources in the milestone plan's brief"},
    ("long-horizon", "report"): {
        "from": ("evidence-research",), "into": "plan",
        "how": "the verified claims, cited, in the milestone plan's brief"},
    ("computational-research", "report"): {
        "from": ("evidence-research",), "into": "design",
        "how": "the verified claims, cited, as prior work in the design's brief"},
}

# Pairs whose artifacts match but whose later loop could not verify again
# what the earlier one established on the version it hands on: refused, why.
NOT_CARRIED: dict[tuple[str, str], str] = {}

# What a later loop keeps of an earlier one's as a required check of its own
# on every version it judges: Quality refinement never measures
# with the fixed evaluator, so after Measured optimization it keeps it:
# Haskap re-measures each version it judges with the pristine evaluator and
# its correctness tests, and a version that falls short of the target
# Measured optimization reached is not verified (``Engine._kept_evaluator``).
KEEPS: dict[tuple[str, str], tuple[str, ...]] = {
    ("measured-optimization", "quality-refinement"): ("evaluator",),
}

# The upstream outcome a downstream workflow continues from; any other ends
# the chain with the upstream's own outcome.
CONTINUE_ON = ("completed",)
# Haskap's research phase of a build blueprint, run once before the loops.
# Delegated research and preparation's plan is handed on only when its
# delegation condition was met (``delegation_unmet``).
RESEARCH_PHASES = ("prepare", "prepare-delegated")


# Returns the handed type of artifact (TYPES); "evidence" for any other.
def type_of(artifact: str) -> str:
    return TYPES.get(artifact, ("evidence", ""))[0]


# Returns what consumer keeps of producer's as a required check of its own (KEEPS); [] for
# any other pair.
def keeps(producer: str, consumer: str) -> list[str]:
    return list(KEEPS.get((producer, consumer), ()))


# A person's agent steps (harness.workflow.composed, component "agent-steps") take what a
# workflow before them makes and hand on what one after them takes. What the steps take,
# from the workflows that make it, and where it lands (every step that names it as an
# input is given it; a candidate is the version the steps work on):
STEPS = "agent-steps"
STEPS_TAKE: dict[str, dict[str, Any]] = {
    "report": {"from": ("evidence-research", "computational-research"), "into": "steps",
               "how": "the verified claims, cited, as data in the brief of each step that "
                      "takes them"},
    "plan": {"from": ("prepare", "prepare-delegated"), "into": "steps",
             "how": "the plan's approaches and sources in the brief of each step that takes it"},
    "candidate": {"from": ("long-horizon", "measured-optimization", "diagnose-repair",
                           "quality-refinement"), "into": "steps",
                  "how": "the steps work on the verified candidate; every version they make "
                         "descends from it"},
}
# What workflows after the steps take from them, through the contracts those workflows
# already have: Long-horizon project builds from a plan (the steps' documents), Quality
# refinement refines a candidate (the steps' verified one).
STEPS_GIVE: dict[tuple[str, str], dict[str, Any]] = {
    ("long-horizon", "plan"): {"into": "plan", "how": "the steps' documents as the plan's "
                                                      "approaches in the milestone plan's brief"},
    ("quality-refinement", "candidate"): {"into": "produce", "how": "adopted as the first "
                                          "version to score; every revision descends from it"},
}


# Returns the contract by which producer may hand artifact to consumer (CONTRACTS, and the
# agent steps' STEPS_TAKE and STEPS_GIVE); None when there is none.
def contract(consumer: str, artifact: str, producer: str) -> dict | None:
    c = CONTRACTS.get((consumer, artifact))
    if c is not None and producer in c["from"]:
        return c
    if consumer == STEPS and producer in (STEPS_TAKE.get(artifact) or {}).get("from", ()):
        return STEPS_TAKE[artifact]
    if producer == STEPS and (consumer, artifact) in STEPS_GIVE:
        return {"from": (STEPS,), **STEPS_GIVE[(consumer, artifact)]}
    return None


# Returns what producer hands consumer (two Blueprints) through the contracts:
# [{artifact, type, from, into, how}] for each consumer input the producer makes; [] when
# nothing.
def carried(producer, consumer) -> list[dict]:
    makes = {p.artifact for p in producer.outputs}
    out = []
    for p in consumer.inputs:
        c = contract(consumer.id, p.artifact, producer.id)
        if c is not None and p.artifact in makes:
            out.append({"artifact": p.artifact, "type": type_of(p.artifact),
                        "from": producer.id, "into": c["into"], "how": c["how"]})
    return out


# How an artifact is named in a sentence ("it takes a candidate").
_A = {"candidate": "a candidate", "plan": "a plan", "report": "a sourced report",
      "acceptance-tests": "acceptance tests", "evaluator": "a fixed evaluator",
      "preregistration": "a preregistration", "assessment": "a reproduction assessment",
      "comparison": "a comparison", "analysis": "an analysis"}


# Returns how an artifact is named in a sentence ("a candidate").
def _art(a: str) -> str:
    from harness.workflow import blueprints as bp

    return _A.get(a) or (bp.ARTIFACTS[a][0].lower() if a in bp.ARTIFACTS else a)


# Returns why consumer cannot follow producer in one run, in plain words; "" when a
# contract carries something between them.
def refusal(producer, consumer) -> str:
    if (producer.id, consumer.id) in NOT_CARRIED:
        return (f"{consumer.name} cannot follow {producer.name} in one run: "
                f"{NOT_CARRIED[(producer.id, consumer.id)]}. Run them as separate runs.")
    if carried(producer, consumer):
        return ""
    makes = [p.artifact for p in producer.outputs]
    takes = [p.artifact for p in consumer.inputs if p.artifact != "task"]
    wanted = [a for a in takes if (consumer.id, a) in CONTRACTS
              or (consumer.id == STEPS and a in STEPS_TAKE)]
    if not wanted:
        return (f"{consumer.name} cannot follow {producer.name} in one run: it takes nothing "
                f"from an earlier workflow (only the task), so what {producer.name} makes "
                f"({_join([_art(a) for a in makes])}) would not reach it. Run them as separate "
                "runs.")
    from harness.workflow import blueprints as bp

    bps = bp.blueprints()
    takes_from = [f"{_art(a)} only from "
                  + _join([bps[x].name if x in bps else x for x in (
                      CONTRACTS.get((consumer.id, a)) or STEPS_TAKE.get(a) or {}).get("from", ())],
                          "or") for a in wanted]
    return (f"{consumer.name} cannot follow {producer.name} in one run: it takes "
            f"{_join(takes_from, 'or')}, and {producer.name} makes "
            f"{_join([_art(a) for a in makes])}. Run them as separate runs.")


# Why a loop takes no plan from a research phase before it, in plain words:
# the state a plan would land in, and what would check it, do not exist there.
NO_PLAN: dict[str, str] = {
    "measured-optimization": ("its builders propose from the archive of measured attempts and "
                              "the fixed evaluator alone decides which is better, so a plan's "
                              "approaches would land nowhere and nothing would check them"),
    "quality-refinement": ("it produces one version and refines it against the protected rubric, "
                           "which already says what the result must meet; it has no planning "
                           "step for the approaches to land in"),
    "diagnose-repair": ("it starts by reproducing the failure and tests hypotheses about its "
                        "cause; approaches written before the cause is known have no step to "
                        "land in"),
    "computational-research": ("it takes prior work only as a sourced report of verified claims "
                               "(from Evidence-based research); a plan's approaches are not "
                               "verified claims"),
    "evidence-research": "it researches the question itself, so it would only repeat the research",
}


# Returns why a research phase (prepare or prepare-delegated) cannot come before
# first_loop; "" when its plan is handed to it.
def research_refusal(research, first_loop) -> str:
    if first_loop is not None and carried(research, first_loop):
        return ""
    if first_loop is None:
        return "Does not run in a loop on its own: add the loop that uses its plan."
    why = NO_PLAN.get(first_loop.id, "it plans and researches in its own states")
    return (f"Its plan has no use here: {first_loop.name} does not take a plan ({why}). Remove "
            "it, or use Long-horizon project, which builds from the plan.")


# Joins non-empty words as "a, b and c" (or another last word).
def _join(words: Sequence[str], last: str = "and") -> str:
    words = [w for w in words if w]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + f" {last} " + words[-1]


# Returns the bounds of the whole run of a composed plan: the loops' request and iteration
# bounds summed, capped at Haskap's hard maxima. Each loop still runs under its own bounds.
def run_bounds(loop_bounds: Sequence[Mapping[str, int]], hard: Mapping[str, int]) -> dict:
    return {k: min(sum(int(b.get(k) or 0) for b in loop_bounds), int(hard[k]))
            for k in ("iterations", "requests")}


# ------------------------------------------------------------------ run time

# Tells whether a downstream workflow goes on from an upstream outcome of kind (only
# "completed").
def continues(kind: str) -> bool:
    return kind in CONTINUE_ON


# Returns what the record says when an upstream outcome ends the chain.
def stop_words(up_name: str, kind: str, outcome_word: str, downstream: Sequence[str]) -> str:
    rest = _join(list(downstream))
    why = {"negative_result": "it ended with a valid negative result, so there is no verified "
                              "artifact to go on with",
           "target_unmet": "its target was not reached, so there is no verified artifact to go "
                           "on with",
           "resources_exhausted": "a bound stopped it before it completed",
           "external_blocker": "it was blocked",
           }.get(kind, f"it ended {outcome_word.lower()}")
    return (f"{rest} did not start: {up_name} did not complete ({why}); a later workflow goes "
            f"on only from a completed, verified artifact.")


# Returns what the record says when a Haskap defect blocked an upstream loop: Haskap's, not
# the work's.
def defect_words(up_name: str, detail: str, downstream: Sequence[str]) -> str:
    said = str(detail or "").strip().rstrip(".")
    said = said.removeprefix("Haskap defect: ").removeprefix("Blocked: ")
    return (f"Haskap defect: {up_name} was blocked by a Haskap defect, not by its work ({said}); "
            f"{_join(list(downstream))} did not start. It is Haskap's to fix; the work done so "
            "far is kept.")


# Returns the candidate an upstream loop completed with: its last judged candidate when that
# verdict verified it, else its best verified one, else the candidate of its last verified
# commit; {candidate_id, commit} plus the candidate row's details. None when there is none.
def verified_candidate(doc: Mapping) -> dict | None:
    f = doc.get("facts") or {}
    arts = doc.get("artifacts") or {}
    rows = {c["candidate_id"]: c for c in doc.get("candidates") or ()}
    pick = None
    j = f.get("judged") or {}
    if f.get("verified") and j.get("commit"):
        pick = j
    elif (arts.get("best") or {}).get("verified_by") and (arts.get("best") or {}).get("commit"):
        pick = arts["best"]
    elif f.get("last_verified_commit"):
        pick = next(({"candidate_id": c["candidate_id"], "commit": c["commit"]}
                     for c in reversed(doc.get("candidates") or ())
                     if c.get("commit") == f["last_verified_commit"]), None)
    if not pick:
        return None
    row = rows.get(pick.get("candidate_id"), {})
    return {**{k: row.get(k) for k in ("agent", "model", "route", "round", "files", "parent",
                                       "lineage", "tests_passed") if row.get(k) is not None},
            "candidate_id": pick.get("candidate_id", ""), "commit": pick.get("commit", "")}


# Returns the task's criteria as the upstream left them (R-* items excluded): each with its
# status and, when verified, the commit and evidence references that verified it, and its
# due_later record when carried.
def requirements(doc: Mapping) -> list[dict]:
    out = []
    for it in (doc.get("ledger") or {}).get("items") or ():
        if it.get("kind") != "criterion" or str(it.get("id", "")).startswith("R-"):
            continue
        v = it.get("verified") or {}
        out.append({"id": it["id"], "text": it.get("text", ""), "status": it.get("status", ""),
                    "verified_on": v.get("commit", ""), "by": v.get("by", ""),
                    "evidence": [e.get("ref") for e in it.get("evidence") or () if e.get("ref")][:6],
                    # Open, due at the final loop's verdict (harness.loop.carry).
                    **({"due": dict(it["due_later"])} if it.get("due_later") else {})})
    return out


# Returns the upstream records worth carrying, by reference: verified milestones, the best
# score, and the last 40 measurement ids.
def evidence(doc: Mapping) -> list[dict]:
    out = []
    for m in doc.get("milestones") or ():
        if m.get("status") == "verified":
            out.append({"kind": "milestone", "id": m.get("id", ""), "title": m.get("title", ""),
                        "requirement_ids": list(m.get("requirement_ids") or ()),
                        "commit": m.get("commit", "")})
    best = (doc.get("artifacts") or {}).get("best") or {}
    if best.get("score"):
        out.append({"kind": "score", "candidate_id": best.get("candidate_id", ""),
                    "score": best["score"], "verified_by": best.get("verified_by", "")})
    mids = [m.get("measurement_id") for m in doc.get("measurements") or () if m.get("measurement_id")]
    if mids:
        out.append({"kind": "measurements", "ids": mids[-40:]})
    return out


# Returns a sourced report an upstream wrote, as handed on: its path, sha256, verified
# claims (up to 60) and unresolved questions (up to 20); {} when it cannot be read.
def report_of(run_dir: Path, rel: str) -> dict:
    p = Path(run_dir) / rel
    try:
        data = json.loads(p.read_text())
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
    except (OSError, ValueError):
        return {}
    # The report's questions, each with the verified claims that answer it
    # (``Engine._write_report``: only verified, supporting claims are listed).
    claims, unresolved = [], []
    for q in data.get("questions") or ():
        if not isinstance(q, dict):
            continue
        for c in q.get("claims") or ():
            if isinstance(c, dict) and c.get("id"):
                claims.append({"question_id": q.get("question", ""),
                               **{k: c.get(k) for k in ("id", "claim", "source_id", "quote")
                                  if c.get(k) is not None}})
        if q.get("status") == "unresolved_reported":
            unresolved.append(f"{q.get('question', '')}: {q.get('text', '')}")
    return {"path": rel, "sha256": sha, "claims": claims[:60], "unresolved": unresolved[:20]}


# Returns what Measured optimization established with the fixed evaluator, as a later loop
# keeps it: the metric and direction, the absolute target (None: beat the baseline beyond
# its noise), the baseline with its margin, and the best candidate's re-measured median.
def kept_evaluator(doc: Mapping, evaluator) -> dict:
    f = doc.get("facts") or {}
    fixed = f.get("target") or {}
    base = f.get("baseline") or {}
    best = (doc.get("artifacts") or {}).get("best") or {}
    return {"metric": getattr(evaluator, "metric", ""), "direction": getattr(evaluator, "direction", "min"),
            "target": (float(fixed["value"]) if fixed.get("value") is not None
                       else getattr(evaluator, "target", None)),
            "baseline": base.get("median"), "margin": float(base.get("margin") or 0.0),
            "best": {"candidate_id": best.get("candidate_id", ""),
                     "median": (best.get("reverified") or {}).get("median")}}


# Builds the hand-off from an upstream phase's concluded state up to the phase down: every
# artifact the contract names that could be carried, the requirements, constraints and
# evidence, the build serial and the requests and iterations used so far, plus a sha256 of
# the whole. Deterministic in its inputs, so a resumed run that rebuilds it at the boundary
# gets the same one.
# Returns: the hand-off dict.
# Side effects: reads the report file when a report is handed.
def payload(*, up: Mapping, up_phase: Mapping, down: Mapping, artifacts: Sequence[Mapping],
            run_dir: Path, report_rel: str = "", plan: Mapping | None = None,
            keeps: Sequence[str] = (), evaluator=None) -> dict:
    out: dict[str, Any] = {
        "from": dict(up_phase), "to": dict(down),
        "outcome": ((up.get("workflow") or {}).get("outcome") or {}).get("kind", "completed")
        if up else "completed",
        "artifacts": [dict(a) for a in artifacts],
        "requirements": requirements(up) if up else [],
        "constraints": [dict(c) for c in (up.get("constraints") or ())] if up else [],
        "evidence": evidence(up) if up else [],
        "build_serial": int(((up.get("facts") or {}).get("build_serial")) or 0) if up else 0,
        "used": {k: int(((up.get("bounds") or {}).get("used") or {}).get(k) or 0)
                 for k in ("requests", "iterations")} if up else {"requests": 0, "iterations": 0},
    }
    if up:
        prior = (up.get("handoff") or {}).get("used_before") or {}
        out["used_before"] = {k: out["used"][k] + int(prior.get(k) or 0)
                              for k in ("requests", "iterations")}
    else:
        out["used_before"] = {"requests": 0, "iterations": 0}
    kinds = {a["artifact"] for a in artifacts}
    if "candidate" in kinds:
        c = verified_candidate(up) if up else None
        if c:
            lineage = list(c.get("lineage") or ())
            lineage.append({"phase": up_phase.get("index"), "blueprint": up_phase.get("blueprint"),
                            "candidate_id": c["candidate_id"], "commit": c["commit"]})
            out["candidate"] = {**c, "lineage": lineage}
    if "report" in kinds and report_rel:
        out["report"] = report_of(run_dir, report_rel)
    if "plan" in kinds and plan:
        out["plan"] = dict(plan)
    if "evaluator" in keeps and up and evaluator is not None:
        out["keeps"] = {"evaluator": kept_evaluator(up, evaluator)}
    out["sha256"] = hashlib.sha256(json.dumps(
        {k: v for k, v in out.items() if k != "sha256"}, sort_keys=True, default=str,
        separators=(",", ":")).encode()).hexdigest()
    return out


# Returns the artifacts a hand-off names but could not carry (a candidate, report or plan
# that is absent); the engine treats these as a Haskap defect, never a silent start from
# the base.
def missing(handoff: Mapping) -> list[str]:
    have = {"candidate": bool(handoff.get("candidate")), "report": bool(handoff.get("report")),
            "plan": bool(handoff.get("plan"))}
    return [a["artifact"] for a in handoff.get("artifacts") or ()
            if a["artifact"] in have and not have[a["artifact"]]]


# Returns why a delegated research phase's plan is not handed on (its recorded delegation
# condition was not met), or "" when it is.
def delegation_unmet(plan: Mapping | None) -> str:
    d = (plan or {}).get("delegation") if isinstance(plan, Mapping) else None
    if not isinstance(d, Mapping) or d.get("met", True):
        return ""
    return str(d.get("detail") or "no helper's finding was returned to the Lead Researcher")


# Returns one line for Activity and the record, for example "Handed candidate c-... (sha)
# from Long-horizon project to Quality refinement".
def words(handoff: Mapping) -> str:
    frm = (handoff.get("from") or {}).get("name") or (handoff.get("from") or {}).get("blueprint", "")
    to = (handoff.get("to") or {}).get("name") or (handoff.get("to") or {}).get("blueprint", "")
    parts = []
    for a in handoff.get("artifacts") or ():
        if a["artifact"] == "candidate" and handoff.get("candidate"):
            c = handoff["candidate"]
            parts.append(f"candidate {c['candidate_id']} ({str(c['commit'])[:12]})")
        elif a["artifact"] == "report" and handoff.get("report"):
            parts.append(f"the sourced report ({len(handoff['report'].get('claims') or ())} "
                         "verified claims)")
        elif a["artifact"] == "plan" and handoff.get("plan"):
            parts.append(f"the plan ({len(handoff['plan'].get('approaches') or ())} approaches)")
        else:
            parts.append(_art(a["artifact"]))
    kept = " (it keeps the fixed evaluator as a required check)" \
        if (handoff.get("keeps") or {}).get("evaluator") else ""
    return f"Handed {_join(parts)} from {frm} to {to}{kept}"


# Returns what the consumer's agent is told: the handed plan or report in the state it
# lands in, and, in every build that descends from a handed candidate (builds), the
# candidate it works on and any kept evaluator. "" for no hand-off.
def brief(handoff: Mapping, state: str, *, builds: bool = False) -> str:
    if not handoff:
        return ""
    frm = (handoff.get("from") or {}).get("name") or ""
    lines = []
    into = {a["artifact"]: a.get("into") for a in handoff.get("artifacts") or ()}
    if handoff.get("plan") and into.get("plan") == state:
        lines.append(f"THE PLAN FROM {frm.upper()} (handed on; build from it, choosing among "
                     "its approaches):")
        for a in handoff["plan"].get("approaches") or ():
            lines.append(f"- {a.get('id')}: {a.get('summary', '')}"
                         + (f" Trade-offs: {a['tradeoffs']}" if a.get("tradeoffs") else "")
                         + (f" Risks: {a['risks']}" if a.get("risks") else ""))
        for s in (handoff["plan"].get("sources") or ())[:20]:
            lines.append(f"  source: {s}")
        from harness.research import evidence

        # The searches behind the plan, as untrusted web data.
        lines += evidence.untrusted_block(handoff["plan"].get("searches") or [], origin=frm)
    if handoff.get("report") and into.get("report") == state:
        lines.append(f"PRIOR WORK FROM {frm.upper()} (handed on; verified claims, each with its "
                     "source; cite them by claim id where you rely on them):")
        for c in handoff["report"].get("claims") or ():
            lines.append(f"- {c.get('id')}: {c.get('claim', '')} [source {c.get('source_id', '')}]")
        for u in handoff["report"].get("unresolved") or ():
            lines.append(f"- unresolved: {u}")
    c = handoff.get("candidate")
    if c and into.get("candidate") and builds:
        reqs = [r["id"] for r in handoff.get("requirements") or ()]
        lines.append(
            f"THE VERSION YOU WORK ON descends from {frm}'s verified candidate {c['candidate_id']} "
            f"(commit {str(c['commit'])[:12]}): keep everything it does. Its tests and the "
            "acceptance tests still apply, and Haskap verifies "
            + (", ".join(reqs) if reqs else "every requirement")
            + " again on each version you make.")
        k = (handoff.get("keeps") or {}).get("evaluator")
        if k:
            lines.append("THE FIXED EVALUATOR STILL APPLIES: " + kept_words(k, frm) + " Never change "
                         "the evaluator, its data or its correctness tests.")
    return "\n".join(lines)


# Returns what a kept evaluator holds each version to, in one sentence.
def kept_words(k: Mapping, frm: str = "") -> str:
    metric, d = k.get("metric") or "the metric", k.get("direction") or "min"
    if k.get("target") is not None:
        bar = f"{metric} {'<=' if d == 'min' else '>='} {float(k['target']):.6g}"
    else:
        bar = (f"{metric} {'below' if d == 'min' else 'above'} the baseline "
               f"{k.get('baseline')} beyond its noise")
    whose = f"{frm}'s" if frm else "the"
    best = (k.get("best") or {}).get("median")
    return (f"Haskap re-measures each version with {whose} fixed evaluator and its correctness "
            f"tests; a version is verified only with {bar}"
            + (f" ({frm} reached {best:.6g})" if frm and best is not None else "") + ".")
