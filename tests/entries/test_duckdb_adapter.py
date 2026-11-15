# tests/entries/test_duckdb_adapter.py
# Purpose: Checks the DuckDB entry ("Ask my data with SQL"): its manifest and pin (MIT, its
#   release builds by the digest GitHub records, no model, no command of its own); and, where
#   it is installed, the real broker and jail: the person's SQL over a CSV and a JSON file
#   gives result.csv, while SQL that would change its fixed settings or install an extension
#   fails, offline.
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
    assert support.refusal(m, "api_key") == "" and m.compute.remote is True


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
