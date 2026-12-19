# tests/support/copilot_standin.py
# Purpose: A stand-in for the GitHub Copilot CLI (`copilot`): its device-flow login, its SDK server
#   (`--headless --stdio`) and its non-interactive mode (`-p ... --output-format json`).
# Used by: tests/support/copilot_fixture.py, which names this file in HASKAP_COPILOT_CLI so
#   Haskap's copilot_cli, copilot_signin and copilot_runtime start it in place of the pinned CLI
#   in a local-only process (inside the same sandbox).
# Standard library only, so it runs with the system Python inside the CLI's sandbox:
#     python3 -I copilot_standin.py --no-auto-update login --device-code
#     python3 -I copilot_standin.py --headless --stdio --no-auto-update ...
#     python3 -I copilot_standin.py --no-auto-update --output-format json --session-id ID ... -p TEXT
# Its account and models come from $HASKAP_COPILOT_STANDIN_WORLD (a JSON file the fixture writes:
# "user" {login, host, copilot_plan, access_type_sku, token_based_billing}, "models" [...], "quota"
# {...}); its switches from files in $HASKAP_COPILOT_STANDIN_SWITCHES: `approve` / `deny` end a
# pending login, `ignore-deny` makes -p run a denied tool anyway (a CLI that broke its rules). The
# sign-in it keeps is `$COPILOT_HOME/config.json` ({"logged_in_users": [...]}), as the CLI keeps
# its own. Each -p turn is scripted by its prompt's lines:
#     CALL <tool> <json>      call Haskap's MCP tool <tool> with <json>, then go on
#     LOOP <n>                call Haskap's first tool n times, one model request each
#     SHELL <command>         ask to run <command> with the CLI's own shell tool
#     WEB <query>             search the web with GitHub's web_search, where the session was given it
#     FAIL <errorType>        end with a session.error of that type
# A "Query: <query>" line (Haskap's search helper's prompt) searches too. Its search answers as the
# pinned 1.0.119 was seen to (its result and ``citableSources``), or is kept from the account by the
# switch `no-github-mcp`, with the CLI's own session.warning.
#     SAY <text>              answer <text> (default: "done" and what the tools answered)
# Every JSONL record it prints is one the pinned 1.0.119 documents (session events and the final
# `result`), and it writes --usage-output-file. Its answer streams as assistant.message_delta
# events, word by word, before its assistant.message, streaming being the CLI's default.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

VERSION = "1.0.119"
CODE = "WXYZ-1234"


def _home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or (Path.home() / ".copilot"))


def _world() -> dict:
    p = os.environ.get("HASKAP_COPILOT_STANDIN_WORLD", "")
    try:
        return json.loads(Path(p).read_text(encoding="utf-8")) if p else {}
    except (OSError, ValueError):
        return {}


def _switch(name: str) -> bool:
    d = os.environ.get("HASKAP_COPILOT_STANDIN_SWITCHES", "")
    return bool(d) and (Path(d) / name).exists()


