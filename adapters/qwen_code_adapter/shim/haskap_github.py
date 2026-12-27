# adapters/qwen_code_adapter/shim/haskap_github.py
# Purpose: The `gh` and the `git` a run of Qwen Code's own finds on Linux: GitHub's own gh and the
#   system's git, unmodified, with a way to GitHub for as long as they run. The person's GitHub
#   token is never in the jail: this starts a proxy on the jail's own loopback that stands in for
#   GitHub (with a certificate made for the run, which only this gh and git trust) and passes each
#   request on, through the run's ask socket, to Haskap's sender on the person's computer
#   (adapters/qwen_code_adapter/sender.py), which sends what reads and asks the person before
#   anything that does more. Its git goes there for GitHub's hosts alone, and only for a command
#   that reaches a remote; any other is the run's git as it is.
#   Run as: python3 -I haskap_github.py <settings.json> gh|git [arguments]; settings: {"gh": GitHub's
#   gh, "git": [the run's git], "hosts": [GitHub's hosts], "certificate", "authority": files, "spool":
#   a folder of the run's for a body too large for the socket}.
# Used by: adapters/qwen_code_adapter/github.py (the programs it writes). Standard library only.

from __future__ import annotations

import base64
import http.server
import json
import os
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))

import haskap_ask_mcp as base

SENDER = "github"
# A body up to this many bytes goes with its request; a larger one in a file beside it.
INLINE = 32 * 1024
# git's commands that reach a remote, those of `git remote` and `git submodule` that do, and git's own
# options that take the next word.
REMOTE = ("fetch", "pull", "push", "clone", "ls-remote", "archive", "fetch-pack", "send-pack")
PARTS = {"remote": ("update", "show", "prune", "set-head", "add"), "submodule": ("update", "add", "foreach")}
VALUED = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path",
          "--super-prefix", "--attr-source")
# Headers of the connection, not of the request.
HOP = ("host", "connection", "proxy-connection", "keep-alive", "transfer-encoding", "content-length",
       "authorization", "proxy-authorization", "te", "trailer", "upgrade", "expect")


# Returns: Whether git's arguments ``args`` name a command that reaches a remote.
def reaches(args: list[str]) -> bool:
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in VALUED else 1
    if at >= len(args):
        return False
    name, rest = args[at], [a for a in args[at + 1:] if not a.startswith("-")]
    return name in REMOTE or (name in PARTS and bool(rest) and rest[0] in PARTS[name])


# Returns: (status, headers, the file its body is in or None, words) of the answer to ``method`` ``url``
#   with ``headers`` and ``body``, from Haskap's sender; ``said`` is the command that asks. The folder
#   the file is in is the caller's to remove.
def sent(settings: dict, said: str, method: str, url: str, headers: dict, body: bytes):
    ask = {"op": "send", "sender": SENDER, "method": method, "url": url, "headers": headers,
           "command": said[:2000]}
    spooled = None
    try:
        if len(body) <= INLINE:
            ask["body"] = base64.b64encode(body).decode()
        else:
            fd, spooled = tempfile.mkstemp(prefix=".haskap-github-", dir=settings["spool"])
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            ask["file"] = spooled
        got = base.request(ask)
    finally:
        if spooled:
            Path(spooled).unlink(missing_ok=True)
    words = str(got.get("text") or got.get("why") or "No answer came.")
    if got.get("sent"):
        try:
            folder = Path(json.loads(words)["folder"])
            head = json.loads((folder / "head.json").read_text(encoding="utf-8"))
            return int(head["status"]), list(head["headers"]), folder / "body", ""
        except (OSError, ValueError, KeyError, TypeError) as exc:
            words = f"GitHub's answer could not be read ({exc})."
    return 403, [], None, words


