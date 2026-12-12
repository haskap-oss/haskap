# harness/voice/smart_turn_driver.py
# Purpose: The confined Smart Turn worker of a voice call: loads the Pipecat Smart Turn v3 ONNX model once and, for each trailing clip of what the person said, answers how likely the turn is complete (a semantic end-of-turn score), for as long as the call lasts.
# Used by: harness.voice.worker (copied with melspec.py into the worker's scratch folder as
#   haskap_smart_turn_driver.py and run as [python, -I, -S, -B, haskap_smart_turn_driver.py]
#   through harness.runtime.confine: Landlock, seccomp with no network), for harness.voice.speech
#   .SmartTurn.
#
# It imports nothing of Haskap's: the standard library, melspec (beside it, the pure-numpy
# log-mel frontend) and numpy and onnxruntime from the voice engine folder named in its first
# request (the same folder sherpa-onnx is installed in; onnxruntime and numpy are pinned in
# config/voice/requirements.txt). sherpa-onnx 2.0.3 exposes no generic InferenceSession, so Smart
# Turn runs on onnxruntime directly. It talks in lines: each request one JSON line on stdin, each
# answer one line on stdout, MARK followed by JSON. The first request is {"op": "load", "engine",
# "smart_turn": {"model", "threads"}, "limits": [cpu s, memory MB, file MB]}; it lowers its own
# limits, loads the model and answers {"op": "loaded"} (or {"op": "failed", "error"}, then exits).
# Then:
#   {"op": "turn", "id", "pcm": base64 16-bit mono at 16 kHz} -> {"op": "turn", "id", "prob":
#       float in 0..1 that the turn is COMPLETE}
#   {"op": "quit"} or the end of stdin ends it.
# No network (seccomp, harness.runtime.confine) and it writes only its scratch folder; ONNX
# Runtime's thread pools, CPU probing and allocation were proven to run inside the jail.

from __future__ import annotations

import array
import base64
import json
import os
import sys

MARK = "HASKAP_SMART_TURN "


# Lowers this process's limits (CPU seconds, memory MB, largest file MB; no core files). Threads
# stay allowed: ONNX Runtime runs on a few.
def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 3600, 2048, 16
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


def _answer(obj: dict) -> None:
    sys.stdout.write(MARK + json.dumps(obj) + "\n")
    sys.stdout.flush()


class Turn:
    def __init__(self, cfg: dict):
        import melspec
        import numpy as np
        import onnxruntime as ort

        self.np = np
        self.melspec = melspec
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, min(8, int(cfg.get("threads") or 4)))
        so.inter_op_num_threads = 1
        # No network provider: CPU only (the int8 build is a CPU model).
        self.session = ort.InferenceSession(str(cfg["model"]), sess_options=so,
                                            providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name

    # Returns: P(turn complete) for a base64 16-bit mono clip at 16 kHz.
    def prob(self, pcm_b64: str) -> float:
        pcm = array.array("h")
        pcm.frombytes(base64.b64decode(pcm_b64))
        if sys.byteorder != "little":
            pcm.byteswap()
        wav = self.np.frombuffer(pcm.tobytes(), dtype="<i2").astype(self.np.float32) / 32768.0
        feat = self.melspec.features(wav)
        out = self.session.run(None, {self.input: feat})
        return float(self.np.asarray(out[0]).reshape(-1)[0])


def main() -> int:
    # Beside this script (-I leaves its folder off the path), for melspec.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    first = sys.stdin.readline()
    try:
        req = json.loads(first)
    except ValueError:
        _answer({"op": "failed", "error": "the first request was not JSON"})
        return 1
    _limit(req.get("limits"))
    try:
        sys.path.append(str(req["engine"]))
        turn = Turn(req["smart_turn"])
    except MemoryError:
        _answer({"op": "failed", "error": "it ran out of its memory limit while loading"})
        return 1
    except Exception as exc:  # noqa: BLE001 - a model that does not load is the answer
        _answer({"op": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return 1
    _answer({"op": "loaded"})
    for line in sys.stdin:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        op = r.get("op")
        if op == "quit":
            return 0
        if op != "turn":
            _answer({"op": "error", "id": r.get("id"), "error": f"no {op!r} here"})
            continue
        try:
            _answer({"op": "turn", "id": r.get("id"), "prob": turn.prob(str(r.get("pcm") or ""))})
        except MemoryError:
            _answer({"op": "error", "id": r.get("id"), "error": "it ran out of its memory limit"})
        except Exception as exc:  # noqa: BLE001 - every failure is an answer line
            _answer({"op": "error", "id": r.get("id"),
                     "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
