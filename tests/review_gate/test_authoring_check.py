# tests/review_gate/test_authoring_check.py
# Purpose: Checks the advisory findings of harness.decide.authoring: a new Python file's
#   header names its own path, every importer a header names exists and imports the
#   file, and a changed importer of a file with a header is listed in that header.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The trees are written by the tests and no model runs. The check is advisory, so the
# tests assert on what it reports, not on a block.

from __future__ import annotations

from pathlib import Path

from harness.decide import authoring


# Writes `files` (relative path -> text) under `root`, creating parent directories.
# Returns: root.
def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return root


HEADER_RUN = ("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n# tools/run.py\n"
              "# Purpose: runs the nightly export.\n# Used by: tools/run2.py (import)\n"
              "\nimport sys\n\n\n# Exports today's rows; returns how many; raises OSError.\n"
              "def export():\n    return 0\n")
RUN2 = ("# tools/run2.py\n# Purpose: retries the export.\n# Used by: unknown (cron)\n"
        "\nfrom tools import run\n\nrun.export()\n")


# Checks that a header after a shebang and coding line, whose importer really imports
# the file, produces no findings and both files are reported as checked.
def test_a_well_formed_header_and_a_verified_importer_raise_nothing(tmp_path):
    root = _tree(tmp_path, {"tools/__init__.py": "", "tools/run.py": HEADER_RUN,
                            "tools/run2.py": RUN2})
    checked, found = authoring.check(root, [("A", "tools/run.py"), ("A", "tools/run2.py")])
    assert checked == ["tools/run.py", "tools/run2.py"] and found == [], found


# Checks that a new file without a header and a new file whose header names another
# path are reported, and that a modified file without a header is not.
def test_a_new_file_without_its_path_header_is_reported(tmp_path):
    root = _tree(tmp_path, {"app.py": "import os\n\n\ndef main():\n    pass\n",
                            "lib/util.py": "# lib/helpers.py\n# Purpose: x\nX = 1\n"})
    _c, found = authoring.check(root, [("A", "app.py"), ("A", "lib/util.py")])
    assert {(f["file"], f["kind"]) for f in found} == {("app.py", "header_missing"),
                                                       ("lib/util.py", "header_path")}, found
    # A file changed (not new) without a header is not asked for one.
    _c, found = authoring.check(root, [("M", "app.py")])
    assert found == []


# Checks that a header importer that does not import the file and one that does not
# exist are both reported.
def test_an_importer_named_in_a_header_must_exist_and_import_it(tmp_path):
    named = HEADER_RUN.replace("# Used by: tools/run2.py (import)",
                               "# Used by: tools/run2.py, tools/run3.py")
    root = _tree(tmp_path, {"tools/__init__.py": "", "tools/run.py": named,
                            "tools/run2.py": "# tools/run2.py\n# Purpose: x\nimport json\n"})
    _c, found = authoring.check(root, [("M", "tools/run.py")])
    assert {(f["file"], f["kind"], f["detail"].split(" ")[3]) for f in found} == {
        ("tools/run.py", "importer_does_not_import", "tools/run2.py"),
        ("tools/run.py", "importer_missing", "tools/run3.py")}, found


# Checks that a changed file importing a module whose header lists other importers is
# reported as importer_not_recorded on that module.
def test_an_importer_left_off_the_imported_files_list_is_reported(tmp_path):
    run = HEADER_RUN.replace("# Used by: tools/run2.py (import)", "# Used by: tools/other.py")
    root = _tree(tmp_path, {"tools/__init__.py": "", "tools/run.py": run, "tools/run2.py": RUN2,
                            "tools/other.py": "# tools/other.py\nfrom tools.run import export\n"})
    _c, found = authoring.check(root, [("M", "tools/run2.py")])
    assert [(f["file"], f["kind"]) for f in found] == [("tools/run.py", "importer_not_recorded")]
    assert "tools/run2.py imports it" in found[0]["detail"]


# Checks that `from .core import X` counts as importing pkg/core.py.
def test_relative_imports_count_as_importing(tmp_path):
    root = _tree(tmp_path, {"pkg/__init__.py": "",
                            "pkg/core.py": "# pkg/core.py\n# Purpose: x\n# Used by: pkg/cli.py\nX = 1\n",
                            "pkg/cli.py": "# pkg/cli.py\n# Purpose: y\n# Used by: unknown\nfrom .core import X\n"})
    _c, found = authoring.check(root, [("A", "pkg/core.py"), ("A", "pkg/cli.py")])
    assert found == [], found
