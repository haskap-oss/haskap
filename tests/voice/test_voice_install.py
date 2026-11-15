# tests/voice/test_voice_install.py
# Purpose: Checks voice input's pins and installer: every wheel and model file pinned by sha256, downloads refused when they differ, the licence check, and the installed folder.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Downloads are tried against file:// URLs in this test's folder; nothing is fetched from the
# network. The tests marked `installed` read the real installed folder, where it exists.

from __future__ import annotations

import hashlib
import json
import re

import pytest

from harness.paths import harness_root
from harness.runtime import toolchain_install, toolchains
from harness.runtime.toolchain_install import InstallError
from harness.voice import install, runtime

INSTALLED = runtime.find()
installed = pytest.mark.skipif(INSTALLED is None, reason="voice input is not installed here "
                                                         "(./setup.sh install voice)")


# The voice section pins the engine's lock, the model's revision and every file by size and
# sha256, and names the model's licence; setup can install it by name.
def test_voice_is_pinned_and_installable():
    decl = runtime.declared()
    assert re.fullmatch(r"[0-9a-f]{40}", decl["model"]["revision"])
    assert decl["model"]["licence"] == "MIT" and decl["engine"]["licence"] == "Apache-2.0"
    files = install.wanted(decl)
    assert len(files) == 4
    for _folder, _name, url, size, sha256 in files:
        assert url.startswith(decl["model"]["source"] + "/resolve/" + decl["model"]["revision"])
        assert size > 0 and re.fullmatch(r"[0-9a-f]{64}", sha256)
    assert toolchain_install.INSTALLERS["voice"] is toolchain_install.install_voice


# Every requirement in the engine's lock is pinned to one version with at least one sha256.
def test_the_engine_lock_pins_every_wheel_by_hash():
    text = (harness_root() / runtime.declared()["requirements"]).read_text()
    reqs = [b for b in re.split(r"\n(?=[a-z])", text.split("\n\n")[-1]) if "==" in b]
    for line in [ln for ln in text.splitlines() if "==" in ln]:
        assert re.match(r"[a-z0-9-]+==[\d.]+ \\$", line), line
    assert {r.split("==")[0] for r in reqs} == {"sherpa-onnx", "sherpa-onnx-core"}
    assert all("--hash=sha256:" in r for r in reqs)


# A section missing a file's digest is refused before anything is downloaded.
def test_an_incomplete_pin_is_refused():
    decl = runtime.declared()
    decl["model"]["files"]["decoder"].pop("sha256")
    with pytest.raises(InstallError, match="does not pin every model file"):
        install.wanted(decl)


# A download is kept only when it has the pinned size and sha256; otherwise it is removed.
def test_fetch_keeps_only_the_pinned_bytes(tmp_path):
    src = tmp_path / "model.onnx"
    src.write_bytes(b"weights" * 1000)
    good = hashlib.sha256(src.read_bytes()).hexdigest()
    dest = tmp_path / "out.onnx"
    install.fetch(src.as_uri(), dest, 7000, good)
    assert dest.read_bytes() == src.read_bytes()
    with pytest.raises(InstallError, match="not the pinned file"):
        install.fetch(src.as_uri(), tmp_path / "bad1", 7000, "0" * 64)
    with pytest.raises(InstallError, match="not the pinned file"):
        install.fetch(src.as_uri(), tmp_path / "bad2", 6999, good)
    assert not (tmp_path / "bad1").exists() and not (tmp_path / "bad2").exists()


# Without the pins, setup refuses instead of installing something unpinned.
def test_install_refuses_without_pins(monkeypatch):
    monkeypatch.setattr(runtime, "declared", dict)
    with pytest.raises(InstallError, match="pins no speech engine"):
        install.install_voice()


# The self-check's words: lower case, punctuation gone.
def test_words_ignore_case_and_punctuation():
    assert install.words("After early nightfall, the yellow-lamps.") == \
        ["after", "early", "nightfall", "the", "yellow", "lamps"]


# The installed folder carries its marker, the pinned files with their digests, a clean licence
# check and what the self-check heard.
@installed
def test_the_installed_folder_is_the_pinned_one():
    decl = runtime.declared()
    assert (INSTALLED.home / toolchains.MARKER).read_text().strip() == runtime.digest(decl)
    for folder, name, _url, size, sha256 in install.wanted(decl):
        f = INSTALLED.home / folder / name
        assert f.stat().st_size == size and runtime.sha256_file(f) == sha256
    assert install.licence_problems(INSTALLED.engine) == []
    info = json.loads((INSTALLED.home / runtime.INFO).read_text())
    assert "nightfall" in info["check"]["heard"].lower()
    assert info["versions"]["sherpa_onnx"] == decl["engine"]["version"]
    assert runtime.preflight()["state"] == "ready"


# A second install finds the folder and changes nothing.
@installed
def test_installing_again_changes_nothing():
    assert install.install_voice().startswith("Voice input is installed at")
