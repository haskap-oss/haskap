# harness/record/downloads.py
# Purpose: Fetches one vetted URL into a run and records its provenance without page text.
# Used by: harness.agents.download_tool and focused download/provenance tests.

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import ssl
import stat
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http import client as http_client
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

from harness.paths import local_only
from harness.record import jsonl
from harness.runtime import anchored, egress_guard, terminal_net

FILE = "downloads.jsonl"
DIRECTORY = "downloads"
MAX_BYTES = 100 * 1024 * 1024
MAX_REDIRECTS = 5
TOTAL_SECONDS = 120.0
CONNECT_SECONDS = 15.0
CHUNK = 64 * 1024
LICENCE_BYTES = 64 * 1024
REDIRECTS = frozenset({301, 302, 303, 307, 308})
SAFE_FILE = re.compile(r"[^A-Za-z0-9._-]+")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
SPDX = re.compile(r"(?im)\bSPDX-License-Identifier:\s*([^\r\n*]{1,128})")
DECLARED_LICENCE = re.compile(
    r"(?im)^\s*licen[cs]e\s*:\s*(MIT|Apache-2\.0|BSD-2-Clause|BSD-3-Clause|"
    r"CC0-1\.0|CC-BY-4\.0|CC-BY-SA-4\.0|OFL-1\.1)\b")
LICENCES = (
    ("Apache License, Version 2.0", "Apache-2.0"),
    ("Apache License 2.0", "Apache-2.0"),
    ("MIT License", "MIT"),
    ("BSD 3-Clause License", "BSD-3-Clause"),
    ("BSD 2-Clause License", "BSD-2-Clause"),
    ("Creative Commons Zero", "CC0-1.0"),
    ("Creative Commons Attribution 4.0", "CC-BY-4.0"),
    ("Creative Commons Attribution-ShareAlike 4.0", "CC-BY-SA-4.0"),
    ("SIL Open Font License", "OFL-1.1"),
)


class DownloadError(ValueError):
    pass


class DownloadRefused(DownloadError):
    pass


class DownloadFetchError(DownloadError):
    pass


class DownloadSizeError(DownloadError):
    pass


class DownloadChecksumError(DownloadError):
    pass


@dataclass(frozen=True)
class _Fetched:
    size: int
    sha256: str
    content_type: str
    final_url: str
    head: bytes


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def download_id(url: str) -> str:
    return "dl-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def _filename(url: str) -> str:
    name = PurePosixPath(urlsplit(url).path).name
    name = SAFE_FILE.sub("_", name).strip("._") or "payload"
    return name[:160]


def _relative(url: str) -> PurePosixPath:
    return PurePosixPath(DIRECTORY) / f"{download_id(url)}-{_filename(url)}"


def _parts(url: str):
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname \
                or parts.username is not None or parts.password is not None:
            raise ValueError
        _ = parts.port
    except ValueError:
        raise DownloadRefused("only http(s) URLs without credentials can be downloaded") from None
    return parts


def _check_mode(url: str, mode: str) -> None:
    if mode not in (terminal_net.REGISTRIES, terminal_net.OPEN):
        raise DownloadRefused("downloads need registries or open network mode")
    parts = _parts(url)
    if mode == terminal_net.OPEN:
        return
    host = terminal_net.normalize_host(parts.hostname or "")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    if host is None or (host, port) not in terminal_net.allowed():
        raise DownloadRefused(f"registry-only downloads do not reach {host or parts.hostname}:{port}")


def _known(url: str, digest: str = "") -> dict | None:
    from harness.sources import library

    try:
        rows = library.declarations()
    except library.SourceError:
        return None
    for row in rows:
        pinned = str(row.get("sha256") or "").lower()
        if not DIGEST.fullmatch(pinned):
            continue
        if digest and hmac.compare_digest(digest, pinned):
            return row
        if not digest and row.get("url") == url:
            return row
    return None


def _detect_licence(head: bytes) -> str:
    text = head.decode("utf-8", errors="ignore")
    found = SPDX.search(text)
    if found:
        return " ".join(found.group(1).strip().split())[:128]
    found = DECLARED_LICENCE.search(text)
    if found:
        return found.group(1)
    lowered = text.lower()
    for phrase, licence in LICENCES:
        if phrase.lower() in lowered:
            return licence
    if "creativecommons.org/publicdomain/zero/1.0" in lowered:
        return "CC0-1.0"
    if "creativecommons.org/licenses/by-sa/4.0" in lowered:
        return "CC-BY-SA-4.0"
    if "creativecommons.org/licenses/by/4.0" in lowered:
        return "CC-BY-4.0"
    return "unknown"


