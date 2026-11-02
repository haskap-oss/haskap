# harness/sources/library.py
# Purpose: Approved-source registration, verified downloads, persistent state and offline cache access.
# Used by: harness.sources public API and tests/sources acceptance tests.

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import ssl
import stat
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from http import client as http_client
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

import yaml

from harness.paths import config_dir, data_dir, harness_root, local_only
from harness.runtime import egress_guard

REGISTRY = "config/sources.yaml"
STATE_VERSION = 1
MAX_REDIRECTS = 5
TOTAL_SECONDS = 120.0
MIN_BYTES_PER_SECOND = 1_000_000
CONNECT_SECONDS = 15.0
CHUNK = 64 * 1024
FIELDS = ("id", "name", "kind", "url", "sha256", "licence", "terms_url",
          "max_bytes", "hosts")
REDIRECTS = frozenset({301, 302, 303, 307, 308})
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
SAFE_FILE = re.compile(r"[^A-Za-z0-9._-]+")


class SourceError(ValueError):
    pass


class UnknownSourceError(SourceError):
    pass


class ApprovalRequiredError(SourceError):
    pass


class ChecksumError(SourceError):
    pass


class SourceSizeError(SourceError):
    pass


class SourceFetchError(SourceError):
    pass


def _state_path() -> Path:
    return config_dir() / "sources.json"


@contextlib.contextmanager
def _locked():
    path = _state_path().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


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


def _write_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sources-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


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


def _source(state: dict, source_id: str) -> dict:
    try:
        return _registry(state)[source_id]
    except KeyError:
        raise UnknownSourceError(f"unknown source {source_id!r}") from None


def declarations() -> list[dict]:
    """Returns independent declarations from the built-in and local registries."""
    return copy.deepcopy(list(_registry(_read_state()).values()))


def _status(record: dict) -> str:
    value = record.get("status", "unapproved")
    return value if value in ("unapproved", "approved", "revoked") else "revoked"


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


def _cached_view(record: dict) -> dict | None:
    cached = record.get("cached")
    return copy.deepcopy(cached) if isinstance(cached, dict) else None


def _view_one(declaration: dict, record: dict) -> dict:
    cached = _cached_view(record)
    return {**copy.deepcopy(declaration), "status": _status(record),
            "approved": _status(record) == "approved", "cached": cached,
            "cached_path": str(_cache_path(declaration)) if cached else ""}


def view() -> list[dict]:
    """Returns declarations with approval state and preserved cache metadata."""
    with _locked():
        state = _read_state()
        return [_view_one(declaration, state["sources"].get(source_id, {}))
                for source_id, declaration in _registry(state).items()]


def register(declaration: Mapping | None = None, **fields) -> dict:
    """Locally registers a known source, normally a check-summed test stand-in."""
    raw = dict(declaration or {})
    raw.update(fields)
    candidate = _declaration(raw)
    source_id = candidate["id"]
    with _locked():
        state = _read_state()
        registry = _registry(state)
        existing = registry.get(source_id)
        if existing is not None and existing != candidate:
            raise SourceError(f"source {source_id!r} is already registered with different terms")
        record = state["sources"].setdefault(source_id, {})
        if existing is not None and not record.get("local"):
            return _view_one(candidate, record)
        record.update({"local": True, "declaration": candidate})
        record.setdefault("status", "unapproved")
        _write_state(state)
        return _view_one(candidate, record)


def approve(source_id: str) -> dict:
    """Records legacy approval for fetching the current declaration."""
    with _locked():
        state = _read_state()
        declaration = _source(state, source_id)
        record = state["sources"].setdefault(source_id, {})
        record["status"] = "approved"
        _write_state(state)
        return _view_one(declaration, record)


def _remove_cache_files(source_id: str) -> bool:
    path = _cache_dir(source_id)
    if path.is_symlink():
        path.unlink()
        return True
    if not path.exists():
        return False
    if not path.is_dir():
        raise SourceError(f"the cache location for {source_id!r} is not a directory")
    shutil.rmtree(path)
    return True


def revoke(source_id: str) -> dict:
    """Records legacy approval state without deleting verified cached bytes."""
    with _locked():
        state = _read_state()
        declaration = _source(state, source_id)
        record = state["sources"].setdefault(source_id, {})
        record["status"] = "revoked"
        _write_state(state)
        return _view_one(declaration, record)


def remove_cached(source_id: str) -> bool:
    """Removes cached bytes without changing approval; returns whether anything was removed."""
    with _locked():
        state = _read_state()
        _source(state, source_id)
        record = state["sources"].setdefault(source_id, {})
        recorded = record.pop("cached", None) is not None
        _write_state(state)
        return _remove_cache_files(source_id) or recorded


