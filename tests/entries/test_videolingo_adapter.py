# tests/entries/test_videolingo_adapter.py
# Purpose: Checks the VideoLingo entry ("Subtitle, translate and dub a video"): its manifest
#   (pinned v3.2.0, Apache-2.0, every program it starts checked at the kernel, no host of its
#   own), its lockfile (wheels by hash, PyTorch's CPU builds, spaCy's open pipelines only),
#   its pinned speech-recognition weights, Kokoro files, fonts and FFmpeg; the task's
#   settings (a url: downloaded by its pinned yt-dlp, with Deno, through the public web); the config.yaml it is given (its model at the proxy, its dubbing voice the
#   loopback Kokoro server, no voice service's key, models only from its installation); the
#   shim's pass-through of its model requests to the proxy (only /v1/chat/completions, with
#   the grant token); and, where it is installed, Kokoro's OpenAI-compatible speech server
#   answering as VideoLingo's openai_tts asks, and the real jail recognising a spoken clip
#   offline into its source subtitles, every program it starts checked at the kernel.
# Used by: pytest (scripts/run_tests.py collects it). Live (the whole pipeline with dubbing):
#   scripts/live_entry.py videolingo claude-code/<model> subtitle-video.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import risk_checker
from tests.support.sources import assert_source

ENTRY = "videolingo"
ROOT = Path(__file__).resolve().parents[2]
SHIM = ROOT / "adapters" / "videolingo_adapter" / "shim"
INJAIL = ROOT / "adapters" / "_shared" / "injail"
SPOKEN = ("The haskap berry is a blue honeysuckle. Its plants survive winters down to about "
          "minus forty six degrees.")


def _entry():
    return registry.get(ENTRY)


def _mod():
    from adapters.videolingo_adapter import runner

    return runner


def _installed() -> Path | None:
    return install.installed(_entry())


# Returns: The pinned FFmpeg's program ``name`` in installation ``home`` (ffmpeg.exe on
#   Windows).
def _ff(home: Path, name: str = "ffmpeg") -> Path:
    return _mod().ffmpeg_program(home / "ffmpeg" / "bin", name)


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
                      connection="api_key", model="openai/gpt-4.1-mini",
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-grant-token")


# ------------------------------------------------------------------ manifest and lockfile


def test_its_manifest_pins_the_release_and_checks_every_program_it_starts():
    e = _entry()
    m = e.manifest
    assert (m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "96d3fd20ad86aaa037e3c337041e700ba3f2ac14", "v3.2.0", "Apache-2.0")
    assert_source(e)
    assert (m.kind, m.shelf, m.group) == ("own-client", "content", "video")
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.models.protocol == "openai-chat"
    # No host of its own (no voice service, no model download); the public web for a video
    # named by its address.
    assert m.network.hosts == () and m.network.web == "public" and m.network.search == "none"
    point = m.entry_points[0]
    assert {i.name for i in point.inputs} >= {"task", "media", "subtitles", "cookies"}
    data = {d.to: d for d in m.install.data}
    for model in ("Qwen3-ASR-0.6B", "Qwen3-ForcedAligner-0.6B"):
        assert data[f"models/{model}/model.safetensors"].size > 1_800_000_000
        assert f"/{model}/resolve/" in data[f"models/{model}/config.json"].url
    assert {"assets/kokoro-v1.0.int8.onnx", "assets/voices-v1.0.bin"} <= set(data)
    # The Kokoro files it dubs with are Kokoro's own pins (its v1.0 model and voices).
    kokoro = {d.to: d.sha256 for d in registry.get("kokoro-onnx").manifest.install.data}
    shared = {"assets/kokoro-v1.0.int8.onnx", "assets/voices-v1.0.bin"}
    assert all(data[k].sha256 == kokoro[k] for k in shared)
    assert {f"fonts/{n}" for n in _mod().CJK_FONTS} <= set(data)
    # FFmpeg: the PyPI wheel Haskap pins for its own FFmpeg, its build archive's two
    # programs, licence and source note, where VIDEOLINGO_FFMPEG_DIR points.
    # It is the release download for each platform (Linux x86-64 and arm64), its program.
    import yaml

    from harness.runtime import toolchains

    decl = yaml.safe_load((ROOT / toolchains.DECLARED).read_text(encoding="utf-8"))["ffmpeg"]
    assert m.install.method == "release" and m.install.program == "ffmpeg/bin/ffmpeg"
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "windows-x64"} \
        == set(m.platforms)
    for plat, pin in (("linux-x64", decl), ("linux-arm64", decl["aarch64"])):
        ff = m.install.release[plat]
        assert ff.url == pin["url"] and ff.url.startswith("https://files.pythonhosted.org/")
        assert (ff.sha256, ff.size) == (pin["sha256"], pin["size"])
        assert ff.member == decl["member"] and ff.to == "ffmpeg/bin"
        assert sorted(ff.only) == ["FFmpeg-GPL-3.0.txt", "SOURCE.txt", "ffmpeg", "ffprobe"]
    # On Windows the same wheel release's Windows build (the one HyperFrames pins there), its
    # program ffmpeg.exe.
    ff = m.install.release["windows-x64"]
    hyper = {d.url: d for d in registry.get("hyperframes").manifest.install.extra["windows-x64"]}
    assert ff.url.endswith("/portable_ffmpeg_full-0.5.0-py3-none-win_amd64.whl")
    assert (ff.sha256, ff.size) == (hyper[ff.url].sha256, hyper[ff.url].size)
    assert ff.member == decl["member"] and ff.to == "ffmpeg/bin"
    assert sorted(ff.only) == ["FFmpeg-GPL-3.0.txt", "SOURCE.txt", "ffmpeg.exe", "ffprobe.exe"]
    assert m.install.programs == {"windows-x64": "ffmpeg/bin/ffmpeg.exe"}
    assert "ffmpeg/bin" not in data


