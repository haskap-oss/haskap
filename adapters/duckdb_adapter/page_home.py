# adapters/duckdb_adapter/page_home.py
# Purpose: The home of DuckDB's own page (its web UI), what its server starts with, and who writes
#   them. What stands in that home is obeyed as DuckDB starts (~/.duckdbrc, whose .shell lines are
#   programs; ~/.aws/config, which can name one; its stored secrets, which send a login to the address
#   they name), in a run that holds the person's accounts. So all of it is in the folder Haskap keeps
#   for the entry beside its home (harness.entries.homes.programs), which no run is given and
#   earlier versions do not know:
#   * PAGE: the page's home (their notebooks, stored secrets, settings, the server's certificate),
#     given to the page alone, which is the person's;
#   * SERVERS/<project>: the secrets the server's SQL stored in that project's runs. A server is given
#     none of this: it starts in a home of its run's own, with a copy of the page's start file, its
#     certificate and its secrets, and of its project's own secrets (server_home); what it stored is
#     kept when it ends (server_ended). One of the page's name is the page's, always;
#   * WAITING: the secrets stored before this version, when any run could store one: neither the page
#     nor a server has them until the person said yes in Settings (use) or forgets them;
#   * BEFORE/<number>: what stood in the entry's home for the page (OLD), as runs of an earlier version
#     could leave it, moved there in one step. The first time, what is wanted is copied from it as
#     plain files (_take): notebooks, the certificate, the plain settings of the start file
#     (plain_settings). Whatever stands there again later (a run made it, or an earlier version was
#     used again) is moved too, and nothing copied. Nothing in it is ever obeyed; the person sees and
#     forgets it in Settings.
# Used by: adapters/duckdb_adapter/runner.py (and so adapters/motherduck_adapter/runner.py),
#   tests/entries/test_duckdb_page_home.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from adapters._shared.injail import plain_file
from harness.entries import homes
from harness.runtime import anchored, file_lock

# In the home its runs are given: the page's, up to this version.
OLD = "ui-home"
PAGE, SERVERS, WAITING, BEFORE, GIVEN = f"{homes.OPEN}/page", "servers", "waiting", "before", "given"
# In the folder apart: {"take": the number in BEFORE still to be copied from, "" for none, "copied": the one
#   that was, "last": the last number given}.
STATE, LOCK, COPYING = "page-home.json", ".page-home.lock", "copying"
START, OWN = ".duckdbrc", ".duckdb"
SECRETS, ENDING = f"{OWN}/stored_secrets", ".duckdb_secret"
NOTEBOOKS, QUACK = f"{OWN}/extension_data/ui", f"{OWN}/extension_data/quack"
KEY, CERTIFICATE = f"{QUACK}/private_key.pem", f"{QUACK}/server.pem"
MOST = 1 << 20

# ---- The settings kept of an earlier version's start file: each line written anew from what is
# understood of it, whole.

# The command line's own settings of how it shows things.
SHOWN = frozenset((
    ".binary", ".changes", ".columns", ".decimal_sep", ".echo", ".header", ".headers", ".highlight",
    ".highlight_colors", ".highlight_results", ".large_number_rendering", ".maxrows", ".maxwidth",
    ".mode", ".nullvalue", ".rows", ".separator", ".startup_text", ".thousand_sep", ".timer",
    ".width"))
