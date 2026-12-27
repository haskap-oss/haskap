# adapters/qwen_code_adapter/commands.py
# Purpose: Qwen Code's own commands (mcp, extensions, sessions, board, review...), typed one after another by
#   the person in the run's terminal: most of them answer and end at once, so the terminal stays open for
#   the answer to be read and for the next one. `qwen` alone, or a request in words, opens Qwen Code
#   itself. What Haskap decides (surfaces.py) is refused, saying why; its daemon always asks for the run's
#   key, so no command the agent runs can use it; its stand-in of a model (`review mock-provider`), which
#   runs a program of the project inside itself, gets none of the run's grants.
# Used by: adapters/qwen_code_adapter/runner.py (its ``commands`` entry point), in the run's jail with the
#   system's python. Standard library only.
#
#   python3 -I commands.py SPEC -- QWEN [ARG...]      (SPEC: {"first": [word], "told": what it says first of
#                                                      the person's files, and surfaces.refused})

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "_shared" / "injail")]

import command_prompt  # beside Haskap's other tools, which -I leaves off the path

HELLO = ("Qwen Code's own commands. For example: mcp add, extensions install, sessions list, review run, "
         "board show.\nqwen alone opens Qwen Code; help lists its commands; exit closes the terminal.")


# Returns: Why ``words`` are not run here, "" when they are.
def refused(spec: dict, words: list[str]) -> str:
    end = words.index("--") if "--" in words else len(words)
    for word in words[:end]:
        if (why := spec["options"].get(word.split("=", 1)[0])):
            return f"{word.split('=', 1)[0]}: {why}"
    name = words[0] if words else ""
    if name == "channel" and words[1:2] and words[1] in spec["channel"]:
        return ""
    return spec["commands"].get(name, "")


# Returns: ``words`` as they run.
def ran(words: list[str]) -> list[str]:
    if words[:1] == ["daemon"] and words[1:2] in (["start"], ["restart"]):
        return [*words, "--require-auth"]
    return words


# Returns: The environment ``words`` run in.
def environment(words: list[str]) -> dict:
    if "mock-provider" not in words:
        return dict(os.environ)
    secret = os.environ.get("HASKAP_CLIENT_ONLY", "").split(",")
    return {k: v for k, v in os.environ.items() if k not in secret}


def main(argv: list[str]) -> int:
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    told = f"\n\n{spec['told'].strip()}" if spec["told"].strip() else ""
    command_prompt.prompt("qwen", argv[2:], hello=HELLO + told, first=spec["first"],
                          refused=lambda words: refused(spec, words), change=ran, env=environment)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
