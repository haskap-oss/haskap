# tests/custom_entries/test_custom_entries_off.py
# Purpose: Checks custom entries as one of Haskap's Experiments, in both states of the one switch: off,
#   nothing of them is listed, found, planned with, offered as a tool or told to an agent, and nothing of
#   the person's is touched; a saved agent or workflow that uses one says so and does not run without it;
#   a run that began goes on; agents and workflows are saved as ever; on again, all is back.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from harness import experiments
from harness.catalog import custom
from harness.custom_entries import folder, making, planning, registry, shown, store
from harness.custom_entries import tools as custom_tools
from harness.entries import registry as catalog
from harness.entries import setup
from harness.haskap_agents import (
    catalog_view,
    conversation,
    entry_choice,
    entry_tools,
    groupchat,
    guides,
    opening,
    planner,
    saving,
    tools,
    workflow_recipes,
)
from harness.haskap_agents.conversation import AgentError
from harness.record import saved_workflows
from tests.custom_entries.test_agent_tools import agent_step
from tests.custom_entries.test_save_card import (
    AGENT,
    FLOW,
    FOLDER,
    card,
    chat,
    save,
    started,
)
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.support import custom_entries_world as world

__all__ = ("started",)
pytestmark = pytest.mark.experiments_off
WHERE = "Settings, System, Experiments"
ID = "custom-word-count"


# Turns the Experiments on or off, as Settings does.
def switch(on: bool) -> None:
    experiments._mark(on)


# One approved entry, in the person's folder, and the Experiments on.
@pytest.fixture
def entry(home):
    switch(True)
    world.usable(origin="made")
    return home


# Returns: A digest of every file the person and Haskap keep of custom entries under ``home``.
def kept(home) -> dict[str, str]:
    return {str(p.relative_to(home)): hashlib.sha256(p.read_bytes()).hexdigest()
            for top in (folder.root(), store.place()) for p in sorted(top.rglob("*")) if p.is_file()}


# Everything that lists, finds, plans with or offers them: how many of them each gives.
def seen() -> dict[str, int]:
    conv = SimpleNamespace(doc={}, id="p-1", root=None)
    found = {s.name: s for s in tools.catalog_tools("anthropic")}
    listed = json.loads(found["list_entries"].handler({"query": ID})[0])["entries"]
    return {
        "listed": len(listed), "page": int(catalog_view.page(ID) is not None),
        "usable": len(planning.usable()), "found": len(planning.found(["count the words of a text"])),
        "compared": int(ID not in entry_choice.compare([ID], None)[1]),
        "planned": len(catalog_view.check_plan([{"entry": ID, "does": "Count"}])[0]),
        "tool": len(entry_tools.specs(conv, "x/y")),
        "given": len(entry_tools.specs(conv, "x/y", only=(ID,))),
        "setup": sum(e.id == ID for e in setup.every_entry()),
        "all": len(registry.entries())}


def test_off_hides_everything_and_on_brings_it_back(entry):
    before, files = seen(), kept(entry)
    assert all(before.values()), before
    switch(False)
    assert not any(seen().values()), seen()
    assert making.keep_current(None) == []
    e = catalog.get(ID)
    # What holds it is as strict as ever: it is still known to be custom, and is refused.
    assert e is not None and e.custom and WHERE in e.source_refusal()
    assert WHERE in str(custom_tools.usable(ID)[1]) and WHERE in planning.refusal(ID)
    assert [x.id for x in setup.every_entry(hidden=True) if x.custom] == [ID]
    assert kept(entry) == files
    switch(True)
    assert seen() == before and kept(entry) == files
    assert store.view("word-count").state == "ready"


# Haskap is told nothing of them, but what to answer who asks outright; its tools name none.
def test_haskap_is_told_nothing_of_them(started, entry):
    names = [s.name for s in planner.Planner.new(CLAUDE, None, request="x").specs()]
    assert entry_tools.NAME in names
    switch(False)
    conv = planner.Planner.new(CLAUDE, None, request="x")
    specs = {s.name: s for s in conv.specs()}
    assert entry_tools.NAME not in specs and saving.NAME in specs
    said = conv.told() + "".join(s.description + json.dumps(s.schema) for s in specs.values())
    assert "custom entr" not in said.lower() and "custom_entries" not in said
    assert specs[saving.NAME].schema["properties"]["as"]["enum"] == ["agent", "workflow"]
    assert "custom entr" not in guides.whole().lower() and guides.HIDDEN not in guides.topics()
    text, failed = specs["read_guide"].handler({"topic": guides.HIDDEN})
    assert failed and "There is no guide" in text
    assert WHERE in guides.text("saving") and "Never bring it up yourself" in guides.text("saving")


# Its session is opened anew when the switch changed, so its tools are those of now.
def test_a_chat_that_is_open_follows_the_switch(started, entry):
    switch(False)
    op, made = opener([[("text", "Hello.")], [("text", "Again.")]], [[("text", "With them.")]])
    v = planner.start("Hello", CLAUDE, opener=op)
    planner.say(v["id"], "Hello again", opener=op)
    assert len(made) == 1
    switch(True)
    planner.say(v["id"], "And now?", opener=op)
    assert len(made) == 2


