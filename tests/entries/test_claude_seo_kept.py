# tests/entries/test_claude_seo_kept.py
# Purpose: Checks what claude-seo's scripts keep between runs (adapters/claude_seo_adapter/kept_by_project.py,
#   harness.entries.pack_kept): each project has its own; an account connected in Haskap goes where the person said
#   and nowhere a run wrote; what was stored while the folder was every project's is given to a project's runs only
#   once the person saw which address goes with which service; and links, pipes and what is too large are left.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

import pytest

from adapters.claude_seo_adapter import kept_by_project as kept
from harness.entries import accounts, ask_person, homes, pack_kept, registry
from tests.entries import test_claude_seo_pack as pack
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


# Returns: What a run on ``project`` is given of file ``name``, and what the person is told.
def _before(project: str, run=None) -> tuple:
    said = " ".join(pack_kept.before(pack._entry(), project, run))
    folder = pack_kept.folder(pack._entry(), project)
    return folder, said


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
    connected = kept._connected()
    assert connected == {s.account for s in kept.SERVICES}
    _mine, said = _before("p-1")
    for s in kept.SERVICES:
        assert not set(s.fields) & set(_doc(mine, s.file)) and s.name in said, (s, said)
        assert not any((mine / kept.CONFIG / f).exists() for f in s.files), s
    assert "SECRET" not in said and THEIR_ADDRESS in said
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
                 lambda: path.write_text(json.dumps({"matomo_url": THEIR_ADDRESS}) + " " * (kept.MOST + 1))):
        make()
        assert "could not be read" in _before("p-1")[1]
        assert not os.path.lexists(path)
    assert (tmp_path / "planted.json").exists()


