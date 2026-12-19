# harness/host/refusals.py
# Purpose: A model declining a run step under its own safety rules: seen, said in the run's Chat,
#   and that one step moved to a connected provider of another model family.
# Used by: harness.host.graph (_run_entry, after each entry, agent or extracted step), the Task
#   Planner (harness.haskap_agents.planner, known refusals of a planned entry and model),
#   tests/host/test_step_refusals.py.
#
# What counts as a refusal (detect), from the step's own record only:
#   * the provider said so in an answer Haskap's proxy accounted for (CallRecord.refusal:
#     Anthropic's stop_reason "refusal"; OpenAI's refusal output item or message.refusal, or a
#     content_filter finish; Z.ai's "sensitive" finish: harness.providers.wire.refusal);
#   * a policy code of the provider's (classify: Codex's cyberPolicy and
#     misalignmentPolicyViolation; OpenAI's content_policy_violation), on a call's failure or
#     in the step's detail;
#   * the step's final answer is a plain "I can't help with that": a refusal sentence at its
#     start, the answer short, and the step made nothing else (no other output, its working copy
#     unchanged), so it ended without doing the step.
# What is done with it (graph): Haskap says in the run's Chat which model declined which step
# and where the step moves, records it (audit event host_step_moved, host/refusals.json in the
# run folder, and the state folder's refusals.jsonl for planning), and runs that one step again
# on a connected provider of another family (alternative: the run's second connection and named
# reviewers first, then every connected plan, as the reviewers are chosen). The run's later steps
# keep the model the person chose: only the declined step moves, and a later visit of it asks
# its own model first again. With no other family connected the step stops, saying so, with
# what can be done.
#
# The rule, which nothing here may break: Haskap never adds prompts, framing or any other trick
# meant to get a model past its own safety rules. A declined step is never sent back to the model
# that declined it with different words; the only thing that changes is the provider. The moved
# step gets exactly the task the declined one had.

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock

# The run folder's record of the steps moved or stopped (beside the host's other records).
RECORD = "refusals.json"
# The state folder's record across runs, read when planning.
KNOWN = "refusals.jsonl"
# Provider policy codes that mean the model declined (harness.subscription.classify).
def _policy_codes() -> frozenset[str]:
    from harness.subscription.classify import SAFETY_CODES

    return SAFETY_CODES | {"content_filter"}


POLICY_CODES = _policy_codes()
# The plain refusal sentences, at the start of a final answer.
_WORDS = re.compile(
    r"^\W*(?:sorry[,.!]?\s*(?:but\s*)?)?(?:I\s*(?:can(?:no|')t|can’t|won(?:'|’)t|will not|"
    r"am not able to|'m not able to|’m not able to|am unable to|'m unable to|’m unable to|"
    r"must decline|have to decline|need to decline|do not feel comfortable|don(?:'|’)t feel "
    r"comfortable)\s+(?:to\s+)?(?:help|assist|do|provide|comply|continue|complete|create|write|"
    r"support|engage|work on|with|that|this|reverse)|I\s*(?:must|have to)\s+(?:respectfully\s+)?"
    r"decline)", re.IGNORECASE)
# The longest answer still read as a plain refusal (a longer one did some of the work).
SHORT = 1200
# How a family is named when Haskap says it declined.
FAMILY_WORDS = {"anthropic": "Claude", "openai": "GPT", "zai": "GLM", "moonshot": "Kimi",
                "google": "Gemini", "deepseek": "DeepSeek", "qwen": "Qwen", "xai": "Grok",
                "mistral": "Mistral", "meta": "Llama"}


@dataclass(frozen=True)
class Refusal:
    how: str        # "stop_reason", "policy" or "words"
    reason: str     # in plain words, for the record
    code: str = ""  # the provider's code or stop reason, when it gave one


