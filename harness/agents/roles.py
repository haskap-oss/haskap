# harness/agents/roles.py
# Purpose: Builds and runs role agents on the SDK: model clients, tools, hooks, typed
#   results, replay and continuation of a resumed run's conversations, conversation keys.
# Used by: harness.agents.answered_only, harness.agents.resume_lineage,
#   harness.agents.sdk_stages, harness.agents.spec, harness.cli, harness.github.drafts,
#   harness.record.resume_identity, harness.record.resume_preview,
#   harness.research.evidence_gate, harness.research.tools, harness.specialists.runners,
#   harness.subscription.plan_role, scripts.negative_control.run, scripts.plan_probe;
#   many tests.
#
# Where the policy layer meets the SDK. The vendored tree is not modified: per-role
# model clients go through LLM(base_url=...), typed results through the FinishTool's
# response_schema, path scoping through a PreToolUse hook that runs
# harness/runtime/pathguard.py by absolute file path. Importing this module turns
# off the SDK's ambient plugin, file-agent and vision-profile discovery.
# Reviewers work in a sanitized snapshot of the candidate (harness.review.snapshot:
# no .git, no branch name, no author) with a confined shell, the file editor, the
# archive reader and the task tracker; the path guard keeps their tools inside it.
# TOOL_LESS_ROLES get only finish (and delegation, web or records tools when given);
# browser roles and the visual inspector get no shell, editor or repository either.

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import shlex
import shutil
import sys
import tempfile
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

from openhands.sdk import LLM, Agent, AgentContext, Conversation
from openhands.sdk.hooks import HookConfig, HookDefinition, HookMatcher
from openhands.sdk.llm import ImageContent, Message, TextContent
from openhands.sdk.tool import Tool, register_tool
from openhands.sdk.tool.builtins.finish import FinishTool
from openhands.tools.task_tracker import TaskTrackerTool
from openhands.tools.terminal import TerminalTool
from pydantic import BaseModel, SecretStr, ValidationError

from harness.agents.prompts import system_prompt
from harness.config import ModelSpec, PipelineConfig
from harness.models import (
    BROWSER_ROLES,
    DOCS_ONLY_ROLES,
    READ_ONLY_ROLES,
    REVIEWER_ROLES,
    TOOL_LESS_ROLES,
    Role,
)
from harness.review.masking import (
    ObservationMaskingCondenser,
    RefuseCondensation,
    window_for,
)
from harness.runtime import credentials, git_ops
from harness.runtime import pathguard as _pathguard

# The egress proxy's context lives beside the proxy; egress is re-exported.
from harness.runtime.proxy import _PROXY, egress  # noqa: F401

register_tool("FinishTool", FinishTool)

# Resolved through the module itself, never as a sibling path. The SDK invokes
# the hook by absolute file path and fails open on a hook that will not start,
# so a relative walk that broke when either file moved would remove the guard
# silently. `__file__` cannot drift.
_PATHGUARD_PY = Path(_pathguard.__file__).resolve()


# Constructs an SDK pydantic model, refusing any keyword it has no field or alias for.
# The SDK's models ignore unknown fields (Agent(system_prompt_suffix=...) would build an
# agent with no instructions), so every SDK model this module builds goes through here.
# Returns: cls(**kwargs).
# Errors: TypeError naming the unknown keywords; pydantic's ValidationError through cls.
def sdk[M: BaseModel](cls: type[M], /, **kwargs: Any) -> M:
    accepted = set(cls.model_fields) | {
        f.alias for f in cls.model_fields.values() if f.alias}
    unknown = sorted(set(kwargs) - accepted)
    if unknown:
        raise TypeError(f"{cls.__name__} has no field {', '.join(unknown)}; "
                        "the SDK would ignore it silently")
    return cls(**kwargs)


# Chooses the SDK's num_retries for a model client. The SDK value counts attempts
# (0 and 1 are both one attempt).
# Returns: n + 1 when HASKAP_API_RETRIES is a whole number n (n retries after the first
#   attempt); otherwise configured (the spec's value, from the route and role defaults in
#   harness.workflow.v4).
def api_retries(configured: int) -> int:
    from harness.paths import env

    raw = (env("API_RETRIES", "") or "").strip()
    return int(raw) + 1 if raw.isdigit() else configured


# Builds the SDK model client for a role call from a model spec.
# With the egress proxy running (_PROXY set) the client talks to the proxy with a token
# minted for this client: the grant names the role, builder, admitted call
# (record.budget.current_call), adapter, the call's dispatch Authorization
# (dispatch_gate.for_call: chain position and approved allowance) and request-limit
# note; the proxy forwards to the adapter's route and decides each request there.
# Without the proxy the client gets the real key only for an unknown adapter, a route
# without proxied protocols, or a loopback stand-in; a real provider route gets
# dispatch_gate.NO_PROXY_KEY, which the provider does not accept.
# Inputs: stream asks the client to stream (only used with a token callback);
#   grant_sink receives the grant's public id, never the token.
# Returns: the LLM. max_output_tokens is spec.max_output_tokens, lowered to
#   HASKAP_MAX_OUTPUT_TOKENS without the proxy or on a subscription route (the proxy
#   lowers API-key requests itself), then to the active output allowance's per-request
#   limit. num_retries comes from api_retries. Vision is turned off (disable_vision)
#   where the connection sends no images or the catalogue records the model without
#   them (image_gate.client_sends): the SDK then sends no image part, whatever a tool
#   returned, and the tools say so (harness.agents.image_gate).
# Errors: RuntimeError through credentials.api_key_for when a needed key is missing;
#   TypeError through sdk.
# Side effects: mints a grant in the proxy's state; binds it to the active output
#   allowance (output_allowance.bind).
def build_llm(spec: ModelSpec, *, usage_id: str, role: Role,
              builder_id: str | None = None,
              grant_sink: list[str] | None = None, stream: bool = False) -> LLM:
    # With a proxy running the agent's LLM holds a minted grant, not a provider
    # key, and talks to the harness. The credential is useless anywhere else,
    # so an out-of-band call has nothing to authenticate with.
    from harness import providers
    from harness.agents import output_allowance

    proxy = _PROXY.get()
    adapter = providers.adapter_of(spec.model)
    allowance = output_allowance.ACTIVE.get()
    if proxy is not None:
        from harness.record.budget import current_call

        base_url = proxy.base_url
        # The grant names the admitted call, so the proxy counts each request
        # against that call's hold, and the provider route, so the proxy
        # forwards it there whatever path the client uses.
        from harness.runtime import dispatch_gate
        from harness.subscription import request_limit

        # auth is what the call holds for its requests (its chain position and
        # approved allowance); the proxy decides each request on it as it is sent.
        api_key, grant_id = proxy.state.mint(role=role.value, builder_id=builder_id,
                                             call_id=current_call.get(),
                                             adapter=adapter.id if adapter is not None else "",
                                             auth=dispatch_gate.for_call(),
                                             note=request_limit.call_note())
        if grant_sink is not None:
            grant_sink.append(grant_id)
        if allowance is not None:
            # The proxy counts this client's answers against the call's
            # output allowance (harness.agents.output_allowance).
            output_allowance.bind(grant_id, allowance)
    else:
        # Without a proxy (offline paths), a provider spoken to through
        # another provider's client is pointed at its own endpoint: never the
        # client's default, which would be another company's.
        base_url = spec.base_url or (adapter.base_url if adapter is not None
                                     and adapter.client_prefix != adapter.id else None)
        from harness.paths import is_loopback

        if adapter is not None and adapter.protocols and not (base_url and is_loopback(base_url)):
            # A provider request is decided where it leaves, in the egress
            # proxy (harness.runtime.dispatch_gate): a client outside it is
            # never given a provider's key, so the provider rejects whatever it
            # sends. Only a loopback stand-in is spoken to with a real key.
            from harness.runtime.dispatch_gate import NO_PROXY_KEY

            api_key = NO_PROXY_KEY
        else:
            api_key = credentials.api_key_for(spec.api_key_env, spec.model)

    # HASKAP_MAX_OUTPUT_TOKENS: the proxy lowers an API-key request to it, but
    # not a proxied subscription's request nor one sent without the proxy, so
    # those clients are built with it.
    from harness.record.prices import owner_output_bound

    out_cap = spec.max_output_tokens
    if proxy is None or (adapter is not None and adapter.route == providers.SUBSCRIPTION):
        out_cap = min(out_cap, owner_output_bound() or out_cap)
    from harness.agents import image_gate

    no_images = image_gate.client_sends(spec.model) is False
    return sdk(
        LLM,
        usage_id=usage_id,
        model=providers.client_model(spec.model),
        base_url=base_url,
        api_key=SecretStr(api_key),
        temperature=spec.temperature,
        max_output_tokens=(allowance.for_request(out_cap) if allowance is not None else out_cap),
        timeout=spec.timeout,
        seed=spec.seed,
        num_retries=api_retries(spec.num_retries),
        retry_min_wait=spec.retry_min_wait,
        retry_max_wait=spec.retry_max_wait,
        retry_multiplier=spec.retry_multiplier,
        stream=stream,
        **({"disable_vision": True} if no_images else {}),
        **client_costs(spec.model),
    )


# The per-token prices a model's client is built with when litellm's own table cannot
# hold them: a router's model is called by another provider's name
# (``openrouter/openai/gpt-6-astra`` as ``openai/openai/gpt-6-astra``), which litellm
# files under that provider's model, so the SDK would price the call at the direct
# provider's rates. The pinned input and output rates go on the client instead (every
# input token at the input rate, as the router charges cache reads).
# Returns: {"input_cost_per_token", "output_cost_per_token"}, or {} for a model litellm
#   prices by its own name, one with no price, or one with a long-context tier the two
#   numbers cannot say.
def client_costs(model: str) -> dict[str, float]:
    from harness import providers
    from harness.record.prices import MTOK, price_of

    adapter = providers.adapter_of(model)
    bare = model.split("/", 1)[-1]
    if adapter is None or adapter.client_prefix == adapter.id or "/" not in bare:
        return {}
    price = price_of(model)
    if price is None or price.long_context is not None:
        return {}
    r = price.rates
    return {"input_cost_per_token": max(r.input, r.cache_read) / MTOK,
            "output_cost_per_token": r.output / MTOK}


# Tells whether a role on this model can have its answer streamed.
# Returns: True when the egress proxy is running and the model's adapter speaks
#   Anthropic Messages or Chat Completions (protocols the proxy relays and accounts for
#   as a stream). False for routes without proxied protocols (the plan runtimes).
def streams_replies(spec: ModelSpec) -> bool:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(spec.model)
    return (_PROXY.get() is not None and a is not None
            and any(p in (wire.ANTHROPIC, wire.OPENAI_CHAT) for p in a.protocols))


_COST_KEYS = ("input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost",
              "cache_creation_input_token_cost", "cache_creation_input_token_cost_above_1hr")


# Reads a model's image and tool-call support from litellm's table.
# Returns: (supports vision, supports function calling), or None when litellm raises
#   (the model is unknown to it).
def _capabilities(litellm, model: str):
    try:
        return (bool(litellm.supports_vision(model)), bool(litellm.supports_function_calling(model)))
    except Exception:  # noqa: BLE001 - unknown to litellm: nothing to preserve
        return None


