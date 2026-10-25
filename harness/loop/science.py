# harness/loop/science.py
# Purpose: Computational research's rules, run by Haskap: the research stages a design chooses, the
#   real measurement environment, and the checks that tie every stated result to a run that executed.
# Used by: harness.loop.engine.
#
# A computational study's design (schemas.PreregistrationOut) states its research questions and
# chooses the stages it needs from STAGES. Nothing here is specific to one discipline: a stage is
# a kind of content (questions, hypotheses, data, methods, commands, outputs, an analysis, a
# comparison, an uncertainty plan), never a field of study. Haskap decides from records:
# - design_issues: a chosen stage without its content, a comparison of conditions that do not
#   exist, a question answered by an output the design does not declare. The engine adds these to
#   the critique as blocking issues, so a design that fails them is not frozen.
# - capabilities and missing_dependencies: what the measurement environment is, read from this
#   computer, and the declared modules it cannot import. A study is never promised a GPU, a
#   cluster or a cloud service.
# - interpretation_issues: an answer or a claim of a result counts only when it cites a run Haskap
#   executed that exited 0; a stated value must be one such a run recorded; every failed run must
#   be reported. A hypothesis verdict is Haskap's rule over such runs. A prediction is never
#   evidence.
# - study_record: what the report says about the study, failed runs included.

from __future__ import annotations

import importlib.util
import os
import platform
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

# The research stages a design may choose, in the order a study goes through them.
STAGES: tuple[str, ...] = (
    "question", "hypotheses", "background", "data", "methods", "implementation", "experiments",
    "simulations", "outputs", "analysis", "comparison", "uncertainty", "limitations",
    "reproducibility", "follow_up")
# Stages every study has, chosen or not: its questions, Haskap's re-run of every command in a
# fresh copy, and the limitations the report states.
ALWAYS: tuple[str, ...] = ("question", "reproducibility", "limitations")
# What each stage means, for the design's brief.
STAGE_WORDS: dict[str, str] = {
    "question": "the research questions (research_questions), always",
    "hypotheses": "testable hypotheses, each with a numeric falsification rule",
    "background": "prior work from a sourced report handed to this study (background_claim_ids)",
    "data": "the data the study uses (datasets): files in the repository or data the code generates",
    "methods": "the methods, models or algorithms used (methods)",
    "implementation": "the code that implements them, committed in your working copy",
    "experiments": "experiments Haskap runs (protocol.conditions)",
    "simulations": "simulations Haskap runs (protocol.conditions)",
    "outputs": "the outputs each run writes (outputs: the metric names in metrics.json)",
    "analysis": "an analysis command over the recorded results (analysis_argv)",
    "comparison": "a comparison of two or more conditions (comparison: their ids)",
    "uncertainty": "how uncertainty is estimated (uncertainty_plan: seeds, repeats, spread, error)",
    "limitations": "the limitations of the study, always reported",
    "reproducibility": "Haskap's re-run of every command in a fresh copy, always",
    "follow_up": "follow-up questions the results raise",
}
# What the design's brief says about choosing stages and about integrity.
DESIGN_WORDS = (
    "RESEARCH DESIGN: start from the question. State the research questions "
    "(research_questions), each with the outputs whose recorded values answer it (answered_by), "
    "and choose under stages only what this question needs: " + "; ".join(f"{k}: {v}" for k, v in STAGE_WORDS.items()) + ". A "
    "comparison of methods, a benchmark or hypotheses are one valid design, never a requirement: "
    "choose them only when the question asks for them. Keep apart what you hypothesise "
    "(hypotheses), how you will find out (methods, data, protocol), what Haskap will observe "
    "(outputs) and what you assume without testing (assumptions). Never present a prediction or "
    "an expected value as a result: only the runs Haskap executes are results.")
