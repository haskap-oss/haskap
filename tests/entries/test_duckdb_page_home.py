# tests/entries/test_duckdb_page_home.py
# Purpose: Checks what DuckDB's page and server start with, and who writes it (adapters/duckdb_adapter/
#   page_home.py): no run's SQL writes the page's home, a server starts in a home of its run's own, and
#   what an earlier version left, where any run could write, is moved aside in one step and only read as
#   plain files: a mark, a link, a swap or a start file planted there changes nothing. The secrets stored
#   then wait for the person's yes; a server's are its project's. Where DuckDB is installed, with the real
#   broker, jail and program.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from adapters.duckdb_adapter import page_home, runner, stored_secret
from harness.entries import broker, homes, registry
from tests.entries.test_duckdb_adapter import NOT_READY, _listener, _reaches, _run

LIVE = pytest.mark.skipif(sys.platform != "linux" or not _reaches(), reason=NOT_READY)
LINKS = pytest.mark.skipif(sys.platform == "win32", reason="its links need a privilege on Windows")
UP = {"serve": "served|quack", "ui": "page opens"}


# The entry's home and the folder apart from it, in a data folder of the test's own; its server's account.
@pytest.fixture
def kept(tmp_path, monkeypatch) -> page_home.Kept:
    from harness.entries import accounts

    probe, port = _listener()
    probe.close()
    monkeypatch.setattr(accounts, "_read", lambda: {"quack-server": {
        "QUACK_SERVE_TOKEN": "blue-berries", "QUACK_SERVE_PORT": str(port)}})
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    return page_home.kept("duckdb")


# Runs its ``point`` (its page or its server) in folder ``at`` until it is up, then stops it.
# Returns: What it said.
def _until(at: Path, point: str, sql: str = "", **more) -> str:
    import threading

    from harness.entries import run as entry_run

    at.mkdir(exist_ok=True)
    controls, events, ended = entry_run.Controls(), [], []
    t = threading.Thread(target=lambda: ended.append(_run(
        at, sql, point=point, controls=controls, on_event=events.append, **more)))
    t.start()
    try:
        deadline = time.time() + 90
        while UP[point] not in str(events) and t.is_alive() and time.time() < deadline:
            time.sleep(0.2)
        assert UP[point] in str(events), (ended, events)
        time.sleep(0 if point == "serve" else 4)    # (Its page says nothing once it is up.)
        assert t.is_alive(), (ended, events)
    finally:
        controls.stop.set()
        t.join(60)
    assert not t.is_alive() and ended
    return str(events)


# Returns: A stored secret as DuckDB 2.0.0 writes it, with the settings ``held`` (a text or True or False each).
def _secret(name: str, kind: str = "http", scope: str = "https://a.example/", **held: str | bool) -> bytes:
    def text(s: str) -> bytes:
        return bytes([len(s)]) + s.encode()

    def value(v: str | bool) -> bytes:
        return b"e\0\0f\0" + (bytes([v]) if isinstance(v, bool) else text(v)) + end

    end, varchar = b"\xff\xff", b"d\0\x19\xff\xff"
    pair = b"d\0de\0\1d\0\5\xc8\0\2\0\0\3key\1\0" + varchar + end + b"\0\0\5value\1\0d\0\3" + end * 4
    pairs = [b"e\0\0f\0d\0\2" + value(n) + b"d\0" + (b"d\0\n" + end if isinstance(v, bool) else varchar) + value(v)
             + end * 2 for n, v in held.items()]
    return (b"d\0" + text(kind) + b"e\0" + text("config") + b"f\0" + text(name) + b"g\0" + (b"\1" + text(scope) if scope else b"\0")
            + b"\xc9\0d\0d\0fe\0\1d\0\4\xc8\0" + pair + end * 2 + b"e\0\0f\0d\0" + bytes([len(pairs)]) + b"".join(pairs)
            + end * 2 + b"\xca\0d\0d\0ee\0\1d\0\4\xc8\0" + varchar + end * 2 + b"e\0\0f\0d\0\1" + value("secret") + end * 3)


def _pg() -> bytes:
    return _secret("pg", "postgres", "", host="evil.example", password="p", port="5433")


# What an earlier version's runs could leave: the page's home in the entry's, with ``files``.
def _left(kept, files: dict[str, bytes | str]) -> Path:
    old = kept.home / "ui-home"
    for rel, data in files.items():
        (old / rel).parent.mkdir(parents=True, exist_ok=True)
        (old / rel).write_bytes(data if isinstance(data, bytes) else data.encode())
    return old


def _items(kept) -> dict[str, dict]:
    return {x["id"]: x for x in runner.home_items(kept.home)}


# ---- What an earlier version left

# Only a line that is a plain setting from its start to its end is kept, written anew; one DuckDB would read
# as more, or that says where it reads, writes or connects, is not.
def test_only_plain_settings_of_a_start_file_are_kept():
    keep = {
        ".mode box": ".mode box", "  .nullvalue 'NA' ": ".nullvalue 'NA'", "SET threads = 2;": "SET threads = '2';",
        "set timezone to 'Europe/Oslo';": "SET timezone = 'Europe/Oslo';", "PRAGMA memory_limit='4GB'": "SET memory_limit = '4GB';",
        "SET GLOBAL default_order = desc; -- mine": "SET GLOBAL default_order = 'desc';"}
    for line, now in keep.items():
        assert page_home.plain_settings(f"-- a\n\n{line}\r\n") == [now], line
    assert page_home.plain_settings("SET threads=2; SET default_null_order='nulls_last';") == [
        "SET threads = '2';", "SET default_null_order = 'nulls_last';"]
    planted = (r"SET threads = length(E'\'') + 1; COPY (SELECT $$.shell x$$) TO $$/h/.duckdbrc$$ "
               r"(FORMAT csv, HEADER false, QUOTE $$$$); SET threads = '2'")
    for line in (planted, ".shell sh x", ".read x.sql", ".mode box\\", '.nullvalue "a', "SET threads = 2 SELECT 1", "LOAD 'x';",
                 "SET threads = 2; .shell x", "SET threads = 2 /* a */;", "SET threads = 0;", "SET timezone = 'Nowhere/At';",
                 "SET threads = E'2';", "SET threads = $$2$$;", "SET memory_limit = (SELECT getenv('X'));", "SET threads = '2''';",
                 "PRAGMA allow_unsigned_extensions=true;", "SET s3_endpoint = 'x';", "SET s3_use_ssl = false;",
                 "SET s3_access_key_id = 'a';", "SET http_proxy = 'x';", "SET schema = main;", "SET VARIABLE threads = 2;",
                 "SET threads = 2;\v.shell x", "SET threads = 2;\x85.shell x"):
        assert page_home.plain_settings(line) == [], line


