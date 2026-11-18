# tests/support/demo_scenarios.py
# Purpose: Run records for the demo walkthrough that its scripted agents cannot make (chain fallback and exhaustion, a picture).
# Used by: tests/support/recovery_world.py (runs it as `python -m tests.support.demo_scenarios`),
#   scripts/demo_walkthrough.py, tests/journeys/test_demo_walkthrough_lanes.py,
#   tests/support/recovery_run_world.py, tests/execution/test_resume_reconnect_run.py and 3 other
#   test modules.
# Chain fallback and exhaustion from the GLM Coding Plan, and a task with a picture. Each scenario
# runs the production path against local stand-ins and leaves its records where the page reads
# them, in a directory of its own (the demo copies them into its runs root; nothing here writes to a
# real provider, a real account or any directory outside `root`):
# * `chain-fallback`: a builder whose primary is the GLM Coding Plan (the pinned Claude Code against
#   the stand-in coding endpoint) and whose saved backup is the Kimi Platform (the GLM API is not
#   supported, so it is never a backup). The plan answers with Z.ai's own usage-limit refusal, the
#   chain moves to the backup within the approved allowance, and the work finishes there.
# * `chain-exhausted`: the same chain, and the backup is out of balance too. Every entry is limited,
#   so the run pauses at the limit with its work saved (a checkpoint), written by the pipeline's own
#   recorder.
# * `chain-blocked`: the same chain, with an approved allowance (BLOCKED_USD) too small for one call
#   on the paid backup to be admitted. The plan's limit pauses the run, nothing is sent to the API,
#   and the record says which check refused the backup and what the call needed. The one allowance
#   is the same figure in the saved definition, the ledger and the pause's checkpoint.
# * `chain-failed`: the same chain, with Z.ai refusing the plan's key and the Kimi Platform refusing
#   its own: nothing is limited, every entry is unavailable and no backup is left. A refused key is
#   not an application failure: the run pauses through the plan-limit lifecycle with its work saved,
#   and says which connection needs its credentials (harness.agents.chain.exhausted). It carries no
#   reset time, so it waits for the person; the connections it reads are the page's own.
# * `glm`: the GLM Coding Plan delegation scenario of tests/support/glm_delegation_scenario.py (a
#   Lead Builder on the Coding Plan with a helper on the plan and one on the Kimi Platform), with the
#   reviewers' connections saved as well.
# * `vision`: a conversation whose Task Planner is a Kimi Platform model (it reads images) and whose
#   person attached a picture. The planner is sent the picture as an image and writes what the task
#   needs of it; a run of the task keeps the picture. The stand-in records what each request
#   carried, so the run shows that the planner saw the picture and the builder received text only.
#     python -m tests.support.demo_scenarios chain-fallback ROOT
#     python -m tests.support.demo_scenarios vision ROOT --tickets T --runs R --repo REPO [--no-run]
# The chain scenarios need the pinned Claude Code (vision needs none); with it missing, a scenario
# raises Skipped (exit code 3 from the command line).

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
# The GLM API is not supported: no scenario puts an agent on it.
GLM = {"route": "glm", "model": "glm/glm-5.3"}
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
OPENAI = {"route": "openai", "model": "openai/gpt-5.6-terra"}
CLAUDE = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
KINDS = ("chain-fallback", "chain-exhausted", "chain-blocked", "chain-failed")
# The allowance approved for the blocked scenario: less than one Kimi Platform
# call needs to be admitted (about $0.24 at the pinned price table), and enough
# that one approval within the run's bounds (continuation.recovery) covers it.
BLOCKED_USD = 0.15
IDS = {"chain-fallback": "run-demo-chain-fallback", "chain-exhausted": "run-demo-chain-exhausted",
       "chain-blocked": "run-demo-chain-blocked", "chain-failed": "run-demo-failed",
       "vision": "run-demo-vision-kimi"}
