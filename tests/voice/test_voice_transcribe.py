# tests/voice/test_voice_transcribe.py
# Purpose: Checks voice input's clip checks, silence handling, splitting for Whisper, the owner's own model and, where installed, real offline transcription.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The WAV checks, the splitting, silence and the owner's model need nothing installed. The tests
# marked `installed` run the real pinned engine, confined, on this computer, and are skipped
# where `./setup.sh install voice` has not run; nothing is downloaded and nothing leaves it.

from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path

import pytest

from harness.voice import runtime, transcribe
from tests.voice import clips

INSTALLED = runtime.find()
installed = pytest.mark.skipif(INSTALLED is None, reason="voice input is not installed here "
                                                         "(./setup.sh install voice)")


# Returns: A stand-in installation (no engine, no model) for the paths that never run it.
def _fake_rt(tmp_path: Path) -> runtime.Runtime:
    m = runtime.Model(name="stand-in", encoder=tmp_path / "e", decoder=tmp_path / "d",
                      tokens=tmp_path / "t")
    return runtime.Runtime(home=tmp_path, engine=tmp_path / "engine", model=m,
                           check=tmp_path / "c.wav")


# A 16 kHz mono clip is read as it is; a 48 kHz stereo one is mixed down to mono at 48 kHz.
def test_read_wav_takes_mono_and_mixes_stereo_down():
    clip = transcribe.read_wav(clips.wav(clips.tone(1.0)))
    assert (clip.rate, len(clip.samples)) == (16000, 16000)
    stereo = [v for pair in zip([1000] * 48000, [3000] * 48000) for v in pair]
    clip = transcribe.read_wav(clips.wav(stereo, rate=48000, channels=2))
    assert clip.rate == 48000 and len(clip.samples) == 48000 and set(clip.samples) == {2000}


# Anything but 16-bit PCM WAV, 1 or 2 channels, 8 to 48 kHz, 0.2 s to MAX_SECONDS, is refused
# in words, and nothing runs.
@pytest.mark.parametrize("data,kind", [
    (b"OggS" + b"\0" * 400, "refused"),
    (clips.wav([128] * 16000, width=1), "refused"),
    (clips.wav([0] * 3 * 16000, channels=3), "refused"),
    (clips.wav([0] * 96000, rate=96000), "refused"),
    (clips.wav([0] * 4000, rate=6000), "refused"),
    (clips.wav([0] * 800), "refused"),
    (clips.wav([0] * 8000 * (transcribe.MAX_SECONDS + 1), rate=8000), "too_large"),
    (b"RIFF" + b"\0" * (transcribe.MAX_WAV_BYTES + 1), "too_large"),
])
def test_read_wav_refuses_what_it_cannot_read(data, kind):
    with pytest.raises(transcribe.VoiceError) as got:
        transcribe.read_wav(data)
    assert got.value.kind == kind and str(got.value)


# Silence and quiet noise give no chunk (so Whisper never invents words for them); a short
# sound gives one chunk covering the clip.
def test_chunks_leave_out_silence():
    assert transcribe.chunks(transcribe.read_wav(clips.wav(clips.silence(3)))) == []
    assert transcribe.chunks(transcribe.read_wav(clips.wav(clips.noise(3)))) == []
    clip = transcribe.read_wav(clips.wav(clips.silence(1) + clips.tone(2) + clips.silence(1)))
    assert transcribe.chunks(clip) == [[0, len(clip.samples)]]


# A clip longer than Whisper's 30 seconds is cut into pieces of at most MAX_CHUNK seconds, at
# the quietest moment after MIN_CHUNK, covering it end to end.
def test_chunks_cut_a_long_clip_at_a_quiet_moment():
    one = clips.tone(21) + clips.silence(1)
    clip = transcribe.read_wav(clips.wav(one * 3))
    parts = transcribe.chunks(clip)
    assert parts[0][0] == 0 and parts[-1][1] == len(clip.samples)
    assert all(a[1] == b[0] for a, b in itertools.pairwise(parts))
    assert all(e - s <= transcribe.MAX_CHUNK * 16000 for s, e in parts)
    # The first cut is inside the first second of silence (21 s to 22 s).
    assert 21 * 16000 <= parts[0][1] <= 22 * 16000


# A silent clip gives empty text without running the engine at all.
def test_silence_gives_empty_text_without_the_engine(tmp_path):
    got = transcribe.transcribe(clips.wav(clips.silence(2)), rt=_fake_rt(tmp_path),
                                use_owner=False)
    assert got["text"] == "" and got["silent"] is True and got["audio_seconds"] == 2.0


# Without the engine installed, a clip is refused with the install command, not guessed at.
def test_not_installed_says_how_to_install(monkeypatch):
    monkeypatch.setattr(runtime, "find", lambda: None)
    with pytest.raises(transcribe.VoiceError) as got:
        transcribe.transcribe(clips.wav(clips.tone(1)))
    assert got.value.kind == "unavailable"


# A provider's transcription is honestly not built.
def test_provider_transcription_is_not_built():
    with pytest.raises(transcribe.VoiceError) as got:
        transcribe.transcribe(clips.wav(clips.tone(1)), source="provider")
    assert got.value.kind == "not_built" and "not built" in str(got.value)


