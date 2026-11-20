# harness/voice/route.py
# Purpose: Answers the page's voice input requests (POST /api/voice/transcribe): whether voice input is ready, one clip turned into text, and choosing or removing a speech model.
# Used by: harness.ui.server (Handler._do_post, after the Host check, the same-site rule and the
#   owner's session, like every other write); tests/voice/test_voice_route.py.
#
# The body is JSON like every other write (the same-site rule depends on it), read here before
# the server's small JSON body parser, and only up to MAX_UPLOAD bytes, checked from
# Content-Length before anything is read: {"op": "status"}, {"op": "transcribe", "audio":
# <a 16-bit PCM WAV, base64>, "source": "local", "language": ""}, or the speech model choice of
# Settings (harness.voice.choices): {"op": "choose", "model": <id>} (an installed one is used
# from then on; another starts installing, then is used), {"op": "remove", "model": <id>}. One
# clip is transcribed at a time (another gets 429 at once). The audio is kept only in memory for the request, never
# written, logged or recorded; the text goes back to the page, which puts it in the box without
# sending anything.

from __future__ import annotations

import base64
import binascii
import json
import threading

from harness.voice import choices, runtime, transcribe

# The largest request: the largest WAV, base64-encoded, and the JSON around it.
MAX_UPLOAD = transcribe.MAX_WAV_BYTES * 4 // 3 + 4096
# The HTTP status of each VoiceError kind.
STATUS = {"unavailable": 503, "refused": 415, "too_large": 413, "model": 409,
          "not_built": 501, "failed": 500}
_BUSY = threading.Lock()


# Returns: (200, whether voice input is ready here, the limits the page records within, and the
#   speech models one may choose: choices.overview()).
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
                 "local": True, "provider": "not built",
                 "max_seconds": transcribe.MAX_SECONDS, "rate": 16000, **choices.overview()}


# Returns: (status, body) of a model choice op: 200 with the new status (and the install state
#   when one started), 409 when it cannot be done (in words), 400 without a model.
def _model_op(op: str, body: dict) -> tuple[int, dict]:
    cid = str(body.get("model") or "")
    if not cid:
        return 400, {"error": "Say which speech model.", "kind": "voice"}
    try:
        got = choices.choose(cid) if op == "choose" else (choices.remove(cid) or {"state": "removed"})
    except choices.ChoiceError as exc:
        return 409, {"error": str(exc), "kind": "voice"}
    except OSError as exc:
        return 500, {"error": f"It could not be done: {exc.strerror or exc}", "kind": "voice"}
    return 200, {**status()[1], "result": got}


# Answers one request of length bytes read from stream.
# Returns: (status, body): 200 with the status or {"text", ...}; 400 empty or unreadable;
#   409 a model choice that cannot be made;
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
        if op in ("choose", "remove"):
            return _model_op(op, body)
        if op != "transcribe":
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
        got = transcribe.transcribe(data, source=str(body.get("source") or "local"),
                                    language=str(body.get("language") or ""))
    except transcribe.VoiceError as exc:
        return STATUS.get(exc.kind, 500), {"error": str(exc), "kind": "voice",
                                           "reason": exc.kind}
    finally:
        _BUSY.release()
    return 200, got