def _provenance(url: str, digest: str, head: bytes, previous: dict | None = None) -> dict:
    known = _known(url, digest)
    if known is not None:
        return {
            "licence": str(known["licence"]),
            "licence_source": "publisher",
            "source_id": str(known["id"]),
            "terms_url": str(known["terms_url"]),
            "verified": True,
            "verification": "verified against the publisher",
        }
    licence = _detect_licence(head) if head else str((previous or {}).get("licence") or "unknown")
    return {
        "licence": licence,
        "licence_source": "publisher" if (previous or {}).get("licence_source") == "publisher"
        else "detected" if licence != "unknown" else "unknown",
        "source_id": "",
        "terms_url": "",
        "verified": False,
        "verification": "recorded, not verified against a publisher",
    }


def _metadata(run_dir: Path, url: str, fetched: _Fetched, *, slot: str,
              cache_hit: bool = False) -> dict:
    at = _now()
    return {
        "id": download_id(url),
        "path": str(run_dir / _relative(url)),
        "slot": slot,
        "sha256": fetched.sha256,
        "size": fetched.size,
        "content_type": fetched.content_type,
        "requested_url": url,
        "final_url": fetched.final_url,
        "fetched_at": at,
        "cache_hit": cache_hit,
        **_provenance(url, fetched.sha256, fetched.head),
    }


def _append(run_dir: Path, record: dict) -> None:
    body = json.dumps(record, sort_keys=True, default=str)
    try:
        with anchored.parent_of(run_dir, FILE) as (directory, name):
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600, dir_fd=directory)
            try:
                size = os.fstat(fd).st_size
                prefix = "\n" if size and os.pread(fd, 1, size - 1) != b"\n" else ""
                os.write(fd, (prefix + body + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
    except OSError as exc:
        raise DownloadError(f"the download journal cannot be written safely: {exc}") from None


def listing(run_dir: Path) -> list[dict]:
    try:
        return jsonl.read_jsonl(Path(run_dir) / FILE)
    except (OSError, ValueError) as exc:
        raise DownloadError(f"the download journal cannot be read safely: {exc}") from None


def _hash_run_file(run_dir: Path, url: str, max_bytes: int) -> _Fetched | None:
    rel = _relative(url)
    try:
        with anchored.parent_of(run_dir, rel) as (directory, name):
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                             | os.O_CLOEXEC, dir_fd=directory)
            except FileNotFoundError:
                return None
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise DownloadError("a cached download is not a regular file")
                if info.st_size > max_bytes:
                    return None
                hasher, size, head = hashlib.sha256(), 0, bytearray()
                with os.fdopen(fd, "rb", closefd=False) as fh:
                    for chunk in iter(lambda: fh.read(CHUNK), b""):
                        size += len(chunk)
                        if size > max_bytes:
                            return None
                        hasher.update(chunk)
                        if len(head) < LICENCE_BYTES:
                            head.extend(chunk[:LICENCE_BYTES - len(head)])
            finally:
                os.close(fd)
    except FileNotFoundError:
        return None
    except DownloadError:
        raise
    except OSError as exc:
        raise DownloadError(f"a cached download cannot be read safely: {exc}") from None
    return _Fetched(size, hasher.hexdigest(), "", url, bytes(head))


def _cache(run_dir: Path, url: str, *, slot: str, max_bytes: int) -> dict | None:
    rows = [r for r in listing(run_dir) if r.get("id") == download_id(url)
            and r.get("requested_url") == url]
    known = _known(url)
    if not rows and known is None:
        return None
    found = _hash_run_file(run_dir, url, max_bytes)
    if found is None:
        return None
    previous = next((r for r in reversed(rows)
                     if r.get("sha256") == found.sha256 and r.get("size") == found.size), None)
    if previous is None and not (known and hmac.compare_digest(found.sha256, known["sha256"])):
        return None
    content_type = str((previous or {}).get("content_type") or "application/octet-stream")
    final_url = str((previous or {}).get("final_url") or url)
    fetched = _Fetched(found.size, found.sha256, content_type, final_url, found.head)
    record = _metadata(run_dir, url, fetched, slot=slot, cache_hit=True)
    if previous and not record["verified"]:
        record["fetched_at"] = str(previous.get("fetched_at") or record["fetched_at"])
    return record


def _copy_body(response, fh, *, max_bytes: int, watchdog=None, on_chunk=None) -> tuple[int, str, bytes]:
    length = response.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > max_bytes:
        raise DownloadSizeError(f"the download exceeds its {max_bytes}-byte limit")
    digest, size, head = hashlib.sha256(), 0, bytearray()
    while True:
        chunk = response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK)
        if watchdog is not None and watchdog.fired:
            raise TimeoutError("the download time limit was reached")
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise DownloadSizeError(f"the download exceeds its {max_bytes}-byte limit")
        if on_chunk is not None:
            on_chunk(len(chunk))
        digest.update(chunk)
        if len(head) < LICENCE_BYTES:
            head.extend(chunk[:LICENCE_BYTES - len(head)])
        fh.write(chunk)
    return size, digest.hexdigest(), bytes(head)


