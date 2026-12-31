# harness/custom_entries/accounts.py
# Purpose: The accounts of its own a custom entry declares (a service Haskap has no account kind
#   for), as the accounts every entry uses: connected in its Setup, kept in the same private
#   store, given to its runs by the same rules.
# Used by: harness.custom_entries.manifest, harness.entries.accounts (ACCOUNTS, for an id that
#   starts with "custom-"), harness.entries.intercept (SERVICES, the same).
#
# In a manifest, among ``accounts``, beside the names of the kinds Haskap knows:
#   - id: my-crm                    its short name
#     name: My CRM
#     what: Reads and files its contacts.
#     fields: [{env: CRM_TOKEN, label: API token}]      as harness.entries.accounts.Field
#     hosts: [api.crm.example]      where the key is sent (and query, body, path, url_fields,
#                                   sign, h2: harness.entries.intercept.Service), so that a run on
#                                   a machine is given a placeholder there, never the key
#     sign_in: {resource: https://mcp.crm.example/mcp}  signs in in the browser instead
# Its id everywhere else is custom-<the entry's folder>.<its short name>, so no account of one
# entry is ever another's. The values are never here, in its folder or in what is shared.

from __future__ import annotations

import contextlib
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from harness.custom_entries.refusals import CustomRefused
from harness.runtime.typed import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
    refusals,
)

if TYPE_CHECKING:
    from harness.entries.intercept import Service

_ID = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_ENV = r"^[A-Z][A-Z0-9_]{0,63}$"
_HOST = r"^(\*\.)?(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# A value of the account, as harness.entries.accounts.Field.
class OwnField(_Strict):
    env: str = Field(pattern=_ENV)
    label: str = Field(min_length=2, max_length=160)
    secret: bool = True
    required: bool = True
    allows: bool = False
    also: tuple[str, ...] = Field(default=(), max_length=8)
    file: bool = False


# Its sign-in in the browser, as harness.entries.mcp_oauth.OAuth: ``token_env`` is its first
# field's when it is left out; a ``resource`` (an MCP server) or a ``server`` (the service's own
# authorization server) is named.
class SignIn(_Strict):
    resource: str = Field(default="", pattern=r"^(https://[^\s\"'<>]{4,400})?$")
    server: str = Field(default="", pattern=r"^(https://[^\s\"'<>]{4,400})?$")
    authorize: str = Field(default="", max_length=400)
    token_env: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")
    scope: str = Field(default="", max_length=600)
    client_id_env: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")
    client_secret_env: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")


# An account of its own as the manifest declares it.
class OwnAccount(_Strict):
    id: str = Field(pattern=_ID.pattern)
    name: str = Field(min_length=2, max_length=60)
    what: str = Field(min_length=5, max_length=300)
    fields: tuple[OwnField, ...] = Field(min_length=1, max_length=40)
    url: str = Field(default="", pattern=r"^(https://[^\s\"'<>]{4,400})?$")
    steps: tuple[str, ...] = Field(default=(), max_length=12)
    billed: bool = False
    sign_in: SignIn | None = None
    hosts: tuple[str, ...] = Field(default=(), max_length=64)
    query: tuple[str, ...] = ()
    body: tuple[str, ...] = ()
    path: tuple[str, ...] = ()
    url_fields: tuple[str, ...] = ()
    sign: str = Field(default="", pattern=r"^(sigv4|tc3|jwt)?$")
    h2: bool = False

    @model_validator(mode="after")
    def _sound(self) -> OwnAccount:
        from harness.entries.manifest import _TOOL_ENV_REFUSED, MODEL_HOSTS

        names = [n for f in self.fields for n in (f.env, *f.also)]
        if len(set(names)) != len(names):
            raise ValueError("it names a variable twice")
        bad = [n for n in names if not re.match(_ENV, n) or n in _TOOL_ENV_REFUSED
               or n.startswith(("HASKAP_", "LD_", "DYLD_", "PYTHON", "NODE_"))
               or n.endswith("_PROXY")]
        if bad:
            raise ValueError(f"{', '.join(bad)} is not a variable that holds an account's key")
        wrong = [h for h in self.hosts if not re.match(_HOST, h) or h in MODEL_HOSTS]
        if wrong:
            raise ValueError(f"hosts are plain host names, never a model provider's: {wrong}")
        if any(p.count("{}") != 1 or not p.startswith("/") for p in self.path):
            raise ValueError("path is where the key is in an address, as /bot{}/")
        given = {self.sign_in.token_env, self.sign_in.client_id_env,
                 self.sign_in.client_secret_env} if self.sign_in else set()
        if (given | set(self.url_fields)) - {"", *names}:
            raise ValueError("sign_in and url_fields name variables it does not have")
        if self.sign_in and not (self.sign_in.resource or self.sign_in.server):
            raise ValueError("sign_in names the MCP server (resource) or the authorization "
                             "server (server) it signs in to")
        return self


# One account of its own: the account as Haskap uses it (under its short name) and where its
# service takes its key.
@dataclass(frozen=True)
class Own:
    account: object
    service: Service


