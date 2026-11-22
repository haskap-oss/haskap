# tests/local_llm/test_local_llm_route.py
# Purpose: Settings' requests about local models Haskap runs (harness.local_llm.route): before opting in the card says what local models are and cost, and nothing can be installed; opting in, the way ("Haskap runs it for you" or "Your own server") and its words; a runtime is used and a model picked only once installed; the model list follows the runtime in use with each model's fit in words; turning local models off stops the server and deletes nothing; "Your own server" keeps working as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.local_llm import catalogue, install, route, settings
from harness.providers import local_models
from tests.local_llm.world import world  # noqa: F401


def test_before_opting_in_it_says_what_it_costs_and_installs_nothing(world):  # noqa: F811
    code, st = route.status()
    assert code == 200 and not st["opted_in"] and st["way"] == "own"
    assert "disk space" in st["costs"] and "memory" in st["costs"] and "slower" in st["costs"]
    assert [r["state"] for r in st["runtimes"]] == ["not_installed"] * 3
    code, out = route.answer({"op": "install", "runtime": "llama_cpp"})
    assert code == 409 and "Say yes" in out["error"]
    assert route.answer({"op": "way", "way": "haskap"})[0] == 409


def test_opting_in_then_install_use_and_pick(world):  # noqa: F811
    code, out = route.answer({"op": "opt_in"})
    assert code == 200 and out["opted_in"] and out["way"] == "haskap"
    vllm = next(r for r in out["runtimes"] if r["id"] == "vllm")
    assert not vllm["suits"] and "no NVIDIA graphics card" in vllm["suits_words"]
    # Not installed: it cannot be used, and its models are not listed.
    assert route.answer({"op": "use_runtime", "runtime": "llama_cpp"})[0] == 409
    assert out["models"] == []
    r = catalogue.runtime("llama_cpp")
    install.install_runtime(r)
    code, out = route.answer({"op": "use_runtime", "runtime": "llama_cpp"})
    assert code == 200 and out["runtime"] == "llama_cpp"
    rows = {m["id"]: m for m in out["models"]}
    assert rows["small"]["fits"] and rows["small"]["fits_words"].startswith("Fits this computer")
    assert not rows["huge"]["fits"] and rows["huge"]["fits_words"].startswith("Too big")
    assert route.answer({"op": "pick", "model": "small"})[1]["error"].startswith(
        "Small model is not downloaded")
    install.install_model(r, r.model("small"))
    code, out = route.answer({"op": "pick", "model": "small"})
    assert code == 200 and out["model"] == "small" and out["said"] == "Small model is the local model now."
    picked = next(m for m in out["models"] if m["picked"])
    assert picked["server"]["words"] == "Not running"
    # The connection now serves it.
    assert local_models.load().managed == "small"


def test_your_own_server_keeps_working_as_before(world, tmp_path):  # noqa: F811
    local_models.save("http://127.0.0.1:8080/v1", ["qwen3-coder:30b"])
    assert local_models.load().address == "http://127.0.0.1:8080/v1"
    route.answer({"op": "opt_in"})
    # Haskap's way, nothing picked: the connection is not set up (no address is guessed).
    assert local_models.load() is None
    code, out = route.answer({"op": "way", "way": "own"})
    assert code == 200 and out["way"] == "own"
    assert local_models.load().models == ("qwen3-coder:30b",)


def test_turning_local_models_off_stops_and_deletes_nothing(world):  # noqa: F811
    route.answer({"op": "opt_in"})
    r = catalogue.runtime("llama_cpp")
    install.install_runtime(r)
    code, out = route.answer({"op": "opt_out"})
    assert code == 200 and not out["opted_in"] and catalogue.runtime_installed(r)
    assert settings.way() == "own"


def test_removing_says_what_went_with_it(world):  # noqa: F811
    route.answer({"op": "opt_in"})
    r = catalogue.runtime("llama_cpp")
    install.install_runtime(r)
    install.install_model(r, r.model("small"))
    st = route.status()[1]
    row = next(x for x in st["runtimes"] if x["id"] == "llama_cpp")
    assert row["goes_with"] == [{"id": "small", "label": "Small model", "size": r.model("small").size}]
    code, out = route.answer({"op": "remove_runtime", "runtime": "llama_cpp"})
    assert code == 200 and out["said"] == "llama.cpp is removed, with 1 model."


def test_an_unknown_request_is_refused(world):  # noqa: F811
    route.answer({"op": "opt_in"})
    assert route.answer({"op": "start"})[0] == 400
