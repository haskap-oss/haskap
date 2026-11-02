# harness/providers/openrouter.py
# Purpose: Bounds OpenRouter requests to explicit model routing within Haskap's approved token budget.
# Used by: harness.runtime.proxy.

"""Explicit OpenRouter model routing within Haskap's approved token budget."""

from __future__ import annotations


def bound_request(
    doc: dict, price, *, input_tokens: int = 0, one_hour: bool = False
) -> dict:
    """Keep model identity and token prices bounded; no server-side paid tools.

    OpenRouter may fail over between hosts of the same model. It must not pick
    a different model (which could also invalidate independent review), drop
    required parameters, or use a provider above the run's pinned price ceiling.
    """
    from harness.catalog import capabilities

    ref = "openrouter/" + str(doc.get("model") or "")
    if ref not in capabilities.models_on("openrouter") or price is None:
        raise ValueError(
            "Choose an explicit supported OpenRouter model with a pinned price."
        )
    for field in (
        "models",
        "route",
        "plugins",
        "web_search_options",
        "preset",
        "transforms",
    ):
        if doc.get(field):
            raise ValueError(
                f"OpenRouter {field} is not covered by this run's model and token allowance."
            )
    if doc.get("modalities") not in (None, ["text"]):
        raise ValueError("This OpenRouter connection supports text output only.")
    if any(
        not isinstance(t, dict) or t.get("type") != "function"
        for t in doc.get("tools") or []
    ):
        raise ValueError(
            "Only Haskap's client-side function tools are covered by this allowance."
        )

    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, dict):
            if value.get("type") in (
                "input_audio",
                "audio",
                "file",
                "input_file",
                "video_url",
            ):
                raise ValueError(
                    "OpenRouter audio, file and video charges are not modelled by this allowance."
                )
            for item in value.values():
                check(item)

    check(doc.get("messages", []))
    input_rate, output_rate = price.bound_rates(input_tokens, one_hour=one_hour)
    out = dict(doc)
    out["provider"] = {
        "require_parameters": True,
        "allow_fallbacks": True,
        "max_price": {
            "prompt": input_rate * 1_000_000,
            "completion": output_rate * 1_000_000,
            "request": 0,
            "image": 0,
        },
    }
    # Preserve the complete history; no automatic middle-out transformation.
    out["transforms"] = []
    return out
