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
import sys

import pytest

from harness import install as setup
from harness.paths import harness_root
from harness.runtime import private_json, toolchain_install, toolchains
from harness.runtime.toolchain_install import CannotRun, InstallError
from harness.voice import choices, install, runtime, transcribe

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
    clip = {**decl["model"], **decl["check"]}
    for folder, _name, url, size, sha256 in files:
        repo = clip if folder == runtime.CHECK else decl["model"]
        assert url.startswith(repo["source"] + "/resolve/" + repo["revision"])
        assert size > 0 and re.fullmatch(r"[0-9a-f]{64}", sha256)
    assert toolchain_install.INSTALLERS["voice"] is toolchain_install.install_voice


# Every requirement in the engine's lock is pinned to one version with at least one sha256.
def test_the_engine_lock_pins_every_wheel_by_hash():
    text = (harness_root() / runtime.declared()["requirements"]).read_text(encoding="utf-8")
    heads = [ln for ln in text.splitlines() if re.match(r"[a-z0-9-]+==[\d.]", ln)]
    # Every head line pins one version and continues; a platform marker (" ; ...") is allowed but
    # not used, since the Smart Turn runtime's wheels cover the whole voice platform set.
    for line in heads:
        assert re.match(r"[a-z0-9-]+==[\d.]+( ; [^\\]+)? \\$", line), line
    assert {ln.split("==")[0] for ln in heads} == {"sherpa-onnx", "sherpa-onnx-core",
                                                   "onnxruntime", "numpy"}
    # Each requirement stanza (its head line and the --hash lines under it) carries a hash.
    stanzas = [s for s in re.split(r"\n(?=[a-z0-9-]+==)", text) if "==" in s]
    assert len(stanzas) == 4 and all("--hash=sha256:" in s for s in stanzas)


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


# ---------------------------------------------------------------- which model is the default

# A scratch toolchains folder and config folder, with nothing installed.
@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    (tmp_path / "config").mkdir()
    (tmp_path / "toolchains").mkdir()
    return tmp_path


# Writes the folder an installation of section ``decl`` leaves (its marker and runtime.json; its
# name and marker another's when ``stale``: one made of earlier pins).
def _installed(decl: dict, stale: bool = False):
    home = runtime.home_dir(decl)
    mark = runtime.digest(decl)
    if stale:
        mark = "0" * 64
        home = home.with_name(f"{runtime.PREFIX}{mark[:12]}")
    (home / runtime.ENGINE).mkdir(parents=True)
    (home / runtime.INFO).write_text(json.dumps({"model": {"source": decl["model"]["source"]}}), encoding="utf-8")
    (home / toolchains.MARKER).write_text(mark + "\n", encoding="utf-8")
    return home


# A fresh computer gets the lightest model pinned, found by its files' sizes: it is the default
# everywhere (listed, in use, fallen back to), the others are choices, and the clip it is checked
# with comes from where it is pinned.
def test_a_fresh_computer_gets_the_lightest_model(fresh, monkeypatch):
    raw = runtime.section()
    sizes = {"whisper-base": sum(f["size"] for f in raw["model"]["files"].values()),
             **{i: sum(f["size"] for f in c["files"].values()) for i, c in raw["choices"].items()}}
    light = min(sizes, key=sizes.get)
    assert runtime.default_id(raw) == light == runtime.declared()["model"]["id"]
    assert sizes[light] < sizes["whisper-base"]
    rows = {c["id"]: c for c in choices.overview()["choices"]}
    assert [i for i, c in rows.items() if c["default"]] == [light] and set(rows) == set(sizes)
    assert choices.in_use()[0].id == light
    urls = {f[0]: f[2] for f in install.wanted(runtime.declared())}
    assert "/sherpa-onnx-whisper-base/" in urls[runtime.CHECK]
    # A lighter model pinned later is the next fresh computer's, whatever it is called.
    small = json.loads(json.dumps(raw["choices"][light]))
    small["files"]["encoder"]["size"] = 1
    raw["choices"]["aa-new"] = small
    assert runtime.lightest(raw) == "aa-new"
    # One whose pins are incomplete is not a candidate.
    small["files"]["decoder"].pop("sha256")
    assert runtime.lightest(raw) == light


# An installation made with Whisper base keeps it, found where it was: the same folder, nothing
# downloaded again, its name and words its own; and one of earlier pins is installed again with the
# model it had, as a lightest one is when a lighter model is pinned since.
def test_an_installation_keeps_its_model(fresh, monkeypatch):
    raw = runtime.section()
    home = _installed(raw)
    assert runtime.declared() == raw and runtime.find().home == home
    assert runtime.find().model.id == choices.DEFAULT_ID == choices.in_use()[0].id
    monkeypatch.setattr(install, "fetch", lambda *a, **k: pytest.fail("downloaded again"))
    assert install.install_voice() == f"Voice input is installed at {home}"
    assert setup._voice().state == "ready" and "Whisper base" in setup._voice().version


