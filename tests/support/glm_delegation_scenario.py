# tests/support/glm_delegation_scenario.py
# Purpose: Scripted delegation from a GLM Coding Plan lead, left as run records the page can display.
# Used by: tests/delegation/test_glm_delegation_scenario.py, tests/support/demo_scenarios.py; also
#   runnable as `python -m tests.support.glm_delegation_scenario DIR [glm-coding|both]`.
# `run_scenario(root, "glm-coding-lead")` runs a Lead Builder on the GLM Coding Plan (the pinned
# Claude Code against the stand-in coding endpoint) with two builder helpers: one on the Coding Plan
# and one on the Kimi Platform (kimi/kimi-k3, Haskap's egress proxy, Kimi's documented API as a
# stand-in). (The GLM API is not supported, so no agent is on it.) It leaves a run directory under
# `root / "runs" / <run id>`: the audit with the run's start and end, the spans, the proxy's rows,
# the plan calls, delegations/ (the tree, each helper's record and the checkpoint) and the helpers'
# branches in the scenario's own working copy.
# Nothing leaves this machine: both endpoints are on 127.0.0.1, every key is a stand-in, and all
# state is under `root` (and the XDG_* directories it is given).
# For screenshots of the page:
#     python -m tests.support.glm_delegation_scenario DIR both
# then serve DIR/glm-coding-lead/runs as a runs root (the run ids are printed). The page's
# run view shows each helper under the agent that asked, with the route, model and billing it ran
# on, and the checkpoint.

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from harness import delegation as dlg
from tests.support.delegation_world import (
    BUILT,
    Hierarchy,
    Plan,
    call,
    fast_spec,
    finish,
)

ROOT = Path(__file__).resolve().parents[2]
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
TASK = "Add total_pages(items, per_page) to src/paginate.py, with a test."

FIXED = ("def total_pages(items, per_page):\n"
         "    if per_page < 1:\n"
         "        raise ValueError('per_page must be at least 1')\n"
         "    return -(-len(items) // per_page)\n")
TEST = ("from src.paginate import total_pages\n\n\n"
        "def test_a_partial_last_page_counts():\n"
        "    assert total_pages([1, 2, 3], 2) == 2\n")


# A shell command that appends `text` to `path`, creating its directory.
def _write(path: str, text: str) -> str:
    import shlex

    return f"mkdir -p $(dirname {path}) && printf %s {shlex.quote(text)} >> {path}"


# The lead on the Coding Plan; its code helper on the plan, its test helper on the Kimi Platform.
def agents_of(name: str) -> dict:
    return {
        "builder-a": {"profile": "lead-builder", "parent": None, "chain": [GLM_PLAN]},
        "builder-a.code": {"profile": "builder-helper", "parent": "builder-a",
                           "chain": [GLM_PLAN]},
        "builder-a.tests": {"profile": "builder-helper", "parent": "builder-a",
                            "chain": [KIMI]},
    }


# The run's definition as the product saves it (parameters.agents freezes every agent's connection
# and model, the lead's and helpers' among them), so the page shows the team and its hierarchy: the
# lead and its two helpers on the GLM Coding Plan and the Kimi Platform, the rest of the team on
# OpenAI and Anthropic (a candidate written by GLM and Kimi is reviewed by another family).
# Errors: AssertionError when the parameters do not check.
def definition_of(name: str, *, config=None) -> dict:
    from harness.config import load_config
    from harness.workflow import v4

    config = config or load_config(ROOT / "config/pipeline.yaml", mode="trial")
    params = v4.build_parameters(config, builders=1)
    openai = {"route": "openai", "model": "openai/gpt-5.6-terra"}
    claude = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
    for slot, a in params["agents"].items():
        a["chain"] = [KIMI if slot in ("research", "documentation")
                      else claude if slot == "design-reviewer" else openai]
    ours = agents_of(name)
    params["agents"]["builder-a"] = {**ours["builder-a"], "edited": False}
    for k, a in ours.items():
        if a["parent"]:
            params["agents"][k] = {**a, "edited": False}
    params["variants"] = {"builder": "lead-builder"}
    params["allowance_approved"] = True
    params["delegation"] = {**params["delegation"], "enabled": True, "max_depth": 1,
                            "max_children": 4, "concurrency": 2}
    problems = v4.check_parameters(params, config, ROOT / "config/pipeline.yaml")
    assert not problems, [(p.path, p.message) for p in problems]
    return v4.canonical(params, config, ROOT / "config/pipeline.yaml")


