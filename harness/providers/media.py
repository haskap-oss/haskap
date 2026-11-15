# harness/providers/media.py
# Purpose: Declares the media services a catalog entry reaches through Haskap's proxy (OpenAI Images, fal.ai, Replicate, ElevenLabs): their request paths, what each request costs before it is sent, what the provider reports it cost, and the URLs in answers that must point back at the proxy.
# Used by: harness.runtime.media_proxy, adapters/_shared/media_env.py, tests/providers/test_media_proxy.py.
# Pure declarations and arithmetic: no network, no keys. The proxy path of every media
# request starts with its service's prefix ("/fal/queue/...", "/replicate/v1/...",
# "/elevenlabs/v1/...") so one proxy address serves them all; OpenAI Images keeps the
# OpenAI API's own paths (/images/generations, /images/edits) on the OpenAI connection, so
# the OpenAI SDK pointed at the proxy for models reaches it unchanged.
# Each documented path is one Operation of a kind: SYNC (answered with the media: priced
# and charged at once), SUBMIT (an asynchronous job: its price is reserved at submission
# and settled when it completes), POLL and RESULT (a job's status and output: free, and
# where the job is settled), CANCEL, INFO (a free listing) and FILE (an output file
# downloaded from the service's file host, with no key). Anything else is refused.
# Sources (read 2026-11-13): fal.ai/docs/model-endpoints/queue,
# fal.ai/docs/documentation/model-apis/common-parameters, replicate.com/docs/reference/http,
# replicate.com/docs/topics/billing, elevenlabs.io/docs/api-reference/introduction,
# developers.openai.com/api/docs/guides/image-generation.

from __future__ import annotations

import base64
import math
import re
from dataclasses import dataclass, field
from typing import Any

SYNC, SUBMIT, POLL, RESULT, CANCEL, INFO, FILE = (
    "sync", "submit", "poll", "result", "cancel", "info", "file")
# The kinds that cost money: priced and reserved before they are sent.
BILLED = frozenset({SYNC, SUBMIT})

# OpenAI Images on the OpenAI API connection (developers.openai.com/api/docs/guides/
# image-generation): generations and edits; variations are retired.
OPENAI_IMAGES = ("/images/generations", "/images/edits")
# The provider-hosted tool name an entry grant on the OpenAI connection must be allowed
# (harness.runtime.proxy.HOSTED_TOOLS) to make images there.
IMAGE_PERMISSION = "image_generation"


# A media service: the adapter it is reached on, its upstream bases by the proxy path
# prefix that stands for each, and the hosts its output files are downloaded from (no key
# is ever sent there).
@dataclass(frozen=True)
class Service:
    adapter: str
    hosts: dict[str, str]
    file_prefix: str = ""
    file_hosts: tuple[str, ...] = ()
    # What the service calls the key variable its client library reads, and the
    # variable naming its base URL where the client documents one, for media_env.
    key_var: str = ""
    base_var: str = ""


SERVICES: dict[str, Service] = {
    "openai": Service("openai", {"": "https://api.openai.com/v1"},
                      key_var="OPENAI_API_KEY", base_var="OPENAI_BASE_URL"),
    # fal: the queue (asynchronous) and the synchronous runner.
    "fal": Service("fal", {"/fal/queue": "https://queue.fal.run", "/fal/run": "https://fal.run"},
                   file_prefix="/fal/files", file_hosts=("fal.media", "*.fal.media"),
                   key_var="FAL_KEY"),
    "replicate": Service("replicate", {"/replicate/v1": "https://api.replicate.com/v1"},
                         file_prefix="/replicate/files",
                         file_hosts=("replicate.delivery", "*.replicate.delivery"),
                         key_var="REPLICATE_API_TOKEN"),
    "elevenlabs": Service("elevenlabs", {"/elevenlabs": "https://api.elevenlabs.io"},
                          key_var="ELEVENLABS_API_KEY"),
}

# The model ElevenLabs uses when a request names none, by endpoint (its API reference's
# defaults for model_id).
ELEVENLABS_DEFAULT = {"tts": "eleven_multilingual_v2", "dialogue": "eleven_v3",
                      "sound": "eleven_text_to_sound_v2", "music": "music_v1"}

# fal's named image sizes (its image_size enum).
FAL_SIZES = {"square_hd": (1024, 1024), "square": (512, 512), "portrait_4_3": (768, 1024),
             "portrait_16_9": (576, 1024), "landscape_4_3": (1024, 768),
             "landscape_16_9": (1024, 576)}