@pytest.mark.parametrize("which", ["whisper-base", "whisper-tiny"])
def test_an_installation_of_earlier_pins_keeps_its_model(fresh, which):
    raw = runtime.section()
    decl = runtime.with_default(raw, which)
    _installed(decl, stale=True)
    assert runtime.find() is None and runtime.default_id(raw) == which
    raw["choices"]["lighter"] = json.loads(json.dumps(raw["choices"]["whisper-tiny"]))
    raw["choices"]["lighter"].update(source="https://example.org/lighter")
    raw["choices"]["lighter"]["files"]["encoder"]["size"] = 1
    assert runtime.lightest(raw) == "lighter" and runtime.default_id(raw) == which


# A folder of earlier pins goes once the same model is installed as pinned now; one of a model with
# no current installation stays (the person's choice), and so does one something runs from.
def test_earlier_pins_of_an_installed_model_are_removed_and_others_kept(fresh, monkeypatch):
    raw = runtime.section()
    base = runtime.with_default(raw, "whisper-base")
    tiny = runtime.with_default(raw, "whisper-tiny")
    old_base = _installed(base, stale=True)
    assert runtime.superseded() == []           # base is not installed as pinned: it is all there is
    old_tiny = old_base.with_name(runtime.PREFIX + "1" * 12)
    (old_tiny / runtime.ENGINE).mkdir(parents=True)
    (old_tiny / runtime.INFO).write_text(json.dumps({"model": {"source": tiny["model"]["source"]}}), encoding="utf-8")
    (old_tiny / toolchains.MARKER).write_text("1" * 64 + "\n", encoding="utf-8")
    now = _installed(base)
    other = fresh / "toolchains" / "voice-speech-0123456789ab"
    other.mkdir()
    (other / toolchains.MARKER).write_text("x\n", encoding="utf-8")
    assert runtime.superseded() == [old_base]
    with monkeypatch.context() as m:
        m.setattr(toolchains, "running_from", lambda home: [1] if home == old_base else [])
        assert install._pruned() == "" and old_base.is_dir()
    assert "removed the earlier folder " + old_base.name in install._pruned()
    assert not old_base.exists() and now.is_dir() and old_tiny.is_dir() and other.is_dir()


# A person who chose a model before keeps the pins' own default, also while nothing is installed;
# their choice is never changed, and it falls back to the default this installation has.
def test_a_chosen_model_is_kept(fresh):
    raw = runtime.section()
    (fresh / "config" / "voice.json").write_text(json.dumps({"model": "parakeet-ultra"}), encoding="utf-8")
    assert runtime.default_id(raw) == choices.DEFAULT_ID
    # Chosen on a computer set up with the lightest: that stays the default.
    tiny = runtime.with_default(raw, runtime.lightest(raw))
    _installed(tiny)
    cur, notice = choices.in_use()
    assert cur.id == tiny["model"]["id"] and "Haskap uses Whisper tiny" in notice
    assert json.loads((fresh / "config" / "voice.json").read_text(encoding="utf-8")) == {"model": "parakeet-ultra"}


# Deleting the chosen model where the lightest is the default makes that the one in use.
def test_deleting_the_chosen_model_names_this_installations_default(fresh):
    raw = runtime.section()
    tiny = runtime.with_default(raw, runtime.lightest(raw))
    _installed(tiny)
    (fresh / "config" / "voice.json").write_text(json.dumps({"model": choices.DEFAULT_ID}), encoding="utf-8")
    choices.remove(choices.DEFAULT_ID)
    assert choices.saved()["model"] == tiny["model"]["id"] == choices.in_use()[0].id
    with pytest.raises(choices.ChoiceError, match="is Haskap's default and stays installed"):
        choices.remove(tiny["model"]["id"])


# ---------------------------------------------------------------- where it cannot run

# Where the engine has no build, or there is too little memory, it is said plainly and nothing is
# downloaded: setup lists voice input as one this computer cannot use and leaves it out, and the
# microphone says why. A computer whose memory cannot be read is not refused.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
@pytest.mark.parametrize("what,says", [
    ("machine", "the speech engine has no build for this computer"),
    ("libc", "the speech engine has no build for a Linux without glibc"),
    ("python", "the speech engine's build is for Python 3.12"),
    ("memory", "voice input needs 2 GB of memory, and this computer has 1.0 GB")])
def test_a_computer_that_cannot_run_it_is_left_out(fresh, monkeypatch, what, says):
    if what == "machine":
        monkeypatch.setattr(runtime.platform, "machine", lambda: "riscv64")
    elif what == "libc":
        monkeypatch.setattr(runtime.sys, "platform", "linux")
        monkeypatch.setattr(runtime.platform, "libc_ver", lambda: ("", ""))
    elif what == "python":
        monkeypatch.setattr(runtime, "PYTHON", (3, 12) if runtime.sys.version_info[:2] != (3, 12)
                            else (3, 99))
        says = says.replace("3.12", f"3.{runtime.PYTHON[1]}")
    else:
        monkeypatch.setattr(runtime, "computer_mb", lambda: 1024)
    assert says in runtime.cannot_run()
    pre = runtime.preflight()
    assert pre["state"] == "unavailable" and says in pre["detail"]
    c = setup._voice()
    assert c.state == "unavailable" and not c.installable and says in c.detail
    monkeypatch.setattr(install, "_engine", lambda *a: pytest.fail("nothing is installed"))
    with pytest.raises(CannotRun, match="Voice input is not installed"):
        install.install_voice()
    ok, line = setup.install_component("voice")
    assert ok and says in line, "left out, not a failure"
    ready = choices.readiness()
    assert ready["state"] == "none" and says in ready["detail"]


