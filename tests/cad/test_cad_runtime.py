# tests/cad/test_cad_runtime.py
# Purpose: Checks the CAD tools' setup and preflight: installed by every ./setup.sh, ready / not installed / broken, the installer's refusals and the licence scan.
# Used by: pytest (scripts/run_tests.py collects it).
# The preflight states are made with stand-in folders (an empty toolchains folder, a folder
# whose Python cannot run the kernel, one without the viewer) and, for "ready" and the
# licence scan, the real installed CAD tools (the `cad` fixture: skipped without them, failed
# with HASKAP_CAD_TESTS set). The declared policy permits upstream weak-copyleft and font cases;
# plain strong copyleft and unknown items must still be found. Nothing is downloaded or built here.

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

ROOT = Path(__file__).resolve().parents[2]
_TEXT = "import build123d\nprint('Text:', build123d.Text('A', 5).wrapped is not None)\n"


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


# Not installed: the preflight says so and that ./setup.sh repairs the installation; the setup
# page and `setup status` show the same. Wheel installation has no compiler/header prerequisite.
def test_not_installed_says_what_to_run(monkeypatch, tmp_path):
    from harness import install
    from harness.cad import runtime

    _empty_toolchains(monkeypatch, tmp_path)
    pre = runtime.preflight()
    assert pre["state"] == "not_installed", pre
    assert pre["detail"].startswith("CAD tools: not installed. Run ./setup.sh to repair the "
                                    "installation."), pre["detail"]
    assert pre["fix"] == "./setup.sh"
    assert "compiler" not in pre["detail"] and "Python.h" not in pre["detail"]
    assert not hasattr(runtime, "missing_compilers") and not hasattr(runtime, "missing_headers")
    [c] = [c for c in install.components() if c.id == "cad"]
    assert (c.state, c.required, c.installable) == ("missing", False, True)
    assert c.detail.startswith("Not installed. Run ./setup.sh to repair"), c.detail
    assert "when asked" not in c.feature and "opt_in" not in c.view()


# Broken: a folder marked installed whose Python cannot run the kernel, or without the viewer,
# is "broken" with the reason and the command that installs it again; never "ready".
def test_a_broken_installation_says_why(monkeypatch, tmp_path):
    from harness.cad import runtime

    _empty_toolchains(monkeypatch, tmp_path)
    _stand_in("ImportError: libTKBRep.so: cannot open shared object file", 1)
    pre = runtime.preflight()
    assert pre["state"] == "broken", pre
    assert pre["detail"].startswith("CAD tools: broken (its Python could not use the kernel")
    assert "cannot open shared object file" in pre["detail"]
    assert pre["fix"] == "./setup.sh install cad"
    runtime._PROBED.clear()
    _empty_toolchains(monkeypatch, tmp_path / "second")
    _stand_in("unused", 0, viewer=False)
    assert runtime.preflight()["detail"].startswith("CAD tools: broken (the viewer files")


# Ready: the installed CAD tools run the kernel, satisfy the declared policy, keep upstream
# fonts and notice texts, and can draw Text with the bundled font.
def test_the_installed_cad_tools_are_ready_and_satisfy_the_declared_policy(cad):
    import json

    from harness.cad import licences, runtime

    pre = runtime.preflight()
    assert pre["state"] == "ready" and pre["detail"] == "CAD tools: ready."
    expected = {"build123d": "0.13.0", "cadquery-ocp-novtk": "8.0.1.1.0",
                "bd-warehouse": "0.4.0", "numpy": "2.5.4"}
    assert {k: pre["versions"][k] for k in expected} == expected
    meta = runtime.info(cad.home)
    assert licences.scan(cad.home, meta["viewer_licences"]) == []
    assert meta["viewer_licences"] == {"n8ao": "ISC", "postprocessing": "Zlib", "three": "MIT",
                                       "three-cad-viewer": "MIT"}
    site = next(cad.home.glob("python/lib/python3*/site-packages"))
    assert any(p.suffix.lower() in licences.FONT_SUFFIXES for p in site.rglob("*") if p.is_file())
    notices = json.loads((cad.home / "licences" / "notices.json").read_text())
    assert notices["policy"] == licences.POLICY_FILE and notices["components"]
    assert all(row["texts"] for row in notices["components"])
    probe = subprocess.run([str(cad.python), "-I", "-c", _TEXT],
                           capture_output=True, text=True, timeout=120, check=False)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.splitlines()[0] == "Text: True"


