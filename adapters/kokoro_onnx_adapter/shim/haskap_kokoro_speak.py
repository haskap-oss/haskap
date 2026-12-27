# adapters/kokoro_onnx_adapter/shim/haskap_kokoro_speak.py
# Purpose: Reads a text aloud with Kokoro through kokoro-onnx's documented Python API
#   (``Kokoro(model, voices).create(text, voice=, speed=, lang=)``, as its examples/save.py
#   and examples/podcast.py show), writing one WAV file and a summary of what was said, by
#   whom and when. A text written as a script (``Name: line`` on each line) gives each
#   character a voice of its own, the way its podcast example joins one voice per line.
#   Nothing of kokoro-onnx is changed; its model and voices are the pinned files it is given.
# Used by: adapters/kokoro_onnx_adapter/runner.py (this folder is on PYTHONPATH inside the
#   jail; run as ``python -m haskap_kokoro_speak``); tests/entries/test_kokoro_onnx_adapter.py
#   (the parsing, without Kokoro). Runs under the entry's own Python.
#
# The text may start with settings, one per line, before anything else:
#   voice: bf_emma                 the voice of a plain text (or of the narrator); a blend of
#                                  voices too, as its examples/with_blending.py makes one:
#                                  af_nicole*0.6+am_michael*0.4
#   voices: Ada=af_heart, Bo=am_adam   a character's voice in a script
#   language: en-gb                en-us (default), en-gb, es, fr-fr, it, pt-br, hi, zh, ja,
#                                  he (Chinese: misaki's G2P and the Kokoro v1.1-zh model, as
#                                  its examples/chinese.py does; Japanese: misaki's G2P with
#                                  UniDic, the v1.0 model and its Japanese voices, as its
#                                  examples/japanese.py does; both installed on Linux; Hebrew:
#                                  renikud's G2P and the kokoro-hebrew-nc model and its voice
#                                  he_shaul, as its examples/hebrew.py does, for non-commercial
#                                  work only)
#   non-commercial: yes            this work is non-commercial: the person's word, which
#                                  Hebrew's model needs (its SASPEECH terms)
#   model: fp32                    int8 (default), fp16 or fp32: which precision of Kokoro-82M
#                                  (kokoro-onnx's model-files-v1.1 exports)
#   speed: 1.1                     0.5 to 2.0
#   phonemes: on                   the text is phonemes already (its is_phonemes)
#   timing: on                     each line's phonemes and words with their times
#                                  (its create_timed), in every language: each model it
#                                  runs reports durations
#   continuous: on                 each line read as overlapping windows, so its prosody
#                                  runs on across the joins (its create(continuous=True),
#                                  about 1.4 times the work)
# The v1.1-zh model's English voices (af_maple, af_sol, bf_vale) are read on that model, as
# its examples/with_timestamps.py reads af_maple. A script's speaker names may be written in
# any script (Hebrew's too); a name starts with a letter that is not a lowercase one.
# Exit status: 0 when the WAV was written, 2 when the text or a setting is refused (the
# reason on stderr), 1 when Kokoro failed.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path

