# harness/runtime/provider_keys.py
# Purpose: Saves, resolves, checks and reports provider API keys (the Providers page's key store).
# Used by: harness.providers.accounts, harness.providers.api_limits,
#   harness.providers.catalog_refresh, harness.providers.client_models,
#   harness.providers.connections, harness.providers.kimi_usage and 21 other modules.
# Keys come from two places: exported in the shell that started a command (applies only to
# commands started from that shell: run_env.subprocess_env strips every credential from work
# the page starts), or saved from the Providers page in provider_keys_path(): a JSON file in
# the settings folder, written atomically with mode 0600 in a 0700 directory, under a file lock,
# and hidden from every sandbox (the folder is replaced by an empty one). credentials.secret_for
# takes exported first, then saved; effective_key (what status reports and work started from
# the page uses) is the saved key, or in a command-line run the exported one first.
# Deleting a saved key disconnects the route (accounts.mark_disconnected): while that marker
# stands no exported variable makes the route usable; saving a key again clears it.
# Only effective_key and saved_key return a key value to callers outside this module, and
# apply_saved puts the saved keys into the credential store a caller passes. Status
# carries a masked form (the leading kind characters and the last four) and fingerprints; the
# check results file (provider_status_path) holds no key. refresh_models is the only network
# request: a GET of the provider's model list, sent only when a person asks.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from harness import providers as _registry
from harness.paths import guard_write, provider_keys_path, provider_status_path
from harness.platform import native
from harness.runtime import file_lock
from harness.ui.words import saying, saying_text

# Reads both files without building what is not asked for.
_NATIVE = native.part("provider_keys")


# A route whose credential is a saved key: its variable (env), the scheme and host of its model
# list (base) and the list's path (check_path, "" when the provider documents none), and how
# many leading characters name the key's kind (prefix). Built once from the provider registry.
@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    env: str
    base: str
    check_path: str
    prefix: str        # how many leading characters name the key's kind

    # Returns: The base URL for the model list check (scheme and host, no path): the loopback
    #   stand-in from ENDPOINTS_ENV when set for this route, else base.
    def check_url(self) -> str:
        return _override_base(self.id) or self.base


# Returns: A Provider built from a registry adapter, splitting its check_url into base and path.
def _from_adapter(a) -> Provider:
    from urllib.parse import urlsplit

    u = urlsplit(a.check_url) if a.check_url else None
    base = f"{u.scheme}://{u.netloc}" if u else ""
    # (A list's documented query, Model Studio's "providers=qwen&page_size=100", is kept.)
    path = (u.path + (f"?{u.query}" if u.query else "")) if u else ""
    return Provider(a.id, a.name, a.env, base, path, a.key_prefix)


# Every provider route whose credential is a saved key, from the provider
# registry (harness.providers): the API routes, Kimi Code's membership key and the GLM
# Coding Plan's key.
PROVIDERS: dict[str, Provider] = {a.id: _from_adapter(a) for a in _registry.with_keys()}
BY_ENV = {p.env: p for p in PROVIDERS.values()}

# A local stand-in for a provider's model list, for development and tests:
# {"anthropic": "http://127.0.0.1:PORT"}. Only http://127.0.0.1:<port> is accepted, so the
# variable cannot redirect a key anywhere else.
ENDPOINTS_ENV = "HASKAP_PROVIDER_ENDPOINTS"
_KEY = re.compile(r"^[\x21-\x7e]{20,400}$")

STATES = {
    "not_configured": "Not configured",
    "unchecked": "Configured, not checked",
    # The provider's model list answered with the key: no model was called.
    "accepted": "Model list read with the key (no model called)",
    "rejected": "Rejected",
    "unavailable": "Check unavailable",
}


# A key or route that cannot be saved or deleted, with the reason. Its message never contains
# the key.
class KeyError_(ValueError):
    pass


# Returns: The stand-in base URL ENDPOINTS_ENV names for pid (trailing "/" removed), only when it
#   is exactly http://127.0.0.1:<2 to 5 digits>; "" when unset, malformed or anything else.
def _override_base(pid: str) -> str:
    raw = os.environ.get(ENDPOINTS_ENV, "")
    if not raw:
        return ""
    try:
        url = str(json.loads(raw).get(pid) or "")
    except (ValueError, AttributeError):
        return ""
    return url.rstrip("/") if re.match(r"^http://127\.0\.0\.1:\d{2,5}$", url.rstrip("/")) else ""


# The salt of every stored fingerprint, by kind ("provider-key", "kimi-account",
# "claude-org"). Its value is fixed: the fingerprints already stored were made
# with it, and a different one would no longer match them.
FINGERPRINT_SALT = "hexera-{kind}:"


# Returns: The first 16 hex characters of sha256(salt for kind + value): identifies value in
#   records without being usable as it. Anyone who has the value can compute it.
def salted_fingerprint(kind: str, value: str) -> str:
    return hashlib.sha256((FINGERPRINT_SALT.format(kind=kind) + value).encode()).hexdigest()[:16]


