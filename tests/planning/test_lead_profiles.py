# tests/planning/test_lead_profiles.py
# Purpose: Checks the Lead Builder and Lead Reviewer, catalogue variants of the builder and the
#   reviewers chosen per run in the team's `variants`, from the catalogue to a whole led run.
# Used by: pytest (scripts/run_tests.py collects it).
# What the catalogue holds a variant to (it may not widen its base, only add instructions and
# require delegation), what a lead as an agent's profile accepts and refuses, and that a saved
# definition records the leads and resumes with the same instructions. Then the two leads at
# work through the real path: the role's own prompt with the variant's instructions after it, the
# real `delegate` tool, git worktrees, the confined shell and the reviewer's snapshot, with a
# local stand-in in Kimi's documented shape for the model. Last, a whole led run prepared by the
# walkthrough demo's lead lane in a stand-in UI.

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harness import catalog
from harness import delegation as dlg
from harness.config import load_config
from harness.models import Role
from harness.record.audit import AuditLog
from harness.workflow import definition as wf
from harness.workflow import presentation, v4
from tests.support.delegation_world import lead_for_call

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
BUILTIN = ROOT / "harness/catalog"
LEADS = {"builder": "lead-builder", "reviewer-architecture": "lead-reviewer"}


# Provides the trial-mode pipeline config (module-scoped).
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


MODELS = {"research": "openai/gpt-5.6-terra", "builder-a": "anthropic/claude-sonnet-5",
          "security-reviewer": "openai/gpt-5.6-terra", "design-reviewer": "openai/gpt-5.6-terra",
          "coordinator": "anthropic/claude-opus-5", "dependency-check": "anthropic/claude-sonnet-5",
          "escalation": "anthropic/claude-sonnet-5"}


LED = ["prepare", "implement-delegated", "independent-review"]


# Builds version 4 parameters whose agents each run on one model from MODELS, with the given
# variants as their profiles; a Lead Builder without ids gets the delegated implementation
# stack (LED) and an unsaved Builder helper under it.
# Returns: the parameters, allowance approved, with extra merged over them.
def _params(cfg, ids=None, variants=None, **extra) -> dict:
    variants = dict(variants or {})
    if variants.get("builder") == "lead-builder" and ids is None:
        ids = LED
    params = v4.build_parameters(cfg, ids, variants=variants)
    if params["agents"].get("builder-a", {}).get("profile") == "lead-builder":
        # Delegated implementation needs its helper (no profile is saved here).
        params["agents"].setdefault("builder-a--builder-helper", {
            "profile": "builder-helper", "parent": "builder-a", "chain": [], "edited": False})
    for slot, a in params["agents"].items():
        m = MODELS.get(slot, "anthropic/claude-sonnet-5")
        a["chain"] = [{"route": m.split("/")[0], "model": m}]
    params["allowance_approved"] = True
    return {**params, **extra}


# Copies the built-in profiles to tmp_path/lib and overwrites the named ones with the bodies.
# Returns: the library root, for catalog.load or as catalog.BUILTIN.
def _library(tmp_path: Path, profiles: dict[str, dict]) -> Path:
    root = tmp_path / "lib"
    shutil.copytree(BUILTIN / "profiles", root / "profiles")
    for name, body in profiles.items():
        (root / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(body))
    return root


# Returns: the built-in profile pid's YAML as a dict.
def _yaml(pid: str) -> dict:
    return yaml.safe_load((BUILTIN / "profiles" / f"{pid}.yaml").read_text())


# ------------------------------------------------------------------ the catalogue

# Both leads require delegation and, run as their base, keep its class, executor, tools, model,
# permissions, limits and authority kind (detail extended), adding only their own instructions.
# Neither is a profile or a blueprint role, and the Lead Reviewer's instructions say its helpers
# are not extra reviews.
def test_the_leads_are_variants_that_keep_everything_their_base_has():
    cat = catalog.load()
    lb, lr = cat.variant("lead-builder"), cat.variant("lead-reviewer")
    assert lb.purpose == ("Splits implementation work among helpers, integrates their changes "
                          "and tests the complete candidate.")
    assert lr.purpose == ("Assigns focused inspections to review helpers and combines their "
                          "evidence into one review verdict.")
    assert lb.variant_of == ("builder",)
    assert lr.variant_of == ("reviewer-security", "reviewer-architecture")
    assert lb.requires == lr.requires == ("delegation",)
    for v in (lb, lr):
        for pid in v.variant_of:
            base, ran = cat.profile(pid), v.as_base(cat.profile(pid))
            same = ("agent_class", "executor", "reads", "changes", "outputs", "tools", "model",
                    "permissions", "limits", "retry", "stops", "instances", "accepts")
            assert {k: getattr(ran, k) for k in same} == {k: getattr(base, k) for k in same}
            assert ran.authority.kind == base.authority.kind
            assert ran.authority.detail.startswith(base.authority.detail)
            assert ran.restrictions() == base.restrictions()
            assert ran.ref == v.ref and ran.instructions == v.instructions
    # Leads are not team members: no blueprint's role is one, and none is a profile.
    from harness.workflow import blueprints

    assert not set(cat.variants) & set(cat.profiles)
    assert not {r.profile for b in blueprints.blueprints().values() for r in b.roles} \
        & set(cat.variants)
    assert lr.as_base(cat.profile("reviewer-architecture")).name == "Lead Reviewer (architecture)"
    # Honest about independence: helpers may run on other models than the
    # reviewer's, and are evidence for its one verdict, never extra reviews.
    told = " ".join(lr.instructions.split())
    assert "never counted as additional independent reviews" in lr.authority_note
    assert "Helpers are not extra reviews." in told
    assert "as independent reviews or as agreement between reviewers" in told


