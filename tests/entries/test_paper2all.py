# tests/entries/test_paper2all.py
# Purpose: Checks the Paper2All entry (adapters/paper2all_adapter, non-free: it has no licence,
#   which the person accepts in its Setup before it is fetched): its source record is a vendor
#   terms record of choosealicense.com's "No License" page; it gives Scientific Writer's
#   paper-2-web skill from that pack's source, and Scientific Writer uses it as a companion;
#   Paper2All comes only from GitHub's archive of its pinned commit, by sha256, with Paper2Poster's
#   utils, camel, docling, config and logo_store (MIT) beside its poster module, its LFS model in
#   place, the AutoPR link at its root, docling's and EasyOCR's models and Playwright's browser
#   pinned, and Haskap's launcher (on Windows the same archive, each program's Windows build,
#   AutoPR copied and a Python launcher that copies the tree); its environment is its freeze (asknews, vLLM and the CUDA builds
#   left out, its source-only packages built at install); its model calls go through Haskap's
#   proxy (OpenRouter and OpenAI routes, their hosts stood in for); and, where it is installed,
#   the real jail runs Paper2Web end to end on a small paper (docling, EasyOCR and the pinned
#   models offline, its website screenshotted by the pinned Chromium) with a scripted OpenRouter
#   behind Haskap's proxy, every request on the run's grant, and imports Paper2Poster's pipeline;
#   and runs Paper2Poster's own pipeline end to end on that paper with a scripted OpenAI (its
#   default "4o" at camel's OpenAI base URL, Haskap's OpenAI route): its parser, figure filter,
#   planner, learnt layout, bullet actor with its critic looking at each rendered textbox (the
#   actor's bullets sized to the textboxes it was laid out, blank space sent back to it), title
#   agent, and the poster as PowerPoint and PNG.
# Used by: pytest (scripts/run_tests.py collects it). The jailed checks run where Paper2All is
#   installed (`harness entries install paper2all`, once its having no licence is accepted) and
#   a sandbox can start; the acceptance is the person's, so the tests stand it in for themselves
#   (licence_accept.record), never write it.

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import (
    areas,
    broker,
    install,
    licence_accept,
    packs,
    registry,
    upstream,
)

LINUX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason=(
    "its Linux launcher is a shell script that links its example data, which Windows' "
    "launcher copies (test_its_windows_layout_and_launcher)"))

ID = "paper2all"
COMMIT = "0639654f6dc023c0372de5e7f0484e03e5b25c25"
POSTER = "70fc6f7b778bc8c9bfecc22875eff66f4eb65f93"
TERMS_URL = ("https://raw.githubusercontent.com/github/choosealicense.com/"
             "c2a822fb9f7fdc045b5e5364213a797fe07d4cbd/no-permission.md")
ADAPTER = Path(__file__).resolve().parents[2] / "adapters" / "paper2all_adapter"


def _e(entry_id: str = ID) -> registry.Entry:
    e = registry.get(entry_id)
    assert e is not None, f"{entry_id} is not listed in adapters/index.yaml"
    return e


# The person's acceptance of Paper2All's having no licence, as its Setup records it (``ok``), or
# none: stood in for this test alone, never written.
@pytest.fixture
def accepted(monkeypatch):
    def set_(ok: bool = True) -> None:
        sha = _e().manifest.install.accept.sha256
        real = licence_accept.record
        monkeypatch.setattr(licence_accept, "record", lambda e: (
            ({"sha256": sha} if ok else None) if licence_accept.holder(e).id == ID
            else real(e)))
    set_()
    return set_


def test_it_is_non_free_with_no_licence():
    e = _e()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE and m.shelf == "research"
    assert areas.licence_line(m) == "No licence · non-free"
    assert "no licence" in areas.question(m) and "own discretion" in areas.question(m)
    assert m.upstream.kind == "vendor-terms" and m.upstream.repo == TERMS_URL
    rec = upstream.read_record(e.source_dir)
    assert rec["kind"] == upstream.VENDOR_TERMS and rec["terms"]["extract"] == {"whole": True}
    assert rec["terms"]["url"] == TERMS_URL
    assert rec["terms"]["date"] == m.upstream.tag == "2026-07-10"
    assert rec["terms"]["sha256"] == m.install.accept.sha256
    assert m.upstream.licence_files == ("TERMS.txt",) and m.install.accept.file == "TERMS.txt"
    if not upstream.missing_source(e.source_dir):
        text = (e.source_dir / "TERMS.txt").read_text(encoding="utf-8")
        assert 'title: "No License"' in text
        assert "you have no permission from the creators of the software to use" in text
    # Nothing of Paper2All is carried: its source record holds the terms alone.
    assert {p.name for p in e.source_dir.iterdir()} <= {"TERMS.txt", upstream.RECORD}
    assert any("no licence" in n for n in m.notices)


def test_it_is_installed_only_once_its_having_no_licence_is_accepted(accepted):
    accepted(False)
    with pytest.raises(licence_accept.NotAccepted, match="has no licence"):
        licence_accept.require(_e())
    accepted(True)
    licence_accept.require(_e())


def test_it_gives_scientific_writers_paper_2_web():
    m = _e().manifest
    assert m.pack.skills_from == "scientific-writer"
    assert [(s.name, s.path, s.risk) for s in m.pack.skills] == [
        ("paper-2-web", "skills/paper-2-web", "R1")]
    assert packs.problems(_e()) == []
    [(name, folder)] = packs.skills(_e())
    assert name == "paper-2-web" and folder == (
        _e("scientific-writer").source_dir / "skills" / "paper-2-web")
    sw = _e("scientific-writer").manifest
    assert "paper2all" in sw.pack.companions and sw.pack.companion_uses["paper2all"]
    assert "paper-2-web" in [s.name for s in sw.pack.skills]


