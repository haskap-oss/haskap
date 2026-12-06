# tests/documents/test_document_tools.py
# Purpose: Checks the Documents tools on real small files: reading PDF, Word and spreadsheets, read-only SQL over CSV and SQLite, charts written into the working copy, their limits and their sandbox.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The executors are called as the SDK calls them, in a working copy made by the test; every
# request runs confined for real (harness.documents.confined). PDF and Excel files need the
# installed document readers (the `readers` fixture: skipped without them, failed with
# HASKAP_DOCUMENTS_TESTS set); the rest needs nothing installed. No model is asked.

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from harness.agents import document_tools as dt
from harness.runtime import confine
from tests.support.documents_world import (  # readers_fixture: the `readers` fixture
    make_docx,
    make_ods,
    make_pdf,
    make_xlsx,
    readers_fixture,  # noqa: F401
)

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")
ROOT = Path(__file__).resolve().parents[2]


# Returns: (working copy, scratch folder, a _Place on them that may write).
def _place(tmp_path: Path, can_write: bool = True) -> tuple[Path, Path, dt._Place]:
    ws, scratch = tmp_path / "ws", tmp_path / "scratch"
    ws.mkdir(parents=True)
    scratch.mkdir(parents=True)
    return ws, scratch, dt._Place(str(ws), str(scratch), can_write)


# Returns: The observation's text.
def _text(obs) -> str:
    return "".join(getattr(c, "text", "") for c in obs.content)


# Returns: The read tool's answer for path (relative) with the other fields given.
def _read(place: dt._Place, path: str, **kw):
    return dt.DocumentReadExecutor(place)(dt.HaskapDocumentReadAction(path=path, **kw))


# Returns: The query tool's answer.
def _query(place: dt._Place, sources: list, sql: str = "", **kw):
    return dt.DataQueryExecutor(place)(dt.HaskapDataQueryAction(
        sources=[dt.DataSource(**s) for s in sources], sql=sql, **kw))


# PDF pages, Word paragraphs and tables, Excel and OpenDocument cells and CSV cells, each read
# as it is in the file; a page range and a cell range give only those.
@needs_landlock
def test_documents_are_read_as_they_are_in_the_file(readers, tmp_path):
    ws, _scratch, place = _place(tmp_path)
    make_pdf(ws / "report.pdf", ["Alpha page one", "Beta page two (draft)", "Gamma page three"])
    got = _text(_read(place, "report.pdf", pages="2-3"))
    assert "report.pdf: PDF, 3 page(s); read pages 2-3" in got
    assert "Beta page two (draft)" in got and "Gamma page three" in got and "Alpha" not in got

    make_docx(ws / "notes.docx")
    got = _text(_read(place, "notes.docx"))
    assert "# Quarterly report" in got and "- North first" in got
    assert "| Region | Revenue |" in got and "| North | 1200 |" in got and "1 table(s)" in got

    make_xlsx(ws / "book.xlsx", {"Summary": [["total"], [3]],
                                 "Data": [["day", "units", "when"], ["mon", 4, ("date", 45658)],
                                          ["tue", 6.5, ("date", 45659)]]})
    got = _text(_read(place, "book.xlsx", sheet="Data", range="A2:C3"))
    assert "'Summary' 2 rows x 1 columns; 'Data' 3 rows x 3 columns" in got
    assert "2 | mon | 4 | 2025-01-01T00:00:00" in got and "3 | tue | 6.5 | 2025-01-02" in got
    assert "day" not in got

    make_ods(ws / "stock.ods")
    got = _text(_read(place, "stock.ods", range="A1:B5"))
    assert "'Stock' 3 rows x 2 columns" in got and "3 | nuts  extra | 7.5" in got

    (ws / "prices.csv").write_text("item;price\nbolt;0,10\nnut;0,05\n")
    got = _text(_read(place, "prices.csv", range="A2:B3"))
    assert "3 rows x 2 columns (delimiter ';')" in got and "2 | bolt | 0,10" in got


