# tests/entries/test_ppt_master_pack.py
# Purpose: Checks the ppt-master entry ("Make a slide deck"): a skill pack that brings its own
#   Python environment. Its manifest and pinned source (unchanged, MIT, its controls its
#   hosts'); its scripts' packages as hash-locked wheels on Haskap's Python 3.12, its network
#   features (narration, pictures, page fetching, web editor) in; its environment's bin first on its host's
#   PATH (pack.python, which only a pack with its own Python environment may name), on Windows
#   answering to python3 (an installation without its python3.exe is installed again); its brief;
#   and, where it is installed, the pinned Codex in the real jail against a stand-in model:
#   ppt-master's own integrity check, project, SVG checker and exporter make a deck, which is a
#   `deck` result Haskap's preview draws.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py ppt-master
#   claude-code/<model> make-deck.

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, manifest, packs, registry
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("ppt-master")
    assert e is not None, "ppt-master is not listed in adapters/index.yaml"
    return e


def _doc(**over) -> dict:
    doc = _entry().manifest.model_dump(by_alias=True, exclude_none=True)
    doc.update(over)
    return doc


def test_ppt_master_is_a_sound_pack_on_claude_code_or_codex():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Make a slide deck"
    assert m.upstream.repo == "https://github.com/hugohe3/ppt-master"
    assert m.upstream.commit == "ce92fb43e4ade9c701f4c869e286f13fce743c72"
    assert m.upstream.tag == "v6.9.0" and m.upstream.licence == "MIT"
    for f in ("LICENSE", "skills/ppt-master/LICENSE"):
        assert "Hugo He" in (e.source_dir / f).read_text(encoding="utf-8")
    assert_source(e)
    assert packs.problems(e) == []
    for host in m.pack.hosts:
        assert m.controls == registry.get(host).manifest.controls
    # Its skill runs its scripts (R1); with the person's own picture and voice accounts it uses
    # keys and services billed outside Haskap's spending limit, so the pack is R2.
    assert m.risk.tier == "R2" and m.pack.tier == "R1" and m.network.models == "proxy-only"
    assert m.pack.python == "venv" and m.pack.tools == {} and m.pack.mcp == {}
    outputs = {o.name: (o.kind, o.glob) for o in m.entry_points[0].outputs}
    assert outputs == {"change": ("files", ""), "deck": ("deck", "deck.pptx")}


