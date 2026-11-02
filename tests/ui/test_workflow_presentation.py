# tests/ui/test_workflow_presentation.py
# Purpose: Checks that the workflow a stack of blueprints shows is the one the engine
#   executes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Library's and the setup page's steps come from the execution definition
# (definition.steps_of) of the compiled stack through harness.workflow.presentation,
# never from a list of their own.
# A stage the pipeline can skip, recording a StageSkipped, is shown as conditional, with
# its condition; the profiles' one-sentence descriptions are the same everywhere they
# appear.

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from harness import catalog as cat_mod
from harness.ui import team
from harness.workflow import blueprints, definition, presentation, stack, v4

ROOT = Path(__file__).resolve().parents[2]

# Every blueprint in the smallest stack it compiles in, and stacks that
# compose several (combined teams' work, as blueprints).
WEB = ["prepare", "test-design", "implement", "browser-validation", "browser-screenshots",
       "independent-review"]
STACKS = sorted({tuple(blueprints.context_of(b)) for b in blueprints.blueprints()} | {
    tuple(stack.DEFAULT), tuple(WEB),
    ("prepare", "test-design", "implement-delegated", "independent-review"),
    ("prepare-delegated", "implement", "independent-review")})


# Compiles the stack `ids` and returns its team and the catalogue profiles of its
# members.
# Errors: AssertionError when the stack does not compile.
def _compiled(ids):
    cat = cat_mod.catalog()
    c = stack.compile_stack(list(ids))
    assert c.ok, (ids, c.issues)
    return c.team, [cat.profile(m.profile) for m in c.team.members]


# Returns the presented workflow (harness.workflow.presentation.steps) of the stack
# `ids` with `builders` builders, by default the team's own count for a build and 0
# otherwise.
def _flow(ids, builders: int | None = None) -> dict:
    t, profs = _compiled(ids)
    n = builders if builders is not None else (t.builders.get("default", 1) if t.workflow == "build" else 0)
    # Who leads is the stack's own (a delegated blueprint's lead).
    return presentation.steps(t, profs, n, v4.team_variants({"variants": t.variants}))


# Returns the steps with every nested step after its parent, depth first.
def _flat(steps: list[dict]) -> list[dict]:
    out = []
    for s in steps:
        out.append(s)
        out += _flat(s.get("steps") or [])
    return out


# Returns every constant stage name harness/pipeline.py records a StageSkipped for, read
# from its source: the conditions the engine can actually take.
def _skipped_stages() -> set[str]:
    tree = ast.parse((ROOT / "harness/pipeline.py").read_text())
    stages = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "StageSkipped":
            for kw in node.keywords:
                if kw.arg == "stage" and isinstance(kw.value, ast.Constant):
                    stages.add(kw.value.value)
    return stages


# Every shown step, apart from the escalation summary and a dependency check the team
# lacks, is the definition's step in its order, and its text has no double space or em
# dash.
@pytest.mark.parametrize("ids", STACKS, ids="+".join)
def test_every_step_is_one_the_definition_executes_in_its_order(ids):
    t, profs = _compiled(ids)
    defined = [s["id"] for s in definition.steps_of(t, profs)]
    shown = _flat(_flow(ids)["steps"])
    # The escalation summary is a member that runs when a run stops, not a
    # step of the definition, and the dependency check is shown only for a
    # team that has it; everything else is the definition, in order.
    names = {p.role for p in profs}
    assert [s["id"] for s in shown if s["id"] != "escalate"] == [
        s for s in defined if s != "deps" or "dependency_check" in names]
    assert all(s["text"] and "  " not in s["text"] and "—" not in s["text"] for s in shown)


# Every stage the pipeline can skip in a build maps to a conditional step, and each such
# step shown says when it runs, for one and two builders.
def test_every_stage_the_pipeline_can_skip_is_shown_as_conditional():
    skippable = _skipped_stages()
    # Stages skipped only because a run is an investigation (nothing is built)
    # are not steps of a build; every other one must map to a conditional step.
    investigation_only = {"compare", "build", "review"}
    assert skippable - investigation_only <= set(presentation.SKIPPABLE), (
        f"the pipeline can skip {sorted(skippable - investigation_only - set(presentation.SKIPPABLE))}"
        " but the workflow shows no condition for it")
    # Acceptance and inspection are skipped only in a build (no candidate to
    # check); in a report of their own they are the work itself.
    for ids in [s for s in STACKS if _compiled(s)[0].workflow == "build"]:
        for n in (1, 2):
            shown = {s["id"]: s for s in _flat(_flow(ids, n)["steps"])}
            for stage, step in presentation.SKIPPABLE.items():
                if step in shown:
                    assert shown[step]["when"], f"{ids}: {step} runs only when the pipeline does not skip {stage}"


