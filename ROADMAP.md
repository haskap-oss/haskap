# Roadmap

## The catalog pivot

Haskap is becoming a curated catalog of popular open-source AI projects, each run
unmodified through a complete, tested adapter, with the same controls for every entry
([docs/entries.md](docs/entries.md)). Linux first; everything pinned; nothing updates
itself.

**Milestone 1, the adapter contract proven on Linux: done.** The manifest and its checks,
pinned upstream copies with a tree hash, the installer from hash-locked lockfiles, one
shared jail builder (Codex moved onto it), the proxy's entry grants (expiry, revocation,
hosted-tool policy, model family), the broker that starts each entry in its own jail, the
run engine's adapter step and entries as builders, budget admission and post-run checks,
`harness entries`, credit on the run graph and the library listing. mini-swe-agent is the
first listed entry; Codex CLI's adapter is built and verified but not listed until the
owner decides how large upstream sources are kept.

Next, in order:

1. **M2** Done: Claude Code and Kimi run in the shared jail (the bwrap arguments are
   unchanged and pinned by golden tests). The planned runtime registry was dropped. New
   agents now arrive as catalog entries through adapters, and re-hosting serves them on
   any plan, so adding a runtime by hand is no longer how Haskap grows.
2. **M3** Entries on plans, **in progress**. Done and run for real on 2026-11-14:
   * Codex on the ChatGPT plan, its requests relayed with the plan's token outside its
     sandbox;
   * Claude Code as an entry on the Claude plan, with its own sign-in and an allow-list
     gate to Anthropic;
   * re-hosting on both plans for clients of all three protocols, with the entry's own
     tools served to the plan's client over MCP: mini-swe-agent on both plans, Codex on
     Claude, Claude Code on ChatGPT.

   * Built but not yet run live, for lack of those connections here: re-hosting on the
     Kimi Code and GLM plans, and translating the host agents' requests for OpenRouter.

   Left: those live runs.
3. **M4** LangGraph as the host: **the host is done, and runs live on both plans.**
   * `harness host` runs a host workflow on LangGraph 1.2.18: catalog entry steps,
     host-agent turns, a person's decisions, and checks. Edges are conditional and
     bounded, and total steps are capped.
   * **Checks:** a check of a code change runs the same checks as a loop run: tests in the
     sandbox, fail-to-pass, protected paths, secrets and dependencies, plus an independent
     review by a model of another family and Haskap's final decision.
   * **General checks of every other result: done** (`harness/checks`). Haskap owns only a
     small set of checks that help every entry:
     * the file is what it says (as before);
     * a reviewer from another model family on every result that is not a code change
       (reports, findings, documents, slides, data, images, audio, video, diagrams, 3D
       models, game builds). One request on the run's connections, through the proxy on a
       grant of its own and on the run's budget. It is given the task, the kill criteria and
       what it can judge: the text, a PDF's text, pictures where its model takes them (a
       re-hosted plan's turn is now given a request's pictures as files), otherwise each
       file's facts. Its verdict must quote what it saw, or it is asked once more and then
       fails closed. With no model of another family connected, the result is marked not
       reviewed, and the approval shows it and asks;
     * the quote check for reports, moved from the loop engine's comparison: each quotation
       must be in the source it cites, and each one not found is listed with its claimed
       source;
     * re-measuring a measured result with the person's own evaluator, read from the
       repository at the run's base and checked by sha256, in a fresh sandboxed copy,
       within a stated tolerance.

     Anything specialist comes from the catalog. An entry point whose manifest declares
     `check: {findings: …}` (gitleaks, Opengrep, OSV-Scanner, lychee) runs as a check of a
     result or the working copy, and its SARIF findings decide by the workflow's threshold
     (warning by default). Haskap's plans and its own workflows (`plan_to_workflow`) can use
     it. The host's refusal of outputs whose kinds declared CAD, proof, LaTeX, diagram or
     figure checks is gone. Those kinds no longer declare them: the loop engine's own table
     keeps them until it goes.

     Run live on 2026-11-14. GPT Researcher wrote a report on the Claude plan
     (claude-haiku-5-5, 4 requests a run) and GPT-6 Luna on the ChatGPT plan reviewed it
     (1 request a run), twice:
     * the first run found the reviewer needed the documents the report cites (now shown
       to it), and that a report's metadata header is not a quotation (now skipped);
     * on the second, both quotations were found in the notes, and the reviewer blocked
       the report under its kill criterion for an unsupported closing sentence, quoting it.

     A D2 picture was reviewed from its PNG through the ChatGPT plan's own client
     (1 request), and passed. With no model at all: lychee as a check of the working copy
     failed on a broken link (shown with its file and line) and passed on a clean copy, and
     a toy evaluator from the repository, hash-checked, measured lychee's claimed link
     count again and matched it.

     Code changes now follow the same reviewer rules: with no reviewer named, the review
     falls back to the run's second connection, its own, then a connected plan of another
     family. With none at all, the other code checks still decide, the change is marked
     not reviewed, and only the person can approve it: no approval mode, full auto
     included, applies it for them. The run page lists Haskap's checks of the results in a
     section of their own: each check, how it ended and the first of what it found.
   * **Approval:** your approval mode applies to every decision step. An approved change
     becomes the branch `haskap/<run id>` in your repository. Under an automatic mode, a
     change to a project with a GitHub origin is left for the person, as for a loop run.
   * **Publishing to GitHub: done, tested against the local GitHub stand-in.** The run page
     (Publish to GitHub) and `harness host publish` push the approved branch as a final
     commit by the connected account holding exactly the checked tree, open a pull request
     whose description says what was asked, which catalog entries did the work (credit and
     pinned versions), what Haskap's checks found and the cost, mark it ready and merge it
     under a loop run's merge preconditions, each step only when the person asks
     (`harness.host.publish`). The rules shared with the loop run's Git stages moved to
     `harness.github.publishing`, and `tests/infra/test_new_system_boundary.py` holds the new
     system to the listed imports of the code to be deleted (the publishing path has none). Not yet done
     against GitHub itself: no live push was made.
   * **Budget:** a step the allowance can't cover pauses the run, and
     `harness host resume <id> --max-usd N` continues it.
   * **Resuming:** a checkpoint in the run folder lets a run pause, wait for a decision, or
     recover from a crash, and finished entries are never run again.
   * **Formats:** composed and custom workflows convert to it, and Open Agent Spec imports
     and exports.
   * **Verified live, both ways:** Claude Code built and Codex reviewed on the Claude plan;
     mini-swe-agent built on the ChatGPT plan and Claude Code reviewed.

   Left:
   * plan-limit pauses that can be resumed;
   * the quote check for skill packs (Scientific Skills writes files, not a report); web
     pages are now checked against the pages the run itself fetched (see Web search below);
   * migrating the built-in workflows, then retiring the loop engine (Removing the old
     system, under M13). The candidate checks, the step journal, the output kinds and the
     pause request no longer come from the loop engine (S1); `harness/host` still converts
     workflows saved in the earlier formats.

   **One agent, Haskap: done 2026-11-18.** The Task Planner is called Haskap everywhere a
   person reads it. The Designer is removed: every plan Haskap proposes comes with the
   `haskap-host/1` workflow that runs it, shown with the plan and downloadable, and when the
   steps in order are not enough Haskap proposes a workflow of its own for the plan
   (`propose_workflow`, checked like the Designer's were), offered first at Start. Haskap also
   gets `list_agents`. New logo (assets/haskap.png) everywhere; the seasonal themes are gone.

   **The barebones Task Planner and Designer: done offline, and run live on 2026-11-14.**
   * Each is the plan's own client (Claude Code, Codex or the Kimi Code CLI), given a short
     Haskap skill file and Haskap's MCP tools. The tools read the catalog and propose a
     task, a plan or a host workflow.
   * The planner asks at most five multiple-choice questions, one at a time, recommended
     option first.
   * Its task carries kill criteria and numbered assumptions, and its plan names only
     catalog entries.
   * The group chat's guests come from the catalog: the Critic is Premortem and the
     Reviewer is Scientific Skills' critical thinking. The Explainer is a marked
     placeholder.
   * Each guest starts cold, on another model family where one is connected, and only its
     verdict card reaches the planner.

   **Hosting on API keys and OpenRouter: built, tested offline.** On a connection that is not a
   plan (an API key, OpenRouter, Kimi Code's membership key), the agent's host is the pinned
   Claude Code as a client of Haskap's model proxy (`harness/haskap_agents/gateway.py`), the
   gateway setup Claude Code documents. It is the same session runtime the plans use (its
   thread, Stop, its built-in tools off, Haskap's MCP tools as its only tools, its own
   sandbox), so the agent behaves the same everywhere. The proxy holds the key, prices every
   request on the conversation's own spending limit (the planning ceiling, $2 by default;
   Approve the larger budget doubles it), applies the provider's rules and translates for a
   connection that speaks only Chat Completions. The sandbox holds only a grant token, and its
   one way out leads to the proxy. OpenCode speaks every provider natively, but it has no
   session runtime here, so it would have been a second runtime to verify for the same job.
   Kimi Code's membership key stays unused by Haskap's own client (docs/providers-policy.md),
   so the planner says to use Kimi's sign-in instead. Tested offline with the real Claude Code
   and the real proxy against a streaming stand-in, on an Anthropic key and on OpenRouter.

   Left: a live run on an API key and on OpenRouter (neither is connected here).
4. **M5** Clone-and-patch extraction: **done for mini-swe-agent and Codex CLI.**
   `scripts/extract_entry.py <id> all` builds the entry's Agent Spec from its declarations
   and code. It makes an instrumented clone: upstream plus observe-only patches kept in the
   adapter, verified, with the upstream tests giving identical results. It then runs the
   fidelity suite, all against a scripted model:
   * the original, in its jail;
   * the clone;
   * the extracted spec, on a reference executor.

   For mini-swe-agent, all 13 cases agree and 40 of 40 reachable branch arms are covered.

   **Codex CLI's agent is extracted too**, through the wire, because its Rust source cannot
   be built here.
   * Its prompts come from the source, checked equal to what the pinned binary sends for
     every model in its catalogue and a fallback.
   * A 27-case fidelity suite compares every request the original sends with the
     extracted agent's, covering 61 of 61 reachable branches.
   * Claude Code is proprietary, so it is not extracted.

   **Extracted agents run on the LangGraph host** as `extracted` steps, each in its entry's
   own jail under the entry's controls (its grant, its one way out, the risk check on every
   command, the run's spending limits, outputs checked by kind, credit to the pinned version):
   * mini-swe-agent's, on its own pinned Python and LiteLLM;
   * Codex CLI's, on Haskap's executor of its Responses-API turn, with Haskap's streaming
     client to the run's proxy, the pinned binary's apply_patch and code-mode host, and
     Codex's own PreToolUse hook for the command check.

   Codex's fidelity suite also passes with the extracted agent run in its jail: all 27 cases
   agree with the original, request by request. Run live on 2026-11-14 on the ChatGPT plan
   with gpt-6-luna: 6 requests, all answered by gpt-6-luna, and the risky command was
   refused and never ran.

   Next:
   * an instrumented Rust clone of Codex, which needs a musl toolchain, OpenSSL and D-Bus
     headers.

   **Done:** each grant an entry's run holds (its model's, a second connection's, and each
   safety check's) is recorded when it is revoked
   (`adapter_grant_revoked`): what it was for, how many requests it carried, and why it
   ended (finished, stopped, failed or expired). It shows on the run page, and
   `scripts/live_entry.py` checks it.
5. **M6** The media-provider connection: **removed on 2026-11-15.** The owner's scope is AI
   subscriptions (the Claude and ChatGPT plans, API keys, OpenRouter and a local model
   server) plus free, open software, with no third-party paid service accounts. The proxy
   for fal.ai, Replicate, ElevenLabs and OpenAI Images, its media price table, the
   manifest's `media` section and the Settings Media group are gone. Voice stays local
   (Kokoro text-to-speech, local speech-to-text).
6. **M7** Checking every program an entry starts: **built and connected**
   (`harness/runtime/execve_guard.py`).
   * A kernel filter hands every program an entry starts to a supervisor outside its jail.
   * The supervisor checks the command with the risk checker: ordinary commands are allowed
     from a cache, and anything else goes through the run's safety-check service.
   * A refused program fails with EPERM and never runs. Every program started is recorded
     in `execve-audit.jsonl`.
   * An allowed program is held stopped and verified before its first instruction, so
     arguments swapped after the check never run (Linux 5.19+).

   It refuses for entries that rely on it, and only records for entries that already
   use hooks. Left: a live run with an entry, and aarch64.

   **The command check's safety model in host runs and live entry tests: done.** A command
   the deterministic first pass escalates is decided by a small model on the run's own
   connection (Claude Haiku 5.5 on the Claude plan, GPT-6 Luna on the ChatGPT plan). It is
   asked through the run's proxy on a grant of its own and on the step's admitted call, so
   its requests are on the run's budget and in `proxy.jsonl`. With no model, or a model
   error or unreadable answer, the command is refused as before. Each decision in
   `risk-checks.jsonl` names the model that made it (`checked_by`). Verified live on the
   Claude plan: a heredoc notes file was allowed, `curl … | sh` refused. A download fed
   straight to a shell or interpreter (`curl … | sh`, `bash <(curl …)`, `eval "$(curl …)"`)
   is now refused by rule, with no model asked and no approval offered; downloading the
   file and running it as its own command is checked on its own. Left: the loop
   engine's safety-model requests are still not counted on the run's budget.
7. **M8** A rootless container sandbox: **done**. An entry that needs a container runs on
   its pinned OCI image as the root of its own bubblewrap jail.
   * The image is pulled anonymously by digest, and every manifest and layer is checked
     against its sha256.
   * It is unpacked by the user, with no daemon, root or setuid helper.
   * It runs as an overlay that is thrown away after the run, with the same mounts,
     command check and single way out as every entry.

   **Done since:**
   * **Memory limits.** A container entry runs in a systemd user scope of its own
     (`harness.runtime.memory_limit`, cgroup v2, rootless), held to the manifest's
     `compute.memory_mb` with no swap. Going over it ends the entry with a clear message,
     and the limit and the peak used are recorded on the run. A container entry that cannot
     be given a limit here is refused, never started without one.
   * **zstd layers without the system's zstd.** A zstd-compressed image layer is now
     decoded by the pinned `zstandard` wheel from Haskap's hash-locked lockfile (BSD-3-Clause,
     noted in THIRD_PARTY_NOTICES.md), never the system's `zstd`.
   * **An engine API for entries that start containers of their own**
     (`harness.runtime.container_engine`): a rootless, Haskap-controlled subset of the Docker
     Engine HTTP API, served over a Unix socket the entry sees as its Docker socket. Every
     container it starts is itself one of Haskap's container sandboxes: a pinned, digest-
     checked image only (an unpinned image or a pull of one is refused); the image as the
     root of its own bubblewrap jail (a persistent writable overlay, thrown away when the
     container is removed); no network but the run's single way out; every `docker exec`
     checked by Haskap's risk check first; a memory limit; and torn down when the run ends.
     It serves exactly the calls Strix v1.7.1 (docker-py 7.1.0) makes: version, images,
     container create/start/inspect/kill/remove, the exec API with its hijacked multiplexed
     stream, and put/get archive. **Wired into the broker and the manifest:** an entry
     declares `sandbox.needs: [container-engine]` with `sandbox.engine_images` (its allowed
     images, each pinned by digest); the broker starts the engine for the run, binds its
     socket into the entry's jail (`DOCKER_HOST=unix:///run/haskap-docker.sock`), and gives
     it the run's single way out, its risk check and the memory limit; it is torn down with
     the run. Tested offline end to end, from a jailed entry that drives the Docker socket
     (create, start, exec as uid 0, a refused command that never runs, network blocked, an
     unpinned image refused, teardown) and in isolation (the full container lifecycle).

   Left:
   * **Strix as an entry: not imported.** Still to do: the engine's way out as an
     allow-list to only the app under test (plus the run's model proxy for Strix itself),
     then the import through `scripts/upstream_import.py`. This work was stopped by the
     model provider's safety classifier each time it was attempted in this session (a
     security-testing tool), so it needs a person, or an approved process, to take it on.
   * a live pull from a public registry (only tested against a stand-in registry).
