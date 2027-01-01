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

from adapters._shared.shown_address import UNSEEN, site, spelled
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
# What the person allowed, by the run's folder of senders: the sites, and "" for the browser itself;
# beside them the ids of the tabs jcode opened itself. Kept here, where the jail cannot write.
_ALLOWED: dict[str, set] = {}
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


# Returns: The sites the action with ``params`` works on in tab ``tab``: the page's own, or those of
#   the frames in it that it names (a frame can be another site's: a payment's, a sign-in's).
def sites(ws, tab: dict, params: dict) -> list[str]:
    frame = params.get("frameId")
    if not params.get("allFrames") and frame in (None, 0):
        return [site(tab.get("url"))]
    got = tell(ws, "listFrames", {"tabId": tab.get("tabId")})
    frames = (got.get("result") or {}).get("frames") if got.get("ok") else None
    urls = [f.get("url") for f in frames or [] if isinstance(f, dict)
            and (params.get("allFrames") or f.get("frameId") == frame)]
    return sorted({site(u) for u in urls}) or [""]


# Returns: Whether ``value`` names a file for the bridge to read itself: it would read any of the
#   person's, so the jail's command reads the run's own files and sends their bytes.
def names_file(value) -> bool:
    if isinstance(value, dict):
        return "filePath" in value or ("path" in value and "file" not in value) \
            or any(names_file(v) for v in value.values())
    return isinstance(value, list) and any(names_file(v) for v in value)


# Returns: ``value`` with every address in it ("url", also in a list of actions) spelled as the browser opens it, so
#   that what the person is shown is what is opened.
# Errors: ValueError when one has no host.
def as_opened(value):
    if isinstance(value, dict):
        return {k: spelled(v) if k == "url" and isinstance(v, str) else as_opened(v) for k, v in value.items()}
    return [as_opened(v) for v in value] if isinstance(value, list) else value


# Returns: ``value`` as the person is shown it: a file's bytes as its size.
def shown(value):
    if isinstance(value, dict):
        if isinstance(value.get("data"), str) and "name" in value:
            return f"{value['name']} ({len(value['data']) * 3 // 4} bytes)"
        return {k: shown(v) for k, v in value.items()}
    return [shown(v) for v in value] if isinstance(value, list) else value


# Returns: The details of ``params`` a line each, every word of them, a character that nobody sees by its number.
def details(params: dict) -> str:
    said = "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                     for k, v in shown(params).items() if k not in ("tabId", "windowId", "focus"))
    return UNSEEN.sub(lambda m: f"\\u{ord(m[0]):04x}", said)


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


# Asks whether ``action`` may be done on ``where`` (its sites, "" for a page that is none). Only one
# site can be allowed for the run, and it covers what is done on that site alone. ``leaves``: the
# address of the page of theirs it takes away.
# Returns: "" when it may, else why not.
def _allowed(ctx, action: str, params: dict, where: list[str], allowed: set,
             leaves: str = "") -> str:
    from harness.ui.words import tr

    named = [w for w in where if w]
    whole = len(where) == 1 and bool(named) and action in ON_PAGE
    if action in FREE or (whole and named[0] in allowed):
        return ""
    head = (tr("jcode wants to do this in your own browser, on {site}: {action}",
               site=", ".join(named), action=action) if named else
            tr("jcode wants to do this in your own browser: {action}", action=action))
    choices = [tr("Allow it"),
               *([tr("Allow everything on {site} for this run", site=named[0])] if whole else []),
               tr("Don't allow it")]
    n, why = asking.show(ctx, head, details(
        {**params, **({"in place of": leaves} if leaves else {})}), choices)
    yes = n is not None and n < len(choices) - 1
    asking.keep(ctx, RECORD, {"asked": action, "site": ", ".join(named), "params": shown(params),
                              "decision": "unanswered" if n is None else "yes" if yes else "no"})
    if yes and whole and n == 1:
        allowed.add(named[0])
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
    try:
        params = as_opened(params)
    except ValueError:
        return answer(False, error="That address cannot be read.")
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
        if action in ("newSession", "newWindow") and url in (None, "", "about:blank"):
            got = tell(ws, action, params)
            allowed.add(("tab", (got.get("result") or {}).get("tabId")))
            return _done(answer, got)
        where, tab, leaves = [site(url)], None, ""
        if action not in FREE and not (action in OPENS and (action != "navigate"
                                                            or params.get("newTab"))):
            # The page it is on, asked of the browser itself. (A fork is a tab by its name: from
            # here on it is that tab's id, so what is asked about is where it is done.)
            tab = _tab(ws, params)
            if tab is not None:
                params = {**{k: v for k, v in params.items() if k != "fork"},
                          "tabId": tab.get("tabId")}
                here = sites(ws, tab, params)
                if action not in OPENS:
                    where = here
                elif not _leaves(tab, here, allowed):
                    tab = None
                else:
                    # (It takes the person's page of another site away.)
                    where, leaves = ["", *where], str(tab.get("url"))
        why = _allowed(ctx, action, params, where, allowed, leaves)
        if why:
            return answer(False, error=why)
        if tab and action not in OPENS:
            now = _tab(ws, params)
            if now is None or sites(ws, now, params) != where:
                return answer(False, error="That page went to another site while the person was "
                                           "asked: nothing was done. Look at it again.")
        got = tell(ws, action, params)
        opened = got.get("result") if got.get("ok") and action in OPENS else None
        if isinstance(opened, dict) and (action != "navigate" or params.get("newTab")):
            allowed.add(("tab", opened.get("tabId")))
        return _done(answer, got)
    except Exception as exc:  # noqa: BLE001 - the browser closed, or gave no answer
        return answer(False, error=f"The person's browser did not answer ({exc}).")
    finally:
        ws.close()


# Returns: The tab ``params`` name ({"tabId", "url", ...}), None when the browser names none.
def _tab(ws, params: dict) -> dict | None:
    now = tell(ws, "getActiveTab", {k: params[k] for k in ("tabId", "windowId", "fork")
                                    if k in params})
    got = now.get("result") if now.get("ok") else None
    return got if isinstance(got, dict) else None


# Returns: Whether opening an address in ``tab`` (its sites ``here``) takes a page of the person's
#   away that they allowed nothing on.
def _leaves(tab: dict, here: list[str], allowed: set) -> bool:
    return ("tab", tab.get("tabId")) not in allowed and here[0] not in (allowed - {""}) \
        and tab.get("url") not in (None, "", "about:blank")


# Returns: The bridge's answer ``got`` as the sender's.
def _done(answer, got: dict) -> dict:
    return answer(bool(got.get("ok")), **{k: v for k, v in got.items() if k != "ok"})
