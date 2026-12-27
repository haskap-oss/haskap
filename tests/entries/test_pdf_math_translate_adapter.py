# tests/entries/test_pdf_math_translate_adapter.py
# Purpose: Runs the real, pinned PDFMathTranslate through its adapter in its own bubblewrap
#   jail on a one-page PDF made here, against a scripted OpenAI-compatible model reached
#   only through Haskap's relay with the run's grant token: it finds the page's text with
#   its pinned layout model (offline), has the model translate each block, and writes the
#   translated and bilingual PDFs (kind pdf) into its outputs folder's translated/ folder,
#   leaving the workspace as it was. Also checks its manifest, that its upstream copy is the
#   pinned commit unchanged, how the task's languages are read, which PDFs it is given, and
#   its pinned layout model and fonts (install.data). Its Argos Translate translator
#   (service: argos): its locked layer, its pinned package index and every pair's package
#   (install.optional_data), where they are laid for argostranslate, and a real offline
#   English-to-German translation in its jail with the pinned en-de package.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox; the Argos one also where its en-de package was never fetched (it is
#   fetched the first time a run asks for it: install.fetch_optional).

from __future__ import annotations

import json
import re
import shutil
import sys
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
from tests.support.sources import assert_source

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
    task.write_text(task_text, encoding="utf-8")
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

