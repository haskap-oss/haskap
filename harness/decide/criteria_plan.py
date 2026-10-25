# harness/decide/criteria_plan.py
# Purpose: Resolves the evidence that shows each acceptance criterion met and refuses plans that cannot produce it.
# Used by: harness.agents.spec, harness.cli, harness.decide.completeness, harness.loop.{engine,judge},
#   harness.specialists.documentation, harness.ui.server.
# A task states per criterion the evidence that shows it met (Ticket.criteria_checks, the
# planner's criteria_evidence, `## Criteria evidence` in the ticket file): tests (product
# behaviour); measure (a number the loop's fixed evaluator measures); cad_check (a fact of a
# CAD model Haskap's CAD check measures on its exported geometry, harness.cad.criteria: possible
# only in a plan whose steps write CAD source; a "measure" for such a criterion in a task with
# no evaluator and no rubric is read as cad_check, said so; a cad_check stated for a criterion
# whose words the check cannot read is the CAD Reviewer's, records:cad_review, never a reason
# not to start); records:protected (named protected inputs stay unchanged); records:scope
# (only the named files change);
# records:dependencies (no new dependency, or only approved ones); records:delegation,
# records:review (final or each_milestone), records:replication (how the work was done);
# records:cad_review (a visual fact of a CAD model that the CAD Reviewer states met in its 3D
# review: reviewer-judged, possible only in a plan with a CAD review step);
# review_only (a person's judgement: labelled, never met; the person judges it on Approve, so
# it never keeps a plan from starting and a loop does not wait for it). `resolve` takes the
# task's statement, else the fixed-word classification (harness.decide.criterion_kind),
# recorded as inferred. `problems` checks the evidence against the plan that is to run;
# evidence the plan cannot produce is refused at Start or sent back to the planner, before
# any work is done. Deterministic: reads the ticket, the definition and the released blueprints.

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from harness.decide import criterion_kind

# Each kind of evidence as the part of a criterion it shows.
_ASPECT = {"tests": "tests", "measure": "measure", "cad_check": "cad_check",
           "records:protected": "protected",
           "records:scope": "scope", "records:delegation": "delegation",
           "records:review": "review", "records:replication": "replication",
           "records:dependencies": "dependencies", "records:cad_review": "cad_review",
           "review_only": "review_only"}


# Returns: A path without surrounding whitespace and slashes.
def _norm(path: str) -> str:
    return str(path or "").strip().strip("/")


# Returns: {criterion id: evidence} for every criterion of the ticket: verify_by (its parts
#   joined by " + "), parts (all required), source ("task" or "inferred"), kind (behaviour,
#   measure, protected, process or review_only), aspects (empty for behaviour), paths,
#   scope_paths, scope (review: final or each_milestone; dependencies: none or approved),
#   each, metric and evidence_path; a task-stated entry also carries classified_by,
#   dependencies, suite, cad_check (Haskap's CAD check shows it: a behaviour criterion whose
#   tests count only when it also states tests) and, for a measure read as cad_check (a task
#   with no evaluator and no rubric; harness.cad.check.cad_evidence), normalised "measure";
#   an inferred one the classifier's `said`.
def resolve(ticket) -> dict[str, dict]:
    from harness.cad import check as cad_check
    from harness.decide.completeness import criteria_of

    criteria, _source = criteria_of(ticket)
    protected = tuple(getattr(ticket, "protected_files", ()) or ())
    stated: dict[str, list] = {}
    checks, normalised = cad_check.cad_evidence(ticket)
    # Stated for the CAD check in words it cannot read: the CAD Reviewer's (cad_evidence).
    unread = set(cad_check.unread(ticket))
    for chk in checks:
        stated.setdefault(str(chk.id).upper(), []).append(chk)
    out: dict[str, dict] = {}
    for c in criteria:
        parts = stated.get(c.id)
        if not parts:
            k = criterion_kind.classify(c.text, protected)
            vb = " + ".join(("records:" + a if a not in ("tests", "measure") else a)
                            for a in k["aspects"]) or "tests"
            out[c.id] = {**k, "verify_by": vb, "parts": [vb],
                         "scope": "each_milestone" if k.get("each") else "",
                         "metric": "", "source": "inferred"}
            continue
        aspects = list(dict.fromkeys(_ASPECT[x.verify_by] for x in parts))
        by = {x.verify_by: x for x in parts}
        review, deps = by.get("records:review"), by.get("records:dependencies")
        paths = [_norm(q) for x in parts if x.verify_by == "records:protected" for q in x.paths]
        scope_paths = [_norm(q) for x in parts if x.verify_by == "records:scope" for q in x.paths]
        if set(aspects) <= {"tests", "cad_check"}:
            kind = "behaviour"
        elif len(aspects) == 1 and aspects[0] in ("measure", "protected", "review_only"):
            kind = aspects[0]
        else:
            kind = "process"
        out[c.id] = {
            "verify_by": " + ".join(x.verify_by for x in parts), "parts": [x.verify_by for x in parts],
            "source": "task", "classified_by": "verify_by " + " + ".join(x.verify_by for x in parts),
            "kind": kind, "aspects": [] if kind == "behaviour" else aspects,
            "paths": paths, "scope_paths": scope_paths,
            "scope": (review.scope or "final") if review is not None else
                     (deps.scope or "none") if deps is not None else "",
            "dependencies": (deps.scope or "none") if deps is not None else "",
            "each": review is not None and review.scope == "each_milestone",
            # The whole test suite passing: Haskap's own suite run shows it.
            "suite": any(x.verify_by == "tests" and x.scope == "suite" for x in parts),
            "cad_check": "cad_check" in aspects, "tests_count": "cad_check" not in aspects
            or "tests" in aspects,
            **({"normalised": "measure"} if c.id in normalised else {}),
            **({"unread_cad": True} if c.id in unread else {}),
            "metric": next((x.metric for x in parts if x.metric), ""),
            "evidence_path": ("review_only" not in aspects
                              and ("protected" not in aspects or bool(paths))
                              and ("scope" not in aspects or bool(scope_paths)))}
    return out