_SHOWS = re.compile(r"(\.[a-z_]+)((?: +[^ ]+)*)")
_ON, _COUNT, _SIZE = "true|false|on|off|0|1", "[1-9][0-9]{0,8}", r"[0-9]{1,9}(?:\.[0-9]{1,3})?[ ]?[kmgt]i?b"
# DuckDB's settings that only say how it works or shows, and the values each takes.
PLAIN = {
    **dict.fromkeys(("threads", "worker_threads", "external_threads", "max_expression_depth", "pivot_limit",
                     "progress_bar_time", "perfect_ht_threshold", "ordered_aggregate_threshold"), _COUNT),
    **dict.fromkeys(("memory_limit", "max_memory", "max_temp_directory_size", "checkpoint_threshold",
                     "wal_autocheckpoint", "operator_memory_limit"), _SIZE),
    **dict.fromkeys(("binary_as_string", "enable_external_file_cache", "enable_geoparquet_conversion",
                     "enable_http_metadata_cache", "enable_macro_dependencies", "enable_optimizer", "enable_progress_bar", "enable_progress_bar_print",
                     "enable_view_dependencies", "error_on_division_by_zero", "ieee_floating_point_ops",
                     "immediate_transaction_mode", "integer_division", "order_by_non_integer_literal",
                     "parquet_metadata_cache", "prefer_range_joins", "preserve_insertion_order",
                     "scalar_subquery_error_on_multiple_rows"), _ON),
    "timezone": r"[a-z0-9_+\-/]{1,64}",
    "default_collation": r"(?:binary|nocase|noaccent|nfc|[a-z]{2})(?:\.(?:nocase|noaccent|nfc))*",
    "default_order": "asc|desc|ascending|descending",
    **dict.fromkeys(("default_null_order", "null_order"),
                    "nulls[_ ](?:first|last)(?:_on_asc_(?:first|last)_on_desc)?"),
    "explain_output": "all|optimized_only|physical_only",
    "preserve_identifier_case": "true|false|preserve_case|lowercase|uppercase",
}
_SETS = re.compile(
    r"""[ \t]*(?:SET|PRAGMA)[ \t]+(?:(GLOBAL|SESSION|LOCAL)[ \t]+)?("?)([a-z_]+)\2[ \t]*(?:=|[ \t]TO[ \t])[ \t]*
        (?:'([^'\\]*)'|([a-z0-9_.+\-]+))[ \t]*(?:;|(?=--)|$)""", re.IGNORECASE | re.VERBOSE | re.ASCII)
_REMARK = re.compile(r"[ \t]*(?:--.*)?")


# Returns: Whether ``value`` is one that setting ``name`` takes (DuckDB does not start on another).
def _taken(name: str, value: str) -> bool:
    import zoneinfo

    if not re.fullmatch(PLAIN.get(name, "(?!)"), value, re.IGNORECASE | re.ASCII):
        return False
    return name != "timezone" or value.lower() in {z.lower() for z in zoneinfo.available_timezones()}


# Returns: The lines of start file ``text`` that only set how DuckDB shows or counts, each written
#   anew from its parts; a line that holds anything else is left out whole.
def plain_settings(text: str) -> list[str]:
    kept: list[str] = []
    for line in text.split("\n"):
        line = line.replace("\t", " ").strip(" \r")
        if not line.isprintable():
            continue
        if (m := _SHOWS.fullmatch(line)) is not None:
            if m[1] in SHOWN and line[-1] != "\\" and not line.count('"') % 2 and not line.count("'") % 2:
                kept.append(line)
            continue
        sets, at = [], 0
        while (m := _SETS.match(line, at)) is not None:
            scope, _, name, quoted, bare = m.groups()
            value = bare if quoted is None else quoted
            if not _taken(name.lower(), value):
                break
            sets.append(f"SET {scope.upper() + ' ' if scope else ''}{name.lower()} = '{value}';")
            at = m.end()
        kept += sets if _REMARK.fullmatch(line, at) else []
    return kept


# ---- Its places

# The entry's home, which its runs may be given, and the folder beside it, which none is.
class Kept(NamedTuple):
    home: Path
    apart: Path

    @property
    def page(self) -> Path:
        return self.apart / PAGE


def kept(entry_id: str) -> Kept:
    home = homes.home(entry_id)
    return Kept(home, homes.closed(home))


@contextlib.contextmanager
def _locked(k: Kept):
    with open(k.apart / LOCK, "a+b") as fh:
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        yield


