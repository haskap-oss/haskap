# harness/voice/call_actions.py
# Purpose: Approvals and run changes said on a voice call ("approve it", "go on", "raise the limit to 7 dollars", "fix it", "merge it", "move tests to PC 2", "stop the run", "pause the run"): what the person said read as one of them (strictly: a whole short command, never a guess; in English all of them, in the call's other languages the most common ones), what it means for the conversation's run now said back in one sentence that ends "Shall I?" (in the person's language, harness.ui.words), their answer read as yes, no or unclear (in English or any of the call's other languages: de, es, fr, pt, hi, ja, ko, zh), and, only on a yes, the action taken through exactly the server path the card's button takes.
# Used by: harness.voice.call (Call.route, Call.confirm and the job that answers a pending
#   action), harness.voice.call_tools (Haskap's ask_to_do tool, for words the strict reading
#   does not catch: a command in another language that is not one of _COMMANDS_X, a limit or a
#   step said in another language), tests/voice/test_voice_call_run.py,
#   tests/voice/test_voice_call_words.py.
#
# The paths, each the one a button of the chat takes (so approval mode, R3 always asking, push
# always asking and the spending cap apply the same way):
#   approve (the Done card)         harness.ui.run_finish.act {"action": "approve"}
#   approve / go on (a decision)    harness.ui.host_runs.decide {"decision": "approve"}
#   approve (a browser's login)     harness.ui.host_runs.approve_action {"decision": "approve"}
#   approve (a call request)        harness.voice.call.Call.decide (the stage's Approve)
#   go on / raise the limit         harness.ui.host_runs.resume {"max_usd"}
#   go on at the plan's reset       harness.ui.run_finish.act {"action": "schedule"}
#   fix it                          harness.ui.run_finish.act {"action": "fix" | "rerun"}
#   merge it                        harness.ui.run_finish.act {"action": "merge"}
#   move a step to a machine        harness.ui.host_runs.propose, then answer_proposal (Apply)
#   stop / pause the run            harness.ui.host_runs.stop / pause
# Nothing here acts without the person's yes: plan() only says what would be done; execute() is
# called by the call only after answer() read a clear yes to that one sentence.

from __future__ import annotations

import re
import secrets
import time
import unicodedata

from harness.ui.words import N_, known_saying, saying, saying_text, tr

# How long a sentence that waits for a yes stays open (seconds); after that it is dropped.
PENDING_SECONDS = 180.0
# An answer of at most this many words that is neither yes nor no is asked again; a longer one
#   is the person moving on (nothing is done).
UNCLEAR_WORDS = 8
ACTIONS = ("approve", "go_on", "raise_limit", "fix", "merge", "move_step", "stop_run",
           "pause_run")

_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
            "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
            "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
            "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100}
# Words before and after a command that change nothing ("okay Haskap, approve it please").
_HEAD = re.compile(r"^(?:(?:ok(?:ay)?|so|right|alright|all right|well|hey|yes|yeah|now|then|"
                   r"haskap|please|and|great|good|perfect|cool|nice|(?:that |it )?looks good|"
                   r"sounds good)[\s,.!]+)*"
                   r"(?:(?:can|could|would|will) you\s+|go ahead and\s+|let'?s\s+|"
                   r"i want you to\s+|i'?d like you to\s+|please\s+)*")
_TAIL = re.compile(r"(?:[\s,]+(?:please|now|then|for me|thanks|thank you|haskap|right now))*"
                   r"[\s.!?]*$")
_COMMANDS = [
    ("raise_limit", re.compile(
        r"(?:raise|increase|up|bump|lift|set|make|put)(?: up)? (?:the |its |it'?s |my |your )?"
        r"(?:spending |run'?s? |money )?(?:limit|cap|budget|maximum)(?: (?:up )?(?:to|at))? "
        r"(?P<amt>.+)|(?:raise|increase|bump) it(?: up)? to (?P<amt2>.+)")),
    ("move_step", re.compile(
        r"(?:move|put|send|shift|run) (?:the )?(?P<step>[\w .'’-]+?)(?: step)? "
        r"(?:to|on|onto|over to) (?:the )?(?P<machine>[\w .'’-]+)")),
    ("stop_run", re.compile(r"(?:stop|end|cancel|kill|halt|abort) (?:the |this |that )?run")),
    ("pause_run", re.compile(r"pause(?: (?:it|the run|this run|that run))?")),
    ("merge", re.compile(r"merge(?: (?:it|that|this|the (?:pull request|pr|change|branch)|"
                         r"(?:pull request |pr )?(?:number )?#?\d+))?")),
    ("fix", re.compile(r"(?:fix|repair) (?:it|that|this|the (?:check|checks|test|tests|failure|"
                       r"conflict|problem|pull request|pr))(?: and try again)?|"
                       r"try (?:it )?again")),
    ("approve", re.compile(r"(?:approve|accept)(?: (?:it|this|that|them|the "
                           r"(?:run|change|changes|step|plan|pull request|pr|result|work)))?")),
    ("go_on", re.compile(r"go on|carry on|continue|keep going|move on|resume(?: (?:it|the run))?|"
                         r"let it (?:go on|continue|carry on|run|keep going)|"
                         r"go on (?:with it|to the next step)")),
]
_YES = (r"(?:yes|yeah|yep|yup|yes please|sure|sure thing|of course|ok|okay|do it|go ahead|"
        r"go for it|please do|correct|that'?s right|right|absolutely|definitely|confirm|"
        r"confirmed|i do|you may|please)")
