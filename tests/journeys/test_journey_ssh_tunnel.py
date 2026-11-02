# tests/journeys/test_journey_ssh_tunnel.py
# Purpose: Journey: the owner account opens Haskap through a real SSH tunnel, and a run
#   outlives the tunnel going down and coming back.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The supported way in from another computer without the HTTPS gateway is
# `ssh -N -L <port>:127.0.0.1:<port> <user>@<execution computer>` (docs/remote.md).
# Here that is real OpenSSH end to end (tests/support/ssh_tunnel.py): an
# unprivileged sshd in this computer's network and pid namespaces with a
# throwaway host key and configuration, and the ssh client with a throwaway key;
# never ~/.ssh or the real SSH configuration. Every browser request goes through
# the tunnel and reaches the UI over loopback, from sshd. Through the tunnel a
# real Chrome signs in with the password and the emailed code (the outbox a
# local-only process writes stands in for mail); is refused everything without
# the owner session, as is any other request (arriving over loopback opens
# nothing); opens Agent profiles, provider usage, Workflows (and a workflow's
# graph preview where the tree has one) and a run's Activity, Approve and Graph tabs
# (and its PNG export where the tree has one); and loses the tunnel in the
# middle of a run (the client's ssh ends, then sshd itself restarts) and gets it
# back, while the run goes on in the same process and no command runs twice. The
# run is the real UI, the real `harness run` and the pinned Claude Code on the
# GLM Coding Plan stand-in (tests/support/journey_world.py); only providers and
# mail are stand-ins. A separate SSH host (the SSH journeys' OpenSSH container)
# is registered through the tunnel to show that the run does not execute there:
# remote execution over SSH is not implemented (docs/remote.md).
# HASKAP_SSH_TESTS=required runs it; HASKAP_TEST_SHOTS names a screenshot directory.

from __future__ import annotations

import json
import os
import shutil
import struct
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, WHY
from tests.support import journeys, probes, signin, ssh_tunnel
from tests.support.browser import CHROME, Page
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import (
    FIX_BASIC,
    TICKET_FILE,
    JourneyWorld,
    Scripted,
    say,
    shot,
)
from tests.support.shots import shots_dir
from tests.support.zai_coding_world import KEY as CODING_KEY
from tests.support.zai_quota_standin import QuotaStandin

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, pytest.mark.browser, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
# The builder's one command, marked so each time it runs is counted.
MARK = "ssh-tunnel-journey-command"
COMMAND = f": {MARK}; {FIX_BASIC}"
REQUEST_ID = "ssh-tunnel-journey-run"
OWNER_END = "::1"
# Routes that need the owner's session (reads, a run's records, writes).
PROTECTED_GET = ["/api/meta", "/api/runs", "/api/agent-profiles", "/api/providers",
                 "/api/library", "/api/hosts", "/api/access", "/api/sessions"]
PROTECTED_POST = [("/api/run", {"ticket_path": TICKET_FILE, "workflow": {}}),
                  ("/api/hosts/add", {"host": "127.0.0.1", "user": "x"}),
                  ("/api/target", {})]


# ------------------------------------------------------------------ helpers

