# adapters/browser_use_adapter/shim/haskap_browser_use_run.py
# Purpose: Runs browser-use (catalog_upstream/browser-use, unmodified) once, headless, through its
#   documented Python API inside the entry's jail: Agent(task, llm=..., browser=Browser(
#   cdp_url=...), workspace=...).run(max_steps=..., timeout=...). Its browser is the one
#   Haskap started for the run in a jail of its own, reached only through Haskap's browser
#   relay at HASKAP_BROWSER_CDP (harness.runtime.browser_relay); its model is the run's, at
#   Haskap's proxy with the run's grant token: its OpenAI-compatible client (ChatOpenAI with a
#   base_url, Chat Completions) on every connection, or, for an Anthropic model on an API key,
#   Pydantic AI's Anthropic model on its Anthropic client, at the proxy the same way. Its own
#   web search (Agent(web_search=True), the search() its model may call) is answered by
#   Haskap's search service when the run has a search grant (HaskapWebSearch: each search
#   recorded and held to the run's search limit, as every entry's is), in place of Browser
#   Use's paid search service, which needs its key: the same search() in the same shape.
#   With ``browser: cloud`` (its options' "browser") its browser is its own default, a Browser
#   Use Cloud browser on the person's account (Browser() with its cloud options), reached
#   through the run's one way out (its adapter sets it up).
#   With ``browser: chrome`` it is the Chrome the person has open, through Haskap's relay to it
#   (haskap_browser_use_chrome.py).
#   Its secret values (Agent(sensitive_data=...)) come from --sensitive (a JSON mapping the
#   adapter wrote): the model types each with type_secret("name") and only ever sees
#   <secret:name>; the values travel to the REPL worker over that worker's loopback channel.
#   With an answer schema its answer has that shape (Agent(output_model_schema=...); answer.json);
#   with a tools file its model may call the person's own tools (haskap_browser_use_tools.py); with
#   "chat" the person is asked on the run's page what to do next after each answer, and it goes on in
#   the same browser and conversation (Agent.add_new_task), until they end it.
#   Writes its answer (result.md) and its record (run.json: status, steps, usage, error,
#   downloads, searches, browser) to the outputs folder.
#   It says on its output as each of browser-use's steps begins (_say_steps), one plain line each,
#   which Haskap's live graph reads (manifest.yaml signals).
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


# browser-use's search() (browser_use/search.py WebSearch: called with a query, an optional
# number of results and category; answers {"results": [...]}), answered by Haskap's search
# service on the run's search grant (adapters/_shared/search_env.py), every search recorded by
# Haskap. ``preflight`` finds nothing to check, and nothing is charged (``charges``): the
# run's searches are Haskap's.
def _search_error(words: str) -> Exception:
    from browser_use.search import SearchError

    return SearchError(words)


class HaskapWebSearch:
    def __init__(self) -> None:
        self.url = os.environ["HASKAP_SEARCH_URL"]
        self.token = os.environ["HASKAP_SEARCH_TOKEN"]
        self.charges: list[float] = []
        self.searches: list[dict] = []

    def __call__(self, query, num_results=None, category=None) -> dict:
        import urllib.error
        import urllib.request

        if not isinstance(query, str) or not query.strip():
            raise _search_error("search(query) needs text.")
        body = {"query": query.strip()[:500], "max_results": int(num_results or 5)}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                doc = json.loads(r.read())
        except urllib.error.HTTPError as e:
            self.searches.append({"query": query, "results": []})
            words = ("this run's searches are used up" if e.code == 429
                     else f"Haskap's search answered HTTP {e.code}")
            raise _search_error(f"Search failed: {words}.") from None
        except (OSError, ValueError) as e:
            raise _search_error(f"Search failed: {e}") from None
        hits = [{"title": h.get("title") or "", "url": h.get("url") or "",
                 "content": h.get("snippet") or ""}
                for h in doc.get("results") or [] if isinstance(h, dict)]
        self.searches.append({"query": query, "results": [h["url"] for h in hits]})
        return {"results": hits}

    def preflight(self) -> None:
        return None