# On Linux arm64 Demucs' sphn, which publishes no aarch64 wheel, is built from its PyPI source
# at install: its crates are exactly the ones its Cargo.lock names, each by the checksum it
# records; Rust 1.99.1 is the same pin as Vale's; the build's settings are sphn's own release
# workflow's; and nothing of it is on x86-64, where its own wheel is in the lock.
def test_on_arm64_sphn_is_built_from_its_pinned_source():
    import re

    from harness.entries import py_source_build

    e = _entry()
    m = e.manifest.install
    env = m.environments["sphn"]
    assert env.platforms == ("linux-arm64",) and env.layered and env.build_path == ("rust/bin",)
    (sdist,) = py_source_build.read_builds(e.adapter_dir / env.builds)
    assert sdist.filename == "sphn-0.2.1.tar.gz"
    assert sdist.env["CARGO_HOME"] == "{install}/sphn-cargo"
    assert {k: sdist.env[k] for k in ("LIBOPUS_STATIC", "OPUS_STATIC", "LIBOPUS_NO_PKG",
                                      "OPUS_NO_PKG")} == dict.fromkeys(
        ("LIBOPUS_STATIC", "OPUS_STATIC", "LIBOPUS_NO_PKG", "OPUS_NO_PKG"), "1")
    arm = m.extra["linux-arm64"]
    (src,) = [d for d in arm if d.to == "sphn-src"]
    assert (src.url, src.sha256) == (sdist.url, sdist.sha256)
    crates = {re.search(r"/crates/[^/]+/(.+)\.crate$", d.url).group(1): d.sha256
              for d in arm if d.to == "sphn-vendor"}
    assert len(crates) == 134
    assert all(d.unpack == "tar.gz" and d.size > 0 for d in arm if d.to == "sphn-vendor")
    vale = {d.url: d.sha256 for d in registry.get("vale").manifest.install.extra["linux-arm64"]}
    rust = [d for d in arm if d.to == "rust"]
    assert len(rust) == 3 and all(vale[d.url] == d.sha256 for d in rust)
    (build,) = m.builds["linux-arm64"]
    assert build.source == "sphn-src"
    assert set(build.makes) == {"sphn-cargo/config.toml", "sphn-cargo/linker"}
    assert "linux-x64" not in m.builds and "linux-x64" not in m.extra
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    assert "sphn==0.2.1 ; platform_machine == 'x86_64'" in lock
    # On Windows sphn's own wheel for it, and PyTorch's CPU-only Windows builds.
    assert "sphn==0.2.1 ; sys_platform == 'win32'" in lock
    assert "torch-2.8.0%2Bcpu-cp312-cp312-win_amd64.whl ; sys_platform == 'win32'" in lock
    assert "torch-2.8.0%2Bcpu-cp312-cp312-manylinux_2_28_aarch64.whl" in lock


def test_its_lockfile_holds_only_open_pipelines_and_cpu_torch():
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    names = [ln.split("==")[0].split(" @ ")[0].replace("_", "-") for ln in lock.splitlines()
             if ln and not ln[0].isspace() and not ln.startswith("#")]
    assert "torch" in names and "download-r2.pytorch.org/whl/cpu/torch-2.8.0%2Bcpu" in lock
    assert not any(n.startswith("nvidia") for n in names)
    assert "qwen-asr" in names and "kokoro-onnx" in names and "spacy" in names
    # Its video-site download (yt-dlp with Deno and its challenge solver) and its page.
    assert {"yt-dlp", "deno", "yt-dlp-ejs", "streamlit", "streamlit-searchbox"} <= set(names)
    # Demucs, as its installer installs it by default.
    assert "demucs" in names
    # Its installer and WhisperX (which its installer leaves out too) are not installed.
    for gone in ("static-ffmpeg", "inquirerpy", "whisperx", "g2p-en"):
        assert gone not in names, gone
    pipelines = sorted(n for n in names if n.endswith(("-core-news-md", "-core-web-md")))
    assert len(pipelines) == 16
    assert "it-core-news-md" not in pipelines and "el-core-news-md" not in pipelines
    assert lock.count("--hash=sha256:") >= len(names)


# ------------------------------------------------------------------ task and config