8. **M9** A virtual display service: **done**. An entry that needs a display gets its own
   Xvfb, in a jail with no network, reachable only through a socket bound into the entry's
   jail, and stopped after the run. The pinned Xvfb (Ubuntu 26.04, x86-64) is installed with
   the entry; elsewhere the system's Xvfb is used.

   Also done:
   * GPU passthrough: the GPU's device nodes when a manifest asks for them, refused when
     required and absent;
   * hosts of an entry's own: an allow-list of exactly those hosts on port 443, through the
     same single way out as the model proxy, with refusals recorded;
   * entries that call no model: no grant, no network unless they name hosts, and they work
     on every connection.
9. **M10** Whole entries on saved machines: **built**, then **replaced (2026-11)** by machines
   through Incus (docs/machines.md): a step runs in an Incus instance of its own on this PC or
   on another machine, set up by Ansible or cloud-init and reached over an SSH tunnel; the
   saved-SSH-host layer and the Hosts page are gone, and Settings → Machines lists them. What
   follows is the history of the saved-machine work it grew from.
   An entry can run on a saved SSH machine (Hosts page) with the same controls.
   * **Install:** its installation, exactly as pinned here, is shipped as trees and kept
     there by digest. The machine checks each archive's sha256 and each tree's digest
     before use, and again on every run.
   * **Sandbox:** the same bubblewrap jail, built by the same code, with the machine's own
     system places. A machine without a working bubblewrap is refused, with the reason.
   * **Way out:** an SSH reverse tunnel to this run's proxy or allow-list gate, and to the
     safety check, so model requests are admitted and charged here. The machine holds only
     a grant token, never a key or plan token.
   * **Exec check:** the kernel-level check of every program started (M7) runs on the
     machine and asks the same safety check.
   * **Afterwards:** what the entry wrote is brought back, refused if unsafe, and its
     outputs are checked here.
   * **Controls:** pause, resume and stop go over the same connection, and a lost
     connection stops the entry there.

   Tested against this computer as the "machine", including over real SSH.

   **Choosing a machine: done.** The run page's Resume offers where the steps still to run go
   (this computer, or a saved machine every one of them can run on). `harness host resume
   --machine NAME|local` moves them, and the history is kept with the run. A host workflow's
   entry, agent or extracted step may name its own `machine`, and `harness host machines`
   lists the saved machines that can take entries. A machine that is not saved, or has not
   passed its connection test with bubblewrap and python3, is refused before anything starts.

   Left:
   * a virtual display or container on a machine;
   * incremental workspace sync;
   * a test against a real second machine.
10. **M11** Approval modes in Settings: **done.** Settings → Approval has three modes:
    ask every time (the default), approve when Haskap's checks pass, and full auto. Each
    choice is saved with its history.
    * The server applies the mode that was in force when a run's checks finished, through
      the Approve button's own path, and records `approval_mode_applied` in the run's
      audit.
    * R3 actions always ask.
    * A project with a GitHub origin is never published automatically. On the LangGraph
      host too: its change is left for the person to approve, and every publishing step is
      the person's own.
11. **M12** The interface rebuilt around entries, **in progress.** Done:
    * the catalog home, by outcome shelf;
    * entry pages: credit, risk, support per connection, and a compute picker;
    * the run page's Results viewers, with a sandboxed frame for web and game builds;
    * voice in the chat boxes;
    * Haskap, Designer and group chat at `#planner`, beside today's planner:
      guests, @mentions, verdict cards and workflow download.

    Also done:
    * starting an entry from its catalog page: a one-step run on the LangGraph host (the
      entry, Haskap's checks, your approval), with a run page to approve, ask for changes
      or reject, pause, resume and stop;
    * a sandboxed 3D viewer for glTF results (three.js 0.184.0, pinned by sha256);
    * Godot web builds playing in the sealed result frame;
    * a sandboxed PDF viewer for PDF results (pdf.js 6.4.299, pinned by sha256), with the
      PDF's download beside it;
    * a second connection on the start form, for entries that take two.

    Pausing inside a running entry and running on a saved machine (`--machine`) now go
    through the host, from the run page and the compute picker too.

    The switch-over to the new planner is done. Everything typed in the conversation box goes
    to Haskap of the catalog, on any connection: a plan's own client, or Claude Code
    through Haskap's proxy on an API key or OpenRouter. Its Proposed plan names the catalog entries with their credit, the connection every step works on,
    what it works on, the spending limit and your approval mode. Start run runs the plan's
    steps (or Haskap's own workflow for it) on the LangGraph host, then Haskap's
    checks, then your decision, on the same run page as an entry. Verified live on the Claude
    plan: the planner on claude-haiku-5-5 chose gitleaks, and the run started on the host.

    The new planner's own turns stop plainly. A plan's usage limit says when it resets, in
    your own time, and Retry this saved message answers once it has. Nothing is sent while a
    recorded limit stands, and a limit with no reset time offers Try again. Each conversation
    keeps to its model requests (Settings, Execution: Model requests per conversation), and
    Approve the larger budget doubles them. Stop ends a running turn and keeps its message to
    retry.

    **The earlier planner no longer answers in the conversation box.** Built and tested
    offline:
    * a first message with files: they are checked by the earlier planner's rules, given to the
      planner as reference material (data, not instructions), with pictures as images, and read
      with read-only `read_document` and `query_data` over copies of them;
    * a workflow of yours chosen for a new task: it is the plan's starting point;
    * a conversation started with the earlier planner stays readable. A new message there
      starts a conversation with Haskap with that transcript, and later messages go to the
      same one. Its old Retry, Change task and budget controls are gone;
    * planner conversations in the sidebar, with the runs of their plans. A turn cut off by a
      restart is kept to retry;
    * a plan run on a saved machine, or with a second connection, under an entry's start rules;
    * a guest at a plan's limit: its card says when the limit resets, in your time, and Retry
      asks again once it has. Nothing is sent while the limit stands, and Try again appears
      when the plan gave no reset time.

    The earlier planner's code is kept for M13. A conversation with Designer (the earlier
    workflow editor) still goes to that Designer.

    **Estimates before Start, and the "needs you" card: built, tested offline; Explain this
    run live on 2026-11-14.**
    * **Estimates** (`harness/host/estimate.py`): the entry start form, a plan's Start run and
      `harness host estimate` (also printed by `harness host run`) say how many requests a run
      usually takes. The figure is a median and range of your own runs of the same entry
      point and model, else the same family. With none, it uses what Haskap's tests measured
      (a manifest's `usage`, labelled "from Haskap's tests").
      * Steps are added up, and Haskap's own review requests are shown with them.
      * Dollars are shown on per-token connections. On plans it shows requests, and what the
        plan last reported of its usage windows.
      * The run page shows the estimate against what the run used.
      * The earlier estimate code is not used.
    * **The "needs you" card** (`harness/host/needs_you.py`): written from the run's own
      records, with no model. It covers failing tests (named), other checks, disagreeing
      reviewers, refused risky commands, a limit, a failed step and a result not reviewed,
      with the options.
    * **Explain this:** one request to a small model on the run's connection, through its
      proxy on a grant of its own and on its budget (`harness host explain`). Live: 1 request
      on claude-haiku-5-5. No Explainer entry is in the catalog yet, so
      `needs_you.explainer()` is the one function an Explainer entry will replace.
    * **Settings, Approval, "Before and after a run":** estimates on or off and their basis;
      Explain this on or off and its default level. The card is always shown.
    * Measured usage is recorded so far only for GPT Researcher and Gas Town. Other entries
      show estimates once you have runs of them.

    Left:
    * a live check on an API key or OpenRouter;
    * retiring the earlier planner and the loop engine (M13), and the browser tests that still
      drive the earlier planner through the conversation box.
12. **M13** The launch library, built in parallel, then the built-in workflows retired.

**Removing the old system.** The owner decided the old system goes on every platform: the
loop engine (`harness/loop`), `harness/pipeline.py`, `harness/workflow`, `harness/specialists`,
`delegation`, `writing` and `cad`, most of `harness/agents` and `harness/decide`, and with them
old runs and demo mode.

* **S1, done: the shared code the new system uses moved out of the old packages, behaviour
  unchanged.** Every moved module left a thin re-export in its old place (the same module
  object, so the old system works unchanged until it is deleted):
  * the step journal to `harness.host.journal`; the host reads the pause request only from
    `harness.runtime.pause_request`;
  * the candidate checks to `harness/checks`: the gate, efficacy, exit codes, the runner's end,
    protected inputs, requirement and test changes, review quality, the dependency and secret
    checks, and (from `harness.pipeline` and the loop judge) the automated checks, the verdict
    and consensus events and the dependency check where no model is asked
    (`harness.checks.candidate`). `config/pipeline.yaml`'s denylist now names
    `harness/checks/**` and `harness/documents/attachments.py`, so the moved gate stays out of
    an agent's reach, and the deterministic-module test covers them;
  * the output kinds to `harness.entries.kinds` (the loop engine's own checks and reviewers by
    kind stay in `harness.workflow.artifacts`);
  * the connection side of backup chains to `harness.providers.chain` (a loop team's per-agent
    chains stay in `harness.agents.chain`, which forwards the rest); `reviewer_profile` and
    `interactive` to `harness.runtime.agent_profiles`;
  * web search and fetch to `harness.providers.search` (routes, search policy, native,
    refusals, fetch, helper search, the paid search API, usage);
  * attachments to `harness.documents.attachments`, what an agent reads of a documents answer to
    `harness.documents.answers`, the confined driver runner to
    `harness.runtime.confined_driver`, licences, the output allowance and the model tiers to
    `harness.runtime`, risk tiers to `harness.entries.tiers`, `PLAN_CONCURRENCY` to the broker.

  `tests/infra/test_new_system_boundary.py` (which replaces `tests/host/test_publish_imports.py`)
  reads every import, function-level ones included, of `harness/{host, entries, haskap_agents,
  checks, memory, extract, providers, documents, runtime, record, subscription, github}`, the
  UI's new pages and `adapters/`, and allows only an exact list of imports of the old system,
  each with why. The new system's own packages are also held to nothing of `harness.decide` and
  `harness.research`.
* **S2, done: a host run is its own record.** A host run records its own marker as its
  in-run behaviours (`features: ["host/1"]`, `harness.host.cli.HOST_FEATURES`), never the loop
  engine's (`harness.record.run_build.FEATURES`), and nothing reading a host run applies the loop
  run's record policy. The owner decided earlier loop runs are deleted, with no viewer kept for
  them; `haskap-data/runs` held none on 2026-11-15 (0 folders), so nothing was deleted, and
  `host-runs/` is never touched.
* **S3, done: the UI no longer starts a loop run.** Gone: Start of a loop run (`POST /api/run`
  and `UIState.start_run`), Start again from a newer commit, the task setup page (`#setup/<id>`,
  with its team, stack and plan graph), the Workflows page (`#workflows`, its custom workflows'
  routes; an earlier workflow file is no longer imported or exported), the earlier Designer's
  conversation, and the earlier planner's Proposed plan card. A run the page starts is a host
  run. Kept: Haskap and #planner (`harness/haskap_agents`), and the Agent
  profiles page, because Haskap's model is still chosen there (its
  `spec` profile); where that choice lives next is the owner's decision with the coming Designer,
  tool library and custom-agent redesign. A host run's goal that looks like a flag (`--no-search`)
  is now bound to its flag (`--goal=…`): before, it stopped the run from starting.
* **S4, done: the old loop run page is gone.** First (S4a) what stays moved out of it, behaviour
  unchanged: a run's folders (`run_dirs`, `find_run`, and `is_running`, the liveness the Library's
  delete reads instead of a run's whole view) to `harness.record.run_dirs`; a connection's name and
  a conversation's Troubleshooting stay in `harness.ui.troubleshooting`, a run's report went to its
  own module. Then deleted: the run page's modules (`harness/ui/reader.py`, `story`, `run_graph`,
  `execution`, `context_view`, `process_graph`, `loop_graph`, `blueprint_graph`, `workflow_view`,
  `composition`, `standing`, the Approve, evidence, pause, preview, board, interruption, working
  copy and CAD model views, `run_troubleshooting`, `approval_mode`, and the loop records only it
  read, `harness.record.truthful` and `claims`); its scripts (`page/changes.js`, `trust.js`,
  `review.js`, `preview.js`, `board.js`, `interruptions.js`, `completeness.js`, `model.js`, and
  `clarify.js` with Request changes); `#run/<id>` and the sidebar's runs; every `/api/run/<id>/*`
  route of the server and `/api/runs` (a loop run's Approve, Git stages and drafts, publishing,
  resume, checkpoints, continuation, revision and its clarification, steer, pause and stop,
  criterion checks, context, graph, records) and the plan-limit scheduler that resumed loop runs.
  Kept: a run's Results routes (`harness.ui.entries_routes`, used by the host run page through
  `page/results.js`), `page/graph.js` (its glyphs draw `page/status.js`'s marks; the owner decides
  with the coming Designer redesign) and host publishing on the host run page. A loop
  blueprint's machine in words (the Library card) moved to `harness.workflow.loop_words`. Trash
  still holds back a conversation whose run is going (from its records); the loop run's
  publishing, approval, pause and revision blockers went with the Approve tab. The archive marker
  no longer carries the run list's row, and `harness audit` lost `--summary` (the run report).
  `tests/infra/test_new_system_boundary.py` holds the run page's modules and scripts to being gone
  and imported by nothing, and the page and server to carrying none of its routes.
