# harness/voice/driver.py
# Purpose: The confined speech driver: turns one clip of 16-bit PCM into text with the pinned sherpa-onnx engine.
# Used by: harness.voice.transcribe (copied into the run's scratch folder as haskap_voice_driver.py
#   and run as [python, -I, -S, -B, haskap_voice_driver.py] through harness.cad.confined, the
#   request as JSON on stdin).
#
# It imports nothing of Haskap's: the standard library, and sherpa_onnx from the engine folder
# the request names (read-only to it). It reads one request, lowers its own limits (CPU seconds,
# memory MB, largest file MB, no core files) before the engine loads, decodes each chunk the
# caller chose (Whisper reads at most 30 seconds at a time) and prints one answer line:
# RESULT_MARK followed by JSON ({"ok": true, "text", "language"} or {"ok": false, "error"}).
# It has no network (seccomp, harness.runtime.confine) and writes only its scratch folder.

from __future__ import annotations

import array
import base64
import json
import resource
import sys
import time

RESULT_MARK = "HASKAP_VOICE_RESULT "


# Lowers this process's limits to limits ([cpu seconds, memory MB, largest file MB]); no
# core files. Threads stay allowed: the engine decodes on a few.
def _limit(limits) -> None:
    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 60, 3072, 16
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


# Prints the answer line and returns the exit code (0 when ok).
def _answer(obj: dict) -> int:
    sys.stdout.write(RESULT_MARK + json.dumps(obj) + "\n")
    sys.stdout.flush()
    return 0 if obj.get("ok") else 1


# Returns: The text of the clip (each chunk decoded on its own, the texts joined with spaces)
#   and the language the engine heard first.
def transcribe(req: dict) -> dict:
    sys.path.append(str(req["engine"]))
    import sherpa_onnx

    model = req["model"]
    rec = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(model["encoder"]), decoder=str(model["decoder"]),
        tokens=str(model["tokens"]), language=str(req.get("language") or ""),
        task="transcribe", num_threads=max(1, min(8, int(req.get("threads") or 2))))
    rate = int(req["rate"])
    pcm = array.array("h")
    pcm.frombytes(base64.b64decode(req["pcm"]))
    if sys.byteorder != "little":
        pcm.byteswap()
    texts, language = [], ""
    started = time.monotonic()
    for start, end in req.get("chunks") or [[0, len(pcm)]]:
        stream = rec.create_stream()
        stream.accept_waveform(rate, [x / 32768.0 for x in pcm[int(start):int(end)]])
        rec.decode_stream(stream)
        text = (stream.result.text or "").strip()
        if text:
            texts.append(text)
            language = language or str(getattr(stream.result, "lang", "") or "")
    return {"ok": True, "text": " ".join(texts), "language": language.strip("<|>"),
            "decode_seconds": round(time.monotonic() - started, 3)}


# Reads the request from stdin, sets the limits and prints the answer.
def main() -> int:
    try:
        req = json.loads(sys.stdin.read())
    except ValueError:
        return _answer({"ok": False, "error": "the request was not JSON"})
    _limit(req.get("limits"))
    try:
        return _answer(transcribe(req))
    except MemoryError:
        return _answer({"ok": False, "error": "it ran out of its memory limit"})
    except Exception as exc:  # noqa: BLE001 - every failure becomes the answer line
        return _answer({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})


if __name__ == "__main__":
    sys.exit(main())
