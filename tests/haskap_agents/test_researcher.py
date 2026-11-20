# tests/haskap_agents/test_researcher.py
# Purpose: Checks the Researcher (harness.haskap_agents.researcher) offline, with fake host
#   sessions calling its tools over the real MCP socket and stand-in engines for its catalog
#   runs (Vane, GPT Researcher): a quick answer has numbered citations and a Sources card; a
#   claim with no source, a citation that is not a source and a source no search returned are
#   refused; sources that disagree and nothing found are said; deep research hands off to GPT
#   Researcher and its run's report becomes a cited card; every search and page read is
#   recorded; follow-ups keep the thread; it can be deleted, restored, invited into a planning
#   chat before there is a plan and onto a voice call; Haskap hands it a question
#   (ask_researcher) and tells the person what it found; its card is shared on the call's stage
#   and pointed at by source:N.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.catalog import agent_trash
from harness.haskap_agents import groupchat, planner, researcher
from harness.voice import call, stage
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener

WIKI = "https://en.wikipedia.org/wiki/Haskap"
GROW = "https://example.org/haskap"
GOOD = {"answer": "Haskap is an edible blue honeysuckle berry [1]. It is hardy to about -46 C "
                  "[2].",
        "sources": [{"title": "Haskap - Wikipedia", "url": WIKI},
                    {"title": "Growing haskap", "url": GROW}]}


# The Researcher's catalog runs, standing in: Vane's answer with what its run's searches
#   returned, GPT Researcher's run and its report.
class Engines:
    def __init__(self, report: str = ""):
        self.asked: list[tuple[str, str, str]] = []
        self.report = report
        self.done = False

    def quick(self, question, connection):
        self.asked.append(("quick", question, connection))
        return {"run_id": "host-vane-1", "answer": GOOD["answer"],
                "sources": [{"title": "Haskap - Wikipedia", "url": WIKI, "snippet": "x"},
                            {"title": "Growing haskap", "url": GROW, "snippet": "y"}],
                "searches": [{"status": "searched", "query": "haskap hardiness",
                              "results": [{"title": "Haskap - Wikipedia", "url": WIKI},
                                          {"title": "Growing haskap", "url": GROW}]}]}

    def deep(self, question, connection):
        self.asked.append(("deep", question, connection))
        return {"run_id": "host-gptr-1"}

    def deep_result(self, run_id):
        if not self.done:
            return {"state": "running"}
        return {"state": "done", "report": self.report, "searches": [
            {"status": "searched", "query": "haskap history",
             "results": [{"title": "Haskap - Wikipedia", "url": WIKI}]}]}


@pytest.fixture
def engines(monkeypatch):
    e = Engines()
    monkeypatch.setattr(researcher, "ENGINES", e)
    return e


def _started(tmp_path, *scripts):
    op, made = opener([[("text", "Hello! What would you like to do?")]], *scripts)
    v = planner.start("I want to grow haskap berries", CLAUDE, root=tmp_path, opener=op)
    return v["id"], op, made


def _ask(tmp_path, cid, op, text="@Researcher how cold-hardy is the haskap berry?"):
    return groupchat.post(cid, text, root=tmp_path, opener=op)


