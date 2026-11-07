# harness/runtime/credentials.py
# Purpose: The process's private credential store: provider keys kept out of os.environ, and the names never passed to a child.
# Used by: harness.cli, harness.agents.chain, harness.agents.roles, harness.agents.spec,
#   harness.github.auth, harness.providers.accounts, harness.providers.quota,
#   harness.providers.quota_zai, harness.record.redaction, harness.research.search,
#   harness.runtime.isolation, harness.runtime.protected_fs, harness.runtime.provider_keys,
#   harness.runtime.proxy, harness.runtime.record_scope, harness.runtime.run_env,
#   harness.runtime.sandbox, harness.runtime.switchgate, harness.subscription.account_slots,
#   harness.subscription.broker, harness.ui.server, scripts/live_check.py,
#   scripts/negative_control/run.py, scripts/replay_preflight.py.
# Credentials (keys saved from the Providers page, keys exported in the starting shell) are held
# in a private module dict, not in os.environ, which every subprocess inherits and an agent's
# shell could read. harden_environment moves exported ones out of the environment;
# credential_names lists every name run_env.subprocess_env strips from a child's environment.
# Nothing here writes a credential to disk or logs one. The store lives in this module, not in
# harness.cli, because the CLI runs as "python -m harness.cli" (__main__), and importing
# harness.cli would create a second module object with its own globals; this module is never
# __main__, so every caller in the process shares one store.

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

from harness.runtime.legacy_names import LEGACY_ENV_PREFIX as _LEGACY_ENV_PREFIX

# Every name a GitHub credential goes by, and the shapes its values take. The one list:
# harness.runtime.sandbox unsets these, run_env.subprocess_env strips them from every child's
# environment, and publishing_credential_in flags a dotenv file the sandbox can see that sets
# one. Defined here, not registered by the GitHub module on import, so every process knows
# them whatever it imported.
PUBLISHING_NAMES = ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN",
                    "GITHUB_ENTERPRISE_TOKEN", "GITHUB_PAT")
TOKEN_SHAPE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")

# Credentials, deliberately not in os.environ: that is inherited by every
# subprocess, and the SDK's terminal tool gives agents a shell.
_SECRETS: dict[str, str] = {}

# _CREDENTIAL_NAMES: every environment variable name this process treats as a credential,
# whether or not it is in _SECRETS or os.environ now, so run_env.subprocess_env can enforce
# that none reaches a child instead of assuming harden_environment ran first. Deliberately
# wider than what was hardened: a name exported but unused by the config stays in os.environ
# and is still a credential.
# PROVIDER_NAMES: model-provider keys, whether or not this setup uses the provider, so a key
# for a provider Haskap does not support (Gemini, for example) never reaches an untrusted
# process (run_env.subprocess_env also strips any other name ending in _API_KEY). Claude
# Code's own variables are included: in its non-interactive mode an ANTHROPIC_API_KEY or
# ANTHROPIC_AUTH_TOKEN it can see is used instead of the Claude sign-in.
PROVIDER_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                  "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ZAI_API_KEY", "ZAI_CODING_API_KEY", "ZHIPUAI_API_KEY",
                  "ZAI_AUTH_TOKEN", "KIMI_API_KEY", "KIMI_CODE_API_KEY",
                  "MOONSHOT_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                  "GOOGLE_GENERATIVE_AI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
                  "VERTEXAI_API_KEY", "DEEPINFRA_API_KEY")
# Keys of a run's own local services (plan sessions in harness.subscription.broker, the switch
# lease service, records, protected files): its orchestrator's alone, never a subprocess's.
# The plan key also under its legacy name, so one inherited from an older process is withheld.
SESSION_NAMES = ("HASKAP_PLAN_KEY", _LEGACY_ENV_PREFIX + "PLAN_KEY", "HASKAP_SWITCH_KEY",
                 "HASKAP_RECORDS_KEY", "HASKAP_PROTECT_KEY")
_CREDENTIAL_NAMES: set[str] = set(PUBLISHING_NAMES) | set(PROVIDER_NAMES) | set(SESSION_NAMES)


# Adds names (empty ones skipped) to the set that must never be inherited by a subprocess.
# Side effects: Updates the module-level _CREDENTIAL_NAMES.
def note_credential_names(names: Iterable[str]) -> None:
    _CREDENTIAL_NAMES.update(n for n in names if n)


# Returns: A frozen copy of every name known to be a credential (names only, never values).
def credential_names() -> frozenset[str]:
    return frozenset(_CREDENTIAL_NAMES)


