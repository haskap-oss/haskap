# harness/voice/route.py
# Purpose: Answers the page's voice input requests (POST /api/voice/transcribe): whether voice input is ready, one clip turned into text, the speech models (download, cancel, pick, delete), the noise filter (its switch, its models' download, cancel, pick and delete), Test your setup and the two voice filters' switches.
# Used by: harness.ui.server (Handler._do_post, after the Host check, the same-site rule and the
#   owner's session, like every other write; GET /api/voice/status reads status());
#   tests/voice/test_voice_route.py, tests/voice/test_voice_models.py,
#   tests/voice/test_voice_denoise.py, tests/voice/test_speech_filter.py.
#
# The body is JSON like every other write (the same-site rule depends on it), read here before
# the server's small JSON body parser, and only up to MAX_UPLOAD bytes, checked from
# Content-Length before anything is read: {"op": "status"}, {"op": "transcribe", "audio":
# <a 16-bit PCM WAV, base64>, "source": "local", "language": ""}; the speech models of Settings
# (harness.voice.choices): {"op": "download", "model": <id>} (in the background, through
# Haskap's installer), {"op": "cancel", "model"}, {"op": "choose", "model"} (only a downloaded
# one), {"op": "remove", "model"} (not the one in use); the noise filter (harness.voice.denoise):
# {"op": "denoise", "on": bool} (turning it on downloads the model picked when it is not yet),
# {"op": "denoise_download", "model"} (one at a time; the one picked when no model is named),
# {"op": "denoise_cancel"}, {"op": "denoise_choose", "model"} (only a downloaded one),
# {"op": "denoise_remove", "model"} (not the one picked), and {"op": "try_denoise", "audio",
# "language"}: Test your setup, the same clip turned into text without and (once downloaded) with
# the noise-removal model picked, each with what the model wrote before the voice filters; the voice
# filters (harness.voice.speech_filter): {"op": "filter", "filter": "sounds" | "made_up", "on"}.
# One clip is transcribed at a time (another gets 429 at once). The audio is kept only
# in memory for the request, never written, logged or recorded; the text goes back to the page,
# which puts it in the box without sending anything.

from __future__ import annotations

import base64
import binascii
import json
import threading

from harness.voice import choices, denoise, runtime, speech_filter, transcribe

# The largest request: the largest WAV, base64-encoded, and the JSON around it.
MAX_UPLOAD = transcribe.MAX_WAV_BYTES * 4 // 3 + 4096
# The HTTP status of each VoiceError kind.
STATUS = {"unavailable": 503, "refused": 415, "too_large": 413, "model": 409,
          "not_built": 501, "failed": 500}
MODEL_OPS = ("choose", "remove", "download", "cancel")
DENOISE_OPS = ("denoise", "denoise_download", "denoise_cancel", "denoise_remove",
               "denoise_choose")
# The words Settings says about where the speech goes.
PRIVACY = ("Everything runs on this computer. Nothing you say is sent anywhere to be written "
           "down.")
_BUSY = threading.Lock()


# Returns: (200, whether voice input is ready here, the limits the page records within, the
#   speech models with their states (choices.overview(): "ready" says whether the microphone
#   can listen now), the noise filter (denoise.overview(): its switch and its models) and the
#   voice filters (speech_filter.overview(): the two switches and their examples)).
def status() -> tuple[int, dict]:
    pre = runtime.preflight()
    own = None
    try:
        model = runtime.owner_model()
        own = {"name": model.name} if model is not None else None
    except runtime.OwnerModelError as exc:
        own = {"error": str(exc)}
    return 200, {"state": pre["state"], "detail": pre["detail"], "fix": pre["fix"],
                 "model": pre["model"], "engine": pre["engine"], "own_model": own,
                 "local": True, "provider": "not built", "privacy": PRIVACY,
                 "max_seconds": transcribe.MAX_SECONDS, "rate": 16000, **choices.overview(),
                 "denoise": denoise.overview(), "filters": speech_filter.overview()}


# Returns: (status, body) of a model op: 200 with the new status and what was done, 409 when it
#   cannot be done (in words), 400 without a model.
def _model_op(op: str, body: dict) -> tuple[int, dict]:
    cid = str(body.get("model") or "")
    if not cid:
        return 400, {"error": "Say which speech model.", "kind": "voice"}
    try:
        if op == "choose":
            got = choices.choose(cid)
        elif op == "download":
            got = choices.start_download(cid)
        elif op == "cancel":
            got = choices.cancel(cid)
        else:
            choices.remove(cid)
            got = {"state": "removed"}
    except choices.ChoiceError as exc:
        return 409, {"error": str(exc), "kind": "voice"}
    except OSError as exc:
        return 500, {"error": f"It could not be done: {exc.strerror or exc}", "kind": "voice"}
    return 200, {**status()[1], "result": got}


