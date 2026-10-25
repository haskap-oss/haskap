# tests/journeys/test_journey_handoff.py
# Purpose: Checks that a builder whose Claude subscription reaches its usage limit hands
#   the task to the GLM Coding Plan with separate credentials, its context kept and no
#   replay.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The builder's chain is [the Claude subscription, the GLM Coding Plan]: two real
# runs of the pinned Claude Code in one run, each with its own configuration
# directory and credential, against one simulated service that answers as
# Anthropic and as Z.ai (JourneyCoding in tests/support/journey_world.py). The
# Claude entry writes the fix and appends a test, then reaches its usage limit on
# the next request (scripted as Anthropic words it). The chain moves to the
# Coding Plan, and the run finishes through review, its final checks and the
# integrity validation. Checked from what the stand-ins and the product
# recorded: each provider saw only its own credential, and neither credential
# is in the other's requests, any model request text, any other process or the
# run's records; the Coding Plan's first request carries the task and a handoff
# of what the Claude entry did; the completed tool action ran once and its work
# is in the final change; the chain transition and billing records name both
# entries. Needs the pinned Claude Code (./setup.sh install claude-code).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.subscription import claude_code
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import secret_in, shot, shots_dir
from tests.support.journeys import CLAUDE_MARK, claude_to_glm
from tests.support.zai_coding_world import KEY

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Module-scoped fixture: the journeys.claude_to_glm run; its world is closed after the
# module.
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    out = claude_to_glm(tmp_path_factory.mktemp("handoff"))
    yield out
    out["world"].close()


# Function-scoped fixture: the module's run with its world's environment applied to this
# test.
@pytest.fixture
def j(made, monkeypatch):
    made["world"].apply_env(monkeypatch)
    return made


# Returns: Every access and refresh token the Claude sign-in stand-in issued.
def _tokens(coding):
    return {*coding.access, *coding.refresh}


# The run waits for approval after one round with integrity passed, both reviews pass on
# OpenAI, and the build's lineage names Anthropic then Z.ai.
def test_the_run_finished_through_review_and_its_checks(j):
    w, run_dir = j["world"], j["run_dir"]
    from harness.ui import reader

    [outcome] = w.events(run_dir, "ticket_outcome")
    assert outcome["status"] == "awaiting_approval" and outcome["rounds_used"] == 1
    [post] = w.events(run_dir, "postrun_result")
    assert post["state"] == "passed" and reader.integrity_of(run_dir)["state"] == "passed"
    assert [(e["role"], e["verdict"], e["family"]) for e in w.events(run_dir, "verdict")] == [
        ("security_reviewer", "pass", "openai"), ("architecture_reviewer", "pass", "openai")] or (
        sorted((e["role"], e["verdict"], e["family"]) for e in w.events(run_dir, "verdict")) == [
            ("architecture_reviewer", "pass", "openai"), ("security_reviewer", "pass", "openai")])
    # The candidate's lineage: the families that wrote it, in order, and the entries that ran.
    [build] = w.events(run_dir, "build")
    assert build["lineage"] == ["anthropic", "zai"] and build["model"] == "glm-coding/glm-5.3"
    assert build["ran"] == ["anthropic/claude-sonnet-5", "glm-coding/glm-5.3"]


