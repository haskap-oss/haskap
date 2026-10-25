# tests/subscriptions/test_search_strict.py
# Purpose: Checks strict search limits on the runtimes whose search gate can fail open,
#   on the pinned Codex 0.160 and Kimi Code CLI 2.1.1 against local stand-ins.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_runtime_launcher.py imports _kimi_script and _kimi_session.
# Codex and the Kimi Code CLI run Haskap's PreToolUse hook before a search and send
# nothing it blocks, but let the call run when the hook cannot start, is killed or times
# out. Under strict limits a session is granted search only once the hook answered a
# check (search_gate_check); a search that still runs without asking stops the turn, and
# the session's search is turned off for its later turns; a Codex model whose search is
# OpenAI's hosted tool (GPT-5.5) gets none. Without strict limits each runtime's gate
# works as above and can fail open. The Task Planner's conversation keeps Settings'
# strict limits as a run does: its session is opened from the planner's own research
# (planner_search.research_for, plan_role._search_args). Nothing leaves 127.0.0.1.

from __future__ import annotations

import os
import threading

import pytest

from harness.subscription import codex_runtime, search_cap
from tests.subscriptions.test_search_runtime_results import _serve_kimi_search
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import call, text

pytestmark = pytest.mark.toolchain

# A hook that answers the start check (its made-up session) as Haskap's does,
# and is killed by the system at a real search: Codex lets that call run.
DYING_HOOK = '''
import json, os, signal, sys
data = sys.stdin.read()
if not json.loads(data or "{}").get("session_id", "").startswith("haskap-check-"):
    os.kill(os.getpid(), signal.SIGKILL)
import io
sys.stdin = io.StringIO(data)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
exec(compile(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "real_gate_hook.py")).read(), "real_gate_hook.py", "exec"),
     {"__name__": "__main__"})
'''


# Returns a Codex standalone search call for one query.
def _web(q: str) -> dict:
    return call("run", {"search_query": [{"q": q}]}, namespace="web")


# Returns the tool names offered in a Codex request's additional_tools.
def _offered(body) -> list[str]:
    return [t.get("name") for it in body.get("input", []) if it.get("type") == "additional_tools"
            for t in it["tools"]]


# Returns the hosted search tool types in a Codex request's top-level tools.
def _hosted(body) -> list[str]:
    return [t.get("type") for t in body.get("tools") or [] if "search" in str(t.get("type"))]


# Returns an AppServer on the stand-in with search granted, the given cap and
# strictness, optionally patched before start.
def _server(codex, name, *, strict, cap=2, patch=None):  # noqa: F811
    a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                home=codex["tmp"] / name, workdir=codex["tmp"] / f"{name}-work",
                                search=True, search_cap=cap, search_strict=strict)
    if patch is not None:
        patch(a)
    return a


# Sets the stand-in Responses replies in order, then "done".
# Returns: The list of request bodies seen, filled as requests arrive.
def _script(codex, replies):  # noqa: F811
    seen: list = []
    lock = threading.Lock()

    # Stand-in Responses reply: the next queued reply, then "done".
    def script(body, n):
        with lock:
            seen.append(body)
            k = len(seen) - 1
        return replies[k] if k < len(replies) else text("done")

    codex["script"] = script
    return seen


# Returns the turn's webSearch items.
def _searches(out) -> list[dict]:
    return [i for i in out.items if i.get("type") == "webSearch"]


# Checks that under strict limits a hook that cannot start withdraws search before the
# first turn: nothing is offered or sent.
@needs_codex()
def test_under_strict_limits_a_codex_hook_that_cannot_start_means_no_search_is_offered(
        codex, monkeypatch):  # noqa: F811
    monkeypatch.setattr(codex_runtime, "system_python", lambda: "/nonexistent/python3")
    seen = _script(codex, [_web("haskap berry")])
    a = _server(codex, "s", strict=True)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
    finally:
        a.close()
    assert "search hook did not start or did not ask" in a.withdrawn
    assert a.boundary["web_search"] == "disabled"
    assert a.boundary["search_withdrawn"] == a.withdrawn
    assert "web" not in _offered(seen[0]) and not _hosted(seen[0])
    assert codex["search"] == [], "nothing was sent"
    assert not [s for s in _searches(out) if s.get("status") == "completed"]


# Checks that without strict limits the same hook fails open: the search is sent and
# counted as unasked.
@needs_codex()
def test_without_strict_limits_the_same_hook_still_fails_open_as_before(codex, monkeypatch):  # noqa: F811
    monkeypatch.setattr(codex_runtime, "system_python", lambda: "/nonexistent/python3")
    _script(codex, [_web("haskap berry")])
    a = _server(codex, "s", strict=False)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None, timeout=120)
    finally:
        a.close()
    assert a.withdrawn == "" and a.boundary["web_search"] == "cached"
    assert len(codex["search"]) == 1 and a.boundary["search_gate_unasked"] == 1


