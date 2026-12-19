# tests/entries/test_inbound.py
# Purpose: Checks the servers an entry runs for the person's own services to call into
#   (manifest network.inbound, harness.entries.inbound: Hermes Agent's webhook platforms):
#   only connected accounts' are listened for, at the port the account names (upstream's
#   default otherwise) and on loopback unless its host variable names an address; and, in the
#   real jail through the broker, a request to that port on this computer reaches the server
#   inside the jail (on the jail's own loopback; on Windows, whose jail's ports are the PC's, at
#   a port of its own there, given by the account's variables) through the bridge, recorded; a
#   port it does not declare, or an entry without inbound servers, is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

from harness.entries import inbound, registry


def test_only_connected_accounts_webhooks_are_listened_for(monkeypatch):
    from harness.entries import accounts

    m = registry.get("hermes-agent").manifest
    assert {i.account: i.port for i in m.network.inbound} == {
        "hermes-bluebubbles": 8645, "hermes-line": 8646, "hermes-teams": 3978,
        "hermes-whatsapp-cloud": 8090, "hermes-sms": 8080, "hermes-a2a": 9900}
    monkeypatch.setattr(accounts, "connected", lambda a: False)
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    assert inbound.listeners(m) == []
    on = {"hermes-bluebubbles", "hermes-line", "hermes-teams"}
    monkeypatch.setattr(accounts, "connected", lambda a: a in on)
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "LINE_PORT": "18646", "LINE_HOST": "0.0.0.0", "TEAMS_HOST": "teams.example.org",
        "BLUEBUBBLES_WEBHOOK_PORT": "80"})
    assert inbound.listeners(m) == [("127.0.0.1", 8645, "hermes-bluebubbles"),
                                    ("0.0.0.0", 18646, "hermes-line"),
                                    ("127.0.0.1", 3978, "hermes-teams")]


def test_where_webhooks_cannot_be_carried_in_it_says_so_for_each_connected_account(
        monkeypatch):
    from harness.entries import accounts

    m = registry.get("hermes-agent").manifest
    monkeypatch.setattr(accounts, "connected", lambda a: a in {"hermes-line", "hermes-sms"})
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    # Linux and Windows on this computer carry them: nothing to say.
    assert inbound.unavailable(m, "linux", False) == []
    assert inbound.unavailable(m, "win32", False) == []
    mac = inbound.unavailable(m, "darwin", False)
    assert len(mac) == 2 and all("not carried in on a Mac" in w and "loosen" in w for w in mac)
    assert "hermes-line" in mac[0] and "hermes-sms" in mac[1] and "run it on Linux" in mac[0]
    # A jail on a machine (the Mac's Linux VM too): not carried either.
    assert all("on a machine" in w for w in inbound.unavailable(m, "linux", True))
    # No account connected, or an entry with no inbound servers: nothing to say.
    monkeypatch.setattr(accounts, "connected", lambda a: False)
    assert inbound.unavailable(m, "darwin", False) == []
    assert inbound.unavailable(registry.get("gitleaks").manifest, "darwin", False) == []


def test_a_manifest_names_unprivileged_ports_by_their_variables():
    from pydantic import ValidationError

    from harness.entries.manifest import InboundPort

    assert InboundPort(account="x", port_env="X_PORT", port=8000).host_env == "X_HOST"
    for bad in ({"port_env": "X_PORT", "port": 80}, {"port_env": "x_port", "port": 8000},
                {"port_env": "X_HOSTNAME", "port": 8000}):
        with pytest.raises(ValidationError):
            InboundPort(account="x", **bad)


# On Windows each connected account's server listens at a free port of its own on the jail's
# loopback (the PC's), told by its port and host variables, an account sharing another's port
# with it; Haskap still listens at the account's own. Elsewhere each listens at its own.
def test_on_windows_each_webhook_server_listens_at_a_port_of_its_own(monkeypatch):
    from harness.entries import accounts

    m = registry.get("hermes-agent").manifest
    on = {"hermes-bluebubbles", "hermes-line", "hermes-sms"}
    monkeypatch.setattr(accounts, "connected", lambda a: a in on)
    monkeypatch.setattr(accounts, "env_for", lambda m: {"LINE_PORT": "8645",
                                                        "LINE_HOST": "0.0.0.0"})
    listen = inbound.listeners(m)
    assert [p for _h, p, _a in listen] == [8645, 8080]
    assert inbound.inside(m, listen, "linux") == ({8645: 8645, 8080: 8080}, {})
    ports, env = inbound.inside(m, listen, "win32")
    assert set(ports) == {8645, 8080} and len(set(ports.values())) == 2
    assert all(1024 <= p <= 65535 and p not in (8645, 8080) for p in ports.values())
    assert env == {"BLUEBUBBLES_WEBHOOK_PORT": str(ports[8645]),
                   "BLUEBUBBLES_WEBHOOK_HOST": "127.0.0.1",
                   "LINE_PORT": str(ports[8645]), "LINE_HOST": "127.0.0.1",
                   "SMS_WEBHOOK_PORT": str(ports[8080]), "SMS_WEBHOOK_HOST": "127.0.0.1"}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# The real jail: a server on the jail's own loopback answers a request made to this