_NO = (r"(?:no|nope|nah|no thanks|no thank you|don'?t|do not|don'?t do it|cancel|cancel it|"
       r"stop|not now|not yet|wait|hold on|never mind|nevermind|forget it|leave it)")
# A clear yes and a clear no in each other language the call speaks (harness.ui.words: de, es,
#   fr, pt, hi, ja, ko, zh), each a whole answer or a part of one ("ja, bitte", "はい、お願いします").
#   Only words that mean yes (or no) on their own: none that can also mean "no thanks" or "maybe"
#   (ja いいです, 大丈夫; ko 괜찮아요; fr c'est bon; pt pode ser; hi जी alone, also "pardon?"),
#   and a no that holds a yes word ("जी नहीं", "बिलकुल नहीं", "不可以") is a no phrase of its own.
#   Written with accents: read as _fold reads what was said.
_YES_X = (
    # German
    "ja", "jawohl", "jap", "jep", "ja bitte", "ja gerne", "genau", "klar", "na klar", "sicher",
    "gerne", "gern", "bitte", "mach das", "mach es", "mach's", "machs", "mach das bitte",
    "mach mal", "machen sie das", "los", "leg los", "in ordnung", "einverstanden", "richtig",
    "stimmt", "auf jeden fall", "natürlich", "selbstverständlich", "bestätigt", "ich bestätige",
    # French
    "oui", "ouais", "ouaip", "oui merci", "s'il vous plaît", "s'il te plaît",
    "bien sûr", "d'accord", "vas-y", "allez-y", "fais-le", "faites-le", "exactement",
    "volontiers", "absolument", "tout à fait", "entendu", "je confirme", "confirmé", "si",
    # Spanish
    "sí", "claro", "claro que sí", "por supuesto", "vale", "dale", "adelante", "hazlo",
    "de acuerdo", "está bien", "correcto", "exacto", "venga", "por favor", "sí por favor",
    "confirmo", "desde luego",
    # Portuguese
    "sim", "pode", "pode sim", "pode fazer", "pode ir", "com certeza", "isso", "isso mesmo",
    "certo", "faça", "faça isso", "faz isso", "vai em frente", "tá bom", "está bem",
    "beleza", "claro que sim", "confirmo",
    # Hindi (and as Whisper writes it in Latin letters)
    "हाँ", "हां", "हाँ जी", "हां जी", "जी हाँ", "जी हां", "ठीक है", "बिलकुल", "बिल्कुल",
    "ज़रूर", "जरूर", "करो", "कर दो", "कीजिए", "कर दीजिए", "हाँ करो", "हां करो", "सही है",
    "haan", "haan ji", "ji haan", "theek hai", "thik hai", "bilkul", "zaroor", "kar do",
    # Japanese
    "はい", "ええ", "うん", "お願いします", "お願い", "どうぞ", "やって", "やってください",
    "そうして", "そうしてください", "了解", "了解です", "オッケー", "もちろん", "進めて",
    "進めてください", "承知しました",
    # Korean
    "네", "예", "응", "그래", "그래요", "좋아", "좋아요", "좋습니다", "해", "해 줘", "해줘",
    "해 주세요", "해주세요", "그렇게 해", "그렇게 해 줘", "그렇게 해 주세요", "물론", "물론이죠",
    "부탁해요", "진행해", "진행해 주세요", "맞아요", "맞아",
    # Chinese
    "是", "是的", "好", "好的", "好啊", "行", "可以", "对", "对的", "没问题", "当然", "确定",
    "请", "做吧", "去做吧", "同意", "嗯好",
)
_NO_X = (
    # German
    "nein", "nee", "nö", "ne", "nein danke", "nicht", "nicht jetzt", "noch nicht", "lieber nicht",
    "bitte nicht", "stopp", "halt", "warte", "moment", "abbrechen", "lass es", "lass das",
    "vergiss es", "mach das nicht", "auf keinen fall",
    # French
    "non", "non merci", "pas maintenant", "pas encore", "attends", "attendez", "arrête",
    "arrêtez", "annule", "annulez", "laisse tomber", "laissez tomber", "ne le fais pas",
    "ne le faites pas", "surtout pas",
    # Spanish
    "no gracias", "no lo hagas", "espera", "para", "detente", "cancela", "cancelar",
    "todavía no", "aún no", "ahora no", "déjalo", "olvídalo", "mejor no",
    # Portuguese
    "não", "não obrigado", "não obrigada", "agora não", "ainda não", "espere", "espera aí",
    "pare", "cancele", "cancela", "deixa", "deixa pra lá", "esquece", "não faça isso",
    "melhor não",
    # Hindi
    "नहीं", "नही", "ना", "जी नहीं", "नहीं जी", "मत करो", "मत कीजिए", "रुको", "रुकिए",
    "रुक जाओ", "अभी नहीं", "रहने दो", "रद्द करो", "बिलकुल नहीं", "बिल्कुल नहीं", "ठहरो",
    "nahi", "nahin", "ji nahi", "mat karo", "ruko", "abhi nahi", "rehne do",
    # Japanese
    "いいえ", "いや", "いえ", "やめて", "やめてください", "だめ", "ダメ", "待って",
    "待ってください", "ちょっと待って", "ううん", "いいや", "キャンセル", "しないで", "やらないで", "まだ",
    "結構です",
    # Korean
    "아니", "아니요", "아니오", "아뇨", "아니야", "싫어", "싫어요", "하지 마", "하지마",
    "하지 마세요", "그만", "그만해", "그만하세요", "멈춰", "취소", "잠깐", "잠깐만", "잠깐만요",
    "아니에요", "아닙니다", "기다려", "기다려 주세요", "나중에",
    "안 돼", "안돼", "안 해", "됐어요", "됐어",
    # Chinese
    "不", "不是", "不要", "请不要", "不用", "不行", "不可以", "不好", "别", "算了", "取消", "等等",
    "等一下", "停", "先别", "还不要",
)
# Scripts written with no spaces between words (Han, kana): one of their answers may follow
#   another with nothing between ("はいお願いします", "好的好的").
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f"
# What may stand between the parts of one answer: a pause (a space, or a comma or full stop of
#   any of the languages) or, between two Han or kana characters, nothing.
_SEP = rf"(?:[\s,.!、，。！…¡।]+|(?<=[{_CJK}])(?=[{_CJK}]))"
# The ends of a sentence stripped before reading it.
_ENDS = " .!?,。！？、，…¡¿।"