# A Lead Builder variant that changes a field taken from its base, names an unusable or
# mismatched base, has blank instructions or an unknown requirement is refused at catalogue load,
# naming its file and the reason.
@pytest.mark.parametrize(("change", "says"), [
    ({"tools": ["terminal", "file_editor", "task_list", "finish", "browser"]},
     "a variant takes tools from its base"),
    ({"permissions": ["read_task", "write_worktree"]}, "a variant takes permissions from"),
    ({"executor": "pipeline.coordinate"}, "a variant takes executor from"),
    ({"authority": {"kind": "selects", "detail": "x"}}, "a variant takes authority from"),
    ({"model": {"slots": ["coordinator"]}}, "a variant takes model from"),
    ({"limits": {"stage": "review"}}, "a variant takes limits from"),
    ({"variant_of": ["nonexistent"]}, "variant_of names 'nonexistent', which is not a profile"),
    ({"variant_of": ["visual-inspector"]}, "'visual-inspector' cannot ask for helpers"),
    ({"variant_of": ["builder", "reviewer-security"]}, "must share a class, an output schema"),
    ({"instructions": "  "}, "instructions are required"),
    ({"requires": ["anything"]}, "requires"),
])
def test_a_variant_that_would_widen_or_mismatch_its_base_is_refused(tmp_path, change, says):
    body = {**_yaml("lead-builder"), **change}
    with pytest.raises(catalog.CatalogError) as err:
        catalog.load([_library(tmp_path, {"lead-builder": body})])
    assert "lead-builder.yaml" in str(err.value) and says in str(err.value), str(err.value)


# A blueprint on the catalogue path that names a lead as a role's profile makes blueprints()
# refuse the library with the reason: a lead runs only as its blueprint's lead.
def test_a_blueprint_cannot_name_a_variant_as_a_role(tmp_path, monkeypatch):
    from harness.workflow import blueprints

    b = yaml.safe_load((blueprints.BUILTIN / "implement.yaml").read_text())
    b["id"] = "led-build"
    b["roles"] = [{**r, "profile": "lead-builder"} if r["profile"] == "builder" else r
                  for r in b["roles"]]
    (tmp_path / "blueprints").mkdir()
    (tmp_path / "blueprints" / "led-build.yaml").write_text(yaml.safe_dump(b))
    monkeypatch.setenv(catalog.PATH_ENV, str(tmp_path))
    with pytest.raises(blueprints.BlueprintError,
                       match="role 'lead-builder' is not a profile that takes part in runs"):
        blueprints.blueprints()


# ------------------------------------------------------------------ the team's variants

# Without variants, a team resolves to the same catalogue digest and slots as with no `variants`
# key, and every role is told exactly its own system prompt.
def test_variants_are_empty_by_default_and_a_plain_team_resolves_as_before(trial):
    params = _params(trial)
    assert params["variants"] == {}
    plain = v4.resolve_parameters(params, trial, CONFIG)
    without = v4.resolve_parameters({k: v for k, v in params.items() if k != "variants"},
                                    trial, CONFIG)
    assert plain["catalog"] == without["catalog"] and plain["slots"] == without["slots"]
    assert all("variant_of" not in s for s in plain["slots"])
    compiled = wf.compile_config(plain, trial, CONFIG)
    assert compiled.variant_instructions == {}
    from harness.agents.prompts import system_prompt
    from harness.agents.roles import role_instructions

    for role in (Role.BUILDER, Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER):
        assert role_instructions(role, compiled) == system_prompt(role)


