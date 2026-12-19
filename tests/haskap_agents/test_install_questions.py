# tests/haskap_agents/test_install_questions.py
# Purpose: Checks that Haskap asks before it plans with an entry not installed on this computer:
#   list_entries, read_entry, list_agents and search_tools say whether each entry is installed and
#   its size when not; a plan using one is refused until the person answered an install question
#   (worded by Haskap: "Godogen isn't installed yet (about 2.1 GB). Install it?", "Install it" or
#   "Plan with what's installed", a typed Other always possible, none skipped); "Install it"
#   starts the Catalog's install and Haskap's turn waits until it has ended before it plans (a
#   failed one is said; Stop sends nothing; Retry waits again); a plan recorded while an entry is
#   being installed has its Start wait (the plan card's reasons say "Installing Godogen… 40%");
#   "Plan with what's installed" has Haskap plan again without it; the Catalog's Install route
#   queues the same install.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's client is the fake host sessions of tests/haskap_agents; installing is the stand-in of
# tests/support/install_standin.py (the real queue, nothing downloaded).

from __future__ import annotations

import json
import threading
import time

import pytest

from harness.entries import install_queue
from harness.haskap_agents import activity, conversation, planner
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, _error, opener
from tests.support.install_standin import InstallStandIn
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_plan_on_host import world  # noqa: F401 - the fixture

GAME = {**TASK, "title": "Make a game", "goal": "A playable game",
        "plan": [{"entry": "godogen", "entry_point": "make-game", "does": "make the game"}],
        "alternatives": []}
ASK = {"questions": [{"question": "x", "sets": "install", "entry": "godogen"},
                     {"question": "Which language?", "sets": "other",
                      "options": [{"label": "GDScript"}, {"label": "C#"}]}]}
QUESTION = "Godogen isn't installed yet (about 2.1 GB). Install it?"


# Waits until ``check()`` is true (at most ``timeout`` seconds). Returns: its last value.
def _until(check, timeout: float = 20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.02)
    return check()


def test_haskap_knows_what_is_installed_and_how_large_the_rest_is(tmp_path, monkeypatch):
    InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    from harness.haskap_agents import tool_search

    monkeypatch.setattr(tool_search, "search", lambda q, k=20, request="": tool_search.Results(
        [{"entry": "godogen", "skill": "godogen", "description": "games", "area": "main",
          "score": 0.9},
         {"entry": "typst", "skill": "typst", "description": "type", "area": "main",
          "score": 0.5}], "keyword"))
    op, made = opener([[("call", "list_entries", {"query": "godogen"}),
                        ("call", "list_entries", {"query": "typst"}),
                        ("call", "read_entry", {"id": "godogen"}),
                        ("call", "search_tools", {"query": "make a game"}),
                        ("call", "list_agents", {}), ("text", "ok")]])
    planner.start("Make a game", CLAUDE, root=tmp_path, opener=op)
    rows = {r["id"]: r for k in (0, 1)
            for r in json.loads(made[0].results[k]["content"][0]["text"])["entries"]}
    assert rows["godogen"]["installed"] is False and rows["godogen"]["size"] == "about 2.1 GB"
    assert rows["typst"]["installed"] is True and "size" not in rows["typst"]
    page = json.loads(made[0].results[2]["content"][0]["text"])
    assert page["installed"] is False and page["size"] == "about 2.1 GB"
    found = json.loads(made[0].results[3]["content"][0]["text"])
    assert [(r["entry"], r["installed"]) for r in found["results"]] == [("godogen", False),
                                                                        ("typst", True)]
    assert found["results"][0]["size"] == "about 2.1 GB" and "sets: install" in found["install"]
    agents = json.loads(made[0].results[4]["content"][0]["text"])
    assert agents and all("installed" in a for a in agents)


