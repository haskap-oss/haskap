# tests/cad/test_cad_runtime.py
# Purpose: Checks the CAD tools' setup and preflight: installed by every ./setup.sh, ready / not installed / broken, the installer's refusals and the licence scan.
# Used by: pytest (scripts/run_tests.py collects it).
# The preflight states are made with stand-in folders (an empty toolchains folder, a folder
# whose Python cannot run the kernel, one without the viewer) and, for "ready" and the
# licence scan, the real installed CAD tools (the `cad` fixture: skipped without them, failed
# with HASKAP_CAD_TESTS set). The scan must find nothing OCCT-, LGPL- or GPL-licensed in the
# installed tree, and must find each such part in a stand-in tree. ./setup.sh is run on a bare
# copy with a stand-in sudo, as tests/installation/test_setup_cli.py does. Nothing is
# downloaded or built here.

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

ROOT = Path(__file__).resolve().parents[2]
# Prints numpy's BLAS and LAPACK and what Text without a font raises.
_NO_BLAS_NO_FONT = ("import numpy, smlibpy\n"
                    "cfg = numpy.show_config(mode='dicts')['Build Dependencies']\n"
                    "print(cfg['blas'].get('name'), cfg['lapack'].get('name'))\n"
                    "try:\n    smlibpy.Text('A', 5)\nexcept Exception as e:\n"
                    "    print('Text:', type(e).__name__)\n")


# Points the toolchains folder at an empty one of the test's own.
# Returns: That folder.
def _empty_toolchains(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "toolchains"
    root.mkdir(parents=True)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    return root


# Makes a stand-in CAD tools folder for the declared pins: marked installed, with a Python that
# is a shell script printing python_says and exiting code, and the viewer files when viewer.
def _stand_in(python_says: str, code: int, *, viewer: bool = True) -> Path:
    from harness.cad import runtime
    from harness.runtime import toolchains

    home = runtime.home_dir()
    (home / "python" / "bin").mkdir(parents=True)
    py = home / "python" / "bin" / "python"
    py.write_text(f"#!/bin/sh\necho '{python_says}' >&2\nexit {code}\n")
    py.chmod(0o755)
    if viewer:
        (home / "viewer").mkdir()
        for name in runtime.VIEWER_FILES:
            (home / "viewer" / name).write_text("// viewer\n")
    (home / toolchains.MARKER).write_text(runtime.digest() + "\n")
    return home


# Not installed: the preflight says so and that ./setup.sh repairs the installation, adding what
# the build needs when the computer lacks it (a compiler, the C headers of Python); the setup page
# and `setup status` show the same.
def test_not_installed_says_what_to_run(monkeypatch, tmp_path):
    import sysconfig

    from harness import install
    from harness.cad import runtime

    _empty_toolchains(monkeypatch, tmp_path)
    pre = runtime.preflight()
    assert pre["state"] == "not_installed", pre
    assert pre["detail"].startswith("CAD tools: not installed. Run ./setup.sh to repair the "
                                    "installation."), pre["detail"]
    assert pre["fix"] == "./setup.sh"
    [c] = [c for c in install.components() if c.id == "cad"]
    assert (c.state, c.required, c.installable) == ("missing", False, True)
    assert c.detail.startswith("Not installed. Run ./setup.sh to repair"), c.detail
    assert "when asked" not in c.feature and "opt_in" not in c.view()
    import shutil

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None
                        if name in ("cc", "gcc", "c++", "g++") else real(name, *a, **k))
    monkeypatch.setattr(sysconfig, "get_paths", lambda *a, **k: {"include": str(tmp_path)})
    assert runtime.missing_headers() == ["Python.h"]
    pre = runtime.preflight()
    assert "a C and C++ compiler (sudo apt install gcc g++)" in pre["detail"], pre["detail"]
    assert "the C headers of Python (sudo apt install python3." in pre["detail"], pre["detail"]
    assert "./setup.sh installs them with apt" in pre["detail"] and pre["fix"] == "./setup.sh"


