# adapters/pr_agent_adapter/shim/haskap_pr_agent_steps.py
# Purpose: pr-agent's own command line (pr_agent.cli, unmodified), saying on its output as each of
#   its steps begins, one plain line each, which Haskap's live graph reads (manifest.yaml signals):
#   its own log names few of them, in colour codes. The lines are printed as its tools fit or
#   split the diff and as they make each request.
# Used by: shim/haskap_pr_agent.py (run as a program in place of `python -m pr_agent.cli`) and
#   shim/haskap_pr_agent_github.py (say_steps, in its process).

from __future__ import annotations

import functools
import importlib
import runpy
import sys

# (Its tool's module, its class, what its one request is said as.)
REQUESTS = (("pr_reviewer", "PRReviewer", "Reviewing the change"),
            ("pr_code_suggestions", "PRCodeSuggestions", "Looking for improvements"),
            ("pr_questions", "PRQuestions", "Answering your question"),
            ("pr_update_changelog", "PRUpdateChangelog", "Writing the changelog entry"),
            ("pr_add_docs", "PRAddDocs", "Writing the documentation"),
            ("pr_generate_labels", "PRGenerateLabels", "Choosing labels"))


# Has ``owner.name`` say ``line`` each time it begins (a function: the line for its arguments).
# Side effects: Wraps it in this process.
def _says(owner, name: str, line) -> None:
    call = getattr(owner, name)

    @functools.wraps(call)
    def wrapped(*args, **kwargs):
        print(line(*args, **kwargs) if callable(line) else line, flush=True)
        return call(*args, **kwargs)

    setattr(owner, name, wrapped)


# Returns: The line for one request of its describe tool, by the prompt it sends.
def _describing(_self, _model, _diff, prompt: str = "pr_description_prompt") -> str:
    return {"pr_description_only_files_prompts": "Describing a part of the files",
            "pr_description_only_description_prompts": "Writing the title and summary",
            }.get(prompt, "Describing the change")


# Has each of its tools say as its steps begin, in this process.
def say_steps() -> None:
    from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler

    tools = {name: importlib.import_module(f"pr_agent.tools.{name}")
             for name in (*(r[0] for r in REQUESTS), "pr_description")}
    for module in tools.values():
        if hasattr(module, "get_pr_diff"):
            _says(module, "get_pr_diff", "Fitting the diff into one request")
        if hasattr(module, "get_pr_multi_diffs"):
            _says(module, "get_pr_multi_diffs", "Splitting the diff into parts")
    for name, tool, line in REQUESTS:
        _says(getattr(tools[name], tool), "_get_prediction", line)
    _says(tools["pr_description"].PRDescription, "_get_prediction", _describing)
    improve = tools["pr_code_suggestions"]
    _says(improve.PRCodeSuggestions, "self_reflect_on_suggestions", "Scoring the suggestions")
    _says(improve, "filter_suggestions_by_score_threshold", "Keeping the scored suggestions")
    _says(LiteLLMAIHandler, "chat_completion", "pr-agent asks its model")


if __name__ == "__main__":
    say_steps()
    sys.argv = ["pr-agent", *sys.argv[1:]]
    runpy.run_module("pr_agent.cli", run_name="__main__", alter_sys=True)
