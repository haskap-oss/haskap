# tests/entries/test_moneyprinter_turbo_adapter.py
# Purpose: Runs the real, pinned MoneyPrinterTurbo through its adapter in its own bubblewrap
#   jail, every program it starts checked at the kernel, against a scripted model reached
#   only through Haskap's relay with the run's grant token: from a topic and two images made
#   here it writes a narrated, subtitled MP4 (kind video) into its outputs folder, leaving
#   the workspace as it was, its voice Kokoro on the CPU
#   (served inside the jail at its documented [kokoro] address), its footage the images
#   (never stock footage); where Haskap's local Whisper is installed, the video's sound is
#   transcribed back and must be the script. Also checks its manifest, its partial upstream
#   copy (no non-free fonts), its lockfile (only what its command line uses; Kokoro's wheel
#   is catalog_upstream/kokoro-onnx byte for byte), the task's settings, its config.toml and refusals.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (`harness entries install moneyprinter-turbo`, which fetches its
#   pinned Kokoro files too) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared import pinned_files
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import risk_checker

ENTRY = "moneyprinter-turbo"
SCRIPT = "The haskap berry ripens two weeks before strawberries."


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _runner():
    return entry_run.load_runner(_entry())


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    where = install.installed(e) if e is not None else None
    return where is not None and not _files_problem(where) and _bwrap_works()


# Returns: Why its pinned Kokoro files cannot be used from ``where`` ("" when they can).
def _files_problem(where: Path) -> str:
    return pinned_files.problem(_entry(), where, kokoro.MODEL, kokoro.VOICES)


# The scripted model: every chat completion is answered with SCRIPT; each request is kept.
class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        ScriptedModel.seen.append({"path": self.path, "body": body,
                                   "auth": self.headers.get("Authorization", "")})
        out = json.dumps({
            "id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": SCRIPT}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *a):
        pass


class Checker:
    # The run's safety check: allows what it is asked; its run folder holds the exec record.
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Writes two plain images (720x1280 portraits; it skips images under 480x480) into
# ``folder``.
def make_images(folder: Path) -> None:
    import struct
    import zlib

    folder.mkdir(parents=True, exist_ok=True)
    for n, rgb in enumerate(((200, 40, 60), (40, 90, 200))):
        w, h = 720, 1280
        raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

        def chunk(kind: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0,
                                                                 0, 0))
               + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
        (folder / f"{n}.png").write_bytes(png)


def _ctx(tmp_path: Path, text: str, materials: Path | None = None,
         install_dir: Path | None = None) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    inputs = {"task": task, **({"materials": materials} if materials else {})}
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install_dir or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model="openai/gpt-4.1-mini", proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_routes_its_model_and_checks_every_program_it_starts():
    e = _entry()
    assert e is not None, "moneyprinter-turbo is not listed in adapters/index.yaml"
    m = e.manifest
    assert m.models.protocol == "openai-chat"
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.network.hosts == () and m.network.search == "none"
    assert m.install.source_use == "path"
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection


# Only what its command line runs is imported, with its licence and its free fonts.
def test_its_upstream_copy_is_the_pinned_commit_unchanged_and_partial():
    e = _entry()
    assert e.source_refusal() == ""
    src = e.source_dir
    assert (src / "LICENSE").read_text().startswith("MIT License")
    assert (src / "cli.py").is_file() and (src / "app" / "services" / "voice.py").is_file()
    assert 'version = "1.3.10"' in (src / "pyproject.toml").read_text()
    fonts = sorted(p.name for p in (src / "resource" / "fonts").iterdir())
    assert fonts == ["BeVietnamPro-Bold.ttf", "BeVietnamPro-Medium.ttf"]
    # Its background songs are kept (its music); its WebUI is not.
    songs = sorted(p.name for p in (src / "resource" / "songs").iterdir())
    assert len(songs) >= 10 and all(s.endswith(".mp3") for s in songs)
    assert not (src / "webui").exists()
    record = json.loads((src / ".haskap-upstream.json").read_text())
    assert "app" in record["paths"] and "cli.py" in record["paths"]


def test_its_lockfile_is_only_what_its_command_line_uses_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].strip().lower() for ln in pins}
    assert not names & {"torch", "streamlit", "fastapi", "uvicorn", "faster-whisper", "av",
                        "azure-cognitiveservices-speech", "dashscope", "google-genai",
                        "litellm", "onnxruntime-gpu"}
    assert {"moviepy", "imageio-ffmpeg", "openai", "edge-tts", "kokoro-onnx",
            "onnxruntime", "espeakng-loader"} <= names
    assert "imageio-ffmpeg==0.6.0" in lock and "moviepy==2.2.1" in lock
    assert all("==" in ln and ln.rstrip().endswith("\\") for ln in pins)


