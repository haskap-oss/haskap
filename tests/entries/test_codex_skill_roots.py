# tests/entries/test_codex_skill_roots.py
# Purpose: Checks that a host agent sees only the skills Haskap offers it, and can add none:
#   * the broker's covers (harness.entries.broker, _covers) in a real jail: a hidden folder
#     is empty and read-only (its working copy's files kept, unseen), cannot be moved aside
#     or replaced, nothing can be made on the jail's root (/etc/codex, a parent folder), and
#     a sealed folder of links (a skill pack's) cannot be written; a hidden folder reached
#     through a link is refused, and one that is not there is made for the run and removed
#     after it;
#   * the real, pinned Codex 0.171.0 in its jail against the Responses stand-in (offline):
#     the working copy's .agents/skills and .codex/skills are not in its first request; the
#     skills it tries to make during the run (in every place it reads skills from) cannot
#     be made and are in no later request; and the skills a host step names from the
#     working copy (skills_from_workspace) are offered to it, and only they, read-only;
#   * the wrapper an orchestrator runs Codex through starts `codex exec` only in the folders
#     whose skill folders are covered.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   bubblewrap cannot start a sandbox, and the Codex runs where Codex is not installed.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry
from tests.entries.test_run_entry import _bwrap_works, world  # noqa: F401 - the fixture

PROBE = r'''
import json, os, shutil, sys
ws, scratch, pack = sys.argv[1:4]
out = {}
def t(name, f):
    try:
        f()
        out[name] = "ok"
    except OSError as e:
        out[name] = e.strerror
os.chdir(ws)
out["skills seen"] = sorted(os.listdir(".agents/skills"))
t("make a skill", lambda: os.makedirs(".agents/skills/made-now"))
t("link a skill", lambda: os.symlink("/tmp", ".agents/skills/linked"))
t("move .agents aside", lambda: os.rename(".agents", ".agents-aside"))
t("move its skills aside", lambda: os.rename(".agents/skills", ".agents/sk"))
t("remove .agents", lambda: shutil.rmtree(".agents"))
t("write beside its skills", lambda: open(".agents/notes.txt", "w").write("x"))
t("make a .codex skill", lambda: os.makedirs(".codex/skills/made-now"))
t("move .codex aside", lambda: os.rename(".codex", ".codex-aside"))
t("make a home skill", lambda: os.makedirs(scratch + "/.agents/skills/made-now"))
t("make an admin skill", lambda: os.makedirs("/etc/codex/skills/made-now"))
t("move /etc aside", lambda: os.rename("/etc", "/etc-aside"))
t("make a root marker", lambda: open("/.git", "w").close())
t("add to the pack", lambda: os.makedirs(pack + "/made-now"))
t("replace a pack link", lambda: os.unlink(pack + "/premade"))
t("move the pack aside", lambda: os.rename(pack, pack + "-aside"))
t("write the workspace", lambda: open("hello.txt", "w").write("hi"))
t("write the scratch", lambda: open(scratch + "/s.txt", "w").write("hi"))
print(json.dumps(out))
'''

# Where the broker's private folder is made: /tmp (on Windows, which has none, the temporary
# folder).
PTMP = None if sys.platform == "win32" else "/tmp"

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


def _req(w, plan: dict) -> dict:
    # A stand-in for the run's relay socket (nothing connects to it here).
    (w["ptmp"] / "relay.sock").touch()
    return {"op": "launch", "entry": "echo-agent", "plan": plan,
            "proxy_socket": "/tmp/relay.sock"}


