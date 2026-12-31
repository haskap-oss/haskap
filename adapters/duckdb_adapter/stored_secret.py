# adapters/duckdb_adapter/stored_secret.py
# Purpose: What a secret DuckDB stored (CREATE PERSISTENT SECRET: a file of its own form) is and where it
#   reaches, for the person who decides whether DuckDB may use it (Settings > Memory): its type, its name, the
#   addresses it is for and each setting that says where or how it reaches; one Haskap does not know is named.
#   Never a value that may be a login. The file may have been made by a run that wants an address overlooked,
#   so it is read whole and strictly, as DuckDB 2.0.0 writes it, or not at all.
# Used by: adapters/duckdb_adapter/page_home.py, tests/entries/test_duckdb_page_home.py.

from __future__ import annotations

import re


# Reads a stored secret in DuckDB's own form, and nothing but it: each number in as few bytes as it takes,
# each part in its place, nothing left over. What DuckDB would read otherwise than it is read here is an error.
class _Form:
    VARCHAR, ANY, BOOLEAN, WHOLES = 25, 3, 10, (11, 12, 13, 14, 15, 18, 19, 28, 29, 30, 31, 32)
    STRUCT, LIST, MAP = 100, 101, 102
    END = b"\xff\xff"

    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, n: int) -> bytes:
        got = self.data[self.at:self.at + n]
        self.at += n
        if len(got) != n:
            raise ValueError("it ends early")
        return got

    def want(self, *parts: bytes | int) -> None:
        for part in parts:
            part = part if isinstance(part, bytes) else part.to_bytes(2, "little")
            if self.take(len(part)) != part:
                raise ValueError("it is not DuckDB's form")

    def number(self) -> int:
        n = shift = 0
        while True:
            b = self.take(1)[0]
            n, shift = n | (b & 127) << shift, shift + 7
            if not b & 128:
                break
        if shift > 70 or (shift > 7 and not b):
            raise ValueError("a number is not DuckDB's")
        return n

    def text(self) -> str:
        return self.take(self.number()).decode("utf-8")

    def flag(self) -> bool:
        b = self.take(1)[0]
        if b > 1:
            raise ValueError("a flag is not DuckDB's")
        return bool(b)

    # Returns: A type: (its number, the types in it by name).
    def type(self, deep: int = 0) -> tuple[int, dict]:
        if deep > 6:
            raise ValueError("it is too deep")
        self.want(100)
        kind, within = self.number(), {}
        if kind in (self.LIST, self.MAP):
            self.want(101, b"\1", 100, b"\4", 200)
            within[""] = self.type(deep + 1)
            self.want(self.END)
        elif kind == self.STRUCT:
            self.want(101, b"\1", 100, b"\5", 200)
            for _ in range(self.number()):
                self.want(0)
                name = self.text()
                self.want(1)
                if name in within:
                    raise ValueError("a name is there twice")
                within[name] = self.type(deep + 1)
                self.want(self.END)
            self.want(self.END)
        elif kind not in (self.VARCHAR, self.ANY, self.BOOLEAN, *self.WHOLES):
            raise ValueError("it holds what Haskap does not know")
        self.want(self.END)
        return kind, within

    # Returns: A value of type ``of`` (one of any type says its own): text, True or False, a number, a list, a
    #   dict (a map or a struct), or None.
    def value(self, of: tuple[int, dict]):
        if of[0] == self.ANY:
            self.want(100)
            of = self.type()
            if of[0] == self.ANY:
                raise ValueError("a value of no type")
        self.want(101)
        got = None
        if not self.flag():
            self.want(102)
            got = self._held(*of)
        self.want(self.END)
        return got

    def _held(self, kind: int, within: dict):
        if kind == self.VARCHAR:
            return self.text()
        if kind == self.BOOLEAN:
            return self.flag()
        if kind in self.WHOLES:
            return self.number()
        self.want(100)
        n = self.number()
        if kind == self.STRUCT:
            if n != len(within):
                raise ValueError("a part is missing")
            got = {name: self.value(of) for name, of in within.items()}
        else:
            got = [self.value(within[""]) for _ in range(n)]
        self.want(self.END)
        if kind != self.MAP:
            return got
        pairs = {}
        for x in got:
            if list(x) != ["key", "value"] or not isinstance(x["key"], str) or x["key"].lower() in map(str.lower, pairs):
                raise ValueError("a map is not DuckDB's")
            pairs[x["key"]] = x["value"]
        return pairs


# Returns: (its type, its provider, its name, the addresses it is for) of the stored secret ``form`` is at the
#   start of. Errors: ValueError when it is not one.
def _head(form: _Form) -> tuple[str, str, str, list[str]]:
    got = []
    for field in (100, 101, 102):
        form.want(field)
        got.append(form.text())
    form.want(103)
    scope = [form.text() for _ in range(form.number())]
    if not all(got):
        raise ValueError("it is no secret of DuckDB's")
    return got[0], got[1], got[2], scope