# Frames a second fal counts a Wan video's length at ("Video seconds are calculated at 16
# frames per second").
FAL_FPS = 16
# GPT Image standard sizes, and the most input tokens one input image is bounded at when
# its size cannot be read (harness.record.prices.image_tokens' cap).
OPENAI_SIZES = ("1024x1024", "1024x1536", "1536x1024")
INPUT_IMAGE_BOUND = 36_000
PARTIAL_IMAGE_TOKENS = 100

_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SEG = re.compile(r"^[A-Za-z0-9._~-]{1,200}$")


# A media request that is not sent, with the status it is answered with and why.
class Refusal(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


# One documented media request: its service, kind, the upstream it goes to (a proxy path
# prefix in Service.hosts, or the file host) and the path appended there (query kept), the
# model it is priced as ("<service>/<model>", "" until read from the body), the job it is
# about, and which of the service's endpoints it is.
@dataclass(frozen=True)
class Operation:
    service: str
    kind: str
    prefix: str
    path: str
    model: str = ""
    job: str = ""
    endpoint: str = ""
    file_host: str = ""


# Returns: The service a grant on ``adapter_id`` reaches, or None.
def service_of(adapter_id: str) -> Service | None:
    return SERVICES.get(adapter_id)


# Returns: Whether ``host`` is one of the service's file hosts ("*.x" matches a subdomain
#   of x, not x itself).
def file_host_allowed(service: Service, host: str) -> bool:
    host = host.lower()
    for pat in service.file_hosts:
        if pat.startswith("*.") and host.endswith(pat[1:]) and host != pat[2:]:
            return True
        if host == pat:
            return True
    return False


# Returns: The path's segments, each checked against a safe shape; raises Refusal 403 for
#   an empty segment, a dot segment or a character outside the shape (nothing such is sent).
def _segments(rest: str) -> list[str]:
    segs = rest.strip("/").split("/") if rest.strip("/") else []
    for s in segs:
        if s in (".", "..") or not _SEG.match(s):
            raise Refusal(403, "route not permitted: a path segment is not one a media "
                               "service documents")
    return segs


# Classifies one request on a grant for ``adapter_id``.
# Inputs: method is the HTTP method; path is the proxy path with its query.
# Returns: The Operation.
# Errors: Refusal (403) for a path or method the service does not document, a Replicate
#   deployment (billed for setup and idle time, which no request's price bounds), or a
#   fal status stream.
def operation(adapter_id: str, method: str, path: str) -> Operation:
    svc = SERVICES.get(adapter_id)
    bare, _, query = path.partition("?")
    q = ("?" + query) if query else ""
    refused = Refusal(403, f"route not permitted: {method} {bare}")
    if svc is None:
        raise refused
    if adapter_id == "openai":
        if method == "POST" and bare in OPENAI_IMAGES:
            return Operation("openai", SYNC, "", bare + q,
                             endpoint="edits" if bare.endswith("edits") else "generations")
        raise refused
    if svc.file_prefix and bare.startswith(svc.file_prefix + "/"):
        segs = _segments(bare[len(svc.file_prefix):])
        if method != "GET" or len(segs) < 2 or not file_host_allowed(svc, segs[0]):
            raise refused
        return Operation(adapter_id, FILE, svc.file_prefix, "/" + "/".join(segs[1:]) + q,
                         file_host=segs[0].lower())
    prefix = next((p for p in sorted(svc.hosts, key=len, reverse=True)
                   if p and (bare == p or bare.startswith(p + "/"))), None)
    if prefix is None:
        raise refused
    segs = _segments(bare[len(prefix):])
    rest = "/" + "/".join(segs)
    if adapter_id == "fal":
        return _fal(method, prefix, segs, rest + q, refused)
    if adapter_id == "replicate":
        return _replicate(method, prefix, segs, rest + q, refused)
    return _elevenlabs(method, prefix, segs, rest + q, refused)


# fal: POST /fal/queue/<model id> submits; GET <app>/requests/<id>/status and
# <app>/requests/<id>, PUT <app>/requests/<id>/cancel; POST /fal/run/<model id> runs at once.
def _fal(method: str, prefix: str, segs: list[str], rest: str, refused: Refusal) -> Operation:
    if "requests" in segs:
        i = segs.index("requests")
        tail = segs[i + 1:]
        if prefix != "/fal/queue" or i < 2 or not tail or not _ID.match(tail[0]):
            raise refused
        job = tail[0]
        if method == "GET" and tail[1:] == ["status"]:
            return Operation("fal", POLL, prefix, rest, job=job)
        if method == "GET" and tail[1:] == []:
            return Operation("fal", RESULT, prefix, rest, job=job)
        if method == "PUT" and tail[1:] == ["cancel"]:
            return Operation("fal", CANCEL, prefix, rest, job=job)
        raise refused
    if method != "POST" or len(segs) < 2:
        raise refused
    model = "fal/" + "/".join(segs)
    return Operation("fal", SUBMIT if prefix == "/fal/queue" else SYNC, prefix, rest,
                     model=model)


# Replicate: POST /v1/models/<owner>/<name>/predictions or /v1/predictions submits; GET
# /v1/predictions/<id> polls (and settles a finished one); POST /v1/predictions/<id>/cancel.
def _replicate(method: str, prefix: str, segs: list[str], rest: str,
               refused: Refusal) -> Operation:
    if segs[:1] == ["deployments"]:
        raise Refusal(403, "Replicate deployments are billed for their setup and idle time, "
                           "which no request's price bounds; not sent")
    if method == "POST" and len(segs) == 4 and segs[0] == "models" and segs[3] == "predictions":
        return Operation("replicate", SUBMIT, prefix, rest,
                         model=f"replicate/{segs[1]}/{segs[2]}")
    if method == "POST" and segs == ["predictions"]:
        return Operation("replicate", SUBMIT, prefix, rest)
    if len(segs) >= 2 and segs[0] == "predictions" and _ID.match(segs[1]):
        if method == "GET" and len(segs) == 2:
            return Operation("replicate", POLL, prefix, rest, job=segs[1])
        if method == "POST" and segs[2:] == ["cancel"]:
            return Operation("replicate", CANCEL, prefix, rest, job=segs[1])
    raise refused


# ElevenLabs: POST /v1/text-to-speech/<voice>[/stream][/with-timestamps], /v1/text-to-dialogue,
# /v1/sound-generation, /v1/music; GET /v1/voices[/<id>] and /v1/models are free listings.
def _elevenlabs(method: str, prefix: str, segs: list[str], rest: str,
                refused: Refusal) -> Operation:
    if segs[:1] != ["v1"]:
        raise refused
    s = segs[1:]
    if method == "GET" and (s in (["voices"], ["models"])
                            or (len(s) == 2 and s[0] == "voices")):
        return Operation("elevenlabs", INFO, prefix, rest)
    if method != "POST":
        raise refused
    if s and s[0] == "text-to-speech" and len(s) >= 2 and s[2:] in (
            [], ["stream"], ["with-timestamps"], ["stream", "with-timestamps"]):
        return Operation("elevenlabs", SYNC, prefix, rest, endpoint="tts")
    for name, endpoint in (("text-to-dialogue", "dialogue"), ("sound-generation", "sound"),
                           ("music", "music")):
        if s == [name]:
            return Operation("elevenlabs", SYNC, prefix, rest, endpoint=endpoint)
    raise refused


# Returns: The model a request is priced as ("<service>/<model>"), from the operation or
#   its body: OpenAI's ``model``; Replicate's ``version`` as "owner/name" or
#   "owner/name:hash"; ElevenLabs' ``model_id`` or its endpoint's default.
# Errors: Refusal (400) when the request names no model the service can be priced by
#   (an OpenAI request without ``model``, a Replicate version given only as a hash).
def model_of(op: Operation, doc: dict) -> str:
    if op.model:
        return op.model
    if op.service == "openai":
        m = str(doc.get("model") or "")
        if not m:
            raise Refusal(400, "an image request must name its model to be priced; not sent")
        return "openai/" + m
    if op.service == "replicate":
        v = str(doc.get("version") or "")
        name = v.split(":", 1)[0]
        if "/" not in name:
            raise Refusal(400, "a Replicate prediction must name its model as owner/name (a "
                               "version hash alone cannot be priced); not sent")
        return "replicate/" + name
    if op.service == "elevenlabs":
        return "elevenlabs/" + str(doc.get("model_id") or ELEVENLABS_DEFAULT[op.endpoint])
    return ""


# What a billed request is reserved at before it is sent: its worst case in USD, the
# units one output counts as and how many outputs, the price tier, and whether any of it
# came from a default rather than the request (its cost is then not fixed by the request).
@dataclass(frozen=True)
class Quote:
    reserve_usd: float
    unit: str
    units: float = 0.0
    count: int = 1
    tier: str = ""
    defaulted: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    # Returns: The quantity the request asks for in its unit (units times outputs).
    @property
    def quantity(self) -> float:
        return self.units * self.count


# Returns: A non-negative number read from v (a number or a numeric string, "5s" too), or None.
def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v) if v >= 0 else None
    if isinstance(v, str):
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$", v)
        return float(m.group(1)) if m else None
    return None