def test_paper2all_comes_from_its_own_repository_by_sha256():
    i = _e().manifest.install
    rel = i.release["linux-x64"]
    assert i.release["windows-x64"] == rel
    assert rel.url == f"https://codeload.github.com/YuhangChen1/Paper2All/tar.gz/{COMMIT}"
    assert rel.sha256 == "0ab9c01ea8d12bb153dabfff6d60b77b176a77e1ea8d956e4252bccb6ce9d530"
    assert (rel.size, rel.to, rel.strip) == (571238623, "paper2all", 1)
    data = {d.url: d for d in i.data}
    poster = data[f"https://codeload.github.com/Paper2Poster/Paper2Poster/tar.gz/{POSTER}"]
    # Paper2Poster's (MIT) support tree, unmodified, where its own tree has it.
    assert poster.to == "paper2all/paper2all/Paper2Poster" and poster.strip == 1
    assert {o.rsplit("/", 1)[1] for o in poster.only} == {
        "LICENSE", "utils", "camel", "docling", "config", "logo_store"}
    # AutoPR's model: the LFS object its pointer names, from Paper2All's own LFS storage.
    lfs = next(d for d in i.data if d.url.startswith("https://media.githubusercontent.com/"))
    assert f"/YuhangChen1/Paper2All/{COMMIT}/" in lfs.url
    assert lfs.sha256.startswith("9a2ee0220fe3") and lfs.size == 40709302
    # docling's models at the revision its vendored docling asks for, as the Hub caches it.
    hf = [d for d in i.data if "docling-models" in d.url]
    assert hf and all("/36bebf56681740529abd09f5473a93a69373fbf0/" in d.url for d in hf)
    assert all(d.to.startswith("hf/hub/models--ds4sd--docling-models/snapshots/") for d in hf)
    assert [d.to for d in i.data if d.to == "easyocr/model"] == ["easyocr/model"] * 2
    extra = {d.to: d for d in i.extra["linux-x64"]}
    # Poppler with every library it loads (conda-forge's packages): it starts on any Linux.
    conda = [d for d in i.extra["linux-x64"] if d.to == "poppler"]
    assert all("/conda-forge/linux-64/" in d.url and d.member and d.only for d in conda)
    assert {"bin/pdftoppm", "bin/pdfinfo", "lib/libpoppler.so.167", "lib/libstdc++.so.6"} <= {
        o for d in conda for o in d.only}
    env = _e().manifest.pack.env_on("linux-x64")
    assert env["FONTCONFIG_FILE"] == "/etc/fonts/fonts.conf"
    assert set(extra) == {"browsers/chromium_headless_shell-1161", "libreoffice", "poppler",
                          "tectonic", "ffmpeg/bin"}
    # On Windows each one's Windows build: LibreOffice's installer package unpacked (its
    # program, fonts and x64 runtime), the revision of Chromium Playwright 1.51.0 pins; and
    # MSYS2's bash with the programs Paper2Video's merge script calls, each marked to fork in
    # the jail, which its host's jail lets run (sandbox.windows_msys).
    win = [d for d in i.extra["windows-x64"]]
    assert {d.to for d in win} == set(extra) | {"libreoffice/share/fonts/truetype",
                                                "libreoffice/program", "msys2"}
    msys = [d for d in win if d.to == "msys2"]
    assert all(d.shared_base and d.url.startswith("https://repo.msys2.org/msys/x86_64/")
               for d in msys)
    assert {m for d in msys for m in d.only} >= {
        "usr/bin/bash.exe", "usr/bin/msys-2.0.dll", "usr/bin/awk.exe", "usr/bin/seq.exe",
        "usr/bin/mkdir.exe", "usr/bin/basename.exe", "usr/bin/msys-mpfr-6.dll",
        "usr/bin/msys-gmp-10.dll", "usr/bin/msys-readline8.dll", "usr/bin/msys-ncursesw6.dll",
        "usr/bin/msys-gcc_s-seh-1.dll", "usr/bin/msys-intl-8.dll", "usr/bin/msys-iconv-2.dll"}
    assert _e().manifest.sandbox.windows_msys
    assert {d.url.rsplit("/", 1)[1] for d in win if d.unpack == "msi"} == {
        "LibreOffice_26.8.2.2_Win_x86-64.msi"}
    assert [d.url.rsplit("/", 2)[1:] for d in win if d.to.startswith("browsers/")] == [
        ["1161", "chromium-headless-shell-win64.zip"]]
    assert all(d.sha256 and d.size for d in win)
    # Its README's LibreOffice and Poppler, on its host's PATH (its poster's rendering).
    tools = _e().manifest.pack.platform_tools
    assert tools["linux-x64"]["soffice"] == "libreoffice/program/soffice"
    assert tools["linux-x64"]["pdftoppm"] == "poppler/bin/pdftoppm"
    assert tools["windows-x64"]["soffice"] == "libreoffice/program/soffice.exe"
    assert tools["windows-x64"]["pdftoppm"] == "poppler/Library/bin/pdftoppm.exe"
    assert all("pdfinfo" in t for t in tools.values())
    # LibreOffice names its own pipe on Windows and lists the folders above its own.
    sandbox = _e().manifest.sandbox
    assert sandbox.windows_pipes and sandbox.windows_lists_above
    assert _e().manifest.compute.platforms == ("linux-x64", "windows-x64")
    # tiktoken's encodings, which camel counts every request with, never downloaded.
    assert sorted(d.url.rsplit("/", 1)[1] for d in i.data if "tiktoken" in d.to) == [
        "cl100k_base.tiktoken", "o200k_base.tiktoken"]
    env = _e().manifest.pack.env
    assert env["HF_HUB_OFFLINE"] == "1" and env["HF_HUB_CACHE"] == "{install}/hf/hub"
    assert env["EASYOCR_MODULE_PATH"] == "{install}/easyocr"
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "{install}/browsers"
    assert env["TIKTOKEN_CACHE_DIR"] == "{install}/tiktoken"


def test_its_environment_is_its_freeze_less_what_cannot_install():
    lock = (ADAPTER / "requirements.lock").read_text(encoding="utf-8")
    names = {m.group(1).lower() for m in re.finditer(r"^([A-Za-z0-9_.-]+)(?:==| @)", lock, re.MULTILINE)}
    # asknews (httpx below 0.28, against the freeze's 0.28.1), vLLM and the CUDA builds out.
    assert not names & {"asknews", "vllm", "xformers", "triton"}
    assert not any(n.startswith("nvidia-") for n in names)
    assert "httpx==0.28.1" in lock and "camel-ai==0.2.74" in lock
    assert "torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.5.1%2Bcpu-cp311" in lock
    # On Windows PyTorch's Windows CPU builds of the same releases, and nothing published for
    # Linux and macOS alone.
    assert ("torch-2.5.1%2Bcpu-cp311-cp311-win_amd64.whl ; sys_platform == 'win32'" in lock
            and "torchvision-0.20.1%2Bcpu-cp311-cp311-win_amd64.whl ; sys_platform == 'win32'"
            in lock)
    for name in ("memray", "milvus-lite", "uvloop"):
        assert re.search(rf"^{name}==[^ ]+ ; sys_platform != 'win32'", lock, re.MULTILINE)
    assert "pywin32==311 ; sys_platform == 'win32'" in lock
    builds = (ADAPTER / "source-builds.txt").read_text(encoding="utf-8")
    archives = [line.split()[0] for line in builds.splitlines()
                if line.startswith("https://")]
    assert len(archives) == 20
    assert any("Force1ess/python-pptx/tar.gz/dc356685d4d210a10abe1ffab3c21315cdfae63d" in a
               for a in archives)
    overrides = (ADAPTER / "overrides.txt").read_text(encoding="utf-8")
    assert "asknews ; sys_platform == 'never'" in overrides
    cuda = _e().manifest.install.environments["cuda"]
    assert cuda.gpu == "nvidia" and cuda.layered


# Paper2Video: its own environment and its speech models, for an NVIDIA GPU only (its cursor step
# loads WhisperX on device "cuda"), openai-whisper in place of the Graphite whisper its
# requirements name; marker's models, its parsers' CUDA fallback, the same; Tectonic, FFmpeg and
# its launcher on the host's PATH; its narration on the person's ElevenLabs account.
def test_paper2video_and_markers_models_are_for_an_nvidia_gpu():
    m = _e().manifest
    env = m.install.environments["paper2video"]
    assert (env.python, env.gpu, env.layered) == ("3.10", "nvidia", False)
    assert env.platforms == ("linux-x64", "windows-x64")
    lock = (ADAPTER / env.lockfile).read_text(encoding="utf-8")
    assert "torch==2.7.0 ; sys_platform == 'linux'" in lock and "whisperx==3.4.3" in lock
    assert "elevenlabs==" in lock
    # On Windows the PyTorch project's Windows CUDA 12.6 builds of the same releases, which
    # carry CUDA's libraries inside: none of Linux's nvidia-* wheels or Triton there.
    for build in ("torch-2.7.0%2Bcu126", "torchvision-0.22.0%2Bcu126", "torchaudio-2.7.0%2Bcu126"):
        assert (f"https://download-r2.pytorch.org/whl/cu126/{build}-cp310-cp310-win_amd64.whl"
                " ; sys_platform == 'win32'") in lock
    for line in lock.splitlines():
        if line.startswith(("nvidia-", "triton==")):
            assert line.endswith("; sys_platform == 'linux' \\"), line
    assert not re.search(r"^whisper==", lock, re.MULTILINE)
    assert "openai_whisper-20250625.tar.gz" in (ADAPTER / env.builds).read_text(encoding="utf-8")
    for name in ("marker", "paper2video"):
        d = m.install.optional_data[name]
        assert d.first_use and d.gpu == "nvidia" and all(f.size and f.sha256 for f in d.files)
    marker = {f.to.split("/")[0] for f in m.install.optional_data["marker"].files}
    assert marker == {"surya_det3", "surya_rec2", "surya_layout", "surya_tablerec", "texify"}
    assert m.pack.env["DETECTOR_MODEL_CHECKPOINT"] == "{optional:marker}/surya_det3"
    assert m.pack.env["TEXIFY_MODEL_NAME"] == "{optional:marker}/texify"
    video = {f.to for f in m.install.optional_data["paper2video"].files}
    assert "faster-whisper-large-v3/model.bin" in video and "whisper/base.pt" in video
    assert m.pack.env["PAPER2VIDEO_MODELS"] == "{optional:paper2video}"
    assert m.pack.tools["paper2video"] == "bin/paper2video"
    tools = m.pack.platform_tools["linux-x64"]
    assert tools["tectonic"] == "tectonic/tectonic"
    assert tools["ffmpeg"] == "ffmpeg/bin/ffmpeg" and tools["ffprobe"] == "ffmpeg/bin/ffprobe"
    assert m.pack.platform_tools["windows-x64"]["ffmpeg"] == "ffmpeg/bin/ffmpeg.exe"
    assert "elevenlabs" in m.accounts and "api.elevenlabs.io" in m.network.hosts


