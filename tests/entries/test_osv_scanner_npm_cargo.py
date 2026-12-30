# tests/entries/test_osv_scanner_npm_cargo.py
# Purpose: Checks OSV-Scanner's fix with the person's npm registry and its Rust call analysis with
#   their Cargo registry (adapters/osv_scanner_adapter/registries.py), jailed, against stand-ins
#   that answer only their login: a package-lock.json's private package raised to the version
#   without its vulnerability, read from their registry with a token and with a user name and
#   password (by the project's own .npmrc too), and a Rust project whose private crate cargo
#   downloads and builds. The login never enters the sandbox. And what each account gives a run,
#   and the words of those it cannot use.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where OSV-Scanner or
#   its Rust is not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from adapters.osv_scanner_adapter import registries
from harness.entries import install, intercept
from harness.entries.run import account_services
from tests.entries.test_osv_scanner_registries import (
    KEY,
    _entry,
    _plan,
    _scan,
    _site,
    _vuln,
    needs_jail,
)

NPM = "https://npm.example.com/repository/npm/"
CARGO = "https://cargo.example.com/index/"


# Returns: package.json and package-lock.json of a project on @acme/till 1.0.0, a private package.
def _npm_project() -> dict[str, str]:
    top = {"name": "shop", "version": "1.0.0", "dependencies": {"@acme/till": "^1.0.0"}}
    return {"package.json": json.dumps(top, indent=2) + "\n",
            "package-lock.json": json.dumps({
                "name": "shop", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                "packages": {"": top, "node_modules/@acme/till": {
                    "version": "1.0.0", "resolved": f"{NPM}@acme/till/-/till-1.0.0.tgz",
                    "integrity": "sha512-" + "A" * 86 + "=="}}}, indent=2) + "\n"}


# The person's npm registry with @acme/till 1.0.0 and 1.0.1, the first vulnerable.
def _npm_site():
    versions = {v: {"name": "@acme/till", "version": v, "dist": {
        "tarball": f"{NPM}@acme/till/-/till-{v}.tgz", "integrity": "sha512-" + "B" * 86 + "=="}}
        for v in ("1.0.0", "1.0.1")}
    whole = json.dumps({"name": "@acme/till", "dist-tags": {"latest": "1.0.1"},
                        "versions": versions}).encode()
    vuln = _vuln("npm", "@acme/till")
    vuln["affected"][0]["ranges"][0]["events"].append({"fixed": "1.0.1"})

    def answer(path: str):
        if path.lower().replace("%2f", "/") == "/repository/npm/@acme/till":
            return whole
        one = path.lower().replace("%2f", "/").removeprefix("/repository/npm/@acme/till/")
        return json.dumps(versions[one]).encode() if one in versions else None

    return _site("@acme/till", vuln, answer, fixed="1.0.1")


# Its fix, on each way the registry signs a person in: the registry was asked with the login, the
# sandbox had none of it, and the private package is the version without the vulnerability.
@needs_jail
@pytest.mark.parametrize("how", ["token", "password", "project"])
def test_its_fix_reads_a_private_npm_package_on_the_persons_login(tmp_path, monkeypatch, how):
    files, task = _npm_project(), "\n"
    saved = {"NPM_REGISTRY_URL": NPM}
    if how == "password":
        saved |= {"NPM_REGISTRY_USERNAME": "me", "NPM_REGISTRY_PASSWORD": KEY,
                  "NPM_REGISTRY_SCOPES": "@acme"}
    else:
        saved |= {"NPM_REGISTRY_TOKEN": KEY}
    if how == "project":
        files[".npmrc"] = (f"@acme:registry={NPM}\n//npm.example.com/repository/npm/:_authToken="
                           "${NPM_TOKEN}\n")
        # (Its other strategy: the manifest's own version raised, by the same registry.)
        files["package.json"] = files["package.json"].replace("^1.0.0", "1.0.0")
        files.pop("package-lock.json")
    outcome, _found, held, seen = _scan(tmp_path, monkeypatch, files, saved,
                                        ("npm.example.com",), _npm_site(), task, point="fix")
    assert outcome.status == "completed", (outcome, seen)
    where = tmp_path / "run" / "ws"
    changed = json.loads((where / ("package.json" if how == "project" else "package-lock.json"))
                         .read_text("utf-8"))
    if how == "project":
        assert changed["dependencies"]["@acme/till"].endswith("1.0.1"), (changed, seen)
    else:
        assert changed["packages"]["node_modules/@acme/till"]["version"] == "1.0.1", (changed, seen)
    logins = {login for host, _m, _p, login in seen if host == "npm.example.com"}
    assert logins == {f"me:{KEY}" if how == "password" else f"Bearer {KEY}"}, seen
    assert {h for h, *_ in seen} <= {"npm.example.com", "api.osv.dev"}, seen
    assert base64.b64encode(KEY.encode()).decode() not in held
    assert "npm.example.com/repository/npm/:" in held


