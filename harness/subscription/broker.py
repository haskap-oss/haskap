# harness/subscription/broker.py
# Purpose: Starts and serves plan-runtime sessions for a sandboxed run from outside its sandbox, where the credentials are.
# Used by: harness.subscription (plan_role, account_slots, request_enforcement), harness.cli (``supervise``),
#   harness.agents (chain, sdk_stages), harness.research.helper_search.
# Each plan runtime holds or reaches a credential (Codex the ChatGPT access token,
# Claude Code and the Kimi Code CLI their own sign-ins, Claude Code on the GLM Coding
# Plan the Z.ai key), so it runs outside the run's sandbox, started by the run's
# supervisor (``cli._enter_sandbox``). The run asks for a session on a socket in its
# private ``/tmp``, with the per-run key (``KEY_ENV``) its agents' tools do not have.
# The broker reads what the runtime needs where the run cannot (the ChatGPT token,
# renewed first when about to expire; the GLM key) and gives it to the runtime's
# environment only; accepts only what a role call needs (a model the run's team may
# use, the role's instructions, a ``haskap-tools-*.sock`` in the run's ``/tmp``, a
# thread to resume, then turns with text, images from the run's own directories, the
# answer schema and an effort), so nothing the run sends reaches the runtime's
# configuration; refuses a session on a connection ``route_policy`` restricts, turned
# off or disconnected (``switchgate``), or from before a Disconnect; and on a refused
# ChatGPT token renews the sign-in once, restarts Codex and resumes the same thread.
# Outside any sandbox (tests, the supervisor itself) ``session`` runs the same
# ``Session`` in this process.

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

from harness import providers
from harness.paths import codex_home, is_loopback, local_only
from harness.runtime.language import kept
from harness.subscription import classify, codex_runtime, openai_signin, store
from harness.ui.words import saying

# The plan path's provider for Kimi Code on Kimi sign-in: the pinned Kimi
# Code CLI in ACP mode (harness.subscription.kimi_runtime).
KIMI = "kimi-code-signin"
# The Claude subscription: the pinned Claude Code (harness.subscription.claude_runtime).
CLAUDE = "claude-code"
# The GLM Coding Plan: the same pinned Claude Code, with Z.ai's documented
# environment and its own configuration directory (harness.subscription.glm_coding).
GLM = "glm-coding"
# A GitHub Copilot plan: the pinned GitHub Copilot CLI with its own sign-in
# (harness.subscription.copilot_runtime).
COPILOT = "copilot"
PROVIDERS = ("openai", KIMI, CLAUDE, GLM, COPILOT)
# The connection (``harness.providers``) each plan provider's sessions run on:
# the one whose Use this connection switch admits them (``Adapter.session``).
ROUTE_OF = providers.sessions()

SOCKET_ENV = "HASKAP_PLAN_SOCKET"
SOCKET_NAME = "haskap-plan.sock"
# A per-run key: the run's orchestrator holds it, its agents' tools do not
# (blanked in their environment, stripped from every subprocess), so an
# agent's shell cannot start plan sessions of its own on the socket.
KEY_ENV = "HASKAP_PLAN_KEY"
ROLES_ENV = "HASKAP_PLAN_ROLES"
# The subscription accounts the run starts with, by route: non-secret
# identifiers the supervisor reads (the run's sandbox cannot), for the run's
# record and its post-run checks.
ACCOUNTS_ENV = "HASKAP_PLAN_ACCOUNTS"
TOOLS_SOCKET = re.compile(r"^haskap-tools-[A-Za-z0-9_-]{6,64}\.sock$")
MAX_TEXT = 2_000_000
CONTINUE_AFTER_RENEWAL = ("The connection was renewed. Continue the task from where you "
                          "stopped; your earlier tool results are above.")


# Plan sessions at once on one subscription, top-level roles and helpers
# together. Haskap's own conservative default, not a figure any provider
# guarantees: Haskap assumes the GLM Coding Plan's concurrency depends on the
# plan tier and on load (no source in harness/catalog/models.yaml states it),
# so it may refuse sooner (``plan_role.throttle`` then lowers its process's count for
# that route). Moved from harness.subscription.plan_role, which re-exports it.
PLAN_CONCURRENCY = 2


# Plan sessions one account may hold at once by default (PLAN_CONCURRENCY).
def _plan_places() -> int:
    return PLAN_CONCURRENCY


# A plan session that could not open or take a turn, carrying its ``Failure``.
class PlanSessionError(RuntimeError):
    # Keeps the failure; the message is its detail or label. A detail kept with its saying
    # (language.kept: a refusal of ``_route_refusal``'s) keeps it as ``say``, so the page
    # says it in the person's language (harness.ui.words.said_error_text).
    def __init__(self, failure: classify.Failure):
        super().__init__(failure.detail or failure.label)
        self.failure = failure
        if isinstance(getattr(failure.detail, "say", None), dict):
            self.say = failure.detail.say


