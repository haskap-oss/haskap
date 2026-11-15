# tests/support/media_standin.py
# Purpose: One local stand-in for the media services Haskap's proxy reaches (OpenAI Images, fal.ai's queue and runner, Replicate, ElevenLabs) and their file hosts, in the shapes their documentation gives, recording every request it is sent (header names in lower case).
# Used by: tests/providers/test_media_proxy.py.
# Each service is served under its own path prefix on one loopback server (``PREFIXES``);
# a test points harness.runtime.media_proxy.UPSTREAM (and proxy.UPSTREAM["openai"]) at
# them. Answers name this server's own URLs where the real service names its own (fal's
# status_url and response_url, Replicate's urls.get), and the real file hosts for outputs
# (v3.fal.media, replicate.delivery), which the proxy must rewrite. No real service or key
# is involved: the stand-in accepts the fixed test keys only.

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OPENAI_KEY = "sk-openai-test-key-not-real"
FAL_KEY = "fal-test-key-not-real-0001"
REPLICATE_KEY = "r8_test_key_not_real_0001"
ELEVENLABS_KEY = "el-test-key-not-real-0001"

# The proxy path prefix each upstream stands for, by this stand-in's own prefix.
PREFIXES = {"/fal/queue": "/falq", "/fal/run": "/falr", "/replicate/v1": "/rep/v1",
            "/elevenlabs": "/el"}
FILE_BYTES = b"\x89PNG\r\n\x1a\nstand-in output file"