# Has each of browser-use's steps say that it begins, in this process: each model request (the
#   first, or one that reads what the last cell gave), each cell and each of the person's own tools
#   (``own``, their names, known once they are read) it decided on, its delivery and its judge's request.
def _say_steps(own: set[str]) -> None:
    from browser_use.agent import loop, service

    ran: list[bool] = []
    ask, use = loop.BrowserLoop.before_model_request, loop.BrowserLoop.wrap_tool_execute
    deliver, judge = loop.check_delivery, service.judge_run

    # Before a model request.
    async def before_model_request(self, ctx, request_context):
        print("Reading the output of its cell" if ran else "Choosing its first step", flush=True)
        return await ask(self, ctx, request_context)

    # Before a tool its model called.
    async def wrap_tool_execute(self, ctx, *, call, tool_def, args, handler):
        if call.tool_name in {"python", *own} and not ctx.deps.finalizing:
            if ran:
                print("Chose its next step", flush=True)
            ran.append(True)
            print(f"Using your tool {call.tool_name}" if call.tool_name in own
                  else "Running a cell in the browser", flush=True)
        return await use(self, ctx, call=call, tool_def=tool_def, args=args, handler=handler)

    # Before its answer is checked and delivered.
    def check_delivery(ctx, value):
        print("Delivering its answer", flush=True)
        return deliver(ctx, value)

    # Before its one judging request.
    async def judge_run(*args, **kwargs):
        print("Judging the run", flush=True)
        return await judge(*args, **kwargs)

    loop.BrowserLoop.before_model_request = before_model_request
    loop.BrowserLoop.wrap_tool_execute = wrap_tool_execute
    loop.check_delivery, service.judge_run = check_delivery, judge_run


# The choice that ends a conversation asked on the run's page.
END_CHAT = "End the chat"
# The longest question Haskap asks a person (harness.entries.ask_person.MAX_QUESTION).
MAX_QUESTION = 4000


# Asks the person, on the run's page, what to do next after ``answer``.
# Returns: Their words, "" when they end the conversation or give none.
def _next_task(answer: str) -> str:
    sys.path.append(os.environ.get("HASKAP_SHARED", ""))
    import haskap_ask_mcp

    print("Asking you what to do next", flush=True)
    asked = "What should it do next?"
    if len(answer) > MAX_QUESTION - 200:
        answer = answer[:MAX_QUESTION - 200] + "... (the whole answer is in result.md)"
    got = haskap_ask_mcp.ask(f"{answer}\n\n{asked}", [END_CHAT], True)
    said = str(got.get("answer") or "").strip() if got.get("answered") else ""
    return "" if said == END_CHAT else said