def _json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(k: Kept, rel: str, doc: dict) -> None:
    anchored.put_bytes(k.apart, rel, (json.dumps(doc, indent=1) + "\n").encode(), mode=0o600)


# Returns: The files below folder ``rel`` of ``root``, by their names there: plain files alone, no link
#   followed, ``deep`` folders down; a folder that is not there has none.
def _files(root: Path, rel: str, deep: int = 20) -> Iterator[str]:
    try:
        with anchored.parent_of(root, f"{rel}/x") as (d, _):
            found = [(n, anchored.lstat_at(d, n).st_mode) for n in sorted(anchored.names_at(d))]
    except OSError:
        return
    for name, mode in found:
        if stat.S_ISDIR(mode) and deep:
            yield from _files(root, f"{rel}/{name}", deep - 1)
        elif stat.S_ISREG(mode):
            yield f"{rel}/{name}"


# Returns: What plain file ``rel`` of ``root`` holds; None when there is none, or more than a file of its
#   kind ever holds.
def _bytes(root: Path, rel: str) -> bytes | None:
    try:
        data = anchored.read_bytes(root, rel, MOST + 1)
    except OSError:
        return None
    return data if data is not None and len(data) <= MOST else None


# Returns: The stored secrets in folder ``rel`` of ``root`` ({file name: what it holds}).
def _stored(root: Path, rel: str) -> dict[str, bytes]:
    got = {f.rpartition("/")[2]: _bytes(root, f) for f in _files(root, rel)
           if f.endswith(ENDING) and "/" not in f[len(rel) + 1:]}
    return {n: d for n, d in got.items() if d is not None}


# ---- What an earlier version left