# Returns: text with the accents of Latin letters taken off ("sí" -> "si", "não" -> "nao"),
#   every other script as it is (Devanagari's marks, kana's voicing kept), in NFC.
def _fold(text: str) -> str:
    t = unicodedata.normalize("NFD", text)
    t = re.sub(r"(?<=[A-Za-z])[\u0300-\u036f]+", "", t)
    return unicodedata.normalize("NFC", t)


def _norm(text: str) -> str:
    t = str(text or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return _fold(" ".join(t.split()).strip(_ENDS))


# Returns: A regex alternative for each phrase (folded; between its words any run of spaces or
#   commas: "nein, danke"; longest first, so a longer phrase is tried before a word in it).
def _alts(phrases) -> str:
    folded = sorted({_fold(p.lower()) for p in phrases}, key=len, reverse=True)
    return "|".join(r"[\s,]+".join(map(re.escape, p.split())) for p in folded)


_YES_ANY = rf"(?:{_YES[3:-1]}|{_alts(_YES_X)})"
_NO_ANY = rf"(?:{_NO[3:-1]}|{_alts(_NO_X)})"
_YES_ALL = re.compile(rf"^{_YES_ANY}(?:{_SEP}{_YES_ANY})*$")
_NO_ALL = re.compile(rf"^{_NO_ANY}(?:{_SEP}{_NO_ANY})*$")
# Haskap's name as the speech-to-text writes it in each script, left out of an answer.
_NAME = re.compile(r"\bhaskap\b|ハスカップ|하스캅|हैस्कैप|哈斯卡普")

# The commands the strict reading knows in each other language the call speaks: the most common
#   ones only (approve, go on, fix, merge, stop or pause the run), each a whole short phrase as
#   it is said (with the ones the call's own sentences quote: "Say “genehmige es” first"). A
#   limit, a step to move, or anything longer goes to Haskap's turn (its ask_to_do tool).
_COMMANDS_X = {
    "approve": (
        "genehmigen", "genehmige", "genehmige es", "genehmige das", "genehmigen sie es",
        "freigeben", "gib es frei",
        "approuver", "approuve", "approuvez", "approuve-le", "approuvez-le", "approuve ça",
        "valider", "valide", "validez", "valide-le", "validez-le",
        "aprobar", "aprueba", "apruébalo", "apruébala", "aprueba eso",
        "aprovar", "aprova", "aprove", "aprova isso", "aprove isso", "pode aprovar",
        "स्वीकृत करो", "स्वीकृत करें", "स्वीकृत कर दो", "मंज़ूर करो", "मंजूर करो", "अप्रूव करो",
        "approve karo",
        "承認", "承認して", "承認してください", "承認お願いします",
        "승인", "승인해", "승인해 줘", "승인해 주세요", "승인하세요",
        "批准", "批准它", "批准吧", "请批准", "通过", "通过吧"),
    "go_on": (
        "weiter", "mach weiter", "weitermachen", "fortsetzen", "setz fort", "setze fort",
        "continue", "continuez", "continuer", "reprends", "reprenez",
        "continúa", "continuar", "sigue", "seguir", "reanuda", "reanudar",
        "continue", "continua", "continuar", "siga", "segue", "retome", "retoma",
        "जारी रखो", "जारी रखें", "आगे बढ़ो", "आगे बढ़ें", "continue karo",
        "続けて", "続けてください", "続行", "続行して", "再開", "再開して",
        "계속", "계속해", "계속해 줘", "계속해 주세요", "계속하세요", "재개", "재개해",
        "继续", "继续吧", "继续运行"),
    "fix": (
        "beheben", "behebe es", "behebe das", "reparier es", "repariere es",
        "corriger", "corrige", "corrigez", "corrige-le", "corrigez-le", "corrige ça",
        "corregir", "corrige", "corrígelo", "arréglalo",
        "corrigir", "corrija", "corrige", "corrija isso", "conserte", "conserta",
        "ठीक करो", "ठीक करें", "इसे ठीक करो", "इसे ठीक करें", "ठीक कर दो", "fix karo",
        "修正して", "修正してください", "直して", "直してください",
        "고쳐", "고쳐 줘", "고쳐 주세요", "수정해", "수정해 줘", "수정해 주세요",
        "修复", "修复它", "修复吧", "修一下"),
    "merge": (
        "mergen", "merge es", "merge den pull-request", "zusammenführen", "führ ihn zusammen",
        "fusionner", "fusionne", "fusionnez", "fusionne-la", "fusionnez-la",
        "fusionnez la pull request", "fusionne la pull request",
        "fusionar", "fusiona", "fusiónala", "fusiona la pull request",
        "mesclar", "mescla", "mescle", "mescle o pull request", "faz o merge", "faça o merge",
        "मर्ज करो", "मर्ज करें", "मर्ज कर दो", "merge karo",
        "マージ", "マージして", "マージしてください", "プルリクエストをマージして",
        "병합", "병합해", "병합해 줘", "병합해 주세요", "머지해", "머지해 줘",
        "合并", "合并吧", "合并它", "合并拉取请求"),
    "stop_run": (
        "stopp den lauf", "stoppe den lauf", "lauf stoppen", "brich den lauf ab",
        "lauf abbrechen", "beende den lauf",
        "arrête l'exécution", "arrêtez l'exécution", "arrêter l'exécution",
        "detén la ejecución", "deten la ejecucion", "para la ejecución", "detener la ejecución",
        "cancela la ejecución",
        "pare a execução", "para a execução", "parar a execução", "cancele a execução",
        "रन रोको", "रन रोकें", "रन रोक दो", "रन बंद करो", "रन बंद करें",
        "実行を停止", "実行を停止して", "実行を停止してください", "実行を止めて",
        "実行を止めてください",
        "실행 중지", "실행 중지해", "실행 중지해 줘", "실행을 중지해", "실행을 중지해 줘",
        "실행을 중지해 주세요", "실행 멈춰", "실행을 멈춰",
        "停止运行", "停止这次运行", "终止运行"),
    "pause_run": (
        "pausieren", "pausiere", "pausiere den lauf", "lauf pausieren", "pausiere es",
        "pause", "mets en pause", "mettez en pause", "mets l'exécution en pause",
        "mettez l'exécution en pause",
        "pausa", "pausar", "pausa la ejecución", "pausar la ejecución",
        "pausa a execução", "pause a execução", "pausar a execução",
        "रन पॉज़ करो", "रन पॉज़ करें", "पॉज़ करो", "पॉज़ करें", "रन रोककर रखो",
        "一時停止", "一時停止して", "一時停止してください", "実行を一時停止",
        "実行を一時停止して", "実行を一時停止してください",
        "일시 중지", "일시 중지해", "일시 중지해 줘", "일시 중지해 주세요", "실행 일시 중지",
        "실행을 일시 중지해", "실행을 일시 중지해 줘", "실행을 일시 중지해 주세요",
        "暂停", "暂停吧", "暂停运行"),
}


# Returns: phrase as the strict reading compares it: folded, lower case, without spaces when
#   it has a letter of a script that is not Latin ("실행 중지" and "실행중지" are one).
def _key(phrase: str) -> str:
    t = _fold(phrase.lower().replace("’", "'"))
    t = " ".join(t.split())
    return t.replace(" ", "") if re.search(r"[^\x00-ɏ\s]", t) else t


_BY_PHRASE = {_key(p): a for a, phrases in _COMMANDS_X.items() for p in phrases}
# Words before and after a command in the other languages that change nothing ("bitte",
#   "por favor", "s'il vous plaît", "请", "吧").
_HEAD_X = re.compile(r"^(?:(?:okay|ok|bitte|por favor|s'il (?:te|vous) plait|kripya)[\s,]+|"
                     r"(?:请|कृपया|ハスカップ|하스캅)[\s,、，]*)*")
_TAIL_X = re.compile(r"(?:[\s,]+(?:bitte|por favor|s'il (?:te|vous) plait|jetzt|maintenant|"
                     r"ahora|agora|kripya)|[\s,、，]*(?:कृपया|प्लीज़|プリーズ|吧))*$")


# Returns: The words of text, lower case: each run of letters, digits and apostrophes (a
#   Devanagari word with its marks), and each Han or kana character on its own (they are
#   written with no spaces).
def words(text: str) -> list[str]:
    return _WORD.findall(str(text or "").lower())


_WORD = re.compile(rf"[{_CJK}]|(?:[^\W_{_CJK}]|['\u0900-\u097f])+")


# Returns: About how many words text says (two Han or kana characters count as one), for
#   UNCLEAR_WORDS.
def word_count(text: str) -> int:
    ws = words(text)
    cjk = sum(1 for w in ws if re.fullmatch(rf"[{_CJK}]", w))
    return len(ws) - cjk + (cjk + 1) // 2


# Returns: Dollars said as words or digits ("7", "$7.50", "seven dollars", "twenty five"), or
#   None when it is not an amount.
def amount(text: str) -> float | None:
    t = _norm(text).replace("$", " ")
    t = re.sub(r"\b(?:us |u\.s\. )?(?:dollars?|bucks|usd)\b", " ", t).strip()
    m = re.fullmatch(r"(\d{1,4}(?:\.\d{1,2})?)", t)
    if m:
        return float(m.group(1))
    words = [w for w in re.split(r"[\s-]+", t) if w and w != "and"]
    if not words or any(w not in _NUMBERS for w in words):
        return None
    total, part = 0, 0
    for w in words:
        n = _NUMBERS[w]
        if n == 100:
            part = max(1, part) * 100
        else:
            part += n
    total += part
    return float(total) if total else None


# Returns: The action ``text`` says, read strictly as one whole short command, or None:
#   {"action", "usd"?, "step"?, "machine"?, "soft"? (words that are also everyday talk: "go on",
#   "try again"; when nothing can be done they are talk)}. Anything else (a question about
#   merging, a longer sentence) is None: it goes to Haskap's turn as words. In English, all of
#   ACTIONS; in the other languages the call speaks, the commands of _COMMANDS_X, each a whole
#   phrase (a limit or a step to move said in them goes to Haskap's turn, its ask_to_do tool).
def parse(text: str) -> dict | None:
    t = _norm(text)
    if not t or len(t.split()) > 14:
        return None
    x = _TAIL_X.sub("", _HEAD_X.sub("", t)).strip(_ENDS)
    t = _TAIL.sub("", _HEAD.sub("", t)).strip(" ,.")
    for action, rx in _COMMANDS:
        m = rx.fullmatch(t)
        if not m:
            continue
        out: dict = {"action": action}
        if action == "go_on" or t.startswith("try"):
            # Also how a person asks someone to keep talking: an action only when the run has
            #   something to go on with (else it is talk, for Haskap's turn).
            out["soft"] = True
        if action == "raise_limit":
            out["usd"] = amount(m.group("amt") or m.group("amt2") or "")
        elif action == "move_step":
            step = m.group("step").strip(" '’")
            if step in ("it", "that", "this", "the run", "run"):
                return None
            out.update(step=step, machine=m.group("machine").strip(" '’"))
        return out
    action = _BY_PHRASE.get(_key(x))
    if action is None:
        return None
    return {"action": action, **({"soft": True} if action == "go_on" else {})}


# Returns: "yes", "no", or "" (unclear) for the person's answer to a sentence ending
#   "Shall I?", in English or another language the call speaks. Only a whole yes is a yes
#   ("yes but wait", "ja, aber warte", "はい、でも" are unclear), never a guess: a yes asked back
#   ("Yes?", "はい？", "जी?": "pardon?") is unclear too.
def answer(text: str) -> str:
    asked = str(text or "").rstrip(" .!。！").endswith(("?", "？"))
    t = _NAME.sub(" ", _norm(text))
    t = " ".join(t.split()).strip(_ENDS)
    if _YES_ALL.match(t):
        return "" if asked else "yes"
    if _NO_ALL.match(t):
        return "no"
    return ""


def _money(usd: float) -> str:
    return f"${usd:.0f}" if float(usd).is_integer() else f"${usd:.2f}"


# Returns: s (a saying, or plain text) as words in the language in force (english: as written).
def _said(s, english: bool = False) -> str:
    return saying_text(s, english) if isinstance(s, dict) else str(s or "")


# Returns: Two sentences said one after the other: with no space after a Chinese or Japanese
#   full stop or question mark, else with one.
def join(first: str, second: str) -> str:
    return first + ("" if first.endswith(("。", "？", "！")) else " ") + second


# Returns: text with its first letter a capital (a sentence that starts with a value: "the pull
#   request ...").
def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# Returns: The name the person knows run v by: the title of the plan it was started from (as its
#   start kept it), else the conversation's task (doc: its record), else its entry's name, else
#   "the run" (a saying, said in the person's language).
def _title(v: dict, doc: dict | None = None):
    from harness.ui import run_finish

    plan = str((v.get("plan") or {}).get("title") or "")
    task = str(((doc or {}).get("task") or {}).get("title") or "")
    return plan or task or run_finish._title(v) or known_saying(N_("the run{#a run with no name}"))


# Returns: What a run's browser wants to do, as a saying ("sign in to github.com"), as its card
#   says it (page/run_cards.js rcBrowserWhat); a reason of the run's own is as it wrote it.
def _browser_what(ba: dict):
    from urllib.parse import urlparse

    host = urlparse(str(ba.get("url") or "")).hostname or str(ba.get("url") or "")
    action = str(ba.get("action") or "")
    if action == "login":
        return (saying("sign in to {site}{#what a run's browser asks to do}", site=host) if host
                else known_saying(N_("sign in to a site{#what a run's browser asks to do}")))
    if action == "payment":
        return (saying("pay on {site}{#what a run's browser asks to do}", site=host) if host
                else known_saying(N_("pay on a site{#what a run's browser asks to do}")))
    if action == "purchase":
        return (saying("buy something on {site}{#what a run's browser asks to do}", site=host)
                if host else
                known_saying(N_("buy something on a site{#what a run's browser asks to do}")))
    if ba.get("what"):
        return str(ba["what"])
    return (saying("go on on {site}{#what a run's browser asks to do}", site=host) if host
            else known_saying(N_("go on{#what a run's browser asks to do}")))


# Returns: The latest run of the conversation the call belongs to (doc: its record; read when
#   not given), as {"run_id"}, or None.
def _latest(call, doc: dict | None) -> dict | None:
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    return runs[-1] if runs else None


# Returns: plan()'s answer when it cannot be done now: why, said to the person (in their
#   language) and in English for Haskap's model.
def _no(say: dict) -> dict:
    return {"ok": False, "say": _cap(_said(say)), "en": _cap(_said(say, True)), "do": None}


# Returns: plan()'s answer for action do: the sentence say (a saying) then "Shall I?" (ask:
#   False when say is already the question, as a decision before one step is: "Go on to
#   “tests”?"), in the person's language and in English; what (a saying: a few words, "merge
#   pull request #12") with a capital first letter, for the call's tile and the Timeline; and
#   the line shown when it is dropped unanswered ("Nothing was done. Haskap didn't merge pull
#   request #12.").
def _ask(say: dict, what: dict, do: dict, ask: bool = True) -> dict:
    said, en = _cap(_said(say)), _cap(_said(say, True))
    undone = (tr("Nothing was done. Haskap didn't {what}.", what=_said(what)) if ask
              else tr("Nothing was done. Say it again when you want it."))
    return {"ok": True, "say": join(said, tr("Shall I?")) if ask else said,
            "en": en + (" Shall I?" if ask else ""), "what": _cap(_said(what)), "undone": undone,
            "do": do}


# Returns: What intent ({"action", ...}: parse's) means for the call's conversation now:
#   {"ok": True, "say": the one sentence ending "Shall I?" (or the card's own question, "Go on to
#   “tests”?", for a decision before one step), "en": it in English (for Haskap's model),
#   "what": it in a few words, "undone": the line if it is dropped, "do": what execute() takes}
#   or {"ok": False, "say": why it cannot be done now (said to the person), "en", "do": None}.
#   What is said is in the person's language (harness.ui.words). Reads only.
def plan(call, intent: dict, doc: dict | None = None) -> dict:
    from harness.ui import host_runs, run_finish

    action = str((intent or {}).get("action") or "")
    if action not in ACTIONS:
        return _no(saying("I can't do that by voice. Use the card in the chat."))
    if action == "approve":
        with call.mu:
            reqs = [r for r in call.requests.values() if r["state"] == "waiting"]
        if reqs:
            r = reqs[-1]
            m = call.member(r.get("member") or "")
            name = m.name if m else str(r.get("member") or "")
            say, what = {
                "start_run": (saying("I'll start the plan's run."),
                              saying("start the plan's run{#what Haskap would do}")),
                "pause_run": (saying("I'll pause the run."),
                              saying("pause the run{#what Haskap would do}")),
                "remove_member": (saying("I'll remove {name} from the call.", name=name),
                                  saying("remove {name} from the call{#what Haskap would do}",
                                         name=name))}[r["action"]]
            return _ask(say, what, {"route": "request", "request": r["id"]})
    if call.state is None:
        return _no(saying("I can't reach the run from this call. Use the run's card in the "
                          "chat."))
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    run = _latest(call, doc)
    if run is None:
        return _no(saying("There's no run in this conversation yet."))
    rid = str(run["run_id"])
    code, v = host_runs.view(call.state, rid)
    if code != 200:
        return _no(saying("I can't read the run right now. Its card in the chat has what it "
                          "needs."))
    t, can, f = _title(v, doc), v.get("can") or {}, v.get("finish") or {}
    stage = str(f.get("stage") or "")
    pr = f.get("pr") or {}
    number = pr.get("number")
    n = f"#{number}" if number else known_saying(N_("the pull request{#in a sentence}"))
    dec = v.get("decision") or {}
    step_go = can.get("decide") and dec.get("kind") == "step"

    def go_to(step) -> dict:
        return _ask(saying("Go on to “{step}”?", step=step),
                    saying("go on to “{step}”{#what Haskap would do}", step=step),
                    {"route": "decide", "run_id": rid, "body": {"decision": "approve", "note": ""},
                     "next": step, "title": t}, ask=False)

    if action == "approve":
        if v.get("browser_approval"):
            ba = v["browser_approval"]
            who = (v.get("entry") or {}).get("name") or known_saying(N_("its browser"))
            doing = _browser_what(ba)
            return _ask(saying("I'll let {who} {doing}.", who=who, doing=doing),
                        saying("let {who} {doing}{#what Haskap would do}", who=who, doing=doing),
                        {"route": "browser", "run_id": rid,
                         "body": {"id": ba.get("id"), "decision": "approve"}})
        if stage == "done":
            do = {"route": "finish", "run_id": rid, "body": {"action": "approve"}, "title": t}
            if run_finish.opens_pr(call.state, rid):
                return _ask(saying("I'll approve “{title}” and open the pull request.", title=t),
                            saying("approve “{title}” and open the pull request{#what Haskap "
                                   "would do}", title=t), do)
            return _ask(saying("I'll approve “{title}”.", title=t),
                        saying("approve “{title}”{#what Haskap would do}", title=t), do)
        if can.get("decide"):
            # (A decision before one step names that step, as its card does; the end of the run
            #   names the run.)
            if step_go:
                return go_to(dec.get("next"))
            return _ask(saying("I'll approve “{title}”.", title=t),
                        saying("approve “{title}”{#what Haskap would do}", title=t),
                        {"route": "decide", "run_id": rid,
                         "body": {"decision": "approve", "note": ""}, "next": "", "title": t})
        return _no(saying("There's nothing waiting for your approval right now."))

    if action == "go_on":
        if step_go:
            return go_to(dec.get("next"))
        b = v.get("budget")
        if b and can.get("resume"):
            usd = float(b.get("raise_to") or 0)
            return _ask(saying("I'll raise its limit to {usd} and let it go on.", usd=_money(usd)),
                        saying("raise its limit to {usd} and let it go on{#what Haskap would "
                               "do}", usd=_money(usd)),
                        {"route": "resume", "run_id": rid, "body": {"max_usd": f"{usd:g}"},
                         "usd": usd})
        pl = v.get("plan_limit")
        if pl and pl.get("reset_at"):
            at = str(pl.get("reset_words") or "")
            return _ask(saying("I'll let it go on by itself at {time}.", time=at),
                        saying("let it go on by itself at {time}{#what Haskap would do}", time=at),
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "schedule", "at": pl["reset_at"]}, "at": at})
        if can.get("resume"):
            k = (v.get("progress") or {}).get("n") or 1
            return _ask(saying("I'll resume “{title}” from step {n}.", title=t, n=k),
                        saying("resume “{title}” from step {n}{#what Haskap would do}", title=t,
                               n=k),
                        {"route": "resume", "run_id": rid, "body": {}})
        if can.get("decide"):
            return _no(saying("“{title}” is done and waits for your approval. Say “approve it” "
                              "to keep it.", title=t))
        if v.get("state") in ("running", "starting"):
            return _no(saying("It's already going."))
        return _no(saying("There's nothing to go on with right now."))

    if action == "raise_limit":
        usd = intent.get("usd")
        if not isinstance(usd, int | float) or usd <= 0:
            return _no(saying("How much should its limit be? Say a number of dollars."))
        if not can.get("resume"):
            if v.get("state") in ("running", "starting"):
                return _no(saying("Its limit can change only while it's paused. It pauses by "
                                  "itself at its limit, and then I can raise it."))
            return _no(saying("There's no limit to raise right now."))
        limit = float(v.get("max_usd") or 0)
        if usd <= limit:
            return _no(saying("That isn't more than its limit of {usd}. Say a bigger amount.",
                              usd=_money(limit)))
        if usd > host_runs.MAX_USD:
            return _no(saying("Its limit can be at most {usd}.", usd=_money(host_runs.MAX_USD)))
        return _ask(saying("I'll raise its limit to {usd} and let it go on.",
                           usd=_money(float(usd))),
                    saying("raise its limit to {usd} and let it go on{#what Haskap would do}",
                           usd=_money(float(usd))),
                    {"route": "resume", "run_id": rid, "body": {"max_usd": f"{float(usd):g}"},
                     "usd": float(usd)})

    if action == "fix":
        if stage in ("failed", "changes", "conflict"):
            return _ask(saying("I'll fix {pr} in a small new round that pushes to the same pull "
                               "request.", pr=n),
                        saying("fix {pr} in a small new round that pushes to the same pull "
                               "request{#what Haskap would do}", pr=n),
                        {"route": "finish", "run_id": rid, "body": {"action": "fix"}, "pr": n})
        fl = v.get("failure")
        if fl:
            # (Haskap's note for the new round: English, for the model.)
            note = ("The last round stopped: " + (fl.get("reason") or fl.get("title") or "")
                    + " Fix that and finish the task.")
            return _ask(saying("I'll fix it and try again in a new round."),
                        saying("fix it and try again in a new round{#what Haskap would do}"),
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "rerun", "node": fl.get("node") or "",
                                  "note": note}})
        return _no(saying("There's nothing to fix right now."))

    if action == "merge":
        if stage == "ready":
            do = {"route": "finish", "run_id": rid, "body": {"action": "merge"}, "pr": n}
            if number:
                return _ask(saying("I'll merge pull request #{number}.", number=number),
                            saying("merge pull request #{number}{#what Haskap would do}",
                                   number=number), do)
            return _ask(saying("I'll merge the pull request."),
                        saying("merge the pull request{#what Haskap would do}"), do)
        why = {"open": saying("{pr} can't be merged yet: GitHub's checks are still running.",
                              pr=n),
               "draft": saying("{pr} is a draft. Mark it ready for review on GitHub first.",
                               pr=n),
               "review": saying("{pr} needs an approving review on GitHub before it can be "
                                "merged.", pr=n),
               "failed": saying("{pr} failed a check, so it can't be merged. Say “fix it” to "
                                "fix it.", pr=n),
               "changes": saying("A reviewer asked for changes on {pr}. Say “fix it” to make "
                                 "them.", pr=n),
               "conflict": saying("{pr} conflicts with its base. Say “fix it” to fix it.", pr=n),
               "merged": saying("{pr} is merged already.", pr=n),
               "fixing": saying("{pr} is being fixed now.", pr=n),
               "done": saying("“{title}” isn't approved yet. Say “approve it” first.",
                              title=t)}.get(stage)
        return _no(why or saying("There's no pull request to merge yet."))

    if action == "move_step":
        from harness.ui import run_changes

        folder = host_runs.run_dir(call.state, rid)
        wf = run_changes._workflow(folder) if folder is not None else {}
        node = run_changes.find_step(wf, str(intent.get("step") or ""))
        if node is None:
            return _no(saying("This run has no step called “{step}”.",
                              step=str(intent.get("step") or "")))
        name = run_changes.step_name(node)
        m = run_changes.find_machine(str(intent.get("machine") or ""))
        if m is None:
            return _no(saying("There's no machine called {machine}. The machines are in "
                              "Settings, Machines.", machine=str(intent.get("machine") or "")))
        if folder is not None and node["id"] in run_changes.ran(folder):
            return _no(saying("“{step}” has run already, so it can't move now. It can run again "
                              "in a second round.", step=name))
        if v.get("state") in ("running", "starting"):
            return _no(saying("“{step}” can move only while the run is paused. Say “pause the "
                              "run” first.", step=name))
        return _ask(saying("I'll move “{step}” to {machine}.", step=name, machine=m["label"]),
                    saying("move “{step}” to {machine}{#what Haskap would do}", step=name,
                           machine=m["label"]),
                    {"route": "move", "run_id": rid,
                     "body": {"kind": "machine", "step": node["id"], "machine": m["id"]},
                     "step": name, "machine_name": m["label"]})

    if action == "stop_run":
        if not can.get("stop"):
            return _no(saying("The run isn't running now, so there's nothing to stop."))
        return _ask(saying("I'll stop “{title}” now, keeping what it made so far.", title=t),
                    saying("stop “{title}” now, keeping what it made so far{#what Haskap would "
                           "do}", title=t),
                    {"route": "stop", "run_id": rid})
    if not can.get("pause"):
        return _no(saying("The run isn't running now, so there's nothing to pause.")
                   if not v.get("pause_asked") else
                   saying("It already pauses when this step ends."))
    return _ask(saying("I'll pause “{title}” when the step running now ends.", title=t),
                saying("pause “{title}” when the step running now ends{#what Haskap would do}",
                       title=t),
                {"route": "pause", "run_id": rid})


