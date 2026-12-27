# tests/entries/test_gamedev_skills.py
# Purpose: Checks the Game Dev Skills pack's engines: every skill of its pinned source offered,
#   its router among them; each engine pinned for every computer its
#   vendor publishes it for (Godot and its .NET build with every platform's export templates,
#   the .NET SDK, Rust, Go, Java and Defold's Bob, LÖVE, Lune, Rojo, selene and luau-lsp,
#   butler, Node.js), each download by its sha256; the broker naming only this computer's library
#   folders to its builds and giving its host the person's connected itch.io key beside the
#   environment (never in it, never on a machine); and, where it is installed, the real jail
#   (offline, on a virtual display) importing a tiny Godot project, exporting it as a pack and as
#   a Linux build with the pinned templates and running both, and each other engine's program
#   answering from PATH: a cgo build against the pinned X11 and ALSA headers, LÖVE's AppImage,
#   Bob on Java 25, pygame-ce, Lune running a script, Rojo building a place, selene, luau-lsp,
#   butler, Node.js and .NET.
# Used by: pytest (scripts/run_tests.py collects it). The jailed checks run where the pack is
#   installed (`harness entries install gamedev-skills`) and a sandbox and Xvfb can start.

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import accounts, broker, install, manifest, packs, registry
from harness.runtime import winsock_unix

# The programs every computer's installation gives, and those that differ by computer.
TOOLS = {"dotnet", "cargo", "rustc", "rustfmt", "cargo-clippy", "go", "gofmt", "lune", "rojo",
         "luau-lsp", "butler", "node", "npm", "npx"}
EVERYWHERE = {"godot", "godot-mono", "java", "javac", "jar"}


def _pack() -> registry.Entry:
    e = registry.get("gamedev-skills")
    assert e is not None, "gamedev-skills is not listed in adapters/index.yaml"
    return e


# Every skill of its source is offered, its router among them: Unity's through the Unity CLI
# entry and Unreal's on the Unreal Engine entry's engine, the person's own installs (companions).
def test_every_skill_is_offered():
    e = _pack()
    found = {packs.frontmatter(p)["name"] for p in (e.source_dir / "skills").rglob("SKILL.md")}
    offered = {s.name for s in e.manifest.pack.skills}
    assert offered == found | {"router"}
    assert {"unity-cli", "unreal-engine"} <= set(e.manifest.pack.companions)
    # The reasons are in its manifest for the person reading it.
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for word in ("Unity's Terms of Service", "Authorized Agentic Access", "Unreal Engine EULA",
                 "SteamCMD", "Roblox Studio"):
        assert word in text, word
    # Publishing acts in the world: its tier says so, and the pack's covers it.
    by_name = {s.name: s for s in e.manifest.pack.skills}
    assert by_name["itch-publish"].risk == "R3" and e.manifest.risk.tier == "R3"
    assert e.manifest.accounts[0] == "itch-io"
    assert "BUTLER_API_KEY" in {f.env for f in accounts.ACCOUNTS["itch-io"].fields}


# create-game-assets generates art: Haskap's image and Gemini routes, and each picture, 3D or
# voice service on the person's own account, every one optional (connected in its Setup).
def test_its_art_generation_has_haskaps_routes_and_the_persons_accounts():
    m = _pack().manifest
    assert m.network.images and m.network.gemini
    assert set(m.accounts) == {"itch-io", "fal", "bfl", "ideogram", "stability", "replicate",
                               "tripo", "meshy", "elevenlabs"}
    assert not any(u.required for u in m.account_use.values())
    assert all(i in accounts.ACCOUNTS for i in m.accounts)


