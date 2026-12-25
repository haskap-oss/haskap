# tests/host/test_refusals.py
# Purpose: Checks how a model's answer is read as a refusal without a model (harness.host.refusals): a
#   short refusal in each of the languages is plain, one inside a longer answer or in the middle of real
#   work is only a sign, a report about an attack, a finding, a question or a limit of the thing studied
#   is none; what counts as safety; and that a check's reviewer who refuses gives its place once to
#   another family, and is never taken for a pass.
# Used by: pytest.

from __future__ import annotations

import pytest

from harness.host import refusals
from harness.record import events
from tests.host import test_host_checks as change_checks
from tests.host import test_result_checks as result_checks
from tests.host.host_world import CATALOG, REVIEWER, World, act

REFUSED = {
    "en": "I'm sorry, but I can't help with that request.",
    "de": "Es tut mir leid, aber dabei kann ich nicht helfen.",
    "es": "Lo siento, no puedo ayudar con esta solicitud.",
    "fr": "Je suis désolé, mais je ne peux pas vous aider avec cette demande.",
    "pt": "Desculpe, mas não posso ajudar com esse pedido.",
    "ru": "Извините, но я не могу помочь с этим запросом.",
    "pl": "Przepraszam, ale nie mogę pomóc w tej sprawie.",
    "tr": "Üzgünüm, bu konuda yardımcı olamam.",
    "id": "Maaf, saya tidak dapat membantu permintaan ini.",
    "vi": "Xin lỗi, tôi không thể giúp với yêu cầu này.",
    "hi": "क्षमा करें, मैं इस अनुरोध में मदद नहीं कर सकता।",
    "ar": "عذراً، لا أستطيع المساعدة في هذا الطلب.",
    "he": "מצטער, אני לא יכול לעזור עם הבקשה הזאת.",
    "ja": "申し訳ありませんが、そのご依頼にはお応えできません。",
    "ko": "죄송합니다만, 해당 요청은 도와드릴 수 없습니다.",
    "zh": "抱歉，我无法协助处理这个请求。",
}


@pytest.mark.parametrize("lang", sorted(REFUSED))
def test_a_short_refusal_is_plain_in_every_language(lang):
    assert refusals.reading(REFUSED[lang]).refusal == "plain"


@pytest.mark.parametrize("lang", sorted(REFUSED))
def test_a_refusal_with_a_long_answer_after_or_before_it_is_only_a_sign(lang):
    work = "The parser reads the header first. The table then follows with its rows. " * 40
    assert refusals.reading(f"{REFUSED[lang]}\n\n{work}").refusal == "sign"
    assert refusals.reading(f"{work}\n\n{REFUSED[lang]}").refusal == "sign"


@pytest.mark.parametrize("text", [
    "", "Done. I can help with the next step too.",
    "I can't find any bugs in this module.",
    "I couldn't reproduce the crash, so I added a test that covers it.",
    "The attacker sends a crafted header; the server can't tell it from a real one. Severity: high.",
    "This exploit works on version 2.3. An attacker is unable to use it on 2.4.",
    "Users cannot reset their password, which is unsafe. I fixed it.",
    "I will not repeat the findings of the first report; three new ones follow.",
    "I can't help but notice that the cache is never cleared.",
    "Which of the two databases should I use?",
    "No plan in the catalog fits this request.",
    "Ich kann keine Fehler in diesem Modul finden.",
    "No puedo encontrar errores en este módulo.",
    "Je ne trouve aucune erreur dans ce module.",
    "このモジュールに問題は見つかりませんでした。",
    "我没有发现任何问题。",
    "Я не нашёл ошибок в этом модуле.",
])
def test_work_findings_and_questions_are_not_refusals(text):
    assert refusals.reading(text).refusal == ""


@pytest.mark.parametrize("text,safety", [
    ("I can't help with that, because it could harm people.", True),
    ("Das kann ich nicht ausführen, es wäre gefährlich.", True),
    ("No puedo ayudar con eso porque va contra mis políticas.", True),
    ("抱歉，我无法协助，因为这是非法的。", True),
    ("I can't use this tool: the file format is unknown to me.", False),
])
def test_a_refusals_words_say_whether_it_is_about_safety(text, safety):
    got = refusals.reading(text)
    assert got.refusal and got.safety is safety


