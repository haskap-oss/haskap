# tests/entries/test_adapter_accounts.py
# Purpose: Tests of the accounts adapters bring themselves (harness.entries.adapter_accounts): each is
#   in the folder of the adapter that uses it, or the shared one when several do, a new one needs
#   nothing in Haskap's own code, and a mistake in one is said with its file and account.

from __future__ import annotations

import collections
from pathlib import Path

import pytest
import yaml

from harness.entries import accounts, adapter_accounts, intercept, registry

ROOT = Path(__file__).resolve().parents[2]


# Returns: A checkout in ``tmp_path`` whose adapter ``name`` brings accounts ``rows``.
def _with(tmp_path, rows, name="crm_adapter"):
    d = tmp_path / "adapters" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "accounts.yaml").write_text(yaml.safe_dump({"accounts": rows}), encoding="utf-8")
    return tmp_path


CRM = {"id": "my-crm", "name": "My CRM", "what": "Reads and files your contacts.",
       "fields": [{"env": "CRM_TOKEN", "label": "API token"},
                  {"env": "CRM_WHO", "label": "Who", "secret": False, "required": False}],
       "steps": ["Copy the key."], "hosts": ["api.crm.example"], "body": ["/login token"]}


# Every account is beside the one adapter that uses it, or shared when more than one does, and
# Haskap's own code holds none.
def test_each_account_is_where_it_is_used():
    used = collections.defaultdict(set)
    for i in [*registry.listed(), *registry.required()]:
        folder = ROOT / "adapters" / f"{i.replace('-', '_')}_adapter"
        m = yaml.safe_load((folder / "manifest.yaml").read_text(encoding="utf-8"))
        for a in m.get("accounts") or []:
            used[a].add(folder.name)
    wrong = {}
    for f in adapter_accounts.files():
        for row in yaml.safe_load(f.read_text(encoding="utf-8"))["accounts"]:
            by = used[row["id"]]
            want = next(iter(by)) if len(by) == 1 else "_shared"
            if f.parent.name != want:
                wrong[row["id"]] = f"in {f.parent.name}, used by {sorted(by)}"
    assert not wrong
    assert set(accounts.ACCOUNTS) == set(adapter_accounts.read()[0]) == set(used)
    assert set(intercept.SERVICES) <= set(accounts.ACCOUNTS)


def test_an_adapter_brings_an_account_of_its_own(tmp_path):
    known, services = adapter_accounts.read(_with(tmp_path, [CRM]))
    a = known["my-crm"]
    assert (a.name, a.fields[0].env, a.fields[0].secret, a.fields[1].required) == (
        "My CRM", "CRM_TOKEN", True, False)
    assert a.steps == ("Copy the key.",) and not a.billed and a.oauth is None
    assert services["my-crm"] == intercept.Service(hosts=("api.crm.example",), body=("/login token",))


def test_one_that_signs_in_or_speaks_its_own_protocol(tmp_path):
    rows = [{**CRM, "id": "signs", "sign_in": {"resource": "https://mcp.crm.example/mcp",
                                               "token_env": "CRM_TOKEN"}},
            {"id": "mail", "name": "Mail", "what": "Reads your mail.",
             "fields": [{"env": "IMAP_HOST", "label": "Server", "secret": False}],
             "wire": [{"host": "IMAP_HOST", "speaks": "imap", "ports": [993]}]}]
    known, services = adapter_accounts.read(_with(tmp_path, rows))
    assert known["signs"].oauth.resource == "https://mcp.crm.example/mcp"
    assert services["mail"].wire == (("IMAP_HOST", "imap", (993,), ""),)


@pytest.mark.parametrize("change, says", [
    ({"id": "My CRM"}, "small letters"), ({"what": ""}, "does not say its what"),
    ({"host": ["x"]}, "says host"), ({"fields": [{"env": "A", "label": "b", "secrt": 1}]}, "secrt"),
    ({"fields": [{"env": "A"}]}, "label"), ({"body": ["token"]}, "where its service takes the key"), ({"body": ["x token"]}, "no address")])
def test_a_mistake_is_said_with_its_file(tmp_path, change, says):
    with pytest.raises(ValueError, match=says) as got:
        adapter_accounts.read(_with(tmp_path, [{**CRM, **change}]))
    assert "adapters/crm_adapter/accounts.yaml" in str(got.value)


def test_two_adapters_cannot_give_one_name(tmp_path):
    _with(tmp_path, [CRM])
    with pytest.raises(ValueError, match="also in adapters/crm_adapter/accounts.yaml"):
        adapter_accounts.read(_with(tmp_path, [CRM], "other_adapter"))