# Scripts the lead, which asks for two helpers (the code on one route, the test on the other),
# integrates both and answers; each helper does its part.
def script(plan_: Plan, name: str) -> None:
    plan_.agent(
        "Add total_pages",
        call("delegate", operation="assign", agent="builder-a.code", wait=False,
             task="Write total_pages in src/paginate.py", scope=["src/paginate.py"],
             expected_output="The function, written.",
             context="It returns the number of pages, a partial last page counted; per_page "
                     "below 1 is an error."),
        call("delegate", operation="assign", agent="builder-a.tests", wait=False,
             task="Write tests/test_paginate.py for total_pages", scope=["tests/"],
             expected_output="The test file, written.",
             context="total_pages([1, 2, 3], 2) is 2."),
        call("delegate", operation="results"),
        call("delegate", operation="integrate", id="d1"),
        call("delegate", operation="integrate", id="d2"),
        call("terminal", command="git status --short"),
        BUILT)
    plan_.agent("ASSIGNMENT d1", call("terminal", command=_write("src/paginate.py", FIXED)),
                finish(report="total_pages written in src/paginate.py",
                       changed_files=["src/paginate.py"]))
    plan_.agent("ASSIGNMENT d2", call("terminal", command=_write("tests/test_paginate.py", TEST)),
                finish(report="the test written in tests/test_paginate.py",
                       changed_files=["tests/test_paginate.py"]))


# The GLM Coding Plan's and the Kimi Platform's stand-ins, and the process state a run needs, all
# under `root`: what glm_coding_fixture's `glm` gives a test, for use outside one. Undone by close().
class Environment:
    # Sets the scenario's own XDG directories, Haskap home, archive, git identity and local-only mode,
    # removes provider keys from the environment, starts the stand-ins (the Coding Plan's when `plan`)
    # and saves the keys of every connection the run uses.
    # Side effects: process-wide environment and module changes through its own MonkeyPatch.
    def __init__(self, root: Path, plan_: Plan, *, plan: bool = True):
        import pytest

        from harness.runtime import credentials, provider_keys
        from harness.runtime import proxy as proxy_mod
        from tests.support import kimi_standin
        from tests.support.claude_fixture import _ROOT
        from tests.support.zai_coding_world import KEY, ZaiCodingWorld

        self.mp = pytest.MonkeyPatch()
        mp = self.mp
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            mp.setenv(name, str(root / name.lower()))
        # Those are its places (the earlier layout, harness.paths), never the
        # checkout's own haskap-data, however this process was started.
        mp.setenv("HASKAP_LAYOUT", "xdg")
        mp.setenv("HASKAP_HOME", str(root / "haskap_home"))
        # The archive and the home relative roots resolve under are the
        # scenario's own too: run from a test, a demo or by hand, nothing of
        # it lands in the person's home.
        mp.setenv("HASKAP_ARCHIVE_ROOT", str(root / "archive"))
        mp.setenv("HASKAP_ROOTS_HOME", str(root / "home"))
        mp.delenv("HASKAP_DATA_HOME", raising=False)
        mp.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        mp.setenv("HASKAP_GLM_CODING_HOME", str(root / "glm-coding"))
        mp.setenv("HASKAP_CLAUDE_CODE_HOME", str(root / "claude-code"))
        mp.setenv("HASKAP_LOCAL_ONLY", "1")
        mp.setenv("HASKAP_TOOLCHAINS", str(_ROOT))
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ZAI_API_KEY",
                     "ZAI_CODING_API_KEY", "KIMI_API_KEY"):
            mp.delenv(name, raising=False)
        # The helpers' commits carry an identity of the scenario's own.
        for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
            mp.setenv(name, "haskap-scenario")
        for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            mp.setenv(name, "scenario@haskap.invalid")
        self.world = None
        if plan:
            self.world = ZaiCodingWorld(root / "zai-world")
            for k, v in self.world.env().items():
                mp.setenv(k, v)
            provider_keys.save("glm-coding", KEY)
            self.world.reply = plan_.coding
        self.api = kimi_standin.start()
        self.api.script = plan_.kimi
        mp.setitem(proxy_mod.UPSTREAM, "kimi", self.api.base + "/v1")
        mp.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
        # Both connections saved the way a person saves a key, so the run
        # judges what is connected as it does in life.
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
        # The reviewers of a GLM-built candidate are on other families: a GLM
        # entry is not used where no connected model of another family is left
        # to review what it writes.
        from tests.support import provider_standin

        for route in ("openai", "anthropic"):
            provider_keys.save(route, provider_standin.GOOD[route])

    # Stops the stand-ins and undoes every change.
    def close(self) -> None:
        if self.world is not None:
            self.world.close()
        self.api.shutdown()
        self.api.server_close()
        self.mp.undo()

    # The Authorization values of Kimi Platform requests that were not its own key.
    def wrong_keys(self) -> list[str]:
        from tests.support import kimi_standin

        want = "Bearer " + kimi_standin.PLATFORM_KEY
        return [r["headers"].get("Authorization", "") for r in self.api.seen
                if r["headers"].get("Authorization", "") != want]


