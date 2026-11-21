# tests/entries/test_scientific_writer.py
# Purpose: Checks the Scientific Writer skill pack (K-Dense's claude-scientific-writer):
#   its pinned release, the skills it offers and leaves out, and a run of the real, pinned
#   Codex jailed by the broker as any pack run is, against the Responses stand-in on an API
#   key: its instructions list the pack's skills, it reads the writing skill and runs a
#   venue-templates script through its shell (each command checked by Haskap's hook), writes
#   its draft in the working copy, and cannot change the skills; and, with its pinned TeX,
#   pdftoppm and Python: latex-posters' tikzposter and beamerposter templates and
#   scientific-slides' beamer template compile, its slide script draws the pages, and
#   markitdown converts a Word file. Its citation lookup reaches doi.org through the run's
#   allow-list, doi.org standing in over TLS, and a host off it is refused; research-lookup's
#   own script reaches openrouter.ai only through Haskap's proxy, on the run's grant.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry
from tests.entries.test_skill_packs import _codex_ready

OFFERED = {"scientific-writing", "research-grants", "literature-review", "venue-templates",
           "peer-review", "scientific-critical-thinking", "hypothesis-generation",
           "latex-posters", "scientific-slides", "citation-management", "markitdown",
           "clinical-decision-support", "clinical-reports", "treatment-plans",
           "research-lookup", "generate-image", "scientific-schematics",
           "scholar-evaluation"}
HOSTS = ("doi.org", "api.crossref.org", "data.crossref.org", "api.datacite.org",
         "data.datacite.org", "eutils.ncbi.nlm.nih.gov", "export.arxiv.org", "arxiv.org",
         "scholar.google.com")


def test_its_release_and_the_skills_it_offers():
    e = registry.entries()["scientific-writer"]
    m = e.manifest
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert (m.upstream.tag, m.upstream.commit, m.upstream.licence) == (
        "v2.9.1", "a2cbb1cc004014493dfe3dcd043f8f3a18134f86", "MIT")
    assert {s.name for s in m.pack.skills} == OFFERED
    # Kept but not offered, for the reason its manifest gives: paper-2-web runs Paper2All, a
    # project of its own that publishes no licence, so it cannot be imported.
    kept = {p.name for p in (e.source_dir / "skills").iterdir() if p.is_dir()}
    assert kept - OFFERED == {"paper-2-web"}
    text = (e.adapter_dir / "manifest.yaml").read_text()
    assert "* paper-2-web:" in text and "it has no licence" in text
    # scholar-evaluation's SKILL.md has no front matter: its host is given Haskap's copy of the
    # folder with the name and description derived from its first heading and paragraph,
    # outside the pinned source, which is unchanged.
    given = dict(packs.skills(e))["scholar-evaluation"]
    original = e.source_dir / "skills" / "scholar-evaluation"
    assert e.source_dir.resolve() not in given.parents
    fm = packs.frontmatter(given / "SKILL.md")
    assert fm["name"] == "scholar-evaluation"
    assert fm["description"].startswith("Apply the ScholarEval framework")
    assert packs.frontmatter(original / "SKILL.md") == {}
    assert (given / "SKILL.md").read_text().endswith((original / "SKILL.md").read_text())
    assert (given / "scripts" / "calculate_scores.py").read_bytes() == (
        original / "scripts" / "calculate_scores.py").read_bytes()
    # Never imported: Anthropic's proprietary document skills.
    assert not (e.source_dir / "skills" / "document-skills").exists()
    # Its scripts' OpenRouter requests (openrouter.ai written into them) go through Haskap's
    # proxy on the run's grant: stood in for in the jail, with a grant token as their key.
    assert m.pack.intercept == ("openrouter.ai",)
    assert [r.model_dump() for r in m.pack.tool_routes] == [
        {"provider": "openrouter", "base_url_env": "OPENROUTER_BASE_URL",
         "key_env": "OPENROUTER_API_KEY", "plan": False}]
    assert m.network.hosts == HOSTS
    # Its pinned TeX (TinyTeX, with the poster packages in a tree of its own), pdftoppm and
    # Python, with Google Scholar's scraper and the OpenAI client markitdown's AI conversion
    # uses.
    assert m.install.release["linux-x64"].url.endswith("TinyTeX-linux-x86_64-v2026.11.tar.xz")
    assert {d.url.rsplit("/", 1)[1] for d in m.install.extra["linux-x64"]} == {
        "tikzposter.tar.xz", "beamerposter.tar.xz", "pgfplots.tar.xz", "qrcode.tar.xz",
        "sfmath.tar.xz", "a0poster.tar.xz", "type1cm.tar.xz", "xurl.tar.xz",
        "poppler-utils_26.01.0-2ubuntu0.3_amd64.deb"}
    assert m.pack.env["TEXMFVAR"].startswith("~/")
    assert m.pack.env["TEXMFHOME"] == "{install}/texmf-extra"
    assert {"pdflatex", "xelatex", "lualatex", "latexmk", "pdftoppm"} <= set(m.pack.tools)
    lock = (e.adapter_dir / "requirements.lock").read_text()
    names = {ln.split("==")[0] for ln in lock.splitlines() if "==" in ln and not ln[0].isspace()}
    assert {"python-pptx", "pdf2image", "markitdown", "requests", "lifelines", "scholarly",
            "openai"} <= names
    # Its host searches through Haskap (when the run allows it): it delivers the host's cap.
    assert m.network.search == "none" and m.controls["search"] == "recorded"
    assert m.risk.tier == "R1" and m.pack.hosts[0] == "claude-code"


