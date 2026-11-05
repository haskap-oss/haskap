# dev/tools/demo_walkthrough.py
# Purpose: Serves the real UI on scripted agents and local stand-ins, with demo runs prepared in every state.
# Used by: Makefile target `demo`; no harness or scripts importer; 18 test modules import it
#   for its helpers (tests/journeys/test_demo_startup.py, tests/journeys/test_demo_revision.py,
#   tests/planning/test_specialists.py and others).
#
# The module docstring below is kept: main() uses its first line as the
# argparse description (--help).
"""A free walkthrough of the real UI on scripted agents and a stand-in GitHub.

    .venv/bin/python scripts/demo_walkthrough.py [--port 8790] [--data DIR] [--only-new]
    .venv/bin/python scripts/demo_walkthrough.py --prune-days N   # explicit cleanup

Everything is simulated and says so on every page: no provider is called,
nothing is pushed to GitHub, and all state lives in its session directory.
Each start makes a new one under $XDG_STATE_HOME/haskap-demo/sessions
(``$HASKAP_DEMO_HOME`` names another; never the installation's own
haskap-data, and never inside the checkout: a session holds reviewers'
snapshots and archived runs, which must sit outside every git tree), or
uses --data, which must be new or empty. No session is deleted at startup:
earlier sessions and their records stay until --prune-days removes those
older than N days, saying which. The demo reads no real credential and
reaches only local stand-ins (tests.support.standin.isolate). The UI server,
the page, the sandboxed spec turns and runs, the target's test suite, the
reviews' evidence re-runs, the final checks and publishing to the stand-in
are the product. So is signing in: the owner's email address and password,
then a code "emailed" to a simulated mailbox page on 127.0.0.1 (no email is
sent). The GLM Coding Plan runs the pinned
Claude Code against a simulated Z.ai coding endpoint (tests/support/zai_coding_world.py).
Continue with Kimi on the Kimi card
runs Haskap's Kimi Code CLI lifecycle with the stand-in CLI
(tests/support/kimi_cli_standin.py) against a simulated Kimi account whose
authorization page is on 127.0.0.1 (tests/support/kimi_world.py).

Before printing the address it prepares, through the same server calls the page
makes (the recommended setup resolved from the stand-in providers; the
conversations side by side, the runs one at a time): a two-builder run over
two rounds awaiting approval; the same task whose publication failed; a run
the reviewers blocked; a run stopped by you; a one-builder small change; one
whose diff is longer than the page previews; new code added as new files; a
run whose builder handed a part to a helper; a led run, where a Lead Builder
splits the change between two helpers and a Lead Reviewer has two helpers
inspect the candidate; the specialist runs on the demo's counter page (a web
feature repaired after failing browser acceptance, a browser validation with its
appearance check, a browser validation report, test-backed work, a run paused at its spending
threshold); where the pinned Claude Code is installed, a run whose builder
works on the simulated Claude subscription through it and two on the GLM
Coding Plan (one through to review, one paused at the plan's 5-hour limit);
and, where the pinned Codex runtime is installed, two runs on the simulated
ChatGPT plan at its usage limit: one paused (no backup), one moved to its
saved OpenAI API backup and finished. Then it turns on simulated delays for
what you start yourself. Request changes on the run awaiting approval is
answered on demand, nothing prepared for it: the scripted Task Planner plans
the revision from the feedback typed, and a revision run builds on the
candidate and is reviewed again (the startup line "revise" says where).

Beyond the scripted runs it adds these lanes, each under a stable name in the
dict ``main`` prepares and in
<data>/demo-lanes.json, which says for every lane whether it is a REAL RUNTIME
run (the pinned Claude Code or Codex really executed against a local stand-in),
a REAL one (the product's own path with the models scripted or stood in) or a
SIMULATED record (written through the real audit and event writers):

  profiles          the recommended setup on the subscriptions alone (the page's
                    preview and Apply, the API connections turned off meanwhile):
                    no run agent has a paid API backup, so a run's setup asks for
                    no API spending limit; over an earlier careful setup on API
                    keys across the seven connections, which Restore previous
                    profiles puts back (real); the Task Planner, revision planner
                    and Designer kept on the scripted API; Lead Researcher
                    and Research helper left unsaved; saved teams to start from,
                    two of them with paid routes chosen explicitly
  glm_coding_lead   GLM delegation: a Lead Builder on the GLM Coding Plan with a
                    helper on the plan and one on the Kimi Platform, through
                    review (real runtime)
  chain_fallback,   runs that move along their saved chain (real runtime): the
  chain_exhausted,  GLM Coding Plan at its limit, moved to the Kimi Platform and
  chain_blocked,    finished through review; the chain run out, paused with the
  chain_failed,     work saved; the paid backup not admitted by the run's API
  chain_plan_       spending limit; the keys refused on every route; and the
  fallback          ChatGPT plan moved to the OpenAI API through review
  vision_task,      a conversation with a picture, a Kimi Platform Task Planner
  vision_run        that is sent the picture, and a run of its task with a
                    Kimi Platform builder handed text only, through review (real,
                    on stand-ins)
  failed_turn,      a conversation turn the provider refused; two tasks to
  setup_task,       open the setup page on, one with a Lead Researcher and a
  led_task          Lead Builder proposed (real)
  interrupted,      a run whose process tree was killed while its builder worked
  restarted         (as when the computer is shut down), and the run that
                    continued it through Resume and finished through review (real)
  running,          simulated records for Troubleshooting: one still running (its
  historical,       heartbeat is kept by the demo), two from unsupported
  historical_old,   development versions (schema 6 and schema 3: not opened as
  damaged           runs, the record kept) and one with a damaged log line
  graph_nested      a simulated resumed delegated run with nested helpers at
                    work, for the Graph view (tests/support/graph_world.py)
  cad_design        Design a CAD part from chat to approval (real CAD integration, model
                    answers SIMULATED): the real CAD kernel, Haskap's CAD check, the
                    CAD Reviewer's 3D tool and the Model view; the Task Planner,
                    CAD Builder and CAD Reviewer are scripted stand-ins
                    (tests/support/cad_standin.py). Skipped, with the repair
                    sentence, where the CAD tools are not installed

A lane whose runtime is not installed, or that cannot be made, is skipped with a
printed note; it never stops the demo. Every lane that is a run is started as the
setup page starts one, after the scripted runs (runs on one repository share its
working copy). ``--only-new`` prepares just these lanes (except the GLM and Claude
runs and chain_plan_fallback, which are made with the scripted runs), without the
scripted runs, for developing them.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The demo's switch files: in the checkout (git-ignored), which the agents'
# sandbox sees; its /tmp is private.
SWITCHES_ROOT = ROOT / ".demo"
# The stand-in Kimi Code CLI the demo runs in place of the pinned one
# (``HASKAP_KIMI_CLI``).
KIMI_CLI_STANDIN = ROOT / "tests" / "support" / "kimi_cli_standin.py"
sys.path.insert(0, str(ROOT))

BANNER = ("FREE DEMO, SIMULATED: scripted agents and a stand-in GitHub. No provider is "
          "called, nothing is published, and spend figures are placeholders.")
ANSWER = "An empty list has no pages. Below 1, raise ValueError."


# Polls pred every 0.2 s until it is truthy.
# Errors: Raises SystemExit naming what after timeout seconds.
def _wait(pred, what, timeout=900):
    t = time.monotonic()
    while not pred():
        if time.monotonic() - t > timeout:
            raise SystemExit(f"demo preparation timed out: {what}")
        time.sleep(0.2)


# Opens a conversation on objective through the server state, waits for its
# first spec turn, sends answer (ANSWER by default) and waits until the task is
# ready (rid prefixes the request ids).
# Returns: The loaded session.
def _conversation(state, objective, rid, answer=ANSWER):
    from harness.decide import spec_session

    # Returns: The session view when no turn is in flight or finishing, else None.
    def settled(sid):
        v = state.session_view(spec_session.load(state.tickets_root, sid))
        return v if not v["in_flight"] and not (v.get("turn") or {}).get("finishing") else None

    # Returns: Whether the settled session's task is ready.
    # Errors: SystemExit with the turn's own words when its turn failed (nothing would
    #   make it ready).
    def ready(sid):
        v = settled(sid) or {}
        turn = v.get("turn") or {}
        if turn.get("state") == "failed":
            # A traceback's cause is its last lines; keep both ends of a long one.
            why = str(turn.get("detail") or turn.get("error"))
            if len(why) > 900:
                why = why[:300] + " [...] " + why[-600:]
            raise SystemExit(f"demo preparation stopped: the turn of {objective!r} failed: {why}")
        return v.get("status") == "ready"

    _, s = state.open_conversation(objective, "trial", rid + "-open")
    sid = s["session_id"]
    _wait(lambda: settled(sid), "the first spec turn")
    state.answer(sid, answer, rid + "-answer")
    _wait(lambda: ready(sid), "the task")
    return spec_session.load(state.tickets_root, sid)


# Applies a run-specific edit: agent runs on these (route, model) entries for
# this run only; the saved profile is untouched.
def chain(params: dict, agent: str, *entries: tuple[str, str]) -> None:
    a = params["agents"][agent]
    a["chain"] = [{"route": r, "model": m} for r, m in entries]
    a["edited"] = True


# The workflows the lanes run, as blueprints (harness.workflow.blueprints), in
# the order they run: what the Task Planner proposes and the setup page edits.
CHANGE = ["prepare", "implement", "independent-review"]
TESTS_FIRST = ["prepare", "test-design", "implement", "independent-review"]
# Options are parts in the stack (harness.workflow.blueprints.OPTIONS): test-design is
# Build's Write tests first, browser-screenshots Test in a browser's Check appearance
# check.
WEB_FEATURE = ["prepare", "test-design", "implement", "browser-validation", "browser-screenshots",
               "independent-review"]
LOOK = ["browser-validation", "browser-screenshots"]
BROWSER_REPORT = ["browser-validation"]
VISUAL_CHANGE = ["prepare", "implement", "browser-validation", "browser-screenshots",
                 "independent-review"]


# Returns: params with the run's API spending limit set as the page sets it
#   (the amount typed is the approval), only when the server's routing summary
#   says the team has a paid API route.
def _limit_if_paid(state, params: dict) -> dict:
    first = state.workflow_check(parameters={**params, "allowance_approved": False}, version=4)
    paid = bool(((first.get("team") or {}).get("allowance") or {}).get("required"))
    return {**params, "allowance_approved": paid}


# Sets the Documentation agent's chain to the builder's models, unless a lane
# or team set it, so reviewers independent of the builder stay independent.
def _documentation_follows_builder(params: dict) -> None:
    agents_ = params.get("agents", {})
    doc, builder = agents_.get("documentation"), agents_.get("builder-a")
    if doc is not None and builder is not None and not doc.get("edited") and builder.get("chain"):
        doc["chain"] = [dict(x) for x in builder["chain"]]
        doc["edited"] = True


# Starts one run of conv's task as the setup page does: resolves the team from
# the saved profiles (builders, stack, variants, continuation; proposed: the
# workflow the Task Planner proposed, as Start on the Proposed plan), applies edit,
# sets the API spending limit where the team has a paid route, checks and
# starts it, then waits until a builder is at work (until_running) or until
# the run ended and its integrity validation is no longer pending. Asserts the
# setup and check pass.
# Returns: The run id.
def _run(state, conv, rid, builders=2, *, until_running=False, stack=None, edit=None,
         continuation="", variants=None, proposed=False):
    from harness.ui import reader

    # Two builders run the tests-first stack, one the plain change.
    stack = list(stack or (CHANGE if builders == 1 else TESTS_FIRST))
    # A lane whose builder leads helpers runs the lead's implementation.
    if (variants or {}).get("builder") == "lead-builder":
        stack = ["implement-delegated" if x == "implement" else x for x in stack]
    # The setup page's own resolution: the team from the person's saved profiles.
    # Leads only where a lane asks for them (``variants``).
    setup = state.setup(conv.session_id, builders=builders, continuation=continuation,
                        variants=variants if variants is not None else {},
                        stack=None if proposed else stack)
    assert setup["ok"] and not [m for m in setup["team"]["missing"] if m["blocks_start"]], setup
    params = setup["parameters"]
    if edit:
        edit(params)
    _documentation_follows_builder(params)
    params = _limit_if_paid(state, params)
    checked = state.workflow_check(parameters=params, version=4)
    assert checked["ok"], [(p.get("path"), p.get("message")) for p in checked.get("problems") or []]
    run = state.start_run(ticket_path=Path(conv.ticket_path).name,
                          mode=checked["definition"]["mode"],
                          workflow=checked["definition"], request_id=rid + "-run")
    run_dir = state.runs_root / run["run_id"]
    _wait(lambda: (run_dir / "audit.jsonl").exists(), "the run's record")
    if until_running:
        _wait(lambda: reader.live_view(run_dir)["progress"] and any(
            w["kind"] == "role" and w["role"] == "builder"
            for w in reader.live_view(run_dir)["progress"]["working"]), "a builder at work")
        return run["run_id"]
    _wait(lambda: not reader.live_view(run_dir)["running"], "the run's end")
    # And its post-run integrity validation, which follows the end: until it
    # completes the run is pending and cannot be approved.
    _wait(lambda: reader.integrity_of(run_dir)["state"] != "pending", "the run's validation")
    return run["run_id"]


# Turns on stand-in switches for this conversation's run alone
# (<name>@<its ticket>, read by tests.support.standin).
# Returns: The switch files written.
def _switched(ui, conv, *names: str) -> list[Path]:
    key = Path(conv.ticket_path).name
    on = [ui["switches"] / f"{name}@{key}" for name in names]
    for path in on:
        path.write_text("on")
    return on


# Prepares the scripted runs in every state (or the lanes named): saves the
# stand-in GitHub token and selects its repository, holds the conversations
# side by side and runs one at a time (runs on one repository share its
# working copy), each with its own switches; specialists adds
# _specialist_runs().
# Returns: {lane: run id}.
def prepare(state, ui, *, specialists: bool = False, lanes=None) -> dict:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from harness.decide import spec_session
    from harness.github import auth
    from harness.ui import reader
    from tests.support import standin

    auth.save_token(standin.TOKEN)                 # into the demo's own config directory
    assert state.github_select(standin.FULL)["ok"]
    one_at_a_time = threading.Lock()

    # Returns: run_id once its process has exited (it holds the working copy until
    #   then).
    def ended(run_id):
        # Until its process exits, the run holds the working copy.
        state.started[run_id].process.wait(timeout=300)
        return run_id

    # Returns: The run id of conv's run under the shared lock, with the given
    #   switches on for it.
    def run(conv, rid, *switches, **kw):
        on = _switched(ui, conv, *switches)
        try:
            with one_at_a_time:
                return ended(_run(state, conv, rid, **kw))
        finally:
            for path in on:
                path.unlink()

    # Returns: The run awaiting approval (two builders over two rounds).
    def ready():
        return run(_conversation(state, "Count a partial last page in total_pages", "req-demo-ready"),
                   "req-demo-ready")

    # Returns: The run whose publication was refused by the stand-in (pushes
    #   refused while it publishes).
    def publish_failed():
        conv = _conversation(state, "Count a partial last page, publication attempt", "req-demo-pub")
        with one_at_a_time:
            run_id = ended(_run(state, conv, "req-demo-pub"))
            refuse = ui["switches"] / f"publish-fail@{run_id}"
            refuse.write_text("refuse pushes")
            from tests.support.github_world import authorize_draft_pr

            started = authorize_draft_pr(state, run_id, standin.FULL)
            assert started.get("started"), started
            _wait(lambda: (p := reader.publication_of(state.runs_root / run_id)).get("state")
                  == "failed" and p.get("kind") != "interrupted", "the publication failure")
            refuse.unlink()
        return run_id

    # Returns: The run the reviewers blocked.
    def blocked():
        conv = _conversation(state, "Page count with an empty-list guarantee", "req-demo-block")
        return run(conv, "req-demo-block", "block", builders=1)          # reviewers block

    # Returns: The run stopped while its builder held.
    def stopped():
        conv = _conversation(state, "Page count fix, stopped midway", "req-demo-stop")
        on = _switched(ui, conv, "hold")                                # builders hold
        try:
            with one_at_a_time:
                run_id = _run(state, conv, "req-demo-stop", builders=1, until_running=True)
                state.stop_run(run_id)
                _wait(lambda: not reader.live_view(state.runs_root / run_id)["running"], "the stop")
                return ended(run_id)
        finally:
            for path in on:
                path.unlink()

    # Returns: The one-builder small change.
    def small():
        conv = _conversation(state, "Small fix: count a partial last page", "req-demo-small")
        return run(conv, "req-demo-small", "careful", builders=1)       # guards per_page at once

    # Returns: The run whose diff is longer than the page previews.
    def large():
        # A change whose diff is longer than the page previews.
        conv = _conversation(state, "Page counts, with a page-size table", "req-demo-large")
        return run(conv, "req-demo-large", "careful", "large", builders=1)

    # Returns: The run adding new code as new files (its first task draft refused
    #   and corrected within the turn).
    def new_feature():
        # New code: a snake game added as new files. The first draft of the
        # task is refused by the task check and corrected within the turn.
        _, s = state.open_conversation("Add a snake game to this repository", "trial",
                                       "req-demo-new-open")
        sid = s["session_id"]
        view = lambda: state.session_view(spec_session.load(state.tickets_root, sid))
        _wait(lambda: not view()["in_flight"] and view()["turns"][-1]["who"] != "human",
              "the new-feature task")
        with one_at_a_time:
            return ended(_run(state, spec_session.load(state.tickets_root, sid), "req-demo-new",
                              builders=1))

    # Returns: The run whose Lead Builder hands a test to a helper.
    def delegated():
        # The builder, running as the Lead Builder, hands the empty-list test
        # to a helper, which writes it in its own working copy, and merges it.
        conv = _conversation(state, "Count a partial last page; a helper adds the empty-list test",
                             "req-demo-delegate")
        return run(conv, "req-demo-delegate", "delegate", "careful", builders=1,
                   variants={"builder": "lead-builder"})

    # Returns: The led run: a Lead Builder with two helpers and a Lead Reviewer
    #   whose helpers inspect the candidate.
    def lead():
        # The team's builder runs as the Lead Builder and its architecture reviewer
        # as the Lead Reviewer (the catalogue's variants). The Lead Builder
        # gives the change and the tests to two helpers, integrates both and
        # tests the combined result; the Lead Reviewer has two helpers inspect
        # their own copies of the candidate and gives one verdict.
        conv = _conversation(state, "Count a partial last page, led: helpers build and inspect",
                             "req-demo-lead")

        return run(conv, "req-demo-lead", builders=1,
                   variants={"builder": "lead-builder", "reviewer-architecture": "lead-reviewer"})

    every = {"ready": ready, "publish_failed": publish_failed, "blocked": blocked,
             "stopped": stopped, "small": small, "large": large, "new_feature": new_feature,
             "delegated": delegated, "lead": lead}
    chosen = {name: every[name] for name in (lanes or every)}
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        started = {name: pool.submit(lane) for name, lane in chosen.items()}
        out = {name: f.result() for name, f in started.items()}
    if specialists:
        out.update(_specialist_runs(state))
    return out


# Connects the simulated ChatGPT plan and makes two runs that reach its usage
# limit, met by the real pinned Codex against the simulated plan:
# plan_limit (no backup: it pauses with its work saved) and
# chain_plan_fallback (its OpenAI API backup takes over and the run finishes
# through review). Reviewers are on another family's API. A failure of the
# second run is reported through skipped(lane, why) and leaves it out.
# Returns: {lane: run id}.
def _plan_runs(state, ui, plan_world, skipped=None) -> dict:
    plan_world.sign_in()
    sw = ui["switches"]

    # Returns: The run id of a one-builder run on the given chain, with the plan
    #   limit switch on while it starts.
    def run(objective, rid, *chain_entries):
        sw.joinpath("plan-limit").write_text("builder")
        sw.joinpath("plan-reset").write_text(str(int(time.time() + 3 * 3600)))
        try:
            conv = _conversation(state, objective, rid)

            # Puts the builder on the given chain entries and both reviewers on the
            # Anthropic API.
            def edit(p):
                # The builder on a GPT model, so the ChatGPT plan is what it uses
                # whichever other subscriptions are connected.
                chain(p, "builder-a", *chain_entries)
                chain(p, "security-reviewer", ("anthropic", "anthropic/claude-sonnet-5"))
                chain(p, "design-reviewer", ("anthropic", "anthropic/claude-sonnet-5"))

            return _run(state, conv, rid, builders=1, continuation="ask", until_running=False,
                        edit=edit)
        finally:
            sw.joinpath("plan-limit").unlink()
            sw.joinpath("plan-reset").unlink()

    import json

    # Returns: The ticket outcome statuses in the run's audit log.
    def status(run_id):
        audit = [json.loads(x) for x in (state.runs_root / run_id / "audit.jsonl").read_text().splitlines()]
        return [e["status"] for e in audit if e["event"] == "ticket_outcome"]

    plan = ("chatgpt", "openai/gpt-5.6-terra")
    paused = run("Count a partial last page, on the ChatGPT plan", "req-demo-plan", plan)
    assert status(paused) == ["paused_limit"], (paused, status(paused))
    out = {"plan_limit": paused}
    try:
        moved = run("Count a partial last page, when the ChatGPT plan reaches its limit and the "
                    "OpenAI API backup takes over", "req-demo-plan-fallback", plan,
                    ("openai", "openai/gpt-5.6-terra"))
        assert status(moved) == ["awaiting_approval"], (moved, status(moved))
        out["chain_plan_fallback"] = moved
    except Exception as exc:  # noqa: BLE001 - the extra lane is left out, said; the paused run stands
        if skipped is not None:
            skipped("chain_plan_fallback", f"{type(exc).__name__}: {str(exc)[:200]}")
    return out


# Signs in to the simulated Claude subscription through the pinned Claude
# Code's own sign-in (its page simulated) and makes a run whose builder works
# on it, reviewers on API keys, through to review with its integrity checked.
# Returns: {lane: run id}.
def _claude_run(state, claude_world) -> dict:
    from harness.subscription import claude_signin
    from tests.support.policy_lift import lifted

    # A person signs in at a terminal (docs/providers-policy.md); the demo
    # drives the same command through the page's dormant relay, lifted for
    # this one sign-in in this local-only process (honoured nowhere else).
    with lifted("claude-code:signin_relay"):
        view = claude_signin.start()
        claude_signin.submit(claude_world.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected", claude_signin.view()
    conv = _conversation(state, "Count a partial last page, on the Claude subscription",
                         "req-demo-claude")
    run_id = _run(state, conv, "req-demo-claude", builders=1, continuation="ask",
                  edit=lambda p: chain(p, "builder-a", ("claude-code", "anthropic/claude-sonnet-5")))
    import json

    from harness.ui import reader

    audit = [json.loads(x) for x in (state.runs_root / run_id / "audit.jsonl").read_text().splitlines()]
    status = [e["status"] for e in audit if e["event"] == "ticket_outcome"]
    assert status == ["awaiting_approval"], (run_id, status)
    assert reader.integrity_of(state.runs_root / run_id)["state"] == "passed", run_id
    return {"claude": run_id}


# Saves a Z.ai key for the simulated GLM Coding Plan and makes two runs whose
# builder works on it through the pinned Claude Code against a simulated Z.ai
# coding endpoint: one through to review, one that reaches the plan's 5-hour
# limit and pauses with its work saved. Reviewers are on another family's API.
# Returns: {lane: run id}.
def _glm_runs(state, world) -> dict:
    import json
    import time

    from harness.runtime import provider_keys
    from tests.support.zai_coding_world import KEY, limit

    provider_keys.save("glm-coding", KEY)

    # Puts the builder on the GLM Coding Plan and both reviewers on the OpenAI API
    # (a third family, since Documentation is on Anthropic).
    def edit(p):
        chain(p, "builder-a", ("glm-coding", "glm-coding/glm-5.3"))
        # Documentation contributes to the change on Anthropic, so the
        # reviewers are from a third family (the review rule).
        chain(p, "security-reviewer", ("openai", "openai/gpt-5.6-terra"))
        chain(p, "design-reviewer", ("openai", "openai/gpt-5.6-terra"))

    conv = _conversation(state, "Count a partial last page, on the GLM Coding Plan",
                         "req-demo-glm")
    ok = _run(state, conv, "req-demo-glm", builders=1, continuation="ask", edit=edit)
    audit = [json.loads(x) for x in (state.runs_root / ok / "audit.jsonl").read_text().splitlines()]
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"], ok
    conv = _conversation(state, "Count a partial last page, when the GLM Coding Plan is at its limit",
                         "req-demo-glm-limit")
    world.queue(*[limit("1308", window="5 hour", reset_at=time.time() + 3 * 3600)] * 4)
    try:
        paused = _run(state, conv, "req-demo-glm-limit", builders=1, continuation="ask",
                      until_running=False, edit=edit)
    finally:
        with world._lock:
            world.steps.clear()
    audit = [json.loads(x) for x in (state.runs_root / paused / "audit.jsonl").read_text().splitlines()]
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["paused_limit"], paused
    return {"glm": ok, "glm_limit": paused}


# Returns: The ticket outcome statuses in the run's audit log.
def _statuses(state, run_id: str) -> list[str]:
    import json

    audit = [json.loads(x) for x in (state.runs_root / run_id / "audit.jsonl").read_text().splitlines()]
    return [e["status"] for e in audit if e["event"] == "ticket_outcome"]


# The GLM lead lane's two assignments: the change for its helper on the GLM Coding
# Plan, the tests for its helper on the Kimi Platform (the scripted model answers
# that one by these words, tests/support/standin.py LEADS).
LEAD_CODE_TASK = ("Make total_pages in src/paginate.py count a partial last page with integer "
                  "ceiling division, and raise ValueError when per_page is below 1.")
LEAD_TESTS_TASK = ("Write tests in test_paginate.py for total_pages: a partial last page counts, "
                   "an empty list has 0 pages, and per_page below 1 raises ValueError.")
KIMI = ("kimi", "kimi/kimi-k3")
GLM_PLAN = ("glm-coding", "glm-coding/glm-5.3")
GPT = ("openai", "openai/gpt-5.6-terra")


# What the simulated Anthropic and Z.ai coding endpoints answer the pinned Claude
# Code: a Lead Builder (offered the delegate tool) hands the change to its helper
# on the plan and the tests to its helper on the Kimi Platform, takes both results,
# integrates them one at a time, runs the tests and reports; the helper on the plan
# writes the change and reports; the coordinator selects the candidate the reviews
# passed (its branch, named in its request). Every other request is answered as
# tests.support.claude_standin.run_answer answers it. One step per request: the
# step is chosen by how many tool calls the conversation already holds.
# Returns: The stand-in's step for the request.
def claude_answer(body: dict, n: int) -> dict:
    import json
    import re

    from tests.support import claude_standin as cs

    props = set(cs.answer_schema(body).get("properties") or {})
    tools = set(cs.tools_offered(body))
    done = [b for m in body.get("messages") or [] if m.get("role") == "assistant"
            and isinstance(m.get("content"), list) for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_use"]
    text = cs.text_of(body)

    # Returns: A call of Haskap's tool name with args.
    def tool(name, **args):
        return {"tool": cs.TOOL_PREFIX + name, "input": args}

    if "implemented" in props and cs.TOOL_PREFIX + "delegate" in tools:
        steps = [tool("delegate", operation="assign", agent="builder-a.code", wait=False,
                      task=LEAD_CODE_TASK, scope=["src/paginate.py"],
                      expected_output="The change and the files you touched.",
                      context="Another helper writes the tests in test_paginate.py."),
                 tool("delegate", operation="assign", agent="builder-a.tests", wait=False,
                      task=LEAD_TESTS_TASK, scope=["test_paginate.py"],
                      expected_output="The tests and the files you touched.",
                      context="Another helper is changing total_pages, so the new tests may "
                              "fail in your copy."),
                 tool("delegate", operation="results", wait=True)]
        if len(done) < len(steps):
            return steps[len(done)]
        ids = list(dict.fromkeys(re.findall(r'"id":\s*"(d[0-9]+)"', json.dumps(
            body.get("messages") or []).replace('\\"', '"'))))
        if len(done) - len(steps) < len(ids):
            return tool("delegate", operation="integrate", id=ids[len(done) - len(steps)])
        if len(done) == len(steps) + len(ids):
            return tool("terminal", command="python -B -m pytest -q -p no:cacheprovider "
                                            "test_paginate.py")
        return {"structured": cs.minimal(cs.answer_schema(body), value={
            "implemented": True,
            "what_changed": "Two helpers each did one part: the one on the GLM Coding Plan "
                            "changed total_pages in src/paginate.py (ceiling division, and "
                            "ValueError when per_page is below 1), the one on the Kimi Platform "
                            "wrote the tests in test_paginate.py. I integrated both and ran the "
                            "tests on the combined result: they pass.",
            "test_added": "test_a_partial_last_page_counts, test_an_empty_list_has_no_pages, "
                          "test_per_page_below_one_is_refused"})}
    if "action" in props and "selected_branches" in props:
        # The coordinator takes the candidate forward that the reviews passed.
        branches = re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)
        return {"structured": cs.minimal(cs.answer_schema(body), value={
            "action": "select" if branches else "cannot_decide",
            "selected_branches": branches[:1],
            "rationale": "The change passes both reviews and its tests; taking it forward."})}
    if "report" in props and LEAD_CODE_TASK[:60] in text:
        if not done:
            return tool("terminal", command=cs._write("src/paginate.py", cs._PAGINATE))
        return {"structured": cs.minimal(cs.answer_schema(body), value={
            "report": "total_pages now rounds up and refuses per_page below 1.",
            "findings": ["src/paginate.py: total_pages([1, 2, 3], 2) is 2"],
            "changed_files": ["src/paginate.py"]})}
    return cs.run_answer(body, n)


# Makes the lanes that move along a builder's saved chain, each a run of its own
# conversation started as the setup page starts it, the builder on the GLM Coding
# Plan (the pinned Claude Code against the simulated coding endpoint) with the Kimi
# Platform as its backup and the reviewers on the OpenAI API: chain_fallback (the
# plan at its 5-hour limit, the backup finishes, through review), chain_exhausted
# (the backup's balance used up too: paused with the work saved), chain_blocked (the
# run's API spending limit too small for one backup call: paused, nothing sent to
# the API) and chain_failed (both keys refused: paused, asking for the
# credentials). Each lane meets its own refusals: the account-level limit one lane
# records is cleared before the next, and after chain_failed both keys are saved
# again, as a person corrects a key. A lane that cannot be made is skipped in the
# manifest, saying why.
# Returns: {lane: run id}.
def _chain_runs(state, ui, world, manifest: Manifest) -> dict:
    from harness.runtime import provider_keys
    from tests.support.demo_scenarios import TASKS
    from tests.support.zai_coding_world import KEY, limit, refusal

    provider_keys.save("glm-coding", KEY)
    _connect_more()
    reset = time.time() + 3 * 3600

    # Puts the builder on the plan with its Kimi Platform backup and both reviewers
    # on the OpenAI API (a third family: Documentation follows the builder).
    def edit(p, run_usd=None):
        chain(p, "builder-a", GLM_PLAN, KIMI)
        chain(p, "security-reviewer", GPT)
        chain(p, "design-reviewer", GPT)
        if run_usd is not None:
            p["run_usd"] = run_usd

    limited = [limit("1308", window="5 hour", reset_at=reset)] * 4
    refused = [refusal("1000", "Authentication Failed")] * 4
    # (lane, what the plan answers, switches, API spending limit, stack, outcome); each lane's
    # task is the one its scenario names (tests.support.demo_scenarios.TASKS).
    # The blocked lane has no research stage, so the builder's backup is the run's
    # first paid call.
    lanes = [("chain_fallback", limited, (), None, None, "awaiting_approval"),
             ("chain_exhausted", limited, ("kimi-exhausted",), None, None, "paused_limit"),
             ("chain_blocked", limited, (), 0.15, ["implement", "independent-review"],
              "paused_limit"),
             ("chain_failed", refused, ("kimi-refused",), None, None, "paused_limit")]
    out = {}
    for lane, steps, switches, run_usd, stack, want in lanes:
        _clear_account_limits(manifest, say=False)
        if lane == "chain_failed":
            # The Kimi Platform key the person had then, refused; corrected afterwards.
            provider_keys.save("kimi", "sk-kimi-standin-refused-key-0009")
        try:
            conv = _conversation(state, TASKS[lane.replace("_", "-")], f"req-demo-{lane}")
            on = _switched(ui, conv, "careful", *switches)
            world.queue(*steps)
            try:
                run_id = _run(state, conv, f"req-demo-{lane}", builders=1, continuation="ask",
                              stack=stack, edit=lambda p, usd=run_usd: edit(p, usd))
            finally:
                with world._lock:
                    world.steps.clear()
                for path in on:
                    path.unlink()
                _clear_account_limits(manifest, say=False)
            got = _statuses(state, run_id)
            assert got == [want], (run_id, got)
            out[lane] = run_id
        except Exception as exc:  # noqa: BLE001 - a lane that cannot be made is left out, said
            manifest.skip(lane, f"{type(exc).__name__}: {str(exc)[:200]}")
    # The person corrects both keys after the refusals (the paused run asks for them).
    provider_keys.save("glm-coding", KEY)
    _connect_more()
    _clear_account_limits(manifest, say=False)
    return out


# Makes the GLM delegation lane: a run whose Lead Builder is on the GLM Coding Plan
# (the pinned Claude Code against the simulated coding endpoint, scripted by
# claude_answer) with one helper on the plan and one on the Kimi Platform, reviewers
# on the OpenAI API, through to review.
# Returns: {"glm_coding_lead": run id}.
def _glm_lead_run(state, manifest: Manifest) -> dict:
    from harness.runtime import provider_keys
    from tests.support.zai_coding_world import KEY

    provider_keys.save("glm-coding", KEY)
    _connect_more()
    _clear_account_limits(manifest, say=False)

    # The lead on the plan, its two helpers (the page's Add helper) on the plan and
    # on the Kimi Platform, the reviewers on the OpenAI API.
    def edit(p):
        chain(p, "builder-a", GLM_PLAN)
        for slot in [k for k, a in p["agents"].items() if a.get("parent") == "builder-a"]:
            del p["agents"][slot]
        for slot, entry in (("builder-a.code", GLM_PLAN), ("builder-a.tests", KIMI)):
            p["agents"][slot] = {"profile": "builder-helper", "parent": "builder-a",
                                 "chain": [{"route": entry[0], "model": entry[1]}],
                                 "edited": True}
        chain(p, "security-reviewer", GPT)
        chain(p, "design-reviewer", GPT)

    conv = _conversation(state, "Count a partial last page, led on the GLM Coding Plan: one "
                                "helper on the plan, one on the Kimi Platform", "req-demo-glm-lead")
    run_id = _run(state, conv, "req-demo-glm-lead", builders=1, continuation="ask",
                  variants={"builder": "lead-builder"}, edit=edit)
    assert _statuses(state, run_id) == ["awaiting_approval"], (run_id, _statuses(state, run_id))
    return {"glm_coding_lead": run_id}


# The manifest notes of the lanes made by _chain_runs and _glm_lead_run.
CLAUDE_LANES = {
    "glm_coding_lead": "Lead Builder on the GLM Coding Plan; one helper on the plan, one on the "
                       "Kimi Platform; through review, awaiting approval",
    "chain_fallback": "GLM Coding Plan at its limit, moved to its saved Kimi Platform backup "
                      "within the run's API spending limit, finished there and through review",
    "chain_exhausted": "GLM Coding Plan and its Kimi Platform backup both used up: paused at the "
                       "limit with the work saved",
    "chain_blocked": "GLM Coding Plan at its limit and the run's API spending limit too small for "
                     "one call on its paid backup: paused, nothing sent to the API",
    "chain_failed": "keys refused on both connections: every entry unavailable, so the run paused "
                    "with its work saved and asks for the credentials (a refused key is not a "
                    "failure); both keys were saved again afterwards, as a person corrects them",
}


# Makes the lanes on the pinned Claude Code beyond the GLM runs (_glm_lead_run,
# then _chain_runs) and records each in the manifest; one that cannot be made is
# skipped, saying why.
# Returns: {lane: run id}.
def _claude_lanes(state, ui, world, manifest: Manifest) -> dict:
    out = {}
    try:
        out.update(_glm_lead_run(state, manifest))
    except Exception as exc:  # noqa: BLE001 - a lane that cannot be made is left out, said
        manifest.skip("glm_coding_lead", f"{type(exc).__name__}: {str(exc)[:200]}")
    out.update(_chain_runs(state, ui, world, manifest))
    for lane, run_id in out.items():
        manifest.add(lane, run=run_id, kind=REAL_RUNTIME,
                     runtime="pinned Claude Code against the simulated Z.ai coding endpoint; "
                             "the Kimi Platform answered by the scripted model through the "
                             "egress proxy", note=CLAUDE_LANES[lane])
    return out


# Returns: A conversation whose first turn writes the task (the web-page
#   tasks).
def _ready_conversation(state, objective, rid):
    from harness.decide import spec_session

    _, s = state.open_conversation(objective, "trial", rid + "-open")
    sid = s["session_id"]
    _wait(lambda: state.session_view(spec_session.load(state.tickets_root, sid))["status"] == "ready",
          "the task")
    return spec_session.load(state.tickets_root, sid)


# Makes the specialist runs on the demo's counter page (or the lanes named): a
# web feature repaired after failing browser acceptance, a browser validation with
# its appearance check, a browser validation report, test-backed work, and a run
# paused at its spending threshold. Each is meant to pass its integrity validation.
# Returns: {lane: run id}.
def _specialist_runs(state, lanes=None) -> dict:
    import os

    # Returns: The web feature run (one builder).
    def web_feature():
        # One approach and one builder: the scripted research offers one fix.
        conv = _ready_conversation(state, "The counter's Add one button adds two", "req-demo-web")
        return _run(state, conv, "req-demo-web", builders=1, stack=WEB_FEATURE)

    # Returns: The browser validation run with its appearance option (a report).
    def visual_review():
        conv = _ready_conversation(state, "Review how the counter page looks at each size",
                                   "req-demo-visual")
        return _run(state, conv, "req-demo-visual", stack=LOOK)

    # Returns: The browser validation run of the current counter page (a report).
    def browser_report():
        conv = _ready_conversation(state, "Check the counter page in a browser",
                                   "req-demo-browser")
        return _run(state, conv, "req-demo-browser", stack=BROWSER_REPORT)

    # Returns: The run with acceptance tests written first.
    def test_backed():
        conv = _conversation(state, "Count a partial last page, with acceptance tests first",
                             "req-demo-tests")
        return _run(state, conv, "req-demo-tests", builders=1, stack=TESTS_FIRST)

    # Returns: The run paused at a $3 API spending limit (scripted calls report
    #   enough tokens to cost money on the real pricing path).
    def paused():
        # Paused at the threshold: the scripted calls report enough tokens to
        # cost money on the real pricing path, against a $3 API spending limit.
        conv = _conversation(state, "Count a partial last page, within a small API spending limit",
                             "req-demo-pause")
        os.environ["HASKAP_SCRIPTED_TOKENS"] = "10000"
        try:
            return _run(state, conv, "req-demo-pause", builders=1,
                        edit=lambda p: p.update(run_usd=3.0, max_rounds=1))
        finally:
            os.environ.pop("HASKAP_SCRIPTED_TOKENS", None)

    every = {"web_feature": web_feature, "visual_review": visual_review,
             "browser_report": browser_report,
             "test_backed": test_backed, "paused": paused}
    return {name: lane() for name, lane in every.items() if lanes is None or name in lanes}


# --------------------------------------------------------------------------
# The lanes beyond the scripted runs: what the scripted agents cannot make. Every lane has a stable key
# in the dict that ``main`` prepares and a row in <data>/demo-lanes.json (the
# screenshot tool reads it). Each is one of
#
#   real-runtime      the pinned Claude Code or Codex really executed against a
#                     local stand-in (the run is not a hand-made record);
#   real              the product's own code path with the models scripted or
#                     stood in (a conversation turn, a picture read, a run);
#   simulated-record  a state no stand-in can hold, written through the real
#                     audit and event writers (tests/support/demo_records.py).
# --------------------------------------------------------------------------

REAL_RUNTIME, REAL, SIMULATED = "real-runtime", "real", "simulated-record"


# Which lane is what, for the screenshot tool and the person who opens the
# demo: {lane: {run, conversation, kind, runtime, note}}, the lanes left out
# with why, and notes; saved as <data>/demo-lanes.json.
class Manifest:
    # Starts an empty manifest written to path.
    def __init__(self, path: Path):
        self.path = path
        self.lanes: dict[str, dict] = {}
        self.skipped: dict[str, str] = {}
        self.notes: list[str] = []

    # Records one lane.
    def add(self, lane: str, *, run: str = "", kind: str, runtime: str = "", note: str = "",
            conversation: str = "") -> None:
        self.lanes[lane] = {"run": run, "conversation": conversation, "kind": kind,
                            "runtime": runtime, "note": note}

    # Records a lane left out, and prints why.
    def skip(self, lane: str, why: str) -> None:
        self.skipped[lane] = why
        print(f"  lane {lane} skipped: {why}", flush=True)

    # Writes the manifest as JSON.
    def save(self) -> None:
        import json

        self.path.write_text(json.dumps({"lanes": self.lanes, "skipped": self.skipped,
                                         "notes": self.notes}, indent=1), encoding="utf-8")


# The manifest notes of the scripted lanes (``prepare`` and ``_specialist_runs``).
OLD_LANES = {
    "ready": "two builders over two rounds, awaiting approval; try Request changes on it (the "
             "revision is planned, built and reviewed on demand, scripted)",
    "publish_failed": "the same task whose publication failed",
    "blocked": "a run the reviewers blocked",
    "stopped": "a run stopped by you",
    "small": "a one-builder small change",
    "large": "a diff longer than the page previews",
    "new_feature": "new code added as new files",
    "delegated": "a builder that handed a part to a helper",
    "lead": "a Lead Builder and a Lead Reviewer, each with two helpers",
    "web_feature": "a web feature whose first fix fails browser acceptance and is repaired",
    "visual_review": "a browser validation of the counter page with its appearance check",
    "browser_report": "a browser validation of the current counter page (a report)",
    "test_backed": "test-backed work",
    "paused": "a run paused at its spending threshold",
}


# Returns: The startup line saying where to try Request changes (on the prepared run awaiting
#   approval), or "" when that run was not prepared (--only-new). The
#   revision is made on demand: the scripted Task Planner plans it from the feedback typed, a
#   revision run builds on the candidate (tests/support/standin.py WALK_REVISION) and the
#   scripted reviewers review it again.
def revision_help(runs: dict) -> str:
    if "ready" not in runs:
        return ""
    return (f"  revise    open run {runs['ready']} ('Count a partial last page in total_pages'), "
            "Approve tab: Request changes, type what you want changed, Submit changes. The "
            "Task Planner plans the revision, a new run builds and reviews it, and it waits for "
            "approval with 'Compared with revision 1' on its Review tab. Nothing is sent to GitHub")


# Returns: The environment of a scenario's own process: not the demo's
#   isolation (it sets its own), only where the pinned runtimes are
#   installed; API keys and GitHub tokens left out.
def _scenario_env() -> dict:
    import os

    from harness.runtime.legacy_names import LEGACY_ENV_PREFIX

    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("XDG_", "HASKAP_", LEGACY_ENV_PREFIX, "LITELLM_"))
           and not k.endswith("_API_KEY")
           and k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    env["HASKAP_TOOLCHAINS"] = os.environ.get("HASKAP_TOOLCHAINS", "")
    env["OPENHANDS_SUPPRESS_BANNER"] = "1"
    return env


# Runs one scenario in a process of its own (python argv, from the checkout),
# its output kept in log.
# Returns: (exit code, last non-empty output line).
# Errors: subprocess.TimeoutExpired after timeout seconds.
def _run_scenario(argv: list[str], log: Path, timeout: float = 600) -> tuple[int, str]:
    import subprocess

    from harness.runtime.run_env import subprocess_env

    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as fh:
        done = subprocess.run([sys.executable, *argv], cwd=ROOT,
                              env=subprocess_env(_scenario_env(), cwd=ROOT), stdout=fh,
                              stderr=subprocess.STDOUT, timeout=timeout, check=False)
    lines = [x for x in log.read_text(errors="replace").splitlines() if x.strip()]
    return done.returncode, (lines[-1] if lines else "")


# Clears the account-level usage limits the lanes left recorded (through the
# functions the product keeps them with), so the demo's provider cards are not
# Unavailable for hours; the runs that hit a limit keep their own records.
# Returns: The connections that had one.
def _clear_account_limits(manifest: Manifest, *, say: bool = True) -> list[str]:
    from harness.providers import accounts, api_limits
    from harness.subscription import claude_signin, glm_coding, store

    # Returns: The Kimi Platform key's refusals as one record ({"limit": the key's or its
    #   models'}), or None.
    def kimi():
        rec = api_limits.record("kimi") or {}
        return {"limit": rec.get("limit") or rec.get("models")}

    # Ends the Kimi Platform key's refusals, the key's and each model's.
    def kimi_clear():
        for model in (api_limits.record("kimi") or {}).get("models") or {}:
            accounts.clear_limit("kimi", model=model)
        accounts.clear_limit("kimi")

    cleared = []
    for name, read, clear in (
            ("GLM Coding Plan", glm_coding.account, lambda: glm_coding.update_account(limit=None)),
            ("ChatGPT plan", lambda: store.load("openai"), lambda: store.update("openai", limit=None)),
            ("Claude subscription", claude_signin.account,
             lambda: claude_signin.update_account(limit=None)),
            ("Kimi Platform", kimi, kimi_clear)):
        try:
            if (read() or {}).get("limit"):
                clear()
                cleared.append(name)
        except Exception as exc:  # noqa: BLE001 - a card left as it is, said
            manifest.notes.append(f"the {name} limit record could not be cleared: "
                                  f"{type(exc).__name__}: {exc}")
    if not say:
        return cleared
    manifest.notes.append(
        "account-level usage limits recorded by the prepared lanes were cleared at the end of "
        "preparation (" + (", ".join(cleared) if cleared else "none was recorded") + "), so the "
        "provider cards are available; the runs that hit a limit keep their own pause records")
    return cleared


# Writes, through a process of its own once the scripted conversations are
# done, a conversation whose Task Planner is a Kimi Platform model, which is
# sent the picture the person attached; then starts a run of its task as the
# setup page does, with a Kimi Platform builder that is handed the task as text
# (the run keeps the picture).
# Returns: {lane: run or conversation id}.
def _vision_lane(state, ui, data: Path, manifest: Manifest) -> dict:
    from harness.decide import spec_session

    code, last = _run_scenario(
        ["-m", "tests.support.demo_scenarios", "vision", str(data / "scenarios" / "vision"),
         "--tickets", str(state.tickets_root), "--runs", str(state.runs_root),
         "--repo", str(state.target_path().resolve()), "--no-run"],
        data / "scenarios" / "vision.log")
    if code != 0:
        manifest.skip("vision", f"its scenario ended {code}: {last[:160]}")
        return {}
    import json

    made = json.loads(last)
    manifest.add("vision_task", run=made["task_run"], conversation=made["conversation"], kind=REAL,
                 runtime="stand-ins only: the Task Planner on a simulated Kimi Platform",
                 note="the conversation whose picture the Task Planner was sent as an image")
    out = {"vision_task": made["task_run"], "vision_conversation": made["conversation"]}
    _connect_more()
    conv = spec_session.load(state.tickets_root, made["conversation"])
    on = _switched(ui, conv, "careful")
    try:
        run_id = _run(state, conv, "req-demo-vision", builders=1,
                      edit=lambda p: (chain(p, "builder-a", KIMI),
                                      chain(p, "security-reviewer", GPT),
                                      chain(p, "design-reviewer", GPT)))
    finally:
        for path in on:
            path.unlink()
    if _statuses(state, run_id) != ["awaiting_approval"]:
        manifest.skip("vision_run", f"its run {run_id} ended {_statuses(state, run_id)}")
        return out
    manifest.add("vision_run", run=run_id, conversation=made["conversation"], kind=REAL,
                 runtime="stand-ins only: a Kimi Platform builder answered by the scripted "
                         "model through the egress proxy",
                 note="a run of that task, through review: the picture kept with the run; the "
                      "builder was handed text only")
    return {**out, "vision_run": run_id}


# The Design a CAD part lane's request and answer: the words the scripted CAD Task Planner settles
# (tests/support/cad_standin.py).
CAD_ASK = ("Design an enclosure for a small sensor: a box with a lid, and a pin that goes "
           "through an opening in the lid.")
CAD_ANSWER = ("The base is 60 x 40 x 30 mm, the lid 3 mm thick with a 6 mm opening, and 0.2 mm "
              "radial clearance around the pin.")
# What is real in the Design a CAD part lane and what is simulated, as the manifest and the startup
# line say it.
CAD_SAID = ("REAL: the CAD kernel runs the model's source, Haskap's CAD check exports, re-opens "
            "and measures it, the CAD Reviewer's 3D tool renders and measures the checked "
            "export, and the run page's Model view shows it. SIMULATED: every model answer "
            "(the Task Planner, the CAD Builder and the CAD Reviewer are scripted stand-ins, "
            "tests/support/cad_standin.py; no model reasons and nothing judges the pictures)")


# Lets a test's CAD tools be found: when HASKAP_TOOLCHAINS holds no CAD tools but the folder
# a test installed them in does (HASKAP_TEST_ISOLATED_TOOLCHAINS, tests.support.cad_world),
# HASKAP_TOOLCHAINS becomes a folder of this session's own linking the entries of both
# (HASKAP_TOOLCHAINS's first). Nothing changes where the CAD tools are installed, or missing.
def _cad_tools_for_tests(data: Path) -> None:
    import os

    from harness.cad import runtime
    from harness.runtime import toolchains
    from tests.support import cad_world

    if runtime.find() is not None:
        return
    try:
        isolated = cad_world.runtime_root()
    except RuntimeError:
        return
    main = toolchains.install_root()
    if isolated is None or isolated == main:
        return
    joined = data / "toolchains"
    joined.mkdir(parents=True, exist_ok=True)
    for src in (main, isolated):
        for entry in sorted(src.iterdir()) if src.is_dir() else []:
            link = joined / entry.name
            if not (link.exists() or link.is_symlink()):
                link.symlink_to(entry.resolve())
    os.environ["HASKAP_TOOLCHAINS"] = str(joined)


# Design a CAD part from ordinary chat: a conversation asks for an enclosure, the scripted Task
# Planner asks what the request leaves open and, answered, proposes Haskap's Design a CAD part
# workflow; a run of it starts as Start on the Proposed plan does. The CAD Builder's script
# writes parametric source and calls the real CAD tools, Haskap's CAD check runs it afresh and
# measures the export, the CAD Reviewer's script calls the real 3D tool, and the run waits for
# approval with its Model view and downloads (CAD_SAID). Without the CAD tools the lane is
# skipped with the product's own repair sentence.
# Returns: {"cad_design": run id, "cad_conversation": session id}, or {} when skipped.
def _cad_lane(state, manifest: Manifest) -> dict:
    from harness.cad import runtime
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents

    ready = runtime.preflight(probe=False)
    if ready["state"] != "ready":
        manifest.skip("cad_design", ready["detail"])
        return {}
    # The CAD agents' models, saved as a person saves them (other families: the Builder on the
    # Anthropic API, the Reviewer on the OpenAI API; both simulated here).
    rts = agents.static_routes()
    for profile, entry in (("cad-builder", ("anthropic", "anthropic/claude-sonnet-5")),
                           ("cad-reviewer", ("openai", "openai/gpt-5.6-terra"))):
        ap.save(profile, {"route": entry[0], "model": entry[1]}, [], rts=rts)
    conv = _conversation(state, CAD_ASK, "req-demo-cad", answer=CAD_ANSWER)
    run_id = _run(state, conv, "req-demo-cad", builders=1, proposed=True)
    if _statuses(state, run_id) != ["awaiting_approval"]:
        manifest.skip("cad_design", f"its run {run_id} ended {_statuses(state, run_id)}")
        return {"cad_conversation": conv.session_id}
    manifest.add("cad_design", run=run_id, conversation=conv.session_id, kind=REAL,
                 runtime="the real CAD tools (" + ", ".join(
                     f"{k} {v}" for k, v in sorted((ready.get("versions") or {}).items()))
                 + "); model answers simulated by scripted stand-ins",
                 note="Design a CAD part from chat to approval, with its Model view and downloads. "
                      + CAD_SAID)
    return {"cad_design": run_id, "cad_conversation": conv.session_id}


# Makes a conversation whose Task Planner's provider refuses its first turn
# (the scripted provider answers 503), its failure recorded and its message
# kept.
# Returns: {"failed_turn": session id}.
def _failed_turn(state, ui, manifest: Manifest) -> dict:
    from harness.decide import spec_session

    switch = ui["switches"] / "spec-fail"
    switch.write_text("fail")
    try:
        _, s = state.open_conversation("Count a partial last page; the provider was down",
                                       "trial", "req-demo-failed-turn")
        sid = s["session_id"]

        # Returns: The session view once the failed turn has settled, else None.
        def failed():
            v = state.session_view(spec_session.load(state.tickets_root, sid))
            return v if not v["in_flight"] and not (v.get("turn") or {}).get("finishing") else None
        _wait(failed, "the failed turn", timeout=180)
    finally:
        switch.unlink()
    manifest.add("failed_turn", conversation=sid, kind=REAL,
                 note="a conversation turn the Task Planner's provider refused (scripted "
                      "503); the message is kept and can be sent again")
    return {"failed_turn": sid}


# Makes two conversations whose task is written and not started, to open the
# setup page on: one plain, one whose Task Planner proposes a hierarchy (set
# through the session writer; structure only, no model).
# Returns: {lane: conversation id}.
def _setup_tasks(state, manifest: Manifest) -> dict:
    from harness.decide import spec_session

    plain = _conversation(state, "Count a partial last page; choose the team yourself",
                          "req-demo-setup")
    led = _conversation(state, "Count a partial last page, led by a Lead Researcher and a Lead "
                               "Builder", "req-demo-led-task")
    led.recommendation = {
        "stack": ["prepare-delegated", "implement-delegated", "independent-review"],
        "builders": 1, "delegation": True,
        "variants": {"research": "lead-researcher", "builder": "lead-builder"},
        "hierarchy": {"leads": [
            {"role": "research", "lead": "lead-researcher", "children": ["research-helper"],
             "why": "The question splits into the page-count rule and the empty-list case."},
            {"role": "builder", "lead": "lead-builder", "children": ["builder-helper"],
             "why": "The change and its tests can be written side by side."}],
            "limits": {"max_depth": 2, "max_children": 4, "concurrency": 2}},
        "specialists": [], "verification": [], "needs": [], "rounds": 3, "continuation": "ask",
        "explanation": "A Lead Researcher and a Lead Builder, each with one helper.", "notes": []}
    spec_session.save(led, state.tickets_root)
    manifest.add("setup_task", conversation=plain.session_id, kind=REAL,
                 note="a conversation with its task written, not started: the setup page's team "
                      "is built from the saved profiles")
    manifest.add("led_task", conversation=led.session_id, kind=REAL,
                 note="a conversation whose Task Planner proposes a Lead Researcher and a Lead "
                      "Builder (the proposal is set through the session writer: the scripted "
                      "planner proposes none); Lead Researcher and Research helper have no saved "
                      "profile, so the setup page says so with a link")
    return {"setup_task": plain.session_id, "led_task": led.session_id}


# Makes the interruption lanes as runs: one whose builder was at work when the
# computer was shut down (its process and everything it started killed at once,
# so nothing it had not finished is recorded as finished), and the run that
# continued it through the run page's Resume and finished through review.
# Returns: {"interrupted": run id, "restarted": run id}.
# Errors: AssertionError when the resume does not start or does not finish
#   awaiting approval.
def _interrupted_runs(state, ui, manifest: Manifest) -> dict:
    import os
    import signal

    from harness.ui import reader

    conv = _conversation(state, "Count a partial last page; the computer was shut down while the "
                                "builder worked", "req-demo-interrupted")
    on = _switched(ui, conv, "hold", "careful")
    try:
        run_id = _run(state, conv, "req-demo-interrupted", builders=1, until_running=True)
        proc = state.started[run_id].process
        os.killpg(proc.pid, signal.SIGKILL)       # its own process group: the run and its tree
        proc.wait(timeout=60)
    finally:
        for path in on:
            path.unlink()
    run_dir = state.runs_root / run_id
    _wait(lambda: not reader.live_view(run_dir)["running"], "the interruption")
    on = _switched(ui, conv, "careful")
    try:
        started = state.resume_run(run_id, request_id="req-demo-restarted")
        assert started.get("started"), started
        again = started["run_id"]
        _wait(lambda: (state.runs_root / again / "audit.jsonl").exists(), "the resumed run's record")
        _wait(lambda: not reader.live_view(state.runs_root / again)["running"], "the resumed run")
        _wait(lambda: reader.integrity_of(state.runs_root / again)["state"] != "pending",
              "the resumed run's validation")
        state.started[again].process.wait(timeout=300)
    finally:
        for path in on:
            path.unlink()
    assert _statuses(state, again) == ["awaiting_approval"], (again, _statuses(state, again))
    manifest.add("interrupted", run=run_id, conversation=conv.session_id, kind=REAL,
                 note="a run whose process and everything it started were killed while its "
                      "builder worked, as when the computer is shut down")
    manifest.add("restarted", run=again, conversation=conv.session_id, kind=REAL,
                 note="the run that continued it through Resume, with its work kept, and "
                      "finished through review")
    return {"interrupted": run_id, "restarted": again}


# Writes the simulated records (tests/support/demo_records.py and the Graph
# view's runs from tests/support/graph_world.py) under the runs directory and
# starts the heartbeats that keep the running ones running while the demo
# does. A record that cannot be written is skipped in the manifest.
# Returns: {lane: run id}.
def _records(state, manifest: Manifest) -> dict:
    from harness.record.heartbeat import Heartbeat
    from tests.support import demo_records as rec

    root = state.runs_root
    out = {}
    notes = {
        "running": "a builder still working; its heartbeat is written for as long as the demo runs",
        "historical": "a run from an unsupported development version (schema 6, no agents' "
                      "chains): listed, its record not opened as a run",
        "historical_old": "a run from an earlier version still (schema 3): listed, its record "
                          "not opened as a run, its Troubleshooting still readable",
        "damaged": "a finished run with one line of its log cut in half",
        "graph_nested": "for the Graph view: a resumed delegated-implementation run whose Lead "
                        "Builder has three helpers working at once and a nested helper of its "
                        "own queued, after a review that blocked; its heartbeat is written for "
                        "as long as the demo runs (tests/support/graph_world.py)",
    }
    for name in ("running", "historical", "historical_old", "damaged"):
        try:
            run_id = getattr(rec, name)(root)
        except Exception as exc:  # noqa: BLE001 - one record that cannot be written is left out
            manifest.skip(name, f"{type(exc).__name__}: {exc}")
            continue
        out[name] = run_id
        manifest.add(name, run=run_id, kind=SIMULATED, note=notes[name])
    if "running" in out:
        _KEEP.append(Heartbeat(root / out["running"], out["running"], every=5).start())
    # The Graph view's branching: nested helpers at work under their lead.
    try:
        from tests.support import graph_world

        origin = graph_world.origin_run(root, "run-demo-graph-origin")
        busy = graph_world.busy_run(root, "run-demo-graph-busy", origin=origin.name)
    except Exception as exc:  # noqa: BLE001 - one record that cannot be written is left out
        manifest.skip("graph_nested", f"{type(exc).__name__}: {exc}")
    else:
        out["graph_nested"] = busy.name
        manifest.add("graph_nested", run=busy.name, kind=SIMULATED, note=notes["graph_nested"])
        _KEEP.append(Heartbeat(busy, busy.name, every=5).start())
    return out


_KEEP: list = []        # what must live as long as the demo: the running records' heartbeats


# ---------------------------------------------------------------- the person's setup

# The person's own saved agent profiles: a careful setup across the seven
# connections, each role's primary followed by up to three backups in the order
# they would be tried. The primaries of the roles a default run uses are the
# ones the scripted agents answer (an API key on Anthropic builds, on OpenAI
# reviews: another family, as blind review needs), so a run started here
# behaves as the walkthrough's own do; the connections around them are the
# backups, and the two roles that run only when something goes wrong (the
# dependency check and the escalation summary) start on a subscription with an
# API backup, so the routing summary has both kinds of agent to tell apart.
# Lead Researcher and Research helper are left unsaved on purpose: they show
# what a role with no profile looks like, with its link. One backup (Kimi
# Code) is on a connection the person has not signed in yet, so it is kept and
# said unavailable until they do.
# Returns: The person's earlier careful setup: (profile, primary, backups) for
#   every agent profile, across the connections the demo serves.
def _careful_profiles() -> list[tuple[str, tuple[str, str], list[tuple[str, str]]]]:
    A, CC, O, CG = "anthropic", "claude-code", "openai", "chatgpt"
    # Haskap does not support the paid GLM API, so no choice is on it (the
    # GLM Coding Plan is).
    GC, K, KC = "glm-coding", "kimi", "kimi-code"
    sonnet, opus = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
    gpt, sol = "openai/gpt-5.6-terra", "openai/gpt-5.6-sol"
    k3, k27 = "kimi/kimi-k3", "kimi/kimi-k2.7-code"
    return [
        ("spec", (A, opus), [(O, sol), (K, k3)]),
        ("planner", (A, sonnet), [(CC, sonnet), (O, gpt)]),
        ("research", (O, gpt), [(CG, gpt), (K, k3)]),
        ("builder", (A, sonnet), [(CC, sonnet), (GC, "glm-coding/glm-5.3"), (K, k27)]),
        ("lead-builder", (A, sonnet), [(CC, sonnet), (GC, "glm-coding/glm-5.3")]),
        ("builder-helper", (A, sonnet), [(K, k27), (GC, "glm-coding/glm-5.3-flash")]),
        ("author", (A, sonnet), [(CC, sonnet), (GC, "glm-coding/glm-5.3"), (K, k27)]),
        ("illustrator", (A, sonnet), [(CC, sonnet), (GC, "glm-coding/glm-5.3"), (K, k27)]),
        ("reviewer-security", (O, gpt), [(CG, gpt), (K, "kimi/kimi-k3")]),
        ("reviewer-architecture", (O, gpt), [(O, sol), (CG, sol)]),
        ("lead-reviewer", (O, gpt), [(CG, gpt)]),
        ("reviewer-helper", (O, gpt), [(K, "kimi/kimi-k2.7-code")]),
        ("evaluator", (O, gpt), [(CG, gpt), (O, sol)]),
        ("coordinator", (A, opus), [(CC, opus), (O, sol)]),
        ("dependency-check", (CC, "anthropic/claude-sonnet-4-6"),
         [(A, "anthropic/claude-sonnet-4-6"), (K, k27)]),
        ("risk-checker", (K, k27), [(GC, "glm-coding/glm-5.3-flash")]),
        ("escalation", (CC, sonnet), [(A, sonnet), (KC, "kimi-code/kimi-for-coding")]),
        ("test-engineer", (A, sonnet), [(CC, sonnet), (O, gpt)]),
        ("browser-acceptance", (A, sonnet), [(O, gpt), (CC, sonnet)]),
        ("visual-inspector", (A, sonnet), [(O, sol), (CG, sol)]),
        ("cad-builder", (A, sonnet), [(CC, sonnet), (O, gpt)]),
        ("cad-reviewer", (O, sol), [(A, sonnet)]),
        # The Attacker is one of Haskap's own built-in agents (like the CAD pair). It has no
        # subscription of its own, so it rides the reviewer family's connections: the OpenAI API,
        # the ChatGPT subscription and the Kimi Platform, as the security reviewer does.
        ("attacker", (O, gpt), [(CG, gpt), (K, k3)]),
    ]


UNSAVED = ("lead-researcher", "research-helper")


# Saves the Kimi Platform key, the way a person saves one (no request is made), for the
# lanes and saved teams that choose the Kimi Platform explicitly.
def _connect_more() -> None:
    from harness.runtime import provider_keys

    provider_keys.save("kimi", "sk-kimi-standin-accepted-key-0003")


# Replaces the base profiles with the person's earlier careful setup
# (_careful_profiles) and leaves Lead Researcher and Research helper unsaved.
def _save_careful() -> None:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents

    rts = agents.static_routes()
    for profile, primary, backups in _careful_profiles():
        ap.save(profile, {"route": primary[0], "model": primary[1]},
                [{"route": r, "model": m} for r, m in backups], rts=rts)
    for profile in UNSAVED:
        ap.clear(profile)


# The profiles the demo does not tick to replace in the recommended setup's
# preview: the Task Planner, the revision planner and Designer, whose
# conversations the scripted model answers on the API (tests/support/standin.py)
# and the subscription stand-ins do not.
KEEP_SCRIPTED = ("spec", "planner", "designer")


# Saves the earlier careful setup, then applies the recommended setup over it the
# way the Agent profiles page does (Apply recommended setup): the preview
# (GET /api/profile-defaults) with every customised profile ticked to replace
# except KEEP_SCRIPTED, then Apply with that preview's digest
# (POST /api/profile-defaults/apply). The recommended setup is made from the
# subscriptions alone: every API connection's Use this connection switch is off
# for the preview and Apply, as a person turns it off on its card, and back as it
# was after. So no applied chain has a paid API entry, hidden as a last backup or
# otherwise, and a plan on these profiles asks for no API spending limit; a lane or
# saved team that shows paid behaviour chooses a paid route itself. The careful
# setup is the backup "Restore previous profiles" puts back. A profile left
# unticked keeps its earlier choice, and the manifest names it; one the
# subscriptions cannot fill keeps the subscription entries of its earlier choice;
# Lead Researcher and Research helper are left unsaved (the page says Not
# configured).
# Errors: AssertionError when Apply is refused.
def _profiles(state, manifest: Manifest) -> None:
    from harness.agents import chain as chain_mod
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    # A connection a prepared lane left at its limit is not eligible for the
    # recommended setup: its record is cleared first, as at the end of
    # preparation (the runs keep their own pause records).
    _clear_account_limits(manifest, say=False)
    _save_careful()
    from harness import providers

    was = accounts.permissions()           # a route not listed is on
    paid = [rid for rid in providers.registry()
            if chain_mod.kind_of(rid) == "api" and was.get(rid, True)]
    for rid in paid:
        accounts.set_permitted(rid, False)
    try:
        first = state.profile_defaults()
        ticked = [a["profile"] for a in first["proposal"]["agents"]
                  if a.get("action") in ("keep", "unknown") and a["profile"] not in KEEP_SCRIPTED]
        preview = state.profile_defaults(include=ticked)
        code, applied = state.profile_defaults_action(
            "apply", {"digest": preview["digest"], "include": ticked, "skip": []})
        after = state.profile_defaults()
    finally:
        for rid in paid:
            accounts.set_permitted(rid, True)
    assert code == 200 and applied.get("ok"), applied
    # A profile the subscriptions could not fill (no proposal, or left as it was) keeps its
    # subscription entries only, as a person removes the paid ones on its Agent profiles page.
    for pid, c in ap.saved().items():
        own = [e for e in c.chain() if chain_mod.kind_of(e["route"]) != "api"]
        if pid not in KEEP_SCRIPTED and own and len(own) < len(c.chain()):
            ap.save(pid, own[0], own[1:])
    for profile in UNSAVED:
        ap.clear(profile)
    kept = sorted(a["profile"] for a in after["proposal"]["agents"]
                  if a["profile"] not in UNSAVED and a.get("action") != "same")
    if applied.get("gaps"):
        manifest.notes.append("recommended setup: "
                              + "; ".join(str(g)[:160] for g in applied["gaps"]))
    saved = ap.saved()
    on_plan = sum(1 for c in saved.values() if chain_mod.kind_of(c.chain()[0]["route"]) == "subscription")
    paid = sorted(pid for pid, c in saved.items()
                  if any(chain_mod.kind_of(e["route"]) == "api" for e in c.chain()))
    manifest.add("profiles", kind=REAL,
                 note=f"the recommended setup on the subscriptions alone, applied through the "
                      f"page's preview and Apply ({applied['changed']} profiles changed; {on_plan} "
                      f"of {len(saved)} start on a subscription; with a paid API entry: "
                      f"{', '.join(paid) or 'none'}) over the person's earlier setup on API keys "
                      "across the seven connections, which is the backup Restore previous "
                      "profiles puts back"
                      + (f"; kept as saved: {', '.join(kept)} (not ticked: the scripted "
                         "conversations answer on the API; or no subscription fills it)"
                         if kept else ""))


# Saves three teams from the setup page to start from again (mixed GLM and
# vision, subscription first, a GLM lead with Kimi Platform helpers), each
# checked as the page checks it.
def _saved_teams(state, manifest: Manifest) -> None:
    from harness.runtime import saved_teams

    _connect_more()

    # Builds a team from the setup page's defaults, applies edit and saves it when
    # the check passes; otherwise records it as skipped.
    def team(name, builders=1, stack=CHANGE, variants=None, edit=None):
        setup = state.setup("", builders=builders, variants=variants, stack=list(stack))
        params = setup["parameters"]
        if edit:
            edit(params)
        _documentation_follows_builder(params)
        checked = state.workflow_check(parameters=_limit_if_paid(state, params), version=4)
        if not checked["ok"]:
            manifest.skip(f"team {name}", str([p["message"] for p in checked["problems"]])[:200])
            return
        saved_teams.save(name, "trial", {**params, "allowance_approved": False})

    # Edits a team: code on the GLM Coding Plan with a Kimi backup, research on
    # Kimi, picture roles on Claude and GPT, reviewers on Anthropic.
    def mixed(p):
        # Code on the GLM Coding Plan (the Kimi Platform as its backup: a plan
        # may be at its limit), research on Kimi, the roles that read pictures
        # on Claude and GPT, which GLM is never given.
        chain(p, "builder-a", ("glm-coding", "glm-coding/glm-5.3"), ("kimi", "kimi/kimi-k3"))
        chain(p, "research", ("kimi", "kimi/kimi-k3"))
        chain(p, "visual-inspector", ("anthropic", "anthropic/claude-sonnet-5"),
              ("openai", "openai/gpt-5.6-sol"))
        # Reviewed by another family than the GLM and Kimi builders.
        for r in ("security-reviewer", "design-reviewer"):
            chain(p, r, ("anthropic", "anthropic/claude-sonnet-5"))

    # Edits a team: builder and research on the Claude subscription with the
    # Anthropic API as backup.
    def subscription_first(p):
        chain(p, "builder-a", ("claude-code", "anthropic/claude-sonnet-5"),
              ("anthropic", "anthropic/claude-sonnet-5"))
        chain(p, "research", ("claude-code", "anthropic/claude-opus-5"),
              ("anthropic", "anthropic/claude-opus-5"))

    # Edits a team: a GLM lead with helpers on the Kimi Platform, reviewers on
    # Anthropic.
    def glm_led(p):
        chain(p, "builder-a", ("glm-coding", "glm-coding/glm-5.3"), ("kimi", "kimi/kimi-k3"))
        for slot, a in p["agents"].items():
            if a.get("parent") == "builder-a":
                chain(p, slot, ("kimi", "kimi/kimi-k2.7-code"),
                      ("glm-coding", "glm-coding/glm-5.3-flash"))
        for r in ("security-reviewer", "design-reviewer"):
            chain(p, r, ("anthropic", "anthropic/claude-sonnet-5"))

    team("Mixed: GLM builds, Claude and GPT read pictures and review",
         stack=VISUAL_CHANGE, edit=mixed)
    team("Subscriptions first, API keys as backup", edit=subscription_first)
    team("GLM lead on the Coding Plan, helpers on the Kimi Platform",
         stack=["prepare", "implement-delegated", "independent-review"],
         variants={"builder": "lead-builder"}, edit=glm_led)


# Parses the arguments; prunes and exits with --prune-days, or refuses a
# non-empty --data (exit 1). Otherwise makes the session directory, isolates
# this process, starts the simulated worlds and the UI, prepares the lanes,
# writes <data>/demo-lanes.json, prints the address and sign-in details and
# serves until interrupted.
# Returns: The exit status.
def main() -> int:
    import os

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8790)
    p.add_argument("--data", type=Path, default=None,
                   help="where this session keeps its state; must be new or empty "
                        "(default: a new directory under the sessions directory)")
    p.add_argument("--prune-days", type=float, default=None,
                   help="remove sessions older than this many days, list them, and exit")
    p.add_argument("--only-new", action="store_true",
                   help="prepare only the lanes beyond the scripted runs (GLM delegation, chains, pictures, "
                        "troubleshooting records, the saved setup), not the scripted runs: "
                        "quicker, for developing them")
    args = p.parse_args()
    sessions = sessions_root()
    if args.prune_days is not None:
        return prune(sessions, args.prune_days)
    if args.data is not None:
        data = args.data.resolve()
        if data.exists() and any(data.iterdir()):
            # Never emptied: what is there may be an earlier session's record.
            print(f"refusing: {data} is not empty; pass a new directory, or leave out --data "
                  "for a new session", file=sys.stderr)
            return 1
    else:
        data = sessions / f"{args.port}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    data.mkdir(parents=True, exist_ok=True)
    isolate_early(data)
    (data / "demo.pid").write_text(str(os.getpid()))
    switches = SWITCHES_ROOT / ("walkthrough-" + data.name)
    shutil.rmtree(switches, ignore_errors=True)
    os.environ["HASKAP_DEMO_DELAY"] = str(switches / "delay")

    # Before anything imports litellm: its bundled cost map, never a download.
    # The rest of the isolation is tests.support.standin.isolate.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    from harness.runtime import toolchains
    from tests.support import standin
    from tests.support.plan_standin import PlanWorld

    # A simulated ChatGPT account and Responses API on 127.0.0.1, so
    # "Continue with ChatGPT" and plan runs can be tried here; the installed
    # Codex runtime is found before the stand-ins move the data home.
    os.environ.setdefault("HASKAP_TOOLCHAINS", str(toolchains.root()))
    plan_world = PlanWorld(switches)
    os.environ.update(plan_world.env())
    # A simulated Kimi account and the stand-in Kimi Code CLI, so "Continue
    # with Kimi" can be tried here: Kimi's page is simulated on 127.0.0.1.
    # The pinned Kimi Code CLI is never started by the demo.
    from tests.support.kimi_world import KimiWorld

    kimi_world = KimiWorld()
    os.environ.update(kimi_world.env())
    os.environ["HASKAP_KIMI_CLI"] = str(KIMI_CLI_STANDIN)
    os.environ["HASKAP_KIMI_STANDIN_SWITCHES"] = str(switches / "kimi")
    # A simulated Anthropic for the pinned Claude Code, when it is installed:
    # its sign-in page on 127.0.0.1, and Claude Code itself in a network
    # namespace whose only way out is this stand-in.
    claude_world = None
    if toolchains.claude_code() is not None:
        from tests.support.claude_standin import ClaudeWorld
        from tests.support.zai_coding_world import HOST as ZAI_HOST
        from tests.support.zai_coding_world import ZaiCodingWorld

        # One simulated service for both Claude Code routes: Z.ai's coding endpoint
        # answers as api.z.ai, and Anthropic's hosts (sign-in page, account, Messages
        # API) as ClaudeWorld answers them.
        class DemoWorld(ZaiCodingWorld):
            # Returns: The answer of the Z.ai world for its host, else ClaudeWorld's.
            def _answer(self, host, method, path, headers, body):
                if host == ZAI_HOST:
                    return super()._answer(host, method, path, headers, body)
                return ClaudeWorld._answer(self, host, method, path, headers, body)

        claude_world = DemoWorld(switches / "claude", answer=claude_answer)
        os.environ.update(claude_world.env())
        os.environ["HASKAP_CLAUDE_CODE_HOME"] = str(data / "claude-code")
        os.environ["HASKAP_GLM_CODING_HOME"] = str(data / "glm-coding")

    _cad_tools_for_tests(data)
    print("Preparing simulated runs in every state (a few minutes; no model is called)...",
          flush=True)
    # The counter page is the application with a vendored dependency, a build
    # and a server (tests/support/webapp_fixture.py), as the browser roles meet it.
    ui = standin.start_ui(data, switches, port=args.port, demo=BANNER, scenario="walkthrough",
                          webapp="build", mailbox=True)
    ui["switches"] = switches
    state = ui["state"]
    manifest = Manifest(data / "demo-lanes.json")
    runs: dict = {}
    if args.only_new:
        from harness.github import auth

        auth.save_token(standin.TOKEN)             # prepare() does this for the scripted runs
        assert state.github_select(standin.FULL)["ok"]
    else:
        runs.update(prepare(state, ui, specialists=True))
        for lane, note in OLD_LANES.items():
            if lane in runs:
                manifest.add(lane, run=runs[lane], kind=REAL, note=note)
        if claude_world is not None:
            runs.update(_claude_run(state, claude_world))
            runs.update(_glm_runs(state, claude_world))
            manifest.add("claude", run=runs["claude"], kind=REAL_RUNTIME,
                         runtime="pinned Claude Code against the simulated Anthropic",
                         note="a builder on the Claude subscription, through to review")
            manifest.add("glm", run=runs["glm"], kind=REAL_RUNTIME,
                         runtime="pinned Claude Code against the simulated Z.ai coding endpoint",
                         note="a builder on the GLM Coding Plan, through to review")
            manifest.add("glm_limit", run=runs["glm_limit"], kind=REAL_RUNTIME,
                         runtime="pinned Claude Code against the simulated Z.ai coding endpoint",
                         note="the GLM Coding Plan's 5-hour limit: paused with the work saved")
        else:
            for lane in ("claude", "glm", "glm_limit"):
                manifest.skip(lane, "the pinned Claude Code is not installed")
        if toolchains.codex() is not None:
            runs.update(_plan_runs(state, ui, plan_world, manifest.skip))
            manifest.add("plan_limit", run=runs["plan_limit"], kind=REAL_RUNTIME,
                         runtime="pinned Codex against the simulated ChatGPT plan",
                         note="the ChatGPT plan's usage limit, no backup: paused, work saved")
            if "chain_plan_fallback" in runs:
                manifest.add("chain_plan_fallback", run=runs["chain_plan_fallback"],
                             kind=REAL_RUNTIME,
                             runtime="pinned Codex against the simulated ChatGPT plan",
                             note="the ChatGPT plan's limit, moved to the saved OpenAI API backup "
                                  "within the run's API spending limit, then through review")
        else:
            for lane in ("plan_limit", "chain_plan_fallback"):
                manifest.skip(lane, "the pinned Codex is not installed")
    if claude_world is not None:
        runs.update(_claude_lanes(state, ui, claude_world, manifest))
    else:
        for lane in CLAUDE_LANES:
            manifest.skip(lane, "the pinned Claude Code is not installed "
                                "(./setup.sh install claude-code)")
    for lane, make in (("vision", lambda: _vision_lane(state, ui, data, manifest)),
                       ("cad_design", lambda: _cad_lane(state, manifest)),
                       ("failed_turn", lambda: _failed_turn(state, ui, manifest)),
                       ("setup_tasks", lambda: _setup_tasks(state, manifest)),
                       ("interruption", lambda: _interrupted_runs(state, ui, manifest)),
                       ("records", lambda: _records(state, manifest)),
                       ("profiles", lambda: _profiles(state, manifest) or {}),
                       ("teams", lambda: _saved_teams(state, manifest) or {})):
        try:
            runs.update(make())
        except Exception as exc:  # noqa: BLE001 - an extra lane that cannot be made is left out, said
            manifest.skip(lane, f"{type(exc).__name__}: {exc}")
    _clear_account_limits(manifest)
    manifest.save()
    (switches / "delay").write_text("simulated delays on")
    print("prepared: " + ", ".join(f"{k} {v}" for k, v in runs.items()), flush=True)
    print(f"Haskap walkthrough (simulated) on {ui['base']}", flush=True)
    print(f"  open      {ui['base']}", flush=True)
    print(f"  sign in   {ui['owner_email']} with the demo password {ui['owner_password']!r}, then "
          f"the code from the simulated mailbox: {ui['mailbox_url']}", flush=True)
    print("  kimi      Settings, Model providers, Continue with Kimi: the Kimi page is simulated",
          flush=True)
    if claude_world is not None:
        print("  glm       Settings, Model providers, GLM: a simulated Z.ai key is saved for the "
              "Coding Plan; Z.ai's endpoint is simulated", flush=True)
        print("  claude    Settings, Model providers, Claude Code subscription: signed in to a "
              "simulated Claude account; Anthropic's page is simulated", flush=True)
    print("  profiles  Agent profiles: the recommended setup on the subscriptions alone, applied "
          "over an earlier setup on API keys (Restore previous profiles puts that back): no "
          "agent of a run has a paid API backup, so a run's setup asks for no API spending "
          "limit. The Task Planner, the revision planner and Designer stay on the scripted API. "
          "A run you give a paid route (the Kimi Platform has a simulated key saved) asks for "
          "an API spending limit", flush=True)
    print("  pictures  the conversation 'A test fails in the screenshot I attached' was read once by "
          "Claude and planned by a Kimi Platform model (text only). To see the recovery message, turn off "
          "Use this connection on Anthropic, OpenAI, Claude and ChatGPT (Model providers), then open "
          "that task's setup with the Visual inspection and Report components", flush=True)
    if "cad_design" in runs:
        print(f"  cad       open run {runs['cad_design']} (Design a CAD part of an enclosure), Files tab: "
              f"the model in 3D and its files. {CAD_SAID}", flush=True)
    if revision_help(runs):
        print(revision_help(runs), flush=True)
    print("  lanes     what each prepared run is (real runtime, real, or a simulated record): "
          f"{data / 'demo-lanes.json'}", flush=True)
    print(f"  data      {data}", flush=True)
    print("  ctrl-c to stop", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        ui["httpd"].shutdown()
    return 0


# Returns: Where demo sessions are kept: $HASKAP_DEMO_HOME, else
#   $XDG_STATE_HOME/haskap-demo/sessions (~/.local/state by default). Never the
#   installation's own folder, and not inside the checkout: a session's
#   reviewer snapshots and archived runs must be outside every git tree.
def sessions_root() -> Path:
    import os

    override = (os.environ.get("HASKAP_DEMO_HOME") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    state = (os.environ.get("XDG_STATE_HOME") or "").strip()
    base = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return base / "haskap-demo" / "sessions"


# Points this process's places at the session's own (the xdg layout under
# data) and drops HASKAP_DATA_HOME before anything of the demo runs, so
# nothing it or its children do can reach the installation's folder; sets
# HASKAP_TOOLCHAINS first (unless set) so the pinned toolchains are still found.
# The session folder is marked a scratch root (harness.paths.mark_scratch_root):
# the demo loads test stand-ins, so it runs under test mode.
def isolate_early(data: Path) -> None:
    import os

    from harness import paths
    from harness.runtime import toolchains

    paths.mark_scratch_root(data)
    os.environ.setdefault("HASKAP_TOOLCHAINS", str(toolchains.root()))
    os.environ.pop("HASKAP_DATA_HOME", None)
    os.environ.update({"HASKAP_LAYOUT": "xdg", "HASKAP_HOME": str(data / "haskap_home"),
                       "XDG_CONFIG_HOME": str(data / "xdg_config_home"),
                       "XDG_DATA_HOME": str(data / "xdg_data_home"),
                       "XDG_STATE_HOME": str(data / "xdg_state_home"),
                       "XDG_CACHE_HOME": str(data / "xdg_cache_home")})


# Removes the session directories last modified more than days ago, never one
# whose demo.pid names a live process; prints each removal and kept session.
# Returns: 0.
def prune(sessions: Path, days: float) -> int:
    import os

    cutoff = time.time() - days * 86400
    removed = 0
    for d in sorted(sessions.glob("*")) if sessions.is_dir() else []:
        if not d.is_dir() or d.stat().st_mtime >= cutoff:
            continue
        try:
            os.kill(int((d / "demo.pid").read_text()), 0)
            print(f"kept (a demo is running from it): {d}")
            continue
        except (OSError, ValueError):
            pass
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
        print(f"removed: {d}")
    print(f"{removed} session(s) older than {days:g} day(s) removed from {sessions}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