# One role's session with a plan runtime, in this process. Holds the runtime
# (``server``), the thread, the connection it runs on (``route``) and its switch
# registration, the connection generation it opened under, the search grant, and
# ``on_item``/``on_started`` callbacks. ``cut`` ends it for good when the connection
# is turned off or disconnected.
class Session:
    # Describes the session; nothing starts until ``open``. The context behaviour asked
    # for is worked out here into the runtime's documented settings.
    # Inputs: ``roots`` are the run's directories images may come from; ``max_steps`` the
    #   call's request bound, for a runtime told it at start; ``search``, ``search_cap``,
    #   ``search_budget``, ``search_mode``, ``search_strict`` the search grant.
    # Errors: PlanSessionError for a provider not in ``PROVIDERS``.
    def __init__(self, *, provider: str, model: str, instructions: str,
                 tools_socket: Path | None, roots: list[Path] | None = None,
                 max_steps: int | None = None, workspace: Path | None = None,
                 search: bool = False, search_cap: int | None = None, search_budget=None,
                 search_mode: str = "", search_strict: bool = False, context: str = ""):
        if provider not in PROVIDERS:
            raise PlanSessionError(classify.Failure(
                classify.UNSUPPORTED, f"{provider} plan sessions are not available"))
        self.provider = provider
        self.model, self.instructions = model, instructions
        # How the conversation is kept inside the model's window: the
        # behaviour the call's agent asked for (harness.runtime.
        # context_strategy), worked out here, from the capability registry
        # alone, into the documented settings its runtime is given.
        from harness.catalog import capabilities
        from harness.runtime import context_strategy

        self.context = context_strategy.concrete(capabilities.route_of(provider), model, context)
        # The most model requests any one turn may make, where the runtime
        # can only be told at its start (the Kimi Code CLI's own step limit);
        # each turn's ``max_requests`` is the call's bound left.
        self.max_steps = int(max_steps) if max_steps else None
        # Web search granted to this session (harness.research.routes): the
        # runtime's own search tool, and nothing else of its own, is enabled;
        # ``search_cap`` the most searches it may make, where the runtime
        # takes a cap.
        self.search = bool(search)
        from harness.subscription.search_cap import cap_of

        self.search_cap = cap_of(search_cap)
        # The run's searches left, shared by every session of the run, which
        # each search of this one takes from as it is allowed
        # (``search_cap.Allowance``): the run's own counter in this process,
        # the broker's for a sandboxed run (``Broker.search_budget``).
        self.search_budget = search_budget if search else None
        # Codex's search: its cached index, or live pages (``codex_runtime.
        # SEARCH_MODES``) for a run whose research must have current evidence.
        self.search_mode = search_mode if search_mode in codex_runtime.SEARCH_MODES else ""
        # Strict search limits (``harness.research.routes.strict_of``): on
        # Codex and the Kimi Code CLI, search only once their hook answered a
        # check, turned off once it fails open (``search_gate_check``).
        self.search_strict = bool(search_strict) and self.search
        self.tools_socket, self.roots = tools_socket, [Path(r) for r in roots or []]
        # Where the role's tools work (the repository or its worktree): Claude
        # Code runs its session in an empty directory at that path, so the
        # working directory it tells the model is the repository's
        # (``claude_code.placeholder_dir``). A name only: nothing of it is
        # given to the runtime.
        self.workspace = Path(workspace) if workspace else None
        if provider == KIMI:
            from harness.paths import kimi_code_home

            self.home = kimi_code_home()
        elif provider == GLM:
            from harness.paths import glm_coding_home

            self.home = glm_coding_home()
        elif provider == CLAUDE:
            from harness.paths import claude_code_home

            self.home = claude_code_home()
        elif provider == COPILOT:
            from harness.paths import copilot_home

            self.home = copilot_home()
        else:
            self.home = codex_home() / "openai"
        self.server: codex_runtime.AppServer | None = None
        self.thread_id = ""
        self.on_item = None
        self.on_started = None
        self.renewals = 0
        # The connection's switch (harness.runtime.switchgate): admitted when it
        # opens and before each turn; turned off, its runtime is killed (``cut``)
        # before the switch is acknowledged.
        self.route = ROUTE_OF[provider]
        self._cut = False
        self._cut_lock = threading.Lock()
        self._cut_token = ""
        self.cut_at: float | None = None
        # Ended because the connection was disconnected (not only turned off).
        self.disconnected = False
        # The connection generation this session opened under
        # (harness.providers.accounts), read before its credential: every turn
        # carries it, so a session from before a Disconnect never takes another
        # turn, and a thread opened under an earlier one is never reattached.
        self.generation: int | None = None
        self.stale_thread = False

    # ---- the connection's switch

    # The failure of a session stopped by the connection's switch, as an exception.
    def _turned_off(self) -> PlanSessionError:
        from harness.providers import chain

        return PlanSessionError(chain.stopped_failure(self.route))

    # Checks, now, that a session may run: no ``route_policy`` restriction on the
    # connection or its runtime way in, the switch on and no disconnection for this
    # session's generation (read before the credential). Registers ``cut`` with the
    # connection's switch on first admission.
    # Errors: PlanSessionError (restricted, turned off, disconnected); nothing is started
    #   or sent.
    def _admit(self) -> None:
        from harness.providers import chain, route_policy
        from harness.runtime import switchgate

        # The provider's rules, before anything starts (docs/models/providers-policy.md):
        # a restricted connection, or the way in this session would use, opens
        # nothing and sends nothing, whatever the run was handed.
        restricted = route_policy.failure(self.route, "runtime")
        if restricted is not None:
            raise PlanSessionError(restricted)
        gate = switchgate.local()
        if self.generation is None:
            from harness.providers import accounts

            self.generation = accounts.generation(self.route)
        try:
            with gate.lease(self.route, generation=self.generation):
                if self._cut:
                    raise switchgate.TurnedOff(self.route)
                if not self._cut_token:
                    self._cut_token = gate.register(self.route, self.cut)
        except switchgate.Disconnected:
            raise PlanSessionError(chain.turned_off_failure(self.route, disconnected=True)) from None
        except switchgate.TurnedOff:
            raise self._turned_off() from None

    # The connection was turned off or disconnected: kills the runtime's processes and
    # returns once none is left; no runtime starts in this session after this. A request
    # already sent is not recalled. When disconnected, the runtime's held credentials and
    # per-session copies are dropped too (``purge``).
    def cut(self) -> None:
        from harness.runtime import switchgate

        try:
            gone = switchgate.state_of(self.route) == switchgate.DISCONNECTED
        except switchgate.Unknown:
            gone = False
        with self._cut_lock:
            # Said before the runtime ends, so the turn it ends says why.
            self.disconnected = self.disconnected or gone
            self._cut = True
            self.cut_at = time.monotonic()
            srv = self.server
        if srv is not None and hasattr(srv, "cut"):
            srv.cut()
        if gone and srv is not None and hasattr(srv, "purge"):
            srv.purge()

    # Why this session may not search now (the dispatch decision for a search on its
    # connection, with Settings as they are and the strict limits), or "". Asked when it
    # opens and before each search.
    def search_refusal(self) -> str:
        from harness.runtime import dispatch_gate

        d = dispatch_gate.decide(self.route, purpose=dispatch_gate.SEARCH, mode="runtime",
                                 auth=dispatch_gate.Authorization(strict=self.search_strict,
                                                                  model=self.model))
        return "" if d.ok else d.reason

    # Takes the runtime this session starts, unless the connection was turned off
    # meanwhile; wires each search to ``search_refusal`` and the started-item callback.
    # Errors: PlanSessionError when turned off.
    def _adopt(self, server) -> None:
        with self._cut_lock:
            if self._cut:
                raise self._turned_off()
            self.server = server
        if self.search and getattr(server, "allowance", None) is not None:
            server.allowance.gate = self.search_refusal
        # A tool call as it starts (``status: inProgress``), before its
        # result: what a stop in the middle of it leaves unanswered is then on
        # the call's record (plan_role ``started_items``).
        if hasattr(server, "on_started"):
            server.on_started = lambda item: self.on_started(item) if self.on_started else None

    # ---- runtime

    # Passes each runtime item to ``on_item``; first, a failed web search is kept as the
    # route's refusal and one with hits confirms the route can search
    # (``harness.research.refusals``), here, outside the run's sandbox.
    def _item(self, item: dict) -> None:
        if isinstance(item, dict) and item.get("type") == "webSearch" \
                and item.get("status") == "failed":
            from harness.providers.search import refusals
            from harness.providers.search import routes as search_routes

            with contextlib.suppress(Exception):   # the record never ends the turn
                refusals.note_item(search_routes.CONNECTION_OF.get(self.provider, ""), item)
        elif isinstance(item, dict) and item.get("type") == "webSearch" \
                and item.get("status") == "completed":
            # A search the provider ran for this sign-in: what shows that the
            # route can search (``refusals.confirm``), kept where it ran.
            from harness.providers.search import native, refusals
            from harness.providers.search import routes as search_routes

            with contextlib.suppress(Exception):
                if native.is_search(item) and native.hits_of(item):
                    refusals.confirm(search_routes.CONNECTION_OF.get(self.provider, ""))
        if self.on_item is not None:
            self.on_item(item)

    # Starts the pinned Kimi Code CLI with the account signed in there (the CLI renews
    # its own sign-in; Haskap never holds its credential).
    # Errors: PlanSessionError: AUTH without a sign-in or with an ended one, ROLE when the
    #   runtime is unavailable, AMBIGUOUS on an OSError.
    def _start_kimi(self) -> None:
        from harness.subscription import kimi_runtime, kimi_signin

        acc = kimi_signin.account()
        if acc is None:
            raise PlanSessionError(classify.Failure(
                classify.AUTH, "no Kimi account is signed in: choose Continue with Kimi"))
        if acc.get("state") == "expired":
            raise PlanSessionError(classify.Failure(
                classify.AUTH, "the Kimi sign-in has ended: choose Continue with Kimi again"))
        self._adopt(kimi_runtime.AcpRuntime(
            instructions=self.instructions, tools_socket=self.tools_socket,
            on_item=self._item,
            max_steps=self.max_steps, search=self.search, search_cap=self.search_cap,
            search_budget=self.search_budget, search_strict=self.search_strict,
            context=self.context))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except OSError as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the pinned Claude Code on the GLM Coding Plan: Z.ai's key from the key store,
    # given to the Claude Code process alone, its sandbox reaching only the allow-listed
    # endpoint of the key's region.
    # Errors: PlanSessionError for a refusal (``glm_coding.run_refusal``), an unknown
    #   region, or a start failure.
    def _start_glm(self) -> None:
        from harness.subscription import claude_code, claude_runtime, glm_coding

        refusal = glm_coding.run_refusal()
        if refusal:
            kind = classify.AUTH if "refused the" in refusal or "expired" in refusal else classify.ROLE
            raise PlanSessionError(classify.Failure(kind, refusal))
        credential, _ = glm_coding.key()
        try:
            # The endpoint of the region the key was saved with, and no other.
            profile = claude_code.glm_coding_profile(glm_coding.region())
        except claude_code.Unavailable as exc:
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        self._adopt(claude_runtime.ClaudeRuntime(
            instructions=self.instructions, tools_socket=self.tools_socket,
            on_item=self._item,
            profile=profile, credential=credential or "", workspace=self.workspace,
            search=self.search, search_cap=self.search_cap, search_budget=self.search_budget,
            context=self.context))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except OSError as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the pinned Claude Code with the Claude sign-in it holds (Claude Code renews it;
    # Haskap never holds its credential).
    # Errors: PlanSessionError for a refusal (``claude_signin.run_refusal``) or a start
    #   failure.
    def _start_claude(self) -> None:
        from harness.subscription import claude_runtime, claude_signin

        refusal = claude_signin.run_refusal()
        if refusal:
            kind = classify.AUTH if "sign" in refusal.lower() else classify.ROLE
            raise PlanSessionError(classify.Failure(kind, refusal))
        self._adopt(claude_runtime.ClaudeRuntime(
            instructions=self.instructions, tools_socket=self.tools_socket,
            on_item=self._item,
            workspace=self.workspace, search=self.search, search_cap=self.search_cap,
            search_budget=self.search_budget, context=self.context))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            kind = classify.AUTH if "sign" in str(exc).lower() else classify.ROLE
            raise PlanSessionError(classify.Failure(kind, str(exc))) from exc
        except OSError as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the pinned GitHub Copilot CLI with the GitHub sign-in it holds (the CLI keeps and
    # renews it; Haskap never holds its credential).
    # Errors: PlanSessionError for a refusal (``copilot_signin.run_refusal``) or a start
    #   failure.
    def _start_copilot(self) -> None:
        from harness.subscription import copilot_runtime, copilot_signin

        refusal = copilot_signin.run_refusal()
        if refusal:
            kind = classify.AUTH if "sign" in refusal.lower() else classify.ROLE
            raise PlanSessionError(classify.Failure(kind, refusal))
        self._adopt(copilot_runtime.CopilotRuntime(
            instructions=self.instructions, tools_socket=self.tools_socket, on_item=self._item,
            search=self.search, context=self.context))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except OSError as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the provider's runtime: Kimi Code, GLM, Claude, else Codex with the ChatGPT
    # access token (refused in a local-only process unless the API base is loopback, and
    # refused when the token was revoked by a Disconnect).
    # Inputs: ``allowance`` is the search allowance a Codex started again in this session
    #   keeps.
    # Errors: PlanSessionError.
    def _start(self, allowance=None) -> None:
        if self.provider == KIMI:
            return self._start_kimi()
        if self.provider == GLM:
            return self._start_glm()
        if self.provider == CLAUDE:
            return self._start_claude()
        if self.provider == COPILOT:
            return self._start_copilot()
        base = openai_signin.api_base()
        if local_only() and not is_loopback(base):
            raise PlanSessionError(classify.Failure(
                classify.REFUSED, f"{base} refused: this instance only reaches local stand-ins"))
        try:
            token = openai_signin.access_token()
        except openai_signin.AuthExpired as exc:
            raise PlanSessionError(classify.Failure(classify.AUTH, str(exc))) from exc
        except openai_signin.AuthUnavailable as exc:
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc
        from harness.providers import accounts
        from harness.runtime import provider_keys

        if accounts.credential_stale(self.route, fingerprint=provider_keys.fingerprint(token)):
            # A token from a sign-in that was disconnected: never used again.
            from harness.providers import chain

            raise PlanSessionError(chain.turned_off_failure(self.route, disconnected=True))
        self._adopt(codex_runtime.AppServer(
            token=token, base_url=base, home=self.home,
            workdir=codex_runtime.fresh_workdir(self.home), tools_socket=self.tools_socket,
            on_item=self._item,
            search=self.search, search_cap=self.search_cap, search_budget=self.search_budget,
            search_mode=self.search_mode, search_strict=self.search_strict,
            context=self.context))
        if allowance is not None:
            # A runtime started again in this session (a renewed sign-in):
            # the searches the session already started still count.
            self.server.allowance = allowance
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except OSError as exc:
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the runtime and a thread. A ``resume_thread`` opened under connection
    # generation ``resume_generation`` is continued only when that is this session's: one
    # from before a Disconnect is never reattached (``stale_thread``; a new thread starts).
    # A session granted search that may not search now does not start.
    # Returns: {"thread_id", "resumed", "generation", "stale_thread", "search_withdrawn"?}.
    # Errors: PlanSessionError; any start failure after closing the session (reported as
    #   turned off when the connection was turned off meanwhile).
    def open(self, resume_thread: str = "", resume_generation: int | None = None) -> dict:
        self._admit()
        why = self.search_refusal() if self.search else ""
        if why:
            # Granted search by the run, refused it now (turned off in
            # Settings since, or a route strict limits rule out): nothing starts.
            self.close()
            raise PlanSessionError(classify.Failure(classify.REFUSED, "refused: " + why))
        if resume_thread and int(resume_generation or 0) != self.generation:
            resume_thread, self.stale_thread = "", True
        try:
            opened = {**self._open(resume_thread), "generation": self.generation,
                      "stale_thread": self.stale_thread}
            # Strict search limits: its search was turned off as it started
            # (its runtime's hook did not answer the check, or the model's
            # search is best effort): said, so a helper search sends nothing.
            withdrawn = str(getattr(self.server, "withdrawn", "") or "")
            return {**opened, "search_withdrawn": withdrawn} if withdrawn else opened
        except Exception:
            # Nothing is left registered or running for a session that did not
            # start: a later Turn off or Disconnect would otherwise "end" it.
            self.close()
            if self._cut:
                # Turned off while it started: whatever failed, that is why.
                raise self._turned_off() from None
            raise

    # Starts the runtime and resumes ``resume_thread``, or starts a new thread when the
    # runtime does not have it.
    # Returns: {"thread_id", "resumed"}.
    # Errors: PlanSessionError (for Kimi Code a refused session, ``model_unavailable`` as
    #   UNSUPPORTED); RpcError from other runtimes.
    def _open(self, resume_thread: str) -> dict:
        self._start()
        assert self.server is not None
        if resume_thread:
            try:
                self.thread_id = self.server.resume_thread(
                    resume_thread, model=self.model, instructions=self.instructions)["id"]
                return {"thread_id": self.thread_id, "resumed": True}
            except codex_runtime.RpcError:
                pass   # not in this runtime's history: a new thread, with a handoff
        try:
            self.thread_id = self.server.start_thread(model=self.model,
                                                      instructions=self.instructions)["id"]
        except codex_runtime.RpcError as exc:
            if self.provider != KIMI:
                raise
            from harness.subscription import kimi_runtime

            failure = kimi_runtime.classify_turn(None, exc.error)
            if (exc.error or {}).get("code") == "model_unavailable":
                failure = classify.Failure(classify.UNSUPPORTED, str(exc.error.get("message")))
            raise PlanSessionError(failure) from exc
        return {"thread_id": self.thread_id, "resumed": False}

    # Renews the ChatGPT sign-in, starts Codex again with the new token (keeping the
    # session's search allowance) and resumes this thread.
    # Errors: openai_signin.AuthExpired or AuthUnavailable; through ``_start`` and RPC.
    def _restart_renewed(self) -> None:
        if self.server is not None:
            self.server.close()
        openai_signin.force_refresh()
        self._start(getattr(self.server, "allowance", None))
        assert self.server is not None
        self.server.resume_thread(self.thread_id, model=self.model, instructions=self.instructions)

    # One turn on the open thread: the switch is read first (off or disconnected: a
    # turned-off result, nothing sent); each image must be inside ``roots`` and is copied
    # into the runtime's home for the turn.
    # Returns: The turn's result as a dict (status, text, usage, requests, failure,
    #   collection, context, runtime boundary).
    # Errors: PlanSessionError without an open session or for an image outside the run's
    #   directories.
    def turn(self, *, text: str, images: list[str], output_schema: dict | None,
             effort: str | None = None, timeout: float = 5400, cancelled=lambda: False,
             max_requests: int | None = None, idle_seconds: float | None = None) -> dict:
        if self.server is None or not self.thread_id:
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, "no open session"))
        try:
            self._admit()
        except PlanSessionError as exc:
            return self._off_result(None, exc.failure)
        inputs: list[dict] = [{"type": "text", "text": text[:MAX_TEXT]}]
        # The runtime's sandbox sees its own home only: each image is copied
        # there for the turn, after checking it is one of the run's own.
        staged = self.home / "inputs" / uuid.uuid4().hex
        for p in images:
            if self.roots and not self._inside(Path(p)):
                raise PlanSessionError(classify.Failure(
                    classify.REFUSED, "an image outside the run's directories was refused"))
            staged.mkdir(parents=True, exist_ok=True)
            copy = staged / f"{len(inputs)}{Path(p).suffix or '.png'}"
            shutil.copyfile(p, copy)
            inputs.append({"type": "localImage", "path": str(copy)})
        try:
            return self._turn(inputs, text=text, output_schema=output_schema, effort=effort,
                              timeout=timeout, cancelled=cancelled, max_requests=max_requests,
                              idle_seconds=idle_seconds)
        finally:
            shutil.rmtree(staged, ignore_errors=True)

    # The result of a turn the connection's switch stopped: nothing kept against the
    # connection (turning it off is not a refusal), what it sent counted and named as
    # sent before the switch was acknowledged, never recalled.
    def _off_result(self, result, failure=None) -> dict:
        from harness.providers import chain

        failure = failure or (chain.turned_off_failure(self.route, disconnected=True)
                              if self.disconnected else chain.stopped_failure(self.route))
        disc = failure.code == chain.DISCONNECTED
        return {"status": "failed", "text": "", "usage": getattr(result, "usage", None) or {},
                "requests": int(getattr(result, "requests", 0) or 0),
                "request_usage": getattr(result, "request_usage", None) or [],
                "rate_limits": {}, "turn_id": getattr(result, "turn_id", "") or "",
                "context": dict(getattr(result, "context", None) or {}),
                "thread_id": self.thread_id, "failure": failure.view(),
                "turned_off": {"route": self.route, "runtime_ended": self._cut,
                               "requests_sent_before": int(getattr(result, "requests", 0) or 0),
                               "recalled": False,
                               **({"disconnected": True, "credentials_dropped": self.disconnected}
                                  if disc else {})},
                "runtime": dict(getattr(self.server, "boundary", {}) or {})}

    # Runs the turn on the runtime (the idle bound only on Codex and the Kimi Code CLI)
    # and keeps what the account showed (``_answered``, ``_remember*``); classifies the
    # failure for the runtime. A refused ChatGPT token is renewed once and the turn
    # continued within its request bound, its requests added.
    # Errors: Re-raises the runtime's exceptions unless the session was cut.
    def _turn(self, inputs, *, text, output_schema, effort, timeout, cancelled,
              max_requests=None, idle_seconds=None) -> dict:
        # Whether the turn must stop: the session was cut or the caller cancelled.
        def stop() -> bool:
            return self._cut or cancelled()

        started = time.time()
        # The idle bound (harness.subscription.idle_bound) on the runtimes whose
        # output shows the provider streaming: Codex and the Kimi Code CLI.
        # Claude Code keeps its own stream watchdog.
        idle = ({"idle_seconds": idle_seconds}
                if idle_seconds and self.provider not in (CLAUDE, GLM) else {})
        try:
            result = self.server.run_turn(self.thread_id, inputs, output_schema=output_schema,
                                          effort=effort, timeout=timeout, cancelled=stop,
                                          max_requests=max_requests, **idle)
        except Exception:
            if self._cut:
                return self._off_result(None)
            raise
        # A session the runtime had to make again before its first turn
        # (kimi_runtime ``moved``): the turn's and every later one's.
        moved = getattr(self.server, "moved", None)
        if isinstance(moved, dict) and moved.get(self.thread_id):
            self.thread_id = str(moved[self.thread_id])
        if self._cut:
            return self._off_result(result)
        self._answered(result, started)
        if self.provider in (CLAUDE, GLM):
            from harness.subscription import claude_runtime

            failure = claude_runtime.failure_of(result, self.provider)
            (self._remember_glm if self.provider == GLM else self._remember_claude)(result, failure)
            return {"status": result.status, "text": result.text, "usage": result.usage,
                    "requests": result.requests, "request_usage": result.request_usage,
                    "rate_limits": result.rate_limits, "turn_id": result.turn_id,
                    "thread_id": self.thread_id, "failure": failure.view() if failure else None,
                    "collection": dict(result.collection or {}),
                    "context": dict(result.context or {}),
                    "runtime": dict(getattr(self.server, "boundary", {}) or {})}
        if self.provider == COPILOT:
            from harness.subscription import copilot_runtime

            failure = copilot_runtime.failure_of(result)
            self._remember_copilot(result, failure)
            return {"status": result.status, "text": result.text, "usage": result.usage,
                    "requests": result.requests, "request_usage": result.request_usage,
                    "rate_limits": {}, "turn_id": result.turn_id, "thread_id": self.thread_id,
                    "failure": failure.view() if failure else None,
                    "collection": dict(result.collection or {}),
                    "context": dict(result.context or {}),
                    "runtime": dict(getattr(self.server, "boundary", {}) or {})}
        if self.provider == KIMI:
            from harness.subscription import kimi_runtime

            failure = kimi_runtime.failure_of(result)
            self._remember(result, failure)
            return {"status": result.status, "text": result.text, "usage": result.usage,
                    "requests": result.requests, "request_usage": result.request_usage,
                    "rate_limits": {}, "turn_id": result.turn_id, "thread_id": self.thread_id,
                    "failure": failure.view() if failure else None,
                    "collection": dict(result.collection or {}),
                    "context": dict(result.context or {}),
                    "runtime": dict(getattr(self.server, "boundary", {}) or {})}
        failure = (classify.classify(result.error, result.rate_limits)
                   if result.status != "completed" else None)
        if failure is not None and failure.kind == classify.AUTH and self.renewals == 0:
            self.renewals += 1
            try:
                self._restart_renewed()
            except openai_signin.AuthExpired as exc:
                failure = classify.Failure(classify.AUTH, str(exc), 401)
            except (openai_signin.AuthUnavailable, codex_runtime.RpcError, PlanSessionError,
                    codex_runtime.RuntimeUnavailable) as exc:
                failure = classify.Failure(classify.AMBIGUOUS, str(exc))
            else:
                # The continuation is part of this turn: inside its request
                # bound, and its requests counted with the ones before.
                left = None if max_requests is None else max_requests - result.requests
                if left is None or left > 0:
                    out = self.turn(text=CONTINUE_AFTER_RENEWAL, images=[],
                                    output_schema=output_schema, effort=effort, timeout=timeout,
                                    cancelled=cancelled, max_requests=left,
                                    idle_seconds=idle_seconds)
                    out["requests"] = int(out.get("requests") or 0) + result.requests
                    return out
                failure = classify.Failure(classify.BOUND, "stopped at the request bound of "
                                           f"{max_requests}", None, "haskapRequestBound")
        self._remember(result, failure)
        return {"status": result.status, "text": result.text, "usage": result.usage,
                "requests": result.requests, "request_usage": result.request_usage,
                "rate_limits": result.rate_limits,
                "turn_id": result.turn_id, "thread_id": self.thread_id,
                "failure": failure.view() if failure else None,
                "collection": dict(result.collection or {}),
                "context": dict(result.context or {}),
                "runtime": dict(getattr(self.server, "boundary", {}) or {})}

    # Requests the provider answered in a turn begun after the route's recorded usage
    # limit end that limit (``accounts.answered_after_limit``), even when the turn then
    # failed. A turn refused at a limit or a rate limit ends nothing.
    def _answered(self, result, started: float) -> None:
        from harness.providers import accounts

        completed = result.status == "completed"
        if not completed:
            if self.provider in (CLAUDE, GLM):
                from harness.subscription import claude_runtime

                failure = claude_runtime.failure_of(result, self.provider)
            elif self.provider == KIMI:
                from harness.subscription import kimi_runtime

                failure = kimi_runtime.failure_of(result)
            elif self.provider == COPILOT:
                from harness.subscription import copilot_runtime

                failure = copilot_runtime.failure_of(result)
            else:
                failure = classify.classify(result.error, result.rate_limits)
            if failure is not None and failure.kind in (classify.EXHAUSTED, classify.LIMITED,
                                                        classify.RATE_UNKNOWN):
                return
        try:
            accounts.answered_after_limit(
                self.route, started_at=started, requests=int(result.requests or 0),
                completed=completed, model=_model_id(self.model), turn_id=result.turn_id or "")
        except OSError:
            pass

    # What the ChatGPT account showed: the windows, a completed turn clearing its limit
    # and noting last use, else the refusal kept (``remember_refusal``). Kimi Code goes to
    # ``_remember_kimi``.
    def _remember(self, result, failure) -> None:
        if self.provider == KIMI:
            return self._remember_kimi(result, failure)
        _note_windows("chatgpt", result)
        try:
            # The plan as Codex names it with its usage windows (``rateLimits.planType``,
            # e.g. "pro"), when it names one: Sign in with ChatGPT's ID token for third-party
            # apps may carry none. Seen live (2026-11-19, the pinned Codex against
            # api.openai.com on the owner's sign-in): every field of Codex's snapshot was null,
            # planType too, so nothing is kept and the plan stays unnamed.
            plan = str((result.rate_limits or {}).get("planType") or "")[:40]
            if plan and plan != "unknown":
                store.update("openai", plan=plan)
            if result.status == "completed":
                store.update("openai", limit=None)
                self._used("chatgpt")
            else:
                self._remember_refusal("chatgpt", failure)
        except OSError:
            pass

    # ``remember_refusal`` for this session's model.
    def _remember_refusal(self, route: str, failure) -> None:
        remember_refusal(route, failure, self.model)

    # A turn the runtime completed: notes the connection's last use (``last_used``) and
    # ends a kept plan refusal of this model.
    def _used(self, route: str) -> None:
        from harness import providers
        from harness.providers import last_used

        a = providers.adapter(route)
        ref = self.model if "/" in (self.model or "") or a is None else f"{a.serves}/{self.model}"
        last_used.note(route, ref)
        if self.model:
            # The model answered: a refusal of it kept for the account's plan
            # (a person's Try again let this call find out) is over.
            from harness.providers import accounts

            accounts.clear_limit(route, model=_model_id(self.model))

    # What the Kimi account showed: the windows, a completed turn clearing its limit, a
    # refused sign-in kept as ended, and the refusal kept.
    def _remember_kimi(self, result, failure) -> None:
        from harness.subscription import kimi_signin

        _note_windows("kimi-code", result)
        try:
            if result.status == "completed":
                kimi_signin.update_account(limit=None)
                self._used("kimi-code")
            else:
                if failure is not None and failure.kind == classify.AUTH:
                    kimi_signin.update_account(state="expired")
                self._remember_refusal("kimi-code", failure)
        except OSError:
            pass

    # What the GitHub Copilot account showed: Haskap's own count of the turn, a completed turn
    # clearing its limit (and an ended sign-in), a refused sign-in kept as ended, and the
    # refusal kept.
    def _remember_copilot(self, result, failure) -> None:
        from harness.subscription import copilot_signin

        _note_windows("copilot", result)
        try:
            if result.status == "completed":
                ended = (copilot_signin.account() or {}).get("state") == "expired"
                copilot_signin.update_account(limit=None, **({"state": "connected"} if ended else {}))
                self._used("copilot")
            else:
                if failure is not None and failure.kind == classify.AUTH:
                    copilot_signin.update_account(state="expired")
                self._remember_refusal("copilot", failure)
        except OSError:
            pass

    # What the GLM Coding Plan showed: Haskap's own request count, a completed turn
    # dating the connection and clearing its refusals, an expired plan kept as
    # ``plan_expired`` and another refused key as ``rejected``, and the refusal kept.
    def _remember_glm(self, result, failure) -> None:
        from harness.subscription import glm_coding

        _note_windows("glm-coding", result)
        try:
            if result.status == "completed":
                # A completed turn is the first sign the key works: the
                # connection dates from it, and any refusal it had is over.
                first = not (glm_coding.account() or {}).get("connected_at")
                glm_coding.update_account(limit=None, state="connected",
                                          **({"connected_at": time.time()} if first else {}))
                self._used("glm-coding")
            elif failure is not None and failure.kind == classify.AUTH:
                # An expired plan (1309, 1314) is not a refused key: the key is
                # fine and the plan needs renewing, so it is kept as that.
                glm_coding.update_account(
                    state="plan_expired" if failure.code in ("zai_plan_expired",
                                                             "zai_enterprise_expired")
                    else "rejected")
                self._remember_refusal("glm-coding", failure)
            else:
                self._remember_refusal("glm-coding", failure)
        except OSError:
            pass

    # What the Claude account showed: the usage credits status Claude reported with the
    # last request, a completed turn clearing its limit (and an ended sign-in), a refused
    # sign-in kept as ended, and the refusal kept.
    def _remember_claude(self, result, failure) -> None:
        from harness.subscription import claude_signin

        _note_windows("claude-code", result)
        try:
            rate = result.rate_limits or {}
            if rate:
                claude_signin.update_account(extra_usage={
                    "status": str(rate.get("overageStatus") or ""),
                    "in_use": bool(rate.get("isUsingOverage")),
                    "reason": str(rate.get("overageDisabledReason") or ""), "at": time.time()})
            if result.status == "completed":
                # A completed turn shows the sign-in works: an ended one is over.
                ended = (claude_signin.account() or {}).get("state") == "expired"
                claude_signin.update_account(limit=None, **({"state": "connected"} if ended else {}))
                self._used("claude-code")
            else:
                if failure is not None and failure.kind == classify.AUTH:
                    claude_signin.update_account(state="expired")
                self._remember_refusal("claude-code", failure)
        except OSError:
            pass

    # Whether ``p`` (symlinks resolved) is inside one of ``roots``.
    def _inside(self, p: Path) -> bool:
        p = Path(os.path.realpath(p))
        return any(p == r or r in p.parents for r in (Path(os.path.realpath(x)) for x in self.roots))

    # Unregisters from the connection's switch and closes the runtime.
    def close(self) -> None:
        if self._cut_token:
            from harness.runtime import switchgate

            switchgate.local().unregister(self._cut_token)
            self._cut_token = ""
        if self.server is not None:
            self.server.close()
            self.server = None