# ------------------------------------------------------------------ saving

# Agents and workflows are saved from a chat as ever; the card offers no other kind.
@pytest.mark.parametrize("a", [{"as": "agent", "agent": AGENT}, {"as": "workflow", "workflow": FLOW}])
def test_agents_and_workflows_are_saved_while_off(started, a):
    v, said = chat(a)
    assert "Offered" in said, said
    got = card(v)
    assert got["kind"] == "save" and set(got["kinds"]) == {"agent", "workflow"}
    assert save(v, **{"as": "entry"})[0] == 400
    assert save(v)[0] == 200
    assert card(v)["kind"] == "saved"
    assert len(custom.listing()["agents"]) + len(saved_workflows.every()) == 1 and not started


# Asked outright for a program, Haskap is told what to say, once, and nothing is shown.
def test_a_program_asked_for_is_answered_with_where_to_turn_it_on(started):
    for a in ({"as": "entry", **FOLDER}, {"as": "agent", "agent": AGENT, **FOLDER}):
        v, said = chat(a)
        assert "one of Haskap's Experiments" in said and WHERE in said and "one sentence" in said
        assert v.get("save") is None and card(v) is None


# What was offered before is not shown while they are off, nor offered after a run, and is there again.
def test_an_offer_waits_for_them(started, monkeypatch):
    switch(True)
    v, _said = chat({"as": "entry", **FOLDER})
    assert card(v)["as"] == "entry"
    switch(False)
    monkeypatch.setattr(making, "offer", lambda state, view: pytest.fail("offered after a run"))
    assert card(v) is None and save(v)[0] == 409 and not started
    monkeypatch.setattr(making, "offer", lambda state, view: None)
    switch(True)
    assert card(v)["as"] == "entry"


# New entry is not there: neither its opening nor its conversation.
def test_new_entry_is_refused(started):
    with pytest.raises(ValueError, match=WHERE):
        opening.assemble("entry")
    with pytest.raises(AgentError, match=WHERE):
        planner.create("Make me a tool", CLAUDE, intent="entry")
    assert opening.assemble("agent")["text"]
    switch(True)
    assert opening.assemble("entry")["text"]


# ------------------------------------------------------------------ what uses one

# A saved workflow shows its step as missing, with where to turn them on, and no plan is made of it.
def test_a_workflow_with_one_says_so_and_does_not_run(started, entry):
    from harness.ui import agents_page, before_merge

    v, said = chat({"as": "workflow", "workflow": {"description": "Counts the words.", "steps": [
        {"entry": ID, "entry_point": "count", "does": "Counts the words"}]}})
    assert "Offered" in said, said
    assert save(v)[0] == 200
    [rec] = saved_workflows.every()
    assert "missing" not in agents_page.card_of(rec)["steps"][0]
    switch(False)
    step = agents_page.card_of(rec)["steps"][0]
    assert "“Word count”" in step["missing"] and WHERE in step["missing"]
    assert WHERE in workflow_recipes.listing()[0]["steps"][0]["missing"]
    out = before_merge._can_start(rec, "", CLAUDE, "", "local")
    assert WHERE in out["why"] and out["steps"] == []
    switch(True)
    assert "missing" not in agents_page.card_of(rec)["steps"][0]


# A saved agent that has one as its tool: said on its page, and neither a step nor a chat runs it without.
def test_an_agent_with_one_says_so_and_does_not_answer_without_it(started, entry):
    from harness.host import saved_agents

    [node] = agent_step([ID])["nodes"]
    ref = node["saved_agent"]
    assert saved_agents.problem(aid=ref["id"], version=ref["version"]) == ""
    op, _made = opener([[("text", "Hello.")]], [[("text", "Counted.")]])
    v = planner.start("Hello", CLAUDE, opener=op)
    switch(False)
    assert WHERE in saved_agents.problem(ref["id"], ref["version"])
    assert WHERE in custom.entry_tools([ID])[0]["problem"]
    assert custom.get(ref["id"]).tools == (ID,)
    assert WHERE in groupchat.unmentionable_in("@counter how many?")
    conv = conversation.load(planner.Planner, v["id"])
    got = groupchat._speak_turn(conv, {"id": ref["id"], "name": "Counter", "connection": CLAUDE},
                                "How many?", lambda *a, **k: pytest.fail("it answered without its tool"))
    assert got["failed"] and WHERE in got["summary"]
    switch(True)
    assert groupchat.unmentionable_in("@counter how many?") == ""


# ------------------------------------------------------------------ runs