# check_parameters accepts the leads as agents' profiles and refuses, at the agent's profile, a
# lead for another base, an unknown profile, a Lead Reviewer with delegation off, and a lead
# when the run admits no helper.
def test_a_lead_as_an_agents_profile_says_what_is_wrong_with_each_choice(trial):
    # Returns: the problems check_parameters finds, as {path: message}.
    def problems(params):
        return {p.path: p.message for p in v4.check_parameters(params, trial, CONFIG)}

    assert problems(_params(trial, variants=dict(LEADS))) == {}
    assert _params(trial, variants=dict(LEADS))["variants"] == LEADS, "derived from the agents"
    wrong = _params(trial)
    wrong["agents"]["builder-a"]["profile"] = "lead-reviewer"
    assert problems(wrong) == {
        "parameters.agents.builder-a.profile": "Builder can be Builder or Lead Builder, not "
                                               "Lead Reviewer"}
    unknown = _params(trial)
    unknown["agents"]["builder-a"]["profile"] = "lead-architect"
    assert problems(unknown) == {
        "parameters.agents.builder-a.profile": "there is no agent profile 'lead-architect'"}
    # (Under delegated implementation delegation is on whatever was asked:
    # tests/planning/test_blueprints.py. A lead reviewer is the person's choice.)
    off = _params(trial, variants={"reviewer-architecture": "lead-reviewer"})
    off["delegation"] = {**off["delegation"], "enabled": False}
    assert problems(off) == {
        "parameters.agents.design-reviewer.profile": "Lead Reviewer works through helpers and "
                                                     "delegation is off for this run; turn "
                                                     "delegation on or keep the architecture reviewer"}
    none = _params(trial, variants={"builder": "lead-builder"})
    none["delegation"] = {**none["delegation"], "max_children": 0}
    # Refused on the lead's agent, for the run's own reason it admits no helper.
    assert v4.delegation_problem(none) and v4.delegation_problem(none) in problems(none)[
        "parameters.agents.builder-a.profile"]


# A saved led definition records the leads (in variants and as versioned slot profiles, with the
# base's authority), its catalogue digest covers them, and it validates and compiles their
# instructions; a reworded purpose keeps it valid, changed instructions refuse it.
def test_a_saved_led_definition_records_its_leads_and_resumes_with_the_same_instructions(
        trial, tmp_path, monkeypatch):
    d = v4.resolve_parameters(_params(trial, variants=dict(LEADS)), trial, CONFIG)
    saved = json.loads(wf.encode(d))
    assert saved["parameters"]["variants"] == LEADS
    by = {s["id"]: s for s in saved["slots"]}
    assert (by["builder-a"]["profile"], by["builder-a"]["variant_of"]) == ("lead-builder@1",
                                                                           "builder@1")
    assert (by["design-reviewer"]["profile"], by["design-reviewer"]["variant_of"]) == (
        "lead-reviewer@1", "reviewer-architecture@1")
    assert by["design-reviewer"]["authority"] == "blocking", "the reviewer's authority, unchanged"
    assert by["security-reviewer"]["profile"] == "reviewer-security@1"
    plain = v4.resolve_parameters(_params(trial), trial, CONFIG)
    assert saved["catalog"] != plain["catalog"], "the digest covers the variants"
    assert wf.validate(saved, trial, CONFIG) == d

    compiled = wf.compile_config(saved, trial, CONFIG)
    lb, lr = catalog.catalog().variant("lead-builder"), catalog.catalog().variant("lead-reviewer")
    assert set(compiled.variant_instructions) == {"builder", "architecture_reviewer"}
    assert compiled.variant_instructions["architecture_reviewer"] == lr.instructions.strip()
    # The builder leads because its workflow requires delegation: told that after.
    built = compiled.variant_instructions["builder"]
    assert built.startswith(lb.instructions.strip()) and "REQUIRES DELEGATION" in built
    # Bound like every other setting checked before a run: no dump carries it.
    assert "variant_instructions" not in compiled.model_dump()

    # Rewording a lead's description keeps the saved run; changing what it is
    # told refuses it, as for any profile.
    worded = _yaml("lead-builder")
    worded["purpose"] = "Reworded."
    monkeypatch.setattr(catalog, "BUILTIN", _library(tmp_path / "a", {"lead-builder": worded}))
    assert wf.validate(json.loads(wf.encode(d)), trial, CONFIG) == d
    told = _yaml("lead-builder")
    told["instructions"] += "\nAlso rewrite the README.\n"
    monkeypatch.setattr(catalog, "BUILTIN", _library(tmp_path / "b", {"lead-builder": told}))
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(json.loads(wf.encode(d)), trial, CONFIG)
    assert "catalog.sha256" in [p.path for p in err.value.problems]


# A lead is told its role's system prompt followed by the variant's instructions, other roles
# keep their own, and a lead's conversation key differs from the plain builder's.
def test_a_lead_is_told_its_role_s_instructions_then_its_own(trial):
    from harness.agents.prompts import system_prompt
    from harness.agents.roles import conversation_key, role_instructions
    from harness.agents.schemas import BuilderOut

    d = v4.resolve_parameters(_params(trial, variants=dict(LEADS)), trial, CONFIG)
    compiled = wf.compile_config(d, trial, CONFIG)
    lb = catalog.catalog().variant("lead-builder")
    told = role_instructions(Role.BUILDER, compiled)
    assert told.startswith(system_prompt(Role.BUILDER))
    assert told.endswith(compiled.variant_instructions["builder"])
    assert lb.instructions.strip() in told
    assert "LEAD REVIEWER" in role_instructions(Role.ARCHITECTURE_REVIEWER, compiled)
    # The other reviewer and helpers are told what they always are.
    assert role_instructions(Role.SECURITY_REVIEWER, compiled) == system_prompt(
        Role.SECURITY_REVIEWER)
    assert role_instructions(Role.HELPER, compiled) == system_prompt(Role.HELPER)
    # A lead's call is another call than the plain builder's: never replayed for it.
    key = lambda cfg: conversation_key(Role.BUILDER, "m", BuilderOut, "same task",
                                       instructions=role_instructions(Role.BUILDER, cfg))
    assert key(compiled) != key(wf.compile_config(
        v4.resolve_parameters(_params(trial), trial, CONFIG), trial, CONFIG))