# The chain transition, billing rows and plan calls name the Claude subscription (paused
# at its confirmed limit with the provider's reset time) and the GLM Coding Plan, in
# separate sessions, with nothing paid.
def test_the_chain_transition_and_the_billing_records_name_both_entries(j):
    w, run_dir = j["world"], j["run_dir"]
    [hop] = w.events(run_dir, "chain_transition")
    assert (hop["agent_id"], hop["role"], hop["outcome"]) == ("builder-a", "builder", "switched")
    assert (hop["from_route"], hop["from_model"]) == ("claude-code", "anthropic/claude-sonnet-5")
    assert (hop["to_route"], hop["to_model"]) == ("glm-coding", "glm-coding/glm-5.3")
    assert (hop["from_index"], hop["to_index"]) == (0, 1)
    assert hop["cause"]["class"] == "limit" and hop["cause"]["confirmed"] is True
    assert hop["cause"]["reset_at"] == int(j["reset_at"]), "the provider's own reset time"
    assert hop["constraints"]["capability"]["ok"] and hop["constraints"]["availability"]["ok"]
    assert hop["constraints"]["spending"]["applies"] is False, "a subscription entry spends nothing"
    rows = w.records(run_dir, "billing.jsonl")
    [moved] = [r for r in rows if r.get("kind") == "chain_transition"]
    assert (moved["from_route"], moved["to_route"]) == ("claude-code", "glm-coding")
    routes = w.events(run_dir, "billing_routes")[0]
    assert {(r["agent"], r["route"], r["kind"]) for r in routes["chain_routes"]
            if r["agent"] == "builder-a"} == {("builder-a", "claude-code", "plan"),
                                              ("builder-a", "glm-coding", "plan")}
    assert set(routes["accounts"]) == {"claude-code", "glm-coding"}
    first, second = [e for e in w.events(run_dir, "plan_call") if e["role"] == "builder"]
    assert (first["provider"], first["outcome"], first["failure"]) == (
        "claude-code", "paused", "allowance_exhausted")
    assert (second["provider"], second["outcome"]) == ("glm-coding", "ok")
    assert first["thread_id"] != second["thread_id"], "a session of its own, not the Claude one resumed"
    assert first["runtime"]["auth_method"] == "claude.ai" and second["runtime"]["auth_method"] == "zai_api_key"
    # Nothing was paid: the move was from one subscription to another.
    assert not [e for e in w.events(run_dir, "call_dispatched") if e["role"] == "builder"]
    assert not [e for e in w.events(run_dir, "billing_transition") if e["billed_to"] == "api_fallback"]


# Z.ai received only its key and Anthropic only the sign-in's tokens; no secret is in
# model request text or the run's records; the two configuration directories are
# separate; and the Z.ai key was held only by the Coding Plan runtime's processes.
def test_each_entry_used_only_its_own_credential_in_its_own_configuration_directory(j):
    w, run_dir = j["world"], j["run_dir"]
    coding = w.coding
    issued = _tokens(coding.world)
    assert issued, "the Claude sign-in issued tokens"
    # What Z.ai was sent: the Z.ai key as a bearer token, nothing else, from the pinned Claude Code.
    assert coding.zai_log and all(r["host"] == "api.z.ai" for r in coding.zai_log)
    assert {r["authorization"] for r in coding.zai_log} == {f"Bearer {KEY}"}
    assert {r["x_api_key"] for r in coding.zai_log} == {""}
    z_messages = [r for r in coding.zai_log if r["path"].endswith("/v1/messages")]
    assert len(z_messages) == len(w.seen("glm-coding")) == 2
    # What Anthropic was sent: the sign-in's own access token, never the Z.ai key.
    a_messages = [r for r in coding.anthropic_log if r["path"] == "/v1/messages"]
    assert len(a_messages) == len(w.seen("claude-code")) == 2
    for r in coding.anthropic_log:
        assert KEY not in r["authorization"] + r["x_api_key"], r
        if r["authorization"]:
            assert r["authorization"].removeprefix("Bearer ") in issued
    assert all(r["authorization"].removeprefix("Bearer ") in coding.world.access for r in a_messages)
    assert not any(t in r["authorization"] for r in coding.zai_log for t in issued)
    # Neither Z.ai's nor Anthropic's other hosts were used by the wrong runtime, and nothing foreign.
    assert coding.world.foreign == []
    assert {r["host"] for r in coding.anthropic_log} <= {"api.anthropic.com", "platform.claude.com",
                                                         "claude.com", "claude.ai"}
    # No secret in the text of any model request, whichever connection it went to.
    from tests.support import provider_standin, zai_standin

    secrets = [KEY, zai_standin.KEY, *provider_standin.GOOD.values(), *issued]
    for row in w.script.log:
        assert not [s for s in secrets if s in row["text"]], (row["route"], row["role"])
    # The two runtimes' configuration directories are apart, each holds its own state.
    claude_cfg = claude_code.config_dir(claude_code.CLAUDE)
    glm_cfg = claude_code.config_dir(claude_code.GLM_CODING)
    assert claude_cfg != glm_cfg and not glm_cfg.is_relative_to(claude_cfg) \
        and not claude_cfg.is_relative_to(glm_cfg)
    assert claude_cfg.parent.name == "claude-code" and glm_cfg.parent.name == "glm-coding"
    first, second = [e for e in w.events(run_dir, "plan_call") if e["role"] == "builder"]
    assert list(claude_cfg.rglob(f"{first['thread_id']}*")) and not list(glm_cfg.rglob(f"{first['thread_id']}*"))
    assert list(glm_cfg.rglob(f"{second['thread_id']}*")) and not list(claude_cfg.rglob(f"{second['thread_id']}*"))
    assert any(secret_in(claude_cfg, t) for t in issued), "the sign-in is kept in the Claude home"
    assert not [t for t in issued if secret_in(glm_cfg, t)], "the Claude token is not in the GLM home"
    assert secret_in(claude_cfg, KEY) == [] and secret_in(glm_cfg, KEY) == [], \
        "the Z.ai key is in no configuration directory (it is passed in the environment only)"
    # Not in the run's records either.
    for secret in (KEY, *issued, *provider_standin.GOOD.values(), zai_standin.KEY):
        assert secret_in(run_dir, secret) == [], secret
    # What the processes held, read while they ran: the Z.ai key only in the Coding Plan
    # runtime's own processes, the sign-in's tokens in none (they are read from its
    # directory by Claude Code itself), API keys never in a Claude Code process.
    holds = j["world"].watch.holds
    kinds = j["world"].watch.kinds
    assert ("claude", str(claude_cfg)) in kinds and ("claude", str(glm_cfg)) in kinds
    assert {c for (_k, c) in kinds if c} == {str(claude_cfg), str(glm_cfg)}
    z = {(k, c) for (k, c, label) in holds if label == "z-coding-key"}
    assert ("claude", str(glm_cfg)) in z
    assert {c for (_k, c) in z} == {str(glm_cfg)}, f"the Z.ai key reached {z}"
    assert {k for (k, _c) in z} <= {"claude", "bwrap", "forward"}, "never a tool process"
    assert not [h for h in holds if h[2] == "claude-sign-in"], "a sign-in token was in a process's environment"
    assert {c for (_k, c, label) in holds if label == "api-keys"} == {""}, \
        "an API key reached a Claude Code process"


