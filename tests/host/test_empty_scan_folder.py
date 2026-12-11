# tests/host/test_empty_scan_folder.py
# Purpose: A host workflow whose entry node runs a scanner's entry point (one that only reads a
#   working copy, gitleaks scan) with nothing given to it and a workspace that is not the run's
#   shared copy is refused when loaded (harness.host.workflow.parse), by node, in a plain
#   sentence: it would scan an empty folder and report a pass. Inputs, Library items, a check
#   or the shared workspace make it loadable; an entry point that changes code is not affected.
# Used by: pytest.

from __future__ import annotations

import itertools

import pytest

from harness.host import workflow as hw

SCAN = {"type": "entry", "entry": "gitleaks", "entry_point": "scan"}


def _wf(node: dict, *before: dict) -> dict:
    nodes = [*before, {"id": "scan", **SCAN, **node}]
    edges = [{"from": a["id"], "to": b["id"]} for a, b in itertools.pairwise(nodes)]
    edges.append({"from": "scan", "to": "end"})
    return {"format": hw.FORMAT, "name": "t", "start": nodes[0]["id"], "nodes": nodes,
            "edges": edges}


@pytest.mark.parametrize("workspace", ["auto", "own"])
def test_a_scanner_with_an_empty_folder_is_refused(workspace):
    with pytest.raises(hw.HostWorkflowError) as err:
        hw.parse(_wf({"workspace": workspace}))
    [why] = err.value.problems
    assert why.startswith("node scan: gitleaks's scan only reads a working copy")
    assert 'workspace to "shared"' in why and "Library" in why


def test_a_scanner_that_is_given_something_loads():
    for given in ({"workspace": "shared"}, {"check": {"of": []}},
                  {"library": [{"item": "0" * 64, "name": "a.txt", "port": "library"}]}):
        hw.parse(_wf(given))
    first = {"id": "first", **SCAN, "workspace": "shared"}
    hw.parse(_wf({"inputs": ["first"]}, first))


def test_an_entry_that_makes_a_change_keeps_its_own_folder_by_default():
    hw.parse(_wf({"entry": "mini-swe-agent", "entry_point": "solve"}))
