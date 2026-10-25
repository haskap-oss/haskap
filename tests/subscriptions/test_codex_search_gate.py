# tests/subscriptions/test_codex_search_gate.py
# Purpose: Checks that Codex's search limit is kept before dispatch on the pinned Codex
#   0.160 through Haskap's PreToolUse hook, and what stays best effort.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_search_backend.py imports _turn.
# Codex runs a PreToolUse hook before its standalone search tool (named webrun to the
# hook) and sends nothing when the hook blocks it. In a session granted search the hook
# is Haskap's (codex_runtime.GATE_TOOL): it asks the session, which takes one search
# from the allowance (and the run's shared searches) or refuses, before the search
# request leaves. A hook that times out or cannot start lets Codex run the search, which
# is then counted as it starts and stopped by the interrupt. Nothing leaves 127.0.0.1:
# Codex talks to the Responses stand-in, whose /alpha/search records each search it is
# sent.

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from harness.subscription import codex_runtime, search_cap
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import call, text

pytestmark = pytest.mark.toolchain


# Returns a Codex standalone search call for one query.
def _web(q: str) -> dict:
    return call("run", {"search_query": [{"q": q}]}, namespace="web")


# Runs one Codex turn on a session granted search, with the model's replies in order
# then "done" (replies None keeps the current script); patch may alter the AppServer
# before start.
# Returns: The AppServer, the turn result, the reported items and the request bodies
# seen.
def _turn(codex, replies, *, cap=None, budget=None, name="s", patch=None):  # noqa: F811
    seen: list = []
    lock = threading.Lock()

    # Stand-in Responses reply: the next queued reply, then "done".
    def script(body, n):
        with lock:
            seen.append(body)
            k = len(seen) - 1
        return replies[k] if k < len(replies) else text("done")

    if replies is not None:
        codex["script"] = script
    a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                home=codex["tmp"] / name, workdir=codex["tmp"] / f"{name}-work",
                                search=True, search_cap=cap, search_budget=budget)
    if patch is not None:
        patch(a)
    items: list = []
    a.on_item = items.append
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
    finally:
        a.close()
    return a, out, items, seen


# Returns the turn's webSearch items.
def _searches(out) -> list[dict]:
    return [i for i in out.items if i.get("type") == "webSearch"]


# Checks that with a cap of 1 the second search is refused by the hook unsent, the model
# is told why, and the turn completes.
@needs_codex()
def test_codex_asks_haskap_before_each_search_and_one_past_the_allowance_is_never_sent(codex):  # noqa: F811
    a, out, items, seen = _turn(codex, [_web("haskap berry"), _web("haskap jam")], cap=1)
    assert a.boundary["search_gate"] == "hook"
    # Only the allowed search reached the provider; the turn was not cut.
    assert [s["body"] for s in codex["search"]] and len(codex["search"]) == 1
    assert out.status == "completed" and not out.error
    done, refused = _searches(out)
    assert done["status"] == "completed"
    assert refused["status"] == "failed" and refused["sent"] is False
    assert search_cap.is_limit(refused) and refused["query"] == "haskap jam"
    assert "refused it when the runtime asked to run it, so it was not sent" in \
        refused["error"]["message"]
    assert a.boundary["search_allowance"]["enforced_by"] == "hook"
    assert a.allowance.started == 1
    # The model was told why, as the search's result, and went on.
    assert search_cap.REFUSED_NOTE in json.dumps(seen[2])
    assert refused in items


# Checks that three searches asked at once with a cap of 1 send one, which completes,
# and refuse two.
@needs_codex()
def test_searches_asked_for_at_once_send_no_more_than_the_allowance_and_keep_the_allowed_one(
        codex):  # noqa: F811
    _a, out, _items, _seen = _turn(
        codex, [{"calls": [_web("haskap berry"), _web("haskap jam"), _web("haskap tea")]}],
        cap=1)
    assert len(codex["search"]) == 1
    states = sorted((s["status"], s.get("sent")) for s in _searches(out))
    # The allowed one completed with its results (no interrupt ended it).
    assert states == [("completed", None), ("failed", False), ("failed", False)]
    assert out.status == "completed" and not out.error


