# adapters/_shared/injail/signed_in_post.py
# Purpose: Sends MCP messages to a remote tool server with the person's sign-in and keeps the answer to the
#   last, in the jail of its own that Haskap's sender gives it (adapters/_shared/signed_in_mcp.py): its one
#   way out reaches that server's host alone. HASKAP_MCP_REQUEST holds {"url", "messages", "session",
#   "protocol", "stream", "limit_s"} (a long one is in the folder's request.json, taken only when its sha256
#   is HASKAP_MCP_SHA256) and HASKAP_MCP_TOKEN the token; it writes answer.json ({"status", "session",
#   "stream", "message" or "error"}) in the folder it is given.
#   Both of MCP's ways over HTTP are spoken: each message POSTed to the address, or (``stream``, or an address
#   that takes no POST) an event stream opened there, which names where the messages are POSTed.
# Used by: adapters/_shared/signed_in_mcp.py. Standard library only.

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

# How a server that only streams answers a POST to its address.
NO_POST = (400, 404, 405, 406, 415)


# Yields: (its name, its data) of each event in the stream ``r``.
def events(r):
    name, data = "message", []
    for raw in r:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield name, "\n".join(data)
            name, data = "message", []
        elif line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield name, "\n".join(data)


# Returns: The JSON-RPC answer to message ``mid`` in ``text``, None when it holds none.
def answer(text: str, mid):
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    for one in doc if isinstance(doc, list) else [doc]:
        if isinstance(one, dict) and one.get("id") == mid and ("result" in one or "error" in one):
            return one
    return None


class Way:

    def __init__(self, ask: dict, token: str) -> None:
        self.url, self.limit = ask["url"], ask["limit_s"]
        self.headers = {"User-Agent": "Haskap", "Authorization": f"Bearer {token}",
                        **({"MCP-Protocol-Version": ask["protocol"]} if ask.get("protocol") else {})}
        self.session = ask.get("session") or ""

    # Returns: The server's answer to ``message`` POSTed to ``url`` (None: only opens an event stream).
    def open(self, url: str, message):
        return urllib.request.urlopen(urllib.request.Request(
            url, None if message is None else json.dumps(message).encode(),
            method="GET" if message is None else "POST",
            headers={**self.headers,
                     "Accept": "text/event-stream" if message is None
                     else "application/json, text/event-stream",
                     **({} if message is None else {"Content-Type": "application/json"}),
                     **({"Mcp-Session-Id": self.session} if self.session else {})}), timeout=self.limit)

    # Returns: The answer to the last of ``messages``, each POSTed to the address.
    def posted(self, messages: list) -> dict:
        out: dict = {}
        for message in messages:
            with self.open(self.url, message) as r:
                self.session = r.headers.get("Mcp-Session-Id") or self.session
                out = {"status": r.status, "session": self.session, "stream": False, "message": None}
                if "id" not in message:
                    continue
                texts = (data for _n, data in events(r)) if "event-stream" in (
                    r.headers.get("Content-Type") or "") else [r.read().decode("utf-8", "replace")]
                # (A server may leave the stream open once it has answered.)
                out["message"] = next((a for t in texts if (a := answer(t, message["id"]))), None)
        return out

    # Returns: The answer to the last of ``messages``, over an event stream of the server's.
    def streamed(self, messages: list) -> dict:
        with self.open(self.url, None) as r:
            got = events(r)
            where = next((data for name, data in got if name == "endpoint"), "")
            to = urllib.parse.urljoin(self.url, where)
            if not where or urllib.parse.urlsplit(to)[:2] != urllib.parse.urlsplit(self.url)[:2]:
                return {"status": r.status, "error": "it named no address of its own for messages"}
            said = None
            for message in messages:
                with self.open(to, message) as done:
                    done.read()
                if "id" in message:
                    said = next((a for _n, t in got if (a := answer(t, message["id"]))), None)
            return {"status": r.status, "session": "", "stream": True, "message": said}


# Returns: What the server said in ``exc``, which refused a request.
def refused(exc: urllib.error.HTTPError) -> dict:
    return {"status": exc.code, "error": exc.read(2000).decode("utf-8", "replace")}


# Returns: The answer to what ``ask`` holds, sent with ``token``.
def sent(ask: dict, token: str) -> dict:
    way, messages = Way(ask, token), ask["messages"]
    try:
        try:
            return (way.streamed if ask.get("stream") else way.posted)(messages)
        except urllib.error.HTTPError as exc:
            if ask.get("stream") or exc.code not in NO_POST or messages[0].get("method") != "initialize":
                return refused(exc)
            # (Tried as a stream, where the session was not opened yet.)
            first = refused(exc)
            try:
                return way.streamed(messages)
            except urllib.error.HTTPError:
                return first
    except OSError as exc:
        return {"status": 0, "error": str(getattr(exc, "reason", exc))}


def main(work: str) -> int:
    text = os.environ.get("HASKAP_MCP_REQUEST") or ""
    if not text:
        with open(os.path.join(work, "request.json"), "rb") as fh:
            data = fh.read()
        if hashlib.sha256(data).hexdigest() != os.environ["HASKAP_MCP_SHA256"]:
            sys.exit("the request was changed on its way")
        text = data.decode("utf-8")
    out = sent(json.loads(text), os.environ["HASKAP_MCP_TOKEN"])
    with open(os.path.join(work, "answer.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