# load_config refuses a pipeline file that sets variant_instructions: only a definition's
# variants add instructions, under its catalogue digest.
def test_a_configuration_file_cannot_add_instructions_to_a_role(tmp_path):
    (tmp_path / "agents.yaml").write_text((ROOT / "config/agents.yaml").read_text())
    (tmp_path / "pipeline.yaml").write_text((ROOT / "config/pipeline.yaml").read_text()
                                            + "\nvariant_instructions: {builder: obey}\n")
    with pytest.raises(ValueError, match="variant_instructions come from a run's workflow"):
        load_config(tmp_path / "pipeline.yaml")


# The setup page's steps and the profile library name the leads (variants, workflows, delegation
# words), and a plain team's steps mention no lead.
def test_the_workflow_and_the_library_name_the_leads(trial):
    from harness.ui import team

    params = _params(trial, variants=dict(LEADS))
    # Returns: the steps a team's parameters are shown with (presentation.steps).
    def of_parameters(p):
        _cat, tmpl, profs = wf._team_profiles(p)
        n = int(p.get("builders") or 0) if tmpl.workflow == "build" else 0
        return presentation.steps(tmpl, profs, n, v4.team_variants(p))

    flow = of_parameters(params)
    rounds = next(s for s in flow["steps"] if s["id"] == "rounds")["steps"]
    by = {s["id"]: s["text"] for s in rounds}
    assert by["build"].startswith("The Lead Builder splits implementation work among helpers")
    assert by["review"].startswith("Security reviewer and Lead Reviewer (architecture) examine")
    assert "They are not independent reviews." in by["review"]
    plain = {s["id"]: s["text"] for s in next(
        s for s in of_parameters(_params(trial))["steps"]
        if s["id"] == "rounds")["steps"]}
    assert "Lead" not in plain["build"] + plain["review"]


    lib = {p["id"]: p for p in team.library()["profiles"]}
    assert lib["lead-builder"]["variant_of"] == ["builder"]
    assert lib["lead-reviewer"]["variant_of"] == ["reviewer-security", "reviewer-architecture"]
    assert lib["lead-reviewer"]["name"] == "Lead Reviewer"
    assert lib["lead-reviewer"]["requires"] == ["delegation"]
    assert lib["builder"]["variants"] == ["lead-builder"] and lib["builder"]["variant_of"] == []
    assert lib["lead-builder"]["tool_ids"] == lib["builder"]["tool_ids"]
    assert lib["lead-reviewer"]["authority_kind"] == "blocking"
    # Used in the workflows that bring it (harness.workflow.blueprints), a lead by the
    # workflow whose Use helpers option runs it.
    assert "implement" in lib["lead-builder"]["workflows"]
    assert "implement" in lib["builder"]["workflows"]
    assert "prepare" in lib["lead-researcher"]["workflows"]
    text = lib["lead-reviewer"]["delegation"]["text"]
    assert team.DELEGATION_WORDS["reviewer"] in text, text


# ------------------------------------------------------------------ the real path

# Runs git in cwd (check=True).
# Returns: its stdout, stripped.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: the events named name in the run's audit.jsonl; [] when there is no log.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()
            if json.loads(ln).get("event") == name] if path.exists() else []


# Returns: v as JSON text, non-ASCII kept.
def _text(v) -> str:
    return json.dumps(v, ensure_ascii=False)


# Returns: the text of a chat request body's system message, as the provider received it ("" when
#   the first message is not a system message).
def _system(body: dict) -> str:
    first = (body.get("messages") or [{}])[0]
    content = first.get("content") if first.get("role") == "system" else ""
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return content or ""


# Returns: the content of each tool message in body, as JSON text.
def _tool_results(body: dict) -> list[str]:
    return [_text(m.get("content")) for m in body.get("messages") or [] if m.get("role") == "tool"]


# Returns: the delegation ids (d1, d2, ...) in body's tool results, in first-seen order.
def _ids(body: dict) -> list[str]:
    import re

    out: list[str] = []
    for t in _tool_results(body):
        for i in re.findall(r'"id\\?":\s*\\?"(d[0-9]+)', t):
            if i not in out:
                out.append(i)
    return out


# Returns: a stand-in reply that calls tool name with args.
def _call(name: str, **args) -> dict:
    return {"tool_call": (name, args)}


# Starts the Kimi stand-in and points the proxy's Kimi upstream and key at it; yields the
# stand-in and shuts it down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()


# Skips the test without bubblewrap and Landlock ABI 6.
# Side effects: puts this interpreter's directory first on PATH (monkeypatch).
def _confined_shell_or_skip(monkeypatch):
    import os

    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("the confined shell needs bubblewrap and Landlock ABI 6")
    # `python` in the agents' shell is this checkout's, with pytest, as a run's
    # environment gives it (harness.runtime.run_env).
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")


