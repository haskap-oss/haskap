# tests/providers/test_catalog.py
# Purpose: Checks the agent library: one registry (harness.catalog) that the
#   validator, the engine and the page use.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Behaviour, not structure: what a profile cannot claim, what a workflow
# changes about the plan a run executes, and that a new profile and workflow
# blueprint reach validation, the Agent profiles and the page without code
# changes.

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

from harness import catalog
from harness.agents import schemas
from harness.config import load_config
from harness.workflow import definition as wf
from harness.workflow import stack, v4

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
BUILTIN = ROOT / "harness/catalog"


# Provides config/pipeline.yaml in trial mode, loaded once per module.
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


# Returns a copy of a workflow's default parameters with the settings a person
# types (an app command, a journey) filled in.
def _complete(params: dict) -> dict:
    p = copy.deepcopy(params)
    if "app" in p and not p["app"]["command"]:
        p["app"]["command"] = "python3 -m http.server 8000 --bind 127.0.0.1"
    if "journey" in p:
        p["journey"] = {"persona": "A first-time visitor", "goal": "Find the price list",
                        "test_data": ""}
    return p


# Stacks of workflow blueprints (harness/catalog/blueprints).
VISUAL = ["browser-validation", "browser-screenshots"]
TESTS_FIRST = ["prepare", "test-design", "implement", "independent-review"]
WEB = ["prepare", "test-design", "implement", "browser-validation", "independent-review"]


# Returns a stack's default parameters (the default stack when none is named),
# each agent on the configuration's model, completed as a person would.
def _defaults(trial, ids: list[str] | None = None) -> dict:
    return _complete(wf.default_definition(trial, CONFIG, ids)["parameters"])


# Resolves workflow parameters with v4.resolve_parameters; raises WorkflowError
# through it.
def _resolve(p: dict, trial) -> dict:
    return v4.resolve_parameters(p, trial, CONFIG)


# Puts `agent` on a one-entry chain of `model`, in place.
def _on(p: dict, agent: str, model: str) -> None:
    p["agents"][agent]["chain"] = [{"route": model.split("/")[0], "model": model}]


# Copies the built-in profiles into tmp_path/lib with the given profiles added
# or replaced; returns the library root.
def _library(tmp_path: Path, profiles: dict[str, dict] = ()):
    root = tmp_path / "lib"
    shutil.copytree(BUILTIN / "profiles", root / "profiles")
    for name, body in dict(profiles).items():
        (root / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(body))
    return root


# Returns the built-in profile `pid` as parsed YAML.
def _profile(pid: str) -> dict:
    return yaml.safe_load((BUILTIN / "profiles" / f"{pid}.yaml").read_text())


# --------------------------------------------------------------- the library

# The built-in library loads and uses every agent class.
def test_the_built_in_library_loads_with_every_class_in_use():
    cat = catalog.load()
    assert {p.agent_class for p in cat.profiles.values()} == set(catalog.CLASSES)


# Every profile names an output schema that exists (a loop role's among the
# loop schemas).
def test_every_profile_names_an_output_schema_that_exists():
    from harness.loop.schemas import SCHEMAS as LOOP_SCHEMAS

    for p in catalog.load().profiles.values():
        # A loop role's (the Evaluator's) is one of the loop schemas.
        found = getattr(schemas, p.outputs.schema_name, None) or LOOP_SCHEMAS.get(
            p.outputs.schema_name)
        assert isinstance(found, type), p.id