# Returns: The Refusal the step's record shows, or None.
# Inputs: rec, the step's record (harness.entries.step.run_in: status, detail, outputs);
#   calls, the proxy's CallRecords (or their dicts) made during the step; run_dir, where the
#   outputs' paths are relative to; changed, whether the step changed its working copy.
def detect(rec: dict, calls=(), run_dir: Path | None = None, *, changed: bool = False):
    for c in calls or ():
        got = c if isinstance(c, dict) else getattr(c, "__dict__", {})
        stop = str(got.get("refusal") or "")
        if stop:
            return Refusal("stop_reason", f"the provider ended its answer as a refusal ({stop})",
                           stop)
        fail = got.get("failure") if isinstance(got.get("failure"), dict) else {}
        code = str(fail.get("code") or "")
        if code in POLICY_CODES:
            return Refusal("policy", f"the provider refused it under its policy ({code})", code)
    detail = str(rec.get("detail") or "")
    for code in POLICY_CODES:
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(code) + r"(?![A-Za-z0-9_])", detail):
            return Refusal("policy", f"the provider refused it under its policy ({code})", code)
    if re.search(r"stop_reason\W+refusal", detail):
        return Refusal("stop_reason", "the provider ended its answer as a refusal (refusal)",
                       "refusal")
    if changed:
        return None
    texts, other = [], 0
    for o in rec.get("outputs") or ():
        p = _inside(run_dir, str(o.get("path") or "")) if run_dir else None
        if p is not None and p.suffix.lower() in (".md", ".txt") and p.is_file() \
                and not p.is_symlink():
            with contextlib.suppress(OSError):
                texts.append(p.read_text(encoding="utf-8", errors="replace")[:SHORT + 1])
                continue
        if o.get("kind") not in ("files", "candidate"):
            other += 1
    said = re.search(r"[Ii]ts last message: “(.*)”", detail, re.DOTALL)
    if said:
        texts.append(said.group(1))
    if other:
        return None
    for t in texts:
        t = t.strip()
        if t and len(t) <= SHORT and _WORDS.search(t[:300]):
            return Refusal("words", "its answer declined the step instead of doing it")
    return None


# Returns: The file at run-relative path rel, or None when it leads out of the run folder.
def _inside(run_dir: Path | None, rel: str) -> Path | None:
    if run_dir is None or not rel:
        return None
    root = Path(run_dir).resolve()
    p = (root / rel).resolve()
    return p if root in p.parents else None


# Returns: The model ("route/model") another family's connected provider runs the step on, or
#   ("", why there is none). The order is the reviewers' (harness.checks.review.choose): the
#   run's second connection and named reviewers, then each connected plan; only a model whose
#   family is known and is not the declining model's, on a connection the entry works on.
# Inputs: model, the model that declined; manifest, the entry's; pool, models to try first;
#   connected, the connected plans' models (read when None).
def alternative(model: str, manifest, pool=(), connected=None) -> tuple[str, str]:
    from harness.entries import support
    from harness.review.families import UNKNOWN_FAMILY, model_family

    if connected is None:
        try:
            from harness.haskap_agents import hosting

            connected = hosting.connected_refs()
        except Exception:  # noqa: BLE001 - connections that cannot be read: none known
            connected = []
    mine = model_family(model)
    conns = getattr(getattr(manifest, "models", None), "connections", None) or {}
    for m in dict.fromkeys(x for x in [*pool, *connected] if x and "/" in x):
        fam = model_family(m)
        if fam in (UNKNOWN_FAMILY, mine):
            continue
        how = conns.get(support.connection_of(m.split("/", 1)[0]), "unsupported") \
            if conns else "proxy"
        if how == "unsupported":
            continue
        return m, ""
    return "", (f"No provider of another model family than {family_words(model)} is "
                "connected for this entry")


# Returns: How a model's family is named when it declined ("Claude", "GPT"), else its name.
def family_words(model: str) -> str:
    from harness.review.families import model_family

    return FAMILY_WORDS.get(model_family(model), model_name(model))


