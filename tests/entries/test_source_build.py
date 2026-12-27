# tests/entries/test_source_build.py
# Purpose: Checks building a release installation's program from its pinned source
#   (manifest install.builds, harness.entries.source_build): a build's manifest is refused
#   when it names a program by path, a setting that changes where programs come from, or
#   nothing it makes; its builds are part of the installation's pin; its sandbox has no
#   network, binds the installation at the path it will have, hides the computer's own
#   compilers and gives only the build's own settings; a link the build leaves leading out of
#   the installation is refused; on Windows a program it made loses the sandbox's low
#   integrity label; and, where Trail of Bits Skills is
#   installed, the real sandbox builds AFL++ 5.03c from its pinned source on the pack's own
#   LLVM, its own build check (an afl-cc program's instrumentation seen by afl-showmap)
#   passing, and installs afl-fuzz and afl-clang-fast; and Game Dev Skills' selene for Linux ARM
#   is built offline from its pinned source and the 176 crates of its Cargo.lock with the
#   pack's Rust and the pinned Zig (the same recipe run here on x86-64, the selene it makes
#   linting a Lua file).
# Used by: pytest (scripts/run_tests.py collects it). The real build runs where the pack is
#   installed (`harness entries install trail-of-bits-skills`), a sandbox can start and
#   AFL++'s source archive can be fetched.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.entries import install, manifest, registry, source_build


def _build(**kw) -> manifest.Build:
    base = {"name": "x", "source": "src", "steps": [["make"]], "makes": ["out/x"]}
    return manifest.Build(**{**base, **kw})


def test_a_build_names_its_programs_by_name_and_what_it_makes():
    assert _build().steps == (("make",),)
    with pytest.raises(ValidationError):
        _build(steps=[["/usr/bin/make"]])
    with pytest.raises(ValidationError):
        _build(makes=[])
    with pytest.raises(ValidationError):
        _build(source="../elsewhere")
    with pytest.raises(ValidationError):
        _build(toolchains=["gcc"])
    for name in ("PATH", "LD_LIBRARY_PATH", "HOME", "HASKAP_X", "PYTHONPATH"):
        with pytest.raises(ValidationError):
            _build(env={name: "x"})


def _tob() -> registry.Entry:
    e = registry.get("trail-of-bits-skills")
    assert e is not None
    return e


def test_trail_of_bits_builds_afl_on_linux_and_the_builds_pin_it():
    m = _tob().manifest
    assert set(m.install.builds) == {"linux-x64", "linux-arm64"}
    afl = m.install.builds["linux-x64"][0]
    assert afl.name == "AFL++ 5.03c" and "aflplusplus/bin/afl-fuzz" in afl.makes
    assert afl.env["LLVM_CONFIG"] == "{install}/llvm/bin/llvm-config"
    for plat in ("linux-x64", "linux-arm64"):
        src = [d for d in m.install.extra[plat] if d.to == "aflplusplus-src"]
        assert len(src) == 1 and "/v5.03c.tar.gz" in src[0].url
    # A changed build is another installation.
    before = install.lock_sha256(_tob())
    changed = m.model_copy(update={"install": m.install.model_copy(update={"builds": {}})})
    assert install.lock_sha256(registry.Entry(manifest=changed, adapter_dir=_tob().adapter_dir,
                                              source_dir=_tob().source_dir)) != before


def test_its_sandbox_has_no_network_and_hides_the_computers_compilers(tmp_path, monkeypatch):
    if shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not installed")
    work, dest = tmp_path / "work", tmp_path / "dest"
    (work / "src").mkdir(parents=True)
    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        (work / "out").mkdir(exist_ok=True)
        (work / "out" / "x").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(source_build.subprocess, "run", fake_run)
    b = _build(env={"CC": "clang", "PREFIX": "{install}/out"}, path=("llvm/bin",))
    source_build.build(_tob(), b, work, dest, tmp_path / "scratch")
    cmd = seen[0]
    opts = cmd[:cmd.index("--")]
    assert "--unshare-net" in opts and "--clearenv" in opts
    assert ["--bind", str(work), str(dest)] in [opts[i:i + 3] for i in range(len(opts))]
    assert cmd[cmd.index("--chdir") + 1] == str(dest / "src")
    env = {opts[i + 1]: opts[i + 2] for i in range(len(opts)) if opts[i] == "--setenv"}
    assert env["CC"] == "clang" and env["PREFIX"] == str(dest / "out")
    assert env["PATH"].startswith(str(dest / "llvm/bin") + ":")
    import os

    real_cc = os.path.realpath("/usr/bin/cc")
    if os.path.isfile(real_cc) and real_cc.startswith("/usr/"):
        hidden = [opts[i + 2] for i in range(len(opts)) if opts[i] == "--ro-bind"
                  and opts[i + 1].endswith("/empty")]
        assert real_cc in hidden


