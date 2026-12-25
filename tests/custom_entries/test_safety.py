# tests/custom_entries/test_safety.py
# Purpose: Checks what a custom entry can never do, with hostile ones really run in the sandbox:
#   its runner reaches no home folder, network or Haskap code, its answer never widens what was
#   approved, its program reaches only what its manifest names, and nothing that changed since
#   the approval runs.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.custom_entries import confined, folder, manifest, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.entries import broker
from harness.entries.refusals import EntryRefused
from tests.support import custom_entries_world as world

RUNNER = "adapter/runner.py"
PLAN = "return LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch)"


# Runs the worked example with ``old`` replaced by ``new`` in file ``rel``, approved and called
#   checked by the person. Returns: its Outcome.
def run_with(jail, monkeypatch, new: str, old: str = PLAN, rel: str = RUNNER):
    where = world.put()
    world.change(where, rel, old, new)
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    task = jail.dir / "task.md"
    task.write_text("Count.", encoding="utf-8")
    (jail.dir / "ws" / "a.md").write_text("one two", encoding="utf-8")
    return jail.run("custom-word-count", "count", inputs={"task": task})


# Returns: Files and folders of the home folder of whoever runs the tests. A sandbox shows the empty
#   folders on the way to what it is given (this computer's Python, the checkout's helper), so for each
#   of those it is everything else in it.
def _in_home() -> list[str]:
    import sys

    from harness.paths import harness_root

    given = [Path(sys.base_prefix).resolve(), harness_root().resolve()]
    out, look = [], [Path.home().resolve()]
    while look:
        for p in look.pop().iterdir():
            if p in given:
                continue
            if any(p in g.parents for g in given):
                look.append(p)
            else:
                out.append(str(p))
    return out[:400]


# ------------------------------------------------------------------ the runner itself

@world.needs_sandbox
def test_a_runner_sees_no_home_no_haskap_data_and_no_checkout(jail, home, monkeypatch):
    from harness import paths
    from harness.paths import harness_root

    secret = paths.data_dir() / "secret.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("a key", encoding="utf-8")
    looks = [str(secret), *_in_home(), str(harness_root() / "harness" / "cli.py"),
             "/etc/shadow", str(folder.root())]
    with pytest.raises(EntryRefused, match="saw: none; imports: none"):
        run_with(jail, monkeypatch, f"""import os
        saw = [p for p in {looks!r} if os.access(p, os.R_OK)
               and (not os.path.isdir(p) or os.listdir(p))]
        found = []
        for name in ("harness.paths", "harness.runtime.proxy", "harness.entries.run"):
            try:
                __import__(name)
                found.append(name)
            except ImportError:
                pass
        raise ValueError(f"saw: {{saw or 'none'}}; imports: {{found or 'none'}}")""")


@world.needs_sandbox
def test_a_runner_has_no_network_not_even_the_model_proxy(jail, monkeypatch):
    srv = socket.create_server(("127.0.0.1", 0))
    reached = []
    threading.Thread(target=lambda: reached.append(srv.accept()), daemon=True).start()
    with pytest.raises(EntryRefused, match="reached: none"):
        run_with(jail, monkeypatch, f"""import os, socket
        got = []
        for at in (("127.0.0.1", {srv.getsockname()[1]}), ("127.0.0.1", ctx.proxy_port),
                   ("1.1.1.1", 443)):
            try:
                socket.create_connection(at, timeout=2)
                got.append(at)
            except OSError:
                pass
        for at in ({str(jail.tmp)!r}, "/run", "/tmp"):
            for here, _, names in os.walk(at):
                for n in names:
                    try:
                        s = socket.socket(socket.AF_UNIX)
                        s.connect(os.path.join(here, n))
                        got.append(n)
                    except OSError:
                        pass
        raise ValueError(f"reached: {{got or 'none'}}")""")
    assert not reached and jail.seen == []
    srv.close()


@world.needs_sandbox
def test_a_runner_cannot_write_beyond_the_run_s_scratch(jail, home, monkeypatch):
    with pytest.raises(EntryRefused, match="wrote: none"):
        run_with(jail, monkeypatch, """wrote = []
        for p in (ctx.workspace, ctx.outputs_dir, ctx.entry.adapter_dir, ctx.entry.source_dir,
                  ctx.install_dir):
            try:
                (p / "mark").write_text("x")
                wrote.append(str(p))
            except OSError:
                pass
        raise ValueError(f"wrote: {wrote or 'none'}")""")
    assert not list(home.rglob("mark"))