def test_a_quick_answer_has_numbered_citations_and_a_sources_card(tmp_path, engines):
    cid, op, made = _started(tmp_path, [
        [("names",), ("call", "quick_answer", {"question": "How cold-hardy is haskap?"}),
         ("call", "give_answer", GOOD), ("text", "Done.")]])
    view = _ask(tmp_path, cid, op)
    session = made[1]
    assert set(session.listed) == {"quick_answer", "deep_research", "web_search", "read_page",
                                   "give_answer"}
    assert not _error(session.results[1])[0], session.results[1]
    # Its know-how is its own skill file, with the credit of the entries it runs.
    assert "# Researcher" in session.kw["instructions"]
    assert "ItzCrazyKns/Vane" in session.kw["instructions"]
    assert "assafelovic/gpt-researcher" in session.kw["instructions"]
    assert engines.asked == [("quick", "How cold-hardy is haskap?", CLAUDE)]
    [card] = view["answers"]
    assert card["status"] == "answered" and card["kind"] == "sources"
    assert card["answer"].endswith("[2].")
    assert card["sources"] == [
        {"n": 1, "title": "Haskap - Wikipedia", "site": "en.wikipedia.org", "url": WIKI},
        {"n": 2, "title": "Growing haskap", "site": "example.org", "url": GROW}]
    assert card["engine"] == {"entry": "vane", "name": "Vane", "run_id": "host-vane-1"}
    msg = view["messages"][-1]
    assert (msg["who"], msg["name"], msg["answer"]) == ("sources", "Researcher", card["id"])
    # It was asked before there is a plan, and it stays for a follow-up.
    assert view["task"] is None and [g["id"] for g in view["guests"]] == ["researcher"]


def test_a_claim_with_no_source_is_refused_and_fixed(tmp_path, engines):
    uncited = {**GOOD, "answer": "Haskap is an edible blue honeysuckle berry [1]. It is the "
                                 "hardiest fruit you can grow anywhere in the world."}
    beyond = {**GOOD, "answer": "Haskap is an edible blue honeysuckle berry [3]."}
    unknown = {"answer": "Haskap is hardy to about -46 C [1].",
               "sources": [{"title": "A blog", "url": "https://elsewhere.example/blog"}]}
    no_sources = {"answer": "Haskap is hardy to about -46 C."}
    cid, op, made = _started(tmp_path, [
        [("call", "give_answer", GOOD),              # nothing searched yet: nothing to cite
         ("call", "quick_answer", {"question": "How hardy is haskap?"}),
         ("call", "give_answer", uncited), ("call", "give_answer", beyond),
         ("call", "give_answer", unknown), ("call", "give_answer", no_sources),
         ("call", "give_answer", GOOD), ("text", "ok")]])
    view = _ask(tmp_path, cid, op)
    r = made[1].results
    assert _error(r[0])[0] and "not returned by a search" in _error(r[0])[1]
    assert _error(r[2])[0] and "hardiest fruit" in _error(r[2])[1]
    assert _error(r[3])[0] and "[3]" in _error(r[3])[1]
    assert _error(r[4])[0] and "elsewhere.example" in _error(r[4])[1]
    assert _error(r[5])[0] and "needs its sources" in _error(r[5])[1]
    assert not _error(r[6])[0]
    assert [a["status"] for a in view["answers"]] == ["answered"]
    # Each refusal is in the conversation's research record too.
    rows = researcher.searches(SimpleNamespace(root=tmp_path, id=cid))
    assert sum(1 for x in rows if x.get("kind") == "answer" and x["status"] == "refused") == 5


def test_disagreement_and_nothing_found_are_said_plainly():
    found = {researcher.norm(WIKI), researcher.norm(GROW)}
    srcs = researcher.sources_of(GOOD["sources"])
    assert researcher.problems(GOOD["answer"], srcs, found) == []
    assert researcher.problems(GOOD["answer"], srcs, found,
                               disagreement="Sources disagree on the hardiness [2].")
    assert researcher.problems(GOOD["answer"], srcs, found,
                               disagreement="[1] says -40 C; [2] says -46 C.") == []
    assert researcher.problems("I found nothing reliable on haskap yields.", [], found,
                               nothing_found=True) == []
    assert researcher.problems("Nothing reliable [1].", srcs, found, nothing_found=True)
    # A heading, a lead-in and a question are not claims; a long sentence with no number is.
    assert researcher.uncited_claims("## Hardiness\nIn short:\nWhy does it matter?") == []
    assert researcher.uncited_claims("It ripens in early summer before strawberries.")


