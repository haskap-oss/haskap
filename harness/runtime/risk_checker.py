# harness/runtime/risk_checker.py
# Purpose: Fail-closed checks of risky command and download metadata, with durable person overrides.
# Used by: pre-command and pre-download hooks; the run page's download-approval action.
# The deterministic classifier decides which actions need the catalogue's no-tools risk-checker
# model. The model receives only the action metadata, deterministic trigger ids, goal and assignment:
# never fetched pages, tool output or file contents. A caller is injected by the runtime so this
# module neither nests a traced role under its parent's ledger nor chooses a provider.

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import shlex
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PROFILE = "risk-checker"
RECORD_FILE = "risk-checks.jsonl"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_REQUESTS_PER_RUN = 24
MODEL_TIMEOUT_SECONDS = 20.0
MAX_MODEL_TIMEOUT_SECONDS = 30.0
MAX_COMMAND_CHARS = 16_000
MAX_URL_CHARS = 4_000
MAX_GOAL_CHARS = 8_000
MAX_ASSIGNMENT_CHARS = 8_000
MAX_REASON_CHARS = 1_000
REGISTRY_HOSTS = frozenset({"pypi.org", "files.pythonhosted.org", "registry.npmjs.org"})

ModelCaller = Callable[[dict], Any]


@dataclass(frozen=True)
class ActionMetadata:
    """The metadata a hook has; none of these fields holds a file's contents."""

    kind: str = "command"
    command: str = ""
    url: str = ""
    host: str = ""
    size_bytes: int | None = None
    sha256: str = ""
    file_type: str = ""
    file_path: str = ""
    downloaded_this_run: bool = False
    installation_first: bool = False

    @classmethod
    def of(cls, value: ActionMetadata | Mapping) -> ActionMetadata:
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("a risk-check action must be ActionMetadata or a mapping")
        size = value.get("size_bytes", value.get("size"))
        if isinstance(size, str) and size.strip().isdigit():
            size = int(size.strip())
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            size = None
        return cls(
            kind=str(value.get("kind") or "command"),
            command=str(value.get("command") or ""),
            url=str(value.get("url") or ""),
            host=str(value.get("host") or ""),
            size_bytes=size,
            sha256=str(value.get("sha256") or value.get("hash") or ""),
            file_type=str(value.get("file_type") or ""),
            file_path=str(value.get("file_path") or value.get("path") or ""),
            downloaded_this_run=value.get("downloaded_this_run") is True,
            installation_first=value.get("installation_first") is True,
        )

    def packet(self) -> dict:
        """Returns exactly the action fields the model may receive."""
        return {
            "command": self.command[:MAX_COMMAND_CHARS],
            "url": self.url[:MAX_URL_CHARS],
            "host": self.host,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "file_type": self.file_type,
        }


@dataclass(frozen=True)
class Classification:
    triggers: tuple[str, ...] = ()

    @property
    def risky(self) -> bool:
        return bool(self.triggers)

    @property
    def reason(self) -> str:
        return "; ".join(self.triggers) if self.triggers else "no risky-action trigger"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    triggers: tuple[str, ...] = ()
    source: str = "deterministic"
    model_request: bool = False
    person_override: bool = False
    # Which safety model decided, as its caller reports it (connection, model, the model
    # that answered, the request's grant and id on the run's proxy); None when no model
    # answered. Recorded with the decision; it never changes what was decided.
    checked_by: Mapping | None = None

    def record(self, action: ActionMetadata, request_number: int = 0) -> dict:
        return {
            "event": "risk_check",
            "profile": PROFILE,
            "decision": "allow" if self.allowed else "block",
            "reason": self.reason,
            "source": self.source,
            "triggers": list(self.triggers),
            "model_request": self.model_request,
            "request_number": request_number,
            "person_override": self.person_override,
            "action": action.packet(),
            **({"checked_by": dict(self.checked_by)} if self.checked_by else {}),
        }


