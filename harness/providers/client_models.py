# harness/providers/client_models.py
# Purpose: The models each connection offers, as its own client or provider lists them: Claude
#   Code's initialize (the Claude plan), Codex's app-server model/list (the ChatGPT plan), the list
#   Kimi Code's CLI and an API key's provider already return (GET /v1/models, OpenRouter's
#   /api/v1/models), with what models.dev's pinned snapshot says of each. Kept per sign-in with a
#   short expiry; when the client cannot be asked, the last list it gave, "as of" when it gave it.
# Used by: harness.ui.server (GET /api/models), harness.ui.model_picker (the names kept for
#   chosen models: kept_name, keep_name; a connection's pinned list when its own was never
#   read: pinned_list),
#   harness.catalog.capabilities (a listed model is a catalogue model on that connection), harness.providers.availability (a listed model is
#   available: no Haskap list second-guesses it), harness.providers.models_command (`harness
#   models`), tests/providers/test_client_models.py.
#
# What models.yaml keeps is Haskap's own: billing, the controls, the evidence notes. Whether a
# model can be chosen is the client's answer here. Nothing is invented: a connection that was
# never listed has no models here, and a list that could not be read again keeps its time.
# A listing sends no model request (Claude Code's stream-json ends after initialize; Codex is
# started with no token and asked model/list only).
#
# What a client's answer reads as, and what the lists say of a model, is worked out in Rust
# (harness/platform/shared/native/src/providers/client_models.rs), which holds the lists read last.
#
# Cache: <state>/client-models.json (0600): {"version": 1, "routes": {route: {"key", "at",
# "models": [row], "subscription"?, "plan_tier"? (Claude Code's planTier), "sessions"? (the
# limits a session of the client reported: note_session)}}}. ``key`` is the client's pinned
# version and the route's connection generation: a new sign-in (after a Disconnect) or a new client reads again.
#
# Limits as each client reports them for this account (a row's ``client_context`` and
# ``client_max_output``; ``reported`` reads them, harness.catalog.capabilities.limits puts
# them before models.yaml and models.dev):
#   - Kimi Code: the CLI's ``GET /api/v1/models`` ``max_context_size``, which the CLI took from
#     Kimi's ``GET /models`` ``context_length`` for the signed-in account (kimi_signin.windows).
#     No output limit.
#   - The GitHub Copilot CLI: ``models.list`` ``capabilities.limits.max_context_window_tokens``
#     and ``max_output_tokens`` (copilot_cli.model_rows; ``max_prompt_tokens`` is kept there).
#   - Claude Code: ``initialize`` gives no window field; a model id Haskap runs that ends in
#     ``[1m]`` is the 1M window (1,000,000) by Claude Code's own naming. A session's
#     ``result.modelUsage[model].contextWindow`` and ``maxOutputTokens`` (note_session).
#   - Codex: ``model/list`` gives no limit (0.171.0's app-server schema: Model has no window or
#     output field); a session's ``thread/tokenUsage/updated`` ``tokenUsage.modelContextWindow``
#     (note_session).
#   - API keys: the provider's list (provider_keys.offered_limits): OpenRouter's
#     ``context_length`` and ``top_provider.max_completion_tokens``, Anthropic's
#     ``max_input_tokens`` and ``max_tokens``, Moonshot's ``context_length``; OpenAI's none.

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

from harness import providers
from harness.platform import native
from harness.runtime import file_lock

_RULES = native.part("client_models")

FILE = "client-models.json"
# How long a list is used before the client is asked again (while it can be asked).
TTL_S = 15 * 60
# Routes whose client lists no models: Haskap's own entries for them are kept (said as such).
OWN_LIST = ("kimi-code", "glm-coding")
# Routes whose session reports are the account's own (note_session). Not the GLM Coding Plan:
# Claude Code reports there a window of its own table for whichever suffix was asked for.
SESSION_REPORTS = frozenset({"claude-code", "chatgpt", "kimi-code"})
# Route states in which the client is not asked (nothing would answer for this account).
NOT_ASKED = frozenset({"not_connected", "expired", "rejected", "not_installed", "not_permitted",
                       "restricted", "unsupported", "other_method"})