# Returns: (the names the manifest declares, in its order; {short name: Own} of its own ones).
# Errors: CustomRefused for one that is neither a kind Haskap knows nor a sound one of its own.
def declared(rows) -> tuple[list[str], dict[str, Own]]:
    if not rows:
        return [], {}
    from harness.entries import accounts as known
    from harness.entries.intercept import Service
    from harness.entries.mcp_oauth import OAuth

    def refuse(why: str):
        raise CustomRefused("Its manifest cannot be used: {why}.", why=f"accounts: {why}"[:500])

    if not isinstance(rows, (list, tuple)):
        refuse("a list of names, and of accounts of its own")
    names, own = [], {}
    for row in rows:
        if isinstance(row, str):
            if row.startswith("custom-") or row not in known.ACCOUNTS:
                refuse(f"Haskap knows no account “{row[:60]}”: declare it as one of its own, "
                       "with its name, what it is for and its fields")
            names.append(row)
            continue
        try:
            a = OwnAccount.model_validate(row)
        except (*refusals(), RecursionError) as exc:
            from harness.custom_entries.manifest import _said

            refuse(_said(exc))
        if a.id in known.ACCOUNTS or a.id in own:
            refuse(f"“{a.id}” is the name of another account")
        oauth = None
        if a.sign_in is not None:
            oauth = OAuth(resource=a.sign_in.resource, server=a.sign_in.server,
                          authorize=a.sign_in.authorize,
                          token_env=a.sign_in.token_env or a.fields[0].env,
                          scope=a.sign_in.scope, client_id_env=a.sign_in.client_id_env,
                          client_secret_env=a.sign_in.client_secret_env)
        own[a.id] = Own(
            known.Account(a.id, " ".join(a.name.split()), " ".join(a.what.split()),
                          tuple(known.Field(**f.model_dump()) for f in a.fields),
                          a.url, tuple(" ".join(s.split())[:400] for s in a.steps), a.billed,
                          oauth),
            Service(hosts=a.hosts, query=a.query, body=a.body, path=a.path,
                    url_fields=a.url_fields, sign=a.sign, h2=a.h2))
        names.append(a.id)
    if len(set(names)) != len(names):
        refuse("one is named twice")
    return names, own


# Returns: The id of entry ``slug``'s own account ``name`` everywhere outside its manifest.
def account_id(slug: str, name: str) -> str:
    return f"custom-{slug}.{name}"


# Returns: ``data`` (an authored manifest) with every place that names an account of its own
#   (``own``) naming it by its id for entry ``slug``. ``data`` is not changed.
def renamed(data: dict, own: dict[str, Own], slug: str) -> dict:
    from harness.runtime.data_copy import deepcopy

    out = deepcopy(data)
    if not own:
        return out

    def one(v):
        return account_id(slug, v) if isinstance(v, str) and v in own else v

    # Renames the names in list ``key`` of ``at``, or the keys of mapping ``key``.
    def within(at, key: str) -> None:
        got = at.get(key) if isinstance(at, dict) else None
        if isinstance(got, list):
            at[key] = [one(v) for v in got]
        elif isinstance(got, dict):
            at[key] = {one(k): v for k, v in got.items()}
        elif isinstance(got, str):
            at[key] = one(got)

    within(out, "accounts")
    within(out, "account_use")
    net = out.get("network")
    within(net, "on_request")
    for row in (net.get("inbound") or []) if isinstance(net, dict) else []:
        within(row, "account")
    points = out.get("entry_points")
    for p in points if isinstance(points, list) else []:
        within(p, "service_accounts")
    install = out.get("install")
    data_sets = install.get("optional_data") if isinstance(install, dict) else None
    for row in data_sets.values() if isinstance(data_sets, dict) else []:
        within(row, "account")
    pack = out.get("pack")
    if isinstance(pack, dict):
        for name, key in (("mcp", "by_account"), ("remote_mcp", "account")):
            rows = pack.get(name)
            for row in rows.values() if isinstance(rows, dict) else []:
                within(row, key)
        programs = pack.get("own_programs")
        for row in programs if isinstance(programs, list) else []:
            within(row, "account")
    return out


# The own accounts of the entry whose manifest is being checked now, before the entry is one that
# can be looked up ({id: Own}).
_NOW: ContextVar[dict | None] = ContextVar("haskap_custom_accounts", default=None)


# While the block runs, entry ``slug``'s own accounts (``own``) are known by their ids.
@contextlib.contextmanager
def declaring(slug: str, own: dict[str, Own]):
    token = _NOW.set({**(_NOW.get() or {}), **{account_id(slug, k): v for k, v in own.items()}})
    try:
        yield
    finally:
        _NOW.reset(token)


# Returns: The own account of a custom entry with id ``i`` (custom-<folder>.<name>), or None: of
#   an entry the person approved, one whose checks run now, or the one being read.
def _own(i) -> Own | None:
    if not isinstance(i, str) or not i.startswith("custom-") or "." not in i:
        return None
    got = (_NOW.get() or {}).get(i)
    if got is not None:
        return got
    from harness.custom_entries import registry

    entry_id, _, name = i.partition(".")
    e = registry.get(entry_id)
    return e.own_accounts.get(name) if e is not None else None


# Returns: That account as harness.entries.accounts uses one, under its id, or None.
def account(i):
    from dataclasses import replace

    got = _own(i)
    return replace(got.account, id=i) if got is not None else None


# Returns: Where the service of account ``i`` takes its key (harness.entries.intercept), or None.
def service(i) -> Service | None:
    got = _own(i)
    return got.service if got is not None and (got.service.hosts or got.service.url_fields) \
        else None


# Forgets every value saved for entry ``slug``'s own accounts: it is no entry any more, and
#   another one in a folder of that name must not find them.
def forget(slug: str) -> None:
    from harness.entries import accounts as known

    known.forget_all(f"custom-{slug}.")