# The Coding Plan's first request has the same task word for word plus a handoff naming
# the usage limit and the completed terminal action, and its own command does only the
# remaining work.
def test_the_coding_plan_is_given_the_task_and_what_the_claude_entry_did(j):
    w = j["world"]
    claude_first = next(r for r in w.seen("claude-code", "builder") if r["results"] == 0)
    glm_first = next(r for r in w.seen("glm-coding", "builder"))
    assert glm_first["results"] == 0, "a conversation of its own"
    task, handoff = glm_first["user"].split("\n\nHANDOFF.", 1)
    # Each entry's runtime is also told how it takes the answer, where its
    # tools work and its request budget, after the task (plan_role).
    claude_task, notes = claude_first["user"].split("\n\nHOW TO ANSWER HERE:", 1)
    assert task == claude_task, "the same task, word for word"
    assert "\n\nHOW TO ANSWER HERE:" in handoff and "REQUEST BUDGET" in notes
    assert "TICKET T-1" in task and "total_pages" in task
    assert "plan usage limit reached" in handoff.lower(), "why the earlier session stopped"
    assert "called terminal" in handoff and CLAUDE_MARK in handoff, "what it did"
    assert "do not repeat work that is done" in handoff
    # The tool result the Claude entry saw is in the handoff too: the action completed.
    assert "->" in handoff
    # A model that had not been told would have started over; this one finished what was left.
    command = glm_first["args"]["command"]
    assert CLAUDE_MARK not in command and "per_page < 1" in command


# The Claude entry's tool action ran once, each entry made one different terminal call,
# and the selected change holds both entries' work once each with tests passing and
# efficacy verified.
def test_the_completed_tool_action_is_not_replayed_and_the_finished_work_is_kept(j):
    w, run_dir = j["world"], j["run_dir"]
    hooks = w.records(run_dir, "hooks.jsonl")
    builder = [h for h in hooks if h["role"] == "builder"]
    assert len(builder) == 2 and len({h["conversation_id"] for h in builder}) == 2
    ran = [h for h in builder if CLAUDE_MARK in h["attempted"]]
    assert len(ran) == 1, "the first entry's action ran once"
    # The stand-in's own log of the tool calls each model made.
    claude_calls = [r["args"].get("command", "") for r in w.seen("claude-code", "builder") if r["tool"] == "terminal"]
    glm_calls = [r["args"].get("command", "") for r in w.seen("glm-coding", "builder") if r["tool"] == "terminal"]
    assert len(claude_calls) == 1 and len(glm_calls) == 1
    assert claude_calls[0] != glm_calls[0] and "test_a_partial_last_page_counts" not in glm_calls[0]
    # The workspace: the change that was selected holds the first entry's test exactly once and the
    # second's work as well.
    [build] = w.events(run_dir, "build")
    copy = Path(builder[0]["working_dir"]).parents[1]
    tests = subprocess.run(["git", "-C", str(copy), "show", f"{build['branch']}:test_paginate.py"],
                           capture_output=True, text=True, check=True).stdout
    source = subprocess.run(["git", "-C", str(copy), "show", f"{build['branch']}:src/paginate.py"],
                            capture_output=True, text=True, check=True).stdout
    assert tests.count("def test_a_partial_last_page_counts") == 1, tests
    assert tests.count("def test_per_page_below_one_is_refused") == 1, tests
    assert "if per_page < 1" in source
    assert build["tests_passed"] is True and build["efficacy_outcome"] == "verified"


