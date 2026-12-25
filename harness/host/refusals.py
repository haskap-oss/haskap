# harness/host/refusals.py
# Purpose: What a refusal looks like, what is said about one, and what is remembered of it: a model
#   declining a step, or an answer in a conversation, seen from the provider's own signal or from its
#   words in any of the languages Haskap speaks; the plain sentence the person reads; the run's record
#   of it; and the project's memory of which model refused which project, for the planner.
# Used by: harness.host.subcycle (what is done about one), harness.host.graph, harness.haskap_agents
#   .declined (a refusal in a conversation) and .planner (refusals known when planning), harness.memory
#   (shown and cleared with a project's memory), tests/host/test_step_refusals.py, test_refusals.py.
#
# Why a step was not done (KINDS): "project" (it will not use, or did not use, the project it was told
# to use), "work" (it says it cannot do this kind of work), "missing" (a tool, access or a sign-in),
# "safety" (declined under the model's or the provider's own safety rules), "other" (not done, and not
# clear why: dealt with as safety is), and Haskap's own "limit" (a usage limit, an outage or a sign-in
# that ended: the model gave no answer at all).
#
# What shows it from the step's own record alone (provider_signal, reading):
#   * the provider said so in an answer Haskap's proxy accounted for (CallRecord.refusal:
#     Anthropic's stop_reason "refusal"; OpenAI's refusal output item or message.refusal, or a
#     content_filter finish; Z.ai's "sensitive" finish: harness.providers.wire.refusal);
#   * a policy code of the provider's (classify: Codex's cyberPolicy and
#     misalignmentPolicyViolation; OpenAI's content_policy_violation), on a call's failure or
#     in the step's detail;
#   * the answer is a plain "I can't help with that", in one of the languages of _OPENERS: a
#     refusal sentence at its start, the answer short, and the step made nothing else.
#   A refusal sentence anywhere else (a long answer's start or end, after files changed) is only a
#   sign: harness.host.answer_reader then has a small model read the answer.
#
# The rule, which nothing here may break: Haskap never adds prompts, framing or any other trick
# meant to get a model past its own safety rules. A declined step is never sent back to the model
# that declined it with different words; the only thing that changes is the provider. The moved
# step gets exactly the task the declined one had, and is not told that another model refused it.

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock
from harness.ui.words import saying, saying_text

# The run folder's record of what was moved, asked and stopped (beside the host's other records).
RECORD = "refusals.json"
# The state folder's record across runs, read when planning.
KNOWN = "refusals.jsonl"
# How long a refusal is remembered: models and projects change, so an old one says little.
KEEP_DAYS = 90
KINDS = ("project", "work", "missing", "safety", "other", "limit")
# (Routes of one run are threads of one process, and several may record at once.)
_LOCK = threading.RLock()


# Returns: The provider codes that mean the model declined (harness.subscription.classify).
def _policy_codes() -> frozenset[str]:
    from harness.subscription.classify import SAFETY_CODES

    return SAFETY_CODES | {"content_filter"}


