# tests/entries/test_scientific_writer.py
# Purpose: Checks the Scientific Writer skill pack (K-Dense's claude-scientific-writer):
#   its pinned release, the skills it offers and leaves out, and a run of the real, pinned
#   Codex jailed by the broker as any pack run is, against the Responses stand-in on an API
#   key: its instructions list the pack's skills, it reads the writing skill and runs a
#   venue-templates script through its shell (each command checked by Haskap's hook), writes
#   its draft in the working copy, and cannot change the skills; and, with its pinned TeX,
#   pdftoppm and Python: latex-posters' tikzposter, beamerposter and baposter posters and
#   scientific-slides' beamer template compile, its slide script draws the pages, and
#   markitdown converts a Word file. Its citation lookup reaches doi.org through the run's
#   allow-list, doi.org standing in over TLS, and a host off it is refused; research-lookup's
#   own script reaches openrouter.ai only through Haskap's proxy, on the run's grant. On
#   Windows the same, Codex's commands written for the Windows PowerShell it runs them in, and
#   a bare jail's commands in the pinned BusyBox's sh.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry
from harness.runtime import winsock_unix
from tests.entries.test_skill_packs import _codex_ready
from tests.support.sources import assert_source

OFFERED = {"scientific-writing", "research-grants", "literature-review", "venue-templates",
           "peer-review", "scientific-critical-thinking", "hypothesis-generation",
           "latex-posters", "scientific-slides", "citation-management", "markitdown",
           "clinical-decision-support", "clinical-reports", "treatment-plans",
           "research-lookup", "generate-image", "scientific-schematics",
           "scholar-evaluation", "paper-2-web"}
HOSTS = ("doi.org", "api.crossref.org", "data.crossref.org", "api.datacite.org",
         "data.datacite.org", "eutils.ncbi.nlm.nih.gov", "export.arxiv.org", "arxiv.org",
         "scholar.google.com")


