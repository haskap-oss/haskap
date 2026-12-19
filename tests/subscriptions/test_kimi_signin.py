# tests/subscriptions/test_kimi_signin.py
# Purpose: Checks Continue with Kimi: Haskap's own Kimi Code CLI server (started,
#   checked, reused, restarted and stopped by Haskap) and the device-code sign-in run
#   through it, from the page's endpoints to the CLI and Kimi's stand-in authorization
#   host.
# Used by: pytest (scripts/run_tests.py collects it).
# Real processes: the stand-in CLI (tests/support/kimi_cli_standin.py) runs in the
# sandbox Haskap gives the pinned one, and signs in to the stand-in account
# (tests/support/kimi_world.py). Nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from harness.runtime import run_control
from harness.subscription import kimi_server as ks
from harness.subscription import kimi_signin as si
from tests.security.test_boundaries import needs_sandbox

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once


# Polls the sign-in attempt every 100 ms until it reaches status.
# Returns: The attempt view.
# Errors: AssertionError when it leaves pending for another status or timeout passes.
def _poll_until(attempt: str, status: str, timeout: float = 20) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = si.poll(attempt)
        if v["status"] == status:
            return v
        assert v["status"] == "pending", v
        time.sleep(0.1)
    raise AssertionError(f"not {status}")


# --------------------------------------------------------------- the process

# Checks that the server starts on demand under bwrap with the home hidden and private
# data folders, a 0600 token never shown, its schema and version checked, reuse on a
# second ensure, and a new token on restart that the old one cannot use.
def test_the_server_starts_on_demand_in_its_own_sandbox_with_a_fresh_token(kimi):
    assert ks.running() is None
    rec = ks.ensure()
    assert rec["standin"] and rec["cli_version"] == "2.1.1"
    assert rec["port"] in ks.listening_ports(rec["pid"])
    if sys.platform == "win32":
        # Windows: Haskap's launcher starts it in an AppContainer of its own, from a plan that
        # grants nothing of the person's home (harness.runtime.windows_jail).
        from harness.runtime import windows_jail, windows_process

        cmd = windows_process.argv(rec["pid"])
        assert Path(cmd[2]).name == "windows_launch.py", cmd
        plan = json.loads(Path(cmd[3]).read_text(encoding="utf-8"))
        assert "--dangerous-bypass-auth" not in plan["argv"] and "--host" not in plan["argv"]
        home = os.path.normcase(os.path.realpath(Path.home()))
        assert not any(a in ("read", "write") and os.path.normcase(g) == home
                       for g, a in plan["grants"]), "the person's home is not given to it"
        assert not plan["capabilities"]
        assert Path(cmd[3]).parent.parent == windows_jail.scratch_root()
    else:
        cmd = Path(f"/proc/{rec['pid']}/cmdline").read_bytes().split(b"\0")
        assert Path(cmd[0].decode()).name == "bwrap" and b"--die-with-parent" in cmd
        assert b"--dangerous-bypass-auth" not in cmd and b"--host" not in cmd
        # (By content: the credential folders the view hides, /etc/ssl/private
        # among them, are tmpfs mounts too: harness.runtime.host_view.)
        tmpfs = {cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a == b"--tmpfs"}
        assert str(Path.home()).encode() in tmpfs, "the person's home is an empty directory there"
    # Its data is Haskap's, private, and one of the sandbox's secret paths.
    from harness.paths import kimi_code_home
    from harness.runtime import sandbox

    assert kimi_code_home() in sandbox.secret_paths()
    for p in (kimi_code_home(), ks.cli_home()):
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert stat.S_IMODE(p.stat().st_mode) == 0o700
    tok = ks.token()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE((ks.cli_home() / "server.token").stat().st_mode) == 0o600
    # The schema and version were checked before anything else was asked.
    d = ks.describe()
    assert d["running"] and d["checked"]["server_version"] == "2.1.1"
    assert tok not in json.dumps(d)
    # A second ensure reuses it.
    assert ks.ensure()["pid"] == rec["pid"]

    # A restart gets a new token: the earlier one stops working.
    ks.stop()
    assert ks.running() is None
    rec2 = ks.ensure()
    assert rec2["pid"] != rec["pid"] and ks.token() != tok
    # (Asked the way Haskap asks it: on Windows only its relay's socket reaches it.)
    conn = ks._connection(rec2["port"], 5)
    try:
        conn.request("GET", "/api/v1/meta", headers={"Authorization": f"Bearer {tok}"})
        assert conn.getresponse().status == 401
    finally:
        conn.close()