# Returns: The ids of the task's criteria that tests show (their evidence, stated or inferred,
#   includes tests), in order; [] when every criterion is shown otherwise (the CAD check, the
#   CAD Reviewer, a measure, a record or a person).
def shown_by_tests(ticket) -> list[str]:
    return [cid for cid, e in resolve(ticket).items()
            if "tests" in str(e.get("verify_by") or "").split(" + ")]


# ---------------------------------------------------------------- what a plan can produce

# Returns: What a plan can show, as flags (loop, measures, replicates, reviews_final,
#   reviews_each_milestone (always False: no released workflow reviews each milestone),
#   delegation, dependency_check, milestones, cad_review, cad_check) plus measures_with (the
#   task inputs a measuring loop uses: every one for a single loop, each loop's own in a plan of
#   several). A part only a later loop shows counts as reachable.
def capabilities(*, components: Sequence[str], workflow: str, roles: Iterable[str] = (),
                 delegation: bool = False, inputs: Mapping[str, Sequence[str]] | None = None,
                 cad_review: bool = False, cad_check: bool = False) -> dict:
    from harness.workflow import blueprints

    measures = replicates = loop = False
    loops = [b for b in components if b in blueprints.blueprints()
             and blueprints.blueprint(b).loop is not None]
    measures_with: set[str] = set()
    for bid in components:
        try:
            bp = blueprints.blueprint(bid).dump()
        except Exception:  # noqa: BLE001, S112 - an unknown component shows nothing
            continue
        states = ((bp.get("loop") or {}).get("states") or {})
        if states:
            loop = True
        uses = (set(inputs[bid]) if inputs is not None and bid in inputs else
                set(blueprints.TICKET_USES.get(bid, ())) if len(loops) > 1 else {"evaluator", "rubric"})
        for st in states.values():
            if (st.get("action") == "measure" and st.get("purpose") in ("candidate", "verification")) \
                    or st.get("action") == "evaluate":
                measures = True
                measures_with |= uses
            if st.get("action") == "measure" and st.get("purpose") == "replication":
                replicates = True
    roles = set(roles)
    # Reviewer roles under either name a definition may carry: the engine role
    # (security_reviewer) or the slot name (security_review).
    reviewers = bool(roles & {"security_reviewer", "architecture_reviewer",
                              "security_review", "architecture_review"}) or \
        "independent-review" in components
    return {"loop": loop or workflow == "loop", "measures": measures, "replicates": replicates,
            "measures_with": sorted(measures_with),
            "reviews_final": reviewers,
            # No released workflow reviews each milestone: a long-horizon loop
            # verifies milestones with Haskap's checks and reviews only its
            # final candidate (harness.loop.engine: the final judge).
            "reviews_each_milestone": False,
            "delegation": bool(delegation), "dependency_check": True,
            "milestones": "long-horizon" in components,
            # A review step that looks at the CAD model in 3D (agent steps' cad_view).
            "cad_review": bool(cad_review),
            # Haskap's CAD check: after every step that writes CAD source or a CAD model
            # (harness.workflow.composed._cad_checks).
            "cad_check": bool(cad_check)}