# Returns: The credential names of routes the person disconnected
#   (provider_keys.disconnected_env_names).
# Fails open: any error reading the marker file gives an empty set (no route treated as
# disconnected here); the dispatch gate reads the marker again when a request is sent.
def _disconnected() -> frozenset[str]:
    try:
        from harness.runtime import provider_keys

        return provider_keys.disconnected_env_names()
    except Exception:  # noqa: BLE001 - an unreadable marker file is no marker
        return frozenset()


# The connection generation (harness.providers.accounts) each value in the store was read
# under, by name. The generation is read BEFORE the value, so a Disconnect in between makes the
# value stale (refused where it is dispatched), never the other way round. A sandboxed process
# cannot read the generations: its supervisor hands over those of the keys it handed over in
# GENERATIONS_ENV.
GENERATIONS_ENV = "HASKAP_CREDENTIAL_GENERATIONS"
# name -> (generation, the value it was read with): a value put there any other
# way is not taken for the one that was read.
_GEN_OF: dict[str, tuple[int, str]] = {}


# Returns: True when this process runs inside a Haskap sandbox (sandbox.MARKER is set).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Returns: The route -> generation map in GENERATIONS_ENV, keeping only int values (bool
#   excluded); {} when the variable is missing, malformed or not an object.
def _handed_generations() -> dict[str, int]:
    import json

    try:
        raw = json.loads(os.environ.get(GENERATIONS_ENV) or "{}")
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in (raw if isinstance(raw, dict) else {}).items()
            if isinstance(v, int) and not isinstance(v, bool)}


# Returns: Every route's connection generation now (accounts.generations()), or in a sandbox
#   the ones handed over; {} when reading fails (nothing is noted; the lease still decides).
def _generations_now() -> dict[str, int]:
    if _sandboxed():
        return _handed_generations()
    try:
        from harness.providers import accounts

        return accounts.generations()
    except Exception:  # noqa: BLE001 - unreadable: nothing is noted, the lease decides
        return {}


# Returns: The route id whose key variable is name (provider_keys.BY_ENV), or "".
def _route_of(name: str) -> str:
    try:
        from harness.runtime import provider_keys

        p = provider_keys.BY_ENV.get(name)
    except Exception:  # noqa: BLE001 - a name with no route
        return ""
    return p.id if p is not None else ""


# Returns: True when the revocation record (the permissions file) is present but cannot be
#   read or does not parse, so its revocations are unknown; False when the file is simply
#   absent (nothing was revoked) or its path cannot be found.
def _revocations_unreadable() -> bool:
    try:
        from harness.providers import accounts

        raw = accounts._permissions_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    except Exception:  # noqa: BLE001 - no path to check: do not block a handout
        return False
    import json

    try:
        return not isinstance(json.loads(raw), dict)
    except ValueError:
        return True


# Returns: True when value, under a provider key variable, is a key a Disconnect revoked
#   (provider_keys.revoked_value); such a value is not taken into the store or handed out.
#   Fails closed: True when the revocation record exists but cannot be read, so a key the
#   person Disconnected and still exported in the shell is not handed out again on an
#   unreadable or damaged file. False for an empty value or a name with no route.
def _revoked(name: str, value: str | None) -> bool:
    if not value or not _route_of(name):
        return False
    try:
        from harness.runtime import provider_keys

        if provider_keys.revoked_value(name, value):
            return True
    except Exception:  # noqa: BLE001 - could not decide: the file check below fails closed
        return True
    return _revocations_unreadable()


# Records in _GEN_OF the generation value was read under, when name has a route present in gens.
def _note(name: str, gens: dict[str, int], value: str) -> None:
    route = _route_of(name)
    if route and route in gens:
        _GEN_OF[name] = (gens[route], value)


# Gives the connection generation for each route whose credential is in held.
# Inputs: held is a mapping of name to value, or an iterable of names (values then come from
#   os.environ, else the store).
# Returns: route -> generation. The generation recorded when this process read that exact value;
#   for a value it did not read itself, the generation now (outside a sandbox) or the one the
#   supervisor handed over. A route missing from both is left out; names with no route skipped.
def generations_for(held) -> dict[str, int]:
    from collections.abc import Mapping

    items = (held.items() if isinstance(held, Mapping) else
             ((n, os.environ.get(n) or _SECRETS.get(n)) for n in held))
    out: dict[str, int] = {}
    now: dict[str, int] | None = None
    for name, value in items:
        route = _route_of(name)
        if not route:
            continue
        rec = _GEN_OF.get(name)
        if rec is not None and value and rec[1] == value:
            out[route] = rec[0]
            continue
        if now is None:
            now = _generations_now()
        if route in now:
            out[route] = now[route]
    return out


