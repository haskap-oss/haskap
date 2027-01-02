# harness/entries/adapter_accounts.py
# Purpose: The accounts catalog adapters bring themselves: what the person fills in once in an
#   entry's Setup, and where its service takes the key. Each is in the folder of the adapter that
#   uses it (adapters/<id>_adapter/accounts.yaml), or in adapters/_shared/accounts.yaml when more
#   than one does, so a new adapter for a new service changes nothing in Haskap's own code.
# Used by: harness.entries.accounts (ACCOUNTS), harness.entries.intercept (SERVICES).
#
# In accounts.yaml, under ``accounts:``, each with what applies to it:
#   - id: my-crm                     its name in manifests, one of its own in the whole catalog
#     name: My CRM
#     what: Reads and files your contacts.          one sentence: what connecting it is for
#     fields:                        harness.entries.accounts.Field: the variable the project reads,
#       - {env: CRM_TOKEN, label: API token}        its label (and secret, required, allows, also, file, from_afar, amount)
#     url: https://crm.example/keys  where the person gets it, and steps: [...] how
#     billed: true                   its service bills the person's own account
#     sign_in: {resource: https://mcp.crm.example/mcp, token_env: CRM_TOKEN}   in the browser instead
#                                    (a service that is no MCP server: server, its authorization
#                                    server's address, in place of resource)
#     outside: true                  no run is ever given it, only the adapter's own sender on this
#                                    computer (harness.entries.senders)
#     hosts: [api.crm.example]       where the key is sent, so a run on a machine is given a
#                                    placeholder there, never the key; and query, path, body (["/login password"]),
#                                    url_fields, conn_fields, ca_field, sign, h2, and wire
#                                    ({host, speaks, ports, port}): harness.entries.intercept.Service
#     kept_out: true                 a run on this computer is given a placeholder too, never the key
#                                    (needs hosts); and methods: [GET], the only ones it is put in for
# The same form as an account of a custom entry's own (harness.custom_entries.accounts). Its words are
# shown in the person's language when harness/ui/words/catalog has them. Never a value here.

from __future__ import annotations

import dataclasses
import re
from functools import lru_cache
from pathlib import Path

from harness.platform import native

# Reads YAML as PyYAML does, much faster (harness/platform/shared/native/src/model/yaml.rs).
_RULES = native.part("manifest")

ROOT = Path(__file__).resolve().parents[2]
_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PLAIN = frozenset({"id", "name", "what", "fields", "url", "steps", "billed", "sign_in",
                    "outside"})


# Returns: The accounts.yaml files, the shared one first, then each adapter's in name order.
def files(root: Path = ROOT) -> list[Path]:
    shared = root / "adapters" / "_shared" / "accounts.yaml"
    return [f for f in (shared, *sorted((root / "adapters").glob("*_adapter/accounts.yaml")))
            if f.is_file()]


# Returns: What a ``kind`` (a dataclass) has.
@lru_cache(maxsize=8)
def _names(kind) -> frozenset[str]:
    return frozenset(f.name for f in dataclasses.fields(kind))


# Returns: ``row`` made into ``kind`` (a dataclass), its lists as tuples.
# Errors: ValueError naming what is unknown or missing.
def _made(kind, row, where: str):
    if not isinstance(row, dict):
        raise ValueError(f"{where} is not a set of names and values")  # noqa: TRY004
    names = _names(kind)
    if set(row) - names:
        raise ValueError(f"{where} says {', '.join(sorted(set(row) - names))}, which means nothing "
                         f"here (known: {', '.join(sorted(names))})")
    try:
        return kind(**{k: tuple(v) if isinstance(v, list) else v for k, v in row.items()})
    except TypeError as exc:
        raise ValueError(f"{where}: {exc}") from exc


# Returns: (its Account, its Service or None) of one row of ``where``.
# Errors: ValueError saying what is wrong with it.
def _one(row, where: str) -> tuple:
    from harness.entries.accounts import Account, Field
    from harness.entries.intercept import Service, places
    from harness.entries.mcp_oauth import OAuth

    if not isinstance(row, dict) or not _ID.match(str(row.get("id") or "")):
        raise ValueError(f"{where}: an account has an id of small letters, digits and dashes")
    at = f"{where}: account {row['id']}"
    missing = [k for k in ("name", "what", "fields") if not row.get(k)]
    if missing:
        raise ValueError(f"{at} does not say its {' and '.join(missing)}")
    fields = tuple(_made(Field, f, f"{at}, a field") for f in row["fields"])
    oauth = _made(OAuth, row["sign_in"], f"{at}, sign_in") if row.get("sign_in") else None
    account = Account(row["id"], row["name"], row["what"], fields, row.get("url") or "",
                      tuple(row.get("steps") or ()), bool(row.get("billed")), oauth,
                      bool(row.get("outside")))
    rest = {k: v for k, v in row.items() if k not in _PLAIN}
    if "wire" in rest:
        rest["wire"] = [(w["host"], w["speaks"], tuple(w["ports"]), w.get("port") or "")
                        for w in rest["wire"]]
    service = _made(Service, rest, at) if rest else None
    try:
        bare = [b for b, p in zip(service.body, places(service.body), strict=True) if p.path is None and not p.ws] if service else []
    except ValueError as exc:
        raise ValueError(f"{at}: {exc}") from None
    if bare:
        raise ValueError(f"{at}: body says where its service takes the key, as '/login password', not only: {', '.join(bare)}")
    if service is not None and service.kept_out and (
            not (service.hosts or service.url_fields) or any(f.file for f in fields)):
        raise ValueError(f"{at} is kept out of its runs: it names its hosts, and none of its "
                         "fields is a file")
    if service is not None and service.methods and (service.h2 or service.wire):
        raise ValueError(f"{at}: methods are for a service asked over HTTP/1.1")
    return account, service


# Returns: ({id: Account}, {id: Service}) of every accounts.yaml under ``root``.
# Errors: ValueError naming the file and what is wrong, or an id two files give.
def read(root: Path = ROOT) -> tuple[dict, dict]:
    return _read(root)


# Returns: read()'s, and its errors.
@lru_cache(maxsize=4)
def _read(root: Path) -> tuple[dict, dict]:
    accounts, services, given = {}, {}, {}
    for f in files(root):
        where = str(f.relative_to(root))
        doc = _RULES.yaml(f.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or set(doc) != {"accounts"}:
            raise ValueError(f"{where}: it holds one list, accounts")
        for row in doc["accounts"] or []:
            account, service = _one(row, where)
            if account.id in given:
                raise ValueError(f"{where}: account {account.id} is also in {given[account.id]}: name "
                                 "it in the manifest alone, or move it to adapters/_shared")
            given[account.id], accounts[account.id] = where, account
            if service is not None:
                services[account.id] = service
    return accounts, services
