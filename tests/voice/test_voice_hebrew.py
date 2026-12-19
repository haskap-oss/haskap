# tests/voice/test_voice_hebrew.py
# Purpose: Checks Hebrew on calls (harness.voice.hebrew, kokoro-hebrew-nc read from renikud's
#   G2P, whose training data's terms allow non-commercial use only): the pin, that nothing is
#   fetched or offered before the person says their use is non-commercial, the record of that
#   word (asked again when the statement changes, removed with Turn off), the install into a
#   folder of its own with renikud's code unpacked from its wheel, the routes Settings uses, the
#   call's hint, how a Hebrew sentence's numbers are said, and the speech driver saying a Hebrew
#   sentence with the Hebrew voice (or leaving it out without it).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here downloads or loads the model: the fetch, the G2P and the model are stood in for.

from __future__ import annotations

import importlib.util
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from harness.voice import hebrew, speakable, speech

ROOT = Path(__file__).resolve().parents[2]
VOICE = ROOT / "harness" / "voice"


# The pin: kokoro-hebrew-nc's model, voices and vocabulary, renikud's model and its code's wheel,
# each by size and sha256; one voice (Shaul); not part of the speech folder's digest.
def test_the_pin_and_the_speech_digest():
    decl = speech.declared()
    p = hebrew.pin(decl)
    assert p and "non-commercial" in p["licence"]
    assert p["files"]["model"]["url"].startswith("https://huggingface.co/thewh1teagle/")
    assert p["files"]["g2p_code"]["url"].endswith("renikud_onnx-0.1.1-py3-none-any.whl")
    assert all(len(f["sha256"]) == 64 and f["size"] > 0 for f in p["files"].values())
    he = [v for v in speech.voices(decl, usable=False) if v.engine == "hebrew"]
    assert [(v.id, v.lang) for v in he] == [("shaul", "he")] and p["languages"] == ["he"]
    without = {k: v for k, v in decl.items() if k != "hebrew"}
    assert speech.digest(decl) == speech.digest(without)


def _wheel() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("renikud_onnx/__init__.py", "class G2P: pass\n")
        z.writestr("renikud_onnx-0.1.1.dist-info/METADATA", "Name: renikud-onnx\n")
    return buf.getvalue()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(hebrew, "record_path", lambda: tmp_path / "state" / "hebrew.json")
    p = json.loads(json.dumps(hebrew.pin()))
    monkeypatch.setattr(hebrew, "pin", lambda decl=None: p)
    fetched = []

    def fetch(url, dest, size, sha256, progress=None):
        fetched.append(url)
        data = _wheel() if url == p["files"]["g2p_code"]["url"] else b"model bytes"
        dest.write_bytes(data)
        if progress:
            progress(len(data))
    monkeypatch.setattr("harness.voice.install.fetch", fetch)
    hebrew._INSTALL.clear()
    yield p, fetched
    hebrew._INSTALL.clear()


# Nothing is offered or fetched before the person's word; it is only for the statement shown (its
# sha256), kept private with who and when; a changed statement is asked again.
def test_the_word_comes_before_anything_is_fetched(world, monkeypatch):
    _p, fetched = world
    st = hebrew.state()
    assert st["state"] == "ask" and st["statement"] == hebrew.STATEMENT and hebrew.find() is None
    assert not [v for v in speech.voices() if v.engine == "hebrew"]
    with pytest.raises(hebrew.NotAccepted):
        hebrew.install()
    with pytest.raises(hebrew.NotAccepted):
        hebrew.accept("0" * 64)
    assert fetched == []
    doc = hebrew.accept(hebrew.statement_sha256(), who="sam")
    assert doc["accepted_by"] == "sam" and doc["statement"] == hebrew.STATEMENT
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert hebrew.record_path().stat().st_mode & 0o777 == 0o600
    assert hebrew.state()["state"] == "not_installed"
    monkeypatch.setattr(hebrew, "STATEMENT", hebrew.STATEMENT + " Changed.")
    assert hebrew.state()["state"] == "changed" and not hebrew.accepted()


# Once agreed, every pinned file is kept in a folder of its own, renikud's code unpacked from its
# wheel (the wheel itself not kept), made ready only after the check; the voice is offered then;
# Turn off removes it all.
def test_the_install_and_turn_off(world, monkeypatch):
    p, _fetched = world
    hebrew.accept(hebrew.statement_sha256())
    rt = type("Rt", (), {"engine": Path("/nowhere"), "versions": {}})()
    monkeypatch.setattr("harness.voice.runtime.find", lambda: rt)
    monkeypatch.setattr(speech, "find", lambda: object())
    checked = []
    monkeypatch.setattr(hebrew, "check", lambda r, s, inst: checked.append(inst) or 2.0)
    assert "installed at" in hebrew.install()
    home = hebrew.home_dir(p)
    from harness.runtime import toolchains
    from harness.voice import runtime

    assert sorted(x.name for x in home.iterdir()) == sorted(
        [*(p["files"][k]["to"] for k in hebrew.PARTS), hebrew.CODE, runtime.INFO,
         toolchains.MARKER])
    assert (home / hebrew.CODE / "renikud_onnx" / "__init__.py").is_file() and checked
    assert not (home / hebrew.CODE / "renikud_onnx-0.1.1.dist-info").exists()
    assert hebrew.find() is not None and hebrew.state()["state"] == "ready"
    assert [v.id for v in speech.voices() if v.engine == "hebrew"] == ["shaul"]
    hebrew.turn_off()
    assert not home.exists() and hebrew.record() is None
    assert hebrew.state()["state"] == "ask" and hebrew.find() is None


