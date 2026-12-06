# harness/loop/detectors.py
# Purpose: Failure-mode detectors over a loop's records, and the fixed-order stall diagnosis.
# Used by: harness.loop.engine, harness.loop.repair, harness.decide.research_acceptance.
#
# Failure-mode detectors: premature completion, placeholders, scope change,
# unsupported claims, repeated attempts, an unmet rubric and a lost constraint.
# Each reads records only (the candidate's diff as Haskap computed it, the work
# ledger, the run's measurement, source, test and delegation records) and returns
# findings; the engine writes them to the ledger and as ledger_finding events. A
# worker's words are inputs to be checked, never evidence: a completion phrase is
# looked at only to see whether it claims something the ledger does not show.
# A worker's claim of being done is its structured claims_done (or, for a builder, the items in
# focus); its words count only when it names none. The words a worker or the person may write
# in another language (Chinese, Spanish, Hindi, Portuguese, French, Japanese, Korean, German:
# the languages Haskap's page is translated into, and the planner writes the task in) are read
# too: a completion phrase, deferring a requirement, a research answer calling itself a
# placeholder, and a constraint of no new dependencies (the person's words, kept as said).
# Code's own placeholders (NotImplementedError, TODO) are read as code writes them.
# Stall diagnosis (diagnose) names a cause from recorded signals in a fixed order,
# so a quota stop is never read as a quality problem and a Haskap defect is never
# answered by asking the model again. Pure functions: no SDK, no model.

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from harness.checks import quotes
from harness.decide.criterion_kind import NO_DEPENDENCIES_OTHER
from harness.decide.efficacy import is_test_file
from harness.loop import ledger as ledger_mod
from harness.runtime.text_words import phrases, plain


# One detector's finding: the requirement ids it concerns, its words, the records it cites
# (refs) and whether it blocks the candidate.
@dataclass(frozen=True)
class Finding:
    detector: str
    requirement_ids: tuple[str, ...]
    detail: str
    refs: tuple[str, ...] = ()
    blocking: bool = True


# ------------------------------------------------------------ premature completion

_DONE_WORDS = re.compile(r"\b(all (?:done|complete|finished)|task (?:is )?complete|"
                         r"(?:everything|all requirements?) (?:is |are )?(?:done|met|implemented)|"
                         r"implementation (?:is )?complete|<promise>|COMPLETE\b)", re.IGNORECASE)
# The same in the other languages of Haskap's page (read on text_words.plain).
_DONE_OTHER = phrases((
    "alles erledigt", "alles fertig", "Aufgabe abgeschlossen", "Aufgabe ist abgeschlossen",
    "Implementierung abgeschlossen", "Implementierung ist abgeschlossen",
    "alle Anforderungen erfüllt", "alle Anforderungen sind erfüllt", "tout est terminé",
    "tâche terminée", "la tâche est terminée", "implémentation terminée",
    "toutes les exigences sont satisfaites", "todo listo", "todo está hecho", "tarea completada",
    "la tarea está completa", "implementación completa", "implementación completada",
    "todos los requisitos cumplidos", "todos los requisitos están cumplidos", "tudo pronto",
    "tarefa concluída", "a tarefa está concluída", "implementação concluída",
    "todos os requisitos atendidos", "todos os requisitos foram atendidos", "すべて完了",
    "全て完了", "タスク完了", "タスクが完了", "実装完了", "実装が完了", "모두 완료", "작업 완료",
    "작업이 완료", "구현 완료", "구현이 완료", "全部完成", "任务完成", "任务已完成", "实现完成",
    "已全部完成", "所有需求均已满足", "所有需求都已满足", "所有需求已满足", "सब हो गया",
    "काम पूरा हो गया", "कार्य पूरा हुआ", "कार्य पूरा हो गया", "कार्यान्वयन पूरा"))


# Tells whether the worker claims to be done: it names finished items, or its text uses a
# completion phrase (_DONE_WORDS, _DONE_OTHER).
def claims_completion(claims_done: Iterable[str], text: str = "") -> bool:
    return (bool(list(claims_done)) or bool(_DONE_WORDS.search(text or ""))
            or bool(_DONE_OTHER.search(plain(text))))


