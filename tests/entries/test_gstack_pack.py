# tests/entries/test_gstack_pack.py
# Purpose: Checks the gstack entry (Garry Tan's software factory of skills), offline: its pin
#   (the commit the v1.104.1.0 tag points to), that its pinned copy is the whole repository,
#   that every skill of it is offered, captain on the person's Capy account through Haskap's
#   Capy bridge and its merges through the person's approval, its iOS device skills on macOS
#   only, on an entry point of their own that runs natively on a Mac with Haskap's Apple device
#   grants, that it is installed as
#   its ./setup builds it (Bun 1.4.4 by Bun's published checksums, `bun run build` on a copy of
#   its source from its own bun.lock, Playwright 1.65.0's own browsers, FFmpeg, gh, glab, gbrain
#   pinned, Haskap's Chrome with its live view), that its skills find their install where they
#   name it and its state is kept with telemetry and the update check off, that its second
#   opinions are Haskap's pinned clients (Claude Code, Codex, Gemini CLI), that its Supabase,
#   ngrok and Capy accounts are the person's own, that pushing and pull requests are Haskap's, and
#   that its entry points are the ones the brief names. The bridge itself and the gh and git gates
#   are tests/entries/test_gstack_capy.py's. On Windows: that it is built with a compiled
#   Chrome and runs its browser's server on Node, and, in its host's real jail where it is
#   installed, that its browser reads a page and a headed one has its live view.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

from harness.entries import (
    accounts,
    areas,
    manifest,
    packs,
    registry,
    support,
    upstream,
)
from tests.support.sources import assert_source, needs_source

ID = "gstack"
COMMIT = "306ff23b9d2bd7951b7f6c408c7376f3237520c9"
# Every skill of it but the ones left out, each by its SKILL.md name.
LEFT_OUT: set[str] = set()
POINTS = ["review-change", "review-plan", "test-and-fix", "design", "update-docs", "ship",
          "ios-device"]
# Its skills that drive an iPhone or iPad over USB with Xcode: on a Mac only.
IOS_DEVICE = {"ios-qa", "ios-fix", "ios-design-review"}
# Bun 1.4.4's zips, by its SHASUMS256.txt.
BUN = {"linux-x64": "bf8ccbfb2b0b80159e0f9a6d15c55317add8077534dbc6130a3edb52fccb395c",
       "linux-arm64": "baa6bb36f51d6e58561e02bbea825038a9df454f673d6d776e8bbf86f8c7850e",
       "darwin-arm64": "c240d7f0ccb90c263a849fcdb09b7ee62630d921348ed6aafda86b9d577bc510",
       "darwin-x64": "50a3491f73abc2fe81673171a85762d3bc2cc1680ccecadd983de99adf77977e",
       "windows-x64": "cd2c0fccc78f3ede1f50ca827a15f063eda13d4d150a3d0674f4f6e323d864a5"}
UNIX = ("linux-x64", "linux-arm64", "darwin-arm64", "darwin-x64")


def _entry() -> registry.Entry:
    e = registry.get(ID)
    assert e is not None, "gstack is not listed in adapters/index.yaml"
    return e


def _its_skills(root) -> dict[str, str]:
    # {SKILL.md name: folder} of every skill folder at its top, and its root skill.
    out = {packs.frontmatter(root / "SKILL.md")["name"]: "."}
    for f in sorted(root.glob("*/SKILL.md")):
        name = packs.frontmatter(f).get("name")
        out.setdefault(name, f.parent.name)
    return out