# Returns: The owner's model file naming three small files with their digests (or wrong ones).
def _owner_spec(tmp_path: Path, *, wrong: str = "") -> Path:
    spec = {"name": "my fine-tune", "licence": "MIT"}
    for part in runtime.PARTS:
        f = tmp_path / f"{part}.bin"
        f.write_bytes(part.encode() * 100)
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        spec[part] = {"path": str(f), "sha256": "0" * 64 if part == wrong else digest}
    where = tmp_path / "voice-model.json"
    where.write_text(json.dumps(spec), encoding="utf-8")
    return where


# The owner's own model is used when every file has the digest they recorded; a changed file
# makes it refused in words, never silently replaced by the pinned model.
def test_the_owners_model_is_checked_by_its_digests(tmp_path, monkeypatch):
    where = _owner_spec(tmp_path)
    own = runtime.owner_model(where)
    assert own.owner and own.name == "my fine-tune" and own.encoder == tmp_path / "encoder.bin"
    monkeypatch.setattr(runtime, "owner_file", lambda: where)
    assert transcribe.choose_model(_fake_rt(tmp_path)) == own
    (tmp_path / "bad").mkdir()
    bad = _owner_spec(tmp_path / "bad", wrong="decoder")
    with pytest.raises(runtime.OwnerModelError, match="decoder"):
        runtime.owner_model(bad)
    monkeypatch.setattr(runtime, "owner_file", lambda: bad)
    with pytest.raises(transcribe.VoiceError) as got:
        transcribe.choose_model(_fake_rt(tmp_path))
    assert got.value.kind == "model"


# Without the owner's file, the pinned model is used; an incomplete file is refused.
def test_no_owner_model_means_the_pinned_one(tmp_path):
    assert runtime.owner_model(tmp_path / "none.json") is None
    (tmp_path / "half.json").write_text(json.dumps({"encoder": {"path": "/x", "sha256": "0"}}), encoding="utf-8")
    with pytest.raises(runtime.OwnerModelError):
        runtime.owner_model(tmp_path / "half.json")


# The pinned check clip (LibriSpeech speech) is heard, offline and confined, as its words.
@installed
def test_the_installed_engine_hears_the_check_clip():
    got = transcribe.transcribe(INSTALLED.check.read_bytes(), use_owner=False)
    heard = got["text"].lower()
    for word in ("nightfall", "yellow", "lamps", "squalid", "quarter"):
        assert word in heard, got
    assert got["language"] == "en" and not got["silent"] and not got["own_model"]


# A clip longer than 30 seconds is heard to its end (split, each part decoded).
@installed
def test_the_installed_engine_hears_a_long_clip_to_its_end():
    speech = clips.samples_of(INSTALLED.check.read_bytes())
    long = speech + clips.silence(9) + clips.tone(10, amp=0) + speech + clips.silence(1) + speech
    got = transcribe.transcribe(clips.wav(long), use_owner=False)
    assert got["audio_seconds"] > 30 and got["text"].lower().count("nightfall") == 3, got


# A sound that is not speech runs through the real engine and gives a string, whatever it is.
@installed
def test_the_installed_engine_takes_a_tone():
    got = transcribe.transcribe(clips.wav(clips.tone(1.5)), use_owner=False)
    assert isinstance(got["text"], str) and not got["silent"]


# The owner's model, here the installed files named with their digests, is used end to end.
@installed
def test_the_owners_model_is_used_end_to_end(tmp_path, monkeypatch):
    spec = {"name": "owner copy"}
    for part, f in zip(runtime.PARTS, INSTALLED.model.files()):
        spec[part] = {"path": str(f), "sha256": runtime.sha256_file(f)}
    (tmp_path / "voice-model.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(runtime, "owner_file", lambda: tmp_path / "voice-model.json")
    got = transcribe.transcribe(INSTALLED.check.read_bytes())
    assert got["own_model"] and got["model"] == "owner copy" and "nightfall" in got["text"].lower()


# The engine runs only through the confined runner: Haskap's interpreter isolated (-I -S -B),
# nothing writable but its own scratch, reading only the voice folder and the model's files,
# the clip on its stdin (never a file), within the voice limits; refused when confinement is
# unavailable here.
def test_the_engine_runs_confined(tmp_path, monkeypatch):
    from harness.runtime import confined_driver as confined

    seen = {}

    def fake_request(req, **kw):
        seen.update(req=req, **kw)
        return {"ok": True, "text": " heard ", "language": "en"}

    monkeypatch.setattr(confined, "request", fake_request)
    rt = _fake_rt(tmp_path)
    got = transcribe.transcribe(clips.wav(clips.tone(1)), rt=rt, use_owner=False)
    assert got["text"] == "heard" and got["language"] == "en"
    d = seen["driver"]
    assert d.flags == ("-I", "-S", "-B") and d.mark == transcribe.RESULT_MARK
    assert seen["writable"] == [] and seen["readable"] == [rt.home, *rt.model.files()]
    assert seen["limits"] == transcribe.limits() and seen["cwd"] == rt.home
    assert "pcm" in seen["req"] and seen["req"]["chunks"] == [[0, 16000]]

    def refused(req, **kw):
        raise confined.Unavailable("Landlock is not available")

    monkeypatch.setattr(confined, "request", refused)
    with pytest.raises(transcribe.VoiceError, match="cannot be confined") as err:
        transcribe.transcribe(clips.wav(clips.tone(1)), rt=rt, use_owner=False)
    assert err.value.kind == "failed"
