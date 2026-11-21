# tests/support/memory_standin.py
# Purpose: A stand-in for the plan's own client for Haskap's conversation memory tests: an
#   opener (broker.session's signature) whose sessions answer as a model would, offline. A
#   session opened with the summary writer's instructions (harness/haskap_agents/skills/
#   summarizer.md) answers each turn with a summary: every line of what it was given that says
#   something was decided or asked for, with its date. Any other session (Haskap's) runs the
#   next queued script of steps (("call", tool, arguments) over the real MCP socket, ("text", s)
#   to end the turn), else answers a question "what did we decide about X?" from what its turn
#   was given (the ledger, the summary, the recent messages): the first line naming X and a
#   decision, else "I do not know.".
# Used by: tests/haskap_agents/test_recall.py, test_standing.py, test_memory_restart.py.

from __future__ import annotations

import json
import re
import socket

SUMMARY_MARK = "# Haskap's summary writer"


# The stand-in's records and its queue of Haskap's turns.
class MemoryStandin:
    def __init__(self):
        self.queue: list[list[tuple]] = []
        self.opened: list[dict] = []
        self.texts: list[str] = []            # what each of Haskap's turns was given
        self.summary_inputs: list[str] = []   # what each summary turn was given
        self.results: list[dict] = []         # each tool call's result

    # broker.session's signature. Returns: (a session, {}).
    def open(self, **kw):
        self.opened.append(dict(kw))
        return _Session(self, kw), {}

    def summaries_opened(self) -> int:
        return sum(1 for kw in self.opened if SUMMARY_MARK in str(kw.get("instructions")))


class _Session:
    def __init__(self, ctl: MemoryStandin, kw: dict):
        self.ctl, self.kw = ctl, kw
        self.summarizer = SUMMARY_MARK in str(kw.get("instructions"))

    def _mcp(self, name: str, arguments: dict) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.connect(str(self.kw["tools_socket"]))
            f = c.makefile("rwb")
            f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}}).encode()
                    + b"\n")
            f.flush()
            return json.loads(f.readline())["result"]

    def turn(self, **kw):
        text = str(kw["text"])
        if self.summarizer:
            self.ctl.summary_inputs.append(text)
            keep = [ln.strip() for ln in text.splitlines()
                    if re.search(r"decid|agreed|always|from now on|summary of the "
                                 r"conversation so far", ln, re.IGNORECASE)]
            return {"status": "completed", "requests": 1, "usage": {},
                    "text": "Summary: " + " ".join(keep[-40:])}
        self.ctl.texts.append(text)
        if self.ctl.queue:
            for step in self.ctl.queue.pop(0):
                if step[0] == "call":
                    self.ctl.results.append(self._mcp(step[1], step[2]))
                else:
                    return {"status": "completed", "text": step[1], "requests": 1,
                            "usage": {"inputTokens": 10, "outputTokens": 2}}
            return {"status": "completed", "text": "", "requests": 1, "usage": {}}
        return {"status": "completed", "text": answer(text), "requests": 1, "usage": {}}

    def close(self):
        pass


# Returns: The stand-in model's answer to the last question in ``text`` ("what did we decide
#   about X?"): the first line of ``text`` naming X and a decision.
def answer(text: str) -> str:
    asked = re.findall(r"what did we decide about ([\w -]+)\??", text, re.IGNORECASE)
    if not asked:
        return "Noted."
    topic = asked[-1].strip().lower()
    for ln in text.splitlines():
        if topic in ln.lower() and re.search(r"decid", ln, re.IGNORECASE) and "what did we" not in \
                ln.lower():
            return "We decided: " + ln.strip()
    return "I do not know."