# What the critique's brief says.
CRITIQUE_WORDS = (
    "CRITIQUE: judge whether this design can answer its questions with the runs it names: the "
    "stages fit the question (no comparison or hypothesis forced on a question that does not ask "
    "for one, none missing that it does ask for), each question names outputs the runs write, "
    "seeds and repeats are enough for the uncertainty it claims to estimate, its dependencies and "
    "compute fit the measurement environment, and its assumptions are stated. Block a design "
    "whose results could not be checked from the recorded runs.")
# What the interpretation's brief says.
INTERPRETATION_WORDS = (
    "INTERPRETATION RULES: answer each research question (answers, by question_id) only from the "
    "recorded runs, citing their measurement ids; a run that failed or wrote no output is not a "
    "result. Give every number you state under values, by output name, exactly as a cited run "
    "recorded it (or the median of the cited runs). Mark each claim's kind: observed (what the "
    "runs recorded), analysis (what the analysis computed from them) or interpretation (what you "
    "conclude). A prediction is not evidence. List every failed run under failed_runs, starting "
    "with its measurement id, and what it means for the answers; never leave a failure out. Put "
    "limitations under limitations and assumptions the runs did not test under assumptions. When "
    "the runs cannot answer a question, say not_answered and why: that is a valid result.")
# Relative difference within which a stated value is the recorded one (rounding in prose).
VALUE_TOLERANCE = 0.005
# Purposes whose runs are the study's results (Haskap's own correctness tests are not).
_RESULT_PURPOSES = ("candidate", "replication", "analysis")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*")


# Returns the design's stages in STAGES order: those it chose, those its content shows (a design
# that names none still gets the stages it has content for) and ALWAYS.
def stages(pre: Mapping) -> list[str]:
    chosen = {str(s) for s in pre.get("stages") or () if str(s) in STAGES}
    proto = pre.get("protocol") or {}
    shown = {
        "question": bool(pre.get("research_questions")), "hypotheses": bool(pre.get("hypotheses")),
        "background": bool(pre.get("background_claim_ids")), "data": bool(pre.get("datasets")),
        "methods": bool(pre.get("methods")), "outputs": bool(pre.get("outputs")),
        "analysis": bool(pre.get("analysis_argv")), "comparison": bool(pre.get("comparison")),
        "uncertainty": bool(str(pre.get("uncertainty_plan") or "").strip()),
    }
    chosen |= {k for k, v in shown.items() if v}
    if proto.get("conditions") and not chosen & {"experiments", "simulations"}:
        chosen.add("experiments")
    chosen |= set(ALWAYS)
    return [s for s in STAGES if s in chosen]


# Lists what is wrong with a design before anything runs, one plain sentence each.
# Inputs: pre, the design (PreregistrationOut as JSON); background, whether a sourced report was
#   handed to this study.
# Returns: [] for a design whose stages and content agree.
def design_issues(pre: Mapping, *, background: bool) -> list[str]:
    out: list[str] = []
    chosen = {str(s) for s in pre.get("stages") or ()}
    proto = pre.get("protocol") or {}
    conds = [str(c.get("id") or "") for c in proto.get("conditions") or ()]
    outputs = {str(o) for o in pre.get("outputs") or ()}
    if not pre.get("research_questions") and not pre.get("hypotheses"):
        out.append("the design states no research question (research_questions) and no hypothesis")
    if not conds:
        out.append("the protocol names no command for Haskap to run: a computational study needs "
                   "at least one experiment or simulation (protocol.conditions)")
    need = {"hypotheses": ("hypotheses", "no hypothesis is stated"),
            "data": ("datasets", "no dataset is named"),
            "methods": ("methods", "no method is named"),
            "outputs": ("outputs", "no output is named"),
            "analysis": ("analysis_argv", "no analysis command is given (analysis_argv)"),
            "uncertainty": ("uncertainty_plan", "no uncertainty plan is given (uncertainty_plan)")}
    for stage, (field, words) in need.items():
        val = pre.get(field)
        if stage in chosen and not (val.strip() if isinstance(val, str) else val):
            out.append(f"stage '{stage}' is chosen but {words}")
    if "background" in chosen and not background:
        out.append("stage 'background' is chosen but no sourced report was handed to this study "
                   "(only Evidence-based research before it hands one)")
    comp = [str(c) for c in pre.get("comparison") or ()]
    if "comparison" in chosen or comp:
        if len(set(comp)) < 2:
            out.append("a comparison names fewer than two conditions (comparison: condition ids)")
        unknown = [c for c in comp if c not in conds]
        if unknown:
            out.append(f"the comparison names conditions the protocol does not have: "
                       f"{', '.join(unknown)}")
    if outputs:
        for q in pre.get("research_questions") or ():
            missing = [o for o in q.get("answered_by") or () if o not in outputs]
            if missing:
                out.append(f"{q.get('id', '?')} is answered by {', '.join(missing)}, which no "
                           "declared output names")
        for h in pre.get("hypotheses") or ():
            metric = str((h.get("falsified_if") or {}).get("metric") or "")
            if metric and metric not in outputs and not pre.get("analysis_argv"):
                out.append(f"{h.get('id', '?')}'s rule reads {metric}, which no declared output "
                           "names")
    return out


