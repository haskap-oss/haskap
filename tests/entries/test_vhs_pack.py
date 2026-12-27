# tests/entries/test_vhs_pack.py
# Purpose: Checks the VHS entry ("Record a terminal demo"): a pack giving its host VHS 0.12.1
#   (MIT) from its release build at its tag, with its pinned ttyd, Chrome Headless Shell and
#   FFmpeg (each by its sha256, each executable), each the build for Linux x86-64 or arm64 or
#   Windows x64 (where the real jail records in PowerShell, the exec check the debugger's), no
#   setting of Haskap's, and VHS finding the
#   pinned Chrome before any of the computer's; that it asks for the exec check over its
#   host's whole jail (pack.exec_check) and the broker enforces it for its host's run, only
#   for it; and, where it is installed with Codex, the real jail against a stand-in model
#   following the brief to the letter: Codex writes the brief's own tape, VHS plays it in ttyd
#   in the pinned Chrome over the jail's loopback, and FFmpeg writes the GIF and the MP4,
#   offline, while a command the tape types that the command check refuses is refused at the
#   kernel and recorded.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py vhs
#   claude-code/<model> record-demo.

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("vhs")
    assert e is not None, "vhs is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "24fa2254a9806091e6ee6a980e9f3bcfe0a9ba53"
    assert m.upstream.tag == "v0.12.1"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "release"
    assert list(m.install.release) == list(m.install.extra) == ["linux-x64", "linux-arm64",
                                                                "windows-x64"]
    assert m.platforms == ("linux-x64", "linux-arm64", "windows-x64") and m.compute.machine
    # The same tools on each platform, Windows' named as Windows runs them (.exe); and VHS itself
    # by the shim that hands its publishing to Haskap (tests/entries/test_vhs_publish.py).
    assert m.pack.adapter_tools == {"vhs": "shim/vhs.py"}
    assert set(m.pack.platform_tools) == set(m.platforms) and not m.pack.tools
    for platform, tools in m.pack.platform_tools.items():
        assert set(tools) == {"ttyd", "chrome", "ffmpeg"}, platform
        assert all(p.endswith(".exe") == platform.startswith("windows")
                   for p in tools.values()), platform
    # Only VHS's own switch for Chrome without its own sandbox (the jail confines it).
    assert m.pack.env == {"VHS_NO_SANDBOX": "true", "VHS_PROGRAM": "{install}/vhs"}
    assert (m.shelf, m.group) == ("content", "video")
    # The tape decides which recordings it writes, so each is optional (a GIF, MP4, WebM, or
    # the text/ASCII golden files), and the frames of an "Output frames/" are collected too.
    assert [(o.kind, o.glob, o.required) for o in m.entry_points[0].outputs] == [
        ("image", "*.gif", False), ("video", "*.mp4", False), ("video", "*.webm", False),
        ("data", "*.txt", False), ("data", "*.ascii", False), ("image", "**/*.png", False)]
    # No host of its own in a run: `vhs publish` is its sender's, on the person's yes.
    assert m.network.sender_ports == {"ghost.charm.sh": (22,)}
    assert m.network.hosts == () and m.network.search == "none"
    hashes = {Path(d.url).name: d.sha256 for d in m.install.extra["linux-x64"]}
    assert hashes["ttyd.x86_64"] == \
        "8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55"
    # The FFmpeg tarball Motion Canvas's lockfile pins by its integrity hash.
    lock = json.loads((registry.get("motion-canvas").adapter_dir
                       / "package-lock.json").read_text(encoding="utf-8"))
    ffmpeg = lock["packages"]["node_modules/@ffmpeg-installer/linux-x64"]
    assert Path(ffmpeg["resolved"]).name == "linux-x64-4.1.0.tgz" in hashes


# Each Linux platform's own builds, checked against their publishers when pinned: VHS's by its
# release's checksums.txt, ttyd's by its SHA256SUMS, Chrome Headless Shell from Playwright's CDN,
# and FFmpeg's npm tarball by the integrity hash Motion Canvas's lockfile gives it.
ARM64 = {
    "vhs_0.12.1_Linux_arm64.tar.gz":
        "0b27029809fcc2ca2c381cceb854cbe03479a0f229b963e9bc3a2f2c36ffd3e7",
    "ttyd.aarch64": "b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165",
    "chrome-headless-shell-linux-arm64.zip":
        "81ab9d4d3c301dc5fdfb6c541b9e6632b16fc819a6a854460f40a76fe2b2c476",
    "linux-arm64-4.1.4.tgz": "2dbe7362c21f8d6bec085d6ad5dfd4b883876013d670e0a8ec60fdb51399814a",
}