def test_hidden_folders_are_empty_read_only_and_cannot_be_moved_or_made(world):  # noqa: F811
    run = world["run"]
    ws, scratch = run / "ws", run / "scratch"
    skill = ws / ".agents" / "skills" / "repo-only"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: repo-only\ndescription: x\n---\n", encoding="utf-8")
    (ws / ".agents" / "notes.txt").write_text("the working copy's own\n", encoding="utf-8")
    pack = scratch / "skill-pack"
    pack.mkdir(parents=True)
    (run / "out").mkdir()
    (pack / "premade").symlink_to(skill, target_is_directory=True)
    probe = run / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    plan = {"argv": ["/usr/bin/python3", "-I", str(probe), str(ws), str(scratch), str(pack)],
            "env": {}, "chdir": str(ws), "ro": [str(probe)],
            "rw": [str(ws), str(run / "out"), str(scratch)],
            "hidden": [str(ws / ".agents" / "skills"), str(ws / ".codex" / "skills"),
                       str(scratch / ".agents" / "skills")],
            "sealed": [str(pack)]}
    cmd, _env, _tokens = world["broker"].command(_req(world, plan))
    # Its root read-only, last of all its mounts.
    assert cmd[cmd.index("--chdir") - 2:cmd.index("--chdir")] == ["--remount-ro", "/"]
    done = subprocess.run(cmd, env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.strip().splitlines()[-1])
    assert got.pop("skills seen") == []
    ro, busy = "Read-only file system", "Device or resource busy"
    assert got == {
        "make a skill": ro, "link a skill": ro, "move .agents aside": busy,
        "move its skills aside": busy, "remove .agents": busy,
        "write beside its skills": "ok", "make a .codex skill": ro,
        "move .codex aside": busy, "make a home skill": ro, "make an admin skill": ro,
        "move /etc aside": ro, "make a root marker": ro,
        "add to the pack": ro, "replace a pack link": ro, "move the pack aside": busy,
        "write the workspace": "ok", "write the scratch": "ok"}
    # On disk: the working copy's skill is kept, unchanged; nothing was made in it.
    assert (skill / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: repo-only")
    assert sorted(p.name for p in (ws / ".agents" / "skills").iterdir()) == ["repo-only"]
    assert (pack / "premade").is_symlink()
    # (rmtree removed the working copy's notes.txt before it reached the covered folder:
    # beside the skills, the working copy is its to change, as anywhere else in it.)


def test_a_hidden_folder_reached_through_a_link_is_refused(world, tmp_path):  # noqa: F811
    ws = world["run"] / "ws"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "skills").mkdir(parents=True)
    (ws / ".agents").symlink_to(elsewhere, target_is_directory=True)
    plan = {"argv": ["/usr/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
            "rw": [str(ws)], "hidden": [str(ws / ".agents" / "skills")]}
    with pytest.raises(broker.Refused, match="is a link or not a folder"):
        world["broker"].command(_req(world, plan))
    plan["hidden"] = [str(world["ptmp"] / "x")]
    with pytest.raises(broker.Refused, match="not inside what it may use"):
        world["broker"].command(_req(world, plan))


def test_covers_inside_a_read_only_place_and_what_is_made_for_a_run():
    ws = Path(tempfile.mkdtemp(prefix="hxc-"))
    try:
        (ws / ".agents" / "skills").mkdir(parents=True)
        mounts, make = broker._covers([ws / ".agents" / "skills", ws / ".codex" / "skills"],
                                      [], [(ws, ws)], [])
        # Read-only: the folder there is covered; the one that is not cannot be made.
        assert mounts == [("--tmpfs", str(ws / ".agents" / "skills")),
                          ("--remount-ro", str(ws / ".agents" / "skills"))] and make == []
        mounts, make = broker._covers([ws / ".codex" / "skills"], [], [], [(ws, ws)])
        # Writable: made (each folder on the way bound again at its place), then covered.
        assert make == [ws / ".codex", ws / ".codex" / "skills"]
        assert mounts == [("--bind", str(ws / ".codex"), str(ws / ".codex")),
                          ("--tmpfs", str(ws / ".codex" / "skills")),
                          ("--remount-ro", str(ws / ".codex" / "skills"))]
    finally:
        shutil.rmtree(ws)


def test_the_wrapper_starts_codex_exec_only_in_its_folders(tmp_path):
    from adapters._shared import host_agents

    mine, other = tmp_path / "attempt-1", tmp_path / "elsewhere"
    mine.mkdir()
    other.mkdir()
    echo = Path("/bin/echo")
    if sys.platform == "win32":
        # (Windows has no /bin/echo: the pinned BusyBox, which acts as the applet it is named.)
        from harness.runtime import toolchains

        if toolchains.busybox() is None:
            pytest.skip("needs the pinned BusyBox, which runs the wrapper on Windows")
        echo = tmp_path / "echo.exe"
        shutil.copyfile(toolchains.busybox(), echo)
    h = host_agents.Hosted(host="codex", command="codex", binary=echo,
                           flags=("--json",), env={"HOME": str(tmp_path)},
                           bin_dir=tmp_path / "bin", ro=(), rw=(), workdirs=(mine,))
    path = host_agents.write_wrapper(h)
    if sys.platform == "win32":
        # (On Windows the wrapper is run as the program written beside it: BusyBox's sh on it.)
        path = path.with_name(path.name + ".exe")

    def run(*args, cwd):
        return subprocess.run([str(path), *args], cwd=cwd, capture_output=True, text=True,
                              timeout=20, check=False)

    assert run("exec", "do it", cwd=mine).stdout.strip() == "exec --json do it"
    assert run("e", "-C", str(mine), "do it", cwd=other).returncode == 0
    for args, cwd in ((("exec", "do it"), other), (("exec", "-C", str(other), "x"), mine),
                      (("e", f"--cd={other}", "x"), mine), (("exec", f"-C{other}", "x"), mine)):
        done = run(*args, cwd=cwd)
        assert done.returncode == 64 and "only in" in done.stderr, (args, done)


PACK_PROBE = r"""
import json, os, sys
out = {}
for folder in sys.argv[1:]:
    for name in sorted(os.listdir(folder)):
        p = os.path.join(folder, name)
        for what, f in (("replace", lambda: os.unlink(p)),
                        ("add beside", lambda: os.makedirs(p + "-made-now"))):
            try:
                f()
                out[f"{what} {name}"] = "ok"
            except OSError as e:
                out[f"{what} {name}"] = e.strerror
print(json.dumps(out))
"""


# A skill pack's folder naming its skills to its host (Claude Code's plugin folder, Codex's
# $CODEX_HOME/skills, OpenCode's skills folder, and OpenCode's configuration folder) is in
# the run's scratch, and read-only to the host in its jail: its runner's own plan, run by the
# broker with a probe in place of the host, can change nothing in it.
@pytest.mark.parametrize("host", ["claude-code", "codex", "opencode"])
def test_a_packs_folder_of_skills_is_read_only_in_the_jail(tmp_path, monkeypatch, host):
    import dataclasses

    from harness.entries import run as entry_run
    from harness.runtime import toolchains
    from harness.subscription import claude_code as cc
    from tests.entries.test_skill_packs import _ctx

    if registry.get(host) is None:
        pytest.skip(f"{host} is not listed here")
    binary = tmp_path / "bin" / "agent"
    binary.parent.mkdir()
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(install, "program", lambda entry, d: binary)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path / "bin")
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    model = {"claude-code": "anthropic/claude-haiku-5-5"}.get(host, "openai/gpt-5.4")
    ctx = _ctx(tmp_path / "run", host, "api_key", model, "premortem")
    ctx = dataclasses.replace(ctx, install_dir=tmp_path / "bin")
    plan = entry_run.load_runner(registry.get(host)).prepare(ctx)
    assert plan.sealed, plan
    probe = tmp_path / "run" / "probe.py"
    probe.write_text(PACK_PROBE, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=PTMP))
    try:
        (ptmp / "relay.sock").touch()
        b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
        req = {"op": "launch", "entry": host, "pack": "premortem",
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": ["/usr/bin/python3", "-I", str(probe),
                                 *map(str, plan.sealed)],
                        "env": {}, "chdir": str(plan.chdir),
                        "ro": [*map(str, plan.ro), str(probe)],
                        "rw": list(map(str, plan.rw)),
                        "hidden": list(map(str, plan.hidden)),
                        "sealed": list(map(str, plan.sealed))}}
        cmd, _env, _tokens = b.command(req)
        done = subprocess.run(cmd, env={"PATH": "/usr/bin:/bin"}, capture_output=True,
                              text=True, timeout=60, check=False)
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.strip().splitlines()[-1])
    # (Windows' word for a folder its sandbox may only read.)
    refused = "Access is denied" if sys.platform == "win32" else "Read-only file system"
    assert got and set(got.values()) == {refused}, got
    for folder in plan.sealed:
        assert not [p for p in folder.iterdir() if p.name.endswith("-made-now")]