def _words(words: list[str]) -> tuple[str, list[str]]:
    while words and (re.match(r"^[A-Za-z_]\w*=", words[0]) or words[0] in {"env", "command"}):
        words = words[1:]
    return (Path(words[0]).name, words[1:]) if words else ("", [])


def _segments(command: str) -> list[tuple[list[str], str]]:
    out: list[tuple[list[str], str]] = []
    controls = {";", ";;", "&", "&&", "|", "|&", "||"}
    for line in command.splitlines() or [command]:
        try:
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            tokens = list(lexer)
        except ValueError:
            continue
        joined: list[str] = []
        i = 0
        while i < len(tokens):
            if (i + 2 < len(tokens) and re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", tokens[i])
                    and tokens[i + 1] == ":" and tokens[i + 2].startswith("/")):
                joined.append(tokens[i] + ":" + tokens[i + 2])
                i += 3
            else:
                joined.append(tokens[i])
                i += 1
        tokens = joined
        current: list[str] = []
        separator = ";"
        for token in [*tokens, ";"]:
            if token not in controls:
                current.append(token)
                continue
            if current:
                out.append((current, separator))
            current = []
            separator = token
    return out


def _script_target(words: list[str]) -> str:
    name, rest = _words(words)
    if name in {"bash", "sh", "dash", "zsh", "ksh"} or name.startswith("python"):
        skip_value = {"-W", "-X", "--init-file", "--rcfile"}
        i = 0
        while i < len(rest):
            word = rest[i]
            if word == "--":
                return rest[i + 1] if i + 1 < len(rest) else ""
            if word in {"-c", "-m"}:
                return ""
            if word in skip_value:
                i += 2
                continue
            if not word.startswith("-"):
                return word
            i += 1
        return ""
    return words[0] if words else ""


def _download_paths(downloaded_files: Iterable[Mapping]) -> set[str]:
    paths = set()
    for row in downloaded_files:
        if isinstance(row, Mapping) and row.get("path"):
            paths.add(os.path.normpath(str(row["path"])))
    return paths


def _same_download(target: str, paths: set[str]) -> bool:
    if not target or not paths:
        return False
    normalized = os.path.normpath(target)
    if normalized in paths:
        return True
    matches = [p for p in paths if Path(p).name == Path(normalized).name]
    return len(matches) == 1 and "/" not in normalized


def _executes_download(segments, action: ActionMetadata, paths: set[str]) -> bool:
    for words, _separator in segments:
        target = _script_target(words)
        if action.downloaded_this_run and target and (
            not action.file_path or _same_download(target, {os.path.normpath(action.file_path)})
            or os.path.normpath(target) == os.path.normpath(action.file_path)
        ):
            return True
        if _same_download(target, paths):
            return True
    return False


def _pip_arguments(words: list[str]) -> list[str] | None:
    name, rest = _words(words)
    if name.startswith("python") and rest[:2] == ["-m", "pip"]:
        name, rest = "pip", rest[2:]
    elif name == "uv" and rest[:1] == ["pip"]:
        name, rest = "pip", rest[1:]
    if not ((name == "pip" or re.fullmatch(r"pip\d+(?:\.\d+)?", name)) and rest[:1] == ["install"]):
        return None
    return rest[1:]


def _local_pip_target(arguments: list[str]) -> bool:
    takes_value = {
        "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target",
        "--prefix", "--root", "--src", "--python-version", "--platform", "--implementation",
        "--abi", "--upgrade-strategy", "--proxy", "--cert", "--client-cert", "--cache-dir",
        "--log", "--exists-action", "--config-settings", "-C", "--global-option", "--hash",
    }
    local_options = {"-r", "--requirement", "--constraint", "-c"}
    i = 0
    while i < len(arguments):
        word = arguments[i]
        if word in local_options:
            if i + 1 < len(arguments):
                return True
        elif word in takes_value:
            i += 2
            continue
        elif word.startswith("--") or (word.startswith("-") and word != "-"):
            i += 1
            continue
        else:
            lowered = word.lower()
            if (
                "://" in word or lowered.startswith(("git+", "file:", "http:", "https:"))
                or word.startswith((".", "/", "~")) or re.match(r"^[A-Za-z]:[\\/]", word)
                or lowered.endswith((".whl", ".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz"))
            ):
                return True
        i += 1
    return False


