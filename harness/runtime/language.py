# harness/runtime/language.py
# Purpose: The person's language (Settings, System, Language): which one Haskap's agents answer
#   in and voice input listens for. "Automatic" follows the browser's language, which the page
#   sends with every request (HEADER, beside the time zone's). Haskap's page, Help and the
#   server's own words are shown in it where they are translated (harness.ui.words: eight
#   languages); the docs stay in English for now, as the setting says. With German, Korean, Arabic or Indonesian,
#   the setting also offers their call voices (harness.voice.supertonic).
# Used by: harness.ui.language_routes (Settings), harness.ui.server (the browser's language of
#   each request), harness.haskap_agents.hosting (the line every agent session is told),
#   harness.voice (the speech-to-text language when the page sends none); kept and shown by
#   harness.providers (accounts, availability, connections, quota) and harness.entries
#   (install, install_queue, sizes): sentences kept English that the page shows in this language.
#
# Kept in <config dir>/language.json: {"version": 1, "language": "auto" | <code>, "saved_at"}.
# A saved value Haskap does not know reads as "auto". Nothing here sends anything.

from __future__ import annotations

import json
import re
import time

from harness.runtime import private_json

NAME = "language.json"
HEADER = "X-Haskap-Language"
# The language in force (current()), on each JSON answer: the desktop app's own words follow it
# (desktop/electron/words.cjs: its menus, tray, dialogs and pages), and so does its spellchecker
# (desktop/electron/main.cjs, policy.spellLanguages).
IN_FORCE = "X-Haskap-Language-In-Force"
AUTO = "auto"
# Each language offered: its code (the browser's primary subtag), its English name and its own.
LANGUAGES: tuple[tuple[str, str, str], ...] = (
    ("en", "English", "English"), ("es", "Spanish", "Español"), ("fr", "French", "Français"),
    ("de", "German", "Deutsch"), ("pt", "Portuguese", "Português"), ("it", "Italian", "Italiano"),
    ("nl", "Dutch", "Nederlands"), ("pl", "Polish", "Polski"), ("cs", "Czech", "Čeština"),
    ("ro", "Romanian", "Română"), ("hu", "Hungarian", "Magyar"), ("el", "Greek", "Ελληνικά"),
    ("sv", "Swedish", "Svenska"), ("da", "Danish", "Dansk"), ("no", "Norwegian", "Norsk"),
    ("fi", "Finnish", "Suomi"), ("tr", "Turkish", "Türkçe"), ("ru", "Russian", "Русский"),
    ("uk", "Ukrainian", "Українська"), ("ar", "Arabic", "العربية"), ("he", "Hebrew", "עברית"),
    ("fa", "Persian", "فارسی"), ("ur", "Urdu", "اردو"), ("hi", "Hindi", "हिन्दी"),
    ("bn", "Bengali", "বাংলা"), ("zh", "Chinese", "中文"), ("ja", "Japanese", "日本語"),
    ("ko", "Korean", "한국어"), ("vi", "Vietnamese", "Tiếng Việt"), ("th", "Thai", "ไทย"),
    ("id", "Indonesian", "Bahasa Indonesia"), ("ms", "Malay", "Bahasa Melayu"),
    ("fil", "Filipino", "Filipino"), ("sw", "Swahili", "Kiswahili"),
)
BY_CODE = {c: (en, own) for c, en, own in LANGUAGES}
# Where speech-to-text (Whisper) names a language by another code than the browser's.
SPEECH_CODE = {"fil": "tl"}
# What the setting changes, said under it in Settings.
COVERS = ("Haskap’s agents answer in it, and voice input listens for it. Haskap’s own page, "
          "Help and docs are in English for now.")
# What it changes when Haskap's page is translated into it (harness.ui.words). The page writes
# both in its own words (page/language.js).
COVERS_PAGE = ("Haskap’s agents answer in it, voice input listens for it, and Haskap’s page and "
               "Help are shown in it. The docs are in English for now.")
_TAG = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*")
# The browser's language last seen on a request from the page, when Haskap offers it ("" before
# any), and its primary subtag whatever it is (speech-to-text knows about 100 languages).
_browser = ""
_browser_any = ""