# Makes the SDK's own per-call cost use the run's pinned prices. The SDK compares a
# conversation's cost with max_budget_per_run between iterations and prices it from
# litellm's table, which can price a configured model at $0 or differently from the
# provider; a ceiling compared with $0 never stops anything.
# For each priced model (and each of subscription_models not in the snapshot, at $0 per
# token) it registers in litellm, under the configured id, the bare name and the client
# name (kimi/kimi-k3 is called as openai/kimi-k3): litellm's own non-cost entry, the
# pinned rates (with long-context rates where priced), and, for a model spoken to
# through another provider's client or recorded in harness/catalog/models.yaml from the
# provider's documentation, the catalogue's tool-call and vision support, the
# connection's input and output limits, and the Responses endpoint where the catalogue
# says api: responses. For a native model recorded from litellm, a registration that
# changes litellm's capability reading is undone.
# Returns: the models left unpriced (litellm refused the entry, or it was undone); for
#   those only the proxy's per-call hold bounds the spend.
# Side effects: mutates litellm.model_cost (process-wide) through litellm.register_model.
def use_prices(snapshot, subscription_models=()) -> list[str]:
    import copy

    import litellm

    from harness import providers
    from harness.catalog.enforcement import model_info
    from harness.record.prices import MTOK

    left: list[str] = []
    rows = [(m, p.rates, p) for m, p in sorted(snapshot.models.items())]
    rows += [(m, None, None) for m in sorted(set(subscription_models)) if m not in snapshot.models]
    for model, r, price in rows:
        adapter = providers.adapter_of(model)
        native = adapter is None or adapter.client_prefix == adapter.id
        client = providers.client_model(model)
        # The configured id, the bare name, and the name the model client is
        # given (``kimi/kimi-k3`` is called as ``openai/kimi-k3``). A router's
        # bare name is another provider's model (``openrouter/openai/gpt-6-astra``
        # would be ``openai/gpt-6-astra``): it is left to that provider's own row,
        # so neither prices the other's calls.
        bare = model.split("/", 1)[-1]
        keys = tuple(dict.fromkeys((model, *(() if "/" in bare else (bare,)), client)))
        before = {k: _capabilities(litellm, k) for k in keys}
        try:
            info = dict(litellm.get_model_info(model if native else client))
        except Exception:  # noqa: BLE001 - not in litellm's table at all
            info = {}
        entry = {k: v for k, v in info.items()
                 if v is not None and k != "key" and "cost" not in k}
        entry.setdefault("mode", "chat")
        meta = model_info(model)
        # Recorded from the provider's documentation (the catalogue's
        # ``source``), not read from litellm: a model litellm's table does not
        # know yet (GPT-6) gets what its documentation says, and the SDK
        # sends it tools and images instead of describing tools in the prompt.
        documented = not native or (bool(meta) and meta.get("source") not in ("", None, "litellm"))
        if documented:
            caps = set(meta.get("caps") or ())
            entry["supports_function_calling"] = "tool_calls" in caps
            entry["supports_vision"] = "vision" in caps
            # The limits on the connection the model is called through (the
            # capability registry's: a plan tier's window where it has one).
            from harness.catalog import capabilities

            cap = capabilities.capability(adapter.id, model) if adapter is not None else None
            if cap is not None and (cap.max_input or cap.context):
                entry["max_input_tokens"] = int(
                    cap.max_input or capabilities.window(adapter.id, model) or cap.context)
            if cap is not None and cap.max_output:
                entry["max_output_tokens"] = int(cap.max_output)
            if meta.get("api") == "responses":
                # Tool calls through the Responses API, as OpenAI documents
                # them for these models (the SDK reads ``supported_endpoints``).
                entry["supported_endpoints"] = ["/v1/chat/completions", "/v1/responses"]
        if r is None:
            entry.update({k: 0.0 for k in _COST_KEYS})
        else:
            entry.update({"input_cost_per_token": r.input / MTOK,
                          "output_cost_per_token": r.output / MTOK,
                          "cache_read_input_token_cost": r.cache_read / MTOK,
                          "cache_creation_input_token_cost": r.cache_write_5m / MTOK,
                          "cache_creation_input_token_cost_above_1hr": r.cache_write_1h / MTOK})
            if price.long_context is not None and price.above:
                k = f"{price.above // 1000}k"
                lc = price.long_context
                entry.update({f"input_cost_per_token_above_{k}_tokens": lc.input / MTOK,
                              f"output_cost_per_token_above_{k}_tokens": lc.output / MTOK,
                              f"cache_read_input_token_cost_above_{k}_tokens": lc.cache_read / MTOK})

        # The litellm provider each name is registered under: a known
        # provider's own, or the client the adapter is spoken to through.
        known = entry.get("litellm_provider") or model.split("/", 1)[0]
        via = known if native else adapter.client_prefix
        saved = {k: copy.deepcopy(litellm.model_cost.get(k)) for k in keys}
        # litellm merges a registered entry into the one it has: a tier price
        # (``..._above_272k_tokens``) these prices do not set would stay and price
        # long calls by someone else's table.
        for k in keys:
            for stale in [c for c in (litellm.model_cost.get(k) or {}) if "_above_" in c and c not in entry]:
                litellm.model_cost[k].pop(stale)
        try:
            litellm.register_model({k: {**entry, "litellm_provider": via} for k in keys})
        except Exception:  # noqa: BLE001 - litellm refused it: leave its table as it was
            for k, v in saved.items():
                if v is not None:
                    litellm.model_cost[k] = v
            left.append(model)
            continue
        # For a model the catalogue records from litellm's own table, litellm is
        # the source of truth: a changed reading puts the entry back. A model
        # recorded from the provider's documentation keeps what it says.
        if native and not documented and any(
                before[k] is not None and _capabilities(litellm, k) != before[k] for k in keys):
            for k, v in saved.items():
                if v is None:
                    litellm.model_cost.pop(k, None)
                else:
                    litellm.model_cost[k] = v
            left.append(model)
    return left


# Builds the PreToolUse hook that runs the path guard (harness/runtime/pathguard.py) on
# every tool call, by absolute file path with this interpreter, configured through
# HARNESS_* variables in one shell-quoted command.
# Inputs: sandbox_root confines every path to that tree (reviewers, read-only roles and
#   their helpers); without it the guard checks only the denylist. hook_log must be
#   absolute (the hook runs in the agent's workspace); run_id and role are passed only
#   with it. read_only lets only the editor's view through; a DOCS_ONLY_ROLES role lets
#   only Markdown writes through. protected (default: harness.decide.protected.current())
#   are paths no tool may change.
# Returns: the HookConfig (matcher "*", 20 s timeout).
# Errors: ValueError for a relative hook_log; TypeError through sdk.
def pathguard_hooks(
    config_path: Path,
    sandbox_root: Path | None = None,
    hook_log: Path | None = None,
    read_only: bool = False,
    run_id: str = "",
    role: str = "",
    protected: Sequence[str] | None = None,
) -> HookConfig:
    if hook_log is not None and not Path(hook_log).is_absolute():
        raise ValueError(
            f"hook log {hook_log} is relative; the guard would resolve it "
            "against the agent's workspace and write there")
    if protected is None:
        from harness.decide import protected as _protected

        protected = _protected.current()
    # A role that may change Markdown files and nothing else, on every route:
    # the API path's hooks and a subscription runtime's tool server both use
    # these (harness.models.DOCS_ONLY_ROLES).
    docs_only = role in {r.value for r in DOCS_ONLY_ROLES}
    return sdk(
        HookConfig,
        pre_tool_use=[
            sdk(
                HookMatcher,
                matcher="*",
                hooks=[
                    sdk(
                        HookDefinition,
                        name="harness-pathguard",
                        # Invoked by absolute file path, never as
                        # `-m harness.pathguard`: the SDK runs hooks with cwd
                        # set to the agent's workspace, where the harness
                        # package may not be importable, and it reads a
                        # hook's exit 1 as "not blocked", so a module-form
                        # failure would remove the guard silently. A file
                        # path depends only on the file existing.
                        # Every value is quoted. This is one shell string, so
                        # a config path, snapshot root or log path containing
                        # a space would split into two words, a failure the
                        # SDK also reads as "not blocked".
                        command=(
                            f"HARNESS_CONFIG={shlex.quote(str(config_path))} "
                            + (f"HARNESS_SANDBOX_ROOT={shlex.quote(str(sandbox_root))} "
                               if sandbox_root is not None else "")
                            + (f"HARNESS_HOOK_LOG={shlex.quote(str(hook_log))} "
                               f"HARNESS_RUN_ID={shlex.quote(run_id)} "
                               f"HARNESS_ROLE={shlex.quote(role)} "
                               if hook_log is not None else "")
                            + ("HARNESS_READ_ONLY=1 " if read_only else "")
                            + ("HARNESS_DOCS_ONLY=1 " if docs_only else "")
                            + (f"HARNESS_PROTECTED={shlex.quote(json.dumps(list(protected)))} "
                               if protected else "")
                            + f"{shlex.quote(sys.executable)} "
                            + shlex.quote(str(_PATHGUARD_PY))
                        ),
                        timeout=20,
                    )
                ],
            )
        ]
    )


# Lists where a role's tools may write, besides their scratch directory.
# Returns: [] without a workspace or for READ_ONLY_ROLES; [workspace] for reviewers and
#   the Documentation role; otherwise [workspace] plus git_ops.copy_git_dir(repo) when
#   repo is given and has one (a builder commits in its worktree, whose objects and refs
#   live there).
def writable_for(role: Role, workspace: Path | None,
                 repo: Path | None = None) -> list[Path]:
    if workspace is None or role in READ_ONLY_ROLES:
        return []
    if role in REVIEWER_ROLES or role in DOCS_ONLY_ROLES:
        # The Documentation role works in a plain copy of the candidate, with
        # no git directory: it writes there and nowhere in the repository.
        return [Path(workspace)]
    out = [Path(workspace)]
    # The copy's git directory from where the harness made the copy, not from
    # asking git in the worktree, whose `.git` pointer a builder can rewrite:
    # the answer would then choose what the next builder may write.
    if repo is not None:
        try:
            out.append(git_ops.copy_git_dir(repo))
        except git_ops.GitError:
            pass      # no git directory of its own: the builder can write none
    return out


# Lists every credential variable the configuration's model specs name (api_key_env),
# sorted. Derived from the config so a newly added provider is covered.
def credential_env_names(config: PipelineConfig) -> tuple[str, ...]:
    return tuple(sorted({spec.api_key_env for spec in config.all_specs()}))


# Lists the variable names blanked in an agent's terminal environment, sorted: the
# configuration's credential names and the run's session keys (credentials.SESSION_NAMES).
def tool_blanked_env(config: PipelineConfig) -> tuple[str, ...]:
    from harness.runtime.credentials import SESSION_NAMES

    return tuple(sorted({*credential_env_names(config), *SESSION_NAMES}))


# Returns: The developer tools' settings under config (build_agent's dev): the run's test
#   command and the gate's secret paths.
def dev_settings(config: PipelineConfig) -> dict:
    secret = getattr(getattr(config, "gate", None), "secret_paths", None)
    return {"command": str(getattr(config, "test_command", "") or ""),
            "secret": list(secret) if secret is not None else None}


# Every tool an agent may be given, by registry name: the harness's own.
ALLOWED_TOOLS = frozenset({
    "FinishTool", "HaskapFileEditorTool", "terminal", "task_tracker", "HaskapBrowserTool",
    "HaskapCloserViewTool", "HaskapDelegateTool", "HaskapWebSearchTool", "HaskapFetchUrlTool",
    "HaskapArchiveTool", "HaskapRunRecordsTool", "HaskapProjectContextTool",
    "HaskapCadViewTool", "HaskapCadRunTool", "HaskapCadExportTool", "HaskapCadMeasureTool",
    "HaskapCadRenderTool", "HaskapCadReferenceTool",
    "HaskapTestRunTool", "HaskapCodeSearchTool", "HaskapGitHistoryTool",
    "HaskapDocumentReadTool", "HaskapDataQueryTool", "HaskapChartTool", "HaskapBoardTool",
    "HaskapNotifyPersonTool", "HaskapAskPersonTool", "HaskapRequestApprovalTool",
    "HaskapDownloadTool",
})


# What the SDK adds to an agent by itself when a conversation starts, beside
# the tools it was given, is turned off for every agent this process runs
# (tests/delegation/test_delegation_routes.py):
#
# * Ambient plugins (``LocalConversation._ensure_plugins_loaded``): every
#   OpenHands plugin found in the workspace (``.agents/plugins``,
#   ``.openhands/plugins``, in the working directory and its repository root)
#   or the home directory. A plugin's MCP servers are started and their tools
#   offered to the model, its hooks run as commands, its skills join the
#   prompt. The workspace is the repository under work, which is untrusted,
#   and none of that runs through the harness's tools, guard or egress.
# * File-based sub-agents (``LocalConversation._register_file_based_agents``):
#   the workspace's ``.agents/agents`` and ``.openhands/agents`` definitions.
#   One naming ``skills:`` makes the SDK list the workspace with a plain
#   ``git ls-files`` in this process, unconfined, and an agent can write
#   that git's config (``core.fsmonitor`` runs a command). Haskap
#   offers no task tool, so they would never be used anyway.
# * The vision tool (``Agent._initialize``): for a model not recorded as
#   reading images, ``inspect_image_with_vision`` whenever a vision-capable
#   profile is saved in ``~/.openhands/profiles``. It asks that model with
#   the profile's own key, outside the proxy, the grant and the allowance.
#
# Each is a name the SDK's own modules look up when they run; a version that
# moves them fails here instead of loading them again.

# Stands in for the SDK's load_available_plugins: finds no plugins.
def _no_ambient_plugins(*_args: Any, **_kwargs: Any) -> dict:
    return {}


# Stands in for the SDK's has_vision_profile_available: no saved vision profile.
def _no_vision_profile() -> bool:
    return False


# Stands in for the SDK's register_file_agents: registers no file-based agents.
def _no_file_agents(*_args: Any, **_kwargs: Any) -> list:
    return []