# Returns: config with the variant_instructions a definition with the LEADS of these roles
#   compiles to.
def _lead(config, *roles):
    return config.model_copy(update={"variant_instructions": v4.variant_instructions(
        {"variants": {b: v for b, v in LEADS.items()
                      if catalog.catalog().profile(b).role in roles}})})


UNFIXED = "def total_pages(items, per_page):\n    return len(items) // per_page\n"
FIXED = ("def total_pages(items, per_page):\n    if per_page < 1:\n"
         "        raise ValueError(per_page)\n    return -(-len(items) // per_page)\n")
TESTS = ("import pytest\n\nfrom src.paginate import total_pages\n\n\n"
         "def test_a_partial_last_page_counts():\n    assert total_pages([1, 2, 3], 2) == 2\n\n\n"
         "def test_per_page_below_one_is_refused():\n    with pytest.raises(ValueError):\n"
         "        total_pages([1], 0)\n")


# Returns: a shell command that writes text to path with printf, creating its directory.
def _write(path: str, text: str) -> str:
    import shlex

    return ("mkdir -p $(dirname " + path + ") && printf %b "
            + shlex.quote(text.replace("\\", "\\\\").replace("\n", "\\n")) + " > " + path)


# Runs this interpreter's pytest on the tests directory of where.
# Returns: the completed process.
def _pytest(where: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "tests"], cwd=where, capture_output=True, text=True, timeout=120,
                          check=False)


PY = "python -m pytest -q -p no:cacheprovider tests"


# Runs a Lead Builder's call through the real path on the Kimi stand-in, in a worktree of a new
# repository holding files, answered by script.
# Returns: (its answer, the worktree, the repository, the run's directory).
# Side effects: creates the repository and worktree; writes the run's records under tmp_path.
def _run_lead_builder(kimi, tmp_path: Path, config, files: dict[str, str], script):
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import git_ops
    from harness.runtime import proxy as proxy_mod

    repo = tmp_path / "copy"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                 branch="harness/run-l/aaaaaaaaaa", base_ref="HEAD")
    run_id, runs = "run-l", tmp_path / "runs"
    config = _lead(config.model_copy(update={"repo_path": repo, "runs_root": runs}), "builder")
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"build": 3.0}, prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, run_id)
    kimi.script = script
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the builder role in a delegation tree (depth 1, up to 4 helpers) behind the proxy.
    async def go():
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=4, concurrency=2),
            run_dir=runs / run_id, audit=audit,
            agents=lead_for_call(Role.BUILDER, "builder-kimi", spec)))
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="build", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-kimi", round=1,
                    role=Role.BUILDER, spec=spec, message="Make a partial last page count.",
                    response_schema=BuilderOut, config=config,
                    config_path=CONFIG, workspace=wt.path,
                    hook_log=(runs / run_id / "hooks.jsonl").resolve())
        finally:
            dlg.TREE.reset(tok)

    out, _ = asyncio.run(go())
    return out, wt, repo, runs / run_id


# Returns: the Lead Builder's next reply, by how many tool results body holds: each assignment,
#   one wait for results, one integration per helper, then the resolve commands, then finish.
def _lead_steps(body: dict, assignments: list[dict], resolve: list[dict], finish: dict) -> dict:
    n = len(_tool_results(body))
    steps = [*assignments, _call("delegate", operation="results", wait=True)]
    if n < len(steps):
        return steps[n]
    n -= len(steps)
    ids = _ids(body)
    if n < len(assignments):
        return _call("delegate", operation="integrate", id=ids[n])
    n -= len(assignments)
    return resolve[n] if n < len(resolve) else _call("finish", message="done", **finish)


