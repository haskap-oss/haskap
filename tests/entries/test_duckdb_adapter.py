# tests/entries/test_duckdb_adapter.py
# Purpose: Checks the DuckDB entry ("Ask my data with SQL"): its manifest and pin (MIT, its
#   release builds by the digest GitHub records, no model, no command of its own); and, where
#   it is installed, the real broker and jail: the person's SQL over a CSV and a JSON file
#   gives result.csv, while SQL that would change its fixed settings or install an extension
#   fails, offline. Its extensions: each pinned per platform by sha256 and decompressed into
#   its installation (the installer's "gz" download), loaded only from there, in the jail: a
#   spreadsheet written (excel, by LOAD) and read back in another run (loaded by itself when
#   the query needs it), a spatial
#   query (spatial, by LOAD), full-text search (fts), a generated TPC-H table (tpch) and a
#   SQLite file (sqlite_scanner); an extension it does not pin is never installed. The person's
#   own PostgreSQL and MySQL servers (their postgres and mysql accounts, on their own ports):
#   the way out's hosts and ports from the accounts, and, jailed, DuckDB's postgres and mysql
#   extensions reaching a stand-in server on this computer's loopback with the account's login.
#   MotherDuck (its own non-free entry, on its terms' acceptance): DuckDB v1.5.6 and its
#   extensions pinned per platform, MotherDuck's loader and its pinned build, loaded in the jail
#   offline; and, live, ATTACH 'md:' answered by MotherDuck's own service on a token it refuses.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, needs, registry, support
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("duckdb")
    assert e is not None, "duckdb is not listed in adapters/index.yaml"
    return e