# Returns: What an English sentence said back would do, in a few words ("I'll merge pull request
#   #12. Shall I?" -> "Merge pull request #12"; "Go on to “tests”?" -> "Go on to “tests”"), for a
#   planned answer that does not give its own (plan() gives "what" in the person's language).
def what(say: str) -> str:
    s = re.sub(r"\s*Shall I\?\s*$", "", str(say or "").strip())
    s = re.sub(r"^I'll\s+", "", s).rstrip(".?! ")
    return s[:1].upper() + s[1:]


# Returns: A pending action for the call: {"id", "say", "en", "what", "undone", "do", "at",
#   "asked"} (plan()'s words, kept as they were said).
def pending(planned: dict) -> dict:
    return {"id": secrets.token_hex(5), "say": planned["say"],
            "en": planned.get("en") or planned["say"],
            "what": planned.get("what") or what(planned["say"]),
            "undone": planned.get("undone", ""), "do": planned["do"], "at": time.time(),
            "asked": 0}


# Returns: Why a route refused (its error, already in the person's language, or "it was
#   refused"), as a sentence.
def _err(out: dict) -> str:
    why = str((out or {}).get("error") or tr("it was refused")).strip()
    return _cap(why) + ("" if why.endswith((".", "!", "?", "。", "！", "？", "।")) else ".")


