# adapters/_shared/signed_in_mcp.py
# Purpose: A remote tool server (MCP) the person signed in to in their browser (harness.entries.
#   named_servers), for an entry's runs:
#   * server: the program its agent starts in the run's jail in its place (injail/signed_in_mcp.py), which
#     holds no token and only passes requests on;
#   * handle: the sender on the person's computer (harness.entries.senders) those requests come to. It
#     answers for the servers the person is signed in to for that entry alone, adds the token of the moment
#     and sends each from a jail of its own whose one way out reaches that server's host alone
#     (injail/signed_in_post.py). A tool its server says only reads is called at once; any other is first
#     shown to the person, with all it is given, and called only on their yes.
# Used by: adapters/qwen_code_adapter/{runner,person,sender}.py; tests/entries/test_named_servers.py.

from __future__ import annotations

import hashlib
import json
import threading
import urllib.parse
from pathlib import Path

from adapters._shared import show_parts

INJAIL = Path(__file__).resolve().parent / "injail"
SHIM, POST = INJAIL / "signed_in_mcp.py", INJAIL / "signed_in_post.py"
# The name an adapter's SENDERS gives handle, which the program in the jail asks for.
SENDER = "signed-in-mcp"
# What a run may ask a server beside calling a tool: none of it changes anything there.
READS = ("initialize", "ping", "tools/list", "prompts/list", "prompts/get", "resources/list",
         "resources/templates/list", "resources/read", "completion/complete")
# What a server can do that is passed on (its own messages between requests are not).
CAN = ("tools", "prompts", "resources", "completions")
# The longest one request may take, in seconds.
LIMIT_S = 600
# A request under this many characters goes to its jail in a variable (one holds 128 KiB).
INLINE = 64 * 1024
# {(a run's folder, a server): what is known of it there: its session, how it is spoken to, the names of its
#   tools that only read (None: not listed yet)}.
_RUNS: dict[tuple[str, str], dict] = {}
_LOCK = threading.Lock()


# Returns: The settings of the MCP server (its command, arguments and environment) that stands for the one
#   at ``url`` in a run's jail.
def server(url: str) -> dict:
    from adapters._shared.injail import helper_bin
    from harness.entries import ask_person

    command, *args = helper_bin.argv(SHIM)
    return {"command": command, "args": [*args, SENDER, url],
            "env": {ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE}}