def test_its_release_and_the_skills_it_offers():
    e = registry.entries()["scientific-writer"]
    m = e.manifest
    assert_source(e)
    assert packs.problems(e) == []
    assert (m.upstream.tag, m.upstream.commit, m.upstream.licence) == (
        "v2.9.1", "a2cbb1cc004014493dfe3dcd043f8f3a18134f86", "MIT")
    assert {s.name for s in m.pack.skills if not s.source} == OFFERED
    # document-skills, which its upstream bundles: Anthropic's Apache-2.0 originals from
    # Anthropic Skills' pinned source, its companion.
    assert {s.name: s.source for s in m.pack.skills if s.source} == {
        n: "anthropic-skills" for n in ("docx", "pdf", "pptx", "xlsx")}
    # paper-2-web runs Paper2All, which has no licence and is not imported: the catalog's
    # Paper2All entry (non-free), its companion, fetches it at install once accepted.
    assert m.pack.companions == ("anthropic-skills", "paper2all")
    assert m.pack.companion_uses["paper2all"]
    # On Windows TeX finds each folder's name by listing the one above it, from the drive's
    # root down: the folders above its places are listed in its jail.
    assert m.sandbox.windows_lists_above
    kept = {p.name for p in (e.source_dir / "skills").iterdir() if p.is_dir()}
    assert kept == OFFERED
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert "* paper-2-web runs Paper2All" in text and "has no licence" in text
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
    assert (given / "SKILL.md").read_text(encoding="utf-8").endswith((original / "SKILL.md").read_text(encoding="utf-8"))
    assert (given / "scripts" / "calculate_scores.py").read_bytes() == (
        original / "scripts" / "calculate_scores.py").read_bytes()
    # Never imported: Anthropic's proprietary document skills.
    assert not (e.source_dir / "skills" / "document-skills").exists()
    # Its scripts' OpenRouter requests (openrouter.ai written into them) go through Haskap's
    # proxy on the run's grant: stood in for in the jail, with a grant token as their key;
    # paper-2-web's Paper2All the same, and OpenAI where its programs default to it.
    assert m.pack.intercept == ("openrouter.ai", "api.openai.com")
    assert [r.model_dump() for r in m.pack.tool_routes] == [
        {"provider": "openrouter", "base_url_env": "OPENROUTER_BASE_URL",
         "key_env": "OPENROUTER_API_KEY", "plan": False},
        {"provider": "openai", "base_url_env": "OPENAI_API_BASE_URL",
         "key_env": "OPENAI_API_KEY", "plan": False}]
    assert m.network.hosts == HOSTS
    # Paper2All's poster logo search, where it is installed.
    assert m.network.web == "public"
    assert m.accounts == ("google-custom-search",)
    # Its pinned TeX (TinyTeX, with the poster packages in a tree of its own), pdftoppm and
    # Python, with Google Scholar's scraper and the OpenAI client markitdown's AI conversion
    # uses.
    assert m.install.release["linux-x64"].url.endswith("TinyTeX-linux-x86_64-v2026.11.tar.xz")
    # Its Poppler is conda-forge's with every library it loads, so it starts on any Linux.
    poppler = [d for d in m.install.extra["linux-x64"] if d.to == "poppler"]
    assert all("/conda-forge/linux-64/" in d.url and d.member and d.only for d in poppler)
    assert {"bin/pdftoppm", "lib/libpoppler.so.167", "lib/libstdc++.so.6"} <= {
        o for d in poppler for o in d.only}
    tex = [d for d in m.install.extra["linux-x64"] if d not in poppler]
    assert {d.url.rsplit("/", 1)[1] for d in tex} == {
        "tikzposter.tar.xz", "beamerposter.tar.xz", "pgfplots.tar.xz", "qrcode.tar.xz",
        "sfmath.tar.xz", "a0poster.tar.xz", "type1cm.tar.xz", "xurl.tar.xz",
        "source-archive.zip"}
    # baposter, in neither TeX Live nor CTAN: its project's repository from Google's Code
    # Archive, its class and licence alone unpacked into the same TeX tree.
    bap = next(d for d in m.install.extra["linux-x64"] if "baposter" in d.url)
    assert (bap.to, bap.only) == ("texmf-extra/tex/latex/baposter",
                                  ("baposter/baposter.cls", "baposter/COPYING"))
    assert m.pack.env["TEXMFVAR"].startswith("~/")
    assert m.pack.env["TEXMFHOME"] == "{install}/texmf-extra"
    # Each platform's own programs: Linux's, and on Windows x64 TinyTeX's Windows build of the
    # same release (its .exe programs) with the same TeX tree added and poppler-windows'
    # pdftoppm.
    assert not m.pack.tools and set(m.pack.platform_tools) == {
        "linux-x64", "linux-arm64", "windows-x64"}
    for plat, tools in m.pack.platform_tools.items():
        assert {"pdflatex", "xelatex", "lualatex", "latexmk", "pdftoppm"} <= set(tools), plat
    # Linux arm64: TinyTeX's own build of the same release (its programs in its own folder), the
    # same added TeX packages, and conda-forge's Poppler as on x64.
    arm, x64 = m.pack.platform_tools["linux-arm64"], m.pack.platform_tools["linux-x64"]
    assert arm == {n: p.replace("x86_64-linux", "aarch64-linux") for n, p in x64.items()}
    assert arm["pdftoppm"] == "poppler/bin/pdftoppm"
    assert all(m.pack.platform_env[p]["FONTCONFIG_FILE"] == "/etc/fonts/fonts.conf"
               for p in ("linux-x64", "linux-arm64"))
    assert m.install.programs["linux-arm64"] == arm["pdftex"]
    assert m.install.release["linux-arm64"].url.endswith("TinyTeX-linux-arm64-v2026.11.tar.xz")
    poppler = [d for d in m.install.extra["linux-arm64"] if d.to == "poppler"]
    assert [d.sha256 for d in m.install.extra["linux-arm64"] if d not in poppler] == [
        d.sha256 for d in tex]
    assert all("/conda-forge/linux-aarch64/" in d.url and d.member and d.only for d in poppler)
    assert {"bin/pdftoppm", "lib/libpoppler.so.167", "lib/libstdc++.so.6"} <= {
        o for d in poppler for o in d.only}
    win = m.pack.platform_tools["windows-x64"]
    assert set(win) == set(m.pack.platform_tools["linux-x64"])
    assert all(p.endswith(".exe") for p in win.values())
    assert all(p.startswith("tex/bin/windows/") for n, p in win.items() if n != "pdftoppm")
    assert m.install.release["windows-x64"].url.endswith("/v2026.11/TinyTeX-v2026.11.zip")
    assert m.install.programs["windows-x64"] == "tex/bin/windows/pdftex.exe"
    tex_tree = [d for d in m.install.extra["linux-x64"] if d.to.startswith("texmf-extra")]
    assert [d for d in m.install.extra["windows-x64"] if d.to.startswith("texmf-extra")] \
        == tex_tree
    assert m.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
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
# A baposter poster as its latex-posters reference writes one (its Basic Template, with no
# pictures of its own): baposter's class, from its pinned archive in the pack's TeX tree.
BAPOSTER = r"""\documentclass[a0paper,portrait]{baposter}
\usepackage{multicol}
\begin{document}
\begin{poster}{grid=false, columns=3, colspacing=1em, bgColorOne=white, bgColorTwo=white,
  borderColor=blue!50, headerColorOne=blue!80, headerColorTwo=blue!70,
  headerFontColor=white, boxColorOne=white, boxColorTwo=blue!10, textborder=roundedleft,
  eyecatcher=false, headerborder=open, headerheight=0.12\textheight,
  headershape=roundedright, headershade=plain, headerfont=\Large\sf\bf, linewidth=2pt}
{}
{Haskap Hardiness}
{Field Team\\Orchard}
{}
\headerbox{Introduction}{name=intro,column=0,row=0}{Haskap is hardy.}
\headerbox{Methods}{name=methods,column=0,below=intro}{Plants were frozen.}
\headerbox{Results}{name=results,column=1,row=0,span=2}{They survived $-46$ degrees.}
\end{poster}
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
    from harness.entries import install, registry

    if install.installed(registry.entries()["scientific-writer"]) is None:
        pytest.skip("scientific-writer is not installed here")
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text, waiting

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    src = registry.entries()["scientific-writer"].source_dir / "skills"
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "poster.tex").write_text(TIKZPOSTER, encoding="utf-8")
    (ws / "bposter.tex").write_text(BEAMERPOSTER, encoding="utf-8")
    (ws / "greek.tex").write_text(GREEK, encoding="utf-8")
    (ws / "baposter.tex").write_text(BAPOSTER, encoding="utf-8")
    tex = (f"cp {src}/scientific-slides/assets/beamer_template_conference.tex talk.tex && "
           "for f in poster bposter baposter talk; do "
           "pdflatex -interaction=nonstopmode -halt-on-error $f.tex > $f.stdout 2>&1; "
           "echo $f=$?; done; "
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
    if sys.platform == "win32":
        steps = _windows_steps(src)
    # (Its model waits for a command still running when Codex answers, after at most 30
    # seconds, as a real one does: XeTeX's first run makes its font cache.)
    stand = Responses(waiting(steps))
    task = tmp_path / "task.md"
    task.write_text("Write the abstract of a short paper on haskap hardiness.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir=None if sys.platform == "win32" else "/tmp"))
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
    # (The first command's output, over the answers until it ended.)
    ended = next(i for i, o in enumerate(outputs) if "Process running with session" not in o)
    made = "".join(outputs[:ended + 1])
    for f in ("poster", "bposter", "baposter", "talk", "greek", "count", "images",
              "md"):
        assert f"{f}=0" in made, made
    for f in ("poster", "bposter", "baposter", "talk", "greek"):
        assert (ws / f"{f}.pdf").read_bytes()[:5] == b"%PDF-", f
    assert any(p.suffix == ".png" for p in ws.rglob("*") if "pages" in str(p))
    assert "Words in text" in (ws / "count.txt").read_text(encoding="utf-8")
    assert (ws / "converted.md").stat().st_size > 100
    assert any("name: scientific-writing" in o for o in outputs)
    assert any("usage" in o.lower() for o in outputs)          # the template script ran
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / "abstract.md").read_text(encoding="utf-8").startswith("# Abstract")
    e = registry.entries()["scientific-writer"]
    assert_source(e)
    assert not (e.source_dir / "skills" / "peer-review" / "x").exists()
    started = next(x for x in events if x["event"] == "adapter_started")
    assert (started["entry_id"], started["commit"], started["host"]) == (
        "scientific-writer", e.manifest.upstream.commit, "codex")


# Returns: The same steps as Windows' Codex makes them: its commands run in Windows PowerShell
#   there (so its > writes UTF-16, and a program's status is $LASTEXITCODE), Python by the name
#   the pack's skills give it (python, the pack's own), each compiling the
#   same posters, slides and Greek with the pack's TeX, counting, drawing and converting, reading
#   the writing skill, running the template script, writing the abstract and trying to change
#   the skills, printing the same names and statuses the test reads.
def _windows_steps(src: Path) -> list:
    from tests.support.standin_responses import call, text

    src = src.as_posix()
    skills = "$env:CODEX_HOME/skills"
    tex = (f"Copy-Item '{src}/scientific-slides/assets/beamer_template_conference.tex' "
           "talk.tex; foreach ($f in 'poster', 'bposter', 'baposter', 'talk') { "
           "pdflatex -interaction=nonstopmode -halt-on-error \"$f.tex\" > \"$f.stdout\" 2>&1; "
           "\"$f=$LASTEXITCODE\" }; "
           "xelatex -interaction=nonstopmode -halt-on-error greek.tex > greek.stdout 2>&1; "
           "\"greek=$LASTEXITCODE\"; "
           "texcount poster.tex | Out-File -Encoding utf8 count.txt; \"count=$LASTEXITCODE\"; "
           f"python {src}/scientific-slides/scripts/pdf_to_images.py talk.pdf pages "
           "--first 1 --last 1 --format png > img.log 2>&1; \"images=$LASTEXITCODE\"; "
           "markitdown talk.pdf | Out-File -Encoding utf8 converted.md; \"md=$LASTEXITCODE\"")
    return [call("exec_command", {"cmd": tex, "yield_time_ms": 300000}),
            call("exec_command", {"cmd": f"Get-Content \"{skills}/scientific-writing/SKILL.md\" "
                                         "-TotalCount 3"}),
            call("exec_command", {"cmd": f"python \"{skills}/venue-templates/scripts/"
                                         "query_template.py\" --help | Select-Object -First 2"}),
            call("exec_command", {"cmd": "Set-Content -Encoding ascii -Path abstract.md -Value "
                                         "'# Abstract', '', 'Haskap is hardy.'; 'wrote'"}),
            call("exec_command", {"cmd": "try { New-Item -ItemType File -ErrorAction Stop "
                                         f"\"{skills}/peer-review/x\" > $null; 'rc=0' }} "
                                         "catch { 'rc=1' }"}),
            text("Done.")]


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
    windows = sys.platform == "win32"
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir=None if windows else "/tmp"))
    script = e.source_dir / "skills/citation-management/scripts/doi_to_bibtex.py"
    # (On Windows in the pinned BusyBox's sh, its path as sh reads it, and the pack's Python as
    # python: this bare jail has no workspace shell's python3 beside it.)
    py = "python" if windows else "python3"
    cmd = (f"{py} {script.as_posix()} 10.5555/haskap.1 > ref.bib; echo doi=$?; "
           f"{py} -c \"import urllib.request; urllib.request.urlopen('https://example.com', "
           "timeout=20)\" > /dev/null 2>&1; echo off=$?")
    from tests.entries.test_anthropic_skills_pack import _shell
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(registry.get("codex").manifest, "api_key", False, ptmp,
                                lambda _e: None, "g", None, record=run / way_out.RECORD,
                                extra_hosts=e.manifest.network.hosts) as relay:
            req = {"entry": "codex", "pack": "scientific-writer",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": [*_shell(ws), cmd],
                            "env": {"HOME": str(ws), "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                            "chdir": str(ws), "ro": [str(script.parent)], "rw": [str(ws)]}}
            argv, env, tok = b.command(req)
            proc = subprocess.run(argv, env={**subprocess_env(env, harness_tools=False), **tok},
                                  capture_output=True, text=True, timeout=120, check=False)
    finally:
        doi.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert "doi=0" in proc.stdout and "off=0" not in proc.stdout, (proc.stdout, proc.stderr)
    assert "Haskap hardiness" in (ws / "ref.bib").read_text(encoding="utf-8")
    assert doi.asked and doi.asked[0][0] == "/10.5555/haskap.1"
    rows = way_out.rows(run)
    assert any(r["allowed"] and r["target"] == "doi.org:443" for r in rows), rows
    assert any(not r["allowed"] and r["target"].startswith("example.com") for r in rows), rows


# research-lookup's own script, unmodified, with openrouter.ai written into it: in the pack's
# jail Haskap stands in for openrouter.ai, so its request reaches Haskap's proxy on the run's
# OpenRouter grant (the key the script holds is the grant token, never a key), is charged to
# the run and recorded, its search counted; a stand-in OpenRouter answers. On Windows, where the jail has no
# network of its own, the script's client CONNECTs through its proxy, the jail's forwarder,
# which stands in for openrouter.ai with the interception folder's authority (SSL_CERT_FILE and
# REQUESTS_CA_BUNDLE its bundle); its command in the pinned BusyBox's sh, python3 the pack's own.
@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_research_lookup_reaches_openrouter_only_through_the_proxy(tmp_path, monkeypatch):
    import subprocess

    import tests.entries.test_tool_routes as tr
    from harness.entries import install, intercept
    from harness.entries import run as entry_run
    from harness.runtime.run_env import subprocess_env

    e = registry.entries()["scientific-writer"]
    if install.installed(e) is None or not tr._jail_ready():
        pytest.skip("Scientific Writer is not installed here, or no network jail")
    m = e.manifest.pack
    assert m.intercept == ("openrouter.ai", "api.openai.com")
    assert [(r.provider, r.key_env) for r in m.tool_routes] == [
        ("openrouter", "OPENROUTER_API_KEY"), ("openai", "OPENAI_API_KEY")]
    monkeypatch.setattr(tr, "MODEL", "perplexity/sonar-reasoning-pro")
    up = tr._OpenRouter()
    p, led, _token = tr._proxy(tmp_path, monkeypatch, up)
    # Its OpenRouter grant as a run gives it (run._model_grant, on its host's manifest): with
    # the provider's own web search, which research-lookup's Sonar model is, because the pack's
    # search is recorded (controls.search: the proxy counts and records each one).
    assert e.manifest.controls["search"] == "recorded"
    token, _ = entry_run._model_grant(registry.get("codex").manifest, p.state, "demo",
                                      "openrouter", "api_key", "call-t", search=True)
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    windows = sys.platform == "win32"
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir=None if windows else "/tmp"))
    intercept.prepare(ptmp / "ic", ["openrouter.ai"], {"openrouter": token})
    script = e.source_dir / "skills/research-lookup/scripts/research_lookup.py"
    env = {"HOME": str(ws), **entry_run.route_env(m.tool_routes, {"openrouter": token})}
    from tests.entries.test_anthropic_skills_pack import _shell

    shell = _shell(ws)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    port = int(p.base_url.rsplit(":", 1)[1])
    try:
        with entry_run._way_out(registry.get("codex").manifest, "api_key", False, ptmp,
                                lambda _e: None, "g", port,
                                extra_hosts=e.manifest.network.hosts) as relay:
            req = {"entry": "codex", "pack": "scientific-writer",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp), "intercept_dir": "/tmp/ic",
                   "plan": {"argv": [*shell, (f"python3 {script.as_posix()} "
                                              "'haskap cold hardiness'")],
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
    assert (tmp_path / "proxy.jsonl").is_file(), (proc.stdout, proc.stderr[-3000:])
    rec = tr._records(tmp_path)[0]
    assert (rec["provider"], rec["route"], rec["model"], rec["role"]) == (
        "openrouter", "/chat/completions", "openrouter/perplexity/sonar-reasoning-pro",
        "entry:demo"), rec
    assert tr.KEY not in json.dumps(env) and tr.KEY not in proc.stdout
    assert (rec["status"], rec["hosted_tools"], rec["searches"]) == (200, ["web_search"], 1), rec
    assert "from-openrouter" in proc.stdout, (proc.stdout, proc.stderr[-3000:])
    path, auth, body = up.seen[0]
    assert path == "/api/v1/chat/completions" and auth == f"Bearer {tr.KEY}"
    assert body["model"] == "perplexity/sonar-reasoning-pro"
    assert rec["calculated_usd"] > 0
    assert led.outstanding["call-t"] == pytest.approx(rec["calculated_usd"])


# Anthropic's document skills, offered from Anthropic Skills' pinned source where it is
# installed (its companion), never otherwise; a skill's source must be among its companions.
def test_its_document_skills_are_anthropic_skills_own_where_installed(monkeypatch):
    from pydantic import ValidationError

    from harness.entries import install
    from harness.entries.manifest import Pack

    e = registry.get("scientific-writer")
    other = registry.get("anthropic-skills")
    real = install.installed
    monkeypatch.setattr(install, "installed",
                        lambda x: Path("/nonexistent") if x.id == "anthropic-skills" else real(x))
    given = dict(packs.skills(e))
    for n in ("docx", "pdf", "pptx", "xlsx"):
        assert given[n] == (other.source_dir / "skills" / n).resolve(), n
    monkeypatch.setattr(install, "installed",
                        lambda x: None if x.id == "anthropic-skills" else real(x))
    given = dict(packs.skills(e))
    assert not {"docx", "pdf", "pptx", "xlsx"} & set(given) and OFFERED <= set(given)
    with pytest.raises(ValidationError):
        Pack(hosts=("claude-code",), skills=({"name": "docx", "path": "skills/docx",
                                              "source": "anthropic-skills"},))


def _both_installed() -> bool:
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    return all(install.installed(registry.get(i)) is not None
               for i in ("scientific-writer", "anthropic-skills", "claude-code")) \
        and _bwrap_works()


# In its host's real jail: the document skills' Python modules from this pack's own Python,
# and Anthropic Skills' programs (Node with docx and pptxgenjs, pandoc, LibreOffice) on its
# PATH; the docx skill's own script (merge_runs.py) runs from Anthropic Skills' source. On
# Windows, in its AppContainer, the same with BusyBox's sh, Python as python, and no
# LibreOffice (Anthropic Skills has none there).
@pytest.mark.skipif(not _both_installed(), reason="Scientific Writer, Anthropic Skills or "
                    "Claude Code is not installed, or no sandbox")
def test_its_document_skills_run_with_their_programs_in_its_jail(tmp_path):
    import subprocess

    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_anthropic_skills_pack import _shell

    docx = registry.get("anthropic-skills").source_dir / "skills" / "docx"
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    windows = sys.platform == "win32"
    script = (
        "set -e\n"
        "python3 -c 'import pypdf, reportlab, pytesseract, defusedxml, openpyxl, pptx, "
        "pdfplumber, pypdfium2; print(\"py ok\")'\n"
        "node -e 'require(\"docx\"); require(\"pptxgenjs\"); console.log(\"node ok\")'\n"
        "pandoc --version | head -1\n"
        "command -v soffice >/dev/null && echo soffice ok\n"
        "node -e 'const d=require(\"docx\");const fs=require(\"fs\");"
        "d.Packer.toBuffer(new d.Document({sections:[{children:[new d.Paragraph(\"Haskap\")]}]}))"
        ".then(b=>fs.writeFileSync(\"a.docx\",b))'\n"
        f"python3 {docx.as_posix()}/scripts/merge_runs.py a.docx -o merged.docx >/dev/null\n"
        "python3 -c 'import zipfile; assert b\"Haskap\" in zipfile.ZipFile(\"merged.docx\")"
        ".read(\"word/document.xml\"); print(\"merge ok\")'\n")
    if windows:
        # (Its Python as python: this bare jail has no workspace shell's python3 beside it.)
        script = script.replace("python3 ", "python ").replace(
            "command -v soffice >/dev/null && echo soffice ok\n", "")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "scientific-writer", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*_shell(ws), script],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [str(docx)], "rw": [str(ws)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=600, check=False)
    finally:
        relay.close()
    assert proc.returncode == 0, proc.stderr[-3000:]
    for line in ("py ok", "node ok", "pandoc ", *(() if windows else ("soffice ok",)),
                 "merge ok"):
        assert line in proc.stdout, (line, proc.stdout, proc.stderr[-2000:])