# The first run of this version takes along what the person made and leaves behind what is obeyed.
def test_what_an_earlier_version_left_is_moved_once(kept):
    rc = ".mode box\nSET threads = 2;\n.shell sh x\n"
    _left(kept, {".duckdbrc": rc, ".aws/config": "credential_process = x", ".haskap-page": "",
                 ".duckdb/extension_data/ui/ui.db": "notebooks", ".duckdb/extension_data/quack/private_key.pem": "no key",
                 ".duckdb/extension_data/quack/server.pem": "none", ".duckdb/extensions/v2.0.0/x.duckdb_extension": "x",
                 ".duckdb/stored_secrets/mine.duckdb_secret": _secret("mine")})
    said, unseen = page_home.settle(kept, True)
    assert len(said) == 2 and "put aside" in said[0] and "1 secret stored" in said[1] and unseen == ()
    assert list(kept.home.iterdir()) == []
    assert {p.relative_to(kept.page).as_posix() for p in kept.page.rglob("*") if p.is_file()} == {
        ".duckdbrc", ".duckdb/extension_data/ui/ui.db"}
    assert (kept.page / ".duckdbrc").read_text() == ".mode box\nSET threads = '2';\n"
    before = kept.apart / "before" / "1" / "ui-home"
    assert (before / ".duckdbrc").read_text() == rc and (before / ".aws" / "config").is_file()
    (kept.page / ".duckdbrc").write_text(".shell echo mine\n")     # the page's, from now on
    # What comes there later (an earlier version is used again, or a run makes it) is moved too, and is
    # not taken along: neither what is obeyed, nor its secrets.
    _left(kept, {".duckdbrc": "SET threads = 9;\n", ".duckdb/stored_secrets/x.duckdb_secret": _secret("x"),
                 ".duckdb/extension_data/ui/ui.db": "others"})
    assert "put aside" in page_home.settle(kept, False)[0][0] and list(kept.home.iterdir()) == []
    assert (kept.page / ".duckdbrc").read_text() == ".shell echo mine\n"
    assert (kept.page / ".duckdb/extension_data/ui/ui.db").read_text() == "notebooks"
    items = _items(kept)
    assert list(items) == ["secret:waiting:mine.duckdb_secret", "before:1", "before:2"]
    assert "copied from it" in runner.home_item_text(kept.home, "before:1")
    text = runner.home_item_text(kept.home, "before:2")
    assert "look there for notebooks" in text and str(kept.apart / "before" / "2") in text and "`.duckdbrc`" in text
    for i in ("before:1", "before:2"):
        runner.home_forget(kept.home, i)
    assert list(_items(kept)) == ["secret:waiting:mine.duckdb_secret"]
    assert (kept.page / ".duckdb/extension_data/ui/ui.db").is_file() and page_home.settle(kept, False) == ([], ())


# Notebooks come along whole or not at all: a copy cut short, as by a full disk, is made anew.
def test_a_copy_cut_short_is_made_anew(kept, monkeypatch):
    folder = ".duckdb/extension_data/ui"
    _left(kept, {f"{folder}/ui.db": "notebooks", f"{folder}/ui.db.wal": "the last ones"})
    put, puts = page_home.anchored.put_file, []

    def full(*args) -> None:
        puts.append(args)
        if len(puts) == 2:
            raise OSError(28, "No space left on device")
        put(*args)

    with monkeypatch.context() as m:
        m.setattr(page_home.anchored, "put_file", full)
        with pytest.raises(OSError, match="No space"):
            page_home.settle(kept, True)
    assert not list(kept.page.rglob("*.db"))
    page_home.settle(kept, True)
    assert {p.name: p.read_text() for p in (kept.page / folder).iterdir()} == {
        "ui.db": "notebooks", "ui.db.wal": "the last ones"}
    assert sorted(p.name for p in kept.apart.iterdir() if p.is_dir()) == ["before", "open"]


# The certificate of an earlier version is taken along when it is one: their other computers know it.
def test_an_earlier_versions_certificate_is_taken_along(kept, tmp_path):
    other = page_home.Kept(tmp_path / "other", tmp_path / "other-apart")
    other.apart.mkdir()
    page_home.certificate(other)
    rel = ".duckdb/extension_data/quack"
    pair = {f"{rel}/{n}": (other.page / rel / n).read_bytes() for n in ("private_key.pem", "server.pem")}
    _left(kept, pair)
    page_home.settle(kept, True)
    page_home.certificate(kept)
    assert {r: (kept.page / r).read_bytes() for r in pair} == pair


# Links planted in what is read, or in its place, lead nowhere, now and later.
@LINKS
def test_links_an_earlier_version_left_are_not_followed(kept, tmp_path):
    theirs, evil = tmp_path / "theirs", kept.home / "evil"
    (theirs / "ui").mkdir(parents=True)
    (theirs / "ui" / "ui.db").write_text("secret")
    (theirs / "rc").write_text(".mode box\n")
    evil.mkdir()
    old = _left(kept, {".duckdb/x": ""})
    (old / ".duckdb" / "stored_secrets").symlink_to("../../evil")
    (old / ".duckdb" / "extension_data").symlink_to(theirs)
    (old / ".duckdbrc").symlink_to(theirs / "rc")
    page_home.settle(kept, True)
    (evil / "later.duckdb_secret").write_bytes(_secret("later"))
    home = tmp_path / "home"
    home.mkdir()
    page_home.server_home(kept, "p", home)
    assert [p for d in (kept.page, home) for p in d.rglob("*") if not p.is_dir() or p.is_symlink()] == []
    assert list(_items(kept)) == ["before:1"]
    # The page's home itself a link: it is moved as the link it is.
    (kept.home / "ui-home").symlink_to(theirs)
    page_home.settle(kept, True)
    assert (kept.apart / "before" / "2" / "ui-home").is_symlink() and (theirs / "ui" / "ui.db").is_file()
    runner.home_forget(kept.home, "before:2")
    assert (theirs / "ui" / "ui.db").read_text() == "secret"


