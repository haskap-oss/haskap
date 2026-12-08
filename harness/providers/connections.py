# harness/providers/connections.py
# Purpose: Builds what the Model providers page and the profile pickers show of each connection, from local records only.
# Used by: harness.ui.server, harness.providers.check_command (``_models``).
# Built from ``accounts.routes`` and ``availability`` (local records only: no request,
# no quota), holding only what a person acts on: the main status (Available or
# Unavailable, with one short reason), whether the connection is made (a detail), its
# billing type, the masked key, its Use this connection switch, usage where it exists,
# and short disclosures that affect account use or billing. A route entry
# (``route_entry``) has: id, name, label, route ("api" or "subscription"), key,
# connected, usable, disconnected, can_disconnect, state, reason, limit (the recorded
# usage limit as ``accounts.limit_state`` reads it), status, status_reason, detail,
# switch, masked, models (each judged by ``availability.of`` with no
# role's needs; [] when not connected), last_used, lists_models, account, manage_url,
# warning and warning_label (``WARNINGS``), help, policy (``route_policy`` views);
# where they apply: key_options, quota and tier (subscriptions), usage_page,
# unused_keys, runtime, usage, extra_usage, local_count, usage_windows, signin, and
# registered_email (ChatGPT only).

from __future__ import annotations

from pathlib import Path

from harness import desktop_host, providers
from harness.providers import accounts, availability
from harness.runtime.language import shown
from harness.ui.words import N_, tr, tr_known, translator

# A connection's card asks about no role: a model on it is Available or
# Unavailable for what concerns the connection (connected, permitted, signed in,
# a key accepted, the runtime present, a known limit, the model offered), and
# says nothing of tool calls or images. Whether a model suits a particular
# agent is asked where an agent is chosen (the Agent profiles pickers, the
# setup tree, vision recovery), with that agent's needs and name.
NO_ROLE = ()

# What each route can charge, as one sentence every card shows after a bold
# **Warning:** (per token on an API; on a subscription, the provider's own way
# of charging past the plan: usage credits, bought credits, Extra
# Usage, a balance's automatic recharge). Nothing more is said on the card: each
# card ends with one Learn more link to its provider's Help section
# (``help_id``), where the detail lives, with docs/models/providers.md. Nothing here is
# a promise that a provider cannot charge, and nothing here is a gate: no
# acknowledgement is asked.
WARNINGS: dict[str, str] = {
    "openrouter": N_("Billed per token to your OpenRouter balance, within the API spending "
                     "limit you approve in Haskap."),
    "anthropic": N_("Billed per token to your Anthropic account."),
    "claude-code": N_("With usage credits on in your Claude account, Anthropic bills use past "
                      "the plan's limits to them, up to any monthly spend limit set."),
    "openai": N_("Billed per token to your OpenAI account."),
    "chatgpt": N_("Past the plan's limits, Codex can use credits bought for your ChatGPT "
                  "account or workspace."),
    "kimi": N_("Billed per token on the Kimi Open Platform."),
    "kimi-code": N_("If Extra Usage is on in your Kimi account, use past the membership limit "
                    "is charged to its Extra Usage balance, up to any monthly cap."),
    "glm": N_("Billed per token to your Z.ai balance."),
    "gemini": N_("Billed per token to the Google Cloud project the key belongs to; Google "
                 "Search grounding is billed per search past the free allowance."),
    "qwen": N_("Billed per token to your Alibaba Cloud account, in the key's region; once "
               "Singapore's free quota for new accounts is used up, billing goes on unless Free "
               "Quota Only is on."),
    "glm-coding": N_("Plan use draws only on plan credits, never your Z.ai balance; whether "
                     "automatic recharge tops that balance up from a card is not verified."),
    "copilot": N_("If paid usage past the plan is allowed for your account or organization, "
                  "GitHub bills premium requests or AI credits past the plan's allowance."),
}


