# tests/haskap_agents/test_haskap_agents.py
# Purpose: Checks Haskap's own agent (harness.haskap_agents) offline, with fake host
#   sessions that call Haskap's MCP tools over the real socket as the plan runtimes do:
#   Haskap asks its questions before a plan together (a survey: numbered options, the
#   recommended first, the person's own answer always possible; answering posts the answers as
#   the person's message and sets up the run, rejecting leaves a system line), at most sixteen; its task carries kill criteria and numbered assumptions and its plan names
#   only catalog entries (with credit); a new session gets the conversation as a transcript;
#   one speaker at a time; the group chat's guests (each running a catalog skill) come in by @mention or Haskap's invitation, each said as a system line, run
#   cold on another model family where one is available, cannot change the task, stay after
#   their verdict (tests/haskap_agents/test_group_floor.py: the floor, claims, leaving), and
#   only their verdict card reaches Haskap, which replies to it; every plan comes with the haskap-host/1
#   workflow that runs it, and a workflow Haskap makes itself is checked against the catalog
#   and its plan.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_haskap_agents.py.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.haskap_agents import conversation, groupchat, hosting, planner
from harness.runtime import host_git
from tests.support.entries_installed import say_installed

CLAUDE = "claude-code/claude-haiku-5-5"
CHATGPT = "chatgpt/gpt-6-luna"
QUESTION = {"question": "Which language?",
            "options": [{"label": "Python", "detail": "recommended"}, {"label": "Go"}]}
SURVEY = {"questions": [
    {**QUESTION, "sets": "other"},
    {"question": "Which model?", "sets": "model",
     "options": [{"label": "GPT-6 Luna on your ChatGPT plan", "value": CHATGPT},
                 {"label": "Claude Haiku 5.5 on your Claude plan", "value": CLAUDE}]},
    {"question": "A spending limit?", "sets": "max_usd",
     "options": [{"label": "$5", "value": "5"}, {"label": "$20", "value": "20"}]},
    {"question": "Use project memory?", "sets": "memory",
     "options": [{"label": "Yes", "value": "on"}, {"label": "No", "value": "off"}]}]}
TASK = {"title": "Fix the login bug", "goal": "Users can log in again",
        "done_when": ["the login test passes"],
        "kill_criteria": ["the fix needs a schema change"],
        "assumptions": ["the bug is in the session code", "tests exist"],
        "plan": [{"entry": "superpowers", "does": "plan and build the fix"},
                 {"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets",
                  "uses": [1]}],
        "alternatives": [{"summary": "Let mini-swe-agent fix it", "tradeoff": "smaller",
                          "plan": [{"entry": "mini-swe-agent", "entry_point": "solve",
                                    "does": "fix it"}]}]}


_KEY_BILLED = planner._key_billed


# The approval mode is Full auto: Haskap invites guests itself (else it suggests them).
@pytest.fixture
def full_auto(monkeypatch):
    from harness.runtime import approval_settings

    monkeypatch.setattr(approval_settings, "current", lambda: {"mode": "full_auto"})


# These tests ask a spending limit: a pay-per-use key is taken as connected unless a test says
# otherwise. Their plans name entries: each is taken as installed (what Haskap asks about one that
# is not: tests/haskap_agents/test_install_questions.py).
@pytest.fixture(autouse=True)
def _a_key_is_connected(monkeypatch):
    monkeypatch.setattr(planner, "_key_billed", lambda: True)
    say_installed(monkeypatch)


# With plans alone (no pay-per-use API key among the connected models) a spending-limit
# question is refused with its reason: a plan's usage is the plan's own, so the run has no
# spending limit to set. With a key connected it is asked.
@pytest.mark.parametrize("offered,asked", [
    ([CLAUDE, CHATGPT], False), ([CLAUDE, CHATGPT, "anthropic/claude-haiku-5-5"], True)])
def test_a_spending_limit_is_asked_only_with_a_key_connected(tmp_path, monkeypatch, offered, asked):
    monkeypatch.setattr(planner, "_key_billed", _KEY_BILLED)
    monkeypatch.setattr(hosting, "offered_refs", lambda: offered)
    op, made = opener([[("call", "ask_questions", SURVEY), ("text", "A few questions first.")]])
    view = planner.start("Write a CLI", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad is not asked, why
    if not asked:
        assert why.startswith("Question 3 asks for a spending limit, but no pay-per-use API key")
    assert (view["state"] == "asking") is asked


# A host session that follows a script of turns; each turn is a list of steps: ("call",
# name, arguments) calls a tool over the MCP socket (results kept), ("text", s) ends the
# turn with s, ("fail", detail) ends it failed, ("names",) keeps the tools listed now,
# ("result", r) ends it with the broker's result r as given, ("wait",) waits until the
# turn is cancelled and ends it interrupted. Each turn's keywords are kept in ``calls``.
class FakeSession:
    def __init__(self, turns, kw):
        self.turns = [list(t) for t in turns]
        self.kw = kw
        self.texts: list[str] = []
        self.results: list[dict] = []
        self.closed = False

    def mcp(self, method: str, params: dict | None = None) -> dict:
        with unix_client.connect(str(self.kw["tools_socket"])) as c:
            f = c.makefile("rwb")
            f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                                "params": params or {}}).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())["result"]

    def names(self) -> list[str]:
        return [t["name"] for t in self.mcp("tools/list")["tools"]]

    def turn(self, **kw):
        import time

        self.texts.append(kw["text"])
        self.calls = [*getattr(self, "calls", []), kw]
        for step in self.turns.pop(0) if self.turns else [("text", "")]:
            if step[0] == "result":
                return step[1]
            if step[0] == "wait":
                for _ in range(300):
                    if kw["cancelled"]():
                        return {"status": "interrupted", "failure": None, "requests": 1}
                    time.sleep(0.01)
                return {"status": "completed", "text": "not cancelled"}
            if step[0] == "names":
                self.listed = self.names()
            elif step[0] == "call":
                self.results.append(self.mcp("tools/call", {"name": step[1],
                                                            "arguments": step[2]}))
            elif step[0] == "fail":
                return {"status": "failed", "failure": {"detail": step[1]}}
            else:
                return {"status": "completed", "text": step[1],
                        "usage": {"inputTokens": 10, "outputTokens": 2}}
        return {"status": "completed", "text": "", "usage": {}}

    def close(self):
        self.closed = True


# Returns: (an opener giving a FakeSession per open, each with the next script, the
#   sessions made).
def opener(*scripts):
    queue = list(scripts)
    made: list[FakeSession] = []

    def open_(**kw):
        s = FakeSession(queue.pop(0) if queue else [], kw)
        made.append(s)
        return s, {}

    return open_, made


def _error(result: dict) -> tuple[bool, str]:
    return result["isError"], result["content"][0]["text"]


# ----------------------------------------------------------------- Haskap