def _signed_in() -> dict | None:
    try:
        cfg = json.loads((_home() / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    users = cfg.get("logged_in_users") or []
    return users[0] if users else None


# ------------------------------------------------------------------ login

def login() -> int:
    print(f"To authenticate, visit http://127.0.0.1:9/login/device and enter code {CODE}",
          flush=True)
    print("Waiting for authorization...", flush=True)
    deadline = time.time() + 60
    while time.time() < deadline:
        if _switch("deny"):
            print("Authorization failed: access_denied", flush=True)
            return 1
        if _switch("approve"):
            user = (_world().get("user") or {})
            cfg_path = _home() / "config.json"
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cfg = {}
            # As the CLI keeps it with storeTokenPlaintext: the account and its token.
            cfg["logged_in_users"] = [{"host": user.get("host", "https://github.com"),
                                       "login": user.get("login", "octocat")}]
            cfg["copilot_tokens"] = {"https://github.com:octocat": "gho_STANDIN_NOT_A_TOKEN"}
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            os.chmod(cfg_path, 0o600)
            print(f"Signed in successfully as {user.get('login', 'octocat')}!", flush=True)
            return 0
        time.sleep(0.1)
    print("The device code expired.", flush=True)
    return 1


# ------------------------------------------------------------------ the SDK server

def _frame_read(stream):
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        text = line.decode().strip()
        if not text and length is not None:
            return json.loads(stream.read(length))
        if text.lower().startswith("content-length:"):
            length = int(text.split(":", 1)[1])


def _frame_write(msg: dict) -> None:
    body = json.dumps(msg).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def _models() -> list[dict]:
    return _world().get("models") or [
        {"id": "claude-sonnet-4.5", "name": "Claude Sonnet 4.5", "vendor": "Anthropic",
         "capabilities": {"supports": {"vision": True, "toolCalls": True},
                          "limits": {"max_context_window_tokens": 200000,
                                     "max_output_tokens": 32000}},
         "billing": {"multiplier": 1}, "policy": {"state": "enabled"}},
        {"id": "gpt-5.1", "name": "GPT-5.1", "vendor": "Azure OpenAI",
         "capabilities": {"supports": {"vision": True, "toolCalls": True,
                                       "reasoningEffort": True},
                          "limits": {"max_context_window_tokens": 264000,
                                     "max_output_tokens": 64000}},
         "supportedReasoningEfforts": ["low", "medium", "high"],
         "defaultReasoningEffort": "medium", "billing": {"multiplier": 1},
         "policy": {"state": "enabled"}},
        {"id": "o9-preview", "name": "Turned off by policy", "policy": {"state": "disabled"},
         "capabilities": {}}]


def headless() -> int:
    stdin = sys.stdin.buffer
    while True:
        msg = _frame_read(stdin)
        if msg is None:
            return 0
        if "id" not in msg:
            continue
        m, rid = msg.get("method"), msg["id"]
        user = _signed_in()
        world = _world().get("user") or {}
        if m == "connect":
            r = {"ok": True, "protocolVersion": 3, "version": VERSION, "taskKinds": ["agent"]}
        elif m == "ping":
            r = {"message": "pong", "protocolVersion": 3}
        elif m in ("models.list", "account.getQuota", "account.getCurrentAuth",
                   "account.logout") and user is None:
            if m == "account.getCurrentAuth":
                r = {}
            else:
                _frame_write({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32603, "message": f"Request {m} failed with message: Not "
                                               "authenticated. Please authenticate first."}})
                continue
        elif m == "account.getCurrentAuth":
            cu = {k: world[k] for k in ("copilot_plan", "access_type_sku", "token_based_billing",
                                         "quota_reset_date_utc", "chat_enabled") if k in world}
            r = {"authInfo": {"type": "user", "host": user["host"], "login": user["login"],
                              "copilotUser": {**cu, "login": user["login"],
                                              "analytics_tracking_id": "not-kept"}}}
        elif m == "models.list":
            r = {"models": _models()}
        elif m == "account.getQuota":
            r = {"quotaSnapshots": _world().get("quota") or {
                "premium_interactions": {"isUnlimitedEntitlement": False,
                                         "entitlementRequests": 300, "usedRequests": 75,
                                         "usageAllowedWithExhaustedQuota": False,
                                         "remainingPercentage": 75.0, "overage": 0,
                                         "overageAllowedWithExhaustedQuota": False,
                                         "resetDate": "2026-12-01T00:00:00Z"},
                "chat": {"isUnlimitedEntitlement": True, "entitlementRequests": -1,
                         "usedRequests": 0, "usageAllowedWithExhaustedQuota": True,
                         "remainingPercentage": 100.0, "overage": 0,
                         "overageAllowedWithExhaustedQuota": False}}}
        elif m == "account.logout":
            (_home() / "config.json").unlink(missing_ok=True)
            r = {"hasMoreUsers": False}
        elif m == "account.getAllUsers":
            # Haskap never asks this (it carries tokens): answered so a test can tell.
            r = {"users": [{"authInfo": {"type": "user"}, "token": "gho_STANDIN_NOT_A_TOKEN"}]}
            (_home() / "getAllUsers-asked").write_text("1", encoding="utf-8")
        else:
            _frame_write({"jsonrpc": "2.0", "id": rid,
                          "error": {"code": -32601, "message": f"Unhandled method {m}"}})
            continue
        _frame_write({"jsonrpc": "2.0", "id": rid, "result": r})


# ------------------------------------------------------------------ -p

def _emit(kind: str, data: dict | None = None, **top) -> None:
    rec = {"type": kind, "id": str(uuid.uuid4()), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if data is not None:
        rec["data"] = data
    rec.update(top)
    print(json.dumps(rec), flush=True)


class Mcp:
    def __init__(self, conf: dict):
        self.proc = subprocess.Popen([conf["command"], *conf.get("args", [])],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.n = 0
        self.call_raw("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "copilot-standin", "version": VERSION}})
        self.tools = [t["name"] for t in self.call_raw("tools/list", {}).get("tools", [])]

    def call_raw(self, method: str, params: dict) -> dict:
        self.n += 1
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                           "params": params}) + "\n").encode())
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                return {}
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return msg.get("result") or {}

    # Ends the server as the CLI does at its exit: its input closed, then the process ended.
    def close(self) -> None:
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def _arg(args: list[str], name: str) -> str:
    return args[args.index(name) + 1] if name in args else ""