# Takes action ``do`` (plan()'s) for the call, through the button's own path, once the person
#   said yes. Returns: (done, what Haskap says about it, in the person's language).
def execute(call, do: dict) -> tuple[bool, str]:
    from harness.ui import host_runs, run_finish

    route, rid, body = do.get("route"), str(do.get("run_id") or ""), do.get("body") or {}
    state = call.state
    try:
        if route == "request":
            code, out = call.decide(str(do.get("request") or ""), True)
            req = out.get("request") or {}
            return (code < 300 and req.get("state") == "done",
                    tr("Done.") if code < 300 and req.get("state") == "done"
                    else tr("I couldn't do that: {why}", why=_err(out)))
        if route == "finish":
            code, out = run_finish.act(state, rid, body)
        elif route == "decide":
            code, out = host_runs.decide(state, rid, body)
        elif route == "resume":
            code, out = host_runs.resume(state, rid, body)
        elif route == "browser":
            code, out = host_runs.approve_action(state, rid, body)
        elif route == "stop":
            code, out = host_runs.stop(state, rid)
        elif route == "pause":
            code, out = host_runs.pause(state, rid)
        elif route == "move":
            code, out = host_runs.propose(state, rid, body)
            if code < 300:
                pid = (out.get("proposal") or {}).get("id")
                code, out = host_runs.answer_proposal(state, rid,
                                                      {"id": pid, "decision": "approve"})
                rec = out.get("proposal") or {}
                if code >= 300:
                    # (Not applied: the card is closed, so nothing waits half done.)
                    host_runs.answer_proposal(state, rid, {"id": pid, "decision": "not_now"})
                elif rec.get("status") != "approved":
                    return False, tr("I couldn't move it: {why}",
                                     why=_err({"error": rec.get("why")}))
        else:
            return False, tr("I can't do that by voice. Use the card in the chat.")
    except Exception as exc:  # noqa: BLE001 - said on the call, never lost
        return False, tr("I couldn't do that: {why}", why=_err({"error": str(exc)[:300]}))
    if code >= 300:
        return False, tr("I couldn't do that: {why}", why=_err(out))
    return True, _done_words(route, do, body, out)