# Its recognition model's size (its own default 1.7B an optional data set, fetched when asked),
# its subtitle and translation settings (config: key=value), its terminology table (terms:).
def test_its_model_size_settings_and_terms_come_from_the_task(tmp_path):
    m = _mod()
    got = m.parse_task("target: Spanish\nasr: 1.7B\nconfig: subtitle.max_length=60\n"
                       "config: subtitle.style.translation.font_size=20\nterms: mine.xlsx\n")
    assert got["asr"] == "1.7b" and got["terms"] == "mine.xlsx"
    assert got["config"] == {"subtitle.max_length": 60,
                             "subtitle.style.translation.font_size": 20}
    assert m.parse_task("target: Spanish\n")["asr"] == "0.6b"
    for bad in ("target: x\nasr: 3b\n", "target: x\nconfig: api.key=sk\n",
                "target: x\nconfig: model_dir=/\n", "target: x\nconfig: subtitle\n"):
        with pytest.raises(ValueError):
            m.parse_task(bad)
    e = registry.entries()["videolingo"]
    assert "asr-1.7b" in e.manifest.install.optional_data
    files = e.manifest.install.optional_data["asr-1.7b"].files
    assert {Path(f.to).parent.name for f in files} == {"Qwen3-ASR-1.7B"}
    assert all(len(f.sha256) == 64 and f.size for f in files)


def test_a_task_gives_its_settings_and_the_rest_is_its_style():
    got = _mod().parse_task("target: Spanish\ndub: yes\nsource: en\nKeep it informal.\n")
    assert got == {"target": "Spanish", "source": "en", "dub": True, "demucs": None,
                   "voice": "ef_dora", "tts": "kokoro", "mode": "", "tts_model": "", "recognition": "local",
                   "only": "", "url": "", "resolution": "", "style": "Keep it informal.",
                   "asr": "0.6b", "config": {}, "terms": "",
                   "noncommercial": False, "mai": "", "engine": "transformers"}
    # Its Edge voices: the target's own, or one named.
    got = _mod().parse_task("target: German\ndub: yes\ntts: edge\n")
    assert (got["tts"], got["voice"]) == ("edge", "de-DE-TanjaNeural")
    got = _mod().parse_task("target: Swahili\ndub: yes\ntts: edge_tts\n"
                            "voice: sw-KE-ZuriNeural\n")
    assert (got["tts"], got["voice"]) == ("edge", "sw-KE-ZuriNeural")
    got = _mod().parse_task("target: German\nurl: https://example.org/v?id=1\n"
                            "resolution: 720p\n")
    assert (got["url"], got["resolution"]) == ("https://example.org/v?id=1", "720")
    assert _mod().parse_task("only: transcribe\n")["only"] == "transcribe"
    assert _mod().parse_task("target: 简体中文\ndub: yes\n")["voice"] == "zf_xiaobei"


@pytest.mark.parametrize("text, why", [
    ("Translate this.", "no target"),
    ("target: Klingon\ndub: yes\n", "Kokoro does not read"),
    ("target: Spanish\nvoice: alloy\n", "not a Kokoro voice"),
    ("target: Spanish\nsource: English\n", "ISO code"),
    ("target: Spanish\ndub: maybe\n", "yes or no"),
    ("target: Spanish\nurl: file:///etc/passwd\n", "http or https"),
    ("target: Spanish\nurl: https://\n", "http or https"),
    ("target: Spanish\nresolution: 999\n", "resolution"),
    ("target: Spanish\ntts: azure\n", "tts: is kokoro"),
    ("target: Spanish\ntts: openai\nvoice: af_heart\n", "not an OpenAI voice"),
    ("target: Spanish\ntts: fish\nmode: preset\n", "needs the voice"),
    ("target: Spanish\ntts: fish\nvoice: anna\n", "Fish Audio voice's ID"),
    ("target: Spanish\ntts: f5tts\nvoice: anna\n", "video's own voice"),
    ("target: Spanish\ntts: edge\nmode: clone\n", "it has none"),
    ("target: Spanish\ntts: openai\ntts_model: s1\n", "tts_model"),
    ("target: Spanish\nrecognition: whisper\n", "recognition:"),
    ("target: Swahili\ndub: yes\ntts: edge\n", "name the Edge voice"),
    ("target: Spanish\ntts: edge\nvoice: ef_dora\n", "not an Edge voice"),
    ("target: Spanish\nengine: mlx\n", "engine: is transformers"),
    ("target: Spanish\nengine: audiocpp\nrecognition: elevenlabs\n", "recognition: local"),
])
def test_a_task_it_cannot_do_is_refused(text, why):
    with pytest.raises(ValueError, match=why):
        _mod().parse_task(text)