# Returns: How many outputs a request asks for from ``field`` (1 when absent).
# Errors: Refusal (400) for a value that is not a whole number from 1 to 100.
def _count(doc: dict, name: str) -> int:
    v = doc.get(name)
    if v is None:
        return 1
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100:
        raise Refusal(400, f"{name} must be a whole number from 1 to 100 to be priced; not sent")
    return v


# Prices one billed request before it is sent.
# Inputs: op its Operation; doc its JSON body (for Replicate, the prediction with its
#   ``input``); price its MediaPrice; images, for an OpenAI edit, the sizes (w, h; 0 by 0
#   when unreadable) of its input images.
# Returns: The Quote.
# Errors: Refusal (400) when the request asks for something the price table cannot bound
#   (an unpriced quality, an unreadable size, a quantity with no default).
def quote(op: Operation, doc: dict, price, images: list[tuple[int, int]] | None = None) -> Quote:
    if price.unit == "token":
        return _openai_quote(doc, price, images or [])
    inp = doc.get("input") if op.service == "replicate" and isinstance(doc.get("input"), dict) \
        else doc
    tier_value = str(inp.get(price.tier_field) or "") if price.tier_field else ""
    tier = price.tier_of(tier_value or None)
    count, asked = 1, None
    if price.unit == "character":
        asked = float(_characters(op, doc))
        if not asked:
            raise Refusal(400, "the request has no text to speak; not sent")
    elif price.unit == "minute":
        if op.endpoint == "music":
            ms = _number(doc.get("music_length_ms"))
            asked = ms / 60_000 if ms else None
        else:
            sec = _number(doc.get("duration_seconds"))
            asked = sec / 60 if sec else None
    elif price.unit == "megapixel":
        count = _count(inp, "num_images")
        asked = _megapixels(inp.get("image_size"))
    elif price.unit == "image":
        count = _count(inp, "num_outputs" if op.service == "replicate" else "num_images")
        asked = 1.0
    elif price.unit == "video_second":
        asked = _seconds(inp)
    elif price.unit == "gpu_second":
        asked = None
    units, defaulted = price.units_for(asked)
    if units is None:
        raise Refusal(400, f"the request does not say how many {price.unit.replace('_', ' ')}s "
                           f"it makes and {op.model or 'its model'} has no documented most; "
                           "its cost cannot be bounded, so it was not sent")
    reserve = price.cost(units * count, tier)
    return Quote(round(reserve, 6), price.unit, units, count, tier, defaulted)


