# adapters/videolingo_adapter/shim/haskap_videolingo_run.py
# Purpose: Runs VideoLingo's own pipeline on one video through its documented local HTTP API
#   (api.py, its batch mode: POST /input, POST /run, GET /status), unmodified, from the run's
#   copy of its pinned source; then copies the files it wrote to output/ into the run's
#   outputs folder, with a summary. Beside it, on loopback in the jail, one small server:
#   * Kokoro TTS at the OpenAI-compatible speech address its "openai_tts" voice takes as its
#     base URL (adapters/_shared/injail/kokoro_speech.py), so its dubbing is read here;
#   * its model's requests passed on unchanged to Haskap's proxy: VideoLingo adds /v1 to every
#     base URL (normalize_base_url), and the proxy serves /chat/completions, so a request to
#     /v1/chat/completions here is sent to the proxy's /chat/completions, its body and
#     Authorization (the run's grant token) as they are. Nothing else is passed on.
# Used by: adapters/videolingo_adapter/runner.py (this folder and adapters/_shared/injail are
#   on PYTHONPATH inside the jail; run as ``python -m haskap_videolingo_run``);
#   tests/entries/test_videolingo_adapter.py. Runs under the entry's own Python.
#
# Exit status: 0 when its pipeline completed, 1 when it stopped with an error, 2 when its API
# refused the input or the run.

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# The files of its output/ folder copied into the outputs folder: every subtitle file, and the
# videos and sound it made (output_sub.mp4, output_dub.mp4, dub.mp3), not its copy of the
# media given.
KEPT = (".srt", ".mp4", ".mp3")
MADE = ("output_", "dub")
# How long one pipeline may run, and how often its status is read.
POLL_S = 2.0
MAX_WAIT_S = 6 * 3600


# Returns: The loopback server's request handler class: Kokoro's speech requests answered by
#   ``speech``, and POST /v1/chat/completions passed on to the proxy on loopback port
#   ``proxy_port`` as /chat/completions (its body and Authorization only).
def handler(speech, proxy_port: int):
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, ctype: str, out: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def _body(self) -> bytes:
            size = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(min(size, 64 << 20)) if size else b""

        def do_GET(self) -> None:
            self._send(*speech.answer("GET", self.path, b""))

        def do_POST(self) -> None:
            body = self._body()
            if self.path.split("?", 1)[0].rstrip("/") == "/v1/chat/completions":
                self._send(*relay(proxy_port, body, self.headers.get("Authorization", "")))
                return
            try:
                self._send(*speech.answer("POST", self.path, body))
            except Exception as exc:  # noqa: BLE001 - reported to the client, not raised
                self._send(500, "application/json", json.dumps({"error": str(exc)[:300]}).encode())

        def log_message(self, *_a) -> None:
            pass

    return Handler


# Returns: (status, content type, body) of ``body`` posted to the proxy's /chat/completions
#   with ``auth`` (the run's grant token, as the client sent it).
def relay(proxy_port: int, body: bytes, auth: str) -> tuple[int, str, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=600)
    try:
        conn.request("POST", "/chat/completions", body=body,
                     headers={"Content-Type": "application/json", "Authorization": auth})
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type") or "application/json", resp.read()
    except OSError as exc:
        return 502, "application/json", json.dumps({"error": f"proxy: {exc}"}).encode()
    finally:
        conn.close()


# Returns: (status, answer) of ``method`` ``path`` on its API at ``base``, JSON ``payload``.
def api(base: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {"detail": str(exc)}


# Waits until its API's operation is no longer active. Returns: its last status, and the
# steps it went through in order.
def wait(base: str, steps: list[str]) -> dict:
    end = time.monotonic() + MAX_WAIT_S
    status: dict = {}
    while time.monotonic() < end:
        _code, status = api(base, "GET", "/status")
        step = status.get("step")
        if step and (not steps or steps[-1] != step):
            steps.append(step)
            print(f"[videolingo] {step}", flush=True)
        if not status.get("active") and status.get("state") not in ("running", "stopping"):
            return status
        time.sleep(POLL_S)
    return {**status, "state": "error", "error": "it did not finish in time"}


# Starts its API (api.app) with uvicorn on 127.0.0.1:``port`` in a thread, from the app folder
# (the working directory). Returns: once it answers.
def start_api(port: int) -> None:
    import uvicorn

    import api as videolingo_api

    server = uvicorn.Server(uvicorn.Config(videolingo_api.app, host="127.0.0.1", port=port,
                                           log_level="warning", workers=1))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(600):
        if server.started:
            return
        time.sleep(0.1)
    raise RuntimeError("its API did not start")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run VideoLingo's pipeline on one video.")
    ap.add_argument("--app", required=True, help="the run's copy of its source")
    ap.add_argument("--media", required=True)
    ap.add_argument("--subtitles", default="")
    ap.add_argument("--stage", default="subtitles",
                    choices=("transcribe", "subtitles", "all"))
    ap.add_argument("--dub", action="store_true")
    ap.add_argument("--target", default="")
    ap.add_argument("--source", default="")
    ap.add_argument("--kokoro-model", required=True)
    ap.add_argument("--kokoro-voices", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--port", type=int, default=8880)
    ap.add_argument("--api-port", type=int, default=8000)
    ap.add_argument("--proxy-port", type=int, required=True)
    ap.add_argument("--outputs", required=True)
    ap.add_argument("--summary", required=True)
    args = ap.parse_args(argv)

    from http.server import ThreadingHTTPServer

    import kokoro_speech

    speech = kokoro_speech.Speech(args.kokoro_model, args.kokoro_voices, args.ffmpeg)
    loop = ThreadingHTTPServer(("127.0.0.1", args.port), handler(speech, args.proxy_port))
    threading.Thread(target=loop.serve_forever, daemon=True).start()

    app = Path(args.app)
    os.chdir(app)
    sys.path.insert(0, str(app))
    start_api(args.api_port)
    base = f"http://127.0.0.1:{args.api_port}"
    steps: list[str] = []
    summary: dict = {"stage": args.stage, "dubbing": args.dub, "target": args.target,
                     "source": args.source or None}
    code = 0
    given = {"source": args.media, **({"subtitles": args.subtitles} if args.subtitles else {})}
    got, said = api(base, "POST", "/input", given)
    status = wait(base, steps) if got == 202 else {"state": "refused", "error": said}
    if got == 202 and status.get("state") == "completed":
        run = {"stage": args.stage, "dubbing": args.dub,
               **({"target_language": args.target} if args.target else {}),
               **({"source_language": args.source} if args.source else {})}
        got, said = api(base, "POST", "/run", run)
        status = wait(base, steps) if got == 202 else {"state": "refused", "error": said}
    if status.get("state") == "refused":
        code = 2
    elif status.get("state") != "completed":
        code = 1
    loop.shutdown()

    out = Path(args.outputs)
    out.mkdir(parents=True, exist_ok=True)
    copied = []
    for p in sorted((app / "output").glob("*")):
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in KEPT \
                and (p.suffix.lower() == ".srt" or p.name.startswith(MADE)):
            shutil.copyfile(p, out / p.name)
            copied.append(p.name)
    truncated = []
    try:
        truncated = json.loads((app / "output" / "log" / "dub_truncated.json").read_text())
    except (OSError, ValueError):
        pass
    summary.update({"state": status.get("state"), "error": status.get("error"),
                    "steps": steps, "files": copied, "speech": speech.spoken,
                    "dubbing_cut_short": truncated})
    Path(args.summary).write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                  encoding="utf-8")
    if code:
        print(f"VideoLingo stopped: {status.get('state')}: {status.get('error')}",
              file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
