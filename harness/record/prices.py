# harness/record/prices.py
# Purpose: The versioned model price table, pinned per run, and request size measurement.
# Used by: harness.cli, harness.agents.{roles,sdk_stages,spec},
#   harness.github.drafts, harness.record.{budget,resume_preview}, harness.runtime.proxy,
#   harness.subscription.{claude_runtime,kimi_runtime}, harness.workflow.{agents,v4},
#   scripts.live_check.
# Three price sources, in order: config/prices.yaml (prices a person configured and checked
# against the providers' pages, with its version and sources), then the litellm table
# installed with the harness (read from its backup file beside the package, never
# downloaded, and labelled as not checked), then the pinned models.dev snapshot
# (config/models-dev.json, labelled the same way). A model in none has no known price;
# it is never priced at zero by omission.
# A run pins the table it starts with (`pin`): every model it can route to, written once
# to runs/<run>/prices.json. Admission, reservations and each calculated cost in the run
# come from that file, and a resumed run pins its origin's table again rather than
# today's. A calculated cost is token counts times these rates: an estimate of what the
# provider bills, not its invoice. Deterministic: no model, network or SDK imports.

from __future__ import annotations

import base64
import binascii
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG = Path(__file__).resolve().parents[2] / "config" / "prices.yaml"
FILE_NAME = "prices.json"
SCHEMA = 1
MTOK = 1_000_000

# Before a run has recorded a request on a model, one request is estimated at
# this size. The run's own largest request replaces it as soon as there is one.
# Not the worst case: with 1M-token contexts and 128K output limits that is
# $3 and more per request, and no small allowance could start two builders.
FIRST_REQUEST_INPUT = 20_000
FIRST_REQUEST_OUTPUT = 4_000
# Input size from request text, before the provider counts it: 2.5 characters
# a token, below the 3-4 of ordinary source and prose, so it rarely
# understates; images by the providers' published patch rules.
CHARS_PER_TOKEN = 2.5
REQUEST_OVERHEAD = 600          # tool-use system prompt and message framing
# The bound on a request's input, as opposed to the estimate above: one token
# per byte of its JSON text (images excluded), each image at the most its
# provider's published rule can make of it, and a fixed allowance for the
# provider's own framing (Anthropic's tool-use system prompt is 286 to 804
# tokens). One token per byte holds for byte-level tokenizers; Anthropic does
# not publish its tokenizer, so each answer is checked against its bound.
BOUND_OVERHEAD = 1_500
# Below this many output tokens a request is not worth sending: it is refused
# rather than sent with a limit too small to answer in.
MIN_OUTPUT = 4_096
# The output limit a request is given when it sets none: no configured model
# emits more (litellm's table, 2026-10-03).
DEFAULT_OUTPUT_LIMIT = 128_000