# Polls a JavaScript condition on the page every 0.15 seconds, ignoring errors between
# documents.
# Errors: AssertionError with page errors and on-screen text when timeout passes.
def _until(page, condition: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if page.js(f"try {{ return !!({condition}); }} catch (e) {{ return false; }}"):
                return
        except AssertionError:
            pass                                    # between documents
        time.sleep(0.15)
    raise AssertionError(f"timed out waiting for {condition}; page errors {page.errors[:3]}; on screen: "
                         + str(page.js("return document.body ? document.body.innerText.slice(0, 900) : ''")))


# Sends one request through signin.call.
# Returns: (HTTP status, decoded body).
def _http(base: str, path: str, *, method: str = "GET", body=None, headers=None,
          session: str = "") -> tuple[int, dict]:
    st, out, _ = signin.call(base, path, method=method, body=body, headers=headers,
                             session=session)
    return st, out


# Returns: True when base/healthz answers without a proxy within three seconds.
def _reachable(base: str) -> bool:
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(base + "/healthz",
                                                                           timeout=3)
        return True
    except (urllib.error.URLError, OSError):
        return False


# Takes screenshots of the page at desktop and phone widths, scrolled so that target is
# in view; with fit, also after the graph's Fit.
# Side effects: Resizes the page and ends at the desktop size.
def _both(page, name: str, *, target: str = "", fit: bool = False) -> None:
    for size, dims in SIZES.items():
        page.size(*dims)
        time.sleep(0.5)
        # A click scrolls whatever contains its element: put every container back,
        # then bring ``target`` into view inside the page's own scrolling area.
        page.js(f"const e = document.querySelector({json.dumps(target or 'body')});"
                " for (let a = e && e.parentElement; a; a = a.parentElement) if (a.id !== 'chat') a.scrollTop = 0;"
                " document.scrollingElement.scrollTop = 0;"
                " const c = document.getElementById('chat');"
                + (" if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 16;"
                   if target else "")
                + " await new Promise(r => setTimeout(r, 400)); await document.fonts.ready; return 1")
        shot(page, f"ssh-{name}-{size}.png")
        if fit and page.js("return !!document.getElementById('graph-fit')"):
            page.js("document.getElementById('graph-fit').click();"
                    " await new Promise(r => setTimeout(r, 500)); return 1")
            shot(page, f"ssh-{name}-{size}-fit.png")
    page.size(*SIZES["desktop"])


# Returns: Names, sizes and modification times of ~/.ssh entries (never their contents),
#   or {} when it does not exist.
def _ssh_dir_state() -> dict:
    d = Path(os.path.expanduser("~/.ssh"))
    if not d.is_dir():
        return {}
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in d.iterdir()}


# Parses a PNG's chunks.
# Returns: Its width, height, pHYs resolution and unit, and the size of its decompressed
#   image data.
# Errors: AssertionError when data is not a PNG.
def _png_info(data: bytes) -> dict:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    out, i = {}, 8
    while i < len(data):
        n, kind = struct.unpack(">I4s", data[i:i + 8])
        chunk = data[i + 8:i + 8 + n]
        if kind == b"IHDR":
            out["width"], out["height"] = struct.unpack(">II", chunk[:8])
        elif kind == b"pHYs":
            x, y, unit = struct.unpack(">IIB", chunk)
            out["ppm"], out["unit"] = (x, y), unit
        elif kind == b"IDAT":
            out.setdefault("idat", b"")
            out["idat"] += chunk
        i += 12 + n
    if "idat" in out:
        out["raw_bytes"] = len(zlib.decompress(out.pop("idat")))
    return out