# computer's port, carried in through the bridge (on Windows, to the port of its own there).
@pytest.mark.skipif(not inbound.carried(sys.platform), reason="Linux and Windows jails only")
def test_in_the_jail_a_webhook_on_this_computer_reaches_its_server(tmp_path, monkeypatch):
    import dataclasses
    import shutil
    import tempfile
    import threading
    import urllib.request

    from harness.entries import broker, install
    from harness.entries import run as entry_run
    from harness.entries.manifest import InboundPort
    from tests.entries.test_run_entry import _bwrap_works

    # D2 (a plain entry with no needs of its own) as one with a webhook server, Hermes'
    # BlueBubbles one.
    real = registry.get("d2")
    if real is None or install.installed(real) is None or not _bwrap_works():
        pytest.skip("D2 (the entry this launches as) or bubblewrap is missing")
    net = real.manifest.network.model_copy(update={"inbound": (InboundPort(
        account="hermes-bluebubbles", port_env="BLUEBUBBLES_WEBHOOK_PORT", port=8645),)})
    entry = dataclasses.replace(real, manifest=real.manifest.model_copy(update={"network": net}))
    got_entry = registry.get
    monkeypatch.setattr(registry, "get",
                        lambda i, *a, **k: entry if i == "d2" else got_entry(i, *a, **k))
    port = _free_port()
    # (On Windows its server's port of its own, as inbound.inside gives it.)
    there = _free_port() if sys.platform == "win32" else port
    ptmp = Path(tempfile.mkdtemp(prefix="hxin-", dir=None if sys.platform == "win32" else "/tmp"))
    run_dir = tmp_path / "run"
    folder = run_dir / inbound.DIR
    folder.mkdir(parents=True)
    server = (
        "import http.server, sys\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_POST(self):\n"
        "        n = int(self.headers.get('Content-Length') or 0)\n"
        "        body = self.rfile.read(n)\n"
        "        self.send_response(200); self.end_headers()\n"
        "        self.wfile.write(b'in the jail: ' + body)\n"
        "        open('got.txt', 'wb').write(body)\n"
        "    def log_message(self, *a): pass\n"
        f"s = http.server.HTTPServer(('127.0.0.1', {there}), H)\n"
        "s.handle_request()\n")
    events: list = []
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    answer: dict = {}

    def post():
        import time

        for _ in range(100):
            try:
                with urllib.request.urlopen(urllib.request.Request(
                        f"http://127.0.0.1:{port}/bluebubbles-webhook", data=b"new-message",
                        method="POST"), timeout=5) as r:
                    answer["body"] = r.read()
                    return
            except OSError:
                time.sleep(0.2)
    try:
        with inbound.serve([("127.0.0.1", port, "hermes-bluebubbles")], folder, events.append,
                           {port: there}):
            request = {"op": "launch", "entry": entry.id,
                       "plan": {"argv": ["/usr/bin/python3", "-c", server], "env": {},
                                "chdir": str(run_dir), "ro": [], "rw": [str(run_dir)]},
                       "proxy_socket": "", "signin": False, "risk_socket": "",
                       "inbound_dir": str(folder), "inbound_ports": [there]}
            t = threading.Thread(target=post, daemon=True)
            t.start()
            got: list = []
            exited = entry_run._launch_and_wait(
                request, str(ptmp / broker.SOCKET_NAME),
                type("G", (), {"extend": lambda *a, **k: None})(), "", entry_run.Controls(),
                60, got.append)
            t.join(10)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited" and exited["returncode"] == 0, (exited, got[-10:])
    assert answer.get("body") == b"in the jail: new-message"
    assert (run_dir / "got.txt").read_bytes() == b"new-message"
    assert [e["control"] for e in events][:2] == ["inbound", "inbound_connection"]


# An entry that runs no such server is refused a bridge for one.
def test_an_entry_without_inbound_servers_is_refused(tmp_path, monkeypatch):
    import tempfile

    from harness.entries import broker, install

    # (D2, installed here as far as the broker knows.)
    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    ptmp = Path(tempfile.mkdtemp(prefix="hxin-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path])
    with pytest.raises(broker.Refused, match="no server for a service"):
        b.command({"entry": "d2", "plan": {"argv": ["/bin/true"], "env": {},
                                           "chdir": str(tmp_path), "ro": [],
                                           "rw": [str(tmp_path)]},
                   "proxy_socket": "", "inbound_dir": str(tmp_path / "in"),
                   "inbound_ports": [8645]})
