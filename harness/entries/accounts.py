# harness/entries/accounts.py
# Purpose: The third-party accounts catalog entries use themselves (a messaging bot's token, an
#   image or speech service's key, a site's sign-in), connected once by the person on the entry's
#   page (its Setup, shown once it is installed; a plan or run that needs one offers Connect in
#   place) and handed to an entry's run only at run time. Haskap stores
#   them as it stores provider keys: one JSON file in the settings folder, written atomically
#   with mode 0600 in a 0700 directory under a file lock, and hidden from every sandbox
#   (harness.runtime.sandbox.secret_paths). Nothing here logs or prints a value, and the page is
#   never sent one back: status carries only whether each field is set and a masked tail.
# Used by: harness.entries.manifest, harness.entries.broker, harness.entries.setup,
#   harness.entries.services,
#   harness.runtime.sandbox, harness.ui.entry_accounts_routes, harness.ui.entries_routes,
#   harness.ui.plan_runs, harness.ui.words (catalog_keys: person_texts),
#   tests/entries/test_entry_accounts.py, tests/entries/test_entry_setup.py.
#
# The API (all an adapter or another part of Haskap needs):
#   ACCOUNTS: {id: Account} every account kind Haskap knows, each from the accounts.yaml of the
#     adapter that uses it (harness.entries.adapter_accounts: add one there to offer it).
#     Account(id, name, what, fields=(Field(env, label, secret, required, allows),...), url,
#     steps, billed); a field that ``allows`` names who may use it (a bot's allowed users);
#     ``billed``: its use is billed to the person's own account, outside Haskap's spending
#     limit (BILLED_WORDS, said wherever it is shown).
#   EntryManifest.accounts (manifest `accounts: [id, ...]`): the kinds an entry can use; each must
#     be in ACCOUNTS (harness.entries.manifest checks it). EntryManifest.account_use says which
#     it needs for its main work (required, and for what) and what each optional one adds.
#   status(ids=None) -> [{"id", "name", "what", "url", "steps", "billed", "connected", "needs_who" (set
#     up but nobody allowed yet), "who" (who may use it, as saved),
#     "fields": [{"env", "label", "secret", "required", "allows", "set", "masked"}],
#     "entries": [names]}] for an entry's Setup and Connect pop-up (never a secret value);
#     ``ids``: only those.
#   uses(manifest) -> [status + {"required", "why"}]: how that entry uses each it declares.
#   shown(rows) -> rows of status() or uses() as the page shows them: their name, what, why,
#     steps and field labels in the person's language (harness.ui.words.catalog_text); the rows
#     status() and uses() give stay English. person_texts() -> [every such text], for
#     harness.ui.words.catalog_keys.
#   connected(account_id) -> bool: every required field saved.
#   fingerprint(ids) -> str: a digest of what is saved for the connected ones (never a value),
#     so a running service can be started again when its accounts change.
#   save(account_id, values: {env: value}) -> None: saves the fields given (an empty value
#     removes that field). Errors: ValueError for an unknown account or field.
#   disconnect(account_id) -> bool: removes every saved field of it.
#   pinnable(account_id), pin_where(account_id) -> "host:port", tls_pin(account_id) ->
#     (host:port, sha256) or (), trust_certificate(account_id, where, sha256),
#     forget_certificate(account_id): a database server's certificate the owner trusted by its
#     SHA-256 fingerprint for the host:port the account names (status' "certificate": {where,
#     trusted}); taken by the key gate in place of a check for its name (harness.entries.
#     key_wire), never a field, never given to a run.
#   held(account_id) -> {env: value}: one account's, for its entry's sender on this computer;
#   env_for(manifest) -> {env: value}: the saved fields of the accounts the manifest declares and
#     the person connected, for the entry's adapter to put in its run's sealed .env or its
#     environment at prepare time. The only function that returns values; an adapter must not
#     log what it gets, and should remove a file it wrote them to when the run ends.
# The HTTP API (harness.ui.entry_accounts_routes): GET /api/entry-accounts[?entry=<id>],
#   POST /api/entry-accounts/<id> {values}, POST /api/entry-accounts/<id>/disconnect,
#   POST /api/entry-accounts/<id>/certificate|trust|forget (a database server's certificate); the page's
#   Connect pop-up is entryAccountPop(account, done) in harness/ui/page/entry_setup.js.
# Used by: harness.ui.entry_accounts_routes, harness.ui.entries_routes (an entry's card), harness.entries.manifest (the declared ids), adapters/<id>_adapter/runner.py (env_for),
#   tests/entries/test_entry_accounts.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from harness.entries import adapter_accounts, mcp_oauth
from harness.entries.mcp_oauth import OAuth
from harness.paths import config_dir, guard_write
from harness.runtime import file_lock, once