# Checks that a hook that dies or times out at a real search stops the turn with the
# gate message, takes nothing from the allowance, and that Codex is restarted without
# search for the next turn.
@needs_codex()
@pytest.mark.parametrize("how", ["dies", "times out"])
def test_under_strict_limits_a_codex_hook_failing_mid_session_stops_the_turn_and_withdraws_search(
        codex, monkeypatch, how):  # noqa: F811
    if how == "dies":
        real = codex_runtime.GATE_HOOK
        hook_dir = codex["tmp"] / "hook"
        hook_dir.mkdir()
        (hook_dir / "real_gate_hook.py").write_text(real.read_text())
        dying = hook_dir / "search_gate_hook.py"
        dying.write_text(DYING_HOOK)
        monkeypatch.setattr(codex_runtime, "GATE_HOOK", dying)

        # Copies the real hook into the runtime's home beside the dying one.
        def patch(a):
            # The real hook beside the dying one, in the runtime's home.
            a.home.mkdir(parents=True, exist_ok=True)
            (a.home / "real_gate_hook.py").write_text(real.read_text())
    else:
        monkeypatch.setattr(codex_runtime, "GATE_HOOK_TIMEOUT", 1)
        monkeypatch.setattr(codex_runtime.AppServer, "_gate", lambda self, here, stop: None)
        patch = None
    seen = _script(codex, [_web("haskap berry"), text("first done"), _web("haskap jam")])
    a = _server(codex, "s", strict=True, cap=2, patch=patch)
    a.start()
    try:
        assert a.boundary["search_gate"] == "hook" and not a.withdrawn
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
        # Stopped at the search that did not ask: its results unused.
        assert out.error["codexErrorInfo"] == search_cap.CODE
        assert out.error["message"] == search_cap.GATE_MESSAGE
        [stopped] = [s for s in _searches(out) if search_cap.is_limit(s)]
        assert stopped["sent"] == "unknown"
        assert "without asking Haskap's search hook" in stopped["error"]["message"]
        assert a.boundary["search_gate"].startswith("failed: ")
        assert a.allowance.started == 0, "a search that did not ask is not taken as allowed"
        sent_first = len(codex["search"])
        before = len(seen)
        out2 = a.run_turn(tid, [{"type": "text", "text": "go on"}], output_schema=None,
                          timeout=120)
    finally:
        a.close()
    # The residual: that one search may have been sent (Haskap's interrupt
    # races Codex's request: either may come first).
    assert sent_first <= 1
    # The next turn: Codex was started again without search, the thread resumed.
    assert a.withdrawn.startswith("a search ran without asking")
    assert a.boundary["search_withdrawn"] == a.withdrawn
    assert a.boundary["web_search"] == "disabled"
    assert all("web" not in _offered(b) and not _hosted(b) for b in seen[before:])
    assert len(codex["search"]) == sent_first, "no search after the withdrawal"
    assert out2.status in ("completed", "failed")


# Checks that a hook that cannot write its question blocks the search (exit 2) rather
# than letting it through.
@needs_codex()
def test_a_codex_hook_that_fails_on_its_own_error_blocks_the_search(codex):  # noqa: F811
    _script(codex, [_web("haskap berry")])

    # Makes each thread's gate folder read-only so the hook cannot write its question.
    def patch(a):
        real = a._gate_dir

        # Returns the real gate folder after making it read-only.
        def gate_dir(thread_id):
            here = real(thread_id)
            if here is not None:
                os.chmod(here, 0o500)
            return here

        a._gate_dir = gate_dir

    a = _server(codex, "s", strict=False, patch=patch)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
    finally:
        os.chmod(a.home / codex_runtime.GATE_DIR / tid, 0o700)
        a.close()
    assert codex["search"] == [], "the hook's own error blocked the search"
    assert "search_gate_unasked" not in a.boundary
    assert out.status == "completed"


# Returns a stand-in Responses item for a completed hosted web_search_call.
def _hosted_search(q: str) -> dict:
    return {"item": {"type": "web_search_call", "id": f"ws_{abs(hash(q)) % 10**8}",
                     "status": "completed", "action": {"type": "search", "query": q}}}


