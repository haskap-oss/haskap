# harness/runtime/gemini.py
# Purpose: Haskap's Gemini route: an entry's own Gemini client (google-genai, LangChain's, any
#   that speaks Google's native Gemini API) reaching generateContent and streamGenerateContent
#   through Haskap's proxy on the run's grant, paid by the Gemini API key connection whatever
#   the run's own connection is. A request is read for its model (from its path), its input
#   (text, pictures and audio parts), its output limit and whether it asks for Google Search
#   grounding; it is reserved at its worst case from the pinned prices (config/prices.yaml's
#   gemini/<model> text rates, config/gemini-prices.yaml's audio input, picture output and
#   search prices) inside the run's spending limit, its output limit written in
#   generationConfig.maxOutputTokens as the reservation covers, its searches counted against
#   the run's search limit and recorded, and charged from the usageMetadata Gemini reports.
#   Text-to-speech models (their output is audio) and picture models are priced the same way.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), harness.entries.search_service
#   (hosted_used for "gemini"), tests/providers/test_gemini_route.py.

from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.platform import native

PROTOCOL = "gemini"
PAYER = "gemini"
# Its native API's paths (a version, then models/<model>:<method>).
PATH = re.compile(r"^/(v1beta|v1)/models/([A-Za-z0-9._-]{1,120}):"
                  r"(generateContent|streamGenerateContent)$")
EXTRAS_FILE = Path(__file__).resolve().parents[2] / "config" / "gemini-prices.yaml"
CONNECT = ("This entry's Gemini features are paid by a Gemini API key, and none is connected: "
           "connect one in Settings, Models, to use them.")
SEARCH_TOOLS = ("googleSearch", "google_search", "googleSearchRetrieval",
                "google_search_retrieval")


class GeminiError(ValueError):
    pass


# A request that asks for what its cost cannot be bounded by: refused unsent (403).
class GeminiUnbounded(GeminiError):
    pass


@functools.lru_cache(maxsize=1)
def extras() -> dict:
    return native.yaml(EXTRAS_FILE.read_text(encoding="utf-8")) or {}


# Returns: The pinned text price of ``model`` (config/prices.yaml's gemini/<model>, else
#   config/gemini-prices.yaml's), or None when neither prices it.
def price_of(model: str):
    from harness.record import prices

    got = prices.price_of(f"gemini/{model}")
    if got is not None:
        return got
    row = (extras().get("models") or {}).get(model)
    return prices.Price.from_dict(row, "config/gemini-prices.yaml") if isinstance(row, dict) \
        else None


# Returns: (version, model, method, streamed) of a Gemini path, or None for another path.
def parse_path(path: str):
    m = PATH.match(path.split("?", 1)[0])
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3), m.group(3) == "streamGenerateContent"


@dataclass(frozen=True)
class Request:
    model: str
    text_chars: int
    images: int
    audio_parts: int
    max_output: int
    grounded: bool
    doc: dict


# Returns: The request in ``body`` for ``model``, read.
# Errors: GeminiError for a body that is not a JSON object.
def read(model: str, body: bytes) -> Request:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError) as exc:
        raise GeminiError("the request is not JSON") from exc
    if not isinstance(doc, dict):
        raise GeminiError("the request is not a JSON object")
    chars = images = audio = 0
    parts = []
    for c in doc.get("contents") or []:
        if isinstance(c, dict):
            parts += [p for p in c.get("parts") or [] if isinstance(p, dict)]
    si = doc.get("systemInstruction") or doc.get("system_instruction")
    if isinstance(si, dict):
        parts += [p for p in si.get("parts") or [] if isinstance(p, dict)]
    for p in parts:
        if isinstance(p.get("text"), str):
            chars += len(p["text"])
        blob = p.get("inlineData") or p.get("inline_data") or p.get("fileData") \
            or p.get("file_data")
        if isinstance(blob, dict):
            kind = str(blob.get("mimeType") or blob.get("mime_type") or "")
            if kind.startswith("audio/"):
                audio += 1
            else:
                images += 1
        if isinstance(p.get("functionResponse"), dict) or isinstance(p.get("functionCall"),
                                                                     dict):
            chars += len(json.dumps(p))
    chars += len(json.dumps(doc.get("tools") or []))
    cfg = doc.get("generationConfig") or doc.get("generation_config") or {}
    limit = cfg.get("maxOutputTokens", cfg.get("max_output_tokens")) if isinstance(cfg, dict) \
        else None
    grounded = any(isinstance(t, dict) and any(k in t for k in SEARCH_TOOLS)
                   for t in doc.get("tools") or [])
    return Request(model=model, text_chars=chars, images=images, audio_parts=audio,
                   max_output=int(limit) if isinstance(limit, int) and limit > 0 else 0,
                   grounded=grounded, doc=doc)


