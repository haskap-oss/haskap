# harness/runtime/images.py
# Purpose: Images an entry makes, through Haskap's proxy: OpenAI's Images API (/images/generations
#   as JSON, /images/edits as JSON or multipart with the pictures it is given), on the run's
#   grant, paid by the connection that can make images (an OpenAI API key, else an OpenRouter
#   key through harness.runtime.openrouter_images), whatever provider the
#   run's text model is on. Each request is read for its model, how many pictures it asks for and
#   how many it gives, reserved at its worst case from the pinned prices
#   (config/image-prices.yaml) inside the run's API spending limit, and charged from the usage
#   OpenAI reports. Also the words that say which connection pays, and what to connect when none
#   can.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_media.rs), harness.entries.run, harness.ui (an entry's
#   facts), tests/providers/test_images.py.

from __future__ import annotations

import email.parser
import email.policy
import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.platform import native
from harness.ui.words import N_

ROUTES = ("/images/generations", "/images/edits")
PRICES_FILE = Path(__file__).resolve().parents[2] / "config" / "image-prices.yaml"
# The connections that make images, in the order one is chosen, and each one's name.
# An OpenRouter key makes them with OpenRouter's picture models, at the prices of its pinned
# list (harness.runtime.openrouter_images).
PAYERS = ("openai", "openrouter")
PAYER_NAMES = {"openai": "your OpenAI API key", "openrouter": "your OpenRouter key"}
# What an entry says of who pays for its images, by the connection that pays (shown with
# tr_known, in the person's language).
PAYER_WORDS = {
    "openai": N_("Images are paid for by your OpenAI API key, from the run's spending limit."),
    "openrouter": N_("Images are paid for by your OpenRouter key, from the run's spending "
                     "limit."),
}
# What an entry says when no connection that makes images is connected (never silently off).
CONNECT = N_("Images are made with an OpenAI API key or an OpenRouter key, and neither is "
             "connected: connect one in Settings, Model providers, to make images.")


class ImageError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return native.yaml(PRICES_FILE.read_text(encoding="utf-8")) or {}


@dataclass(frozen=True)
class Price:
    model: str
    text_input: float
    cached_input: float
    image_input: float
    image_output: float


# Returns: The pinned price of image model ``model`` on ``payer``, or None.
def price_of(payer: str, model: str) -> Price | None:
    row = (table().get(payer) or {}).get(model)
    if not isinstance(row, dict):
        return None
    return Price(model=f"{payer}/{model}", **{k: float(row[k]) for k in (
        "text_input", "cached_input", "image_input", "image_output")})


# One image request, read: its model, how many pictures it asks for and gives, its prompt's
# length, whether it asks for its answer streamed, and the body to send (with the default model
# named in it when it named none).
@dataclass(frozen=True)
class Request:
    model: str
    n: int
    given: int
    prompt_chars: int
    stream: bool
    body: bytes
    content_type: str


def _boundary(content_type: str) -> str:
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    return m.group(1) if m else ""


# Returns: The image request in ``body`` (JSON, or multipart/form-data as ``content_type``
#   says).
# Errors: ImageError for a body that is neither, or a count past the bound.
def read(body: bytes, content_type: str) -> Request:
    t = table()
    default = str(t.get("default_model") or "gpt-image-2")
    most = int(t.get("max_images_per_request") or 10)
    kind = (content_type or "application/json").split(";", 1)[0].strip().lower()
    if kind == "multipart/form-data":
        boundary = _boundary(content_type)
        if not boundary:
            raise ImageError("a multipart image request names no boundary")
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
        fields: dict[str, str] = {}
        given = 0
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition") or ""
            if part.get_filename() is not None:
                given += name in ("image", "image[]")
            else:
                fields[name] = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        model = fields.get("model", "").strip()
        if not model:
            model = default
            tail = f"--{boundary}--".encode()
            cut = body.rfind(tail)
            if cut < 0:
                raise ImageError("a multipart image request has no closing boundary")
            body = (body[:cut] + f"--{boundary}\r\nContent-Disposition: form-data; "
                    f"name=\"model\"\r\n\r\n{model}\r\n".encode() + body[cut:])
        n, prompt, stream = fields.get("n", "1"), fields.get("prompt", ""), \
            fields.get("stream", "").lower() == "true"
    else:
        try:
            doc = json.loads(body or b"{}")
        except (ValueError, RecursionError) as exc:
            raise ImageError("an image request is not JSON") from exc
        if not isinstance(doc, dict):
            raise ImageError("an image request is not a JSON object")
        if not doc.get("model"):
            doc["model"] = default
            body = json.dumps(doc).encode()
        model = str(doc["model"])
        n, prompt, stream = doc.get("n", 1), str(doc.get("prompt") or ""), \
            doc.get("stream") is True
        images = doc.get("images") if isinstance(doc.get("images"), list) else (
            [doc["image"]] if doc.get("image") else [])
        given = len(images)
        kind = "application/json"
        content_type = "application/json"
    try:
        count = int(n or 1)
    except (TypeError, ValueError) as exc:
        raise ImageError("an image request's n is not a number") from exc
    if not 1 <= count <= most:
        raise ImageError(f"an image request asks for 1 to {most} pictures, not {count}")
    return Request(model=model, n=count, given=given, prompt_chars=len(prompt),
                   stream=stream, body=body, content_type=content_type)


