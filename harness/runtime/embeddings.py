# harness/runtime/embeddings.py
# Purpose: The embeddings of a catalog entry's OpenAI-compatible client (its POST /embeddings at
#   Haskap's proxy): what a request asks, who answers it, what it costs, and the answer of
#   Haskap's own embedding model.
# Used by: harness.runtime.proxy (_embeddings), tests/providers/test_embeddings_route.py.
#
# Who answers:
# * one of OpenAI's own embedding models (PRICES), when an OpenAI API key is connected: OpenAI,
#   on that key, whatever the run's own connection is (as speech is: harness.runtime.speech),
#   priced from its pinned price, reserved at its worst case inside the run's spending limit
#   and the day's cap on keys, and charged from its answer's usage;
# * anything else (another model name, or no OpenAI key: the plans, OpenRouter, Local, the
#   other keys): Haskap's own embedding model, the one tool search pins and installs
#   (harness.tool_search: Qwen3-Embedding-0.6B, its weights checked by sha256), run on this
#   computer in its confined worker with no network, at $0. Nothing is sent anywhere. Its
#   vectors have its own size (1024, or fewer when the request asks for fewer dimensions: it
#   is trained to be cut short), and the answer names it as its model.

from __future__ import annotations

import base64
import json
import math
import struct
from dataclasses import dataclass

ROUTES = ("/embeddings", "/v1/embeddings")
PAYER = "openai"
# OpenAI's embedding models and their price, US dollars per million input tokens
# (openai.com/api/pricing, 2026-11).
PRICES = {"text-embedding-3-small": 0.02, "text-embedding-3-large": 0.13,
          "text-embedding-ada-002": 0.10}
# The most texts one request may carry, and the most characters in all (its own limit is
# 2048 inputs; Haskap's model reads 1024 tokens of each).
MAX_INPUTS = 2048
MAX_CHARS = 8_000_000
LOCAL_PROVIDER = "local"


# A request that cannot be read or answered; the message says why.
class EmbeddingError(ValueError):
    pass


# One embeddings request: its model, its texts (or token ids, which only OpenAI reads), the
# encoding its answer is to have and the size it asks for.
@dataclass(frozen=True)
class Request:
    model: str
    texts: tuple[str, ...]
    token_inputs: int
    encoding: str
    dimensions: int | None

    @property
    def count(self) -> int:
        return len(self.texts) or self.token_inputs


# Returns: The request in ``raw`` (an OpenAI embeddings request's JSON body).
# Errors: EmbeddingError when it is not one, or is too large.
def read(raw: bytes) -> Request:
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise EmbeddingError("the body is not JSON") from None
    if not isinstance(body, dict):
        raise EmbeddingError("the body is not a JSON object")
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        raise EmbeddingError("it names no model")
    given = body.get("input")
    texts: list[str] = []
    tokens = 0
    if isinstance(given, str):
        texts = [given]
    elif isinstance(given, list) and given and all(isinstance(x, str) for x in given):
        texts = list(given)
    elif isinstance(given, list) and given and all(isinstance(x, int) for x in given):
        tokens = 1
    elif isinstance(given, list) and given and all(
            isinstance(x, list) and all(isinstance(t, int) for t in x) for x in given):
        tokens = len(given)
    else:
        raise EmbeddingError("its input is not a text, a list of texts or token ids")
    if len(texts) > MAX_INPUTS or tokens > MAX_INPUTS:
        raise EmbeddingError(f"it has more than {MAX_INPUTS} inputs")
    if sum(len(t) for t in texts) > MAX_CHARS:
        raise EmbeddingError(f"its texts are longer than {MAX_CHARS} characters in all")
    encoding = body.get("encoding_format") or "float"
    if encoding not in ("float", "base64"):
        raise EmbeddingError("its encoding_format is not float or base64")
    dims = body.get("dimensions")
    if dims is not None and (not isinstance(dims, int) or isinstance(dims, bool) or dims < 1):
        raise EmbeddingError("its dimensions is not a positive whole number")
    return Request(model=model.strip(), texts=tuple(texts), token_inputs=tokens,
                   encoding=encoding, dimensions=dims)


