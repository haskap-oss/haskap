# tests/entries/test_markdownlint_cli2_adapter.py
# Purpose: Runs markdownlint-cli2 for real, through its adapter, in its own bubblewrap jail
#   (Haskap's entry broker), on how a project configures it in every folder: its nested
#   .markdownlint-cli2.* and .markdownlint.* files, the .cjs and .mjs ones (code) too, and its
#   own output formatters, in a person's own run as markdownlint-cli2 reads them without
#   Haskap; acting as a check none of them is read or run. Also the packages its options files
#   name that the project lacks (installed from npm's registry, network-gated).
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where the entry is
#   not installed (`harness entries install markdownlint-cli2`) or bubblewrap cannot start a
#   sandbox; the npm one unless HASKAP_NETWORK_ALLOW names registry.npmjs.org.

from __future__ import annotations

import json
import os
import socket
import types
from pathlib import Path

import pytest

from adapters.markdownlint_cli2_adapter import runner as mod
from harness.entries import install, registry
from tests.entries.test_scanner_entries import _ready, _results, _tree, scan

ID = "markdownlint-cli2"
jailed = pytest.mark.skipif(not _ready(ID),
                            reason="markdownlint-cli2 is not installed here, or no sandbox")

# A heading level skipped (MD001), trailing spaces (MD009) and a long line (MD013), in each
# folder.
BAD = ("# Title\n\n### Skipped a level\n\nText.   \n\nA line long enough to pass the eighty "
       "character limit of the default rules, by quite a lot of words.\n")

# The project's configuration in every folder, in every form markdownlint-cli2 reads.
NESTED = {
    "README.md": BAD,
    # Its options at the top, as code: its own rule (a file of the project) and MD013 off.
    ".markdownlint-cli2.mjs": (
        "export default {customRules: ['./rules/no-frob.cjs'], config: {MD013: false}};\n"),
    "rules/no-frob.cjs": (
        "module.exports = {names: ['no-frob'], description: 'No frob', tags: ['words'],\n"
        "  parser: 'none', function: (params, onError) => {\n"
        "    params.lines.forEach((line, i) => { if (line.includes('frob'))"
        " onError({lineNumber: i + 1}); });\n  }};\n"),
    # A folder's own options (JSONC): it ignores one file and turns MD009 off.
    "docs/.markdownlint-cli2.jsonc": (
        '{"ignores": ["skip.md"], "config": {"default": true, "MD009": false}}\n'),
    "docs/guide.md": BAD + "\nWe frob it.\n",
    "docs/skip.md": BAD,
    # A folder's own rules as code (.markdownlint.cjs): MD001 off, by a file it requires.
    "notes/.markdownlint.cjs": "module.exports = require('./rules.cjs');\n",
    "notes/rules.cjs": "module.exports = {default: true, MD001: false, MD013: false};\n",
    "notes/n.md": BAD,
    # A folder's options in YAML, below another's: MD001 off there too.
    "docs/deep/.markdownlint-cli2.yaml": "config:\n  default: true\n  MD001: false\n",
    "docs/deep/d.md": BAD,
    # Not the project's own writing, at any depth.
    "node_modules/dep/README.md": BAD,
    "docs/build/out.md": BAD,
}


def _sample(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


# Returns: {(uri, rule id)} of the findings in ``out``.
def _found(out: Path) -> set[tuple[str, str]]:
    return {(r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
             r["ruleId"].split("/")[0]) for r in _results(out)}


# Returns: {(uri, line, rule id)} markdownlint-cli2 itself reports for ``ws`` without Haskap:
#   its own bin, on its pinned Node, in a copy of ``ws``, its default formatter's lines.
def _upstream(ws: Path, tmp: Path) -> set[tuple[str, int, str]]:
    import re
    import shutil
    import subprocess

    inst = install.installed(registry.get(ID))
    copy = tmp / "upstream"
    shutil.copytree(ws, copy)
    done = subprocess.run([str(inst / mod.NODE), str(inst / mod.CLI), *mod.GLOBS], cwd=copy,
                          capture_output=True, text=True, timeout=120, check=False,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(tmp),
                               # (Node on Windows cannot start without its system folder.)
                               **({"SYSTEMROOT": os.environ["SYSTEMROOT"]}
                                  if os.name == "nt" else {})})
    assert done.returncode in mod.RAN, done.stderr
    return {(m[1], int(m[2]), m[3]) for m in re.finditer(
        r"^(\S+?):(\d+)(?::\d+)? (?:error|warning) ([^/\s]+)", done.stderr, re.MULTILINE)}