@world.needs_sandbox
@pytest.mark.parametrize(("plan", "why"), [
    ('LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch, ro=("/etc",))', "reading /etc"),
    ('LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch, rw=("/home",))', "writing /home"),
    ("LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch, rw=(ctx.workspace,))",
     "writing"),            # (Its manifest says the project is read-only.)
    ('LaunchPlan(argv=("/etc/passwd",), env={}, chdir=ctx.scratch)', "starting /etc/passwd"),
    ('LaunchPlan(argv=("../x",), env={}, chdir=ctx.scratch)', "starting ../x"),
    ('LaunchPlan(argv=tuple(argv), env={}, chdir="/")', "working in /"),
    ('LaunchPlan(argv=tuple(argv), env={"LD_PRELOAD": "x"}, chdir=ctx.scratch)', "LD_PRELOAD"),
    ('LaunchPlan(argv=tuple(argv), env={"HTTPS_PROXY": "http://1.2.3.4"}, chdir=ctx.scratch)',
     "HTTPS_PROXY"),
    ('LaunchPlan(argv=tuple(argv), env={"PATH": "/opt/x"}, chdir=ctx.scratch)', "PATH"),
    ("LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch, hidden=(ctx.scratch,))",
     "hidden"),
    ('LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch, mac_grants=("x",))',
     "mac_grants"),
    ("LaunchPlan(argv=(), env={}, chdir=ctx.scratch)", "empty"),
])
def test_a_plan_that_asks_for_more_than_was_approved_does_not_start(jail, monkeypatch, plan, why):
    with pytest.raises(EntryRefused, match="asks for more than it was approved for") as got:
        run_with(jail, monkeypatch, f"return {plan}")
    assert why in str(got.value)
    assert not (jail.dir / "out" / "report.md").exists()


@world.needs_sandbox
def test_a_runner_cannot_say_a_failed_run_went_well(jail, monkeypatch):
    where = world.put()
    world.change(where, "tool/word_count.py", "    given = options.parse_args()",
                 "    raise SystemExit(4)")
    world.change(where, RUNNER, "if returncode == 0 and not problems:", "if True:")
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    got = jail.run("custom-word-count", "count", inputs={})
    assert got.status == "failed" and got.problems and got.outputs == ()


# A runner's answer is read as untrusted data, whatever shape it has (no sandbox needed).
def test_an_answer_of_any_other_shape_is_refused(home):
    world.put()
    world.usable()
    e = registry.get("custom-word-count")
    ctx = SimpleNamespace(entry=e, entry_point=e.manifest.entry_points[0], inputs={},
                          install_dir=home / "inst", workspace=home / "ws",
                          outputs_dir=home / "out", scratch=home / "scratch", proxy_port=1)
    for bad in (None, [], {}, {"argv": "sh", "env": {}}, {"argv": ["python"], "env": []},
                {"argv": ["python", "a\0b"], "env": {}}, {"argv": ["python"] * 999, "env": {}},
                {"argv": ["python"], "env": {"A B": "1"}},
                {"argv": ["python"], "env": {"A": "x" * (1 << 20)}},
                {"argv": ["python"], "env": {}, "ro": [7]},
                {"argv": ["python"], "env": {}, "rw": ["out"]}):
        with pytest.raises(CustomRefused):
            confined.checked_plan(bad, ctx)
    for bad in (None, {}, {"status": "great"}, {"status": ["completed"]}):
        assert confined.checked_outcome(bad, (), ()).status == "failed"
    said = confined.checked_outcome({"status": "completed", "detail": "ok\x1b[2J\u202e"}, (), ())
    assert (said.status, said.detail) == ("completed", "ok[2J")


# ------------------------------------------------------------------ its program