# Returns: Whether a page of an earlier version has its notebooks in ``root`` open now.
def _open_still(root: Path) -> bool:
    if os.name != "posix":
        return False                  # (Windows moves no folder with an open file: PermissionError.)
    import fcntl

    for rel in _files(root, NOTEBOOKS):
        if rel.endswith(".db"):
            with contextlib.suppress(FileNotFoundError), anchored.opened(root, rel) as fh:
                try:
                    fcntl.lockf(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except OSError:
                    return True
    return False


# Moves what stands in the entry's home for the page out of every run's reach, and the first time copies
#   what is wanted from it, before a run of this version starts. ``needed``: the run is the page or
#   the server, which cannot do without.
# Returns: (what the run says of it, what of the home the run must not see).
# Errors: ValueError when a page of an earlier version is open and this run needs what it has.
def settle(k: Kept, needed: bool) -> tuple[list[str], tuple[Path, ...]]:
    said: list[str] = []
    old = k.home / OLD
    k.home.mkdir(parents=True, exist_ok=True)
    with _locked(k):
        state = _state(k)
        if os.path.lexists(old):
            moved = not _open_still(old) and _move(k, old, state)
            if not moved and needed:
                raise ValueError("the page an earlier version of Haskap opened is still open: stop it "
                                 "first, so that its notebooks can come along")
            if not moved:
                return said, (old,)
            said.append("what runs of an earlier version could have left for DuckDB's page is put aside: "
                        "Settings > Memory shows it")
        if "take" not in state:
            state["take"] = "1" if (k.apart / BEFORE / "1").is_dir() else ""
            _write(k, STATE, state)
        if state["take"]:
            try:
                _take(k, k.apart / BEFORE / state["take"] / OLD)
            except OSError:
                if needed:
                    raise
            else:
                _write(k, STATE, {**state, "take": "", "copied": state["take"]})
        anchored.folder(k.apart, f"{PAGE}/{OWN}")
    if needed and (n := len(_stored(k.apart, WAITING))):
        said.append(f"{n} secret{'s' * (n > 1)} stored before this version of Haskap wait"
                    f"{'s' * (n == 1)} for your yes: Settings > Memory")
    return said, ()


def _state(k: Kept) -> dict:
    return {"last": 0, "copied": "", **_json(k.apart / STATE)}


# Moves ``old`` to the next number in BEFORE, in one step. Returns: Whether it could be.
def _move(k: Kept, old: Path, state: dict) -> bool:
    n = state["last"] + 1
    while os.path.lexists(k.apart / BEFORE / str(n) / OLD):
        n += 1
    state["last"] = n
    if "take" in state:
        _write(k, STATE, state)
    to = anchored.folder(k.apart, f"{BEFORE}/{n}")
    try:
        os.rename(old, to / OLD)
    except (PermissionError, FileNotFoundError) as exc:
        with contextlib.suppress(OSError):
            to.rmdir()
        return isinstance(exc, FileNotFoundError)     # (A run of an earlier version took it away.)
    return True


# Copies what is wanted from ``old``, where a run of an earlier version may still be writing, to the
#   page's home, and moves its stored secrets to WAITING. What the page has already stays.
def _take(k: Kept, old: Path) -> None:
    if old.is_symlink() or not old.is_dir():
        return
    page = anchored.folder(k.apart, PAGE)
    if not any(_files(page, NOTEBOOKS)):
        # (All of them or none: a copy cut short, as by a full disk, is made anew the next time.)
        if (k.apart / COPYING).is_dir():
            file_lock.rmtree(k.apart / COPYING)
        made = anchored.folder(k.apart, COPYING)
        for rel in _files(old, NOTEBOOKS):
            with contextlib.suppress(FileNotFoundError, PermissionError, anchored.UnsafePath):
                anchored.put_file(old, rel, made, rel)
                (made / rel).chmod(0o600)
        if (made / NOTEBOOKS).is_dir():
            file_lock.rmtree(anchored.folder(page, NOTEBOOKS))
            os.rename(made / NOTEBOOKS, page / NOTEBOOKS)
        file_lock.rmtree(made)
    pair = _bytes(old, KEY), _bytes(old, CERTIFICATE)
    if _bytes(page, KEY) is None and _belong(*pair):
        for rel, data in zip((KEY, CERTIFICATE), pair, strict=True):
            anchored.put_bytes(page, rel, data, mode=0o600)
    start = _bytes(old, START)
    if start is not None and not os.path.lexists(page / START):
        lines = plain_settings(start.decode("utf-8", "replace"))
        if lines:
            anchored.put_bytes(page, START, ("\n".join(lines) + "\n").encode())
    for name, data in _stored(old, SECRETS).items():
        anchored.put_bytes(k.apart, f"{WAITING}/{name}", data, mode=0o600)
        anchored.unlink(old, f"{SECRETS}/{name}")


# ---- Its server

# Returns: Whether ``key`` is a private key and ``cert`` its certificate.
def _belong(key: bytes | None, cert: bytes | None) -> bool:
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        return load_pem_private_key(key or b"", None).public_key() == \
            x509.load_pem_x509_certificate(cert or b"").public_key()
    except (ValueError, TypeError):
        return False


# Makes the key and certificate the server shows the person's other computers, as DuckDB's quack makes
#   them, when the page's home has none: here, so that no run ever writes them.
def certificate(k: Kept) -> None:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    with _locked(k):
        if _belong(_bytes(k.page, KEY), _bytes(k.page, CERTIFICATE)):
            return
        key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.UTC)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650)).sign(key, hashes.SHA256()))
        anchored.put_bytes(k.page, KEY, key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()), mode=0o600)
        anchored.put_bytes(k.page, CERTIFICATE, cert.public_bytes(serialization.Encoding.PEM), mode=0o600)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Returns: Where it is noted what the server whose home is ``home`` was given.
def _note(home: Path) -> str:
    return f"{GIVEN}/{_sha(os.fsencode(os.path.abspath(home)))}.json"


