# tests/entries/test_nonfree_science_skills.py
# Purpose: Checks the scientific skills whose own licences are not free, each a non-free part of
#   Scientific Skills (manifest nonfree_parts): What-If Oracle (CC BY-NC-SA 4.0), DeepSpot-M
#   (PolyForm Noncommercial 1.0.0) and Rowan (Rowan's own terms). Each one's pin and partial
#   source, unchanged at Scientific Skills' commit, kept apart in
#   nonfree_upstream/scientific-skills/<part>; Scientific Skills' area its own licence's, each
#   part's licence line on its card and the question Haskap asks before a plan uses it; that its
#   main copy does not carry them; their brief; their restore. For DeepSpot-M and Rowan also what
#   they install, the account each uses (its key reaching the run only through Haskap's account
#   store, with stand-in keys: no real account is used), their risk, and that Rowan's skill is
#   never mirrored.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

import pytest

from harness.entries import accounts, areas, manifest, packs, registry, upstream
from tests.support.sources import assert_source

SCIENCE = "scientific-skills"
# Each non-free part: its licence and its SKILL.md's own licence line.
NON_FREE = {
    "what-if-oracle": ("CC-BY-NC-SA-4.0", "license: CC BY-NC-SA 4.0"),
    "deepspot-m": ("PolyForm-Noncommercial-1.0.0", "license: PolyForm-Noncommercial-1.0.0"),
    "rowan": ("LicenseRef-Rowan-Terms", "license: Proprietary (API key required)"),
}


def _entry() -> registry.Entry:
    e = registry.get(SCIENCE)
    assert e is not None
    return e


def test_they_are_parts_of_scientific_skills_not_entries():
    listed = set(registry.listed())
    assert not set(NON_FREE) & listed
    m = _entry().manifest
    assert set(m.nonfree_parts) == set(NON_FREE)
    # The entry's area is its own licence's (MIT, main), never its parts'.
    assert areas.area(m) == areas.MAIN and areas.question(m) == ""


@pytest.mark.parametrize("part", sorted(NON_FREE))
def test_each_is_pinned_apart_unchanged_with_its_licences(part):
    e = _entry()
    m = e.manifest
    licence, line = NON_FREE[part]
    d = e.part_dir(part)
    assert d.as_posix().endswith(f"{upstream.NONFREE}/{SCIENCE}/{part}")
    assert manifest.part_path(m, part) == f"{upstream.NONFREE}/{SCIENCE}/{part}"
    assert_source(e)
    assert packs.problems(e) == []
    assert upstream.refusal(d, m.upstream.commit) == ""
    rec = upstream.read_record(d)
    assert rec["commit"] == m.upstream.commit and rec["repo"] == m.upstream.repo
    assert rec["licence"] == m.nonfree_parts[part].licence == licence
    assert set(rec["paths"]) == {"LICENSE.md", f"skills/{part}"}
    front = (d / f"skills/{part}/SKILL.md").read_text()[:2000]
    assert line in front
    for f in m.nonfree_parts[part].licence_files:
        assert (d / f).is_file(), f
    # Offered from its own copy, never from the entry's main one.
    (s,) = [s for s in m.pack.skills if s.name == part]
    assert s.part == part and s.path == f"skills/{part}"
    assert dict(packs.skills(e))[part] == (d / s.path).resolve()
    assert not (e.source_dir / "skills" / part).exists()


@pytest.mark.parametrize("part, line, limit", [
    ("what-if-oracle", "CC BY-NC-SA 4.0 · non-free", "non-commercial"),
    ("deepspot-m", "PolyForm Noncommercial 1.0.0 · non-free", "non-commercial"),
    ("rowan", "Rowan Terms · non-free", "own-plan")])
def test_each_shows_its_own_licence_and_is_asked_about(part, line, limit):
    m = _entry().manifest
    v = areas.part(m, part)
    assert v.id == f"{SCIENCE}/{part}" and areas.area(v) == areas.NON_FREE
    assert areas.licence_line(v) == line and areas.terms(v.upstream.licence)[1] == limit
    facts = {f["part"]: f for f in areas.part_facts(m)}
    assert facts[part]["licence_line"] == line and facts[part]["skills"] == [part]
    q = areas.question(v)
    if limit == "non-commercial":
        assert q == f"{SCIENCE}/{part} is free for non-commercial use only. Is this work non-commercial?"
    else:
        assert q.startswith(f"{SCIENCE}/{part} is used under its maker's terms with your own account")
        allows = areas.terms(v.upstream.licence)[0]
        assert "your own Rowan account" in allows and "may not be copied" in allows