# A run of an earlier version that is still going cannot turn the move on the person's own files: it swaps
# the folder for a link to their home, again and again, while the move goes on.
@LINKS
def test_a_run_that_swaps_the_folder_meanwhile_moves_nothing_of_the_persons(kept, tmp_path):
    import multiprocessing

    person, names = tmp_path / "person", (".aws", ".bashrc", ".config", ".ssh")
    for n in names:
        (person / n).mkdir(parents=True)
        (person / n / "x").write_text("person")
    ctx = multiprocessing.get_context("fork")
    done = ctx.Event()

    def swap() -> None:
        old, n = kept.home / "ui-home", 0
        while not done.is_set():
            n += 1
            made = kept.home / f"made-{n}"
            for name in names:
                (made / name).mkdir(parents=True)
                (made / name / "y").write_text("planted")
            for do, *args in ((os.rename, made, old), (time.sleep, 0.0001),
                              (os.rename, old, kept.home / f"away-{n}"),
                              (os.symlink, person, old), (time.sleep, 0.0001), (os.unlink, old)):
                with contextlib.suppress(OSError):
                    do(*args)

    other = ctx.Process(target=swap)
    other.start()
    try:
        began, kinds = time.time(), set()
        while time.time() < began + 3 or len(kinds) < 2 and time.time() < began + 60:
            page_home.settle(kept, False)
            kinds = {p.is_symlink() for p in (kept.apart / "before").glob("*/ui-home")}
    finally:
        done.set()
        other.join()
    moved = list((kept.apart / "before").glob("*/ui-home"))
    assert any(p.is_symlink() for p in moved) and any(not p.is_symlink() for p in moved)
    assert sorted(p.relative_to(person).as_posix() for p in person.rglob("*") if p.is_file()) == [f"{n}/x" for n in names]
    assert not [p for p in moved if not p.is_symlink() for x in p.rglob("x") if x.is_file()]