# The languages Kokoro speaks here (through espeak-ng; Chinese and Japanese through misaki's
# G2P), by the code kokoro-onnx is given, with each one's voice prefix (Kokoro-82M's
# VOICES.md) and the voices a script's characters are given in turn (alternating female and
# male, the narrator's first).
LANGUAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "en-us": ("a", ("af_heart", "am_michael", "af_bella", "am_fenrir", "af_nicole",
                    "am_puck", "af_sarah", "am_adam", "af_aoede", "am_eric")),
    "en-gb": ("b", ("bf_emma", "bm_george", "bf_isabella", "bm_fable", "bf_alice",
                    "bm_lewis", "bf_lily", "bm_daniel")),
    "es": ("e", ("ef_dora", "em_alex", "em_santa")),
    "fr-fr": ("f", ("ff_siwis",)),
    "it": ("i", ("if_sara", "im_nicola")),
    "pt-br": ("p", ("pf_dora", "pm_alex", "pm_santa")),
    "hi": ("h", ("hf_alpha", "hm_omega", "hf_beta", "hm_psi")),
    # Chinese, on the v1.1-zh model's own voices.
    "zh": ("z", ("zf_001", "zm_010", "zf_002", "zm_009", "zf_003", "zm_011")),
    # Japanese, on the v1.0 model's Japanese voices (the v1.1-zh voices file holds none).
    "ja": ("j", ("jf_alpha", "jm_kumo", "jf_gongitsune", "jf_nezumi", "jf_tebukuro")),
    # Hebrew, on its own model's one voice (kokoro-hebrew-nc's voices-hebrew.bin).
    "he": ("he_", ("he_shaul",)),
}
# The precisions of Kokoro-82M it can run (model:), int8 its default.
PRECISIONS = ("int8", "fp16", "fp32")
PRECISION_ALIASES = {"quantized": "int8", "half": "fp16", "float16": "fp16", "full": "fp32",
                     "float32": "fp32", "full-precision": "fp32"}
# Why Hebrew needs the person's word that the work is non-commercial: its model's terms.
HEBREW_TERMS = ("Hebrew's model (kokoro-hebrew-nc, from avris/kokoro-hebrew-saspeech) is "
                "trained on SASPEECH (\u00a9 the Israeli Public Broadcasting Corporation), whose "
                "terms allow non-commercial use only: not for commercial, broadcast or political "
                "needs, nor in a way that harms Shaul Amsterdamski or the IPBC or suggests they "
                "endorse it (https://www.openslr.org/134/). If this work is non-commercial, add "
                "the line \"non-commercial: yes\"")
# The voices of the v1.1-zh model other than its Chinese ones: English, read on that model.
ZH_ENGLISH = ("af_maple", "af_sol", "bf_vale")
ALIASES = {"en": "en-us", "english": "en-us", "american": "en-us", "british": "en-gb",
           "spanish": "es", "french": "fr-fr", "fr": "fr-fr", "italian": "it",
           "portuguese": "pt-br", "pt": "pt-br", "hindi": "hi", "chinese": "zh",
           "mandarin": "zh", "cmn": "zh", "zh-cn": "zh", "japanese": "ja", "jp": "ja",
           "ja-jp": "ja", "hebrew": "he", "he-il": "he", "iw": "he", "heb": "he"}
# What `python -m unidic download` writes into UniDic's folder beside the dictionary
# (unidic 1.1.0's download.py): the version it records and a dummy mecabrc, which fugashi
# names to MeCab.
UNIDIC_VERSION = "unidic-3.1.0+2021-08-31"
UNIDIC_MECABRC = "# This is a dummy file."
# The most text read in one run (about 25 minutes of speech).
MAX_CHARS = 20000
# The silence between two lines of a script, in seconds.
LINE_PAUSE = 0.4
_SETTING = re.compile(r"^\s*(voice|voices|language|lang|speed|phonemes|timing|continuous|"
                      r"model|non-commercial|noncommercial)\s*:\s*(.*?)\s*$", re.IGNORECASE)
# A script's line: its speaker's name (a letter of any script, then letters, digits, Hebrew's
# points and geresh, apostrophes, dots, hyphens or spaces; a bidi mark before it), a colon and
# a space, the line. Its first letter is checked not to be a lowercase one (_speaker).
_SPEAKER = re.compile(r"^[\s\u200e\u200f]*([^\W\d_][\w\u0591-\u05c7\u05f3\u05f4'’. -]{0,40}?)"
                      r"\s*:\s+(\S.*)$")
_VOICE = re.compile(r"^[a-z]{2}_[a-z0-9]+$")
# A blend's part: a voice and its weight (af_nicole*0.5).
_PART = re.compile(r"^([a-z]{2}_[a-z0-9]+)\*(\d+(?:\.\d+)?)$")


class Refused(ValueError):
    pass


# One line to speak: who says it (None in a plain text) and in which voice.
@dataclass
class Line:
    speaker: str | None
    text: str
    voice: str = ""


