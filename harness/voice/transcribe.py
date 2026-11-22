# harness/voice/transcribe.py
# Purpose: Turns one recorded clip into text on this computer: checks the WAV, skips silence, splits it for Whisper, runs the confined driver and puts what the model wrote through the voice filters of Settings.
# Used by: harness.voice.route (the UI server's /api/voice/transcribe), harness.voice.install
#   and harness.voice.choices (the self-checks), tests/voice/.
#
# The browser sends 16-bit PCM WAV (page/voice.js records with WebAudio and writes 16 kHz mono),
# so no audio decoder is needed and none runs: read_wav accepts 16-bit PCM only, 1 or 2
# channels, 8 to 48 kHz, at most MAX_SECONDS. A clip with no frame louder than SILENCE_RMS gives
# "" without running the engine (Whisper invents words for silence). Whisper reads at most 30
# seconds at a time, so a longer clip is cut at its quietest moment between MIN_CHUNK and
# MAX_CHUNK seconds. The engine runs in a new confined process per clip (harness.runtime.confined_driver:
# Landlock, seccomp with no network, its CPU, memory, wall time and output limits), reading the
# engine and model folders and nothing of Haskap's data; the audio goes in on its stdin and is
# never written to disk. Nothing leaves this computer. With "Clean up background noise first" on
# (harness.voice.denoise), the same confined process first cleans the clip with the
# noise-removal model picked (GTCRN or a DPDFNet), and the speech model reads the cleaned clip; a
# chosen model's files
# are checked against their pins before it is used (harness.voice.choices.check_files).
#
# What the model wrote then goes through the two filters of Settings (harness.voice.speech_filter,
# each on by default): sounds that aren't words ("[Music]", "*sighs*", "【音楽】") are left out,
# and so is a stock line the model makes up in silence when it is the whole transcript of a quiet
# clip (judged from the clip's own frame levels here), and a word looped six times or more
# becomes one. Every path that turns speech into text comes here (the microphone, calls, Test your setup),
# so the filters apply to all of them.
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
# The chunk bounds (min, max seconds) of each kind of model: Whisper reads 30 seconds at most;
# Parakeet's card asks for 15 to 20 second pieces cut at silences.
CHUNK_SECONDS = {"whisper": (MIN_CHUNK, MAX_CHUNK), "nemo_transducer": (12.0, 20.0)}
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


