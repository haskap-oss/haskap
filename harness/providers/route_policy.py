# harness/providers/route_policy.py
# Purpose: The product's restrictions on reaching a provider (a connection, a way in, or a step), from its rules.
# Used by: harness.haskap_agents.gateway, harness.providers.accounts,
#   harness.providers.connections, harness.runtime.dispatch_gate, harness.subscription.broker,
#   harness.subscription.claude_signin and 1 other modules.
# Which ways of reaching a provider Haskap may use under that provider's current rules
# (docs/models/providers-policy.md records each source, the date read and the passages
# relied on). A connection, one way into it (``RUNTIME``: the provider's own runtime;
# ``CLIENT``: Haskap's model client through the egress proxy), a run mode
# (``INTERACTIVE``, ``UNATTENDED``, from the capability registry's ``modes``) or a
# step (``SIGNIN_RELAY``) that the rules prohibit, or whose permission is
# unresolved, is restricted here. A restriction is a product rule: no saved setting,
# environment variable or saved chain lifts it (``LIFT_ENV`` works only in a process
# that reaches nothing but loopback), and no acknowledgement or click does.
# Where it is enforced: ``accounts.routes`` reports a restricted connection, so it is
# Unavailable and not offered; ``broker.Session`` opens no runtime session on it
# (``failure(route, "runtime")``); ``dispatch_gate.decide`` refuses a request for the
# way in and for the work's mode (``execution_mode``) before it is sent. What was
# saved for it (key, sign-in, profile entry, approval) is kept untouched. Lifting one
# is a code change with its evidence in docs/models/providers-policy.md. Where a provider's
# rules leave Haskap's use open without prohibiting it, the connection stays usable
# with a Warning instead (``connections.WARNINGS``).

from __future__ import annotations

from dataclasses import dataclass

from harness.runtime.language import kept, shown
from harness.ui.words import saying

DOC = "docs/models/providers-policy.md"
# The Help question that summarises this for the page.
HELP_TOPIC = "providers"
PREFIX = "Not available in Haskap: "
PROHIBITED, UNRESOLVED = "prohibited", "unresolved"
# A failure code for a session or request refused here (never sent).
CODE = "haskap_route_restricted"
# The two ways into a connection: the provider's official runtime (Claude
# Code, Codex, the Kimi Code CLI: it holds the credential and makes every
# request) and Haskap's own model client (a key sent through the egress proxy).
RUNTIME, CLIENT = "runtime", "client"
# A step, not a way in: a provider's sign-in driven from Haskap's own page
# (the code the provider shows, passed by Haskap to the runtime's input).
SIGNIN_RELAY = "signin_relay"
# How the connection is run, whichever way in: a person typing each turn (the
# conversation with Haskap), or a run's roles going on without a person.
# The provider capability registry records which each connection's rules
# allow (harness.catalog.capabilities, ``modes``).
INTERACTIVE, UNATTENDED = "interactive", "unattended"


# The run mode of a dispatch made for ``where``: ``INTERACTIVE`` for ``planner``
# (the conversation with Haskap), ``UNATTENDED`` for anything else (a run).
def execution_mode(where: str) -> str:
    return INTERACTIVE if where == "planner" else UNATTENDED


# One restriction: the route, the way in or step it covers (``mode``, "" for the
# whole connection), its verdict, the reason people are told and what would lift it.
@dataclass(frozen=True)
class Restriction:
    route: str
    # "" is the whole connection; otherwise one way into it (RUNTIME, CLIENT),
    # or one step of using it (e.g. a sign-in relayed through Haskap's page).
    mode: str
    verdict: str
    # One sentence, said after PREFIX on the card and everywhere it is chosen; one written
    # here is kept as its English with its saying (language.kept), so the page says it in the
    # person's language (language.shown) and a model or a log reads the English.
    reason: str
    # What would have to change for the restriction to be lifted.
    blocker: str

    # ``route:mode``.
    @property
    def key(self) -> str:
        return f"{self.route}:{self.mode}"

    # The reason with ``PREFIX`` ("Not available in Haskap: "), kept as its English with
    # its saying (language.kept): the reason's own saying when it has one, else its words.
    @property
    def text(self) -> str:
        return kept(saying("Not available in Haskap: {reason}", reason=getattr(
            self.reason, "say", None) or self.reason))

    # The restriction as the page and Help show it: its text in the person's language
    # (language.shown).
    def view(self) -> dict:
        return {"route": self.route, "mode": self.mode, "verdict": self.verdict,
                "reason": shown(self.text), "blocker": self.blocker, "doc": DOC,
                "help": HELP_TOPIC}


