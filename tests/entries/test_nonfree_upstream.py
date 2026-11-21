# tests/entries/test_nonfree_upstream.py
# Purpose: Checks the separate area for non-free source, nonfree_upstream/ (beside
#   catalog_upstream/ and system_upstream/): scripts/upstream_import.py --non-free imports into
#   it with the same record and tree hash, only for a licence that is not free
#   (harness.entries.areas), and a free licence is refused there (and a non-free one anywhere
#   else); a manifest's source.path is the folder its licence implies; the registry loads and
#   checks such an entry as it does any other; git ignores each of its folders whole, as it does
#   catalog_upstream/'s; and every entry's licence files are present, word for word, in its
#   upstream folder.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

from harness.entries import manifest, registry, upstream

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "b" * 40
REPO = "https://github.com/example/nc-skills"


@pytest.fixture
def importer(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("upstream_import_t",
                                                  ROOT / "scripts" / "upstream_import.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    files = {"LICENSE": "Attribution-NonCommercial 4.0 International\n",
             "skills/review/SKILL.md": "---\nname: review\n---\nReview.\n"}

    def fetch(repo, commit, work, keep=(), *, use_mirror=True):
        assert (repo, commit, use_mirror) == (REPO, COMMIT, False)
        for rel, text in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        return "upstream"

    monkeypatch.setattr(mod.upstream, "fetch", fetch)
    mod.files = files
    return mod


def test_a_non_free_import_goes_to_its_own_folder_with_the_same_record(tmp_path, importer):
    assert importer.main(["nc-skills", REPO, COMMIT, "--licence", "CC-BY-NC-4.0",
                          "--non-free"]) == 0
    dest = tmp_path / upstream.NONFREE / "nc-skills"
    rec = upstream.read_record(dest)
    assert rec["licence"] == "CC-BY-NC-4.0" and rec["commit"] == COMMIT
    assert rec["tree_sha256"] == upstream.tree_sha256(dest)
    assert upstream.refusal(dest, COMMIT) == ""
    assert (dest / "LICENSE").read_text() == importer.files["LICENSE"]
    assert not (tmp_path / upstream.CATALOG / "nc-skills").exists()


@pytest.mark.parametrize("args, why", [
    (["--licence", "MIT", "--non-free"], "MIT is a free licence"),
    (["--licence", "CC-BY-NC-4.0"], "is not a free licence"),
    (["--licence", "CC-BY-NC-4.0", "--system"], "is not a free licence"),
    (["--licence", "CC-BY-NC-4.0", "--non-free", "--system"], "choose one"),
])
def test_the_licence_decides_the_folder(tmp_path, importer, capsys, args, why):
    with pytest.raises(SystemExit):
        importer.main(["nc-skills", REPO, COMMIT, *args])
    assert why in capsys.readouterr().err
    assert not any((tmp_path / f).exists() for f in upstream.FOLDERS)


def test_one_id_names_one_source_across_the_three_folders(tmp_path, importer, capsys):
    (tmp_path / upstream.CATALOG / "nc-skills").mkdir(parents=True)
    with pytest.raises(SystemExit):
        importer.main(["nc-skills", REPO, COMMIT, "--licence", "CC-BY-NC-4.0", "--non-free"])
    assert "already in catalog_upstream/" in capsys.readouterr().err


def test_a_source_without_its_licence_file_is_refused(tmp_path, importer, capsys):
    del importer.files["LICENSE"]
    assert importer.main(["nc-skills", REPO, COMMIT, "--licence", "CC-BY-NC-4.0",
                          "--non-free"]) == 1
    assert "no licence file" in capsys.readouterr().err
    assert not (tmp_path / upstream.NONFREE / "nc-skills").exists()


# A repository that licenses each folder on its own (anthropics/skills: a LICENSE.txt in each
# skill's folder, none at the root) is imported in part when each folder kept has its licence;
# a kept folder without one is refused.
def test_a_partial_import_may_carry_a_licence_in_each_folder_kept(tmp_path, importer, capsys):
    del importer.files["LICENSE"]
    importer.files["skills/review/LICENSE.txt"] = "Apache License\n"
    assert importer.main(["nc-skills", REPO, COMMIT, "--licence", "CC-BY-NC-4.0",
                          "--non-free", "--keep", "skills/review"]) == 0
    dest = tmp_path / upstream.NONFREE / "nc-skills"
    assert (dest / "skills/review/LICENSE.txt").is_file() and not (dest / "LICENSE").exists()
    importer.files["skills/other/SKILL.md"] = "---\nname: other\n---\nOther.\n"
    assert importer.main(["nc-other", REPO, COMMIT, "--licence", "CC-BY-NC-4.0",
                          "--non-free", "--keep", "skills/review", "--keep",
                          "skills/other"]) == 1
    assert "nor one in each folder kept" in capsys.readouterr().err
    assert not (tmp_path / upstream.NONFREE / "nc-other").exists()


def _manifest_data(licence: str, path: str) -> dict:
    data = registry.get("premortem").manifest.model_dump(by_alias=True, mode="json")
    data.update(id="nc-skills", name="NC skills")
    data["upstream"].update(repo=REPO, commit=COMMIT, licence=licence)
    data["source"] = {"path": path}
    return data


def test_a_manifest_s_source_is_in_the_folder_its_licence_implies():
    ok = manifest.EntryManifest.model_validate(
        _manifest_data("CC-BY-NC-4.0", "nonfree_upstream/nc-skills"))
    assert ok.source.path == "nonfree_upstream/nc-skills"
    with pytest.raises(ValueError, match="nonfree_upstream/nc-skills .CC BY-NC 4.0 is not a free"):
        manifest.EntryManifest.model_validate(
            _manifest_data("CC-BY-NC-4.0", "catalog_upstream/nc-skills"))
    with pytest.raises(ValueError, match="must be catalog_upstream/nc-skills"):
        manifest.EntryManifest.model_validate(_manifest_data("MIT", "nonfree_upstream/nc-skills"))
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(
            _manifest_data("CC-BY-NC-4.0", "system_upstream/nc-skills"))


def test_the_registry_loads_and_checks_a_non_free_entry_as_any_other(tmp_path, importer):
    assert importer.main(["nc-skills", REPO, COMMIT, "--licence", "CC-BY-NC-4.0",
                          "--non-free"]) == 0
    data = _manifest_data("CC-BY-NC-4.0", "nonfree_upstream/nc-skills")
    data["pack"]["skills"] = [{"name": "review", "path": "skills/review"}]
    adapters = tmp_path / "adapters"
    (adapters / "nc_skills_adapter").mkdir(parents=True)
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ["nc-skills"]}))
    (adapters / "nc_skills_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data))
    e = registry.entries(tmp_path)["nc-skills"]
    assert e.source_dir == tmp_path / "nonfree_upstream" / "nc-skills"
    assert e.source_refusal() == ""
    (e.source_dir / "LICENSE").write_text("edited\n")
    assert "changed since it was imported" in e.source_refusal()


def test_git_ignores_each_source_folder_whole_and_keeps_its_record():
    def ignored(path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT,
                              check=False).returncode == 0

    for folder in upstream.FOLDERS:
        assert ignored(f"{folder}/demo/LICENSE"), folder
        assert ignored(f"{folder}/demo/{upstream.RECORD}"), folder   # tracked with git add -f
        assert not ignored(f"{folder}/README.md"), folder
    text = (ROOT / ".gitignore").read_text()
    assert all(f"/{f}/*/\n" in text for f in upstream.FOLDERS)
    # A source folder found later is restored the same way (scripts/upstream_restore.py).
    restore = (ROOT / "scripts" / "upstream_restore.py").read_text()
    assert '"--non-free"' in restore and "upstream.NONFREE" in restore


def test_every_entry_s_licence_files_are_in_its_upstream_folder():
    import glob

    for p in sorted(glob.glob(str(ROOT / "adapters" / "*_adapter" / "manifest.yaml"))):
        m = manifest.load(Path(p))
        if m.source is None:
            # A binary-only program (Claude Code) is downloaded from its publisher, never
            # carried in the checkout.
            assert m.install.method == "binary" and m.upstream.licence in manifest.PROPRIETARY
            continue
        src = ROOT / m.source.path
        assert m.upstream.licence_files, m.id
        rec = upstream.read_record(src)
        assert rec["licence"] == m.upstream.licence, m.id
        if upstream.missing_source(src):
            continue  # not fetched here; test_the_checkout_index_loads needs it fetched
        for f in m.upstream.licence_files:
            assert (src / f).is_file() and (src / f).stat().st_size > 0, f"{m.id}: {f}"


# ---- a vendor's terms, for a vendor with no licensed repository (SteamCMD, the Android SDK)

TERMS_URL = "https://vendor.example/terms"
XML = (b'<?xml version="1.0"?><repo><license id="other" type="text">no</license>'
       b'<license id="sdk-license" type="text">Terms and Conditions\n\n1. Use it.\n</license>'
       b'</repo>')
HTML = (b'<html><body><div id="menu">x</div><div id="terms_body">\n<h3>TERMS</h3>'
        b'<div class="s"><p>One.</p></div><p>Two.</p></div><div>footer</div></body></html>')


def test_a_terms_extract_takes_one_element_or_the_page_whole():
    assert upstream.extract_terms(XML, {"xml_element": "license", "id": "sdk-license"}) == \
        b"Terms and Conditions\n\n1. Use it.\n"
    assert upstream.extract_terms(HTML, {"html_id": "terms_body"}) == \
        b'\n<h3>TERMS</h3><div class="s"><p>One.</p></div><p>Two.</p>'
    assert upstream.extract_terms(b"abc", {"whole": True}) == b"abc"
    for page, extract in ((XML, {"xml_element": "license", "id": "missing"}),
                          (HTML, {"html_id": "nowhere"}), (XML, {"css": "x"})):
        with pytest.raises(ValueError):
            upstream.extract_terms(page, extract)
    assert upstream.terms_file({"html_id": "x"}) == "TERMS.html"
    assert upstream.terms_file({"whole": True}) == "TERMS.txt"


@pytest.fixture
def terms_page(monkeypatch):
    page = {"body": XML}

    def fetch_terms(url, extract):
        assert url == TERMS_URL
        return upstream.extract_terms(page["body"], extract)

    monkeypatch.setattr(upstream, "fetch_terms", fetch_terms)
    return page


def _terms_args(*more: str) -> list[str]:
    return ["sdk", TERMS_URL, "--vendor-terms", "--non-free", "--licence",
            "LicenseRef-Android-SDK-License", "--extract",
            '{"xml_element": "license", "id": "sdk-license"}', "--date", "2019-01-16", *more]


def test_a_vendor_terms_record_pins_the_text_its_date_and_no_commit(tmp_path, importer,
                                                                    terms_page):
    import hashlib

    text = b"Terms and Conditions\n\n1. Use it.\n"
    digest = hashlib.sha256(text).hexdigest()
    assert importer.main(_terms_args("--sha256", digest)) == 0
    dest = tmp_path / upstream.NONFREE / "sdk"
    rec = upstream.read_record(dest)
    assert rec["kind"] == upstream.VENDOR_TERMS and rec["commit"] == ""
    assert rec["tag"] == "2019-01-16" and rec["repo"] == TERMS_URL
    assert rec["terms"] == {"url": TERMS_URL, "file": "TERMS.txt", "sha256": digest,
                            "date": "2019-01-16",
                            "extract": {"xml_element": "license", "id": "sdk-license"}}
    assert (dest / "TERMS.txt").read_bytes() == text
    assert upstream.refusal(dest, "") == ""
    # Restored from the record alone while the vendor serves the same text...
    (dest / "TERMS.txt").unlink()
    assert "not fetched yet" in upstream.refusal(dest, "")
    assert "restored at its terms of 2019-01-16" in upstream.restore(dest)
    assert (dest / "TERMS.txt").read_bytes() == text
    # ...and refused once the vendor has changed them: never followed.
    (dest / "TERMS.txt").unlink()
    terms_page["body"] = XML.replace(b"1. Use it.", b"1. Use it less.")
    with pytest.raises(ValueError, match="not the pinned text"):
        upstream.restore(dest)
    assert upstream.missing_source(dest)


def test_vendor_terms_are_for_a_vendor_s_own_terms_only(tmp_path, importer, terms_page, capsys):
    assert importer.main(_terms_args("--sha256", "0" * 64)) == 1
    assert "not the" in capsys.readouterr().err
    for args in (_terms_args()[:-2] + ["--date", "January 2019"],
                 [a for a in _terms_args() if a != "--non-free"],
                 [*_terms_args(), "--keep", "x"]):
        with pytest.raises(SystemExit):
            importer.main(args)
    with pytest.raises(SystemExit):
        importer.main(["sdk", TERMS_URL, "--vendor-terms", "--non-free", "--licence", "MIT",
                       "--extract", '{"whole": true}', "--date", "2019-01-16"])
    assert not (tmp_path / upstream.NONFREE / "sdk").exists()


def test_a_manifest_with_vendor_terms_has_no_commit_and_the_terms_date():
    data = _manifest_data("LicenseRef-Android-SDK-License", "nonfree_upstream/nc-skills")
    data["upstream"].update(kind="vendor-terms", commit="", tag="2019-01-16", repo=TERMS_URL)
    ok = manifest.EntryManifest.model_validate(data)
    assert ok.upstream.kind == "vendor-terms" and ok.pin == "2019-01-16"
    for change in ({"commit": COMMIT}, {"tag": ""}):
        bad = {**data, "upstream": {**data["upstream"], **change}}
        with pytest.raises(ValueError, match="vendor terms"):
            manifest.EntryManifest.model_validate(bad)
    git = {**data, "upstream": {**data["upstream"], "kind": "git"}}
    with pytest.raises(ValueError, match="upstream.commit is required"):
        manifest.EntryManifest.model_validate(git)
