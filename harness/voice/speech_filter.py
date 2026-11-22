# harness/voice/speech_filter.py
# Purpose: What voice input leaves out of the text a speech model wrote: sounds that aren't words (tags such as "[Music]", "*sighs*", "【音楽】", the model's own tokens, music notes, speaker marks) and lines the model makes up in silence (a stock subtitle line that is the whole transcript of a quiet clip, a word repeated in a loop). Each is a switch in Settings, on by default.
# Used by: harness.voice.transcribe (every clip's text, so the microphone, calls and Test your setup alike),
#   harness.voice.route (the two switches and what Settings shows), tests/voice/test_speech_filter.py,
#   tests/voice/test_speech_only.py.
#
# The switches are settings in <config_dir>/voice.json: "leave_out_sounds" and
# "leave_out_made_up", each on when unset. With "Leave out sounds that aren't words" off the text
# is exactly what the model wrote.
#
# Sounds. Whisper was trained on subtitles, so for what is not speech it writes a caption: a short
# description in brackets ("[Music]", "[BLANK_AUDIO]", "(applause)", "[ Silence ]"), in
# full-width or CJK brackets in other languages ("【音楽】", "（拍手）", "［笑］"), between
# asterisks ("*sighs*"), music notes ("♪ ♪"), the TV captions' speaker change (">>") and the
# dialogue dash ("- Hello. - Hi."). Its special tokens ("<|endoftext|>", "<|nospeech|>",
# "<|en|>", timestamps "<|0.00|>") and whisper.cpp's ("[_BEG_]", "[_TT_123]") are left out too:
# sherpa-onnx 2.0.1's Whisper drops every token past its tokens.txt (all the special ones), and
# Parakeet writes plain words, but an owner's own model or another export may not. A bracketed
# group is a tag only when it stands on its own (at the start, or after a space or a mark, never
# straight after a letter: "foo(bar)", "file(s)") and holds at most TAG_CHARS characters with at
# least two letters, or none at all ("[ ]", "(…)", "[♪]"): "(555) 123", "(1)" and "(a)" stay.
# What is inside brackets is never what someone said aloud, so "I said (quietly) yes" becomes
# "I said yes". Japanese quotes 「」『』 are left out only when nothing but notes or marks is
# inside ("「♪」"); real quotes stay. When something was left out, the marks and spaces it leaves
# behind are tidied; text with no letter or digit left gives "".
#
# Made-up lines. On a near-silent clip Whisper often writes a line it learned from subtitle
# credits and video endings ("Thank you for watching!", "Subtitles by the Amara.org community",
# "ご視聴ありがとうございました", "you"). Such a line is left out only when it (or a run of such
# lines) is the whole transcript AND the clip was quiet: less than QUIET_SECONDS of it louder
# than QUIET_RMS. Saying "Thank you" out loud is still typed. A word repeated LOOP_MIN or more
# times in a row (Whisper's decoding loop: "so so so so so so") becomes one, loud or quiet.
# STOCK_LINES and CREDITS were drawn from the hallucinations documented for Whisper on silence and
# noise (the Whisper repository's discussions #679, #928 and #1783; Koenecke et al., "Careless
# Whisper", FAccT 2024; Barański et al., "Investigation of Whisper ASR Hallucinations Induced by
# Non-Speech Audio", ICASSP 2025, whose "Bag of Hallucinations" lists the most frequent ones),
# and from what the pinned Whisper base wrote here on 2026-11-21 for quiet noise in nine
# languages ("[Music]", "[Ambient]", "(音楽)", "( 字幕:J Chong )", "(끝)", "* Erinnersprache *",
# "A new video was uploaded on the channel.", "Je vous invite à vous en faire une autre vidéo.",
# "und", "y", a hyphen loop "A-b-b-b-b-b-b-"): tests/voice/test_speech_filter.py keeps them.

from __future__ import annotations

import re
import unicodedata