# Signs in on the page through the tunnel: address and password, then the code from the
# outbox.
# Returns: The session the page stored in localStorage.
def _sign_in_by_page(page, base: str, address: str, password: str) -> str:
    page.goto(base + "/")
    _until(page, "document.getElementById('signin-email')")
    before = signin.outbox_count()
    page.click("#signin-email")
    page.type(address)
    page.click("#signin-password")
    page.type(password)
    page.click("#signin-continue")
    _until(page, "document.getElementById('signin-code')")
    shot(page, "ssh-sign-in-code-desktop.png")
    code = signin.outbox_code(address, after=before)
    page.click("#signin-code")
    page.type(code)
    page.click("#signin-code-verify")
    _until(page, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')")
    return page.js("return localStorage.getItem('haskap_session')")


# Returns: A scripted-answer hook for the builder that runs COMMAND first, then holds
#   its next request until gate is set (up to 420 seconds) so the run is mid-work while
#   the tunnel goes.
def _builder_holds(gate: threading.Event, entered: threading.Event):
    held = []

    # Answers the builder's first request with COMMAND; on the next one sets entered and
    # waits for gate, then lets the script finish.
    # Returns: The terminal answer, or None to let the script answer.
    def hook(s):
        if s.role is None or s.role.value != "builder":
            return None
        if s.results == 0:
            return say("terminal", command=COMMAND)
        if not held:
            held.append(1)
            entered.set()
            gate.wait(420)
        return None                                 # the script's own finish
    return hook


# Applies journey 1's team: builder, Documentation and research on the GLM Coding Plan,
# reviewers and coordinator of other families.
def _team(p: dict) -> None:
    journeys.chain(p, "builder-a", journeys.GLM_PLAN)
    # Documentation is of the build: with the builder, as journey 1's.
    journeys.chain(p, "documentation", journeys.GLM_PLAN)
    journeys.chain(p, "research", journeys.GLM_PLAN)
    journeys.chain(p, "security-reviewer", journeys.OPENAI)
    journeys.chain(p, "design-reviewer", journeys.CLAUDE_API)
    journeys.chain(p, "coordinator", journeys.CLAUDE_API)


# Returns: The run's hook records that mention MARK (each run of the builder's command).
def _commands(run_dir: Path) -> list[dict]:
    hooks = [json.loads(x) for x in (run_dir / "hooks.jsonl").read_text().splitlines() if x.strip()]
    return [h for h in hooks if MARK in json.dumps(h)]


# ------------------------------------------------------------------ the journey

# Module-scoped fixture: runs the whole journey once through a real tunnel (sign-in,
# pages, a run started from the page, tunnel lost and regained twice, a resent start, an
# SSH host registered, the finished run's pages and export).
# Returns: The world, the sshd, everything seen along the way, the root, the tunnel's
#   base URL and the ~/.ssh state before.
# Errors: Skips when the SSH tooling is missing (through ssh_tunnel.require).
# Side effects: Starts sshd, a Z.ai quota stand-in and Chrome; cleans them up
#   afterwards.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    ssh_tunnel.require()
    root = tmp_path_factory.mktemp("ssh-tunnel")
    ssh_home_before = _ssh_dir_state()
    sshd = ssh_tunnel.ExecutionSSHD(Path(tempfile.mkdtemp(prefix="hxt", dir="/tmp"))).start()
    quota_api = QuotaStandin(key=CODING_KEY)
    os.environ["HASKAP_ZAI_QUOTA_ORIGIN"] = quota_api.origin
    gate, entered = threading.Event(), threading.Event()
    script = Scripted()
    script.custom.append(_builder_holds(gate, entered))
    w = JourneyWorld(root, plans=True, script=script)
    pages: list[Page] = []
    seen: dict = {"shots": []}
    try:
        w.connect("glm-coding", "openai", "anthropic")
        ui_port = w.ui["httpd"].server_address[1]
        # The documented command gives the owner's end Haskap's own port
        # (ssh -N -L <port>:127.0.0.1:<port>). On one computer, where Haskap holds
        # that port on 127.0.0.1, the owner's end is the same port on ::1.
        local = ui_port
        base = f"http://[{OWNER_END}]:{local}"
        sshd.open_tunnel(local, ui_port, OWNER_END)
        seen.update(base=base, ui_port=ui_port, local=local,
                    command=" ".join(sshd.ssh_argv(local, ui_port, OWNER_END)))

        # 1. Sign in through the tunnel: the password, then the emailed code.
        desk = Page(root / "chrome-desk", *SIZES["desktop"])
        pages.append(desk)
        session = _sign_in_by_page(desk, base, w.ui["owner_email"], w.ui["owner_password"])
        seen["session"] = session
        seen["forwarded_after_sign_in"] = sshd.forwarded(ui_port)

        # 2. The pages, through the tunnel.
        desk.goto(base + "/#agent-profiles")
        _until(desk, "document.querySelector('#agent-profiles [data-part=profile-row]')")
        seen["profile_rows"] = desk.js("return document.querySelectorAll('#agent-profiles [data-part=profile-row]').length")
        _both(desk, "agent-profiles")
        desk.goto(base + "/#settings/providers")
        _until(desk, "document.getElementById('provider-cards') && document.querySelector('#provider-cards .usage-block')")
        seen["quota_reads_on_open"] = len(quota_api.requests) + len(quota_api.foreign)
        asked = len(w.script.log)
        # The card's Refresh, through the tunnel: Z.ai's quota query (its stand-in), no model request.
        if desk.js("return !!document.getElementById('usage-refresh-glm-coding')"):
            desk.click("#usage-refresh-glm-coding")
            _until(desk, "document.getElementById('usage-windows-glm-coding')")
            seen["usage_refreshed"] = True
        seen["quota_reads"] = list(quota_api.requests)
        seen["quota_foreign"] = list(quota_api.foreign)
        seen["model_requests_by_usage"] = len(w.script.log) - asked
        seen["usage"] = desk.js("""return [...document.querySelectorAll('#provider-cards .usage-block')]
            .map(b => ({id: b.id, text: b.innerText}))""")
        _both(desk, "usage", target="#usage-glm-coding")
        desk.goto(base + "/#workflows")
        _until(desk, "document.querySelector('#thread a[href^=\"#workflows/\"]')")
        seen["workflows"] = desk.js("""return [...new Set([...document.querySelectorAll('#thread a[href^="#workflows/"]')]
            .map(a => a.getAttribute('href')))]""")
        _both(desk, "workflows")
        asked = len(w.script.log)
        seen["workflow_preview"] = _workflow_preview(desk, base, seen["workflows"])
        seen["model_requests_by_preview"] = len(w.script.log) - asked

        # 3. The run, started from the page's own request through the tunnel.
        sid = w.task()
        asked = len(w.script.log)
        seen["stack_preview"] = _stack_preview(desk, base, sid)
        seen["model_requests_by_stack_preview"] = len(w.script.log) - asked
        definition = w.setup(sid, edit=_team)
        start = {"ticket_path": TICKET_FILE, "mode": definition["mode"], "workflow": definition,
                 "request_id": REQUEST_ID}
        st, run = _http(base, "/api/run", method="POST", body=start, session=session,
                        headers={"Origin": base})
        assert st == 200 and run.get("run_id"), run
        run_id = run["run_id"]
        seen.update(run_id=run_id, start=start)
        assert entered.wait(420), "the builder never got past its command:\n" + "\n".join(w.transcript()[-30:])
        run_dir = w.run_dir(run_id)
        proc = w.state.started[run_id].process
        seen["pid"] = proc.pid
        seen["commands_before"] = len(_commands(run_dir))
        desk.goto(f"{base}/#run/{run_id}/activity")
        _until(desk, "document.getElementById('panel-activity') && !document.getElementById('panel-activity').hidden")
        seen["activity_during"] = desk.js("return document.getElementById('panel-activity').innerText")
        _both(desk, "run-activity-working")
        desk.js("document.getElementById('tab-graph').click(); return 1")
        _until(desk, "document.querySelector('#panel-graph .g-node[data-node]')", timeout=60)
        seen["graph_during"] = desk.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
            .map(e => [e.dataset.node, e.dataset.state]))""")
        _both(desk, "run-graph-working", target="#tab-graph", fit=True)

        # 4. The tunnel goes: the client's ssh ends.
        sshd.close_tunnel()
        seen["unreachable_when_closed"] = not _reachable(base)
        _until(desk, "document.querySelector('.offline')", timeout=30)
        shot(desk, "ssh-tunnel-lost-desktop.png")
        seen["alive_when_closed"] = proc.poll() is None and not gate.is_set()
        # ... and back: the page carries on by itself, on the same run.
        sshd.open_tunnel(local, ui_port, OWNER_END)
        _until(desk, "!document.querySelector('.offline')", timeout=30)
        seen["hash_after_reconnect"] = desk.js("return location.hash")
        # 5. Then the execution computer's sshd restarts, ending the tunnel from its side.
        sshd.stop()
        sshd.tunnel.wait(timeout=30)
        seen["ssh_exit_when_server_went"] = sshd.tunnel.returncode
        _until(desk, "document.querySelector('.offline')", timeout=30)
        sshd.start()
        sshd.open_tunnel(local, ui_port, OWNER_END)
        _until(desk, "!document.querySelector('.offline')", timeout=30)
        seen["alive_after_reconnects"] = proc.poll() is None
        seen["commands_during"] = len(_commands(run_dir))
        # The page's own start request, sent again (a resent request after a reconnect):
        # the same run, nothing started.
        st, again = _http(base, "/api/run", method="POST", body=start, session=session,
                          headers={"Origin": base})
        seen["resent"] = (st, again)
        seen["started_while_held"] = sorted(w.state.started)

        # 6. A separate SSH host, registered through the tunnel: it never runs the work.
        seen["ssh_host"] = _register_ssh_host(base, session, root)

        gate.set()
        w.wait_end(run_id)
        w.freeze_env()
        seen["run_dir"] = run_dir
        seen["pid_at_end"] = w.state.started[run_id].process.pid
        seen["builder_terminals"] = [r["args"].get("command", "") for r in w.seen(role="builder")
                                     if r["tool"] == "terminal"]

        # 7. The Approve tab and the Graph of the finished run; the graph's export.
        desk.goto(f"{base}/#run/{run_id}/approve")
        _until(desk, "document.getElementById('panel-approve') && !document.getElementById('panel-approve').hidden"
                     " && document.getElementById('panel-approve').innerText.length > 40", timeout=60)
        seen["review"] = desk.js("return document.getElementById('panel-approve').innerText")
        _both(desk, "run-review")
        desk.js("document.getElementById('tab-graph').click(); return 1")
        _until(desk, "document.querySelector('#panel-graph .g-node[data-node]')", timeout=60)
        seen["graph_after"] = desk.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
            .map(e => [e.dataset.node, e.dataset.state]))""")
        _both(desk, "run-graph-done", target="#tab-graph", fit=True)
        seen["export"] = _graph_export(desk, root)
        seen["errors"] = list(desk.errors)
        seen["forwarded_total"] = sshd.forwarded(ui_port)
        seen["sshd_log"] = sshd.logs()
        yield {"world": w, "sshd": sshd, "seen": seen, "root": root, "base": base,
               "ssh_home_before": ssh_home_before}
    finally:
        gate.set()
        for p in pages:
            p.close()
        w.close()
        quota_api.close()
        os.environ.pop("HASKAP_ZAI_QUOTA_ORIGIN", None)
        sshd.close()
        shutil.rmtree(sshd.root, ignore_errors=True)


