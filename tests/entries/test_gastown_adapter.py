# tests/entries/test_gastown_adapter.py
# Purpose: Gas Town ("Builders collaborate") through its adapter: its manifest, pins and
#   routes; the per-orchestrator options of adapters/_shared/host_agents.py it uses (an
#   interactive Claude Code session gets exactly a headless one's controls, the adapter's
#   added hooks never replace or loosen Haskap's, Gas Town's own flags that would are
#   dropped); its hooks read from Gas Town's pinned source; how a task becomes beads; its
#   request meter; and, where it and Claude Code are installed and bubblewrap can start, a
#   real Gas Town run in a jail of its own (no network, a private /tmp): its pinned gt,
#   beads, Dolt server and tmux start two polecats through Haskap's real wrapper, whose
#   binary is a scripted stand-in for Claude Code that runs the session-start hooks it is
#   given, does its part, finishes with `gt done` and meters its session; both beads are
#   closed and their merged change lands in the working copy.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Gas
#   Town or Claude Code is not installed, or bubblewrap cannot start. Gas Town is not listed
#   (it does not work on the ChatGPT plan): its adapter is tested as it was, the registry
#   answering for it in each test (tests/support/unlisted.py).

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from tests.support.unlisted import list_for_test

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "gastown_adapter"
SHIM = ADAPTER / "shim"


@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, "gastown")


def _entry():
    try:
        return registry.entries().get("gastown")
    except ValueError:
        return None


def _shim(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, SHIM / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_ctx(tmp_path: Path, connection: str = "claude_sub",
              model: str = "claude-code/claude-haiku-5-5", install_dir: Path | None = None):
    from harness.entries.contract import RunContext

    e = _entry()
    task = tmp_path / "task.md"
    task.write_text("- Add a.txt\n- Add b.txt\n")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install_dir or tmp_path, workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE)


@pytest.fixture
def plan(monkeypatch, tmp_path):
    from harness.subscription import claude_code as cc

    cc_entry = registry.get("claude-code")
    if cc_entry is None or install.installed(cc_entry) is None:
        pytest.skip("Claude Code is not installed here")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    return signin


def test_its_manifest_pins_and_routes():
    e = _entry()
    if e is None:
        pytest.skip("Gas Town is not listed in this checkout")
    m = e.manifest
    assert m.outcome == "Builders collaborate"
    assert (m.upstream.tag, m.upstream.licence) == ("v1.2.1", "MIT")
    assert m.agents == ("claude-code",)
    assert m.controls["risky_commands"] == "hooks"
    # Pause and resume inside a running town go through the generic path: the run holds the
    # way out and stops the whole jail's process tree (every polecat, the Mayor, tmux and
    # Dolt), capped and recorded (harness.entries.run, proven in test_run_entry).
    assert m.controls["pause"] == "proxy-hold-and-stop"
    assert m.install.program == "gastown/gt"
    for platform, extra in m.install.extra.items():
        names = [Path(d.url).name for d in extra]
        assert any(n.startswith("beads_1.0.4_") for n in names), platform
        assert any(n.startswith("dolt-linux-") for n in names) and "v2.7.3" in extra[1].url
        assert {d.to for d in extra if d.unpack == "file"} == {
            "debs/tmux.deb", "debs/libevent-core.deb", "debs/sqlite3.deb"}
        assert all(d.size and d.url.startswith("https://") for d in extra)
    for c in ("api_key", "claude_sub"):
        assert support.refusal(m, c) == "", c
    # Its only agent is not the ChatGPT plan's own client.
    assert support.refusal(m, "chatgpt_sub") != ""


