# harness/workflow/blueprints.py
# Purpose: Workflow blueprints, and the plan a stack of them compiles to.
# Used by: harness.agents.spec, harness.decide.criteria_plan, harness.loop.engine,
#   harness.loop.handoff, harness.record.run_build, and 13 other modules.
#
# A blueprint (harness/catalog/blueprints/<id>.yaml) is one piece of work a run
# can do, defined by what it is, not by where it sits in a fixed pipeline:
#   * its purpose, the inputs it consumes and the outputs it produces (named
#     artifacts: ARTIFACTS);
#   * its roles, each with its responsibility; a role may run as a lead (a Lead
#     Researcher, a Lead Builder) with helpers it delegates to, each with its
#     own responsibility and model;
#   * whether delegation is required: a blueprint advertised as delegated has
#     its helpers' contributions checked by Haskap from the delegation records
#     (harness.workflow.blueprint_run);
#   * the engine steps it executes (or, for a loop blueprint, its loop state
#     machine), its checks, completion conditions and revision behaviour;
#     permissions are its profiles'.
# What every run gets from Haskap whatever its blueprints (task check,
# tests on each candidate, application start, dependency check, final checks,
# approval, escalation summary, report) is shared infrastructure (GATES), not
# part of any blueprint; a blueprint's own graph shows it only as the boundary
# it enters from and leaves to (harness.ui.blueprint_graph.fragment_graph).
#
# compose() checks an ordered list of blueprint ids and compiles it into one
# workflow team for the engine (the same generation every team goes through:
# definition.steps_of(), v4.canonical()): each artifact is wired to the later
# blueprints and gates that consume it, execution order follows those
# dependencies, equivalent steps are counted once while distinct review
# perspectives stay separate, and every role of every blueprint is required
# (conditional only where the engine runs a role in its case alone). plan() is
# what a definition records of it (FORMAT 2, compiler revision COMPILER).
#
# A stack of the retired components or a catalogue template is refused, never
# converted (harness.record.run_build). No model, network or SDK imports.

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from harness.loop import handoff
from harness.loop import spec as loop_spec
from harness.loop.spec import LoopSpec

FORMAT = 2
# The revision of this compiler: what ``compose`` and ``plan`` make of a
# stack. A definition records it (``plan.compiler``; none recorded: 1). Any
# change to what they produce is a new revision; tests/planning/
# test_blueprint_compiler_revision.py holds the current one to its output.
# A run whose plan another revision made was made by another build: it is
# not resumed (harness.record.run_build).
# Revisions: 1 (no revision recorded), 2 (the plan records its revision and
# the delegation note), 3 (a delegated workflow's requirement applies to
# every lead the team declares under its lead: ``nested``; a plan of an
# earlier revision is held to the rule it was approved under, its top lead's
# own contributions only).
# 4 (loop workflows: a loop stack's plan records its phases, each loop's
# state machine and the bounds it runs under; every plan names revision 4).
# 5 (a loop's build states route a step that committed nothing, ``no_candidate``,
# to diagnosis instead of judging nothing).
# 6 (a judge that fails after the target was met, or the thresholds were
# confirmed, is diagnosed instead of ending as "target not reached").
# 7 (diagnosis ends a model or strategy stall as resources_exhausted, never
# external_blocker; a reproduction is negative only when every claim was
# measured and none reproduced).
# 8 (a judge failure a change can fix, ``repairable``, goes to a bounded
# repair; one that only Haskap can answer is diagnosed, never repaired).
# 9 (measured optimisation: a target met by a verified measurement is never
# reported as not reached, whatever review decided: ``target_reached``).
# 10 (the Documentation role: a blueprint role may name the revision it joins
# the team from, ``RoleSpec.since``; a plan of an earlier revision is compiled
# without it, so its team and catalogue digest are what were approved).
# 11 (hand-offs between workflows, harness.loop.handoff: a plan may compose
# loops whose artifacts a contract carries from one to the next (Plan a
# change's plan, a sourced report, a candidate) and records each
# loop phase's ``handoff``, whether its verdict is the run's ``final`` one
# (the shared reviews, browser checks and gate), the task inputs it uses and
# the whole run's bounds; incompatible combinations are refused with why).
# 12 (Improve a measured result hands its candidate to Refine against a rubric,
# which keeps the fixed evaluator as a required check: the
# loop's ``handoff`` gains ``keeps``; Delegated Plan a change
# hands its plan to Build in milestones; Refine against a rubric's revised text).
# 13 (Delegated Plan a change's purpose and when it helps: preparing a
# change, never answering a question about the project, which Haskap
# answers in the conversation).
# 14 (the workflow lineup: Review independently, the delegated variants, Test
# design and the appearance check are parts of a workflow (PARTS), chosen by its
# options (OPTIONS); Visual assessment became Test in a browser's appearance
# option, browser-screenshots; Simulated user journey was removed; revision 15: the
# architecture reviewer's wording, "a design reviewer" to "an architecture reviewer",
# matching its renamed display name).
# 16 (agent-setting parameters on roles: Review independently declares Blind Communication).
# 17 (artifact kinds declare checks/reviewers: report-only kinds no longer imply code review;
# optional mid-workflow human steps).
# 18 (Collaborate and Compete blueprints; a lead step's agent settings apply to its helpers).
# 19 (Author and Illustrator profiles and their optional computational-research stages).
# 20 (standalone workflow names; Build choices retain every earlier implementation id and
# its tests-first requirements; earlier compiler records open read-only with current aliases).
# 21 (review and writing workflows are selectable; their recorded-producer requirements are
# declared explicitly, with category presentation kept separate).
# 22 (Delegated Plan a change's when-it-helps text names Haskap, not the Task Planner, as the
# one that answers a question about the project in the conversation).
# A blueprint's own machine changing is not a compiler revision: a plan that
# records a loop machine this build no longer resumes is refused by
# harness.record.run_build (CHANGED_LOOPS), for that workflow only.
COMPILER = 22

# What a blueprint consumes and produces. ``task`` comes from Haskap's task
# check, never from a blueprint.
ARTIFACTS: dict[str, tuple[str, str]] = {
    "task": ("Checked task", ("The task as Haskap checked it: description, definition of done "
                              "and protected inputs.")),
    "plan": ("Plan", "Approaches with trade-offs, risks and the sources each relies on."),
    "acceptance-tests": ("Acceptance tests", "The acceptance contract and behavioural tests."),
    "candidate": ("Candidate", "A committed candidate change, one per builder."),
    "browser-results": ("Browser results", ("What browser acceptance asserted on the running "
                                            "application, with Haskap's reproduction of "
                                            "failures.")),
    "visual-findings": ("Appearance findings (advisory)", ("Layout, readability and appearance "
                                                            "problems at each "
                                            "screen size.")),
    "verdict": ("Review decision", "Each reviewer's verdict and the decision made from them."),
    "revision": ("Revision instructions", "What the next round must change."),
    # Loop workflows (harness.loop).
    "report": ("Sourced report", ("Questions with the verified claims that answer them (each "
                                  "with its source and quotation), interpretation and "
                                  "uncertainty labelled apart, and what is still unresolved.")),
    "preregistration": ("Preregistration", ("Hypotheses with what would falsify them, the "
                                            "primary metric, datasets with their sha256, the "
                                            "protocol, seeds and analysis plan, frozen before "
                                            "any measurement.")),
    "measurements": ("Measurements", ("Raw outputs, metrics, seeds, environment identity and "
                                      "the code version of every run, failed and negative ones "
                                      "included.")),
    "analysis": ("Analysis", ("Confirmatory results for the preregistered hypotheses and "
                              "exploratory results, labelled apart.")),
    "assessment": ("Reproduction assessment", ("Each claim reproduced, not reproduced or not "
                                               "run, with measurements and deviations.")),
    "evaluator": ("Fixed evaluator", ("A command, its metric and direction and the files it "
                                      "needs, with their sha256: what measures every "
                                      "candidate, protected from them.")),
    "comparison": ("Comparison", ("The baseline and every candidate with scores and spread, "
                                  "verified or not, and why each was kept or rejected.")),
    "milestones": ("Milestones", ("The approved scope in increments, each with its "
                                  "requirements and the evidence that verified it.")),
    "scores": ("Scores", ("Each version's score on each rubric criterion, with the evidence for "
                          "it.")),
    "latex-source": ("LaTeX sources", "Paper sources and bibliography for Haskap's offline compile."),
    "diagram-source": ("Diagram source", "Graphviz or Mermaid source with stable element ids."),
    "figure-source": ("Figure source", "A figure specification and its recorded run-output references."),
    "paper": ("Paper", "A PDF Haskap compiles offline with SyncTeX and numeric provenance."),
    "figure": ("Figure", "A vector figure Haskap renders from recorded outputs with point provenance."),
    "diagram": ("Diagram", "A vector diagram Haskap renders with a source element map."),
}

# What one blueprint's output of a shared artifact kind is called, and what it holds, where
# ARTIFACTS' words are not what it makes: a study's report is a report, not a sourced report
# (a later loop still takes it as its report input).
OUTPUT_NAMES: dict[tuple[str, str], tuple[str, str]] = {
    ("computational-research", "report"): (
        "Study report", ("Each research question answered and each hypothesis judged from the "
                         "recorded measurements, with the runs each answer rests on; failed runs "
                         "and negative results reported as such.")),
}


# Returns (name, description) of artifact as blueprint bid makes it (OUTPUT_NAMES, else
# ARTIFACTS).
def output_words(bid: str, artifact: str) -> tuple[str, str]:
    return OUTPUT_NAMES.get((bid, artifact)) or ARTIFACTS.get(artifact, (artifact, ""))


# Returns the name of artifact as blueprint bid makes it (output_words).
def output_name(bid: str, artifact: str) -> str:
    return output_words(bid, artifact)[0]