# Names whose value in the store was moved there from this process's own environment
# (exported in the starting shell, or handed to a sandboxed process), not saved from the page.
_EXPORTED: set[str] = set()


# Returns: The value exported into this process under name, whether still in os.environ or
#   moved into the store by harden_environment; None otherwise. Never a saved key. Does not
#   check disconnection or revocation (secret_for does).
def exported(name: str) -> str | None:
    return os.environ.get(name) or (_SECRETS.get(name) if name in _EXPORTED else None)


# Returns: The provider key saved under name, read from the key file now, so a long-running
#   process sees a key saved or replaced after it started. None in a sandbox (the file is
#   hidden there), for names with no route, and on any read error.
def _saved_now(name: str) -> str | None:
    if not _route_of(name) or _sandboxed():
        return None
    try:
        from harness.runtime import provider_keys

        return provider_keys.saved_key(name)
    except Exception:  # noqa: BLE001 - an unreadable file gives nothing
        return None


# Resolves a credential for use by this process.
# Returns: The first value that is set and not revoked, in this order: exported (os.environ, or
#   the store when moved there from the environment); the saved key file now (outside a
#   sandbox); any other value in the store. A saved-at-start store value is never used (the file
#   is read instead). None when the name's route is disconnected, whatever is still in the
#   environment or store, and None when nothing qualifies.
# Revocation and disconnection reads fail open (see _revoked, _disconnected); the dispatch gate
# checks the credential's generation and fingerprint again when a request is sent.
def secret_for(name: str) -> str | None:
    if name in _disconnected():
        return None
    exported = os.environ.get(name) or (_SECRETS.get(name) if name in _EXPORTED else None)
    stored = None if name in _EXPORTED else _SECRETS.get(name)
    if stored and _SOURCES.get(name) == "saved":
        stored = None           # saved when this process started: the file read now wins
    for value in (exported, _saved_now(name), stored):
        if value and not _revoked(name, value):
            return value
    return None


# Returns a model's provider key through secret_for, never a bare os.getenv: keys are kept out
# of os.environ so agent subprocesses, which inherit it and have a shell, cannot read them.
# Returns: The key.
# Errors: RuntimeError when secret_for gives nothing (message names the variable and model).
def api_key_for(env_name: str, model: str) -> str:
    key = secret_for(env_name)
    if not key:
        raise RuntimeError(
            f"Environment variable {env_name!r} is not set; required for model {model!r}.")
    return key


# Lists every credential variable the configuration's model specs name (api_key_env),
# sorted. Derived from the config so a newly added provider is covered. Kept here, not
# only in harness.agents.roles (which re-exports it), so `harness ui` and the native
# launcher can harden the environment without importing the agent SDK.
def credential_env_names(config) -> tuple[str, ...]:
    return tuple(sorted({spec.api_key_env for spec in config.all_specs()}))

# Moves named credentials out of os.environ into the private store.
# Returns: The names whose value was moved into the store.
# Side effects: Registers every name as a credential (present or not); pops each from
#   os.environ; stores it (marked exported, generation noted) unless the route is disconnected
#   or the value revoked, in which case the value is dropped. Assignment overwrites a saved key
#   already in the store (apply_saved_provider_keys runs first), so an exported value wins.
# Covers a key exported in the starting shell and one a dependency put there on import; either
# would otherwise be inherited by every agent subprocess.
def harden_environment(names: Iterable[str]) -> list[str]:
    moved: list[str] = []
    names = list(names)
    note_credential_names(names)
    gens = _generations_now()
    gone = _disconnected()
    for name in names:
        value = os.environ.pop(name, None)
        # A revoked key exported in an old shell does not go over the key the
        # person saved since: it is taken out of the environment and dropped.
        if value and name not in gone and not _revoked(name, value):
            _SECRETS[name] = value
            _EXPORTED.add(name)
            _note(name, gens, value)
            moved.append(name)
    return moved


# Returns: The line that tells the person how many credentials they exported harden_environment
#   moved out of the environment (moved: its answer), or "" when there were none. Haskap's own
#   service keys (SESSION_NAMES) are not counted. In a sandboxed process every value was handed
#   in by its supervisor, which already told of the ones the person exported, so "".
def moved_note(moved: Iterable[str]) -> str:
    if _sandboxed():
        return ""
    count = sum(1 for name in moved if name not in SESSION_NAMES)
    return f"moved {count} exported credential(s) out of the environment" if count else ""


