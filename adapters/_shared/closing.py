# adapters/_shared/closing.py
# Purpose: An agent's closing message, the words it ended its task with, read from its own stream of
#   events: what a step says it made (harness.entries.contract.Outcome said), shown in the run's
#   Deliverables. Each agent writes its events its own way; what is the same is here.
# Used by: the runners of the host agents (claude_code, codex, gemini_cli, kimi_cli, opencode, pi),
#   tests/entries/test_closing.py.

from __future__ import annotations

from pathlib import Path


# Returns: The text of a message's ``content``: itself when it is text, else its text parts, one
#   after another; "" for anything else (a picture, a tool call, a thought).
def text_of(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    return "\n\n".join(str(p.get("text") or "").strip() for p in content
                       if isinstance(p, dict) and p.get("type") == "text" and p.get("text"))


# Returns: The text of the file an agent left its closing message in, or "".
def of_file(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
