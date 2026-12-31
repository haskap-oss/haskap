# harness/runtime/transcription.py
# Purpose: Speech an entry has recognised through Haskap's proxy: OpenRouter's speech-to-text API
#   (/audio/transcriptions, its JSON form: the audio inline as input_audio, base64), on the run's
#   grant, paid by an OpenRouter API key whatever provider the run's text model is on. Each
#   request is read for its model and its audio, the audio measured from the request itself
#   (WAV from its format and data, MP3 frame by frame), reserved at its worst case from the
#   pinned price per hour (config/transcription-prices.yaml) inside the run's API spending
#   limit, and charged: the cost OpenRouter's answer reports (usage.cost), else its measured
#   length at the pinned price. Audio it cannot measure (another format, a URL the provider
#   fetches itself, a multipart upload) is refused unsent: its cost could not be bounded.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), tests/providers/test_transcription.py.

from __future__ import annotations

import base64
import binascii
import functools
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native

ROUTE = "/audio/transcriptions"
PRICES_FILE = Path(__file__).resolve().parents[2] / "config" / "transcription-prices.yaml"
PAYER = "openrouter"
CONNECT = ("Speech recognition through OpenRouter (MAI-Transcribe and the like) is paid with an "
           "OpenRouter API key, and none is connected: connect one in Settings, Model providers.")
# The most a request may hold (the in-jail forwarder's own bound on a request's body).
MAX_BYTES = 64 * 1024 * 1024
# The WAV encodings measured: PCM, IEEE float, A-law, mu-law, and the extensible header.
_WAV_TAGS = (1, 3, 6, 7, 0xFFFE)


class TranscriptionError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return native.yaml(PRICES_FILE.read_text(encoding="utf-8")) or {}


# One model's pinned price: dollars per hour of audio.
@dataclass(frozen=True)
class Price:
    model: str
    per_hour: float


# Returns: The pinned price of OpenRouter speech-to-text model ``model``, or None.
def price_of(model: str) -> Price | None:
    row = (table().get(PAYER) or {}).get(model)
    if not isinstance(row, dict) or "per_hour" not in row:
        return None
    return Price(model=f"{PAYER}/{model}", per_hour=float(row["per_hour"]))


# One transcription request, read: its model, its audio's format, length (seconds) and size.
@dataclass(frozen=True)
class Request:
    model: str
    fmt: str
    seconds: float
    size: int


# Returns: The transcription request in ``body`` (sent with Content-Type ``content_type``).
# Errors: TranscriptionError for a multipart upload, a body that is not a JSON object, with no
#   model or inline audio, audio the provider would fetch from a URL, audio that is not base64,
#   or audio whose length cannot be measured (a format other than WAV and MP3, or a WAV or MP3
#   that does not parse).
def read(body: bytes, content_type: str = "application/json") -> Request:
    if "multipart/" in (content_type or "").lower():
        raise TranscriptionError("a transcription request is sent as JSON with its audio inline "
                                 "(input_audio); a multipart upload is not measured")
    if len(body or b"") > MAX_BYTES:
        raise TranscriptionError(f"a transcription request is at most {MAX_BYTES} bytes")
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError) as exc:
        raise TranscriptionError("a transcription request is not JSON") from exc
    if not isinstance(doc, dict):
        raise TranscriptionError("a transcription request is not a JSON object")
    model, audio = str(doc.get("model") or ""), doc.get("input_audio")
    if not model or not isinstance(audio, dict):
        raise TranscriptionError("a transcription request names a model and its input_audio")
    if doc.get("source_url") or audio.get("url"):
        raise TranscriptionError("audio the provider fetches from an address cannot be measured "
                                 "here; send it inline (input_audio.data)")
    data, fmt = audio.get("data"), str(audio.get("format") or "").lower()
    if not isinstance(data, str) or not data:
        raise TranscriptionError("a transcription request's input_audio holds its data")
    try:
        raw = base64.b64decode("".join(data.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TranscriptionError("its input_audio.data is not base64") from exc
    if fmt == "wav":
        seconds = wav_seconds(raw)
    elif fmt == "mp3":
        from harness.runtime import speech

        seconds = speech.seconds_of(raw, "mp3")
    else:
        raise TranscriptionError(f"audio in {fmt or 'an unnamed format'} cannot be measured "
                                 "here (WAV and MP3 can)")
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        raise TranscriptionError(f"its {fmt.upper()} audio's length cannot be measured")
    return Request(model=model, fmt=fmt, seconds=seconds, size=len(raw))


# Returns: The seconds of audio in WAV ``out``, from its format chunk (channels, sample rate,
#   bits a sample) and everything from its data chunk to the end of the file (a streamed WAV,
#   such as FFmpeg's to a pipe, gives its data size as unknown); None for a WAV that does not
#   parse, an encoding not measured (_WAV_TAGS), or a format that does not hold together.
def wav_seconds(out: bytes) -> float | None:
    if len(out) < 12 or out[:4] != b"RIFF" or out[8:12] != b"WAVE":
        return None
    i, fmt = 12, None
    while i + 8 <= len(out):
        cid, size = out[i:i + 4], struct.unpack("<I", out[i + 4:i + 8])[0]
        if cid == b"fmt " and size >= 16 and i + 24 <= len(out):
            fmt = struct.unpack("<HHIIHH", out[i + 8:i + 24])
        elif cid == b"data":
            if fmt is None:
                return None
            tag, channels, rate, _byte_rate, align, bits = fmt
            if (tag not in _WAV_TAGS or not 1 <= channels <= 16 or not 1000 <= rate <= 384_000
                    or bits not in (8, 16, 24, 32, 64) or align != channels * bits // 8):
                return None
            return (len(out) - i - 8) / (rate * align)
        i += 8 + size + (size & 1)
    return None


# Returns: The seconds ``seconds`` of audio are billed as at most: rounded up to the whole
#   second, never under the pinned least (min_billed_seconds).
def billed_seconds(seconds: float) -> int:
    least = int(table().get("min_billed_seconds") or 1)
    return max(least, math.ceil(seconds - 1e-9))


# Returns: The most ``req`` can cost at ``price``: its billed seconds at the price per hour.
def worst_usd(price: Price, req: Request) -> float:
    return billed_seconds(req.seconds) * price.per_hour / 3600


# Returns: (what answer ``out`` to ``req`` costs at ``price``, the seconds of audio it billed):
#   the usage.cost it reports when it reports one, else ``req``'s measured length at the
#   pinned price; (None, seconds) for an answer that is not JSON (charged at its worst case).
def cost(price: Price, req: Request, out: bytes) -> tuple[float | None, float]:
    try:
        doc = json.loads(out or b"")
    except (ValueError, RecursionError):
        return None, req.seconds
    usage = doc.get("usage") if isinstance(doc, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    secs = usage.get("seconds")
    secs = float(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) \
        and math.isfinite(secs) and secs >= 0 else req.seconds
    spent = usage.get("cost")
    if isinstance(spent, (int, float)) and not isinstance(spent, bool) \
            and math.isfinite(spent) and spent >= 0:
        return float(spent), secs
    return billed_seconds(req.seconds) * price.per_hour / 3600, secs
