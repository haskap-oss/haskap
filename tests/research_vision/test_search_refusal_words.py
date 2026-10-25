# tests/research_vision/test_search_refusal_words.py
# Purpose: Checks that a refused search's reason keeps only the provider's own words and
#   that every place says the refusal sentence around them once.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The provider's words are kept on every path that writes a refusal (a helper's
# search, the role's own runtime, the broker's session for a sandboxed run,
# Check again). Every place that says it (the Model providers card, the team
# review, Activity, a sandboxed run told by its supervisor) puts the sentence
# "OpenAI refused search for this ChatGPT sign-in on Codex ...: " around them
# once, including for an older record kept with the sentence already in it.
# Stand-ins only.

from __future__ import annotations

import json

from harness.research import helper_search as hs
from harness.research import refusals, routes
from tests.research_vision.test_search_refusals import REASON
from tests.research_vision.test_search_routes import (
    _rows,
    _setup,
    _team,
    rts_of,
    session_factory,
)
from tests.support import team_world as tw

SAID = "refused search for this"


# Returns: The refusal sentence around REASON for connection, as refusals.words says it.
def _said(connection: str = "chatgpt") -> str:
    return refusals.words(connection, {"runtime": "Codex", "runtime_version": "0.160.0",
                                       "reason": REASON})


# Returns: True when text holds the refusal sentence once and the provider's words.
def _once(text: str) -> bool:
    return text.count(SAID) == 1 and REASON in text


# Whether given the provider's words or the sentence around them (once or twice), the
# record keeps only the provider's words and the route says the sentence once.
def test_a_refusal_keeps_only_the_providers_words_whatever_it_is_given(monkeypatch):
    rts = rts_of(monkeypatch)
    # As the sentence, and the sentence around the sentence (a reason passed
    # on after it was shown): the provider's words are what is kept.
    for given in (REASON, _said(), f"{_said()}", "OpenAI refused search for this ChatGPT "
                  "sign-in on Codex 0.160.0: " + _said()):
        refusals.record("chatgpt", given)
        assert refusals.current("chatgpt")["reason"] == REASON, given
        assert _once(routes.route_for("chatgpt", rts).reason)
    # Words of the provider's own that merely look like it are left alone
    # when nothing follows them.
    assert refusals.own_words("OpenAI refused search for this ChatGPT sign-in: ") != ""


# An older record that kept the sentence inside its reason is said once on the card, in
# the team review and for a sandboxed run.
def test_an_older_record_kept_with_the_sentence_is_said_once_on_every_page(monkeypatch):
    from harness.research import routes as r
    from harness.ui import search_view

    rts = rts_of(monkeypatch)
    _n, version = refusals.runtime_of("chatgpt")
    doubled = ("OpenAI refused search for this ChatGPT sign-in on Codex 0.160.0: " + REASON)
    path = refusals._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "refusals": {"chatgpt": {
        "runtime": "Codex", "runtime_version": version, "reason": doubled, "kind": "refused",
        "source": "check", "at": "2026-10-14T20:25:43+00:00"}}}))
    assert r.route_for("chatgpt", rts).status == r.REFUSED
    # The Model providers card.
    card = search_view.card("chatgpt", rts)
    assert _once(card["line"]), card["line"]
    # The team review (the agent's own route, refused).
    team = search_view.team(_team("chatgpt", tw.GPT), rts)
    assert any(SAID in v for v in _strings(team))
    assert all(_once(v) for v in _strings(team) if SAID in v), [v for v in _strings(team)
                                                                 if SAID in v]
    # A sandboxed run told by its supervisor.
    monkeypatch.setenv(refusals.ENV, json.dumps({"chatgpt": refusals._read()["chatgpt"]}))
    path.unlink()
    assert _once(refusals.words("chatgpt", refusals.current("chatgpt")))


# Yields every string nested anywhere in x.
def _strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _strings(v)


