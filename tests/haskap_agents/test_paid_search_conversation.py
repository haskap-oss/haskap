# tests/haskap_agents/test_paid_search_conversation.py
# Purpose: Checks the Researcher's own search on an API key (harness.haskap_agents.paid_search)
#   when no plan can search and Paid web search is on: sent once, within the conversation's
#   spending limit (what it spent before counts, a failed one's estimate too), recorded with its key
#   and cost and said on its Sources card; never with a plan connected or the setting off; the
#   line under it in the @ list and as it joins; and a plan's start line that says what a step's
#   search would bill.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.entries import registry, search_service
from harness.haskap_agents import groupchat, paid_search, planner, researcher
from harness.providers.search import refusals
from harness.runtime import key_spend_cap, provider_keys, search_settings
from harness.ui import agents_page, host_runs
from tests.entries.test_paid_search import _rts
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.support import search_vendors as sv


@pytest.fixture
def glm(monkeypatch):
    import shutil

    from harness.providers import accounts
    from harness.runtime import credentials

    shutil.rmtree(key_spend_cap._day_dir(), ignore_errors=True)
    v = sv.Vendors()
    v.point(monkeypatch)
    provider_keys.save("glm", sv.KEYS["glm"])
    monkeypatch.setitem(credentials._SECRETS, sv.ENV["glm"], sv.KEYS["glm"])
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: _rts("glm", "local"))
    refusals.clear("glm")
    search_settings.save_paid(on=True, confirm=True)
    yield v
    v.close()
    search_settings._path().unlink(missing_ok=True)
    shutil.rmtree(key_spend_cap._day_dir(), ignore_errors=True)


def _conv(tmp_path, limit=2.0):
    place = tmp_path / "c1.gateway"
    return SimpleNamespace(id="c1", root=tmp_path, place=lambda: place,
                           spend_allowance=lambda: limit)


def test_one_search_on_the_key_is_recorded_and_counts_toward_the_conversation(tmp_path, glm):
    conv = _conv(tmp_path)
    glm.script = [sv.found("glm")]
    hits = researcher.web_search(conv, "haskap hardiness", "local/m")
    assert [h["url"] for h in hits] == [sv.A, sv.B] and len(glm.seen) == 1
    (row,) = researcher.searches(conv)
    assert row["billing"] == "key" and row["key"] == "GLM API" and row["cost_usd"] == 0.01
    assert paid_search.spent(conv.place()) == pytest.approx(0.01)
    assert key_spend_cap.spent() == pytest.approx(0.01)
    for f in tmp_path.rglob("*"):
        if f.is_file():
            assert sv.KEYS["glm"] not in f.read_text(encoding="utf-8")
    assert "haskap hardiness" not in (conv.place() / "proxy.jsonl").read_text(encoding="utf-8")


def test_it_stops_at_the_conversations_limit_with_nothing_sent(tmp_path, glm):
    conv = _conv(tmp_path, limit=0.025)
    glm.script = [sv.found("glm")]
    researcher.web_search(conv, "one", "local/m")
    researcher.web_search(conv, "two", "local/m")
    with pytest.raises(researcher.ResearchError, match="spending limit"):
        researcher.web_search(conv, "three", "local/m")
    assert len(glm.seen) == 2 and paid_search.spent(conv.place()) == pytest.approx(0.02)
    # What its model sessions spent counts too.
    (conv.place() / "ledger.json").write_text(json.dumps({"usd": 0.02, "limit": 0.1}), encoding="utf-8")
    conv.spend_allowance = lambda: 0.04
    with pytest.raises(researcher.ResearchError, match="used up"):
        researcher.web_search(conv, "four", "local/m")
    assert len(glm.seen) == 2


def test_a_failed_one_is_kept_at_its_estimate_and_never_sent_again(tmp_path, glm):
    conv = _conv(tmp_path)
    glm.script = ["cut"]
    with pytest.raises(researcher.ResearchError):
        researcher.web_search(conv, "one", "local/m")
    assert len(glm.seen) == 1 and paid_search.spent(conv.place()) == pytest.approx(0.01)
    assert researcher.searches(conv)[-1]["cost_usd"] == 0.01
    # A spending record that cannot be read spends nothing more.
    (conv.place() / paid_search.SPEND).write_text("not json", encoding="utf-8")
    glm.script = [sv.found("glm")]
    with pytest.raises(researcher.ResearchError, match="used up"):
        researcher.web_search(conv, "two", "local/m")
    assert len(glm.seen) == 1


def test_off_or_with_a_plan_the_key_is_never_used(tmp_path, glm, monkeypatch):
    from harness.providers import accounts
    from harness.providers.search.helper_search import RuntimeSearch

    search_settings.save_paid(on=False)
    with pytest.raises(researcher.ResearchError, match="turn on Paid web search"):
        researcher.web_search(_conv(tmp_path), "one", "local/m")
    search_settings.save_paid(on=True, confirm=True)
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: _rts("glm", "claude-code", "local"))
    assert isinstance(researcher._backend("local/m"), RuntimeSearch)
    assert glm.seen == []


def test_the_line_in_the_at_list_and_as_it_joins(tmp_path, glm, monkeypatch):
    rows = {a["id"]: a for a in agents_page.joiners(saved=True)["agents"]}
    assert rows["researcher"]["search"] == {
        "text": "Web search bills your GLM API key: $10 per 1,000 searches", "setup": "paid",
        "bills": True}
    assert all("search" not in a for i, a in rows.items() if i != "researcher")
    op, _made = opener([[("text", "Hello!")]])
    cid = planner.start("Grow haskap", CLAUDE, root=tmp_path, opener=op)["id"]
    view = groupchat.invite(cid, "researcher", root=tmp_path)
    said = [m["text"] for m in view["messages"] if m["who"] == "system"]
    assert said[-1] == "Web search bills your GLM API key: $10 per 1,000 searches"
    view = groupchat.invite(cid, "critic", root=tmp_path)
    assert sum("Web search bills" in m["text"] for m in view["messages"]) == 1
    # With a plan that can search, nothing is said.
    monkeypatch.setattr(search_service, "plans",
                        lambda rts=None: [{"name": "Claude", "available": True}])
    assert paid_search.search_line(groupchat.GUESTS["researcher"]) is None


def test_the_start_line_says_what_a_steps_search_would_bill(glm, monkeypatch):
    gptr = registry.get("gpt-researcher").manifest
    other = next(e.manifest for e in registry.entries().values()
                 if e.manifest.network.search == "none" and e.manifest.kind != "skill-pack")
    assert host_runs.search_bills([gptr]) == (
        "web search bills your GLM API key, $10 per 1,000 searches")
    assert host_runs.search_bills([other]) == ""
    search_settings.save_paid(on=False)
    assert host_runs.search_bills([gptr]) == ""
    assert host_runs.web_search_of(gptr)["bills"] == ""
