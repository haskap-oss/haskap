# tests/entries/test_nonfree_science_skills.py
# Purpose: Checks the scientific skills whose own licences are not free, each its own entry in
#   the non-free area (as CodeQL is): What-If Oracle (CC BY-NC-SA 4.0), DeepSpot-M (PolyForm
#   Noncommercial 1.0.0) and Rowan (Rowan's own terms). Each one's pin and partial source,
#   unchanged at Scientific Skills' commit; its area, licence line and the question Haskap asks
#   before a plan uses it; that Scientific Skills (main) does not carry it; and its brief. For
#   DeepSpot-M and Rowan also what they install, the account each needs (its key reaching the
#   run only through Haskap's account store, with stand-in keys: no real account is used), the
#   hosts each may reach, their risk, and that Rowan's skill is never mirrored.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

import pytest

from harness.entries import accounts, areas, packs, registry, upstream

ID = "what-if-oracle"
SCIENCE = "scientific-skills"
# Each non-free scientific skill: its id, its licence and its SKILL.md's own licence line.
NON_FREE = {
    "what-if-oracle": ("CC-BY-NC-SA-4.0", "license: CC BY-NC-SA 4.0"),
    "deepspot-m": ("PolyForm-Noncommercial-1.0.0", "license: PolyForm-Noncommercial-1.0.0"),
    "rowan": ("LicenseRef-Rowan-Terms", "license: Proprietary (API key required)"),
}


def _entry(entry_id: str = ID) -> registry.Entry:
    e = registry.get(entry_id)
    assert e is not None
    return e


@pytest.mark.parametrize("entry_id", sorted(NON_FREE))
def test_each_is_pinned_in_the_non_free_area_unchanged_with_its_licences(entry_id):
    e = _entry(entry_id)
    m = e.manifest
    licence, line = NON_FREE[entry_id]
    assert str(e.source_dir).endswith(f"{upstream.NONFREE}/{entry_id}")
    assert e.source_refusal() == "" and packs.problems(e) == []
    rec = upstream.read_record(e.source_dir)
    assert rec["commit"] == m.upstream.commit == registry.get(SCIENCE).manifest.upstream.commit
    assert rec["repo"] == m.upstream.repo == registry.get(SCIENCE).manifest.upstream.repo
    assert rec["licence"] == m.upstream.licence == licence
    assert set(rec["paths"]) == {"LICENSE.md", f"skills/{entry_id}"}
    front = (e.source_dir / f"skills/{entry_id}/SKILL.md").read_text(encoding="utf-8")[:2000]
    assert line in front
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    assert [s.path for s in m.pack.skills] == [f"skills/{entry_id}"]