SOUNDS = "leave_out_sounds"
MADE_UP = "leave_out_made_up"
# The longest text inside a bracket that is taken as a caption (a longer one is kept as words).
TAG_CHARS = 40
# A frame (transcribe.FRAME_SECONDS) at least this loud (RMS of 16-bit samples, about -35 dBFS)
# may be someone talking; quiet room noise and a browser's noise suppression stay well under it.
QUIET_RMS = 600.0
# A clip with less than this many seconds of such frames is quiet.
QUIET_SECONDS = 0.15
# A word repeated this many times in a row, or more, is the model looping.
LOOP_MIN = 6

# ---------------------------------------------------------------- sounds that aren't words

_MARKS = ".,;:!?。，、！？"
# Whisper's timestamps as subtitles write them ("[00:00.000 --> 00:02.000]").
_TIMESTAMP = re.compile(r"\[\s*\d{1,2}(?::\d{2}){1,2}[.,]\d{1,3}\s*-->\s*\d{1,2}(?::\d{2}){1,2}"
                        r"[.,]\d{1,3}\s*\]")
# At most TAG_CHARS characters, in a pattern ("{0,40}").
_N = "{0," + str(TAG_CHARS) + "}"
# The model's special tokens: <|endoftext|>, <|nospeech|>, <|en|>, <|0.00|>.
_SPECIAL = re.compile(r"<\|[^|<>\n]" + _N + r"\|>")
# A group in ASCII brackets standing on its own (not straight after a letter, digit or _).
_ASCII_GROUP = re.compile(r"(?<!\w)(?:\[([^\[\]\n]" + _N + r")\]|\(([^()\n]" + _N + r")\))")
# A group in full-width or CJK brackets (CJK text has no spaces, so anywhere).
_CJK_GROUP = re.compile("|".join(f"{a}([^{a}{b}\\n]{_N}){b}"
                                 for a, b in ("【】", "〔〕", "（）", "［］", "〖〗")))
# Japanese quotes: left out only when no letter or digit is inside ("「♪」").
_QUOTE = re.compile("|".join(f"{a}([^{a}{b}\\n]{_N}){b}" for a, b in ("「」", "『』")))
# An action between asterisks standing on its own: *sighs*, *music* (not "2*3*4").
_ASTERISK = re.compile(r"(?<!\w)\*(?=\S)[^*\n]{1," + str(TAG_CHARS) + r"}(?<=\S)\*(?!\w)")
# The same with spaces inside, as German subtitles mark music ("* Erinnersprache *"); left out
# unless words stand on both sides of it ("x * y * z" is a sum).
_ASTERISK_SPACED = re.compile(r"(?<!\S)\*\s+[^*\n]{1," + str(TAG_CHARS) + r"}?\s+\*(?!\S)")
# A bracket the model opened and never closed at the very end (it stopped mid-caption:
# "( 字幕:郭文貴 字幕:郭文").
_UNCLOSED = re.compile(r"(?<!\w)[\[(（【［]([^\[\]()（）【】［］\n]" + _N + r")$")
# Music notes, with the wave dash Japanese captions put after them.
_NOTES = re.compile(r"[♩♪♫♬🎵🎶🎼]+[～〜~]*")
# The TV captions' speaker change.
_SPEAKER = re.compile(r">>+")
# A dialogue dash at the start or after a sentence's end ("- Hello. - Hi.").
_DASH = re.compile(r"(^|[.!?。！？])\s*[-–—]\s+")


# CJK ideographs, kana and Hangul: one of them is a word on its own ("(笑)", laughter).
_CJK = "⺀-鿿가-힯豈-﫿"


# Returns: Whether text inside a bracket reads as a caption: at least two letters (a CJK
#   character counts as two), or no letter or digit at all.
def _caption(inner: str) -> bool:
    letters = sum(2 if re.match(f"[{_CJK}]", ch) else 1 for ch in inner if ch.isalpha())
    return letters >= 2 or not any(ch.isalnum() for ch in inner)


# Returns: " " in place of a bracketed group that is a caption, else the group as it was.
def _group(m: re.Match) -> str:
    inner = next((g for g in m.groups() if g is not None), "")
    return " " if _caption(inner) else m.group(0)