_MU = threading.Lock()
_ADDED: dict = {"token": None, "models": {}}
_PARSED: dict = {}


# The names kept for chosen models (the composer's model picker names the model in use as its
# client named it when it was chosen, once the client's list no longer has it):
# <state>/composer-model-names.json (0600), {"route|model": name}, the newest NAMES_KEPT.
NAMES = "composer-model-names.json"
NAMES_KEPT = 200


# Returns: The names kept for chosen models ({} when missing or unreadable).
def _names() -> dict:
    from harness.paths import state_dir

    with contextlib.suppress(OSError, ValueError):
        got = json.loads((state_dir() / NAMES).read_text(encoding="utf-8"))
        if isinstance(got, dict):
            return {str(k): str(v) for k, v in got.items() if isinstance(v, str)}
    return {}


# Returns: The name kept for ``model`` on ``route``, or "".
def kept_name(route: str, model: str) -> str:
    return _names().get(f"{route}|{model}", "")


# Keeps ``name`` as the client's name for ``model`` on ``route`` (at most NAMES_KEPT, newest).
# Side effects: Writes <state>/composer-model-names.json (0600); a failed write keeps nothing.
def keep_name(route: str, model: str, name: str) -> None:
    from harness.paths import state_dir

    if not name:
        return
    names = _names()
    names.pop(f"{route}|{model}", None)
    names[f"{route}|{model}"] = name
    names = dict(list(names.items())[-NAMES_KEPT:])
    path = state_dir() / NAMES
    with contextlib.suppress(OSError):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(names), encoding="utf-8")
        os.chmod(tmp, 0o600)
        file_lock.replace(tmp, path)


# Returns: The cache file's path.
def _path() -> Path:
    from harness.paths import state_dir

    return state_dir() / FILE


# Returns: The cache document ({"version": 1, "routes": {}} when missing or not this shape),
#   parsed again only when the file changed (availability asks for every model it checks).
def _read() -> dict:
    tok = token()
    if "doc" in _PARSED and _PARSED.get("token") == tok:
        return _PARSED["doc"]
    doc = _parse()
    _PARSED.update(token=tok, doc=doc)          # (a missing file is one state too)
    return doc


# Returns: The cached lists as src/providers/client_models.rs holds them, made again when the file
#   changed.
def _lists():
    doc = _read()
    held = _PARSED.get("lists")
    if held is None or held[0] is not doc:
        held = (doc, _RULES.Lists(doc["routes"]))
        _PARSED["lists"] = held
    return held[1]


def _parse() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "routes": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("routes"), dict):
        return {"version": 1, "routes": {}}
    return doc


# Writes route_id's entry into the cache (0600, atomically).
def _store(route_id: str, entry: dict) -> None:
    from harness.runtime import private_json

    with _MU:
        doc = _parse()
        doc["routes"][route_id] = entry
        private_json.write_json(_path(), doc)


# Returns: What makes a list stale besides its age: the pinned client's version and the route's
#   connection generation ("" parts when they cannot be read).
def _key(route_id: str) -> str:
    from harness.providers import accounts
    from harness.runtime import toolchains

    name = {"claude-code": "claude_code", "chatgpt": "codex", "kimi-code": "kimi_code",
            "copilot": "copilot", "antigravity": "antigravity"}.get(route_id)
    version = ""
    if name:
        with contextlib.suppress(Exception):
            version = str((toolchains.declared().get(name) or {}).get("version") or "")
    gen = 0
    with contextlib.suppress(Exception):
        gen = accounts.generation(route_id)
    return f"{version}|{gen}"


# ---- reading each client's list


# Returns: Claude Code's initialize models as rows (_RULES.claude_rows), and its plan.
def _claude_rows() -> tuple[list[dict], dict]:
    from harness.subscription import claude_code

    got = claude_code.supported_models()
    rows = _RULES.claude_rows(got["models"])
    # The plan's tier with its multiplier ("max_20x"), which initialize does not give: Claude
    # Code's own `claude auth status --json` ``planTier`` (a status read; never a credential).
    plan_tier = ""
    with contextlib.suppress(Exception):
        plan_tier = str(claude_code.auth_status().get("planTier") or "")[:40]
    return rows, {"subscription": got.get("subscription") or "", "plan_tier": plan_tier}