# Returns: A crate ``name`` 0.1.0 as cargo packs it (its .crate), and its line of a sparse index.
def _crate(name: str, code: str) -> tuple[bytes, bytes]:
    raw = io.BytesIO()
    toml = f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n[dependencies]\n'
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for path, text in (("Cargo.toml", toml), ("src/lib.rs", code)):
            info = tarfile.TarInfo(f"{name}-0.1.0/{path}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    blob = gzip.compress(raw.getvalue(), mtime=0)
    line = json.dumps({"name": name, "vers": "0.1.0", "deps": [], "features": {}, "yanked": False,
                       "cksum": hashlib.sha256(blob).hexdigest()}).encode() + b"\n"
    return blob, line


# Its Rust call analysis builds a project whose crate is on the person's registry, named by the
# project's own cargo settings or by the account, its token sent as cargo sends it.
@needs_jail
@pytest.mark.parametrize("named", ["project", "account"])
def test_its_rust_call_analysis_builds_with_a_private_crate(tmp_path, monkeypatch, named):
    entry = _entry("osv-scanner")
    if install.optional_ready(entry, "rust-linux-x64") is None:
        pytest.skip("its Rust (install.optional_data rust-linux-x64) is not fetched")
    blob, line = _crate("till", '#[inline(never)]\npub fn open() -> &\'static str { "open" }\n')
    served = {"/index/config.json": json.dumps({
        "dl": "https://cargo.example.com/dl", "auth-required": True}).encode(),
        "/index/ti/ll/till": line, "/dl/till/0.1.0/download": blob}
    vuln = _vuln("crates.io", "till", ecosystem_specific={
        "affects": {"functions": ["till::open"], "arch": [], "os": []}})
    site = _site("till", vuln, served.get)
    files = {"Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n'
                           '[dependencies]\ntill = { version = "0.1", registry = "acme-crates" }\n',
             "src/main.rs": 'fn main() { println!("{}", till::open()); }\n',
             "Cargo.lock": ("version = 3\n\n[[package]]\nname = \"shop\"\nversion = \"0.1.0\"\n"
                            "dependencies = [\n \"till\",\n]\n\n[[package]]\nname = \"till\"\n"
                            f"version = \"0.1.0\"\nsource = \"sparse+{CARGO}\"\n"
                            f"checksum = \"{hashlib.sha256(blob).hexdigest()}\"\n")}
    saved = {"CARGO_REGISTRY_INDEX_URL": f"sparse+{CARGO}", "CARGO_REGISTRY_TOKEN": KEY}
    if named == "project":
        files[".cargo/config.toml"] = f'[registries]\nacme-crates = {{ index = "sparse+{CARGO}" }}\n'
    else:
        saved["CARGO_REGISTRY_NAME"] = "acme-crates"
    outcome, found, held, seen = _scan(tmp_path, monkeypatch, files, saved,
                                       ("cargo.example.com",), site,
                                       "osv-scanner: --call-analysis=rust\n")
    assert outcome.status == "completed" and "OSV-2099-1" in found, (outcome, found[:2000], seen)
    assert ("cargo.example.com", "GET", "/dl/till/0.1.0/download", KEY) in seen, seen
    assert "CARGO_REGISTRIES_ACME_CRATES_TOKEN=" in held
    assert {h for h, *_ in seen} == {"cargo.example.com", "api.osv.dev"}, seen


# ---- What each account gives a run ----

def test_which_packages_come_from_the_persons_npm_registry(tmp_path, monkeypatch):
    files = _npm_project()
    saved = {"NPM_REGISTRY_URL": NPM.rstrip("/"), "NPM_REGISTRY_TOKEN": KEY}

    def npmrc(plan) -> str:
        return (Path(plan.env["HOME"]) / ".npmrc").read_text("utf-8")

    # Every package, when nothing says which; the lockfile's own login by its variable's name.
    plan = _plan(tmp_path / "a", monkeypatch, "", saved, files, "fix")
    assert npmrc(plan) == (f"registry={NPM}\n//npm.example.com/repository/npm/:_authToken="
                           "${NPM_REGISTRY_TOKEN}\n")
    assert plan.keys_outside == "read" and KEY not in " ".join(map(str, plan.argv))
    at = [str(a) for a in plan.argv]
    assert at[at.index("--data-source") + 1] == "native"
    # The scopes it is for, when the person says so; the task's own data source stays.
    plan = _plan(tmp_path / "b", monkeypatch, "osv-scanner: --data-source=deps.dev\n",
                 {**saved, "NPM_REGISTRY_SCOPES": "@acme, @acme-ui"}, files, "fix")
    assert npmrc(plan).splitlines()[:2] == [f"@acme:registry={NPM}", f"@acme-ui:registry={NPM}"]
    assert "native" not in plan.argv
    # What the project's own .npmrc says is left to it, and its variable is given the token.
    own = {**files, ".npmrc": f"@acme:registry={NPM}\n//npm.example.com/repository/npm/:_authToken="
           "${CI_NPM}\n//other.example.com/:_authToken=${OTHER}\n"}
    plan = _plan(tmp_path / "c", monkeypatch, "", saved, own, "fix")
    assert "registry=" not in npmrc(plan)
    assert plan.env["CI_NPM"] == KEY and "OTHER" not in plan.env
    # A pom.xml's fix is given none of it, nor is a scan (a lockfile names every version).
    pom = {"pom.xml": "<project><modelVersion>4.0.0</modelVersion></project>"}
    for name, point, with_files in (("d", "fix", pom), ("e", "scan", files)):
        plan = _plan(tmp_path / name, monkeypatch, "", saved, with_files, point)
        assert not (Path(plan.env["HOME"]) / ".npmrc").exists() and KEY not in plan.env.values()


def test_what_a_cargo_account_gives_its_rust_call_analysis(tmp_path):
    root = tmp_path / "w"
    (root / ".cargo").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[dependencies]\ntill = { version = "1", registry = "acme" }\n'
                                     'gin = { version = "1", registry = "other" }\n')
    saved = {"CARGO_REGISTRY_INDEX_URL": CARGO, "CARGO_REGISTRY_TOKEN": KEY}

    def given(**more):
        out, logins, git = registries.Registries(), [], []
        registries._cargo({**saved, **more}, root, out, logins, git)
        return out.env, logins, git

    # The project names it nowhere: the name its account gives.
    env, logins, git = given(CARGO_REGISTRY_NAME="my-crates")
    assert env == {"CARGO_REGISTRIES_MY_CRATES_INDEX": f"sparse+{CARGO}",
                   "CARGO_REGISTRIES_MY_CRATES_TOKEN": KEY,
                   "CARGO_REGISTRIES_MY_CRATES_CREDENTIAL_PROVIDER": "cargo:token"} and not logins and not git
    # Its own settings name it: only the token, under that name; one that stands in for crates.io
    # has its index too, by which cargo finds the token.
    (root / ".cargo" / "config.toml").write_text(
        f'[registries.acme]\nindex = "sparse+{CARGO}"\n[source.mirror]\nregistry = "sparse+{CARGO}"\n'
        '[registries.other]\nindex = "sparse+https://other.example.com/"\n')
    env, _logins, _git = given(CARGO_REGISTRY_NAME="my-crates")
    assert env == {"CARGO_REGISTRIES_ACME_TOKEN": KEY, "CARGO_REGISTRIES_MIRROR_TOKEN": KEY,
                   "CARGO_REGISTRIES_MIRROR_INDEX": f"sparse+{CARGO}",
                   **{f"CARGO_REGISTRIES_{n}_CREDENTIAL_PROVIDER": "cargo:token"
                      for n in ("ACME", "MIRROR")}}
    # A git index: cargo reads it with git, on the account's user name.
    (root / ".cargo" / "config.toml").unlink()
    env, logins, git = given(CARGO_REGISTRY_INDEX_URL="https://cargo.example.com/index.git",
                             CARGO_REGISTRY_USERNAME="me")
    assert env["CARGO_REGISTRIES_ACME_INDEX"] == "https://cargo.example.com/index.git"
    assert logins == [("cargo.example.com", "me", "CARGO_REGISTRY_TOKEN")]
    assert git == ["cargo.example.com"]


