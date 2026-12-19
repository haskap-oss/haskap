# tests/haskap_agents/test_licence_memory.py
# Purpose: Checks "Yes, and remember for <project>" on the licence question
#   (harness.haskap_agents.licence_memory, planner.licence_question, licence_answer,
#   licence_remembered, forget_licence): the option is offered only in a conversation on a
#   project; choosing it keeps the yes for the project (privately, 0600) and answers this
#   conversation; a later conversation in the same project is not asked again and its plan is
#   recorded and may start; another project is still asked; Forget makes Haskap ask again; a
#   commercial answer is never remembered; a saved agent's skill packs count the same way.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import stat
from types import SimpleNamespace

from harness.catalog import custom
from harness.haskap_agents import licence_memory, planner
from harness.host import saved_agents
from harness.ui import plan_runs
from tests.haskap_agents.test_free_core import NC, PLAN, _ask, nc_entry  # noqa: F401 - the fixture
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener


def _project(tmp_path, name="Thesis"):
    p = tmp_path / name.lower()
    p.mkdir(exist_ok=True)
    return {"path": str(p), "name": name}


def _start(root, project, scripts):
    op, made = opener(scripts)
    conv = planner.create("Review my thesis plan", CLAUDE, root=root, project=project)
    return planner.first_turn(conv, op), op, made


def test_the_remember_option_is_offered_only_with_a_project(tmp_path, nc_entry):  # noqa: F811
    q, why = planner.licence_question(NC)
    assert not why and not any(o.get("remember") for o in q["options"])
    q, why = planner.licence_question(NC, project=_project(tmp_path))
    assert not why
    yes, keep, no = q["options"][:3]
    assert yes["value"] == "non-commercial" and no["value"] == "commercial"
    assert keep == {"label": "Yes, and remember for Thesis", "value": "non-commercial",
                    "remember": True,
                    "detail": ("Haskap will not ask again about NC skills in this project's "
                               "conversations. It can be forgotten from the plan.")}
    # A project with no name is known by its folder's name.
    q, _ = planner.licence_question(NC, project={"path": str(tmp_path / "my-app")})
    assert q["options"][1]["label"] == "Yes, and remember for my-app"


def test_remembering_answers_this_conversation_and_the_project_s_next_ones(tmp_path, nc_entry):  # noqa: F811
    proj = _project(tmp_path)
    view, op, made = _start(tmp_path, proj, [[("call", "ask_questions", _ask()),
                                              ("text", "One question first.")],
                                             [("call", "propose_task", PLAN), ("text", "Plan.")]])
    [s] = view["surveys"]
    assert s["questions"][0]["options"][1]["label"] == "Yes, and remember for Thesis"
    view = planner.answer_survey(view["id"], [{"choice": 1}, {"choice": 0}],
                                 root=tmp_path, opener=op)
    assert not made[0].results[1]["isError"] and view["task"]["version"] == 1
    got = licence_memory.remembered(proj["path"], NC)
    assert got["answer"] == "non-commercial" and got["label"] == "Yes, and remember for Thesis"
    assert view["setup"]["licence_use"][NC]["remembered"] is True
    assert planner.licence_blockers(view) == []
    assert view["licence_remembered"] == [{"entry": NC, "name": "NC skills", "project": "Thesis",
                                           "path": proj["path"], "label": got["label"],
                                           "answer": "non-commercial"}]
    # Kept privately, in the settings folder.
    f = licence_memory.private_json.config_dir() / licence_memory.NAME
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(f.stat().st_mode) == 0o600

    # A new conversation in the same project is not asked: its plan is recorded at once, and
    # a licence question about the entry is refused as already answered.
    again = {"questions": [{"question": "x", "sets": "licence", "entry": NC}]}
    view2, _op, made2 = _start(tmp_path, proj, [[("call", "ask_questions", again),
                                                 ("call", "propose_task", PLAN),
                                                 ("text", "Here is the plan.")]])
    bad, why = _error(made2[0].results[0])
    assert bad and "Do not ask again" in why and NC in why
    assert not view2.get("surveys")
    assert not made2[0].results[1]["isError"] and view2["task"]["version"] == 1
    assert planner.licence_blockers(view2) == []
    assert [r["entry"] for r in view2["licence_remembered"]] == [NC]

    # Another project is still asked.
    view3, _op, made3 = _start(tmp_path, _project(tmp_path, "Client"),
                               [[("call", "propose_task", PLAN), ("text", "Plan.")]])
    bad, why = _error(made3[0].results[0])
    assert bad and f"{NC} is free for non-commercial use only: ask the person first" in why
    assert view3.get("task") is None and view3["licence_remembered"] == []