# Returns: Codex's model/list as rows (models it marks hidden left out).
def _codex_rows() -> tuple[list[dict], dict]:
    from harness.paths import codex_home
    from harness.subscription import codex_runtime, openai_signin

    return _RULES.codex_rows(codex_runtime.list_models(codex_home() / "models",
                                                       base_url=openai_signin.api_base())), {}


# The rows of the GitHub Copilot CLI's and the Antigravity CLI's own model lists, and of what
# Haskap itself knows (src/providers/client_models.rs).
copilot_rows = _RULES.copilot_rows
antigravity_rows = _RULES.antigravity_rows


# Returns: The GitHub Copilot CLI's model list for its signed-in account, read now from the CLI's
#   own SDK server (no model request).
# Errors: whatever the read raised; LookupError when the CLI holds no sign-in.
def _copilot_ask() -> tuple[list[dict], dict]:
    from harness.subscription import copilot_cli, copilot_signin

    with copilot_cli.LOCK:
        got = copilot_cli.read_account(quota=False)
    if not (got.get("account") or {}).get("signed_in"):
        raise LookupError("the GitHub Copilot CLI holds no sign-in")
    return copilot_rows(got.get("models") or []), {
        "subscription": copilot_signin.plan_name(copilot_signin.account())}


# Returns: The Antigravity CLI's model list for its signed-in account, read now from its own
#   ``models`` (no model request).
# Errors: whatever the read raised; LookupError when the CLI holds no Google sign-in.
def _antigravity_ask() -> tuple[list[dict], dict]:
    from harness.subscription import antigravity_cli

    if antigravity_cli.sign_in_status().get("method") != "google":
        raise LookupError("the Antigravity CLI holds no Google sign-in")
    return antigravity_rows(antigravity_cli.models()), {}


# Keeps ``rows`` (listing rows) as route_id's list, read now by another caller of the client (a
#   sign-in or refresh that already asked it).
def note(route_id: str, rows: list[dict], extra: dict | None = None) -> None:
    new = {"key": _key(route_id), "at": time.time(), "models": rows,
           **{k: v for k, v in (extra or {}).items() if v}}
    old = _read()["routes"].get(route_id)
    if isinstance(old, dict) and old.get("key") == new["key"] \
            and isinstance(old.get("sessions"), dict):
        new["sessions"] = old["sessions"]
    with contextlib.suppress(OSError):
        _store(route_id, new)


# Returns: The list the provider gave for an API key, OpenRouter or Kimi Code (``offered``, read
#   by Haskap's key check or Kimi Code's CLI), as rows; None when none was read.
def _offered_rows(route_id: str, route) -> list[dict] | None:
    offered = getattr(route, "offered", None)
    a = providers.adapter(route_id)
    if offered is None or a is None:
        return None
    return _RULES.offered_rows(route_id, a.serves, sorted(offered), _offered_limits(route_id),
                               _yaml_models())


# Returns: The limits route_id's list gave for this account, {id: {"context"?, "max_output"?}}:
#   Kimi Code's windows (kimi_signin.windows) or an API key's provider's (provider_keys);
#   {} when none were read.
def _offered_limits(route_id: str) -> dict[str, dict]:
    with contextlib.suppress(Exception):
        if route_id == "kimi-code":
            from harness.subscription import kimi_signin

            if kimi_signin.account() is not None:
                return {m: {"context": n} for m, n in kimi_signin.windows().items()}
            return {}
        from harness.runtime import provider_keys

        if route_id in provider_keys.PROVIDERS:
            return provider_keys.offered_limits(route_id)
    return {}


