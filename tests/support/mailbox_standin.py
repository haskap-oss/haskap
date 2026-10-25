# tests/support/mailbox_standin.py
# Purpose: A simulated mailbox for the demo: the sign-in emails Haskap wrote to its outbox, shown as a page on 127.0.0.1.
# Used by: tests/support/standin.py (signin_world with mailbox=True), scripts/dev_ui.py.
# The demo is isolated (harness.runtime.isolation, local-only): email goes to the outbox under its
# own state directory (harness.access.mailer), never to a mail server. This page lists those
# messages, newest first, so a person trying the demo can read the sign-in code the way they would
# read it in their email. It refreshes itself every few seconds. It is the demo's, not the
# product's: the UI server serves nothing like it.

from __future__ import annotations

import html
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.support import probes


# The mailbox page server on 127.0.0.1 (`port`, 0 for a free one), serving from construction until
# close(); `base` is its address.
class Mailbox:
    # Starts the server on a daemon thread.
    def __init__(self, port: int = 0) -> None:
        # The page's request handler: "/" only, never logged (the page carries codes).
        class H(BaseHTTPRequestHandler):
            # Silences the request log.
            def log_message(self, *a):  # pages carry codes: never logged
                pass

            # Serves the mailbox page at "/" (no-store); 404 for any other path.
            def do_GET(self):
                if self.path.split("?")[0] != "/":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = page().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1},
                         daemon=True).start()

    # Stops the server.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# The mailbox page: every outbox message, newest first, refreshing every 4 seconds.
def page() -> str:

    rows = []
    for m in reversed(probes.outbox_messages()):
        when = time.strftime("%H:%M:%S", time.localtime(float(m.get("sent_at") or 0)))
        rows.append(f"<article><header><b>{html.escape(str(m.get('subject', '')))}</b>"
                    f"<span>to {html.escape(str(m.get('to', '')))} at {when}</span></header>"
                    f"<pre>{html.escape(str(m.get('body', '')))}</pre></article>")
    body = "".join(rows) or ("<p>No email yet. Sign in on the Haskap page first: the code "
                             "arrives here.</p>")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="4">
<title>Simulated mailbox (demo)</title>
<style>
body{{font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:720px;padding:20px}}
h1{{font-size:20px;margin:0 0 4px}} .note{{color:#555;margin:0 0 16px}}
article{{border:1px solid #ccc;border-radius:8px;padding:12px 14px;margin:0 0 12px}}
header{{display:flex;flex-wrap:wrap;gap:4px 12px;justify-content:space-between}}
header span{{color:#555;font-size:13px}} pre{{white-space:pre-wrap;font:inherit;margin:8px 0 0}}
</style></head><body>
<h1>Simulated mailbox</h1>
<p class="note">The demo's sign-in emails, from its outbox on this computer. Nothing is sent
anywhere. Newest first; this page refreshes itself.</p>
{body}
</body></html>"""