TASKS = {
    "chain-fallback": "Count a partial last page; the GLM Coding Plan hits its limit and the "
                      "Kimi Platform backup finishes it",
    "chain-exhausted": "Count a partial last page; the GLM Coding Plan and its Kimi Platform "
                       "backup are both out of allowance",
    "chain-blocked": "Count a partial last page; the plan is at its limit and the paid backup "
                     "is not admitted",
    "chain-failed": "Count a partial last page; the keys were refused on both connections",
}


# A builder's own report of the work it did.
def built() -> tuple[str, dict]:
    from tests.support.delegation_world import finish

    return finish(implemented=True, no_change_needed=False, abstain_reason="", blocked_reason="",
                  what_changed="Integer ceiling division, so a partial last page counts, and "
                               "a ValueError for per_page below 1.",
                  test_added="test_a_partial_last_page_counts", unrelated_observations=[])


# Raised when the pinned runtime a scenario needs is not installed here.
class Skipped(RuntimeError):
    pass


# Saves the connections the reviewers of a GLM-built candidate are on (OpenAI and Anthropic) the
# way a person saves a key (no request is made). A builder's entry is held to the reviewers it
# leaves: a GLM model is not used where no connected model of another family is left to review what
# it writes.
def connect_reviewers() -> None:
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    for route in ("openai", "anthropic"):
        provider_keys.save(route, provider_standin.GOOD[route])


# Runs the GLM Coding Plan delegation scenario of tests/support/glm_delegation_scenario.py (run_all
# with `which`), with the reviewers' connections saved too (connect_reviewers).
# Returns: each run's directory by scenario name.
# Errors: Skipped without the pinned Claude Code.
def glm_delegation(root: Path, which: str = "both") -> dict[str, Path]:
    from tests.support import glm_delegation_scenario as gds

    _need_claude()
    original = gds.Environment.__init__

    # The scenario Environment's constructor, then the reviewers' connections.
    def connected(self, *args, **kw):
        original(self, *args, **kw)
        connect_reviewers()

    gds.Environment.__init__ = connected
    try:
        return gds.run_all(root, which)
    finally:
        gds.Environment.__init__ = original


# Checks that the pinned Claude Code is installed.
# Errors: Skipped when the pinned Claude Code is not installed.
def _need_claude() -> None:
    from tests.support.claude_fixture import real_claude

    if real_claude() is None:
        raise Skipped("the pinned Claude Code is not installed (./setup.sh install claude-code)")


# --------------------------------------------------------------------- the chains

# The run's definition as the product freezes it: Builder A on the GLM Coding Plan with the Kimi
# Platform as its saved backup; the rest of the team on OpenAI and Anthropic (a candidate written by
# GLM is reviewed by another family); the allowance approved at `allowance`.
# Errors: AssertionError when the parameters do not check.
def _definition(kind: str, config, allowance: float = 0.5) -> dict:
    from harness.workflow import v4

    params = v4.build_parameters(config, builders=1)
    for slot, a in params["agents"].items():
        a["chain"] = [CLAUDE if slot == "design-reviewer" else OPENAI]
    params["agents"]["builder-a"]["chain"] = [GLM_PLAN, KIMI]
    # Documentation builds the change too: of the builder's family, so the
    # reviewers (OpenAI, Anthropic) stay independent of both.
    params["agents"]["documentation"]["chain"] = [KIMI]
    params["allowance_approved"] = True
    params["run_usd"] = allowance
    problems = v4.check_parameters(params, config, CONFIG)
    assert not problems, [(p.path, p.message) for p in problems]
    return v4.canonical(params, config, CONFIG)


