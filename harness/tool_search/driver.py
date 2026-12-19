# harness/tool_search/driver.py
# Purpose: The confined worker of tool search: loads the pinned Qwen3-Embedding-0.6B once and turns texts into unit vectors, one request line at a time.
# Used by: harness.tool_search.worker (copied into the worker's scratch folder as
#   haskap_tool_search_driver.py and run as [python, -I, -S, -B, haskap_tool_search_driver.py]
#   through harness.runtime.confine: Landlock, seccomp with no network).
#
# It imports nothing of Haskap's: the standard library, and torch, tokenizers and safetensors
# from the engine folder the first request names (read-only to it). The model is Qwen3's
# decoder (28 layers, grouped-query attention, rotary positions, SwiGLU), written out here in a
# few lines of PyTorch as the model's own Transformers code computes it, in the weights' own
# bfloat16; an embedding is the final hidden state of the last token (the end-of-text token
# the tokenizer appends), normalised to length 1, as the model's Sentence Transformers
# configuration says (1_Pooling: lasttoken; 2_Normalize). A query is embedded after the
# model's query instruction (config_sentence_transformers.json "query"); a document as it is.
# The installer checks the result against vectors the reference implementation gave.
#
# Protocol: one JSON object per line on stdin, one answer line per request on stdout:
# RESULT_MARK followed by JSON. The first request is {"op": "load", "engine", "model",
# "threads", "limits": [cpu seconds, memory MB, largest file MB], "query_prompt",
# "max_tokens"}; then {"op": "embed", "texts": [...], "query": bool} answers {"ok": true,
# "dim", "count", "vectors": base64 of little-endian float32}; {"op": "quit"} or the end of
# stdin ends it. A failure answers {"ok": false, "error"}.

from __future__ import annotations

import base64
import json
import math
import sys
import time

RESULT_MARK = "HASKAP_TOOL_SEARCH_RESULT "
BATCH = 8


# Lowers this process's limits to limits ([cpu seconds, memory MB, largest file MB]); no core
# files. Threads stay allowed: the model runs on a few.
def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 600, 6144, 16
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


# Writes one answer line.
def _answer(obj: dict) -> None:
    sys.stdout.write(RESULT_MARK + json.dumps(obj) + "\n")
    sys.stdout.flush()