# What a connection's Connect pop-up says before its sign-in or key field, for connections
# whose words the server gives (the page keeps its own for the others): "what" it is, and the
# "steps". Cost, billing past the limit, region and web search come from the entry itself.
# Each text is marked for translators (N_) and said in the person's language on the card
# (_connect).
CONNECT: dict[str, dict] = {
    "gemini": {
        "what": N_("A pay-per-use key for Google's Gemini models, from Google AI Studio. Every "
                   "request is billed to the key's Google Cloud project, within your spending "
                   "cap."),
        "steps": [N_("Open aistudio.google.com, then Get API key, then Create API key."),
                  N_("Turn on billing for its project (the paid tier), then paste the key "
                     "below."),
                  N_("Haskap checks it and reads its Gemini models.")]},
    "qwen": {
        "what": N_("A pay-per-use key from Alibaba Cloud Model Studio, for Qwen models. Every "
                   "request is billed to your Alibaba Cloud account, within your spending "
                   "cap."),
        "steps": [N_("Open Model Studio in the region you use (Singapore: "
                     "modelstudio.console.alibabacloud.com; China: bailian.console.aliyun.com), "
                     "then API Key, then Create."),
                  N_("Choose that region below and paste the key. A key works only in its "
                     "region."),
                  N_("Haskap checks it and reads its Qwen models and their prices.")]},
    # Z.ai's pay-per-use GLM API (providers.ZAI_API_REGIONS): where its Standard API Keys are
    # made (docs.z.ai/devpack/notice/api-key-management, docs.bigmodel.cn/cn/api/introduction,
    # read 2026-11-20), and the two things to know before pasting one.
    "glm": {
        "what": N_("A pay-per-use key from Z.ai, for GLM models. Every request is billed per "
                   "token to your Z.ai balance, within your spending cap."),
        "steps": [N_("Open API Keys where your account is (International: "
                     "z.ai/manage-apikey/apikey-list; China: "
                     "bigmodel.cn/usercenter/proj-mgmt/apikeys), then create a Standard API "
                     "Key."),
                  N_("Choose that region below and paste the key. A key works only in its "
                     "region."),
                  N_("Haskap saves it. Its models are the ones listed in Haskap.")],
        "notes": [N_("A GLM Coding Plan key is a different key: it is not taken here. Use it "
                     "on the GLM Coding Plan."),
                  N_("Z.ai has no model list to read, so Haskap pins its GLM models from Z.ai's "
                     "docs (read 2026-11-20) at the prices on Z.ai's pricing page.")]},
}


# Returns: route_id's CONNECT words in the person's language.
def _connect(route_id: str) -> dict:
    say = translator()
    return {k: [say(t) for t in v] if isinstance(v, list) else say(v)
            for k, v in CONNECT[route_id].items()}


# The Help section id about one provider connection (``#help/<id>``).
def help_id(route_id: str) -> str:
    return f"provider-{route_id}"


# Whether the account's plan tier changes which models it may use here: some model on
# this connection has a ``plan_min`` or ``plan_context`` in models.yaml.
def plan_matters(route_id: str) -> bool:
    from harness.catalog import enforcement

    return any(route_id in (info.get("plan_min") or {}) or route_id in (info.get("plan_context") or {})
               for info in map(enforcement.model_info, enforcement.known_models()))


# Subscriptions whose provider gives Haskap no documented way to read the plan, so the
# person's choice is the only thing that names it (the picker's section, the card),
# though no model's eligibility depends on it. ChatGPT (read 2026-11-19): Sign in with
# ChatGPT documents the ID token's ``https://api.openai.com/auth`` only as "A container
# for OpenAI-specific fields" holding ``per_user_salt`` (developers.openai.com/siwc/website),
# the access token's as "Opaque encrypted authentication metadata" to "Treat ... as
# opaque" (…/token-sharing-open-source/token-reference), no scope beyond identity and
# plan usage (…/sign-in), and no userinfo, account or usage read (the published
# ``claims_supported`` names no plan; apps are to link to ChatGPT Settings, Usage).
NAMED_BY_CHOICE = frozenset({"chatgpt"})


# Whether the card offers a plan choice: where the plan changes eligibility
# (``plan_matters``) or only the choice can name it (``NAMED_BY_CHOICE``).
def plan_choice_offered(route_id: str) -> bool:
    return route_id in NAMED_BY_CHOICE or plan_matters(route_id)