# Reads what the measurement environment is on this computer.
# Returns: {python, cpus, memory_mb (0 when unknown), gpu (always False: Haskap's measurements
#   use the CPU only), network, limits {mem_mb, cpu_s, timeout_s}}.
def capabilities(envelope: Mapping[str, Any]) -> dict[str, Any]:
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 0
    mem = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem = int(line.split()[1]) // 1024
                break
    except (OSError, ValueError, IndexError):
        mem = 0
    return {"python": platform.python_version(), "cpus": cpus, "memory_mb": mem, "gpu": False,
            "network": "package registries only",
            "limits": {k: envelope.get(k) for k in ("mem_mb", "cpu_s", "timeout_s")}}


# Returns the design brief's words on the measurement environment (capabilities).
def capability_words(caps: Mapping[str, Any]) -> str:
    lim = caps.get("limits") or {}
    mem = f"{caps['memory_mb']} MB of memory" if caps.get("memory_mb") else "memory not known"
    return (
        f"MEASUREMENT ENVIRONMENT (read from this computer): Python {caps.get('python')}, "
        f"{caps.get('cpus') or 'an unknown number of'} CPUs, {mem}. Haskap's measurements use the "
        "CPU only: no GPU, cluster or cloud service is available, and there is no network except "
        "package registries. Declare in compute what one run needs; it must fit "
        f"{lim.get('mem_mb')} MB of memory, {lim.get('cpu_s')} s of CPU and {lim.get('timeout_s')} s "
        "per run. List under dependencies every module outside the Python standard library your "
        "code imports; Haskap checks each before anything runs. A study that needs more ends "
        "before anything runs, naming what it needs: say so in the design rather than shrinking "
        "the question without saying it.")


# Lists the declared dependencies the measurement environment cannot import.
# Inputs: deps as the design names them ("numpy", "numpy>=2", "scikit-learn"); installed, the
#   distribution names of the run's Python environment (lower case, "-" for "_").
# Returns: the names not in the standard library, not importable by Haskap's interpreter (whose
#   packages the run's environment falls back to) and not installed; in the order given.
def missing_dependencies(deps: Iterable[str], installed: Iterable[str] = ()) -> list[str]:
    have = {str(n).lower().replace("_", "-") for n in installed}
    out = []
    for d in deps:
        m = _MODULE.match(str(d).strip())
        if not m:
            out.append(str(d))
            continue
        name = m.group(0).split(".")[0]
        if name in sys.stdlib_module_names or name.lower().replace("_", "-") in have:
            continue
        try:
            found = importlib.util.find_spec(name.replace("-", "_")) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            out.append(name)
    return out


# Tells whether ref names measurement m: its id, or the id's part before the first "-".
def _names(ref: str, m: Mapping) -> bool:
    mid = str(m.get("measurement_id") or "")
    return ref == mid or ref == mid.split("-")[0]