def test_its_manifest_and_pin():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "d54cbbe3df17e8e5ce68312f483b4155836112aa"
    assert m.upstream.licence == "MIT" and "DuckDB Foundation" in (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    assert_source(e)
    assert m.install.release["linux-x64"].sha256 == (
        "c6507206baf7793c6013dbd82368469a45f20dc0e17a6f92f204602f652ed2bc")
    assert m.models.protocol == "none" and m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro" and m.network.hosts == ()
    # (Only what this computer's sandbox cannot give its network refuses it: its public web,
    # on Windows, harness.entries.needs.WINDOWS_NETWORK.)
    why = needs.network_problem(m)
    assert (why in support.refusal(m, "api_key")) if why else support.refusal(m, "api_key") == ""
    assert m.compute.machine is True


# The extensions it pins, each for every platform its build is pinned for.
# Its remote-data extensions first (httpfs, aws, azure, its postgres and mysql scanners, Unity
# Catalog), then those that work on local files.
EXTENSIONS = ("httpfs", "aws", "azure", "postgres_scanner", "mysql_scanner", "unity_catalog", "ui",
              "avro", "delta", "ducklake", "encodings", "excel", "fts", "iceberg", "inet",
              "lance", "spatial", "sqlite_scanner", "tpcds", "tpch", "vortex", "vss",
              "odbc_scanner", "quack")
PLATFORMS = {"linux-x64": "linux_amd64", "linux-arm64": "linux_arm64",
             "darwin-arm64": "osx_arm64", "windows-x64": "windows_amd64"}


# Returns: The extensions pinned for platform ``key``: all of EXTENSIONS, but vortex on Windows
#   (DuckDB publishes no Windows build of it).
def _extensions(key: str) -> tuple[str, ...]:
    return tuple(e for e in EXTENSIONS if not (key.startswith("windows-") and e == "vortex"))


def test_its_extensions_are_pinned_for_each_platform_and_decompressed_into_it():
    m = _entry().manifest
    assert set(m.install.extra) == set(m.install.release) == set(PLATFORMS)
    for key, plat in PLATFORMS.items():
        # (Beside them, on Linux, the packages its ODBC scanner needs: the test below.)
        got = [d for d in m.install.extra[key] if d.unpack == "gz"]
        assert [d.url for d in got] == [
            f"https://extensions.duckdb.org/v2.0.0/{plat}/{e}.duckdb_extension.gz"
            for e in _extensions(key)]
        assert all(d.unpack == "gz" and d.size and len(d.sha256) == 64 for d in got)
        assert [d.to for d in got] == [f"extensions/v2.0.0/{plat}/{e}.duckdb_extension"
                                       for e in _extensions(key)]


def test_its_odbc_driver_manager_and_driver_are_pinned_on_linux_alone():
    m = _entry().manifest
    for key in PLATFORMS:
        debs = [d for d in m.install.extra[key] if d.unpack != "gz"]
        if not key.startswith("linux"):
            assert debs == []
            continue
        assert all(d.unpack == "deb" and d.size and len(d.sha256) == 64
                   and d.url.startswith("https://snapshot.debian.org/archive/debian/2026")
                   for d in debs)
        assert {"odbc/libodbc2", "odbc/libodbcinst2", "odbc/tdsodbc"} <= {d.to for d in debs}


def test_its_settings_load_extensions_only_from_its_installation(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_test_duckdb_runner",
                                                  _entry().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    got = mod.settings(tmp_path / "it's")
    folder = str(tmp_path / "it's" / "extensions").replace("'", "''")
    assert got[0] == f"SET extension_directories = ['{folder}'];"
    assert "SET autoinstall_known_extensions = false;" in got
    assert "SET allow_unsigned_extensions = false;" in got
    assert got[-1] == "SET lock_configuration = true;"


def _duckdb_runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_test_duckdb_runner2",
                                                  _entry().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_leading_settings_are_split_from_the_sql_and_unsafe_ones_left_in():
    r = _duckdb_runner()
    moved, rest = r.split_leading_settings(
        "SET threads=4;\nSET memory_limit='1GB';\nPRAGMA enable_profiling='no_output';\n"
        "SELECT 1;\nSET threads=2;")
    assert moved == ["SET threads=4;", "SET memory_limit='1GB';",
                     "PRAGMA enable_profiling='no_output';"]
    # The SELECT, and a SET that is not at the top, stay in the SQL (the lock refuses the late SET).
    assert rest.strip() == "SELECT 1;\nSET threads=2;"
    # An extension setting Haskap keeps fixed is never moved; it stays for the lock to refuse.
    for unsafe in ("autoinstall_known_extensions=true", "extension_directories=['/x']", "extension_directory='/x'",
                   "allowed_configs=['extension_directories']", "GLOBAL \"Allowed_Configs\"=['extension_directories']",
                   "allow_unsigned_extensions=true", "lock_configuration=false"):
        moved, rest = r.split_leading_settings(f"SET {unsafe}; SELECT 1;")
        assert moved == [] and unsafe.split("=")[0] in rest
    # A PRAGMA that is a command, not an assignment, is left where it is.
    moved, rest = r.split_leading_settings("PRAGMA database_list;\nSET threads=2;")
    assert moved == [] and rest.startswith("PRAGMA database_list")
    # A semicolon inside a string does not end a statement.
    moved, _ = r.split_leading_settings("SET s3_url_style='a;b'; SELECT 1;")
    assert moved == ["SET s3_url_style='a;b';"]
    # (A remark at its end does not take the one that ends it.)
    assert r.split_leading_settings("SET threads = 2 -- half\n; SELECT 1;") == (["SET threads = 2 -- half\n;"], " SELECT 1;")
    # Nor does one in what DuckDB reads as one text or remark, and one whose end is not certain is left in.
    two = "SET extension_directories = ['/x']"
    for text, first in ((r"SET VARIABLE a = E'\''", True), (r"SET threads = length(E'\'') + 1", True),
                        ("SET VARIABLE a = $$'$$", True), ("SET a = $t$;'$$;$t$", True),
                        ("SET threads = 2 /* ; /* ; */ ; ' */", True), ("SET a = 'x\\'", True),
                        ("SET threads = 2 /* /* */", False), ("SET a = 'x", False), ("SET a = $q$x$$", False),
                        ("SET a = E'x'\n'\\'", False)):
        moved, rest = r.split_leading_settings(f"{text}; {two}; SET b = '2'; SELECT 1;")
        assert moved == ([f"{text};"] if first else []) and two in rest, text


# What Haskap reads as one statement is one to DuckDB too, whatever its texts, names and remarks hold: else a
# setting it keeps fixed could go before the lock inside one it lets through.
@pytest.mark.skipif(install.installed(registry.get("duckdb")) is None, reason="DuckDB is not installed here")
def test_its_statements_end_where_duckdb_ends_them(tmp_path):
    import json
    import random
    import subprocess

    r, rng, asked = _duckdb_runner(), random.Random(7), []
    parts = ["'", "''", "\\", "E'", "e'", "$$", "$a$", "$", "a", "1", ";", ";", " ", "\n", "--", "/*", "*/", '"', "x", "SELECT 1", ","]
    while len(asked) < 6000:
        sql = "SELECT " + "".join(rng.choice(parts) for _ in range(rng.randint(1, 12))) + rng.choice(("", "'", "$$", "*/", '"'))
        end = r._statement_end(sql, 0)
        if end > 0:
            asked.append((sql, end))
    # (DuckDB says how many statements the first one alone is, when it can read it.)
    (tmp_path / "q.json").write_text("\n".join(json.dumps({"i": i, "q": sql[:end]}) for i, (sql, end) in enumerate(asked)))
    got = subprocess.run([install.installed(registry.get("duckdb")) / ("duckdb.exe" if sys.platform == "win32" else "duckdb"),
                          "-no-agent", "-json", "-c",
                          "SELECT i, json_serialize_sql(q)::VARCHAR AS s FROM read_json('q.json', columns={i:'BIGINT',q:'VARCHAR'}) ORDER BY i"],
                         cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, timeout=120, check=True)
    read = [(asked[x["i"]][0], json.loads(x["s"])) for x in json.loads(got.stdout)]
    fine = [(sql, len(x["statements"])) for sql, x in read if not x["error"]]
    assert len(read) == len(asked) and len(fine) > 200
    assert [x for x in fine if x[1] > 1] == []


# Every name the installed DuckDB itself has for a setting Haskap keeps fixed is in its list, the ones it
# reports (duckdb_settings) and the ones it only obeys: each word in the program that it takes as a setting
# and that speaks of extensions, of what they are loaded from or of the lock.
@pytest.mark.parametrize("entry", ["duckdb", "motherduck"])
def test_no_setting_kept_fixed_has_another_name(tmp_path, entry):
    import json
    import os
    import re
    import subprocess

    folder = install.installed(registry.get(entry))
    if folder is None:
        pytest.skip(f"{entry} is not installed here")
    program, unsafe = folder / ("duckdb.exe" if sys.platform == "win32" else "duckdb"), _duckdb_runner().UNSAFE_SETTINGS

    def said(sql: str) -> subprocess.CompletedProcess:
        return subprocess.run([program, "-init", os.devnull, "-json"], input=sql, cwd=tmp_path, capture_output=True,
                              text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, timeout=120, check=False)

    rows = json.loads(said("SELECT name, to_json(aliases)::VARCHAR AS more FROM duckdb_settings();").stdout)
    names = [{x["name"], *json.loads(x["more"] or "[]")} for x in rows]
    assert len(names) > 100 and [n for n in names if n & unsafe and not n <= unsafe] == []
    words = {w.decode() for w in re.findall(rb"(?<!\w)[a-z]\w{2,60}(?=\0)", program.read_bytes())} | set().union(*names) | unsafe
    words = sorted(w for w in words if re.search(r"extension|config|(?<![bc])lock_|repositor|sign|trust|install", w))
    unknown = set(re.findall(r'unrecognized configuration parameter "(\w+)"', said("".join(f'RESET "{w}";\n' for w in words)).stderr))
    known = set(words) - unknown
    # (Whether an extension that is there is loaded by itself, and whether S3 is reached by AWS' own settings.)
    assert known - unsafe - {"autoload_known_extensions", "enable_global_s3_configuration"} == set() and {"allowed_configs", "extension_directory"} <= known


def _prepare_script(runner_mod, entry, tmp_path, monkeypatch, sql):
    from adapters._shared import scanner
    from harness.entries.contract import RunContext

    monkeypatch.setattr(scanner, "program", lambda c: tmp_path / "duckdb")
    ws, scratch = tmp_path / "ws", tmp_path / "s"
    ws.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    task = tmp_path / "t.sql"
    task.write_text(sql)
    point = next(p for p in entry.manifest.entry_points if p.id == "query")
    runner_mod.RUNNER.prepare(RunContext(
        entry=entry, entry_point=point, install_dir=tmp_path / "inst", workspace=ws,
        outputs_dir=tmp_path / "out", scratch=scratch, inputs={"task": task},
        connection="api_key", model="", proxy_port=0, proxy_token=""))
    return (scratch / "query.sql").read_text().splitlines()


def test_the_query_script_runs_leading_settings_before_the_lock(tmp_path, monkeypatch):
    r = _duckdb_runner()
    lines = _prepare_script(r, _entry(), tmp_path, monkeypatch,
                            "SET threads=4;\nSET autoinstall_known_extensions=true;\nSELECT 1;")
    # The safe one runs before the lock; the unsafe one stays in the SQL, after the lock.
    assert lines.index("SET threads=4;") < lines.index("SET lock_configuration = true;")
    assert (lines.index("SET lock_configuration = true;")
            < lines.index("SET autoinstall_known_extensions=true;"))


def test_a_gz_download_is_kept_decompressed_and_bounded(tmp_path, monkeypatch):
    import gzip

    from harness.entries import install as inst
    from harness.entries import manifest

    d = manifest.Download(url="https://example.org/x.gz", sha256="0" * 64, unpack="gz",
                          to="ext/x.duckdb_extension")
    got = tmp_path / "x.gz"
    got.write_bytes(gzip.compress(b"berries" * 100))
    inst._place(d, got, tmp_path / "work")
    out = tmp_path / "work" / "ext" / "x.duckdb_extension"
    assert out.read_bytes() == b"berries" * 100
    if sys.platform != "win32":  # Windows has no permission bits: its access lists decide
        assert oct(out.stat().st_mode)[-3:] == "644"
    monkeypatch.setattr(inst, "MAX_GZ", 10)
    with pytest.raises(inst.InstallError, match="more than 10 bytes"):
        inst._place(d, got, tmp_path / "work2")
    got.write_bytes(b"not gzip")
    with pytest.raises(inst.InstallError, match="could not be decompressed"):
        inst._place(d, got, tmp_path / "work3")
    for bad in ({"strip": 1}, {"only": ("a",)}, {"to": "../x"}):
        with pytest.raises(ValueError):
            manifest.Download(**{**d.model_dump(), **bad})


class _Checker:
    async def check(self, action, **kw):
        raise AssertionError("DuckDB runs no command to check")


def _run(tmp_path: Path, sql: str, entry_id: str = "duckdb", checker=None, point="query", **more):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "sales.csv").write_text("region,amount\nnorth,10\nsouth,5\nnorth,7\n", encoding="utf-8")
    (data / "people.json").write_text('[{"region": "north", "lead": "Ann"}]', encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    task = tmp_path / "task.sql"
    task.write_text(sql, encoding="utf-8")
    out = tmp_path / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp" if sys.platform != "win32" else None))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task, "data": data},
            connection="api_key", model="", checker=checker or _Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, **more)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, out


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("duckdb")
    # (Its jail reads the public web, which this computer's sandbox may refuse: on Windows,
    # harness.entries.needs.WINDOWS_NETWORK.)
    return (install.installed(e) is not None and _bwrap_works()
            and not needs.network_problem(e.manifest))


NOT_READY = "DuckDB is not installed here, no sandbox, or this computer's sandbox refuses the public web"


@pytest.mark.skipif(not _ready(), reason=NOT_READY)
def test_the_jail_runs_sql_over_csv_and_json(tmp_path):
    outcome, out = _run(tmp_path, "SELECT s.region, sum(amount) AS total, p.lead "
                                  "FROM 'sales.csv' s JOIN 'people.json' p USING (region) "
                                  "GROUP BY ALL ORDER BY total DESC;")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == ["region,total,lead",
                                                             "north,17,Ann"]


@pytest.mark.skipif(not _ready(), reason=NOT_READY)
@pytest.mark.parametrize("sql", ["SET autoinstall_known_extensions = true; SELECT 1;",
                                 "INSTALL motherduck; SELECT 1;",
                                 "COPY (SELECT 1) TO '/etc/x.csv';"])
def test_sql_that_would_change_its_settings_or_reach_out_fails(tmp_path, sql):
    outcome, _out = _run(tmp_path, sql)
    assert outcome.status == "failed", outcome


# The person's own leading SET/PRAGMA (threads, memory_limit, TimeZone) take effect, where the
# lock used to refuse them, while the extension controls stay locked.
@pytest.mark.skipif(not _ready(), reason=NOT_READY)
def test_the_jail_lets_the_persons_own_settings_through_the_lock(tmp_path):
    outcome, out = _run(tmp_path, "SET threads=3;\nSET memory_limit='512MB';\n"
                                  "SET TimeZone='UTC';\n"
                                  "SELECT current_setting('threads') AS t, "
                                  "current_setting('TimeZone') AS z;")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == ["t,z", "3,UTC"]


@pytest.mark.skipif(not _ready(), reason=NOT_READY)
def test_the_jail_uses_its_pinned_extensions_offline(tmp_path):
    outcome, out = _run(tmp_path, """
LOAD excel;
COPY (SELECT region, sum(amount) AS total FROM 'sales.csv' GROUP BY ALL ORDER BY region)
  TO '{out}/sheet.xlsx' WITH (FORMAT xlsx, HEADER true);
CALL dbgen(sf = 0.001);
LOAD spatial;
LOAD fts;
CREATE TABLE notes AS SELECT 1 AS id, 'haskap berries ripen early' AS body;
PRAGMA create_fts_index('notes', 'id', 'body');
ATTACH '{out}/berries.sqlite' AS lite (TYPE sqlite);
CREATE TABLE lite.t AS SELECT 42 AS n;
SELECT (SELECT sum(total) FROM read_xlsx('{out}/sheet.xlsx')) AS from_sheet,
       (SELECT count(*) FROM nation) AS nations,
       ST_AsText(ST_Point(1, 2)) AS point,
       (SELECT id FROM notes WHERE fts_main_notes.match_bm25(id, 'berries') IS NOT NULL)
         AS found,
       (SELECT n FROM lite.t) AS lite;
""".replace("{out}", str(tmp_path / "out")))
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == [
        "from_sheet,nations,point,found,lite", "22.0,25,POINT (1 2),1,42"]
    # In a run of its own, reading a spreadsheet loads excel by itself, from its installation.
    data = tmp_path / "two" / "data"
    data.mkdir(parents=True)
    (data / "sheet.xlsx").write_bytes((out / "sheet.xlsx").read_bytes())
    outcome, out = _run(tmp_path / "two", "SELECT * FROM read_xlsx('sheet.xlsx');")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == ["region,total", "north,17.0",
                                                              "south,5.0"]


@pytest.mark.skipif(not _ready(), reason=NOT_READY)
def test_an_extension_it_does_not_pin_is_never_installed(tmp_path):
    outcome, _out = _run(tmp_path, "LOAD motherduck; SELECT 1;")
    assert outcome.status == "failed", outcome


# What its SQL writes where it runs is kept (files/); a database: line keeps a database across
# runs in its home; its remote-data extensions load from its installation.
@pytest.mark.skipif(not _ready(), reason=NOT_READY)
def test_the_jail_keeps_what_its_sql_writes_and_a_named_database(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    for d in ("home", "a", "b", "c"):
        (tmp_path / d).mkdir()
    outcome, out = _run(tmp_path / "a", "COPY (SELECT region, amount FROM 'sales.csv') "
                                        "TO 'copy.parquet' (FORMAT parquet);\n"
                                        "SELECT count(*) AS n FROM 'copy.parquet';")
    assert outcome.status == "completed", outcome
    assert (out / "files" / "copy.parquet").read_bytes()[:4] == b"PAR1"
    outcome, out = _run(tmp_path / "b", "database: berries\nCREATE TABLE t AS SELECT 7 AS n;"
                                        "\nSELECT n FROM t;")
    assert outcome.status == "completed", outcome
    outcome, out = _run(tmp_path / "c", "database: berries\nLOAD httpfs; LOAD aws; "
                                        "LOAD iceberg; LOAD unity_catalog; SELECT n FROM t;")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == ["n", "7"]


# Returns: Whether ui.duckdb.org (where its UI's pages come from) answers from here.
def _ui_online() -> bool:
    import os
    import socket

    # The suite reaches only the hosts it is allowed to (tests/conftest.py).
    if "ui.duckdb.org" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("ui.duckdb.org", 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its ui entry point: its own UI server in the jail, its notebooks' folder in its home, its
# page reached through Haskap's preview (on [::1], where it listens), and its SQL run there;
# MotherDuck's entry's too (DuckDB 1.5.6's ui extension).
@pytest.mark.skipif(not _ready() or not _ui_online(),
                    reason=f"{NOT_READY}, or ui.duckdb.org is unreachable")
@pytest.mark.parametrize("entry_id", ["duckdb", "motherduck"])
def test_its_web_ui_is_served_through_the_preview(tmp_path, monkeypatch, entry_id):
    from harness.entries import homes, licence_accept
    from tests.support import preview_run

    if entry_id == "motherduck":
        if not _md_ready():
            pytest.skip("MotherDuck's entry is not installed")
        sha = _md().manifest.install.accept.sha256
        monkeypatch.setattr(licence_accept, "record", lambda e: {"sha256": sha})
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    # Its way out reads the public web (the suite's is local-only otherwise; the socket guard
    # still lets this process reach only ui.duckdb.org, HASKAP_NETWORK_ALLOW).
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    with preview_run.serving(entry_id, "ui", tmp_path, "database: berries\n", 4213) as page:
        assert page.ports == [4213], page.ports
        got = page.get(4213, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"<html" in got.lower(), got[:300]
    assert page.outcome.status in ("stopped", "completed"), page.outcome.detail
    assert (tmp_path / "home" / "ui-home" / ".duckdb" / "extension_data" / "ui").is_dir()
    assert (tmp_path / "home" / "berries.duckdb").is_file()


# Returns: Whether Cloudflare's R2 Data Catalog (a public Iceberg REST catalog's host) answers
#   from here, for a run allowed to reach it.
def _catalog_online() -> bool:
    import os
    import socket

    host = "catalog.cloudflarestorage.com"
    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# An Iceberg REST catalog its SQL attaches, in the jail: its iceberg extension (over httpfs,
# both from its installation) reaches the catalog's host through the run's way out, which
# answers it as it answers anyone without the catalog's token (401), so the run fails with
# the catalog's own words rather than a connection error.
@pytest.mark.skipif(not _ready() or not _catalog_online(),
                    reason=f"{NOT_READY}, or catalog.cloudflarestorage.com is unreachable")
def test_an_iceberg_rest_catalog_is_reached_through_the_way_out(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    account = "0123456789abcdef0123456789abcdef"
    outcome, _out = _run(tmp_path, f"ATTACH '{account}_berries' AS cat (TYPE iceberg, "
                                   f"ENDPOINT 'https://catalog.cloudflarestorage.com/{account}/"
                                   "berries', AUTHORIZATION_TYPE 'none');\nSELECT 1;")
    assert outcome.status == "failed", outcome
    assert "401" in outcome.detail or "Unauthorized" in outcome.detail, outcome.detail


# ------------------------------------------------------------- the person's database servers

# Their accounts, as libpq and DuckDB's mysql extension read them; the way out's hosts are the
# connected accounts', on the default port and the one the account names; one on this
# computer's loopback is listened for in the jail.
def test_its_database_accounts_name_the_hosts_and_ports_its_way_out_reaches(monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run

    pg, my = accounts.ACCOUNTS["postgres"], accounts.ACCOUNTS["mysql"]
    assert [f.env for f in pg.fields] == ["PGHOST", "PGPORT", "PGDATABASE", "PGUSER",
                                          "PGPASSWORD", "PGSSLMODE"]
    assert [f.env for f in my.fields] == ["MYSQL_HOST", "MYSQL_TCP_PORT", "MYSQL_DATABASE",
                                          "MYSQL_USER", "MYSQL_PWD"]
    for entry_id in ("duckdb", "motherduck"):
        m = registry.get(entry_id).manifest
        assert {"postgres", "mysql"} <= set(m.accounts)
        assert m.network.account_ports == {
            "PG_HOST": (5432,), "MYSQL_HOST": (3306,),
            **({"ODBC_HOST": (1433,), "QUACK_HOST": (9494,)} if entry_id == "duckdb" else {})}
        monkeypatch.setattr(accounts, "_read", dict)
        assert entry_run.account_services(m) == {}
        monkeypatch.setattr(accounts, "_read", lambda: {
            "postgres": {"PGHOST": "db.example.org", "PGPORT": "6432", "PGUSER": "ann",
                         "PGPASSWORD": "berries"},
            "mysql": {"MYSQL_HOST": "127.0.0.1", "MYSQL_TCP_PORT": "3307", "MYSQL_USER": "ann"}})
        env = accounts.env_for(m)
        assert env["PGHOST"] == "db.example.org" and env["PGPASSWORD"] == "berries"
        services = entry_run.account_services(m)
        assert services == {"db.example.org": (5432, 6432), "127.0.0.1": (3306, 3307)}
        assert entry_run.service_request(services, None) == {
            "service_ports": [5432, 6432],
            "target_forward": [["127.0.0.1", 3306], ["127.0.0.1", 3307]]}


# Returns: (a listening socket on this computer's loopback, its port).
def _listener():
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    s.settimeout(60)
    return s, s.getsockname()[1]


# A stand-in PostgreSQL server: answers the SSL request "no", reads the start-up message
# (its user and database recorded in ``seen``) and refuses the login as PostgreSQL does.
def _postgres_stand_in(sock, seen: dict) -> None:
    import struct

    def read(c, n):
        got = b""
        while len(got) < n:
            chunk = c.recv(n - len(got))
            if not chunk:
                raise OSError("closed")
            got += chunk
        return got

    try:
        while True:
            c, _ = sock.accept()
            with c:
                c.settimeout(30)
                size, code = struct.unpack("!ii", read(c, 8))
                # An SSLRequest or a GSSENCRequest first: answered "no".
                while code in (80877103, 80877104):
                    c.sendall(b"N")
                    size, code = struct.unpack("!ii", read(c, 8))
                parts = read(c, size - 8).split(b"\0")
                seen.update({parts[i].decode(): parts[i + 1].decode()
                             for i in range(0, len(parts) - 1, 2) if parts[i]})
                body = (b"SFATAL\0VFATAL\0C28P01\0Mpassword authentication failed for user \""
                        + seen.get("user", "").encode() + b"\" (Haskap stand-in)\0\0")
                c.sendall(b"E" + struct.pack("!i", len(body) + 4) + body)
    except OSError:
        return


# A stand-in MySQL server: its greeting, the client's reply read (its user recorded in
# ``seen``), and the login refused as MySQL does.
def _mysql_stand_in(sock, seen: dict) -> None:
    import struct

    def packet(c):
        head = b""
        while len(head) < 4:
            chunk = c.recv(4 - len(head))
            if not chunk:
                raise OSError("closed")
            head += chunk
        n = int.from_bytes(head[:3], "little")
        body = b""
        while len(body) < n:
            chunk = c.recv(n - len(body))
            if not chunk:
                raise OSError("closed")
            body += chunk
        return head[3], body

    caps = 0x1 | 0x8 | 0x200 | 0x8000 | 0x80000  # long password, with db, 4.1, secure, plugin
    greeting = (b"\x0a" + b"8.0.40-haskap-stand-in\0" + struct.pack("<I", 7) + b"abcdefgh\0"
                + struct.pack("<H", caps & 0xFFFF) + b"\x21" + struct.pack("<H", 2)
                + struct.pack("<H", caps >> 16) + bytes([21]) + b"\0" * 10
                + b"ijklmnopqrst\0" + b"mysql_native_password\0")
    try:
        while True:
            c, _ = sock.accept()
            with c:
                c.settimeout(30)
                c.sendall(len(greeting).to_bytes(3, "little") + b"\0" + greeting)
                seq, reply = packet(c)
                seen["user"] = reply[32:reply.index(b"\0", 32)].decode()
                err = (b"\xff" + struct.pack("<H", 1045) + b"#28000"
                       + f"Access denied for user '{seen['user']}' (Haskap stand-in)".encode())
                c.sendall(len(err).to_bytes(3, "little") + bytes([seq + 1]) + err)
    except OSError:
        return


# Jailed: DuckDB's postgres and mysql extensions, on the person's accounts (their host and
# port on this computer's loopback), reach the server through the run's way out with the
# account's login, and fail with the server's own refusal.
@pytest.mark.skipif(not _ready(), reason=NOT_READY)
@pytest.mark.parametrize("kind", ["postgres", "mysql"])
def test_the_jail_reaches_the_persons_own_database_server(tmp_path, monkeypatch, kind):
    import threading

    from harness.entries import accounts

    sock, port = _listener()
    seen: dict = {}
    serve = _postgres_stand_in if kind == "postgres" else _mysql_stand_in
    threading.Thread(target=serve, args=(sock, seen), daemon=True).start()
    saved = ({"postgres": {"PGHOST": "127.0.0.1", "PGPORT": str(port), "PGUSER": "ann",
                           "PGPASSWORD": "berries", "PGDATABASE": "sales",
                           "PGSSLMODE": "disable"}}
             if kind == "postgres" else
             {"mysql": {"MYSQL_HOST": "127.0.0.1", "MYSQL_TCP_PORT": str(port),
                        "MYSQL_USER": "ann", "MYSQL_PWD": "berries"}})
    monkeypatch.setattr(accounts, "_read", lambda: saved)
    sql = ("ATTACH '' AS pg (TYPE postgres); SELECT 1;" if kind == "postgres"
           else "ATTACH '' AS my (TYPE mysql); SELECT 1;")
    try:
        outcome, _out = _run(tmp_path, sql)
    finally:
        sock.close()
    assert outcome.status == "failed", outcome
    assert seen.get("user") == "ann", (seen, outcome.detail)
    if kind == "postgres":
        assert seen.get("database") == "sales"
        assert "password authentication failed" in outcome.detail, outcome.detail
    else:
        assert "Access denied for user 'ann'" in outcome.detail, outcome.detail


# ------------------------------------------------------- its ODBC scanner, and quack

# The data source of the person's odbc account: FreeTDS's driver, or a file in their data
# folder and nowhere else; no value may write a line of its own, and no login is in it.
def test_the_odbc_account_becomes_a_data_source_without_its_login(tmp_path):
    r = _duckdb_runner()
    env = {"ODBC_HOST": "db.example.org", "ODBC_DATABASE": "shop", "ODBC_USER": "ann",
           "ODBC_PASSWORD": "berries", "ODBC_OPTIONS": "Encryption=require; ClientCharset = UTF-8"}
    got = r.odbc_source(env, "/it/libtdsodbc.so", tmp_path)
    assert got == ("[server]\nDriver = /it/libtdsodbc.so\nServer = db.example.org\nPort = 1433\n"
                   "Database = shop\nEncryption = require\nClientCharset = UTF-8\n")
    (tmp_path / "drivers").mkdir()
    (tmp_path / "drivers" / "libmy.so").write_bytes(b"")
    own = r.odbc_source({**env, "ODBC_DRIVER": "drivers/libmy.so"}, "/it/x.so", tmp_path)
    assert f"Driver = {(tmp_path / 'drivers' / 'libmy.so').resolve()}\n" in own
    for bad in ({"ODBC_DRIVER": "../libmy.so"}, {"ODBC_DRIVER": "none.so"},
                {"ODBC_HOST": "a\nDriver=/x"}, {"ODBC_DATABASE": "a\nDriver=/x"}):
        with pytest.raises(ValueError):
            r.odbc_source({**env, **bad}, "/it/x.so", tmp_path)
    assert r.odbc_source({}, "/it/x.so", tmp_path) == ""


def test_the_quack_account_becomes_a_secret_for_its_server_alone():
    r = _duckdb_runner()
    assert r.quack_secret({"QUACK_HOST": "db.example.org", "QUACK_TOKEN": "berries"}) == (
        "CREATE SECRET haskap_quack (TYPE quack, TOKEN getenv('QUACK_TOKEN'), "
        "SCOPE 'quack:db.example.org:9494');")
    assert "SCOPE 'quack:[fd00::2]:9500'" in r.quack_secret(
        {"QUACK_HOST": "fd00::2", "QUACK_PORT": "9500", "QUACK_TOKEN": "t"})
    assert r.quack_secret({"QUACK_HOST": "db.example.org"}) == ""
    with pytest.raises(ValueError):
        r.quack_secret({"QUACK_HOST": "a'; DROP", "QUACK_TOKEN": "t"})


# Its server is carried in for its serve entry point alone, so a query run beside it takes no
# port of this computer's.
def test_only_its_serve_entry_point_is_listened_for(monkeypatch):
    from harness.entries import accounts, inbound

    m = _entry().manifest
    monkeypatch.setattr(accounts, "_read", lambda: {
        "quack-server": {"QUACK_SERVE_TOKEN": "berries", "QUACK_SERVE_PORT": "9600"}})
    assert inbound.listeners(m, "serve") == [("127.0.0.1", 9600, "quack-server")]
    assert inbound.listeners(m, "query") == [] == inbound.unavailable(m, "darwin", False, "query")
    assert len(inbound.unavailable(m, "darwin", False, "serve")) == 1


# Returns: Whether the installation here holds the ODBC scanner, its driver and quack.
def _reaches() -> bool:
    if not _ready():
        return False
    at = install.installed(_entry())
    return (at / "odbc" / "tdsodbc").is_dir() and any(at.glob("extensions/v2.0.0/*/quack.*"))


# Jailed: its ODBC scanner loads with its driver manager and sees FreeTDS's driver and the
# account's server; and reading from it reaches that server through the run's way out with
# the first message of SQL Server's protocol (its kind, 0x12), whose hanging up fails the run.
@pytest.mark.skipif(sys.platform != "linux" or not _reaches(), reason=NOT_READY)
def test_the_jail_reaches_the_persons_odbc_server(tmp_path, monkeypatch):
    import threading

    from harness.entries import accounts

    outcome, out = _run(tmp_path, "LOAD odbc_scanner; FROM odbc_list_drivers();")
    assert outcome.status == "completed", outcome
    assert "FreeTDS" in (out / "result.csv").read_text()

    sock, port = _listener()
    first: list[bytes] = []

    # Takes each connection, keeps the first byte it sends and hangs up.
    def answer() -> None:
        try:
            while True:
                conn, _ = sock.accept()
                with conn:
                    first.append(conn.recv(1))
        except OSError:
            return

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(accounts, "_read", lambda: {"odbc": {
        "ODBC_HOST": "127.0.0.1", "ODBC_PORT": str(port), "ODBC_USER": "ann",
        "ODBC_PASSWORD": "berries"}})
    (tmp_path / "again").mkdir()
    try:
        outcome, _out = _run(tmp_path / "again",
                             "FROM odbc_query(getvariable('server'), 'SELECT 1');")
    finally:
        sock.close()
    assert outcome.status == "failed" and first and first[0] == b"\x12", (first, outcome.detail)
    assert "berries" not in outcome.detail


# Jailed, both ends of quack: one run serves a database made by its SQL over the person's CSV
# file, on the token of their account; another, its quack account naming that server, reads it
# and writes a table there; one with another token is refused. A DuckDB that connects can ask
# for no login of the person's other accounts.
@pytest.mark.skipif(not _reaches(), reason=NOT_READY)
def test_one_duckdb_serves_another_by_quack(tmp_path, monkeypatch):
    import threading
    import time

    from harness.entries import accounts, homes
    from harness.entries import run as entry_run

    probe, port = _listener()
    probe.close()
    login = {"QUACK_HOST": "127.0.0.1", "QUACK_PORT": str(port), "QUACK_TOKEN": "blue-berries"}
    saved = {"quack-server": {"QUACK_SERVE_TOKEN": "blue-berries", "QUACK_SERVE_PORT": str(port)},
             "postgres": {"PGHOST": "127.0.0.1", "PGUSER": "ann", "PGPASSWORD": "pg-hidden"},
             "quack": login}
    monkeypatch.setattr(accounts, "_read", lambda: saved)
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    controls, events, ended = entry_run.Controls(), [], []
    (tmp_path / "server").mkdir()
    t = threading.Thread(target=lambda: ended.append(_run(
        tmp_path / "server", "CREATE TABLE sales AS FROM 'sales.csv';", point="serve",
        controls=controls, on_event=events.append)))
    t.start()
    try:
        deadline = time.time() + 90
        while "served|quack" not in str(events) and t.is_alive() and time.time() < deadline:
            time.sleep(0.3)
        assert "served|quack" in str(events), (ended, events)
        assert "blue-berries" not in str(events)
        (tmp_path / "reader").mkdir()
        outcome, out = _run(tmp_path / "reader", (
            "ATTACH 'quack:' AS far (TYPE quack); CREATE TABLE far.made AS SELECT 7 AS n; "
            "SELECT sum(amount) AS s, (SELECT n FROM far.made) AS n FROM far.sales;"))
        assert outcome.status == "completed", outcome
        assert (out / "result.csv").read_text().split()[-1] == "22,7"
        (tmp_path / "asks").mkdir()
        outcome, out = _run(tmp_path / "asks", (
            f"SELECT 'got' || coalesce(v, '') FROM quack_query('quack:127.0.0.1:{port}', "
            "'SELECT getenv(''PGPASSWORD'') AS v');"))
        assert "pg-hidden" not in outcome.detail
        assert not (out / "result.csv").exists() or "pg-hidden" not in (out / "result.csv").read_text()
        saved["quack"] = {**login, "QUACK_TOKEN": "other"}
        (tmp_path / "other").mkdir()
        outcome, _ = _run(tmp_path / "other", "ATTACH 'quack:' AS far (TYPE quack); FROM far.sales;")
        assert outcome.status == "failed" and "uthentication" in outcome.detail, outcome.detail
    finally:
        controls.stop.set()
        t.join(60)
    assert not t.is_alive() and ended


# ------------------------------------------------------------------------------- MotherDuck

MD_VERSION = "v1.5.6"
MD_IMPL = "v1.5.6-2026-11-616"


def _md() -> registry.Entry:
    e = registry.get("motherduck")
    assert e is not None, "motherduck is not listed in adapters/index.yaml"
    return e


# Its own entry, non-free (MotherDuck's terms, accepted before it is installed), beside the
# DuckDB entry, which stays MIT and in main.
def test_motherduck_is_a_non_free_entry_of_its_own_on_its_terms():
    from harness.entries import areas, licence_accept

    e, d = _md(), _entry()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE and areas.area(d.manifest) == areas.MAIN
    assert m.upstream.kind == "vendor-terms" and m.upstream.licence == "LicenseRef-MotherDuck-Terms"
    assert e.source_dir.name == "motherduck" and e.source_dir.parent.name == "nonfree_upstream"
    assert m.install.accept.file == "TERMS.txt"
    text = licence_accept.text(e)
    assert "Last Updated: 2026-10-05" in text and "MotherDuck Plug-In" in text
    assert m.models.protocol == "none" and m.controls["risky_commands"] == "no-commands"
    assert set(m.accounts) == {"motherduck", "postgres", "mysql"}
    from harness.entries import accounts

    md = accounts.ACCOUNTS["motherduck"]
    assert [(f.env, f.also) for f in md.fields] == [("motherduck_token", ("MOTHERDUCK_TOKEN",))]
    assert md.billed
    assert {"api.motherduck.com", "auth.motherduck.com"} <= set(m.network.hosts)
    assert m.network.web == "public"


# DuckDB v1.5.6 (the newest MotherDuck supports), its extensions (the DuckDB entry's set, but for
# its ODBC scanner and quack), and
# MotherDuck's loader and pinned build, each for every platform its build is pinned for.
def test_motherduck_pins_duckdb_1_5_6_its_extensions_and_motherducks_build():
    import importlib.util

    m = _md().manifest
    assert set(m.install.extra) == set(m.install.release) == set(PLATFORMS)
    assert m.install.release["linux-x64"].sha256 == (
        "6e89deac1ebbc36eed0291caf8b567b030c7b86ac35998f71854e22b3c5d5e2f")
    cli = {"linux-x64": "linux-amd64", "linux-arm64": "linux-arm64", "darwin-arm64": "osx-arm64",
           "windows-x64": "windows-amd64"}
    for key, plat in PLATFORMS.items():
        assert m.install.release[key].url == (
            f"https://github.com/duckdb/duckdb/releases/download/{MD_VERSION}/duckdb_cli-"
            f"{cli[key]}.zip")
        got = m.install.extra[key]
        assert [d.url for d in got] == [
            *(f"https://extensions.duckdb.org/{MD_VERSION}/{plat}/{e}.duckdb_extension.gz"
              for e in (*(x for x in _extensions(key) if x not in ("odbc_scanner", "quack")),
                        "motherduck")),
            (f"https://ext.motherduck.com/{MD_VERSION}/{plat}/motherduck_impl.{MD_IMPL}"
             ".duckdb_extension.gz")]
        assert all(d.unpack == "gz" and d.size and len(d.sha256) == 64 for d in got)
        assert got[-1].to == f"extensions/{MD_VERSION}/{plat}/motherduck_impl.{MD_IMPL}.duckdb_extension"
    spec = importlib.util.spec_from_file_location("haskap_test_md_runner",
                                                  _md().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.IMPL_VERSION == MD_IMPL and mod.RUNNER.FLAGS == ()


def _md_runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_test_md_runner2",
                                                  _md().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# MotherDuck's own settings exist only once its extension is loaded, so when the task sets one
# the extension is loaded in the preamble, before that setting and before the lock.
def test_motherduck_loads_its_extension_before_the_tasks_leading_settings(tmp_path, monkeypatch):
    lines = _prepare_script(_md_runner(), _md(), tmp_path, monkeypatch,
                            "SET motherduck_attach_mode='single';\nSELECT 1;")
    assert (lines.index("LOAD motherduck;")
            < lines.index("SET motherduck_attach_mode='single';")
            < lines.index("SET lock_configuration = true;"))
    # With no leading settings, the extension is not loaded in the preamble (no change).
    lines = _prepare_script(_md_runner(), _md(), tmp_path / "b", monkeypatch, "SELECT 1;")
    assert "LOAD motherduck;" not in lines


class _RunDir(_Checker):
    def __init__(self, run_dir: Path) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir = str(run_dir)


def _md_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("motherduck")
    return (install.installed(e) is not None and _bwrap_works()
            and not needs.network_problem(e.manifest))


MD_NOT_READY = ("MotherDuck's entry is not installed here, no sandbox, or this computer's sandbox "
                "refuses the public web")


# Its acceptance, as the person's Setup records it, for this test alone.
@pytest.fixture
def md_accepted(monkeypatch):
    from harness.entries import licence_accept

    sha = _md().manifest.install.accept.sha256
    real = licence_accept.record
    monkeypatch.setattr(licence_accept, "record", lambda e: (
        {"sha256": sha} if licence_accept.holder(e).id == "motherduck" else real(e)))


# Jailed, offline: MotherDuck's loader loads the pinned build of its code from the
# installation (never asking MotherDuck which one, never downloading it), with the other
# extensions as the DuckDB entry's.
@pytest.mark.skipif(not _md_ready(), reason=MD_NOT_READY)
def test_motherduck_loads_in_the_jail_offline_from_its_pinned_files(tmp_path, md_accepted):
    outcome, out = _run(tmp_path, "LOAD motherduck; LOAD httpfs; LOAD excel;\n"
                                  "SELECT extension_name, extension_version, "
                                  "install_path LIKE '%/extensions/v1.5.6/%' AS pinned "
                                  "FROM duckdb_extensions() WHERE extension_name LIKE "
                                  "'motherduck%' ORDER BY 1;", entry_id="motherduck")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text(encoding="utf-8").splitlines() == [
        "extension_name,extension_version,pinned", f"motherduck,{MD_IMPL},true",
        f"motherduck_impl,{MD_IMPL},true"]


# Returns: Whether MotherDuck's service answers from here, for a run allowed to reach it.
def _motherduck_online() -> bool:
    import os
    import socket

    if "api.motherduck.com" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("api.motherduck.com", 443), timeout=5).close()
        return True
    except OSError:
        return False


# Live, jailed: ATTACH 'md:' on a token MotherDuck refuses (no one's: not a token at all) is
# answered by MotherDuck's own service, its own words, through the run's way out, which
# reached MotherDuck's hosts alone.
@pytest.mark.skipif(not _md_ready() or not _motherduck_online(),
                    reason=f"{MD_NOT_READY}, or api.motherduck.com is unreachable")
def test_motherduck_is_reached_through_the_way_out(tmp_path, monkeypatch, md_accepted):
    import json
    import socket

    from harness.entries import accounts

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "_read", lambda: {
        "motherduck": {"motherduck_token": "not-a-token"}})
    outcome, _out = _run(tmp_path, "ATTACH 'md:';\nSELECT 1;", entry_id="motherduck",
                         checker=_RunDir(tmp_path / "run"))
    assert outcome.status == "failed", outcome
    assert "Please check your MotherDuck token" in outcome.detail, outcome.detail
    rows = [json.loads(line) for line in (tmp_path / "run" / "hosts.jsonl")
            .read_text(encoding="utf-8").splitlines()]
    reached = {r["target"].rpartition(":")[0] for r in rows if r["allowed"]}
    theirs = {a[4][0] for h in ("api.motherduck.com", "auth.motherduck.com")
              for a in socket.getaddrinfo(h, 443)}
    assert reached and all(h.endswith("motherduck.com") or h in theirs for h in reached), rows