# Returns: The rows a client gave, read now (Errors: whatever the client raised).
def _ask(route_id: str, route) -> tuple[list[dict], dict]:
    if route_id == "claude-code":
        return _claude_rows()
    if route_id == "chatgpt":
        return _codex_rows()
    if route_id == "copilot":
        return _copilot_ask()
    if route_id == "antigravity":
        return _antigravity_ask()
    rows = _offered_rows(route_id, route)
    if rows is None and route_id in OWN_LIST:
        # Its client lists none: the entries Haskap already had for it, said as Haskap's.
        from harness.catalog import capabilities

        known = _yaml_models()
        return _RULES.own_rows([
            (ref, str((known.get(ref) or {}).get("name") or ref))
            for ref in capabilities.models_on(route_id) if ref in known]), {"catalogue": True}
    if rows is None:
        raise LookupError("no list was read for this connection yet")
    return rows, {}


# Returns: A listing as callers see it: each row with its facts (its window and output limit as
#   Haskap uses them with where each came from, its price and release day).
def _view(route_id: str, entry: dict | None, *, fresh: bool, error: str = "") -> dict:
    return _RULES.view(route_id, entry, fresh, error, _yaml_models())


# Returns: route_id's models: read from its client when the last list is older than TTL_S, from
#   another sign-in or client version, or ``refresh``; else the last list. When the client
#   cannot be asked (signed out, not installed, offline, an error), the last list it gave with
#   "fresh": False, its "at" and the "error"; no models at all when it never gave one.
#   {"route", "route_name", "client", "models": [{"id" (what the client calls it), "model"
#   (Haskap's reference), "name", "description", "default", "efforts", "default_effort",
#   "context"?, "price"?, "released"?, "known"}], "at", "fresh", "error", "effort"}.
def listing(route_id: str, *, refresh: bool = False, rts=None) -> dict:
    from harness.providers import accounts

    if rts is None:
        rts = accounts.routes()
    route = rts.get(route_id)
    entry = _read()["routes"].get(route_id)
    key = _key(route_id)
    if not isinstance(entry, dict):
        entry = None
    if (entry and not refresh and entry.get("key") == key
            and time.time() - float(entry.get("at") or 0) < TTL_S):
        return _view(route_id, entry, fresh=True)
    if route is None or not route.connected or route.state in NOT_ASKED:
        why = (route.reason if route is not None and route.reason else "not connected")
        return _view(route_id, entry, fresh=False, error=why)
    try:
        rows, extra = _ask(route_id, route)
    except Exception as exc:  # noqa: BLE001 - said, and the last list shown with its time
        return _view(route_id, entry, fresh=False, error=str(exc)[:300] or type(exc).__name__)
    new = {"key": key, "at": time.time(), "models": rows, **{k: v for k, v in extra.items() if v}}
    if entry and entry.get("key") == key and isinstance(entry.get("sessions"), dict):
        # (What the same sign-in's sessions reported stands across a new list.)
        new["sessions"] = entry["sessions"]
    with contextlib.suppress(OSError):
        _store(route_id, new)
    return _view(route_id, new, fresh=True)


# Returns: The last list route_id's client gave (no client is asked), as ``listing`` shapes it.
def last(route_id: str) -> dict:
    entry = _read()["routes"].get(route_id)
    return _view(route_id, entry if isinstance(entry, dict) else None, fresh=False)


# Returns: Haskap's own pinned list of route_id's models, as ``listing`` shapes it, with
#   "pinned_list": True and no time: for OpenRouter its whole published list
#   (config/openrouter-prices.json, the models that answer in text), else models.yaml's entries
#   served on it. For a connection whose own list was never read (the model picker shows it so
#   that a connection never disappears). No models when Haskap pins none. No client is asked.
def pinned_list(route_id: str) -> dict:
    a = providers.adapter(route_id)
    rows: list[dict] = []
    with contextlib.suppress(Exception):
        if route_id == "openrouter" and a is not None:
            from harness.providers import models_dev, openrouter

            listed = json.loads(openrouter.LIST.read_text(encoding="utf-8")).get("models") or {}
            named = []
            for mid, info in sorted(listed.items()):
                if "text" not in ((info or {}).get("output_modalities") or ["text"]):
                    continue
                ref = f"{a.serves}/{mid}"
                named.append((ref, str((models_dev.record(ref) or {}).get("name") or mid)))
        else:
            named = [(ref, str(info.get("name") or ref)) for ref, info in _yaml_models().items()
                     if isinstance(info, dict) and route_id in (info.get("served_on") or {})]
        rows = _RULES.own_rows(named)
    view = _view(route_id, {"models": rows} if rows else None, fresh=False)
    return {**view, "pinned_list": True} if rows else view