def test_each_engine_is_pinned_for_every_computer_its_vendor_publishes_for():
    m = _pack().manifest
    everywhere = {*manifest.DEFAULT_PLATFORMS, "windows-x64"}
    assert set(m.install.release) == everywhere
    assert not m.pack.tools
    for plat in sorted(everywhere):
        assert set(m.pack.platform_tools[plat]) >= TOOLS, plat
        # Each its Windows build there.
        assert all(p.endswith((".exe", ".js")) == plat.startswith("windows")
                   for p in m.pack.platform_tools[plat].values()), plat
        names = {d.url.rsplit("/", 1)[1] for d in (m.install.release[plat],
                                                  *m.install.extra[plat])}
        for part in ("Godot_v4.7.2-stable", "_mono_", "dotnet-sdk-9.0.319", "rustc-1.99.1",
                     "rust-std-1.99.1", "cargo-1.99.1", "rustfmt-1.99.1", "clippy-1.99.1",
                     "go1.27.4", "OpenJDK25U-jdk", "lune-0.11.1", "rojo-7.7.1", "butler-",
                     "node-v24.21.0"):
            assert any(part in n for n in names), (plat, part)
        assert EVERYWHERE <= set(m.pack.platform_tools[plat]), plat
        # LÖVE publishes no Linux build for ARM; selene neither, so there it is built from its
        # pinned source (install.builds, tests/entries/test_source_build.py).
        assert ("love" in m.pack.platform_tools[plat]) == (plat != "linux-arm64"), plat
        assert "selene" in m.pack.platform_tools[plat], plat
        # The libraries Bevy and Ebitengine build against, for each Linux.
        debs = [d for d in m.install.extra[plat] if d.unpack == "deb"]
        assert bool(debs) == plat.startswith("linux"), plat
    data = {d.url.rsplit("/", 1)[1]: d for d in m.install.data}
    # Every platform's export templates, whole (desktop, web, Android, iOS), for both builds.
    assert {"Godot_v4.7.2-stable_export_templates.tpz",
            "Godot_v4.7.2-stable_mono_export_templates.tpz", "bob.jar"} == set(data)
    assert all(not d.only for d in data.values())
    downloads = [*m.install.release.values(), *m.install.data,
                 *(d for ds in m.install.extra.values() for d in ds)]
    assert all(d.url.startswith("https://") and len(d.sha256) == 64 for d in downloads)


def _req(tmp_path: Path, monkeypatch, inst: Path):
    ws, ptmp = tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(packs, "tools", lambda e, *a, **k: (inst, {}))
    monkeypatch.setattr(packs, "python_bin", lambda e, i: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "gamedev-skills",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    return b, req


class _Screen:
    def mounts(self):
        return (("--bind", "/tmp/x11", "/tmp/.X11-unix"),)

    def env(self):
        return {"DISPLAY": ":99"}


# Only this computer's folder of libraries is named to its builds: the other Linux's is not in
# its installation, and an installation with neither names none.
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="a launch of its host Claude Code in its jail; Game Dev Skills "
                           "runs only on Linux and macOS")
def test_the_broker_names_only_this_computers_library_folders(tmp_path, monkeypatch):
    inst = tmp_path / "inst"
    (inst / "sysroot" / "usr" / "lib" / "x86_64-linux-gnu" / "pkgconfig").mkdir(parents=True)
    b, req = _req(tmp_path, monkeypatch, inst)
    _cmd, env, _tok = b.command(req, display=_Screen())
    lib = str((inst / "sysroot" / "usr" / "lib" / "x86_64-linux-gnu").resolve())
    assert env["LIBRARY_PATH"] == lib and env["PKG_CONFIG_PATH"] == lib + "/pkgconfig"
    assert "aarch64" not in env["LIBRARY_PATH"]
    shutil.rmtree(inst / "sysroot")
    _cmd, env, _tok = b.command(req, display=_Screen())
    assert "LIBRARY_PATH" not in env and "PKG_CONFIG_PATH" not in env
    # Its cgo headers are in its installation.
    assert env["CGO_CFLAGS"] == f"-g -O2 -I{inst.resolve()}/sysroot/usr/include"


# The person's connected itch.io key reaches its host's jail beside the environment, as a grant
# token does (never in its argv or its environment, which strip any credential).
@pytest.mark.skipif(sys.platform == "win32",
                    reason="a launch of its host Claude Code in its jail; Game Dev Skills "
                           "runs only on Linux and macOS")
