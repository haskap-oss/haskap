# harness/agents/image_gate.py
# Purpose: Decides whether the images a tool returns may go to the role's model, and puts a short note in place of each one that may not.
# Used by: harness.agents (roles, confined_tools, browser_tool, closer_view_tool), harness.subscription (plan_role,
#   tool_server).
#
# An image goes to a model only on a connection that sends image bytes (models.yaml
# routes ``images``: capabilities.image_routes) and only to a model recorded as
# reading images: the rule a picture attachment and a turn's screenshots are held to.
# A tool result is held to it too, whatever the tool: the SDK's file editor returns
# a picture file it views as an image whatever the model, and the browser and the
# closer view return screenshots. The decision is carried by the model client of the
# role's agent (the SDK's ``LLM.vision_is_active``): roles.build_llm turns vision off
# where the connection or the model takes no images (the SDK then serialises no
# image part of any message), and a plan role's placeholder client is given the
# plan's decision (plan_role._placeholder_llm). The tools read it from their
# conversation and return NOTE in place of each image; the MCP tool server the plan
# runtimes call does the same as the content leaves Haskap.

from __future__ import annotations

from openhands.sdk.llm import ImageContent, TextContent

NOTE = "image not shown: this model is not sent images"


# Returns: Whether the connection route_id sends image bytes to its models.
def route_sends(route_id: str) -> bool:
    from harness.catalog import capabilities

    return bool(route_id) and route_id in capabilities.image_routes()


# Whether Haskap's own model client for model_ref (an API key, or a subscription spoken
# to through the egress proxy) may send images, by its adapter's connection and the
# catalogue's record of the model.
# Returns: False when the connection sends no images or the catalogue records the model
#   without vision; None otherwise (the connection sends images or is not recorded, and
#   the model is recorded with vision or not at all): the SDK's own reading of the model
#   then applies.
def client_sends(model_ref: str) -> bool | None:
    from harness import providers
    from harness.catalog import capabilities
    from harness.catalog.enforcement import model_info

    a = providers.adapter_of(model_ref)
    if a is not None and capabilities.route(a.id) is not None and not route_sends(a.id):
        return False
    info = model_info(model_ref)
    if info and "vision" not in (info.get("caps") or ()):
        return False
    return None


# Returns: Whether the model client llm takes images (its vision_is_active); False for
#   none, or when it cannot tell.
def of_llm(llm) -> bool:
    try:
        return llm is not None and bool(llm.vision_is_active())
    except Exception:  # noqa: BLE001 - not known: no image is sent
        return False


# Returns: Whether the agent of a conversation (or its state) takes images, by its
#   model client (of_llm); False when it has none.
def of_agent_holder(holder) -> bool:
    return of_llm(getattr(getattr(holder, "agent", None), "llm", None))


# Returns: parts as a list, unchanged when images is true; otherwise each image part
#   replaced by one text part saying NOTE.
def shown(parts, images: bool) -> list:
    if images:
        return list(parts or [])
    return [TextContent(text=NOTE) if isinstance(p, ImageContent) else p for p in parts or []]


# Returns: obs unchanged when images is true or it holds no image part in its
#   content; otherwise a copy whose content has NOTE in place of each image.
def withheld(obs, images: bool):
    content = list(getattr(obs, "content", None) or [])
    if images or not any(isinstance(p, ImageContent) for p in content):
        return obs
    return obs.model_copy(update={"content": shown(content, False)})
