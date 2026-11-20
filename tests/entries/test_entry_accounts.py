# tests/entries/test_entry_accounts.py
# Purpose: Checks the accounts catalog entries use themselves (harness.entries.accounts): saved in
#   a 0600 file in a 0700 settings folder, hidden from every sandbox, a required field missing
#   leaving it not connected, status never carrying a value (a masked tail for a secret), an
#   unknown account or field refused, Disconnect removing it, env_for handing a run only the
#   connected accounts its manifest declares, the manifest refusing an unknown account, and the
#   Settings routes answering the same. Every token here is a stand-in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import stat
from types import SimpleNamespace

import pytest

from harness.entries import accounts

STANDIN = "stand-in-token-0123456789"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    return tmp_path / "config" / "entry-accounts.json"


def test_an_account_is_saved_privately_and_connected_only_when_complete(store):
    assert not accounts.connected("telegram")
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": STANDIN})
    assert not accounts.connected("telegram")
    accounts.save("telegram", {"TELEGRAM_ALLOWED_USERS": "12345"})
    assert accounts.connected("telegram")
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.parent.stat().st_mode) == 0o700
    (tg,) = accounts.status(["telegram"])
    text = json.dumps(tg, ensure_ascii=False)
    assert tg["connected"] and STANDIN not in text and "…6789" in text
    assert {f["env"]: f["masked"] for f in tg["fields"]}["TELEGRAM_ALLOWED_USERS"] == "12345"


def test_unknown_accounts_and_fields_are_refused_and_disconnect_removes(store):
    with pytest.raises(ValueError):
        accounts.save("nope", {"X": "y"})
    with pytest.raises(ValueError):
        accounts.save("fal", {"OPENAI_API_KEY": STANDIN})
    accounts.save("fal", {"FAL_KEY": STANDIN})
    assert accounts.connected("fal") and accounts.disconnect("fal")
    assert not accounts.connected("fal") and not accounts.disconnect("fal")
    accounts.save("fal", {"FAL_KEY": STANDIN})
    accounts.save("fal", {"FAL_KEY": ""})
    assert not accounts.connected("fal")


def test_a_run_gets_only_the_connected_accounts_its_manifest_declares(store):
    accounts.save("fal", {"FAL_KEY": STANDIN})
    accounts.save("discord", {"DISCORD_BOT_TOKEN": STANDIN})    # incomplete
    accounts.save("slack", {"SLACK_BOT_TOKEN": STANDIN, "SLACK_APP_TOKEN": STANDIN,
                            "SLACK_ALLOWED_USERS": "U1"})
    m = SimpleNamespace(accounts=("fal", "discord"))
    assert accounts.env_for(m) == {"FAL_KEY": STANDIN}
    assert accounts.env_for(SimpleNamespace(accounts=())) == {}


def test_the_store_is_hidden_from_every_sandbox(store):
    from harness.runtime import sandbox

    assert store in sandbox.secret_paths()


def test_a_manifest_names_only_known_accounts():
    from harness.entries import registry

    m = registry.get("hermes-agent").manifest
    assert set(m.accounts) <= set(accounts.ACCOUNTS)
    with pytest.raises(ValueError):
        m.model_validate({**m.model_dump(by_alias=True), "accounts": ["nope"]})


class _Handler:
    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


def test_the_settings_routes_never_send_a_value_back(store):
    from harness.ui import entry_accounts_routes as r

    h = _Handler()
    assert r.post(h, "/api/entry-accounts/fal", {"values": {"FAL_KEY": STANDIN}})
    assert h.out[0] == 200 and h.out[1]["account"]["connected"]
    assert STANDIN not in json.dumps(h.out)
    assert r.get(h, "/api/entry-accounts", {}) and STANDIN not in json.dumps(h.out)
    assert r.post(h, "/api/entry-accounts/fal", {"values": {"NOPE": "x"}}) and h.out[0] == 400
    assert r.post(h, "/api/entry-accounts/zzz", {"values": {}}) and h.out[0] == 404
    assert r.post(h, "/api/entry-accounts/fal/disconnect", {}) and not h.out[1]["account"][
        "connected"]
