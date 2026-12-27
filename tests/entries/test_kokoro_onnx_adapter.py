# tests/entries/test_kokoro_onnx_adapter.py
# Purpose: Runs the real, pinned Kokoro TTS (kokoro-onnx with the pinned Kokoro-82M int8
#   weights and voices) through its adapter in its own bubblewrap jail (Haskap's entry
#   broker), with no network and no workspace: a plain text and a two-character script come
#   out as WAV files (kind audio, in its outputs folder)
#   with one voice per character and a summary of who said what, when; a voice of another
#   language is refused; a Japanese line (misaki's G2P on the pinned UniDic, its ja layer) is
#   spoken in a Japanese voice; a Hebrew line (renikud's G2P, its he layer, on the pinned
#   kokoro-hebrew-nc model) is spoken in he_shaul for non-commercial work and refused without
#   the person's word that it is; a line read by the fp32 export (model: fp32); timed speech
#   (create_timed) in every language on the model that reads it (v1.0's for all but Chinese),
#   continuous speech (create(continuous=True)) across its windows, the v1.1-zh model's
#   English voice af_maple, and a Hebrew script whose speakers' Hebrew names are names, not
#   read aloud. Where Haskap's
#   own voice input (local Whisper) is installed, the speech is transcribed back and must hold
#   the words read. Also checks its manifest (no model, no commands, no torch), its pinned
#   weights (URL, size, sha256), its Japanese and Hebrew layers and their pinned data, its
#   other precisions' pins, its NVIDIA GPU layer (onnxruntime-gpu, hash-locked, used only when
#   the run is given an NVIDIA GPU, the CPU otherwise), that its upstream copy is the pinned
#   commit unchanged, and how a text is cast into voices.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (`harness entries install kokoro-onnx`, which fetches its pinned
#   weights and voices too) or bubblewrap cannot start a sandbox; the Japanese one also where
#   its ja layer (Linux) or its UniDic (fetched the first time Japanese is read) is not here,
#   the Chinese timed one where its zh layer is not, the Hebrew ones where its Hebrew model
#   (fetched the first time Hebrew is read for non-commercial work) is not, the fp32 one where
#   its fp32 export is not (a test never writes them into the person's data store, the pinned
#   installation: they are fetched by a run, or `harness entries` on the person's computer).
#   Fetching them is checked where HASKAP_NETWORK_ALLOW names the hosts they come from
#   (test_its_hebrew_and_fp32_are_fetched_when_asked), into a data store of the test's own.

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
import wave
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import pinned_files
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_gpu_environments import fake_gpu, venv_site
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

ENTRY = "kokoro-onnx"
SHIM = Path(__file__).resolve().parents[2] / "adapters" / "kokoro_onnx_adapter" / "shim"
sys.path.insert(0, str(SHIM))
import haskap_kokoro_speak as speak


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    where = install.installed(e) if e is not None else None
    return where is not None and not _files_problem(where) and _bwrap_works()


# Returns: Why its pinned weights and voices cannot be used from ``where`` ("" when they can).
def _files_problem(where: Path) -> str:
    return pinned_files.problem(_entry(), where, kokoro.MODEL, kokoro.VOICES)


class _NoGrant:
    # The grant keep-alive the wait loop calls; Kokoro holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


def _ctx(tmp_path: Path, text: str, install_dir: Path | None = None) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install_dir or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": task},
                      connection="claude_sub", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


# Runs Kokoro's speak entry point on ``text`` in its own jail through the broker, as
# harness.entries.run does after its support check (its one way out a socket nothing
# answers). Returns: (the Outcome, the context).
def run_speak(tmp_path: Path, text: str):
    entry = registry.entries()[ENTRY]
    ctx = _ctx(tmp_path, text, install.installed(entry))
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxk-", dir=None if sys.platform == "win32" else "/tmp"))
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            ctx.entry_point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    outcome = runner.interpret(ctx, int(exited["returncode"]), found, problems)
    if outcome.status != "completed":
        outcome = type(outcome)(**{**outcome.__dict__,
                                   "detail": outcome.detail + "\n" + str(exited.get("output"))})
    return outcome, ctx


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_model_runs_no_commands_and_works_on_every_connection():
    e = _entry()
    assert e is not None, "kokoro-onnx is not listed in adapters/index.yaml"
    m = e.manifest
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.network.hosts == () and m.compute.gpu == "optional"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(
        CONNECTIONS, "")


def test_its_upstream_copy_is_the_pinned_commit_unchanged():
    e = _entry()
    assert_source(e)
    assert (e.source_dir / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert 'version = "0.6.1"' in (e.source_dir / "pyproject.toml").read_text(encoding="utf-8")


# Its lockfile is ONNX Runtime on the CPU and espeak-ng: no torch, no GPU runtime, no
# Hugging Face client; every requirement hash-pinned.
def test_its_lockfile_has_no_torch_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].strip().lower() for ln in pins}
    assert not names & {"torch", "onnxruntime-gpu", "huggingface-hub", "transformers",
                        "kokoro", "kokoro-onnx"}
    assert {"onnxruntime", "espeakng-loader", "phonemizer", "numpy", "hatchling"} <= names
    assert all("==" in ln and ln.rstrip().endswith("\\") for ln in pins)