# Returns: Whether the last list route_id's client gave names ``model`` (a reference, or the
#   client's own id). No client is asked.
def listed(route_id: str, model: str) -> bool:
    return _lists().listed(route_id, model)


# Returns: The reasoning efforts route_id's client listed for ``model`` in its last list (Claude
#   Code's supportedEffortLevels, Codex's supportedReasoningEfforts, the Copilot CLI's), or None
#   when it listed none for it or was never read. No client is asked.
def efforts(route_id: str, model: str) -> list[str] | None:
    return _lists().efforts(route_id, model)


# ---- limits as the client reported them


# Returns: The limits route_id's client reported for ``model`` for this account, from its last
#   list (a row's ``client_context`` / ``client_max_output``), else from what its sessions
#   reported (note_session): {"context"?, "max_output"?, "by"} ("by": who reported it, as the
#   picker names them: "Kimi", "Claude Code", an API key's provider), or {} when nothing was
#   reported. Haskap's own entries (``catalogue``) are not a report. No client is asked.
def reported(route_id: str, model: str) -> dict:
    out = _lists().limits(route_id, model)
    return {**out, "by": _RULES.reporter(route_id, route_id)} if out else {}


# Keeps what a session of route_id's client reported of ``model``'s limits (Claude Code's
# ``modelUsage`` contextWindow and maxOutputTokens, Codex's modelContextWindow, the Kimi Code
# CLI's ``usage_update`` size), under the route's current list, so later calls use it before
# models.yaml (``reported``). Only routes in SESSION_REPORTS; nothing for another route, no
# figure, or a cache that cannot be written.
def note_session(route_id: str, model: str, *, context: int | None = None,
                 max_output: int | None = None) -> None:
    if route_id not in SESSION_REPORTS or "/" not in model:
        return
    got = {k: int(v) for k, v in (("context", context), ("max_output", max_output))
           if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    if not got:
        return
    from harness.runtime import private_json

    with contextlib.suppress(OSError), _MU:
        doc = _parse()
        entry = doc["routes"].get(route_id)
        if not isinstance(entry, dict):
            entry = doc["routes"][route_id] = {"key": _key(route_id), "at": 0, "models": []}
        if not _RULES.session_noted(entry, model, got, time.time()):
            return
        private_json.write_json(_path(), doc)


# ---- the catalogue's view of listed models


# Returns: models.yaml's models (no listed ones), read once.
def _yaml_models() -> dict:
    from harness.catalog import capabilities

    return capabilities.raw().get("models") or {}


# Returns: Whether the provider's own list priced ``ref`` for the key in use (Alibaba Cloud Model
#   Studio's: harness.record.prices.PRICED_LISTS), so the spending cap can price it.
def _list_priced(route_id: str, ref: str) -> bool:
    from harness.record import prices

    if route_id not in prices.PRICED_LISTS:
        return False
    with contextlib.suppress(Exception):
        return prices.price_of(ref) is not None
    return False


# Returns: A value that changes when the cache file (its place, size and time) does, its place
#   alone when there is none.
def token():
    from harness.paths import state_dir

    path = f"{state_dir()}{os.sep}{FILE}"
    try:
        st = os.stat(path)
        return (path, st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return (path, None)    # missing: one state too, of this place


# Returns: What the catalogue adds for listed models: {ref: record} for each model a client
#   listed that models.yaml does not have (its name from the client, what it takes in, context
#   and output limit from the models.dev snapshot, served on that connection; on a connection
#   billed per token only one the snapshot prices, so the spending limit can price it), and
#   {ref: {"served_on": {route: {}}}} for one models.yaml has but not on that connection.
#   Recomputed only when the cache file changes.
def additions() -> dict:
    tok = token()
    if tok == _ADDED["token"]:
        return _ADDED["models"]
    out = _RULES.additions(_read()["routes"], _yaml_models(), _list_priced) \
        if tok[-1] is not None else {}
    _ADDED.update(token=tok, models=out)
    return out