def test_forget_makes_haskap_ask_again(tmp_path, nc_entry):  # noqa: F811
    proj = _project(tmp_path)
    licence_memory.remember(proj["path"], NC, "non-commercial", "Yes, and remember for Thesis")
    # (On Haskap's own conversations folder, where the page's routes read them.)
    view, op, made = _start(None, proj, [[("call", "propose_task", PLAN), ("text", "Plan.")],
                                         [("call", "propose_task", PLAN), ("text", "Plan.")]])
    assert view["task"]["version"] == 1 and planner.licence_blockers(view) == []
    # The plan card's Forget (POST /api/agents/c/<id>/licence-forget).
    status, out = plan_runs.licence_forget(view["id"], {"entry": NC})
    assert status == 200 and out == {"ok": True, "licence_remembered": []}
    assert licence_memory.remembered(proj["path"], NC) is None
    view = planner.get(view["id"])
    [blocker] = planner.licence_blockers(view)
    assert "Haskap has not asked" in blocker
    # Nothing left to forget is said plainly; so is a missing entry.
    status, out = plan_runs.licence_forget(view["id"], {"entry": NC})
    assert status == 400 and "nothing is remembered" in out["error"].lower()
    assert plan_runs.licence_forget(view["id"], {})[0] == 400
    assert plan_runs.licence_forget("planner-0000000000000000", {"entry": NC})[0] == 404
    # Haskap's next plan is refused until it asks again.
    planner.say(view["id"], "Try again", opener=op)
    bad, why = _error(made[0].results[1])
    assert bad and "ask the person first" in why


def test_forget_in_the_conversation_that_remembered_drops_its_own_answer(tmp_path, nc_entry):  # noqa: F811
    proj = _project(tmp_path)
    view, op, _made = _start(tmp_path, proj, [[("call", "ask_questions", _ask()),
                                               ("text", "One question first.")],
                                              [("call", "propose_task", PLAN), ("text", "Plan.")]])
    view = planner.answer_survey(view["id"], [{"choice": 1}, {"choice": 0}],
                                 root=tmp_path, opener=op)
    assert view["licence_remembered"] and planner.licence_blockers(view) == []
    view = planner.forget_licence(view["id"], NC, root=tmp_path)
    assert NC not in view["setup"]["licence_use"] and view["licence_remembered"] == []
    assert licence_memory.remembered(proj["path"], NC) is None
    assert planner.licence_blockers(view)


def test_a_commercial_answer_is_never_remembered(tmp_path, nc_entry):  # noqa: F811
    proj = _project(tmp_path)
    for answer in ({"choice": 2}, {"other": "Yes, remember it"}):
        view, op, _made = _start(tmp_path, proj, [[("call", "ask_questions", _ask()),
                                                   ("text", "Asking.")],
                                                  [("text", "ok")]])
        assert view["surveys"][0]["questions"][0]["options"][2]["value"] == "commercial"
        view = planner.answer_survey(view["id"], [answer, {"choice": 0}],
                                     root=tmp_path, opener=op)
        assert licence_memory.remembered(proj["path"], NC) is None
        assert "remembered" not in view["setup"]["licence_use"][NC]
        assert planner.licence_blockers({**view, "plan": [{"n": 1, "entry": NC}]})
    # The store itself keeps only a yes.
    assert not licence_memory.remember(proj["path"], NC, "commercial", "No, it is commercial")
    assert not licence_memory.remember("", NC, "non-commercial", "Yes")
    assert licence_memory.remembered(proj["path"], NC) is None
    # The conversation's own answer comes first: a "No" here beats the project's remembered yes.
    licence_memory.remember(proj["path"], NC, "non-commercial", "Yes, and remember for Thesis")
    said_no = {"project": proj, "plan": [{"n": 1, "entry": NC}],
               "setup": {"licence_use": {NC: {"answer": "commercial",
                                              "label": "No, it is commercial"}}}}
    assert planner.licence_blockers(said_no) and planner.licence_remembered(said_no) == []


# A saved agent's skill packs count the same way: a remembered yes for its non-commercial pack
# (Scientific Skills' what-if-oracle part) lets the plan use the agent in that project's
# conversations.
def test_a_saved_agent_s_pack_is_remembered_the_same_way(tmp_path, monkeypatch):
    carried = SimpleNamespace(skills=(custom.SkillRef(entry="scientific-skills",
                                                      skill="what-if-oracle"),))
    monkeypatch.setattr(saved_agents, "at_version", lambda aid, version: carried)
    steps = [{"entry": "claude-code", "does": "plans",
              "saved_agent": {"id": "ca-1", "version": 3, "name": "Planner"}}]
    proj, other = _project(tmp_path), _project(tmp_path, "Client")
    q, _ = planner.licence_question("scientific-skills/what-if-oracle", project=proj)
    assert q["options"][1]["remember"] and q["options"][1]["value"] == "non-commercial"
    assert planner.licence_problems({"project": proj}, steps)
    licence_memory.remember(proj["path"], "scientific-skills/what-if-oracle", "non-commercial",
                            "Yes, and remember for Thesis")
    assert planner.licence_problems({"project": proj}, steps) == []
    v = {"project": proj, "plan": steps}
    assert planner.licence_blockers(v) == []
    [r] = planner.licence_remembered(v)
    assert r["entry"] == "scientific-skills/what-if-oracle" and r["project"] == "Thesis"
    assert planner.licence_problems({"project": other}, steps)
    assert licence_memory.forget(proj["path"], "scientific-skills/what-if-oracle")
    assert planner.licence_blockers(v)
