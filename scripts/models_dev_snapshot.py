# scripts/models_dev_snapshot.py
# Purpose: Refreshes config/models-dev.json, the dated snapshot of models.dev (MIT) that gives a
#   listed model its context, prices and release date; Haskap never fetches models.dev at runtime.
# Used by: a person or a release step, by hand: `python scripts/models_dev_snapshot.py`
#   (or `--from FILE` for an api.json already downloaded). Read by harness.providers.models_dev.
#
# Only the providers Haskap connects to are kept (KEEP: Anthropic, OpenAI, OpenRouter, Moonshot AI
# for Kimi, Z.ai for GLM), and of each model only the fields Haskap shows or prices with (FIELDS).
# The file says where it came from, its licence and the day it was fetched. Nothing else reads the
# network; the output is sorted so a refresh's diff shows only what changed.

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request
from pathlib import Path

URL = "https://models.dev/api.json"
OUT = Path(__file__).resolve().parents[1] / "config" / "models-dev.json"
# models.dev provider id -> kept as is (harness.providers.models_dev maps Haskap's families).
KEEP = ("anthropic", "openai", "openrouter", "moonshotai", "zai")
FIELDS = ("name", "description", "family", "release_date", "knowledge", "attachment", "reasoning",
          "tool_call", "open_weights")


# Returns: The kept part of one models.dev model record.
def _model(m: dict) -> dict:
    out = {k: m[k] for k in FIELDS if k in m}
    lim = m.get("limit") if isinstance(m.get("limit"), dict) else {}
    out["limit"] = {k: lim[k] for k in ("context", "input", "output") if isinstance(lim.get(k), int)}
    cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
    out["cost"] = {k: cost[k] for k in ("input", "output", "cache_read", "cache_write")
                   if isinstance(cost.get(k), int | float)}
    mods = m.get("modalities") if isinstance(m.get("modalities"), dict) else {}
    out["input"] = [str(x) for x in mods.get("input") or []]
    return out


# Returns: The snapshot document built from models.dev's api.json ``data``.
def snapshot(data: dict, fetched: str) -> dict:
    providers = {}
    for pid in KEEP:
        p = data.get(pid)
        if not isinstance(p, dict):
            continue
        models = p.get("models") if isinstance(p.get("models"), dict) else {}
        providers[pid] = {"name": str(p.get("name") or pid),
                          "models": {str(k): _model(v) for k, v in sorted(models.items())
                                     if isinstance(v, dict)}}
    return {"source": URL, "licence": "MIT (https://github.com/sst/models.dev)",
            "fetched": fetched, "providers": providers}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from", dest="src", default="", help="an api.json already downloaded")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    if args.src:
        raw = Path(args.src).read_bytes()
    else:
        req = urllib.request.Request(URL, headers={"User-Agent": "haskap-models-snapshot"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
    doc = snapshot(json.loads(raw), dt.datetime.now(dt.UTC).date().isoformat())
    Path(args.out).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    n = sum(len(p["models"]) for p in doc["providers"].values())
    print(f"{args.out}: {n} models from {len(doc['providers'])} providers, fetched {doc['fetched']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