@LINUX_ONLY
def test_the_paper2video_launcher(tmp_path):
    inst = tmp_path / "inst"
    tree = inst / "paper2all"
    for d in ("paper2all/Paper2Video/src", "paper2all/Paper2Video/assets",
              "paper2all/Paper2Poster/assets"):
        (tree / d).mkdir(parents=True)
    (tree / "pipeline_all.py").write_text("", encoding="utf-8")
    (tree / "paper2all/Paper2Video/src/pipeline_light.py").write_text(
        "import os, sys\nprint('ran', os.getcwd(), sys.argv[1:], os.environ.get('HF_HUB_CACHE'))\n", encoding="utf-8")
    subprocess.run(["sh", "-c", _layout_script().replace("{install}", str(inst))], check=True)
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    # Without its GPU environment it says so.
    got = subprocess.run([str(inst / "bin" / "paper2video")], env=env, capture_output=True,
                         text=True, check=False)
    assert got.returncode == 3 and "NVIDIA GPU" in got.stderr
    (inst / "envs" / "paper2video" / "bin").mkdir(parents=True)
    (inst / "envs" / "paper2video" / "bin" / "python").symlink_to(shutil.which("python3"))
    models = tmp_path / "models"
    (models / "faster-whisper-large-v3").mkdir(parents=True)
    out = subprocess.run([str(inst / "bin" / "paper2video"), "--result_dir", "r"],
                         env={**env, "PAPER2VIDEO_MODELS": str(models)}, capture_output=True,
                         text=True, check=True).stdout
    cache = home / ".cache" / "paper2video"
    assert out.startswith(f"ran {home}/Paper2All/paper2all/Paper2Video/src ['--result_dir', 'r']")
    assert out.rstrip().endswith(str(cache / "hf"))
    snap = cache / "hf/models--Systran--faster-whisper-large-v3"
    assert (snap / "refs/main").read_text(encoding="utf-8") == "edaa852ec7e145841d8ffdb056a99866b5f0a478"
    assert (snap / "snapshots/edaa852ec7e145841d8ffdb056a99866b5f0a478").resolve() == (
        models / "faster-whisper-large-v3")


def _layout_script(platform: str = "linux-x64") -> str:
    [build] = _e().manifest.install.builds[platform]
    return build.steps[0][2]


# Returns: A shell to run a layout script in: BusyBox's sh on Windows, as an install runs it.
def _sh() -> str:
    if sys.platform != "win32":
        return "sh"
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox is not installed (.\\setup.ps1 install busybox)")
    return str(busybox)


# On Windows: AutoPR copied to the root, the same model records, and Python launchers (run on
# its environment's Python) that copy the whole tree into the home once, its example data with
# it, and run pipeline_all.py there with AutoPR's folder on the path and its Python first.
def test_its_windows_layout_and_launcher(tmp_path):
    inst = tmp_path / "inst"
    tree = inst / "paper2all"
    for d in ("paper2all/AutoPR/pragent", "paper2all/Paper2Poster/assets/poster_data",
              "Paper2Web/PWAgent"):
        (tree / d).mkdir(parents=True)
    (tree / "paper2all/Paper2Poster/assets/poster_data/x.pdf").write_text("x", encoding="utf-8")
    (tree / "pipeline_all.py").write_text(
        "import os, sys\nprint('ran', os.getcwd(), sys.argv[1:], os.environ['PYTHONPATH'], "
        "os.environ['PATH'].split(os.pathsep)[0])\n", encoding="utf-8")
    script = _layout_script("windows-x64").replace("{install}", inst.as_posix())
    shell = [_sh(), *(["sh"] if sys.platform == "win32" else []), "-c", script]
    subprocess.run(shell, check=True)
    assert (tree / "AutoPR" / "pragent").is_dir() and not (tree / "AutoPR").is_symlink()
    assert (inst / "hf/hub/models--ds4sd--docling-models/refs/v2.1.0").read_text(encoding="utf-8") == (
        "36bebf56681740529abd09f5473a93a69373fbf0")
    assert (inst / "easyocr/user_network").is_dir()
    home = tmp_path / "home"
    home.mkdir()
    env = {**_bare_env(), "HOME": str(home), "USERPROFILE": str(home)}
    launcher = [sys.executable, str(inst / "bin" / "paper2all")]
    where = subprocess.run([*launcher, "--where"], env=env, capture_output=True, text=True,
                           check=True).stdout.strip()
    copy = Path(where)
    assert copy == home / "Paper2All" and (copy / "pipeline_all.py").is_file()
    assert (copy / "paper2all/Paper2Poster/assets/poster_data/x.pdf").is_file()
    (copy / "Paper2Web" / "PWAgent" / "written").write_text("x", encoding="utf-8")
    out = subprocess.run([*launcher, "--model-choice", "1"], env=env, capture_output=True,
                         text=True, check=True).stdout
    assert out.startswith(f"ran {copy} ['--model-choice', '1'] {copy / 'AutoPR'}")
    assert out.rstrip().endswith(str(Path(sys.executable).parent))
    # Copied once: what it wrote in its copy is kept.
    assert (copy / "Paper2Web" / "PWAgent" / "written").is_file()
    got = subprocess.run([sys.executable, str(inst / "bin" / "paper2video")], env=env,
                         capture_output=True, text=True, check=False)
    assert got.returncode == 3 and "NVIDIA GPU" in got.stderr


# Stand-ins for the modules Haskap's start of Paper2Video on Windows changes (PyTorch,
# faster-whisper, openai-whisper), each saying what it was asked, in ``where``.
def _stand_ins(where: Path) -> None:
    (where / "torch" / "lib").mkdir(parents=True)
    (where / "torch" / "__init__.py").write_text("", encoding="utf-8")
    (where / "faster_whisper").mkdir()
    (where / "faster_whisper" / "__init__.py").write_text("", encoding="utf-8")
    (where / "faster_whisper" / "transcribe.py").write_text(
        "def download_model(size, *args, **kwargs):\n    return 'fetched ' + size\n",
        encoding="utf-8")
    (where / "whisper.py").write_text(
        "def load_model(name, device=None, download_root=None, in_memory=False):\n"
        "    return name, download_root\n", encoding="utf-8")


# Paper2Video's Windows launcher, its environment there (a virtual environment standing in) and
# stand-ins for its tools: it runs pipeline_light.py (or the script named first) in Paper2All's
# copy in the home, as `python <script>` would (its own folder's modules found), on that
# environment's Python, first on its PATH; faster-whisper's large-v3 read from its folder in
# PAPER2VIDEO_MODELS, openai-whisper's models from their folder there and TORCH_HOME there; its
# .bash merge script run on the pinned bash (a program running Python stands in), that bash's
# folder first on its PATH. Without PAPER2VIDEO_MODELS each tool looks where it would.
@pytest.mark.skipif(sys.platform != "win32", reason=(
    "its Windows launcher runs envs\\paper2video\\Scripts\\python.exe"))