# The kokoro-onnx it runs is the project's release wheel of the commit catalog_upstream/kokoro-onnx
# holds: every module in the installed wheel is that source, byte for byte.
def test_its_kokoro_wheel_is_the_pinned_kokoro_source():
    e = _entry()
    where = install.installed(e)
    if where is None:
        pytest.skip("moneyprinter-turbo is not installed here")
    site = next((where / "venv" / "lib").glob("python3*/site-packages"))
    installed = {p.relative_to(site / "kokoro_onnx").as_posix(): p.read_bytes()
                 for p in (site / "kokoro_onnx").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts}
    source = registry.entries()["kokoro-onnx"].source_dir / "src" / "kokoro_onnx"
    pinned = {p.relative_to(source).as_posix(): p.read_bytes()
              for p in source.rglob("*") if p.is_file()}
    assert installed == pinned


# ------------------------------------------------------------------ task, config, refusals

def test_a_task_names_its_topic_after_its_settings():
    from adapters.moneyprinter_turbo_adapter import runner as mod

    topic, s = mod.parse_task("aspect: 16:9\nvoice: am_michael\nprompt: one sentence\n\n"
                              "Why haskap\nberries are blue\n")
    assert topic == "Why haskap berries are blue"
    assert s == {"aspect": "16:9", "voice": "am_michael", "prompt": "one sentence",
                 "language": "en-US", "footage": "local", "post": "", "music": "random"}
    _t, s = mod.parse_task("footage: Pexels\npost: tiktok, youtube, tiktok\nX")
    assert (s["footage"], s["post"]) == ("pexels", "tiktok,youtube")
    assert mod.parse_task("language: fr-fr\nLes baies")[1]["voice"] == "ff_siwis"
    for bad, why in (("aspect: 4:3\nX", "aspect"), ("language: de-DE\nX", "language"),
                     ("voice: Heart\nX", "not a Kokoro voice"), ("voice: af_heart\n", "topic"),
                     ("footage: getty\nX", "footage"), ("post: myspace\nX", "post"),
                     ("music: ../x.mp3\nX", "music"), ("music: song.exe\nX", "music")):
        with pytest.raises(ValueError, match=why):
            mod.parse_task(bad)


# Its background music: one of its own songs at random, none, or the one named.
def test_its_music_is_one_of_its_own_songs():
    from adapters.moneyprinter_turbo_adapter import runner as mod

    songs = _entry().source_dir / "resource" / "songs"
    assert mod.music_args(mod.parse_task("X")[1]["music"], songs) == ["--bgm-type", "random"]
    assert mod.music_args("none", songs) == ["--bgm-type", "none"]
    assert mod.music_args("output003.mp3", songs) == ["--bgm-type", "custom", "--bgm-file",
                                                      "output003.mp3"]
    with pytest.raises(ValueError, match="not one of its songs"):
        mod.music_args("output999.mp3", songs)


def test_it_refuses_without_materials_rather_than_download_stock_footage(tmp_path):
    ctx = _ctx(tmp_path, "The haskap berry")
    with pytest.raises(ValueError, match="no image or clip.*stock footage is not"):
        _runner().prepare(ctx)


# Stock footage and posting use the person's own accounts (harness.entries.accounts): without
# them connected the run says what to connect; with them, its config.toml carries their keys
# and the cross-posting settings (and only its config.toml, never its environment).
def test_stock_footage_and_posting_use_the_persons_own_accounts(tmp_path, monkeypatch):
    from harness.entries import accounts

    for text, why in (("footage: pexels\nThe haskap berry", "Pexels account"),
                      ("post: tiktok\nThe haskap berry", "Upload-Post account")):
        with pytest.raises(ValueError, match=why):
            _runner().prepare(_ctx(tmp_path, text))
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "PEXELS_API_KEY": "px-key", "UPLOAD_POST_API_KEY": "up-key",
        "UPLOAD_POST_USERNAME": "me"})
    from adapters.moneyprinter_turbo_adapter import runner as mod

    _t, settings = mod.parse_task("footage: pexels\npost: tiktok, youtube\nX")
    cfg = mod.config_toml(_ctx(tmp_path, "X"), "m", Path("/ff"), settings,
                          accounts.env_for(None))
    for line in ('video_source = "pexels"', 'pexels_api_keys = ["px-key"]',
                 "upload_post_enabled = true", 'upload_post_api_key = "up-key"',
                 'upload_post_username = "me"', 'upload_post_platforms = ["tiktok", "youtube"]',
                 "upload_post_auto_upload = true"):
        assert line in cfg, line
    m = registry.load_one("moneyprinter-turbo").manifest
    assert m.accounts == ("pexels", "pixabay", "upload-post") and m.risk.tier == "R3"
    assert m.network.web == "public"