def test_its_pin_its_licence_and_its_whole_source():
    e = _entry()
    m = e.manifest
    assert ID in registry.listed()
    assert_source(e)
    assert packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/garrytan/gstack", COMMIT, "v1.104.1.0", "MIT")
    assert areas.is_free(m.upstream.licence) and areas.area(m) == areas.MAIN
    assert m.kind == "skill-pack" and (m.shelf, m.group) == ("software", "skills")
    assert "Copyright (c) 2026 Garry Tan" in (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    record = upstream.read_record(e.source_dir)
    # Imported whole: no --keep paths, its programs, browser and lockfile among it.
    assert record["commit"] == COMMIT and "paths" not in record
    assert upstream.tree_sha256(e.source_dir) == record["tree_sha256"]
    for part in ("bin/gstack-skill-start", "browse/src/cli.ts", "bun.lock", "package.json",
                 "scripts/build.sh", "setup"):
        assert (e.source_dir / part).is_file(), part


def test_it_offers_every_skill_but_the_ones_left_out_for_their_reasons():
    needs_source(ID)
    e = _entry()
    offered = {s.name: s.path for s in e.manifest.pack.skills}
    its = _its_skills(e.source_dir)
    assert set(offered) == set(its) - LEFT_OUT and LEFT_OUT <= set(its)
    # Each offered under its SKILL.md's own name, from its own folder (connect-chrome is a second
    # folder of open-gstack-browser, offered once).
    for name, path in offered.items():
        assert packs.frontmatter(e.source_dir / path / "SKILL.md").get("name") == name
    assert offered["gstack-ship"] == "ship" and offered["gstack"] == "."
    assert "connect-chrome" not in offered.values()
    # Why each is left out is said where it is decided.
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for name in LEFT_OUT:
        assert name in text.split("schema: 1")[0], name


def test_its_ios_device_skills_run_on_a_mac_on_their_own_entry_point(monkeypatch):
    m = _entry().manifest
    skills = {s.name: s for s in m.pack.skills}
    for name in IOS_DEVICE:
        s = skills[name]
        assert set(s.platforms) == {"darwin-arm64", "darwin-x64"} and s.risk == "R2", name
        assert "Mac with Xcode" in s.note and "iPhone or iPad" in s.note, name
    # ios-clean and ios-sync work on the source: everywhere.
    assert not skills["ios-clean"].platforms and not skills["ios-sync"].platforms
    point = next(p for p in m.entry_points if p.id == "ios-device")
    assert point.apple_devices and point.uses == "change"
    assert [p.id for p in m.entry_points if p.apple_devices] == ["ios-device"]
    # Refused off a Mac and on a machine; on a Mac it runs natively, without the public web
    # (no Linux VM is asked for), while the pack's other entry points still go to the VM.
    monkeypatch.setattr(support.sys, "platform", "linux")
    assert "Mac with Xcode" in support.point_refusal(m, "ios-device")
    assert support.point_refusal(m, "review-change") == ""
    monkeypatch.setattr(support.sys, "platform", "darwin")
    assert support.point_refusal(m, "ios-device") == ""
    assert "Mac with Xcode" in support.point_refusal(m, "ios-device", "machine")
    assert support.apple_point(m, "ios-device") and not support.apple_point(m, "ship")
    # Its page says where it runs.
    assert {"what": "ios-device: where it runs",
            "why": "Only on a Mac with Xcode, with your iPhone or iPad plugged in"} in \
        support.declared(m)


def test_it_is_installed_as_its_setup_builds_it():
    needs_source(ID)
    m = _entry().manifest
    i = m.install
    assert i.method == "release" and i.program == "bun/bun"
    assert {p: d.sha256 for p, d in i.release.items()} == BUN
    for d in i.release.values():
        assert d.url.startswith("https://github.com/oven-sh/bun/releases/download/bun-v1.4.4/")
    b, gbrain = i.bun_builds
    assert (b.source, b.to, b.bun) == (".", "gstack", "bun/bun")
    # gbrain at the release current at gstack's pin, from its archive, built where it is.
    (src,) = i.data
    assert src.url.endswith("/garrytan/gbrain/tar.gz/3a360389f152e62ccb627ab96eccfad8a9204e75")
    assert (src.to, gbrain.source, gbrain.installed) == ("gbrain", "gbrain", True)
    assert m.pack.tools["gbrain"] == "gbrain/src/cli.ts"
    # Haskap's Chrome and live view, copied in from the adapter and named to gstack.
    assert {"bin/chrome", "bin/live-view.ts"} <= set(b.makes)
    assert m.pack.env["GSTACK_CHROMIUM_PATH"] == "{install}/bin/chrome" and m.sandbox.preview
    # Its own build, unmodified, then the seed of its state.
    assert b.steps[0] == ("bun", "run", "build")
    for made in ("gstack/browse/dist/browse", "gstack/make-pdf/dist/pdf",
                 "gstack/design/dist/design", "gstack-state/config.yaml"):
        assert made in b.makes
    seed = " ".join(b.steps[1])
    # (Its update check stays on, as upstream's: gstack-upgrade is Haskap's, with approval.)
    assert "telemetry: off" in seed and "update_check" not in seed
    assert "raw.githubusercontent.com" in m.network.hosts
    assert m.pack.tools["gstack-upgrade-request"] == "bin/gstack-upgrade-request"
    assert ".telemetry-prompted" in seed
    # Playwright 1.65.0's own browsers (revision 1254), its FFmpeg, gh and glab, everywhere
    # (on Windows Node too, which its browser's server runs on there).
    for plat, downloads in i.extra.items():
        where = {d.to for d in downloads}
        assert {"browsers/chromium_headless_shell-1254", "ffmpeg/bin", "gh", "glab"} <= where
        # (On Windows the full Chrome does not start in its sandbox: Headless Shell alone.)
        assert ("browsers/chromium-1254" in where) == (plat != "windows-x64"), plat
        for d in downloads:
            if d.to.startswith("browsers/"):
                assert "/builds/cft/158.0.8127.18/" in d.url and d.size
    assert set(i.extra) == set(i.release) == set(BUN)
    # The browsers its pinned playwright-core asks for (bun.lock: playwright-core@1.65.0).
    assert '"playwright-core@1.65.0"' in (_entry().source_dir / "bun.lock").read_text()
    assert m.pack.env["PLAYWRIGHT_BROWSERS_PATH"] == "{install}/browsers"
    assert m.pack.env["GSTACK_CHROMIUM_NO_SANDBOX"] == "1"


# On Windows: Bun's Windows zip, its build in Git for Windows' bash (gstack's own Windows setup),
# Haskap's Chrome compiled from shim/chrome.ts (Windows runs no #! script by its name), and the
# Node its browser's server runs on there.
def test_on_windows_it_is_built_with_a_compiled_chrome_and_runs_its_server_on_node():
    e = _entry()
    i = e.manifest.install
    assert i.programs == {"windows-x64": "bun/bun.exe"}
    assert i.release["windows-x64"].url.endswith("/bun-v1.4.4/bun-windows-x64.zip")
    b = i.bun_builds[0]
    assert set(b.platform_steps) == {"windows-x64"}
    compile_, drop = b.platform_steps["windows-x64"]
    assert compile_[:3] == ("bun", "build", "--compile")
    assert "{adapter}/shim/chrome.ts" in compile_ and compile_[-1] == "{install}/bin/chrome"
    assert 'rm -f "$1/bin/chrome"' in drop[2]
    win = {d.to: d for d in i.extra["windows-x64"]}
    assert win["browsers/chromium_headless_shell-1254"].url.endswith(
        "/158.0.8127.18/win64/chrome-headless-shell-win64.zip")
    assert win["browsers/chromium_headless_shell-1254"].sha256 == (
        "fdd3721ad0299ddd419d170ce8ab89aecf8631d157b85215474b4a70c8dcd061")
    assert win["node"].url.endswith("/v24.21.0/node-v24.21.0-win-x64.zip")
    # Its browser's server on Windows is its Node bundle, which its browse starts as `node`.
    cli = (e.source_dir / "browse" / "src" / "cli.ts").read_text(encoding="utf-8")
    assert "server-node.mjs" in cli and "Bun.spawnSync(['node'" in cli
    chrome = (e.adapter_dir / "shim" / "chrome.ts").read_text(encoding="utf-8")
    for part in ("chrome-headless-shell-win64", "--remote-debugging-port", "live-view.ts",
                 "stdio.push(3, 4)", "158.0.8127.18", "--no-sandbox"):
        assert part in chrome, part
    assert "chrome-win64" not in chrome


def test_its_skills_find_their_install_and_its_state_is_kept():
    p = _entry().manifest.pack
    assert p.home_links == {".claude/skills/gstack": "gstack"}
    assert p.env["GSTACK_ROOT"] == "{install}/gstack"
    assert (p.checkout.source, p.checkout.env) == ("gstack-state", "GSTACK_STATE_ROOT")
    assert p.checkout.env_also == ("GBRAIN_HOME",)
    assert p.tools["bun"] == p.tools["bunx"] == "bun/bun"
    assert {"browse", "make-pdf", "ffmpeg", "gh", "glab", "gstack-runaway"} <= set(p.tools)

    # On Windows the Node its browser's server runs on there; its programs are found as their
    # .exe builds, its scripts run by their #! line (as tests/entries/test_windows_pack_tools.py).
    assert p.platform_tools["windows-x64"] == {"node": "node/node.exe"}

def test_captain_runs_on_the_person_s_capy_account_and_merges_only_with_their_yes():
    needs_source(ID)
    e = _entry()
    m = e.manifest
    captain = next(s for s in m.pack.skills if s.name == "captain")
    assert (captain.path, captain.risk) == ("captain", "R3") and "yes on the run page" in captain.note
    # Capy's API with the person's organization key, billed to their Capy organization.
    capy = accounts.ACCOUNTS["capy"]
    assert [f.env for f in capy.fields] == ["CAPY_API_KEY"] and capy.billed
    assert "api.capy.ai" in m.network.hosts and "capy" in m.accounts
    # Capy's tools by their own names, only with the account connected; the approval of GitHub
    # writes always, waiting for the person's answer.
    server = m.pack.mcp["gstack"]
    assert server.command == "bun/bun" and server.args[-1] == "{install}/bin/gstack-mcp.ts"
    assert "--no-env-file" in server.args and server.asks
    assert server.tools == ("allow_github_writes",)
    assert {"thread_list", "thread_get", "thread_create", "thread_message", "thread_archive",
            "subagent_list", "subagent_stop", "captain_crew", "captain_digest",
            "automation_create"} <= set(server.by_account["capy"].tools)
    # The bridge, its runner and the gates copied into the installation, gh and git the gates
    # (the pinned gh beside them), capy-run on PATH.
    b = m.install.bun_builds[0]
    for f in ("bin/capy.ts", "bin/capy-run.ts", "bin/gstack-mcp.ts", "bin/gh", "bin/git"):
        assert f in b.makes, f
    assert (m.pack.tools["gh"], m.pack.tools["git"], m.pack.tools["capy-run"]) == (
        "bin/gh", "bin/git", "bin/capy-run.ts")
    assert any(d.to == "gh" for d in m.install.extra["linux-x64"])
    for name in ("capy.ts", "capy-run.ts", "gstack-mcp.ts", "gh", "git"):
        assert (e.adapter_dir / "shim" / name).is_file(), name
    # Upstream installs it only on Capy, and runs it on Capy's in-thread tools, which the bridge
    # gives by their names.
    src = e.source_dir
    assert 'GSTACK_CREW_SKILLS="captain"' in (src / "bin" / "gstack-install-registry.sh").read_text()
    bridge = (e.adapter_dir / "shim" / "capy.ts").read_text()
    for name in ("thread", "subagent", "capy"):
        assert f"tools.{name}." in (src / "runaway-stopper" / "SKILL.md").read_text() + (
            src / "crew" / "docs" / "captain.md").read_text()
        assert f"    {name}: {{" in bridge, name


def test_its_second_opinions_are_the_pinned_clients_on_the_run_s_grant():
    m = _entry().manifest
    assert set(m.pack.clients) == {"claude-code", "codex", "gemini-cli"}
    assert {r.provider for r in m.pack.tool_routes} == {"anthropic", "openai", "gemini"}
    assert m.network.models == "proxy-only"


def test_nothing_is_sent_to_gstack():
    e = _entry()
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert "telemetry" in text and "update check" in text
    # (gstack's telemetry is a supabase.co project; the person's Supabase account is
    # api.supabase.com, for gbrain.)
    assert not re.search(r"supabase\.co(?!m)|GSTACK_TELEMETRY", text)
    assert not any(h.endswith(".supabase.co") or "gstack" in h for h in e.manifest.network.hosts)


def test_its_accounts_are_the_person_s_own_and_optional():
    m = _entry().manifest
    assert set(m.accounts) == {"github", "gitlab", "ubicloud", "supabase", "ngrok", "capy"}
    assert all(not u.required for u in m.account_use.values())
    ubi = accounts.ACCOUNTS["ubicloud"]
    assert [f.env for f in ubi.fields] == ["UBICLOUD_API_KEY"] and ubi.billed
    assert {"api.ubicloud.com", "api.supabase.com", "connect.ngrok-agent.com"} <= set(
        m.network.hosts)
    assert [f.env for f in accounts.ACCOUNTS["ngrok"].fields] == ["NGROK_AUTHTOKEN"]
    assert [f.env for f in accounts.ACCOUNTS["supabase"].fields] == [
        "SUPABASE_ACCESS_TOKEN", "GBRAIN_POOLER_URL"]
    assert m.network.account_ports["GBRAIN_POOLER_URL"] == (5432, 6543)


def test_its_brief_says_how_it_runs_here(tmp_path, monkeypatch):
    e = _entry()
    raw = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in raw
    monkeypatch.setattr(packs, "tools", lambda pack: (tmp_path / "inst", ()))
    text = packs.brief(e, tmp_path / "out", point=e.manifest.entry_points[0])
    assert e.source_dir.as_posix() in text and "{source}" not in text and "{install}" not in text
    assert f"{(tmp_path / 'inst').as_posix()}/gstack/.agents/skills/gstack-claude-code/SKILL.md" in text
    lowered = text.lower()
    assert "~/.claude/skills/gstack" in text and "never push" in lowered
    assert "pull request" in lowered and "gstack-claude-code" in text
    for point in e.manifest.entry_points:
        assert f"`{point.id}`" in raw, point.id
    for name in ("gstack-ship", "qa", "design-shotgun", "document-generate", "ubicloud",
                 "captain", "runaway-stopper", "capy-run", "allow_github_writes",
                 *sorted(IOS_DEVICE)):
        assert f"`{name}`" in raw, name


def test_it_works_on_every_connection_with_one_graph_per_entry_point():
    m = registry.load_one(ID).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    assert [p.id for p in m.entry_points] == POINTS
    assert set(m.graph.entry_points) == {p.id for p in m.entry_points}


def test_its_chrome_runs_the_pinned_builds_and_a_live_view_beside_a_headed_one(tmp_path):
    import platform
    import shutil
    import subprocess

    if platform.system() != "Linux":
        return
    shim = _entry().adapter_dir / "shim"
    root = tmp_path / "inst"
    (root / "bin").mkdir(parents=True)
    shutil.copy(shim / "chrome", root / "bin" / "chrome")
    arch = "linux-arm64" if platform.machine() == "aarch64" else "linux64"
    say = "#!/bin/sh\necho {name} \"$@\"\n"
    for rel, name in ((f"chromium-1254/chrome-{arch}/chrome", "full"),
                      ((f"chromium_headless_shell-1254/chrome-headless-shell-{arch}/"
                       "chrome-headless-shell"), "shell")):
        f = root / "browsers" / rel
        f.parent.mkdir(parents=True)
        f.write_text(say.format(name=name))
        f.chmod(0o755)
    (root / "bun").mkdir()
    (root / "bun" / "bun").write_text("#!/bin/sh\necho \"$@\" > \"$0.called\"\n")
    (root / "bun" / "bun").chmod(0o755)
    chrome = str(root / "bin" / "chrome")
    out = subprocess.run([chrome, "--headless", "about:blank"], capture_output=True, text=True,
                         check=True).stdout.split()
    assert out[:2] == ["shell", "--no-sandbox"] and not (root / "bun" / "bun.called").exists()
    out = subprocess.run([chrome, "--load-extension=x"], capture_output=True, text=True,
                         check=True).stdout.split()
    assert out[0] == "full" and "--headless=new" in out
    assert "--remote-debugging-port=9222" in out and "--remote-debugging-address=127.0.0.1" in out
    import time

    for _ in range(50):
        if (root / "bun" / "bun.called").exists():
            break
        time.sleep(0.05)
    assert (root / "bun" / "bun.called").read_text().split() == [
        str(root / "bin" / "live-view.ts"), "7690", "9222"]


def _ready() -> bool:
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get(ID)
    return e is not None and install.installed(e) is not None and _bwrap_works()


# Returns: The POSIX shell a host runs a command line with: the jail's /bin/sh; on Windows the
#   pinned BusyBox's sh (harness.runtime.toolchains.busybox), copied into ``into`` (a folder the
#   jail may use: a host is given no other there).
def _shell(into) -> list[str]:
    import shutil
    import sys

    import pytest

    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
    return [str(shutil.copy2(busybox, into / busybox.name)), "sh", "-c"]


# A page its browser opens, served in the jail itself on its own loopback by the pinned Bun.
PAGE_PORT = 8771
SERVE = (f"bun -e \"Bun.serve({{port: {PAGE_PORT}, hostname: '127.0.0.1', fetch: () => "
         "new Response('<title>Haskap</title><h1>gstack reads this page</h1>', {headers: "
         "{'content-type': 'text/html'}})}); setTimeout(() => {}, 600000)\" &")


# Returns: The finished run of ``line`` in its host's (Claude Code's) real jail with gstack as
#   its skill pack and no way out (a socket nothing answers), as its skills run their commands:
#   by the shell of commands, with gstack's tools first on its PATH.
def _jailed(tmp_path, line: str):
    import subprocess

    from harness.entries import broker
    from harness.runtime import winsock_unix
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    shell = _shell(run)
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": ID, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*shell, line],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), "BROWSE_PARENT_PID": "0",
                            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=2400, check=False)
    finally:
        relay.close()
        b.stop()


