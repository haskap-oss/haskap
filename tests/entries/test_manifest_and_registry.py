# tests/entries/test_manifest_and_registry.py
# Purpose: Checks catalog entry manifests (every control delivered, by a known mechanism;
#   every connection routed; kinds that exist; a coherent search setting), the registry
#   (only listed entries load, each with its pinned upstream folder), the upstream tree
#   hash (any edit is found), the support matrix (a missing piece is named, never
#   hidden) and the catalog count the docs state.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test builds its own adapters/ and catalog_upstream/ folders in a temporary directory.

from __future__ import annotations

import copy
import os
import sys

import pytest
import yaml

from harness.entries import manifest, registry, support, upstream
from tests.support import no_windows_build, sources

COMMIT = "a" * 40

BASE = {
    "schema": 1,
    "id": "echo-agent",
    "name": "Echo agent",
    "summary": "Writes back what it is given.",
    "outcome": "Repeat my words",
    "kind": "own-client",
    "shelf": "research",
    "group": "answer",
    "upstream": {"repo": "https://github.com/example/echo", "commit": COMMIT,
                 "tag": "v1.0.0", "licence": "MIT"},
    "source": {"path": "catalog_upstream/echo-agent"},
    "install": {"method": "pip-venv", "lockfile": "requirements.lock", "python": "3.12"},
    "entry_points": [{"id": "run", "argv": ["echo-agent"],
                      "inputs": [{"name": "task", "kind": "task"}],
                      "outputs": [{"name": "report", "kind": "report", "glob": "report.md"}]}],
    "models": {"protocol": "openai-chat",
               "env": {"base_url": "OPENAI_BASE_URL", "key": "OPENAI_API_KEY"},
               "connections": {"api_key": "proxy", "openrouter": "proxy", "local": "proxy",
                               "claude_sub": "rehost", "chatgpt_sub": "rehost",
                               "kimi_sub": "rehost", "glm_sub": "rehost",
                               "copilot_sub": "rehost", "antigravity_sub": "rehost"}},
    "controls": {"pause": "proxy-hold-and-stop", "resume": "restart",
                 "search": "blocked", "risky_commands": "environment-shim",
                 "result_checks": "by-output-kind", "approval": "settings-mode",
                 "credit": "graph-node"},
}


def _m(**changes) -> dict:
    data = copy.deepcopy(BASE)
    # BASE's group belongs to its shelf: a test that names another shelf (or none) names
    # its group too, or has none.
    if "shelf" in changes and "group" not in changes:
        data.pop("group", None)
    for dotted, value in changes.items():
        node, *path = dotted.split("__")
        target = data
        keys = [node, *path]
        for k in keys[:-1]:
            target = target[k]
        if value is _DELETE:
            del target[keys[-1]]
        else:
            target[keys[-1]] = value
    return data


_DELETE = object()


def test_a_complete_manifest_is_accepted():
    m = manifest.EntryManifest.model_validate(_m())
    assert m.id == "echo-agent" and m.controls["credit"] == "graph-node"


@pytest.mark.parametrize("control", manifest.CONTROLS)
def test_every_control_must_be_delivered(control):
    data = _m()
    del data["controls"][control]
    with pytest.raises(ValueError, match="every control must be delivered"):
        manifest.EntryManifest.model_validate(data)


def test_an_unknown_delivery_mechanism_is_refused():
    with pytest.raises(ValueError, match="no such delivery mechanism"):
        manifest.EntryManifest.model_validate(_m(controls__risky_commands="trust-me"))


def test_an_unknown_field_is_refused():
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(_m(surprise=True))


def test_every_connection_must_be_routed():
    data = _m()
    del data["models"]["connections"]["claude_sub"]
    with pytest.raises(ValueError, match="models.connections"):
        manifest.EntryManifest.model_validate(data)


def test_output_kinds_must_exist():
    data = _m()
    data["entry_points"][0]["outputs"][0]["kind"] = "not-a-kind"
    with pytest.raises(ValueError, match="unknown artifact kind"):
        manifest.EntryManifest.model_validate(data)


def test_search_setting_and_its_control_must_agree():
    with pytest.raises(ValueError, match="search as recorded"):
        manifest.EntryManifest.model_validate(_m(network={"search": "haskap"}))


