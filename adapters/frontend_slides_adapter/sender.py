# adapters/frontend_slides_adapter/sender.py
# Purpose: Frontend Slides' sharing on Vercel, done by Haskap on this computer with the person's
#   yes (harness.entries.senders). Upstream's scripts/deploy.sh signs in with the Vercel CLI and
#   runs `vercel deploy <folder> --yes --prod`; in a run the host's jail has neither the
#   person's token nor a way to Vercel, so its `vercel` (shim/vercel.py) hands the deck's files
#   over through the run's ask socket, and here, outside every jail the model drives, the
#   person is asked with exactly what would go online (each file, the project's name), and only
#   on their yes Haskap puts those same bytes on their own Vercel account through Vercel's REST
#   API, as the CLI does (POST /v2/files, POST /v13/deployments with target "production", then
#   its state until it is ready). When their account already has a project of that name, whose
#   site this would replace, they are asked about that too. The files are held in a private
#   folder of Haskap's, never the run's, so what is sent is what they were shown.
# Used by: harness.entries.senders (SENDERS, for runs of the frontend-slides entry),
#   tests/entries/test_frontend_slides_sharing.py.

from __future__ import annotations

import atexit
import base64
import binascii
import hashlib
import json
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

from harness import paths
from harness.runtime import file_lock

API = "https://api.vercel.com"
ACCOUNT = "vercel"
# The most a deployment holds on any of Vercel's plans (its own limit, bytes).
MOST = 1_000_000_000
# How long Vercel may take to have a deck online, and between two looks at it (s).
READY_S = 300
EVERY_S = 2.0
# The most file names shown in the question; the rest are counted. What a deck is not usually made
# of (a hidden file, or none of these kinds) is named first, so it is never among the counted.
SHOWN = 25
USUAL = (".html", ".css", ".js", ".mjs", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif",
         ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".webm", ".mp3", ".wav")
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
DECK = re.compile(r"[0-9a-f]{16,64}")
NOT_CONNECTED = ("No Vercel account is connected. The person connects theirs in Frontend Slides' "
                 "Setup in Haskap (an access token made at "
                 "https://vercel.com/account/settings/tokens); nothing was sent.")
_LOCK = threading.Lock()
# The decks being handed over in this run: {its id: its private folder}.
_DECKS: dict[str, Path] = {}


# An answer of Vercel's that is no success: its status and what it said.
class Refused(Exception):
    def __init__(self, status: int, said: str) -> None:
        super().__init__(said or f"Vercel answered {status}")
        self.status = status


# Vercel's API sends no redirects; one is refused, so the token goes to API alone.
class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None


# Returns: The person's Vercel account ({"VERCEL_TOKEN", "VERCEL_TEAM_ID"}), {} when it is not
#   connected.
def _account(entry) -> dict[str, str]:
    from harness.entries import accounts

    saved = accounts.env_for(entry.manifest)
    return saved if saved.get("VERCEL_TOKEN") else {}


# Asks Vercel's API ``path`` with ``account``'s token (for its team, when it names one).
# Returns: Its JSON answer. Errors: Refused for an error of Vercel's; OSError when not reached.
def _api(account: dict, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None, **query) -> dict:
    if account.get("VERCEL_TEAM_ID"):
        query["teamId"] = account["VERCEL_TEAM_ID"]
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {account['VERCEL_TOKEN']}", "User-Agent": "haskap",
        **(headers or {})})
    try:
        with urllib.request.build_opener(_Stay).open(req, timeout=120) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            said = json.loads(exc.read()).get("error", {}).get("message", "")
        except (ValueError, AttributeError):
            said = ""
        raise Refused(exc.code, str(said)[:300]) from exc
    return json.loads(raw or b"{}")


# Returns: ``path`` as a file's place in a deck. Errors: ValueError for one outside it.
def _place(path) -> str:
    p = PurePosixPath(str(path or ""))
    if p.is_absolute() or not p.parts or ".." in p.parts or "\\" in str(p) \
            or not str(p).isprintable():
        raise ValueError(f"{path!r} is not a file of the deck")
    if any(part.startswith(".env") for part in p.parts):
        raise ValueError(f"{path!r} holds settings and keys, which never go online")
    return str(p)


# Adds a piece of one file (``req``: "deck", "path", "data" in base64) to a deck handed over.
def _take(req: dict) -> dict:
    deck = str(req.get("deck") or "")
    if not DECK.fullmatch(deck):
        return {"sent": False, "text": "Haskap could not read that deck: nothing was sent."}
    with _LOCK:
        if deck not in _DECKS:
            # (On disk, in Haskap's own data: no run's jail sees it.)
            base = paths.data_dir() / "sending"
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            folder = Path(tempfile.mkdtemp(prefix="vercel-", dir=base))
            _DECKS[deck] = folder
            atexit.register(file_lock.rmtree, folder, ignore_errors=True)
        try:
            to = _DECKS[deck] / _place(req.get("path"))
            data = base64.b64decode(str(req.get("data") or ""), validate=True)
        except (ValueError, binascii.Error) as exc:
            return {"sent": False, "text": f"{exc}: nothing was sent."}
        held = sum(p.stat().st_size for p in _DECKS[deck].rglob("*") if p.is_file())
        if held + len(data) > MOST:
            return {"sent": False, "text": "Vercel takes at most 1 GB: nothing was sent."}
        to.parent.mkdir(parents=True, exist_ok=True)
        with to.open("ab") as fh:
            fh.write(data)
    return {"sent": True, "text": ""}


# Returns: ``n`` bytes as a person reads them.
def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