# Returns: The most input tokens ``raw`` can be: each token id, or each UTF-8 byte of its texts
#   (a token is never shorter than one byte).
def most_tokens(raw: bytes, req: Request) -> int:
    if req.texts:
        return sum(len(t.encode("utf-8")) for t in req.texts) or 1
    body = json.loads(raw)
    given = body["input"]
    return (len(given) if given and isinstance(given[0], int)
            else sum(len(x) for x in given)) or 1


# Returns: OpenAI's price of ``model`` per million input tokens, or None for another model.
def price_of(model: str) -> float | None:
    return PRICES.get(model)


# Returns: The most ``req`` (whose body is ``raw``) can cost on OpenAI at ``price``.
def worst_usd(price: float, raw: bytes, req: Request) -> float:
    return most_tokens(raw, req) * price / 1e6


# Returns: (what OpenAI's answer ``out`` cost at ``price``, its usage {"prompt": tokens}), the
#   cost None when the answer gives no usage.
def cost(price: float, out: bytes) -> tuple[float | None, dict]:
    try:
        usage = json.loads(out).get("usage") or {}
        tokens = int(usage.get("prompt_tokens") or usage.get("total_tokens"))
    except (ValueError, TypeError, AttributeError):
        return None, {}
    return tokens * price / 1e6, {"prompt": tokens}


# Returns: The name of Haskap's own embedding model, or "" when it is not installed here.
def local_model() -> str:
    from harness.tool_search import runtime

    rt = runtime.find()
    return rt.name if rt is not None else ""


# Returns: Why Haskap's own embedding model cannot answer here ("" when it can).
def local_refusal(req: Request) -> str:
    from harness.tool_search import runtime

    if req.token_inputs:
        return ("its input is token ids, which only OpenAI's own embedding models read (connect "
                "an OpenAI API key, or send the texts); not sent")
    if runtime.find() is None:
        pre = runtime.preflight()
        return ("Haskap's embedding model is not installed: " + str(pre.get("fix") or
                pre.get("detail") or "") + ". Or connect an OpenAI API key for OpenAI's own")
    return ""


# Returns: ``vec`` cut to its first ``dims`` values and made unit length again (Haskap's model
#   is trained so its first values carry the most, as OpenAI's text-embedding-3 are).
def shortened(vec, dims: int | None) -> list[float]:
    values = list(vec)
    if dims is None or dims >= len(values):
        return values
    values = values[:dims]
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


# Returns: (the JSON answer to ``req`` from Haskap's own embedding model, as OpenAI answers
#   one, its estimated input tokens).
# Errors: EmbeddingError when the model cannot answer (harness.tool_search.worker.WorkerError).
def answer_locally(req: Request) -> tuple[bytes, int]:
    from harness.tool_search import runtime, worker

    rt = runtime.find()
    if rt is None:
        raise EmbeddingError(local_refusal(req))
    seconds = min(1800.0, 60.0 + 4.0 * len(req.texts))
    try:
        vectors = worker.embed(rt, list(req.texts), query=False, seconds=seconds)
    except worker.WorkerError as exc:
        raise EmbeddingError(str(exc)) from None
    data = []
    for i, vec in enumerate(vectors):
        values = shortened(vec, req.dimensions)
        if req.encoding == "base64":
            emb = base64.b64encode(struct.pack(f"<{len(values)}f", *values)).decode()
        else:
            emb = values
        data.append({"object": "embedding", "index": i, "embedding": emb})
    # Its tokens, estimated (about four characters each): it is not billed.
    tokens = sum(max(1, len(t) // 4) for t in req.texts)
    out = {"object": "list", "data": data, "model": rt.name,
           "usage": {"prompt_tokens": tokens, "total_tokens": tokens}}
    return json.dumps(out).encode(), tokens