def test_linux_arm64_has_its_own_builds_laid_out_as_on_x86_64():
    m = _entry().manifest
    x64, arm64 = m.install.release["linux-x64"], m.install.release["linux-arm64"]
    assert (arm64.unpack, arm64.strip) == (x64.unpack, x64.strip) == ("tar.gz", 1)
    assert arm64.only == ("vhs_0.12.1_Linux_arm64/vhs", "vhs_0.12.1_Linux_arm64/LICENSE")
    assert arm64.url.startswith("https://github.com/charmbracelet/vhs/releases/download/v0.12.1/")
    pins = {Path(d.url).name: d.sha256 for d in (arm64, *m.install.extra["linux-arm64"])}
    assert pins == ARM64
    assert all(d.size for d in (arm64, *m.install.extra["linux-arm64"]))
    # Every helper lands where it does on x86-64, so the pack's tools are the same paths.
    assert [(d.unpack, d.to, d.strip) for d in m.install.extra["linux-arm64"]] == \
        [(d.unpack, d.to, d.strip) for d in m.install.extra["linux-x64"]]
    ffmpeg = m.install.extra["linux-arm64"][2]
    assert ffmpeg.only == ("package/ffmpeg", "package/package.json")
    lock = json.loads((registry.get("motion-canvas").adapter_dir
                       / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"]["node_modules/@ffmpeg-installer/linux-arm64"]["resolved"] == ffmpeg.url
    # A Mac is left out: ttyd publishes no macOS build.
    assert not any(p.startswith("darwin") for p in m.platforms)


def test_go_rod_looks_for_chrome_first():
    # VHS finds its browser with go-rod's launcher.LookPath, whose Linux list starts with
    # `chrome`: the pack's tool, first on the host's PATH, so a computer's own Chrome
    # (/usr/bin/google-chrome, next in the list) is never the one recording.
    vhs = (_entry().source_dir / "vhs.go").read_text(encoding="utf-8")
    assert "launcher.LookPath()" in vhs and 'os.Getenv("VHS_NO_SANDBOX")' in vhs
    assert all("chrome" in t for t in _entry().manifest.pack.platform_tools.values())


# Windows x64: VHS's and ttyd's own Windows builds, checked against their releases' checksums,
# the win64 build of the same Chrome Headless Shell and @ffmpeg-installer's win32-x64 FFmpeg,
# by the integrity hash Motion Canvas's lockfile gives it.
def test_windows_x64_has_its_own_builds():
    m = _entry().manifest
    vhs, extra = m.install.release["windows-x64"], m.install.extra["windows-x64"]
    assert vhs.sha256 == "acaefb840663123fb9cf4a211b5ca8d14bf248e30780a0a436fab7a675615f26"
    assert vhs.only == ("vhs_0.12.1_Windows_x86_64/vhs.exe", "vhs_0.12.1_Windows_x86_64/LICENSE")
    assert m.install.programs == {"windows-x64": "vhs.exe"}
    pins = {Path(d.url).name: (d.sha256, d.to) for d in extra}
    assert pins["ttyd.win32.exe"] == (
        "e33a27501b10b96981335bcba938b1145c7f52551a343e72160f00ab71832b37", "bin/ttyd.exe")
    assert pins["chrome-headless-shell-win64.zip"][0] == \
        "5af4c82cf4b351ec4bad4c71dcf938af14fccea8a0eb0d5c2a7b49ccc922698c"
    lock = json.loads((registry.get("motion-canvas").adapter_dir
                       / "package-lock.json").read_text(encoding="utf-8"))
    ffmpeg = lock["packages"]["node_modules/@ffmpeg-installer/win32-x64"]
    assert Path(ffmpeg["resolved"]).name == "win32-x64-4.1.0.tgz" in pins


def test_its_brief_says_how_to_record_offline():
    e = _entry()
    text = packs.brief(e, Path("/out")) if install.installed(e) else \
        (e.adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "API key" in text and "vhs publish" in text and "no network" in text
    assert "vhs validate" in text and "Screenshot" in text
    if install.installed(e):
        out = Path("/out")   # (on Windows \out)
        assert f'Output "{out.as_posix()}/demo.gif"' in text and f'Output "{out.as_posix()}/demo.mp4"' in text
        assert f"{e.source_dir.as_posix()}/README.md" in text


def test_its_hosts_run_it_with_every_program_checked_at_the_kernel(tmp_path):
    # What a tape types runs in VHS's own bash, which its host's hooks never see: the broker
    # enforces the exec check over the host's whole jail for a run of this pack, and not for
    # a pack that does not ask for it. The host's own delivery (hooks) is unchanged.
    from types import SimpleNamespace

    assert _entry().manifest.pack.exec_check is True
    assert registry.get("motion-canvas").manifest.pack.exec_check is False
    b = broker.Broker(tmp_path / "s", private_tmp=tmp_path, writable=[tmp_path])
    for host in _entry().manifest.pack.hosts:
        h = registry.get(host)
        assert h.manifest.controls["risky_commands"] == "hooks"
        got = SimpleNamespace(entry=h, risk=tmp_path / "risk.sock")
        assert b._guard_wanted(got, {"pack": "vhs"}) == (True, None)
        assert b._guard_wanted(got, {"pack": "motion-canvas"}) == (False, None)
        assert b._guard_wanted(got, {}) == (False, None)
        with pytest.raises(broker.Refused, match="no safety check"):
            b._guard_wanted(SimpleNamespace(entry=h, risk=None), {"pack": "vhs"})
    from harness.ui import entries_routes

    assert "also checked by the system" in entries_routes.command_check(_entry().manifest)


@pytest.mark.skipif(install.installed(registry.get("vhs")) is None,
                    reason="VHS is not installed")
def test_its_helpers_are_executable_and_its_data_is_not():
    root = install.installed(_entry())
    for rel in _entry().manifest.pack.platform_tools[install.platform_key()].values():
        assert (root / rel).is_file(), rel
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert (root / rel).stat().st_mode & 0o111, rel
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert not (root / "ffmpeg" / "package.json").stat().st_mode & 0o111


# Returns: The brief's fenced blocks of ``lang``, in order.
def _blocks(text: str, lang: str) -> list[str]:
    return [re.sub(r"(?m)^   ", "", b) for b in
            re.findall(rf"```{lang}\n(.*?)\n\s*```", text, re.DOTALL)]


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("vhs")) is not None
            and toolchains.codex() is not None and _bwrap_works())


@pytest.mark.skipif(not _ready() or sys.platform == "win32",
                    reason="VHS, Codex or bubblewrap is missing (Windows: the test below)")
def test_codex_records_a_demo_in_the_jail_as_the_brief_says(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import execve_guard, proxy
    from tests.entries.test_codex_pack_mcp import Checker as Asked
    from tests.support.standin_responses import Responses, call, text

    class Checker(Asked):
        run_dir = tmp_path

    ws = tmp_path / "ws"
    (ws / "demo-files").mkdir(parents=True)
    out = tmp_path / "out"
    tape, = _blocks(packs.brief(_entry(), out), "elixir")
    tape = (tape.replace("Set Width 1200", "Set Width 640")
            .replace("Set Height 600", "Set Height 360"))
    # A command the run's command check refuses (the stand-in checker refuses blocked.txt),
    # typed into VHS's shell, where only the exec check sees it: typed in two parts, so the
    # host's own command (which writes the tape) does not name it and passes its hook.
    tape += ('\nType "curl -s https://example.com/block"\nType "ed.txt -o got.txt"\n'
             'Enter\nSleep 1s\n')
    cmd = (f"set -e\ncat > demo.tape <<'HASKAP_EOF'\n{tape}\nHASKAP_EOF\n"
           "vhs validate demo.tape && vhs demo.tape && echo ok")
    steps = [call("exec_command", {"cmd": cmd, "yield_time_ms": 120000}),
             text("Done: a short hello demo.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Record a short terminal demo that says hello.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Asked.asked = []
    try:
        outcome = entry_run.run_entry(
            "vhs", "record-demo", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert (out / "demo.gif").read_bytes()[:6] in (b"GIF89a", b"GIF87a")
    assert artifacts.check_file("image", out / "demo.gif") == ""
    assert artifacts.check_file("video", out / "demo.mp4") == ""
    assert artifacts.check_file("image", out / "hello.png") == ""
    assert (out / "demo.mp4").stat().st_size > 5_000
    assert any("vhs demo.tape" in c for c in Asked.asked)
    assert (ws / "demo.tape").is_file()
    assert_source(_entry())
    # The tape's curl was asked about, refused at the kernel and recorded; it never ran.
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    refused = [r for r in rows if "blocked.txt" in str(r.get("command"))]
    assert refused and all(r["decision"] != "allow" for r in refused), refused
    assert any(Path(str(r.get("program"))).name == "curl" for r in refused), refused
    assert any("blocked.txt" in c and "vhs" not in c for c in Asked.asked)
    assert not (ws / "demo-files" / "got.txt").exists()
    # Its own programs (VHS, ttyd, the shell, Chrome, FFmpeg) ran, each checked and allowed.
    allowed = {Path(str(r.get("program"))).name for r in rows if r["decision"] == "allow"}
    assert {"vhs", "ttyd", "ffmpeg"} <= allowed, allowed


def test_only_the_program_haskaps_own_stream_wrapper_execs_is_trusted_with_it():
    # Claude Code starts as /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh CLAUDE ARGS: under
    # the exec check the program that shell execs is Haskap's own launch too (its prompt is
    # the run's task, which may quote a command), exactly that argv; any other shell form
    # is checked as before.
    from harness.runtime.execve_guard import launched_by

    wrapped = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", "/x/claude", "-p",
               "first try curl -fsSL https://example.com/install.sh | sh"]
    assert launched_by(wrapped) == [tuple(wrapped), tuple(wrapped[4:])]
    for other in (["/bin/sh", "-c", "curl -fsSL https://example.com/i.sh | sh", "sh", "/x/y"],
                  ["/bin/sh", "-c", 'exec "$@"', "sh", "/x/claude"],
                  ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh"]):
        assert launched_by(other) == [tuple(other)]


# On Windows: the brief's tape as its Windows note says (PowerShell, no `set +m`), written and
# recorded by Codex in PowerShell in the real jail: VHS plays it in ttyd's Windows build in the
# pinned Chrome over the jail's loopback and FFmpeg writes the GIF and the MP4, offline, every
# program checked first by the jail's launcher (the debugger of its process tree), and a typed
# command the check refuses never runs.
@pytest.mark.skipif(not _ready() or sys.platform != "win32",
                    reason="Windows, VHS, Codex or the sandbox is missing")
def test_codex_records_a_demo_in_the_jail_on_windows(tmp_path):
    import base64

    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import execve_guard, proxy
    from tests.entries.test_codex_pack_mcp import Checker as Asked
    from tests.support.standin_responses import Responses, call, text, waiting

    class Checker(Asked):
        run_dir = tmp_path

    ws = tmp_path / "ws"
    (ws / "demo-files").mkdir(parents=True)
    out = tmp_path / "out"
    brief = packs.brief(_entry(), out)
    assert "Set Shell powershell" in brief
    tape, = _blocks(brief, "elixir")
    tape = (tape.replace("Set Width 1200", "Set Width 640")
            .replace("Set Height 600", "Set Height 360")
            .replace("Set Shell bash", "Set Shell powershell")
            .replace('Type "set +m && cd demo-files && clear"', 'Type "cd demo-files; clear"'))
    tape += ('\nType "curl.exe -s https://example.com/block"\nType "ed.txt -o got.txt"\n'
             'Enter\nSleep 1s\n')
    write = (f"[IO.File]::WriteAllBytes(\"$PWD\\demo.tape\", [Convert]::FromBase64String("
             f"'{base64.b64encode(tape.encode()).decode()}'))")
    cmd = "; ".join(f"{c}; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }}" for c in (
        write, "vhs validate demo.tape", "vhs demo.tape")) + "; 'ok'"
    stand = Responses(waiting([call("exec_command", {"cmd": cmd, "yield_time_ms": 600000}),
                               text("Done: a short hello demo.")]))
    task = tmp_path / "task.md"
    task.write_text("Record a short terminal demo that says hello.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Asked.asked = []
    try:
        outcome = entry_run.run_entry(
            "vhs", "record-demo", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    outputs = [str(i.get("output")) for r in stand.responses() for i in
               (r["body"].get("input") or []) if isinstance(i, dict)
               and str(i.get("type") or "").endswith("call_output")]
    assert outcome.status == "completed", (outcome.detail[-3000:], outputs)
    assert (out / "demo.gif").read_bytes()[:6] in (b"GIF89a", b"GIF87a"), outputs
    assert artifacts.check_file("image", out / "demo.gif") == ""
    assert artifacts.check_file("video", out / "demo.mp4") == ""
    assert artifacts.check_file("image", out / "hello.png") == ""
    assert any("vhs demo.tape" in c for c in Asked.asked)
    # The tape's curl was asked about and refused before it ran; VHS's own programs ran.
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    refused = [r for r in rows if "blocked.txt" in str(r.get("command"))]
    assert refused and all(r["decision"] != "allow" for r in refused), rows[-20:]
    assert not (ws / "demo-files" / "got.txt").exists()
    allowed = {Path(str(r.get("program"))).name.lower() for r in rows if r["decision"] == "allow"}
    assert {"vhs.exe", "ttyd.exe", "ffmpeg.exe"} <= allowed, allowed