# Finds a worker saying done while a required item (in focus) is not done in the ledger.
# Inputs: not_repairable items (no evidence path, or a process requirement the run's records
#   hold nothing for) are skipped: they are Haskap's gap (evidence_gap).
# Returns: one finding naming each unmet item and whether it failed or has no evidence; None
#   when nothing is claimed or nothing is missing.
def premature_completion(ledger: Mapping, *, claims_done: Sequence[str], text: str = "",
                         focus: Iterable[str] | None = None, commit: str = "",
                         allow_unresolved: bool = False,
                         not_repairable: Iterable[str] = ()) -> Finding | None:
    if not claims_completion(claims_done, text):
        return None
    skip = set(not_repairable)
    missing = [r for r in ledger_mod.unmet(ledger, focus, allow_unresolved=allow_unresolved)
               if r not in skip]
    if not missing:
        return None
    parts = []
    for rid in missing:
        it = ledger_mod.get(ledger, rid)
        if it["status"] == "failed":
            refs = ", ".join(e.get("ref", "") for e in it["evidence"][:3])
            parts.append(f"{rid} (failed{': ' + refs if refs else ''}"
                         f"{' on ' + commit[:10] if commit else ''})")
        else:
            parts.append(f"{rid} (no evidence)")
    return Finding("premature_completion", tuple(missing), "Not verified: " + ", ".join(parts))


# Returns an evidence_gap finding for required items no worker can show (Haskap has no
# record rule for them, or the run's records hold nothing), with each criterion's notes;
# None for no ids. Diagnosed as a tool defect, never sent to a model for repair.
def evidence_gap(ids: Sequence[str], criteria: Sequence[Mapping] = ()) -> Finding | None:
    if not ids:
        return None
    notes = {str(c.get("id")): "; ".join(c.get("notes") or ()) for c in criteria}
    return Finding("evidence_gap", tuple(ids), "No evidence path in this run for "
                   + "; ".join(f"{i} ({notes.get(i) or 'no record can show it'})"[:300]
                               for i in ids))


# ------------------------------------------------------------ placeholders

_PLACEHOLDER = [
    (re.compile(r"\bNotImplementedError\b"), "raises NotImplementedError"),
    (re.compile(r"(#|//|/\*|<!--)\s*(TODO|FIXME|XXX)\b"), "a TODO/FIXME/XXX introduced"),
    (re.compile(r"\b(placeholder|stub(?:bed)?|lorem ipsum)\b", re.IGNORECASE),
     "placeholder wording"),
    (re.compile(r"throw new Error\(\s*[\"']not implemented", re.IGNORECASE),
     "throws 'not implemented'"),
    (re.compile(r"\bnot implemented\b", re.IGNORECASE), "says 'not implemented'"),
]
_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\(.*\)\s*(?:->.*)?:\s*$")
_EMPTY_BODY = re.compile(r"^\s*(pass|\.\.\.|return None|return)\s*(#.*)?$")


# Returns (file, new line number, text) for every line a unified diff adds; deleted files
# are skipped.
def added_lines(patch: str) -> list[tuple[str, int, str]]:
    out: list[tuple[str, int, str]] = []
    cur, line_no = "", 0
    for raw in patch.splitlines():
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            cur = path[2:] if path.startswith("b/") else ("" if path == "/dev/null" else path)
            continue
        if raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line_no = int(m.group(1)) if m else 0
            continue
        if not cur or raw.startswith("--- "):
            continue
        if raw.startswith("+"):
            out.append((cur, line_no, raw[1:]))
            line_no += 1
        elif raw.startswith("-"):
            continue
        else:
            line_no += 1
    return out


# Returns (file, line, why) for each placeholder the change adds to non-test files: the
# first matching pattern of _PLACEHOLDER, and a new Python def whose first body line is
# pass, ..., return None or return with nothing after it at that indentation (a heuristic
# over the next three added lines).
def placeholders(patch: str) -> list[tuple[str, int, str]]:
    out: list[tuple[str, int, str]] = []
    lines = added_lines(patch)
    for i, (f, n, text) in enumerate(lines):
        if is_test_file(f):
            continue
        for pat, why in _PLACEHOLDER:
            if pat.search(text):
                out.append((f, n, why))
                break
        m = _DEF.match(text)
        if m:
            body = [t for (g, k, t) in lines[i + 1:i + 4] if g == f and t.strip()
                    and not t.strip().startswith(("#", '"""', "'''"))]
            if body and _EMPTY_BODY.match(body[0]) and (len(body) == 1 or not body[1].startswith(
                    " " * (len(body[0]) - len(body[0].lstrip())))):
                out.append((f, n, f"function {m.group(1)} has an empty body"))
    return out


