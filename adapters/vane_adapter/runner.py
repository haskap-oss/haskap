# adapters/vane_adapter/runner.py
# Purpose: How Haskap starts Vane (unmodified: its own standalone server, built by its own
#   `next build` at install, run from the installation on its pinned Node) and reads how it
#   ended. Everything is set through Vane's documented configuration: its config file
#   (DATA_DIR/data/config.json, written here before it starts, so its setup screen is never
#   needed) names one model provider, "haskap", of its OpenAI type, at Haskap's proxy with the
#   run's grant token and the run's model (as its chat and its embedding model; in this
#   release only the chat model is asked), and its SearxNG URL, which is ask.mjs's relay to
#   Haskap's search. ask.mjs asks the question on its API (POST /api/search) in the mode and
#   with the sources the task names (settings lines before the question: ``mode:`` speed,
#   balanced or quality; ``sources:`` any of web, discussions, academic; ``instructions:``,
#   its system instructions; by default speed and the web, its API's own defaults) and writes
#   the answer with its sources. Its widgets (weather, stocks, calculation) and its page
#   reading reach the public web themselves (manifest network.web: public), through Haskap's
#   way out, every connection recorded.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# Its web UI, uploads and chat history belong to its interactive app (a person at its page): a
# run asks one question on its API, the conversation so far given as its history.

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The notes ask.mjs's relay keeps of the searches Vane made, in its scratch.
SEARCH_NOTES = "haskap-searches.jsonl"
# The loopback ports inside the jail (its own network: nothing else listens there).
VANE_PORT, RELAY_PORT = 3001, 3002
PROVIDER = "haskap"
MODES = ("speed", "balanced", "quality")
SOURCES = ("web", "discussions", "academic")
_SETTING = re.compile(r"^\s*(mode|sources|instructions)\s*:\s*(.*?)\s*$", re.IGNORECASE)


# Returns: (the question, its settings {"mode", "sources", "instructions"}) from the task's
#   text: its settings lines first, the question after them.
# Errors: ValueError for a mode or a source Vane does not have.
def read_task(text: str) -> tuple[str, dict]:
    settings: dict = {"mode": "speed", "sources": ["web"], "instructions": ""}
    lines = text.strip().splitlines()
    while lines and (m := _SETTING.match(lines[0])):
        key, value = m.group(1).lower(), m.group(2)
        if key == "mode":
            if value.lower() not in MODES:
                raise ValueError(f"Vane's modes are {', '.join(MODES)}, not {value!r}")
            settings["mode"] = value.lower()
        elif key == "sources":
            got = [v.strip().lower() for v in value.split(",") if v.strip()]
            if not got or [v for v in got if v not in SOURCES]:
                raise ValueError(f"Vane's sources are {', '.join(SOURCES)}, not {value!r}")
            settings["sources"] = list(dict.fromkeys(got))
        else:
            settings["instructions"] = value
        lines.pop(0)
    return "\n".join(lines).strip(), settings


# Returns: Vane's config file for ``ctx``: its one model provider at the proxy and its SearxNG
#   URL at the relay, set up (setupComplete), as its config manager reads it.
def config_for(ctx, bare: str) -> dict:
    return {"version": 1, "setupComplete": True, "preferences": {}, "personalization": {},
            "modelProviders": [{
                "id": PROVIDER, "name": "Haskap", "type": "openai",
                "config": {"apiKey": ctx.proxy_token, "baseURL": model_env.base_url(ctx)},
                "chatModels": [{"key": bare, "name": bare}],
                "embeddingModels": [{"key": bare, "name": bare}], "hash": PROVIDER}],
            "search": {"searxngURL": f"http://127.0.0.1:{RELAY_PORT}"}}


# Returns: The links the run's searches returned, as ask.mjs's relay noted them.
def searched_urls(ctx) -> list[str]:
    out: list[str] = []
    try:
        lines = (ctx.scratch / SEARCH_NOTES).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        out += [u for u in row.get("results") or [] if isinstance(u, str) and u not in out]
    return out


# Returns: The numbers ``text`` cites ([1], [2][3], [1, 2]).
def cited_numbers(text: str) -> set[int]:
    import re

    out: set[int] = set()
    for m in re.finditer(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]", text or ""):
        out |= {int(x) for x in m.group(1).split(",")}
    return out


