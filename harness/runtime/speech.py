# harness/runtime/speech.py
# Purpose: Speech an entry makes through Haskap's proxy: OpenAI's speech API (/audio/speech), on
#   the run's grant, paid by an OpenAI API key whatever provider the run's text model is on. Each
#   request is read for its model, its text and its speed, reserved at its worst case from the
#   pinned prices (config/speech-prices.yaml) inside the run's API spending limit, and charged:
#   tts-1 and tts-1-hd per character of its text; gpt-4o-mini-tts from the usage its streamed
#   answer reports, else per second of the audio it made (WAV, PCM and MP3 are measured), else at
#   its worst case.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), tests/providers/test_speech.py.

from __future__ import annotations

import base64
import functools
import json
import struct
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native

ROUTE = "/audio/speech"
PRICES_FILE = Path(__file__).resolve().parents[2] / "config" / "speech-prices.yaml"
PAYER = "openai"
CONNECT = ("Speech with OpenAI's voices is made with an OpenAI API key, and none is connected: "
           "connect one in Settings, Model providers.")
PCM_RATE = 24_000          # OpenAI's raw PCM: 24 kHz, 16-bit, mono


class SpeechError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return native.yaml(PRICES_FILE.read_text(encoding="utf-8")) or {}


# One model's pinned price: per million characters, or per million text and audio tokens.
@dataclass(frozen=True)
class Price:
    model: str
    per_million_chars: float = 0.0
    text_input: float = 0.0
    audio_output: float = 0.0


# Returns: The pinned price of speech model ``model`` (a dated snapshot as its model), or None.
def price_of(model: str) -> Price | None:
    rows = table().get(PAYER) or {}
    name = model if model in rows else next(
        (m for m in sorted(rows, key=len, reverse=True) if model.startswith(m + "-")), None)
    row = rows.get(name) if name else None
    if not isinstance(row, dict):
        return None
    return Price(model=f"{PAYER}/{model}", **{k: float(v) for k, v in row.items()
                                              if k in ("per_million_chars", "text_input",
                                                       "audio_output")})


# One speech request, read: its model, its text's length, its speed, the audio format it asks
# for, whether it asks for server-sent events.
@dataclass(frozen=True)
class Request:
    model: str
    chars: int
    speed: float
    fmt: str
    sse: bool


# Returns: The speech request in ``body``.
# Errors: SpeechError for a body that is not a JSON object, with no model or text, a text past
#   the API's length, or a speed outside 0.25 to 4.
def read(body: bytes) -> Request:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError) as exc:
        raise SpeechError("a speech request is not JSON") from exc
    if not isinstance(doc, dict):
        raise SpeechError("a speech request is not a JSON object")
    model, text = str(doc.get("model") or ""), doc.get("input")
    if not model or not isinstance(text, str) or not text:
        raise SpeechError("a speech request names a model and its text")
    most = int(table().get("max_input_chars") or 4096)
    if len(text) > most:
        raise SpeechError(f"a speech request's text is at most {most} characters")
    try:
        speed = float(doc.get("speed") or 1.0)
    except (TypeError, ValueError) as exc:
        raise SpeechError("a speech request's speed is not a number") from exc
    if not 0.25 <= speed <= 4.0:
        raise SpeechError("a speech request's speed is 0.25 to 4")
    return Request(model=model, chars=len(text), speed=speed,
                   fmt=str(doc.get("response_format") or "mp3"),
                   sse=doc.get("stream_format") == "sse")


# Returns: The longest audio ``req`` can make, in seconds.
def longest_seconds(req: Request) -> float:
    rate = float(table().get("slowest_chars_per_second") or 8)
    return req.chars / rate / req.speed


# Returns: The most ``req`` can cost at ``price``: its characters, or its text at a token a
#   character and its longest audio in audio tokens.
def worst_usd(price: Price, req: Request) -> float:
    if price.per_million_chars:
        return req.chars * price.per_million_chars / 1e6
    tps = float(table().get("audio_tokens_per_second") or 20.84)
    return (req.chars * price.text_input + longest_seconds(req) * tps * price.audio_output) / 1e6


