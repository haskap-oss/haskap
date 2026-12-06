# harness/record/observability.py
# Purpose: Traces every model call, tool call and stage transition as hash-chained spans (spans.jsonl).
# Used by: harness.agents.{sdk_stages,spec}, harness.cli, harness.lifecycle,
#   harness.ui.troubleshooting, scripts.negative_control.run, scripts.plan_probe.
# Span fields project onto OpenTelemetry GenAI semantic-convention keys, but nothing is
# exported: spans are files in the run directory, and the prompts in them contain the
# user's code. Payloads (prompts, completions, tool arguments and output) are kept in
# full, because semantic failures are only visible in the text.
# The log is append-only and tamper-evident: records are written with O_APPEND and each
# carries the SHA-256 digest of the one before it, so an edited or deleted span breaks
# the chain and TraceLog.verify_chain reports where. The chain has no secret key, so a
# writer that recomputes every later hash is not detected. This is the only chained
# artifact; audit.jsonl is plain append (docs/reference/security.md and docs/reference/artifacts.md).
# Constructing a Tracer refuses to start when an environment variable would activate the
# OpenHands SDK's Laminar/OTLP export (assert_no_phone_home) and sets the SDK's
# telemetry consent off.

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.models import Role, Stage

# Setting any of these makes the OpenHands SDK initialise Laminar and export
# traces to whatever they point at. Nothing here exports anything, so these
# must stay unset, including OTEL_EXPORTER_OTLP_ENDPOINT, which is the
# variable one would otherwise reach for to point OTel at a viewer.
_SDK_EXPORT_ENV_KEYS = (
    "LMNR_PROJECT_API_KEY",
    "OTEL_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    # A separate egress path: the SDK's workspace __exit__ POSTs completion
    # status (conversation id and cost) to this URL when it is set
    # (workspace/base.py). Unset by default and Haskap never sets it, but a
    # variable exported in the shell would arrive in this process all the same.
    "AUTOMATION_CALLBACK_URL",
)

Outcome = Literal[
    # The role returned a parseable answer.
    "ok",
    # It did not: a provider failure, a timeout, or no structured answer.
    "error",
    # The agent loop stopped itself: the SDK's stuck detector fired. Its own
    # outcome, because a loop that gave up is not the same as one that failed.
    "stuck",
    # The call was not made: an earlier run had already made it and its
    # conversation was replayed from disk. Recorded so a resumed run's free
    # calls are distinguishable from its real ones, and so cost reconciliation
    # is not asked to explain a span that spent nothing.
    "replayed",
    # The run was stopped while this call was in flight. Not "error": nothing
    # failed, and a count of provider failures that included every call a
    # Ctrl+C cut would blame the provider for the operator's decision.
    "interrupted",
    # The run paused at this call: its request limit, before
    # sending or at a turn's reservation, or a call outside the approved
    # resume plan. Not "error": nothing failed; the work is saved, and the
    # post-run checks hold a paused call that sent nothing to its own rule
    # (harness.decide.postrun.paused_unsent).
    "paused",
]
# Only values the code sets are declared.


# Checks that no variable in _SDK_EXPORT_ENV_KEYS is set (non-empty).
# Inputs: env defaults to os.environ.
# Errors: RuntimeError naming the variables that are set.
def assert_no_phone_home(env: dict[str, str] | None = None) -> None:
    source = os.environ if env is None else env
    live = [k for k in _SDK_EXPORT_ENV_KEYS if source.get(k)]
    if live:
        raise RuntimeError(
            "refusing to start tracing: "
            + ", ".join(sorted(live))
            + " is set, which makes the OpenHands SDK export traces off-host. "
            "This project keeps its spans on disk, in the run directory; "
            "unset it."
        )


# Sets DO_NOT_TRACK=1 and OH_TELEMETRY_CONSENT=denied, so the SDK's consent-gated
#   telemetry is off by decision, not only by default.
# Inputs: env defaults to os.environ.
# Side effects: Changes the given environment mapping (the process environment by default).
def suppress_sdk_telemetry(env: dict[str, str] | None = None) -> None:
    target = os.environ if env is None else env
    target["DO_NOT_TRACK"] = "1"
    target["OH_TELEMETRY_CONSENT"] = "denied"