# Returns: The characters a speech request sends: its ``text``, or the sum of a
#   dialogue's ``inputs[].text``.
def _characters(op: Operation, doc: dict) -> int:
    if op.endpoint == "dialogue":
        return sum(len(str(i.get("text") or "")) for i in doc.get("inputs") or ()
                   if isinstance(i, dict))
    return len(str(doc.get("text") or ""))


# Returns: An image's megapixels rounded up to a whole one, from fal's ``image_size`` (a
#   name or {width, height}); None when absent.
# Errors: Refusal (400) for a size that cannot be read.
def _megapixels(size: Any) -> float | None:
    if size is None:
        return None
    if isinstance(size, str) and size in FAL_SIZES:
        w, h = FAL_SIZES[size]
    elif isinstance(size, dict) and _number(size.get("width")) and _number(size.get("height")):
        w, h = int(_number(size["width"])), int(_number(size["height"]))
    else:
        raise Refusal(400, f"the image size {size!r} cannot be priced; not sent")
    return float(max(1, math.ceil(w * h / 1_000_000)))


# Returns: A video's seconds from ``duration`` (seconds), else ``num_frames`` at
#   ``frames_per_second`` (fal's 16 when not given); None when the request says neither.
def _seconds(inp: dict) -> float | None:
    d = _number(inp.get("duration"))
    if d:
        return d
    frames = _number(inp.get("num_frames"))
    if frames:
        fps = _number(inp.get("frames_per_second")) or FAL_FPS
        return frames / fps
    return None