# Records the usage windows the runtime reported with this turn and Haskap's own count
# of its requests and tokens (``usage_windows.note``). Errors are ignored; never a
# reason to stop or send anything.
def _note_windows(route: str, result) -> None:
    from harness.providers import usage_windows

    u = getattr(result, "usage", None)
    known = isinstance(u, dict) and bool(u)
    try:
        usage_windows.note(route, getattr(result, "rate_limits", None) or {},
                           requests=int(getattr(result, "requests", 0) or 0),
                           input_tokens=int(u.get("inputTokens") or 0) if known else None,
                           output_tokens=int(u.get("outputTokens") or 0) if known else None)
    except (OSError, ValueError, TypeError):
        pass


# Keeps a call that did not complete in the route's records: a plan refusal of the
# model (``accounts.PLAN_REFUSALS``) for that model and account; a usage or rate limit
# by ``accounts.record_limit`` (the provider's reset time, else refused tries counted);
# any other failure ends the route's one attempt a Try again allowed; every failure but
# a plan refusal also ends the model's. A refused sign-in or key is never a limit.
# Inputs: ``key_mode`` marks a Kimi Code call made with the membership key.
def remember_refusal(route: str, failure, model: str, *, key_mode: bool | None = None) -> None:
    from harness.providers import accounts

    if failure is None:
        return
    plan = failure.kind == classify.UNSUPPORTED and accounts.record_plan_refusal(
        route, model=model, kind=failure.kind, label=failure.label, code=failure.code,
        detail=failure.detail, key_mode=key_mode) is not None
    if failure.kind in (classify.EXHAUSTED, classify.LIMITED, classify.RATE_UNKNOWN):
        accounts.record_limit(route, kind=failure.kind, label=failure.label,
                              reset_at=failure.reset_at, model=model, key_mode=key_mode,
                              code=failure.code if route != "chatgpt" else "")
    else:
        accounts.end_attempt(route, key_mode=key_mode)
    if not plan and model:
        accounts.end_attempt(route, key_mode=key_mode, model=_model_id(model))