# The weights and voices are kokoro-onnx's own release files, by URL, size and the sha256
# GitHub publishes for each asset: its manifest's pinned data files, fetched into assets/
# when it is installed.
def test_its_weights_are_pinned_by_url_size_and_sha256():
    data = _entry().manifest.install.data
    assert {Path(d.to).name for d in data} == {kokoro.MODEL, kokoro.VOICES, kokoro.ZH_MODEL,
                                               kokoro.ZH_VOICES, kokoro.ZH_CONFIG}
    for d in data:
        # Its own release files; the v1.1-zh model's configuration from its model repository
        # at a fixed revision.
        assert d.url.startswith((("https://github.com/thewh1teagle/kokoro-onnx/releases/"
                                  "download/model-files-v1.1/"),
                                 ("https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh/resolve/"
                                  "01e7505bd6a7a2ac4975463114c3a7650a9f7218/")))
        assert len(d.sha256) == 64 and d.to.startswith("assets/")
        assert d.size > 10_000_000 or d.to.endswith(".json")
    model = next(d for d in data if d.to.endswith(kokoro.MODEL))
    assert model.size < 120_000_000  # the int8 export, not the 310 MB one


# Its own options: a blend of voices, phonemes given, timed and continuous speech (on the
# model of the language: v1.0's voices), Chinese, the v1.1-zh model's English voices.
def test_its_blends_phonemes_timing_and_chinese_are_settings():
    p = speak.parse("voice: af_nicole*0.6+am_michael*0.4\nphonemes: on\nhəlˈoʊ")
    assert p.lines[0].voice == "af_nicole*0.6+am_michael*0.4" and p.phonemes
    assert speak.parts_of(p.lines[0].voice) == [("af_nicole", 0.6), ("am_michael", 0.4)]
    t = speak.parse("timing: on\ncontinuous: on\nHello.")
    assert t.timed and t.continuous and t.lines[0].voice == "af_heart" and not t.on_zh
    for lang, voice in (("es", "ef_dora"), ("ja", "jf_alpha"), ("hi", "hf_alpha")):
        timed = speak.parse(f"language: {lang}\ntiming: on\nx")
        assert timed.timed and timed.lines[0].voice == voice and not timed.on_zh
    assert not speak.parse("Hello.").continuous
    z = speak.parse("language: Chinese\n千里之行。")
    assert z.language == "zh" and z.lines[0].voice.startswith("zf_") and z.on_zh
    # The v1.1-zh model's English voices, timed or not; its other characters in those too.
    m = speak.parse("voices: Ada=af_maple\nAda: Hi.\nBo: Hello.\n")
    assert m.on_zh and [line.voice for line in m.lines] == ["af_maple", "af_sol"]
    assert speak.parse("language: en-gb\nvoice: bf_vale\nHi.").on_zh
    for bad in ("voice: af_nicole*x+am_adam*1\nHi", "timing: maybe\nHi",
                "continuous: maybe\nHi", "language: zh\nvoice: af_heart\nHi",
                "voices: Ada=af_maple, Bo=af_heart\nAda: Hi.\nBo: Hello.\n",
                "voice: af_maple*0.5+af_heart*0.5\nHi"):
        with pytest.raises(speak.Refused):
            speak.parse(bad)
    words = speak.words_of([type("T", (), {"phoneme": p, "start": s, "end": e})()
                            for p, s, e in (("h", 0.1, 0.2), ("i", 0.2, 0.3), (" ", 0.3, 0.3),
                                            ("o", 0.4, 0.5))], 1.0)
    assert words == [{"word": "hi", "start_s": 1.1, "end_s": 1.3},
                     {"word": "o", "start_s": 1.4, "end_s": 1.5}]


# Its Japanese: misaki-fork[ja] as a layer over its main environment, on Linux, its two
# source-only packages (unidic, pyopenjtalk) built from PyPI's archives by sha256; UniDic, the
# dictionary `python -m unidic download` fetches, pinned as optional data (never at install).
def test_its_japanese_is_a_linux_layer_and_its_dictionary_optional_data():
    e = _entry()
    m = e.manifest.install
    ja = m.environments["ja"]
    assert ja.layered and set(ja.platforms) == {"linux-x64", "linux-arm64"}
    lock = (e.adapter_dir / ja.lockfile).read_text(encoding="utf-8")
    names = {ln.split("==")[0] for ln in lock.splitlines() if ln and ln[0].isalpha()}
    assert {"misaki-fork", "fugashi", "jaconv", "mojimoji", "requests", "wasabi",
            "plac", "tqdm"} <= names
    # Its source-only packages are built, not in the wheel lock; numpy is the main one's.
    assert not names & {"pyopenjtalk", "unidic", "numpy", "torch"}
    from harness.entries import py_source_build

    built = py_source_build.read_builds(e.adapter_dir / ja.builds)
    assert [a.is_built for a in built] == [False, True]      # unidic is plain Python
    assert [a.filename for a in built] == ["unidic-1.1.0.tar.gz", "pyopenjtalk-0.4.1.tar.gz"]
    assert all(a.url.startswith("https://files.pythonhosted.org/") for a in built)
    build = (e.adapter_dir / ja.build_requirements).read_text(encoding="utf-8")
    assert "cython==" in build and "setuptools-scm==" in build and "cmake==" not in build
    (dic,) = m.optional_data[kokoro.UNIDIC].files
    assert dic.url == "https://cotonoha-dic.s3-ap-northeast-1.amazonaws.com/unidic-3.1.0.zip"
    assert dic.size == 525943040 and dic.unpack == "zip" and dic.strip == 1
    assert dic.to == kokoro.UNIDIC_FOLDER and not any(
        d.url.endswith(".zip") for d in m.data)