def test_its_config_points_its_model_at_the_proxy_and_its_voice_inside_the_jail(tmp_path):
    mod = _mod()
    ctx = _ctx(tmp_path, "target: French\ndub: yes\n")
    settings = mod.parse_task("target: French\ndub: yes\n")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "gpt-4.1-mini", settings,
                                         Path("/inst")))
    assert cfg["api"] == {"key": "hx-grant-token", "base_url": "http://127.0.0.1:8880/v1",
                          "model": "gpt-4.1-mini", "llm_support_json": False}
    assert cfg["tts_method"] == "openai_tts"
    assert cfg["openai_tts"] == {"api_key": "kokoro", "voice": "ff_siwis",
                                 "base_url": "http://127.0.0.1:8880/v1", "model": "kokoro"}
    assert (cfg["whisper"]["runtime"], cfg["whisper"]["backend"],
            cfg["whisper"]["qwen_model"]) == ("local", "qwen", "0.6b")
    # Its own default for separation before recognition (no), a task's demucs: over it.
    assert cfg["model_dir"] == str(Path("/inst/models")) and cfg["demucs"] is False
    on = {**settings, "demucs": True}
    assert yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", on,
                                          Path("/inst")))["demucs"] is True
    assert cfg["spacy_model_map"]["it"] is None and cfg["spacy_model_map"]["el"] is None
    assert cfg["spacy_model_map"]["en"] == "en_core_web_md"
    # No voice or speech-recognition service is given a key.
    for name in ("sf_fish_tts", "fish_audio", "sf_cosyvoice2"):
        assert cfg[name]["api_key"] == ""
    assert cfg["f5tts"]["302_api"] == "" and cfg["whisper"]["elevenlabs_api_key"] == ""
    assert "openlux" not in json.dumps(cfg) and "edge_tts" != cfg["tts_method"]
    # A download: at the height asked, with the person's cookies (the run's copy).
    settings = mod.parse_task("target: French\nurl: https://example.org/v\nresolution: best\n")
    settings["cookies"] = Path("/s/cookies.txt")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert cfg["ytb_resolution"] == "best"
    assert cfg["youtube"]["cookies_path"] == str(Path("/s/cookies.txt"))
    assert cfg["youtube"].get("proxy") is None
    # Its own default voice, Edge's, when asked.
    settings = mod.parse_task("target: German\ndub: yes\ntts: edge\n")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert (cfg["tts_method"], cfg["edge_tts"]) == ("edge_tts", {"voice": "de-DE-TanjaNeural"})
    # OpenAI's voices at Haskap's speech route, on the grant token.
    settings = mod.parse_task("target: German\ndub: yes\ntts: openai\nvoice: Nova\n")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert cfg["tts_method"] == "openai_tts"
    assert cfg["openai_tts"] == {"api_key": "hx-grant-token", "voice": "nova",
                                 "base_url": f"http://127.0.0.1:{broker.PROXY_PORT}",
                                 "model": "gpt-4o-mini-tts"}
    # A service on an account: its key only for the service picked.
    voice = "74c6aba5cbf94a15bbdc547ffce5cb38"
    settings = mod.parse_task(f"target: German\ndub: yes\ntts: fish\nvoice: {voice}\n"
                              "recognition: elevenlabs\n")
    assert settings["mode"] == "preset"
    settings["keys"] = {"FISH_AUDIO_API_KEY": "fk", "ELEVENLABS_API_KEY": "ek"}
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert cfg["tts_method"] == "fish_audio"
    assert (cfg["fish_audio"]["api_key"], cfg["fish_audio"]["mode"],
            cfg["fish_audio"]["voice_id"]) == ("fk", "preset", voice)
    assert (cfg["whisper"]["runtime"], cfg["whisper"]["elevenlabs_api_key"]) == ("elevenlabs",
                                                                                 "ek")
    assert cfg["sf_fish_tts"]["api_key"] == "" and cfg["f5tts"]["302_api"] == ""
    settings = mod.parse_task("target: German\ndub: yes\ntts: cosyvoice\nrecognition: mai\n")
    settings["keys"] = {"SILICONFLOW_API_KEY": "sk", "AZURE_SPEECH_KEY": "az",
                        "AZURE_SPEECH_REGION": "eastus"}
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert (cfg["tts_method"], cfg["sf_cosyvoice2"]["api_key"]) == ("sf_cosyvoice2", "sk")
    assert (cfg["whisper"]["runtime"], cfg["whisper"]["mai_provider"],
            cfg["whisper"]["mai_api_key"], cfg["whisper"]["mai_region"]) == (
        "mai", "azure", "az", "eastus")


def test_it_refuses_dubbing_audio_and_more_than_one_video(tmp_path):
    ctx = _ctx(tmp_path, "target: Spanish\ndub: yes\n")
    (tmp_path / "ws" / "a.mp4").write_bytes(b"x")
    (tmp_path / "ws" / "b.mp4").write_bytes(b"x")
    with pytest.raises(ValueError, match="exactly one"):
        _mod().RUNNER.prepare(ctx)
    (tmp_path / "ws" / "a.mp4").unlink()
    (tmp_path / "ws" / "b.mp4").rename(tmp_path / "ws" / "b.mp3")
    with pytest.raises(ValueError, match="dubbing needs a video"):
        _mod().RUNNER.prepare(ctx)