# Settings' routes: Confirm (recorded, then downloading in the background), a wrong sha256
# refused, Turn off; the voices' state carries the Hebrew voice's; a Hebrew call's hint.
def test_the_routes_settings_uses_and_the_calls_hint(world, monkeypatch):
    from harness.voice import call_route

    started = []
    monkeypatch.setattr(hebrew, "start_install", lambda: started.append(1) or {"state": "installing"})

    def post(body):
        raw = json.dumps(body).encode()
        return call_route.post("/api/voice/voices", len(raw), io.BytesIO(raw))

    assert call_route.hebrew_state()["state"] == "ask"
    assert "non-commercial" in call_route.voices_hint("he")
    st, body = post({"op": "hebrew_accept", "sha256": "0" * 64})
    assert st == 409 and body["error"] and not started
    st, body = post({"op": "hebrew_accept", "sha256": hebrew.statement_sha256()})
    assert st == 202 and started and hebrew.accepted()
    st, body = post({"op": "hebrew_off"})
    assert st == 200 and body["hebrew"]["state"] == "ask" and not hebrew.accepted()


# A Hebrew sentence is "he", its numbers Hebrew words first (the G2P leaves digits out), a file
# named in Hebrew; without the Hebrew voice it keeps its language (no other voice says it).
def test_how_hebrew_sentences_are_said():
    assert speakable.language_of("ההרצה הסתיימה.", "") == "he"
    got = speakable.prepare_in("המחיר 25 דולר בשעה 14:30. ראו את `main.py`.", None, "he")
    assert got == [("המחיר 25 דולר בשעה 14:30.",
                    "המחיר עשרים וחמש דולר בשעה ארבע עשרה ושלושים דקות.", "he"),
                   ("ראו את main.py.", "ראו את קובץ.", "he")]
    assert speakable.hebrew_words(125) == "מאה עשרים וחמש"
    assert speakable.hebrew_words(3_000) == "שלושת אלפים" and speakable.hebrew_words(12) == "שתים עשרה"
    assert speakable.hebrew_words(1_234) == "אלף מאתיים שלושים וארבע"
    assert speakable.hebrew_numbers("₪40 ו-3.5%") == "ארבעים שקלים ו-שלוש נקודה חמש אחוז"


def _driver():
    spec = importlib.util.spec_from_file_location("haskap_speech_driver", VOICE / "speech_driver.py")
    drv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drv)
    return drv


# The driver says a Hebrew sentence with the Hebrew voice (its G2P's phonemes, each the model's
# vocabulary's, with the voice's style for that length), at 24 kHz; an English one as before;
# without the Hebrew voice a Hebrew sentence is left out.
# (numpy is the speech engine's, as the driver's own Hebrew code uses it: skipped where Haskap's
# own environment has none.)
def test_the_driver_says_hebrew_with_its_voice(monkeypatch):
    np = pytest.importorskip("numpy")

    drv = _driver()
    out, kokoro, ran = [], [], []

    class Audio:
        samples, sample_rate = (0.0, 0.5), 24000

    class Tts:
        def generate(self, text, g):
            kokoro.append(text)
            return Audio()

    class G2P:
        def phonemize(self, text):
            return "ʃalˈom!"

    class Session:
        def run(self, _outs, feed):
            ran.append({k: np.asarray(v).tolist() for k, v in feed.items() if k != "style"})
            return [np.zeros(4800, dtype=np.float32)]

    cls = next(c for c in vars(drv).values() if isinstance(c, type) and hasattr(c, "_say_hebrew"))
    sp = cls.__new__(cls)
    sp.sherpa = type("Sherpa", (), {"GenerationConfig": lambda self=None: type("G", (), {})()})
    sp.tts, sp.known, sp.by_lang, sp.espeak = Tts(), set(), {}, {}
    sp.phonemes, sp.japanese, sp.cutlet = None, [], None
    sp.st_cfg, sp.st = None, None
    vocab = {"ʃ": 1, "a": 2, "l": 3, "ˈ": 4, "o": 5, "m": 6}
    sp.he_cfg = {"model": "m"}
    sp.he = (G2P(), Session(), np.zeros((512, 1, 256), dtype=np.float32), vocab)
    monkeypatch.setattr(drv, "_answer", out.append)
    sp.say({"id": "a", "text": "שלום לכולם. The build took 12 minutes.", "sid": 3, "lang": "he"},
           set())
    audio = [o for o in out if o["op"] == "audio"]
    assert [(o["lang"], o["rate"]) for o in audio] == [("he", 24000), ("en", 24000)]
    assert ran == [{"input_ids": [[0, 1, 2, 3, 4, 5, 6, 0]], "speed": [1.0]}]
    assert kokoro and "t-w-e-l-v-e" in kokoro[0]  # (no lexicon here: spelt out)
    out.clear()
    sp.he, sp.he_cfg = None, None
    sp.say({"id": "b", "text": "שלום לכולם.", "sid": 3, "lang": "he"}, set())
    assert [o["op"] for o in out] == ["said"]