# Returns: " " in place of a spaced asterisk group, unless a word stands right before and right
#   after it (then it is arithmetic, and kept).
def _spaced(m: re.Match) -> str:
    before, after = m.string[:m.start()].rstrip(), m.string[m.end():].lstrip()
    between = bool(before) and before[-1].isalnum() and bool(after) and after[0].isalnum()
    return m.group(0) if between else " "


# Returns: " " in place of a quote with no letter or digit inside, else the quote.
def _quote(m: re.Match) -> str:
    inner = next((g for g in m.groups() if g is not None), "")
    return m.group(0) if any(ch.isalnum() for ch in inner) else " "


# Returns: text after something was left out, tidied: spaces collapsed (none left between two CJK
#   characters), a run of marks that only spaces separated kept as one (a full stop, question or
#   exclamation mark before a comma), no space before a mark, and no mark or space left at the
#   start, nor a comma, colon or semicolon at the end.
def _tidy(text: str) -> str:
    text = " ".join(text.split())

    def one(m: re.Match) -> str:
        run = re.sub(r"\s+", "", m.group(0))
        return next((ch for ch in run if ch in ".!?。！？"), run[0])

    marks = re.escape(_MARKS)
    text = re.sub(f"[{marks}](?:\\s+[{marks}])+", one, text)
    text = re.sub(f"\\s+([{marks}])", r"\1", text)
    text = re.sub(f"(?<=[{_CJK}]) (?=[{_CJK}])", "", text)
    text = re.sub(r"([,;:，、])\1+", r"\1", text)
    return text.lstrip(_MARKS + " ").rstrip(",;:，、 ")


# Returns: text with every sound that isn't a word left out (see the file's header), tidied; ""
#   when no letter or digit is left. Text with nothing to leave out comes back as it was.
def sounds_removed(text: str) -> str:
    text = str(text or "")
    out = _TIMESTAMP.sub(" ", text)
    out = _SPECIAL.sub(" ", out)
    out = _ASCII_GROUP.sub(_group, out)
    out = _CJK_GROUP.sub(_group, out)
    out = _QUOTE.sub(_quote, out)
    out = _UNCLOSED.sub(_group, out)
    out = _ASTERISK.sub(" ", out)
    out = _ASTERISK_SPACED.sub(_spaced, out)
    out = _NOTES.sub(" ", out)
    out = _SPEAKER.sub(" ", out)
    out = _DASH.sub(lambda m: m.group(1) + " ", out)
    if out != text:
        out = _tidy(out)
    else:
        out = out.strip()
    return out if any(ch.isalnum() for ch in out) else ""


# ---------------------------------------------------------------- lines made up in silence

