# tests/voice/test_voice_espeak.py
# Purpose: Checks speech in Spanish, French, Hindi, Italian and Brazilian Portuguese: which language a sentence is said in, eSpeak NG's phonemes in Kokoro's symbols, the pin and install of eSpeak NG (voice.speech.phonemizer), its separate GPL program, and the speaker asking that program for each such sentence's phonemes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here downloads or loads eSpeak NG: its program is checked with libespeak-ng stood in
# for, and the install with a wheel made here.

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

from harness.voice import speakable, speech

ROOT = Path(__file__).resolve().parents[2]
VOICE = ROOT / "harness" / "voice"


# A sentence in Latin letters is in the person's language unless its small words are more
# English; Devanagari is Hindi and Han Chinese whatever the setting; without a hint it is English.
@pytest.mark.parametrize("text,hint,want", [
    ("Hola, las pruebas terminaron sin errores.", "es", "es"),
    ("The tests passed, should I push?", "es", "en"),
    ("Bonjour, les tests sont terminés.", "fr", "fr"),
    ("Ciao, i test sono finiti.", "it", "it"),
    ("Olá, os testes terminaram.", "pt", "pt"),
    ("OK.", "pt", "pt"),
    ("Hola, las pruebas terminaron sin errores.", "", "en"),
    ("Hola, las pruebas terminaron sin errores.", "ru", "en"),
    ("नमस्ते, सभी परीक्षण पूरे हो गए।", "", "hi"),
    ("你好。", "es", "zh"),
])
def test_the_language_a_sentence_is_said_in(text, hint, want):
    assert speakable.language_of(text, hint) == want


# A Spanish reply keeps its numbers (eSpeak NG says them in Spanish), names its files, code and
# links in Spanish, leaves its words alone (not the English lexicon's pieces), and an English
# sentence inside it is still English.
def test_a_reply_in_spanish_is_kept_for_espeak_and_english_stays_english():
    known = {"the", "tests", "passed"}
    got = speakable.prepare_in("Hola. Revisé `main.py` y encontré 3 problemas.\n\n```\nx\n```\n"
                               "Mira https://example.com. The tests passed.", known, "es")
    assert got == [
        ("Hola. Revisé main.py y encontré 3 problemas.",
         "Hola. Revisé un archivo y encontré 3 problemas.", "es"),
        ("(el código está en el chat).", "(el código está en el chat).", "es"),
        ("Mira un enlace en el chat.", "Mira un enlace en el chat.", "es"),
        ("The tests passed.", "The tests passed.", "en"),
    ]
    # Hindi ends sentences at a danda.
    hi = speakable.prepare_in("नमस्ते। सभी परीक्षण पूरे हो गए। क्या मैं आगे बढ़ूँ?", None, "hi")
    assert [lang for *_x, lang in hi] == ["hi", "hi"] and hi[-1][0] == "क्या मैं आगे बढ़ूँ?"
    # An English reply is said as before, whatever the setting; a sentence with no small words
    # is English when the lexicon knows all its words, else the person's language.
    assert speakable.prepare("Ready in 42 seconds.", {"ready", "in", "seconds", "forty", "two"},
                             "es") == [
        ("Ready in 42 seconds.", "Ready in forty-two seconds.")]
    assert speakable.prepare_in("Perfecto.", {"ready"}, "es")[0][2] == "es"


# eSpeak NG's tied phonemes become Kokoro's symbols as misaki's EspeakG2P writes them.
def test_espeak_phonemes_in_kokoros_symbols():
    assert speakable.kokoro_phonemes("t^ʃˈao, i tˈɛst") == "ʧˈao, i tˈɛst"
    assert speakable.kokoro_phonemes("olˈa, ʊs tˈɛst^ʃys tˌeɾəminˈaɾɐ̃^ʊ̃.") == \
        "olˈa, ʊs tˈɛsʧys tˌeɾəminˈaɾɐ̃ʊ̃."
    assert speakable.kokoro_phonemes("bɔ̃ʒˈuʁ, le- tˈɛst") == "bɔ̃ʒˈuʁ, le tˈɛst"
    assert speakable.kokoro_phonemes("a^ɪ e^ɪ o^ʊ d^ʒ t^s nəmˈʌsteː।") == "I A O ʤ ʦ nəmˈʌsteː."
    assert set(speakable.ESPEAK) == {"es", "fr", "hi", "it", "pt"}