# Haskap's shared infrastructure, by engine step: never a blueprint's.
# ``workflows``: where it runs; ``when``: the blueprints that bring it in
# (empty: always in that workflow); ``consumes``: artifacts it reads.
GATES: dict[str, dict[str, Any]] = {
    "ticket": {"label": "Task checked", "workflows": ("build", "investigate", "loop"), "when": (),
               "does": "Validates the task and fixes its protected inputs before any agent "
                       "starts; every agent's tools refuse to change them.",
               "consumes": ()},
    "app": {"label": "Application started", "workflows": ("build", "investigate"),
            "when": ("browser-validation", "browser-screenshots"),
            "does": "Starts the application from its launch information and checks it is "
                    "ready; readiness is not a pass.",
            "consumes": ("candidate",)},
    "checks": {"label": "Tests on each candidate", "workflows": ("build",), "when": (),
               "does": "Runs the project's tests (and the acceptance tests, when written first) "
                       "on each candidate, in a copy no builder can reach.",
               "consumes": ("candidate", "acceptance-tests")},
    "deps": {"label": "Dependency check", "workflows": ("build",), "when": (),
             "does": "Assesses dependencies the selected change adds or updates.",
             "consumes": ("candidate",)},
    "gate": {"label": "Final checks", "workflows": ("build", "loop"), "when": (),
             "does": "The deterministic gate on the selected revision: tests, protected inputs, "
                     "scope, required checks and reviews.",
             "consumes": ("candidate", "verdict", "browser-results")},
    "approve": {"label": "Your approval", "workflows": ("build", "loop"), "when": (),
                "does": "Nothing is published until you approve the selected revision.",
                "consumes": ()},
    "report": {"label": "Report written", "workflows": ("investigate", "loop"), "when": (),
               "does": "Haskap writes the report from what the blueprints recorded.",
               "consumes": ("plan", "browser-results", "visual-findings")},
    "read": {"label": "You read the report", "workflows": ("investigate", "loop"), "when": (),
             "does": "Nothing is changed.", "consumes": ()},
}
# The roles Haskap's own gates bring to every change (conditional: each runs
# only in its case).
INFRA_ROLES = (("dependency-check", "conditional"), ("escalation", "conditional"))
IMPLEMENTATIONS = ("implement", "implement-delegated", "implement-collaborate", "implement-compete")
DEFAULT = ["prepare", "implement", "independent-review"]

# Returns: What loop outcome kind is called for blueprint bid (its
#   outcome_titles), else default (also when the blueprint cannot be loaded).
def outcome_title(bid: str, kind: str, default: str = "") -> str:
    try:
        return blueprints()[bid].outcome_titles.get(kind) or default
    except (KeyError, BlueprintError):
        return default


# A lead variant and the delegated blueprint it means.
LEAD_SWAP = {"prepare": ("research", "lead-researcher", "prepare-delegated"),
              "implement": ("builder", "lead-builder", "implement-delegated")}


# The blueprints that run only as an add-on part of a workflow and are never chosen on
# their own: part id -> the workflow it belongs to.
PARTS: dict[str, str] = {"prepare-delegated": "prepare",
                         "implement-delegated": "implement", "implement-collaborate": "implement",
                         "implement-compete": "implement", "test-design": "implement",
                         "browser-screenshots": "browser-validation"}
# A workflow's options. Each is a parameter the stack already has: an option with a
# lead runs the workflow's role as that lead with helpers (parameters.variants
# {role: lead}; the stack then holds its part in place of the workflow, sync_lead); an
# option without one adds its part to parameters.stack. A choices option instead selects
# exactly one representative part. rule: what the optional cards of the workflow's graph
# say; tag: their short name for the option. A choice's legacy ids select it for display
# only, preserving the earlier plan's actual blueprint.
OPTIONS: dict[str, tuple[dict, ...]] = {
    "prepare": ({"id": "helpers", "label": "Use helpers", "tag": "Use helpers",
                 "part": "prepare-delegated",
                 "lead": ("research", "lead-researcher"),
                 "rule": "Only with Use helpers: a Lead Researcher splits the preparation among "
                         "research helpers and answers for the plan."},),
    "implement": ({"id": "builders", "label": "How builders work", "tag": "Builder mode",
                   "choices": ({"id": "alone", "label": "Alone", "part": "implement"},
                               {"id": "team", "label": "As a team", "part": "implement-collaborate",
                                "legacy": ("implement-delegated",)},
                               {"id": "competing", "label": "Competing", "part": "implement-compete"}),
                   "rule": "How builders work: Alone uses one builder; As a team shares parts on "
                           "the board; Competing reviews two independent approaches."},
                  {"id": "tests_first", "label": "Write tests first", "tag": "Tests first",
                   "part": "test-design",
                   "rule": "Only with Write tests first: a test engineer writes the "
                           "acceptance tests before anything is built."}),
    "computational-research": (
        {"id": "illustrate", "label": "Make figures and diagrams", "tag": "Figures",
         "part": "illustrate",
         "rule": "Only with Make figures and diagrams: recorded outputs become provenance-linked "
                 "figures and method diagrams."},
        {"id": "paper", "label": "Write a paper", "tag": "Paper",
         "part": "author-paper",
         "rule": "Only with Write a paper: a local LaTeX template, offline compile "
                 "with SyncTeX, and every number traced to a recorded run."}),
    "browser-validation": ({"id": "screenshots", "label": "Check appearance", "tag": "Appearance",
                            "part": "browser-screenshots",
                            "rule": "Only with Check appearance: advisory findings at each screen "
                                    "size; they block nothing."},),
}
# Workflows Haskap no longer has, by id, with the sentence a saved plan or workflow that
# names one is refused with. Nothing maps one to another workflow.
REMOVED: dict[str, str] = {
    "visual-review": ("Visual assessment is no longer a workflow of its own: choose Test in a "
                      "browser with Check appearance."),
    "user-journey": "Haskap no longer has the Simulated user journey workflow.",
}


# Returns: The sentence a stack naming removed workflow bid is refused with (REMOVED);
#   "" for any other value.
def removed_sentence(bid: Any) -> str:
    return REMOVED.get(bid, "") if isinstance(bid, str) else ""


# Returns: The workflow blueprint bid is part of (PARTS; "" for Haskap's own part), else
#   bid itself.
def workflow_of(bid: str) -> str:
    return PARTS.get(bid, bid)


# Returns: True when bid represents its parent workflow as a lead or selected choice.
def _representative(wf: str, bid: str) -> bool:
    for o in OPTIONS.get(wf, ()):
        if o.get("part") == bid and o.get("lead"):
            return True
        for c in o.get("choices") or ():
            if bid == c["part"] or bid in (c.get("legacy") or ()):
                return True
    return False


# Returns: True when bid is a part a plan shows as no workflow of its own: an option's part
#   that adds steps (not a lead or choice, which stands for its workflow), or Haskap's
#   independent reviews.
def hidden_part(bid: Any) -> bool:
    wf = PARTS.get(bid) if isinstance(bid, str) else None
    return wf is not None and not _representative(wf, bid)


# Returns: The ids a person or Haskap chooses from: every blueprint but the
#   parts, in listing order.
def selectable() -> list[str]:
    return [x for x in blueprints() if x not in PARTS]


# Returns: The blueprint ids an option can select or add, excluding legacy display aliases.
def option_parts(option: dict) -> list[str]:
    return [c["part"] for c in option.get("choices") or ()] or [option["part"]]


# Returns: The representative part a choices option selects in ids, else its default part.
def selected_part(option: dict, ids) -> str:
    have = set(ids or ())
    choices = option.get("choices") or ()
    selected = next((c for c in choices if c["part"] in have
                     or set(c.get("legacy") or ()) & have), choices[0] if choices else option)
    return selected["part"]


# Returns: Workflow wf's options with their state in stack ids. A choices option also has
#   value, its selected choice, and earlier=True for a legacy blueprint or two-builder plan.
def options_of(wf: str, ids, *, builders: int = 1) -> list[dict]:
    have = set(ids or ())
    bps = blueprints()
    out = []
    for o in OPTIONS.get(wf, ()):
        choices = o.get("choices") or ()
        if not choices:
            out.append({**o, "lead": list(o["lead"]) if o.get("lead") else None,
                        "on": o["part"] in have,
                        "rank": bps[o["part"]].rank if o["part"] in bps else 0})
            continue
        selected = next((c for c in choices if c["part"] in have
                         or set(c.get("legacy") or ()) & have), choices[0])
        legacy = selected["part"] not in have and selected is not choices[0]
        two_builder_legacy = wf == "implement" and builders > 1 and selected is choices[0]
        if two_builder_legacy:
            selected = next(c for c in choices if c["id"] == "competing")
        out.append({**o, "lead": None, "part": selected["part"], "value": selected["id"],
                    "on": selected is not choices[0], "earlier": legacy or two_builder_legacy,
                    "rank": bps[selected["part"]].rank if selected["part"] in bps else 0,
                    "choices": [{**c, "on": c["id"] == selected["id"],
                                 "rank": bps[c["part"]].rank if c["part"] in bps else 0,
                                 "builders": bps[c["part"]].builders.get("default", 1)
                                 if c["part"] in bps else 1}
                                for c in choices]})
    return out


# Returns: ids with option opt of workflow wf turned on or off, or with a choices option's
#   named choice selected. A lead or choice swaps the workflow and its representative part;
#   another option adds its part in run order or removes it. Unknown options/choices change nothing.
def with_option(ids: list[str], wf: str, opt: str, on: bool | str) -> list[str]:
    o = next((x for x in OPTIONS.get(wf, ()) if x["id"] == opt), None)
    if o is None:
        return list(ids)
    if o.get("choices"):
        choice = next((c for c in o["choices"] if c["id"] == on), None)
        if choice is None:
            return list(ids)
        family = {wf, *(p for c in o["choices"]
                       for p in (c["part"], *(c.get("legacy") or ())))}
        return [choice["part"] if x in family else x for x in ids]
    part = o["part"]
    if o.get("lead"):
        frm, to = (wf, part) if on else (part, wf)
        return [to if x == frm else x for x in ids]
    out = [x for x in ids if x != part]
    if on:
        bps = blueprints()
        out.append(part)
        out.sort(key=lambda x: (bps[x].rank, bps[x].order) if x in bps else (99, 0))
    return out


# The blueprint library cannot be used; the message names the file.
class BlueprintError(ValueError):
    pass


