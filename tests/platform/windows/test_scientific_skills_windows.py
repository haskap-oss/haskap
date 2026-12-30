# tests/platform/windows/test_scientific_skills_windows.py
# Purpose: Checks Scientific Skills on Windows x64, natively in Haskap's Windows sandbox: its
#   TinyTeX is the Windows build of the same release Scientific Writer pins, with the same added
#   TeX packages, poppler-windows' pdftoppm and uv's, pz's and Node's own Windows builds; its
#   tools are their Windows programs; every lock it installs there has Windows x64's own pins
#   (PyTorch the CPU-only Windows build) beside each Linux pin left as it was; the skills whose
#   packages, programs or images have no Windows build are not offered there and its page says
#   so; its brief names each environment's programs where Windows keeps them (Scripts, .exe)
#   and says what Windows has not; paperzilla's sign-in runs pz's Windows build; and nothing is
#   preloaded into a Windows environment. Offline: nothing is installed or downloaded.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from harness.entries import install, packs, registry
from tests.entries.test_scientific_skills import (
    SERVICE_ENVS,
    WINDOWS_OFF_PACKAGES,
    WINDOWS_OFF_SKILLS,
    X64_ONLY_SKILLS,
    _pins_for,
)


def _entry() -> registry.Entry:
    e = registry.get("scientific-skills")
    assert e is not None
    return e


# Windows x64 is one of its platforms, each download the Windows build of what Linux pins: the
# same TinyTeX release and TeX packages as Scientific Writer's Windows pins, poppler-windows,
# uv, pz and Node of the same releases, each by its own sha256; nothing Linux's.
def test_it_installs_each_programs_windows_build():
    m = _entry().manifest
    assert "windows-x64" in m.platforms
    writer = registry.get("scientific-writer").manifest
    assert m.install.release["windows-x64"] == writer.install.release["windows-x64"]
    assert m.install.release["windows-x64"].url.endswith("/v2026.11/TinyTeX-v2026.11.zip")
    assert m.install.programs["windows-x64"] == writer.install.programs["windows-x64"] \
        == "tex/bin/windows/pdftex.exe"
    win = m.install.extra["windows-x64"]
    texmf = sorted(d.sha256 for d in win if d.to == "texmf-extra")
    assert texmf == sorted(d.sha256 for d in m.install.extra["linux-x64"]
                           if d.to == "texmf-extra") and len(texmf) == 8
    by = {d.to: d for d in win if d.to != "texmf-extra"}
    assert set(by) == {"poppler", "uv", "pz", "node"}
    writer_poppler = next(d for d in writer.install.extra["windows-x64"] if d.to == "poppler")
    assert by["poppler"] == writer_poppler
    assert by["uv"].url.endswith("/0.12.23/uv-x86_64-pc-windows-msvc.zip")
    assert by["pz"].url.endswith("/v0.7.1/pz_windows_amd64.zip")
    assert by["node"].url == "https://nodejs.org/dist/v24.21.0/node-v24.21.0-win-x64.zip"
    linux = {d.to: d for d in m.install.extra["linux-x64"]}
    for to, d in by.items():
        assert len(d.sha256) == 64 and d.size and d.sha256 != linux[to].sha256, to
    # Nothing is built on Windows: what Linux builds (bcftools, RELION) is for skills not
    # offered there.
    assert "windows-x64" not in m.install.builds


# Its tools on Windows are their Windows programs: TeX's .exe files as Scientific Writer names
# them, poppler-windows' pdftoppm, Node's node.exe with npm's own scripts beside it, and the
# tools every platform shares (uv, pz: their .exe, as a pack's tool falls back to; Pi on Node).
def test_its_tools_are_their_windows_programs():
    m = _entry().manifest
    writer = registry.get("scientific-writer").manifest
    win = m.pack.platform_tools["windows-x64"]
    tex = {k: v for k, v in win.items() if v.startswith("tex/")}
    assert tex == {k: v for k, v in writer.pack.platform_tools["windows-x64"].items()
                   if v.startswith("tex/")}
    assert len(tex) == 29 and all(v.endswith(".exe") for v in tex.values())
    linux_tex = {k for k, v in m.pack.platform_tools["linux-x64"].items() if v.startswith("tex/")}
    assert set(tex) == linux_tex
    assert win["pdftoppm"] == "poppler/Library/bin/pdftoppm.exe"
    assert win["node"] == "node/node.exe"
    assert win["npm"] == "node/node_modules/npm/bin/npm-cli.js"
    assert win["npx"] == "node/node_modules/npm/bin/npx-cli.js"
    # The JDK, Nextflow and nf-test are Linux's (their skills are not offered on Windows).
    assert not {"java", "nextflow", "nf-test", "bcftools", "mpirun"} & set(win)
    assert set(m.pack.tools) == {"uv", "uvx", "pz", "pi"}
    assert not any(v.startswith(("poppler/usr", "jdk/", "node/bin", "node/lib"))
                   for v in m.pack.tools.values())


