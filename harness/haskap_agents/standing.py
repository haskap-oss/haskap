# harness/haskap_agents/standing.py
# Purpose: The person's standing requests in a conversation with Haskap ("always run the tests
#   on PC 2", "never use paid models", "by default write in British English"): found in the
#   person's own messages, confirmed by Haskap, kept in the conversation's ledger
#   (harness.haskap_agents.ledger) with the date they were said, followed by every plan without
#   a chat message about it, and ended when the person says so.
# Used by: harness.haskap_agents.planner (its tools, each message the person says, the plan's
#   steps), harness.haskap_agents.conversation (the note at a turn), tests/haskap_agents.
#
# How one flows:
#   1. The person says something. ``detect`` (deterministic: cue words such as "always",
#      "from now on", "never", "every time", "by default", with the plain exceptions below)
#      picks the sentences that may be standing requests; they are kept on the ledger as
#      "proposed" and Haskap's turn is told about them (``note``).
#   2. Haskap confirms one by calling remember_request with the person's words. Code checks the
#      words are the person's (from one of their messages) and keeps it, dated as that message
#      (the model proposes, code stores). Haskap may also keep one the classifier missed, by the
#      same check; it may keep a decision made in the chat the same way (kind "decision").
#   3. Planning follows it: the ledger lists the standing requests at the top of every turn, and
#      a plan step names those it follows ("standing": ["r1"]); ``on_steps`` checks them and
#      records on the step what was asked and when, so the plan's graph can say "you asked on
#      <date>". Nothing about it is added to the chat.
#   4. "Forget that", "stop doing X", "don't X any more", "never mind X": ``forget_match``
#      finds the request meant when it is plain (the latest one, or the one X matches alone)
#      and code ends it at once; otherwise Haskap ends it with forget_request.
# The person writes in their own language: the cue words, the exceptions and the ways of ending
# one are read in English and in each language Haskap's page is translated into (German,
# French, Spanish, Portuguese, Japanese, Korean, Chinese, Hindi: CUES_OTHER and the rest), each
# a whole word or phrase (harness.runtime.text_words.phrases), and the words that tell which
# request is meant are of any script (accents dropped; Chinese, Japanese and Korean as pairs of
# characters).

from __future__ import annotations

import re

from harness.haskap_agents import ledger, tools
from harness.haskap_agents.quoted import own_words
from harness.runtime import text_words
from harness.runtime.text_words import phrases, plain

# Cue words of a standing request, each a regular expression on the lower-cased sentence.
CUES = (r"\balways\b", r"\bfrom now on\b", r"\bnever\b", r"\bevery time\b", r"\beach time\b",
        r"\bby default\b", r"\bwhenever\b", r"\bgoing forward\b", r"\bin (the )?future\b",
        r"\bfrom here on\b", r"\bfor all (future )?(tasks|runs|plans|steps)\b",
        r"\bevery (run|plan|step|task)\b",
        # "Merge it when it's green" (harness.ui.run_finish honours it).
        r"\bmerge\b.*\b(when|once)\b.*\b(green|checks? pass)")
# Sentences with a cue that are not requests: describing the past, or hedged.
NOT_REQUESTS = (r"\bnot always\b", r"\balmost (always|never)\b", r"\bnever mind\b",
                r"\b(always|never) (been|was|were|had|did|knew|thought)\b",
                r"\bnever (used|seen|heard|tried|done|worked|had)\b",
                r"\bhave (always|never)\b", r"\bhas (always|never)\b")
