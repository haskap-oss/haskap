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
from harness.runtime import file_lock

FILE = "client-models.json"
# How long a list is used before the client is asked again (while it can be asked).
TTL_S = 15 * 60
# Routes whose list is read by asking the official client itself.
ASKED = {"claude-code": "Claude Code", "chatgpt": "Codex", "copilot": "the GitHub Copilot CLI"}
# Routes whose client lists no models: Haskap's own entries for them are kept (said as such).
OWN_LIST = ("kimi-code", "glm-coding")
# Who reports a route's limits, as the picker says it ("as Kimi reported"); an API key's is its
# provider's name.
REPORTER = {"claude-code": "Claude Code", "chatgpt": "Codex", "copilot": "GitHub Copilot",
            "kimi-code": "Kimi"}
# Routes whose session reports are the account's own (note_session). Not the GLM Coding Plan:
# Claude Code reports there a window of its own table for whichever suffix was asked for.
SESSION_REPORTS = frozenset({"claude-code", "chatgpt", "kimi-code"})
# Claude Code's name for the 1M window (code.claude.com/docs/en/model-config: "[1m]").
ONE_M_SUFFIX, ONE_M = "[1m]", 1_000_000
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
            "copilot": "copilot"}.get(route_id)
    version = ""
    if name:
        with contextlib.suppress(Exception):
            version = str((toolchains.declared().get(name) or {}).get("version") or "")
    gen = 0
    with contextlib.suppress(Exception):
        gen = accounts.generation(route_id)
    return f"{version}|{gen}"


# ---- reading each client's list


# Returns: Claude Code's initialize models as rows. The "default" row stands for the model it
#   resolves to (``resolvedModel``), so choosing it picks that model.
def _claude_rows() -> tuple[list[dict], dict]:
    from harness.subscription import claude_code

    got = claude_code.supported_models()
    rows = []
    for m in got["models"]:
        value = str(m["value"])
        bare = str(m.get("resolvedModel") or value)
        efforts = [str(e) for e in m.get("supportedEffortLevels") or []] \
            if m.get("supportsEffort") else []
        row = {"id": value, "model": f"anthropic/{bare}",
               "name": str(m.get("displayName") or value),
               "description": str(m.get("description") or ""),
               "default": value == "default", "efforts": efforts, "default_effort": ""}
        if bare.endswith(ONE_M_SUFFIX):
            # The id Haskap runs asks Claude Code for the 1M window by name. (A row whose
            # ``value`` alone has it resolves to the bare id, which is what Haskap runs: no
            # window is reported for it until a session says one.)
            row["client_context"] = ONE_M
        rows.append(row)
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

    got = codex_runtime.list_models(codex_home() / "models", base_url=openai_signin.api_base())
    rows = []
    for m in got:
        slug = str(m.get("model") or m.get("id") or "")
        if not slug or m.get("hidden"):
            continue
        efforts = [str(e.get("reasoningEffort")) for e in m.get("supportedReasoningEfforts") or []
                   if isinstance(e, dict) and e.get("reasoningEffort")]
        rows.append({"id": str(m.get("id") or slug), "model": f"openai/{slug}",
                     "name": str(m.get("displayName") or slug),
                     "description": str(m.get("description") or ""),
                     "default": bool(m.get("isDefault")), "efforts": efforts,
                     "default_effort": str(m.get("defaultReasoningEffort") or "")})
    return rows, {}


# Returns: The GitHub Copilot CLI's models.list rows (harness.subscription.copilot_cli.model_rows)
#   as listing rows, references ``copilot/<id>``, with what the client said of each model: its
#   window, output limit, pictures and tool calls (``context``, ``max_output``, ``caps``), its
#   reasoning levels and its premium-request multiplier.
def copilot_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        caps = [c for c, on in (("tool_calls", r.get("tools")), ("vision", r.get("vision"))) if on]
        row = {"id": str(r["id"]), "model": f"copilot/{r['id']}", "name": str(r.get("name") or r["id"]),
               "description": str(r.get("vendor") or ""), "default": False,
               "efforts": list(r.get("efforts") or []),
               "default_effort": str(r.get("default_effort") or ""), "client_caps": caps}
        for k in ("context", "max_output"):
            if r.get(k):
                row["client_" + k] = int(r[k])
        if r.get("multiplier") is not None:
            row["multiplier"] = r["multiplier"]
        out.append(row)
    return out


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
    from harness.providers import models_dev

    lim = _offered_limits(route_id)
    rows = []
    for mid in sorted(offered):
        ref = mid if route_id == "kimi-code" and mid.startswith("kimi-code/") else f"{a.serves}/{mid}"
        known = _yaml_models().get(ref) or {}
        md = models_dev.record(ref) or {}
        row = {"id": mid, "model": ref, "name": str(known.get("name") or md.get("name") or mid),
               "description": str(md.get("description") or ""), "default": False,
               "efforts": [], "default_effort": ""}
        for k, v in (lim.get(mid) or {}).items():
            if k in ("context", "max_output") and isinstance(v, int) and v > 0:
                row["client_" + k] = v
        rows.append(row)
    return rows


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
    rows = _offered_rows(route_id, route)
    if rows is None and route_id in OWN_LIST:
        # Its client lists none: the entries Haskap already had for it, said as Haskap's.
        from harness.catalog import capabilities

        known = _yaml_models()
        return [{"id": providers.split(ref)[1] or ref, "model": ref,
                 "name": str((known.get(ref) or {}).get("name") or ref), "description": "",
                 "default": False, "efforts": [], "default_effort": ""}
                for ref in capabilities.models_on(route_id) if ref in known], {"catalogue": True}
    if rows is None:
        raise LookupError("no list was read for this connection yet")
    return rows, {}