# eSpeak NG is pinned for every computer the speech engine runs on, GPL-3.0-or-later, with its
# GPL text; each language it reads has voices of its own.
def test_espeak_is_pinned_with_its_licence_and_each_language_has_voices():
    from harness.voice import runtime

    pin = speech.declared()["phonemizer"]
    assert pin["licence"] == "GPL-3.0-or-later" and pin["keep"] == "espeakng_loader/"
    assert set(pin["wheels"]) == {f"{p}-{m}" for p, m in runtime.WHEELS}
    for w in (*pin["wheels"].values(), pin["copying"]):
        assert w["url"].startswith("https://") and w["size"] > 0 and len(w["sha256"]) == 64
    assert "/espeak-ng/espeak-ng/1.52.0/COPYING" in pin["copying"]["url"]
    langs = {}
    for v in speech.voices():
        langs.setdefault(v.lang, []).append(v)
    assert set(speakable.ESPEAK) <= set(langs)
    assert all(len(langs[x]) >= 1 for x in speakable.ESPEAK)
    names = [v.name for v in speech.voices()]
    assert len(names) == len(set(names)) and not set(names) & set(speech.OTHER_NAMES)
    # Settings' Listen says a sample in each voice's own language.
    assert set(langs) <= set(speech.SAMPLES)


# A computer with no wheel pinned fetches nothing of eSpeak NG.
def test_no_wheel_here_fetches_nothing_of_espeak(monkeypatch):
    decl = speech.declared()
    monkeypatch.setattr(speech.platform, "machine", lambda: "riscv64")
    assert speech.phonemizer_files(decl) == ({}, {})
    assert all(r[0] != speech.PHONEMIZER for r in speech.wanted(decl))


def _wheel(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)


# The wheel is unpacked to its library and data only (no Python, no dist-info), then removed; a
# member whose path leaves the folder is refused; a wheel with no library is refused.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
def test_the_wheel_is_unpacked_to_its_library_and_data(tmp_path):
    decl = speech.declared()
    wheel, _c = speech.phonemizer_files(decl)
    folder = tmp_path / speech.PHONEMIZER
    folder.mkdir()
    _wheel(folder / speech._url_name(wheel["url"]), {
        "espeakng_loader/__init__.py": b"x", "espeakng_loader/libespeak-ng.so": b"lib",
        "espeakng_loader/espeak-ng-data/phontab": b"p", "espeakng_loader/espeak-ng-data/es_dict": b"d",
        "espeakng_loader-0.2.4.dist-info/METADATA": b"m"})
    assert speech._unpack_phonemizer(tmp_path, decl) == {"files": 3}
    got = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert got == ["espeak/espeak-ng-data/es_dict", "espeak/espeak-ng-data/phontab",
                   "espeak/libespeak-ng.so"]
    assert speech._more_parts(tmp_path, decl)["phonemizer"] == folder / "espeak"

    from harness.runtime.toolchain_install import InstallError

    for members in ({"espeakng_loader/../../evil": b"x", "espeakng_loader/libespeak-ng.so": b"l"},
                    {"espeakng_loader/espeak-ng-data/phontab": b"p"}):
        bad = tmp_path / "b" / speech.PHONEMIZER
        bad.mkdir(parents=True, exist_ok=True)
        _wheel(bad / speech._url_name(wheel["url"]), members)
        with pytest.raises(InstallError):
            speech._unpack_phonemizer(tmp_path / "b", decl)
    assert not (tmp_path / "evil").exists()