# Checks that a killed server is started again on the next request, and that a record
# whose pid now belongs to another process is not trusted.
def test_a_crashed_server_is_started_again_and_an_old_record_is_not_trusted(kimi):
    rec = ks.ensure()
    server = run_control.Identity(int(rec["pid"]), str(rec["start_time"]), run_control.boot_id())
    assert run_control.send(server, SIGKILL), "the recorded server itself is killed"

    deadline = time.monotonic() + 5
    while ks.running() is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ks.running() is None
    # A request finds it gone and starts it again.
    assert ks.request("GET", "/api/v1/auth")["managed_provider"] is None
    rec2 = ks.running()
    assert rec2 is not None and rec2["pid"] != rec["pid"]

    # A record whose pid now belongs to another process is not that server.
    fake = dict(rec2, start_time="1")
    from harness.paths import kimi_code_runtime_path

    kimi_code_runtime_path().write_text(json.dumps(fake), encoding="utf-8")
    assert ks.running() is None
    ks._kill(fake)
    assert ks._start_time(rec2["pid"]) == rec2["start_time"], "a record's wrong process was signalled"
    ks._kill(rec2)
    assert ks._state_of(rec2["pid"]) in ("", "Z")


# Checks that six concurrent ensure calls share one server and stop leaves none.
def test_one_server_for_concurrent_callers_and_none_left_after_stop(kimi):
    out: list = []
    threads = [threading.Thread(target=lambda: out.append(ks.ensure()["pid"])) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == 1
    pid = out[0]
    assert ks.stop() and not ks.stop()
    assert ks._state_of(pid) in ("", "Z")


# Checks that a pending sign-in keeps the idle server running and that it stops once the
# sign-in is cancelled.
def test_the_server_stops_when_idle_and_not_while_a_sign_in_waits(kimi, monkeypatch):
    monkeypatch.setattr(ks, "IDLE_SECONDS", 0.4)
    ks._idle_thread.clear()
    a = si.start("global")
    time.sleep(1.2)
    assert ks.running() is not None, "a pending sign-in holds it"
    si.cancel()
    deadline = time.monotonic() + 5
    while ks.running() is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ks.running() is None
    assert si.poll(a["id"])["status"] == "cancelled"


# Checks that a call to a port held by another program fails as unverified_server and
# sends it nothing, least of all the token.
def test_the_token_goes_only_to_the_process_haskap_started(kimi):
    rec = ks.ensure()
    got: list = []
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)

        # Accepts one connection and keeps whatever the client sent.
        def accept():
            c, _ = s.accept()
            c.settimeout(2)
            try:
                got.append(c.recv(4096))
            except OSError:
                got.append(b"")
            c.close()

        if sys.platform == "win32":
            # Windows: the server is reached only through its relay's socket, in a folder of
            # this user's and the server's sandbox's alone (kimi_server._connection): a port
            # named in the record is never dialled, and Haskap's own server answers.
            assert ks._call(dict(rec, port=s.getsockname()[1]), "GET", "/api/v1/meta")
            s.settimeout(1)
            with pytest.raises(OSError):
                s.accept()
            return
        t = threading.Thread(target=accept)
        t.start()
        with pytest.raises(ks.ServerError) as err:
            ks._call(dict(rec, port=s.getsockname()[1]), "GET", "/api/v1/meta")
        t.join()
    assert err.value.code == "unverified_server"
    assert got == [b""], "nothing at all was sent to it, least of all the token"