# Every lock it installs on Windows has Windows x64's own pins: a package once, each
# environment Windows installs holding what it holds on Linux x86-64 (its PyTorch the CPU-only
# Windows build), none of them CUDA's; those Windows does not install have none.
def test_every_lock_it_installs_on_windows_has_windows_pins():
    e = _entry()
    m = e.manifest
    main = (e.adapter_dir / m.install.lockfile).read_text(encoding="utf-8")
    win = _pins_for(main, "windows-x64")
    assert not WINDOWS_OFF_PACKAGES & set(win)
    # harmonypy's compiled 2.x publishes no Windows wheel: its pure-Python 0.2.0 there.
    assert win["harmonypy"].startswith("harmonypy==0.2.0")
    for name, env in m.install.environments.items():
        text = (e.adapter_dir / env.lockfile).read_text(encoding="utf-8")
        here = _pins_for(text, "windows-x64")
        if env.platforms and "windows-x64" not in env.platforms:
            assert not any("win32" in ln for ln in text.splitlines() if not ln.startswith("#")
                           and " ; " in ln), name
            continue
        linux = _pins_for(text, "linux-x64")
        assert here, name
        assert not any(n.startswith(("nvidia-", "triton", "cuequivariance")) for n in here), name
        if "torch" in linux:
            assert "win_amd64" in here["torch"], name
        # What it holds on Linux it holds on Windows, but Linux's own (Python's pexpect and
        # keyring backends, CUDA's kernels) and what the main lock already holds.
        linux_only = {"pexpect", "ptyprocess", "jeepney", "secretstorage", "xattr", "hf-xet",
                      "cffi", "pycparser", "cryptography", "uvloop", "gunicorn", "osqp",
                      "tiledbsoma-ml", "nvidia-nccl-cu13", "opt-einsum", "platformdirs"}
        missing = set(linux) - set(here) - linux_only
        missing = {n for n in missing if not n.startswith(("cuequivariance", "nvidia-"))}
        assert not missing, (name, sorted(missing))
    # The environments Windows installs: all but those whose packages or archives are Linux's (and
    # zellkonverter's, which goes with the pinned R, on Linux x86-64 alone).
    off = {n for n, env in m.install.environments.items()
           if env.platforms and "windows-x64" not in env.platforms}
    assert off == {"deeptools", "diffdock", "diffdock-cuda", "pytdc", "omero", "pufferlib",
                   "mageck", "pathml", "zellkonverter"}


# The skills whose packages, programs or images have no Windows build are not offered on
# Windows, and its page lists them; every other skill is, those of Linux x86-64 alone with a
# Windows build among them. Its non-free parts are offered there as everywhere.
def test_the_skills_without_a_windows_build_are_not_offered_there(monkeypatch):
    m = _entry().manifest
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    off = {s.name for s in m.pack.skills if not packs.offered_here(m, s)}
    assert off == WINDOWS_OFF_SKILLS
    assert {"rowan", "what-if-oracle", "deepspot-m"}.isdisjoint(off)
    both = {s.name for s in m.pack.skills if s.platforms == ("linux-x64", "windows-x64")}
    assert both == X64_ONLY_SKILLS - WINDOWS_OFF_SKILLS
    assert {"esm", "phylogenetics", "tellurium", "torchdrug", "pyopenms",
            "molecular-dynamics"} <= both
    groups = packs.platform_skills(m)
    assert {tuple(g["platforms"]): g["here"] for g in groups} == {
        ("linux-x64", "windows-x64"): True, ("linux-x64", "linux-arm64"): False,
        ("linux-x64",): False}
    shown = {n for g in groups if not g["here"] for n in g["skills"]}
    assert shown == WINDOWS_OFF_SKILLS
    # Each service skill offered there has its environment installed there.
    for skill, (env, _mod) in SERVICE_ENVS.items():
        if skill not in off:
            assert install.platform_key() in (m.install.environments[env].platforms
                                              or m.platforms), skill