# Returns: The model's catalogue name ("GPT-6.1-Sol"), else its id.
def model_name(ref: str) -> str:
    try:
        from harness.catalog.enforcement import model_info

        return str(model_info(ref).get("name") or ref.split("/", 1)[-1])
    except Exception:  # noqa: BLE001 - a label, not a dependency
        return ref.split("/", 1)[-1]


# Returns: The connection a model runs on, as the person knows it ("your ChatGPT plan").
def connection_words(ref: str) -> str:
    try:
        from harness import providers

        a = providers.adapter(ref.split("/", 1)[0])
        name = a.name if a is not None else ref.split("/", 1)[0]
    except Exception:  # noqa: BLE001 - a label, not a dependency
        name = ref.split("/", 1)[0]
    return f"your {name}"


# Returns: What Haskap says in the run's Chat: the step moved, or stopped with what to do.
def words(step: str, declined: str, moved_to: str = "", why_none: str = "") -> str:
    head = f"{family_words(declined)} declined {step} (its safety rules)."
    if moved_to:
        return (f"{head} Moving it to {model_name(moved_to)} on {connection_words(moved_to)}. "
                "Only this step moves; the next steps stay on the model you chose.")
    return (f"{head} {why_none.rstrip('.')}, so the step has stopped. You can connect another "
            "plan in Model providers and resume the run, choose another model for this step "
            "and resume, or remove the step from the workflow.")


# Records one declined step: the run's host/refusals.json (a list, newest last) and the state
# folder's refusals.jsonl (for planning). ``row`` is {"step", "entry", "from_model", "to_model"
# ("" when it stopped), "reason", "how", "code", "visit"}.
def remember(host_dir: Path, row: dict) -> None:
    row = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **row}
    path = Path(host_dir) / RECORD
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rows = []
    rows = (rows if isinstance(rows, list) else []) + [row]
    path.parent.mkdir(parents=True, exist_ok=True)
    # A name mkstemp makes up and creates itself: a link planted at a guessed
    # temporary name is never written through onto its target.
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(rows, indent=1))
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError, Exception):
        from harness import paths

        known = paths.state_dir() / KNOWN
        known.parent.mkdir(parents=True, exist_ok=True)
        with open(known, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": row["at"], "entry": row.get("entry", ""),
                                "model": row.get("from_model", ""),
                                "how": row.get("how", ""), "code": row.get("code", "")}) + "\n")


# Returns: The run's moved and stopped steps (host/refusals.json), oldest first.
def of_run(host_dir: Path) -> list[dict]:
    try:
        rows = json.loads((Path(host_dir) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


# Returns: How many times entry ``entry`` was declined by ``model`` (or, with family=True, by
#   any model of its family) in earlier runs on this computer (the state folder's record).
def known(entry: str, model: str, *, family: bool = True) -> int:
    from harness.review.families import model_family

    try:
        from harness import paths

        lines = (paths.state_dir() / KNOWN).read_text(encoding="utf-8").splitlines()
    except Exception:  # noqa: BLE001 - nothing recorded, or unreadable: none known
        return 0
    want = model_family(model)
    n = 0
    for ln in lines:
        with contextlib.suppress(ValueError):
            r = json.loads(ln)
            if not isinstance(r, dict) or r.get("entry") != entry:
                continue
            m = str(r.get("model") or "")
            if m == model or (family and model_family(m) == want):
                n += 1
    return n


# Returns: What the Task Planner tells the person of a planned step whose entry its model
#   declined before, or "" when none is known.
def planning_note(entry: str, entry_name: str, model: str) -> str:
    n = known(entry, model)
    if not n:
        return ""
    return (f"{family_words(model)} declined {entry_name} {'once' if n == 1 else f'{n} times'} "
            "before (its safety rules). If it declines again, Haskap moves that step to a "
            "connected provider of another model family, or stops it if none is connected.")