# Tells whether text names measurement m: its id, or the id's part before the first "-", as a
# word of its own.
def _mentions(text: str, m: Mapping) -> bool:
    mid = str(m.get("measurement_id") or "")
    return bool(mid) and (mid in text or re.search(
        r"(?<![\w-])" + re.escape(mid.split("-")[0]) + r"(?![\w])", text) is not None)


# Returns the recorded measurements refs name (each at most once, in record order).
def _cited(refs: Iterable[str], measurements: Sequence[Mapping]) -> list[Mapping]:
    refs = [str(r) for r in refs or ()]
    return [m for m in measurements if any(_names(r, m) for r in refs)]


# Tells whether m is a run of the study that executed: a result purpose, exit 0 and metrics.
def _ran(m: Mapping) -> bool:
    return (m.get("purpose") in _RESULT_PURPOSES and m.get("command_id") != "tests"
            and int(m.get("exit_code", 1)) == 0 and bool(m.get("metrics")))


# Returns the study's failed runs: result purposes (Haskap's correctness tests excluded) that
# exited with a code other than 0.
def failed_runs(measurements: Sequence[Mapping]) -> list[Mapping]:
    return [m for m in measurements if m.get("purpose") in _RESULT_PURPOSES
            and m.get("command_id") != "tests" and int(m.get("exit_code", 0)) != 0]


# Tells whether value is what the runs recorded for name: one run's value, or the median over
# them, within VALUE_TOLERANCE.
def _recorded(name: str, value: float, runs: Sequence[Mapping]) -> bool:
    vals = [float(m["metrics"][name]) for m in runs if name in (m.get("metrics") or {})]
    if not vals:
        return False
    s = sorted(vals)
    mid = len(s) // 2
    med = s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2
    return any(abs(value - v) <= max(1e-12, VALUE_TOLERANCE * abs(v)) for v in (*vals, med))


# Lists the problems with one stated result: no run it cites executed, or a value no cited run
# recorded.
def _result_issues(label: str, refs: Iterable[str], values: Iterable[Mapping],
                   measurements: Sequence[Mapping]) -> list[str]:
    cited = _cited(refs, measurements)
    ran = [m for m in cited if _ran(m)]
    if not cited:
        return [f"{label} cites no recorded run: a prediction or an expectation is not a result"]
    if not ran:
        return [(f"{label} cites only runs that failed or wrote no output "
                 f"({', '.join(str(m['measurement_id']) for m in cited[:4])}): a run that did "
                 "not complete is not a result")]
    out = []
    for v in values or ():
        name, val = str(v.get("name") or ""), v.get("value")
        if not isinstance(val, int | float) or isinstance(val, bool):
            continue
        if not _recorded(name, float(val), ran):
            got = sorted({m["metrics"][name] for m in ran if name in m["metrics"]})[:4]
            out.append(f"{label} states {name} = {val:g}, which no run it cites recorded"
                       + (f" (recorded: {', '.join(f'{x:g}' for x in got)})" if got else
                          f" (the runs it cites have no output {name})"))
    return out