# Messages that look like ending one but are not.
NOT_FORGETS = (r"\b(don'?t|do not|never) forget\b",)
# How the person ends one: (pattern, whether it names the request in group "x", whether it
# negates what it names: "stop X" ends "always X", but agrees with "never X").
FORGETS = (
    ((r"^\s*(ok(ay)?,?\s+)?(please\s+)?(forget|drop|cancel|scrap|undo)\s+(that|it|this)"
      r"(\s+(request|rule|one))?\s*[.!]*\s*$"), False, False),
    (r"\b(stop|quit)\s+(?P<x>[a-z]+ing\b.+)", True, True),
    ((r"\b(forget|drop|cancel)\s+(about\s+)?(my\s+|the\s+)?(request\s+(to|about)\s+)?"
      r"(?P<x>.+)"), True, False),
    (r"\bno longer\s+(?P<x>.+)", True, True),
    (r"\b(don'?t|do not)\s+(?P<x>.+?)\s+any ?more\b", True, True),
    (r"\bnever mind\s+(about\s+)?(?P<x>.+)", True, False),
)
# A standing request that is itself a "don't": negating it agrees with it.
NEGATIVE = r"\b(never|don'?t|do not|no)\b"
# The same in the other languages of Haskap's page, each a whole word or phrase (on
#   text_words.plain): cue words, the sentences with one that are not requests, the messages
#   that look like ending one but are not, a plain "forget that" (the whole message, with "please"
#   or "OK" around it), and the words of a request that is itself a "don't".
CUES_OTHER = phrases((
    "immer", "ab jetzt", "von nun an", "ab sofort", "jedes Mal", "standardmäßig", "künftig",
    "in Zukunft", "nie", "niemals", "toujours", "jamais", "désormais", "dorénavant",
    "à partir de maintenant", "à l'avenir", "chaque fois", "par défaut", "siempre", "nunca",
    "jamás", "a partir de ahora", "de ahora en adelante", "en el futuro", "cada vez",
    "por defecto", "sempre", "a partir de agora", "de agora em diante", "no futuro", "toda vez",
    "por padrão", "常に", "いつも", "毎回", "今後", "これからは", "次回から", "デフォルトで", "決して",
    "絶対に", "항상", "언제나", "앞으로", "매번", "기본적으로", "절대", "결코", "总是", "始终", "每次", "以后",
    "今后", "从现在起", "从今以后", "默认", "永远不要", "绝不", "हमेशा", "कभी नहीं", "कभी भी", "अब से",
    "हर बार", "आगे से", "डिफ़ॉल्ट रूप से", "भविष्य में"))
NOT_REQUESTS_OTHER = phrases((
    "nicht immer", "fast immer", "fast nie", "noch nie", "schon immer", "war immer", "hat immer",
    "habe immer", "pas toujours", "presque toujours", "presque jamais", "toujours été",
    "jamais été", "n'ai jamais", "ai toujours", "no siempre", "casi siempre", "casi nunca",
    "siempre ha", "siempre he", "nunca he", "nunca ha", "nem sempre", "quase sempre",
    "quase nunca", "sempre foi", "nunca foi", "nunca usei", "sempre gostei", "必ずしも",
    "ほとんどいつも", "ことがない", "ことはない", "항상은 아니", "거의 항상", "적이 없", "不总是", "并不总是",
    "几乎总是", "几乎从不", "从来没", "从未", "हमेशा नहीं", "लगभग हमेशा", "कभी नहीं था",
    "कभी नहीं किया"))
NOT_FORGETS_OTHER = phrases((
    "vergiss nicht", "nicht vergessen", "vergessen Sie nicht", "n'oublie pas", "n'oubliez pas",
    "no olvides", "no olvide", "não esqueça", "não se esqueça", "忘れないで", "잊지 마", "잊지마",
    "别忘了", "不要忘记", "不要忘了", "मत भूलना", "भूलना मत"))
_POLITE = (r"(?:bitte|ok(?:ay)?|d'accord|s'il (?:te|vous) pla[iî]t|por favor|vale|お願い(?:します)?|"
           r"ください|주세요|请|कृपया)")
