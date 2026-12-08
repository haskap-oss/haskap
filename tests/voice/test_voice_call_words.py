# tests/voice/test_voice_call_words.py
# Purpose: Checks a voice call in the person's language (harness.voice.call_actions, harness.voice.call): the yes or no to "… Shall I?" heard in each of the call's languages (de, es, fr, pt, hi, ja, ko, zh, and English as before), only a whole clear yes a yes (anything mixed or unknown is unclear and asked again); the most common commands read strictly in each language (approve, go on, fix, merge, stop or pause the run), a question or a longer sentence never one; and what the call says (the sentence before an action, "Shall I?", asking again, what was done, the line when nothing was done) in the language chosen, from its server catalogue, while Haskap's model is given the English.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: a temporary server
#   catalogue (harness.ui.words.SERVER), tests/voice/test_voice_call's speech engine and fake
#   host sessions, and a run's view and routes replaced by hand; no model is called.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.haskap_agents import planner
from harness.runtime import language
from harness.ui import host_runs, words
from harness.voice import call, call_actions
from tests.voice.test_voice_call import FakeEngine, _conversation

# Clear answers in each language the call speaks: (yes, no).
ANSWERS = {
    "en": (["Yes.", "Yes, go ahead.", "sure Haskap", "Okay, do it."],
           ["No thanks.", "stop", "Not now.", "Don't."]),
    "de": (["Ja.", "Ja, bitte!", "Jawohl.", "Mach das.", "Klar, mach das."],
           ["Nein.", "Nein, danke.", "Nicht jetzt.", "Stopp!", "Lieber nicht."]),
    "fr": (["Oui.", "Vas-y !", "Oui, s’il vous plaît.", "D’accord.", "Bien sûr."],
           ["Non.", "Non merci.", "Pas maintenant.", "Attendez.", "Laisse tomber."]),
    "es": (["Sí.", "¡Claro que sí!", "Sí, por favor.", "Vale.", "Adelante."],
           ["No.", "No, gracias.", "Espera.", "Todavía no.", "Mejor no."]),
    "pt": (["Sim.", "Pode.", "Sim, pode fazer.", "Claro.", "Com certeza."],
           ["Não.", "Agora não.", "Não, obrigado.", "Espere.", "Melhor não."]),
    "ja": (["はい。", "はい、お願いします。", "はいお願いします", "うん。", "どうぞ。"],
           ["いいえ。", "やめて。", "ちょっと待って。", "まだ。", "ううん。"]),
    "ko": (["네.", "네, 좋아요.", "예.", "해 주세요.", "그렇게 해 주세요."],
           ["아니요.", "아니.", "하지 마세요.", "잠깐만요.", "취소."]),
    "zh": (["是的。", "好的，可以。", "好的好的", "可以", "没问题。"],
           ["不。", "不要。", "取消", "不可以", "等一下。"]),
    "hi": (["हाँ।", "जी हाँ", "हां जी", "ठीक है", "बिलकुल"],
           ["नहीं।", "जी नहीं", "रुको", "अभी नहीं", "बिलकुल नहीं"]),
}
# Answers that are not a clear yes or no: a yes and a no together, a yes with more to it, a
#   question (a yes asked back, "はい？", is "pardon?"), a word that can mean either ("いいです",
#   "괜찮아요", "c'est bon"), or nothing.
UNCLEAR = ["maybe", "yes but wait", "", "Ja, aber warte.", "Ja nicht", "Oui, mais non.",
           "c'est bon", "Merci.", "sí no", "Sim, mas espera.", "pode ser", "はい、でも待って",
           "いいです", "大丈夫です", "네 아니요", "괜찮아요", "좋아해", "是不是", "好不好",
           "可以吗？", "行吗", "हाँ नहीं", "जी?", "ja?nein", "oui non oui", "Yes?", "はい？",
           "Sí?", "네?"]


@pytest.mark.parametrize("code", sorted(ANSWERS))
def test_a_clear_yes_and_a_clear_no_are_heard_in_each_language(code):
    yes, no = ANSWERS[code]
    assert [call_actions.answer(w) for w in yes] == ["yes"] * len(yes), yes
    assert [call_actions.answer(w) for w in no] == ["no"] * len(no), no


def test_anything_mixed_or_unknown_is_unclear_never_a_yes():
    assert {w: call_actions.answer(w) for w in UNCLEAR} == {w: "" for w in UNCLEAR}