# A profile cannot ask for more than its executor provides: tools,
# permissions, authority, a stage, an unknown executor, or tools without
# finish are each refused with a CatalogError naming the file.
@pytest.mark.parametrize(("change", "says"), [
    ({"tools": ["terminal", "finish"]}, "not provided by the pipeline.research executor"),
    ({"permissions": ["read_task", "write_worktree"]}, "not implemented by the pipeline.research"),
    ({"authority": {"kind": "blocking", "detail": "x"}}, "not available on the pipeline.research"),
    ({"limits": {"stage": "build"}}, "must be 'compare'"),
    ({"executor": "anything.goes"}, "does not exist"),
    ({"tools": ["file_viewer"]}, "must include 'finish'"),
])
def test_a_profile_cannot_ask_for_more_than_its_executor_provides(tmp_path, change, says):
    body = {**_profile("research"), **change}
    with pytest.raises(catalog.CatalogError) as err:
        catalog.load([_library(tmp_path, {"research": body})])
    assert "research.yaml" in str(err.value) and says in str(err.value)


# A specialist profile must take its threshold from the run's (share_of_run).
def test_a_specialist_must_take_its_threshold_from_the_run_threshold(tmp_path):
    body = _profile("visual-inspector")
    body["limits"] = {"stage": "inspection"}
    with pytest.raises(catalog.CatalogError, match="share_of_run is required"):
        catalog.load([_library(tmp_path, {"visual-inspector": body})])


# Restrictions are computed from the executor and tools: a profile whose text
# claims isolation still shows its shell's limits as the code that holds them says.
def test_what_a_profile_says_about_itself_does_not_change_its_restrictions(tmp_path):
    body = _profile("builder")
    body["purpose"] = "Fully isolated. Cannot reach the network."
    cat = catalog.load([_library(tmp_path, {"builder": body})])
    r = {x["what"]: x for x in cat.profile("builder").restrictions()}
    net = next(x for w, x in r.items() if w.startswith("Its shell reaches only the package"))
    assert "terminal_net" in net["by"] and not any("isolated" in w.lower() for w in r)
    assert cat.profile("builder").restrictions() == catalog.load().profile("builder").restrictions()


# A restriction held only by withheld context is never shown as enforced, and
# no restriction calls itself isolation.
def test_withheld_context_is_never_called_isolation():
    for p in catalog.load().profiles.values():
        for r in p.restrictions():
            if "withheld" in r["by"]:
                assert r["enforced"] is False, (p.id, r)
            assert "isolat" not in r["what"].lower(), (p.id, r)


# Each browser role names --unshare-net as what holds its network boundary.
def test_the_browser_roles_name_what_holds_their_network_boundary():
    for pid in ("browser-acceptance", "visual-inspector"):
        r = catalog.load().profile(pid).restrictions()
        net = next(x for x in r if "network" in x["what"])
        assert net["enforced"] and "--unshare-net" in net["by"], (pid, r)


# Returns the tool-call and vision support litellm's bundled table reports for
# each model, asked in a fresh process with LITELLM_LOCAL_MODEL_COST_MAP set
# (otherwise litellm downloads a newer table at import).
def _installed_capabilities(models: list[str]) -> dict[str, set[str]]:
    import os
    import subprocess
    import sys

    code = ("import json, sys, litellm\n"
            "out = {}\n"
            "for m in json.loads(sys.argv[1]):\n"
            "    caps = []\n"
            "    for name, fn in (('tool_calls', litellm.supports_function_calling),"
            " ('vision', litellm.supports_vision)):\n"
            "        try:\n"
            "            caps += [name] if fn(model=m) else []\n"
            "        except Exception:\n"
            "            pass\n"
            "    out[m] = caps\n"
            "print(json.dumps(out))\n")
    env = {**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "True"}
    out = subprocess.run([sys.executable, "-c", code, json.dumps(models)], env=env,
                         capture_output=True, text=True, check=True, timeout=120)
    return {k: set(v) for k, v in json.loads(out.stdout.strip().splitlines()[-1]).items()}


