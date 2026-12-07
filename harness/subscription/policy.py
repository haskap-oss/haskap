# harness/subscription/policy.py
# Purpose: A subscription account as its record says (Account: connected, models, the limit
#   it stands at) and a plan model's name as the plan's runtime spells it (plan_model).
# Used by: harness.providers.accounts (Account), harness.haskap_agents.hosting and
#   harness.providers.search.helper_search (plan_model).

from __future__ import annotations

from dataclasses import dataclass, field

# ------------------------------------------------------------------ runtimes

# The id a subscription's runtime is given for a model reference: the model's id
# without its adapter (``openai/gpt-6`` becomes ``gpt-6``), except a Kimi Code
# reference, which its CLI is given whole.
def plan_model(model: str) -> str:
    from harness import providers

    head, mid = providers.split(model)
    return mid if head and head != "kimi-code" and mid else model


# What the page and the validator know of a connected plan, without secrets: the
# stored sign-in's public view plus the pinned runtime's model knowledge (``known``).
@dataclass
class Account:
    provider: str = "openai"
    auth_state: str = "not_connected"
    models: list[str] | None = None
    limit: dict | None = None
    known: dict = field(default_factory=dict)

    # The plan of ``provider`` from its stored sign-in (no secret), with the pinned Codex
    # runtime's model knowledge when connected; ``anthropic`` delegates to ``load_claude``.
    @classmethod
    def load(cls, provider: str = "openai") -> Account:
        from harness.paths import codex_home
        from harness.subscription import codex_runtime, store

        if provider == "anthropic":
            return cls.load_claude()
        pub = store.public(provider)
        known = codex_runtime.known_models(codex_home() / provider) if pub["connected"] else {}
        return cls(provider=provider, auth_state=pub["auth_state"], models=pub.get("models"),
                   limit=pub.get("limit"), known=known)

    # The Claude subscription as Claude Code last reported it (``claude_signin.public``).
    # ``models`` is None (Claude Code lists none); ``known`` comes from the catalogue.
    @classmethod
    def load_claude(cls) -> Account:
        from harness.subscription import claude_signin

        pub = claude_signin.public()
        return cls(provider="anthropic", auth_state=pub["auth_state"], models=None,
                   limit=pub.get("limit"), known=claude_known() if pub["connected"] else {})

    # Whether the plan has a sign-in in any state but ``not_connected``.
    @property
    def connected(self) -> bool:
        return self.auth_state != "not_connected"

    # Whether the recorded usage limit still holds (``accounts.limit_state``, the one rule).
    def limited_now(self, now: float | None = None) -> bool:
        from harness.providers import accounts

        return accounts.limit_state(self.limit, now)["limited"]     # the one rule


# What the catalogue records of each Anthropic model, in the shape of the pinned
# Codex runtime's catalogue: {slug: {display_name, input_modalities}}.
def claude_known() -> dict[str, dict]:
    from harness import providers
    from harness.catalog.enforcement import known_models, model_info

    out = {}
    for ref in known_models():
        head, slug = providers.split(ref)
        if head == "anthropic" and slug:
            caps = set(model_info(ref).get("caps") or ())
            out[slug] = {"display_name": model_info(ref).get("name") or slug,
                         "input_modalities": ["text", *(["image"] if "vision" in caps else [])]}
    return out


# ------------------------------------------------------------------ in the run