def test_its_environment_is_hash_locked_with_its_converters_and_its_network_features():
    e = _entry()
    assert (e.manifest.install.method, e.manifest.install.python) == ("pip-venv", "3.12")
    text = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8").replace("\\\n", " ")
    reqs = [r for r in text.splitlines() if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    names = {r.split("==")[0] for r in reqs}
    assert {"python-pptx", "skia-pathops", "uharfbuzz", "pyyaml", "pillow"} <= names
    # Its PDF and notebook converters (PyMuPDF 1.x: 2.x brings a local layout model).
    assert {"pymupdf", "nbconvert"} <= names
    assert next(r for r in reqs if r.startswith("pymupdf==")).startswith("pymupdf==1.")
    # Its narration, picture backends, page fetching and web editor are in.
    assert {"edge-tts", "google-genai", "requests", "curl-cffi", "flask"} <= names
    for left_out in ("pymupdf-layout", "onnxruntime"):
        assert left_out not in names, left_out
    m = e.manifest
    assert m.network.web == "public" and m.network.images and m.sandbox.preview


def test_its_pdf_converter_runs_offline(tmp_path):
    import subprocess

    from harness.entries import install

    inst = install.installed(_entry())
    if inst is None:
        pytest.skip("ppt-master is not installed here")
    python = install.venv_python(inst / "venv")
    pdf = tmp_path / "notes.pdf"
    make = ("import fitz, sys; d = fitz.open(); p = d.new_page(); "
            "p.insert_text((72, 72), 'Haskap berries ripen in early summer.'); "
            "d.save(sys.argv[1])")
    subprocess.run([str(python), "-I", "-c", make, str(pdf)], check=True, timeout=60)
    script = _entry().source_dir / "skills/ppt-master/scripts/source_to_md/pdf_to_md.py"
    proc = subprocess.run([str(python), "-B", str(script), str(pdf)], cwd=tmp_path,
                          capture_output=True, text=True, timeout=120, check=False,
                          env={"PATH": os.pathsep.join([str(python.parent), "/usr/bin", "/bin"]),
                               "HOME": str(tmp_path), **_windows_env()})
    assert proc.returncode == 0, proc.stderr[-1500:]
    made = [p for p in tmp_path.rglob("*.md")]
    assert made and "Haskap berries" in made[0].read_text(encoding="utf-8"), (made, proc.stdout[-500:])


@pytest.mark.parametrize("change,error", [
    ({"python": "../venv"}, "pack.python"),
    ({"python": "/venv"}, "pack.python"),
])
def test_pack_python_must_be_inside_the_installation(change, error):
    with pytest.raises(ValueError, match=error):
        manifest.EntryManifest.model_validate(_doc(pack=dict(_doc()["pack"], **change)))


def test_only_a_pack_with_its_own_python_environment_may_name_one():
    install_doc = dict(_doc()["install"], method="none")
    for k in ("lockfile", "python", "source_use"):
        install_doc.pop(k, None)
    with pytest.raises(ValueError, match="pack.python"):
        manifest.EntryManifest.model_validate(_doc(install=install_doc))


# Returns: What a Windows program needs of its environment (SystemRoot, for Winsock and the
#   system's DLLs), with UTF-8 output as a Linux C.UTF-8 locale gives; {} elsewhere.
def _windows_env() -> dict:
    if sys.platform != "win32":
        return {}
    from harness.runtime import run_env

    return {**{k: os.environ[k] for k in run_env.WINDOWS_SYSTEM_ENV if k in os.environ},
            "PYTHONUTF8": "1"}


# Its environment's interpreter, as packs.tools looks for it (bin/python3; Scripts\python.exe).
def _venv_python(inst: Path) -> Path:
    return install.venv_bin(inst / "venv") / ("python.exe" if sys.platform == "win32"
                                              else "python3")


def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    _venv_python(inst).parent.mkdir(parents=True)
    _venv_python(inst).write_bytes(b"")
    interp = tmp_path / "interp"
    (interp / "bin").mkdir(parents=True)
    (inst / "venv" / "pyvenv.cfg").write_text(f"home = {interp / 'bin'}\n", encoding="utf-8")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="reads web pages itself through a Linux network namespace: on a Mac "
                           "it runs in this Mac's Linux VM, and natively is refused")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="checks bubblewrap's binds; on Windows its jail grants the same "
                           "folders, which the jailed Codex test below runs in")