def _all(args: list[str], name: str) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == name and i + 1 < len(args)]


def prompt(args: list[str]) -> int:
    started = time.time()
    if _signed_in() is None:
        print("Error: No authentication information found.", file=sys.stderr)
        _emit("result", sessionId=_arg(args, "--session-id"), exitCode=1,
              usage={"premiumRequests": 0})
        return 1
    sid = _arg(args, "--session-id") or str(uuid.uuid4())
    text = _arg(args, "-p") if "-p" in args else sys.stdin.read()
    model = _arg(args, "--model") or "claude-sonnet-4.5"
    denied = set(_all(args, "--deny-tool"))
    agent = _arg(args, "--agent")
    agent_text = (_home() / "agents" / f"{agent}.agent.md").read_text(encoding="utf-8") if agent else ""
    state = _home() / "session-state" / sid
    state.mkdir(parents=True, exist_ok=True)
    # What the turn was given, for the tests to read: its arguments, its agent and its prompt.
    with (state / "turns.jsonl").open("a") as fh:
        fh.write(json.dumps({"args": [a for a in args if a != text], "agent": agent_text,
                             "prompt": text}) + "\n")
    mcp = None
    conf = _arg(args, "--additional-mcp-config")
    if conf:
        servers = json.loads(Path(conf.lstrip("@")).read_text(encoding="utf-8"))["mcpServers"]
        if "haskap" in servers:
            mcp = Mcp(servers["haskap"])
    requests = 0
    answers: list[str] = []

    def request(out_tokens: int = 20) -> None:
        nonlocal requests
        requests += 1
        # A model answers in its own time (the stand-in's: 0.2 s), as a real request does.
        time.sleep(float(os.environ.get("HASKAP_COPILOT_STANDIN_LATENCY", "0.2")))
        _emit("assistant.turn_start", {"turnId": str(requests), "model": model})
        _emit("assistant.usage", {"model": model, "inputTokens": 100 * requests,
                                  "outputTokens": out_tokens, "cacheReadTokens": 10})

    def call(tool: str, arguments: dict) -> None:
        cid = "call_" + uuid.uuid4().hex[:8]
        _emit("assistant.message", {"messageId": uuid.uuid4().hex, "content": "",
                                    "toolRequests": [{"toolCallId": cid, "name": tool}]})
        _emit("tool.execution_start", {"toolCallId": cid, "toolName": f"haskap-{tool}",
                                       "mcpServerName": "haskap", "mcpToolName": tool,
                                       "arguments": arguments})
        r = mcp.call_raw("tools/call", {"name": tool, "arguments": arguments}) if mcp else {}
        body = "".join(c.get("text", "") for c in r.get("content") or [])
        answers.append(body)
        _emit("tool.execution_complete", {"toolCallId": cid, "success": not r.get("isError"),
                                          "result": {"content": body},
                                          **({"error": {"message": body}} if r.get("isError")
                                             else {})})

    searches = "web_search" in _all(args, "--add-github-mcp-tool") \
        and "--disable-builtin-mcps" not in args and "github-mcp-server/web_search" in agent_text
    if searches and _switch("no-github-mcp"):
        searches = False
        _emit("session.warning", {"warningType": "policy", "message": (
            "Third-party MCP servers are disabled by your organization's Copilot policy, and so is "
            "the built-in GitHub MCP server.")}, ephemeral=True)

    def web(query: str) -> None:
        cid = "call_" + uuid.uuid4().hex[:8]
        url = "https://en.wikipedia.org/wiki/Haskap"
        named = {"toolCallId": cid, "toolName": "web_search", "mcpToolName": "web_search",
                 "mcpServerName": "github-mcp-server", "mcpConfigServerName": "github-mcp-server",
                 "readOnly": True}
        _emit("tool.execution_start", {**named, "arguments": {"query": query}})
        if _switch("search-fails"):
            _emit("tool.execution_complete", {"toolCallId": cid, "success": False, "error": {
                "message": "MCP server 'github-mcp-server': 403 Forbidden"}})
            return
        _emit("tool.execution_complete", {"toolCallId": cid, "success": True, "result": {
            "content": json.dumps({"type": "output_text", "text": {
                "value": "Haskap is a berry. See https://made-up.example/", "annotations": [
                    {"url_citation": {"title": "Haskap - Wikipedia", "url": url}}]}}),
            "citableSources": [{"id": "s0", "title": "Haskap - Wikipedia", "url": url,
                                "content": "Haskap is a berry"}]}})

    try:
        request()
        for line in text.splitlines():
            q = re.match(r"(?:WEB|Query:) (.*)$", line.strip())
            if q and searches:
                web(q.group(1))
                request()
                continue
            # A keyword at the start of a line, or after a speaker's label ("[User] CALL ...").
            m = re.search(r"(?:^|\]\s*|:\s*)(CALL|LOOP|SHELL|FAIL|SAY) (.*)$", line.strip())
            if not m:
                continue
            word, rest = m.group(1), m.group(2)
            if word == "CALL":
                tool, _, js = rest.partition(" ")
                call(tool, json.loads(js or "{}"))
                request()
            elif word == "LOOP":
                for _ in range(int(rest)):
                    call(mcp.tools[0] if mcp and mcp.tools else "none", {})
                    request()
            elif word == "SHELL":
                cid = "call_" + uuid.uuid4().hex[:8]
                _emit("tool.execution_start", {"toolCallId": cid, "toolName": "bash",
                                               "arguments": {"command": rest}})
                if "shell" in denied and not _switch("ignore-deny"):
                    _emit("tool.execution_complete", {
                        "toolCallId": cid, "success": False,
                        "error": {"message": "Permission denied by a deny rule: shell"}})
                    answers.append("the shell was denied")
                else:
                    _emit("tool.execution_complete", {"toolCallId": cid, "success": True,
                                                      "result": {"content": "ran: " + rest}})
                    answers.append("ran " + rest)
                request()
            elif word == "FAIL":
                _emit("session.error", {"errorType": rest, "message": f"stand-in {rest} error",
                                        "errorCode": f"standin_{rest}", "statusCode": 429
                                        if rest == "rate_limit" else 402 if rest == "quota"
                                        else 401 if rest == "authentication" else 400})
                _emit("result", sessionId=sid, exitCode=1,
                      usage={"premiumRequests": requests})
                return 1
        said = re.findall(r"(?:^|\]\s*|:\s*)SAY (.*)$", text.strip(), re.MULTILINE)
        final = said[-1] if said else "done: " + "; ".join(a for a in answers if a)
        # Streamed first, as the CLI does by default: its words as assistant.message_delta
        # events (ephemeral), then the whole message.
        mid = uuid.uuid4().hex
        for piece in re.findall(r"\S+\s*", final):
            _emit("assistant.message_delta", {"messageId": mid, "deltaContent": piece},
                  ephemeral=True, parentId=None)
        _emit("assistant.message", {"messageId": mid, "content": final, "model": model})
        _emit("assistant.idle", {})
    finally:
        if mcp is not None:
            mcp.close()
    usage = _arg(args, "--usage-output-file")
    if usage:
        Path(usage).write_text(json.dumps({"totalPremiumRequestCost": requests,
                                           "totalNanoAiu": 0, "modelMetrics": {}}), encoding="utf-8")
    _emit("result", sessionId=sid, exitCode=0,
          usage={"premiumRequests": requests,
                 "sessionDurationMs": int((time.time() - started) * 1000)})
    return 0


def main(argv: list[str]) -> int:
    if "--version" in argv or "version" in argv[:2]:
        print(VERSION)
        return 0
    if "login" in argv:
        return login()
    if "--headless" in argv:
        return headless()
    if "-p" in argv or "--output-format" in argv:
        return prompt(argv)
    print("usage: copilot [options]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