@dataclass(frozen=True)
class Field:
    # The variable the entry reads it from (its own documented name).
    env: str
    label: str
    # A secret is masked in status; a plain setting (a user id, a channel) is shown as saved.
    secret: bool = True
    required: bool = True
    # Who may use it (a bot's allowed users): a plain setting naming the people it answers. A
    # bot whose other fields are saved but not this one is set up with nobody allowed, so it is
    # not connected and nothing it serves runs (harness.entries.services says so).
    allows: bool = False
    # Other variables the same value is read from by other entries' tools (one key entered once,
    # given under each name: Keywords Everywhere's KEYWORDS_EVERYWHERE_API_KEY and claude-seo's
    # KEYWORDSEVERYWHERE_API_KEY).
    also: tuple[str, ...] = ()
    # Its value is a file's content (a Google service account's JSON), pasted once: a run is
    # given it as a private file in its own folder, the variable naming its path
    # (harness.entries.run), never as the variable's value.
    file: bool = False
    # Asked for only once Haskap may be reached from another device (harness.runtime.remote_access
    # .offered): what it is for is off for everyone until then, so it is not shown nor taken.
    from_afar: bool = False

    # Returns: Whether the person is asked for it now.
    def asked(self) -> bool:
        from harness.runtime import remote_access

        return not self.from_afar or remote_access.offered()


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    # One sentence: what connecting it lets an entry do.
    what: str
    fields: tuple[Field, ...]
    # Where the person gets the token or key.
    url: str = ""
    steps: tuple[str, ...] = ()
    # Whether its service bills the person's own account for what an entry uses (a picture, a
    # voice, cloud compute, an order), outside Haskap's spending limit (Haskap's grant never
    # pays for it): said on its row, in the entry's risk and beside a run's limit when the run
    # uses it (BILLED_WORDS).
    billed: bool = False
    # How it signs in when its service takes no pasted token (a remote MCP server's OAuth:
    # harness.entries.mcp_oauth). Its token field is then filled by the sign-in, never pasted;
    # its other fields (the person's own OAuth client, where the service registers none) are
    # filled in first.
    oauth: OAuth | None = None
    # Whether its values never go to a run at all, only to the entry's own sender on this computer
    # (harness.entries.senders), which does the few requests it is for (claude-seo's Google Ads
    # account): env_for and files_for leave it out, ``held`` gives it to the sender.
    outside: bool = False


# What a billed account's row, an entry's risk and a run's limit say of it.
BILLED_WORDS = "billed to your account, outside your spending limit"


# Every account kind by id, from the adapters' accounts.yaml (harness.entries.adapter_accounts), where the account of its own a custom entry declares is found
# by its id too (custom-<folder>.<name>: harness.custom_entries.accounts), and the tool servers a task
# of the person's named (mcp-<...>: harness.entries.named_servers). What goes through every
# kind (its values, its length) meets only the ones above.
class _Kinds(dict):
    def __missing__(self, key):
        a = self._own(key)
        if a is None:
            raise KeyError(key)
        return a

    def __contains__(self, key) -> bool:
        return dict.__contains__(self, key) or self._own(key) is not None

    def get(self, key, default=None):
        a = dict.get(self, key)
        a = self._own(key) if a is None else a
        return default if a is None else a

    # Returns: The custom entry's own account ``key``, or the named tool server's, or None.
    @staticmethod
    def _own(key):
        if isinstance(key, str) and key.startswith("mcp-"):
            from harness.entries import named_servers

            return named_servers.account(key)
        if not isinstance(key, str) or not key.startswith("custom-"):
            return None
        from harness.custom_entries import accounts as own

        return own.account(key)


ACCOUNTS: dict[str, Account] = _Kinds(adapter_accounts.read()[0])


# Returns: The file the accounts are kept in (hidden from every sandbox).
def store_path() -> Path:
    if _STORE:
        return _STORE[-1]
    return config_dir() / "entry-accounts.json"


# The accounts store this process reads in place of the person's (use_store), or none.
_STORE: list[Path] = []