# Returns one placeholder finding for every placeholder the patch adds (up to twelve
# cited), filed under the requirements of the files it touches (file_requirements), else
# under focus; None when there is none.
def placeholder_finding(patch: str, *, file_requirements: Mapping[str, Sequence[str]] | None = None,
                        focus: Sequence[str] = ()) -> Finding | None:
    hits = placeholders(patch)
    if not hits:
        return None
    ids: list[str] = []
    for f, _, _ in hits:
        for rid in (file_requirements or {}).get(f, ()):
            if rid not in ids:
                ids.append(rid)
    ids = ids or list(focus)
    return Finding("placeholder", tuple(ids),
                   "Placeholder in the change: " + "; ".join(f"{f}:{n} {why}" for f, n, why in hits[:12]),
                   tuple(f"diff:{f}:{n}" for f, n, _ in hits[:12]))


# An answer that says of itself that it is not the work: a placeholder, a stub,
# superseded by a later call, not investigated yet (for example a research
# answer that calls itself a placeholder made before reading the repository,
# superseded by a later call with the real findings).
_SELF_DESCRIBED = [
    *[(pat, why) for pat, why in _PLACEHOLDER if why in ("placeholder wording", "says 'not implemented'")],
    (re.compile(r"\bsupersed(?:ed|es)\b|\b(?:a|the) (?:later|subsequent|follow-up|next) call\b",
                re.IGNORECASE), "says it is superseded by another call"),
    (re.compile(r"\bnot (?:yet )?(?:investigated|researched|examined|looked at)\b|"
                r"\b(?:to be|will be) (?:filled in|completed|provided|investigated) later\b",
                re.IGNORECASE), "says the work was not done"),
    # The same in the other languages of Haskap's page (read on text_words.plain).
    (phrases(("Platzhalter", "espace réservé", "marcador de posición", "espaço reservado",
              "プレースホルダー", "자리 표시자", "플레이스홀더", "占位符", "प्लेसहोल्डर")),
     "placeholder wording"),
    (phrases(("noch nicht untersucht", "pas encore examiné", "pas encore étudié",
              "aún no investigado", "todavía no investigado", "ainda não investigado",
              "まだ調査していない", "未調査", "아직 조사하지 않", "尚未调查", "尚未研究",
              "अभी जांच नहीं")), "says the work was not done"),
]


# Returns why a worker's own account of its answer (the words it says about what it
# returned, not code) describes that answer as a placeholder, a stub, superseded or not
# done; [] when it does not.
def self_described_placeholder(text: str) -> list[str]:
    said = plain(text)
    return list(dict.fromkeys(why for pat, why in _SELF_DESCRIBED if pat.search(said)))


# ------------------------------------------------------------ scope

_DEFER = re.compile(r"\b(for now|later|out of scope|future work|left as an exercise|"
                    r"not (?:yet )?(?:implemented|supported|handled)|deferred?|skipp(?:ed|ing))\b",
                    re.IGNORECASE)
# The same in the other languages of Haskap's page (read on text_words.plain).
_DEFER_OTHER = phrases((
    "später", "vorerst", "außerhalb des Umfangs", "noch nicht implementiert",
    "noch nicht unterstützt", "übersprungen", "zurückgestellt", "plus tard", "pour l'instant",
    "hors périmètre", "hors du périmètre", "pas encore implémenté", "pas encore pris en charge",
    "ignoré", "reporté", "más tarde", "por ahora", "fuera del alcance", "aún no implementado",
    "todavía no implementado", "omitido", "pospuesto", "mais tarde", "por enquanto",
    "fora do escopo", "ainda não implementado", "ainda não suportado", "adiado", "後で", "あとで",
    "今後の課題", "範囲外", "未実装", "スキップ", "保留", "見送", "나중에", "범위 밖", "범위를 벗어",
    "아직 구현되지 않", "미구현", "건너뛰", "보류", "稍后", "以后再", "超出范围", "范围之外", "尚未实现",
    "未实现", "跳过", "推迟", "暂不", "बाद में", "दायरे से बाहर", "अभी लागू नहीं", "छोड़ दिया",
    "स्थगित"))