def test_a_service_on_an_account_not_connected_is_named(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    ctx = _ctx(tmp_path, "target: Spanish\ndub: yes\ntts: f5tts\n")
    (tmp_path / "ws" / "a.mp4").write_bytes(b"x")
    with pytest.raises(ValueError, match="needs your 302.ai account"):
        _mod().RUNNER.prepare(ctx)
    monkeypatch.setattr(accounts, "env_for", lambda m: {"AI302_API_KEY": "k", "OTHER": "x"})
    assert _mod().account_keys(ctx, _mod().parse_task("target: S\ndub: yes\ntts: f5tts\n")) \
        == {"AI302_API_KEY": "k"}
    # Not dubbing: its voice's account is not asked for.
    assert _mod().account_keys(ctx, _mod().parse_task("target: S\ntts: f5tts\n")) == {}


def test_its_page_needs_no_task_and_hides_its_own_plumbing(tmp_path, monkeypatch):
    from harness.entries import accounts

    mod = _mod()
    e = _entry()
    assert [p.id for p in e.manifest.entry_points] == ["subtitle-video", "app"]
    assert e.manifest.sandbox.preview is True
    # Its page's starting choices need no target; every connected account's key is given.
    assert mod.parse_task("", page=True)["target"] == ""
    monkeypatch.setattr(accounts, "env_for", lambda m: {"FISH_AUDIO_API_KEY": "fk",
                                                        "AZURE_SPEECH_KEY": "az", "X": "1"})
    settings = {**mod.parse_task("", page=True), "page": True}
    assert mod.account_keys(_ctx(tmp_path, ""), settings) == {
        "FISH_AUDIO_API_KEY": "fk", "AZURE_SPEECH_KEY": "az"}
    settings["keys"] = mod.account_keys(_ctx(tmp_path, ""), settings)
    cfg = yaml.safe_load(mod.config_yaml(e.source_dir, _ctx(tmp_path, ""), "m", settings,
                                         Path("/i")))
    assert (cfg["fish_audio"]["api_key"], cfg["whisper"]["mai_api_key"],
            cfg["whisper"]["runtime"]) == ("fk", "az", "local")


def test_a_url_and_media_together_or_cookies_without_a_url_are_refused(tmp_path):
    ctx = _ctx(tmp_path, "target: Spanish\nurl: https://example.org/v\n")
    (tmp_path / "a.mp4").write_bytes(b"x")
    ctx.inputs["media"] = tmp_path / "a.mp4"
    with pytest.raises(ValueError, match="not both"):
        _mod().RUNNER.prepare(ctx)
    ctx = _ctx(tmp_path, "target: Spanish\n")
    (tmp_path / "ws" / "a.mp4").write_bytes(b"x")
    (tmp_path / "c.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    ctx.inputs["cookies"] = tmp_path / "c.txt"
    with pytest.raises(ValueError, match="no url"):
        _mod().RUNNER.prepare(ctx)


# ------------------------------------------------------------------ the shim's pass-through


class FakeProxy(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeProxy.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                               "body": json.loads(body)})
        out = b'{"choices": [{"message": {"content": "hola"}}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_its_model_requests_pass_to_the_proxy_unchanged_and_nothing_else_does():
    import sys
    import urllib.error
    import urllib.request

    sys.path.insert(0, str(SHIM))
    try:
        import haskap_videolingo_run as shim
    finally:
        sys.path.remove(str(SHIM))

    class NoSpeech:
        def answer(self, method, path, body):
            return 404, "application/json", b'{"error": "not found"}'

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), FakeProxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    loop = ThreadingHTTPServer(("127.0.0.1", 0),
                               shim.handler(NoSpeech(), proxy.server_address[1]))
    threading.Thread(target=loop.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{loop.server_address[1]}"
    FakeProxy.seen = []
    try:
        req = urllib.request.Request(base + "/v1/chat/completions", method="POST",
                                     data=b'{"model": "m", "messages": []}',
                                     headers={"Authorization": "Bearer hx-grant-token",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert json.loads(r.read())["choices"][0]["message"]["content"] == "hola"
        for path in ("/v1/embeddings", "/chat/completions", "/v1/responses"):
            other = urllib.request.Request(base + path, method="POST", data=b"{}")
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(other, timeout=10)
    finally:
        loop.shutdown()
        proxy.shutdown()
    assert FakeProxy.seen == [{"path": "/chat/completions", "auth": "Bearer hx-grant-token",
                               "body": {"model": "m", "messages": []}}]


# ------------------------------------------------------------------ installed: Kokoro, the jail


def _speak(home: Path, request: dict) -> tuple[int, str, bytes]:
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import kokoro_speech as k; "
            "s = k.Speech(sys.argv[2], sys.argv[3], sys.argv[4]); "
            "st, ct, b = s.answer('POST', '/v1/audio/speech', sys.argv[5].encode()); "
            "sys.stdout.buffer.write(json.dumps([st, ct]).encode() + b'\\n' + b)")
    proc = subprocess.run(
        [str(install.venv_python(home / "venv")), "-I", "-c", code, str(INJAIL),
         str(home / "assets" / "kokoro-v1.0.int8.onnx"), str(home / "assets" / "voices-v1.0.bin"),
         str(_ff(home)), json.dumps(request)],
        capture_output=True, timeout=300, check=True)
    head, _, body = proc.stdout.partition(b"\n")
    status, ctype = json.loads(head)
    return status, ctype, body


@pytest.mark.skipif(_installed() is None, reason="VideoLingo is not installed")
def test_kokoro_answers_its_openai_tts_requests_on_this_computer():
    home = _installed()
    # As core/tts_backend/openai_tts.py asks: model, input, voice, response_format wav.
    status, ctype, wav = _speak(home, {"model": "kokoro", "voice": "ef_dora",
                                       "input": "Hola <break/> mundo.",
                                       "response_format": "wav"})
    assert (status, ctype) == (200, "audio/wav") and wav[:4] == b"RIFF" and len(wav) > 20_000
    status, ctype, mp3 = _speak(home, {"voice": "af_heart", "input": "Hello."})
    assert (status, ctype) == (200, "audio/mpeg") and len(mp3) > 1000
    status, _ctype, body = _speak(home, {"voice": "alloy", "input": "Hello."})
    assert status == 400 and b"no Kokoro voice" in body


class Checker:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


class NoModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []

    def do_POST(self):
        NoModel.seen.append(self.path)
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="VideoLingo is not installed here, or no sandbox")
@pytest.mark.parametrize("separate", [False, True], ids=["as-is", "demucs"])
def test_it_recognises_a_spoken_clip_offline_in_its_jail(tmp_path, separate):
    from harness.runtime import execve_guard

    home = _installed()
    ws = tmp_path / "ws"
    ws.mkdir()
    status, _ctype, wav = _speak(home, {"voice": "af_heart", "input": SPOKEN,
                                        "response_format": "wav"})
    assert status == 200
    (tmp_path / "speech.wav").write_bytes(wav)
    subprocess.run([str(_ff(home)), "-loglevel", "error", "-y", "-f",
                    "lavfi", "-i", "color=c=0x4b3b8f:s=320x180:r=10",
                    "-i", str(tmp_path / "speech.wav"), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(ws / "haskap.mp4")], check=True)
    # With demucs: yes, its voice separated first (Demucs on its pinned weights, offline).
    outcome = _run_in_jail(tmp_path, ws, "only: transcribe\nsource: en\n"
                           + ("demucs: yes\n" if separate else ""))
    assert outcome.status == "completed", outcome.detail
    if separate:
        assert any("vocal" in st.lower() or "demucs" in st.lower() for st in json.loads(
            (tmp_path / "out" / "videolingo.json").read_text(encoding="utf-8"))["steps"]) or list(
            (tmp_path / "scratch" / "videolingo" / "output" / "audio").glob("*vocal*"))
    src = (tmp_path / "out" / "src.srt").read_text(encoding="utf-8").lower()
    assert "haskap" in src.replace(" ", "") or "honeysuckle" in src, src
    assert "winters" in src, src
    summary = json.loads((tmp_path / "out" / "videolingo.json").read_text(encoding="utf-8"))
    assert summary["state"] == "completed" and summary["speech"] == []
    # Recognised on this computer: no model was asked anything.
    assert NoModel.seen == []
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert rows and all(r["decision"] == "allow" for r in rows), rows
    ffmpegs = {r["program"] for r in rows if Path(r["program"]).stem in ("ffmpeg", "ffprobe")}
    assert ffmpegs and all(p.startswith((str(home.resolve()), str(home)))
                           for p in ffmpegs), ffmpegs
    assert sorted((tmp_path / "ws").iterdir()) == [ws / "haskap.mp4"]


# Online, with the live tests only (HASKAP_LIVE_PROVIDER_TESTS=1: no test egress guard): a
# video named by its address, downloaded in its jail by its pinned yt-dlp (YouTube's
# challenge answered by its Deno), then recognised offline; the video and its thumbnail kept.
@pytest.mark.skipif(not _ready() or os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="VideoLingo is not installed here, or not the live tests")
def test_it_downloads_a_video_by_its_address_and_recognises_it(tmp_path):
    from harness.runtime import execve_guard

    ws = tmp_path / "ws"
    ws.mkdir()
    outcome = _run_in_jail(tmp_path, ws, "only: transcribe\nsource: en\nresolution: 360\n"
                                         "url: https://www.youtube.com/watch?v=jNQXAC9IVRw\n")
    assert outcome.status == "completed", outcome.detail
    assert "elephants" in (tmp_path / "out" / "src.srt").read_text(encoding="utf-8").lower()
    summary = json.loads((tmp_path / "out" / "videolingo.json").read_text(encoding="utf-8"))
    assert summary["downloaded"] == "Me at the zoo.mp4"
    assert {"Me at the zoo.mp4", "Me at the zoo.jpg"} <= set(summary["files"])
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert "deno" in {Path(r["program"]).name for r in rows}
    assert all(r["decision"] == "allow" for r in rows), rows
    seen = [json.loads(ln) for ln in (tmp_path / "hosts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(r["target"].startswith("www.youtube.com ") and r["allowed"] for r in seen)
    # ONNX Runtime's telemetry is off (ORT_DISABLE_TELEMETRY, set for every entry's jail).
    assert not any("events.data.microsoft.com" in r["target"] for r in seen), seen


# Its own page (the app entry point), in its real jail: served on its port through the preview
# bridge, its voice server's port neither listed nor served; what it has made kept as it runs,
# so a stopped run keeps it.
@pytest.mark.skipif(not _ready(), reason="VideoLingo is not installed here, or no sandbox")
def test_its_page_is_served_in_its_jail_until_stopped(tmp_path):
    import time

    from tests.support import preview_run

    with preview_run.serving(ENTRY, "app", tmp_path, "tts: edge\n", 8501) as page:
        # Only its page: not its voice server, nor Haskap's own forwarders.
        assert page.ports == [8501], page.ports
        got = page.get(8501, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"<title>" in got, got[:200]
        assert page.get(8501, "/_stcore/health").endswith(b"ok")
        assert page.get(8880, "/") == b""
        deadline = time.monotonic() + 30
        while not (tmp_path / "out" / "videolingo.json").is_file() \
                and time.monotonic() < deadline:
            time.sleep(0.5)
    assert page.outcome.status == "stopped", page.outcome.detail
    summary = json.loads((tmp_path / "out" / "videolingo.json").read_text(encoding="utf-8"))
    assert summary["stage"] == "page"
    # (Its settings hold the run's key: gone with the run.)
    assert (tmp_path / "scratch" / "videolingo").is_dir() and not (tmp_path / "scratch" / "videolingo" / "config.yaml").exists()


# Returns: The outcome of its subtitle-video entry point run in its real jail on ``ws`` with
#   ``text`` as its task, at a model that answers nothing (NoModel).
def _run_in_jail(tmp_path: Path, ws: Path, text: str):
    from harness.runtime import proxy

    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    NoModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), NoModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxv-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "subtitle-video", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome


# spaCy's Italian and Greek pipelines (CC BY-NC-SA 3.0) are used only when the task says its
# work is non-commercial: then each is an optional set pinned by sha256, its wheel unpacked
# into the run's folder and loaded by spaCy as upstream loads it; otherwise those languages are
# split by punctuation.
def test_its_non_commercial_pipelines_only_when_the_work_is(tmp_path):
    import zipfile

    mod = _mod()
    m = _entry().manifest
    for lang, name in mod.SPACY_SETS.items():
        (f,) = m.install.optional_data[name].files
        assert f.url.endswith(f"{lang}_core_news_md-3.8.0-py3-none-any.whl") and f.size
    plain = mod.parse_task("target: English\nsource: it\n")
    assert plain["noncommercial"] is False
    yes = mod.parse_task("target: English\nsource: it\nnon-commercial: yes\n")
    assert yes["noncommercial"] is True
    with pytest.raises(ValueError, match="yes or no"):
        mod.parse_task("target: English\nnon-commercial: maybe\n")
    ctx = _ctx(tmp_path, "target: English\n")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m",
                                         {**yes, "pipelines": ("it",)}, Path("/inst")))
    assert cfg["spacy_model_map"]["it"] == "it_core_news_md"
    assert cfg["spacy_model_map"]["el"] is None
    # A wheel is unpacked inside its folder; one naming a path outside is refused.
    good = tmp_path / "good.whl"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("it_core_news_md/__init__.py", "")
    mod.unpack_wheel(good, tmp_path / "out")
    assert (tmp_path / "out" / "it_core_news_md" / "__init__.py").is_file()
    bad = tmp_path / "bad.whl"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../escape.py", "")
    with pytest.raises(ValueError, match="outside"):
        mod.unpack_wheel(bad, tmp_path / "out2")


# GPT-SoVITS (tts: gpt_sovits) is the person's own server on this computer, where VideoLingo's
# code names it: its character and reference mode from the task, its port one the manifest
# names (network.local_ports), reached through the run's way out only when the task picks it.
def test_gpt_sovits_is_the_persons_own_server_on_its_port(tmp_path):
    mod = _mod()
    assert _entry().manifest.network.local_ports == (mod.SOVITS_PORT,) == (9880,)
    settings = mod.parse_task("target: English\ndub: yes\ntts: gpt_sovits\nvoice: Huanyuv2\n"
                              "mode: 2\n")
    assert (settings["tts"], settings["mode"]) == ("gpt_sovits", "2")
    with pytest.raises(ValueError):
        mod.parse_task("target: English\ndub: yes\ntts: gpt_sovits\nmode: 1\n")
    ctx = _ctx(tmp_path, "target: English\n")
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/inst")))
    assert cfg["tts_method"] == "gpt_sovits"
    assert cfg["gpt_sovits"] == {"character": "Huanyuv2", "refer_mode": 2}


# Its optional audio.cpp engine (engine: audiocpp, its whisper.qwen_engine): the person's own
# audio.cpp server at the address their audio-cpp account gives (whisper.audiocpp_url), its
# host and port reached through the run's way out (network.account_ports); refused, naming the
# account, when none is connected, or for an address its client cannot use. With it, asr: 1.7b
# is the server's model id and nothing is fetched.
def test_its_audiocpp_engine_is_the_persons_own_server(tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    mod = _mod()
    m = _entry().manifest
    assert m.network.account_ports == {"AUDIOCPP_URL": (8080,)}
    assert "audio-cpp" in m.accounts and m.account_use["audio-cpp"].why
    assert [f.env for f in accounts.ACCOUNTS["audio-cpp"].fields] == ["AUDIOCPP_URL"]
    settings = mod.parse_task("only: transcribe\nengine: audiocpp\nasr: 1.7b\n")
    assert settings["engine"] == "audiocpp"
    ctx = _ctx(tmp_path, "only: transcribe\nengine: audiocpp\n")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    with pytest.raises(ValueError, match="audio.cpp server"):
        mod.account_keys(ctx, settings)
    for bad in ("ftp://127.0.0.1:8080", "http://me:pw@127.0.0.1:8080", "http://:8080",
                "http://127.0.0.1:99999"):
        monkeypatch.setattr(accounts, "env_for", lambda _m, b=bad: {"AUDIOCPP_URL": b})
        with pytest.raises(ValueError, match="not one VideoLingo can use"):
            mod.account_keys(ctx, settings)
    monkeypatch.setattr(accounts, "env_for",
                        lambda _m: {"AUDIOCPP_URL": "http://localhost:8081/"})
    settings["keys"] = mod.account_keys(ctx, settings)
    assert settings["keys"] == {"AUDIOCPP_URL": "http://localhost:8081"}
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", settings, Path("/i")))
    assert (cfg["whisper"]["qwen_engine"], cfg["whisper"]["audiocpp_url"],
            cfg["whisper"]["qwen_model"]) == ("audiocpp", "http://localhost:8081", "1.7b")
    # Its host on its port, on this computer's loopback: listened for in the jail.
    assert entry_run.account_services(m) == {"127.0.0.1": (8081,)}
    assert entry_run.service_request(entry_run.account_services(m), None) == {
        "target_forward": [["127.0.0.1", 8081]]}
    # Without engine: audiocpp its local engine is Transformers on the pinned weights.
    plain = mod.parse_task("only: transcribe\n")
    plain["keys"] = mod.account_keys(ctx, plain)
    assert plain["keys"] == {}
    cfg = yaml.safe_load(mod.config_yaml(_entry().source_dir, ctx, "m", plain, Path("/i")))
    assert cfg["whisper"]["qwen_engine"] == "transformers"


# A stand-in for the person's audio.cpp server (audiocpp_server's generic task route, as
# VideoLingo's _audiocpp posts to it: POST /v1/tasks/run {"model", "request"}): Qwen3-ASR's
# model answers each window with its text, Qwen3-ForcedAligner's spreads the words it is given
# over the clip's samples; each request (its model, its fields and the clip's samples) kept.
class AudioCpp(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        import base64
        import io
        import wave

        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        request = body["request"]
        with wave.open(io.BytesIO(base64.b64decode(request["audio_base64"]))) as w:
            frames, rate = w.getnframes(), w.getframerate()
        AudioCpp.seen.append({"path": self.path, "model": body["model"], "rate": rate,
                              "frames": frames, **{k: v for k, v in request.items()
                                                   if k != "audio_base64"}})
        if "text" in request:
            words = [w.strip(".,") for w in request["text"].split() if w.strip(".,")]
            step = frames / max(len(words), 1)
            out = {"words": [{"word": w, "start_sample": int(i * step),
                              "end_sample": int((i + 1) * step)} for i, w in enumerate(words)]}
        else:
            out = {"text": SPOKEN, "language": "English"}
        reply = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *a):
        pass


# Its audio.cpp engine in its real jail: a spoken clip's windows sent to the person's audio.cpp
# server (the stand-in, on this computer's loopback at the address their account gives, reached
# through the run's way out and listened for in the jail), its words timed by the server's
# aligner, and its source subtitles written from what the server recognised; no model of the
# run's asked, none of the pinned weights loaded.
@pytest.mark.skipif(not _ready(), reason="VideoLingo is not installed here, or no sandbox")
def test_its_audiocpp_engine_recognises_a_clip_on_the_persons_server_in_its_jail(
        tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.runtime import execve_guard

    home = _installed()
    ws = tmp_path / "ws"
    ws.mkdir()
    status, _ctype, wav = _speak(home, {"voice": "af_heart", "input": SPOKEN,
                                        "response_format": "wav"})
    assert status == 200
    (tmp_path / "speech.wav").write_bytes(wav)
    subprocess.run([str(_ff(home)), "-loglevel", "error", "-y", "-f",
                    "lavfi", "-i", "color=c=0x4b3b8f:s=320x180:r=10",
                    "-i", str(tmp_path / "speech.wav"), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(ws / "haskap.mp4")], check=True)
    AudioCpp.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), AudioCpp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://localhost:{server.server_address[1]}"
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"AUDIOCPP_URL": url})
    try:
        outcome = _run_in_jail(tmp_path, ws, "only: transcribe\nsource: en\nengine: audiocpp\n")
    finally:
        server.shutdown()
    assert outcome.status == "completed", outcome.detail
    src = (tmp_path / "out" / "src.srt").read_text(encoding="utf-8").lower()
    assert "honeysuckle" in src and "winters" in src, src
    asr = [r for r in AudioCpp.seen if r["model"] == "Qwen3-ASR-0.6B"]
    aligned = [r for r in AudioCpp.seen if r["model"] == "Qwen3-ForcedAligner-0.6B"]
    assert asr and aligned and len(asr) + len(aligned) == len(AudioCpp.seen), AudioCpp.seen
    assert all(r["path"] == "/v1/tasks/run" and r["rate"] == 16000 and r["frames"] > 16000
               for r in AudioCpp.seen)
    # VideoLingo windows the audio itself, so audio.cpp is told not to chunk it again.
    assert all(r["audio_chunk_mode"] == "none" and r["language"] == "English" for r in asr)
    assert all("haskap" in r["text"].lower() for r in aligned)
    assert NoModel.seen == []
    summary = json.loads((tmp_path / "out" / "videolingo.json").read_text(encoding="utf-8"))
    assert summary["state"] == "completed"
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert rows and all(r["decision"] == "allow" for r in rows), rows