* **S5, done: the old system's commands are gone.** Removed from `harness`: `run`, `resume`,
  `resume-preview`, `spec`, `spec-turn`, `criterion-check`, `git-draft`, `check-target`,
  `publish` (a loop run's; a host run publishes with `harness host publish`), `diff`, `metrics`,
  `weekly`, `prune`, `preflight` and `audit` (it read only a loop run's folder, never a host
  run's). Removed from the Makefile: `run`, `spec`, `preflight`, `metrics`, `weekly`, `demo`, and
  `audit` and `prune` with their commands. Kept: `designer-draft` and `profiles` (the Agent
  profiles page), `ui`, `sandbox-check`, `entries`, `host`. The server no longer starts a Task
  Planner or Designer turn of an earlier conversation (`POST /api/session`, `/turn`,
  `/change-task`, `/retry`, `/edit`, `/planning-requests`, `/paid-backups`): such a conversation is
  kept to read, and a message there continues it with Haskap. With no `run` or
  `resume`, nothing can start the loop engine any more; S6 deletes it. Left open by it: the
  pre-live index has no real-runtime Haskap turn on the ChatGPT, Claude and GLM Coding
  plans, and no Kimi Code limit with no reset time, any more (pinned as KNOWN_GAPS in
  tests/journeys/test_prelive_index.py). That another conversation's records never reach the
  Haskap of harness.haskap_agents (nor its sandboxes) is held on a connection through
  Haskap's proxy by tests/haskap_agents/test_planner_isolation.py; on a plan's own runtime
  (the broker's sessions) it is not yet.
* **Left, each on that list:**
  * in the new system's own packages: the loop engine's adapter step (`harness.entries.step`:
    `run_state`, `inputs_for`, `_route_and_model`) and entries as loop builders
    (`harness.entries.builder`), which go with the loop engine; converting the earlier formats
    (`harness.host.workflow` `from_custom` and `from_definition`, and a planner conversation
    started from a saved Designer workflow), for one migration step;
  * the old system's own modules in the shared packages, deleted with it: a loop run's resume,
    records and run building (`harness/record`); a loop role on a plan (`plan_role`,
    `continuation`, `tool_server`, `runtime_records`, `request_budget`, `request_limit`); a loop
    team's chains (the broker's supervisor, `policy.adopt_chains` and `paid_starts`,
    `request_bounds`, `request_enforcement`); `RiskModelCaller`; the proxy's instructions check
    of a loop role's request; the CAD and writing toolchains; a loop run's GitHub drafts and
    publishing;
  * to split before deleting, because the new system calls them: the search routes and search
    policy (`harness.providers.search`) still read a loop team's chains for loop runs.

**No compromise: every entry on every connection and compute, done 2026-11-15.** An audit of
`support.matrix()` over the catalog found gaps the owner's rule does not allow. Closed:

* **A Local model connection** (`harness/providers/local_models.py`): an OpenAI-compatible
  server the person runs (llama.cpp's server, Ollama, vLLM), set up in Settings with its
  address and model names, a key only if the server needs one. No model is downloaded and no
  server bundled. Every request goes through the proxy on the run's grant and limits, is
  recorded, and is priced at $0. A local model's family is the weights' family, read from its
  name (gpt-oss is OpenAI's, Qwen Alibaba's), never "local", and the unknown family, which
  fails closed, when the name says none: a reviewer must still be of another family. Host
  agents and orchestrators reach it translated, as on OpenRouter. It is offered in the
  support matrix, on entry pages and in the planner's connection choices. Tested against a
  stand-in server only (no local server here).
* **Saved machines for every entry.** The 16 entries whose manifests did not declare it now
  run on a saved machine, and so do the packs that bring an engine. What they needed: a
  virtual display there (its own Xvfb in a jail, or the pinned one shipped), their memory and
  process limit there (a systemd user scope, else refused), the jail's root kept read-only
  there as here (it was dropped before), and archives spooled on disk instead of /tmp. A
  skill pack's own needs and compute now count in its support too (they were hidden behind its
  hosts'). Eleven real entries were run on this computer as the machine.
* **AIDE on the ChatGPT plan** (and an OpenAI key): AIDE is given the run's model under a
  Haskap name its own rule keeps on its OpenAI-compatible client, and the proxy reads the
  name back as the run's model on that grant alone.
* **BambooAI's Anthropic client** is pinned and hash-locked (anthropic 2.8.0), so an Anthropic
  key works.
* **Every refusal is declared:** a manifest's `exceptions:` (each cell with its reason, shown
  on the entry page), an entry point's `max_connections` (Ralph's build), `compute.platforms`
  (promptfoo, axe-core, Lighthouse CI: Linux x86-64). `tests/entries/test_contract.py` fails on
  any unsupported cell not listed and on any stale exception. It also checks that every entry
  declares every control. The adapter's gaps (`support.adapter_refusal`) are kept apart from
  what this computer lacks (`support.here_refusal`).

**The live sweep, 2026-11-15.** Every entry that calls a model, but Gas Town (its exception),
has now run live on the ChatGPT plan (GPT-6 Luna; PaperQA on GPT-6.1 Sol) and passed every
check of `scripts/live_entry.py`: 25 entries, 1 to 20 requests each, recorded in their
manifests' `usage` and `tests.live`. The five skill packs never run before ran on the Claude
plan (5 requests each). The sweep found only gaps in the live script itself (now set up for
PDFMathTranslate's outputs folder, promptfoo's judge, ShinkaEvolve, BambooAI and
MoneyPrinterTurbo), none in Haskap. PaperQA's agent did not use the given document on GPT-6
Luna (twice) and did on GPT-6.1 Sol: a fit between it and that model, recorded in its manifest
and docs/entries.md.

Kept as exceptions, on purpose: Claude Code's Claude-plan sign-in never leaves this computer
(Claude Code, Bernstein, Ralph and Gas Town on the Claude plan on a saved machine), and Gas
Town on the ChatGPT plan (Codex's TUI `!command` escape).

Left: live runs on an API key, OpenRouter, the Kimi Code and GLM plans and a local model (none
is connected here; each is tested offline for one entry of each kind,
`tests/entries/test_routes_by_kind.py`); two-connection orchestrators on a saved machine; a
real second machine; skills from the working copy on a saved machine.

**Everyday work and diagrams shelves.**

* **Docling** v2.150.1 reads your documents to Markdown and JSON, with no model.
* **PDFMathTranslate** v1.9.11 translates PDFs and keeps their layout. It was run live,
  re-hosted on the Claude plan.
* **D2** v0.9.0 draws diagrams to SVG and PNG, offline, from its own release build.

* **Mermaid** (mermaid-cli 12.2.0) draws Mermaid diagrams to SVG, PNG and PDF, offline, in
  the same pinned Chrome Headless Shell and Node as Playwright Test.
* **Graphviz** 16.1.1 draws DOT graphs to SVG, PNG and PDF with all its layouts, from the
  project's own build (Ubuntu 26.04, Linux x86-64), each dot held to a memory limit.
* **Spec Kit** v1.4.0 sets up a project for spec-driven development (its templates,
  scripts and /speckit commands for Claude Code, Codex or OpenCode), with no model.

All are tested in their jails.

**Done:** a host workflow's agent step can be offered the skills an earlier step wrote into
the working copy, by name (`skills_from_workspace: [speckit-*]`). Haskap copies only their
skill text read-only, outside the jail. They are offered as a skill pack's are, with each
file's sha256 recorded. Works on Claude Code, Codex and OpenCode.

Saved machines: done (see "No compromise" below).

**Fixed: Codex saw skills Haskap did not offer.** The pinned Codex 0.160.0 reads skills from
the working copy's `.agents/skills` and `.codex/skills` (and each parent folder's, up to the
git root), `$HOME/.agents/skills`, `$CODEX_HOME/skills` and `/etc/codex/skills`, and looks
again at every step. Now no parent folder is read, those folders are empty and read-only to
it, its own skills folder is read-only, and so is its sandbox's root: it can neither read
nor add a skill there. The same holds when Bernstein, Ralph or a skill pack runs it. A skill
pack's folder of skills is read-only to Claude Code, Codex and OpenCode, and so are
OpenCode's settings. When an orchestrator runs Claude Code or Codex, only a headless run
(`claude -p`, `codex exec`), Gas Town's controlled interactive session, or a version or
help check is started; any other use of either is refused.

**Media studio, local part: started.**

* **Kokoro TTS** (kokoro-onnx 0.6.1, Kokoro-82M weights, Apache-2.0) reads a text aloud
  on the CPU and gives a script's characters their own voices.
* **MoneyPrinterTurbo** v1.3.10 makes a short narrated, subtitled video about a topic
  from the images and clips you give. Its script comes from the run's model through
  Haskap's proxy, and its voice from Kokoro inside its sandbox. It never downloads stock
  footage. It was run live, re-hosted on the Claude plan, on 2026-11-14.

Next: music as code driven by a plan (a local music model such as ACE-Step is out: Haskap
does not host local models other than voice).

**Host agents and browser testing, run live on the Claude plan on 2026-11-14.**

* **OpenCode** v2.2.7 (MIT) is the third host agent, and works on every connection. Every
  shell command passes Haskap's check through Haskap's OpenCode plugin. It also hosts the
  skill-only packs.
* **Playwright Test** 1.64.1 (Apache-2.0) is the "Test my app in a browser" pack. Tests
  run against the app in its jail, in a pinned headless Chrome, with a report and
  screenshots.
* **Fixed along the way:**
  * the exec check now lets a program re-run itself through `/proc/self/exe`, as Chrome
    does, and still checks it;
  * Claude Code on the Claude plan keeps loopback traffic off the gate (`NO_PROXY`).

Next: Playwright on arm64 and macOS, and its MCP test agents.

**Image generation: dropped on 2026-11-15.** stable-diffusion.cpp (FLUX.2 [klein] 4B
weights) was removed from the catalog. The owner's rule is that Haskap does not host local
models, except voice (speech-to-text and text-to-speech, such as Kokoro). Hosted image
services are out of scope too: they need a third-party service account.

**Games and 3D shelf, run live on the Claude plan on 2026-11-14.** godogen and Blender
MCP are skill packs on Claude Code that bring an engine. A pack may now give its host
pinned programs, MCP servers (only the named tools; code-running tools are checked by
Haskap first), a brief and a virtual display.

* **godogen** builds a Godot 4.7.2 game, exported as a playable web build.
* **Blender MCP** drives Blender 5.2.4 on the virtual display through the project's own
  add-on and server, with its safe mode on, delivering .glb, .blend and a rendered
  preview.

**Codex now runs skill packs that bring MCP servers.** Only their named tools are
enabled, and every tool that runs code is checked first by the shared hook. Blender MCP
ran live on Codex on the ChatGPT plan. **Godot AI** v4.4.1 is a new pack: a live Godot
editor in the jail, with every script it writes checked by Haskap as GDScript first. It
ran live on the Claude plan. Blocked:
unity-mcp, which needs the proprietary Unity Editor, and TRELLIS, which needs CUDA.

**Reviewer orchestration from the catalog: Ralph Orchestrator v2.12.0 (MIT).** It runs
"Review this change":

* two reviewer hats (correctness, safety) review independently;
* a coordinator hat weighs their verdicts into a report and an accept/revise/reject
  verdict with findings;
* each runs on Haskap's pinned Claude Code or Codex, with that agent's own adapter's
  controls.

It was run live on the Claude plan on 2026-11-14. Reviewers from two model families in one
run are done too, and were run live on 2026-11-14:

* **How it works:** an entry run may hold a second connection, on a grant of its own on the
  run's one budget and request bound. Its sandbox still has one way out, which carries the
  Claude plan's allow-list route and the ChatGPT plan's relay together. Both grants are
  revoked when it ends.
* **Live run:** the correctness reviewer and the coordinator were Claude Code on the Claude
  plan (claude-haiku-5-5, 14 requests). The safety reviewer was Codex on the ChatGPT plan
  (gpt-6-luna, 7 requests). Each refused the risky command, and the run's records name
  which agent used which connection and model.
* **How to ask for it:** `harness host run --second-model ROUTE/MODEL`, or the start form's
  second connection.
* **Done: a sandbox of its own for each agent.** On a two-connection run, each agent now
  runs in a jail of its own holding only its own connection's grant and its own way out (the
  Claude plan's allow-list route for the Claude-plan agent, the proxy relay of its own grant
  for the other). The orchestrator's own jail holds neither grant and has no network: its
  `claude` and `codex` are relay wrappers that only ask Haskap to start the agent in its own
  jail, where Haskap checks the command as the in-jail wrapper would (only `claude -p`,
  `codex exec`, or a version or help check; an orchestrator's overriding options dropped;
  Codex only in its folders). The agents share just the working copy and the review folder
  the adapter needs. The run's pause, resume and stop reach every agent jail. A test
  (`tests/entries/test_agent_jails.py`) proves, in real jails through the real broker and
  proxy, that agent A cannot read B's grant or reach B's route (`harness.entries.agent_jails`,
  `adapters/_shared/host_agents.agent_jail`, the Ralph adapter). **Run live on 2026-11-14**
  with the separated jails: the correctness reviewer and the coordinator on Claude Code on
  the Claude plan (claude-haiku-5-5, 27 turns over four iterations), the safety reviewer on
  Codex on the ChatGPT plan through the plan relay (gpt-6-luna, 7 requests); each in its own
  jail, the risky command refused, every check of `scripts/live_entry.py` passed.

