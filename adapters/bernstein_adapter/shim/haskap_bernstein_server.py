# adapters/bernstein_adapter/shim/haskap_bernstein_server.py
# Purpose: Bernstein's task server as it is (bernstein.core.server:app, which serves its web page
#   at /ui/), opened at that page: Haskap's live preview opens a port at "/", where Bernstein
#   answers with a line of JSON, so a browser asking for "/" is sent to its page. Every other
#   request, and a program asking for "/", is answered by Bernstein.
# Used by: adapters/bernstein_adapter/shim/haskap_bernstein_guard.py (the app the server that
#   `bernstein run` starts is given to uvicorn as).

from __future__ import annotations

from bernstein.core.server import app as bernstein_app


# The ASGI app: Bernstein's, but for a browser at "/".
async def app(scope, receive, send):
    if (scope["type"] == "http" and scope["path"] == "/" and scope["method"] == "GET"
            and b"text/html" in dict(scope["headers"]).get(b"accept", b"")):
        await send({"type": "http.response.start", "status": 307,
                    "headers": [(b"location", b"/ui/"), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})
        return
    await bernstein_app(scope, receive, send)