def test_a_plan_with_scientific_skills_is_asked_about_each_part():
    from harness.haskap_agents import planner

    steps = [{"entry": SCIENCE, "does": "check the plan"}]
    problems = planner.licence_problems({}, steps)
    assert len(problems) == 3 and all("ask the person first" in p for p in problems)
    q, why = planner.licence_question(f"{SCIENCE}/what-if-oracle")
    assert q is not None and q["entry"] == f"{SCIENCE}/what-if-oracle", why
    # Never offered the entry itself as the "free alternative" to its own part.
    assert all(f"use:{SCIENCE}" != o["value"] for o in q["options"])
    said = {"setup": {"licence_use": {f"{SCIENCE}/{p}": {"answer": "non-commercial",
                                                          "label": "Yes"}
                                      for p in NON_FREE}}}
    said["setup"]["licence_use"][f"{SCIENCE}/rowan"]["answer"] = "allowed"
    assert planner.licence_problems(said, steps) == []


def test_its_card_shows_each_parts_licence():
    from harness.ui import entries_routes

    got = entries_routes.card(_entry())["nonfree_parts"]
    assert {f["part"] for f in got} == set(NON_FREE)
    assert all(f["licence_line"].endswith("non-free") and f["allows"] for f in got)
    js = (registry.root() / "harness/ui/page/catalog.js").read_text(encoding="utf-8")
    assert "e.nonfree_parts" in js and "catalog-nonfree-part" in js


def test_its_brief_names_their_environments_keys_and_the_ask_tool():
    e = _entry()
    raw = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in raw
    for key in ("HF_TOKEN", "ROWAN_API_KEY"):
        assert f"`{key}`" in raw
    assert "never print it" in raw.lower() and "skip it" in raw
    # (Each environment's interpreter where it is on this computer: {bin} and {exe}.)
    assert "{install}/envs/rowan/{bin}/python{exe}" in raw \
        and "{install}/envs/deepspot/{bin}/python{exe}" in raw


# ------------------------------------------------------------------ DeepSpot-M

def test_deepspot_m_installs_its_package_and_pytorch_by_hash_and_its_tiler():
    e = _entry()
    i = e.manifest.install
    env = i.environments["deepspot"]
    lock = (e.adapter_dir / env.lockfile).read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+) \\", lock, re.MULTILINE))
    # The versions its SKILL.md was checked with.
    assert pins["deepspotm"] == "1.0.0" and pins["transformers"] == "5.18.0"
    assert pins["peft"] == "0.21.1" and pins["lightning"] == "2.6.6"
    assert pins["huggingface-hub"] == "1.33.0" and "anndata" in pins and "timm" in pins
    assert "torch-2.7.1%2Bcpu-cp312" in lock and "torchvision-0.22.1%2Bcpu-cp312" in lock
    # Every requirement is pinned by hash.
    blocks = re.split(r"\n(?=\S)", lock.strip())
    assert all("--hash=sha256:" in b for b in blocks if not b.startswith("#"))
    # Its tiling, on Python 3.10, as its SKILL.md says, with OpenSlide preloaded: the entry's
    # histolab environment.
    tiler = i.environments["histolab"]
    assert tiler.python == "3.10" and tiler.builds and tiler.build_requirements
    assert "histolab==0.7.0" in (e.adapter_dir / tiler.lockfile).read_text(encoding="utf-8")
    assert tiler.preload == ("{site}/openslide_bin/libopenslide.so.1",)
    # Its gated weights are never installed, carried or mirrored: no data pins them.
    assert not any("DeepSpotM" in d.url for d in i.data)


# Returns: The URL requirement lines of lockfile text ``lock`` for package ``name``, by the
#   environment marker each carries ("" for one with none).
def _url_pins(lock: str, name: str) -> dict[str, str]:
    return {marker: url for url, marker in re.findall(
        rf"^{name} @ (\S+)(?: ; ([^\\\n]+?))? \\$", lock, re.MULTILINE)}


# deepspot-m's PyTorch and torchvision are PyTorch's own CPU builds, pinned by URL for Linux
# x86-64, Linux arm64 and Windows x64 alike.
def test_deepspot_m_pins_pytorchs_cpu_builds_for_each_platform():
    e = _entry()
    lock = (e.adapter_dir / e.manifest.install.environments["deepspot"].lockfile).read_text(encoding="utf-8")
    base = "https://download-r2.pytorch.org/whl/cpu/"
    for name, version, arm in (("torch", "2.7.1", "2.7.1%2Bcpu"),
                               ("torchvision", "0.22.1", "0.22.1")):
        assert _url_pins(lock, name) == {
            "platform_machine == 'x86_64' and sys_platform == 'linux'":
                f"{base}{name}-{version}%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl",
            "platform_machine == 'aarch64' and sys_platform == 'linux'":
                f"{base}{name}-{arm}-cp312-cp312-manylinux_2_28_aarch64.whl",
            "sys_platform == 'win32'": f"{base}{name}-{version}%2Bcpu-cp312-cp312-win_amd64.whl"}


