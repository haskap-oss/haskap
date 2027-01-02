# tests/entries/test_key_forms.py
# Purpose: An account's key leaves for no machine in any form its programs write it in (harness.entries.key_forms,
#   harness.entries.remote): JSON's and a URL's escapes, and base64, alone or in a login, and Trivy's own login works
#   there all the same.
# Used by: pytest (scripts/run_tests.py collects it). The run on a machine is skipped where Trivy or a sandbox is missing.

from __future__ import annotations

import base64
import html
import json
import os
import random
import re
import shlex
import string
from types import SimpleNamespace
from urllib.parse import quote, quote_plus

import pytest
import yaml

from harness.entries import accounts, homes, intercept, key_forms, registry, remote
from harness.entries.intercept import KeyPlan
from tests.entries.test_remote_entries import (  # noqa: F401 - its fixtures
    _folder,
    machine,
    machine_root,
    on_machine,
)
from tests.entries.test_sbom_config_doc_entries import _ready
from tests.entries.test_trivy_adapter import REGISTRY_PW, private_registry  # noqa: F401 - its fixture

KEY = "s3cret/of+the&registry?1"
BY = "PLACEHOLDERofTHISlength1"
assert len(KEY) == len(BY)


def _b64(text: str, way=base64.b64encode) -> str:
    return way(text.encode()).decode()


@pytest.mark.parametrize("before", ["", "a", "me:", "me@work.example:", "x-access-token:", "oauth2:", "_json_key:"])
@pytest.mark.parametrize("after", ["", ":", "@h"])
@pytest.mark.parametrize("way", [base64.b64encode, base64.urlsafe_b64encode])
@pytest.mark.parametrize("padded", [True, False])
def test_a_key_in_base64_is_found_at_every_shift(before, after, way, padded):
    forms = key_forms.Forms({KEY: BY})
    text, want = (_b64(before + k + after, way) for k in (KEY, BY))
    if not padded:
        text, want = text.rstrip("="), want.rstrip("=")
    for around in ("{}", "Authorization: Basic {}\r\n", '{{"auth": "{}"}}', "auth={}"):
        said = around.format(text).encode()
        assert any(x in said for x in forms.signs)
        assert forms.without(said) == around.format(want).encode() and not forms.left(forms.without(said))


def test_a_key_with_escapes_is_found():
    forms = key_forms.Forms({KEY: BY, 'a"quoted\\key': "ITSplaceholder"})
    said = f"https://me:{quote(KEY, safe='')}@h/ https://me:{quote(KEY)}@h/ {json.dumps({'k': 'a\"quoted\\key'})}".encode()
    assert forms.without(said) == f'https://me:{BY}@h/ https://me:{BY}@h/ {{"k": "ITSplaceholder"}}'.encode()
    assert forms.left(said) and not forms.left(forms.without(said))


# A short password is known only where a login says it; a word it is a part of is left as it is.
# A short one would go as it is, or be taken out of other words: it is found in a login, and nothing is sent.
@pytest.mark.parametrize("key", ["pass1", "p@ss1", "pw1", "x"])
def test_a_short_key_is_found_in_a_login_alone(key, tmp_path):
    keys = KeyPlan(withheld={key: ""}, whose={key: "Container registry"})
    forms = keys.forms()
    for other in (_b64("compass12"), "cGFzc", key, _b64(f"me:{key}2"), _b64("nothing at all: here")):
        assert forms.without(other.encode()) == other.encode() and not forms.left(other.encode()), other
    (tmp_path / "config.json").write_text(json.dumps({"auths": {"Q": {"auth": _b64(f"me:{key}")}}}).replace(key, "-"))
    with pytest.raises(remote.RemoteRefused, match="Container registry key .it has fewer than 8 characters") as no, \
            remote._without_keys(tmp_path, keys):
        pass
    assert key not in str(no.value) or key == "x"
    with pytest.raises(remote.RemoteRefused, match="Container registry key .it has fewer than 8"):
        remote._env_without_keys({"LOGIN": _b64(f"me@work.example:{key}")}, keys)
    assert remote._env_without_keys({"PIN": key, "A": "b"}, keys) == {"A": "b"}


