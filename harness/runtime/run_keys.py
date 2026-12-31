# harness/runtime/run_keys.py
# Purpose: The person's keys for runs: API keys a run's own code calls a service with (a data
#   collection script's AI key, a payment, map or email service the thing being built uses),
#   each saved with the name the code reads it by (OPENAI_API_KEY) and the addresses of the
#   service it is for (api.openai.com), and, in the person's own words, what it is for ("deploys
#   to Lambda, test account only"), which Haskap's agents are told with its name. One list for every run, as the Library is: a run is given
#   the ones the person ticks at its Start, written into its working folder's `.env` while it
#   lasts (kept out of Git), its steps allowed to reach those addresses (port 443, recorded),
#   and its change refused if it holds one of their values (harness.host.run_key_files,
#   harness.checks.secrets, harness.host.publish). A run's records keep only the keys' names. A key for a model
#   provider's address (``ai``) is allowed: what the run's code spends on it is billed to that
#   key, outside Haskap's spending cap and records, and its Start says so; Haskap's own agents
#   still reach models only through the connected models.
# Used by: harness.ui.run_keys_routes, harness.ui.plan_runs, harness.host.run_key_files,
#   harness.host.graph, harness.host.cli, harness.checks.secrets, harness.runtime.sandbox,
#   harness.record.redaction, harness.haskap_agents.planner, tests/runtime/test_run_keys.py,
#   tests/host/test_run_keys_in_runs.py, tests/ui/test_run_keys_ui.py.
# Kept as the entries' accounts are (harness.entries.accounts): one JSON file in the settings
#   folder, written atomically with mode 0600 in a 0700 directory under a file lock, hidden from
#   every sandbox (harness.runtime.sandbox.secret_paths), and scrubbed from what pages show
#   (harness.record.redaction.known_secrets). Nothing here logs or prints a value; the page is
#   never sent one back.
# Used by: harness.ui.run_keys_routes, harness.ui.plan_runs, harness.host.run_key_files,
#   harness.host.graph, harness.host.cli, harness.checks.secrets, harness.runtime.sandbox,
#   harness.record.redaction, harness.haskap_agents.planner, tests/runtime/test_run_keys.py,
#   tests/host/test_run_keys_in_runs.py, tests/ui/test_run_keys_ui.py.
# The API:
#   listing() -> [{"name", "hosts", "about", "ai", "masked", "common", "at"}]: every key, never a value.
#   save(name, value, hosts, about="") -> None (an empty value keeps a saved key's own, so its
#     addresses and what it is for can change without it); remove(name) -> bool.
#   set_about(name, about) -> None: what a saved key is for, as the person answered Haskap's
#     question about it (harness.haskap_agents.planner.key_question).
#   values(names) -> {name: value}: the only function that returns values, for the run that was
#     given them (harness.host.run_key_files).
#   hosts(names) -> [host]: the addresses those keys are for, each once.
#   all_values() -> [value]: every saved value, and withdrawn_values() those saved no more, for
#     scrubbing only; by_value() -> {value: name}, for finding one in a change
#     (harness.checks.secrets).
# Errors: ValueError in plain words (the person's language) for a name, value or address that
#   is not one.

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from harness.paths import config_dir, guard_write
from harness.runtime import file_lock
from harness.ui.words import tr

# The name a key is read by: an environment variable's.
NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
# A service's address: a host name (no scheme, path or port).
HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
# The most keys kept, addresses a key names, and characters a value has.
MOST_KEYS, MOST_HOSTS, MOST_CHARS = 50, 8, 8192
# The shortest value kept: anything shorter is not a key, and would be scrubbed everywhere.
LEAST_CHARS = 8
# The most characters of what a key is for (one line, read by Haskap's agents).
ABOUT_CHARS = 300


# Every value this process has read or saved: one the person removes or replaces is given to nothing any more, but what a
#   run made of it before may hold it still. In memory alone, so none is kept on the disk that the person took away.
_seen: set[str] = set()


def store_path() -> Path:
    return config_dir() / "run-keys.json"


def _read() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keys = data.get("keys") if isinstance(data, dict) else None
    keys = {str(n): k for n, k in (keys or {}).items()
            if isinstance(k, dict) and isinstance(k.get("value"), str)}
    _seen.update(k["value"] for k in keys.values())
    return keys


def _write(keys: dict) -> None:
    path = store_path()
    guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "keys": keys}, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
        _seen.update(k["value"] for k in keys.values())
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


# Returns: Whether ``host`` is a model provider's (harness.entries.manifest.MODEL_HOSTS).
def is_ai(host: str) -> bool:
    from harness.entries.manifest import MODEL_HOSTS

    return host in MODEL_HOSTS


# Returns: ``hosts`` (a list, or text with commas or spaces) as a list of addresses, each once.
# Errors: ValueError for one that is not a service's address, none, or too many.
def _hosts(hosts) -> list[str]:
    if isinstance(hosts, str):
        hosts = re.split(r"[\s,]+", hosts)
    out = []
    for h in hosts or []:
        h = str(h).strip().lower().removeprefix("https://").rstrip("/")
        if not h:
            continue
        if not HOST.match(h):
            raise ValueError(tr("{host} is not a service's address, such as api.stripe.com.",
                                host=h))
        if h not in out:
            out.append(h)
    if not out:
        raise ValueError(tr("Give the address of the service the key is for, such as "
                            "api.stripe.com."))
    if len(out) > MOST_HOSTS:
        raise ValueError(tr("A key can name at most {n} addresses.", n=MOST_HOSTS))
    return out


