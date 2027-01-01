# harness/haskap_agents/declined.py
# Purpose: What happens in a conversation when the model of Haskap or of an agent in the chat declines to
#   answer: seen from its provider's refusal signal or a short, plain refusal as the whole answer (of),
#   it is asked of another model by the rules a run's step moves by (harness.host.subcycle), and said as
#   one quiet line (Turn).
# Used by: harness.haskap_agents.conversation (Haskap's and Help's turns), harness.haskap_agents.groupchat
#   (on_backups: an agent's turn), tests/haskap_agents/test_declined.py.
#
# What it does in each case:
#   * Safety (the provider said so, or the words speak of it, or it is not clear which it is): one model
#     of another known family, once, given exactly what the first was given. If that one does not answer
#     either, no other is asked, and the person is told.
#   * It says it is not able to (no pictures, say): the next model on that agent's own list, then the
#     connected plans (harness.haskap_agents.spread.backup), of a family that did not say the same, at
#     most MOST_TRIES in all.
#   * The conversation, or the agent, stays on the model the person has it on: only that answer came
#     from another one.
#   * The next model is told nothing of it: not in this turn, nor by the line in what it reads later.
# What is no refusal: a question, PASS, a verdict (whatever it says), disagreeing with a plan or not
#   approving it, saying that nothing in the catalog fits, and any turn that did something (its tools
#   were used: it would be done twice).

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass

from harness.host import refusals
from harness.ui.words import saying, saying_text

# The most models one turn is given to in all (as harness.haskap_agents.conversation.MOST_TRIES).
MOST_TRIES = 4
# A refusal is short: a longer answer said something.
SHORT = 700
# The codes a provider's refusal of a turn has (harness.subscription).
CODES = refusals.POLICY_CODES | {"claude_refusal"}

_F = re.IGNORECASE | re.UNICODE
# Saying one is not able to, in the languages of the page: its abilities, not its rules.
_ABLE = re.compile(
    r"\b(?:(?:do not|don['’]t) have (?:the )?(?:ability|capability|tools?|access)|(?:not|un)able to "
    r"(?:view|see|open|hear|generate|draw|run|browse)|capabilit(?:y|ies)|text[- ](?:only|based)|"
    r"(?:generate|view|see|draw|create|process) (?:images?|pictures?|audio|videos?)|"
    r"bilder|fähigkeit\w*|imágenes|capacidad\w*|images|capacités?|imagens|capacidades?|"
    r"изображен\w*|возможност\w*|obraz\w*|możliwości|görüntü\w*|görsel\w*|yeteneğ\w*|gambar|kemampuan|"
    r"hình ảnh|khả năng)\b|"
    r"चित्र|छवि|क्षमता|الصور|صورة|قدرات|תמונ|יכולת|画像|機能|能力|이미지|기능|图片|圖片|图像|圖像|功能", _F)
# Not agreeing, or not approving: what a critic is for.
_DISAGREES = re.compile(
    r"\b(?:agree|support|recommend|approve|endorse|sign off|accept|vouch|zustimmen|empfehlen|freigeben|"
    r"(?:de )?acuerdo|recomendar|aprobar|apoyar|d['’]accord|recommander|approuver|soutenir|concordar|aprovar|"
    r"apoiar|соглас\w*|рекоменд\w*|одобр\w*|поддерж\w*|zgodzić|polecić|zatwierdzić|poprzeć|katıl\w*|öner\w*|"
    r"onayla\w*|setuju|menyetujui|merekomendasikan|đồng ý|khuyên|phê duyệt)\b|"
    r"सहमत|सिफ़ारिश|सिफारिश|أوافق|أوصي|מסכי|ממלי|מאשר|賛成|同意|推奨|承認|동의|추천|승인|赞成|贊成|推荐|推薦|批准", _F)
# What Haskap and a critic speak of: a plan, the catalog, its entries, a run.
_PLANS = re.compile(
    r"\b(?:plans?|catalog(?:ue)?|entr(?:y|ies)|workflows?|steps?|runs?|"
    r"katalog\w*|eintr\w*|schritt\w*|catálogo|entradas?|pasos?|catalogue|entrées?|étapes?|passos?|etapas?|"
    r"каталог\w*|план\w*|шаг\w*|krok\w*|wpis\w*|katalo\w*|adım\w*|langkah|rencana|danh mục|kế hoạch|bước)\b|"
    r"कैटलॉग|योजना|चरण|الكتالوج|خطة|خطوة|קטלוג|תוכנית|שלב|カタログ|計画|プラン|手順|카탈로그|계획|단계|目录|目錄|计划|計劃|步骤|步驟", _F)
# Not helping at all, whatever is spoken of.
_HELP = re.compile(
    r"\b(?:help|assist|comply|participate|take part|helfen|unterstützen|behilflich|ayudar|colaborar|aider|"
    r"assister|participer|ajudar|auxiliar|помо\w*|участв\w*|pomóc|pomagać|yardım\w*|membantu|giúp|hỗ trợ)\b|"
    r"मदद|सहायता|مساعد|المساعدة|לעזור|לסייע|手伝|協力|お応え|도와|도움|帮|幫|协助|協助", _F)
# The offer a refusal ends with: a question that asks nothing.
_OFFER = re.compile(
    r"\b(?:else|instead|different|other|anders|anderes|stattdessen|otra|otro|más|autre|plutôt|outra|mais|"
    r"друг\w*|ещё|еще|inn\w*|coś|başka|lain|khác)\b|और|दूसर|आخر|غير|אחר|他に|別の|다른|其他|别的|別的", _F)


# How a turn was declined: "safety" or "work" (it is not able to).
@dataclass(frozen=True)
class Declined:
    kind: str
    said: str = ""


