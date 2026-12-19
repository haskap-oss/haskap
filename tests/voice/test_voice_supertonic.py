# tests/voice/test_voice_supertonic.py
# Purpose: Checks German and Korean on calls (harness.voice.supertonic, Supertone's Supertonic 3 under the OpenRAIL-M licence): the pin, that nothing is fetched or offered before the person accepts the pinned terms, the record of the yes (asked again when the terms change, removed with Turn off), the install into a folder of its own, the routes Settings uses, which sentences are German or Korean and how a German one's numbers are said, and the speech driver saying them with Supertonic (or as before without it).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here downloads or loads the model: the fetch and the engine are stood in for.

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import queue
import tarfile
from pathlib import Path

import pytest

from harness.voice import speakable, speech, supertonic

ROOT = Path(__file__).resolve().parents[2]
VOICE = ROOT / "harness" / "voice"
TERMS = b"BigScience Open RAIL-M License\n... Attachment A ...\n"


# The pin: the archive sherpa-onnx publishes (by GitHub's sha256), the terms at the model's
# Hugging Face revision, two voices for each of German and Korean, and it is not part of the
# speech folder's digest (adding it installs nothing again).
def test_the_pin_and_the_speech_digest():
    decl = speech.declared()
    p = supertonic.pin(decl)
    assert p and p["licence"] == "OpenRAIL-M"
    assert p["archive"]["url"].startswith("https://github.com/k2-fsa/sherpa-onnx/releases/")
    assert "/resolve/" in p["terms"]["url"] and len(p["terms"]["sha256"]) == 64
    assert set(supertonic.PARTS) <= set(p["files"])
    st = [v for v in speech.voices(decl, usable=False) if v.engine == "supertonic"]
    assert sorted({v.lang for v in st}) == ["ar", "de", "id", "ko"] == sorted(p["languages"])
    assert all(0 <= v.speaker <= 9 for v in st)
    assert {v.id for v in st}.isdisjoint(v.id for v in speech.voices(decl, usable=False)
                                         if v.engine == "kokoro")
    without = {k: v for k, v in decl.items() if k != "supertonic"}
    assert speech.digest(decl) == speech.digest(without)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(supertonic, "record_path", lambda: tmp_path / "state" / "supertonic.json")
    p = json.loads(json.dumps(supertonic.pin()))
    p["terms"].update(size=len(TERMS), sha256=hashlib.sha256(TERMS).hexdigest())
    monkeypatch.setattr(supertonic, "pin", lambda decl=None: p)
    fetched = []

    def fetch(url, dest, size, sha256, progress=None):
        fetched.append(url)
        data = TERMS if url == p["terms"]["url"] else _archive(p)
        dest.write_bytes(data)
        if progress:
            progress(len(data))

    monkeypatch.setattr("harness.voice.install.fetch", fetch)
    supertonic._INSTALL.clear()
    yield p, fetched
    supertonic._INSTALL.clear()