# Runs one chain scenario (`kind`, one of KINDS) under `root`.
# Returns: its run directory.
# Errors: AssertionError for an unknown kind, unscripted requests, foreign hosts or a fallback that
#   did not finish; Skipped without the pinned Claude Code; the call's own error for chain-fallback.
def chain_run(root: Path, kind: str, *, run_id: str = "") -> Path:
    from harness import delegation as dlg
    from harness.agents.schemas import BuilderOut
    from harness.config import load_config
    from harness.models import Role
    from harness.record import checkpoints, events
    from harness.workflow import definition as workflow_def
    from tests.support import zai_coding_world as zcw
    from tests.support.delegation_world import Always, Hierarchy, Plan, call, fast_spec
    from tests.support.glm_delegation_scenario import (
        FIXED,
        TASK,
        TEST,
        Environment,
        _write,
    )

    assert kind in KINDS, kind
    _need_claude()
    root.mkdir(parents=True, exist_ok=True)
    run_id = run_id or IDS[kind]
    reset = time.time() + 3 * 3600
    plan_ = Plan()
    # The plan answers with Z.ai's own usage-limit refusal (business code 1308,
    # with the reset time Z.ai words), every time Claude Code retries.
    plan_.agent("Add total_pages", Always(zcw.limit("1308", window="5 hour", reset_at=reset)),
                on="glm-coding")
    if kind == "chain-fallback":
        plan_.agent("Add total_pages",
                    call("terminal", command=_write("src/paginate.py", FIXED)),
                    call("terminal", command=_write("tests/test_paginate.py", TEST)), built(),
                    on="kimi")
    elif kind == "chain-failed":
        # Z.ai refuses the plan's key (business code 1000) and the Kimi Platform
        # its own: nothing is limited, the connections are unusable, and no
        # backup is left.
        plan_ = Plan()
        plan_.agent("Add total_pages", Always(zcw.refusal("1000", "Authentication Failed")),
                    on="glm-coding")
        plan_.agent("Add total_pages", Always({"status": 401, "error": {
            "type": "invalid_authentication_error", "message": "Invalid Authentication"}}),
            on="kimi")
    elif kind == "chain-exhausted":
        # Kimi's answer for a balance that is used up, to every request.
        plan_.agent("Add total_pages", Always({"status": 429, "error": {
            "type": "exceeded_current_quota_error",
            "message": "Your account is suspended due to insufficient balance"}}), on="kimi")
    env = Environment(root, plan_, plan=True)
    connect_reviewers()
    try:
        cfg = load_config(CONFIG, mode="trial")
        # An approved allowance too small for one paid call: the backup is asked of
        # the ledger and refused (chain-blocked); the others have what they need.
        # The definition, the ledger and the billing all carry this one figure.
        ceiling = BLOCKED_USD if kind == "chain-blocked" else 0.5
        w = Hierarchy(root, cfg, run_id=run_id, ceiling=ceiling, models=(KIMI["model"],))
        started = time.monotonic()
        definition = _definition(kind, cfg, ceiling)
        agents = definition["parameters"]["agents"]
        sha = workflow_def.save(w.run_dir, definition)
        w.record_start(objective=TASKS[kind], workflow_sha256=sha)
        w.audit.record(events.TicketSource(origin="file", detail="the scenario's ticket"))
        w.audit.record(events.Plan(tickets=[{"id": "T-1", "problem": TASKS[kind]}], ticket_path=""))
        w.audit.record(events.TicketValidated(ticket_id="T-1"))
        w.audit.record(events.RoundStart(ticket_id="T-1", round=1))
        billing = w.billing(agents, allowance=ceiling)
        tokens = (checkpoints.RUN_DIR.set(w.run_dir), checkpoints.MODE.set("checkpoint"),
                  checkpoints.ENVELOPE.set(ceiling), checkpoints.WORKFLOW_SHA.set(sha))
        try:
            try:
                # Its conversation persisted where a run keeps it (<run>/conversations), which
                # a resume continues from.
                out, _ = w.run(
                    agents=agents, limits=dlg.Limits(enabled=False), billing=billing,
                    stage="build", role=Role.BUILDER, spec=fast_spec(GLM_PLAN["model"]),
                    message=TASK, response_schema=BuilderOut, builder_id="builder-a",
                    workspace=w.wt.path, resume_dir=w.conversations)
            except Exception as stop:   # a stop the lifecycle records; anything else re-raises
                if kind == "chain-fallback":
                    raise
                _stopped(w, stop, billing)
                out = None
        finally:
            for var, token in zip((checkpoints.RUN_DIR, checkpoints.MODE, checkpoints.ENVELOPE,
                                   checkpoints.WORKFLOW_SHA), tokens, strict=True):
                var.reset(token)
        if kind == "chain-fallback":
            assert out is not None and out.implemented, "the backup finished the work"
            w.audit.record(events.Build(
                ticket_id="T-1", round=1, branch=w.wt.branch, candidate_id="candidate-a",
                builder_id="builder-a", model=KIMI["model"], family="moonshot", approach="A1",
                files=["src/paginate.py", "tests/test_paginate.py"], lines_changed=12,
                diff_sha256="0" * 64, tests_passed=True, failing_tests=[], flaky_suspected=False,
                base_ref="HEAD", base_is_root=False, secret_findings=[], dependency_changes=[],
                efficacy_outcome="verified", efficacy_detail="", efficacy_already_failing=[],
                unrelated_observations=[], injection_attempt_reported=False, changed_tests=[],
                helpers=[]))
            w.audit.record(events.TicketOutcome(ticket_id="T-1", status="awaiting_approval",
                                                rounds_used=1))
        w.audit.record(events.RunEnd(spend=events.Spend(**w.ledger.summary()),
                                     active_seconds=round(time.monotonic() - started, 1)))
        assert plan_.errors == [], plan_.errors
        assert env.world is None or env.world.foreign == []
        return w.run_dir
    finally:
        env.close()


