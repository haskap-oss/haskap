# tests/execution/test_doc_example_sed.py
# Purpose: Checks how documentation examples running sed are classified: in-place edits
#   outside the project are consequential, scripts that can run commands are unknown, and
#   plain reads and edits inside the project stay safe.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.specialists import doc_examples as dx


# Each sed line and the class it gets.
@pytest.mark.parametrize(("command", "kind"), [
    ("sed -i 's/a/b/' /etc/hosts", dx.CONSEQUENTIAL),
    ("sed --in-place 's/a/b/' ~/.bashrc", dx.CONSEQUENTIAL),
    ("sed -Ei.bak 's/a/b/' ../other/x.txt", dx.CONSEQUENTIAL),
    ("sed '1e id' notes.txt", dx.UNKNOWN),
    ("sed 's/x/date/e' notes.txt", dx.UNKNOWN),
    ("sed -f fix.sed notes.txt", dx.UNKNOWN),
    ("sed -n 's/x/y/p' notes.txt", dx.SAFE),
    ("sed -i 's/a/b/' src/app.py", dx.SAFE),
    ("sed -ne '/start/,/end/p' notes.txt", dx.SAFE),
])
def test_sed_lines_are_classified_by_what_they_touch(command, kind):
    assert dx.classify(command)[0] == kind


# chmod inside the project stays a local write; chown is a system change.
def test_chmod_and_chown_keep_their_classes():
    assert dx.classify("chmod +x scripts/run.sh")[0] == dx.SAFE
    assert dx.classify("chown root scripts/run.sh")[0] == dx.CONSEQUENTIAL