# Makes ``home``, the home of a server's run of ``project``: it starts as the page does, with its
#   certificate and secrets, and with the secrets the project's own server runs stored under other names.
def server_home(k: Kept, project: str, home: Path) -> None:
    with _locked(k):
        for rel in (START, KEY, CERTIFICATE):
            if (data := _bytes(k.page, rel)) is not None:
                anchored.put_bytes(home, rel, data, mode=0o600)
        ours, own = _stored(k.page, SECRETS), _stored(k.apart, f"{SERVERS}/{project}")
        anchored.folder(home, SECRETS, mode=0o700)
        for name, data in {**own, **ours}.items():
            anchored.put_bytes(home, f"{SECRETS}/{name}", data, mode=0o600)
        for note in _files(k.apart, GIVEN):       # (Of runs that were cut off, and are gone.)
            if not os.path.isdir(_json(k.apart / note).get("home", "")):
                anchored.unlink(k.apart, note)
        _write(k, _note(home), {"home": os.path.abspath(home), "project": project, "page": sorted(ours),
                                "own": {n: _sha(d) for n, d in own.items() if n not in ours}})


# Keeps for ``home``'s project the secrets its server stored, changed or dropped there, now that its run
#   ended (another server of the project may have ended meanwhile); none of the page's names.
def server_ended(k: Kept, home: Path) -> None:
    with _locked(k):
        note = _json(k.apart / _note(home))
        if not note:
            return
        folder, was = f"{SERVERS}/{note['project']}", note["own"]
        there = (home / SECRETS).is_dir() and not plain_file.leads_out(home / SECRETS, home)
        now, own = _stored(home, SECRETS), _stored(k.apart, folder)
        for name, data in now.items():
            if name not in note["page"] and _sha(data) != was.get(name):
                anchored.put_bytes(k.apart, f"{folder}/{name}", data, mode=0o600)
        for name in was if there else ():
            if name not in now and name in own and _sha(own[name]) == was[name]:
                anchored.unlink(k.apart, f"{folder}/{name}")
        anchored.unlink(k.apart, _note(home))


# ---- What it keeps, for the person

# Settings of a secret that say where it sends a login.
_WHERE = ("host", "hostaddr", "endpoint", "url", "uri", "http_proxy", "account_name", "server")


# Returns: (its type, its name, the addresses it is for and sends to) of the stored secret ``data``
#   (DuckDB's own form: fields 100 its type, 101 its provider, 102 its name, 103 its scope, then its
#   settings by name). Errors: ValueError when it is not one.
def _about(data: bytes) -> tuple[str, str, list[str]]:
    at = 0

    def number() -> int:
        nonlocal at
        n = shift = 0
        while True:
            if at >= len(data) or shift > 28:
                raise ValueError("it ends early")
            n, more = n | (data[at] & 127) << shift, data[at] & 128
            at, shift = at + 1, shift + 7
            if not more:
                return n

    def text() -> str:
        nonlocal at
        n = number()
        at += n
        if at > len(data):
            raise ValueError("it ends early")
        return data[at - n:at].decode("utf-8", "replace")

    def field(n: int) -> bool:
        nonlocal at
        there = data[at:at + 2] == n.to_bytes(2, "little")
        at += 2 if there else 0
        return there

    got = [text() if field(n) else "" for n in (100, 101, 102)]
    if not got[0] or not got[2]:
        raise ValueError("it is no secret of DuckDB's")
    where = [text() for _ in range(min(number(), 50))] if field(103) else []
    rest = at
    for name in _WHERE:
        # (A setting: field 102 its name, then its value, a text: type 25, field 102 what it is.)
        key = b"f\0" + bytes([len(name)]) + name.encode() + b"\xff\xff"
        i = data.lower().find(key, rest)
        while i >= 0:
            at = i + len(key)
            if data[at:at + 2] == b"d\0":
                value, sign = "?", b"d\0d\0\x19\xff\xffe\0\0f\0"
                if data.startswith(sign, at):
                    at += len(sign)
                    value = _address(text())
                where += [f"{name}: {value}"] if value else []
            i = data.lower().find(key, i + 1)
    return got[0], got[2], where