# Records a stop that reached the run's end through the run's own lifecycle: the pipeline's
# recorder writes the checkpoint and the outcome (a plan limit and a spending stop each as the
# product records them).
# Errors: re-raises `stop` when it is neither a plan stop (checkpoint_extra) nor BudgetExceeded.
def _stopped(w, stop, billing) -> None:
    from harness import pipeline
    from harness.subscription import policy

    if not hasattr(stop, "checkpoint_extra") and not _is_budget(stop):
        raise stop
    token = policy.BILLING.set(billing)
    try:
        ticket = type("Ticket", (), {"id": "T-1"})()
        pipeline._record_budget_stop(w.audit, ticket, stop, round_no=1, stage="build",
                                     rounds_used=1, ledger=w.ledger)
    finally:
        policy.BILLING.reset(token)


# Whether `stop` is a BudgetExceeded.
def _is_budget(stop) -> bool:
    from harness.record.budget import BudgetExceeded

    return isinstance(stop, BudgetExceeded)


# ----------------------------------------------------------------------- a picture

VISION_OBJECTIVE = "A test fails in the screenshot I attached: a partial last page is not counted"


# A screenshot of a failing test run, drawn on the spot (PNG bytes).
def _terminal_picture() -> bytes:
    import io

    from PIL import Image, ImageDraw, ImageFont

    lines = ["$ python -m pytest -q", "..F", "",
             "=========================== FAILURES ===========================",
             "____________ test_a_partial_last_page_counts ____________", "",
             "    def test_a_partial_last_page_counts():",
             ">       assert total_pages([1, 2, 3], 2) == 2",
             "E       assert 1 == 2", "",
             "test_paginate.py:9: AssertionError",
             "FAILED test_paginate.py::test_a_partial_last_page_counts - assert 1 == 2",
             "1 failed, 2 passed in 0.04s"]
    font = ImageFont.load_default(size=20)
    im = Image.new("RGB", (1180, 40 + 30 * len(lines)), (24, 26, 32))
    draw = ImageDraw.Draw(im)
    for i, line in enumerate(lines):
        draw.text((24, 20 + 30 * i), line, fill=(235, 90, 90) if line.startswith(("E ", "FAILED"))
                  else (214, 218, 224), font=font)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