@pytest.mark.parametrize("entry_id", sorted(NON_FREE))
def test_scientific_skills_does_not_carry_it_and_says_where_it_is(entry_id):
    main = registry.get(SCIENCE)
    assert entry_id not in {s.name for s in main.manifest.pack.skills}
    assert not (main.source_dir / "skills" / entry_id).exists()
    header = (main.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert f"adapters/{entry_id.replace('-', '_')}_adapter" in header
    assert "Not even imported" not in header


def test_it_is_non_free_and_asks_whether_the_work_is_non_commercial():
    m = _entry().manifest
    assert areas.area(m) == areas.NON_FREE and areas.needs(m) == ()
    assert areas.licence_line(m) == "CC BY-NC-SA 4.0 · non-free"
    assert areas.terms(m.upstream.licence)[1] == "non-commercial"
    assert areas.question(m) == (f"{ID} is free for non-commercial use only. Is this work "
                                 "non-commercial?")
    assert m.shelf == "research" and m.group == "plans"


def test_deepspot_m_is_non_free_and_asks_whether_the_work_is_non_commercial():
    m = _entry("deepspot-m").manifest
    assert areas.area(m) == areas.NON_FREE and areas.needs(m) == ()
    assert areas.licence_line(m) == "PolyForm Noncommercial 1.0.0 · non-free"
    assert areas.question(m) == ("deepspot-m is free for non-commercial use only. Is this work "
                                 "non-commercial?")
    assert m.shelf == "research"


def test_rowan_is_non_free_on_its_own_terms_and_asks_about_the_persons_plan():
    m = _entry("rowan").manifest
    assert areas.area(m) == areas.NON_FREE and areas.needs(m) == ()
    assert areas.licence_line(m) == "Rowan Terms · non-free"
    assert areas.licence_short(m) == "Rowan Terms · non-free"
    allows, limit = areas.terms(m.upstream.licence)
    assert limit == "own-plan" and "your own Rowan account" in allows
    assert "may not be copied" in allows
    assert areas.question(m).startswith("rowan is used under its maker's terms with your own "
                                        "account")
    assert m.shelf == "research"


def test_its_brief_names_its_skill_and_the_ask_tool(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert f"{_entry().source_dir}/skills/what-if-oracle/" in text
    assert "mcp__haskap-ask__ask_person" in text and "<!--" not in text


@pytest.mark.parametrize("entry_id", ["deepspot-m", "rowan"])
def test_its_brief_names_its_skill_its_key_and_the_ask_tool(entry_id):
    e = _entry(entry_id)
    raw = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert f"{{source}}/skills/{entry_id}/" in raw
    assert "mcp__haskap-ask__ask_person" in raw
    key = {"deepspot-m": "HF_TOKEN", "rowan": "ROWAN_API_KEY"}[entry_id]
    assert f"`{key}`" in raw and "never print it" in raw.lower()
    # Nothing is installed while it runs: the skill's own install line is skipped.
    assert "skip it" in raw


# ------------------------------------------------------------------ DeepSpot-M

def test_deepspot_m_installs_its_package_and_pytorch_by_hash_and_its_tiler():
    e = _entry("deepspot-m")
    i = e.manifest.install
    assert i.method == "pip-venv" and i.python == "3.12" and e.manifest.pack.python == "venv"
    lock = (e.adapter_dir / i.lockfile).read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+) \\", lock, re.MULTILINE))
    # The versions its SKILL.md was checked with.
    assert pins["deepspotm"] == "1.0.0" and pins["transformers"] == "5.18.0"
    assert pins["peft"] == "0.21.1" and pins["lightning"] == "2.6.6"
    assert pins["huggingface-hub"] == "1.33.0" and "anndata" in pins and "timm" in pins
    assert "torch-2.7.1%2Bcpu-cp312" in lock and "torchvision-0.22.1%2Bcpu-cp312" in lock
    # Every requirement is pinned by hash.
    blocks = re.split(r"\n(?=\S)", lock.strip())
    assert all("--hash=sha256:" in b for b in blocks if not b.startswith("#"))
    # Its optional tiling, on Python 3.10, as its SKILL.md says, with OpenSlide preloaded.
    tiler = i.environments["histolab"]
    assert tiler.python == "3.10" and tiler.builds and tiler.build_requirements
    assert "histolab==0.7.0" in (e.adapter_dir / tiler.lockfile).read_text(encoding="utf-8")
    assert tiler.preload == ("{site}/openslide_bin/libopenslide.so.1",)
    # Its gated weights are never installed, carried or mirrored: no data is pinned.
    assert i.data == () and i.extra == {}


# Returns: The URL requirement lines of lockfile text ``lock`` for package ``name``, by the
#   environment marker each carries ("" for one with none).
def _url_pins(lock: str, name: str) -> dict[str, str]:
    return {marker: url for url, marker in re.findall(
        rf"^{name} @ (\S+)(?: ; ([^\\\n]+?))? \\$", lock, re.MULTILINE)}


def test_deepspot_m_pins_pytorchs_cpu_builds_for_each_linux_it_runs_on():
    e = _entry("deepspot-m")
    m = e.manifest
    # Linux x86-64 and arm64; not a Mac, where histolab's openslide-python would be built.
    assert m.compute.platforms == ("linux-x64", "linux-arm64")
    assert "openslide-python" in (e.adapter_dir / m.install.environments["histolab"].builds
                                  ).read_text(encoding="utf-8")
    lock = (e.adapter_dir / m.install.lockfile).read_text(encoding="utf-8")
    base = "https://download-r2.pytorch.org/whl/cpu/"
    for name, version, arm in (("torch", "2.7.1", "2.7.1%2Bcpu"),
                               ("torchvision", "0.22.1", "0.22.1")):
        assert _url_pins(lock, name) == {
            "platform_machine == 'x86_64' and sys_platform == 'linux'":
                f"{base}{name}-{version}%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl",
            "platform_machine == 'aarch64' and sys_platform == 'linux'":
                f"{base}{name}-{arm}-cp312-cp312-manylinux_2_28_aarch64.whl"}
        # Each by the one sha256 the PyTorch project's index gives for it.
        for url in _url_pins(lock, name).values():
            assert re.search(rf"^{name} @ {re.escape(url)} ;[^\n]*\\\n"
                             r"    --hash=sha256:[0-9a-f]{64}\n    # via", lock, re.MULTILINE)

# On a Mac it runs in the Mac's Linux VM, as arm64 Linux (harness.machines.local_vm): until
# that VM is set up, it says so.
def test_on_a_mac_deepspot_m_runs_in_the_macs_linux_vm(monkeypatch):
    from harness.entries import install, support
    from harness.machines import local_vm

    monkeypatch.setattr(support.sys, "platform", "darwin")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    monkeypatch.setattr(local_vm, "state", dict)
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    m = registry.get("deepspot-m").manifest
    assert local_vm.reason(m) == "runs only on Linux"
    assert "runs in this Mac's Linux VM" in local_vm.refusal(m.name, local_vm.reason(m))
    monkeypatch.setattr(local_vm, "state", lambda: {"ready": True})
    assert local_vm.refusal(m.name, local_vm.reason(m)) == ""



def test_deepspot_m_asks_for_the_persons_hugging_face_token_for_its_gated_weights():
    m = _entry("deepspot-m").manifest
    assert m.accounts == ("huggingface",)
    use = m.account_use["huggingface"]
    assert use.required and "gated" in use.why
    assert accounts.ACCOUNTS["huggingface"].fields[0].env == "HF_TOKEN"
    # The revision its SKILL.md pins, an immutable commit, in the brief and the manifest.
    rev = "48be27af436a50e5c74175680ac2b7b2596a506b"
    e = _entry("deepspot-m")
    assert f'revision="{rev}"' in (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert rev in (e.source_dir / "skills/deepspot-m/SKILL.md").read_text(encoding="utf-8")
    assert rev in (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert any("huggingface.co/ratschlab/DeepSpotM" in n for n in m.notices)


def test_deepspot_m_reaches_only_hugging_face_and_says_its_risk():
    m = _entry("deepspot-m").manifest
    assert m.network.web == "none" and m.network.search == "none"
    assert "huggingface.co" in m.network.hosts
    assert all(h == "huggingface.co" or h.endswith(".hf.co") for h in m.network.hosts)
    assert m.risk.tier == "R2" and m.pack.tier == "R2"
    assert any("gated weights" in r for r in m.risk.reasons)
    assert any("clinical" in r for r in m.risk.reasons)


# ------------------------------------------------------------------ Rowan

def test_rowan_installs_its_client_by_hash():
    e = _entry("rowan")
    i = e.manifest.install
    assert i.method == "pip-venv" and i.python == "3.12" and e.manifest.pack.python == "venv"
    lock = (e.adapter_dir / i.lockfile).read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+) \\", lock, re.MULTILINE))
    assert pins["rowan-python"] == "3.2.0" and pins["stjames"] == "0.0.279"
    assert "rdkit" in pins
    blocks = re.split(r"\n(?=\S)", lock.strip())
    assert all("--hash=sha256:" in b for b in blocks if not b.startswith("#"))


def test_rowan_needs_the_persons_own_rowan_key_and_reaches_only_rowans_api():
    m = _entry("rowan").manifest
    assert m.accounts == ("rowan",)
    assert m.account_use["rowan"].required
    acct = accounts.ACCOUNTS["rowan"]
    assert [f.env for f in acct.fields] == ["ROWAN_API_KEY"] and acct.fields[0].secret
    assert acct.billed and acct.url.startswith("https://labs.rowansci.com/")
    assert m.network.hosts == ("api.rowansci.com",) and m.network.web == "none"
    assert m.risk.tier == "R3" and m.pack.tier == "R3"
    assert any("credits" in r and accounts.BILLED_WORDS in r for r in m.risk.reasons)


def test_rowans_key_reaches_its_run_only_from_the_account_store(tmp_path, monkeypatch):
    # A stand-in key: no Rowan account is used, nothing is sent.
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    m = _entry("rowan").manifest
    assert accounts.env_for(m) == {}
    assert accounts.uses(m)[0]["required"] is True and not accounts.connected("rowan")
    accounts.save("rowan", {"ROWAN_API_KEY": "stand-in-rowan-key-0000"})
    assert accounts.env_for(m) == {"ROWAN_API_KEY": "stand-in-rowan-key-0000"}
    row = accounts.status(["rowan"])[0]
    assert row["connected"] and "stand-in-rowan-key-0000" not in str(row)
    # DeepSpot-M is never given Rowan's key, nor Rowan a Hugging Face token.
    assert accounts.env_for(_entry("deepspot-m").manifest) == {}
    accounts.save("huggingface", {"HF_TOKEN": "hf_stand_in_0000"})
    assert accounts.env_for(_entry("deepspot-m").manifest) == {"HF_TOKEN": "hf_stand_in_0000"}
    assert accounts.env_for(m) == {"ROWAN_API_KEY": "stand-in-rowan-key-0000"}


def test_rowans_skill_is_never_mirrored_and_each_install_fetches_it_from_its_original():
    from scripts import build_mirror

    pins, _items, _ = build_mirror.collect(only=("rowan", "deepspot-m", "what-if-oracle"))
    by = {p.entry: p for p in pins}
    assert by["rowan"].status == "refused" and "never copied" in by["rowan"].reason
    assert by["deepspot-m"].status == "mirror" and by["what-if-oracle"].status == "mirror"
    # The repository keeps only its record; the source is fetched at the pinned commit.
    e = _entry("rowan")
    assert upstream.read_record(e.source_dir)["commit"] == e.manifest.upstream.commit
    assert "not redistributed" in (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8").lower()