# What the person is told of a password too short for a placeholder, alone or beside another key.
def test_a_short_key_is_said_to_be_short(monkeypatch):
    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": "ghcr.io", "SYFT_REGISTRY_AUTH_USERNAME": "me", "SYFT_REGISTRY_AUTH_PASSWORD": "pass1"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    plan = intercept.plan(registry.get("trivy").manifest)
    (said,) = plan.said
    assert not plan.swaps and "fewer than 8 characters" in said["reason"] and "never goes to a machine" in said["reason"]
    assert "pass1" not in json.dumps(said) and "SYFT_REGISTRY_AUTH_PASSWORD" not in json.dumps(plan.given)
    # (Nor one inside a key file that other keys of are stood in for.)
    assert intercept._stand_in(json.dumps({"client_secret": "a" * 20, "password": "pass1"})) is None
    assert intercept._stand_in(json.dumps({"client_secret": "a" * 20, "password": "", "token_uri": "x"}))


def _keys() -> KeyPlan:
    return KeyPlan(shaped={KEY: BY}, whose={KEY: "Container registry"})


# The working copy's own files are the person's: they go and come back as today. Anything else comes back with its key
#   where the machine left the file, or the login in it, as it was.
def test_what_comes_back_has_its_login_again(tmp_path):
    here = tmp_path / "home"
    here.mkdir()
    for name in ("same.json", "changed.json"):
        (here / name).write_text(json.dumps({"auth": _b64(f"me:{KEY}"), "plain": KEY}))
    (here / "same.json").chmod(0o400)
    with remote._without_keys(here, _keys()) as sent:
        got = tmp_path / "got"
        remote.plain_copy.copy_tree(sent, got)
        assert (got / "same.json").read_text() == json.dumps({"auth": _b64(f"me:{BY}"), "plain": BY})
        assert (got / "same.json").stat().st_mode & 0o777 == 0o400
    (got / "changed.json").write_text(json.dumps({"auth": _b64(f"me:{BY}"), "new": 1}))
    (tmp_path / "secret").write_text(_b64(f"me:{BY}"))
    remote._unscrub(got, here, _keys())
    assert (got / "same.json").read_bytes() == (here / "same.json").read_bytes()
    assert json.loads((got / "changed.json").read_text()) == {"auth": _b64(f"me:{KEY}"), "new": 1}
    (here / "same.json").unlink()
    (here / "changed.json").write_text(_b64(f"me:{KEY}"))
    with remote._without_keys(here, _keys(), project=True) as sent:
        assert sent == here


# One that cannot be taken out (base64 broken over lines) is not sent: the file and the account are named, not the key.
def test_a_key_that_stays_is_not_sent(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "odd.txt").write_bytes(base64.encodebytes(("y" * 40 + f":{KEY}" + "z" * 60).encode()))
    with pytest.raises(remote.RemoteRefused, match=r"odd\.txt holds your Container registry key") as no, \
            remote._without_keys(tmp_path / "x", _keys()):
        pass
    assert KEY not in str(no.value)
    broken = base64.encodebytes(("y" * 40 + f":{KEY}" + "z" * 60).encode()).decode()
    with pytest.raises(remote.RemoteRefused, match="Container registry"):
        remote._env_without_keys({"LOGIN": broken}, _keys())


def test_a_command_goes_without_keys():
    said = {"argv": ["run", f"--token={KEY}", f"--login={_b64('me:' + KEY)}"], "steps": [{"env": {"A": KEY}}], "n": 3}
    assert remote._said_without_keys(said, _keys()) == {
        "argv": ["run", f"--token={BY}", f"--login={_b64('me:' + BY)}"], "steps": [{"env": {"A": BY}}], "n": 3}
    with pytest.raises(remote.RemoteRefused, match="your Container registry key.*longer key or password"):
        remote._said_without_keys({"argv": ["--pin=pass1"]}, KeyPlan(withheld={"pass1": ""}, whose={"pass1": "Container registry"}))


# A password with signs, as people have them, in each way that programs write one down; and any key in base64 that says base64.
@pytest.mark.parametrize("key", ["p/w&r<d%x!y~1", "it's\"a\\pw%1", "ab+cd/ef==gh", "grüße & mehr", KEY])
def test_a_key_as_other_programs_write_it(key):
    forms, said = key_forms.Forms({key: BY}), json.dumps(key)[1:-1]
    go = json.dumps(key, ensure_ascii=False).replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    texts = [said, go, json.dumps(json.dumps({"p": key})), said.replace("/", "\\/"), shlex.quote(key), html.escape(key), yaml.safe_dump({"p": key}),
             "p = " + key.replace("%", "%%"), *(quote(key, safe=x) for x in ("", "/", "-_.!~*'()", "-_.~$&+,;=")), quote_plus(key),
             re.sub("%..", lambda m: m[0].lower(), quote(key, safe="").replace("~", "%7E"))]
    texts = [x for x in texts if key not in x]
    texts += [_b64(x) for x in (f"me:{key}", go, f"https://me:{quote(key, safe='')}@h/", json.dumps({"auth": _b64(f"me:{key}")}))]
    for text in texts:
        now = forms.without(text.encode())
        assert now != text.encode() and not forms.left(now), text
        assert any(x in text.encode() for x in forms.signs), text
    assert key in go or json.loads(forms.without(go.encode())) == BY


