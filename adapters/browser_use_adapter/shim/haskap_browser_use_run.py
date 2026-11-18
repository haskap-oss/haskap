# adapters/browser_use_adapter/shim/haskap_browser_use_run.py
# Purpose: Runs browser-use (catalog_upstream/browser-use, unmodified) once, headless, through its
#   documented Python API inside the entry's jail: Agent(task, llm=..., browser=Browser(
#   cdp_url=...), workspace=...).run(max_steps=..., timeout=...). Its browser is the one
#   Haskap started for the run in a jail of its own, reached only through Haskap's browser
#   relay at HASKAP_BROWSER_CDP (harness.runtime.browser_relay); its model is the run's, at
#   Haskap's proxy with the run's grant token: its OpenAI-compatible client (ChatOpenAI with a
#   base_url, Chat Completions) on every connection, or, for an Anthropic model on an API key,
#   Pydantic AI's Anthropic model on its Anthropic client, at the proxy the same way. Writes
#   its answer (result.md) and its record (run.json: status, steps, usage, error, downloads)
#   to the outputs folder.
# Used by: adapters/browser_use_adapter/runner.py (the entry point's command).
#
# Exit codes: 0 it finished; 3 it ended without finishing (its own error or limit, said in
# run.json); 2 it could not start (its own words on standard error).

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path


# Returns: The model browser-use is given: ``bare`` on its OpenAI-compatible client at the
#   proxy (``provider`` "openai"), or Pydantic AI's Anthropic model at the proxy
#   ("anthropic"); the key is the run's grant token either way.
def model_for(bare: str, provider: str):
    base, token = os.environ["OPENAI_BASE_URL"], os.environ["OPENAI_API_KEY"]
    if provider == "anthropic":
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(bare, provider=AnthropicProvider(api_key=token, base_url=base))
    from browser_use import ChatOpenAI

    return ChatOpenAI(bare, base_url=base, api_key=token)


async def _run(args) -> int:
    from browser_use import Agent, Browser

    task = Path(args.task).read_text(encoding="utf-8").strip()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    agent = Agent(task, llm=model_for(args.model, args.provider),
                  browser=Browser(cdp_url=os.environ["HASKAP_BROWSER_CDP"]),
                  workspace=args.workspace)
    result = await agent.run(max_steps=args.max_steps, timeout=args.timeout)
    final = result.final_result() or ""
    (out / "result.md").write_text((final.strip() or "(browser-use gave no answer)") + "\n",
                                   encoding="utf-8")
    record = {"status": result.status, "done": bool(result.is_done()),
              "success": result.success, "steps": result.steps,
              "duration_s": round(float(result.duration_s or 0), 1),
              "usage": dict(result.usage or {}), "error": result.error or "",
              "downloads": [p.name for p in result.downloads]}
    judged = getattr(result, "judgement", None)
    if judged is not None:
        record["judgement"] = {k: getattr(judged, k, None) for k in (
            "success", "failure_reason", "description", "prompt_injection_detected",
            "bot_block_or_captcha_detected")}
    (out / "run.json").write_text(json.dumps(record, indent=1, default=str) + "\n",
                                  encoding="utf-8")
    return 0 if result.is_done() else 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--provider", choices=("openai", "anthropic"), default="openai")
    ap.add_argument("--max-steps", type=int, default=25)
    ap.add_argument("--timeout", type=float, default=1500)
    args = ap.parse_args()
    try:
        return asyncio.run(_run(args))
    except (ValueError, TypeError, RuntimeError, OSError, ImportError) as exc:
        print(f"browser-use could not run: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
