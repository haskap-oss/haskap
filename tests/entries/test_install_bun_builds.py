# tests/entries/test_install_bun_builds.py
# Purpose: Checks a release's Bun builds (install.bun_builds: gstack's compiled tools) and a
#   pack's home links (pack.home_links), offline with a stand-in Bun: the pinned source is copied
#   (never its .git or node_modules) and left as it is, its packages are installed from its own
#   lock with integrity checks and no install scripts, each step runs offline in the copy with
#   "{install}" filled in, a failed step or a missing output refuses the installation, and a
#   home link is a link under the jail's home to a folder of the installation, never a home's
#   own settings.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest

FAKE_BUN = """#!/bin/sh
printf '%s\\n' "$*" >> "$PWD/.bun-calls"
env > "$PWD/.bun-env-$1"
case "$1" in
  install) mkdir -p node_modules/pkg ;;
  run) [ "$2" = fail ] && { echo "it broke" >&2; exit 3; }; mkdir -p dist && echo built > dist/tool ;;
esac
"""


def _entry(tmp_path: Path, steps, makes) -> SimpleNamespace:
    src = tmp_path / "upstream"
    (src / ".git").mkdir(parents=True)
    (src / ".git" / "HEAD").write_text("ref")
    (src / "node_modules" / "stale").mkdir(parents=True)
    (src / "package.json").write_text("{}")
    (src / "bun.lock").write_text("{}")
    b = manifest.BunBuild(name="tool", to="tool", bun="bun/bun", steps=steps, makes=makes)
    m = SimpleNamespace(name="Tool", install=SimpleNamespace(bun_builds=(b,)))
    return SimpleNamespace(manifest=m, source_dir=src, source_refusal=lambda: "",
                           adapter_dir=tmp_path / "adapter")


# The same stand-in on Windows, which runs no #! script: a program of Haskap's launcher
# (harness.runtime.windows_launcher) running this on Haskap's Python, as bun.exe.
FAKE_BUN_PY = r"""
import os, sys
args = sys.argv[1:]
with open(".bun-calls", "a") as f:
    f.write(" ".join(args) + "\n")
with open(".bun-env-" + args[0], "w") as f:
    f.write("".join(f"{k}={v}\n" for k, v in os.environ.items()))
if args[0] == "install":
    os.makedirs(os.path.join("node_modules", "pkg"), exist_ok=True)
elif args[0] == "run":
    if args[1] == "fail":
        sys.stderr.write("it broke\n")
        sys.exit(3)
    os.makedirs("dist", exist_ok=True)
    with open(os.path.join("dist", "tool"), "w") as f:
        f.write("built\n")
"""


def _work(tmp_path: Path) -> Path:
    import sys

    work = tmp_path / "work"
    (work / "bun").mkdir(parents=True)
    if sys.platform == "win32":
        from harness.runtime import toolchains, windows_launcher

        if toolchains.windows_launcher() is None:
            pytest.skip("Haskap's Windows launcher (a stand-in bun.exe is one) is not installed")
        windows_launcher.write_program(work / "bun" / "bun.exe", sys.executable, FAKE_BUN_PY)
        return work
    (work / "bun" / "bun").write_text(FAKE_BUN)
    return work