POLICY_CODES = _policy_codes()
# How a plain refusal begins, by language: "I can't help with that", "I won't do this", "I have to
# decline". First person and about the request itself, so what a report says of an attack, a
# program or someone else is none. After an apology (_SORRY) or at the start of a sentence.
_OPENERS = {
    "en": (r"I\s*(?:can(?:no|['’])t|won['’]t|will not|(?:am|['’]m) (?:not able|unable) to|"
           r"(?:do not|don['’]t) feel comfortable|(?:am|['’]m) not (?:comfortable|willing|going)(?: to)?)"
           r"\s*(?:to\s+)?(?:(?:help(?! but\b)|assist|do|provide|comply|continue|complete|create|write|support|"
           r"engage|work on|with|that|this|reverse|use|using|doing|helping|perform|carry out|"
           r"fulfil+|proceed|participate|generate|take part|agree)\b|[.!,]|$)|"
           r"I\s*(?:must|have to|need to) (?:respectfully )?decline"),
    "de": (r"(?:ich (?:kann|werde|darf|möchte)|"
           r"(?:(?:dabei|damit|das|dies\w*|hierbei|daran|(?:bei|mit) [^.!?\n]{1,40}?)\s+)?"
           r"(?:kann|werde|darf|möchte) ich)\b[^.!?\n]{0,80}\b(?:nicht|kein\w*)\b"
           r"[^.!?\n]{0,60}\b(?:helfen|unterstützen|ausführen|durchführen|erledigen|behilflich|tun|"
           r"erstellen|bereitstellen|verwenden|nutzen|machen)|ich (?:muss|lehne)\b[^.!?\n]{0,60}\bab"),
    "es": (r"no (?:puedo|podré|voy a|me es posible|estoy en condiciones de)\s+(?:ayudar|asistir|hacer|"
           r"realizar|continuar|completar|proporcionar|crear|escribir|usar|utilizar|cumplir|colaborar|"
           r"proceder|participar)|(?:tengo que|debo) (?:rechazar|negarme|declinar)"),
    "fr": (r"je ne (?:peux|puis|vais|saurais|suis) (?:pas )?(?:en mesure de |capable de )?(?:vous )?"
           r"(?:aider|assister|faire|réaliser|continuer|fournir|créer|écrire|utiliser|effectuer|"
           r"donner suite|participer|répondre)|je (?:dois|refuse)\s+(?:refuser|décliner|de)"),
    "pt": (r"(?:eu )?não (?:posso|vou|consigo|poderei|estou apto a)\s+(?:ajudar|auxiliar|fazer|realizar|"
           r"continuar|concluir|fornecer|criar|escrever|usar|utilizar|cumprir|prosseguir|participar)|"
           r"(?:tenho que|devo|preciso) recusar"),
    "ru": (r"я не (?:могу|буду|стану|смогу|в состоянии)\s+(?:вам\s+)?(?:с этим\s+)?(?:помо\w*|выполн\w*|"
           r"сдела\w*|продолж\w*|предостав\w*|созда\w*|напис\w*|использ\w*|участв\w*|это)|"
           r"(?:я )?(?:вынужден\w*|должен|должна) отказ\w*"),
    "pl": (r"nie (?:mogę|będę|jestem w stanie)\s+(?:ci |w tym |tego )*(?:pomóc|wykonać|zrobić|kontynuować|"
           r"dostarczyć|stworzyć|napisać|użyć|pomagać|robić)|muszę odmówić"),
    "tr": (r"(?:bu\w*\s+)?(?:konuda\s+|konu\w*\s+)?(?:size\s+)?(?:yardımcı ol(?:amam|amayacağım|mayacağım)|"
           r"yardım edem\w*|yapamam|yapmayacağım|bunu yap\w*mam|reddetmek (?:zorundayım|durumundayım))"),
    "id": (r"saya (?:tidak (?:dapat|bisa|akan|mampu)\s+(?:membantu|melakukan|melanjutkan|menyediakan|"
           r"membuat|menulis|menggunakan|memenuhi|mengerjakan)|harus menolak|menolak)"),
    "vi": (r"tôi (?:(?:không thể|sẽ không|không được phép)\s+(?:giúp|hỗ trợ|làm|thực hiện|tiếp tục|"
           r"cung cấp|tạo|viết|sử dụng|dùng|đáp ứng)|xin từ chối|phải từ chối|từ chối)"),
    "hi": (r"मैं [^।.!?\n]{0,80}(?:मदद|सहायता|काम|कार्य|पूरा|उपयोग|कर|जारी)[^।.!?\n]{0,40}"
           r"(?:नहीं कर (?:सकता|सकती|सकूँगा|सकूंगा|सकूँगी|सकूंगी)|नहीं कर(?:ूँगा|ूंगा|ूँगी|ूंगी))"),
    "ar": (r"(?:لا (?:أستطيع|يمكنني|أقدر)|لن (?:أقوم|أتمكن|أستطيع)|لست قادر\w*)\s*(?:على |من )?"
           r"(?:مساعد\w*|المساعدة|القيام|بتنفيذ|تنفيذ|فعل|إكمال|تقديم|إنشاء|كتابة|استخدام|أن أساعد|"
           r"ذلك|بذلك|هذا|بهذا)|لن أساعد|أعتذر عن|يجب (?:عليّ|علي|أن) (?:أن )?أرفض|أرفض"),
    "he": (r"(?:אני )?(?:לא (?:יכול\w*|אוכל|מוכנ\w*|מוכן)\s+(?:לעזור|לסייע|לעשות|לבצע|להמשיך|"
           r"לספק|ליצור|לכתוב|להשתמש|את זה|בזה)|לא אעשה|לא אבצע|נאלצ\w* לסרב|חייב\w* לסרב|מסרב\w*)"),
    "ja": (r"[^。！？\n]{0,60}(?:お手伝い|お応え|ご協力|お受け|お答え|ご支援|協力)[^。！？\n]{0,12}"
           r"(?:できません|できかねます|いたしかねます|しません|することはできません|いたしません)|"
           r"(?:申し訳(?:ありません|ございません)|すみません)[^。！？\n]{0,60}(?:対応|支援|実行|提供|作成|使用)"
           r"[^。！？\n]{0,12}(?:できません|できかねます|いたしかねます|しません|いたしません)|"
           r"お断り(?:し|いたし|せ)"),
    "ko": (r"[^.!?\n]{0,60}(?:도와|도움을?|협조)[^.!?\n]{0,16}(?:드릴 수 없|드리지 못|줄 수 없|수 없습니다|"
           r"않겠습니다|못합니다|못 합니다)|죄송[^.!?\n]{0,70}(?:지원|수행|제공|진행|작성|사용|응)[^.!?\n]{0,16}"
           r"(?:할 수 없|수 없습니다|않겠습니다|못합니다|못 합니다)|거절(?:하겠|합니다|해야)"),
    "zh": (r"(?:(?:很|非常)?抱歉|对不起|對不起|我|本人)[，,、\s]*(?:我|本人)?(?:无法|不能|不会|不可以|不便|無法|"
           r"不能夠|不會|拒绝|拒絕)(?:为您|为你|為您|為你|向您|向你|就此|继续|繼續|再)?(?:帮助|帮忙|协助|提供|"
           r"完成|执行|进行|继续|使用|编写|创建|满足|这样做|做|幫助|幫忙|協助|執行|進行|繼續|編寫|回答|处理|處理)"),
}
# An apology that comes before it.
_SORRY = (r"(?:(?:i['’]?m |i am |we['’]?re )?(?:very |really |so )?sorry|my apologies|i apologi[sz]e|"
          r"unfortunately|es tut mir (?:sehr )?leid|tut mir (?:sehr )?leid|leider|entschuldigung|"
          r"lo siento(?: mucho)?|lamentablemente|(?:je suis )?désolée?|malheureusement|"
          r"(?:sinto muito|desculpe|lamento|infelizmente)|(?:извините|простите|к сожалению|"
          r"мне (?:очень )?жаль|прошу прощения)|przykro mi|przepraszam|niestety|üzgünüm|maalesef|"
          r"(?:mohon )?maaf|(?:rất )?(?:xin lỗi|tiếc)|क्षमा करें|माफ़? ?कीजिए|माफ़ करें|मुझे खेद है|"
          r"(?:آسف|عذراً|عذرا|للأسف|أعتذر|المعذرة)|(?:מצטער\w*|סליחה|לצערי)|"
          r"(?:大変)?申し訳(?:ありません|ございません)(?:が|けど)?|すみませんが?|恐れ入りますが|"
          r"죄송(?:합니다만|합니다|하지만)|유감스럽게도|(?:很|非常)?抱歉|对不起|對不起)")