# Lists what Haskap refuses in an interpretation, one sentence each.
# Inputs: pre, the frozen design; interp, the InterpretationOut answer; measurements, the
#   run's recorded measurements.
# Returns: [] when every answer and every observed or analysis claim rests on runs that
#   executed, each stated value is a recorded one, every question has an answer and every
#   failed run is reported. A hypothesis verdict is Haskap's own (the rule over the runs that
#   exited 0), so the interpreter's is compared with it in the engine, not here.
def interpretation_issues(pre: Mapping, interp: Mapping, measurements: Sequence[Mapping]) -> list[str]:
    out: list[str] = []
    answers = {str(a.get("question_id") or ""): a for a in interp.get("answers") or ()}
    for q in pre.get("research_questions") or ():
        qid = str(q.get("id") or "")
        a = answers.get(qid)
        if a is None:
            out.append(f"{qid} has no answer: answer it from the runs, or say not_answered and why")
            continue
        if a.get("status", "answered") == "not_answered":
            continue
        issues = _result_issues(f"the answer to {qid}", a.get("measurement_ids") or (),
                                a.get("values") or (), measurements)
        want = [str(o) for o in q.get("answered_by") or ()]
        ran = [m for m in _cited(a.get("measurement_ids") or (), measurements) if _ran(m)]
        if not issues and want and not any(o in m["metrics"] for m in ran for o in want):
            issues.append(f"the answer to {qid} cites no run that recorded {', '.join(want)}")
        out += issues
    for c in interp.get("claims") or ():
        if c.get("kind", "interpretation") in ("observed", "analysis") or c.get("values"):
            out += _result_issues(f"the claim '{str(c.get('text', ''))[:60]}'",
                                  c.get("measurement_ids") or (), c.get("values") or (), measurements)
    said = [str(x) for x in interp.get("failed_runs") or ()]
    hidden = [str(m["measurement_id"]) for m in failed_runs(measurements)
              if not any(_mentions(s, m) for s in said)]
    if hidden:
        out.append("failed runs are not reported: " + ", ".join(hidden[:8])
                   + (" and more" if len(hidden) > 8 else "")
                   + ". List each under failed_runs, starting with its id, with what its failure "
                     "means for the answers")
    return out


# Lists the research questions not answered from runs that executed: no answer, an answer
# that is partly_answered or not_answered, or one that cites no run that exited 0 with output.
def unanswered(pre: Mapping, interp: Mapping, measurements: Sequence[Mapping]) -> list[str]:
    answers = {str(a.get("question_id") or ""): a for a in interp.get("answers") or ()}
    out = []
    for q in pre.get("research_questions") or ():
        qid = str(q.get("id") or "")
        a = answers.get(qid)
        if a is None or a.get("status", "answered") != "answered" or not any(
                _ran(m) for m in _cited(a.get("measurement_ids") or (), measurements)):
            out.append(qid)
    return out


# Tells whether the study is answered: every research question answered from runs that
# executed (unanswered) and no hypothesis inconclusive; with no questions, every hypothesis
# decided.
# Inputs: verdicts, Haskap's verdict per hypothesis.
def answered(pre: Mapping, interp: Mapping, measurements: Sequence[Mapping],
             verdicts: Mapping[str, str]) -> bool:
    if any(v == "inconclusive" for v in verdicts.values()):
        return False
    if not pre.get("research_questions"):
        return bool(verdicts)
    return not unanswered(pre, interp, measurements)


# Tells whether the study's result was reproduced in fresh runs: each hypothesis' replication
# gave Haskap's verdict again (same), and, for a design with research questions, every
# preregistered condition has a replication run that exited 0 with output.
# Inputs: same, {hypothesis id: the replication gave the same verdict}.
def replicated(pre: Mapping, same: Mapping[str, bool], measurements: Sequence[Mapping]) -> bool:
    if same and not all(same.values()):
        return False
    if not pre.get("research_questions"):
        return bool(same)
    conds = [str(c.get("id") or "") for c in (pre.get("protocol") or {}).get("conditions") or ()]
    return bool(conds) and all(any(m.get("purpose") == "replication" and m.get("command_id") == c
                                   and _ran(m) for m in measurements) for c in conds)


# Tells whether the hypotheses are supported: each by Haskap's rule; with no hypotheses, True
# when the design states research questions (there is nothing to falsify).
def supported(pre: Mapping, verdicts: Mapping[str, str]) -> bool:
    if verdicts:
        return all(v == "supported" for v in verdicts.values())
    return bool(pre.get("research_questions"))