# Function-scoped fixture: the module's journey with its world's environment applied to
# this test.
@pytest.fixture
def j(journey, monkeypatch):
    journey["world"].apply_env(monkeypatch)
    return journey


# Reads the plan graph dialog (page/stack.js): its nodes, error and whether it is drawn
# as a preview, takes screenshots and closes it with Escape.
# Returns: {"present": True, "nodes", "error", "status"}.
def _plan_graph(page, name: str) -> dict:
    _until(page, "document.querySelector('#plan-graph-host .g-node[data-node]')"
                 " || !document.getElementById('plan-graph-error').hidden", timeout=30)
    error = page.js("const m = document.getElementById('plan-graph-error'); return m.hidden ? '' : m.innerText")
    nodes = page.js("""return [...document.querySelectorAll('#plan-graph-host .g-node[data-node]')]
        .map(e => ({id: e.dataset.node, state: e.dataset.state, text: e.textContent}))""")
    # Drawn as a preview (page/graph.js marks its host): planned, apart from recorded activity.
    status = page.js("return !!document.querySelector('#plan-graph-host .g-host.g-preview')")
    _both(page, name)
    page.js("document.getElementById('plan-graph-title').focus(); return 1")
    page.js(
        "document.querySelector('.plan-dlg').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
        " return 1")
    return {"present": True, "nodes": nodes, "error": error, "status": status}