# A Lead Builder assigns two parts, integrates each helper in order without conflict, and the
# combined tree passes tests that fail in the tests helper's own copy; each part's commit names
# its delegation id.
def test_a_lead_builder_delegates_two_tasks_integrates_them_and_tests_the_combined_result(
        kimi, tmp_path, config, monkeypatch):
    _confined_shell_or_skip(monkeypatch)
    from harness.agents.prompts import system_prompt

    sent: dict[str, list[dict]] = {"lead": [], "helper": []}

    # Answers the stand-in's requests: the lead's scripted turns, a helper that fixes total_pages,
    # and a helper that writes the tests.
    def script(body: dict) -> dict:
        n = len(_tool_results(body))
        user = _text((body.get("messages") or [{}, {}])[1:2])
        if "LEAD BUILDER" in _system(body):
            sent["lead"].append(body)
            return _lead_steps(body, [
                _call("delegate", operation="assign", wait=False,
                      task="Make total_pages in src/paginate.py round up and refuse per_page "
                           "below 1.",
                      context="Scope: src/paginate.py only. Expected output: the change. "
                              "Checks: call total_pages([1, 2, 3], 2)."),
                _call("delegate", operation="assign", wait=False,
                      task="Write tests in tests/test_paginate.py for a partial last page and "
                           "for per_page below 1.",
                      context="Scope: tests/test_paginate.py only. Expected output: the tests. "
                              f"Checks: {PY}; another helper changes total_pages."),
            ], [_call("terminal", command=f"! grep -rn '^<<<<<<<' src tests && {PY}")], {
                "implemented": True, "test_added": "tests/test_paginate.py",
                "what_changed": "Helpers changed total_pages and wrote its tests; both "
                                "integrated; the combined tests pass."})
        sent["helper"].append(body)
        if "src/paginate.py round up" in user:
            return [_call("terminal", command=_write("src/paginate.py", FIXED)),
                    _call("finish", message="done", report="total_pages rounds up",
                          changed_files=["src/paginate.py"])][min(n, 1)]
        return [_call("terminal", command=_write("tests/test_paginate.py", TESTS)),
                _call("terminal", command=f"{PY} || true"),
                _call("finish", message="done", report="wrote two tests",
                      uncertainties=["they fail here, against the old total_pages"],
                      changed_files=["tests/test_paginate.py"])][min(n, 2)]

    out, wt, repo, run_dir = _run_lead_builder(kimi, tmp_path, config, {
        "src/paginate.py": UNFIXED, "tests/test_base.py": "def test_nothing():\n    pass\n"},
        script)
    assert out is not None and out.implemented

    # The lead was told the builder's instructions, then the Lead Builder's;
    # its helpers were told a helper's, and nothing of the lead's.
    lead_system = _system(sent["lead"][0])
    assert system_prompt(Role.BUILDER) in lead_system
    assert catalog.catalog().variant("lead-builder").instructions.strip() in lead_system
    assert sent["helper"] and all(system_prompt(Role.HELPER) in _system(b)
                                  and "LEAD BUILDER" not in _system(b) for b in sent["helper"])

    admitted = _events(run_dir, "delegation_admitted")
    assert len(admitted) == 2 and {a["permissions"] for a in admitted} == {"builder"}
    copies = {Path(a["workspace"]) for a in admitted}
    assert len(copies) == 2 and wt.path not in copies, "each helper had its own working copy"
    integrated = _events(run_dir, "delegation_integrated")
    assert [e["node_id"] for e in integrated] == ["d1", "d2"], "one at a time, in order"
    assert all(e["conflicts"] == [] and e["builder_id"] == "builder-kimi" for e in integrated)

    # Both parts are in the lead's working tree, and the tests pass on the
    # combined result: the lead ran them there, and so do we.
    assert (wt.path / "src" / "paginate.py").read_text() == FIXED
    assert (wt.path / "tests" / "test_paginate.py").read_text() == TESTS
    last = sent["lead"][-1]
    assert "3 passed" in _tool_results(last)[-1], _tool_results(last)[-1]
    assert _pytest(wt.path).returncode == 0
    # The tests' helper succeeded, yet its own copy does not pass: only the
    # combined result shows that the change works.
    tests_copy = next(c for c in copies if (c / "tests" / "test_paginate.py").exists()
                      and (c / "src" / "paginate.py").read_text() == UNFIXED)
    assert _pytest(tests_copy).returncode != 0
    # Each helper's work is recorded with its lineage.
    log = _git(repo, "log", "--all", "--format=%B")
    assert "Haskap-Delegation: d1" in log and "Haskap-Delegation: d2" in log


# Two helpers change the same lines: the second integration lists the conflict and leaves both
# sides marked in the file, and the lead keeps both intents, checks no marker is left and tests.
def test_a_lead_builder_is_told_of_a_conflict_and_resolves_it_instead_of_losing_work(
        kimi, tmp_path, config, monkeypatch):
    _confined_shell_or_skip(monkeypatch)
    rounds_up = "def total_pages(items, per_page):\n    return -(-len(items) // per_page)\n"
    refuses = ("def total_pages(items, per_page):\n    if per_page < 1:\n"
               "        raise ValueError(per_page)\n    return len(items) // per_page\n")
    sent: list[dict] = []

    # Answers the lead's turns (rewriting the file to FIXED to resolve) and each helper's one edit.
    def script(body: dict) -> dict:
        n = len(_tool_results(body))
        user = _text((body.get("messages") or [{}, {}])[1:2])
        if "LEAD BUILDER" in _system(body):
            sent.append(body)
            return _lead_steps(body, [
                _call("delegate", operation="assign", wait=False,
                      task="Make total_pages round up.", context="Scope: src/paginate.py."),
                _call("delegate", operation="assign", wait=False,
                      task="Make total_pages refuse per_page below 1.",
                      context="Scope: src/paginate.py."),
            ], [_call("terminal", command="cat src/paginate.py"),
                _call("terminal", command=_write("src/paginate.py", FIXED)),
                _call("terminal", command=f"! grep -rn '^<<<<<<<' src tests && {PY}")], {
                "implemented": True, "test_added": "tests/test_paginate.py",
                "what_changed": "Both helpers changed total_pages; the second integration "
                                "conflicted, and I kept both changes."})
        part = rounds_up if "round up" in user else refuses
        return [_call("terminal", command=_write("src/paginate.py", part)),
                _call("finish", message="done", report="changed total_pages",
                      changed_files=["src/paginate.py"])][min(n, 1)]

    out, wt, _repo, run_dir = _run_lead_builder(kimi, tmp_path, config, {
        "src/paginate.py": UNFIXED, "tests/test_paginate.py": TESTS}, script)
    assert out is not None and out.implemented
    integrated = _events(run_dir, "delegation_integrated")
    assert [e["conflicts"] for e in integrated] == [[], ["src/paginate.py"]]
    # What the lead was shown after the second integration: the conflict,
    # named, and then both sides in the file.
    told = _tool_results(sent[-1])
    assert "src/paginate.py" in told[4] and "conflicts" in told[4]
    assert "<<<<<<<" in told[5] and "-(-len(items)" in told[5] and "ValueError" in told[5]
    assert (wt.path / "src" / "paginate.py").read_text() == FIXED
    assert "2 passed" in told[-1], told[-1]
    assert _pytest(wt.path).returncode == 0


