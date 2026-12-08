# tests/voice/test_voice_smart_turn.py
# Purpose: Checks Smart Turn (semantic end-of-turn) for the voice call: the pure-numpy log-mel frontend (shape and values, and the silence -> high / trailing-tone -> low sanity against the real model), the confined inference path (ONNX Runtime runs under the Landlock/seccomp jail), and the call's gating (a high score commits the turn, a low one keeps listening and joins what comes next, a timeout commits the held turn, and a missing or failing model falls back to pure-VAD end-of-turn, with barge-in unchanged).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The frontend, model-sanity and confined-jail tests need numpy and ONNX Runtime (pinned in
# config/voice/requirements.txt, installed into the voice engine folder) and the Smart Turn model
# (installed with the call's speech). Where they are not installed they skip, as the other voice
# integration tests do; set HASKAP_SMART_TURN_ENGINE (a folder holding numpy/ and onnxruntime/)
# and HASKAP_SMART_TURN_MODEL (the .onnx file) to point them at a prepared copy. The gating tests
# are pure Python and always run.

from __future__ import annotations

import math
import os
import struct
import sys
import threading
from pathlib import Path

import pytest

from harness.voice import call, speech
from harness.voice import runtime as voice_runtime

SR = 16000


# ---------------------------------------------------------------- locating the pieces

def _engine_dir() -> Path | None:
    env = os.environ.get("HASKAP_SMART_TURN_ENGINE")
    if env and (Path(env) / "numpy").is_dir():
        return Path(env)
    rt = voice_runtime.find()
    if rt is not None and (rt.engine / "numpy").is_dir():
        return rt.engine
    return None


def _model_path() -> Path | None:
    env = os.environ.get("HASKAP_SMART_TURN_MODEL")
    if env and Path(env).is_file():
        return Path(env)
    inst = speech.find()
    if inst is not None and inst.smart_turn is not None:
        return inst.smart_turn
    return None


def _numpy():
    try:
        import numpy
        return numpy
    except ImportError:
        pass
    engine = _engine_dir()
    if engine is not None:
        _use_engine(engine)
        try:
            import numpy
            return numpy
        except ImportError:
            return None
    return None


# Puts the voice engine's folder on the import path. It may be in the person's own Haskap data,
#   which a test never writes to, so Python writes no bytecode caches (__pycache__) from here on.
def _use_engine(engine: Path) -> None:
    sys.dont_write_bytecode = True
    if str(engine) not in sys.path:
        sys.path.insert(0, str(engine))


def _pcm(samples) -> bytes:
    return b"".join(struct.pack("<h", int(max(-1.0, min(1.0, x)) * 32767)) for x in samples)


def _silence_pcm() -> bytes:
    return b"\x00\x00" * (speech_samples())


def speech_samples() -> int:
    return 8 * SR


def _trailing_tone_pcm() -> bytes:
    tail = [0.3 * math.sin(2 * math.pi * 440 * i / SR) for i in range(2 * SR)]
    return b"\x00\x00" * (6 * SR) + _pcm(tail)


# ---------------------------------------------------------------- the numpy frontend

def test_frontend_shapes_and_values():
    np = _numpy()
    if np is None:
        pytest.skip("numpy is not available (Smart Turn runtime not installed)")
    from harness.voice import melspec

    feat = melspec.features(np.zeros(melspec.SAMPLES, np.float32))
    assert feat.shape == (1, melspec.N_MELS, melspec.FRAMES) == (1, 80, 800)
    assert feat.dtype == np.float32
    # Silence floors every bank to the same value, (log10(1e-10) + 4) / 4 = -1.5.
    assert abs(float(feat.max()) + 1.5) < 1e-3 and abs(float(feat.min()) + 1.5) < 1e-3
    # A short buffer is left-padded and a long one truncated: always 800 frames.
    assert melspec.features(np.zeros(1000, np.float32)).shape == (1, 80, 800)
    assert melspec.features(np.zeros(melspec.SAMPLES * 2, np.float32)).shape == (1, 80, 800)
    # A plain list is accepted too.
    assert melspec.features([0.0] * 4000).shape == (1, 80, 800)


def test_frontend_sanity_against_the_model():
    np = _numpy()
    engine, model = _engine_dir(), _model_path()
    if np is None or engine is None or model is None:
        pytest.skip("Smart Turn model/runtime not installed")
    _use_engine(engine)
    import onnxruntime as ort

    from harness.voice import melspec

    sess = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])

    def prob(wav) -> float:
        out = sess.run(None, {"input_features": melspec.features(wav)})
        return float(np.asarray(out[0]).reshape(-1)[0])

    # Silence is a complete turn; a tone still sounding at the end is not.
    silence = np.zeros(melspec.SAMPLES, np.float32)
    t = np.arange(2 * SR) / SR
    tone = np.concatenate([np.zeros(6 * SR, np.float32),
                           (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)])
    assert prob(silence) >= 0.8
    assert prob(tone) <= 0.2


# ---------------------------------------------------------------- the confined jail

def _confinable() -> str:
    from harness.runtime import confine, confine_check

    if confine.abi() < confine.MIN_ABI:
        return f"Landlock ABI {confine.abi()} below {confine.MIN_ABI}"
    try:
        confine_check.require_confined("check")
    except Exception as exc:  # noqa: BLE001
        return str(exc)
    return ""