# A model id as a connection's records key it (``kimi-code/k3`` becomes ``k3``).
def _model_id(model: str) -> str:
    return str(model or "").split("/", 1)[-1]


# ------------------------------------------------------------------ the broker

# How long a stopping broker waits for the outcomes it was told to finish
# being kept (a record write under the accounts lock).
OUTCOME_GRACE = 15.0


# Serves plan sessions to one sandboxed run, from outside it, on a 0600 Unix socket,
# from construction until ``stop``. Holds the per-run key, the (provider, model) pairs
# a session may open, the providers search may be granted on, the shared search
# budget and strict flag (set by the supervisor), the key fingerprints whose call
# outcomes it keeps, and the connections refused at start. A Disconnect while the run
# goes on drops that connection's sessions and key records (``drop``).
class Broker:
    # Binds the socket (0600), registers ``drop`` with the switch gate and starts serving.
    # Inputs: ``key`` is the per-run key every request must carry; ``allowed`` the
    #   (provider, model) pairs a session may open (default: ``provider`` with ``models``);
    #   ``key_fingerprints`` the keys whose call outcomes are kept; ``search`` the
    #   providers a session may be granted search on.
    # Errors: OSError through ``bind``.
    def __init__(self, socket_path: Path, private_tmp: Path, roots: list[Path], *,
                 key: str, models: set[str], provider: str = "openai",
                 allowed: set[tuple[str, str]] | None = None,
                 key_fingerprints: dict[str, str] | None = None,
                 search: set[str] | None = None):
        self.path, self.private_tmp = Path(socket_path), Path(private_tmp)
        # The runtimes (``PROVIDERS``) a session of this run may be granted web
        # search on: decided by the supervisor from the run's definition and
        # the connections now (harness.research.routes.broker_grants), never
        # by what the run asks. A session asking for more is refused.
        self.search = set(search or ())
        # The run's searches left, shared by every session this broker opens
        # with search (``harness.research.helper_search.SearchCounter``): set
        # by the supervisor from the run's limit and what the runs it
        # continues used (``search_usage.before``); None: each session's own
        # allowance alone.
        self.search_budget = None
        # Strict search limits for every session of this run that searches
        # (``routes.strict_of``), set by the supervisor from the run's
        # definition: never weakened by what the run asks.
        self.search_strict = False
        # The keys the run's calls are sent with (each API key, and Kimi Code's
        # membership key where that way is used), by route, as fingerprints: the
        # outcome of such a call is kept only for the key the run started with.
        self.key_fingerprints = dict(key_fingerprints or {})
        self.roots = [Path(r) for r in roots]
        self.key, self.models, self.provider = key, set(models), provider
        # (provider, model) a session may be opened for: the team's plan
        # models on the plan's runtime, and its Kimi Code models on the Kimi
        # Code CLI when the run uses Kimi sign-in.
        self.allowed = set(allowed) if allowed is not None else {
            (provider, m) for m in self.models}
        # Subscription connections that could not run when the run started,
        # by route, with why: kept in every snapshot of the connections.
        self.refusals: dict[str, str] = {}
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(8)
        self._stop = False
        # Requests accepted and not yet known to be anything but a call's outcome
        # being kept: ``stop`` waits for them (``OUTCOME_GRACE``), so a refusal
        # the run told about is on the record before the supervisor ends, even
        # when the run stopped waiting for the answer.
        self._pending = 0
        self._pending_cv = threading.Condition()
        # A connection disconnected while the run goes on: the sessions this
        # broker would open on it and the key records it would keep for it
        # are dropped before the disconnection is acknowledged
        # (harness.runtime.switchgate).
        from harness.runtime import switchgate

        self._hold = switchgate.local().hold(self.drop)
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True).start()

    # ``route`` was disconnected: no session is opened on it again by this broker, no
    # search granted on it, and no outcome kept for its key.
    def drop(self, route: str) -> None:
        providers_on = {p for p, r in ROUTE_OF.items() if r == route}
        self.allowed = {(p, m) for p, m in self.allowed if p not in providers_on}
        self.search -= providers_on
        self.key_fingerprints.pop(route, None)
        self.refusals[route] = "disconnected in Model providers"

    # Accept loop: each connection on a thread of its own, counted as pending until it is
    # known not to be a call outcome.
    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if not self._conns.add(conn):
                return                          # stopped: conn is closed
            with self._pending_cv:
                self._pending += 1
            threading.Thread(target=self._conns.serving(self._one), args=(conn,),
                             daemon=True).start()

    # Marks one accepted request as no longer pending for ``stop``.
    def _settled(self, counted: list[bool]) -> None:
        if counted and counted[0]:
            counted[0] = False
            with self._pending_cv:
                self._pending -= 1
                self._pending_cv.notify_all()

    # Keeps the outcome of a call the run made with a key it started with: on an API key,
    # by ``accounts.api_outcome``; with Kimi Code's membership key, a completed call
    # ending its limits, a refused key recorded as rejected, and a refusal kept by
    # ``remember_refusal``. Nothing for a key replaced or removed since.
    # Returns: True when kept.
    def key_outcome(self, route: str, outcome: str, failure: dict | None, model: str) -> bool:
        fp = self.key_fingerprints.get(route)
        if not fp:
            return False
        from harness.providers import accounts, api_limits
        from harness.runtime import provider_keys
        from harness.subscription import kimi_key

        if route in api_limits.ROUTES:
            if api_limits.fingerprint(route) != fp or outcome not in ("completed", "failed"):
                return False
            try:
                accounts.api_outcome(route, model, completed=outcome == "completed",
                                     failure=(classify.Failure.from_view(failure)
                                              if outcome == "failed" else None), fp=fp)
            except OSError:
                return False
            return True
        if route != "kimi-code":
            return False

        if kimi_key.fingerprint() != fp:
            return False
        try:
            if outcome == "completed":
                accounts.clear_limit(route, key_mode=True)
                if model:
                    accounts.clear_limit(route, key_mode=True, model=_model_id(model))
            elif outcome == "failed":
                f = classify.Failure.from_view(failure)
                if f.kind == classify.AUTH:
                    provider_keys.record_rejection(route, "in a run")
                remember_refusal(route, f, model, key_mode=True)
            else:
                return False
        except OSError:
            return False
        return True

    # The run's ``/tmp/haskap-tools-*.sock`` path as seen outside the sandbox, or None for
    # none.
    # Errors: PlanSessionError for any other path.
    def _tools_socket(self, inside: str) -> Path | None:
        if not inside:
            return None
        p = Path(inside)
        if sys.platform == "darwin" and os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "1":
            if p.parent.resolve() == self.private_tmp.resolve() and TOOLS_SOCKET.fullmatch(p.name):
                return p
        if p.parent != Path("/tmp") or not TOOLS_SOCKET.match(p.name):
            raise PlanSessionError(classify.Failure(
                classify.REFUSED, "refused: a tool server must be a socket in the run's /tmp"))
        return self.private_tmp / p.name

    # Serves one connection by its first line's ``op``, every request checked against the
    # run's key: ``routes`` (the connections now, with the start refusals), ``key_outcome``
    # (keep a key call's outcome), ``slot`` (hold an account place until ``release`` or
    # the connection ends), or ``open`` (a session, checked against ``allowed`` and
    # ``search``), then ``turn`` (each on a thread of its own), ``interrupt`` and ``close``
    # lines. Malformed input ends the connection; the session is closed at the end.
    def _one(self, conn: socket.socket) -> None:
        f = conn.makefile("rw", encoding="utf-8")
        lock = threading.Lock()

        # Writes one JSON line to the connection under its lock.
        def send(obj: dict) -> None:
            with lock:
                f.write(json.dumps(obj) + "\n")
                f.flush()

        s: Session | None = None
        counted = [True]
        try:
            first = json.loads(f.readline() or "{}")
            if first.get("op") != "key_outcome":
                self._settled(counted)
            import hmac

            if first.get("op") == "routes":
                # The connections as they are now, read out here where the run's
                # records and its disconnection markers are: the one thing a
                # sandboxed run cannot see for itself (harness.agents.chain).
                if not hmac.compare_digest(str(first.get("key") or ""), self.key):
                    send({"routes": None})
                    return
                from harness.providers import chain

                send({"routes": chain.with_refusals(chain.snapshot(first.get("ids") or None),
                                                    self.refusals)})
                return

            if first.get("op") == "key_outcome":
                # What a call on a membership key came to, told by the run (its sandbox
                # cannot write the records): kept here, for the key the run began with.
                ok = hmac.compare_digest(str(first.get("key") or ""), self.key) and self.key_outcome(
                    str(first.get("route") or ""), str(first.get("outcome") or ""),
                    first.get("failure") if isinstance(first.get("failure"), dict) else None,
                    str(first.get("model") or ""))
                self._settled(counted)
                send({"ok": bool(ok)})
                return

            if first.get("op") == "slot":
                # A place on a subscription account, across runs on this computer
                # (harness.subscription.account_slots), taken out here where the
                # state folder is: held while the run keeps this connection open.
                provider = str(first.get("provider") or "")
                if not hmac.compare_digest(str(first.get("key") or ""), self.key) \
                        or provider not in PROVIDERS:
                    send({"held": False, "refused": True, "holders": []})
                    return
                from harness.subscription import account_slots

                n = account_slots.cap(_plan_places())
                account = account_slots.account_of(provider)
                run_id = re.sub(r"[^A-Za-z0-9_.-]", "", str(first.get("run_id") or ""))[:80]
                slot = account_slots.try_local(account, n, {"run_id": run_id})
                if slot is None:
                    send({"held": False, "holders": account_slots.holders(account, n)})
                    return
                try:
                    send({"held": True})
                    # Until the run gives it back or its connection ends.
                    while (line := f.readline()) and json.loads(line).get("op") != "release":
                        pass
                finally:
                    slot.release()
                return

            refused = ("a session starts with open" if first.get("op") != "open" else
                       "refused: not this run's orchestrator"
                       if not hmac.compare_digest(str(first.get("key") or ""), self.key) else
                       f"refused: {first.get('model')!r} is not a plan model of this run's team"
                       if (first.get("provider"), first.get("model")) not in self.allowed else
                       "refused: web search was not granted to this run on "
                       f"{first.get('provider')!r}"
                       if first.get("search") and first.get("provider") not in self.search else
                       "")
            if refused:
                send({"ready": False, "failure": classify.Failure(classify.REFUSED, refused).view()})
                return
            try:
                s = Session(provider=str(first.get("provider") or ""),
                            model=str(first.get("model") or ""),
                            instructions=str(first.get("instructions") or "")[:MAX_TEXT],
                            tools_socket=self._tools_socket(str(first.get("tools_socket") or "")),
                            roots=self.roots,
                            max_steps=int(first["max_steps"]) if str(
                                first.get("max_steps") or "").isdigit() else None,
                            workspace=_workspace(first.get("workspace")),
                            search=bool(first.get("search")),
                            search_cap=int(first["search_cap"]) if str(
                                first.get("search_cap") or "").isdigit() else None,
                            search_budget=self.search_budget,
                            search_mode=str(first.get("search_mode") or ""),
                            search_strict=self.search_strict or first.get("search_strict") is True,
                            context=str(first.get("context") or ""))
                s.on_item = lambda item: send({"item": item})
                s.on_started = lambda item: send({"started": item})
                gen = first.get("resume_generation")
                opened = s.open(str(first.get("resume_thread") or ""),
                                gen if isinstance(gen, int) and not isinstance(gen, bool) else None)
            except PlanSessionError as exc:
                send({"ready": False, "failure": exc.failure.view()})
                return
            send({"ready": True, **opened})
            cancel = threading.Event()
            for line in f:
                req = json.loads(line)
                op = req.get("op")
                if op == "close":
                    return
                if op == "interrupt":
                    cancel.set()
                    continue
                if op != "turn":
                    continue
                cancel.clear()
                done = {}

                # Runs one requested turn on the session and sends its result (a session error as a
                # failed result).
                def run(req=req, done=done):
                    try:
                        bound = req.get("max_requests")
                        idle = req.get("idle_seconds")
                        done["out"] = s.turn(text=str(req.get("text") or ""),
                                             images=[str(i) for i in req.get("images") or []],
                                             output_schema=req.get("output_schema"),
                                             effort=req.get("effort") or None,
                                             timeout=float(req.get("timeout") or 5400),
                                             cancelled=cancel.is_set,
                                             max_requests=int(bound) if bound else None,
                                             idle_seconds=float(idle) if isinstance(
                                                 idle, int | float) and idle > 0 else None)
                    except PlanSessionError as exc:
                        done["out"] = {"status": "failed", "failure": exc.failure.view()}
                    send({"done": done["out"]})

                threading.Thread(target=run, daemon=True).start()
        except (OSError, ValueError):
            return
        finally:
            self._settled(counted)
            if s is not None:
                s.close()
            try:
                conn.close()
            except OSError:
                pass

    # Stops serving (ending the accept loop), removes the socket, waits up to
    # ``OUTCOME_GRACE`` for call outcomes still being kept, then ends the connections still
    # open (harness.runtime.served).
    def stop(self) -> None:
        self._stop = True
        from harness.runtime import served, switchgate

        switchgate.local().unhold(self._hold)
        try:
            served.close(self.sock)
        finally:
            self.path.unlink(missing_ok=True)
        # A call's outcome being kept is finished first: the run may have stopped
        # waiting for the answer (``report_key_outcome``), and the record would be
        # lost with this process.
        with self._pending_cv:
            self._pending_cv.wait_for(lambda: self._pending <= 0, timeout=OUTCOME_GRACE)
        self._conns.end()