# The loaded model: its weights (bfloat16 tensors by name), its configuration, the tokenizer.
class Model:
    # Loads the weights, configuration and tokenizer from the model folder ``where``.
    def __init__(self, where: str, threads: int, query_prompt: str, max_tokens: int):
        import torch
        from safetensors.torch import load_file
        from tokenizers import Tokenizer

        torch.set_num_threads(max(1, threads))
        torch.set_grad_enabled(False)
        with open(f"{where}/config.json", encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.torch = torch
        self.w = load_file(f"{where}/model.safetensors")
        if sys.platform == "win32":
            # PyTorch's Windows CPU build multiplies bfloat16 matrices about four times slower
            # than float32 ones (measured 2026-12-12, torch 2.15.0+cpu): the weights are used in
            # float32 there (2.4 GB instead of 1.2, within LIMITS).
            self.w = {k: v.float() for k, v in self.w.items()}
        self.layers = int(cfg["num_hidden_layers"])
        self.heads = int(cfg["num_attention_heads"])
        self.kv_heads = int(cfg["num_key_value_heads"])
        self.head_dim = int(cfg.get("head_dim") or cfg["hidden_size"] // self.heads)
        self.eps = float(cfg["rms_norm_eps"])
        self.theta = float(cfg["rope_theta"])
        self.dim = int(cfg["hidden_size"])
        self.dtype = self.w["embed_tokens.weight"].dtype
        self.tok = Tokenizer.from_file(f"{where}/tokenizer.json")
        self.query_prompt = query_prompt
        self.max_tokens = max(16, int(max_tokens))

    # Returns: x normalised by its root mean square over the last axis (in float32), times
    #   weight, in x's dtype (Qwen3RMSNorm).
    def _norm(self, x, weight):
        t = self.torch
        f = x.to(t.float32)
        f = f * t.rsqrt(f.pow(2).mean(-1, keepdim=True) + self.eps)
        return weight * f.to(x.dtype)

    # Returns: The rotary cos and sin for positions 0..n-1 ([n, head_dim], in the model's dtype).
    def _rope(self, n: int):
        t = self.torch
        inv = 1.0 / (self.theta ** (t.arange(0, self.head_dim, 2, dtype=t.int64)
                                    .to(t.float32) / self.head_dim))
        freqs = t.outer(t.arange(n, dtype=t.float32), inv)
        emb = t.cat((freqs, freqs), dim=-1)
        return emb.cos().to(self.dtype), emb.sin().to(self.dtype)

    # Returns: x rotated by the rotary positions (x: [batch, heads, n, head_dim]).
    def _rotate(self, x, cos, sin):
        t = self.torch
        half = x.shape[-1] // 2
        turned = t.cat((-x[..., half:], x[..., :half]), dim=-1)
        return x * cos + turned * sin

    # Returns: The final hidden states [batch, n, dim] of token ids [batch, n] (right-padded:
    #   with causal attention a real token never sees the padding after it).
    def _forward(self, ids):
        t, w = self.torch, self.w
        F = t.nn.functional
        b, n = ids.shape
        h = F.embedding(ids, w["embed_tokens.weight"])
        cos, sin = self._rope(n)
        for i in range(self.layers):
            p = f"layers.{i}."
            x = self._norm(h, w[p + "input_layernorm.weight"])
            q = F.linear(x, w[p + "self_attn.q_proj.weight"]).view(b, n, self.heads, self.head_dim)
            k = F.linear(x, w[p + "self_attn.k_proj.weight"]).view(b, n, self.kv_heads,
                                                                    self.head_dim)
            v = F.linear(x, w[p + "self_attn.v_proj.weight"]).view(b, n, self.kv_heads,
                                                                    self.head_dim)
            q = self._norm(q, w[p + "self_attn.q_norm.weight"]).transpose(1, 2)
            k = self._norm(k, w[p + "self_attn.k_norm.weight"]).transpose(1, 2)
            v = v.transpose(1, 2)
            q, k = self._rotate(q, cos, sin), self._rotate(k, cos, sin)
            rep = self.heads // self.kv_heads
            k, v = k.repeat_interleave(rep, dim=1), v.repeat_interleave(rep, dim=1)
            a = F.scaled_dot_product_attention(q, k, v, is_causal=True,
                                               scale=1.0 / math.sqrt(self.head_dim))
            h = h + F.linear(a.transpose(1, 2).reshape(b, n, self.heads * self.head_dim),
                             w[p + "self_attn.o_proj.weight"])
            x = self._norm(h, w[p + "post_attention_layernorm.weight"])
            m = F.silu(F.linear(x, w[p + "mlp.gate_proj.weight"])) \
                * F.linear(x, w[p + "mlp.up_proj.weight"])
            h = h + F.linear(m, w[p + "mlp.down_proj.weight"])
        return self._norm(h, w["norm.weight"])

    # Returns: The unit vectors of texts (float32 [len(texts), dim]), in order; queries after
    #   the model's query instruction.
    def embed(self, texts: list[str], query: bool):
        t = self.torch
        texts = [(self.query_prompt + s) if query else s for s in texts]
        encs = [e.ids[:self.max_tokens - 1] + e.ids[-1:] if len(e.ids) > self.max_tokens
                else e.ids for e in self.tok.encode_batch(texts)]
        order = sorted(range(len(encs)), key=lambda i: len(encs[i]))
        out = t.zeros((len(encs), self.dim), dtype=t.float32)
        for start in range(0, len(order), BATCH):
            group = order[start:start + BATCH]
            n = max(len(encs[i]) for i in group)
            ids = t.zeros((len(group), n), dtype=t.int64)
            for row, i in enumerate(group):
                ids[row, :len(encs[i])] = t.tensor(encs[i], dtype=t.int64)
            h = self._forward(ids)
            for row, i in enumerate(group):
                out[i] = h[row, len(encs[i]) - 1].to(t.float32)
        return t.nn.functional.normalize(out, p=2, dim=1)


# Returns: The answer to one request (``model`` is the loaded model, or None before "load").
def handle(req: dict, state: dict) -> dict:
    op = req.get("op")
    if op == "load":
        _limit(req.get("limits"))
        sys.path.append(str(req["engine"]))
        started = time.monotonic()
        state["model"] = Model(str(req["model"]), int(req.get("threads") or 4),
                               str(req.get("query_prompt") or ""),
                               int(req.get("max_tokens") or 1024))
        return {"ok": True, "dim": state["model"].dim,
                "load_seconds": round(time.monotonic() - started, 3)}
    if op == "embed":
        model = state.get("model")
        if model is None:
            return {"ok": False, "error": "the model is not loaded"}
        texts = [str(s) for s in req.get("texts") or []]
        started = time.monotonic()
        vecs = model.embed(texts, bool(req.get("query"))) if texts else None
        raw = b"" if vecs is None else _to_bytes(vecs)
        return {"ok": True, "dim": model.dim, "count": len(texts),
                "seconds": round(time.monotonic() - started, 3),
                "vectors": base64.b64encode(raw).decode()}
    return {"ok": False, "error": f"unknown request {op!r}"}


# Returns: The float32 tensor's values as little-endian bytes, without numpy.
def _to_bytes(vecs) -> bytes:
    import array

    a = array.array("f", vecs.flatten().tolist())
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


# Reads requests until "quit" or the end of stdin, answering each.
def main() -> int:
    state: dict = {}
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _answer({"ok": False, "error": "the request was not JSON"})
            continue
        if not isinstance(req, dict) or req.get("op") == "quit":
            break
        try:
            _answer(handle(req, state))
        except MemoryError:
            _answer({"ok": False, "error": "it ran out of its memory limit"})
            return 1
        except Exception as exc:  # noqa: BLE001 - every failure becomes the answer line
            _answer({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
            if "model" not in state:
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