# A Mac and Windows have both too: Chinese is the same layer on every platform, jieba put in place
# as plain Python; Japanese is a layer of their own, all wheels but plain Python unidic, with
# pyopenjtalk-plus for pyopenjtalk. Nothing in either is built there.
def test_a_mac_and_windows_read_chinese_and_japanese_with_nothing_built():
    from harness.entries import py_source_build

    e = _entry()
    m = e.manifest.install
    zh, ja = m.environments["zh"], m.environments["ja-wheels"]
    assert zh.layered and not zh.platforms and not zh.build_requirements
    assert ja.layered and set(ja.platforms) == {"darwin-arm64", "windows-x64"}
    assert not set(ja.platforms) & set(m.environments["ja"].platforms)
    assert set(kokoro.JA_LAYERS) == {"ja", "ja-wheels"}
    for env, name in ((zh, "jieba"), (ja, "unidic")):
        (a,) = py_source_build.read_builds(e.adapter_dir / env.builds)
        assert a.pure == (name,) and not a.is_built
    lock = (e.adapter_dir / ja.lockfile).read_text(encoding="utf-8")
    names = {ln.split("==")[0] for ln in lock.splitlines() if ln and ln[0].isalpha()}
    assert {"misaki-fork", "fugashi", "mojimoji", "pyopenjtalk-plus"} <= names
    assert not names & {"pyopenjtalk", "unidic", "numpy"}


def test_japanese_is_a_language_setting_on_its_japanese_voices():
    p = speak.parse("language: Japanese\n「人生を夢見るな。夢を生きろ。」")
    assert p.language == "ja" and p.lines[0].voice == "jf_alpha"
    s = speak.parse("language: ja\nAki: おはよう。\nKen: こんにちは。\n")
    assert {line.speaker: line.voice for line in s.lines} == {"Aki": "jf_alpha",
                                                              "Ken": "jm_kumo"}
    with pytest.raises(speak.Refused, match="not a ja voice"):
        speak.parse("language: ja\nvoice: zf_001\n夢。")
    # Timed on the v1.0 model, which reports durations too.
    assert speak.parse("language: ja\ntiming: on\n夢。").timed


# fugashi is pointed at the pinned UniDic laid out as `python -m unidic download` leaves it
# (each file, its version, its dummy mecabrc), in the run's scratch folder; the dictionary is
# fetched only for a text read in Japanese, where its ja layer is installed.
def test_unidic_is_laid_out_in_scratch_and_fetched_only_for_japanese(tmp_path, monkeypatch):
    dic = tmp_path / "dic"
    dic.mkdir()
    (dic / "sys.dic").write_bytes(b"x")
    (dic / "dicrc").write_text("; rc", encoding="utf-8")
    out = speak.unidic_folder(dic, tmp_path)
    assert (out / "sys.dic").resolve() == (dic / "sys.dic").resolve()
    assert (out / "mecabrc").read_text(encoding="utf-8") == speak.UNIDIC_MECABRC
    assert (out / "version").read_text(encoding="utf-8") == speak.UNIDIC_VERSION
    asked = []
    monkeypatch.setattr(install, "optional_ready", lambda e, n: asked.append(n) or tmp_path)
    ctx = _ctx(tmp_path, "x", tmp_path / "inst")
    assert kokoro.unidic_for(ctx, "language: ja\n夢。") is None and asked == []
    (tmp_path / "inst" / "envs" / "ja").mkdir(parents=True)
    for text in ("Hello.", "language: ja\nphonemes: on\njɯme", "speed: 9\n夢。"):
        assert kokoro.unidic_for(ctx, text) is None
    assert asked == []
    assert kokoro.unidic_for(ctx, "language: ja\n夢。") == (tmp_path / "unidic").resolve()
    assert asked == [kokoro.UNIDIC]


def test_a_missing_or_cut_weight_file_is_never_used(tmp_path):
    e = _entry()
    assert "is not in its installation" in pinned_files.problem(e, tmp_path, kokoro.MODEL)
    (tmp_path / "assets").mkdir()
    for name in (kokoro.MODEL, kokoro.VOICES):
        (tmp_path / "assets" / name).write_bytes(b"\0" * 16)
    assert "is not the pinned file" in pinned_files.problem(e, tmp_path, kokoro.MODEL)
    with pytest.raises(ValueError, match="is not the pinned file .*entries install kokoro-onnx"):
        entry_run.load_runner(e).prepare(_ctx(tmp_path, "Hello.", tmp_path))