def _content_type(response) -> str:
    value = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    return value or "application/octet-stream"


def _location(response) -> str:
    return str(response.headers.get("Location") or "").strip()


def _download_local(url: str, fh, *, mode: str, max_bytes: int, on_chunk=None) -> _Fetched:
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        _check_mode(current, mode)
        request = urllib.request.Request(current, headers={
            "User-Agent": "Haskap provenance download", "Accept": "*/*",
            "Accept-Encoding": "identity", "Connection": "close"})
        try:
            response = egress_guard.urlopen(request, timeout=CONNECT_SECONDS, redirects=False)
        except urllib.error.HTTPError as exc:
            if exc.code in REDIRECTS and _location(exc):
                current = urljoin(current, _location(exc))
                exc.close()
                continue
            raise DownloadFetchError(f"the download returned HTTP {exc.code}") from None
        with response:
            if response.status in REDIRECTS:
                location = _location(response)
                if not location:
                    raise DownloadFetchError("the download returned an incomplete redirect")
                current = urljoin(current, location)
                continue
            if not 200 <= response.status < 300:
                raise DownloadFetchError(f"the download returned HTTP {response.status}")
            size, digest, head = _copy_body(response, fh, max_bytes=max_bytes,
                                            on_chunk=on_chunk)
            return _Fetched(size, digest, _content_type(response), current, head)
    raise DownloadFetchError(f"the download redirected more than {MAX_REDIRECTS} times")


def _download_public(url: str, fh, *, mode: str, max_bytes: int,
                     tls: ssl.SSLContext | None, on_chunk=None) -> _Fetched:
    from harness.providers.search import fetch as research

    deadline = time.monotonic() + TOTAL_SECONDS
    limits = research.Limits(max_bytes=max_bytes, total_seconds=TOTAL_SECONDS,
                             connect_seconds=CONNECT_SECONDS, max_redirects=MAX_REDIRECTS)
    context = tls or ssl.create_default_context()
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            _check_mode(current, mode)
            target = research._vet(current, local=False, requested=url, hop="")
            with research._exchange(target, requested=url, deadline=deadline,
                                    limits=limits, tls=context) as (response, watchdog, _address):
                if response.status in REDIRECTS:
                    location = _location(response)
                    if not location:
                        raise DownloadFetchError("the download returned an incomplete redirect")
                    current = urljoin(current, location)
                    continue
                if not 200 <= response.status < 300:
                    raise DownloadFetchError(f"the download returned HTTP {response.status}")
                size, digest, head = _copy_body(response, fh, max_bytes=max_bytes,
                                                watchdog=watchdog, on_chunk=on_chunk)
                return _Fetched(size, digest, _content_type(response), current, head)
    except research.FetchError as exc:
        raise DownloadFetchError(f"the download could not be fetched: {exc.reason}") from None
    raise DownloadFetchError(f"the download redirected more than {MAX_REDIRECTS} times")


def _temporary(directory: int) -> tuple[int, str]:
    for _ in range(20):
        name = ".download-" + secrets.token_hex(12)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600, dir_fd=directory)
            return fd, name
        except FileExistsError:
            continue
    raise DownloadError("a temporary download file cannot be created")


def _commit(run_dir: Path, url: str, writer: Callable, *, slot: str, checker,
            cache_hit: bool = False, expected_digest: str = "") -> dict:
    rel = _relative(url)
    temporary = ""
    try:
        with anchored.parent_of(run_dir, rel, create=True) as (directory, name):
            fd, temporary = _temporary(directory)
            with os.fdopen(fd, "wb") as fh:
                fetched = writer(fh)
                fh.flush()
                os.fsync(fh.fileno())
            if expected_digest and not hmac.compare_digest(fetched.sha256, expected_digest):
                raise DownloadChecksumError("the cached source failed sha256 verification")
            record = _metadata(run_dir, url, fetched, slot=slot, cache_hit=cache_hit)
            if checker is not None and checker(dict(record)) is False:
                raise DownloadRefused("the download checker refused this file")
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            temporary = ""
            os.fsync(directory)
        _append(run_dir, record)
        return record
    except DownloadError:
        raise
    except OSError as exc:
        raise DownloadError(f"the download cannot be written safely: {exc}") from None
    finally:
        if temporary:
            with anchored.parent_of(run_dir, rel, create=True) as (directory, _name):
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass


