# tests/delegation/test_delegation_paths.py
# Purpose: Checks delegation through the production path against the Kimi stand-in:
#   research delegating, the depth bound, a subscription limit inside a helper,
#   conflicting and out-of-scope helper edits, a stopped and resumed builder helper, and
#   delegation off.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/delegation/test_glm_delegation.py and test_glm_delegation_coding.py import its
#   World, scripting helpers and fixtures.
#
# run_traced_role builds the agent, the SDK runs the conversation, the egress
# proxy forwards each request by its grant, the ledger admits each call, and
# every tool call passes the path guard in the sandbox. Only the model is a
# stand-in (Kimi's documented shapes, tests/support/kimi_standin.py), answering
# each agent from its own script. A non-lead role (research) delegates through
# the same tree as a builder. Nested delegation stops at the depth bound. A
# subscription limit inside a helper pauses the run as it would for its agent:
# its chain's paid backup is used only with an approved allowance, and then on
# that backup's API model. Conflicting edits by two helpers are listed, changes
# outside a helper's scope are flagged, nothing is silently overwritten. A
# stopped builder helper keeps its work on its branch, marked interrupted and
# never integrated; a resume replays a finished helper's diff and continues the
# interrupted one. With delegation off a role runs without the tool.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.delegation import durable
from harness.runtime import confine, sandbox

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                                reason="the confined shell needs bubblewrap and Landlock ABI 6")


# Runs git in cwd.
# Returns: Its stripped stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    rows = [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()]
    return [r for r in rows if r.get("event") == name]


# Returns: The text of a message content (a string, or the text parts of a list).
def _text(content) -> str:
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return str(content or "")


# Returns: The text of a request's first user message, or "".
def _first_user(body: dict) -> str:
    for m in body.get("messages") or []:
        if m.get("role") == "user":
            return _text(m.get("content"))
    return ""


# Returns: The tool names a request offers.
def _tools(body: dict) -> set[str]:
    return {(t.get("function") or {}).get("name") for t in body.get("tools") or []}


# Returns: A Kimi stand-in script that answers each agent, named by the start of its
#   opening message (a helper's starts "ASSIGNMENT d<n>"), with its next scripted reply.
def by_agent(scripts: dict[str, list]):
    # Returns: The next reply of the agent whose marker starts the first user message.
    # Errors: AssertionError when the agent has no script or asks for more than its
    #   script.
    def script(body):
        text = _first_user(body)
        for marker, replies in scripts.items():
            if text.startswith(marker):
                assert replies, f"{marker} asked for more than its script"
                return replies.pop(0)
        raise AssertionError(f"no script for {text[:200]!r}")
    return script


# Returns: A finish tool call with fields.
def finish(**fields):
    return {"tool_call": ("finish", {"message": "done", **fields})}


# Returns: A tool call of name with args.
def call(name, **args):
    return {"tool_call": (name, args)}


BUILT = finish(implemented=True, no_change_needed=False, abstain_reason="", blocked_reason="",
               what_changed="from helpers", test_added="", unrelated_observations=[])


# Function-scoped fixture: the Kimi Platform and Kimi Code stand-in as the proxy's
# upstreams, with both keys in the credential store; shut down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    yield srv
    srv.shutdown()