# Its Hebrew: renikud-onnx (examples/hebrew.py's G2P) as a layer on every platform, with its
# declared huggingface-hub (never called: its model is given by path); its model, voices and
# config from thewh1teagle/kokoro-hebrew-nc and renikud's G2P model, each at a fixed revision,
# as one optional data set marked non-commercial (its SASPEECH terms), never at install.
def test_its_hebrew_is_a_layer_and_its_noncommercial_model_optional_data():
    e = _entry()
    m = e.manifest.install
    he = m.environments["he"]
    assert he.layered and he.platforms == () and not he.builds
    lock = (e.adapter_dir / he.lockfile).read_text(encoding="utf-8")
    names = {ln.split("==")[0] for ln in lock.splitlines() if ln and ln[0].isalpha()}
    assert {"renikud-onnx", "huggingface-hub"} <= names
    assert "renikud-onnx==0.1.1 \\" in lock
    # What the main lockfile pins is the main one's.
    assert not names & {"onnxruntime", "numpy", "packaging", "typing-extensions", "torch"}
    assert all(ln.rstrip().endswith("\\") for ln in lock.splitlines()
               if ln and ln[0].isalpha())
    data = m.optional_data[kokoro.HEBREW]
    assert "non-commercial" in data.why
    assert {f.to for f in data.files} == {"kokoro.onnx", "voices-hebrew.bin", "config.json",
                                          "renikud.onnx"}
    for f in data.files:
        assert f.url.startswith((
            ("https://huggingface.co/thewh1teagle/kokoro-hebrew-nc/resolve/"
             "07e2334fc252d7965cb8dbd503bf7565bad71228/"),
            ("https://huggingface.co/renikud/renikud/resolve/"
             "a59c632c8cbac0f8c63f298cad77ef3a3a2547c9/")))
        assert len(f.sha256) == 64 and f.size > 0 and f.unpack == "file"
    # Never part of its installation.
    assert not any("kokoro-hebrew-nc" in d.url or "renikud" in d.url for d in m.data)


# Its other precisions: kokoro-onnx's own fp32 and fp16 exports of v1.0 and v1.1-zh, from the
# same release, by the size and sha256 GitHub publishes, optional data fetched when asked.
def test_its_fp32_and_fp16_exports_are_optional_data_from_its_release():
    m = _entry().manifest.install
    release = ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
               "model-files-v1.1/")
    for precision, sets in kokoro.PRECISION_SETS.items():
        for name, file in sets:
            (f,) = m.optional_data[name].files
            assert f.url == release + file and f.to == file and len(f.sha256) == 64
            assert f.size > (300_000_000 if precision == "fp32" else 150_000_000)
    assert not any(d.url.endswith(("kokoro-v1.0.onnx", ".fp16.onnx")) for d in m.data)


# Hebrew is read only on the person's word that the work is non-commercial; its one voice is
# he_shaul; its model is fp32 only. model: picks Kokoro-82M's precision.
def test_hebrew_needs_noncommercial_and_model_picks_a_precision():
    with pytest.raises(speak.Refused, match="non-commercial use only.*non-commercial: yes"):
        speak.parse("language: he\nשלום עולם.")
    p = speak.parse("language: Hebrew\nnon-commercial: yes\nשלום עולם.")
    assert p.language == "he" and p.noncommercial and p.lines[0].voice == "he_shaul"
    assert speak.parse("language: he\nnon-commercial: yes\nmodel: fp32\nשלום.").model == "fp32"
    for bad, why in (("language: he\nnon-commercial: yes\nmodel: int8\nשלום.", "one model"),
                     ("language: he\nnon-commercial: yes\nvoice: hf_alpha\nשלום.",
                      "not a he voice"),
                     ("language: he\nnon-commercial: maybe\nשלום.", "yes or no"),
                     ("model: fp64\nHello.", "not one of its precisions")):
        with pytest.raises(speak.Refused, match=why):
            speak.parse(bad)
    assert speak.parse("Hello.").model == "int8"
    assert speak.parse("model: full\nHello.").model == "fp32"
    assert speak.parse("model: FP16\nHello.").model == "fp16"
    assert [speak.precision_of(n) for n in ("kokoro-v1.0.int8.onnx", "kokoro-v1.0.fp16.onnx",
                                            "kokoro-v1.0.onnx")] == ["int8", "fp16", "fp32"]