# Reads HASKAP_MAX_OUTPUT_TOKENS: the most output tokens one model request may ask for.
# Returns: The value as an int, or None when it is unset or not a positive whole number.
#   Callers apply it: harness.runtime.proxy gives an API request the smaller of this, its
#   own limit and what the allowance covers; harness.agents.roles caps a role's output
#   with it; harness.subscription.claude_runtime and kimi_runtime pass it through a
#   setting their runtime documents. With no value, each answer's limit is its model's own.
def owner_output_bound() -> int | None:
    from harness.paths import env

    raw = (env("MAX_OUTPUT_TOKENS", "") or "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None
# Pricing a request can ask for that the table does not model; such a request
# is not sent, since its cost could not be bounded from the table.
UNMODELLED = {"speed": {"fast"}, "service_tier": {"priority"},
              "inference_geo": {"us", "eu"}}


# USD per million tokens, by category.
@dataclass(frozen=True)
class Rates:
    input: float
    output: float
    cache_read: float
    cache_write_5m: float
    cache_write_1h: float

    # Returns: The rates keyed by category name.
    def as_dict(self) -> dict[str, float]:
        return {"input": self.input, "cache_write_5m": self.cache_write_5m,
                "cache_write_1h": self.cache_write_1h, "cache_read": self.cache_read,
                "output": self.output}


# One request's token counts. `prompt` is all input, cached included; `cache_read`,
# `cache_write` (5-minute) and `cache_write_1h` are parts of it; `output` includes
# reasoning tokens.
@dataclass(frozen=True)
class Usage:
    prompt: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cache_write_1h: int = 0

    # Input tokens neither read from nor written to the prompt cache (at least 0).
    @property
    def uncached(self) -> int:
        return max(0, self.prompt - self.cache_read - self.cache_write - self.cache_write_1h)

    # Input plus output tokens.
    @property
    def tokens(self) -> int:
        return self.prompt + self.output


# One model's price: base rates, the source label, and an optional long-context tier
# that applies when a request's input is above `above` tokens.
@dataclass(frozen=True)
class Price:
    rates: Rates
    source: str
    long_context: Rates | None = None
    above: int = 0                  # input tokens above which `long_context` applies

    # Returns: The long-context rates when prompt_tokens is above `above` and a tier exists,
    #   else the base rates.
    def rates_for(self, prompt_tokens: int) -> Rates:
        if self.long_context is not None and self.above and prompt_tokens > self.above:
            return self.long_context
        return self.rates

    # Returns: The calculated USD cost of one request from its usage, at the tier its input reaches.
    def cost(self, usage: Usage) -> float:
        r = self.rates_for(usage.prompt)
        return (usage.uncached * r.input + usage.cache_read * r.cache_read
                + usage.cache_write * r.cache_write_5m + usage.cache_write_1h * r.cache_write_1h
                + usage.output * r.output) / MTOK

    # Returns: The USD cost of a request of this size, every input token at the higher of
    #   the input and 5-minute cache-write rates.
    def estimate(self, input_tokens: int, output_tokens: int) -> float:
        r = self.rates_for(input_tokens)
        return (input_tokens * max(r.input, r.cache_write_5m) + output_tokens * r.output) / MTOK

    # Returns: (input, output) USD per token for a request's worst case: the highest input
    #   rate that can apply (the 1-hour cache-write rate too when one_hour is set) and the
    #   output rate, at the long-context tier when input_tokens reaches it. The tier prices
    #   the whole request, so a request just under it costs less, never more.
    def bound_rates(self, input_tokens: int, *, one_hour: bool = False) -> tuple[float, float]:
        r = self.rates_for(input_tokens)
        rate_in = max(r.input, r.cache_write_5m, r.cache_write_1h if one_hour else 0.0)
        return rate_in / MTOK, r.output / MTOK

    # Returns: The price as stored in prices.json (read back by from_dict).
    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {**self.rates.as_dict(), "source": self.source}
        if self.long_context is not None:
            out["long_context"] = {"above": self.above, **self.long_context.as_dict()}
        return out

    # Builds a price from its stored form; a long-context tier without `above` is ignored.
    # Returns: The Price, or None when the input or output rate is missing or not above 0.
    @classmethod
    def from_dict(cls, d: dict[str, Any], source: str = "") -> Price | None:
        rates = _rates(d)
        if rates is None:
            return None
        lc = d.get("long_context")
        long_rates = _rates(lc) if isinstance(lc, dict) else None
        above = int(lc.get("above") or 0) if isinstance(lc, dict) else 0
        return cls(rates, str(d.get("source") or source), long_rates if above else None, above)


# Returns: v as a float when it is a non-negative int or float (not a bool), else None.
def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and v >= 0 else None


# Builds Rates from a table entry. A cache category the entry leaves out is charged at
#   the input rate, which never understates a read and understates a write only by its premium.
# Returns: Rates, or None unless input and output are both present and above 0.
def _rates(d: Any) -> Rates | None:
    if not isinstance(d, dict):
        return None
    i, o = _num(d.get("input")), _num(d.get("output"))
    if not i or not o:
        return None
    read, w5, w1 = (_num(d.get(k)) for k in ("cache_read", "cache_write_5m", "cache_write_1h"))
    return Rates(input=i, output=o, cache_read=i if read is None else read,
                 cache_write_5m=i if w5 is None else w5, cache_write_1h=i if w1 is None else w1)


# ------------------------------------------------------------------ the tables

# A configured price table: its version, checked date, source pages and model prices.
@dataclass(frozen=True)
class Table:
    version: str
    checked: str
    sources: dict[str, str]
    models: dict[str, Price]


# Reads config/prices.yaml as a Table (cached by path and mtime).
# Returns: The table; an unreadable or invalid file gives an empty table, and a model
#   whose rates are incomplete is left out.
@lru_cache(maxsize=4)
def _configured_at(path: str, mtime: float) -> Table:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        raw = {}
    version = str(raw.get("version") or "")
    label = f"config/prices.yaml {version}".strip()
    models = {}
    for model, v in (raw.get("models") or {}).items():
        p = Price.from_dict(v, label) if isinstance(v, dict) else None
        if p is not None:
            models[str(model)] = Price(p.rates, label, p.long_context, p.above)
    return Table(version, str(raw.get("checked") or ""),
                 {str(k): str(v) for k, v in (raw.get("sources") or {}).items()}, models)


# Returns: The configured price table, read again when the file's mtime changes.
def configured() -> Table:
    try:
        mtime = CONFIG.stat().st_mtime
    except OSError:
        mtime = 0.0
    return _configured_at(str(CONFIG), mtime)


# Returns: litellm's installed model_prices_and_context_window_backup.json (beside the
#   package) as a dict, or {} when litellm or the file is missing or unreadable. Never downloaded.
@lru_cache(maxsize=1)
def _bundled() -> dict:
    found = importlib.util.find_spec("litellm")
    if found is None or not found.origin:
        return {}
    path = Path(found.origin).with_name("model_prices_and_context_window_backup.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# Returns: The installed litellm version, or "unknown".
def _litellm_version() -> str:
    try:
        return importlib.metadata.version("litellm")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


# Looks up `model` in the litellm file by full name, else without its provider prefix,
#   converting per-token costs to per million, with litellm's above-272k-token tier when
#   it lists input and output rates for it.
# Returns: A Price labelled as not checked against the provider, or None when its rates
#   are incomplete.
def _from_bundled(model: str) -> Price | None:
    table = _bundled()
    e = table.get(model) or table.get(model.split("/", 1)[-1]) or {}
    per = {"input": e.get("input_cost_per_token"), "output": e.get("output_cost_per_token"),
           "cache_read": e.get("cache_read_input_token_cost"),
           "cache_write_5m": e.get("cache_creation_input_token_cost"),
           "cache_write_1h": e.get("cache_creation_input_token_cost_above_1hr")}
    d: dict[str, Any] = {k: v * MTOK for k, v in per.items() if isinstance(v, int | float)}
    lc = {"input": e.get("input_cost_per_token_above_272k_tokens"),
          "output": e.get("output_cost_per_token_above_272k_tokens"),
          "cache_read": e.get("cache_read_input_token_cost_above_272k_tokens")}
    if all(isinstance(v, int | float) for v in (lc["input"], lc["output"])):
        d["long_context"] = {"above": 272_000, **{k: v * MTOK for k, v in lc.items()
                                                  if isinstance(v, int | float)}}
    return Price.from_dict(d, f"litellm {_litellm_version()} table installed with the "
                              "harness, not checked against the provider")


# Looks up `model` in the pinned models.dev snapshot (config/models-dev.json, read by
#   harness.providers.models_dev; never downloaded at runtime), its rates already per million.
# Returns: A Price labelled as the snapshot's, not checked against the provider, or None when
#   it has no input and output rate for the model.
def _from_models_dev(model: str) -> Price | None:
    from harness.catalog import capabilities
    from harness.providers import models_dev

    # A model on a subscription connection (glm-coding/…, kimi-code/…) is counted against the
    # plan, never billed per token: models.dev's API price for the same model is not its price.
    head = (model or "").partition("/")[0]
    if head and capabilities.billing_of(head) == "subscription":
        return None
    price = models_dev.facts(model).get("price")
    if not price:
        return None
    d = {"input": price["input"], "output": price["output"],
         **({"cache_read": price["cache_read"]} if "cache_read" in price else {}),
         **({"cache_write_5m": price["cache_write"]} if "cache_write" in price else {})}
    return Price.from_dict(d, f"models.dev snapshot {models_dev.fetched()}, not checked against "
                              "the provider")


# Routes whose own model list gives each model's prices for the key in use (Alibaba Cloud Model
# Studio's List models), read by Haskap's key check (harness.runtime.provider_keys).
PRICED_LISTS = ("qwen",)


# Looks up `model` ("qwen/<id>") in the prices its provider's own list gave for the saved key
#   (provider_keys.offered_prices: the highest of each over every input-length range).
# Returns: A Price labelled as that list's, or None when the route lists no prices or none for it.
def _from_provider_list(model: str) -> Price | None:
    head, _, rest = (model or "").partition("/")
    if head not in PRICED_LISTS or not rest:
        return None
    try:
        from harness.runtime import provider_keys

        got = provider_keys.offered_prices(head).get(rest)
    except Exception:  # noqa: BLE001 - an unreadable record prices nothing
        return None
    if not got:
        return None
    return Price.from_dict({"input": got["input"], "output": got["output"]},
                           "the provider's model list for the saved key (highest range), "
                           "read as US dollars")


# Looks up `model` ("openrouter/<vendor>/<name>") in OpenRouter's whole published price list
#   as Haskap pinned it (config/openrouter-prices.json, harness.providers.openrouter).
# Returns: A Price labelled with the day it was pinned, or None for another route or a model
#   the list has no price for.
def _from_openrouter_list(model: str) -> Price | None:
    if not (model or "").startswith("openrouter/"):
        return None
    from harness.providers import openrouter

    return openrouter.price_of(model)


# The price of a model on the person's own server (the Local model connection): nothing a
# token. Never stored in a price table (a stored price is above $0); the proxy prices a
# local model's requests with it.
OWN_SERVER = Price(Rates(0.0, 0.0, 0.0, 0.0, 0.0), "your own server: no charge")


# Returns: The price for a model from today's tables (configured first, then OpenRouter's pinned
#   list, then litellm, then the models.dev snapshot), or None when unknown. A run charges from its pinned Snapshot instead.
def price_of(model: str) -> Price | None:
    return (configured().models.get(model) or _from_openrouter_list(model)
            or _from_bundled(model) or _from_models_dev(model) or _from_provider_list(model))


# ------------------------------------------------------------------ the snapshot

# The prices one run charges at: every model it can route to, plus the models that had
# no price (`unpriced`). Frozen; `_by_bare` maps a bare model name to its first
# configured full id.
@dataclass(frozen=True)
class Snapshot:
    version: str
    checked: str
    sources: dict[str, str]
    models: dict[str, Price]
    unpriced: tuple[str, ...] = ()
    _by_bare: dict[str, str] = field(default_factory=dict, compare=False, repr=False)

    # Fills the bare-name index from the model ids.
    def __post_init__(self) -> None:
        for m in self.models:
            self._by_bare.setdefault(m.split("/", 1)[-1], m)

    # Returns: The pinned price for a configured id, for "<provider>/<model>", or for the bare
    #   name a provider's request carries ("claude-opus-5" for anthropic/claude-opus-5);
    #   None when none matches.
    def price(self, model: str, provider: str = "") -> Price | None:
        if model in self.models:
            return self.models[model]
        if provider and f"{provider}/{model}" in self.models:
            return self.models[f"{provider}/{model}"]
        full = self._by_bare.get(model.split("/", 1)[-1])
        return self.models.get(full) if full else None

    # Returns: The configured id a request's model name stands for, or "".
    def full_name(self, model: str, provider: str = "") -> str:
        if model in self.models:
            return model
        if provider and f"{provider}/{model}" in self.models:
            return f"{provider}/{model}"
        return self._by_bare.get(model.split("/", 1)[-1], "")

    # Returns: The snapshot as pinned in prices.json, with sorted keys.
    def as_dict(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "version": self.version, "checked": self.checked,
                "sources": dict(sorted(self.sources.items())),
                "models": {m: p.as_dict() for m, p in sorted(self.models.items())},
                "unpriced": sorted(self.unpriced)}

    # Returns: The canonical bytes written to prices.json (sorted-key JSON plus a newline).
    def body(self) -> bytes:
        return (json.dumps(self.as_dict(), indent=1, sort_keys=True) + "\n").encode()

    # The SHA-256 hex digest of `body()`.
    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body()).hexdigest()

    # A display label, "price table <version>".
    @property
    def label(self) -> str:
        return f"price table {self.version or 'unversioned'}"

    # Returns: A Snapshot from its pinned form; models whose price cannot be read are left out.
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        models = {}
        for m, v in (d.get("models") or {}).items():
            p = Price.from_dict(v) if isinstance(v, dict) else None
            if p is not None:
                models[str(m)] = p
        return cls(str(d.get("version") or ""), str(d.get("checked") or ""),
                   dict(d.get("sources") or {}), models, tuple(d.get("unpriced") or ()))


# Returns: Today's prices for `models`: the configured table first, then OpenRouter's pinned
#   list, then the installed litellm table, then the models.dev snapshot; a model in none is listed in `unpriced`.
def snapshot_for(models) -> Snapshot:
    t = configured()
    found, missing = {}, []
    for m in sorted(set(models)):
        p = (t.models.get(m) or _from_openrouter_list(m) or _from_bundled(m)
             or _from_models_dev(m) or _from_provider_list(m))
        if p is None:
            missing.append(m)
        else:
            found[m] = p
    return Snapshot(t.version, t.checked, dict(t.sources), found, tuple(missing))


# Writes the run's price table to <run_dir>/prices.json atomically (temp file, fsync,
#   mode 0644, rename).
# Returns: The snapshot's SHA-256. The digest on the run's `prices_pinned` record binds the
#   file to the run: `pinned` refuses a file that no longer matches it.
# Errors: OSError from the write; the temp file is removed on any failure.
def pin(run_dir: Path, snap: Snapshot) -> str:
    path = Path(run_dir) / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".prices-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(snap.body())
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return snap.sha256


# Reads the table a run pinned.
# Inputs: sha256, when given, must match the file's digest.
# Returns: The Snapshot, or None when the file is missing or unreadable, its digest does
#   not match sha256, or it is not valid JSON.
def pinned(run_dir: Path, sha256: str = "") -> Snapshot | None:
    try:
        body = (Path(run_dir) / FILE_NAME).read_bytes()
    except OSError:
        return None
    if sha256 and hashlib.sha256(body).hexdigest() != sha256:
        return None
    try:
        snap = Snapshot.from_dict(json.loads(body))
    except ValueError:
        return None
    return snap


# Returns: The SHA-256 of today's snapshot for `models`; with no models, of the configured
#   file's bytes ("" when it cannot be read).
def digest(models=None) -> str:
    if models is not None:
        return snapshot_for(models).sha256
    try:
        return hashlib.sha256(CONFIG.read_bytes()).hexdigest()
    except OSError:
        return ""


# ------------------------------------------------------------------ requests

# Returns: A provider response's token counts as Usage, or None when the response carries
#   none (through harness.providers.wire.usage; provider is an adapter id or a wire protocol).
def usage_from_response(provider: str, body: Any) -> Usage | None:
    from harness.providers import wire

    c = wire.usage(provider, body)
    if c is None:
        return None
    return Usage(prompt=c.prompt, cache_read=c.cache_read, cache_write=c.cache_write,
                 cache_write_1h=c.cache_write_1h, output=c.output)


# What a request carries, measured before it is sent. `input_tokens` is an estimate;
# `bound_tokens` is the bound (see BOUND_OVERHEAD); `unmodelled` names pricing options the
# table cannot price (see UNMODELLED).
@dataclass(frozen=True)
class RequestSize:
    model: str
    input_tokens: int
    text_chars: int
    images: tuple[tuple[int, int], ...]
    image_tokens: int
    max_output: int | None
    bound_tokens: int = 0
    text_bytes: int = 0
    one_hour_cache: bool = False
    unmodelled: tuple[str, ...] = ()


# Returns: (width, height) read from the header of base64 PNG or JPEG data, or None when
#   it cannot be decoded or is neither format.
def _image_size(data: str) -> tuple[int, int] | None:
    try:
        head = base64.b64decode(data[:4096] + "=" * (-len(data[:4096]) % 4), validate=False)
    except (binascii.Error, ValueError):
        return None
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if head[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(head):
            if head[i] != 0xFF:
                i += 1
                continue
            marker, size = head[i + 1], int.from_bytes(head[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(head[i + 7:i + 9], "big"), int.from_bytes(head[i + 5:i + 7], "big")
            i += 2 + size
    return None


# Returns: The tokens an image is counted as. Anthropic: 28-pixel patches after scaling the
#   longest side to at most 2576 pixels, capped at 4,784. Other providers: 32-pixel
#   patches times 1.2. An image of unknown size (0 by 0) counts at the most one image can
#   be counted as: 4,784 for Anthropic, 36,000 otherwise.
def image_tokens(provider: str, w: int, h: int) -> int:
    if not w or not h:
        # The most one image can be billed as: Anthropic downscales to 4,784
        # visual tokens; OpenAI refuses an image above 30,000 patches.
        return 4784 if provider == "anthropic" else 36_000
    if provider == "anthropic":
        scale = min(1.0, 2576 / max(w, h, 1))
        w2, h2 = max(1, int(w * scale)), max(1, int(h * scale))
        return min(4784, math.ceil(w2 / 28) * math.ceil(h2 / 28))
    return math.ceil(math.ceil(w / 32) * math.ceil(h / 32) * 1.2)


_DATA_URL = "data:image/"


# Measures a request body before it is sent.
# Inputs: provider selects the image rule; body is the request JSON (a non-dict counts as empty).
# Returns: RequestSize: the input estimate (text without base64 image data at
#   CHARS_PER_TOKEN, plus image tokens, plus REQUEST_OVERHEAD), the bound (bytes of the JSON
#   without image data, plus image tokens, plus BOUND_OVERHEAD), the output limit the
#   request sets (max_tokens, max_output_tokens, max_completion_tokens or
#   generationConfig.maxOutputTokens; None when unset), whether it asks for a 1-hour
#   cache, and any UNMODELLED pricing options it requests.
def measure(provider: str, body: Any) -> RequestSize:
    image_provider = provider
    if provider == "openrouter" and isinstance(body, dict):
        # An aggregator does not change the underlying model's image tokens.
        # The routing provider still chooses the key and upstream endpoint.
        from harness import providers

        image_provider = providers.family_of("openrouter/" + str(body.get("model") or ""))
    chars = 0
    images: list[tuple[int, int]] = []

    # Records one image's size; an unreadable size is recorded as (0, 0).
    def image(data: str) -> None:
        # An image whose size cannot be read is counted at the most one image
        # can be counted as (0 by 0 stands for that; see image_tokens).
        size = _image_size(data)
        images.append(size if size else (0, 0))

    # Counts text characters and collects images (data: URLs, and "data" fields over 256
    #   characters) through the body.
    def walk(v: Any, key: str = "") -> None:
        nonlocal chars
        if isinstance(v, str):
            if v.startswith(_DATA_URL) and ";base64," in v[:64]:
                image(v.split(",", 1)[1])
            elif key == "data" and len(v) > 256:
                image(v)
            else:
                chars += len(v)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)

    # Returns: A copy of the body with image data replaced by "", for the byte bound.
    def strip(v: Any, key: str = "") -> Any:
        if isinstance(v, str):
            return "" if ((v.startswith(_DATA_URL) and ";base64," in v[:64])
                          or (key == "data" and len(v) > 256)) else v
        if isinstance(v, list):
            return [strip(x, key) for x in v]
        if isinstance(v, dict):
            return {k: strip(x, k) for k, x in v.items()}
        return v

    doc = body if isinstance(body, dict) else {}
    walk({k: v for k, v in doc.items() if k != "model"})
    cfg = doc.get("generationConfig") if isinstance(doc.get("generationConfig"), dict) else {}
    limit = (doc.get("max_tokens") or doc.get("max_output_tokens")
             or doc.get("max_completion_tokens") or cfg.get("maxOutputTokens"))
    tokens_img = sum(image_tokens(image_provider, w, h) for w, h in images)
    text_bytes = len(json.dumps(strip(doc), ensure_ascii=False).encode("utf-8"))
    flat = json.dumps(doc)[:2_000_000] if doc else ""
    unmodelled = tuple(f"{k}={doc.get(k)}" for k, bad in UNMODELLED.items()
                       if str(doc.get(k) or "").lower() in bad)
    return RequestSize(model=str(doc.get("model") or ""),
                       input_tokens=math.ceil(chars / CHARS_PER_TOKEN) + tokens_img
                       + REQUEST_OVERHEAD,
                       text_chars=chars, images=tuple(images), image_tokens=tokens_img,
                       max_output=int(limit) if isinstance(limit, int | float) else None,
                       bound_tokens=text_bytes + tokens_img + BOUND_OVERHEAD,
                       text_bytes=text_bytes, one_hour_cache='"ttl": "1h"' in flat,
                       unmodelled=unmodelled)