# What to say and how: the lines, the language, the speed and each character's voice.
@dataclass
class Plan:
    lines: list[Line]
    language: str = "en-us"
    speed: float = 1.0
    voices: dict[str, str] = field(default_factory=dict)
    phonemes: bool = False
    timed: bool = False
    # Each line read as overlapping windows (its create(continuous=True)).
    continuous: bool = False
    # Kokoro-82M's precision ("" for its default, int8) and whether the person said the work
    # is non-commercial.
    precision: str = ""
    noncommercial: bool = False

    # The precision of the Kokoro-82M model it runs.
    @property
    def model(self) -> str:
        return self.precision or "int8"

    # Whether it is read on the v1.1-zh model: Chinese, or its English voices.
    @property
    def on_zh(self) -> bool:
        return self.language == "zh" or any(
            v in ZH_ENGLISH for line in self.lines for v, _w in parts_of(line.voice))


# Returns: [(voice, weight)] of a voice or a blend ("af_nicole*0.6+am_michael*0.4").
def parts_of(voice: str) -> list[tuple[str, float]]:
    if "+" not in voice and "*" not in voice:
        return [(voice, 1.0)]
    return [(m.group(1), float(m.group(2))) for m in
            (_PART.match(p.strip()) for p in voice.split("+"))]


# Returns: The language code ``value`` names. Errors: Refused for one Kokoro does not speak
#   here.
def language_of(value: str) -> str:
    v = ALIASES.get(value.strip().lower(), value.strip().lower())
    if v not in LANGUAGES:
        raise Refused(f"language {value!r} is not one it speaks here ("
                      + ", ".join(LANGUAGES) + ")")
    return v


# Returns: ``value`` when it is a voice name ("af_heart"). Errors: Refused otherwise.
def voice_of(value: str) -> str:
    v = value.strip().lower().replace(" ", "")
    if _VOICE.match(v):
        return v
    parts = v.split("+")
    if len(parts) >= 2 and all(_PART.match(p) for p in parts):
        if not sum(float(_PART.match(p).group(2)) for p in parts) > 0:
            raise Refused("a blend's weights add up to more than 0")
        return v
    raise Refused(f"{value!r} is not a Kokoro voice name (such as af_heart) or a blend "
                  "(af_nicole*0.6+am_michael*0.4)")


# Returns: The match of ``row`` as a script's line (Name: line), or None; a name starts with
#   a letter that is not lowercase (a capital, or one of a script without case, as Hebrew's).
def _speaker(row: str):
    m = _SPEAKER.match(row)
    return m if m and not m.group(1)[0].islower() else None


