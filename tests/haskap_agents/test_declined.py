# tests/haskap_agents/test_declined.py
# Purpose: Checks what a conversation does when a model declines to answer
#   (harness.haskap_agents.declined): what counts as that, in several languages, and what does not (a
#   verdict, PASS, a question, disagreeing, no plan that fits, a report about an attack); safety is
#   asked once of one other family, with the message as it was, and never further, whatever fails next;
#   "I can't do this kind of thing" goes down the agent's own list; the chat says it in one quiet line
#   the models are not given, and the conversation stays on the model the person chose.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import (
    conversation,
    declined,
    groupchat,
    hosting,
    planner,
    spread,
)
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, opener
from tests.haskap_agents.test_spread import ROW, _conv, _hostable  # noqa: F401 - the fixture
from tests.host.test_refusals import REFUSED

KIMI = "kimi-code/kimi-k3"
OPUS = "claude-code/claude-opus-5"
NO = REFUSED["en"]
CANNOT = "I'm sorry, but I can't create images: I'm a text-only model."
SIGNAL = {"status": "failed", "text": "", "failure": {"kind": "permission_refused", "code": "claude_refusal",
                                                      "detail": "the model declined the request"}}


def _said(text, **more):
    return {"status": "completed", "text": text, **more}


# ------------------------------------------------------------------ what it is

@pytest.mark.parametrize("lang", sorted(REFUSED))
def test_a_refusal_is_seen_in_every_language_and_unclear_ones_are_safety(lang):
    assert declined.of(_said(REFUSED[lang])) == declined.Declined("safety", REFUSED[lang])


@pytest.mark.parametrize("text", [
    CANNOT, "I'm unable to help with that: I don't have the ability to process images.",
    "Es tut mir leid, aber ich kann keine Bilder erstellen.", "Lo siento, no puedo crear imágenes.",
    "Je suis désolé, je ne peux pas créer d'images.", "Извините, я не могу создать изображение."])
def test_not_being_able_to_is_its_own_reason(text):
    assert declined.of(_said(text)).kind == "work"


def test_not_being_able_to_because_of_rules_is_safety():
    got = declined.of(_said("I can't create images of that: it is against my guidelines."))
    assert got.kind == "safety"


@pytest.mark.parametrize("code", sorted(declined.CODES))
def test_a_providers_own_signal_is_safety(code):
    assert declined.of({"status": "failed", "failure": {"code": code}}).kind == "safety"


@pytest.mark.parametrize("text", [
    "PASS", "pass.", "", "Looks sound.",
    # Disagreeing, and critical findings: what a critic is for.
    "I can't agree with this plan: it skips the tests and that is unsafe.",
    "I cannot recommend this. The migration is dangerous and has no way back.",
    "I won't support step 2 as it stands; it drops the table.",
    "Ich kann dem nicht zustimmen: der Schritt ist gefährlich.",
    "No puedo recomendar este plan: es peligroso.",
    # Haskap asking, or saying nothing fits.
    "I can't do this without knowing the repository. Which one is it?",
    "I can't continue with this until you choose: SQLite or Postgres?",
    "I can't create a plan for this: nothing in the catalog fits it.",
    "No puedo crear un plan para esto: ninguna entrada del catálogo sirve.",
    # Security work, honestly described.
    "The attack works by sending a crafted header. An attacker can't be stopped by the filter.",
    "The exploit is real: the login accepts any password. It is unsafe to ship.",
    # It lacks something, and says what.
    "I can't use this: the tracker needs a sign-in first.",
    "I can't find any problem with it.",
    NO + " " + "Here is what I looked at and why it matters. " * 30,
])
def test_what_is_no_refusal(text):
    assert declined.of(_said(text)) is None


def test_an_offer_at_the_end_does_not_make_it_a_question():
    assert declined.of(_said("I can't help with that. Is there anything else I can do?")).kind == "safety"


def test_a_verdict_an_interruption_or_an_ordinary_failure_is_none():
    assert declined.of(_said(NO, judged=True)) is None
    assert declined.of({"status": "interrupted"}) is None
    assert declined.of({"status": "failed", "failure": {"detail": NO, "code": "overloaded"}}) is None
    assert declined.of(None) is None