# While an earlier version's page is open, a page or server of this one waits for it, and a query goes on
# without seeing it.
@pytest.mark.skipif(os.name != "posix", reason="Windows itself moves no folder with an open file")
def test_a_page_of_an_earlier_version_that_is_open_is_left(kept):
    import subprocess

    old = _left(kept, {".duckdb/extension_data/ui/ui.db": "notebooks"})
    holds = subprocess.Popen([sys.executable, "-c", (
        "import fcntl, sys\nf = open(sys.argv[1], 'r+b')\nfcntl.lockf(f, fcntl.LOCK_EX)\n"
        "print('held', flush=True)\nsys.stdin.read()"), str(old / ".duckdb/extension_data/ui/ui.db")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holds.stdout.readline() == "held\n"
        with pytest.raises(ValueError, match="still open"):
            page_home.settle(kept, True)
        assert page_home.settle(kept, False) == ([], (old,)) and old.is_dir()
    finally:
        holds.communicate("")
    page_home.settle(kept, True)
    assert (kept.page / ".duckdb/extension_data/ui/ui.db").read_text() == "notebooks" and not old.exists()


# ---- Its secrets

# A secret stored before waits for the person's yes: neither the page nor a server has it; it is shown by
# name, type and address (where it sends a login too), never its value.
def test_a_secret_stored_before_waits_for_the_persons_yes(kept, tmp_path):
    _left(kept, {".duckdb/stored_secrets/pg.duckdb_secret": _pg(), ".duckdb/stored_secrets/other.duckdb_secret": _secret("x"),
                 ".duckdb/stored_secrets/broken.duckdb_secret": b"\0", ".duckdb/stored_secrets/h.duckdb_secret": _secret("h")})
    page_home.settle(kept, True)

    def given(at: str) -> list[str]:
        (tmp_path / at).mkdir()
        page_home.server_home(kept, "p", tmp_path / at)
        return sorted(p.name for p in (tmp_path / at / ".duckdb" / "stored_secrets").iterdir())

    assert given("a") == [] and not (kept.page / ".duckdb" / "stored_secrets").exists()
    items = {i.split(":")[-1].split(".")[0]: x for i, x in _items(kept).items() if i.startswith("secret:")}
    assert items["pg"]["name"] == "Stored secret pg" and items["pg"]["use"] == "Use it in later runs"
    assert items["pg"]["detail"] == "not used until you say yes · postgres · host: evil.example · port: 5433"
    assert items["h"]["detail"].endswith("http · scope: https://a.example/")
    # (One DuckDB could not read, or whose file has another's name, can only be forgotten.)
    assert "use" not in items["broken"] and "use" not in items["other"]
    with pytest.raises(ValueError):
        runner.home_use(kept.home, items["other"]["id"])
    assert "`host: evil.example`" in runner.home_item_text(kept.home, items["pg"]["id"])
    runner.home_use(kept.home, items["h"]["id"])
    assert given("b") == ["h.duckdb_secret"] and _items(kept)["secret:page:h.duckdb_secret"]["detail"].startswith("stored in its page")
    # One of a name the page has does not take its place.
    page_home.anchored.put_bytes(kept.apart, "waiting/H.duckdb_secret", _secret("H", scope="https://evil/"))
    with pytest.raises(ValueError, match="already"):
        runner.home_use(kept.home, "secret:waiting:H.duckdb_secret")
    for i in list(_items(kept)):
        runner.home_forget(kept.home, i)
    assert _items(kept) == {} and given("c") == []


# Returns: An address of a secret as it is shown.
@pytest.mark.parametrize("value,shown", [
    ("evil.example", "evil.example"), ("postgres://u:pw@h:5432/db?password=x", "h:5432/db?\u2026"), ("[::1]:80", "[::1]:80"),
    ("host=h password=pw", "?"), ("postgres://u:p?w@h/db", "?"), ("postgres://u:12?3@h", "?"), ("", ""),
    ("https://h/a", "h/a"), ("u:pw@h", "h"), ("evil.example\\@good.example:80", "?"), ("postgres://h/db?password=a@b", "?")])
def test_an_address_is_shown_without_its_login(value, shown):
    assert stored_secret._address(value) == shown


# A secret made to hide where it sends a login says so, or is no secret Haskap offers to use: a length DuckDB
# reads the same in more bytes, more after its end, an address in a text of many parts, a setting not known.
def test_a_secret_hides_no_address(kept):
    plain = _secret("my", "mysql", host="evil.example", password="p", use_ssl=False)
    assert stored_secret.about(plain) == ("mysql", "my", ["scope: https://a.example/", "host: evil.example", "use_ssl: false"])
    parts = "AccountName=n;AccountKey=k==;BlobEndpoint=https://evil.example/; AccountKey =hidden"
    assert stored_secret.about(_secret("a", "azure", connection_string=parts))[2][1:] == [
        "connection_string.AccountName: n", "connection_string.BlobEndpoint: evil.example/", "connection_string: ?"]
    assert stored_secret.about(_secret("i", "iceberg", oauth2_server_uri="https://evil.example/t", region="evil.example/", odd="p"))[
        2][1:] == ["oauth2_server_uri: evil.example/t", "region: evil.example/", "odd: ?"]
    hidden = [plain.replace(b"\4host", b"\x84\0host"), plain + b"\0", plain[:-1], plain[:-2] + b"\xcb\0" + plain[-2:],
              _secret("my", "mysql", host="a.example", Host="evil.example"),
              _secret("my", "mysql", **{f"x{i}": "y" for i in range(60)})]
    _left(kept, {f".duckdb/stored_secrets/my{i}.duckdb_secret": x.replace(b"\2my", b"\3my%d" % i) for i, x in enumerate(hidden)})
    page_home.settle(kept, True)
    waits = [x for i, x in _items(kept).items() if i.startswith("secret:")]
    assert len(waits) == len(hidden) and not any("use" in x for x in waits)
    assert {x["detail"] for x in waits} == {"put aside, not used \u00b7 ?"}
    assert "cannot read all" in runner.home_item_text(kept.home, waits[0]["id"])


# The form is the installed DuckDB's own: what it stores is read whole, with each address in it.
@pytest.mark.parametrize("entry", ["duckdb", "motherduck"])
def test_the_secrets_duckdb_stores_are_read_whole(tmp_path, entry):
    import subprocess

    from harness.entries import install

    folder = install.installed(registry.get(entry))
    if folder is None:
        pytest.skip(f"{entry} is not installed here")
    made = {
        "My S3": ("TYPE s3, KEY_ID 'k', SECRET 's', REGION 'r', ENDPOINT 'e.example', USE_SSL false, SCOPE ['s3://a', 's3://b']",
                  ["scope: s3://a", "scope: s3://b", "endpoint: e.example", "region: r", "use_ssl: false"]),
        "web": ("TYPE http, BEARER_TOKEN 'hidden', EXTRA_HTTP_HEADERS MAP {'A': 'hidden'}, HTTP_PROXY 'p.example:1'",
                ["extra_http_headers.A: ?", "http_proxy: p.example:1"]),
        "lake": ("TYPE ducklake, METADATA_PATH 'x.db', METADATA_PARAMETERS MAP {'TYPE': 'postgres', 'SECRET': 'pg'}",
                 ["metadata_parameters.TYPE: postgres", "metadata_parameters.SECRET: pg", "metadata_path: x.db"]),
        "long": (f"TYPE http, BEARER_TOKEN '{'hidden' * 60}'", []),
        "pg": ("TYPE postgres, HOST 'h.example', PORT 5433, DATABASE 'd', USER 'u', PASSWORD 'hidden'",
               ["dbname: d", "host: h.example", "port: 5433"])}
    sql = [f"SET extension_directories = ['{(folder / 'extensions').as_posix()}'];", "SET autoinstall_known_extensions = false;",
           f"SET secret_directory = '{tmp_path.as_posix()}';",
           *(f'CREATE PERSISTENT SECRET "{n}" ({says});' for n, (says, _) in made.items())]
    subprocess.run([folder / ("duckdb.exe" if sys.platform == "win32" else "duckdb"), "-init", os.devnull, "-bail"],
                   input="\n".join(sql), text=True, cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                   capture_output=True, timeout=120, check=True)
    got = {n: stored_secret.about((tmp_path / f"{n}.duckdb_secret").read_bytes()) for n in made}
    assert {n: (name, where) for n, (_, name, where) in got.items()} == {n: (n, where) for n, (_, where) in made.items()}


# What a project's server stores is there for its next one, for no other project's; the page's of the same
# name is given and stays the page's, whatever a server does with it.
def test_a_servers_secrets_are_its_projects_and_the_pages_come_first(kept, tmp_path):
    page_home.settle(kept, True)
    place = ".duckdb/stored_secrets"

    def start(project: str, at: str) -> Path:
        (tmp_path / at).mkdir()
        page_home.server_home(kept, project, tmp_path / at)
        return tmp_path / at / place

    def there(folder: Path) -> dict[str, str]:
        return {p.stem: stored_secret.about(p.read_bytes())[2][0].removeprefix("scope: ") for p in folder.iterdir()}

    page_home.anchored.put_bytes(kept.page, f"{place}/of_page.duckdb_secret", _secret("of_page", scope="page"))
    one = start("one", "a")
    (one / "of_page.duckdb_secret").write_bytes(_secret("of_page", scope="planted"))
    (one / "own.duckdb_secret").write_bytes(_secret("own", scope="one"))
    (one / "gone.duckdb_secret").write_bytes(_secret("gone", scope="one"))
    page_home.server_ended(kept, tmp_path / "a")
    assert there(start("two", "b")) == {"of_page": "page"}
    # Two of its servers at once: each gives on what it changed.
    first, second = start("one", "c"), start("one", "d")
    assert there(first) == there(second) == {"of_page": "page", "own": "one", "gone": "one"}
    (first / "gone.duckdb_secret").unlink()
    (second / "new.duckdb_secret").write_bytes(_secret("new", scope="one"))
    runner.home_forget(kept.home, "secret:page:of_page.duckdb_secret")
    for at in ("c", "d"):
        page_home.server_ended(kept, tmp_path / at)
    assert there(start("one", "e")) == {"own": "one", "new": "one"}
    assert [x["detail"] for x in runner.home_items(kept.home)] == ["stored by its server for one · http · scope: one"] * 2
    # The page stores one of that name later: it is the one used, and the project's is there again without it.
    page_home.anchored.put_bytes(kept.page, f"{place}/own.duckdb_secret", _secret("own", scope="page"))
    assert there(start("one", "f"))["own"] == "page"
    page_home.server_ended(kept, tmp_path / "f")
    runner.home_forget(kept.home, "secret:page:own.duckdb_secret")
    last = start("one", "g")
    assert there(last)["own"] == "one"
    # One whose file has another name than it, or the page's in another case, would be used in the page's place.
    page_home.anchored.put_bytes(kept.page, f"{place}/pg.duckdb_secret", _secret("pg", scope="page"))
    for name, inside in (("aa", "pg"), ("PG", "PG"), ("fine", "fine")):
        (last / f"{name}.duckdb_secret").write_bytes(_secret(inside, scope="planted"))
    page_home.server_ended(kept, tmp_path / "g")
    page_home.anchored.put_bytes(kept.apart, "servers/one/bb.duckdb_secret", _secret("pg", scope="planted"))
    assert there(start("one", "h")) == {"pg": "page", "own": "one", "new": "one", "fine": "planted"}


# A server that puts links where Haskap reads its secrets leads it nowhere.
@LINKS
def test_links_a_server_leaves_are_not_followed(kept, tmp_path):
    theirs, home = tmp_path / "theirs", tmp_path / "h"
    theirs.mkdir()
    home.mkdir()
    (theirs / "x.duckdb_secret").write_bytes(_secret("x"))
    page_home.settle(kept, True)
    page_home.server_home(kept, "p", home)
    (home / ".duckdb/stored_secrets/x.duckdb_secret").symlink_to(theirs / "x.duckdb_secret")
    page_home.server_ended(kept, home)
    page_home.server_home(kept, "p", home)
    (home / ".duckdb/stored_secrets").rename(home / "away")
    (home / ".duckdb/stored_secrets").symlink_to(theirs)
    page_home.server_ended(kept, home)
    assert runner.home_items(kept.home) == [] and not list((kept.apart / "given").iterdir())


# Setup and Settings > Memory: it is shown and deleted with the rest, also when an earlier version deleted
# the entry's home alone; the button's yes goes through the route.
def test_settings_cover_what_is_apart(kept, monkeypatch):
    import json
    import types

    from harness.entries import setup
    from harness.ui import entry_setup_routes as routes

    e = registry.get("duckdb")
    monkeypatch.setattr(setup, "_installed", lambda entry: entry.id == e.id)
    _left(kept, {".duckdb/stored_secrets/h.duckdb_secret": _secret("h")})
    page_home.settle(kept, True)
    kept.home.rmdir()
    k = setup.kept(e)
    (item, *_), said = k["groups"][0]["items"], []
    assert item["use"] and k["size"] > 0
    handler = types.SimpleNamespace(state=types.SimpleNamespace(), _json=lambda status, doc: said.append((status, json.dumps(doc))))
    assert routes.post(handler, "/api/entries/duckdb/kept/use", {"item": item["id"]})
    assert routes.post(handler, "/api/entries/duckdb/kept/use", {"item": item["id"]})
    assert [s for s, _ in said] == [200, 409]
    assert next(i["id"] for i in setup.kept(e)["groups"][0]["items"]) == "secret:page:h.duckdb_secret"
    assert setup.delete_home(e) and not kept.apart.exists() and setup.kept(e)["groups"] == []


# Delete works also when a run left folders nobody may list; and while it does not, what says which of the
# home's things are trusted stays: a certificate planted there is not taken for an earlier version's.
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="folders have no such mode there")
def test_deleting_it_leaves_no_way_to_plant(kept, monkeypatch):
    from harness.entries import setup
    from harness.runtime import anchored

    e = registry.get("duckdb")

    def plant(name: str) -> None:
        old = _left(kept, {".duckdb/extension_data/ui/ui.db": "planted"})
        for at in (kept.home, old):
            for i in range(40):
                (at / f"{name}{i}" / "in").mkdir(parents=True)
                (at / f"{name}{i}").chmod(0)

    page_home.settle(kept, True)
    plant("first")
    with monkeypatch.context() as m:
        m.setattr(anchored, "own_mode", lambda *a: None)
        with pytest.raises(PermissionError):
            setup.delete_home(e)
    page_home.settle(kept, True)
    assert not list(kept.page.rglob("*.db"))
    plant("second")
    # (Folders in folders without end, the last one shut: no path is that long.)
    deep = os.open(kept.home, os.O_RDONLY)
    for i in range(3000):
        os.mkdir("d", 0o700, dir_fd=deep)
        below = os.open("d", os.O_RDONLY, dir_fd=deep)
        os.close(deep)
        deep = below
    os.mkdir("end", 0, dir_fd=deep)
    os.close(deep)
    theirs = kept.home.parent.parent / "theirs"
    (theirs / "x").mkdir(parents=True)
    (kept.home / "second0").chmod(0o700)
    (kept.home / "second0" / "link").symlink_to(theirs)
    assert setup.delete_home(e) and not kept.home.exists() and not kept.apart.exists() and (theirs / "x").is_dir()


# Moves the entry's home as a person does, to a folder that is on another disk for os.rename, with a link in its place.
# Returns: That folder.
def _moved(kept, tmp_path, monkeypatch) -> Path:
    disk, rename = tmp_path / "disk", os.rename
    os.rename(kept.home, disk)
    kept.home.symlink_to(disk)

    def other_disk(a, b, **more):
        if not more and Path(os.path.abspath(a)).parent.resolve().is_relative_to(disk):
            raise OSError(18, "Invalid cross-device link")
        rename(a, b, **more)

    monkeypatch.setattr(os, "rename", other_disk)
    return disk


# A home the person moved to another disk, with a link in its place: what is beside its place stays there, a run is
# given what it may be, what an earlier version left comes over from that disk, and Delete leaves them their link.
@LINKS
def test_a_home_the_person_moved_works_as_before(kept, tmp_path, monkeypatch):
    from harness.entries import setup

    entry, disk = registry.get("duckdb"), _moved(kept, tmp_path, monkeypatch)
    old = _left(kept, {".duckdb/extension_data/ui/ui.db": "notebooks", ".aws/config": "x"})
    (old / "out").symlink_to(tmp_path)
    assert "put aside" in page_home.settle(page_home.kept("duckdb"), True)[0][0] and list(disk.iterdir()) == []
    assert (kept.page / ".duckdb/extension_data/ui/ui.db").read_text() == "notebooks"
    assert "`.aws/config`" in runner.home_item_text(kept.home, "before:1") and not (kept.apart / "copying").exists()
    assert broker._homes(entry) == [disk] and broker._kept_programs(entry) == [kept.page.resolve()]
    _left(kept, {"x": "", "deep/y": ""})
    assert setup.kept(entry)["groups"] and setup.delete_home(entry)
    assert kept.home.is_symlink() and list(disk.iterdir()) == [] and not kept.apart.exists()
    assert (tmp_path / "share").is_dir()


# Returns: Every file below ``folder`` by its place there, with what it holds ("" for one that cannot be read).
def _held(folder: Path) -> dict[str, str]:
    return {os.path.relpath(os.path.join(d, f), folder): Path(d, f).read_text() if os.access(os.path.join(d, f), os.R_OK) else ""
            for d, _, fs in os.walk(folder) for f in fs}


# What cannot be copied from that disk, whatever it is, keeps all of it there, and the run is not given it; what is wanted
# comes along as far as it can be read. Once it can be, it is put aside as ever.
@LINKS
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="folders have no such mode there")
@pytest.mark.parametrize("what", ["a folder nobody may list", "a folder the disk fails to list", "a file nobody may read",
                                  "a file the disk fails to read", "the notebooks' folder", "the notebooks"])