# A 3-column sheet whose file records a far larger size (a stale dimension A1:AD500 and a
# styled empty cell at Z500) is read as the cells it uses: its used size, the default range
# no wider than its columns, and a range asked for without its trailing empty rows and columns.
@needs_landlock
def test_a_sheet_is_read_as_the_cells_it_uses(readers, tmp_path):
    ws, _scratch, place = _place(tmp_path)
    book = ws / "three.xlsx"
    make_xlsx(book, {"Data": [["day", "units", "price"], ["mon", 4, 2.5], ["tue", 6, 3]]})
    with zipfile.ZipFile(book) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    sheet = parts["xl/worksheets/sheet1.xml"].decode()
    sheet = sheet.replace("<sheetData>", '<dimension ref="A1:AD500"/><sheetData>').replace(
        "</sheetData>", '<row r="500"><c r="Z500" s="1"/></row></sheetData>')
    parts["xl/worksheets/sheet1.xml"] = sheet.encode()
    with zipfile.ZipFile(book, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)

    got = _text(_read(place, "three.xlsx"))
    assert "'Data' 3 rows x 3 columns" in got
    assert "Cells A1:C3 of 'Data'" in got and "AD" not in got
    assert "row | A | B | C\n1 | day | units | price\n" in got and "3 | tue | 6 | 3" in got
    got = _text(_read(place, "three.xlsx", range="B2:H40"))
    assert "Cells B2:C3 (B2:H40 asked; the cells after these are empty) of 'Data'" in got
    assert "row | B | C\n2 | 4 | 2.5\n3 | 6 | 3" in got


# The limits hold and say so: at most 50 PDF pages and 1000 x 100 cells a call, text in parts
# with an offset to read on, a Word file declaring entities and a zip bomb refused unread.
@needs_landlock
def test_limits_hold_and_say_what_to_do(readers, tmp_path):
    ws, _scratch, place = _place(tmp_path)
    make_pdf(ws / "long.pdf", [f"Page number {i}" for i in range(1, 61)])
    got = _read(place, "long.pdf", pages="1-60")
    assert got.is_error and "At most 50 pages" in _text(got)
    first = _text(_read(place, "long.pdf", pages="1-40", max_chars=300))
    assert "[more text: call again with offset=300]" in first and "Page number 39" not in first
    later = _text(_read(place, "long.pdf", pages="1-40", offset=300, max_chars=100_000))
    assert "Page number 39" in later and "more text" not in later
    got = _read(place, "long.pdf", range="A1:A2000")
    assert not got.is_error            # a range means nothing to a PDF
    (ws / "big.csv").write_text("a\n1\n")
    got = _read(place, "big.csv", range="A1:A2000")
    assert got.is_error and "at most 1000 rows" in _text(got)

    entities = ('<?xml version="1.0"?><!DOCTYPE w:document [<!ENTITY a "aaaaaaaaaa">'
                '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><w:document/>')
    make_docx(ws / "laughs.docx", entities)
    got = _read(place, "laughs.docx")
    assert got.is_error and "declares a document type" in _text(got)
    with zipfile.ZipFile(ws / "bomb.docx", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"<w:document>" + b" " * (40 * 1024 * 1024))
    got = _read(place, "bomb.docx")
    assert got.is_error and "zip bomb" in _text(got)
    (ws / "notes.txt").write_text("plain")
    got = _read(place, "notes.txt")
    assert not got.is_error and _text(got).endswith("plain"), "plain text is read as written"
    (ws / "blob.bin").write_bytes(b"\x00\x01binary")
    got = _read(place, "blob.bin")
    assert got.is_error and "not a document kind this tool reads" in _text(got)