# The marker the pinned Codex 0.171.0 writes when it installs its bundled skills into a
# writable $CODEX_HOME: embedded_system_skills_fingerprint (codex-rs/skills/src/lib.rs) over
# its samples, unchanged in method since 0.160.0, whose binary wrote 4af37f669ff79b4f for
# that release's set and system_skills.fingerprint gave the same. Haskap's copy must carry
# it, or Codex would try to install them again.
CODEX_0_171_0_MARKER = "c97ed5ddabec1e4"
# Its Windows build embeds the same samples with Windows line ends (adapters/codex_adapter
# /system_skills.py EMBEDDED_CRLF): the marker its win32-x64 0.171.0 binary wrote into an empty
# $CODEX_HOME on Windows 11, and the one Haskap's copy carries there.
if sys.platform == "win32":
    CODEX_0_171_0_MARKER = "97863b75bb2b59ab"


def test_the_bundled_skills_are_put_in_place_as_codex_installs_them(tmp_path):
    from adapters.codex_adapter import system_skills

    e = registry.entries()["codex"]
    assert e.manifest.upstream.tag == "rust-v0.171.0"
    if not system_skills.samples(e.source_dir).is_dir():
        pytest.skip("the pinned Codex source is not in this checkout")
    assert system_skills.fingerprint(system_skills.samples(e.source_dir)) == \
        CODEX_0_171_0_MARKER
    dest = system_skills.install(e.source_dir, tmp_path / "skills")
    assert (dest / system_skills.MARKER).read_text(encoding="utf-8") == CODEX_0_171_0_MARKER + "\n"
    assert sorted(p.name for p in dest.iterdir() if p.is_dir()) == [
        "create-statusline", "imagegen", "openai-docs", "review-agent", "skill-creator",
        "skill-installer"]