# A run is told whether it may use them when it starts: one that began goes on (paused and resumed too),
# and none begins while they are off.
def test_a_run_that_began_ends_as_it_would(entry, monkeypatch):
    from harness.ui import host_runs

    given: list[dict] = []
    state = SimpleNamespace(host_runs_root=entry / "host", host_spawn=lambda argv, **kw: (
        given.append(kw["env"]), SimpleNamespace(poll=lambda: 0, pid=1))[1])
    monkeypatch.delenv(registry.GOING, raising=False)
    host_runs._spawn(state, "host-1", ["x"], "start")
    switch(False)
    host_runs._spawn(state, "host-1", ["x"], "resume")
    host_runs._spawn(state, "host-2", ["x"], "start")
    assert [registry.GOING in env for env in given] == [True, True, False]
    status, out = host_runs.start(state, ID, {"entry_point": "count", "task": "Count", "model": ""})
    assert status == 422 and WHERE in out["error"]
    e = registry.get(ID)
    assert WHERE in str(registry.why_not(e))
    monkeypatch.setenv(registry.GOING, "1")
    assert registry.why_not(e) is None and custom_tools.usable(ID)[0] is e
    # (Only that: it is not listed there, and a version that is not as approved is refused all the same.)
    assert registry.entries(usable=True) == {}
    path = e.source_dir / "word_count.py"
    path.chmod(0o600)
    path.write_text("print('other')\n", encoding="utf-8")
    assert "not what you approved" in str(registry.why_not(e))


@world.needs_sandbox
def test_its_step_runs_while_the_run_goes_on_and_not_otherwise(jail, monkeypatch):
    from harness.entries.run import EntryRefused

    switch(True)
    world.usable()
    world.installed(ID, monkeypatch)
    (jail.dir / "ws" / "a.md").write_text("one two two", encoding="utf-8")
    task = jail.dir / "task.md"
    task.write_text("Count.\n", encoding="utf-8")
    switch(False)
    with pytest.raises(EntryRefused, match=WHERE):
        jail.run(ID, "count", inputs={"task": task})
    monkeypatch.setenv(registry.GOING, "1")
    assert jail.run(ID, "count", inputs={"task": task}).status == "completed"


# One that runs in the background stops, says why, and starts again by itself once they are on.
def test_a_service_of_one_stops_and_starts_again(entry, monkeypatch):
    from harness.entries import services
    from harness.ui import host_runs

    e, point = registry.get(ID), SimpleNamespace(id="serve", service=True, service_name="", service_accounts=())
    asked = SimpleNamespace(stopped=[], started=0, going=True)
    monkeypatch.setattr(services, "services", lambda hidden=False: [(e, point)] if hidden or registry.on() else [])
    monkeypatch.setattr(services, "needs", lambda entry, p: {"ready": [], "met": True, "fingerprint": "f"})
    monkeypatch.setattr(services, "choice", lambda entry, p: {"on": True, "max_usd": 1.0})
    monkeypatch.setattr(services, "_waiting_on", lambda state, run: [])
    monkeypatch.setattr(services, "_describe", lambda state, run: {
        "state": "running" if asked.going else "ended"} if run else None)
    monkeypatch.setattr(host_runs, "stop", lambda state, run: (asked.stopped.append(run), (200, {}))[1])
    from harness.entries import schedules
    monkeypatch.setattr(schedules, "_model_for", lambda state, eid: "x/y")

    def start(state, eid, body):
        asked.started += 1
        return 202, {"run_id": f"host-{asked.started}"}
    monkeypatch.setattr(host_runs, "start", start)
    assert services.tick(None)[0][1] == "started host-1"
    switch(False)
    assert services.tick(None)[0][1] == "stopping: experiments" and asked.stopped == ["host-1"]
    services.tick(None)
    assert asked.stopped == ["host-1"]
    asked.going = False
    assert services.tick(None) == [] and asked.started == 1
    assert "Experiments are off" in services._load(ID, "serve")["events"][-1]["words"]
    switch(True)
    assert services.tick(None)[0][1] == "started host-2"


# ------------------------------------------------------------------ the page's paths

# The section's paths refuse as the Crews ones do; the card that also saves agents and workflows answers.
def test_the_paths_refuse_while_off(entry):
    from harness.ui import experiments_routes

    said: list = []
    h = SimpleNamespace(_json=lambda status, doc: said.append((status, doc)))
    paths = ("", "/who", "/trash", "/make", "/import", "/open", "/e/word-count/share", "/received/x/approve")
    switch(False)
    assert all(experiments_routes.refused(h, "/api/custom-entries" + p) for p in paths)
    assert {(s, d["kind"]) for s, d in said} == {(409, "experiments")} and WHERE in said[0][1]["error"]
    for p in ("/chat/planner-0123456789abcdef", "/chat/planner-0123456789abcdef/save", "/not-now"):
        assert not experiments_routes.refused(h, "/api/custom-entries" + p)
    switch(True)
    assert not any(experiments_routes.refused(h, "/api/custom-entries" + p) for p in paths)
    assert len(shown.rows(SimpleNamespace(host_runs_root=str(entry / "host")))) == 1