# Returns: capabilities of a workflow definition (workflow.json), with each composed loop's
#   recorded task inputs (both evaluator and rubric when not recorded).
def of_definition(definition: Mapping) -> dict:
    stack = definition.get("stack") if isinstance(definition, Mapping) else None
    stack = stack if isinstance(stack, Mapping) else {}
    plan = stack.get("plan") if isinstance(stack.get("plan"), Mapping) else {}
    from harness.workflow import composed
    from harness.workflow.definition import workflow_kind

    steps = [s for s in ((definition.get("parameters") or {}).get("steps") or ())
             if isinstance(s, Mapping)]
    # A composed plan records the task inputs each loop uses (``ticket_inputs``,
    # on loop phases that carry ``final``); a definition without them is read as
    # every loop using both the evaluator and the rubric.
    phases = [ph for ph in plan.get("phases") or () if isinstance(ph, Mapping) and ph.get("loop")]
    inputs = ({str(ph.get("blueprint")): [str(x) for x in ph.get("ticket_inputs") or ()]
               for ph in phases if "final" in ph}
              if any("final" in ph for ph in phases) else
              {str(ph.get("blueprint")): ["evaluator", "rubric"] for ph in phases} if phases else None)
    return capabilities(
        components=[str(x) for x in stack.get("components") or ()],
        workflow=workflow_kind(dict(definition)) if isinstance(definition, Mapping) else "",
        roles=[str(s.get("role") or "") for s in definition.get("slots") or ()
               if isinstance(s, Mapping)],
        delegation=bool(plan.get("delegation_required")), inputs=inputs,
        cad_review=any(s.get("mode") == "review" and s.get("cad_view") for s in steps),
        cad_check=any(s.get("mode") == "write" and {str(o.get("kind")) for o in s.get("outputs")
                                                    or () if isinstance(o, Mapping)}
                      & composed.CAD_KINDS for s in steps))


# Returns: capabilities of a planner's proposed stack as harness.workflow.stack repairs and
#   compiles it, with the stack that will run (`runs`) and what changed (`notes`); None when
#   it does not compile.
def of_stack(stack: Sequence[str]) -> dict | None:
    try:
        from harness.workflow import blueprints as bp_mod
        from harness.workflow import stack as stack_mod

        ids, notes = stack_mod.new_stack_of([str(x) for x in stack])
        compiled = stack_mod.compile_stack(ids)
    except Exception:  # noqa: BLE001 - an unreadable proposal is judged at Start
        return None
    if not getattr(compiled, "ok", False):
        return None
    return {**capabilities(components=list(ids), workflow=str(compiled.workflow or ""),
                           delegation=bool(bp_mod.required_delegation(list(ids)))),
            "runs": list(ids), "notes": list(notes)}