# Returns: (input tokens at most, its input rate per token, the output rate per token, the most
#   one search costs, how many searches it is reserved for) for ``req`` at text price ``price``.
def bounds(price, req: Request) -> tuple[int, float, float, float, int]:
    x = extras()
    per_image = int(x.get("max_tokens_per_image") or 2000)
    tokens = req.text_chars + (req.images + req.audio_parts) * per_image
    rates = price.rates_for(tokens)
    mine = (x.get("models") or {}).get(req.model) or {}
    rate_in = max(rates.input, float(mine.get("audio_input") or 0.0)) / 1e6
    rate_out = max(rates.output, float(mine.get("image_output") or 0.0),
                   float(mine.get("video_output") or 0.0)) / 1e6
    n = int(x.get("searches_per_request") or 5) if req.grounded else 0
    return tokens, rate_in, rate_out, search_price(req.model), n


# Returns: What one Google Search grounding costs for ``model`` (Gemini 2.5's per grounded
#   prompt, newer models' per search).
def search_price(model: str) -> float:
    s = extras().get("search_usd") or {}
    return float(s.get("gemini-2.5") if model.startswith("gemini-2.") else s.get("gemini-3"))


# Returns: (output limit to send) ``limit`` written into the request's generationConfig.
def with_output_limit(req: Request, limit: int) -> bytes:
    doc = dict(req.doc)
    key = "generationConfig" if "generation_config" not in doc else "generation_config"
    cfg = dict(doc.get(key) or {})
    cfg.pop("max_output_tokens", None)
    cfg["maxOutputTokens"] = int(limit)
    doc[key] = cfg
    return json.dumps(doc).encode()


# Returns: The usageMetadata of an answer (a whole one, or a stream's last that carries one).
def usage_of(doc: Any) -> dict | None:
    if isinstance(doc, dict) and isinstance(doc.get("usageMetadata"), dict):
        return doc["usageMetadata"]
    return None