# One traced operation; frozen. The docstring is the model's schema description.
class Span(BaseModel):
    """One traced operation. Field names are ours; :meth:`otel_attributes`
    projects them onto GenAI semantic-convention keys.

    Two kinds of row share this shape and are told apart by ``tool_name``: a
    role's model call (``tool_name`` is None; carries prompt, response, tokens,
    cost and a grant) and one tool call the role made (``tool_name`` set;
    carries input and output; ``parent_span_id`` is the role's span).

    The identity fields follow the audit log's vocabulary exactly (``role``
    is a ``Role``, ``ticket_id`` the ticket, ``builder_id`` the configured
    builder, ``candidate_id`` the opaque label, ``round`` the round), so a
    span joins to a ``build`` or ``verdict`` event on the same names.
    ``role`` is always a role, never a builder id: one vocabulary per
    column, and no builder/candidate mapping in the file the candidate label
    exists to keep it out of.
    """

    model_config = ConfigDict(frozen=True)

    run_id: str
    span_id: str
    parent_span_id: str | None = None
    stage: Stage
    role: Role
    # None before a ticket exists (spec, plan). Candidate labels and round
    # numbers restart per ticket, so without it a multi-ticket run's spans
    # could not be joined to their events.
    ticket_id: str | None = None
    # Set on build-stage spans; None elsewhere.
    builder_id: str | None = None
    # Opaque per-ticket label (candidate-a/-b/-c). Set on build and review
    # spans, so "what did this reviewer review" is a field and not a path
    # buried in a tool call's arguments.
    candidate_id: str | None = None
    # None for stages before a ticket has rounds (spec, plan, compare, probe).
    round: int | None = None
    # The SDK conversation this role ran in, as the name of its directory
    # under `conversations/`. The pathguard records the same id on every hook
    # decision, so a span joins to its hooks and to its persisted transcript
    # on one key.
    conversation_id: str | None = None
    # The proxy grant this role's model calls authenticated with, by its
    # public id, never the token. Lets proxy entries reconcile against spans
    # by identity: a span wraps a whole agent loop and makes many calls, so
    # counting them cannot match.
    grant_id: str | None = None

    model: str | None = None
    provider: str | None = None
    prompt: str | None = None
    response: str | None = None
    tool_name: str | None = None
    tool_input: Any = None
    tool_output: Any = None

    tokens_in: int = 0
    tokens_out: int = 0
    # Both included in `tokens_in`. What makes cost legible: a prompt served
    # from cache costs a tenth of one that is not, so the same token count can
    # mean very different money.
    tokens_cache_read: int = 0
    tokens_cache_write: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0

    # When the span closed. `latency_ms` gives its start.
    ts: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    outcome: Outcome = "ok"
    error: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    # Returns: "<stage>.<role value>" (the role's value, not the enum's repr).
    def otel_name(self) -> str:
        return f"{self.stage}.{self.role.value}"

    # Returns: The span projected onto OpenTelemetry GenAI semantic-convention keys plus
    #   harness.* keys; set fields only, then `attributes` on top.
    def otel_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {
            "harness.run_id": self.run_id,
            "harness.stage": self.stage,
            "harness.role": self.role.value,
            "harness.outcome": self.outcome,
        }
        if self.conversation_id:
            attrs["gen_ai.conversation.id"] = self.conversation_id
        if self.provider:
            attrs["gen_ai.provider.name"] = self.provider
        if self.model:
            attrs["gen_ai.request.model"] = self.model
        if self.tokens_in:
            attrs["gen_ai.usage.input_tokens"] = self.tokens_in
        if self.tokens_out:
            attrs["gen_ai.usage.output_tokens"] = self.tokens_out
        if self.prompt is not None:
            attrs["gen_ai.input.messages"] = self.prompt
        if self.response is not None:
            attrs["gen_ai.output.messages"] = self.response
        if self.tool_name:
            attrs["gen_ai.operation.name"] = "execute_tool"
            attrs["gen_ai.tool.name"] = self.tool_name
        elif self.model:
            attrs["gen_ai.operation.name"] = "chat"
        if self.ticket_id:
            attrs["harness.ticket_id"] = self.ticket_id
        if self.builder_id:
            attrs["harness.builder_id"] = self.builder_id
        if self.candidate_id:
            attrs["harness.candidate_id"] = self.candidate_id
        if self.round is not None:
            attrs["harness.round"] = self.round
        if self.cost_usd:
            attrs["harness.cost_usd"] = self.cost_usd
        attrs.update(self.attributes)
        return attrs


