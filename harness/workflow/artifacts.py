# harness/workflow/artifacts.py
# Purpose: The output kinds as the loop engine and the built-in workflows read them: the registry
#   of kinds (harness.entries.kinds, re-exported here) and the loop engine's own specialist
#   checks and reviewers by kind.
# Used by: harness.workflow.custom_workflows, harness.workflow.composed, harness.loop.steps,
#   harness.catalog.custom.
#
# The kinds moved to harness.entries.kinds, which the catalog's host uses; every name of it is
# re-exported here unchanged, so the loop engine's callers keep working until it is deleted.
# What stays here is the loop engine's alone: LOOP_ENGINE_CHECKS and LOOP_ENGINE_REVIEWERS,
# view() (the kinds for the earlier workflow editor, with those checks), checks_for,
# code_review_required and reviewers_for. No model, network or SDK imports.

from __future__ import annotations

from harness.entries.kinds import (  # noqa: F401 - re-exported for the loop engine's callers
    _ADDED,
    _BUILT_IN,
    _DECLARATIONS,
    _MAGIC,
    _NAMES,
    ACCEPTS,
    CAD_ASSEMBLY_FORMAT,
    KINDS,
    VIEWER_FORMATS,
    Kind,
    _build,
    _deck_problem,
    _is_svg,
    _media_problem,
    _starts_as,
    agent_output_problem,
    check_file,
    check_record,
    get,
    kinds,
    matches,
    outputs_of,
    satisfies,
    step_output_problem,
    viewable,
    words,
)


# Returns: The kinds for the editor, including every declaration the run and viewers read.
def view() -> list[dict]:
    return [{"id": k.id, "name": k.name, "carrier": k.carrier, "formats": list(k.formats),
             "media": k.media, "anchor": k.anchor, "live": k.live, "from": k.from_,
             "follows": k.follows, "element_map": k.element_map,
             "check": LOOP_ENGINE_CHECKS.get(k.id, ""),
             "reviewer": k.reviewer or LOOP_ENGINE_REVIEWERS.get(k.id, ""),
             "viewable": viewable(k.id),
             "haskap_only": k.produced_by == "haskap",
             "agent_output": k.produced_by == "agent", "description": k.description}
            for k in kinds().values()]


# The loop engine's own specialist checks and reviewers, by kind (harness.workflow.composed,
# harness.loop and the views of their runs read them; nothing else does). They are not
# declarations of the kinds: the catalog's host (harness.host) runs the same general checks
# on every kind (the file is what it says, a reviewer of another model family, quotes for
# reports, re-measuring; harness.checks) and takes anything specialist from the catalog as
# an entry run as a check. These go when the loop engine does.
LOOP_ENGINE_CHECKS: dict[str, str] = {
    "security-findings": "proofs", "figure": "figure", "figure-source": "figure",
    "diagram": "diagram", "diagram-source": "diagram", "paper": "latex",
    "latex-source": "latex", "cad-source": "cad", "cad-model": "cad",
    "cad-assembly": "cad", "cad-measurements": "cad", "cad-validation": "cad"}
LOOP_ENGINE_REVIEWERS: dict[str, str] = {
    "cad-source": "cad_view", "cad-model": "cad_view", "cad-assembly": "cad_view"}


# Returns: The loop engine's checks needed by steps (LOOP_ENGINE_CHECKS: CAD and proof
# checks, rendering checks). Read by the loop engine only. Checks are artifact-driven, not
# write-mode-driven: a read-only Attacker's findings need proof.
def checks_for(steps: list[dict]) -> set[str]:
    out = set()
    for s in steps:
        if not isinstance(s, dict):
            continue
        for o in s.get("outputs") or ():
            if not isinstance(o, dict):
                continue
            check = LOOP_ENGINE_CHECKS.get(str(o.get("kind") or ""), "")
            if check:
                out.add(check)
    return out


# Returns: Whether shared code review applies. CAD-only outputs use their declared reviewer;
# mixed work gets each declared check, including code review where a kind asks for it.
def code_review_required(steps: list[dict]) -> bool:
    for s in steps:
        if not isinstance(s, dict) or s.get("mode") != "write":
            continue
        outputs = s.get("outputs") or ()
        if not outputs:
            return True
        for o in outputs:
            if not isinstance(o, dict):
                continue
            k = get(str(o.get("kind") or ""))
            if k is not None and k.reviewer == "code":
                return True
    return False


# Returns: The reviewers writing steps need: their kinds' shared one ("code") and the loop
#   engine's own (LOOP_ENGINE_REVIEWERS).
def reviewers_for(steps: list[dict]) -> set[str]:
    out = set()
    for s in steps:
        if not isinstance(s, dict) or s.get("mode") != "write":
            continue
        for o in s.get("outputs") or ():
            if not isinstance(o, dict):
                continue
            kid = str(o.get("kind") or "")
            k = get(kid)
            for r in ((k.reviewer if k is not None else ""), LOOP_ENGINE_REVIEWERS.get(kid, "")):
                if r:
                    out.add(r)
    return out