# A blueprint's input or output: an artifact name, whether it is optional, and
# whether it is produced only in some cases.
class Port(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    artifact: str
    optional: bool = False
    # An output produced only in some cases (revision instructions).
    conditional: bool = False


# A helper a lead role delegates to: its profile, the minimum count, its
# responsibility, and the key a loop's states call it by.
class HelperRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    profile: str
    min: int = Field(default=1, ge=1, le=6)
    responsibility: str
    # The name a loop's states call this agent by (``loop.states.*.agent``).
    key: str = ""


# One role of a blueprint: its profile, the lead variant it runs as, its
# responsibility and helpers, whether it is conditional, the compiler revision
# it joins the team from (since), and its key and title in a loop.
class RoleSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    profile: str
    lead: str = ""
    responsibility: str
    helpers: tuple[HelperRef, ...] = ()
    conditional_why: str = ""
    # The compiler revision from which this role is part of the team (10 for
    # the Documentation role, added to released blueprints). A plan
    # approved under an earlier revision is compiled without it
    # (``in_team``); 0: always.
    since: int = Field(default=0, ge=0)
    # "conditional": Haskap runs it only in its case (``conditional_why``).
    part: Literal["required", "conditional"] = "required"
    # The name a loop's states call this agent by; two roles of one profile
    # (a critic and an interpreter, both Evaluators) are two agents with
    # separate conversations.
    key: str = ""
    # What it is called on the page when its key names a part (Critic).
    title: str = ""
    # Agent-setting parameters this workflow sets for the role; absent keys inherit.
    parameters: dict[str, str] = Field(default_factory=dict)


# A blueprint's delegation requirement: whether required, the minimum
# contributions, whether a builder's helper counts only once integrated, and
# whether it applies in the first round only.
class Delegation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    required: bool = True
    min_contributions: int = Field(default=1, ge=1, le=6)
    # A builder's helper counts once its change is integrated.
    integrated: bool = False
    # first: the requirement applies to a builder's first round only.
    rounds: Literal["first", "every"] = "first"


# One blueprint as loaded from YAML (frozen, unknown keys refused); its shape
# is checked by _shape().
class Blueprint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    version: int = Field(ge=1)
    order: int = 100
    name: str
    short: str = ""
    purpose: str
    useful_when: str = ""
    workflows: tuple[Literal["build", "investigate", "loop"], ...] = Field(min_length=1)
    # The engine steps of a build or report blueprint; a loop blueprint has
    # none (its ``loop`` is what runs).
    steps: tuple[str, ...] = ()
    inputs: tuple[Port, ...] = ()
    outputs: tuple[Port, ...] = ()
    roles: tuple[RoleSpec, ...] = Field(min_length=1)
    builders: dict[str, int] = Field(default_factory=dict)
    delegation: Delegation | None = None
    checks: tuple[str, ...] = ()
    completion: tuple[str, ...] = Field(min_length=1)
    revision: str = ""
    order_why: str = ""
    requires: tuple[tuple[str, ...], ...] = ()
    requires_why: str = ""
    excludes: tuple[str, ...] = ()
    excludes_why: str = ""
    sharing: tuple[tuple[str, str], ...] = ()
    # A loop workflow (harness.loop): the state machine Haskap runs, its
    # bounds and what `completed` means, in Haskap's closed vocabulary.
    loop: LoopSpec | None = None
    # What each outcome of the loop means for this work, in plain words.
    outcomes: dict[str, str] = Field(default_factory=dict)
    # The published ideas that informed it (ids in docs/catalogue.md's
    # sources: S4.a, S6.b ...), each with what was taken from it.
    informed_by: tuple[str, ...] = ()
    # Where it runs among the others of a stack (loop blueprints have no
    # engine steps to rank them by).
    phase_rank: int | None = None
    # What an outcome is called for this work, where the general word would
    # say less (Fix a bug's negative result is "Not reproduced"):
    # the graph's end card, the run header, Activity and the outcome line use
    # it (``outcome_title``). The outcome kind itself is unchanged.
    outcome_titles: dict[str, str] = Field(default_factory=dict)

    # Errors: Raises ValueError unless the id is lowercase letters, digits and
    #   hyphens (2 to 41 characters, starting with a letter).
    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not re.match(r"^[a-z][a-z0-9-]{1,40}$", v):
            raise ValueError("must be lowercase letters, digits and hyphens")
        return v

    # Returns: "<id>@<version>".
    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    # Returns: Where it runs among a stack's blueprints: phase_rank when set, else
    #   the lowest rank of its engine steps (99 without any).
    @property
    def rank(self) -> int:
        if self.phase_rank is not None:
            return self.phase_rank
        return min((_STEP_RANK.get(s, 99) for s in self.steps), default=99)

    # Checks the blueprint's shape: a build or report blueprint has steps and no
    # loop; a loop blueprint runs in the loop workflow only, has no steps, has a
    # phase_rank, a unique key for every role and helper its states name, and says
    # what each of its loop's ends means (and titles only outcomes it has).
    # Returns: self.
    # Errors: Raises ValueError otherwise.
    @model_validator(mode="after")
    def _shape(self) -> Blueprint:
        if self.loop is None:
            if not self.steps:
                raise ValueError("a build or report blueprint names its engine steps")
            if "loop" in self.workflows:
                raise ValueError("workflow loop needs a `loop` section")
            return self
        if self.workflows != ("loop",):
            raise ValueError("a blueprint with a `loop` runs in the loop workflow only")
        if self.steps:
            raise ValueError("a loop blueprint has no engine steps: its loop is what runs")
        if self.phase_rank is None:
            raise ValueError("a loop blueprint needs `phase_rank`")
        keys = list(self.agent_keys())
        if len(set(keys)) != len(keys) or not all(keys):
            raise ValueError("every role and helper of a loop blueprint needs its own `key`")
        bad = loop_spec.validate_agents(self.loop, set(keys))
        if bad:
            raise ValueError("; ".join(bad))
        unknown = set(self.outcomes) - set(loop_spec.OUTCOMES)
        if unknown:
            raise ValueError(f"outcomes: unknown kinds {sorted(unknown)}")
        ends = {st.outcome for st in self.loop.states.values() if st.action == "end"}
        if set(self.outcomes) != ends:
            raise ValueError("outcomes must say what each end of the loop means: "
                             f"{sorted(ends)}")
        if set(self.outcome_titles) - set(self.outcomes):
            raise ValueError("outcome_titles name only outcomes the loop has: "
                             f"{sorted(set(self.outcome_titles) - set(self.outcomes))}")
        return self

    # Returns: Each agent a loop's states can name: {key: {profile, lead,
    #   helper_of}}.
    def agent_keys(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.roles:
            out[r.key] = {"profile": r.profile, "lead": r.lead, "helper_of": ""}
            for h in r.helpers:
                out[h.key] = {"profile": h.profile, "lead": "", "helper_of": r.key}
        return out

    # Returns: The first role that runs as a lead, or None.
    @property
    def lead_role(self) -> RoleSpec | None:
        return next((r for r in self.roles if r.lead), None)

    # Returns: The SHA-256 of dump() as compact, key-sorted JSON.
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.dump(), sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()

    # Returns: Its definition as data, with the loop-era and later fields left out
    #   where unset, so blueprints released before them keep the sha256 their
    #   approved runs recorded.
    def dump(self) -> dict:
        data = self.model_dump(mode="json", by_alias=True)
        for k in ("loop", "outcomes", "informed_by", "phase_rank", "outcome_titles"):
            if data.get(k) in (None, {}, []):
                data.pop(k, None)
        for r in data.get("roles") or []:
            for k in ("key", "title", "since"):
                if not r.get(k):
                    r.pop(k, None)
            if r.get("part") == "required":
                r.pop("part", None)
            for h in r.get("helpers") or []:
                if not h.get("key"):
                    h.pop("key", None)
        return data


# Where each engine step runs, in execution order (both workflows).
_STEP_RANK = {"compare": 10, "research": 10, "test_design": 20, "rounds": 30, "build": 31,
              "document": 32, "app": 39,
              "acceptance": 40, "inspection": 41, "review": 50, "decide": 51}
_KNOWN_STEPS = frozenset(_STEP_RANK)

# ------------------------------------------------------------------ loading

BUILTIN = Path(__file__).resolve().parents[1] / "catalog" / "blueprints"
_CACHE: dict[tuple, dict[str, Blueprint]] = {}


# Returns: The blueprint directories: the built-in one, then blueprints/ under
#   each extra catalogue root.
def _roots() -> list[Path]:
    from harness import catalog as cat_mod

    return [BUILTIN, *(p / "blueprints" for p in cat_mod.search_path()[1:])]


# Loads every blueprint on the search path (cached by file paths and mtimes),
# checked against the catalogue (profiles, leads, helper profiles) and each
# other (requires and excludes name blueprints).
# Returns: {id: Blueprint} in listing order (order, then name).
# Errors: Raises BlueprintError naming every file and problem; CatalogError
#   through the catalogue.
def blueprints() -> dict[str, Blueprint]:
    files = [f for r in _roots() for f in sorted(r.glob("*.yaml"))]
    stamp = tuple((str(f), f.stat().st_mtime_ns) for f in files if f.exists())
    hit = _CACHE.get(stamp)
    if hit is not None:
        return hit
    from harness import catalog as cat_mod
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    out: dict[str, Blueprint] = {}
    problems: list[str] = []
    for f in files:
        try:
            b = Blueprint.model_validate(yaml.safe_load(f.read_text(encoding="utf-8")))
        except (OSError, yaml.YAMLError, ValidationError) as exc:
            problems.append(f"{f}: {exc}")
            continue
        if b.id != f.stem:
            problems.append(f"{f}: id {b.id!r} must match the file name")
        if b.id in out:
            problems.append(f"{f}: {b.id!r} is already a blueprint")
            continue
        for s in b.steps:
            if s not in _KNOWN_STEPS:
                problems.append(f"{f}: step {s!r} is not one the engine runs for a blueprint")
        for p in (*b.inputs, *b.outputs):
            if p.artifact not in ARTIFACTS:
                problems.append(f"{f}: artifact {p.artifact!r} is not known")
        for r in b.roles:
            if r.profile not in cat.profiles or cat.profiles[r.profile].availability != "team":
                problems.append(f"{f}: role {r.profile!r} is not a profile that takes part in runs")
            if r.lead and (r.lead not in cat.variants
                           or r.profile not in cat.variants[r.lead].variant_of):
                problems.append(f"{f}: lead {r.lead!r} is not a variant of {r.profile!r}")
            for h in r.helpers:
                d = ap.BY_ID.get(h.profile)
                if not r.lead or d is None or not d.helper:
                    problems.append(f"{f}: helper {h.profile!r} needs a lead and a helper profile")
        if b.delegation is not None and b.lead_role is None:
            problems.append(f"{f}: delegation needs a role with a lead")
        out[b.id] = b
    for b in out.values():
        for group in b.requires:
            problems += [f"{b.id}: requires {x!r}, which is not a blueprint"
                         for x in group if x not in out]
        problems += [f"{b.id}: excludes {x!r}, which is not a blueprint"
                     for x in b.excludes if x not in out]
    if problems:
        raise BlueprintError("the blueprint library cannot be used:\n  " + "\n  ".join(problems))
    ordered = dict(sorted(out.items(), key=lambda kv: (kv[1].order, kv[1].name)))
    _CACHE.clear()
    _CACHE[stamp] = ordered
    return ordered


# Returns: The blueprints with, for a person's agent steps (harness.workflow.composed),
#   the in-memory blueprint they stand for (composed.COMPONENT). Without steps:
#   blueprints().
# Errors: pydantic ValidationError for steps whose machine Haskap will not run.
def with_steps(steps: Any = None, stack: Any = None) -> dict[str, Blueprint]:
    from harness.workflow import composed

    bps = blueprints()
    if not isinstance(steps, list) or not steps:
        return bps
    return {**bps, composed.COMPONENT: composed.blueprint(
        steps, stack if isinstance(stack, list | tuple) else ())}


# Returns: The blueprint bid.
# Errors: Raises BlueprintError when there is none.
def blueprint(bid: str) -> Blueprint:
    try:
        return blueprints()[bid]
    except KeyError:
        raise BlueprintError(f"no blueprint {bid!r}") from None


# How the Workflows page groups and introduces the blueprints: presentation
# only, never part of a blueprint's definition or sha256.
LIBRARY = BUILTIN.parent / "library.yaml"


# Returns: The Workflows page's categories from catalog/library.yaml, in order:
#   [{id, title, blurb, workflows: [{id, summary, best_for, limits, differs}],
#   steps_workflows: [the same, for Haskap's workflows made agent by agent]}],
#   where limits is "" when not set and differs is {from, text} or None. An
#   entry is a blueprint or one of Haskap's workflows made agent by agent
#   (harness.workflow.builtin_workflows, such as Design a CAD part); workflows holds the
#   blueprints only. A category groups workflows for reading and limits nothing
#   about combining them.
# Errors: Raises BlueprintError for an unreadable file, a category without an
#   id, title or blurb, an entry that names no blueprint, names one twice, or
#   lacks its summary or best_for, and a differs that names no other blueprint
#   or has no text.
def library_categories(path: Path | None = None) -> list[dict]:
    f = path or LIBRARY
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise BlueprintError(f"{f}: {exc}") from None
    from harness.workflow import builtin_workflows

    known = blueprints()
    stepped = set(builtin_workflows.listing())
    problems: list[str] = []
    seen: set[str] = set()
    out = []
    for c in data.get("categories") or []:
        if not isinstance(c, dict) or not c.get("id") or not c.get("title") or not c.get("blurb"):
            problems.append(f"{f}: a category needs an id, a title and a blurb: {c!r}")
            continue
        rows, steps_rows = [], []
        for t in c.get("workflows") or []:
            tid = t.get("id") if isinstance(t, dict) else None
            differs = (t.get("differs") or None) if isinstance(t, dict) else None
            if tid not in known and tid not in stepped:
                problems.append(f"{f}: {tid!r} is not a blueprint")
            elif tid in PARTS:
                problems.append(f"{f}: {tid!r} is a part of a workflow, never listed")
            elif tid in seen:
                problems.append(f"{f}: {tid!r} is listed more than once")
            elif not t.get("summary") or not t.get("best_for"):
                problems.append(f"{f}: {tid!r} needs a summary and a best_for")
            elif differs is not None and (not isinstance(differs, dict)
                                          or differs.get("from") not in set(known) - {tid}
                                          or not differs.get("text")):
                problems.append(f"{f}: {tid!r} differs needs another blueprint and a text")
            else:
                seen.add(tid)
                (rows if tid in known else steps_rows).append({
                    "id": tid, "summary": str(t["summary"]).strip(),
                    "best_for": str(t["best_for"]).strip(),
                    "limits": str(t.get("limits") or "").strip(),
                    "differs": ({"from": differs["from"], "text": str(differs["text"]).strip()}
                                if differs else None)})
        out.append({"id": str(c["id"]), "title": str(c["title"]),
                    "blurb": str(c["blurb"]).strip(), "workflows": rows,
                    "steps_workflows": steps_rows})
    ids = [c["id"] for c in out]
    if len(set(ids)) != len(ids):
        problems.append(f"{f}: a category id is used more than once: {ids}")
    if problems:
        raise BlueprintError("the Workflows page categories cannot be used:\n  "
                             + "\n  ".join(problems))
    return out


# Returns: The loop blueprints whose output is a candidate (each is a change's
#   implementation).
def candidate_loops() -> set[str]:
    return {b.id for b in blueprints().values()
            if b.loop is not None and any(p.artifact == "candidate" for p in b.outputs)}


# ------------------------------------------------------------------ composing

# Returns: The blueprints' names joined with "or".
def _names(ids) -> str:
    bps = blueprints()
    names = [bps[x].name if x in bps else x for x in ids]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


# Returns: Artifact -> the first blueprint in kept that produces it.
def producers(kept: list[Blueprint]) -> dict[str, str]:
    out: dict[str, str] = {}
    for b in kept:
        for p in b.outputs:
            out.setdefault(p.artifact, b.id)
    return out


# Checks an ordered list of blueprint ids and compiles it into one workflow
# team: unknown ids, duplicates (noted, run once), exclusions, unmet requires,
# blueprints in the wrong workflow, loop pairs without a hand-off contract
# (handoff.refusal()), research before a loop without one, and inputs used
# before their producer are issues placed beside the blueprint concerned.
# Returns: A stack.Compiled in execution order (rank, then order), with wiring
#   and team when there are no issues.
def compose(ids: Any, steps: Any = None):
    from harness.workflow import artifacts
    from harness.workflow.stack import Compiled, Issue

    if not isinstance(ids, list | tuple) or not all(isinstance(x, str) for x in ids):
        return Compiled([], issues=[Issue(-1, "", "A stack is a list of blueprint ids.")],
                        format=FORMAT)
    try:
        bps = with_steps(steps, ids)
    except ValidationError as exc:
        return Compiled([], issues=[Issue(-1, "", f"The steps cannot run: {exc}")],
                        format=FORMAT)
    issues: list = []
    notes: list[str] = []
    seen: set[str] = set()
    kept: list[tuple[int, Blueprint]] = []
    for i, bid in enumerate(ids):
        if bid not in bps:
            issues.append(Issue(i, bid, removed_sentence(bid) or f"There is no workflow {bid!r}."))
            continue
        if bid in seen:
            notes.append(f"{bps[bid].name} was listed twice; it runs once.")
            continue
        seen.add(bid)
        kept.append((i, bps[bid]))
    present = {b.id for _, b in kept}
    if not kept and not issues:
        issues.append(Issue(-1, "", "Add at least one workflow."))
    for j, (i, b) in enumerate(kept):
        for _, earlier in kept[:j]:
            if earlier.id in b.excludes or b.id in earlier.excludes:
                why = b.excludes_why if earlier.id in b.excludes else earlier.excludes_why
                issues.append(Issue(i, b.id, f"Cannot be combined with {earlier.name}: {why}"))
                break
    # A loop that produces the candidate is the change's implementation: what
    # a review or tests written first need of one, it provides.
    makers = present & (candidate_loops() | {
        b.id for _, b in kept if b.loop is not None
        and any(p.artifact == "candidate" for p in b.outputs)})
    satisfied = present | (set(IMPLEMENTATIONS) if makers else set())
    for i, b in kept:
        for group in b.requires:
            if not satisfied & set(group):
                issues.append(Issue(i, b.id, f"Needs {_names(group)}: {b.requires_why}"))
                break
    workflow = ("loop" if any(b.loop is not None for _, b in kept) else
                "build" if present & set(IMPLEMENTATIONS) else "investigate" if kept else "")
    handoffs = workflow == "loop"
    if workflow == "loop":
        # Loops in one new run: each later loop must take what the
        # loop before it makes, through a hand-off contract
        # (harness.loop.handoff.CONTRACTS); the engine starts it from that
        # actual artifact. A pair with no contract is refused with why. A
        # resume keeps the plan it was approved with.
        loops = sorted(((i, b) for i, b in kept if b.loop is not None),
                       key=lambda x: (x[1].rank, x[1].order))
        said = {x.index for x in issues}
        for (_, a), (i, b) in itertools.pairwise(loops):
            why = handoff.refusal(a, b)
            if why and not said & {j for j, _ in loops}:
                issues.append(Issue(i, b.id, why))
                said.add(i)
    if workflow == "loop":
        first_loop = next((b for b in sorted((b for _, b in kept if b.loop is not None),
                                             key=lambda b: (b.rank, b.order))), None)
        for i, b in kept:
            if b.loop is None and b.id in ("prepare", "prepare-delegated") \
                    and not any(x.index == i for x in issues):
                if handoffs and b.id in handoff.RESEARCH_PHASES:
                    # Its plan is handed to the first loop when a contract
                    # carries it (Build in milestones's milestone plan); a
                    # delegated one only once its delegation condition is met.
                    why = handoff.research_refusal(b, first_loop)
                    if why:
                        issues.append(Issue(i, b.id, why))
                    continue
                # Its research and plan run before a build round, which a loop
                # does not have: approved, it would never run.
                issues.append(Issue(i, b.id, (
                    "Does not run in a loop: a loop plans and researches in its own states. "
                    "Remove it, or use the build workflow.")))
                continue
            if b.loop is None and not any(x.index == i for x in issues) \
                    and not ("build" in b.workflows and makers):
                issues.append(Issue(i, b.id, (
                    "Runs only in a report (it changes nothing and checks no candidate)."
                    if b.workflows == ("investigate",) else
                    "Runs with a change: add " + _names(sorted(candidate_loops())) + ".")))
    elif workflow:
        for i, b in kept:
            if workflow not in b.workflows and not any(x.index == i for x in issues):
                issues.append(Issue(i, b.id, (
                    "Runs only in a report (it changes nothing and checks no candidate)."
                    if b.workflows == ("investigate",) else
                    "Runs only in a change: add Build.")))
    # Order: a blueprint that uses an artifact runs after the one producing it.
    made = producers([b for _, b in kept])
    pos = {b.id: j for j, (_, b) in enumerate(kept)}
    for j, (i, b) in enumerate(kept):
        for p in b.inputs:
            src = made.get(p.artifact)
            if src and src != b.id and pos[src] > j and p.artifact != "revision":
                issues.append(Issue(i, b.id, (
                    f"Must come after {bps[src].name}: it uses its "
                    f"{ARTIFACTS[p.artifact][0].lower()}.")))
                break
    from harness.workflow.stack import Compiled

    order = [b for _, b in sorted(kept, key=lambda x: (x[1].rank, x[1].order))]
    if [b.id for b in order] != [b.id for _, b in kept] and not issues:
        notes.append("They run in the order their work depends on: "
                     + " → ".join(b.short or b.name for b in order) + ".")
    out = Compiled([b.id for b in order], workflow=workflow, issues=issues, notes=notes,
                   format=FORMAT)
    if issues:
        return out
    out.wiring = wiring(order, workflow)
    shared = _shared(order, workflow)
    notes += shared
    # Shared code reviewers are required only where an artifact kind declares code review.
    out.team = _team(order, workflow, notes,
                     cad=bool(steps) and not artifacts.code_review_required(steps))
    return out


# Returns: Each artifact in the plan: its producer and every later blueprint
#   and Haskap gate that consumes it, plus optional inputs no blueprint
#   provides (the current application in a report, task inputs, or marked
#   absent).
def wiring(order: list[Blueprint], workflow: str) -> list[dict]:
    made = producers(order)
    out = []
    for art, src in made.items():
        to = [b.id for b in order if b.id != src and any(p.artifact == art for p in b.inputs)]
        gates = [g for g, gd in GATES.items() if workflow in gd["workflows"]
                 and art in gd["consumes"] and (not gd["when"] or set(gd["when"]) & {
                     b.id for b in order})]
        conditional = any(p.artifact == art and p.conditional
                          for b in order if b.id == src for p in b.outputs)
        out.append({"artifact": art, "name": ARTIFACTS[art][0], "from": src, "to": to,
                    "gates": gates, "conditional": conditional})
    # What no blueprint provides and a blueprint would use: said, never
    # invented. In a report the application checked is the current one,
    # started by Haskap from the base revision.
    for b in order:
        for p in b.inputs:
            if p.artifact in made or p.artifact == "task" or not p.optional:
                continue
            if p.artifact == "candidate" and workflow == "investigate":
                out.append({"artifact": "candidate", "name": "Current application",
                            "from": "", "from_gate": "app", "to": [b.id], "gates": [],
                            "conditional": False})
                continue
            if p.artifact in TICKET_INPUTS:
                out.append({"artifact": p.artifact, "name": ARTIFACTS[p.artifact][0],
                            "from": "", "from_ticket": True, "to": [b.id], "gates": [],
                            "conditional": False})
                continue
            out.append({"artifact": p.artifact, "name": ARTIFACTS[p.artifact][0], "from": "",
                        "to": [b.id], "gates": [], "conditional": False, "absent": True})
    return out


# Returns: Notes on what this plan counts once (one application start, one
#   test step) and which review perspectives keep separate verdicts.
def _shared(order: list[Blueprint], workflow: str) -> list[str]:
    ids = {b.id for b in order}
    out = []
    users = [b.name for b in order if "app" in b.steps]
    if len(users) > 1:
        out.append(f"{' and '.join(users)} share one application start.")
    if workflow == "build" and "test-design" in ids:
        out.append("The acceptance tests run inside Haskap's tests on each candidate: one test "
                   "step, not two.")
    delegated = [b.name for b in order if b.delegation is not None and b.delegation.required]
    if delegated:
        out.append(" and ".join(delegated) + (" require" if len(delegated) > 1 else " requires")
                   + " the lead's helpers to contribute: delegation is on for this run, and "
                   "Haskap checks the contributions.")
    persp = [x for x, on in (("security review", "independent-review" in ids),
                             ("design review", "independent-review" in ids),
                             ("browser acceptance", "browser-validation" in ids),
                             ("the advisory appearance check", "browser-screenshots" in ids))
             if on]
    if len(persp) > 2:
        out.append("Separate verdicts are kept for " + ", ".join(persp[:-1]) + " and "
                   + persp[-1] + "; none stands in for another.")
    return out


# The roles a later revision added (``RoleSpec.since``) that the team being
# compiled holds, when its parameters hold a team at all (``recorded_team``);
# None: no team yet (a new setup being built). Set by ``stack.workflow_team`` and
# ``stack.plan`` around the compile, so a saved or approved team is compiled
# as it was recorded wherever it is read (a resume, the run itself, its
# pages): one saved before the role has no agent for it and is compiled
# without it; one that has it keeps it.
RECORDED_TEAM: __import__("contextvars").ContextVar = \
    __import__("contextvars").ContextVar("haskap_blueprint_recorded_team", default=None)


# Returns: True when a blueprint role is part of the team of the plan being
#   compiled: always without since; with since, when the recorded team holds
#   it (RECORDED_TEAM), or with no team recorded, when this compiler revision
#   is that one or later.
def in_team(r: RoleSpec) -> bool:
    if not r.since:
        return True
    team = RECORDED_TEAM.get()
    if team is not None:
        return r.profile in team
    return r.since <= COMPILER


# Returns: The profiles of every blueprint role that has a since revision.
def _later_profiles() -> set[str]:
    return {r.profile for b in blueprints().values() for r in b.roles if r.since}


# Returns: The since roles a team's parameters hold (as an agent's profile or
#   id, or a model slot), or None for parameters with no team yet.
def recorded_team(params: Any) -> frozenset[str] | None:
    if not isinstance(params, dict):
        return None
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    models = params.get("models") if isinstance(params.get("models"), dict) else {}
    if not agents and not models:
        return None
    have = {a.get("profile") for a in agents.values() if isinstance(a, dict)} | set(agents) \
        | set(models)
    return frozenset(x for x in _later_profiles() if x in have)


# Returns: The since roles a team's parameters do not hold (a team saved or
#   approved before them); empty for parameters with no team yet.
def later_roles_absent(params: Any) -> frozenset[str]:
    team = recorded_team(params)
    return frozenset() if team is None else frozenset(_later_profiles() - team)


# Builds the workflow team the blueprints make: every role once (noting
# duplicates), with Haskap's own conditional roles for a change, the sharing
# the blueprints allow, the builder counts of the implementation, and leads as
# variants.
# Returns: The catalog.WorkflowTeam.
# Errors: Raises stack.StackError when catalog.workflow_team_problems() finds
#   any.
def _team(order: list[Blueprint], workflow: str, notes: list[str], cad: bool = False):
    from harness import catalog as cat_mod
    from harness.workflow.stack import STACK_ID, StackError

    cat = cat_mod.catalog()
    members: dict[str, Any] = {}
    brought: dict[str, str] = {}
    for b in order:
        for r in b.roles:
            if not in_team(r):
                continue
            if r.profile in members:
                if brought[r.profile] != b.name:
                    notes.append(f"{cat.profile(r.profile).name} is already in the team through "
                                 f"{brought[r.profile]}; it runs once.")
                continue
            members[r.profile] = cat_mod.Member(profile=r.profile, part=r.part,
                                                parameters=dict(r.parameters))
            brought[r.profile] = b.name
    makes = any(p.artifact == "candidate" for b in order for p in b.outputs)
    if workflow == "build" or (workflow == "loop" and makes):
        for pid, part in INFRA_ROLES:
            members.setdefault(pid, cat_mod.Member(profile=pid, part=part))
    ids = set(members)
    sharing = sorted({tuple(p) for b in order for p in b.sharing if set(p) <= ids})
    impl = next((b for b in order if b.id in IMPLEMENTATIONS or b.builders), None)
    builders = dict(impl.builders) if impl and impl.builders else {"default": 1, "min": 1,
                                                                    "max": 1}
    leads = {r.profile: r.lead for b in order for r in b.roles if r.lead}
    t = cat_mod.WorkflowTeam(
        id=STACK_ID, version=1, name="Stack: " + ", ".join(b.name for b in order),
        summary="; ".join(b.purpose for b in order)[:2000], useful_when="",
        workflow=workflow, members=tuple(members.values()),
        builders=builders, sharing=tuple(sharing), meta="", order=0, variants=leads,
        outputs=(tuple(sorted({p.artifact for b in order for p in b.outputs}))
                 if workflow == "loop" else ()))
    problems = cat_mod.workflow_team_problems(t, cat.profiles, cat.variants)
    if cad:
        # A CAD candidate is reviewed by its CAD Reviewer, not the code independent reviewers.
        problems = [p for p in problems if "independent reviewers" not in p]
    if problems:
        raise StackError("; ".join(problems))
    return t


# ------------------------------------------------------------------ the plan

# Returns: The blueprints among ids whose steps include step_id.
def owners(step_id: str, ids) -> list[str]:
    bps = blueprints()
    return [x for x in ids if x in bps and step_id in bps[x].steps]


# Returns: The compiled plan a definition records for a stack's derived,
#   checked parameters: format and compiler revision, components with
#   versions and sha256s, steps with the blueprints they come from (none:
#   Haskap's) and conditions, slots, the agents' hierarchy and chains,
#   builders, rounds, variants, notes, blueprint summaries, artifact wiring,
#   Haskap's gates, required delegation, and for a loop stack its phases (and a
#   composed plan's run bounds).
def plan(params: dict, steps: list[dict], slots: list[dict], compiled) -> dict:
    from harness import catalog as cat_mod
    from harness.workflow import agents as agents_mod
    from harness.workflow.stack import _conditions

    t = compiled.team
    cat = cat_mod.catalog()
    bps = with_steps(params.get("steps"), params.get("stack"))
    ids = compiled.components
    profiles = [cat.profile(m.profile) for m in t.members]
    n = int(params.get("builders") or 0) if t.workflow == "build" else 0
    when = _conditions(t, profiles, n)
    of_profile = {r.profile: x for x in ids for r in bps[x].roles}
    plan_steps = []
    for s in steps:
        own = owners(s["id"], ids)
        if s["id"] == "app":
            own = []                      # shared: Haskap's, for the blueprints that use it
        plan_steps.append({**s, "components": own, "when": when.get(s["id"], ""),
                           "haskap": not own})
    plan_slots = []
    for s in slots:
        base = str(s.get("variant_of") or s.get("profile") or "").split("@")[0]
        member = next((m for m in t.members if m.profile == base), None)
        plan_slots.append({"id": s["id"], "role": s["role"],
                           "profile": str(s.get("profile") or "").split("@")[0],
                           "component": of_profile.get(base, ""),
                           "conditional": bool(member and member.part == "conditional")
                           or s["role"] == "synthesizer"})
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    hierarchy = {aid: {"profile": a.get("profile"), "parent": a.get("parent"),
                       "chain": [{"route": e.get("route"), "model": e.get("model")}
                                 for e in agents_mod.chain_of(a)]}
                 for aid, a in sorted(agents.items()) if isinstance(a, dict)}
    present = {s["id"] for s in steps}
    return {
        "format": FORMAT,
        "compiler": COMPILER,
        "workflow": t.workflow,
        "components": [{"id": x, "version": bps[x].version, "sha256": bps[x].sha256()}
                       for x in ids],
        "steps": plan_steps, "slots": plan_slots, "agents": hierarchy,
        "builders": n, "max_rounds": params.get("max_rounds"),
        "variants": dict(sorted((params.get("variants") or {}).items())),
        "merged": list(compiled.notes),
        "blueprints": [_summary(bps[x]) for x in ids],
        "wiring": list(compiled.wiring or []),
        "gates": [{"step": g, "label": gd["label"], "does": gd["does"]}
                  for g, gd in GATES.items() if g in present],
        "delegation_required": required_delegation(ids),
        **({"phases": phases(ids, params, plan_slots)} if t.workflow == "loop" else {}),
        **({"run_bounds": _run_bounds(ids, params)}
           if t.workflow == "loop" and composition([bps[x] for x in ids if x in bps]) else {}),
    }


# Returns: The whole run's bounds of a composed loop plan
#   (handoff.run_bounds()), each loop's bounds lowered by loop_bounds.
def _run_bounds(ids, params: dict) -> dict:
    bps = with_steps(params.get("steps"), params.get("stack"))
    asked = params.get("loop_bounds") if isinstance(params.get("loop_bounds"), dict) else {}
    each = []
    for x in ids:
        b = bps.get(x)
        if b is None or b.loop is None:
            continue
        mine = asked.get(x) if isinstance(asked.get(x), dict) else {}
        each.append(b.loop.bounds.lowered(**{k: v for k, v in mine.items() if isinstance(v, int)
                                             and not isinstance(v, bool)}).model_dump())
    return handoff.run_bounds(each, loop_spec.HARD_MAX)


# The blueprints a loop stack runs inside its loops' `judge` (each candidate's
# browser checks and reviews), rather than as a phase of their own.
SERVICES = ("browser-validation", "browser-screenshots", "independent-review")


# Returns: A loop stack's phases in execution order, as its plan records them:
#   each blueprint with its sha256, what it consumes and from whom (an earlier
#   phase or the task), what it produces, and for a loop its state machine,
#   bounds (lowered by loop_bounds), success guards, roles with their team
#   slots, outcomes and, in a composed plan, its hand-off and whether its
#   verdict is the run's final one. The engine runs these and only these.
def phases(ids, params: dict, slots: list[dict]) -> list[dict]:
    from harness.workflow import composed, resolve

    bps = with_steps(params.get("steps"), params.get("stack"))
    order = [bps[x] for x in ids if x in bps]
    made = producers(order)
    asked = params.get("loop_bounds") if isinstance(params.get("loop_bounds"), dict) else {}
    out = []
    links = composition(order)
    for b in order:
        consumes = {}
        for p in b.inputs:
            src = made.get(p.artifact)
            if p.artifact == "task":
                continue
            if src and src != b.id:
                consumes[p.artifact] = src
            elif p.artifact in TICKET_INPUTS:
                consumes[p.artifact] = "ticket"
        entry: dict[str, Any] = {"blueprint": b.id, "sha256": b.sha256(), "consumes": consumes,
                                 "produces": [p.artifact for p in b.outputs]}
        if b.loop is None:
            entry.update(kind="service" if b.id in SERVICES else "phase", steps=list(b.steps))
            if links is not None and b.id in handoff.RESEARCH_PHASES:
                # Run once by Haskap before the loops; its plan is handed on.
                entry["hands"] = [p.artifact for p in b.outputs]
        else:
            mine = asked.get(b.id) if isinstance(asked.get(b.id), dict) else {}
            bounds = b.loop.bounds.lowered(**{k: v for k, v in mine.items()
                                              if isinstance(v, int) and not isinstance(v, bool)})
            keys = b.agent_keys()
            later = {r.key for r in b.roles if not in_team(r)}
            roles = []
            if b.id == composed.COMPONENT:
                # A person's steps: each step's agent in its own slot, and the
                # step table the engine checks their outputs against.
                keys = {}
                roles = composed.phase_roles(composed.steps_of(params))
                entry["steps"] = composed.step_table(composed.steps_of(params))
            for key, a in keys.items():
                if key in later:
                    continue
                role = _profile_role(a["profile"])
                if a["helper_of"]:
                    # Admitted by Haskap under its lead's slot, through the
                    # run's delegation tree.
                    under = keys[a["helper_of"]]
                    roles.append({"key": key, "profile": a["profile"], "role": "helper",
                                  "helper_of": a["helper_of"],
                                  "under": [s["id"] for s in slots if s["profile"] in (
                                      under["profile"], under["lead"])]})
                    continue
                mine_slots = [s["id"] for s in slots
                              if s["id"] in resolve.ROLE_SLOTS.get(role, ())]
                if role == "builder" and not b.builders:
                    # One builder works this loop; parallel builders are a
                    # blueprint's own declaration (Improve a measured result).
                    mine_slots = mine_slots[:1]
                roles.append({"key": key, "profile": a["profile"], "role": role,
                              "lead": a["lead"], "slots": mine_slots,
                              **({"builders": len(mine_slots)} if role == "builder" else {})})
            entry.update(kind="loop", name=b.name, loop=b.loop.model_dump(mode="json", by_alias=True),
                         loop_sha256=b.loop.sha256(), bounds=bounds.model_dump(),
                         success=list(b.loop.success), roles=roles,
                         outcomes=dict(b.outcomes))
            if links is not None:
                # A composed plan (revision 11): what this loop is handed and by
                # whom, whether its verdict is the run's final one (the shared
                # reviews, browser checks and gate run there only), and the
                # task inputs it scores or measures with.
                entry.update(handoff=links["handoff"].get(b.id, {}),
                             final=b.id == links["final"],
                             ticket_inputs=list(TICKET_USES.get(b.id, ())))
        out.append(entry)
    return out


# The task sections each loop scores or measures with: in a composed plan a
# loop uses only its own (the first loop of a refinement stack is never held
# to the rubric, nor a refinement to an evaluator).
TICKET_USES = {"quality-refinement": ("rubric",), "measured-optimization": ("evaluator",)}


# Returns: The hand-offs of a composed plan (several loops, or Research and
#   preparation before a loop): {handoff: {loop id: {from, artifacts,
#   continue_on, keeps?}}, final: the last loop}; None for any other plan.
def composition(order: list[Blueprint]) -> dict | None:
    loops = [b for b in order if b.loop is not None]
    research = [b for b in order if b.loop is None and b.id in handoff.RESEARCH_PHASES]
    if not loops or (len(loops) < 2 and not research):
        return None
    out: dict[str, Any] = {"handoff": {}, "final": loops[-1].id}
    prev = research[0] if research else None
    for b in loops:
        if prev is not None:
            arts = handoff.carried(prev, b)
            if arts:
                out["handoff"][b.id] = {"from": prev.id, "artifacts": arts,
                                        "continue_on": list(handoff.CONTINUE_ON),
                                        # What it keeps of the upstream's checks
                                        # (revision 12: the fixed evaluator).
                                        **({"keeps": handoff.keeps(prev.id, b.id)}
                                           if handoff.keeps(prev.id, b.id) else {})}
        prev = b
    return out


# Returns: The engine role of a catalogue profile, or "" when unknown.
def _profile_role(pid: str) -> str:
    from harness import catalog as cat_mod

    try:
        return cat_mod.catalog().profile(pid).role
    except Exception:  # noqa: BLE001 - an unknown profile has no slot
        return ""


# Returns: A blueprint's id, name, inputs, outputs, roles with their helpers,
#   delegation and completion, as a dict.
def _summary(b: Blueprint) -> dict:
    return {"id": b.id, "name": b.name,
            "inputs": [p.model_dump() for p in b.inputs],
            "outputs": [p.model_dump() for p in b.outputs],
            "roles": [{"profile": r.profile, "lead": r.lead,
                       "helpers": [{"profile": h.profile, "min": h.min} for h in r.helpers]}
                      for r in b.roles],
            "delegation": b.delegation.model_dump() if b.delegation else None,
            "completion": list(b.completion)}


# The engine role a lead's slot runs as, and the stage it delegates in.
_LEAD_STAGE = {"research": ("rnd_compare", "compare"), "builder": ("builder", "build")}


# Returns: Engine role -> the delegation a blueprint in ids requires of its
#   lead: {blueprint, name, stage, min, integrated, rounds, helpers, nested}.
def required_delegation(ids) -> dict[str, dict]:
    bps = blueprints()
    out: dict[str, dict] = {}
    for x in ids:
        b = bps.get(x)
        if b is None or b.delegation is None or not b.delegation.required:
            continue
        r = b.lead_role
        role, stage = _LEAD_STAGE.get(r.profile, (r.profile, ""))
        out[role] = {"blueprint": b.id, "name": b.name, "stage": stage,
                     "min": b.delegation.min_contributions,
                     "integrated": b.delegation.integrated, "rounds": b.delegation.rounds,
                     "helpers": [h.profile for h in r.helpers],
                     # Every lead declared under this one is held to it too
                     # (an older plan's has no key).
                     "nested": True}
    return out


# ------------------------------------------------------------------ checks of a team

# Returns: What a blueprint stack's team must have that its parameters lack,
#   as definition Problems: loop_bounds problems; delegation on (with at least
#   one helper and one level) for a delegated blueprint or a loop with
#   helpers; each required helper under the lead with a model; a helper with a
#   model under every lead nested below it; and a plan for two builders.
def problems(params: dict) -> list:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents as agents_mod
    from harness.workflow.definition import Problem

    ids = params.get("stack") if isinstance(params.get("stack"), list) else []
    try:
        bps = with_steps(params.get("steps"), params.get("stack"))
    except ValidationError:
        bps = blueprints()               # the steps' own problem is said by compose
    kept = [bps[x] for x in ids if x in bps]
    out = []
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else None
    deleg = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    out += _bounds_problems(params, kept)
    for b in kept:
        r = b.lead_role
        if r is None or not (b.delegation is not None and b.delegation.required
                             or b.loop is not None and r.helpers):
            continue
        if not deleg.get("enabled") or int(deleg.get("max_children") or 0) < 1 \
                or int(deleg.get("max_depth") or 0) < 1:
            out.append(Problem("parameters.delegation", (
                f"{b.name} delegates to helpers: delegation must be on, with at least one "
                "helper and one level allowed.")))
        if agents is None:
            continue
        # The lead's slots: its lead variant's, or a custom agent's in its place
        # (workflow.agents.lead_slots), which is held to the same requirement.
        bases = {}
        with contextlib.suppress(Exception):
            from harness.workflow import v4

            bases = {x.id: x.profile for x in v4.slots_of(params)}
        slots = [aid for aid in agents_mod.lead_slots(params)
                 if (agents.get(aid) or {}).get("profile") == r.lead
                 or bases.get(aid) == r.profile]
        for sid in slots:
            # A lead under this lead must delegate too (blueprint_run): it needs
            # a helper of its own with a model, at any depth.
            todo = list(agents_mod.children_of(agents, sid))
            while todo:
                kid = todo.pop(0)
                kd = ap.BY_ID.get(str((agents.get(kid) or {}).get("profile") or ""))
                if kd is None or not kd.lead:
                    continue
                todo += agents_mod.children_of(agents, kid)
                if not [k for k in agents_mod.children_of(agents, kid)
                        if agents_mod.chain_of(agents.get(k))]:
                    helper = kd.children[0] if kd.children else ""
                    out.append(Problem(
                        f"parameters.agents.{kid}",
                        f"{agents_mod.label_of(params, kid)} leads under "
                        f"{agents_mod.label_of(params, sid)} in {b.name}, so it must delegate "
                        "too: add a helper with a model under it, or remove it.",
                        code="not_configured",
                        anchor=agents_mod.anchor(helper) if helper else ""))
            for h in r.helpers:
                kids = [k for k in agents_mod.children_of(agents, sid)
                        if (agents.get(k) or {}).get("profile") == h.profile]
                usable = [k for k in kids if agents_mod.chain_of(agents[k])]
                if len(usable) < h.min:
                    name = ap.BY_ID[h.profile].name if h.profile in ap.BY_ID else h.profile
                    out.append(Problem(
                        f"parameters.agents.{sid}",
                        f"{b.name} requires a {name} under {agents_mod.label_of(params, sid)} "
                        f"with a model: its helpers' work is part of this workflow. Choose a "
                        f"model for {name}.",
                        code="not_configured", anchor=agents_mod.anchor(h.profile)))
    if any(b.id in IMPLEMENTATIONS for b in kept) and int(params.get("builders") or 1) > 1 \
            and not any("plan" in [p.artifact for p in b.outputs] for b in kept):
        out.append(Problem("parameters.builders", (
            "Two builders each build a different approach of the plan: add Research and "
            "preparation, or use one builder.")))
    return out


# Returns: Problems with parameters.loop_bounds ({blueprint id: {bound:
#   value}} for the stack's loops): a value may only lower a loop's own bound
#   (1 up to it); model_escalation is not settable.
def _bounds_problems(params: dict, kept: list[Blueprint]) -> list:
    from harness.workflow.definition import Problem

    asked = params.get("loop_bounds")
    if asked is None:
        return []
    if not isinstance(asked, dict):
        return [Problem("parameters.loop_bounds", "must be an object of blueprint ids")]
    loops = {b.id: b for b in kept if b.loop is not None}
    out = []
    for bid, vals in asked.items():
        if bid not in loops:
            out.append(Problem(f"parameters.loop_bounds.{bid}",
                               "not a loop workflow of this stack"))
            continue
        if not isinstance(vals, dict):
            out.append(Problem(f"parameters.loop_bounds.{bid}", "must be an object of bounds"))
            continue
        have = loops[bid].loop.bounds.model_dump()
        for k, v in vals.items():
            if k not in have or k == "model_escalation":
                out.append(Problem(f"parameters.loop_bounds.{bid}.{k}", "not a bound"))
            elif not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= have[k]):
                out.append(Problem(f"parameters.loop_bounds.{bid}.{k}",
                                   f"must be a whole number from 1 to {have[k]}, the "
                                   f"workflow's own bound"))
    return out


# Returns: What the Evaluator's model must do for this rubric: tool_calls, and
#   vision when the rubric judges an interface from screenshots (artifact ui).
def evaluator_needs(rubric: dict) -> tuple[str, ...]:
    return (("tool_calls", "vision") if str((rubric or {}).get("artifact") or "") == "ui"
            else ("tool_calls",))


# What a loop may take from the task rather than from an earlier workflow:
# the fixed evaluator (``## Evaluator``) Improve a measured result measures with.
TICKET_INPUTS = ("evaluator",)


# Returns: What the task must hold for this stack, in plain words: an Improve a
#   measured result without an upstream evaluator needs the task's ## Evaluator;
#   a Refine against a rubric needs a ## Rubric.
def ticket_problems(ids, ticket) -> list[str]:
    bps = blueprints()
    present = [x for x in ids if x in bps]
    made = producers([bps[x] for x in present])
    out = []
    if "measured-optimization" in present and "evaluator" not in made \
            and getattr(ticket, "evaluator", None) is None:
        out.append("Improve a measured result needs a fixed evaluator: add an `## Evaluator` "
                   "section to the task (its command, metric and direction, with its files "
                   "among the protected inputs).")
    if "quality-refinement" in present and not getattr(ticket, "rubric", ""):
        out.append("Refine against a rubric scores against a rubric: add a `## Rubric` section to "
                   "the task naming the rubric file, which must be a protected input.")
    return out


# ------------------------------------------------------------------ hierarchy sync

# Returns: The parameters with the research and implementation blueprints
#   matched to who leads (the delegated blueprint when the slot runs as its
#   lead, else the plain one); params unchanged when nothing changes or the
#   stack is not a list of ids.
def sync_lead(params: dict) -> dict:
    ids = params.get("stack")
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        return params                   # not a stack of ids: ``problems`` says so
    variants = params.get("variants") or {}
    out = list(ids)
    for plain, (base, lead, delegated) in LEAD_SWAP.items():
        want = delegated if variants.get(base) == lead else plain
        out = [want if x in (plain, delegated) else x for x in out]
    return params if out == ids else {**params, "stack": out}


# Returns: A copy of params with delegation.enabled true when the stack's
#   workflow requires delegation (or a loop fans out to helpers); params as
#   given otherwise. Limits a person set are kept.
def sync_delegation(params: dict) -> dict:
    ids = params.get("stack") if isinstance(params, dict) else None
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        return params                   # not a stack of ids: ``problems`` says so
    try:
        if not required_delegation(ids) and not loop_helpers(ids):
            return params
    except BlueprintError:
        return params
    deleg = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    if deleg.get("enabled") is True:
        return params
    return {**params, "delegation": {**deleg, "enabled": True}}


# Returns: The loop blueprints of ids whose states fan out to helpers.
def loop_helpers(ids) -> list[str]:
    bps = blueprints()
    return [x for x in ids if x in bps and bps[x].loop is not None
            and any(st.action == "fanout" for st in bps[x].loop.states.values())]


# Returns: ids with each plain blueprint whose role variants makes a lead
#   replaced by its delegated blueprint (never the other way).
def with_leads(ids: list[str], variants: dict | None) -> list[str]:
    variants = variants or {}
    out = list(ids)
    for plain, (base, lead, delegated) in LEAD_SWAP.items():
        if variants.get(base) == lead:
            out = [delegated if x == plain else x for x in out]
    return out


# ------------------------------------------------------------------ for the planner and pages

# Makes a proposed stack valid for Haskap and pages: drops unknown
# ids, merges duplicates, drops conflicts and loops that cannot hand on to the
# kept chain, adds what a blueprint requires, drops what does not run in the
# resulting kind of plan, falls back to DEFAULT when nothing is left, and puts
# the result in execution order.
# Returns: (the ids, one note per change).
def repair(ids: list[str]) -> tuple[list[str], list[str]]:
    bps = blueprints()
    notes: list[str] = []
    out: list[str] = []
    for x in ids:
        if x in REMOVED:
            notes.append(removed_sentence(x)[:1].lower() + removed_sentence(x)[1:].rstrip(".")
                         + "; it was left out")
        elif x not in bps:
            notes.append(f"the workflow {x!r} does not exist and was left out")
        elif x in out:
            notes.append(f"{bps[x].name} was listed twice; it runs once")
        else:
            out.append(x)
    kept: list[str] = []
    for x in out:
        clash = next((k for k in kept if x in bps[k].excludes or k in bps[x].excludes), None)
        if clash:
            notes.append(f"{bps[x].name} was left out: it cannot be combined with "
                         f"{bps[clash].name}")
            continue
        kept.append(x)
    makers = candidate_loops()
    # Loops in one run hand their work on (``compose``, harness.loop.handoff):
    # the loop that makes the change is kept, else the first proposed; another
    # is kept when the chain stays compatible, else left out, said why.
    loops = [x for x in kept if bps[x].loop is not None]
    if len(loops) > 1:
        keep = next((x for x in loops if x in makers), loops[0])
        chain = [keep]
        for x in loops:
            if x == keep:
                continue
            trial = sorted([*chain, x], key=lambda y: (bps[y].rank, bps[y].order))
            why = next((handoff.refusal(bps[a], bps[b])
                        for a, b in itertools.pairwise(trial)
                        if handoff.refusal(bps[a], bps[b])), "")
            if not why:
                chain = trial
                continue
            kept.remove(x)
            notes.append(f"{bps[x].name} was left out. {why.rstrip('.')}")
    changed = True
    while changed:
        changed = False
        for x in list(kept):
            for group in bps[x].requires:
                have = set(kept) | (set(IMPLEMENTATIONS) if set(kept) & makers else set())
                if not have & set(group):
                    add = group[0]
                    if any(add in bps[k].excludes or k in bps[add].excludes for k in kept):
                        continue
                    kept.append(add)
                    notes.append(f"{bps[add].name} was added: {bps[x].name} needs it")
                    changed = True
    wf = ("loop" if any(bps[x].loop is not None for x in kept) else
          "build" if set(kept) & set(IMPLEMENTATIONS) else "investigate")
    first_loop = next((bps[x] for x in sorted(kept, key=lambda y: (bps[y].rank, bps[y].order))
                       if bps[x].loop is not None), None)
    for x in list(kept):
        fits = (wf in bps[x].workflows if wf != "loop" else
                bps[x].loop is not None
                or (x in handoff.RESEARCH_PHASES and not handoff.research_refusal(bps[x], first_loop))
                or (x not in ("prepare", "prepare-delegated") and "build" in bps[x].workflows
                    and set(kept) & makers))
        if not fits:
            kept.remove(x)
            notes.append(f"{bps[x].name} was left out: it does not run in this kind of plan")
    # An option's part runs only with its workflow (PARTS): one without it is left out (a
    # lead or choice part represents its workflow).
    for x in list(kept):
        owner = PARTS.get(x)
        if owner and not _representative(owner, x) \
                and not any(workflow_of(k) == owner for k in kept if k != x):
            kept.remove(x)
            notes.append(f"{bps[x].name} was left out: it is an option of {bps[owner].name}, "
                         "which this plan does not run")
    if not kept:
        kept = list(DEFAULT)
        notes.append("nothing usable was proposed: the default plan was used")
    ordered = sorted(kept, key=lambda x: (bps[x].rank, bps[x].order))
    if [x for x in out if x in ordered] != [x for x in ordered if x in out]:
        notes.append("the workflows were put in the order their work depends on")
    return ordered, notes


# A report-only stack of Plan a change alone is set up, in a new
# setup only, as Research from sources, which adds its decomposition,
# verified citations and gap round.
# Delegated Plan a change is not converted: on
# its own it is a report whose lead must delegate, as its card says, and a
# loop of another workflow would drop that requirement.
REPORT_ONLY = frozenset({"prepare"})
REPORT_NOTE = ("Plan a change on its own runs as Research from sources: "
               "decomposition, parallel sources, verified citations and a gap round.")


# Returns: For a new setup only: a report-only stack of Plan a change
#   turned into Research from sources, with REPORT_NOTE; any
#   other stack unchanged with no note. A saved definition is never passed
#   through this.
def report_now(ids: list[str]) -> tuple[list[str], list[str]]:
    if not ids or not set(ids) <= REPORT_ONLY:
        return list(ids), []
    return ["evidence-research"], [REPORT_NOTE]


# Returns: The stack for the setup page: each blueprint with the problem beside
#   it, whether it compiles, its workflow and format, stack-wide problems, the
#   notes, the wiring, and the blueprints that could be added.
def view(ids: Any, steps: Any = None, *, builders: int = 1) -> dict:
    try:
        bps = with_steps(steps, ids)
    except ValidationError:
        bps = blueprints()
    c = compose(ids if isinstance(ids, list) else [], steps)
    by_index: dict[int, str] = {}
    for x in c.issues:
        if x.index >= 0:
            by_index.setdefault(x.index, x.message)
    rows = []
    for i, bid in enumerate(ids if isinstance(ids, list) else []):
        b = bps.get(bid)
        # A selected lead or choice represents its workflow; add-on parts have no row.
        wf = workflow_of(bid)
        representative = _representative(wf, bid)
        own = bps.get(wf) if representative else b
        rows.append({"id": bid, "name": own.name if own else bid,
                     "short": (own.short or own.name) if own else bid,
                     "stage": _stage_word(own) if own else "", "rank": b.rank if b else 0,
                     "summary": own.purpose if own else "", "problem": by_index.get(i, ""),
                     "workflow": wf,
                     "hidden": bid in PARTS and not representative,
                     "options": options_of(wf, ids, builders=builders)
                     if wf and (bid not in PARTS or representative) else []})
    return {"components": rows, "ok": c.ok,
            "workflow": c.workflow, "format": FORMAT,
            "problems": [x.message for x in c.issues if x.index < 0], "notes": c.notes,
            "wiring": c.wiring or [],
            # What may be added.
            "available": [{"id": b.id, "name": b.name, "short": b.short or b.name,
                           "stage": _stage_word(b), "rank": b.rank, "summary": b.purpose,
                           "options": options_of(b.id, ())}
                          for b in bps.values() if b.id in blueprints() and b.id not in PARTS
                          and not any(workflow_of(x) == b.id for x in ids or [])]}


_STAGE_WORD = {"compare": "Research", "research": "Research", "test_design": "Tests first", "rounds": "Build",
               "build": "Build", "app": "Validation", "acceptance": "Validation",
               "review": "Review"}


# Returns: The page's stage word for a blueprint ("Research", "Build",
#   "Refine", "Validation", ...).
def _stage_word(b: Blueprint) -> str:
    if b.loop is not None:
        return "Research" if b.rank < 20 else "Build" if b.rank < 35 else "Refine"
    return _STAGE_WORD.get(min(b.steps, key=lambda s: _STEP_RANK.get(s, 99)), "")


# Returns: The smallest stack bid can run in (it and what it requires,
#   repaired), from which its graph resolves its own steps and agents.
def context_of(bid: str) -> list[str]:
    bps = blueprints()
    b = bps[bid]
    owner = PARTS.get(bid) or bid
    representative = _representative(owner, bid)
    start = [bid] if representative else ([owner, bid] if owner != bid else [bid])
    if "investigate" not in b.workflows and bid not in IMPLEMENTATIONS and b.loop is None:
        start.append("implement")
    ids, _ = repair(start)
    return ids


# Returns: Everything the Library shows about a blueprint, from its
#   definition: purpose, workflows, inputs and outputs with where they come
#   from and go, roles with their permissions and helpers, delegation, checks,
#   completion, requires and excludes, the Haskap gates around it, and for a
#   loop its machine in words and its outcomes.
def library_card(b: Blueprint) -> dict:
    from harness import catalog as cat_mod
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    bps = blueprints()
    roles = []
    for r in b.roles:
        prof = cat.profile(r.profile)
        as_ = cat.variants[r.lead] if r.lead else prof
        roles.append({
            "profile": r.profile, "name": as_.name, "lead": r.lead,
            "responsibility": r.responsibility,
            "permissions": list(prof.permissions), "changes": prof.changes,
            "authority": prof.authority.kind,
            "conditional": r.conditional_why,
            "parameters": dict(r.parameters),
            "helpers": [{"profile": h.profile,
                         "name": ap.BY_ID[h.profile].name if h.profile in ap.BY_ID else h.profile,
                         "min": h.min, "responsibility": h.responsibility}
                        for h in r.helpers]})
    used_by = {a: [x.name for x in bps.values() if x.id != b.id
                   and any(p.artifact == a for p in x.inputs)] for a in ARTIFACTS}
    made_by = {a: [x.name for x in bps.values() if x.id != b.id
                   and any(p.artifact == a for p in x.outputs)] for a in ARTIFACTS}
    both = len(b.workflows) == 2
    makes = any(p.artifact == "candidate" for p in b.outputs)
    gates = [{"step": g, "label": gd["label"], "does": gd["does"],
              "where": ("" if not both or len(set(gd["workflows"]) & {"build", "investigate"}) == 2
                        else "change" if "investigate" not in gd["workflows"] else "report")}
             for g, gd in GATES.items()
             if set(gd["workflows"]) & set(b.workflows)
             and (not gd["when"] or b.id in gd["when"])
             # A loop that offers a candidate ends at the final checks and your
             # approval; one that does not, at the report.
             and not (b.loop is not None and g in (("report", "read") if makes
                                                   else ("gate", "approve")))]
    if makes and b.id not in PARTS and b.loop is None:
        # Review independently runs inside every workflow that makes a change (PARTS; a
        # loop's are said with Haskap's part inside it, harness.ui.workflow_view).
        rv = bps.get("independent-review")
        at = 1 if gates and gates[0]["step"] == "ticket" else 0
        gates[at:at] = [{"step": "reviews", "label": "Independent reviews",
                         "does": (rv.purpose if rv is not None else
                                  "Independent reviewers examine each candidate."),
                         "where": ""}]
    return {
        "id": b.id, "name": b.name, "short": b.short or b.name, "purpose": b.purpose,
        "useful_when": b.useful_when, "workflows": list(b.workflows),
        "inputs": [{"artifact": p.artifact, "name": ARTIFACTS[p.artifact][0],
                    "what": ARTIFACTS[p.artifact][1], "optional": p.optional,
                    "from": ("Haskap's task check" if p.artifact == "task" else
                             " or ".join(made_by[p.artifact]) or "")} for p in b.inputs],
        "outputs": [{"artifact": p.artifact, "name": output_name(b.id, p.artifact),
                     "what": ARTIFACTS[p.artifact][1], "conditional": p.conditional,
                     "to": used_by[p.artifact]} for p in b.outputs],
        "roles": roles,
        "delegation": b.delegation.model_dump() if b.delegation else None,
        "checks": list(b.checks), "completion": list(b.completion), "revision": b.revision,
        "requires": [[bps[x].name for x in g] for g in b.requires],
        "requires_why": b.requires_why,
        "excludes": [bps[x].name for x in b.excludes], "excludes_why": b.excludes_why,
        "order_why": b.order_why, "gates": gates,
        "builders": dict(b.builders),
        "informed_by": list(b.informed_by),
        "options": [{k: o[k] for k in ("id", "label", "rule")} | {"part": selected_part(o, ())}
                    | ({"choices": [{k: c[k] for k in ("id", "label", "part")}
                                    for c in o["choices"]]} if o.get("choices") else {})
                    for o in OPTIONS.get(b.id, ())],
        **({"loop": loop_card(b), "outcomes": [{"kind": k, "words": v}
                                                 for k, v in b.outcomes.items()]}
           if b.loop is not None else {}),
    }


# Returns: A loop blueprint's machine in words for its Library page: each
#   state with what happens and who does it and the conditions it moves on,
#   the bounds and the success conditions.
def loop_card(b: Blueprint) -> dict:
    from harness.workflow import loop_words as lg

    loop_spec = b.loop
    titles = {k: (r.title or r.profile) for r in b.roles for k in [r.key]}
    from harness.runtime import agent_profiles as ap

    titles.update({h.key: (ap.BY_ID[h.profile].name + "s" if h.profile in ap.BY_ID else "Helpers")
                   for r in b.roles for h in r.helpers})
    order, _col = lg._order(loop_spec)
    states = []
    for name in order:
        st = loop_spec.states[name]
        if st.action == "end":
            continue
        who = titles.get(st.agent, "")
        if st.action == "check":
            what = "Haskap: " + lg.CHECK_WORDS.get(st.check, st.check).lower()
        elif st.action == "measure":
            what = "Haskap: " + lg.MEASURE_WORDS.get(st.purpose, st.purpose).lower()
        elif st.action in ("judge", "select", "report"):
            what = "Haskap: " + {"judge": "tests, checks and the reviews give the verdict",
                                 "select": "every attempt archived; the best verified kept",
                                 "report": "writes the report from the records"}[st.action]
        else:
            what = f"{who}: {st.assignment or lg.ACTION_WORDS[st.action].lower()}"
        moves = [(lg.guard_words(t.guard, len(st.next) == 1), t.target) for t in st.next]
        when = "; ".join(f"{w.lower() or 'then'} → {lg._humane(z) if loop_spec.states[z].action != 'end' else lg.OUTCOME_WORDS[loop_spec.states[z].outcome].lower()}"
                         for w, z in moves)
        states.append({"id": name, "action": st.action, "words": what, "when": when,
                       "iteration": st.iteration})
    words = {"iterations": "iterations", "requests": "model requests", "wall_seconds": "seconds",
             "concurrency": "at once", "repairs_per_requirement": "repairs per requirement",
             "patience": "iterations without progress", "design_revisions": "design revisions",
             "questions": "questions"}
    bounds = loop_spec.bounds.model_dump()
    return {"start": loop_spec.start, "states": states,
            "bounds": [f"{bounds[k]} {w}" for k, w in words.items() if k in bounds],
            "success": [lg.guard_words(g, False) for g in loop_spec.success]}
