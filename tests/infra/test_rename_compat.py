# tests/infra/test_rename_compat.py
# Purpose: Checks what was made under Haskap's earlier name: tickets under it are refused, stored
#   fingerprints and conversation ids (fixed values) are unchanged, old session values are
#   redacted, and the sandbox hides the earlier directories.
# Used by: pytest (scripts/run_tests.py collects it).
# Environment variables under the earlier name are never read, and isolated processes drop
#   them. The earlier directories are hidden because they may still hold credentials.

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import pytest

from harness.runtime import legacy_names as ln

OLD = ln.LEGACY                      # the earlier name, lower case
OLD_ENV = ln.LEGACY_ENV_PREFIX


# Checks that a ticket with the earlier name's marker is refused (never read as a ticket),
#   while the same text with the haskap marker parses, and that a rendered ticket uses only
#   the haskap marker.
def test_a_ticket_under_the_earlier_name_is_refused_and_new_ones_use_the_new_marker():
    from harness.decide import ticket_doc
    from harness.models import Ticket

    body = ("# T-1: a title\n\n<!-- {}-ticket v2 -->\n\n## Problem\n\nIt is wrong.\n\n"
            "## Expected files\n\n- a.py\n\n## Definition of done\n\n1. Right.\n\n"
            "## Notes\n\n(none)\n")
    with pytest.raises(ticket_doc.TicketDocError):
        ticket_doc.parse(body.format(OLD))
    new, _ = ticket_doc.parse(body.format("haskap"))
    assert new.problem
    text = ticket_doc.render(Ticket(id="T-2", problem="p", expected_files=("a.py",),
                                    definition_of_done="d"))
    assert "<!-- haskap-ticket v" in text and OLD not in text


# Checks that provider key, Kimi account and Claude org fingerprints and the conversation id
#   namespace are still derived with the earlier name's salts.
def test_stored_fingerprints_and_conversation_ids_are_unchanged():
    from harness.agents import roles
    from harness.runtime import provider_keys
    from harness.subscription import claude_signin, kimi_signin

    # Returns: the first 16 hex digits of sha256("<earlier name>-<salt>:<value>").
    def h(salt, v):
        return hashlib.sha256(f"{OLD}-{salt}:{v}".encode()).hexdigest()[:16]

    assert provider_keys.fingerprint("k") == h("provider-key", "k")
    assert kimi_signin.account_id_hash("u") == h("kimi-account", "u")
    assert claude_signin.org_hash("o") == h("claude-org", "o")
    assert roles._CONVERSATION_NS == uuid.uuid5(uuid.NAMESPACE_URL, f"{OLD}/conversation")


# Checks that session ids in headers, assignments and prose are redacted under both the
#   haskap and the earlier name, in text and in structured values.
@pytest.mark.parametrize("app", ["haskap", OLD])
def test_sessions_under_either_name_are_redacted(app):
    from harness.record.redaction import Redactor, redact

    sid = "0123456789abcdef0123456789abcdef"
    for text in (f"X-{app.capitalize()}-Session: {sid}", f"{app}_session={sid}",
                 f"{app.upper()}_SESSION={sid}", f"{app} session {sid}"):
        assert sid not in redact(text), text
    assert sid not in str(Redactor(()).value({f"x_{app}_session": sid}))


# Checks that TOOLCHAINS and PLAN_MAX_REQUESTS variables under the earlier prefix affect
#   neither paths.env, the toolchain install root nor the plan limits.
def test_variables_under_the_earlier_name_are_never_read(monkeypatch, tmp_path):
    from harness import paths
    from harness.runtime import toolchains
    from harness.subscription import plan_role

    for name in ("HASKAP_TOOLCHAINS", "HASKAP_PLAN_MAX_REQUESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(OLD_ENV + "TOOLCHAINS", str(tmp_path / "tc"))
    monkeypatch.setenv(OLD_ENV + "PLAN_MAX_REQUESTS", "7")
    assert paths.env("TOOLCHAINS") is None and paths.env("PLAN_MAX_REQUESTS") is None
    assert toolchains.install_root() != tmp_path / "tc"
    assert plan_role.limits()[0] != 7


# Checks that isolation.isolate_process removes every variable under the earlier prefix and
#   sets HASKAP_LOCAL_ONLY=1.
def test_an_isolated_process_drops_variables_under_the_earlier_name(monkeypatch, tmp_path):
    from harness.runtime import isolation

    monkeypatch.setenv(OLD_ENV + "SUBSCRIPTIONS", str(Path.home() / ".config" / OLD / "subs"))
    monkeypatch.setenv(OLD_ENV + "LOCAL_ONLY", "0")
    isolation.isolate_process(tmp_path / "iso")
    assert not [k for k in os.environ if k.startswith(OLD_ENV)]
    assert os.environ["HASKAP_LOCAL_ONLY"] == "1"


# Checks that the sandbox's secret paths include the earlier name's config and state
#   directories and the haskap config directory.
def test_every_sandbox_keeps_the_earlier_directories_out_of_reach(monkeypatch, tmp_path):
    from harness.runtime import sandbox

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    secret = sandbox.secret_paths()
    assert tmp_path / "c" / OLD in secret and tmp_path / "s" / OLD in secret
    assert tmp_path / "c" / "haskap" in secret