# A subscription whose provider offers no usage reading Haskap may make: the
# card says where the provider shows it, and offers no Refresh.
USAGE_PAGE_ONLY = {"chatgpt": ("ChatGPT's usage page", "https://chatgpt.com/settings/usage")}


# What a runtime-backed route needs on this computer, as one command (Linux), and the
# setup.sh component that is: the native Mac app says its own thing for the same
# component (harness.ui.platform_text.install_hint).
INSTALL = {"claude-code": "./setup.sh install claude-code", "glm-coding": "./setup.sh install claude-code",
           "chatgpt": "./setup.sh install codex", "kimi-code": "./setup.sh install kimi-code",
           "copilot": "./setup.sh install copilot"}
COMPONENT = {"claude-code": "claude-code", "glm-coding": "claude-code", "chatgpt": "codex",
             "kimi-code": "kimi-code", "copilot": "copilot"}

# What the Claude card's sign-in says in the native Mac app, in place of the Linux
# terminal command for Haskap's pinned Claude Code (which the Mac app does not have).
MAC_CLAUDE_SIGNIN = N_("In the Mac app, Claude connects through the official Claude Code "
                       "sign-in on this Mac: see Mac accounts above. Workflows on this card "
                       "need Haskap's native workflow runtime, which is not enabled yet.")


# MAC_CLAUDE_SIGNIN, or, when the launcher's startup check left native workflows off
# as NOT READY, the same sign-in sentence with that check's plain reason; in the person's
# language (the card's).
def mac_claude_signin() -> str:
    from harness.runtime import macos_sandbox

    startup = macos_sandbox.startup_refusal()
    if not startup:
        return tr_known(MAC_CLAUDE_SIGNIN)
    return tr("In the Mac app, Claude connects through the official Claude Code sign-in on "
              "this Mac: see Mac accounts above. Workflows on this card are not started: the "
              "Mac's native workflow sandbox is NOT READY. {startup}", startup=startup)


# The card's main status, Available or Unavailable (``availability.connection_status``,
# the same judgement every agent entry on the connection gets first).
def _status_text(r: accounts.Route) -> str:
    return availability.connection_status(r)["state"]


# The connection's own state as a secondary detail: Disconnected, Not connected,
# Connected (a key route) or Signed in, in the person's language (the page shows it as it is).
def _detail(r: accounts.Route) -> str:
    if r.disconnected:
        return tr("Disconnected")
    if not r.connected:
        return tr("Not connected")
    return tr("Connected") if r.adapter.env else tr("Signed in")


# Whether the runtime a route needs is installed on this computer; None for a route
# that needs none.
def _installed(route_id: str) -> bool | None:
    if route_id in ("claude-code", "glm-coding"):
        from harness.subscription import claude_code

        # On a Mac GLM runs the same verified official CLI (glm_macos).
        return claude_code.installed() is not None
    if route_id == "chatgpt":
        from harness.subscription import native_codex
        if native_codex.enabled():
            return native_codex.installed() is not None
        from harness.runtime import toolchains

        return toolchains.codex() is not None
    if route_id == "kimi-code":
        from harness.subscription import kimi_server

        return kimi_server.installed() is not None
    if route_id == "copilot":
        from harness.subscription import copilot_cli

        try:
            return copilot_cli.installed() is not None
        except copilot_cli.Unavailable:
            return False
    return None


# The CLI a subscription route runs on, and the installed version when local records
# tell it: the toolchain directory Haskap's setup pinned (config/toolchains.yaml), or
# the native Mac runtime's supported version. This is the integration's own version,
# apart from any model identifier the connection offers. Returns: {"tool", "version"}
# (version "" when the tool is there but its version cannot be told), or None for a
# route that runs on no CLI of its own.
def _cli(route_id: str) -> dict | None:
    try:
        if route_id in ("claude-code", "glm-coding"):
            from harness.subscription import claude_code

            return {"tool": "Claude Code CLI",
                    "version": str((claude_code.installed() or {}).get("version") or "")}
        if route_id == "chatgpt":
            from harness.subscription import native_codex

            found = None
            if native_codex.enabled():
                found = native_codex.installed()
            else:
                from harness.runtime import toolchains

                found = toolchains.codex()
            return {"tool": "Codex CLI", "version": str((found or {}).get("version") or "")}
        if route_id == "kimi-code":
            from harness.subscription import kimi_server

            return {"tool": "Kimi Code CLI",
                    "version": str((kimi_server.installed() or {}).get("version") or "")}
        if route_id == "copilot":
            from harness.subscription import copilot_cli

            return {"tool": "GitHub Copilot CLI",
                    "version": str((copilot_cli.installed() or {}).get("version") or "")}
    except Exception:  # noqa: BLE001 - a version nobody can tell is shown as unknown
        return None
    return None