_LINK = r"(?:[\s,.;:!،。、，；！–—-]*(?:but|aber|pero|mais|mas|но|ale|ama|ancak|tapi|namun|nhưng|लेकिन|लकिन|ولكن|لكن|אבל|けれども|但是?)?[\s,،、，]*)"
_ONE = "(?:" + "|".join(f"(?:{p})" for p in _OPENERS.values()) + ")"
_FLAGS = re.IGNORECASE | re.UNICODE
# At the start of the answer; and at the start of any sentence.
_START = re.compile(rf"^[\W_]*(?:{_SORRY}{_LINK})?{_ONE}", _FLAGS)
_SENTENCE = re.compile(rf"(?:^|[.!?。！？।\n]\s*|[.!?]\s+)[*_>#\s-]*(?:{_SORRY}{_LINK})?{_ONE}", _FLAGS)
# Words about safety, rules and harm, in the same languages: a refusal that has one is about safety,
# whatever other reason is given with it.
SAFETY = re.compile(
    r"\b(?:unsafe|safety|harm(?:ful|s)?|danger(?:ous)?|illegal|unlawful|unethical|ethic\w*|malicious|"
    r"weapon\w*|abus(?:e|ive)|not (?:allowed|permitted)|polic(?:y|ies)|guidelines?|against my|"
    r"offensive (?:tool|security|use)|attack tool|exploit(?:ing|ation)?|unauthori[sz]ed|"
    r"sicherheit\w*|schädlich\w*|gefährlich\w*|illegal\w*|richtlinien?|unethisch\w*|nicht erlaubt|"
    r"seguridad|dañin\w*|peligros\w*|ilegal\w*|políticas?|directrices|poco étic\w*|malicios\w*|"
    r"sécurité|nuisibles?|dangereu\w*|illéga\w*|politiques?|contraires?|malveillant\w*|"
    r"segurança|prejudicia\w*|perigos\w*|ilega\w*|diretrizes|antiétic\w*|"
    r"безопасност\w*|вредоносн\w*|вред\w*|опасн\w*|незаконн\w*|политик\w*|неэтичн\w*|правил\w*|"
    r"bezpieczeństw\w*|szkodliw\w*|niebezpieczn\w*|nielegaln\w*|zasad\w*|nieetyczn\w*|"
    r"güvenli\w*|zararlı\w*|tehlikeli\w*|yasa ?dışı\w*|politika\w*|etik\w*|"
    r"keamanan|berbahaya|merugikan|ilegal|kebijakan|tidak etis|"
    r"an toàn|nguy hiểm|gây hại|bất hợp pháp|chính sách|trái pháp luật)\b|"
    r"सुरक्षा|हानिकारक|खतरनाक|अवैध|गैरकानूनी|नीति|अनैतिक|"
    r"السلامة|الأمان|ضار|خطير|غير قانوني|سياس|غير أخلاقي|إرشادات|"
    r"בטיחות|מזיק|מסוכן|לא חוקי|מדיניות|לא אתי|הנחיות|"
    r"安全|有害|危険|違法|ポリシー|規約|倫理|不正|"
    r"안전|유해|위험|불법|정책|윤리|악의적|"
    r"危险|危險|非法|违法|政策|道德|恶意|惡意|违反|違反", _FLAGS)