# A query joins a CSV file and a SQLite database and reads only: every way of writing,
# attaching or loading is refused, the database's bytes stay the same and nothing is created
# beside it; the row and time limits hold.
@needs_landlock
def test_queries_read_and_never_write(tmp_path):
    ws, _scratch, place = _place(tmp_path)
    (ws / "regions.csv").write_text("id,region,target\n1,North,10.5\n2,South,7\n3,East,\n")
    db = ws / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE orders (id INTEGER, region_id INTEGER, total REAL)")
        c.executemany("INSERT INTO orders VALUES (?, ?, ?)",
                      [(i, i % 3 + 1, i * 2.5) for i in range(1, 501)])
    c.close()
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    before = sorted(os.listdir(ws))
    sources = [{"path": "regions.csv"}, {"path": "shop.db"}]

    schema = _text(_query(place, sources))
    assert "- regions(id INTEGER, region TEXT, target REAL)" in schema
    assert "- shop.orders(id INTEGER, region_id INTEGER, total REAL)" in schema
    got = _text(_query(place, sources, "SELECT r.region, COUNT(*) AS n, SUM(o.total) AS s FROM "
                                      "orders o JOIN regions r ON r.id = o.region_id GROUP BY "
                                      "r.region ORDER BY r.region"))
    assert ("Result: 3 row(s)\nregion | n | s\nEast | 167 | 104792.5\nNorth | 166 | 103957.5\n"
            "South | 167 | 104375") in got
    limited = _text(_query(place, sources, "SELECT id FROM orders", max_rows=10))
    assert "Result: 10 row(s) (more rows exist" in limited

    outside = tmp_path / "copy.db"
    for sql in ("DELETE FROM orders", "UPDATE orders SET total = 0", "DROP TABLE orders",
                "INSERT INTO orders VALUES (1, 1, 1)", "CREATE TABLE x (a)",
                "CREATE TEMP TABLE x (a)", "DELETE FROM regions",
                f"ATTACH DATABASE '{outside}' AS other", f"VACUUM INTO '{outside}'",
                "PRAGMA writable_schema = ON", "SELECT load_extension('/lib/x.so')",
                "SELECT 1; DELETE FROM orders", "REPLACE INTO orders VALUES (1, 1, 1)"):
        got = _query(place, sources, sql)
        assert got.is_error, sql
        assert "refused" in _text(got) or "one statement" in _text(got), (sql, _text(got))
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest
    assert sorted(os.listdir(ws)) == before and not outside.exists()

    endless = ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) "
               "SELECT count(*) FROM n")
    started = time.monotonic()
    got = dt.DataQueryExecutor(place).ask({"op": "query", "sql": endless, "seconds": 1.0,
                                           "sources": []})
    assert not got["ok"] and "time limit of 1 s" in got["error"]
    assert time.monotonic() - started < 15


# Paths name files in the working copy only: outside it (relative, absolute, through a link),
# in .git, or a chart path that is not a plain .png/.svg file there, are refused before
# anything runs.
def test_paths_outside_the_working_copy_are_refused(tmp_path):
    ws, _scratch, place = _place(tmp_path)
    secret = tmp_path / "secret.csv"
    secret.write_text("password\nhunter2\n")
    (ws / "link.csv").symlink_to(secret)
    (ws / ".git").mkdir()
    (ws / ".git" / "config.csv").write_text("a\n1\n")
    for raw in ("../secret.csv", str(secret), "link.csv", ".git/config.csv", "missing.csv"):
        got = _read(place, raw)
        assert got.is_error and "hunter2" not in _text(got), raw
        got = _query(place, [{"path": raw}], "SELECT * FROM secret")
        assert got.is_error and "hunter2" not in _text(got), raw
    series = [dt.ChartSeries(y=[1, 2, 3])]
    (ws / "charts").symlink_to(tmp_path)
    for raw in ("../out.png", "/tmp/out.png", ".git/out.png", "out.txt", "charts/out.png"):
        got = dt.ChartExecutor(place)(dt.HaskapChartAction(chart="line", path=raw, series=series))
        assert got.is_error, raw
    assert not (tmp_path / "out.png").exists()


# Inside the confined driver the agent's read scope holds whatever path it is handed: a
# database in a hidden place (another agent's copy, Haskap's data) cannot be opened.
@needs_landlock
def test_the_driver_cannot_read_a_hidden_place(tmp_path, monkeypatch):
    from harness.documents import confined
    from harness.runtime import sandbox

    ws, _scratch, _ = _place(tmp_path)
    hidden = tmp_path / "other-agent"
    hidden.mkdir()
    with sqlite3.connect(hidden / "theirs.db") as c:
        c.execute("CREATE TABLE t (secret TEXT)")
        c.execute("INSERT INTO t VALUES ('their words')")
    c.close()
    (hidden / "theirs.csv").write_text("secret\ntheir words\n")
    monkeypatch.setattr(sandbox, "agent_scope", lambda: ([str(hidden)], []))
    for src in ({"path": str(hidden / "theirs.db"), "type": "sqlite"},
                {"path": str(hidden / "theirs.csv"), "type": "csv"}):
        got = confined.request({"op": "query", "sql": "SELECT * FROM theirs", "sources": [src]},
                               cwd=ws)
        assert not got["ok"] and "their words" not in json.dumps(got), got