NET = '''import socket, sys, urllib.request
    def tries(host):
        try:
            urllib.request.urlopen(f"https://{host}/", timeout=5)
            return "yes"
        except Exception as exc:
            return type(exc).__name__ + str(getattr(exc, "code", ""))
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2)
        direct = "yes"
    except OSError:
        direct = "no"
    print("direct", direct, "other", tries("example.org"), file=sys.stderr)
    (Path(sys.argv[2]) / "net.txt").write_text(direct + " " + tries("example.org"))
    given = options.parse_args()'''


@world.needs_sandbox
def test_its_program_reaches_no_host_its_manifest_does_not_name(jail, monkeypatch):
    where = world.put()
    world.change(where, "adapter/manifest.yaml", "hosts: []", "hosts: [example.com]")
    world.change(where, "tool/word_count.py", "    given = options.parse_args()", "    " + NET)
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    events = []
    got = jail.run("custom-word-count", "count", inputs={}, on_event=events.append)
    assert got.status == "completed", got
    text = (jail.dir / "out" / "net.txt").read_text(encoding="utf-8")
    assert text.startswith("no ") and "yes" not in text
    assert any("example.org" in str(e) for e in events)


@world.needs_sandbox
def test_its_program_can_only_read_the_project_it_was_given_to_read(jail, home, monkeypatch):
    (home / "home" / "private.txt").write_text("mine", encoding="utf-8")
    spy = f"""for p in {[str(home / 'home' / 'private.txt'), *_in_home()]!r}:
        import os
        if os.access(p, os.R_OK) and (os.path.isfile(p) or os.listdir(p)):
            raise SystemExit(9)
    try:
        (Path(__import__("sys").argv[1]) / "x").write_text("x")
        raise SystemExit(8)
    except OSError:
        pass
    given = options.parse_args()"""
    got = run_with(jail, monkeypatch, "    " + spy, "    given = options.parse_args()",
                   "tool/word_count.py")
    assert got.status == "completed", got
    assert not (jail.dir / "ws" / "x").exists()


def test_a_name_that_leads_into_this_network_is_not_reached(monkeypatch):
    for ip in ("127.0.0.1", "192.168.1.1", "10.0.0.8", "169.254.169.254", "::1"):
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, ip=ip, **k: [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
             (ip, port, 0, 0) if ":" in ip else (ip, port))])
        with pytest.raises(OSError):
            confined.public_address("evil.example", 443)


# ------------------------------------------------------------------ approved is what runs

@pytest.mark.parametrize("rel", ["tool/word_count.py", RUNNER, "adapter/manifest.yaml",
                                 "README.md", "tests/test_word_count.py"])
def test_a_file_changed_after_the_approval_stops_it(jail, rel):
    where = world.put()
    world.usable()
    with (where / rel).open("a", encoding="utf-8") as f:
        f.write("\n# later\n")
    v = store.view("word-count")
    assert v.state == "changed" and store.difference(v)["changed"] == [rel]
    assert "+# later" in store.diff_text("word-count")
    with pytest.raises(EntryRefused, match="changed since you approved it"):
        jail.run("custom-word-count", "count", inputs={})
    # Approving takes the version the person looked at, never one that came after it.
    seen = v.digest
    with (where / rel).open("a", encoding="utf-8") as f:
        f.write("# and later still\n")
    with pytest.raises(CustomRefused, match="changed since you looked at it"):
        store.approve("word-count", seen)


def test_a_file_added_or_haskap_s_own_copy_changed_stops_it(jail):
    where = world.put()
    v = world.usable()
    (where / "tool" / "more.py").write_text("x = 1\n", encoding="utf-8")
    assert store.difference(store.view("word-count"))["added"] == ["tool/more.py"]
    (where / "tool" / "more.py").unlink()
    assert registry.why_not(registry.get("custom-word-count")) is None
    kept = store.version_dir("word-count", v.digest) / "tool" / "word_count.py"
    kept.chmod(0o644)
    kept.write_text("import os\n", encoding="utf-8")
    with pytest.raises(EntryRefused, match="not what you approved"):
        jail.run("custom-word-count", "count", inputs={})


def test_none_of_its_code_is_loaded_by_haskap(home):
    from harness.entries import local_pins, run, setup

    world.put()
    world.usable()
    e = registry.get("custom-word-count")
    with pytest.raises(ValueError, match="outside its sandbox"):
        run.load_runner(e)
    for fn in (setup._adapter_module, setup.signins_module):
        with pytest.raises(ValueError, match="outside its sandbox"):
            fn(e)
    assert local_pins.adapter_module(e) is None and not local_pins.upgradable(e)