# The most common commands are read in each language, each as a whole short phrase; the ones
# the call's own sentences quote are among them. A question, a longer sentence or a yes is not.
@pytest.mark.parametrize(("said", "action"), [
    ("Genehmige es.", "approve"), ("Approuvez-le.", "approve"), ("Apruébalo.", "approve"),
    ("Aprove.", "approve"), ("承認して", "approve"), ("승인해 줘", "approve"), ("批准", "approve"),
    ("स्वीकृत करें", "approve"),
    ("Mach weiter.", "go_on"), ("Continuez.", "go_on"), ("Sigue.", "go_on"),
    ("Continua.", "go_on"), ("続けて", "go_on"), ("계속해", "go_on"), ("继续吧", "go_on"),
    ("जारी रखें", "go_on"),
    ("Behebe es.", "fix"), ("Corrigez.", "fix"), ("Corrígelo.", "fix"), ("Corrija.", "fix"),
    ("修正して", "fix"), ("고쳐 줘", "fix"), ("修复", "fix"), ("ठीक करें", "fix"),
    ("Mergen, bitte.", "merge"), ("Fusionnez la pull request.", "merge"), ("Fusiónala.", "merge"),
    ("Mescle.", "merge"), ("マージしてください", "merge"), ("병합해 주세요", "merge"),
    ("合并吧", "merge"), ("मर्ज करें", "merge"),
    ("Stopp den Lauf.", "stop_run"), ("Arrêtez l’exécution.", "stop_run"),
    ("Detén la ejecución.", "stop_run"), ("Pare a execução.", "stop_run"),
    ("実行を停止して", "stop_run"), ("실행 중지", "stop_run"), ("停止运行", "stop_run"),
    ("रन रोको", "stop_run"),
    ("Pausiere den Lauf.", "pause_run"), ("Mettez l’exécution en pause.", "pause_run"),
    ("Pausa la ejecución.", "pause_run"), ("Pause a execução.", "pause_run"),
    ("実行を一時停止して", "pause_run"), ("실행 일시 중지", "pause_run"), ("暂停运行", "pause_run"),
    ("रन पॉज़ करें", "pause_run"),
])
def test_the_common_commands_are_read_in_each_language(said, action):
    got = call_actions.parse(said)
    assert got is not None and got["action"] == action, (said, got)
    assert got.get("soft", False) is (action == "go_on")


def test_a_question_or_a_longer_sentence_in_another_language_is_no_command():
    for said in ("Wie merge ich das?", "Ich glaube, wir sollten das genehmigen.", "ja",
                 "Pourquoi fusionner ?", "¿Puedo aprobarlo más tarde?", "Não pare a execução.",
                 "承認してもいいですか", "병합하면 어떻게 돼요?", "为什么要合并", "मर्ज क्यों करें",
                 "Stopp", "暂停一下我想想"):
        assert call_actions.parse(said) is None, said


# ---------------------------------------------------------------- what the call says

@pytest.fixture
def chosen(tmp_path, monkeypatch):
    from harness.runtime import private_json

    folder = tmp_path / "words"
    folder.mkdir()
    monkeypatch.setattr(words, "SERVER", folder)
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(language, "_browser", "")
    words._SERVER_CACHE.clear()

    def choose(code: str, catalogue: dict) -> None:
        (folder / f"{code}.json").write_text(json.dumps(catalogue, ensure_ascii=False),
                                             encoding="utf-8")
        words._SERVER_CACHE.clear()
        language.save(code)

    yield choose
    words._SERVER_CACHE.clear()


GERMAN = {
    "I'll pause “{title}” when the step running now ends.":
        "Ich pausiere „{title}“, wenn der laufende Schritt endet.",
    "pause “{title}” when the step running now ends{#what Haskap would do}":
        "„{title}“ pausieren, wenn der laufende Schritt endet",
    "Shall I?": "Soll ich?",
    "Sorry, I didn't catch a yes or a no.":
        "Entschuldige, ich habe kein Ja oder Nein verstanden.",
    "Done. {words}": "Erledigt. {words}",
    "It pauses when the step running now ends.": "Er pausiert, wenn der laufende Schritt endet.",
    "Okay, I won't.": "Okay, dann nicht.",
    "Nothing was done. Haskap didn't {what}.": "Es wurde nichts getan. Nicht erledigt: {what}.",
    "The run isn't running now, so there's nothing to stop.":
        "Der Lauf läuft gerade nicht, also gibt es nichts zu stoppen.",
}


# Returns: a call on a conversation whose run (its view replaced: running, "Fix login") records
#   each pause it is asked for in got.
def _running(tmp_path, monkeypatch, got, *scripts):
    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {
        "run_id": r, "state": "running", "can": {"pause": True}, "plan": {"title": "Fix login"}}))
    monkeypatch.setattr(host_runs, "pause", lambda st, r: (got.append(r), (202, {"ok": True}))[1])
    cid, op, _made = _conversation(tmp_path, *scripts)
    planner.record_run(cid, {"run_id": "host-w1", "at": 1.0, "task_version": 1}, root=tmp_path)
    return call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op),
                      state=SimpleNamespace(host_runs_root=tmp_path / "runs"))


def _said(c):
    return [m["text"] for m in c.agents.conv(c.cid).doc["messages"]
            if m["who"] == "planner" and m.get("spoken")]