# Returns: (status, body) of a noise filter op: 200 with the new status and what was done, 409
#   when it cannot be done.
def _denoise_op(op: str, body: dict) -> tuple[int, dict]:
    if not denoise.catalogue():
        return 409, {"error": "This Haskap pins no noise filter.", "kind": "voice"}
    fid = str(body.get("model") or "") or None
    if op in ("denoise_choose", "denoise_remove") and not fid:
        return 400, {"error": "Say which noise-removal model.", "kind": "voice"}
    try:
        if op == "denoise":
            got = {"state": "set", "download": denoise.set_enabled(bool(body.get("on")))}
        elif op == "denoise_download":
            got = denoise.start_download(fid)
        elif op == "denoise_cancel":
            got = denoise.cancel(fid)
        elif op == "denoise_choose":
            got = denoise.choose(fid)
        else:
            denoise.remove(fid)
            got = {"state": "removed"}
    except ValueError as exc:
        return 409, {"error": str(exc), "kind": "voice"}
    except OSError as exc:
        return 500, {"error": f"It could not be done: {exc.strerror or exc}", "kind": "voice"}
    return 200, {**status()[1], "result": got}


# Returns: (status, body) of a voice filter's switch ({"op": "filter", "filter": "sounds" |
#   "made_up", "on": bool}): 200 with the new status, 400 for another filter.
def _filter_op(body: dict) -> tuple[int, dict]:
    try:
        speech_filter.set_setting(str(body.get("filter") or ""), bool(body.get("on")))
    except ValueError as exc:
        return 400, {"error": str(exc), "kind": "voice"}
    except OSError as exc:
        return 500, {"error": f"It could not be done: {exc.strerror or exc}", "kind": "voice"}
    return 200, {**status()[1], "result": {"state": "set"}}


# Returns: (status, body) of Test your setup: the clip in data turned into text with the speech
#   model in use and the voice filters, without the noise filter and, when the one picked is
#   downloaded, with it too ({"raw": {...}, "cleaned": {...} or None, "name": its name,
#   "denoise_on": whether the switch is on, so which of the two is what gets typed}, each as
#   transcribe gives it, with "wrote" and "left_out"); the VoiceError status otherwise.
def _try(data: bytes, body: dict) -> tuple[int, dict]:
    language = str(body.get("language") or "")
    have = denoise.model_file() is not None
    try:
        raw = transcribe.transcribe(data, language=language, denoise=False)
        cleaned = transcribe.transcribe(data, language=language, denoise=True) if have else None
    except transcribe.VoiceError as exc:
        return STATUS.get(exc.kind, 500), {"error": str(exc), "kind": "voice",
                                           "reason": exc.kind}
    picked = denoise.chosen()
    return 200, {"raw": raw, "cleaned": cleaned, "name": picked.name if picked and have else "",
                 "denoise_on": denoise.enabled() and have}


# Answers one request of length bytes read from stream.
# Returns: (status, body): 200 with the status or {"text", ...}; 400 empty or unreadable;
#   409 a model or noise filter op that cannot be done;
#   413 over MAX_UPLOAD or too long a clip; 415 not a clip this reads; 429 another clip is being
#   transcribed; 409 the owner's model unusable; 501 a provider asked for; 503 not installed;
#   500 the engine gave no text.
def answer(length: int, stream) -> tuple[int, dict]:
    if length <= 0:
        return 400, {"error": "Nothing was sent.", "kind": "voice"}
    if length > MAX_UPLOAD:
        return 413, {"error": f"The recording is too long: at most {transcribe.MAX_SECONDS} "
                              "seconds at a time.", "kind": "voice"}
    try:
        body = json.loads(stream.read(length))
        if not isinstance(body, dict):
            raise TypeError("not an object")
        op = str(body.get("op") or "transcribe")
        if op == "status":
            return status()
        if op in MODEL_OPS:
            return _model_op(op, body)
        if op in DENOISE_OPS:
            return _denoise_op(op, body)
        if op == "filter":
            return _filter_op(body)
        if op not in ("transcribe", "try_denoise"):
            raise ValueError(op)
        data = base64.b64decode(str(body.get("audio") or ""), validate=True)
    except (ValueError, TypeError, binascii.Error):
        return 400, {"error": "The recording could not be read.", "kind": "voice"}
    if not data:
        return 400, {"error": "The recording is empty.", "kind": "voice"}
    if not _BUSY.acquire(blocking=False):
        return 429, {"error": "Another recording is being turned into text; try again in a "
                              "moment.", "kind": "voice"}
    try:
        if op == "try_denoise":
            return _try(data, body)
        got = transcribe.transcribe(data, source=str(body.get("source") or "local"),
                                    language=str(body.get("language") or ""))
    except transcribe.VoiceError as exc:
        return STATUS.get(exc.kind, 500), {"error": str(exc), "kind": "voice",
                                           "reason": exc.kind}
    finally:
        _BUSY.release()
    return 200, got
