# tests/entries/test_entry_accounts.py
# Purpose: Checks the accounts catalog entries use themselves (harness.entries.accounts): saved in
#   a 0600 file in a 0700 settings folder, hidden from every sandbox, a required field missing
#   leaving it not connected, status never carrying a value (a masked tail for a secret), an
#   unknown account or field refused, Disconnect removing it, env_for handing a run only the
#   connected accounts its manifest declares, the manifest refusing an unknown account, and the
#   Settings routes answering the same; a database server's certificate trusted by its
#   fingerprint for the host:port its account names alone (never a field), its routes looking it
#   up, trusting and forgetting it, and only with the owner's session from the same site. Every
#   token here is a stand-in. An account's file field reaches a run as a private file holding
#   its text exactly.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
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
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(store.stat().st_mode) == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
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


# An account's file field is given to a run as a private file holding its text exactly: its
# line ends as saved (never Windows' \r\n), so a PEM reader that looks for "...-----\n"
# (promptfoo's SharePoint sign-in) finds the certificate.
def test_an_accounts_file_is_written_with_its_text_exactly(tmp_path, monkeypatch):
    from harness.entries import run

    pem = "-----BEGIN PRIVATE KEY-----\nAAA\n-----END PRIVATE KEY-----\n" \
          "-----BEGIN CERTIFICATE-----\nBBB\n-----END CERTIFICATE-----\n"
    monkeypatch.setattr(accounts, "files_for", lambda m: {"SHAREPOINT_CERT_PATH": pem,
                                                          "GOOGLE_APPLICATION_CREDENTIALS": "{}"})
    out = run._write_account_files(SimpleNamespace(), None, tmp_path)
    assert out["SHAREPOINT_CERT_PATH"].name == "sharepoint_cert_path.pem"
    assert out["SHAREPOINT_CERT_PATH"].read_bytes() == pem.encode()
    assert out["GOOGLE_APPLICATION_CREDENTIALS"].read_bytes() == b"{}"
    assert all(p.parent == (tmp_path / "account-files").resolve() for p in out.values())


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
    # A field for a sum of money takes no other words.
    assert r.post(h, "/api/entry-accounts/dataforseo", {"values": {"DATAFORSEO_DAILY_LIMIT": "ten"}})
    assert h.out[0] == 400 and "enter a number" in h.out[1]["error"]
    assert r.post(h, "/api/entry-accounts/fal/disconnect", {}) and not h.out[1]["account"][
        "connected"]


FP = "0123456789abcdef" * 4


# A database server's certificate trusted by its fingerprint: kept with the account for the
# host:port its settings name (only while they name it), never a field a paste or a run sets or
# is given, forgotten with Forget, a change of its server or Disconnect.
def test_a_database_servers_certificate_is_trusted_for_its_host_and_port_alone(store):
    accounts.save("postgres", {"PGHOST": "DB.example.org.", "PGUSER": "me",
                               "PGPASSWORD": STANDIN})
    (pg,) = accounts.status(["postgres"])
    assert pg["certificate"] == {"where": "db.example.org:5432", "trusted": ""}
    (fal,) = accounts.status(["fal"])
    assert fal["certificate"] is None and not accounts.pinnable("fal")
    # Never set as a field (a paste, a run's settings).
    with pytest.raises(ValueError):
        accounts.save("postgres", {"_tls_pin": FP})
    with pytest.raises(ValueError):
        accounts.trust_certificate("fal", "x:1", FP)
    with pytest.raises(ValueError):
        accounts.trust_certificate("postgres", "db.example.org:5433", FP)
    with pytest.raises(ValueError):
        accounts.trust_certificate("postgres", "db.example.org:5432", FP[:-2])
    accounts.trust_certificate("postgres", "db.example.org:5432", FP.upper())
    assert accounts.tls_pin("postgres") == ("db.example.org:5432", FP)
    (pg,) = accounts.status(["postgres"])
    assert pg["certificate"]["trusted"] == ":".join(FP[i:i + 2] for i in range(0, 64, 2)).upper()
    assert FP not in json.dumps(accounts.env_for(SimpleNamespace(accounts=("postgres",))))
    # Another port: not that server's certificate any more.
    accounts.save("postgres", {"PGPORT": "5433"})
    assert accounts.tls_pin("postgres") == ()
    assert "_tls_pin" not in json.loads(store.read_text(encoding="utf-8"))["accounts"]["postgres"]
    accounts.trust_certificate("postgres", "db.example.org:5433", FP)
    assert accounts.forget_certificate("postgres") and accounts.tls_pin("postgres") == ()
    accounts.trust_certificate("postgres", "db.example.org:5433", FP)
    accounts.disconnect("postgres")
    assert accounts.tls_pin("postgres") == ()


