# harness/runtime/openrouter_images.py
# Purpose: Pictures paid by an OpenRouter key, through Haskap's proxy, at the prices of
#   OpenRouter's pinned list (config/openrouter-prices.json, harness.providers.openrouter):
#   - an entry's OpenAI Images API request (/images/generations, /images/edits), when OpenRouter
#     is the connection that makes images (no OpenAI key): read, sent as one OpenRouter chat
#     request per picture asked for (modalities with "image", the pictures it gives as image
#     parts, its size as an aspect ratio), and the answers given back in the Images API's shape
#     (b64_json pictures, its usage, or the stream's completed events);
#   - OpenRouter's own Image API (POST /images, which a tool reaching openrouter.ai sends when
#     intercepted), passed on as sent.
#   Each is reserved at its worst case (its prompt at a token a character, each picture given
#   and each made at the images table's bounds, config/image-prices.yaml) and charged at the
#   cost OpenRouter reports (usage.cost), else from its usage at the pinned prices.
# Used by: harness.runtime.proxy (_image), tests/providers/test_openrouter_images.py.

from __future__ import annotations

import base64
import email.parser
import email.policy
import json
import time
from dataclasses import dataclass

from harness.providers import openrouter
from harness.runtime import images as images_mod

# OpenRouter's own Image API, as the proxy sees it (openrouter.ai's /api/v1 taken off).
NATIVE_ROUTE = "/images"
# The OpenAI sizes and the aspect ratios OpenRouter's image_config takes for them.
ASPECTS = {"1024x1024": "1:1", "512x512": "1:1", "256x256": "1:1", "1536x1024": "3:2",
           "1024x1536": "2:3", "1792x1024": "16:9", "1024x1792": "9:16"}


class ImageError(ValueError):
    pass


# Returns: The OpenRouter model that makes pictures for an Images API ``model`` (OpenAI's
#   "gpt-image-2" as "openai/gpt-image-2", or a "vendor/name" OpenRouter lists), or "" when the
#   pinned list has no picture model of that name.
def model_for(model: str) -> str:
    for name in ([model] if "/" in model else [f"openai/{model}", model]):
        row = openrouter.listed(name)
        if row is not None and "image" in (row.get("output_modalities") or []):
            return openrouter._base(name)
    return ""


def _bounds() -> tuple[int, int]:
    t = images_mod.table()
    return (int(t.get("max_input_tokens_per_image") or 8192),
            int(t.get("max_output_tokens_per_image") or 16384))


# Returns: The most one picture of ``model`` costs, for a prompt of ``prompt_chars`` characters
#   and ``given`` pictures given: its input at the highest input rate, its per-request and
#   input-picture charges, and the images table's most output tokens a picture at the picture
#   rate.
def worst_one(model: str, prompt_chars: int, given: int) -> float:
    price = openrouter.price_of(model)
    if price is None:
        return 0.0
    most_in, most_out = _bounds()
    tokens = prompt_chars + given * most_in
    rate_in = price.bound_rates(tokens)[0]
    more = openrouter.charges({"model": model, "modalities": ["image"]}, given)
    return tokens * rate_in + more.extra_usd + most_out * more.output_rate


# One Images API request, as OpenRouter chat requests: the model, one chat request per picture
# asked for, and the worst case of each.
@dataclass(frozen=True)
class Plan:
    model: str
    requests: tuple[bytes, ...]
    worst_each: float


def _data_url(content_type: str, data: bytes) -> str:
    return f"data:{content_type or 'image/png'};base64," + base64.b64encode(data).decode()


# Returns: The Plan for Images API request ``req`` (images.read) whose body is ``raw``
#   (``content_type``), to be made by OpenRouter model ``model``.
# Errors: ImageError for what OpenRouter's chat cannot do as asked: a mask, a picture given by
#   file id.
def plan(req, raw: bytes, content_type: str, model: str) -> Plan:
    kind = (content_type or "application/json").split(";", 1)[0].strip().lower()
    pictures: list[str] = []
    if kind == "multipart/form-data":
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw)
        fields: dict[str, str] = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition") or ""
            if part.get_filename() is not None:
                if name == "mask":
                    raise ImageError("a mask is not something OpenRouter's picture models take; "
                                     "an OpenAI API key makes masked edits")
                if name in ("image", "image[]"):
                    pictures.append(_data_url(part.get_content_type(),
                                              part.get_payload(decode=True) or b""))
            else:
                fields[name] = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        prompt, size = fields.get("prompt", ""), fields.get("size", "")
    else:
        try:
            doc = json.loads(raw or b"{}")
        except (ValueError, RecursionError) as exc:
            raise ImageError("an image request is not JSON") from exc
        if not isinstance(doc, dict):
            raise ImageError("an image request is not a JSON object")
        if doc.get("mask"):
            raise ImageError("a mask is not something OpenRouter's picture models take; an "
                             "OpenAI API key makes masked edits")
        given = doc.get("images") if isinstance(doc.get("images"), list) else (
            [doc["image"]] if doc.get("image") else [])
        for g in given:
            url = g if isinstance(g, str) else (g.get("image_url") if isinstance(g, dict)
                                                else None)
            if isinstance(url, dict):
                url = url.get("url")
            if not isinstance(url, str) or not url.startswith(("data:", "https://", "http://")):
                raise ImageError("a picture given by file id cannot be sent to OpenRouter; give "
                                 "it as a data URL or a web address")
            pictures.append(url)
        prompt, size = str(doc.get("prompt") or ""), str(doc.get("size") or "")
    row = openrouter.listed(model) or {}
    text_too = "text" in (row.get("output_modalities") or [])
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": u}} for u in pictures]
    chat: dict = {"model": model, "messages": [{"role": "user", "content": content}],
                  "modalities": ["image", "text"] if text_too else ["image"],
                  "max_tokens": _bounds()[1]}
    if size in ASPECTS:
        chat["image_config"] = {"aspect_ratio": ASPECTS[size]}
    price = openrouter.price_of(model)
    if price is not None:
        chat = openrouter.bound_request(chat, price, input_tokens=len(prompt)
                                        + len(pictures) * _bounds()[0])
    body = json.dumps(chat).encode()
    return Plan(model=model, requests=tuple(body for _ in range(req.n)),
                worst_each=worst_one(model, len(prompt), len(pictures)))


