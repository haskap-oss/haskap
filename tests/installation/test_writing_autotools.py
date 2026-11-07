# tests/installation/test_writing_autotools.py
# Purpose: Checks the writing tools' autotools build environment: on Linux the gnulib "%n
#   directive" configure probes are answered from the autoconf cache (glibc 2.37+ fortify
#   aborts the probe programs), and a Mac's configure environment stays untouched.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path

from harness.writing import install as winstall


def _as(monkeypatch, system: str) -> None:
    real = os.uname()
    fake = os.uname_result((system, real.nodename, real.release, real.version, real.machine))
    monkeypatch.setattr(os, "uname", lambda: fake)


def _archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        info = tarfile.TarInfo("tool-1/configure")
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(b"#!/bin/sh\n"))
    return buf.getvalue()


# Returns: the environment each recorded command ran with, keyed by its step name; the
#   installation step also plants the tool's executable, as the real make install would.
def _stubbed(monkeypatch, home: Path) -> dict[str, dict[str, str]]:
    seen: dict[str, dict[str, str]] = {}

    def command(argv, *, cwd, env, step, timeout):
        seen[step] = env
        if step.endswith("installation"):
            (home / "bin").mkdir(parents=True, exist_ok=True)
            (home / "bin" / "bison").write_text("#!/bin/sh\n")

    monkeypatch.setattr(winstall, "_download", lambda url, sha, limit: _archive())
    monkeypatch.setattr(winstall, "_command", command)
    return seen


def _build(monkeypatch, tmp_path, system: str) -> dict[str, dict[str, str]]:
    _as(monkeypatch, system)
    home = tmp_path / "home"
    seen = _stubbed(monkeypatch, home)
    winstall._autotools(home, {"url": "https://example.org/bison-1.tar.xz", "sha256": "0" * 64}, "bison")
    return seen


# The configure run of M4/Bison/Flex on Linux carries the cached "no" for every printf-family
#   "%n directive" probe, so none of those probe programs (which glibc's fortify layer aborts)
#   is built or run; the build and install commands see the same answers.
def test_linux_configure_answers_the_n_directive_probes_from_the_cache(monkeypatch, tmp_path):
    seen = _build(monkeypatch, tmp_path, "Linux")
    configure = seen["bison configuration"]
    for name in winstall.NO_N_DIRECTIVE:
        assert configure[name] == "no"
    assert configure["gl_cv_func_printf_directive_n"] == "no"
    assert configure["gl_cv_func_snprintf_directive_n"] == "no"
    assert configure["PATH"].startswith(str(tmp_path / "home" / "bin"))
    assert configure["M4"] == str(tmp_path / "home" / "bin" / "m4")


# A Mac's gcc/clang never fortifies printf by default, so its configure keeps running every
#   probe itself: no cached answer may reach it.
def test_mac_configure_environment_is_untouched(monkeypatch, tmp_path):
    seen = _build(monkeypatch, tmp_path, "Darwin")
    for name in winstall.NO_N_DIRECTIVE:
        assert name not in seen["bison configuration"]
