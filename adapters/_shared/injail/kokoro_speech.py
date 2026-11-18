# adapters/_shared/injail/kokoro_speech.py
# Purpose: Kokoro TTS (kokoro-onnx with the pinned Kokoro-82M weights and voices) served on
#   loopback inside an entry's jail at the OpenAI-compatible speech address
#   (POST /v1/audio/speech, GET /v1/audio/voices, GET /v1/models), as remsky/Kokoro-FastAPI
#   serves it, for an entry whose own "OpenAI TTS" voice option takes a base URL: its speech is
#   made on this computer, never by a voice service.
# Used by: adapters/videolingo_adapter/shim/haskap_videolingo_run.py and
#   adapters/podcastfy_adapter/shim/haskap_podcastfy_run.py (this folder is on their
#   PYTHONPATH inside the jail); tests/entries (the server on its own). Runs under the entry's
#   own Python, which has kokoro-onnx; imports nothing from Haskap.
#
# A request names a Kokoro voice (af_heart, zf_xiaobei, ...); the language it is read in is
# the voice's (its first letter, as Kokoro names them). Its answer is WAV (16-bit PCM) or, with
# an FFmpeg given, MP3, as the request's response_format asks (MP3 by default, as OpenAI's).

from __future__ import annotations

import io
import json
import re
import subprocess
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The longest text one speech request may read.
MAX_INPUT = 20000
# The language Kokoro reads each voice family in (kokoro-onnx's espeak language codes), by
# the first letter of the voice's name.
LANGUAGES = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it",
             "j": "ja", "p": "pt-br", "z": "cmn"}
FORMATS = ("mp3", "wav")


# Returns: ``samples`` (floats, mono, at ``rate``) as 16-bit PCM bytes.
def _pcm(samples) -> bytes:
    import numpy as np

    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


# Returns: ``samples`` as a WAV file's bytes.
def to_wav(samples, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(_pcm(samples))
    return out.getvalue()


# Returns: ``samples`` as MP3 bytes, encoded by the pinned FFmpeg at ``ffmpeg``.
# Errors: RuntimeError when FFmpeg fails.
def to_mp3(samples, rate: int, ffmpeg: str) -> bytes:
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(rate),
         "-ac", "1", "-i", "pipe:0", "-codec:a", "libmp3lame", "-b:a", "128k", "-f", "mp3",
         "pipe:1"], input=_pcm(samples), capture_output=True, timeout=300, check=False)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("FFmpeg could not encode the speech: "
                           + proc.stderr.decode(errors="replace")[-300:])
    return proc.stdout


# The speech server's work: one Kokoro loaded once, answering speech requests and listing its
# voices; what it read is kept in ``spoken`` for the run's summary.
class Speech:

    def __init__(self, model: str, voices: str, ffmpeg: str = "") -> None:
        from kokoro_onnx import Kokoro

        self.kokoro = Kokoro(model, voices)
        self.ffmpeg = ffmpeg
        self.lock = threading.Lock()
        self.spoken: list[dict] = []

    # Returns: (status, content type, body) for a request to ``path`` with body ``body``.
    def answer(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        path = path.split("?", 1)[0].rstrip("/")
        if method == "GET" and path == "/v1/audio/voices":
            return 200, "application/json", json.dumps(
                {"voices": sorted(self.kokoro.voices.files)}).encode()
        if method == "GET" and path == "/v1/models":
            return 200, "application/json", json.dumps(
                {"object": "list", "data": [{"id": "kokoro", "object": "model"}]}).encode()
        if method != "POST" or path != "/v1/audio/speech":
            return 404, "application/json", b'{"error": "not found"}'
        try:
            req = json.loads(body or b"{}")
            # Markup some clients send (SSML's <break/>, <emphasis>) is not read aloud.
            text = re.sub(r"<[^<>]{0,200}>", " ", str(req.get("input") or "")).strip()
            voice = str(req.get("voice") or "").strip()
            speed = max(0.5, min(2.0, float(req.get("speed") or 1.0)))
            fmt = str(req.get("response_format") or "mp3").lower()
        except (ValueError, TypeError, AttributeError):
            return 400, "application/json", b'{"error": "not a speech request"}'
        if not text or len(text) > MAX_INPUT:
            return 400, "application/json", b'{"error": "no text, or too long a text"}'
        if voice not in self.kokoro.voices.files or voice[:1] not in LANGUAGES:
            return 400, "application/json", json.dumps(
                {"error": f"no Kokoro voice {voice!r}"}).encode()
        if fmt not in FORMATS or (fmt == "mp3" and not self.ffmpeg):
            return 400, "application/json", json.dumps(
                {"error": f"response_format {fmt!r} is not served here"}).encode()
        with self.lock:
            samples, rate = self.kokoro.create(text, voice=voice, speed=speed,
                                               lang=LANGUAGES[voice[0]])
            self.spoken.append({"voice": voice, "characters": len(text),
                                "seconds": round(len(samples) / rate, 3)})
        if fmt == "wav":
            return 200, "audio/wav", to_wav(samples, rate)
        return 200, "audio/mpeg", to_mp3(samples, rate, self.ffmpeg)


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