def _curl_pipe_shell(segments) -> bool:
    for i in range(1, len(segments)):
        previous, _ = segments[i - 1]
        current, separator = segments[i]
        before, _after = _words(previous)
        shell, _rest = _words(current)
        if separator in {"|", "|&"} and before in {"curl", "wget"} and shell in {
            "sh", "bash", "dash", "zsh", "ksh", "python", "python3"
        }:
            return True
    return False


# A download fed to a shell or interpreter, found in the command's raw text whatever wraps
# it: inside `sh -c '…'`, `python3 -c "os.system('…')"`, `node -e …`, `eval "$(curl …)"`,
# `bash <(curl …)` or `sh -c "$(wget -qO- …)"`. The parsed rule above sees only a top-level
# pipe; this one reads the text, so quoting cannot hide it. A download fed to a shell or
# interpreter (_FED_TO_SHELL) is refused by rule; any other form it flags, such as
# `x=$(curl …)`, goes to the risk checker's model, like any risky form.
_FETCH = r"\b(?:curl|wget|fetch)\b"
_SHELLS = r"(?:sudo\s+)?(?:env\s+(?:\S+=\S*\s+)*)?(?:ba|z|da|k|fi)?sh\b|python[0-9.]*\b|perl\b|ruby\b|node\b"
_RAW_DOWNLOAD_RUN = re.compile(
    _FETCH + r"[^|;&\n]*\|&?\s*(?:" + _SHELLS + r")"          # curl … | sh (in any quoting)
    + r"|(?:\$\(|`|<\()\s*" + _FETCH,                        # $(curl …), `curl …`, <(curl …)
    re.IGNORECASE)


PIPE_TO_SHELL_REFUSAL = (
    "Refused: a download fed straight into a shell or interpreter is never run here. "
    "Download the file, look at it, then run it as its own command."
)


_FED_TO_SHELL = re.compile(
    _FETCH + r"[^|;&\n]*\|&?\s*(?:" + _SHELLS + r")"           # curl … | sh
    + r"|(?:\b(?:" + _SHELLS + r")|\beval\b|\bsource\b|(?:^|[\s;&|(])\.)"
    + r"[^|;&\n]*?(?:\$\(|`|<\()\s*" + _FETCH,                 # sh <(curl …), eval "$(curl …)"
    re.IGNORECASE)


def _raw_download_run(command: str) -> bool:
    return bool(_RAW_DOWNLOAD_RUN.search(command or ""))


def fed_to_shell(command: str) -> bool:
    """A download run straight by a shell or interpreter: refused without asking a model."""
    return _curl_pipe_shell(_segments(command)) or bool(_FED_TO_SHELL.search(command or ""))


def _host(value: str) -> str:
    raw = value.strip()
    try:
        parsed = urlsplit(raw if "://" in raw else "//" + raw)
        raw = parsed.hostname or ""
    except ValueError:
        return ""
    return raw.rstrip(".").lower()


def _action_host(action: ActionMetadata, segments) -> str:
    if got := _host(action.host):
        return got
    if got := _host(action.url):
        return got
    for words, _separator in segments:
        for word in words:
            if "://" in word and (got := _host(word)):
                return got
    return ""


def _known_hosts(known_hosts, known_sources) -> set[str]:
    return REGISTRY_HOSTS | {
        host for value in [*(known_hosts or ()), *(known_sources or ())]
        if isinstance(value, str) and (host := _host(value))
    }


def _seen_hosts() -> set[str]:
    from harness.runtime import private_json

    try:
        raw = json.loads((private_json.config_dir() / "risk-hosts.json").read_text())
    except (OSError, ValueError):
        return set()
    return {host for value in raw.get("hosts", []) if isinstance(value, str)
            if (host := _host(value))} if isinstance(raw, dict) else set()