# The Hebrew set is fetched only for a Hebrew text said to be non-commercial where its he layer
# is installed; an export of another precision only for a text asking for it, the v1.1-zh one
# for Chinese and its English voices, the v1.0 one otherwise (timed speech too).
def test_hebrew_and_other_precisions_are_fetched_only_when_asked(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(install, "optional_ready", lambda e, n: asked.append(n) or tmp_path / n)
    ctx = _ctx(tmp_path, "x", tmp_path / "inst")
    he = "language: he\nnon-commercial: yes\nשלום."
    assert kokoro.hebrew_for(ctx, he) is None  # no he layer
    (tmp_path / "inst" / "envs" / "he").mkdir(parents=True)
    for text in ("language: he\nשלום.", "Hello.", "language: ja\nnon-commercial: yes\n夢。"):
        assert kokoro.hebrew_for(ctx, text) is None
    assert asked == []
    assert kokoro.hebrew_for(ctx, he) == (tmp_path / kokoro.HEBREW).resolve()
    assert asked == [kokoro.HEBREW]
    asked.clear()
    for text in ("Hello.", "model: int8\nHello.", he + "\nmodel: fp32", "model: fp99\nHi."):
        assert kokoro.precision_for(ctx, text) == (None, None)
    assert asked == []
    assert kokoro.precision_for(ctx, "model: fp32\nHello.") == (
        (tmp_path / "fp32").resolve() / "kokoro-v1.0.onnx", None)
    assert kokoro.precision_for(ctx, "model: fp16\nlanguage: zh\n千里。") == (
        None, (tmp_path / "fp16-zh").resolve() / "kokoro-v1.1-zh.fp16.onnx")
    assert kokoro.precision_for(ctx, "model: fp32\nvoice: af_maple\nHi.")[1].name == \
        "kokoro-v1.1-zh.onnx"
    assert kokoro.precision_for(ctx, "model: fp16\ntiming: on\nHi.")[0].name == \
        "kokoro-v1.0.fp16.onnx"
    assert asked == ["fp32", "fp16-zh", "fp32-zh", "fp16"]


# ------------------------------------------------------------------ casting a text

def test_a_plain_text_is_one_voice_and_its_settings_are_read():
    p = speak.parse("voice: bf_emma\nlanguage: British\nspeed: 1.2\n\nThe berries "
                    "ripen early.\nNote: they are blue.\n")
    assert p.language == "en-gb" and p.speed == 1.2
    assert [(line.speaker, line.voice) for line in p.lines] == [(None, "bf_emma")]
    assert p.lines[0].text == "The berries ripen early. Note: they are blue."


def test_a_script_gives_each_character_a_voice_of_their_own():
    p = speak.parse("voices: Bo=am_adam\nAda: Hello.\nBo: Hi there.\ncontinued.\n"
                    "Cy: And me.\nAda: Bye.\n")
    voices = {line.speaker: line.voice for line in p.lines}
    assert voices == {"Ada": "af_heart", "Bo": "am_adam", "Cy": "am_michael"}
    assert p.lines[1].text == "Hi there. continued."
    assert len({*voices.values()}) == 3


# A script's speaker names in any script: Hebrew's (no case; its points and geresh, a bidi
# mark before), Cyrillic capitals; a lowercase start is still a sentence, not a name.
def test_a_scripts_speaker_names_may_be_hebrew_or_any_script():
    p = speak.parse("language: he\nnon-commercial: yes\nשָׂרָה: שלום, מה שלומך?\n"
                    "\u200fג׳ון: בסדר גמור.\n")
    assert [(line.speaker, line.text) for line in p.lines] == [
        ("שָׂרָה", "שלום, מה שלומך?"), ("ג׳ון", "בסדר גמור.")]
    assert {line.voice for line in p.lines} == {"he_shaul"}
    r = speak.parse("Ада: Привет.\nБорис: Да.\n")
    assert [line.speaker for line in r.lines] == ["Ада", "Борис"]
    v = speak.parse("language: he\nnon-commercial: yes\nvoices: דוד=he_shaul\n"
                    "דוד: שלום.\nרינה: היי.\n")
    assert v.voices == {"דוד": "he_shaul", "רינה": "he_shaul"}
    for plain in ("note: the berries.\nhint: they are blue.\n",
                  "ада: привет.\nборис: да.\n"):
        assert speak.parse(plain).lines[0].speaker is None


@pytest.mark.parametrize("text, why", [
    ("", "no text"),
    ("speed: 3\nHello.", "between 0.5 and 2.0"),
    ("language: klingon\nHello.", "not one it speaks"),
    ("voice: Heart\nHello.", "not a Kokoro voice name"),
    ("language: es\nvoice: af_heart\nHola.", "not a es voice"),
    ("x" * (speak.MAX_CHARS + 1), "longer than"),
])
def test_it_refuses_what_it_cannot_read(text, why):
    with pytest.raises(speak.Refused, match=why):
        speak.parse(text)


def test_its_launch_holds_no_token_and_reaches_nothing(tmp_path):
    e = _entry()
    where = install.installed(e)
    if where is None or _files_problem(where):
        pytest.skip("kokoro-onnx is not installed here")
    ctx = _ctx(tmp_path, "Hello.", where)
    plan = entry_run.load_runner(e).prepare(ctx)
    assert not any(k.endswith(("_KEY", "_TOKEN", "_URL")) for k in plan.env)
    assert plan.env["ONNX_PROVIDER"] == "CPUExecutionProvider"
    assert plan.rw == (ctx.outputs_dir, ctx.scratch) and ctx.workspace not in plan.ro
    assert (ctx.scratch / "text.txt").read_text(encoding="utf-8") == "Hello."


# Its NVIDIA GPU: onnxruntime-gpu at the main onnxruntime's version (kokoro-onnx's gpu extra)
# with NVIDIA's CUDA and cuDNN wheels, a layer on Linux and Windows holding only what the main
# environment lacks, every package hash-pinned.
def test_its_gpu_is_a_hash_locked_onnxruntime_gpu_layer_on_linux_and_windows():
    e = _entry()
    env = e.manifest.install.environments["cuda"]
    assert env.layered and set(env.platforms) == {"linux-x64", "linux-arm64", "windows-x64"}
    lock = (e.adapter_dir / env.lockfile).read_text(encoding="utf-8")
    main = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].strip().lower() for ln in pins}
    assert all("==" in ln and ln.rstrip().endswith("\\") for ln in pins)
    version = next(ln for ln in main.splitlines() if ln.startswith("onnxruntime=="))
    assert f"onnxruntime-gpu=={version.split('==')[1].split()[0]}" in lock
    assert {"onnxruntime-gpu", "nvidia-cuda-runtime", "nvidia-cudnn-cu13",
            "nvidia-cublas"} <= names
    main_names = {ln.split("==")[0].strip().lower() for ln in main.splitlines()
                  if ln and not ln.startswith((" ", "#"))}
    assert not names & main_names