# Sends the server at ``url`` ``messages`` in turn with the person's ``token`` from a jail of its own;
#   ``known``: what is known of it in this run.
# Returns: The answer to the last of them ({"status", "session", "stream", "message" or "error"}).
# Errors: ValueError when it could not be asked.
def _post(ctx, url: str, token: str, messages: list[dict], known: dict) -> dict:
    from harness.entries import broker, senders

    way = f"http://127.0.0.1:{broker.PROXY_PORT}"
    work = ctx.work("signed-in-mcp")
    request = json.dumps({"url": url, "messages": messages, "session": known.get("session", ""),
                          "protocol": known.get("protocol", ""), "stream": known.get("stream", False),
                          "limit_s": LIMIT_S})
    # (The run could change a file of its own after the person said yes, so one too long for a variable is
    # taken only as it is now.)
    asked = {"HASKAP_MCP_REQUEST": request}
    if len(request) > INLINE:
        (work / "request.json").write_text(request, encoding="utf-8")
        asked = {"HASKAP_MCP_SHA256": hashlib.sha256(request.encode()).hexdigest()}
    try:
        last, _ = ctx.jailed(
            ["/usr/bin/python3", "-I", str(POST), str(work)],
            env={"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                 "HTTPS_PROXY": way, "https_proxy": way, "NO_PROXY": "127.0.0.1,localhost",
                 "HASKAP_MCP_TOKEN": token, **asked},
            ro=[INJAIL], rw=[work], chdir=work, hosts=(urllib.parse.urlsplit(url).hostname,),
            timeout_s=LIMIT_S + 60)
        try:
            return json.loads((work / "answer.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            why = str(last.get("reason") or last.get("output") or "")[-300:].strip()
            raise ValueError(f"it could not be asked ({why or 'no reason given'})") from None
    finally:
        senders.done(work)


# Returns: The result in the server's answer ``got``.  Errors: ValueError with its words.
def _result(got: dict, entry_name: str) -> dict:
    doc = got.get("message")
    if isinstance(doc, dict) and isinstance(doc.get("result"), dict):
        return doc["result"]
    if got.get("status") in (401, 403) and not doc:
        raise ValueError(f"it did not take your sign-in ({got['status']}): sign in again on {entry_name}'s "
                         f"page. {str(got.get('error') or '')[:300]}".strip())
    said = doc.get("error") if isinstance(doc, dict) else got.get("error")
    said = said.get("message") if isinstance(said, dict) else said
    raise ValueError(f"it answered {got.get('status')}: {str(said or 'nothing')[:600]}")


# The way of one request to the server at ``url`` in the run of ``ctx``, its session opened first.
class _Server:

    def __init__(self, ctx, url: str, token: str) -> None:
        self.ctx, self.url, self.token = ctx, url, token
        with _LOCK:
            self.known = _RUNS.setdefault((str(ctx.folder), url), {"lock": threading.Lock()})

    # Returns: The server's result of ``method`` with ``params``.  Errors: ValueError with its words.
    def ask(self, method: str, params: dict) -> dict:
        known = self.known
        with known["lock"]:
            if "hello" not in known or method == "initialize":
                self._open(params if method == "initialize" else None)
        if method == "initialize":
            return known["hello"]
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        got = self._sent(message)
        if got.get("status") == 404 and known.get("session"):
            # (The server ended the session: a new one is opened, as the protocol says.)
            with known["lock"]:
                self._open(None)
            got = self._sent(message)
        return _result(got, self.ctx.entry.manifest.name)

    # Returns: The server's answer to ``message``, sent in the session of the run.
    def _sent(self, message: dict) -> dict:
        # (A server that only streams has a session for each request.)
        first = [self.known["opening"], _READY] if self.known.get("stream") else []
        return _post(self.ctx, self.url, self.token, [*first, message], self.known)

    # Opens the session with what the run's client says of itself (``params``, None for what it said).
    def _open(self, params: dict | None) -> None:
        known = self.known
        said = params or known.get("said") or {}
        opening = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": str(said.get("protocolVersion") or "2025-06-18"), "capabilities": {},
            "clientInfo": {"name": "Haskap", "version": "1"}}}
        for gone in ("session", "protocol", "stream"):
            known.pop(gone, None)
        got = _post(self.ctx, self.url, self.token, [opening], known)
        hello = _result(got, self.ctx.entry.manifest.name)
        known.update(said=said, opening=opening, session=str(got.get("session") or ""),
                     stream=bool(got.get("stream")), protocol=str(hello.get("protocolVersion") or ""),
                     hello={**hello, "capabilities": {k: {} for k in CAN
                                                      if k in (hello.get("capabilities") or {})}})
        if not known["stream"]:
            _post(self.ctx, self.url, self.token, [_READY], known)

    # Returns: Whether the server says its tool ``name`` only reads.
    def reads(self, name: str) -> bool:
        if self.known.get("reads") is None:
            found, cursor = [], None
            for _ in range(50):
                got = self.ask("tools/list", {"cursor": cursor} if cursor else {})
                found += got.get("tools") or []
                cursor = got.get("nextCursor")
                if not cursor:
                    break
            self.known["reads"] = {str(t.get("name")) for t in found if isinstance(t, dict)
                                   and (t.get("annotations") or {}).get("readOnlyHint") is True}
        return name in self.known["reads"]


_READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


# Returns: {"sent", "text"} for request ``req`` ({"server", "method", "params"}) of the run of ``ctx``: "text"
#   is the server's result as JSON, or says why there is none.
def handle(req: dict, ctx) -> dict:
    from harness.entries import accounts, named_servers

    url, method = str(req.get("server") or ""), str(req.get("method") or "")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}
    who, where = ctx.entry.manifest.name, named_servers.name(url)
    token = accounts.held(named_servers.account_id(ctx.entry.id, url)).get(named_servers.TOKEN)
    if not token:
        return {"sent": False, "text": f"You are not signed in to {where} on {who}'s page."}
    if method not in (*READS, "tools/call"):
        return {"sent": False, "text": f"Haskap passes no {method} on to a tool server."}
    try:
        at = _Server(ctx, url, token)
        if method == "tools/call":
            tool = str(params.get("name") or "")
            given = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            params = {"name": tool, "arguments": given}
            if not at.reads(tool) and (no := show_parts.refused(_asked(ctx, who, where, tool, given), where)):
                return {"sent": False, "text": no}
        got = at.ask(method, params)
    except ValueError as exc:
        return {"sent": False, "text": f"{where}: {exc}"}
    return {"sent": True, "text": json.dumps(got, ensure_ascii=False)}


# Returns: The person's answer to ``who`` calling ``tool`` of the server ``where`` with ``given``, every word
#   of it shown.
def _asked(ctx, who: str, where: str, tool: str, given: dict) -> dict:
    return show_parts.asked(
        ctx, f"Do this with your sign-in to {where}? {who} asks to use its tool {tool} with",
        "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                  for k, v in given.items()) or "(nothing)")