def _source_cache(run_dir: Path, url: str, *, slot: str, checker,
                  max_bytes: int) -> dict | None:
    from harness.sources import library

    known = _known(url)
    if known is None:
        return None
    try:
        source = library.cached_path(str(known["id"]))
    except (library.SourceError, OSError):
        return None
    if source is None:
        return None

    def writer(fh) -> _Fetched:
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise DownloadError("the source cache is not a regular file")
                digest, size, head = hashlib.sha256(), 0, bytearray()
                with os.fdopen(fd, "rb", closefd=False) as source_fh:
                    for chunk in iter(lambda: source_fh.read(CHUNK), b""):
                        size += len(chunk)
                        if size > max_bytes:
                            raise DownloadSizeError(
                                f"the download exceeds its {max_bytes}-byte limit")
                        digest.update(chunk)
                        if len(head) < LICENCE_BYTES:
                            head.extend(chunk[:LICENCE_BYTES - len(head)])
                        fh.write(chunk)
            finally:
                os.close(fd)
        except DownloadError:
            raise
        except OSError as exc:
            raise DownloadError(f"the source cache cannot be read safely: {exc}") from None
        return _Fetched(size, digest.hexdigest(), "application/octet-stream", url, bytes(head))

    return _commit(run_dir, url, writer, slot=slot, checker=checker,
                   cache_hit=True, expected_digest=str(known["sha256"]))


def download(run_dir: Path, url: str, *, slot: str, mode: str = terminal_net.REGISTRIES,
             approval: Callable | None = None, checker: Callable | None = None,
             max_bytes: int = MAX_BYTES, tls: ssl.SSLContext | None = None,
             interrupts: str = "") -> dict:
    """Downloads or reuses one URL, returning only its path and provenance metadata."""
    run_dir = Path(run_dir)
    url = url.strip()
    if not slot:
        raise DownloadError("a download needs its agent slot")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise DownloadError("max_bytes must be a positive integer")
    _check_mode(url, mode)
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        cached = _cache(run_dir, url, slot=slot, max_bytes=max_bytes)
        if cached is not None:
            if checker is not None and checker(dict(cached)) is False:
                raise DownloadRefused("the download checker refused this file")
            _append(run_dir, cached)
            return cached
        cached = _source_cache(run_dir, url, slot=slot, checker=checker, max_bytes=max_bytes)
        if cached is not None:
            return cached
        if approval is not None and approval(url) is False:
            raise DownloadRefused("the download was not approved")

        from harness.record import storage

        storage.check(run_dir, 0, agent=slot, interrupts=interrupts)
        streamed = 0

        def charge(amount: int) -> None:
            nonlocal streamed
            streamed += amount
            storage.check(run_dir, streamed, agent=slot, interrupts=interrupts)
            if mode == terminal_net.OPEN and not terminal_net.charge_bytes(run_dir, amount):
                raise DownloadSizeError("the run's Open-download byte limit was reached")

        def writer(fh) -> _Fetched:
            if local_only():
                return _download_local(url, fh, mode=mode, max_bytes=max_bytes,
                                       on_chunk=charge)
            return _download_public(url, fh, mode=mode, max_bytes=max_bytes, tls=tls,
                                    on_chunk=charge)

        return _commit(run_dir, url, writer, slot=slot, checker=checker)
    except DownloadError:
        raise
    except (urllib.error.URLError, OSError, http_client.HTTPException, TimeoutError) as exc:
        raise DownloadFetchError(f"the download could not be fetched: {exc}") from None


def record_command_files(run_dir: Path, before: dict, roots: list[Path], *, slot: str,
                         observed_hosts=()) -> list[dict]:
    """Records new or changed regular files; command URLs and host attribution stay unknown."""
    from harness.runtime import command_files

    after = command_files.snapshot(roots)
    out = []
    for path in command_files.changed(before, after):
        try:
            digest, size = command_files.sha256(path)
        except OSError as exc:
            raise DownloadError(f"a command output cannot be hashed: {exc}") from None
        identity = "dl-" + hashlib.sha256(
            ("command\0" + path + "\0" + digest).encode()).hexdigest()[:24]
        record = {
            "id": identity, "event": "command_download", "path": path, "slot": slot,
            "sha256": digest, "size": size, "content_type": "application/octet-stream",
            "requested_url": "unknown", "final_url": "unknown", "fetched_at": _now(),
            "cache_hit": False, "licence": "unknown", "licence_source": "unknown",
            "source_id": "", "terms_url": "", "verified": False,
            "verification": "recorded, not verified against a publisher",
            "observed_hosts": sorted(set(observed_hosts)),
            "attribution": "hosts observed during the call; the file's host and URL are unknown",
        }
        _append(run_dir, record)
        out.append(record)
    return out