# Runs the vision scenario: the conversation, the task-writing run and (with `build`) a run of the
# task, under `tickets` and `runs`. The demo starts its own run of the task through the setup page's
# path instead (build=False).
# Returns: {"conversation", "task_run", "run"} ids ("run" only with `build`).
# Errors: AssertionError when a stand-in saw a picture it must not, or the task or run did not finish.
# Side effects: process-wide environment changes through its own MonkeyPatch, undone at the end.
def vision(root: Path, *, tickets: Path, runs: Path, repo: Path, build: bool = True) -> dict:
    import asyncio

    import pytest

    from harness import delegation as dlg
    from harness.agents import spec
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec, load_config
    from harness.decide import image_inspection, spec_session
    from harness.models import Role
    from harness.record import events
    from harness.runtime import credentials, provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.workflow import definition as workflow_def
    from harness.workflow import v4
    from tests.support import kimi_standin
    from tests.support.delegation_world import Hierarchy, Plan, call
    from tests.support.glm_delegation_scenario import FIXED, TEST, _write
    from tests.support.vision_world import send, upload

    root.mkdir(parents=True, exist_ok=True)
    mp = pytest.MonkeyPatch()
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        mp.setenv(name, str(root / name.lower()))
    # The earlier (XDG) layout, explicitly: by default everything would be in
    # the checkout's own haskap-data (harness.paths), the person's.
    mp.setenv("HASKAP_LAYOUT", "xdg")
    mp.delenv("HASKAP_HOME", raising=False)
    # Every place a run keeps something is the scenario's own: the archive and
    # the home relative copy and project roots resolve under, never the
    # person's (~/haskap-runs, ~/haskap-*), whoever starts it.
    mp.setenv("HASKAP_ARCHIVE_ROOT", str(root / "archive"))
    mp.setenv("HASKAP_ROOTS_HOME", str(root / "home"))
    mp.delenv("HASKAP_DATA_HOME", raising=False)
    mp.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
    mp.setenv("HASKAP_LOCAL_ONLY", "1")
    for name in ("ANTHROPIC_API_KEY", "ZAI_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY"):
        mp.delenv(name, raising=False)
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        mp.setenv(name, "haskap-scenario")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        mp.setenv(name, "scenario@haskap.invalid")
    kimi_api = kimi_standin.start()
    mp.setitem(proxy_mod.UPSTREAM, "kimi", kimi_api.base + "/v1")
    mp.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)

    # Both connections saved the way a person saves a key.
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    connect_reviewers()
    try:
        cfg = load_config(CONFIG, mode="trial").model_copy(update={"repo_path": repo,
                                                                    "runs_root": runs})
        kimi_spec = ModelSpec(model=KIMI["model"], api_key_env="KIMI_API_KEY", temperature=1.0,
                              max_output_tokens=4000, num_retries=0)
        cfg = cfg.model_copy(update={"roles": {**cfg.roles, Role.SPEC: kimi_spec}})
        session = spec_session.Session(
            session_id=spec_session.new_session_id(), objective=VISION_OBJECTIVE,
            repo_path=str(repo), mode="trial", request_id="req-demo-vision-open",
            planner={"model": KIMI["model"], "name": "Kimi K3", "route": "kimi",
                     "route_name": "Kimi Platform", "route_kind": "api", "profile": "spec",
                     "chain": [dict(KIMI)],
                     "unavailable_at_open": [], "allowance_usd": 2.0,
                     "authorized_at": time.time()})
        spec_session.save(session, tickets)
        shot = upload(tickets, "failing-test.png", _terminal_picture())
        send(tickets, session, VISION_OBJECTIVE, shot)
        # The Task Planner (on the Kimi Platform) is sent the picture itself.
        kimi_api.script = lambda body: {"tool_call": ("finish", {
            "message": "done", "ready": True,
            "reply": "**The task is ready.** A partial last page counts, as the failing test in "
                     "your screenshot expects.",
            "ticket": {"id": "T-1",
                       "problem": "`total_pages(items, per_page)` in `src/paginate.py` drops a "
                                  "partial last page: the failing run in `failing-test.png` shows "
                                  "`total_pages([1, 2, 3], 2)` returning 1. Make a partial last "
                                  "page count and keep the regression test.",
                       "expected_files": ["src/paginate.py", "test_paginate.py"],
                       "definition_of_done": "1. total_pages([1, 2, 3], 2) == 2. 2. The suite "
                                             "passes.",
                       "acceptance_criteria": ["total_pages([1, 2, 3], 2) == 2",
                                               "The suite passes."]}})}
        spec_run = "run-demo-vision-task"

        # Advances the conversation one Task Planner turn.
        async def drive(tracer, ledger):
            return await spec.advance(
                session=spec_session.load(tickets, session.session_id), config=cfg,
                config_path=CONFIG, tickets_root=tickets, tracer=tracer, ledger=ledger)

        done = asyncio.run(spec.metered_run(
            session=spec_session.load(tickets, session.session_id), run_id=spec_run, config=cfg,
            config_path=CONFIG, tickets_root=tickets, drive=drive))
        assert done.status == "ready", done.problems
        # What the stand-in saw: the planner's requests carried the picture.
        asked = _kimi_posts(kimi_api)
        assert asked and all("data:image" in json.dumps(p["body"]) for p in asked)
        seen = len(asked)
        ticket_path = done.ticket_path
        assert ticket_path, "the task was written"
        if not build:
            return {"conversation": session.session_id, "task_run": spec_run}
        # A run of the task: the mixed team's builder is a Kimi Platform model,
        # handed the task in text. The picture is kept with the run.
        build_run = IDS["vision"]
        plan_ = Plan()
        plan_.agent("Count a partial last page",
                    call("terminal", command=_write("src/paginate.py", FIXED)),
                    call("terminal", command=_write("tests/test_paginate.py", TEST)), built())
        kimi_api.script = plan_.kimi
        w = Hierarchy(root, cfg.model_copy(update={"repo_path": root / "copy"}),
                      run_id=build_run, models=(KIMI["model"],))
        params = v4.build_parameters(load_config(CONFIG, mode="trial"),
                                     ["prepare", "implement", "browser-validation",
                                      "browser-screenshots", "independent-review"], builders=1)
        for slot, a in params["agents"].items():
            a["chain"] = [CLAUDE if slot in ("design-reviewer", "visual-inspector",
                                             "browser-acceptance") else OPENAI]
        params["agents"]["builder-a"]["chain"] = [KIMI]
        params["agents"]["documentation"]["chain"] = [KIMI]
        params["agents"]["research"]["chain"] = [KIMI]
        params["allowance_approved"] = True
        definition = v4.canonical(params, load_config(CONFIG, mode="trial"), CONFIG)
        sha = workflow_def.save(w.run_dir, definition)
        audit = w.audit
        w.record_start(objective=VISION_OBJECTIVE, workflow_sha256=sha, ticket_path=str(ticket_path))
        audit.record(events.TicketSource(origin="file", detail="the conversation's task"))
        image_inspection.link_into_run(tickets_root=tickets, ticket_path=ticket_path,
                                       run_dir=w.run_dir)
        audit.record(events.Plan(tickets=[{"id": "T-1", "problem": VISION_OBJECTIVE}],
                                 ticket_path=str(ticket_path)))
        audit.record(events.TicketValidated(ticket_id="T-1"))
        audit.record(events.RoundStart(ticket_id="T-1", round=1))
        started = time.monotonic()
        message = ("Count a partial last page.\n\n" + Path(ticket_path).read_text(encoding="utf-8"))
        out, _ = w.run(
            agents=definition["parameters"]["agents"], limits=dlg.Limits(enabled=False),
            stage="build", role=Role.BUILDER, spec=kimi_spec_for(), message=message,
            response_schema=BuilderOut, builder_id="builder-a", workspace=w.wt.path,
            resume_dir=w.conversations)
        assert out is not None and out.implemented
        audit.record(events.Build(
            ticket_id="T-1", round=1, branch=w.wt.branch, candidate_id="candidate-a",
            builder_id="builder-a", model=KIMI["model"], family="moonshot", approach="A1",
            files=["src/paginate.py", "tests/test_paginate.py"], lines_changed=12,
            diff_sha256="0" * 64, tests_passed=True, failing_tests=[], flaky_suspected=False,
            base_ref="HEAD", base_is_root=False, secret_findings=[], dependency_changes=[],
            efficacy_outcome="verified", efficacy_detail="", efficacy_already_failing=[],
            unrelated_observations=[], injection_attempt_reported=False, changed_tests=[],
            helpers=[]))
        audit.record(events.TicketOutcome(ticket_id="T-1", status="awaiting_approval",
                                          rounds_used=1))
        audit.record(events.RunEnd(spend=events.Spend(**w.ledger.summary()),
                                   active_seconds=round(time.monotonic() - started, 1)))
        assert plan_.errors == [], plan_.errors
        # The builder's requests carried no picture.
        for post in _kimi_posts(kimi_api)[seen:]:
            assert "data:image" not in json.dumps(post["body"])
        shutil.copytree(w.run_dir, runs / build_run, dirs_exist_ok=True)
        return {"conversation": session.session_id, "task_run": spec_run, "run": build_run}
    finally:
        kimi_api.shutdown()
        kimi_api.server_close()
        mp.undo()