_PLAIN_FORGET = re.compile(
    rf"^\s*(?:{_POLITE}\s*[,，、]?\s*)*(?:vergiss (?:das|es)|vergessen Sie das|streich das|"
    r"oublie(?:z)? (?:ça|cela)|oublie-le|laisse tomber|annule(?:z)? (?:ça|cela)|"
    r"olvida eso|olvídalo|olvide eso|olvídelo|olvídate de eso|cancela eso|"
    r"esquece isso|esqueça isso|esquece|esqueça|cancela isso|cancele isso|"
    r"(?:それは|今のは)?忘れて|(?:それは)?取り消して|なかったことにして|"
    r"(?:그거\s*)?잊어(?:버려|\s*줘|줘)?|(?:그거\s*)?취소해|"
    r"(?:把那个)?忘了吧|忘掉吧|忘了它|忘掉它|算了|取消吧|"
    rf"(?:इसे |वो )?भूल जाओ|भूल जाइए|रद्द करो)\s*(?:[,，、]?\s*{_POLITE})*\s*[.!。！]*\s*$",
    re.IGNORECASE)
# How the person ends one by naming it, in those languages: (pattern, whether it negates what
#   it names). What it names is the rest of the message.
FORGETS_OTHER = tuple((re.compile(p, re.IGNORECASE), neg) for p, neg in (
    (r"\bhör(?:e|en\s+Sie)?\s+auf\b|\bnicht\s+mehr\b", True),
    (r"\b(?:vergiss|vergessen\s+Sie|streiche?)\b", False),
    (r"\barrête(?:z)?\s+(?:de\b|d')|\bne\s+\S+\s+plus\b|\bn'\S+\s+plus\b", True),
    (r"\b(?:oublie(?:z)?|annule(?:z)?)\b", False),
    (r"\b(?:deja(?:d)?|deje)\s+de\b|\bya\s+no\b", True),
    (r"\b(?:olvida|olvide|olvídate\s+de|cancela|cancele)\b", False),
    (r"\b(?:pare|para|deixe|deixa)\s+de\b|\bnão\s+(?:\S+\s+)?mais\b", True),
    (r"\b(?:esquece|esqueça|cancela|cancele)\b", False),
    (r"(?:のを)?(?:やめて|止めて|やめろ)|もう\S*?ないで", True),
    (r"(?:は|を)忘れて(?:ください|下さい)?\s*[。！!]*\s*$", False),
    (r"그만\s*(?:해|하세요|둬|두세요)?|더\s*이상", True),
    (r"(?:은|는|을|를)\s*잊어(?:버려|\s*줘|주세요)?", False),
    (r"不要再|别再|不再|停止", True),
    (r"忘了|忘掉|取消", False),
    (r"बंद\s+(?:करो|करें|कर\s+दो|कर\s+दें)|अब\s+और\s+नहीं|अब\s+मत", True),
    (r"भूल\s+(?:जाओ|जाइए|जाएं)", False)))
NEGATIVE_OTHER = phrases((
    "nie", "niemals", "nicht", "kein", "keine", "jamais", "ne", "pas", "aucun", "aucune", "nunca",
    "no", "jamás", "não", "しない", "ないで", "決して", "禁止", "하지 마", "않", "절대", "不要", "别", "永远不",
    "绝不", "不得", "मत", "नहीं"))
# Words that say little about which request is meant.
_STOP = frozenset(("the", "a", "an", "to", "of", "on", "in", "for", "and", "or", "my", "your",
                   "that", "this", "it", "is", "be", "do", "doing", "please", "always",
                   "never", "from", "now", "every", "time", "by", "default", "any", "more",
                   "anymore", "with", "at", "all", "i", "you", "we", "me", "us", "use",
                   "using", "stop", "forget", "about", "request", "rule", "no", "longer",
                   "don't", "dont", "not"))
