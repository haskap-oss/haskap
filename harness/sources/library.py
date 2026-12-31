# harness/sources/library.py
# Purpose: The known-source declarations (config/sources.yaml): their hosts count as known to the
#   Safety checker of Haskap's workspace commands (harness.runtime.download_scope).
# Used by: harness.runtime.download_scope.

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from harness.paths import harness_root
from harness.platform import native

REGISTRY = "config/sources.yaml"
FIELDS = ("id", "name", "kind", "url", "sha256", "licence", "terms_url",
          "max_bytes", "hosts")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class SourceError(ValueError):
    pass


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
        doc = native.yaml((harness_root() / REGISTRY).read_text(encoding="utf-8")) or {}
        rows = doc.get("sources")
        if not isinstance(rows, list):
            raise SourceError("config/sources.yaml must contain a sources list")
        declarations = [_declaration(row) for row in rows]
    except SourceError:
        raise
    except (OSError, ValueError, native.yaml_error()) as exc:
        raise SourceError(f"the source registry cannot be read: {exc}") from None
    result = {}
    for declaration in declarations:
        if declaration["id"] in result:
            raise SourceError(f"duplicate source id {declaration['id']!r} in the registry")
        result[declaration["id"]] = declaration
    return result


def declarations() -> list[dict]:
    """Returns the registry's declarations, each a new dict."""
    return list(_builtins().values())