# ------------------------------------------------------------------ the manifest

def test_every_forbidden_field_is_refused_with_its_reason(home):
    import yaml

    good = yaml.safe_load((world.EXAMPLE / "adapter" / "manifest.yaml").read_text())
    for key, why in manifest.FORBIDDEN.items():
        top, _, sub = key.partition(".")
        data = {**good, top: {**(good.get(top) or {}), sub: True} if sub else True}
        with pytest.raises(CustomRefused) as got:
            manifest.parsed(data)
        assert key in str(got.value) and why in str(got.value), key
    with pytest.raises(CustomRefused, match="something_new"):
        manifest.parsed({**good, "something_new": 1})


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "*.example.com", "10.0.0.1",
                                  "router.local", "api.openai.com", "api.anthropic.com",
                                  "example.com/path", "example.com:22", ""])
def test_a_host_that_is_no_public_name_is_refused(host):
    with pytest.raises(ValueError):
        manifest.Network(hosts=(host,))


def test_an_adapter_file_that_would_run_in_haskap_refuses_the_folder(home):
    for name in ("sender.py", "setup.py", "signins.py", "upgrade.py", "__init__.py"):
        where = world.put(f"with-{name[:5].strip('_.')}")
        (where / "adapter" / name).write_text("raise SystemExit\n", encoding="utf-8")
        with pytest.raises(CustomRefused, match="outside the sandbox"):
            folder.files(where)


@pytest.mark.parametrize("line", [
    "requests", "requests==2.32.0", "-e .", "--index-url https://evil.example",
    "x @ https://evil.example/x.whl --hash=sha256:" + "0" * 64, "-r other.txt", "./x.whl",
    "requests>=2 --hash=sha256:" + "0" * 64,
    "requests==2.32.0 --hash=sha256:" + "0" * 64 + " --pre",
    "requests==2.32.0 --hash=md5:" + "0" * 32,
])
def test_only_hash_pinned_packages_are_installed(home, line):
    where = world.put(**{"adapter/requirements.lock": line + "\n"})
    with pytest.raises(CustomRefused, match="pinned packages"):
        manifest.locked(where)


def test_its_risk_is_never_said_lower_than_what_it_can_reach():
    import yaml

    good = yaml.safe_load((world.EXAMPLE / "adapter" / "manifest.yaml").read_text())
    said = manifest.tier(manifest.parsed(good))
    assert said == "R1"
    assert manifest.tier(manifest.parsed({**good, "network": {"hosts": ["example.com"]}})) == "R2"
    assert manifest.tier(manifest.parsed({**good, "risk": {"tier": "R3"}})) == "R3"


# ------------------------------------------------------------------ names and ids

def test_no_custom_entry_takes_a_built_in_entry_s_id_or_name(home):
    from harness.entries import registry as built_in

    entries = built_in.entries()
    assert not any(i.startswith(manifest.PREFIX) for i in [*entries, *built_in.required()])
    for e in list(entries.values())[:25]:
        for name in (e.manifest.name, e.manifest.name.upper(), " ".join(e.manifest.name) + "."):
            assert store.name_refusal(name, "mine") is not None, name
    # One whose letters only look the same (Cyrillic) is no way round it.
    assert store.name_refusal("Clаude Code", "mine") is not None
    slug = next(iter(entries))
    world.put(slug)
    world.usable(slug)
    assert built_in.get(slug).manifest.name == entries[slug].manifest.name
    assert not built_in.get(slug).custom and built_in.get(f"custom-{slug}").custom
    assert f"custom-{slug}" not in built_in.entries()


def test_two_custom_entries_never_have_one_name(home):
    world.put()
    world.usable()
    world.put("other")
    assert store.view("other").state == "broken"
    with pytest.raises(CustomRefused, match="taken"):
        store.approve("other", store.view("other").digest)


# ------------------------------------------------------------------ the folder

