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

from dataclasses import dataclass
from pathlib import Path

from harness.platform import native

_RULES = native.part("openrouter")
LIST = Path(__file__).resolve().parents[2] / "config" / "openrouter-prices.json"
MTOK = 1_000_000
# Models that decide how many searches one request makes, with no documented bound and no
# parameter that sets one (Perplexity's Sonar Deep Research), and the searches one of their
# requests is reserved at: Haskap's stated ceiling, not the provider's (a request that makes
# more is charged at what OpenRouter reports, marked as past its reservation, and the run's
# spending limit stops the next one).
DEEP_RESEARCH = ("perplexity/sonar-deep-research",)
DEEP_RESEARCH_SEARCHES = 50


# Returns: ``model`` without a routing suffix (":online", ":nitro", ":floor", ":exacto") when the
#   list has it only so.
def _base(model: str) -> str:
    return _RULES.base(str(LIST), model)


# Returns: The pinned list's row for ``model`` (an OpenRouter id, "vendor/name", with or without
#   "openrouter/" before it or a routing suffix after it), or None: not listed, or one of
#   OpenRouter's routers (openrouter/*), which choose the model themselves. The list is read
#   again when its file changes.
def listed(model: str) -> dict | None:
    return _RULES.listed(str(LIST), model)


# Returns: The Price of ``model`` from the pinned list, its long-prompt tier the highest of
#   OpenRouter's overrides from the lowest prompt length any starts at; None when not listed.
def price_of(model: str):
    from harness.record.prices import Price, Rates

    found = _RULES.price_of(str(LIST), model)
    if found is None:
        return None
    rates, top, above, source = found
    return Price(Rates(*rates), source, Rates(*top) if top else None, above)


# Returns: Whether ``model`` searches the web on every request by itself (Perplexity's Sonar
#   models, a ":online" model).
def searches_by_itself(model: str) -> bool:
    return _RULES.searches_by_itself(str(LIST), model)


# Returns: Whether request ``doc`` may make OpenRouter search the web.
def asks_search(doc: dict) -> bool:
    return _RULES.asks_search(str(LIST), doc)


# Plans request ``doc``'s web searches within ``left`` (the most it may make).
# Returns: (the request to send, its searches at most, the most one costs, refusal or "").
#   The openrouter:web_search tool is given max_uses within what is left after the searches
#   made once per request (the web plugin, a ":online" model, web_search_options, a model that
#   searches by itself).
def plan_searches(doc: dict, left: int, run_left: int | None = None
                  ) -> tuple[dict, int, float, str]:
    return _RULES.plan_searches(str(LIST), doc, left, run_left,
                                (DEEP_RESEARCH, DEEP_RESEARCH_SEARCHES))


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
    return Charges(*_RULES.charges(str(LIST), doc, images))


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
    bound = None if price is None else price.bound_rates(input_tokens, one_hour=one_hour)
    return _RULES.bound_request(str(LIST), doc, bound, searches)


# Returns: What OpenRouter reports answer ``doc`` cost in US dollars (usage.cost, with what the
#   provider billed the person's own key for a BYOK request), or None when it reports none.
def reported_cost(doc) -> float | None:
    return _RULES.reported_cost(doc)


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
    n, urls = _RULES.searches_of(doc)
    return n, [{"query": "", "urls": urls[:10]}] if urls else []
