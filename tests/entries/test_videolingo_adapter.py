# tests/entries/test_videolingo_adapter.py
# Purpose: Checks the VideoLingo entry ("Subtitle, translate and dub a video"): its manifest
#   (pinned v3.2.0, Apache-2.0, every program it starts checked at the kernel, no host of its
#   own), its lockfile (wheels by hash, PyTorch's CPU builds, spaCy's open pipelines only),
#   its pinned speech-recognition weights, Kokoro files, fonts and FFmpeg; the task's
#   settings; the config.yaml it is given (its model at the proxy, its dubbing voice the
#   loopback Kokoro server, no voice service's key, models only from its installation); the
#   shim's pass-through of its model requests to the proxy (only /v1/chat/completions, with
#   the grant token); and, where it is installed, Kokoro's OpenAI-compatible speech server
#   answering as VideoLingo's openai_tts asks, and the real jail recognising a spoken clip
#   offline into its source subtitles, every program it starts checked at the kernel.
# Used by: pytest (scripts/run_tests.py collects it). Live (the whole pipeline with dubbing):
#   scripts/live_entry.py videolingo claude-code/<model> subtitle-video.

from __future__ import annotations

import json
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
    assert e.source_refusal() == ""
    assert (m.kind, m.shelf, m.group) == ("own-client", "content", "video")
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.models.protocol == "openai-chat"
    # No host of its own: no voice service, no video site, no model download.
    assert m.network.hosts == () and m.network.web == "none" and m.network.search == "none"
    data = {d.to: d for d in m.install.data}
    for model in ("Qwen3-ASR-0.6B", "Qwen3-ForcedAligner-0.6B"):
        assert data[f"models/{model}/model.safetensors"].size > 1_800_000_000
        assert f"/{model}/resolve/" in data[f"models/{model}/config.json"].url
    assert {"assets/kokoro-v1.0.int8.onnx", "assets/voices-v1.0.bin"} <= set(data)
    kokoro = {d.to: d.sha256 for d in registry.get("kokoro-onnx").manifest.install.data}
    assert all(data[k].sha256 == v for k, v in kokoro.items())
    assert {f"fonts/{n}" for n in _mod().CJK_FONTS} <= set(data)
    # FFmpeg: the PyPI wheel Haskap pins for its own FFmpeg, its build archive's two
    # programs, licence and source note, where VIDEOLINGO_FFMPEG_DIR points.
    from harness.runtime import toolchains

    ff = data["ffmpeg/bin"]
    assert ff.url.startswith("https://files.pythonhosted.org/")
    assert (ff.sha256, ff.size) == (toolchains.declared()["ffmpeg"]["sha256"],
                                    toolchains.declared()["ffmpeg"]["size"])
    assert ff.member == toolchains.declared()["ffmpeg"]["member"]
    assert sorted(ff.only) == ["FFmpeg-GPL-3.0.txt", "SOURCE.txt", "ffmpeg", "ffprobe"]


def test_its_lockfile_holds_only_open_pipelines_and_cpu_torch():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    names = [ln.split("==")[0].split(" @ ")[0].replace("_", "-") for ln in lock.splitlines()
             if ln and not ln[0].isspace() and not ln.startswith("#")]
    assert "torch" in names and "download-r2.pytorch.org/whl/cpu/torch-2.8.0%2Bcpu" in lock
    assert not any(n.startswith("nvidia") for n in names)
    assert "qwen-asr" in names and "kokoro-onnx" in names and "spacy" in names
    # Its Streamlit page, installer, video-site download and Demucs are not installed.
    for gone in ("streamlit", "yt-dlp", "static-ffmpeg", "inquirerpy", "demucs", "whisperx",
                 "g2p-en"):
        assert gone not in names, gone
    pipelines = sorted(n for n in names if n.endswith(("-core-news-md", "-core-web-md")))
    assert len(pipelines) == 16
    assert "it-core-news-md" not in pipelines and "el-core-news-md" not in pipelines
    assert lock.count("--hash=sha256:") >= len(names)