# Opens a workflow's graph before any run (Workflows, View graph) where the page has
# one.
# Returns: The _plan_graph result with the button id, or {"present": False, "why"}.
def _workflow_preview(page, base: str, workflows: list[str]) -> dict:
    page.goto(base + "/#workflows")
    try:
        _until(page, "document.querySelector('#thread button[id^=\"graph-\"]')", timeout=20)
    except AssertionError:
        return {"present": False, "why": "Workflows shows no View graph button"}
    which = page.js("return document.querySelector('#thread button[id^=\"graph-\"]').id")
    page.click("#" + which)
    return {**_plan_graph(page, "workflow-preview"), "at": which}


# Opens the task's proposed stack graph before Start (setup page, View plan graph) where
# the page has one.
# Returns: The _plan_graph result, or {"present": False, "why"}.
def _stack_preview(page, base: str, sid: str) -> dict:
    page.goto(f"{base}/#setup/{sid}")
    try:
        _until(page, "document.getElementById('view-plan-graph') && !document.getElementById('view-plan-graph').disabled",
               timeout=60)
    except AssertionError:
        return {"present": False, "why": "the setup page has no View plan graph"}
    _both(page, "setup-stack")
    page.click("#view-plan-graph")
    return _plan_graph(page, "setup-plan-graph")


