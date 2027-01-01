# adapters/qwen_code_adapter/sender.py
# Purpose: GitHub for Qwen Code's own runs, on the person's computer (harness.entries.senders): each
#   request the run's `gh` or `git` makes of it (shim/haskap_github.py), sent with the token the person
#   connected on Qwen Code's page, which never enters the run's jail:
#   * what only reads (GET, HEAD, a GraphQL query, git's fetch) as it is asked;
#   * anything else is first shown to the person, whole, and sent only on their yes: a review, a comment,
#     an edit; a push, with the branches it changes and the commits it brings;
#   * a file GitHub keeps elsewhere (a run's logs, a release's downloads) is read without the token, at an
#     address GitHub itself sent this run to and at no other.
#   Each is sent from a jail of its own whose one way out reaches that request's host alone
#   (shim/haskap_github_send.py).
# Used by: harness.entries.senders (SENDERS, for Qwen Code's runs), tests/entries/test_qwen_github.py.

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import NamedTuple

from adapters._shared import show_parts, signed_in_mcp
from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_github_send.py"
WEB, API = "github.com", "api.github.com"
# GitHub's own hosts, which take the person's token.
TOKEN = (WEB, API, "uploads.github.com", "raw.githubusercontent.com", "codeload.github.com")
# {a run's folder: the addresses GitHub sent it on to}.
_SENT_ON: dict[str, set[str]] = {}
# The headers of a request that are sent on (none that could make it another request).
HEADERS = ("accept", "accept-encoding", "accept-language", "content-type", "content-encoding", "user-agent",
           "git-protocol", "graphql-features", "if-none-match", "if-modified-since", "range")
# git's way to fetch from a repository and to push to one.
FETCH = re.compile(r"/[^/?#%]+/[^/?#%]+/git-upload-pack")
PUSH = re.compile(r"/[^/?#%]+/[^/?#%]+/git-receive-pack")
# A body under this many bytes goes to the sending jail in its request's variable (a variable holds 128 KiB).
INLINE = 64 * 1024
# The longest one request may take, in seconds.
LIMIT_S = 3600


# One of the servers a request may go to: ``host`` and ``port``, with its ``token`` ("" for none), whether it
# is its ``api``, whether it is the person's ``own`` (which may be on a private network), and the certificate
# authority (PEM) it needs.
class Server(NamedTuple):
    host: str
    token: str = ""
    api: bool = False
    port: int = 443
    own: bool = False
    ca: str = ""


# Returns: The server at ``host``:``port`` (``path`` on it) by the accounts connected (``values``: their
#   variables; ``ca``: an Enterprise Server's authority), None for one that is not GitHub's.
# Errors: ValueError when its account is not connected.
def server(host: str, port: int, path: str, values: dict, ca: str = "") -> Server | None:
    own = str(values.get("GH_HOST") or "").strip().lower()
    if own and host in (own, f"api.{own}", f"uploads.{own}") and port == int(values.get("GH_PORT") or 443):
        return Server(host, values.get("GH_ENTERPRISE_TOKEN") or "",
                      path.startswith("/api/") or host != own, port, True, ca)
    if host in TOKEN and port == 443:
        if not values.get("GH_TOKEN"):
            raise ValueError("GitHub is not connected on Qwen Code's page: connect it in its Setup.")
        return Server(host, values["GH_TOKEN"], host != WEB)
    return None


