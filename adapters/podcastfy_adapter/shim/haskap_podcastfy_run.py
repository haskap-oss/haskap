# adapters/podcastfy_adapter/shim/haskap_podcastfy_run.py
# Purpose: Makes a podcast with Podcastfy's own Python API (podcastfy.client.generate_podcast,
#   run unmodified from its pinned source) and copies the podcast and its transcript into the
#   run's outputs folder, with a summary. Before it runs:
#   * the pages the task names are read through Haskap's fetch (HASKAP_FETCH_URL, on the run's
#     fetch limit, each page recorded by Haskap) and given to it as text, with the notes and
#     the text documents; PDFs are given to it by path, for its own PDF reader;
#   * one small server on loopback in the jail answers two documented addresses:
#     - Kokoro TTS at OpenAI's speech API (adapters/_shared/injail/kokoro_speech.py), which its
#       "openai" voice reaches through the OpenAI client's OPENAI_BASE_URL;
#     - its two LangChain Hub prompts, from the pinned copies in its installation, at the
#       LangSmith API's address for a prompt commit (/commits/<owner>/<prompt>/<commit>), which
#       hub.pull reaches through LANGSMITH_ENDPOINT. Any other prompt is not found.
#   * for its Google voices, their Cloud Text-to-Speech client speaks REST (rest_speech).
# Used by: adapters/podcastfy_adapter/runner.py (this folder and adapters/_shared/injail are on
#   PYTHONPATH inside the jail; run as ``python -m haskap_podcastfy_run``);
#   tests/entries/test_podcastfy_adapter.py. Runs under the entry's own Python.
#
# Exit status: 0 when it made the podcast (or the transcript, when only that was asked), 1 when
# Podcastfy failed, 2 when nothing could be read to make it from.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The text of one page kept, and of all the material together.
MAX_PAGE = 60_000
MAX_TEXT = 200_000
_COMMIT = re.compile(r"^/commits/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/([0-9a-f]{8,64})$")


# Returns: (status, content type, body) for a LangSmith API request to ``path``: the pinned
#   prompt commit under ``prompts`` (<owner>/<prompt>/<commit>.json), or its /info.
def hub_answer(prompts: Path, path: str) -> tuple[int, str, bytes]:
    bare = path.split("?", 1)[0].rstrip("/")
    if bare == "/info":
        return 200, "application/json", b'{"version": "0.7.0"}'
    m = _COMMIT.match(bare)
    if m:
        f = prompts / m.group(1) / m.group(2) / f"{m.group(3)}.json"
        if f.is_file():
            return 200, "application/json", f.read_bytes()
    return 404, "application/json", b'{"detail": "not found"}'


# Returns: The loopback server's request handler class: GETs under /commits/ and /info from
#   the pinned prompts, everything else (speech) from ``speech``.
def handler(speech, prompts: Path):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, ctype: str, out: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            if self.path.startswith(("/commits/", "/info")):
                self._send(*hub_answer(prompts, self.path))
                return
            self._send(*speech.answer("GET", self.path, b""))

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(size, 1 << 20)) if size else b""
            try:
                self._send(*speech.answer("POST", self.path, body))
            except Exception as exc:  # noqa: BLE001 - reported to the client, not raised
                self._send(500, "application/json",
                           json.dumps({"error": str(exc)[:300]}).encode())

        def log_message(self, *_a) -> None:
            pass

    return Handler