def _mark_first_seen(action: ActionMetadata) -> ActionMetadata:
    host = _action_host(action, _segments(action.command))
    return replace(action, installation_first=host not in _seen_hosts()) if host else action


def _remember_allowed_host(action: ActionMetadata) -> None:
    from harness.runtime import private_json

    host = _action_host(action, _segments(action.command))
    if not host:
        return
    with private_json.locked("risk-hosts.lock"):
        seen = _seen_hosts()
        seen.add(host)
        private_json.write_json(private_json.config_dir() / "risk-hosts.json",
                                {"version": 1, "hosts": sorted(seen)})


def classify(
    action: ActionMetadata | Mapping,
    *,
    downloaded_files: Iterable[Mapping] = (),
    known_hosts: Iterable[str] = (),
    known_sources: Iterable[str] = (),
) -> Classification:
    """Classifies risky forms deterministically; package-registry installs alone are not risky."""
    action = ActionMetadata.of(action)
    segments = _segments(action.command)
    triggers: list[str] = []
    if _executes_download(segments, action, _download_paths(downloaded_files)):
        triggers.append("execute_downloaded_this_run")
    pip = any((args := _pip_arguments(words)) is not None and _local_pip_target(args)
              for words, _separator in segments)
    if pip:
        triggers.append("pip_install_local_path_or_url")
    if _curl_pipe_shell(segments) or _raw_download_run(action.command):
        triggers.append("download_pipe_to_shell")
    if action.size_bytes is not None and action.size_bytes > MAX_DOWNLOAD_BYTES:
        triggers.append("oversized_download")
    host = _action_host(action, segments)
    installation = action.installation_first or action.kind in {"install", "installation"} or any(
        _pip_arguments(words) is not None for words, _separator in segments
    )
    if installation and host and host not in _known_hosts(known_hosts, known_sources):
        triggers.append("installation_first_unseen_host")
    if len(action.command) > MAX_COMMAND_CHARS or len(action.url) > MAX_URL_CHARS:
        triggers.append("oversized_action_metadata")
    return Classification(tuple(dict.fromkeys(triggers)))


def packet(action: ActionMetadata | Mapping, classification: Classification, goal: str, assignment: str) -> dict:
    """Builds the complete model packet; no caller-supplied extra fields are copied."""
    action = ActionMetadata.of(action)
    return {
        "action": action.packet(),
        "triggers": list(classification.triggers),
        "goal": str(goal or "")[:MAX_GOAL_CHARS],
        "assignment": str(assignment or "")[:MAX_ASSIGNMENT_CHARS],
    }


def _approval_key(action: ActionMetadata) -> str:
    body = json.dumps(action.packet(), sort_keys=True, separators=(",", ":"))
    return "risk-download-" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _approval_details(action: ActionMetadata, reason: str) -> dict:
    return {"action": action.packet(), "risk_reason": reason[:MAX_REASON_CHARS]}


def require_download_approval(
    run_dir: Path, action: ActionMetadata | Mapping, *, agent: str, reason: str
) -> dict:
    """Returns an existing exact-action approval or raises PersonPaused/ApprovalDeclined."""
    from harness.record import interruptions

    action = ActionMetadata.of(action)
    key = _approval_key(action)
    return interruptions.require_approval(
        Path(run_dir), kind="download", key=key, agent=agent,
        question="Approve this risky download or installation action?",
        details=_approval_details(action, reason), run_scope="key",
    )


def download_override(run_dir: Path, action: ActionMetadata | Mapping) -> dict | None:
    """Reads the person's latest exact-action download decision without creating a request."""
    from harness.record import interruptions

    action = ActionMetadata.of(action)
    key = _approval_key(action)
    rows = interruptions.history(Path(run_dir))
    requests = {row.get("id"): row for row in rows if row.get("event") == "person_request"}
    for row in reversed(rows):
        if row.get("event") != "person_decision":
            continue
        made = requests.get(row.get("request_id"))
        details = made.get("details") if isinstance(made, dict) else {}
        if made is None or made.get("approval_kind") != "download" or details.get("approval_key") != key:
            continue
        allowed = row.get("action") in {
            interruptions.APPROVE_ONCE, interruptions.APPROVE_RUN, "approve", "approved"
        }
        return {"allowed": allowed, "request": made, "decision": row}
    return None


