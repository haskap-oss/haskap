# tests/support/vendor_standin.py
# Purpose: A stand-in catalog entry whose vendor account is required and signed in to in the
#   vendor's own window ("Example Vendor", its "Example account"), for the tests of a required
#   sign-in's needs, blockers, buttons and sign-in sandbox: no listed entry has one since Unity was
#   removed (2026-11-24). Made from Impeccable's manifest (its pinned source, skills and host),
#   with its account made required, a window sign-in and a marker that is a plain file; listed
#   only while a test asks for it (``listed``).
# Used by: tests/ui/test_catalog_needs.py, tests/ui/test_catalog_needs_ui.py,
#   tests/ui/test_catalog_setup_rules.py, tests/ui/test_catalog_setup_ui.py.

from __future__ import annotations

import dataclasses

ID = "example-vendor"
NAME = "Example Vendor"
VENDOR = "Example"


# Returns: The stand-in entry (harness.entries.registry.Entry), not listed.
def entry():
    from harness.entries import registry

    imp = registry.get("impeccable")
    m = imp.manifest
    account = m.pack.account.model_copy(update={
        "name": "Example account", "vendor": VENDOR, "required": True, "adds": "",
        "signin_how": "window", "env": {}, "home": (".example",),
        "state_file": "home/.example/licence.txt", "state_key": ""})
    pack = m.pack.model_copy(update={"account": account})
    made = m.model_copy(update={"id": ID, "name": NAME, "pack": pack, "shelf": "games",
                                "group": "games", "outcome": "Build with the example vendor",
                                "summary": "A stand-in entry with a required vendor sign-in."})
    return dataclasses.replace(imp, manifest=made)


# Lists the stand-in beside the catalog's own entries for the rest of the test (``monkeypatch``).
# Returns: The stand-in.
def listed(monkeypatch):
    from harness.entries import registry

    e = entry()
    found = (*registry._checkout_entries(), (ID, e))
    monkeypatch.setattr(registry, "_checkout_entries", lambda: found)
    # The registry's own caches of that list (get's of one entry, entries' with local pins
    # applied) see it too, and are back as they were after the test.
    monkeypatch.setattr(registry, "_checkout_one", lambda i: dict(found).get(i))
    monkeypatch.setattr(registry, "_APPLIED", None)
    return e


# Writes the stand-in's signed-in marker in its account folder (harness.entries.vendor_signins).
def sign_in() -> None:
    from harness.entries import vendor_signins

    marker = vendor_signins.ensure(ID) / "home" / ".example" / "licence.txt"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"stand-in")