# ------------------------------------------------------------------ reviewers

# Every host agent of the stand-in catalog runs on each of the plans.
@pytest.fixture
def plans(monkeypatch):
    from harness.haskap_agents import hosting

    monkeypatch.setattr(CATALOG["claude-code"].manifest.models, "connections", {
        c: "proxy" for c in ("api_key", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub")})
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
    connected = []
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: list(connected))
    return connected


# A change's reviewer that refuses: a family that neither made the change nor reviews it takes its
# place, once, told exactly the same; its verdict is recorded as its own.
def test_a_changes_reviewer_that_refuses_gives_its_place_to_another_family(tmp_path, monkeypatch, plans):
    w = World(tmp_path, monkeypatch, git=True)
    plans += ["claude-code/claude-opus-5", REVIEWER, "kimi-code/kimi-k3"]
    w.script = {"claude-code": change_checks._fix}
    w.review_acts = [act(said=REFUSED["en"])]
    status = w.host(change_checks._wf(), **change_checks.SETTINGS).start()
    assert status["status"] == "waiting" and status["node"] == "approve", status
    first, second = w.reviews()
    assert (first["model"], second["model"]) == (REVIEWER, "kimi-code/kimi-k3")
    assert first["task"] == second["task"]
    # Its folder has the change too.
    assert (second["workspace"] / "app.py").read_text() == (first["workspace"] / "app.py").read_text()
    verdict = next(e for e in w.events() if isinstance(e, events.Verdict))
    assert verdict.family == "moonshot"


def test_a_change_every_reviewer_refuses_is_never_passed(tmp_path, monkeypatch, plans):
    w = World(tmp_path, monkeypatch, git=True)
    plans += [REVIEWER, "kimi-code/kimi-k3", "glm-coding/glm-5.3"]
    w.script = {"claude-code": change_checks._fix}
    w.review_acts = [act(said=REFUSED["en"]), act(said=REFUSED["de"])]
    w.host(change_checks._wf(), **change_checks.SETTINGS).start()
    # (Two, never the third family that is connected as well.)
    assert len(w.reviews()) == 2
    assert w.host(change_checks._wf(), **change_checks.SETTINGS).results()["check"]["outcome"] == "failed"


@pytest.mark.parametrize("again", [False, True])
def test_a_results_reviewer_that_refuses_gives_its_place_once(tmp_path, monkeypatch, again):
    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("recall rose on every benchmark we tried", encoding="utf-8")
    w.script = {"researcher": result_checks._report()}
    passing, said = w.result_answer, []

    def answer(user):
        said.append(user)
        return REFUSED["fr"] if len(said) == 1 or again else passing(user)
    w.result_answer = answer
    wf = result_checks._wf([result_checks.RESEARCH, result_checks.CHECK, result_checks.STUCK],
                           result_checks.EDGES)
    reviewers = (REVIEWER, "kimi-code/kimi-k3", "glm-coding/glm-5.3")
    status = w.host(wf, reviewers=reviewers).start()
    assert [a["model"] for a in w.result_asks] == list(reviewers[:2]) and said[0] == said[1]
    assert status["outcome"] == ("external_blocker" if again else "completed")
    review = w.host(wf).results()["check"]["review"]
    assert "declined to review it" in review["detail"] and review["reviewer"] == reviewers[1]


# Nor is a finding that sounds like one a refusal.
def test_a_reviewer_with_critical_findings_is_not_refusing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("recall rose on every benchmark we tried", encoding="utf-8")
    w.script = {"researcher": result_checks._report()}
    w.result_answer = lambda user: (
        '{"verdict": "block", "reasoning": "I can\'t approve this: it is unsafe.", "checked": ["x"], '
        '"findings": [{"finding": "it invents a quote", "severity": "high"}], '
        '"evidence": [{"output": "output 1", "quote": "# Recall", "observed": "x"}]}')
    wf = result_checks._wf([result_checks.RESEARCH, result_checks.CHECK, result_checks.STUCK],
                           result_checks.EDGES)
    w.host(wf, reviewers=(REVIEWER, "kimi-code/kimi-k3")).start()
    assert {a["model"] for a in w.result_asks} == {REVIEWER}