# Returns: The salted fingerprint of a provider key (kind "provider-key").
def fingerprint(key: str) -> str:
    return salted_fingerprint("provider-key", key)


# Returns: The key's first prefix characters, an ellipsis and the last four; only an ellipsis and
#   the last two when the key is shorter than prefix + 8.
def mask(key: str, prefix: int) -> str:
    if len(key) < prefix + 8:
        return "…" + key[-2:]
    return key[:prefix] + "…" + key[-4:]


# ------------------------------------------------------------------ storage

# Returns: The JSON object in path, or {} when missing, unreadable, malformed or not an object.
def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Writes data as JSON to path atomically: a temp file in the same directory set to 0600 before
# any byte is written, fsync, then os.replace.
# Errors: OSError from the writes (the temp file is removed first);
#   harness.paths.RealDataRefused under a test, before anything is written, for a
#   path outside the test's own root.
# Side effects: Creates the parent directory and sets it to 0700 on every call.
def _write_private(path: Path, data: dict) -> None:
    guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Returns: The object under key in data as a new dict; {} when it is missing or not an object.
def _section(data: dict, key: str) -> dict:
    v = data.get(key)
    return dict(v) if isinstance(v, dict) else {}


# Returns: The entry saved under env (its key, when it was saved and its settings), or None; only one
#   with a string "value".
def _entry(env: str) -> dict | None:
    return _NATIVE.entry(provider_keys_path(), env)


# Returns: The saved key entries by variable name, only those with a string "value".
def _saved() -> dict[str, dict]:
    return {env: entry for env in saved_keys() if (entry := _entry(env))}