# The route's catalogue models, each judged by ``availability.of`` with no role's
# needs (a turned-off connection says "Turned off." on its own card); [] when the
# route is not connected.
def _models(r: accounts.Route, rts: dict) -> list[dict]:
    from harness.catalog.enforcement import model_info

    if not r.connected:
        return []
    if r.adapter.id == "local":
        # The person's own server's models, as named in Settings (no record of them here):
        # usable whenever the connection is.
        return [{"id": providers.split(ref)[1], "ref": ref, "name": providers.split(ref)[1],
                 "available": r.usable, "state": "Available" if r.usable else "Unavailable",
                 "reason": "" if r.usable else (shown(r.reason) or tr("Unavailable."))}
                for ref in availability.route_models("local")]
    out = []
    for ref in availability.route_models(r.adapter.id):
        a = availability.of({"route": r.adapter.id, "model": ref}, NO_ROLE, rts=rts)
        # On its own card a connection that is turned off is said as that (the
        # card holds the switch); elsewhere the reason names where to turn it on.
        why = tr("Turned off.") if a["kind"] == "not_permitted" else shown(a["reason"])
        out.append({"id": providers.split(ref)[1], "ref": ref,
                    "name": model_info(ref).get("name") or providers.split(ref)[1],
                    "available": a["available"], "state": a["state"], "reason": why})
    return out


# Who is signed in, for the routes that sign in (email and subscription or plan, or
# Kimi's display name); never a token or an id. None when nobody is.
def _account(route_id: str) -> dict | None:
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        acc = claude_signin.account() or {}
        return {k: acc[k] for k in ("email", "subscription") if acc.get(k)} or None
    if route_id == "chatgpt":
        from harness.subscription import store

        pub = store.public("openai")
        return ({k: pub[k] for k in ("email", "plan") if pub.get(k)} or None) if pub["connected"] else None
    if route_id == "kimi-code":
        from harness.subscription import kimi_signin

        acc = kimi_signin.account() or {}
        name = acc.get("nickname")
        return {"name": name} if name else None
    if route_id == "copilot":
        # The GitHub login and the plan exactly as GitHub reports it (never a ladder's word).
        from harness.subscription import copilot_signin

        acc = copilot_signin.account() or {}
        out = {"name": acc["login"]} if acc.get("login") else {}
        if copilot_signin.plan_name(acc):
            out["plan"] = copilot_signin.plan_name(acc)
        return out or None
    return None


# ``(usage, extra_usage, extra_fields)`` where Haskap has them: for Claude Code the
# sign-in's ``extra_usage``, for Kimi Code ``kimi_usage``; counts are Haskap's own or
# the provider's, never remaining quota the provider documents no way to read.
def _usage(route_id: str, cwd: Path | None) -> tuple[dict | None, dict | None, dict]:
    if route_id == "glm-coding":
        # Haskap's own count is the card's ``usage_windows.local`` (the one
        # count, harness.providers.usage_windows); Z.ai's quota is read on Refresh.
        return None, None, {}
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        extra = (claude_signin.account() or {}).get("extra_usage")
        return None, (dict(extra) if isinstance(extra, dict) else None), {}
    if route_id == "kimi-code":
        k = kimi_usage(cwd)
        return k["usage"], k["extra_usage"], {"local_count": k["local_count"]}
    return None, None, {}


