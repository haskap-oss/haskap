# tests/entries/test_pdf_math_translate_adapter.py
# Purpose: Runs the real, pinned PDFMathTranslate through its adapter in its own bubblewrap
#   jail on a one-page PDF made here, against a scripted OpenAI-compatible model reached
#   only through Haskap's relay with the run's grant token: it finds the page's text with
#   its pinned layout model (offline), has the model translate each block, and writes the
#   translated and bilingual PDFs (kind pdf) into its outputs folder's translated/ folder,
#   leaving the workspace as it was. Also checks its manifest, that its upstream copy is the
#   pinned commit unchanged, how the task's languages are read, which PDFs it is given, and
#   its pinned layout model and fonts (install.data).
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters.pdf_math_translate_adapter import runner as pmt
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

LINES = ("The haskap berry is cold hardy.", "It ripens in early summer.")
TRANSLATION = "La baie de camerise est rustique."


# Returns: A valid one-page PDF (US Letter, Helvetica) showing ``lines``, with a correct
#   cross-reference table, made without any PDF library.
def tiny_pdf(lines=LINES) -> bytes:
    text = "".join(f"BT /F1 12 Tf 72 {720 - 24 * i} Td ({s}) Tj ET\n"
                   for i, s in enumerate(lines)).encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length %d >>\nstream\n" % len(text) + text + b"endstream"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    return bytes(out)


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    lock = threading.Lock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with ScriptedModel.lock:
            ScriptedModel.seen.append({"path": self.path,
                                       "auth": self.headers.get("Authorization"),
                                       "body": body})
            n = len(ScriptedModel.seen)
        out = json.dumps({
            "id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": TRANSLATION}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Runs the translate entry point on ``run_dir``/ws (one tiny PDF) with the scripted model.
# Returns: (its Outcome, the requests the scripted model saw).
def scenario(run_dir: Path, task_text: str = "Translate this paper into French.\n"):
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text(task_text)
    ws = run_dir / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "notes.pdf").write_bytes(tiny_pdf())
    try:
        outcome = entry_run.run_entry(
            "pdf-math-translate", "translate", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_and_upstream_copy():
    e = registry.entries()["pdf-math-translate"]
    assert e.source_refusal() == ""
    m = e.manifest
    assert m.upstream.licence == "AGPL-3.0-only" and m.upstream.tag == "v1.9.11"
    assert m.network.search == "none" and m.controls["search_cap"] == "blocked"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro" and not m.network.hosts
    assert m.models.protocol == "openai-chat"
    assert [(o.name, o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("translated", "pdf", "translated/*-mono.pdf"),
        ("bilingual", "pdf", "translated/*-dual.pdf")]
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    # Its web interface (gradio) is left out: only its --interactive mode imports it.
    lock = (e.adapter_dir / m.install.lockfile).read_text()
    assert "\ngradio" not in lock and "\ntorch" not in lock and "\nargostranslate" not in lock
    assert "\nbabeldoc==0.2.33 \\" in lock and "\npymupdf==1.25.2 \\" in lock
    assert "gradio" in (e.source_dir / "pdf2zh" / "gui.py").read_text()


def test_its_assets_are_pinned_data_files_of_its_installation():
    data = registry.entries()["pdf-math-translate"].manifest.install.data
    # Each by an exact revision, its sha256 and size, into assets/ (fetched when installed).
    for d in data:
        assert "/resolve/main/" not in d.url and d.url.startswith("https://huggingface.co/")
        assert len(d.sha256) == 64 and d.size > 1_000_000 and d.unpack == "file"
    landed = {d.to for d in data}
    assert landed == {f"{pmt.ASSETS}/{n}" for n in (pmt.LAYOUT, *pmt.FONTS.values())}
    # Its own language table (pdf2zh/high_level.py) picks the same fonts.
    assert pmt.font_for("zh") == "SourceHanSerifCN-Regular.ttf"
    assert pmt.font_for("zh-TW") == "SourceHanSerifTW-Regular.ttf"
    assert pmt.font_for("ja") == "SourceHanSerifJP-Regular.ttf"
    assert pmt.font_for("ko") == "SourceHanSerifKR-Regular.ttf"
    assert pmt.font_for("fr") == "GoNotoKurrent-Regular.ttf"
    upstream = (registry.entries()["pdf-math-translate"].source_dir / "pdf2zh"
                / "high_level.py").read_text()
    assert '"GoNotoKurrent-Regular.ttf"' in upstream and 'SourceHanSerif{region}' in upstream


# ------------------------------------------------------------------ what it is given

@pytest.mark.parametrize("text, pair", [
    ("Translate this paper into French.", ("en", "fr")),
    ("Please translate the PDF from German into Japanese", ("de", "ja")),
    ("Translate it to Traditional Chinese", ("en", "zh-tw")),
    ("from: es\nto: pt-br\n", ("es", "pt-br")),
    ("I want to translate this into Simplified Chinese", ("en", "zh")),
])
def test_the_task_names_its_languages(text, pair):
    assert pmt.language_pair(text) == pair


@pytest.mark.parametrize("text", ["Translate this PDF please.", "Translate into English."])
def test_a_task_without_a_target_or_from_and_into_the_same_is_refused(text):
    with pytest.raises(ValueError):
        pmt.language_pair(text)


def test_it_translates_the_pdfs_it_did_not_write(tmp_path):
    (tmp_path / "a.pdf").write_bytes(tiny_pdf())
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.PDF").write_bytes(tiny_pdf())
    (tmp_path / "translated").mkdir()
    (tmp_path / "translated" / "a-mono.pdf").write_bytes(tiny_pdf())
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "c.pdf").write_bytes(tiny_pdf())
    (tmp_path / "x-dual.pdf").write_bytes(tiny_pdf())
    assert [p.relative_to(tmp_path).as_posix() for p in pmt.pdfs_in(tmp_path)] == [
        "a.pdf", "sub/b.PDF"]
    (tmp_path / "sub" / "a.pdf").write_bytes(tiny_pdf())

    class Ctx:
        inputs: ClassVar[dict] = {}
        workspace = tmp_path

    with pytest.raises(ValueError, match="same name"):
        pmt.sources(Ctx())


# ------------------------------------------------------------------ the jailed run

def _installed():
    e = registry.entries().get("pdf-math-translate")
    return install.installed(e) if e is not None else None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    where = _installed()
    return (where is not None and _bwrap_works()
            and not any(pmt.asset_problem(where, n) for n in (pmt.LAYOUT, pmt.font_for("fr"))))


@pytest.mark.skipif(not _ready(), reason="PDFMathTranslate is not installed here, or no "
                    "sandbox")
def test_it_runs_jailed_and_writes_the_translated_pdfs(tmp_path):
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    out = tmp_path / "out" / "translated"
    for name in ("notes-mono.pdf", "notes-dual.pdf"):
        assert (out / name).read_bytes()[:5] == b"%PDF-", name
    assert sorted((o.name, o.kind, o.path.name) for o in outcome.outputs) == [
        ("bilingual", "pdf", "notes-dual.pdf"), ("translated", "pdf", "notes-mono.pdf")]
    # The bilingual copy has the original page and its translation.
    assert (out / "notes-dual.pdf").stat().st_size > (out / "notes-mono.pdf").stat().st_size
    # The workspace is only read: the original is unchanged and nothing was written there.
    assert (tmp_path / "ws" / "notes.pdf").read_bytes() == tiny_pdf()
    assert sorted(p.name for p in (tmp_path / "ws").iterdir()) == ["notes.pdf"]
    # Only its model, only through the relay, only with the grant token; each block of the
    # page's text was sent to be translated into French.
    assert seen and all(s["path"] == "/chat/completions" for s in seen)
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    assert {s["body"]["model"] for s in seen} == {"gpt-4.1-mini"}
    sent = json.dumps([s["body"]["messages"] for s in seen])
    assert all(line in sent for line in LINES) and " to fr." in sent


@pytest.mark.skipif(not _ready(), reason="PDFMathTranslate is not installed here, or no "
                    "sandbox")
def test_a_task_naming_no_language_is_refused_before_anything_starts(tmp_path):
    with pytest.raises(entry_run.EntryRefused, match="language to translate into"):
        scenario(tmp_path, "Translate this paper.\n")
