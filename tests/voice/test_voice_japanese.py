# tests/voice/test_voice_japanese.py
# Purpose: Checks speech in Japanese: which sentences are Japanese, the pins and install of misaki's Japanese reader (voice.speech.japanese), mojimoji's stand-in (harness.voice.kana_width), the speech driver saying a Japanese sentence from the reader's phonemes (or as before without it), and the install's check that a sentence was read as Japanese.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here downloads or loads MeCab: the reader is stood in for, and the install is checked
# with archives made here.

from __future__ import annotations

import importlib.util
import io
import queue
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from harness.voice import kana_width, speakable, speech

ROOT = Path(__file__).resolve().parents[2]
VOICE = ROOT / "harness" / "voice"


# Kana is Japanese whatever the setting; kanji alone is Japanese for a person whose language is
# Japanese and Chinese otherwise.
@pytest.mark.parametrize("text,hint,want", [
    ("こんにちは、テストはすべて成功しました。", "", "ja"),
    ("こんにちは。", "es", "ja"),
    ("会議室。", "ja", "ja"),
    ("会議室。", "", "zh"),
    ("会議室。", "zh", "zh"),
    ("The tests passed.", "ja", "en"),
])
def test_the_language_a_japanese_sentence_is_said_in(text, hint, want):
    assert speakable.language_of(text, hint) == want


# A Japanese reply keeps its numbers for the reader, names a file beside Japanese as a file (in
# Japanese), and an English sentence in it stays English.
def test_a_reply_in_japanese_is_kept_for_its_reader():
    got = speakable.prepare_in("ビルドは12分で完了しました。`main.py`を確認してください。"
                               "The tests passed.", {"the", "tests", "passed"}, "ja")
    # (Short sentences are said together, as Chinese ones are; never with an English one.)
    assert got == [("ビルドは12分で完了しました。 main.pyを確認してください。",
                    "ビルドは12分で完了しました。 ファイルを確認してください。", "ja"),
                   ("The tests passed.", "The tests passed.", "en")]
    code = speakable.prepare_in("見てください。\n```\nx\n```", None, "ja")
    assert code[-1][0] == "見てください。 （コードはチャットにあります）"


# mojimoji's two conversions as cutlet makes them after NFKC, including the three curly quotes
# mojimoji writes as ASCII and jaconv alone leaves (checked against mojimoji 0.0.13 for every
# character of the Basic Multilingual Plane).
def test_mojimojis_stand_in_converts_as_mojimoji():
    # (jaconv is installed with misaki's reader, not in Haskap's own environment.)
    pytest.importorskip("jaconv")
    assert kana_width.zen_to_han("ＡＢＣ１２３！カナ", kana=False) == "ABC123!カナ"
    assert kana_width.zen_to_han("‘a’ ”b", kana=False) == "`a' \"b"
    assert kana_width.han_to_zen("ｶﾀｶﾅ ABC 123 ﾊﾟ", digit=False, ascii=False) == "カタカナ ABC 123 パ"


# Japanese's reader is pinned for every computer the speech engine runs on: misaki's reader,
# jaconv and UniDic lite for all, fugashi's own wheel for each; no mojimoji; permissive only.
def test_japanese_is_pinned_for_every_computer_the_engine_runs_on(monkeypatch):
    from harness.voice import runtime

    pin = speech.declared()["japanese"]
    assert pin["licence"] == "Apache-2.0 AND MIT AND BSD-3-Clause"
    names = [p["name"] for p in pin["packages"]]
    assert names == ["misaki", "jaconv", "unidic_lite", "fugashi"] and "mojimoji" not in names
    for plat, machine in runtime.WHEELS:
        monkeypatch.setattr(speech.sys, "platform", plat)
        monkeypatch.setattr(speech.platform, "machine", lambda m=machine: m)
        files = speech.japanese_files()
        assert [f["name"] for f in files] == names, (plat, machine)
        assert all(f["url"].startswith("https://files.pythonhosted.org/") and len(f["sha256"]) == 64
                   for f in files)
        assert f"cp312-cp312-{'macosx' if plat == 'darwin' else 'manylinux'}" in files[-1]["url"]
    misaki = pin["packages"][0]
    assert "misaki/cutlet.py" in misaki["keep"] and "misaki/data/ja_words.txt" in misaki["keep"]
    langs = [v for v in speech.voices() if v.lang == "ja"]
    assert [v.kokoro for v in langs] == ["jf_gongitsune", "jf_nezumi", "jm_kumo"]
    monkeypatch.setattr(speech.platform, "machine", lambda: "riscv64")
    assert speech.japanese_files() == []


def _zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)