# Loads the keys saved from the Providers page into the store (provider_keys.apply_saved), before
# harden_environment, so an exported key still wins.
# Returns: The names applied.
# Side effects: Fills _SECRETS and _SOURCES, notes generations (read before the key file) and
#   registers the names as credentials.
def apply_saved_provider_keys() -> list[str]:
    from harness.runtime import provider_keys

    gens = _generations_now()
    applied = provider_keys.apply_saved(_SECRETS, _SOURCES)
    for name in applied:
        _note(name, gens, _SECRETS.get(name) or "")
    note_credential_names(applied)
    return applied


# Where each credential in the store came from; only "saved" (provider_keys.apply_saved) is set.
_SOURCES: dict[str, str] = {}


# Returns: "environment" when exported (in os.environ or moved from it), else "saved" or "none".
#   Never a value.
def source_of(name: str) -> str:
    if name in _EXPORTED or os.environ.get(name):
        return "environment"
    return _SOURCES.get(name) or "none"


# Returns: A copy of the store, with values (for harness.record.redaction's secret scan).
def snapshot() -> dict[str, str]:
    return dict(_SECRETS)


# Values withdrawn from the store (``withdraw``): never handed out again, still
# redacted wherever they would be shown.
_WITHDRAWN: set[str] = set()


# Removes a disconnected connection's credentials from this process (switchgate calls it in a
# sandboxed process): from the store and from os.environ, so neither this process nor a child it
# starts afterwards can use them. The values are kept in _WITHDRAWN for redaction only.
# Returns: The names that held a value.
# Side effects: Clears the names from _SECRETS, os.environ, _EXPORTED, _SOURCES and _GEN_OF.
def withdraw(names: Iterable[str]) -> list[str]:
    out = []
    for name in names:
        values = [v for v in (_SECRETS.pop(name, None), os.environ.pop(name, None)) if v]
        _EXPORTED.discard(name)
        _SOURCES.pop(name, None)
        _GEN_OF.pop(name, None)
        if values:
            _WITHDRAWN.update(values)
            out.append(name)
    return out


# Returns: The withdrawn values, for redaction only.
def withdrawn_values() -> frozenset[str]:
    return frozenset(_WITHDRAWN)


# --------------------------------------------------------------------------
# Dotenv files an agent can read
# --------------------------------------------------------------------------

# Returns: The regular files .env* and .envrc directly in root, skipping symlinks and
#   .env.example; [] when root is not a directory.
def dotenv_files_in(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [p for p in sorted(root.glob(".env*")) + [root / ".envrc"]
            if p.is_file() and not p.is_symlink() and p.name != ".env.example"]


# Returns: The dotenv files in the harness checkout and in each of extra_roots (the target
#   repository, the working directory), without duplicates. The checkout's are masked in the
#   sandbox (sandbox.masked_secret_files); this list is a second check for publishing credentials.
def sandbox_visible_env_files(extra_roots: Iterable[Path] = ()) -> list[Path]:
    from harness.paths import harness_root

    out: list[Path] = []
    for root in [harness_root(), *extra_roots]:
        out += [p for p in dotenv_files_in(Path(root)) if p not in out]
    return out


# Returns: Why path holds a GitHub credential ("<path> sets NAME" for a non-empty assignment of
#   a PUBLISHING_NAMES variable, else a note on a token-shaped value), or None, also when the
#   file cannot be read. Never includes the value.
def publishing_credential_in(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        key = line.strip().removeprefix("export ").split("=", 1)[0].strip()
        if key in PUBLISHING_NAMES and "=" in line and line.split("=", 1)[1].strip().strip("'\""):
            return f"{path} sets {key}"
    if TOKEN_SHAPE.search(text):
        return f"{path} contains a GitHub-token-shaped value"
    return None


# Returns: The publishing_credential_in finding of each sandbox_visible_env_files file that has one.
def credentials_in_sandbox_files(extra_roots: Iterable[Path] = ()) -> list[str]:
    return [why for p in sandbox_visible_env_files(extra_roots)
            if (why := publishing_credential_in(p))]


# Redacts error details a page shows.
# Returns: text with every stored and withdrawn value of 8 or more characters, every sk-, sk-ant-
#   and AIza key shape replaced by "[redacted]", then passed through harness.record.redaction.redact.
def scrub(text: str) -> str:
    import re

    out = str(text or "")
    for value in [*_SECRETS.values(), *_WITHDRAWN]:
        if value and len(value) >= 8:
            out = out.replace(value, "[redacted]")
    out = re.sub(r"\b(sk-ant-[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,})",
                 "[redacted]", out)
    # The shapes the report's redaction knows beyond provider keys (Z.ai's
    # keys, authorization headers, session headers, setup links, codes), so an
    # error detail a page calls "secrets removed" is redacted as the report is.
    from harness.record import redaction

    return redaction.redact(out)
