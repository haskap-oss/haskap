# harness/workflow/presentation.py
# Purpose: Describes a workflow in plain words for the Workflows page and a task's setup.
# Used by: harness.ui.execution, harness.ui.run_graph, harness.ui.team, harness.workflow.stack.
#
# Generated from the execution definition, never from a list of its own: the
# steps are exactly those definition.steps_of() gives the validated team, in
# that order, each described here. A step the engine runs only under a
# condition says so (the condition the pipeline records a StageSkipped for);
# tests/ui/test_workflow_presentation.py holds the two together, so a step the
# engine can skip never reads as mandatory.
#
# Two members run at the definition's edges rather than as its steps: the
# dependency check (inside the final checks) and the escalation summary (when
# a run stops without a change to approve). Both are shown where they run, when
# the team includes them. A member run as a variant (a Lead Builder in place of
# the builder) is described with the variant's name and what its helpers do.

from __future__ import annotations

from typing import Any

# Builder counts change what research and the coordinator are for: with one
# builder there is nothing to compare and never two eligible candidates.
# Each entry gives the step's sentence and the condition it runs under (None
# when it always runs once the run reaches it).
Words = tuple[str, "str | None"]


# Returns: "each candidate" for several builders, else "the candidate".
def _each(n: int) -> str:
    return "each candidate" if n > 1 else "the candidate"


# Returns: The condition sentence for a check that runs only on candidates
#   whose tests passed.
def _when_passed(n: int) -> str:
    return "On candidates whose tests passed." if n > 1 else "When the candidate's tests passed."


# Returns: The research step's (sentence, condition) for n builders.
def _research(n: int, _names: dict) -> Words:
    if n > 1:
        return ("Research proposes approaches and gives each builder a different one.", None)
    return ("Research proposes approaches and recommends one for the builder.", None)


# Returns: The build step's (sentence, condition) for n builders.
def _build(n: int, _names: dict) -> Words:
    if n > 1:
        return ("Each builder implements its approach and adds tests in its own working copy.",
                None)
    return ("The builder implements the task and adds tests in its own working copy.", None)


# Returns: The tests step's (sentence, condition).
def _checks(n: int, _names: dict) -> Words:
    return ((f"Tests run on {_each(n)}, including a check that its new test fails without "
             "the change."), None)


# Returns: The browser acceptance step's (sentence, condition).
def _acceptance(n: int, _names: dict) -> Words:
    return ((f"Browser acceptance checks {_each(n)} against the acceptance criteria in a "
             "browser. A failure it reproduces makes the candidate ineligible."), _when_passed(n))


# Returns: The visual inspection step's (sentence, condition).
def _inspection(n: int, _names: dict) -> Words:
    return ((f"The visual inspector examines screenshots of {_each(n)} and reports problems "
             "to the reviewers."), _when_passed(n))


# Returns: The reviewers' names as one phrase ("Security and design
#   reviewers"), else joined with "and", else "Reviewers".
def _reviewers(who: list[str]) -> str:
    # "Security reviewer" and "Architecture reviewer" read as "Security and architecture reviewers".
    if len(who) == 2 and all(w.endswith(" reviewer") for w in who):
        first, second = (w[: -len(" reviewer")] for w in who)
        return f"{first} and {second.lower()} reviewers"
    return " and ".join(who) or "Reviewers"


# Returns: The review step's (sentence, condition), naming the reviewers and
#   the family rule.
def _review(n: int, names: dict) -> Words:
    who = [names[r] for r in ("security_reviewer", "architecture_reviewer") if r in names]
    return ((f"{_reviewers(who)} examine {_each(n)}. No reviewer examines a candidate built "
             "by a model from its own family."), None)


# Returns: The build sentence for a builder that leads helpers (n builders,
#   the variant's name).
def _lead_build(n: int, name: str) -> str:
    what = ("splits implementation work among helpers, integrates their changes and tests the "
            "combined candidate")
    lead = (f"Each {name} works from its approach: it {what}." if n > 1 else
            f"The {name} {what}.")
    return (f"{lead} Each helper that edits works in its own working copy, and the checks and "
            "reviews judge the combined candidate.")


# Returns: The sentence added to the review step for reviewers that lead
#   helpers: their helpers' findings are evidence, not independent reviews.
def _lead_review(names: list[str]) -> str:
    who = " and ".join(f"the {x}" for x in names)
    return (f"For {who}, helpers inspect their own copies of the candidate, each on its own "
            "configured model, and their findings are evidence for its one verdict. They are "
            "not independent reviews.")


# Returns: The coordinator step's (sentence, condition) for n builders.
def _decide(n: int, _names: dict) -> Words:
    if n > 1:
        return (("The coordinator selects among the eligible candidates, or prepares feedback "
                 "for another round when none is eligible."),
                ("When not exactly one candidate is eligible. With exactly one, it is selected "
                 "without the coordinator."))
    return ("The coordinator prepares feedback for another round.",
            ("When the candidate is not eligible. An eligible candidate is selected without "
             "the coordinator."))