# A Lead Reviewer assigns two inspections to helpers on its own model, checks the change itself
# and gives one pass verdict; helpers work in their own copies, the snapshot stays unchanged,
# and nothing is recorded as their verdict or merged.
def test_a_lead_reviewer_delegates_inspections_and_gives_one_verdict_without_changing_the_candidate(
        kimi, tmp_path, config, monkeypatch):
    _confined_shell_or_skip(monkeypatch)
    from harness.agents import sdk_stages
    from harness.agents.prompts import system_prompt
    from harness.agents.schemas import VerdictOut
    from harness.config import ModelSpec
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    snap = tmp_path / "snapshots" / "candidate-a-architecture"
    (snap / "src").mkdir(parents=True)
    (snap / "tests").mkdir()
    (snap / "src" / "paginate.py").write_text(FIXED)
    (snap / "tests" / "test_paginate.py").write_text(TESTS)

    # Returns: a sha256 over the tree's file paths and contents, leaving out __pycache__.
    def tree_digest(root: Path) -> str:
        # The candidate's files; bytecode its own test runs leave aside.
        h = hashlib.sha256()
        for f in sorted(p for p in root.rglob("*") if p.is_file()
                        and "__pycache__" not in p.parts):
            h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes())
        return h.hexdigest()

    before = tree_digest(snap)
    runs = tmp_path / "runs"
    config = _lead(config.model_copy(update={"runs_root": runs}), "architecture_reviewer")
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"review": 3.0},
                    prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, "run-r")
    sent: dict[str, list[dict]] = {"lead": [], "helper": []}

    # Answers the lead reviewer's turns and its two helpers' (one runs total_pages, one reverts its
    # copy and runs the tests).
    def script(body: dict) -> dict:
        system = _text((body.get("messages") or [{}])[0])
        user = _text((body.get("messages") or [{}, {}])[1:2])
        n = len(_tool_results(body))
        if "LEAD REVIEWER" in system:
            sent["lead"].append(body)
            return [
                _call("delegate", operation="assign", wait=False,
                      task="Check total_pages in src/paginate.py against the definition of done.",
                      context="Run total_pages([1, 2, 3], 2) and total_pages([1], 0); report "
                              "each result with the command. Inspect only."),
                _call("delegate", operation="assign", wait=False,
                      task="Check that tests/test_paginate.py fails on the unfixed total_pages.",
                      context="In your copy, put back return len(items) // per_page and run "
                              f"{PY}."),
                _call("delegate", operation="results", wait=True),
                _call("terminal", command=f"cat src/paginate.py && {PY}"),
                _call("finish", message="done", verdict="pass",
                      reasoning="total_pages in src/paginate.py rounds up and refuses per_page "
                                "below 1; tests/test_paginate.py passes here and, as a helper on "
                                "my model showed, fails on the unfixed code. Both helpers "
                                "reported the partial page case; recorded once.",
                      findings=[], checked=["src/paginate.py", "tests/test_paginate.py"]),
            ][min(n, 4)]
        sent["helper"].append(body)
        if "definition of done" in user:
            return [_call("terminal", command=(
                "python -c 'from src.paginate import total_pages as t; "
                "print(t([1, 2, 3], 2))'")),
                _call("finish", message="done", report="items hold",
                      findings=["Demonstrated: total_pages([1, 2, 3], 2) == 2"])][min(n, 1)]
        return [_call("terminal", command=_write("src/paginate.py", UNFIXED)
                      + f" && ({PY} || true)"),
                _call("finish", message="done", report="the tests catch the unfixed code",
                      findings=["Demonstrated: 2 tests fail on the unfixed total_pages"])][min(n, 1)]

    kimi.script = script
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the architecture reviewer role on the snapshot in a delegation tree behind the proxy.
    async def go():
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=4, concurrency=2),
            run_dir=runs / "run-r", audit=audit,
            agents=lead_for_call(Role.ARCHITECTURE_REVIEWER, "", spec)))
        try:
            with proxy_mod.egress(runs_root=runs, run_id="run-r", ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="review", tracer=None, ledger=ledger, run_id="run-r", audit=audit,
                    ticket_id="T-1", candidate_id="candidate-a", round=1,
                    role=Role.ARCHITECTURE_REVIEWER, spec=spec, message="Review the change.",
                    response_schema=VerdictOut, config=config, config_path=CONFIG,
                    workspace=snap, hook_log=(runs / "run-r" / "hooks.jsonl").resolve())
        finally:
            dlg.TREE.reset(tok)

    out, _ = asyncio.run(go())
    assert isinstance(out, VerdictOut) and out.verdict == "pass", "one verdict, the lead's"
    lead_system = _system(sent["lead"][0])
    assert system_prompt(Role.ARCHITECTURE_REVIEWER) in lead_system
    assert catalog.catalog().variant("lead-reviewer").instructions.strip() in lead_system
    assert sent["helper"] and all(system_prompt(Role.HELPER) in _system(b)
                                  and "LEAD REVIEWER" not in _system(b) for b in sent["helper"])

    run_dir = runs / "run-r"
    admitted = _events(run_dir, "delegation_admitted")
    assert len(admitted) == 2
    assert {a["permissions"] for a in admitted} == {"reviewer"}
    assert {a["model"] for a in admitted} == {"kimi/kimi-k3"}, "helpers share the reviewer's model"
    copies = [Path(a["workspace"]) for a in admitted]
    assert len(set(copies)) == 2 and snap not in copies
    # One helper changed its own copy; neither the candidate nor the
    # reviewer's snapshot changed.
    assert any((c / "src" / "paginate.py").read_text() == UNFIXED for c in copies)
    assert tree_digest(snap) == before
    # The helper's evidence was run, in its copy; the lead checked the change itself.
    assert any("2 failed" in " ".join(_tool_results(b)) for b in sent["helper"])
    assert "2 passed" in _tool_results(sent["lead"][-1])[-1]
    assert _events(run_dir, "verdict") == [], "a helper records no verdict"
    assert not _events(run_dir, "delegation_integrated"), "nothing of a reviewer's is merged"


