# harness/providers/accounts.py
# Purpose: Each provider route's state from local records: switch, disconnection markers and generations, limits, refusals.
# Used by: harness.catalog.capabilities, harness.entries.search_service,
#   harness.haskap_agents.hosting, harness.haskap_agents.researcher, harness.haskap_agents.spread,
#   harness.providers.availability and 34 other modules.
# What each provider route can do for this user now, read from local records only (a
# key's last list read, a subscription sign-in, the person's switches and markers, the
# last usage limit a provider reported); nothing here sends an inference request. A
# route is usable for new work only when it is connected and its Use this connection
# switch is on (one switch per route, on by default). Turning a switch off keeps the
# credential, sign-in, profiles and records; ``set_permitted`` returns only once every
# process of this installation admits no new request on it
# (``harness.runtime.switchgate``). Saving a key or signing in again never changes the
# switch. Disconnecting (``disconnect``) removes what Haskap holds for the route (the
# saved key, or the sign-in through the runtime's own sign-out) and writes a marker
# with no secret: while it stands the route is not connected, even with a key exported
# in a shell. Like the switch, the marker is enforced where requests leave
# (``mark_disconnected`` returns once every process refused new requests, ended its
# runtimes and dropped the keys and grants it held). It also starts the route's next
# connection generation and revokes the removed credentials' fingerprints, so nothing
# read before the Disconnect is admitted again; saving a key or signing in clears the
# marker. Whether a model on a route is Available is ``availability``'s answer, read
# from ``routes``.

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from harness import desktop_host, providers
from harness.catalog import capabilities
from harness.providers import Adapter, api_limits, route_policy
from harness.runtime import file_lock
from harness.runtime.language import kept as _kept
from harness.runtime.language import shown
from harness.ui.words import saying, tr


# One route as it stands now (``routes``): connected, permitted, its state and reason,
# the models the account lists, and what limits, model refusals and refused run modes
# stand for it. Frozen; ``dataclasses.replace`` derives changed copies.
@dataclass(frozen=True)
class Route:
    adapter: Adapter
    connected: bool
    permitted: bool
    # ready, not_connected, not_permitted, rejected, expired, limited,
    # not_installed (a runtime missing), other_method (signed in another way)
    state: str
    reason: str = ""
    # The model ids the provider's own list names for this account; None when
    # no list was read (Claude Code, Kimi Code and Z.ai document none).
    offered: frozenset[str] | None = None
    # The person disconnected this route (``disconnect``) and has not
    # connected it again: nothing left over makes it usable.
    disconnected: bool = False
    # What the recorded usage limit says (``limit_state``) for a route that has
    # one still standing: at a limit (state ``limited``), or open for the one
    # attempt a person allowed (state ``ready``). None when no limit stands.
    limit: dict | None = None
    # An API key's refusals that concern one model only (``api_limits``), and a
    # subscription's models its account's plan does not include
    # (``plan_limits``): by model id, each ``limit_state`` with its ``reason``,
    # while it stands.
    model_limits: dict | None = None
    # The person's Use this connection switch, whatever the connection's state
    # (a route that is not connected can be switched off too).
    switch: bool = True
    # The run modes the provider's rules do not allow for this connection (an
    # execution mode of ``route_policy``, from the capability registry's ``modes``),
    # each with the sentence why; the connection stays usable for the other mode.
    refused_modes: dict | None = None

    # Whether new work may use the route (state ``ready``).
    @property
    def usable(self) -> bool:
        return self.state == "ready"

    # The Use this connection switch as it stands for this route.
    @property
    def on(self) -> bool:
        return self.switch and self.state != "not_permitted"

    # The route as records and pages show it (no secret).
    def view(self) -> dict:
        return {"id": self.adapter.id, "name": self.adapter.name, "card": self.adapter.card,
                "route": self.adapter.route, "connected": self.connected,
                "permitted": self.permitted, "state": self.state, "reason": self.reason,
                "usable": self.usable, "disconnected": self.disconnected, "switch": self.on,
                **({"limit": self.limit} if self.limit else {}),
                **({"model_limits": self.model_limits} if self.model_limits else {})}


# ------------------------------------------------------------------ permissions

# ``<config>/providers.json``: switches, disconnection markers, generations and revoked
# fingerprints.
def _permissions_path() -> Path:
    from harness.paths import config_dir

    return config_dir() / "providers.json"