# Returns: The class that serves gh's or git's connections: a CONNECT to one of GitHub's hosts, then its
#   requests.
def handler(settings: dict, said: str, trust: ssl.SSLContext):
    class Relay(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        host = ""

        def log_message(self, *a):
            pass

        # (Its client connects as to a proxy; from there on this is the host it named.)
        def do_CONNECT(self):
            self.host = self.path
            self.send_response_only(200, "Connection established")
            self.end_headers()
            try:
                self.connection = trust.wrap_socket(self.connection, server_side=True)
            except (OSError, ssl.SSLError):
                self.close_connection = True
                return
            self.rfile = self.connection.makefile("rb", self.rbufsize)
            self.wfile = self.connection.makefile("wb", 0)
            self.close_connection = False

        # Returns: The request's body, sent whole or in chunks.
        def _body(self) -> bytes:
            if "chunked" not in str(self.headers.get("Transfer-Encoding") or "").lower():
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))
            out = []
            while size := int(self.rfile.readline().split(b";")[0] or b"0", 16):
                out.append(self.rfile.read(size))
                self.rfile.readline()
            while self.rfile.readline().strip():
                pass
            return b"".join(out)

        def _pass(self):
            if str(self.headers.get("Expect") or "").lower() == "100-continue":
                self.send_response_only(100)
                self.end_headers()
            body = self._body()
            if not self.host:
                return self._say(400, "Haskap's way to GitHub takes https addresses alone.")
            host = self.host.removesuffix(":443")
            status, headers, file, words = sent(
                settings, said, self.command, f"https://{host}{self.path}",
                {k: v for k, v in self.headers.items() if k.lower() not in HOP}, body)
            if file is None:
                return self._say(status, words)
            try:
                self.send_response(status)
                for k, v in headers:
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(file.stat().st_size))
                self.end_headers()
                if self.command != "HEAD":
                    with file.open("rb") as f:
                        shutil.copyfileobj(f, self.wfile)
            finally:
                shutil.rmtree(file.parent, ignore_errors=True)

        # Answers with Haskap's own ``words``, said on this command's error output too (git shows no body).
        def _say(self, status: int, words: str):
            sys.stderr.write(f"Haskap: {words}\n")
            data = json.dumps({"message": words}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _pass

    return Relay


# Starts the proxy for one command, ``said``.  Returns: Its address.
def serve(settings: dict, said: str) -> str:
    trust = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    trust.set_alpn_protocols(["http/1.1"])
    trust.load_cert_chain(settings["certificate"])
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler(settings, said, trust))
    server.daemon_threads = True
    server.handle_error = lambda *_a: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


# Returns: (gh's command, its environment) for ``args`` through the proxy at ``way``.
def gh(settings: dict, args: list[str], way: str) -> tuple[list[str], dict]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GITHUB_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "http_proxy", "HTTP_PROXY", "all_proxy",
                        "ALL_PROXY", "NO_PROXY", "no_proxy")}
    # (Not a token: gh asks for one before it sends anything. Haskap's sender puts the person's.)
    env.update(GH_TOKEN="haskap", GH_ENTERPRISE_TOKEN="haskap", GH_NO_UPDATE_NOTIFIER="1",
               GH_PROMPT_DISABLED="1", GH_TELEMETRY="false", HTTPS_PROXY=way, https_proxy=way,
               SSL_CERT_FILE=settings["authority"])
    if settings.get("host"):
        env.setdefault("GH_HOST", settings["host"])
    return [settings["gh"], *args], env


# Returns: (git's command, its environment) for ``args``, its connections to GitHub's hosts through the
#   proxy at ``way``. An address over SSH, for which the jail has no key, is the same one over HTTPS.
def git(settings: dict, args: list[str], way: str) -> tuple[list[str], dict]:
    more = []
    for h in settings["git_hosts"]:
        at = f"https://{h}/"
        for k, v in {f"http.{at}.proxy": way, f"http.{at}.sslCAInfo": settings["authority"],
                     f"http.{at}.sslVerify": "true", f"credential.{at}.helper": ""}.items():
            more += ["-c", f"{k}={v}"]
        for other in (f"git@{h}:", f"ssh://git@{h}/", f"git://{h}/"):
            more += ["-c", f"url.{at}.insteadOf={other}"]
    env = {k: v for k, v in os.environ.items()
           if k not in ("NO_PROXY", "no_proxy", "GIT_SSL_NO_VERIFY", "GIT_SSL_CAINFO")}
    return [*settings["git"], *more, *args], {**env, "GIT_TERMINAL_PROMPT": "0"}


def main(argv: list[str]) -> int:
    settings = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    name, args = argv[1], argv[2:]
    if name == "git" and not reaches(args):
        os.execv(settings["git"][0], [*settings["git"], *args])
    way = serve(settings, shlex.join([name, *args]))
    line, env = (gh if name == "gh" else git)(settings, args, way)
    try:
        return subprocess.call(line, env=env)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stderr.flush()
    # (A connection may still wait for an answer nobody reads.)
    os._exit(code if code >= 0 else 128 - code)