async def _run(args) -> int:
    from browser_use import Agent, Browser

    own: set[str] = set()
    _say_steps(own)

    task = Path(args.task).read_text(encoding="utf-8").strip()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    search = HaskapWebSearch() if os.environ.get("HASKAP_SEARCH_URL") else None
    if search is not None:
        # Its search() on Haskap's search service: the Agent's own way to get its search
        # object (Agent._web_search), given Haskap's in place of Browser Use's paid one.
        Agent._web_search = lambda self: search if self.web_search else None
    # Its own options from the task (its adapter checked them): the Browser's, the Agent's.
    given = json.loads(Path(args.options).read_text(encoding="utf-8")) if args.options else {}
    options = dict(given.get("options") or {})
    # Its secret values (its adapter checked their shape): referenced by name in the task, typed
    # with type_secret(), never shown to the model (browser-use redacts them).
    sensitive = (json.loads(Path(args.sensitive).read_text(encoding="utf-8"))
                 if args.sensitive else None)
    browser_opts = {k: options.pop(k) for k in ("allowed_domains", "prohibited_domains",
                                                "block_ip_addresses", "cloud_profile_id",
                                                "cloud_proxy_country_code", "cloud_timeout",
                                                "captcha_solver", "live_view") if k in options}
    if given.get("chat"):
        browser_opts["keep_alive"] = True
    if given.get("answer_schema"):
        from pydantic_ai import StructuredDict

        options["output_model_schema"] = StructuredDict(json.loads(
            Path(given["answer_schema"]).read_text(encoding="utf-8")))
    if given.get("tools_file"):
        from haskap_browser_use_tools import own_tools

        options["tools"] = own_tools(given["tools_file"], str(given.get("tools_way") or ""))
        own |= {t.name for t in options["tools"].functions}
    kind = options.pop("browser", "haskap")
    library = given.get("library") or []
    if library:
        where = Path(args.workspace) / "library"
        note = ("Files you may upload (upload_file with its path): "
                + ", ".join(str(where / n) for n in library) + ".")
        options["extend_system_message"] = "\n\n".join(
            x for x in (options.get("extend_system_message"), note) if x)
    if kind == "chrome":
        import haskap_browser_use_chrome

        print("Asking for your Chrome", flush=True)
        own_browser = await asyncio.to_thread(haskap_browser_use_chrome.browser, **browser_opts)
    else:
        own_browser = (Browser(**browser_opts) if kind == "cloud" else
                       Browser(cdp_url=os.environ["HASKAP_BROWSER_CDP"], **browser_opts))
    agent = Agent(task, llm=model_for(args.model, args.provider), browser=own_browser,
                  workspace=args.workspace, web_search=search is not None,
                  sensitive_data=sensitive, **options)
    said, steps, downloads = [], 0, []
    while True:
        result = await agent.run(max_steps=args.max_steps, timeout=args.timeout)
        final = (result.final_result() or "").strip() or "(browser-use gave no answer)"
        said.append((task, final))
        steps += int(result.steps or 0)
        downloads += [p.name for p in result.downloads]
        (out / "result.md").write_text(
            (final if len(said) == 1 else "\n\n".join(
                f"**You:** {asked}\n\n**browser-use:** {told}" for asked, told in said)) + "\n",
            encoding="utf-8")
        if given.get("answer_schema") and result.is_done():
            (out / "answer.json").write_text(json.dumps(result.structured_output, indent=1,
                                                        default=str) + "\n", encoding="utf-8")
        task = await asyncio.to_thread(_next_task, final) if given.get("chat") else ""
        if not task:
            break
        agent.add_new_task(task)
    if given.get("chat"):
        await agent.browser.stop()
    record = {"status": result.status, "done": bool(result.is_done()),
              "success": result.success, "steps": steps, "tasks": len(said),
              "duration_s": round(float(result.duration_s or 0), 1),
              "usage": dict(result.usage or {}), "error": result.error or "",
              "downloads": downloads,
              "searches": search.searches if search is not None else [],
              "browser": kind}
    judged = getattr(result, "judgement", None)
    if judged is not None:
        record["judgement"] = {k: getattr(judged, k, None) for k in (
            "success", "failure_reason", "description", "prompt_injection_detected",
            "bot_block_or_captcha_detected")}
    # What it wrote in its workspace (not the Library's copies), kept.
    import shutil

    ws = Path(args.workspace)
    made = [p for p in ws.rglob("*") if p.is_file() and not p.is_symlink()
            and p.relative_to(ws).parts[0] != "library"]
    for p in made:
        dest = out / "files" / p.relative_to(ws)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    record["files"] = sorted(str(p.relative_to(ws)) for p in made)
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
    ap.add_argument("--options", default="")
    ap.add_argument("--sensitive", default="")
    args = ap.parse_args()
    if sys.platform == "win32":
        # browser-harness's daemon socket in the jail's own short temporary folder: Windows
        # has no /tmp, and C:\tmp is not the jail's to write.
        os.environ.setdefault("BH_RUNTIME_DIR", os.path.join(
            os.environ.get("TEMP") or os.environ.get("TMP") or ".", "haskap-bh"))
    try:
        return asyncio.run(_run(args))
    except (ValueError, TypeError, RuntimeError, OSError, ImportError) as exc:
        print(f"browser-use could not run: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