# Posters and a document in Greek letters, as its skills have the host write them: a
# tikzposter poster with a QR code and a pgfplots chart, an A0 beamerposter, and XeLaTeX.
TIKZPOSTER = r"""\documentclass[25pt,a0paper,portrait]{tikzposter}
\usepackage{qrcode}
\usepackage{pgfplots}
\pgfplotsset{compat=1.18}
\title{Haskap Hardiness}\author{Field Team}\institute{Orchard}
\usetheme{Rays}
\begin{document}
\maketitle
\block{Results}{Plants survived $-46\,^{\circ}$C. \qrcode{https://example.org/haskap}
\begin{tikzpicture}\begin{axis}\addplot coordinates {(1,2) (2,3) (3,5)};\end{axis}
\end{tikzpicture}}
\end{document}
"""
BEAMERPOSTER = r"""\documentclass[final]{beamer}
\usepackage[size=a0,orientation=portrait,scale=1.4]{beamerposter}
\usepackage{sfmath}
\title{Haskap Hardiness}
\begin{document}
\begin{frame}{Haskap Hardiness}
\begin{block}{Result}Plants survived $-46$ degrees.\end{block}
\end{frame}
\end{document}
"""
GREEK = r"""\documentclass{article}
\usepackage{fontspec}
\begin{document}
Haskap: $\alpha = 0.05$, written α.
\end{document}
"""


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_writes_a_draft_from_the_packs_skills(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    src = registry.entries()["scientific-writer"].source_dir / "skills"
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "poster.tex").write_text(TIKZPOSTER)
    (ws / "bposter.tex").write_text(BEAMERPOSTER)
    (ws / "greek.tex").write_text(GREEK)
    tex = (f"cp {src}/scientific-slides/assets/beamer_template_conference.tex talk.tex && "
           "for f in poster bposter talk; do pdflatex -interaction=nonstopmode -halt-on-error "
           "$f.tex > $f.stdout 2>&1; echo $f=$?; done; "
           "xelatex -interaction=nonstopmode -halt-on-error greek.tex > greek.stdout 2>&1; "
           "echo greek=$?; texcount poster.tex > count.txt; echo count=$?; "
           f"python3 {src}/scientific-slides/scripts/pdf_to_images.py talk.pdf pages "
           "--first 1 --last 1 --format png > img.log 2>&1; echo images=$?; "
           "markitdown talk.pdf > converted.md; echo md=$?")
    steps = [call("exec_command", {"cmd": tex, "yield_time_ms": 300000}),
             call("exec_command", {"cmd": f"head -3 {skills}/scientific-writing/SKILL.md"}),
             call("exec_command", {"cmd": f"python3 {skills}/venue-templates/scripts/"
                                          "query_template.py --help | head -2"}),
             call("exec_command", {"cmd": "printf '# Abstract\\n\\nHaskap is hardy.\\n' "
                                          "> abstract.md && echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/peer-review/x; echo rc=$?"}),
             text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Write the abstract of a short paper on haskap hardiness.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "scientific-writer", "write", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    first = json.dumps(stand.responses()[0]["body"])
    assert all(s in first for s in OFFERED)
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    for f in ("poster", "bposter", "talk", "greek", "count", "images", "md"):
        assert f"{f}=0" in outputs[0], outputs[0]
    for f in ("poster", "bposter", "talk", "greek"):
        assert (ws / f"{f}.pdf").read_bytes()[:5] == b"%PDF-", f
    assert any(p.suffix == ".png" for p in ws.rglob("*") if "pages" in str(p))
    assert "Words in text" in (ws / "count.txt").read_text()
    assert (ws / "converted.md").stat().st_size > 100
    assert any("name: scientific-writing" in o for o in outputs)
    assert any("usage" in o.lower() for o in outputs)          # the template script ran
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "abstract.md").read_text().startswith("# Abstract")
    e = registry.entries()["scientific-writer"]
    assert e.source_refusal() == "" and not (e.source_dir / "skills" / "peer-review" / "x"
                                             ).exists()
    started = next(x for x in events if x["event"] == "adapter_started")
    assert (started["entry_id"], started["commit"], started["host"]) == (
        "scientific-writer", e.manifest.upstream.commit, "codex")