# Holds an exclusive flock on the key file's .lock companion (created 0600) for the body: one
# writer at a time across threads and processes, so a read-modify-write of the key file cannot
# lose a key saved at the same moment. Readers do not take it (writes are atomic replaces).
# Inputs: path names another file whose .lock companion is taken instead (the status file).
# Errors: harness.paths.RealDataRefused as _write_private, before the lock file is made.
@contextlib.contextmanager
def _locked(path: Path | None = None):
    lock = (path or provider_keys_path()).with_suffix(".lock")
    guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        os.chmod(lock, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Returns: {env: key} for every key saved, read from the file now (one read for all of them).
def saved_keys() -> dict[str, str]:
    return _NATIVE.values(provider_keys_path())


# Returns: The key saved under env, read from the file now, or None.
def saved_key(env: str) -> str | None:
    entry = _entry(env)
    return entry["value"] if entry else None


# What a run's supervisor hands its sandboxed process of the settings saved with the keys it
# hands over (the sandbox cannot read the key file): JSON,
# {credential name: {"fingerprint": ..., "region"?, "organization"?, ...}}. Not secret.
# Applied only to the key whose fingerprint it names.
SETTINGS_ENV = "HASKAP_ROUTE_SETTINGS"


# Returns: True when this process runs inside a Haskap sandbox (sandbox.MARKER is set).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Gives the region and account identifiers saved with value, the key under env.
# Returns: A dict of string settings; {} for an empty value or a key saved without settings,
#   and for a value other than the one saved (an exported key: default endpoint, no
#   identifiers). In a sandbox, read from SETTINGS_ENV, and only when its fingerprint matches
#   value; outside, from the key file, only when the saved value equals value.
def settings_for_value(env: str, value: str | None) -> dict:
    if not value:
        return {}
    fp = fingerprint(value)
    if _sandboxed():
        try:
            handed = json.loads(os.environ.get(SETTINGS_ENV) or "{}")
        except ValueError:
            return {}
        row = handed.get(env) if isinstance(handed, dict) else None
        if not isinstance(row, dict) or row.get("fingerprint") != fp:
            return {}
        return {k: str(v) for k, v in row.items() if k != "fingerprint" and isinstance(v, str)}
    entry = _entry(env) or {}
    if entry.get("value") != value:
        return {}
    s = entry.get("settings")
    return {k: str(v) for k, v in s.items() if isinstance(v, str)} if isinstance(s, dict) else {}


# Returns: settings_for_value for the key effective_key gives the route now; {} for an unknown route.
def settings(pid: str) -> dict:
    p = PROVIDERS.get(pid)
    if p is None:
        return {}
    key, _ = effective_key(pid)
    return settings_for_value(p.env, key)


# The key is the one saved for the route's sibling with other billing (SIBLINGS); saved only
# when the person confirms (save(shared=True)). With SIBLINGS holding only the Kimi and Z.ai
# pairs, which save() always refuses with KeyError_, it is not raised at present.
class SharedKey(KeyError_):
    pass


# Routes of one provider with separate billing whose keys are told apart: Kimi Code's membership
# key and a Kimi Platform key belong to separate accounts; a GLM Coding Plan key and a Standard
# API Key for the GLM API are "managed separately" (docs.z.ai/devpack/notice/api-key-management,
# 2026-11-20: "the key type determines how calls are billed"), and a plan key may not be used
# for direct API calls from an application (docs.z.ai/legal-agreement/subscription-terms). One
# is never saved as the other.
SIBLINGS = {"kimi": "kimi-code", "kimi-code": "kimi", "glm": "glm-coding", "glm-coding": "glm"}


# Validates what is saved beside a route's key.
# Returns: {"region"?: ..., <id field>: ...}: the region only when it is one of the provider's
#   and not its default (the first); identifiers only those in Adapter.id_fields. Empty fields
#   are dropped.
# Errors: KeyError_ for a region the provider does not have, an identifier field it does not
#   take, or a value not matching providers.ID_SHAPE.
def clean_settings(pid: str, region: str | None = None, ids: dict | None = None) -> dict:
    a = _registry.adapter(pid)
    out: dict = {}
    region = (region or "").strip()
    if region:
        if a is None or not a.regions or a.region(region) is None:
            raise KeyError_(f"{a.name if a else pid} has no region {region!r}")
        if region != a.regions[0].id:
            out["region"] = region
    for name, raw in (ids or {}).items():
        value = str(raw or "").strip()
        if not value:
            continue
        if a is None or name not in a.id_fields:
            raise KeyError_(f"{a.name if a else pid} takes no {name} ID")
        if not _registry.ID_SHAPE.match(value):
            raise KeyError_(f"the {name} ID is letters, digits, '_', '-', '.' or ':' "
                            "(up to 128), with no spaces")
        out[name] = value
    return out


# Saves or replaces a provider's key with its region and account identifiers (clean_settings),
# which are bound to the key and replaced with it. Makes no network request.
# Inputs: value is stripped and must be 20 to 400 printable non-space ASCII characters; shared
#   confirms a key shared with a sibling route.
# Returns: status(pid).
# Errors: KeyError_ for an unknown or unsupported route, a malformed key, the Kimi sibling's
#   key (always refused), and through clean_settings; SharedKey for another sibling's key
#   without shared (no such sibling at present).
# Side effects: Rewrites the key file under _locked (0600); for the same key with changed
#   settings, drops its stored check result; then accounts.readmit (takes the key off the
#   revoked list; the generation stays the one its Disconnect started),
#   accounts.clear_disconnected and accounts.key_saved.
def save(pid: str, value: str, *, region: str | None = None, ids: dict | None = None,
         shared: bool = False) -> dict:
    p = PROVIDERS.get(pid)
    if p is None:
        raise KeyError_(f"no provider {pid!r}")
    a = _registry.adapter(pid)
    if a is not None and a.unsupported:
        # No new key for a connection Haskap does not support (none at present); one already
        # saved stays until the person deletes it.
        raise KeyError_(a.unsupported.rstrip(".") + "; no key is saved for it")
    value = (value or "").strip()
    if not _KEY.match(value):
        raise KeyError_("a key is 20 to 400 printable characters with no spaces")
    settings = clean_settings(pid, region, ids)
    sib = PROVIDERS.get(SIBLINGS.get(pid, ""))
    if sib is not None and saved_key(sib.env) == value:
        if pid in ("kimi", "kimi-code"):
            raise KeyError_(f"this is the key saved for {sib.name}: Kimi Code membership keys "
                            "and Kimi Platform keys are separate, so it was not saved here")
        if pid in ("glm", "glm-coding"):
            raise KeyError_(f"this is the key saved for the {sib.name}: a GLM Coding Plan key "
                            "and a GLM API key (Z.ai's Standard API Key) are different keys, so "
                            "it was not saved here")
        if not shared:
            raise SharedKey(f"this is the key saved for the {sib.name}. Confirm to save it "
                            "here too.")
    with _locked():
        data = _read_json(provider_keys_path())
        keys = {k: v for k, v in _section(data, "keys").items() if isinstance(v, dict)}
        before = keys.get(p.env) or {}
        changed = (before.get("value") == value
                   and (before.get("settings") or {}) != settings)
        keys[p.env] = {"value": value, "saved_at": time.time(), "fingerprint": fingerprint(value),
                       **({"settings": settings} if settings else {})}
        _write_private(provider_keys_path(), {"version": 1, "keys": keys})
    if changed:
        # The same key with another region or identifiers: a check result found with the old
        # ones (a refused organization or region) does not describe this configuration.
        _forget_deleted(p.env)
    from harness.providers import accounts

    # Saved again after a Disconnect, the same key is connected again on purpose: under the
    # route's new generation (anything that held it before stays refused), and off the revoked
    # list (accounts.readmit).
    accounts.readmit(pid, fingerprint(value))
    accounts.clear_disconnected(pid)
    accounts.key_saved(pid)
    return status(pid)


# Returns: The sorted fingerprints of every key this process could use for the route (saved in
#   the file, in os.environ, in the credential store), for a Disconnect to revoke; [] for an
#   unknown route. Keys exported only in other processes are not seen.
def held_fingerprints(pid: str) -> list[str]:
    p = PROVIDERS.get(pid)
    if p is None or not p.env:
        return []
    from harness.runtime import credentials

    values = {saved_key(p.env), os.environ.get(p.env),
              credentials._SECRETS.get(p.env)}
    return sorted({fingerprint(v) for v in values if v})


# Removes the saved key and disconnects the route: no key from the environment takes its place
# until a key is saved again.
# Inputs: applied=True means the caller already marked the route disconnected and broadcast it.
# Returns: status(pid).
# Errors: KeyError_ for an unknown route.
# Side effects: Collects held_fingerprints first, rewrites the key file without the entry under
#   _locked, drops its check result, then (unless applied) accounts.mark_disconnected(pid, held),
#   which revokes those fingerprints and waits for this installation's switch gates to apply the
#   disconnection (switchgate.disconnected; a gate that does not answer in time is reported
#   unconfirmed, not waited for indefinitely).
def delete(pid: str, *, applied: bool = False) -> dict:
    p = PROVIDERS.get(pid)
    if p is None:
        raise KeyError_(f"no provider {pid!r}")
    # Read before the entry is removed: every key the route could be used with now is revoked.
    held = held_fingerprints(pid)
    with _locked():
        data = _read_json(provider_keys_path())
        keys = {k: v for k, v in _section(data, "keys").items()
                if isinstance(v, dict) and k != p.env}
        _write_private(provider_keys_path(), {"version": 1, "keys": keys})
    _forget_deleted(p.env)
    from harness.providers import accounts

    if not applied:
        accounts.mark_disconnected(pid, held)
    return status(pid)


_MARKS: tuple[tuple, frozenset[str]] = ((), frozenset())


# Returns: The credential variable names of the routes marked disconnected (accounts.disconnected),
#   names only; credentials.secret_for hands out none of them.
# Side effects: Caches the result in _MARKS, keyed by the permissions file's path, inode, mtime
#   and size, so a sign-out is seen by a process already running; while the file is missing
#   the result is cached under its path alone and read again once the file appears.
def disconnected_env_names() -> frozenset[str]:
    global _MARKS
    from harness.providers import accounts

    path = accounts._permissions_path()
    try:
        st = path.stat()
        sig: tuple = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(path),)
    if _MARKS[0] != sig:
        _MARKS = (sig, frozenset(PROVIDERS[r].env for r in accounts.disconnected()
                                 if r in PROVIDERS and PROVIDERS[r].env))
    return _MARKS[1]


