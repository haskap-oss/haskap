# harness/providers/models_dev.py
# Purpose: Reads the pinned models.dev snapshot (config/models-dev.json, MIT) for a listed model's
#   context, output limit, prices, release date and what it takes in; never fetched at runtime.
# Used by: harness.providers.client_models (the facts shown beside a model a client lists),
#   harness.record.prices (a price models.yaml's prices.yaml does not have, labelled as the
#   snapshot's), tests/providers/test_client_models.py.
#
# The snapshot is refreshed by scripts/models_dev_snapshot.py. It is metadata only: whether a
# model can be used is what the connection's own client or provider lists
# (harness.providers.client_models), never this file. It is held, and read, in Rust
# (harness/platform/shared/native/src/providers/models_dev.rs).

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from harness.platform import native

_RULES = native.part("models_dev")

PATH = Path(__file__).resolve().parents[2] / "config" / "models-dev.json"


# Returns: The snapshot document (its ``get(key)`` gives what it has for key), an empty one when the
#   file is missing or unreadable.
@lru_cache(maxsize=1)
def snapshot():
    try:
        return _RULES.Snapshot(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _RULES.Snapshot("{}")


# Returns: The day the snapshot was fetched ("" without one).
def fetched() -> str:
    return str(snapshot().get("fetched") or "")


# Returns: models.dev's record of ``model`` (a reference "family/id", or a bare id with
#   ``family``), or None. OpenRouter's ids carry their own "vendor/model" after "openrouter/".
def record(model: str, family: str = "") -> dict | None:
    return _RULES.record(snapshot(), model, family)


# Returns: What Haskap shows of a model from its record: {"context", "max_output", "released",
#   "price": {"input", "output"} (USD per million tokens), "caps" (tool_calls, vision as
#   Haskap names them), "source"}; {} without a record.
def facts(model: str, family: str = "") -> dict:
    r = record(model, family)
    return _RULES.facts(r, f"models.dev snapshot {fetched()}") if r else {}