# Prices a GPT Image request: per image, the published price for its quality ("auto" at
# the highest) at its size (scaled by area past 1024x1024 where the model takes custom
# sizes), plus 100 image output tokens per partial image, times n; plus its input bound:
# the prompt's bytes as text tokens and each input image's tokens (at most
# INPUT_IMAGE_BOUND).
def _openai_quote(doc: dict, price, images: list[tuple[int, int]]) -> Quote:
    from harness.record import prices as prices_mod

    n = _count(doc, "n")
    quality = str(doc.get("quality") or "auto")
    if quality == "auto":
        per = max(price.per_image.values())
    elif quality in price.per_image:
        per = price.per_image[quality]
    else:
        raise Refusal(400, f"quality {quality!r} has no published price for this model; not sent")
    size = str(doc.get("size") or "auto")
    factor = 1.0
    if size != "auto" and size not in OPENAI_SIZES:
        m = re.match(r"^(\d{2,5})x(\d{2,5})$", size)
        if not (m and price.scale_by_area):
            raise Refusal(400, f"size {size!r} has no published price for this model; not sent")
        factor = max(1.0, int(m.group(1)) * int(m.group(2)) / (1024 * 1024))
    partial = _number(doc.get("partial_images")) or 0
    out_usd = (per * factor + partial * PARTIAL_IMAGE_TOKENS
               * price.rates.get("image_out", 0.0) / prices_mod.MTOK) * n
    text = len(str(doc.get("prompt") or "").encode("utf-8")) + prices_mod.BOUND_OVERHEAD
    img_tokens = sum(min(INPUT_IMAGE_BOUND, prices_mod.image_tokens("openai", w, h))
                     for w, h in images)
    in_usd = (text * price.rates.get("text_in", 0.0)
              + img_tokens * price.rates.get("image_in", 0.0)) / prices_mod.MTOK
    return Quote(round(out_usd + in_usd, 6), "token", 1.0, n, quality,
                 detail={"size": size, "input_images": len(images)})


# Returns: The sizes of a request's input images: the PNG or JPEG header of each data URL
#   or base64 string under ``images``/``image``/``mask`` (JSON), (0, 0) for one given by
#   reference or unreadable.
def json_images(doc: dict) -> list[tuple[int, int]]:
    from harness.record import prices as prices_mod

    out = []
    for name in ("images", "image", "mask"):
        v = doc.get(name)
        for item in (v if isinstance(v, list) else [v] if v else []):
            url = item.get("image_url") if isinstance(item, dict) else item
            url = url.get("url") if isinstance(url, dict) else url
            data = str(url or "")
            data = data.split(",", 1)[1] if data.startswith("data:") and "," in data else ""
            out.append(prices_mod._image_size(data) or (0, 0) if data else (0, 0))
    return out


# Returns: The size of an image file's raw bytes (PNG or JPEG header), or (0, 0).
def raw_image_size(blob: bytes) -> tuple[int, int]:
    from harness.record import prices as prices_mod

    return prices_mod._image_size(base64.b64encode(blob[:4096]).decode()) or (0, 0)


# What the provider says a finished request cost, in the price's unit: the quantity, how
# it is known ("reported" by the provider, or "request" when the provider reports none and
# the request fixed it), and the GPT Image token counts when it is priced by tokens.
@dataclass(frozen=True)
class Reported:
    quantity: float | None
    basis: str
    tokens: dict[str, int] = field(default_factory=dict)


# Returns: A response header's value whatever its case, or "".
def _header(headers, name: str) -> str:
    if headers is None:
        return ""
    try:
        v = headers.get(name)
    except AttributeError:
        v = None
    if v is None and hasattr(headers, "items"):
        v = next((x for k, x in headers.items() if str(k).lower() == name.lower()), None)
    return str(v or "")