# The same in the other languages (accents dropped): their small words and the words of asking
#   and ending (Chinese, Japanese and Korean as their pairs of characters). None is an English
#   word ("die", "plus", "con" are left out), so English is read as before.
_STOP_OTHER = frozenset((
    "der", "das", "dem", "des", "und", "oder", "ein", "eine", "einen", "von", "auf", "bei", "ist",
    "sind", "bitte", "immer", "nie", "niemals", "nicht", "mehr", "kein", "keine", "hor",
    "vergiss", "les", "une", "pour", "sur", "dans", "que", "qui", "pas", "toujours", "jamais",
    "arrete", "arretez", "oublie", "oubliez", "los", "las", "una", "por", "siempre", "nunca",
    "dejad", "olvida", "uma", "nao", "mais", "sempre", "esquece", "esqueca",
    "总是", "始终", "每次", "以后", "不要", "要再", "别再", "不再", "停止", "忘了", "忘掉", "取消", "常に",
    "いつ", "つも", "毎回", "今後", "やめ", "めて", "忘れ", "れて", "항상", "앞으", "으로", "매번", "그만",
    "만해", "잊어", "हमेशा", "कभी", "नहीं", "मत", "बंद", "करो", "कृपया", "और"))


# Returns: The sentences of ``text``: ended by . ! ? ; (then a space), by their full-width
#   forms or the Devanagari danda (with or without one), or by a line break.
def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?;])\s+|(?<=[。！？；।])\s*|\n+", str(text or ""))
    return [" ".join(p.split()) for p in parts if p.strip()]


# Returns: The sentences of ``text`` (a person's message) that may be standing requests, in
#   order, each at most 300 characters: a cue word (CUES, CUES_OTHER) and no exception
#   (NOT_REQUESTS, NOT_REQUESTS_OTHER).
def detect(text: str) -> list[str]:
    out = []
    for s in _sentences(text):
        low, said = s.lower(), plain(s)
        if (any(re.search(c, low) for c in CUES) or CUES_OTHER.search(said)) and not (
                any(re.search(n, low) for n in NOT_REQUESTS) or NOT_REQUESTS_OTHER.search(said)):
            out.append(s[:300])
    return out


# Returns: An English word without its ending (-ing, -ed, -es, -s), when three letters stay.
def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[:-len(suf)]
    return w


# Returns: The words of ``text`` that may tell which request is meant: English ones as before
#   (lower case, stemmed); a word with letters of another script as text_words gives it (accents
#   dropped from a Latin one, then stemmed; Chinese, Japanese and Korean as pairs of characters),
#   without the small words of any of the languages.
def _words(text: str) -> set[str]:
    out = set()
    for tok in plain(text).lower().split():
        if tok.isascii():
            for w in re.findall(r"[a-z0-9']+", tok):
                if w not in _STOP and len(w) >= 2:
                    out.add(_stem(w))
            continue
        for w in text_words.words(tok):
            w = text_words.latin_folded(w)
            if w in _STOP or w in _STOP_OTHER or (len(w) < 2 and not text_words.is_cjk(w)):
                continue
            out.add(_stem(w) if w.isascii() else w)
    return {w for w in out if w not in _STOP_OTHER}


# Returns: (whether it names the request, whether it negates what it names, what it names) for
#   the way ``text`` (a person's message) asks to end a standing request; None when it does not.
def _ending(text: str) -> tuple[bool, bool, str] | None:
    low = " ".join(str(text or "").lower().split())
    for pattern, names, negates in FORGETS:
        m = re.search(pattern, low)
        if m is not None:
            return names, negates, (m.group("x") if names else "")
    said = plain(text)
    if _PLAIN_FORGET.search(said):
        return False, False, ""
    for pattern, negates in FORGETS_OTHER:
        m = pattern.search(said)
        if m is not None:
            return True, negates, said[:m.start()] + " " + said[m.end():]
    return None