# Returns: The facts shown beside a row on route_id: its window and output limit as Haskap uses
#   them (harness.catalog.capabilities.limits: the client's report, Haskap's notes, models.dev)
#   with where each came from (``context_source``, ``output_source``, FROM_*) and the words for
#   it (``context_words``, ``output_words``: "as Kimi reported", "Haskap's notes, until Kimi
#   reports it", "models.dev"); the snapshot's prices and release day; and whether models.yaml
#   has Haskap's own notes on it. A model the catalogue does not serve there: the client's
#   figures, else the snapshot's.
def _facts(row: dict, route_id: str = "") -> dict:
    from harness.catalog import capabilities
    from harness.providers import models_dev

    f = models_dev.facts(row["model"])
    lim = None
    with contextlib.suppress(Exception):
        lim = capabilities.limits(route_id, row["model"]) if route_id else None
    if lim is not None:
        f = {k: v for k, v in f.items() if k not in ("context", "max_output")}
        for k, src in (("context", "context"), ("max_output", "output")):
            if lim.get(k):
                f[k], f[src + "_source"] = lim[k], lim[src + "_source"]
                f[src + "_words"] = lim[src + "_words"]
    else:
        # The client's own figures (the GitHub Copilot CLI's) before the snapshot's.
        told = {k: row["client_" + k] for k in ("context", "max_output") if row.get("client_" + k)}
        a = providers.adapter(route_id) if route_id else None
        by = REPORTER.get(route_id) or (a.name if a else "the client")
        for k, v in told.items():
            f[k] = v
            src = "context" if k == "context" else "output"
            f[src + "_source"], f[src + "_words"] = "client", f"as {by} reported"
        for k, src in (("context", "context"), ("max_output", "output")):
            if f.get(k) and not f.get(src + "_source"):
                f[src + "_source"], f[src + "_words"] = "models.dev", "models.dev"
    keep = ("context", "max_output", "released", "price", "source", "context_source",
            "context_words", "output_source", "output_words")
    return {**{k: f[k] for k in keep if f.get(k)}, "known": row["model"] in _yaml_models()}


# Returns: A listing as callers see it.
def _view(route_id: str, entry: dict | None, *, fresh: bool, error: str = "") -> dict:
    a = providers.adapter(route_id)
    rows = [dict(r, **_facts(r, route_id)) for r in (entry or {}).get("models") or []]
    rows.sort(key=lambda r: not r.get("default"))
    return {"route": route_id, "route_name": a.name if a else route_id,
            "client": ASKED.get(route_id, a.name if a else route_id),
            "models": rows, "at": (entry or {}).get("at"), "fresh": fresh, "error": error,
            "effort": any(r.get("efforts") for r in rows),
            **({k: entry[k] for k in ("subscription", "plan_tier") if (entry or {}).get(k)}),
            **({"catalogue": True} if (entry or {}).get("catalogue") else {})}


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
            for mid, info in sorted(listed.items()):
                if "text" not in ((info or {}).get("output_modalities") or ["text"]):
                    continue
                ref = f"{a.serves}/{mid}"
                md = models_dev.record(ref) or {}
                rows.append({"id": mid, "model": ref, "name": str(md.get("name") or mid),
                             "description": "", "default": False, "efforts": [],
                             "default_effort": ""})
        else:
            for ref, info in _yaml_models().items():
                if isinstance(info, dict) and route_id in (info.get("served_on") or {}):
                    rows.append({"id": providers.split(ref)[1] or ref, "model": ref,
                                 "name": str(info.get("name") or ref), "description": "",
                                 "default": False, "efforts": [], "default_effort": ""})
    view = _view(route_id, {"models": rows} if rows else None, fresh=False)
    return {**view, "pinned_list": True} if rows else view