# A working copy with one builder worktree, and a run's records, ledger and tracer.
class World:
    # Creates the git copy and the worktree, and the run's ledger, audit log and tracer.
    def __init__(self, tmp_path: Path, config, run_id="run-p"):
        from harness.record import prices
        from harness.record.audit import AuditLog
        from harness.record.budget import Ledger
        from harness.record.observability import TraceLog, Tracer
        from harness.runtime import git_ops

        self.repo = tmp_path / "copy"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "app.py").write_text("print('hi')\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
        self.wt = git_ops.create_worktree(repo=self.repo, root=self.repo / ".haskap-worktrees",
                                          branch=f"harness/{run_id}/aaaaaaaaaa", base_ref="HEAD")
        self.run_id, self.runs = run_id, tmp_path / "runs"
        self.run_dir = self.runs / run_id
        self.config = config.model_copy(update={"repo_path": self.repo, "runs_root": self.runs})
        self.ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                             stage_usd_ceilings={"build": 3.0, "compare": 3.0},
                             prices=prices.snapshot_for(["kimi/kimi-k3"]))
        self.audit = AuditLog(self.runs, run_id)
        self.tracer = Tracer(TraceLog(self.runs, run_id))

    # Returns: A ModelSpec for model with the Kimi Code or Kimi Platform key variable.
    def spec(self, model="kimi/kimi-k3"):
        from harness.config import ModelSpec

        env = "KIMI_CODE_API_KEY" if model.startswith("kimi-code/") else "KIMI_API_KEY"
        return ModelSpec(model=model, api_key_env=env, temperature=1.0, max_output_tokens=4000,
                         num_retries=0)

    # Runs one role call with a delegation tree, as a run makes it, inside the egress
    # proxy and with billing when given.
    # Inputs: agents is the run's declaration (default: the call's agent as a lead with its
    #   helpers, delegation_world.lead_for_call; nested: its builder helper leads too).
    # Returns: The result of run_traced_role.
    # Side effects: Sets self.tree and self.checkpoint (the tree closed as ended).
    def run(self, *, limits: dlg.Limits, billing=None, agents=None, nested=False, **call):
        from harness.agents import sdk_stages
        from harness.runtime import proxy as proxy_mod
        from harness.subscription import policy
        from tests.support.delegation_world import lead_for_call

        if agents is None:
            agents = lead_for_call(call.get("role"), call.get("builder_id") or "", call["spec"],
                                   billing, nested=nested)
        self.tree = dlg.DelegationTree(limits, run_dir=self.run_dir, audit=self.audit,
                                       agents=agents)

        # Runs the call with the tree and billing set and closes the tree after.
        async def go():
            tok = dlg.TREE.set(self.tree)
            btok = policy.BILLING.set(billing) if billing is not None else None
            try:
                with proxy_mod.egress(runs_root=self.runs, run_id=self.run_id,
                                      ledger=self.ledger):
                    try:
                        return await sdk_stages.run_traced_role(
                            tracer=self.tracer, ledger=self.ledger, run_id=self.run_id,
                            audit=self.audit, ticket_id="T-1", round=1, config=self.config,
                            config_path=ROOT / "config/pipeline.yaml",
                            hook_log=(self.run_dir / "hooks.jsonl").resolve(), **call)
                    finally:
                        self.checkpoint = await self.tree.close(reason="ended",
                                                                ledger=self.ledger)
            finally:
                if btok is not None:
                    policy.BILLING.reset(btok)
                dlg.TREE.reset(tok)

        return asyncio.run(go())

    # Returns: The tracer's spans.
    def spans(self):
        return self.tracer.log.read()


# Research delegates one reader helper through the same tree; the helper gets a handoff,
# not its parent's conversation, and the durable record keeps its findings.
def test_research_delegates_through_the_same_tree(kimi, tmp_path, config):
    from harness.agents.schemas import CompareOut
    from harness.decide import postrun
    from harness.models import Role

    w = World(tmp_path, config)
    approaches = [{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t", "risks": ""}
                  for i in (1, 2, 3)]
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("file_editor", command="view", path=str(w.repo / "app.py")),
                          finish(report="app.py prints hi", findings=["app.py:1 print('hi')"],
                                 evidence=["viewed app.py"])],
        "Produce three approaches": [
            call("delegate", operation="assign", task="Read app.py and say what it prints",
                 expected_output="What it prints, with the line.", wait=True),
            finish(message="three", approaches=approaches)],
    })
    out, _ = w.run(limits=dlg.Limits(enabled=True, max_depth=1), stage="compare",
                   role=Role.RND_COMPARE, spec=w.spec(), message="Produce three approaches.",
                   response_schema=CompareOut)
    assert len(out.approaches) == 3
    [adm] = _events(w.run_dir, "delegation_admitted")
    assert adm["permissions"] == "reader" and adm["parent_role"] == "rnd_compare"
    assert adm["builder_id"] == "rnd_compare.d1" and adm["billing"] == "api"
    assert adm["route"] == "kimi" and adm["account"] == "kimi"
    helper = [s for s in kimi.seen if s.get("body") and _first_user(s["body"]).startswith("ASSIGNMENT d1")]
    assert helper and "Produce three approaches" not in json.dumps(helper[0]["body"]["messages"]), \
        "the helper gets a handoff, never its parent's conversation"
    assert "EXPECTED OUTPUT:\nWhat it prints, with the line." in _first_user(helper[0]["body"])
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []
    tree = durable.read(w.run_dir)
    [node] = tree["nodes"]
    assert node["status"] == "done" and node["call_ids"], node
    assert tree["checkpoint"]["finished"][0]["id"] == "d1"
    record = json.loads((w.run_dir / node["record"]).read_text())
    assert record["result"]["findings"] == ["app.py:1 print('hi')"]