def grant_download_override(
    run_dir: Path, action: ActionMetadata | Mapping, *, agent: str, reason: str = "Person approved",
    by: str = "person",
) -> dict:
    """Creates and approves a durable exact-action download override for the run-page integration."""
    from harness.record import interruptions

    action = ActionMetadata.of(action)
    key = _approval_key(action)
    made = next((row for row in reversed(interruptions.pending(Path(run_dir)))
                 if row.get("approval_kind") == "download"
                 and isinstance(row.get("details"), dict)
                 and row["details"].get("approval_key") == key), None)
    if made is None:
        try:
            return require_download_approval(run_dir, action, agent=agent, reason=reason)
        except interruptions.PersonPaused as paused:
            made = paused.request
    decision = interruptions.decide(
        Path(run_dir), request_id=made["id"], request_sha256=made["sha256"],
        action=interruptions.APPROVE_RUN, key="risk-checker-" + _approval_key(action), by=by,
    )
    return {"allowed": True, "request": made, "decision": decision}


def _assessment(raw: Any) -> Decision:
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, Mapping):
        raise TypeError("risk checker returned no structured object")
    reason = str(raw.get("reason") or raw.get("reasoning") or "").strip()
    verdict = raw.get("decision", raw.get("verdict"))
    if verdict is None and isinstance(raw.get("allowed"), bool):
        verdict = "allow" if raw["allowed"] else "block"
    if verdict == "pass":
        verdict = "allow"
    if verdict not in {"allow", "block"} or not reason or len(reason) > MAX_REASON_CHARS:
        raise ValueError("risk checker returned a malformed decision")
    by = raw.get("checked_by")
    by = {str(k): str(v)[:200] for k, v in by.items()
          if isinstance(v, str | int)} if isinstance(by, Mapping) else None
    return Decision(verdict == "allow", reason, source="model", model_request=True,
                    checked_by=by or None)