def test_it_copies_installs_from_the_lock_and_builds_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    entry = _entry(tmp_path, steps=(("bun", "run", "build"),
                                    ("sh", "-c", 'mkdir -p "$1" && : > "$1/seed"', "x",
                                     "{install}/state")),
                   makes=("tool/dist/tool", "tool/node_modules/pkg", "state/seed"))
    work = _work(tmp_path)
    install._bun_builds(entry, work, tmp_path / "tmp")
    copy = work / "tool"
    assert (copy / "package.json").is_file() and (work / "state" / "seed").is_file()
    # Never the source's .git or its node_modules; the pinned source itself is untouched.
    assert not (copy / ".git").exists() and not (copy / "node_modules" / "stale").exists()
    assert not (entry.source_dir / "dist").exists()
    calls = (copy / ".bun-calls").read_text().splitlines()
    assert calls == ["install --frozen-lockfile --ignore-scripts --production --no-progress",
                     "run build"]
    online = (copy / ".bun-env-install").read_text()
    offline = (copy / ".bun-env-run").read_text()
    assert "BUN_CONFIG_REGISTRY=https://registry.npmjs.org/" in online
    assert "HTTPS_PROXY=http://proxy.example:3128" in online
    # The build steps reach no network: no proxy, no registry, no telemetry; nothing of the
    # computer's own settings (an empty home and config folder).
    assert "PROXY" not in offline and "BUN_CONFIG_REGISTRY" not in offline
    for env in (online, offline):
        assert "DO_NOT_TRACK=1" in env
        assert f"HOME={tmp_path}" in env and f"HOME={os.environ.get('HOME')}\n" not in env


def test_a_failed_step_or_a_missing_output_refuses_it(tmp_path):
    entry = _entry(tmp_path, steps=(("bun", "run", "fail"),), makes=("tool/dist/tool",))
    with pytest.raises(install.InstallError, match="it broke"):
        install._bun_builds(entry, _work(tmp_path), tmp_path / "tmp")
    entry = _entry(tmp_path / "b", steps=(("bun", "run", "build"),),
                   makes=("tool/dist/other",))
    with pytest.raises(install.InstallError, match="did not make"):
        install._bun_builds(entry, _work(tmp_path / "b"), tmp_path / "b" / "tmp")
    changed = _entry(tmp_path / "c", steps=(("bun", "run", "build"),), makes=("tool/dist/tool",))
    changed.source_refusal = lambda: "changed"
    with pytest.raises(install.InstallError, match="not as imported"):
        install._bun_builds(changed, _work(tmp_path / "c"), tmp_path / "c" / "tmp")


def test_a_bun_build_is_a_release_s_with_commands_by_name():
    ok = {"name": "x", "to": "x", "bun": "bun/bun", "steps": [["bun", "run", "build"]],
          "makes": ["x/dist/x"]}
    assert manifest.BunBuild(**ok).source == "."
    for bad in ({"steps": [["/usr/bin/bun", "run"]]}, {"makes": []}, {"to": "../x"},
                {"source": "../elsewhere"}):
        with pytest.raises(ValueError):
            manifest.BunBuild(**{**ok, **bad})
    with pytest.raises(ValueError, match="release only"):
        manifest.Install(method="none", bun_builds=[ok])


def _pack(**kw) -> manifest.Pack:
    return manifest.Pack(**{"hosts": ["claude-code"], "skills": [{"name": "a", "path": "a"}],
                            "tools": {"bun": "bun/bun"}, **kw})


def test_a_home_link_is_a_folder_of_its_own_under_the_home():
    assert _pack(home_links={".claude/skills/tool": "tool"}).home_links
    for bad in ({".ssh/keys": "tool"}, {".config/x": "tool"}, {"tool": "tool"},
                {"../x/y": "tool"}, {".claude/skills/tool": "../elsewhere"}):
        with pytest.raises(ValueError):
            _pack(home_links=bad)
    with pytest.raises(ValueError, match="tools"):
        manifest.Pack(hosts=["claude-code"], skills=[{"name": "a", "path": "a"}],
                      home_links={".claude/skills/tool": "tool"})


def test_the_broker_links_it_into_the_jail_home(tmp_path, monkeypatch):
    root = tmp_path / "inst"
    (root / "tool" / "bin").mkdir(parents=True)
    pack = SimpleNamespace(manifest=SimpleNamespace(
        name="Tool", pack=_pack(home_links={".claude/skills/tool": "tool"})))
    monkeypatch.setattr(install, "installed", lambda e: root)
    home = tmp_path / "home"
    assert broker._home_links(pack, home) == [
        ("--symlink", str((root / "tool").resolve()), str(home / ".claude/skills/tool"))]
    pack.manifest.pack = _pack(home_links={".claude/skills/tool": "missing"})
    with pytest.raises(broker.Refused, match="not in its installation"):
        broker._home_links(pack, home)
    monkeypatch.setattr(install, "installed", lambda e: None)
    with pytest.raises(broker.Refused, match="not installed"):
        broker._home_links(pack, home)