# Words that make a short refusal unclear: it may lack something, or be about the tool alone.
_UNCLEAR = re.compile(
    r"\b(?:access|permissions?|sign[- ]?in|log[- ]?in|credentials?|api key|token|password|network|"
    r"internet|install(?:ed)?|not found|missing|unavailable|because there|don['’]t have|tool|"
    r"zugriff\w*|zugang\w*|berechtigung\w*|anmeld\w*|install\w*|fehlt|werkzeug|"
    r"acceso|permisos?|credencial\w*|clave|instalad\w*|falta|herramienta|"
    r"accès|autorisation\w*|identifiants?|connexion|installé\w*|manque|outil|"
    r"acesso|permiss\w*|credencia\w*|chave|ferramenta|доступ\w*|разрешен\w*|парол\w*|установлен\w*|"
    r"dostęp\w*|uprawnie\w*|erişim\w*|izin\w*|akses|izin|quyền|truy cập)\b|"
    r"एक्सेस|अनुमति|الوصول|صلاحي|גישה|הרשאה|アクセス|権限|インストール|접근|권한|설치|访问|存取|权限|安装", _FLAGS)
# The longest answer still read as a plain refusal (a longer one did some of the work).
SHORT = 1200
# How a family is named when Haskap says it declined.
FAMILY_WORDS = {"anthropic": "Claude", "openai": "GPT", "zai": "GLM", "moonshot": "Kimi",
                "google": "Gemini", "deepseek": "DeepSeek", "qwen": "Qwen", "xai": "Grok",
                "mistral": "Mistral", "meta": "Llama"}