_GENESIS = "0" * 64


# Returns: SHA-256 hex of the previous hash, a newline and the payload.
def _digest(prev_hash: str, payload: str) -> str:
    return hashlib.sha256(f"{prev_hash}\n{payload}".encode()).hexdigest()


# Append-only, hash-chained span log for one run at <root>/<run_id>/spans.jsonl (mode
# 0600). Holds the last hash in `_prev`; writes are serialized by a lock; the descriptor
# is opened on the first append and kept for later writes and reads.
class TraceLog:
    # Side effects: Creates the run directory; reads the existing log to find the chain's tail.
    # Errors: harness.record.jsonl.CorruptRecord (through read) when the existing log has a
    #   completed line that is not a JSON object.
    def __init__(self, root: Path, run_id: str) -> None:
        self.run_id = run_id
        self.dir = Path(root) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "spans.jsonl"
        self._lock = threading.Lock()
        self._prev = self._tail_hash()

    # Returns: The last record's `_hash`, or the genesis hash (64 zeros) for an empty log.
    def _tail_hash(self) -> str:
        last = _GENESIS
        for record in self.read():
            last = record.get("_hash", last)
        return last

    # Appends a span with its `_prev` and `_hash`, fsyncs it and advances the chain.
    # Returns: The new record's hash.
    # Errors: OSError from open, write or fsync; the chain advances only after a successful
    #   write, so a failed append leaves the chain intact.
    def append(self, span: Span) -> str:
        payload = span.model_dump_json()
        with self._lock:
            digest = _digest(self._prev, payload)
            line = json.dumps(
                {**json.loads(payload), "_prev": self._prev, "_hash": digest},
                ensure_ascii=False,
            )
            # Opened once and kept: permissions are checked at open, and a
            # confined process may chmod files it cannot write (Landlock does
            # not govern metadata), which would otherwise stop the trace.
            if getattr(self, "_fd", None) is None:
                from harness.record.audit import _open_held

                self._fd = _open_held(self.path, 0o600)
            os.write(self._fd, (line + "\n").encode("utf-8"))
            os.fsync(self._fd)
            self._prev = digest
        return digest

    # Closes the held descriptor, if any (as AuditLog.close does). A later append opens it again;
    # read reads the file by its path until then.
    def close(self) -> None:
        with self._lock:
            fd, self._fd = getattr(self, "_fd", None), None
        if fd is not None:
            os.close(fd)

    # Closes the held descriptor when the log is no longer referenced (as AuditLog does).
    def __del__(self) -> None:
        fd = getattr(self, "_fd", None)
        if fd is not None:
            self._fd = None
            try:
                os.close(fd)
            except OSError:
                pass

    # Returns: The completed spans as dicts (harness.record.jsonl rules); through the held
    #   descriptor while this log is writing (as AuditLog.entries does).
    # Errors: CorruptRecord for a completed line that is not a JSON object; ValueError for a
    #   file past MAX_ARTIFACT or not a regular file.
    def read(self) -> list[dict]:
        from harness.record.audit import _read_held
        from harness.record.jsonl import parse, read_jsonl

        with self._lock:
            fd = getattr(self, "_fd", None)
            if fd is not None:
                return parse(_read_held(fd), str(self.path)).records
        return read_jsonl(self.path)

    # Recomputes the hash chain, re-serializing each record through Span so key order matches the writer.
    # Returns: (ok, detail): False with the first corrupt line, invalid span, broken link or
    #   modified record; True with the span count when the chain is intact.
    def verify_chain(self) -> tuple[bool, str]:
        from harness.record.jsonl import CorruptRecord

        prev = _GENESIS
        try:
            records = self.read()
        except CorruptRecord as exc:
            return False, f"record on line {exc.line} is not a JSON object"
        for i, record in enumerate(records):
            body = {k: v for k, v in record.items() if k not in ("_prev", "_hash")}
            # Re-serialise through the model so key order matches the writer.
            try:
                expected = _digest(prev, Span(**body).model_dump_json())
            except Exception:  # noqa: BLE001 - any decode failure means tampering
                return False, f"record {i} is not a valid span"
            if record.get("_prev") != prev:
                return False, f"record {i} does not chain to its predecessor"
            if record.get("_hash") != expected:
                return False, f"record {i} has been modified since it was written"
            prev = record["_hash"]
        return True, f"chain intact across {len(records)} spans"