# The billing view of the finished run is on the plan and not paused, and names the
# switch from the Claude subscription to the GLM Coding Plan for a usage limit, as
# Activity does.
def test_a_finished_run_that_moved_to_another_subscription_is_not_reported_as_paused(j):
    from harness.ui import reader

    view = reader.billing_view(j["run_dir"])
    assert view["state"] == "plan" and view["now"] != "Paused at a subscription limit", view["now"]
    # The move is on the record in words: the agent, both connections by name, and why.
    [move] = [m for m in view["chain"] if m["outcome"] == "switched"]
    assert (move["agent"], move["from"], move["to"]) == ("Builder", "Claude subscription", "GLM Coding Plan")
    assert move["what"] == "usage limit"
    assert [t["to"] for t in view["transitions"]][-1] == "plan"
    feed = [r["what"] for r in reader.live_view(j["run_dir"])["activity"] if r["event"] == "chain_transition"]
    assert feed and "GLM Coding Plan" in feed[0] and "Claude subscription" in feed[0]


# In Chrome at desktop and phone widths the run page reads ready for review with
# integrity and both reviews passed and no horizontal overflow; on desktop the usage
# details list the one chain move.
# Side effects: With HASKAP_TEST_SHOTS set, writes screenshots and a transcript of what
#   each host saw.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_run_page_reads_ready_for_review_on_both_widths(j, tmp_path):
    from tests.support.browser import Page

    w = j["world"]
    for size, (width, height) in SIZES.items():
        page = Page(tmp_path / f"chrome-{size}", width=width, height=height)
        try:
            signin.open_signed_in(page, w.ui, f"/#run/{j['run_id']}")
            page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]"
                    "[data-integrity=passed]') && document.getElementById('integrity'), 90000); return 1", timeout=120)
            facts = page.js("""const t = document.body.innerText;
                // The review rows are the Review tab's.
                selectTab('review');
                const reviews = [...document.querySelectorAll('[data-part=review-check]')]
                  .filter(r => r.getClientRects().length).map(r => r.dataset.key + ':' + r.dataset.state);
                selectTab('approve');
                return {passed: document.getElementById('integrity').className.includes('integrity-passed'),
                        security: reviews.includes('security_reviewer:passed'),
                        design: reviews.includes('architecture_reviewer:passed'),
                        wide: document.documentElement.scrollWidth - innerWidth, text: t};""")
            shot(page, f"journey2-handoff-ready-{size}.png")
            if size == "desktop":
                page.js("document.getElementById('billing-details')?.click(); return 1")
                page.js("await until(() => document.querySelector('[role=dialog] #chain-moves')); return 1")
                # The one move along the builder's chain, its own line in the usage details.
                moves = page.js("return [...document.querySelectorAll('[role=dialog] #chain-moves > li')]"
                                ".map(li => li.innerText)")
                assert len(moves) == 1 and "Builder continued on GLM Coding Plan" in moves[0], moves
                assert "after Claude subscription stopped: usage limit" in moves[0], moves
                shot(page, f"journey2-handoff-usage-{size}.png")
            assert page.errors == []
        finally:
            page.close()
        assert facts["passed"] and facts["security"] and facts["design"] and facts["wide"] <= 1, (size, facts)
    out = shots_dir()
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "journey2-handoff-transcript.txt").write_text(
            "\n".join(w.transcript()) + "\n\nwhat the Z.ai host saw:\n"
            + "\n".join(f"  {r['method']} {r['path']}  auth={r['authorization'][:14]}..."
                        for r in w.coding.zai_log)
            + "\n\nwhat the Anthropic hosts saw:\n"
            + "\n".join(f"  {r['host']} {r['method']} {r['path']}  auth={r['authorization'][:24]}..."
                        for r in w.coding.anthropic_log) + "\n")