# Returns: Whether GraphQL request ``doc`` only reads: none of its operations is anything but a query.
def reads_only(doc) -> bool:
    words = doc.get("query") if isinstance(doc, dict) else None
    if not isinstance(words, str):
        return False
    plain = re.sub(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|#[^\n]*', " ", words)
    depth, top = 0, []
    for t in re.findall(r"[A-Za-z_]\w*|[{}()]", plain):
        if t in "{(":
            depth += 1
        elif t in "})":
            depth -= 1
        elif depth == 0:
            top.append(t)
    return depth == 0 and not {"mutation", "subscription"} & set(top)


# Returns: ``body`` (of ``kind``) as the person is shown it.
def shown(body: bytes, kind: str) -> str:
    if not body:
        return "(nothing more)"
    try:
        doc = json.loads(body)
    except ValueError:
        doc = None
    if isinstance(doc, dict):
        if isinstance(doc.get("query"), str) and isinstance(doc.get("variables"), dict):
            # (What it says, then the words GitHub's own gh asks with.)
            doc = {**doc["variables"], "asked with": " ".join(doc["query"].split())}
        lines = []

        def tell(value, name: str) -> None:
            if isinstance(value, dict) and value:
                for k, v in value.items():
                    tell(v, f"{name}.{k}" if name else str(k))
            elif isinstance(value, list) and value:
                for n, v in enumerate(value, 1):
                    tell(v, f"{name} {n}")
            else:
                lines.append(f"{name}: {value if isinstance(value, str) else json.dumps(value)}")

        tell(doc, "")
        return "\n".join(lines) or "(nothing more)"
    try:
        text = body.decode("utf-8")
        if text.isprintable() or not re.search(r"[\x00-\x08\x0e-\x1f]", text):
            return text
    except UnicodeDecodeError:
        pass
    return f"A file of {len(body)} bytes ({kind or 'no type given'}), sha256 {hashlib.sha256(body).hexdigest()}"


# Returns: The environment of the jail a request is sent from.
def jail_env(to: Server) -> dict[str, str]:
    from harness.entries import broker

    return {"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}",
            **({"GH_TOKEN": to.token} if to.token else {}), **({"HASKAP_GITHUB_CA": to.ca} if to.ca else {})}


# Returns: The broker's last word on ``what`` of request ``ask`` (shim/haskap_github_send.py), done in a jail
#   of its own with ``env``; ``file`` is the run's file its body is in, ``more`` the jail's other settings.
def _jailed(ctx, what: list[str], ask: dict, env: dict, file: Path | None, **more) -> dict:
    last, _ = ctx.jailed(["/usr/bin/python3", "-I", str(SHIM), *what],
                         env={**env, "HASKAP_GITHUB_REQUEST": json.dumps(ask)},
                         ro=[HERE / "shim", *([file] if file else [])], timeout_s=LIMIT_S, **more)
    if last.get("event") != "exited" or last.get("returncode") != 0:
        why = str(last.get("reason") or last.get("output") or "")[-300:].strip()
        raise ValueError(f"GitHub could not be asked ({why or 'no reason given'})")
    return last


# Returns: What the person is asked about request ``ask`` with ``body`` (of ``kind``; ``file`` as in _jailed),
#   which ``said``, the command the run says it is of, makes: (the question, what it is about).
def question(ctx, ask: dict, body: bytes, file: Path | None, kind: str, said: str) -> tuple[str, str]:
    at = urllib.parse.urlsplit(ask["url"])
    about = f"For the command: {said}\n\n" if said else ""
    if PUSH.fullmatch(at.path):
        last = _jailed(ctx, ["describe"], ask, {"HOME": "/tmp", "LANG": "C.UTF-8",
                                                "PYTHONDONTWRITEBYTECODE": "1"}, file, rw=[],
                       chdir=HERE / "shim")
        where = at.netloc + at.path.removesuffix("/git-receive-pack").removesuffix(".git")
        return f"Push to {where} with your GitHub account? Qwen Code asks to send", \
            about + str(last.get("output") or "").strip()
    return "Do this on GitHub with your account? Qwen Code asks to send", \
        f"{about}{ask['method']} {ask['url']}\n\n{shown(body, kind)}"


# Returns: (the body of ``req``, the run's file it is in or None).
def _body(req: dict, ctx) -> tuple[bytes, Path | None]:
    if req.get("file"):
        file = Path(os.path.realpath(str(req["file"])))
        with file_lock.temporary_folder(prefix="haskap-github-") as tmp:
            return ctx.file(str(file), Path(tmp) / "body").read_bytes(), file
    try:
        return base64.b64decode(str(req.get("body") or ""), validate=True), None
    except binascii.Error:
        raise ValueError("the request could not be read") from None


# Returns: Whether ``method`` ``path`` with ``body`` on ``to`` only reads (``doc``: its GraphQL, or None).
def reads(to: Server, method: str, path: str, body: bytes, doc) -> bool:
    if method in ("GET", "HEAD"):
        return True
    if method != "POST":
        return False
    if doc is not None:
        return reads_only(doc)
    # (git first tries its way to push with an empty message.)
    return not to.api and (FETCH.fullmatch(path) is not None
                           or (PUSH.fullmatch(path) is not None and body == b"0000"))


# Returns: The folder of the run's scratch that the answer to request ``req`` of the run of ``ctx`` is in
#   (None: the person said no), and what the run is told then.
# Errors: ValueError saying why it was not sent.
def _sent(req: dict, ctx) -> tuple[Path | None, str]:
    from harness.entries import accounts, senders

    method, url = str(req.get("method") or "").upper(), str(req.get("url") or "")
    said = " ".join(str(req.get("command") or "").split())[:500]
    given = req.get("headers") if isinstance(req.get("headers"), dict) else {}
    headers = {str(k).lower(): str(v) for k, v in given.items()
               if str(k).lower() in HEADERS or str(k).lower().startswith("x-github-")}
    at = urllib.parse.urlsplit(url)
    host, port = (at.hostname or "").lower(), at.port or 443
    if at.scheme != "https" or at.username or re.search(r"[^\x21-\x7e]", url) or not method.isalpha():
        raise ValueError("Haskap's way to GitHub takes its https addresses alone.")
    manifest = ctx.entry.manifest
    to = server(host, port, at.path, accounts.env_for(manifest),
                accounts.files_for(manifest).get("GH_ENTERPRISE_CA_FILE") or "")
    sent_on = _SENT_ON.setdefault(str(ctx.folder), set())
    if to is None:
        if url not in sent_on or method not in ("GET", "HEAD"):
            raise ValueError(f"{host} is not GitHub's, so Haskap did not send it.")
        if port != 443:
            raise ValueError(f"{host} is on a port of its own, so Haskap did not send it.")
        to = Server(host)
    (body, file), doc = _body(req, ctx), None
    ask = {"method": method, "url": url, "headers": headers, "api": to.api}
    if to.api and at.path in ("/graphql", "/api/graphql") and "content-encoding" not in headers:
        # (Sent as it was read here: a name given twice cannot be read otherwise there.)
        doc, ask["as_read"] = json.loads(body or b"null"), True
    # (Its bytes go with it, or the run's file they are in, taken only as it is now.)
    if len(body) < INLINE:
        file = None
        ask["body"] = base64.b64encode(body).decode() if body or method in ("POST", "PUT", "PATCH") else None
    else:
        ask.update(file=str(file), sha256=hashlib.sha256(body).hexdigest())
    if not reads(to, method, at.path, body, doc):
        if "content-encoding" in headers:
            raise ValueError("A packed request that changes something cannot be shown, so it was not sent.")
        asked, about = question(ctx, ask, body, file, headers.get("content-type", ""), said)
        if no := show_parts.refused(show_parts.asked(ctx, asked, about), "GitHub"):
            return None, no
    work = ctx.work("github")
    try:
        last = _jailed(ctx, ["send", str(work)], ask, jail_env(to), file, rw=[work], chdir=work,
                       **({"hosts": (host,)} if not to.own else {"ports": {host: (port,)}}))
    except BaseException:
        senders.done(work)
        raise
    # (Its jail says where GitHub sent it on to; the answer's own files the run can write.)
    sent_on.update(line[9:] for line in str(last.get("output") or "").splitlines()
                   if line.startswith("LOCATION "))
    return work, ""


# Returns: {"sent", "text"} for request ``req`` ({"method", "url", "headers", "body" | "file", "command"}) of
#   the run of ``ctx``: "text" names, as JSON, the folder its answer is in, or says why there is none.
def github(req: dict, ctx) -> dict:
    try:
        work, no = _sent(req, ctx)
    except (ValueError, OSError) as exc:
        return {"sent": False, "text": str(exc)}
    return {"sent": False, "text": no} if work is None else \
        {"sent": True, "text": json.dumps({"folder": str(work)})}


# (And the remote tool servers they signed in to in their browser.)
SENDERS = {"github": github, signed_in_mcp.SENDER: signed_in_mcp.handle}
