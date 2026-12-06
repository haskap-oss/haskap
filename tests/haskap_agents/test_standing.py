# tests/haskap_agents/test_standing.py
# Purpose: Checks the person's standing requests (harness.haskap_agents.standing) offline, on
#   the memory stand-in for the plan's own client: the classifier picks the sentences that may
#   be standing requests and leaves out the ones that are not; Haskap's turn is told about them
#   and confirms one with remember_request, which keeps only the person's own words, dated as
#   their message; the ledger lists it at the top of every turn; a plan step that follows it
#   records what was asked and when, with nothing said about it in the chat; "stop doing X" and
#   "forget that" end one by plain text, forget_request by its id; all of it in the person's
#   language too (German, Chinese, Japanese, Korean, French, Hindi).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.haskap_agents import ledger, planner, standing
from tests.support.memory_standin import MemoryStandin

CLAUDE = "claude-code/claude-haiku-5-5"
ASK = "Always explain each step in plain words."
PLAN = {"title": "Fix the login bug", "goal": "Users can log in again",
        "kill_criteria": ["the fix needs a schema change"],
        "plan": [{"entry": "superpowers", "does": "plan and build the fix", "standing": ["r1"]},
                 {"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets",
                  "uses": [1]}]}


@pytest.fixture
def installed(monkeypatch):
    from harness.entries import install

    # (Whether an entry is installed here is not what these tests are about.)
    monkeypatch.setattr(install, "installed", lambda e: Path("/installed"))


@pytest.mark.parametrize("text,found", [
    ("Always run the tests on PC 2.", ["Always run the tests on PC 2."]),
    ("Fix the bug. From now on, write in British English!",
     ["From now on, write in British English!"]),
    ("Never use paid models; thanks", ["Never use paid models;"]),
    ("Every time you plan, add a review step", ["Every time you plan, add a review step"]),
    ("By default put builds on the lab box", ["By default put builds on the lab box"]),
    ("I have always liked Go.", []), ("It was never been easier", []),
    ("I've never used Docker before.", []), ("Never mind, that is fine.", []),
    ("Fix the login bug please", []), ("It almost always fails on Mondays", []),
])
def test_the_classifier_picks_what_may_be_a_standing_request(text, found):
    assert standing.detect(text) == found


ACTIVE = [{"id": "r1", "text": "Always run the tests on PC 2", "kept": 10.0},
          {"id": "r2", "text": "Never use paid models", "kept": 20.0}]


@pytest.mark.parametrize("text,want", [
    ("stop running the tests on PC 2", ("r1", True)),
    ("please forget that", ("r2", True)),               # the one just kept
    # "Don't X any more" ends "always X", but agrees with "never X".
    ("don't use paid models any more", (None, True)),
    ("no longer run the tests on PC 2", ("r1", True)),
    ("forget about paid models", ("r2", True)),
    ("cancel the run", (None, True)),                   # one shared word is not enough
    ("don't forget to add tests", (None, False)),
    ("Fix the login bug", (None, False)),
])
def test_plain_words_end_the_request_they_plainly_mean(text, want):
    assert standing.forget_match(text, ACTIVE, since=15.0) == want


# The person writes in their language: the cue words and their exceptions are read in it.
@pytest.mark.parametrize("text,found", [
    ("Fix den Fehler. Führe die Tests immer auf PC 2 aus.", ["Führe die Tests immer auf PC 2 aus."]),
    ("修复这个错误。以后总是在PC 2上运行测试。", ["以后总是在PC 2上运行测试。"]),
    ("常にPC 2でテストを実行して", ["常にPC 2でテストを実行して"]),
    ("항상 PC 2에서 테스트를 실행해 주세요", ["항상 PC 2에서 테스트를 실행해 주세요"]),
    ("Ne jamais utiliser de modèles payants.", ["Ne jamais utiliser de modèles payants."]),
    ("हमेशा PC 2 पर टेस्ट चलाओ।", ["हमेशा PC 2 पर टेस्ट चलाओ।"]),
    ("Das hat noch nie funktioniert.", []), ("Die Linie ist rot.", []),
    ("修复登录错误", []), ("这个测试并不总是失败。", []), ("Corrige el error de inicio de sesión", []),
])
def test_the_classifier_reads_the_persons_language(text, found):
    assert standing.detect(text) == found


ACTIVE_DE = [{"id": "r1", "text": "Führe die Tests immer auf PC 2 aus", "kept": 10.0},
             {"id": "r2", "text": "Nutze niemals bezahlte Modelle", "kept": 20.0}]
ACTIVE_ZH = [{"id": "r1", "text": "总是在PC 2上运行测试", "kept": 10.0},
             {"id": "r2", "text": "永远不要使用付费模型", "kept": 20.0}]


@pytest.mark.parametrize("active,text,want", [
    (ACTIVE_DE, "Hör auf, die Tests auf PC 2 auszuführen", ("r1", True)),
    (ACTIVE_DE, "Führe die Tests nicht mehr auf PC 2 aus", ("r1", True)),
    (ACTIVE_DE, "Bitte vergiss das!", ("r2", True)),
    (ACTIVE_DE, "Vergiss nicht, Tests hinzuzufügen", (None, False)),
    (ACTIVE_DE, "Behebe den Login-Fehler", (None, False)),
    (ACTIVE_ZH, "不要再在PC 2上运行测试", ("r1", True)),
    (ACTIVE_ZH, "忘了吧", ("r2", True)),
    # "Stop using paid models" agrees with "never use paid models": Haskap decides.
    (ACTIVE_ZH, "不要再使用付费模型", (None, True)),
    (ACTIVE_ZH, "别忘了加测试", (None, False)),
    (ACTIVE_ZH, "修复登录错误", (None, False)),
])
def test_plain_words_in_the_persons_language_end_the_request_they_mean(active, text, want):
    assert standing.forget_match(text, active, since=15.0) == want