def test_the_planner_runs_on_the_plans_own_client_with_only_haskaps_tools(tmp_path):
    op, made = opener([[("text", "Hello")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    s = made[0]
    assert s.kw["provider"] == "claude-code" and s.kw["model"] == "claude-haiku-5-5"
    assert "# Haskap" in s.kw["instructions"] and "<!--" not in s.kw["instructions"]
    assert "Task Planner" not in s.kw["instructions"] and "Designer" not in s.kw["instructions"]
    assert set(s.names()) == {"set_places", "list_entries", "read_entry", "list_agents", "search_tools",
                              "compare_entries", "list_machines", "check_fit",
                              # The person's own saved agents, for a step one of them does.
                              "list_saved_agents",
                              "ask_questions", "propose_task", "propose_workflow",
                              "propose_agent", "invite_guest",
                              # Reusable workflows (harness.haskap_agents.workflow_recipes).
                              "propose_reusable_workflow", "save_proposed_workflow",
                              "list_saved_workflows", "read_saved_workflow",
                              # The workflow before merges (harness.haskap_agents.merge_workflow).
                              "set_before_merge",
                              # One at set times (harness.haskap_agents.schedule_workflow).
                              "schedule_workflow",
                              # A chat for another goal (harness.haskap_agents.new_chat).
                              "suggest_new_chat",
                              # Saving something they ask to keep (harness.haskap_agents.saving).
                              "propose_save",
                              "remember_request", "forget_request", "search_memory",
                              "show_deliverable", "propose_change", "tell_step",
                              "find_library",
                              # Its own web search, reports and helpers (harness.haskap_agents.helpers).
                              "web_search", "read_page", "research_report", "ask_helpers", "read_guide",
                              # Its own workspace, and the readers that take its files
                              # (harness.haskap_agents.workspace_tools).
                              "read_document", "query_data", "inspect_archive",
                              "workspace_list", "workspace_read", "workspace_search",
                              "workspace_write", "workspace_edit", "workspace_delete",
                              "workspace_copy_in", "workspace_extract", "workspace_run",
                              "workspace_give"}
    assert "Fix my login bug" in s.texts[0] and "typed" in s.texts[0]
    assert view["host"]["entry"]["entry"] == "claude-code"
    assert view["host"]["family"] == "anthropic"
    assert [m["who"] for m in view["messages"]] == ["person", "planner"]
    assert view["usage"]["turns"] == 1 and view["usage"]["input_tokens"] == 10


def test_the_catalog_tools_read_listed_entries_and_where_they_work(tmp_path):
    op, made = opener([[("call", "list_entries", {"query": "mini-swe-agent"}), ("call", "read_entry", {"id": "premortem"}),
                        ("call", "read_entry", {"id": "nope"}), ("text", "ok")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    listed = json.loads(made[0].results[0]["content"][0]["text"])
    rows = listed["entries"]
    ids = {r["id"]: r for r in rows}
    assert listed["total"] >= len(rows) and listed["from"] == 1 and listed["to"] == len(rows)
    assert "mini-swe-agent" in ids and all(r["works_here"] for r in rows)
    page = json.loads(made[0].results[1]["content"][0]["text"])
    assert page["credit"]["licence"] == "MIT" and page["skills"][0]["name"] == "premortem"
    assert _error(made[0].results[2])[0]


def test_questions_before_a_plan_come_together_once_a_turn(tmp_path):
    op, made = opener([[("call", "ask_questions", SURVEY),
                        ("call", "ask_questions", SURVEY),
                        ("call", "ask_questions", {"questions": [{"question": "x",
                                                                   "options": [{"label": "a"}]}]}),
                        ("text", "A few questions first.")]])
    view = planner.start("Write a CLI", CLAUDE, root=tmp_path, opener=op)
    assert not made[0].results[0]["isError"]
    bad, why = _error(made[0].results[1])
    assert bad and "One set of questions per turn" in why
    assert view["state"] == "asking"
    s = view["surveys"]
    assert len(s) == 1 and [q["sets"] for q in s[0]["questions"]] == [
        "other", "model", "max_usd", "memory"]
    assert s[0]["questions"][0]["options"][0]["label"] == "Python"
    assert s[0]["answers"] is None and not s[0]["rejected"]
    # A survey is answered through its panel, never by a message.
    with pytest.raises(conversation.AgentError, match="answer each"):
        planner.answer_survey(view["id"], [{"choice": 0}], root=tmp_path, opener=op)


WORKS_ON = {"questions": [{"question": "What does it work on?", "sets": "works_on", "options": [
    {"label": "An empty project", "value": "empty"},
    {"label": "One of my projects", "value": "project"}]}]}


# With a project open, Haskap is told which one it is (and its GitHub repository) and a question
# about what to work on is refused: the run works on that project.
@pytest.mark.parametrize("origin,repo", [
    ("https://github.com/lee/shop.git", " (GitHub repository lee/shop)"), ("", "")])
def test_an_open_project_is_what_a_run_works_on(tmp_path, origin, repo):
    folder = tmp_path / "shop"
    folder.mkdir()
    host_git.run(folder, "init", "-q")
    if origin:
        host_git.run(folder, "remote", "add", "origin", origin)
    op, made = opener([[("call", "ask_questions", WORKS_ON), ("text", "On it.")]])
    conv = planner.create("Add a cart page", CLAUDE, root=tmp_path / "talks",
                          project={"path": str(folder), "name": "shop"})
    assert f"The person has a project open: shop{repo}. " in conv.starting_point()
    view = planner.first_turn(conv, op)
    bad, why = _error(made[0].results[0])
    assert bad and "the run works on it" in why
    assert not view.get("surveys")


# A person who asks in words for a separate project gets one, with no question; what they say later
# wins.
def test_what_the_person_says_a_run_works_on_is_what_it_works_on(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    op, made = opener([[("call", "propose_task", {**TASK, "works_on": "empty"}), ("text", "Plan.")]])
    view = planner.start("Make this a new project of its own", CLAUDE, root=tmp_path, opener=op)
    assert not made[0].results[0]["isError"] and view["setup"]["works_on"] == "empty"
    made[0].turns.append([("call", "propose_task", {**TASK, "works_on": "project"}), ("text", "Plan.")])
    view = planner.say(view["id"], "No, use my project", root=tmp_path, opener=op)
    assert view["setup"]["works_on"] == "project"


# Without a project open, Haskap may ask what to work on.
def test_without_a_project_open_haskap_may_ask_what_to_work_on(tmp_path):
    op, made = opener([[("call", "ask_questions", WORKS_ON), ("text", "One question.")]])
    view = planner.start("Add a cart page", CLAUDE, root=tmp_path, opener=op)
    assert not made[0].results[0]["isError"]
    assert view["surveys"][0]["questions"][0]["sets"] == "works_on"


# A question with one choice (where it runs, with this PC as the only machine) is refused with
# its own reason, so Haskap leaves it out and asks the rest, rather than reading a vague refusal.
def test_a_question_with_one_choice_is_left_out(tmp_path):
    one = {"questions": [*SURVEY["questions"], {"question": "Where it runs", "sets": "machine",
                                                "options": [{"label": "This PC", "value": "local"}]}]}
    op, made = opener([[("call", "ask_questions", one), ("call", "ask_questions", SURVEY),
                        ("text", "A few questions first.")]])
    view = planner.start("Write a CLI", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    n = len(SURVEY["questions"]) + 1
    assert bad and why == (f"Question {n} has only one option (This PC), so there is nothing "
                           "to choose: leave it out and ask the others.")
    assert not made[0].results[1]["isError"] and view["state"] == "asking"


# Haskap is told the models the person has connected, and a model question offering another
# (one it made up, such as "codex/default") is refused, naming the ones it may offer.
def test_model_options_are_the_models_the_person_has_connected(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "offered_refs", lambda: [CLAUDE, CHATGPT])
    made_up = {"questions": [{"question": "Which model?", "sets": "model", "options": [
        {"label": "Recommended available model", "value": "codex/default"},
        {"label": "GPT-6 Luna", "value": CHATGPT}]}]}
    op, made = opener([[("call", "ask_questions", made_up), ("call", "ask_questions", SURVEY),
                        ("text", "A few questions first.")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and why == (f"Question 1: codex/default is not a model the person has connected. "
                           f"Each option's value is one of: {CLAUDE}, {CHATGPT}.")
    assert not made[0].results[1]["isError"] and view["state"] == "asking"
    assert (f"The models the person has connected, the only values a `sets: model` (or "
            f"`second_model`) option may have: {CLAUDE}, {CHATGPT}.") in made[0].texts[0]


# A spending limit typed in cents is cents: "80 cents" is $0.80, never $80.
@pytest.mark.parametrize("typed, usd", [("80 cents", 0.8), ("80c", 0.8), ("50¢", 0.5),
                                        ("1 cent", 0.01), ("$0.80", 0.8), ("about 12 dollars", 12.0),
                                        ("3", 3.0)])
def test_a_spending_limit_answered_in_cents_is_cents(typed, usd):
    setup: dict = {}
    planner._set(setup, "max_usd", typed, "A spending limit?", typed)
    assert setup["max_usd"] == usd and setup["words"]["max_usd"] == typed


# A spending limit the person stated in words, with no question asking it, is the run's limit
# when the plan carries it (propose_task's max_usd); an answer to a limit question wins over it.
def test_a_stated_spending_limit_is_the_runs_limit(tmp_path, monkeypatch):
    # (Whether the plan's entries are installed here is not what this checks.)
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    op, made = opener([[("call", "propose_task", {**TASK, "max_usd": 1}), ("text", "Plan.")]])
    view = planner.start("Fix my login bug, $1 limit", CLAUDE, root=tmp_path, opener=op)
    assert not made[0].results[0]["isError"]
    assert view["setup"]["max_usd"] == 1.0 and view["setup"]["words"]["max_usd"] == "$1"
    op, made = opener([[("call", "ask_questions", SURVEY), ("text", "?")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    made[0].turns.append([("call", "propose_task", {**TASK, "max_usd": 1}), ("text", "Plan.")])
    view = planner.answer_survey(view["id"], [{"choice": 0}, {"choice": 0}, {"choice": 1},
                                              {"choice": 0}], root=tmp_path, opener=op)
    assert view["setup"]["max_usd"] == 20.0


def test_answers_are_the_persons_message_and_set_up_the_run(tmp_path):
    op, made = opener([[("call", "ask_questions", SURVEY), ("text", "?")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    made[0].turns.append([("call", "propose_task", TASK), ("text", "Here is the plan.")])
    view = planner.answer_survey(view["id"], [{"choice": 0}, {"choice": 0},
                                              {"other": "about 12 dollars"}, {"choice": 0}],
                                 root=tmp_path, opener=op)
    assert len(made) == 1                                  # the same session
    # (After the conversation's ledger, which every turn starts with: harness.haskap_agents.
    # ledger, here holding the answers as the person's decisions.)
    turn = made[0].texts[1]
    assert turn.startswith("[Ledger:") and "Which model? GPT-6 Luna" in turn.split("\n\n")[0]
    assert "\n\nThe person answered your questions:\n1. Which language? Python" in turn
    person = [m for m in view["messages"] if m["who"] == "person"][-1]
    assert person["text"] == ("Python · GPT-6 Luna on your ChatGPT plan · about 12 dollars · "
                              "Yes")
    assert view["state"] == "proposed"
    setup = view["setup"]
    assert setup["model"] == CHATGPT and setup["max_usd"] == 12.0
    assert setup["memory"] is True and setup["notes"] == ["Which language? Python"]
    # Spreading the steps' models is the plan card's own switch, off until turned on, not a question.
    from harness.haskap_agents import spread
    assert "spread_reviewers" not in setup and spread.is_on(view) is False
    assert planner.modifiers_of(view) == []
    assert planner.chips_of(view) == ["Project memory"]
    t = view["task"]
    assert t["version"] == 1 and t["kill_criteria"] == ["the fix needs a schema change"]
    assert t["assumptions"] == [{"n": 1, "text": "the bug is in the session code"},
                                {"n": 2, "text": "tests exist"}]
    assert t["questions"][0] == {"question": "Which language?", "answer": {
        "label": "Python", "value": "Python", "choice": 0}}
    plan = view["plan"]
    assert [(s["n"], s["entry"], s["entry_point"]) for s in plan] == [
        (1, "superpowers", "plan-and-build"), (2, "gitleaks", "scan")]
    assert plan[1]["uses"] == [1] and plan[1]["credit"]["licence"] == "MIT"
    assert all(s["works_here"] for s in plan)   # "yes", or why not on this connection
    assert view["alternatives"][0]["plan"][0]["entry"] == "mini-swe-agent"
    with pytest.raises(conversation.AgentError, match="no questions"):
        planner.answer_survey(view["id"], [{"choice": 0}] * 4, root=tmp_path, opener=op)


def test_rejecting_the_questions_is_a_system_line_and_haskap_asks_why(tmp_path, full_auto):
    op, made = opener([[("call", "ask_questions", SURVEY), ("text", "?")]],
                      [[("call", "give_verdict", {"verdict": "concerns", "summary":
                                                  "It assumed a web build."}), ("text", "ok")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    made[0].turns.append([("call", "invite_guest", {"guest": "assumptions",
                                                    "why": "check what I assumed"}),
                          ("text", "What was off: the questions or the plan?")])
    view = groupchat.reject_survey(view["id"], root=tmp_path, opener=op)
    texts = [(m["who"], m["text"]) for m in view["messages"]]
    assert texts.index(("system", "User rejected the survey")) < texts.index(
        ("planner", "What was off: the questions or the plan?"))
    assert "User rejected the survey" in made[0].texts[1]
    assert ("system", "Haskap invited Assumption auditor") in texts
    # It stays in the chat until the person lets it go.
    assert [g["id"] for g in view["guests"]] == ["assumptions"]
    assert view["surveys"][0]["rejected"] and view["state"] == "open"
    # The guest saw the request and the questions (there is no plan yet).
    assert "Which model?" in made[1].texts[0] and view["invites"] == []


def test_at_most_sixteen_questions(tmp_path):
    many = {"questions": [{**QUESTION, "question": f"Q{i}?"} for i in range(8)]}
    op, made = opener([[("call", "ask_questions", many), ("text", "?")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    for _ in range(2):
        made[0].turns.append([("call", "ask_questions", many), ("text", "?")])
        view = planner.answer_survey(view["id"], [{"choice": 0}] * 8, root=tmp_path, opener=op)
    assert len(view["surveys"]) == 2
    bad, why = _error(made[0].results[-1])
    assert bad and "at most 16 questions" in why
    assert view["state"] == "open"


def test_a_plan_naming_what_the_catalog_does_not_have_is_refused_and_fixed(tmp_path):
    wrong = {**TASK, "kill_criteria": [], "plan": [{"entry": "made-up", "does": "x"},
                                                   {"entry": "gitleaks", "entry_point": "nope",
                                                    "does": "y"}]}
    op, made = opener([[("call", "propose_task", wrong), ("call", "propose_task", TASK),
                        ("text", "fixed")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and "kill criterion" in why and "made-up" in why and "'nope'" in why
    assert not made[0].results[1]["isError"] and view["task"]["version"] == 1


def test_haskap_invites_a_guest_which_speaks_stays_and_is_replied_to(tmp_path, acting_on, full_auto):
    verdict = {"verdict": "concerns", "summary": "No rollback.", "points": ["add one"]}
    op, made = opener([[("call", "propose_task", TASK),
                        ("call", "invite_guest", {"guest": "critic", "why": "risky change"}),
                        ("call", "invite_guest", {"guest": "nobody", "why": "?"}),
                        ("text", "Proposed; the Critic will look.")]],
                      [[("call", "give_verdict", verdict), ("text", "It may fail.")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert _error(made[0].results[2])[0]
    assert view["invites"][0]["guest"] == "critic" and view["guests"] == []
    made[0].turns.append([("text", "Good point: I add a rollback step.")])
    view = groupchat.follow_invites(view["id"], view, root=tmp_path, opener=op)
    said = [(m["who"], m["text"]) for m in view["messages"]]
    assert said.index(("system", "Haskap invited Critic")) < said.index(
        ("system", "Critic joined the conversation")) < said.index(("guest", "It may fail."))
    assert said[-1] == ("planner", "Good point: I add a rollback step.")
    assert "[Guest verdict] Critic (concerns" in made[0].texts[-1]
    assert "reply to the critique" in made[0].texts[-1]
    # It stays in the group chat until the person lets it go.
    assert made[1].texts[0].endswith("risky change")
    assert [g["id"] for g in view["guests"]] == ["critic"]


# Outside Full auto Haskap's invitation is a suggestion: the chat shows it with its reason, nobody
#   joins, and Haskap is told to go on. Chosen (Invite), the guest comes as one Haskap invited does:
#   asked that reason, it gives its verdict and stays, and Haskap replies to it; a suggestion is
#   taken once.
def test_outside_full_auto_haskap_suggests_a_guest_and_the_person_invites_it(tmp_path, acting_on):
    verdict = {"verdict": "concerns", "summary": "Close to prior work.", "points": ["cite it"]}
    op, made = opener([[("call", "propose_task", TASK),
                        ("call", "invite_guest", {"guest": "novelty", "why": "is the claim new?"}),
                        ("call", "invite_guest", {"guest": "novelty", "why": "again"}),
                        ("text", "Proposed.")]],
                      [[("call", "give_verdict", verdict), ("text", "A 2025 paper did most of it.")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    cid = view["id"]
    assert "Suggested: the person is shown it" in made[0].results[1]["content"][0]["text"]
    assert _error(made[0].results[2]) == (True, "The Novelty analyst is suggested already: the person decides.")
    [line] = [m for m in view["messages"] if m.get("suggest")]
    assert line["suggest"] == {"guest": "novelty", "name": "Novelty analyst", "why": "is the claim new?"}
    assert view["guests"] == [] and view["invites"] == []
    made[0].turns.append([("text", "Good: I add a comparison with that paper.")])
    view = groupchat.take_suggestion(cid, "novelty", root=tmp_path, opener=op)
    said = [(m["who"], m["text"]) for m in view["messages"]]
    assert ("guest", "A 2025 paper did most of it.") in said
    assert said[-1] == ("planner", "Good: I add a comparison with that paper.")
    assert made[1].texts[0].endswith("is the claim new?")
    assert [g["id"] for g in view["guests"]] == ["novelty"] and view["suggestions"][0]["taken"]
    with pytest.raises(conversation.AgentError):
        groupchat.take_suggestion(cid, "novelty", root=tmp_path, opener=op)


# The Novelty analyst is told its role in Haskap's words, then searches with its catalog skill.
def test_the_novelty_analyst_has_its_role_and_its_catalog_skill():
    g = groupchat.GUESTS["novelty"]
    said = groupchat.frame(g)
    assert said.startswith("# Guest in a Haskap planning chat: Novelty analyst")
    assert "## Your role: is this new, and new enough?" in said and "<!--" not in said
    assert (g.entry, g.skill) == ("scientific-skills", "paper-lookup")


# Haskap asks an agent already here by @mentioning it in its reply: the agent answers it (told
# that Haskap asks), Haskap replies to it once, and that round asks no one again.
def test_haskap_asks_an_agent_here_by_mention_and_replies_once(tmp_path, acting_on):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]],
                      [[("text", "Two retries is enough.")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    cid = view["id"]
    groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    made[0].turns.append([("text", "@critic, is two retries enough?")])
    made[0].turns.append([("text", "Noted: two retries.")])
    view = planner.say(cid, "Is the retry plan ok?", root=tmp_path, opener=op)
    view = groupchat.follow_invites(cid, view, root=tmp_path, opener=op)
    said = [(m["who"], m["text"]) for m in view["messages"] if m["who"] in ("planner", "guest")]
    assert said[-3:] == [("planner", "@critic, is two retries enough?"),
                         ("guest", "Two retries is enough."), ("planner", "Noted: two retries.")]
    assert "Haskap asks you:" in made[1].texts[0]
    sessions = len(made)
    view = groupchat.follow_invites(cid, view, root=tmp_path, opener=op)
    assert len(made) == sessions and view["messages"][-1]["text"] == "Noted: two retries."


def test_a_new_session_gets_the_conversation_as_a_transcript(tmp_path):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]],
                      [[("text", "Still here.")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    planner.close(view["id"], root=tmp_path)
    view = planner.say(view["id"], "Any change?", root=tmp_path, opener=op)
    assert len(made) == 2
    text = made[1].texts[0]
    assert "[Person] Fix my login bug" in text and "[You] Proposed." in text
    assert '"title": "Fix the login bug"' in text and text.endswith("Any change?")


def test_a_failed_turn_is_said_and_the_next_turn_starts_again(tmp_path):
    op, made = opener([[("fail", "plan limit")]], [[("text", "back")]])
    with pytest.raises(conversation.AgentError, match="plan limit"):
        planner.start("x", CLAUDE, root=tmp_path, opener=op)
    cid = planner.listing(root=tmp_path)[0]["id"]
    v = planner.get(cid, root=tmp_path)
    assert v["messages"][-1]["who"] == "haskap" and not v["live"] and made[0].closed
    assert planner.say(cid, "again", root=tmp_path, opener=op)["messages"][-1]["text"] == "back"


# A plan's usage limit during a turn: the turn is kept as the conversation's stop, in the
# person's words, with the provider's reset time; a retry while the limit stands sends
# nothing; once it has passed, the saved text is sent again and answered, the person's
# message never recorded twice.
def test_a_plan_limit_is_a_stop_and_its_retry_answers_after_the_reset(tmp_path, monkeypatch):
    reset = 1_900_000_000.0
    limit = {"kind": "allowance_exhausted", "detail": "usage limit", "reset_at": reset}
    op, made = opener([[("result", {"status": "failed", "failure": limit, "requests": 2})]],
                      [[("call", "ask_questions", SURVEY), ("text", "Some questions.")]])
    with pytest.raises(conversation.TurnStopped, match="has reached its usage limit"):
        planner.start("Fix my login bug", CHATGPT, root=tmp_path, opener=op)
    cid = planner.listing(root=tmp_path)[0]["id"]
    v = planner.get(cid, root=tmp_path)
    stop = v["stop"]
    assert stop["kind"] == "plan_limit" and stop["reset_at"] == reset and stop["sent"]
    assert stop["error"] == ("Haskap could not answer: the ChatGPT plan has reached "
                             "its usage limit.")
    assert "Retry this saved message after the limit resets" in stop["recovery"]
    assert v["messages"][-1] == {**v["messages"][-1], "who": "haskap", "stop": "plan_limit"}
    assert v["requests"]["used"] == 2 and not v["live"]
    # Still at the limit: nothing is opened or sent, and the stop says so.
    monkeypatch.setattr(hosting, "limit_now", lambda ref: {
        "route": "chatgpt", "route_name": "ChatGPT plan",
        "limit": {"limited": True, "reset_at": reset, "unknown_reset": False}})
    with pytest.raises(conversation.TurnStopped):
        planner.retry(cid, root=tmp_path, opener=op)
    assert len(made) == 1 and "Nothing was sent" in planner.get(cid, root=tmp_path)["stop"]["recovery"]
    # The reset passed: the saved text is the new session's whole first message.
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
    v = planner.retry(cid, root=tmp_path, opener=op)
    assert len(made) == 2 and made[1].texts == [made[0].texts[0]]
    assert v["stop"] is None and v["surveys"][0]["questions"][0]["question"] == "Which language?"
    assert [m["who"] for m in v["messages"] if m["who"] != "haskap"] == ["person", "planner"]
    with pytest.raises(conversation.AgentError, match="no stopped turn"):
        planner.retry(cid, root=tmp_path, opener=op)


# A limit with no reset time says so, with Try again, and one recorded before a turn is
# said without anything sent.
def test_a_limit_without_a_reset_time_and_one_known_before_the_turn(tmp_path, monkeypatch):
    op, made = opener([[("result", {"status": "failed", "failure": {
        "kind": "rate_limit_unknown", "detail": "429", "reset_at": None}})]])
    with pytest.raises(conversation.TurnStopped):
        planner.start("x", CHATGPT, root=tmp_path, opener=op)
    stop = planner.get(planner.listing(root=tmp_path)[0]["id"], root=tmp_path)["stop"]
    assert stop["unknown_reset"] and "did not say when it resets" in stop["recovery"]
    assert "Try again" in stop["recovery"]
    monkeypatch.setattr(hosting, "limit_now", lambda ref: {
        "route": "kimi-code", "route_name": "Kimi Code",
        "limit": {"limited": True, "reset_at": None, "unknown_reset": True}})
    op, made = opener([[("text", "never")]])
    with pytest.raises(conversation.TurnStopped, match="Kimi Code has reached"):
        planner.start("y", CHATGPT, root=tmp_path, opener=op)
    assert made == [], "nothing is opened for a plan at its limit"


# Stop: a running turn is interrupted (the session's cancelled), kept as a stop with its
# message, and retried; a Stop asked for just before a turn starts sends nothing; with no
# turn running there is nothing to stop.
def test_stop_interrupts_the_turn_and_keeps_its_message(tmp_path):
    import threading

    op, made = opener([[("wait",)]], [[("text", "Answered.")]])
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path)
    assert conversation.request_stop(conv.id) is False
    errors: list[Exception] = []

    def first():
        try:
            planner.first_turn(conv, op)
        except conversation.AgentError as exc:
            errors.append(exc)

    t = threading.Thread(target=first)
    t.start()
    # Once the turn has reached the session (its text taken), not merely once the session
    # opened: a Stop between the two is the "stopped while the session opened" case, which
    # sends nothing and keeps the session, so the retry would reuse this one.
    for _ in range(6000):
        if made and made[0].texts:
            break
        threading.Event().wait(0.01)
    assert made and made[0].texts, "the first turn never reached its session"
    assert conversation.request_stop(conv.id) is True
    t.join(10)
    assert isinstance(errors[0], conversation.TurnStopped)
    v = planner.get(conv.id, root=tmp_path)
    assert v["stop"]["kind"] == "stopped" and "You stopped Haskap’s turn" in v["stop"]["error"]
    assert planner.retry(conv.id, root=tmp_path, opener=op)["messages"][-1]["text"] == "Answered."
    # Asked for before the turn takes the conversation: it stops before sending.
    assert conversation.request_stop(conv.id, starting=True) is True
    with pytest.raises(conversation.TurnStopped):
        planner.say(conv.id, "more", root=tmp_path, opener=op)
    assert len(made) == 2 and made[1].texts == [made[0].texts[0]]
    assert planner.get(conv.id, root=tmp_path)["stop"]["sent"] is False


# A conversation on a plan is not held to a number of model requests (the owner's decision:
# Haskap does not cap a plan's use): its turns carry no request bound, and one past what the
# old allowance was is sent, with no pause to approve.
def test_a_plan_conversation_has_no_request_allowance(tmp_path, monkeypatch):
    from harness.runtime import request_settings

    monkeypatch.setattr(request_settings, "current",
                        lambda: type("S", (), {"planning": 4})())
    op, made = opener([[("result", {"status": "completed", "text": "one", "requests": 3})],
                       ])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert made[0].calls[0]["max_requests"] is None
    made[0].turns.append([("result", {"status": "completed", "text": "two", "requests": 5})])
    planner.say(view["id"], "more", root=tmp_path, opener=op)
    made[0].turns.append([("text", "three")])
    v = planner.say(view["id"], "and more", root=tmp_path, opener=op)
    assert made[0].calls[-1]["max_requests"] is None and v["stop"] is None
    assert len(made[0].calls) == 3, "nothing paused: every turn was sent"


def test_one_speaker_at_a_time(tmp_path):

    op, _made = opener([[("text", "hi")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    lock = conversation._lock(view["id"])
    lock.acquire()
    try:
        with pytest.raises(conversation.Busy):
            planner.say(view["id"], "hello", root=tmp_path, opener=op)
    finally:
        lock.release()


def test_an_api_key_or_openrouter_hosts_through_haskaps_proxy(tmp_path, monkeypatch):
    from harness.haskap_agents import gateway

    monkeypatch.setattr(gateway, "refusal", lambda route: "")
    # Codex hosts it, except on an Anthropic key (the declared exception: Claude Code).
    for ref, route, host in (("anthropic/claude-sonnet-5", "anthropic", "Claude Code"),
                             ("openrouter/some-model", "openrouter", "Codex CLI")):
        op, made = opener([[("text", "Hello")]])
        view = planner.start("x", ref, root=tmp_path, opener=op)
        kw = made[0].kw
        assert kw["provider"] == gateway.PROVIDER and kw["route"] == route
        assert kw["place"] == tmp_path / f"{view['id']}.gateway" and kw["agent"] == "planner"
        assert view["host"]["billing"] == "api" and view["host"]["entry"]["name"] == host


# ----------------------------------------------------------------- the group chat

def _proposed(tmp_path, *more):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], *more)
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    return view["id"], op, made


def test_a_guest_runs_on_another_model_family_when_one_is_connected(tmp_path):
    cid, _op, _ = _proposed(tmp_path)
    view = groupchat.post(cid, "/invite Critic", root=tmp_path, available=[CLAUDE, CHATGPT])
    g = view["guests"][0]
    assert g["id"] == "critic" and g["connection"] == CHATGPT and g["cross_family"]
    joined = view["messages"][-1]
    # (Spread models is off in a chat until turned on: this is the first model on its list.)
    assert (joined["who"], joined["text"]) == ("system", "Critic joined the conversation")
    assert joined["connection"] == CHATGPT and joined["cross_family"]


def test_with_one_family_only_the_guest_says_it_is_not_independent(tmp_path):
    cid, _op, _ = _proposed(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE], root=tmp_path)
    g = view["guests"][0]
    assert g["connection"] == CLAUDE and not g["cross_family"] and "own family" in g["note"]


def test_a_mention_is_a_cold_start_and_only_the_card_reaches_the_planner(tmp_path, acting_on):
    verdict = {"verdict": "concerns", "summary": "No rollback.", "points": ["add a rollback"]}
    cid, op, made = _proposed(
        tmp_path,
        [[("names",), ("call", "propose_task", TASK), ("call", "give_verdict", verdict),
          ("call", "give_verdict", verdict), ("text", "LONG GUEST REPLY")]])
    groupchat.invite(cid, "Critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    view = groupchat.post(cid, "@Critic what could kill this?", root=tmp_path, opener=op)
    guest = made[1]
    assert guest.kw["provider"] == "openai" and guest.kw["model"] == "gpt-6-luna"
    assert set(guest.listed) == {"list_entries", "read_entry", "give_verdict", "ask_you",
                                 # (harness.haskap_agents.helpers)
                                 "web_search", "read_page", "research_report",
                                 "ask_helpers"}
    assert _error(guest.results[0]) == (True, "There is no tool named 'propose_task'.")
    assert _error(guest.results[2])[0]                    # one verdict only
    assert "# Premortem" in guest.kw["instructions"]
    assert "PabloNAX/premortem-skill" in guest.kw["instructions"]
    seen = guest.texts[0]
    assert '"title": "Fix the login bug"' in seen and "what could kill this?" in seen
    assert "Proposed." not in seen and "[Person]" not in seen    # never the conversation
    assert guest.closed
    card = view["cards"][0]
    assert (card["verdict"], card["summary"], card["points"]) == (
        "concerns", "No rollback.", ["add a rollback"])
    assert card["cross_family"] and card["task_version"] == 1
    assert view["task"]["version"] == 1                     # the guest changed nothing
    # It stays after its verdict, and Haskap replied to it: only the card reached Haskap.
    assert [g["id"] for g in view["guests"]] == ["critic"]
    assert view["messages"][-2]["who"] == "card"
    text = made[0].texts[-1]
    assert "[Guest verdict] Critic (concerns, on task version 1): No rollback." in text
    assert "reply to the critique" in text and "LONG GUEST REPLY" not in text


def test_the_reviewer_runs_the_catalogs_scientific_critical_thinking_skill(tmp_path):
    cid, op, made = _proposed(tmp_path, [[("call", "give_verdict", {
        "verdict": "agree", "summary": "Sound."}), ("text", "ok")]])
    groupchat.invite(cid, "reviewer", available=[CLAUDE], root=tmp_path)
    roster = {r["id"]: r for r in groupchat.roster(cid, root=tmp_path)}
    assert roster["reviewer"]["invited"]
    assert roster["reviewer"]["source"]["entry"] == "scientific-skills"
    assert roster["critic"]["source"]["entry"] == "premortem"
    # (Explain Simply is a catalog pack, not one of Haskap's guests: Haskap gives no pack a role
    # of its own making.)
    assert "explainer" not in roster
    groupchat.mention(cid, "@Reviewer check step 2", root=tmp_path, opener=op)
    told = made[1].kw["instructions"]
    assert "--- Skill from the catalog: scientific-critical-thinking, from" in told
    # Every guest carries a catalog entry's skill: Haskap keeps no skill of its own for one.
    assert all(g.entry and g.skill for g in groupchat.GUESTS.values())
    skills = Path(groupchat.__file__).parent / "skills"
    assert not (skills / "placeholder_explainer.md").exists()
    assert not [f.name for f in skills.rglob("*.md") if "PLACEHOLDER" in f.read_text(encoding="utf-8")]


def test_a_mention_brings_a_guest_in_before_and_after_there_is_a_task(tmp_path, monkeypatch,
                                                                      acting_on):
    from harness.haskap_agents import spread

    # Claude and ChatGPT connected, whatever this computer has installed or signed in to; the
    # Critic's default list is empty, so it takes a connected family other than Haskap's.
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    monkeypatch.setattr(spread, "default_options", lambda rts=None: [])
    op, _made = opener([[("text", "hi")], [("text", "noted")]], [[("call", "give_verdict", {
        "verdict": "concerns", "summary": "Risky."}), ("text", "risky")]])
    cid = planner.start("x", CLAUDE, root=tmp_path, opener=op)["id"]
    # Before a plan, @Critic still joins and answers from the request and what was said.
    view = groupchat.post(cid, "@Critic hello", root=tmp_path, opener=op)
    assert [g["id"] for g in view["guests"]] == ["critic"]
    assert view["cards"][0]["verdict"] == "concerns"
    view = groupchat.post(cid, "/dismiss critic", root=tmp_path)
    assert view["guests"] == []
    assert (view["messages"][-1]["who"], view["messages"][-1]["text"]) == (
        "system", "Critic left · you removed it")
    with pytest.raises(conversation.AgentError):
        groupchat.dismiss(cid, "critic", root=tmp_path)
    # With a task, @Critic invites it: it joins, speaks, and stays.
    cid2, op2, _made = _proposed(tmp_path / "two", [[("call", "give_verdict", {
        "verdict": "agree", "summary": "Fine."}), ("text", "ok")]])
    view = groupchat.post(cid2, "@Critic ok?", root=tmp_path / "two", opener=op2)
    said = [m["text"] for m in view["messages"] if m["who"] == "system"]
    # It joins on ChatGPT, away from Haskap's Claude, with Spread models off.
    assert said == ["Critic joined the conversation"], said
    assert view["guests"][0]["connection"] == CHATGPT
    assert view["cards"][0]["verdict"] == "agree"
    assert [g["id"] for g in view["guests"]] == ["critic"]


def test_a_guest_that_gives_no_verdict_or_fails_is_said(tmp_path):
    cid, op, _made = _proposed(tmp_path, [[("text", "I think it's fine")]],
                               [[("fail", "rate limited")]])
    groupchat.invite(cid, "critic", available=[CLAUDE], root=tmp_path)
    v = groupchat.mention(cid, "@critic ok?", root=tmp_path, opener=op)
    assert v["cards"][0]["verdict"] == "none" and "no verdict" in v["cards"][0]["summary"]
    v = groupchat.mention(cid, "@critic ok?", root=tmp_path, opener=op)
    assert v["cards"][1]["failed"] and "rate limited" in v["cards"][1]["summary"]


# ----------------------------------------------------------------- Haskap's workflows

def test_a_plan_becomes_a_checked_host_workflow():
    from harness.host import workflow as hw

    cid_task = {"title": "T", "goal": "G", "kill_criteria": ["k"]}
    plan = [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build", "does": "build",
             "uses": []},
            {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "scan", "uses": [1]}]
    data = planner.plan_to_workflow(cid_task, plan)
    wf = hw.parse(data)
    assert data["format"] == "haskap-host/1" and wf.start == "s1-superpowers"
    assert wf.node("s2-gitleaks").inputs == ["s1-superpowers", "approve"]
    assert {e.to for e in wf.edges_from("approve")} == {"end", "s1-superpowers", "rejected"}
    revise = next(e for e in wf.edges_from("approve") if e.when == ["revise"])
    assert revise.max == planner.REVISIONS
    kept, sha, problems = planner.checked(data)
    assert problems == [] and kept["start"] == "s1-superpowers" and len(sha) == 64
    with pytest.raises(conversation.AgentError):
        planner.plan_to_workflow(cid_task, [])


def test_every_proposed_plan_comes_with_the_workflow_that_runs_it(tmp_path):
    cid, _op, made = _proposed(tmp_path)
    said = made[0].results[0]["content"][0]["text"]
    assert "with the workflow that runs its steps in order" in said
    v = planner.get(cid, root=tmp_path)
    assert v["workflow_from"] == "plan" and v["workflow_task_version"] == 1
    assert v["workflow"]["format"] == "haskap-host/1" and len(v["workflow_sha256"]) == 64
    entries = [n.get("entry") for n in v["workflow"]["nodes"] if n["type"] == "entry"]
    assert entries == ["superpowers", "gitleaks"]
    assert any(n["type"] == "check" for n in v["workflow"]["nodes"])
    assert any(n["type"] == "person" for n in v["workflow"]["nodes"])


def test_haskap_makes_its_own_workflow_checked_against_the_catalog_and_its_plan(tmp_path):
    good = {"format": "haskap-host/1", "name": "Build and scan until clean",
            "start": "build",
            "nodes": [{"type": "entry", "id": "build", "entry": "superpowers",
                       "entry_point": "plan-and-build", "task": "build it"},
                      {"type": "entry", "id": "scan", "entry": "gitleaks", "entry_point": "scan",
                       "inputs": ["build"], "check": {"of": ["build"], "fail_at": "error"}},
                      {"type": "check", "id": "check", "of": ["build"]},
                      {"type": "person", "id": "approve", "question": "Ship it?",
                       "of": ["build"]}],
            "edges": [{"from": "build", "to": "scan", "when": ["completed"]},
                      {"from": "scan", "to": "check", "when": ["passed"]},
                      {"from": "scan", "to": "build", "when": ["failed"], "max": 2},
                      {"from": "check", "to": "approve", "when": ["passed"]},
                      {"from": "approve", "to": "end", "when": ["accept"]}]}
    bad = json.loads(json.dumps(good))
    bad["nodes"][0]["entry"] = "made-up"
    unbounded = json.loads(json.dumps(good))
    unbounded["edges"][2].pop("max")
    outside = json.loads(json.dumps(good))
    outside["nodes"].append({"type": "agent", "id": "review", "agent": "codex",
                             "task": "review"})
    outside["edges"][3] = {"from": "check", "to": "review", "when": ["passed"]}
    outside["edges"].append({"from": "review", "to": "approve"})
    op, made = opener([[("call", "propose_workflow", {"workflow": good}),
                        ("call", "propose_task", TASK),
                        ("call", "propose_workflow", {"workflow": bad}),
                        ("call", "propose_workflow", {"workflow": unbounded}),
                        ("call", "propose_workflow", {"workflow": outside}),
                        ("call", "propose_workflow", {"workflow": json.dumps(good),
                                                      "notes": "Scan until clean."}),
                        ("text", "Proposed.")],
                       [("call", "propose_task", TASK), ("text", "Revised.")]])
    view = planner.start("Fix my login bug, no secrets", CLAUDE, root=tmp_path, opener=op)
    r = made[0].results
    assert _error(r[0])[0] and "propose the task and its plan first" in _error(r[0])[1]   # no plan yet
    assert _error(r[2])[0] and "made-up" in _error(r[2])[1]
    assert _error(r[3])[0]                                              # an unbounded loop
    refused, why = _error(r[4])
    assert refused and "codex" in why and "no step of the plan" in why
    assert not _error(r[5])[0]
    assert view["workflow_from"] == "haskap" and view["workflow_notes"] == "Scan until clean."
    assert view["workflow"]["start"] == "build" and view["workflow_task_version"] == 1
    assert len(view["workflow_sha256"]) == 64
    # A new version of the plan replaces it with the plan's own workflow, and says so.
    conv = planner.Planner(view, tmp_path)
    assert "your_workflow" in conv.holding()
    view = planner.say(view["id"], "Change the plan", root=tmp_path, opener=op)
    assert "replaced" in made[-1].results[-1]["content"][0]["text"]
    assert view["workflow_from"] == "plan" and view["workflow_task_version"] == 2


# ----------------------------------------------------------------- making an agent

AGENT = {"name": "Changelog writer", "description": "Writes the changelog.",
         "purpose": "Reads the commits since the last release and writes the changelog entry.",
         "instructions": "Group changes by kind.", "capabilities": ["read_files", "git_history"]}


# A conversation started from New agent tells Haskap first that the person wants an agent;
# propose_agent is checked as a new agent is (a tool that is none, a name that is too short)
# and nothing is saved until the person saves it, once, the version they read; then it is one
# of their agents and the conversation says so.
def test_haskap_proposes_an_agent_and_the_person_saves_it(tmp_path):
    from harness.catalog import custom

    bad = {**AGENT, "name": "x", "capabilities": ["read_files", "fly"]}
    op, made = opener([[("call", "propose_agent", bad), ("call", "propose_agent", AGENT),
                        ("text", "Here it is.")]])
    conv = planner.create("An agent that writes our changelog", CLAUDE, root=tmp_path,
                          intent="agent")
    v = planner.first_turn(conv, op)
    first = made[0].texts[0]
    assert first.startswith("[Guide: agents.") and planner.INTENTS["agent"] in first and "changelog" in first
    refused, why = _error(made[0].results[0])
    assert refused and "name" in why and "capabilities" in why
    assert not _error(made[0].results[1])[0]
    assert v["intent"] == "agent" and v["agent"]["version"] == 1 and v["agent"]["saved"] is None
    assert [t["label"] for t in v["agent"]["tools"]] == ["Read files", "Read git history"]
    assert custom.listing()["agents"] == {}, "nothing is saved before the person saves it"
    with pytest.raises(conversation.AgentError, match="changed"):
        planner.save_agent(v["id"], 2, root=tmp_path)
    v = planner.save_agent(v["id"], 1, root=tmp_path)
    [kept] = custom.listing()["agents"].values()
    assert (kept.name, kept.purpose, kept.capabilities) == (
        AGENT["name"], AGENT["purpose"], ("read_files", "git_history"))
    assert v["agent"]["saved"]["id"] == kept.id and "Saved Changelog writer" in v["messages"][-1]["text"]
    with pytest.raises(conversation.AgentError, match="already saved"):
        planner.save_agent(v["id"], 1, root=tmp_path)
    # After a save Haskap only confirms (its own line, above); it is told once, on its next turn,
    # that the agent was saved, and suggests a next step only toward what the person said.
    assert planner.AFTER_SAVE in planner.INTENTS["agent"]
    assert planner.AFTER_SAVE in planner.INTENTS["edit_agent"]
    assert "Never offer a list or buttons" in planner.AFTER_SAVE
    made[0].turns += [[("text", "Glad it helps.")], [("text", "Sure.")]]
    planner.say(v["id"], "Thanks", root=tmp_path, opener=op)
    assert "[System] The person saved the agent you proposed, Changelog writer (version 1)." \
        in made[0].texts[-1]
    planner.say(v["id"], "And then?", root=tmp_path, opener=op)
    assert "The person saved the agent" not in made[0].texts[-1]
    # (New workflow is something a conversation starts for: tests/haskap_agents/test_opening.py.)
    with pytest.raises(conversation.AgentError):
        planner.create("x", CLAUDE, root=tmp_path, intent="designer")


def test_connected_plans_are_hosted_on_their_own_route(monkeypatch):
    from types import SimpleNamespace

    from harness.providers import accounts, availability

    routes = {"claude-code": SimpleNamespace(ok=True), "chatgpt": SimpleNamespace(ok=True),
              "kimi-code": SimpleNamespace(ok=False)}
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: routes)
    monkeypatch.setattr(availability, "connection_status",
                        lambda r: {"available": r.ok})
    monkeypatch.setattr(availability, "route_models",
                        lambda r: {"chatgpt": ["openai/gpt-6-luna"],
                                   "claude-code": ["claude-code/claude-sonnet-5"]}.get(r, []))
    assert hosting.connected_refs(CLAUDE) == [CLAUDE, CHATGPT]
    assert hosting.choose_guest(CLAUDE)["connection"] == CHATGPT


# Kimi Code's sessions name the model as its runtime lists it ("kimi-code/..."), and run on
# its sign-in only: on a membership key Haskap's agents cannot be hosted (today's planner
# answers there).
def test_kimi_code_sessions_keep_the_model_prefix_and_need_the_sign_in(monkeypatch):
    seen: dict = {}

    def op(**kw):
        seen.update(kw)
        return object(), {}

    monkeypatch.setattr(hosting, "_kimi_via", lambda: "signin")
    assert hosting.refusal("kimi-code/kimi-for-coding") == ""
    hosting.open_session("kimi-code/kimi-for-coding", "x", None, op)
    assert seen["model"] == "kimi-code/kimi-for-coding"
    hosting.open_session(CHATGPT, "x", None, op)
    assert seen["model"] == "gpt-6-luna"
    monkeypatch.setattr(hosting, "_kimi_via", lambda: "key")
    assert "membership key" in hosting.refusal("kimi-code/kimi-for-coding")


def test_a_first_message_that_mentions_an_agent_brings_it_in(tmp_path, monkeypatch):
    from harness.haskap_agents import spread

    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    monkeypatch.setattr(spread, "default_options", lambda rts=None: [])
    op, made = opener([[("text", "general answer")], [("text", "noted")]],
                      [[("call", "give_verdict", {
                          "verdict": "concerns", "summary": "Contrast."}),
                        ("text", "contrast")]])
    conv = planner.create("@critic biggest risk of a dark mode toggle?", CLAUDE, root=tmp_path)
    view = groupchat.first_mentions(conv.id, planner.first_turn(conv, op), root=tmp_path,
                                    opener=op)
    assert [g["id"] for g in view["guests"]] == ["critic"]
    assert view["cards"][0]["verdict"] == "concerns"
    # The person's message is kept once, and the Critic read the request and Haskap's answer.
    people = [m for m in view["messages"] if m["who"] == "person"]
    assert len(people) == 1
    assert "general answer" in made[1].texts[0]


def test_a_first_message_without_a_mention_is_left_as_it_is(tmp_path):
    op, _ = opener([[("text", "hi")]])
    conv = planner.create("make a snake game", CLAUDE, root=tmp_path)
    v = planner.first_turn(conv, op)
    assert groupchat.first_mentions(conv.id, v, root=tmp_path, opener=op) is v


# Mix (a model question's value "mix"): offered with more than one model connected and refused
# with one, since there is nothing to mix; chosen, the run has no single model and each step that
# calls a model must name its own, while a step that calls none needs none.
MIX_SURVEY = {"questions": [{"question": "Which model?", "sets": "model", "options": [
    {"label": "Mix", "detail": "Haskap picks each step's model", "value": "mix"},
    {"label": "Claude Haiku 5.5", "value": CLAUDE}]}]}


@pytest.mark.parametrize("offered,asked", [([CLAUDE, CHATGPT], True), ([CLAUDE], False)])
def test_mix_is_offered_only_with_more_than_one_model(tmp_path, monkeypatch, offered, asked):
    monkeypatch.setattr(hosting, "offered_refs", lambda: offered)
    op, made = opener([[("call", "ask_questions", MIX_SURVEY), ("text", "A question first.")]])
    planner.start("Write a CLI", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad is not asked, why
    if not asked:
        assert "with more than one model connected" in why


def test_mix_leaves_each_step_its_own_model():
    setup = {"model": CLAUDE}
    planner._set(setup, "model", "mix", "Which model?", "Mix")
    assert setup.get("model_mix") and "model" not in setup and setup["words"]["model"] == "Mix"
    steps = [{"n": 1, "entry": "superpowers"}, {"n": 2, "entry": "gitleaks"}]
    why = planner.mix_problems(setup, steps, connected=[CLAUDE, CHATGPT])
    assert len(why) == 1 and why[0].startswith("step 1: the person chose Mix"), why
    assert planner.mix_problems(setup, [{**steps[0], "model": CHATGPT}, steps[1]],
                                connected=[CLAUDE, CHATGPT]) == []
    # A model chosen afterwards is the run's again.
    planner._set(setup, "model", CHATGPT, "Which model?", "GPT-6 Luna")
    assert setup["model"] == CHATGPT and "model_mix" not in setup
    assert planner.mix_problems(setup, steps, connected=[CLAUDE, CHATGPT]) == []
