# harness/runtime/model_orders.py
# Purpose: The order each kind of work tries models in, by tiers: the recommended setup's
#   ranking, and the light tier a run's safety check picks its small model from.
# Used by: harness.runtime.profile_defaults (which re-exports ORDERS for the recommended setup
#   of every agent profile), harness.runtime.risk_model (small_model).
#
# Moved from harness.runtime.profile_defaults unchanged, so a run's safety check reads the
# tiers without the recommended setup's code. ORDERS rest on the public evidence in
# profile_defaults.SOURCES and EVIDENCE.

from __future__ import annotations

# The order each kind of role tries models in, by tiers: the first tier is
# what is genuinely suited to the role (Primary and Backup 1 come from it when
# it has an eligible model), the later ones are fallbacks in order. A model
# not listed comes after, in catalogue order; a legacy one last.
_OPUS, _SONNET, _HAIKU = ("anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5",
                          "anthropic/claude-haiku-5-5")
_SOL, _ASTRA, _GSOL, _LUNA = ("openai/gpt-6.1-sol", "openai/gpt-6-astra", "openai/gpt-6-sol",
                              "openai/gpt-6-luna")
_GLM, _FLASH = "glm-coding/glm-5.3", "glm-coding/glm-5.3-flash"
_K3, _K3S, _KFC = "kimi-code/k3", "kimi-code/k3-256k", "kimi-code/kimi-for-coding"
_PK3, _PK27 = "kimi/kimi-k3", "kimi/kimi-k2.7-code"
ORDERS: dict[str, tuple[tuple[str, ...], ...]] = {
    # Difficult planning, architecture, review, evaluation: the strongest by
    # the independent index at the effort Haskap sends (Claude high, ChatGPT
    # medium; role_setup.REASONING). GPT-6.1 Sol before Astra: "near-Astra"
    # at a fifth of the plan credits. Kimi Code's K3 after GLM-5.3 (index 44
    # against 45).
    "deep": ((_OPUS, _SOL, _SONNET, _GLM, _K3), (_ASTRA, _PK3, _GSOL, "openai/gpt-5.6-sol"),
             (_FLASH, _K3S, _HAIKU, _KFC, _PK27, "openai/gpt-5.6-terra", _LUNA)),
    # The Task Planner conversation: as deep work, among models that read images (it sees
    # attached pictures itself; the spec profile needs vision, so GLM is never placed).
    "conversation": ((_OPUS, _SOL, _SONNET, _K3), (_ASTRA, _K3S, _PK3, _GSOL),
                     (_HAIKU, _KFC, _LUNA)),
    # Build, tests, documentation: Sonnet's agentic-coding result and
    # accepted builds, then GLM-5.3 on its own subscription; Kimi Code's K3
    # last of these (level with GLM-5.3 by Z.ai's comparison; Moonshot says it
    # still trails the strongest proprietary models).
    "code": ((_SONNET, _GLM, _OPUS, _SOL, _K3), (_GSOL, _KFC, _PK3, _ASTRA, _PK27),
             (_FLASH, _HAIKU, _LUNA)),
    # Splitting an objective: planning at ordinary demand.
    "split": ((_SOL, _GLM, _SONNET, _OPUS, _K3), (_GSOL, _PK3, _ASTRA), (_FLASH, _HAIKU, _LUNA)),
    # Scoped helpers, summaries, checks: the most efficient models that do
    # the work well, strongest first.
    "light": ((_FLASH, _HAIKU, _LUNA), (_KFC, _SONNET, _GLM, _GSOL, _PK27),
              (_SOL, "openai/gpt-5.6-luna", _PK3)),
    # Checks that look at the application (image input; the GLM Coding Plan
    # sends none): outside the builders' family first, then Claude, whose
    # vendor results on computer use and charts lead; Kimi Code's K3 (it
    # takes images, no vendor result cited) after GPT-6 Sol.
    "vision": ((_SOL, _SONNET, _OPUS), (_GSOL, _K3, _PK3, _ASTRA, _HAIKU), (_LUNA,)),
}