def _masked(value: str) -> str:
    return "…" + value[-4:] if len(value) >= 12 else "…"


# An ordinary word (none has more than 20 letters), or some written together with capitals (CustomerData), with a number after it; or a
#   number alone (customer_data_2024).
_WORD = re.compile(r"(?:[A-Z][a-z]{2,20})+\d{0,4}|([^\W\d_]{1,20})\d{0,4}|\d{1,8}")


# Returns: Whether ``value`` may well stand in a person's own code or text for something else: shorter than 12 characters, up
#   to three ordinary words (Customer2024, customer data) or a mail address. harness.record.redaction.hiding takes it out of
#   every text for a model, there too.
def _common(value: str) -> bool:
    from harness.record import redaction

    words = re.split(r"[\s_.-]+", value)
    return len(value) < 12 or bool(redaction.MAIL.fullmatch(value)) or len(words) <= 3 and all(
        (m := _WORD.fullmatch(w)) and (not m[1] or m[1][1:].islower() or m[1].isupper()) for w in words)


# Returns: Every key, by name: {"name", "hosts", "about" (what it is for, as the person said),
#   "ai" (one of its addresses is a model provider's), "masked", "common" (_common), "at"} (never a value).
def listing() -> list[dict]:
    return [{"name": n, "hosts": list(k.get("hosts") or []), "about": str(k.get("about") or ""),
             "ai": any(is_ai(h) for h in k.get("hosts") or []),
             "masked": _masked(k["value"]), "common": _common(k["value"]), "at": k.get("at")}
            for n, k in sorted(_read().items())]


# Returns: What a key is for (``about``), one line of at most ABOUT_CHARS characters.
# Errors: ValueError when it holds a key: a saved value, ``value``, or a secret's shape
#   (harness.record.redaction), since Haskap's agents read it.
def _about(about, value: str, keys: dict) -> str:
    a = " ".join(str(about or "").split())
    if len(a) > ABOUT_CHARS:
        raise ValueError(tr("Say what a key is for in at most {n} characters.", n=ABOUT_CHARS))
    from harness.record import redaction

    held = [x for x in [value, *(k["value"] for k in keys.values())] if x]
    if a and (any(x in a for x in held) or redaction.redact(a) != a):
        raise ValueError(tr("What a key is for is read by Haskap's agents: leave any key or "
                            "password out of it."))
    return a


# Saves key ``name``: its ``value``, the ``hosts`` of the service it is for and what it is for
#   (``about``). A key saved again under its name is replaced; an empty value keeps its own.
# Errors: ValueError in plain words for a name, value, address or description that is not one.
def save(name: str, value: str, hosts, about: str = "") -> None:
    n = str(name or "").strip()
    if not NAME.match(n):
        raise ValueError(tr("A key's name is the one its code reads it by: capital letters, "
                            "digits and _, such as OPENAI_API_KEY."))
    v = str(value or "").strip()
    hs = _hosts(hosts)
    with _locked():
        keys = _read()
        if not v and n in keys:
            v = keys[n]["value"]
        if len(v) < LEAST_CHARS:
            raise ValueError(tr("A key has at least {n} characters.", n=LEAST_CHARS))
        if len(v) > MOST_CHARS or any(c in v for c in "\r\n\0"):
            raise ValueError(tr("A key is one line of at most {n} characters.", n=MOST_CHARS))
        if n not in keys and len(keys) >= MOST_KEYS:
            raise ValueError(tr("Haskap keeps at most {n} keys for runs.", n=MOST_KEYS))
        keys[n] = {"value": v, "hosts": hs, "about": _about(about, v, keys),
                   "at": round(time.time(), 3)}
        _write(keys)


# Sets what saved key ``name`` is for (``about``), keeping its value and addresses.
# Errors: ValueError for a key not saved, or words _about refuses.
def set_about(name: str, about: str) -> None:
    with _locked():
        keys = _read()
        k = keys.get(str(name))
        if k is None:
            raise ValueError(tr("There is no such key."))
        k["about"] = _about(about, k["value"], keys)
        _write(keys)


# Removes key ``name``. Returns: Whether it was saved.
def remove(name: str) -> bool:
    with _locked():
        keys = _read()
        if str(name) not in keys:
            return False
        del keys[str(name)]
        _write(keys)
    return True


# Returns: {name: value} of keys ``names`` that are still saved.
def values(names) -> dict[str, str]:
    keys = _read()
    return {n: keys[n]["value"] for n in dict.fromkeys(str(x) for x in names or []) if n in keys}


# Returns: The addresses keys ``names`` are for, each once, in order.
def hosts(names) -> list[str]:
    keys = _read()
    out: list[str] = []
    for n in dict.fromkeys(str(x) for x in names or []):
        for h in (keys.get(n) or {}).get("hosts") or []:
            if h not in out:
                out.append(h)
    return out


# Returns: Every saved value (for scrubbing only).
def all_values() -> list[str]:
    return [k["value"] for k in _read().values()]


# Returns: Every value this process knew that is saved no more (for scrubbing only, as credentials.withdrawn_values).
def withdrawn_values() -> list[str]:
    return sorted(_seen.difference(all_values()))


# Returns: {value: name} of every key (for finding a value in a change, which names its key).
def by_value() -> dict[str, str]:
    return {k["value"]: n for n, k in _read().items()}