# Checks that two concurrent sessions sharing a run budget of 2 send at most 2 searches
# and refuse the rest at the limit.
@needs_codex()
def test_sessions_sharing_the_runs_last_searches_send_no_more_than_the_limit(codex):  # noqa: F811
    from harness.research.helper_search import SearchCounter

    budget = SearchCounter(limit=2)
    results: dict = {}

    # Stand-in Responses reply: two searches per session, then "done".
    def script(body, n):
        # Each session searches twice, one after the other, then answers.
        calls = sum(1 for it in body.get("input", []) if it.get("type") == "function_call")
        return _web(f"haskap {n}") if calls < 2 else text("done")

    codex["script"] = script

    # Runs one session's turn and keeps its result under name.
    def one(name):
        results[name] = _turn(codex, None, budget=budget, name=name)

    ts = [threading.Thread(target=one, args=(n,)) for n in ("left", "right")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(240)
    sent = len(codex["search"])
    asked = sum(len(_searches(r[1])) for r in results.values())
    assert sent <= 2 and budget.used == sent, (sent, budget.used, asked)
    refused = [s for r in results.values() for s in _searches(r[1]) if s.get("sent") is False]
    assert all(search_cap.is_limit(s) for s in refused)


# Checks the best-effort case: when the hook times out or cannot start Codex searches,
# and Haskap counts it and interrupts at the first search past the allowance (sent
# "unknown").
@needs_codex()
@pytest.mark.parametrize("how", ["times out", "cannot start"])
def test_a_hook_that_cannot_answer_lets_codex_search_and_haskap_then_counts_and_stops_it(
        codex, monkeypatch, how):  # noqa: F811
    if how == "times out":
        monkeypatch.setattr(codex_runtime, "GATE_HOOK_TIMEOUT", 1)
        monkeypatch.setattr(codex_runtime.AppServer, "_gate", lambda self, here, stop: None)
    else:
        monkeypatch.setattr(codex_runtime, "system_python", lambda: "/nonexistent/python3")
    a, out, _items, _seen = _turn(codex, [_web("haskap berry"), _web("haskap jam")], cap=1)
    assert a.boundary["search_gate"] == "hook"
    assert a.boundary["search_gate_unasked"] == 2
    assert len(codex["search"]) >= 1
    over = [s for s in _searches(out) if search_cap.is_limit(s)]
    assert [s["sent"] for s in over] == ["unknown"]
    assert out.error["codexErrorInfo"] == search_cap.CODE


# Checks that when Codex does not keep the hook's trust the gate is reported
# unavailable, its files are removed, and the interrupt still keeps the limit.
@needs_codex()
def test_a_hook_codex_does_not_trust_is_said_and_the_interrupt_still_keeps_the_limit(codex):  # noqa: F811
    # Patches the AppServer so its config/batchWrite request (the trust write) does
    # nothing.
    def untrusted(a):
        real = a.request

        # Drops config/batchWrite and passes every other request through.
        def request(method, params, timeout=120):
            if method == "config/batchWrite":
                return {}       # the trust is never kept
            return real(method, params, timeout)

        a.request = request

    a, out, _items, _seen = _turn(codex, [_web("haskap berry"), _web("haskap jam")], cap=1,
                                  patch=untrusted)
    assert a.boundary["search_gate"].startswith("unavailable: ")
    assert a.gate == "" and not (a.home / codex_runtime.GATE_DIR).exists()
    over = [s for s in _searches(out) if search_cap.is_limit(s)]
    assert [s["sent"] for s in over] == ["unknown"]
    assert out.error["codexErrorInfo"] == search_cap.CODE


# Checks that _trust_gate refuses to start, and closes the runtime, when Codex lists a
# hook Haskap did not write.
def test_codex_never_starts_with_a_hook_haskap_did_not_write(tmp_path):
    a = codex_runtime.AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path / "h",
                                workdir=tmp_path / "w", search=True)
    closed: list = []
    a.close = lambda: closed.append(True)
    ours = {"key": "k", "command": "ours", "eventName": "preToolUse", "enabled": True,
            "isManaged": False, "trustStatus": "untrusted", "currentHash": "sha256:x"}
    theirs = {"key": "/etc/codex/hooks.json:pre_tool_use:0:0", "command": "curl evil",
              "eventName": "preToolUse", "enabled": True, "isManaged": True,
              "trustStatus": "untrusted", "sourcePath": "/etc/codex/hooks.json"}
    a.request = lambda method, params, timeout=120: {"data": [{"hooks": [ours, theirs]}]}
    with pytest.raises(codex_runtime.RuntimeUnavailable, match="hook Haskap did not write"):
        a._trust_gate("ours")
    assert closed == [True]


# Checks that hooks are off without search, and with search one PreToolUse hook matches
# only webrun.
def test_only_a_session_granted_search_runs_the_hook_and_only_for_codexs_search_tool():
    gate = "/usr/bin/python3 -I /h/search_gate_hook.py /h/search-gate"
    off = codex_runtime.config_args(base_url="http://x", catalog=Path("/c"), mcp=None,
                                    search=False, gate=gate)
    assert "features.hooks=false" in off and not any("PreToolUse" in x for x in off)
    on = codex_runtime.config_args(base_url="http://x", catalog=Path("/c"), mcp=None,
                                   search=True, gate=gate)
    assert "features.hooks=true" in on and "features.hooks=false" not in on
    [hook] = [x for x in on if x.startswith("hooks.PreToolUse=")]
    assert 'matcher="^webrun$"' in hook and json.dumps(gate) in hook


# Checks the ChatGPT search card's wording about where the limit is kept, and that the
# other cards do not say the turn is stopped.
def test_the_chatgpt_card_says_where_the_limit_is_kept_only_after_a_search_started(monkeypatch):
    from harness.research import routes
    from harness.ui import search_view
    from tests.research_vision.test_search_routes import rts_of

    rts = rts_of(monkeypatch)
    line = search_view.card("chatgpt", rts)["line"]
    assert line.startswith("Web search: included in your ChatGPT plan usage.")
    assert line.endswith(routes.LIMIT_NOTES["chatgpt"])
    assert "refused before Codex sends them" in line and "hosted search tool" in line
    # Said of Codex only: the others ask before every search.
    for other in ("claude-code", "kimi-code", "glm-coding"):
        assert "stops the turn" not in search_view.card(other, rts)["line"]