def test_its_config_points_its_model_at_the_proxy_and_its_voice_inside_the_jail(tmp_path):
    e = _entry()
    where = install.installed(e)
    if where is None or _files_problem(where):
        pytest.skip("moneyprinter-turbo is not installed here")
    mats = tmp_path / "mats"
    make_images(mats)
    ctx = _ctx(tmp_path, "The haskap berry", mats, where)
    plan = _runner().prepare(ctx)
    import tomllib

    cfg = tomllib.loads((ctx.scratch / "mpt-home" / "config.toml").read_text())
    assert cfg["app"]["llm_provider"] == "openai"
    assert cfg["app"]["openai_api_key"] == "hx-grant-token"
    assert cfg["app"]["openai_base_url"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert cfg["app"]["openai_model_name"] == "gpt-4.1-mini"
    assert cfg["app"]["video_source"] == "local"
    assert cfg["app"]["ffmpeg_path"] == plan.env["IMAGEIO_FFMPEG_EXE"]
    assert "/imageio_ffmpeg/binaries/ffmpeg-" in cfg["app"]["ffmpeg_path"]
    assert cfg["kokoro"]["base_url"] == "http://127.0.0.1:8880/v1"
    argv = list(plan.argv)
    assert argv[argv.index("--video-source") + 1] == "local"
    assert argv[argv.index("--voice-name") + 1] == "kokoro:af_heart"
    # Its own songs, one at random, as it does by default.
    assert argv[argv.index("--bgm-type") + 1] == "random"
    assert plan.env["MPT_HOME"] == str(ctx.scratch / "mpt-home")
    # No key in its environment; the grant token is only in its config.
    assert "hx-grant-token" not in json.dumps(plan.env)
    assert mats in plan.ro and ctx.workspace in plan.ro
    assert plan.rw == (ctx.outputs_dir, ctx.scratch)


# ------------------------------------------------------------------ real jailed run

def _extract_wav(installed: Path, video: Path, wav: Path) -> None:
    ffmpeg = next((installed / "venv" / "lib").glob(
        "python3*/site-packages/imageio_ffmpeg/binaries/ffmpeg-*"))
    subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(video),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                   check=True, timeout=120)


@pytest.mark.skipif(not _ready(), reason="MoneyPrinterTurbo is not installed here, or no "
                                         "sandbox")
def test_it_makes_a_narrated_video_from_the_images_in_its_jail(tmp_path):
    from harness.runtime import proxy

    mats = tmp_path / "mats"
    make_images(mats)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("prompt: one sentence\nThe haskap berry\n")
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "make-video", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "materials": mats},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(tmp_path),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    videos = sorted((tmp_path / "out").glob("*.mp4"))
    assert len(videos) == 1 and videos[0].read_bytes()[4:8] == b"ftyp"
    assert [(o.name, o.kind, o.path.name) for o in outcome.outputs
            if o.name == "video"] == [("video", "video", videos[0].name)]
    assert list((tmp_path / "ws").iterdir()) == []
    assert SCRIPT[:-1] in videos[0].with_suffix(".srt").read_text()
    summary = json.loads((tmp_path / "out" / "video.json").read_text())
    assert summary["status"] == 0 and summary["script"] == SCRIPT
    assert [s["voice"] for s in summary["speech"]] == ["af_heart"]
    # One request, for the script, through the relay with the grant token, as the run's
    # model; nothing else was asked of any model.
    assert [s["path"] for s in ScriptedModel.seen] == ["/chat/completions"]
    assert ScriptedModel.seen[0]["auth"].startswith("Bearer hx-")
    assert ScriptedModel.seen[0]["body"]["model"] == "gpt-4.1-mini"
    assert "haskap" in json.dumps(ScriptedModel.seen[0]["body"]).lower()
    # Every program it started was checked at the kernel and recorded.
    from adapters.moneyprinter_turbo_adapter import runner as mod
    from harness.runtime import execve_guard

    rows = [json.loads(ln) for ln in (tmp_path / execve_guard.RECORD_NAME).read_text()
            .splitlines()]
    assert all(r["decision"] == "allow" for r in rows), rows
    progs = {Path(r["program"]).name for r in rows}
    assert any(p.startswith("ffmpeg") for p in progs), progs
    # Every FFmpeg it ran is the pinned one, never the system's.
    ffmpegs = {r["program"] for r in rows if Path(r["program"]).name.startswith("ffmpeg")}
    assert ffmpegs == {str(mod.ffmpeg_of(install.installed(_entry())))}, ffmpegs
    # Its sound is the script read aloud (where Haskap's local Whisper is installed).
    from harness.voice import runtime, transcribe

    if runtime.find() is None:
        return
    wav = tmp_path / "sound.wav"
    _extract_wav(install.installed(_entry()), videos[0], wav)
    with wave.open(str(wav), "rb") as w:
        assert 2.0 < w.getnframes() / w.getframerate() < 10.0
    heard = transcribe.transcribe(wav.read_bytes(), language="en",
                                  use_owner=False)["text"].lower().replace(" ", "")
    assert "twoweeksbefore" in heard and "straw" in heard, heard
