# adapters/browser_use_adapter/shim/haskap_browser_use_tools.py
# Purpose: The person's own browser-use tools (Agent(tools=Tools()): functions of a Python file of
#   theirs marked @tools.action), called by its model beside its Python. The file runs in a process of
#   its own, without the run's grant, which it can neither read nor find: this one asks it which tools
#   it has and has it call one, a JSON line each way.
# Used by: adapters/browser_use_adapter/shim/haskap_browser_use_run.py (own_tools), which starts it
#   again as that process:
#
#   python haskap_browser_use_tools.py FILE.py

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading


# The process of the person's file: its tools, and one line answered for each it is given.
def serve(path: str) -> int:
    # (What the file prints is its own: the answers have the output to themselves.)
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def answer(doc: dict) -> None:
        answers.write(json.dumps(doc) + "\n")
        answers.flush()

    import runpy

    from browser_use.tools import Tools
    from pydantic_core import to_jsonable_python

    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
        held = [v for v in runpy.run_path(path, run_name="haskap_own_tools").values()
                if isinstance(v, Tools)]
        found = {t.name: t for tools in held for t in tools.functions}
        if not found:
            raise ValueError("it has no function marked @tools.action of a browser_use Tools()")
    except Exception as exc:  # noqa: BLE001 - whatever the person's file raises, said to them
        answer({"error": f"{type(exc).__name__}: {exc}"})
        return 1
    answer({"tools": [{"name": t.name, "description": t.description or "",
                       "schema": t.function_schema.json_schema} for t in found.values()]})

    async def one(name: str, given: dict):
        schema = found[name].function_schema
        return await schema.call(schema.validator.validate_python(given), None)

    with asyncio.Runner() as runner:
        for line in sys.stdin:
            asked = json.loads(line)
            try:
                got = runner.run(one(asked["name"], asked["args"]))
                answer({"value": to_jsonable_python(got, fallback=str, bytes_mode="base64")})
            except Exception as exc:  # noqa: BLE001 - as browser-use, the model is told
                answer({"error": f"{type(exc).__name__}: {exc}"})
    return 0


# Returns: browser-use's Tools with each tool of the Python file ``path``, called in a process of its
#   own whose addresses outside (``way``, its proxy, "" for none) are the ones the task names.
# Errors: ValueError when the file cannot be read or has no tool, in its own words.
def own_tools(path: str, way: str):
    import subprocess

    from browser_use.tools import TOOL_RETRIES, Tools
    from pydantic_ai import Tool

    env = {**os.environ, **({k: way for k in ("HTTPS_PROXY", "https_proxy")} if way else {})}
    process = subprocess.Popen([sys.executable, os.path.abspath(__file__), path],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                               encoding="utf-8", env=env)
    turn = threading.Lock()

    def told() -> dict:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError("the process of your tools ended")
        got = json.loads(line)
        if "error" in got:
            raise RuntimeError(got["error"])
        return got

    try:
        offered = told()["tools"]
    except RuntimeError as exc:
        raise ValueError(f"the tools of {os.path.basename(path)} could not be read: {exc}") from None

    def proxy(name: str):
        def ask(given: dict):
            with turn:
                process.stdin.write(json.dumps({"name": name, "args": given}) + "\n")
                process.stdin.flush()
                return told().get("value")

        async def call(**given):
            return await asyncio.to_thread(ask, given)

        return call

    tools = Tools()
    for t in offered:
        own = Tool.from_schema(proxy(t["name"]), name=t["name"], description=t["description"],
                               json_schema=t["schema"])
        own.max_retries = TOOL_RETRIES
        tools.functions.append(own)
    return tools


if __name__ == "__main__":
    sys.exit(serve(sys.argv[1]))