# The declared policy permits upstream weak copyleft, runtime exceptions, OFL fonts and the
# numerical native libraries. Plain GPL/AGPL, unknown declarations and unknown native libs fail.
def test_the_licence_scan_enforces_the_declared_upstream_policy(tmp_path):
    import json

    from harness.cad import licences

    site = tmp_path / "python" / "lib" / "python3.12" / "site-packages"
    declarations = {
        "fake-1.0": "GPL-3.0-only",
        "unknown-1.0": "LicenseRef-Unknown",
        "weak-1.0": "LGPL-2.1-or-later",
        "runtime-1.0": "GPL-3.0-only WITH GCC-exception-3.1",
        "ok-1.0": "MIT",
    }
    for name, expression in declarations.items():
        dist = site / f"{name}.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            f"Metadata-Version: 2.4\nName: {name}\nLicense-Expression: {expression}\n")
    (site / "weak-1.0.dist-info" / "LICENSE").write_text("GNU LESSER GENERAL PUBLIC LICENSE\n")
    (site / "weak-1.0.dist-info" / "NOTICE").write_text("Mozilla Public License 2.0\n")
    (site / "weak-1.0.dist-info" / "FONT-LICENSE").write_text("SIL OPEN FONT LICENSE\n")
    (site / "runtime-1.0.dist-info" / "LICENSE").write_text(
        "GCC RUNTIME LIBRARY EXCEPTION\n\nGNU GENERAL PUBLIC LICENSE\n")
    (site / "ok-1.0.dist-info" / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE\n")
    (site / "ok-1.0.dist-info" / "AGPL").write_text("GNU AFFERO GENERAL PUBLIC LICENSE\n")
    (site / "numpy.libs").mkdir()
    for name in ("libquadmath-2284e583.so.0.0.0", "libgfortran.so.5", "libopenblas.so.0"):
        (site / "numpy.libs" / name).write_bytes(b"\x7fELF")
    (site / "occ").mkdir()
    (site / "occ" / "libTKernel.so.8.0.1").write_bytes(b"\x7fELF")
    (site / "occ" / "liboccCustom.so").write_bytes(b"\x7fELF")
    (site / "fonts").mkdir()
    (site / "fonts" / "Lato-Regular.ttf").write_bytes(b"\0\1\0\0")
    found = " | ".join(licences.scan(tmp_path, {"viewer-x": "GPL-3.0-only"}))
    for part in ("fake-1.0.dist-info declares the licence GPL-3.0-only",
                 "unknown-1.0.dist-info declares the licence LicenseRef-Unknown",
                 "ok-1.0.dist-info/LICENSE holds a GNU GENERAL PUBLIC LICENSE text",
                 "ok-1.0.dist-info/AGPL holds a GNU AFFERO GENERAL PUBLIC LICENSE text",
                 "liboccCustom.so is a native library outside the declared policy",
                 "viewer package viewer-x"):
        assert part in found, part
    for allowed in ("weak-1.0.dist-info declares", "runtime-1.0.dist-info declares",
                    "GNU LESSER GENERAL PUBLIC LICENSE", "Mozilla Public License",
                    "SIL OPEN FONT LICENSE", "libquadmath", "libgfortran", "libopenblas",
                    "libTKernel.so.8.0.1", "Lato-Regular.ttf"):
        assert allowed not in found, allowed
    assert not licences.forbidden_library("libTKBRep")
    assert licences.forbidden_library("liboccCustom")

    notices = json.loads(licences.write_notices(tmp_path, {"viewer-x": "GPL-3.0-only"}).read_text())
    runtime = next(row for row in notices["components"] if row["name"] == "runtime-1.0")
    assert runtime["licences"] == ["GCC-exception-3.1", "GPL-3.0-only"]
    assert runtime["texts"] and all((tmp_path / path).is_file() for path in runtime["texts"])
    assert any(row["name"] == "viewer-x" for row in notices["components"])


# The installer consumes only the complete hash-pinned wheel lock (no source-build or compiler
# path), and a download whose sha256 differs is refused without keeping it.
def test_the_installer_uses_the_wheel_lock_and_refuses_a_bad_download(tmp_path):
    from harness.cad import install as cad_install
    from harness.cad import runtime
    from harness.runtime.toolchain_install import InstallError

    declared = runtime.declared()
    assert declared["requirements"] == "config/cad/requirements.txt"
    lock = (ROOT / declared["requirements"]).read_text()
    for name, version in (("build123d", "0.13.0"), ("cadquery-ocp-novtk", "8.0.1.1.0"),
                          ("bd-warehouse", "0.4.0"), ("numpy", "2.5.4")):
        assert f"{name}=={version}" in lock
    source = Path(cad_install.__file__).read_text()
    assert '"--require-hashes", "--only-binary", ":all:", "-r"' in source
    assert "missing_compilers" not in source and "missing_headers" not in source
    blob = tmp_path / "numpy-2.5.4.tar.gz"
    blob.write_bytes(b"not the pinned numpy")
    with pytest.raises(InstallError, match="not the pinned"):
        cad_install._fetch(blob.as_uri(), "0" * 64, tmp_path / "downloads")
    assert not [p for p in (tmp_path / "downloads").rglob("*") if p.is_file()]


# Makes a stand-in CAD tools folder whose Python answers the preflight's kernel check as the
# real one does (a unit box of volume 6, valid), so the folder counts as ready.
def _ready_stand_in() -> Path:
    from harness.cad import reference, runtime

    home = _stand_in("", 0)
    (home / "python" / "bin" / "python").write_text(
        "#!/bin/sh\necho '{\"numpy\": \"2.5.4\", \"build123d\": \"0.13.0\", \"volume\": 6.0, "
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
    # The popular catalog entries a default run installs: not by this test.
    monkeypatch.setattr(setup_cli, "install_entries", lambda names: 0)
    args = SimpleNamespace(required_only=True, no_start=True)
    assert setup_cli._run(args) == 0
    assert asked == [], "--required-only installs only what Haskap cannot start without"
    args = SimpleNamespace(required_only=False, no_start=True)
    assert setup_cli._run(args) == 0
    assert "cad" in asked and asked[0] == "node", asked
    first = capsys.readouterr().out
    assert "  CAD tools (The Design a CAD part workflow) ..." in first and "cad installed" in first
    assert "ok  CAD tools (The Design a CAD part workflow)" in first, first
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