# Returns: The id of the standing request in force (of ``active``, oldest first) that ``text``
#   (a person's message) plainly asks to end: "forget that" ends the latest one when it was kept
#   after ``since`` (the person's message before this one); "stop doing
#   X" and the like end the one X alone matches, sharing at least half of X's words and of
#   the request's. None when none is meant, or it is not plain which (then Haskap decides, with
#   forget_request); ``asks`` says whether it asks at all.
def forget_match(text: str, active: list[dict], since: float = 0.0) -> tuple[str | None, bool]:
    low = " ".join(str(text or "").lower().split())
    if any(re.search(n, low) for n in NOT_FORGETS) or NOT_FORGETS_OTHER.search(plain(text)):
        return None, False
    asked = _ending(text)
    if asked is None:
        return None, False
    names, negates, named = asked
    if not active:
        return None, True
    if not names:
        latest = active[-1]
        return (latest["id"] if float(latest.get("kept") or 0) >= since else None), True
    want = _words(named)
    if not want:
        return None, True
    scored = sorted(((len(want & _words(r["text"])), -k, r["id"])
                     for k, r in enumerate(active)
                     if not (negates and (re.search(NEGATIVE, r["text"].lower())
                                          or NEGATIVE_OTHER.search(plain(r["text"]))))),
                    reverse=True)
    if not scored:
        return None, True
    best, _k, rid = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    theirs = _words(next(r["text"] for r in active if r["id"] == rid))
    if best >= 1 and best > second and best * 2 >= len(want) and best * 2 >= len(theirs):
        return rid, True
    return None, True


# What the person said: called with each message they say (``text``, said at ``at``). Ends a
#   standing request the message plainly asks to end, and keeps the sentences that may be new
#   standing requests as proposed (for Haskap to confirm this turn).
# Returns: A line for Haskap's turn about what code did ("" when nothing).
def on_person_message(conv, text: str, at: float) -> str:
    cid, root = conv.id, conv.root
    # A run's output quoted in it (Fix it and try again) is not the person's words.
    text = own_words(text)
    active = ledger.standing(cid, root=root)
    with conv.mu:
        earlier = [m for m in conv.doc.get("messages") or [] if m.get("who") == "person"]
    since = float(earlier[-2].get("at") or 0) if len(earlier) >= 2 else 0.0
    rid, asks = forget_match(text, active, since)
    lines = []
    if rid is not None:
        r = ledger.forget(cid, rid, root=root)
        if r is not None:
            lines.append(f"Haskap's code ended standing request {rid} (“{r['text']}”) because "
                         "the person asked: do not follow it any more.")
    elif asks and active:
        lines.append("The person may be asking to end a standing request; if so, call "
                     "forget_request with its id.")
    found = [] if rid is not None else detect(text)
    ledger.update(cid, {"kind": "proposed", "items": [
        {"text": s, "said": ledger.said(at), "at": at} for s in found]}, root=root)
    return " ".join(lines)


# Returns: What Haskap is told this turn about standing requests: what code ended, and the
#   sentences that may be new ones (to confirm with remember_request); "" when nothing.
def note(conv, done: str = "") -> str:
    led = ledger.of(conv.id, root=conv.root)
    lines = [done] if done else []
    if led.get("proposed"):
        lines.append("The person's message may set a standing request: " + "; ".join(
            f"“{p['text']}”" for p in led["proposed"]) + ". If they mean it to hold from now "
            "on, call remember_request with their exact words; if not, ignore this.")
    return ("[Haskap's code] " + " ".join(lines) + "\n\n") if lines else ""


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[“”‘’\"']", "", str(text or "")).lower().split()).strip(" .!?;:,")


# Returns: The person's message whose words hold ``text`` (the latest), or None.
def person_source(conv, text: str) -> dict | None:
    want = _norm(text)
    if not want:
        return None
    with conv.mu:
        msgs = [m for m in conv.doc.get("messages") or [] if m.get("who") == "person"]
    return next((m for m in reversed(msgs) if want in _norm(own_words(m.get("text")))), None)


# ----------------------------------------------------------------- Haskap's tools

REMEMBER_SCHEMA = tools._obj({
    "text": {**tools._STR, "description": "The person's own words, exactly as they said them "
             "in one of their messages"},
    "kind": {"type": "string", "enum": ["standing", "decision"],
             "description": "standing (the default): a request that holds from now on in "
                            "this conversation; decision: something the person decided in the "
                            "chat"}}, ["text"])
FORGET_SCHEMA = tools._obj({"id": {**tools._STR, "description": "The standing request's id "
                                   "from the ledger (r1)"}}, ["id"])