def test_an_account_it_cannot_use_is_refused_in_plain_words(tmp_path, monkeypatch):
    for n, (saved, why) in enumerate((
            ({"NPM_REGISTRY_URL": "nexus"}, "npm registry's address is not one"),
            ({"NPM_REGISTRY_URL": "https://me:x@npm.example.com/"}, "is not one"),
            ({"NPM_REGISTRY_URL": NPM, "NPM_REGISTRY_SCOPES": "acme"}, "scopes are written @acme"),
            ({"NPM_REGISTRY_URL": NPM, "NPM_REGISTRY_USERNAME": "a b"}, "username has a character"))):
        with pytest.raises(ValueError, match=why):
            _plan(tmp_path / str(n), monkeypatch, "", saved, _npm_project(), "fix")
    for saved, why in (({"CARGO_REGISTRY_INDEX_URL": "crates"}, "Cargo registry's address"),
                       ({"CARGO_REGISTRY_INDEX_URL": CARGO, "CARGO_REGISTRY_NAME": "a b"},
                        "name is one word")):
        with pytest.raises(ValueError, match=why):
            registries._cargo(saved, tmp_path, registries.Registries(), [], [])


# An index's address with cargo's "sparse+" before it is the server it names, for the run's way
# out and for the login put in on the way.
def test_an_address_written_as_cargo_has_it_is_its_server(monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "CARGO_REGISTRY_INDEX_URL": "sparse+https://cargo.example.com:8443/index/"})
    assert account_services(_entry("osv-scanner").manifest) == {"cargo.example.com": (8443,)}
    assert intercept._https_host(f"sparse+{CARGO}") == "cargo.example.com"
    assert intercept._web_address("sparse+http://cargo.lan:8000/") == ("http", "cargo.lan", 8000)