# The capability table covers every configured model, agrees with litellm's
# bundled table where litellm is its source, and otherwise names a documented
# https source.
def test_the_capability_table_matches_litellm_and_covers_every_configured_model():
    from harness.catalog.enforcement import _capability_table
    from tests.support.probes import model_capabilities

    table = _capability_table()
    installed = _installed_capabilities(sorted(table))
    cfg = load_config(CONFIG)
    configured = {b.llm.model for b in cfg.builders} | {s.model for s in cfg.roles.values()}
    configured |= {s.model for s in (*cfg.security_reviewers, *cfg.architecture_reviewers)}
    assert configured <= set(table), sorted(configured - set(table))
    from harness.catalog.enforcement import SOURCES, model_info

    for model in table:
        source = model_info(model).get("source")
        if source == "litellm":
            assert model_capabilities(model) == installed[model], model
        else:
            # Read from the provider's documentation: the source is named.
            assert source in SOURCES and SOURCES[source].startswith("https://"), model


# GLM models are recorded for text and code only (no image input) on both
# routes, the API route offers every GLM model, and the Coding Plan only
# glm-5.3 and glm-5.3-flash (Z.ai reroutes the others).
def test_glm_models_are_recorded_for_text_and_code_only_and_the_plan_serves_two():
    from harness.catalog.enforcement import known_models, model_info
    from tests.support.probes import model_capabilities

    glm = [m for m in known_models() if m.startswith("glm/")]
    plan = [m for m in known_models() if m.startswith("glm-coding/")]
    assert sorted(glm) == sorted(f"glm/{m}" for m in (
        "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-5.2", "glm-5.1", "glm-5", "glm-4.7"))
    assert sorted(plan) == ["glm-coding/glm-5.3", "glm-coding/glm-5.3-flash"]
    for m in (*glm, *plan):
        assert model_capabilities(m) == {"tool_calls"}, m
        assert model_info(m)["source"] == "zai"


# A vision role on a GLM model is refused as needing image input, and the
# message offers only Anthropic and OpenAI models for images.
def test_a_vision_role_refuses_a_glm_model_and_offers_only_models_that_read_images(trial):
    model = "glm/glm-5.3"
    p = _defaults(trial, VISUAL)
    _on(p, "visual-inspector", model)
    with pytest.raises(wf.WorkflowError) as err:
        _resolve(p, trial)
    said = [x.message for x in err.value.problems
            if x.path == "parameters.agents.visual-inspector.chain"]
    assert said and "models reads images" in said[0], err.value.problems
    offered = said[0].split("; ", 1)[1]
    assert "GLM" not in offered.split("images go to")[1] and "Anthropic" in offered \
        and "OpenAI" in offered, said


# Changing a profile's display wording keeps the team digest; changing its
# instructions changes it.
def test_a_display_wording_change_keeps_the_team_digest_and_an_instruction_change_does_not(tmp_path):
    cat = catalog.load()
    t = stack.workflow_team({"stack": VISUAL})
    before = cat.digest(t, ["visual-inspector"])
    worded = _profile("visual-inspector")
    worded["purpose"] = "Reworded purpose."
    assert catalog.load([_library(tmp_path / "a", {"visual-inspector": worded})]).digest(
        t, ["visual-inspector"]) == before
    told = _profile("visual-inspector")
    told["instructions"] += "\nAlso count the buttons.\n"
    assert catalog.load([_library(tmp_path / "b", {"visual-inspector": told})]).digest(
        t, ["visual-inspector"]) != before


# --------------------------------------------------------------- workflows

# Every workflow blueprint resolves in its smallest stack and validates back to
# the same definition (skipping those whose helpers have no configured model).
def test_every_workflow_resolves_in_its_smallest_stack_and_validates_as_it_resolved(trial):
    from harness.workflow import blueprints as bp

    for b in bp.blueprints().values():
        ids = bp.context_of(b.id)
        if bp.required_delegation(ids) or bp.loop_helpers(ids):
            continue                    # its helpers have no model in the configuration
        d = _resolve(_defaults(trial, ids), trial)
        assert wf.validate(json.loads(json.dumps(d)), trial, CONFIG) == d, b.id
        assert b.id in d["stack"]["components"], b.id


