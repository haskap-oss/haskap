# harness/voice/speakable.py
# Purpose: Turns a reply written for the chat into sentences to say aloud: no Markdown, code or links, numbers as words, and every word one the speech model's lexicon knows.
# Used by: harness.voice.speech_driver (copied beside it into the confined speech driver's
#   folder, so it imports only the standard library), harness.voice.call (the captions),
#   tests/voice/test_voice_speakable.py.
#
# Kokoro, as sherpa-onnx 2.0 reads it, says only the words of its lexicon (lexicon-us-en.txt:
# about 180,000 words) and skips any other. So a word it does not know is rewritten into pieces
# it does: "Godogen" becomes "go-do-gen" (the engine reads a hyphenated word part by part), a
# possessive "Haskap's" the plural of its pieces, a short capitalised acronym its letters
# ("API" becomes "a-p-i"); a word with no such pieces is spelled. Numbers become words. Each
# sentence keeps the words shown in the captions beside the words said.
# A sentence in Chinese (language_of) is kept as it is written: the engine reads it with its
# Chinese lexicon, and its rule FSTs say its numbers, dates and phone numbers as Chinese words;
# sentences end at Chinese full stops (。！？) too. A sentence in any other script is kept for
# the engine as well (never dropped as having no Latin letters).

from __future__ import annotations

import re

# The longest sentence said at once (characters); a longer one is cut at a comma or a space.
MAX_SENTENCE = 220
# A sentence shorter than this is said with the next one (fewer, more natural pauses).
MIN_SENTENCE = 24
_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_BIG = ((1_000_000_000, "billion"), (1_000_000, "million"), (1000, "thousand"))
_CODE_BLOCK = re.compile(r"```.*?(?:```|$)", re.DOTALL)
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\([^)\s]{1,500}\)")
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)
_PATH = re.compile(r"(?<!\w)(?:~?/|\./)[\w./-]{2,}|\b[\w.-]+/[\w./-]*\w|\b[\w-]+\.(?:py|js|ts|md|"
                   r"json|ya?ml|toml|txt|html|css|sh|csv|png|jpe?g|svg|pdf|lock|cfg|ini)\b")
# Words said otherwise than the lexicon's pieces would say them (Haskap's own and common ones
# in its replies).
SAY = {"haskap": "has-cap", "github": "git-hub", "json": "jay-son", "yaml": "yam-ul",
       "sql": "sequel", "oss": "o-s-s", "cli": "c-l-i", "ui": "u-i", "url": "u-r-l",
       "urls": "u-r-ls", "macos": "mac-o-s", "linux": "lin-ux", "kokoro": "kokoro"}
_WORD = re.compile(r"[A-Za-z][A-Za-z'’]*(?:-[A-Za-z][A-Za-z'’]*)*")
# Han characters (CJK Unified Ideographs and Extension A, and the compatibility block).
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


# Returns: The language a sentence is said in: "zh" when it holds Han characters, else "en".
def language_of(sentence: str) -> str:
    return "zh" if _HAN.search(sentence or "") else "en"