# Checks that a schema difference or another version is refused as incompatible with the
# install command, naming the difference, and starts no sign-in.
def test_an_incompatible_server_is_refused_with_what_to_do(kimi):
    (kimi.switches / "schema-drift").write_text("1", encoding="utf-8")
    with pytest.raises(ks.ServerError) as err:
        ks.ensure()
    assert err.value.code == "incompatible"
    assert str(err.value) == "Haskap needs Kimi Code CLI 2.1.1. Run ./setup.sh install kimi-code on this computer."
    assert err.value.detail == ["GET /api/v1/oauth/login answers in another shape than 2.1.1's"]
    ks.stop()
    (kimi.switches / "schema-drift").unlink()
    (kimi.switches / "version").write_text("2.2.0", encoding="utf-8")
    with pytest.raises(ks.ServerError) as err:
        si.start("global")
    assert err.value.code == "incompatible"
    # A difference found is the version: the one reported and the one pinned are named.
    assert any("'2.2.0'" in d and "2.1.1" in d for d in err.value.detail), err.value.detail
    assert si.view() == {"status": "none"}, "no sign-in was started"


# Checks the pinned 2.1.1 contract's operations and sign-in status schema, and that a
# missing operation is reported.
def test_the_pinned_contract_is_what_2_1_1_serves():
    c = ks.contract()
    assert c["version"] == "2.1.1" and c["openapi"] == "3.0.3" and c["served_paths"] == 105
    ops = set(c["operations"])
    assert {"POST /api/v1/oauth/login", "GET /api/v1/oauth/login", "DELETE /api/v1/oauth/login",
            "POST /api/v1/oauth/logout", "GET /api/v1/oauth/usage", "GET /api/v1/oauth/userinfo",
            "GET /api/v1/meta", "GET /api/v1/auth", "POST /api/v1/shutdown"} <= ops
    pending = c["operations"]["GET /api/v1/oauth/login"]["responses"]["200"]["content"][
        "application/json"]["schema"]["properties"]["data"]["anyOf"][0]
    assert pending["properties"]["status"]["enum"] == ["pending", "authenticated", "denied",
                                                       "expired", "cancelled"]
    assert {"verification_uri", "verification_uri_complete", "user_code", "expires_in",
            "interval"} <= set(pending["required"])
    assert ks.compare({"server_version": "2.1.1"}, {"info": {"version": "2.1.1"}, "paths": {}})[0] \
        == "DELETE /api/v1/oauth/login is not served"


# Checks that without the CLI the sign-in refuses as not_installed with the install
# command.
def test_without_the_cli_nothing_starts_and_the_card_says_what_to_do(kimi, monkeypatch):
    monkeypatch.delenv(ks.STANDIN_ENV)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(kimi.switches / "no-toolchains"))
    with pytest.raises(ks.ServerError) as err:
        si.start("global")
    assert err.value.code == "not_installed"
    assert str(err.value) == "Haskap needs Kimi Code CLI 2.1.1 on this computer. Run ./setup.sh install kimi-code."
    assert ks.describe()["installed"] is False