# Adding a specialist gives it a share of the run threshold (10 %) without
# raising the threshold or changing other stages; the compiled budget's working
# amount is the rest.
def test_adding_a_specialist_gives_it_a_share_and_never_raises_the_run_threshold(trial):
    base = _defaults(trial, ["prepare", "implement", "browser-validation", "independent-review"])
    _on(base, "browser-acceptance", "anthropic/claude-sonnet-5")
    plain = _resolve(base, trial)
    added = _defaults(trial, ["prepare", "implement", "browser-validation", "browser-screenshots",
                              "independent-review"])
    _on(added, "browser-acceptance", "anthropic/claude-sonnet-5")
    _on(added, "visual-inspector", "anthropic/claude-sonnet-5")
    d = _resolve(added, trial)
    assert d["budget"]["run_usd"] == plain["budget"]["run_usd"] == base["run_usd"]
    assert d["budget"]["stage_usd"] == plain["budget"]["stage_usd"], "other stages keep theirs"
    assert d["budget"]["specialist_usd"] == {**plain["budget"]["specialist_usd"],
                                             "inspection": round(0.1 * base["run_usd"], 2)}
    compiled = wf.compile_config(d, trial, CONFIG)
    assert compiled.budget.run_usd == d["budget"]["working_usd"] == round(base["run_usd"] * 0.9, 2)
    assert compiled.budget.stage_usd["inspection"] == d["budget"]["specialist_usd"]["inspection"]
    assert "inspection" in [s["id"] for s in d["steps"]]
    assert wf.sha256(d) != wf.sha256(plain)


# The model is chosen apart from the profile: changing it changes no authority
# and not the team's catalogue.
def test_the_model_is_chosen_apart_from_the_profile_and_changes_no_authority(trial):
    p = _defaults(trial, WEB)
    _on(p, "browser-acceptance", "anthropic/claude-sonnet-5")
    a = _resolve(p, trial)
    _on(p, "browser-acceptance", "openai/gpt-5.6-terra")
    b = _resolve(p, trial)
    slot = lambda d: next(s for s in d["slots"] if s["id"] == "browser-acceptance")
    assert slot(a)["authority"] == slot(b)["authority"] == "blocking"
    assert slot(a)["model"] != slot(b)["model"]
    assert a["catalog"] == b["catalog"], "the team is the same; only a model changed"


# Each specialist's system prompt contains its catalogue profile's
# instructions.
def test_a_specialists_instructions_are_its_profiles():
    from harness.agents.prompts import system_prompt
    from harness.models import Role

    cat = catalog.load()
    for role in (Role.TEST_ENGINEER, Role.BROWSER_ACCEPTANCE, Role.VISUAL_INSPECTOR):
        p = next(x for x in cat.profiles.values() if x.role == role.value)
        assert p.instructions.strip() in system_prompt(role)


# Returns `current` as an earlier build saved it in the named shape: version
# 1, 2 or 3, a team named by a catalogue template, a stack of the retired
# components, or no agents' chains.
def _earlier(shape: str, current: dict) -> dict:
    d = copy.deepcopy(current)
    p = d["parameters"]
    if shape in ("version 1", "version 2"):
        d["version"] = int(shape[-1])
    elif shape == "version 3":
        # This build's team under version 3's key names.
        d["version"] = 3
        d["template"] = {**d.pop("workflow"), "workflow": "build"}
        d["template"].pop("kind")
        p["template"] = "stack"
    elif shape == "a team named by a catalogue template":
        p.pop("stack")
        p["template"] = "focused-change"
        d.pop("stack")
        d["template"] = {"id": "focused-change", "version": 1, "workflow": "build"}
    elif shape == "a stack of the retired components":
        p["stack"] = ["research", "implementation", "review", "final-checks"]
        d["stack"] = {"components": list(p["stack"]), "plan": {}, "plan_sha256": ""}
    else:
        p.pop("agents")
    return d