# Yields an UNRESOLVED restriction for each (route, mode) the capability registry
# does not record as eligible, with the registry's reason and its policy sources as
# the blocker.
def _mode_restrictions():
    from harness.catalog import capabilities

    for rid in capabilities.route_ids():
        r = capabilities.route(rid)
        for mode in capabilities.MODES:
            why = r.ineligible(mode)
            if why:
                yield Restriction(
                    route=rid, mode=mode, verdict=UNRESOLVED, reason=why,
                    blocker=("The provider capability registry (harness/catalog/models.yaml, "
                             f"routes.{rid}.modes) records this from: "
                             + "; ".join(capabilities.sources().get(s, s) for s in r.sources
                                         if "policy" in s)
                             + ". A conservative reading of terms that do not say; it stays "
                             "until the provider confirms in writing that this use is allowed."))


RESTRICTIONS: tuple[Restriction, ...] = (
    Restriction(
        route="claude-code", mode=SIGNIN_RELAY, verdict=UNRESOLVED,
        reason=kept(saying("Anthropic does not permit other apps to offer Claude sign-in, so "
                           "sign in to Claude Code itself in a terminal on the execution "
                           "computer.")),
        blocker=("Anthropic's legal page: developers may not 'offer Claude.ai login into their "
                 "own applications' or 'collect, store, or intermediate Claude.ai credentials', "
                 "while an end user may sign in to the unmodified Claude Code binary. Relaying "
                 "the sign-in code from Haskap's page into Claude Code is not addressed; only "
                 "Anthropic's written confirmation would lift this. Claude Code's own sign-in in "
                 "a terminal is unaffected, and so is the route.")),
    Restriction(
        route="kimi-code", mode=CLIENT, verdict=UNRESOLVED,
        reason=kept(saying("Kimi does not say its membership key may be used by Haskap's own "
                           "client, and forbids posing as a coding tool it lists; sign in with "
                           "Kimi instead.")),
        blocker=("Kimi Code's rules scope the membership to 'programming scenarios' in agent "
                 "tools ('Compatible with Kimi Code CLI, Claude Code, VS Code, and other "
                 "mainstream agent tools'), send 'your own product' to the Kimi Platform, and call an altered User-Agent a "
                 "violation; its endpoint has been reported to refuse other clients ('only "
                 "available for Coding Agents such as Kimi CLI, Claude Code, Roo Code, Kilo Code'). "
                 "Nothing says a generic client with its own identity may use the key. Lifted "
                 "only by Moonshot confirming it in writing (or listing Haskap). Kimi sign-in "
                 "through the Kimi Code CLI is unaffected.")),
) + tuple(_mode_restrictions())


# ``HASKAP_POLICY_LIFT=<route>:<mode>,...``: honoured only in a process that
# can reach nothing but loopback: one of the test suite's own
# (``paths.test_process``: local-only, in a run root the suite made), or an
# isolated local-only process whose socket guard is installed in it (the demo,
# runtime.isolation). So the dormant path a restriction stops can still be
# exercised against local stand-ins. An installed Haskap never honours it, and
# it can never let a request reach a provider.
LIFT_ENV = "POLICY_LIFT"


# Whether ``LIFT_ENV`` lifts ``r`` in this process: only in a test process, or an
# isolated local-only process with the egress guard installed.
def _lifted(r: Restriction) -> bool:
    from harness.paths import env, local_only, test_process
    from harness.runtime import egress_guard

    if not (test_process() or (local_only() and egress_guard.guarded())):
        return False
    raw = env(LIFT_ENV, "") or ""
    return f"{r.route}:{r.mode}" in {x.strip() for x in raw.split(",")}


# Whether ``r`` applies in this process (not lifted).
def _in_force(r: Restriction) -> bool:
    return not _lifted(r)


# The restriction in force on ``route`` reached by ``mode`` ("" asks about the
# connection as a whole), or None. A whole-connection restriction matches every mode.
def restriction(route: str, mode: str = "") -> Restriction | None:
    for r in RESTRICTIONS:
        if r.route == route and (r.mode == "" or r.mode == mode) and _in_force(r):
            return r
    return None


# The restriction's text for ``route`` by ``mode``, or "".
def reason(route: str, mode: str = "") -> str:
    r = restriction(route, mode)
    return r.text if r is not None else ""


# The failure a session or request refused here ends on (nothing was sent): a
# ``classify.REFUSED`` failure with status 403 and code ``CODE``, so a chain moves
# to its next eligible entry. None when not restricted.
def failure(route: str, mode: str = ""):
    r = restriction(route, mode)
    if r is None:
        return None
    from harness.subscription import classify

    return classify.Failure(classify.REFUSED, r.text, 403, CODE)


# The restrictions in force in this process, as ``Restriction.view`` dicts.
def views() -> list[dict]:
    return [r.view() for r in RESTRICTIONS if not _lifted(r)]