# Returns: The plan for ``text``: its leading settings, then either a script (two or more
#   ``Name: line`` lines making up at least half of its lines; a line without a name
#   continues the previous speaker's) or a plain text spoken in one voice.
# Errors: Refused for an empty or too long text, or a setting that is not valid.
def parse(text: str) -> Plan:
    rows = text.replace("\r\n", "\n").split("\n")
    plan = Plan(lines=[])
    voice = ""
    while rows and (not rows[0].strip() or _SETTING.match(rows[0])):
        m = _SETTING.match(rows.pop(0))
        if not m:
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key == "voice":
            voice = voice_of(value)
        elif key == "voices":
            for pair in filter(None, (p.strip() for p in value.split(","))):
                name, _, v = pair.partition("=")
                if not name.strip() or not v.strip():
                    raise Refused(f"voices takes Name=voice pairs, not {pair!r}")
                plan.voices[name.strip()] = voice_of(v)
        elif key in ("language", "lang"):
            plan.language = language_of(value)
        elif key in ("phonemes", "timing", "continuous", "non-commercial", "noncommercial"):
            on = value.strip().lower()
            if on not in ("on", "off", "yes", "no", "true", "false"):
                raise Refused(f"{key} is on or off"
                              if key in ("phonemes", "timing", "continuous")
                              else f"{key} is yes or no")
            setattr(plan, {"phonemes": "phonemes", "timing": "timed",
                           "continuous": "continuous"}.get(key, "noncommercial"),
                    on in ("on", "yes", "true"))
        elif key == "model":
            v = value.strip().lower()
            v = PRECISION_ALIASES.get(v, v)
            if v not in PRECISIONS:
                raise Refused(f"model {value!r} is not one of its precisions ("
                              + ", ".join(PRECISIONS) + ")")
            plan.precision = v
        else:
            try:
                plan.speed = float(value)
            except ValueError:
                raise Refused(f"speed {value!r} is not a number") from None
            if not 0.5 <= plan.speed <= 2.0:
                raise Refused("speed must be between 0.5 and 2.0")
    body = [r for r in rows if r.strip()]
    if not body:
        raise Refused("there is no text to read aloud")
    if sum(len(r) for r in body) > MAX_CHARS:
        raise Refused(f"the text is longer than {MAX_CHARS} characters")
    named = [_speaker(r) for r in body]
    if sum(1 for m in named if m) >= 2 and sum(1 for m in named if m) * 2 >= len(body):
        for row, m in zip(body, named, strict=True):
            if m:
                plan.lines.append(Line(m.group(1).strip(), m.group(2).strip()))
            elif plan.lines:
                plan.lines[-1].text += " " + row.strip()
            else:
                plan.lines.append(Line(None, row.strip()))
    else:
        plan.lines.append(Line(None, " ".join(r.strip() for r in body)))
    if plan.language == "he":
        if not plan.noncommercial:
            raise Refused(HEBREW_TERMS)
        if plan.precision not in ("", "fp32"):
            raise Refused("Hebrew has one model, at full precision (fp32)")
    _cast(plan, voice)
    return plan


# Gives each line its voice: a named character's from ``voices``, else the next of the
# language's voices in turn (the narrator's, or ``voice``, first).
def _cast(plan: Plan, voice: str) -> None:
    prefix, choices = LANGUAGES[plan.language]
    named = {v for v, _w in parts_of(voice)} | {
        v for given in plan.voices.values() for v, _w in parts_of(given)}
    if plan.language.startswith("en") and named & set(ZH_ENGLISH):
        # The v1.1-zh model's English voices: its characters are given those in turn.
        choices = tuple(v for v in ZH_ENGLISH if v.startswith(prefix))
    narrator = voice or choices[0]
    # The first character takes the narrator's voice when no one else speaks in it.
    free = [narrator] if not any(line.speaker is None for line in plan.lines) \
        and narrator not in plan.voices.values() else []
    spare = free + [v for v in choices if v not in {*plan.voices.values(), narrator}]
    for line in plan.lines:
        if line.speaker is None:
            line.voice = narrator
            continue
        if line.speaker not in plan.voices:
            plan.voices[line.speaker] = spare.pop(0) if spare else narrator
        line.voice = plan.voices[line.speaker]
    used = {v for line in plan.lines for v, _w in parts_of(line.voice)}
    wrong = sorted(v for v in used if not v.startswith(prefix))
    if wrong:
        raise Refused(f"voice {wrong[0]} is not a {plan.language} voice (its voices start "
                      f"with {prefix!r})")
    if plan.language != "zh" and used & set(ZH_ENGLISH) and used - set(ZH_ENGLISH):
        raise Refused(f"{', '.join(sorted(used & set(ZH_ENGLISH)))} (the v1.1-zh model's) and "
                      f"{', '.join(sorted(used - set(ZH_ENGLISH)))} (the v1.0 model's) cannot "
                      "be read in one text: it is read on one model, in its voices")


# Writes ``samples`` (floats in -1..1) as a 16-bit mono WAV at ``path``.
def write_wav(path: Path, samples, rate: int) -> None:
    import numpy as np

    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