# The brief names each environment's programs where this computer keeps them: Scripts and .exe
# on Windows, bin elsewhere; on Windows it says which skills are not offered and that no
# container daemon is there, and keeps Linux's container instructions and the rows of the
# skills not offered there out.
@pytest.mark.parametrize("plat", ["win32", "linux"])
def test_its_brief_names_each_environments_programs_here(tmp_path, monkeypatch, plat):
    e = _entry()
    monkeypatch.setattr(packs, "tools", lambda pack: (tmp_path / "inst", ()))
    monkeypatch.setattr(sys, "platform", plat)
    text = packs.brief(e, tmp_path / "out", tmp_path / "ws")
    root = (tmp_path / "inst").as_posix()
    if plat == "win32":
        assert f"`{root}/envs/adaptyv/Scripts/python.exe`" in text
        assert f"`{root}/envs/dnanexus/Scripts/dx.exe`" in text
        assert "/bin/python" not in text and "{bin}" not in text and "{exe}" not in text
        assert "No containers here" in text and "**Containers**" not in text
        assert "Copy-Item $env:LATCH_TOKEN_FILE" in text and "ln -sf" not in text
        assert "pysam, cellxgene-census" in text
        assert not any(f"envs/{n}/" in text for n in ("deeptools", "pytdc", "mageck", "pathml",
                                                      "pufferlib", "omero", "diffdock", "nfcore"))
        assert "relion/bin" not in text and "| pacsomatic |" not in text
    else:
        assert f"`{root}/envs/adaptyv/bin/python`" in text
        assert f"`{root}/envs/dnanexus/bin/dx`" in text
        assert "No containers here" not in text and "**Containers**" in text
        assert "ln -sf" in text and "Scripts" not in text
        assert f"`{root}/envs/mageck/bin/mageck`" in text and "| pacsomatic |" in text


# paperzilla's sign-in names pz as Linux does ({install}/pz/pz); on Windows it runs pz's
# Windows build, pz.exe, as a pack's tool of that name does.
def test_paperzilla_signs_in_with_pzs_windows_build(tmp_path, monkeypatch):
    from harness.entries import vendor_signins

    inst = tmp_path / "inst"
    (inst / "pz").mkdir(parents=True)
    (inst / "pz" / "pz.exe").write_bytes(b"MZ")
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(sys, "platform", "win32")
    got = vendor_signins.launch(_entry(), "signin")
    assert Path(got["argv"][0]) == inst / "pz" / "pz.exe" and got["argv"][1:] == ["login"]
    assert got["env"]["PZ_TOKENS_PATH"].endswith("tokens.json")
    # Where the program is there by its own name (Linux's build), it is run by that name.
    (inst / "pz" / "pz").write_bytes(b"\x7fELF")
    monkeypatch.setattr(sys, "platform", "linux")
    assert Path(vendor_signins.launch(_entry(), "signin")["argv"][0]) == inst / "pz" / "pz"


# An environment's preloaded libraries (histolab's and pathml's OpenSlide, tellurium's
# libpython) are Linux's: on Windows nothing is written, as a package there finds its DLLs
# itself; elsewhere its .pth loads each by its full path.
def test_nothing_is_preloaded_on_windows(tmp_path, monkeypatch):
    env = tmp_path / "env"
    for site in (env / "Lib" / "site-packages", env / "lib" / "python3.12" / "site-packages"):
        site.mkdir(parents=True)
    libs = ("{site}/openslide_bin/libopenslide.so.1",)
    monkeypatch.setattr(sys, "platform", "win32")
    install._preload_in(env, libs)
    assert not list(env.rglob(install.PRELOAD_PTH))
    monkeypatch.setattr(sys, "platform", "linux")
    install._preload_in(env, libs)
    (pth,) = env.rglob(install.PRELOAD_PTH)
    assert "libopenslide.so.1" in pth.read_text(encoding="utf-8")
