# tests/security/test_windows_private_files.py
# Purpose: What Haskap writes privately (its settings files, saved provider keys) is private on
#   Windows, where there are no permission bits: no entry of the file's or its folder's access
#   list lets everyone, every user or every signed-in user in (SIDs WD, BU and AU, as SDDL names
#   them in any language of Windows). The tests that check 0600 and 0700 elsewhere skip that
#   check on Windows; this is its Windows form.
# Used by: pytest (scripts/run_tests.py collects it). Windows only.

from __future__ import annotations

import re
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows access lists")

# Everyone, BUILTIN\Users, NT AUTHORITY\Authenticated Users.
BROAD = ("WD", "BU", "AU")


def _broad_allows(path) -> list[str]:
    from harness.runtime import windows_sandbox

    sddl = windows_sandbox.dacl_sddl(str(path))
    # Allow entries: (A;flags;rights;;;SID).
    return [m.group(0) for m in re.finditer(r"\(A;[^;]*;[^;]*;[^;]*;[^;]*;([^)]*)\)", sddl)
            if m.group(1) in BROAD]


def test_a_settings_file_and_its_folder_let_no_one_else_in(tmp_path):
    from harness.runtime import private_json

    path = tmp_path / "config" / "settings.json"
    path.parent.mkdir()
    private_json.write_json(path, {"secret": "x"})
    assert _broad_allows(path) == [] and _broad_allows(path.parent) == []


def test_a_home_made_where_every_user_may_read_still_lets_no_one_else_in(tmp_path, monkeypatch):
    # As on a drive's root (C:\haskap), where every signed-in user may read and change what is
    # made: Haskap's home is made owner-only there, and what it writes inside inherits that.
    import subprocess

    from harness.runtime import private_json, root_move

    open_place = tmp_path / "open"
    open_place.mkdir()
    subprocess.run(["icacls", str(open_place), "/grant", "*S-1-5-11:(OI)(CI)(M)", "/Q"],
                   check=True, capture_output=True)
    assert _broad_allows(open_place)                   # the place itself lets users in
    monkeypatch.setenv("HASKAP_HOME", str(open_place / "home"))
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    home = root_move.ensure_home()
    assert home is not None
    secret = home / "config" / "keys.json"
    private_json.write_json(secret, {"k": "v"})
    for p in (home, home / "config", secret):
        assert _broad_allows(p) == [], p


def test_saved_provider_keys_let_no_one_else_in():
    from harness.runtime import provider_keys

    provider_keys.save("openrouter", "sk-or-test-not-a-real-key")
    path = provider_keys.provider_keys_path()
    assert path.is_file()
    assert _broad_allows(path) == [] and _broad_allows(path.parent) == []