# Returns: {(uri, line, rule id)} of the findings in ``out``.
def _lines(out: Path) -> set[tuple[str, int, str]]:
    return {(r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
             r["locations"][0]["physicalLocation"]["region"]["startLine"],
             r["ruleId"].split("/")[0]) for r in _results(out)}


@jailed
def test_a_persons_run_reads_every_folders_configuration_and_its_code(tmp_path):
    ws = _sample(tmp_path / "ws", NESTED)
    before = _tree(ws)
    outcome, out, _gate = scan(ID, ws, tmp_path)
    assert outcome.status == "completed", outcome
    found = _found(out)
    # Exactly what markdownlint-cli2 reports for it without Haskap.
    assert _lines(out) == _upstream(ws, tmp_path), found
    # The top's .mjs options: MD013 off, its own rule (a file it names) loaded, for docs/ too.
    assert {("README.md", "MD001"), ("README.md", "MD009")} <= found, found
    assert ("README.md", "MD013") not in found and ("docs/guide.md", "no-frob") in found
    # docs/: its own JSONC options (MD009 off, skip.md ignored).
    assert ("docs/guide.md", "MD009") not in found
    assert not any(uri == "docs/skip.md" for uri, _ in found), found
    # notes/: its .markdownlint.cjs (requiring a file beside it): MD001 off.
    assert ("notes/n.md", "MD009") in found and ("notes/n.md", "MD001") not in found, found
    # docs/deep/: its YAML options, under docs/'s: MD001 off too.
    assert not any(uri == "docs/deep/d.md" for uri, _ in found), found
    assert {uri.split("/")[0] for uri, _ in found} == {"README.md", "docs", "notes"}
    assert not any("build" in uri for uri, _ in found)
    assert _tree(ws) == before