# Puts the saved keys of known provider variables into a process's credential store and marks
# their source "saved" (exported values are moved in afterwards and win).
# Returns: The names applied.
# Side effects: Mutates store and sources.
def apply_saved(store: dict[str, str], sources: dict[str, str]) -> list[str]:
    applied = []
    for env, value in saved_keys().items():
        if env in BY_ENV:
            store[env] = value
            sources[env] = "saved"
            applied.append(env)
    return applied


# ------------------------------------------------------------------ resolving

# Whether this process is a command-line run:
# there the key exported in the shell is the run's own (``credentials.secret_for``
# hands it to the run), so its connections are judged with it.
_COMMAND_LINE: list[bool] = [False]


# Marks this process as a command-line run, so effective_key prefers the exported key.
def command_line_run() -> None:
    _COMMAND_LINE[0] = True


# Gives the key a route's work would use and where it is from.
# Returns: (key, "exported") in a command-line run when the route is not disconnected and an
#   exported key is set and not revoked; else (saved key, "saved"); else (None, "none"). Outside
#   a command-line run the process environment is not consulted (it does not reach page work).
#   The saved key is returned whatever the disconnection state.
# Errors: KeyError for a pid not in PROVIDERS.
def effective_key(pid: str) -> tuple[str | None, str]:
    p = PROVIDERS[pid]
    disconnected = p.env in disconnected_env_names()
    if _COMMAND_LINE[0] and not disconnected:
        from harness.runtime import credentials

        value = credentials.exported(p.env)
        if value and fingerprint(value) not in revoked_fingerprints(pid):
            return value, "exported"
    value = saved_key(p.env)
    if value:
        return value, "saved"
    return None, "none"


# Returns: The fingerprints of the route's keys a Disconnect revoked (accounts.revoked); an empty
#   set when the permissions file does not exist or cannot be stat'ed.
# Side effects: Caches every route's set in _REVOKED, keyed by the file's path, inode, mtime, size.
def revoked_fingerprints(pid: str) -> frozenset[str]:
    global _REVOKED
    from harness.providers import accounts

    path = accounts._permissions_path()
    try:
        st = path.stat()
        sig: tuple = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return frozenset()
    if _REVOKED[0] != sig:
        _REVOKED = (sig, {r: accounts.revoked(r) for r in PROVIDERS})
    return _REVOKED[1].get(pid, frozenset())


# Returns: True when value, under the provider variable env, has a revoked fingerprint for its
#   route; False for an unknown variable or an empty value.
def revoked_value(env: str, value: str | None) -> bool:
    p = BY_ENV.get(env)
    return bool(p is not None and value and fingerprint(value) in revoked_fingerprints(p.id))