# ------------------------------------------------------------------ task and config


def test_a_task_gives_its_settings_and_the_rest_is_its_style():
    got = _mod().parse_task("target: Spanish\ndub: yes\nsource: en\nKeep it informal.\n")
    assert got == {"target": "Spanish", "source": "en", "dub": True, "voice": "ef_dora",
                   "only": "", "style": "Keep it informal."}
    assert _mod().parse_task("only: transcribe\n")["only"] == "transcribe"
    assert _mod().parse_task("target: 简体中文\ndub: yes\n")["voice"] == "zf_xiaobei"


@pytest.mark.parametrize("text, why", [
    ("Translate this.", "no target"),
    ("target: Klingon\ndub: yes\n", "Kokoro does not read"),
    ("target: Spanish\nvoice: alloy\n", "not a Kokoro voice"),
    ("target: Spanish\nsource: English\n", "ISO code"),
    ("target: Spanish\ndub: maybe\n", "yes or no"),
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
    assert cfg["model_dir"] == "/inst/models" and cfg["demucs"] is False
    assert cfg["spacy_model_map"]["it"] is None and cfg["spacy_model_map"]["el"] is None
    assert cfg["spacy_model_map"]["en"] == "en_core_web_md"
    # No voice or speech-recognition service is given a key.
    for name in ("sf_fish_tts", "fish_audio", "sf_cosyvoice2"):
        assert cfg[name]["api_key"] == ""
    assert cfg["f5tts"]["302_api"] == "" and cfg["whisper"]["elevenlabs_api_key"] == ""
    assert "openlux" not in json.dumps(cfg) and "edge_tts" != cfg["tts_method"]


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
        [str(home / "venv" / "bin" / "python"), "-I", "-c", code, str(INJAIL),
         str(home / "assets" / "kokoro-v1.0.int8.onnx"), str(home / "assets" / "voices-v1.0.bin"),
         str(home / "ffmpeg" / "bin" / "ffmpeg"), json.dumps(request)],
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
def test_it_recognises_a_spoken_clip_offline_in_its_jail(tmp_path):
    from harness.runtime import execve_guard, proxy

    home = _installed()
    ws = tmp_path / "ws"
    ws.mkdir()
    status, _ctype, wav = _speak(home, {"voice": "af_heart", "input": SPOKEN,
                                        "response_format": "wav"})
    assert status == 200
    (tmp_path / "speech.wav").write_bytes(wav)
    subprocess.run([str(home / "ffmpeg" / "bin" / "ffmpeg"), "-loglevel", "error", "-y", "-f",
                    "lavfi", "-i", "color=c=0x4b3b8f:s=320x180:r=10",
                    "-i", str(tmp_path / "speech.wav"), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(ws / "haskap.mp4")], check=True)
    task = tmp_path / "task.md"
    task.write_text("only: transcribe\nsource: en\n")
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
    assert outcome.status == "completed", outcome.detail
    src = (tmp_path / "out" / "src.srt").read_text().lower()
    assert "haskap" in src.replace(" ", "") or "honeysuckle" in src, src
    assert "winters" in src, src
    summary = json.loads((tmp_path / "out" / "videolingo.json").read_text())
    assert summary["state"] == "completed" and summary["speech"] == []
    # Recognised on this computer: no model was asked anything.
    assert NoModel.seen == []
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert rows and all(r["decision"] == "allow" for r in rows), rows
    ffmpegs = {r["program"] for r in rows if Path(r["program"]).name in ("ffmpeg", "ffprobe")}
    assert ffmpegs and all(p.startswith(str(home.resolve())) or p.startswith(str(home))
                           for p in ffmpegs), ffmpegs
    assert sorted((tmp_path / "ws").iterdir()) == [ws / "haskap.mp4"]
