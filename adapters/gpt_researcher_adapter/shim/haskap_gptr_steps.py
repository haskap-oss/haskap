# adapters/gpt_researcher_adapter/shim/haskap_gptr_steps.py
# Purpose: Has GPT Researcher (unmodified) say on its output as each of its steps begins, one plain
#   line each, which Haskap's live graph reads (manifest.yaml signals): its own log says some of
#   them only when it is verbose, and never which of its searches is under way.
# Used by: shim/haskap_gptr_main.py (its command line and its web app), haskap_gptr_quick.py and
#   haskap_gptr_multi.py, before GPT Researcher starts.

from __future__ import annotations

import functools
import inspect

_LAST: list[str] = [""]


# Says ``line`` on its output, at once, unless it said the same line last (its sub-queries run side
#   by side).
def say(line: str) -> None:
    if line and line != _LAST[0]:
        _LAST[0] = line
        print(line, flush=True)


# Has ``owner.name`` say ``line`` each time it begins (a function: the line for its arguments).
# Side effects: Wraps it in this process.
def _says(owner, name: str, line) -> None:
    call = getattr(owner, name)

    # (A coroutine function stays one: its multi-agent mode's graph asks which its agents are.)
    @functools.wraps(call)
    async def waiting(*args, **kwargs):
        say(line(*args, **kwargs) if callable(line) else line)
        return await call(*args, **kwargs)

    @functools.wraps(call)
    def wrapped(*args, **kwargs):
        say(line(*args, **kwargs) if callable(line) else line)
        return call(*args, **kwargs)

    setattr(owner, name, waiting if inspect.iscoroutinefunction(call) else wrapped)


# Returns: ``line`` when researcher skill ``skill`` has Haskap's web search or the person's own
#   search engines among its first ``of`` retrievers, else "".
def _on_the_web(skill, line: str, of: int | None = None) -> str:
    names = [r.__name__ for r in skill.researcher.retrievers[:of]]
    return line if {"HaskapSearch", "SearchWith"} & set(names) else ""


# Has each step of one research say that it begins, in this process.
def say_steps() -> None:
    from gpt_researcher import agent
    from gpt_researcher.retrievers import ArxivSearch
    from gpt_researcher.skills import researcher
    from gpt_researcher.skills.context_manager import ContextManager
    from gpt_researcher.skills.image_generator import ImageGenerator
    from gpt_researcher.skills.writer import ReportGenerator

    conductor = researcher.ResearchConductor
    for module in (agent, researcher):
        _says(module, "choose_agent", "Picking its role")
    _says(conductor, "_get_initial_search_results", lambda self, *_a, **_k: _on_the_web(
        self, "Searching the web for the question itself", 1))
    _says(conductor, "plan_research", "Planning its sub-queries")
    _says(conductor, "_process_sub_query", lambda _self, _q, given=(), *_a, **_k: (
        "Searching your documents for a sub-query" if given else ""))
    _says(conductor, "_scrape_data_by_urls", lambda self, *_a, **_k: _on_the_web(
        self, "Searching the web for a sub-query"))
    _says(conductor, "_get_context_by_urls", "Reading the pages you gave")
    _says(conductor, "_execute_mcp_research", "Asking your MCP servers")
    _says(ArxivSearch, "search", "Searching arXiv")
    _says(ContextManager, "get_similar_content_by_query", "Picking the passages that fit")
    _says(ReportGenerator, "write_report", "Writing the report")
    _says(ImageGenerator, "plan_and_generate_images", "Drawing the report's pictures")


# Has the writers of the report's copies say that they begin, in this process: those of module
#   ``where`` (its command line's backend.utils, its web app's utils).
def say_copies(where: str) -> None:
    import importlib

    module = importlib.import_module(where)
    for name in ("write_md_to_pdf", "write_md_to_word"):
        _says(module, name, "Writing the report's PDF and Word copies")


# Has each agent of its multi-agent mode say that it begins, in this process (its researchers run
#   GPT Researcher's own steps inside theirs, which stay unsaid here).
def say_agents() -> None:
    from multi_agents import agents
    from multi_agents.agents.reviewer import ReviewerAgent
    from multi_agents.agents.reviser import ReviserAgent

    for owner, name, line in (
            (agents.ResearchAgent, "run_initial_research", "First research on the question"),
            (agents.EditorAgent, "plan_research", "Planning the report's sections"),
            (agents.HumanAgent, "review_plan", lambda _self, state, *_a, **_k: (
                "Showing you its plan" if (state.get("task") or {}).get("include_human_feedback")
                else "")),
            (agents.ResearchAgent, "run_depth_research", "Researching a section"),
            (ReviewerAgent, "run", "Reviewing a section's draft"),
            (ReviserAgent, "run", "Revising a section's draft"),
            (agents.WriterAgent, "run", "Writing the introduction and conclusion"),
            (agents.FactCheckerAgent, "run", "Checking the report's facts"),
            (agents.VisualizerAgent, "run", "Adding charts"),
            (agents.PublisherAgent, "run", "Publishing the report")):
        _says(owner, name, line)