# Returns: (the page's text, or "", and what happened) for ``url`` read through Haskap's fetch.
def fetch(url: str) -> tuple[str, str]:
    where, token = os.environ.get("HASKAP_FETCH_URL", ""), os.environ.get(
        "HASKAP_SEARCH_TOKEN", "")
    if not where or not token:
        return "", "Haskap's fetch is not available to this run"
    req = urllib.request.Request(where, data=json.dumps({"url": url}).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            page = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return "", {429: "the run's page limit is used up",
                    403: "Haskap's fetch rules refuse this page"}.get(
            exc.code, f"not read (HTTP {exc.code})")
    except (OSError, ValueError) as exc:
        return "", f"not read ({exc})"
    text = str(page.get("text") or "")[:MAX_PAGE]
    title = str(page.get("title") or "").strip()
    head = f"Source: {page.get('final_url') or url}" + (f" ({title})" if title else "")
    return (f"{head}\n\n{text}" if text.strip() else ""), (
        "read" if text.strip() else "the page has no text")


# Returns: The picture at ``path`` as a data: URL.
def inline_picture(path: Path) -> str:
    import base64
    import mimetypes

    kind = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{kind};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


# The links its own YouTube transcriber reads (as the runner's is_youtube).
YOUTUBE = re.compile(r"^https?://(www\.|m\.)?(youtube\.com/(watch|shorts|live)|youtu\.be/)")


# Its Google voices' client (google-cloud-texttospeech's TextToSpeechClient) made with its
# documented REST transport (transport="rest", HTTPS and JSON) in place of gRPC: so its
# requests to texttospeech.googleapis.com are ones the run's interception reads and sends to
# Haskap's proxy (gRPC's HTTP/2 is not). Its own code is unchanged; only the client's transport
# option is given.
def rest_speech() -> None:
    from google.cloud import texttospeech_v1beta1 as tts

    made = tts.TextToSpeechClient

    class RestClient(made):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("transport", "rest")
            super().__init__(*args, **kwargs)

    tts.TextToSpeechClient = RestClient


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Make a podcast with Podcastfy.")
    ap.add_argument("--request", required=True, help="the run's request (JSON)")
    ap.add_argument("--kokoro-model", required=True)
    ap.add_argument("--kokoro-voices", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--prompts", required=True)
    ap.add_argument("--port", type=int, default=8880)
    ap.add_argument("--outputs", required=True)
    args = ap.parse_args(argv)
    req = json.loads(Path(args.request).read_text(encoding="utf-8"))
    out = Path(args.outputs)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict = {"pages": [], "documents": req.get("documents", []),
                     "voices": req["voices"], "longform": req["longform"]}

    parts = [req["notes"]] if req.get("notes") else []
    videos = []
    for url in req.get("urls", []):
        if YOUTUBE.match(url):
            # Its own YouTube transcriber reads it (through the public-web way out).
            videos.append(url)
            summary["pages"].append({"url": url, "status": "read by its YouTube transcriber"})
            continue
        text, status = fetch(url)
        summary["pages"].append({"url": url, "status": status, "characters": len(text)})
        if text:
            parts.append(text)
    for doc in req.get("texts", []):
        parts.append(f"Document: {Path(doc).name}\n\n"
                     + Path(doc).read_text(encoding="utf-8", errors="replace")[:MAX_PAGE])
    text = "\n\n".join(parts)[:MAX_TEXT]
    pdfs = list(req.get("pdfs", []))
    # Its pictures, given to the run's model inline (a data: URL each), so any model that reads
    # pictures takes them, as its multimodal prompt passes them on.
    images = [inline_picture(Path(p)) for p in req.get("images", [])]
    topic = str(req.get("topic") or "") or None
    if not text.strip() and not pdfs and not videos and not images and not topic:
        summary["status"] = "nothing to read"
        (out / "podcast.json").write_text(json.dumps(summary, indent=2) + "\n")
        print("nothing could be read to make the podcast from", file=sys.stderr)
        return 2

    if req.get("tts") in ("gemini", "geminimulti"):
        rest_speech()
    import kokoro_speech

    speech = kokoro_speech.Speech(args.kokoro_model, args.kokoro_voices, args.ffmpeg)
    loop = ThreadingHTTPServer(("127.0.0.1", args.port), handler(speech, Path(args.prompts)))
    threading.Thread(target=loop.serve_forever, daemon=True).start()
    code, made = 0, None
    try:
        from podcastfy.client import generate_podcast

        made = generate_podcast(
            urls=(pdfs + videos) or None, text=text or None,
            tts_model=req.get("tts", "openai"),
            transcript_only=req["transcript_only"],
            image_paths=images or None, topic=topic,
            conversation_config=req["conversation"], llm_model_name=req["model"],
            api_key_label=req["key_label"], longform=req["longform"])
    except Exception as exc:  # noqa: BLE001 - its own failure, reported in the summary
        summary["error"] = f"{type(exc).__name__}: {exc}"[:1000]
        code = 1
    finally:
        loop.shutdown()
    transcripts = sorted(Path("data/transcripts").glob("transcript_*.txt"),
                         key=lambda p: p.stat().st_mtime)
    if transcripts:
        shutil.copyfile(transcripts[-1], out / "transcript.txt")
    if made and str(made).endswith(".mp3") and Path(made).is_file():
        shutil.copyfile(made, out / "podcast.mp3")
    elif code == 0 and not req["transcript_only"]:
        summary["error"] = "it reported no podcast"
        code = 1
    if code == 0 and not transcripts:
        summary["error"] = "it wrote no transcript"
        code = 1
    summary.update({"status": "made" if code == 0 else "failed", "speech": speech.spoken})
    (out / "podcast.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                      encoding="utf-8")
    if code:
        print(f"Podcastfy failed: {summary.get('error')}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