def test_web_searches_and_page_reads_are_recorded(tmp_path):
    from harness.providers.search.search import Hit, SearchResult

    conv = SimpleNamespace(root=tmp_path, id="planner-0123456789abcdef")

    class Backend:
        def search(self, q, n):
            return SearchResult(query=q, backend="claude-websearch", cost_usd=0.0,
                                hits=(Hit(title="Haskap - Wikipedia", url=WIKI, snippet="s"),))

    hits = researcher.web_search(conv, "haskap  hardiness", CLAUDE, backend=Backend())
    assert hits[0]["url"] == WIKI and hits[0]["site"] == "en.wikipedia.org"
    page = SimpleNamespace(final_url=GROW, title="Growing haskap", text="Hardy to -46 C.",
                           sha256="0" * 64)
    got = researcher.read_page(conv, GROW, fetcher=lambda url: page)
    assert got["text"] == "Hardy to -46 C."
    with pytest.raises(researcher.ResearchError):
        researcher.read_page(conv, "https://www.google.com/search?q=haskap")
    with pytest.raises(researcher.ResearchError):         # a credential never leaves
        researcher.web_search(conv, "token sk-ant-api03-" + "a" * 40, CLAUDE, backend=Backend())
    rows = researcher.searches(conv)
    assert [(r["kind"], r["status"]) for r in rows] == [
        ("search", "searched"), ("fetch", "fetched"), ("fetch", "refused"),
        ("search", "refused")]
    assert rows[0]["query"] == "haskap hardiness" and rows[0]["results"][0]["url"] == WIKI
    assert researcher.found(conv) == {researcher.norm(WIKI), researcher.norm(GROW)}
    assert (tmp_path / f"{conv.id}.research" / researcher.RECORD).is_file()


def test_deep_research_hands_off_to_gpt_researcher_and_its_report_is_cited(tmp_path,
                                                                           engines):
    engines.report = (f"# Haskap history\n\nHaskap was bred in Saskatchewan "
                      f"([Wikipedia]({WIKI})).\n\nUnrelated: [a blog](https://elsewhere.example/b)"
                      f"\n\n## References\n\n- {WIKI}\n")
    cid, op, made = _started(tmp_path, [
        [("call", "deep_research", {"question": "The history of haskap breeding"}),
         ("call", "give_answer", GOOD), ("text", "Researching in depth.")]])
    view = _ask(tmp_path, cid, op, "@Researcher research the history of haskap in depth")
    assert engines.asked == [("deep", "The history of haskap breeding", CLAUDE)]
    [card] = view["answers"]
    assert card["status"] == "researching" and card["depth"] == "deep"
    assert card["engine"]["run_id"] == "host-gptr-1"
    assert _error(made[1].results[1])[0]                   # one answer: the research's
    researcher.settle(cid, root=tmp_path)
    assert planner.get(cid, root=tmp_path)["answers"][0]["status"] == "researching"
    engines.done = True
    researcher.settle(cid, root=tmp_path)
    card = planner.get(cid, root=tmp_path)["answers"][0]
    assert card["status"] == "answered"
    # Only links its run's searches returned are its sources, each marked by its number.
    assert card["sources"] == [{"n": 1, "title": "Haskap - Wikipedia",
                                "site": "en.wikipedia.org", "url": WIKI}]
    assert f"([Wikipedia]({WIKI}) [1])" in card["answer"]
    assert "elsewhere.example" not in json.dumps(card["sources"])


def test_a_follow_up_keeps_the_thread(tmp_path, engines):
    cid, op, made = _started(
        tmp_path,
        [[("call", "quick_answer", {"question": "How hardy is haskap?"}),
          ("call", "give_answer", GOOD), ("text", "ok")]],
        [[("call", "quick_answer", {"question": "When does haskap ripen?"}),
          ("call", "give_answer", {**GOOD, "answer": "It is a honeysuckle berry hardy to "
                                                     "about -46 C [1][2]."}),
          ("text", "ok")]])
    _ask(tmp_path, cid, op)
    view = _ask(tmp_path, cid, op, "@Researcher and when does it ripen?")
    seen = made[2].texts[0]
    assert "Your earlier answers in this conversation" in seen
    assert "Q: How hardy is haskap?" in seen and WIKI in seen
    assert "and when does it ripen?" in seen
    assert len(view["answers"]) == 2