# A helper at depth one may ask; its own helper at the depth bound is never offered
# delegate, and both are the candidate's authors.
def test_nested_delegation_stops_at_the_depth_bound(kimi, tmp_path, config):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    w = World(tmp_path, config)
    kimi.script = by_agent({
        "ASSIGNMENT d2": [call("terminal", command="echo deep > deep.txt"),
                          finish(report="wrote deep.txt", changed_files=["deep.txt"])],
        "ASSIGNMENT d1": [call("delegate", operation="assign", task="Write deep.txt",
                               scope=["deep.txt"], wait=True),
                          call("delegate", operation="integrate", id="d2"),
                          call("terminal", command="echo one > notes.txt"),
                          finish(report="notes.txt and, from d2, deep.txt",
                                 changed_files=["notes.txt", "deep.txt"])],
        "Add notes.": [call("delegate", operation="assign", task="Write notes.txt",
                            scope=["notes.txt", "deep.txt"], wait=True),
                       call("delegate", operation="integrate", id="d1"), BUILT],
    })
    out, _ = w.run(limits=dlg.Limits(enabled=True, max_depth=2, max_children=4), nested=True,
                   stage="build", builder_id="builder-kimi", role=Role.BUILDER, spec=w.spec(),
                   message="Add notes.", response_schema=BuilderOut, workspace=w.wt.path)
    assert out is not None and out.implemented
    assert (w.wt.path / "notes.txt").read_text().strip() == "one"
    assert (w.wt.path / "deep.txt").read_text().strip() == "deep"
    by = {}
    for s in kimi.seen:
        if s.get("body"):
            by.setdefault(_first_user(s["body"])[:13], []).append(_tools(s["body"]))
    assert all("delegate" in t for t in by["ASSIGNMENT d1"]), "depth 1 may still ask"
    assert all("delegate" not in t for t in by["ASSIGNMENT d2"]), "depth 2 is the bound"
    adm = {e["node_id"]: e for e in _events(w.run_dir, "delegation_admitted")}
    assert adm["d2"]["depth"] == 2 and adm["d2"]["parent"] == "builder-kimi.d1"
    assert adm["d2"]["parent_node"] == "d1"
    # The candidate's ancestry holds both authors, the nested one included.
    assert {h["node"] for h in w.tree.integrated_by("builder-kimi", round=1)} == {"d1", "d2"}
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# Returns: A Kimi Code mode function that puts requests starting with marker at the
#   five-hour limit.
def _limit_on(marker: str):
    return lambda body: "5h" if _first_user(body).startswith(marker) else "ok"


# Saves the Kimi keys and builds the run's billing with the builder's and helpers'
# chains plan then api, the api entry usable only within allowance.
# Returns: The billing.
def plan_then_api(w, plan: tuple[str, str], api: tuple[str, str], *, allowance: float, **kw):
    from harness.runtime import provider_keys
    from tests.support import kimi_standin
    from tests.support.chain_billing import billing

    # The connections, saved as a person saves them (the Coding Plan's by its fixture).
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    if plan[0] == "kimi-code":
        provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    return billing(*[(role, *entry) for role in ("builder", "helper") for entry in (plan, api)],
                   allowance=allowance, run_dir=w.run_dir, audit=w.audit, **kw)