def test_the_windows_paper2video_launcher_and_its_start(tmp_path):
    from harness.platform.windows import windows_launcher

    inst = tmp_path / "inst"
    src = inst / "paper2all" / "paper2all" / "Paper2Video" / "src"
    src.mkdir(parents=True)
    (inst / "paper2all" / "paper2all" / "AutoPR").mkdir()
    (inst / "paper2all" / "pipeline_all.py").write_text("", encoding="utf-8")
    (src / "helper.py").write_text("WHERE = 'its src'\n", encoding="utf-8")
    (src / "1_merage_light.bash").write_text(
        "import os, sys\nprint('merged', sys.argv[1:], os.environ['PATH'].split(os.pathsep)[0])\n",
        encoding="utf-8")
    for name in ("pipeline_light.py", "pipeline.py"):
        (src / name).write_text(
            "import os, subprocess, sys\nimport faster_whisper.transcribe as t\nimport helper\n"
            "import whisper\n"
            "print('ran', os.getcwd(), sys.argv, __name__, helper.WHERE)\n"
            "print('path', os.environ['PATH'].split(os.pathsep)[:2])\n"
            "print('fw', t.download_model('large-v3'), t.download_model('small'))\n"
            "print('wh', whisper.load_model('base'))\n"
            "print('th', os.environ.get('TORCH_HOME'))\n"
            "subprocess.run(['./1_merage_light.bash', 'a b', 'c'], check=True)\n",
            encoding="utf-8")
    script = _layout_script("windows-x64").replace("{install}", inst.as_posix())
    subprocess.run([_sh(), "sh", "-c", script], check=True)
    assert (inst / "bin" / "paper2video-start.py").is_file()
    venv = inst / "envs" / "paper2video"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    bash = inst / "msys2" / "usr" / "bin" / "bash.exe"
    try:
        windows_launcher.write_command(bash, [sys.executable], sys.executable)
    except windows_launcher.LauncherMissing as exc:
        pytest.skip(str(exc))
    fakes, models, home = tmp_path / "fakes", tmp_path / "models", tmp_path / "home"
    _stand_ins(fakes)
    models.mkdir()
    home.mkdir()
    # (Unbuffered, so what it prints comes before what its merge script prints.)
    env = {**_bare_env(), "HOME": str(home), "USERPROFILE": str(home), "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": str(fakes), "PAPER2VIDEO_MODELS": str(models)}
    launcher = [sys.executable, str(inst / "bin" / "paper2video")]
    out = subprocess.run([*launcher, "--result_dir", "r"], env=env, capture_output=True,
                         text=True, check=True).stdout.splitlines()
    copy = home / "Paper2All" / "paper2all" / "Paper2Video" / "src"
    assert out[0] == f"ran {copy} ['pipeline_light.py', '--result_dir', 'r'] __main__ its src"
    # (PyTorch's own libraries first, for CTranslate2's CUDA, then its environment's Python.)
    assert out[1] == f"path {[str(fakes / 'torch' / 'lib'), str(venv / 'Scripts')]}"
    assert out[2] == f"fw {models / 'faster-whisper-large-v3'} fetched small"
    assert out[3] == f"wh ('base', {str(models / 'whisper')!r})"
    assert out[4] == f"th {models / 'torch'}"
    assert out[5] == f"merged ['a b', 'c'] {bash.parent}"
    env.pop("PAPER2VIDEO_MODELS")
    out = subprocess.run([*launcher, "pipeline.py"], env=env, capture_output=True,
                         text=True, check=True).stdout.splitlines()
    assert out[0] == f"ran {copy} ['pipeline.py'] __main__ its src"
    assert out[2:5] == ["fw fetched large-v3 fetched small", "wh ('base', None)", "th None"]


# Returns: Paper2All's installation on Windows with its MSYS2 bash, else None.
def _windows_installed() -> Path | None:
    if sys.platform != "win32":
        return None
    e = registry.get(ID)
    inst = install.installed(e) if e is not None else None
    return inst if inst is not None and (inst / "msys2/usr/bin/bash.exe").is_file() else None


# Paper2Video's own merge script (1_merage_light.bash, from the installation), run as its start
# runs it (the pinned MSYS2 bash, its folder first on the PATH) in a jail of its own with no
# network, the runtime's names its own (as its host's jail has them: sandbox.windows_msys), with
# stand-ins for FFprobe and FFmpeg: each slide with its audio (a .wav, an .mp3) made a clip of
# the audio's length, a slide without audio skipped, the clips listed and joined into the video.
@pytest.mark.skipif(_windows_installed() is None,
                    reason="Paper2All is not installed on Windows here")
def test_paper2videos_merge_script_runs_on_the_pinned_bash_in_the_jail(tmp_path):
    from harness.platform.windows import windows_launcher
    from harness.runtime import confine
    from harness.subscription import codex_runtime

    inst = _windows_installed()
    bash = inst / "msys2" / "usr" / "bin" / "bash.exe"
    py = codex_runtime.system_python()
    fakes, work = tmp_path / "fakes", tmp_path / "work"
    fakes.mkdir()
    (fakes / "ffprobe.py").write_text("print('2.5')\n", encoding="utf-8")
    (fakes / "ffmpeg.py").write_text(
        "import pathlib, sys\n"
        "with open('ffmpeg.log', 'a', encoding='utf-8') as f:\n"
        "    f.write(repr(sys.argv[1:]) + '\\n')\n"
        "pathlib.Path(sys.argv[-1]).write_bytes(b'')\n", encoding="utf-8")
    for name in ("ffprobe", "ffmpeg"):
        windows_launcher.write_command(fakes / f"{name}.exe", [py, str(fakes / f"{name}.py")], py)
    for d in ("slides", "audio"):
        (work / d).mkdir(parents=True)
    for n in (1, 2, 3):
        (work / "slides" / f"{n}.png").write_bytes(b"png")
    (work / "audio" / "0.wav").write_bytes(b"wav")
    (work / "audio" / "1.mp3").write_bytes(b"mp3")
    shutil.copyfile(inst / "paper2all/paper2all/Paper2Video/src/1_merage_light.bash",
                    work / "1_merage_light.bash")
    argv = confine.command([str(bash), "./1_merage_light.bash", "slides", "audio", "merage", "3",
                            "1_merage.mp4", "ref"], [work],
                           readable=[inst / "msys2", fakes, Path(py).parent], msys=True)
    env = {**_bare_env(), "PATH": os.pathsep.join([str(bash.parent), str(fakes),
                                                   os.environ["SYSTEMROOT"] + "\\System32"])}
    r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300, check=False, stdin=subprocess.DEVNULL, cwd=work, env=env)
    assert r.returncode == 0, (r.stdout[-2000:], r.stderr[-2000:])
    assert "Skip 3: no audio found for index 2" in r.stdout
    calls = (work / "ffmpeg.log").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 3 and all("'2.500'" in c for c in calls[:2])
    assert (work / "list.txt").read_text(encoding="utf-8").split("\n")[:2] == [
        "file 'merage/page_001.mp4'", "file 'merage/page_002.mp4'"]
    assert (work / "1_merage.mp4").is_file()


# Returns: An environment with only what a Python needs to start on this system.
def _bare_env() -> dict[str, str]:
    keep = ("SYSTEMROOT", "PATH", "TEMP", "TMP") if sys.platform == "win32" else ("PATH",)
    return {k: os.environ[k] for k in keep if k in os.environ}


def test_its_layout_and_launcher(tmp_path):
    inst = tmp_path / "inst"
    tree = inst / "paper2all"
    for d in ("paper2all/AutoPR/pragent", "paper2all/Paper2Poster/assets/poster_data",
              "paper2all/Paper2Video/assets", "Paper2Web/PWAgent"):
        (tree / d).mkdir(parents=True)
    (tree / "pipeline_all.py").write_text(
        "import os, sys\nprint('ran', os.getcwd(), sys.argv[1:], os.environ['PYTHONPATH'])\n", encoding="utf-8")
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "venv" / "bin" / "python").symlink_to(shutil.which("python3"))
    subprocess.run(["sh", "-c", _layout_script().replace("{install}", str(inst))], check=True)
    assert (tree / "AutoPR").is_symlink() and (tree / "AutoPR" / "pragent").is_dir()
    assert (inst / "hf/hub/models--ds4sd--docling-models/refs/v2.1.0").read_text(encoding="utf-8") == (
        "36bebf56681740529abd09f5473a93a69373fbf0")
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    where = subprocess.run([str(inst / "bin" / "paper2all"), "--where"], env=env,
                           capture_output=True, text=True, check=True).stdout.strip()
    copy = Path(where)
    assert copy == home / "Paper2All" and (copy / "pipeline_all.py").is_file()
    # Writable, the AutoPR link kept, the two folders of example data linked read-only.
    assert (copy / "AutoPR").is_symlink() and (copy / "AutoPR" / "pragent").is_dir()
    for d in ("Paper2Poster", "Paper2Video"):
        link = copy / "paper2all" / d / "assets"
        assert link.is_symlink() and link.resolve() == (tree / "paper2all" / d / "assets")
    (copy / "Paper2Web" / "PWAgent" / "written").write_text("x", encoding="utf-8")
    out = subprocess.run([str(inst / "bin" / "paper2all"), "--model-choice", "1"], env=env,
                         capture_output=True, text=True, check=True).stdout
    # AutoPR's folder on its path, for pipeline_all.py's `python pragent/run.py`.
    assert out.startswith(f"ran {copy} ['--model-choice', '1'] {copy}/AutoPR")


def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get(ID)
    return (e is not None and install.platform_key() == "linux-x64"
            and install.installed(e) is not None and _bwrap_works())


# A scripted OpenRouter for Paper2Web's pipeline: each request answered by its stage (found from
# its system prompt and what it sends), in the shapes its code reads: the paper's content, the
# figures and tables it keeps, the outline, the links, the website, a screenshot's analysis and
# the component's code.
TITLE = "Cold Hardiness of Haskap Berry Cultivars in Northern Climates"