def test_it_can_be_deleted_and_restored_like_every_guest(tmp_path, engines):
    from harness.ui import agents_page

    lib = {a["id"]: a for a in agents_page.library(None)["agents"]}
    assert lib["researcher"]["deletable"] and lib["researcher"]["joins"]
    assert [r["name"] for r in lib["researcher"]["runs"]] == ["Vane", "GPT Researcher"]
    assert "researcher" in [a["id"] for a in agents_page.joiners()["agents"]]
    agent_trash.trash("researcher")
    assert "researcher" not in [g.id for g in agent_trash.guests()]
    assert "researcher" not in {a["id"] for a in agents_page.library(None)["agents"]}
    _started(tmp_path)
    conv = planner.Planner.__new__(planner.Planner)
    conv.doc, conv.mu = {"invites": [], "messages": []}, __import__("threading").RLock()
    said, bad = planner.Planner.ask_researcher(conv, {"question": "How hardy is haskap?"})
    assert bad and "deleted the Researcher" in said
    agent_trash.restore("researcher")
    assert "researcher" in [g.id for g in agent_trash.guests()]


def test_haskap_hands_a_question_to_the_researcher_and_says_what_it_found(tmp_path, engines):
    op, made = opener(
        [[("call", "ask_researcher", {"question": "How cold-hardy is haskap?"}),
          ("text", "Let me ask the Researcher.")]],
        [[("call", "quick_answer", {"question": "How cold-hardy is haskap?"}),
          ("call", "give_answer", GOOD), ("text", "Found it.")]])
    view = planner.start("Can haskap grow in Winnipeg?", CLAUDE, root=tmp_path, opener=op)
    assert ("system", "Haskap asked the Researcher: How cold-hardy is haskap?") in [
        (m["who"], m["text"]) for m in view["messages"]]
    made[0].turns.append([("text", "The Researcher found it is hardy to about -46 C.")])
    view = groupchat.follow_invites(view["id"], view, root=tmp_path, opener=op)
    assert "Haskap asks you:\nHow cold-hardy is haskap?" in made[1].texts[0]
    [card] = view["answers"]
    assert card["status"] == "answered" and card["asked"] == "haskap"
    relay = made[0].texts[-1]
    assert "[System] The Researcher answered: Haskap is an edible" in relay
    assert "share_on_stage what=sources" in relay
    assert view["messages"][-1]["who"] == "planner"
    # The answer was given to Haskap once (here), not again with its next turn.
    assert "[Researcher answer]" not in relay


def test_on_a_call_it_answers_and_haskap_shows_its_card_and_points_at_a_source(tmp_path,
                                                                              engines):
    from tests.voice.test_voice_call import FakeEngine

    cid, op, made = _started(
        tmp_path,
        [[("call", "quick_answer", {"question": "How hardy is haskap?"}),
          ("call", "give_answer", GOOD), ("text", "")]],
        # Haskap's turn on the call (a new session: the call's tools) after the Researcher.
        [[("call", "share_on_stage", {"what": "sources"}),
          ("call", "draw_on_stage", {"shape": "circle", "at": "source:2"}),
          ("call", "draw_on_stage", {"shape": "circle", "at": "source:x"}),
          ("text", ("It is hardy to about minus forty-six. [[point source:1]] Here is the "
                    "source."))]])
    eng = FakeEngine()
    c = call.start(cid, engine=eng, agents=call.Agents(root=tmp_path, opener=op))
    try:
        c.route("Invite the Researcher: how hardy is haskap?", spoken=True)
        assert c.member("researcher") is not None
        # It spoke its answer, without the citation marks.
        assert any("hardy to about -46 C." in s and "[" not in s for _v, s in eng.said)
        st = c.view()["call"]["stage"]
        card = planner.get(cid, root=tmp_path)["answers"][-1]
        assert st["kind"] == "sources" and st["answer"] == card["id"]
        assert c.ink_key() == f"sources:{card['id']}"
        r = made[-1].results
        assert not _error(r[-3])[0] and not _error(r[-2])[0]
        assert _error(r[-1])[0] and "not an anchor" in _error(r[-1])[1]
    finally:
        c.ended = True
        call.CALLS.clear()
    assert stage.anchor("source:3") == "source:3"
    assert stage.cue("point source:1") == {"do": "ink", "shape": "point", "at": "source:1",
                                           "label": ""}