# A GPU layer that is not installed yet is installed on the first run given the GPU: here
# that install fails (no download in a test), so the run stays on the CPU; each try recorded.
def _no_gpu_install(monkeypatch) -> list:
    tried: list = []

    def refuse(entry, where, name, *_a, **_k):
        tried.append(name)
        raise install.InstallError("no download in a test")

    monkeypatch.setattr(install, "install_gpu_environment", refuse)
    return tried


def _gpu_ctx(tmp_path, monkeypatch, nodes, layer=True, compute="local"):
    install_dir = tmp_path / "install"
    (install_dir / "assets").mkdir(parents=True)
    if layer:
        site = venv_site(install_dir / "envs" / "cuda")
        site.mkdir(parents=True)
        (install_dir / "envs" / "cuda" / install.GPU_MARK).write_text(
            install._gpu_pin(_entry(), "cuda"), encoding="utf-8")
    _no_gpu_install(monkeypatch)
    fake_gpu(monkeypatch, nodes)
    monkeypatch.setattr(pinned_files, "problem", lambda *_a: "")
    monkeypatch.setattr(pinned_files, "path_of", lambda _e, d, name: Path(d) / "assets" / name)
    return dataclasses.replace(_ctx(tmp_path, "Hello.", install_dir), compute=compute)


def test_an_nvidia_gpu_puts_its_cuda_layer_first_and_lets_kokoro_pick_cuda(tmp_path,
                                                                           monkeypatch):
    ctx = _gpu_ctx(tmp_path, monkeypatch, ("nvidia0", "nvidiactl", "nvidia-uvm"))
    assert kokoro.cuda_site(ctx) is not None
    plan = entry_run.load_runner(_entry()).prepare(ctx)
    site = venv_site(ctx.install_dir / "envs" / "cuda")
    assert plan.env["PYTHONPATH"] == f"{SHIM}{os.pathsep}{site}"
    assert "ONNX_PROVIDER" not in plan.env and plan.argv[-1] == "--cuda"
    assert plan.argv[0] == str(install.venv_python(ctx.install_dir / "venv"))
    assert ctx.install_dir in plan.ro


@pytest.mark.parametrize("nodes,layer,compute", [
    (("nvidia0", "nvidiactl"), False, "local"),         # its cuda layer could not be installed
    (("dri", "kfd"), True, "local"),                    # another GPU
    (("nvidiactl",), True, "local"),                    # no NVIDIA GPU behind the driver
    ((), True, "local"),                                # no GPU
    (("nvidia0", "nvidiactl"), True, "machine"),        # a machine's GPU is the machine's
])
def test_without_an_nvidia_gpu_it_reads_on_the_cpu(tmp_path, monkeypatch, nodes, layer,
                                                   compute):
    ctx = _gpu_ctx(tmp_path, monkeypatch, nodes, layer, compute)
    assert kokoro.cuda_site(ctx) is None
    plan = entry_run.load_runner(_entry()).prepare(ctx)
    assert plan.env["PYTHONPATH"] == str(SHIM)
    assert plan.env["ONNX_PROVIDER"] == "CPUExecutionProvider" and "--cuda" not in plan.argv


# ------------------------------------------------------------------ real jailed runs

def _wav(path: Path) -> tuple[int, float]:
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 2 and w.getnchannels() == 1
        return w.getframerate(), w.getnframes() / w.getframerate()


@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_it_reads_a_script_aloud_with_a_voice_per_character_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "Ada: Did the haskap berries ripen this week?\n"
                                       "Bo: They did, two weeks before the strawberries.\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 3.0 < seconds < 15.0
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["voices"] == {"Ada": "af_heart", "Bo": "am_michael"}
    assert [r["speaker"] for r in summary["lines"]] == ["Ada", "Bo"]
    assert summary["lines"][1]["start_s"] > summary["lines"][0]["end_s"]
    assert {(o.name, o.kind) for o in outcome.outputs} == {("summary", "data"),
                                                          ("speech", "audio")}
    assert list(ctx.workspace.iterdir()) == []
    assert "2 voice(s)" in outcome.detail
    # Haskap's own local Whisper hears the words (where voice input is installed).
    from harness.voice import runtime, transcribe

    if runtime.find() is None:
        return
    heard = transcribe.transcribe((ctx.outputs_dir / "speech.wav").read_bytes(),
                                  language="en", use_owner=False)["text"].lower()
    squashed = heard.replace(" ", "")
    assert "twoweeksbefore" in squashed and "straw" in squashed, heard


@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_a_voice_of_another_language_is_refused_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "language: fr-fr\nvoice: af_heart\nBonjour.\n")
    assert outcome.status == "failed"
    assert "refused" in outcome.detail and "not a fr-fr voice" in outcome.detail
    assert not (ctx.outputs_dir / "speech.wav").exists()


def _japanese_ready() -> bool:
    e = _entry()
    where = install.installed(e) if e is not None and _ready() else None
    return where is not None and (where / "envs" / "ja").is_dir() \
        and install.optional_ready(e, kokoro.UNIDIC) is not None


# Its Japanese, as its examples/japanese.py speaks it: misaki's JAG2P on the pinned UniDic,
# the v1.0 model and its jf_alpha voice, offline in its jail.
@pytest.mark.skipif(not _japanese_ready(),
                    reason="its ja layer or its UniDic is not here, or no sandbox")
