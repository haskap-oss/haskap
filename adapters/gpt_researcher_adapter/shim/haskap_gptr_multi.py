# adapters/gpt_researcher_adapter/shim/haskap_gptr_multi.py
# Purpose: GPT Researcher's multi-agent mode (its multi_agents/: LangGraph agents, a chief
#   editor, researcher, editor, reviewer, revisor, writer and publisher), unmodified, through
#   its own API: its task (multi_agents/task.json, upstream's defaults) with the run's question
#   and the task's settings in place of its own, its model the run's (as its own STRATEGIC_LLM
#   override sets it), then ChiefEditorAgent(task).run_research_task(). Its publisher writes its
#   report (Markdown, and PDF and Word when asked) under outputs/ where it runs; the report's
#   text is written as report.md too. With "review: on" its human agent, which asks on a console,
#   asks the person on the run's page instead (Haskap's ask socket), whose words revise its plan;
#   an unanswered question goes on with the plan as it is. Each agent says as it begins (haskap_gptr_steps).
# Used by: adapters/gpt_researcher_adapter/runner.py (the multi-agent entry point).
#
#   python haskap_gptr_multi.py SOURCE TASK.json OUT

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

# How much of its plan one question can show (harness.entries.ask_person.MAX_QUESTION).
SHOWN = 3600


# Returns: The person's own words on the plan ``prompt`` shows, through Haskap's ask socket: "no" (its
#   word for a plan that is fine) when they say it is, or when nobody answers.
def ask_plan(prompt: str = "") -> str:
    import ast
    import socket

    said = prompt.split("Any feedback on this plan?", 1)[-1].rsplit("? If not", 1)[0].strip()
    try:
        # (Its sections, as Python writes a list.)
        said = "\n".join(f"- {s}" for s in ast.literal_eval(said))
    except (ValueError, SyntaxError, TypeError):
        pass
    if len(said) > SHOWN:
        said = said[:SHOWN] + " [...]"
    ask = {"op": "ask", "question": f"Is this plan of sections right?\n\n{said}\n\nSay what to "
           "change in your own words, or go on.", "choices": ["Go on with this plan"], "other": True}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(os.environ.get("HASKAP_ASK_SOCKET") or "/run/haskap-ask.sock")
            s.sendall(json.dumps(ask).encode() + b"\n")
            with s.makefile("rb") as fh:
                got = json.loads(fh.readline() or b"{}")
    except (OSError, ValueError) as exc:
        print(f"the plan could not be shown ({exc}): going on with it", file=sys.stderr)
        return "no"
    if not got.get("answered") or got.get("choice") == 0:
        return "no"
    return str(got.get("answer") or "").strip() or "no"


def main(argv: list[str]) -> int:
    source, given, out = Path(argv[0]), json.loads(Path(argv[1]).read_text()), Path(argv[2])
    sys.path.insert(0, str(source))
    import builtins

    import haskap_gptr_steps
    from gpt_researcher.utils.enum import Tone
    from multi_agents.agents import ChiefEditorAgent

    builtins.input = ask_plan
    haskap_gptr_steps.say_agents()
    task = json.loads((source / "multi_agents" / "task.json").read_text(encoding="utf-8"))
    task.update(given)
    tone = getattr(Tone, task.pop("haskap_tone", "Objective"))
    llm = os.environ.get("STRATEGIC_LLM", "")
    task["model"] = llm.split(":", 1)[1] if ":" in llm else llm or task.get("model")
    report = asyncio.run(ChiefEditorAgent(task, tone=tone).run_research_task(
        task_id=uuid.uuid4()))
    out.mkdir(parents=True, exist_ok=True)
    text = report if isinstance(report, str) else json.dumps(report, indent=2, default=str)
    if not text.strip():
        print("its agents wrote no report", file=sys.stderr)
        return 3
    (out / "report.md").write_text(text.rstrip() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