def _archive(p: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        for name in [*p["files"].values(), "README.md"]:
            data = name.encode()
            info = tarfile.TarInfo(p["strip"] + name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# Nothing is offered or fetched before the yes; the yes is only for the text shown (its sha256),
# kept private with who and when; terms that change are asked about again; Turn off removes the
# yes and the download.
def test_the_terms_are_accepted_before_anything_is_fetched(world, tmp_path):
    p, fetched = world
    assert supertonic.state()["state"] == "ask" and supertonic.find() is None
    assert not [v for v in speech.voices() if v.engine == "supertonic"]
    with pytest.raises(supertonic.NotAccepted):
        supertonic.install()
    assert fetched == []
    assert supertonic.terms_text() == TERMS.decode() and fetched == [p["terms"]["url"]]
    with pytest.raises(supertonic.NotAccepted):
        supertonic.accept("0" * 64)
    doc = supertonic.accept(p["terms"]["sha256"], who="sam")
    assert doc["sha256"] == p["terms"]["sha256"] and doc["accepted_by"] == "sam"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert supertonic.record_path().stat().st_mode & 0o777 == 0o600
    st = supertonic.state()
    assert st["state"] == "not_installed" and st["accepted_by"] == "sam"
    p["terms"]["sha256"] = "1" * 64
    assert supertonic.state()["state"] == "changed" and not supertonic.accepted()


# Once accepted, the archive's pinned files and the terms are kept in a folder of its own, made
# ready only after the check; its voices are offered then; Turn off removes it all.
def test_the_install_and_turn_off(world, monkeypatch):
    p, _fetched = world
    supertonic.accept(p["terms"]["sha256"])
    rt = type("Rt", (), {"engine": Path("/nowhere"), "versions": {}})()
    monkeypatch.setattr("harness.voice.runtime.find", lambda: rt)
    monkeypatch.setattr(speech, "find", lambda: object())
    checked = []
    monkeypatch.setattr(supertonic, "check", lambda r, s, inst: checked.append(inst) or 2.5)
    assert "installed at" in supertonic.install()
    home = supertonic.home_dir(p)
    from harness.runtime import toolchains
    from harness.voice import runtime

    assert sorted(x.name for x in home.iterdir()) == sorted(
        [*p["files"].values(), supertonic.TERMS, runtime.INFO, toolchains.MARKER])
    assert not (home / "README.md").exists() and checked
    assert (home / supertonic.TERMS).read_bytes() == TERMS
    assert supertonic.find() is not None and supertonic.state()["state"] == "ready"
    assert [v.id for v in speech.voices() if v.engine == "supertonic"] == \
        ["greta", "jonas", "soyeon", "minjun", "layla", "karim", "sari", "budi"]
    supertonic.turn_off()
    assert not home.exists() and supertonic.record() is None
    assert supertonic.state()["state"] == "ask" and supertonic.find() is None


# Settings' routes: the terms' text with its sha256, Accept (recorded, then downloading in the
# background), a wrong sha256 refused, and Turn off.
def test_the_routes_settings_uses(world, monkeypatch):
    from harness.voice import call_route

    p, _fetched = world
    started = []
    monkeypatch.setattr(supertonic, "start_install",
                        lambda: started.append(1) or {"state": "installing"})

    def post(body):
        raw = json.dumps(body).encode()
        return call_route.post("/api/voice/voices", len(raw), io.BytesIO(raw))

    assert call_route.supertonic_state()["state"] == "ask"
    st, body = post({"op": "supertonic_terms"})
    assert st == 200 and body["text"] == TERMS.decode() and body["sha256"] == p["terms"]["sha256"]
    st, body = post({"op": "supertonic_accept", "sha256": "0" * 64})
    assert st == 409 and body["error"] and not started
    st, body = post({"op": "supertonic_accept", "sha256": p["terms"]["sha256"]})
    assert st == 202 and started and supertonic.accepted()
    st, body = post({"op": "supertonic_off"})
    assert st == 200 and body["supertonic"]["state"] == "ask" and not supertonic.accepted()


@pytest.mark.parametrize("text,hint,want", [
    ("Die Tests sind ohne Fehler durchgelaufen.", "de", "de"),
    ("Die Tests sind ohne Fehler durchgelaufen.", "", "en"),
    ("The tests passed and the build is green.", "de", "en"),
    ("빌드는 12분 걸렸습니다.", "", "ko"),
    ("빌드는 12분 걸렸습니다.", "de", "ko"),
    ("استغرق البناء 12 دقيقة.", "", "ar"),
    ("استغرق البناء 12 دقيقة.", "de", "ar"),
    ("בנייה הסתיימה.", "", "he"),
    ("Proses ini sudah berhasil dijalankan.", "id", "id"),
    ("Proses ini sudah berhasil dijalankan.", "", "en"),
    ("The tests passed and the build is green.", "id", "en"),
])
def test_which_sentences_are_german_or_korean(text, hint, want):
    assert speakable.language_of(text, hint) == want


# A German sentence's numbers are German words (Supertonic says digits unreliably in German); a
# date's ordinal does not end the sentence; Korean keeps its digits (Supertonic reads them with
# their counters); without Supertonic a German sentence is said as English is.
def test_how_german_and_korean_sentences_are_said():
    got = speakable.prepare_in("Am 5. Mai um 14:30 Uhr kostet es 25 €. Das ist der 3. Versuch "
                               "seit 1999, mit 97,5% und Version 2.0.3.", None, "de")
    assert got == [
        ("Am 5. Mai um 14:30 Uhr kostet es 25 €.",
         "Am fünften Mai um vierzehn Uhr dreißig kostet es fünfundzwanzig Euro.", "de"),
        ("Das ist der 3. Versuch seit 1999, mit 97,5% und Version 2.0.3.",
         ("Das ist der dritte Versuch seit neunzehnhundertneunundneunzig, mit siebenundneunzig "
          "Komma fünf Prozent und Version zwei Punkt null Punkt drei."), "de")]
    assert speakable.german_words(1_234) == "eintausend zweihundertvierunddreißig"
    assert speakable.german_words(2_000_021) == "zwei Millionen einundzwanzig"
    assert speakable.german_numbers("1 Datei und 1 Fehler") == "eine Datei und ein Fehler"
    assert speakable.prepare_in("빌드는 12분 걸렸습니다. `main.py`를 보세요.", None, "ko") == [
        ("빌드는 12분 걸렸습니다. main.py를 보세요.", "빌드는 12분 걸렸습니다. 파일를 보세요.", "ko")]
    plain = speakable.prepare_in("Es sind 12 Tests.", None, "de", without=["de", "ko"])
    assert plain == [("Es sind 12 Tests.", "Es sind twelve Tests.", "en")]


def _driver():
    spec = importlib.util.spec_from_file_location("haskap_speech_driver", VOICE / "speech_driver.py")
    drv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drv)
    return drv


# The driver says a German or Korean sentence with Supertonic in its language (the first voice of
# that language, whichever voice the member has), a Supertonic voice's English with its own
# speaker, and everything else with Kokoro; without Supertonic, German is said as English is.
def test_the_driver_says_german_and_korean_with_supertonic(monkeypatch):
    drv = _driver()
    out, kokoro, st = [], [], []

    class Audio:
        def __init__(self, rate):
            self.samples, self.sample_rate = (0.0, 0.5), rate

    class Kokoro:
        def generate(self, text, g):
            kokoro.append((text, g.sid))
            return Audio(24000)

    class Supertonic:
        def generate(self, text, g):
            st.append((text, g.sid, g.extra["lang"]))
            return Audio(44100)

    class G:
        def __init__(self):
            self.tokens, self.extra, self.sid, self.speed = [], {}, 0, 1.0

    sp = drv.Speaker.__new__(drv.Speaker)
    sp.sherpa = type("S", (), {"GenerationConfig": G})
    sp.tts, sp.known, sp.by_lang, sp.espeak = Kokoro(), None, {"zh": 47}, {}
    sp.phonemes, sp.japanese, sp.cutlet = queue.Queue(), [], None
    sp.st_cfg = {"by_lang": {"de": 2, "ko": 1}, "langs": ["de", "ko"]}
    sp.st = Supertonic()
    monkeypatch.setattr(drv, "_answer", out.append)
    sp.say({"id": "a", "text": "Die Tests sind am 5. Mai durchgelaufen. The build took 12 "
            "minutes. 빌드는 12분 걸렸습니다.", "sid": 3, "lang": "de"}, set())
    assert st == [("Die Tests sind am fünften Mai durchgelaufen.", 2, "de"),
                  ("빌드는 12분 걸렸습니다.", 1, "ko")]
    assert kokoro == [("The build took twelve minutes.", 3)]
    assert [(a["lang"], a["rate"]) for a in out if a["op"] == "audio"] == \
        [("de", 44100), ("en", 24000), ("ko", 44100)]

    # A member whose voice is Supertonic's (Jonas, speaker 8): its English with its own speaker.
    st.clear()
    kokoro.clear()
    sp.say({"id": "b", "text": "Die Tests sind durchgelaufen. The tests passed.", "sid": 8,
            "engine": "supertonic", "voice_lang": "de", "lang": "de"}, set())
    assert st == [("Die Tests sind durchgelaufen.", 8, "de"), ("The tests passed.", 8, "en")]
    assert kokoro == []

    # Without Supertonic: German as English is (its numbers English words), Kokoro's voice.
    st.clear()
    sp.st_cfg, sp.st = None, None
    sp.say({"id": "c", "text": "Es sind 12 Tests.", "sid": 3, "lang": "de"}, set())
    assert st == [] and kokoro == [("Es sind twelve Tests.", 3)]


# The speaker gives the driver Supertonic's files, the first voice of each of its languages and
# more memory, and the files are readable in its confinement; without Supertonic, none of it.
def test_the_speaker_passes_supertonic(monkeypatch, tmp_path):
    seen = {}

    class FakeWorker:
        def __init__(self, name, **kw):
            seen.clear()
            seen.update(kw)

        def start(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr("harness.voice.worker.Worker", FakeWorker)
    inst = speech._installed_at(tmp_path, speech.declared())
    st = supertonic._installed_at(tmp_path / "st", supertonic.pin())
    rt = type("Rt", (), {"engine": tmp_path})()
    base = int(speech.declared().get("memory_mb") or 3072)
    speech.Speaker(rt, inst, supertonic=st)
    cfg = seen["tts"]["supertonic"]
    assert cfg["by_lang"] == {"de": 2, "ko": 1, "ar": 2, "id": 0}
    assert cfg["langs"] == ["de", "ko", "ar", "id"]
    assert cfg["voice_style"] == str(st.files["voice_style"])
    assert seen["memory_mb"] == base + int(supertonic.pin()["memory_mb"])
    assert st.home in seen["shown"] and st.files["vocoder"] in seen["shown"]
    speech.Speaker(rt, inst, supertonic=False)
    assert seen["tts"]["supertonic"] is None and seen["memory_mb"] == base


# A call in German or Korean with no voices of its language here says where to get them (Settings,
# Voice & look); in another language, or once they are installed, it says nothing.
def test_a_call_in_german_or_korean_says_where_its_voices_are(world, monkeypatch):
    from harness.voice import call_route

    assert "German replies are said with the English voices" in call_route.voices_hint("de")
    assert "Korean replies are not said aloud yet" in call_route.voices_hint("ko")
    assert call_route.voices_hint("en") == "" == call_route.voices_hint("")
    monkeypatch.setattr(supertonic, "find", lambda: object())
    assert call_route.voices_hint("de") == ""


# A call started before German and Korean were installed speaks with them from the next reply
# once they are (the person accepted their licence on the call): its speaker starts again.
def test_a_call_takes_the_voices_once_they_are_installed(monkeypatch):
    made = []

    class FakeSpeaker:
        def __init__(self, rt, inst):
            made.append(self)
            self.closed = False

        def say(self, text, v, cancel):
            return iter([("x", 24000, b"")])

        def close(self):
            self.closed = True

    ready = {"on": False}
    monkeypatch.setattr(speech, "Speaker", FakeSpeaker)
    monkeypatch.setattr(supertonic, "find", lambda: object() if ready["on"] else None)
    eng = speech.LocalEngine.__new__(speech.LocalEngine)
    eng.rt, eng.inst = object(), object()
    eng.speaker = FakeSpeaker(None, None)
    eng.with_extra = eng._extra_ready()
    list(eng.say("Hallo.", None, None))
    assert len(made) == 1
    ready["on"] = True
    list(eng.say("Hallo.", None, None))
    assert len(made) == 2 and made[0].closed and eng.speaker is made[1]
    list(eng.say("Hallo.", None, None))
    assert len(made) == 2


# An Arabic or Indonesian sentence's numbers are words of its language first (Supertonic misreads
# Arabic digits, and Indonesian times and decimals), Arabic-Indic digits too; a file is named in
# the language; without Supertonic, Indonesian is said as English is and Arabic keeps its
# language (no voice says it then).
def test_how_arabic_and_indonesian_sentences_are_said():
    got = speakable.prepare_in("السعر 25 دولارا في الساعة 14:30 يوم ٥ مايو. راجع `main.py`؟",
                               None, "ar")
    assert got == [("السعر 25 دولارا في الساعة 14:30 يوم ٥ مايو.",
                     "السعر خمسة وعشرون دولارا في الساعة أربعة عشر وثلاثون دقيقة يوم خمسة مايو.",
                     "ar"),
                   ("راجع main.py؟", "راجع ملف؟", "ar")]
    assert speakable.arabic_words(1_234) == "ألف ومائتان وأربعة وثلاثون"
    assert speakable.arabic_words(3_000) == "ثلاثة آلاف" and speakable.arabic_words(2_000) == "ألفان"
    assert speakable.arabic_numbers("3.5% و 1,200") == "ثلاثة فاصلة خمسة بالمئة و ألف ومائتان"
    got = speakable.prepare_in("Harganya Rp 25.000 pada pukul 14.30, sudah 3,5% dari 12 langkah.",
                               None, "id")
    assert got == [("Harganya Rp 25.000 pada pukul 14.30, sudah 3,5% dari 12 langkah.",
                    ("Harganya dua puluh lima ribu rupiah pada pukul empat belas tiga puluh, sudah "
                     "tiga koma lima persen dari dua belas langkah."), "id")]
    assert speakable.indonesian_words(1_234) == "seribu dua ratus tiga puluh empat"
    assert speakable.indonesian_words(2_500_000) == "dua juta lima ratus ribu"
    plain = speakable.prepare_in("Proses ini sudah 12 langkah.", None, "id", without=["id"])
    assert plain[0][2] == "en"
    kept = speakable.prepare_in("استغرق البناء 12 دقيقة.", None, "ar", without=["ar"])
    assert kept[0][2] == "ar"