# Context manager holding the permissions file's exclusive ``flock`` (on a 0600 lock
# file).
@contextlib.contextmanager
def _locked():
    p = _permissions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "a", encoding="utf-8") as fh:
        os.chmod(p.with_suffix(".lock"), 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# The permissions file, or {} when missing, unreadable or not an object.
def _read() -> dict:
    try:
        data = json.loads(_permissions_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Writes the permissions file atomically (a 0600 temporary file from mkstemp, then
# ``os.replace``; not fsynced). It holds no secret: switches, markers, generations and
# revoked fingerprints.
# Errors: Re-raises a write error after removing the temporary file.
def _write(data: dict) -> None:
    p = _permissions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, **data}, fh, indent=1, sort_keys=True)
        file_lock.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Each route's saved switch (a route not listed is on). A switch saved as anything but true or
# false reads as off, and a "permitted" value that is not an object as every route off: a
# damaged switch never turns a connection on.
def permissions() -> dict[str, bool]:
    return _permitted_of(_read())


# The switches in the permissions file data, as permissions() reads them.
def _permitted_of(data: dict) -> dict[str, bool]:
    if "permitted" not in data:
        return {}
    raw = data["permitted"]
    if not isinstance(raw, dict):
        return {rid: False for rid in providers.registry()}
    return {str(k): v is True for k, v in raw.items()}


# What every page says of a route whose switch is off.
OFF_REASON = "Turned off in Model providers."


# What a request on the route meets where it is dispatched (``switchgate``), from one
# read of the file: ``disconnected`` while the marker stands (``_marks_of``) or the route's
# generation is damaged, or when the request's credential is from before a Disconnect (an
# older ``generation``, or a revoked ``fingerprint``); else ``off`` when the switch is off or
# unreadable (``_permitted_of``); else ``on``.
def gate_state(adapter_id: str, generation: int | None = None,
               fingerprint: str | None = None) -> str:
    data = _read()
    if adapter_id in _marks_of(data) or _generation_raw(data, adapter_id) is None:
        return "disconnected"
    if _stale(data, adapter_id, generation, fingerprint):
        return "disconnected"
    return "off" if _permitted_of(data).get(adapter_id, True) is False else "on"


# ------------------------------------------------------------------ connection generations
#
# Each route's connection has a generation: 0 until it is first disconnected,
# one more at every Disconnect (``_write_mark``). What holds a credential for a
# route (a run's egress proxy, a sandboxed run, a subscription session, a plan
# thread) notes the generation it was read under, before it read the credential,
# and every request it sends carries it: one carrying an older generation is
# refused where it is dispatched, as for a disconnected connection, whatever has
# happened since. So nothing from before a Disconnect (a process that missed
# being told, a copy of the keys made earlier, a queued retry, a runtime session)
# is used again once the person connects again; work picks the new connection up
# in a new process, from the next run or an explicit Resume.
#
# A Disconnect also revokes the fingerprints of the credentials it removed (a key
# saved or exported; the ChatGPT plan's tokens): a revoked key is
# not loaded into any process again and no request carrying it is admitted. A
# person who saves the same key again connects it again on purpose: it is used
# under the generation the Disconnect started, and the key is taken off the
# revoked list (``readmit``);
# whatever held it under the old generation stays refused. Fingerprints only:
# the file holds no secret.

REVOKED_KEEP = 50


# The route's generation in ``data``: 0 when absent, None when it is there but not a whole
# number of 0 or more (a damaged file). A route with a damaged generation reads as
# disconnected (``disconnected``, ``gate_state``) until it is connected again
# (``clear_disconnected`` writes a new one) or disconnected (``_write_mark``).
def _generation_raw(data: dict, adapter_id: str) -> int | None:
    raw = data.get("generation")
    if "generation" in data and not isinstance(raw, dict):
        return None
    if not isinstance(raw, dict) or adapter_id not in raw:
        return 0
    v = raw[adapter_id]
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


# The route's generation in ``data`` (0 when absent). A damaged one reads as the current time
# in whole seconds, above any count a Disconnect wrote, so the generation written next moves
# past every generation a credential could have been read under.
def _generation_of(data: dict, adapter_id: str) -> int:
    v = _generation_raw(data, adapter_id)
    return int(time.time()) if v is None else v


# The route's revoked fingerprints in ``data``, each with the generation it ended. A
# fingerprint whose generation is not a whole number stays revoked (with -1); a list of
# fingerprints is read as revoked too.
def _revoked_of(data: dict, adapter_id: str) -> dict[str, int]:
    raw = data.get("revoked")
    mine = raw.get(adapter_id) if isinstance(raw, dict) else None
    if isinstance(mine, list):
        return {x: -1 for x in mine if isinstance(x, str)}
    return {str(k): (int(v) if isinstance(v, int) and not isinstance(v, bool) else -1)
            for k, v in (mine if isinstance(mine, dict) else {}).items()}


# Whether a credential read under ``generation``, or with ``fingerprint``, is from
# before a Disconnect of the route. With the route's generation damaged, every credential
# read under a generation is.
def _stale(data: dict, adapter_id: str, generation: int | None, fingerprint: str | None) -> bool:
    if generation is not None and (_generation_raw(data, adapter_id) is None
                                   or int(generation) != _generation_of(data, adapter_id)):
        return True
    return bool(fingerprint) and fingerprint in _revoked_of(data, adapter_id)


# The route's connection generation now (0 before any Disconnect).
def generation(adapter_id: str) -> int:
    return _generation_of(_read(), adapter_id)


# Every route's connection generation now. Read it before reading the credentials it
# describes: a Disconnect between the two then makes what was read stale, never the
# other way round.
def generations() -> dict[str, int]:
    data = _read()
    return {rid: _generation_of(data, rid) for rid in providers.registry()}


# Fingerprints of the route's credentials a Disconnect revoked and nobody connected
# again.
def revoked(adapter_id: str) -> frozenset[str]:
    return frozenset(_revoked_of(_read(), adapter_id))


# Whether a credential read under ``generation``, or with ``fingerprint``, is from
# before a Disconnect of the route (and so is never used again).
def credential_stale(adapter_id: str, generation: int | None = None,
                     fingerprint: str | None = None) -> bool:
    return _stale(_read(), adapter_id, generation, fingerprint)


# Takes ``fingerprint`` off the route's revoked list because the person saved that
# credential again (connected on purpose, under the current generation). Nothing held
# under an earlier generation becomes valid.
# Returns: True when it was on the list.
def readmit(adapter_id: str, fingerprint: str) -> bool:
    if not fingerprint or fingerprint not in revoked(adapter_id):
        return False
    with _locked():
        data = _read()
        allr = data.get("revoked") if isinstance(data.get("revoked"), dict) else {}
        mine = _revoked_of(data, adapter_id)
        if mine.pop(fingerprint, None) is None:
            return False
        _write({**{k: v for k, v in data.items() if k != "version"},
                "revoked": {**allr, adapter_id: mine}})
    return True


# Turns a route's Use this connection switch on or off; nothing else is touched and
# nothing is sent to any provider.
# Returns: Every route's switch.
# Errors: ValueError for an unknown route or a non-boolean value.
# Side effects: Writes the permissions file with every other route's switch as it was saved
#   (a damaged one stays damaged and reads as off; a "permitted" value that is not an object
#   is written as every other route off); turning off waits until every process applied it
#   (``switchgate.turned_off``).
def set_permitted(adapter_id: str, permitted: bool) -> dict[str, bool]:
    if providers.adapter(adapter_id) is None:
        raise ValueError(f"no provider route {adapter_id!r}")
    if not isinstance(permitted, bool):
        raise ValueError("the switch is on or off (true or false)")  # noqa: TRY004 - a request's value
    with _locked():
        data = _read()
        raw = data.get("permitted")
        kept = dict(raw) if isinstance(raw, dict) else _permitted_of(data)
        _write({**{k: v for k, v in data.items() if k != "version"},
                "permitted": {**kept, adapter_id: permitted}})
        current = _permitted_of({"permitted": {**kept, adapter_id: permitted}})
    if not permitted:
        # Returns once every process of this installation has applied it: no
        # request is admitted through the connection after this returns
        # (harness.runtime.switchgate).
        from harness.runtime import switchgate

        switchgate.turned_off(adapter_id)
    return current


# ------------------------------------------------------------------ disconnection

# The routes the person disconnected and has not connected again, each with when, and the
# routes whose generation is damaged (with 0.0); read fresh, so a sign-out is seen by every
# process at once.
def disconnected() -> dict[str, float]:
    data = _read()
    out = _file_marks(data)
    for rid in providers.registry():
        if _generation_raw(data, rid) is None:
            out.setdefault(rid, 0.0)
    return out


# The disconnection markers of known routes as the file holds them (``_marks_of``), the
# base a write of the markers starts from.
def _file_marks(data: dict) -> dict[str, float]:
    return {k: v for k, v in _marks_of(data).items() if providers.adapter(k) is not None}


# The generations as the file holds them, the base a write of a generation starts from: a
# "generation" value that is not an object is written as every route damaged (null), so
# writing one route's generation never makes another read as 0 again.
def _gens_base(data: dict) -> dict:
    raw = data.get("generation")
    if "generation" in data and not isinstance(raw, dict):
        return {rid: None for rid in providers.registry()}
    return dict(raw) if isinstance(raw, dict) else {}


# The disconnection markers in the permissions file data, by route id, each with when (0.0 when
# that is not a number). A "disconnected" value that is not an object reads as every route
# disconnected: a damaged marker never connects a route.
def _marks_of(data: dict) -> dict[str, float]:
    if "disconnected" not in data:
        return {}
    raw = data["disconnected"]
    if not isinstance(raw, dict):
        return {rid: 0.0 for rid in providers.registry()}
    return {str(k): (float(v) if isinstance(v, int | float) and not isinstance(v, bool)
                     and math.isfinite(v) else 0.0) for k, v in raw.items()}


# Writes the disconnection marker with the route's next connection generation and
# revokes ``fingerprints``, then applies it in every process (``switchgate.disconnected``):
# no new request is admitted once this returns, its runtimes have ended and the keys
# and grants held for it are dropped.
# Returns: What each process did, with ``generation`` (the one that ended) and
#   ``revoked`` (how many fingerprints).
# Errors: ValueError for an unknown route.
def _write_mark(adapter_id: str, fingerprints=()) -> dict:
    if providers.adapter(adapter_id) is None:
        raise ValueError(f"no provider route {adapter_id!r}")
    fps = sorted({str(f) for f in fingerprints if f})
    with _locked():
        data = _read()
        marks = _file_marks(data)
        marks[adapter_id] = time.time()
        ended = _generation_of(data, adapter_id)
        gens = _gens_base(data)
        allr = data.get("revoked") if isinstance(data.get("revoked"), dict) else {}
        mine = {**_revoked_of(data, adapter_id), **{f: ended for f in fps}}
        if len(mine) > REVOKED_KEEP:
            mine = dict(sorted(mine.items(), key=lambda kv: kv[1])[-REVOKED_KEEP:])
        _write({**{k: v for k, v in data.items() if k != "version"}, "disconnected": marks,
                "generation": {**gens, adapter_id: ended + 1},
                "revoked": {**allr, adapter_id: mine}})
    from harness.runtime import switchgate

    out = {**switchgate.disconnected(adapter_id), "generation": ended, "revoked": len(fps)}
    _LAST_MARK[adapter_id] = out
    return out


# What the last ``_write_mark`` of each route in this process did (a key route's
# Disconnect goes through ``provider_keys.delete``, which answers with the key's
# status).
_LAST_MARK: dict[str, dict] = {}


# Withdraws a marker after a sign-out that did not complete: the marker, and the
# generation and revoked fingerprints it added, are put back as they were. The
# runtimes it ended stay ended.
def _undo_mark(adapter_id: str, applied: dict) -> None:
    ended = applied.get("generation") if isinstance(applied, dict) else None
    with _locked():
        data = _read()
        marks = _file_marks(data)
        marks.pop(adapter_id, None)
        new = {**{k: v for k, v in data.items() if k != "version"}, "disconnected": marks}
        if isinstance(ended, int) and _generation_of(data, adapter_id) == ended + 1:
            gens = _gens_base(data)
            allr = data.get("revoked") if isinstance(data.get("revoked"), dict) else {}
            new["generation"] = {**gens, adapter_id: ended}
            new["revoked"] = {**allr, adapter_id: {
                f: g for f, g in _revoked_of(data, adapter_id).items() if g != ended}}
        _write(new)


# Drops what was kept about the route's credential: Kimi Code's membership-key record,
# API refusals and the quota reading.
def _forget_records(adapter_id: str) -> None:
    if adapter_id == "kimi-code":
        from harness.subscription import kimi_key

        kimi_key.forget()            # what was kept for the membership key goes with it
    api_limits.forget(adapter_id)    # and what an API key's provider refused
    from harness.providers import quota

    quota.forget(adapter_id)         # and its quota reading (harness.providers.quota)


# Marks the route disconnected (``_write_mark``, which revokes ``fingerprints``) and
# forgets its kept records.
# Returns: What each process did.
def mark_disconnected(adapter_id: str, fingerprints=()) -> dict:
    applied = _write_mark(adapter_id, fingerprints)
    _forget_records(adapter_id)
    return applied


# A key was saved for the route: records kept for another key of it are dropped
# (Kimi Code's membership key record and API refusals), and so is the route's last model-list
# refresh (catalog_refresh.forget), so the next refresh reads the new key's list. Sends nothing.
def key_saved(adapter_id: str) -> None:
    if adapter_id == "kimi-code":
        from harness.subscription import kimi_key

        kimi_key.key_saved()
    api_limits.key_saved(adapter_id)
    from harness.providers import catalog_refresh

    catalog_refresh.forget(adapter_id)


# Removes the route's disconnection marker (a key saved, a sign-in completed); a damaged
# generation of the route is replaced by a new one (the current time in whole seconds, above
# every count written before), so nothing read under an earlier generation is admitted.
# Returns: True when there was a marker or a damaged generation; no write otherwise.
def clear_disconnected(adapter_id: str) -> bool:
    if adapter_id not in disconnected():
        return False
    with _locked():
        data = _read()
        marks = _file_marks(data)
        had = marks.pop(adapter_id, None) is not None
        damaged = _generation_raw(data, adapter_id) is None
        if not had and not damaged:
            return False
        new = {**{k: v for k, v in data.items() if k != "version"}, "disconnected": marks}
        if damaged:
            new["generation"] = {**_gens_base(data), adapter_id: int(time.time())}
        _write(new)
    return True


# Fingerprints of the credentials a subscription's Disconnect removes that Haskap
# itself holds, read before they are removed: the ChatGPT plan's tokens, or a key
# route's held keys (Kimi Code's membership key). Claude Code and the Kimi Code CLI keep
# their own sign-ins, ended with their runtimes.
def signin_fingerprints(route_id: str) -> list[str]:
    from harness.runtime import provider_keys

    out: list[str] = []
    with contextlib.suppress(Exception):
        if route_id == "chatgpt":
            from harness.subscription import store

            rec = store.load("openai") or {}
            out += [provider_keys.fingerprint(str(rec[k])) for k in ("access_token", "refresh_token")
                    if rec.get(k)]
        elif route_id in provider_keys.PROVIDERS:
            out += provider_keys.held_fingerprints(route_id)
    return out


# Disconnects one route, never touching another's credential or marker. A key route
# (the APIs, the GLM Coding Plan): its saved key is removed and the route marked
# (``provider_keys.delete``). The Claude subscription: Claude Code's ``auth logout``.
# The ChatGPT plan: the refresh token revoked with OpenAI, then the tokens cleared. Kimi
# Code: the Kimi Code CLI's logout when signed in, then its usage reading and saved
# membership key. For a subscription the marker is written first, so no live runtime
# can renew and write back a sign-in being removed; requests already sent finish.
# Returns: {"route", "removed", "error", "detail", "applied", ...}; ``removed`` False
#   with an ``error`` when the runtime's sign-out did not complete (the marker is then
#   withdrawn unless it stood before).
# Errors: ValueError for an unknown route.
def disconnect(route_id: str, *, cwd: Path | None = None) -> dict:
    a = providers.adapter(route_id)
    if a is None:
        raise ValueError(f"no provider route {route_id!r}")
    out: dict = {"route": a.id, "removed": True, "error": "", "detail": ""}
    from harness.runtime import provider_keys

    if a.id == "local":
        # The local model server's address and models too (its key, if any, below).
        from harness.providers import local_models

        local_models.clear()
    if a.id not in ("claude-code", "chatgpt", "kimi-code", "copilot"):
        # A key route: the key is removed, the route marked and the marker
        # applied everywhere (``provider_keys.delete``, ``mark_disconnected``).
        _LAST_MARK.pop(a.id, None)
        provider_keys.delete(a.id)
        from harness.runtime import switchgate

        out["applied"] = _LAST_MARK.get(a.id) or switchgate.last(a.id)
        return out
    was = a.id in disconnected()
    out["applied"] = _write_mark(a.id, signin_fingerprints(a.id))

    # Withdraws the marker (unless the route was already disconnected) and reports the
    # failed sign-out.
    def undo(error: str) -> dict:
        if not was:
            _undo_mark(a.id, out["applied"])
        return {**out, "removed": False, "error": error}

    if a.id == "claude-code":
        from harness.subscription import claude_signin

        r = claude_signin.disconnect()
        if not r.get("removed"):
            return undo(str(r.get("error") or "Claude Code did not sign out."))
    elif a.id == "chatgpt":
        from harness.subscription import openai_signin

        r = openai_signin.disconnect()
        # "no account was signed in" is a route that is already disconnected.
        out.update(detail=str(r.get("detail") or ""), revoked=bool(r.get("revoked")))
    elif a.id == "copilot":
        # The GitHub Copilot CLI's own sign-out (it discards the credential it keeps).
        from harness.subscription import copilot_signin

        if copilot_signin.account() is not None:
            r = copilot_signin.disconnect()
            if not r.get("removed"):
                return undo(str(r.get("error") or "The GitHub Copilot CLI did not sign out."))
    else:
        from harness.providers import kimi_usage
        from harness.subscription import kimi_signin

        if kimi_signin.account() is not None:
            r = kimi_signin.disconnect()
            if not r.get("removed"):
                return undo(str(r.get("error") or "Kimi Code did not sign out."))
        kimi_usage.disconnect()
        # Its membership key too (marked already: nothing more to apply).
        provider_keys.delete(a.id, applied=True)
    _forget_records(a.id)
    return out


# Reads the provider's own model list for this account where one is documented: a
# free request that sends no inference (for Kimi Code also the membership tier).
# Returns: {"supported": False} where there is none (nothing sent); else
#   {"supported": True, "models" or "state"}.
# Errors: ValueError for an unknown route; through the sign-in modules.
def refresh_models(route_id: str, *, cwd: Path | None = None) -> dict:
    a = providers.adapter(route_id)
    if a is None:
        raise ValueError(f"no provider route {route_id!r}")
    if a.id == "chatgpt":
        from harness.subscription import openai_signin

        return {"supported": True, "models": openai_signin.refresh_models()}
    if a.id == "kimi-code":
        from harness.subscription import kimi_signin

        if kimi_signin.account() is None:
            return {"supported": False}
        models = kimi_signin.refresh_models()
        # And the membership tier, which a plan change since the sign-in moves
        # (``plan_limits``); the model list stands without it.
        with contextlib.suppress(Exception):
            kimi_signin.refresh_level()
        return {"supported": True, "models": models}
    if a.id == "copilot":
        # The model list, the plan and the usage, as the GitHub Copilot CLI reports them.
        from harness.subscription import copilot_signin

        if copilot_signin.account() is None:
            return {"supported": False}
        return {"supported": True, "models": copilot_signin.refresh().get("models") or []}
    if not a.check_url:
        return {"supported": False}
    from harness.runtime import provider_keys

    st = provider_keys.refresh_models(a.id)
    return {"supported": True, "state": st["state"]}


# ------------------------------------------------------------------ the one usage-limit rule
#
# A subscription connection that its provider refused at a usage limit keeps
# what it was told in a ``limit`` record beside its sign-in or key (the
# broker writes it: ``record_limit``; a completed call ends it). Everything
# that asks whether such a connection can be used reads that record through
# ``limit_state`` and nothing else: ``routes`` (and so every card, picker, the
# Haskap, run setup and execution, which all read ``availability.of``
# over it), ``availability.limit_reset``, the paused-run panel and the broker.
# No consumer derives it again.
#
# * A limit WITH a reset time stands until that time passes. After it, the
#   route is available again and the next real use is what shows whether the
#   provider agrees: no request is sent to find out, and nothing polls.
# * A limit WITHOUT one is ``unknown_reset``. No time is invented for it. The
#   route stays unavailable until a person says "Try again" (``grant_retry``),
#   which sends nothing: it lets the route take exactly one real attempt, the
#   next call that is made on it. That call either completes (the record is
#   ended, so every consumer reads the route as available) or is refused again
#   (``next_limit``: the tries are counted and the route is unavailable again).
#   After ``MAX_REFUSALS`` consecutive refused tries Try again is not offered
#   for ``COOLDOWN_SECONDS`` since the last refusal; the end of that pause is
#   Haskap's own pacing, shown as such, never as the provider's reset.
# * A rejected key, a sign-in that ended, an expired plan, a missing runtime or
#   a connection that is not made are never a limit: each has its own route
#   state, which is judged before any limit is, and none is retried here.
# * An API key's refusals (``api_limits``: a balance used up, a rate limit or an
#   outage, a model the account is not given) are kept by the same rule, for the
#   key (or for one model of it) by the key's fingerprint. A balance used up and
#   a model not given are ``persistent``: no reset time is ever invented for
#   them and Try again is not paused after repeated refusals (the person tops
#   up, or enables the model, and says so). Haskap's own allowance for a run is
#   never one of these.

MAX_REFUSALS = 3
COOLDOWN_SECONDS = 15 * 60
# A refusal at a usage limit re-reads the plan's usage for its reset time even
# right after another read (``quota.refresh``'s own bound is for people and
# pages): the refusal is newer than any reading, and one refusal is one read,
# since a connection at its limit is given no more work.
REREAD_AFTER_S = 0.0
# The connections whose recorded limit is kept beside their sign-in or key.
SUBSCRIPTION_LIMIT_ROUTES = capabilities.subscription_routes()
LIMIT_ROUTES = (*SUBSCRIPTION_LIMIT_ROUTES, *api_limits.ROUTES)
# Who refused, as the reason of an API key's kept refusal says it.
API_COMPANY = {"anthropic": "Anthropic", "openai": "OpenAI", "kimi": "Kimi", "glm": "Z.ai"}
# A subscription's provider refusing one model that the account's plan does
# not include (classified ``model_unsupported``), by the codes that say so:
# Kimi Code's documented 401 "Your current subscription does not have access
# to <model>", Z.ai's 1311 "the current plan does not include this model", and
# Claude Code's model_not_found. Kept for that model and the account
# (``record_plan_refusal``), by the one rule, as an API key's model refusal is
# (``problem`` ``plan``, ``persistent``): until the account's plan as recorded
# changes, it signs in again (or another key is saved), or a person's Try
# again lets one real call find out. Codex documents no such code for a
# ChatGPT plan; its account's own model list says what it offers.
PLAN = "plan"
# A model the provider documents for some tiers only, on an account whose tier
# is not known (``plan_limits``): Unavailable until it is.
TIER = "tier"
PLAN_REFUSALS = {"kimi-code": frozenset({"kimi_plan_access"}),
                 "glm-coding": frozenset({"zai_plan_model"}),
                 "claude-code": frozenset({"claude_model_not_found"}),
                 "copilot": frozenset({"copilot_model_policy"})}
PLAN_COMPANY = {"kimi-code": "Kimi", "glm-coding": "Z.ai", "claude-code": "Anthropic",
                "chatgpt": "OpenAI", "copilot": "GitHub"}


# A positive number as a float time, else None.
def _epoch(value) -> float | None:
    return (float(value) if isinstance(value, int | float) and not isinstance(value, bool)
            and value > 0 else None)


# What a recorded usage limit means now, the one answer every consumer uses.
# Inputs: ``record`` is the ``limit`` dict kept beside the connection (None: none).
# Returns: {limited, reset_at (the provider's time while ahead), unknown_reset, since,
#   attempts, last_refused_at, retry_granted, cooldown_until (while Try again is paused
#   after ``MAX_REFUSALS``, not for persistent refusals), can_retry}, plus for a kept
#   refusal ``problem``, ``scope``, ``persistent``, ``kind``, ``code``, ``model`` and
#   ``reset_source`` when the reset came from a usage reading.
def limit_state(record: dict | None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    out = {"limited": False, "reset_at": None, "unknown_reset": False, "since": None,
           "attempts": 0, "last_refused_at": None, "retry_granted": False,
           "cooldown_until": None, "can_retry": False}
    if not isinstance(record, dict) or not record:
        return out
    persistent = bool(record.get("persistent"))
    if record.get("problem"):
        out.update(problem=str(record["problem"]), scope=str(record.get("scope") or "key"),
                   persistent=persistent, kind=str(record.get("kind") or ""),
                   code=str(record.get("code") or ""), model=str(record.get("model") or ""))
        # A plan's refusal of one model: the provider's own words, and the
        # plan the account had when it was refused (``record_plan_refusal``).
        out.update({k: str(record[k]) for k in ("detail", "level") if record.get(k)})
    out["since"] = _epoch(record.get("at"))
    reset = _epoch(record.get("reset_at"))
    if reset is not None:
        # The provider's own time: unavailable until it passes, available after.
        if reset > now:
            out.update(limited=True, reset_at=reset)
            if isinstance(record.get("reset_source"), dict):
                # Not said with the refusal: read from the provider's usage reading.
                out["reset_source"] = dict(record["reset_source"])
        return out
    raw = record.get("attempts")
    attempts = max(int(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else 0, 1)
    last = _epoch(record.get("last_refused_at")) or out["since"] or 0.0
    allowed_at = _epoch(record.get("retry_granted_at"))
    granted = allowed_at is not None and allowed_at >= last
    until = last + COOLDOWN_SECONDS if attempts >= MAX_REFUSALS and not persistent else None
    cooling = until is not None and until > now
    out.update(unknown_reset=True, attempts=attempts, last_refused_at=last or None,
               retry_granted=granted, cooldown_until=until if cooling else None,
               limited=not granted, can_retry=not granted and not cooling)
    return out


# A time as a person reads it: the clock today, with the date otherwise, where the person
# viewing the page is (harness.ui.clock), else in the computer's own zone.
def clock_text(epoch: float) -> str:
    from harness.ui import clock

    return clock.text(epoch)


# The one sentence an API key's kept refusal says: who refused and what to do, never
# a balance or quota of Haskap's reckoning. Kept as its English with its saying
# (language.kept): what a model or a log reads is the English; the page shows it in the
# person's language (language.shown).
def _api_reason(adapter: Adapter, state: dict) -> str:
    who = API_COMPANY.get(adapter.id, adapter.name)
    problem, model = state.get("problem"), state.get("scope") == "model"
    if problem == "balance":
        return _kept(saying("{who} says the account's balance is used up; add credit, then "
                           "choose Try again.", who=who))
    if problem == "model":
        return _kept(saying("{who} says this model is not available to the account; choose Try "
                           "again once it is.", who=who))
    if state.get("reset_at"):
        when = clock_text(state["reset_at"])
        return _kept(saying("{who} is rate-limiting this model; it resets at {when}.", who=who,
                           when=when) if model else
                    saying("{who} is rate-limiting this key; it resets at {when}.", who=who,
                           when=when))
    rate = problem == "rate"
    if state.get("cooldown_until"):
        v = {"who": who, "n": state["attempts"], "when": clock_text(state["cooldown_until"])}
        if rate:
            return _kept(saying("{who} is rate-limiting this model with no reset time and {n} "
                               "tries were refused; Try again returns at {when}.", **v) if model
                        else saying("{who} is rate-limiting this key with no reset time and {n} "
                                    "tries were refused; Try again returns at {when}.", **v))
        return _kept(saying("{who}'s service kept failing for this model with no reset time and "
                           "{n} tries were refused; Try again returns at {when}.", **v) if model
                    else saying("{who}'s service kept failing for this key with no reset time "
                                "and {n} tries were refused; Try again returns at {when}.", **v))
    if rate:
        return _kept(saying("{who} is rate-limiting this model and gave no reset time; choose Try "
                           "again when you are ready.", who=who) if model else
                    saying("{who} is rate-limiting this key and gave no reset time; choose Try "
                           "again when you are ready.", who=who))
    return _kept(saying("{who}'s service kept failing for this model and gave no reset time; "
                       "choose Try again when you are ready.", who=who) if model else
                saying("{who}'s service kept failing for this key and gave no reset time; choose "
                       "Try again when you are ready.", who=who))


# The first sentence of a provider's answer, without its full stop.
def _first_sentence(text: str) -> str:
    t = " ".join((text or "").split())
    return t.split(". ")[0].rstrip(".").strip()


# What a plan's kept refusal of one model says: who refused, the plan then, the
# provider's own first sentence (quoted as it is, in its own words), and what to do.
def _plan_reason(adapter: Adapter, state: dict) -> str:
    who = PLAN_COMPANY.get(adapter.id, adapter.name)
    plan = str(state.get("level") or "")
    said = _first_sentence(state.get("detail") or "")
    if plan and said:
        return _kept(saying("{who} refused this model for your plan ({plan}): “{said}”. Choose "
                           "Try again once your plan includes it.", who=who, plan=plan,
                           said=said))
    if plan:
        return _kept(saying("{who} refused this model for your plan ({plan}). Choose Try again "
                           "once your plan includes it.", who=who, plan=plan))
    if said:
        return _kept(saying("{who} refused this model for your plan: “{said}”. Choose Try again "
                           "once your plan includes it.", who=who, said=said))
    return _kept(saying("{who} refused this model for your plan. Choose Try again once your "
                       "plan includes it.", who=who))


# The one sentence a limited route says wherever it is shown: its English, keeping its
# saying (language.kept) for the page.
def limit_reason(adapter: Adapter, state: dict) -> str:
    if state.get("problem") == PLAN:
        return _plan_reason(adapter, state)
    if state.get("problem"):
        return _api_reason(adapter, state)
    who = adapter.name if adapter.id == "kimi-code" else \
        saying("The {name}{#a connection's name, as a sentence's subject}", name=adapter.name)
    if state.get("reset_at"):
        when = clock_text(state["reset_at"])
        src = state.get("reset_source") or {}
        if src.get("kind") == "usage_reading" and src.get("read_at"):
            return _kept(saying("{who} is at its usage limit; resets at {when} (reset time from "
                               "{reader}'s usage reading at {read}).", who=who, when=when,
                               reader=src.get("reader") or adapter.name,
                               read=clock_text(float(src["read_at"]))))
        return _kept(saying("{who} is at its usage limit; resets at {when}.", who=who, when=when))
    reading = _reading_words(adapter, state)
    if state.get("cooldown_until"):
        return _kept(saying("{who} is at its usage limit; no reset time was given and {n} tries "
                           "were refused, so Try again returns at {when}.{reading}", who=who,
                           n=state["attempts"], when=clock_text(state["cooldown_until"]),
                           reading=reading))
    return _kept(saying("{who} is at its usage limit; no reset time was given; retry when you "
                       "are ready.{reading}", who=who, reading=reading))


# Returns: What a limit with no reset time says of the usage reading the card shows beside it
#   (harness.providers.quota.reading, the local file only), as a saying (a part of
#   limit_reason's): that the reading is older than the refusal, or that a later reading shows
#   no window used up; "" without a reading or with one whose times are not numbers. The kept
#   reading never works out the routes, so the sentence of a route being worked out (routes)
#   does not work them out again.
def _reading_words(adapter: Adapter, state: dict) -> dict | str:
    from harness.providers import quota

    if adapter.id not in quota.RESET_ROUTES:
        return ""
    try:
        seen = quota.reading(adapter.id)
    except (TypeError, ValueError):  # a damaged reading: the sentence without it
        return ""
    read_at = seen.get("read_at")
    refused = _epoch(state.get("last_refused_at")) or state.get("since")
    if not read_at or not refused:
        return ""
    if float(read_at) < float(refused):
        return saying(" Its usage bars are from {read}, before this refusal at {refused}.",
                      read=clock_text(float(read_at)), refused=clock_text(float(refused)))
    full = [w for w in seen.get("windows") or () if isinstance(w, dict)
            and (w.get("over_limit") or float(w.get("used_percent") or 0) >= 100)]
    return ("" if full else
            saying(" Its usage reading at {read}, after the refusal, shows no window used up: "
                   "it may have been a short rate limit.", read=clock_text(float(read_at))))


# The record a provider's refusal at a usage limit leaves. With a reset time it is that
# and nothing counted. Without one it counts refused tries: a refusal after a person's
# Try again is one more, one that arrives with no try allowed only renews
# ``last_refused_at``; either way the allowed attempt is used up.
# Inputs: ``extra`` is what a kept refusal adds (``problem``, ``scope``, ``persistent``,
#   ``reset_source``, ``level``, ``detail``).
def next_limit(prev: dict | None, *, kind: str, label: str, reset_at: float | None, model: str,
               code: str = "", now: float | None = None, **extra) -> dict:
    now = time.time() if now is None else float(now)
    rec = {"kind": kind, "label": label, "at": now, "reset_at": reset_at, "model": model, **extra}
    if code:
        rec["code"] = code
    if _epoch(reset_at) is not None:
        return rec
    before = limit_state(prev, now)
    if before["unknown_reset"]:
        rec["at"] = before["since"] or now
        attempts = before["attempts"] + (1 if before["retry_granted"] else 0)
    else:
        attempts = 1
    rec.update(attempts=attempts, last_refused_at=now)
    return rec


# Whether Kimi Code's limit is the membership key's record rather than the sign-in's:
# the sign-in's whenever a Kimi account is signed in, unless ``key_mode`` says which.
def _kimi_keyed(key_mode: bool | None) -> bool:
    if key_mode is not None:
        return key_mode
    from harness.subscription import kimi_signin

    return kimi_signin.account() is None


# The raw ``limit`` kept for a connection, from its own record (local only): an API
# key's from ``api_limits`` (the key's, or with ``model`` that model's), a
# subscription's from its sign-in or Kimi Code's key record (with ``model``, the plan's
# refusal of that model).
# Returns: The record, or None when there is none or it cannot be read.
def limit_record(route_id: str, *, key_mode: bool | None = None, cwd: Path | None = None,
                 model: str = "") -> dict | None:
    try:
        if route_id in api_limits.ROUTES:
            rec = api_limits.record(route_id, cwd)
            if rec is None:
                return None
            return rec["models"].get(model) if model else rec["limit"]
        acc = _sub_account(route_id, key_mode, cwd)
        if acc is None:
            return None
        if model:
            kept = acc.get("model_limits")
            rec = kept.get(model) if isinstance(kept, dict) else None
            return rec if isinstance(rec, dict) else None
        return acc.get("limit")
    except Exception:  # noqa: BLE001 - a record that cannot be read says nothing
        return None


# A subscription connection's own record (its sign-in's, or Kimi Code's membership
# key's), or None. For the ChatGPT plan only the public limit and the model limits.
def _sub_account(route_id: str, key_mode: bool | None = None,
                 cwd: Path | None = None) -> dict | None:
    if route_id == "chatgpt":
        from harness.subscription import store

        pub = store.public("openai")
        rec = store.load("openai") if pub.get("connected") else None
        return {"limit": pub.get("limit"), "model_limits": (rec or {}).get("model_limits")}
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        return claude_signin.account()
    if route_id == "glm-coding":
        from harness.subscription import glm_coding

        return glm_coding.account()
    if route_id == "kimi-code":
        from harness.subscription import kimi_key, kimi_signin

        if _kimi_keyed(key_mode):
            return kimi_key.account(cwd)
        return kimi_signin.account()
    if route_id == "copilot":
        from harness.subscription import copilot_signin

        return copilot_signin.account()
    return None


# Keeps ``rec`` (None ends it) as the route's limit record, or one model's: in
# ``api_limits`` for an API route, else in the subscription's own record.
# Returns: False when there was nowhere to write it.
def _write_limit(route_id: str, rec: dict | None, *, key_mode: bool | None = None,
                 model: str = "", fp: str | None = None) -> bool:
    if route_id in api_limits.ROUTES:
        return api_limits.update(route_id, rec, model=model, fp=fp)
    if model and route_id in SUBSCRIPTION_LIMIT_ROUTES:
        # One model's record (a plan's refusal of it), beside the connection's.
        acc = _sub_account(route_id, key_mode)
        if acc is None:
            return False
        kept = dict(acc.get("model_limits") or {}) if isinstance(acc.get("model_limits"),
                                                                 dict) else {}
        if rec is None:
            kept.pop(model, None)
        else:
            kept[model] = rec
        return _update_sub(route_id, key_mode, model_limits=kept)
    return _update_sub(route_id, key_mode, limit=rec)


# Merges ``fields`` into a subscription connection's own record.
# Returns: False when there is no record.
def _update_sub(route_id: str, key_mode: bool | None, **fields) -> bool:
    if route_id == "chatgpt":
        from harness.subscription import store

        return store.update("openai", **fields) is not None
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        return claude_signin.update_account(**fields) is not None
    if route_id == "glm-coding":
        from harness.subscription import glm_coding

        return glm_coding.update_account(**fields) is not None
    if route_id == "kimi-code":
        from harness.subscription import kimi_key, kimi_signin

        if _kimi_keyed(key_mode):
            return kimi_key.update_account(**fields) is not None
        return kimi_signin.update_account(**fields) is not None
    if route_id == "copilot":
        from harness.subscription import copilot_signin

        return copilot_signin.update_account(**fields) is not None
    return False


# Keeps what a provider's refusal at a usage limit said (``next_limit``), in the
# connection's own record (``key_mode``: a Kimi Code call made with the membership
# key). A plan refusal at its usage limit with no reset time takes the reset the
# provider's usage reading shows for the used-up window (``quota.used_up_reset``),
# reading usage once more first when the kept reading does not show it (one metadata
# read, only where the connection may be read).
# Returns: The limit's state, or None when there is no record to keep it in.
def record_limit(route_id: str, *, kind: str, label: str, reset_at: float | None, model: str,
                 code: str = "", now: float | None = None,
                 key_mode: bool | None = None, read_usage: bool = True) -> dict | None:
    from harness.providers import quota
    from harness.subscription import classify

    usage = kind == classify.EXHAUSTED and reset_at is None and route_id in quota.RESET_ROUTES
    # A 429 the runtime did not say the kind of: the card's usage bars are read again too, so
    # they are not older than the refusal they stand beside (limit_reason says which is older).
    unknown = kind == classify.RATE_UNKNOWN and reset_at is None and route_id in quota.RESET_ROUTES
    at = time.time() if now is None else float(now)
    if (usage or unknown) and read_usage \
            and quota.used_up_reset(route_id, now=at, since=at - 60) is None:
        # The kept reading does not show the window used up (made before the
        # refusal, or none): read once more. A refresh applies what it reads
        # to a kept record itself; this one is written below in any case.
        with contextlib.suppress(Exception):
            quota.refresh(route_id, now=at, min_interval=REREAD_AFTER_S)
    with _locked():
        prev = limit_record(route_id, key_mode=key_mode)
        found = quota.used_up_reset(route_id, now=at, since=at - 60) if usage else None
        extra = {}
        if found is not None:
            reset_at = found["reset_at"]
            extra["reset_source"] = {"kind": "usage_reading", "read_at": found["read_at"],
                                     "windows": found["windows"],
                                     "reader": quota.READER_NAME.get(route_id, "")}
        # The refusal's time is when it came (``at``), before the usage read for it.
        rec = next_limit(prev, kind=kind, label=label, reset_at=reset_at, model=model,
                         code=code, now=at, **extra)
        return limit_state(rec, now) if _write_limit(route_id, rec, key_mode=key_mode) else None


# After a usage reading was kept (``quota.refresh``): a usage limit with no reset time
# takes the reset the reading shows for its used-up window, with its source; nothing
# changes otherwise.
# Returns: The new state, or None.
def apply_usage_reading(route_id: str, *, cwd: Path | None = None,
                        now: float | None = None) -> dict | None:
    from harness.providers import quota
    from harness.subscription import classify

    if route_id not in quota.RESET_ROUTES:
        return None
    with _locked():
        rec = limit_record(route_id)
        st = limit_state(rec, now)
        if not rec or not st["unknown_reset"] or rec.get("problem") \
                or rec.get("kind") != classify.EXHAUSTED:
            return None
        found = quota.used_up_reset(route_id, cwd=cwd, now=now,
                                    since=_epoch(rec.get("last_refused_at")) or st["since"])
        if found is None:
            return None
        new = {k: v for k, v in rec.items() if k not in (
            "attempts", "last_refused_at", "retry_granted_at")}
        new.update(reset_at=found["reset_at"], reset_source={
            "kind": "usage_reading", "read_at": found["read_at"], "windows": found["windows"],
            "reader": quota.READER_NAME.get(route_id, "")})
        return limit_state(new, now) if _write_limit(route_id, new) else None


# The plan or membership tier of the account a subscription connection uses, or "".
def plan_level(route_id: str, *, key_mode: bool | None = None, cwd: Path | None = None) -> str:
    return plan_tier(route_id, key_mode=key_mode, cwd=cwd)["name"]


# The tier a kept plan refusal is recorded under and matched against: the known tier,
# else the name the provider gave, else "".
def _level_key(route_id: str, *, key_mode: bool | None = None, cwd: Path | None = None) -> str:
    t = plan_tier(route_id, key_mode=key_mode, cwd=cwd)
    return str(t.get("name") or t.get("provider_name") or "")


# The tier the provider named for the account, as recorded at sign-in or by its
# account read (Kimi's ``userLevelName``, the Claude subscription type, the ChatGPT
# plan claim), or "".
def _recorded_level(route_id: str, key_mode: bool | None = None) -> str:
    try:
        if route_id == "kimi-code" and not _kimi_keyed(key_mode):
            from harness.subscription import kimi_signin

            return str((kimi_signin.account() or {}).get("level") or "")
        if route_id == "claude-code":
            # The subscription type with the tier beside it, as the picker names it
            # (plan_names.claude_tier): Claude Code reports Ultra as "max" with planTier
            # "max_20x", so the subscription type alone said Max.
            from harness.providers import plan_names
            from harness.subscription import claude_signin

            rec = claude_signin.account() or {}
            return plan_names.claude_tier(str(rec.get("subscription") or ""),
                                          str(rec.get("plan_tier") or ""))
        if route_id == "chatgpt":
            from harness.subscription import store

            return str(store.public("openai").get("plan") or "")
        if route_id == "copilot":
            # The plan exactly as the GitHub Copilot CLI reported it (no ladder of Haskap's).
            from harness.subscription import copilot_signin

            return copilot_signin.plan_name(copilot_signin.account())
    except Exception:  # noqa: BLE001 - a record that cannot be read names no plan
        return ""
    return ""


# {"name", "source", "choices"}: the tier the provider reported for the account (at
# sign-in or in the last metadata read), else the one a person chose on the card,
# else unknown. Never inferred from quota size or listed models.
def plan_tier(route_id: str, *, key_mode: bool | None = None, cwd: Path | None = None) -> dict:
    from harness.providers import quota

    if route_id not in quota.ROUTES:
        return {"name": "", "source": "", "choices": []}
    try:
        return quota.tier(route_id, cwd, recorded=_recorded_level(route_id, key_mode))
    except Exception:  # noqa: BLE001 - a record that cannot be read names no plan
        return {"name": "", "source": "", "choices": []}


# Keeps a subscription provider's refusal of one model the account's plan does not
# include (a code of ``PLAN_REFUSALS``), for that model, persistent and with no reset
# time, with the plan the account has now (a record made under another plan no longer
# applies).
# Returns: The refusal's state, or None when nothing was kept.
def record_plan_refusal(route_id: str, *, model: str, kind: str, label: str, code: str,
                        detail: str = "", key_mode: bool | None = None,
                        now: float | None = None) -> dict | None:
    mid = _model_id(model)
    if not mid or code not in PLAN_REFUSALS.get(route_id, ()):
        return None
    from harness.runtime.credentials import scrub

    said = scrub(" ".join(str(detail or "").split()))[:300]
    with _locked():
        rec = next_limit(limit_record(route_id, key_mode=key_mode, model=mid), kind=kind,
                         label=label, reset_at=None, model=model, code=code, now=now,
                         problem=PLAN, scope="model", persistent=True,
                         level=_level_key(route_id, key_mode=key_mode),
                         **({"detail": said} if said else {}))
        return (limit_state(rec, now) if _write_limit(route_id, rec, key_mode=key_mode,
                                                      model=mid) else None)


# A subscription connection's models its account's plan does not include, by model id,
# each a ``limit_state`` with its ``reason``: the provider's kept refusals under the
# current plan, standing or open for one attempt; and, from the catalogue's
# ``plan_min``, models above the account's known tier, or (tier unknown) models
# documented for some tiers only. An unknown tier name says nothing.
def plan_limits(route_id: str, *, key_mode: bool | None = None, cwd: Path | None = None,
                offered: frozenset[str] | None = None) -> dict:
    from harness.providers import availability

    out: dict = {}
    a = providers.adapter(route_id)
    level = plan_level(route_id, key_mode=key_mode, cwd=cwd)
    under = _level_key(route_id, key_mode=key_mode, cwd=cwd)
    stored = (_sub_account(route_id, key_mode, cwd) or {}).get("model_limits")
    for mid, raw in sorted((stored if isinstance(stored, dict) else {}).items()):
        if a is None or not isinstance(raw, dict) or raw.get("problem") != PLAN or (
                str(raw.get("level") or "") != under):
            continue        # made under another plan: no longer this account's answer
        st = limit_state(raw)
        if st["limited"] or st["unknown_reset"]:
            out[str(mid)] = {**st, "reason": limit_reason(a, st) if st["limited"] else ""}
    from harness.providers import client_models

    # ChatGPT: the plans Codex's own catalogue lists for each model, which its model list
    # (read with no sign-in of the account's) does not say (availability.codex_plan_refusal).
    # When OpenAI listed the account's own models with its sign-in (openai_signin.
    # refresh_models), that list says it, model by model, and these are not used.
    codex_plans = availability.codex_plans() if route_id == "chatgpt" \
        and not _chatgpt_account_models() else {}
    for ref in availability.route_models(route_id):
        mid = providers.split(ref)[1]
        if mid in out or (offered is not None and mid not in offered):
            continue
        if codex_plans and (why := availability.codex_plan_refusal(ref, level, codex_plans)):
            out[mid] = {**limit_state(None), "limited": True, "problem": PLAN if level else TIER,
                        "scope": "model", "persistent": True, "source": "documented",
                        **({"level": level} if level else {}), "model": ref, "reason": why}
            continue
        if client_models.listed(route_id, ref):
            # The account's own client lists it: the plan includes it, whatever tier Haskap's
            # ladders know (client_models).
            continue
        if not level:
            # The tier is not known, and the provider documents this model for
            # some tiers only: never assumed entitled. The person's tier choice
            # on the card (or a metadata read that reports it) settles it.
            if why := availability.tier_needed(route_id, ref):
                out[mid] = {**limit_state(None), "limited": True, "problem": TIER,
                            "scope": "model", "persistent": True, "source": "documented",
                            "model": ref, "reason": why}
            continue
        why = availability.plan_refusal(route_id, ref, level)
        if why:
            out[mid] = {**limit_state(None), "limited": True, "problem": PLAN, "scope": "model",
                        "persistent": True, "source": "documented", "level": level,
                        "model": ref, "reason": why}
    return out


# The models OpenAI listed for the signed-in ChatGPT account (kept with the sign-in), or [].
def _chatgpt_account_models() -> list:
    try:
        from harness.subscription import store

        got = store.public("openai").get("models")
    except Exception:  # noqa: BLE001 - a record that cannot be read lists nothing
        return []
    return got if isinstance(got, list) else []


# A model id as an API key's record keys it (``openai/gpt-x`` becomes ``gpt-x``).
def _model_id(model: str) -> str:
    return providers.split(model)[1] if "/" in (model or "") else str(model or "")


# Keeps what an API key's provider refused (``api_limits``) by the one rule: a balance
# used up for the whole key; a model not given for that model; a rate limit or an
# outage for the key, or for the model when the answer names it (an outage always for
# the model). Only a rate limit's or outage's provider reset time is kept.
# Inputs: ``fp`` is the key the refusal was for (nothing kept when the key changed).
# Returns: The limit's state, or None when nothing was kept.
def record_api_refusal(route_id: str, *, kind: str, label: str, model: str, code: str = "",
                       detail: str = "", reset_at: float | None = None, fp: str | None = None,
                       now: float | None = None) -> dict | None:
    problem = api_limits.problem_of(kind)
    if route_id not in api_limits.ROUTES or not problem:
        return None
    mid = _model_id(model)
    # A service failing (an overloaded model) is the model's; a rate limit is the key's unless the
    # provider's answer names the model.
    per_model = bool(mid) and (problem in (api_limits.MODEL, api_limits.OUTAGE) or (
        problem == api_limits.RATE and mid.lower() in (detail or "").lower()))
    scope = mid if per_model else ""
    reset = reset_at if problem in (api_limits.RATE, api_limits.OUTAGE) else None
    with _locked():
        rec = next_limit(limit_record(route_id, model=scope), kind=kind, label=label,
                         reset_at=reset, model=model, code=code, now=now, problem=problem,
                         scope="model" if per_model else "key",
                         persistent=problem in (api_limits.BALANCE, api_limits.MODEL))
        return (limit_state(rec, now) if _write_limit(route_id, rec, model=scope, fp=fp)
                else None)


# What a real call on an API key came to: a completed call notes ``last_used`` and ends
# what was kept for the key and that model; a refusal of a kept kind is recorded; any
# other failure ends the one attempt a Try again allowed.
# Returns: True when a kept record changed.
def api_outcome(route_id: str, model: str, *, completed: bool, failure=None,
                fp: str | None = None) -> bool:
    if route_id not in api_limits.ROUTES:
        return False
    mid = _model_id(model)
    if completed:
        from harness.providers import last_used

        # A real call the provider answered: the card's "Last used
        # successfully" (never written by a key check or a model list).
        last_used.note(route_id, model, fp=fp)
        done = False
        for scope in dict.fromkeys(("", mid)):
            done = clear_limit(route_id, model=scope, fp=fp) or done
        return done
    if failure is None:
        return False
    got = record_api_refusal(route_id, kind=failure.kind, label=failure.label, model=model,
                             code=failure.code, detail=failure.detail,
                             reset_at=failure.reset_at, fp=fp)
    if got is not None:
        return True
    for scope in dict.fromkeys(("", mid)):
        end_attempt(route_id, model=scope)
    return False


# A real call ended in neither success nor a limit: the one attempt a person allowed is
# used, so the route is unavailable again until they allow another.
def end_attempt(route_id: str, *, key_mode: bool | None = None, model: str = "") -> None:
    with _locked():
        rec = limit_record(route_id, key_mode=key_mode, model=model)
        if isinstance(rec, dict) and rec.get("retry_granted_at") is not None:
            _write_limit(route_id, {k: v for k, v in rec.items() if k != "retry_granted_at"},
                         key_mode=key_mode, model=model)


# A real call completed: ends the limit and its counted tries.
# Returns: True when there was one to end.
def clear_limit(route_id: str, *, key_mode: bool | None = None, model: str = "",
                fp: str | None = None) -> bool:
    with _locked():
        if limit_record(route_id, key_mode=key_mode, model=model) is not None:
            return _write_limit(route_id, None, key_mode=key_mode, model=model, fp=fp)
    return False


# Ends a recorded usage limit when the provider answered requests in a turn that
# started after the limit's last refusal (or the turn completed), whatever became of
# the turn afterwards, and keeps what showed it (``limit_cleared``).
# Returns: True when a limit was ended.
def answered_after_limit(route_id: str, *, started_at: float, requests: int, completed: bool,
                         model: str = "", turn_id: str = "", key_mode: bool | None = None,
                         now: float | None = None) -> bool:
    now = time.time() if now is None else float(now)
    if int(requests or 0) <= 0 and not completed:
        return False
    with _locked():
        rec = limit_record(route_id, key_mode=key_mode)
        if not isinstance(rec, dict) or not rec:
            return False
        refused = _epoch(rec.get("last_refused_at")) or _epoch(rec.get("at")) or 0.0
        if not completed and refused >= float(started_at):
            return False
        cleared = {"at": now, "by": "completed_turn" if completed else "answered_requests",
                   "requests": int(requests or 0), "model": model, "turn_id": turn_id,
                   "turn_started_at": float(started_at),
                   "limit": {k: rec.get(k) for k in ("kind", "label", "at", "reset_at", "code",
                                                     "last_refused_at") if rec.get(k) is not None}}
        if not _write_limit(route_id, None, key_mode=key_mode):
            return False
        _update_sub(route_id, key_mode, limit_cleared=cleared)
        return True


# ``limit_state`` of a connection's own record (an API key's model's, with ``model``).
def limit_of(route_id: str, now: float | None = None, model: str = "") -> dict:
    return limit_state(limit_record(route_id, model=_model_id(model)), now)


# A person's Try again on a route at a limit with no reset time: lets it take exactly
# one real attempt. Nothing is sent: only the allowance is written, so the next call
# on the route finds out. With ``model``, for one model's refusal; without it, for the
# connection, or each of its models' refusals when only those stand.
# Returns: {"ok", "granted", "route", "error", "limit"}; refused with the reason for a
#   route not at such a limit, one whose credentials need putting right, one inside the
#   pause after repeated refusals, or one whose provider named a reset time. Asking
#   again while an attempt is allowed changes nothing.
def grant_retry(route_id: str, now: float | None = None, model: str = "") -> dict:
    now = time.time() if now is None else float(now)
    a = providers.adapter(route_id)
    out: dict = {"ok": False, "granted": False, "route": route_id, "error": "", "limit": None}
    if a is None or route_id not in LIMIT_ROUTES:
        out["error"] = tr("That connection has no usage limit to try again.")
        return out
    route = routes().get(route_id)
    if route is None or route.state not in ("limited", "ready"):
        out["error"] = (shown(route.reason) if route is not None and route.reason
                        else tr("{name} is not connected.", name=a.name))
        return out
    scopes = [_model_id(model)] if model else [""]
    if not model and not route.limit and route.model_limits:
        scopes = [m for m, st in route.model_limits.items() if st.get("unknown_reset")] or [""]
    got = [_grant_one(a, route_id, s, now) for s in scopes]
    best = next((g for g in got if g["granted"]), None) or next(
        (g for g in got if g["ok"]), None) or got[0]
    return {**out, **best, "route": route_id}


# ``grant_retry`` for one record (the connection's, or one model's), under the lock.
def _grant_one(a: Adapter, route_id: str, scope: str, now: float) -> dict:
    out: dict = {"ok": False, "granted": False, "error": "", "limit": None}
    with _locked():
        state = limit_state(limit_record(route_id, model=scope), now)
        out["limit"] = state
        if not state["unknown_reset"]:
            out["error"] = (tr("{reason} There is nothing to try again before then.",
                               reason=shown(limit_reason(a, state)))
                            if state["limited"] else tr("{name} is not at a usage limit.",
                                                        name=a.name))
            return out
        if state["retry_granted"]:
            return {**out, "ok": True, "granted": False}
        if not state["can_retry"]:
            out["error"] = shown(limit_reason(a, state))
            return out
        rec = dict(limit_record(route_id, model=scope) or {})
        rec["retry_granted_at"] = now
        if not _write_limit(route_id, rec, model=scope):
            out["error"] = tr("{name} has no sign-in or key to record that in.", name=a.name)
            return out
        return {**out, "ok": True, "granted": True, "limit": limit_state(rec, now)}


# ``rts`` as they would read after a Try again on ``route_ids``, for asking whether the
# work could then go on (nothing is written): each named route at a limit with no reset
# time that can be tried reads as ready with its attempt allowed.
def with_retry(rts: dict[str, Route], route_ids) -> dict[str, Route]:
    import dataclasses

    out = dict(rts)
    allowed = {"limited": False, "can_retry": False, "retry_granted": True}
    for rid in route_ids:
        r = out.get(rid)
        lim = (r.limit if r is not None else None) or {}
        if r is not None and r.state == "limited" and lim.get("can_retry"):
            out[rid] = r = dataclasses.replace(r, state="ready", reason="",
                                               limit={**lim, **allowed})
        if r is not None and r.model_limits and not r.limit:
            # An API key's refusals of single models: Try again on the
            # connection allows each of them one attempt (``grant_retry``).
            out[rid] = dataclasses.replace(r, model_limits={
                m: ({**st, **allowed, "reason": ""} if st.get("can_retry") else st)
                for m, st in r.model_limits.items()})
    return out


# ------------------------------------------------------------------ routes

# A connected, permitted subscription route: ready, or limited as its record shows.
def _limit_route(a: Adapter, rec: dict | None, offered: frozenset[str] | None) -> Route:
    st = limit_state(rec)
    if st["limited"]:
        return Route(a, True, True, "limited", limit_reason(a, st), offered, limit=st)
    return Route(a, True, True, "ready", "", offered, limit=st if st["unknown_reset"] else None)


# A connected route the person turned off: ineligible whatever else is true of it.
def _off(a: Adapter, offered: frozenset[str] | None = None) -> Route:
    return Route(a, True, False, "not_permitted", _kept(saying("Turned off in Model providers.")),
                 offered, switch=False)


# A connection (or its only way in) the provider's rules do not let Haskap use
# (``route_policy``): Unavailable everywhere with its one reason; what was saved is kept.
def _restricted(a: Adapter, why: str, offered: frozenset[str] | None = None, *,
                connected: bool = True) -> Route:
    return Route(a, connected, True, "restricted", why, offered)


# A route the person disconnected: not connected, whatever credential remains.
def _gone(a: Adapter) -> Route:
    return Route(a, False, False, "not_connected",
                 _kept(saying("{name} is disconnected; connect it again in Settings, Models.",
                             name=a.name)),
                 disconnected=True)


# A route with a saved key: not connected, off, rejected (with what was refused), or
# ready or limited as its kept refusals show.
def _key_route(a: Adapter, allowed: dict[str, bool], cwd: Path | None) -> Route:
    from harness.runtime import provider_keys

    st = provider_keys.status(a.id)
    offered = provider_keys.offered(a.id)
    if st["state"] == "not_configured":
        return Route(a, False, False, "not_connected",
                     _kept(saying("Add your {name} key in Settings, Models.", name=a.name)), None)
    if not allowed.get(a.id, True):
        return _off(a, offered)
    if st["state"] == "rejected":
        # What was refused (the key, or an identifier saved with it) and what
        # to do about it (``provider_keys.rejection_reason``).
        return Route(a, True, True, "rejected",
                     str((st.get("check") or {}).get("reason") or "")
                     or provider_keys.rejection_reason(a.id), offered)
    if a.id not in api_limits.ROUTES:
        return Route(a, True, True, "ready", "", offered)
    return _api_route(a, api_limits.record(a.id, cwd) or {}, offered)


# The Local model connection (harness.providers.local_models): connected once its server's
# address and models are saved in Settings (a key is optional: only for a server started with
# one), or, Haskap's way, once a downloaded model is picked (harness.local_llm); off when the
# person turned it off; the models it offers are the ones saved, or the one picked.
def _local_route(a: Adapter, allowed: dict[str, bool]) -> Route:
    from harness.providers import local_models

    setup = local_models.load()
    if setup is None:
        return Route(a, False, False, "not_connected",
                     _kept(saying("Download a local model and pick it in Settings, Models, Local "
                                 "model.") if local_models.haskap_way() else
                          saying("Add your local model server's address and models in Settings, "
                                 "Model providers.")), None)
    offered = frozenset(setup.models)
    if not allowed.get(a.id, True):
        return _off(a, offered)
    return Route(a, True, True, "ready", "", offered)


# A connected, permitted API key, ready or refused as its kept record shows, for the
# whole key or for some models only (``model_limits``).
def _api_route(a: Adapter, rec: dict, offered: frozenset[str] | None) -> Route:
    import dataclasses

    route = _limit_route(a, rec.get("limit"), offered)
    models = {}
    for mid, raw in sorted((rec.get("models") or {}).items()):
        st = limit_state(raw)
        if st["limited"] or st["unknown_reset"]:
            models[mid] = {**st, "reason": limit_reason(a, st) if st["limited"] else ""}
    return dataclasses.replace(route, model_limits=models) if models else route


# Why the native Mac workflow runtime behind a subscription card (``native``:
# native_codex or native_claude) cannot run now, or "": its readiness reason while
# native workflows are on (native Codex's is checked again before its app-server starts:
# native_codex.command), or the launcher's plain startup NOT READY reason when its
# check turned them off. "" off the native Mac app (Linux and the container paths are
# unchanged) and when the owner turned native workflows off (the card then says the
# runtime is not enabled, as before).
def _mac_not_ready(native) -> str:
    from harness.ui import platform_text

    if not platform_text.native_mac():
        return ""
    if native.enabled():
        ok, why = native.readiness()
        return "" if ok else why
    from harness.runtime import macos_sandbox

    startup = macos_sandbox.startup_refusal()
    return f"{native.NOT_READY}: {startup}" if startup else ""


# The ChatGPT plan: not connected, off, expired, or as its recorded limit shows.
def _plan_route(a: Adapter, allowed: dict[str, bool]) -> Route:
    from harness.subscription import policy, store

    acc = policy.Account.load("openai")
    pub = store.public("openai")
    offered = frozenset(acc.models) if acc.models is not None else None
    if not acc.connected:
        return Route(a, False, False, "not_connected",
                     _kept(saying("Sign in with ChatGPT in Settings, Models.")), None)
    if not allowed.get(a.id, True):
        return _off(a, offered)
    if pub["auth_state"] == "expired":
        return Route(a, True, True, "expired",
                     _kept(saying("The ChatGPT sign-in ended; sign in again in Settings, Models.")),
                     offered)
    from harness.subscription import native_codex
    if why := _mac_not_ready(native_codex):
        # This card governs ChatGPT workflows (agent runs); the Mac's text-only
        # ChatGPT conversation is separate and needs no agent execution.
        return Route(a, True, True, "unsupported",
                     _kept(saying("{why} ChatGPT conversations still work from Mac accounts in "
                                 "Settings, Models.", why=why)), offered)
    if native_codex.enabled() and native_codex.installed() is None:
        from harness.ui import platform_text
        return Route(a, True, True, "not_installed",
                     _kept(saying("ChatGPT workflows run Haskap's own verified copy of Codex "
                                 "{version}, kept in Haskap's data folder. Install it from "
                                 "{page}. The Codex you already have is not changed.",
                                 version=native_codex.VERSION, page=platform_text.TOOLS_PAGE)),
                     offered)
    from harness.ui import platform_text
    if platform_text.native_mac() and not native_codex.enabled():
        # Signed in (the OAuth callback listens on this Mac's own 127.0.0.1), but the
        # workflow runtime that would use the sign-in is not enabled in the Mac app.
        return Route(a, True, True, "not_installed",
                     _kept(saying("ChatGPT workflows in the Mac app need Haskap's native workflow "
                                 "runtime, which is not enabled yet. ChatGPT conversations use "
                                 "Mac accounts in Settings, Models.")), offered)
    return _limit_route(a, acc.limit, offered)


# Kimi Code: with a Kimi sign-in (model calls through the pinned Kimi Code CLI), off,
# ended, the CLI not installed, or as its recorded limit shows; without one, the
# membership key, which ``route_policy`` restricts for Haskap's own client (kept, never
# used) unless that restriction is lifted.
def _kimi_code_route(a: Adapter, allowed: dict[str, bool], cwd: Path | None) -> Route:
    from harness.subscription import kimi_server, kimi_signin

    acc = kimi_signin.account()
    if acc is None:
        route = _key_route(a, allowed, cwd)
        if not route.connected and not route.disconnected:
            # A Kimi Code subscription connects by signing in to Kimi (Kimi's own CLI
            # signs in with OAuth: "/login"); Settings asks for no key.
            import dataclasses

            return dataclasses.replace(route, reason=_kept(saying(
                "Choose Continue with Kimi in Settings, Models.")))
        if route.connected and (why := route_policy.reason(a.id, "client")):
            # The membership key alone: kept, never used (route_policy).
            return _restricted(a, why, route.offered)
        if route.state != "ready":
            return route            # not connected, refused or turned off: never a limit
        from harness.subscription import kimi_key

        return _limit_route(a, (kimi_key.account(cwd) or {}).get("limit"), route.offered)
    offered = frozenset(acc["models"]) if isinstance(acc.get("models"), list) else None
    if not allowed.get(a.id, True):
        return _off(a, offered)
    if acc.get("state") == "expired":
        return Route(a, True, True, "expired",
                     _kept(saying("The Kimi sign-in has ended; choose Continue with Kimi again in "
                                 "Settings, Models.")), offered)
    from harness.ui import platform_text
    if platform_text.native_mac():
        # On a Mac the Kimi Code CLI runs only in its Seatbelt policy (kimi_macos: the
        # Kimi host gate as its only network, a loopback listener Haskap makes and hands
        # to the server, no bind of its own), and only while the native workflow sandbox
        # is ready and that policy passed its controls on this Mac.
        from harness.subscription import kimi_macos

        ready, why = kimi_macos.readiness()
        if not ready:
            return Route(a, True, True, "unsupported", why, offered)
    if kimi_server.installed() is None:
        return Route(a, True, True, "not_installed",
                     desktop_host.say("Kimi sign-in needs the Kimi Code CLI on this computer; run "
                                      "./setup.sh install kimi-code.", "install",
                                      "Kimi sign-in needs the Kimi Code CLI"), offered)
    return _limit_route(a, acc.get("limit"), offered)


# The GLM Coding Plan: a Z.ai key saved for it, the pinned Claude Code to run it, and
# the last limit or refusal Z.ai reported. Z.ai documents no free key check, so a
# refused key shows only when a run was refused.
def _glm_coding_route(a: Adapter, allowed: dict[str, bool], cwd: Path | None) -> Route:
    from harness.subscription import claude_code, glm_coding

    key, _ = glm_coding.key()
    if key is None:
        return Route(a, False, False, "not_connected",
                     _kept(saying("Add your GLM Coding Plan key in Settings, Models.")))
    acc = glm_coding.account() or {}
    if not allowed.get(a.id, True):
        return _off(a)
    if acc.get("state") == "rejected":
        return Route(a, True, True, "rejected",
                     _kept(saying("Z.ai refused the GLM Coding Plan key; replace it in Settings, "
                                 "Model providers.")), None)
    if acc.get("state") == "plan_expired":
        return Route(a, True, True, "expired",
                     _kept(saying("Z.ai says the GLM Coding Plan has expired; renew it, then save "
                                 "the key again in Settings, Models.")), None)
    from harness.subscription import glm_macos, native_claude
    from harness.ui import platform_text
    if native_claude.enabled() or platform_text.native_mac():
        # On a Mac Claude Code's GLM session runs under Seatbelt with the Z.ai
        # allow-list gate as its only network (harness.subscription.glm_macos), and
        # only while the native workflow sandbox (the same readiness native Claude
        # workflows' tools run behind) is ready. Otherwise it stays refused; the key
        # is kept.
        ok, why = glm_macos.readiness()
        if not ok:
            return Route(a, True, True, "unsupported",
                         _kept(saying("{why} Your key is kept.", why=why)), None)
        if claude_code.installed() is None:
            return Route(a, True, True, "not_installed",
                         _kept(saying("The GLM Coding Plan on this Mac needs the verified Claude "
                                     "Code {version}. Your key is kept.",
                                     version=claude_code.pinned_version())), None)
        return _limit_route(a, acc.get("limit"), None)
    if claude_code.installed() is None:
        return Route(a, True, True, "not_installed",
                     desktop_host.say("The GLM Coding Plan needs Claude Code on this computer; run "
                                      "./setup.sh install claude-code.", "install",
                                      "The GLM Coding Plan needs Claude Code"), None)
    return _limit_route(a, acc.get("limit"), None)


# GitHub Copilot: the GitHub Copilot CLI's own sign-in as Haskap last saw it (its plan, its
# models), the pinned CLI to run it, or as its recorded limit shows.
def _copilot_route(a: Adapter, allowed: dict[str, bool]) -> Route:
    from harness.subscription import copilot_cli, copilot_signin

    acc = copilot_signin.account()
    if acc is None:
        return Route(a, False, False, "not_connected",
                     _kept(saying("Sign in to GitHub Copilot in Settings, Models.")))
    offered = frozenset(acc["models"]) if isinstance(acc.get("models"), list) else None
    if not allowed.get(a.id, True):
        return _off(a, offered)
    if acc.get("state") == "expired":
        return Route(a, True, True, "expired",
                     _kept(saying("The GitHub Copilot sign-in has ended; sign in again in "
                                 "Settings, Models & usage.")), offered)
    if why := copilot_cli.refusal():
        state = "not_installed" if copilot_cli.missing() else "unsupported"
        return Route(a, True, True, state, desktop_host.say(
            why[:1].upper() + why[1:] + ".", "install", "GitHub Copilot needs the GitHub Copilot "
            "CLI"), offered)
    return _limit_route(a, acc.get("limit"), offered)


# The Claude subscription: Claude Code's own sign-in as Haskap last saw it, with the
# pinned Claude Code to run it. No model list is documented, so nothing is offered.
def _claude_code_route(a: Adapter, allowed: dict[str, bool]) -> Route:
    from harness.subscription import claude_code, claude_signin

    acc = claude_signin.account()
    if acc is None:
        return Route(a, False, False, "not_connected",
                     _kept(saying("Sign in with Claude in Settings, Models.")))
    if not allowed.get(a.id, True):
        return _off(a)
    if acc.get("state") == "expired":
        return Route(a, True, True, "expired",
                     _kept(saying("Claude ended the sign-in; sign in again in Settings, Models.")),
                     None)
    if acc.get("state") == "other_method":
        return Route(a, True, True, "other_method",
                     claude_signin._other_method_message(acc), None)
    from harness.subscription import native_claude
    if why := _mac_not_ready(native_claude):
        # This card governs Claude workflows (agent runs); the Mac's text-only
        # Claude conversation is separate and needs no agent execution.
        return Route(a, True, True, "unsupported",
                     _kept(saying("{why} Claude conversations still work from Mac accounts in "
                                 "Settings, Models.", why=why)), None)
    if claude_code.installed() is None:
        from harness.subscription import native_claude
        from harness.ui import platform_text
        if native_claude.enabled():
            return Route(a, True, True, "not_installed",
                         _kept(saying("This Mac needs the verified Claude Code {version} for "
                                     "native workflows.", version=claude_code.pinned_version())),
                         None)
        if platform_text.native_mac():
            return Route(a, True, True, "not_installed",
                         _kept(saying("Claude workflows in the Mac app need Haskap's native "
                                     "workflow runtime, which is not enabled yet. Claude "
                                     "conversations use Mac accounts in Settings, Models.")),
                         None)
        return Route(a, True, True, "not_installed",
                     desktop_host.say("The Claude subscription needs Claude Code on this computer; "
                                      "run ./setup.sh install claude-code.", "install",
                                      "The Claude subscription needs Claude Code"), None)
    return _limit_route(a, acc.get("limit"), None)


# Every declared route as this user's records show it now: disconnected routes as
# such, unsupported ones never usable, restricted ones (``route_policy``) restricted,
# the switch, refused run modes, and the plan's model limits.
def routes(cwd: Path | None = None) -> dict[str, Route]:
    import dataclasses

    allowed = permissions()
    gone = disconnected()
    out: dict[str, Route] = {}
    for a in providers.registry().values():
        if a.id in gone:
            out[a.id] = _gone(a)
        elif a.id == "chatgpt":
            out[a.id] = _plan_route(a, allowed)
        elif a.id == "kimi-code":
            out[a.id] = _kimi_code_route(a, allowed, cwd)
        elif a.id == "claude-code":
            out[a.id] = _claude_code_route(a, allowed)
        elif a.id == "glm-coding":
            out[a.id] = _glm_coding_route(a, allowed, cwd)
        elif a.id == "copilot":
            out[a.id] = _copilot_route(a, allowed)
        elif a.id == "local":
            out[a.id] = _local_route(a, allowed)
        elif a.env:
            out[a.id] = _key_route(a, allowed, cwd)
        if a.id in out and a.unsupported:
            # A connection Haskap no longer supports (none at present): never
            # usable, whatever is saved; its key stays saved, unused, until
            # the person deletes it.
            out[a.id] = Route(a, out[a.id].connected, True, "unsupported", a.unsupported,
                              disconnected=out[a.id].disconnected)
            continue
        if a.id in out and (why := route_policy.reason(a.id)):
            # The provider's rules do not allow Haskap's use of this connection:
            # restricted whatever is connected; what was saved is kept.
            out[a.id] = _restricted(a, why, out[a.id].offered, connected=out[a.id].connected)
        if a.id in out and not allowed.get(a.id, True):
            out[a.id] = dataclasses.replace(out[a.id], switch=False)
        if a.id in out and (modes := {m: why for m in (route_policy.INTERACTIVE,
                                                       route_policy.UNATTENDED)
                                      if (why := route_policy.reason(a.id, m))}):
            out[a.id] = dataclasses.replace(out[a.id], refused_modes=modes)
        r = out.get(a.id)
        # The models the account's plan does not include (``plan_limits``),
        # beside the connection's own state, as an API key's are.
        if r is not None and a.id in SUBSCRIPTION_LIMIT_ROUTES and r.connected \
                and r.state != "restricted" \
                and (plans := plan_limits(a.id, cwd=cwd, offered=r.offered)):
            out[a.id] = dataclasses.replace(r, model_limits={**(r.model_limits or {}), **plans})
    return out


# The current time (used by tests).
def now() -> float:
    return time.time()