# Kimi Code's usage as last reported, the Extra Usage view (always not verified) and
# Haskap's own count, from local records: {"usage", "extra_usage", "local_count"};
# without how the usage was read (the server, its address, its version).
def kimi_usage(cwd: Path | None = None) -> dict:
    from harness.providers import kimi_usage as ku

    usage = {k: v for k, v in ku.usage_view().items()
             if k not in ("via", "server_version", "docs_url", "experimental", "stale_after_s")}
    from harness.providers import usage_windows

    return {"usage": usage, "extra_usage": ku.extra_usage_view(cwd),
            "local_count": usage_windows.local_count(ku.ROUTE)}


# The provider's own usage or key page for the route, or "".
def _manage_url(route_id: str) -> str:
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        return claude_signin.USAGE_URL
    if route_id == "chatgpt":
        from harness.subscription import openai_signin

        return openai_signin.USAGE_URL
    if route_id in ("glm", "glm-coding"):
        return "https://z.ai/manage-apikey/apikey-list"
    if route_id == "copilot":
        from harness.subscription import copilot_signin

        return copilot_signin.SETTINGS_URL
    return ""


# The sign-in flow a page drives for Claude and Kimi Code: its attempt (never a token
# or a code field for Claude when relaying is restricted: then the terminal command),
# and Kimi's device and console links. None for other routes.
def _signin(route_id: str) -> dict | None:
    if route_id == "claude-code":
        from harness.subscription import claude_signin

        att = {k: v for k, v in claude_signin.view().items() if k != "account"}
        out = {"attempt": att, "usage_url": claude_signin.USAGE_URL}
        if why := claude_signin.relay_refusal():
            # Claude Code's own sign-in, in a terminal on the execution
            # computer: the page shows the command, never a code field.
            out.update(relay=False, relay_reason=shown(why),
                       terminal=claude_signin.terminal_command(),
                       terminal_where=claude_signin.terminal_where())
        from harness.subscription import native_claude
        from harness.ui import platform_text
        if platform_text.native_mac() and not native_claude.enabled():
            # The terminal command names Haskap's own Claude Code home for a
            # pinned Linux build; the Mac app has neither. Its accounts section
            # reads the official CLI's own sign-in instead.
            out.update(relay=False, relay_reason=mac_claude_signin(), terminal="")
        return out
    if route_id == "kimi-code":
        from harness.providers import kimi_usage as ku
        from harness.subscription import kimi_signin

        att = kimi_signin.view()
        return {"attempt": att if att.get("status") == "pending" else None,
                "devices_url": kimi_signin.DEVICES_HELP,
                # The connected Kimi service's console (kimi.ai or kimi.com).
                "console_url": ku.settings_links()["console_url"] or kimi_signin.CONSOLE_URL}
    if route_id == "copilot":
        # GitHub's device flow, run by the GitHub Copilot CLI: its page and one-time code.
        from harness.subscription import copilot_signin

        att = copilot_signin.view()
        return {"attempt": att if att.get("status") == "pending" else None,
                "settings_url": copilot_signin.SETTINGS_URL}
    return None


# ``{"at", "model", "name"}`` of the last completed request on this connection
# (``last_used``), only while it is connected; None otherwise or when unreadable.
def _last_used(r: accounts.Route) -> dict | None:
    if not r.connected:
        return None
    from harness.catalog.enforcement import model_info
    from harness.providers import last_used

    try:
        rec = last_used.of(r.adapter.id)
    except Exception:  # noqa: BLE001 - a record that cannot be read says "not yet used"
        rec = None
    if rec is None:
        return None
    ref = rec["model"]
    return {**rec, "name": model_info(ref).get("name") or providers.split(ref)[1] or ref}


# Whether Refresh model list can read the account's own list here: the ChatGPT plan,
# Kimi Code with a sign-in, or an API key route with a check URL; never when not
# connected or restricted (Claude Code and Z.ai document none).
def _lists_models(r: accounts.Route) -> bool:
    if not r.connected or r.state == "restricted":
        return False
    if r.adapter.id == "chatgpt":
        return True
    if r.adapter.id == "kimi-code":
        from harness.subscription import kimi_signin

        return kimi_signin.account() is not None
    if r.adapter.id == "copilot":
        from harness.subscription import copilot_signin

        return copilot_signin.account() is not None
    return bool(r.adapter.check_url) and r.adapter.route == providers.API