def _program():
    spec = importlib.util.spec_from_file_location("espeak_program", VOICE / "espeak_phonemizer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The separate program asks eSpeak NG for the text between punctuation marks and puts the marks
# back, drops eSpeak NG's language-switch flags, and switches voice by name or by language.
def test_the_program_keeps_punctuation_and_drops_switch_flags():
    prog = _program()
    asked = []

    class Lib:
        def espeak_SetVoiceByName(self, name):
            asked.append(("name", name))
            return 0 if name == b"es" else 1

        def espeak_SetVoiceByProperties(self, ref):
            asked.append(("props", ref._obj.languages))
            return 0

    e = prog.Espeak.__new__(prog.Espeak)
    e.lib, e.voice = Lib(), ""
    e._clause_phonemes = lambda text: f"<{text}>"
    assert e.phonemes("es", "Hola, mundo. ¿Qué tal?") == "<Hola>, <mundo>. ¿<Qué tal>?"
    assert e.phonemes("fr-fr", "Oui") == "<Oui>"
    assert asked == [("name", b"es"), ("name", b"fr-fr"), ("props", b"fr-fr")]
    assert prog.SWITCH.sub("", "hˈola (en)tˈɛsts(es) ðe") == "hˈola tˈɛsts ðe"


# eSpeak NG (GPL) is loaded by its own program only: the program says it is GPL-3.0-or-later,
# and nothing else of Haskap's loads libespeak-ng or imports that program.
def test_espeak_is_loaded_by_its_own_gpl_program_only():
    prog = (VOICE / "espeak_phonemizer.py").read_text(encoding="utf-8")
    assert "SPDX-License-Identifier: GPL-3.0-or-later" in prog and "libespeak-ng" in prog
    assert "from harness" not in prog and "import harness" not in prog
    for path in (ROOT / "harness").rglob("*.py"):
        if path.name == "espeak_phonemizer.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "import espeak_phonemizer" not in text, path
        if "libespeak-ng" in text:
            assert "ctypes" not in text and "LoadLibrary" not in text, path


# The speaker gives the driver the languages said from eSpeak NG's phonemes when it is installed,
# and answers the driver's "phonemize" with the separate program's phonemes.
def test_the_speaker_answers_phonemize_from_the_separate_program(monkeypatch, tmp_path):
    import threading

    sent, programs = [], []
    replies: list[dict] = []

    class FakeWorker:
        def __init__(self, name, **kw):
            self.name, self.kw = name, kw
            programs.append((name, kw))

        def start(self):
            pass

        def send(self, obj):
            sent.append((self.name, obj))
            if self.name == "speech" and obj["op"] == "say":
                replies.extend([{"op": "phonemize", "id": obj["id"], "n": 0, "lang": "es",
                                 "text": "Hola."}])
            elif self.name == "speech" and obj["op"] == "phonemes":
                replies.extend([{"op": "audio", "id": obj["id"], "n": 0, "shown": "Hola.",
                                 "rate": 24000, "pcm": ""},
                                {"op": "said", "id": obj["id"]}])
            elif self.name == "espeak":
                replies.append({"op": "phonemes", "id": obj["id"], "ps": "ˈola."})

        def get(self, timeout):
            return replies.pop(0) if replies else None

        def alive(self):
            return True

        def close(self):
            pass

    monkeypatch.setattr("harness.voice.worker.Worker", FakeWorker)
    decl = speech.declared()
    inst = speech._installed_at(tmp_path, decl)
    lib = tmp_path / speech.PHONEMIZER / "espeak"
    (lib / "espeak-ng-data").mkdir(parents=True)
    inst = type(inst)(**{**inst.__dict__, "phonemizer": lib})
    sp = speech.Speaker(type("Rt", (), {"engine": tmp_path})(), inst)
    assert programs[0][1]["tts"]["espeak"] == speakable.ESPEAK
    v = speech.voice("sofia")
    got = list(sp.say("Hola.", v, threading.Event(), lang="es"))
    assert got == [("Hola.", 24000, b"")]
    assert [n for n, _kw in programs] == ["speech", "espeak"]
    assert programs[1][1]["driver"] == "espeak_phonemizer.py" and programs[1][1]["aux"] == ()
    assert ("espeak", {"op": "phonemes", "id": sent[1][1]["id"], "lang": "es",
                       "text": "Hola."}) == sent[1]
    say = sent[0][1]
    assert say["lang"] == "es" and say["sid"] == 28
    assert sent[2][1] == {"op": "phonemes", "id": say["id"], "n": 0, "ps": "ˈola."}


# The driver says a sentence in a language of tts.espeak from the phonemes its caller answers,
# in Kokoro's symbols, with that language's voice; others as text.
def test_the_driver_says_espeak_languages_from_phonemes(monkeypatch):
    spec = importlib.util.spec_from_file_location("haskap_speech_driver", VOICE / "speech_driver.py")
    drv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drv)
    out: list[dict] = []
    generated = []

    class Audio:
        samples = (0.0, 0.5)
        sample_rate = 24000

    class Tts:
        def generate(self, text, g):
            generated.append((text, [list(t) for t in g.tokens], g.sid))
            return Audio()

    class G:
        def __init__(self):
            self.tokens = []

    sp = drv.Speaker.__new__(drv.Speaker)
    sp.sherpa = type("S", (), {"GenerationConfig": G})
    sp.tts, sp.known, sp.by_lang = Tts(), None, {"es": 28}
    sp.espeak = {"es": "es"}
    import queue

    sp.phonemes = queue.Queue()
    sp.st_cfg, sp.st = None, None

    def answer(obj):
        out.append(obj)
        if obj.get("op") == "phonemize":
            sp.phonemes.put({"op": "phonemes", "id": obj["id"], "n": obj["n"],
                             "ps": "t^ʃˈao."})
    monkeypatch.setattr(drv, "_answer", answer)
    sp.say({"id": "r", "text": "Hola amigo, todo bien. The tests passed.", "sid": 3,
            "lang": "es"}, set())
    assert out[0] == {"op": "phonemize", "id": "r", "n": 0, "lang": "es",
                      "text": "Hola amigo, todo bien."}
    assert generated[0] == ("", [list("ʧˈao.")], 28)
    assert generated[1] == ("The tests passed.", [], 3)
    assert [o["op"] for o in out] == ["phonemize", "audio", "audio", "said"]
    assert json.dumps(out[-1]) == json.dumps({"op": "said", "id": "r", "cancelled": False})
