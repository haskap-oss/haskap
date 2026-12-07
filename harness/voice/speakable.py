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
# A sentence in Spanish, French, Italian, Brazilian Portuguese or Hindi (language_of: Hindi by
# its Devanagari, the others by their small words when the person's language is that one) is
# kept as written too, its numbers left to eSpeak NG to say in that language: the separate
# eSpeak NG program (harness.voice.espeak_phonemizer) gives its phonemes, and kokoro_phonemes
# writes them in Kokoro's own symbols, as Kokoro's pipeline does (hexgrad/misaki's EspeakG2P,
# Apache-2.0). What a reply's code, links and files are called is said in its language.
# A sentence in Japanese (kana; or kanji when the person's language is Japanese) is kept as
# written too, for misaki's Japanese reader in the speech driver, which says its numbers.
# A sentence in German (by its small words, when the person's language is German) or Korean (by
# its Hangul) is for Supertonic, which reads letters: a German sentence's numbers become German
# words first (Supertonic says digits unreliably in German: "5. Mai", "14:30"); a Korean one is
# kept as written (Supertonic reads Korean numbers with their counters). A sentence in Arabic
# (by its letters) or Indonesian (by its small words, when the person's language is Indonesian)
# is for Supertonic too, its numbers written as words of its language first (Supertonic reads
# Arabic digits wrongly, and Indonesian times and decimals: "14.30", "3,5"). A sentence in
# Hebrew letters is "he", for the Hebrew voice, its numbers written as Hebrew words first (its
# G2P leaves digits out). Where Supertonic is not installed (without), a German or Indonesian
# sentence is said as English is; an Arabic or Korean one keeps its language (no voice here says
# it).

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
# (An address ends before the punctuation that ends its sentence.)
_URL = re.compile(r"(?:\bhttps?://|\bwww\.)\S+?(?=[.,;:!?)]*(?:\s|$))", re.IGNORECASE)
# (A file name's edges are ASCII ones: beside Japanese or Chinese, "main.pyを" names main.py.)
_PATH = re.compile(r"(?<!\w)(?:~?/|\./)[\w./-]{2,}|\b[\w.-]+/[\w./-]*\w|(?<![A-Za-z0-9_-])"
                   r"[A-Za-z0-9_-]+\.(?:py|js|ts|md|json|ya?ml|toml|txt|html|css|sh|csv|png|jpe?g|"
                   r"svg|pdf|lock|cfg|ini)(?![A-Za-z0-9_])")
# Words said otherwise than the lexicon's pieces would say them (Haskap's own and common ones
# in its replies).
SAY = {"haskap": "has-cap", "github": "git-hub", "json": "jay-son", "yaml": "yam-ul",
       "sql": "sequel", "oss": "o-s-s", "cli": "c-l-i", "ui": "u-i", "url": "u-r-l",
       "urls": "u-r-ls", "macos": "mac-o-s", "linux": "lin-ux", "kokoro": "kokoro"}
_WORD = re.compile(r"[A-Za-z][A-Za-z'’]*(?:-[A-Za-z][A-Za-z'’]*)*")
# Han characters (CJK Unified Ideographs and Extension A, and the compatibility block).
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