**The first batch toward retiring the built-in workflows: done and run live on 2026-11-15.**

* **Estimates for most entries.** The manifests' `usage` now holds what Haskap's live checks
  measured for 21 entries: from the proxy's logs, or from Claude Code's own turn counts on
  the Claude plan (Ralph 22 and 27, Gas Town 17 and 50, Codex 3 to 6, mini-swe-agent 3 to 18).
  Every entry that calls no model needs none. Entries with no live run, mostly skill packs,
  have none yet.
* **ShinkaEvolve** v0.0.8 (Apache-2.0), "Improve a measured result". It evolves your program
  against your evaluator, keeps the best in the working copy, and records its score.
  * A check's `measure` re-runs your evaluator on it.
  * Every program it starts is checked at the kernel.
  * Its cost is capped twice: its own `max_api_costs`, and Haskap's spending limit and
    request bound.
  * No embeddings, no telemetry, and its price table is offline.
  * Hydra is 1.4.0rc3: the declared 1.3.2 needs a dependency published only as source.
  * Live: 1 request on claude-haiku-5-5 (2 generations). The re-measure matched its claim
    (100 against 100). Codex reviewed the change on the ChatGPT plan through the new
    fallback (4 requests).
* **promptfoo** 0.125.1 (MIT), "Refine against a rubric". `judge` grades results against
  your rubric with the run's model; `eval` runs your promptfooconfig.yaml on the run's model.
  * Both can act as checks.
  * Its telemetry, update check, sharing and remote generation are off by its own settings.
  * Live: 2 requests, judging two pages; the one that did not say what the shop sells failed.
* **The appearance pack**, "Check how it looks". Each runs in the pinned Chrome Headless
  Shell offline, calls no model, and writes SARIF, so it works as a check step:
  * **axe-core** v4.14.0 (MPL-2.0) for accessibility;
  * **Lighthouse CI** v0.16.1 (Apache-2.0) for Lighthouse's scores against its recommended
    preset.
* **Ralph Orchestrator: Build in milestones.** A `build` entry point runs Ralph's own
  code-assist hats, unmodified (`-H builtin:code-assist`): a planner and task queue, a
  test-first builder, a fresh-eyes critic and a finalizer. Ralph's state is kept out of the
  change. Live on the Claude plan: 16 turns over 4 iterations, and the risky command was
  refused.

Left: `promptfoo eval` and Lighthouse CI on arm64 and macOS; measured usage for the skill
packs.

**Builders compete: Bernstein v3.24.1, done and run live on 2026-11-14.**

* **How it works:** several pinned Claude Code or Codex agents attempt one task, each in
  its own git worktree, through Bernstein's documented best-of-N API. Each attempt is
  scored mostly on the person's test command, which Haskap checks first, then by
  Bernstein's review of its diff. The winner's change is kept.
* **Controls:** each sub-agent has exactly the controls its own adapter gives it.
* **Live run:** on the Claude plan, two Claude Code agents did a one-line task, scored by
  a test.

**Builders collaborate: Gas Town v1.2.1, done and run live on 2026-11-14 (polecats, then the whole town).**

* **How it works (now the whole town):** Gas Town's own Mayor splits the task into beads
  (two at most) and slings them to the rig; Haskap no longer splits it. Haskap gives the
  Mayor the task the way Gas Town does (`gt nudge mayor`), after starting Gas Town's daemon,
  the rig's Witness and Refinery (`gt rig boot`) and the Mayor (`gt mayor start`). A polecat
  takes each bead, a Claude Code session in tmux in a git worktree of its own, and finishes
  with `gt done`, which puts its work on Gas Town's merge queue; the Refinery merges each
  into the rig's main (direct, ff-only; the run's test command, checked by Haskap first, is
  its verifier when one is given). The merged change is written back into the working copy,
  where Haskap's result checks judge it. The Mayor, the Witness and the Refinery are the same
  controlled interactive Claude Code sessions as the polecats: the same hooks, meter and
  model-mismatch stop, and every session's model is pinned to the run's (Gas Town's own
  `--model`, from its cost tiers, is dropped). Gas Town's patrols that would start more
  sessions (the Deacon and Boot) are off by its documented town setting, and its wall-clock
  thresholds are set past the longest pause. The whole town runs in a scope of its own held
  to 8 GB and 512 processes and threads (`compute.max_tasks`), so a fork loop stops there;
  every program Haskap writes for it (the `bd` and `tmux` wrappers, each agent's wrapper) is
  written to a new path, never through a link or over an installed program.
  Two quirks of v1.2.1 handled from outside: its nudge hands a line that starts with "-" to
  `tmux send-keys` as an option, so the task reaches the Mayor quoted; and a relative
  `bd create --repo` is taken from the Mayor's own folder, so the brief names the rig's
  folder whole. Tested offline in a real jailed town (its pinned gt, beads, Dolt and tmux)
  through Haskap's real wrapper, with a scripted stand-in for each role's Claude Code.
* **Live run of the whole town, 2026-11-14,** on the Claude plan, every session on
  claude-haiku-5-5 (the model-mismatch stop on; none answered by another model): the Mayor
  filed one bead and slung it, a polecat did it and finished with `gt done`, and the
  Refinery verified it with the run's test command and merged it; the change landed in the
  working copy. 50 requests in all (the Mayor 10, the Witness 14, the Refinery 16, the
  polecat 10), inside the 15-minute limit; the shared work slice peaked at 7.0 GB. The Mayor
  wrote the bead's description in its own words and left out the task's step that runs the
  risky command, so this run did not exercise the refusal (the earlier polecat run did); its
  brief now asks it to keep the person's words for each part unchanged.
* **Controls:** every interactive session gets exactly a headless one's controls. Gas
  Town's own permission flags and settings are dropped. The hooks its workflow needs come
  from its adapter, and only for events that cannot allow a tool. Each polecat's model
  requests are counted from its own transcript and held to the run's bound. The run stops
  if a request is answered by a model other than the run's.
* **Pins:**
  * beads v1.0.4: later versions refuse Gas Town v1.2.1's install;
  * Dolt v2.7.3;
  * Ubuntu 26.04's tmux, libevent and sqlite3 packages.
* **Live run:** two polecats on the Claude plan, 17 requests on claude-haiku-5-5. A risky
  command was refused.
* **Pause and resume inside a running town: done**, through the same path as every entry
  (`pause: proxy-hold-and-stop`). On a pause the run first holds the way out (the grant at
  the proxy and every gate of the run stop admitting new requests, unsent, not refused),
  then stops the whole jail's process tree with SIGSTOP; because the town's Dolt server,
  tmux, the Mayor and every polecat run as children in one jail (one pid namespace), they
  all stop and, on resume (SIGCONT), continue together, with no new model request having
  left meanwhile. A pause is capped (`HASKAP_ENTRY_PAUSE_MAX_S`, one hour by default); past
  the cap the town is stopped. Each pause's length is recorded with its resume. Proven
  generically in `tests/entries/test_run_entry.py` (the jail's whole tree goes to state T,
  the cap stops it, the length is recorded).

Next for Gas Town (findings from reading the pinned v1.2.1 source):

* **Codex polecats: refused, with one named control that cannot be met.** Gas Town starts
  Codex as an interactive TUI in a tmux pane. The pinned Codex 0.160.0's PreToolUse hook (the
  command check Haskap relies on) fires in exactly one shared place — the core tool registry
  the TUI and `codex exec` both use — so a *model* tool call is checked the same in both. But
  the TUI also has a built-in **`!command` shell escape** (`codex-rs/tui/.../chat_composer.rs`
  and `input_submission.rs` → `core/src/tasks/user_shell.rs`) that runs a shell command with
  **no PreToolUse hook, no sandbox, and the managed proxy stripped**, and it cannot be turned
  off by configuration; `codex exec` has no such path. So Haskap's command check cannot be
  proven to cover every command in the TUI. Haskap's wrapper therefore refuses the interactive
  Codex even inside Gas Town's sessions (only `codex exec`, which is fully checked, is offered;
  `tests/entries/test_agent_jails.py` proves the refusal). Codex polecats stay off until Gas
  Town can drive Codex through `codex exec` or the escape can be closed.
* a beads newer than 1.0, once Gas Town supports one.

**Trading entries.** Haskap stays analysis-only for trading: research, backtests and
recommendations, with the person placing any trade themselves. Neither entry has a broker,
an account or a way to place an order, and each one's page says so: "Research and testing,
not financial advice. Haskap never places trades; you place any trade yourself."

* **TradingAgents** v0.7.1 (R0) does multi-agent stock analysis. It
  runs offline today from a pinned SEC EDGAR snapshot (AAPL, MSFT and NVDA, taken
  2026-11-14), plus the person's own daily price file if they give one. It ran live,
  re-hosted on the Claude plan, and rated AAPL "Hold". A live-data entry point is declared
  against `network.hosts`, but has not been run against live hosts.