# Exports the run graph as a PNG through the page's Export control and reads the file
# Chrome saved.
# Returns: {"present": False} without the control; otherwise saved state, file name,
#   _png_info and the drawing's size, or what a chooser dialog showed.
# Side effects: Keeps a copy of the PNG in the shots directory or root.
def _graph_export(page, root: Path) -> dict:
    if not page.js("return !!document.getElementById('graph-export')"):
        return {"present": False}
    out = root / "downloads"
    out.mkdir(exist_ok=True)
    page.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(out))
    page.click("#graph-export")
    deadline, files = time.monotonic() + 60, []
    while time.monotonic() < deadline:
        files = [f for f in out.iterdir() if f.suffix == ".png"]
        if files and not any(f.suffix == ".crdownload" for f in out.iterdir()):
            break
        time.sleep(0.3)
    if not files:
        # A page that opens a chooser first: whatever it shows.
        return {"present": True, "saved": False,
                "shown": page.js("return (document.querySelector('[role=dialog]') || {}).innerText || ''")}
    data = files[0].read_bytes()
    keep = Path(shots_dir("journey-ssh-tunnel") or root) / "ssh-graph-export-300dpi.png"
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_bytes(data)
    return {"present": True, "saved": True, "name": files[0].name, "info": _png_info(data),
            "drawn": page.js("const s = document.querySelector('#panel-graph svg'); const b = s.getBBox();"
                             " return [b.width, b.height]")}


# Adds, trusts and tests another machine (the SSH journeys' OpenSSH container) through
# the tunnel, as Settings, Execution does, and searches it for any of the run's files.
# Returns: The add, trust, test and listing answers and any work files found on the
#   host.
# Side effects: Generates a key, sets HOME and XDG_RUNTIME_DIR for the call and restores
#   them, and stops the container.
def _register_ssh_host(base: str, session: str, root: Path) -> dict:
    from tests.installation.test_exec_hosts import SSHD

    home = root / "host-home"
    (home / ".ssh").mkdir(parents=True, exist_ok=True)
    key = home / ".ssh" / "id_hx"
    import subprocess

    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    run = Path(tempfile.mkdtemp(prefix="hx", dir="/tmp"))
    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_RUNTIME_DIR")}
    os.environ["HOME"], os.environ["XDG_RUNTIME_DIR"] = str(home), str(run)
    server = SSHD(key.with_suffix(".pub").read_text().strip(), ssh_tunnel.free_port()).start()
    try:
        st, added = _http(base, "/api/hosts/add", method="POST", session=session, headers={"Origin": base},
                          body={"label": "Other machine", "host": "127.0.0.1", "port": server.port,
                                "user": "runner", "key_path": str(key)})
        assert st == 200 and added.get("ok"), added
        hid = added["host"]["id"]
        fps = [k["fingerprint"] for k in added["host"]["offered"]]
        st, trusted = _http(base, f"/api/hosts/{hid}/trust", method="POST", session=session,
                            headers={"Origin": base}, body={"fingerprints": fps})
        st, tested = _http(base, f"/api/hosts/{hid}/test", method="POST", session=session,
                           headers={"Origin": base}, body={})
        st, listing = _http(base, "/api/hosts", session=session)
        found = subprocess.run(["docker", "exec", server.name, "sh", "-c",
                                "find / -xdev -name paginate.py -o -name 'hooks.jsonl' 2>/dev/null | head"],
                               capture_output=True, text=True, check=False).stdout
        probes.close_exec_hosts()
        return {"added": added, "trusted": trusted, "tested": tested, "listing": listing,
                "work_on_host": found.split()}
    finally:
        server.stop()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(run, ignore_errors=True)


# ------------------------------------------------------------------ what it showed

# The page holds a valid owner session after the password and emailed code, and sshd's
# log shows it forwarded the requests to the UI port.
def test_the_owner_signs_in_through_the_tunnel_with_the_password_and_the_emailed_code(j):
    from harness.access import web as access_web

    s = j["seen"]
    assert access_web.authorize(s["session"]), "the page holds an owner session"
    # Every request of the page went through sshd: it opened each one to the UI.
    assert s["forwarded_after_sign_in"] > 0
    assert f"target 127.0.0.1 port {s['ui_port']}" in s["sshd_log"]
    assert "Accepted publickey for owner" in s["sshd_log"]