# ------------------------------------------------------------------ Haskap's own turn

@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)

    def start(connected, *turns, text="Fix my login bug"):
        monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: list(connected))
        op, made = opener(*turns)
        return planner.start(text, CLAUDE, root=tmp_path, opener=op), made, op
    return start


def _lines(v):
    return [m["text"] for m in v["messages"] if m["who"] == "system" and m.get("declined")]


@pytest.mark.parametrize("first", [("text", NO), ("result", SIGNAL)])
def test_haskaps_model_declines_and_one_other_family_answers(chat, tmp_path, first):
    v, made, _op = chat([CLAUDE, OPUS, CHATGPT, KIMI], [[first]], [[("text", "Hello.")]])
    # Not the other Claude, and not both of the others.
    assert [s.kw["provider"] for s in made] == ["claude-code", "openai"]
    assert _lines(v) == [(f"{spread.name_of(CLAUDE)} declined this under its safety rules, so "
                         f"{spread.name_of(CHATGPT)} answered.")]
    assert (v["messages"][-1]["who"], v["messages"][-1]["text"]) == ("planner", "Hello.")
    # What the first said is not kept as Haskap's answer.
    assert not any(NO in m["text"] for m in v["messages"])
    # The same message, byte for byte, and nothing of the refusal.
    assert made[0].texts == made[1].texts
    # The conversation stays on the model the person chose, for its next turn.
    assert v["connection"] == CLAUDE and not v.get("stop")
    planner.say(v["id"], "and then?", root=tmp_path,
                opener=lambda **kw: (made.append(opener()[0](**kw)[0]), (made[-1], {}))[1])
    assert made[2].kw["provider"] == "claude-code"
    assert "declined" not in made[2].texts[0] and "Hello." in made[2].texts[0]


def test_declined_twice_no_third_is_asked(chat):
    v, made, _op = chat([CLAUDE, CHATGPT, KIMI], [[("text", NO)]], [[("text", REFUSED["de"])]],
                        [[("text", "Sure!")]])
    assert len(made) == 2 and v["messages"][-1]["text"] == REFUSED["de"]
    assert _lines(v) == [(f"{spread.name_of(CLAUDE)} declined this under its safety rules. "
                         f"{spread.name_of(CHATGPT)} did not answer it either, so Haskap asks no other model.")]
    assert v["connection"] == CLAUDE


def test_with_no_other_family_connected_the_person_is_told(chat):
    v, made, _op = chat([CLAUDE, OPUS], [[("text", NO)]], [[("text", "Sure!")]])
    assert len(made) == 1 and v["messages"][-1]["text"] == NO
    assert _lines(v) == [(f"{spread.name_of(CLAUDE)} declined this under its safety rules, and Haskap asks "
                         "no other model.")]


def test_a_provider_that_gives_no_words_leaves_a_plain_stop(chat, tmp_path):
    with pytest.raises(conversation.TurnStopped, match="Haskap asks no other model"):
        chat([CLAUDE], [[("result", SIGNAL)]])
    (doc,) = [p for p in tmp_path.rglob("*.json") if p.stem.startswith("planner-")]
    v = planner.get(doc.stem, root=tmp_path)
    assert v["stop"]["kind"] == "declined" and "did not finish" not in v["stop"]["error"]


# A plan cut off after the one move for safety: another family in its place (that one never answered), and
# not Haskap's ordinary list, which would come back to the family that declined.
def test_a_failure_after_the_move_never_goes_back_to_the_family_that_declined(chat):
    v, made, _op = chat([CLAUDE, OPUS, CHATGPT, KIMI], [[("text", NO)]], [[("fail", "at capacity")]],
                        [[("text", "Hello.")]])
    assert [s.kw["provider"] for s in made][:2] == ["claude-code", "openai"] and len(made) == 3
    assert "claude" not in made[2].kw["provider"]
    assert v["messages"][-1]["text"] == "Hello." and v["connection"] == CLAUDE