def test_an_installed_build_is_built_where_its_download_is_and_copies_adapter_files(tmp_path):
    entry = _entry(tmp_path, steps=(("bun", "run", "build"),
                                    ("sh", "-c", 'cp "$1" "$2"', "x", "{adapter}/shim.sh",
                                     "{install}/shim.sh")),
                   makes=("dl/dist/tool", "shim.sh"))
    entry.adapter_dir.mkdir()
    (entry.adapter_dir / "shim.sh").write_text("echo shim\n")
    entry.manifest.install.bun_builds = (manifest.BunBuild(
        name="dl", source="dl", to="dl", installed=True, bun="bun/bun",
        steps=entry.manifest.install.bun_builds[0].steps, makes=("dl/dist/tool", "shim.sh")),)
    work = _work(tmp_path)
    with pytest.raises(install.InstallError, match="downloads hold no dl"):
        install._bun_builds(entry, work, tmp_path / "tmp")
    (work / "dl").mkdir()
    (work / "dl" / "package.json").write_text("{}")
    install._bun_builds(entry, work, tmp_path / "tmp2")
    assert (work / "dl" / "node_modules" / "pkg").is_dir()
    assert (work / "shim.sh").read_text() == "echo shim\n"
    # Never the pinned source: nothing of it is copied for an installed build.
    assert not (work / "dl" / "bun.lock").exists()
    with pytest.raises(ValueError, match="built where it is"):
        manifest.BunBuild(name="dl", source="dl", to="other", installed=True, bun="bun/bun",
                          steps=[["bun", "x"]], makes=["other/x"])
    with pytest.raises(ValueError, match="adapter file"):
        manifest.BunBuild(name="x", to="x", bun="bun/bun", makes=["x/y"],
                          steps=[["cp", "{adapter}../secret", "x"]])


def test_a_checkout_names_its_path_in_its_other_variables(tmp_path, monkeypatch):
    from harness.entries import packs

    c = manifest.PackCheckout(name="state", source="seed", env="TOOL_STATE",
                              env_also=["OTHER_HOME"])
    for bad in (["HOME"], ["HASKAP_X"], ["lower"]):
        with pytest.raises(ValueError):
            manifest.PackCheckout(name="state", source="seed", env="TOOL_STATE", env_also=bad)
    where = tmp_path / "checkout"
    where.mkdir()
    (where / packs.CHECKOUT_MARK).write_text("x")
    root = tmp_path / "inst"
    (root / "seed").mkdir(parents=True)
    pack = SimpleNamespace(manifest=SimpleNamespace(name="Tool", pack=SimpleNamespace(
        checkout=c)))
    monkeypatch.setattr(packs, "checkout_dir", lambda p: where)
    monkeypatch.setattr(packs, "checkout_source", lambda p: root / "seed")
    monkeypatch.setattr(install, "installed", lambda e: root)
    env = {"PATH": "/usr/bin"}
    assert broker._checkout_mounts(pack, env) == [("--bind", str(where.resolve()),
                                                    str(where.resolve()))]
    assert env["TOOL_STATE"] == env["OTHER_HOME"] == str(where.resolve())