# With one builder, Research and the coordinator are described for that builder, not as
# competing implementations; with two, each builder gets a different approach.
def test_one_builder_is_not_described_as_competing_implementations():
    one = _flat(_flow(stack.DEFAULT, 1)["steps"])
    text = " ".join(s["text"] for s in one)
    assert "each builder" not in text.lower()
    # Research and the coordinator are described for the one builder, not for several.
    research = next(s for s in one if s["id"] == "compare")
    compare, decide_words = presentation.BUILD_STEPS["compare"], presentation.BUILD_STEPS["decide"]
    assert research["text"] == compare(1, {})[0] != compare(2, {})[0]
    decide = next(s for s in one if s["id"] == "decide")
    assert decide["when"].startswith("When the candidate is not eligible.")
    assert decide["when"] == decide_words(1, {})[1] != decide_words(2, {})[1]
    two = _flat(_flow(stack.DEFAULT, 2)["steps"])
    assert next(s for s in two if s["id"] == "compare")["text"].endswith("gives each builder a different one.")
    assert next(s for s in two if s["id"] == "decide")["when"].startswith("When not exactly one candidate is eligible.")


# A build's revision rounds nest exactly the definition's round steps in order, are
# explained by presentation.ROUNDS, and are followed by the gate, escalation and
# approval last.
@pytest.mark.parametrize("ids", [s for s in STACKS if _compiled(s)[0].workflow == "build"],
                         ids="+".join)
def test_the_revision_loop_and_its_steps_are_nested_and_explained(ids):
    t, profs = _compiled(ids)
    defined = definition.steps_of(t, profs)
    flow = _flow(ids)
    loop = next(s for s in flow["steps"] if s["id"] == "rounds")
    # Exactly the steps the definition runs within the rounds, in its order.
    assert [s["id"] for s in loop["steps"]] == [s["id"] for s in defined if s.get("within") == "rounds"]
    assert not any(s.get("within") == "rounds" for s in flow["steps"])
    assert flow["rounds"] == presentation.ROUNDS
    top = [s["id"] for s in flow["steps"]]
    assert top[top.index("rounds") + 1:][-3:] == ["gate", "escalate", "approve"]
    approve = flow["steps"][-1]
    # Approval is the last step; opening a draft PR is not promised as part of it.
    assert (approve["text"], approve["when"]) == presentation.BUILD_STEPS["approve"]


# A report workflow has no rounds or nested steps, and without a candidate output its
# last step says nothing is changed or published.
@pytest.mark.parametrize("ids", [s for s in STACKS if _compiled(s)[0].workflow != "build"],
                         ids="+".join)
def test_a_report_says_nothing_is_changed_and_has_no_rounds(ids):
    t, _ = _compiled(ids)
    flow = _flow(ids)
    assert flow["rounds"] == "" and not any(s.get("steps") for s in flow["steps"])
    if "candidate" not in t.outputs:
        assert flow["steps"][-1]["text"].endswith("Nothing is changed or published.")


