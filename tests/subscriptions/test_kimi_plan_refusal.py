# tests/subscriptions/test_kimi_plan_refusal.py
# Purpose: Checks how Haskap handles Kimi Code's refusal of a model the plan does not
#   include (HTTP 401, "Your current subscription does not have access to ...").
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the pinned Kimi Code CLI against the stand-in account; nothing leaves 127.0.0.1.
# Haskap sends the turn once, sets KIMI_LOOP_MAX_ATTEMPTS_PER_STEP=1 and does not retry
# the refusal. The second model request is the CLI's own resend after it renewed its
# sign-in token (/api/oauth/token) on the 401. The refusal is classified as the model
# not being included (UNSUPPORTED, code kimi_plan_access): never retried and never a
# limit.

from __future__ import annotations

import pytest

from harness.subscription import classify
from tests.subscriptions.test_kimi_runtime import _session, _turn
from tests.support.kimi_fixture import needs_real_cli

REFUSAL = {"status": 401, "error": {"error": {
    "message": "Your current subscription does not have access to kimi-for-coding-highspeed. "
               "Upgrade to higher-tier Kimi Code plans.", "type": "invalid_request_error"}}}


# Checks that a plan refusal is classified as unsupported, counts two model requests
# (the refused one and the CLI's resend after its token renewal), and that Haskap sends
# nothing more.
@needs_real_cli()
@pytest.mark.toolchain
def test_a_plan_refusal_is_sent_once_by_haskap_and_the_second_request_is_the_clis_token_renewal(kimi):
    kimi.real()
    kimi.sign_in()
    before = len(kimi.world.seen)
    kimi.world.script = lambda body, n: dict(REFUSAL)
    s, _ = _session()
    try:
        s.open()
        out = _turn(s)
        turns_after = len(kimi.world.chat_requests())
    finally:
        s.close()
    f = out["failure"]
    assert (f["kind"], f["code"]) == (classify.UNSUPPORTED, "kimi_plan_access")
    assert classify.UNSUPPORTED not in classify.TRANSIENT | classify.PAUSES
    # Two model requests: the refused one and the CLI's one resend on the renewed token,
    # with the CLI's token renewal between them.
    assert out["requests"] == 2 and turns_after == 2
    paths = [x["path"].split("?")[0] for x in kimi.world.seen[before:]]
    chats = [i for i, p in enumerate(paths) if p == "/coding/v1/chat/completions"]
    assert len(chats) == 2 and "/api/oauth/token" in paths[chats[0] + 1:chats[1]]
    # Haskap's own session asks nothing more after the refusal.
    assert len(kimi.world.chat_requests()) == 2