# The Settings routes look up the certificate the server at the account's own host and port
# shows (as the key gate starts TLS with it: PostgreSQL's SSLRequest, MySQL's SSL request), its
# whole fingerprint; trust it only with that host:port and a fingerprint; and forget it. Only a
# database account has them.
@pytest.mark.parametrize("protocol", ["postgres", "mysql", "postgres-no-tls"])
def test_the_certificate_routes_look_up_trust_and_forget(store, tmp_path, monkeypatch, protocol):
    from harness.entries import intercept
    from harness.ui import entry_accounts_routes as r
    from tests.entries.test_machine_keys import _db_sha256, _mysql_server, _pg_server

    if protocol == "mysql":
        srv, _got, _tls = _mysql_server(lambda read, send: read(), tmp_path)
        accounts.save("mysql", {"MYSQL_HOST": "127.0.0.1", "MYSQL_USER": "me",
                                "MYSQL_TCP_PORT": str(srv.getsockname()[1])})
    else:
        srv, _got, _tls = _pg_server(3, None if protocol.endswith("no-tls") else tmp_path)
        accounts.save("postgres", {"PGHOST": "127.0.0.1", "PGUSER": "me",
                                   "PGPORT": str(srv.getsockname()[1])})
    aid = protocol.split("-")[0]
    where = f"127.0.0.1:{srv.getsockname()[1]}"
    # (This computer's authorities: the stand-in's own, its certificate for another name.)
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE",
                        str(tmp_path / "db-ca.pem") if protocol != "postgres-no-tls" else None)
    h = _Handler()
    try:
        assert r.post(h, f"/api/entry-accounts/{aid}/certificate", {})
    finally:
        srv.close()
    if protocol.endswith("no-tls"):
        assert h.out[0] == 409 and "does not take TLS" in h.out[1]["error"], h.out
        return
    assert h.out[0] == 200, h.out
    got = h.out[1]
    fp = _db_sha256(tmp_path)
    shown = ":".join(fp[i:i + 2] for i in range(0, 64, 2)).upper()
    assert got["sha256"] == shown and got["where"] == where and got["checked"] is False
    assert "db.example.org" in got["subject"] and got["not_after"]
    assert accounts.tls_pin(aid) == ()
    assert r.post(h, f"/api/entry-accounts/{aid}/trust", {"where": where, "sha256": "x"})
    assert h.out[0] == 400
    assert r.post(h, f"/api/entry-accounts/{aid}/trust", {"where": "elsewhere:1", "sha256": shown})
    assert h.out[0] == 409 and accounts.tls_pin(aid) == ()
    assert r.post(h, f"/api/entry-accounts/{aid}/trust", {"where": where, "sha256": shown})
    assert h.out[0] == 200 and h.out[1]["account"]["certificate"]["trusted"] == shown
    assert accounts.tls_pin(aid) == (where, fp)
    assert r.post(h, f"/api/entry-accounts/{aid}/forget", {})
    assert h.out[0] == 200 and h.out[1]["account"]["certificate"]["trusted"] == ""
    assert r.post(h, "/api/entry-accounts/fal/trust", {"where": where, "sha256": shown})
    assert h.out[0] == 404


# Trusting a server's certificate is the owner's alone, from the page: without the owner's
# session, or posted from another site, it is refused and nothing is kept.
def test_trusting_a_certificate_takes_the_owners_session_and_the_same_site(journey, store):
    import urllib.error
    import urllib.request

    accounts.save("postgres", {"PGHOST": "db.example.org", "PGUSER": "me"})
    body = json.dumps({"where": "db.example.org:5432", "sha256": FP}).encode()

    def post(headers):
        req = urllib.request.Request(journey["base"] + "/api/entry-accounts/postgres/trust",
                                     data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as got:
                return got.status
        except urllib.error.HTTPError as exc:
            return exc.code

    assert post({"Content-Type": "application/json"}) == 401
    assert post({"Content-Type": "application/json", "X-Haskap-Session": "not-a-session"}) == 401
    assert post({"Content-Type": "text/plain;charset=UTF-8", "Origin": "https://evil.example",
                 "X-Haskap-Session": journey["session"]}) == 403
    assert accounts.tls_pin("postgres") == ()
    assert post({"Content-Type": "application/json", "X-Haskap-Session": journey["session"]}) \
        == 200
    assert accounts.tls_pin("postgres") == ("db.example.org:5432", FP)
