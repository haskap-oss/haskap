# tests/installation/test_exec_hosts.py
# Purpose: Checks execution hosts: pinned host keys, a deliberate changed-key flow,
#   readable failures, SSH keys kept out of agents' reach and checked at every use, the
#   shared connection's end, hosts changed only from this computer, and how Settings shows
#   them.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/journeys/test_journey_ssh_tunnel.py (SSHD) and tests/security/test_ssh_host_reach.py
#   (the home and sshd fixtures) import it.
#
# The SSH journey runs a throwaway SSH server in Docker and needs
# HASKAP_SSH_TESTS=required (it skips otherwise, saying why).

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from harness.runtime import exec_hosts
from tests.support import probes


# Provides, per test, a home folder of the test's own with ~/.ssh, and a short
# XDG_RUNTIME_DIR under /tmp (a control socket's path has a length limit); removes
# the runtime folder afterwards.
@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    run = Path(tempfile.mkdtemp(prefix="hx", dir="/tmp"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    yield h
    shutil.rmtree(run, ignore_errors=True)


# Creates an ed25519 key pair at `path` with ssh-keygen and returns the private
# key's path. Skips without the OpenSSH client, or fails when HASKAP_SSH_TESTS is
# required.
def _keygen(path: Path, passphrase: str = "") -> Path:
    # The OpenSSH client is what remote execution hosts need: missing, these
    # tests skip saying so, and fail where the SSH journeys are required.
    if not shutil.which("ssh-keygen"):
        why = "ssh-keygen (the OpenSSH client) is not installed"
        if os.environ.get("HASKAP_SSH_TESTS") == "required":
            pytest.fail(f"HASKAP_SSH_TESTS=required: {why}")
        pytest.skip(why)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-f", str(path)],
                   check=True)
    return path


# --------------------------------------------------------------- messages

CHANGED = """@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!
The fingerprint for the ED25519 key sent by the remote host is
SHA256:newnewnewnewnewnewnewnewnewnewnewnewnewnewne.
Host key for [127.0.0.1]:2222 has changed and you have requested strict checking.
Host key verification failed."""

UNPROTECTED = """@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
@         WARNING: UNPROTECTED PRIVATE KEY FILE!          @
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
Permissions 0644 for '/home/u/.ssh/id_lab' are too open.
It is required that your private key files are NOT accessible by others.
This private key will be ignored.
Load key "/home/u/.ssh/id_lab": bad permissions
runner@127.0.0.1: Permission denied (publickey)."""


# Checks that exec_hosts.classify turns ssh's stderr into a state and a plain
# sentence for a changed key, an unpinned key, refused authentication and each
# unreachable case.
@pytest.mark.parametrize(("stderr", "state", "says"), [
    (CHANGED, "key_changed", "ED25519 SHA256:newnew"),
    (("No ED25519 host key is known for [h]:22 and you have requested strict checking.\n"
      "Host key verification failed."), "not_trusted", "No pinned key"),
    ("runner@127.0.0.1: Permission denied (publickey).", "auth_failed", "authorized_keys"),
    ("ssh: connect to host 127.0.0.1 port 2222: Connection refused", "unreachable", "refused"),
    ("ssh: Could not resolve hostname nowhere.invalid: Name or service not known", "unreachable",
     "does not resolve"),
    ("ssh: connect to host 10.9.9.9 port 22: No route to host", "unreachable", "no network route"),
    ("ssh: connect to host 10.9.9.9 port 22: Connection timed out", "unreachable", "in time"),
    # The key file made readable by others, or removed, after the host was added: the
    # host refuses the login because ssh offered no key (OpenSSH 10.2's own messages).
    (UNPROTECTED, "key_unusable", "mode 600"),
    (("Warning: Identity file /home/u/.ssh/id_lab not accessible: No such file or directory.\n"
      "runner@127.0.0.1: Permission denied (publickey)."), "key_unusable", "exists"),
])
def test_ssh_failures_read_as_what_happened(stderr, state, says):
    got, sentence = exec_hosts.classify(stderr, 255)
    assert got == state and says in sentence, (got, sentence)


# Checks that a post-quantum key exchange warning is skipped and the real failure
# line is reported.
def test_a_post_quantum_warning_is_not_the_failure():
    stderr = ("** WARNING: connection is not using a post-quantum key exchange algorithm.\n"
              "ssh: some new failure nobody has seen")
    assert "some new failure" in exec_hosts.classify(stderr, 255)[1]


# Checks that a changed key's new fingerprint is shown as ssh-keygen -lf prints it, without
# the period that ends ssh's own sentence after it.
def test_a_changed_key_shows_the_new_fingerprint_exactly():
    detail = exec_hosts.classify(CHANGED, 255)[1]
    assert "It now offers ED25519 SHA256:newnewnewnewnewnewnewnewnewnewnewnewnewnewne. If" in detail


# --------------------------------------------------------------- key files

# Proves a key inside a folder agents can read, or outside the home folder, is
# refused.
def test_a_key_outside_home_or_where_agents_read_is_refused(home, tmp_path):
    checkout = home / "checkout"
    (checkout / "keys").mkdir(parents=True)
    inside = _keygen(checkout / "keys" / "id")
    with pytest.raises(exec_hosts.HostError, match="agents can read"):
        exec_hosts.check_key_path(str(inside), forbidden_roots=[checkout])
    outside = _keygen(tmp_path / "id_out")
    with pytest.raises(exec_hosts.HostError, match="under your home directory"):
        exec_hosts.check_key_path(str(outside))


# Checks that a public key, a key readable by others, a passphrase-protected key
# and a non-key file are each refused with the fix to make.
def test_a_key_file_ssh_would_refuse_is_refused_with_the_fix(home):
    key = _keygen(home / ".ssh" / "id_hx")
    assert exec_hosts.check_key_path("~/.ssh/id_hx") == Path(os.path.expanduser("~/.ssh/id_hx"))
    with pytest.raises(exec_hosts.HostError, match="public key"):
        exec_hosts.check_key_path(str(key) + ".pub")
    key.chmod(0o644)
    with pytest.raises(exec_hosts.HostError, match="chmod 600"):
        exec_hosts.check_key_path(str(key))
    locked = _keygen(home / ".ssh" / "id_locked", passphrase="secret-phrase")
    with pytest.raises(exec_hosts.HostError, match="passphrase"):
        exec_hosts.check_key_path(str(locked))
    notes = home / ".ssh" / "notes"
    notes.write_text("hello")
    notes.chmod(0o600)
    with pytest.raises(exec_hosts.HostError, match="private key"):
        exec_hosts.check_key_path(str(notes))


# Proves invalid hosts, ports and users, including an option-looking host, are
# refused.
@pytest.mark.parametrize(("host", "port", "user"), [
    ("bad host", 22, "runner"), ("h", 0, "runner"), ("h", 22, "Root;rm"), ("-oProxyCommand=x", 22, "u")])
def test_a_target_that_is_not_one_is_refused(host, port, user):
    with pytest.raises(exec_hosts.HostError):
        exec_hosts._check_target(host, port, user)


# Proves keys under the data root and the working copies are refused even when
# those are placed under the home folder, while a key in ~/.ssh is accepted.
def test_a_key_where_agents_read_is_refused_wherever_haskap_keeps_its_data(home, monkeypatch):
    from harness.config import load_config

    root = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("HASKAP_DATA_HOME", str(home / "haskap"))
    config = load_config(root / "config/pipeline.yaml")
    roots = exec_hosts.agent_roots(config)
    for where in (home / "haskap", config.resolved_copy_root / "acme-widgets"):
        where.mkdir(parents=True, exist_ok=True)
        key = _keygen(where / "id_hx")
        with pytest.raises(exec_hosts.HostError, match="agents can read"):
            exec_hosts.check_key_path(str(key), forbidden_roots=roots)
    kept = _keygen(home / ".ssh" / "id_ok")
    assert exec_hosts.check_key_path(str(kept), forbidden_roots=roots) == kept


# Proves a user field edited to an ssh option (a ProxyCommand) is passed after
# "--" as part of the destination, so it never runs.
def test_a_destination_changed_by_hand_is_never_read_as_an_ssh_option(home, tmp_path):
    from tests.support.smtp_standin import closed_port

    ran = tmp_path / "ran"
    ran.mkdir()
    key = _keygen(home / ".ssh" / "id_hx")
    port = closed_port()
    exec_hosts._save([{"id": "host-0000bbbb", "label": "edited", "host": "127.0.0.1",
                       "port": port, "user": f"-oProxyCommand=touch {ran}/x",
                       "key_path": str(key), "offered": [], "added_at": 0, "last": None,
                       "pinned": [{"type": "ED25519", "fingerprint": "SHA256:x",
                                   "line": f"[127.0.0.1]:{port} ssh-ed25519 AAAA"}]}])
    t = exec_hosts.test("host-0000bbbb")
    assert t["state"] != "ready"
    assert list(ran.iterdir()) == [], "the planted command ran"
    argv = exec_hosts._ssh_argv(exec_hosts.get("host-0000bbbb"), "true")
    assert argv[-3:] == ["--", f"-oProxyCommand=touch {ran}/x@127.0.0.1", "true"]


# Proves a target repository given as a URL, scp-style address or option is
# treated as a missing folder and no git transport runs; such names are not GitHub
# remotes either.
@pytest.mark.parametrize("origin", ["ext::sh -c 'touch {ran}/x'", "ssh://-oProxyCommand=touch%20{ran}/x/r",
                                    "-oProxyCommand=touch {ran}/x", "--upload-pack=touch {ran}/x",
                                    "localhost:{ran}/repo", "file://{ran}/repo"])
def test_a_repository_given_as_a_url_or_option_is_never_fetched(tmp_path, origin):
    from harness.github import remote
    from harness.runtime import repo_copy

    ran = tmp_path / "ran"
    ran.mkdir()
    origin = origin.format(ran=ran)
    with pytest.raises(repo_copy.CopyError):
        repo_copy.prepare(origin=Path(origin), copy_root=tmp_path / "copies", run_id="r1")
    assert list(ran.iterdir()) == []
    assert remote.parse(origin) is None
    with pytest.raises(ValueError):
        remote.git_url(origin)


# Checks that the local host lists its missing capabilities with the ./setup.sh
# step that adds them, and reports busy.
def test_this_computer_reports_what_it_has_and_how_to_add_what_it_lacks(monkeypatch):
    monkeypatch.setattr(exec_hosts, "local_capabilities", lambda: {"bubblewrap", "git", "chrome"})
    h = exec_hosts.local(["bubblewrap", "chrome", "playwright"])
    assert h["state"] == "missing" and h["missing"] == ["playwright"]
    assert "./setup.sh" in h["setup"]["playwright"]
    assert exec_hosts.local(["git"], busy=True)["state"] == "busy"


# Checks that without the OpenSSH client on PATH, adding a host and testing a pinned one
# each answer through the page's routes with what is missing (an {"ok": false} answer, not
# a failed request), and that the failed test records nothing on the host.
def test_without_the_openssh_client_each_host_action_says_what_is_missing(journey, home, tmp_path,
                                                                          monkeypatch):
    from tests.access.test_remote_access import _local_session, _req

    key = _keygen(home / ".ssh" / "id_hx")
    real_path = os.environ["PATH"]
    pinned = {"type": "ED25519", "fingerprint": "SHA256:x",
              "line": "[127.0.0.1]:22 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA"}
    exec_hosts._save([{"id": "host-0000bbbb", "label": "lab", "host": "127.0.0.1", "port": 22,
                       "user": "runner", "key_path": str(key), "pinned": [pinned], "offered": [],
                       "added_at": 0, "last": None}])
    empty = tmp_path / "no-openssh"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    session = _local_session(journey)
    status, r = _req(journey, "POST", "/api/hosts/add", session=session,
                     body={"host": "127.0.0.1", "port": 22, "user": "runner", "key_path": str(key)})
    assert status == 200 and r["ok"] is False, (status, r)
    assert "ssh-keygen is not installed" in r["error"] and "openssh-client" in r["error"]
    status, r = _req(journey, "POST", "/api/hosts/host-0000bbbb/test", session=session, body={})
    assert status == 200 and r["ok"] is False, (status, r)
    # The key file is checked again first, with ssh-keygen.
    assert "ssh-keygen is not installed" in r["error"] and "openssh-client" in r["error"]
    # ssh-keygen there, ssh not: the connection itself says so.
    (empty / "ssh-keygen").symlink_to(shutil.which("ssh-keygen", path=real_path))
    status, r = _req(journey, "POST", "/api/hosts/host-0000bbbb/test", session=session, body={})
    assert status == 200 and r["ok"] is False, (status, r)
    assert "ssh is not installed" in r["error"] and "openssh-client" in r["error"]
    assert exec_hosts.get("host-0000bbbb")["last"] is None, "a test that never ran is not a result"
    assert [h["id"] for h in exec_hosts.load()] == ["host-0000bbbb"], "nothing was added"


# --------------------------------------------------------------- the journey

SSH = os.environ.get("HASKAP_SSH_TESTS", "")
IMAGE = "lscr.io/linuxserver/openssh-server:latest"


# Fails when HASKAP_SSH_TESTS is required, otherwise skips with how to run the
# journey.
def _skip_or_fail(why):
    if SSH == "required":
        pytest.fail(why)
    pytest.skip(why + " (set HASKAP_SSH_TESTS=required to run the SSH journey)")


# Returns a loopback port no server of this test session bound recently
# (tests/support/testroot.py).
def _free_port() -> int:
    from tests.support import testroot

    return testroot.free_port("127.0.0.1")


# A throwaway OpenSSH server in a Docker container, accepting `pub` for the user
# "runner" on 127.0.0.1:`port`.
class SSHD:
    # Stores the public key and port and names the container after the port.
    def __init__(self, pub: str, port: int):
        self.pub, self.port, self.name = pub, port, f"haskap-sshd-test-{port}"

    # Starts the container and waits up to 60 seconds for its host keys to be
    # scannable.
    # Returns: self.
    # Errors: RuntimeError when the server does not start in time; through
    # subprocess.run when docker fails.
    def start(self):
        subprocess.run(["docker", "run", "-d", "--rm", "--name", self.name,
                        "-e", "PUID=1000", "-e", "PGID=1000", "-e", "USER_NAME=runner",
                        "-e", f"PUBLIC_KEY={self.pub}", "-e", "PASSWORD_ACCESS=false",
                        "-e", "SUDO_ACCESS=false", "-p", f"127.0.0.1:{self.port}:2222", IMAGE],
                       check=True, capture_output=True)
        for _ in range(120):
            try:
                if exec_hosts.scan("127.0.0.1", self.port, timeout=2):
                    return self
            except exec_hosts.HostError:
                pass
            time.sleep(0.5)
        raise RuntimeError("the test SSH server did not start")

    # Removes the container.
    def stop(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)

    # Returns the SHA256 fingerprints of the container's host keys.
    def fingerprints(self) -> set[str]:
        out = subprocess.run(["docker", "exec", self.name, "sh", "-c",
                              "for f in /config/ssh_host_keys/*.pub; do ssh-keygen -lf $f; done"],
                             capture_output=True, text=True, check=True).stdout
        return {line.split()[1] for line in out.splitlines() if line.strip()}


# Provides, per test, a running SSHD and the client key it accepts; skips without
# HASKAP_SSH_TESTS, Docker or the image; stops the server afterwards.
@pytest.fixture
def sshd(home):
    if not SSH:
        pytest.skip("the SSH journey runs a throwaway SSH server in Docker; set HASKAP_SSH_TESTS=required")
    if not shutil.which("docker") or subprocess.run(["docker", "image", "inspect", IMAGE],
                                                    capture_output=True, check=False).returncode:
        _skip_or_fail(f"docker or the {IMAGE} image is not available")
    key = _keygen(home / ".ssh" / "id_hx")
    server = SSHD(key.with_suffix(".pub").read_text().strip(), _free_port()).start()
    yield server, key
    server.stop()


# Checks the host journey: nothing is trusted on first use, only scanned
# fingerprints can be pinned, the key file is never copied, an unknown client key
# fails authentication, a changed host key stops the connection until confirmed,
# removal closes the shared connection, and a stopped host reads as unreachable.
def test_a_host_is_pinned_checked_refused_on_a_changed_key_and_cleaned_up(sshd, home):
    server, key = sshd
    h = exec_hosts.add("Test runner", "127.0.0.1", server.port, "runner", str(key))
    assert {k["fingerprint"] for k in h["offered"]} == server.fingerprints(), \
        "the fingerprints shown are the host's own"
    assert h["state"] == "not_trusted" and h["pinned"] == []
    assert exec_hosts.test(h["id"])["state"] == "not_trusted", "nothing is trusted on first use"
    with pytest.raises(exec_hosts.HostError):
        exec_hosts.trust(h["id"], ["SHA256:not-what-the-scan-found"])

    h = exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    t = exec_hosts.test(h["id"], ["bubblewrap", "chrome", "playwright"])
    assert t["state"] in ("ready", "missing") and t["last_seen"], t
    assert set(t["missing"]) >= {"chrome", "playwright"}, "a bare server lacks the browser roles' needs"
    assert "Missing" in t["detail"]
    assert any(p.is_socket() for p in exec_hosts.control_dir().iterdir()), "the connection is shared"
    assert str(key) not in json.dumps({k: v for k, v in t.items() if k != "key_path"})
    assert key.read_text() not in exec_hosts.registry_path().read_text(), "the key is never copied"

    # Another key the host does not know: refused, and said so.
    other = _keygen(home / ".ssh" / "id_other")
    o = exec_hosts.add("Wrong key", "127.0.0.1", server.port, "runner", str(other))
    o = exec_hosts.trust(o["id"], [k["fingerprint"] for k in o["offered"]])
    assert exec_hosts.test(o["id"])["state"] == "auth_failed"
    exec_hosts.forget(o["id"])

    # The host comes back with new host keys: the connection stops.
    probes.close_exec_hosts()
    server.stop()
    server.start()
    t = exec_hosts.test(h["id"])
    assert t["state"] == "key_changed" and "not the one pinned" in t["detail"], t
    new = server.fingerprints()
    assert any(f + ". If" in t["detail"] for f in new), "the new fingerprint is shown exactly"
    r = exec_hosts.rescan(h["id"])
    assert {k["fingerprint"] for k in r["offered"]} == new
    assert {k["fingerprint"] for k in r["pinned"]} != new, "nothing replaced until confirmed"
    r = exec_hosts.trust(h["id"], [k["fingerprint"] for k in r["offered"]])
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")

    # Removing the host closes its shared connection.
    exec_hosts.forget(h["id"])
    assert not any(p.is_socket() for p in exec_hosts.control_dir().iterdir())
    assert exec_hosts.known_hosts_path().read_text() == ""

    # A host that is down reads as unreachable.
    h = exec_hosts.add("Down later", "127.0.0.1", server.port, "runner", str(key))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    server.stop()
    probes.close_exec_hosts()
    t = exec_hosts.test(h["id"])
    assert t["state"] == "unreachable" and "refused" in t["detail"]


# Checks that a paused (silent) host is reported unreachable within 35 seconds on
# ssh's own timeout, and is ready again once unpaused.
def test_a_stalled_host_is_given_up_on_in_bounded_time_then_recovers(sshd, home):
    server, key = sshd
    h = exec_hosts.add("Stalls", "127.0.0.1", server.port, "runner", str(key))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")
    probes.close_exec_hosts()
    subprocess.run(["docker", "pause", server.name], check=True, capture_output=True)
    try:
        started = time.monotonic()
        t = exec_hosts.test(h["id"])
        took = time.monotonic() - started
    finally:
        subprocess.run(["docker", "unpause", server.name], check=True, capture_output=True)
    assert t["state"] == "unreachable" and "in time" in t["detail"], t
    assert took < 35, took
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing"), "it answers again"
    probes.close_exec_hosts()


# Checks, against the real server, that the key checks run again at every use: a key file
# made readable by others, removed, or a symlink swapped after adding to a key outside the
# home directory or inside a place agents read reads as Key file unusable on Test
# connection and on rescan. The server would accept every one of those keys; nothing
# connects, and the shared connection is ended.
def test_a_key_file_changed_after_adding_is_refused_at_every_use(sshd, home, tmp_path):
    server, key = sshd
    link = home / ".ssh" / "id_link"
    link.symlink_to(key)
    h = exec_hosts.add("Later", "127.0.0.1", server.port, "runner", str(link))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")
    assert _sockets(), "the shared connection is up"
    # The symlink swapped to the same key, copied outside the home directory.
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy(key, outside / "id_out")
    (outside / "id_out").chmod(0o600)
    link.unlink()
    link.symlink_to(outside / "id_out")
    t = exec_hosts.test(h["id"])
    assert t["state"] == "key_unusable" and "home directory" in t["detail"], t
    assert not _sockets(), "the shared connection was ended, not reused"
    r = exec_hosts.rescan(h["id"])
    assert r["state"] == "key_unusable" and r["offered"] == [], r
    # Swapped to a key inside a place agents read (the roots the UI server passes).
    readable = home / "checkout"
    readable.mkdir()
    shutil.copy(key, readable / "id_in")
    (readable / "id_in").chmod(0o600)
    link.unlink()
    link.symlink_to(readable / "id_in")
    t = exec_hosts.test(h["id"], forbidden_roots=[readable])
    assert t["state"] == "key_unusable" and "agents can read" in t["detail"], t
    # Back to the registered key: it works again.
    link.unlink()
    link.symlink_to(key)
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")
    probes.close_exec_hosts()
    key.chmod(0o644)
    t = exec_hosts.test(h["id"])
    assert t["state"] == "key_unusable" and "chmod 600" in t["detail"], t
    key.chmod(0o600)
    key.rename(key.with_name("id_moved"))
    t = exec_hosts.test(h["id"])
    assert t["state"] == "key_unusable" and "does not exist" in t["detail"], t
    assert not _sockets()


# Returns the shared-connection sockets in the control folder.
def _sockets() -> list[Path]:
    return [p for p in exec_hosts.control_dir().iterdir() if p.is_socket()]


# Returns the pid of host h's shared-connection master (ssh -O check), or None.
def _master(h: dict) -> int | None:
    import re

    out = subprocess.run(["ssh", "-F", "/dev/null", "-o", f"ControlPath={exec_hosts.control_dir()}/%C",
                          "-p", str(h["port"]), "-O", "check", "--", f"{h['user']}@{h['host']}"],
                         capture_output=True, text=True, check=False, env={"PATH": os.environ["PATH"]})
    m = re.search(r"pid=(\d+)", out.stderr + out.stdout)
    return int(m.group(1)) if m and out.returncode == 0 else None


# Returns True while pid is a process that has not exited (a zombie counts as exited).
def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


# Returns the pids whose parent is pid.
def _children(pid: int) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if int(d.joinpath("stat").read_text().rsplit(")", 1)[1].split()[1]) == pid:
                    out.append(int(d.name))
            except (OSError, ValueError, IndexError):
                pass
    return out


# Returns how many seconds passed until none of pids is alive, polling every 0.1 s up to
# limit; limit when some still is.
def _gone_after(pids: list[int], limit: float) -> float:
    started = time.monotonic()
    while time.monotonic() - started < limit:
        if not any(_alive(p) for p in pids):
            return time.monotonic() - started
        time.sleep(0.1)
    return limit


# Run in a child process: Test connection on host argv[2] (the checkout is argv[1]).
TESTER = ("import sys; sys.path.insert(0, sys.argv[1]); "
          "from harness.runtime import exec_hosts; exec_hosts.test(sys.argv[2])")


# Checks that when the process running Test connection is killed while the host stalls,
# its ssh is gone within 3 seconds and the host's shared connection within 15, and the
# host answers again afterwards.
def test_no_ssh_outlives_a_killed_tester_on_a_stalled_host(sshd, home):
    server, key = sshd
    h = exec_hosts.add("Killed", "127.0.0.1", server.port, "runner", str(key))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")
    master = _master(h)
    assert master, "the shared connection is up"
    root = str(Path(__file__).resolve().parents[2])
    subprocess.run(["docker", "pause", server.name], check=True, capture_output=True)
    try:
        child = subprocess.Popen([sys.executable, "-I", "-c", TESTER, root, h["id"]],
                                 env=dict(os.environ), start_new_session=True)
        deadline = time.monotonic() + 15
        ssh: list[int] = []
        while not ssh and time.monotonic() < deadline:
            ssh = [p for p in _children(child.pid)
                   if Path(f"/proc/{p}/comm").read_text().strip() == "ssh"]
            time.sleep(0.1)
        assert ssh, "the tester started ssh"
        time.sleep(1)
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
        ssh_gone = _gone_after(ssh, 10)
        master_gone = _gone_after([master], 30)
    finally:
        subprocess.run(["docker", "unpause", server.name], check=True, capture_output=True)
    assert ssh_gone < 3, f"the tester's ssh lived on {ssh_gone:.1f} s"
    assert master_gone < 15, f"the shared connection lived on {master_gone:.1f} s"
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing"), "it answers again"
    probes.close_exec_hosts()


# Checks that the UI's stop ends every SSH host's shared connection at once.
def test_stopping_the_ui_ends_the_shared_ssh_connections(sshd, home, journey):
    from tests.access.test_remote_access import _local_session, _req

    server, key = sshd
    h = exec_hosts.add("Shared", "127.0.0.1", server.port, "runner", str(key))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    status, r = _req(journey, "POST", f"/api/hosts/{h['id']}/test", body={},
                     session=_local_session(journey))
    assert status == 200 and r["host"]["state"] in ("ready", "missing"), r
    master = _master(h)
    assert master, "the shared connection is up"
    journey["state"].stop_control()
    assert _gone_after([master], 2) < 2, "the shared connection ended with the UI"
    assert not _sockets()


# Checks that keys pinned only for another address are refused by ssh's strict
# checking and reported as not trusted.
def test_a_host_whose_key_is_pinned_only_for_another_address_is_refused_by_ssh(sshd, home):
    server, key = sshd
    h = exec_hosts.add("Moved", "127.0.0.1", server.port, "runner", str(key))
    exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    hosts = exec_hosts.load()
    for p in hosts[0]["pinned"]:
        p["line"] = p["line"].replace(f"[127.0.0.1]:{server.port}", "[127.0.0.1]:1")
    exec_hosts._save(hosts)
    probes.close_exec_hosts()
    t = exec_hosts.test(h["id"])
    assert t["state"] == "not_trusted" and "No pinned key" in t["detail"], t


# Proves hosts cannot be added, trusted, rescanned or removed through the gateway (403),
# while the host list is readable there and Test connection works there.
def test_hosts_are_changed_only_from_this_computer(journey):
    from harness.runtime import remote_access
    from tests.access.test_remote_access import ORIGIN, _local_session, _req

    local = _local_session(journey)
    remote_access.enable(ORIGIN)
    status, r = _req(journey, "POST", "/api/hosts/add", body={"host": "h", "user": "u"},
                     session=local, gateway=True)
    assert status == 403 and "the execution computer" in r["error"]
    exec_hosts._save([{"id": "host-0000cccc", "label": "lab", "host": "192.0.2.10", "port": 22,
                       "user": "runner", "key_path": "/home/x/.ssh/id_lab", "pinned": [],
                       "offered": [{"type": "ED25519", "fingerprint": "SHA256:x",
                                    "line": "192.0.2.10 ssh-ed25519 AAAA"}],
                       "added_at": 0, "last": None}])
    for action, body in (("trust", {"fingerprints": ["SHA256:x"]}), ("rescan", {}), ("remove", {})):
        status, r = _req(journey, "POST", f"/api/hosts/host-0000cccc/{action}", body=body,
                         session=local, gateway=True)
        assert status == 403 and "the execution computer" in r["error"], (action, status, r)
    h = exec_hosts.get("host-0000cccc")
    assert h["pinned"] == [] and h["offered"], "nothing was trusted through the gateway"
    # Test connection from another device: answered; with no pinned key it connects nowhere.
    status, r = _req(journey, "POST", "/api/hosts/host-0000cccc/test", body={}, session=local,
                     gateway=True)
    assert status == 200 and r["ok"] and r["host"]["state"] == "not_trusted", r
    status, r = _req(journey, "GET", "/api/hosts", session=local, gateway=True)
    assert status == 200 and r["hosts"][0]["id"] == "local"
    assert "chrome" in r["uses"] and "Browser acceptance" in r["uses"]["chrome"]


# Checks Compute: an SSH host is listed under SSH connections with no local-host card
# or choice of where runs execute, and the section's help link leads to Access.
@pytest.mark.browser
def test_an_ssh_host_is_shown_as_registered_and_never_as_a_place_to_run(journey, tmp_path):
    from harness.runtime import exec_hosts
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    exec_hosts._save([{"id": "host-0000aaaa", "label": "lab box", "host": "192.0.2.10",
                       "port": 22, "user": "haskap", "key_path": "/home/x/.ssh/id_lab",
                       "pinned": [], "offered": [], "added_at": 0, "last": None}])
    try:
        st = journey["state"]
        assert [h["kind"] for h in st.hosts([])["hosts"]] == ["local", "ssh"]
        page = Page(tmp_path / "chrome")
        try:
            _signed_in(page, journey)
            # Settings, Compute, with SSH connections deep-linked.
            page.js("location.hash = '#settings/running/ssh'; return 1")
            card = page.js("return (await until(() => document.getElementById('host-host-0000aaaa'),"
                           " 15000)).textContent")
            where = page.js("return location.hash")
            # Where runs execute: the execution computer's card, the one outside SSH connections.
            local = page.js("""return [...document.querySelectorAll('#thread section[id^="host-"]')]
                .filter(c => !c.closest('#ssh-connections')).map(c => c.id)""")
            ssh = page.js("""const s = document.getElementById('ssh-connections');
                const named = document.getElementById(s.getAttribute('aria-labelledby'));
                return {heading: !!named && s.contains(named),
                        disclosures: document.querySelectorAll('#thread details, #thread summary').length,
                        choices: document.querySelectorAll('#thread input[type=radio], #thread select').length,
                        cards: [...s.querySelectorAll('section[id^=host-]')].map(c => c.id)}""")
            # Its Help answer is reached from the section (Access and devices).
            page.js("document.querySelector('#ssh-connections a[href=\"#help/access\"]').click();"
                    " await until(() => location.hash === '#help/access'"
                    " && document.activeElement.id === 'help-h-access', 15000); return 1")
            answer = page.js("return !!document.querySelector('#help-access a[href=\"#settings/access\"]')")
            assert not page.errors, page.errors
        finally:
            page.close()
        assert where == "#settings/running/ssh"
        assert ssh["choices"] == 0, "one destination: not a choice"
        assert ssh["heading"] and ssh["disclosures"] == 4, "two Compute groups and their summaries"
        assert ssh["cards"] == ["host-host-0000aaaa"] and "lab box" in card
        assert local == [], "the execution computer card is removed"
        assert answer, "the answer leads on to Access & devices"
    finally:
        exec_hosts._save([])
