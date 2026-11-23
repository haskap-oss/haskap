# tests/entries/test_burp_suite_pack.py
# Purpose: Checks the Burp Suite entry: PortSwigger's Burp Suite desktop JAR (pinned by the sha256
#   PortSwigger publishes) on Temurin JDK 25 for every computer, in the non-free area
#   (PortSwigger's terms; its source record in nonfree_upstream/burp-suite holding the Burp Suite
#   Professional Licence Agreement; labelled "non-free"; asked about before a plan uses it), with
#   the security tools; Trail of Bits Skills' burpsuite-project-parser skill given from that
#   pack's pinned source with the wrapper's own BURP_JAVA and BURP_JAR set; and the person's
#   licence kept in Burp's Java preferences in Haskap's folder for the entry, its sign-in Burp's
#   own in the person's terminal, signed in read only from whether that file is there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.entries import areas, install, manifest, packs, registry
from harness.entries import vendor_signins as accounts
from harness.haskap_agents import planner


def _entry() -> registry.Entry:
    e = registry.get("burp-suite")
    assert e is not None, "burp-suite is not listed in adapters/index.yaml"
    return e


def test_it_is_non_free_kept_apart_labelled_and_asked_about():
    e = _entry()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE
    assert areas.licence_line(m) == "PortSwigger Burp Terms · non-free"
    assert e.source_dir.parent.name == "nonfree_upstream"
    q, why = planner.licence_question("burp-suite")
    assert why == "" and "your plan" in q["question"]
    assert "Professional needs your own paid licence" in areas.terms(m.upstream.licence)[0]
    assert m.shelf == registry.get("trail-of-bits-skills").manifest.shelf


def test_its_jar_and_java_are_pinned_for_every_computer():
    m = _entry().manifest
    assert set(m.install.release) == set(manifest.DEFAULT_PLATFORMS)
    for d in m.install.release.values():
        assert "OpenJDK25U-jdk_" in d.url and len(d.sha256) == 64 and d.to == "jdk"
    (jar,) = m.install.data
    assert jar.url.startswith("https://portswigger.net/burp/releases/download?")
    assert "version=2026.11.2" in jar.url and jar.to == "burp/burpsuite_desktop.jar"
    assert jar.sha256 == "ddd11e506bbbee7491c120901722a8bbd79d64d1298afceee1d334d27981516b"
    assert m.pack.env == {"BURP_JAVA": "{install}/jdk/bin/java",
                          "BURP_JAR": "{install}/burp/burpsuite_desktop.jar"}


def test_it_gives_trail_of_bits_burp_skill_from_that_packs_source():
    e = _entry()
    tob = registry.get("trail-of-bits-skills")
    (name, folder), = packs.skills(e)
    assert name == "burpsuite-project-parser"
    assert tob.source_dir.resolve() in folder.parents
    assert (folder / "scripts" / "burp-search.sh").is_file()


def test_its_licence_is_burps_own_preferences_in_haskaps_folder(tmp_path, monkeypatch):
    e = _entry()
    a = e.manifest.pack.account
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "inst")
    card = accounts.card(e)
    where = accounts.folder("burp-suite")
    # Required, its own window on the person's screen: a plan waits until it is signed in.
    assert card["required"] is True and card["how"] == "window" and card["vendor"] == "Burp Suite"
    assert accounts.blocker(e) == "Sign in to Burp Suite first."
    got = accounts.launch(e, "signin")
    assert got["argv"] == [f"{tmp_path}/inst/jdk/bin/java", "-jar",
                           f"{tmp_path}/inst/burp/burpsuite_desktop.jar"]
    assert got["env"]["JAVA_TOOL_OPTIONS"] == f"-Djava.util.prefs.userRoot={where}/java-prefs"
    assert accounts.env(a, where) == {
        "JAVA_TOOL_OPTIONS": f"-Djava.util.prefs.userRoot={where}/java-prefs"}
    prefs = tmp_path / "acct" / "java-prefs/.userPrefs/burp"
    prefs.mkdir(parents=True)
    assert not accounts.signed_in(a, tmp_path / "acct")
    (prefs / "prefs.xml").write_text("<not read/>")
    assert accounts.signed_in(a, tmp_path / "acct")