# Through the tunnel every protected route answers 401 locked without a session, with a
# made-up one or with loopback headers; with the session they answer, and the refused
# start started nothing.
def test_through_the_tunnel_nothing_opens_without_the_owner_session(j):
    base = j["base"]
    sshd = j["sshd"]
    before = sshd.forwarded(j["seen"]["ui_port"])
    run_id = j["seen"]["run_id"]
    refused = {}
    for path in [*PROTECTED_GET, f"/api/run/{run_id}", f"/api/run/{run_id}/graph"]:
        for name, kw in (("none", {}), ("made-up", {"session": "not-a-session"}),
                         ("loopback-says", {"headers": {"X-Forwarded-For": "127.0.0.1",
                                                        "Host": "127.0.0.1"}})):
            st, body = _http(base, path, **kw)
            refused[(path, name)] = (st, body.get("locked"))
    for path, body in PROTECTED_POST:
        st, out = _http(base, path, method="POST", body=body, headers={"Origin": base})
        refused[(path, "post")] = (st, out.get("locked"))
    wrong = {k: v for k, v in refused.items() if v != (401, True)}
    assert wrong == {}, wrong
    assert sshd.forwarded(j["seen"]["ui_port"]) > before, "the requests went through the tunnel"
    # The same requests with the owner's session are answered.
    for path in PROTECTED_GET[:3]:
        assert _http(base, path, session=j["seen"]["session"])[0] == 200, path
    # Nothing was started by the refused POST /api/run.
    assert sorted(j["world"].state.started) == [run_id]


# A fresh browser through the tunnel sees only the sign-in screen, with the app inert,
# no graph drawn and /api/runs refused.
def test_a_browser_without_a_session_sees_only_the_sign_in_screen(j, tmp_path):
    base = j["base"]
    page = Page(tmp_path / "fresh", *SIZES["phone"])
    try:
        page.goto(base + f"/#run/{j['seen']['run_id']}/graph")
        _until(page, "document.getElementById('signin-email')")
        shot(page, "ssh-sign-in-phone.png")
        app = page.js("return document.querySelector('.app').inert")
        drawn = page.js("return document.querySelectorAll('.g-node').length")
        st = page.js("const r = await fetch('/api/runs'); return r.status")
        assert app is True and drawn == 0 and st == 401
        assert page.errors == [], page.errors
    finally:
        page.close()


# Agent profiles, the GLM Coding Plan usage card and Workflows open through the tunnel;
# opening usage reads no quota, Refresh reads it once, and no model is asked.
def test_profiles_usage_and_workflows_open_through_the_tunnel(j):
    s = j["seen"]
    assert s["profile_rows"] >= 5, s["profile_rows"]
    ids = {u["id"] for u in s["usage"]}
    assert "usage-glm-coding" in ids, ids
    # Opening the card read nothing; its Refresh read Z.ai's quota once, and asked no model.
    assert s["quota_reads_on_open"] == 0
    if s.get("usage_refreshed"):
        assert len(s["quota_reads"]) == 1 and s["quota_reads"][0]["key_ok"], s["quota_reads"]
        assert s["quota_foreign"] == []
        text = next(u["text"] for u in s["usage"] if u["id"] == "usage-glm-coding")
        assert "% used" in text, text
    assert s["model_requests_by_usage"] == 0
    assert len(s["workflows"]) >= 2, s["workflows"]
    assert not s["errors"], s["errors"]


# The workflow and stacked plan previews, where present, draw planned nodes as a preview
# with the assigned models and ask no model.
def test_workflow_and_stacked_plan_previews_open_through_the_tunnel_and_ask_no_model(j):
    s = j["seen"]
    t, st = s["workflow_preview"], s["stack_preview"]
    # Both controls are part of the UI: a rename of the Workflows "View graph" button or the
    # setup page's "View plan graph" must fail here, not skip the check silently.
    assert t["present"], t.get("why")
    assert st["present"], st.get("why")
    for p in (t, st):
        assert not p["error"], p["error"]
        assert p["nodes"], p
        # Planned only: nothing has run.
        assert {n["state"] for n in p["nodes"]} <= {"planned", "not_needed", "conditional", ""}, p["nodes"]
        assert p["status"] is True, "drawn as a preview"
    if st["present"]:
        # The stacked plan names the agents' assigned models.
        assert any("GLM" in n["text"] or "Claude" in n["text"] or "GPT" in n["text"] for n in st["nodes"]), st["nodes"]
    assert s["model_requests_by_preview"] == 0 and s["model_requests_by_stack_preview"] == 0


# Activity and the Graph show the run working while held, and the Approve tab and the
# Graph show it finished.
def test_the_run_is_followed_in_activity_review_and_graph_through_the_tunnel(j):
    s = j["seen"]
    assert "working" in s["graph_during"].values(), s["graph_during"]
    assert s["activity_during"].strip()
    assert "working" not in s["graph_after"].values(), s["graph_after"]
    assert s["review"].strip()