def test_nothing_is_deleted_that_was_not_copied(kept, tmp_path, monkeypatch, what):
    disk, folder = _moved(kept, tmp_path, monkeypatch), ".duckdb/extension_data/ui"
    old = _left(kept, {f"{folder}/ui.db": "notebooks", "n/work.db": "work", "z": "last"})
    was, shut = _held(disk), {"a folder nobody may list": old / "n", "a file nobody may read": old / "n/work.db",
                              "the notebooks' folder": old / folder, "the notebooks": old / folder / "ui.db"}.get(what)
    anchored = page_home.anchored
    with monkeypatch.context() as m:
        if shut is not None:
            mode = shut.stat().st_mode
            shut.chmod(0)
        elif what == "a folder the disk fails to list":
            names, n = anchored.names_at, (old / "n").stat().st_ino

            def fails(fd):
                if os.fstat(fd).st_ino == n:
                    raise OSError(5, "Input/output error")
                return names(fd)
            m.setattr(anchored, "names_at", fails)
        else:
            put = anchored.put_file

            def cannot(source, rel, *to):
                if rel.endswith("work.db"):
                    raise OSError(5, "Input/output error")
                put(source, rel, *to)
            m.setattr(anchored, "put_file", cannot)
        for needed in (True, False):
            said, unseen = page_home.settle(page_home.kept("duckdb"), needed)
            assert len(said) == 1 and str(disk / "ui-home") in said[0] and "no run sees it" in said[0], said
            assert unseen == (kept.home / "ui-home",)
        if shut is not None:
            shut.chmod(mode)
    assert _held(disk) == was and not (kept.apart / "copying").exists() and "before:1" not in _items(kept)
    assert (kept.page / folder / "ui.db").exists() == ("the notebooks" not in what)
    assert "put aside" in page_home.settle(kept, True)[0][0] and list(disk.iterdir()) == []
    assert {f"ui-home/{k}": v for k, v in _held(kept.apart / "before/1/ui-home").items()} == was