_REVOKED: tuple[tuple, dict[str, frozenset[str]]] = ((), {})


# ------------------------------------------------------------------ checking

# Returns: The check results file's JSON object, or {}.
def _status_data() -> dict:
    return _read_json(provider_status_path())


# Stores a check result for the key with fingerprint fp under env in the status file (0600,
# atomic). The read-modify-write holds the status file's lock, so two results written at the
# same moment are both kept.
def _record(env: str, fp: str, result: dict) -> None:
    # (A detail given as a saying is kept as its English, with the saying beside it as "say", so
    # status() says it in the language of whoever reads it.)
    if isinstance(result.get("detail"), dict):
        result = {**result, "detail": saying_text(result["detail"], english=True),
                  "say": result["detail"]}
    with _locked(provider_status_path()):
        data = _status_data()
        entries = _section(data, "checks")
        entries[env] = {**result, "fingerprint": fp}
        _write_private(provider_status_path(), {"version": 1, "checks": entries,
                                                "verified": _section(data, "verified")})


# Returns: The fields ``names`` of the last check recorded under env ({} for none), without building
#   the rest: a check holds every model the provider lists.
def _last_check(env: str, *names: str) -> dict:
    return _NATIVE.check(provider_status_path(), env, names) or {}


# Returns: The fields ``names`` of the accepted check recorded for the key in use, or None for an
#   unknown route, no key, or no accepted list result recorded for this key's fingerprint.
def _accepted(pid: str, *names: str) -> dict | None:
    p = PROVIDERS.get(pid)
    key, _ = effective_key(pid) if p else (None, "none")
    if p is None or not key:
        return None
    last = _last_check(p.env, "fingerprint", "state", *names)
    if not last or last.get("fingerprint") != fingerprint(key) or last.get("state") != "accepted":
        return None
    return last


# Returns: The model ids the provider's list returned for the key in use, or None for an unknown
#   route, no key, or no accepted list result recorded for this key's fingerprint.
def offered(pid: str) -> frozenset[str] | None:
    ids = (_accepted(pid, "models") or {}).get("models")
    return frozenset(str(x) for x in ids) if isinstance(ids, list) else None


# Returns: The limits the provider's list gave for the key in use, {id: {"context"?,
#   "max_output"?}} (``_model_limits``); {} when ``offered`` has no list for this key.
def offered_limits(pid: str) -> dict[str, dict]:
    last = _accepted(pid, "models", "limits") or {}
    if not isinstance(last.get("models"), list) or not isinstance(last.get("limits"), dict):
        return {}
    return {str(k): dict(v) for k, v in last["limits"].items() if isinstance(v, dict)}


# Returns: The prices the provider's list gave for the key in use, {id: {"input", "output"}} in
#   USD per million tokens (``_model_prices``); {} when ``offered`` has no list for this key or
#   the list gives none.
def offered_prices(pid: str) -> dict[str, dict]:
    last = _accepted(pid, "models", "prices") or {}
    if not isinstance(last.get("models"), list) or not isinstance(last.get("prices"), dict):
        return {}
    return {str(k): {"input": float(v["input"]), "output": float(v["output"])}
            for k, v in last["prices"].items()
            if isinstance(v, dict) and isinstance(v.get("input"), int | float)
            and isinstance(v.get("output"), int | float)}


# Drops the stored check result for env (read-modify-write of the status file under its lock).
def _forget_deleted(env: str) -> None:
    with _locked(provider_status_path()):
        data = _status_data()
        entries = _section(data, "checks")
        entries.pop(env, None)
        _write_private(provider_status_path(), {"version": 1, "checks": entries,
                                                "verified": _section(data, "verified")})


# What the card says, and what to do, when a provider refused not the key but the identifiers
# saved with it (harness.providers.limits's codes).
REJECTION_REASONS = {
    "openai_organization": ("OpenAI refused the Organization ID saved with the key; correct it "
                            "or leave it empty, and save the key again."),
    "openai_project_mismatch": ("The Project ID saved with the OpenAI key is not the key's "
                                "project; correct it or leave it empty, and save the key again."),
    "anthropic_workspace_required": ("This Anthropic key needs a Workspace ID: add it under "
                                     "Advanced and save the key again."),
    "anthropic_workspace_invalid": ("Anthropic did not accept the saved Workspace ID; correct it "
                                    "and save the key again."),
    "anthropic_workspace_not_found": ("Anthropic did not accept the saved Workspace ID; correct "
                                      "it and save the key again."),
}


# Returns: One sentence for a refused key: the REJECTION_REASONS text for code, else a sentence
#   naming the provider (mentioning the region for a provider with regions).
def rejection_reason(pid: str, code: str = "") -> str:
    a = _registry.adapter(pid)
    name = a.name if a is not None else pid
    if code in REJECTION_REASONS:
        return REJECTION_REASONS[code]
    if a is not None and a.regions:
        return (f"{name} rejected the saved key; replace it, or check that its region is the "
                "one where it was made, in Settings, Models.")
    return f"{name} rejected the saved key; replace it in Settings, Models."