# Returns: The seconds of audio in ``out`` in format ``fmt`` (WAV, PCM, MP3), or None when it
#   cannot be measured.
def seconds_of(out: bytes, fmt: str) -> float | None:
    if fmt == "pcm":
        return len(out) / (PCM_RATE * 2)
    if fmt == "wav":
        return _wav_seconds(out)
    if fmt == "mp3":
        return _mp3_seconds(out)
    return None


def _wav_seconds(out: bytes) -> float | None:
    if len(out) < 12 or out[:4] != b"RIFF" or out[8:12] != b"WAVE":
        return None
    i, rate, data = 12, 0, None
    while i + 8 <= len(out):
        cid, size = out[i:i + 4], struct.unpack("<I", out[i + 4:i + 8])[0]
        if cid == b"fmt " and i + 16 <= len(out):
            rate = struct.unpack("<I", out[i + 16:i + 20])[0]     # bytes a second
        elif cid == b"data":
            # A streamed WAV may give its data size as unknown (0 or 0xFFFFFFFF): the rest.
            data = len(out) - i - 8 if size in (0, 0xFFFFFFFF) else min(size, len(out) - i - 8)
            break
        i += 8 + size + (size & 1)
    return data / rate if rate and data is not None else None


_MP3_BITRATES = {  # (MPEG-1, layer III) and (MPEG-2/2.5, layer III), kbit/s by index
    1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mp3_seconds(out: bytes) -> float | None:
    i = 0
    if out[:3] == b"ID3" and len(out) >= 10:
        i = 10 + ((out[6] & 0x7F) << 21 | (out[7] & 0x7F) << 14 | (out[8] & 0x7F) << 7
                  | (out[9] & 0x7F))
    seconds, frames = 0.0, 0
    while i + 4 <= len(out):
        h = int.from_bytes(out[i:i + 4], "big")
        version, layer = (h >> 19) & 3, (h >> 17) & 3
        b, r, pad = (h >> 12) & 15, (h >> 10) & 3, (h >> 9) & 1
        if (h >> 21) != 0x7FF or version == 1 or layer != 1 or b in (0, 15) or r == 3:
            i += 1          # not a layer III frame header: look on
            continue
        rate = _MP3_RATES[version][r]
        mpeg1 = version == 3
        bitrate = _MP3_BITRATES[1 if mpeg1 else 2][b] * 1000
        samples = 1152 if mpeg1 else 576
        length = samples // 8 * bitrate // rate + pad
        if length <= 4:
            i += 1
            continue
        seconds += samples / rate
        frames += 1
        i += length
    return seconds if frames else None


# Returns: The usage a server-sent speech answer reports (its speech.audio.done event's), or
#   None; and the audio its deltas carry.
def sse_usage(out: bytes) -> tuple[dict | None, bytes]:
    usage, audio = None, b""
    for line in out.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        try:
            ev = json.loads(line[5:].strip())
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "speech.audio.delta" and isinstance(ev.get("audio"), str):
            try:
                audio += base64.b64decode(ev["audio"])
            except ValueError:
                pass
        elif isinstance(ev.get("usage"), dict):
            usage = ev["usage"]
    return usage, audio


# Returns: (what an answer ``out`` to ``req`` costs at ``price``, its usage as recorded), or
#   (None, {}) when it cannot be told (charged at its worst case then).
def cost(price: Price, req: Request, out: bytes) -> tuple[float | None, dict]:
    if price.per_million_chars:
        return req.chars * price.per_million_chars / 1e6, {"prompt": req.chars, "output": 0}
    if req.sse:
        usage, audio = sse_usage(out)
        if usage is not None:
            i, o = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
            return (i * price.text_input + o * price.audio_output) / 1e6, {"prompt": i,
                                                                          "output": o}
        secs = seconds_of(audio, req.fmt)
    else:
        secs = seconds_of(out, req.fmt)
    if secs is None:
        return None, {}
    tokens = round(secs * float(table().get("audio_tokens_per_second") or 20.84))
    return ((req.chars * price.text_input + tokens * price.audio_output) / 1e6,
            {"prompt": req.chars, "output": tokens})
