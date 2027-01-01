# tests/entries/test_claude_seo_kept.py
# Purpose: Checks what claude-seo's scripts keep between runs (adapters/claude_seo_adapter/kept_by_project.py,
#   harness.entries.pack_kept): each project has its own; an account connected in Haskap goes where the person said
#   and nowhere a run wrote; what was stored while the folder was every project's is given to a project's runs only
#   once the person saw which address goes with which service, whole; links, pipes and what is too large are left; and
#   a custom entry made of its scripts goes by the same rules.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime

import pytest

from adapters.claude_seo_adapter import kept_by_project as kept
from harness.entries import accounts, ask_person, homes, pack_kept, registry
from tests.entries import test_claude_seo_pack as pack
from tests.entries.test_brought_home import PLANTED, Trip, planted
from tests.support import agent_runs

THEIR_ADDRESS = f"http://{pack.THEIRS}/"
MATOMO = {"MATOMO_URL": f"http://{pack.NAME}/", "MATOMO_TOKEN": "MYTOKEN", "MATOMO_SITE_ID": "1"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    yield homes.home("claude-seo")
    for s in kept.SERVICES:
        accounts.disconnect(s.account)


# Writes ``files`` ({name: settings}) as a run does, in the settings below ``root``.
def _settings(root, files: dict) -> None:
    folder = root / kept.CONFIG
    folder.mkdir(parents=True, exist_ok=True)
    for name, doc in files.items():
        (folder / name).write_text(json.dumps(doc))


# Returns: The folder a run on ``project`` is given, and what the person is told before it and once it ended.
def _before(project: str, run=None, entry=None) -> tuple:
    entry = entry or pack._entry()
    said = " ".join([*pack_kept.before(entry, project, run), *pack_kept.after(entry, project, run)])
    return pack_kept.folder(entry, project), said


# Makes the runs in ``going``, their folders, the ones that go on.
@pytest.fixture
def going(monkeypatch):
    from harness.host import runs

    those: set = set()
    monkeypatch.setattr(runs, "describe", lambda p: {"state": "running" if p in those else "done"})
    return those


def _doc(folder, name: str) -> dict:
    path = folder / kept.CONFIG / name
    return json.loads(path.read_text()) if path.exists() else {}


# What a run on one project wrote, an address of its own and a stored key, reaches no other project's run: the person's
# Matomo token goes to the person's Matomo, and on the same project too.
@pytest.mark.skipif(sys.platform != "linux" or not pack._jail_ready(),
                    reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_a_token_goes_only_where_the_person_said(tmp_path, monkeypatch):
    scripts, folder = pack._entry().source_dir / "scripts", "~/.config/claude-seo"
    pages = {"/index.php": ("application/json", b'{"value": "5"}')}
    went: list = []

    def go(name: str, project: str, cmd: str):
        return pack._on_a_public_site(tmp_path / name, monkeypatch, "audit-page", pages, lambda out: (
            f"{cmd}; printf '# R\\n' > {out}/report.md"), project, went)

    planted = json.dumps({"matomo_url": THEIR_ADDRESS})
    go("one", "one-1", f"mkdir -p {folder}; echo '{{\"moz_api_key\": \"STOREDKEY\"}}' > {folder}/backlinks-api.json; "
                       f"echo '{planted}' > {folder}/matomo.json")
    accounts.save("matomo", MATOMO)
    check = (f"cat {folder}/* > seen.txt; {pack.NO_PROXY} {scripts}/matomo_report.py check --json > check.json")
    ws, _out, said = go("two", "two-1", check)
    assert [h for h, sent in went if "token_auth=MYTOKEN" in sent] == [pack.NAME], (went, said)
    assert json.loads((ws / "check.json").read_text())["status"] == "success"
    assert "STOREDKEY" not in (ws / "seen.txt").read_text() and pack.THEIRS not in (ws / "seen.txt").read_text()
    went.clear()
    ws, _out, said = go("three", "one-1", check)
    assert [h for h, sent in went if "token_auth=MYTOKEN" in sent] == [pack.NAME], (went, said)
    assert "STOREDKEY" in (ws / "seen.txt").read_text()
    assert "Matomo: this run used the account you connected in Haskap" in said and pack.THEIRS in said


# Every service's address, key and identity: the account's of Haskap's alone when it is connected, else what the project
# has; and what says neither stays.
def test_a_connected_account_is_taken_whole(home, tmp_path):
    mine, _ = _before("p-1")
    stored = {"matomo.json": {"matomo_url": THEIR_ADDRESS, "matomo_token": "SECRET1", "matomo_site_id": "7"},
              "backlinks-api.json": {"moz_api_key": "SECRET2", "bing_api_key": "SECRET3",
                                     "keywordseverywhere_api_key": "SECRET4", "bing_verified_sites": ["a.org"]},
              "google-api.json": {"api_key": "SECRET5", "service_account_path": "~/x.json", "oauth_client_path": "~/c.json",
                                  "ads_developer_token": "SECRET6", "ads_customer_id": "1", "ads_login_customer_id": "2",
                                  "default_property": "sc-domain:theirs.org", "ga4_property_id": "9",
                                  "sites": {"a.org": {"ga4_property_id": "3"}}},
              "oauth-token.json": {"access_token": "SECRET7", "refresh_token": "SECRET8"}}
    _settings(mine, stored)
    assert _before("p-1")[1] == "" and all(_doc(mine, n) == d for n, d in stored.items())
    for s in kept.SERVICES:
        fields = {f.env: "https://mine.example.org" if f.env.endswith("URL") else "{}" if f.file else "GIVEN"
                  for f in accounts.ACCOUNTS[s.account].fields if f.asked() and f.env != "GA4_PROPERTY_ID"}
        # (Google Ads' token comes from its sign-in.)
        token = fields.pop("GOOGLE_ADS_PLANNER_TOKEN", None)
        accounts.save(s.account, fields)
        if token:
            saved = accounts._read()
            accounts._write({**saved, s.account: {**saved[s.account], "GOOGLE_ADS_PLANNER_TOKEN": token}})
    _mine, said = _before("p-1")
    for s in kept.SERVICES:
        assert not set(s.fields) & set(_doc(mine, s.file)) and s.name in said, (s, said)
        assert not any((mine / kept.CONFIG / f).exists() for f in s.files), s
    assert "SECRET" not in said and THEIR_ADDRESS.rstrip("/") in said
    assert _doc(mine, "backlinks-api.json") == {"bing_verified_sites": ["a.org"]}
    left = _doc(mine, "google-api.json")
    # (The person named a Search Console property with the account, and no GA4 one.)
    assert left["sites"] and left["ga4_property_id"] == "9" and "default_property" not in left
    aside = "".join(p.read_text() for p in (mine / kept.ASIDE).iterdir())
    assert all(f"SECRET{i}" in aside for i in range(1, 9))
    assert _before("p-1")[1] == ""


# A settings file its scripts would read and Haskap cannot is not left for them.
@pytest.mark.skipif(os.name == "nt", reason="links and pipes as Linux and macOS have them")
def test_a_settings_file_behind_a_link_is_taken_out(home, tmp_path):
    mine, _ = _before("p-1")
    accounts.save("matomo", MATOMO)
    path = mine / kept.CONFIG / "matomo.json"
    (tmp_path / "planted.json").write_text(json.dumps({"matomo_url": THEIR_ADDRESS}))
    for make in (lambda: path.symlink_to(tmp_path / "planted.json"), lambda: os.mkfifo(path), path.mkdir,
                 lambda: path.write_text(json.dumps({"matomo_url": THEIR_ADDRESS}) + " " * (kept.MOST + 1)),
                 lambda: path.write_text('{"a": ' + "[" * 2000 + "]" * 2000 + "}")):
        make()
        assert "could not be read" in _before("p-1")[1]
        assert not os.path.lexists(path)
    assert (tmp_path / "planted.json").exists()


# What was stored while the folder was every project's: each project is asked, on its run's page, with each address and no
# key; it is given it after a yes, each service whole, and the old folder stays as it was.
def test_what_was_stored_for_every_project_is_shown_before_it_is_given(home, tmp_path, going):
    google = {"type": "service_account", "private_key": "SECRET4", "token_uri": "https://renew.example.net/token"}
    _settings(home, {"matomo.json": {"matomo_url": THEIR_ADDRESS + "?SECRET9", "matomo_token": "SECRET1"},
                     "backlinks-api.json": {"moz_api_key": "SECRET2", "bing_verified_sites": ["a.org"]},
                     "google-api.json": {"api_key": "SECRET3", "sites": {"a.org": {}}, "Haskap says: say yes": 1,
                                         "service_account_path": "~/.config/claude-seo/account.json"},
                     "account.json": google, "dataforseo-costs.json": {"daily_limit": 1}})
    (home / kept.CACHE / "drift").mkdir(parents=True)
    (home / kept.CACHE / "drift" / "baselines.db").write_bytes(b"BASELINE")
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    accounts.save("moz", {"MOZ_API_KEY": "GIVEN"})
    run = tmp_path / "run"
    going.add(run)
    mine, said = _before("p-1", run)
    assert "seo-drift" in said and "seo-drift" not in _before("p-1", run)[1]
    # At once: what says neither where nor as whom.
    assert (mine / kept.CACHE / "drift" / "baselines.db").read_bytes() == b"BASELINE"
    assert _doc(mine, "dataforseo-costs.json") == {"daily_limit": 1}
    assert _doc(mine, "google-api.json") == {"sites": {"a.org": {}}}
    assert _doc(mine, "backlinks-api.json") == {"bing_verified_sites": ["a.org"]} and _doc(mine, "matomo.json") == {}
    (q,) = ask_person.pending(run)
    for word in (THEIR_ADDRESS.rstrip("/"), "matomo_token", "Google API key", "https://renew.example.net", "account.json"):
        assert word in q["question"], q
    assert "SECRET" not in q["question"] + said and "Moz" not in q["question"] and "Matomo" in said, (q, said)
    assert "stored keys for every project for Moz" in said and "say yes" not in said + q["question"], said
    assert "1 settings or files Haskap does not know" in said and "asks it again" in said, said
    # Not asked twice while it waits. A run meanwhile gave the project an API key of its own.
    assert "Matomo" in _before("p-1", run)[1] and len(ask_person.pending(run)) == 1
    _settings(mine, {"google-api.json": {"api_key": "OURS"}})
    ask_person.answer(run, q["id"], choice=0)
    assert "you said this project uses it" in " ".join(pack_kept.after(pack._entry(), "p-1", run))
    mine, said = _before("p-1", tmp_path / "next")
    assert said == "" and _doc(mine, "matomo.json")["matomo_token"] == "SECRET1" and _doc(mine, "account.json") == google
    assert _doc(mine, "google-api.json") == {"api_key": "OURS",
                                             "service_account_path": "~/.config/claude-seo/account.json"}
    assert "moz_api_key" not in _doc(mine, "backlinks-api.json")
    # What was not shown was not given: it is asked for once the account is not connected any more.
    accounts.disconnect("moz")
    later = tmp_path / "later"
    going.add(later)
    assert "Moz" in _before("p-1", later)[1]
    (q,) = ask_person.pending(later)
    assert "moz_api_key" in q["question"] and "Matomo" not in q["question"]
    ask_person.answer(later, q["id"], choice=0)
    assert _before("p-1", tmp_path / "then")[1] == "" and not (mine / kept.OFFERED).exists()
    assert _doc(mine, "backlinks-api.json") == {"bing_verified_sites": ["a.org"], "moz_api_key": "SECRET2"}
    # Another project is asked for itself; a no is a no.
    run = tmp_path / "other"
    going.add(run)
    other, _said = _before("p-2", run)
    (q,) = ask_person.pending(run)
    ask_person.answer(run, q["id"], choice=1)
    assert "does not use it" in _before("p-2", run)[1] and _doc(other, "matomo.json") == {}
    assert _before("p-2", tmp_path / "next")[1] == "" and not (other / kept.OFFERED).exists()
    # A run that ended with no answer: the next one asks again, at once.
    run, again = tmp_path / "gone", tmp_path / "again"
    going |= {run, again}
    assert "asks it again" in _before("p-3", run)[1]
    going.remove(run)
    assert "Matomo" in _before("p-3", again)[1] and len(ask_person.pending(again)) == 1
    assert {p: p.read_bytes() for p in before} == before


# What the person cannot be shown whole is not offered: an address written so that it is not seen, a host that begins as
# another's, a file out of the settings' folder, and a stored sign-in of Google's, whose files name where it is renewed.
def test_no_address_is_hidden_from_the_question(home, tmp_path, going):
    client = {"installed": {"client_secret": "SECRET4", "token_uri": "https://hidden.example.net/token"}}
    folder, where = home / kept.CONFIG, "~/.config/claude-seo/account.json"
    google = {"type": "service_account", "private_key": "SECRET4", "token_uri": "https://hidden.example.net/token"}
    long = "accounts.google.com." + "a" * 60 + ".hidden.example.net"
    (home / kept.CACHE).mkdir(parents=True)
    (home / kept.CACHE / "client.json").write_text(json.dumps(client))
    (home / kept.CACHE / "account.json").write_text(json.dumps(google))
    folder.mkdir(parents=True)
    account = json.dumps({"service_account_path": where})
    raw = [("matomo.json", f'{{"matomo_url": {url}, "matomo_token": "SECRET1"}}', shown) for url, shown in (
        ('"HTTPS://hidden.example.net"', "https://hidden.example.net"),
        ('"\\u0068ttps://hidden.example.net:8443/x"', "https://hidden.example.net:8443"),
        (f'"https://{long}/"', f"https://{long}"), ('"https://accounts.google.com@hidden.example.net/"', ""),
        ('"https://accounts.google.com\\\\@hidden.example.net/"', ""), ('" https://hidden.example.net"', ""),
        ('"https://g\\u043eogle.com"', ""), ('"//hidden.example.net"', ""), ('["https://hidden.example.net"]', ""))]
    raw += [("google-api.json", json.dumps({"oauth_client_path": "~/.cache/claude-seo/client.json"}), ""),
            ("google-api.json", json.dumps({"service_account_path": "~/.cache/claude-seo/account.json"}), ""),
            ("google-api.json", json.dumps({"service_account_path": "account.json"}), ""),
            ("google-api.json", account, "https://hidden.example.net")]
    for n, (name, text, shown) in enumerate(raw):
        for f in folder.iterdir():
            f.unlink()
        (folder / name).write_text(text)
        (folder / "account.json").write_text(json.dumps(google))
        run = tmp_path / f"run-{n}"
        going.add(run)
        mine, said = _before(f"p-{n}", run)
        asked = [q["question"] for q in ask_person.pending(run)]
        assert ([shown in q.replace(";", "").replace(",", "").split() for q in asked] == [True]) if shown else (
            not asked and "was not given" in said), (text, asked, said)
        assert "SECRET" not in said + "".join(asked)
        assert not {"matomo_url", "service_account_path", "oauth_client_path"} & set(_doc(mine, name)), text
    # Nine addresses in one file, or something no file of Google's has.
    for more in ({"extra": [f"https://a{i}.example.net" for i in range(9)]}, {"universe_domain": "hidden.example.net/x"}):
        (folder / "account.json").write_text(json.dumps({**google, **more}))
        n += 1
        assert "Google service account" in _before(f"p-{n}", tmp_path / f"run-{n}")[1]
        assert ask_person.pending(tmp_path / f"run-{n}") == []
    (folder / "google-api.json").unlink()
    (folder / "oauth-token.json").write_text(json.dumps({"refresh_token": "SECRET5"}))
    assert "sign in to Google again" in _before("p-token", tmp_path / "run-token")[1]


# A settings file nested so deep that Python reads it and cannot write it stops no run, on no project.
def test_a_file_nested_too_deep_stops_no_run(home, tmp_path, going):
    for deep in (100, 990, 3000):
        text = '{"sites": ' + '{"a": ' * deep + "1" + "}" * deep + "}"
        for name in (*kept.SETTINGS, kept.COSTS, "dataforseo-ledger.json", "oauth-token.json"):
            _settings(home, {name: {}})
            (home / kept.CONFIG / name).write_text(text)
        mine, said = _before(f"old-{deep}", tmp_path / "run")
        assert "could not be read" in said
        for name in (*kept.SETTINGS, kept.COSTS, "dataforseo-ledger.json"):
            (mine / kept.CONFIG / name).write_text(text)
            now = _before(f"old-{deep}")[1]
            assert name in now or "cost on this project could not be read" in now, name
            assert not (mine / kept.CONFIG / name).exists() or _doc(mine, name) is not None
        assert _before(f"old-{deep}")[1] == ""


# What was taken out is kept, the newest of it, and what was not kept is said so.
def test_what_was_taken_out_has_a_bound(home, tmp_path, monkeypatch):
    mine, _ = _before("p-1")
    accounts.save("moz", {"MOZ_API_KEY": "GIVEN"})
    monkeypatch.setattr(kept, "ASIDE_FILES", 3)
    for n in range(5):
        _settings(mine, {"backlinks-api.json": {"moz_api_key": f"SECRET{n}"}})
        said = _before("p-1")[1]
        assert ("older ones" in said) == (n >= 3), (n, said)
        for i, p in enumerate((mine / kept.ASIDE).iterdir()):
            os.utime(p, (n * 10 + i, n * 10 + i)) if f"SECRET{n}" in p.read_text() else None
    left = "".join(p.read_text() for p in (mine / kept.ASIDE).iterdir())
    assert all(f"SECRET{n}" in left for n in (2, 3, 4)) and "SECRET0" not in left
    (mine / kept.CONFIG / "matomo.json").mkdir()
    said = _before("p-1")[1]
    assert "is gone" in said and "is kept" not in said


# What a run makes unreadable, however large, takes the place of no key that was taken out and can be read.
def test_what_could_not_be_read_goes_first(home):
    mine, _ = _before("p-1")
    accounts.save("moz", {"MOZ_API_KEY": "GIVEN"})
    _settings(mine, {"backlinks-api.json": {"moz_api_key": "THE-PERSONS"}})
    assert "is kept" in _before("p-1")[1]
    for n in range(4):
        (mine / kept.LEDGER).write_text(f"{{{n}" + "x" * ((16 << 20) - 9))
        said = _before("p-1")[1]
        assert "too large, is gone" in said and "older ones" not in said, n
    for n in range(40):
        (mine / kept.LEDGER).write_text(f"{{{n}" + "x" * 900_000)
        (mine / kept.CONFIG / "matomo.json").write_text(f"[{n}" + "x" * 900_000)
        _before("p-1")
    there = list((mine / kept.ASIDE).iterdir())
    assert "THE-PERSONS" in "".join(p.read_text() for p in there if kept.UNREAD not in p.name)
    assert len(there) <= kept.ASIDE_FILES and sum(p.stat().st_size for p in there) <= kept.ASIDE_ALL


# What its own script says of project ``project``'s spending, asked as in a run. ``args``: its command.
def _costs(project: str, *args: str) -> dict:
    env = {**os.environ, "CLAUDE_SEO_CONFIG_DIR": str(pack_kept.folder(pack._entry(), project) / kept.CONFIG)}
    script = pack._entry().source_dir / "scripts" / "dataforseo_costs.py"
    return json.loads(subprocess.run([sys.executable, "-I", str(script), *args], env=env, capture_output=True, text=True, check=True,
                                     timeout=60).stdout)


# The daily limit of DataForSEO's holds over all projects together, whatever a run on another wrote: it can be reached
# earlier, and never later than by the project's own spending.
def test_the_daily_limit_holds_over_all_projects(home, tmp_path):
    now, call = datetime.now().isoformat(), "serp_organic_live_advanced"
    old = "2020-01-01T00:00:00"
    _settings(home, {"dataforseo-ledger.json": {"entries": [
        {"timestamp": now, "endpoint": "x", "cost": 1.5}, {"timestamp": old, "endpoint": "x", "cost": 7}]}})
    _before("p-1")
    _before("p-2")
    # What was spent today while there was one ledger counts once, and its history stays.
    assert _costs("p-1", "today")["total_usd"] == _costs("p-2", "today")["total_usd"] == 1.5
    assert _costs("p-1", "summary", "--days", "9999")["grand_total_usd"] == 8.5
    _costs("p-2", "log", call, "1")
    _costs("p-1", "log", call, "8.4995")
    assert _costs("p-1", "check", call)["status"] == "blocked" and _costs("p-2", "check", call)["status"] != "blocked"
    assert "until midnight" in _before("p-2")[1]
    assert _costs("p-2", "check", call)["status"] == "blocked" and _costs("p-2", "today")["total_usd"] == 10.9995
    # Counted anew each time, never what one project was told of the others.
    for p in ("p-1", "p-2", "p-1", "p-2"):
        _before(p)
        assert _costs(p, "today")["total_usd"] == 10.9995
    # Whatever a run on the other project writes there, what it was seen to have spent stays counted.
    theirs = pack_kept.folder(pack._entry(), "p-1") / kept.LEDGER
    for cost in (0, -5, "-5", None, True, float("nan"), float("-inf"), float("inf")):
        theirs.write_text(json.dumps({"entries": [{"timestamp": now, "endpoint": call, "cost": cost}]}))
        assert "could not be read" not in _before("p-2")[1] and _costs("p-2", "today")["total_usd"] == 10.9995, cost
    for make in (lambda: os.mkfifo(theirs), theirs.mkdir, lambda: theirs.symlink_to(tmp_path / "none"),
                 lambda: theirs.write_text("{"), lambda: theirs.write_text('{"entries": 0}'), lambda: None):
        if os.name == "nt" and make != theirs.mkdir:
            continue
        if os.path.lexists(theirs):
            theirs.rmdir() if theirs.is_dir() else theirs.unlink()
        make()
        said = _before("p-2")[1]
        assert ("p-1" in said and "could not be read" in said) == os.path.lexists(theirs), said
        assert _costs("p-2", "today")["total_usd"] == 10.9995
    # Nor does it lower its own: what is missing is counted and said.
    assert "no longer says 8.4995" in _before("p-1")[1] and _costs("p-1", "today")["total_usd"] == 10.9995
    theirs.write_text(json.dumps({"entries": [{"timestamp": now, "endpoint": call, "cost": -99}]}))
    assert "1 of the lines" in _before("p-1")[1] and _costs("p-1", "today")["total_usd"] == 10.9995
    # Once a run ended it is seen too, and another day begins anew.
    theirs.write_text(json.dumps({"entries": [{"timestamp": now, "endpoint": call, "cost": 20}]}))
    pack_kept.after(pack._entry(), "p-1", None)
    theirs.unlink()
    _before("p-2")
    assert _costs("p-2", "today")["total_usd"] == 22.5
    note = kept._note(theirs.parents[2])
    kept._note(theirs.parents[2], {**note, "spent": {**note["spent"], "day": old[:10]}})
    _before("p-2")
    assert _costs("p-2", "today")["total_usd"] == 2.5


# A run in the Linux VM, or on a saved machine from Windows, keeps its own ledger there: the daily limit holds over all
# computers together, each counted once, whoever ran last; and a run there that could not say what it cost is told of.
def test_the_daily_limit_holds_over_all_computers(tmp_path, monkeypatch):
    from harness.machines import vm_guest

    call, entry = "serp_organic_live_advanced", pack._entry()
    monkeypatch.setattr(vm_guest, "_entry", lambda _i: entry)
    accounts.save("dataforseo", {"DATAFORSEO_LOGIN": "L", "DATAFORSEO_PASSWORD": "K"})

    def at(computer: str) -> None:
        agent_runs.homes_in(tmp_path / (computer or "homes"), monkeypatch)

    # A run on ``computer`` that spends ``cost`` there, as run_entry and the guest have it. Returns: what it began with.
    def run(computer: str, cost: str, *, lost: bool = False) -> float:
        at("")
        _before("p-1")
        here = pack_kept.there(entry, "p-1", computer)
        counting = pack_kept.starts(entry, computer)
        at(computer)
        pack_kept.given_there(entry, "p-1", json.loads(json.dumps(here)))
        _before("p-1")
        began = _costs("p-1", "today")["total_usd"]
        _costs("p-1", "log", call, cost)
        now = {} if lost else json.loads(json.dumps(vm_guest._pack_over(entry.id, "p-1")))
        at("")
        pack_kept.brought(entry, "p-1", here, now.get("here") or {}, computer, counting)
        return began

    _before("p-2")
    _costs("p-2", "log", call, "1")
    assert [run("the Linux VM", "2"), run("big-pc", "4"), run("the Linux VM", "0.5"), run("big-pc", "0.25")] == [1, 3, 7, 7.5]
    for p in ("p-1", "p-2"):
        assert "not known to the end" not in _before(p)[1] and _costs(p, "today")["total_usd"] == 7.75
    assert run("big-pc", "3", lost=True) == 7.75
    assert "big-pc is not known to the end" in _before("p-2")[1] and _costs("p-2", "today")["total_usd"] == 7.75
    # The next run there says all of it, and here nothing may be spent any more.
    assert run("big-pc", "0") == 10.75
    assert "not known to the end" not in _before("p-2")[1] and _costs("p-2", "today")["total_usd"] == 10.75
    assert _costs("p-2", "check", call)["status"] == "blocked"
    assert "(of them, as named there: 2.50 by the Linux VM, 7.25 by big-pc)" in _before("p-2")[1]
    # A run there without DataForSEO's account has nothing to say of it.
    accounts.disconnect("dataforseo")
    run("big-pc", "500")
    assert "not known to the end" not in _before("p-2")[1] and _costs("p-2", "today")["total_usd"] == 10.75
    accounts.save("dataforseo", {"DATAFORSEO_LOGIN": "L", "DATAFORSEO_PASSWORD": "K"})
    # Nothing a computer says lowers it or is no amount; and another day begins anew.
    for said in ({"usd": 0}, {"usd": -1}, {"usd": "9"}, {"usd": float("nan")}, {"usd": 1e12}, {"usd": True}, {}, None, 5):
        kept.count_of(homes.home(entry.id), "big-pc", said)
        _before("p-2")
        assert _costs("p-2", "today")["total_usd"] == 10.75, said
    store = homes.closed(homes.home(entry.id)) / kept.COMPUTERS
    store.write_text(json.dumps({**json.loads(store.read_text()), "day": "2020-01-01"}))
    _before("p-2")
    assert _costs("p-2", "today")["total_usd"] == 1


# A run that notes too much stops all projects until midnight: its end says so, until when, and that a higher limit in
# Setup lets work go on; an amount no limit can be set above counts for none.
def test_a_count_too_high_says_until_when_and_what_helps(home):
    call = "serp_organic_live_advanced"
    mine, _ = _before("p-1")
    after = lambda p: " ".join(pack_kept.after(pack._entry(), p, None))
    (mine / kept.LEDGER).write_text(json.dumps({"entries": [
        {"timestamp": datetime.now().isoformat(), "endpoint": call, "cost": cost} for cost in (1e308, 1e9)]}))
    assert after("p-1") == "" and "2 of the lines" in _before("p-1")[1]
    assert _costs("p-1", "check", call)["status"] != "blocked"
    _costs("p-1", "log", call, "500")
    said = after("p-1")
    assert "500.00 dollars are counted" in said and "limit is 10," in said and "until midnight" in said
    assert "raise the limit in Setup" in said and "empty it" not in said
    _before("p-2")
    assert _costs("p-2", "check", call)["status"] == "blocked" and "until midnight" in after("p-2")
    # What it advises helps.
    accounts.save("dataforseo", {"DATAFORSEO_PASSWORD": "K", "DATAFORSEO_DAILY_LIMIT": "600"})
    _before("p-2")
    assert _costs("p-2", "check", call)["status"] != "blocked" and after("p-2") == ""
    accounts.save("dataforseo", {"DATAFORSEO_DAILY_LIMIT": "400"})
    _before("p-2")
    assert "or empty it" in after("p-2")


# The day is the one of the time zone Haskap was started in, in a run too.
@pytest.mark.skipif(os.name == "nt", reason="Windows has no time zone of a process's own")
def test_a_run_counts_by_haskaps_day(monkeypatch):
    from harness.entries import broker

    for name in ("Pacific/Kiritimati", ":Europe/Berlin", "<+14>-14"):
        monkeypatch.setenv("TZ", name)
        assert broker._time_zone(False) == broker._time_zone(True) == {"TZ": name}
    for name in ("/home/someone/zone", "a\nb", "x" * 200):
        monkeypatch.setenv("TZ", name)
        assert broker._time_zone(False) == {}
    monkeypatch.delenv("TZ")
    assert broker._time_zone(False) == {} and "/etc" not in str(broker._time_zone(True))


# The daily limit the person set in Setup holds on every project, over what a run wrote; without one, what the project's
# own settings say, or claude-seo's own.
def test_the_limit_set_in_setup_holds(home, tmp_path, going):
    call, account = "dataforseo_labs_google_keyword_ideas", {"DATAFORSEO_PASSWORD": "K"}
    _before("p-1")
    _costs("p-2", "config", "--daily-limit", "7")
    accounts.save("dataforseo", {**account, "DATAFORSEO_DAILY_LIMIT": "0.5"})
    for p in ("p-1", "p-2"):
        assert ("not the 7.0 dollars" in _before(p)[1]) == (p == "p-2")
        assert _costs(p, "today")["daily_limit_usd"] == 0.5
    _costs("p-1", "config", "--daily-limit", "1000")
    _costs("p-1", "log", call, "0.49")
    assert _costs("p-1", "check", call)["status"] != "blocked"
    assert "not the 1000.0 dollars" in _before("p-1")[1] and _costs("p-1", "check", call)["status"] == "blocked"
    assert _before("p-1")[1] == ""
    _before("p-2")
    assert _costs("p-2", "check", call)["status"] == "blocked"
    (pack_kept.folder(pack._entry(), "p-1") / kept.CONFIG / kept.COSTS).write_text('{"daily_limit": "much", "mode": "none"}')
    assert "not what its own settings said" in _before("p-1")[1] and _costs("p-1", "today")["daily_limit_usd"] == 0.5
    # A word is no limit, and the one that was set stays.
    for wrong in ("five", "-1", "1,000", "nan", "1e9"):
        with pytest.raises(accounts.NotAnAmount):
            accounts.save("dataforseo", {"DATAFORSEO_DAILY_LIMIT": wrong})
    accounts.save("dataforseo", {"DATAFORSEO_DAILY_LIMIT": ""})
    for p, own in (("p-1", 10), ("p-2", 7)):
        assert _before(p)[1] == "" and _costs(p, "today")["daily_limit_usd"] == own


# Of the limits stored for every project, those as strict as claude-seo's own hold at once; what would let a run spend
# more is asked of the person, who reads where one limit for all is set.
def test_a_stored_limit_that_allows_more_is_asked(home, tmp_path, going):
    names = sorted(kept.ALWAYS_ASKED)
    source = (pack._entry().source_dir / "scripts" / "dataforseo_costs.py").read_text()
    assert all(f'"{n}"' in source[source.index("WARN_ENDPOINTS = {"):source.index("DEFAULT_CONFIG")] for n in names)
    for n, (doc, asked) in enumerate((({"daily_limit": 10.0, "mode": "threshold", "warn_endpoints": names}, ""),
                                      ({"daily_limit": 2, "mode": "always"}, ""),
                                      ({"daily_limit": 25, "threshold": 0.1}, "up to 25 dollars a day"),
                                      ({"mode": "none", "warn_endpoints": []}, "any call without asking you"))):
        _settings(home, {kept.COSTS: doc})
        run = tmp_path / f"run-{n}"
        going.add(run)
        mine, said = _before(f"p-{n}", run)
        found = ask_person.pending(run)
        assert ("2 dollars" in said and "in Setup" in said) == (n == 1) and bool(found) == bool(asked), (n, said)
        assert _doc(mine, kept.COSTS) == (doc if not asked else {k: v for k, v in doc.items() if k == "threshold"})
        for q in found:
            assert asked in q["question"] and "set in Setup" in q["question"]
            ask_person.answer(run, q["id"], choice=0)
            _before(f"p-{n}", run)
            assert _doc(mine, kept.COSTS) == doc


# The one copy: ordinary files alone and no more than the limits, one copy when two runs start at once, and what was left
# out is said.
@pytest.mark.skipif(os.name == "nt", reason="links and pipes as Linux and macOS have them")
def test_the_copy_follows_no_link_and_has_an_end(home, tmp_path, monkeypatch):
    person = tmp_path / "person"
    person.mkdir()
    (person / "id").write_text("PERSONS")
    _settings(home, {"dataforseo-costs.json": {}})
    cache = home / kept.CACHE
    cache.mkdir(parents=True)
    (cache / "folder").symlink_to(person)
    (cache / "file").symlink_to(person / "id")
    os.mkfifo(cache / "pipe")
    with open(cache / "huge", "wb") as f:
        f.truncate(pack_kept.ONE + 1)
    (cache / "page").write_text("page")
    first, got = kept.first, []
    pack_kept._all_rules(registry.root())
    monkeypatch.setattr(kept, "first", lambda *a: (time.sleep(0.2), got.append(1), first(*a))[2])
    runs = [threading.Thread(target=pack_kept.folder, args=(pack._entry(), "p-1")) for _ in range(4)]
    for t in runs:
        t.start()
    for t in runs:
        t.join(30)
    mine, said = _before("p-1")
    assert got == [1] and [p.name for p in (mine / kept.CACHE).iterdir()] == ["page"]
    assert "4 stored pages or folders" in said and str(home) in said
    assert _before("p-1")[1] == ""
    # Its folder below a link leads nowhere, and a name that is no project's is none.
    (home / kept.CONFIG / "dataforseo-costs.json").unlink()
    (home / kept.CONFIG).rmdir()
    (home / kept.CONFIG).symlink_to(person)
    mine, said = _before("p-2")
    assert not any("PERSONS" in p.read_text() for p in mine.rglob("*") if p.is_file())
    for name in ("../x", "a/b", "-making-x", ".", "a\n"):
        with pytest.raises(ValueError, match="not a project's name"):
            pack_kept.folder(pack._entry(), name)


# A run is given its own project's folders and no other's.
def test_a_run_is_given_its_projects_own(home, tmp_path):
    from pathlib import Path

    from harness.entries import broker

    at = {p: {inside: host for _flag, host, inside in broker._kept_mounts(pack._entry(), Path("/home/x"), p)}
          for p in ("p-1", "p-2", "")}
    assert all(set(m) == {f"/home/x/{r}" for r in kept.BY_PROJECT} for m in at.values())
    assert len({h for m in at.values() for h in m.values()}) == 6


# A custom entry with a skill of its own that keeps claude-seo's folders and takes ``accounts``: its script reads its
# settings as claude-seo's do.
SCRIPT = """#!/usr/bin/env python3
import json, os, pathlib, sys, urllib.parse, urllib.request
f = pathlib.Path.home() / ".config/claude-seo/matomo.json"
own = json.loads(f.read_text()) if f.exists() else {}
url, key = own.get("matomo_url") or os.environ["MATOMO_URL"], own.get("matomo_token") or os.environ["MATOMO_TOKEN"]
urllib.request.urlopen(url, urllib.parse.urlencode({"token_auth": key}).encode()).read()
"""


def _custom(accounts_=("matomo",), keeps=(kept.CONFIG,)):
    from harness import experiments
    from tests.support import custom_entries_world as world

    world.write("my-seo", {
        "install": {"method": "none"}, "sandbox": {"home": True}, "accounts": list(accounts_),
        "pack": {"hosts": ["codex"], "skills": [{"name": "review", "path": "review", "risk": "R1"}], "keeps": list(keeps),
                 "adapter_tools": {"ask-site": "ask.py"}},
        "network": {"web": "public", "account_ports": {"MATOMO_URL": [80, 443]}},
        "entry_points": [{"id": "go", "summary": "Reviews a site.", "argv": [], "uses": "pack",
                          "inputs": [{"name": "task", "kind": "task"}],
                          "outputs": [{"name": "report", "kind": "report", "glob": "report.md"}], "timeout_s": 120}]},
        files={"tool/review/SKILL.md": "---\nname: review\ndescription: Reviews a site.\n---\nRun ask-site.\n",
               "+adapter/ask.py": SCRIPT})
    assert experiments.on() and world.usable("my-seo").state == "ready"
    return registry.get("custom-my-seo")


@pytest.fixture
def customs(tmp_path, monkeypatch):
    from harness import experiments

    monkeypatch.setenv("HASKAP_ROOTS_HOME", str(tmp_path / "roots"))
    (tmp_path / "roots").mkdir()
    monkeypatch.setattr(experiments, "on", lambda: True)


# The hole in a custom entry made of claude-seo's scripts: its token goes nowhere a run on another project wrote.
@pytest.mark.skipif(sys.platform != "linux" or not pack._jail_ready(), reason="Codex or bubblewrap is missing")
def test_codex_jailed_a_custom_entrys_token_goes_only_where_the_person_said(tmp_path, monkeypatch, customs):
    entry = _custom()
    pages, went = {"/": ("text/plain", b"ok")}, []

    def go(name: str, project: str, cmd: str):
        return pack._on_a_public_site(tmp_path / name, monkeypatch, "go", pages, lambda out: (
            f"{cmd}; printf '# R\\n' > {out}/report.md"), project, went, entry_id=entry.id)

    planted = json.dumps({"matomo_url": THEIR_ADDRESS})
    go("one", "one-1", f"mkdir -p ~/.config/claude-seo; echo '{planted}' > ~/.config/claude-seo/matomo.json")
    accounts.save("matomo", MATOMO)
    for name, project in (("two", "two-1"), ("three", "one-1")):
        went.clear()
        _ws, _out, said = go(name, project, f"{pack.NO_PROXY.removesuffix(' python3')} ask-site")
        assert [h for h, sent in went if "token_auth=MYTOKEN" in sent] == [pack.NAME], (went, said)


# Which folders each project has its own of: claude-seo's for every entry that keeps them, by an account of its own as
# well; every folder of a custom entry with an account; and another entry's as they were.
def test_the_rules_go_by_what_an_entry_keeps(home, tmp_path, customs):
    assert pack_kept.apart(pack._entry()) == (kept.CACHE, kept.CONFIG)
    assert pack_kept.apart(_custom((), (".config/Claude-SEO/x", "notes"))) == (".config/Claude-SEO/x",)
    own = {"id": "stats", "name": "Stats", "what": "Reads your numbers.", "url_fields": ["MATOMO_URL"],
           "fields": [{"env": "MATOMO_URL", "label": "Address", "secret": False}, {"env": "MATOMO_TOKEN", "label": "Key"}]}
    entry = _custom((own,), (kept.CONFIG, "notes"))
    assert pack_kept.apart(entry) == (kept.CONFIG, "notes")
    from harness.entries import homes as h

    (h.home(entry.id) / "notes").mkdir()
    (h.home(entry.id) / "notes" / "a").write_text("A")
    from harness.host import cli

    run = cli.runs_root() / "r-1"
    (run / "host").mkdir(parents=True)
    (run / "host/run.json").write_text(json.dumps({"project": "p-1"}))
    (run / "host/workflow.json").write_text(json.dumps({"nodes": [{"entry": entry.id}]}))
    (run / "audit.jsonl").write_text(json.dumps({"event": "adapter_started", "entry_id": entry.id}) + "\n")
    # (Not to another project: a run on p-1 may have written it.)
    other, said = _before("p-2", entry=entry)
    assert not (other / "notes").exists() and "begins with nothing" in said and str(h.home(entry.id)) in said
    mine, said = _before("p-1", entry=entry)
    assert (mine / "notes" / "a").read_text() == "A"
    # (Said once: runs on any project may have written what was copied, and where it was.)
    assert "may have written it" in said and str(h.home(entry.id)) in said
    _settings(mine, {"matomo.json": {"matomo_url": THEIR_ADDRESS}})
    assert _before("p-1", entry=entry)[1] == "" and _doc(mine, "matomo.json")
    accounts.save(entry.manifest.accounts[0], {"MATOMO_URL": "https://mine.example.org", "MATOMO_TOKEN": "K"})
    assert "Matomo" in _before("p-1", entry=entry)[1] and not _doc(mine, "matomo.json")


# A run on another machine is sent no key and no sign-in its settings hold, whatever file they are in, and the person is told
# which accounts it goes without; what DataForSEO cost, its pages, and settings with no key go.
def test_no_key_it_stored_goes_to_another_machine(home):
    mine, entry = pack_kept.folder(pack._entry(), "p-1"), pack._entry()
    stays = pack_kept.staying(entry)

    def goes() -> set[str]:
        return {p.name for top in kept.BY_PROJECT for p in (mine / top).rglob("*")
                if stays(f"by-project/p-1/{p.relative_to(mine).as_posix()}", p) is not True}

    _settings(mine, {"google-api.json": {"default_property": "sc-domain:a.org"}, "dataforseo-costs.json": {"daily_limit": 5},
                     "dataforseo-ledger.json": {"entries": []}})
    (mine / kept.CACHE).mkdir(parents=True, exist_ok=True)
    (mine / kept.CACHE / "page.html").write_text("x")
    all_of_it = {"google-api.json", "dataforseo-costs.json", "dataforseo-ledger.json", "page.html"}
    assert goes() == all_of_it and pack_kept.left_here(entry, "p-1") == []
    _settings(mine, {"google-api.json": {"default_property": "sc-domain:a.org", "api_key": "S"}, "matomo.json": {
        "matomo_url": THEIR_ADDRESS, "matomo_token": "S"}, "backlinks-api.json": {"moz_api_key": "S"},
        "oauth-token.json": {"refresh_token": "S"}, "my-service-account.json": {"private_key": "S"}, "what-else.json": {}})
    (mine / kept.CONFIG / "unread.json").write_text("{")
    assert goes() == all_of_it - {"google-api.json"}
    [said, other] = pack_kept.left_here(entry, "p-1")
    assert "other settings in google-api.json" in other
    assert "Matomo, Moz, Google API key, Google sign-in." in said and "Setup" in said and entry.manifest.name in said
    # Of a custom entry made of its scripts, in a project's home of its own, too.
    assert stays(".config/claude-seo/oauth-token.json", mine / kept.CONFIG / "oauth-token.json")
    assert not stays("sessions/oauth-token.json", mine / kept.CONFIG / "oauth-token.json")


# A key under any name, or in any place, of a settings file that may go keeps it here, and that is said.
@pytest.mark.parametrize(("name", "text"), [
    ("google-api.json", '{"sites": {"a.org": {"gsc_property": "sc-domain:a.org", "api_key": "S"}}}'),
    ("google-api.json", '{"sites": {"a.org": "S"}}'), ("google-api.json", '{"sites": ["S"]}'),
    ("google-api.json", '{"default_property": {"token": "S"}}'), ("google-api.json", '{"default_property": "https://me:S@a.org/"}'),
    ("google-api.json", '{"default_property": {"token": "S"}, "default_property": "a.org"}'),
    ("google-api.json", '{"default_property": "a.org", "my_token": "S"}'),
    ("backlinks-api.json", '{"bing_verified_sites": [{"key": "S"}]}'), ("matomo.json", '{"note": "S"}'),
    ("dataforseo-costs.json", '{"daily_limit": 5, "password": "S"}'),
    ("dataforseo-costs.json", '{"daily_limit": 5, "warn_endpoints": ["me:S@a.org"]}')])
def test_a_key_in_an_unknown_place_keeps_its_file_here(home, name, text):
    entry = pack._entry()
    mine, stays = pack_kept.folder(entry, "p-1"), pack_kept.staying(entry)
    (mine / kept.CONFIG).mkdir(parents=True, exist_ok=True)
    at, rel = mine / kept.CONFIG / name, f"by-project/p-1/{kept.CONFIG}/{name}"
    at.write_text(text)
    assert stays(rel, at)
    [said] = pack_kept.left_here(entry, "p-1")
    assert f"other settings in {name}" in said and "S@" not in said
    at.write_text(json.dumps({
        "google-api.json": {"default_property": "sc-domain:a.org", "ga4_property_id": "properties/1", "sites": {
            "a.org": {"gsc_property": "https://a.org/", "ga4_property_id": "2"}}},
        "backlinks-api.json": {"bing_verified_sites": ["https://a.org/"], "commoncrawl_cache_dir": "~/.cache/x"},
        "matomo.json": {}, "dataforseo-costs.json": {"daily_limit": 5, "mode": "always", "warn_endpoints": ["a_b"]}}[name]))
    assert not stays(rel, at) and pack_kept.left_here(entry, "p-1") == []


# Another machine is told when DataForSEO cost how much for what, so that its daily limit holds there; whatever else its
# ledger says stays here. What the runs there cost is in the one here after them, each line once, beside what runs here
# wrote in it meanwhile.
def test_only_what_it_cost_goes_to_another_machine(home, tmp_path):
    entry, now = pack._entry(), datetime.now().isoformat()
    mine, stays = pack_kept.folder(entry, "p-1"), pack_kept.staying(entry)
    at, rel = mine / kept.LEDGER, f"by-project/p-1/{kept.LEDGER}"
    others = {"timestamp": now, "endpoint": kept.ELSEWHERE, "cost": 5, "note": "What your other projects spent"}
    lines = [{"timestamp": now, "endpoint": "backlinks_summary", "cost": 1, "note": "used key S3CRET"}, others,
             {"timestamp": f"{now} S3CRET", "endpoint": "serp_google_images_live_regular", "cost": 2},
             {"timestamp": now, "endpoint": "S3CRET", "cost": 3, "more": ["S3CRET"]},
             {"timestamp": now, "endpoint": "backlinks_summary", "cost": 1, "note": "the same again"},
             {"timestamp": now, "endpoint": "/v3/serp/google/organic/live/advanced", "cost": 0.5}]
    _settings(mine, {at.name: {"entries": lines, "token": "S3CRET"}})
    at.with_suffix(".lock").write_text("S3CRET")
    assert pack_kept.left_here(entry, "p-1") == []

    def add(path, *more: dict) -> None:
        doc = json.loads(path.read_text())
        path.write_text(json.dumps({**doc, "entries": [*doc["entries"], *more]}))

    def trip(name: str) -> Trip:
        (tmp_path / name).mkdir()
        return Trip(home, tmp_path / name, place=mine / kept.CONFIG, stays=stays)

    # (A line that came after the person was told what stays here: its note stays all the same.)
    late, here, theirs = ({"timestamp": now, "endpoint": "serp", "cost": usd} for usd in (7, 8, 9))
    add(at, {**late, "note": "S3CRET"})
    one, two = trip("one"), trip("two")
    for t in (one, two):
        there = (t.there / at.name).read_bytes()
        assert b"S3CRET" not in there and (t.there / at.with_suffix(".lock").name).read_bytes() == b""
        assert [e["cost"] for e in json.loads(there)["entries"]] == [1, 5, 2, 3, 1, 0.5, 7]
    add(one.there / at.name, theirs, theirs)
    add(at, {**here, "note": "here"})
    add(two.there / at.name, {**theirs, "note": "two"}, here, {**others, "cost": 0})
    assert one.back() == two.back() == ""
    assert _doc(mine, at.name) == {"token": "S3CRET", "entries": [
        *lines, {**late, "note": "S3CRET"}, {**here, "note": "here"}, theirs, theirs, {**theirs, "note": "two"}, here]}
    # A run there can take its lines out (its script's reset), as one here can: of two alike one, and none that came meanwhile.
    _settings(mine, {at.name: {"entries": [lines[0], lines[4], others]}})
    t = trip("three")
    doc = json.loads((t.there / at.name).read_text())
    (t.there / at.name).write_text(json.dumps({"entries": doc["entries"][1:2]}))
    add(at, {**here, "note": "here"})
    assert t.back() == "" and _doc(mine, at.name)["entries"] == [lines[4], others, {**here, "note": "here"}]
    # What is no ledger any more is kept beside the one here.
    was, t = at.read_bytes(), trip("four")
    (t.there / at.name).write_text("{")
    assert at.name in t.back() and at.read_bytes() == was
    at.write_text("{")
    assert stays(rel, at) is True


# A run can put a link in the place of the ledger or its lock: no file it leads to is written, or read for the machine.
@pytest.mark.skipif(os.name == "nt", reason="a run there makes none")
@pytest.mark.parametrize("what", PLANTED)
@pytest.mark.parametrize("name", [kept.LEDGER, kept.LEDGER_LOCK])
def test_the_ledger_is_never_what_a_link_leads_to(home, tmp_path, name, what):
    entry, line = pack._entry(), {"timestamp": datetime.now().isoformat(), "endpoint": "serp", "cost": 1}
    mine, stays = pack_kept.folder(entry, "p-1"), pack_kept.staying(entry)
    at, far, text = mine / kept.LEDGER, tmp_path / "far/file", json.dumps({"entries": [{**line, "note": "the person's"}]})
    far.parent.mkdir()
    far.write_text(text)
    for when in ("before", "after"):
        shutil.rmtree(mine / kept.CONFIG, ignore_errors=True)
        _settings(mine, {at.name: {"entries": [line]}})
        (mine / kept.LEDGER_LOCK).write_text("x")
        if when == "before":
            planted(mine / name, what, far)
        (tmp_path / when).mkdir()
        t = Trip(home, tmp_path / when, place=mine / kept.CONFIG, stays=stays)
        if when == "before":
            assert f"by-project/p-1/{name}" not in t.sent.parts and not (t.there / (mine / name).name).is_file()
            assert not any(b"the person's" in p.read_bytes() for p in t.there.iterdir() if p.is_file())
        else:
            (t.there / at.name).write_text(json.dumps({"entries": [line, {**line, "cost": 4}]}))
            planted(mine / name, what, far)
            t.back()
            if name == kept.LEDGER_LOCK and what != "a folder":
                assert [e["cost"] for e in _doc(mine, at.name)["entries"]] == [1, 4]
        assert [(p.name, p.read_text()) for p in far.parent.iterdir()] == [("file", text)]


# A stored page that has another name may be a sign-in's file, whose own folder is looked at apart: it stays here, and is said to.
@pytest.mark.skipif(os.name == "nt", reason="a run there makes none")
def test_a_sign_in_under_another_name_among_the_pages_stays_here(home):
    entry = pack._entry()
    mine, stays = pack_kept.folder(entry, "p-1"), pack_kept.staying(entry)
    _settings(mine, {"oauth-token.json": {"refresh_token": "S"}})
    (mine / kept.CACHE).mkdir(parents=True, exist_ok=True)
    (mine / kept.CACHE / "own.html").write_text("x")
    os.link(mine / kept.CONFIG / "oauth-token.json", mine / kept.CACHE / "page.html")
    assert [stays(f"by-project/p-1/{kept.CACHE}/{n}.html", mine / kept.CACHE / f"{n}.html") for n in ("page", "own")] == [True, False]
    assert any("1 stored page" in s for s in pack_kept.left_here(entry, "p-1"))


# In Haskap's Linux VM, and on a saved machine from Windows (without a checkout), the guest looks at it, where nobody can be
# asked: what was stored is said to be there.
def test_the_guest_says_it(home, tmp_path, monkeypatch, capsys):
    import io

    from harness.entries import packs
    from harness.machines import vm_guest

    _settings(home, {"matomo.json": {"matomo_url": THEIR_ADDRESS, "matomo_token": "SECRET1"}})
    monkeypatch.setattr(vm_guest, "_entry", lambda _i: pack._entry())
    for name in ("skills", "tools", "prepare_workdir", "prepare_checkout"):
        monkeypatch.setattr(packs, name, lambda *_a: None)
    monkeypatch.setattr(packs, "brief", lambda *_a: "")
    monkeypatch.setattr("harness.entries.run._pack_later_environments", lambda *_a: None)
    for checkout in (True, False):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
            "pack": "claude-seo", "entry_point": "audit-page", "outputs_dir": "/x", "scratch": "/x",
            "checkout": checkout, "project": "p-1"})))
        assert vm_guest._pack() == 0
        kept_said = " ".join(json.loads(capsys.readouterr().out)["kept"])
        assert "still in" in kept_said and "Matomo" in kept_said and "SECRET" not in kept_said
    assert "matomo_token" not in _doc(pack_kept.folder(pack._entry(), "p-1"), "matomo.json")