# Checks that under strict limits GPT-5.5's hosted search is withdrawn, and that a
# hosted search item sent anyway fails the turn with haskapToolBoundary.
@needs_codex()
def test_gpt_5_5_hosted_search_is_not_offered_under_strict_limits(codex):  # noqa: F811
    seen = _script(codex, [_hosted_search("haskap berry")])
    a = _server(codex, "s", strict=True)
    a.start()
    try:
        assert a.boundary["search_gate"] == "hook"
        tid = a.start_thread(model="gpt-5.5", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
    finally:
        a.close()
    assert "hosted search tool" in a.withdrawn and "gpt-5.5" in a.withdrawn
    assert a.boundary["web_search"] == "disabled"
    assert not _hosted(seen[0]) and "web" not in _offered(seen[0])
    # A hosted search item the stand-in sends anyway is one this session was
    # not granted: the turn fails, nothing of it taken.
    assert out.status == "failed" and out.error["codexErrorInfo"] == "haskapToolBoundary"


# Checks that without strict limits hosted search is offered and the allowance is kept
# by interrupt at the first search past it (sent "unknown").
@needs_codex()
def test_gpt_5_5_hosted_search_without_strict_limits_is_offered_and_kept_only_after_it_starts(
        codex):  # noqa: F811
    seen = _script(codex, [{"items": [_hosted_search("haskap berry")["item"],
                                      _hosted_search("haskap jam")["item"]]}])
    a = _server(codex, "s", strict=False, cap=1)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.5", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=120)
    finally:
        a.close()
    assert "web_search" in _hosted(seen[0]) and a.withdrawn == ""
    # Best effort: counted as it started, the turn interrupted at the first
    # one past the allowance, which may already have been sent.
    over = [s for s in _searches(out) if search_cap.is_limit(s)]
    assert [s["sent"] for s in over] == ["unknown"]
    assert out.error["codexErrorInfo"] == search_cap.CODE
    assert a.boundary["search_allowance"]["enforced_by"] == "interrupt"


# ------------------------------------------------------------------ Kimi Code CLI

# Returns a Kimi Code broker session with search granted, the given cap and strictness.
def _kimi_session(*, strict: bool, cap: int = 2):
    from harness.subscription import broker

    return broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                          instructions="R", tools_socket=None, search=True, search_cap=cap,
                          search_strict=strict)


# Sets the stand-in Kimi reply to search up to n times while WebSearch is offered, then
# answer.
# Returns: The tool names offered per request, filled as requests arrive.
def _kimi_script(kimi, n: int = 2):
    asked: list = []

    # Stand-in Kimi reply for _kimi_script.
    def script(body, i):
        names = [t["function"]["name"] for t in body.get("tools") or []]
        asked.append(names)
        k = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
        if "WebSearch" in names and k < n:
            return reply_call("WebSearch", {"query": f"haskap {k}"})
        return reply_text('{"answer": "done"}')

    kimi.world.script = script
    return asked


# Checks that under strict limits a Kimi hook that cannot start withdraws search: no
# WebSearch offered and nothing reaches Kimi.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_under_strict_limits_a_kimi_hook_that_cannot_start_means_no_search(kimi, monkeypatch):
    from harness.subscription import kimi_server as ks

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    monkeypatch.setattr(ks, "_system_python", lambda: "/nonexistent/python3")
    asked = _kimi_script(kimi)
    s = _kimi_session(strict=True)
    try:
        opened = s.open()
        out = s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    assert "search hook did not start or did not ask" in opened["search_withdrawn"]
    assert out["runtime"]["search_withdrawn"] == opened["search_withdrawn"]
    assert out["runtime"]["search_tool"] == "" and not any("WebSearch" in n for n in asked)
    assert searched == [], "nothing reached Kimi"


# Checks that a Kimi hook timing out at a real search stops the turn after that one
# search, and the restarted CLI offers no search on the next turn.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_under_strict_limits_a_kimi_hook_timing_out_stops_the_turn_and_withdraws_search(
        kimi, monkeypatch):
    from harness.subscription import kimi_runtime as kr
    from harness.subscription import kimi_server as ks

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    monkeypatch.setattr(ks, "GATE_HOOK_TIMEOUT", 1)
    monkeypatch.setattr(kr.AcpRuntime, "_gate", lambda self, here, stop: None)
    asked = _kimi_script(kimi, n=3)
    s = _kimi_session(strict=True, cap=3)
    items: list = []
    s.on_item = items.append
    try:
        opened = s.open()
        assert not opened.get("search_withdrawn")
        out = s.turn(text="find it", images=[], output_schema=None)
        assert out["failure"]["code"] == search_cap.CODE, out
        assert out["failure"]["detail"] == search_cap.GATE_MESSAGE
        sent_first = len(searched)
        before = len(asked)
        out2 = s.turn(text="go on", images=[], output_schema=None)
    finally:
        s.close()
    assert sent_first == 1, "the one search the CLI ran on its failed hook"
    stopped = [i for i in items if i.get("type") == "webSearch" and search_cap.is_limit(i)]
    assert stopped and stopped[0]["sent"] == "unknown"
    assert out2["runtime"]["search_withdrawn"].startswith("a search ran without asking")
    assert all("WebSearch" not in names for names in asked[before:])
    assert len(searched) == 1, "no search after the withdrawal"