# On Windows its sandbox (an AppContainer) shows a folder only where it is: the build sees its
# installation where it is being made, with no network, Windows' system folder on its PATH and
# its programs started by their paths there; Windows has no form for clearing the environment.
@pytest.mark.skipif(sys.platform != "win32", reason="checks the Windows sandbox's form")
def test_on_windows_it_builds_where_the_installation_is_made(tmp_path, monkeypatch):
    work, dest = tmp_path / "work", tmp_path / "dest"
    (work / "src").mkdir(parents=True)
    (work / "llvm" / "bin").mkdir(parents=True)
    (work / "llvm" / "bin" / "make.exe").write_bytes(b"")
    seen: list = []

    def fake_argv(layout, inner, *, missing):
        seen.append((layout, list(inner)))
        return ["launch"]

    def fake_run(cmd, **kw):
        seen.append(kw["env"])
        (work / "out").mkdir(exist_ok=True)
        (work / "out" / "x").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(source_build.jail, "argv", fake_argv)
    monkeypatch.setattr(source_build.subprocess, "run", fake_run)
    b = _build(env={"CC": "clang", "PREFIX": "{install}/out"}, path=("llvm/bin",))
    source_build.build(_tob(), b, work, dest, tmp_path / "scratch")
    (layout, inner), start = seen
    mounts = list(layout.mounts)
    assert ("--clearenv",) not in mounts and ("--unshare-net",) in mounts
    assert ("--bind", str(work), str(work)) in mounts
    assert layout.chdir == work / "src"
    env = {m[1]: m[2] for m in mounts if m[0] == "--setenv"}
    assert env["CC"] == "clang" and Path(env["PREFIX"]) == work / "out"
    assert Path(env["PATH"].split(os.pathsep)[0]) == work / "llvm" / "bin"
    (program,) = inner
    assert os.path.samefile(program, work / "llvm" / "bin" / "make.exe")
    assert "SYSTEMROOT" in {k.upper() for k in start}


# The real Windows sandbox runs each step of a build in turn, each seeing what the one before
# made.
@pytest.mark.skipif(sys.platform != "win32", reason="the Windows sandbox")
def test_the_real_windows_sandbox_runs_every_step_of_a_build(tmp_path):
    from harness.platform.windows import windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    steps = [["cmd", "/c", "mkdir ..\\out && echo one> ..\\out\\a"],
             ["cmd", "/c", "copy ..\\out\\a ..\\out\\x"]]
    source_build.build(_tob(), _build(steps=steps), work, tmp_path / "dest",
                       tmp_path / "scratch")
    assert (work / "out" / "x").read_text(encoding="utf-8").strip() == "one"


def test_a_build_that_makes_nothing_is_refused(tmp_path, monkeypatch):
    if shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not installed")
    (tmp_path / "work" / "src").mkdir(parents=True)
    monkeypatch.setattr(source_build.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    with pytest.raises(install.InstallError, match="did not make out/x"):
        source_build.build(_tob(), _build(), tmp_path / "work", tmp_path / "dest",
                           tmp_path / "scratch")


@pytest.mark.parametrize("planted,ok", [
    ({"out/lib.so": "x"}, True),                              # a library's soname link
    ({"marker": "../../outside/victim"}, False),
    ({"venv": "/tmp"}, False),
    ({"out/deep": "../.."}, False),
])
def test_a_link_the_build_leaves_leading_out_of_the_installation_is_refused(
        tmp_path, monkeypatch, planted, ok):
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)

    def fake_run(cmd, **kw):
        (work / "out").mkdir(exist_ok=True)
        (work / "out" / "x").write_text("", encoding="utf-8")
        for where, to in planted.items():
            (work / where).symlink_to(to)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(source_build.jail, "argv", lambda layout, argv, missing: argv)
    monkeypatch.setattr(source_build.subprocess, "run", fake_run)
    build = lambda: source_build.build(_tob(), _build(), work, tmp_path / "dest",
                                       tmp_path / "scratch")
    if ok:
        build()
    else:
        with pytest.raises(install.InstallError, match="a link that leads out"):
            build()


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")
def test_the_real_sandbox_s_link_leading_out_is_refused_and_one_inside_kept(tmp_path):
    for name, link, ok in (("inside", "x", True), ("out", "/etc", False)):
        work = tmp_path / name / "work"
        (work / "src").mkdir(parents=True)
        step = ["sh", "-c", f"mkdir -p ../out && : > ../out/x && ln -s {link} ../out/l"]
        build = _build(steps=[step])
        args = (_tob(), build, work, tmp_path / name / "dest", tmp_path / name / "scratch")
        if ok:
            source_build.build(*args)
            assert (work / "out" / "l").is_symlink()
        else:
            with pytest.raises(install.InstallError, match="out/l, a link that leads out"):
                source_build.build(*args)