# A session served by the run's broker over its socket; the same calls as ``Session``.
class RemoteSession:
    # Connects to the broker's socket at ``path``.
    # Errors: OSError through ``connect``.
    def __init__(self, path: str):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self.f = self.sock.makefile("rw", encoding="utf-8")
        self.on_item = None
        self.on_started = None
        self.thread_id = ""
        self._wlock = threading.Lock()

    # Writes one JSON line under the write lock.
    def _send(self, obj: dict) -> None:
        with self._wlock:
            self.f.write(json.dumps(obj) + "\n")
            self.f.flush()

    # Asks the broker to open a session (the ``open`` line).
    # Returns: {"thread_id", "resumed", "generation", "stale_thread", "search_withdrawn"?}.
    # Errors: PlanSessionError with the broker's failure when it did not open.
    def open_remote(self, **first) -> dict:
        self._send({"op": "open", **first})
        ready = json.loads(self.f.readline() or "{}")
        if not ready.get("ready"):
            f = ready.get("failure") or {"detail": "the plan session did not start"}
            raise PlanSessionError(classify.Failure.from_view(f))
        self.thread_id = ready.get("thread_id", "")
        return {"thread_id": self.thread_id, "resumed": bool(ready.get("resumed")),
                "generation": ready.get("generation"), "stale_thread": bool(ready.get("stale_thread")),
                **({"search_withdrawn": str(ready["search_withdrawn"])}
                   if ready.get("search_withdrawn") else {})}

    # One turn through the broker: items and started items go to the callbacks as they
    # arrive, and ``cancelled()`` sends an interrupt (so the broker ends the turn and
    # answers with what it did).
    # Returns: The broker's ``done`` result, or a failed AMBIGUOUS result when the
    #   connection ends.
    def turn(self, *, text: str, images: list[str], output_schema: dict | None,
             effort: str | None = None, timeout: float = 5400, cancelled=lambda: False,
             max_requests: int | None = None, idle_seconds: float | None = None) -> dict:
        self._send({"op": "turn", "text": text, "images": images, "output_schema": output_schema,
                    "effort": effort, "timeout": timeout, "max_requests": max_requests,
                    "idle_seconds": idle_seconds})
        # A cancelled call (the run stopped) interrupts the turn in the broker,
        # which ends it and answers with what it did (its requests, usage and
        # where it ran) instead of the run giving up waiting and the turn
        # going on, unrecorded, until the broker is closed.
        finished = threading.Event()

        # Sends one interrupt once ``cancelled()`` is true, until the turn finishes.
        def watch() -> None:
            while not finished.wait(0.1):
                if cancelled():
                    self.interrupt()
                    return

        threading.Thread(target=watch, daemon=True).start()
        try:
            while True:
                line = self.f.readline()
                if not line:
                    return {"status": "failed", "failure": classify.Failure(
                        classify.AMBIGUOUS, "the plan session ended").view()}
                msg = json.loads(line)
                if "item" in msg:
                    if self.on_item is not None:
                        self.on_item(msg["item"])
                elif "started" in msg:
                    if self.on_started is not None:
                        self.on_started(msg["started"])
                elif "done" in msg:
                    return msg["done"]
        finally:
            finished.set()

    # Sends ``interrupt``; a closed connection is ignored.
    def interrupt(self) -> None:
        try:
            self._send({"op": "interrupt"})
        except OSError:
            pass

    # Sends ``close`` and closes the socket; errors are ignored.
    def close(self) -> None:
        try:
            self._send({"op": "close"})
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# The connections as the run's supervisor reads them now (the broker's ``routes``
# request): how a running sandboxed run learns of a Disconnect, a replaced key or a
# recorded limit since it started.
# Returns: The routes dict, or None without a broker or an answer.
def remote_routes(ids=None) -> dict | None:
    path = os.environ.get(SOCKET_ENV)
    if not path:
        return None
    from harness.runtime.credentials import secret_for

    key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5)
        sock.connect(path)
        f = sock.makefile("rw", encoding="utf-8")
        f.write(json.dumps({"op": "routes", "key": key, "ids": list(ids) if ids else None}) + "\n")
        f.flush()
        reply = json.loads(f.readline() or "{}")
    except (OSError, ValueError):
        return None
    finally:
        sock.close()
    routes = reply.get("routes")
    return routes if isinstance(routes, dict) else None