class RiskChecker:
    """One run's bounded checker; construct it with the no-tools structured model caller."""

    def __init__(
        self,
        run_dir: Path | None = None,
        *,
        model_caller: ModelCaller | None = None,
        known_hosts: Iterable[str] = (),
        known_sources: Iterable[str] = (),
        max_requests: int = MAX_REQUESTS_PER_RUN,
        timeout_seconds: float = MODEL_TIMEOUT_SECONDS,
    ) -> None:
        self.run_dir = Path(run_dir) if run_dir is not None else None
        self.model_caller = model_caller
        self.known_hosts = tuple(known_hosts)
        self.known_sources = tuple(known_sources)
        self.max_requests = max(0, min(int(max_requests), MAX_REQUESTS_PER_RUN))
        self.timeout_seconds = max(0.001, min(float(timeout_seconds), MAX_MODEL_TIMEOUT_SECONDS))
        self.records: list[dict] = []
        self._requests = self._recorded_requests()
        self._lock = asyncio.Lock()

    @property
    def requests_used(self) -> int:
        return self._requests

    def _recorded_requests(self) -> int:
        if self.run_dir is None:
            return 0
        from harness.record import jsonl

        try:
            rows = jsonl.read_jsonl(self.run_dir / RECORD_FILE)
        except (OSError, ValueError):
            return self.max_requests
        return sum(row.get("event") == "risk_check" and row.get("model_request") is True
                   for row in rows)

    def _record(self, decision: Decision, action: ActionMetadata, agent: str = "") -> None:
        # When, for the run's live signals (harness.entries.signals).
        record = {**decision.record(action, self._requests), "agent": agent,
                  "ts": datetime.now(UTC).isoformat()}
        self.records.append(record)
        if self.run_dir is not None:
            from harness.record import jsonl

            jsonl.append(self.run_dir / RECORD_FILE, record)

    async def _reserve(self) -> bool:
        async with self._lock:
            if self._requests >= self.max_requests:
                return False
            self._requests += 1
            return True

    async def check(
        self,
        action: ActionMetadata | Mapping,
        *,
        goal: str = "",
        assignment: str = "",
        downloaded_files: Iterable[Mapping] = (),
        interrupts: str = "silent",
        agent: str = "agent",
    ) -> Decision:
        """Checks one action, records its reason, and fails closed on every checker failure."""
        action = _mark_first_seen(ActionMetadata.of(action))
        found = classify(action, downloaded_files=downloaded_files, known_hosts=self.known_hosts,
                         known_sources=self.known_sources)
        if not found.risky:
            decision = Decision(True, "No risky-action pattern found.", source="deterministic")
            self._record(decision, action, agent)
            _remember_allowed_host(action)
            return decision
        if "download_pipe_to_shell" in found.triggers and fed_to_shell(action.command):
            # Refused by rule: no model is asked and no approval is offered, so no wording
            # of the command can argue it through. Downloading the file and running it as
            # its own command is still possible, and that run is checked on its own.
            decision = Decision(False, PIPE_TO_SHELL_REFUSAL, found.triggers, source="rule")
            self._record(decision, action, agent)
            return decision
        failure = ""
        assessed = False
        model_request = False
        checked_by = None
        if self.model_caller is None:
            failure = "Safety checker is unavailable."
        elif not await self._reserve():
            failure = f"Safety checker request limit reached ({self.max_requests} per run)."
        else:
            model_request = True
            try:
                raw = self.model_caller(packet(action, found, goal, assignment))
                if inspect.isawaitable(raw):
                    raw = await asyncio.wait_for(raw, timeout=self.timeout_seconds)
                decision = _assessment(raw)
                failure = decision.reason
                assessed = True
                checked_by = decision.checked_by
                if decision.allowed:
                    decision = Decision(True, failure, found.triggers, source="model",
                                        model_request=True, checked_by=checked_by)
                    self._record(decision, action, agent)
                    _remember_allowed_host(action)
                    return decision
            except Exception:  # noqa: BLE001 - provider and malformed-output failures fail closed
                failure = "Safety checker failed or returned a malformed decision."
        from harness.catalog import agent_settings
        from harness.record import interruptions

        blocked = Decision(False, f"Blocked by the Safety checker: {failure}", found.triggers,
                           source="model" if assessed else "fail_safe",
                           model_request=model_request, checked_by=checked_by)
        if self.run_dir is not None and agent_settings.interrupts_allow(
            interrupts, agent_settings.APPROVAL
        ):
            self._record(blocked, action, agent)
            try:
                require_download_approval(self.run_dir, action, agent=agent, reason=failure)
            except interruptions.ApprovalDeclined:
                return blocked
            decision = Decision(True, "Person approved this exact action.", found.triggers,
                                source="person_override", person_override=True)
            self._record(decision, action, agent)
            _remember_allowed_host(action)
            return decision
        self._record(blocked, action, agent)
        return blocked


async def check_action(action: ActionMetadata | Mapping, **kwargs) -> Decision:
    """Convenience entry point; checker/run_dir/model_caller are keyword arguments."""
    checker = kwargs.pop("checker", None) or RiskChecker(
        kwargs.pop("run_dir", None), model_caller=kwargs.pop("model_caller", None),
        known_hosts=kwargs.pop("known_hosts", ()), known_sources=kwargs.pop("known_sources", ()),
    )
    return await checker.check(action, **kwargs)


__all__ = (
    "MAX_DOWNLOAD_BYTES",
    "MAX_REQUESTS_PER_RUN",
    "MODEL_TIMEOUT_SECONDS",
    "PROFILE",
    "RECORD_FILE",
    "ActionMetadata",
    "Classification",
    "Decision",
    "RiskChecker",
    "check_action",
    "classify",
    "download_override",
    "grant_download_override",
    "packet",
    "require_download_approval",
)