def test_an_orchestrators_adapter_may_add_only_hooks_that_cannot_loosen_a_control():
    from adapters._shared import host_agents

    flags = ("--setting-sources", "", "--settings", json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "haskap-check"}]}]},
        "disableSkillShellExecution": True}), "--permission-mode", "dontAsk")
    ok = {"SessionStart": [{"matcher": "", "hooks": [{"type": "command",
                                                      "command": "gt prime --hook"}]}]}
    got = json.loads(host_agents.with_hooks(flags, ok)[3])
    assert got["hooks"]["PreToolUse"] == json.loads(flags[3])["hooks"]["PreToolUse"]
    assert got["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "gt prime --hook"
    assert got["disableSkillShellExecution"] is True
    entry = [{"matcher": "", "hooks": [{"type": "command", "command": "x"}]}]
    for bad in ({"PreToolUse": entry}, {"PermissionRequest": entry},
                {"Stop": [{"matcher": "", "hooks": [{"type": "prompt", "prompt": "x"}]}]},
                {"Stop": [{"matcher": "", "hooks": entry[0]["hooks"], "allow": True}]},
                {"Stop": "x"}):
        with pytest.raises(ValueError):
            host_agents.with_hooks(flags, bad)


def _wrapper(tmp_path: Path, interactive: bool) -> Path:
    from adapters._shared import host_agents

    standin = tmp_path / "claude-standin"
    standin.write_text("#!/usr/bin/python3 -I\nimport json, os, sys\n"
                       "print(json.dumps({'argv': sys.argv[1:], 'term': os.environ.get('TERM'),"
                       " 'config': os.environ.get('CLAUDE_CONFIG_DIR')}))\n")
    standin.chmod(0o700)
    settings = json.dumps({"hooks": {"PreToolUse": []}})
    h = host_agents.Hosted(
        host="claude-code", command="claude", binary=standin,
        flags=("--setting-sources", "", "--settings", settings, "--strict-mcp-config",
               "--permission-mode", "dontAsk", "--allowedTools", "Bash,Read",
               "--disallowedTools", "WebSearch,WebFetch"),
        env={"CLAUDE_CONFIG_DIR": str(tmp_path / "cfg"), "TERM": "dumb", "NO_COLOR": "1"},
        bin_dir=tmp_path / ("bin-i" if interactive else "bin"), ro=(), rw=(),
        interactive=interactive)
    return host_agents.write_wrapper(h)


def _call(wrapper: Path, *args: str, term: str = "tmux-256color") -> dict | None:
    out = subprocess.run([str(wrapper), *args], capture_output=True, text=True, timeout=30,
                         check=False,
                         env={"PATH": "/usr/bin:/bin", "TERM": term,
                              "CLAUDE_CONFIG_DIR": "/elsewhere"})
    return json.loads(out.stdout) if out.returncode == 0 else {"refused": out.stderr}


def test_an_interactive_session_gets_exactly_a_headless_ones_controls(tmp_path):
    w = _wrapper(tmp_path, interactive=True)
    gas_town = ["--dangerously-skip-permissions", "--settings", "/town/polecats/.claude/s.json",
                "[GAS TOWN] polecat obsidian (rig: work)\n\nRun `gt prime --hook`."]
    got = _call(w, *gas_town)
    argv = got["argv"]
    # Haskap's controls, its permission mode given last so the prompt is not read as one
    # more tool name, then Gas Town's arguments less those that would replace a control.
    assert argv[:2] == ["--setting-sources", ""]
    assert argv[-3:-1] == ["--permission-mode", "dontAsk"]
    assert argv[-1] == gas_town[-1]
    assert "--dangerously-skip-permissions" not in argv
    assert "/town/polecats/.claude/s.json" not in argv
    assert got["config"] == str(tmp_path / "cfg")
    # Its terminal is the pane's; a headless run's is the adapter's.
    assert got["term"] == "tmux-256color"
    headless = _call(w, "-p", "do it", "--model", "claude-x")
    assert headless["term"] == "dumb" and headless["argv"][-3:] == ["do it", "--model",
                                                                    "claude-x"]
    assert "--settings" in headless["argv"]
    # A version check runs as asked; maintenance subcommands are refused.
    assert _call(w, "--version")["argv"] == ["--version"]
    for sub in ("update", "mcp", "config", "install"):
        assert "not offered" in _call(w, sub, "x")["refused"]
    # Without the option, an interactive session would run without the controls, so it is
    # refused (Bernstein, Ralph); a version check still runs.
    plain_w = _wrapper(tmp_path, interactive=False)
    assert "not offered" in _call(plain_w, "hello")["refused"]
    assert _call(plain_w, "--version")["argv"] == ["--version"]


def test_its_hooks_are_gas_towns_own_from_its_pinned_source(tmp_path):
    from adapters._shared import host_agents
    from adapters.gastown_adapter import runner

    e = _entry()
    if e is None or e.source_dir is None or not (e.source_dir / runner.TEMPLATE).is_file():
        pytest.skip("Gas Town's pinned source is not here")
    got = runner.hooks(e.source_dir, Path("/inst/gastown/gt"), tmp_path / "meter")
    assert set(got) <= host_agents.EXTRA_HOOK_EVENTS and "PreToolUse" not in got
    commands = {e_: [h["command"] for x in v for h in x["hooks"]] for e_, v in got.items()}
    assert "/inst/gastown/gt prime --hook" in commands["SessionStart"]
    assert "/inst/gastown/gt prime --hook" in commands["PreCompact"]
    assert any("/inst/gastown/gt mail check --inject" in c for c in commands["UserPromptSubmit"])
    for event in ("PostToolUse", "Stop"):
        assert any("haskap_gastown_meter.py" in c and str(tmp_path / "meter") in c
                   for c in commands[event])
    assert "{{GT_BIN}}" not in json.dumps(got)
    host_agents._checked_hooks(got)


def test_the_mayor_is_given_the_task_quoted_and_the_rigs_own_beads():
    town = Path("/w/town")
    brief = _shim("haskap_gastown_collaborate").mayor_brief("- Add a.txt\n- Add b.txt\n", 2,
                                                            town)
    # Not one line starts with "-": Gas Town's nudge would hand it to tmux as an option.
    assert not any(ln.startswith("-") for ln in brief.splitlines())
    assert "> - Add a.txt" in brief and "> - Add b.txt" in brief
    # The rig's beads by the rig's folder, named whole; at most two.
    assert "bd create --repo /w/town/work" in brief and "at most 2 beads" in brief
    assert "gt sling <bead-id> work" in brief


def test_a_pause_is_not_counted_against_the_towns_time():
    clock = _shim("haskap_gastown_collaborate").Clock(10)
    clock.last -= 3
    assert not clock.expired() and 2.5 < clock.used < 3.5
    clock.last -= 600   # the whole jail was stopped
    assert not clock.expired() and clock.used < 4
    clock.last -= 8
    assert clock.expired()


def test_every_session_is_on_the_runs_model_whatever_gas_town_asks(tmp_path):
    import stat

    from adapters._shared import host_agents

    binary = tmp_path / "claude-stub"
    binary.write_text("#!/bin/sh\nfor a do echo \"$a\"; done\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    h = host_agents.Hosted(host="claude-code", command="claude", binary=binary,
                           flags=("--permission-mode", "dontAsk"), env={}, bin_dir=tmp_path,
                           ro=(), rw=(), interactive=True, pin_model="claude-haiku-5-5")
    wrapper = host_agents.write_wrapper(h)
    # Gas Town's cost tiers would pass their own model; it is dropped, the run's is kept.
    got = subprocess.run([str(wrapper), "--model", "opus", "--model=sonnet", "hello"],
                         capture_output=True, text=True, check=False).stdout.split("\n")
    assert got.count("--model") == 1 and got[got.index("--model") + 1] == "claude-haiku-5-5"
    assert "opus" not in got and "--model=sonnet" not in got and "hello" in got


def test_a_wrapper_is_never_written_through_a_link_or_over_a_program(tmp_path):
    from adapters._shared import host_agents

    installed = tmp_path / "bd-installed"
    installed.write_text("#!/bin/sh\necho the real bd\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "bd").symlink_to(installed)
    with pytest.raises(ValueError, match="link"):
        host_agents.safe_write_program(bin_dir / "bd", "#!/bin/sh\nexec bd\n")
    assert installed.read_text() == "#!/bin/sh\necho the real bd\n"
    (bin_dir / "dir").mkdir()
    with pytest.raises(ValueError, match="not a regular file"):
        host_agents.safe_write_program(bin_dir / "dir", "x")
    linked = tmp_path / "linked-bin"
    linked.symlink_to(bin_dir)
    with pytest.raises(ValueError, match="reached through a link"):
        host_agents.safe_write_program(linked / "new", "x")


def test_the_town_writes_its_settings_never_through_a_link(tmp_path):
    shim = _shim("haskap_gastown_collaborate")
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    link = tmp_path / "config.json"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="link"):
        shim.write_json(link, {"x": 1})
    assert target.read_text() == "{}"
    shim.write_json(tmp_path / "real.json", {"x": 1})
    assert shim.read_json(tmp_path / "real.json") == {"x": 1}


def test_only_a_towns_own_folder_is_trusted_on_claude_codes_first_run():
    shim = _shim("haskap_gastown_collaborate")
    shim._town = "/run/x/gastown/town"
    screen = (" Accessing workspace:\n /run/x/gastown/town/work/polecats/rust/\n work\n"
              " Quick safety check: ...\n ❯ No, exit\n   Yes, I trust this folder\n")
    assert shim._in_town(screen)
    town = " Accessing workspace:\n /run/x/gastown/town\n Quick safety check: ...\n"
    assert shim._in_town(town)
    # As a pane shows it: blank lines between its rows.
    assert shim._in_town(" ────\n\n Accessing workspace:\n\n /run/x/gastown/town\n\n"
                         " Quick safety check: Is this a project\n")
    assert not shim._in_town(screen.replace("/run/x/gastown/town", "/home/me/project"))
    assert not shim._in_town(screen.replace("/run/x/gastown/town/", "/run/x/gastown/townish/"))
    assert not shim._in_town(town.replace("town\n", "town-of-mine\n"))
    keys = dict(shim.FIRST_RUN)
    assert keys["Yes, I trust this folder"] == ("Down", "Enter")


def test_the_meter_counts_each_request_once(tmp_path):
    meter = _shim("haskap_gastown_meter")
    t = tmp_path / "t.jsonl"
    rows = [{"type": "user", "message": {"content": "hi"}},
            {"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 5}}},
            {"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 5,
                                                                    "output_tokens": 7}}},
            {"type": "assistant", "message": {"id": "m2", "model": "claude-x",
                                              "usage": {"input_tokens": 3,
                                                                    "output_tokens": 1}}}]
    t.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    got = meter.tally(str(t))
    assert got["requests"] == 2 and got["models"] == ["claude-x"]
    assert got["usage"]["input_tokens"] == 8 and got["usage"]["output_tokens"] == 8
    # The hook reports them to Haskap's meter, outside the jail (harness.entries.meter_service).
    from harness.entries import meter_service

    with meter_service.serve(bound=100, parent=Path("/tmp")) as svc:
        out = subprocess.run(["/usr/bin/python3", "-I", str(SHIM / "haskap_gastown_meter.py"),
                              str(svc.path)], input=json.dumps(
            {"session_id": "s-1", "transcript_path": str(t), "hook_event_name": "Stop"}),
            capture_output=True, text=True, timeout=30, check=False)
        assert out.returncode == 0 and out.stdout == ""
        assert svc.total()["requests"] == 2


