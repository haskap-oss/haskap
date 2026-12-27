# adapters/jcode_adapter/person_browser.py
# Purpose: jcode's browser tool in the person's own browser, for a task with a "browser: mine" line:
#   each action its command in the jail asks for (shim/haskap_jcode_browser.mjs) is done here, on
#   this computer, through the Browser Agent Bridge the person set up in that browser themselves
#   (upstream's `jcode browser setup`: its extension and its native host, which listens on
#   127.0.0.1 and names itself in browser-agent-bridge/host-<port>.json). The jail never reaches
#   that bridge. The person is asked once a run whether jcode may use their browser and read its
#   pages; after that, before each action that opens, changes or sends something, with every word
#   of it, unless they allowed everything on that site for the run.
# Used by: adapters/jcode_adapter/sender.py, tests/entries/test_jcode_person_browser.py.

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from adapters.jcode_adapter import asking

# In the run's folder of Haskap's own files (runner.TOOLS_DIR, never writable by the jail): the
# browser the task's line names.
CHOSEN = Path("jcode-tools") / "person-browser"
RECORD = "person-browser.jsonl"
PORTS = range(8766, 8776)
# Longer than the bridge's own wait for an answer (30 seconds, and a fingerprint's 20).
ANSWER_S = 100
# Actions that only look, or only change which of its own tabs it works in.
FREE = frozenset({
    "ping", "listTabs", "getActiveTab", "listFrames", "getContent", "getInteractables",
    "preexplore", "screenshot", "scroll", "waitFor", "getAuthContext", "listDownloads", "listForks",
    "vaultStatus", "setActiveTab", "switchTab", "killFork"})
OPENS = frozenset({"navigate", "newSession", "newWindow"})
# Actions on one page, which the person may allow for its whole site.
ON_PAGE = frozenset({"click", "type", "fillForm", "uploadFile", "dropFile", "evaluate", "navigate",
                     "newSession", "newWindow"})
# What the person allowed, by the run's folder of senders: the sites, and "" for the browser itself.
# Kept here, where the jail cannot write.
_ALLOWED: dict[str, set[str]] = {}
_LOCK = threading.Lock()


# Returns: Where the bridge's native hosts name themselves (rust-cli/src/registry.rs there).
def registry_dir() -> Path:
    run = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(run) if run and Path(run).is_dir() else Path(tempfile.gettempdir())
    return base / "browser-agent-bridge"


# Returns: The hosts named there by this person ([{"port", "browser", "process"}]), by port.
def hosts() -> list[dict]:
    out = []
    for path in sorted(registry_dir().glob("host-*.json")):
        try:
            if path.is_symlink() or (hasattr(os, "getuid") and path.stat().st_uid != os.getuid()):
                continue
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("port") in PORTS:
            out.append(doc)
    return sorted(out, key=lambda d: d["port"])


# Returns: Whether host ``doc`` serves the browser called ``name`` ("" for any).
def _serves(doc: dict, name: str) -> bool:
    program = str(doc.get("process") or "").lower().replace("\\", "/").rsplit("/", 1)[-1]
    return not name or name in str(doc.get("browser") or "").lower() or name in program


# Returns: (an open connection to the person's bridge in the browser called ``name``, that browser's
#   name).
# Errors: ConnectionError when none answers, saying what to do.
def connect(name: str = ""):
    from websockets.sync.client import connect as ws_connect

    for doc in hosts():
        if not _serves(doc, name):
            continue
        try:
            ws = ws_connect(f"ws://127.0.0.1:{doc['port']}", max_size=128 * 1024 * 1024,
                            open_timeout=5, proxy=None)
        except Exception:  # noqa: BLE001, S112 - a host that has gone; the next one
            continue
        return ws, str(doc.get("browser") or name or "browser")
    raise ConnectionError(
        f"The person's own {name or 'browser'} is not connected: the Browser Agent Bridge does not "
        "answer. The person sets it up once with `jcode browser setup` (github.com/1jehuang/"
        "firefox-agent-bridge) and keeps that browser open.")


# Returns: The bridge's answer to ``action`` ({"ok", "result" | "error"}).
def tell(ws, action: str, params: dict) -> dict:
    ws.send(json.dumps({"action": action, "params": params}))
    while True:
        got = json.loads(ws.recv(timeout=ANSWER_S))
        if isinstance(got, dict) and got.get("type") != "ready":
            got.pop("id", None)
            return got


# Returns: The site of address ``url`` (its host), "" for a page of the browser's own.
def site(url) -> str:
    u = urlsplit(str(url or ""))
    return (u.hostname or "") if u.scheme in ("http", "https") else ""


# Returns: Whether ``value`` names a file for the bridge to read itself: it would read any of the
#   person's, so the jail's command reads the run's own files and sends their bytes.
def names_file(value) -> bool:
    if isinstance(value, dict):
        return "filePath" in value or ("path" in value and "file" not in value) \
            or any(names_file(v) for v in value.values())
    return isinstance(value, list) and any(names_file(v) for v in value)


