# harness/providers/models_dev.py
# Purpose: Reads the pinned models.dev snapshot (config/models-dev.json, MIT) for a listed model's
#   context, output limit, prices, release date and what it takes in; never fetched at runtime.
# Used by: harness.providers.client_models (the facts shown beside a model a client lists),
#   harness.record.prices (a price models.yaml's prices.yaml does not have, labelled as the
#   snapshot's), tests/providers/test_client_models.py.
#
# The snapshot is refreshed by scripts/models_dev_snapshot.py. It is metadata only: whether a
# model can be used is what the connection's own client or provider lists
# (harness.providers.client_models), never this file.

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "config" / "models-dev.json"
# Haskap's model family (the part before "/" in a model reference) -> models.dev provider id.
PROVIDER = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openrouter",
            "kimi": "moonshotai", "kimi-code": "moonshotai", "glm": "zai", "glm-coding": "zai"}


# Returns: The snapshot document, or {} when the file is missing or unreadable.
@lru_cache(maxsize=1)
def snapshot() -> dict:
    try:
        doc = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The day the snapshot was fetched ("" without one).
def fetched() -> str:
    return str(snapshot().get("fetched") or "")


# Returns: models.dev's record of ``model`` (a reference "family/id", or a bare id with
#   ``family``), or None. OpenRouter's ids carry their own "vendor/model" after "openrouter/".
def record(model: str, family: str = "") -> dict | None:
    head, _, rest = model.partition("/")
    if not rest:
        head, rest = family, model
    pid = PROVIDER.get(head)
    provs = snapshot().get("providers") or {}
    models = ((provs.get(pid) or {}).get("models") or {}) if pid else {}
    got = models.get(rest)
    return dict(got) if isinstance(got, dict) else None


# Returns: What Haskap shows of a model from its record: {"context", "max_output", "released",
#   "price": {"input", "output"} (USD per million tokens), "caps" (tool_calls, vision as
#   Haskap names them), "source"}; {} without a record.
def facts(model: str, family: str = "") -> dict:
    r = record(model, family)
    if not r:
        return {}
    lim, cost = r.get("limit") or {}, r.get("cost") or {}
    caps = [c for c, on in (("tool_calls", r.get("tool_call")),
                            ("vision", "image" in (r.get("input") or []))) if on]
    out = {"context": lim.get("context"), "max_output": lim.get("output"),
           "released": r.get("release_date") or "", "caps": caps,
           "source": f"models.dev snapshot {fetched()}"}
    if isinstance(cost.get("input"), int | float) and isinstance(cost.get("output"), int | float):
        out["price"] = {"input": cost["input"], "output": cost["output"],
                        **({"cache_read": cost["cache_read"]}
                           if isinstance(cost.get("cache_read"), int | float) else {}),
                        **({"cache_write": cost["cache_write"]}
                           if isinstance(cost.get("cache_write"), int | float) else {})}
    return out