# Returns: One plain sentence per required criterion part the plan cannot produce, with what
#   to do instead (a measurement without an evaluator or a measuring workflow, unprotected or
#   unnamed paths, a scope naming no files, reviews the plan does not
#   hold, delegation or replication the plan lacks, checkpoints); [] when every one can be shown.
def problems(ticket, cap: Mapping) -> list[str]:
    out: list[str] = []
    protected = [_norm(p) for p in getattr(ticket, "protected_files", ()) or ()]
    evaluator = getattr(ticket, "evaluator", None) is not None or bool(getattr(ticket, "rubric", ""))
    for cid, e in resolve(ticket).items():
        if e.get("cad_check") and not cap.get("cad_check"):
            out.append(f"{cid} is to be shown by Haskap's CAD check, but this plan has no step "
                       "that writes a CAD model: choose CAD design, or have the criterion shown "
                       "by tests")
        aspects = e["aspects"] or (["tests"] if e["kind"] == "behaviour" else [])
        for a in aspects:
            if a == "measure" and not (cap.get("measures") and evaluator):
                out.append(f"{cid} is to be shown by a measurement, but "
                           + ("the task names no evaluator" if not evaluator else
                              "this plan measures nothing") + ": choose a measured plan with an "
                           "evaluator, or have the criterion shown by tests")
            elif a == "measure" and "measures_with" in cap and not (
                    (getattr(ticket, "evaluator", None) is not None
                     and "evaluator" in cap["measures_with"])
                    or (getattr(ticket, "rubric", "") and "rubric" in cap["measures_with"])):
                out.append(f"{cid} is to be shown by a measurement, but no workflow of this plan "
                           "measures with the task's "
                           + ("evaluator" if getattr(ticket, "evaluator", None) is not None
                              else "rubric")
                           + ": add the workflow that measures with it, or have the criterion "
                           "shown by tests")
            elif a == "protected":
                missing = [p for p in e["paths"] if not any(
                    p == q or p.startswith(q + "/") for q in protected)]
                if not e["paths"]:
                    out.append(f"{cid} says inputs stay unchanged but names none: name the "
                               "protected files or folders it is about (each in the task's "
                               "protected files)")
                elif missing:
                    out.append(f"{cid} is about {', '.join(missing)}, which the task does not "
                               "protect: add them to the protected files, or name the protected "
                               "ones")
            elif a == "scope" and not e.get("scope_paths"):
                out.append(f"{cid} limits what the change may touch but names no files: name "
                           "them (records:scope paths)")
            elif a == "cad_review" and not cap.get("cad_review") and not (
                    e.get("unread_cad") and cap.get("cad_check")):
                # (Words the CAD check cannot read, in a plan that writes CAD without a CAD
                # review: the person judges it on Approve, for_plan.)
                out.append(f"{cid} is to be judged by the CAD Reviewer's 3D review"
                           + (" (its words take no form Haskap's CAD check reads)"
                              if e.get("unread_cad") else "")
                           + ", but this plan has no CAD review: choose CAD design, or say what "
                           "else shows it")
            elif a == "review" and e["each"] and not cap.get("reviews_each_milestone"):
                out.append(f"{cid} asks for an independent review of each milestone, but "
                           + ("this plan reviews only the finished change"
                              if cap.get("reviews_final") else "this plan holds no reviews")
                           + ": ask for the review of the finished change (scope final), or "
                           "choose a plan that reviews every milestone")
            elif a == "review" and not cap.get("reviews_final"):
                out.append(f"{cid} asks for an independent review, but this plan holds no "
                           "reviews: add Independent review to the plan")
            elif a == "delegation" and not cap.get("delegation"):
                out.append(f"{cid} asks for delegated work, but this plan does not require "
                           "delegation: choose a delegated workflow")
            elif a == "replication" and not cap.get("replicates"):
                out.append(f"{cid} asks for replicated results, but this plan does not "
                           "replicate: choose a plan with a replication step")
            elif a == "checkpoint":
                out.append(f"{cid} asks for checkpoints, which Haskap has no record rule for: "
                           "say what shows it instead")
    return out


# Returns: ticket as the plan with capabilities cap runs it: in a plan that writes CAD without a
#   CAD review, each criterion stated as shown by Haskap's CAD check in words the check cannot
#   read (harness.cad.check.unread) is the person's judgement on Approve (review_only), never a
#   reason not to start; ticket itself otherwise.
def for_plan(ticket, cap: Mapping):
    from harness.cad import check as cad_check

    if not cap.get("cad_check") or cap.get("cad_review") or not cad_check.unread(ticket):
        return ticket
    checks, _moved = cad_check.cad_evidence(ticket, unread_to="review_only")
    return ticket.model_copy(update={"criteria_checks": checks})


# Returns: The task's evidence entries that do not fit it: an id that is not a criterion's, the
#   same part of a criterion stated twice, or a scope that leaves out a file the task's own new
#   or expected files name.
def stated_problems(ticket) -> list[str]:
    from harness.decide.completeness import criteria_of

    ids = {c.id for c in criteria_of(ticket)[0]}
    seen: list[tuple[str, str]] = []
    out = []
    for chk in getattr(ticket, "criteria_checks", ()) or ():
        cid = str(chk.id).upper()
        if cid not in ids:
            out.append(f"criteria evidence names {chk.id}, which is not one of the acceptance "
                       "criteria")
        elif (cid, chk.verify_by) in seen:
            out.append(f"criteria evidence states {chk.verify_by} for {cid} twice")
        seen.append((cid, chk.verify_by))
    # A scope passes only when every changed file is named (or under a named folder), so one
    # that leaves out a file the task itself adds or changes can never pass.
    required = [_norm(f) for f in (*(getattr(ticket, "new_files", ()) or ()),
                                   *(getattr(ticket, "expected_files", ()) or ())) if _norm(f)]
    for chk in getattr(ticket, "criteria_checks", ()) or ():
        if chk.verify_by != "records:scope" or not chk.paths:
            continue
        allowed = [_norm(p) for p in chk.paths if _norm(p)]
        left_out = [f for f in dict.fromkeys(required)
                    if not any(f == a or f.startswith(a + "/") for a in allowed)]
        if left_out:
            out.append(f"{str(chk.id).upper()} limits the change to {', '.join(allowed)}, but "
                       f"the task also adds or changes {', '.join(left_out)}, so it can never "
                       "pass: name every file the change may touch, or show the criterion by "
                       "tests or review_only")
    return out