# Notes the browser's language from a request's HEADER (a BCP 47 tag such as "fr-CA"): its
#   primary subtag (for Automatic only when Haskap offers that language). Text that is not a
#   tag is not noted.
def note_browser(tag) -> None:
    global _browser, _browser_any
    code = primary(tag)
    if code:
        _browser_any = code
    if code in BY_CODE:
        _browser = code


# Returns: The primary subtag of a BCP 47 tag, lower case ("fil-PH" -> "fil", "zh-Hant-TW" ->
#   "zh"; "" for text that is not a tag). Never cut to two letters: "fil" is not "fi".
def primary(tag) -> str:
    text = str(tag or "").strip()
    if not text or len(text) > 64 or not _TAG.fullmatch(text):
        return ""
    return re.split(r"[-_]", text, maxsplit=1)[0].lower()


# Returns: The saved choice: AUTO or a code of LANGUAGES.
def choice() -> str:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return AUTO
    got = doc.get("language") if isinstance(doc, dict) else None
    return got if got in BY_CODE else AUTO


# Returns: The language in force: the saved one, or with AUTO the browser's (English when the
#   browser's is not one Haskap offers, or none was seen yet).
def current() -> str:
    c = choice()
    if c != AUTO:
        return c
    return _browser or "en"


# Saves ``value`` (AUTO or a code of LANGUAGES).
# Returns: (status, body): 200 and view(), or 400 with the error.
def save(value) -> tuple[int, dict]:
    if value != AUTO and value not in BY_CODE:
        from harness.ui.words import tr

        return 400, {"error": tr("Choose one of the languages listed.")}
    path = private_json.config_dir() / NAME
    with private_json.locked("language.lock"):
        private_json.write_json(path, {"version": 1, "language": value, "saved_at": time.time()})
    return 200, view()


# Returns: The language's name for a sentence ("French (Français)"; "English" alone).
def name_of(code: str) -> str:
    en, own = BY_CODE.get(code, ("English", "English"))
    return en if en == own else f"{en} ({own})"


# Returns: The line every agent session is told, so it answers in the person's language; "" for
#   English (as before).
def answer_line() -> str:
    code = current()
    if code == "en":
        return ""
    return (f"\nThe person's language is {name_of(code)}. Write your answers to them in it, "
            "unless they write to you in another language; then answer in theirs. Keep code, "
            "commands, file names, quoted text and the names of things as they are.\n")


# Returns: The language for speech-to-text (a Whisper code): the saved one, or with AUTO the
#   browser's whatever it is; "" to let the model tell (no browser's language seen yet). A code
#   the model does not know is dropped by harness.voice.transcribe, which then lets it tell.
def speech_code() -> str:
    c = choice()
    code = c if c != AUTO else _browser_any
    return SPEECH_CODE.get(code, code)


# Returns: The languages Haskap's page is shown in, by code: English, its own, and those it is
#   translated into (harness.ui.words).
def page_languages() -> list[str]:
    from harness.ui import words

    return ["en", *words.translated()]


# Returns: Settings' view: {"choice", "current", "current_name", "browser", "covers", "page"
#   (whether the page is translated into the language in force), "languages": [{"code", "name",
#   "own", "page"}], "speech"}.
def view() -> dict:
    pages = set(page_languages())
    now = current()
    return {"choice": choice(), "current": now, "current_name": name_of(now),
            "browser": _browser, "covers": COVERS_PAGE if now in pages else COVERS,
            "page": now in pages, "speech": speech_code(),
            "languages": [{"code": c, "name": en, "own": own, "page": c in pages}
                          for c, en, own in LANGUAGES]}


# Returns: said (a saying, harness.ui.words.saying) as its English that keeps the saying (a
#   harness.ui.words.SaidStr): what a model, a log or a record reads is the English as before;
#   shown() says it in the person's language where the page shows it. A value that is a saying
#   (a part of the sentence) is kept as one too.
def kept(said: dict) -> str:
    from harness.ui import words

    values = {k: kept(v) if isinstance(v, dict) and isinstance(v.get("t"), str) else v
              for k, v in (said.get("v") or {}).items()}
    with words.as_sayings():
        return words.tr_known(said["t"], **values)


# Returns: text as the person reads it now: one kept with its saying (kept(), as_sayings) in the
#   language in force, any other as it is ("" for None).
def shown(text) -> str:
    say = getattr(text, "say", None)
    if isinstance(say, dict):
        from harness.ui import words

        return words.saying_text(say) or str(text)
    return "" if text is None else str(text)