# A refused native search passed on with the sentence already in it is recorded and
# shown in Activity with the sentence once, and the route keeps the provider's words.
def test_a_refused_own_search_reaches_activity_with_the_sentence_once(monkeypatch, tmp_path):
    from harness.research.tools import install, native_grant, note_native, uninstall
    from harness.ui import search_activity

    rts = rts_of(monkeypatch)
    setup, _policy = _setup(tmp_path, rts, {}, connection="")
    handle = install(setup)
    try:
        own, _cap = native_grant(handle, "chatgpt")
        note_native(own, {"type": "webSearch", "id": "ws1", "query": "haskap", "status": "failed",
                          "error": {"message": _said()}}, "chatgpt")
        uninstall(own)
    finally:
        uninstall(handle)
    [row] = _rows(tmp_path)
    assert row["failure"] == "refused" and _once(row["reason"]), row["reason"]
    assert refusals.current("chatgpt")["reason"] == REASON
    [line] = search_activity.lines(tmp_path)
    assert line["refused"] and _once(line["text"]), line["text"]


# The broker's session keeps the provider's words when it sees a refusal with the
# sentence around them.
def test_the_broker_keeps_the_providers_words_for_a_sandboxed_run(monkeypatch):
    from harness.subscription import broker

    s = broker.Session.__new__(broker.Session)
    s.provider, s.on_item = "openai", None
    s._item({"type": "webSearch", "id": "w", "status": "failed",
             "error": {"message": _said()}})
    assert refusals.current("chatgpt")["reason"] == REASON


# Check again refused again keeps the provider's words as a "check" record, and says the
# sentence once.
def test_check_again_keeps_the_providers_words_not_the_sentence_shown_about_them(
        monkeypatch):
    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", "http 401 Unauthorized: earlier")
    refused = {"type": "webSearch", "id": "w", "query": "", "status": "failed",
               "error": {"message": REASON}}
    session, opened = session_factory(items=[refused])
    out = refusals.check_again("chatgpt", session=session, rts=rts)
    assert out["outcome"] == "refused" and len(opened) == 1 and opened[0]["search_cap"] == 1
    kept = refusals.current("chatgpt")
    assert kept["reason"] == REASON and kept["source"] == "check"
    # The sentence is said about them, once.
    assert _once(out["reason"]) and _once(routes.route_for("chatgpt", rts).reason)


# When the helper's own refusal record does not hold, Check again keeps the provider's
# words it was given.
def test_check_again_keeps_the_new_words_even_when_the_helper_could_not_record_them(
        monkeypatch):
    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", "http 401 Unauthorized: earlier")

    # Clears the refusal record and raises SearchRefused with the sentence and the
    # provider's words apart.
    def refused_again(self, query, limit=5):
        refusals.clear("chatgpt")       # the helper's record did not hold
        exc = hs.SearchRefused(_said())
        exc.provider_reason = REASON
        raise exc

    monkeypatch.setattr(hs.RuntimeSearch, "search", refused_again)
    out = refusals.check_again("chatgpt", session=session_factory()[0], rts=rts)
    assert out["outcome"] == "refused"
    kept = refusals.current("chatgpt")
    assert kept is not None and kept["reason"] == REASON and kept["source"] == "check"


# A helper's SearchRefused carries the provider's words apart from its reason, which
# says the sentence once.
def test_a_helpers_refused_search_carries_the_providers_words_apart_from_the_sentence(
        monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    refused = {"type": "webSearch", "id": "w", "query": "", "status": "failed",
               "error": {"message": REASON}}
    session, _opened = session_factory(items=[refused])
    route = routes.route_for("chatgpt", rts, with_refusal=False)
    search = hs.RuntimeSearch(route, model="openai/gpt-6-luna", counter=hs.SearchCounter(limit=1),
                              session=session)
    try:
        search.search("haskap", 1)
    except hs.SearchRefused as exc:
        assert exc.provider_reason == REASON and _once(exc.reason)
    else:
        raise AssertionError("the refusal was not raised")