# Replaces the SDK's plugin, file-agent and vision-profile discovery with the no-ops
# above. Called once at import.
# Errors: ImportError when the SDK module no longer has one of the names.
# Side effects: patches attributes of openhands.sdk.conversation.impl.local_conversation
#   and openhands.sdk.agent.base for the whole process.
def _sdk_discovery_off() -> None:
    import openhands.sdk.agent.base as _agent_base
    import openhands.sdk.conversation.impl.local_conversation as _local

    for module, name, replacement in (
            (_local, "load_available_plugins", _no_ambient_plugins),
            (_local, "register_file_agents", _no_file_agents),
            (_agent_base, "has_vision_profile_available", _no_vision_profile)):
        if not hasattr(module, name):
            raise ImportError(f"{module.__name__}.{name} is gone: check what this SDK version "
                              "adds to an agent by itself before running it")
        setattr(module, name, replacement)


_sdk_discovery_off()


# Returns the capabilities (enforcement.CAPABILITIES_SELECTABLE ids) of the custom agent
# making this call of role (chain.calling_profile: a helper's own template, else the agent
# it works for), or None when that agent is not a custom agent.
# Errors: ValueError when the custom agent's record cannot be read (it is never built with
#   more than it may hold).
def custom_capabilities(role: Role) -> frozenset[str] | None:
    from harness.agents import chain as chain_mod

    pid = chain_mod.calling_profile(role)
    if not pid:
        return None
    from harness.catalog import custom

    try:
        return custom.capabilities_of(pid)
    except Exception as exc:  # unreadable: never built with every tool
        raise ValueError(f"the capabilities of agent {pid} cannot be read: {exc}") from exc


# Returns the registry names (enforcement.REGISTRY_NAMES) of the tools capabilities give: the
# only tools a custom agent keeps of those its role builds, besides the step's interfaces
# (its answer, and the delegate tool when the run made it a lead). Never widens. Web access
# keeps the web tools a run installs (still only where its search permission allows them);
# Downloads names no custom capability: the effective setting selects the terminal and download
# tool instead (harness.runtime.download_scope).
def capability_mask(caps) -> frozenset[str]:
    from harness.catalog.enforcement import REGISTRY_NAMES, tools_of_capabilities

    return frozenset(n for t in tools_of_capabilities(caps) for n in REGISTRY_NAMES.get(t, ()))


# Returns: The tool ids (harness.catalog.enforcement.TOOLS) the built-in profile a call of
#   role runs as lists: the calling profile (harness.agents.chain.calling_profile, such as a
#   built-in agent in a workflow step), else the role's own
#   (harness.runtime.role_setup.profile_for_call); a lead variant's from its base. Empty for
#   a helper, a profile that lists none and an unknown or unreadable profile.
def _builtin_tool_ids(role: Role, *, delegation: str | None = None,
                      permissions: str | None = None) -> tuple[str, ...]:
    from harness import catalog as cat_mod
    from harness.agents import chain as chain_mod
    from harness.runtime.role_setup import profile_for_call

    if role is Role.HELPER:
        return ()
    try:
        pid = (chain_mod.calling_profile(role)
               or profile_for_call(role, delegation=delegation, permissions=permissions))
        cat = cat_mod.catalog()
        p = cat.profiles.get(pid)
        if p is None and pid in cat.variants:
            p = cat.profiles.get(cat.variants[pid].variant_of[0])
    except Exception:  # noqa: BLE001 - an unreadable catalogue adds no tool
        return ()
    return tuple(p.tools) if p is not None else ()


# Returns: The registry names of the developer tools (test runner, code search, git history)
#   the built-in profile a call of role runs as lists in its tools (_builtin_tool_ids); for
#   Haskap's own repository reader (a helper whose node's profile is in
#   agent_profiles.SYSTEM_HELPERS), code search and git history. Empty otherwise (adds
#   nothing).
def builtin_dev_tools(role: Role, *, delegation: str | None = None,
                      permissions: str | None = None) -> frozenset[str]:
    from harness.catalog.enforcement import REGISTRY_NAMES

    if role is Role.HELPER:
        ids = DEV_READ_TOOL_IDS if _system_helper() else ()
    else:
        ids = _builtin_tool_ids(role, delegation=delegation, permissions=permissions)
    return frozenset(n for t in ids if t in DEV_TOOL_IDS for n in REGISTRY_NAMES.get(t, ()))


# The developer tools' ids (harness.catalog.enforcement.TOOLS) a built-in profile may list,
# and the reading ones Haskap's repository reader holds.
DEV_TOOL_IDS = frozenset({"test_runner", "code_search", "git_history"})
DEV_READ_TOOL_IDS = ("code_search", "git_history")
# The document, data and chart tools' ids a built-in profile may list, by the capability whose
# tool each is (harness.agents.document_tools.BY_CAPABILITY).
DOC_TOOL_CAPS = {"documents": "read_documents", "data_query": "query_data", "charts": "make_charts"}
# What an agent whose profile lists the document reader is told when the document readers are
# not ready here: the tool is left out, nothing else.
NO_DOCUMENT_READER = ("Tools: read_document is not offered on this computer, because the "
                      "document readers are missing from this installation (./setup.sh "
                      "installs them). Your other document tools work without them.")


# Returns: True when the call being made is a helper of a profile in
#   agent_profiles.SYSTEM_HELPERS (the Task Planner's repository reader).
def _system_helper() -> bool:
    from harness import delegation as dlg
    from harness.runtime.agent_profiles import SYSTEM_HELPERS

    node = dlg.helper_node()
    return node is not None and getattr(node, "profile", "") in SYSTEM_HELPERS


# Returns: (the capabilities (read_documents, query_data, make_charts) whose tools the built-in
#   profile a call of role runs as lists (_builtin_tool_ids), the sentence the agent is told
#   when one is left out here, else ""). Read documents is left out while the document readers
#   are not ready (harness.documents.runtime.preflight, without importing them); the others
#   need nothing installed. Empty for a helper and a profile that lists none.
def builtin_document_tools(role: Role, *, delegation: str | None = None,
                           permissions: str | None = None) -> tuple[frozenset[str], str]:
    caps = {DOC_TOOL_CAPS[t] for t in _builtin_tool_ids(role, delegation=delegation,
                                                       permissions=permissions)
            if t in DOC_TOOL_CAPS}
    if "read_documents" not in caps:
        return frozenset(caps), ""
    from harness.documents import runtime as doc_runtime

    try:
        ready = doc_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - readers that cannot be found are missing readers
        ready = False
    if ready:
        return frozenset(caps), ""
    return frozenset(caps - {"read_documents"}), NO_DOCUMENT_READER


