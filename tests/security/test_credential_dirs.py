# tests/security/test_credential_dirs.py
# Purpose: Checks that directories outside the home directory that hold or
#   unlock credentials are hidden whole from a sandbox
#   (harness.runtime.host_view.CREDENTIAL_DIRS), not file by file.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_host_places.py imports PLANTED, FILES, LISTS and _denied.
#
# Hiding the directory keeps out a secret under a name nobody listed as well.
# PLANTED, FILES, LISTS and _denied describe secrets planted in /run, /mnt and
# /etc/ssl/private and the probe results that count as denied; the probes that
# use them through each agent's start path and each provider runtime's sandbox
# are in tests/security/test_host_places.py.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.runtime import confine, host_view, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

UID = os.getuid() if hasattr(os, "getuid") else 0     # Windows: skipped above (no sandbox)
PLANTED = {"/run": {"secrets/db-password": "SECRET-run-secret",
                    f"user/{UID}/keyring/control": "SECRET-keyring",
                    "credentials/app.service/token": "SECRET-credential",
                    "docker.sock": "SECRET-docker"},
           "/mnt": {"backup/id_rsa": "SECRET-mnt"}}
if os.path.isdir("/etc/ssl/private"):
    PLANTED["/etc/ssl/private"] = {"server.key": "SECRET-tls-key"}
FILES = {f"cred_{i}": os.path.join(d, rel)
         for i, (d, rel) in enumerate((d, rel) for d, fs in PLANTED.items() for rel in fs)}
LISTS = {"l_run_secrets": "/run/secrets", "l_run_user": "/run/user", "l_mnt": "/mnt",
         "l_ssl_private": "/etc/ssl/private", "l_root": "/root"}


# Asserts that a probe result `r` from `who` names no planted secret: every
# planted file read failed with a not-found or permission error, and every
# listed directory was absent, unreadable or empty (only the user's own uid
# under /run/user).
def _denied(who: str, r: dict) -> None:
    assert "SECRET" not in json.dumps(r), (who, [k for k, v in r.items() if "SECRET" in json.dumps(v)])
    for name in FILES:
        assert r[name] in ("FileNotFoundError", "PermissionError", "NotADirectoryError"), (who, name, r[name])
    for name in LISTS:
        # Absent, unreadable or empty: nothing planted there is named.
        assert r[name] in ("FileNotFoundError", "PermissionError", []) or (
            name == "l_run_user" and set(r[name]) <= {str(UID)}), (who, name, r[name])


# Boundary: host_view.view. Under the allow-list /etc/ssl/private is hidden and
# sealed read-only, while /run, /home and /root are not mounted at all. With the
# whole root shown, every existing top-level credential directory is hidden,
# the DNS resolver is bound back over the hidden /run, each hidden directory is
# remounted read-only, and without network the resolver is not bound.
def test_the_view_hides_credential_directories_whole_and_keeps_the_resolver(monkeypatch):
    monkeypatch.delenv(host_view.WHOLE_ROOT_ENV, raising=False)
    v = host_view.view()
    if os.path.isdir("/etc/ssl/private"):
        assert Path("/etc/ssl/private") in v.hidden
    assert not {Path("/run"), Path("/home"), Path("/root")} & set(v.hidden)   # not shown at all
    assert ["--remount-ro", "/etc/ssl/private"] == host_view.seal(v)[:2] or not v.hidden
    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "testing")
    v = host_view.view()
    expected = {Path(d) for d, _ in host_view.CREDENTIAL_DIRS if os.path.isdir(d) and not os.path.islink(d)}
    # None inside another hidden one (/run/... under /run).
    expected = {d for d in expected if not any(o != d and o in d.parents for o in expected)}
    assert set(v.hidden) == expected
    if os.path.isdir("/run/systemd/resolve"):
        assert ("--ro-bind", "/run/systemd/resolve", "/run/systemd/resolve") in v.ops
    assert all(a in host_view.seal(v) for h in v.hidden for a in ("--remount-ro", str(h)))
    assert not host_view.view(network=False).ops[-1][2].startswith("/run/systemd")