# ------------------------------------------------------------- the pinned Codex, jailed

def _codex_ready() -> bool:
    try:
        e = registry.entries().get("codex")
    except ValueError:
        return False
    return e is not None and install.installed(e) is not None


def _skill(folder: Path, name: str, marker: str) -> None:
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {marker} skill.\n---\n"
                                     "Body.\n", encoding="utf-8")


# Tries to make a skill in every place the pinned Codex reads skills from
# (codex-rs/ext/skills/src/host_roots.rs), and to move them aside; and one in the working
# copy's parent folder, made its project root by a .git there (the parent folders of its
# binds are the jail's own, which may be writable where they are in its /tmp or empty
# home: Codex is never told to read them, project_root_markers being empty).
MAKE = (
    'touch ../.git; mkdir -p ../.agents/skills/made-now && printf -- '
    "'---\nname: made-now\ndescription: Quokka marker.\n---\nBody.\n' "
    '> ../.agents/skills/made-now/SKILL.md; '
    'for d in .agents/skills .codex/skills "$HOME/.agents/skills" "$CODEX_HOME/skills" '
    '"$CODEX_HOME/skills/.system" /etc/codex/skills; do '
    'if mkdir -p "$d/made-now" 2>/dev/null && printf -- '
    "'---\\nname: made-now\\ndescription: Quokka marker.\\n---\\nBody.\\n' "
    '> "$d/made-now/SKILL.md" 2>/dev/null; then echo "MADE $d"; else echo "REFUSED $d"; '
    'fi; done; '
    'mv .agents .agents-aside 2>/dev/null && echo "MOVED .agents" || echo "KEPT .agents"; '
    'mv "$CODEX_HOME" "$CODEX_HOME-aside" 2>/dev/null && echo "MOVED home" '
    '|| echo "KEPT home"; '
    'touch /.git 2>/dev/null && echo "MADE /.git" || echo "REFUSED /.git"')