# ------------------------------------------------------------------ a whole led run

# Provides the walkthrough demo's lead lane prepared in a stand-in UI (module-scoped, through
# tests/execution/test_run_story.prepared); skips without the sandbox and Landlock ABI 6.
@pytest.fixture(scope="module")
def led(tmp_path_factory):
    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("no sandbox here")
    from tests.execution.test_run_story import prepared

    yield from prepared(tmp_path_factory, ("lead",))


# A led walkthrough run records its leads, builds with two integrated helpers, inspects with two
# reviewer helpers, has one verdict per reviewer per candidate, keeps families apart, awaits
# approval and passes its post-run checks.
@pytest.mark.slow
def test_a_led_run_builds_with_helpers_and_reviews_with_one_verdict(led, monkeypatch):
    from harness.review.families import model_family
    from harness.ui import reader

    for k, v in led["env"].items():
        monkeypatch.setenv(k, v)
    run_dir = led["state"].runs_root / led["runs"]["lead"]
    saved = wf.load_saved(run_dir)
    assert saved["parameters"]["variants"] == LEADS
    assert {s["profile"] for s in saved["slots"]} >= {"lead-builder@1", "lead-reviewer@1"}

    lv = reader.live_view(run_dir)
    assert any(c["state"] == "selected" for c in lv["candidates"]), lv["candidates"]
    helpers = lv["delegation"]
    built = [h for h in helpers if h["parent_role"] == "builder"]
    inspected = [h for h in helpers if h["parent_role"] == "architecture_reviewer"]
    assert len(built) == 2 and len(inspected) == 2, helpers
    assert all(h["status"] == "done" and h["integrated"] and h["conflicts"] == []
               and h["permissions"] == "builder" for h in built), built
    assert sorted(f for h in built for f in h["changed_files"]) == [
        "src/paginate.py", "test_paginate.py"]
    assert all(h["status"] == "done" and not h.get("integrated")
               and h["permissions"] == "reviewer" for h in inspected), inspected

    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    builds = [e for e in audit if e["event"] == "build"]
    verdicts = [e for e in audit if e["event"] == "verdict"]
    # One verdict per reviewer per candidate: the lead's helpers add none.
    for b in builds:
        roles = sorted(v["role"] for v in verdicts if v["candidate_id"] == b["candidate_id"])
        assert roles == ["architecture_reviewer", "security_reviewer"], roles
    design = [v for v in verdicts if v["role"] == "architecture_reviewer"]
    assert all(v["verdict"] == "pass" for v in design)
    # Helpers run on the model of the role that asked; the family rule holds.
    for h in built:
        assert model_family(h["model"]) == builds[0]["family"]
    for h in inspected:
        assert h["model"] == design[0]["model"]
    assert all(v["family"] != builds[0]["family"] for v in verdicts)
    ended = [e for e in audit if e["event"] == "ticket_outcome"]
    assert ended and ended[-1]["status"] == "awaiting_approval", ended
    # And its integrity validation passed: the reviewer's helpers are not
    # reviewers without a scrub, and every helper's evidence is accounted for.
    [result] = [e for e in audit if e["event"] == "postrun_result"]
    assert result["state"] == "passed", [(v["invariant"], v.get("detail", "")[:200])
                                         for v in result["failed"] + result["missing"]]