def _regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _valid_cached(declaration: dict, record: dict) -> Path | None:
    cached = record.get("cached")
    if not isinstance(cached, dict):
        return None
    expected = {field: declaration[field] for field in
                ("url", "sha256", "licence", "terms_url", "max_bytes")}
    if any(cached.get(field) != value for field, value in expected.items()):
        raise ChecksumError(f"cached source {declaration['id']!r} does not match its declaration")
    path = _cache_path(declaration)
    if not _regular_file(path):
        return None
    size = path.stat().st_size
    if size > declaration["max_bytes"] or cached.get("size") != size:
        raise SourceSizeError(f"cached source {declaration['id']!r} has an unexpected size")
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    if not hmac.compare_digest(digest, declaration["sha256"]) \
            or not hmac.compare_digest(digest, str(cached.get("sha256", ""))):
        raise ChecksumError(f"cached source {declaration['id']!r} failed sha256 verification")
    return path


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


def handed() -> list[dict]:
    """Returns the supervisor's source mounts; unreadable or malformed input gives an empty list."""
    try:
        rows = json.loads(os.environ.get(MOUNTS_ENV) or "[]")
    except ValueError:
        return []
    keys = ("id", "name", "kind", "licence", "path")
    return [{k: str(r.get(k) or "") for k in keys} for r in rows
            if isinstance(r, dict) and r.get("id") and r.get("path")] if isinstance(rows, list) else []


def cached_path(source_id: str) -> Path | None:
    """Returns a verified cache file, ignoring legacy per-source approval fields."""
    state = _read_state()
    declaration = _source(state, source_id)
    record = state["sources"].get(source_id, {})
    return _valid_cached(declaration, record)


def _check_host(url: str, declaration: dict) -> None:
    _http_url(url, "url")
    host = _host(urlsplit(url).hostname)
    if host not in declaration["hosts"]:
        raise SourceFetchError(f"source {declaration['id']!r} redirected to unapproved host {host}")


def _copy_body(response, fh, declaration: dict, watchdog=None) -> tuple[int, str]:
    length = response.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > declaration["max_bytes"]:
        raise SourceSizeError(f"source {declaration['id']!r} exceeds its "
                              f"{declaration['max_bytes']}-byte limit")
    digest, size = hashlib.sha256(), 0
    while True:
        chunk = response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK)
        if watchdog is not None and watchdog.fired:
            raise TimeoutError("the source download time limit was reached")
        if not chunk:
            break
        size += len(chunk)
        if size > declaration["max_bytes"]:
            raise SourceSizeError(f"source {declaration['id']!r} exceeds its "
                                  f"{declaration['max_bytes']}-byte limit")
        digest.update(chunk)
        fh.write(chunk)
    fh.flush()
    os.fsync(fh.fileno())
    return size, digest.hexdigest()


def _location(response) -> str:
    return str(response.headers.get("Location") or "").strip()


def _download_local(declaration: dict, fh) -> tuple[int, str]:
    current, requested = declaration["url"], declaration["url"]
    for _ in range(MAX_REDIRECTS + 1):
        _check_host(current, declaration)
        request = urllib.request.Request(current, headers={
            "User-Agent": "Haskap known-source fetch", "Accept": "*/*",
            "Accept-Encoding": "identity", "Connection": "close"})
        try:
            response = egress_guard.urlopen(request, timeout=CONNECT_SECONDS, redirects=False)
        except urllib.error.HTTPError as exc:
            if exc.code in REDIRECTS and _location(exc):
                current = urljoin(current, _location(exc))
                exc.close()
                continue
            raise SourceFetchError(f"source {declaration['id']!r} returned HTTP {exc.code}") from None
        with response:
            if response.status in REDIRECTS:
                location = _location(response)
                if not location:
                    raise SourceFetchError(f"source {declaration['id']!r} returned an incomplete redirect")
                current = urljoin(current, location)
                continue
            if not 200 <= response.status < 300:
                raise SourceFetchError(f"source {declaration['id']!r} returned HTTP {response.status}")
            return _copy_body(response, fh, declaration)
    raise SourceFetchError(f"source {requested!r} redirected more than {MAX_REDIRECTS} times")


def _total_seconds(declaration: dict) -> float:
    return max(TOTAL_SECONDS, declaration["max_bytes"] / MIN_BYTES_PER_SECOND)