# Returns: Whether the last list route_id's client gave names ``model`` (a reference, or the
#   client's own id). No client is asked.
def listed(route_id: str, model: str) -> bool:
    entry = _read()["routes"].get(route_id)
    if not isinstance(entry, dict) or entry.get("catalogue"):
        # (Haskap's own entries, where the client lists none, are not the client's answer.)
        return False
    return any(isinstance(r, dict) and _is(r, model) for r in entry.get("models") or [])


# Returns: The reasoning efforts route_id's client listed for ``model`` in its last list (Claude
#   Code's supportedEffortLevels, Codex's supportedReasoningEfforts, the Copilot CLI's), or None
#   when it listed none for it or was never read. No client is asked.
def efforts(route_id: str, model: str) -> list[str] | None:
    entry = _read()["routes"].get(route_id)
    if not isinstance(entry, dict) or entry.get("catalogue"):
        return None
    for r in entry.get("models") or []:
        if isinstance(r, dict) and _is(r, model):
            got = [str(e) for e in r.get("efforts") or [] if isinstance(e, str)]
            return got or None
    return None


# ---- limits as the client reported them


# Returns: Whether listing row ``r`` is ``model`` (a reference, or the client's own id).
def _is(r: dict, model: str) -> bool:
    bare = providers.split(model)[1] or model
    return model in (r.get("model"), r.get("id")) or bare in (
        providers.split(str(r.get("model") or ""))[1], r.get("id"))


# Returns: The limits route_id's client reported for ``model`` for this account, from its last
#   list (a row's ``client_context`` / ``client_max_output``), else from what its sessions
#   reported (note_session): {"context"?, "max_output"?, "by"} ("by": who reported it, as the
#   picker names them: "Kimi", "Claude Code", an API key's provider), or {} when nothing was
#   reported. Haskap's own entries (``catalogue``) are not a report. No client is asked.
def reported(route_id: str, model: str) -> dict:
    entry = _read()["routes"].get(route_id)
    if not isinstance(entry, dict):
        return {}
    out: dict = {}
    for r in [] if entry.get("catalogue") else entry.get("models") or []:
        if isinstance(r, dict) and _is(r, model):
            for k in ("context", "max_output"):
                v = r.get("client_" + k)
                if k not in out and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                    out[k] = v
    sessions = entry.get("sessions") if isinstance(entry.get("sessions"), dict) else {}
    bare = providers.split(model)[1] or model
    got = sessions.get(model) or next((v for k, v in sessions.items()
                                       if (providers.split(k)[1] or k) == bare), None)
    for k in ("context", "max_output"):
        v = (got or {}).get(k) if isinstance(got, dict) else None
        if k not in out and isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out[k] = v
    if not out:
        return {}
    a = providers.adapter(route_id)
    return {**out, "by": REPORTER.get(route_id) or (a.name if a else route_id)}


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
        sessions = entry.setdefault("sessions", {})
        if not isinstance(sessions, dict):
            sessions = entry["sessions"] = {}
        before = sessions.get(model) if isinstance(sessions.get(model), dict) else {}
        if all(before.get(k) == v for k, v in got.items()):
            return
        sessions[model] = {**before, **got, "at": time.time()}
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
    path = _path()
    try:
        st = os.stat(path)
        return (str(path), st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return (str(path), None)    # missing: one state too, of this place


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
    from harness.providers import models_dev

    out: dict = {}
    yaml_models = _yaml_models()
    if tok[-1] is not None:
        for rid, entry in _read()["routes"].items():
            a = providers.adapter(rid)
            if not isinstance(entry, dict) or a is None:
                continue
            # Billed per token: a model is added only with a price (the snapshot's), which the
            # spending limit is enforced with; one without stays "no record" (never unpriced).
            paid = a.route != providers.SUBSCRIPTION
            for r in entry.get("models") or []:
                ref = str((r or {}).get("model") or "")
                if "/" not in ref:
                    continue
                known = yaml_models.get(ref)
                if isinstance(known, dict):
                    if rid not in (known.get("served_on") or {}):
                        out.setdefault(ref, {"served_on": {}})["served_on"][rid] = {}
                    continue
                f = models_dev.facts(ref)
                if paid and not f.get("price") and not _list_priced(rid, ref):
                    continue
                # What the client itself said of the model (the GitHub Copilot CLI's
                # capabilities) wins over the snapshot's.
                rec = out.setdefault(ref, {
                    "name": str(r.get("name") or ref),
                    "caps": list(r.get("client_caps") or f.get("caps") or []),
                    "source": "client-list", "listed": True, "served_on": {}})
                for k in ("context", "max_output"):
                    if r.get("client_" + k):
                        rec[k] = int(r["client_" + k])
                    elif f.get(k):
                        rec[k] = f[k]
                rec["served_on"][rid] = {}
    _ADDED.update(token=tok, models=out)
    return out
