# scripts/openrouter_prices.py
# Purpose: Writes config/openrouter-prices.json, OpenRouter's whole published price list
#   (GET https://openrouter.ai/api/v1/models?output_modalities=all, public, no key), pinned at
#   the day it was read: each model's prices in US dollars per token (or per request, per
#   image, per search, as OpenRouter gives them), its long-prompt overrides, its output
#   modalities, context and largest output. Read by harness.providers.openrouter and
#   harness.record.prices, so any priced model an entry's tool names on OpenRouter is priced
#   and bounded under the run's spending cap, and any other is refused with a plain reason.
#   Routers whose price is not fixed (a negative price: OpenRouter's auto and fusion routers)
#   are left out, so they are refused.
# Used by: maintainers, when the pinned list moves (never at run time).
#
#   .venv/bin/python scripts/openrouter_prices.py [--from FILE]

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "config" / "openrouter-prices.json"
URL = "https://openrouter.ai/api/v1/models?output_modalities=all"
FIELDS = ("prompt", "completion", "request", "image", "image_output", "image_token",
          "web_search", "internal_reasoning", "input_cache_read", "input_cache_write",
          "input_cache_write_1h", "audio", "audio_output", "input_audio_cache")


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="source", help="a saved copy of the list")
    args = ap.parse_args(argv)
    if args.source:
        doc = json.loads(Path(args.source).read_text(encoding="utf-8"))
    else:
        req = urllib.request.Request(URL, headers={"User-Agent": "Haskap-maintainer"})
        with urllib.request.urlopen(req, timeout=60) as r:
            doc = json.loads(r.read())
    models = {}
    for m in doc.get("data") or []:
        p = m.get("pricing") or {}
        row = {k: _num(p[k]) for k in FIELDS if k in p and _num(p[k]) is not None}
        if any(v < 0 for v in row.values()) or "prompt" not in row or "completion" not in row:
            continue
        over = []
        for o in p.get("overrides") or []:
            if isinstance(o, dict) and isinstance(o.get("min_prompt_tokens"), int):
                o2 = {k: _num(o[k]) for k in FIELDS if k in o and _num(o[k]) is not None}
                if o2 and all(v >= 0 for v in o2.values()):
                    over.append({"min_prompt_tokens": o["min_prompt_tokens"], **o2})
        arch = m.get("architecture") or {}
        top = m.get("top_provider") or {}
        models[m["id"]] = {**row, **({"overrides": over} if over else {}),
                           "output_modalities": list(arch.get("output_modalities") or ["text"]),
                           "context": m.get("context_length"),
                           "max_completion": top.get("max_completion_tokens")}
    out = {"pinned": dt.datetime.now(tz=dt.UTC).date().isoformat(), "source": URL,
           "note": "USD per token, or per request (request), per input image (image), per "
                   "search (web_search), as OpenRouter publishes them.",
           "models": dict(sorted(models.items()))}
    OUT.write_text(json.dumps(out, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(f"{OUT}: {len(models)} priced models, pinned {out['pinned']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