# Whisper's stock lines on silence and noise, compared by their letters and digits only (case,
# marks, spaces and full-width forms do not count). A transcript that is one of these, or a run of
# them ("Thank you. Thank you.", "Thanks for watching! Bye."), on a quiet clip, is left out.
STOCK_LINES = (
    # English
    "Thank you.", "Thank you very much.", "Thank you so much.", "Thanks.", "Thanks for watching!",
    "Thank you for watching.", "Thank you so much for watching!", "Thanks for watching, bye!",
    "Thank you for listening.", "Please subscribe.", "Please subscribe to my channel.",
    "Subscribe to my channel.", "Like and subscribe.", "Don't forget to like and subscribe.",
    "Please like and subscribe.", "See you in the next video.", "I'll see you in the next video.",
    "See you next time.", "I'll see you next time.", "Bye.", "Bye-bye.", "Goodbye.", "you",
    "The end.", "Transcribed by https://otter.ai", "Transcription by CastingWords",
    "www.mooji.org", "A new video was uploaded on the channel.",
    # Japanese
    "ご視聴ありがとうございました", "ご清聴ありがとうございました", "ありがとうございました",
    "チャンネル登録をお願いします", "チャンネル登録よろしくお願いします", "おやすみなさい",
    # Chinese
    "谢谢观看", "謝謝觀看", "感谢观看", "感謝觀看", "谢谢大家", "謝謝大家", "谢谢", "謝謝",
    "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目", "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目",
    "优优独播剧场——YoYo Television Series Exclusive",
    "優優獨播劇場——YoYo Television Series Exclusive",
    # Korean
    "시청해주셔서 감사합니다", "시청해 주셔서 감사합니다", "구독과 좋아요 부탁드립니다", "감사합니다",
    "끝",
    # Russian
    "Продолжение следует...", "Спасибо за просмотр!", "Спасибо за внимание!", "Спасибо.",
    # German
    "Vielen Dank fürs Zuschauen!", "Danke fürs Zuschauen!", "Vielen Dank.", "Bis zum nächsten Mal.",
    "Tschüss!", "und",
    # French
    "Merci d'avoir regardé cette vidéo !", "Merci de votre attention.", "Merci.",
    # Spanish
    "¡Gracias por ver!", "Gracias por ver el video.", "Gracias.", "Muchas gracias.",
    "¡Suscríbete!", "y",
    # Italian
    "Grazie per la visione!", "Grazie a tutti.", "Grazie.",
    # Portuguese
    "Obrigado por assistir!", "Obrigado.",
    # Dutch
    "Bedankt voor het kijken!",
    # Polish
    "Dziękuję za uwagę.", "Dziękuję.",
)
# Subtitle credits, as patterns over the same letters-and-digits form: on a quiet clip a whole
# transcript that is one is left out ("Subtitles by the Amara.org community", "字幕由Amara.org社区
# 提供", "Untertitel der Amara.org-Community", "Субтитры сделал DimaTorzok", "Sous-titrage ST'
# 501", "MBC 뉴스 이덕영입니다").
CREDITS = tuple(re.compile(p) for p in (
    r".{0,40}amaraorg.{0,40}",
    (r"(subtitles|subtitled|captions|captioned|captioning|transcription|transcribed|translated|"
     r"translation)by.{1,40}"),
    r"(редактор)?субтитр.{0,60}",
    r".{0,10}字幕.{0,30}",
    r"untertitel.{0,50}",
    r"soustitr.{0,50}",
    r"subt[ií]tul.{0,50}",
    r"sottotitol.{0,50}",
    r"legendas?(pela|por).{0,40}",
    r"napisy.{0,50}",
    r"ondertitel.{0,50}",
    r"mbc뉴스.{0,20}",
    # French YouTube endings ("Je vous invite à vous abonner", and Whisper base's "Je vous invite à
    # vous en faire une autre vidéo." on a quiet clip, seen here).
    r"jevousinviteàvous.{0,60}",
))


# Returns: The letters and digits of text, case-folded, full-width forms made plain.
def _letters(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(text or "")).casefold()
                   if ch.isalnum())


_STOCK = frozenset(filter(None, (_letters(x) for x in STOCK_LINES)))
_LONGEST = max(len(x) for x in _STOCK)


# Returns: Whether text is wholly a stock line made up in silence, or a run of them, or a credit.
def stock_line(text: str) -> bool:
    s = _letters(text)
    if not s:
        return False
    if any(rx.fullmatch(s) for rx in CREDITS):
        return True
    # Whether s splits wholly into stock lines (one or more, any order).
    ends = [True] + [False] * len(s)
    for i in range(1, len(s) + 1):
        ends[i] = any(ends[j] and s[j:i] in _STOCK for j in range(max(0, i - _LONGEST), i))
    return ends[-1]


# Returns: text with each run of LOOP_MIN or more of the same word in a row (by its letters and
#   digits) made one: the run's first word, with the marks after its last ("No, no, no, no, no,
#   no." gives "No.").
def loops_collapsed(text: str) -> str:
    words = str(text or "").split()
    if len(words) < LOOP_MIN and not any(w.count("-") >= LOOP_MIN - 1 for w in words):
        return str(text or "")
    out, i = [], 0
    while i < len(words):
        key, j = _letters(words[i]), i + 1
        while key and j < len(words) and _letters(words[j]) == key:
            j += 1
        if j - i >= LOOP_MIN:
            last = words[j - 1]
            core = last.rstrip(_MARKS + "…")
            out.append(words[i].rstrip(_MARKS + "…") + last[len(core):])
        else:
            out.extend(_hyphen_loop(w) for w in words[i:j])
        i = j
    joined = " ".join(out)
    return joined if joined != " ".join(words) else str(text or "")