# Returns scope_change findings: the requirement list's digest differs from the accepted
# one, the worker's text defers a required item in the same sentence that names it (in
# English or another language of Haskap's page: _DEFER, _DEFER_OTHER; "AC2" named beside
# Chinese, Japanese or Korean too), or the milestones (milestone_ids, when given) leave out a
# required criterion.
def scope_change(ledger: Mapping, *, current_sha256: str, worker_text: str = "",
                 required_ids: Sequence[str] = (), milestone_ids: Iterable[str] | None = None
                 ) -> list[Finding]:
    out = []
    if current_sha256 != ledger["accepted_sha256"]:
        out.append(Finding("scope_change", (), "The requirement and constraint list differs from "
                           "the one accepted at the start; only your approval can change it."))
    for rid in required_ids:
        for sentence in re.split(r"(?<=[.!?;])\s+|(?<=[。！？；])|\n", worker_text or ""):
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(rid)}(?![A-Za-z0-9_])", sentence) and (
                    _DEFER.search(sentence) or _DEFER_OTHER.search(plain(sentence))):
                out.append(Finding("scope_change", (rid,),
                                   f"{rid} deferred by the worker: \"{sentence.strip()[:200]}\""))
                break
    if milestone_ids is not None:
        covered = set(milestone_ids)
        missing = [r for r in ledger_mod.ids(ledger, required=True)
                   if ledger_mod.get(ledger, r)["kind"] == "criterion" and r not in covered]
        if missing:
            out.append(Finding("scope_change", tuple(missing),
                               "The milestones leave out " + ", ".join(missing)))
    return out


# Returns a scope_change finding for each milestone that lists Haskap's own process items
# (P-final-checks and the others): no builder can build them; Haskap judges them at the
# final verification.
def haskap_items_in_milestones(ledger: Mapping, milestones: Sequence[Mapping]) -> list[Finding]:
    out = []
    for m in milestones:
        own = [r for r in m.get("requirement_ids") or () if ledger_mod.haskap_item(ledger, r)]
        if own:
            out.append(Finding("scope_change", tuple(own), (
                f"{m.get('id', '')} lists {', '.join(own)}: Haskap's own checks, which Haskap "
                "judges at the end once every milestone is verified; they are never a "
                "milestone's work. Plan the milestones over the task's requirements only.")))
    return out


# ------------------------------------------------------------ unsupported claims

# Returns unsupported_claim findings: claimed tests with no passed or failed result in
# Haskap's run and no traced command with an exit code naming them; experiments with no
# recorded measurement; sources not recorded, or quotes not in the text shown (after
# normalise); helper work with no delegation result.
def unsupported_claims(*, claimed_tests: Sequence[str] = (), test_results: Mapping[str, str] | None = None,
                       traced_commands: Sequence[Mapping] = (),
                       claimed_measurements: Sequence[str] = (), measurements: Iterable[str] = (),
                       claimed_sources: Sequence[Mapping] = (), sources: Mapping[str, str] | None = None,
                       claimed_helpers: Sequence[str] = (), helper_results: Iterable[str] = (),
                       requirement_ids: Sequence[str] = (), required: bool = True) -> list[Finding]:
    out: list[Finding] = []
    results = test_results or {}
    ran = {str(c.get("command", "")) for c in traced_commands if c.get("exit_code") is not None}
    for t in claimed_tests:
        if results.get(t) in ("passed", "failed"):
            continue
        if any(t in cmd or t.split("::")[-1] in cmd for cmd in ran):
            continue
        out.append(Finding("unsupported_claim", tuple(requirement_ids),
                           f"Claimed test {t} has no result in Haskap's run of this commit and no "
                           "recorded command", (f"test:{t}",), required))
    known = set(measurements)
    for m in claimed_measurements:
        if m not in known:
            out.append(Finding("unsupported_claim", tuple(requirement_ids),
                               f"Claimed experiment {m} has no recorded measurement", (f"measurement:{m}",),
                               required))
    texts = sources or {}
    for s in claimed_sources:
        sid, quote = str(s.get("source_id", "")), str(s.get("quote", ""))
        if sid not in texts:
            out.append(Finding("unsupported_claim", tuple(requirement_ids),
                               f"Source {sid or '(none)'} is not a recorded source", (f"source:{sid}",),
                               required))
        elif quote and normalise(quote) not in normalise(texts[sid]):
            out.append(Finding("unsupported_claim", tuple(requirement_ids),
                               f"The quote attributed to {sid} is not in the text it was shown: "
                               f"\"{quote[:120]}\"", (f"source:{sid}",), required))
    helpers = set(helper_results)
    for h in claimed_helpers:
        if h not in helpers:
            out.append(Finding("unsupported_claim", tuple(requirement_ids),
                               f"Claimed helper work {h} has no delegation result", (f"delegation:{h}",),
                               required))
    return out