def _tgz(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


# Each package is unpacked into a folder of its own, keeping only its pinned paths (the source
# archive's leading folder stripped); the archives are removed; a path leaving the folder is
# refused.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
def test_the_packages_are_unpacked_each_into_its_own_folder(tmp_path):
    decl = speech.declared()
    folder = tmp_path / speech.JAPANESE
    folder.mkdir()
    files = {f["name"]: f for f in speech.japanese_files(decl)}
    _zip(folder / speech._url_name(files["misaki"]["url"]), {
        "misaki/__init__.py": b"", "misaki/cutlet.py": b"x", "misaki/num2kana.py": b"x",
        "misaki/data/__init__.py": b"", "misaki/data/ja_words.txt": b"w", "misaki/en.py": b"no",
        "misaki/data/us_gold.json": b"no", "misaki-0.9.4.dist-info/licenses/LICENSE": b"L"})
    _zip(folder / speech._url_name(files["jaconv"]["url"]), {"jaconv/__init__.py": b"j"})
    _tgz(folder / speech._url_name(files["unidic_lite"]["url"]), {
        "unidic-lite-1.0.8/setup.py": b"no", "unidic-lite-1.0.8/LICENSE": b"L",
        "unidic-lite-1.0.8/unidic_lite/__init__.py": b"u",
        "unidic-lite-1.0.8/unidic_lite/dicdir/sys.dic": b"d"})
    _zip(folder / speech._url_name(files["fugashi"]["url"]), {
        "fugashi/__init__.py": b"f", "fugashi.libs/libmecab.so": b"m",
        "fugashi-1.5.2.dist-info/RECORD": b"no"})
    assert speech._unpack_japanese(tmp_path, decl) == {"files": 12}
    got = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert got == ["fugashi/fugashi.libs/libmecab.so", "fugashi/fugashi/__init__.py",
                   "jaconv/jaconv/__init__.py",
                   "misaki/misaki-0.9.4.dist-info/licenses/LICENSE", "misaki/misaki/__init__.py",
                   "misaki/misaki/cutlet.py", "misaki/misaki/data/__init__.py",
                   "misaki/misaki/data/ja_words.txt", "misaki/misaki/num2kana.py",
                   "unidic_lite/LICENSE", "unidic_lite/unidic_lite/__init__.py",
                   "unidic_lite/unidic_lite/dicdir/sys.dic"]
    parts = speech._more_parts(tmp_path, decl)["japanese"]
    assert [p.name for p in parts] == ["misaki", "jaconv", "unidic_lite", "fugashi"]

    from harness.runtime.toolchain_install import InstallError

    bad = tmp_path / "bad.tar.gz"
    _tgz(bad, {"unidic-lite-1.0.8/unidic_lite/../../../evil": b"x"})
    with pytest.raises(InstallError):
        speech._unpack(bad, tmp_path / "out", ["unidic_lite/"], "unidic-lite-1.0.8/")
    assert not (tmp_path / "evil").exists()


def _driver():
    spec = importlib.util.spec_from_file_location("haskap_speech_driver", VOICE / "speech_driver.py")
    drv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drv)
    return drv


# The driver says a Japanese sentence from the reader's phonemes with a Japanese voice, and names
# the language in its answer; a reader that does not load leaves Japanese said as before (kanji in
# Mandarin) and says why on stderr.
def test_the_driver_says_japanese_from_its_readers_phonemes(monkeypatch, capsys):
    drv = _driver()
    out, generated = [], []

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

    class Reader:
        def __call__(self, text):
            return "koɲɲiʨiβa.", None

    sp = drv.Speaker.__new__(drv.Speaker)
    sp.sherpa = type("S", (), {"GenerationConfig": G})
    sp.tts, sp.known, sp.by_lang, sp.espeak = Tts(), None, {"ja": 38, "zh": 47}, {}
    sp.phonemes = queue.Queue()
    sp.st_cfg, sp.st = None, None
    sp.japanese, sp.cutlet = ["/nowhere"], Reader()
    monkeypatch.setattr(drv, "_answer", out.append)
    sp.say({"id": "r", "text": "こんにちは。", "sid": 3, "lang": "ja"}, set())
    assert generated == [("", [list("koɲɲiʨiβa.")], 38)]
    assert out[0]["op"] == "audio" and out[0]["lang"] == "ja"

    generated.clear()
    out.clear()
    sp.japanese, sp.cutlet = ["/nowhere"], None
    sp.say({"id": "q", "text": "会議室です。", "sid": 3, "lang": "ja"}, set())
    assert generated == [("会議室です。", [], 47)] and out[0]["lang"] == "zh"
    assert sp.japanese == [] and "Japanese's reader did not load" in capsys.readouterr().err


# The speaker gives the driver the reader's folders and mojimoji's stand-in beside it; the install
# keeps the reader only when its check sentence was said in Japanese.
def test_the_speaker_passes_the_reader_and_the_check_wants_japanese(monkeypatch, tmp_path):
    seen = {}
    answers: list[list[dict]] = []

    class FakeWorker:
        def __init__(self, name, **kw):
            seen.update(kw)
            self.q: list[dict] = []

        def start(self):
            pass

        def send(self, obj):
            if obj["op"] == "say":
                for a in answers.pop(0):
                    self.q.append({**a, "id": obj["id"]})
                self.q.append({"op": "said", "id": obj["id"]})

        def get(self, timeout):
            return self.q.pop(0) if self.q else None

        def alive(self):
            return True

        def said(self):
            return ""

        def close(self):
            pass

    monkeypatch.setattr("harness.voice.worker.Worker", FakeWorker)
    decl = speech.declared()
    inst = speech._installed_at(tmp_path, decl)
    ja = tuple(tmp_path / speech.JAPANESE / n for n in ("misaki", "jaconv", "unidic_lite", "fugashi"))
    inst = type(inst)(**{**inst.__dict__, "japanese": ja})
    rt = type("Rt", (), {"engine": tmp_path})()
    pcm = "AAAA" * 20000
    answers.append([{"op": "audio", "n": 0, "shown": "x", "lang": "ja", "rate": 24000, "pcm": pcm}])
    assert speech.japanese_check(rt, inst)["available"] is True
    assert seen["tts"]["japanese"] == [str(p) for p in ja]
    assert ("kana_width.py", "mojimoji.py") in seen["aux"]
    assert set(ja) <= set(inst.files())
    # Said as before (in Mandarin): the reader is not kept.
    answers.append([{"op": "audio", "n": 0, "shown": "x", "lang": "zh", "rate": 24000, "pcm": pcm}])
    got = speech.japanese_check(rt, inst)
    assert got["available"] is False and "Japanese" in got["why"]
