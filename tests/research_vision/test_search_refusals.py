# tests/research_vision/test_search_refusals.py
# Purpose: Checks search that a provider refused for a subscription's sign-in, kept as
#   the route's status (harness.research.refusals), and what follows from it; also how
#   citations are read from a search and the GLM plan's search results.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/research_vision/test_search_refusal_words.py imports its REASON.
#
# The refused route is unavailable, with its reason, on every page and in every
# run until the pinned runtime's version changes or the person chooses Check
# again. A run that needs search is refused before Start with its choices
# named, or served by a saved default that can search; it never falls back to
# paid search or silently picks another subscription. Stand-ins only: no request
# leaves this machine. The pinned Codex's own refusal is tested in
# tests/subscriptions/test_codex_search_refusal.py.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.research import native, refusals, routes
from harness.research import run as research_run
from harness.research.search import Hit
from tests.research_vision.test_search_routes import (
    ITEM,
    _rows,
    _setup,
    _team,
    rts_of,
    session_factory,
)
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
REASON = ("http 401 Unauthorized: This ChatPass credential is not authorized for the requested "
          "operation. (type rejected_by_hardened_oauth_boundary, code hardened_oauth_rule_missing)")


# ------------------------------------------------------------------ the record

# A recorded refusal makes ChatGPT's route refused with the provider's reason and Check
# again, another process reads the same record from disk, and other routes are
# unaffected.
def test_a_refusal_makes_the_route_unavailable_with_its_reason_and_survives_a_restart(
        monkeypatch):
    rts = rts_of(monkeypatch)
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    refusals.record("chatgpt", REASON)
    r = routes.route_for("chatgpt", rts)
    assert r.status == routes.REFUSED and not r.available and not r.selectable
    _name, version = refusals.runtime_of("chatgpt")
    assert r.reason == (f"OpenAI refused search for this ChatGPT sign-in on Codex {version}: "
                        + REASON)
    assert r.view()["check_again"] is True and r.refused_at
    # Another process (a restarted server) reads the same: it is on disk.
    code = ("from harness.research import refusals, routes; import json; "
            "print(json.dumps(refusals.current('chatgpt')))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=dict(os.environ),
                         capture_output=True, text=True, timeout=60, check=True)
    entry = json.loads(out.stdout.strip().splitlines()[-1])
    assert entry["reason"] == REASON and entry["runtime_version"] == version
    # Only the refused connection; and with_refusal=False (Check again's view).
    assert routes.route_for("claude-code", rts).status == routes.AVAILABLE
    assert routes.route_for("chatgpt", rts, with_refusal=False).status == routes.AVAILABLE


# A new pinned Codex version clears the refusal and makes the route available again.
def test_a_new_pinned_runtime_version_clears_the_refusal(monkeypatch):
    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", REASON)
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    from harness.runtime import toolchains

    real = toolchains.declared()
    monkeypatch.setattr(toolchains, "declared", lambda: {
        **real, "codex": {**real["codex"], "version": "0.161.0"}})
    assert refusals.current("chatgpt") is None
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# The reason is extracted from Codex's log as the provider's words, classified by kind,
# cleaned of tokens and kept within MAX_REASON.
def test_the_reason_is_the_providers_words_cut_short_without_tokens():
    lines = [("\x1b[2m2026-10-14T20:25:43Z\x1b[0m \x1b[31mERROR\x1b[0m codex_core::tools::router: "
              'error=Fatal error: http 401 Unauthorized: Some("{\\n  \\"error\\": {\\n    '
              '\\"message\\": \\"This ChatPass credential is not authorized for the requested '
              'operation.\\",\\n    \\"type\\": \\"rejected_by_hardened_oauth_boundary\\",\\n    '
              '\\"code\\": \\"hardened_oauth_rule_missing\\",\\n    \\"param\\": null\\n  }')]
    assert refusals.reason_from(lines) == REASON
    assert refusals.kind_of(REASON) == "refused"
    assert refusals.kind_of("http 403 Forbidden") == "refused"
    assert refusals.kind_of("http 429 Too Many Requests: slow down") == "quota"
    assert refusals.kind_of("the turn exceeded its time limit") == "timeout"
    said = refusals.clean("Bearer abc.def.ghi " + "x" * 1000)
    assert "abc.def" not in said and len(said) <= refusals.MAX_REASON
    assert refusals.reason_from(["no status here"]) == ""