# Tells the run's supervisor what a call on a key came to (``completed``, or ``failed``
# with the failure's view), so it is kept where the sandbox cannot (``Broker.key_outcome``).
# Returns: True when kept; False without a broker or an answer.
def report_key_outcome(route: str, outcome: str, failure: dict | None = None, model: str = "") -> bool:
    path = os.environ.get(SOCKET_ENV)
    if not path:
        return False
    from harness.runtime.credentials import secret_for

    key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5)
        sock.connect(path)
        f = sock.makefile("rw", encoding="utf-8")
        f.write(json.dumps({"op": "key_outcome", "key": key, "route": route, "outcome": outcome,
                            "failure": failure, "model": model}) + "\n")
        f.flush()
        return bool(json.loads(f.readline() or "{}").get("ok"))
    except (OSError, ValueError):
        return False
    finally:
        sock.close()


# The workspace a run names for its session: an existing directory by absolute path,
# or None. Only its name is used.
def _workspace(given) -> Path | None:
    if not isinstance(given, str) or not given or len(given) > 4096 or not os.path.isabs(given):
        return None
    return Path(given) if os.path.isdir(given) else None


# An open session for this process: through the run's broker inside a sandbox
# (``SOCKET_ENV`` set, with the run's key), in this process otherwise.
# Returns: (session, opened) where opened is ``open``'s answer.
# Errors: PlanSessionError; a local session is closed before any error is re-raised.
def session(*, provider: str, model: str, instructions: str, tools_socket: Path | None,
            resume_thread: str = "", roots: list[Path] | None = None,
            max_steps: int | None = None, resume_generation: int | None = None,
            workspace: Path | None = None, search: bool = False,
            search_cap: int | None = None, search_budget=None, search_mode: str = "",
            search_strict: bool = False, context: str = ""):
    path = os.environ.get(SOCKET_ENV)
    if path:
        from harness.runtime.credentials import secret_for

        rs = RemoteSession(path)
        # The CLI moves it out of os.environ with the other credentials;
        # read back from that private store.
        key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
        opened = rs.open_remote(key=key, provider=provider, model=model,
                                instructions=instructions,
                                tools_socket=str(tools_socket or ""), resume_thread=resume_thread,
                                max_steps=max_steps, resume_generation=resume_generation,
                                workspace=str(workspace or ""), search=bool(search),
                                search_cap=search_cap,
                                **({"search_mode": search_mode} if search_mode else {}),
                                **({"search_strict": True} if search_strict else {}),
                                **({"context": context} if context else {}))
        return rs, opened
    s = Session(provider=provider, model=model, instructions=instructions,
                tools_socket=tools_socket, roots=roots, max_steps=max_steps,
                workspace=workspace, search=search, search_cap=search_cap,
                search_budget=search_budget, search_mode=search_mode,
                search_strict=search_strict, context=context)
    try:
        opened = s.open(resume_thread, resume_generation)
    except BaseException:
        s.close()
        raise
    return s, opened