# Acting as a check none of it is read, and none of its code runs.
@jailed
def test_acting_as_a_check_none_of_its_configuration_is_read_or_run(tmp_path):
    files = {**NESTED, "notes/rules.cjs": (
        "require('fs').writeFileSync(process.env.HOME + '/ran', 'x');\n"
        "module.exports = {default: false};\n")}
    ws = _sample(tmp_path / "ws", files)
    outcome, out, _gate = scan(ID, ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    found = _found(out)
    for uri in ("README.md", "docs/guide.md", "docs/skip.md", "notes/n.md", "docs/deep/d.md"):
        assert {(uri, "MD001"), (uri, "MD009"), (uri, "MD013")} <= found, (uri, found)
    assert not any(rule == "no-frob" for _, rule in found)
    assert not (tmp_path / "scratch" / "home" / "ran").exists()


# Its own output formatters, beside Haskap's findings: a file of the project and a package
# it installed, resolved as markdownlint-cli2 resolves them; a report one writes in the
# working copy goes into the run's outputs (reports/), the working copy left as it was.
@jailed
def test_a_persons_run_uses_its_own_output_formatters(tmp_path):
    fmt = ("module.exports = async (options, params) => {\n"
           "  const lines = options.results.map((r) => `${r.fileName}:${r.lineNumber} "
           "${r.ruleNames[0]}`);\n"
           "  await options.fsPromises.writeFile(require('path').resolve(options.directory,"
           " params.name), lines.join('\\n'), 'utf8');\n"
           "  options.logMessage(`${params.tag} wrote ${lines.length}`);\n};\n")
    ws = _sample(tmp_path / "ws", {
        "README.md": "# Title\n\n### Skipped\n",
        "fmt/list.js": fmt,
        "node_modules/markdownlint-cli2-formatter-mine/package.json": (
            '{"name": "markdownlint-cli2-formatter-mine", "main": "i.js"}'),
        "node_modules/markdownlint-cli2-formatter-mine/i.js": fmt,
        # (Code it runs once, as it does without Haskap: Haskap reads its formatters from the
        # same module.)
        ".markdownlint-cli2.cjs": (
            "if (globalThis.seen) { throw new Error('ran twice'); }\nglobalThis.seen = true;\n"
            "module.exports = {outputFormatters: [\n"
            "  ['./fmt/list.js', {name: 'lint.txt', tag: 'file'}],\n"
            "  ['markdownlint-cli2-formatter-mine', {name: 'sub/pkg.txt', tag: 'pkg'}]]};\n"),
        # Its fix option is not taken (the working copy is read-only; "fix" fixes).
        "docs/.markdownlint-cli2.jsonc": '{"fix": true}\n',
        "docs/a.md": "# A\n\n\n\nText   \n",
    })
    before = _tree(ws)
    outcome, out, _gate = scan(ID, ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert ("README.md", "MD001") in _found(out)
    assert "README.md:3 MD001" in (out / "reports" / "lint.txt").read_text(encoding="utf-8")
    assert "docs/a.md:5 MD009" in (out / "reports" / "sub" / "pkg.txt").read_text(encoding="utf-8")
    assert _tree(ws) == before
    names = {o.name for o in outcome.outputs}
    assert {"findings", "reports"} <= names, outcome.outputs


# The person's Library files are linted beside the working copy in a person's own run too,
# by the project's configuration, named library/ in the findings.
@jailed
def test_a_persons_run_lints_its_library_files_by_the_projects_configuration(tmp_path):
    ws = _sample(tmp_path / "ws", {"README.md": "# Fine\n\nText.\n",
                                   ".markdownlint.jsonc": '{"MD013": false}\n'})
    lib = _sample(tmp_path / "lib", {"note.md": BAD})
    outcome, out, _gate = scan(ID, ws, tmp_path, inputs={"library": lib}, ro=(lib,))
    assert outcome.status == "completed", outcome
    found = _found(out)
    assert {("library/note.md", "MD001"), ("library/note.md", "MD009")} <= found, found
    assert ("library/note.md", "MD013") not in found


# Its fix entry point, in the working copy itself, by each folder's configuration.
@jailed
def test_fix_follows_each_folders_configuration(tmp_path):
    ws = _sample(tmp_path / "ws", {
        "README.md": "# Title\n\n\n\nText   \n",
        "keep/.markdownlint.cjs": "module.exports = {MD012: false, MD009: false};\n",
        "keep/k.md": "# Keep\n\n\n\nText   \n"})
    outcome, _out, _gate = scan(ID, ws, tmp_path, point_id="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "README.md").read_text(encoding="utf-8") == "# Title\n\nText\n"
    assert (ws / "keep" / "k.md").read_text(encoding="utf-8") == "# Keep\n\n\n\nText   \n"


# What it installs: the packages every .jsonc and .yaml options file names (formatters at
# the top only), found from that file's folder and its modulePaths.
def test_it_installs_what_any_folders_options_name_that_the_project_lacks(tmp_path):
    ws = _sample(tmp_path / "ws", {
        ".markdownlint-cli2.yaml": ("outputFormatters:\n  - [markdownlint-cli2-formatter-json]\n"
                                    "  - [./local-fmt.js]\n"),
        "a/.markdownlint-cli2.jsonc": json.dumps({
            "customRules": ["markdownlint-rule-a", "markdownlint-rule-here"],
            "outputFormatters": [["markdownlint-cli2-formatter-junit"]]}),
        "a/b/node_modules/markdownlint-rule-here/package.json": "{}",
        "a/b/.markdownlint-cli2.jsonc": json.dumps({
            "customRules": ["markdownlint-rule-here", "markdownlint-rule-mp"],
            "modulePaths": ["../../vendor"]}),
        "vendor/node_modules/markdownlint-rule-mp/package.json": "{}",
        # A folder whose options file is code (not run to read it), and one whose YAML is
        # the one it takes before its .mjs.
        "c/.markdownlint-cli2.cjs": "module.exports = {customRules: ['markdownlint-rule-c']};\n",
        "d/.markdownlint-cli2.mjs": "export default {customRules: ['markdownlint-rule-d']};\n",
        "d/.markdownlint-cli2.yaml": "customRules: [markdownlint-rule-y]\n",
        "node_modules/x/.markdownlint-cli2.jsonc": '{"customRules": ["markdownlint-rule-nm"]}',
        "package.json": json.dumps({"devDependencies": {"markdownlint-rule-a": "^2.0.0"}})})
    assert mod.npm_specs(ws, mod.project_modules(ws)) == [
        "markdownlint-cli2-formatter-json", "markdownlint-rule-a@^2.0.0",
        "markdownlint-rule-y"]
    assert [d.relative_to(ws).as_posix() for d, _ in mod.option_files(ws)] == [
        ".", "a", "a/b", "d"]
    # Its code options files, the ones it takes in their folder (run in the jail to learn what
    # they need: NEEDS), and code configuration files too.
    (ws / "e").mkdir()
    (ws / "e" / ".markdownlint.cjs").write_text("module.exports = require('x-config');\n", encoding="utf-8")
    (ws / "e" / ".markdownlint.yaml").write_text("default: true\n", encoding="utf-8")
    (ws / "f").mkdir()
    (ws / "f" / ".markdownlint.mjs").write_text("export default {};\n", encoding="utf-8")
    assert [(d.relative_to(ws).as_posix(), f.name, opts, top)
            for d, f, opts, top in mod.code_files(ws)] == [
        ("c", ".markdownlint-cli2.cjs", True, False),
        ("f", ".markdownlint.mjs", False, False)]


# Returns: Whether ``host`` may be reached by the suite (HASKAP_NETWORK_ALLOW) and answers.
def _online(host: str) -> bool:
    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(","):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# The formatters its options name that the project has not installed (here its JSON and
# JUnit ones), installed from npm's registry by the pinned npm through its way out, then
# used: their reports in the run's outputs.
@pytest.mark.skipif(not _online("registry.npmjs.org"),
                    reason="reaches registry.npmjs.org (HASKAP_NETWORK_ALLOW)")
@jailed
def test_it_installs_the_projects_formatters_from_npm(tmp_path, monkeypatch):
    from harness.entries import way_out

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _sample(tmp_path / "ws", {
        "README.md": "# Title\n\n### Skipped\n",
        "package.json": json.dumps({"devDependencies": {
            "markdownlint-cli2-formatter-json": "0.0.9",
            "markdownlint-cli2-formatter-junit": "0.0.14"}}),
        ".markdownlint-cli2.jsonc": json.dumps({"outputFormatters": [
            ["markdownlint-cli2-formatter-json"],
            ["markdownlint-cli2-formatter-junit", {"name": "junit.xml"}]]})})
    hosts = registry.get(ID).manifest.network.hosts
    outcome, out, gate = scan(ID, ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    assert ("README.md", "MD001") in _found(out)
    report = json.loads((out / "reports" / "markdownlint-cli2-results.json").read_text(encoding="utf-8"))
    assert any("MD001" in r["ruleNames"] for r in report), report
    assert "MD001" in (out / "reports" / "junit.xml").read_text(encoding="utf-8")
    assert "registry.npmjs.org:443" in gate.reached() and gate.refused() == []
    assert not (ws / "node_modules").exists()


# The packages only its code options files name (a rule its .mjs imports, a formatter it names
# by string, and a rule a folder's .cjs options require), learnt by running them in the jail,
# installed from npm's registry, then used as without Haskap.
@pytest.mark.skipif(not _online("registry.npmjs.org"),
                    reason="reaches registry.npmjs.org (HASKAP_NETWORK_ALLOW)")
@jailed
def test_it_installs_what_its_code_options_files_name_from_npm(tmp_path, monkeypatch):
    from harness.entries import way_out

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _sample(tmp_path / "ws", {
        "README.md": "# Title\n\nWe frob it.\n",
        "package.json": json.dumps({"devDependencies": {
            "markdownlint-rule-search-replace": "1.2.0"}}),
        ".markdownlint-cli2.mjs": (
            "import searchReplace from 'markdownlint-rule-search-replace';\n"
            "export default {customRules: [searchReplace],\n"
            "  outputFormatters: [['markdownlint-cli2-formatter-json']],\n"
            "  config: {'search-replace': {rules: [{name: 'frob', message: 'No frob',\n"
            "    searchPattern: '/frob/g'}]}}};\n"),
        "notes/.markdownlint-cli2.cjs": (
            "module.exports = {customRules: [require('markdownlint-rule-titlecase')]};\n"),
        "notes/n.md": "# notes about things\n\nText.\n"})
    hosts = registry.get(ID).manifest.network.hosts
    outcome, out, gate = scan(ID, ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    found = _found(out)
    assert ("README.md", "search-replace") in found and ("notes/n.md", "titlecase-rule") in {
        (u, r.split("/")[-1] if "titlecase" in r else r) for u, r in found}, found
    report = json.loads((out / "reports" / "markdownlint-cli2-results.json").read_text(encoding="utf-8"))
    assert any("search-replace" in r["ruleNames"] for r in report), report
    # The version its package.json gives, installed into the run's scratch only.
    assert not (ws / "node_modules").exists()
    assert "registry.npmjs.org:443" in gate.reached() and gate.refused() == []


# ---------------------------------------------- the markdownlint-cli2: line and project globs
# (prepare()/argv only, so these need no installed markdownlint-cli2.)

def _fake_ctx(tmp_path: Path, *, task: str | None = None, library: Path | None = None):
    ws, out, scratch, inst = (tmp_path / n for n in ("ws", "out", "scratch", "inst"))
    for d in (ws, out, scratch, inst):
        d.mkdir(exist_ok=True)
    inputs: dict = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task)
        inputs["task"] = tmp_path / "task.md"
    if library is not None:
        inputs["library"] = library
    return types.SimpleNamespace(install_dir=inst, workspace=ws, outputs_dir=out,
                                 scratch=scratch, inputs=inputs, as_check=False,
                                 entry_point=types.SimpleNamespace(id="lint"))


# A markdownlint-cli2: line passes --config (a file of the working copy), --configPointer and
# --no-globs through to markdownlint-cli2; --no-globs keeps Haskap's own glob.
def test_a_persons_run_passes_config_configpointer_and_no_globs(tmp_path):
    ctx = _fake_ctx(tmp_path, task="markdownlint-cli2: --config package.json "
                                   "--configPointer /markdownlint --no-globs\n")
    (ctx.workspace / "package.json").write_text('{"markdownlint": {"MD013": false}}\n')
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert a[a.index("--config") + 1] == str(ctx.workspace / "package.json")
    assert a[a.index("--configPointer") + 1] == "/markdownlint"
    assert "--no-globs" in a and "**/*.{md,markdown}" in a  # --no-globs keeps Haskap's glob


# A config file at a non-standard name is resolved under the working copy.
def test_config_at_a_non_standard_name(tmp_path):
    ctx = _fake_ctx(tmp_path, task="markdownlint-cli2: --config .github/linters/.md.yml\n")
    (ctx.workspace / ".github" / "linters").mkdir(parents=True)
    (ctx.workspace / ".github" / "linters" / ".md.yml").write_text("config:\n  MD013: false\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert a[a.index("--config") + 1] == str(
        ctx.workspace / ".github" / "linters" / ".md.yml")


# When the project's top-level options file sets globs, Haskap's own positive glob is left off
# so only the project's apply (its # exclusions stay).
def test_project_globs_replace_haskaps_glob(tmp_path):
    ctx = _fake_ctx(tmp_path)
    (ctx.workspace / ".markdownlint-cli2.jsonc").write_text(
        '{"globs": ["docs/**/*.md"], "config": {"default": true}}\n')
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert "**/*.{md,markdown}" not in a
    assert any(g.startswith("#") for g in a)  # the # exclusions remain
    assert mod.project_globs(ctx.workspace, None) is True


# A --config file that itself sets globs is honoured the same way.
def test_config_globs_replace_haskaps_glob(tmp_path):
    ctx = _fake_ctx(tmp_path, task="markdownlint-cli2: --config my.yaml\n")
    (ctx.workspace / "my.yaml").write_text("globs:\n  - docs/**/*.md\nconfig:\n  default: true\n")
    a = list(mod.RUNNER.prepare(ctx).argv)
    assert "**/*.{md,markdown}" not in a


# Anything but the three allow-listed options, a --config outside the working copy, and the
# options Haskap sets are each refused with a clear message.
def test_bad_markdownlint_options_are_refused(tmp_path):
    for task, why in (
            ("markdownlint-cli2: --config ../outside.yml\n", "not a file of the working copy"),
            ("markdownlint-cli2: --output x\n", "does not take"),
            ("markdownlint-cli2: --config\n", "needs a file"),
            ("markdownlint-cli2: --fix\n", "Haskap sets")):
        ctx = _fake_ctx(tmp_path, task=task)
        with pytest.raises(ValueError, match=why):
            mod.RUNNER.prepare(ctx)