def test_memory_that_cannot_be_read_refuses_nothing(monkeypatch):
    monkeypatch.setattr(runtime, "computer_mb", lambda: 0)
    assert "memory" not in runtime.cannot_run()


# uv finding no pinned wheel for this computer is that too; any other failure of uv is a failure.
@pytest.mark.parametrize("said,kind", [
    ("error: sherpa-onnx-core==2.0.3 has no wheels with a matching platform tag", CannotRun),
    ("error: Hash mismatch for sherpa-onnx", InstallError)])
def test_no_wheel_for_this_computer_is_not_a_failure(tmp_path, monkeypatch, said, kind):
    from types import SimpleNamespace

    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr=said))
    with pytest.raises(InstallError) as got:
        install._engine(tmp_path / "uv", tmp_path / "home", tmp_path / "r.txt", tmp_path)
    assert type(got.value) is kind


# The installed default hears the pinned check clip, in the confined driver.
@installed
def test_the_installed_default_hears_the_check_clip():
    got = transcribe.transcribe(INSTALLED.check.read_bytes(), use_owner=False)
    want = install.words(runtime.declared()["check"]["says"])
    assert got["model"] == INSTALLED.model.name
    assert sum(w in install.words(got["text"]) for w in want) / len(want) >= install.CHECK_SHARE


# The installed folder carries its marker, the pinned files with their digests, a clean licence
# check and what the self-check heard.
@installed
def test_the_installed_folder_is_the_pinned_one():
    decl = runtime.declared()
    assert (INSTALLED.home / toolchains.MARKER).read_text(encoding="utf-8").strip() == runtime.digest(decl)
    for folder, name, _url, size, sha256 in install.wanted(decl):
        f = INSTALLED.home / folder / name
        assert f.stat().st_size == size and runtime.sha256_file(f) == sha256
    assert install.licence_problems(INSTALLED.engine) == []
    info = json.loads((INSTALLED.home / runtime.INFO).read_text(encoding="utf-8"))
    assert "nightfall" in info["check"]["heard"].lower()
    assert info["versions"]["sherpa_onnx"] == decl["engine"]["version"]
    assert runtime.preflight()["state"] == "ready"


# A second install finds the folder and changes nothing.
@installed
def test_installing_again_changes_nothing():
    assert install.install_voice().startswith("Voice input is installed at")


# Behind a desktop app the person has no shell to run ./setup.sh in: the Linux app (whose
# installer puts voice input in with every size) says its own step, with no command to copy, as
# the Mac app names its Tools; a checkout keeps the command.
@pytest.mark.parametrize(("env", "platform", "says", "fix"), [
    ({}, "linux", "./setup.sh install voice", runtime.INSTALL_HINT),
    ({"HASKAP_LINUX_DESKTOP": "1"}, "linux", "Start / reconnect", ""),
    ({"HASKAP_NATIVE_DESKTOP": "1"}, "darwin", "Settings > System > Tools", ""),
])
def test_not_installed_says_how_to_install_where_it_runs(monkeypatch, env, platform, says, fix):
    for name in ("HASKAP_LINUX_DESKTOP", "HASKAP_NATIVE_DESKTOP", "HASKAP_DESKTOP_CONTAINER"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("harness.desktop_host.sys.platform", platform)
    monkeypatch.setattr(runtime, "find", lambda: None)
    monkeypatch.setattr(runtime, "cannot_run", lambda: "")
    pre = runtime.preflight()
    assert pre["state"] == "not_installed" and says in pre["detail"] and pre["fix"] == fix
    assert says in runtime.install_clause()
    if fix == "":
        assert "setup.sh" not in pre["detail"] + runtime.install_clause()
    with pytest.raises(InstallError, match=re.escape(runtime.install_clause())):
        choices.install_choice(next(c for c in choices.catalogue() if not c.default).id)


# uv's cache for the engine's wheels is kept in the install's own temporary folder (removed with
# it), never in the person's ~/.cache/uv.
def test_the_engine_install_keeps_uv_cache_in_its_own_folder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    seen = {}

    def run(argv, **kw):
        seen.update(kw["env"])
        return SimpleNamespace(returncode=1, stdout="", stderr="error: Hash mismatch")

    monkeypatch.setattr(install.subprocess, "run", run)
    with pytest.raises(InstallError):
        install._engine(tmp_path / "uv", tmp_path / "home", tmp_path / "r.txt", tmp_path)
    assert seen["UV_CACHE_DIR"] == str(tmp_path / "uv-cache")
