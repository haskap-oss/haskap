# harness/voice/transcribe.py
# Purpose: Turns one recorded clip into text on this computer: checks the WAV, skips silence, splits it for Whisper and runs the confined driver.
# Used by: harness.voice.route (the UI server's /api/voice/transcribe), harness.voice.install
#   (the self-check), tests/voice/.
#
# The browser sends 16-bit PCM WAV (page/voice.js records with WebAudio and writes 16 kHz mono),
# so no audio decoder is needed and none runs: read_wav accepts 16-bit PCM only, 1 or 2
# channels, 8 to 48 kHz, at most MAX_SECONDS. A clip with no frame louder than SILENCE_RMS gives
# "" without running the engine (Whisper invents words for silence). Whisper reads at most 30
# seconds at a time, so a longer clip is cut at its quietest moment between MIN_CHUNK and
# MAX_CHUNK seconds. The engine runs in a new confined process per clip (harness.runtime.confined_driver:
# Landlock, seccomp with no network, its CPU, memory, wall time and output limits), reading the
# engine and model folders and nothing of Haskap's data; the audio goes in on its stdin and is
# never written to disk. Nothing leaves this computer.
#
# Transcription by a provider is not built: none of Haskap's connections offers it yet, so
# source="provider" is refused in words (VoiceError kind "not_built").

from __future__ import annotations

import array
import base64
import io
import os
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

from harness.voice import runtime

HERE = Path(__file__).resolve().parent
RESULT_MARK = "HASKAP_VOICE_RESULT "
MAX_SECONDS = 120
MIN_SECONDS = 0.2
RATES = (8000, 48000)
# The largest WAV accepted: MAX_SECONDS of 16-bit stereo at 48 kHz, and its header.
MAX_WAV_BYTES = MAX_SECONDS * 48000 * 2 * 2 + 4096
MAX_CHUNK = 28.0
MIN_CHUNK = 18.0
FRAME_SECONDS = 0.03
# A frame quieter than this (RMS of 16-bit samples, about -50 dBFS) is silence.
SILENCE_RMS = 100.0
SOURCES = ("local", "provider")


# Why a clip was not turned into text. kind: "unavailable" (not installed), "refused" (not a
# clip this reads), "too_large", "model" (the owner's model is unusable), "not_built" (a
# provider), "failed" (the engine gave no text).
class VoiceError(RuntimeError):
    # Keeps the kind beside the message.
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


# A checked clip: mono 16-bit samples (native byte order) and their rate.
@dataclass(frozen=True)
class Clip:
    rate: int
    samples: array.array

    # Returns: The clip's length in seconds.
    @property
    def seconds(self) -> float:
        return len(self.samples) / self.rate


# The bounds of one transcription: whisper base on up to MAX_SECONDS of audio, a few threads.
def limits():
    from harness.runtime.confined_driver import Limits

    return Limits(cpu_seconds=240, memory_mb=4096, wall_seconds=120.0, output_bytes=200_000,
                  file_mb=16)


