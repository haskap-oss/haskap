# harness/providers/openrouter.py
# Purpose: Bounds an OpenRouter request to the model it names, at prices Haskap has pinned, inside
#   the run's spending limit: any model on OpenRouter's whole published price list
#   (config/openrouter-prices.json, pinned on the day it was read by
#   scripts/openrouter_prices.py), so the models an entry's own tools name are priced (a model
#   with no pinned price, and OpenRouter's routers, which choose the model themselves, are
#   refused with a plain reason); its per-request and per-input-picture charges and its web
#   searches (the web plugin, a ":online" model, web_search_options, a model that searches on
#   every request, OpenRouter's openrouter:web_search tool) reserved at their worst case, the
#   searches counted against the run's search limit and recorded (harness.entries.search_service);
#   picture output (modalities with "image") reserved whole at the picture rate; and the answer
#   charged at what OpenRouter reports it cost (usage.cost), else from its usage at the pinned
#   prices.
# Used by: harness.runtime.proxy (_admit, _reconcile), harness.entries.search_service
#   (admit_hosted, hosted_used), harness.record.prices (price_of).

"""Explicit OpenRouter model routing within Haskap's approved budget."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

LIST = Path(__file__).resolve().parents[2] / "config" / "openrouter-prices.json"
MTOK = 1_000_000
# Model suffixes that keep the model and change only how OpenRouter routes or searches
# (":online" adds its web plugin); the model's own prices apply.
SUFFIXES = (":online", ":nitro", ":floor", ":exacto")
# What one web search costs at most on each of OpenRouter's search engines (its web search
# pages, read 2026-11-20): (the most per search, each result beyond the included ones, how many
# are included). "native" is the model's own listed web_search price.
ENGINES = {"exa": (0.015, 0.001, 10), "parallel": (0.005, 0.001, 10),
           "perplexity": (0.005, 0.0, 0), "firecrawl": (0.005, 0.0125, 0)}
DEFAULT_RESULTS = 5
# Models that decide how many searches one request makes, with no documented bound and no
# parameter that sets one (Perplexity's Sonar Deep Research), and the searches one of their
# requests is reserved at: Haskap's stated ceiling, not the provider's (a request that makes
# more is charged at what OpenRouter reports, marked as past its reservation, and the run's
# spending limit stops the next one).
DEEP_RESEARCH = ("perplexity/sonar-deep-research",)
DEEP_RESEARCH_SEARCHES = 50
# Content parts whose charges this connection does not price, so their cost cannot be bounded.
UNPRICED_PARTS = ("input_audio", "audio", "file", "input_file", "video_url")
# OpenRouter's own server tools a request may name: its web search (counted and charged per
# search) and its clock (free).
SERVER_TOOLS = ("openrouter:web_search", "openrouter:datetime")


@lru_cache(maxsize=2)
def _read(path: str, mtime: float) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# Returns: The pinned list ({"pinned", "source", "models"}), read again when the file changes;
#   {} when it cannot be read.
def pinned_list() -> dict:
    try:
        mtime = LIST.stat().st_mtime
    except OSError:
        return {}
    return _read(str(LIST), mtime)


# Returns: ``model`` without a routing suffix (SUFFIXES) when the list has it only so.
def _base(model: str) -> str:
    models = pinned_list().get("models") or {}
    if model in models:
        return model
    for s in SUFFIXES:
        if model.endswith(s):
            return model[: -len(s)]
    return model


# Returns: The pinned list's row for ``model`` (an OpenRouter id, "vendor/name", with or without
#   "openrouter/" before it or a routing suffix after it), or None: not listed, or one of
#   OpenRouter's routers (openrouter/*), which choose the model themselves.
def listed(model: str) -> dict | None:
    model = str(model or "")
    if model.startswith("openrouter/") and model.count("/") >= 2:
        model = model.removeprefix("openrouter/")
    if not model or model.startswith("openrouter/"):
        return None
    row = (pinned_list().get("models") or {}).get(_base(model))
    return row if isinstance(row, dict) else None


def _f(row: dict, key: str) -> float:
    v = row.get(key)
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) and v >= 0 else 0.0


def _rates(row: dict):
    from harness.record.prices import Rates

    prompt = _f(row, "prompt")
    write = _f(row, "input_cache_write") or prompt
    return Rates(input=prompt * MTOK,
                 output=max(_f(row, "completion"), _f(row, "internal_reasoning")) * MTOK,
                 cache_read=(_f(row, "input_cache_read") if "input_cache_read" in row
                             else prompt) * MTOK,
                 cache_write_5m=write * MTOK,
                 cache_write_1h=(_f(row, "input_cache_write_1h") or write) * MTOK)


# Returns: The Price of ``model`` from the pinned list, its long-prompt tier the highest of
#   OpenRouter's overrides from the lowest prompt length any starts at; None when not listed.
def price_of(model: str):
    from harness.record.prices import Price

    row = listed(model)
    if row is None:
        return None
    source = f"OpenRouter's published price list, pinned {pinned_list().get('pinned') or '?'}"
    over = [o for o in row.get("overrides") or [] if isinstance(o, dict)
            and isinstance(o.get("min_prompt_tokens"), int)]
    if not over:
        return Price(_rates(row), source)
    top = dict(row)
    for o in over:
        for k, v in o.items():
            if k != "min_prompt_tokens" and isinstance(v, int | float):
                top[k] = max(_f(top, k), float(v))
    above = max(0, min(o["min_prompt_tokens"] for o in over) - 1)
    return Price(_rates(row), source, _rates(top), above)


# Returns: Whether ``model`` searches the web on every request by itself (Perplexity's Sonar
#   models, a ":online" model).
def searches_by_itself(model: str) -> bool:
    model = str(model or "")
    return model.endswith(":online") or _base(model).startswith("perplexity/sonar")


def _web_plugin(doc: dict) -> dict | None:
    for p in doc.get("plugins") or []:
        if isinstance(p, dict) and p.get("id") == "web":
            return p
    return None


def _search_tools(doc: dict) -> list[dict]:
    return [t for t in doc.get("tools") or []
            if isinstance(t, dict) and t.get("type") == "openrouter:web_search"]


# Returns: Whether request ``doc`` may make OpenRouter search the web.
def asks_search(doc: dict) -> bool:
    if not isinstance(doc, dict):
        return False
    return bool(_web_plugin(doc) or _search_tools(doc) or "web_search_options" in doc
                or searches_by_itself(str(doc.get("model") or "")))


# Returns: The most one search costs with ``options`` (engine, max_results) on model row ``row``.
def _per_search(row: dict | None, options: dict) -> float:
    engine = str(options.get("engine") or "auto")
    given = options.get("max_results")
    results = given if isinstance(given, int) and given > 0 else DEFAULT_RESULTS
    native = _f(row or {}, "web_search")

    def priced(name: str) -> float:
        most, each, included = ENGINES[name]
        return most + each * max(0, results - included)

    if engine == "native":
        return native
    if engine in ENGINES:
        return priced(engine)
    # "auto": the model's own search where it has one, else Exa.
    return max(native, priced("exa"))


# Plans request ``doc``'s web searches within ``left`` (the most it may make).
# Returns: (the request to send, its searches at most, the most one costs, refusal or "").
#   The openrouter:web_search tool is given max_uses within what is left after the searches
#   made once per request (the web plugin, a ":online" model, web_search_options, a model that
#   searches by itself).
def plan_searches(doc: dict, left: int, run_left: int | None = None
                  ) -> tuple[dict, int, float, str]:
    model = str(doc.get("model") or "")
    row = listed(model)
    if _base(model) in DEEP_RESEARCH:
        # It decides how many searches it makes, with no documented bound and no parameter
        # that sets one: reserved at Haskap's stated ceiling (DEEP_RESEARCH_SEARCHES), charged
        # at what OpenRouter reports, every search it made recorded.
        n = DEEP_RESEARCH_SEARCHES if run_left is None else min(run_left,
                                                                DEEP_RESEARCH_SEARCHES)
        if n <= 0:
            return doc, 0, 0.0, "this run's web searches are used up; not sent"
        return doc, n, _f(row or {}, "web_search") or ENGINES["perplexity"][0], ""
    plugin = _web_plugin(doc) or {}
    once = 1 if (plugin or "web_search_options" in doc or searches_by_itself(model)) else 0
    price = 0.0
    native = _f(row or {}, "web_search")
    if plugin or model.endswith(":online"):
        price = _per_search(row, plugin)
    if searches_by_itself(model) and not model.endswith(":online"):
        price = max(price, native or ENGINES["perplexity"][0])
    if "web_search_options" in doc:
        price = max(price, native or _per_search(row, {}))
    tools = _search_tools(doc)
    uses = 0
    if tools:
        room = max(0, left - once)
        if room <= 0:
            return doc, 0, 0.0, "this run's web searches are used up; not sent"
        out = dict(doc)
        out["tools"] = []
        for t in doc.get("tools") or []:
            if isinstance(t, dict) and t.get("type") == "openrouter:web_search":
                params = dict(t.get("parameters") or {})
                given = params.get("max_uses")
                params["max_uses"] = min(given, room) if isinstance(given, int) and given > 0 \
                    else room
                total = params.get("max_total_results")
                options = dict(params)
                if isinstance(total, int) and total > 0:
                    options["max_results"] = max(int(params.get("max_results") or 0), total)
                price = max(price, _per_search(row, options))
                t = {**t, "parameters": params}
            out["tools"].append(t)
        doc, uses = out, room
    if once > left:
        return doc, 0, 0.0, "this run's web searches are used up; not sent"
    return doc, once + uses, price, ""


# What a request may cost beyond its tokens at the pinned token rates: its per-request charge
# and its input pictures' (extra_usd), the per-token rate its output may cost (output_rate:
# the picture rate when it may make pictures), the output tokens to reserve whole (whole: a
# request that may make pictures, reserved at its full output limit) and the model's largest
# output as OpenRouter lists it (max_output; 0 when unknown).
@dataclass(frozen=True)
class Charges:
    extra_usd: float = 0.0
    output_rate: float = 0.0
    whole: bool = False
    max_output: int = 0


# Returns: The Charges of request ``doc`` carrying ``images`` input pictures.
def charges(doc: dict, images: int = 0) -> Charges:
    row = listed(str(doc.get("model") or "")) or {}
    offered = row.get("output_modalities") or ["text"]
    pictures = "image" in (doc.get("modalities") or []) or (
        "image" in offered and "text" not in offered)
    out = max(_f(row, "completion"), _f(row, "internal_reasoning"))
    if pictures:
        out = max(out, _f(row, "image_output"), _f(row, "image_token"))
    if "audio" in (doc.get("modalities") or []):
        out = max(out, _f(row, "audio_output"))
    top = row.get("max_completion")
    return Charges(extra_usd=_f(row, "request") + images * _f(row, "image"),
                   output_rate=out, whole=pictures,
                   max_output=int(top) if isinstance(top, int) and top > 0 else 0)


# Bounds request ``doc`` for OpenRouter at ``price`` (the model's pinned Price).
# Inputs: input_tokens and one_hour choose the tier and cache rates its ceiling is set at;
#   searches, whether its web searches were counted and reserved (plan_searches through
#   harness.entries.search_service.admit_hosted).
# Returns: The request to send: OpenRouter told to keep to this model (fail over only between
#   its hosts), the parameters it was sent, and providers at or under the pinned prices.
# Errors: ValueError, in plain words, for a model with no pinned price or one of OpenRouter's
#   routers, model fallbacks, presets or routes, a plugin other than web search, a web search
#   that was not counted, an output modality OpenRouter does not list for the model, a server
#   tool other than SERVER_TOOLS, or audio, file or video input (not priced here).
def bound_request(doc: dict, price, *, input_tokens: int = 0, one_hour: bool = False,
                  searches: bool = False) -> dict:
    model = str(doc.get("model") or "")
    row = listed(model)
    if model.startswith("openrouter/"):
        raise ValueError(f"{model} is one of OpenRouter's routers, which choose the model "
                         "themselves; name the model itself")
    if price is None:
        raise ValueError(f"no price is pinned for {model or 'this model'} on OpenRouter "
                         "(Haskap's copy of OpenRouter's price list), so its cost cannot be "
                         "bounded; not sent")
    for name in ("models", "route", "preset"):
        if doc.get(name):
            raise ValueError(f"OpenRouter {name} lets OpenRouter choose another model, which "
                             "this run's allowance does not cover; name one model")
    if doc.get("transforms"):
        raise ValueError("OpenRouter transforms would change the conversation sent; not sent")
    others = [str(p.get("id") if isinstance(p, dict) else p) for p in doc.get("plugins") or []
              if not (isinstance(p, dict) and p.get("id") == "web")]
    if others:
        raise ValueError(f"the OpenRouter plugins {', '.join(others)} are not priced by this "
                         "run's allowance; not sent")
    if asks_search(doc) and not searches:
        raise ValueError("this request makes OpenRouter search the web, which this entry may "
                         "not do (its searches would not be counted or recorded); not sent")
    wanted = doc.get("modalities")
    if wanted not in (None, ["text"]):
        offered = set((row or {}).get("output_modalities") or ["text"])
        if not isinstance(wanted, list) or not set(wanted) <= offered or not wanted:
            raise ValueError(f"OpenRouter does not list {wanted!r} output for {model}; not sent")
    for t in doc.get("tools") or []:
        kind = t.get("type") if isinstance(t, dict) else None
        if kind != "function" and kind not in SERVER_TOOLS:
            raise ValueError(f"the tool {kind!r} is not covered by this allowance (function "
                             "tools and OpenRouter's web search and clock are)")

    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, dict):
            if value.get("type") in UNPRICED_PARTS:
                raise ValueError("OpenRouter audio, file and video charges are not modelled by "
                                 "this allowance")
            for item in value.values():
                check(item)

    check(doc.get("messages", []))
    input_rate, output_rate = price.bound_rates(input_tokens, one_hour=one_hour)
    if wanted not in (None, ["text"]) or charges(doc).whole:
        # Pictures or speech out: OpenRouter's ceiling on output covers their rate.
        output_rate = max(output_rate, charges(doc).output_rate)
    out = dict(doc)
    out["provider"] = {
        "require_parameters": True,
        "allow_fallbacks": True,
        "max_price": {
            "prompt": input_rate * MTOK,
            "completion": output_rate * MTOK,
            "request": _f(row or {}, "request"),
            "image": _f(row or {}, "image"),
        },
    }
    # Preserve the complete history; no automatic middle-out transformation.
    out["transforms"] = []
    return out


# Returns: What OpenRouter reports answer ``doc`` cost in US dollars (usage.cost, with what the
#   provider billed the person's own key for a BYOK request), or None when it reports none.
def reported_cost(doc) -> float | None:
    usage = doc.get("usage") if isinstance(doc, dict) else None
    if not isinstance(usage, dict):
        return None
    cost = usage.get("cost")
    if not isinstance(cost, int | float) or isinstance(cost, bool) or cost < 0:
        return None
    total = float(cost)
    details = usage.get("cost_details") if isinstance(usage.get("cost_details"), dict) else {}
    upstream = details.get("upstream_inference_cost")
    if usage.get("is_byok") and isinstance(upstream, int | float) and upstream > 0:
        total += float(upstream)
    return total


# Returns: An answer's cost from its token ``usage`` (prices.Usage) at ``price``, its output at
#   ``more``'s output rate where higher, with its per-request and picture charges and its
#   ``searches`` at ``per_search`` each: for an answer OpenRouter reports no cost for.
def cost(price, usage, more: Charges | None, searches: int = 0, per_search: float = 0.0) -> float:
    base = price.cost(usage) if price is not None else 0.0
    if more is not None:
        r = price.rates_for(usage.prompt) if price is not None else None
        rate = (r.output / MTOK) if r is not None else 0.0
        base += usage.output * max(0.0, more.output_rate - rate) + more.extra_usd
    return base + searches * per_search


# Returns: (how many searches OpenRouter reports an answer ``doc`` made, or None when it does
#   not say; what they found: [{"query", "urls"}] from its url_citation annotations).
def searches_of(doc) -> tuple[int | None, list[dict]]:
    if not isinstance(doc, dict):
        return None, []
    usage = doc.get("usage") if isinstance(doc.get("usage"), dict) else {}
    details = usage.get("server_tool_use_details")
    n = details.get("web_search_requests") if isinstance(details, dict) else None
    if n is None:
        # Perplexity's own count, as its models report it.
        n = usage.get("num_search_queries")
    urls = []
    for c in doc.get("choices") or []:
        msg = c.get("message") if isinstance(c, dict) and isinstance(c.get("message"), dict) \
            else {}
        for a in msg.get("annotations") or []:
            if isinstance(a, dict) and a.get("type") == "url_citation":
                u = (a.get("url_citation") or {}).get("url") if isinstance(
                    a.get("url_citation"), dict) else a.get("url")
                if u and str(u) not in urls:
                    urls.append(str(u))
    found = [{"query": "", "urls": urls[:10]}] if urls else []
    return (int(n) if isinstance(n, int) and not isinstance(n, bool) else None), found