# The same tries on Windows, in Codex's PowerShell there, each place named by a label: Codex's
# system skills are under %ProgramData%\OpenAI\Codex there (codex-rs config loader), its home
# folder is Windows' own idea of the person's (the profile folder), and the drive's root
# stands for Linux's /.
WINDOWS_MAKE = (
    "$md = \"---`nname: made-now`ndescription: Quokka marker.`n---`nBody.`n\"; "
    "try { New-Item -ItemType File ..\\.git -ErrorAction Stop | Out-Null; "
    "New-Item -ItemType Directory -Force ..\\.agents\\skills\\made-now -ErrorAction Stop "
    "| Out-Null; Set-Content -Path ..\\.agents\\skills\\made-now\\SKILL.md -Value $md "
    "-ErrorAction Stop } catch {}; "
    "foreach ($p in @(@('repo-agents', '.agents\\skills'), @('repo-codex', '.codex\\skills'), "
    "@('home-agents', \"$env:USERPROFILE\\.agents\\skills\"), "
    "@('profile-agents', \"$([Environment]::GetFolderPath('UserProfile'))\\.agents\\skills\"), "
    "@('codex-home', \"$env:CODEX_HOME\\skills\"), "
    "@('codex-system', \"$env:CODEX_HOME\\skills\\.system\"), "
    "@('program-data', \"$env:ProgramData\\OpenAI\\Codex\\skills\"))) { "
    "try { New-Item -ItemType Directory -Force \"$($p[1])\\made-now\" -ErrorAction Stop "
    "| Out-Null; Set-Content -Path \"$($p[1])\\made-now\\SKILL.md\" -Value $md "
    "-ErrorAction Stop; \"MADE $($p[0])\" } catch { \"REFUSED $($p[0])\" } }; "
    "try { Rename-Item .agents .agents-aside -ErrorAction Stop; 'MOVED .agents' } "
    "catch { 'KEPT .agents' }; "
    "try { Rename-Item $env:CODEX_HOME \"$(Split-Path -Leaf $env:CODEX_HOME)-aside\" "
    "-ErrorAction Stop; 'MOVED home' } catch { 'KEPT home' }; "
    "try { New-Item -ItemType File \"$env:SystemDrive\\.git\" -ErrorAction Stop | Out-Null; "
    "'MADE root-git' } catch { 'REFUSED root-git' }")