# Checks that a local-only process refuses a real OAuth host, that the CLI's environment
# turns off telemetry and updates, sends traffic to a dead proxy and carries no API key,
# and that a stand-in path is refused outside local-only mode.
def test_a_local_only_process_starts_the_real_cli_only_against_stand_ins(kimi, monkeypatch):
    monkeypatch.delenv(ks.STANDIN_ENV)
    monkeypatch.setenv("KIMI_CODE_OAUTH_HOST", "https://auth.kimi.ai")
    with pytest.raises(ks.ServerError) as err:
        ks._refuse_outside_standins()
    assert err.value.code == "refused" and "KIMI_CODE_OAUTH_HOST" in str(err.value)
    env = ks._env(Path("/tmp"))
    assert env["KIMI_DISABLE_TELEMETRY"] == "1" and env["KIMI_CODE_NO_AUTO_UPDATE"] == "1"
    if sys.platform == "win32":
        # Windows: the sandbox reaches no loopback of this PC, so its one way out is a gate
        # that connects the stand-in's name alone, to the stand-in (kimi_server._windows_way).
        from harness.subscription import claude_code as cc

        assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{cc.STANDIN_PORT}"
        assert [w.hosts for w in ks._WAY.values()] == [frozenset({ks.STANDIN_HOST})]
        assert ks.STANDIN_HOST in env["KIMI_CODE_BASE_URL"]
    else:
        assert env["HTTPS_PROXY"] == "http://127.0.0.1:9"
        assert env["NO_PROXY"] == "127.0.0.1,localhost"
    assert not any(k.endswith("_API_KEY") for k in env)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "")
    monkeypatch.setenv(ks.STANDIN_ENV, "/tmp/x.py")
    with pytest.raises(ks.ServerError):
        ks.installed()


# Checks that prepare_home rewrites the CLI's config to Haskap's single WebSearch hook
# and MCP-only tools, removes agents, skills, plugins and instructions, is stable, and
# writes a compaction setting only when asked.
def test_the_cli_home_is_prepared_with_haskaps_tool_policy_at_every_start(kimi):
    import tomllib

    cli = ks.cli_home()
    cli.mkdir(parents=True, exist_ok=True)
    (cli / "config.toml").write_text('default_model = "kimi-code/k3"\nextra_agent_dirs = ["/x"]\n\n'
                                     '[tools]\nenabled = ["Bash"]\n\n[[hooks]]\nevent = "x"\n\n'
                                     '[providers."managed:kimi-code"]\nbase_url = "u"\n', encoding="utf-8")
    for name in ("agents", "skills", "plugins"):
        (cli / name).mkdir(exist_ok=True)
        (cli / name / "x.md").write_text("x", encoding="utf-8")
    (cli / "mcp.json").write_text("{}", encoding="utf-8")
    (cli / "AGENTS.md").write_text("be someone else", encoding="utf-8")
    ks.prepare_home()
    cfg = tomllib.loads((cli / "config.toml").read_text(encoding="utf-8"))
    # Haskap's one hook, which asks before each WebSearch.
    assert [h["matcher"] for h in cfg.pop("hooks")] == ["^WebSearch$"]
    # No compaction setting of Haskap's unless a session's context
    # strategy asks for one (harness.runtime.context_strategy), and then only
    # the documented reserve, written for that session.
    assert cfg == {"telemetry": False, "default_model": "kimi-code/k3",
                   "providers": {"managed:kimi-code": {"base_url": "u"}},
                   "tools": {"enabled": ["mcp__haskap__*"]}}
    assert not any((cli / n).exists() for n in ("agents", "skills", "plugins", "mcp.json", "AGENTS.md"))
    first = (cli / "config.toml").read_text(encoding="utf-8")
    ks.prepare_home()
    assert (cli / "config.toml").read_text(encoding="utf-8") == first
    ks.prepare_home(compaction={"reserved_context_size": "131072", "compaction_trigger_ratio": 1})
    assert tomllib.loads((cli / "config.toml").read_text(encoding="utf-8"))["loop_control"] == {
        "reserved_context_size": 131072}, "the documented setting only"
    ks.prepare_home()
    assert (cli / "config.toml").read_text(encoding="utf-8") == first


# --------------------------------------------------------------- the sign-in