# Builds a role's SDK agent with the tools the role may hold.
# Tools by role ("extras" are delegate when delegation is given, the web tools its setup
# allows when research is given, run_records when records is given, project_context when
# context is given):
#   helper: as a reader, editor, archive reader, extras, finish; otherwise also a
#   confined terminal and the task tracker. TOOL_LESS_ROLES: extras, finish. Visual
#   inspector: closer view (only with views), web tools, finish. Browser roles: the
#   browser tool, web tools, finish. READ_ONLY_ROLES: editor (view only, by the guard),
#   archive reader, extras, finish. Others: confined terminal, editor, archive reader,
#   task tracker, extras, finish. DOCS_ONLY_ROLES lose the task tracker and archive reader.
#   cad_review adds the 3D CAD viewer for a reviewing or read-only role (a CAD review step);
#   a custom agent with Build CAD models gets the CAD tools in a role that has a terminal;
#   one with Search code or Read git history gets those in a role that has the file viewer,
#   and one with Run tests gets the test runner in a role that has a terminal
#   (harness.agents.dev_tools), as does a built-in profile whose tools list them
#   (builtin_dev_tools); one with Read documents, Query data or Make charts gets
#   those in a role that has the file viewer (charts written only by a role that writes its
#   copy; harness.agents.document_tools). A custom agent then keeps only what capability_mask names of these, its answer and
#   the delegate tool when the run gave it one (a lead slot); nothing is ever added for
#   it, and without Edit files its file editor writes nowhere but its scratch directory.
# Inputs: confined is (writable, scratch), the only places the tools may change; without
#   it only a fresh temporary scratch directory. instructions replaces system_prompt(role)
#   as the system message suffix. llm replaces the client built from spec (a plan route's
#   placeholder, used only to resolve tools). dev is {"command": the run's test command,
#   "secret": the gate's secret_paths} for the developer tools. browser configures the browser tool
#   (CONTINUED_NOTE is not passed to it). sandbox_root is accepted but unused here: path
#   confinement is the hook run_role or plan_role attaches.
# Returns: the Agent, with ThinkTool except for tool-less, read-only roles and the visual
#   inspector, and the condenser from _condenser_for.
# Errors: ValueError for a browser role without browser settings, any tool name outside
#   ALLOWED_TOOLS, or a custom agent whose tools cannot be read; through build_llm and sdk.
# Side effects: may create a temporary scratch directory (not removed here); mints a
#   proxy grant through build_llm when llm is not given.
def build_agent(
    *, role: Role, spec: ModelSpec, response_schema: type[BaseModel], usage_id: str,
    sandbox_root: Path | None = None,
    blank_env: tuple[str, ...] = (),
    grant_sink: list[str] | None = None,
    builder_id: str | None = None,
    confined: tuple[list[Path], Path] | None = None,
    browser: dict | None = None,
    views: dict | None = None,
    llm: LLM | None = None,
    delegation: str | None = None,
    permissions: str | None = None,
    research: str | None = None,
    stream: bool = False,
    instructions: str | None = None,
    records: str | None = None,
    context: str | None = None,
    cad_review: dict | None = None,
    dev: dict | None = None,
    board_scope: dict | None = None,
    interrupt_scope: dict | None = None,
    download_scope: dict | None = None,
) -> Agent:
    from harness.agents.archive_tool import ARCHIVE_TOOL
    from harness.agents.confined_tools import CONFINED_SHELL, EDITOR_TOOL, terminal_env
    from harness.runtime import terminal_net

    writable, scratch = (confined if confined is not None
                         else ([], Path(tempfile.mkdtemp(prefix="haskap-tool-"))))
    caps = custom_capabilities(role)
    edits = caps is None or "edit_files" in caps
    editor = sdk(Tool, name=EDITOR_TOOL, params={
        "writable": [str(p) for p in writable] if edits else [], "scratch": str(scratch)})
    # What an archive in the workspace holds, without extracting it: read
    # only, confined, for every role that has the editor (archive_tool). The
    # Task Planner's also reads the conversation's attached files
    # (harness.runtime.tool_paths.ATTACHED, set for its call by harness.agents.spec).
    from harness.runtime import tool_paths

    attached = tool_paths.ATTACHED.get() if role is Role.SPEC else ""
    archive = sdk(Tool, name=ARCHIVE_TOOL, **({"params": {"attached": attached}} if attached else {}))
    llm = llm if llm is not None else build_llm(spec, usage_id=usage_id, role=role,
                                                builder_id=builder_id, grant_sink=grant_sink,
                                                stream=stream)
    finish = sdk(Tool, name="FinishTool", params={"response_schema": response_schema})
    # ``delegation`` is the handle of this agent's place in the run's
    # delegation tree (harness.delegation): it gets the `delegate` tool, and
    # its helpers get its permissions or fewer.
    from harness.delegation.tool import DELEGATE_TOOL

    delegate = [sdk(Tool, name=DELEGATE_TOOL, params={"handle": delegation})] if delegation else []
    # ``research`` is the handle of this call's web tools (harness.research.run):
    # given only when the role's profile declares them, and placed with the
    # delegate tool, before `finish`.
    web_specs: list = []
    if research:
        from harness.research.tools import _setup as _research_setup
        from harness.research.tools import tool_specs

        web = getattr(_research_setup(research), "web", None)
        web_specs = tool_specs(research, web_search=web is None or "web_search" in web,
                               fetch_url=web is None or "fetch_url" in web)
        delegate = [*delegate, *web_specs]
    # ``records`` is the handle of this run's records (harness.context.
    # records_tool): `run_records`, read only, for a loop's roles and their
    # helpers. Placed with the delegate tool, before `finish`.
    if records:
        from harness.context.records_tool import RECORDS_TOOL

        delegate = [*delegate, sdk(Tool, name=RECORDS_TOOL, params={"handle": records})]
    # ``context`` is the handle of a Task Planner turn's project context
    # (harness.context.project_context_tool): `project_context`, read only and
    # local, given only while the conversation has planning requests to spare.
    if context:
        from harness.context.project_context_tool import CONTEXT_TOOL

        delegate = [*delegate, sdk(Tool, name=CONTEXT_TOOL, params={"handle": context})]
    if board_scope:
        from harness.agents.board_tool import BOARD_TOOL

        delegate = [*delegate, sdk(Tool, name=BOARD_TOOL,
                                  params={"run_dir": board_scope["run_dir"], "slot": board_scope["slot"]})]
    if interrupt_scope:
        from harness.agents.person_tools import PERSON_TOOL_NAMES

        granted = set(interrupt_scope.get("tools") or ())
        delegate = [*delegate, *(sdk(Tool, name=name, params=interrupt_scope)
                                for name in PERSON_TOOL_NAMES if name in granted)]
    if download_scope:
        from harness.agents.download_tool import DOWNLOAD_TOOL

        delegate = [*delegate, sdk(Tool, name=DOWNLOAD_TOOL, params=download_scope)]

    # The terminal tool's params: the confined-shell env for this role's mode and, for an
    # app-scoped Attacker call with a kept sealed target open (the run's engine set its id with
    # TARGETS), the sealed-terminal routing, so its live terminal runs on the supervisor side
    # joined to the sealed target. Without a sealed target an app-scoped terminal stays the local
    # confined shell with no address to reach: fail-closed (code-reading), never uncontained.
    def _terminal_params() -> dict:
        mode = terminal_net.mode_for(role.value)
        params: dict = {"env": {**{k: "" for k in blank_env},
                                **terminal_env(writable, scratch, mode)},
                        # Never tmux, which the SDK picks where it is installed: its pane runs
                        # /bin/bash, not this shell.
                        "shell_path": str(CONFINED_SHELL), "terminal_type": "subprocess"}
        if mode == terminal_net.APP:
            from harness.specialists import browser

            sid, sock = terminal_net.sealed_id(), browser.broker_socket()
            if sid and sock:
                params["sealed"] = {"socket": sock, "id": sid, "scratch": str(scratch)}
        return params

    if role is Role.HELPER:
        # A helper's tools follow the permissions of the agent that asked:
        # read only, or write in its own copy (a reviewer's snapshot copy, a
        # builder's own worktree). Never more than the asking role had.
        if permissions == "reader":
            tools = [editor, archive, *delegate, finish]
        else:
            tools = [
                sdk(Tool, name=TerminalTool.name, params=_terminal_params()),
                editor, archive, sdk(Tool, name=TaskTrackerTool.name), *delegate, finish]
    elif role in TOOL_LESS_ROLES:
        tools = [*delegate, finish]
    elif role is Role.VISUAL_INSPECTOR:
        # Closer views of its own tiles, cut from what was captured, and
        # nothing else: no browser, shell or files.
        from harness.agents.closer_view_tool import CLOSER_VIEW_TOOL

        # The web tools only when the run let it search (``research``).
        tools = ([sdk(Tool, name=CLOSER_VIEW_TOOL, params=views), *web_specs, finish]
                 if views else [*web_specs, finish])
    elif role in BROWSER_ROLES:
        from harness.agents.browser_tool import BROWSER_TOOL

        if not browser:
            raise ValueError(f"{role.value} needs a browser session to be configured")
        # What a continued call is told about its new session is not the tool's.
        tools = [sdk(Tool, name=BROWSER_TOOL, params={k: v for k, v in browser.items()
                                                      if k != CONTINUED_NOTE}),
                 *web_specs, finish]
    elif role in READ_ONLY_ROLES:
        # The file editor, on which the guard refuses every command but `view`,
        # and the archive reader, which changes nothing.
        # No terminal: reading a repository does not require running it, and a
        # shell is the capability that turns "look at this code" into anything
        # else. Web tools only through ``research`` (in ``delegate``).
        tools = [editor, archive, *delegate, finish]
    else:
        # Provider keys are kept out of os.environ (harness.runtime.credentials);
        # this blanks them at the tool boundary as well, so anything that re-adds
        # one (a future SDK, a wrapper, an operator's export not caught) still
        # does not reach the agent's shell. `env` is a documented,
        # client-controlled TerminalTool setting and is not part of the
        # LLM-facing action schema. It overrides rather than removes, so the
        # names survive with empty values, which is sufficient.
        tools = [
            # The shell is started through `confined_shell`, so it and every
            # command it runs may write only `writable` and the scratch dir;
            # an app-scoped Attacker call with a sealed target runs it on the
            # supervisor side, joined to that target (_terminal_params).
            sdk(Tool, name=TerminalTool.name, params=_terminal_params()),
            editor,
            archive,
            sdk(Tool, name=TaskTrackerTool.name),
            *delegate,
            finish,
        ]
    if caps is not None and "cad_modeling" in caps and TerminalTool.name in {t.name for t in tools}:
        # The CAD tools (harness.agents.cad_tools) for a custom agent with Build CAD models,
        # in a role that works in its own copy (a writer, a reviewer, a helper that is not a
        # reader). Each run is its own confined process; only a writer with Edit files may
        # export into its working copy. None when the CAD tools are not installed: Start
        # refuses such a step first (host_needs "cad").
        from harness.agents import cad_tools

        reviews = role in REVIEWER_ROLES or (role is Role.HELPER and permissions == "reviewer")
        tools = [*tools[:-1], *cad_tools.tool_specs(
            workspace=writable[0] if writable else scratch, scratch=scratch,
            can_write=edits and not reviews), tools[-1]]
    docs = set(caps or ()) & {"read_documents", "query_data", "make_charts"}
    doc_note = ""
    if caps is None:
        docs, doc_note = builtin_document_tools(role, delegation=delegation,
                                                permissions=permissions)
    if EDITOR_TOOL not in {t.name for t in tools}:
        doc_note = ""          # no Documents tools are placed in this role at all
    if docs and EDITOR_TOOL in {t.name for t in tools}:
        # The Documents tools (harness.agents.document_tools) for a custom agent with Read
        # documents, Query data or Make charts, and for a built-in profile whose tools list
        # them (builtin_document_tools: the Builder), in any role that reads its own copy (a
        # read-only role too: reading and querying change nothing). Each call is its own
        # confined process; only a role that writes its copy, with Edit files, may write a
        # chart into it.
        from harness.agents import document_tools

        reads = (role in REVIEWER_ROLES or role in READ_ONLY_ROLES
                 or (role is Role.HELPER and permissions in ("reader", "reviewer")))
        tools = [*tools[:-1], *document_tools.tool_specs(
            docs, workspace="", scratch=scratch, can_write=edits and bool(writable) and not reads,
            attached=attached), tools[-1]]
    if cad_review and (role in REVIEWER_ROLES or role in READ_ONLY_ROLES):
        # A CAD review step's 3D viewer over the submitted candidate's checked export
        # (harness.agents.cad_view_tool): view state and measurements only, for a reviewing
        # or read-only role, never one that writes the candidate. Kept below only for a
        # custom agent with Look at CAD models.
        from harness.agents.cad_view_tool import CAD_VIEW_TOOL

        tools = [*tools[:-1], sdk(Tool, name=CAD_VIEW_TOOL, params={"review": cad_review}),
                 tools[-1]]
    dev_names = (capability_mask(caps) if caps is not None
                 else builtin_dev_tools(role, delegation=delegation, permissions=permissions))
    if dev_names:
        # The developer tools (harness.agents.dev_tools) for a custom agent with Search code,
        # Read git history or Run tests, and for a built-in profile whose tools list them
        # (builtin_dev_tools): the reading ones where the role reads files, the test runner
        # only where it has a terminal (it runs the repository's code, confined as the
        # terminal's commands are).
        from harness.agents import dev_tools

        have = {t.name for t in tools}
        want = {n for n in dev_names & set(dev_tools.REGISTRY)
                if (TerminalTool.name in have if n == dev_tools.TEST_TOOL else EDITOR_TOOL in have)}
        if want:
            tools = [*tools[:-1], *dev_tools.tool_specs(
                want, writable=writable, scratch=scratch, command=str((dev or {}).get("command") or ""),
                secret=(dev or {}).get("secret")), tools[-1]]
    if role in DOCS_ONLY_ROLES:
        # The Documentation role reads and writes text: a task list and an
        # archive reader, which it does not use, would add about 1.8k tokens
        # to each of its requests. Its terminal lists an archive.
        tools = [t for t in tools if t.name not in (TaskTrackerTool.name, ARCHIVE_TOOL)]

    # A custom agent keeps only the tools its capabilities name, out of those its
    # role builds, with its answer and the delegate tool (given above only when the
    # run made its slot a lead). Narrowed here, so the plan routes' tool server, which
    # serves these same tools, is narrowed too. Never widened.
    if caps is not None:
        from harness.agents.board_tool import BOARD_TOOL
        from harness.agents.download_tool import DOWNLOAD_TOOL
        from harness.agents.person_tools import PERSON_TOOL_NAMES

        # Agent settings grant these independently of the old capability list.
        keep = capability_mask(caps) | {"FinishTool", DELEGATE_TOOL, BOARD_TOOL, DOWNLOAD_TOOL,
                                        *PERSON_TOOL_NAMES}
        tools = [t for t in tools if t.name in keep]

    # Only the harness's own tools reach an agent. The SDK registers task,
    # sub-agent and workflow tools in-process; one of those would run child
    # agents outside the path guard, the spans and the ledger. Delegation is
    # the harness's `delegate` tool (harness.delegation), never those.
    names = {t.name for t in tools}
    if not names <= ALLOWED_TOOLS:
        raise ValueError(f"{role.value} would hold tools the harness does not run: "
                         f"{sorted(names - ALLOWED_TOOLS)}")
    return sdk(
        Agent,
        llm=llm,
        tools=tools,
        # The role's instructions go through the SDK's agent context, which
        # renders them into the system message. The SDK has no
        # `system_prompt_suffix` field and ignores it without a word, so
        # passing them there would deliver no role's instructions (the trust
        # boundary, the structured-output rule, the reviewers' criteria) to
        # any model (tests/planning/test_role_prompts_reach_the_model.py).
        # A built-in profile told which of its listed tools this computer leaves out
        # (builtin_document_tools).
        agent_context=sdk(AgentContext,
                          system_message_suffix=(instructions if instructions is not None
                                                 else system_prompt(role))
                          + (f"\n\n{doc_note}" if doc_note else "")),
        # ThinkTool only for roles that act. A role in `TOOL_LESS_ROLES` has one
        # job (emit a single structured answer) and nothing to interleave a
        # thought between; `think` gives it a way to spend its turn without
        # producing one: a model can call `think`, log a correct analysis, and
        # then return empty messages until the SDK's stuck detector fires.
        #
        # Adaptive-thinking models make it redundant as well as harmful here:
        # they already reason before answering, so `think` is a second place to
        # put the same thing and a chance to put it in neither.
        #
        # Read-only roles and the visual inspector are held to the same rule:
        # they read and answer, and do not act either.
        include_default_tools=(
            [] if role in TOOL_LESS_ROLES or role in READ_ONLY_ROLES
            or role is Role.VISUAL_INSPECTOR else ["ThinkTool"]),
        condenser=_condenser_for(role, spec, delegation=delegation, permissions=permissions),
    )


# Chooses a role's conversation condenser (the SDK's default is none).
# Returns: RefuseCondensation for reviewers and the evaluator; ObservationMaskingCondenser
#   for a builder, or for any role with tools whose context behaviour is lean, keeping
#   window_for(model) times context_strategy.MASK_SCALE[behaviour] recent turns (at
#   least 1); None otherwise. The behaviour comes from the call's agent profile
#   (role_setup.profile_for_call) and the run's context strategy.
def _condenser_for(role: Role, spec: ModelSpec, *, delegation: str | None = None,
                   permissions: str | None = None):
    # An evaluator's score rests on the evidence it was shown, as a verdict
    # does: summarised away, the score would rest on a summary.
    if role in REVIEWER_ROLES or role is Role.EVALUATOR:
        return sdk(RefuseCondensation)
    from harness.runtime import context_strategy as cs
    from harness.runtime import role_setup

    profile = role_setup.profile_for_call(role, delegation=delegation, permissions=permissions)
    b = cs.behaviour(profile, cs.current().mode_of(profile), cs.task_complexity())
    if role is Role.BUILDER or (b == cs.LEAN and role not in TOOL_LESS_ROLES):
        return sdk(ObservationMaskingCondenser,
                   window=max(1, round(window_for(spec.model) * cs.MASK_SCALE[b])))
    return None


_FINISH_CONTRACT = (
    "The orchestrator reads only the arguments of the `finish` tool call, so "
    "as it stands this stage has no result and will fail.\n\n"
    "Call `finish` now, placing your answer in the schema fields."
)

RETRY_WITH_FINISH_TOOL = (
    "You answered in an ordinary message. That text is discarded -- "
    + _FINISH_CONTRACT + " Do not repeat it as prose."
)

# The other way a turn produces no result, and the commoner one: the model
# returns no content *and* no tool call. Telling it its prose was discarded
# would not describe what happened and would give it nothing to correct, so
# this nudge names the actual failure.
RETRY_AFTER_EMPTY_RESPONSE = (
    "Your last response was empty: no message and no tool call. "
    + _FINISH_CONTRACT
)