# Puts the installed folder ``have`` at ``to`` as an installation has it, its files linked where
# they can be (a link to the folder itself would lead out of the build's, which is refused).
def _beside(have: Path, to: Path) -> None:
    def put(src, dst):
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    shutil.copytree(have, to, symlinks=True, copy_function=put)


def _installed_tob() -> Path | None:
    root = install.install_dir(_tob()).parent
    if not root.is_dir():
        return None
    for d in sorted(root.iterdir()):
        if (d / "llvm/bin/llvm-config").is_file() and (d / "make/bin/make").is_file():
            return d
    return None


# The real sandbox, offline: AFL++ 5.03c from its pinned source on the pack's LLVM. Its
# `make all` ends with its own build check (afl-cc's instrumentation seen by afl-showmap).
@pytest.mark.skipif(shutil.which("bwrap") is None or install.platform_key() != "linux-x64"
                    or _installed_tob() is None,
                    reason="Trail of Bits Skills (with LLVM) or bubblewrap is not installed")
def test_the_sandbox_builds_afl_from_its_pinned_source(tmp_path):
    have = _installed_tob()
    m = _tob().manifest
    src = next(d for d in m.install.extra["linux-x64"] if d.to == "aflplusplus-src")
    try:
        # From the installations' data store when it is there (checked), else fetched.
        got = install._stored(src, tmp_path, "")
    except Exception as exc:  # noqa: BLE001 - no network here: nothing to build from
        pytest.skip(f"AFL++'s source archive could not be fetched: {exc}")
    work, dest = tmp_path / "work", tmp_path / "dest"
    work.mkdir()
    with tarfile.open(got) as tar:
        tar.extractall(work / "unpacked", filter="data")
    (work / "unpacked" / "AFLplusplus-5.03c").rename(work / "aflplusplus-src")
    for part in ("llvm", "make"):
        _beside(have / part, work / part)
    b = m.install.builds["linux-x64"][0]
    source_build.build(_tob(), b, work, dest, tmp_path / "scratch", extra_ro=(have,))
    for made in b.makes:
        assert (work / made).exists(), made
    # It records its own place as the installation's (where afl-cc finds its runtime).
    assert str(dest / "aflplusplus") in (work / "aflplusplus/bin/afl-cc").read_bytes().decode(
        "latin-1")


# The real sandbox, offline: OCaml 5.5.2 from its source on the pinned Zig, then ProVerif 2.05
# with it, which proves a tiny protocol's secrecy query.
@pytest.mark.skipif(shutil.which("bwrap") is None or install.platform_key() != "linux-x64"
                    or _installed_tob() is None,
                    reason="Trail of Bits Skills (with Make) or bubblewrap is not installed")
def test_the_sandbox_builds_ocaml_and_proverif_from_their_pinned_sources(tmp_path):
    have = _installed_tob()
    m = _tob().manifest
    work, dest = tmp_path / "work", tmp_path / "dest"
    work.mkdir()
    for to in ("ocaml-src", "proverif-src"):
        d = next(x for x in m.install.extra["linux-x64"] if x.to == to)
        try:
            got = install._stored(d, tmp_path, "")
        except Exception as exc:  # noqa: BLE001 - no network here: nothing to build from
            pytest.skip(f"{to}'s archive could not be fetched: {exc}")
        install._place(d, got, work)
    _beside(have / "make", work / "make")
    ocaml, proverif = m.install.builds["linux-x64"][1:3]
    for b in (ocaml, proverif):
        source_build.build(_tob(), b, work, dest, tmp_path / "scratch", extra_ro=(have,))
        for made in b.makes:
            assert (work / made).exists(), made
    pv = work / "proverif-src" / "proverif"
    (tmp_path / "p.pv").write_text(
        "free c: channel.\nfree s: bitstring [private].\nquery attacker(s).\n"
        "process out(c, s)\n", encoding="utf-8")
    from harness.runtime import jail

    dest.mkdir()
    cmd = jail.argv(jail.JailSpec(chdir=tmp_path, mounts=(
        ("--unshare-net",), ("--ro-bind", str(tmp_path), str(tmp_path)),
        ("--ro-bind", str(work), str(dest)))),
        [str(dest / "proverif-src" / "proverif"), str(tmp_path / "p.pv")],
        missing=RuntimeError("bwrap"))
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    assert pv.is_file() and "RESULT not attacker(s[]) is false." in out.stdout, (
        out.stdout[-2000:], out.stderr[-2000:])