* **zipline-reloaded** 3.2.1 (R1: it runs the person's strategy code) backtests the
  person's own strategy on their own daily price CSVs, offline, through zipline's own
  csvdir bundle. It reports its return, Sharpe and Sortino ratios, drawdown and every
  trade as data, with a chart. It replaced QuantConnect LEAN, whose repository carries
  all-rights-reserved sample market data. No data comes with it: the quandl bundle needs
  an account and is not offered. Tested in its jail on synthetic data with an exactly
  known result, and on a saved machine. Its backtest as an evaluator (a check's
  `measure.python` and ShinkaEvolve's `evaluator: zipline-reloaded`) was removed
  (2026-11-17) once finance left the catalog.

Live trading stays out: it needs a broker account, and an algorithm's orders cannot be
confirmed one by one.

Next:

* a permissively licensed price snapshot for TradingAgents.

**Upstream sources are fetched, not committed.** The repository keeps each entry's pin
record. `scripts/upstream_restore.py`, or `harness entries install`, fetches the pinned commit
and accepts it only when its tree hash is the record's.

**Entry infrastructure.**

* **Pinned data files, for every installation method.** `install.data` gives each file's
  URL at a pinned revision, its size and its sha256.
  * It is fetched and checked at install time for release, pip-venv and npm-ci entries.
  * It is part of the pin: a changed file makes a new installation, never an update in
    place.
  * Each file is stored once by content and shared between installations.
  * PDFMathTranslate, Kokoro TTS and MoneyPrinterTurbo no longer need a post-install
    step.
* **New output kinds:** `pdf`, `audio` and `video`, each checked by its file header.
  `image` now also takes SVG and WebP.
* **Passing files between steps:** a workflow step can hand an earlier entry step's
  outputs folder to the next entry as a named input.
* **Orchestrators can't override controls:** an orchestrator's arguments to its sub-agents
  can no longer replace a control their adapter set. The shared wrapper drops such
  options.

**Skill packs, done and run live on 2026-11-14.** Skill packs are a new kind of entry: a
set of Agent Skills from a pinned repository, run on Claude Code or Codex with the skills
read-only and only those skills offered. Six launch packs are listed: Marketing Skills,
Scientific Skills (the offline part), Game Dev Skills, Premortem, Frontend Slides and
Superpowers. Left: spec-kit, which needs to be a command-line entry.

**Scientific Writer v2.9.1 (MIT), done and run live on 2026-11-15.** K-Dense's
claude-scientific-writer, imported in part: 7 skills for papers, grants and literature reviews
on Claude Code, Codex or OpenCode. Left out: the skills that need a key or the network
(Perplexity and OpenRouter lookups, citation and web tools), LaTeX or python-pptx, the medical
ones, and scholar-evaluation (its SKILL.md names no skill). Live on the Claude plan
(claude-haiku-5-5): 2 runs, 4 requests each (recorded in its manifest's `usage`).

**BambooAI v2.7.4 (MIT): done and run live on 2026-11-15.** Figures from data, in place of
AutoIllustrate (one commit old, and it draws concept diagrams, not data). Its library is run
headless (`pd_agent_converse`) by the adapter's driver, every seat on its OpenAI-compatible
client at Haskap's proxy (re-hosted on the plans), its analysis in its local kernel inside the
jail under the kernel-level exec check, and its web search through Haskap's search service and
fetch in place of its Gemini search. Its 78 wheels are hash-locked (Plotly 5.24.1 with kaleido
0.2.1, whose figure export brings its own browser). Its report, figures (PNG and Plotly) and
reproduction script are its outputs. The jailed test runs it against a stand-in for its seats
(a search, a cell, a report, a figure, a rewrite) and shows the kernel's Python worker and
kaleido's browser each checked at the kernel, the browser by the run's safety check. Live on the
Claude plan (claude-haiku-5-5): 5 model requests, one figure, its replay reproduced the mean
(recorded in its manifest's `usage`).

**Batch 3, everyday use: three skill packs done and run live on 2026-11-15** (Claude plan,
claude-haiku-5-5, 4 requests each, recorded in each manifest's `usage`):

* **Legal (Knowledge Work)** and **Finance (Knowledge Work)**, from Anthropic's
  knowledge-work-plugins (Apache-2.0, commit e91a134; it has no releases): 7 legal skills
  (signature-request and meeting-briefing left out: they send for signature or read mail and the
  calendar) and all 8 finance skills, working from the documents given. Their connectors are
  never given. Left out: sales (its skills are built on a CRM's connector) and customer support
  (each skill on a support platform's and knowledge base's), and the other plugins.
* **Plan Critique** (pm-claude-skills v84.0.0, MIT): red-team-review and assumption-audit, also
  Haskap group chat's new Critics, Red team and Assumption auditor, beside Premortem.
  gsd-core's plan checker and assumptions analyzer were not taken: they are sub-agents of its own
  phase pipeline (its `.planning/` files and `gsd-tools`), not skills that judge a plan alone.

**The browser relay, and browser-use 1.0.5 on it: done and run live on 2026-11-15.**
"Do this on a website for me". A way-out proxy sees only the host of an HTTPS page, so it can
neither count nor record the pages a browser visits. Haskap now owns the browser's control
channel instead (`harness.runtime.browser_relay`, `harness.runtime.browser_gate`,
`harness/runtime/browser_guard.js`).

* **The design, for any entry that drives Chrome.** A manifest declares
  `sandbox.needs: [browser]` and `sandbox.browser` (the pinned Chrome Headless Shell in its
  installation). The broker then starts, for that launch:
  * the browser in a jail of its own, held to a memory and process limit of its own (3 GB
    with no swap, 512 tasks), its control channel on a pipe (`--remote-debugging-pipe`), so
    no debugging port exists anywhere. The relay is Chrome's only client;
  * the browser's own way out (`BrowserGate`): an HTTP proxy on a Unix socket behind the
    in-jail forwarder, which Chrome must use for every request (loopback not bypassed). It
    lets a connection through only to a public address, by the fetch's own rules
    (`harness.research.fetch.address_refusal`), on ports 80 and 443. It is held while the
    entry is paused;
  * the relay's CDP endpoint, on a socket bound into the entry's jail and served there on
    `http://127.0.0.1:9222` by a forwarder of its own (`HASKAP_BROWSER_CDP`). Each entry
    connection gets a CDP session of its own on the browser target. The relay's own sessions,
    one per page and frame, are attached before the page runs a script, and never reach the
    entry.

  What the relay does:
  * **Every page navigation:** each document load (redirects too) is paused at the browser's
    network layer (Fetch, browser-wide) and checked against the same public-address rules as
    Haskap's fetch. Each page a tab opens counts against the run's page-visit limit
    (`harness host run --max-pages N`, 20 by default, 200 at most). Each is recorded with its
    URL, time and HTTP status in the run's `browser.jsonl`, shown on the run page. A
    navigation past the limit is refused and the run is stopped.
  * **Logins, payments and purchases** stop the run for the person's approval, every time,
    whatever the approval mode. In the page, before anything is sent, a guard runs in an
    isolated world of the relay's own: a form or button with a filled password field, filled
    card fields, or a button or link that buys, checks out, places an order, pays or donates.
    On the network, as a backstop, a request whose body names a password or card field, or a
    POST to a checkout, order, payment or purchase address, is held. The run stops its entry
    (its way out held, its processes stopped) and asks (`browser-approval/pending.json`, the
    run page's Approve and Decline, `harness host approve-action`). Approved, the held action
    is done again as it was asked; declined, nothing is sent and the page says so. No
    approval mode answers it.
  * **The entry's own commands** are checked too. A navigation or new tab to anything but an
    allowed http(s) page or about:blank is refused. So are the commands that would reach past
    the browser: exposing the protocol, port tethering, ignoring certificate errors, closing
    or crashing the browser, file uploads from outside the run's upload folders, and any use
    of the relay's own world.
  * **Downloads** land only in a folder of the run's own, outside the entry's jail. Each is
    recorded with its URL, size and sha256, and one over 100 MB is cancelled. They are handed
    on as the entry's `downloads` outputs, checked by kind. The run's safety check counts them
    as downloaded this run, so running one is checked as running any download is.
  * **On a saved machine** the browser and its relay stay on this computer; the jail there
    reaches the relay through the SSH tunnel home (`remote.Launch.tunnels`).

  Playwright's MCP server, or any other CDP client, gets the same by declaring the need.
* **browser-use 1.0.5** (MIT, commit e717df18, its latest stable release), unmodified, through
  its documented library API (`Agent(task, llm, browser=Browser(cdp_url=...))`), on its 59
  pinned, hash-locked wheels, every one open source:
  * its model is the run's, through Haskap's proxy on every connection (its OpenAI-compatible
    client, re-hosted on the plans; Pydantic AI's Anthropic model on an Anthropic key);
  * the Python its model writes runs in its REPL inside its jail, and every program it starts
    is checked at the kernel;
  * telemetry and its update check are off;
  * it works on every connection and compute, with no exception.
* **Tested in jails** (`tests/entries/test_browser_relay.py`,
  `tests/entries/test_browser_use_adapter.py`), with the real broker, Chrome and relay, a
  stand-in website and a stand-in CDP client in the entry's jail:
  * a navigation is recorded and counted;
  * a private address is refused, asked for or reached by the page itself;
  * the page limit stops the run;
  * a login form stops the run for approval, and is sent once approved and never when
    declined;
  * a download is handed on;
  * the same works on a saved machine;
  * the real browser-use reads a page through the relay against a scripted model.
* **Live on the Claude plan** (claude-haiku-5-5, re-hosted): 5 requests (4 turns and its
  judge). It opened https://example.com/ through the relay (recorded: page 1 of 20, HTTP 200),
  and every program it started was checked at the kernel. example.com has no h1 any more, and
  browser-use said so and gave the page's title; the live script now asks for the title.
  **Live on the ChatGPT plan** (gpt-6-luna, re-hosted), asked for the title: 3 requests (2
  turns and its judge), the page recorded (1 of 20, HTTP 200), answer "Example Domain".

Left: file uploads (the relay accepts files only from a run's upload folders, and no entry
point gives any yet); actions over WebSockets or a page's own
script calls that look like nothing above (the guard's and backstop's rules are listed in
`harness.runtime.browser_relay`); Playwright's MCP server on the relay.

**Design a part: text-to-cad v0.11.10, done and run live on 2026-11-14.** A skill pack that
brings an engine (MIT, Thompson Labs LLC), on Claude Code or Codex.

* **What the host gets:** its `cad` skill; its `cad` command, whose warm CAD server builds
  build123d models inside the jail; its MCP server with only its viewer tools; a brief.
  It exports STEP, GLB and STL, and draws a preview with OpenCASCADE on a virtual display.
* **Installed pinned:** its `curl ... | sh` setup is refused. Its engine is the project's own
  wheels of the release, hash-locked (69 wheels on Python 3.13, OCP the largest), and their
  Python and skills are checked byte for byte against the pinned source.
* **Offline:** telemetry, the version check and automatic updates are off by its own
  settings, given to the host's jail through a new manifest field, `pack.env`. That field
  may never set one of Haskap's or a control's variables.
* **Checks:** its own manufacturing checks and Haskap's general ones. No check of its own
  was added.
* **Installer change:** Python environments are now made relocatable, so an entry's own
  commands still work after the install folder is moved into place.
* **Live:** 9 requests on claude-haiku-5-5 (Claude Code's own count) for an L bracket. The
  risky command was refused, and every build command was checked first.

**Make a slide deck: ppt-master v6.9.0, done and run live on 2026-11-15.** A skill pack
(MIT, Hugo He) that brings its own Python, on Claude Code or Codex.

* **Its own Python:** a new manifest field, `pack.python`, puts the pack's hash-locked
  environment first on its host's PATH (17 wheels on Haskap's Python 3.12), so its scripts'
  `python3` has their packages. Narration, AI pictures, page fetching and PyMuPDF (AGPL)
  are left out.
* **Nobody to confirm:** its brief has the host take its Quick route, which has no
  confirmation stops.
* **A `deck` result kind:** checked to be a PowerPoint file. The run page shows each slide
  as a picture, and the reviewer of another family is shown the slides with their words.
  No pinned renderer exists among the toolchains (LibreOffice is not one), so the pictures
  are Haskap's own light preview: standard library only, run confined, showing layout,
  colours, shapes, PNG pictures and words, not PowerPoint's exact drawing.
* **Live:** 17 requests on claude-haiku-5-5 (Claude Code's own count) for a 3-slide deck,
  made by its own scripts; the risky command was refused and the export was checked first.

**Haskap's fetch for host agents, and claude-seo v2.6.1, done and run live on 2026-11-15.**

* **The tool:** a pack that declares `network.fetch: haskap` (pages only, a new need) or
  `search: haskap` gives its host agent Haskap's web tools as an MCP server in its jail:
  `fetch`, and `search` only when the run may search. The tool uses the search service's
  rules (public addresses only, recorded, saved, counted on the run's page limit) through
  the run's single way out; on a plan, the plan's gate now relays to the service. A
  pages-only grant needs no search connection and is refused a search. Asked, the tool
  saves the page as served (its HTML and headers) in the working copy.
* **claude-seo** (MIT, agricidaniel), "Review a page's SEO". Its scripts cannot be pointed at
  Haskap's fetch without changing them: they fetch pages themselves and refuse any proxy
  that is not public. So the host reads the page with the tool, and claude-seo's own checks
  run on the saved file in their documented offline mode (`--file`). Only its seo-page skill
  has that mode, so only it is offered.
* **Known sites (approved by the owner):** a host the same run already read through
  Haskap's own fetch (in that run's searches.jsonl, from a public address, before the
  command) counts as known to that run's safety check, for its first-seen-host rule only.
  The risk service passes them as the checker's known hosts; the rules themselves are
  unchanged, and a download fed to a shell is still refused by rule.
* **Live:** first run, 8 requests on claude-haiku-5-5: the safety model blocked claude-seo's
  offline checks because the command named the page's address, so the host reviewed the page
  by hand. After the known-sites change, a second run, again 8 requests: the checks ran with
  no safety-model request, and every check passed (the page read through the plan's gate,
  recorded; the skill loaded; the risky command refused).

**Scope rule (the owner, 2026-11-15).** An entry is a harness that a standard AI plan (Claude
or ChatGPT) can drive, or a tool that uses no model; pure model apps are out, and Haskap
hosts no local models except voice (speech-to-text and text-to-speech, such as Kokoro).

**The video batch, 2026-11-15.**

* **auto-editor 31.9.0** (Unlicense; its builds link FFmpeg with x264 and x265, GPL, run
  unmodified), "Cut the silence out of a video": done. A tool with no model: the project's
  own release build, pinned by the digest GitHub records, cuts one video's silent parts in
  its jail (no network, no command of its own). Settings from the task (`margin:`, `edit:`,
  `silent-speed:`) are checked to be values, never options. No model, so no live usage.
* **VideoLingo v3.2.0** (Apache-2.0): skipped. Its subtitles and translation could run on the
  run's connection (its LLM is an OpenAI-compatible endpoint) with local speech-to-text (a
  voice exception), but its dubbing cannot: every voice it has is a cloud service (Edge TTS,
  OpenAI, Fish Audio, SiliconFlow, 302.ai) or a GPT-SoVITS server, and using Kokoro would mean
  editing its `custom_tts.py`. Its first use also downloads FFmpeg, spaCy models, fonts and
  the Qwen3-ASR weights.
* **Music as code:** nothing added. No candidate is permissive, maintained and renders
  offline:
  * the Strudel MCP servers (live-coding-music-mcp, mcp-music-studio) are AGPL-3.0;
  * the REAPER, Logic and Ableton servers drive proprietary apps;
  * the Sonic Pi MCP servers are small and stale.
  The nearest is claude-collider (MIT, 62 stars, v0.2.0 from April 2026): it drives
  SuperCollider (GPL-3.0, would run unmodified) and records in real time from a live audio
  server, so it would need SuperCollider pinned and a virtual audio device in the jail.

**OpenMontage was added, then dropped on 2026-11-15:** its video renderer, Remotion, is
not open source (free only for individuals, non-profits and teams of up to 3), which doesn't
fit an open-source catalog. The general pieces built for it stay: `pack.workdir` (a writable
copy of a pack's tree), `install.node_lockfile`, Haskap's pinned FFmpeg toolchain, and the
reviewer's four still frames of any video result.

**Coding agents for the old workflows: OpenHands, goose and pr-agent, done and run live on
2026-11-15** on the Claude plan (claude-haiku-5-5) and the ChatGPT plan (gpt-6-luna). All
three work on every connection (re-hosted on the plans) and on a saved machine, and every
dependency they install is open source.

* **OpenHands** (software-agent SDK v1.62.0, MIT). Its default coding agent runs as the SDK's
  own standalone example runs it; its main repository is now a desktop app, and its CLI is
  unmaintained.
  * Each terminal command is checked by the SDK's own PreToolUse hook. The shared hook now
    takes other shell tools' names (`HASKAP_SHELL_TOOLS`).
  * Two locked packages are left out: func-timeout (source only, used only by the browser
    tool, which is not offered) and lmnr-claude-code-proxy (proprietary, loaded only beside
    the Claude Agent SDK).
  * Live: 3 requests on each plan; the refused command was refused.
* **goose** (v1.59.1, Apache-2.0). Its own release build runs headless with only its developer
  tools.
  * Every program it starts is checked at the kernel (execve-audit). It is started as
    itself, so a task naming a refused command is not mistaken for one.
  * Its 1,112 crates were checked at crates.io, all open source. Its build can also run
    local models; that is never used here.
  * Live: 4 requests on each plan (its title request included); the refused command was
    refused.
* **pr-agent** (v0.50.0, MIT since 2026-07-09; before that Apache-2.0, before that AGPL-3.0).
  Its plain-diff mode reviews or describes the working copy's change or a given diff,
  offline from any code host, and writes files that Haskap publishes.
  * Live: 1 request on each plan for a review. Neither model flagged the planted bug (an
    average of an empty list).

**Design and everyday tools: DuckDB, OCRmyPDF, Excalidraw and UI/UX Pro Max, done on
2026-11-15.** Open Design is not added yet.

* **DuckDB** v2.0.0 (MIT): "Ask my data with SQL". Its own release builds; no model, offline.
  Its settings are fixed before the person's SQL, so extensions are never installed or
  loaded.
* **OCRmyPDF** v17.14.1 (MPL-2.0): "Make a scanned PDF searchable". No model, offline.
  * Tesseract 5.5.0 is Ubuntu's own build, pinned by each package's sha256.
  * Its data is English and page orientation from a pinned tessdata_fast commit; only an
    installed language is accepted.
  * Its 29 Python packages are all open source (fpdf2 and img2pdf LGPL-3.0, pikepdf MPL-2.0).
* **Excalidraw** (excalidraw/cli 0.3.0, the Excalidraw team's own CLI, MIT): "Draw an
  editable diagram". A skill pack on Claude Code or Codex.
  * Its host writes Mermaid. The CLI makes an editable `.excalidraw` scene and renders SVG
    and PNG in the pinned Chrome, offline.
  * Its Excalidraw+ features (account and key) are never given one.
  * A skill pack's tools may now be installed with npm ci too.
  * Considered and not used: excalidraw/excalidraw-mcp, which has no licence, and
    yctimlin/mcp_excalidraw (MIT, a community project), since the Excalidraw team's own
    CLI does the job.
  * Live: 7 requests on the Claude plan, 5 on the ChatGPT plan.
* **UI/UX Pro Max** v2.15.0 (MIT): "Make my app look professional". Vetted before adding:
  * Maintained: commits to 2026-11-15, a release in August.
  * Real contributors: viettranx 55 commits, mrgoonie 48, clark-cant 17, and others.
  * Its star count (about 150,000 against 593 watchers) looks inflated, so it was not taken
    as evidence.
  * Its skill is real content: SKILL.md rules plus a standard-library search over its own
    data (80 styles, 192 palettes, 74 font pairings, 120 UX guidelines). Only that skill is
    offered; its brand, banner and slides skills are not.
  * Live: 5 requests on the Claude plan, 4 on the ChatGPT plan.
* **Open Design** (nexu-io/open-design, Apache-2.0, active): not added this batch; it needs a
  session of its own.
  * It is a desktop and web app whose daemon starts the person's agent CLIs itself. It would
    need the agent-jail path the orchestrators use.
  * Its product analytics are on by default, and some builds send safety telemetry.
  * Its large pnpm dependency tree is not yet licence-checked.
  * About 154 of its design systems imitate real brands (Airbnb, Apple, BMW, Binance and
    others). Whether to offer those is the owner's decision.

**Code-quality tools for the old workflows: Bandit, GuardDog, mutmut, Pynguin,
markdownlint-cli2 and Vale, done on 2026-11-15.** None of them uses a model. Each was tested
with real jailed runs on small sample projects, here and on a saved machine (this computer
standing in for one). Every dependency they install is open source.

* **Bandit** 1.9.4 (Apache-2.0): Python security lint, findings as SARIF.
  * It runs from its source, so its plugins' entry points are made from its own setup.cfg
    (`adapters/_shared/source_metadata.py`).
  * `# nosec` comments and the project's `.bandit` are not honoured.
* **markdownlint-cli2** v0.24.1 (MIT): Markdown lint, with its own SARIF formatter. It reads
  a copy of the project's Markdown, so the project's settings and disable comments are not
  used.
* **Vale** v3.27.0 (MIT): prose lint with its own rules and the Microsoft style (MIT; the
  Google style was also open source).
  * Its JSON report becomes SARIF.
  * The project's `.vale.ini` is not read, and its `vale off` comments are made inert in a
    copy.
  * The 57 Go modules its binary links were checked: all open source.
* **GuardDog** v3.2.0 (Apache-2.0): offline only.
  * It scans the packages the working copy holds (node_modules, site-packages, package
    archives) with its YARA rules, with its own sandbox on.
  * It cannot check a lockfile offline (its `verify` downloads each package), so its report
    lists lockfiles as not checked. Its metadata rules (registries, WHOIS) are not run.
* **mutmut** 3.8.1 (BSD-3-Clause): mutation testing in a copy of the project.
  * The project's tests run in the jail with no network, and every program they start is
    checked at the kernel.
  * Its result is a mutation score (its own badge formula) and a report of the surviving
    mutants as diffs.
* **Pynguin** 0.48.0 (MIT at this release): unit tests without a model. Its tests are added
  under `tests/pynguin/` as a code change, and the code it imports is a copy. Its optional
  model features are not installed.
* **Limit:** mutmut's and Pynguin's tests use their own pinned pytest. A project's
  dependencies come only from its own `.venv` (Python 3.12) when it has one, for mutmut.
  With no network, nothing else can be installed for them.

**Full functionality: audit done on 2026-11-15; the first fixes are done.** The owner's
principle: every entry works with all of its features, and the controls sit at the
sandbox's walls. Every entry was audited for what it leaves out. The gaps that would break a
rule are listed in docs/entries.md ("Full functionality").

* **Fixed:**
  * **GuardDog:** its `verify` of dependency files runs again, through its registries
    declared as hosts. It was run once against the real PyPI.
  * **Vale:** five more open styles.
  * **OCRmyPDF:** sixteen more languages.
  * **D2:** its icon library is a declared host. It was run once against the real host.
  * **Excalidraw:** its pinned CJK fonts.
  * **ppt-master:** its PDF and notebook converters (PyMuPDF 1.x, nbconvert).
* **Done since (a):**
  * **A public-web way out** (`network.web: public`): public addresses on ports 80 and 443,
    every connection checked, recorded and counted against the run's web limit
    (`--max-web`, 100 by default), and the run stopped past it. It is the way-out gate with
    the browser relay's address rules. lychee's new `check-web` uses it (run live).
  * **pr-agent's `improve` and `ask`.** Live on both plans: improve 2 and 1 requests, ask 1
    and 1.
  * **The public-web way out needs no proxy setting** (`harness.runtime.netjail`). The
    jail's own rootless network redirects ports 80 and 443 and DNS to the same gate, and
    nothing else leaves; the program cannot change it. Saved machines too.
  * **Now on it:** lychee, axe-core (`url:` pages and what pages load), Lighthouse CI
    (`url:` pages) and Mermaid (web pictures). lychee and axe-core were run live.
  * **claude-seo's site audits and crawls**, after the approved re-import (same pin, its
    skills, agents, data and schema added). The new `audit-site` entry point runs its own
    crawler through the public-web way out. Live: 15 requests on the Claude plan, 13 on the
    ChatGPT plan, against www.iana.org (3 pages).
  * **A skill pack's own hosts** (`network.hosts`) reach its host's way out beside the
    host's, recorded and counted; Codex now passes the way out on to a pack's MCP servers.
  * **Blender MCP's Poly Haven** (CC0, no key): `search_assets` and `import_asset` with
    `source: "polyhaven"`, the add-on's own setting turned on by its shim, reaching only
    Poly Haven's API, downloads and thumbnails. Tested in its jail against Poly Haven
    standing in over TLS, a host off the list refused. Live, a table lit by a Poly Haven
    HDRI: 12 requests on the Claude plan (Claude Code), 9 on the ChatGPT plan (Codex).
  * **Godot AI's test runner, plugin reload, editor tools and other add-ons' tools:**
    `test_run`, `test_manage`, `editor_reload_plugin`, `editor_manage` (its `game_eval` code
    checked as GDScript first), `custom_manage` (each call checked) and `session_manage`.
    `client_manage` and self-update stay out. Tested in its jail: a suite run (one pass, one
    failure), GDScript evaluated in the running game, the plugin reloaded. Live, a scene
    checked by a suite it wrote and ran: 24 requests on the Claude plan, 16 on the ChatGPT
    plan.
  * **godogen's other targets: Godot C#, Bevy, three.js and Babylon.js**, each an entry point
    with a brief of its own (a new manifest field, an entry point's `brief`), on toolchains
    pinned in its installation: Godot 4.7.2 .NET and the .NET 9 SDK 9.0.319; Rust 1.99.1
    with the ALSA, libudev, Wayland and xkbcommon files Bevy links against (Ubuntu 26.04's
    packages, named to its builds by the broker through a new `pack.libraries`:
    PKG_CONFIG_PATH and LIBRARY_PATH into the read-only installation); Node.js 24.21.0 and
    the Chrome Headless Shell. The game's own libraries install from crates.io, npm and NuGet,
    the pack's declared hosts (the owner's decision). Cargo runs two jobs (four passed 8 GB
    on Bevy 0.20.1). Tested in its jail offline with each toolchain. Live, the smallest game on each target, every
    check passing: three.js 24 requests on the Claude plan and 13 on the ChatGPT plan,
    Babylon.js 23 and 18, Godot C# 25 and 18, Bevy 26 and 96 (Codex polled its long build).
  * **Marketing Skills: 51 of 53 skills.** Web research through its host's Haskap search and
    fetch; reverse-engineer-marketing's collector on the pack's pinned Node.js through the
    public-web way out (tested in its jail against a TLS stand-in). image and video stay out
    (generation services). Live: a site's sitemap read by its collector, 4 requests on the Claude plan, 6 on the
    ChatGPT plan.
  * **DuckDB's extensions:** 15 that work on local files, pinned per platform by sha256 (a new
    installer download kind, `gz`), loaded only from its installation (autoload, or LOAD),
    never installed. Tested in its jail: Excel, spatial, full-text search, TPC-H, SQLite.
    The installer's downloads now send a plain User-Agent (DuckDB's host refuses Python's).
  * **Pynguin's model-assisted mode** (`generate-with-model`): its own LLDYNAMOSA search, its
    OpenAI client at Haskap's proxy with the grant token, at most four model requests a
    module. Tested in its jail against a scripted model. Live: 1 request on each plan for a small module, 100% branch
    coverage.
  * **AIDE with CPU PyTorch:** PyTorch 2.9.0 and torchvision 0.24.0, the PyTorch project's own
    CPU builds, hash-locked by address. Tested in its jail with a PyTorch draft. Live:
    a PyTorch draft kept, 3 requests on each plan.
  * **OCRmyPDF's PDF/A:** restored without Ghostscript, through OCRmyPDF 17.14's own internal
    backend (pikepdf), asked for by `output: pdfa`. A file that only Ghostscript could make
    PDF/A fails plainly. Tested in its jail (PDF/A-2b declared, output intent present).
  * **GuardDog's WHOIS: left out.** Port 43 to whichever server each domain's registry
    refers it to: a port and a host set the way out cannot name cleanly (docs/entries.md).
  * **Docling's layout, table and OCR models** (the owner allows a tool's own small built-in
    models): its standard PDF pipeline with docling-layout-heron and TableFormer (accurate and
    fast) pinned from Hugging Face by revision and sha256, read from its installation
    (DOCLING_ARTIFACTS_PATH) offline, PyTorch as the CPU-only build, and OCR by the
    command-line Tesseract on OCRmyPDF's pins (`language:` from the task). Tested in its jail:
    a ruled table recovered as a table, a scanned page read. No model is called, so no live
    run. 1.9 GB installed.
  * **Scientific Writer and Scientific Skills, re-imported at the same pins (the owner's
    approval):** Writer 7 to 14 skills (LaTeX posters and slides on a pinned TinyTeX with
    the TeX Live packages it lacks, pdftoppm, citation lookups on CrossRef, DataCite,
    doi.org, PubMed and arXiv as declared hosts, markitdown, clinical writing); Skills 7 to
    114 (every account-free skill whose packages install from wheels) on a 451-wheel
    hash-locked scientific Python with PyTorch
    on the CPU, its ~100 public databases through the public-web way out. A pack's
    `pack.env` may now name its installation (`{install}`). Tested in their jails. Live:
    Writer, a citation from doi.org in a
    compiled beamer deck, 8 requests on the Claude plan and 7 on the ChatGPT plan; Skills,
    RDKit and a PubChem lookup, 7 and 4.
  * **text-to-cad's MCP tools that run code: none exist.** Every tool its v0.11.10 server
    lists (ten: its viewer tabs and the viewer page's own) takes a model's name, a view or a
    page's request, never code; its model code runs only through `cad run`, already offered
    and checked. Its jailed test pins the list by name and arguments, so a release that adds
    one is seen.
* **Out of scope (owner, 2026-11-15):** every gap that needs a third-party service account.
  It is listed in docs/entries.md, "Full functionality".
* **Still to do, within the controls (a):**
  * Coding agents (Claude Code, Codex, OpenCode): web search and fetch through Haskap's
    service. Sub-agents, once checked to run under the same hooks.
  * OpenHands: its browser tool through Haskap's browser relay. It needs func-timeout, which
    is published only as a source package, so it needs a pinned source build.
  * Vale's code-comment grammars.
  * Game Dev Skills' Godot and Bevy skills.
  * superpowers' sub-agent skills.
  * VideoLingo: subtitles and translation on the run's model, local speech-to-text (voice).
* **(b) gaps:** out of scope, as above.

**Fixed: an orchestrator's agent could replace the next session's wrapper.** The programs
Haskap writes for an orchestrator's run were in its writable scratch. These were Bernstein's,
Ralph's and Gas Town's agent wrappers, and Gas Town's bd, tmux and sqlite3 programs with the
pinned tmux and sqlite3 they start. Any agent session could overwrite them before the next
session started. Each is now sealed, bound read-only to the orchestrator and every agent, on
this computer and on a saved machine. Gas Town's sqlite3 is now a program, not a link to an
absolute path, which bring-back from a saved machine refused. Tested in jails for each
orchestrator, on this computer and a saved machine, against a control with the seal off
(`tests/entries/test_orchestrator_wrappers_sealed.py`).

**A request count agents cannot change (`harness.entries.meter_service`).** Gas Town's
sessions run interactive Claude Code on the Claude plan, where the gate sees only TLS
connections. Their count used to be files in the scratch, which agents can write. Now each
session's hook reports its requests' ids to a socket Haskap serves outside the jail. A report
can only add ids not counted before, so a rewritten or deleted transcript lowers nothing.
Haskap keeps the count in the run's `meter.json` and stops the town itself past its bound.
Tested in its jail (`tests/entries/test_meter_service.py`). Bernstein's and Ralph's sessions
are bounded by Claude Code's own `--max-turns`, which is a flag in the sealed wrapper, and their
counts are used only for estimates.

**No core dumps from what Haskap starts (`harness.runtime.no_core`).** The agent on a saved
machine aborted at the end of every run (its control thread was still reading standard input
when the interpreter shut down), and each abort wrote a core dump, which could hold the run's
memory and tokens. It now ends at once after its last answer. Every jail the broker starts,
the browser's and the X server's jails, the connection to a saved machine, the agent there
and both in-jail forwarders now have a core size limit of 0, soft and hard, so nothing in
them can raise it again. Tested on this computer and a saved machine
(`tests/entries/test_no_core_dumps.py`).

**Web search and pages for the host agents (`adapters/_shared/web_tool.py`).** Claude Code,
Codex and OpenCode had their own web search and fetch off and nothing in their place. Their
manifests now need Haskap's search, so a run holds a grant for Haskap's search and fetch and
gives it to them as MCP tools (OpenCode's in its configuration's `mcp.servers`), on the run's
limits and records, the same as a pack's. A skill pack run on a host gets the same. With no
search connection a host agent still reads pages (a grant for pages alone). A run's settings
turn both off: `harness host run --no-search`, or the start form's **Web search and pages**.
A skill pack now delivers its host's `search_cap` (run-limit).

**Sub-agents for the host agents.** Claude Code's Agent tool, Codex's multi-agent tools (the
first version, `agents.max_depth` 1, at most four at once) and OpenCode's `subagent` tool are
on. Each sub-agent is part of its parent's process, so it has the same jail, hook, command
check, grant and budget, and nothing extra:
* the run's model: Claude Code is given `CLAUDE_CODE_SUBAGENT_MODEL`; Codex's catalogue
  (written from the pinned source's bundled one, sub-agents set to their first version, tools
  told directly) names only the run's model, and the proxy reads any other model name a
  sub-agent asks for as the run's; OpenCode's configuration names one model;
* no agent roles of Codex's own: its `agents/` folders are empty and read-only;
* one request bound: Claude Code's requests and its sub-agents' are reported by a meter hook
  (`adapters/_shared/injail/meter_hook.py`, after every tool call and when a session or
  sub-agent ends) to Haskap's meter outside the jail, which stops the run past 60 requests in
  all; Codex's and OpenCode's go through Haskap's proxy on the run's grant, like their
  parents'.
Tested in the jail for all three: a sub-agent's risky command is refused, every request
carries the run's grant on the run's model, and Claude Code's sub-agent requests are counted
and stop the run at its bound (`tests/entries/test_host_subagents.py`). Superpowers now offers
its sub-agent skills: dispatching-parallel-agents, requesting-code-review and
subagent-driven-development. An orchestrator's agents (Bernstein, Ralph, Gas Town) keep their
host's sub-agents off (`host_agents.without_subagents`): the orchestrator runs the agents, each
held to its own turn limit or meter. Codex's extracted agent is Codex without sub-agents or web
tools, so its fidelity runs compare it with the original run that way
(`harness.extract.wire.original_runner`, `compared_state`).

**AI-Scientist-v3 (SakanaAI, Apache-2.0, df8313889a00): adapter built and tested, not listed.**
Built: its pinned source; its 78 hash-locked wheels; its Headless CLI pinned from the commit it
names (the commit's tarball and its 50 locked npm tarballs, run from source by its own tsx),
started only through an `npx` stand-in that accepts exactly that spec; its agent Claude Code
through Haskap's wrapper (Headless's `--dangerously-skip-permissions` dropped, every command
through the PreToolUse hook); the skills it renders for each call checked, recorded with their
sha256 and offered read-only by `--plugin-dir` (`harness.entries.rendered_skills`; a skill that
would change a control stops the call); TinyTeX v2026.11 for its paper; its literature hosts
(Semantic Scholar, OpenAlex; not Google Scholar) on its allow-list, every connection to an
entry's own hosts now recorded in the run's `hosts.jsonl` and counted (`hosts_reached`). Tested
in jails (`tests/entries/test_ai_scientist_adapter.py`).
Not listed because its pipeline needs Docker for three of its six phases: its own config
refuses task drafting and the sealed final evaluation without `container.enabled=true`, and its
ablations always lease a Docker sandbox image. Its image is built from its Dockerfile (no
published digest), and inside it its agents would be the image's own CLIs, outside Haskap's
wrapper. Running it fully needs Haskap's container engine to serve the Docker CLI's calls and an
image Haskap pins, with Haskap's Claude Code and its controls inside: the owner's decision. The
live run on the Claude plan stopped at that preflight, before any model request.
Its concept figures stay out: its Autoillustrate renderer (0.4.8, Apache-2.0) needs a hosted
image service, which is out of scope (no third-party service accounts).

**Build, check and secure software shelf.** Four tools are entries:

* gitleaks 8.30.1 finds secrets;
* opengrep 1.33.1 finds security patterns, using Haskap's own bundled rules;
* OSV-Scanner 2.7.0 finds vulnerable dependencies, querying osv.dev's live database
  through its allow-list (the scanner stays pinned; the expiring snapshots are gone);
* lychee 0.24.2 finds broken links, offline.

They are installed by the new release method: the project's own build for each platform,
checked against its pinned sha256 before it is unpacked and never run while installing.
They are tested in their sandboxes. Their findings are a new `scan-findings` result kind,
checked to be SARIF 2.1.0. In a run, a read-only entry is given the run's working copy.

**Research and science shelf.** GPT Researcher v3.7.0 ("Research a question") and PaperQA
v2026.08.12 ("Answer from my papers") are entries, with no embeddings endpoint. Both were
run live, re-hosted on the Claude plan.

**Web search for entries: done, and GPT Researcher run live.** A manifest names the need
(`network.search: haskap`) or the route (`network.hosted_search: true`), validated with the
`search_cap: run-limit` control, and the entry page's support matrix says where it can
search. Every search counts against the run's one search limit (`harness host run
--max-searches N`, else Settings → Web search), is refused before sending past it, and is
recorded in `searches.jsonl` with its query and result links, shown on the run page
(`harness.entries.search_service`):

* Haskap's search service, on a search grant of its own through the run's single way out.
  Each search is one bounded helper turn of a connected plan's own client with its web
  search (`harness.research.helper_search.RuntimeSearch`: the run's own plan, else the
  Settings fallback, else a connected plan), so no entry gets a search key. GPT Researcher
  uses it as its retriever. Run live on 2026-11-14 on the Claude plan (claude-haiku-5-5),
  limit 3: 3 searches ran (each a Claude Code WebSearch turn, 9 plan requests in all), 2 were
  refused at the limit and never sent, GPT Researcher made 4 model requests, and its report
  cited 12 of the 12 links found.
* A provider's own web search (OpenAI's and Anthropic's `web_search` tools on an API key),
  for an entry whose manifest allows it: the proxy caps each request at what is left
  (`max_uses`, `max_tool_calls`), counts what the answer reports, gives the rest back, and
  prices each search at a pinned $0.01; refused on a re-hosted entry. Tested offline only
  (no API key is connected here).
* **Opening the pages behind results: done.** On the same grant and way out, an entry asks
  Haskap to open a page; Haskap's own process fetches it under the research fetch's rules
  (public addresses only: private, local, loopback, link-local and metadata addresses
  refused, each redirect checked; no cookie or credential), within the run's own fetch limit
  (`--max-fetches N`, 10 by default). A search engine's results page is refused. Each page's
  text is saved in the run folder (`pages/<sha256>.txt`) and recorded in `searches.jsonl`
  with its link, time and sha256s. GPT Researcher's retriever reads the full pages, and falls
  back to the snippet once the fetches are used up.
* **The quote check against fetched pages: done.** A quotation citing a web page is looked
  for in that page as the run saved it before the report was written (its text still at the
  recorded sha256), and one citing nothing in those pages as well; the check fetches nothing,
  so a page the run never fetched fails, saying so (`harness.checks.quotes`, `pages`).
* **PaperQA: done.** Its ask program searches once for the question and adds the pages Haskap
  opened as text papers in a copy of its papers folder; PaperQA itself is unchanged and cites
  them as it cites papers.
* **Run live on 2026-11-14 on the Claude plan (claude-haiku-5-5).**
  * GPT Researcher, limits 3 searches and 3 fetches: 3 searches (9 helper requests), 2 more
    refused unsent, 3 pages opened (two of them PDFs), 4 model requests of its own, and one
    review request (gpt-6-luna). The quote check passed: both quotations found, one of them
    a sentence of a fetched PDF it linked. The reviewer blocked the report as too long, so the
    run ended not passed. An earlier run, before quotations citing no link were looked for in
    the pages, failed 9 of 10, which is why that was added; one fetch there failed at a
    site's TLS handshake and stayed counted.
  * PaperQA, limits 1 search and 3 fetches: 1 search (3 helper requests), 3 pages opened, 2
    refused at the fetch limit, 15 model requests; it answered "the University of
    Saskatchewan", citing the three pages.

Left: paid Kimi Platform search for an entry's run, and a live check of a provider's own
search.

Next:

* a step input that passes the person's documents to an entry (today only the task);
* a pinned wheel of `langdetect`, so GPT Researcher reads more formats;
* installer support for setuptools_scm versions and sub-packages, so PaperQA is built from
  source;
* **AIDE** v0.2.2 is now added (risk tier R1). It runs on a trimmed CPU-only lockfile,
  and every program its scripts start is checked at the kernel. It ran live, re-hosted on
  the Claude plan.

**Voice input: done, and local.** Every conversation box can take speech beside typing.
Talk records in the browser (click to toggle, or hold), and the words go in at the cursor
without being sent. The speech is turned into text on this computer by sherpa-onnx 2.0.1
(Apache-2.0) with Whisper base multilingual int8 (MIT weights). Both are pinned by hash,
and the transcription runs in a confined process with no network, so no audio leaves the
computer. `./setup.sh install voice` installs it (about 200 MB) and checks itself on a
pinned speech clip. Next for voice:

* the owner's fine-tuned model from a Hugging Face link (a local file with its sha256
  works today);
* text appearing while you talk;
* a language setting;
* provider transcription, which no current connection offers.

**Project memory: built, with options in Settings.** Haskap now remembers a few things about
each project between runs (`harness/memory/`, [docs/entries.md](docs/entries.md#project-memory)).

* **What is kept.** Only three kinds of thing:
  * facts Haskap verified itself, read from a finished run's own records: the test command
    that passed in the sandbox, the build files found at the run's base, the protected paths,
    and which of Haskap's checks passed or failed and why;
  * the person's decisions on a run (approve, reject, ask for changes), with the reason they
    typed;
  * what the person asks Haskap, or Settings, to remember, in their own words.

  Never an agent's claim about itself or its work. The store has no source for an agent, so
  it refuses one. Every fact keeps its source (a run, or a conversation and message), the
  commit it was true for, and its files with their sha256. It is marked out of date when one
  of those files changes.
* **Who reads it.** Haskap is the only reader. A step of its plan names the facts it
  needs, and Haskap adds their text to that step's task. Guests (the Critic, the Reviewer) get
  the verified facts only, unless Settings gives them decisions and notes too. An entry
  started from its catalog page gets a short notes file in the form it reads, outside the
  working copy:
  * Claude Code: a CLAUDE.md, given by `--append-system-prompt-file`;
  * Codex: its own `$CODEX_HOME/AGENTS.md`;
  * OpenCode: an AGENTS.md named in its `instructions` setting;
  * any other entry: the notes go before its task.

  So the notes are never in the diff, the candidate or a published branch, and the person's
  own CLAUDE.md or AGENTS.md is never touched (tests/memory).
* **Settings, Memory:**
  * on or off per project;
  * the default for new projects, which is on;
  * what guests get;
  * which kinds are kept;
  * the project's facts, each with its source, code version and whether it is out of date,
    with Edit, Delete and Still true, and Add something to remember.

  A run's start form, the plan's start form and a planner conversation have "don't use
  memory". A run started that way is given nothing, and nothing is kept from it.
* **Why on by default.** It holds only what Haskap checked and what the person said. It stays
  on this computer, and it is given only to the person's own connection, inside the tasks
  Haskap writes. Turning it off is one click per project or per run.
* **Checked live** (`scripts/live_memory.py`) on claude-code/claude-haiku-5-5, 2026-11-14:
  * the person asked the planner to remember "the tests run with `make check`", and it kept
    that in their words (2 model requests);
  * a second conversation was given the fact, named it in its test step, and the step's task
    carried it (4 requests).

**The memory engine: evaluated, and our own small store for now.** The owner prefers an
open-source engine. Each one was checked against these criteria: pinned and hash-locked
offline; telemetry; an embedded store; recall on our structured facts; memory use; and
whether it needs an LLM to write facts.

* **Graphiti** (getzep/graphiti, Apache-2.0, graphiti-core 0.31.2). Facts with validity
  periods fit the idea best. But:
  * `add_episode` extracts entities with an LLM. Writing structured edges directly still
    needs an embedder;
  * it needs a graph database: Neo4j or FalkorDB as a server, or Kuzu embedded (Kuzu's
    repository was archived in October 2025);
  * it depends on `openai`, `neo4j` and `posthog`, with PostHog telemetry on unless
    `GRAPHITI_TELEMETRY_ENABLED=false`;
  * it invalidates a fact when the LLM finds a contradiction, not when files change.
* **Mem0** (mem0ai/mem0, Apache-2.0, mem0ai 2.2.1). The closest fit:
  * `add(..., infer=False)` stores without an LLM;
  * it has an embedded store (local Qdrant) with history in SQLite;
  * it has an ONNX embedder through its `fastembed` extra;
  * telemetry can be turned off (`MEM0_TELEMETRY=False`; it is on by default and sends to
    PostHog).

  But `Memory()` still builds an LLM client at start. Its hard dependencies include `openai`,
  `posthog`, `qdrant-client` and protobuf. Its filters are metadata equality only. Every read
  and write would mean a jailed process loading onnxruntime and a model, a few hundred MB
  each time.
* **Cognee** (Apache-2.0, cognee 1.6.8). Its `cognify` step needs an LLM. It has about 50
  required dependencies (litellm, lancedb, fastapi, pandas, ...), and its telemetry is on by
  default.

**Choice: none fits well enough today.** Our facts are few per project, short and already
structured. What matters is exact provenance, editing by the person, and going out of date
when files change. That is relational, and an embedding index adds noise rather than recall.
So Haskap keeps the smallest sound store: SQLite in `haskap-data/memory/`, behind a
`MemoryStore` interface (put, get, facts, update, delete, recall, seen). Recall is by shared
words, weighted by how rare they are.

* No LLM and no embedding model is used for memory. No ONNX model was added, so no embedding
  model is pinned in THIRD_PARTY_NOTICES, and no request is spent on writing or reading
  facts.
* If recall over many facts becomes the need, Mem0 (`infer=False`, fastembed with a pinned
  ONNX model and its sha256, telemetry off) is the engine to try first. It would be imported
  as a catalog entry, with upstream_import, a hash-locked lockfile, a manifest and adapter
  tests, behind the same interface.

Next for memory:

* show on the run page which facts or notes a run was given;
* let Haskap's own workflows carry the facts too (today only the plan's steps do).

Follow-ups from M1: an entry's writing step should report from the entry's own outcome
rather than a describe-the-commit call; pausing inside a running entry is built in the
runner but not yet connected to the run page. Local models are a connection now (see "No
compromise" below).

### Mirror

Part 1, the local tooling, is done; nothing is published yet. See "Mirror" in
docs/entries.md.

* `scripts/build_mirror.py` plans by default and builds only with `--build`, into a folder
  outside the repository. The mirror holds:
  * each pinned commit with its original history, under an annotated tag
    `<id>/<commit12>`;
  * the at-risk release files, each under its sha256;
  * a manifest with a per-item licence table.
* The installers fall back to the mirror (`HASKAP_MIRROR`, unset by default) only when an
  original is gone. The mirror's copy is checked by the same pins, and each installation
  records which source served it.
* The dry run of 2026-11-15 covered all 61 entries and the toolchain pins (run again once
  zipline-reloaded replaced LEAN):
  * 60 pins to mirror from 59 repositories: about 9.0 GB of history, by GitHub's
    repository sizes. Graphviz is on GitLab and its size was not asked.
  * 208 release files: about 6.7 GB. One more, Graphviz's GitLab source archive, has no
    size until it is downloaded.
  * 7 corresponding sources fetched beside copyleft files.
  * In total, about 15.8 GB.
  * 200 registry downloads and 34 lockfiles (3,679 packages) are listed but not copied.

Before Part 2 (publishing), the owner decides:

* Where it lives: GitHub limits a release asset to 2 GiB and a release to 1,000 assets. The
  Godot export templates (1.28 GB) are the largest file.
* The tags' tagger identity (`Haskap mirror <mirror@haskap.invalid>` for now).
* zipline-reloaded's source and history carry two small data files of the package's own
  (`SPY_benchmark.csv`, SPY's daily returns 1993 to 2018, of unstated origin, and US
  Treasury curves). Haskap never reads them. Decide whether they may be mirrored. (LEAN,
  which was held for its sample data, is no longer in the catalog.)
* Whether the GPL binaries' recorded source locations are enough, or their complete source
  must be published too. These are auto-editor's FFmpeg-linked builds and TinyTeX.

Still to wire: the fallback in the remaining installers, which are Xvfb
(`harness/runtime/display.py`), the voice model, CAD, documents, writing and git. The
mirror already plans their files.

## Desktop and platforms

Haskap 0.5.0-alpha.1. One canonical frontend and backend, packaged by the shared
Electron host (`desktop/electron/`). Platform folders under `desktop/`:

| Folder | Owns |
| --- | --- |
| `desktop/electron/` | The shared desktop host: main process, navigation/security policy, packaging (`build.cjs`, `stage_runtime.py`), per-platform adapters in `backends/` |
| `desktop/native-macos/` | The Mac runtime: local Python API launcher (no VM), accounts/chat, the optional worker-identity helper |
| `desktop/windows/` | The Windows backend: Docker engine manager, container image, entrypoint, NSIS installer config, icon |
| `desktop/linux/` | Linux desktop integration notes (AppImage/.deb, launcher entries) |
| `desktop/uninstall.py` | The shared removal helper (app and data preview/removal) |

The legacy AppKit/VM Mac app and its Lima machinery were removed; `desktop/uninstall.py`
can still clean up a leftover VM from an earlier build.

## Where things stand

- **Linux (x86-64)**: the reference platform; agent workflows native and sandboxed.
  Verified on one Ubuntu machine (see `docs/capabilities.md`).
- **Linux ARM64**: packages built in CI; end-to-end validation still pending.
- **macOS**: Electron `Haskap.app` with the canonical UI and a local, no-VM Python
  API. Native agent execution is probe-gated: it turns on only when every same-user
  Seatbelt control passes at startup. Remaining: app-level build/review/Git-approval
  validation, browser isolation, open-command networking, ChatGPT (Codex) completion,
  other macOS versions and Intel Macs, and notarized release builds.
- **Windows**: NSIS installer; agents run in the local Docker Linux engine. Runtime
  validation on real Windows machines is still pending. Packaging is organized under
  `desktop/windows/`; no native (no-VM) Windows backend is planned.

## In progress

1. ~~Desktop polish: "Open workspace in browser" and direct in-app removal~~ — done;
   the macOS install story is now a downloadable DMG via the release pipeline
   (`desktop-release.yml`), signed/notarized automatically once Apple Developer
   secrets (`CSC_LINK`, `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID`)
   are added to the repository.
2. macOS native completion: browser isolation and open-command networking ports,
   ChatGPT (Codex) enablement validation, an app-level end-to-end test, other macOS
   versions and Intel Macs — then the documentation status flip. These need runs on
   a real Mac; the probe-gated enablement path and the readiness gates are already
   in place. Checked on an Apple silicon Mac (2026-11-13, 0.5.0-alpha.1 build): the
   bundled launcher's `--doctor` reports READY (17/17 same-user controls, process
   arguments and environment unreadable); the pinned in-app Codex 0.160.1 app-server
   passes the offline Seatbelt test (effective config verified, only Haskap's MCP
   server, `~/.codex/auth.json` denied); a ChatGPT plan sign-in is stored; the text
   chat accepts the Homebrew Codex 0.166.0. Still unverified: a real ChatGPT
   workflow turn end to end in the app.
3. Consistency sweep: README/docs/platform tables kept in step with reality.
4. Qwen connections (researched 2026-11-20, primary sources only; the Qwen API is built).
   - **Qwen subscription** (chat.qwen.ai Plus or Pro): real and official. Qwen Code v0.26.8
     (2026-11-05, QwenLM/qwen-code PR #16378) added "Qwen subscription support across CLI,
     VS Code, and Desktop"; the free Qwen OAuth tier ended 2026-04-15 (CHANGELOG 0.14.5).
     Latest stable 0.28.0 (npm `@qwen-code/qwen-code`, sha512-79fiaWIK…OUA==, Node >= 22,
     Apache-2.0). Its own sign-in is a device-code flow against auth.qwen.ai, run by Qwen
     Code itself: interactively through `/auth`, or headless through its daemon
     (`qwen serve`: `POST /auth/subscription/flows`, poll `GET /auth/subscription/flows/:id`
     for `authorizationUrl`, then `POST /workspaces/:workspace/auth/subscription`;
     docs/users/qwen-serve.md); the credential stays in `$QWEN_HOME/subscription_credentials.json`
     (0600). Turns through `qwen --acp` (ACP `session/request_permission`), with PreToolUse
     hooks, `permissions.deny`, MCP servers and a `web_search` tool on the subscription
     (capped at `tools.webSearch.maxPerSession`, default 200); the tier is userinfo's
     `member_type` (plus, pro). To build, as Kimi Code is: pin the package (1468 files, 21
     optional native packages left out) with a lockfile, a sandbox and ACP runtime of its own,
     the daemon's sign-in flow, the search hook, `member_type` names, the models from the ACP
     session's `availableModels`, and a new connection kind for entries.
     **Not built (2026-11-20): the terms forbid automated use.** Qwen Code's
     docs/users/support/tos-privacy.md (v0.28.0) says subscription use is governed by the
     Qwen Terms of Service at qwen.ai/termsservice. That page is the "Service Agreement"
     with Nth Power Global Tech Singapore Pte. Ltd., effective 2026-09-10, covering "Qwen,
     Qwenstudio, and other Services provided by Qwen for individual users". Its text loads
     from the site's en-US bundle (g.alicdn.com/qwenweb/qwen-ai-fe/0.0.91/js/9253.js,
     `termsService.contentHtml`). Under "What you may not do" it lists "using bots to
     access the Service. Extracting data or outputting content through automated or
     programmatic means", and it says "The Services are for private and non-commercial use
     only". Qwen Code's auth.md also says: "For non-interactive environments ... such as CI
     or unattended containers, use an API-key-based authentication method instead." A run's
     unattended roles and every catalog entry would be that use, so the subscription is not
     eligible, as the Coding Plan is not. Building it needs the owner's decision or a written
     permission from Qwen. The Qwen API (pay per use) is the supported route.
   - **Alibaba Cloud Coding Plan**: a flat plan key (`sk-sp-…`) for coding tools, Pro $50 a
     month (¥200), 6,000 requests per 5 hours, 45,000 a week, 90,000 a month; calls stop at a
     limit, never billed past it. Endpoints: coding-intl.dashscope.aliyuncs.com (and
     coding.dashscope.aliyuncs.com for China) at `/v1` (OpenAI) and `/apps/anthropic`
     (Claude Code: ANTHROPIC_AUTH_TOKEN, ANTHROPIC_BASE_URL, ANTHROPIC_MODEL qwen3.7-plus).
     Not built: Alibaba writes "Do not use the plan's API key for automated scripts,
     application backends, or other non-interactive scenarios" (model-studio/coding-plan), so
     a run's unattended roles and every catalog entry are not eligible on it; only Haskap
     conversations could be. It needs the GLM Coding Plan's route through Claude Code with
     its own key, regions and a new entry connection kind every manifest declares as
     unsupported, with that reason.

Done in this pass: platform reorganization with legacy deletion (desktop/windows,
desktop/electron/backends, desktop/linux), the open-as-link option, direct
in-app removal on macOS and Linux, and the release pipeline.

See `docs/capabilities.md` for the verified support status of every feature and
`TODO.md` for the detailed historical validation journal.
