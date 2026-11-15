# adapters/moneyprinter_turbo_adapter/shim/haskap_mpt_make.py
# Purpose: Makes a short video with MoneyPrinterTurbo's own command line (cli.py, run
#   unmodified from its pinned source), with the self-hosted Kokoro voice its [kokoro]
#   setting documents: this program serves Kokoro TTS (kokoro-onnx with the pinned
#   Kokoro-82M weights and voices) at the OpenAI-compatible /v1/audio/speech and
#   /v1/audio/voices address that setting names, on loopback inside the jail, as
#   remsky/Kokoro-FastAPI would, then runs the command line in this process and copies the
#   video it made to the place it is asked for, with a summary of the run.
# Used by: adapters/moneyprinter_turbo_adapter/runner.py (this folder is on PYTHONPATH inside
#   the jail; run as ``python -m haskap_mpt_make``); tests/entries (the speech server, on its
#   own). Runs under the entry's own Python.
#
# Exit status: the command line's own (0 made, 1 the task failed, 2 refused input), or 3 when
# it reported success but no video was found.

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The longest text one speech request may read (MoneyPrinterTurbo sends the whole script).
MAX_INPUT = 20000


# Returns: The voice name Kokoro is given for ``voice`` (MoneyPrinterTurbo may send
#   "af_heart" or a display name with a -Female/-Male suffix already stripped).
def kokoro_voice(voice: str) -> str:
    return voice.strip().removeprefix("kokoro:").split("-", 1)[0]


# Returns: ``samples`` (floats, mono, at ``rate``) as MP3 bytes, encoded by the pinned
#   FFmpeg binary the installation's imageio-ffmpeg carries.
def to_mp3(samples, rate: int) -> bytes:
    import imageio_ffmpeg
    import numpy as np

    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    proc = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
         "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
         "-codec:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", "pipe:1"],
        input=pcm, capture_output=True, timeout=300, check=False)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("FFmpeg could not encode the speech: "
                           + proc.stderr.decode(errors="replace")[-300:])
    return proc.stdout


# The Kokoro speech server: one Kokoro loaded once, answering the OpenAI speech request
# MoneyPrinterTurbo's kokoro_tts sends and listing the voices it may ask for.
class Speech:

    def __init__(self, model: str, voices: str, language: str = "en-us") -> None:
        from kokoro_onnx import Kokoro

        self.kokoro = Kokoro(model, voices)
        self.language = language
        self.lock = threading.Lock()
        self.spoken: list[dict] = []

    # Returns: (status, content type, body) for a request to ``path`` with JSON ``body``.
    def answer(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        if method == "GET" and path.rstrip("/") == "/v1/audio/voices":
            voices = sorted(self.kokoro.voices.files)
            return 200, "application/json", json.dumps({"voices": voices}).encode()
        if method != "POST" or path.rstrip("/") != "/v1/audio/speech":
            return 404, "application/json", b'{"error": "not found"}'
        try:
            req = json.loads(body or b"{}")
            text = str(req.get("input") or "").strip()
            voice = kokoro_voice(str(req.get("voice") or ""))
            speed = max(0.5, min(2.0, float(req.get("speed") or 1.0)))
        except (ValueError, TypeError):
            return 400, "application/json", b'{"error": "not a speech request"}'
        if not text or len(text) > MAX_INPUT or voice not in self.kokoro.voices.files:
            return 400, "application/json", json.dumps(
                {"error": f"no text, too long a text, or no voice {voice!r}"}).encode()
        with self.lock:
            samples, rate = self.kokoro.create(text, voice=voice, speed=speed,
                                               lang=self.language)
            self.spoken.append({"voice": voice, "characters": len(text),
                                "seconds": round(len(samples) / rate, 3)})
        return 200, "audio/mpeg", to_mp3(samples, rate)


# Starts ``speech`` on 127.0.0.1:``port`` in a background thread. Returns: the server.
def serve(speech: Speech, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, method: str) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(size, 1 << 20)) if size else b""
            try:
                status, ctype, out = speech.answer(method, self.path, body)
            except Exception as exc:  # noqa: BLE001 - reported to the client, not raised
                status, ctype, out = 500, "application/json", json.dumps(
                    {"error": str(exc)[:300]}).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            self._reply("GET")

        def do_POST(self) -> None:
            self._reply("POST")

        def log_message(self, *_a) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# Runs MoneyPrinterTurbo's cli.py at ``cli`` with ``argv`` in this process.
# Returns: (its exit status, what it printed to stdout).
def run_cli(cli: Path, argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    sys.argv = [str(cli), *argv]
    sys.path.insert(0, str(cli.parent))
    code = 0
    with contextlib.redirect_stdout(out):
        try:
            runpy.run_path(str(cli), run_name="__main__")
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return code, out.getvalue()


# Returns: The first video its result names, else the newest final-*.mp4 of its task folder.
def video_of(printed: str, task_dir: Path) -> Path | None:
    for line in reversed(printed.splitlines()):
        try:
            result = json.loads(line).get("result") or {}
        except (ValueError, AttributeError):
            continue
        for v in result.get("videos") or ():
            if Path(v).is_file():
                return Path(v)
    found = sorted(task_dir.glob("final-*.mp4"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Make a short video with MoneyPrinterTurbo.")
    ap.add_argument("--cli", required=True, help="MoneyPrinterTurbo's cli.py")
    ap.add_argument("--kokoro-model", required=True)
    ap.add_argument("--kokoro-voices", required=True)
    ap.add_argument("--language", default="en-us")
    ap.add_argument("--port", type=int, default=8880)
    ap.add_argument("--video", required=True, help="where the video is copied to")
    ap.add_argument("--summary", required=True)
    ap.add_argument("--task-id", required=True)
    args, rest = ap.parse_known_args(argv)
    rest = [a for a in rest if a != "--"]
    speech = Speech(args.kokoro_model, args.kokoro_voices, args.language)
    server = serve(speech, args.port)
    try:
        code, printed = run_cli(Path(args.cli), ["--task-id", args.task_id, *rest])
    finally:
        server.shutdown()
    sys.stdout.write(printed)
    home = Path(os.environ.get("MPT_HOME") or ".")
    task_dir = home / "storage" / "tasks" / args.task_id
    made = video_of(printed, task_dir) if code == 0 else None
    script = {}
    with contextlib.suppress(OSError, ValueError):
        script = json.loads((task_dir / "script.json").read_text(encoding="utf-8"))
    if made is not None:
        Path(args.video).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(made, args.video)
        if (task_dir / "subtitle.srt").is_file():
            shutil.copyfile(task_dir / "subtitle.srt", Path(args.video).with_suffix(".srt"))
    summary = {"status": code, "video": Path(args.video).name if made else None,
               "task_id": args.task_id, "script": script.get("script"),
               "speech": speech.spoken}
    Path(args.summary).write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                  encoding="utf-8")
    if code == 0 and made is None:
        print("MoneyPrinterTurbo reported success but no video was found", file=sys.stderr)
        return 3
    return code


if __name__ == "__main__":
    sys.exit(main())