# Returns: An answer's tokens by modality: {"TEXT": n, ...} from a usageMetadata details list.
def _by_modality(rows: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows or []:
        if isinstance(r, dict):
            k = str(r.get("modality") or "TEXT").upper()
            out[k] = out.get(k, 0) + int(r.get("tokenCount") or 0)
    return out


# Returns: What ``usage`` (usageMetadata) costs for ``model`` at text price ``price``: its
#   input (audio at the audio rate, cached at the cache rate, at the tier its prompt reaches),
#   its output and thinking at the output rate, and pictures and video it made at their rates.
def cost(price, model: str, usage: dict) -> float:
    prompt = int(usage.get("promptTokenCount") or 0)
    cached = int(usage.get("cachedContentTokenCount") or 0)
    rates = price.rates_for(prompt)
    mine = (extras().get("models") or {}).get(model) or {}
    ins = _by_modality(usage.get("promptTokensDetails"))
    audio_in = ins.get("AUDIO", 0)
    audio_rate = float(mine.get("audio_input") or rates.input)
    plain = max(prompt - cached - audio_in, 0)
    outs = _by_modality(usage.get("candidatesTokensDetails"))
    made = int(usage.get("candidatesTokenCount") or 0)
    image_out = outs.get("IMAGE", 0)
    image_rate = float(mine.get("image_output") or rates.output)
    video_out = outs.get("VIDEO", 0)
    video_rate = float(mine.get("video_output") or rates.output)
    thoughts = int(usage.get("thoughtsTokenCount") or 0)
    return (plain * rates.input + cached * rates.cache_read + audio_in * audio_rate
            + (max(made - image_out - video_out, 0) + thoughts) * rates.output
            + image_out * image_rate + video_out * video_rate) / 1e6


# Returns: (how many Google searches an answer ran, what they asked) from its candidates'
#   groundingMetadata (webSearchQueries); a Gemini 2.5 answer grounded at all counts once (it
#   is billed per grounded prompt). (None, []) for a doc that is not an answer.
def searches_of(doc: Any, model: str = "") -> tuple[int | None, list[dict]]:
    if not isinstance(doc, dict):
        return None, []
    queries: list[str] = []
    grounded = False
    for c in doc.get("candidates") or []:
        g = c.get("groundingMetadata") if isinstance(c, dict) else None
        if isinstance(g, dict):
            grounded = True
            queries += [str(q) for q in g.get("webSearchQueries") or []]
    found = [{"query": q, "urls": []} for q in dict.fromkeys(queries)]
    if model.startswith("gemini-2.") and grounded:
        return 1, found
    return len(found), found


# A stream's answer read as it passes (server-sent events, ``alt=sse``): its last usage and
# everything its candidates' grounding said, as one answer for searches_of and usage_of.
class StreamRead:
    def __init__(self) -> None:
        self._buf = b""
        self.usage: dict | None = None
        self.grounding: list[dict] = []
        self.ended = False

    def feed(self, data: bytes) -> None:
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            try:
                ev = json.loads(line[5:].strip())
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if isinstance(ev.get("usageMetadata"), dict):
                self.usage = ev["usageMetadata"]
            for c in ev.get("candidates") or []:
                if isinstance(c, dict):
                    if isinstance(c.get("groundingMetadata"), dict):
                        self.grounding.append(c["groundingMetadata"])
                    if c.get("finishReason"):
                        self.ended = True

    # Returns: The stream as one answer: its usage and its grounding.
    def answer(self) -> dict:
        return {"usageMetadata": self.usage or {},
                "candidates": [{"groundingMetadata": g} for g in self.grounding]}


# ------------------------------------------------------------------ its other resources
# Google's Interactions API (an interaction: a model's answer, Gemini's text-to-speech among
# them, POST /<version>/interactions) and its Voices API (a designed voice and its sample, POST
# /<version>/voices; listing and reading voices), as google-genai's client.interactions and
# client.voices call them (godogen's speech and voice design). Making one is reserved at its
# worst case and charged from the usage its answer reports; reading, listing, cancelling or
# deleting one runs no model and costs nothing.
RESOURCE = re.compile(r"^/(v1beta|v1|v1alpha)/(interactions|voices)"
                      r"(?:/([A-Za-z0-9._-]{1,200}))?(:cancel)?$")
# The most output tokens one made voice's sample is reserved at, beside its prompt.
VOICE_SAMPLE_TOKENS = 4000
# Text-to-speech output, reserved per character of the text it reads (well above speech's
# rate of audio tokens per character).
TTS_TOKENS_PER_CHAR = 8


# Returns: (its kind, "interactions" or "voices"; the id it names, or ""; whether it cancels)
#   of a path on one of these resources, or None for another path.
def resource_of(path: str):
    m = RESOURCE.match(path.split("?", 1)[0])
    if not m:
        return None
    return m.group(2), m.group(3) or "", bool(m.group(4))


# Returns: The text of every text part in ``value`` (a string, a part, or lists of them).
def _texts(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_texts(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(_texts(v) for k, v in value.items()
                         if k in ("text", "content", "input", "parts", "prompted"))
    return ""


# Returns: The length of every string in ``value`` that is not text (inline media, a mime type, a
#   link): a token is never shorter than one byte, so it bounds what they are billed at.
def _rest(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(_rest(v) for v in value)
    if isinstance(value, dict):
        return sum(_rest(v) for k, v in value.items()
                   if not (k in ("text", "content", "input", "parts", "prompted")
                           and isinstance(v, str)))
    return 0


# Returns: (its model, its input's characters, the most output tokens it is reserved at) of a
#   made interaction or voice's request ``doc``; what is not text counts by its size.
# Errors: GeminiError for a request that names no model; GeminiUnbounded for an interaction that
#   pulls in an earlier one's history (previous_interaction_id), calls a hosted tool, or runs in
#   the background (its answer carries no usage), whose cost cannot be bounded.
def made_bounds(kind: str, doc: dict) -> tuple[str, int, int]:
    x = extras()
    cap = int(x.get("default_max_output") or 65536)
    if kind == "voices":
        voice = doc.get("voice") if isinstance(doc.get("voice"), dict) else {}
        model, chars = str(voice.get("model") or ""), len(_texts(voice.get("prompted")))
        chars += _rest({k: v for k, v in voice.items() if k != "model"})
        out = VOICE_SAMPLE_TOKENS + TTS_TOKENS_PER_CHAR * chars
    else:
        if doc.get("previous_interaction_id"):
            raise GeminiUnbounded("an interaction that continues an earlier one "
                                  "(previous_interaction_id) pulls in its history, so its cost "
                                  "cannot be bounded; not sent")
        if doc.get("tools"):
            raise GeminiUnbounded("an interaction with tools (hosted tools are billed beyond "
                                  "their tokens) cannot be bounded in cost; not sent")
        if doc.get("background"):
            raise GeminiUnbounded("a background interaction's answer carries no usage, so its "
                                  "cost cannot be bounded; not sent")
        model = str(doc.get("model") or "")
        chars = (len(_texts(doc.get("input"))) + _rest(doc.get("input"))
                 + len(_texts(doc.get("system_instruction"))) + _rest(doc.get("system_instruction")))
        cfg = doc.get("generation_config") or doc.get("generationConfig") or {}
        asked = cfg.get("max_output_tokens") if isinstance(cfg, dict) else None
        fmt = doc.get("response_format")
        audio = isinstance(fmt, dict) and fmt.get("type") == "audio"
        out = (int(asked) if isinstance(asked, int) and asked > 0
               else 1000 + TTS_TOKENS_PER_CHAR * chars if audio else cap)
    model = model.removeprefix("models/")
    if not model:
        raise GeminiError("it names no model")
    return model, chars, min(out, cap)


# Returns: (input tokens, output tokens with its thinking) of a made interaction's or voice's
#   answer ``doc`` (its usage), or None when it reports none.
def made_usage(doc: Any) -> tuple[int, int] | None:
    u = doc.get("usage") if isinstance(doc, dict) else None
    if not isinstance(u, dict):
        return None
    return (int(u.get("total_input_tokens") or 0),
            int(u.get("total_output_tokens") or 0) + int(u.get("total_thought_tokens") or 0))
