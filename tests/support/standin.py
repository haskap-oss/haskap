# tests/support/standin.py
# Purpose: The stand-ins behind the free end-to-end checks and `make demo`: the model providers
#   and a local GitHub.
# Used by: scripts/demo_ui.py, tests/conftest.py (the journey fixture),
#   tests/support/planner_world.py and the test modules that start the UI themselves.
# Only these are stood in, and they are labelled everywhere they are used:
# * the model providers: tests.support.provider_standin, which isolate() starts and points every
#   provider endpoint at, with dummy keys saved for it.
# * GitHub: a bare repository on disk seeded with `acme/widgets`, and its REST answers read from
#   that repository (tests.support.github_world.FakeGitHub).
# Everything else is the product: the UI server and what it starts. Real providers and real
# GitHub are never contacted: isolate() removes inherited credentials and sets local-only mode.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from tests.support.github_world import FULL, TOKEN, FakeGitHub, _ident, git

ROOT = Path(__file__).resolve().parents[2]
__all__ = ["FULL", "TOKEN", "seed_github", "start_ui", "switches_dir", "write_config"]


# Writes a pipeline config with every root under `tmp` and the test command on this Python.
# Inputs: modes also copies the committed config/modes.
# Returns: the path of the written pipeline.yaml.
def write_config(tmp: Path, *, modes: bool = False) -> Path:
    cfg = tmp / "cfg"
    cfg.mkdir()
    lines = []

    # A path as a YAML string: JSON's quoting is YAML's, so a Windows path's backslashes stay.
    def q(p) -> str:
        return json.dumps(str(p))

    for line in (ROOT / "config/pipeline.yaml").read_text(encoding="utf-8").splitlines():
        key = line.split(":", 1)[0]
        if key == "runs_root":
            line = f"runs_root: {q(tmp / 'runs')}"
        elif key == "test_command":
            # Split as a POSIX command line later: the interpreter named with "/" only.
            line = f"test_command: {q(Path(sys.executable).as_posix() + ' -m pytest -q')}"
        lines.append(line)
    lines += [f"copy_root: {q(tmp / 'copies')}", f"archive_root: {q(tmp / 'archive')}",
              f"snapshot_root: {q(tmp / 'snapshots')}", f"project_root: {q(tmp / 'projects')}"]
    (cfg / "pipeline.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if modes:
        shutil.copytree(ROOT / "config" / "modes", cfg / "modes")
    return cfg / "pipeline.yaml"


COUNTER_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Counter</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main><h1>Counter</h1><p>Count: <span id="count">0</span></p>
<button id="inc">Add one</button></main>
<script src="app.js"></script></body></html>
"""
# The seeded bug: "Add one" adds two.
COUNTER_JS = """let count = 0;
document.getElementById('inc').onclick = () => {
  count += 2;
  document.getElementById('count').textContent = String(count);
};
"""


# Creates the stand-in GitHub: a bare `acme/widgets` repository under <tmp>/gh, seeded with a
# target that has a real bug (total_pages floors), or, with `empty`, no commits at all.
# Inputs: webapp=True adds a counter page whose button adds two; "build" adds the web application
#   of tests/support/webapp_fixture.py; "node" seeds only the tests/fixtures/node-counter app.
# Returns: (bare repository path, file:// base URL of the stand-in's git server).
# Errors: subprocess.CalledProcessError from git.
def seed_github(tmp: Path, *, empty: bool = False, webapp: bool | str = False) -> tuple[Path, str]:
    gh = tmp / "gh"
    bare = gh / f"{FULL}.git"
    if empty:
        bare.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        return bare, f"file://{gh}"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    # Its own identity: a fresh machine has no ~/.gitconfig to commit with.
    _ident(seed)
    if webapp == "node":
        # The Node application (tests/fixtures/node-counter) and nothing else:
        # its runner is npm's, detected from package.json.
        shutil.copytree(Path(__file__).resolve().parents[1] / "fixtures" / "node-counter", seed,
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules", "dist"))
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "main")
        return bare, f"file://{gh}"
    (seed / "src").mkdir()
    (seed / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return len(items) // per_page\n", encoding="utf-8")
    (seed / "test_paginate.py").write_text("def test_nothing():\n    pass\n", encoding="utf-8")
    if webapp == "build":
        from tests.support import webapp_fixture

        webapp_fixture.write(seed)
    elif webapp:
        (seed / "site").mkdir()
        (seed / "site" / "index.html").write_text(COUNTER_HTML, encoding="utf-8")
        (seed / "site" / "app.js").write_text(COUNTER_JS, encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "seed")
    git(seed, "push", "-q", "origin", "main")
    return bare, f"file://{gh}"


# The person's approval to spend for a terminal `harness run` of the configuration at
# config_path (its budget.run_usd, in mode when given): the configuration's budget alone
# approves nothing, so a run of a paid API team needs `--api-spending-limit USD`.
# Returns: The arguments to add to `run`.
def spending_approval(config_path, mode: str | None = None) -> list[str]:
    from harness.config import load_config

    return ["--api-spending-limit", str(load_config(Path(config_path), mode=mode).budget.run_usd)]


# Makes a new directory for one test's switch files.
# It is inside the checkout (.pytest_cache, git-ignored) because a sandbox has a private /tmp and
# sees the checkout; it is new each time, so two test processes running
# tests of the same name, or a directory an interrupted run left, never share one.
# Returns: the new directory.
# Side effects: records it with testroot.own_external, so a test that fails or is killed before
#   removing it leaves nothing once the run is over or pruned.
def switches_dir(kind: str, name: str) -> Path:
    import tempfile

    from tests.support import testroot

    parent = ROOT / ".pytest_cache" / f"haskap-{kind}"
    parent.mkdir(parents=True, exist_ok=True)
    made = Path(tempfile.mkdtemp(prefix=f"{name[:20]}-", dir=parent))
    testroot.own_external(made)
    return made


# Cuts this process and everything it starts off from real credentials and real endpoints.
# Through harness.runtime.isolation.isolate_process: inherited credential variables (every name
# the harness treats as a credential, any *_API_KEY, the GitHub tokens) are removed; config,
# state and data directories are under `data`; HASKAP_LOCAL_ONLY is set and the egress socket
# guard installed. Then it saves the provider stand-in's dummy keys (except those named in
# HASKAP_JOURNEY_WITHHOLD_KEYS), starts that stand-in and points provider endpoints at it.
# Returns: {"provider_standin": the running stand-in, "endpoints": the endpoint map}.
# Side effects: changes os.environ and saved keys for the whole process; starts a server thread.
def isolate(data: Path) -> dict:
    import json as _json

    from harness.runtime import provider_keys
    from harness.runtime.isolation import isolate_process
    from harness.runtime.provider_keys import ENDPOINTS_ENV
    from tests.support import provider_standin

    data = Path(data)
    withheld = set(os.environ.get("HASKAP_JOURNEY_WITHHOLD_KEYS", "").split())
    isolate_process(data)
    for pid, key in provider_standin.GOOD.items():
        if f"{pid.upper()}_API_KEY" not in withheld:
            provider_keys.save(pid, key)
    stand_in = provider_standin.start()
    os.environ[ENDPOINTS_ENV] = provider_standin.endpoints(stand_in)
    return {"provider_standin": stand_in,
            "endpoints": _json.loads(provider_standin.endpoints(stand_in))}


# Makes the provider stand-in list the catalogue's models on the API routes, so Refresh models
# can be tried in the demo. Model calls are answered as usual.
# Side effects: extends stand_in.models for "anthropic" and "openai".
def demo_model_lists(stand_in) -> None:
    from harness.providers import availability

    for route in ("anthropic", "openai"):
        listed = stand_in.models.setdefault(route, [])
        listed += [m.split("/", 1)[-1] for m in availability.route_models(route)
                   if m.split("/", 1)[-1] not in listed]


# Saves the demo person's agent profiles, as set on the Agent profiles page before any
# conversation: Anthropic builds, OpenAI reviews and evaluates (another family, as blind review
# needs), every role on an API route the demo stands in for.
# Side effects: writes the saved profiles through harness.runtime.agent_profiles.save.
def save_profiles() -> None:
    from harness import providers
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    # A primary choice on the Anthropic route for `model`.
    def claude(model):
        return {"route": "anthropic", "model": f"anthropic/{model}"}

    # A primary choice on the OpenAI route for `model`.
    def gpt(model):
        return {"route": "openai", "model": f"openai/{model}"}

    plan = {
        "spec": claude("claude-opus-5"),
        "research": gpt("gpt-5.6-terra"),
        "builder": claude("claude-sonnet-5"),
        "reviewer-security": gpt("gpt-5.6-terra"), "reviewer-architecture": gpt("gpt-5.6-terra"),
        "evaluator": gpt("gpt-5.6-terra"),
        "coordinator": claude("claude-opus-5"), "test-engineer": claude("claude-sonnet-5"),
        "browser-acceptance": claude("claude-sonnet-5"),
        "visual-inspector": claude("claude-sonnet-5"),
        # The Documentation role, on the builders' side (Anthropic).
        "documentation": claude("claude-sonnet-5"),
    }
    # Judged against every route connected: the profile is the person's earlier
    # choice, whether or not a key is there today (journeys that withhold a key
    # then see the choice kept and said unavailable, as a person would).
    rts = {a.id: accounts.Route(adapter=a, connected=True, permitted=True, state="ready")
           for a in providers.registry().values()}
    for profile, primary in plan.items():
        ap.save(profile, primary, [], rts=rts)


# Starts the real UI server with every child it starts on the stand-ins.
# Inputs: data holds the stand-in GitHub, the config and every run; switches (inside the checkout)
#   holds the hold/block switch files; demo is the demo label; scenario "webapp", empty_repo
#   and webapp shape the seeded repository; mailbox adds the simulated mailbox page.
# Returns: a dict with the server, its state, the isolation result, the base URL, the bare repo,
#   the switch paths and the sign-in entries from signin_world.
# Side effects: isolates the process (isolate), sets the HASKAP_JOURNEY_* and HASKAP_DEMO_*
#   switch variables and dummy provider keys in os.environ, saves profiles, replaces the GitHub
#   transport, registers the server with ui_leaks and serves on a daemon thread.
def start_ui(data: Path, switches: Path, *, port: int = 0, demo: str = "",
             scenario: str = "", empty_repo: bool = False, webapp: bool | str = False,
             mailbox: bool = False):
    from harness.config import load_config
    from harness.github import client as gh_client
    from harness.ui import server

    isolation = isolate(data)
    if demo:
        demo_model_lists(isolation["provider_standin"])
    withheld = set(os.environ.get("HASKAP_JOURNEY_WITHHOLD_KEYS", "").split())
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if key in withheld:
            os.environ.pop(key, None)
        else:
            os.environ[key] = "sk-standin-not-a-key"
    bare, git_base = seed_github(data, empty=empty_repo,
                                 webapp=webapp or scenario == "webapp")
    os.environ["HASKAP_JOURNEY_BARE"] = str(bare)
    os.environ["HASKAP_JOURNEY_HOLD"] = str(switches / "hold")
    os.environ["HASKAP_JOURNEY_REVIEW_HOLD"] = str(switches / "review-hold")
    os.environ["HASKAP_JOURNEY_DELEGATE"] = str(switches / "delegate")
    os.environ["HASKAP_JOURNEY_LAZY_LEAD"] = str(switches / "lazy-lead")
    os.environ["HASKAP_JOURNEY_SOLO_LEAD"] = str(switches / "solo-lead")
    os.environ["HASKAP_JOURNEY_NESTED_LEAD"] = str(switches / "nested-lead")
    os.environ["HASKAP_JOURNEY_BLOCK"] = str(switches / "block")
    os.environ["HASKAP_JOURNEY_SPEC_HOLD"] = str(switches / "spec-hold")
    os.environ["HASKAP_JOURNEY_SPEC_FAIL"] = str(switches / "spec-fail")
    os.environ["HASKAP_JOURNEY_AUTH_FAIL"] = str(switches / "auth-fail")
    os.environ["HASKAP_JOURNEY_PUBLISH_FAIL"] = str(switches / "publish-fail")
    os.environ["HASKAP_DEMO_CAREFUL"] = str(switches / "careful")
    os.environ["HASKAP_DEMO_LARGE"] = str(switches / "large")
    os.environ["HASKAP_DEMO_KIMI_EXHAUSTED"] = str(switches / "kimi-exhausted")
    os.environ["HASKAP_DEMO_KIMI_REFUSED"] = str(switches / "kimi-refused")
    os.environ["HASKAP_JOURNEY_CHANGE"] = str(switches / "change")
    os.environ["HASKAP_JOURNEY_SELECT_ANYWAY"] = str(switches / "select-anyway")
    os.environ["HASKAP_JOURNEY_LAUNCH"] = str(switches / "launch")
    os.environ["HASKAP_JOURNEY_REVISION_HOLD"] = str(switches / "revision-hold")
    os.environ["HASKAP_JOURNEY_REVISION_PLAN_HOLD"] = str(switches / "revision-plan-hold")
    config_path = write_config(data, modes=True)
    save_profiles()
    gh_client.urllib_transport = FakeGitHub(bare, token=None)

    httpd = server.serve(config=load_config(config_path), config_path=config_path,
                         tickets_root=data / "tickets", port=port)
    state = httpd.RequestHandlerClass.state
    # What it starts carries its mark; closing it ends its turns (tests.support.ui_leaks).
    from tests.support import ui_leaks

    ui_leaks.register(httpd, state)
    ui_close, provider = httpd.server_close, isolation["provider_standin"]

    # Closes the UI, then the provider stand-in isolate started for it: every teardown closes
    # the UI, so the stand-in's socket never outlives its test in the worker.
    def server_close():
        import contextlib

        try:
            ui_close()
        finally:
            with contextlib.suppress(Exception):
                provider.shutdown()
                provider.server_close()

    httpd.server_close = server_close
    # A UI restart inside one world closes only the UI's own socket: the stand-in stays up for the
    # next UI (tests.support.search_switch_journeys.restart).
    httpd.close_ui_only = ui_close
    state.github_api, state.github_git = "https://api.test", git_base
    state.demo = demo

    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    return {"httpd": httpd, "state": state, **signin_world(base, mailbox=mailbox),
            "isolation": isolation,
            "base": base, "bare": bare, "hold": switches / "hold",
            "block": switches / "block", "spec_hold": switches / "spec-hold",
            "spec_fail": switches / "spec-fail", "delegate": switches / "delegate",
            "switches": switches}


# Prepares owner sign-in for the UI at `base` in this isolated, local-only process.
# Always: mail settings for sign-in codes (in a local-only process codes go to the outbox, never
# to a mail server) and the stand-in owner account enrolled through the access module
# (tests.support.signin).
# With `mailbox`: also starts the simulated mailbox page that shows the outbox.
# Returns: owner_email, owner_password and session (a minted owner session for tests); with
#   mailbox also mailbox and mailbox_url. stop_signin closes the mailbox.
def signin_world(base: str, *, mailbox: bool = False) -> dict:
    from tests.support import signin

    out: dict = {}
    if mailbox:
        from tests.support.mailbox_standin import Mailbox

        box = Mailbox()
        out = {"mailbox": box, "mailbox_url": box.base}
    signin.enroll()
    return {**out, "owner_email": signin.OWNER_EMAIL, "owner_password": signin.OWNER_PASSWORD,
            "session": signin.mint()}


# Closes the simulated mailbox that signin_world started, if any.
def stop_signin(ui: dict) -> None:
    if ui.get("mailbox") is not None:
        ui["mailbox"].close()


# Lets the runs this UI started finish by themselves for up to `wait` seconds in total, then
# stops the rest (stop_runs): a test's runs must not outlive it (ui_leaks fails a test whose runs do).
def end_runs(ui: dict, wait: float = 60.0) -> None:
    import contextlib
    import time

    deadline = time.monotonic() + wait
    for r in list(getattr(ui.get("state"), "started", {}).values()):
        with contextlib.suppress(Exception):
            r.process.wait(timeout=max(0.0, deadline - time.monotonic()))
    stop_runs(ui)


# Stops the runs and publishers this UI started that are still going, as Stop run does:
# SIGTERM to the process group (to the process when it leads none), then SIGKILL after `timeout`
# seconds, each through a pidfd taken while the process is still the UI's unreaped child
# (testroot.signal_child): never a process or group that took its number.
# Side effects: signals processes; waits for them.
def stop_runs(ui: dict, timeout: float = 20.0) -> None:
    import signal

    from tests.support import testroot

    state = ui.get("state")
    procs = [r.process for r in list(getattr(state, "started", {}).values())]
    for proc in procs + list(getattr(state, "publishing", {}).values()):
        if proc.poll() is not None:
            continue
        testroot.signal_child(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=timeout)
        except Exception:  # noqa: BLE001 - it did not stop in time
            testroot.signal_child(proc, testroot.KILL)