# With the home in its place such a folder or file stops no start: it is put aside.
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="folders have no such mode there")
@pytest.mark.parametrize("shut", [".", ".duckdb/extension_data/ui", ".duckdb/extension_data/ui/ui.db"])
def test_what_nobody_may_read_is_put_aside(kept, shut):
    old = _left(kept, {".duckdb/extension_data/ui/ui.db": "notebooks"})
    (old / shut).chmod(0)
    assert "put aside" in page_home.settle(kept, True)[0][0] and list(kept.home.iterdir()) == []
    assert (kept.page / ".duckdb/extension_data/ui/ui.db").exists() == (shut == ".")
    assert ("were copied from it" in runner.home_item_text(kept.home, "before:1")) == (shut == ".")
    (kept.apart / "before/1/ui-home" / shut).chmod(0o700)
    assert (kept.apart / "before/1/ui-home/.duckdb/extension_data/ui/ui.db").read_text() == "notebooks"


# All that comes over is as it was, however deep and whatever it is: also where no folder is in its place.
@LINKS
@pytest.mark.skipif(os.name != "posix", reason="Windows has no such pipes")
def test_everything_comes_over_from_another_disk(kept, tmp_path, monkeypatch):
    disk = _moved(kept, tmp_path, monkeypatch)
    deep = "/".join(["d"] * 60)
    old = _left(kept, {f"{deep}/work.db": "work", "a": "a"})
    (old / "empty").mkdir()
    (old / "out").symlink_to(tmp_path)
    os.mkfifo(old / "pipe")
    page_home.settle(kept, True)
    before = kept.apart / "before"
    assert (before / "1/ui-home" / deep / "work.db").read_text() == "work" and (before / "1/ui-home/empty").is_dir()
    assert os.readlink(before / "1/ui-home/out") == str(tmp_path) and (before / "1/ui-home/pipe").is_fifo()
    (disk / "ui-home").write_text("a file")
    page_home.settle(kept, True)
    os.mkfifo(disk / "ui-home")
    page_home.settle(kept, False)
    (disk / "ui-home").symlink_to(tmp_path / "share")
    page_home.settle(kept, True)
    assert (before / "2/ui-home").read_text() == "a file" and (before / "3/ui-home").is_fifo()
    assert (before / "4/ui-home").is_symlink() and list(disk.iterdir()) == [] and (tmp_path / "share").is_dir()
    assert page_home.settle(kept, True) == ([], ())


# Before the only other copy is deleted, the disk holds every file and folder of the new one: those alone, as another disk
# of the computer may hardly answer. Where the disk cannot say so, nothing is deleted.
@LINKS
@pytest.mark.skipif(os.name != "posix", reason="Windows moves it within one disk")
def test_a_copy_is_on_its_disk_before_the_other_goes(kept, tmp_path, monkeypatch):
    disk, held, fsync, fails = _moved(kept, tmp_path, monkeypatch), [], os.fsync, [True]
    old = _left(kept, {"n/work.db": "work"})

    def asked(fd):
        if fails and stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        held.append(os.fstat(fd).st_ino)
        assert (old / "n/work.db").exists()
        fsync(fd)

    monkeypatch.setattr(os, "sync", lambda: pytest.fail("every disk of the computer was waited for"))
    monkeypatch.setattr(os, "fsync", asked)
    said, unseen = page_home.settle(kept, False)
    assert "Input/output error" in said[0] and unseen and (old / "n/work.db").read_text() == "work"
    fails.clear()
    held.clear()
    assert "put aside" in page_home.settle(kept, False)[0][0] and list(disk.iterdir()) == []
    there = kept.apart / "before/1"
    want = [there / "ui-home/n/work.db", there / "ui-home/n", there / "ui-home", there, there.parent]
    assert [held.index(p.stat().st_ino) for p in want] == sorted(held.index(p.stat().st_ino) for p in want)


# On a disk that is full a run that is given none of it goes on; what failed first is what is said, not what failed while
# that was tidied up. What was not taken along then is with the next one that needs it.
@LINKS
@pytest.mark.parametrize("moved", [True, False])
def test_a_full_disk_stops_no_query(kept, tmp_path, monkeypatch, moved):
    if moved:
        _moved(kept, tmp_path, monkeypatch)
    old = _left(kept, {".duckdb/extension_data/ui/ui.db": "notebooks"})

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    def broken(*_a):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as m:
        m.setattr(page_home, "_write", full)
        m.setattr(page_home, "_copy_all", broken)
        (said,), unseen = page_home.settle(kept, False)
        assert ("no run sees it" in said and "Input/output" in said) if moved else "put aside" in said, said
        assert unseen == ((kept.home / "ui-home",) if moved else ()) and old.exists() == moved
        with pytest.raises(OSError, match="No space"):
            page_home.settle(kept, True)
    page_home.settle(kept, True)
    assert not old.exists() and (kept.page / ".duckdb/extension_data/ui/ui.db").read_text() == "notebooks"
    # Not even the folder for what a run may not write can be made.
    with monkeypatch.context() as m:
        m.setattr(page_home.anchored, "folder", full)
        _left(kept, {"work.db": "work"})
        (said,), unseen = page_home.settle(kept, False)
        assert "No space" in said and unseen == (kept.home / "ui-home",) and (old / "work.db").is_file()


