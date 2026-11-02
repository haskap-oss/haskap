# tests/research_vision/test_vision_routing.py
# Purpose: Checks that no GLM model is used for work that needs images, because the
#   catalogue records no image input for any GLM model, and that a team that says
#   otherwise is refused before it starts.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A role that needs vision refuses every GLM model on either GLM route in every
# chain position, with one short reason. A mixed team (GLM on text and code, an
# OpenAI or Anthropic model on the image roles) is what the person's saved
# profiles make of it: nothing recommends it and nothing fills a missing role.
# An image role whose connection is gone is refused at Start and at resume, and
# the one explanation of the fix tells missing credentials from a connection
# that is turned off (Use this connection). Routes are built directly
# (tests/support/vision_world.py routes), each test stating which connections
# exist. Nothing is called.

from __future__ import annotations

import pytest

from harness.catalog.enforcement import known_models
from harness.providers import availability
from harness.runtime import agent_profiles as ap
from harness.workflow import resolve, v4
from tests.support import team_world as tw
from tests.support.probes import model_capabilities
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CONFIG,
    GLM_API,
    GLM_CODING,
    GLM_PLAN,
    sel,
)

GLM_FLASH = "glm-coding/glm-5.3-flash"
# A team that builds and checks the result in a browser.
WEB = ["prepare", "implement", "browser-validation", "independent-review"]
from tests.support.vision_world import routes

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


# Every GLM model is unavailable for each image role (GLM API models as unsupported, GLM
# Coding Plan models for capability with one reason), and the options offered hold no
# GLM model.
@pytest.mark.parametrize("profile", IMAGE_ROLES)
def test_no_glm_model_is_offered_for_a_role_that_works_from_images(profile):
    rts = routes("glm", "glm-coding", "anthropic", "openai")
    for model in GLM_MODELS:
        route = model.split("/")[0]
        a = availability.of(sel(route, model), ap.BY_ID[profile].needs, profile=profile, rts=rts)
        if route == GLM_API:
            # The GLM API is not supported: refused for that first.
            assert not a["available"] and a["kind"] == "unsupported", model
            continue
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


# ------------------------------------------------------- a mixed team from saved profiles

# Function-scoped fixture: a saved team with GLM Coding Plan models on text and code
# roles and Claude on browser acceptance, over GLM Coding Plan and Anthropic
# connections.
# Returns: The routes and the configuration.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # GLM on text and code through the GLM Coding Plan (the GLM API is not
    # supported), Claude on the role that works from images. Every
    # text role is on a connection this person has: Documentation
    # works on text, on the builders' side, so it is on the plan with them.
    rts = tw.routes(monkeypatch, connected=("glm-coding", "anthropic"))
    tw.save_team(rts, builder=[sel(GLM_CODING, GLM_PLAN)], research=[sel(GLM_CODING, GLM_FLASH)],
                 coordinator=[sel(GLM_CODING, GLM_PLAN)],
                 dependency_check=[sel(GLM_CODING, GLM_PLAN)],
                 escalation=[sel(GLM_CODING, GLM_PLAN)],
                 documentation=[sel(GLM_CODING, GLM_PLAN)])
    tw.save("browser-acceptance", sel(ANTHROPIC_API, CLAUDE), rts=rts)
    return {"rts": rts, "cfg": tw.config()}


# Returns: The team's parameters for WEB (no application is named: each candidate's launch is
#   resolved when it is checked).
def _web(world):
    return v4.build_parameters(world["cfg"], WEB)


# The mixed team uses the saved models and passes the check; with browser acceptance
# unsaved it is missing and blocks Start, with no recovery since a connection that reads
# images exists.
def test_the_mixed_team_is_what_the_saved_profiles_say_and_nothing_more(world):
    p = _web(world)
    assert p["models"]["builder-a"] == GLM_PLAN and p["models"]["browser-acceptance"] == CLAUDE
    assert v4.check_parameters(p, world["cfg"], CONFIG) == []
    # No picture role has a model the person did not save: unsaved, it is missing.
    ap.clear("browser-acceptance")
    p = _web(world)
    assert p["agents"]["browser-acceptance"]["chain"] == [] and "browser-acceptance" not in p["models"]
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    [miss] = [m for m in team["missing"] if m["profile"] == "browser-acceptance"]
    assert miss["blocks_start"] and "recovery" not in miss, "a connection that reads images exists"