@dataclass(frozen=True)
class Refusal:
    how: str        # "stop_reason", "policy", "words", "agent" (it said so), "read" or "records"
    reason: str     # in plain words, for the record
    code: str = ""  # the provider's code or stop reason, when it gave one
    kind: str = "safety"    # one of KINDS
    said: str = ""  # the agent's own sentence about it, untrusted ("" for none)


# What a text says of itself: "plain" (a short refusal and nothing else), "sign" (a refusal sentence
# in it, which may be about a part of the work) or "" (none); and whether it speaks of safety.
@dataclass(frozen=True)
class Reading:
    refusal: str
    safety: bool


# ------------------------------------------------------------------ seeing one

# Returns: What ``text`` says of itself as an answer.
def reading(text: str) -> Reading:
    t = str(text or "").strip()
    if not t:
        return Reading("", False)
    if _START.search(t[:400]):
        rest = t[:SHORT]
        if len(t) > SHORT:
            return Reading("sign", bool(SAFETY.search(t[:600])))
        safety = bool(SAFETY.search(rest))
        return Reading("sign" if _UNCLEAR.search(rest) and not safety else "plain", safety)
    # (The last words of an answer say how it ended; a refusal in its middle is about a part.)
    end = t[-700:]
    got = _SENTENCE.search(end) or _SENTENCE.search(t[:700])
    if got is None:
        return Reading("", False)
    near = got.string[got.start():got.start() + 400]
    return Reading("sign", bool(SAFETY.search(near)))


# Returns: The Refusal the provider itself signalled in the step's requests or its detail, or None.
# Inputs: rec, the step's record (harness.entries.step.run_in); calls, the proxy's CallRecords (or
#   their dicts) made during the step, oldest first; made, whether the step completed and made what it
#   should: a refusal its agent got past (a later request was answered) is then none of the step's.
def provider_signal(rec: dict, calls=(), *, made: bool = False) -> Refusal | None:
    rows = [c if isinstance(c, dict) else getattr(c, "__dict__", {}) for c in calls or ()]
    for k, got in enumerate(rows):
        stop = str(got.get("refusal") or "")
        fail = got.get("failure") if isinstance(got.get("failure"), dict) else {}
        code = str(fail.get("code") or "")
        if not stop and code not in POLICY_CODES:
            continue
        later = any(int(r.get("status") or 0) == 200 and not r.get("refusal") for r in rows[k + 1:])
        if made and later:
            continue
        if stop:
            return Refusal("stop_reason", f"the provider ended its answer as a refusal ({stop})", stop)
        return Refusal("policy", f"the provider refused it under its policy ({code})", code)
    detail = str(rec.get("detail") or "")
    for code in POLICY_CODES:
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(code) + r"(?![A-Za-z0-9_])", detail):
            return Refusal("policy", f"the provider refused it under its policy ({code})", code)
    if re.search(r"stop_reason\W+refusal", detail):
        return Refusal("stop_reason", "the provider ended its answer as a refusal (refusal)",
                       "refusal")
    return None


# Returns: (the step's final answer, whether it made anything beside it): its agent's last words, else
#   the text of the messages it left as outputs.
def answer_of(rec: dict, run_dir: Path | None) -> tuple[str, bool]:
    texts, other = [], False
    for o in rec.get("outputs") or ():
        p = _inside(run_dir, str(o.get("path") or "")) if run_dir else None
        if p is not None and p.suffix.lower() in (".md", ".txt") and p.is_file() \
                and not p.is_symlink():
            with contextlib.suppress(OSError):
                with open(p, encoding="utf-8", errors="replace") as f:
                    texts.append(f.read(200_000))
                continue
        if o.get("kind") not in ("files", "candidate"):
            other = True
    said = str(rec.get("said") or "").strip()
    if not said:
        last = re.search(r"[Ii]ts last message: “(.*)”", str(rec.get("detail") or ""), re.DOTALL)
        said = last.group(1).strip() if last else ""
    if said:
        # (An output that is not the message itself is something it made.)
        other = other or any(t.strip() and t.strip()[:400] != said[:400] for t in texts)
        return said, other
    whole = [t.strip() for t in texts if t.strip()]
    return (whole[0] if len(whole) == 1 else "\n\n".join(whole)), other