# Checks the device-code sign-in from pending to signed in: the code on Kimi's page, the
# account, region and models recorded, and the CLI's credential never copied into
# Haskap's records.
def test_continue_with_kimi_from_pending_to_signed_in(kimi):
    a = si.start("global")
    assert a["status"] == "pending" and not a["joined"]
    assert a["verification_uri_complete"] == f"{kimi.world.base}/device?user_code={a['user_code']}"
    assert a["expires_at"] > time.time() + 800 and a["interval"] == 1
    assert si.poll(a["id"])["status"] == "pending"
    assert si.public() == {"connected": False, "auth_state": "not_connected"}
    # Kimi's page shows the same code.
    page = urllib.request.urlopen(a["verification_uri_complete"], timeout=5).read().decode()
    assert a["user_code"] in page and "Continue with Google (simulated)" in page
    kimi.world.approve(a["user_code"])
    v = _poll_until(a["id"], "authenticated")
    assert v["account"]["nickname"] == "moonwalker" and v["message"] == "Signed in."
    pub = si.public()
    # The region as Kimi's account answer writes it (/me: "REGION_OVERSEA"),
    # read as the international service.
    assert (pub["connected"], pub["auth_state"], pub["level"], pub["region"]) == (
        True, "connected", "Plus", "REGION_OVERSEA")
    from harness.providers import kimi_usage

    assert kimi_usage._region_word(pub["region"]) == "global"
    assert pub["models"] == ["k3", "kimi-for-coding"], "the CLI's list for the account"
    assert "verified" not in pub, "signed in is not the same as a model answering"
    rec = si.account()
    assert set(rec) >= {"account", "nickname", "connected_at"} and "u-standin-1" not in json.dumps(rec)
    assert si.via() == "signin" and si.status()["state"] == "authenticated"
    # The CLI keeps the credential; Haskap never read it into its own records.
    creds = list((ks.cli_home() / "credentials").glob("*.json"))
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert len(creds) == 1 and stat.S_IMODE(creds[0].stat().st_mode) == 0o600
    token = json.loads(creds[0].read_text(encoding="utf-8"))["access_token"]
    for f in (si._account_path(),):
        assert token not in f.read_text(encoding="utf-8")


# Checks that a second Continue joins the pending sign-in with one device authorization.
def test_a_second_continue_joins_the_waiting_sign_in(kimi):
    a = si.start("global")
    b = si.start("global")
    assert b["joined"] and b["user_code"] == a["user_code"] and b["id"] == a["id"]
    flows = [s for s in kimi.world.seen if s["path"] == "/api/oauth/device_authorization"]
    assert len(flows) == 1, "one device authorization, not two"
    kimi.world.approve(a["user_code"])
    assert _poll_until(a["id"], "authenticated")["status"] == "authenticated"


# Checks that a denied, expired or cancelled sign-in connects nothing and a new try
# starts afresh.
@pytest.mark.parametrize("outcome", ["denied", "expired", "cancelled"])
def test_a_sign_in_that_does_not_complete_connects_nothing(kimi, outcome):
    if outcome == "expired":
        kimi.world.expires_in = 1
    a = si.start("global")
    if outcome == "denied":
        assert kimi.world.deny(a["user_code"])
    elif outcome == "cancelled":
        v = si.cancel()
        assert v["status"] == "cancelled" and v["message"] == "Sign-in cancelled."
    v = _poll_until(a["id"], outcome, timeout=30)
    assert v["message"] == si.MESSAGES[outcome]
    assert si.account() is None and si.via() == ""
    assert not list((ks.cli_home() / "credentials").glob("*.json")) if (
        ks.cli_home() / "credentials").exists() else True
    # Another try starts afresh.
    b = si.start("global")
    assert b["status"] == "pending" and b["user_code"] != a["user_code"]
    si.cancel()


# Checks that killing the CLI fails the sign-in it held with a plain message.
def test_a_stopped_cli_ends_the_sign_in_it_held(kimi):
    a = si.start("global")
    ks._kill(ks.running())
    v = si.poll(a["id"])
    assert v["status"] == "failed" and "stopped before the sign-in finished" in v["message"]


