# tests/research_vision/test_search_limit_routes.py
# Purpose: Checks how each search route keeps a run's search limit and what Strict
#   search limits deny and keep, across the one record (routes.ENFORCEMENT), the
#   provider cards, the Settings switch, the hook's own errors, the start check and late
#   answers.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No request leaves this machine; the runtimes' own behaviour is tested in
# tests/subscriptions/test_search_strict.py.

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

from harness.research import helper_search as hs
from harness.research import routes
from harness.research import run as research_run
from harness.research.search import UnavailableSearch
from tests.research_vision.test_search_routes import rts_of


# Returns: A definition whose research agent runs model on the ChatGPT plan, with
#   params.
def _team(model: str, **params) -> dict:
    return {"parameters": {"agents": {"research": {"profile": "research", "chain": [
        {"route": "chatgpt", "model": model}]}}, **params}}


# ------------------------------------------------------------------ the record

# Each route and model has one enforcement kind (hard, hooked or best effort), each
# kind's treatment under strict limits is fixed, and every subscription helper model
# keeps the limit before dispatch.
def test_each_route_and_model_keeps_the_limit_in_one_named_way():
    kinds = {(c, m): routes.enforcement(c, m).kind for c, m in (
        ("claude-code", "anthropic/claude-haiku-5-5"), ("glm-coding", "glm-coding/glm-5.3-flash"),
        ("kimi-code", "kimi-code/kimi-for-coding"), ("chatgpt", "openai/gpt-6-luna"),
        ("chatgpt", "gpt-5.6-terra"), ("chatgpt", "openai/gpt-5.5"),
        ("chatgpt", "gpt-daybreak-blue-latest"), ("chatgpt", ""), ("kimi", "kimi/kimi-k3"))}
    assert kinds == {
        ("claude-code", "anthropic/claude-haiku-5-5"): routes.HARD,
        ("glm-coding", "glm-coding/glm-5.3-flash"): routes.HARD,
        ("kimi-code", "kimi-code/kimi-for-coding"): routes.HOOKED,
        ("chatgpt", "openai/gpt-6-luna"): routes.HOOKED,
        ("chatgpt", "gpt-5.6-terra"): routes.HOOKED,
        # OpenAI's hosted search tool, and a model not known to ask its hook.
        ("chatgpt", "openai/gpt-5.5"): routes.BEST_EFFORT,
        ("chatgpt", "gpt-daybreak-blue-latest"): routes.BEST_EFFORT,
        ("chatgpt", ""): routes.BEST_EFFORT,
        ("kimi", "kimi/kimi-k3"): routes.HARD}
    assert routes.enforcement("gemini") is None
    under = {e.kind: e.under_strict for e in routes.ENFORCEMENT}
    assert under == {routes.HARD: routes.STRICT_ALLOWED, routes.HOOKED: routes.STRICT_CHECKED,
                     routes.BEST_EFFORT: routes.STRICT_DISABLED}
    # Every helper model of a subscription keeps the limit before dispatch.
    assert all(routes.enforcement(c, m).kind != routes.BEST_EFFORT
               for c, m in routes.HELPER_MODELS.items())


# Only hard routes are labelled Hard; the hooked routes say they are hard while the hook
# answers and that a search may have been sent, and the Claude row names its 8 backend
# searches.
def test_a_route_that_can_fail_open_is_never_labelled_hard():
    for e in routes.ENFORCEMENT:
        v = e.view()
        if e.kind == routes.HARD:
            assert v["label"] == "Hard" and "may have been sent" not in e.residual
        else:
            assert "Hard" != v["label"] and "sent" in e.residual
    hooked = [e for e in routes.ENFORCEMENT if e.kind == routes.HOOKED]
    assert {e.connection for e in hooked} == {"kimi-code", "chatgpt"}
    assert all(e.label == "Hard while Haskap's hook answers" for e in hooked)
    assert all("fails open" not in e.label and "may have been sent" in e.residual for e in hooked)
    # The Claude row says the one known excess: up to 8 backend searches.
    assert "8 backend searches" in routes.enforcement("claude-code").residual


# ------------------------------------------------------------------ strict search limits