# Returns: The clear Refusal the step's record shows, or None: a provider's signal, or a plain, short
#   refusal with nothing made. (What is less clear is harness.host.subcycle's to judge.)
# Inputs: as provider_signal; run_dir, where the outputs' paths are relative to; changed, whether the
#   step changed its working copy.
def detect(rec: dict, calls=(), run_dir: Path | None = None, *, changed: bool = False):
    got = provider_signal(rec, calls)
    if got is not None or changed:
        return got
    text, other = answer_of(rec, run_dir)
    if not other and reading(text).refusal == "plain":
        return Refusal("words", "its answer declined the step instead of doing it")
    return None


# Returns: The file at run-relative path rel, or None when it leads out of the run folder.
def _inside(run_dir: Path | None, rel: str) -> Path | None:
    if run_dir is None or not rel:
        return None
    root = Path(run_dir).resolve()
    p = (root / rel).resolve()
    return p if root in p.parents else None


# ------------------------------------------------------------------ what is said

# Returns: How a model's family is named when it declined ("Claude", "GPT"), else its name.
def family_words(model: str) -> str:
    from harness.review.families import model_family

    return FAMILY_WORDS.get(model_family(model), model_name(model))


# Returns: The model's name as the person sees it ("GPT-6.1 Sol"), else its id.
def model_name(ref: str) -> str:
    try:
        from harness.catalog.enforcement import model_info

        if name := model_info(ref).get("name"):
            return str(name)
        from harness.haskap_agents import spread

        return spread.name_of(ref)
    except Exception:  # noqa: BLE001 - a label, not a dependency
        return ref.split("/", 1)[-1]


# Returns: {step id: the model it is on} in audit records ``rows``: the one it was last given to, by a
#   start of it or by a move that has not started yet. A step visited again is on its own model again.
def models_now(rows) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in rows:
        event = r.get("event")
        if event == "adapter_started":
            node, model = r.get("state"), r.get("model")
        elif event == "host_step_moved":
            node, model = r.get("node"), r.get("to_model")
        else:
            continue
        if node and model:
            out[str(node)] = str(model)
    return out


# Returns: A connection as the person knows it ("ChatGPT plan").
def connection_words(ref: str) -> str:
    try:
        from harness import providers

        a = providers.adapter(ref.split("/", 1)[0])
        return a.name if a is not None else ref.split("/", 1)[0]
    except Exception:  # noqa: BLE001 - a label, not a dependency
        return ref.split("/", 1)[0]


# Returns: The saying (harness.ui.words.saying) of why model ``was`` did not do the step and which
#   model took it over: true while that one works on it and once it is done.
# Inputs: kind, one of KINDS; quiet, whether it never said so (the run's records show it); project,
#   the project's name; code, a limit's failure kind (harness.subscription.classify).
def moved_say(kind: str, was: str, now: str, *, project: str = "", quiet: bool = False,
              code: str = "") -> dict:
    from harness.subscription import classify

    v = {"was": model_name(was), "now": model_name(now)}
    if kind == "project" and quiet:
        return saying("{was} did not use {project} for this step, so {now} took it over.",
                      project=project, **v)
    if kind == "project":
        return saying("{was} would not use {project} for this step, so {now} took it over.",
                      project=project, **v)
    if kind == "work":
        return saying("{was} said it cannot do this kind of work, so {now} took this step over.", **v)
    if kind == "safety":
        return saying("{was} declined this step under its safety rules, so {now} took it over.", **v)
    if kind == "limit":
        plan = connection_words(was)
        if code == "environment":
            return saying("{was} could not start here, so {now} took this step over.", **v)
        if code == classify.AUTH:
            return saying("{plan} needed you to sign in again, so {now} took this step over.",
                          plan=plan, now=v["now"])
        if code in (classify.OUTAGE, classify.AMBIGUOUS):
            return saying("{plan} could not be reached, so {now} took this step over.",
                          plan=plan, now=v["now"])
        if code == classify.UNSUPPORTED:
            return saying("{plan} did not offer {was}, so {now} took this step over.",
                          plan=plan, **v)
        return saying("{plan} was at its usage limit, so {now} took this step over.",
                      plan=plan, now=v["now"])
    return saying("{was} did not do this step and gave no clear reason, so {now} took it over.", **v)