# For an API key whose provider refused some of its models only (``api_limits``),
# with no reset time: what the card's Try again reads, over those models. None
# otherwise.
def _models_limit(r: accounts.Route) -> dict | None:
    standing = [st for st in (r.model_limits or {}).values() if st.get("unknown_reset")]
    if not standing:
        return None
    return {**{k: v for k, v in standing[0].items() if k != "reason"},
            "limited": any(s.get("limited") for s in standing),
            "can_retry": any(s.get("can_retry") for s in standing),
            "retry_granted": all(s.get("retry_granted") for s in standing),
            "cooldown_until": (max(s["cooldown_until"] for s in standing)
                               if all(s.get("cooldown_until") for s in standing) else None)}


# The fields a key form shows beside the key, only for the routes they apply
# to, each with one line saying what it is for. Not secret.
# (Each said in the person's language on the card: key_options.)
ID_FIELDS = {
    "organization": (N_("Organization ID (optional)"),
                     N_("Only if you belong to several OpenAI organizations or use a legacy "
                        "user key; usage is billed to it.")),
    "project": (N_("Project ID (optional)"),
                N_("Only for a legacy user key; a project key already belongs to its "
                   "project.")),
    "workspace": (N_("Workspace ID (optional)"),
                  N_("Only for a key not made inside one workspace; Anthropic then "
                     "requires it.")),
}
REGION_HELP = N_("Keys from the international and China platforms are separate; choose where "
                 "yours was made.")
CHINA_PRICES = N_("The China platform bills in CNY at its own prices; Haskap's spending limits "
                  "use the international USD prices, so they are approximate for this key.")


# What a key route's form asks besides the key, with what is saved now: regions (with
# the CNY pricing note for an API route) and the identifier fields.
# Returns: {"regions", "region", "region_help", "region_note", "ids"} as they apply,
#   or None when it asks nothing more.
def key_options(a, saved: dict) -> dict | None:
    from urllib.parse import urlsplit

    out: dict = {}
    if a.regions:
        region = saved.get("region") or a.regions[0].id
        out.update(regions=[{"id": g.id, "label": g.label,
                             "host": g.console or (urlsplit(g.base_url).hostname or "")}
                            for g in a.regions],
                   region=region, region_help=tr_known(REGION_HELP),
                   # Shown while a region other than the first is chosen.
                   region_note=tr_known(CHINA_PRICES) if a.route == providers.API else "")
    if a.id_fields:
        out["ids"] = [{"name": n, "label": tr_known(ID_FIELDS[n][0]),
                       "help": tr_known(ID_FIELDS[n][1]),
                       "value": saved.get(n, "")} for n in a.id_fields]
    return out or None


# Keys still saved for connections on ``card`` that Haskap no longer supports (none at
# present): kept, never used, each masked with a note and the way to delete it.
def unused_keys(card: str, cwd: Path | None = None) -> list[dict]:
    from harness.runtime import provider_keys

    out = []
    for a in providers.registry().values():
        if a.card != card or not a.unsupported or a.id not in provider_keys.PROVIDERS:
            continue
        masked = provider_keys.masked(a.id)
        if masked:
            out.append({"route": a.id, "name": a.name, "masked": masked,
                        "note": tr("A {name} key is still saved but not used: Haskap no "
                                   "longer supports the {name}. You can delete it here "
                                   "(this does not revoke it at the provider).", name=a.name),
                        "can_delete": True})
    return out