def test_it_reads_a_japanese_line_aloud_in_its_jail(tmp_path):
    import array
    import math

    outcome, ctx = run_speak(tmp_path, "language: ja\n「人生を夢見るな。夢を生きろ。」\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 1.0 < seconds < 10.0
    with wave.open(str(ctx.outputs_dir / "speech.wav"), "rb") as w:
        pcm = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        pcm.byteswap()
    assert math.sqrt(sum(s * s for s in pcm) / len(pcm)) > 300  # sound, not silence
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["language"] == "ja" and summary["model"] == kokoro.MODEL
    assert [r["voice"] for r in summary["lines"]] == ["jf_alpha"]
    from harness.voice import runtime, transcribe

    if runtime.find() is None:
        return
    heard = transcribe.transcribe((ctx.outputs_dir / "speech.wav").read_bytes(),
                                  language="ja", use_owner=False)["text"]
    assert "夢" in heard, heard


def _optional_here(name: str) -> bool:
    e = _entry()
    return e is not None and _ready() and install.optional_ready(e, name) is not None


def _rms(path: Path) -> float:
    import array
    import math

    with wave.open(str(path), "rb") as w:
        pcm = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        pcm.byteswap()
    return math.sqrt(sum(s * s for s in pcm) / len(pcm))


# Returns: Whether this run may reach every host optional data sets ``names`` of kokoro-onnx
#   are downloaded from (HASKAP_NETWORK_ALLOW names each; tests/conftest.py names only npm's
#   registry by default).
def _hosts_allowed(*names: str) -> bool:
    from urllib.parse import urlsplit

    e = _entry()
    if e is None:
        return False
    allowed = {h.strip() for h in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(",")}
    sets = e.manifest.install.optional_data
    return all(n in sets for n in names) and all(
        urlsplit(f.url).hostname in allowed for n in names for f in sets[n].files)


# Fetches its Hebrew set and its v1.0 fp32 export (about 670 MB) where the network is allowed
# (HASKAP_NETWORK_ALLOW names their hosts), as a run asking for them would: each checked
# against its pin, laid out and marked. Into a data store of the test's own: the person's, in
# the pinned installation, is read only under a test (harness.paths).
@pytest.mark.skipif(not _ready() or not _hosts_allowed(kokoro.HEBREW, "fp32"),
                    reason="needs kokoro-onnx installed and HASKAP_NETWORK_ALLOW naming the "
                           "hosts of its Hebrew set and fp32 export")
def test_its_hebrew_and_fp32_are_fetched_when_asked(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "local_only", lambda: False)
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    e = _entry()
    for name in (kokoro.HEBREW, "fp32"):
        assert install.optional_ready(e, name) is None
        where = install.fetch_optional(e, name)
        assert where.is_relative_to(tmp_path / "store")
        assert install.optional_ready(e, name) == where


# Hebrew without the person's word that the work is non-commercial is refused in its jail, with
# its model's terms, and nothing is fetched.
@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_hebrew_without_noncommercial_is_refused_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "language: he\nשלום עולם.\n")
    assert outcome.status == "failed"
    assert "non-commercial use only" in outcome.detail and "SASPEECH" in outcome.detail
    assert not (ctx.outputs_dir / "speech.wav").exists()


# Its Hebrew, as its examples/hebrew.py speaks it: renikud's G2P on its pinned model, the
# kokoro-hebrew-nc model and its he_shaul voice, offline in its jail.
@pytest.mark.skipif(not _optional_here(kokoro.HEBREW),
                    reason="its Hebrew model is not here, or no sandbox")
def test_it_reads_a_hebrew_line_aloud_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "language: he\nnon-commercial: yes\n"
                                       "שימו לב נוסעים יקרים, הרכבת תכנס לתחנת תל אביב מרכז "
                                       "בעוד מספר דקות.\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 2.0 < seconds < 15.0
    assert _rms(ctx.outputs_dir / "speech.wav") > 300  # sound, not silence
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["language"] == "he" and summary["non_commercial"] is True
    assert summary["model"].startswith("kokoro.onnx") and summary["precision"] == "fp32"
    assert [r["voice"] for r in summary["lines"]] == ["he_shaul"]
    from harness.voice import runtime, transcribe

    if runtime.find() is None:
        return
    heard = transcribe.transcribe((ctx.outputs_dir / "speech.wav").read_bytes(),
                                  language="he", use_owner=False)["text"]
    assert "תל אביב" in heard or "אביב" in heard, heard


# model: fp32 reads with kokoro-onnx's full-precision v1.0 export, in its jail.
@pytest.mark.skipif(not _optional_here("fp32"), reason="its fp32 export is not here, or no sandbox")
def test_it_reads_with_its_fp32_export_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "model: fp32\nThe haskap berries ripen early.\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 1.0 < seconds < 10.0 and _rms(ctx.outputs_dir / "speech.wav") > 300
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["model"] == "kokoro-v1.0.onnx" and summary["precision"] == "fp32"