def test_with_no_answer_yet_there_are_no_sources_to_show(tmp_path):
    from harness.voice import call_tools

    cid, _op, _made = _started(tmp_path)
    conv = SimpleNamespace(id=cid, doc={"answers": []})
    c = SimpleNamespace(ended=False, share=lambda *a, **k: None)
    call.CALLS[cid] = c
    try:
        share = next(s for s in call_tools.specs(conv) if s.name == "share_on_stage")
        said, bad = share.handler({"what": "sources"})
        assert bad and "no answer" in said
    finally:
        call.CALLS.clear()


# The engines as the UI runs them: each a host run started as from its entry's page
# (harness.ui.host_runs.start), its step's outputs and searches read from its own folder.
def _host_run(tmp_path, monkeypatch, status: str, outputs: dict[str, str]):
    from harness.ui import host_runs

    d = tmp_path / "host-run"
    (d / "host" / "loop").mkdir(parents=True)
    made = []
    for name, text in outputs.items():
        f = d / "host" / "nodes" / "run-1" / "outputs" / f"{name}.out"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        made.append({"name": name, "path": str(f.relative_to(d))})
    (d / "host" / "loop" / "journal.jsonl").write_text("\n".join(json.dumps(x) for x in (
        {"event": "started", "node": "run", "op_id": "o1", "kind": "entry"},
        {"event": "finished", "op_id": "o1", "result": {"status": status, "outputs": made}})))
    (d / "searches.jsonl").write_text(json.dumps(
        {"status": "searched", "query": "q", "results": [{"title": "W", "url": WIKI}]}) + "\n")
    started = []
    monkeypatch.setattr(host_runs, "start", lambda state, entry, body: (
        started.append((entry, body)) or (202, {"run_id": "host-x"})))
    monkeypatch.setattr(host_runs, "run_dir", lambda state, run_id: d)
    e = researcher.HostEngines()
    e.state = object()
    return e, started


def test_the_engines_run_as_host_runs_and_take_only_a_completed_steps_answer(tmp_path,
                                                                            monkeypatch):
    doc = {"answer": "Hardy to -46 C [1].", "sources": [{"n": 1, "title": "W", "url": WIKI}]}
    e, started = _host_run(tmp_path, monkeypatch, "completed", {"sources": json.dumps(doc)})
    got = e.quick("How hardy is haskap?", CLAUDE)
    assert got["answer"] == doc["answer"] and got["run_id"] == "host-x"
    assert got["searches"][0]["results"][0]["url"] == WIKI
    entry, body = started[0]
    assert entry == "vane" and body["task"] == "How hardy is haskap?" and body["model"] == CLAUDE
    assert body["works_on"] == "nothing"


def test_an_engine_step_that_failed_gives_no_answer(tmp_path, monkeypatch):
    e, _ = _host_run(tmp_path, monkeypatch, "failed", {"sources": "{}"})
    with pytest.raises(researcher.ResearchError, match="failed"):
        e.quick("q", CLAUDE)
    assert e.deep_result("host-x")["state"] == "failed"


def test_a_deep_researchs_report_is_read_from_its_step(tmp_path, monkeypatch):
    e, started = _host_run(tmp_path, monkeypatch, "completed",
                           {"report": "# R\n\nSee [W](" + WIKI + ")."})
    assert e.deep("History of haskap", CLAUDE) == {"run_id": "host-x"}
    assert started[0][0] == "gpt-researcher"
    got = e.deep_result("host-x")
    assert got["state"] == "done" and got["report"].startswith("# R")
    assert got["searches"][0]["query"] == "q"
