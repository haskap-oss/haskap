# adapters/crewai_adapter/shim/haskap_crewai_embed.py
# Purpose: Embeddings for crewAI's memory and knowledge with no account and no network: OpenAI's
#   embeddings API (POST /embeddings) on loopback inside the jail, answered by a small pinned
#   model (potion-base-8M, MIT: one vector per word piece, averaged and normalised) read from the
#   installation. crewAI's default embedder is OpenAI's client, which reads its address from
#   EMBEDDINGS_OPENAI_API_BASE and OPENAI_BASE_URL: it is given this one, so its memory,
#   its knowledge and its search tools work as they are.
#   Any other OpenAI path is refused with a message: a model is reached only through Haskap's
#   proxy, as crewAI's own LLM classes are set to.
# Used by: adapters/crewai_adapter/shim/haskap_crewai_run.py, started before crewAI is imported.
#   Runs in the entry's jail under its own Python (numpy and tokenizers are crewAI's own
#   dependencies).

from __future__ import annotations

import base64
import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The most one request may send, and the most texts in it.
MAX_BODY = 32 * 1024 * 1024
MAX_TEXTS = 4096


# The model: embed(texts) gives one vector of 256 numbers each.
class Model:
    def __init__(self, folder: Path) -> None:
        import numpy as np
        from tokenizers import Tokenizer

        raw = (folder / "model.safetensors").read_bytes()
        (n,) = struct.unpack("<Q", raw[:8])
        head = json.loads(raw[8:8 + n])["embeddings"]
        start, end = head["data_offsets"]
        self.np = np
        self.table = np.frombuffer(raw[8 + n + start:8 + n + end], dtype="<f4").reshape(head["shape"])
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.unknown = self.tokenizer.token_to_id("[UNK]")

    def embed(self, texts: list[str]):
        np, out = self.np, []
        for t in texts:
            ids = [i for i in self.tokenizer.encode(t, add_special_tokens=False).ids
                   if i != self.unknown]
            v = self.table[ids].mean(axis=0) if ids else np.zeros(self.table.shape[1], "f4")
            size = float(np.linalg.norm(v))
            out.append(v / size if size else v)
        return out

    # Returns: The texts a request's "input" names (a text, texts, or token ids are refused).
    @staticmethod
    def texts(given) -> list[str] | None:
        if isinstance(given, str):
            return [given]
        if isinstance(given, list) and given and len(given) <= MAX_TEXTS \
                and all(isinstance(t, str) for t in given):
            return given
        return None


# Starts the server on a free loopback port. Returns: its base address ("" when the model is not
#   in the installation, so memory and knowledge say they have no embedder).
def serve(folder: Path) -> str:
    if not (folder / "model.safetensors").is_file():
        return ""
    model = Model(folder)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, doc: dict) -> None:
            out = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not self.path.rstrip("/").endswith("/embeddings"):
                self.rfile.read(min(n, MAX_BODY))
                return self._send(403, {"error": {"message": (
                    "Haskap: a model is asked only through crewAI's own LLM classes, which use "
                    "this run's model; this address answers embeddings alone."),
                    "type": "haskap_refused"}})
            if n > MAX_BODY:
                return self._send(413, {"error": {"message": "too much text in one request"}})
            try:
                doc = json.loads(self.rfile.read(n) or b"{}")
                texts = model.texts(doc.get("input"))
            except (ValueError, AttributeError):
                texts = None
            if texts is None:
                return self._send(400, {"error": {"message": "input must be one or more texts"}})
            with lock:
                vectors = model.embed(texts)
            as_base64 = doc.get("encoding_format") == "base64"
            self._send(200, {
                "object": "list", "model": str(doc.get("model") or "potion-base-8M"),
                "data": [{"object": "embedding", "index": i, "embedding":
                          base64.b64encode(v.astype("<f4").tobytes()).decode() if as_base64
                          else [float(x) for x in v]} for i, v in enumerate(vectors)],
                "usage": {"prompt_tokens": 0, "total_tokens": 0}})

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"