# Tells whether the most recent agent message event carried no text, so the nudge can
# name the right failure.
# Returns: True when that message's text is empty or whitespace; False when it has text,
#   when there is no agent message, or when the events cannot be read (the prose nudge).
def _last_reply_was_empty(conversation) -> bool:
    try:
        for event in reversed(list(conversation.state.events)):
            if type(event).__name__ != "MessageEvent":
                continue
            if getattr(event, "source", None) != "agent":
                continue
            message = getattr(event, "llm_message", None)
            parts = getattr(message, "content", None) or []
            text = "".join(getattr(p, "text", "") for p in parts)
            return not text.strip()
    except Exception:  # noqa: BLE001 - a nudge must never be what fails
        return False
    return False


# Concurrent in-flight conversations per credential variable (spec.api_key_env), the
# provider's key. Reviews fan out with `asyncio.gather` and no semaphore of their own,
# on top of whatever else is running. This caps in-flight calls per key, whatever stage
# they came from. It is deliberately not `builder_concurrency`: that bounds how many
# builders run (a cost and worktree question); this bounds how hard one provider is
# pushed. Empty here, so every key gets DEFAULT_PROVIDER_CONCURRENCY.
PROVIDER_CONCURRENCY: dict[str, int] = {}
DEFAULT_PROVIDER_CONCURRENCY = 6

# Keyed by (event loop, provider) because a semaphore belongs to the loop that
# awaits it, and the CLI runs one `asyncio.run` per invocation while the tests
# create a loop per test.
_provider_gates: dict[tuple[int, str], asyncio.Semaphore] = {}


# Returns the concurrency semaphore for this spec's credential variable on the running
# event loop, creating it with PROVIDER_CONCURRENCY's limit (default 6) on first use.
# Errors: RuntimeError through asyncio.get_running_loop outside a running loop.
def _provider_gate(spec: ModelSpec) -> asyncio.Semaphore:
    key = (id(asyncio.get_running_loop()), spec.api_key_env)
    gate = _provider_gates.get(key)
    if gate is None:
        limit = PROVIDER_CONCURRENCY.get(
            spec.api_key_env, DEFAULT_PROVIDER_CONCURRENCY
        )
        gate = _provider_gates[key] = asyncio.Semaphore(limit)
    return gate


# Tells whether the SDK's stuck detector stopped this conversation (run_role passes
# stuck_detection=True; the detector sets execution_status to STUCK).
# Returns: True when the status name ends in STUCK; False when the state has no status.
def stuck_detected(conversation) -> bool:
    try:
        status = conversation.state.execution_status
    except AttributeError:
        return False
    return getattr(status, "name", str(status)).upper().endswith("STUCK")


# Tells whether the SDK ended the loop itself: its budget ceiling, its iteration cap and
# its stuck detector all leave the conversation in ERROR or STUCK. A message sent after
# that resets it to RUNNING and takes a paid step before the budget is checked again, so
# run_role sends no nudge then.
# Returns: the status name when it ends in ERROR or STUCK, else "" (also with no status).
def stopped_by_the_sdk(conversation) -> str:
    try:
        status = conversation.state.execution_status
    except AttributeError:
        return ""
    name = getattr(status, "name", str(status)).upper()
    return name if name.endswith(("ERROR", "STUCK")) else ""


# Builds the finish tool a role's agent carries, without the agent, by the two public
# calls the SDK's registry makes for Tool(name="FinishTool", params={"response_schema":
# ...}). Its name, and so the events it parses, are those of the agent's own.
# Returns: the FinishTool bound to response_schema.
def finish_tool_for(response_schema: type[BaseModel]) -> FinishTool:
    return FinishTool.create()[0].set_response_schema(response_schema)


# Reads the answer the origin run's conversation for this call finished with, through the
# SDK's EventLog over a file store, which only reads: restoring the origin as a live
# conversation would write this run's workspace into it.
# Inputs: origin is the origin's conversation directory; own is this run's directory for
#   the call (its store / key hex).
# Returns: the last finish answer (parsed by _parse_events), or None when origin is not a
#   directory, own already exists, the store cannot be read or holds no answer.
# Errors: through shutil.copytree in _adopt.
# Side effects: with an answer, copies the conversation to own (_adopt).
def _replay[T: BaseModel](finish_tool, origin: Path, own: Path) -> T | None:
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.io import LocalFileStore

    if not origin.is_dir() or own.exists():
        return None
    try:
        with _readable(origin) as view:
            answer: T | None = _parse_events(finish_tool, EventLog(LocalFileStore(str(view))))
    except Exception:  # noqa: BLE001 - an unreadable store replays nothing
        return None
    if answer is not None:
        _adopt(origin, own)
    return answer


# Context manager yielding origin unchanged, after importing every module that defines a
# Haskap tool's action (browser, closer view, archive, run records, project context,
# delegate, web, CAD, documents, developer tools) so the SDK can deserialize events that name those kinds. The confined
# terminal and file editor record the SDK's own action kinds, so their modules (which
# replace the SDK's tools in its registry when imported) are not imported here.
@contextlib.contextmanager
def _readable(origin: Path):
    # Tools a recorded conversation may have offered that this call does not
    # (a builder's delegate tool, a reviewer's closer view), so it is still
    # read: an event names its tools by kind.
    import harness.agents.archive_tool
    import harness.agents.board_tool
    import harness.agents.browser_tool
    import harness.agents.cad_reference_tool
    import harness.agents.cad_tools
    import harness.agents.cad_view_tool
    import harness.agents.closer_view_tool
    import harness.agents.dev_tools
    import harness.agents.document_tools
    import harness.agents.person_tools
    import harness.context.project_context_tool
    import harness.context.records_tool
    import harness.delegation.tool
    import harness.research.tools  # noqa: F401

    yield origin


# Copies the origin's conversation directory to own and sets base_state.json's id to
# own's name (this call's conversation id) so the SDK restores it under that id.
# Errors: through shutil.copytree (own must not exist); a missing or unreadable state
#   file, or a name that is not a UUID, is left as copied.
# Side effects: writes own and its base_state.json.
def _adopt(origin: Path, own: Path) -> None:
    shutil.copytree(origin, own)
    state = own / "base_state.json"
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(state.read_text())
        conversation_id = str(uuid.UUID(own.name))
        if isinstance(data, dict) and data.get("id") != conversation_id:
            data["id"] = conversation_id
            state.write_text(json.dumps(data))


# Finds the key under which the run being resumed, or an earlier run of its lineage,
# recorded this call. First _origin_key_in(store); when store holds no conversation under
# that key, each older store (resume_lineage.older_stores, nearest first) is asked the
# same way, and the first that holds one wins.
# Inputs: store is the run being resumed's conversation store (None: no resume).
# Returns: the found key; else the key _origin_key_in gave for store.
# Side effects: for a key found in an older store, copies its notes to store's and records
#   the older store (resume_lineage.found_older), so resume_lineage.located reads it
#   there; _origin_key_in may record a by-place match.
def origin_key(store: Path | None, role: Role, model: str, schema: type, identity: str, *,
               instructions: str) -> uuid.UUID:
    got = _origin_key_in(store, role, model, schema, identity, instructions=instructions)
    if store is None or (Path(store) / got.hex).exists():
        return got
    from harness.agents import resume_lineage

    for older in resume_lineage.older_stores(store):
        if not older.is_dir():
            continue
        # By place only where resume_notes.Watch found the call this place
        # holds in that older run (a run being resumed that never got here).
        key = _origin_key_in(older, role, model, schema, identity, instructions=instructions)
        if (older / key.hex).is_dir():
            for w in resume_lineage.notes_for(older, key.hex):
                resume_lineage.note(store, key.hex, w)
            resume_lineage.found_older(Path(store), key.hex, older)
            return key
    return got


# Finds the key under which one store recorded this call.
# Returns: the current conversation_key when store is None or holds it; else a by-place
#   match already taken for it (resume_lineage.BY_PLACE); else, when position is true and
#   resume_lineage.POSITION names this store, role and model, the conversation at that
#   place if it exists, its answer fits schema and is settled; else the current key.
# Side effects: a new by-place match is noted (resume_lineage.note) and kept in BY_PLACE.
def _origin_key_in(store: Path | None, role: Role, model: str, schema: type, identity: str, *,
                   instructions: str, position: bool = True) -> uuid.UUID:
    key = conversation_key(role, model, schema, identity, instructions=instructions)
    if store is None or (Path(store) / key.hex).exists():
        return key
    from harness.agents import resume_lineage

    taken = resume_lineage.BY_PLACE.get((str(Path(store)), key.hex))
    if taken:
        return uuid.UUID(taken)
    # No text finds it, but it is the call the origin finished at this place
    # and every input this run has so far is the origin's (resume_notes):
    # the same call, whatever a brief now says.
    pos = resume_lineage.POSITION.get() if position else None
    if (pos and pos.get("store") == str(Path(store)) and pos.get("role") == role.value
            and pos.get("model") == model and (Path(store) / pos["hex"]).is_dir()
            # The same kind of call: its recorded answer is of this shape.
            and resume_lineage.answer_fits(Path(store) / pos["hex"], schema)
            # A settled result: an answer that could not complete is asked
            # again (resume_lineage.not_settled; resume_notes says why).
            and not resume_lineage.not_settled(Path(store) / pos["hex"], schema, by_place=True)):
        resume_lineage.note(store, pos["hex"], pos["why"])
        resume_lineage.BY_PLACE[(str(Path(store)), key.hex)] = pos["hex"]
        return uuid.UUID(pos["hex"])
    return key


# Tells, without copying anything, whether _replay would find a finished answer for this
# call in the origin's store (sdk_stages uses it to skip admitting a replayed call).
# Unlike run_role it does not apply resume_lineage.not_settled, so a call whose recorded
# answer is unsettled can read True here and still be asked again.
# Returns: True when the origin conversation (origin_key, located) is a directory, this
#   run's copy does not exist yet, and its events hold a parseable finish answer; False
#   otherwise, also when the store cannot be read.
def replay_available(*, role: Role, spec: ModelSpec, response_schema: type[BaseModel],
                     identity: str, config: PipelineConfig, replay_from: Path,
                     resume_dir: Path) -> bool:
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.io import LocalFileStore

    told = role_instructions(role, config)
    key = conversation_key(role, spec.model, response_schema, identity, instructions=told)
    found = origin_key(replay_from, role, spec.model, response_schema, identity,
                       instructions=told)
    from harness.agents import resume_lineage

    origin, own = resume_lineage.located(replay_from, found.hex), Path(resume_dir) / key.hex
    if not origin.is_dir() or own.exists():
        return False
    try:
        with _readable(origin) as view:
            return _parse_events(finish_tool_for(response_schema),
                                 EventLog(LocalFileStore(str(view)))) is not None
    except Exception:  # noqa: BLE001 - an unreadable store replays nothing
        return False


# Returns the model requests (SDK iterations) one call of role may make:
# request_bounds.for_role, lowered to request_limit.GRANT when that is set in this context.
def _steps_for(config, role) -> int:
    from harness.subscription import request_bounds, request_limit

    return request_limit.steps(request_bounds.for_role(config, role))


# The key of a browser role's ``browser`` settings holding what it is told
# when its call goes on from a pause: its session is a new one
# (harness.specialists.runners.continued_note). Never passed to the tool.
CONTINUED_NOTE = "continued_note"

# What a call that goes on from its origin's conversation is told instead of
# its task again: the task, every tool call it made and each one's result
# are already above it.
CONTINUED = ("This run stopped before this call finished and has now resumed. Your working directory is "
             "now {workspace}; it holds your work so far. Every tool call above completed and its "
             "result is shown: do not run any of them again. Continue the task from where you "
             "stopped.")


# Tells whether the origin's conversation for this call can be gone on with. A tool call
# with no result (a run cut off while it ran) would be executed again by the SDK on the
# next step, whatever it had done, so such a conversation is never gone on with.
# Returns: True when origin is a readable directory with events, no finish answer, and
#   no action without an observation (ConversationState.get_unmatched_actions).
def _continuable(finish_tool, origin: Path) -> bool:
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.conversation.state import ConversationState
    from openhands.sdk.io import LocalFileStore

    if not origin.is_dir():
        return False
    try:
        with _readable(origin) as view:
            events = list(EventLog(LocalFileStore(str(view))))
    except Exception:  # noqa: BLE001 - an unreadable store continues nothing
        return False
    return (bool(events) and _parse_events(finish_tool, events) is None
            and not ConversationState.get_unmatched_actions(events))


# Lists the tool calls the origin's conversation made and never got a result for.
# Returns: continuity.unmatched_actions dicts; [] when origin is not a directory or
#   cannot be read.
def _interrupted_in(origin: Path) -> list[dict]:
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.io import LocalFileStore

    from harness.context.continuity import unmatched_actions

    if not origin.is_dir():
        return []
    try:
        with _readable(origin) as view:
            return unmatched_actions(list(EventLog(LocalFileStore(str(view)))))
    except Exception:  # noqa: BLE001 - an unreadable store names nothing
        return []