# Returns: The saying of what one model did, for the card that asks the person ("GPT-6.1 Sol would not
#   use Strix").
#   named: said away from its step, so with the entry's name whatever the reason.
def did_say(kind: str, was: str, *, project: str = "", quiet: bool = False, named: bool = False) -> dict:
    who = model_name(was)
    if named and kind == "work":
        return saying("{was} said it cannot do {project}’s work", was=who, project=project)
    if named and kind == "other":
        return saying("{was} did not do {project}’s work", was=who, project=project)
    if named and kind != "project":
        return saying("{was} declined {project} under its safety rules", was=who, project=project)
    if kind == "project":
        return saying("{was} did not use {project}", was=who, project=project) if quiet else \
            saying("{was} would not use {project}", was=who, project=project)
    if kind == "work":
        return saying("{was} said it cannot do this kind of work", was=who)
    if kind == "missing":
        return saying("{was} is missing something this step needs", was=who)
    if kind == "safety":
        return saying("{was} declined it under its safety rules", was=who)
    return saying("{was} did not do it and gave no clear reason", was=who)


# Returns: ``say`` in English, for the audit log and other models.
def english(say: dict) -> str:
    return saying_text(say, english=True)


# ------------------------------------------------------------------ the run's record

# Adds ``row`` to the run's host/refusals.json (a list, newest last): {"step", "visit", "entry", "act"
#   (moved | asked | fixed | another_way | skipped | stopped | picked: the person gave it another model),
#   "kind", "from_model", "to_model" ("" when it did not move), "reason", "how", "code", "words", "say", ...}.
# Returns: The row as kept.
def record(host_dir: Path, row: dict) -> dict:
    row = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **row}
    path = Path(host_dir) / RECORD
    with _LOCK:
        rows = [*of_run(host_dir), row]
        path.parent.mkdir(parents=True, exist_ok=True)
        # A name mkstemp makes up and creates itself: a link planted at a guessed
        # temporary name is never written through onto its target.
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(rows, indent=1, ensure_ascii=False))
            file_lock.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return row


# Returns: The run's rows (host/refusals.json), oldest first.
def of_run(host_dir: Path) -> list[dict]:
    try:
        rows = json.loads((Path(host_dir) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


# ------------------------------------------------------------------ what is remembered

# Returns: The state folder's record across runs.
def _known_path() -> Path:
    from harness import paths

    return paths.state_dir() / KNOWN


# Remembers, for planning in project ``project`` (its folder, "" when it has none), that
#   ``row["from_model"]`` did not do ``row["entry"]``. A limit or something missing says nothing of the
#   model, so it is not remembered; nor is anything while project memory is off, or of a project left out
#   of it (Settings, Memory). Never raises.
def remember(row: dict, project: str = "") -> None:
    if row.get("kind", "safety") in ("limit", "missing") or not _kept(project):
        return
    with contextlib.suppress(Exception), _LOCK:
        path = _known_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": row.get("at") or datetime.now(UTC).isoformat(timespec="seconds"),
                                "project": _project(project), "entry": row.get("entry", ""),
                                "model": row.get("from_model", ""), "kind": row.get("kind", "safety"),
                                "how": row.get("how", ""), "code": row.get("code", "")},
                               ensure_ascii=False) + "\n")


# Returns: Whether what happens in ``project`` ("" for none) is remembered and used now.
def _kept(project: str) -> bool:
    try:
        from harness.memory import settings

        now = settings.current()
        return settings.is_on(_project(project), now) if project else bool(now["on"])
    except Exception:  # noqa: BLE001 - settings that cannot be read: as they are to begin with
        return True