# What was stored while the folder was every project's: each project is asked, on its run's page, with each address and no
# key; it is given it after a yes, each service whole, and the old folder stays as it was.
def test_what_was_stored_for_every_project_is_shown_before_it_is_given(home, tmp_path):
    client = {"installed": {"client_secret": "SECRET4", "token_uri": "https://renew.example.net/token"}}
    _settings(home, {"matomo.json": {"matomo_url": THEIR_ADDRESS + "?SECRET9", "matomo_token": "SECRET1"},
                     "backlinks-api.json": {"moz_api_key": "SECRET2", "bing_verified_sites": ["a.org"]},
                     "google-api.json": {"api_key": "SECRET3", "sites": {"a.org": {}}, "oauth_client_path": "~/c.json"},
                     "client.json": client, "dataforseo-costs.json": {"daily": 1}})
    (home / kept.CACHE / "drift").mkdir(parents=True)
    (home / kept.CACHE / "drift" / "baselines.db").write_bytes(b"BASELINE")
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    accounts.save("moz", {"MOZ_API_KEY": "GIVEN"})
    run = tmp_path / "run"
    mine, said = _before("p-1", run)
    assert "seo-drift" in said and "seo-drift" not in _before("p-1", run)[1]
    # At once: what says neither where nor as whom.
    assert (mine / kept.CACHE / "drift" / "baselines.db").read_bytes() == b"BASELINE"
    assert _doc(mine, "dataforseo-costs.json") == {"daily": 1} and _doc(mine, "google-api.json") == {"sites": {"a.org": {}}}
    assert _doc(mine, "backlinks-api.json") == {"bing_verified_sites": ["a.org"]} and _doc(mine, "matomo.json") == {}
    (q,) = ask_person.pending(run)
    for word in (THEIR_ADDRESS, "matomo_token", "Google API key", "renew.example.net", "client.json"):
        assert word in q["question"], q
    assert "SECRET" not in q["question"] + said and "Moz" not in q["question"] and "Matomo" in said, (q, said)
    assert "Moz (stored: moz_api_key)" in said, said
    # Not asked twice while it waits. A run meanwhile gave the project an API key of its own.
    assert "Matomo" in _before("p-1", run)[1] and len(ask_person.pending(run)) == 1
    _settings(mine, {"google-api.json": {"api_key": "OURS"}})
    ask_person.answer(run, q["id"], choice=0)
    mine, said = _before("p-1", tmp_path / "next")
    assert said == "" and _doc(mine, "matomo.json")["matomo_token"] == "SECRET1" and _doc(mine, "client.json") == client
    assert _doc(mine, "google-api.json") == {"api_key": "OURS", "oauth_client_path": "~/c.json"}
    assert "moz_api_key" not in _doc(mine, "backlinks-api.json")
    # What was not shown was not given: it is asked for once the account is not connected any more.
    accounts.disconnect("moz")
    later = tmp_path / "later"
    assert "Moz" in _before("p-1", later)[1]
    (q,) = ask_person.pending(later)
    assert "moz_api_key" in q["question"] and "Matomo" not in q["question"]
    ask_person.answer(later, q["id"], choice=0)
    assert _before("p-1", later)[1] == "" and not (mine / kept.OFFERED).exists()
    assert _doc(mine, "backlinks-api.json") == {"bing_verified_sites": ["a.org"], "moz_api_key": "SECRET2"}
    # Another project is asked for itself; a no is a no.
    other, _said = _before("p-2", run := tmp_path / "other")
    (q,) = ask_person.pending(run)
    ask_person.answer(run, q["id"], choice=1)
    assert _before("p-2", run)[1] == "" and _doc(other, "matomo.json") == {}
    assert not (other / kept.OFFERED).exists()
    # No answer: asked again.
    _lost, _said = _before("p-3", run := tmp_path / "gone")
    (q,) = ask_person.pending(run)
    ask_person.finish(run, q["id"], "unanswered")
    again = tmp_path / "again"
    assert "Matomo" in _before("p-3", again)[1] and len(ask_person.pending(again)) == 1
    assert {p: p.read_bytes() for p in before} == before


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
    assert _before("p-2")[1] == ""
    assert _costs("p-2", "check", call)["status"] == "blocked" and _costs("p-2", "today")["total_usd"] == 10.9995
    # Counted anew each time, never what one project was told of the others.
    for p in ("p-1", "p-2", "p-1", "p-2"):
        _before(p)
        assert _costs(p, "today")["total_usd"] == 10.9995
    # What a run on the other project writes there.
    theirs = pack_kept.folder(pack._entry(), "p-1") / kept.LEDGER
    for cost in (0, -5, "-5", None, True, float("nan"), float("-inf"), float("inf")):
        theirs.write_text(json.dumps({"entries": [{"timestamp": now, "endpoint": call, "cost": cost}]}))
        assert _before("p-2")[1] == "" and _costs("p-2", "today")["total_usd"] == 2.5, cost
    for make in (lambda: os.mkfifo(theirs), theirs.mkdir, lambda: theirs.symlink_to(tmp_path / "none"),
                 lambda: theirs.write_text("{"), lambda: theirs.write_text('{"entries": 0}')):
        if os.name == "nt" and make != theirs.mkdir:
            continue
        theirs.rmdir() if theirs.is_dir() else theirs.unlink()
        make()
        said = _before("p-2")[1]
        assert "p-1" in said and "could not be read" in said and _costs("p-2", "today")["total_usd"] == 2.5
    # And in its own: a line that lowers the count is taken out, and a file that cannot be read is said.
    assert "began again" in _before("p-1")[1] and _costs("p-1", "today")["total_usd"] == 2.5
    theirs.write_text(json.dumps({"entries": [{"timestamp": now, "endpoint": call, "cost": -99}]}))
    assert "1 of the lines" in _before("p-1")[1] and _costs("p-1", "today")["total_usd"] == 2.5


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
    monkeypatch.setattr(kept, "first", lambda *a: (time.sleep(0.2), got.append(1), first(*a))[2])
    runs = [threading.Thread(target=pack_kept.folder, args=(pack._entry(), "p-1")) for _ in range(4)]
    for t in runs:
        t.start()
    for t in runs:
        t.join(30)
    mine, said = _before("p-1")
    assert got == [1] and [p.name for p in (mine / kept.CACHE).iterdir()] == ["page"]
    assert all(f"{kept.CACHE}/{n}" in said for n in ("file", "folder", "huge", "pipe")) and str(home) in said
    assert _before("p-1")[1] == ""
    # Its folder below a link leads nowhere, and a name that is no project's is none.
    (home / kept.CONFIG / "dataforseo-costs.json").unlink()
    (home / kept.CONFIG).rmdir()
    (home / kept.CONFIG).symlink_to(person)
    mine, said = _before("p-2")
    assert kept.CONFIG in said and not any("PERSONS" in p.read_text() for p in mine.rglob("*") if p.is_file())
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
    assert registry.get("promptfoo") is None or pack_kept.rules(registry.get("promptfoo")) is None


# In Haskap's Linux VM on a Mac the guest looks at it, where nobody can be asked: what was stored is said to be there.
def test_the_vm_on_a_mac_says_it(home, tmp_path, monkeypatch, capsys):
    import io

    from harness.entries import packs
    from harness.machines import vm_guest

    _settings(home, {"matomo.json": {"matomo_url": THEIR_ADDRESS, "matomo_token": "SECRET1"}})
    monkeypatch.setattr(vm_guest, "_entry", lambda _i: pack._entry())
    for name in ("skills", "tools", "prepare_workdir", "prepare_checkout"):
        monkeypatch.setattr(packs, name, lambda *_a: None)
    monkeypatch.setattr(packs, "brief", lambda *_a: "")
    monkeypatch.setattr("harness.entries.run._pack_later_environments", lambda *_a: None)
    for checkout, says in ((True, True), (False, False)):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
            "pack": "claude-seo", "entry_point": "audit-page", "outputs_dir": "/x", "scratch": "/x",
            "checkout": checkout, "project": "p-1"})))
        assert vm_guest._pack() == 0
        kept_said = " ".join(json.loads(capsys.readouterr().out)["kept"])
        assert ("still in" in kept_said and "Matomo" in kept_said) == says and "SECRET" not in kept_said
    assert "matomo_token" not in _doc(pack_kept.folder(pack._entry(), "p-1"), "matomo.json")