def test_its_connected_itch_key_passes_beside_the_environment(tmp_path, monkeypatch):
    inst = tmp_path / "inst"
    inst.mkdir()
    b, req = _req(tmp_path, monkeypatch, inst)
    seen = []

    def env_for(m):
        seen.append(m.id)
        return {"BUTLER_API_KEY": "itch-test-key"}

    monkeypatch.setattr(accounts, "env_for", env_for)
    cmd, env, tok = b.command(req, display=_Screen())
    assert set(seen) == {"gamedev-skills"} and tok["BUTLER_API_KEY"] == "itch-test-key"
    assert "BUTLER_API_KEY" not in env and "itch-test-key" not in " ".join(cmd)
    # A host's own variable of that name is never replaced.
    req["plan"]["env"] = {"BUTLER_API_KEY": "the-hosts-own"}
    _cmd, env, tok = b.command(req, display=_Screen())
    assert "BUTLER_API_KEY" not in tok


def _jail_ready() -> bool:
    from harness.runtime import display
    from tests.support import pack_jail

    e = registry.get("gamedev-skills")
    if sys.platform == "win32":
        # Its own desktop on Windows (display.WindowsDesktop), made with its jail.
        return (e is not None and install.installed(e) is not None
                and pack_jail.jail_works())
    return (e is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64"
            and install.installed(e) is not None and display.server() is not None)


# Runs ``script`` with /bin/sh in the pack's host's real jail (its engines on PATH, its source
# and installation read-only, a virtual display), offline, in working folder run/ws; on
# Windows ``windows`` with Windows PowerShell, the shell its hosts run commands in there, on
# a desktop of its own.
# Returns: The finished process.
def _jailed(tmp_path: Path, script: str, timeout: int = 900,
            windows: str = "") -> subprocess.CompletedProcess:
    from harness.runtime.run_env import subprocess_env
    from tests.support import pack_jail

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    argv = ["/bin/sh", "-c", script]
    if sys.platform == "win32":
        argv = [*pack_jail.shell(run), windows]
        timeout *= 3
    req = {"entry": "claude-code", "pack": "gamedev-skills", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": argv,
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home"),
                            **({"APPDATA": str(run / "home" / "AppData" / "Roaming"),
                                "USERPROFILE": str(run / "home")}
                               if sys.platform == "win32" else {})},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        screen.close()
        relay.close()