# Tells, from outside the call, whether the run being resumed left this call's SDK
# conversation (an API route, or a subscription the proxy forwards such as a Kimi Code
# membership key) unfinished and continuable (_continuable).
# Inputs: agent names whose call it is, for role_instructions.
# Returns: False without replay_from; else _continuable on the conversation origin_key
#   finds.
def continuable(*, role: Role, spec: ModelSpec, response_schema: type[BaseModel],
                identity: str, config: PipelineConfig, replay_from: Path | None,
                agent: str | None = None) -> bool:
    if replay_from is None:
        return False
    key = origin_key(replay_from, role, spec.model, response_schema, identity,
                     instructions=role_instructions(role, config, agent))
    from harness.agents import resume_lineage

    return _continuable(finish_tool_for(response_schema), resume_lineage.located(replay_from, key.hex))


# Copies the origin's continuable conversation into this run's store so the call restores
# it and goes on.
# Returns: True when copied; False when own exists or the origin is not continuable.
# Errors: through _adopt.
# Side effects: writes own; clears the copy's base_state.json stats (the usage was
#   counted in the run that spent it).
def _continue(finish_tool, origin: Path, own: Path) -> bool:
    if own.exists() or not _continuable(finish_tool, origin):
        return False
    _adopt(origin, own)
    state = own / "base_state.json"
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(state.read_text())
        if isinstance(data, dict) and "stats" in data:
            data["stats"] = {"usage_to_metrics": {}}
            state.write_text(json.dumps(data))
    return True


# Reads the last finish answer in events.
# Returns: the parsed answer; for one that fails the schema's validation, the lenient
#   reading of _recorded_finish (or None); None when there is no finish call or its
#   arguments are malformed JSON or otherwise invalid (ValueError).
def _parse_events[T: BaseModel](finish_tool, events) -> T | None:
    try:
        return cast(T | None, finish_tool.parse_last_response(events))
    except ValidationError:
        # Read again as a recorded answer is (nulls the schema does not
        # allow dropped): still every required field, or no answer.
        return cast(T | None, _recorded_finish(finish_tool, events))
    except (json.JSONDecodeError, ValueError):
        return None


# Reads the last finish call's arguments as a recorded answer is read
# (resume_lineage.recorded_answer: nulls the schema does not allow dropped, every
# required field present), keeping only the schema's fields and aliases.
# Returns: the answer, or None when the tool has no pydantic schema, there is no finish
#   call, its arguments are not JSON, or they do not make an answer.
def _recorded_finish(finish_tool, events) -> BaseModel | None:
    from openhands.sdk.event import ActionEvent

    from harness.agents import resume_lineage

    schema = getattr(finish_tool, "response_schema", None)
    if not isinstance(schema, type) or not issubclass(schema, BaseModel):
        return None
    event = next((e for e in reversed(list(events)) if isinstance(e, ActionEvent)
                  and e.tool_name == finish_tool.name and e.action is not None), None)
    if event is None:
        return None
    try:
        arguments = json.loads(event.tool_call.arguments)
    except (ValueError, TypeError, AttributeError):
        return None
    fields = {n for n in schema.model_fields} | {f.alias for f in schema.model_fields.values()
                                                  if f.alias}
    return resume_lineage.recorded_answer(
        schema, {k: v for k, v in arguments.items() if k in fields})


# Reads the typed result out of a conversation's last finish call (_parse_events).
# Returns: the answer, or None. None covers both a model that never called finish and a
#   finish call whose arguments could not be read; callers cannot tell them apart.
def _parse_finish[T: BaseModel](finish_tool, conversation) -> T | None:
    # parse_last_response calls json.loads on the tool-call arguments without
    # guarding it, so a model that emits malformed JSON raises instead of
    # returning None. `_parse_events` converts it to the None every caller
    # already handles: an unparseable response is no response, and no caller
    # treats None as success.
    return _parse_events(finish_tool, conversation.state.events)


# Runs a caller's check of an answer: followup(answer, call) when followup.reads_call is
# true (the check reads which tools the call held, harness.decide.research_acceptance),
# else followup(answer).
# Returns: followup's result: the words to send back to the agent, or a falsy value when
#   the answer is accepted.
def ask_followup(followup: Callable[..., str | None], answer: Any, call: Any) -> str | None:
    if getattr(followup, "reads_call", False):
        return followup(answer, call)
    return followup(answer)


# Returns the person tools this call's frozen Interrupts setting grants, scoped to its
# exact team slot and conversation. No row, or Silent, grants none.
def _interrupt_scope(role: Role, config: PipelineConfig, resume_dir: Path | None,
                     key: uuid.UUID) -> dict | None:
    if resume_dir is None:
        return None
    from harness.agents import chain as chain_mod
    from harness.agents.person_tools import (
        APPROVAL_TOOL,
        ASK_TOOL,
        NOTIFY_TOOL,
    )
    from harness.catalog import agent_settings
    from harness.workflow import composed

    current = chain_mod.CURRENT_AGENT.get() or role.value
    rows = getattr(config, "effective_agent_settings", {})
    slot = current if current in rows else composed.slot_id(current)
    level = str((rows.get(slot) or {}).get("interrupts") or agent_settings.SILENT)
    grants = []
    if agent_settings.interrupts_allow(level, agent_settings.NOTIFY):
        grants.append(NOTIFY_TOOL)
    if agent_settings.interrupts_allow(level, agent_settings.ASK):
        grants.append(ASK_TOOL)
    if agent_settings.interrupts_allow(level, agent_settings.APPROVAL):
        grants.append(APPROVAL_TOOL)
    if not grants:
        return None
    return {"run_dir": str(Path(resume_dir).parent), "conversation_id": key.hex,
            "slot": slot, "agent": slot, "tools": tuple(grants)}