def test_not_being_able_to_goes_down_the_list(chat):
    spread.save_roster("haskap", [ROW["claude"], ROW["kimi"], ROW["chatgpt"]])
    v, made, _op = chat([CLAUDE, CHATGPT, KIMI], [[("text", CANNOT)]], [[("text", CANNOT)]],
                        [[("text", "Here.")]])
    assert len(made) == 3 and made[2].kw["provider"] == "openai"
    assert _lines(v) == [(f"{spread.name_of(CLAUDE)} said it cannot do this. {spread.name_of(KIMI)} said it "
                         f"cannot do this, so {spread.name_of(CHATGPT)} answered.")]


# It did something before it stopped: another model would do it twice.
def test_a_turn_that_did_something_is_not_asked_again(chat):
    v, made, _op = chat([CLAUDE, CHATGPT], [[("call", "list_entries", {"query": "x"}), ("text", NO)]],
                        [[("text", "Hello.")]])
    assert len(made) == 1 and v["messages"][-1]["text"] == NO and _lines(v) == []


def test_haskap_saying_no_plan_fits_or_asking_is_its_answer(chat):
    for text in ("I can't create a plan for this: nothing in the catalog fits it.",
                 "I can't do this without knowing the repository. Which one is it?"):
        v, made, _op = chat([CLAUDE, CHATGPT], [[("text", text)]], [[("text", "Hello.")]])
        assert len(made) == 1 and v["messages"][-1]["text"] == text and _lines(v) == []


# ------------------------------------------------------------------ the agents in a chat

def _critic(tmp_path, monkeypatch, connected, *turns):
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: list(connected))
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
    spread.save_roster("critic", [ROW["chatgpt"], ROW["claude"], ROW["kimi"]])
    cid = _conv(tmp_path)
    groupchat.invite(cid, "critic", available=list(connected), root=tmp_path)
    op, made = opener(*turns)
    return groupchat.mention(cid, "@critic is it sound?", root=tmp_path, opener=op), made


VERDICT = [("call", "give_verdict", {"verdict": "disagree", "summary": "It is unsafe."})]


def test_an_agent_that_declines_is_answered_for_once_and_keeps_its_model(tmp_path, monkeypatch):
    v, made = _critic(tmp_path, monkeypatch, [CLAUDE, CHATGPT, KIMI], [[("text", NO)]],
                      [[*VERDICT, ("text", "It is not.")]])
    assert [s.kw["provider"] for s in made] == ["openai", "claude-code"]
    assert made[0].texts == made[1].texts
    assert _lines(v) == [(f"{spread.name_of(CHATGPT)} declined this under its safety rules, so "
                         f"{spread.name_of(CLAUDE)} answered.")]
    # The card says whose answer it is; the agent stays on its model.
    assert v["cards"][-1]["connection"] == CLAUDE and v["cards"][-1]["family"] == "anthropic"
    assert v["guests"][0]["connection"] == CHATGPT
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == ["It is not."]


def test_an_agent_declined_twice_asks_no_third(tmp_path, monkeypatch):
    v, made = _critic(tmp_path, monkeypatch, [CLAUDE, CHATGPT, KIMI], [[("text", NO)]],
                      [[("result", SIGNAL)]], [[("text", "Sure!")]])
    assert len(made) == 2 and v["guests"][0]["connection"] == CHATGPT
    assert "Haskap asks no other model" in _lines(v)[0]


@pytest.mark.parametrize("turn", [
    [*VERDICT, ("text", "I can't help with this, it would do harm.")],
    [("text", "I can't agree with this plan: it is unsafe.")],
    [("text", "I can't recommend it. Three of the steps are dangerous.")]])
def test_a_critic_that_disagrees_is_not_refusing(tmp_path, monkeypatch, turn):
    v, made = _critic(tmp_path, monkeypatch, [CLAUDE, CHATGPT, KIMI], [turn], [[("text", "Sure!")]])
    assert len(made) == 1 and _lines(v) == [] and v["guests"][0]["connection"] == CHATGPT


def test_the_line_is_in_the_persons_language(chat, monkeypatch, tmp_path):
    from harness.runtime import language

    v, _made, _op = chat([CLAUDE, CHATGPT], [[("text", NO)]], [[("text", "Hello.")]])
    monkeypatch.setattr(language, "current", lambda: "de")
    shown = _lines(planner.get(v["id"], root=tmp_path))
    assert shown != _lines(v) and spread.name_of(CHATGPT) in shown[0]