# Returns: word with a run of LOOP_MIN or more of the same piece between hyphens made one
#   ("A-b-b-b-b-b-b-b-" gives "A-b-").
def _hyphen_loop(word: str) -> str:
    parts = word.split("-")
    if len(parts) < LOOP_MIN:
        return word
    out, i = [], 0
    while i < len(parts):
        j = i + 1
        while parts[i] and j < len(parts) and parts[j].casefold() == parts[i].casefold():
            j += 1
        out.extend(parts[i:i + 1] if j - i >= LOOP_MIN else parts[i:j])
        i = j
    return "-".join(out)


# Returns: Whether a clip of these frame levels (transcribe.frame_levels: the RMS of each
#   frame_seconds frame) is quiet: less than QUIET_SECONDS of it at or above QUIET_RMS.
def quiet(levels, frame_seconds: float) -> bool:
    return sum(1 for x in levels if x >= QUIET_RMS) * frame_seconds < QUIET_SECONDS


# Returns: text with the lines made up in silence left out: loops made one, then "" when what is
#   left is wholly a stock line (or a run of them, or a credit) and the clip was quiet.
def made_up_removed(text: str, *, quiet: bool) -> str:
    text = loops_collapsed(text)
    return "" if quiet and stock_line(text) else text


# ---------------------------------------------------------------- the switches

# Returns: {"sounds": bool, "made_up": bool}: the two switches (each on when unset).
def settings() -> dict:
    from harness.voice import choices

    doc = choices.saved()
    return {"sounds": doc.get(SOUNDS) is not False, "made_up": doc.get(MADE_UP) is not False}


# Saves one switch: which is "sounds" or "made_up". Errors: ValueError for another name.
def set_setting(which: str, on: bool) -> None:
    from harness.runtime import private_json
    from harness.voice import choices

    key = {"sounds": SOUNDS, "made_up": MADE_UP}.get(which)
    if key is None:
        raise ValueError(f"There is no voice filter called {which!r}.")
    with private_json.locked("voice.lock"):
        doc = choices.saved()
        private_json.write_json(choices.settings_file(), {**doc, "version": 1, key: bool(on)})


# What Settings shows under each switch: what the model writes (on a quiet clip, for the second).
EXAMPLES = {
    "sounds": ("[BLANK_AUDIO]", "[Music] ♪ ♪", "[ Silence ]  [inaudible]  (no speech)",
               "(keyboard clicking) Fix the build.", "*sighs* Okay, run it again.",
               ">> Can you check the logs?", "【音楽】  （拍手）", "<|endoftext|>  <|nospeech|>"),
    "made_up": ("Thank you for watching!", "Subtitles by the Amara.org community",
                "ご視聴ありがとうございました", "you", "so so so so so so so so"),
}


# Returns: What Settings shows: the switches (settings()) and "examples": {"sounds" | "made_up":
#   [{"raw", "typed"}]}, each typed as the filter itself gives it (the second on a quiet clip).
def overview() -> dict:
    return {**settings(), "examples": {
        "sounds": [{"raw": x, "typed": sounds_removed(x)} for x in EXAMPLES["sounds"]],
        "made_up": [{"raw": x, "typed": made_up_removed(x, quiet=True)}
                    for x in EXAMPLES["made_up"]]}}


# Returns: text as voice input types it: with the switches (settings() when None) applied; quiet
#   says whether the clip was quiet (quiet()). With both off, text exactly as the model wrote it.
def apply(text: str, *, quiet: bool, switches: dict | None = None) -> str:
    return applied(text, quiet=quiet, switches=switches)[0]


# Returns: (text as apply gives it, the switches that changed it, in order: "sounds", "made_up").
#   Test your setup shows them beside what the model wrote.
def applied(text: str, *, quiet: bool, switches: dict | None = None) -> tuple[str, list]:
    on = settings() if switches is None else switches
    text, changed = str(text or ""), []
    if on.get("sounds", True):
        after = sounds_removed(text)
        if after != text.strip():
            changed.append("sounds")
        text = after
    if on.get("made_up", True):
        after = made_up_removed(text, quiet=quiet)
        if after != text:
            changed.append("made_up")
        text = after
    return text, changed