# Runs one role call as an SDK conversation (an API route, or a subscription the egress
# proxy forwards) and returns its typed result. Order of enforcement:
# 1. Containment: reviewers, read-only roles and reader or reviewer helpers have their
#    paths held to the workspace (sandbox_root); read-only roles and reader helpers are
#    view-only. Tool roles get a per-call scratch directory (run_python.call_scratch, by
#    conversation key) and write only there and in writable_for (a helper: its workspace,
#    unless a reader).
# 2. The agent is built (build_agent, build_llm) with the role's output allowance active.
# 3. Resume (replay_from and resume_dir both given): the origin conversation is found
#    (origin_key, resume_lineage.located). A settled finished answer is replayed (_replay:
#    copied into resume_dir, no request). With continue_origin, no images and a
#    continuable origin, the copy goes on with CONTINUED as its message; otherwise tool
#    calls the origin left without a result are named in the opening message.
# 4. With answered_only.ON and no replayed answer, NotAnswered is raised before anything
#    is sent. Before a fresh send, request_limit.before_send("new") pauses the run
#    (ScopePaused) outside the approved plan or at the request limit; the iteration bound
#    is the role's request bound lowered to what the run has left.
# 5. The opening message runs under the provider gate (_provider_gate, lent to delegated
#    helpers); then output_allowance.go_on continues an answer cut off at its limit. With
#    no finish answer and the SDK not stopped by budget, iteration cap or stuck detector,
#    one nudge is sent (empty-reply or prose wording), outside the provider gate. A
#    followup check that asks for more gets one more turn under the gate.
# Inputs: identity (default message) keys the conversation (conversation_key; the caller
#   puts image digests in it); images are PNG files sent with the opening message;
#   reply_stream receives the answer as it is produced when the route streams and the
#   client does not use the Responses API (whose SDK path passes on text deltas but never
#   tool-call arguments); it is told whether this attempt streams. on_event receives every
#   conversation event (how tool calls reach the trace). max_budget_usd sets the SDK's
#   per-run cost ceiling, checked between iterations. followup checks the answer (a
#   replayed one too unless followup.on_replay is false).
# Returns: (the answer or None, the conversation). For a replayed answer that followup
#   sends back, the new answer when there is one, else the replayed answer.
# Errors: RuntimeError when images are given and the agent's model client takes none
#   (vision_is_active false: build_llm's disable_vision for a connection that sends no
#   images or a model not recorded as reading them), or when the conversation cannot
#   hold a per-run cost ceiling; answered_only.NotAnswered;
#   ScopePaused through request_limit.before_send; asyncio.CancelledError when the task was
#   cancelled during arun(); OutputLimitReached through output_allowance.go_on; ValueError
#   through build_agent; provider and SDK errors through arun().
# Side effects: model requests through the proxy; grant ids to grant_sink; the
#   conversation to conversation_sink before anything is sent; True to replayed_sink for an
#   answer replayed without a new request; writes resume_dir/<key>; resume_lineage notes.
#   Once the conversation is set up, any exit closes the tools' executors, releases the
#   output allowance and removes temporary directories (a run's kept scratch stays); the
#   setup checks above raise before that cleanup is in place.
async def run_role[T: BaseModel](
    *,
    role: Role,
    spec: ModelSpec,
    message: str,
    response_schema: type[T],
    config: PipelineConfig,
    config_path: Path,
    workspace: Path | None = None,
    usage_id: str | None = None,
    max_budget_usd: float | None = None,
    hook_log: Path | None = None,
    run_id: str = "",
    builder_id: str | None = None,
    grant_sink: list[str] | None = None,
    conversation_sink: list[Conversation] | None = None,
    on_event: Callable[[Any], None] | None = None,
    resume_dir: Path | None = None,
    replay_from: Path | None = None,
    identity: str | None = None,
    replayed_sink: list[bool] | None = None,
    images: Sequence[Path] = (),
    browser: dict | None = None,
    views: dict | None = None,
    delegation: str | None = None,
    permissions: str | None = None,
    research: str | None = None,
    records: str | None = None,
    context: str | None = None,
    reply_stream: Any = None,
    continue_origin: bool = False,
    followup: Callable[[Any], str | None] | None = None,
    cad_review: dict | None = None,
) -> tuple[T | None, Conversation]:
    usage_id = usage_id or f"{role.value}"
    reads_only = role in READ_ONLY_ROLES or (role is Role.HELPER and permissions == "reader")
    # A reviewer's workspace is a sealed snapshot and a read-only role's is what it
    # may read: nothing above either is theirs. Builders work in a git worktree whose
    # parent directories are legitimately in play, so they are not held to it. A
    # helper is contained like the role whose permissions it has: a reader like a
    # read-only role, a reviewer's helper like a reviewer.
    sandbox_root = (
        workspace
        if workspace and (role in REVIEWER_ROLES or role in READ_ONLY_ROLES
                          or (role is Role.HELPER and permissions in ("reader", "reviewer")))
        else None
    )
    tmp: tempfile.TemporaryDirectory | None = None
    scratch: tempfile.TemporaryDirectory | None = None
    confined = None
    if role not in TOOL_LESS_ROLES:
        # The one place outside the workspace the role's tools may write,
        # its own per call so one role's leftovers never reach another: kept
        # with the run's environment, by the call's key, so a resume of the
        # call finds it (harness.runtime.run_python.call_scratch).
        from harness.runtime import run_python

        scratch = run_python.call_scratch(conversation_key(
            role, spec.model, response_schema, identity if identity is not None else message,
            instructions=role_instructions(role, config)).hex)
        confined = ((([] if reads_only or workspace is None else [workspace])
                     if role is Role.HELPER else
                     writable_for(role, workspace, Path(config.repo_path))),
                    Path(scratch.name))
    streaming = reply_stream is not None and streams_replies(spec)
    # What the call may write (harness.agents.output_allowance): its answers'
    # limit, and the allowance its grants are counted against.
    from harness.agents import output_allowance

    allowance = output_allowance.for_role(role, config)
    allowance_tok = output_allowance.ACTIVE.set(allowance)
    key = conversation_key(role, spec.model, response_schema,
                           identity if identity is not None else message,
                           instructions=role_instructions(role, config))
    board_scope = download_scope = None
    if resume_dir is not None:
        from harness.agents import chain as chain_mod
        from harness.runtime import download_scope as download_runtime
        from harness.workflow import composed

        rows = getattr(config, "effective_agent_settings", {})
        current = chain_mod.CURRENT_AGENT.get() or role.value
        slot = current if current in rows else composed.slot_id(current)
        if (rows.get(slot) or {}).get("communication") == "board":
            board_scope = {"run_dir": str(Path(resume_dir).parent), "slot": slot}
        download_scope = download_runtime.for_tool(config, slot, Path(resume_dir).parent,
                                                  assignment=message)
        if download_scope is not None:
            download_scope = download_runtime.parameters(download_scope)
    interrupt_scope = _interrupt_scope(role, config, resume_dir, key)
    try:
        agent = build_agent(
            role=role, spec=spec, response_schema=response_schema, usage_id=usage_id,
            sandbox_root=sandbox_root, blank_env=tool_blanked_env(config),
            grant_sink=grant_sink, builder_id=builder_id,
            confined=confined, browser=browser, views=views,
            delegation=delegation, permissions=permissions, research=research,
            stream=streaming, instructions=role_instructions(role, config), records=records,
            context=context, cad_review=cad_review, dev=dev_settings(config),
            board_scope=board_scope, interrupt_scope=interrupt_scope,
            download_scope=download_scope,
        )
    finally:
        output_allowance.ACTIVE.reset(allowance_tok)
    if reply_stream is not None:
        why = "" if streaming else "route"
        if streaming and agent.llm.uses_responses_api():
            # Without a token callback the SDK reads the answer whole.
            streaming, why = False, "responses_api"
        reply_stream.attempt(streaming, why)
    opening = message
    if images:
        if not agent.llm.vision_is_active():
            raise RuntimeError(f"{spec.model} is not recorded as accepting images, so the "
                               "screenshots would be dropped from the request; not sending it")
        opening = Message(role="user", content=[
            TextContent(text=message),
            *(ImageContent(image_urls=["data:image/png;base64,"
                                       + base64.b64encode(Path(p).read_bytes()).decode()])
              for p in images)])

    if workspace is None:
        # A call with no workspace (a tool-less role, typically) gets an empty
        # directory, not the repository, so there is nothing for it to read even
        # if it acquired a tool.
        tmp = tempfile.TemporaryDirectory(prefix="harness-norepo-")
        workspace = Path(tmp.name)
        if reads_only and sandbox_root is None:
            # A role that reads, called with no workspace: its file viewer is
            # held to that empty directory, never the whole machine.
            sandbox_root = workspace

    # What reads the answer back: the finish tool the agent is built with,
    # built again from the response schema by the SDK's public calls rather
    # than taken off the agent. A restored conversation's agent is not
    # initialized until the first send or run (the SDK does that lazily),
    # and replay must do neither, so reading `conversation.agent.tools_map`
    # there would raise. One parser for a fresh answer
    # and a replayed one, so a replay reads exactly what the call returned.
    finish_tool = finish_tool_for(response_schema)
    replayed: T | None = None
    interrupted: list[dict] = []
    person_note = ""
    if replay_from is not None and resume_dir is not None:
        # Where the origin recorded this call: its current key, or the key
        # it was recorded under, found by text or by place (`origin_key`).
        found = origin_key(replay_from, role, spec.model, response_schema,
                           identity if identity is not None else message,
                           instructions=role_instructions(role, config))
        from harness.agents import resume_lineage

        origin_conv = resume_lineage.located(replay_from, found.hex)
        # An answer that is not a settled result is asked again, as on a
        # subscription (plan_role.replayed_answer; resume_lineage.not_settled).
        replayed = (None if resume_lineage.not_settled(origin_conv, response_schema,
                                                       by_place=False)
                    else _replay(finish_tool, origin_conv, resume_dir / key.hex))
        if replayed is None:
            from harness.record import interruptions

            decided = interruptions.decision_for(replay_from.parent, origin_conv.name)
            if decided is not None:
                made, decision = decided["request"], decided["decision"]
                interruptions.apply_decision(
                    replay_from.parent, request_id=made["id"], decision_id=decision["decision_id"],
                    new_run_id=Path(resume_dir).parent.name)
                person_note = ("\n\nTHE PERSON ANSWERED YOUR INTERRUPTION. Your question was: "
                               + str(made.get("question") or "") + "\nTheir decision was: "
                               + str(decision.get("action") or "")
                               + (". Their answer was: " + str(decision.get("answer") or "")
                                  if decision.get("answer") else "") + "\nContinue from that decision.")
                continue_origin = True
        from harness.agents import answered_only

        if replayed is None and answered_only.ON.get():
            # Run only to be answered from the records (its connection cannot
            # be used now): no finished answer, so nothing is sent.
            raise answered_only.refuse("no finished answer is recorded for it")
        # Its workspace holds the origin's work (the caller adopted it): the
        # conversation goes on from its completed tool calls and their
        # results, none run again; what is repeated is the model request the
        # stop left unanswered.
        if replayed is None and continue_origin and not images and _continue(
                finish_tool, origin_conv, resume_dir / key.hex):
            opening = CONTINUED.format(workspace=workspace) + person_note + str(
                (browser or {}).get(CONTINUED_NOTE) or "")
        elif replayed is None:
            # Started over: a tool call the stop cut off may have taken effect
            # in the workspace; it is named, not repeated unchecked
            # (harness.context.continuity).
            interrupted = _interrupted_in(origin_conv)
            if interrupted:
                from harness.context.continuity import interrupted_note

                opening = (opening + interrupted_note(interrupted)) if isinstance(opening, str) \
                    else opening
            if isinstance(opening, str):
                opening += person_note
    from harness.agents import answered_only as _only_now

    if replayed is None and _only_now.ON.get():
        raise _only_now.refuse("no run to answer it from")
    from harness.subscription import request_limit

    grant = None
    if replayed is None:
        # About to be sent: within the resume's approved plan and the run's
        # request limit, or the run pauses here, before anything is sent; its
        # step bound is no more than the run has left.
        request_limit.before_send("new")
        grant = request_limit.GRANT.set(request_limit.grant_steps(_steps_for(config, role)))

    # Stops the loop after an answer cut off at its limit, or once the
    # call's output allowance is spent (output_allowance.go_on goes on).
    held: list = []
    watch = output_allowance.watcher(allowance, held, agent.llm) if allowance is not None else None
    conversation = Conversation(
        agent=agent,
        callbacks=[cb for cb in (on_event, watch) if cb is not None] or None,
        # The answer as it is produced, to the turn's draft.
        **({"token_callbacks": [reply_stream]} if streaming else {}),
        workspace=str(workspace),
        # Restores the copy `_replay` made, or starts a new conversation.
        **({"persistence_dir": str(resume_dir), "conversation_id": key}
           if resume_dir is not None else {}),
        # The role's request bound, lowered to what the run has left (GRANT is set).
        max_iteration_per_run=_steps_for(config, role),
        stuck_detection=True,
        hook_config=(
            pathguard_hooks(config_path, sandbox_root, hook_log,
                            read_only=reads_only, run_id=run_id, role=role.value)
            if role not in TOOL_LESS_ROLES
            else None
        ),
    )
    if grant is not None:
        request_limit.GRANT.reset(grant)
    held.append(conversation)

    # Continues an answer cut off at its output limit: the agent is told so and goes on
    # in smaller steps, a bounded number of times (output_allowance.go_on). Does nothing
    # for a call without an allowance.
    # Errors: OutputLimitReached (allowance spent, continuations or steps used up) and
    #   CancelledError through go_on.
    async def cut_off() -> None:
        await output_allowance.go_on(
            conversation, allowance, steps=_steps_for(config, role),
            finished=lambda: _parse_finish(finish_tool, conversation) is not None,
            cancelled=_raise_if_cancelled)

    if replay_from is not None and resume_dir is not None and interrupted:
        with contextlib.suppress(Exception):   # the record only
            conversation.haskap_ambiguous = interrupted
    # Handed over before anything can fail. `arun()` below raises on a
    # provider outage, and a caller holding no reference cannot account for
    # the turns that already completed.
    if conversation_sink is not None:
        conversation_sink.append(conversation)

    # The SDK's own hard cost ceiling for this one role. Evaluated between
    # agent iterations, so it bounds a runaway role rather than stopping it
    # exactly. sdk_stages passes the ceiling of the call's admitted hold.
    #
    # Assigned after construction rather than passed in: `LocalConversation`
    # accepts `max_budget_per_run`, but the `Conversation` factory neither
    # declares nor forwards it, so passing it raises TypeError on the first
    # real model call. The value is read lazily by `_budget_exceeded_detail`
    # on every iteration, so assigning it here is equivalent, and it leaves
    # the vendored tree unmodified.
    if max_budget_usd is not None:
        if not hasattr(conversation, "max_budget_per_run"):
            # RemoteConversation (sandbox: docker) has no such attribute.
            # Setting one would be a dead write and the per-role ceiling would
            # disappear silently, so refuse instead.
            raise RuntimeError(
                f"{type(conversation).__name__} does not support a per-role cost "
                f"ceiling; refusing to run {role.value} with an unenforced budget."
            )
        conversation.max_budget_per_run = max_budget_usd

    # A Documentation call's tools shape what they return themselves here:
    # no tool server stands between them and the model (doc_tools).
    from harness.specialists import doc_tools

    shaped = doc_tools.api_route(workspace)
    # While it may send, the call is one of the calls that share what the run has
    # left: a plan turn that starts meanwhile reserves no more than its share
    # (request_limit.reserve), so this call's next request still finds room.
    admitted = request_limit.admit()

    # A pausing person tool leaves a matched observation and sets the SDK's PAUSED state.
    # Turn its durable request into the run's control pause before any nudge or follow-up.
    async def run_conversation() -> None:
        await conversation.arun()
        _raise_if_cancelled()
        if resume_dir is None:
            return
        from harness.record import interruptions

        mine = next((r for r in interruptions.pending(Path(resume_dir).parent)
                     if r.get("conversation_id") in (key.hex, str(conversation.state.id))), None)
        if mine is not None:
            raise interruptions.PersonPaused(mine, key.hex)

    try:
        if replayed is not None:
            # An answer on disk is this call, finished. Returning it without
            # sending the message is the whole point: sending it again would
            # append a second task to a conversation that already completed
            # one, and pay for the loop twice.
            more = (ask_followup(followup, replayed, conversation) if followup is not None
                    and getattr(followup, "on_replay", True) else None)
            if not more:
                if replayed_sink is not None:
                    replayed_sink.append(True)
                return replayed, conversation
            from harness.agents import answered_only as _only

            if _only.ON.get():
                raise _only.refuse("it would go on in its conversation")
            request_limit.before_send("continue")
            # Taken up, and what the caller checks of it is not met: the
            # finished conversation (restored from this run's copy of it) goes
            # on with the caller's words, once, as it would have then.
            from harness.agents import resume_lineage
            from harness.delegation.gates import holding

            resume_lineage.note(replay_from, found.hex, resume_lineage.continued(followup))

            async with holding(_provider_gate(spec)):
                conversation.send_message(more)
                await run_conversation()
                _raise_if_cancelled()
                await cut_off()
            again: T | None = _parse_finish(finish_tool, conversation)
            return (again if again is not None else replayed), conversation
        # Held while the opening message runs, and lent to the call's delegated
        # helpers while it waits for them (harness.delegation.gates). The gate is
        # released before the nudge below, which runs without it.
        from harness.delegation.gates import holding

        async with holding(_provider_gate(spec)):
            conversation.send_message(opening)
            await run_conversation()
            _raise_if_cancelled()
            await cut_off()
        result: T | None = _parse_finish(finish_tool, conversation)

        # A model that answered in prose has not failed the task: it answered
        # into a channel nobody reads. Ask once, explicitly, before giving up.
        #
        # Nothing in the stack obliges the call: `select_responses_options`
        # hardcodes `tool_choice: "auto"`, and the chat path sets it not at all,
        # so on both paths calling `finish` is the model's choice, and a model
        # can decline it for the tool-less roles, where `finish` is the only
        # tool on offer and the request reads like an ordinary question. One
        # nudge recovers the work already paid for; a second would just be
        # burning tokens on a model that cannot follow the protocol.
        if result is None and not stopped_by_the_sdk(conversation):
            conversation.send_message(
                RETRY_AFTER_EMPTY_RESPONSE if _last_reply_was_empty(conversation)
                else RETRY_WITH_FINISH_TOOL
            )
            await run_conversation()
            _raise_if_cancelled()
            await cut_off()
            result = _parse_finish(finish_tool, conversation)

        # ``followup``: what the caller checks of the answer before it accepts
        # it (a delegated workflow's requirement, harness.workflow.blueprint_run).
        # Its words go on in the same conversation, once: the agent keeps what
        # it did and its tools; a new answer replaces the first.
        more = (ask_followup(followup, result, conversation)
                if result is not None and followup is not None else None)
        if more:
            async with holding(_provider_gate(spec)):
                conversation.send_message(more)
                await run_conversation()
                _raise_if_cancelled()
                await cut_off()
            again: T | None = _parse_finish(finish_tool, conversation)
            result = again if again is not None else result

        return result, conversation
    finally:
        # The role is over: its terminal shell and file-editor worker go with
        # it, instead of living until the run ends. Only the tools are closed;
        # the conversation's statistics stay readable for the caller.
        _close_tools(conversation)
        request_limit.leave(admitted)
        output_allowance.release(allowance)
        doc_tools.api_route_end(shaped)
        if tmp is not None:
            tmp.cleanup()
        if scratch is not None:
            scratch.cleanup()