# Returns: n (0 to 999,999,999,999) in words ("forty-two"; "one thousand two hundred").
def number_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " hundred" + (" " + number_words(n % 100) if n % 100 else "")
    for size, word in _BIG:
        if n >= size:
            return (number_words(n // size) + " " + word
                    + (" " + number_words(n % size) if n % size else ""))
    return str(n)


# Returns: text with its numbers as words: 42 -> forty-two, 3.5 -> three point five,
#   1,200 -> one thousand two hundred, $5 -> five dollars, 20% -> twenty percent,
#   2nd -> second (1st to 3rd, and th for the rest), 12:30 -> twelve thirty.
def say_numbers(text: str) -> str:
    def money(m: re.Match) -> str:
        whole = int(m.group(1).replace(",", ""))
        cents = int((m.group(2) or "0").ljust(2, "0")[:2])
        out = number_words(whole) + (" dollar" if whole == 1 else " dollars")
        return out + (f" and {number_words(cents)} cents" if cents else "")

    def ordinal(m: re.Match) -> str:
        n = int(m.group(1))
        word = number_words(n)
        special = {"one": "first", "two": "second", "three": "third", "five": "fifth",
                   "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
        head, _, last = word.rpartition(" ")
        head2, dash, last2 = last.rpartition("-")
        if last2 in special:
            last2 = special[last2]
        elif last2.endswith("y"):
            last2 = last2[:-1] + "ieth"
        else:
            last2 += "th"
        return (head + " " if head else "") + head2 + dash + last2

    def plain_number(m: re.Match) -> str:
        whole, frac = m.group(1).replace(",", ""), m.group(2)
        if len(whole) > 12:
            return " ".join(_ONES[int(d)] for d in whole)
        out = number_words(int(whole))
        if frac:
            out += " point " + " ".join(_ONES[int(d)] for d in frac)
        return out

    text = re.sub(r"\$(\d[\d,]*)(?:\.(\d{1,2}))?\b", money, text)
    text = re.sub(r"\b(\d{1,2}):(\d\d)\b",
                  lambda m: number_words(int(m.group(1))) + " " + (
                      "o'clock" if m.group(2) == "00" else
                      ("oh " + _ONES[int(m.group(2))]) if m.group(2)[0] == "0"
                      else number_words(int(m.group(2)))), text)
    text = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", ordinal, text)
    text = re.sub(r"\b(\d+)\s?[x×]\s?(\d+)\b", r"\1 by \2", text)
    text = re.sub(r"(\d[\d,]*(?:\.\d+)?)\s?%", lambda m: m.group(1) + " percent", text)
    text = re.sub(r"\b(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\b", plain_number, text)
    return text


# Returns: text written for the chat (Markdown) as plain words to say: code blocks, links and
#   addresses named rather than read (a file's path is named in what is said, prepare), Markdown's marks, list bullets and table rules
#   left out, one space between words.
def plain(text: str) -> str:
    text = _CODE_BLOCK.sub(" (the code is in the chat) ", str(text or ""))
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link in the chat", text)
    text = re.sub(r"`([^`\n]{1,80})`", r"\1", text)
    text = re.sub(r"`[^`]*`", " ", text)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"[|:\-\s]+", line) and "-" in line:
            continue                              # a table's rule
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^(?:[-*+•]|\d{1,3}[.)])\s+", "", line)
        line = line.replace("|", ", ")
        if line and not re.search(r"[.!?:;,。！？；：，、]$", line):
            line += "."
        lines.append(line)
    text = " ".join(lines)
    text = re.sub(r"(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    text = text.replace("&", " and ").replace("’", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"[\"<>{}\[\]\\^=+#*_~@]", " ", text)
    text = re.sub(r"\s*\(\s*\)\s*", " ", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    text = re.sub(r"([.!?])[.!?]+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


# Returns: text split into sentences to say one at a time: at . ! ? (not inside a number or
#   after a one-letter initial), a short one joined to the next, a long one cut at a comma,
#   semicolon or space before MAX_SENTENCE.
def sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[\"'(0-9]|[^\W\d_a-z])|(?<=[。！？])", text)
             if p.strip()]
    out: list[str] = []
    for p in parts:
        while len(p) > MAX_SENTENCE:
            cut = max(p.rfind(", ", 0, MAX_SENTENCE), p.rfind("; ", 0, MAX_SENTENCE))
            if cut < MAX_SENTENCE // 3:
                cut = p.rfind(" ", 0, MAX_SENTENCE)
            if cut <= 0:
                cut = MAX_SENTENCE
            out.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        if p:
            out.append(p)
    merged: list[str] = []
    for s in out:
        # (Never two languages in one: each is said by a voice of its own language.)
        if merged and len(merged[-1]) < MIN_SENTENCE and len(merged[-1]) + len(s) < MAX_SENTENCE \
                and language_of(merged[-1]) == language_of(s):
            merged[-1] = merged[-1] + " " + s
        else:
            merged.append(s)
    return merged


# Returns: The pieces that spell word (lower case) at the least cost, or None when there are
#   none: a word of known two letters or more (or "a", "i") costs 2, any other single letter
#   (said by its name) 5, so whole pieces win and a lone letter comes in only to finish a word.
#   Longer pieces win a tie.
def pieces(word: str, known) -> list[str] | None:
    n = len(word)
    if n > 40:
        return None
    best: list[tuple[int, list[str]] | None] = [None] * (n + 1)
    best[0] = (0, [])
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(n, i, -1):
            piece = word[i:j]
            whole = (len(piece) >= 2 or piece in ("a", "i")) and piece in known
            if not whole and not (len(piece) == 1 and piece.isalpha()):
                continue
            cost = best[i][0] + (2 if whole else 5)
            if best[j] is None or cost < best[j][0]:
                best[j] = (cost, best[i][1] + [piece])
    found = best[n]
    # Spelled out letter by letter is no better than the letters themselves.
    return found[1] if found is not None and found[0] < 5 * n else None


# Returns: word as words the lexicon knows: itself when known (in any case), its pieces joined
#   by hyphens, the plural of its pieces for a possessive, its letters for a short capitalised
#   acronym or a word with no pieces.
def known_form(word: str, known) -> str:
    low = word.lower().replace("’", "'")
    if low in SAY:
        return SAY[low]
    if low.endswith("'s") and low[:-2] in SAY:
        return SAY[low[:-2]] + "s"
    if low in known:
        return word
    if "-" in low:
        return "-".join(known_form(p, known) for p in low.split("-") if p)
    if len(word) <= 5 and word.isupper() and word.isalpha():
        return "-".join(low)
    if low.endswith("'s") and len(low) > 2:
        base = low[:-2]
        if base + "s" in known:
            return base + "s"
        found = pieces(base, known)
        if found:
            last = found[-1] + "s"
            return "-".join(found[:-1] + [last if last in known else found[-1]])
        return known_form(base, known)
    found = pieces(low.replace("'", ""), known)
    if found:
        return "-".join(found)
    return "-".join(c for c in low if c.isalpha())


# Returns: [(shown, said)] for text: each sentence as the captions show it and as it is said
#   (numbers as words, every word one the lexicon knows; known=None keeps the words as they
#   are).
def prepare(text: str, known=None) -> list[tuple[str, str]]:
    out = []
    for shown in sentences(plain(text)):
        said = _PATH.sub("a file", shown)
        # (A Chinese sentence's numbers are the engine's rule FSTs' to say, in Chinese.)
        if language_of(said) == "en":
            said = say_numbers(said)
        if known is not None:
            said = _WORD.sub(lambda m: known_form(m.group(0), known), said)
        said = re.sub(r"\s+", " ", said).strip()
        if re.search(r"[^\W\d_]", said):
            out.append((shown, said))
    return out