# One route's entry for the page, in the shape listed above. Reads local records only
# (the quota snapshot from its file); sends nothing.
def route_entry(r: accounts.Route, rts: dict, *, cwd: Path | None = None) -> dict:
    a = r.adapter
    out: dict = {
        "id": a.id, "name": a.name, "label": a.card_label, "route": a.route, "key": bool(a.env),
        "connected": r.connected, "usable": r.usable, "disconnected": r.disconnected,
        "can_disconnect": r.connected, "state": r.state, "reason": shown(r.reason),
        "status": _status_text(r), "switch": r.on,
        # The main status's one short reason ("Turned off.", "Not connected.")
        # and the connection's own state as a detail: a connection turned off
        # keeps its credentials (its switch turns it back on: nothing to
        # connect again).
        "status_reason": shown(availability.connection_status(r)["reason"]),
        "detail": _detail(r),
        "masked": "", "models": _models(r, rts), "account": _account(a.id) if r.connected else None,
        "manage_url": _manage_url(a.id),
        # What the route can charge (one sentence after **Warning:**) and the
        # provider's Help section, the card's one Learn more.
        "warning": tr_known(WARNINGS[a.id]) if a.id in WARNINGS else "",
        "warning_label": tr("Warning"), "help": help_id(a.id),
        **({"connect": _connect(a.id)} if a.id in CONNECT else {}),
        # The recorded usage limit as the one rule reads it (``accounts.limit_state``)
        # while one stands or one attempt is allowed; what the card offers (Try
        # again, or when it returns) is read from this and nothing else.
        "limit": r.limit or _models_limit(r),
        # When the connection last answered a real request Haskap made, or
        # None ("not yet used"): never a sign-in, a saved key or a model list.
        "last_used": _last_used(r),
        # Whether Refresh model list can read the account's own list here: a
        # documented, free listing (no inference), only when the person asks.
        "lists_models": _lists_models(r),
    }
    if a.env:
        from harness.runtime import provider_keys

        if a.id in provider_keys.PROVIDERS:
            out["masked"] = provider_keys.masked(a.id)
            opts = key_options(a, provider_keys.settings(a.id))
            if opts:
                out["key_options"] = opts
    if a.id == "local":
        # Its server's address and models as saved (never a key), for the card's form.
        from harness.providers import local_models

        setup = local_models.load()
        local = setup.view() if setup is not None else {"address": "", "models": []}
        if setup is not None:
            # The per-model advanced generation settings panel (the fields this runtime reads,
            # their ranges and effects, and each model's saved values): Settings → Models → Local.
            local["advanced"] = local_models.params_view()
        out["local"] = local
    # What the provider's rules keep Haskap from doing on this connection
    # (harness.providers.route_policy, docs/models/providers-policy.md): the whole
    # connection, or one way into it (a membership key sent by Haskap's own
    # client) or one step of it (a sign-in relayed through this page).
    from harness.providers import route_policy

    out["policy"] = [v for v in route_policy.views() if v["route"] == a.id]
    if a.id in ("chatgpt", "claude-code", "kimi-code", "glm-coding", "copilot"):
        # The one shared quota snapshot (harness.providers.quota, from its file; never
        # read here) and the account's plan tier with where it comes from (the
        # provider's word, else the person's choice).
        from harness.providers import quota

        out["quota"] = quota.page_view(quota.view(a.id, cwd=cwd)) if r.connected else None
        out["tier"] = accounts.plan_tier(a.id, cwd=cwd) if r.connected else None
        if out["tier"] is not None:
            # Whether the plan changes eligibility, and whether the card offers a choice
            # (also where only the choice can name the plan: ``plan_choice_offered``).
            out["tier"]["choice_matters"] = plan_matters(a.id)
            out["tier"]["choice_offered"] = plan_choice_offered(a.id)
            out["tier"].update(tier_words(a.id, out["tier"]))
        if a.id in USAGE_PAGE_ONLY:
            label, url = USAGE_PAGE_ONLY[a.id]
            out["usage_page"] = {"label": label, "url": url}
    if a.route == providers.SUBSCRIPTION and (left := unused_keys(a.card, cwd)):
        # A key saved for a removed connection on the same card: said once on
        # the card that remains.
        out["unused_keys"] = left
    inst = _installed(a.id)
    if inst is not None:
        out["runtime"] = {"installed": inst, "install_hint": INSTALL.get(a.id, "")}
        cli = _cli(a.id) if inst else None
        if cli is not None:
            # The installed CLI's own version (never a model identifier): shown as
            # secondary text on the card, "" when it cannot be told from here. A
            # missing CLI names none: its card says what to install instead.
            out["runtime"]["tool"] = cli["tool"]
            out["runtime"]["version"] = cli["version"]
        from harness.subscription import native_claude
        from harness.ui import platform_text
        if native_claude.enabled():
            out["runtime"]["install_hint"] = ""
        if platform_text.native_mac():
            # No setup.sh on the Mac: what the Mac app offers instead, said as text
            # (install_action names it for a page that can offer a control).
            hint = platform_text.install_hint(COMPONENT.get(a.id, a.id))
            out["runtime"].update(install_hint="", install_action=hint["action"],
                                  mac_reason=hint["text"])
            if not inst and a.id in ("claude-code", "glm-coding"):
                other = native_claude.other_install()
                if other is not None:
                    # Another Claude Code is installed (it updates itself): say so, and that
                    # the pinned build goes into Haskap's own folder beside it.
                    out["runtime"]["mac_reason"] = native_claude.other_words(other)
        elif desktop_host.kind() is not None and not inst:
            # Behind a desktop app there is no shell to run the command in: what to choose in
            # the app instead (the command stays in install_hint for what it installs).
            out["runtime"]["desktop_hint"] = desktop_host.say("", "install", "It is not installed")
        if not inst and a.id in ("claude-code", "glm-coding"):
            from harness.runtime import toolchains

            if toolchains.earlier_claude_code():
                # An earlier Claude Code is installed: the same command updates it.
                out["runtime"]["update"] = True
    usage, extra, more = _usage(a.id, cwd) if r.connected or a.id == "kimi-code" else (None, None, {})
    out.update(usage=usage, extra_usage=extra, **more)
    if r.connected:
        # The plan's usage windows as the provider reported them with
        # Haskap's own requests, and Haskap's own count, kept apart
        # (harness.providers.usage_windows; Kimi Code's are ``usage`` and
        # ``local_count`` above).
        from harness.providers import usage_windows

        if (uw := usage_windows.route_view(a.id)) is not None:
            out["usage_windows"] = uw
    flow = _signin(a.id)
    if flow is not None:
        out["signin"] = flow
    if a.id == "chatgpt":
        # The account that was registered and then signed out: signing in
        # again can reuse the registration. "" when there is none.
        from harness.subscription import store

        out["registered_email"] = store.public("openai").get("registered_email", "")
    return out


