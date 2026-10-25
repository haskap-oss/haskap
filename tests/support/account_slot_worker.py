# tests/support/account_slot_worker.py
# Purpose: One run process making plan calls, for the account-places tests.
# Used by: tests/subscriptions/test_account_slots.py (launched as
#   `python -m tests.support.account_slot_worker <provider> <stand-in url> <go file> <calls>`,
#   and imports StandinSession).
# Each call is the real `plan_role.run_role_on_plan` (its gate, the account's places across
# processes) with the plan session replaced by one whose every turn is a request to the test's
# stand-in, which records when each request began and ended. The worker waits for `<go file>`
# before its first call, so the processes start together.

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
GLM = "glm-coding/glm-5.3"


# A plan session whose every turn is one POST to the test's stand-in URL.
# State: the stand-in URL and the provider name sent in each request body.
class StandinSession:
    # Stores the stand-in URL and provider; `on_item` and `server` exist only because callers set them.
    def __init__(self, url: str, provider: str):
        self.url, self.provider, self.on_item, self.server = url, provider, None, None

    # Sends one request to the stand-in, then answers with the minimal valid object for the schema.
    # Returns: a completed turn result (text is `claude_standin.minimal(output_schema)` as JSON).
    # Errors: urllib errors when the stand-in cannot be reached.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        from tests.support.claude_standin import minimal

        req = urllib.request.Request(self.url, data=json.dumps({"provider": self.provider}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read()
        return {"status": "completed", "text": json.dumps(minimal(output_schema)), "usage": {},
                "requests": 1, "failure": None, "runtime": {}}

    # Nothing to release.
    def close(self):
        pass


# Runs `calls` plan calls on `provider` after the go file appears.
# Inputs: url is the stand-in; go is the file the test creates to release all workers at once.
# Returns: 0 when every call returned a result; 3 when the go file did not appear in 120 s.
# Errors: AssertionError when a call returns no result; harness errors through run_role_on_plan.
# Side effects: replaces plan_role.session in this process; creates <go dir>/worker-<provider>
#   and the `<go>.ready.<pid>` marker file.
def main(provider: str, url: str, go: str, calls: int) -> int:
    from harness.agents import schemas
    from harness.config import ModelSpec, load_config
    from harness.models import Role
    from harness.subscription import plan_role

    plan_role.session = lambda **k: (StandinSession(url, provider),
                                     {"thread_id": "T", "resumed": False})
    tmp = Path(go).parent / f"worker-{provider}"
    tmp.mkdir(exist_ok=True)
    cfg = load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs", "repo_path": tmp})
    # What the call imports, imported now, so the processes start together.
    import openhands.sdk
    import openhands.sdk.event
    import openhands.sdk.hooks  # noqa: F401

    import harness.agents.roles
    import harness.subscription.tool_server  # noqa: F401

    Path(f"{go}.ready.{os.getpid()}").touch()
    deadline = time.monotonic() + 120
    while not Path(go).exists():
        if time.monotonic() > deadline:
            return 3
        time.sleep(0.02)

    # Makes the plan calls one after another as the Synthesizer role on GLM.
    async def go_calls():
        for _ in range(calls):
            result, _ = await plan_role.run_role_on_plan(
                role=Role.SYNTHESIZER, spec=ModelSpec(model=GLM, api_key_env="ZAI_CODING_API_KEY"),
                message="m", response_schema=schemas.SynthesisOut, config=cfg,
                config_path=CONFIG, workspace=None, provider=provider)
            assert result is not None

    asyncio.run(go_calls())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])))