# Records that a provider refused the current key outside a check (an authentication error in a
# conversation turn or run).
# Inputs: where is the phrase shown ("in a run"); started_at, when given, skips the record if the
#   saved key was replaced after the work started; code is the limits code refused.
# Side effects: Writes a "rejected" result for the current key's fingerprint to the status file;
#   nothing for an unknown route or no key.
def record_rejection(pid: str, where: str,
                     started_at: float | None = None, code: str = "") -> None:
    p = PROVIDERS.get(pid)
    if p is None:
        return
    key, source = effective_key(pid)
    if not key:
        return
    entry = _entry(p.env) or {}
    if started_at is not None and source == "saved" and entry.get("saved_at", 0) > started_at:
        return          # replaced after that work started: the rejection is not this key's
    _record(p.env, fingerprint(key), {"state": "rejected", "at": time.time(), "where": where,
                                      "endpoint": "", "code": code,
                                      "reason": rejection_reason(pid, code),
                                      "detail": saying("{name} rejected the key {where}.", name=p.name,
                                                        where=where)})


# Reads the provider's own model list with the key in use: which models the key is offered and
# whether the list accepts it. A GET only: no tokens, no inference.
# Inputs: models are ids to report as listed or missing (compared without a "provider/" prefix).
# Returns: status(pid) after recording the result.
# Errors: KeyError for a pid not in PROVIDERS. Network, HTTP and JSON errors are recorded as
#   results, not raised.
# Side effects: Network: one GET to the list URL (the key's region's, or the loopback stand-in)
#   with the key's auth headers, through egress_guard.urlopen with redirects refused (a redirect
#   would carry the key elsewhere), reading at most 2 MB. Nothing is sent when the route has no
#   documented list or the region has none, and none when this instance is local-only and the
#   URL is not loopback (recorded "unavailable"). Writes the result (accepted, rejected or
#   unavailable) for the key's fingerprint to the status file; never the key.
def refresh_models(pid: str, *, models: list[str] | None = None,
                   timeout: float = 15.0) -> dict:
    p = PROVIDERS[pid]
    key, _source = effective_key(pid)
    if not key or not p.check_path:
        return status(pid)
    # The list of the key's own region, with the identifiers saved with it
    # (an OpenAI Organization or Project, an Anthropic Workspace).
    saved_with = settings_for_value(p.env, key)
    region = saved_with.get("region") or ""
    a = _registry.adapter(pid)
    if region:
        from urllib.parse import urlsplit

        listing = a.model_list_url(region)
        if not listing:
            return status(pid)
        u = urlsplit(listing)
        url = (_override_base(f"{pid}:{region}") or f"{u.scheme}://{u.netloc}") + u.path \
            + (f"?{u.query}" if u.query else "")
    else:
        url = p.check_url() + p.check_path
    req = urllib.request.Request(url, method="GET")
    for name, value in a.headers(key, saved_with).items():
        req.add_header(name, value)
    endpoint = f"GET {url}"
    result: dict
    from harness.paths import is_loopback, local_only

    if local_only() and not is_loopback(url):
        result = {"state": "unavailable", "at": time.time(), "endpoint": endpoint,
                  "detail": saying("This instance only reaches local stand-ins: the check was "
                                    "not sent.")}
        _record(p.env, fingerprint(key), result)
        return status(pid)
    from harness.runtime import egress_guard

    try:
        # A redirect is refused, never followed: it would carry the key to another address.
        if a.credential_check_url:
            from urllib.parse import urlsplit

            auth = urlsplit(a.credential_check_url)
            auth_url = (_override_base(pid) or f"{auth.scheme}://{auth.netloc}") + auth.path
            auth_req = urllib.request.Request(auth_url, method="GET", headers=a.headers(key, saved_with))
            # OpenRouter's /models is public. Only /key proves authentication;
            # no account details or balances from its answer are persisted.
            endpoint = f"GET {auth_url}"
            with egress_guard.urlopen(auth_req, timeout=timeout, redirects=False) as resp:
                auth_body = json.loads(resp.read(200_000) or b"{}")
            if not isinstance(auth_body, dict) or not isinstance(auth_body.get("data"), dict):
                raise ValueError("the credential check answer is malformed")
            endpoint = f"GET {url}"
        with egress_guard.urlopen(req, timeout=timeout, redirects=False) as resp:
            body = json.loads(resp.read(2_000_000) or b"{}")
        if not isinstance(body, dict):
            # A JSON array or scalar is no model list: handled as a malformed answer.
            raise ValueError("the model list answer is not a JSON object")  # noqa: TRY004
        ids = _model_ids(body)
        listed = [m for m in (models or []) if m.split("/", 1)[-1] in ids]
        missing = [m for m in (models or []) if m.split("/", 1)[-1] not in ids]
        result = {"state": "accepted", "at": time.time(), "endpoint": endpoint,
                  "listed": listed, "missing": missing,
                  # Every id the provider listed for this key (at most 1000): what model
                  # resolution calls "offered by the provider".
                  "models": sorted(ids)[:1000],
                  # And the limits the list gave for each (``_model_limits``).
                  "limits": _model_limits(body, set(sorted(ids)[:1000])),
                  # And the prices it gave for each, where it gives them (``_model_prices``).
                  "prices": _model_prices(body, set(sorted(ids)[:1000])),
                  "detail": saying("{name} accepted the key and returned its model list. That "
                                   "does not show access to every model or to paid usage.",
                                   name=p.name) if a.credential_check_url else
                  saying("{name}'s model list accepted the key. That does not show access to "
                         "every model or to paid usage.", name=p.name)}
    except urllib.error.HTTPError as exc:
        code = exc.code
        from harness.providers import limits
        from harness.subscription import classify

        try:
            doc = json.loads(exc.read(200_000) or b"{}")
        except (ValueError, OSError):
            doc = None
        failure = limits.classify_http(pid, code, doc) if code >= 400 else None
        if failure is not None and failure.kind == classify.AUTH:
            # The key, or an identifier saved with it (an OpenAI Organization or Project, an
            # Anthropic Workspace): what the card asks to fix.
            result = {"state": "rejected", "at": time.time(), "endpoint": endpoint,
                      "code": failure.code, "reason": rejection_reason(pid, failure.code),
                      "detail": saying("{name} rejected the key (HTTP {code}).", name=p.name,
                                       code=code)}
        elif code in (401, 403):
            result = {"state": "rejected", "at": time.time(), "endpoint": endpoint,
                      "detail": saying("{name} rejected the key (HTTP {code}).", name=p.name,
                                       code=code)}
        elif 300 <= code < 400:
            # Not followed (it would carry the key to wherever it points): the key went nowhere
            # else, and was not judged.
            result = {"state": "unavailable", "at": time.time(), "endpoint": endpoint,
                      "code": "redirect_refused",
                      "detail": saying("{name}'s endpoint answered the check with a redirect "
                                       "(HTTP {code}). A redirect is never followed with a key, "
                                       "so the key went nowhere else and was not judged; check "
                                       "the endpoint.", name=p.name, code=code)}
        else:
            result = {"state": "unavailable", "at": time.time(), "endpoint": endpoint,
                      "detail": saying("{name} did not answer the check (HTTP {code}); try "
                                       "again later. The key was not judged.", name=p.name,
                                       code=code)}
    except egress_guard.LocalOnlyRefused:
        result = {"state": "unavailable", "at": time.time(), "endpoint": endpoint,
                  "detail": saying("This instance only reaches local stand-ins: a redirect "
                                   "elsewhere was refused, and the check was not sent there.")}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        result = {"state": "unavailable", "at": time.time(), "endpoint": endpoint,
                  "detail": saying("Could not reach {name} ({why}); the key was not judged.",
                                   name=p.name, why=type(reason).__name__)}
    _record(p.env, fingerprint(key), result)
    return status(pid)


