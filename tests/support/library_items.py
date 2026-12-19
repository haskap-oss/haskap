# tests/support/library_items.py
# Purpose: Puts a file in the Library the way a person's upload reaches it (an attachment
#   record, harness.documents.attachments.index_file), for the Library tests.
# Used by: tests/haskap_agents/test_workspace.py, tests/ui/test_library_inputs_ui.py,
#   tests/ui/test_library_plan_inputs.py, tests/ui/test_workspace_ui.py.

from __future__ import annotations

import json
import tempfile
from pathlib import Path


# Adds `data` as a Library file named `name` under tickets_root, dated `at` (an ISO time; now
# when "").
# Returns: the attachment record.
def add(tickets_root: Path | str, name: str, data: bytes, at: str = "") -> dict:
    from harness.documents import attachments

    with tempfile.TemporaryDirectory(prefix="haskap-library-item-") as d:
        src = Path(d) / name
        src.write_bytes(data)
        rec = attachments.index_file(Path(tickets_root), name, src, {})
    if at:
        f = attachments.root_of(Path(tickets_root)) / rec["id"] / "record.json"
        rec = {**json.loads(f.read_text(encoding="utf-8")), "uploaded": at}
        f.write_text(json.dumps(rec), encoding="utf-8")
    return rec