# Hiragana and katakana (with their half-width forms): Japanese.
_KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
# Devanagari (Hindi).
_DEVANAGARI = re.compile(r"[\u0900-\u097f]")
# Hangul (Korean): syllables, jamo and compatibility jamo.
_HANGUL = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
# Arabic letters (the Arabic block and its supplements and presentation forms) and Hebrew ones.
_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
_HEBREW = re.compile(r"[\u0590-\u05ff\ufb1d-\ufb4f]")
# The languages said by Supertonic (harness.voice.supertonic), when it is installed.
SUPERTONIC = ("de", "ko", "ar", "id")
# The languages said through eSpeak NG, by the code harness.runtime.language gives them, each
# with the eSpeak NG voice Kokoro's pipeline asks for (misaki: Portuguese is Brazil's).
ESPEAK = {"es": "es", "fr": "fr-fr", "hi": "hi", "it": "it", "pt": "pt-br"}
# Small words that say which language a sentence in Latin letters is in (none in two lists).
_SMALL = {
    "en": {"the", "is", "are", "and", "of", "to", "it", "that", "this", "for", "with", "you",
           "was", "have", "has", "be", "on", "we", "will", "can", "your", "what", "which",
           "would", "there", "they", "from", "or", "at", "an", "my", "i", "do", "does", "did",
           "not", "if", "all", "but", "should", "now", "here", "just", "like", "so"},
    "es": {"el", "la", "los", "las", "y", "es", "un", "una", "por", "para", "con", "del",
           "al", "lo", "como", "más", "pero", "sus", "su", "está", "son", "que", "en", "de",
           "se", "no", "ya", "muy", "también", "hay", "este", "esta", "eso", "quieres", "puedo"},
    "fr": {"le", "la", "les", "des", "du", "et", "est", "un", "une", "que", "qui", "dans",
           "pour", "pas", "sur", "avec", "vous", "nous", "ce", "il", "elle", "sont", "je", "au",
           "aux", "mais", "ou", "cette", "votre", "être", "fait", "de", "en", "ne"},
    "it": {"il", "lo", "la", "gli", "le", "di", "che", "e", "è", "un", "una", "per", "non",
           "con", "sono", "del", "della", "nel", "si", "ho", "ha", "ma", "questo", "anche",
           "come", "più", "alla", "dei", "delle", "vuoi", "posso", "in"},
    "pt": {"o", "a", "os", "as", "do", "da", "dos", "das", "que", "e", "é", "um", "uma",
           "para", "com", "não", "em", "no", "na", "se", "por", "mais", "você", "são", "isso",
           "este", "esta", "mas", "ao", "foi", "tem", "de", "quer", "posso"},
    "de": {"der", "die", "und", "ist", "nicht", "ich", "sie", "ein", "eine", "einen",
           "mit", "auf", "für", "den", "dem", "zu", "von", "sich", "auch", "wir", "dir",
           "im", "sind", "wird", "kann", "oder", "aber", "wenn", "noch", "nur", "schon", "hat",
           "haben", "bitte", "jetzt", "dass", "werden", "diese", "dieser", "ihre", "ihr",
           "möchtest", "soll", "habe", "keine", "kein", "wurde", "alle", "beim", "zum", "zur"},
    "id": {"yang", "dan", "ke", "dari", "ini", "itu", "untuk", "dengan", "tidak", "akan",
           "saya", "anda", "kamu", "kita", "kami", "sudah", "belum", "bisa", "apakah",
           "adalah", "pada", "juga", "atau", "tetapi", "karena", "jika", "sekarang", "lagi",
           "semua", "dalam", "oleh", "harus", "ingin", "tolong", "berhasil", "berkas", "ada"},
}
_LETTERS = re.compile(r"[^\W\d_]+")
# What a reply's code, links and files are called when said, in each language said.
_WORDS = {
    "en": ("(the code is in the chat)", "a link in the chat", "a file"),
    "es": ("(el código está en el chat)", "un enlace en el chat", "un archivo"),
    "fr": ("(le code est dans le chat)", "un lien dans le chat", "un fichier"),
    "it": ("(il codice è nella chat)", "un link nella chat", "un file"),
    "pt": ("(o código está no chat)", "um link no chat", "um arquivo"),
    "hi": ("(कोड चैट में है)", "चैट में एक लिंक", "एक फ़ाइल"),
    "zh": ("（代码在聊天中）", "聊天中的一个链接", "一个文件"),
    "ja": ("（コードはチャットにあります）", "チャットのリンク", "ファイル"),
    "de": ("(der Code steht im Chat)", "ein Link im Chat", "eine Datei"),
    "ko": ("(코드는 채팅에 있습니다)", "채팅의 링크", "파일"),
    "ar": ("(الشيفرة في المحادثة)", "رابط في المحادثة", "ملف"),
    "he": ("(הקוד נמצא בצ'אט)", "קישור בצ'אט", "קובץ"),
    "id": ("(kodenya ada di obrolan)", "tautan di obrolan", "sebuah berkas"),
}