# The contract says search is recorded, never capped: the old control name is refused with
# what it became, and its old "run-limit" delivery is no mechanism now.
def test_the_old_search_cap_control_is_refused_with_what_it_became():
    data = _m()
    data["controls"] = {**{k: v for k, v in data["controls"].items() if k != "search"},
                        "search_cap": "blocked"}
    with pytest.raises(ValueError, match="controls.search_cap is now controls.search"):
        manifest.EntryManifest.model_validate(data)
    data = _m(network={"search": "haskap"})
    data["controls"] = {**data["controls"], "search": "run-limit"}
    with pytest.raises(ValueError, match="no such delivery mechanism: search=run-limit"):
        manifest.EntryManifest.model_validate(data)
    assert manifest.DELIVERY["search"] == frozenset({"blocked", "recorded"})
    assert "search_cap" not in manifest.CONTROLS


def test_source_must_be_its_own_oss_folder():
    with pytest.raises(ValueError, match="catalog_upstream/echo-agent"):
        manifest.EntryManifest.model_validate(_m(source={"path": "catalog_upstream/other"}))
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(_m(source={"path": "../outside"}))


def test_commit_must_be_a_full_id():
    with pytest.raises(ValueError, match="40-character"):
        manifest.EntryManifest.model_validate(_m(upstream__commit="abc123"))


def test_an_entry_point_starts_one_way():
    data = _m()
    data["entry_points"][0]["shim"] = "shim/run.py"
    with pytest.raises(ValueError, match="exactly one of argv or shim"):
        manifest.EntryManifest.model_validate(data)
    # A skill pack's third way (uses: its host's entry point) is still only one way.
    data = _m()
    data["entry_points"][0]["uses"] = "change"
    with pytest.raises(ValueError, match="exactly one of argv or shim"):
        manifest.EntryManifest.model_validate(data)