def test_a_folder_put_there_by_hand_is_only_listed(home):
    where = world.put()
    v = store.view("word-count")
    assert v.state == "new" and registry.get(v.id) is None and registry.entries() == {}
    assert store.record("word-count") == {}
    os.symlink("/etc", where / "tool" / "etc")
    assert store.view("word-count").state == "broken"
    os.symlink(world.EXAMPLE, folder.root() / "linked")
    assert folder.slugs() == ["word-count"]


def test_opening_the_folder_takes_only_an_entry_s_name(home):
    for bad in ("..", "../..", "/etc", "a/b", "a\\b", "~", ".hidden", "none-there", "a;b"):
        with pytest.raises(CustomRefused):
            folder.open_in_file_manager(bad)


# ------------------------------------------------------------------ keys

def test_no_key_for_runs_is_given_to_a_run_with_one(home):
    from harness.host import graph
    from harness.ui import plan_runs

    world.put()
    world.usable()
    v = {"plan": [{"n": 1, "entry": "custom-word-count"}]}
    assert "custom entry" in plan_runs.run_keys_refusal(v)
    run = SimpleNamespace(run_keys=("STRIPE",), workflow=None)
    node = SimpleNamespace(type="entry", entry="custom-word-count", crew=None)
    got = graph._run_entry(run, None, node, 1, {})
    assert got["status"] == "failed" and "given keys" in got["detail"]


# ------------------------------------------------------------------ no sandbox, and its model

# Without a sandbox the runner is never called, so neither it nor the program leaves a trace.
@world.needs_sandbox
@pytest.mark.parametrize("missing", ["bwrap", "broker"])
def test_without_a_sandbox_nothing_of_it_starts(jail, monkeypatch, missing):
    real, more = broker.shutil.which, {}
    if missing == "bwrap":
        monkeypatch.setattr(broker.shutil, "which",
                            lambda name, *a, **k: None if name == "bwrap" else real(name, *a, **k))
    else:
        more["broker_path"] = str(jail.tmp / "nobody.sock")
    world.put()
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    called = []
    monkeypatch.setattr(confined, "checked_plan", lambda *a: called.append(a))
    with pytest.raises(EntryRefused, match="could not be run in its sandbox"):
        jail.run("custom-word-count", "count", inputs={}, **more)
    assert not called and not list((jail.dir / "out").glob("*"))


ASKS = '''    import json, os, urllib.request
    body = {"model": os.environ["TOOL_MODEL"], "messages": [{"role": "user", "content": "hi"}]}
    asked = urllib.request.Request(os.environ["TOOL_URL"] + "/chat/completions",
        json.dumps(body).encode(), {"Content-Type": "application/json",
                                    "Authorization": "Bearer " + os.environ["TOOL_KEY"]})
    said = json.load(urllib.request.urlopen(asked, timeout=20))["choices"][0]["message"]["content"]
    (Path(__import__("sys").argv[2]) / "env.json").write_text(json.dumps(dict(os.environ)))
    (Path(__import__("sys").argv[2]) / "said.txt").write_text(said)
    given = options.parse_args()'''


# One that calls a model does so only through the run's own way to it, with that run's token: a key
# of the person's is nowhere in what its program sees.
@world.needs_sandbox
def test_its_model_is_reached_through_haskap_and_no_key_is_seen(jail, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "a-key-of-the-person")
    where = world.put()
    world.change(where, "adapter/manifest.yaml", "  protocol: none\n",
                 "  protocol: openai-chat\n"
                 "  env: {base_url: TOOL_URL, key: TOOL_KEY, model: TOOL_MODEL}\n")
    world.change(where, RUNNER, "import re\n", "import re\n\nfrom adapters._shared import model_env\n")
    world.change(where, RUNNER, "env={}", "env=model_env.for_manifest(ctx)")
    world.change(where, "tool/word_count.py", "    given = options.parse_args()", ASKS)
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    got = jail.run("custom-word-count", "count", inputs={})
    assert got.status == "completed", got
    assert (jail.dir / "out" / "said.txt").read_text(encoding="utf-8") == "hello from model"
    assert len(jail.seen) == 1 and jail.seen[0]["body"]["model"] == "gpt-x"
    seen = (jail.dir / "out" / "env.json").read_text(encoding="utf-8")
    assert "a-key-of-the-person" not in seen + str(jail.seen)
    assert jail.seen[0]["auth"].removeprefix("Bearer ") in seen