def test_deepspot_m_uses_the_persons_hugging_face_token_for_its_gated_weights():
    e = _entry()
    m = e.manifest
    assert "huggingface" in m.accounts
    use = m.account_use["huggingface"]
    # Optional for the entry: only its deepspot-m part's weights need it.
    assert not use.required and "gated" in use.why
    assert accounts.ACCOUNTS["huggingface"].fields[0].env == "HF_TOKEN"
    # The revision its SKILL.md pins, an immutable commit, in the brief, the manifest and its
    # model cache.
    rev = "48be27af436a50e5c74175680ac2b7b2596a506b"
    assert f'revision="{rev}"' in (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert rev in (e.part_dir("deepspot-m") / "skills/deepspot-m/SKILL.md").read_text(encoding="utf-8")
    assert [(r.repo, r.revision) for r in m.cache.revisions] == [("ratschlab/DeepSpotM", rev)]
    assert any("huggingface.co/ratschlab/DeepSpotM" in n for n in m.notices)


def test_deepspot_m_says_its_risk():
    m = _entry().manifest
    assert m.network.web == "public" and m.risk.tier == "R3"
    (s,) = [s for s in m.pack.skills if s.name == "deepspot-m"]
    assert s.risk == "R2"
    assert any("gated weights" in r for r in m.risk.reasons)
    assert any("clinical" in r for r in m.risk.reasons)
    assert m.compute.memory_mb >= 16384


# ------------------------------------------------------------------ Rowan

def test_rowan_installs_its_client_by_hash():
    e = _entry()
    lock = (e.adapter_dir / e.manifest.install.environments["rowan"].lockfile).read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+) \\", lock, re.MULTILINE))
    assert pins["rowan-python"] == "3.2.0" and pins["stjames"] == "0.0.279"
    assert "rdkit" in pins
    blocks = re.split(r"\n(?=\S)", lock.strip())
    assert all("--hash=sha256:" in b for b in blocks if not b.startswith("#"))


def test_rowan_uses_the_persons_own_rowan_key():
    m = _entry().manifest
    assert "rowan" in m.accounts and not m.account_use["rowan"].required
    acct = accounts.ACCOUNTS["rowan"]
    assert [f.env for f in acct.fields] == ["ROWAN_API_KEY"] and acct.fields[0].secret
    assert acct.billed and acct.url.startswith("https://labs.rowansci.com/")
    (s,) = [s for s in m.pack.skills if s.name == "rowan"]
    assert s.risk == "R3" and m.risk.tier == "R3"
    assert any("credits" in r and accounts.BILLED_WORDS in r for r in m.risk.reasons)


def test_rowans_key_reaches_its_run_only_from_the_account_store(tmp_path, monkeypatch):
    # A stand-in key: no Rowan account is used, nothing is sent.
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    m = _entry().manifest
    assert "ROWAN_API_KEY" not in accounts.env_for(m) and not accounts.connected("rowan")
    accounts.save("rowan", {"ROWAN_API_KEY": "stand-in-rowan-key-0000"})
    assert accounts.env_for(m)["ROWAN_API_KEY"] == "stand-in-rowan-key-0000"
    row = accounts.status(["rowan"])[0]
    assert row["connected"] and "stand-in-rowan-key-0000" not in str(row)


def test_rowans_skill_is_never_mirrored_and_each_install_fetches_it_from_its_original():
    from scripts import build_mirror

    pins, _items, _ = build_mirror.collect(only=(SCIENCE,))
    by = {p.entry: p for p in pins}
    assert by[f"{SCIENCE}/rowan"].status == "refused"
    assert "never copied" in by[f"{SCIENCE}/rowan"].reason
    assert by[f"{SCIENCE}/deepspot-m"].status == "mirror"
    assert by[f"{SCIENCE}/what-if-oracle"].status == "mirror"
    # The repository keeps only its record; the source is fetched at the pinned commit.
    e = _entry()
    assert upstream.read_record(e.part_dir("rowan"))["commit"] == e.manifest.upstream.commit


def test_restore_and_install_fetch_each_part():
    import subprocess
    import sys

    from harness.entries import install

    # The restore script names each part as <entry>/<part>; install restores each part's own
    # copy beside the entry's. (Run by Haskap's own Python, the one running these tests.)
    out = subprocess.run([sys.executable,
                          str(registry.root() / "scripts/upstream_restore.py"), "--non-free",
                          f"{SCIENCE}/what-if-oracle"], capture_output=True, text=True,
                         timeout=120, check=False)
    assert out.returncode == 0 and "what-if-oracle: unchanged" in out.stdout, out.stderr
    src = (registry.root() / "harness/entries/install.py").read_text(encoding="utf-8")
    assert "nonfree_parts" in src and install.install is not None