def _files(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


# A tiny Godot project: one scene whose script prints a sum and quits, and a Linux preset.
GAME = {
    "game/project.godot": ('config_version=5\n\n[application]\n\nconfig/name="Berries"\n'
                           'run/main_scene="res://main.tscn"\n'
                           'config/features=PackedStringArray("4.7")\n'),
    "game/main.gd": ('extends Node\n\nfunc _ready() -> void:\n\tprint("berries=%d" % (6 * 7))'
                     '\n\tget_tree().quit()\n'),
    "game/main.tscn": ('[gd_scene load_steps=2 format=3]\n\n'
                       '[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
                       '[node name="Main" type="Node"]\nscript = ExtResource("1")\n'),
    "game/export_presets.cfg": ('[preset.0]\n\nname="Linux"\nplatform="Linux"\nrunnable=true\n'
                                'export_filter="all_resources"\n'
                                'export_path="build/game.x86_64"\n\n[preset.0.options]\n\n'
                                'binary_format/architecture="x86_64"\n'
                                'binary_format/embed_pck=false\n'),
}


# A Windows preset, its templates named in it (as the brief says there), with a console
# wrapper that writes what the game prints.
def _windows_preset(inst: Path) -> str:
    t = inst.as_posix() + "/templates"
    return ('\n[preset.1]\n\nname="Windows"\nplatform="Windows Desktop"\nrunnable=true\n'
            'export_filter="all_resources"\nexport_path="build/game.exe"\n\n'
            '[preset.1.options]\n\n'
            f'custom_template/debug="{t}/windows_debug_x86_64.exe"\n'
            f'custom_template/release="{t}/windows_release_x86_64.exe"\n'
            'debug/export_console_wrapper=2\nbinary_format/architecture="x86_64"\n'
            'binary_format/embed_pck=false\napplication/modify_resources=false\n'
            'codesign/enable=false\n')


# Each line of a Windows PowerShell script stopped at the first program that fails.
def _ps(*lines: str) -> str:
    return "; ".join(f"{line}; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }}" for line in lines)


# The real jail, offline: Godot imports the project, exports it as a pack (no templates) and as
# a Linux build with the pinned templates (linked where Godot looks, as its brief says), and
# both the pack and the exported program run headless and print the sum. On Windows, on a
# desktop of its own, the same with a Windows build whose templates its preset names.
@pytest.mark.skipif(not _jail_ready(), reason="gamedev-skills, Xvfb or bubblewrap is not installed")
def test_the_jail_imports_exports_and_runs_a_tiny_godot_project(tmp_path):
    inst = install.installed(_pack()).resolve()
    _files(tmp_path / "run" / "ws", GAME)
    if sys.platform == "win32":
        presets = tmp_path / "run" / "ws" / "game" / "export_presets.cfg"
        presets.write_text(presets.read_text(encoding="utf-8") + _windows_preset(inst),
                           encoding="utf-8")
        proc = _jailed(tmp_path, "", windows=_ps(
            "godot --headless --version", "cd game; mkdir build | Out-Null",
            "godot --headless --path . --import",
            "godot --headless --path . --export-pack Linux build/game.pck",
            "godot --headless --main-pack build/game.pck --quit-after 60",
            "godot --headless --path . --export-release Windows build/game.exe",
            "./build/game.console.exe --headless --quit-after 60"))
        assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
        assert "4.7.2.stable.official" in proc.stdout
        assert proc.stdout.count("berries=42") == 2, proc.stdout[-2000:]
        build = tmp_path / "run" / "ws" / "game" / "build"
        assert (build / "game.pck").is_file() and (build / "game.exe").is_file()
        return
    proc = _jailed(tmp_path, (
        "set -e; godot --headless --version; cd game; "
        "mkdir -p ~/.local/share/godot/export_templates build; "
        f"ln -sfn {inst}/templates ~/.local/share/godot/export_templates/4.7.2.stable; "
        "timeout 300 godot --headless --path . --import; "
        "timeout 300 godot --headless --path . --export-pack Linux build/game.pck; "
        "timeout 120 godot --headless --main-pack build/game.pck --quit-after 60; "
        "timeout 300 godot --headless --path . --export-release Linux build/game.x86_64; "
        "timeout 120 ./build/game.x86_64 --headless --quit-after 60"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "4.7.2.stable.official" in proc.stdout
    assert proc.stdout.count("berries=42") == 2, proc.stdout[-2000:]
    build = tmp_path / "run" / "ws" / "game" / "build"
    assert (build / "game.pck").is_file() and (build / "game.x86_64").is_file()


# A cgo program that includes the X11, GL and ALSA headers Ebitengine's build includes, and
# links ALSA from the pinned packages.
CGO = {
    "go.mod": "module berries\n\ngo 1.25\n",
    "main.go": ('package main\n\n/*\n#cgo LDFLAGS: -lasound\n#include <X11/Xlib.h>\n'
                '#include <X11/extensions/Xrandr.h>\n#include <X11/Xcursor/Xcursor.h>\n'
                '#include <GL/gl.h>\n#include <alsa/asoundlib.h>\n'
                'static const char *berries_alsa(void) { return snd_asoundlib_version(); }\n*/\n'
                'import "C"\n\nimport "fmt"\n\nfunc main() { fmt.Println("alsa=" + '
                'C.GoString(C.berries_alsa())) }\n'),
    "economy.luau": 'print("lune=" .. tostring(6 * 7))\n',
    "place/default.project.json": ('{"name": "Berries", "tree": {"$className": "DataModel", '
                                   '"ReplicatedStorage": {"Shared": {"$path": "src"}}}}\n'),
    "place/src/init.luau": "return 42\n",
}
# On Windows: Ebitengine needs no cgo there, so a Go program alone; and a Rust program, linked
# with the toolchain's own MinGW linker.
WINDOWS_PROGRAMS = {
    "go.mod": "module berries\n\ngo 1.25\n",
    "main.go": 'package main\n\nimport "fmt"\n\nfunc main() { fmt.Println("go=", 6*7) }\n',
    "economy.luau": CGO["economy.luau"],
    "place/default.project.json": CGO["place/default.project.json"],
    "place/src/init.luau": CGO["place/src/init.luau"],
    "crate/Cargo.toml": '[package]\nname = "berries"\nversion = "0.1.0"\nedition = "2021"\n',
    "crate/src/main.rs": 'fn main() { println!("rust={}", 6 * 7); }\n',
}


# The real jail, offline: each other engine's program answers from PATH. Go builds the cgo
# program against the pinned headers; LÖVE's AppImage runs without FUSE; Bob runs on Java 25;
# pygame-ce and Pillow import in its Python; Lune runs a script; Rojo builds a place.
@pytest.mark.skipif(not _jail_ready(), reason="gamedev-skills, Xvfb or bubblewrap is not installed")
def test_the_jail_runs_each_other_engine_from_path(tmp_path):
    inst = install.installed(_pack()).resolve()
    if sys.platform == "win32":
        _files(tmp_path / "run" / "ws", WINDOWS_PROGRAMS)
        proc = _jailed(tmp_path, "", windows=_ps(
            "cargo --version", "rustfmt --version", "go version",
            "go build -o berries.exe .", "./berries.exe",
            "cargo build --offline --manifest-path crate/Cargo.toml",
            "./crate/target/debug/berries.exe",
            "love --version", "java -version 2>&1 | ForEach-Object { \"$_\" }",
            f"java -jar '{inst}/defold/bob.jar' --version",
            "python3 -c \"import pygame, PIL; print('pygame=' + pygame.version.ver, "
            "'pil=' + PIL.__version__)\"",
            "lune run economy.luau", "rojo build place/default.project.json -o place.rbxlx",
            "selene --version", "luau-lsp --version",
            "butler --version 2>&1 | ForEach-Object { \"$_\" }", "node --version",
            "npm --version", "dotnet --version"))
        assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
        out = proc.stdout
        for said in ("cargo 1.99.1", "go1.27.4", "go= 42", "rust=42", "LOVE 11.5", "25.0.5",
                     "1.14.1", "pygame=2.5.8", "pil=13.0.0", "lune=42", "selene 0.32.0",
                     "1.70.1", "v15.32.0", "v24.21.0", "9.0.319"):
            assert said in out, (said, out[-3000:], proc.stderr[-2000:])
        assert (tmp_path / "run" / "ws" / "place.rbxlx").is_file()
        return
    _files(tmp_path / "run" / "ws", CGO)
    proc = _jailed(tmp_path, (
        "set -e; cargo --version; rustfmt --version; go version; "
        "go build -o berries .; ./berries; "
        "love --version; java -version 2>&1; "
        f"java -jar {inst}/defold/bob.jar --version; "
        "python3 -c 'import pygame, PIL; print(\"pygame=\" + pygame.version.ver, "
        "\"pil=\" + PIL.__version__)'; "
        "lune run economy.luau; rojo build place/default.project.json -o place.rbxlx; "
        "selene --version; luau-lsp --version; "
        "butler --version 2>&1; node --version; dotnet --version"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    out = proc.stdout
    assert "alsa=1.2.15" in out, proc.stderr[-3000:]
    for said in ("cargo 1.99.1", "go1.27.4", "alsa=1.2.15", "LOVE 11.5", "25.0.5",
                 "1.14.1", "pygame=2.5.8", "pil=13.0.0", "lune=42", "selene 0.32.0",
                 "1.70.1", "v15.32.0",
                 "v24.21.0", "9.0.319"):
        assert said in out, said
    assert (tmp_path / "run" / "ws" / "place.rbxlx").is_file()
