# harness/subscription/broker.py
# Purpose: Opens plan-runtime sessions (Codex, Claude Code, the Kimi Code CLI, the GitHub Copilot CLI) in this process, outside any sandbox, where the credentials are.
# Used by: harness.entries.rehost, harness.haskap_agents.hosting, harness.host.cli,
#   harness.providers.search.helper_search, harness.runtime.proxy; tests.
# Each plan runtime holds or reaches a credential (Codex the ChatGPT access token,
# Claude Code and the Kimi Code CLI their own sign-ins, Claude Code on the GLM Coding
# Plan the Z.ai key), so it runs here, never inside a sandbox of what asks for it.
# A session reads what its runtime needs (the ChatGPT token, renewed first when about to
# expire; the GLM key) and gives it to the runtime's environment only; refuses a session
# on a connection ``route_policy`` restricts, turned off or disconnected (``switchgate``),
# or from before a Disconnect; and on a refused ChatGPT token renews the sign-in once,
# restarts Codex and resumes the same thread.

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from harness import providers
from harness.paths import codex_home, is_loopback, local_only
from harness.runtime import file_lock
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
# Sign in with Google (Antigravity): the pinned Antigravity CLI with its own sign-in
# (harness.subscription.antigravity_runtime).
ANTIGRAVITY = "antigravity"
PROVIDERS = ("openai", KIMI, CLAUDE, GLM, COPILOT, ANTIGRAVITY)
# The connection (``harness.providers``) each plan provider's sessions run on:
# the one whose Use this connection switch admits them (``Adapter.session``).
ROUTE_OF = providers.sessions()