# A definition an earlier build saved, in any of those shapes, is refused by
# validation (and so by Start and resume), never read or converted: with
# run_build.WORDS and its shape, a template-named team (no stack) with WORDS,
# and a stack of the retired components with each one named as no workflow.
@pytest.mark.parametrize("shape", ["version 1", "version 2", "version 3", "a team named by a catalogue template",
                                   "a stack of the retired components",
                                   "no agents' model chains"])
def test_an_earlier_builds_definition_is_refused_as_that_in_every_shape(trial, shape):
    from harness.record import run_build

    d = _earlier(shape, _resolve(_defaults(trial), trial))
    with pytest.raises(wf.WorkflowError) as e:
        wf.validate(d, trial, CONFIG)
    if shape == "a stack of the retired components":
        assert "There is no workflow 'research'" in str(e.value), str(e.value)
    elif shape == "a team named by a catalogue template":
        assert run_build.WORDS in str(e.value) and "no stack of workflows" in str(e.value)
    else:
        assert run_build.WORDS in str(e.value) and shape in str(e.value), str(e.value)


# The engine's team from a definition includes exactly the specialists it
# names (here the test engineer), on its chosen model, budget share and within
# the role timeout.
def test_the_engine_is_given_the_specialists_the_definition_names(trial):
    p = _defaults(trial, TESTS_FIRST)
    d = _resolve(p, trial)
    team = wf.team_of(d, trial, CONFIG)
    plain = wf.team_of(_resolve(_defaults(trial), trial), trial, CONFIG)
    assert [s.role for s in team.specialists if s not in plain.specialists] == ["test_engineer"]
    te = team.get("test_engineer")
    assert te.model.model == p["agents"]["test-engineer"]["chain"][0]["model"]
    assert te.usd == d["budget"]["specialist_usd"]["test_design"]
    assert te.timeout_seconds <= trial.role_timeout_seconds
    assert "test_engineer" not in [s.role for s in plain.specialists]


# --------------------------------------------------------------- extension

ACCESSIBILITY = {
    "id": "accessibility-inspector", "version": 1, "name": "Accessibility inspector",
    "class": "Inspect", "executor": "specialist.visual_inspector",
    "purpose": "Looks at screenshots for contrast, focus and text-size problems.",
    "useful_when": "Before a release, to catch problems people using assistive settings hit.",
    "runs": "Once on the base in a review.", "reads": ["the task", "screenshots"],
    "changes": "Nothing.",
    "outputs": {"schema": "VisualInspectionOut", "produces": "Findings linked to screenshots."},
    "tools": ["finish"], "model": {"slots": ["accessibility-inspector"],
                                   "needs": ["tool_calls", "vision"]},
    "permissions": ["read_task", "view_screenshots"],
    "limits": {"stage": "inspection", "share_of_run": 0.2},
    "retry": "If the call fails, the screenshots are kept.", "stops": ["run threshold"],
    "authority": {"kind": "advisory", "detail": "Findings only."},
    "instructions": "You check screenshots for contrast, focus visibility and text size.",
}
ACCESSIBILITY_REVIEW = {
    "id": "accessibility-review", "version": 1, "order": 90, "name": "Accessibility review",
    "short": "Accessibility",
    "purpose": "Screenshots at each size are checked for accessibility problems.",
    "useful_when": "Before a release.", "workflows": ["investigate"],
    "steps": ["app", "inspection"],
    "inputs": [{"artifact": "task"}], "outputs": [{"artifact": "visual-findings"}],
    "roles": [{"profile": "accessibility-inspector",
               "responsibility": "Checks screenshots for contrast, focus and text size."}],
    "checks": ["Screenshots are taken by Haskap at the plan's screen sizes."],
    "completion": ["The inspection reports on every screen size."],
    "revision": "Runs once.", "order_why": "It reads the running application.",
}