def _installed_for_jail():
    engine, model = _engine_dir(), _model_path()
    if engine is None or model is None:
        return None
    home = model.parent
    dummy = home / "unused"
    rt = voice_runtime.Runtime(
        home=home, engine=engine, check=dummy,
        model=voice_runtime.Model(name="x", encoder=dummy, decoder=dummy, tokens=dummy))
    inst = speech.Installed(home=home, model=dummy, voices=dummy, tokens=dummy, lexicon=dummy,
                            vad=dummy, smart_turn=model)
    return rt, inst


def test_smart_turn_runs_under_the_confined_jail():
    pieces = _installed_for_jail()
    if pieces is None:
        pytest.skip("Smart Turn model/runtime not installed")
    why = _confinable()
    if why:
        pytest.skip(f"not confinable here: {why}")
    rt, inst = pieces
    st = speech.SmartTurn(rt, inst)      # starts the real confined onnxruntime worker
    try:
        # ONNX Runtime loaded and inferred inside the no-network Landlock/seccomp jail.
        assert st.turn(_silence_pcm()) >= 0.8
        assert st.turn(_trailing_tone_pcm()) <= 0.2
    finally:
        st.close()


# ---------------------------------------------------------------- the call gating

# A speech-engine stand-in for the gating logic: transcribe echoes the bytes; endofturn hands
# back the next scripted score (None when the script runs out: Smart Turn unavailable).
class GateEngine:
    def __init__(self, probs, *, threshold: float = 0.5):
        self.probs = list(probs)
        self.turn_threshold = threshold
        self.transcribed: list[bytes] = []
        self.resets = 0

    def transcribe(self, pcm: bytes) -> str:
        self.transcribed.append(pcm)
        return pcm.decode("utf-8", "replace")

    def endofturn(self, pcm: bytes):
        return self.probs.pop(0) if self.probs else None

    def reset(self) -> None:
        self.resets += 1


# A stand-in with no endofturn at all (a minimal install): the call must behave as before.
class PlainEngine:
    def __init__(self):
        self.transcribed: list[bytes] = []

    def transcribe(self, pcm: bytes) -> str:
        self.transcribed.append(pcm)
        return pcm.decode("utf-8", "replace")


def _gate_call(engine):
    c = call.Call("cid", engine=engine, agents=object())
    c.routed = []
    c.route = lambda text, spoken: c.routed.append((text, spoken))
    return c


def test_high_score_commits_the_turn():
    c = _gate_call(GateEngine([0.9]))
    c._heard(b"ship it")
    assert c.routed == [("ship it", True)]
    assert c._held is None and c._held_since == 0.0


def test_low_score_keeps_listening_and_joins_what_comes_next():
    c = _gate_call(GateEngine([0.1, 0.9]))
    c._heard(b"I think that ")
    assert c.routed == []                       # nothing committed: a mid-sentence pause
    assert c._held == b"I think that "
    c._heard(b"we ship it")                      # the next phrase joins, now complete
    assert c.routed == [("I think that we ship it", True)]
    assert c._held is None


def test_a_held_turn_is_committed_on_timeout():
    c = _gate_call(GateEngine([0.1]))
    c._heard(b"umm")
    assert c.routed == [] and c._held == b"umm"
    # Not overdue yet: no flush is queued.
    c._maybe_flush_held()
    assert not c._flush_pending and not c.jobs
    # Overdue: a flush is queued, and running it commits the held turn.
    c._held_since = c._held_since - call.SMART_TURN_MAX_WAIT - 1
    c._maybe_flush_held()
    assert c._flush_pending and list(c.jobs) == [("flush_turn",)]
    c._flush_held()
    assert c.routed == [("umm", True)] and c._held is None and not c._flush_pending


def test_unavailable_score_falls_back_to_vad():
    # endofturn returns None (Smart Turn not usable): commit at once, as pure VAD did.
    c = _gate_call(GateEngine([]))
    c._heard(b"hello there")
    assert c.routed == [("hello there", True)] and c._held is None


def test_no_endofturn_method_falls_back_to_vad():
    c = _gate_call(PlainEngine())
    c._heard(b"hello there")
    assert c.routed == [("hello there", True)] and c._held is None


def test_a_failing_score_falls_back_to_vad():
    class Boom(GateEngine):
        def endofturn(self, pcm):
            raise RuntimeError("worker died")

    c = _gate_call(Boom([]))
    c._heard(b"hello there")
    assert c.routed == [("hello there", True)] and c._held is None


def test_muting_drops_a_held_turn():
    c = _gate_call(GateEngine([0.1]))
    c.members = [call.Member("you", "You", "person")]
    c._heard(b"half a thought")
    assert c._held == b"half a thought"
    c.set_muted(True)
    assert c._held is None and c._held_since == 0.0 and c.engine.resets == 1


def test_barge_in_is_unchanged_with_gating():
    # A member is speaking; the person's voice still stops it (barge-in), gating or not.
    class BargeEngine(GateEngine):
        def hear(self, pcm):
            return {"speech": pcm.startswith(b"SPEECH"), "segments": []}

    c = _gate_call(BargeEngine([]))
    c.members = [call.Member("haskap", "Haskap", "haskap"),
                 call.Member("you", "You", "person")]
    c.talk = {"id": "u1", "member": "haskap", "cancel": threading.Event(), "clips": []}
    out = c.hear(b"SPEECH now")
    assert out["speech"] and out["barge"]
    assert c.talk["cancel"].is_set()