# Reads what a finished, successful request was billed for.
# Inputs: service the service id; price its MediaPrice; q its Quote; headers and doc the
#   answer that finished it (the job's result, or the sync answer).
# Returns: Reported: fal's X-Fal-Billable-Units; ElevenLabs' character-cost header; GPT
#   Image's usage tokens; Replicate's output count (per image) or metrics.predict_time
#   (per second of hardware). Without such a report, the quantity the request fixed
#   ("request"), or None when the request left it to a default (the reservation stands).
def reported(service: str, price, q: Quote, headers, doc: Any) -> Reported:
    if price.unit == "token":
        u = doc.get("usage") if isinstance(doc, dict) else None
        if not isinstance(u, dict):
            return Reported(None, "none")
        ind = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) \
            else None
        outd = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"),
                                                            dict) else None
        inp, out = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
        tokens = {"text_in": int(ind.get("text_tokens") or 0) if ind else 0,
                  # Input with no breakdown is counted at the higher (image) rate.
                  "image_in": int(ind.get("image_tokens") or 0) if ind else inp,
                  "image_out": int(outd.get("image_tokens") or 0) if outd else out,
                  "text_out": int(outd.get("text_tokens") or 0) if outd else 0}
        return Reported(None, "reported", tokens)
    if service == "fal":
        units = _number(_header(headers, "X-Fal-Billable-Units"))
        if units is not None:
            return Reported(units, "reported")
    elif service == "elevenlabs" and price.unit == "character":
        chars = _number(_header(headers, "character-cost"))
        if chars is not None:
            return Reported(chars, "reported")
    elif service == "replicate" and isinstance(doc, dict):
        if price.unit == "image":
            out = doc.get("output")
            n = len(out) if isinstance(out, list) else (1 if out else 0)
            return Reported(float(n), "reported")
        if price.unit == "gpu_second":
            t = _number((doc.get("metrics") or {}).get("predict_time")
                        if isinstance(doc.get("metrics"), dict) else None)
            if t is not None:
                return Reported(t, "reported")
    if not q.defaulted:
        return Reported(q.quantity, "request")
    return Reported(None, "none")


# A job's state as its service reports it: "running", "succeeded", "failed" or "canceled".
RUNNING, SUCCEEDED, FAILED, CANCELED = "running", "succeeded", "failed", "canceled"


# Returns: The job state an answer reports: fal's status (COMPLETED with no error is
#   succeeded only on its result, which is where its output is), Replicate's status.
def job_state(service: str, kind: str, status: int, doc: Any) -> str:
    if not isinstance(doc, dict):
        return RUNNING
    if service == "fal":
        if kind == RESULT and status == 200:
            return SUCCEEDED
        if kind == RESULT and status >= 500:
            return FAILED
        s = str(doc.get("status") or "").upper()
        if s in ("ERROR", "FAILED") or (s == "COMPLETED" and doc.get("error")):
            return FAILED
        return RUNNING
    s = str(doc.get("status") or "")
    return {"succeeded": SUCCEEDED, "failed": FAILED, "canceled": CANCELED}.get(s, RUNNING)


# Returns: The job id a submission's answer names (fal's request_id, Replicate's id), or "".
def job_id(service: str, doc: Any) -> str:
    if not isinstance(doc, dict):
        return ""
    v = str(doc.get("request_id" if service == "fal" else "id") or "")
    return v if _ID.match(v) else ""


# Rewrites the URLs in an answer that would send the entry around the proxy: the service's
# own API (fal's status_url and response_url, Replicate's urls.get and urls.cancel) to the
# proxy path that stands for it, and its file hosts' output URLs to the proxy's download
# path. ``bases`` maps each proxy prefix to the upstream base used now (a stand-in's in
# tests) besides the official one.
# Returns: The value with its strings rewritten (a new structure; nothing else changes).
def rewrite(service: Service, value: Any, proxy_base: str, bases: dict[str, str]) -> Any:
    pairs = []
    for prefix, official in service.hosts.items():
        for b in {official.rstrip("/"), str(bases.get(prefix) or official).rstrip("/")}:
            pairs.append((b, proxy_base + prefix))
    pairs.sort(key=lambda p: len(p[0]), reverse=True)

    def one(s: str) -> str:
        for b, to in pairs:
            if s == b or s.startswith((b + "/", b + "?")):
                return to + s[len(b):]
        m = re.match(r"^https://([A-Za-z0-9.-]+)(/[^\s]*)$", s)
        if m and service.file_prefix and file_host_allowed(service, m.group(1)):
            return f"{proxy_base}{service.file_prefix}/{m.group(1).lower()}{m.group(2)}"
        return s

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            return one(v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    return walk(value)