# In its host's real jail its compiled browser (Bun's `browse`, with its server on the pinned Node
# on Windows) drives the pinned Chrome Headless Shell through Haskap's Chrome (bin/chrome) to a
# page and reads it.
def test_jailed_its_browser_reads_a_page(tmp_path):
    import pytest

    if not _ready():
        pytest.skip("gstack is not installed here, or no sandbox")
    url = f"http://127.0.0.1:{PAGE_PORT}/"
    proc = _jailed(tmp_path, f"{SERVE}\nbrowse goto {url} && browse text; s=$?; browse stop; "
                             "exit $s")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "gstack reads this page" in proc.stdout, out[-3000:]


# In its host's real jail a headed launch of its browser (gstack's own, as open-gstack-browser
# starts it) runs the pinned Chrome without a window through Haskap's Chrome, which starts the
# live view the run's page opens: its page answers on port 7690, and shows the browser's tab.
def test_jailed_a_headed_browser_has_its_live_view(tmp_path):
    import pytest

    if not _ready():
        pytest.skip("gstack is not installed here, or no sandbox")
    url = f"http://127.0.0.1:{PAGE_PORT}/"
    probe = ("bun -e \"const r = await fetch('http://127.0.0.1:7690/'); "
             "console.log(r.status, (await r.text()).includes('gstack browser'))\"")
    proc = _jailed(tmp_path, f"{SERVE}\nbrowse connect && browse goto {url} && sleep 2 && "
                             f"{probe}; s=$?; browse disconnect; browse stop; exit $s")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "200 true" in proc.stdout, out[-3000:]
