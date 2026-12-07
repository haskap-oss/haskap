# harness/sources/library.py
# Purpose: The known-source declarations and the verified cached sources mounted read-only into
#   a sandbox (mounts, handoff).
# Used by: harness.cli, harness.runtime.sandbox, harness.runtime.download_scope,
#   harness.record.library.

from __future__ import annotations

import copy
import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import yaml

from harness.paths import config_dir, data_dir, harness_root

REGISTRY = "config/sources.yaml"
STATE_VERSION = 1
FIELDS = ("id", "name", "kind", "url", "sha256", "licence", "terms_url",
          "max_bytes", "hosts")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
SAFE_FILE = re.compile(r"[^A-Za-z0-9._-]+")


class SourceError(ValueError):
    pass


def _state_path() -> Path:
    return config_dir() / "sources.json"


def _empty_state() -> dict:
    return {"version": STATE_VERSION, "sources": {}}


def _read_state() -> dict:
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty_state()
    except (OSError, ValueError) as exc:
        raise SourceError(f"the source library state cannot be read: {exc}") from None
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION \
            or not isinstance(raw.get("sources"), dict):
        raise SourceError("the source library state has an unsupported or invalid shape")
    if any(not isinstance(key, str) or not isinstance(value, dict)
           for key, value in raw["sources"].items()):
        raise SourceError("the source library state contains an invalid source record")
    return raw


def _host(value: object) -> str:
    text = str(value or "").strip().rstrip(".").lower()
    if not text or any(c in text for c in "/@?#") or any(c.isspace() for c in text):
        raise SourceError(f"invalid source host {value!r}")
    try:
        return text.encode("idna").decode("ascii")
    except UnicodeError:
        raise SourceError(f"invalid source host {value!r}") from None


def _http_url(value: object, field: str) -> str:
    text = str(value or "").strip()
    try:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname \
                or parts.username is not None or parts.password is not None:
            raise ValueError
        _ = parts.port
    except ValueError:
        raise SourceError(f"source {field} must be an http(s) URL without credentials") from None
    return text


def _declaration(raw: Mapping) -> dict:
    if not isinstance(raw, Mapping):
        raise SourceError("a source declaration must be a mapping")
    missing = [field for field in FIELDS if field not in raw]
    if missing:
        raise SourceError("source declaration missing " + ", ".join(missing))
    source_id = str(raw["id"])
    if not ID.fullmatch(source_id) or source_id in (".", ".."):
        raise SourceError(f"invalid source id {source_id!r}")
    name, kind = str(raw["name"]).strip(), str(raw["kind"]).strip()
    licence = str(raw["licence"]).strip()
    if not name or not kind or not licence:
        raise SourceError("source name, kind and licence must not be empty")
    url = _http_url(raw["url"], "url")
    terms_url = _http_url(raw["terms_url"], "terms_url")
    digest = str(raw["sha256"]).strip().lower()
    if digest != "unverified" and not DIGEST.fullmatch(digest):
        raise SourceError("source sha256 must be 64 hexadecimal digits or 'unverified'")
    maximum = raw["max_bytes"]
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum <= 0:
        raise SourceError("source max_bytes must be a positive integer")
    hosts_raw = raw["hosts"]
    if isinstance(hosts_raw, (str, bytes)) or not isinstance(hosts_raw, (list, tuple)) \
            or not hosts_raw:
        raise SourceError("source hosts must be a non-empty list")
    hosts = [_host(host) for host in hosts_raw]
    if _host(urlsplit(url).hostname) not in hosts:
        raise SourceError("the source URL's host is not in its hosts allow-list")
    return {"id": source_id, "name": name, "kind": kind, "url": url,
            "sha256": digest, "licence": licence, "terms_url": terms_url,
            "max_bytes": maximum, "hosts": hosts}


def _builtins() -> dict[str, dict]:
    try:
        doc = yaml.safe_load((harness_root() / REGISTRY).read_text(encoding="utf-8")) or {}
        rows = doc.get("sources")
        if not isinstance(rows, list):
            raise SourceError("config/sources.yaml must contain a sources list")
        declarations = [_declaration(row) for row in rows]
    except SourceError:
        raise
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SourceError(f"the source registry cannot be read: {exc}") from None
    result = {}
    for declaration in declarations:
        if declaration["id"] in result:
            raise SourceError(f"duplicate source id {declaration['id']!r} in the registry")
        result[declaration["id"]] = declaration
    return result


def _registry(state: dict) -> dict[str, dict]:
    result = _builtins()
    for source_id, record in state["sources"].items():
        if not record.get("local"):
            continue
        if source_id in result:
            raise SourceError(f"local source {source_id!r} collides with the registry")
        result[source_id] = _declaration(record.get("declaration") or {})
    return result


def declarations() -> list[dict]:
    """Returns independent declarations from the built-in and local registries."""
    return copy.deepcopy(list(_registry(_read_state()).values()))


def _filename(declaration: dict) -> str:
    name = PurePosixPath(urlsplit(declaration["url"]).path).name
    name = SAFE_FILE.sub("_", name).strip("._") or "payload"
    return name[:180]


def _cache_dir(source_id: str) -> Path:
    if not ID.fullmatch(source_id) or source_id in (".", ".."):
        raise SourceError(f"invalid source id {source_id!r}")
    return data_dir() / "library" / "sources" / source_id


def _cache_path(declaration: dict) -> Path:
    return _cache_dir(declaration["id"]) / _filename(declaration)


def _regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def mounts() -> list[dict]:
    """Returns verified cached sources for read-only run mounts, without creating anything."""
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
        state = raw if isinstance(raw, dict) and isinstance(raw.get("sources"), dict) else None
        registry = _registry(state) if state is not None else {}
    except (OSError, ValueError, SourceError):
        return []
    out = []
    for source_id, declaration in registry.items():
        record = state["sources"].get(source_id) or {}
        cached = record.get("cached")
        if not isinstance(cached, dict):
            continue
        path = _cache_path(declaration)
        if not _regular_file(path) or cached.get("size") != path.stat().st_size \
                or cached.get("sha256") != declaration["sha256"]:
            continue
        out.append({"id": source_id, "name": declaration["name"], "kind": declaration["kind"],
                    "licence": declaration["licence"], "path": str(path)})
    return out


MOUNTS_ENV = "HASKAP_APPROVED_SOURCES"


def handoff() -> str:
    return json.dumps(mounts(), sort_keys=True)


