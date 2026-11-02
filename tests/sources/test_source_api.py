# tests/sources/test_source_api.py
# Purpose: Checks the removed Settings source APIs leave existing source approval state untouched.
# Used by: pytest focused source-library runs; no external network or real provider is used.

from __future__ import annotations

import hashlib

from harness.sources import library, register
from tests.planning.test_team_tree_ui import _api, world  # noqa: F401


def test_removed_source_routes_do_not_change_existing_approval_state(world):  # noqa: F811
    body = b"\\documentclass{article}\n"
    source = register({
        "id": "local-api-template",
        "name": "Local API template",
        "kind": "template",
        "url": "http://127.0.0.1:1/template.tex",
        "sha256": hashlib.sha256(body).hexdigest(),
        "licence": "LPPL test licence",
        "terms_url": "https://example.test/terms",
        "max_bytes": 4096,
        "hosts": ["127.0.0.1"],
    })
    library.approve(source["id"])
    before = library.view()

    assert _api(world, "GET", "/api/sources")[0] == 404
    assert _api(world, "POST", f"/api/sources/{source['id']}/revoke", {})[0] == 404
    assert library.view() == before