# A helper at its Kimi Code limit with no approved allowance pauses the run with
# PlanPaused, nothing goes to the paid route, and the helper is interrupted and
# resumable.
def test_a_subscription_limit_in_a_helper_pauses_the_run_without_api_fallback(kimi, tmp_path,
                                                                             config):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role
    from harness.subscription import plan_role

    w = World(tmp_path, config)
    # The paid backup is in the chain, but no allowance is approved for it.
    billing = plan_then_api(w, ("kimi-code", "kimi-code/kimi-for-coding"),
                            ("kimi", "kimi/kimi-k3"), allowance=0.0, kimi_via="key")
    kimi.code_mode_for = _limit_on("ASSIGNMENT d1")
    kimi.script = by_agent({
        "Add notes.": [call("delegate", operation="assign", task="Write notes.txt", wait=True),
                       BUILT]})
    with pytest.raises(plan_role.PlanPaused) as stop:
        w.run(limits=dlg.Limits(enabled=True, max_depth=1), billing=billing, stage="build",
              builder_id="builder-kimi", role=Role.BUILDER,
              spec=w.spec("kimi-code/kimi-for-coding"), message="Add notes.",
              response_schema=BuilderOut, workspace=w.wt.path)
    assert stop.value.provider == "kimi-code" and stop.value.output is None
    assert not [s for s in kimi.seen if s["path"] == "/v1/chat/completions"], \
        "nothing went to the per-token route"
    node = w.tree.nodes["d1"]
    assert node.status == "interrupted" and node.billing == "subscription"
    assert node.account == "kimi-code"
    assert w.tree.halted["kind"] == "plan_limit"
    assert w.checkpoint["resumable"] == ["d1"] and w.checkpoint["reason"] == "ended"
    # The pipeline records this stop as it records its agent's own.
    stop.value.checkpoint_extra()
    assert _events(w.run_dir, "delegation_halted")[0]["node_id"] == "d1"
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# With an approved allowance a helper at its Kimi Code limit continues on the Kimi
# Platform model, charged to the run's allowance, with the pause and the switch
# recorded.
def test_with_the_approved_allowance_a_helper_continues_on_the_approved_api_model(
        kimi, tmp_path, config):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    w = World(tmp_path, config)
    billing = plan_then_api(w, ("kimi-code", "kimi-code/kimi-for-coding"),
                            ("kimi", "kimi/kimi-k3"), allowance=3.0, kimi_via="key")
    kimi.code_mode_for = _limit_on("ASSIGNMENT d1")
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("terminal", command="echo hello > notes.txt"),
                          finish(report="wrote notes.txt", changed_files=["notes.txt"])],
        "Add notes.": [call("delegate", operation="assign", task="Write notes.txt", wait=True),
                       call("delegate", operation="integrate", id="d1"), BUILT]})
    out, _ = w.run(limits=dlg.Limits(enabled=True, max_depth=1), billing=billing,
                   stage="build", builder_id="builder-kimi", role=Role.BUILDER,
                   spec=w.spec("kimi-code/kimi-for-coding"), message="Add notes.",
                   response_schema=BuilderOut, workspace=w.wt.path)
    assert out.implemented and (w.wt.path / "notes.txt").read_text().strip() == "hello"
    assert billing.state == "api_fallback"
    # The plan call's own pause at the limit, then the chain's move to its paid backup.
    assert [(t["billed_to"], t["role"]) for t in _events(w.run_dir, "billing_transition")] == [
        ("paused", "helper"), ("api_fallback", "helper")]
    rows = [json.loads(ln) for ln in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
    helper_rows = [r for r in rows if r["role"] == "helper"]
    assert [r["billing"] for r in helper_rows][:1] == ["subscription"]
    assert {r["model"] for r in helper_rows if r["billing"] == "api"} == {"kimi/kimi-k3"}
    assert w.ledger.usd > 0, "the continuation was charged to the run's one allowance"
    assert w.tree.halted is None
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# Two helpers editing app.py leave a marked conflict rather than an overwrite, and the
# one outside its scope is flagged to the builder and on the record.
def test_conflicting_helpers_are_listed_and_out_of_scope_changes_flagged(kimi, tmp_path,
                                                                        config):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    w = World(tmp_path, config)
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("terminal", command="echo \"print('one')\" > app.py"),
                          finish(report="app.py prints one", changed_files=["app.py"])],
        "ASSIGNMENT d2": [call("terminal", command="echo \"print('two')\" > app.py"),
                          finish(report="app.py prints two", changed_files=["app.py"])],
        "Change app.py": [
            call("delegate", operation="assign", task="Make app.py print one",
                 scope=["app.py"], wait=False),
            call("delegate", operation="assign", task="Update the docs", scope=["docs/"],
                 wait=False),
            call("delegate", operation="results"),
            call("delegate", operation="integrate", id="d1"),
            call("delegate", operation="integrate", id="d2"),
            BUILT],
    })
    out, _ = w.run(limits=dlg.Limits(enabled=True, max_depth=1), stage="build",
                   builder_id="builder-kimi", role=Role.BUILDER, spec=w.spec(),
                   message="Change app.py.", response_schema=BuilderOut, workspace=w.wt.path)
    assert out is not None
    text = (w.wt.path / "app.py").read_text()
    assert "print('one')" in text and "print('two')" in text and "<<<<<<<" in text, \
        "the second helper's edit is marked as a conflict, not written over the first"
    integ = {e["node_id"]: e for e in _events(w.run_dir, "delegation_integrated")}
    assert integ["d1"]["conflicts"] == [] and integ["d1"]["out_of_scope"] == []
    assert integ["d2"]["conflicts"] == ["app.py"] and integ["d2"]["out_of_scope"] == ["app.py"]
    told = "\n".join(_text(m.get("content")) for s in kimi.seen if s.get("body")
                     and _first_user(s["body"]).startswith("Change app.py")
                     for m in s["body"]["messages"] if m.get("role") == "tool")
    assert "changed files outside the scope it was given: app.py" in told, \
        "the builder is told what it took from outside the helper's scope"
    fin = {e["node_id"]: e for e in _events(w.run_dir, "delegation_finished")}
    assert fin["d2"]["out_of_scope"] == ["app.py"]
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# With delegation off the role is not offered delegate and nothing about delegation is
# recorded.
def test_with_delegation_off_a_role_runs_as_before(kimi, tmp_path, config):
    from harness.agents.schemas import BuilderOut
    from harness.decide import postrun
    from harness.models import Role

    w = World(tmp_path, config)
    kimi.replies = [call("terminal", command="echo plain > plain.txt"), BUILT]
    out, _ = w.run(limits=dlg.Limits(enabled=False), stage="build", builder_id="builder-kimi",
                   role=Role.BUILDER, spec=w.spec(), message="Add plain.",
                   response_schema=BuilderOut, workspace=w.wt.path)
    assert out.implemented and (w.wt.path / "plain.txt").exists()
    assert all("delegate" not in _tools(s["body"]) for s in kimi.seen if s.get("body"))
    assert not (w.run_dir / "delegations").exists() and w.checkpoint is None
    assert not [e for e in w.audit.entries() if str(e.get("event", "")).startswith("delegation")]
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# ------------------------------------------------------------------ stop and resume