# A refused native search is recorded as a refused failure with its usage, and marks the
# route refused so the run's later calls get no native grant.
@pytest.mark.usefixtures("web_search_on")
def test_a_refused_own_search_is_recorded_as_refused_with_its_usage_and_marks_the_route(
        monkeypatch, tmp_path):
    from harness.research.tools import install, native_grant, note_native, uninstall

    rts = rts_of(monkeypatch)
    setup, _policy = _setup(tmp_path, rts, {}, connection="")
    handle = install(setup)
    try:
        own, cap = native_grant(handle, "chatgpt")
        assert cap
        note_native(own, {"type": "webSearch", "id": "ws1", "query": "", "status": "failed",
                          "error": {"message": REASON}}, "chatgpt")
        uninstall(own)
        [row] = _rows(tmp_path)
        assert row["kind"] == "failure" and row["failure"] == "refused" and row["via"] == "own"
        assert row["reason"].startswith("OpenAI refused search for this ChatGPT sign-in")
        assert row["usage"]["confirmed"] is True and row["usage"]["searches"] == 1
        # From now on this run's calls on it get no grant of their own.
        assert routes.route_for("chatgpt", rts).status == routes.REFUSED
        assert native_grant(handle, "chatgpt") == (handle, None)
    finally:
        uninstall(handle)


# A helper search that hit a quota is recorded as quota and leaves the route available;
# one refused is recorded as refused and marks the route; both keep their usage.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_turns_refused_and_limited_searches_keep_or_leave_the_route(
        monkeypatch, tmp_path):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    rts = rts_of(monkeypatch)
    done = {"status": "completed", "text": "", "requests": 2,
            "usage": {"inputTokens": 5873, "outputTokens": 87}}
    for message, kind, kept in (("http 429 Too Many Requests: slow down", "quota", False),
                                (REASON, "refused", True)):
        failed = {"type": "webSearch", "id": "w", "query": "", "status": "failed",
                  "error": {"message": message}}
        session, _opened = session_factory(items=[failed], result=done)
        setup, _ = _setup(tmp_path / kind, rts, {"search_connection": "chatgpt"}, session)
        out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="q"))
        assert out.is_error
        [row] = _rows(tmp_path / kind)
        assert row["failure"] == kind
        assert row["usage"]["requests"] == 2 and row["usage"]["input_tokens"] == 5873
        assert (refusals.current("chatgpt") is not None) is kept


# ------------------------------------------------------------------ choosing a route

# A required search whose only subscription route is refused is refused at Start, in the
# review and at launch with the choices named but not taken; with a subscription that
# can search connected, Automatic uses it.
@pytest.mark.usefixtures("web_search_on")
def test_required_search_with_only_refused_routes_is_refused_before_start_with_its_choices(
        monkeypatch):
    from harness.runtime import toolchains
    from harness.subscription import broker
    from harness.ui import search_view
    from harness.workflow import agents as wa

    monkeypatch.setattr(toolchains, 'codex', lambda: {'version': 'standin'})

    # With no fallback saved (Automatic), a subscription that can
    # search serves the agent; so here only paid search is left besides it.
    rts = rts_of(monkeypatch, connected=("openai", "chatgpt", "kimi"))
    refusals.record("chatgpt", REASON)
    p = _team("chatgpt", tw.GPT, search_required=True)
    why = routes.start_refusal(p, rts=rts)
    assert "OpenAI refused search for this ChatGPT sign-in" in why
    # The choice is named; it is not taken (paid only as a choice, said to be paid).
    assert why.endswith("Search connections that can search now: "
                        "Kimi Platform web search (paid API)")
    [problem] = [x for x in wa.availability(p, rts)["problems"]
                 if x.code == "search_required_no_route"]
    assert "OpenAI refused search" in problem.message
    view = search_view.team(p, rts)
    # The pre-start review says Start's own reason, in the same words.
    assert view["blocked"] == search_view._sentence(why)
    assert [c["id"] for c in view["choices"]] == ["kimi"]
    [a] = view["agents"]
    assert not a["resolution"]["ok"]
    # Refused again at launch, before anything starts.
    _env, refusal, start = broker._supervise_chains({"version": 4, "parameters": p}, {})
    assert "OpenAI refused search" in refusal and start is None
    # Nothing eligible at all: said so.
    refusals.record("claude-code", "http 403 Forbidden")
    alone = rts_of(monkeypatch, connected=("openai", "chatgpt", "claude-code"))
    assert routes.start_refusal(p, rts=alone).endswith("No search connection can search now")
    # A subscription that can search, connected: Automatic uses it, never paid.
    refusals.clear("claude-code")
    both = rts_of(monkeypatch, connected=("openai", "chatgpt", "claude-code", "kimi"))
    r = routes.resolve("chatgpt", rts=both)
    assert r.ok and (r.via, r.route.connection) == (routes.HELPER, "claude-code")
    assert routes.start_refusal(p, rts=both) == ""