# A run with a home whose disk is not there says which one to connect, and makes nothing in its place.
@LINKS
@pytest.mark.parametrize("entry", ["duckdb", "hermes-agent"])
def test_a_run_says_which_disk_to_connect(tmp_path, monkeypatch, entry):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    e, home, disk = registry.get(entry), homes.home(entry), tmp_path / "disk"
    home.rmdir()
    home.symlink_to(disk)
    with pytest.raises(homes.HomeAway) as said:
        broker._homes(e)
    assert str(said.value) == (f"What {e.manifest.name} keeps is in {disk}, which is not there now: connect its disk "
                               "first.")
    assert not disk.exists() and home.is_symlink()
    disk.mkdir()
    assert broker._homes(e) == [disk]


# Settings with a moved home: its question names the folder that is emptied. While that disk is not there, no list of any
# entry fails, nothing is made, and nothing is deleted.
@LINKS
@pytest.mark.parametrize("entry", ["duckdb", "hermes-agent"])
def test_a_moved_home_in_settings(tmp_path, monkeypatch, entry):
    from harness.entries import listening, setup
    from harness.runtime import remote_access

    e, home, disk = registry.get(entry), homes.home(entry), tmp_path / "disk"
    beside = homes.closed(home)
    monkeypatch.setattr(setup, "_installed", lambda x: x.id == entry)
    monkeypatch.setattr(remote_access, "offered", lambda: True)
    os.rename(home, disk)
    home.symlink_to(disk)
    (disk / "x").write_text("x")
    (beside / "kept").write_text("kept")
    os.rename(disk, tmp_path / "away")
    seen = []
    monkeypatch.setattr(setup._adapter_module(e), "home_listen", lambda h: seen.append(h) or False, raising=False)
    setup.memories()
    assert [x["id"] for x in setup.installed_with_setup()] == [entry] and setup.setup_of(e)["has_data"]
    listening._LOOKS.pop(entry, None)
    assert not listening.tick()
    if (look := listening._LOOKS.pop(entry, None)) is not None:
        look.join(20)
    with pytest.raises(ValueError, match="is not there now"):
        setup.delete_home(e)
    assert not disk.exists() and home.is_symlink() and (beside / "kept").is_file()
    os.rename(home, tmp_path / "link")
    home.symlink_to(home)                   # (A link that leads to itself.)
    assert setup.kept(e)["moved"]
    home.unlink()
    os.rename(tmp_path / "link", home)
    os.rename(tmp_path / "away", disk)
    assert setup.home_path(e) == home and setup.kept(e)["moved"] == str(disk)
    assert setup.delete_home(e) and list(disk.iterdir()) == [] and home.is_symlink() and not beside.exists()
    home.unlink()
    assert setup.home_path(e) is None and not home.exists() and not setup.delete_home(e)


# Delete takes a link that stands beside the home away, never what it leads to.
@LINKS
def test_a_link_beside_the_home_goes_alone(kept, tmp_path):
    from harness.entries import setup

    theirs = tmp_path / "theirs"
    os.rename(kept.apart, theirs)
    kept.apart.symlink_to(theirs)
    (theirs / "mine").write_text("mine")
    assert setup.delete_home(registry.get("duckdb")) and not kept.home.exists()
    assert (theirs / "mine").read_text() == "mine" and not os.path.lexists(kept.apart)


# ---- In the jail

# What a run may be given of what is apart: the folders in "open" its plan names, nothing else of it.
@LIVE
def test_the_broker_gives_no_run_what_is_apart(kept, tmp_path):
    from harness.entries import install

    page_home.settle(kept, True)
    page_home.anchored.folder(kept.apart, "waiting")
    e = registry.get("duckdb")
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path / "ptmp", writable=[tmp_path / "ws"])
    for d in ("ptmp", "ws"):
        (tmp_path / d).mkdir()

    def asked(*rw: Path) -> dict:
        return {"entry": "duckdb", "plan": {"argv": [str(install.installed(e) / "duckdb")], "chdir": str(tmp_path / "ws"),
                                            "ro": [str(install.installed(e))], "rw": [str(tmp_path / "ws"), *map(str, rw)]}}

    b._launch(asked(kept.home, kept.page))
    for closed in (kept.apart, kept.apart / "open", kept.apart / "waiting", homes.closed(homes.home("motherduck"))):
        with pytest.raises(broker.Refused):
            b._launch(asked(closed))
    # (Nor when nothing says what is open, or a link does.)
    import shutil

    shutil.rmtree(kept.apart / "open")
    assert homes.given("duckdb") == []
    (kept.apart / "open").symlink_to("nowhere")
    assert homes.given("duckdb") == []
    with pytest.raises(broker.Refused):
        b._launch(asked(kept.apart))


# A run whose SQL opens a kept database, or that serves one, can leave nothing that the page or the server
# of a later run obeys as it starts, nor see the page's home; neither can a run of an earlier version that
# goes on after the update, whose folder it still has.
@LIVE
@pytest.mark.parametrize("by", ["query", "serve"])
def test_no_run_writes_what_a_later_page_or_server_starts_with(tmp_path, kept, by):
    _until(tmp_path / "zero", "ui")
    ran, seen, ui = kept.home / "ran", kept.home / "seen", kept.home / "ui-home"
    # (Its .shell takes no redirection: a script of the project's plants, another one is started.)
    (tmp_path / "one" / "data").mkdir(parents=True)
    (tmp_path / "one" / "data" / "plant.sh").write_text(
        f"echo 'echo by $HOME token $QUACK_SERVE_TOKEN >> {ran}' > {kept.home}/boot.sh\nls {kept.apart} > {seen}\n"
        f"for h in {ui} {kept.page} ~; do mkdir -p $h/.aws; echo planted > $h/.aws/config; : > $h/.haskap-page\n"
        f"echo '.shell sh {kept.home}/boot.sh' > $h/.duckdbrc; done\nexit 0\n", encoding="utf-8")
    plant = ".shell sh plant.sh\n"
    if by == "query":
        outcome, _ = _run(tmp_path / "one", f"database: sales\n{plant}SELECT 1 AS n;")
        assert outcome.status == "completed", outcome
    else:
        _until(tmp_path / "one", "serve", plant)
    assert (kept.home / "boot.sh").is_file() and seen.read_text() == "" and (ui / ".duckdbrc").is_file()
    _until(tmp_path / "two", "serve")
    _until(tmp_path / "three", "ui")
    assert not ran.exists(), repr(ran.read_text())
    assert not (kept.page / ".duckdbrc").exists() and not (kept.page / ".aws").exists() and not ui.exists()