# Returns: What one chat answer ``doc`` cost: what OpenRouter reports, else its usage at
#   ``model``'s pinned prices with its pictures at the picture rate.
def cost_of(model: str, doc) -> float | None:
    reported = openrouter.reported_cost(doc)
    if reported is not None:
        return reported
    from harness.record import prices

    usage = prices.usage_from_response("openrouter", doc)
    if usage is None:
        return None
    return openrouter.cost(openrouter.price_of(model), usage,
                           openrouter.charges({"model": model, "modalities": ["image"]}))


# Returns: The chat answers ``docs`` as an Images API answer (``stream``: its completed events),
#   each picture made as b64_json (a picture given back by address as url), with their usage.
def answer(docs: list[dict], stream: bool) -> bytes:
    data, used_in, used_out = [], 0, 0
    for d in docs:
        u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        used_in += int(u.get("prompt_tokens") or 0)
        used_out += int(u.get("completion_tokens") or 0)
        for c in d.get("choices") or []:
            msg = c.get("message") if isinstance(c, dict) else None
            for img in (msg or {}).get("images") or []:
                url = ((img or {}).get("image_url") or {}).get("url") if isinstance(img, dict) \
                    else None
                if isinstance(url, str) and url.startswith("data:") and "," in url:
                    data.append({"b64_json": url.split(",", 1)[1]})
                elif isinstance(url, str):
                    data.append({"url": url})
    usage = {"input_tokens": used_in, "output_tokens": used_out,
             "total_tokens": used_in + used_out}
    if not stream:
        return json.dumps({"created": int(time.time()), "data": data, "usage": usage}).encode()
    out = b""
    for i, item in enumerate(data):
        ev = {"type": "image_generation.completed", **item,
              **({"usage": usage} if i == len(data) - 1 else {})}
        out += b"event: image_generation.completed\ndata: " + json.dumps(ev).encode() + b"\n\n"
    return out


# OpenRouter's own Image API request (POST /images), read: its model, how many pictures it
# asks for and gives, its prompt's length, and its worst case.
@dataclass(frozen=True)
class Native:
    model: str
    n: int
    given: int
    worst: float


# Returns: The Native request in ``raw``.
# Errors: ImageError for a body that is not a JSON object, a count past the images table's
#   bound, or a model with no pinned picture price.
def read_native(raw: bytes) -> Native:
    try:
        doc = json.loads(raw or b"{}")
    except (ValueError, RecursionError) as exc:
        raise ImageError("an image request is not JSON") from exc
    if not isinstance(doc, dict):
        raise ImageError("an image request is not a JSON object")
    model = model_for(str(doc.get("model") or ""))
    if not model:
        raise ImageError(f"no price is pinned for the picture model {doc.get('model')!r} on "
                         "OpenRouter, so its cost cannot be bounded")
    most = int(images_mod.table().get("max_images_per_request") or 10)
    try:
        n = int(doc.get("n") or 1)
    except (TypeError, ValueError) as exc:
        raise ImageError("an image request's n is not a number") from exc
    if not 1 <= n <= most:
        raise ImageError(f"an image request asks for 1 to {most} pictures, not {n}")
    refs = doc.get("input_references") if isinstance(doc.get("input_references"), list) else []
    prompt = str(doc.get("prompt") or "")
    return Native(model=model, n=n, given=len(refs),
                  worst=n * worst_one(model, len(prompt), len(refs)))


# Returns: What a native Image API answer ``out`` cost: what OpenRouter reports, else None.
def native_cost(out: bytes) -> float | None:
    try:
        return openrouter.reported_cost(json.loads(out))
    except (ValueError, TypeError):
        return None