# Returns: The words of ``timings`` (one per phoneme), grouped on the spaces between them as
#   its examples/with_timestamps.py groups them, each {"word", "start_s", "end_s"} offset by
#   ``at``.
def words_of(timings, at: float) -> list[dict]:
    out, word, start, end = [], "", 0.0, 0.0
    for t in [*timings, None]:
        if t is not None and t.phoneme != " ":
            start = t.start if not word else start
            word, end = word + t.phoneme, t.end
            continue
        if word:
            out.append({"word": word, "start_s": round(at + start, 3),
                        "end_s": round(at + end, 3)})
        word = ""
    return out


# Returns: A folder laid out as `python -m unidic download` leaves UniDic's (unidic's
#   download_and_clean): each file of the pinned dictionary at ``where`` linked in, with the
#   version it records and its dummy mecabrc, made under ``scratch``. (On Windows, where a link
#   needs an administrator or Developer Mode, each file is copied.)
def unidic_folder(where: Path, scratch: Path) -> Path:
    out = Path(tempfile.mkdtemp(prefix="unidic-", dir=scratch))
    for f in sorted(where.iterdir()):
        try:
            (out / f.name).symlink_to(f)
        except OSError:
            shutil.copyfile(f, out / f.name)
    (out / "version").write_text(UNIDIC_VERSION, encoding="utf-8")
    (out / "mecabrc").write_text(UNIDIC_MECABRC, encoding="utf-8")
    return out


# Returns: misaki's Japanese G2P (its JAG2P, as kokoro-onnx's examples/japanese.py makes it),
#   its tagger reading the pinned UniDic at ``unidic`` (None: not fetched).
# Errors: Refused where the ja layer or the dictionary is not here.
def japanese_g2p(unidic: str | None):
    try:
        import unidic as unidic_package
        from misaki import ja as misaki_ja
    except ImportError:
        raise Refused("Japanese needs misaki's Japanese G2P, installed with Kokoro: install "
                      "Kokoro again") from None
    if not unidic or not Path(unidic).is_dir():
        raise Refused("Japanese needs its dictionary, UniDic, fetched the first time a "
                      "Japanese text is read")
    # fugashi's Tagger() reads the dictionary from unidic.DICDIR, the folder `python -m unidic
    # download` fills (inside the installed package, read-only here): pointed instead at the
    # same layout made in this run's scratch folder. Nothing of misaki or fugashi is changed.
    scratch = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    unidic_package.DICDIR = str(unidic_folder(Path(unidic), scratch))
    unidic_package.VERSION = UNIDIC_VERSION
    return misaki_ja.JAG2P()


# Returns: The precision of the Kokoro-82M export named ``path`` (kokoro-onnx's release names:
#   kokoro-v1.0.int8.onnx, kokoro-v1.0.fp16.onnx, kokoro-v1.0.onnx).
def precision_of(path: str) -> str:
    name = Path(path).name
    return "int8" if ".int8." in name else "fp16" if ".fp16." in name else "fp32"


# Returns: The pinned Hebrew files in ``where`` (its optional data set: kokoro-hebrew-nc's
#   model, voices and config, renikud's G2P model), by role.
# Errors: Refused where they are not all here.
def hebrew_files(where: str | None) -> dict[str, str]:
    files = {"model": "kokoro.onnx", "voices": "voices-hebrew.bin", "config": "config.json",
             "g2p": "renikud.onnx"}
    if not where or not all((Path(where) / f).is_file() for f in files.values()):
        raise Refused("Hebrew needs its model, fetched the first time a Hebrew text is read "
                      "for non-commercial work")
    return {k: str(Path(where) / f) for k, f in files.items()}


# Returns: renikud's Hebrew G2P (as kokoro-onnx's examples/hebrew.py makes it: G2P(model)),
#   reading the pinned model at ``model``.
# Errors: Refused where its he layer is not installed.
def hebrew_g2p(model: str):
    try:
        from renikud_onnx import G2P
    except ImportError:
        raise Refused("Hebrew needs renikud's Hebrew G2P, installed with Kokoro") from None
    return G2P(model)