# Returns: Address ``value`` without a login in it; "?" when it may hold one that is not told apart.
def _address(value: str) -> str:
    m = re.fullmatch(r"(?:[a-z][a-z0-9+.-]*://)?(?:[^/@?#\s]*@)?([\w.-]+(?::[0-9]{1,5})?|\[[0-9a-f:.]+\]"
                     r"(?::[0-9]{1,5})?|/[\w./-]*)(/[\w./-]*)?(?:[?#][^@]*)?", value, re.IGNORECASE)
    return (m[1] + (m[2] or "") if m else "?") if value else ""


def _said(text: str, most: int) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)[:most]


# Returns: What it keeps: [{"id", "at" (its folder and its path there), "what" ("page", "server",
#   "waiting": a stored secret; "before": what an earlier version left), "name", "type" ("" for a secret
#   that cannot be read), "scope", "project" (a server's)}]. Never a secret's value.
def things(k: Kept) -> list[dict]:
    found = [("page", "", k.page, SECRETS), ("waiting", "", k.apart, WAITING)]
    with contextlib.suppress(OSError):
        found += [("server", p, k.apart, f"{SERVERS}/{p}") for p in sorted(os.listdir(k.apart / SERVERS))]
    out = []
    for what, project, root, rel in found:
        for name, data in _stored(root, rel).items():
            try:
                kind, called, scope = _about(data)
                if what == "waiting" and called.lower() != name.removesuffix(ENDING).lower():
                    raise ValueError("it is not the one its file is named after")
            except ValueError:
                kind, called, scope = "", name.removesuffix(ENDING), []
            out.append({"id": ":".join(("secret", what, *([project] if project else []), name)),
                        "at": (root, f"{rel}/{name}"), "what": what, "project": project,
                        "name": _said(called, 80), "type": _said(kind, 40),
                        "scope": [_said(x, 200) for x in scope]})
    with contextlib.suppress(OSError):
        out += [{"id": f"before:{n}", "at": (k.apart, f"{BEFORE}/{n}"), "what": "before", "project": "",
                 "name": n, "type": "", "scope": []}
                for n in sorted(os.listdir(k.apart / BEFORE), key=lambda n: (len(n), n))]
    return out


# Returns: Whether the page's notebooks and settings were copied from ``thing``, what an earlier version left.
def copied(k: Kept, thing: dict) -> bool:
    return _state(k)["copied"] == thing["name"]


# Returns: The names of the files in ``thing``, what an earlier version left.
def names(thing: dict) -> list[str]:
    root, rel = thing["at"]
    top = f"{rel}/{OLD}"
    return [_said(f[len(top) + 1:], 200) for f in _files(root, top)]


# Gives the page and its servers the waiting secret ``thing``, as the person said yes to it.
# Errors: Taken when the page has one of that name; ValueError when DuckDB would not read it.
def use(k: Kept, thing: dict) -> None:
    root, rel = thing["at"]
    with _locked(k):
        name, data = rel.rpartition("/")[2], _bytes(root, rel)
        if data is None or not thing["type"]:
            raise ValueError("it cannot be read")
        if name in _stored(k.page, SECRETS) or any(
                x["what"] == "page" and x["name"].lower() == thing["name"].lower() for x in things(k)):
            raise Taken
        anchored.folder(k.page, SECRETS, mode=0o700)
        anchored.put_bytes(k.page, f"{SECRETS}/{name}", data, mode=0o600)
        anchored.unlink(root, rel)


class Taken(ValueError):
    pass


def forget(k: Kept, thing: dict) -> None:
    root, rel = thing["at"]
    with _locked(k):
        if thing["what"] != "before":
            anchored.unlink(root, rel)
            return
        state = _state(k)
        _write(k, STATE, {**state, **{x: "" for x in ("take", "copied") if state.get(x) in ("", thing["name"], None)}})
        file_lock.rmtree(root / rel)