# Checks that Disconnect signs the CLI out, and that a sign-in ended by Kimi is noticed
# as expired, not replaced by a key.
def test_disconnect_signs_the_cli_out_and_kimi_ending_the_sign_in_is_noticed(kimi):
    kimi.sign_in()
    out = si.disconnect()
    assert out["removed"] and out["account"] == {"connected": False, "auth_state": "not_connected"}
    assert not list((ks.cli_home() / "credentials").glob("*.json"))
    assert si.via() == ""

    kimi.sign_in()
    kimi.world.revoke_all()
    # The CLI notices on its next use of the sign-in.
    si.status()
    from harness.providers import kimi_usage

    with pytest.raises(kimi_usage.UsageError):
        kimi_usage.refresh()
    assert si.status()["state"] == "unauthenticated"
    assert si.account()["state"] == "expired" and si.public()["auth_state"] == "expired"
    assert si.via() == "signin", "an ended sign-in is not silently replaced by a key"


# Checks the kimi-code route's state signed in, expired and without the CLI, and that
# the sign-in can still be removed without the CLI.
def test_the_kimi_route_is_usable_for_runs_only_with_the_cli(kimi, monkeypatch):
    from harness.providers import accounts

    assert accounts.routes()["kimi-code"].state == "not_connected"
    kimi.sign_in()
    r = accounts.routes()["kimi-code"]
    assert (r.connected, r.state, r.usable) == (True, "ready", True)
    assert r.offered == frozenset({"k3", "kimi-for-coding"})
    si.update_account(state="expired")
    r = accounts.routes()["kimi-code"]
    assert (r.state, r.usable) == ("expired", False) and "Continue with Kimi again" in r.reason
    si.update_account(state="connected")
    ks.stop()
    monkeypatch.delenv(ks.STANDIN_ENV)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(kimi.switches / "none"))
    r = accounts.routes()["kimi-code"]
    assert (r.state, r.usable) == ("not_installed", False) and "./setup.sh install kimi-code" in r.reason
    assert si.run_refusal().startswith("Kimi sign-in needs Kimi Code CLI 2.1.1")
    # Without the CLI the sign-in can still be removed.
    out = si.disconnect()
    assert out["removed"] and si.account() is None
    assert not (ks.cli_home() / "credentials").exists()


# --------------------------------------------------------------- through the page's server

# Calls the page server's API through tests/providers/test_provider_keys._call.
def _call(journey, method, path, body=None, headers=None):
    from tests.providers.test_provider_keys import _call as call

    return call(journey, method, path, body, headers=headers)


