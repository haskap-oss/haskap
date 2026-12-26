# adapters/gpt_researcher_adapter/shim/haskap_gptr_multi.py
# Purpose: GPT Researcher's multi-agent mode (its multi_agents/: LangGraph agents, a chief
#   editor, researcher, editor, reviewer, revisor, writer and publisher), unmodified, through
#   its own API: its task (multi_agents/task.json, upstream's defaults) with the run's question
#   and the task's settings in place of its own, its model the run's (as its own STRATEGIC_LLM
#   override sets it), then ChiefEditorAgent(task).run_research_task(). Its publisher writes its
#   report (Markdown, and PDF and Word when asked) under outputs/ where it runs; the report's
#   text is written as report.md too. Each agent says as it begins (haskap_gptr_steps).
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


def main(argv: list[str]) -> int:
    source, given, out = Path(argv[0]), json.loads(Path(argv[1]).read_text()), Path(argv[2])
    sys.path.insert(0, str(source))
    import haskap_gptr_steps
    from multi_agents.agents import ChiefEditorAgent

    haskap_gptr_steps.say_agents()
    task = json.loads((source / "multi_agents" / "task.json").read_text(encoding="utf-8"))
    task.update(given)
    llm = os.environ.get("STRATEGIC_LLM", "")
    task["model"] = llm.split(":", 1)[1] if ":" in llm else llm or task.get("model")
    report = asyncio.run(ChiefEditorAgent(task).run_research_task(task_id=uuid.uuid4()))
    out.mkdir(parents=True, exist_ok=True)
    text = report if isinstance(report, str) else json.dumps(report, indent=2, default=str)
    if not text.strip():
        print("its agents wrote no report", file=sys.stderr)
        return 3
    (out / "report.md").write_text(text.rstrip() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