def _gamedev() -> registry.Entry:
    e = registry.get("gamedev-skills")
    assert e is not None
    return e


# selene on Linux ARM: its source and every crate of its Cargo.lock pinned (each by the checksum
# the lock records), built offline with the pack's Rust and the pinned Zig.
def test_game_dev_skills_builds_selene_on_linux_arm_from_its_locked_crates():
    m = _gamedev().manifest
    b = m.install.builds["linux-arm64"][0]
    assert b.name == "selene 0.32.0" and b.makes == ("selene/selene",)
    assert b.toolchains == ("zig",) and b.path == ("rust/bin",)
    assert ["cargo", "build", "--release", "--locked", "--offline", "-p", "selene"] == list(
        b.steps[1])
    arm = m.install.extra["linux-arm64"]
    src = [d for d in arm if d.to == "selene-src"]
    assert len(src) == 1 and src[0].url.endswith("/selene/archive/refs/tags/0.32.0.tar.gz")
    crates = [d for d in arm if d.to == "selene-vendor"]
    assert len(crates) == 176 and all(
        d.url.startswith("https://static.crates.io/crates/") and d.unpack == "tar.gz"
        for d in crates)
    assert m.pack.platform_tools["linux-arm64"]["selene"] == "selene/selene"
    assert all("selene" not in x.name for x in m.install.builds["linux-x64"])


def _installed_gamedev() -> Path | None:
    root = install.install_dir(_gamedev()).parent
    if not root.is_dir():
        return None
    return next((d for d in sorted(root.iterdir()) if (d / "rust/bin/cargo").is_file()), None)


# The real sandbox, offline, runs selene's Linux ARM build on this computer (x86-64) with the
# pack's Rust for it, from the same pinned source and crates: what it builds lints a Lua file.
@pytest.mark.skipif(shutil.which("bwrap") is None or install.platform_key() != "linux-x64"
                    or _installed_gamedev() is None,
                    reason="Game Dev Skills (with Rust) or bubblewrap is not installed")
def test_the_sandbox_builds_selene_from_its_pinned_source_and_crates(tmp_path):
    have = _installed_gamedev()
    m = _gamedev().manifest
    work, dest = tmp_path / "work", tmp_path / "dest"
    work.mkdir()
    for d in (x for x in m.install.extra["linux-arm64"] if x.to in ("selene-src",
                                                                    "selene-vendor")):
        try:
            got = install._stored(d, tmp_path, "")
        except Exception as exc:  # noqa: BLE001 - no network here: nothing to build from
            pytest.skip(f"{d.url} could not be fetched: {exc}")
        install._place(d, got, work)
    _beside(have / "rust", work / "rust")
    b = m.install.builds["linux-arm64"][0]
    source_build.build(_gamedev(), b, work, dest, tmp_path / "scratch", extra_ro=(have,))
    selene = work / "selene" / "selene"
    assert selene.is_file()
    (tmp_path / "lint").mkdir()
    (tmp_path / "lint" / "a.lua").write_text("local unused = 1\nprint(undefined_global)\n", encoding="utf-8")
    out = subprocess.run([str(selene), "a.lua"], cwd=tmp_path / "lint", capture_output=True,
                         text=True, timeout=60, check=False)
    assert "unused_variable" in out.stdout and "undefined_variable" in out.stdout, out.stdout


# On Windows a program a build made in Windows' sandbox carries the low integrity label (and
# would run at low integrity, unable to write the folders it is given): each is replaced by
# Haskap's own copy, with its bytes and without the label; other files are left as they are.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' integrity labels")
def test_a_windows_build_s_programs_lose_the_sandbox_s_low_label(tmp_path):
    work = tmp_path / "work"
    (work / "bin").mkdir(parents=True)
    exe, data = work / "bin" / "tool.exe", work / "notes.txt"
    exe.write_bytes(b"MZ program")
    data.write_text("notes", encoding="utf-8")

    def label(p: Path) -> str:
        return subprocess.run(["icacls", str(p)], capture_output=True, text=True,
                              check=True).stdout

    for p in (exe, data):
        subprocess.run(["icacls", str(p), "/setintegritylevel", "low"], capture_output=True,
                       check=True)
        assert "Low Mandatory Level" in label(p)
    source_build._unlabelled_programs(work)
    assert "Low Mandatory Level" not in label(exe) and exe.read_bytes() == b"MZ program"
    assert "Low Mandatory Level" in label(data)
    assert sorted(p.name for p in work.rglob("*")) == ["bin", "notes.txt", "tool.exe"]
