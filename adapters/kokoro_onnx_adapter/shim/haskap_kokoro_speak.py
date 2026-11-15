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
#   voice: bf_emma                 the voice of a plain text (or of the narrator)
#   voices: Ada=af_heart, Bo=am_adam   a character's voice in a script
#   language: en-gb                en-us (default), en-gb, es, fr-fr, it, pt-br, hi
#   speed: 1.1                     0.5 to 2.0
# Exit status: 0 when the WAV was written, 2 when the text or a setting is refused (the
# reason on stderr), 1 when Kokoro failed.

from __future__ import annotations

import argparse
import json
import re
import sys
import wave
from dataclasses import dataclass, field
from pathlib import Path

# The languages Kokoro speaks through espeak-ng here (Japanese and Chinese need the misaki
# phonemizer, which is not installed), by the code kokoro-onnx is given, with each one's
# voice prefix (Kokoro-82M's VOICES.md) and the voices a script's characters are given in
# turn (alternating female and male, the narrator's first).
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
}
ALIASES = {"en": "en-us", "english": "en-us", "american": "en-us", "british": "en-gb",
           "spanish": "es", "french": "fr-fr", "fr": "fr-fr", "italian": "it",
           "portuguese": "pt-br", "pt": "pt-br", "hindi": "hi"}
# The most text read in one run (about 25 minutes of speech).
MAX_CHARS = 20000
# The silence between two lines of a script, in seconds.
LINE_PAUSE = 0.4
_SETTING = re.compile(r"^\s*(voice|voices|language|lang|speed)\s*:\s*(.*?)\s*$", re.IGNORECASE)
_SPEAKER = re.compile(r"^\s*([A-Z][\w'’. -]{0,40}?)\s*:\s+(\S.*)$")
_VOICE = re.compile(r"^[a-z]{2}_[a-z]+$")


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
    v = value.strip().lower()
    if not _VOICE.match(v):
        raise Refused(f"{value!r} is not a Kokoro voice name (such as af_heart)")
    return v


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
    named = [_SPEAKER.match(r) for r in body]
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
    _cast(plan, voice)
    return plan


# Gives each line its voice: a named character's from ``voices``, else the next of the
# language's voices in turn (the narrator's, or ``voice``, first).
def _cast(plan: Plan, voice: str) -> None:
    prefix, choices = LANGUAGES[plan.language]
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
    used = {line.voice for line in plan.lines}
    wrong = sorted(v for v in used if v[0] != prefix)
    if wrong:
        raise Refused(f"voice {wrong[0]} is not a {plan.language} voice (its voices start "
                      f"with {prefix!r})")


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


# Speaks ``plan`` with the model and voices given. Returns: (the samples, the sample rate,
#   one summary row per line with its start and end in seconds).
# Errors: Refused for a voice the voices file does not hold.
def speak(plan: Plan, model: str, voices: str):
    import numpy as np
    from kokoro_onnx import Kokoro

    kokoro = Kokoro(model, voices)
    missing = sorted({line.voice for line in plan.lines} - set(kokoro.voices.files))
    if missing:
        raise Refused(f"voice {missing[0]} is not one of Kokoro's voices")
    parts, rows, at, rate = [], [], 0.0, 24000
    for n, line in enumerate(plan.lines):
        samples, rate = kokoro.create(line.text, voice=line.voice, speed=plan.speed,
                                      lang=plan.language)
        parts.append(np.asarray(samples, dtype=np.float32))
        took = len(parts[-1]) / rate
        rows.append({"speaker": line.speaker, "voice": line.voice, "text": line.text,
                     "start_s": round(at, 3), "end_s": round(at + took, 3)})
        at += took
        if n + 1 < len(plan.lines):
            parts.append(np.zeros(int(LINE_PAUSE * rate), dtype=np.float32))
            at += LINE_PAUSE
    return np.concatenate(parts), rate, rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read a text aloud with Kokoro.")
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--voices", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--summary", required=True)
    args = ap.parse_args(argv)
    try:
        plan = parse(Path(args.text_file).read_text(encoding="utf-8"))
        samples, rate, rows = speak(plan, args.model, args.voices)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    audio = Path(args.audio)
    write_wav(audio, samples, rate)
    summary = {"audio": audio.name, "sample_rate": rate,
               "duration_s": round(len(samples) / rate, 3), "language": plan.language,
               "speed": plan.speed, "voices": plan.voices or None,
               "model": Path(args.model).name, "lines": rows}
    Path(args.summary).write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                  encoding="utf-8")
    print(f"wrote {audio.name}: {summary['duration_s']} s in "
          f"{len({r['voice'] for r in rows})} voice(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