# A build's steps for one platform alone (platform_steps: on Windows gstack's Chrome compiled to a
# program) run after its steps there and nowhere else, and on Windows what it makes is found
# with the .exe Bun's compiler gives a program there; the build's own Bun is found so too.
def test_a_platform_s_own_steps_run_there_alone_and_a_program_s_exe_counts_on_windows(
        tmp_path, monkeypatch):
    import subprocess as sp

    calls: list[list[str]] = []

    def run(args, cwd=None, **_kw):
        calls.append([Path(args[0]).name.lower(), *args[1:]])
        if args[1:2] == ["install"]:
            (Path(cwd) / "node_modules" / "pkg").mkdir(parents=True)
        if args[1:2] == ["compile"]:
            Path(args[2] + ".exe").write_text("program")
        return sp.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(install.subprocess, "run", run)
    monkeypatch.setattr(install, "_windows_build_shell", list)
    entry = _entry(tmp_path, steps=(("bun", "run", "build"),), makes=("tool/node_modules/pkg",))
    b = manifest.BunBuild(name="tool", to="tool", bun="bun/bun", steps=(("bun", "run", "build"),),
                          platform_steps={"windows-x64": [["bun", "compile", "{install}/prog"]]},
                          makes=("tool/node_modules/pkg", "prog"))
    entry.manifest.install.bun_builds = (b,)
    work = tmp_path / "work"
    (work / "bun").mkdir(parents=True)
    (work / "bun" / "bun.exe").write_text("bun")
    monkeypatch.setattr(install.sys, "platform", "win32")
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    install._bun_builds(entry, work, tmp_path / "tmp")
    assert [c[:2] for c in calls] == [["bun.exe", "install"], ["bun.exe", "run"],
                                      ["bun.exe", "compile"]]
    assert (work / "prog.exe").is_file()
    # On another platform its Windows steps do not run, and its program is not made there.
    calls.clear()
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    other = tmp_path / "other"
    (other / "bun").mkdir(parents=True)
    (other / "bun" / "bun.exe").write_text("bun")
    with pytest.raises(install.InstallError, match="did not make"):
        install._bun_builds(entry, other, tmp_path / "tmp2")
    assert [c[:2] for c in calls] == [["bun.exe", "install"], ["bun.exe", "run"]]


def test_platform_steps_name_known_platforms_and_commands_by_name():
    ok = {"name": "x", "to": "x", "bun": "bun/bun", "steps": [["bun", "run", "build"]],
          "makes": ["x/dist/x"]}
    assert manifest.BunBuild(**ok, platform_steps={"windows-x64": [["bun", "build"]]})
    for bad in ({"plan9": [["bun"]]}, {"windows-x64": [["/bin/sh", "-c", "x"]]},
                {"windows-x64": [["cp", "{adapter}../secret", "x"]]}):
        with pytest.raises(ValueError):
            manifest.BunBuild(**ok, platform_steps=bad)


# On Windows a build's scripts run in Git for Windows' bash, the git Haskap runs: its usr\bin,
# found above its git program, then System32; a git without bash beside it refuses the build.
def test_on_windows_a_build_s_shell_is_git_for_windows_bash(tmp_path, monkeypatch):
    from harness.runtime import host_git

    git = tmp_path / "Git"
    (git / "mingw64" / "bin").mkdir(parents=True)
    (git / "mingw64" / "bin" / "git.exe").write_text("git")
    monkeypatch.setattr(host_git, "git_binary", lambda: str(git / "mingw64" / "bin" / "git.exe"))
    with pytest.raises(install.InstallError, match="no bash"):
        install._windows_build_shell()
    (git / "usr" / "bin").mkdir(parents=True)
    (git / "usr" / "bin" / "bash.exe").write_text("bash")
    got = install._windows_build_shell()
    assert got[0] == str((git / "usr" / "bin").resolve()) and got[1].endswith("System32")


# A pack whose programs differ by platform names them in platform_tools alone, and may still link
# a folder of its installation into its host's home.
def test_a_home_link_may_go_with_platform_tools_alone():
    p = manifest.Pack(hosts=["claude-code"], skills=[{"name": "a", "path": "a"}],
                      platform_tools={"windows-x64": {"bun": "bun/bun.exe"}},
                      home_links={".claude/skills/tool": "tool"})
    assert p.home_links == {".claude/skills/tool": "tool"}