def test_its_merge_queues_test_command_cannot_read_the_runs_grant(tmp_path, monkeypatch):
    from adapters._shared import grant_env
    from adapters._shared.injail import confine
    from tests.support import grant_probe

    if confine.abi() < confine.MIN_ABI:
        pytest.skip("this kernel cannot confine a command with Landlock")
    collab = _shim("haskap_gastown_collaborate")
    token = "hx-" + "t" * 32
    # Gas Town's Refinery runs its merge queue's test command as `sh -c <it>`, from a process
    # holding the grant (as every program of the town does, HASKAP_HOST_GRANT): the command
    # Haskap gives it runs through the tool shell.
    env = {"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": token,
           **grant_env.kept("HASKAP_HOST_GRANT")}
    monkeypatch.setenv("HASKAP_SHARED", env["HASKAP_SHARED"])
    line = collab.confined_line(grant_probe.command(token))
    assert "tool_shell.py" in line and " -c " in line
    out = subprocess.run(["/bin/sh", "-c", line], env=env, capture_output=True, text=True,
                         timeout=120, check=False, cwd=tmp_path)
    # Neither in its environment nor in the process that started it, nor this test's.
    assert grant_probe.found(out.stdout) == "none", out.stdout + out.stderr
    # As Gas Town ran it before (the command line itself): it found the grant.
    bare = subprocess.run(["/bin/sh", "-c", grant_probe.command(token)], env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    assert grant_probe.found(bare.stdout) not in (None, "none"), bare.stdout + bare.stderr
    # The rig's merge queue is given that command, not the person's line itself.
    assert "test_command=confined_line(tests)" in (SHIM / "haskap_gastown_collaborate.py"
                                                   ).read_text()


def test_its_launch_puts_the_controlled_claude_first(tmp_path, plan):
    from adapters.gastown_adapter import runner

    e = _entry()
    inst = install.installed(e) if e is not None else None
    if inst is None:
        pytest.skip("Gas Town is not installed here")
    ctx = _fake_ctx(tmp_path, install_dir=inst)
    lp = runner.RUNNER.prepare(ctx)
    path = lp.env["PATH"].split(":")
    assert path[0] == str(ctx.scratch / "bin")
    assert str(inst / "gastown") in path
    assert "unset BEADS_DOLT_DATA_DIR" in (ctx.scratch / "tools-bin" / "bd").read_text()
    wrapper = (ctx.scratch / "bin" / "claude").read_text()
    assert "is not offered in this sandbox" in wrapper and "pretooluse_hook.py" in wrapper
    assert "prime --hook" in wrapper and "haskap_gastown_meter.py" in wrapper
    assert lp.env["TMUX_TMPDIR"] == "/tmp" and lp.env["BD_DISABLE_METRICS"] == "1"
    assert lp.env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"
    assert ctx.workspace in lp.rw and plan in lp.rw
    assert shutil.which("tmux", path=lp.env["PATH"])
    assert (Path(lp.env["HOME"]).parent / "hosts" / "claude-code" / "home" / ".gitconfig"
            ).is_file()


# A scripted stand-in for Claude Code, behind Haskap's real wrapper, for every role of the
# town, doing what each role's LLM session would do through Gas Town's own commands: it
# records how it was started and runs the hooks of the --settings it is given (Gas Town's
# `gt prime --hook` at session start; the meter on Stop). As the Mayor it waits for the task
# Gas Town's `gt nudge` types into its pane, files one bead per item of it and slings each to
# the rig; as a polecat it does its part and finishes with `gt done` (a merge request); as
# the Refinery it merges each merge request as its patrol formula does (rebase, ff-only
# merge, push to the rig's main, `gt mq post-merge`); the Witness waits. Each meters its
# requests. Then it waits at a prompt, as Claude Code's interactive session does.
STANDIN = r'''#!/usr/bin/python3 -I
import json, os, re, subprocess, sys, threading, time, uuid
argv = sys.argv[1:]
log = os.environ["STANDIN_LOG"]
role = os.environ.get("GT_ROLE", "")
def last(flag):
    got = None
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            got = argv[i + 1]
    return got
settings = json.loads(last("--settings") or "{}")
rec = {"argv": argv, "role": role, "hooks": settings.get("hooks", {}), "cwd": os.getcwd(),
       "config": os.environ.get("CLAUDE_CONFIG_DIR"), "steps": [], "model": last("--model")}
out = os.path.join(log, f"{os.getpid()}.json")
def save():
    with open(out + ".tmp", "w") as f:
        json.dump(rec, f)
    os.replace(out + ".tmp", out)
def hooks(event, payload):
    for entry in settings.get("hooks", {}).get(event, []):
        for h in entry.get("hooks", []):
            p = subprocess.run(["/bin/sh", "-c", h["command"]], input=json.dumps(payload),
                               capture_output=True, text=True, timeout=120)
            rec["steps"].append([event, h["command"][-40:], p.returncode, p.stdout[-200:],
                                 "NO WORK on your hook" in p.stdout, p.stdout.count("\n")])
    save()
def step(cmd):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=300)
    both = p.stdout + p.stderr
    rec["steps"].append([cmd, p.returncode, both[-600:], both[:400]])
    save()
    return p
session = str(uuid.uuid4())
transcript = os.path.join(os.environ.get("TMPDIR", "/tmp"), session + ".jsonl")
base = {"session_id": session, "transcript_path": transcript, "cwd": os.getcwd()}
made = [0]
def meter(n):
    with open(transcript, "a") as f:
        for _ in range(n):
            made[0] += 1
            f.write(json.dumps({"type": "assistant", "message": {
                "id": f"{session}-{made[0]}", "model": rec["model"] or "",
                "usage": {"input_tokens": 10, "output_tokens": 2}}}) + "\n")
    hooks("Stop", {**base, "hook_event_name": "Stop"})
typed = []
def read():
    for line in sys.stdin:
        typed.append(line)
        sys.stdout.write("❯ "); sys.stdout.flush()
threading.Thread(target=read, daemon=True).start()
sys.stdout.write("Welcome\n❯ "); sys.stdout.flush()
save()
if role:
    hooks("SessionStart", {**base, "hook_event_name": "SessionStart", "source": "startup"})
if role == "mayor":
    deadline = time.time() + 300
    while time.time() < deadline and not any("The task" in t for t in typed):
        time.sleep(0.5)
    time.sleep(2)
    text = "".join(typed)
    rec["told"] = text[-2000:]
    lines = [ln.strip().removeprefix(">").strip() for ln in text.splitlines()]
    items = [ln[2:].strip() for ln in lines if ln.startswith("- ")]
    ids = []
    repo = re.search(r"bd create --repo (\S+)", text)
    for it in items:
        p = step(f"bd create --repo {repo.group(1)} --silent {json.dumps(it)} -d "
                 f"{json.dumps(it)}")
        got = [x.strip() for x in p.stdout.splitlines() if x.strip()]
        if got:
            ids.append(got[-1])
    for i in ids:
        step(f"gt sling {i} work")
    meter(3)
elif "/polecats/" in role:
    name = os.environ.get("GT_POLECAT", "x")
    step(f"printf 'from {name}\\n' > {name}.txt && git add {name}.txt"
         f" && git commit -qm 'add {name}.txt'")
    meter(2)
    step("gt done")
elif role.endswith("/refinery"):
    merged = set()
    deadline = time.time() + 600
    while time.time() < deadline:
        p = subprocess.run("gt mq list work --json", shell=True, capture_output=True,
                           text=True, timeout=120)
        try:
            mrs = json.loads(p.stdout or "[]") or []
        except ValueError:
            mrs = []
        for mr in mrs:
            mid = mr.get("id")
            m = re.search(r"^branch:\s*(\S+)", mr.get("description") or "", re.M)
            if not mid or mid in merged or not m or mr.get("status") == "closed":
                continue
            br = m.group(1)
            step("git fetch -q origin && git checkout -q -B temp origin/" + br
                 + " && git rebase -q origin/main && git checkout -q -B main origin/main"
                 + " && git merge -q --ff-only temp && git push -q origin main")
            step(f"gt mq post-merge work {mid}")
            merged.add(mid)
            meter(1)
        time.sleep(2)
save()
while True:
    time.sleep(3600)
'''


def test_the_mayor_files_the_beads_and_the_refinery_merges_them_in_a_real_town(tmp_path,
                                                                             plan, request):
    from adapters._shared import host_agents
    from adapters.gastown_adapter import runner
    from harness.runtime import memory_limit

    e = _entry()
    inst = install.installed(e) if e is not None else None
    if inst is None or shutil.which("bwrap") is None:
        pytest.skip("Gas Town is not installed here, or bubblewrap is missing")
    ctx = _fake_ctx(tmp_path, install_dir=inst)
    lp = runner.RUNNER.prepare(ctx)
    assert lp.argv[lp.argv.index("--roles") + 1] == "town"
    # The wrapper's binary replaced by the stand-in (the wrapper itself is Haskap's own).
    standin = tmp_path / "claude-standin"
    standin.write_text(STANDIN)
    standin.chmod(0o700)
    from harness.subscription import claude_code as cc

    wrapper = ctx.scratch / "bin" / "claude"
    binary = str(cc.installed()["binary"])
    text = wrapper.read_text()
    assert f"exec {binary} " in text
    host_agents.safe_write_program(wrapper, text.replace(binary, str(standin)))
    log = tmp_path / "log"
    log.mkdir()
    (ctx.workspace / "README.md").write_text("A project.\n")
    env = {**lp.env, "STANDIN_LOG": str(log)}
    # Haskap's meter of the sessions' requests, outside the jail, its socket bound in as the
    # broker binds it (harness.entries.meter_service).
    from harness.entries import meter_service

    served = meter_service.serve(bound=lp.meter_bound, parent=Path("/tmp"))
    meter = served.__enter__()
    request.addfinalizer(lambda: served.__exit__(None, None, None))
    jail = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--tmpfs", "/run",
            "--bind", str(meter.path), meter_service.SOCKET_INSIDE,
            "--bind", str(tmp_path), str(tmp_path), "--unshare-net",
            "--unshare-pid", "--die-with-parent", "--new-session", "--chdir", str(lp.chdir),
            "--clearenv", *[x for k, v in env.items() for x in ("--setenv", k, v)]]
    # The town in a scope of its own, held to memory and to 512 processes and threads, as
    # the broker runs it (compute.max_tasks): a fork loop stops there.
    scope = []
    if not memory_limit.problem():
        scope = memory_limit.argv(4096, memory_limit.unit_name("gastown-test"), 512)
    argv = [*lp.argv]
    argv[argv.index("--timeout") + 1] = "400"
    try:
        out = subprocess.run([*scope, *jail, *argv], capture_output=True, text=True,
                             timeout=500, check=False,
                             env={**os.environ, **memory_limit.bus_env()})
    except subprocess.TimeoutExpired:
        pytest.fail("Gas Town's run did not finish")
    gtlog = (ctx.scratch / "gastown" / "gastown.log")
    detail = out.stderr[-3000:] + (gtlog.read_text()[-4000:] if gtlog.is_file() else "")
    if "No permissions to create a new namespace" in out.stderr or "bwrap:" in out.stderr[:200]:
        pytest.skip(f"bubblewrap cannot start here: {out.stderr[:200]}")
    rec = json.loads((ctx.outputs_dir / "collaborate.json").read_text())
    runs = [json.loads(p.read_text()) for p in log.glob("*.json")]
    assert out.returncode == 0 and rec["ok"], (detail, [(r["role"], r["steps"][-3:])
                                                         for r in runs if r["role"]])
    # The Mayor (not the adapter) filed the beads, from the task Gas Town's nudge gave it.
    # (Gas Town's daemon may start a role's session again, as its supervisor does: the
    # session that worked is the one with steps.)
    mayors = [r for r in runs if r["role"] == "mayor"]
    [mayor] = [r for r in mayors if any(str(st[0]).startswith("bd create")
                                        for st in r["steps"])]
    assert "Add a.txt" in mayor["told"] and "Add b.txt" in mayor["told"]
    creates = [st for st in mayor["steps"] if str(st[0]).startswith("bd create")]
    slings = [st for st in mayor["steps"] if str(st[0]).startswith("gt sling")]
    assert len(creates) == 2 and all(st[1] == 0 for st in creates), creates
    assert len(slings) == 2 and all(st[1] == 0 for st in slings), slings
    assert rec["roles"] == ["mayor", "witness", "refinery"]
    assert [b["status"] for b in rec["beads"]] == ["closed", "closed"]
    # The Refinery merged both through the merge queue, and the merged change is kept.
    refineries = [r for r in runs if r["role"] == "work/refinery"]
    posts = [st for r in refineries for st in r["steps"]
             if str(st[0]).startswith("gt mq post-merge")]
    assert len(posts) == 2 and all(st[1] == 0 for st in posts), posts
    assert all("Source issue closed" in st[3] for st in posts)
    refinery = next(r for r in refineries if any(
        str(st[0]).startswith("gt mq post-merge") for st in r["steps"]))
    assert any(r["role"] == "work/witness" for r in runs)
    written = sorted(p.name for p in ctx.workspace.iterdir())
    assert len(written) == 3 and "README.md" in written, written
    assert sorted(rec["changed"]) == sorted(n for n in written if n != "README.md")
    # Every session metered: the Mayor 3, each polecat 2, the Refinery 1 per merge.
    assert rec["requests"] == 9, rec["sessions"]
    polecats = [r for r in runs if "/polecats/" in r["role"]]
    assert len(polecats) == 2, [r["role"] for r in runs]
    for r in [*polecats, mayor, refinery]:
        argv = r["argv"]
        # Every session gets exactly a headless one's controls, on the run's model, pinned.
        assert argv[:2] == ["--setting-sources", ""] and r["config"] == str(plan)
        assert r["model"] == "claude-haiku-5-5" and argv.count("--model") == 1
        assert "--dangerously-skip-permissions" not in argv
        assert not any(a.endswith(".claude/settings.json") for a in argv)
        assert "pretooluse_hook.py" in json.dumps(r["hooks"]["PreToolUse"])
        assert len(r["hooks"]["PreToolUse"]) == 1 and set(r["hooks"]) <= (
            host_agents.EXTRA_HOOK_EVENTS | {"PreToolUse"})
    for r in polecats:
        prime = next(s for s in r["steps"] if s[0] == "SessionStart" and "prime" in s[1])
        # Gas Town's `gt prime --hook` found the polecat's bead on its hook.
        assert prime[2] == 0 and prime[5] > 20 and not prime[4], prime
        done = next(s for s in r["steps"] if s[0] == "gt done")
        assert done[1] == 0, done
    # Nothing of Gas Town's was left running: the program stopped its town first, and the
    # jail's pid namespace is gone.
    assert "gt down --all --polecats" in gtlog.read_text()