# A stopped builder helper's partial work is committed on its branch, marked interrupted
# and refused for integration; a resume replays the finished sibling's diff and
# continues the interrupted one from its work.
def test_a_stopped_builder_helper_keeps_its_work_and_a_resume_finishes_it(tmp_path, config,
                                                                          monkeypatch):
    from harness.agents import sdk_stages
    from harness.agents.schemas import HelperOut
    from harness.runtime import git_ops

    asked = []
    wrote_half = asyncio.Event()

    # Stand-in role call: writes the tests, finishes the second half when told of an
    # earlier attempt, or writes the first half and waits.
    async def model(**kw):
        ws, msg = Path(kw["workspace"]), kw["message"]
        asked.append(msg)
        if "Write the tests" in msg:
            (ws / "tests.txt").write_text("test one\n")
            return HelperOut(report="tests written", changed_files=["tests.txt"]), None
        if "AN EARLIER ATTEMPT" in msg:
            assert (ws / "half.txt").read_text() == "first half\n", "it goes on from its work"
            (ws / "half.txt").write_text("first half\nsecond half\n")
            return HelperOut(report="finished it"), None
        (ws / "half.txt").write_text("first half\n")
        wrote_half.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(sdk_stages, "run_traced_role", model)
    repo = tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("print('hi')\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")

    # Returns: A builder Parent with its own new worktree for run_id.
    def parent(run_id):
        wt = git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                     branch=f"harness/{run_id}/bbbbbbbbbb", base_ref="HEAD")
        return dlg.Parent(label="builder-1", role="builder", stage="build", spec=type(
            "S", (), {"model": "kimi/kimi-k3"})(), permissions="builder", workspace=wt.path,
            agent_id=agent_for("kimi/kimi-k3"),
            repo=repo, git_dir=git_ops.copy_git_dir(repo), worktree_root=wt.path.parent,
            identity={"ticket_id": "T-1", "round": 1, "builder_id": "builder-1"},
            call={"run_id": run_id, "tracer": None, "ledger": None, "audit": None,
                  "config": None, "config_path": None, "hook_log": None})

    runs = tmp_path / "runs"
    from tests.support.delegation_world import agent_for, declared_for

    # The helper template's model settings: its one model.
    spec_for = lambda model, role: type("S", (), {"model": model})()

    # Runs the first run: one helper finishes, the other is stopped half way and its
    #   integration refused.
    # Returns: The tree, both helper ids and the refusal.
    async def origin():
        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=runs / "run-o",
                                  agents=declared_for("kimi/kimi-k3"), spec_for=spec_for)
        h = tree.offer(parent("run-o"))
        done = await asyncio.to_thread(tree.request, h, "Write the tests")
        await asyncio.to_thread(tree.results, h, [done["id"]])
        half = await asyncio.to_thread(tree.request, h, "Write both halves")
        await asyncio.wait_for(wrote_half.wait(), 30)       # stopped part way: half written
        # Its agent stops: the helper is interrupted and waited for.
        node = tree.nodes[half["id"]]
        tree._cancel_tree(node, status="interrupted", why="its agent stopped")
        await tree._wait_stopped([node])
        refused = await asyncio.to_thread(tree.integrate, h, half["id"])
        await tree.end(h, None)
        await tree.close(reason="interrupted")
        return tree, done["id"], half["id"], refused

    tree, done_id, half_id, refused = asyncio.run(origin())
    half = tree.nodes[half_id]
    assert half.status == "interrupted" and not refused["ok"]
    assert "never taken unfinished" in refused["error"]
    log = _git(repo, "log", half.branch, "--format=%B", "-1")
    assert f"Haskap-Delegation: {half_id} (interrupted)" in log
    assert _git(repo, "show", f"{half.tip}:half.txt") == "first half"
    cp = durable.checkpoint(runs / "run-o")
    [rem] = cp["remaining"]
    assert rem["id"] == half_id and rem["resumable"] and rem["partial"]["changed_files"] == ["half.txt"]
    rec = json.loads((runs / "run-o" / "delegations" / f"{done_id}.json").read_text())
    assert "tests.txt" in rec["patch"] and rec["status"] == "done"
    # The origin's worktrees are gone, as they are when a run ends.
    git_ops.remove_run_worktrees(repo=repo, root=repo / ".haskap-worktrees", run_id="run-o")

    asked.clear()

    # Runs the resume: asks both helpers again, collects and integrates them.
    # Returns: The tree, the parent, the answers, the results and the integrations.
    async def resumed():
        tree = dlg.DelegationTree(dlg.Limits(enabled=True), run_dir=runs / "run-r", replay_from=runs / "run-o",
                                  agents=declared_for("kimi/kimi-k3"), spec_for=spec_for)
        p = parent("run-r")
        h = tree.offer(p)
        again = [await asyncio.to_thread(tree.request, h, t)
                 for t in ("Write the tests", "Write both halves")]
        res = await asyncio.to_thread(tree.results, h)
        took = [await asyncio.to_thread(tree.integrate, h, i) for i in (done_id, half_id)]
        return tree, p, again, res, took

    tree, p, again, res, took = asyncio.run(resumed())
    assert [a["id"] for a in again] == [done_id, half_id]
    assert {r["id"]: r["status"] for r in res} == {done_id: "replayed", half_id: "done"}
    assert not any("Write the tests" in m for m in asked), "the finished helper was not run again"
    assert all(t["ok"] and t["conflicts"] == [] for t in took), took
    assert (p.workspace / "tests.txt").read_text() == "test one\n"
    assert (p.workspace / "half.txt").read_text() == "first half\nsecond half\n"
