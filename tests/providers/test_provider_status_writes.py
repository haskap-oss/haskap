# tests/providers/test_provider_status_writes.py
# Purpose: Checks that check results written to the provider status file at the same moment
#   are all kept, and that a model list answered as a JSON array is recorded as unavailable.
# Used by: pytest (scripts/run_tests.py collects it).
# Dummy keys and a local stand-in only (tests/support/provider_standin.py).

from __future__ import annotations

import io
import threading
import time

from harness.runtime import egress_guard
from harness.runtime import provider_keys as pk
from tests.providers.test_provider_keys import GOOD, here, stand_in  # noqa: F401


# Eight results for eight variables written at once (each write slowed down): every one
# is in the status file afterwards.
def test_concurrent_check_results_are_all_kept(here, monkeypatch):  # noqa: F811
    real = pk._write_private

    # Writes as the module does, after a pause that widens any unlocked window.
    def slow(path, data):
        time.sleep(0.05)
        real(path, data)

    monkeypatch.setattr(pk, "_write_private", slow)
    names = [f"VAR_{i}" for i in range(8)]
    threads = [threading.Thread(target=pk._record, args=(n, "fp", {"state": "accepted"}))
               for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(pk._status_data()["checks"]) == names


# A model list answered with a JSON array: refresh_models returns a status (no
# AttributeError) and the key is recorded as not judged.
def test_a_json_array_model_list_is_recorded_unavailable(here, stand_in, monkeypatch):  # noqa: F811
    pk.save("anthropic", GOOD)

    # Stands in for the HTTP answer: a JSON array body.
    class _Resp(io.BytesIO):
        # Enters the response context.
        def __enter__(self):
            return self

        # Leaves it.
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(egress_guard, "urlopen", lambda *a, **k: _Resp(b"[]"))
    st = pk.refresh_models("anthropic")
    last = pk._status_data()["checks"]["ANTHROPIC_API_KEY"]
    assert last["state"] == "unavailable"
    assert st["state"] != "accepted"
