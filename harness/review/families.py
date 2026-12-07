# harness/review/families.py
# Purpose: Model-family identity and the rule that reviewers are not from the builder's family.
# Used by: harness.checks.review, harness.host.checks, harness.host.estimate,
#   harness.host.refusals, harness.models, and 4 other modules; tests.
#
# The separation rule: a reviewer never shares a family with any model that
# wrote the candidate it reviews. A family is the company that trained the
# weights, whatever route serves them (a plan route and an API route of one
# company are one family). A provider route Haskap declares (harness.providers)
# names its models' family; a bare model id is read by its name. The known
# families are Anthropic, OpenAI, Moonshot (Kimi), Z.ai (GLM), Qwen (Alibaba) and
# Google (Gemini, Gemma). Any other
# model has an unknown family, and separation is never assumed for it: the
# checks here refuse it (fail closed).

from __future__ import annotations

import re

UNKNOWN_FAMILY = "unknown"

# Organisation or model tokens mapped to a canonical family.
_ALIASES = {
    "anthropic": "anthropic", "claude": "anthropic",
    "openai": "openai", "gpt": "openai", "o1": "openai", "o3": "openai",
    "moonshotai": "moonshot", "moonshot": "moonshot", "kimi": "moonshot",
    "zai": "zai", "z-ai": "zai", "zai-org": "zai", "glm": "zai", "zhipuai": "zai",
    "qwen": "qwen", "qwq": "qwen", "qvq": "qwen", "alibaba": "qwen", "dashscope": "qwen",
    "gemini": "google", "google": "google", "gemma": "google",
}


# Returns: token lowercased with every run of other characters turned into a
#   single hyphen, trimmed of hyphens.
def _normalise(token: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", token.strip().lower()).strip("-")


# Returns: The canonical training family of a model string ("anthropic",
#   "openai", "moonshot", "zai", "qwen", "google") or UNKNOWN_FAMILY. A declared provider route
#   prefix decides first (claude-code/claude-sonnet-5 is the route's family),
#   then an organisation prefix (anthropic/claude-opus-5), then the leading
#   tokens of the model name (gpt-5.6-terra), then any known token in it;
#   mistral/mistral-large is unknown.
def model_family(model: str) -> str:
    if not model or not model.strip():
        return UNKNOWN_FAMILY

    segments = [s for s in model.split("/") if s.strip()]
    if not segments:
        return UNKNOWN_FAMILY
    # The aggregator does not train the weights. An unknown organisation
    # stays unknown even if its model name happens to contain "gpt".
    if segments[0].lower() == "openrouter":
        return _ALIASES.get(_normalise(segments[1]), UNKNOWN_FAMILY) if len(segments) == 3 else UNKNOWN_FAMILY
    # A local model (the Local model connection) is the family of the weights it runs, read
    # from its name (harness.providers.local_models.family): never "local", and the unknown
    # family when its name says none.
    if segments[0].lower() == "local" and len(segments) > 1:
        from harness.providers import local_models

        return local_models.family("/".join(segments[1:]))
    # A provider route Haskap declares (harness.providers) names its models'
    # family: Kimi Code's aliases and Kimi Platform's ids are both Moonshot's,
    # whatever the alias looks like. A different route is not a different
    # family.
    if len(segments) > 1:
        from harness import providers

        a = providers.adapter(segments[0])
        if a is not None and a.family:
            return a.family
    # Prefer the organisation segment when the string is org-qualified.
    if len(segments) > 1:
        org = _normalise(segments[0])
        if org in _ALIASES:
            return _ALIASES[org]

    # Otherwise fall back to the leading token of the model name itself.
    leaf = _normalise(segments[-1])
    for token_count in (3, 2, 1):
        prefix = "-".join(leaf.split("-")[:token_count])
        if prefix in _ALIASES:
            return _ALIASES[prefix]

    # Last resort: any known alias appearing as a whole token in the leaf.
    for token in leaf.split("-"):
        if token in _ALIASES:
            return _ALIASES[token]

    return UNKNOWN_FAMILY


# Raised when a reviewer's family cannot be shown to differ from the builder's.
class FamilySeparationError(RuntimeError):
    pass


# Enforces the family separation rule when the review fan-out is wired (not
# when a prompt is written, so editing config cannot skip it). It says nothing
# about the two reviewers relative to each other: what is enforced is that the
# family that wrote a candidate never judges it.
# Errors: Raises FamilySeparationError when the builder's or a reviewer's
#   family is unknown, or when any reviewer shares the builder's family.
def assert_reviewer_separation(
    *, builder_model: str, reviewer_models: dict[str, str], branch: str
) -> None:
    builder = model_family(builder_model)
    if builder == UNKNOWN_FAMILY:
        raise FamilySeparationError(
            f"Cannot verify reviewer separation for branch {branch!r}: builder "
            f"model {builder_model!r} has an unrecognised family. Add it to "
            f"harness.review.families._ALIASES rather than letting the check pass."
        )

    clashes = []
    for role, model in reviewer_models.items():
        family = model_family(model)
        if family == UNKNOWN_FAMILY:
            raise FamilySeparationError(
                f"Cannot verify reviewer separation for branch {branch!r}: "
                f"reviewer {role!r} model {model!r} has an unrecognised family."
            )
        if family == builder:
            clashes.append(f"{role} ({model}) shares family {family!r}")

    if clashes:
        raise FamilySeparationError(
            f"Reviewer/builder family collision on branch {branch!r}: builder "
            f"{builder_model!r} is family {builder!r}; " + "; ".join(clashes)
        )


# --------------------------------------------------------------- contributors


# The one rule every place that picks, falls back to or accepts a reviewer
# applies.
# Returns: Why model may not review a candidate the families in contributors
#   wrote (its family is unknown, or is one of them), or "" when it may.
def independence_problem(model: str, contributors) -> str:
    fam = model_family(model)
    if fam == UNKNOWN_FAMILY:
        return f"{model} has an unrecognised model family, so its independence cannot be shown"
    if fam in set(contributors or ()):
        return (f"{model} is in the {fam} family, which wrote part of this candidate: "
                "a family that wrote it never reviews it")
    return ""