BUILD_STEPS: dict[str, Any] = {
    "ticket": ("The task is checked before anything runs.", None),
    "compare": _research,
    "test_design": ("The test engineer writes acceptance tests from the task requirements.", None),
    "build": _build,
    "document": (("The Documentation role updates the project's Markdown documentation to match "
                  "each candidate, from its code, and verifies the commands, examples, links and "
                  "references; Haskap checks the links and file references again itself."),
                 ("When the documentation rule holds for a candidate's change: a public "
                  "interface, a new module, setup or configuration, or a command line or entry "
                  "point changed, or the task asks for documentation.")),
    "checks": _checks,
    "acceptance": _acceptance,
    "inspection": _inspection,
    "review": _review,
    "decide": _decide,
    "deps": ("The dependency check assesses dependencies the selected change adds or updates.",
             "When the selected change modifies a dependency manifest."),
    "gate": ("Final checks run on the selected change.", None),
    "escalate": ("The escalation summary explains why the run stopped and what is left to decide.",
                 "When the run stops without a change ready for approval."),
    "approve": (("You read the change and decide whether to approve it. Opening a draft pull "
                 "request is a separate step, offered when the repository has a GitHub "
                 "destination."), "When the final checks pass."),
}
INVESTIGATE_STEPS: dict[str, Any] = {
    "ticket": ("The task is checked before anything runs.", None),
    "research": ("Research searches documentation and evaluates approaches, citing its sources.",
                 None),
    "app": ("Haskap starts the application in a sandbox without network access.", None),
    "acceptance": ("Browser acceptance checks the application against the acceptance criteria.",
                   None),
    "inspection": (("The visual inspector examines screenshots of the application at each "
                    "screen size."), None),
    "report": ("A report is written from the recorded results.", None),
    "read": ("You read the report. Nothing is changed or published.", None),
}
# The stages the pipeline can skip in a build (its StageSkipped records), by
# the step that describes them here. tests/ui/test_workflow_presentation.py reads
# the pipeline for these and fails if one is shown as unconditional.
SKIPPABLE = {"synthesize": "decide", "dependency_check": "deps", "escalate": "escalate",
             "acceptance": "acceptance", "inspection": "inspection"}
ROUNDS = ("Another round starts when no candidate is eligible, with the coordinator's feedback "
          "for the builders. The task's round limit, allowance and time limit bound how many "
          "rounds run.")


# A loop workflow's steps (harness.workflow.definition.steps_of): Haskap's
# task check, the loops the plan records, then the final checks and your
# decision, or the report.
LOOP_STEPS: dict[str, Any] = {
    "ticket": ("The task is checked before anything runs.", None),
    "loop": (("Each workflow runs its own loop: Haskap decides every step from its records, "
              "within the loop's iteration, request, time and repair bounds."), None),
    "gate": ("Final checks run on the best verified candidate.", None),
    "approve": ("You review the result. Nothing is published until you approve it.", None),
    "report": ("A report is written from the recorded results.", None),
    "read": ("You read the report. Nothing is changed or published.", None),
}


# Returns: {id, text, when} for step sid from table (a fixed pair or a function
#   of the builder count and names).
def _entry(table: dict, sid: str, n: int, names: dict) -> dict:
    w = table[sid]
    text, when = w(n, names) if callable(w) else w
    return {"id": sid, "text": text, "when": when}


# Describes the workflow a team of these profiles executes, as the page shows
# it.
# Inputs: variants maps a base profile id to the profile its variant runs as
#   (harness.workflow.v4.team_variants()).
# Returns: {"steps": [{id, text, when}] in execution order (build steps inside
#   the revision loop nested under one "rounds" entry), "rounds": how the loop
#   repeats ("" for a loop or investigation workflow)}.
def steps(team, profiles, builders: int, variants: dict | None = None) -> dict[str, Any]:
    from harness.workflow.definition import steps_of

    variants = variants or {}
    names = {p.role: variants[p.id].name if p.id in variants else p.name for p in profiles}
    leads = {p.role: variants[p.id].name for p in profiles if p.id in variants}
    defined = steps_of(team, profiles)
    if team.workflow == "loop":
        return {"steps": [_entry(LOOP_STEPS, s["id"], builders, names) for s in defined],
                "rounds": ""}
    if team.workflow == "investigate":
        return {"steps": [_entry(INVESTIGATE_STEPS, s["id"], builders, names) for s in defined],
                "rounds": ""}
    out: list[dict] = []
    loop: dict | None = None
    for s in defined:
        if s["id"] == "rounds":
            loop = {"id": "rounds", "text": "Each round:", "when": None, "steps": []}
            out.append(loop)
            continue
        if s["id"] == "approve" and "escalation" in names:
            out.append(_entry(BUILD_STEPS, "escalate", builders, names))
        if s["id"] == "deps" and "dependency_check" not in names:
            continue
        entry = _entry(BUILD_STEPS, s["id"], builders, names)
        if s["id"] == "build" and "builder" in leads:
            entry["text"] = _lead_build(builders, leads["builder"])
        if s["id"] == "review":
            led = [leads[r] for r in ("security_reviewer", "architecture_reviewer") if r in leads]
            if led:
                entry["text"] += " " + _lead_review(led)
        (loop["steps"] if loop is not None and s.get("within") == "rounds" else out).append(entry)
    return {"steps": out, "rounds": ROUNDS}