_current_span: ContextVar[str | None] = ContextVar("harness_span", default=None)


# Emits spans into a TraceLog, tracking parentage through a context variable. Counts
# spans lost to a failing disk in `dropped_spans`. An optional exporter callable receives
# each written span (no caller in the harness passes one).
class Tracer:
    # Errors: RuntimeError through assert_no_phone_home when an SDK export variable is set.
    # Side effects: Sets the SDK's telemetry off in os.environ (suppress_sdk_telemetry).
    def __init__(self, log: TraceLog, *, exporter: Any = None) -> None:
        assert_no_phone_home()
        suppress_sdk_telemetry()
        self.log = log
        self._exporter = exporter
        # Spans lost to a failing disk. See `_write`.
        self.dropped_spans = 0

    # Appends a span and never lets the trace end the work it traces: OSError is counted in
    #   `dropped_spans` and swallowed (a tool span is written from an SDK callback the SDK
    #   does not guard, and a role span from a `finally:` where an OSError would replace the
    #   body's own exception). Only OSError: a ValidationError is a defect here and must be seen.
    # Side effects: Calls the exporter, when one is set, after a successful write.
    def _write(self, span: Span) -> None:
        try:
            self.log.append(span)
        except OSError:
            self.dropped_spans += 1
            return
        if self._exporter is not None:
            self._exporter(span)

    # Context manager that opens a span; the body mutates the yielded dict to record results.
    # Inputs: fields are initial Span fields; the dict also carries "span_id" for the body to
    #   copy onto records it produces (verdicts pair with spans by this id, not by position).
    # Returns: Yields the mutable field dict.
    # Errors: Re-raises the body's exception after setting outcome "error" and the error text
    #   (unless the body set them); pydantic ValidationError when the fields do not fit Span.
    # Side effects: Writes the span on exit, including when the body raises.
    @contextmanager
    def span(
        self, *, stage: Stage, role: Role, **fields: Any
    ) -> Iterator[dict[str, Any]]:
        span_id = uuid.uuid4().hex[:16]
        parent = _current_span.get()
        token = _current_span.set(span_id)
        started = time.perf_counter()
        mutable: dict[str, Any] = dict(fields)
        # Readable by the body so a record it produces can carry the span's
        # id: verdicts pair with spans by this id, not by position, so a
        # reordering cannot attribute one reviewer's evidence to another.
        mutable["span_id"] = span_id
        try:
            yield mutable
        except Exception as exc:
            mutable.setdefault("outcome", "error")
            mutable.setdefault("error", f"{type(exc).__name__}: {exc}")
            raise
        finally:
            _current_span.reset(token)
            mutable["latency_ms"] = (time.perf_counter() - started) * 1000
            mutable.pop("span_id", None)   # passed positionally below
            span = Span(
                run_id=self.log.run_id,
                span_id=span_id,
                parent_span_id=parent,
                stage=stage,
                role=role,
                **mutable,
            )
            self._write(span)

    # Writes one completed tool call as its own span under the role's span. Not a context
    #   manager: tool calls are observed after the fact from the SDK's action and observation
    #   events. parent_span_id is passed rather than read from the context variable, because
    #   the agent loop may deliver events on another thread where that variable differs.
    # Returns: The new span's id.
    # Side effects: Appends to spans.jsonl (an OSError is counted, not raised).
    def tool_span(
        self, *, stage: Stage, role: Role, tool_name: str,
        tool_input: str | None = None, tool_output: str | None = None,
        parent_span_id: str | None = None, candidate_id: str | None = None,
        ticket_id: str | None = None, builder_id: str | None = None,
        round: int | None = None, conversation_id: str | None = None,
        latency_ms: float = 0.0, outcome: Outcome = "ok",
        error: str | None = None, attributes: dict[str, Any] | None = None,
    ) -> str:
        span = Span(
            run_id=self.log.run_id,
            span_id=uuid.uuid4().hex[:16],
            parent_span_id=parent_span_id,
            stage=stage,
            role=role,
            tool_name=tool_name,
            tool_input=tool_input,
            tool_output=tool_output,
            candidate_id=candidate_id,
            ticket_id=ticket_id,
            builder_id=builder_id,
            round=round,
            conversation_id=conversation_id,
            latency_ms=latency_ms,
            outcome=outcome,
            error=error,
            attributes=attributes or {},
        )
        self._write(span)
        return span.span_id