# ------------------------------------------------------------------ the supervisor

# For the run's supervisor, before the sandbox starts: the subscription connections
# the agents' chains name, checked against the accounts now, and a factory for the
# broker. A definition without agents' chains gets nothing.
# Inputs: ``settled`` are agents a resume makes no request for, whose connections are
#   not required.
# Returns: (env for the run, refusal or "", start(private_tmp, roots) or None).
def supervise(definition: dict | None, config, config_path,
              settled: frozenset = frozenset()) -> tuple[dict, str, object]:
    from harness.agents import chain

    if definition is None or not chain.chain_mode(definition):
        return {}, "", None
    return _supervise_chains(definition, settled)


# The keys a run's calls will be sent with, as fingerprints: each API key and, when
# Kimi Code is reached by its membership key (``via`` ``key``), that key.
def _key_fingerprints(via: str) -> dict[str, str]:
    from harness.providers import api_limits

    out = {r: fp for r in api_limits.ROUTES if (fp := api_limits.fingerprint(r))}
    if via != "key":
        return out
    from harness.subscription import kimi_key

    fp = kimi_key.fingerprint()
    return {**out, "kimi-code": fp} if fp else out


# Why a subscription connection cannot run a session now (a ``route_policy``
# restriction on its runtime way in, its runtime not installed, or its sign-in or key
# record), or "". Kept as its English with its saying (language.kept): the run, its chain
# (``chain.with_refusals`` reads its words) and the logs read the English; the page says it
# in the person's language (language.shown).
def _route_refusal(route: str) -> str:
    from harness.providers import route_policy

    if why := route_policy.reason(route, "runtime"):
        return why
    if route == "chatgpt":
        from harness.subscription import native_codex

        if native_codex.enabled():
            return "" if native_codex.installed() is not None else kept(saying(
                "the verified native Codex {version} runtime is not installed on this Mac",
                version=native_codex.VERSION))
        from harness.runtime import toolchains

        return "" if toolchains.codex() is not None else kept(saying(
            "the Codex runtime is not installed on the execution computer"))
    if route == "claude-code":
        from harness.subscription import claude_signin

        return claude_signin.run_refusal() or ""
    if route == "glm-coding":
        from harness.subscription import glm_coding

        return glm_coding.run_refusal() or ""
    if route == "kimi-code":
        from harness.subscription import kimi_signin

        return (kimi_signin.run_refusal() or "") if kimi_signin.via() == "signin" else ""
    if route == "copilot":
        from harness.subscription import copilot_signin

        return copilot_signin.run_refusal() or ""
    return ""