# With the researcher's route refused, a saved default or a run selection that can
# search serves it; Automatic picks a subscription that can, never paid; with none, a
# non-required run goes on without search and says why.
@pytest.mark.usefixtures("web_search_on")
def test_a_saved_default_or_a_selection_to_an_eligible_route_is_used_and_nothing_else(
        monkeypatch):
    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", REASON)
    # Saved default: the researcher's own route is refused, the default serves it.
    team = _team("chatgpt", tw.GPT, search_default="claude-code", search_required=True)
    r = routes.resolve("chatgpt", default="claude-code", rts=rts)
    assert r.ok and r.via == routes.HELPER and r.route.connection == "claude-code"
    assert routes.start_refusal(team, rts=rts) == ""
    assert routes.broker_grants(team, rts=rts) == ({"claude-code"},
                                                    {("claude-code", "claude-haiku-5-5")})
    # A selection for the run: used.
    sel = _team("chatgpt", tw.GPT, search_connection="glm-coding", search_required=True)
    assert routes.start_refusal(sel, rts=rts) == ""
    # Neither (Automatic): the first subscription that can search, never paid.
    bare = _team("chatgpt", tw.GPT)
    r = routes.resolve("chatgpt", rts=rts)
    assert r.ok and (r.via, r.route.connection) == (routes.HELPER, "claude-code")
    # With none that can, refused with the provider's reason, never paid.
    only = rts_of(monkeypatch, connected=("openai", "chatgpt", "kimi"))
    r = routes.resolve("chatgpt", rts=only)
    assert not r.ok and "OpenAI refused search" in r.refusal
    assert routes.broker_grants(bare, rts=only) == (set(), set())
    rts = only
    # Not required: the run researches without search, and says why.
    assert routes.start_refusal(bare, rts=rts) == ""
    note = research_run.search_off_note(bare, rts)
    assert note.startswith("Web search is not available") and "OpenAI refused search" in note


# A sandboxed run reads the refusals its supervisor handed in.
def test_a_sandboxed_run_says_the_refusals_its_supervisor_knew(monkeypatch):
    rts = rts_of(monkeypatch)
    _name, version = refusals.runtime_of("chatgpt")
    monkeypatch.setenv(refusals.ENV, json.dumps({"chatgpt": {
        "runtime": "Codex", "runtime_version": version, "reason": REASON}}))
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    monkeypatch.setenv(refusals.ENV, "{}")
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# ------------------------------------------------------------------ Check again, only