# Gathers what the report says about the study, each kind of statement apart: the questions and
# their answers, the hypotheses (predictions marked as not evidence) with Haskap's verdicts, the
# methods, data, commands, seeds, dependencies and environment, the observed and failed runs,
# the interpretation's claims by kind, limitations, unverified assumptions and follow-up, and
# the background: each prior-work claim the design names (background_claim_ids) with its
# words and source from the handed claims (handed, as harness.loop.handoff.report_of lists
# them; "" where it holds no such id).
# Returns: a JSON-ready dict.
def study_record(pre: Mapping, interp: Mapping, measurements: Sequence[Mapping],
                 verdicts: Mapping[str, str], environment: Mapping | None = None,
                 handed: Sequence[Mapping] = ()) -> dict:
    answers = {str(a.get("question_id") or ""): a for a in interp.get("answers") or ()}
    known = {str(c.get("id")): c for c in handed if isinstance(c, Mapping)}
    proto = pre.get("protocol") or {}
    claims: dict[str, list] = {"observed": [], "analysis": [], "interpretation": []}
    for c in interp.get("claims") or ():
        claims.setdefault(str(c.get("kind") or "interpretation"), []).append(
            {"text": c.get("text", ""), "measurement_ids": list(c.get("measurement_ids") or ()),
             "values": list(c.get("values") or ())})
    ran = [m for m in measurements if _ran(m)]
    return {
        "stages": stages(pre),
        "questions": [{"id": q.get("id"), "question": q.get("question"),
                       "answered_by": list(q.get("answered_by") or ()),
                       "answer": (answers.get(str(q.get("id"))) or {}).get("answer", ""),
                       "status": (answers.get(str(q.get("id"))) or {}).get("status", "not_answered")
                       if str(q.get("id")) in answers else "not_answered",
                       "measurement_ids": list((answers.get(str(q.get("id"))) or {}).get(
                           "measurement_ids") or ())}
                      for q in pre.get("research_questions") or ()],
        "hypotheses": [{"id": h.get("id"), "statement": h.get("statement"),
                        "prediction": h.get("prediction", ""),
                        "prediction_is_evidence": False,
                        "falsified_if": h.get("falsified_if"), "verdict": verdicts.get(h.get("id"))}
                       for h in pre.get("hypotheses") or ()],
        "methods": list(pre.get("methods") or ()),
        "data": list(pre.get("datasets") or ()),
        "commands": [{"id": c.get("id"), "argv": list(c.get("argv") or ())}
                     for c in proto.get("conditions") or ()],
        "analysis_argv": list(pre.get("analysis_argv") or ()),
        "comparison": list(pre.get("comparison") or ()),
        "seeds": list(proto.get("seeds") or ()), "seed_mode": proto.get("seed_mode", "per_run"),
        "outputs": list(pre.get("outputs") or ()),
        "uncertainty_plan": pre.get("uncertainty_plan", ""),
        "dependencies": list(pre.get("dependencies") or ()),
        "compute": pre.get("compute") or {},
        "environment": dict(environment or {}),
        "runs": {"executed": len(ran), "failed": len(failed_runs(measurements)),
                 "recorded": len(measurements)},
        "failed_runs": [{"measurement_id": m["measurement_id"], "purpose": m["purpose"],
                         "command_id": m["command_id"], "seed": m.get("seed"),
                         "exit_code": m["exit_code"],
                         "stderr_tail": str(m.get("stderr_tail") or "")[-300:]}
                        for m in failed_runs(measurements)],
        "failed_runs_reported": list(interp.get("failed_runs") or ()),
        "claims": claims,
        "limitations": list(interp.get("limitations") or ()),
        "assumptions_unverified": list(dict.fromkeys(
            [*(pre.get("assumptions") or ()), *(interp.get("assumptions") or ())])),
        "follow_up": list(interp.get("follow_up") or ()),
        "background": [{"id": str(i), "claim": str((known.get(str(i)) or {}).get("claim") or ""),
                        "source_id": str((known.get(str(i)) or {}).get("source_id") or "")}
                       for i in pre.get("background_claim_ids") or ()],
    }