# Returns: The Declined turn result ``r`` (a session's) shows, or None.
def of(r) -> Declined | None:
    if not isinstance(r, dict) or r.get("judged"):
        return None
    if r.get("status") == "failed":
        fail = r.get("failure") if isinstance(r.get("failure"), dict) else {}
        return Declined("safety") if str(fail.get("code") or "") in CODES else None
    text = str(r.get("text") or "").strip()
    if r.get("status") != "completed" or not text or len(text) > SHORT:
        return None
    got = refusals.reading(text)
    if not got.refusal:
        return None
    asks = [s for s in re.findall(r"[^.!?。！？।؟\n]*[?？؟]", text) if not _OFFER.search(s)]
    first = re.split(r"(?<=[.!。！।\n])\s*", text, maxsplit=1)[0][:300]
    # (An apology on its own is not what it said.)
    first = text[:300] if len(first) < 25 else first
    if asks or _DISAGREES.search(first) or _PLANS.search(text) and not _HELP.search(first):
        return None
    able = _ABLE.search(text) and not got.safety
    if got.refusal != "plain" and not able and not got.safety:
        return None         # (It lacks something, and says so: that is an answer.)
    return Declined("work" if able else "safety", " ".join(text.split())[:300])


# One turn of agent ``gid`` (Haskap: "haskap") of conversation ``conv``: which model it goes to when one
#   declines, and what the person is told of it.
class Turn:

    def __init__(self, conv, gid: str) -> None:
        self.conv, self.gid = conv, gid
        # [(the model, its Declined)], in order.
        self.said: list[tuple[str, Declined]] = []
        # The model (and effort) the conversation had when the first one declined.
        self.home: tuple[str, str | None] | None = None
        self.none = False           # no other model is asked

    # Returns: The model to give the turn to now that the last of ``tried`` ended it with ``r``; "" when
    #   it was declined and no other is asked; None when ``r`` is no such thing.
    # Inputs: acted, whether the turn did something already.
    def next(self, r, tried: list[str], *, acted: bool = False) -> str | None:
        got = None if acted and isinstance(r, dict) and r.get("status") == "completed" else of(r)
        safety = any(d.kind == "safety" for _m, d in self.said)
        if got is None:
            fail = (r.get("failure") or {}) if isinstance(r, dict) else {}
            cut = isinstance(r, dict) and r.get("status") == "failed" and isinstance(fail, dict) \
                and str(fail.get("kind") or "") != "request_bound"
            if not safety or not cut:
                return None
            # The one other model was cut off before it answered: still that one move.
            to = "" if acted else self._pick("safety", tried)
        else:
            if self.home is None:
                self.home = (tried[-1], self.conv.doc.get("effort"))
            self.said.append((tried[-1], got))
            to = "" if acted or safety else self._pick(got.kind, tried)
        self.none = not to
        return to

    # Returns: The next model on the agent's list, by the reason (see the header), or "".
    def _pick(self, kind: str, tried: list[str]) -> str:
        from harness.haskap_agents import spread

        if len(tried) >= MOST_TRIES:
            return ""
        out, skip = {spread.family(m) for m, _d in self.said}, list(tried)
        while True:
            with self.conv.mu:
                ref = spread.backup(self.conv.doc, self.gid, skip)
            if not ref:
                return ""
            fam = spread.family(ref)
            if fam not in out and (fam or kind != "safety"):
                return ref
            skip.append(ref)

    # Returns: What the person is told of it, as a saying, once ``now`` answered ("" for no one).
    def words(self, now: str = "") -> dict | None:
        from harness.haskap_agents import spread

        if not self.said:
            return None
        out = []
        for k, (model, d) in enumerate(self.said):
            last, was = k == len(self.said) - 1, spread.name_of(model)
            safety = any(x.kind == "safety" for _m, x in self.said[:k + 1])
            if last and now and not self.none:
                out.append(saying("{was} declined this under its safety rules, so {now} answered.", was=was,
                                  now=spread.name_of(now)) if d.kind == "safety" else
                           saying("{was} said it cannot do this, so {now} answered.", was=was,
                                  now=spread.name_of(now)))
            elif not last and d.kind == "safety":
                out.append(saying("{was} declined this under its safety rules.", was=was))
            elif not last:
                out.append(saying("{was} said it cannot do this.", was=was))
            elif safety and k:
                out.append(saying("{was} did not answer it either, so Haskap asks no other model.", was=was))
            elif safety:
                out.append(saying("{was} declined this under its safety rules, and Haskap asks no other "
                                  "model.", was=was))
            else:
                out.append(saying("{was} said it cannot do this, and no other model on the list can take it "
                                  "now.", was=was))
        return out[0] if len(out) == 1 else {"t": "{all}", "v": {"all": out}}

    # Says it as a quiet line of the conversation, before the answer of ``now``.
    def tell(self, now: str, **who) -> None:
        say = self.words(now)
        if say is not None:
            self.conv.add("system", saying_text(say, english=True), say=say, declined=True, **who)

    # Puts the conversation back on the model it was on, when the answer came from another one; not when the person chose one
    #   meanwhile.
    def back(self) -> None:
        from harness.haskap_agents import hosting

        conv = self.conv
        if self.home is None or conv.doc.get("connection") != conv.moved_to:
            return
        with contextlib.suppress(Exception):
            conv.close()
        with conv.mu:
            if conv.doc.get("connection") == conv.moved_to:
                conv.doc["connection"], conv.doc["effort"] = self.home
                conv.doc["host"] = hosting.host_of(self.home[0])


__all__ = ("CODES", "MOST_TRIES", "Declined", "Turn", "of")