# Base64 of a long key, broken over lines, is found wherever the lines end.
@pytest.mark.parametrize("line", [64, 76])
def test_a_long_key_over_lines_is_found(line):
    key = "".join(random.Random(4).choices(string.ascii_letters + string.digits, k=160))
    forms = key_forms.Forms({key: BY})
    for before in range(line):
        text = _b64("x" * before + key + "tail")
        text = "\n".join(text[i:i + line] for i in range(0, len(text), line)).encode()
        assert any(x in text for x in forms.signs) and forms.left(forms.without(text)), before


# The project is known by whatever name its folder has: a key's other forms in the person's own files are theirs.
def test_the_project_reached_by_a_link(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    launch = SimpleNamespace(project=tmp_path / "link")
    assert remote._is_project(launch, tmp_path / "real") and not remote._is_project(launch, tmp_path)
    assert not remote._is_project(SimpleNamespace(project=None), tmp_path)


# A registry by its name as image names have it: on its own port too, on a private address without TLS only where the
#   client speaks so, and at the host it names for its tokens.
def test_a_registry_is_stood_in_for_where_its_clients_log_in(monkeypatch):
    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": "192.168.1.9:5000", "SYFT_REGISTRY_AUTH_USERNAME": "me",
             "SYFT_REGISTRY_AUTH_PASSWORD": KEY}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    m = registry.get("trivy").manifest
    [swap] = intercept.plan(m).swaps
    assert ("192.168.1.9", 5000) in swap.service.ports and swap.service.plain == ()
    assert "index.docker.io" in swap.service.hosts
    gate = SimpleNamespace(_realms=set(), swaps=[swap])
    intercept.KeyGate._realm(gate, [swap], 'Bearer realm="https://tokens.example.com/auth",service="x"')
    intercept.KeyGate._realm(gate, [swap], 'Bearer realm="http://plain.example.com/auth"')
    assert gate._realms == {("tokens.example.com", "container-registry")}
    assert intercept.KeyGate._on(gate, "tokens.example.com") == [swap] and not intercept.KeyGate._on(gate, "other.example.com")


# Trivy on a machine pulls with the person's login, which the machine never holds.
@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_trivy_pulls_on_a_machine_with_a_login_that_stays_here(machine, tmp_path, monkeypatch, private_registry):  # noqa: F811
    authority, logins = private_registry
    host = authority.rsplit(":", 1)[0]
    monkeypatch.setenv("HASKAP_NETWORK_ALLOW", ",".join(filter(None, (os.environ.get("HASKAP_NETWORK_ALLOW"), host))))
    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": authority, "SYFT_REGISTRY_AUTH_USERNAME": "me", "SYFT_REGISTRY_AUTH_PASSWORD": REGISTRY_PW}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    real, sent = remote.Machine._ship, []

    def ship(self, src, digest, there):
        real(self, src, digest, there)
        if "/places/" in there:
            sent.extend(p.read_bytes() for p in [remote.Path(there), *remote.Path(there).rglob("*")] if p.is_file())

    monkeypatch.setattr(remote.Machine, "_ship", ship)
    run = tmp_path / "run"
    run.mkdir()
    outcome, _out, events = on_machine(machine, "trivy", run, workspace=_folder(run, "ws", {"a.txt": "x\n"}), point="image",
                                       task=f"image: {authority}/team/app:1\ntrivy: --insecure --scanners secret\n")
    assert outcome.status == "completed", outcome
    login = _b64(f"me:{REGISTRY_PW}")
    assert f"Basic {login}" in logins
    assert sent and not any(REGISTRY_PW.encode() in x or login.encode() in x for x in sent)
    assert any(e.get("control") == "account_key" and e["host"] == host for e in events), events