# Returns the report.md lines of a study record (study_record), each kind of statement under
# its own heading.
def record_lines(rec: Mapping) -> list[str]:
    lines = ["## Study record", "Stages: " + ", ".join(rec.get("stages") or ()), ""]
    if rec.get("background"):
        lines.append("### Background (prior work handed to this study)")
        lines += [f"- {b['id']}: {b['claim'] or 'not in the handed report'}"
                  + (f" [source {b['source_id']}]" if b.get("source_id") else "")
                  for b in rec["background"]]
        lines.append("")
    if rec.get("questions"):
        lines.append("### Questions and answers")
        for q in rec["questions"]:
            lines.append(f"- {q['id']}: {q['question']} ({q['status']}"
                         + (f"; rests on {', '.join(q['measurement_ids'])}" if q["measurement_ids"]
                            else "") + ")")
            if q.get("answer"):
                lines.append(f"  Answer: {q['answer']}")
        lines.append("")
    if rec.get("hypotheses"):
        lines.append("### Hypotheses (a prediction is not evidence; the verdict is Haskap's rule "
                     "applied to the runs)")
        for h in rec["hypotheses"]:
            rule = h.get("falsified_if") or {}
            lines.append(f"- {h['id']}: {h['statement']} Prediction: {h.get('prediction') or '-'}. "
                         f"Falsified if {rule.get('metric')} {rule.get('op')} {rule.get('value')}. "
                         f"Verdict: {h.get('verdict') or 'not decided'}.")
        lines.append("")
    lines.append("### Methods, data and commands")
    lines += [f"- Method: {m}" for m in rec.get("methods") or ()]
    lines += [f"- Data: {d.get('path') or d.get('generator') or d.get('source') or d}"
              for d in rec.get("data") or ()]
    lines += [f"- Command {c['id']}: `{' '.join(c['argv'])}`" for c in rec.get("commands") or ()]
    if rec.get("analysis_argv"):
        lines.append(f"- Analysis: `{' '.join(rec['analysis_argv'])}`")
    if rec.get("comparison"):
        lines.append("- Compared: " + ", ".join(rec["comparison"]))
    lines.append(f"- Seeds: {rec['seeds']} ({rec.get('seed_mode')})" if rec.get("seeds") else
                 "- Seeds: none named in the design")
    lines.append("- Dependencies: " + (", ".join(rec.get("dependencies") or ()) or
                                      "the Python standard library only"))
    env = rec.get("environment") or {}
    if env:
        lines.append(f"- Environment: Python {env.get('python', '?')}, {env.get('cpu') or 'CPU'}, "
                     f"{env.get('platform', '')}".rstrip(", "))
    if rec.get("uncertainty_plan"):
        lines.append(f"- Uncertainty: {rec['uncertainty_plan']}")
    lines.append("")
    runs = rec.get("runs") or {}
    lines.append(f"### Runs: {runs.get('executed', 0)} executed and wrote results, "
                 f"{runs.get('failed', 0)} failed, {runs.get('recorded', 0)} recorded")
    for f in rec.get("failed_runs") or ():
        last = (str(f.get("stderr_tail") or "").strip().splitlines() or [""])[-1][-200:]
        lines.append(f"- Failed: {f['measurement_id']} ({f['purpose']}, {f['command_id']}, seed "
                     f"{f['seed']}): exit {f['exit_code']}. {last}".rstrip())
    lines.append("")
    for kind, title in (("observed", "Observed results"), ("analysis", "Analysis"),
                        ("interpretation", "Interpretation (the Evaluator's, not a measurement)")):
        rows = (rec.get("claims") or {}).get(kind) or []
        if rows:
            lines.append(f"### {title}")
            lines += [f"- {c['text']} [{', '.join(c['measurement_ids']) or 'no run cited'}]"
                      for c in rows]
            lines.append("")
    for key, title in (("limitations", "Limitations"),
                       ("assumptions_unverified", "Unverified assumptions"),
                       ("follow_up", "Follow-up")):
        if rec.get(key):
            lines.append(f"### {title}")
            lines += [f"- {x}" for x in rec[key]]
            lines.append("")
    return lines