# Returns: What Haskap says once action ``do`` (route, its body and the route's answer out) is
#   done, in one or two short sentences, in the person's language.
def _done_words(route: str, do: dict, body: dict, out: dict) -> str:
    title = _said(do.get("title"))
    if route == "finish":
        a = body.get("action")
        if a == "approve":
            return (tr("Done. I approved “{title}”. I'll open the pull request once the change "
                       "is on its branch.", title=title) if out.get("open_pr")
                    else tr("Done. I approved “{title}”.", title=title))
        if a == "merge":
            return tr("Done. {words}", words=str(out.get("words") or "")
                      or tr("I merged {pr}.", pr=_said(do.get("pr"))))
        if a == "fix":
            return tr("Done. A small new round is fixing it now, and it pushes to the same pull "
                      "request.")
        if a == "rerun":
            return tr("Done. A new round is fixing it now.")
        if a == "schedule":
            return tr("Done. It goes on by itself at {time}.", time=str(do.get("at") or ""))
    if route == "decide":
        return (tr("Done. It goes on to “{step}”.", step=str(do.get("next")))
                if do.get("next") else tr("Done. I approved “{title}”.", title=title))
    if route == "resume":
        return (tr("Done. Its limit is {usd} now, and it goes on.", usd=_money(do["usd"]))
                if do.get("usd") else tr("Done. It goes on."))
    if route == "move":
        return tr("Done. “{step}” runs on {machine} now.", step=str(do.get("step")),
                  machine=str(do.get("machine_name")))
    if route == "stop":
        return (tr("It's already stopping.") if out.get("already_stopping")
                else tr("Done. I stopped the run. What it made so far is kept."))
    if route == "pause":
        return tr("Done. {words}", words=str(out.get("words") or "")
                  or tr("It pauses when the step running now ends."))
    return tr("Done. {words}", words=str(out.get("words") or ""))


__all__ = ("ACTIONS", "PENDING_SECONDS", "UNCLEAR_WORDS", "amount", "answer", "execute",
           "join", "parse", "pending", "plan", "word_count", "words")