def test_forget_that_ends_only_a_request_kept_since_the_persons_last_message():
    assert standing.forget_match("forget that", ACTIVE, since=25.0) == (None, True)


def test_a_standing_request_is_confirmed_kept_followed_and_ended(tmp_path, installed):
    st = MemoryStandin()
    # Turn 1: Haskap is told what the classifier noticed and confirms it in the person's words
    # (refused first for words that are not theirs).
    st.queue.append([("call", "remember_request", {"text": "Always explain every step"}),
                     ("call", "remember_request", {"text": ASK}), ("text", "Noted.")])
    v = planner.start("Fix my login bug. " + ASK, CLAUDE, root=tmp_path, opener=st.open)
    cid = v["id"]
    assert "[Haskap's code] The person's message may set a standing request: “" + ASK in \
        st.texts[0]
    assert st.results[0]["isError"] and "not the person's words" in \
        st.results[0]["content"][0]["text"]
    assert not st.results[1]["isError"]
    said = ledger.said(v["messages"][0]["at"])
    [r1] = ledger.standing(cid, root=tmp_path)
    assert (r1["id"], r1["text"], r1["said"], r1["by"]) == ("r1", ASK, said, "person")
    assert ledger.of(cid, root=tmp_path)["proposed"] == []   # cleared after the turn
    # Turn 2: the ledger leads the turn with it; Haskap plans, a step following it, and the
    # step records what was asked and when, with nothing added to the chat about it.
    st.queue.append([("call", "propose_task", PLAN), ("text", "Here is the plan.")])
    v = planner.say(cid, "Go ahead and plan it", root=tmp_path, opener=st.open)
    turn = st.texts[1]
    assert turn.startswith("[Ledger:") and f"r1 “{ASK}” (said {said})" in turn
    assert "follow them in every plan without saying so" in turn
    assert not st.results[2]["isError"], st.results[2]
    step = v["plan"][0]
    assert step["asked"] == [{"id": "r1", "text": ASK, "said": said}]
    assert step["asked_words"] == f"you asked on {said}"
    assert [m["text"] for m in v["messages"]] == [
        "Fix my login bug. " + ASK, "Noted.", "Go ahead and plan it", "Here is the plan."]
    lstep = ledger.of(cid, root=tmp_path)["plan"]["steps"][0]
    assert lstep["why"]["machine"] == f"you asked on {said}: “{ASK}”"
    # A step naming a request that is not one is refused, with those in force.
    st.queue.append([("call", "propose_task", {**PLAN, "plan": [
        {"entry": "superpowers", "does": "x", "standing": ["r9"]}]}), ("text", "Fixed.")])
    planner.say(cid, "Try another plan", root=tmp_path, opener=st.open)
    assert st.results[3]["isError"] and "r9 is not a standing request in force (in force: r1)" \
        in st.results[3]["content"][0]["text"]
    # "Stop explaining each step in plain words": code ends it before the turn, and says so to
    # Haskap only.
    planner.say(cid, "Stop explaining each step in plain words", root=tmp_path, opener=st.open)
    assert ledger.standing(cid, root=tmp_path) == []
    assert "Haskap's code ended standing request r1" in st.texts[-1]
    # forget_request by id; and "forget that" right after one was kept.
    st.queue.append([("call", "remember_request", {"text": "never use paid models"}),
                     ("text", "Noted.")])
    planner.say(cid, "Never use paid models.", root=tmp_path, opener=st.open)
    assert [r["id"] for r in ledger.standing(cid, root=tmp_path)] == ["r2"]
    planner.say(cid, "Forget that.", root=tmp_path, opener=st.open)
    assert ledger.standing(cid, root=tmp_path) == []
    st.queue.append([("call", "remember_request", {"text": "always use the lab box"}),
                     ("text", "Noted.")])
    planner.say(cid, "From now on, always use the lab box.", root=tmp_path, opener=st.open)
    st.queue.append([("call", "forget_request", {"id": "r3"}), ("call", "forget_request",
                                                                {"id": "r3"}),
                     ("text", "Done.")])
    planner.say(cid, "Hmm, I changed my mind about where things run", root=tmp_path,
                opener=st.open)
    assert not st.results[-2]["isError"] and st.results[-1]["isError"]
    assert ledger.standing(cid, root=tmp_path) == []
    assert [r["status"] for r in ledger.of(cid, root=tmp_path)["standing"]] == ["forgotten"] * 3


def test_a_decision_made_in_the_chat_is_kept_in_the_persons_words(tmp_path):
    st = MemoryStandin()
    st.queue.append([("call", "remember_request", {"text": "streaming stays off",
                                                   "kind": "decision"}), ("text", "Noted.")])
    v = planner.start("Let us keep it simple: streaming stays off.", CLAUDE, root=tmp_path,
                      opener=st.open)
    d = ledger.of(v["id"], root=tmp_path)["decisions"][-1]
    assert (d["text"], d["source"], d["said"]) == ("streaming stays off", "chat",
                                                   ledger.said(v["messages"][0]["at"]))