class _Scripted:
    def __init__(self):
        self.seen: list[tuple] = []
        self.images: dict = {}
        self.tables: dict = {}
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stage, content = me.answer(body)
                me.seen.append((self.path, self.headers.get("Authorization"), body.get("model"),
                                stage))
                out = json.dumps({"id": "x", "object": "chat.completion", "created": 0,
                                  "model": body["model"],
                                  "choices": [{"index": 0, "finish_reason": "stop",
                                               "message": {"role": "assistant",
                                                           "content": content}}],
                                  "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                                            "total_tokens": 150}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @staticmethod
    def _read(messages) -> tuple[str, str, int]:
        sys_, user, images = "", "", 0
        for m in messages:
            c = m.get("content")
            for p in (c if isinstance(c, list) else [{"type": "text", "text": c or ""}]):
                if p.get("type") == "image_url":
                    images += 1
                elif m.get("role") == "system":
                    sys_ += p.get("text", "")
                else:
                    user += p.get("text", "")
        return sys_, user, images

    def _figures(self, text: str) -> None:
        dec, i = json.JSONDecoder(), 0
        while (i := text.find("{", i)) != -1:
            try:
                obj, i = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            if isinstance(obj, dict) and obj and all(isinstance(v, dict) for v in obj.values()):
                if any("image_path" in v for v in obj.values()):
                    self.images = obj
                elif any("table_path" in v for v in obj.values()):
                    self.tables = obj

    def answer(self, body: dict) -> tuple[str, str]:
        sys_, user, images = self._read(body.get("messages") or [])

        def js(obj) -> str:
            return "```json\n" + json.dumps(obj) + "\n```"

        if images:
            return "vision", js({"is_needed_to_fix": True, "category": "Content Block",
                                 "fix_suggest": "Give the section more room between paragraphs."})
        if "create a website for the paper" in sys_:
            return "content", js({
                "meta": {"website_title": TITLE, "authors": "Ada Lovelace",
                         "affiliations": "University of Saskatchewan"},
                "sections": [{"title": t, "content": c} for t, c in (
                    ("Introduction", ("Haskap berries ripen early; their cold limits were not "
                                     "known.")),
                    ("Methods", "Dormant shoots of five cultivars were frozen to -40 C."),
                    ("Results", "All cultivars kept over 90% of buds down to -35 C."),
                    ("Conclusion", "Haskap can be grown far north of where it is today."))]})
        if "filter out any image or table" in sys_:
            self._figures(user)
            return "filter", js({"image_information": self.images,
                                 "table_information": self.tables})
        if "planning the structure and layout for a project website" in sys_:
            return "outline", js({"Results": {"images": list(self.images),
                                              "tables": list(self.tables)}})
        if "extracting links and URLs" in sys_:
            return "links", js({"important_info": [{"type": "paper", "description": "The paper",
                                                    "url": "https://example.org/haskap.pdf"}]})
        if "academic project websites" in sys_:
            figs = "".join(f'<figure><img src="{v.get("image_path", "")}" alt="figure {k}">'
                           f'<figcaption>{v.get("caption", "")}</figcaption></figure>'
                           for k, v in self.images.items())
            body_ = "".join(f"<section id='s{n}'><h2>{t}</h2><p>{t} of the study of haskap "
                            f"cold hardiness, as the paper describes it in full.</p></section>"
                            for n, t in enumerate(("Introduction", "Methods", "Conclusion")))
            html = ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>" + TITLE +
                    "</title><style>body{font-family:sans-serif;margin:0}header{padding:40px;"
                    "background:#1f3a60;color:#fff}nav{padding:10px;background:#eee}section"
                    "{padding:30px;max-width:900px;margin:auto}figure img{max-width:100%}"
                    "</style></head><body><header><h1>" + TITLE + "</h1><p>Ada Lovelace, "
                    "University of Saskatchewan</p></header><nav><a href='#results'>Results"
                    "</a> <a href='#s0'>Introduction</a></nav>" + body_ +
                    "<section id='results'><h2>Results</h2><p>All cultivars kept over 90% of "
                    "their buds alive down to -35 C, and half died at about -38 C.</p>" + figs +
                    "</section><footer><p>Made from the paper by Paper2Web.</p></footer>"
                    "<script>document.querySelectorAll('nav a').forEach(a=>a.addEventListener("
                    "'click',e=>{e.preventDefault();document.querySelector(a.getAttribute("
                    "'href')).scrollIntoView({behavior:'smooth'})}));</script></body></html>")
            return "website", js({"index.html": html})
        m = re.search(r"```html\s*\n(.*?)\n```", user, re.DOTALL)
        if m:
            return "code", "```html\n" + m.group(1) + "\n```"
        return "other", js({})


# The proxy, its OpenRouter and OpenAI routes at the scripted server, pricing the models
# Paper2Web and Paper2Poster name, and a grant of the run on each route.
def _proxy(tmp_path: Path, monkeypatch, up: _Scripted):
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    models = ["openrouter/qwen/qwen3-30b-a3b-instruct-2507", "openrouter/qwen/qwen3-coder",
              "openrouter/qwen/qwen2.5-vl-72b-instruct", "openai/gpt-4o"]
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", up.url + "/api/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", up.url + "/v1")
    led = Ledger(run_usd_ceiling=50.0, stage_usd_ceilings={}, envelope_usd=55.0)
    led.admit(call_id="call-t", stage="build", role="entry", model=models[0])
    p = proxy_mod.Proxy({"OPENROUTER_API_KEY": KEY, "OPENAI_API_KEY": OPENAI_KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-t", ledger=led).start()
    tokens = {a: p.state.mint(role="entry:paper2all", entry_id=ID, call_id="call-t",
                              adapter=a)[0] for a in ("openrouter", "openai")}
    return p, tokens


KEY = "sk-or-v1-standin-key-never-real-0002"
OPENAI_KEY = "sk-proj-standin-key-never-real-0003"

# The test's paper: two pages, a figure (TikZ) and a table.
PAPER_TEX = r"""\documentclass[11pt]{article}
\usepackage[margin=1in]{geometry}
\usepackage{tikz}
\title{Cold Hardiness of Haskap Berry Cultivars in Northern Climates}
\author{Ada Lovelace\\ Department of Plant Sciences, University of Saskatchewan}
\date{}
\begin{document}
\maketitle
\begin{abstract}
Haskap (\emph{Lonicera caerulea}) is a cold-hardy shrub grown for its early-ripening berries.
We measured the survival of five cultivars after controlled freezing to temperatures between
$-10^\circ$C and $-40^\circ$C, and found that all cultivars survived $-35^\circ$C with little
damage to their flower buds. Survival fell sharply below $-38^\circ$C. These results show that
haskap can be grown well north of current commercial regions.
\end{abstract}
\section{Introduction}
Haskap berries are valued for their high anthocyanin content and their early harvest, which
comes before strawberries in most regions. Growers in the Canadian prairies have planted
haskap since 2007, but the limits of its cold tolerance have not been measured for the newer
cultivars bred at the University of Saskatchewan. Knowing these limits helps growers choose
cultivars and sites, and helps breeders select parents for new cultivars.
\section{Methods}
We collected dormant shoots of five cultivars in January and froze them in a programmable
freezer at 4 degrees per hour to target temperatures from $-10^\circ$C to $-40^\circ$C. After
thawing, shoots were kept at room temperature for two weeks and the share of living buds was
counted under a microscope. Each cultivar and temperature had three replicates of ten shoots.
\section{Results}
Figure~\ref{fig:surv} shows bud survival by temperature. All cultivars kept more than 90\% of
their buds alive down to $-35^\circ$C. Table~\ref{tab:cult} gives the temperature at which half
of the buds died (LT50) for each cultivar.
\begin{figure}[h]
\centering
\begin{tikzpicture}[x=0.15cm,y=0.04cm]
\draw[->] (0,0) -- (34,0) node[right] {cold (C below -10)};
\draw[->] (0,0) -- (0,110) node[above] {survival (\%)};
\draw[thick,blue] (0,100) -- (10,98) -- (20,95) -- (25,92) -- (28,60) -- (30,20);
\foreach \x/\y in {0/100,10/98,20/95,25/92,28/60,30/20} \fill[blue] (\x,\y) circle (2pt);
\end{tikzpicture}
\caption{Bud survival of haskap shoots after freezing.}
\label{fig:surv}
\end{figure}
\begin{table}[h]
\centering
\begin{tabular}{lcc}
\hline
Cultivar & LT50 (C) & Fruit size (g) \\
\hline
Tundra & -38.5 & 1.5 \\
Borealis & -38.1 & 1.8 \\
Aurora & -39.0 & 2.1 \\
Honey Bee & -37.6 & 1.6 \\
Indigo Gem & -38.8 & 1.3 \\
\hline
\end{tabular}
\caption{Lethal temperature for half of the buds (LT50) and fruit size of each cultivar.}
\label{tab:cult}
\end{table}
\section{Conclusion}
Haskap cultivars survive deep winter cold, down to about $-38^\circ$C, so they can be grown in
regions far north of where they are grown today. Aurora was the hardiest cultivar and had the
largest fruit.
\end{document}
"""


def _paper(where: Path) -> Path:
    # A two-page paper with a figure and a table, made with Scientific Writer's TeX when it is
    # installed; else the test is skipped.
    sw = registry.get("scientific-writer")
    root = install.installed(sw) if sw is not None else None
    tex = root / "tex/bin/x86_64-linux/pdflatex" if root else None
    if tex is None or not tex.exists():
        pytest.skip("Scientific Writer's TeX is not installed, to make the test's paper")
    folder = where / "12345"
    folder.mkdir(parents=True)
    (folder / "paper.tex").write_text(PAPER_TEX, encoding="utf-8")
    subprocess.run([str(tex), "-interaction=nonstopmode", "paper.tex"], cwd=folder,
                   env={"PATH": f"{tex.parent}:/usr/bin:/bin", "HOME": str(where),
                        "TEXMFHOME": str(root / "texmf-extra")},
                   capture_output=True, timeout=300, check=False)
    for junk in ("paper.aux", "paper.log", "paper.tex"):
        (folder / junk).unlink(missing_ok=True)
    assert (folder / "paper.pdf").is_file()
    return folder


# Runs ``script`` in the real jail of a Paper2All run (its host Codex's, the pack's tools,
# environment and settings given by the broker), its way out the run's, openrouter.ai and
# api.openai.com stood in for by Haskap's proxy on the run's grant.
def _jailed(tmp_path: Path, monkeypatch, up: _Scripted, script: str, rw: list[Path],
            timeout: int = 1800) -> subprocess.CompletedProcess:
    from harness.entries import intercept
    from harness.entries import run as entry_run
    from harness.runtime.run_env import subprocess_env

    e = _e()
    p, tokens = _proxy(tmp_path, monkeypatch, up)
    run = tmp_path / "run"
    ws, home = run / "ws", run / "home"
    ws.mkdir(parents=True)
    home.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp2a-", dir="/tmp"))
    intercept.prepare(ptmp / "ic", list(e.manifest.pack.intercept), tokens)
    env = {"HOME": str(home), "TMPDIR": str(home),
           **entry_run.route_env(e.manifest.pack.tool_routes, tokens)}
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run, *rw])
    port = int(p.base_url.rsplit(":", 1)[1])
    try:
        with entry_run._way_out(registry.get("codex").manifest, "api_key", False, ptmp,
                                lambda _e: None, "g", port,
                                extra_hosts=e.manifest.network.hosts) as relay:
            req = {"entry": "codex", "pack": ID,
                   "proxy_socket": entry_run._as_tmp(relay, ptmp), "intercept_dir": "/tmp/ic",
                   "plan": {"argv": ["/bin/sh", "-c", script], "env": env, "chdir": str(ws),
                            "ro": [], "rw": [str(ws), str(home), *map(str, rw)]}}
            argv, jenv, tok = b.command(req)
            return subprocess.run(argv, env={**subprocess_env(jenv, harness_tools=False), **tok},
                                  capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        p.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


def _records(tmp_path: Path) -> list[dict]:
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]


# The real jail, offline but for Haskap's proxy: Paper2Web, as pipeline_all.py runs it
# (`paper2all --model-choice 1`: no refining round, its --max_try 0), reads the paper with
# docling, EasyOCR and the pinned models, plans and writes its website; then its own refiner
# (PWAgent/web_link_v3.py, which pipeline_v3.py never gives a round: it starts it with max_try
# 0) refines that website once: it slices it into screenshots with the pinned Chromium Headless
# Shell, has each looked at by the vision model and its code rewritten by the coder, at
# openrouter.ai written into it. Every model request reaches the scripted OpenRouter only through Haskap's proxy on the
# run's grant (its key never in the jail), and the websites are left in the output folder.
@pytest.mark.skipif(not _jail_ready(), reason="Paper2All or bubblewrap is not installed")
def test_paper2web_makes_a_website_in_the_jail(tmp_path, monkeypatch, accepted):
    from tests.entries.test_skill_packs import _codex_ready

    if not _codex_ready():
        pytest.skip("Codex, its host here, is not installed")
    paper = _paper(tmp_path / "papers")
    out = tmp_path / "out"
    up = _Scripted()
    try:
        proc = _jailed(tmp_path, monkeypatch, up, (
            f"paper2all --input-dir {paper} --output_dir {out} --model-choice 1 && "
            f'cd {out}/website && python "$(paper2all --where)/Paper2Web/PWAgent/web_link_v3.py"'
            " --v0_dir v0 --max_try 1"),
            [paper.parent, out.parent])
    finally:
        up.close()
    said = proc.stdout + proc.stderr
    log = (out / "website" / "pipeline_v3.log").read_text(encoding="utf-8")
    refined = (out / "website" / "optimization_log_v3.txt").read_text(encoding="utf-8")
    assert "PAPER2WEB: Success" in said, said[-3000:]
    assert "Pipeline execution failed" not in log and "failed:" not in log, log[-4000:]
    assert "Paper2Web v3 pipeline executed successfully" in log, log[-4000:]
    # docling read its figure and table offline.
    assert "Generated images: 1" in log and "Generated tables: 1" in log
    assert "Optimization completed!" in said, (said[-3000:], refined[-3000:])
    stages = [s[3] for s in up.seen]
    first = stages[:stages.index("website") + 1]
    assert first == ["content", "filter", "outline", "links", "website"], stages
    # The refining round: screenshots looked at, components rewritten.
    assert "vision" in stages[len(first):] and "code" in stages[len(first):], (
        stages, refined[-3000:])
    # Each request came through Haskap's proxy with the real key, never the jail's.
    assert all(path == "/api/v1/chat/completions" and auth == f"Bearer {KEY}"
               for path, auth, _m, _s in up.seen), up.seen
    recs = _records(tmp_path)
    assert len(recs) == len(up.seen) and all(r["status"] == 200 for r in recs), recs
    assert {r["model"] for r in recs} == {"openrouter/qwen/qwen3-30b-a3b-instruct-2507",
                                          "openrouter/qwen/qwen3-coder",
                                          "openrouter/qwen/qwen2.5-vl-72b-instruct"}
    assert KEY not in said
    for where in (out / "website" / "v1", out / "website" / "v1_v3"):
        page = (where / "index.html").read_text(encoding="utf-8")
        assert TITLE in page and "paper-picture-1.png" in page, where
    shots = [p for p in (out / "website").rglob("*.png")
             if "images_and_tables" not in str(p)]
    assert shots, sorted(str(p) for p in (out / "website").rglob("*"))[:60]
    print(json.dumps({"requests": stages, "screenshots": len(shots)}))


# The real jail: Paper2Poster's own pipeline, run as pipeline_all.py runs it (python -m
# PosterAgent.new_pipeline in paper2all/Paper2Poster), imports every module it needs, with
# Paper2Poster's utils, camel and docling beside it, and finds its prompt templates and its
# configuration there; and a poster made with its own pptx_utils is drawn as its pipeline draws
# each one (utils.src.utils.ppt_to_images: the pinned LibreOffice's soffice to PDF, then
# pdf2image on the pinned pdftoppm and pdfinfo).
@pytest.mark.skipif(not _jail_ready(), reason="Paper2All or bubblewrap is not installed")
def test_paper2posters_pipeline_and_rendering_in_the_jail(tmp_path, monkeypatch, accepted):
    from tests.entries.test_skill_packs import _codex_ready

    if not _codex_ready():
        pytest.skip("Codex, its host here, is not installed")
    out = tmp_path / "posters"
    out.mkdir()
    draw = ("from utils.pptx_utils import create_poster, add_blank_slide, add_textbox; "
            "from utils.src.utils import ppt_to_images; p = create_poster(48, 36); "
            "s = add_blank_slide(p); add_textbox(s, 'title', 2, 2, 40, 4, text='Haskap', "
            f"font_size=96); p.save('{out}/poster.pptx'); "
            f"ppt_to_images('{out}/poster.pptx', '{out}/drawn'); print('drawn')")
    up = _Scripted()
    try:
        proc = _jailed(tmp_path, monkeypatch, up, (
            'cd "$(paper2all --where)/paper2all/Paper2Poster" && python -m PosterAgent.new_pipeline'
            ' --help && test -f utils/prompts/gen_poster_raw_content_v2.txt'
            ' && test -f config/poster.yaml && test -d logo_store/institutes && echo layout-ok'
            f' && python -c "{draw}"'), [out], timeout=900)
    finally:
        up.close()
    said = proc.stdout + proc.stderr
    assert "--poster_width_inches" in said and "layout-ok" in said, said[-3000:]
    assert "drawn" in said, said[-3000:]
    png = out / "drawn" / "poster.png"
    assert png.is_file() and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


# The real jail: AutoPR, as pipeline_all.py runs it (`paper2all --model-choice 3`: its
# `python pragent/run.py` from the AutoPR link at its root, AutoPR's folder on its path), starts
# and finds the paper and its DocLayout-YOLO model (the LFS object in place of its pointer); run
# on its own, it loads that model and its layout step runs on device "cuda:0", which AutoPR
# writes into its yolo.py: on a computer without an NVIDIA GPU it stops there, saying so, and
# with one it goes on to its models, reached only through Haskap's proxy.
@pytest.mark.skipif(not _jail_ready(), reason="Paper2All or bubblewrap is not installed")
def test_autopr_starts_from_pipeline_all_in_the_jail(tmp_path, monkeypatch, accepted):
    from tests.entries.test_skill_packs import _codex_ready

    if not _codex_ready():
        pytest.skip("Codex, its host here, is not installed")
    paper = _paper(tmp_path / "papers")
    out = tmp_path / "out"
    up = _Scripted()
    model = "DocLayout-YOLO-DocStructBench/doclayout_yolo_docstructbench_imgsz1024.pt"
    try:
        proc = _jailed(tmp_path, monkeypatch, up, (
            f"paper2all --input-dir {paper.parent} --output_dir {out} --model-choice 3; "
            'T="$(paper2all --where)"; cd "$T/AutoPR" && echo === &&'
            f' PYTHONPATH="$T/AutoPR" python pragent/run.py --model-path "$T/{model}"'
            f" --input-dir {paper.parent} --output-dir {out}/again"
            " --text-api-base https://openrouter.ai/api/v1"
            " --vision-api-base https://openrouter.ai/api/v1"
            ' --text-api-key "$OPENROUTER_API_KEY" --vision-api-key "$OPENROUTER_API_KEY"'),
            [paper.parent, out.parent], timeout=1200)
    finally:
        up.close()
    said = proc.stdout + proc.stderr
    through, alone = said.split("\n===\n", 1)
    assert "AUTOPR: Success" in through, through[-3000:]
    assert "No module named" not in said and "model do not exist" not in said, said[-3000:]
    assert "Step 2/3: Analyze page layout" in alone, alone[-3000:]
    if not install.nvidia_here():
        assert "Invalid CUDA 'device=0' requested" in alone, alone[-3000:]
    else:
        assert up.seen and all(auth == f"Bearer {KEY}" for _p, auth, _m, _s in up.seen), (
            up.seen, alone[-3000:])


# A scripted OpenAI for Paper2Poster's own pipeline (its default models, "4o" for text and
# vision, at camel's OPENAI_API_BASE_URL): each request answered by the agent that sent it (its
# system prompt, from Paper2Poster's own templates), in the shapes its code reads. Its parser
# gets the paper's sections (the first its poster title), its filter the figures and tables it
# was shown, its planner one figure and one table placed in two sections, its title agent the
# title and authors. Its bullet-point actor sizes each section's bullets to that section's
# textboxes, as the pipeline laid them out (its tree split, read from the run's copy): lines of
# the bullet font size, the box's width and height; asked to shorten a textbox it drops a bullet,
# asked to add one it adds one. Its critic looks at the textbox the pipeline rendered (the last
# image: the box drawn with its red border, as render_textbox draws it) and says what it sees:
# text below or beside the border "1" (overflow), text filling under half the box "2" (too much
# blank space), else "3".
SECTIONS = (
    ("Poster Title & Author",
     f"{TITLE}. Ada Lovelace, Department of Plant Sciences, University of Saskatchewan."),
    ("Introduction",
     ("Haskap berries are valued for their high anthocyanin content and their early harvest. "
      "Growers in the Canadian prairies have planted haskap since 2007, but the limits of its "
      "cold tolerance had not been measured for the newer cultivars bred at the University of "
      "Saskatchewan.")),
    ("Methods",
     ("Dormant shoots of five cultivars were collected in January and frozen in a programmable "
      "freezer at 4 degrees per hour to targets from -10 C to -40 C. Living buds were counted "
      "under a microscope after two weeks, with three replicates of ten shoots.")),
    ("Bud Survival",
     ("All cultivars kept more than 90% of their buds alive down to -35 C; survival fell "
      "sharply below -38 C.")),
    ("Cultivar Hardiness",
     ("The temperature at which half of the buds died (LT50) ranged from -37.6 C for Honey Bee "
      "to -39.0 C for Aurora, which also had the largest fruit.")),
    ("Conclusion",
     ("Haskap cultivars survive deep winter cold, down to about -38 C, so they can be grown "
      "far north of where they are grown today.")),
)
POINTS = ("Haskap survives deep winter cold across all five cultivars tested here",
          "Dormant shoots were frozen slowly to targets between minus ten and minus forty",
          "More than nine in ten buds lived down to minus thirty five degrees",
          "Aurora was the hardiest cultivar and also carried the largest berries",
          "Survival fell sharply below minus thirty eight degrees in every cultivar",
          "Living buds were counted under a microscope after two weeks of thawing",
          "Growers can plant haskap far north of the regions where it grows today",
          "Breeders can choose the hardiest parents for the next new cultivars")


class _PosterScripted(_Scripted):
    def __init__(self, home: Path):
        super().__init__()
        self.home = home
        self.bullets: dict[str, dict[str, list[str]]] = {}
        self.critic: list[str] = []
        self.lock = threading.Lock()

    @staticmethod
    def _users(messages) -> list[str]:
        return ["".join(p.get("text", "") for p in c) if isinstance(c, list) else c or ""
                for m in messages if m.get("role") == "user" for c in [m.get("content")]]

    def _boxes(self, section: str) -> list[dict]:
        # The section's textboxes (inches), its title's left out, as the pipeline laid them out.
        split = next(self.home.rglob("tree_splits/*_tree_split_0.json"))
        tree = json.loads(split.read_text(encoding="utf-8"))
        pid = next(p["panel_id"] for p in tree["panels"] if p["section_name"] == section)
        boxes = sorted((t for t in tree["text_arrangement_inches"] if t["panel_id"] == pid),
                       key=lambda t: t.get("textbox_id", 0))
        return boxes[1:]

    @staticmethod
    def _sized(box: dict, size: int, first: int) -> list[str]:
        # Bullets of two lines each at ``size`` points, filling about two thirds of the box.
        per_line = max(8, int(box["width"] * 72 / (size * 0.55)))
        lines = max(1, int(box["height"] * 72 / (size * 1.25)))
        n = max(1, min(len(POINTS), int(lines * 0.7) // 2))
        want = max(6, int(per_line * 1.6))
        return [(f"{POINTS[(first + k) % len(POINTS)]}; " * 3)[:want].rsplit(" ", 1)[0]
                for k in range(n)]

    def _bullets(self, section: str, size: int, title_size: int) -> str:
        boxes = self.bullets[section]
        out = {"title": [{"alignment": "left", "bullet": False, "level": 0,
                          "font_size": title_size, "runs": [{"text": section, "bold": True}]}]}
        for key, texts in boxes.items():
            out[key] = [{"alignment": "left", "bullet": True, "level": 0, "font_size": size,
                         "runs": [{"text": t}]} for t in texts]
        return "```json\n" + json.dumps(out) + "\n```"

    def _look(self, url: str) -> str:
        import base64
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")
        w, h = img.size
        px = img.load()
        red = [(x, y) for y in range(h) for x in range(w)
               if px[x, y][0] > 170 and px[x, y][1] < 110 and px[x, y][2] < 110]
        if not red:
            return "3"
        left, right = min(x for x, _ in red), max(x for x, _ in red)
        top, bottom = min(y for _, y in red), max(y for _, y in red)
        band = 8
        ink = [(x, y) for y in range(h) for x in range(w)
               if max(px[x, y]) < 170 and not (px[x, y][0] > 150 and px[x, y][1] < 110)
               and not (left - band <= x <= left + band or right - band <= x <= right + band
                        or top - band <= y <= top + band
                        or bottom - band <= y <= bottom + band)]
        if any(y > bottom + band or x > right + band for x, y in ink):
            return "1"
        inside = [y for x, y in ink if top < y < bottom and left < x < right]
        if not inside or (max(inside) - top) / max(1, bottom - top) < 0.5:
            return "2"
        return "3"

    def answer(self, body: dict) -> tuple[str, str]:
        msgs = body.get("messages") or []
        sys_, user, _images = self._read(msgs)
        users = self._users(msgs)
        # The agent's first request, and what it was told last (a follow-up in its window).
        user, last = (users[0], users[-1]) if users else (user, "")

        def js(obj) -> str:
            return "```json\n" + json.dumps(obj) + "\n```"

        if sys_.startswith("You are an agent that is given three images"):
            urls = [p["image_url"]["url"] for m in msgs if isinstance(m.get("content"), list)
                    for p in m["content"] if p.get("type") == "image_url"]
            said = self._look(urls[-1])
            with self.lock:
                self.critic.append(said)
            return f"critic:{said}", said
        if sys_.startswith("You are the author of the paper"):
            return "parse", js({"meta": {"poster_title": TITLE, "authors": "Ada Lovelace",
                                         "affiliations": "Department of Plant Sciences, "
                                                         "University of Saskatchewan"},
                                "sections": [{"title": t, "content": c} for t, c in SECTIONS]})
        if "filter out any image or table" in sys_:
            self._figures(user)
            return "filter", js({"image_information": self.images,
                                 "table_information": self.tables})
        if "assigning images or tables to the most relevant poster sections" in sys_:
            plan = {}
            if self.images:
                plan["Bud Survival"] = {"image": int(next(iter(self.images))),
                                        "reason": "The figure shows bud survival."}
            if self.tables:
                plan["Cultivar Hardiness"] = {"table": int(next(iter(self.tables))),
                                              "reason": "The table gives each LT50."}
            return "planner", js(plan)
        if "producing bullet-point summaries" in sys_:
            section = re.search(r"section_title:\s*\n\s*(.+)", user).group(1).strip()
            sizes = [int(s) for s in re.findall(r'"font_size": (\d+)', user)]
            title_size, size = sizes[0], sizes[-1]
            with self.lock:
                if section not in self.bullets:
                    n = int(re.search(r"number_of_textboxes:\s*\n\s*(\d)", user).group(1))
                    boxes = self._boxes(section)[:n]
                    sized = [self._sized(b, size, len(self.bullets)) for b in boxes]
                    # Two textboxes hold the same number of bullets: the smaller's.
                    k = min(len(s) for s in sized)
                    self.bullets[section] = {f"textbox{j + 1}": s[:k] for j, s in
                                             enumerate(sized)}
                    return "bullets", self._bullets(section, size, title_size)
                m = re.match(r"(textbox\d) is too (long|short)", last)
                if m:
                    texts = self.bullets[section][m.group(1)]
                    if m.group(2) == "long":
                        if len(texts) > 1:
                            texts.pop()
                        else:
                            texts[0] = texts[0][:max(6, len(texts[0]) // 2)]
                        return "shorten", self._bullets(section, size, title_size)
                    texts.append(POINTS[len(texts) % len(POINTS)])
                    return "lengthen", self._bullets(section, size, title_size)
                return "bullets", self._bullets(section, size, title_size)
        if "title_string" in sys_:
            size = [int(s) for s in re.findall(r'"font_size": (\d+)', sys_ + user)] or [85, 48]
            return "title", js({
                "title": [{"alignment": "center", "bullet": False, "level": 0,
                           "font_size": size[0], "runs": [{"text": TITLE, "bold": True}]}],
                "textbox1": [{"alignment": "center", "bullet": False, "level": 0,
                              "font_size": size[-1],
                              "runs": [{"text": "Ada Lovelace¹"},
                                       {"text": "¹University of Saskatchewan"}]}]})
        return "other", js({})


# The real jail, offline but for Haskap's proxy: Paper2Poster's own pipeline end to end, as its
# README and the brief run it (python -m PosterAgent.new_pipeline under paper2all/Paper2Poster,
# its default models "4o", a 48 by 36 inch poster): docling reads the paper with the pinned
# models, its parser writes the poster's sections, its filter keeps the figure and the table,
# its planner places them, its layout is learnt from its own poster data and laid out, each
# section's bullets are written by its actor and checked by its critic on each textbox as
# rendered with the pinned LibreOffice (overflow or blank space sent back to the actor), its
# title agent writes the title, and the poster is built as PowerPoint and drawn as PNG. Every
# request reaches the scripted OpenAI only through Haskap's proxy on the run's grant.
@pytest.mark.skipif(not _jail_ready(), reason="Paper2All or bubblewrap is not installed")
def test_paper2poster_makes_a_poster_in_the_jail(tmp_path, monkeypatch, accepted):
    from tests.entries.test_skill_packs import _codex_ready

    if not _codex_ready():
        pytest.skip("Codex, its host here, is not installed")
    paper = _paper(tmp_path / "papers")
    out = tmp_path / "out"
    out.mkdir()
    up = _PosterScripted(tmp_path / "run" / "home")
    try:
        proc = _jailed(tmp_path, monkeypatch, up, (
            'cd "$(paper2all --where)/paper2all/Paper2Poster" && python -m PosterAgent.new_pipeline'
            f" --poster_path {paper}/paper.pdf --model_name_t 4o --model_name_v 4o"
            " --poster_width_inches 48 --poster_height_inches 36 --max_workers 4"
            f' && cp -r "<4o_4o>_generated_posters" {out}/ && echo poster-made'),
            [paper.parent, out], timeout=2400)
    finally:
        up.close()
    said = proc.stdout + proc.stderr
    # (What the pipeline prints after its sections' critic loop may be lost: its run_code
    # swaps sys.stdout from several threads at once, as published; its files say what it made.)
    assert proc.returncode == 0 and "poster-made" in said, said[-4000:]
    stages = [s[3] for s in up.seen]
    # Its agents in its order: parser, filter, planner, then the sections' actor and critic,
    # then the title.
    assert stages[:3] == ["parse", "filter", "planner"], stages
    assert stages[-1] == "title" and stages.count("title") == 1, stages
    bullets = stages.count("bullets")
    assert bullets == len(SECTIONS) - 1, stages
    critic = [s for s in stages if s.startswith("critic:")]
    # Each textbox is checked until it fits: its last word on each is "3", and no textbox took
    # more than its first look plus a few rounds.
    boxes = sum(len(b) for b in up.bullets.values())
    assert critic.count("critic:3") == boxes, (stages, up.bullets)
    assert len(critic) <= 3 * boxes, stages
    assert all(path == "/v1/chat/completions" and auth == f"Bearer {OPENAI_KEY}"
               for path, auth, _m, _s in up.seen), up.seen
    assert {m for _p, _a, m, _s in up.seen} == {"gpt-4o"}
    recs = _records(tmp_path)
    assert len(recs) == len(up.seen) and all(r["status"] == 200 for r in recs), recs
    assert OPENAI_KEY not in said and KEY not in said
    pptx = list(out.rglob("12345.pptx"))
    pngs = [p for p in out.rglob("*.png") if "logos" not in p.parts]
    assert len(pptx) == 1 and pptx[0].stat().st_size > 50_000, sorted(map(str, out.rglob("*")))
    assert pngs and pngs[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", (
        sorted(map(str, out.rglob("*"))))
    import zipfile

    with zipfile.ZipFile(pptx[0]) as z:
        xml = z.read("ppt/slides/slide1.xml").decode()
        media = [n for n in z.namelist() if n.startswith("ppt/media/")]
    text = " ".join(re.findall(r"<a:t>([^<]*)</a:t>", xml))
    assert TITLE in text and "Ada Lovelace" in text and POINTS[1][:30] in text, text[:2000]
    # The figure and the table, placed as pictures.
    assert xml.count("<p:pic>") >= 2 and len(media) >= 2, media
    print(json.dumps({"requests": stages, "critic": critic, "boxes": boxes}))