# Lower-cased text with whitespace runs collapsed, for quote and assignment comparison: the
# quote check's own (harness.checks.quotes), which the catalog's host uses too.
normalise = quotes.normalise


# ------------------------------------------------------------ repeats

# A fingerprint is of trees (``tree_binding.tree_of``), never commit ids: an
# attempt on a tree that cannot be read has none ("") and repeats nothing.

# Returns the sha256 of an attempt's inputs (normalised assignment, base tree, focus,
# strategy, agent, model); "" when a base commit is given but its tree is unknown.
def inputs_fingerprint(*, assignment: str, base_tree: str, focus: Iterable[str],
                       strategy: str, agent: str, model: str, base_commit: str = "") -> str:
    if base_commit and not base_tree:
        return ""
    body = {"assignment": normalise(assignment), "base": base_tree,
            "focus": sorted(set(focus)), "strategy": strategy, "agent": agent, "model": model}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


# Returns the sha256 of an attempt's outcome on its tree and failing set; "" when the tree
# is unknown.
def outcome_fingerprint(tree_sha: str, failing: Iterable[str]) -> str:
    if not tree_sha:
        return ""
    return hashlib.sha256(json.dumps([tree_sha, sorted(set(failing))]).encode()).hexdigest()


# Returns the latest earlier failed or disqualified attempt this one repeats: the same
# inputs with no progress recorded since it (evidence_since, counted by the caller), or the
# same outcome fingerprint. None when there is none.
def repeat_no_change(attempts: Sequence[Mapping], *, inputs: str = "", outcome: str = "",
                     evidence_since: int = 0) -> Mapping | None:
    for a in reversed(attempts):
        if a.get("outcome") not in ("failed", "disqualified"):
            continue
        if inputs and a.get("inputs_fingerprint") == inputs and not evidence_since:
            return a
        if outcome and a.get("outcome_fingerprint") == outcome:
            return a
    return None


# ------------------------------------------------------------ rubric and constraints

# Returns a rubric_unmet finding for each rubric criterion with no score or a score below
# its threshold, and one for each generic-output flag.
def rubric_unmet(scores: Mapping[str, float], criteria: Sequence[Mapping],
                 generic_flags: Sequence[Mapping] = ()) -> list[Finding]:
    out = []
    for c in criteria:
        cid = str(c["id"])
        s = scores.get(cid)
        if s is None or s < float(c.get("threshold", 0)):
            out.append(Finding("rubric_unmet", (cid,),
                               f"{cid}: {'no score' if s is None else s} below its threshold "
                               f"{c.get('threshold', 0)}"))
    for g in generic_flags:
        out.append(Finding("rubric_unmet", (), f"Generic output: {g.get('text', '')[:160]} "
                           f"({g.get('why', '')[:120]})"))
    return out


_MANIFESTS = ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py",
              "setup.cfg", "Pipfile", "package.json", "Cargo.toml", "go.mod", "Gemfile")


# Returns constraint_lost findings: a protected path in the change (gate.protected_hits), a
# line added to a dependency manifest against a "no new dependencies" constraint (the person's
# words, in English or another language of Haskap's page:
# harness.decide.criterion_kind.NO_DEPENDENCIES_OTHER), or a constraint whose own check failed.
def constraint_lost(*, changed_files: Sequence[str], protected: Sequence[str],
                    constraints: Sequence[Mapping], patch: str = "",
                    constraint_checks: Mapping[str, bool | None] | None = None) -> list[Finding]:
    out = []
    from harness.decide.gate import protected_hits

    hits = protected_hits(changed_files, protected) if protected else []
    if hits:
        out.append(Finding("constraint_lost", (), "The change touches protected inputs: "
                           + ", ".join(f for f, _ in hits), tuple(f"diff:{f}" for f, _ in hits)))
    for c in constraints:
        text = str(c.get("text", "")).lower()
        cid = str(c.get("id", ""))
        if re.search(r"\bno (?:new |third[- ]party |external )?(?:dependenc|packages?\b|librar)",
                     text) or NO_DEPENDENCIES_OTHER.search(plain(c.get("text", ""))):
            touched = [f for f in changed_files if f.rsplit("/", 1)[-1] in _MANIFESTS]
            added = [t for (f, _, t) in added_lines(patch)
                     if f.rsplit("/", 1)[-1] in _MANIFESTS and t.strip()]
            if touched and added:
                out.append(Finding("constraint_lost", (cid,),
                                   f"{cid} \"{c.get('text')}\": the change adds to "
                                   + ", ".join(touched), tuple(f"diff:{f}" for f in touched)))
        ok = (constraint_checks or {}).get(cid)
        if ok is False:
            out.append(Finding("constraint_lost", (cid,), f"{cid} \"{c.get('text')}\": its check "
                               "failed on this candidate"))
    return out