# Returns: The language a sentence is said in: "ja" when it holds kana (or Han characters when the
#   person's language is Japanese), "zh" when it holds Han characters, "hi" when it holds
#   Devanagari, "ko" when it holds Hangul, "ar" when it holds Arabic letters, "he" when it holds
#   Hebrew ones, the person's language (hint, one of _SMALL) when it
#   is in Latin letters
#   and its small words are not more English than that language's, else "en". A sentence with
#   no such small words at all is English when the English lexicon (known) has every word.
def language_of(sentence: str, hint: str = "", known=None) -> str:
    sentence = sentence or ""
    if _KANA.search(sentence):
        return "ja"
    if _HAN.search(sentence):
        return "ja" if hint == "ja" else "zh"
    if _DEVANAGARI.search(sentence):
        return "hi"
    if _HANGUL.search(sentence):
        return "ko"
    if _ARABIC.search(sentence):
        return "ar"
    if _HEBREW.search(sentence):
        return "he"
    if hint in _SMALL and hint != "en":
        words = [w.lower() for w in _LETTERS.findall(sentence)]
        mine = sum(w in _SMALL[hint] for w in words)
        english = sum(w in _SMALL["en"] for w in words)
        if not mine and not english and known is not None and words \
                and all(w in known for w in words):
            return "en"
        if mine >= english or (mine and english <= 1 and len(words) > 6):
            return hint
    return "en"


# Returns: eSpeak NG's phonemes (IPA, multi-letter phonemes tied with "^") in the symbols
#   Kokoro reads: misaki's EspeakG2P map (a^ɪ -> I, t^ʃ -> ʧ, ...), the remaining ties and
#   hyphens left out, a Devanagari full stop (danda) as ".".
def kokoro_phonemes(ps: str) -> str:
    for old, new in _E2M:
        ps = ps.replace(old, new)
    return ps.replace("^", "").replace("-", "").replace("।", ".").replace("॥", ".")


_E2M = sorted({"a^ɪ": "I", "a^ʊ": "W", "d^z": "ʣ", "d^ʒ": "ʤ", "e^ɪ": "A", "o^ʊ": "O",
               "ə^ʊ": "Q", "s^s": "S", "t^s": "ʦ", "t^ʃ": "ʧ", "ɔ^ɪ": "Y"}.items())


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


_DE_ONES = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun",
            "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn",
            "achtzehn", "neunzehn"]
_DE_TENS = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig",
            "neunzig"]
_DE_MONTHS = ("januar", "februar", "märz", "april", "mai", "juni", "juli", "august",
              "september", "oktober", "november", "dezember", "jan", "feb", "mär", "apr", "jun",
              "jul", "aug", "sep", "sept", "okt", "nov", "dez")
# The words after which "5." is an ordinal ("am 5. Mai", "der 3. Versuch").
_DE_BEFORE_ORDINAL = ("am", "vom", "zum", "beim", "im", "dem", "den", "der", "die", "das",
                      "seit", "ab", "bis", "jeder", "jede", "jedes", "jeden", "ihr", "ihre",
                      "sein", "seine", "mein", "meine", "dein", "deine", "unser", "unsere")
# A German ordinal's full stop, kept while a text is split into sentences (sentences).
ORDINAL_DOT = "\u2024"