# Speaks ``plan`` with the model and voices given (``zh``: the v1.1-zh model, its voices and
#   its config, for Chinese and its English voices af_maple, af_sol and bf_vale; ``unidic``:
#   the pinned UniDic folder, for Japanese; ``hebrew``: the folder of its pinned Hebrew
#   model, voices, config and G2P).
#   Returns: (the samples, the sample rate, one summary row per line with its start and end in
#   seconds, and its words' times when timed). Timed and continuous speech on whichever
#   model reads the language: each export it is given reports durations (its has_timings).
# Errors: Refused for a voice the voices file does not hold, Chinese, Japanese or Hebrew
#   where its layer, dictionary or model is not installed, a precision not given, or timed
#   or continuous speech on a model that reports no durations.
# The ONNX Runtime providers the last speak's session ran on.
PROVIDERS: list[str] = []
# Returns: ``call``, which says ``words`` (_say) the first time it is called.
def _first_says(call, words: str):
    said = []

    def told(*args, **kw):
        if not said:
            said.append(True)
            _say(words)
        return call(*args, **kw)
    return told


def speak(plan: Plan, model: str, voices: str, zh: tuple[str, str, str] | None = None,
          unidic: str | None = None, hebrew: str | None = None):
    import numpy as np
    from kokoro_onnx import Kokoro

    g2p = None
    if plan.language != "he":
        given = precision_of(zh[0] if zh is not None and plan.on_zh else model)
        if given != plan.model:
            raise Refused(f"its {plan.model} model is not here (it was given {given})")
    if plan.language == "he":
        # As its examples/hebrew.py: kokoro-hebrew-nc's model and voices with its config's
        # vocabulary, the text phonemized by renikud.
        he = hebrew_files(hebrew)
        kokoro = Kokoro(he["model"], he["voices"], vocab_config=he["config"])
        if not plan.phonemes:
            g2p = hebrew_g2p(he["g2p"]).phonemize
    elif plan.on_zh:
        if zh is None:
            raise Refused("its v1.1-zh model (Chinese, and the English voices af_maple, "
                          "af_sol and bf_vale) is not installed")
        kokoro = Kokoro(zh[0], zh[1], vocab_config=zh[2])
    elif plan.language == "ja" and zh is not None:
        # As its examples/japanese.py: the v1.0 model and voices (its Japanese voices), with
        # the v1.1-zh config's vocabulary (each of the v1.0 symbols at the same id).
        kokoro = Kokoro(model, voices, vocab_config=zh[2])
    else:
        kokoro = Kokoro(model, voices)
    # The providers its session runs on (CUDA first on an NVIDIA GPU, else the CPU alone).
    PROVIDERS[:] = kokoro.sess.get_providers()
    if (plan.timed or plan.continuous) and not kokoro.has_timings:
        # Its create_timed reports no times, and its continuous=True refuses, without them.
        raise Refused("the model it reads this text with reports no durations, so timed or "
                      "continuous speech is not possible")
    if plan.language == "zh" and not plan.phonemes:
        try:
            from misaki import zh as misaki_zh
        except ImportError:
            raise Refused("Chinese needs misaki's Chinese G2P, installed with Kokoro: install "
                          "Kokoro again") from None
        g2p = misaki_zh.ZHG2P(version="1.1")
    elif plan.language == "ja" and not plan.phonemes:
        g2p = japanese_g2p(unidic)
    missing = sorted({v for line in plan.lines for v, _w in parts_of(line.voice)}
                     - set(kokoro.voices.files))
    if missing:
        raise Refused(f"voice {missing[0]} is not one of this model's voices")

    def style(voice: str):
        parts = parts_of(voice)
        if len(parts) == 1:
            return parts[0][0]
        # A blend, as its examples/with_blending.py makes one: the styles weighted.
        total = sum(w for _v, w in parts)
        return sum(kokoro.get_voice_style(v) * (w / total) for v, w in parts)

    parts, rows, at, rate = [], [], 0.0, 24000
    infer = getattr(kokoro, "_infer", None)
    for n, line in enumerate(plan.lines):
        where = f"line {n + 1} of {len(plan.lines)}"
        if not plan.phonemes:
            _say(f"turning {where} into phonemes")
        if infer is not None:
            # The model's first pass over the line says that it speaks now.
            kokoro._infer = _first_says(infer, f"speaking {where}")
        text, given = line.text, plan.phonemes
        if g2p is not None:
            text = g2p(line.text)
            # misaki's G2P returns (phonemes, tokens); renikud's phonemize the phonemes.
            text = text[0] if isinstance(text, tuple) else text
            given = True
        lang = plan.language if plan.language not in ("zh", "ja", "he") else "en-us"
        if plan.timed:
            samples, rate, timings = kokoro.create_timed(
                text, voice=style(line.voice), speed=plan.speed, lang=lang, is_phonemes=given,
                continuous=plan.continuous)
        else:
            samples, rate = kokoro.create(text, voice=style(line.voice), speed=plan.speed,
                                          lang=lang, is_phonemes=given,
                                          continuous=plan.continuous)
            timings = None
        parts.append(np.asarray(samples, dtype=np.float32))
        took = len(parts[-1]) / rate
        rows.append({"speaker": line.speaker, "voice": line.voice, "text": line.text,
                     "start_s": round(at, 3), "end_s": round(at + took, 3),
                     **({"words": words_of(timings, at),
                         "phonemes": [{"phoneme": t.phoneme, "start_s": round(at + t.start, 3),
                                       "end_s": round(at + t.end, 3)} for t in timings]}
                        if timings is not None else {})})
        at += took
        if n + 1 < len(plan.lines):
            parts.append(np.zeros(int(LINE_PAUSE * rate), dtype=np.float32))
            at += LINE_PAUSE
    return np.concatenate(parts), rate, rows


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read a text aloud with Kokoro.")
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--voices", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--summary", required=True)
    # The v1.1-zh model, its voices and its config (Chinese, its English voices).
    ap.add_argument("--zh-model", default="")
    ap.add_argument("--zh-voices", default="")
    ap.add_argument("--zh-config", default="")
    # The pinned UniDic's folder (Japanese), when it has been fetched.
    ap.add_argument("--unidic", default="")
    # The pinned Hebrew model's folder (Hebrew, non-commercial work), when it has been fetched.
    ap.add_argument("--hebrew", default="")
    # On an NVIDIA GPU (its cuda layer first on the path): ONNX Runtime's CUDA and cuDNN
    # libraries loaded from the layer's NVIDIA wheels first, as onnxruntime-gpu's own
    # preload_dlls does for its cuda and cudnn extras (else the system's own CUDA, as without
    # them); its CUDA provider then runs, or ONNX Runtime falls back to the CPU.
    ap.add_argument("--cuda", action="store_true")
    args = ap.parse_args(argv)
    if args.cuda:
        import onnxruntime

        onnxruntime.preload_dlls()
    zh = (args.zh_model, args.zh_voices, args.zh_config) if args.zh_model else None
    try:
        plan = parse(Path(args.text_file).read_text(encoding="utf-8"))
        _say("a script, a voice for each character" if any(
            line.speaker is not None for line in plan.lines) else "a plain text, in one voice")
        samples, rate, rows = speak(plan, args.model, args.voices, zh, args.unidic or None,
                                    args.hebrew or None)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    audio = Path(args.audio)
    write_wav(audio, samples, rate)
    summary = {"audio": audio.name, "sample_rate": rate,
               "duration_s": round(len(samples) / rate, 3), "language": plan.language,
               "speed": plan.speed, "voices": plan.voices or None,
               "model": "kokoro.onnx (kokoro-hebrew-nc)" if plan.language == "he"
               else Path(zh[0] if zh and plan.on_zh else args.model).name,
               "precision": "fp32" if plan.language == "he" else plan.model,
               "providers": list(PROVIDERS),
               **({"continuous": True} if plan.continuous else {}),
               **({"non_commercial": True} if plan.noncommercial else {}), "lines": rows}
    Path(args.summary).write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                  encoding="utf-8")
    print(f"wrote {audio.name}: {summary['duration_s']} s in "
          f"{len({r['voice'] for r in rows})} voice(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