# Returns: The name of the stored secret ``data``, as DuckDB goes by. Errors: ValueError when it is not one.
def name_of(data: bytes) -> str:
    return _head(_Form(data))[2]


# Settings of a secret that say where it reaches; those that say how, whose value is shown; and those that
# are a login's own or change nothing of that, of which nothing is said. Any other is named, without its value.
_WHERE = frozenset(("host", "hostaddr", "endpoint", "url", "uri", "http_proxy", "account_name", "server", "data_path",
                    "metadata_path", "oauth2_server_uri", "warehouse", "region", "aws_region", "database", "dbname"))
_HOW = frozenset(("port", "use_ssl", "ssl_mode", "sslmode", "verify_ssl", "account_id", "type", "chain", "profile"))
_QUIET = frozenset(("password", "secret", "token", "bearer_token", "session_token", "refresh_token", "access_token",
                    "client_id", "client_secret", "tenant_id", "key_id", "user", "username", "url_style", "http_proxy_password", "http_proxy_username", "proxy_password",
                    "proxy_user_name", "refresh", "validation"))
_ENDPOINTS = frozenset(("accountname", "endpointsuffix", "blobendpoint", "dfsendpoint", "fileendpoint", "queueendpoint",
                        "tableendpoint", "blobsecondaryendpoint"))
_MOST_SAID = 40


# Returns: What the settings ``held`` of a secret say of where it reaches and how, a line each.
def _says(held: dict, before: str = "") -> list[str]:
    out = []
    for name, value in held.items():
        low, called = name.lower(), before + name
        other = low == "secret" and before.lower() == "metadata_parameters."     # (The name of another one.)
        if value in (None, "") or (low in _QUIET and not other):
            continue
        if isinstance(value, dict):
            out += _says(value, f"{called}.")
        elif low == "connection_string" and isinstance(value, str):
            # (Its parts, name=value each: of one whose name is not known, that it is there.)
            for part in filter(None, value.split(";")):
                key, _, at = part.partition("=")
                if key.lower() in _ENDPOINTS:
                    out.append(f"{called}.{key}: {_address(at)}")
                elif key.lower() not in ("accountkey", "sharedaccesssignature", "defaultendpointsprotocol"):
                    out.append(f"{called}: ?")
        elif low in _WHERE and isinstance(value, str):
            out.append(f"{called}: {_address(value)}")
        elif (low in _HOW or other) and isinstance(value, str | bool | int):
            out.append(f"{called}: {str(value).lower() if isinstance(value, bool) else value}")
        else:
            out.append(f"{called}: ?")
    return out


_TEXT = (_Form.VARCHAR, {})
_SETTINGS = {"": (_Form.STRUCT, {"key": _TEXT, "value": (_Form.ANY, {})})}


# Returns: (its type, its provider, its name, the addresses it is for, its settings by name) of the stored
#   secret ``data``. Errors: ValueError when it is not one, or not DuckDB's own form from its start to its end.
def read(data: bytes) -> tuple[str, str, str, list[str], dict]:
    form = _Form(data)
    head = _head(form)
    held = []
    # (Its settings, then the names of those DuckDB shows to nobody, which is the file's word alone.)
    for field, kind, within in ((201, form.MAP, _SETTINGS), (202, form.LIST, {"": _TEXT})):
        form.want(field, 100)
        if form.type() != (kind, within):
            raise ValueError("it is not DuckDB's form")
        form.want(101, b"\0", 102)
        held.append(form._held(kind, within))
        form.want(form.END)
    form.want(form.END)
    if form.at != len(data):
        raise ValueError("something is left over")
    return *head, held[0]


# Returns: (its type, its name, the addresses it is for and what it says of where it reaches) of the stored
#   secret ``data``. Errors: ValueError when it is not one, not read whole, or says more than a person would read.
def about(data: bytes) -> tuple[str, str, list[str]]:
    kind, provider, name, scope, held = read(data)
    where = [f"scope: {x}" for x in scope] + ([f"provider: {provider}"] if provider != "config" else []) + _says(held)
    if len(where) > _MOST_SAID:
        raise ValueError("it says too much")
    return kind, name, where


# Returns: Address ``value`` without a login in it; "?" when it may hold one that is not told apart.
def _address(value: str) -> str:
    m = re.fullmatch(r"(?:[a-z][a-z0-9+.-]*://)?(?:[^/@?#\s\\]*@)?([\w.-]+(?::[0-9]{1,5})?|\[[0-9a-f:.]+\]"
                     r"(?::[0-9]{1,5})?|/[\w./-]*)(/[\w./-]*)?([?#][^@]*)?", value, re.IGNORECASE)
    # (What follows a ? may name another host, or hold the login.)
    return (m[1] + (m[2] or "") + ("?\u2026" if m[3] else "") if m else "?") if value else ""