# Broken: a folder marked installed whose Python cannot run the kernel, or without the viewer,
# is "broken" with the reason and the command that installs it again; never "ready".
def test_a_broken_installation_says_why(monkeypatch, tmp_path):
    from harness.cad import runtime

    _empty_toolchains(monkeypatch, tmp_path)
    _stand_in("ImportError: libsmlib.so: cannot open shared object file", 1)
    pre = runtime.preflight()
    assert pre["state"] == "broken", pre
    assert pre["detail"].startswith("CAD tools: broken (its Python could not use the kernel")
    assert "cannot open shared object file" in pre["detail"]
    assert pre["fix"] == "./setup.sh install cad"
    runtime._PROBED.clear()
    _empty_toolchains(monkeypatch, tmp_path / "second")
    _stand_in("unused", 0, viewer=False)
    assert runtime.preflight()["detail"].startswith("CAD tools: broken (the viewer files")


# Ready: the installed CAD tools run the kernel; their tree holds only permissive components
# (no OCCT library, no libquadmath, libgfortran or OpenBLAS, no LGPL, GPL or OFL text, no font),
# numpy is built without BLAS, and Text has no bundled font.
def test_the_installed_cad_tools_are_ready_and_only_permissive(cad):
    from harness.cad import licences, runtime

    pre = runtime.preflight()
    assert pre["state"] == "ready" and pre["detail"] == "CAD tools: ready."
    assert pre["versions"]["smlibpy"] == "0.3.5" and pre["versions"]["numpy"] == "2.5.4"
    meta = runtime.info(cad.home)
    assert licences.scan(cad.home, meta["viewer_licences"]) == []
    assert meta["viewer_licences"] == {"n8ao": "ISC", "postprocessing": "Zlib", "three": "MIT",
                                       "three-cad-viewer": "MIT"}
    site = next(cad.home.glob("python/lib/python3*/site-packages"))
    assert not (site / "smlibpy" / "fonts").exists() and not (site / "smlibpy" / "mcp").exists()
    assert not list(site.glob("numpy.libs")), "a PyPI numpy wheel's bundled libraries"
    probe = subprocess.run([str(cad.python), "-I", "-c", _NO_BLAS_NO_FONT],
                           capture_output=True, text=True, timeout=120, check=False)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.splitlines()[0] in ("none none", "None None")
    assert probe.stdout.splitlines()[1].startswith("Text: ")