def _checkout(tmp_path, data=None, listed=("echo-agent",)):
    data = data or _m()
    adapters = tmp_path / "adapters"
    (adapters / "echo_agent_adapter").mkdir(parents=True)
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": list(listed)}), encoding="utf-8")
    (adapters / "echo_agent_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    src = tmp_path / "catalog_upstream" / "echo-agent"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "main.py").write_text("print('echo')\n", encoding="utf-8")
    (src / "LICENSE").write_text("MIT\n", encoding="utf-8")
    upstream.write_record(src, repo=BASE["upstream"]["repo"], commit=COMMIT, tag="v1.0.0",
                          licence="MIT", imported="2026-11-13")
    return src


def test_registry_loads_listed_entries_with_their_folders(tmp_path):
    src = _checkout(tmp_path)
    es = registry.entries(tmp_path)
    assert list(es) == ["echo-agent"]
    e = es["echo-agent"]
    assert e.source_dir == src and e.adapter_dir.name == "echo_agent_adapter"
    assert e.source_refusal() == ""


def test_an_unlisted_adapter_is_never_loaded(tmp_path):
    _checkout(tmp_path, listed=())
    assert registry.entries(tmp_path) == {}


# The shelf is chosen by hand in the manifest: a closed set, with a group from the shelf's own
# set exactly when the shelf has groups.
def test_shelf_and_group_are_closed_sets():
    ok = manifest.EntryManifest.model_validate(_m(shelf="content", group="video"))
    assert (ok.shelf, ok.group) == ("content", "video")
    with pytest.raises(ValueError, match="unknown shelf 'act'"):
        manifest.EntryManifest.model_validate(_m(shelf="act"))
    with pytest.raises(ValueError, match="unknown group 'video' on the shelf 'software'"):
        manifest.EntryManifest.model_validate(_m(shelf="software", group="video"))
    with pytest.raises(ValueError, match="names its group"):
        manifest.EntryManifest.model_validate(_m(shelf="software"))
    with pytest.raises(ValueError, match="unknown group 'testing' on the shelf 'secure'"):
        manifest.EntryManifest.model_validate(_m(shelf="secure", group="testing"))
    with pytest.raises(ValueError, match="name the shelf too"):
        manifest.EntryManifest.model_validate(_m(shelf=_DELETE, group="video"))
    # An adapter that is not listed may have none.
    assert manifest.EntryManifest.model_validate(_m(shelf=_DELETE)).shelf is None


def test_a_listed_entry_without_a_shelf_is_refused(tmp_path):
    _checkout(tmp_path, data=_m(shelf=_DELETE))
    with pytest.raises(ValueError, match="names its catalog shelf"):
        registry.entries(tmp_path)
    # The same adapter, not listed, still loads when asked for by its id.
    (tmp_path / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": []}), encoding="utf-8")
    assert registry.load_one("echo-agent", tmp_path).manifest.shelf is None


# No adapter is kept outside the catalog: every adapters/<id>_adapter folder is a listed entry
# or a vendor program one needs (index.yaml requirements), and each loads with its shelf.
def test_every_adapter_folder_is_in_the_catalog():
    listed, needed = registry.listed(), registry.required()
    folders = {d.name[:-len("_adapter")].replace("_", "-")
               for d in (registry.root() / "adapters").glob("*_adapter") if d.is_dir()}
    assert folders == set(listed) | set(needed), sorted(folders ^ (set(listed) | set(needed)))
    assert all(registry.get(i).manifest.shelf for i in listed)


# The docs state the catalog's size: README.md (and each translation), the entries
# guide's opening count and its table (one row per entry, plus the vendor programs
# entries need) all agree with the registry, so adding or removing an entry without
# updating them fails here instead of drifting.
def test_the_docs_state_the_catalogs_size():
    import re

    root = registry.root()
    n = len(registry.listed())
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert re.search(rf"proposes a workflow from {n} catalog entries", readme), n
    for page in sorted((root / "docs/i18n").glob("*/README.md")):
        assert re.search(rf"(?<!\d){n}(?!\d)", page.read_text(encoding="utf-8")), page
    guide = (root / "docs/guides/entries.md").read_text(encoding="utf-8")
    assert re.search(rf"lists the {n} catalog entries", guide), n
    rows = [line for line in guide.splitlines() if line.startswith("| [")]
    assert len(rows) == n + len(registry.required()), len(rows)


def test_a_pinned_commit_the_upstream_folder_does_not_hold_is_refused(tmp_path):
    _checkout(tmp_path, data=_m(upstream__commit="b" * 40))
    with pytest.raises(ValueError, match="holds commit"):
        registry.entries(tmp_path)


def test_any_edit_to_the_upstream_copy_is_found(tmp_path):
    src = _checkout(tmp_path)
    e = registry.entries(tmp_path)["echo-agent"]
    (src / "pkg" / "main.py").write_text("print('patched')\n", encoding="utf-8")
    assert "changed since it was imported" in e.source_refusal()


def test_a_new_file_or_a_mode_change_is_found_too(tmp_path):
    src = _checkout(tmp_path)
    e = registry.entries(tmp_path)["echo-agent"]
    if sys.platform != "win32":
        # (Windows has no executable bit: there a file's mode is git's, kept in
        # upstream.MODES when the source is fetched, not the file's own.)
        os.chmod(src / "pkg" / "main.py", 0o755)
        assert "changed" in e.source_refusal()
        os.chmod(src / "pkg" / "main.py", 0o644)
    assert e.source_refusal() == ""
    (src / "extra.py").write_text("x = 1\n", encoding="utf-8")
    assert "changed" in e.source_refusal()


def test_support_matrix_names_every_missing_piece():
    m = manifest.EntryManifest.model_validate(_m())
    # (On Windows, which it names no build for, each is refused for that alone.)
    here = no_windows_build.refusal(m)
    assert support.refusal(m, "api_key") == here
    # A local model is a connection Haskap has now (harness.providers.local_models).
    assert support.refusal(m, "local") == here
    assert "machine" in support.refusal(m, "api_key", "machine")
    # A connection its manifest does not route is refused, named.
    closed = manifest.EntryManifest.model_validate(_m(models__connections__local="unsupported"))
    assert "does not work on a local model" in support.refusal(closed, "local")
    assert support.connection_of("chatgpt") == "chatgpt_sub"
    assert support.connection_of("anthropic") == "api_key"
    # Not every connection and compute is supported (a machine is refused above).
    assert any(support.refusal(m, c, k) for c in manifest.CONNECTIONS for k in support.COMPUTE)


# A need this computer cannot give is refused with what is missing; one it can give is
# supported. Asked of a stand-in for this computer, so the result does not depend on
# whether Xvfb happens to be installed here.
def test_support_reports_a_sandbox_need_this_computer_cannot_give(monkeypatch):
    from harness.runtime import display

    m = manifest.EntryManifest.model_validate(_m(sandbox={"needs": ["display"]}))
    if sys.platform == "darwin":
        # On a Mac a display is given by this Mac's Linux VM (harness.machines.local_vm):
        # refused saying so until it is set up, supported once it is.
        from harness.machines import local_vm

        monkeypatch.setattr(local_vm, "state", dict)
        assert "this Mac's Linux VM" in support.refusal(m, "api_key")
        monkeypatch.setattr(local_vm, "state", lambda: {"ready": True})
        assert support.refusal(m, "api_key") == ""
        return
    if sys.platform == "win32":
        # Windows gives a display (a desktop of the launch's own, display.WindowsDesktop) and
        # a GPU where it has a hardware display adapter (harness.platform.windows.windows_gpu), asked of
        # a stand-in for a PC this entry has a build for and whose sandbox works.
        from harness.entries import install, needs
        from harness.platform.windows import windows_gpu, windows_jail

        monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
        monkeypatch.setattr(windows_jail, "problem", lambda: "")
        assert needs.windows_problem("display") == ""
        assert support.refusal(m, "api_key") == ""
        gpu = manifest.EntryManifest.model_validate(_m(sandbox={"needs": ["gpu"]}))
        monkeypatch.setattr(windows_gpu, "adapters", list)
        assert needs.windows_problem("gpu") and \
            needs.windows_problem("gpu") in support.refusal(gpu, "api_key")
        monkeypatch.setattr(windows_gpu, "adapters", lambda: [windows_gpu.Adapter(
            name="GPU", vendor=windows_gpu.INTEL, device=1, memory=0, luid=1)])
        assert support.refusal(gpu, "api_key") == ""
        return
    monkeypatch.setattr(display, "problem", lambda: "needs Xvfb, which is not installed")
    assert "Xvfb" in support.refusal(m, "api_key")
    monkeypatch.setattr(display, "problem", lambda: "")
    assert support.refusal(m, "api_key") == ""


def test_the_checkout_index_loads():
    # The real adapters/index.yaml: every listed entry loads and its upstream copy is
    # unchanged (the tree hash of each catalog_upstream/<id>). A source not fetched in
    # this checkout (a fresh clone holds only pin records) is not a failure: the fetched
    # ones are still checked, and the test skips naming the rest, unless
    # HASKAP_SOURCES=required (tests.support.sources).
    missing = []
    for e in registry.entries(registry.root()).values():
        if sources.missing(e):
            missing.append(e.id)
            continue
        assert e.source_refusal() == "", e.id
    if missing:
        why = (f"upstream sources not fetched here: {', '.join(missing)} "
               "(scripts/upstream_restore.py fetches them)")
        if sources.required():
            assert False, f"{why}; HASKAP_SOURCES=required, so it may not skip"
        pytest.skip(why)


# A release's Python environment holds its lockfile's packages; its pinned source is read where
# it is, never installed as a package (godogen's first install of its asset-gen environment
# failed so before this rule caught it at load time).
def test_a_release_with_a_lockfile_reads_its_source_where_it_is():
    release = {"method": "release", "program": "x/y", "lockfile": "requirements.lock",
               "python": "3.12", "release": {"linux-x64": {
                   "url": "https://a.example/x.zip", "sha256": "0" * 64, "unpack": "zip",
                   "to": "x"}}}
    with pytest.raises(ValueError, match="source_use: path"):
        manifest.Install.model_validate(release)
    assert manifest.Install.model_validate({**release, "source_use": "path"}).source_use == "path"


# install.node_builds: a folder of the pinned source, built into the installation from the
# adapter's own lockfile; only for a pip-venv entry, and naming what it makes.
def test_a_node_build_is_inside_its_source_and_installation_and_names_what_it_makes():
    from pydantic import ValidationError

    from harness.entries.manifest import Install, NodeBuild

    ok = {"source": "apps/ui", "to": "ui", "lockfile": "ui/package-lock.json",
          "run": ["build"], "makes": ["dist/index.html"]}
    assert NodeBuild(**ok).to == "ui"
    for bad in ({"source": "../elsewhere"}, {"to": "/abs"}, {"lockfile": "ui/yarn.lock"},
                {"run": []}, {"makes": []}, {"makes": ["../out"]}):
        with pytest.raises(ValidationError):
            NodeBuild(**{**ok, **bad})
    with pytest.raises(ValidationError, match="pip-venv and release only"):
        Install(method="npm-ci", lockfile="package-lock.json", node_builds=[ok])


# install.platform_method: an entry installed otherwise on some platforms (MLT: nothing on
# Linux, where its programs run on a container image; a release on Windows) is read with this
# platform's method as its method, every platform named; its release names only platforms
# installed as one; an unknown platform is refused.
def test_an_install_may_name_its_method_per_platform(monkeypatch):
    from pydantic import ValidationError

    from harness.entries.manifest import Install

    zip_ = {"url": "https://a.example/x.zip", "sha256": "0" * 64, "unpack": "zip"}
    doc = {"method": "none", "platform_method": {"windows-x64": "release"},
           "release": {"windows-x64": zip_}, "program": "x.exe"}
    monkeypatch.setattr(manifest, "_platform_key", lambda: "linux-x64")
    here = Install.model_validate(doc)
    assert here.method == "none" and here.method_on("windows-x64") == "release"
    assert here.platform_method == {**{p: "none" for p in manifest.PLATFORMS},
                                    "windows-x64": "release"}
    monkeypatch.setattr(manifest, "_platform_key", lambda: "windows-x64")
    assert Install.model_validate(doc).method == "release"
    # Read again (a manifest's view is made once from its file, never from a view).
    assert Install.model_validate(Install.model_validate(doc).model_dump()).method == "release"
    with pytest.raises(ValidationError, match="not installed as a release"):
        Install.model_validate({**doc, "release": {"windows-x64": zip_, "linux-x64": zip_}})
    with pytest.raises(ValidationError, match="unknown platforms"):
        Install.model_validate({**doc, "platform_method": {"plan9-x64": "release"}})
    # Without it, a release's downloads are still for install.method release only.
    with pytest.raises(ValidationError, match="release only"):
        Install.model_validate({k: v for k, v in doc.items() if k != "platform_method"})
    assert Install(method="npm-ci", lockfile="package-lock.json").platform_method == {}


# Haskap's own reader gives every document of its own as PyYAML does, and leaves to PyYAML what it does
# not read itself: a list or mapping named in several places is one object, a mapping takes over another's
# rows, and "-.5" is a text.
def test_documents_are_read_as_pyyaml_reads_them():
    root = registry.root()
    files = [*(root / "adapters").glob("*/manifest.yaml"), *(root / "adapters").glob("*.yaml"),
             *(root / "config").glob("*.yaml")]
    texts = [f.read_text(encoding="utf-8") for f in files]
    assert len(texts) > 100
    texts += ["a: -.5\nb: .5\nc: 1_0\nd: 0o7\ne: 012\nf: 2024-01-02\ng: ~\nh: 1e3\n",
              "a: &x {one: 1, two: 2}\nb:\n  <<: *x\n  two: 3\nc: [*x, *x]\n",
              "a: [{x: 1}, {x: 2}]\nb:\n  <<: [{one: 1}, {one: 2}]\n",
              "a: >-\n  one\n  two\n\n   three\nb: |+\n  x\n\nc: 'it''s'\nd: \"\\u00e9\\n\"\n", ""]
    for text in texts:
        ours, theirs = manifest._RULES.yaml(text), yaml.load(text, yaml.CSafeLoader)
        assert repr(ours) == repr(theirs)
    # A date whose time or zone is on the next line is a date.
    for text in ("b: 2026-12-31\n  10:00:00\n", "b: 2026-12-31 10:00:00\n  +02:00\n", "- 2026-12-31\n  10:00:00\n  Z\n",
                 "[2026-12-31\n 10:00:00]", "b: 2026-12-31\n  is a day\n", "b: 1\n  2\nc: ~\n  yes\n"):
        ours, theirs = manifest._RULES.yaml(text), yaml.load(text, yaml.CSafeLoader)
        assert repr(ours) == repr(theirs)
    # Of a key that is there twice in what a mapping takes over, the same row stands.
    for text in ("<<: {1: a, 1: b}\n", "a: &x {1: a, 1: b}\nb:\n  <<: *x\n  2: c\n", "<<: {11: a, 11: b}\n",
                 "<<: {x: a, x: b}\n", "<<: {xy: a, z1: c, xy: b}\nz1: d\n"):
        ours, theirs = manifest._RULES.yaml(text), yaml.load(text, yaml.CSafeLoader)
        assert repr(ours) == repr(theirs)
    twice = manifest._RULES.yaml("a: &x [1]\nb: *x\n")
    assert twice["a"] is twice["b"]


# A document that names itself over and over, or goes deeper than anything is written, ends in a refusal,
# never in this process.
@pytest.mark.parametrize("text", ["[" * 50_000, "{a: " * 50_000, "- " * 50_000 + "x"])
def test_a_document_without_end_is_refused(text):
    with pytest.raises((yaml.YAMLError, RecursionError)):
        manifest._RULES.yaml(text)