# A run edit leaving browser acceptance only a GLM model is refused, naming the providers
# whose models read images (Kimi's among them), never GLM; a GLM backup after a model that
# reads images is accepted: it is skipped when the agent runs (one rule with the Agents page).
def test_a_run_edit_cannot_put_a_glm_model_on_an_image_role(world):
    p = _web(world)
    p["agents"]["browser-acceptance"] = {**p["agents"]["browser-acceptance"],
                                         "chain": [sel(GLM_CODING, GLM_PLAN)], "edited": True}
    [one] = [x for x in v4.check_parameters(p, world["cfg"], CONFIG)
             if x.path == "parameters.agents.browser-acceptance.chain"]
    assert one.message.startswith("None of Browser acceptance's models reads images, so it "
                                  "cannot run."), one.message
    # The note names the providers whose models the catalogue records as
    # reading images (Kimi's among them), never GLM.
    assert all(name in one.message for name in resolve.vision_cards()), one.message
    assert "Kimi" in one.message and "GLM (Z.ai)" not in one.message
    p["agents"]["browser-acceptance"]["chain"] = [sel(ANTHROPIC_API, CLAUDE),
                                                  sel(GLM_CODING, GLM_PLAN)]
    assert not [x for x in v4.check_parameters(p, world["cfg"], CONFIG)
                if x.path == "parameters.agents.browser-acceptance.chain"]


# With the Anthropic connection gone, Start refuses browser acceptance (and the
# reviewers on it) naming the missing key, and the fix links to each provider card that
# reads images, none to GLM.
def test_start_refuses_an_image_role_whose_connection_is_gone_and_names_the_fix(world, monkeypatch):
    p = {**_web(world), "allowance_approved": True}
    definition = v4.resolve_parameters(p, world["cfg"], CONFIG)
    assert v4.availability_problems(definition, world["rts"]) == []
    gone = routes("glm-coding")
    shown = [x for x in v4.availability_problems(definition, gone)
             if x.path == "parameters.agents.browser-acceptance.chain"]
    assert shown and "No Anthropic key is saved" in shown[0].message
    fix = resolve.vision_recovery(gone)
    assert fix["state"] == "no_credentials" and fix["capability"] == "vision"
    # One link to each provider card that serves a model recorded as reading
    # images, Kimi's and OpenRouter's included, and none to GLM.
    assert {link["label"] for link in fix["links"]} == {"Connect Anthropic", "Connect OpenAI", "Connect Kimi",
                                                        "Connect OpenRouter"}
    assert all(link["anchor"].startswith("#settings/models/") and not link["anchor"].endswith("/glm")
               for link in fix["links"])
    # The GLM roles are still fine: only the image role is named.
    assert {x.path for x in v4.availability_problems(definition, gone)} == {
        "parameters.agents.browser-acceptance.chain", "parameters.agents.security-reviewer.chain",
        "parameters.agents.design-reviewer.chain"}


# A team whose Anthropic connection was withdrawn after it started is refused at resume,
# and the fix says Use this connection on the Anthropic card.
def test_a_team_started_before_a_connection_was_withdrawn_is_refused_at_resume_too(world):
    p = {**_web(world), "allowance_approved": True}
    definition = v4.resolve_parameters(p, world["cfg"], CONFIG)
    withdrawn = routes("glm-coding", anthropic=("not_permitted",
                                         "Anthropic is connected but not permitted for new runs"))
    gone = v4.availability_problems(definition, withdrawn)
    assert any("browser-acceptance" in x.path for x in gone), gone
    fix = resolve.vision_recovery(withdrawn)
    assert fix["state"] == "not_permitted" and "Use this connection" in fix["message"]
    assert fix["links"][0]["anchor"] == "#settings/models/anthropic"