MAX_TEXT = 2_000_000
CONTINUE_AFTER_RENEWAL = ("The connection was renewed. Continue the task from where you "
                          "stopped; your earlier tool results are above.")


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
    #   ``together``: its model may ask for several tools in one reply (Haskap's own agents: codex_runtime).
    # Errors: PlanSessionError for a provider not in ``PROVIDERS``.
    def __init__(self, *, provider: str, model: str, instructions: str,
                 tools_socket: Path | None, roots: list[Path] | None = None,
                 max_steps: int | None = None, workspace: Path | None = None,
                 search: bool = False, search_cap: int | None = None, search_budget=None,
                 search_mode: str = "", search_strict: bool = False, context: str = "",
                 together: bool = False):
        self.together = together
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
        # Web search granted to this session (harness.providers.search.routes): the
        # runtime's own search tool, and nothing else of its own, is enabled;
        # ``search_cap`` the most searches it may make, where the runtime
        # takes a cap.
        self.search = bool(search)
        from harness.subscription.search_cap import cap_of

        self.search_cap = cap_of(search_cap)
        # The run's searches left, shared by every session of the run, which
        # each search of this one takes from as it is allowed
        # (``search_cap.Allowance``): the run's own counter.
        self.search_budget = search_budget if search else None
        # Codex's search: its cached index, or live pages (``codex_runtime.
        # SEARCH_MODES``) for a run whose research must have current evidence.
        self.search_mode = search_mode if search_mode in codex_runtime.SEARCH_MODES else ""
        # Strict search limits (the grant's ``search_strict``): on
        # Codex and the Kimi Code CLI, search only once their hook answered a
        # check, turned off once it fails open (``search_gate_check``).
        self.search_strict = bool(search_strict) and self.search
        self.tools_socket, self.roots = tools_socket, [Path(r) for r in roots or []]
        # Where the role's tools work (the repository or its worktree): Claude
        # Code and the GitHub Copilot CLI run their session in an empty
        # directory at that path, so the working directory they tell the model
        # is the repository's (``shown_folder``; the other runtimes tell it
        # none). A name only: nothing of it is given to the runtime.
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
        elif provider == ANTIGRAVITY:
            from harness.paths import antigravity_home

            self.home = antigravity_home()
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
        # the call's record.
        if hasattr(server, "on_started"):
            server.on_started = lambda item: self.on_started(item) if self.on_started else None

    # ---- runtime

    # Passes each runtime item to ``on_item``; first, a failed web search is kept as the
    # route's refusal and one with hits confirms the route can search
    # (``harness.providers.search.refusals``), here, outside the run's sandbox.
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
            search=self.search, search_cap=self.search_cap, search_budget=self.search_budget,
            context=self.context, workspace=self.workspace))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except OSError as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.AMBIGUOUS, str(exc))) from exc

    # Starts the pinned Antigravity CLI with the Google sign-in it holds (the CLI keeps and renews
    # it; Haskap never holds its credential).
    # Errors: PlanSessionError for a refusal (``antigravity_signin.run_refusal``) or a start failure.
    def _start_antigravity(self) -> None:
        from harness.subscription import antigravity_runtime, antigravity_signin

        refusal = antigravity_signin.run_refusal()
        if refusal:
            kind = classify.AUTH if "sign" in refusal.lower() else classify.ROLE
            raise PlanSessionError(classify.Failure(kind, refusal))
        self._adopt(antigravity_runtime.AntigravityRuntime(
            instructions=self.instructions, tools_socket=self.tools_socket, on_item=self._item,
            context=self.context))
        try:
            self.server.start()
        except codex_runtime.RuntimeUnavailable as exc:
            self.server.close()
            raise PlanSessionError(classify.Failure(classify.ROLE, str(exc))) from exc
        except (OSError, codex_runtime.RpcError) as exc:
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
        if self.provider == ANTIGRAVITY:
            return self._start_antigravity()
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
            on_item=self._item, together=self.together,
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
    # ``on_text(text)``, when given, is called with the reply's text so far while the turn runs
    # (at most four times a second: harness.subscription.draft_text), for the page to show it as
    # it is written. Each runtime reads it from what it already prints (its run_turn says which
    # event); nothing more is sent to the provider. A runtime or provider that gives no partial
    # text simply never calls it, and the turn is exactly as without it. Only the returned
    # result's text is the reply: what ``on_text`` was given is never kept as it.
    # Returns: The turn's result as a dict (status, text, usage, requests, failure,
    #   collection, context, runtime boundary).
    # Errors: PlanSessionError without an open session or for an image outside the run's
    #   directories.
    def turn(self, *, text: str, images: list[str], output_schema: dict | None,
             effort: str | None = None, timeout: float = 5400, cancelled=lambda: False,
             max_requests: int | None = None, idle_seconds: float | None = None,
             on_text=None) -> dict:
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
                              idle_seconds=idle_seconds, on_text=on_text)
        finally:
            file_lock.rmtree(staged, ignore_errors=True)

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
              max_requests=None, idle_seconds=None, on_text=None) -> dict:
        # Whether the turn must stop: the session was cut or the caller cancelled.
        def stop() -> bool:
            return self._cut or cancelled()

        started = time.time()
        # The idle bound (harness.subscription.idle_bound) on the runtimes whose
        # output shows the provider streaming: Codex and the Kimi Code CLI.
        # Claude Code keeps its own stream watchdog.
        idle = ({"idle_seconds": idle_seconds}
                if idle_seconds and self.provider not in (CLAUDE, GLM) else {})
        # The reply so far (``turn``), passed on only when asked for: a turn without it calls
        # the runtime exactly as before.
        draft = {"on_text": on_text} if on_text is not None else {}
        try:
            result = self.server.run_turn(self.thread_id, inputs, output_schema=output_schema,
                                          effort=effort, timeout=timeout, cancelled=stop,
                                          max_requests=max_requests, **idle, **draft)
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
        if self.provider == ANTIGRAVITY:
            from harness.subscription import antigravity_runtime

            failure = antigravity_runtime.failure_of(result)
            self._remember_antigravity(result, failure)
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
                                    idle_seconds=idle_seconds, on_text=on_text)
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
            elif self.provider == ANTIGRAVITY:
                from harness.subscription import antigravity_runtime

                failure = antigravity_runtime.failure_of(result)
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

    # What the Antigravity sign-in showed: Haskap's own count of the turn, a completed turn clearing
    # its limit (and an ended sign-in), a refused sign-in kept as ended, and the refusal kept.
    def _remember_antigravity(self, result, failure) -> None:
        from harness.subscription import antigravity_signin

        try:
            if result.status == "completed":
                ended = (antigravity_signin.account() or {}).get("state") == "expired"
                antigravity_signin.update_account(
                    limit=None, **({"state": "connected"} if ended else {}))
                self._used("antigravity")
            else:
                if failure is not None and failure.kind == classify.AUTH:
                    antigravity_signin.update_account(state="expired")
                self._remember_refusal("antigravity", failure)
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


# An open session in this process.
# Returns: (session, opened) where opened is ``open``'s answer.
# Errors: PlanSessionError; the session is closed before any error is re-raised.
def session(*, provider: str, model: str, instructions: str, tools_socket: Path | None,
            resume_thread: str = "", roots: list[Path] | None = None,
            max_steps: int | None = None, resume_generation: int | None = None,
            workspace: Path | None = None, search: bool = False,
            search_cap: int | None = None, search_budget=None, search_mode: str = "",
            search_strict: bool = False, context: str = "", together: bool = False):
    s = Session(provider=provider, model=model, instructions=instructions,
                tools_socket=tools_socket, roots=roots, max_steps=max_steps,
                workspace=workspace, search=search, search_cap=search_cap,
                search_budget=search_budget, search_mode=search_mode,
                search_strict=search_strict, context=context, together=together)
    try:
        opened = s.open(resume_thread, resume_generation)
    except BaseException:
        s.close()
        raise
    return s, opened


# ------------------------------------------------------------------ before a run


# Why a subscription connection cannot run a session now (a ``route_policy``
# restriction on its runtime way in, its runtime not installed, or its sign-in or key
# record), or "". Kept as its English with its saying (language.kept): the run's refusal to
# start (harness.host.cli.plan_refusals) and the logs read the English; the page says it in
# the person's language (language.shown).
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
    if route == "antigravity":
        from harness.subscription import antigravity_signin

        return antigravity_signin.run_refusal() or ""
    return ""