# Returns: The question to the person for a deck of ``files`` ([(its place in it, the file)]) as
#   project ``name``.
def question(files: list[tuple[str, Path]], name: str) -> str:
    # Returns: Whether the file at ``place`` is of a kind a deck is usually made of.
    def usual(place: str) -> bool:
        return place.lower().endswith(USUAL) and not any(
            part.startswith(".") for part in place.split("/"))

    first = sorted(files, key=lambda f: usual(f[0]))
    listed = "\n".join(f"- {place} ({_size(p.stat().st_size)})" for place, p in first[:SHOWN])
    more = len(files) - SHOWN
    return (f"Put this deck online on your Vercel account, as the project \"{name}\"? Anyone who "
            "has its link can open it, until you delete the project at "
            f"https://vercel.com/dashboard.\n\nWhat goes to Vercel ({len(files)} files, "
            f"{_size(sum(p.stat().st_size for _, p in files))} in all):\n{listed}"
            + (f"\n- and {more} more" if more > 0 else ""))[:4000]


# Puts ``files`` online as project ``name`` of ``account``.
# Returns: Its address. Errors: Refused, OSError, or ValueError when Vercel could not serve it.
def _deploy(account: dict, files: list[tuple[str, Path]], name: str) -> str:
    rows = []
    for place, path in files:
        data = path.read_bytes()
        sha = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        _api(account, "POST", "/v2/files", data,
             {"x-vercel-digest": sha, "Content-Type": "application/octet-stream"})
        rows.append({"file": place, "sha": sha, "size": len(data)})
    made = _api(account, "POST", "/v13/deployments", json.dumps(
        {"name": name, "files": rows, "target": "production",
         "projectSettings": {"framework": None}}).encode(),
        {"Content-Type": "application/json"}, skipAutoDetectionConfirmation="1")
    until = time.monotonic() + READY_S
    while made.get("readyState") not in ("READY", "ERROR", "CANCELED"):
        if time.monotonic() > until:
            break
        time.sleep(EVERY_S)
        made = {**made, **_api(account, "GET", f"/v13/deployments/{made['id']}")}
    if made.get("readyState") in ("ERROR", "CANCELED"):
        raise ValueError(str(made.get("errorMessage") or "Vercel could not build it"))
    # Its lasting address (the project's own), else this deployment's.
    lasting = sorted((str(a) for a in made.get("alias") or []), key=len)
    return "https://" + (lasting[0] if lasting else str(made["url"]))


# Returns: {"sent", "text"} for the deck in ``folder``, handed over before, as project ``name``:
#   asked of the person first (``ctx.ask``).
def _share(folder: Path, name: str, ctx, account: dict) -> dict:
    files = [(p.relative_to(folder).as_posix(), p) for p in sorted(folder.rglob("*"))
             if p.is_file()]
    if not NAME.fullmatch(name) or "---" in name:
        return {"sent": False, "text": "A Vercel project's name is lower-case letters, digits, "
                                       "'.', '_' and '-', without '---': nothing was sent."}
    if not any(place == "index.html" for place, _p in files):
        return {"sent": False, "text": "The deck has no index.html: nothing was sent."}

    # Returns: None when the person says yes to ``text`` (its first choice), else what to answer.
    def refused(text: str, choice: str) -> dict | None:
        got = ctx.ask(text, [choice, "Don't"])
        if got.get("answered") and got.get("choice") == 0:
            return None
        why = "The person chose not to" if got.get("answered") else \
            f"The person did not answer ({got.get('why') or 'no answer came'})"
        return {"sent": False, "text": f"{why}: nothing was put online."}

    no = refused(question(files, name), "Put it online")
    if no is not None:
        return no
    try:
        there = True
        try:
            _api(account, "GET", f"/v9/projects/{urllib.parse.quote(name)}")
        except Refused as exc:
            if exc.status != 404:
                raise
            there = False
        no = refused(f"Your Vercel account already has a project \"{name}\". Replace what its site "
                     "shows now with this deck?", "Replace it") if there else None
        return no or {"sent": True, "text": _deploy(account, files, name)}
    except Refused as exc:
        why = ("it did not accept the token: connect the account again in Frontend Slides' Setup"
               if exc.status in (401, 403) else str(exc))
        return {"sent": False, "text": f"Vercel did not put it online: {why}"}
    except (OSError, ValueError, KeyError) as exc:
        return {"sent": False, "text": f"Vercel did not put it online: {exc}"}
    finally:
        host = urllib.parse.urlsplit(API).hostname
        ctx.emit({"event": "adapter_control", "control": "hosts_reached", "hosts": {host: 1},
                  "reason": f"{host} (its sender on this computer)"})


# Returns: {"sent", "text"} for a request of its `vercel` (shim/vercel.py): "whoami", a piece of
#   a deck ("file") or "deploy".
def vercel(req: dict, ctx) -> dict:
    account = _account(ctx.entry)
    if not account:
        return {"sent": False, "text": NOT_CONNECTED}
    do = req.get("do")
    if do == "whoami":
        return {"sent": True, "text": "your Vercel account (connected in Haskap)"}
    if do == "file":
        return _take(req)
    if do == "deploy":
        with _LOCK:
            folder = _DECKS.pop(str(req.get("deck") or ""), None)
        if folder is None:
            return {"sent": False, "text": "No deck was handed over: nothing was sent."}
        try:
            return _share(folder, str(req.get("name") or ""), ctx, account)
        finally:
            file_lock.rmtree(folder, ignore_errors=True)
    return {"sent": False, "text": "Haskap does not do that with Vercel: nothing was sent."}


SENDERS = {"frontend-slides-vercel": vercel}