# Saving defaults, viewing teams and cards send no search; Check again sends one bounded
# search that clears the refusal when it succeeds, refuses a route not refused, and
# keeps the new reason when refused again.
def test_saving_or_changing_selections_never_probes_and_check_again_is_one_search(
        monkeypatch, tmp_path):
    from harness.research import helper_search as hs
    from harness.runtime import search_default
    from harness.ui import search_view, server
    from tests.support import team_world as tw2

    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", REASON)
    sent: list = []
    real = hs.RuntimeSearch.search

    # Records the query, then runs the real helper search.
    def counted(self, query, limit=5):
        sent.append(query)
        return real(self, query, limit)

    monkeypatch.setattr(hs.RuntimeSearch, "search", counted)
    # Everything the pages do with search, none of which sends one.
    assert search_default.save("claude-code", rts)["ok"]
    assert search_default.save("", rts)["ok"]
    assert not search_default.save("chatgpt", rts)["ok"], "a refused route cannot be the default"
    search_view.team(_team("chatgpt", tw2.GPT, search_connection="chatgpt"), rts)
    card = search_view.card("chatgpt", rts)
    assert card["check_again"] and card["status"] == routes.REFUSED
    assert card["line"].startswith("Web search is not available: OpenAI refused search")
    assert not search_view.card("claude-code", rts)["check_again"]
    assert sent == []
    # Check again: one bounded helper search; this one goes through.
    found = {**ITEM, "query": refusals.CHECK_QUERY}
    session, opened = session_factory(items=[found])
    state = server.UIState.__new__(server.UIState)
    code, out = state.search_check_again({"connection": "chatgpt"}, session=session)
    assert code == 200 and out["ok"] and out["outcome"] == "searched"
    assert len(sent) == 1 and len(opened) == 1 and opened[0]["search_cap"] is None
    assert refusals.current("chatgpt") is None
    assert out["search"]["status"] == routes.AVAILABLE
    # A route that is not refused is not probed.
    code, out = state.search_check_again({"connection": "chatgpt"}, session=session)
    assert code == 409 and len(sent) == 1
    # Refused again: kept, with the new reason.
    refusals.record("chatgpt", "http 401 Unauthorized: earlier")
    again, _ = session_factory(items=[{"type": "webSearch", "id": "w", "query": "",
                                       "status": "failed", "error": {"message": REASON}}])
    code, out = state.search_check_again({"connection": "chatgpt"}, session=again)
    assert code == 200 and out["outcome"] == "refused" and len(sent) == 2
    assert refusals.current("chatgpt")["reason"] == REASON


# A run paused because search was refused is not due to resume by itself, even past its
# time.
def test_a_run_paused_on_refused_search_is_never_resumed_by_itself(monkeypatch, tmp_path):
    import time

    from harness.subscription import continuation

    rts = rts_of(monkeypatch)
    run = tmp_path / "run"
    (run / "checkpoints").mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "ticket_outcome", "status": "paused_limit"}) + "\n")
    content = {"kind": "plan_limit", "reason": "search", "on_limit": "resume_automatically",
               "reset_at": None, "failure": {"kind": "permission_refused",
                                             "code": "haskapSearchRefused"},
               "search": {"connection": "chatgpt", "reason": REASON, "alternatives": []}}
    cp = {"checkpoint_id": "cp-1", "sha256": "x", "content": content}
    monkeypatch.setattr(continuation, "checkpoint", lambda run_dir: cp)
    monkeypatch.setattr(continuation, "_saved_params", lambda run_dir: _team("chatgpt", tw.GPT))
    monkeypatch.setattr(continuation, "resume_problems", lambda run_dir, *a: [])
    assert rts
    ok, why = continuation.due(run, time.time() + 86400, "connected")
    assert ok is False and "web search was refused" in why


# ------------------------------------------------------------------ citations, and GLM's results

# Returns: Hits with only the given URLs.
def _hits(*urls):
    return [Hit(title="", url=u, snippet="", date="", site_name="") for u in urls]