# A chart is drawn confined and written into the working copy only by an agent that may change
# files; the same data gives the same bytes; a PNG goes to a model that takes images.
@needs_landlock
def test_charts_are_written_only_with_edit_and_are_deterministic(tmp_path):
    ws, _scratch, place = _place(tmp_path)
    action = dt.HaskapChartAction(
        chart="bar", path="report/figures/sales.png", title="Sales by region",
        y_label="Units", series=[dt.ChartSeries(name="2025", x=["North", "South"], y=[10, 7]),
                                 dt.ChartSeries(name="2026", x=["North", "South"], y=[12, 9])])
    got = dt.ChartExecutor(place, images=True)(action)
    assert not got.is_error, _text(got)
    first = (ws / "report/figures/sales.png").read_bytes()
    assert first[:8] == b"\x89PNG\r\n\x1a\n" and "Wrote report/figures/sales.png (PNG, 960 x 540" \
        in _text(got)
    assert any(type(c).__name__ == "ImageContent" for c in got.to_llm_content)
    again = dt.ChartExecutor(place)(action)
    assert (ws / "report/figures/sales.png").read_bytes() == first
    assert not any(type(c).__name__ == "ImageContent" for c in again.to_llm_content)
    svg = dt.ChartExecutor(place)(action.model_copy(update={"path": "sales.svg",
                                                            "title": "<script>x</script>"}))
    text = (ws / "sales.svg").read_text()
    assert not svg.is_error and "&lt;script&gt;" in text and "<script>" not in text

    _ws2, _s2, reader = _place(tmp_path / "ro", can_write=False)
    got = dt.ChartExecutor(reader)(action)
    assert got.is_error and "may not change files" in _text(got)
    bad = dt.ChartExecutor(place)(action.model_copy(update={"series": [
        dt.ChartSeries(x=[1, 2], y=[1.0])]}))
    assert bad.is_error and "same length" in _text(bad)


# Returns: The pids of this process's live descendants that carry a HASKAP_CHECK token (a
#   confined run's tree); unreadable ones are left out.
def check_processes() -> set[int]:
    parents: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fields = Path(f"/proc/{name}/stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if fields[0] != "Z":
            parents.setdefault(int(fields[1]), []).append(int(name))
    todo, tree = [os.getpid()], set()
    while todo:
        for child in parents.get(todo.pop(), []):
            if child not in tree:
                tree.add(child)
                todo.append(child)
    out = set()
    for pid in tree:
        try:
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(e.startswith(b"HASKAP_CHECK=") for e in env):
            out.add(pid)
    return out


# An interrupt stops a running request at once with its process tree.
@needs_landlock
def test_an_interrupt_stops_a_running_query(tmp_path):
    _ws, _scratch, place = _place(tmp_path)
    ex = dt.DataQueryExecutor(place)
    endless = ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) "
               "SELECT count(*) FROM n")
    before = check_processes()
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(ex.ask(
        {"op": "query", "sql": endless, "seconds": 60, "sources": []})))
    started = time.monotonic()
    t.start()
    time.sleep(1.0)
    ex.interrupt()
    t.join(timeout=15)
    assert not t.is_alive() and time.monotonic() - started < 10
    assert not out["ok"] and out["run"]["stopped"] == "cancelled"
    deadline = time.monotonic() + 10
    while check_processes() - before and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not check_processes() - before


