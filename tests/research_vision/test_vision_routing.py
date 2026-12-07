# tests/research_vision/test_vision_routing.py
# Purpose: Checks that no GLM model is used for work that needs images, because the
#   catalogue records no image input for any GLM model, and that a saved chain that says
#   otherwise is refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A role that needs vision refuses every GLM model on either GLM route in every chain
# position, with one short reason. Routes are built directly (tests/support/vision_world.py
# routes), each test stating which connections exist. Nothing is called.

from __future__ import annotations

import pytest

from harness.catalog.enforcement import known_models
from harness.providers import availability
from harness.runtime import agent_profiles as ap
from tests.support.probes import model_capabilities
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    sel,
)
from tests.support.vision_world import routes

GLM_FLASH = "glm-coding/glm-5.3-flash"

GLM_MODELS = [m for m in known_models() if m.startswith(("glm/", "glm-coding/"))]
VISION_MODELS = [m for m in known_models() if "vision" in model_capabilities(m)]
IMAGE_ROLES = ["visual-inspector", "browser-acceptance", "spec"]


# ------------------------------------------------------------------ the catalogue

# No GLM model in the catalogue records image input, while some OpenAI or Anthropic
# model does.
def test_the_catalogue_records_no_image_input_for_any_glm_model():
    assert GLM_MODELS, "the catalogue has GLM models"
    assert all("vision" not in model_capabilities(m) for m in GLM_MODELS)
    assert VISION_MODELS and any(m.startswith(("openai/", "anthropic/")) for m in VISION_MODELS)


# Every GLM model, on the GLM API or the GLM Coding Plan, is unavailable for each image
# role for capability with one reason, and the options offered hold no GLM model.
@pytest.mark.parametrize("profile", IMAGE_ROLES)
def test_no_glm_model_is_offered_for_a_role_that_works_from_images(profile):
    rts = routes("glm", "glm-coding", "anthropic", "openai")
    for model in GLM_MODELS:
        route = model.split("/")[0]
        a = availability.of(sel(route, model), ap.BY_ID[profile].needs, profile=profile, rts=rts)
        assert not a["available"] and a["kind"] == "capability", model
        assert a["reason"] == f"{ap.BY_ID[profile].name} needs image input; this model does not offer it."
    offered = {o["model"] for o in availability.options(profile, rts=rts) if o["available"]}
    assert offered and not offered & set(GLM_MODELS)


# Saving a browser-acceptance chain with a GLM model first or second is refused for
# image input, and nothing is saved.
@pytest.mark.parametrize("glm_entry", [sel("glm-coding", "glm-coding/glm-5.3"),
                                       sel("glm-coding", GLM_FLASH)])
def test_a_chain_cannot_hold_a_glm_model_in_a_role_that_works_from_images(glm_entry):
    for position in (0, 1):
        with pytest.raises(ap.SelectionRefused) as err:
            chain = [sel(ANTHROPIC_API, CLAUDE), glm_entry]
            if position == 0:
                chain.reverse()
            ap.save("browser-acceptance", chain[0], chain[1:], rts=routes("glm", "glm-coding",
                                                                         "anthropic"))
        assert "image input" in err.value.problems[0]["message"]
    assert ap.get("browser-acceptance") is None