# Every Model providers card with its supported routes (subscription first), as
# ``route_entry`` dicts.
def cards(rts: dict | None = None, *, cwd: Path | None = None) -> list[dict]:
    rts = accounts.routes(cwd=cwd) if rts is None else rts
    out = []
    for card in providers.cards():
        out.append({"id": card["id"], "name": card["name"], "notes": card["notes"],
                    "routes": [route_entry(rts[r["id"]], rts, cwd=cwd)
                               for r in card["routes"] if r["id"] in rts]})
    return out


# A compact list for the agent-profile pickers: each supported connection, whether it
# is connected and usable now, and its status in the chip's words.
def connections(rts: dict | None = None) -> list[dict]:
    rts = accounts.routes() if rts is None else rts
    return [{"id": r.adapter.id, "name": r.adapter.name, "card": r.adapter.card,
             "kind": r.adapter.route, "connected": r.connected, "usable": r.usable,
             "status": _status_text(r),
             "status_reason": shown(availability.connection_status(r)["reason"]),
             "detail": _detail(r)} for r in rts.values()
            # A connection Haskap no longer supports (none at present) is offered
            # nowhere; a saved choice of it says so in its own entry.
            if not r.adapter.unsupported]


# The words a person reads for a connection's plan (``plan_tier``'s answer ``tier``): "label",
# its tier as shown ("Pro (100)" for ChatGPT's "prolite"; absent when no tier is named), and
# "choice_names", each plan choice's words ("Pro $100") (harness.providers.plan_names).
# GitHub Copilot's plan has no label: its card shows the plan exactly as GitHub reports it
# ("individual (monthly_subscriber_quota)", harness.subscription.copilot_signin.plan_name), which
# title-casing would garble into words GitHub never said.
def tier_words(route_id: str, tier: dict) -> dict:
    from harness.providers import plan_names

    out = {"choice_names": {c: plan_names.choice_name(route_id, c)
                            for c in tier.get("choices") or []}}
    name = str(tier.get("name") or "")
    if name and route_id == "chatgpt":
        out["label"] = plan_names.chatgpt_tier(name)
    elif name and route_id != "copilot":
        out["label"] = plan_names.title(name)
    return out
