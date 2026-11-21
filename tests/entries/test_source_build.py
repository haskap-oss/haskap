# tests/entries/test_source_build.py
# Purpose: Checks building a release installation's program from its pinned source
#   (manifest install.builds, harness.entries.source_build): a build's manifest is refused
#   when it names a program by path, a setting that changes where programs come from, or
#   nothing it makes; its builds are part of the installation's pin; its sandbox has no
#   network, binds the installation at the path it will have, hides the computer's own
#   compilers and gives only the build's own settings; and, where Trail of Bits Skills is
#   installed, the real sandbox builds AFL++ 5.03c from its pinned source on the pack's own
#   LLVM, its own build check (an afl-cc program's instrumentation seen by afl-showmap)
#   passing, and installs afl-fuzz and afl-clang-fast.
# Used by: pytest (scripts/run_tests.py collects it). The real build runs where the pack is
#   installed (`harness entries install trail-of-bits-skills`), a sandbox can start and
#   AFL++'s source archive can be fetched.

from __future__ import annotations

import shutil
import subprocess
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
        (work / "out" / "x").write_text("")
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


def test_a_build_that_makes_nothing_is_refused(tmp_path, monkeypatch):
    if shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not installed")
    (tmp_path / "work" / "src").mkdir(parents=True)
    monkeypatch.setattr(source_build.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    with pytest.raises(install.InstallError, match="did not make out/x"):
        source_build.build(_tob(), _build(), tmp_path / "work", tmp_path / "dest",
                           tmp_path / "scratch")


def _installed_tob() -> Path | None:
    root = install.install_dir(_tob()).parent
    if not root.is_dir():
        return None
    for d in sorted(root.iterdir()):
        if (d / "llvm/bin/llvm-config").is_file() and (d / "sysroot/usr/bin/make").is_file():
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
    for part in ("llvm", "sysroot"):
        (work / part).symlink_to(have / part)
    b = m.install.builds["linux-x64"][0]
    source_build.build(_tob(), b, work, dest, tmp_path / "scratch", extra_ro=(have,))
    for made in b.makes:
        assert (work / made).exists(), made
    # It records its own place as the installation's (where afl-cc finds its runtime).
    assert str(dest / "aflplusplus") in (work / "aflplusplus/bin/afl-cc").read_bytes().decode(
        "latin-1")