# The chat requests the Kimi Platform stand-in received.
def _kimi_posts(srv) -> list[dict]:
    return [r for r in srv.seen if r["method"] == "POST" and r["path"] == "/v1/chat/completions"]


# The fast-failing ModelSpec for the Kimi Platform model.
def kimi_spec_for():
    from tests.support.delegation_world import fast_spec

    return fast_spec(KIMI["model"])


# ------------------------------------------------------------------------ the CLI

# The command line: runs the scenario named by argv under ROOT in the xdg layout under ROOT.
# Returns: 0, or 3 when the scenario was skipped.
def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("scenario", choices=[*KINDS, "vision", "glm"])
    p.add_argument("root", type=Path)
    p.add_argument("which", nargs="?", default="both", help="for glm: glm-coding (or both)")
    p.add_argument("--run-id", default="")
    p.add_argument("--tickets", type=Path, default=None)
    p.add_argument("--runs", type=Path, default=None)
    p.add_argument("--repo", type=Path, default=None)
    p.add_argument("--no-run", action="store_true", help="for vision: the task only, no run of it")
    args = p.parse_args(argv)
    # First: this process's places are the scenario's own (the earlier layout
    # under its root), never the checkout's haskap-data, whoever started it
    # and with whatever environment (harness.paths).
    os.environ.update({"HASKAP_LAYOUT": "xdg", "HASKAP_HOME": str(args.root / "haskap_home"),
                       **{n: str(args.root / n.lower()) for n in (
                           "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")}})
    os.environ.pop("HASKAP_DATA_HOME", None)
    try:
        if args.scenario == "vision":
            made = vision(args.root, tickets=args.tickets or args.root / "tickets",
                          runs=args.runs or args.root / "runs", repo=args.repo or args.root / "repo",
                          build=not args.no_run)
            print(json.dumps(made))
            return 0
        if args.scenario == "glm":
            for name, run_dir in glm_delegation(args.root, args.which).items():
                print(f"{name}: run {run_dir.name} in {run_dir.parent}")
            return 0
        run_dir = chain_run(args.root, args.scenario, run_id=args.run_id)
    except Skipped as why:
        print(f"skipped: {why}")
        return 3
    print(f"{args.scenario}: run {run_dir.name} in {run_dir.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