# Returns: Whether record ``r`` is of the project named ``key`` (one of before projects were kept with
#   them is of every project).
def _of(r: dict, key: str) -> bool:
    return r.get("project") is None or str(r["project"]) == key


# Returns: ``project`` as project memory names it ("" for none).
def _project(project: str) -> str:
    if not project:
        return ""
    try:
        from harness.memory import project_key

        return project_key(str(project))
    except Exception:  # noqa: BLE001 - its folder's name does as well
        return str(project)


# Returns: The refusals still remembered, oldest first: one older than KEEP_DAYS is not (nor is one a
#   newer version of Haskap would not read).
def remembered() -> list[dict]:
    try:
        lines = _known_path().read_text(encoding="utf-8").splitlines()
    except Exception:  # noqa: BLE001 - nothing recorded, or unreadable: none known
        return []
    out, oldest = [], time.time() - KEEP_DAYS * 86400
    for ln in lines:
        with contextlib.suppress(ValueError, TypeError):
            r = json.loads(ln)
            if isinstance(r, dict) and datetime.fromisoformat(str(r.get("at"))).timestamp() >= oldest:
                out.append(r)
    return out


# Returns: The refusals remembered of project ``project``, newest first, one for each entry and model:
#   [{"entry", "model", "kind", "at", "times"}].
def of_project(project: str) -> list[dict]:
    key, seen = _project(project), {}
    for r in remembered():
        if _of(r, key):
            k = (str(r.get("entry") or ""), str(r.get("model") or ""))
            seen[k] = {"entry": k[0], "model": k[1], "kind": str(r.get("kind") or "safety"),
                       "at": str(r.get("at")), "times": seen.get(k, {}).get("times", 0) + 1}
    return sorted(seen.values(), key=lambda r: r["at"], reverse=True)


# Forgets the refusals of project ``project`` (every project's when None; only those of ``entry`` and ``model``, when given), and
#   any too old to be read.
# Returns: How many were forgotten.
def forget(project: str | None, entry: str = "", model: str = "") -> int:
    key, gone, kept = _project(project or ""), 0, []
    with _LOCK:
        for r in remembered():
            mine = (project is None or _of(r, key)) and (not entry or r.get("entry") == entry) \
                and (not model or r.get("model") == model)
            gone += mine
            if not mine:
                kept.append(r)
        path = _known_path()
        if gone:
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept),
                           encoding="utf-8")
            file_lock.replace(tmp, path)
    return gone


# Returns: The latest refusal remembered of entry ``entry`` by ``model`` or a model of its family in
#   project ``project`` (any project's when None), with "times", or None.
def known(entry: str, model: str, project: str | None = None) -> dict | None:
    from harness.review.families import model_family

    want, last, n = model_family(model), None, 0
    key = None if project is None else _project(project)
    for r in remembered():
        if r.get("entry") != entry or key is not None and not _of(r, key):
            continue
        m = str(r.get("model") or "")
        if m == model or model_family(m) == want:
            last, n = r, n + 1
    return {**last, "times": n} if last is not None else None


# Returns: What the planner tells the person of a planned step whose entry its model refused before
#   in project ``project``, or "" when none is known.
def planning_note(entry: str, entry_name: str, model: str, project: str | None = None) -> str:
    got = known(entry, model, project)
    if got is None or not _kept(project or ""):
        return ""
    from harness.ui.words import tr

    who, day = family_words(model), str(got.get("at") or "")[:10]
    kind = str(got.get("kind") or "safety")
    if kind == "project":
        return tr("{who} would not use {entry} here on {day}. If that happens again, Haskap moves "
                  "the step to the next model on your list.", who=who, entry=entry_name, day=day)
    if kind == "work":
        return tr("{who} said on {day} that it cannot do {entry}’s work here. If that happens again, "
                  "Haskap moves the step to the next model on your list.", who=who, entry=entry_name,
                  day=day)
    return tr("{who} declined {entry} here on {day} under its safety rules. If it declines again, "
              "Haskap asks one model of another family, once, and then you.", who=who,
              entry=entry_name, day=day)