# Runs one scenario under `root`.
# Returns: its run directory.
# Errors: AssertionError when the name is not "glm-coding-lead", when a helper did not finish, or
#   when a stand-in saw something the scenario did not script (an unscripted request, a request
#   from outside the plan's account, a wrong key).
def run_scenario(root: Path, name: str, *, config=None) -> Path:
    from harness.agents.schemas import BuilderOut
    from harness.config import load_config
    from harness.models import Role
    from harness.record import events
    from harness.workflow import definition as workflow_def
    assert name == "glm-coding-lead", name
    root.mkdir(parents=True, exist_ok=True)
    plan_ = Plan()
    script(plan_, name)
    env = Environment(root, plan_)
    try:
        cfg = config or load_config(ROOT / "config/pipeline.yaml", mode="trial")
        w = Hierarchy(root, cfg, run_id=f"run-{name}", models=(KIMI["model"],))
        started = time.monotonic()
        definition = definition_of(name, config=cfg)
        sha = workflow_def.save(w.run_dir, definition)
        w.record_start(objective=TASK, workflow_sha256=sha)
        w.audit.record(events.TicketSource(origin="file", detail="the scenario's ticket"))
        w.audit.record(events.Plan(tickets=[{"id": "T-1", "problem": TASK}], ticket_path=""))
        w.audit.record(events.TicketValidated(ticket_id="T-1"))
        w.audit.record(events.RoundStart(ticket_id="T-1", round=1))
        lead_model = GLM_PLAN["model"]
        out, _ = w.run(
            agents=definition["parameters"]["agents"], limits=dlg.Limits(
                enabled=True, max_depth=1, max_children=4, concurrency=2), stage="build", role=Role.BUILDER, spec=fast_spec(lead_model),
            message=TASK, response_schema=BuilderOut, builder_id="builder-a",
            workspace=w.wt.path, resume_dir=w.conversations)
        assert out is not None and out.implemented
        assert {n.status for n in w.tree.nodes.values()} == {"done"}, {
            i: (n.status, n.error[:300]) for i, n in w.tree.nodes.items()}
        helpers = w.tree.integrated_by("builder-a", round=1)
        w.audit.record(events.Build(
            ticket_id="T-1", round=1, branch=w.wt.branch, candidate_id="candidate-a",
            builder_id="builder-a", model=lead_model, family="zai", approach="A1",
            files=["src/paginate.py", "tests/test_paginate.py"], lines_changed=12,
            diff_sha256="0" * 64, tests_passed=True, failing_tests=[], flaky_suspected=False,
            base_ref="HEAD", base_is_root=False, secret_findings=[], dependency_changes=[],
            efficacy_outcome="verified", efficacy_detail="", efficacy_already_failing=[],
            unrelated_observations=[], injection_attempt_reported=False, changed_tests=[],
            helpers=[{"node": h["node"], "model": h["model"], "family": h["family"],
                      "commit": h["commit"], "route": h["route"]} for h in helpers]))
        w.audit.record(events.TicketOutcome(ticket_id="T-1", status="awaiting_approval",
                                            rounds_used=1))
        w.audit.record(events.RunEnd(spend=events.Spend(**w.ledger.summary()),
                                     active_seconds=round(time.monotonic() - started, 1)))
        assert plan_.errors == [], plan_.errors
        assert env.wrong_keys() == []
        assert env.world is None or env.world.foreign == []
        return w.run_dir
    finally:
        env.close()


# Runs the scenarios `which` names ("glm-coding" or "both"; both name the one GLM Coding Plan lead
# scenario), each under its own folder of `root`.
# Returns: scenario name to run directory.
def run_all(root: Path, which: str = "both") -> dict[str, Path]:
    names = {"glm-coding": ["glm-coding-lead"], "both": ["glm-coding-lead"]}[which]
    return {n: run_scenario(root / n, n) for n in names}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(f"usage: python -m {__spec__.name if __spec__ else 'tests.support.glm_delegation_scenario'} "
                         "<new output directory> [glm-coding|both]")
    target = Path(sys.argv[1])
    for scenario, run_dir in run_all(target, sys.argv[2] if len(sys.argv) > 2 else "both").items():
        print(f"{scenario}: run {run_dir.name} in {run_dir.parent}")