# Returns: n (0 to 999,999,999,999) in German words ("einundzwanzig"; "eintausend
#   zweihundertvierunddreißig"); in_word: n inside a longer word (1 is "ein", not "eins").
def german_words(n: int, in_word: bool = False) -> str:
    if n == 1:
        return "ein" if in_word else "eins"
    if n < 20:
        return _DE_ONES[n]
    if n < 100:
        one, ten = n % 10, _DE_TENS[n // 10]
        return (german_words(one, True) + "und" + ten) if one else ten
    if n < 1000:
        rest = n % 100
        return german_words(n // 100, True) + "hundert" + (german_words(rest) if rest else "")
    if n < 1_000_000:
        rest = n % 1000
        return german_words(n // 1000, True) + "tausend" + (" " + german_words(rest) if rest
                                                             else "")
    for size, one, many in ((1_000_000_000, "Milliarde", "Milliarden"),
                            (1_000_000, "Million", "Millionen")):
        if n >= size:
            k, rest = n // size, n % size
            head = "eine " + one if k == 1 else german_words(k) + " " + many
            return head + (" " + german_words(rest) if rest else "")
    return str(n)


# Returns: The German ordinal of n with its ending ("fünften"): erst, dritt, siebt, acht and
#   -t below 20, -st from 20.
def _german_ordinal(n: int, ending: str) -> str:
    special = {1: "erst", 3: "dritt", 7: "siebt", 8: "acht"}
    if n in special:
        return special[n] + ending
    word = german_words(n).replace(" ", "")
    return word + ("st" if n >= 20 else "t") + ending


# Returns: text (German) with its ordinal full stops kept from ending a sentence: "5." after a
#   word of _DE_BEFORE_ORDINAL or before a month is "5" ORDINAL_DOT.
def german_ordinals(text: str) -> str:
    def mark(m: re.Match) -> str:
        before, num, after = m.group(1), m.group(2), m.group(3)
        if before.lower() in _DE_BEFORE_ORDINAL or after.lower().rstrip(".") in _DE_MONTHS:
            return f"{before} {num}{ORDINAL_DOT} {after}"
        return m.group(0)
    return re.sub(r"(\w+) (\d{1,3})\. ([A-Za-zÄÖÜäöüß]+\.?)", mark, text)


# Returns: a German sentence with its numbers as German words: 25 -> fünfundzwanzig,
#   1.234 -> eintausend zweihundertvierunddreißig, 3,5 -> drei Komma fünf, 2.0.3 -> zwei Punkt
#   null Punkt drei, 14:30 -> vierzehn Uhr dreißig, 5. Mai -> fünften Mai, 20% -> zwanzig
#   Prozent, 5 € / €5 / $5 -> fünf Euro / Dollar, a year 1100-1999 as neunzehnhundert..., and
#   1 before a noun as ein or eine.
def german_numbers(text: str) -> str:
    feminine = re.compile(r"(?:e|ung|heit|keit|ion|tät|schaft|ei|ik|ur)$")

    # (After der, die or das and their like the ending is -e: "der dritte Versuch"; else -en:
    # "am fünften Mai".)
    def ordinal(m: re.Match) -> str:
        before = (m.group(1) or "").strip().lower()
        ending = "e" if before in ("der", "die", "das", "jede", "jeder", "jedes", "ihre",
                                   "seine", "meine", "deine", "unsere") else "en"
        return (m.group(1) or "") + _german_ordinal(int(m.group(2)), ending)

    def time(m: re.Match) -> str:
        h, mi = int(m.group(1)), int(m.group(2))
        return german_words(h) + " Uhr" + (" " + german_words(mi) if mi else "")

    def money(m: re.Match, unit: str) -> str:
        whole = int(m.group(1).replace(".", ""))
        cents = int((m.group(2) or "0").ljust(2, "0")[:2])
        return german_words(whole) + " " + unit + (f" {german_words(cents)}" if cents else "")

    def one(m: re.Match) -> str:
        noun = m.group(1)
        return ("eine " if feminine.search(noun.lower()) else "ein ") + noun

    def plain_number(m: re.Match) -> str:
        raw = m.group(0)
        if re.fullmatch(r"\d+(?:\.\d+){2,}", raw):
            return " Punkt ".join(german_words(int(x)) if len(x) < 13 else x
                                  for x in raw.split("."))
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
            return german_words(int(raw.replace(".", "")))
        whole, _sep, frac = raw.partition("," if "," in raw else ".")
        if len(whole) > 12:
            return " ".join(_DE_ONES[int(d)] for d in whole)
        n = int(whole)
        if not frac and 1100 <= n <= 1999:
            rest = n % 100
            return german_words(n // 100, True) + "hundert" + (german_words(rest) if rest
                                                                else "")
        out = german_words(n)
        if frac:
            out += " Komma " + " ".join(_DE_ONES[int(d)] for d in frac)
        return out

    text = re.sub(r"(\w+\s+)?\b(\d{1,3})" + ORDINAL_DOT, ordinal, text)
    text = re.sub(r"\b(\d{1,2}):(\d\d)\b(?:\s*Uhr\b)?", time, text)
    text = re.sub(r"€\s?(\d[\d.]*)(?:,(\d{1,2}))?\b", lambda m: money(m, "Euro"), text)
    text = re.sub(r"\b(\d[\d.]*)(?:,(\d{1,2}))?\s?€", lambda m: money(m, "Euro"), text)
    text = re.sub(r"\$(\d[\d.]*)(?:,(\d{1,2}))?\b", lambda m: money(m, "Dollar"), text)
    text = re.sub(r"(\d(?:[\d.,]*\d)?)\s?%", lambda m: m.group(1) + " Prozent", text)
    text = re.sub(r"\b1 ([A-ZÄÖÜ][a-zäöüß]+)", one, text)
    text = re.sub(r"\b\d+(?:[.,]\d+)*\b", plain_number, text)
    return text


_ID_ONES = ["nol", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan",
            "sembilan"]


# Returns: n (0 or more) in Indonesian words ("dua puluh lima", "seribu dua ratus").
def indonesian_words(n: int) -> str:
    if n < 10:
        return _ID_ONES[n]
    if n < 20:
        return {10: "sepuluh", 11: "sebelas"}.get(n) or _ID_ONES[n - 10] + " belas"
    if n < 100:
        return _ID_ONES[n // 10] + " puluh" + (" " + _ID_ONES[n % 10] if n % 10 else "")
    for size, one, many in ((10**12, "satu triliun", "triliun"), (10**9, "satu miliar", "miliar"),
                            (10**6, "satu juta", "juta"), (1000, "seribu", "ribu"),
                            (100, "seratus", "ratus")):
        if n >= size:
            k, rest = divmod(n, size)
            head = one if k == 1 else indonesian_words(k) + " " + many
            return head + (" " + indonesian_words(rest) if rest else "")
    return str(n)


# Returns: text (an Indonesian sentence) with its numbers as Indonesian words: a time ("14:30",
#   "pukul 14.30"), money (Rp, $), a percentage, a decimal with its comma ("3,5"), thousands
#   with their dots ("1.000"), and any other whole number.
def indonesian_numbers(text: str) -> str:
    def time(m: re.Match) -> str:
        h, mi = int(m.group(2)), int(m.group(3))
        return (m.group(1) or "") + indonesian_words(h) + (" " + indonesian_words(mi) if mi else "")

    def number(raw: str) -> str:
        whole, _sep, frac = raw.partition(",")
        whole = whole.replace(".", "")
        if len(whole) > 15:
            return " ".join(_ID_ONES[int(d)] for d in whole)
        out = indonesian_words(int(whole))
        if frac:
            out += " koma " + " ".join(_ID_ONES[int(d)] for d in frac)
        return out

    text = re.sub(r"((?:pukul|jam)\s+)(\d{1,2})[.:](\d\d)\b", time, text, flags=re.IGNORECASE)
    text = re.sub(r"()\b(\d{1,2}):(\d\d)\b", time, text)
    text = re.sub(r"\bRp\.?\s?(\d[\d.]*(?:,\d+)?)", lambda m: number(m.group(1)) + " rupiah", text)
    text = re.sub(r"\$(\d[\d.]*(?:,\d+)?)", lambda m: number(m.group(1)) + " dolar", text)
    text = re.sub(r"(\d(?:[\d.,]*\d)?)\s?%", lambda m: number(m.group(1)) + " persen", text)
    return re.sub(r"\b\d{1,3}(?:\.\d{3})+(?:,\d+)?\b|\b\d+(?:,\d+)?\b",
                  lambda m: number(m.group(0)), text)


_AR_ONES = ["صفر", "واحد", "اثنان", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة", "ثمانية", "تسعة",
            "عشرة"]
_AR_TENS = ["", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون", "ثمانون", "تسعون"]
_AR_HUNDREDS = ["", "مائة", "مائتان", "ثلاثمائة", "أربعمائة", "خمسمائة", "ستمائة", "سبعمائة",
                "ثمانمائة", "تسعمائة"]
# (Each scale: its one, its two, its plural for 3 to 10, its form for 11 and up.)
_AR_SCALES = ((10**9, ("مليار", "ملياران", "مليارات", "مليار")),
              (10**6, ("مليون", "مليونان", "ملايين", "مليون")),
              (1000, ("ألف", "ألفان", "آلاف", "ألف")))
# Arabic-Indic and Eastern Arabic-Indic digits, as the Western ones.
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")


# Returns: n (0 or more) in Arabic words, as a number is said on its own (masculine,
#   nominative: "خمسة وعشرون", "ثلاثة آلاف ومائتان").
def arabic_words(n: int) -> str:
    if n <= 10:
        return _AR_ONES[n]
    if n < 20:
        return {11: "أحد عشر", 12: "اثنا عشر"}.get(n) or _AR_ONES[n - 10] + " عشر"
    if n < 100:
        return (_AR_ONES[n % 10] + " و" if n % 10 else "") + _AR_TENS[n // 10]
    if n < 1000:
        rest = n % 100
        return _AR_HUNDREDS[n // 100] + (" و" + arabic_words(rest) if rest else "")
    for size, (one, two, few, many) in _AR_SCALES:
        if n >= size:
            k, rest = divmod(n, size)
            head = (one if k == 1 else two if k == 2 else
                    arabic_words(k) + " " + (few if k <= 10 else many))
            return head + (" و" + arabic_words(rest) if rest else "")
    return str(n)


# Returns: text (an Arabic sentence) with its numbers as Arabic words: its digits read whichever
#   way they are written (٢٥ or 25), a time ("14:30"), money ($), a percentage, a decimal, and
#   thousands with their commas.
def arabic_numbers(text: str) -> str:
    text = text.translate(_AR_DIGITS)

    def number(raw: str) -> str:
        whole, _sep, frac = raw.replace(",", "").partition(".")
        if len(whole) > 12:
            return " ".join(_AR_ONES[int(d)] for d in whole)
        out = arabic_words(int(whole))
        if frac:
            out += " فاصلة " + " ".join(_AR_ONES[int(d)] for d in frac)
        return out

    def time(m: re.Match) -> str:
        h, mi = int(m.group(1)), int(m.group(2))
        return arabic_words(h) + (" و" + arabic_words(mi) + " دقيقة" if mi else "")

    text = re.sub(r"\b(\d{1,2}):(\d\d)\b", time, text)
    text = re.sub(r"\$\s?(\d[\d,]*(?:\.\d+)?)", lambda m: number(m.group(1)) + " دولار", text)
    text = re.sub(r"(\d(?:[\d.,]*\d)?)\s?[%٪]", lambda m: number(m.group(1)) + " بالمئة", text)
    return re.sub(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", lambda m: number(m.group(0)), text)


# Hebrew's counting numbers (feminine, as a number is said on its own) and its tens and
# hundreds.
_HE_ONES = ["אפס", "אחת", "שתיים", "שלוש", "ארבע", "חמש", "שש", "שבע", "שמונה", "תשע", "עשר"]
_HE_TEENS = ["", "אחת עשרה", "שתים עשרה", "שלוש עשרה", "ארבע עשרה", "חמש עשרה", "שש עשרה",
             "שבע עשרה", "שמונה עשרה", "תשע עשרה"]
_HE_TENS = ["", "", "עשרים", "שלושים", "ארבעים", "חמישים", "שישים", "שבעים", "שמונים", "תשעים"]
_HE_HUNDREDS = ["", "מאה", "מאתיים", "שלוש מאות", "ארבע מאות", "חמש מאות", "שש מאות",
                "שבע מאות", "שמונה מאות", "תשע מאות"]
_HE_THOUSANDS = ["", "אלף", "אלפיים", "שלושת אלפים", "ארבעת אלפים", "חמשת אלפים", "ששת אלפים",
                 "שבעת אלפים", "שמונת אלפים", "תשעת אלפים", "עשרת אלפים"]


# Returns: The parts of n (0 < n) in Hebrew, largest first ("מאה", "עשרים", "חמש").
def _hebrew_parts(n: int) -> list[str]:
    out: list[str] = []
    for size, one, two, name in ((10**9, "מיליארד", "שני מיליארד", "מיליארד"),
                                 (10**6, "מיליון", "שני מיליון", "מיליון")):
        if n >= size:
            k, n = divmod(n, size)
            out.append(one if k == 1 else two if k == 2 else hebrew_words(k) + " " + name)
    if n >= 1000:
        k, n = divmod(n, 1000)
        out.append(_HE_THOUSANDS[k] if k <= 10 else hebrew_words(k) + " אלף")
    if n >= 100:
        k, n = divmod(n, 100)
        out.append(_HE_HUNDREDS[k])
    if 10 < n < 20:
        out.append(_HE_TEENS[n - 10])
    elif n >= 20:
        out.append(_HE_TENS[n // 10])
        if n % 10:
            out.append(_HE_ONES[n % 10])
    elif n:
        out.append(_HE_ONES[n])
    return out


# Returns: n (0 or more) in Hebrew words, "and" (ו) before the last part ("מאה עשרים וחמש").
def hebrew_words(n: int) -> str:
    parts = _hebrew_parts(n) if n else [_HE_ONES[0]]
    if len(parts) > 1:
        parts[-1] = "ו" + parts[-1]
    return " ".join(parts)


# Returns: text (a Hebrew sentence) with its numbers as Hebrew words: a time ("14:30"), money
#   ($, ₪), a percentage, a decimal, thousands with their commas, and any other whole number.
def hebrew_numbers(text: str) -> str:
    def number(raw: str) -> str:
        whole, _sep, frac = raw.replace(",", "").partition(".")
        if len(whole) > 12:
            return " ".join(_HE_ONES[int(d)] for d in whole)
        out = hebrew_words(int(whole))
        if frac:
            out += " נקודה " + " ".join(_HE_ONES[int(d)] for d in frac)
        return out

    def time(m: re.Match) -> str:
        h, mi = int(m.group(1)), int(m.group(2))
        return hebrew_words(h) + (" ו" + hebrew_words(mi) + " דקות" if mi else "")

    text = re.sub(r"\b(\d{1,2}):(\d\d)\b", time, text)
    text = re.sub(r"\$\s?(\d[\d,]*(?:\.\d+)?)", lambda m: number(m.group(1)) + " דולר", text)
    text = re.sub(r"₪\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?₪",
                  lambda m: number(m.group(1) or m.group(2)) + " שקלים", text)
    text = re.sub(r"(\d(?:[\d.,]*\d)?)\s?%", lambda m: number(m.group(1)) + " אחוז", text)
    return re.sub(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", lambda m: number(m.group(0)), text)


# Returns: text written for the chat (Markdown) as plain words to say: code blocks, links and
#   addresses named rather than read (a file's path is named in what is said, prepare), Markdown's marks, list bullets and table rules
#   left out, one space between words.
def plain(text: str, lang: str = "en") -> str:
    code, link, _file = _WORDS.get(lang, _WORDS["en"])
    text = _CODE_BLOCK.sub(f" {code} ", str(text or ""))
    text = _LINK.sub(r"\1", text)
    text = _URL.sub(link, text)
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
        if line and not re.search(r"[.!?:;,。！？；：，、।॥）؟،؛]$", line):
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
def sentences(text: str, hint: str = "") -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?؟])\s+(?=[\"'(0-9¿¡]|[^\W\d_a-z])|(?<=[。！？])|"
                                         r"(?<=[।॥])\s*", text)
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
                and language_of(merged[-1], hint) == language_of(s, hint):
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


# Returns: The language a whole reply is in, for what its code, links and files are called:
#   the person's language (hint) when the reply is in it (language_of), else English.
def reply_language(text: str, hint: str = "") -> str:
    if hint in ("zh", "hi", "ja", "ko", "ar", "he"):
        return hint if language_of(text, hint) == hint else "en"
    return language_of(text, hint) if hint in _WORDS else "en"


# Returns: [(shown, said)] for text: each sentence as the captions show it and as it is said
#   (numbers as words, every word one the lexicon knows; known=None keeps the words as they
#   are). hint is the person's language (harness.runtime.language), which a sentence in Latin
#   letters may be in (language_of).
def prepare(text: str, known=None, hint: str = "") -> list[tuple[str, str]]:
    return [(shown, said) for shown, said, _lang in prepare_in(text, known, hint)]


# Returns: shown (a sentence) said as an English one is: its files named, its numbers as words
#   and its words the lexicon's (known=None keeps them).
def english(shown: str, known=None) -> str:
    said = say_numbers(_PATH.sub(_WORDS["en"][2], shown))
    if known is not None:
        said = _WORD.sub(lambda m: known_form(m.group(0), known), said)
    return re.sub(r"\s+", " ", said).strip()


# Returns: [(shown, said, language)] as prepare, each with the language it is said in: an
#   English sentence's numbers become words and its words the lexicon's; a German one's numbers
#   German words; a sentence in another language is kept as it is written (its numbers are said
#   by eSpeak NG, Supertonic, or the engine's Chinese rule FSTs). without: languages that cannot
#   be said here (Supertonic's, when it is not installed): a German sentence is then said as
#   English is.
def prepare_in(text: str, known=None, hint: str = "",
               without=()) -> list[tuple[str, str, str]]:
    out = []
    reply = reply_language(text, hint)
    if reply in without:
        reply = "en"
    words = plain(text, reply)
    if hint == "de":
        words = german_ordinals(words)
    for raw in sentences(words, hint):
        shown = raw.replace(ORDINAL_DOT, ".")
        lang = language_of(shown, hint, known)
        if lang in ("de", "id") and lang in without:
            lang = "en"
        if lang == "en":
            said = english(shown, known)
        elif lang == "de":
            said = german_numbers(_PATH.sub(_WORDS["de"][2], raw))
        elif lang == "ar":
            said = arabic_numbers(_PATH.sub(_WORDS["ar"][2], shown))
        elif lang == "id":
            said = indonesian_numbers(_PATH.sub(_WORDS["id"][2], shown))
        elif lang == "he":
            said = hebrew_numbers(_PATH.sub(_WORDS["he"][2], shown))
        else:
            said = _PATH.sub(_WORDS.get(lang, _WORDS["en"])[2], shown)
            if lang == "zh" and known is not None:
                # (The English words in a Chinese sentence, as the English lexicon knows them.)
                said = _WORD.sub(lambda m: known_form(m.group(0), known), said)
        said = re.sub(r"\s+", " ", said).strip()
        if re.search(r"[^\W\d_]", said):
            out.append((shown, said, lang))
    return out