# Closes the executors of the conversation's tools (shell, file-editor worker) so they do
# not live until the run ends; the conversation's statistics stay readable. An agent that
# was never initialised, and any close error, are ignored.
def _close_tools(conversation) -> None:
    try:
        tools = getattr(conversation.agent, "tools_map", {}) or {}
    except Exception:  # noqa: BLE001 - an agent never initialised has no tools
        return
    for tool in tools.values():
        executor = getattr(tool, "executor", None)
        if executor is not None:
            with contextlib.suppress(Exception):
                executor.close()


# Re-raises a cancellation the SDK's arun() swallowed. arun() catches CancelledError and
# returns normally (the conversation goes to PAUSED), and calls neither raise nor
# uncancel(), so the request is still counted on the task. Without this, Ctrl+C or a
# role's asyncio.timeout would end arun() without a finish answer, and run_role would
# send the nudge: a new loop with new requests instead of stopping.
# Errors: asyncio.CancelledError when the current task has a pending cancellation.
def _raise_if_cancelled() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


# Stable across processes, unlike `uuid.uuid4`, and stable across harness
# versions, unlike anything derived from object identity. Its name is fixed:
# every recorded conversation id was derived in it.
CONVERSATION_NAMESPACE_NAME = "hexera/conversation"
_CONVERSATION_NS = uuid.uuid5(uuid.NAMESPACE_URL, CONVERSATION_NAMESPACE_NAME)


# A call identity known by its sha256 alone, for a record that keeps the digest of a long
# prompt (a review's whole diff) and not the prompt. Its text is "sha256:<digest>";
# conversation_key hashes nothing and uses the digest as given.
class IdentityDigest(str):
    sha256: str

    # Builds the identity from a hex sha256 digest.
    def __new__(cls, sha256: str):
        obj = super().__new__(cls, f"sha256:{sha256}")
        obj.sha256 = sha256
        return obj


# Computes the id this exact call's conversation has, every time it is made: a uuid5 in
# _CONVERSATION_NS over the role, the answering model, the schema's class name, the
# identity's sha256 (an IdentityDigest's own digest) and the instructions' sha256.
# Inputs: identity is the call's prompt with run-specific strings (worktree paths, branch
#   names, test durations) replaced, plus inputs the prompt does not show (a builder's
#   base commit), supplied by the stage (sdk_stages.make_stages); instructions is the
#   system prompt from role_instructions.
# Returns: the UUID. Two calls share it only when they are the same call, so a resume can
#   restore work but never substitute one call's answer for another's. No run id is in it:
#   each run has its own store, and ids meet only where a resume looks one up. Not keyed on
#   usage_id: it defaults to the bare role name, is reused across rounds and stays the same
#   when a reviewer's model is substituted. A conversation recorded under another key
#   matches nothing, and the call is made again.
def conversation_key(
    role: Role, model: str, schema: type, identity: str, *, instructions: str
) -> uuid.UUID:
    digest = (identity.sha256 if isinstance(identity, IdentityDigest)
              else hashlib.sha256(identity.encode("utf-8")).hexdigest())
    told = hashlib.sha256(instructions.encode("utf-8")).hexdigest()
    return uuid.uuid5(
        _CONVERSATION_NS,
        f"{role.value}|{model}|{schema.__name__}|{digest}|instructions:{told}")


# Tells whether the agent making this call gets the role's variant instructions.
# config.variant_instructions is keyed by engine role, so with per-agent chains the
# agent's own profile decides (in a team where Builder A leads and Builder B does not,
# or a custom agent fills the role). The agent is agent, else the active chain entry's
# agent, else chain.agent_for's.
# Returns: True with no chains in the run's policy, or when the agent has no chain;
#   otherwise whether its profile (agent_profiles.BY_ID) runs as another one: a lead
#   variant or a custom agent (variant_of set). False when unknown.
def _gets_addition(role: Role, agent: str | None) -> bool:
    from harness.agents import chain as chain_mod
    from harness.runtime.agent_profiles import BY_ID
    from harness.subscription.policy import current

    chains = current().chains
    if not chains:
        return True
    act = chain_mod.active()
    who = (agent or (act.agent_id if act is not None else None)
           or chain_mod.agent_for(chains, role.value))
    c = chains.get(who or "")
    if c is None:
        return True
    d = BY_ID.get(c.profile)
    return bool(d is not None and (d.lead or d.variant_of))


# Returns the system prompt a role's agent is built with under config: what build_agent
# gives the SDK and what conversation_key hashes. It is system_prompt(role) with the
# run's variant addition for the role (config.variant_instructions; a custom agent's
# instructions already in their fixed frame), kept only when _gets_addition says so, so
# a lead's or a custom agent's call is another call than the plain role's; then the
# purpose a custom workflow gives the role's stage (config.stage_purposes, in its own
# frame), whoever fills it. Neither changes the agent's tools or permissions: those are
# built from its profile in code (build_agent).
# Inputs: agent names the agent when the caller is not inside its call.
def role_instructions(role: Role, config: PipelineConfig, agent: str | None = None) -> str:
    addition = config.variant_instructions.get(role.value, "")
    if addition and not _gets_addition(role, agent):
        addition = ""
    purpose = (getattr(config, "stage_purposes", None) or {}).get(role.value, "")
    addition = "\n\n".join(x.strip() for x in (addition, purpose) if x and x.strip())
    return system_prompt(role, addition=addition)


# Lists every (role, model, key variable) a run of this configuration may call: each
# role's model, each builder's, and for the security and architecture reviewer pools
# every model in each entry's same-family chain (ModelSpec.chain: the model, then its
# fallbacks, which substitution may try; harness.review.blind).
# Returns: the list; a pool entry is skipped when every builder is in its model family
#   (selection never chooses it).
def key_uses(config: PipelineConfig) -> list[tuple[str, str, str]]:
    from harness.review.families import model_family

    uses = [(role.value, spec.model, spec.api_key_env) for role, spec in config.roles.items()]
    uses += [(Role.BUILDER.value, b.llm.model, b.llm.api_key_env) for b in config.builders]
    families = {model_family(b.llm.model) for b in config.builders}
    for role, pool in ((Role.SECURITY_REVIEWER, config.security_reviewers),
                       (Role.ARCHITECTURE_REVIEWER, config.architecture_reviewers)):
        for spec in pool:
            if families and families == {model_family(spec.model)}:
                continue
            uses += [(role.value, m, spec.api_key_env) for m in spec.chain()]
    return uses


# Tells whether a credential name belongs to a subscription route the plan path runs with
# no proxied protocol (the GLM Coding Plan's key): the run's broker reads it, outside the
# run's sandbox, and the run itself is never given it.
def broker_held(env: str) -> bool:
    from harness import providers

    a = providers.by_env(env)
    return a is not None and a.route == providers.SUBSCRIPTION and not a.protocols


# Lists the key variables a run may be given.
# Inputs: billing is the run's harness.subscription.policy.RunBilling, or None.
# Returns: with chains, chain_keys(billing). Otherwise every configured spec's key except
#   broker-held ones, sorted; with billing.kimi_via == "signin" the Kimi Code membership
#   key is also left out unless a model outside kimi-code/ uses the same variable.
def required_key_names(config: PipelineConfig, billing=None) -> list[str]:
    from harness import providers

    if getattr(billing, "chains", None):
        return chain_keys(billing)
    # A subscription route the plan path runs (the GLM Coding Plan) keeps its key
    # with the broker, outside every run's sandbox: a run is never given it.
    every = sorted({spec.api_key_env for spec in config.all_specs()
                    if not broker_held(spec.api_key_env)})
    if getattr(billing, "kimi_via", "") == "signin":
        code = providers.adapter("kimi-code")
        every = [e for e in every if code is None or e != code.env
                 or any(not m.startswith("kimi-code/") for _, m, env in key_uses(config)
                        if env == e)]
    return every


# Lists the key variables of a run's chains, primaries and backups alike: each entry's
# adapter key on an API route, and on a subscription the proxy forwards (Kimi Code's
# membership key) unless the run reaches Kimi Code by its sign-in (kimi_via "signin").
# Plan-runtime subscriptions without a proxied protocol add none.
# Returns: the names, sorted.
def chain_keys(billing) -> list[str]:
    from harness import providers

    names = set()
    for c in billing.chains.values():
        for e in c.entries:
            a = providers.adapter(e.route)
            if a is None or not a.env:
                continue
            # A subscription the egress proxy forwards (Kimi Code's membership
            # key) needs its key too, unless the run reaches it by its sign-in.
            if a.route == providers.API or (a.protocols and not (
                    a.id == "kimi-code" and getattr(billing, "kimi_via", "") == "signin")):
                names.add(a.env)
    return sorted(names)


# Lists the keys a run on chains cannot start without: for an agent whose entries are all
# on API routes with a key variable, its primary's key when no entry's key is held. An
# agent with any other entry (a subscription) is skipped, and a backup whose key is
# missing is only unavailable, never a refusal to start.
# Inputs: held(name) tells whether a key is present.
# Returns: the names, sorted.
def _chain_keys_missing(billing, held) -> list[str]:
    from harness import providers

    out = set()
    for c in billing.chains.values():
        adapters = [providers.adapter(e.route) for e in c.entries]
        if any(a is None or a.route != providers.API or not a.env for a in adapters):
            continue
        if not any(held(a.env) for a in adapters):
            out.add(adapters[0].env)
    return sorted(out)


# Lists the key variables a run cannot start without that are not held: the proxy's keys
# when the proxy runs, else credentials.secret_for (the same store api_key_for reads).
# Returns: with chains, _chain_keys_missing; otherwise the required_key_names entries
#   that are not held. [] when nothing is missing.
def env_is_ready(config: PipelineConfig, billing=None) -> list[str]:
    from harness.runtime.credentials import secret_for

    missing: list[str] = []
    if getattr(billing, "chains", None):
        proxy = _PROXY.get()
        return _chain_keys_missing(
            billing, lambda n: proxy.state.has_key(n) if proxy is not None else bool(secret_for(n)))
    for name in required_key_names(config, billing):
        # Same store as credentials.api_key_for: a key moved out of os.environ is
        # still present, and preflight must not report it missing.
        proxy = _PROXY.get()
        held = proxy.state.has_key(name) if proxy is not None else bool(secret_for(name))
        if not held:
            missing.append(name)
    return missing

# Request parameters we set explicitly, mapped to their OpenAI-API names.
# `timeout` and `num_retries` are deliberately absent: litellm handles those
# client-side, so they never appear in a provider's supported-parameter list
# and checking them would raise false alarms.
_CHECKED_PARAMS = {
    "temperature": "temperature",
    "max_output_tokens": "max_tokens",
    "seed": "seed",
}


# Lists the request parameters set on the spec (temperature, max_output_tokens, seed)
# that litellm's provider tables say the model does not support, so preflight reports a
# silently dropped parameter before any tokens are spent. No network call.
# Returns: their OpenAI-API names, sorted; ["<could not resolve supported parameters>"]
#   when litellm cannot answer for spec.model.
def unsupported_params(spec: ModelSpec) -> list[str]:
    import litellm

    try:
        supported = set(litellm.get_supported_openai_params(model=spec.model) or [])
    except Exception:  # noqa: BLE001 - an unknown model is itself the finding
        return ["<could not resolve supported parameters>"]

    dropped = []
    for field, api_name in _CHECKED_PARAMS.items():
        value = getattr(spec, field, None)
        if value is None:
            continue
        if api_name not in supported:
            dropped.append(api_name)
    return sorted(dropped)


# Reads a conversation's usage from the SDK's combined metrics, which cover every LLM
# the conversation used (agent, condenser), not only the agent's.
# Returns: (cost_usd, tokens_in, tokens_out); zeros for None or unreadable metrics.
def usage_of(conversation) -> tuple[float, int, int]:
    if conversation is None:
        return 0.0, 0, 0
    try:
        metrics = conversation.conversation_stats.get_combined_metrics()
    except Exception:  # noqa: BLE001 - missing metrics must not fail a stage
        return 0.0, 0, 0
    usage = getattr(metrics, "accumulated_token_usage", None)
    return (
        float(getattr(metrics, "accumulated_cost", 0.0) or 0.0),
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
    )


# Reads a conversation's cache token counts from the SDK's combined metrics: why the
# input cost what it did, beside usage_of's totals.
# Returns: (cache_read_tokens, cache_write_tokens), both part of tokens_in; zeros for None
#   or unreadable metrics.
def cache_usage_of(conversation) -> tuple[int, int]:
    if conversation is None:
        return 0, 0
    try:
        metrics = conversation.conversation_stats.get_combined_metrics()
    except Exception:  # noqa: BLE001 - missing metrics must not fail a stage
        return 0, 0
    usage = getattr(metrics, "accumulated_token_usage", None)
    return (
        int(getattr(usage, "cache_read_tokens", 0) or 0),
        int(getattr(usage, "cache_write_tokens", 0) or 0),
    )