def test_the_broker_puts_its_python_first_with_its_interpreter_and_skill(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    ws, ptmp = tmp_path / "run" / "ws", tmp_path / "ptmp"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ptmp / "relay.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "codex", "pack": "ppt-master",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    cmd, env, _tok = b.command(req)
    pairs = list(zip(cmd, cmd[1:], cmd[2:], strict=False))
    real = str(inst.resolve())
    assert ("--ro-bind", real, real) in pairs
    interp = str((tmp_path / "interp").resolve())
    assert ("--ro-bind", interp, interp) in pairs
    src = str(_entry().source_dir.resolve())
    assert ("--ro-bind", src, src) in pairs
    assert env["PATH"].split(":")[0] == f"{real}/venv/bin"
    # A host run without the pack gets none of it.
    _cmd, bare, _tok = b.command({**req, "pack": ""})
    assert f"{real}/venv/bin" not in bare["PATH"]


# On Windows an installation an earlier Haskap made without its environment's python3.exe
# (the name its skills' commands run Python by) is not installed as pinned, so installing it
# again makes it as this Haskap does; with it, it is. Elsewhere its own python3 is not looked
# for.
def test_its_installation_without_python3_is_not_installed_on_windows(tmp_path, monkeypatch):
    import json

    e = _entry()
    dest = tmp_path / "entries" / "ppt-master" / "pin"
    monkeypatch.setattr(install, "install_dir", lambda entry: dest)
    monkeypatch.setattr(install, "_installs_in", lambda entry: dest.parent)
    _venv_python(dest).parent.mkdir(parents=True)
    _venv_python(dest).write_bytes(b"")
    (dest / install.MARKER).write_text(json.dumps(install._marker(e)), encoding="utf-8")
    if sys.platform == "win32":
        assert install.own_installed(e) is None
        (install.venv_bin(dest / "venv") / "python3.exe").write_bytes(b"")
    assert install.own_installed(e) == dest


def test_a_missing_environment_is_refused(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    _venv_python(inst).unlink()
    with pytest.raises(ValueError, match="Python environment"):
        packs.tools(_entry())


def test_the_brief_says_ask_at_its_stops_its_pictures_and_where_the_deck_goes(tmp_path,
                                                                             monkeypatch):
    _installed(tmp_path, monkeypatch)
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text and "{source}" not in text
    assert "No network" not in text and "Nobody is there" not in text
    for said in ("mcp__haskap-ask__ask_person", "BLOCKING", "chat branch", "OPENAI_BASE_URL", "Open live preview",
                 f"{_entry().source_dir.as_posix()}/skills/ppt-master",
                 f"-o {(tmp_path / 'out').as_posix()}/deck.pptx", "do not install anything"):
        assert said in text, said


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(_entry()) is not None and toolchains.codex() is not None
            and _bwrap_works())


# Haskap's check, standing in: allows everything, keeping what it was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


SLIDE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" width="1280" '
         'height="720"><rect x="0" y="0" width="1280" height="720" fill="#102040"/>'
         '<rect x="80" y="420" width="400" height="12" fill="#FF8800"/>'
         '<text x="80" y="360" font-family="Arial" font-size="72" font-weight="bold" '
         'fill="#FFFFFF">Haskap berries</text></svg>')