# Makes this process read its accounts from ``path``: on a saved machine run from Windows,
# Haskap's Linux side there (harness.machines.vm_guest) reads the run's own store, whose keys are
# placeholders (harness.machines.vm_session: the keys stay on the computer the run belongs to).
def use_store(path: Path) -> None:
    _STORE[:] = [Path(path)]


def _read() -> dict:
    return once.of(_read_store)


def _read_store() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    return {k: {f: v for f, v in d.items() if isinstance(v, str)}
            for k, d in (accounts or {}).items() if isinstance(d, dict)}


def _write(accounts: dict) -> None:
    path = store_path()
    guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"accounts": accounts}, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _locked():
    lock = store_path().with_suffix(".lock")
    guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        os.chmod(lock, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


def _account(account_id: str) -> Account:
    a = ACCOUNTS.get(account_id)
    if a is None:
        raise ValueError(f"no such account: {account_id!r}")
    return a


# Returns: Whether every required field of ``account_id`` is saved.
def connected(account_id: str) -> bool:
    saved = _read().get(account_id, {})
    return all(saved.get(f.env) for f in _account(account_id).fields if f.required)


# Saves ``values`` ({env: value}) for ``account_id``: each given field set, an empty one removed.
# Errors: ValueError for an unknown account or a field it does not have.
def save(account_id: str, values: dict[str, str]) -> None:
    a = _account(account_id)
    known = {f.env for f in a.fields
             if (a.oauth is None or f.env != a.oauth.token_env) and f.asked()}
    bad = [k for k in values if k not in known]
    if bad:
        raise ValueError(f"{a.name} has no field {bad[0]!r}")
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        for k, v in values.items():
            v = str(v or "").strip()
            if v:
                mine[k] = v
            else:
                mine.pop(k, None)
        # (A certificate trusted for the server it named before is not for another.)
        if mine.get(_PIN_AT) and mine[_PIN_AT] != pin_where(account_id, mine):
            mine.pop(_PIN, None)
            mine.pop(_PIN_AT, None)
        if mine:
            data[account_id] = mine
        else:
            data.pop(account_id, None)
        _write(data)


# Removes every saved field of ``account_id``. Returns: whether anything was saved.
def disconnect(account_id: str) -> bool:
    _account(account_id)
    with _locked():
        data = _read()
        had = data.pop(account_id, None) is not None
        if had:
            _write(data)
    return had


# Removes everything saved for the accounts whose id starts with ``prefix`` (a removed custom
#   entry's own ones).
def forget_all(prefix: str) -> None:
    if not prefix or not store_path().is_file():
        return
    with _locked():
        data = _read()
        gone = [k for k in data if k.startswith(prefix)]
        for k in gone:
            data.pop(k)
        if gone:
            _write(data)


# ---- A database server's certificate trusted by its fingerprint
#
# A PostgreSQL or MySQL server whose certificate cannot be checked for its name (a self-signed
# one) is given the password only by a scramble, or not at all (harness.entries.key_wire). The
# person may trust that server's certificate itself: its SHA-256 fingerprint (of the server's
# own certificate, DER) kept with the account under the host:port it was looked up at
# (_tls_pin, _tls_pin_at: never a field, so never given to a run, nor set by save()), and used
# only while the account still names that host and port. Only the owner sets or forgets it,
# through the page (harness.ui.entry_accounts_routes); a run never can (the store is hidden from
# every sandbox).

_PIN, _PIN_AT = "_tls_pin", "_tls_pin_at"


# Returns: Whether ``account_id``'s server certificate can be trusted by its fingerprint (its
#   service is reached by PostgreSQL's or MySQL's own protocol).
def pinnable(account_id: str) -> bool:
    from harness.entries.intercept import SERVICES

    svc = SERVICES.get(account_id)
    return bool(svc and any(w[1] in ("postgres", "mysql") for w in svc.wire))


# Returns: "host:port" of the server ``account_id``'s saved settings ``mine`` name (as the key
#   gate reaches it: harness.entries.intercept._wires), or "" when it names none or cannot be
#   pinned.
def pin_where(account_id: str, mine: dict | None = None) -> str:
    from harness.entries.intercept import SERVICES, _wires

    if not pinnable(account_id):
        return ""
    if mine is None:
        mine = _read().get(account_id, {})
    got = [f"{h}:{p}" for h, p, proto in _wires(SERVICES[account_id], mine)
           if h and proto in ("postgres", "mysql")]
    return got[0] if len(got) == 1 else ""


# Returns: ``text``, a SHA-256 fingerprint as 64 hex digits (with or without colons or spaces,
#   either case), as 64 lowercase hex digits. Errors: ValueError for anything else.
def pin_digits(text: str) -> str:
    got = re.sub(r"[\s:]", "", str(text or "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", got):
        raise ValueError("not a SHA-256 fingerprint")
    return got


# Returns: SHA-256 fingerprint ``digits`` (64 hex digits) as people compare it: AB:CD:...
def pin_shown(digits: str) -> str:
    return ":".join(digits[i:i + 2] for i in range(0, len(digits), 2)).upper()


# Returns: (host:port, 64 hex digits) of the server certificate trusted for ``account_id``
#   while the account still names that host:port; () for none.
def tls_pin(account_id: str, mine: dict | None = None) -> tuple[str, str]:
    if mine is None:
        mine = _read().get(account_id, {})
    at, pin = mine.get(_PIN_AT, ""), mine.get(_PIN, "")
    if not at or not re.fullmatch(r"[0-9a-f]{64}", pin) or at != pin_where(account_id, mine):
        return ()
    return at, pin


# Trusts the server certificate of SHA-256 fingerprint ``sha256`` for ``account_id`` at
# ``where`` (host:port), which must be where its saved settings name now. Errors: ValueError for
# an account that cannot be pinned, one naming no server or another one, or a fingerprint that
# is not one.
def trust_certificate(account_id: str, where: str, sha256: str) -> None:
    _account(account_id)
    if not pinnable(account_id):
        raise ValueError("its server's certificate cannot be trusted here")
    digits = pin_digits(sha256)
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        now = pin_where(account_id, mine)
        if not now:
            raise ValueError("it names no server yet")
        if where != now:
            raise ValueError("it names another server now")
        mine[_PIN_AT], mine[_PIN] = now, digits
        data[account_id] = mine
        _write(data)


# Forgets the server certificate trusted for ``account_id``. Returns: whether one was.
def forget_certificate(account_id: str) -> bool:
    _account(account_id)
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        had = bool(mine.pop(_PIN, None)) | bool(mine.pop(_PIN_AT, None))
        if had:
            if mine:
                data[account_id] = mine
            else:
                data.pop(account_id, None)
            _write(data)
    return had


def _masked(value: str) -> str:
    return "…" + value[-4:] if len(value) >= 12 else "…"


# Returns: The accounts Haskap knows of ``ids``, each once, in ACCOUNTS' order.
def _known(ids) -> list[Account]:
    at = once.of(_places)
    return [ACCOUNTS[i] for i in sorted({i for i in ids if i in at}, key=at.__getitem__)]


# Returns: {account id: its place in ACCOUNTS}.
def _places() -> dict[str, int]:
    return {i: n for n, i in enumerate(ACCOUNTS)}


# Returns: Each account's status (never a value): its kind, connected, its fields (set or not,
#   a masked tail for a secret, the value of a plain setting) and the catalog entries that can
#   use it; only ``ids`` when given (an entry's declared accounts).
def status(ids=None) -> list[dict]:
    saved = _read()
    users = once.of(_users)
    out = []
    # (The custom entries' own accounts, and the tool servers named, after the kinds Haskap knows.)
    own = [i for i in (users if ids is None else ids) if i.startswith(("custom-", "mcp-"))]
    known = ACCOUNTS.values() if ids is None else _known(ids)
    for a in [*known, *(x for x in map(ACCOUNTS.get, own) if x is not None)]:
        mine = saved.get(a.id, {})
        allows = [f for f in a.fields if f.allows]
        out.append({
            "id": a.id, "name": a.name, "what": a.what, "url": a.url, "steps": list(a.steps),
            "billed": a.billed,
            "connected": all(mine.get(f.env) for f in a.fields if f.required),
            # Set up but with nobody allowed yet: its other required fields saved, not who may
            # use it.
            "needs_who": bool(allows) and all(mine.get(f.env) for f in a.fields
                                              if f.required and not f.allows)
            and not all(mine.get(f.env) for f in allows),
            # Who may use it, as saved (a plain setting, never a secret).
            "who": [w.strip() for f in allows for w in str(mine.get(f.env) or "").split(",")
                    if w.strip()],
            # Signed in with OAuth (Sign in on its Setup), not a pasted token, and when its last
            # sign-in ended (0 for none: harness.entries.mcp_oauth).
            "oauth": a.oauth is not None,
            "signed_in_at": _float(mine.get("_oauth_signed_in")) if a.oauth is not None else 0,
            "fields": [{"env": f.env, "label": f.label, "secret": f.secret, "file": f.file,
                        "required": f.required, "allows": f.allows, "set": bool(mine.get(f.env)),
                        "masked": (_masked(mine[f.env]) if f.secret else mine[f.env])
                        if mine.get(f.env) else ""} for f in a.fields
                       if (a.oauth is None or f.env != a.oauth.token_env) and f.asked()],
            "entries": users.get(a.id, []),
            # A database server's certificate trusted by its fingerprint (None for an account
            # that has no such server): where its settings name it, and the one trusted there.
            "certificate": ({"where": pin_where(a.id, mine),
                             "trusted": pin_shown(tls_pin(a.id, mine)[1])
                             if tls_pin(a.id, mine) else ""}
                            if pinnable(a.id) else None)})
    return out


# Returns: ``v`` as a number (0.0 for none or one that is not).
def _float(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# Returns: {account id: [names of the listed entries, and of the person's custom ones, that
#   declare it]}.
def _users() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        from harness.custom_entries import registry as custom
        from harness.entries import named_servers, registry

        named = named_servers.every()
        for e in (*registry.entries().values(), *custom.entries().values()):
            for i in (*e.manifest.accounts, *named.get(e.id, ())):
                out.setdefault(i, []).append(e.manifest.name)
    except ValueError:
        pass
    return out


# Returns: A digest of what is saved for those of ``ids`` that are connected (never a value: a
#   sha256 over them), which changes when one is connected, changed or disconnected; a running
#   service started with another digest is started again with the new set
#   (harness.entries.services).
def fingerprint(ids) -> str:
    import hashlib

    saved = _read()
    doc = {}
    for i in sorted(ids or ()):
        a = ACCOUNTS.get(i)
        mine = saved.get(i, {})
        if a is not None and all(mine.get(f.env) for f in a.fields if f.required):
            doc[i] = {f.env: mine[f.env] for f in a.fields if mine.get(f.env)}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


# Returns: {env: value} of the connected account ``account_id`` for an entry's own sender on this
#   computer (Account.outside), its sign-in refreshed when little of it is left; {} when it is not
#   connected. Never for what goes into a run.
def held(account_id: str) -> dict[str, str]:
    a = ACCOUNTS.get(account_id)
    if a is not None and a.oauth is not None:
        mcp_oauth.fresh(account_id)
    mine = _read().get(account_id, {})
    if a is None or not all(mine.get(f.env) for f in a.fields if f.required):
        return {}
    return {f.env: mine[f.env] for f in a.fields if mine.get(f.env)}


# Returns: {env: value} of the connected accounts ``manifest`` declares, for its run only (none of
#   an account kept outside every run: Account.outside).
def env_for(manifest) -> dict[str, str]:
    saved = _read()
    out: dict[str, str] = {}
    for i in getattr(manifest, "accounts", ()) or ():
        a = ACCOUNTS.get(i)
        # A signed-in account's access token refreshed first when little of it is left.
        if a is not None and a.oauth is not None and mcp_oauth.fresh(i):
            saved = _read()
        mine = saved.get(i, {})
        if a is None or a.outside or not all(mine.get(f.env) for f in a.fields if f.required):
            continue
        out.update({f.env: mine[f.env] for f in a.fields if mine.get(f.env) and not f.file})
        out.update({alias: mine[f.env] for f in a.fields if mine.get(f.env) and not f.file
                    for alias in f.also})
    # Its remote MCP servers' Basic credentials (manifest pack.remote_mcp basic_user_env), made
    # here for the run: "Basic <base64(login:password)>".
    pack = getattr(manifest, "pack", None)
    for r in (getattr(pack, "remote_mcp", None) or {}).values():
        if r.basic_user_env and out.get(r.basic_user_env) and out.get(r.token_env):
            from base64 import b64encode

            from harness.entries.manifest import basic_auth_env

            pair = f"{out[r.basic_user_env]}:{out[r.token_env]}".encode()
            out[basic_auth_env(r.token_env)] = "Basic " + b64encode(pair).decode()
    return out


# Returns: {variable: the file's content} of the connected accounts ``manifest`` declares whose
#   field is a file (Field.file), for its run only: written there as a private file.
def files_for(manifest) -> dict[str, str]:
    saved = _read()
    out: dict[str, str] = {}
    for i in getattr(manifest, "accounts", ()) or ():
        a = ACCOUNTS.get(i)
        mine = saved.get(i, {})
        if a is None or a.outside or not all(mine.get(f.env) for f in a.fields if f.required):
            continue
        out.update({f.env: mine[f.env] for f in a.fields if f.file and mine.get(f.env)})
    return out


# Returns: How manifest ``m`` uses each account it declares, with its status (never a value):
#   [{**status(...)[i], "required" (it cannot do its main work without it), "why" (the
#   feature a required one is needed for, or what an optional one adds)}], the required ones
#   first, then the optional ones in the order the manifest declares them.
def uses(m) -> list[dict]:
    from harness.entries import named_servers

    declared = (*(getattr(m, "accounts", ()) or ()), *named_servers.of(getattr(m, "id", "")))
    if not declared:
        return []
    got = {a["id"]: a for a in status(declared)}
    out = []
    for i in declared:
        use = (getattr(m, "account_use", None) or {}).get(i)
        a = got.get(i)
        if a is None:
            continue
        out.append({**a, "required": bool(use is not None and use.required),
                    "why": (use.why if use is not None and use.why else a["what"])})
    return sorted(out, key=lambda a: not a["required"])


# Returns: Whether account name ``name`` is words for a person ("Telegram bot", "Your own MCP
#   server"), not a product's name alone ("Ahrefs", "Amplitude (EU)", "promptfoo Cloud"): more
#   than one word, one after the first a plain lower-case word.
def _name_is_words(name: str) -> bool:
    words = str(name or "").split()
    return len(words) > 1 and any(w.isalpha() and w[:1].islower() for w in words[1:])


# Returns: Whether field ``f``'s label is words for a person: not its variable's name with
#   spaces (the CLIs' "Ahrefs Api Key", made from AHREFS_API_KEY), nor one name of the
#   service's own ("SecretId").
def _label_is_words(f: Field) -> bool:
    import re

    label = str(f.label or "").strip()
    return bool(label) and label != f.env.replace("_", " ").title() \
        and not re.fullmatch(r"[A-Za-z]+[a-z][A-Z]\w*", label)


# Returns: Every text of the accounts a person reads on the page, each once (spaces folded):
#   each one's name when it is words (_name_is_words), what it does, its fields' labels that
#   are words (_label_is_words) and its setup steps. Not variable names, URLs or ids.
#   (harness.ui.words.catalog_keys lists them among the catalog's texts; shown says them.)
def person_texts() -> list[str]:
    from harness.entries import named_servers

    out: dict[str, None] = dict.fromkeys(named_servers.TEXTS)
    for a in ACCOUNTS.values():
        texts = [a.name if _name_is_words(a.name) else "", a.what,
                 *(f.label for f in a.fields if _label_is_words(f)), *a.steps]
        for t in texts:
            t = " ".join(str(t or "").split())
            if t:
                out.setdefault(t, None)
    return list(out)


# Returns: Rows of status() or uses() as the page shows them, each a copy: their name (when it
#   is words), what, why, steps and field labels in the person's language
#   (harness.ui.words.catalog_text: the catalog catalogue's translation, else the English);
#   ids, variable names, URLs and every other key as they are. The rows status() and uses()
#   return stay English: what matches, models and logs read.
def shown(rows) -> list[dict]:
    from harness.ui.words import catalog_text

    out = []
    for row in rows or ():
        r = dict(row)
        known = ACCOUNTS.get(str(r.get("id") or ""))
        if r.get("name") and _name_is_words(r["name"]):
            r["name"] = catalog_text(r["name"])
        for k in ("what", "why"):
            if r.get(k):
                r[k] = catalog_text(r[k])
        if r.get("steps"):
            r["steps"] = [catalog_text(s) for s in r["steps"]]
        if r.get("fields"):
            fields = {f.env: f for f in known.fields} if known is not None else {}
            r["fields"] = [{**f, "label": catalog_text(f["label"])}
                           if f.get("label") and (f.get("env") not in fields
                                                  or _label_is_words(fields[f["env"]]))
                           else f for f in r["fields"]]
        out.append(r)
    return out