# Returns: Why the timed rows of ``summary`` are not times within their lines, in order, with
#   words and phonemes ("" when they are).
def _timing_problem(summary: dict) -> str:
    for row in summary["lines"]:
        phonemes, words = row.get("phonemes") or [], row.get("words") or []
        if not phonemes or not words:
            return f"no times in {row}"
        starts = [p["start_s"] for p in phonemes]
        if starts != sorted(starts) or any(p["end_s"] < p["start_s"] for p in phonemes):
            return f"phonemes out of order in {row}"
        if starts[0] < row["start_s"] - 0.01 or phonemes[-1]["end_s"] > row["end_s"] + 0.01:
            return f"phonemes outside their line in {row}"
    return ""


def _zh_ready() -> bool:
    where = install.installed(_entry()) if _ready() else None
    return where is not None and (where / "envs" / "zh").is_dir()


# Timed speech (its create_timed) in every language, each on the model that reads it: the
# v1.0 export (which reports durations too) for all but Chinese, in the language's own voice,
# offline in its jail.
@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
@pytest.mark.parametrize("language, text, voice, model", [
    ("en-us", "The haskap berries ripen early.", "af_heart", kokoro.MODEL),
    ("en-gb", "The haskap berries ripen early.", "bf_emma", kokoro.MODEL),
    ("es", "Las bayas maduran temprano.", "ef_dora", kokoro.MODEL),
    ("fr-fr", "Les baies mûrissent tôt.", "ff_siwis", kokoro.MODEL),
    ("it", "Le bacche maturano presto.", "if_sara", kokoro.MODEL),
    ("pt-br", "As frutas amadurecem cedo.", "pf_dora", kokoro.MODEL),
    ("hi", "जामुन जल्दी पकते हैं।", "hf_alpha", kokoro.MODEL),
    ("ja", "「人生を夢見るな。夢を生きろ。」", "jf_alpha", kokoro.MODEL),
    ("zh", "千里之行，始于足下。", "zf_001", kokoro.ZH_MODEL),
    ("he", "שימו לב נוסעים יקרים.", "he_shaul", "kokoro.onnx (kokoro-hebrew-nc)"),
])
def test_timed_speech_in_every_language_in_its_jail(tmp_path, language, text, voice, model):
    if language == "ja" and not _japanese_ready():
        pytest.skip("its ja layer or its UniDic is not here")
    if language == "zh" and not _zh_ready():
        pytest.skip("its zh layer is not here")
    if language == "he" and not _optional_here(kokoro.HEBREW):
        pytest.skip("its Hebrew model is not here")
    extra = "non-commercial: yes\n" if language == "he" else ""
    outcome, ctx = run_speak(tmp_path, f"language: {language}\n{extra}timing: on\n{text}\n")
    assert outcome.status == "completed", outcome
    assert _rms(ctx.outputs_dir / "speech.wav") > 300
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["model"] == model and [r["voice"] for r in summary["lines"]] == [voice]
    assert _timing_problem(summary) == ""


# continuous: on, as its create(continuous=True): a text longer than one window (its sliding
# KEEP of 300 tokens) read as overlapping windows on the v1.0 export, timed too, in its jail.
@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_continuous_speech_runs_across_windows_in_its_jail(tmp_path):
    text = ("The lighthouse keeper wrote the same three words in his logbook every evening, "
            "and never once explained them to anyone who asked. On the night the storm "
            "finally broke, he climbed the stairs with a lamp in one hand and the book in "
            "the other, and he did not come back down until morning. ") * 2
    outcome, ctx = run_speak(tmp_path, f"continuous: on\ntiming: on\n{text}\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 20.0 < seconds < 90.0 and _rms(ctx.outputs_dir / "speech.wav") > 300
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["continuous"] is True and summary["model"] == kokoro.MODEL
    assert _timing_problem(summary) == ""
    assert len(summary["lines"][0]["phonemes"]) > 400  # more than one window's tokens
    # Without timing too.
    (tmp_path / "plain").mkdir()
    plain, ctx2 = run_speak(tmp_path / "plain", "continuous: on\nThe berries ripen early.\n")
    assert plain.status == "completed", plain
    assert json.loads((ctx2.outputs_dir / "speech.json").read_text(encoding="utf-8"))["continuous"] is True


# The v1.1-zh model's English voices (af_maple), read on that model without timing too.
@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_its_v11_zh_english_voices_are_read_on_that_model_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "voice: af_maple\nThe haskap berries ripen early.\n")
    assert outcome.status == "completed", outcome
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert summary["model"] == kokoro.ZH_MODEL and summary["lines"][0]["voice"] == "af_maple"


# A Hebrew script: its speakers' Hebrew names are names, not read aloud, each line timed.
@pytest.mark.skipif(not _optional_here(kokoro.HEBREW),
                    reason="its Hebrew model is not here, or no sandbox")
def test_a_hebrew_script_names_its_speakers_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "language: he\nnon-commercial: yes\ntiming: on\n"
                                       "שרה: שלום, מה שלומך?\nדוד: בסדר גמור, תודה.\n")
    assert outcome.status == "completed", outcome
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text(encoding="utf-8"))
    assert [(r["speaker"], r["text"]) for r in summary["lines"]] == [
        ("שרה", "שלום, מה שלומך?"), ("דוד", "בסדר גמור, תודה.")]
    assert summary["voices"] == {"שרה": "he_shaul", "דוד": "he_shaul"}
    assert summary["lines"][1]["start_s"] > summary["lines"][0]["end_s"]
    assert _timing_problem(summary) == ""
