# tests/entries/test_gstack_upgrade.py
# Purpose: gstack-upgrade in Haskap: gstack's newest release installed on this computer as its
#   own pin once the person approves it (adapters/gstack_adapter/{sender,upgrade}.py,
#   harness.entries.local_pins), and its Setup's Version row's actions.
# Used by: pytest.
#
# Stand-ins for the network: gstack's repository's tags, its release's source (a few files),
# Playwright's browsers.json and the first fetch of a browser; the installer is a stand-in too.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from adapters.gstack_adapter import sender, upgrade
from harness.entries import install, local_pins, registry, upstream

NEW = {"tag": "v1.111.1.0", "commit": "2f2e799f262306c130b2c251f99dbd0311b74cbe"}
BUN = """GSTACK_BUN_DEFAULT="1.4.5"
gstack_bun_archive_sha256() {{
  case "${{2:-$GSTACK_BUN_TESTED}}" in
    1.4.5) case "$1" in
      darwin-aarch64) echo {} ;;
      darwin-x64) echo {} ;;
      linux-x64) echo {} ;;
      linux-aarch64) echo {} ;;
      windows-x64) echo {} ;;
      *) return 1 ;;
    esac ;;
  esac
}}
""".format("a" * 64, "b" * 64, "c" * 64, "d" * 64, "f" * 64)
LOCK = """{
  "packages": {
    "playwright-core": ["playwright-core@1.65.2", "", { "bin": { "playwright-core": "cli.js" } }, "sha512-AAAA"],
  }
}
"""


# Writes a stand-in of gstack's release at ``root``: its Bun records, its lock, every skill the
# shipped list has, and one it adds.
def _release(root: Path, *, drop: str = "") -> Path:
    shipped = registry.load_one("gstack").manifest.pack.skills
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "gstack-bun-version.sh").write_text(BUN)
    (root / "bun.lock").write_text(LOCK)
    for s in shipped:
        if s.path != drop:
            (root / s.path).mkdir(parents=True, exist_ok=True)
            (root / s.path / "SKILL.md").write_text(f"---\nname: {s.name}\n---\n")
    (root / "ci-audit").mkdir()
    (root / "ci-audit" / "SKILL.md").write_text("---\nname: ci-audit\n---\n")
    return root


@pytest.fixture
def net(monkeypatch):
    fetched = []
    monkeypatch.setattr(upgrade, "latest", lambda repo=upgrade.REPO: dict(NEW))
    monkeypatch.setattr(upgrade, "playwright_browsers", lambda v, i: {
        "chromium": ("1255", "159.0.8154.6"), "chromium-headless-shell": ("1255", "159.0.8154.6")})
    monkeypatch.setattr(upgrade, "first_fetch",
                        lambda url: (fetched.append(url) or ("e" * 64, 1234)))
    # (Its start is seen live in tests/entries/test_start_check.py.)
    monkeypatch.setattr(upgrade, "starts", lambda entry: None)
    return fetched


# gstack's own Bun records and its lock's Playwright are read as gstack writes them.
def test_it_reads_gstacks_own_records(tmp_path):
    root = _release(tmp_path / "r")
    default, records = upgrade.bun_records(root)
    assert default == "1.4.5" and records["1.4.5"]["linux-x64"] == "c" * 64
    assert upgrade.lock_package(LOCK, "playwright-core") == ("1.65.2", "sha512-AAAA")
    assert upgrade.newer({"tag": "v1.111.1.0"}, {"tag": "v1.104.1.0"})
    assert not upgrade.newer({"tag": "v1.104.1.0"}, {"tag": "v1.104.1.0"})


# The plan: Bun by gstack's own sha256s on every platform; this computer's Chrome at the new
# revision by the sha256 recorded on first fetching it; the shipped skills still there and the
# one it adds, asked about every time; one it dropped is gone.
def test_the_plan_takes_what_the_release_changes(tmp_path, net):
    e = registry.load_one("gstack")
    drop = "retro"
    root = _release(tmp_path / "r", drop=drop)
    upstream.write_record(root, repo=upgrade.REPO, commit=NEW["commit"], tag=NEW["tag"],
                          licence="MIT", imported="2026-12-13")
    p = upgrade.plan(e, root)
    rel = p["install.release"]["linux-x64"]
    assert rel["url"].endswith("/bun-v1.4.5/bun-linux-x64.zip") and rel["sha256"] == "c" * 64
    assert p["install.release"]["darwin-arm64"]["sha256"] == "a" * 64
    assert p["install.release"]["windows-x64"]["url"].endswith("/bun-v1.4.5/bun-windows-x64.zip")
    assert p["install.release"]["windows-x64"]["sha256"] == "f" * 64
    here = install.platform_key()
    tos = [f["to"] for f in p["install.extra"][here]]
    # (Windows pins Chrome Headless Shell alone: the full Chrome does not start in its jail.)
    full = here != "windows-x64"
    assert ("browsers/chromium-1255" in tos) == full
    assert "browsers/chromium_headless_shell-1255" in tos
    assert all("159.0.8154.6" in u for u in net) and len(net) == 1 + full
    names = {s["name"]: s for s in p["pack.skills"]}
    assert names["ci-audit"]["risk"] == "R3" and "v1.111.1.0" in names["ci-audit"]["note"]
    assert "retro" not in names and "office-hours" in names
    m = local_pins.patched(e.manifest, p)
    assert m.install.release["linux-x64"].sha256 == "c" * 64