class _Runner:

    # Returns: The launch of ask.mjs for the task's question (with the conversation so far
    #   when given), Vane's config written into its data folder in the scratch.
    #   On an Anthropic API key its Chat Completions are sent to Anthropic as Messages by
    #   Haskap's proxy (harness.providers.chat_messages), so its OpenAI provider serves there
    #   too; its own Anthropic provider, whose address is fixed to Anthropic, is not used.
    # Errors: ValueError without a question or without web search.
    def prepare(self, ctx):
        from harness.entries import search_service

        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Vane needs a question (the task)")
        question, settings = read_task(Path(task).read_text(encoding="utf-8"))
        if not question:
            raise ValueError("the question is empty")
        if not ctx.search_token:
            raise ValueError("Vane answers from the web, and this run has no web search"
                             + (f": {ctx.search_refusal}" if ctx.search_refusal else ""))
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        data = ctx.scratch / "vane"
        (data / "data").mkdir(parents=True, exist_ok=True)
        (data / "data" / "config.json").write_text(json.dumps(config_for(ctx, bare), indent=1))
        qfile = ctx.scratch / "question.txt"
        qfile.write_text(question + "\n", encoding="utf-8")
        history = ctx.inputs.get("history")
        server = ctx.install_dir / ".next" / "standalone" / "server.js"
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "PATH": "/usr/bin:/bin", "NO_COLOR": "1",
            "VANE_SERVER": str(server), "VANE_DATA": str(data), "VANE_PORT": str(VANE_PORT),
            "RELAY_PORT": str(RELAY_PORT), "VANE_QUESTION": str(qfile), "VANE_MODEL": bare,
            "VANE_MODE": settings["mode"], "VANE_SOURCES": ",".join(settings["sources"]),
            "OUTPUTS": str(ctx.outputs_dir),
            **({"VANE_INSTRUCTIONS": settings["instructions"]} if settings["instructions"]
               else {}),
            "HASKAP_SEARXNG": (model_env.base_url(ctx) + search_service.SEARXNG_PATH
                               + ctx.search_token),
            "HASKAP_SEARCH_NOTES": str(ctx.scratch / SEARCH_NOTES),
            **({"VANE_HISTORY": str(history)} if history is not None else {}),
        }
        ro = [ctx.install_dir, HERE, ctx.workspace]
        if history is not None:
            ro.append(Path(history))
        node = ctx.install_dir / "node" / "bin" / "node"
        return LaunchPlan(argv=(str(node), str(HERE / "ask.mjs")), env=env,
                          chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it exited cleanly with its answer, the answer cites only numbers
    #   of its sources, and its sources are links its searches returned through Haskap (an
    #   answer with no source, or citing what no search found, is failed: every claim is to
    #   come from a source).
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Vane exited with status {returncode}.")
        got = next((o for o in outputs if o.name == "sources"), None)
        try:
            doc = json.loads(got.path.read_text(encoding="utf-8")) if got else {}
        except (OSError, ValueError):
            doc = {}
        answer = str(doc.get("answer") or "")
        sources = [s for s in doc.get("sources") or [] if isinstance(s, dict)]
        found = searched_urls(ctx)
        if not sources:
            return Outcome(status="failed", outputs=outputs,
                           problems=("answer: it cites no source",),
                           detail="Vane answered without a source from the web.")
        unknown = [s.get("url") for s in sources if s.get("url") not in found]
        beyond = sorted(n for n in cited_numbers(answer) if n < 1 or n > len(sources))
        if unknown or beyond:
            why = ([f"answer: a source no search returned: {u}" for u in unknown[:3]]
                   + ([f"answer: it cites [{n}], which is not one of its sources"
                       for n in beyond[:3]]))
            return Outcome(status="failed", outputs=outputs, problems=tuple(why),
                           detail="Vane's answer cites what its searches did not return.")
        used = len(cited_numbers(answer) & set(range(1, len(sources) + 1)))
        return Outcome(status="completed", outputs=outputs,
                       detail=f"Vane answered, citing {used} of its {len(sources)} sources "
                              f"from the {len(found)} links its searches returned.")


RUNNER = _Runner()
