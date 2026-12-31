# harness/runtime/cloud_tts.py
# Purpose: Speech an entry makes with Google Cloud Text-to-Speech (text:synthesize, REST: what
#   an entry's Google voices send when its texttospeech.googleapis.com is intercepted), through
#   Haskap's proxy on the run's grant, paid by the Gemini API key (a Google API key; Cloud
#   Text-to-Speech must be on for its Google Cloud project). Each request is read for its text
#   (plain, SSML, markup or a multi-speaker script), its voice and its audio encoding, reserved at
#   its worst case from the pinned prices (config/speech-prices.yaml, google_cloud_tts) inside the
#   run's spending limit, and charged per character by the voice's family, or, for a Gemini-TTS
#   model, per text token and per second of the audio it made.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), tests/providers/test_cloud_tts.py.

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass

from harness.runtime import speech

PATH = re.compile(r"^/(v1|v1beta1)/text:synthesize$")
BASE = "https://texttospeech.googleapis.com"
PAYER = "gemini"
CONNECT = ("Google's voices are made with a Gemini API key (a Google API key whose Google Cloud "
           "project has Cloud Text-to-Speech turned on), and none is connected: connect one in "
           "Settings, Model providers.")
# The encodings whose audio length can be measured, as speech.seconds_of names them: by name,
# or by number as google-api-core's REST transport sends them (enum-encoding=int).
_MEASURED = {"LINEAR16": "wav", "MP3": "mp3", "1": "wav", "2": "mp3"}


class TTSError(ValueError):
    pass


def _table() -> dict:
    return speech.table().get("google_cloud_tts") or {}


# One request, read: its characters (what is billed), its voice's name and Gemini-TTS model
# (or ""), its audio encoding.
@dataclass(frozen=True)
class Request:
    chars: int
    voice: str
    model: str
    encoding: str


# Returns: The request in ``body``.
# Errors: TTSError for a body that is not a JSON object, with no text, or past the API's size.
def read(body: bytes) -> Request:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError) as exc:
        raise TTSError("a speech request is not JSON") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("input"), dict):
        raise TTSError("a speech request names its input")
    given = doc["input"]
    texts = [given[k] for k in ("text", "ssml", "markup", "prompt") if isinstance(given.get(k),
                                                                                    str)]
    multi = given.get("multiSpeakerMarkup") or given.get("multi_speaker_markup")
    if isinstance(multi, dict):
        texts += [str(t.get("text") or "") for t in multi.get("turns") or []
                  if isinstance(t, dict)]
    text = "".join(texts)
    if not text:
        raise TTSError("a speech request names its text")
    most = int(_table().get("max_input_bytes") or 5000)
    if len(text.encode("utf-8")) > most * 2:
        raise TTSError(f"a speech request's text is at most {most} bytes")
    voice = doc.get("voice") if isinstance(doc.get("voice"), dict) else {}
    audio = doc.get("audioConfig") if isinstance(doc.get("audioConfig"), dict) else {}
    return Request(chars=len(text), voice=str(voice.get("name") or ""),
                   model=str(voice.get("modelName") or voice.get("model_name") or ""),
                   encoding=str(audio.get("audioEncoding") or audio.get("audio_encoding")
                                or "MP3"))


# Returns: The price of a Gemini-TTS model ({text_input, audio_output}), or None.
def _gemini_price(model: str) -> dict | None:
    rows = _table().get("gemini_tts") or {}
    name = model if model in rows else next(
        (m for m in sorted(rows, key=len, reverse=True) if model.startswith(m)), None)
    return rows.get(name) if name else None


# Returns: US dollars a character for ``voice`` (by the family its name names), the highest
#   listed rate for a family not listed.
def per_char(voice: str) -> float:
    rates = _table().get("per_million_chars") or {}
    for family in sorted(rates, key=len, reverse=True):
        if f"-{family}-" in f"-{voice}-" or voice.startswith(family):
            return float(rates[family]) / 1e6
    return max((float(v) for v in rates.values()), default=160.0) / 1e6


# Returns: The most ``req`` can cost, or None for a Gemini-TTS model with no pinned price.
def worst_usd(req: Request) -> float | None:
    if req.model:
        p = _gemini_price(req.model)
        if p is None:
            return None
        rate = float(speech.table().get("slowest_chars_per_second") or 8)
        tps = float(_table().get("audio_tokens_per_second") or 25)
        return (req.chars * float(p["text_input"])
                + req.chars / rate * tps * float(p["audio_output"])) / 1e6
    return req.chars * per_char(req.voice)


# Returns: What an answer ``out`` to ``req`` costs, or None when it cannot be told (a
#   Gemini-TTS answer whose audio cannot be measured: charged at its worst case then).
def cost(req: Request, out: bytes) -> float | None:
    if not req.model:
        return req.chars * per_char(req.voice)
    p = _gemini_price(req.model)
    fmt = _MEASURED.get(req.encoding.upper())
    try:
        audio = base64.b64decode(json.loads(out).get("audioContent") or "")
    except (ValueError, TypeError, AttributeError):
        return None
    secs = speech.seconds_of(audio, fmt) if fmt else None
    if p is None or secs is None:
        return None
    tps = float(_table().get("audio_tokens_per_second") or 25)
    return (req.chars * float(p["text_input"]) + secs * tps * float(p["audio_output"])) / 1e6