# The scan finds each kind of part that is not permissive in a stand-in tree: an LGPL
# distribution, libquadmath and an OCCT library, a GPL licence text and a font.
def test_the_licence_scan_finds_what_is_not_permissive(tmp_path):
    from harness.cad import licences

    site = tmp_path / "python" / "lib" / "python3.12" / "site-packages"
    (site / "fake-1.0.dist-info").mkdir(parents=True)
    (site / "fake-1.0.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: fake\nLicense-Expression: MIT AND LGPL-2.1-or-later\n")
    (site / "ok-1.0.dist-info").mkdir()
    (site / "ok-1.0.dist-info" / "METADATA").write_text(
        "Name: ok\nClassifier: License :: OSI Approved :: MIT License\n")
    (site / "ok-1.0.dist-info" / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE Version 3\n")
    (site / "numpy.libs").mkdir()
    (site / "numpy.libs" / "libquadmath-2284e583.so.0.0.0").write_bytes(b"\x7fELF")
    (site / "occ").mkdir()
    (site / "occ" / "libTKernel.so.8.0.1").write_bytes(b"\x7fELF")
    (site / "fonts").mkdir()
    (site / "fonts" / "Lato-Regular.ttf").write_bytes(b"\0\1\0\0")
    found = " | ".join(licences.scan(tmp_path, {"viewer-x": "GPL-3.0"}))
    for part in ("fake-1.0.dist-info declares the licence LGPL-2.1-or-later",
                 "ok-1.0.dist-info/LICENSE holds a GNU GENERAL PUBLIC LICENSE text",
                 "libquadmath-2284e583.so.0.0.0 is a library that is not permissive",
                 "libTKernel.so.8.0.1 is a library that is not permissive",
                 "Lato-Regular.ttf is a font file", "viewer package viewer-x"):
        assert part in found, part
    assert "ok-1.0.dist-info declares" not in found


# The installer refuses a source that is not the pinned one, a download whose sha256 differs
# (keeping nothing), and a computer without a compiler (naming the packages).
def test_the_installer_refuses_what_is_not_pinned(monkeypatch, tmp_path):
    from harness.cad import install as cad_install
    from harness.cad import runtime
    from harness.runtime.toolchain_install import InstallError

    src = tmp_path / "smlibpy-0.3.5"
    (src / "src" / "smlibpy" / "fonts").mkdir(parents=True)
    (src / "src" / "smlibpy" / "mcp").mkdir()
    (src / "pyproject.toml").write_text('license = "MIT AND Apache-2.0 AND GPL-3.0"\n')
    with pytest.raises(InstallError, match="pyproject.toml is not the pinned one"):
        cad_install._strip_smlibpy(src, ["src/smlibpy/fonts", "src/smlibpy/mcp"])
    with pytest.raises(InstallError, match="no folder src/smlibpy/nothing"):
        cad_install._strip_smlibpy(src, ["src/smlibpy/nothing"])
    blob = tmp_path / "numpy-2.5.4.tar.gz"
    blob.write_bytes(b"not the pinned numpy")
    with pytest.raises(InstallError, match="not the pinned"):
        cad_install._fetch(blob.as_uri(), "0" * 64, tmp_path / "downloads")
    assert not [p for p in (tmp_path / "downloads").rglob("*") if p.is_file()]
    _empty_toolchains(monkeypatch, tmp_path)
    monkeypatch.setattr(runtime, "missing_compilers", lambda: ["cc", "c++"])
    with pytest.raises(InstallError, match="run ./setup.sh, which installs them with apt "
                                           r"\(or: sudo apt install gcc g\+\+\)"):
        cad_install.install_cad()
    monkeypatch.setattr(runtime, "missing_compilers", list)
    monkeypatch.setattr(runtime, "missing_headers", lambda: ["Python.h"])
    with pytest.raises(InstallError, match="C headers of the Python Haskap runs on"):
        cad_install.install_cad()


# Makes a stand-in CAD tools folder whose Python answers the preflight's kernel check as the
# real one does (a unit box of volume 6, valid), so the folder counts as ready.
def _ready_stand_in() -> Path:
    from harness.cad import reference, runtime

    home = _stand_in("", 0)
    (home / "python" / "bin" / "python").write_text(
        "#!/bin/sh\necho '{\"numpy\": \"2.5.4\", \"smlibpy\": \"0.3.5\", \"volume\": 6.0, "
        "\"valid\": true}'\n")
    # The CAD reference the installer builds with them (an empty stand-in index).
    (home / reference.DIR).mkdir()
    (home / reference.DIR / reference.DB).write_bytes(b"")
    (home / reference.DIR / reference.MARKER).write_text(reference._key(home) + "\n")
    runtime._PROBED.clear()
    return home


# A default `setup run` (no option) installs the CAD tools with the other missing parts, as it
# installs the toolchains: the installer is a stand-in that makes a ready folder. `setup status`
# then lists them like the other installed parts (ok, what they are for); a second run finds them
# installed and installs nothing; --required-only installs none of these parts.
def test_a_default_setup_installs_the_cad_tools_and_status_lists_them(monkeypatch, tmp_path,
                                                                     capsys):
    from harness import install, setup_cli
    from harness.cad import runtime

    _empty_toolchains(monkeypatch, tmp_path)
    runtime._PROBED.clear()
    asked: list[str] = []

    # The stand-in installer: records the part and, for the CAD tools, makes a ready folder.
    def put(cid, **_):
        asked.append(cid)
        if cid == "cad":
            _ready_stand_in()
        return True, f"{cid} installed"

    monkeypatch.setattr(install, "install_component", put)
    args = SimpleNamespace(required_only=True, no_start=True)
    assert setup_cli._run(args) == 0
    assert asked == [], "--required-only installs only what Haskap cannot start without"
    args = SimpleNamespace(required_only=False, no_start=True)
    assert setup_cli._run(args) == 0
    assert "cad" in asked and asked[0] == "node", asked
    first = capsys.readouterr().out
    assert "  CAD tools (The CAD design workflow) ..." in first and "cad installed" in first
    assert "ok  CAD tools (The CAD design workflow)" in first, first
    asked.clear()
    assert setup_cli._run(args) == 0
    assert "cad" not in asked, "a second run finds the CAD tools installed"
    capsys.readouterr()
    assert setup_cli.cmd_status(SimpleNamespace(port=None, json=True)) == 0
    import json

    status = {c["id"]: c for c in json.loads(capsys.readouterr().out)["components"]}
    cad, node = status["cad"], status["node"]
    assert cad["state"] == "ready" and cad["installable"] and not cad["required"], cad
    assert set(cad) == set(node), "the same fields as a toolchain's: no opt-in"


# Every ./setup.sh asks apt for the C and C++ compiler the CAD tools are built with together with
# its other system packages (curl here, so nothing is downloaded), and refuses with the same words
# when the computer has no sudo; --required-only (no CAD tools built) does not ask for the
# compiler; --with-cad is no option.
@pytest.mark.parametrize("args", [[], ["--required-only"], ["--with-cad"], ["no-sudo"]])
def test_setup_sh_installs_the_compilers_with_apt(tmp_path, args):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    from tests.installation.test_setup_cli import _bare_checkout, _path_without

    root = _bare_checkout(tmp_path)
    path = _path_without(tmp_path, "cc", "c++", "curl")
    for cmd in ("cc", "c++", "gcc", "g++"):
        assert not (Path(path) / cmd).exists()
    asked = tmp_path / "sudo-asked"
    if args != ["no-sudo"]:
        sudo = Path(path) / "sudo"
        sudo.write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\n[ \"$1\" = -v ] && exit 0\nexit 1\n")
        sudo.chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh"), "--no-start",
                          *(a for a in args if a != "no-sudo")], cwd=tmp_path,
                         stdin=subprocess.DEVNULL, env={"PATH": path, "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 1, out.stdout + out.stderr
    if args == ["--with-cad"]:
        assert "Unknown option: --with-cad" in out.stderr and not asked.exists()
    elif args == ["--required-only"]:
        assert "Installing curl with apt" in out.stdout, out.stdout + out.stderr
        assert "gcc" not in out.stdout + out.stderr
    elif args == ["no-sudo"]:
        assert ("Installing curl gcc g++ needs sudo, which this computer does not have. As root, "
                "run\n  apt-get update && apt-get install -y curl gcc g++") in out.stderr, out.stderr
    else:
        assert "Installing curl gcc g++ with apt" in out.stdout, out.stdout + out.stderr
        assert asked.read_text().splitlines()[:2] == ["-v", "apt-get update -qq"]
    assert os.path.exists(root / "setup.sh")


# When .venv runs on a Python without its C headers (a system Python without its -dev package),
# ./setup.sh asks apt for them, as for its other system packages; with --required-only (no CAD
# tools built) it does not. uv and .venv are stand-ins that are found installed, so nothing is
# downloaded; the stand-in Python has no Python.h.
@pytest.mark.parametrize("args", [[], ["--required-only"]])
def test_setup_sh_installs_the_python_headers_the_cad_build_needs(tmp_path, args):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    import yaml

    from harness.runtime import toolchains
    from tests.installation.test_setup_cli import _bare_checkout, _path_without

    root = _bare_checkout(tmp_path)
    path = _path_without(tmp_path)
    import shutil

    for name in ("true", "tr", "realpath"):
        (Path(path) / name).symlink_to(shutil.which(name))
    uv = yaml.safe_load((root / "config/toolchains.yaml").read_text())["uv"]
    home = tmp_path / "toolchains" / f"uv-{uv['version']}-{toolchains.machine()}-linux"
    (home / uv["binary"]).parent.mkdir(parents=True)
    (home / uv["binary"]).write_text("#!/bin/sh\nexit 0\n")
    (home / uv["binary"]).chmod(0o755)
    (home / ".haskap-sha256").write_text(uv["sha256"] + "\n")
    py = root / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\ncase \"$*\" in *Python.h*) exit 1 ;; esac\nexit 0\n")
    py.chmod(0o755)
    asked = tmp_path / "sudo-asked"
    sudo = Path(path) / "sudo"
    sudo.write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\n[ \"$1\" = -v ] && exit 0\nexit 1\n")
    sudo.chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh"), "--no-start", *args], cwd=tmp_path,
                         stdin=subprocess.DEVNULL,
                         env={"PATH": path, "HOME": str(tmp_path / "home"),
                              "HASKAP_TOOLCHAINS": str(tmp_path / "toolchains")},
                         capture_output=True, text=True, timeout=60, check=False)
    said = out.stdout + out.stderr
    assert "uv 0" in said and ": installed" in said, said
    if args:
        assert "python3.12-dev" not in said and not asked.exists(), said
    else:
        assert out.returncode == 1 and "Installing python3.12-dev with apt" in out.stdout, said
        assert asked.read_text().splitlines()[:2] == ["-v", "apt-get update -qq"]