# Returns: The model items of a provider's list: body's "data" or "models" list, or Alibaba Cloud
#   Model Studio's ``output.models`` (its List models answer).
def _items(body: dict) -> list:
    out = body.get("output") if isinstance(body.get("output"), dict) else {}
    items = body.get("data") or body.get("models") or out.get("models") or []
    return items if isinstance(items, list) else []


# Returns: An item's model id: its "id", Model Studio's "model", else its "name", without a
#   "models/" prefix.
def _item_id(it: dict) -> str:
    return str(it.get("id") or it.get("model") or it.get("name") or "").removeprefix("models/")


# Returns: The ids of the dict items in the provider's list (``_items``, ``_item_id``).
# Errors: AttributeError when body is not a dict (refresh_models checks that first).
def _model_ids(body: dict) -> set[str]:
    return {_item_id(it) for it in _items(body) if isinstance(it, dict) and _item_id(it)}


# Returns: {id: {"input", "output"}} in USD per million tokens, for the listed ids in ``keep``
#   whose item gives its prices as Model Studio's list does ("prices": [{"prices": [{"type":
#   "input_token" | "output_token", "price": "2", "price_unit": "per million tokens"}],
#   "range_name"}]): the highest of each over every range (an input-length tier), so a request
#   is never priced below what it may cost. A list gives no currency; Model Studio's pricing
#   page states its prices in US dollars ("Unit price: USD/million tokens",
#   /help/en/model-studio/billing-for-model-studio); an account billed in yuan is then counted
#   higher than it is billed, never lower. Items without both prices are left out.
def _model_prices(body: dict, keep: set[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for it in _items(body):
        if not isinstance(it, dict) or _item_id(it) not in keep \
                or not isinstance(it.get("prices"), list):
            continue
        best: dict[str, float] = {}
        for rng in it["prices"]:
            for pr in ((rng or {}).get("prices") or []) if isinstance(rng, dict) else []:
                if not isinstance(pr, dict) or "per million tokens" not in str(
                        pr.get("price_unit") or ""):
                    continue
                kind = {"input_token": "input", "output_token": "output"}.get(str(pr.get("type")))
                try:
                    value = float(str(pr.get("price")))
                except ValueError:
                    continue
                if kind and value >= 0:
                    best[kind] = max(best.get(kind, 0.0), value)
        if "input" in best and "output" in best:
            out[_item_id(it)] = best
    return out


# What each provider's model list says of a model's limits, by the fields it documents:
# OpenRouter's ``context_length`` and ``top_provider.max_completion_tokens``
# (openrouter.ai/docs/api-reference/list-available-models); Anthropic's ``max_input_tokens``
# (the context window) and ``max_tokens`` (the output cap) (docs.claude.com Models API);
# Moonshot's ``context_length``. OpenAI's list carries none (id, object, created, owned_by).
CONTEXT_FIELDS = ("context_length", "max_input_tokens", "context_window")
OUTPUT_FIELDS = ("max_completion_tokens", "max_tokens", "max_output_tokens")


# Returns: A positive int, else None (a bool is not a count).
def _count(v) -> int | None:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


# Returns: {id: {"context"?, "max_output"?}} for the listed ids in ``keep`` whose list item
#   gives a limit (CONTEXT_FIELDS, OUTPUT_FIELDS, OpenRouter's ``top_provider`` first for the
#   output limit); ids with neither are left out.
def _model_limits(body: dict, keep: set[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for it in _items(body):
        if not isinstance(it, dict):
            continue
        mid = _item_id(it)
        if mid not in keep:
            continue
        top = it.get("top_provider") if isinstance(it.get("top_provider"), dict) else {}
        # Model Studio gives them in ``model_info`` (context_window, max_output_tokens).
        info = it.get("model_info") if isinstance(it.get("model_info"), dict) else {}
        it = {**info, **it}
        ctx = next((c for c in (_count(it.get(k)) for k in CONTEXT_FIELDS) if c), None) \
            or _count(top.get("context_length"))
        out_limit = _count(top.get("max_completion_tokens")) or next(
            (c for c in (_count(it.get(k)) for k in OUTPUT_FIELDS) if c), None)
        row = {k: v for k, v in (("context", ctx), ("max_output", out_limit)) if v}
        if row:
            out[mid] = row
    return out


# ------------------------------------------------------------------ status

# What status reads of a check: what it shows of one, then what it judges it by.
_SHOWN = ("at", "endpoint", "detail", "listed", "missing", "where", "code", "reason",
          "fingerprint", "state", "say")


# Describes a provider's key for a person: source, saved time, whether a key is exported in this
# process and whether it is the same key (by fingerprint), the masked key, the last check result
# for this key's fingerprint (else "unchecked"), the card fields and whether the connection's
# switch is on. Never the key itself.
# Returns: The status dict.
# Errors: KeyError for a pid not in PROVIDERS.
def status(pid: str, *, used_by: list[str] | None = None) -> dict:
    p = PROVIDERS[pid]
    key, source = effective_key(pid)
    saved = _entry(p.env) or {}
    exported = os.environ.get(p.env) or ""
    out: dict = {"id": p.id, "name": p.name, "env": p.env, "source": source,
                 "used_by": list(used_by or []), "saved_at": saved.get("saved_at"),
                 "exported_here": bool(exported),
                 # What a harness command started from the shell that started this page
                 # uses: an exported key comes first there. Compared by fingerprint, so
                 # neither key is shown.
                 "shell_source": "exported" if exported else source,
                 "exported_same": (fingerprint(exported) == fingerprint(key)
                                   if exported and key else None)}
    if not key:
        out.update(state="not_configured", masked="", check=None)
    else:
        out["masked"] = mask(key, p.prefix)
        last = _last_check(p.env, *_SHOWN)
        if last.get("fingerprint") == fingerprint(key):
            # A recorded state Haskap does not write reads as not checked.
            got = last.get("state", "unchecked")
            out.update(state=got if isinstance(got, str) and got in STATES else "unchecked", check={
                k: last.get(k) for k in _SHOWN[:-3]})
            if isinstance(last.get("say"), dict):
                out["check"]["detail"] = saying_text(last["say"]) or last.get("detail")
        else:
            out.update(state="unchecked", check=None)
    out["label"] = STATES[out["state"]]
    a = _registry.adapter(pid)
    if a is not None:
        from harness.providers import accounts

        out.update(card=a.card, card_label=a.card_label, route=a.route,
                   checkable=bool(a.check_url), notes=list(a.notes),
                   permitted=accounts.permissions().get(pid, True))
    return out


# Returns: The key in use, masked as a card shows it (mask), or "" when there is none.
# Errors: KeyError for a pid not in PROVIDERS.
def masked(pid: str) -> str:
    p = PROVIDERS[pid]
    key, _ = effective_key(pid)
    return mask(key, p.prefix) if key else ""