# ``supervise`` for a definition whose agents carry chains: every subscription
# connection any chain entry names is served (a call may move to one); a connection
# that cannot run now is marked in the snapshot handed to the run instead of ending
# it, unless an agent is left with no entry that can run (then refused with the
# reason). Also refuses a run whose task needs search it cannot do, and works out the
# sessions, search grants, accounts and environment the broker and run get.
# Returns: (env, refusal or "", start factory or None).
def _supervise_chains(definition: dict,
                      settled: frozenset = frozenset()) -> tuple[dict, str, object]:
    import secrets

    from harness.agents import chain
    from harness.subscription import kimi_signin, policy

    chains = chain.chains_of(definition["parameters"])
    refusals: dict[str, str] = {}
    for route in sorted({e.route for c in chains.values() for e in c.entries
                         if chain.kind_of(e.route) == "subscription"}):
        why = _route_refusal(route)
        if why:
            refusals[route] = why
    snap = chain.with_refusals(chain.snapshot(), refusals)
    problems = []
    for aid in sorted(chains):
        c = chains[aid]
        if aid in settled:
            continue                # a resume answers its calls from the records
        # A connection at a limit still counts: the call finds that out and
        # moves on or pauses there.
        rows = [snap.get(e.route) or {} for e in c.entries]
        if not any(r.get("state") in ("ready", "limited") for r in rows):
            problems.append(
                f"{c.name} ({aid}) has no model that can run now: "
                + "; ".join(r.get("reason") or f"{e.route} is not connected"
                            for r, e in zip(rows, c.entries, strict=True)))
    if problems:
        return {}, "; ".join(problems), None
    usable = {r for r in {e.route for c in chains.values() for e in c.entries}
              if chain.kind_of(r) == "subscription" and r not in refusals
              and (snap.get(r) or {}).get("state") != "not_connected"}
    plan_roles = sorted({(c.role, e.model) for c in chains.values() for e in c.entries
                         if e.route in usable})
    models = {policy.plan_model(m) for _, m in plan_roles}
    # The sessions the broker may start: each subscription entry's model on
    # its connection's own runtime (``Adapter.session``), by the id that
    # runtime is given; Kimi Code's only on its sign-in.
    allowed: set[tuple[str, str]] = set()
    accounts: dict[str, str] = {}
    for c in chains.values():
        for e in c.entries:
            a = providers.adapter(e.route)
            if e.route not in usable or a is None or not a.session:
                continue
            if e.route == "kimi-code":
                if kimi_signin.via() == "signin":
                    allowed.add((KIMI, e.model))
            elif providers.split(e.model)[0] == a.serves:
                allowed.add((a.session, policy.plan_model(e.model)))
    # Web search (harness.research.routes): a run whose task needs it and that
    # cannot search is refused here, before anything starts; otherwise the
    # runtimes it may search on, and the selected search connection's helper
    # sessions, are what the broker may grant.
    from harness.providers.search import routes as search_routes

    searching = search_routes.start_refusal(definition["parameters"])
    if searching:
        return {}, searching, None
    search_on, helpers = search_routes.broker_grants(definition["parameters"], usable={
        r for r in usable} | {r for r in search_routes.SUBSCRIPTION_ROUTES
                              if r not in refusals and (snap.get(r) or {}).get("state")
                              == "ready"})
    allowed |= helpers
    for p_, _m in helpers:
        usable.add(search_routes.CONNECTION_OF[p_])
    if "claude-code" in usable:
        from harness.subscription import claude_signin

        accounts[CLAUDE] = str((claude_signin.account() or {}).get("org") or "")
    if "glm-coding" in usable:
        from harness.subscription import glm_coding

        accounts[GLM] = glm_coding.fingerprint()
    via = kimi_signin.via() if "kimi-code" in usable else ""
    env = {chain.CHAIN_ROUTES_ENV: json.dumps(snap), ROLES_ENV: json.dumps(plan_roles),
           kimi_signin.VIA_ENV: via, ACCOUNTS_ENV: json.dumps(accounts),
           search_routes.GRANTS_ENV: json.dumps(sorted(search_on))}
    # The search refusals in force now (harness.research.refusals): the run,
    # which cannot read this machine's state, says them as every page does.
    from harness.providers.search import refusals as search_refusals

    env[search_refusals.ENV] = json.dumps(search_refusals.all_current())
    # Started even for a team on API routes alone: the broker is also how the
    # running sandboxed team learns what the supervisor sees of its connections
    # now (``remote_routes``), which a disconnection or a replaced key changes.
    key = secrets.token_urlsafe(32)
    env.update({SOCKET_ENV: "/tmp/" + SOCKET_NAME, KEY_ENV: key})
    key_fps = _key_fingerprints(via)

    # Builds the run's Broker in ``private_tmp`` with the start refusals and, when search
    # is granted, the run's shared search budget (less ``searched`` by earlier runs) and
    # strict flag.
    def start(private_tmp: Path, roots: list[Path], *, searched: int = 0):
        b = Broker(Path(private_tmp) / SOCKET_NAME, Path(private_tmp), roots, key=key,
                   models=models, allowed=allowed, key_fingerprints=key_fps, search=search_on)
        b.refusals = dict(refusals)
        if search_on:
            # The run's searches, shared by its sessions; ``searched``: those
            # the runs it continues used (``search_usage.before``).
            from harness.providers.search.helper_search import SearchCounter

            b.search_budget = SearchCounter(limit=search_routes.search_limit(
                definition["parameters"]), used=max(0, int(searched or 0)))
            b.search_strict = search_routes.strict_of(definition["parameters"])
        return b

    return env, "", start