# The stand-in server: what it was sent (``seen``) and how it answers (``config``).
class MediaStandin:

    # Starts serving on 127.0.0.1 at an ephemeral port in a daemon thread.
    def __init__(self) -> None:
        self.seen: list[dict] = []
        self.polls: dict[str, int] = {}
        # Answers a test may change: fal's billable units header (None: not sent), how many
        # polls a job takes to finish, Replicate's final status and predict_time, the
        # characters ElevenLabs says it billed (None: not sent), OpenAI's usage.
        self.config = {"fal_units": "2", "polls_to_finish": 1, "replicate_final": "succeeded",
                       "predict_time": 4.5, "character_cost": None,
                       "openai_usage": {"input_tokens": 50, "output_tokens": 4000,
                                        "input_tokens_details": {"text_tokens": 50,
                                                                 "image_tokens": 0},
                                        "output_tokens_details": {"image_tokens": 4000,
                                                                  "text_tokens": 0},
                                        "total_tokens": 4050}}
        owner = self
        self._lock = threading.Lock()

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                owner._handle(self, "GET")

            def do_POST(self):
                owner._handle(self, "POST")

            def do_PUT(self):
                owner._handle(self, "PUT")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    # Stops serving.
    def shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # Returns: The requests seen whose path starts with prefix.
    def to(self, prefix: str) -> list[dict]:
        return [s for s in self.seen if s["path"].startswith(prefix)]

    # Records one request and answers it by its prefix.
    def _handle(self, h, method: str) -> None:
        n = int(h.headers.get("Content-Length") or 0)
        body = h.rfile.read(n) if n else b""
        path = h.path
        with self._lock:
            self.seen.append({"method": method, "path": path, "headers": {k.lower(): v for k, v in h.headers.items()},
                              "body": body})
        status, payload, kind, extra = self._answer(method, path, h.headers, body)
        h.send_response(status)
        h.send_header("Content-Type", kind)
        h.send_header("Content-Length", str(len(payload)))
        for k, v in extra.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(payload)

    # Returns: (status, body, content type, extra headers) for one request.
    def _answer(self, method, path, headers, body):
        js = "application/json"
        bare = path.split("?", 1)[0]
        auth = headers.get("Authorization") or ""
        if bare.startswith(("/files-fal/", "/files-rep/")):
            return 200, FILE_BYTES, "image/png", {}
        if bare.startswith("/oa/"):
            if auth != f"Bearer {OPENAI_KEY}":
                return 401, b'{"error":{"message":"bad key"}}', js, {}
            return 200, json.dumps({"created": 1, "data": [{"b64_json": "aGk="}],
                                    "usage": self.config["openai_usage"]}).encode(), js, {}
        if bare.startswith(("/falq/", "/falr/")):
            if auth != f"Key {FAL_KEY}":
                return 401, b'{"detail":"bad key"}', js, {}
            units = self.config["fal_units"]
            extra = {"X-Fal-Billable-Units": units} if units is not None else {}
            segs = bare.strip("/").split("/")
            if bare.startswith("/falr/"):
                return 200, json.dumps({"images": [{"url": "https://v3.fal.media/files/a.png"}]}
                                       ).encode(), js, extra
            if method == "POST":
                rid = f"job{len(self.polls) + 1}"
                self.polls[rid] = 0
                app = f"{self.base}/falq/{segs[1]}/{segs[2]}/requests/{rid}"
                return 200, json.dumps({"request_id": rid, "status_url": app + "/status",
                                        "response_url": app, "cancel_url": app + "/cancel"}
                                       ).encode(), js, {}
            rid = segs[4]
            if method == "PUT":
                return 202, b'{"status":"CANCELLATION_REQUESTED"}', js, {}
            if segs[-1] == "status":
                self.polls[rid] += 1
                done = self.polls[rid] > self.config["polls_to_finish"]
                return 200, json.dumps({"status": "COMPLETED" if done else "IN_PROGRESS",
                                        "request_id": rid}).encode(), js, {}
            return 200, json.dumps({"images": [{"url": f"https://v3.fal.media/files/{rid}.png",
                                                "width": 1024, "height": 768}]}
                                   ).encode(), js, extra
        if bare.startswith("/rep/v1/"):
            if auth != f"Bearer {REPLICATE_KEY}":
                return 401, b'{"detail":"bad key"}', js, {}
            segs = bare.strip("/").split("/")
            if method == "POST" and segs[-1] == "predictions":
                doc = json.loads(body or b"{}")
                pid = f"p{len(self.polls) + 1}"
                self.polls[pid] = 0
                self._inputs = getattr(self, "_inputs", {})
                self._inputs[pid] = doc.get("input") or {}
                return 201, json.dumps(self._prediction(pid, "starting")).encode(), js, {}
            pid = segs[3]
            if method == "POST" and segs[-1] == "cancel":
                return 200, json.dumps(self._prediction(pid, "canceled")).encode(), js, {}
            self.polls[pid] += 1
            done = self.polls[pid] > self.config["polls_to_finish"]
            st = self.config["replicate_final"] if done else "processing"
            return 200, json.dumps(self._prediction(pid, st)).encode(), js, {}
        if bare.startswith("/el/v1/"):
            if headers.get("xi-api-key") != ELEVENLABS_KEY:
                return 401, b'{"detail":"bad key"}', js, {}
            if method == "GET":
                return 200, b'{"voices":[]}', js, {}
            doc = json.loads(body or b"{}")
            cost = self.config["character_cost"]
            extra = {"character-cost": str(cost if cost is not None else len(doc.get("text") or ""))}
            if cost is None and self.config.get("omit_character_cost"):
                extra = {}
            return 200, b"ID3 stand-in audio", "audio/mpeg", extra
        return 404, b'{"detail":"no such path"}', js, {}

    # Returns: A Replicate prediction in ``status``, with its outputs and predict_time once
    #   it succeeded.
    def _prediction(self, pid: str, status: str) -> dict:
        inp = getattr(self, "_inputs", {}).get(pid, {})
        urls = {"get": f"{self.base}/rep/v1/predictions/{pid}",
                "cancel": f"{self.base}/rep/v1/predictions/{pid}/cancel",
                "web": f"https://replicate.com/p/{pid}"}
        out = {"id": pid, "status": status, "input": inp, "urls": urls, "output": None,
               "metrics": {}}
        if status == "succeeded":
            out["output"] = [f"https://replicate.delivery/xezq/{pid}-{i}.webp"
                             for i in range(int(inp.get("num_outputs") or 1))]
            out["metrics"] = {"predict_time": self.config["predict_time"]}
        if status == "canceled":
            out["metrics"] = {"predict_time": self.config["predict_time"]}
        return out


# Starts a stand-in. Returns: The MediaStandin.
def start() -> MediaStandin:
    return MediaStandin()