# ------------------------------------------------------------ stall diagnosis

CAUSES = ("quota", "tool_defect", "environment", "missing_context", "strategy", "model_output",
          "final_checks")

_ENV = re.compile(r"ModuleNotFoundError|No module named|command not found|not found: |"
                  r"No space left|MemoryError|Killed|egress refused|Network is unreachable|"
                  r"timed out", re.IGNORECASE)


# What the records say about the stalled work, gathered by the engine for diagnose.
@dataclass
class Signals:
    limit_stop: bool = False                     # account_wait / chain limit / PlanPaused
    harness_faults: list[str] = field(default_factory=list)   # Haskap-side tool errors
    failure_texts: list[str] = field(default_factory=list)    # measurement / test output tails
    missing_inputs: list[str] = field(default_factory=list)   # worker unresolved naming absent inputs
    distinct_attempts_no_progress: int = 0
    schema_failures: int = 0
    repeated_after_repair: list[str] = field(default_factory=list)  # placeholder / premature again
    # Required items no worker can show (completeness: no evidence path, or a
    # process requirement with no record): Haskap's gap.
    evidence_gaps: list[str] = field(default_factory=list)
    # Inputs the run itself was to produce (a protocol, a preregistration, the
    # research code) that are missing because Haskap discarded what was
    # produced, or its brief never asked for it: never the person's to supply.
    run_outputs: list[str] = field(default_factory=list)
    # Haskap's final checks that failed on a version whose thresholds or
    # target were met and confirmed, with nothing left a repair can do: the
    # work's own result, named (never an input the person is asked for).
    final_checks: list[str] = field(default_factory=list)


# Names the stall's cause from the signals, in a fixed order: quota (a usage limit),
# tool_defect (Haskap faults, then evidence gaps, then run outputs Haskap lost), environment
# (an environment error in a failure text), final_checks, missing_context, model_output
# (unusable answers or a placeholder or premature completion again after a repair),
# strategy (two or more different attempts without progress), else model_output.
# Returns: (cause, the signals that named it).
def diagnose(s: Signals) -> tuple[str, list[str]]:
    if s.limit_stop:
        return "quota", ["a usage limit stopped the agent"]
    if s.harness_faults:
        return "tool_defect", [f"Haskap defect: {x}" for x in s.harness_faults[:5]]
    if s.evidence_gaps:
        # Before anything a model could be blamed for: no repair can show these.
        return "tool_defect", [f"Haskap has no evidence path for {x}" for x in s.evidence_gaps[:5]]
    if s.run_outputs:
        # Before missing context: the person is never asked for what the run
        # produced, or should have produced, itself.
        return "tool_defect", [f"Haskap's own: {x}" for x in s.run_outputs[:5]]
    env = [t for t in s.failure_texts if _ENV.search(t)]
    if env:
        m = _ENV.search(env[0])
        return "environment", [env[0][max(0, m.start() - 80):m.end() + 120].strip()]
    if s.final_checks:
        # Before missing context: the verdict that stopped it is on the record.
        return "final_checks", [f"final check failed: {x}" for x in s.final_checks[:5]]
    if s.missing_inputs:
        return "missing_context", [f"missing input: {x}" for x in s.missing_inputs[:5]]
    if s.schema_failures or s.repeated_after_repair:
        return "model_output", ([f"{s.schema_failures} unusable answer(s)"] if s.schema_failures else []) \
            + [f"{x} again after a repair" for x in s.repeated_after_repair]
    if s.distinct_attempts_no_progress >= 2:
        return "strategy", [f"{s.distinct_attempts_no_progress} different attempts without progress"]
    return "model_output", ["no progress, and no other recorded cause"]