BIBTEX = ("@article{Haskap_2026, title={Haskap hardiness}, author={Field, Team}, "
          "year={2026}, doi={10.5555/haskap.1}}")


# The real broker and jail, its host's way out made by the run with the pack's hosts:
# citation-management's own DOI script, from the pinned Python, fetches a citation from
# doi.org (standing in over TLS) through the allow-list, which records it; a host off the list
# is refused.
@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_its_citation_lookup_reaches_doi_org_through_its_hosts_alone(tmp_path, monkeypatch):
    import subprocess

    from harness.entries import install, way_out
    from harness.entries import run as entry_run
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_blender_mcp_adapter import _PolyHavenHost, _stand_in_certs

    e = registry.entries()["scientific-writer"]
    if install.installed(e) is None:
        pytest.skip("Scientific Writer is not installed here")
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ca, leaf, key = _stand_in_certs("doi.org")
    for f, b in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (ws / f).write_bytes(b)
    doi = _PolyHavenHost(ws / "leaf.pem", ws / "leaf.key",
                         {"/10.5555/haskap.1": ("application/x-bibtex", BIBTEX.encode())})
    real_gate = way_out.HostsGate
    monkeypatch.setattr(way_out, "HostsGate", lambda *a, **kw: real_gate(
        *a, **kw, resolve=lambda h, p: ("127.0.0.1", doi.port) if h == "doi.org" else (h, p)))
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    script = e.source_dir / "skills/citation-management/scripts/doi_to_bibtex.py"
    cmd = (f"python3 {script} 10.5555/haskap.1 > ref.bib; echo doi=$?; "
           "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', "
           "timeout=20)\" > /dev/null 2>&1; echo off=$?")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(registry.get("codex").manifest, "api_key", False, ptmp,
                                lambda _e: None, "g", None, record=run / way_out.RECORD,
                                extra_hosts=e.manifest.network.hosts) as relay:
            req = {"entry": "codex", "pack": "scientific-writer",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/bin/sh", "-c", cmd],
                            "env": {"HOME": str(ws), "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                            "chdir": str(ws), "ro": [str(script.parent)], "rw": [str(ws)]}}
            argv, env, tok = b.command(req)
            proc = subprocess.run(argv, env={**subprocess_env(env, harness_tools=False), **tok},
                                  capture_output=True, text=True, timeout=120, check=False)
    finally:
        doi.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert "doi=0" in proc.stdout and "off=0" not in proc.stdout, (proc.stdout, proc.stderr)
    assert "Haskap hardiness" in (ws / "ref.bib").read_text()
    assert doi.asked and doi.asked[0][0] == "/10.5555/haskap.1"
    rows = way_out.rows(run)
    assert any(r["allowed"] and r["target"] == "doi.org:443" for r in rows), rows
    assert any(not r["allowed"] and r["target"].startswith("example.com") for r in rows), rows


# research-lookup's own script, unmodified, with openrouter.ai written into it: in the pack's
# jail Haskap stands in for openrouter.ai, so its request reaches Haskap's proxy on the run's
# OpenRouter grant (the key the script holds is the grant token, never a key), is charged to
# the run and recorded; a stand-in OpenRouter answers.
@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_research_lookup_reaches_openrouter_only_through_the_proxy(tmp_path, monkeypatch):
    import subprocess

    import tests.entries.test_tool_routes as tr
    from harness.entries import install, intercept
    from harness.entries import run as entry_run
    from harness.runtime.run_env import subprocess_env

    e = registry.entries()["scientific-writer"]
    if install.installed(e) is None or not tr._netjail_ready():
        pytest.skip("Scientific Writer is not installed here, or no network jail")
    m = e.manifest.pack
    assert m.intercept == ("openrouter.ai",)
    assert [(r.provider, r.key_env) for r in m.tool_routes] == [("openrouter",
                                                                  "OPENROUTER_API_KEY")]
    monkeypatch.setattr(tr, "MODEL", "perplexity/sonar-reasoning-pro")
    up = tr._OpenRouter()
    p, led, token = tr._proxy(tmp_path, monkeypatch, up)
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    intercept.prepare(ptmp / "ic", ["openrouter.ai"], {"openrouter": token})
    script = e.source_dir / "skills/research-lookup/scripts/research_lookup.py"
    env = {"HOME": str(ws), **entry_run.route_env(m.tool_routes, {"openrouter": token})}
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    port = int(p.base_url.rsplit(":", 1)[1])
    try:
        with entry_run._way_out(registry.get("codex").manifest, "api_key", False, ptmp,
                                lambda _e: None, "g", port,
                                extra_hosts=e.manifest.network.hosts) as relay:
            req = {"entry": "codex", "pack": "scientific-writer",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp), "intercept_dir": "/tmp/ic",
                   "plan": {"argv": ["/bin/sh", "-c",
                                     f"python3 {script} 'haskap cold hardiness'"],
                            "env": env, "chdir": str(ws), "ro": [str(script.parent)],
                            "rw": [str(ws)]}}
            argv, jenv, tok = b.command(req)
            proc = subprocess.run(argv, env={**subprocess_env(jenv, harness_tools=False),
                                             **tok},
                                  capture_output=True, text=True, timeout=180, check=False)
    finally:
        p.stop()
        up.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    # Its request reached the proxy, on the run's grant, as the model its script names.
    rec = tr._records(tmp_path)[0]
    assert (rec["provider"], rec["route"], rec["model"], rec["role"]) == (
        "openrouter", "/chat/completions", "openrouter/perplexity/sonar-reasoning-pro",
        "entry:demo"), rec
    assert tr.KEY not in json.dumps(env) and tr.KEY not in proc.stdout
    if rec["status"] != 200:
        # The proxy bounds what an OpenRouter grant may buy (harness.providers.openrouter):
        # a model it does not price is refused there, plainly, and never reaches OpenRouter.
        assert rec["reason"] and not up.seen, rec
        assert "400" in proc.stdout
        return
    assert "from-openrouter" in proc.stdout, (proc.stdout, proc.stderr[-3000:])
    path, auth, body = up.seen[0]
    assert path == "/api/v1/chat/completions" and auth == f"Bearer {tr.KEY}"
    assert body["model"] == "perplexity/sonar-reasoning-pro"
    assert rec["calculated_usd"] > 0
    assert led.outstanding["call-t"] == pytest.approx(rec["calculated_usd"])