# Returns: ``value`` as the person is shown it: a file's bytes as its size.
def shown(value):
    if isinstance(value, dict):
        if isinstance(value.get("data"), str) and "name" in value:
            return f"{value['name']} ({len(value['data']) * 3 // 4} bytes)"
        return {k: shown(v) for k, v in value.items()}
    return [shown(v) for v in value] if isinstance(value, list) else value


# Returns: The details of ``params`` a line each, every word of them.
def details(params: dict) -> str:
    return "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                     for k, v in shown(params).items() if k not in ("tabId", "windowId", "focus"))


# Asks once a run whether jcode may use the person's own browser.
# Returns: "" when it may, else why not.
def _use(ctx, browser: str, allowed: set[str]) -> str:
    from harness.ui.words import tr

    if "" in allowed:
        return ""
    n, why = asking.show(ctx, tr(
        "Let jcode work in your own browser ({browser}) for this run? You asked for it in the task. "
        "It can then read every page open there, with your sign-ins. Before it opens, fills in, "
        "clicks, runs or sends anything, Haskap asks you and shows you exactly what.",
        browser=browser), "", [tr("Let it"), tr("Don't let it")])
    asking.keep(ctx, RECORD, {"asked": "use", "browser": browser, "decision":
                              {0: "yes", 1: "no"}.get(n, "unanswered")})
    if n == 0:
        allowed.add("")
        return ""
    return why or "The person does not let jcode use their own browser in this run."


# Asks whether ``action`` may be done on ``where`` (a site, "" for none).
# Returns: "" when it may, else why not.
def _allowed(ctx, action: str, params: dict, where: str, allowed: set[str]) -> str:
    from harness.ui.words import tr

    whole = bool(where) and action in ON_PAGE
    if action in FREE or (whole and where in allowed):
        return ""
    head = (tr("jcode wants to do this in your own browser, on {site}: {action}", site=where,
               action=action) if where else
            tr("jcode wants to do this in your own browser: {action}", action=action))
    choices = [tr("Allow it"),
               *([tr("Allow everything on {site} for this run", site=where)] if whole else []),
               tr("Don't allow it")]
    n, why = asking.show(ctx, head, details(params), choices)
    yes = n is not None and n < len(choices) - 1
    asking.keep(ctx, RECORD, {"asked": action, "site": where, "params": shown(params), "decision":
                              "unanswered" if n is None else "yes" if yes else "no"})
    if yes and whole and n == 1:
        allowed.add(where)
    if yes:
        return ""
    return f"The person did not answer ({why}): nothing was done." if n is None else \
        "The person did not allow it: nothing was done."


# Does ``req`` ({"action", "params"}) of the run whose sender context is ``ctx``.
# Returns: {"sent", "text"}: the bridge's answer as JSON ({"ok", "result" | "error"}).
def act(req: dict, ctx) -> dict:
    def answer(ok: bool, **more) -> dict:
        return {"sent": ok, "text": json.dumps({"ok": ok, **more}, ensure_ascii=False)}

    scratch = ctx.folder.parent
    try:
        name = (scratch / CHOSEN).read_text(encoding="utf-8").strip().lower()
    except OSError:
        return answer(False, error="This run's task does not ask for the person's own browser.")
    try:
        req = asking.request(req, ctx)
    except ValueError as exc:
        return answer(False, error=str(exc))
    if req is None:
        return answer(True)
    action, params = req.get("action"), req.get("params") or {}
    if not isinstance(action, str) or not isinstance(params, dict):
        return answer(False, error="Missing action")
    if names_file(params):
        return answer(False, error="A file is given by its bytes, not by its name.")
    with _LOCK:
        allowed = _ALLOWED.setdefault(str(ctx.folder), set())
    try:
        ws, browser = connect(name)
    except ConnectionError as exc:
        return answer(False, error=str(exc))
    try:
        if action != "ping":
            why = _use(ctx, browser, allowed)
            if why:
                return answer(False, error=why)
        url = params.get("url") if action in OPENS else None
        if action in OPENS and url in (None, "", "about:blank"):
            return _done(answer, tell(ws, action, params))
        where, tab = site(url), None
        # (An address that is no website, such as a file's, belongs to no site they allowed.)
        if action not in FREE and action not in OPENS:
            # The page it is on, asked of the browser itself.
            now = tell(ws, "getActiveTab", {k: params[k] for k in ("tabId", "windowId")
                                            if k in params})
            tab = now.get("result") if now.get("ok") else None
            if isinstance(tab, dict):
                where = site(tab.get("url"))
                params = {**params, "tabId": tab.get("tabId")}
        why = _allowed(ctx, action, params, where, allowed)
        if why:
            return answer(False, error=why)
        if tab:
            now = tell(ws, "getActiveTab", {"tabId": tab.get("tabId")})
            if site((now.get("result") or {}).get("url")) != where:
                return answer(False, error="That page went to another site while the person was "
                                           "asked: nothing was done. Look at it again.")
        return _done(answer, tell(ws, action, params))
    except Exception as exc:  # noqa: BLE001 - the browser closed, or gave no answer
        return answer(False, error=f"The person's browser did not answer ({exc}).")
    finally:
        ws.close()


# Returns: The bridge's answer ``got`` as the sender's.
def _done(answer, got: dict) -> dict:
    return answer(bool(got.get("ok")), **{k: v for k, v in got.items() if k != "ok"})