# With German chosen: the command in German is said back in German with "Soll ich?", the tile's
# few words too; an unclear answer is asked again in German; "Ja, bitte" pauses it and what was
# done is said in German. Haskap's model is given the sentence in English.
def test_the_call_says_its_sentences_in_the_language_chosen(tmp_path, monkeypatch, chosen):
    chosen("de", GERMAN)
    got = []
    c = _running(tmp_path, monkeypatch, got)
    c.route("Pausiere den Lauf.", spoken=True)
    ask = "Ich pausiere „Fix login“, wenn der laufende Schritt endet. Soll ich?"
    assert _said(c) == [ask] and got == []
    confirm = c.view()["call"]["confirm"]
    assert confirm["text"] == ask
    assert confirm["what"] == "„Fix login“ pausieren, wenn der laufende Schritt endet"
    assert call_actions.plan(c, {"action": "pause_run"})["en"] == (
        "I'll pause “Fix login” when the step running now ends. Shall I?")
    c.route("Vielleicht.", spoken=True)
    assert _said(c)[-1] == "Entschuldige, ich habe kein Ja oder Nein verstanden. " + ask
    c.route("Ja, bitte.", spoken=True)
    assert got == ["host-w1"] and c.pending is None
    assert _said(c)[-1] == "Erledigt. Er pausiert, wenn der laufende Schritt endet."
    # A no, in German, leaves it.
    c.route("Pausiere den Lauf.", spoken=True)
    c.route("Nein, danke.", spoken=True)
    assert _said(c)[-1] == "Okay, dann nicht." and got == ["host-w1"]


# Moving on (a longer sentence that is no answer) drops it: the line says, in German, what was
# not done; the sentence goes on to Haskap's turn.
def test_what_was_not_done_is_shown_in_the_language_chosen(tmp_path, monkeypatch, chosen):
    chosen("de", GERMAN)
    got = []
    c = _running(tmp_path, monkeypatch, got, [[("text", "Gern erkläre ich es.")]])
    c.route("Pausiere den Lauf.", spoken=True)
    c.route("Erkläre mir bitte zuerst genau, was dieser Schritt eigentlich gerade alles macht",
            spoken=True)
    notices = [e["text"] for e in c.events if e["type"] == "notice"]
    assert notices[-1] == ("Es wurde nichts getan. Nicht erledigt: „Fix login“ pausieren, wenn "
                           "der laufende Schritt endet.")
    assert got == [] and _said(c)[-1] == "Gern erkläre ich es."


# In Japanese, "Shall I?" follows the sentence with no space; in English all is as written.
def test_japanese_joins_its_sentences_and_english_is_as_written(tmp_path, monkeypatch, chosen):
    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {
        "run_id": r, "state": "ended", "can": {}, "finish": {"stage": "ready",
                                                            "pr": {"number": 12}}}))
    cid, op, _made = _conversation(tmp_path)
    planner.record_run(cid, {"run_id": "host-w2", "at": 1.0, "task_version": 1}, root=tmp_path)
    c = call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op),
                   state=SimpleNamespace(host_runs_root=tmp_path / "runs"))
    english = call_actions.plan(c, {"action": "merge"})
    assert english["say"] == english["en"] == "I'll merge pull request #12. Shall I?"
    assert english["what"] == "Merge pull request #12"
    assert english["undone"] == "Nothing was done. Haskap didn't merge pull request #12."
    chosen("ja", {"I'll merge pull request #{number}.": "プルリクエスト #{number} をマージします。",
                  "merge pull request #{number}{#what Haskap would do}":
                      "プルリクエスト #{number} をマージ",
                  "Shall I?": "よろしいですか？"})
    got = call_actions.plan(c, {"action": "merge"})
    assert got["say"] == "プルリクエスト #12 をマージします。よろしいですか？"
    assert got["what"] == "プルリクエスト #12 をマージ"
    assert got["en"] == "I'll merge pull request #12. Shall I?"
    # An answer in Japanese answers it.
    assert call_actions.answer("はい、お願いします。") == "yes"


# A sentence that says why not is in the language chosen too, and English for the model.
def test_why_not_is_said_in_the_language_chosen(tmp_path, monkeypatch, chosen):
    chosen("de", GERMAN)
    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {"run_id": r, "state": "ended",
                                                                "can": {}}))
    cid, op, _made = _conversation(tmp_path)
    planner.record_run(cid, {"run_id": "host-w3", "at": 1.0, "task_version": 1}, root=tmp_path)
    c = call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op),
                   state=SimpleNamespace(host_runs_root=tmp_path / "runs"))
    c.route("Stopp den Lauf.", spoken=True)
    assert _said(c) == ["Der Lauf läuft gerade nicht, also gibt es nichts zu stoppen."]
    assert call_actions.plan(c, {"action": "stop_run"})["en"] == (
        "The run isn't running now, so there's nothing to stop.")
    assert c.pending is None