# A profile and a workflow blueprint added as files (HASKAP catalogue path)
# become an Agent profiles entry, a validating team member with its share, a
# library card and a team profile, with their needs enforced; once the files
# are gone, a definition naming them is refused.
def test_a_new_profile_and_workflow_reach_validation_the_agents_and_the_page_without_code(
        tmp_path, monkeypatch, trial):
    from harness.runtime import agent_profiles as ap

    extra = tmp_path / "extra"
    (extra / "profiles").mkdir(parents=True)
    (extra / "blueprints").mkdir()
    (extra / "profiles" / "accessibility-inspector.yaml").write_text(yaml.safe_dump(ACCESSIBILITY))
    (extra / "blueprints" / "accessibility-review.yaml").write_text(
        yaml.safe_dump(ACCESSIBILITY_REVIEW))
    monkeypatch.setenv(catalog.PATH_ENV, str(extra))

    d_ = ap.BY_ID["accessibility-inspector"]
    assert (d_.name, d_.role, d_.needs) == ("Accessibility inspector", "visual_inspector",
                                            ("tool_calls", "vision"))
    assert "accessibility-inspector" in [x.id for x in ap.PROFILES]
    p = _defaults(trial, ["accessibility-review"])
    _on(p, "accessibility-inspector", "anthropic/claude-sonnet-5")
    d = _resolve(p, trial)
    assert [s["profile"] for s in d["slots"]] == ["accessibility-inspector@1"]
    assert d["budget"]["specialist_usd"] == {"inspection": round(0.2 * p["run_usd"], 2)}
    assert wf.validate(json.loads(json.dumps(d)), trial, CONFIG) == d
    # Its needs are the catalogue's: a model that cannot read images is refused.
    _on(p, "accessibility-inspector", "glm/glm-5.3")
    with pytest.raises(wf.WorkflowError):
        _resolve(p, trial)

    from harness.ui import team
    cards = {x["id"]: x for x in team.library()["workflows"]}
    assert "accessibility-review" in cards
    lib = {x["id"]: x for x in team.profiles(d["parameters"])}
    assert lib["accessibility-inspector"]["part"] == "team"
    assert "model" not in lib["accessibility-inspector"], "which model runs it is the person's profile"

    from harness.agents.prompts import (
        system_prompt,  # noqa: F401 - imported to prove no change needed
    )
    monkeypatch.delenv(catalog.PATH_ENV)
    assert "accessibility-inspector" not in ap.BY_ID
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(json.loads(json.dumps(d)), trial, CONFIG)
    assert any(x.path.startswith("parameters.stack") for x in err.value.problems), \
        "once the files are gone, a definition that names them is refused"


# docs/catalogue.md is what scripts/catalogue.py --check generates from the
# library.
def test_the_published_catalogue_is_the_library_as_it_is():
    import subprocess
    import sys

    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "catalogue.py"), "--check"], check=False)
    assert r.returncode == 0, "docs/catalogue.md is out of date: run scripts/catalogue.py"


# One name per agent: the agent profiles, the run's activity names, the usage
# rows and the troubleshooting report all use the catalogue profile's display
# name.
def test_an_agent_is_called_by_its_catalogue_name_everywhere():
    from harness.runtime import agent_profiles as ap
    from harness.subscription import policy
    from harness.ui import reader, troubleshooting

    cat = catalog.load()
    for p in ap.PROFILES:
        if p.id in cat.profiles:
            assert p.name == cat.profiles[p.id].name, p.id
    for pid, prof in cat.profiles.items():
        if pid in ap.BY_ID and prof.role in reader.ROLE_NAME and ap.BY_ID[pid].role == prof.role \
                and not ap.BY_ID[pid].lead:
            assert reader.profile_name_table().get(pid, reader.ROLE_NAME[prof.role]) == prof.name, pid
    te = cat.profiles["test-engineer"].name
    assert policy.ROLE_WORDS["test_engineer"] == te
    assert troubleshooting.SLOT_NAMES["test-engineer"] == te