# The real broker and jail, the pinned Codex against the Responses stand-in, which runs what
# the brief and the Quick route say: the skill's integrity check, its project, one slide, its
# final check and its exporter, with `python3` the pack's own.
@pytest.mark.skipif(not _ready(), reason="Codex, ppt-master or bubblewrap is missing")
def test_codex_jailed_makes_a_deck_with_ppt_masters_own_scripts(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.support.standin_responses import Responses, call, text

    out, ws = tmp_path / "out", tmp_path / "ws"
    ws.mkdir()
    (ws / "slide.svg").write_text(SLIDE, encoding="utf-8")
    sd = f"{_entry().source_dir.as_posix()}/skills/ppt-master"
    build = (f'S="{sd}"; command -v python3; python3 "$S/scripts/attribution_guard.py" '
             f'&& echo guard-ok; python3 "$S/scripts/project_manager.py" init demo '
             f'--quick-generate >/dev/null; P=$(ls -d projects/demo_*); cp slide.svg '
             f'"$P/svg_output/01_cover.svg"; python3 "$S/scripts/svg_quality_checker.py" "$P" '
             f'--quick-generate --canonical-authoring --stage final --json >/dev/null; '
             f'python3 "$S/scripts/svg_to_pptx.py" "$P" --quick-generate --no-notes '
             f'-o {out}/deck.pptx >/dev/null; echo "rc=$?"')
    if sys.platform == "win32":
        # Codex's shell there is Windows PowerShell; python3 is the pack's own python3.exe.
        build = (f"$S='{sd}'; (Get-Command python3).Source; "
                 'python3 "$S/scripts/attribution_guard.py"; '
                 "if ($LASTEXITCODE -eq 0) { echo guard-ok }; "
                 'python3 "$S/scripts/project_manager.py" init demo --quick-generate | Out-Null; '
                 "$P = (Get-ChildItem -Directory projects/demo_*)[0].FullName; "
                 'Copy-Item slide.svg "$P/svg_output/01_cover.svg"; '
                 'python3 "$S/scripts/svg_quality_checker.py" "$P" --quick-generate '
                 "--canonical-authoring --stage final --json | Out-Null; "
                 'python3 "$S/scripts/svg_to_pptx.py" "$P" --quick-generate --no-notes '
                 f"-o '{out}/deck.pptx' | Out-Null; echo \"rc=$LASTEXITCODE\"")
    # (Up to half an hour there: a Windows jail's programs start slower.)
    wait = 1800000 if sys.platform == "win32" else 120000
    steps = [call("exec_command", {"cmd": build, "yield_time_ms": wait}),
             text("Done: one slide, deck.pptx.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make a one-slide deck titled Haskap berries.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32"
                                 else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "ppt-master", "make-deck", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert stand.responses(), outcome
    first = stand.responses()[0]["body"]
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = str(results[-1].get("output")) if results else ""
    assert outcome.status == "completed", (outcome, said[-2000:])
    inst = str(install.installed(_entry()).resolve())
    py3 = (install.venv_bin(Path(inst) / "venv") / "python3.exe" if sys.platform == "win32"
           else f"{inst}/venv/bin/python3")
    assert str(py3) in said and "guard-ok" in said and "rc=0" in said, said[-2000:]
    assert "Quick" in str(first) and "/ppt-master/SKILL.md" in str(first)
    deck = out / "deck.pptx"
    assert artifacts.check_file("deck", deck) == ""
    assert {o.name: o.kind for o in outcome.outputs}.get("deck") == "deck"
    from harness.documents import deck_preview

    got = deck_preview.handle({"path": str(deck), "out": str(tmp_path / "prev")})
    assert got["ok"] and got["slides"][0]["text"] == "Haskap berries"
    assert any("svg_to_pptx.py" in c for c in Checker.asked)
    assert_source(_entry(), "the jail wrote into the pinned source")


# Its Gemini and OpenRouter picture backends reach Haskap's routes on the run's grants (their
# own base-URL and key variables); the keys of its picture and voice services' accounts the
# person connected are written for the run only into its ~/.ppt-master/.env (0600, in the
# run's scratch) and removed when the run ends, never into its environment.
def test_its_picture_backends_and_accounts_are_wired(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.entries import accounts
    from harness.entries import run as entry_run

    m = _entry().manifest
    assert [(r.provider, r.base_url_env, r.key_env) for r in m.pack.tool_routes] == [
        ("gemini", "GEMINI_BASE_URL", "GEMINI_API_KEY"),
        ("openrouter", "OPENROUTER_BASE_URL", "OPENROUTER_API_KEY"),
        ("glm", "ZHIPU_BASE_URL", "ZHIPU_API_KEY"), ("qwen", "QWEN_BASE_URL", "QWEN_API_KEY"),
        ("qwen", "QWEN_TTS_BASE_URL", "DASHSCOPE_API_KEY"),
        ("qwen", "COSYVOICE_TTS_BASE_URL", "COSYVOICE_API_KEY")]
    assert m.network.gemini and m.pack.accounts_env == ".ppt-master/.env"
    assert {"fal", "bfl", "ideogram", "stability", "replicate", "tencent", "volcengine",
            "elevenlabs"} <= set(m.accounts)
    env = entry_run.route_env(m.pack.tool_routes, {"gemini": "hx-g", "openrouter": "hx-o"})
    assert env["GEMINI_API_KEY"] == "hx-g" and env["OPENROUTER_API_KEY"] == "hx-o"
    scratch = tmp_path / "scratch"
    plan = SimpleNamespace(env={"HOME": str(scratch / "home")})
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    assert entry_run._write_accounts_env(m, plan, scratch) is None
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BFL_API_KEY": "bfl-standin",
                                                         "FAL_KEY": "fal-standin"})
    got = entry_run._write_accounts_env(m, plan, scratch)
    assert got == scratch / "home" / ".ppt-master" / ".env"
    assert got.read_text(encoding="utf-8") == "BFL_API_KEY=bfl-standin\nFAL_KEY=fal-standin\n"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert got.stat().st_mode & 0o777 == 0o600
    outside = SimpleNamespace(env={"HOME": str(tmp_path / "elsewhere")})
    with pytest.raises(entry_run.EntryRefused, match="outside the run's own folder"):
        entry_run._write_accounts_env(m, outside, scratch)