# Returns: The standing-request tools of conversation ``conv``: remember_request and
#   forget_request.
def specs(conv) -> list[tools.Spec]:
    def remember_request(a: dict) -> tuple[str, bool]:
        text = " ".join(str(a.get("text") or "").split())
        kind = "decision" if a.get("kind") == "decision" else "standing"
        if not text or len(text) > 300:
            return "Give the person's words, at most 300 characters.", True
        src = person_source(conv, text)
        if src is None:
            return ("Not kept: those are not the person's words. Use their exact words from one "
                    "of their messages."), True
        at = float(src.get("at") or ledger._now())
        if kind == "decision":
            led = ledger.update(conv.id, {"kind": "decision", "text": text, "by": "person",
                                          "source": "chat", "at": at}, root=conv.root)
            return (f"Kept as decision {led.get('last')} (said {ledger.said(at)})."), False
        led = ledger.update(conv.id, {"kind": "standing", "text": text, "said": ledger.said(at),
                                      "said_at": at}, root=conv.root)
        return (f"Kept as standing request {led.get('last')} (said {ledger.said(at)}). Follow it "
                "in every plan from now on, naming it in each step it shapes (\"standing\"); do "
                "not mention it in the chat unless the person asks."), False

    def forget_request(a: dict) -> tuple[str, bool]:
        rid = str(a.get("id") or "").strip()
        r = ledger.forget(conv.id, rid, root=conv.root)
        if r is None:
            ids = ", ".join(f"{x['id']} (“{x['text']}”)"
                            for x in ledger.standing(conv.id, root=conv.root)) or "none"
            return f"There is no standing request {rid!r} in force; those in force: {ids}.", True
        return f"Ended standing request {rid} (“{r['text']}”); do not follow it any more.", False

    return [
        tools.Spec("remember_request", "Keep a standing request the person made (\"always run "
                   "the tests on PC 2\", \"never use paid models\"): it holds for the rest of "
                   "this conversation and Haskap lists it at the top of every turn. Use their "
                   "exact words. With kind decision, keep something the person decided in the "
                   "chat. Haskap checks the words are theirs.", REMEMBER_SCHEMA,
                   remember_request),
        tools.Spec("forget_request", "End one of the person's standing requests when they ask "
                   "you to (\"forget that\", \"stop doing X\"), by its id from the ledger.",
                   FORGET_SCHEMA, forget_request),
    ]


# Puts on each checked plan step of ``steps`` the standing requests its raw step says it
#   follows ("standing": ids such as "r1"), each as {id, text, said}: what the plan's graph
#   shows as "you asked on <date>". Nothing is said in the chat.
# Returns: The problems found (an id that is not a standing request in force).
def on_steps(conv, raw, steps: list[dict]) -> list[str]:
    raw = raw if isinstance(raw, list) else []
    named = {n: s.get("standing") for n, s in enumerate(raw, 1)
             if isinstance(s, dict) and s.get("standing")}
    if not named:
        return []
    active = {r["id"]: r for r in ledger.standing(conv.id, root=conv.root)}
    problems = []
    for s in steps:
        ids = named.get(s["n"])
        if ids is None:
            continue
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            problems.append(f"step {s['n']}: 'standing' lists standing request ids such as "
                            "\"r1\"")
            continue
        bad = [i for i in ids if i not in active]
        if bad:
            problems.append(f"step {s['n']}: {', '.join(bad)} is not a standing request in "
                            "force" + (f" (in force: {', '.join(active)})" if active else
                                       " (there are none)"))
            continue
        s["asked"] = [{"id": i, "text": active[i]["text"], "said": active[i]["said"]}
                      for i in dict.fromkeys(ids)]
        s["asked_words"] = "; ".join(f"you asked on {a['said']}" for a in s["asked"])
    return problems


__all__ = ("CUES", "CUES_OTHER", "detect", "forget_match", "note", "on_person_message", "on_steps",
           "person_source", "specs")