# Losing the tunnel twice leaves the run going in the same process, the resent start
# returns the same run as a duplicate, and the builder's command ran exactly once.
def test_losing_the_tunnel_mid_run_neither_stops_restarts_nor_repeats_anything(j):
    s, w = j["seen"], j["world"]
    run_dir = s["run_dir"]
    # The tunnel really went, both ways, and the page said so and came back by itself.
    assert s["unreachable_when_closed"]
    assert s["ssh_exit_when_server_went"] not in (None, 0)
    assert s["hash_after_reconnect"] == f"#run/{s['run_id']}/activity" or \
        s["hash_after_reconnect"].startswith(f"#run/{s['run_id']}")
    # The run went on in the same process the whole time.
    assert s["alive_when_closed"] and s["alive_after_reconnects"]
    assert s["pid_at_end"] == s["pid"]
    # Nothing started again: one run, one start, and the resent start is that run.
    assert s["started_while_held"] == [s["run_id"]] and sorted(w.state.started) == [s["run_id"]]
    assert [p.name for p in Path(w.state.runs_root).iterdir() if p.name.startswith("run-")] == [s["run_id"]]
    starts = [e for e in w.records(run_dir) if e.get("event") == "run_start"]
    assert len(starts) == 1, starts
    st, again = s["resent"]
    assert st == 200 and again.get("run_id") == s["run_id"] and again.get("duplicate") is True
    # The builder's command ran once: before the tunnel went, and never again.
    assert s["commands_before"] >= 1 and s["commands_during"] == s["commands_before"]
    ran = _commands(run_dir)
    assert len([h for h in ran if h.get("role") == "builder"]) == 1, ran
    assert [c for c in s["builder_terminals"] if MARK in c] == [COMMAND]
    # And the run finished its whole pipeline.
    from harness.ui import reader

    assert not reader.live_view(run_dir)["running"]
    assert w.events(run_dir, "build"), "the build was recorded"


# The registered SSH host can run declared measurements: it is listed with runs_here true,
# but this ordinary run's agents and files all worked under this world on the execution computer.
def test_runs_execute_on_the_execution_computer_not_on_a_registered_ssh_host(j):
    h = j["seen"]["ssh_host"]
    assert h["tested"]["host"]["state"] in ("ready", "missing"), h["tested"]
    hosts = h["listing"]["hosts"]
    assert [x["kind"] for x in hosts] == ["local", "ssh"]
    assert next(x for x in hosts if x["kind"] == "ssh")["runs_here"] is True
    # The run's work is on this computer, none of it on the SSH host.
    assert h["work_on_host"] == []
    hooks = [json.loads(x) for x in (j["seen"]["run_dir"] / "hooks.jsonl").read_text().splitlines() if x.strip()]
    dirs = {x.get("working_dir") for x in hooks if x.get("working_dir")}
    # Every agent worked in a working copy on this computer's disk (under this world).
    assert dirs and all(Path(d).is_relative_to(j["root"]) for d in dirs), dirs


# The exported graph PNG has a 300 DPI pHYs chunk and at least 2.5 times the drawing's
# CSS size.
def test_the_graph_export_through_the_tunnel_is_a_300_dpi_png_of_the_whole_graph(j):
    e = j["seen"]["export"]
    # The Export PNG control (graph.js graph-export) ships with the run graph: a rename must
    # fail here, not skip the check silently.
    assert e["present"], "the finished run's graph has no Export PNG control (graph-export)"
    assert e["saved"], e
    info = e["info"]
    assert info["unit"] == 1 and info["ppm"] == (11811, 11811), info     # 300 DPI = 11811 px/m
    w, h = e["drawn"]
    # The whole graph, at 300 DPI: many more pixels than the drawing's CSS size.
    assert info["width"] >= 2.5 * w and info["height"] >= 2.5 * h, (info, e["drawn"])


# ~/.ssh is unchanged and the ssh command used -F /dev/null and IdentityAgent=none.
def test_the_real_ssh_configuration_is_untouched(j):
    assert _ssh_dir_state() == j["ssh_home_before"]
    assert "-F /dev/null" in j["seen"]["command"] and "IdentityAgent=none" in j["seen"]["command"]