def test_its_manifest_and_upstream_copy(monkeypatch):
    e = registry.entries()["pdf-math-translate"]
    assert_source(e)
    m = e.manifest
    assert m.upstream.licence == "AGPL-3.0-only" and m.upstream.tag == "v1.9.11"
    assert m.network.search == "none" and m.controls["search"] == "blocked"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro" and set(m.network.hosts) == {
        "translate.google.com", "www.bing.com", "api.deepl.com", "api-free.deepl.com",
        "api.cognitive.microsofttranslator.com", "api.translator.azure.cn",
        "tmt.tencentcloudapi.com", "api.siliconflow.cn", "api-inference.modelscope.cn"}
    assert {"deepl", "azure-translator", "tencent-tmt"} <= set(m.accounts)
    assert m.models.protocol == "openai-chat"
    assert [(o.name, o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("translated", "pdf", "translated/*-mono.pdf"),
        ("bilingual", "pdf", "translated/*-dual.pdf")]
    # (It runs on Linux and macOS: on one of them, the connection is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    # Its web interface (gradio, gradio_pdf: its --interactive mode, the app entry point) is
    # locked too; no torch, no Argos models.
    lock = (e.adapter_dir / m.install.lockfile).read_text(encoding="utf-8")
    assert "\ngradio==" in lock and "\ngradio-pdf==" in lock
    assert "\ntorch" not in lock and "\nargostranslate" not in lock
    assert "\nbabeldoc==0.2.33 \\" in lock and "\npymupdf==1.25.2 \\" in lock


def test_its_assets_are_pinned_data_files_of_its_installation():
    data = registry.entries()["pdf-math-translate"].manifest.install.data
    # Each by an exact revision, its sha256 and size, into assets/ (fetched when installed).
    index = f"{pmt.ASSETS}/{pmt.ARGOS_INDEX}/index.json"
    for d in data:
        assert len(d.sha256) == 64 and d.unpack == "file"
        if d.to == index:
            continue
        assert "/resolve/main/" not in d.url and d.url.startswith("https://huggingface.co/")
        assert d.size > 1_000_000
    landed = {d.to for d in data}
    assert landed == {f"{pmt.ASSETS}/{n}" for n in (pmt.LAYOUT, *pmt.FONTS.values())} | {index}
    # Its own language table (pdf2zh/high_level.py) picks the same fonts.
    assert pmt.font_for("zh") == "SourceHanSerifCN-Regular.ttf"
    assert pmt.font_for("zh-TW") == "SourceHanSerifTW-Regular.ttf"
    assert pmt.font_for("ja") == "SourceHanSerifJP-Regular.ttf"
    assert pmt.font_for("ko") == "SourceHanSerifKR-Regular.ttf"
    assert pmt.font_for("fr") == "GoNotoKurrent-Regular.ttf"
    upstream = (registry.entries()["pdf-math-translate"].source_dir / "pdf2zh"
                / "high_level.py").read_text(encoding="utf-8")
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


# Its other translators (service:) and its own options (pdf2zh:), from the task.
def test_its_service_and_options_come_from_the_task(tmp_path):
    import importlib.util
    from types import SimpleNamespace

    import pytest

    spec = importlib.util.spec_from_file_location(
        "haskap_test_pdf2zh_runner", registry.get("pdf-math-translate").adapter_dir / "runner.py")
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    task = tmp_path / "task.md"
    text = "into French\nservice: google\npdf2zh: --pages 1-3 --babeldoc\n"
    task.write_text(text, encoding="utf-8")
    ctx = SimpleNamespace(inputs={"task": task})
    assert r.task_service(ctx, text, "gpt-x") == ("google", ["--pages", "1-3", "--babeldoc"])
    task.write_text("into French\n", encoding="utf-8")
    assert r.task_service(ctx, "into French\n", "gpt-x") == ("openai:gpt-x", [])
    for bad in ("service: yandex\n", "pdf2zh: --service ollama\n"):
        task.write_text("into French\n" + bad, encoding="utf-8")
        with pytest.raises(ValueError):
            r.task_service(ctx, "into French\n" + bad, "gpt-x")
    # A "--prompt <file>" is made absolute against the working copy (pdf2zh runs from the
    # scratch, so a relative path would miss it), in either form; a path outside is refused.
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    assert r.resolve_prompt(["--prompt", "sub/p.txt", "--pages", "1"], ws) == [
        "--prompt", str(ws / "sub" / "p.txt"), "--pages", "1"]
    assert r.resolve_prompt(["--prompt=p.txt"], ws) == [f"--prompt={ws / 'p.txt'}"]
    with pytest.raises(ValueError, match="in the working copy"):
        r.resolve_prompt(["--prompt", "../secret.txt"], ws)


# Its own page (pdf2zh -i, its Gradio GUI) served in its jail for the person to open while
# the run lasts, its pinned fonts in its font cache by their own names.
@pytest.mark.skipif(_installed() is None, reason="PDFMathTranslate is not installed here")
def test_its_own_page_is_served_in_its_jail_until_stopped(tmp_path):
    from tests.entries.test_run_entry import _bwrap_works
    from tests.support import preview_run

    if not _bwrap_works():
        pytest.skip("no sandbox here")
    with preview_run.serving("pdf-math-translate", "app", tmp_path, "", 7860) as page:
        assert page.ports == [7860], page.ports
        got = page.get(7860, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"gradio" in got.lower()
    fonts = tmp_path / "scratch" / ".cache" / "babeldoc" / "fonts"
    assert (fonts / "GoNotoKurrent-Regular.ttf").exists()
    assert (fonts / "SourceHanSerifJP-Regular.ttf").exists()


# ------------------------------------------------------------------ Argos Translate

# The languages Argos's pinned index pairs with English, both ways.
ARGOS_ENGLISH = ("ar", "az", "bg", "bn", "ca", "cs", "da", "de", "el", "eo", "es", "et", "eu",
                 "fa", "fi", "fr", "ga", "gl", "he", "hi", "hu", "id", "it", "ja", "ko", "ky",
                 "lt", "lv", "ms", "nb", "nl", "pb", "pl", "pt", "ro", "ru", "sk", "sl", "sq",
                 "sv", "th", "tl", "tr", "uk", "ur", "vi", "zh", "zt")


# Its translators on the person's accounts: each is given that account's variables by the
# names pdf2zh reads (its translator.py) and no other's, and a model of its own only where it
# takes one; one that is a model as its OpenAI one is says what to choose as the run's.
def test_a_translator_gets_its_own_accounts_variables_alone(monkeypatch):
    from types import SimpleNamespace

    from harness.entries import accounts

    e = registry.entries()["pdf-math-translate"]
    source = (e.source_dir / "pdf2zh" / "translator.py").read_text(encoding="utf-8")
    names = set(re.findall(r'^    name = "([^"]+)"', source, re.MULTILINE)) - {"base"}
    assert names == {*pmt.SERVICES, *pmt.MODEL_SERVICES}
    for service, variables in pmt.SERVICE_ENV.items():
        assert all(f'"{n}"' in source for n in variables), service
        need, _name = pmt.ACCOUNT_SERVICES[service]
        fields = {f.env for a in e.manifest.accounts for f in accounts.ACCOUNTS[a].fields}
        assert {need, *variables.values()} <= fields, service
    ctx = SimpleNamespace(entry=e, inputs={})
    monkeypatch.setattr(accounts, "_read", lambda: {
        "deeplx": {"DEEPLX_URL": "http://localhost:1188/translate"},
        "anythingllm": {"ANYTHINGLLM_URL": "http://localhost:3001/api/v1/workspace/t/chat",
                        "ANYTHINGLLM_API_KEY": "any-1"},
        "siliconflow": {"SILICONFLOW_API_KEY": "sil-1"}})
    assert pmt._service_env(ctx, "deeplx") == {"DEEPLX_ENDPOINT": "http://localhost:1188/translate"}
    assert pmt._service_env(ctx, "anythingllm") == {
        "AnythingLLM_URL": "http://localhost:3001/api/v1/workspace/t/chat", "AnythingLLM_APIKEY": "any-1"}
    assert pmt._service_env(ctx, "silicon") == {"SILICON_API_KEY": "sil-1"}
    assert len(pmt._connected_env(ctx)) == 4
    with pytest.raises(ValueError, match="your Dify account"):
        pmt._service_env(ctx, "dify")
    # The way out reaches those servers, at the ports their addresses name.
    assert entry_run.account_services(e.manifest) == {"127.0.0.1": (1188, 3001)}

    def service(line: str) -> str:
        return pmt.task_service(ctx, f"into French\nservice: {line}\n", "gpt-x")[0]

    assert service("silicon:Qwen/Qwen2.5-72B-Instruct") == "silicon:Qwen/Qwen2.5-72B-Instruct"
    assert service("QWEN-MT") == "qwen-mt" and service("qwen-mt:qwen-mt-plus") == "qwen-mt:qwen-mt-plus"
    for line, why in (("gemini", "a Gemini model"), ("ollama", "your local model"),
                      ("google:x", "takes no model"), ("silicon:", "takes no model")):
        with pytest.raises(ValueError, match=why):
            service(line)


# Its translators that ask a server of the person's, in its jail: DeepLX, AnythingLLM and Dify
# at an address on this computer (one stand-in answers as each does), each asked with its own
# key, the run's model never.
@pytest.mark.skipif(not _ready(), reason="not installed here, or no sandbox")
@pytest.mark.parametrize("service", ["deeplx", "anythingllm", "dify"])
def test_it_translates_on_the_persons_own_server(tmp_path, monkeypatch, service):
    from harness.entries import accounts

    asked: list[tuple] = []

    class Server(BaseHTTPRequestHandler):
        # Answers a translator's request as its server does.
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.path, self.headers.get("Authorization"), body))
            out = json.dumps({"data": TRANSLATION, "textResponse": TRANSLATION,
                              "answer": TRANSLATION}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    at = f"http://localhost:{srv.server_address[1]}/ask"
    monkeypatch.setattr(accounts, "_read", lambda: {
        "deeplx": {"DEEPLX_URL": at, "DEEPLX_ACCESS_TOKEN": "dx-1"},
        "anythingllm": {"ANYTHINGLLM_URL": at, "ANYTHINGLLM_API_KEY": "any-1"},
        "dify": {"DIFY_API_URL": at, "DIFY_API_KEY": "dify-1"}})
    try:
        outcome, seen = scenario(tmp_path, f"Translate this into French.\nservice: {service}\n")
    finally:
        srv.shutdown()
        srv.server_close()
    assert outcome.status == "completed", outcome
    assert asked and seen == []
    path, sign, body = asked[0]
    assert (path, sign) == {"deeplx": ("/ask?token=dx-1", None), "anythingllm": ("/ask", "Bearer any-1"),
                            "dify": ("/ask", "Bearer dify-1")}[service]
    assert "haskap berry" in json.dumps(body)


# Its Qwen-MT translator asks Alibaba's host by name; in its jail that name is Haskap's proxy,
# with the run's grant, and its translation options go with the text.
@pytest.mark.skipif(not _ready(), reason="not installed here, or no sandbox")
def test_its_qwen_mt_translator_goes_through_haskaps_proxy(tmp_path):
    outcome, seen = scenario(tmp_path, "Translate this into French.\nservice: qwen-mt\n")
    assert outcome.status == "completed", outcome
    assert seen and all(r["path"].endswith("/chat/completions") for r in seen)
    assert seen[0]["body"]["model"] == "qwen-mt-turbo"
    assert seen[0]["body"]["translation_options"]["target_lang"] == "French"
    assert not seen[0]["auth"].endswith("None")


# Its Argos translator (service: argos): argostranslate locked as a layer (PyTorch's CPU build
# for Stanza), its package index pinned at a commit, and every pair that index lists a set of
# its own, fetched only when a run asks for it: the package from Argos's own host and the
# MiniSBD model for its source language, each by sha256 and size.
def test_its_argos_translator_is_locked_and_every_pair_pinned():
    import re

    e = registry.entries()["pdf-math-translate"]
    m = e.manifest.install
    layer = m.environments["argos"]
    assert layer.layered and not layer.platforms
    lock = (e.adapter_dir / layer.lockfile).read_text(encoding="utf-8")
    assert lock.startswith("argostranslate==1.11.0 \\")
    for name in ("stanza", "ctranslate2", "sentencepiece", "minisbd", "spacy", "sacremoses"):
        assert f"\n{name}==" in lock, name
    assert "download-r2.pytorch.org/whl/cpu/torch-" in lock and "nvidia" not in lock
    main = (e.adapter_dir / m.lockfile).read_text(encoding="utf-8")
    assert "\nnumpy==" in main and "\nnumpy==" not in lock
    index = next(d for d in m.data if d.to == f"{pmt.ASSETS}/{pmt.ARGOS_INDEX}/index.json")
    assert re.fullmatch(r"https://raw\.githubusercontent\.com/argosopentech/argospm-index/"
                        r"[0-9a-f]{40}/index\.json", index.url)
    sets = {n[len(pmt.ARGOS_SET):]: d for n, d in m.optional_data.items()
            if n.startswith(pmt.ARGOS_SET)}
    assert len(sets) == 100
    for code in ARGOS_ENGLISH:
        assert f"en_{code}" in sets and f"{code}_en" in sets, code
    assert {"pt_es", "es_pt", "en_sw", "sw_en"} <= set(sets)
    for pair, d in sets.items():
        package, sbd = d.files
        assert package.url.startswith(f"https://argos-net.com/v1/translate-{pair}-")
        assert package.to == f"translate-{pair}.argosmodel"
        assert sbd.url.startswith(
            "https://github.com/LibreTranslate/MiniSBD/releases/download/v0.0.1/")
        assert sbd.to == "minisbd/" + sbd.url.rsplit("/", 1)[1]
        assert all(len(f.sha256) == 64 and f.size > 100_000 for f in d.files)
    # Its own choice of MiniSBD model for a source language (sbd.py MiniSBDSentencizer).
    assert sets["zt_en"].files[1].to == "minisbd/zh-hant.onnx"
    assert sets["az_en"].files[1].to == "minisbd/tr.onnx"
    assert sets["sw_en"].files[1].to == "minisbd/en.onnx"
    # Installed, its pinned index lists exactly these pairs, each from the same address.
    where = _installed()
    if where is not None:
        listed = json.loads((where / index.to).read_text(encoding="utf-8"))
        assert {f"{p['from_code']}_{p['to_code']}": p["links"][0] for p in listed} == {
            pair: d.files[0].url for pair, d in sets.items()}


# argostranslate's package index is the pinned one (a file: address); a pair's package and its
# MiniSBD model are linked where argostranslate looks before downloading; a pair Argos has no
# package for is refused, naming the pairs it has.
def test_argos_finds_its_pinned_package_where_it_looks(tmp_path):
    from types import SimpleNamespace

    e = registry.entries()["pdf-math-translate"]
    held = tmp_path / "set"
    (held / "minisbd").mkdir(parents=True)
    (held / "translate-en_de.argosmodel").write_bytes(b"PK")
    (held / "minisbd" / "en.onnx").write_bytes(b"onnx")
    ctx = SimpleNamespace(entry=e, install_dir=tmp_path / "inst")
    env = pmt.argos_env(ctx, [held], tmp_path / "cache", tmp_path / "data")
    assert env == {"ARGOS_PACKAGE_INDEX": (tmp_path / "inst" / "assets" / "argos").as_uri() + "/",
                   "ARGOS_CHUNK_TYPE": "MINISBD", "XDG_DATA_HOME": str(tmp_path / "data")}
    down = tmp_path / "cache" / "argos-translate" / "downloads" / "translate-en_de.argosmodel"
    sbd = tmp_path / "data" / "argos-translate" / "minisbd" / "en.onnx"
    if sys.platform == "win32":
        # Copies there (a link needs Developer Mode), made again when one is not the file.
        assert not down.is_symlink() and down.read_bytes() == b"PK"
        down.write_bytes(b"P")
        pmt.argos_env(ctx, [held], tmp_path / "cache", tmp_path / "data")
        assert down.read_bytes() == b"PK"
    else:
        assert down.is_symlink() and down.resolve() == held / "translate-en_de.argosmodel"
        assert sbd.is_symlink()
    assert sbd.read_bytes() == b"onnx"
    with pytest.raises(ValueError, match="no package from en to xx.*en to de"):
        pmt.argos_set(ctx, "en", "xx")
    task = tmp_path / "task.md"
    task.write_text("into German\nservice: argos\n", encoding="utf-8")
    assert pmt.task_service(SimpleNamespace(inputs={"task": task}), task.read_text(encoding="utf-8"),
                            "m") == ("argos", [])


def _argos_ready() -> bool:
    e = registry.entries().get("pdf-math-translate")
    return _ready() and install.optional_ready(e, "argos-en_de") is not None


# A real offline translation in its jail (no network there): English into German with its
# pinned Argos package (fetched before: the data store's argos-en_de), MiniSBD splitting the
# sentences; no model request at all.
@pytest.mark.skipif(not _argos_ready(), reason="PDFMathTranslate or its Argos en-de package "
                    "is not here, or no sandbox")
def test_its_argos_translator_runs_offline_in_its_jail(tmp_path):
    import subprocess

    outcome, seen = scenario(tmp_path, "Translate this paper into German.\nservice: argos\n")
    assert outcome.status == "completed", outcome
    assert seen == []
    out = tmp_path / "out" / "translated"
    for name in ("notes-mono.pdf", "notes-dual.pdf"):
        assert (out / name).read_bytes()[:5] == b"%PDF-", name
    # argostranslate installed the pinned package into its data folder in the scratch, from
    # the link in its downloads cache.
    packages = tmp_path / "scratch" / "data" / "argos-translate" / "packages"
    assert [p.name for p in packages.iterdir()] == ["translate-en_de-1_3"]
    # The translated page reads in German.
    python = install.venv_python(_installed() / "venv")
    read = "import sys, pymupdf; print(pymupdf.open(sys.argv[1])[0].get_text())"
    text = subprocess.run([str(python), "-I", "-c", read, str(out / "notes-mono.pdf")],
                          capture_output=True, text=True, check=True).stdout
    assert "Die Haskap-Beere" in text and "reift" in text, text


# ------------------------------------------------------------------ its HTTP API

# Returns: The raw HTTP answer to ``request`` (bytes of a whole request) sent to loopback
#   ``port`` in the jail through its preview bridge (in ``where``), as Haskap's previews send it.
def _through_bridge(where: Path, port: int, request: bytes) -> bytes:
    from tests.support import preview_run

    s = preview_run.bridge_socket(where)
    s.settimeout(60)
    s.sendall(f"{port}\n".encode() + request)
    got = b""
    try:
        while chunk := s.recv(65536):
            got += chunk
    except OSError:
        pass
    s.close()
    return got


# Its HTTP API's entry point: its Flask app and Celery worker (its backend extra, in the lock),
# their queue Celery's file-system transport in the run's scratch, its translations kept.
def test_its_api_serves_its_flask_app_with_its_worker_on_a_queue_of_its_own(tmp_path):

    e = registry.get("pdf-math-translate")
    point = next(p for p in e.manifest.entry_points if p.id == "api")
    assert point.outputs[0].glob == "translations/*.pdf"
    lock = (e.adapter_dir / e.manifest.install.lockfile).read_text(encoding="utf-8")
    for name in ("flask", "celery", "redis", "kombu", "mcp"):
        assert f"\n{name}==" in lock, name
    shim = (e.adapter_dir / "shim" / "haskap_pdf2zh_api.py").read_text(encoding="utf-8")
    assert '"--celery", "worker"' in shim and '"--flask"' in shim
    assert pmt.API_PORT == 11008


# Its HTTP API in its real jail, as its docs use it (docs/APIS.md): a PDF posted to
# /v1/translate with its languages and translator (Argos Translate, offline, with its pinned
# en-de package), its worker translating it from the queue, its progress followed until
# SUCCESS, and its translated and bilingual copies downloaded through the preview bridge; both
# kept in its outputs when it is stopped.
@pytest.mark.skipif(not _argos_ready(), reason="PDFMathTranslate or its Argos en-de package "
                    "is not here, or no sandbox")
def test_its_api_translates_a_posted_pdf_in_its_jail(tmp_path):
    import time

    from tests.support import preview_run

    with preview_run.serving("pdf-math-translate", "api", tmp_path, "argos: en-de\n",
                             pmt.API_PORT) as api:
        assert api.ports == [pmt.API_PORT], api.ports
        boundary = "haskapboundary"
        data = json.dumps({"lang_in": "en", "lang_out": "de", "service": "argos",
                           "thread": 1})
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"notes.pdf\"\r\nContent-Type: application/pdf\r\n\r\n").encode() \
            + tiny_pdf() + (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
                            f"name=\"data\"\r\n\r\n{data}\r\n--{boundary}--\r\n").encode()
        got = _through_bridge(api.where, pmt.API_PORT, (
            f"POST /v1/translate HTTP/1.1\r\nHost: localhost:{pmt.API_PORT}\r\n"
            f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body)
        assert got.startswith(b"HTTP/1.1 200"), got[:500]
        task = json.loads(got.split(b"\r\n\r\n", 1)[1])["id"]
        state = ""
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            raw = api.get(pmt.API_PORT, f"/v1/translate/{task}")
            state = json.loads(raw.split(b"\r\n\r\n", 1)[1]).get("state", "")
            if state in ("SUCCESS", "FAILURE"):
                break
            time.sleep(2)
        assert state == "SUCCESS", state
        for kind in ("mono", "dual"):
            raw = api.get(pmt.API_PORT, f"/v1/translate/{task}/{kind}")
            assert raw.startswith(b"HTTP/1.1 200"), raw[:300]
            assert raw.split(b"\r\n\r\n", 1)[1][:5] == b"%PDF-", kind
        # Kept in its outputs as soon as it is done.
        kept = tmp_path / "out" / "translations"
        deadline = time.monotonic() + 30
        while len(list(kept.glob("*.pdf"))) < 2 and time.monotonic() < deadline:
            time.sleep(0.5)
    assert api.outcome is not None and api.outcome.status == "stopped", api.outcome
    assert sorted(p.name for p in kept.iterdir()) == [f"{task}-dual.pdf", f"{task}-mono.pdf"]
    # Its queue and results were the run's own, in its scratch.
    assert list((tmp_path / "scratch" / "celery" / "results").glob("celery-task-meta-*"))
