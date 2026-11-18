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
#   SQLite file (sqlite_scanner); an extension it does not pin is never installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support


def _entry() -> registry.Entry:
    e = registry.get("duckdb")
    assert e is not None, "duckdb is not listed in adapters/index.yaml"
    return e


def test_its_manifest_and_pin():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "d54cbbe3df17e8e5ce68312f483b4155836112aa"
    assert m.upstream.licence == "MIT" and "DuckDB Foundation" in (e.source_dir / "LICENSE").read_text()
    assert e.source_refusal() == ""
    assert m.install.release["linux-x64"].sha256 == (
        "c6507206baf7793c6013dbd82368469a45f20dc0e17a6f92f204602f652ed2bc")
    assert m.models.protocol == "none" and m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro" and m.network.hosts == ()
    assert support.refusal(m, "api_key") == "" and m.compute.machine is True


# The extensions it pins, each for every platform its build is pinned for.
EXTENSIONS = ("avro", "delta", "ducklake", "encodings", "excel", "fts", "iceberg", "inet",
              "lance", "spatial", "sqlite_scanner", "tpcds", "tpch", "vortex", "vss")
PLATFORMS = {"linux-x64": "linux_amd64", "linux-arm64": "linux_arm64",
             "darwin-arm64": "osx_arm64"}


def test_its_extensions_are_pinned_for_each_platform_and_decompressed_into_it():
    m = _entry().manifest
    assert set(m.install.extra) == set(m.install.release) == set(PLATFORMS)
    for key, plat in PLATFORMS.items():
        got = m.install.extra[key]
        assert [d.url for d in got] == [
            f"https://extensions.duckdb.org/v2.0.0/{plat}/{e}.duckdb_extension.gz"
            for e in EXTENSIONS]
        assert all(d.unpack == "gz" and d.size and len(d.sha256) == 64 for d in got)
        assert [d.to for d in got] == [f"extensions/v2.0.0/{plat}/{e}.duckdb_extension"
                                       for e in EXTENSIONS]


def test_its_settings_load_extensions_only_from_its_installation(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_test_duckdb_runner",
                                                  _entry().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    got = mod.settings(tmp_path / "it's")
    assert got[0] == f"SET extension_directories = ['{tmp_path}/it''s/extensions'];"
    assert "SET autoinstall_known_extensions = false;" in got
    assert "SET allow_unsigned_extensions = false;" in got
    assert got[-1] == "SET lock_configuration = true;"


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
    assert out.read_bytes() == b"berries" * 100 and oct(out.stat().st_mode)[-3:] == "644"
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


def _run(tmp_path: Path, sql: str):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "sales.csv").write_text("region,amount\nnorth,10\nsouth,5\nnorth,7\n")
    (data / "people.json").write_text('[{"region": "north", "lead": "Ann"}]')
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    task = tmp_path / "task.sql"
    task.write_text(sql)
    out = tmp_path / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "duckdb", "query", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task, "data": data},
            connection="api_key", model="", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, out


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(registry.get("duckdb")) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="DuckDB or bubblewrap is missing")
def test_the_jail_runs_sql_over_csv_and_json(tmp_path):
    outcome, out = _run(tmp_path, "SELECT s.region, sum(amount) AS total, p.lead "
                                  "FROM 'sales.csv' s JOIN 'people.json' p USING (region) "
                                  "GROUP BY ALL ORDER BY total DESC;")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text().splitlines() == ["region,total,lead",
                                                             "north,17,Ann"]


@pytest.mark.skipif(not _ready(), reason="DuckDB or bubblewrap is missing")
@pytest.mark.parametrize("sql", ["SET autoinstall_known_extensions = true; SELECT 1;",
                                 "INSTALL httpfs; SELECT 1;",
                                 "COPY (SELECT 1) TO '/etc/x.csv';"])
def test_sql_that_would_change_its_settings_or_reach_out_fails(tmp_path, sql):
    outcome, _out = _run(tmp_path, sql)
    assert outcome.status == "failed", outcome


@pytest.mark.skipif(not _ready(), reason="DuckDB or bubblewrap is missing")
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
    assert (out / "result.csv").read_text().splitlines() == [
        "from_sheet,nations,point,found,lite", "22.0,25,POINT (1 2),1,42"]
    # In a run of its own, reading a spreadsheet loads excel by itself, from its installation.
    data = tmp_path / "two" / "data"
    data.mkdir(parents=True)
    (data / "sheet.xlsx").write_bytes((out / "sheet.xlsx").read_bytes())
    outcome, out = _run(tmp_path / "two", "SELECT * FROM read_xlsx('sheet.xlsx');")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text().splitlines() == ["region,total", "north,17.0",
                                                              "south,5.0"]


@pytest.mark.skipif(not _ready(), reason="DuckDB or bubblewrap is missing")
def test_an_extension_it_does_not_pin_is_never_installed(tmp_path):
    outcome, _out = _run(tmp_path, "LOAD httpfs; SELECT 1;")
    assert outcome.status == "failed", outcome