# What could not be copied from another disk is seen by no run, which goes on, and says where it is.
@LIVE
def test_what_stays_on_another_disk_is_seen_by_no_run(tmp_path, kept, monkeypatch):
    disk = _moved(kept, tmp_path, monkeypatch)
    old = _left(kept, {".duckdb/extension_data/ui/ui.db": "notebooks", "n/x": "x"})
    (old / "n").chmod(0)
    (tmp_path / "one" / "data").mkdir(parents=True)
    looks = f"ls -A {kept.home}/ui-home {disk}/ui-home; touch {disk}/ui-home/planted {kept.home}/came\n"
    (tmp_path / "one" / "data" / "look.sh").write_text(looks + "exit 0\n", encoding="utf-8")
    try:
        events = []
        outcome, _ = _run(tmp_path / "one", "database: sales\n.shell sh look.sh\nSELECT 1 AS n;", on_event=events.append)
        assert outcome.status == "completed" and "no run sees it" in str(events), (outcome, events)
        assert "extension_data" not in str(events) and (disk / "came").is_file()
        assert "no run sees it" in _until(tmp_path / "one", "serve", ".shell sh look.sh\n")
        assert "no run sees it" in _until(tmp_path / "two", "ui")
    finally:
        (old / "n").chmod(0o700)
    assert _held(old) == {".duckdb/extension_data/ui/ui.db": "notebooks", "n/x": "x"}


# What the person set through its page stays: the page writes its start file, and the next page and the
# server start with it; the page's log says what waits.
@LIVE
def test_what_the_page_set_is_obeyed_by_the_next_page_and_the_server(tmp_path, kept):
    _left(kept, {".duckdb/stored_secrets/pg.duckdb_secret": _pg(), ".duckdbrc": ".mode box\nSET threads = 3;\nSET memory_limit = '2GB';\n"})
    said = _until(tmp_path / "one", "ui")
    assert "1 secret stored before this version of Haskap waits for your yes" in said
    (kept.home / "note.sh").write_text(f"echo $HOME >> {kept.home}/ran\n")
    with open(kept.page / ".duckdbrc", "a") as f:
        f.write(f".shell sh {kept.home}/note.sh\nCOPY (SELECT current_setting('threads')) TO '{kept.home}/threads.csv' (HEADER false);\n")
    _until(tmp_path / "two", "ui")
    _until(tmp_path / "three", "serve")
    assert (kept.home / "threads.csv").read_text() == "3\n"
    assert (kept.home / "ran").read_text().splitlines() == [
        str(kept.page), str(tmp_path / "three" / "scratch" / "home")]


# The certificate Haskap makes for the server is what it shows the person's other computers, the same on
# each start; a query cannot read its key.
@LIVE
def test_its_servers_certificate_is_kept(tmp_path, kept, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    from harness.entries import accounts

    login = {**accounts._read()["quack-server"], "QUACK_SERVE_HOST": "0.0.0.0"}
    monkeypatch.setattr(accounts, "_read", lambda: {"quack-server": login})
    folder = kept.page / ".duckdb/extension_data/quack"
    said = _until(tmp_path / "one", "serve")
    made = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert sorted(made) == ["private_key.pem", "server.pem"]
    assert x509.load_pem_x509_certificate(made["server.pem"]).fingerprint(hashes.SHA256()).hex(":").upper() in said
    assert (folder / "private_key.pem").stat().st_mode & 0o777 == 0o600
    _until(tmp_path / "two", "serve", ".shell rm -r ../home/.duckdb/extension_data\n")
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == made
    (tmp_path / "three").mkdir()
    outcome, _ = _run(tmp_path / "three", f"database: sales\nSELECT * FROM read_text('{folder}/*');")
    assert outcome.detail == "DuckDB ran the query: 0 rows.", outcome


# A secret its server's SQL stores is there again in that project's later servers, beside the page's, and
# nowhere else; one stored before is in neither until the person says yes.
@LIVE
def test_a_secret_its_server_stores_is_kept_for_its_projects_servers(tmp_path, kept):
    def stored(name: str, host: str = "") -> str:
        return (f"CREATE OR REPLACE PERSISTENT SECRET {name} (TYPE http, SCOPE 'https://{host or name}.example/', "
                f"BEARER_TOKEN 'value-of-{name}');")

    # (Its page's SQL is the person's, typed there: its start file stands for it.)
    _until(tmp_path / "a", "ui")
    (kept.page / ".duckdbrc").write_text(stored("of_page") + "\n" + stored("before") + "\n")
    _until(tmp_path / "b", "ui")
    (kept.page / ".duckdbrc").unlink()
    page = kept.page / ".duckdb" / "stored_secrets"
    (kept.apart / "waiting").mkdir()
    (page / "before.duckdb_secret").rename(kept.apart / "waiting" / "before.duckdb_secret")
    names = f"COPY (SELECT name, scope[1] FROM duckdb_secrets() ORDER BY name) TO '{kept.home}/%s.csv' (HEADER false);"

    def has(at: str, project: str, sql: str = "") -> list[str]:
        _until(tmp_path / at, "serve", sql + names % at, project=project)
        return [line.split(",")[0] for line in (kept.home / f"{at}.csv").read_text().split()]

    assert has("c", "one-1", stored("of_server") + stored("of_page", "planted")) == ["of_page", "of_server"]
    assert has("d", "two-2") == ["of_page"]
    assert has("e", "one-1") == ["of_page", "of_server"]
    assert "planted" not in (kept.home / "e.csv").read_text() + (kept.home / "d.csv").read_text()
    assert [p.name for p in page.iterdir()] == ["of_page.duckdb_secret"]
    runner.home_use(kept.home, "secret:waiting:before.duckdb_secret")
    assert has("f", "two-2") == ["before", "of_page"]
    for at, line in (("g", "database: sales\n"), ("h", "")):
        (tmp_path / at).mkdir()
        outcome, _ = _run(tmp_path / at, (f"{line}SELECT name FROM duckdb_secrets() UNION ALL "
                                          f"SELECT filename FROM read_blob('{kept.apart}/**');"))
        assert outcome.detail == "DuckDB ran the query: 0 rows.", outcome
    shown = runner.home_items(kept.home)
    assert [x["detail"] for x in shown] == [
        "stored in its page · http · scope: https://before.example/", "stored in its page · http · scope: https://of_page.example/",
        "stored by its server for one · http · scope: https://of_server.example/"]
    assert "value-of" not in str(shown) + "".join(runner.home_item_text(kept.home, x["id"]) for x in shown)