# The Library's cards are every blueprint and nothing else; each non-loop card shows
# only its own steps in its context stack's order and words, and delegated
# implementation starts with a Lead Builder.
def test_the_library_cards_are_the_blueprints_each_showing_only_its_own_executed_steps():
    lib = team.library()
    bps = blueprints.blueprints()
    # The cards are the workflow blueprints a person chooses, every one, and nothing else:
    # no part of a workflow (its options' and Haskap's), no retired catalogue template, no
    # replacement or optional-role bookkeeping.
    assert [t["id"] for t in lib["workflows"]] == blueprints.selectable()
    for t in lib["workflows"]:
        assert t["component"] and t["blueprint"], t["id"]
        assert not {"retired", "replaced_by", "optional_in"} & set(t), t["id"]
        assert "draft pull request" not in t["outcome"]
        assert t["outcome"] in team.COMPONENT_OUTCOME.values()
        # The summary names the team the card lists.
        assert t["team_summary"].startswith(t["team"][0]["name"]), t["id"]
        if bps[t["id"]].loop is not None:
            continue
        # A card's steps are its own, and each is one its context stack executes,
        # in that stack's order and words.
        shown = [s for s in _flat(t["steps"]) if not s.get("steps")]
        assert {s["id"] for s in shown} <= set(bps[t["id"]].steps), t["id"]
        flow = _flat(_flow(blueprints.context_of(t["id"]))["steps"])
        order = [s["id"] for s in flow]
        assert [s["id"] for s in shown] == [x for x in order if x in {s["id"] for s in shown}]
        words = {s["id"]: s["text"] for s in flow}
        for s in shown:
            assert s["text"] in (words[s["id"]],
                                 "Haskap: " + words[s["id"]][:1].lower() + words[s["id"]][1:])
    # Build's options are described with the agents they bring: a Lead Builder with
    # its helpers for How builders work: As a team, the test engineer for Write tests first.
    by = {t["id"]: t for t in lib["workflows"]}
    opt = {(m["profile"], m["lead"]): m.get("option") for m in by["implement"]["team"]}
    assert opt[("builder", "")] is None
    assert opt[("builder", "lead-builder")] == "How builders work: As a team"
    assert opt[("builder-helper", "")] == "How builders work: As a team"
    assert opt[("test-engineer", "")] == "Write tests first"
    assert "Lead Builder (with How builders work: As a team)" in by["implement"]["team_summary"]


# ---------------------------------------------------------------- descriptions

TRIGGERS = re.compile(r"^(Only|When|Automatic|Every|Once|In every|Before)\b")


# Returns one message per problem with a profile's purpose: not one sentence, a trigger
# instead of what it does, too long or with an em dash, or an overclaiming word.
def _purpose_problems(pid: str, purpose: str) -> list[str]:
    out = []
    if not purpose.endswith(".") or purpose.count(". "):
        out.append("not one sentence")
    if TRIGGERS.match(purpose):
        out.append("a trigger, not what it does")
    if len(purpose) > 120 or "—" in purpose:
        out.append("too long or a dash")
    out += [f"promises {w!r}" for w in
            ("ensures", "guarantee", "proves", "real users", "perfect", "independent")
            if w in purpose.lower()]
    return [f"{pid}: {p}: {purpose!r}" for p in out]


# Every catalogue profile's purpose passes _purpose_problems.
def test_each_profile_says_what_it_does_in_one_sentence():
    cat = cat_mod.catalog()
    problems = [p for pid in sorted(cat.profiles)
                for p in _purpose_problems(pid, cat.profile(pid).purpose)]
    assert not problems, problems


# A profile's purpose is the catalogue's in the Library and the setup page, a variant's
# is its own, and a blueprint member reads as its responsibility from the blueprint
# definition.
def test_descriptions_have_one_source_everywhere_they_are_shown():
    cat = cat_mod.catalog()
    lib = team.library()
    setup = {p["id"]: p for p in team.profiles({"stack": stack.DEFAULT})}
    for p in lib["profiles"]:
        if p["variant_of"]:
            # A variant is chosen per run in place of its base, not listed
            # among the setup page's profiles.
            assert p["purpose"] == cat.variant(p["id"]).purpose
            continue
        assert p["purpose"] == cat.profile(p["id"]).purpose == setup[p["id"]]["purpose"]
    bp = blueprints
    bps = bp.blueprints()
    for t in lib["workflows"]:
        # A member reads as its responsibility in its blueprint, from the
        # blueprint's own definition (one source).
        # (An option's member, from the definition of each part it adds or selects.)
        own = {}
        for o in [None, *bp.OPTIONS.get(t["id"], ())]:
            for part in (bp.option_parts(o) if o else [t["id"]]):
                b = bps[part]
                label = o and o["label"]
                if o and o.get("choices"):
                    choice = next(c for c in o["choices"] if c["part"] == part)
                    label = f"{label}: {choice['label']}"
                for r in b.roles:
                    own.setdefault((label, r.profile, r.lead), r.responsibility)
                    own.update({(label, h.profile, ""): h.responsibility
                                for h in r.helpers})
        for m in t["team"]:
            assert m["purpose"] == own[(m.get("option"), m["profile"], m["lead"])], (t["id"], m)
    # The examples the product names, as the catalogue says them.
    assert cat.profile("test-engineer").purpose == (
        "Writes acceptance tests from the task requirements before implementation begins.")
    assert cat.profile("coordinator").purpose == (
        "Selects among eligible candidates or prepares feedback for another revision round.")
