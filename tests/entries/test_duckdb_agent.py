# tests/entries/test_duckdb_agent.py
# Purpose: Checks what DuckDB's command line offers beyond a query's CSV: its rows in its other ways
#   (a "format:" line), its other options ("duckdb:" lines), a DuckDB file of the person's opened to
#   read, its SQL formatter (the format entry point), and its agent mode (the ask entry point): a
#   coding agent's `duckdb`, on the pinned extensions, answering as DuckDB's own agent mode does,
#   with the person's quack login only where it is named. Jailed ones with stand-in models.
# Used by: pytest (scripts/run_tests.py collects it). A jailed test is skipped where DuckDB, its host
#   or the sandbox is missing.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.duckdb_adapter import runner as duck
from adapters.duckdb_adapter.shim import duckdb as shim
from harness.entries import accounts, homes, install, packs, registry
from harness.entries.contract import RunContext
from tests.entries.test_duckdb_adapter import NOT_READY, _ready, _run
from tests.entries.test_machine_keys import _pg_server
from tests.support import pack_run

here = pytest.mark.skipif(not _ready(), reason=NOT_READY)
CSV = "region,amount\nnorth,10\nsouth,\nnorth,7\n"


# ---- Its own runs ----

@here
@pytest.mark.parametrize("line,name,has", [
    ("format: json", "result.json", '"region":"north"'),
    ("format: markdown", "result.md", "| north  | 10 "),
    ("format: insert", "result.sql", "INSERT INTO"),
    ("duckdb: -noheader -nullvalue 'none given'", "result.csv", "none given")])
def test_its_rows_are_written_as_the_task_asks(tmp_path, line, name, has):
    outcome, out = _run(tmp_path, f"{line}\nSELECT region, nullif(amount, 5) AS amount "
                                  "FROM 'sales.csv' ORDER BY region;")
    assert outcome.status == "completed", outcome
    said = (out / name).read_text("utf-8")
    assert has in said, said
    if "noheader" in line:
        assert "region" not in said
    if name.endswith("json"):
        assert len(json.loads(said)) == 3


@here
def test_a_database_file_of_the_persons_is_opened_to_read(tmp_path):
    (tmp_path / "data").mkdir()
    program = install.installed(registry.get("duckdb")) / "duckdb"
    file = tmp_path / "data" / "shop.duckdb"
    subprocess.run([program, "-no-agent", str(file), "CREATE TABLE t AS SELECT 42 AS n"],
                   check=True, timeout=60, cwd=tmp_path)
    before = file.read_bytes()
    outcome, out = _run(tmp_path / ".", "database: shop.duckdb\nFROM t;")
    assert outcome.status == "completed", outcome
    assert (out / "result.csv").read_text("utf-8").split() == ["n", "42"]
    outcome, _out = _run(tmp_path, "database: shop.duckdb\nCREATE TABLE u AS SELECT 1;")
    assert outcome.status == "failed" and file.read_bytes() == before


@here
def test_its_formatter_lays_out_the_tasks_sql_or_the_working_copys(tmp_path):
    outcome, out = _run(tmp_path, "select a,sum(b) from t where x=1 group by a;", point="format")
    assert outcome.status == "completed", outcome
    said = (out / "formatted.sql").read_text("utf-8")
    assert said.startswith("SELECT a, sum(b)\nFROM t\n"), said
    ws = tmp_path / "ws"
    (ws / "q").mkdir()
    (ws / "q" / "one.sql").write_text("select 1 as n from t where a=2")
    outcome, _out = _run(tmp_path, "", point="format")
    assert outcome.status == "completed", outcome
    assert "SELECT 1 AS n" in (ws / "q" / "one.sql").read_text("utf-8")


# Returns: Its query's launch for ``task`` over a data folder holding one DuckDB file.
def _plan(tmp_path, monkeypatch, task: str):
    from adapters._shared import scanner

    monkeypatch.setattr(scanner, "program", lambda c: tmp_path / "duckdb")
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home")
    for d in ("ws", "data", "s"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "shop.duckdb").write_bytes(b"x")
    (tmp_path / "t.sql").write_text(task)
    e = registry.get("duckdb")
    return duck.RUNNER.prepare(RunContext(
        entry=e, entry_point=next(p for p in e.manifest.entry_points if p.id == "query"),
        install_dir=tmp_path / "inst", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
        scratch=tmp_path / "s", inputs={"task": tmp_path / "t.sql", "data": tmp_path / "data"},
        connection="api_key", model="", proxy_port=0, proxy_token=""))


def test_its_lines_become_its_command_lines_options(tmp_path, monkeypatch):
    plan = _plan(tmp_path, monkeypatch, "database: shop.duckdb\nduckdb: -nullvalue NA\nformat: tsv\n"
                 "SELECT 1;")
    argv = [str(a) for a in plan.argv]
    assert argv[argv.index("-nullvalue") + 1] == "NA" and "-readonly" in argv
    assert argv[-1] == str(tmp_path / "data" / "shop.duckdb")
    script = (tmp_path / "s" / "query.sql").read_text("utf-8")
    assert ".mode tabs" in script and "result.tsv" in script and "database:" not in script
    # A name alone is one Haskap keeps, whose home alone is written.
    plan = _plan(tmp_path, monkeypatch, "database: sales\nSELECT 1;")
    assert str(plan.argv[-1]) == str(tmp_path / "home" / "sales.duckdb")
    assert tmp_path / "home" in plan.rw and "-readonly" not in plan.argv