def test_a_plan_with_an_entry_not_installed_asks_and_install_it_installs_it(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    op, made = opener([[("call", "propose_task", GAME), ("call", "ask_questions", ASK),
                        ("text", "One question first.")],
                       [("call", "propose_task", GAME), ("text", "Here is the plan.")]])
    view = planner.start("Make me a platformer", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and "godogen is not installed on this computer (about 2.1 GB): ask the person " \
                   "first" in why and '"sets": "install"' in why
    [survey] = view["surveys"]
    q = survey["questions"][0]
    assert q["question"] == QUESTION and q["sets"] == "install" and q["entry"] == "godogen"
    assert [o["label"] for o in q["options"]] == ["Install it", "Plan with what's installed"]
    # No question can be skipped; Other is the panel's typed answer.
    with pytest.raises(conversation.AgentError, match="has no answer"):
        planner.answer_survey(view["id"], [{}, {"choice": 0}], root=tmp_path, opener=op)
    cid = view["id"]
    got = {}
    t = threading.Thread(target=lambda: got.update(view=planner.answer_survey(
        cid, [{"choice": 0}, {"choice": 0}], root=tmp_path, opener=op)))
    t.start()
    # "Install it" starts the Catalog's install at once; Haskap's turn waits for it, asking no
    # model meanwhile, and shows the wait as its step with how far the install is.
    assert _until(lambda: s.started == ["godogen"])
    going = _until(lambda: (v := install_queue.view("godogen")) and v["percent"] == 40 and v)
    assert going["state"] == "installing"
    step = _until(lambda: [a for a in (activity.running(cid) or {}).get("actions", [])
                           if a["tool"] == "wait_install" and a.get("meta") == "40%"])
    assert step[0]["target"] == "Godogen" and step[0]["state"] == "running"
    assert len(made[0].texts) == 1
    s.release("godogen")
    t.join(20)
    view = got["view"]
    # Then Haskap is told it is installed, and proposes the plan with it.
    assert "godogen is installed now: propose the plan with it." in made[0].texts[1]
    assert any(m["who"] == "system" and m["text"] == "Installing Godogen"
               for m in view["messages"])
    assert not made[0].results[2]["isError"] and view["task"]["version"] == 1
    assert view["setup"]["install_choice"]["godogen"]["answer"] == "install"
    assert "install_wait" not in planner._load(planner.Planner, cid, tmp_path).doc
    [done] = [a for turn in activity.view(cid, tmp_path)["turns"] for a in turn["actions"]
              if a["tool"] == "wait_install"]
    assert done["state"] == "done" and done["target"] == "Godogen"


# An install that fails is said, and Haskap is told to plan without it.
def test_an_install_that_fails_is_said_and_haskap_plans_without_it(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    op, made = opener([[("call", "ask_questions", ASK), ("text", "Asking.")],
                       [("text", "It could not be installed.")]])
    view = planner.start("Make me a platformer", CLAUDE, root=tmp_path, opener=op)
    s.fail("godogen", "The download was cut off.")
    view = planner.answer_survey(view["id"], [{"choice": 0}, {"choice": 0}], root=tmp_path,
                                 opener=op)
    said = made[0].texts[1].split("The install of godogen ended without it: ")[1]
    assert "cut off" in said and "Tell the person, and plan with entries that are" in said
    assert any(m["who"] == "system" and m["text"].startswith("Godogen could not be installed")
               for m in view["messages"])


# Stop while Haskap waits: nothing is sent; Retry waits again; a new message does not.
def test_stop_while_it_waits_for_an_install_sends_nothing(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    op, made = opener([[("call", "ask_questions", ASK), ("text", "Asking.")],
                       [("text", "Planned.")]])
    view = planner.start("Make me a platformer", CLAUDE, root=tmp_path, opener=op)
    cid = view["id"]
    errors = []

    def answer():
        try:
            planner.answer_survey(cid, [{"choice": 0}, {"choice": 0}], root=tmp_path, opener=op)
        except conversation.AgentError as exc:
            errors.append(exc)
    t = threading.Thread(target=answer)
    t.start()
    assert _until(lambda: any(a["tool"] == "wait_install" for a in
                              (activity.running(cid) or {}).get("actions", [])))
    assert conversation.request_stop(cid)
    t.join(20)
    assert errors and len(made[0].texts) == 1
    assert planner._load(planner.Planner, cid, tmp_path).doc["install_wait"] == ["godogen"]
    s.release("godogen")
    assert install_queue.INSTALLS.wait(20)
    planner.retry(cid, root=tmp_path, opener=op)
    assert "godogen is installed now" in made[0].texts[1]
    s.release_all()


@pytest.mark.parametrize("answer", [{"choice": 1}, {"other": "maybe later"}])
def test_plan_with_what_s_installed_plans_again_without_it(tmp_path, monkeypatch, answer):
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    without = {**GAME, "plan": [{"entry": "superpowers", "does": "build it"}]}
    op, made = opener([[("call", "ask_questions", ASK), ("text", "Asking.")],
                       [("call", "propose_task", GAME), ("call", "propose_task", without),
                        ("text", "Here is a plan without Godogen.")]])
    view = planner.start("Make me a platformer", CLAUDE, root=tmp_path, opener=op)
    view = planner.answer_survey(view["id"], [answer, {"choice": 0}], root=tmp_path, opener=op)
    assert not s.started and install_queue.view("godogen") is None
    bad, why = _error(made[0].results[1])
    assert bad and "so the plan may not use godogen: plan with entries that are installed" in why
    if "choice" in answer:
        assert "Plan again without godogen" in made[0].texts[1]
        assert 'the person chose "Plan with what\'s installed"' in why
    else:
        assert 'answered "maybe later" about installing godogen' in why
    assert not made[0].results[2]["isError"]
    assert [p["entry"] for p in view["plan"]] == ["superpowers"]


def test_an_install_question_is_only_for_an_entry_not_installed(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    install_queue.request("godogen")
    op, made = opener([[("call", "ask_questions", {"questions": [
                            {"question": "x", "sets": "install", "entry": "typst"}]}),
                        ("call", "ask_questions", {"questions": [
                            {"question": "x", "sets": "install", "entry": "godogen"}]}),
                        ("call", "propose_task", GAME), ("text", "ok")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert "typst is installed already" in _error(made[0].results[0])[1]
    assert "godogen is being installed already" in _error(made[0].results[1])[1]
    # One being installed needs no question: the plan is recorded; its Start waits.
    assert not made[0].results[2]["isError"] and view["task"]["version"] == 1
    s.release_all()
    assert install_queue.INSTALLS.wait(20)


def test_install_questions_do_not_count_toward_the_most(tmp_path, monkeypatch):
    InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    many = {"questions": [{"question": f"q{i}", "sets": "other",
                           "options": [{"label": "a"}, {"label": "b"}]} for i in range(8)]}
    op, _made = opener([[("call", "ask_questions", many), ("text", ".")],
                        [("call", "ask_questions", many), ("text", ".")],
                        [("call", "ask_questions", {"questions": [
                            {"question": "x", "sets": "install", "entry": "godogen"}]}),
                         ("text", ".")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    view = planner.answer_survey(view["id"], [{"choice": 0}] * 8, root=tmp_path, opener=op)
    view = planner.answer_survey(view["id"], [{"choice": 0}] * 8, root=tmp_path, opener=op)
    assert len(view["surveys"]) == 3 and view["surveys"][2]["questions"][0]["sets"] == "install"


# ----------------------------------------------------------------- the plan card and Start

# The plan's start form while its entry is installed: Start waits, its reason says how far the
# install is, the step carries its size and install; once installed, nothing stops it. Starting
# it before then is refused with that reason, never silently.
def test_start_waits_for_the_install_and_the_catalog_queues_the_same(ui, world, tmp_path,  # noqa: F811
                                                                    monkeypatch):
    from tests.ui.test_plan_on_host import _planned

    # A plan recorded while gitleaks was installed; then it is not (as after "Install it").
    cid = _planned(ui, world)
    s = InstallStandIn(monkeypatch, tmp_path, ["gitleaks"])
    st, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    [step] = [x for x in f["steps"] if x["entry"] == "gitleaks"]
    assert step["installed"] is False and step["size"]["words"] == "about 2.1 GB"
    assert step["install"] is None
    at = f["install_blockers"]["gitleaks"]
    assert f["blockers"][at] == ("gitleaks isn't installed yet (about 2.1 GB). Install it on its "
                                 "step to start.")
    # The step's Install is the Catalog's route.
    st, job = call(ui, "POST", "/api/catalog/gitleaks/install", {})
    assert st == 202 and job["entry"] == "gitleaks"
    _until(lambda: (v := install_queue.view("gitleaks")) and v["percent"] == 40)
    st, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert f["blockers"][f["install_blockers"]["gitleaks"]] == ("Installing gitleaks… 40%. Start "
                                                               "run waits for it.")
    st, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                   {"task_version": 1, "workflow": "plan", "request_id": "rq-wait"})
    assert st == 409 and out["error"].startswith("Installing gitleaks…") and not world["started"]
    st, installs = call(ui, "GET", "/api/catalog/installs")
    assert installs["installs"]["gitleaks"]["state"] == "installing"
    st, cat = call(ui, "GET", "/api/catalog")
    card = next(c for c in cat["entries"] if c["id"] == "gitleaks")
    assert card["installed"] is False and card["install"]["percent"] == 40
    s.release("gitleaks")
    assert install_queue.INSTALLS.wait(20)
    st, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert "gitleaks" not in f["install_blockers"] and not any("gitleaks" in b
                                                               for b in f["blockers"])
    st, cat = call(ui, "GET", "/api/catalog")
    assert next(c for c in cat["entries"] if c["id"] == "gitleaks")["installed"] is True


def test_the_catalog_refuses_an_install_without_room(ui, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import install, needs
    from harness.ui import entries_routes

    # (Godogen runs on Linux and macOS, with a display: on one of them, the room is what
    #   refuses it.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(needs, "problem", lambda need: "")
    monkeypatch.setattr(entries_routes, "_NEED_SEEN", {})
    InstallStandIn(monkeypatch, tmp_path, ["godogen"], free=1_200_000_000)
    st, out = call(ui, "POST", "/api/catalog/godogen/install", {})
    assert st == 409 and out["error"].startswith("Not enough free disk space to install Godogen")
    assert call(ui, "POST", "/api/catalog/no-such-entry/install", {})[0] == 404
    assert call(ui, "POST", "/api/catalog/godogen/install", {}, session=False)[0] == 401