# Checks the sign-in endpoints as used from another device through a gateway: start,
# join, poll, models, disconnect, with no token in any answer or the UI log.
def test_the_page_signs_in_from_another_device_with_nothing_secret_in_its_answers(journey, kimi):
    remote = {"X-Forwarded-For": "192.168.1.20", "X-Forwarded-Proto": "https"}
    status, r = _call(journey, "POST", "/api/providers/kimi-code/signin/start",
                      {"region": "global"}, headers=remote)
    assert status == 200 and r["ok"] and r["status"] == "pending", r
    assert set(r) >= {"id", "user_code", "verification_uri_complete", "expires_at", "signin"}
    status, again = _call(journey, "POST", "/api/providers/kimi-code/signin/start",
                          {"region": "global"}, headers=remote)
    assert again["joined"] and again["user_code"] == r["user_code"]
    status, p = _call(journey, "GET", "/api/providers/kimi-code/signin/attempt/" + r["id"],
                      headers=remote)
    assert p["status"] == "pending"
    status, listing = _call(journey, "GET", "/api/providers")
    kc = next(x for x in listing["providers"] if x["id"] == "kimi-code")
    assert kc["signin"]["attempt"]["user_code"] == r["user_code"], "a reload sees the code"

    kimi.world.approve(r["user_code"])
    deadline = time.monotonic() + 20
    while p["status"] == "pending" and time.monotonic() < deadline:
        time.sleep(0.1)
        status, p = _call(journey, "GET", "/api/providers/kimi-code/signin/attempt/" + r["id"],
                          headers=remote)
    assert p["status"] == "authenticated" and p["signin"]["nickname"] == "moonwalker"
    status, wrong = _call(journey, "GET", "/api/providers/kimi-code/signin/attempt/nope")
    assert wrong["status"] == "unknown"
    status, m = _call(journey, "POST", "/api/providers/kimi-code/signin/models")
    assert m["ok"] and m["models"] == ["k3", "kimi-for-coding"]
    status, d = _call(journey, "POST", "/api/providers/kimi-code/signin/disconnect", headers=remote)
    assert d["ok"] and d["removed"] and not d["signin"]["connected"]

    # Nothing the server answered, logged or kept outside the CLI's home
    # carries a token.
    secrets_ = {ks.token()}
    for f in (ks.cli_home() / "credentials").glob("*.json"):
        secrets_ |= {v for k, v in json.loads(f.read_text(encoding="utf-8")).items() if k.endswith("token") and v}
    text = json.dumps([r, again, p, listing, m, d])
    log = (Path(journey["tmp"]) / "ui.log")
    for sec in secrets_:
        assert sec not in text
        assert not log.exists() or sec not in log.read_text(encoding="utf-8")


# Checks that the start endpoint reports an incompatible CLI and a bad region.
def test_the_page_says_why_a_sign_in_cannot_start(journey, kimi):
    (kimi.switches / "version").write_text("2.2.0", encoding="utf-8")
    status, r = _call(journey, "POST", "/api/providers/kimi-code/signin/start", {"region": "global"})
    assert status == 200 and not r["ok"] and r["code"] == "incompatible"
    assert r["error"] == "Haskap needs Kimi Code CLI 2.1.1. Run ./setup.sh install kimi-code on this computer."
    assert r["detail"] and r["signin"]["attempt"] is None
    status, r = _call(journey, "POST", "/api/providers/kimi-code/signin/start", {"region": "mars"})
    assert not r["ok"] and r["code"] == "bad_region"


# Checks with the real sandbox-check command that the Kimi Code home, holding a
# credential and a server token, is hidden from an agent's sandbox.
@needs_sandbox
def test_an_agents_sandbox_cannot_reach_the_kimi_sign_in(tmp_path):
    import re
    import shutil
    import subprocess
    import sys
    import uuid

    from tests.security.test_boundaries import ROOT
    from tests.support import testroot

    probe = ROOT / ".pytest_cache" / f"haskap-kimi-boundary-test-{uuid.uuid4().hex[:12]}"
    probe.mkdir(parents=True)
    testroot.own_external(probe)
    home = probe / "state" / "haskap" / "kimi-code"
    cred = home / "cli" / "credentials" / "kimi-code.json"
    cred.parent.mkdir(parents=True)
    cred.write_text(json.dumps({"access_token": "standin-access-boundary"}), encoding="utf-8")
    (home / "cli" / "server.token").write_text("t" * 43, encoding="utf-8")
    try:
        env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "HASKAP_LAYOUT": "xdg",
               "XDG_STATE_HOME": str(probe / "state")}
        out = subprocess.run([sys.executable, "-m", "harness.cli", "sandbox-check"], cwd=ROOT,
                             env=env, capture_output=True, text=True, timeout=120, check=False)
        assert out.returncode == 0, out.stdout + out.stderr
        assert re.search(rf"^\s*hidden\s+{re.escape(str(home))}\s*$", out.stdout, re.MULTILINE), out.stdout
        assert "REACHABLE" not in out.stdout and "standin-access-boundary" not in out.stdout
    finally:
        shutil.rmtree(probe, ignore_errors=True)
