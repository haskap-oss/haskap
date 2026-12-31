# harness/record/prices.py
# Purpose: The versioned model price table, pinned per run, and request size measurement.
# Used by: harness.providers.{client_models,openrouter}, harness.providers.search.key_search,
#   harness.record.budget, harness.runtime.{gemini,openrouter_images,proxy},
#   harness.subscription.{claude_runtime,kimi_runtime}, scripts.openrouter_prices.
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

import importlib.metadata
import importlib.util
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from harness.platform import native

# The prices, litellm's table and a request's size are in Rust: src/record/prices.rs in
# harness/platform/shared/native.
_RUST = native.part("prices")

CONFIG = Path(__file__).resolve().parents[2] / "config" / "prices.yaml"
FILE_NAME = "prices.json"
SCHEMA = 1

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
#   own limit and what the allowance covers; harness.subscription.claude_runtime and kimi_runtime pass it through a
#   setting their runtime documents. With no value, each answer's limit is its model's own.
def owner_output_bound() -> int | None:
    from harness.paths import env

    raw = (env("MAX_OUTPUT_TOKENS", "") or "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None
# Pricing a request can ask for that the table does not model; such a request
# is not sent, since its cost could not be bounded from the table.
UNMODELLED = {"speed": {"fast"}, "service_tier": {"priority"},
              "inference_geo": {"us", "eu"}}


# USD per million tokens, by category (input, output, cache_read, cache_write_5m, cache_write_1h);
# as_dict() gives them keyed by category name. Immutable; equal by value.
Rates = _RUST.Rates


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


# One model's price: Price(rates, source, long_context=None, above=0): base rates, the source label,
# and an optional long-context tier that applies when a request's input is above `above` tokens.
# rates_for(prompt_tokens) gives the rates that apply, cost(usage) one request's calculated USD cost,
# estimate(input_tokens, output_tokens) that of a request of this size, bound_rates(input_tokens,
# one_hour=False) its worst case per token as (input, output), as_dict() its form in prices.json,
# which Price.from_dict(d, source="") reads back (None without an input and output rate above 0).
Price = _RUST.Price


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
        raw = yaml.load(Path(path).read_text(encoding="utf-8"),
                        Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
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


# Returns: litellm's installed model_prices_and_context_window_backup.json (beside the package),
#   held in Rust as each model's rates; an empty table when litellm or the file is missing or
#   unreadable. Never downloaded.
@lru_cache(maxsize=1)
def _bundled():
    found = importlib.util.find_spec("litellm")
    if found is None or not found.origin:
        return _RUST.Bundled("{}")
    path = Path(found.origin).with_name("model_prices_and_context_window_backup.json")
    try:
        return _RUST.Bundled(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _RUST.Bundled("{}")


# Returns: The installed litellm version, or "unknown".
@lru_cache(maxsize=1)
def _litellm_version() -> str:
    try:
        return importlib.metadata.version("litellm")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


# Looks up `model` in the litellm file by full name, else without its provider prefix, per million
#   tokens, with litellm's above-272k-token tier when it lists input and output rates for it.
# Returns: A Price labelled as not checked against the provider, or None when its rates
#   are incomplete.
def _from_bundled(model: str) -> Price | None:
    return _bundled().price(model, f"litellm {_litellm_version()} table installed with the "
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
_image_size = _RUST.image_size
# image_tokens(provider, w, h): the tokens an image is counted as. Anthropic: 28-pixel patches after
#   scaling the longest side to at most 2576 pixels, capped at 4,784. Other providers: 32-pixel
#   patches times 1.2. An image of unknown size (0 by 0) counts at the most one image can
#   be billed as: 4,784 for Anthropic, 36,000 otherwise (OpenAI refuses one above 30,000 patches).
image_tokens = _RUST.image_tokens_of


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
    return RequestSize(**_RUST.measure(image_provider, body, _image_size,
                                       (REQUEST_OVERHEAD, BOUND_OVERHEAD, CHARS_PER_TOKEN),
                                       UNMODELLED))