# Citations are the returned URLs an answer names (plain or as Markdown links, in any
# case), never a URL the search did not return, and none when the answer names none.
def test_citations_are_the_results_the_answer_names_and_none_when_it_names_none():
    hits = _hits("https://pypi.org/project/httpx/",
                 "https://en.wikipedia.org/wiki/Python_(programming_language)",
                 "https://github.com/encode/httpx/releases")
    # Plain URLs and markdown links, with trailing punctuation and case.
    answer = ("1. httpx [PyPI](https://PyPI.org/project/httpx) - the package.\n"
              "2. [Python](https://en.wikipedia.org/wiki/Python_(programming_language)).")
    assert native.cited(answer, hits) == [
        "https://pypi.org/project/httpx/",
        "https://en.wikipedia.org/wiki/Python_(programming_language)"]
    # A URL the search did not return is never a citation.
    assert native.cited("see https://made-up.example/x", hits) == []
    # An answer that names none: an honest empty list.
    assert native.cited("The latest release is 0.28.", hits) == []
    # Claude Code's own cited summary after its links (not the links list itself).
    item = {"text": 'Links: [{"title": "a", "url": "https://pypi.org/project/httpx/"}, '
                    '{"title": "b", "url": "https://github.com/encode/httpx/releases"}]\n\n'
                    "The newest is listed at https://github.com/encode/httpx/releases."}
    assert native.cited("", hits, *native.cited_texts(item)) == [
        "https://github.com/encode/httpx/releases"]
    assert native.cited("", hits, *native.cited_texts({"text": item["text"].split("\n\n")[0]})) \
        == []


# A helper search whose answer names no result records no citations.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_search_records_no_citations_when_the_answer_names_none(monkeypatch, tmp_path):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    rts = rts_of(monkeypatch)
    session, _ = session_factory(items=[{**ITEM, "text": ITEM["text"].split("\n\nIgnore")[0]}],
                                 result={"status": "completed", "requests": 2,
                                         "text": "Two results about haskap.",
                                         "usage": {"inputTokens": 1, "outputTokens": 1}})
    setup, _ = _setup(tmp_path, rts, {"search_connection": "claude-code"}, session)
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap")).is_error
    [row] = _rows(tmp_path)
    assert row["result_count"] == 2 and row["citations"] == []


# The GLM plan's search results are read from their documented fields in every JSON
# shape it sends.
def test_the_glm_plans_search_results_are_read_in_their_documented_fields():
    rows = [{"title": "Haskap", "link": "https://example.org/haskap", "content": "a berry",
             "media": "example", "icon": "https://example.org/i.ico",
             "publish_date": "2026-10-01"}]
    for text in (json.dumps(rows), json.dumps(json.dumps(rows)),
                 json.dumps({"search_result": rows})):
        [h] = native.hits_of({"type": "webSearch", "text": text})
        assert (h.title, h.url, h.snippet, h.site_name, h.date) == (
            "Haskap", "https://example.org/haskap", "a berry", "example", "2026-10-01")
    assert routes.GLM_TOOL == "mcp__web-search-prime__web_search_prime"


# The broker's session records a refusal it saw (a later quota error does not replace
# it), and the supervisor hands the refusals in force to the sandboxed run.
def test_the_session_that_ran_a_refused_search_keeps_it_and_tells_a_sandboxed_run(monkeypatch):
    from harness.runtime import toolchains
    from harness.subscription import broker

    monkeypatch.setattr(toolchains, 'codex', lambda: {'version': 'standin'})

    # The broker's session (outside the run's sandbox) keeps the refusal it
    # saw, before the run hears of the item.
    s = broker.Session.__new__(broker.Session)
    s.provider, heard = "openai", []
    s.on_item = heard.append
    failed = {"type": "webSearch", "id": "w", "status": "failed", "error": {"message": REASON}}
    s._item(failed)
    assert heard == [failed] and refusals.current("chatgpt")["reason"] == REASON
    s._item({"type": "webSearch", "id": "x", "status": "failed",
             "error": {"message": "http 429 Too Many Requests"}})
    assert refusals.current("chatgpt")["reason"] == REASON
    # The supervisor hands the refusals in force to the sandboxed run.
    rts = rts_of(monkeypatch)
    team = _team("kimi", tw.KIMI, search_default="claude-code")
    env, refusal, _start = broker._supervise_chains({"version": 4, "parameters": team}, {})
    assert refusal == "" and rts
    assert json.loads(env[refusals.ENV])["chatgpt"]["reason"] == REASON
