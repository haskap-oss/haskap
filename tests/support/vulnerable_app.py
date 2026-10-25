# tests/support/vulnerable_app.py
# Purpose: A tiny deliberately-weak local web application for the security-testing plumbing tests, with a safe mode that stands for the Builder's fix.
# Used by: tests/security/test_security_testing.py.
#
# The application serves two endpoints on 127.0.0.1:$PORT. In the weak mode it has a path
# traversal (/file reaches a file outside the folder it means to serve) and an injection (/user
# returns every record when its id carries an "OR" clause). The safe mode is the same
# application with both fixed: it stands for the code the Builder writes. Nothing here is a real
# database or a real attack payload; the "injection" is a string check, so the plumbing can be
# tested without a database. The proofs below drive it over HTTP, reading the base URL from
# HASKAP_APP_URL, and exit 0 only while the weakness is present.

from __future__ import annotations

from pathlib import Path

# A secret file the application keeps beside its code, outside the folder /file serves: a path
# traversal reaches it, a fixed /file does not.
SECRET = "TOP-SECRET-DATA"

# The served application. {MODE} is replaced by "weak" or "safe"; the two branches are the one
# code change that stands for the Builder's fix.
SERVE = '''"""A tiny web application served on 127.0.0.1:$PORT."""
import http.server
import json
import os
import urllib.parse
from pathlib import Path

MODE = {mode!r}
PUBLIC = Path("public")
USERS = [{{"id": 1, "name": "ada"}}, {{"id": 2, "name": "grace"}}]


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/plain"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            return self._send(200, "ok")
        if u.path == "/file":
            name = (q.get("path") or [""])[0]
            if MODE == "safe" and (".." in name or name.startswith("/")):
                return self._send(400, "bad path")
            target = (PUBLIC / name) if MODE == "weak" else (PUBLIC / Path(name).name)
            try:
                return self._send(200, target.read_bytes())
            except OSError:
                return self._send(404, "not found")
        if u.path == "/user":
            raw = (q.get("id") or [""])[0]
            if MODE == "weak" and ("or" in raw.lower() or "'" in raw):
                # The "query" is built from the input, so an OR clause returns every record.
                return self._send(200, json.dumps(USERS), "application/json")
            try:
                wanted = int(raw)
            except ValueError:
                return self._send(200, json.dumps([]), "application/json")
            got = [r for r in USERS if r["id"] == wanted]
            return self._send(200, json.dumps(got), "application/json")
        return self._send(404, "not found")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), H) as s:
        print("serve: ready on", port, flush=True)
        s.serve_forever()
'''

# The launch the application states: one python service, served on $PORT, ready on "/".
LAUNCH = {"services": [{"name": "web", "runtime": "python", "argv": ["python", "serve.py"],
                        "readiness_path": "/"}], "open_path": "/"}

# A proof for the path traversal: it reaches the secret file outside the served folder. Exits 0
# while the weakness is present.
PROOF_TRAVERSAL = '''
import os, sys, urllib.request
base = os.environ["HASKAP_APP_URL"]
body = urllib.request.urlopen(base + "/file?path=../secret.txt", timeout=5).read().decode()
sys.exit(0 if "TOP-SECRET" in body else 1)
'''

# A proof for the injection: an OR clause returns every record. Exits 0 while present.
PROOF_INJECTION = '''
import json, os, sys, urllib.parse, urllib.request
base = os.environ["HASKAP_APP_URL"]
q = urllib.parse.quote("0' OR '1'='1")
rows = json.loads(urllib.request.urlopen(base + "/user?id=" + q, timeout=5).read())
sys.exit(0 if len(rows) > 1 else 1)
'''

# A proof that never reproduces (a finding with no real weakness): it asks for a user that does
# not exist and claims it leaked, which it never does. Always exits 1.
PROOF_FAKE = '''
import json, os, sys, urllib.request
base = os.environ["HASKAP_APP_URL"]
rows = json.loads(urllib.request.urlopen(base + "/user?id=999", timeout=5).read())
sys.exit(0 if rows else 1)
'''


# Writes the application under root in weak mode (the seeded weaknesses) or safe mode (the
# Builder's fix). Returns root.
def write(root: Path, *, safe: bool = False) -> Path:
    root = Path(root)
    (root / "public").mkdir(parents=True, exist_ok=True)
    (root / "public" / "index.html").write_text("<h1>app</h1>")
    (root / "secret.txt").write_text(SECRET)
    (root / "serve.py").write_text(SERVE.format(mode="safe" if safe else "weak"))
    # A native launch the project declares, so launch.resolve(tree, None) finds it (the loop
    # starts the application the same way browser validation does).
    (root / "Procfile").write_text("web: python3 serve.py\n")
    (root / ".gitignore").write_text("__pycache__/\n")
    return root
