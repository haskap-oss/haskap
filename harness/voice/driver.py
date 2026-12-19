# harness/voice/driver.py
# Purpose: The confined speech driver: turns one clip of 16-bit PCM into text with the pinned sherpa-onnx engine and the model in use.
# Used by: harness.voice.transcribe (copied into the run's scratch folder as haskap_voice_driver.py
#   and run as [python, -I, -S, -B, haskap_voice_driver.py] through
#   harness.runtime.confined_driver, the request as JSON on stdin).
#
# It imports nothing of Haskap's: the standard library, and sherpa_onnx from the engine folder
# the request names (read-only to it). It reads one request, lowers its own limits (CPU seconds,
# memory MB, largest file MB, no core files) before the engine loads the model of the kind the
# request names, cleans the clip first with the request's noise-removal model when it names one
# ("denoise": GTCRN or a DPDFNet, harness.voice.denoise), decodes each chunk the caller chose
# (Whisper reads at most 30 seconds at a
# time) and prints one answer line: RESULT_MARK followed by JSON ({"ok": true, "text",
# "language"} or {"ok": false, "error"}, with "stage": "load" when the model did not load).
# It has no network (seccomp, harness.runtime.confine) and writes only its scratch folder.

from __future__ import annotations

import array
import base64
import json
import sys
import time

RESULT_MARK = "HASKAP_VOICE_RESULT "


# Lowers this process's limits to limits ([cpu seconds, memory MB, largest file MB]); no
# core files. Threads stay allowed: the engine decodes on a few.
def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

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


# Returns: The engine's recognizer of the request's model, by its kind: "whisper" (encoder,
#   decoder, tokens; the language asked for or "" to let it tell) or "nemo_transducer" (NVIDIA
#   Parakeet TDT: encoder, decoder, joiner, tokens).
# Errors: ValueError for another kind; whatever the engine raises when the files do not load.
def _recognizer(sherpa_onnx, req: dict):
    model, threads = req["model"], max(1, min(8, int(req.get("threads") or 2)))
    kind = str(model.get("kind") or "whisper")
    if kind == "whisper":
        return sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=str(model["encoder"]), decoder=str(model["decoder"]),
            tokens=str(model["tokens"]), language=str(req.get("language") or ""),
            task="transcribe", num_threads=threads)
    if kind == "nemo_transducer":
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(model["encoder"]), decoder=str(model["decoder"]),
            joiner=str(model["joiner"]), tokens=str(model["tokens"]),
            model_type="nemo_transducer", num_threads=threads)
    raise ValueError(f"this driver loads no {kind!r} model")


# Returns: (the clip cleaned by the request's noise-removal model, its rate, the chunks in
#   samples of that rate) for samples (floats, -1 to 1) at rate. The model's kind says how the
#   engine loads it: "gtcrn" (OfflineSpeechDenoiserModelConfig's gtcrn) or "dpdfnet" (its
#   dpdfnet, which the pinned 2.0.3 has). sherpa-onnx's OfflineSpeechDenoiser gives the clip at
#   the model's own rate, so the chunk bounds are scaled when that differs.
# Errors: ValueError for a kind it does not run; whatever the engine raises when it does not load.
def denoise(sherpa_onnx, req: dict, samples: list, rate: int, chunks: list) -> tuple:
    spec = req["denoise"]
    kind, path = str(spec.get("kind") or "gtcrn"), str(spec["model"])
    if kind == "gtcrn":
        part = {"gtcrn": sherpa_onnx.OfflineSpeechDenoiserGtcrnModelConfig(model=path)}
    elif kind == "dpdfnet":
        part = {"dpdfnet": sherpa_onnx.OfflineSpeechDenoiserDpdfNetModelConfig(model=path)}
    else:
        raise ValueError(f"this driver runs no {spec.get('kind')!r} noise filter")
    threads = max(1, min(8, int(req.get("threads") or 2)))
    config = sherpa_onnx.OfflineSpeechDenoiserConfig(
        model=sherpa_onnx.OfflineSpeechDenoiserModelConfig(**part, num_threads=threads))
    out = sherpa_onnx.OfflineSpeechDenoiser(config)(samples, rate)
    got, got_rate = list(out.samples), int(out.sample_rate)
    if got_rate != rate:
        ratio = got_rate / rate
        chunks = [[int(s * ratio), min(len(got), int(e * ratio))] for s, e in chunks]
    return got, got_rate, chunks


# Returns: The text of the clip (each chunk decoded on its own, the texts joined with spaces)
#   and the language the engine heard first; {"ok": False, "stage": "load", "error"} when the
#   model does not load.
def transcribe(req: dict) -> dict:
    sys.path.append(str(req["engine"]))
    import sherpa_onnx

    try:
        rec = _recognizer(sherpa_onnx, req)
    except MemoryError:
        return {"ok": False, "stage": "load", "error": "it ran out of its memory limit while "
                                                        "loading the model"}
    except Exception as exc:  # noqa: BLE001 - a model that does not load is the answer
        return {"ok": False, "stage": "load", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    rate = int(req["rate"])
    pcm = array.array("h")
    pcm.frombytes(base64.b64decode(req["pcm"]))
    if sys.byteorder != "little":
        pcm.byteswap()
    samples = None
    chunks = req.get("chunks") or [[0, len(pcm)]]
    if req.get("denoise"):
        try:
            samples, rate, chunks = denoise(sherpa_onnx, req, [x / 32768.0 for x in pcm], rate,
                                            chunks)
        except MemoryError:
            return {"ok": False, "stage": "load", "error": "it ran out of its memory limit while "
                                                            "loading the noise filter"}
        except Exception as exc:  # noqa: BLE001 - a filter that does not run is the answer
            return {"ok": False, "stage": "load",
                    "error": f"the noise filter did not run: {type(exc).__name__}: "
                             f"{str(exc)[:300]}"}
    texts, language = [], ""
    started = time.monotonic()
    for start, end in chunks:
        stream = rec.create_stream()
        stream.accept_waveform(rate, samples[int(start):int(end)] if samples is not None
                               else [x / 32768.0 for x in pcm[int(start):int(end)]])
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