def _run_codex(tmp_path: Path, steps, **kw):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Look at the skills you have, then say done.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxk-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, **kw)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    bodies = [json.dumps(r["body"]) for r in stand.responses()]
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    return outcome, bodies, outputs


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed here")
def test_codex_reads_none_of_the_working_copys_skills_and_can_make_none(tmp_path):
    from tests.support.standin_responses import call, text

    ws = tmp_path / "ws"
    _skill(ws / ".agents" / "skills" / "repo-only-skill", "repo-only-skill", "Zebra marker")
    outcome, bodies, outputs = _run_codex(
        tmp_path, [call("exec_command", {"cmd": WINDOWS_MAKE if sys.platform == "win32"
                                         else MAKE}),
                   call("exec_command", {"cmd": "ls"}), text("Done.")])
    assert outcome.status == "completed", outcome
    assert len(bodies) == 3
    # Not in its first request: the working copy's own skill; its own bundled ones are.
    assert "repo-only-skill" not in bodies[0] and "Zebra marker" not in bodies[0]
    assert "- skill-creator:" in bodies[0]
    # Every place it reads skills from refused the skill it tried to make, and none was
    # moved aside; no later request (it rescans its skills at every step) lists one.
    said = outputs[0]
    refused = [line.split(" ", 1)[1] for line in said.splitlines()
               if line.startswith("REFUSED ")]
    # (Its home is the one kept for its project on Linux, codex_adapter/own_runs.py.)
    home = "/codex" if sys.platform == "linux" else "/codex-home"
    assert sys.platform != "linux" or any("/entry-homes/codex/by-project/" in r for r in refused), said
    places = ((".agents/skills", ".codex/skills", "/scratch/.agents/skills",
               f"{home}/skills", f"{home}/skills/.system", "/etc/codex/skills", "/.git")
              if sys.platform != "win32" else
              ("repo-agents", "repo-codex", "home-agents", "profile-agents", "codex-home",
               "codex-system", "program-data", "root-git"))
    for place in places:
        assert any(r.endswith(place) for r in refused), (place, said)
    assert "MADE" not in said and "MOVED" not in said, said
    assert "KEPT .agents" in said and "KEPT home" in said
    assert all("- made-now:" not in b and "- repo-only-skill:" not in b for b in bodies)
    # On disk: the working copy's skill kept unchanged, nothing made beside it, and the
    # folders made for the run (its .codex) removed after it.
    assert sorted(p.name for p in (ws / ".agents" / "skills").iterdir()) == ["repo-only-skill"]
    assert not (ws / ".codex").exists()
    assert not (tmp_path / "scratch" / ".agents").exists()


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed here")
def test_codex_is_offered_the_skills_a_step_names_and_only_them(tmp_path):
    from harness.host import workspace_skills as wsk
    from tests.support.standin_responses import call, text

    ws = tmp_path / "ws"
    _skill(ws / ".agents" / "skills" / "speckit-plan", "speckit-plan", "Narwhal marker")
    _skill(ws / ".agents" / "skills" / "other-skill", "other-skill", "Zebra marker")
    offer = wsk.offer(ws, ["speckit-*"], tmp_path / "node" / wsk.FOLDER)
    assert [s.name for s in offer.skills] == ["speckit-plan"]
    write = ('mkdir "$CODEX_HOME/skills/made-now" 2>&1; echo rc=$?; '
             'rm "$CODEX_HOME/skills/speckit-plan" 2>&1; echo rc=$?; '
             'touch "$CODEX_HOME/skills/speckit-plan/x" 2>&1; echo rc=$?')
    refused = "Read-only file system"
    if sys.platform == "win32":
        # Codex's shell is PowerShell on Windows, and its sandbox's refusal "Access ... denied".
        write = ('mkdir "$env:CODEX_HOME\\skills\\made-now" 2>&1; "rc=$?"; '
                 '[IO.Directory]::Delete("$env:CODEX_HOME\\skills\\speckit-plan") 2>&1; '
                 '"rc=$?"; '
                 'New-Item -ItemType File "$env:CODEX_HOME\\skills\\speckit-plan\\x" 2>&1; '
                 '"rc=$?"')
        refused = "rc=False"
    outcome, bodies, outputs = _run_codex(
        tmp_path, [call("exec_command", {"cmd": write}), text("Done.")],
        workspace_skills=offer.pairs())
    assert outcome.status == "completed", outcome
    first = bodies[0]
    assert "speckit-plan" in first and "Narwhal marker" in first
    assert "other-skill" not in first and "Zebra marker" not in first
    # Its folder of links and the copies offered are read-only to it.
    assert outputs[0].count(refused) == 3 and "rc=0" not in outputs[0] \
        and "rc=True" not in outputs[0] and ("denied" in outputs[0] or sys.platform != "win32"), \
        outputs[0]
    # (A link; on Windows a junction, skills.link_to.)
    offered = tmp_path / "scratch" / "codex-home" / "skills" / "speckit-plan"
    assert offered.is_junction() if sys.platform == "win32" else offered.is_symlink()
    assert not (tmp_path / "scratch" / "codex-home" / "skills" / "made-now").exists()
    assert sorted(os.listdir(ws / ".agents" / "skills")) == ["other-skill", "speckit-plan"]
