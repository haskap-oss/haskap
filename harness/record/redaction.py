# harness/record/redaction.py
# Purpose: Removes secrets from what a person is shown or asked to hand over.
# Used by: harness.context.project_sources, harness.haskap_agents.activity,
#   harness.providers.search.{query_guard,refusals}, harness.runtime.credentials,
#   harness.ui.server.
# One module for every place that makes a record readable outside the run directory:
# the troubleshooting report, the raw records the page opens on request, a tool call's
# output. Beyond the secret
# scan's own patterns (harness.checks.secrets), applied to strings, it finds: a
# Z.ai key (<hex id>.<secret>), short `sk-` keys, an `hx-` grant token the egress proxy
# gives a run, Authorization, cookie and session headers (under the current and the
# earlier product name), `NAME=value` environment assignments with unquoted values, a
# `#setup=` link, URL secrets and OAuth codes, private key blocks, quoted assignments
# inside JSON strings (`password = \"...\"`), sign-in codes however a mail writes them
# (a standalone 4-8 digit group in a string about signing in, unless _keeps_digits
# judges it a count, id, port, version, date or error code), session and cookie ids,
# the stored owner password hash (`scrypt$...`), any value under a key that says it is a
# secret (secret_key), and every secret this process holds, removed by exact value.
# Redactor.value walks the structure and replaces text inside strings, so the result
# has the same shape as the input: nothing is serialized and re-parsed, so a match cannot
# break the document and a damaged record cannot stop a report.
# The rules themselves are in Rust (harness/platform/shared/native/src/record/redaction.rs).
# Limits: text that matches none of these (a password written in prose, a secret in the
# project's code that matches no pattern) is not found. Reports name how many values
# each rule removed, so the claim is checkable. Standard library only at import; the
# secret stores are read lazily, only to learn values to remove.

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Iterable

from harness.platform import native

_native = native.part("redaction")
# Values this short are not worth (and would be unsafe) to replace by exact
# match: "abc" is everywhere.
MIN_KNOWN = 8

# Replaces secrets in text and in nested records: Redactor(known) with the exact secret values
#   to remove (shorter than MIN_KNOWN are ignored); with sign_in_lines=True digit groups count as
#   sign-in codes only on a line about signing in. text(s), value(obj) (names decide too) and
#   free_text(obj) (they do not) give what was passed without its secrets; `counts` maps each
#   rule's name to how many values it replaced (never the values), summary() says the same.
Redactor = _native.Redactor

# secret_key(key) -> whether a key name says its value is a secret (api_key, password, token, ...),
#   compared lowercase with "-" and spaces as "_", and not a digest, id or token count.
secret_key = _native.secret_key


# Collects every secret value this process can name, to be removed by exact match: the
#   secrets harness.runtime.credentials holds and has withdrawn, credential environment
#   variables, keys saved from the connections page (harness.runtime.provider_keys), the
#   mail account's sign-in credential (harness.access.config), the connected GitHub
#   token (harness.github.auth), and `extra` (the owner session a report is made for).
# Returns: The values of at least MIN_KNOWN characters, longest first. A store that
#   cannot be read contributes nothing (any exception is suppressed), so a report is never
#   refused for it. Callers use the values only to build a Redactor.
def known_secrets(extra: Iterable[str] = ()) -> tuple[str, ...]:
    import os

    found: set[str] = {v for v in extra if isinstance(v, str)}
    with contextlib.suppress(Exception):
        from harness.runtime import credentials

        found.update(v for v in credentials.snapshot().values() if isinstance(v, str))
        found.update(credentials.withdrawn_values())
        found.update(os.environ.get(name) or "" for name in credentials.credential_names())
    with contextlib.suppress(Exception):
        from harness.runtime import provider_keys

        # The key file read once for every provider (saved_key each would read it again).
        saved = provider_keys.saved_keys()
        found.update(v for v in (saved.get(p.env) for p in provider_keys.PROVIDERS.values()) if v)
    with contextlib.suppress(Exception):
        # The person's keys for runs (harness.runtime.run_keys).
        from harness.runtime import run_keys

        found.update(run_keys.all_values())
    with contextlib.suppress(Exception):
        # The mail account's credential for sign-in codes (harness.access.config).
        from harness.access import config as access_config

        found.add(access_config.smtp_password())
    with contextlib.suppress(Exception):
        from harness.github import auth

        token, _where = auth.load_token()
        if token:
            found.add(token)
    return tuple(sorted((v for v in found if len(v) >= MIN_KNOWN), key=len, reverse=True))


# What a known value is replaced by (hiding).
KNOWN = "[redacted secret]"


# Returns: What takes every value known_secrets names now out of a text that goes to a model or a teammate, also as a .env
#   or JSON file writes it, and changes nothing else: what only looks like a secret stays, so a reviewer reads the code as
#   it is, and a patch keeps its lines. For text that is cut afterwards, never before: half a value is not found.
#   (A person's key for runs is never too short to be known: harness.runtime.run_keys.LEAST_CHARS is MIN_KNOWN.)
def hiding() -> Callable[[str], str]:
    known: set[str] = set()
    for v in known_secrets():
        env = v.replace("\\", "\\\\").replace('"', '\\"')
        known |= {v, env, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1]}
    if not known:
        return lambda text: text
    find = re.compile("|".join(re.escape(v) for v in sorted(known, key=lambda v: (-len(v), v))))
    return lambda text: find.sub(KNOWN, text) if text else text


# Returns: ``row`` (a record's strings, lists and dicts) with ``hide`` (hiding) done to every text in it.
def hidden_in(row, hide: Callable[[str], str]):
    if isinstance(row, str):
        return hide(row)
    if isinstance(row, dict):
        return {k: hidden_in(v, hide) for k, v in row.items()}
    if isinstance(row, (list, tuple)):
        return type(row)([hidden_in(v, hide) for v in row])
    return row


# Returns: `text` with secret-shaped strings and any `known` secret replaced.
def redact(text: str, *, known: Iterable[str] = ()) -> str:
    return Redactor(known).text(text)