# Strict search limits are retired with the search limits (2026-11-20): off for every new run
# whatever was saved, and not saved again; an older run that kept them on keeps its own value.
def test_strict_limits_are_off_for_new_runs_and_an_old_run_keeps_its_own():
    from harness.research import search_policy
    from harness.runtime import search_settings

    assert search_settings.current().strict is False
    assert routes.strict_of({}) is False
    kept = search_policy.compute(_team("openai/gpt-5.5")["parameters"])
    assert kept["strict"] is False and kept["limit"] is None
    assert search_settings.save({"strict": True})["ok"] is True
    assert search_settings.current().strict is False
    assert "strict" not in json.loads(search_settings.handoff())
    old = {**kept, "strict": True}
    assert routes.strict_of({"search_policy": old}) is True
    assert routes.strict_of({"search_policy": old, "search_strict": False}) is False


# Under strict limits a GPT-5.5 researcher gets Haskap's web_search through a hooked
# helper model and never its hosted search; without strict limits it keeps its own.
@pytest.mark.usefixtures("web_search_on")
def test_strict_limits_give_a_gpt_5_5_researcher_a_hooked_helper_never_its_hosted_search(
        monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    pol = research_run.policy_for(_team("openai/gpt-5.5", search_strict=True), None)
    pol.rts = rts
    assert pol.strict is True
    # No search with its own (hosted) tool ...
    r = pol.resolve("chatgpt", "gpt-5.5")
    assert r.ok and r.via == routes.HELPER and r.route.connection == "chatgpt"
    assert pol.own_grant("chatgpt", "gpt-5.5") is None
    # ... but Haskap's web_search, as one helper turn on a model that asks first.
    backend, meta = pol.backend_for("chatgpt")
    assert isinstance(backend, hs.RuntimeSearch) and backend.strict
    assert meta["model"] == "openai/gpt-6-luna"
    assert routes.enforcement("chatgpt", meta["model"]).kind == routes.HOOKED
    # A model that asks its hook keeps its own search.
    assert pol.own_grant("chatgpt", "gpt-6-luna") is True
    # Best effort accepted (strict off): its own hosted search, as before.
    loose = research_run.policy_for(_team("openai/gpt-5.5", search_strict=False), None)
    loose.rts = rts
    assert loose.resolve("chatgpt", "gpt-5.5").via == routes.OWN
    assert loose.own_grant("chatgpt", "gpt-5.5") is True
    # A role call set up as a run sets one up: its own runtime gets no
    # search on gpt-5.5, and its sessions are opened under strict limits.
    from harness.research.tools import native_grant, uninstall
    from harness.subscription import plan_role

    rr = research_run.RunResearch(run_dir=tmp_path / "run", roles={}, backend=None,
                                  policy=pol)
    from harness.record.budget import Ledger

    handle, _ctx = rr.install(web=frozenset({"web_search"}), label="research",
                              stage="research", role="research",
                              ledger=Ledger(run_usd_ceiling=0))
    try:
        assert native_grant(handle, "chatgpt", "gpt-5.5") == (handle, None)
        own, cap = native_grant(handle, "chatgpt", "gpt-6-luna")
        assert cap is True
        assert plan_role._search_args(own, "chatgpt").get("search_strict") is True
    finally:
        uninstall(handle)
    # The supervisor grants the helper session, not a gpt-5.5 search session.
    _, extra = routes.broker_grants(_team("openai/gpt-5.5", search_strict=True)["parameters"],
                                    rts=rts)
    assert extra == {("openai", "gpt-6-luna")}


# A best-effort helper model is refused under strict limits, and Start says why and
# where to change it; with strict limits off it starts.
@pytest.mark.usefixtures("web_search_on")
def test_a_best_effort_helper_model_is_refused_under_strict_limits_with_the_reason(monkeypatch):
    rts = rts_of(monkeypatch, connected=("chatgpt",))
    team = _team("openai/gpt-5.5", search_strict=True, search_model="openai/gpt-5.5",
                 search_required=True)
    pol = research_run.policy_for(team, None)
    pol.rts = rts
    backend, _meta = pol.backend_for("chatgpt")
    assert isinstance(backend, UnavailableSearch)
    assert "strict search limits are on" in backend.reason and "hosted search" in backend.reason
    why = routes.start_refusal(team["parameters"], rts=rts)
    assert "strict search limits are on" in why and "new runs have no search limit" in why
    team["parameters"]["search_strict"] = False
    assert routes.start_refusal(team["parameters"], rts=rts) == ""


# The broker refuses a strict search session on a best-effort model only.
@pytest.mark.usefixtures("web_search_on")
def test_the_broker_refuses_a_search_session_on_a_best_effort_model_under_strict_limits():
    from harness.subscription import broker

    # Returns: The broker session's search refusal for provider and model, or "".
    def why(provider, model):
        return broker.Session(provider=provider, model=model, instructions="",
                              tools_socket=None, search=True, search_strict=True).search_refusal()

    assert "hosted search tool" in why("openai", "gpt-5.5")
    assert why("openai", "gpt-6-luna") == ""
    assert why("kimi-code-signin", "k") == ""
    assert why("claude-code", "x") == ""


# A helper whose search was withdrawn at the session's start check raises
# SearchUnavailable, closes the session and gives the search back.
def test_a_helper_whose_search_was_withdrawn_at_the_start_check_sends_nothing(monkeypatch):
    rts = rts_of(monkeypatch)
    counter = hs.SearchCounter(limit=3)
    closed: list = []

    # Stand-in helper session that records being closed and refuses any turn.
    class Sess:
        # Records the close.
        def close(self):
            closed.append(True)

        # Errors: AssertionError, as no turn may be sent.
        def turn(self, **kw):  # pragma: no cover - never reached
            raise AssertionError("no turn is sent")

    seen: list = []

    # Records the session arguments and returns a Sess whose search was withdrawn.
    def session(**kw):
        seen.append(kw)
        return Sess(), {"thread_id": "t", "search_withdrawn": "Haskap's search hook did not "
                                                              "start or did not ask (exit 1)"}

    rs = hs.RuntimeSearch(routes.route_for("kimi-code", rts), model="kimi-code/kimi-for-coding",
                          counter=counter, session=session, strict=True,
                          status=lambda: routes.route_for("kimi-code", rts))
    with pytest.raises(hs.SearchUnavailable, match="did not start or did not ask"):
        rs.search("haskap", 3)
    assert seen[0]["search_strict"] is True and closed == [True]
    assert counter.used == 0, "nothing was sent: the search is given back"


# ------------------------------------------------------------------ the cards

# No provider card speaks of a search limit now (web search has none), and a refused route
# still shows its refusal with Check again.
def test_no_card_speaks_of_a_search_limit_and_a_refusal_keeps_check_again(monkeypatch):
    from harness.research import refusals
    from harness.ui import search_view

    rts = rts_of(monkeypatch)
    cards = {c: search_view.card(c, rts) for c in (*routes.SUBSCRIPTION_ROUTES, "kimi")}
    for c, card in cards.items():
        assert "Search limit" not in card["line"] and "Strict" not in card["line"], c
    assert "billed to this key" in cards["kimi"]["line"]
    refusals.record("chatgpt", "http 401 Unauthorized: rejected_by_hardened_oauth_boundary")
    refused = search_view.card("chatgpt", rts)
    assert refused["check_again"] and refused["status"] == routes.REFUSED
    assert "Check again sends one search." in refused["line"]
    assert "rejected_by_hardened_oauth_boundary" in refused["line"]


# The search settings have no Strict search limits now, and the Settings page no Web search
# section (its script is gone).
def test_settings_have_no_strict_limits_and_no_web_search_section():
    from pathlib import Path

    from harness.ui import search_settings_view

    v = search_settings_view.view(rts={})
    assert "strict" not in v and "strict_line" not in v
    root = Path(routes.__file__).resolve().parents[3]
    assert not (root / "harness/ui/page/websearch.js").exists()
    assert "drawWebSearchSettings" not in (root / "harness/ui/index.html").read_text()


# ------------------------------------------------------------------ the hook and its check

# Returns: The path of the search gate hook script.
def _hook_path():
    from harness.subscription import search_gate_hook

    return search_gate_hook.__file__


# The search gate hook exits 2 with a block message when it cannot write its question.
def test_the_hook_blocks_on_an_error_of_its_own(tmp_path):
    here = tmp_path / "sid"
    here.mkdir()
    os.chmod(here, 0o500)
    try:
        p = subprocess.run([sys.executable, "-I", _hook_path(), str(tmp_path)],
                           input=json.dumps({"session_id": "sid", "tool_name": "webrun",
                                             "tool_use_id": "c1"}),
                           capture_output=True, text=True, timeout=30, check=False)
    finally:
        os.chmod(here, 0o700)
    assert p.returncode == 2, (p.returncode, p.stderr)
    assert "search gate failed" in p.stderr and "not run" in p.stderr


# The start check passes Haskap's hook for both tool shapes and leaves nothing behind,
# and fails a hook that cannot start or answers no with exit 0.
def test_the_start_check_passes_haskaps_hook_and_fails_one_that_does_not_ask_or_block(tmp_path):
    import shlex

    from harness.subscription import search_gate_check as sgc

    ours = shlex.join([sys.executable, "-I", _hook_path(), str(tmp_path / "gate")])
    assert sgc.check(ours, tmp_path / "gate", tool_name="webrun", id_key="tool_use_id") == ""
    assert sgc.check(ours, tmp_path / "gate", tool_name="WebSearch", id_key="tool_call_id") == ""
    assert not list((tmp_path / "gate").iterdir()), "the check leaves nothing behind"
    # A hook that never asks (or cannot start).
    why = sgc.check("/nonexistent/python3 -I hook.py x", tmp_path / "gate", tool_name="webrun",
                    id_key="tool_use_id")
    assert "could not be checked" in why and "nonexistent" in why
    # One that asks, then lets every search run whatever Haskap says.
    yes = tmp_path / "yes.py"
    with open(_hook_path(), encoding="utf-8") as fh:
        hook_text = fh.read()
    yes.write_text(hook_text.replace(
        'return 0 if said == "allow" else _block', 'return 0 if said else _block'))
    why = sgc.check(shlex.join([sys.executable, "-I", str(yes), str(tmp_path / "gate")]),
                    tmp_path / "gate", tool_name="webrun", id_key="tool_use_id")
    assert why == "Haskap's search hook answered no with exit 0, not 2"


# Writes an ask file for call cid that is age seconds old.
def _old_ask(here, cid: str, tool: str, age: float) -> None:
    ask = here / f"ask-{cid}.json"
    ask.write_text(json.dumps({"tool_call_id": cid, "tool_name": tool, "tool_input": {}}))
    t = time.time() - age
    os.utime(ask, (t, t))


# For Codex and Kimi, a question older than the hook's wait is answered refused and
# takes no search, while a fresh one is allowed.
@pytest.mark.parametrize("runtime", ["codex", "kimi"])
def test_an_answer_too_late_for_the_hook_to_read_takes_no_search(tmp_path, runtime):
    from harness.subscription import codex_runtime, search_cap, search_gate_hook
    from harness.subscription import kimi_runtime as kr
    from harness.subscription import kimi_server as ks

    if runtime == "codex":
        a = codex_runtime.AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path / "h",
                                    workdir=tmp_path / "w", search=True, search_cap=2)
        tool = codex_runtime.GATE_TOOL
    else:
        a = kr.AcpRuntime(instructions="R", search=True, search_cap=2)
        tool = ks.SEARCH_TOOL
    here = tmp_path / "gate"
    here.mkdir()
    _old_ask(here, "late", tool, search_gate_hook.WAIT_SECONDS + 1)
    _old_ask(here, "fresh", tool, 0)
    stop = threading.Event()
    t = threading.Thread(target=a._gate, args=(here, stop))
    t.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (here / "answer-late").exists() \
            or not (here / "answer-fresh").exists():
        time.sleep(0.02)
    stop.set()
    t.join(5)
    assert (here / "answer-late").read_text() == search_cap.REFUSED_NOTE
    assert (here / "answer-fresh").read_text() == "allow"
    assert a.allowance.started == 1 and a._permitted == {"fresh"}