# The bounds of one transcription: the model in use (its pinned memory; whisper base 4096 MB),
#   plus the noise-removal model's own when clean names one, on up to MAX_SECONDS of audio, a
#   few threads; a larger model gets more CPU time.
def limits(model: runtime.Model | None = None, clean=None):
    from harness.runtime.confined_driver import Limits

    memory = max(runtime.MEMORY_MB, model.memory_mb if model is not None else 0) + (
        int(clean.memory_mb) if clean is not None else 0)
    return Limits(cpu_seconds=240 if memory <= runtime.MEMORY_MB else 480, memory_mb=memory,
                  wall_seconds=120.0, output_bytes=200_000, file_mb=16)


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
#   the quietest frame between MIN_CHUNK and MAX_CHUNK seconds into the chunk (other bounds
#   when given: CHUNK_SECONDS of the model's kind); ranges with no frame above SILENCE_RMS are
#   left out (so a silent clip gives []).
def chunks(clip: Clip, bounds: tuple[float, float] = (MIN_CHUNK, MAX_CHUNK)) -> list[list[int]]:
    min_chunk, max_chunk = bounds
    rate, total = clip.rate, len(clip.samples)
    n = max(1, int(rate * FRAME_SECONDS))
    levels = frame_levels(clip.samples, rate)
    out, start = [], 0
    while start < total:
        end = total
        if total - start > max_chunk * rate:
            lo, hi = (start + int(min_chunk * rate)) // n, (start + int(max_chunk * rate)) // n
            quiet = min(range(lo, hi), key=lambda i: levels[i])
            end = min(total, quiet * n + n // 2)
        if max(levels[start // n:max(start // n + 1, end // n)], default=0.0) >= SILENCE_RMS:
            out.append([start, end])
        start = end
    return out


# Returns: The model to use: the owner's own (runtime.owner_model) when they named one, else
#   the one chosen in Settings (harness.voice.choices.in_use: pinned, installed and not failed
#   to load), else the pinned default of rt.
# Errors: VoiceError "model" when the owner's model is named but unusable.
def choose_model(rt: runtime.Runtime) -> runtime.Model:
    from harness.voice import choices

    try:
        own = runtime.owner_model()
    except runtime.OwnerModelError as exc:
        raise VoiceError("model", f"Your own speech model is not used: {exc}. Correct or remove "
                                  f"{runtime.owner_file()} to talk again.") from None
    if own is not None:
        return own
    chosen, _notice = choices.in_use()
    if chosen is None or chosen.default:
        return rt.model
    model = choices.model_of(chosen, rt)
    # Checked against its pins before it is used (each file hashed once per size and mtime): a
    # model whose files changed is not used, and the default is.
    why = choices.check_files(chosen, model)
    if why:
        choices.mark_failed(chosen.id, f"{chosen.name} is not the pinned model: {why}")
        return rt.model
    return model


# Returns: The confined driver of voice input on Haskap's interpreter, reading the engine and
#   model folders (and the owner's model files).
def driver(rt: runtime.Runtime, model: runtime.Model, clean=None):
    from harness.runtime import confined_driver as confined

    return confined.Driver(files=((HERE / "driver.py", "haskap_voice_driver.py"),),
                           python=Path(sys.executable), flags=("-I", "-S", "-B"),
                           shown=(rt.home, *model.files(), *((clean.model,) if clean else ())),
                           mark=RESULT_MARK, name="voice")


# Runs the confined driver on the clip's chunks with model; with clean (the noise-removal model,
#   a harness.voice.denoise.Cleaner: its kind and file), the driver cleans the clip with it first
#   and the speech model reads the cleaned clip.
# Returns: The driver's answer ({"ok", "text", "language"} or {"ok": False, "error", "stage"}).
# Errors: VoiceError "failed" when the engine cannot be confined here.
def _run(clip: Clip, model: runtime.Model, rt: runtime.Runtime, language: str,
         cancel: threading.Event | None, clean=None) -> dict:
    from harness.runtime import confined_driver as confined

    pcm = clip.samples if sys.byteorder == "little" else array.array("h", clip.samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    parts = {"kind": model.kind, "encoder": str(model.encoder), "decoder": str(model.decoder),
             "tokens": str(model.tokens)}
    if model.joiner is not None:
        parts["joiner"] = str(model.joiner)
    req = {"engine": str(rt.engine), "language": language[:8], "model": parts,
           "rate": clip.rate, "chunks": chunks(clip, CHUNK_SECONDS.get(model.kind, (MIN_CHUNK,
                                                                                  MAX_CHUNK))),
           "threads": min(4, os.cpu_count() or 1), "pcm": base64.b64encode(pcm.tobytes()).decode()}
    if clean is not None:
        req["denoise"] = {"kind": clean.kind, "model": str(clean.model)}
    try:
        return confined.request(req, cwd=rt.home, writable=[],
                                readable=[rt.home, *model.files(),
                                          *((clean.model,) if clean else ())],
                                limits=limits(model, clean), cancel=cancel,
                                driver=driver(rt, model, clean))
    except confined.Unavailable as exc:
        raise VoiceError("failed", f"The speech engine cannot be confined here, so it does not "
                                   f"run: {exc}") from None


# Returns: text with the sounds that aren't words left out (harness.voice.speech_filter
#   .sounds_removed: Whisper's tags, its tokens, music notes, speaker marks), tidied; "" when no
#   letter or digit is left. Whatever the switch says.
def speech_only(text: str) -> str:
    from harness.voice import speech_filter

    return speech_filter.sounds_removed(text)


# Returns: Whether the clip is quiet as harness.voice.speech_filter.quiet judges it from its frame
#   levels: only then may a stock line that is its whole transcript be left out.
def quiet(clip: Clip) -> bool:
    from harness.voice import speech_filter

    return speech_filter.quiet(frame_levels(clip.samples, clip.rate), FRAME_SECONDS)


# Returns: The noise-removal model to clean a clip with (a harness.voice.denoise.Cleaner), or
#   None: denoise None follows the switch (harness.voice.denoise.in_use; never for an install's
#   own check, use_owner False); False none; True the one picked whatever the switch says (Try
#   it); a Cleaner that one (a model's own install check).
# Errors: VoiceError "unavailable" when True and it is not downloaded or not the pinned file.
def _cleaner(denoise, use_owner: bool):
    from harness.voice import denoise as filt

    if denoise is None:
        return filt.in_use() if use_owner else None
    if denoise is False:
        return None
    if denoise is True:
        f = filt.chosen()
        path = filt.model_file(f) if f is not None else None
        why = filt.check_file(path, f) if path is not None else "it is not downloaded"
        if why:
            raise VoiceError("unavailable", f"The noise filter cannot be used: {why}.")
        return filt.cleaner(f)
    return denoise


# Turns a clip into text on this computer.
# Inputs: data is the WAV file's bytes; source "local" (the only one built); language a
#   Whisper language code, or "" to let the model tell; cancel stops the engine; rt is the
#   installation (runtime.find() when None); use_owner=False keeps to rt's model (the pinned
#   default, or the model being checked by an install), with no fallback; denoise as _cleaner
#   (by default the noise filter cleans the clip first when its switch is on: speech
#   recognition only).
# A model chosen in Settings that gives no text (it does not load, or stops at a limit) is
#   recorded as failed (harness.voice.choices.mark_failed) and the clip is turned into text with
#   the default instead; the answer's "notice" says so in plain words.
# Returns: {"text" (through the filters of Settings, harness.voice.speech_filter.apply), "wrote"
#   (what the model wrote, before them), "left_out" (the filters that changed it), "unsure" (when
#   the whole text was left out as a line made up in silence, that line, to offer back), "language", "audio_seconds", "seconds", "model", "own_model", "silent", "cleaned" (whether
#   the noise filter cleaned it), "cleaned_by" (that model's name, or "")}, and "notice" after a
#   fallback.
# Errors: VoiceError (its kind says why): not installed, not a clip this reads, too long, the
#   owner's model unusable, a provider asked for, or the engine gave no text (stopped at a
#   limit, crashed, confinement unavailable here).
def transcribe(data: bytes, *, source: str = "local", language: str = "",
               cancel: threading.Event | None = None, rt: runtime.Runtime | None = None,
               use_owner: bool = True, denoise=None) -> dict:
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
    clean = _cleaner(denoise, use_owner)
    base = {"audio_seconds": round(clip.seconds, 2), "model": model.name,
            "own_model": model.owner, "cleaned": clean is not None,
            "cleaned_by": str(getattr(clean, "name", "") or "") if clean is not None else ""}
    if not chunks(clip):
        return {"text": "", "wrote": "", "left_out": [], "unsure": "", "language": "",
                "silent": True,
                "seconds": round(time.monotonic() - started, 3), **base}
    got = _run(clip, model, rt, language, cancel, clean)
    if not got.get("ok") and language and not (cancel is not None and cancel.is_set()):
        # A language the model does not know (a browser's rarer code): let it tell instead.
        language = ""
        got = _run(clip, model, rt, language, cancel, clean)
    notice = ""
    if not got.get("ok") and use_owner and not model.owner and model.id and \
            model != rt.model and not (cancel is not None and cancel.is_set()):
        from harness.voice import choices

        choices.mark_failed(model.id, str(got.get("error") or "no answer"))
        notice = (f"{model.name} could not be used, so Haskap used {rt.model.name} instead. "
                  "You can choose a speech model again in Settings, Voice and look.")
        model = rt.model
        base.update({"model": model.name, "own_model": False})
        got = _run(clip, model, rt, language, cancel, clean)
    if not got.get("ok"):
        raise VoiceError("failed", "The speech engine gave no text: "
                                   + str(got.get("error") or "no answer")[:400])
    from harness.voice import speech_filter

    wrote = str(got.get("text") or "")
    text, left_out = speech_filter.applied(wrote, quiet=quiet(clip))
    # A line left out as made up in silence is offered back ("unsure"): the page shows it with
    # Type it anyway, so real words said softly are never lost unseen.
    unsure = speech_filter.apply(wrote, quiet=False) if not text and "made_up" in left_out else ""
    return {"text": text, "wrote": wrote.strip(), "left_out": left_out, "unsure": unsure,
            "language": str(got.get("language") or ""),
            "silent": False, "seconds": round(time.monotonic() - started, 3), **base,
            **({"notice": notice} if notice else {})}
