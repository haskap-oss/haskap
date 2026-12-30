# tests/entries/test_docling_skill.py
# Purpose: Docling's agent mode (its skill and its MCP server): its commands, its Python and its
#   MCP server are the pinned Docling on its pinned models, a models folder of the run's own takes
#   further ones, and the person's KServe key is not given to it.
# Used by: pytest. The jailed tests are skipped where Docling, Codex or the sandbox is missing.

from __future__ import annotations

import importlib.util
import json

import pytest

from harness.entries import manifest, packs, registry
from tests.support import pack_run

ID = "docling"
PAGE = "<h1>Harbour</h1><table><tr><th>Ship</th><th>Crew</th></tr><tr><td>Alba</td><td>12</td></tr></table>"
SCAN = """from PIL import Image, ImageDraw, ImageFont
im = Image.new("RGB", (1240, 700), "white")
ImageDraw.Draw(im).text((90, 200), "The harbour opens at seven", fill="black",
                        font=ImageFont.load_default(size=64))
im.save("scan.pdf", resolution=150)
"""
# Speaks to the MCP server as a host does: starts it, lists its tools, converts and edits.
ASK = """import asyncio, json, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    server = StdioServerParameters(command=sys.executable, args=[sys.argv[1]], env={
        **__import__("os").environ, "DOCLING_MCP_CONVERSION_MODE": "local"})
    async with stdio_client(server) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print("TOOLS", json.dumps(sorted(t.name for t in (await s.list_tools()).tools)))
        got = await s.call_tool("convert_document_into_docling_document", {"source": sys.argv[2]})
        print("CONVERTED", " ".join(got.content[0].text.split()))
        key = json.loads(got.content[0].text)["document_key"]
        got = await s.call_tool("export_docling_document_to_markdown", {"document_key": key})
        print("MARKDOWN", " ".join(got.content[0].text.split()))
        got = await s.call_tool("save_docling_document", {"document_key": key})
        print("SAVED", " ".join(got.content[0].text.split()))

asyncio.run(main())
"""


def test_it_gives_its_skill_and_its_mcp_server():
    e = registry.get(ID)
    m = e.manifest
    assert packs.problems(e) == []
    assert [s.name for s in m.pack.skills] == ["docling"]
    assert (e.source_dir / m.pack.skills[0].path / "references/cli.md").is_file()
    point = next(p for p in m.entry_points if p.id == "agent")
    assert manifest.on_host(m, point) and not manifest.on_host(m, m.entry_points[0])
    # Its own conversions call no model and write nothing in the working copy, as before.
    assert not manifest.calls_model(m, m.entry_points[0])
    assert manifest.workspace_of(m, m.entry_points[0]) == "ro"
    # Its key to the person's KServe server stays with its own conversions.
    assert m.pack.accounts_apart == ("kserve-ocr", "docling-serve")


def test_the_runs_models_folder_links_the_pinned_ones(tmp_path):
    e = registry.get(ID)
    spec = importlib.util.spec_from_file_location(
        "haskap_docling_tool", e.adapter_dir / "shim/haskap_docling_tool.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    pinned = tmp_path / "inst/models/RapidOcr/a.onnx"
    pinned.parent.mkdir(parents=True)
    pinned.write_text("pinned")
    home = tmp_path / "home"
    here = tool.models(tmp_path / "inst", home)
    (here / "RapidOcr/b.onnx").write_text("fetched")
    assert tool.models(tmp_path / "inst", home) == here
    assert (here / "RapidOcr/a.onnx").read_text() == "pinned"
    assert (here / "RapidOcr/b.onnx").read_text() == "fetched"
    assert not (pinned.parent / "b.onnx").exists()


@pytest.mark.skipif(not pack_run.ready(ID), reason="Docling, Codex or bubblewrap is missing")
def test_jailed_its_commands_python_and_mcp_server_read_documents(tmp_path, monkeypatch):
    e = registry.get(ID)
    said, _ws, outcome, _checker = pack_run.commands(
        tmp_path, monkeypatch, ID, "agent",
        ["docling page.html --to md --output out 2>&1 | tail -3; cat out/page.md",
         ("python scan.py && docling scan.pdf --ocr-engine tesseract --output out 2>&1 | tail -3; "
         "cat out/scan.md"),
         ("python -c \"from docling.document_converter import DocumentConverter as D; "
         "print(D().convert('scan.pdf').document.export_to_markdown())\" 2>&1 | tail -4"),
         (f"python ask.py {e.adapter_dir}/shim/haskap_docling_mcp.py scan.pdf 2>&1 | "
         "grep -E '^(TOOLS|CONVERTED|MARKDOWN|SAVED|.*Error)'"),
         "docling-tools models --help 2>&1 | head -30; env | grep -c KSERVE_OCR"],
        files={"page.html": PAGE, "scan.py": SCAN, "ask.py": ASK})
    assert "# Harbour" in said[0] and "| Alba" in said[0], (outcome, said)
    assert "harbour opens at seven" in said[1].lower(), said[1]
    assert "harbour opens at seven" in said[2].lower(), said[2]
    tools = json.loads(said[3].split("TOOLS ", 1)[1].splitlines()[0])
    assert tools == sorted(e.manifest.pack.mcp["docling"].tools)
    assert "harbour opens at seven" in said[3].split("MARKDOWN", 1)[1].lower(), said[3]
    assert ".cache/docling/mcp" in said[3].split("SAVED", 1)[1], said[3]
    assert "download" in said[4] and said[4].strip().endswith("0"), said[4]
