# harness/runtime/native_media.py
# Purpose: Pictures and speech an entry's own tools make on a provider's native API, through
#   Haskap's proxy on that provider's key (a tool route to it on the run's grant), at the pinned
#   prices of config/media-prices.yaml:
#   * Z.ai's image generation (POST /api/paas/v4/images/generations: GLM-Image, CogView) on the
#     GLM API key, per image;
#   * Alibaba Cloud Model Studio's (DashScope's) multimodal generation (POST /api/v1/services/
#     aigc/multimodal-generation/generation: Qwen-Image pictures per image, Qwen-TTS speech per
#     character) and CosyVoice speech synthesis (POST /api/v1/services/audio/tts/
#     SpeechSynthesizer, also as server-sent events) on the Qwen API key, per character.
#   Each request is read for what it may cost (its model, pictures asked for and given, its
#   text's characters as the provider counts them), refused unsent for a model with no pinned
#   price, and charged from its answer (the pictures it made; the characters it read).
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), tests/providers/test_native_media.py.

from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native

PRICES_FILE = Path(__file__).resolve().parents[2] / "config" / "media-prices.yaml"
# The routes, by provider: (path, kind, the provider endpoint's own path the proxy's path is
# relative to: _forward's strip_base).
ROUTES = {
    "glm": {"/api/paas/v4/images/generations": "image"},
    "qwen": {"/api/v1/services/aigc/multimodal-generation/generation": "multimodal",
             "/api/v1/services/audio/tts/SpeechSynthesizer": "speech"},
}
STRIP = {"glm": "/api/paas/v4", "qwen": "/compatible-mode/v1"}
# The client headers passed on, by provider (DashScope's server-sent events switch).
HEADERS = {"qwen": ("X-DashScope-SSE",)}
_IDEOGRAPH = re.compile(r"[⺀-⿟々〇〡-〩㐀-䶿一-鿿"
                        r"豈-﫿\U00020000-\U0003134f]")
_TAG = re.compile(r"<[^>]{0,500}>")


class MediaError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return native.yaml(PRICES_FILE.read_text(encoding="utf-8")) or {}


# Returns: The kind of native media route ``route`` is on ``provider`` ("image",
#   "multimodal", "speech"), or "".
def kind_of(provider: str, route: str) -> str:
    return ROUTES.get(provider, {}).get(route, "")


# Returns: The characters ``text`` is billed as on DashScope: an ideograph as 2, everything else
#   as 1, SSML tags not counted.
def billed_chars(text: str) -> int:
    plain = _TAG.sub("", text) if "<speak" in text else text
    return len(plain) + len(_IDEOGRAPH.findall(plain))


def _price(rows: dict, model: str):
    if model in rows:
        return float(rows[model])
    name = next((m for m in sorted(rows, key=len, reverse=True) if model.startswith(m + "-")),
                None)
    return float(rows[name]) if name else None


# One request, read: its model, whether it makes pictures or speech, how many pictures it asks
# for and gives, its billed characters, and the most it may cost.
@dataclass(frozen=True)
class Request:
    model: str
    kind: str          # "image" | "speech"
    images: int
    given: int
    chars: int
    worst: float
    unit: float        # one picture's price, or one character's
    unit_given: float  # one given picture's


# Returns: The Request in ``body`` on ``provider``'s route of kind ``kind``, priced for
#   ``region`` ("" or "global": International; "cn": China).
# Errors: MediaError for a body that cannot be read, a model with no pinned price, or a count
#   past the bounds.
def read(provider: str, kind: str, body: bytes, region: str = "") -> Request:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError) as exc:
        raise MediaError("the request is not JSON") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("model"), str) or not doc["model"]:
        raise MediaError("the request names no model")
    model = doc["model"]
    t = table().get(provider) or {}
    reg = "cn" if region == "cn" else "global"
    if provider == "glm":
        unit = _price(t.get("per_image") or {}, model)
        if unit is None:
            raise MediaError(f"no price is pinned for the picture model {model}")
        return Request(model, "image", 1, 0, 0, unit, unit, 0.0)
    params = doc.get("parameters") if isinstance(doc.get("parameters"), dict) else {}
    given_input = doc.get("input") if isinstance(doc.get("input"), dict) else {}
    if kind == "multimodal" and model.startswith(("qwen-image", "wanx", "wan2")):
        unit = _price((t.get("per_image") or {}).get(reg) or {}, model)
        if unit is None:
            raise MediaError(f"no price is pinned for the picture model {model}")
        n = params.get("n", 1)
        if not isinstance(n, int) or not 1 <= n <= int(t.get("max_images") or 6):
            raise MediaError("a picture request asks for 1 to "
                             f"{int(t.get('max_images') or 6)} pictures")
        given = 0
        for msg in given_input.get("messages") or []:
            for part in (msg.get("content") if isinstance(msg, dict) else None) or []:
                given += isinstance(part, dict) and "image" in part
        unit_given = _price((t.get("per_input_image") or {}).get(reg) or {}, model) or 0.0
        return Request(model, "image", n, given, 0, n * unit + given * unit_given, unit,
                       unit_given)
    rate = _price((t.get("per_10k_chars") or {}).get(reg) or {}, model)
    if rate is None:
        raise MediaError(f"no price is pinned for the speech model {model}")
    text = given_input.get("text")
    if not isinstance(text, str) or not text:
        raise MediaError("a speech request names its text")
    chars = billed_chars(text)
    if chars > int(t.get("max_chars") or 20000):
        raise MediaError("a speech request's text is too long")
    return Request(model, "speech", 0, 0, chars, chars * rate / 10_000, rate / 10_000, 0.0)


def _docs(out: bytes) -> list[dict]:
    try:
        doc = json.loads(out)
        return [doc] if isinstance(doc, dict) else []
    except (ValueError, TypeError):
        pass
    found = []
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("data:"):
            try:
                ev = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(ev, dict):
                found.append(ev)
    return found


# Returns: How many pictures answer ``doc`` made (its usage's count, else the pictures it
#   lists), or None when it does not say.
def _made(doc: dict) -> int | None:
    usage = doc.get("usage") if isinstance(doc.get("usage"), dict) else {}
    for k in ("image_count", "images"):
        if isinstance(usage.get(k), int):
            return usage[k]
    if isinstance(doc.get("data"), list):                     # Z.ai's
        return len(doc["data"])
    out = doc.get("output") if isinstance(doc.get("output"), dict) else None
    if out is None:
        return None
    n = 0
    for c in out.get("choices") or []:
        for part in ((c.get("message") or {}).get("content") or []) if isinstance(c, dict) else []:
            n += isinstance(part, dict) and "image" in part
    return n


# Returns: What answer ``out`` (status ``status``) to ``req`` costs: the pictures it made, or the
#   characters it read (its usage's count where it gives one); 0 for an answer that made
#   nothing; its worst case when it does not say.
def cost(req: Request, status: int, out: bytes) -> float:
    docs = _docs(out)
    if status != 200:
        return 0.0
    if req.kind == "image":
        made = next((m for m in (_made(d) for d in docs) if m is not None), None)
        if made is None:
            return req.worst
        return made * req.unit + req.given * req.unit_given
    chars = None
    for d in docs:
        usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        if isinstance(usage.get("characters"), int):
            chars = max(chars or 0, usage["characters"])
    return (req.chars if chars is None else chars) * req.unit