# Returns: The most ``req`` can cost at ``price``: its prompt at a token a character, each
#   picture given and each made at the table's bounds.
def worst_usd(price: Price, req: Request) -> float:
    t = table()
    given = req.given * int(t.get("max_input_tokens_per_image") or 8192)
    made = req.n * int(t.get("max_output_tokens_per_image") or 16384)
    return (req.prompt_chars * price.text_input + given * price.image_input
            + made * price.image_output) / 1e6


# Returns: The usage an image answer reports (a whole answer's ``usage``, or a stream's last
#   completed event's), or None.
def usage_of(out: bytes, stream: bool) -> dict | None:
    if not stream:
        try:
            doc = json.loads(out)
        except (ValueError, TypeError):
            return None
        u = doc.get("usage") if isinstance(doc, dict) else None
        return u if isinstance(u, dict) and u else None
    found = None
    for line in out.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        try:
            ev = json.loads(line[5:].strip())
        except ValueError:
            continue
        if isinstance(ev, dict) and isinstance(ev.get("usage"), dict):
            found = ev["usage"]
    return found


# Returns: What ``usage`` costs at ``price``: text and picture input (cached text at its rate)
#   and the pictures made.
def cost(price: Price, usage: dict) -> float:
    d = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"),
                                                         dict) else {}
    total_in = int(usage.get("input_tokens") or 0)
    image_in = int(d.get("image_tokens") or 0)
    cached = int(d.get("cached_tokens") or 0)
    text_in = int(d.get("text_tokens") if d.get("text_tokens") is not None
                  else max(total_in - image_in, 0))
    return (max(text_in - cached, 0) * price.text_input + cached * price.cached_input
            + image_in * price.image_input
            + int(usage.get("output_tokens") or 0) * price.image_output) / 1e6


# Returns: The connection that pays for images now: the first of PAYERS ``usable(route)``
#   accepts (its key held and its connection allowed to send), or "" for none.
def payer(usable: Any) -> str:
    return next((route for route in PAYERS if usable(route)), "")


# Returns: The connection that would pay for images on this computer now (its key saved and
#   its connection on), or "" for none: what an entry's facts and a run's cost line say.
def connected_payer() -> str:
    from harness.providers import accounts
    from harness.runtime import provider_keys

    def usable(route: str) -> bool:
        try:
            return (accounts.gate_state(route) == "on"
                    and provider_keys.effective_key(route)[1] != "none")
        except Exception:  # noqa: BLE001 - a connection whose state cannot be read pays nothing
            return False

    return payer(usable)


# Returns: The line that says who pays for an entry's images: the connection, or what to
#   connect (English, marked for translators: shown with tr_known).
def payer_words(route: str) -> str:
    if route:
        return PAYER_WORDS.get(route) or (
            f"Images are paid for by {PAYER_NAMES.get(route, route)}, from the run's spending "
            "limit.")
    return CONNECT


# The model the provider's own image tool makes pictures with when a request names none, and
# so the one its pictures are reserved at (OpenAI's Responses API image_generation tool).
HOSTED_MODEL = "gpt-image-2"


# Returns: {"taken": the most pictures one request's image tool may make (the table's
#   max_images_per_request), "price": the most one picture costs at HOSTED_MODEL's pinned
#   price}, or None when it has no pinned price.
def hosted_bound() -> dict | None:
    price = price_of("openai", HOSTED_MODEL)
    if price is None:
        return None
    t = table()
    one = int(t.get("max_output_tokens_per_image") or 16384) * price.image_output / 1e6
    return {"taken": int(t.get("max_images_per_request") or 10), "price": one}


# Returns: How many pictures a Responses answer's image tool made (its image_generation_call
#   items), or None when the answer does not list its output (a stream's tally).
def hosted_made(doc: Any) -> int | None:
    if not isinstance(doc, dict):
        return None
    out = doc.get("output")
    if not isinstance(out, list):
        r = doc.get("response")
        out = r.get("output") if isinstance(r, dict) else None
    if not isinstance(out, list):
        return None
    return sum(1 for item in out if isinstance(item, dict)
               and item.get("type") == "image_generation_call")


# Returns: A run's images from its proxy log (run_dir/proxy.jsonl): {"count" (image requests
#   answered), "usd" (what they cost), "paid_by" (the words naming the connection that paid)},
#   or None for a run that made none.
def run_images(run_dir: Path) -> dict | None:
    try:
        lines = (Path(run_dir) / "proxy.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    count, usd, route = 0, 0.0, ""
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("route") not in ROUTES \
                or int(row.get("status") or 0) != 200:
            continue
        count += 1
        usd += float(row.get("calculated_usd") or 0.0)
        route = str(row.get("provider") or route)
    if not count:
        return None
    return {"count": count, "usd": round(usd, 6),
            "paid_by": f"paid by {PAYER_NAMES.get(route, route)}"}