# Checks that under strict limits Kimi still searches through a working hook, within its
# cap.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_under_strict_limits_kimi_still_searches_when_its_hook_answers(kimi):
    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    _kimi_script(kimi, n=2)
    s = _kimi_session(strict=True, cap=1)
    items: list = []
    s.on_item = items.append
    try:
        opened = s.open()
        out = s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    assert not opened.get("search_withdrawn") and out["status"] == "completed", out
    assert len(searched) == 1
    states = sorted(str(i.get("sent")) for i in items if i.get("type") == "webSearch")
    assert states == ["False", "None"]


# Checks that when Codex does not keep the hook's trust, strict limits withdraw search
# and nothing is offered or sent.
@needs_codex()
def test_under_strict_limits_a_hook_codex_does_not_trust_means_codex_runs_without_search(
        codex):  # noqa: F811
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

    seen = _script(codex, [_web("haskap berry")])
    a = _server(codex, "s", strict=True, patch=untrusted)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None, timeout=120)
    finally:
        a.close()
    assert a.withdrawn.startswith("unavailable: ")
    assert a.boundary["web_search"] == "disabled" and a.boundary["search_withdrawn"] == a.withdrawn
    assert "web" not in _offered(seen[0]) and codex["search"] == []


# ------------------------------------------------------------------ the Task Planner

# Returns the session arguments a Task Planner turn on connection and model is opened
# with for its search (plan_role._search_args on the grant of its own research,
# planner_search.research_for), under scratch settings: Strict search limits as saved
# (on by default) or turned off when strict is False.
def _planner_search_args(tmp, monkeypatch, connection: str, model: str, *,
                         strict: bool = True) -> dict:
    from types import SimpleNamespace

    from harness.research import planner_search as ps
    from harness.research import run as research_run
    from harness.research import tools as research_tools
    from harness.runtime import search_settings as ss
    from harness.subscription import plan_role
    from tests.support import team_world as tw

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp / "planner-cfg"))
    monkeypatch.delenv(ss.ENV, raising=False)
    monkeypatch.delenv(ps.SEARCHED_ENV, raising=False)
    if not strict:
        ss.save({"strict": False})
    talk = SimpleNamespace(objective="Which is the latest version of httpx? Pin it.",
                           turns=[], run_ids=[])
    r = ps.research_for(talk, runs_root=tmp / "planner-runs", run_id="spec-turn")
    assert r is not None, "a latest-version request searches under Auto"
    r.policy.rts = tw.routes(monkeypatch, connected=("chatgpt", "kimi-code"))
    handle, _ctx = r.install(web=research_run.WEB_TOOLS, label="spec", stage="spec",
                             role="spec", ledger=None)
    try:
        own, cap = research_tools.native_grant(handle, connection, model)
        assert cap, "the planner's own runtime is granted search"
        return plan_role._search_args(own, connection)
    finally:
        research_tools.uninstall(handle)


# Checks that a Task Planner turn on Codex keeps Settings' strict limits: its session is
# opened strict, so a hook that cannot start means no search is offered or sent; with
# strict limits turned off in Settings its session is opened without them.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_task_planner_codex_session_runs_the_hook_start_check_under_strict_limits(
        codex, monkeypatch):  # noqa: F811
    args = _planner_search_args(codex["tmp"], monkeypatch, "chatgpt", "gpt-5.6-terra")
    assert args.get("search_strict") is True
    monkeypatch.setattr(codex_runtime, "system_python", lambda: "/nonexistent/python3")
    seen = _script(codex, [_web("httpx latest release")])
    a = _server(codex, "planner", strict=args.get("search_strict", False))
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None, timeout=120)
    finally:
        a.close()
    assert "search hook did not start or did not ask" in a.withdrawn
    assert "web" not in _offered(seen[0]) and codex["search"] == []
    loose = _planner_search_args(codex["tmp"], monkeypatch, "chatgpt", "gpt-5.6-terra",
                                 strict=False)
    assert "search_strict" not in loose


# Checks that a Task Planner turn on the Kimi Code CLI keeps Settings' strict limits: a
# hook that cannot start means no WebSearch is offered and nothing reaches Kimi.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_a_task_planner_kimi_session_runs_the_hook_start_check_under_strict_limits(
        kimi, monkeypatch, tmp_path):
    from harness.subscription import kimi_server as ks

    args = _planner_search_args(tmp_path, monkeypatch, "kimi-code", "kimi-code/kimi-for-coding")
    assert args.get("search_strict") is True
    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    monkeypatch.setattr(ks, "_system_python", lambda: "/nonexistent/python3")
    asked = _kimi_script(kimi)
    s = _kimi_session(strict=args.get("search_strict", False))
    try:
        opened = s.open()
        s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    assert "search hook did not start or did not ask" in opened["search_withdrawn"]
    assert not any("WebSearch" in n for n in asked) and searched == []