@pytest.mark.parametrize("task,why", [
    ("format: parquet\nSELECT 1;", "COPY"), ("duckdb: -unsigned\nSELECT 1;", "Haskap sets"),
    ("duckdb: --unsigned\nSELECT 1;", "Haskap sets"), ("duckdb: other.db\nSELECT 1;", "not an option"),
    ("duckdb: -cmd '.shell id'\nSELECT 1;", "Haskap sets"),
    ("database: ../../x.duckdb\nSELECT 1;", "neither")])
def test_a_line_it_cannot_use_is_refused_in_plain_words(tmp_path, monkeypatch, task, why):
    with pytest.raises(ValueError, match=why):
        _plan(tmp_path, monkeypatch, task)


# ---- Its agent mode ----

def test_its_agent_mode_is_a_whole_pack():
    e = registry.get("duckdb")
    assert packs.problems(e) == [] and e.manifest.pack.adapter_tools == {"duckdb": "shim/duckdb.py"}
    # The database servers its command line reads by their variables are its host's too.
    assert set(e.manifest.accounts) - set(e.manifest.pack.accounts_apart) == {
        "postgres", "mysql"} and e.manifest.pack.keys_outside == "full"
    assert "{outputs}/answer.md" in (e.adapter_dir / "brief.md").read_text("utf-8")


# What its `duckdb` is started with: its settings first, not locked.
def test_its_command_starts_with_the_pinned_settings(tmp_path, monkeypatch):
    program = tmp_path / "duckdb"
    program.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    program.chmod(0o755)
    env = {"DUCKDB_PINNED": str(program), "PATH": "/usr/bin:/bin"}

    def said(*args: str) -> list[str]:
        return json.loads(subprocess.run([sys.executable, str(Path(shim.__file__)), *args], env=env,
                                         check=True, capture_output=True, timeout=30).stdout)

    first, settings, *rest = said("-c", "SELECT 1")
    assert first == "-cmd" and rest == ["-c", "SELECT 1"]
    assert f"SET extension_directories = ['{tmp_path}/extensions'];" in settings
    assert "allow_community_extensions = false" in settings and "lock_" not in settings


@pytest.mark.skipif(not (_ready() and pack_run.ready("duckdb")),
                    reason="DuckDB, Codex or the sandbox is missing")
def test_jailed_its_host_asks_the_data_with_duckdb(tmp_path, monkeypatch):
    said, ws, _outcome, checker = pack_run.commands(tmp_path, monkeypatch, "duckdb", "ask", [
        "duckdb -c \"SUMMARIZE FROM 'sales.csv'\"",
        "duckdb -c \"SELECT region, sum(amount) AS total FROM 'sales.csv' GROUP BY ALL ORDER BY 1\"",
        "duckdb -c \"LOAD excel; COPY (SELECT 1 AS n) TO 'n.xlsx' (FORMAT xlsx); FROM 'n.xlsx'\"",
        "duckdb -c \"SELEC 1\"; duckdb -manual regexp_extract | head -5",
        "duckdb -c \"INSTALL motherduck\""], files={"sales.csv": CSV})
    assert "null_percentage" in said[0], said
    # Its own agent mode: a compact table with each column's type, an error as JSON.
    assert "| region:VARCHAR | total:HUGEINT |" in said[1] and "| north | 17 |" in said[1], said
    assert (ws / "n.xlsx").is_file() and "| 1.0 |" in said[2], said[2]
    assert '"exception_type":"Parser"' in said[3] and "regexp_extract" in said[3], said
    assert "exception_type" in said[4], said
    assert any("SUMMARIZE" in c for c in checker.asked)


# With its database servers connected, what a command of its host's can read holds none of their
# passwords or tokens, and DuckDB still signs in to one: the way out puts the password in.
@pytest.mark.skipif(not (_ready() and pack_run.ready("duckdb")),
                    reason="DuckDB, Codex or the sandbox is missing")
def test_jailed_its_host_never_holds_a_database_login(tmp_path, monkeypatch):
    srv, got, _tls = _pg_server(10)
    accounts.save("quack", {"QUACK_HOST": "db.example.org", "QUACK_TOKEN": "quack-s3cret-0000"})
    accounts.save("postgres", {"PGHOST": "127.0.0.1", "PGPORT": str(srv.getsockname()[1]),
                               "PGUSER": "ann", "PGPASSWORD": "pg-s3cret-0000"})
    try:
        said, _ws, _outcome, _ = pack_run.commands(tmp_path, monkeypatch, "duckdb", "ask", [
            "env | grep -E '^(QUACK|PG)'", "duckdb -c \"ATTACH '' AS pg (TYPE postgres)\"",
            "cat /proc/*/environ 2>/dev/null | tr '\\0' '\\n' | grep -c 's3cre[t]'"])
    finally:
        srv.close()
    assert "PGUSER=ann" in said[0] and "PGPASSWORD=" in said[0] and "QUACK_TOKEN" not in said[0], said
    assert "s3cret" not in "".join(said) and said[2].strip().endswith("0"), said
    assert got and got[0].startswith(b"pSCRAM-SHA-256"), (got, said)