# The tools come only through the Documents capabilities, and the path guard lets a read-only
# role read and query (judging only the paths, as reads) while refusing a credentials file and
# the chart tool; a chart over a protected input is refused for any role.
def test_the_tools_come_through_capabilities_and_the_guard(tmp_path):
    from harness.agents import roles
    from harness.catalog import protocols
    from harness.catalog.enforcement import capability_catalogue

    cat = {c["id"]: c for c in capability_catalogue()}
    assert {cat[c]["group"] for c in ("read_documents", "query_data", "make_charts")} \
        == {"Documents"}
    assert cat["read_documents"]["host_needs"] == ["documents"]
    assert cat["make_charts"]["requires"] == ["edit_files"]
    assert roles.capability_mask({"read_files", "read_documents", "query_data"}) \
        >= {dt.READ_TOOL, dt.QUERY_TOOL}
    assert dt.CHART_TOOL not in roles.capability_mask({"read_files", "query_data"})
    assert {dt.READ_TOOL, dt.QUERY_TOOL, dt.CHART_TOOL} <= roles.ALLOWED_TOOLS
    assert not protocols.eligible({"name": "A", "capabilities": [
        "read_files", "read_documents", "query_data"]}, "researcher")
    assert protocols.eligible({"name": "A", "capabilities": [
        "read_files", "edit_files", "make_charts"]}, "researcher")

    def guard(tool: str, tool_input: dict, **env_extra) -> int:
        env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1",
                   HARNESS_CONFIG=str(ROOT / "config/pipeline.yaml"), **env_extra)
        event = json.dumps({"event_type": "PreToolUse", "tool_name": tool,
                            "tool_input": tool_input, "working_dir": str(tmp_path)})
        return subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                              capture_output=True, text=True, cwd=ROOT, env=env,
                              check=False).returncode

    ro = {"HARNESS_READ_ONLY": "1", "HARNESS_PROTECTED": "[]"}
    assert guard(dt.READ_NAME, {"path": "docs/a.pdf", "pages": "1-2"}, **ro) == 0
    assert guard(dt.QUERY_NAME, {"sources": [{"path": "data/a.csv"}],
                                 "sql": "SELECT * FROM a WHERE x = '/etc/passwd'"}, **ro) == 0
    assert guard(dt.READ_NAME, {"path": ".env"}, **ro) == 2
    assert guard(dt.QUERY_NAME, {"sources": [{"path": "a.csv"}, {"path": ".env"}]}, **ro) == 2
    assert guard(dt.CHART_NAME, {"path": "a.png", "chart": "line"}, **ro) == 2
    assert guard(dt.CHART_NAME, {"path": "out/a.png", "chart": "line", "title": "x/y"},
                 HARNESS_PROTECTED="[]") == 0
    assert guard(dt.CHART_NAME, {"path": "inputs/plot.png", "chart": "line"},
                 HARNESS_PROTECTED='["inputs"]') == 2


# A custom agent built in a run's call holds the Documents tools its capabilities name, with a
# chart tool that may write only when it may change files.
def test_a_custom_agent_is_built_with_the_documents_tools_it_has(tmp_path):
    from harness.catalog import custom
    from harness.config import load_config
    from tests.security import test_custom_agent_sandbox as sandbox_test

    trial = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    _agent, _definition, _tools = sandbox_test._agent, sandbox_test._definition, sandbox_test._tools
    work, scratch = tmp_path / "work", tmp_path / "scratch"
    work.mkdir()
    scratch.mkdir()
    analyst = custom.create({"name": "Analyst", "capabilities": [
        "read_files", "edit_files", "read_documents", "query_data", "make_charts"]})
    got = _tools(_agent(trial, _definition(trial, analyst.id), analyst.id, work, scratch))
    assert {dt.READ_TOOL, dt.QUERY_TOOL, dt.CHART_TOOL} <= set(got)
    assert got[dt.CHART_TOOL]["can_write"] is True and got[dt.CHART_TOOL]["scratch"] == str(scratch)
    reader = custom.create({"name": "Reader", "capabilities": ["read_files", "edit_files",
                                                               "query_data"]})
    got = _tools(_agent(trial, _definition(trial, reader.id), reader.id, work, scratch))
    assert dt.QUERY_TOOL in got and dt.READ_TOOL not in got and dt.CHART_TOOL not in got