# Approved, installed and applied: the registry gives the upgraded gstack (its commit, source
# and skills), the shipped one stays loadable as it was; going back drops it at once.
def test_an_approved_upgrade_is_installed_applied_and_undone(tmp_path, net, monkeypatch):
    def fetch(repo, commit, work, keep=(), *, use_mirror=True):
        _release(Path(work))
        return "upstream"

    installed = []
    monkeypatch.setattr(upstream, "fetch", fetch)
    monkeypatch.setattr(install, "install", lambda entry, **kw: installed.append(entry) or "ok")
    e = registry.get("gstack")
    rec = local_pins.approve(e, NEW, run="r1")
    assert rec["state"] == "approved" and rec["from"]["tag"] == e.manifest.upstream.tag
    rec = local_pins.install_upgrade("gstack")
    assert rec["state"] == "ready", rec
    assert installed and installed[0].manifest.upstream.commit == NEW["commit"]
    now = registry.get("gstack")
    assert now.manifest.upstream.tag == NEW["tag"]
    assert now.source_dir == local_pins.source_dir("gstack", NEW["commit"])
    assert "ci-audit" in {s.name for s in now.manifest.pack.skills}
    assert registry.load_one("gstack").manifest.upstream.commit != NEW["commit"]
    v = local_pins.view(now)
    assert v["local"]["state"] == "ready" and "patches" not in v["local"]
    # A changed copy of its source is refused: the shipped pin is used.
    (local_pins.source_dir("gstack", NEW["commit"]) / "ci-audit" / "SKILL.md").write_text("x")
    local_pins._APPLIED.clear()
    assert registry.get("gstack").manifest.upstream.commit != NEW["commit"]
    local_pins.forget("gstack")
    assert local_pins.read("gstack") is None
    assert registry.get("gstack").manifest.upstream.commit == e.manifest.upstream.commit


# A failed install is kept with why; the shipped pin stays.
def test_a_failed_upgrade_says_why(tmp_path, net, monkeypatch):
    monkeypatch.setattr(upstream, "fetch", lambda *a, **k: _release(Path(a[2])) and "upstream")

    def boom(entry, **kw):
        raise install.InstallError("refused: its build made no gstack/browse/dist/browse")

    monkeypatch.setattr(install, "install", boom)
    e = registry.get("gstack")
    local_pins.approve(e, NEW)
    rec = local_pins.install_upgrade("gstack")
    assert rec["state"] == "failed" and "browse" in rec["error"]
    assert registry.get("gstack").manifest.upstream.commit == e.manifest.upstream.commit
    local_pins.forget("gstack")


class _Ctx:
    def __init__(self, choice):
        self.entry = registry.get("gstack")
        self.asked = []
        self.choice = choice

    def ask(self, question, choices):
        self.asked.append((question, choices))
        return {"answered": self.choice is not None, "choice": self.choice}


# The sender: Haskap reads the newest release itself and asks the person with what it would
# install; their yes starts the install in a process of its own; their no changes nothing; on
# the newest release nothing is asked.
def test_the_run_asks_haskap_which_asks_the_person(net, monkeypatch):
    started = []
    monkeypatch.setattr(local_pins, "start", lambda i: started.append(i))
    no = _Ctx(1)
    got = sender.upgrade({"op": "send", "sender": "gstack-upgrade"}, no)
    assert not got["sent"] and not started and local_pins.read("gstack") is None
    q, choices = no.asked[0]
    assert NEW["tag"] in q and "sha256" in q and choices == ["Upgrade", "Not now"]
    yes = _Ctx(0)
    got = sender.upgrade({"op": "send", "sender": "gstack-upgrade"}, yes)
    assert got["sent"] and started == ["gstack"] and NEW["tag"] in got["text"]
    assert local_pins.read("gstack")["state"] == "approved"
    local_pins.forget("gstack")
    monkeypatch.setattr(upgrade, "latest", lambda repo=upgrade.REPO: {
        "tag": registry.get("gstack").manifest.upstream.tag, "commit": "0" * 40})
    same = _Ctx(0)
    got = sender.upgrade({}, same)
    assert not got["sent"] and not same.asked and "newest" in got["text"]
    assert sender.SENDERS == {"gstack-upgrade": sender.upgrade}


# gstack's Setup shows its version: as shipped, then the upgrade; Go back drops it.
def test_its_setup_shows_the_version_and_goes_back(net, monkeypatch):
    from harness.entries import setup

    e = registry.get("gstack")
    v = setup._version(e)
    assert v["shipped"]["tag"] == e.manifest.upstream.tag and v["local"] is None
    local_pins.write("gstack", {"entry": "gstack", **NEW, "from": v["shipped"], "state": "failed",
                                "error": "InstallError: no network", "patches": {}})
    v = setup._version(e)
    assert v["local"]["state"] == "failed" and v["local"]["busy"] is False
    local_pins.forget("gstack")
    assert setup._version(e)["local"] is None
    assert json.loads(json.dumps(v))  # (served as JSON)