def _download_public(declaration: dict, fh) -> tuple[int, str]:
    from harness.research import fetch as research

    requested = declaration["url"]
    current = requested
    total = _total_seconds(declaration)
    deadline = time.monotonic() + total
    limits = research.Limits(max_bytes=declaration["max_bytes"],
                             total_seconds=total, connect_seconds=CONNECT_SECONDS,
                             max_redirects=MAX_REDIRECTS)
    tls = ssl.create_default_context()
    try:
        for _ in range(MAX_REDIRECTS + 1):
            _check_host(current, declaration)
            target = research._vet(current, local=False, requested=requested, hop="")
            with research._exchange(target, requested=requested, deadline=deadline,
                                    limits=limits, tls=tls) as (response, watchdog, _address):
                if response.status in REDIRECTS:
                    location = _location(response)
                    if not location:
                        raise SourceFetchError(f"source {declaration['id']!r} returned an incomplete redirect")
                    current = urljoin(current, location)
                    continue
                if not 200 <= response.status < 300:
                    raise SourceFetchError(f"source {declaration['id']!r} returned HTTP {response.status}")
                return _copy_body(response, fh, declaration, watchdog)
    except research.FetchError as exc:
        raise SourceFetchError(f"source {declaration['id']!r} could not be fetched: {exc.reason}") from None
    raise SourceFetchError(f"source {requested!r} redirected more than {MAX_REDIRECTS} times")


def _cache_record(declaration: dict, size: int) -> dict:
    return {"url": declaration["url"], "sha256": declaration["sha256"],
            "licence": declaration["licence"], "terms_url": declaration["terms_url"],
            "max_bytes": declaration["max_bytes"], "size": size,
            "cached_at": datetime.now(UTC).isoformat(timespec="seconds")}


def cache_verified(source_id: str, source_path: Path) -> Path:
    """Caches an externally authenticated file after exact SHA-256 verification."""
    if os.environ.get("HASKAP_SANDBOX") == "1":
        raise SourceFetchError("verified-source cache ingestion runs in the harness, never in an agent sandbox")
    source_path = Path(source_path)
    with _locked():
        state = _read_state()
        declaration = _source(state, source_id)
        record = state["sources"].setdefault(source_id, {})
        if declaration["sha256"] == "unverified":
            raise ChecksumError(f"source {source_id!r} has no verified sha256 pin; caching is refused")
        if not _regular_file(source_path):
            raise SourceError(f"source {source_id!r} input is not a regular file")
        size = source_path.stat().st_size
        if size > declaration["max_bytes"]:
            raise SourceSizeError(f"source {source_id!r} exceeds its {declaration['max_bytes']}-byte limit")
        hasher = hashlib.sha256()
        with source_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(CHUNK), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        if not hmac.compare_digest(digest, declaration["sha256"]):
            raise ChecksumError(f"source {source_id!r} sha256 mismatch: expected "
                                f"{declaration['sha256']}, received {digest}")
        directory = _cache_dir(source_id)
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise SourceError(f"the cache location for {source_id!r} is not a real directory")
        fd, tmp = tempfile.mkstemp(prefix=".verified-", dir=directory)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as target, source_path.open("rb") as source:
                shutil.copyfileobj(source, target, CHUNK)
                target.flush()
                os.fsync(target.fileno())
            destination = _cache_path(declaration)
            os.replace(tmp, destination)
            record["cached"] = _cache_record(declaration, size)
            _write_state(state)
            return destination
        finally:
            Path(tmp).unlink(missing_ok=True)


def fetch(source_id: str) -> Path:
    """Returns an approved verified cache file, downloading atomically only when necessary."""
    with _locked():
        state = _read_state()
        declaration = _source(state, source_id)
        record = state["sources"].setdefault(source_id, {})
        if _status(record) != "approved":
            raise ApprovalRequiredError(f"source {source_id!r} is not approved; approve it before fetching")
        try:
            cached = _valid_cached(declaration, record)
        except (ChecksumError, SourceSizeError):
            record.pop("cached", None)
            _write_state(state)
            _remove_cache_files(source_id)
            cached = None
        if cached is not None:
            return cached
        if declaration["sha256"] == "unverified":
            raise ChecksumError(f"source {source_id!r} has no verified sha256 pin; fetching is refused")
        if os.environ.get("HASKAP_SANDBOX") == "1":
            raise SourceFetchError("known-source downloads run in the harness, never in an agent sandbox")
        directory = _cache_dir(source_id)
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise SourceError(f"the cache location for {source_id!r} is not a real directory")
        fd, tmp = tempfile.mkstemp(prefix=".download-", dir=directory)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                if local_only():
                    size, digest = _download_local(declaration, fh)
                else:
                    size, digest = _download_public(declaration, fh)
            if not hmac.compare_digest(digest, declaration["sha256"]):
                raise ChecksumError(f"source {source_id!r} sha256 mismatch: expected "
                                    f"{declaration['sha256']}, received {digest}")
            destination = _cache_path(declaration)
            os.replace(tmp, destination)
            record["cached"] = _cache_record(declaration, size)
            try:
                _write_state(state)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
            return destination
        except SourceError:
            raise
        except (urllib.error.URLError, OSError, http_client.HTTPException, TimeoutError) as exc:
            raise SourceFetchError(f"source {source_id!r} could not be fetched: {exc}") from None
        finally:
            Path(tmp).unlink(missing_ok=True)