# Returns: The clip in data as mono 16-bit samples.
# Errors: VoiceError "too_large" over MAX_WAV_BYTES or MAX_SECONDS; "refused" when it is not
#   16-bit PCM WAV with 1 or 2 channels at 8 to 48 kHz, or shorter than MIN_SECONDS.
def read_wav(data: bytes) -> Clip:
    if len(data) > MAX_WAV_BYTES:
        raise VoiceError("too_large", f"The recording is too long: at most {MAX_SECONDS} "
                                      "seconds at a time.")
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels, width, rate, frames = (w.getnchannels(), w.getsampwidth(),
                                             w.getframerate(), w.getnframes())
            raw = w.readframes(frames)
    except (wave.Error, EOFError, ValueError) as exc:
        raise VoiceError("refused", "The recording is not a WAV file this reads (16-bit PCM): "
                                    f"{str(exc)[:120]}.") from None
    if width != 2 or channels not in (1, 2) or not RATES[0] <= rate <= RATES[1]:
        raise VoiceError("refused", "The recording must be 16-bit PCM, mono or stereo, at 8 to "
                                    f"48 kHz (it is {8 * width}-bit, {channels} channels, "
                                    f"{rate} Hz).")
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) - len(raw) % (2 * channels)])
    if sys.byteorder != "little":
        samples.byteswap()
    if channels == 2:
        samples = array.array("h", ((a + b) // 2 for a, b in zip(samples[0::2], samples[1::2])))
    clip = Clip(rate=rate, samples=samples)
    if clip.seconds > MAX_SECONDS:
        raise VoiceError("too_large", f"The recording is too long: at most {MAX_SECONDS} "
                                      "seconds at a time.")
    if clip.seconds < MIN_SECONDS:
        raise VoiceError("refused", "The recording is too short to hold any words.")
    return clip


# Returns: The RMS of each FRAME_SECONDS frame of samples.
def frame_levels(samples: array.array, rate: int) -> list[float]:
    n = max(1, int(rate * FRAME_SECONDS))
    out = []
    for i in range(0, len(samples), n):
        f = samples[i:i + n]
        out.append((sum(x * x for x in f) / len(f)) ** 0.5 if len(f) else 0.0)
    return out


# Returns: [start, end) sample ranges covering the clip, each at most MAX_CHUNK seconds, cut at
#   the quietest frame between MIN_CHUNK and MAX_CHUNK seconds into the chunk; ranges with no
#   frame above SILENCE_RMS are left out (so a silent clip gives []).
def chunks(clip: Clip) -> list[list[int]]:
    rate, total = clip.rate, len(clip.samples)
    n = max(1, int(rate * FRAME_SECONDS))
    levels = frame_levels(clip.samples, rate)
    out, start = [], 0
    while start < total:
        end = total
        if total - start > MAX_CHUNK * rate:
            lo, hi = (start + int(MIN_CHUNK * rate)) // n, (start + int(MAX_CHUNK * rate)) // n
            quiet = min(range(lo, hi), key=lambda i: levels[i])
            end = min(total, quiet * n + n // 2)
        if max(levels[start // n:max(start // n + 1, end // n)], default=0.0) >= SILENCE_RMS:
            out.append([start, end])
        start = end
    return out


# Returns: The model to use: the owner's own (runtime.owner_model) when they named one, else
#   the pinned model of rt.
# Errors: VoiceError "model" when the owner's model is named but unusable.
def choose_model(rt: runtime.Runtime) -> runtime.Model:
    try:
        own = runtime.owner_model()
    except runtime.OwnerModelError as exc:
        raise VoiceError("model", f"Your own speech model is not used: {exc}. Correct or remove "
                                  f"{runtime.owner_file()} to talk again.") from None
    return own or rt.model


# Returns: The confined driver of voice input on Haskap's interpreter, reading the engine and
#   model folders (and the owner's model files).
def driver(rt: runtime.Runtime, model: runtime.Model):
    from harness.runtime import confined_driver as confined

    return confined.Driver(files=((HERE / "driver.py", "haskap_voice_driver.py"),),
                           python=Path(sys.executable), flags=("-I", "-S", "-B"),
                           shown=(rt.home, *model.files()), mark=RESULT_MARK, name="voice")


# Turns a clip into text on this computer.
# Inputs: data is the WAV file's bytes; source "local" (the only one built); language a
#   Whisper language code, or "" to let the model tell; cancel stops the engine; rt is the
#   installation (runtime.find() when None); use_owner=False keeps to rt's pinned model.
# Returns: {"text", "language", "audio_seconds", "seconds", "model", "own_model", "silent"}.
# Errors: VoiceError (its kind says why): not installed, not a clip this reads, too long, the
#   owner's model unusable, a provider asked for, or the engine gave no text (stopped at a
#   limit, crashed, confinement unavailable here).
def transcribe(data: bytes, *, source: str = "local", language: str = "",
               cancel: threading.Event | None = None, rt: runtime.Runtime | None = None,
               use_owner: bool = True) -> dict:
    from harness.runtime import confined_driver as confined

    if source == "provider":
        raise VoiceError("not_built", "Transcription by a provider is not built: none of "
                                      "Haskap's connections offers it yet. Voice input runs on "
                                      "this computer.")
    if source not in SOURCES:
        raise VoiceError("refused", f"Unknown transcription source {source!r}.")
    started = time.monotonic()
    clip = read_wav(data)
    rt = rt or runtime.find()
    if rt is None:
        raise VoiceError("unavailable", runtime.preflight()["detail"])
    model = choose_model(rt) if use_owner else rt.model
    base = {"audio_seconds": round(clip.seconds, 2), "model": model.name,
            "own_model": model.owner}
    parts = chunks(clip)
    if not parts:
        return {"text": "", "language": "", "silent": True,
                "seconds": round(time.monotonic() - started, 3), **base}
    pcm = clip.samples if sys.byteorder == "little" else array.array("h", clip.samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    req = {"engine": str(rt.engine), "language": language[:8],
           "model": {"encoder": str(model.encoder), "decoder": str(model.decoder),
                     "tokens": str(model.tokens)},
           "rate": clip.rate, "chunks": parts, "threads": min(4, os.cpu_count() or 1),
           "pcm": base64.b64encode(pcm.tobytes()).decode()}
    try:
        got = confined.request(req, cwd=rt.home, writable=[], readable=[rt.home, *model.files()],
                               limits=limits(), cancel=cancel, driver=driver(rt, model))
    except confined.Unavailable as exc:
        raise VoiceError("failed", f"The speech engine cannot be confined here, so it does not "
                                   f"run: {exc}") from None
    if not got.get("ok"):
        raise VoiceError("failed", "The speech engine gave no text: "
                                   + str(got.get("error") or "no answer")[:400])
    return {"text": str(got.get("text") or "").strip(), "language": str(got.get("language") or ""),
            "silent": False, "seconds": round(time.monotonic() - started, 3), **base}
