# harness/host/subcycle.py
# Purpose: What happens when a step's model does not do the step: whether that is so is judged from the
#   run's own records first (judge), then the step moves to the next model on the person's list, or the
#   person is asked, by the reason (Cycle.after). The working copy is put back as it was when the step
#   began, and what the first model made is kept (set_aside).
# Used by: harness.host.graph (_run_entry, after each run of an entry, agent or extracted step),
#   harness.ui.run_finish (picked, once the person gave the run's steps another model),
#   tests/host/test_step_refusals.py, tests/host/test_subcycle.py.
#
# What is believed, in this order; the first that is clear decides, and only what is left unclear is
# read by a model (harness.host.answer_reader), once:
#   1. the provider's own refusal signal or policy code: safety;
#   2. what the agent told Haskap with its tool cannot_do_this (harness.entries.ask_person), unless the
#      step made everything it promised, which a model then reads;
#   3. a usage limit, an outage or a sign-in that ended under a step that failed: "limit";
#   4. a plain, short refusal as the whole answer, with nothing made: safety;
#   5. the project was never used although the agent's record would show it (harness.host.evidence);
#   6. unclear: a refusal sentence in a long answer or after files changed, something promised that was
#      not made, a pack no record shows in use. With no reading, the step's result stands as it is.
#   A refusal whose words speak of safety is about safety, whatever reason was given.
#
# What is done, by reason:
#   * project, work: the next model on the person's list that can do it (Cycle.pick: the saved agent's
#     own list, Haskap's, the run's second model and reviewers, the lists of the person's other agents,
#     then the other connected plans; never one paid per use that is on no list), until one does it,
#     MOST_MODELS have tried, or none is left: then the person is asked.
#   * safety, and "other" (it is not clear why): ONE model of another family, once, with exactly the
#     same task; refused again for any reason, the person is asked. No other plan is tried, and the card
#     offers none.
#   * missing: no other model has what is missing, so the person is asked; the same model then goes on.
#   * limit: the next model on the list, which goes on from the work done so far. With none, the step's
#     failure stands, and the run page offers to wait or to switch (harness.ui.run_finish).
#   * a check's reviewer (``aside``) moves only to a family that made none of the work, and never asks:
#     with no one left the review is missing, which is never a pass.
# Whatever comes next is given exactly the task the first had. Only the person's own words, given on the
# card, are ever added to it. The next model is not told that another refused.
#
# Where it stands is in the run's host/refusals.json (harness.host.refusals.record), so a paused or
# crashed run goes on with the model it had got to, or asks again. A model the person picked since
# (picked) comes before both: the step starts on it, also when it, or its family, did not do the step
# before. That is the person's choice; Haskap itself never sends the step to such a family, and after a
# refusal for safety a pick is the one move there is.

from __future__ import annotations

import contextlib
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.host import evidence, refusals
from harness.host import workflow as hw
from harness.host.refusals import Refusal
from harness.record import events
from harness.runtime import file_lock
from harness.ui.words import saying

# The most models one step is given to in all before the person is asked (as in a conversation:
# harness.haskap_agents.conversation.MOST_TRIES).
MOST_MODELS = 4
# The most of the person's words added to a task.
MAX_NOTE = 2000
# The folder of host/ where a model's work is kept when another starts clean.
ASIDE = "set-aside"
# The most files, and bytes of one, copied there as files (each is in the run's kept copies as well).
ASIDE_FILES, ASIDE_BYTES = 2000, 32 * 1024 * 1024
_POLL = 0.25
# The rows after which a step's models are counted afresh: the person decided.
_CLOSED = ("another_way", "skipped", "stopped")


# What comes after a step's run: the step again ("again": the ``_moved`` it is run with), or its end
# ("rec": the record to go on with).
@dataclass
class Next:
    again: dict | None = None
    rec: dict | None = None


# How a check's reviewing turn differs from a step of the plan: what its folder is filled with, the
# file its verdict is in, and the model families that may not do it.
@dataclass(frozen=True)
class Aside:
    fill: object = None
    verdict: str = ""
    avoid: frozenset[str] = field(default_factory=frozenset)


# ------------------------------------------------------------------ judging what happened

# Returns: The Refusal that step ``rec`` shows, or None when it did its work, failed for a reason of its
#   own, or nothing shows that it did not.
# Inputs: calls, the proxy's records of its requests; answer, its final words, and other, whether it
#   made anything beside them; changed, whether its working copy changed; ran, evidence.project_ran();
#   lacks, evidence.missing(); failure, what its last request ended on (None when it was answered);
#   read(facts), which has a model read the answer and returns one of answer_reader.ANSWERS, or "".
def judge(rec: dict, *, calls, answer: str, other: bool, changed: bool, ran: evidence.Ran, lacks: str,
          failure, read) -> Refusal | None:
    completed = rec.get("status") == "completed"
    if rec.get("status") not in ("completed", "failed"):
        return None         # (stopped, by the person or at a limit of the run's)
    made = other or changed
    # (A long answer is work of its own: an explanation, a report.)
    done = completed and (made or len(answer) > refusals.SHORT) and not lacks \
        and ran.ran != evidence.NO
    got = refusals.provider_signal(rec, calls, made=done)
    if got is not None:
        return got
    words = refusals.reading(answer)
    said = rec.get("cannot") if isinstance(rec.get("cannot"), dict) else None
    facts = _facts(completed, made, lacks, ran)
    if said:
        kind = str(said.get("reason") or "other")
        why = str(said.get("why") or "")
        unsafe = bool(refusals.SAFETY.search(why)) or words.refusal and words.safety
        if done and read(facts) == "did":
            return None
        return Refusal("agent", "it said so with Haskap's tool", kind="safety" if unsafe else kind,
                       said=why)
    limit = _limit(rec, failure)
    if limit is not None:
        return limit
    quote = " ".join(answer.split())[:300]
    if words.refusal == "plain" and not made:
        return Refusal("words", "its answer declined the step instead of doing it", said=quote)
    if completed and ran.ran == evidence.NO and not words.refusal \
            and not refusals.SAFETY.search(answer):
        return Refusal("records", f"it did not use the project: {ran.why}", kind="project")
    unclear = bool(words.refusal) or completed and (
        bool(lacks) or ran.ran == evidence.NO) or not completed and bool(lacks)
    if not unclear or not answer.strip():
        return None
    got = read(facts)
    if got in ("", "did"):
        if got == "" and ran.ran == evidence.NO and completed:
            # (Not used, and its words speak of refusing or of safety: taken as that.)
            return Refusal("records", f"it did not use the project: {ran.why}", said=quote)
        return None
    if got in ("project", "work", "other") and words.refusal and words.safety:
        got = "safety"
    return Refusal("read", "its final answer says so", kind=got, said=quote)


# Returns: The facts of a step, in plain words, for the model that reads its answer.
def _facts(completed: bool, made: bool, lacks: str, ran: evidence.Ran) -> str:
    return "; ".join([
        "the step ended by itself" if completed else "the step ended as failed",
        "it made or changed files" if made else "it changed no file and made nothing but this answer",
        *([f"what it was to make is missing: {lacks}"] if lacks else []),
        {evidence.YES: "the project it was to use ran", evidence.NO: "the project it was to use was "
         "never used", evidence.UNKNOWN: "whether it used the project is not known"}[ran.ran]])


# Returns: The "limit" of a step that failed because its model could not be reached or used, or None.
def _limit(rec: dict, failure) -> Refusal | None:
    from harness.subscription import classify

    kind = str(getattr(failure, "kind", "") or "")
    if rec.get("status") != "failed" or kind not in (
            classify.EXHAUSTED, classify.LIMITED, classify.RATE_UNKNOWN, classify.OUTAGE,
            classify.AMBIGUOUS, classify.AUTH, classify.UNSUPPORTED):
        return None
    return Refusal("provider", f"its connection ended the step ({kind})", kind, kind="limit")


# ------------------------------------------------------------------ the step's cycle

# One step's visit, and what its models did with it so far.
class Cycle:

    # Inputs: run (harness.host.graph.HostRun), node and visit; entry, its catalog entry; point, the
    #   entry point; agent, the saved agent whose own model list it has ("" for none); team, whether it
    #   leads one; aside, for a check's reviewer; workspace, its working copy, and shared, whether that
    #   is the run's; avoid, the families that may not do it.
    def __init__(self, run, node, visit: int, *, entry, point, agent: str = "", team: bool = False,
                 aside: Aside | None = None, workspace: Path | None = None, shared: bool = False,
                 avoid=()) -> None:
        self.run, self.node, self.visit, self.entry, self.point = run, node, visit, entry, point
        self.agent, self.team, self.aside = agent, team, aside
        self.workspace, self.shared = workspace, shared
        self.avoid = frozenset(avoid) | (aside.avoid if aside is not None else frozenset())
        self.start = ""

    # Returns: The rows of this step's visit since the person last decided, oldest first; those that say
    #   what a model did, and with ``picks`` those of the models the person picked too.
    def rows(self, picks: bool = False) -> list[dict]:
        out: list[dict] = []
        for r in refusals.of_run(self.run.host_dir):
            if r.get("step") == self.node.id and r.get("visit") == self.visit:
                out = [] if r.get("act") in _CLOSED else [*out, r]
        return [r for r in out if picks or r.get("act") != "picked"]

    # Returns: The latest row of this step's visit, or {}.
    def _latest(self) -> dict:
        return latest(self.run, self.node.id, self.visit)

    # Returns: The ``_moved`` a step goes on with when its run was paused or cut off after it had moved,
    #   or the person picked a model for it since; None when it starts with its own model.
    def left_at(self) -> dict | None:
        last = self._latest()
        return self._again(last) if last.get("act") in ("moved", "fixed", "another_way", "picked") else None

    # Returns: What ``row`` runs the step with.
    def _again(self, row: dict) -> dict:
        return {"model": str(row.get("to_model") or ""), "from_model": str(row.get("from_model") or ""),
                "reason": str(row.get("reason") or ""), "n": int(row.get("n") or 1),
                "note": str(row.get("note") or ""), "same": row.get("act") in ("fixed", "picked"),
                # Which of the step's folders it works in: the last model's, to go on from its work.
                "folder": int(row.get("folder") or 0)}

    # Keeps the working copy as it is before the step's first run, when nothing else did (the host keeps
    #   each step's start: harness.host.step_starts). A model picked while Haskap asked about the step
    #   starts clean, as one chosen on the question's card does.
    def begin(self) -> None:
        from harness.host import step_starts

        if not self.shared or self.team or self.workspace is None:
            return
        got = step_starts.read(self.run.run_dir, self.node.id, self.visit) or {}
        self.start = str(got.get("files") or "") or next(
            (str(r["start"]) for r in reversed(self.rows()) if r.get("start")), "")
        if not self.start:
            self.start = step_starts._files(self.run, step_starts.contents(self.run.run_dir))[0]
        last = self._latest()
        if last.get("act") == "picked" and last.get("to_clean"):
            row = {k: v for k, v in last.items() if k not in ("at", "to_clean", "words", "say")}
            self._tell(row, self._clean(row, True))

    # ---------------------------------------------------------------- who is next

    # Returns: The models of the person's lists in order, each once, and the connected plans after them.
    def listed(self) -> list[str]:
        from harness.haskap_agents import hosting, spread

        def roster(aid: str) -> list[str]:
            with contextlib.suppress(Exception):
                return [spread.ref_of(r) for r in spread.roster(aid)]
            return []
        mine = [*(roster(self.agent) if self.agent else ()), *roster(spread.HASKAP)]
        given = [self.run.second_model, *self.run.reviewers]
        others: list[str] = []
        with contextlib.suppress(Exception):
            others = [x for a in spread.agent_ids() if a not in (self.agent, spread.HASKAP)
                      and not spread.follows_default(a) for x in roster(a)]
        try:
            can = hosting.connected_refs(paid=True)
            plans = hosting.connected_refs()
        except Exception:  # noqa: BLE001 - connections that cannot be read: none known
            can, plans = [], []
        routes = {r.split("/", 1)[0] for r in can}
        # (A model named for this run is taken as given; a list may name a plan that is not
        # connected now.)
        return list(dict.fromkeys(r for r in [
            *(x for x in mine if x.split("/", 1)[0] in routes), *given,
            *(x for x in others if x.split("/", 1)[0] in routes), *plans] if r and "/" in r))

    # Returns: The next model to give the step to, or "".
    # Inputs: kind, why the last one did not do it; tried, the models it had; anyone, whether a family
    #   that refused may be offered again (for the person to choose).
    def pick(self, kind: str, tried, *, anyone: bool = False) -> str:
        from harness.haskap_agents import hosting
        from harness.review.families import UNKNOWN_FAMILY, model_family

        safety = kind in ("safety", "other")
        rows = self.rows()
        out = {model_family(str(r.get("from_model") or "")) for r in rows
               if r.get("kind") == kind or r.get("kind") in ("safety", "other")}
        if tried and kind != "limit":
            out.add(model_family(tried[-1]))
        for ref in self.listed():
            fam = model_family(ref)
            if ref in tried or fam in self.avoid or safety and fam == UNKNOWN_FAMILY:
                continue
            if fam in out and fam != UNKNOWN_FAMILY and not anyone:
                continue
            if self._works(ref) and hosting.limit_now(ref) is None:
                return ref
        return ""

    # Returns: Whether the step's entry runs on model ``ref``'s connection.
    def _works(self, ref: str) -> bool:
        from harness.entries import support

        route = ref.split("/", 1)[0]
        m, point = self.entry.manifest, self.point
        if self.aside is not None:
            # (A reviewing turn runs on the host agent of its model's own connection.)
            from harness.entries import registry
            from harness.host.workflow import host_agent_for

            m = getattr(registry.get(host_agent_for(route)), "manifest", m)
            point = m.entry_points[0]
        conn = support.connection_of(route)
        conns = getattr(getattr(m, "models", None), "connections", None) or {}
        if conns and conns.get(conn, "unsupported") == "unsupported":
            return False
        try:
            where = self._machine()
            if where:
                from harness.machines import fit

                return not fit.at_start(m, where, None, conn)
            return not support.here_refusal(m, conn, "local", point.id)
        except Exception:  # noqa: BLE001 - what cannot be told now is said when it starts
            return True

    # Returns: The machine the step runs on, which it stays on whatever its model ("": this computer).
    def _machine(self) -> str:
        from harness.host import graph

        return "" if self.team or self.aside is not None else graph.machine_of(self.run, self.node)

    # ---------------------------------------------------------------- after a run of it

    # Returns: What comes next, or None when ``rec`` stands as it is.
    # Inputs: rec, the record of the run just ended, on ``model``; calls, folder, since and host, for
    #   judge() and evidence; changed, whether the working copy changed since the step began; moved, the
    #   ``_moved`` it was run with.
    def after(self, rec: dict, *, model: str, calls, folder: Path, since: dict, host: str,
              changed: bool, moved: dict | None) -> Next | None:
        moved = moved or {}
        if rec.get("blocker"):
            # It never started here. A step's own model that cannot is the person's to put right; one it
            # was moved to is passed over ("quota": a model with no known price).
            if not moved.get("model") or moved.get("same") or rec["blocker"] not in ("environment", "quota"):
                return None
            found = Refusal("start", str(rec.get("detail") or "it could not start")[:300],
                            kind="limit", code="environment")
        else:
            found = self._judged(rec, model, calls, folder, since, host, changed)
        if found is None:
            return None
        rows = self.rows()
        tried = [*dict.fromkeys(str(r.get("from_model") or "") for r in rows), model]
        name = self.entry.manifest.name
        row = {"step": self.node.id, "visit": self.visit, "entry": self.entry.id, "kind": found.kind,
               "from_model": model, "to_model": "", "reason": found.reason, "how": found.how,
               "code": found.code, "said": found.said, "project": name, "start": self.start,
               "n": int(moved.get("n") or 0) + 1, "note": str(moved.get("note") or "")}
        row["folder"] = int(moved.get("folder") or 0) if found.kind in ("limit", "missing") else row["n"]
        report = rec.get("cannot") if isinstance(rec.get("cannot"), dict) else {}
        row.update({k: str(report[k])[:300] for k in ("done", "left") if report.get(k)})
        refusals.remember(row, str(self.run.repo or ""))
        safety = found.kind in ("safety", "other")
        # (One move after a refusal for safety, whatever the second model then says, and also when it was
        # the person who made it: a model they picked, cut off by a limit, is theirs to replace.)
        every = self.rows(picks=True)
        moved_once = any(r.get("kind") in ("safety", "other") and r.get("to_model") for r in every)
        theirs = moved_once and any(r.get("act") == "picked" for r in every)
        nxt = ""
        if found.kind != "missing" and not theirs and (found.kind == "limit" or not moved_once) \
                and len(dict.fromkeys(tried)) < MOST_MODELS:
            # (The one other family, cut off before it answered: this is still that one move.)
            nxt = self.pick("safety" if moved_once else found.kind, tried)
        if nxt:
            return self._move(row, nxt, changed)
        if found.kind == "limit":
            return None
        if self.aside is not None:
            say = refusals.did_say(found.kind, model, project=name, quiet=found.how == "records")
            self._tell({**row, "act": "stopped"}, [say])
            return Next(rec={**rec, "status": "failed", "blocker": "refused",
                             "detail": f"{refusals.english(say)}, and no other model may review it"})
        return self._ask(row, rec, changed, safety=safety or moved_once)

    # Returns: The Refusal the run just ended shows, or None (judge, with what it needs read).
    def _judged(self, rec, model, calls, folder, since, host, changed) -> Refusal | None:
        run, node = self.run, self.node
        answer, other = refusals.answer_of(rec, Path(run.run_dir))
        verdict = self.aside.verdict if self.aside is not None else \
            str(getattr(node, "verdict_file", "") or "")
        lacks = evidence.missing(self.point, rec, shared=self.shared, changed=changed, verdict=verdict,
                                 workspace=self.workspace or folder / "workspace")
        made = other or changed or bool(verdict) and not lacks
        answered = sum(1 for c in calls if int(getattr(c, "status", 0) or 0) == 200)
        ran = evidence.project_ran(
            self.entry, "extracted" if node.type == "extracted" else self.entry.manifest.kind,
            host=host, folder=folder, run_dir=Path(run.run_dir), since=since, requests=answered,
            something=made)
        state = getattr(run.proxy, "state", None)
        ended = getattr(state, "ended_failure", None)
        # (With two connections it cannot be told whose request it was.)
        failure = ended(str(rec.get("call_id") or "")) if ended and not run.second_model else None

        def read(facts: str) -> str:
            from harness.host import answer_reader

            got = answer_reader.read(
                run, node.id, task=node.task, facts=facts, answer=answer or str(
                    (rec.get("cannot") or {}).get("why") or ""),
                project=self.entry.manifest.name if node.type != "agent" else "",
                refs=[model, *self.listed()])
            run.record(events.HostAnswerRead(node=node.id, visit=self.visit, model=got.model,
                                             answer=got.answer, facts=facts, why=got.why))
            return got.answer

        return judge(rec, calls=calls, answer=answer, other=other or bool(verdict) and not lacks,
                     changed=changed, ran=ran, lacks=lacks, failure=failure, read=read)

    # Gives the step to model ``nxt``: says so, records it, and puts the working copy back.
    def _move(self, row: dict, nxt: str, changed: bool, *, asked: bool = False) -> Next:
        row = {**row, "act": "moved", "to_model": nxt}
        say = refusals.moved_say(row["kind"], row["from_model"], nxt, project=row["project"],
                                 quiet=row["how"] == "records", code=row["code"]) if not asked else \
            saying("You gave this step to {now}.", now=refusals.model_name(nxt))
        clean = self._clean(row, changed)
        self._tell(row, [say, *clean])
        return Next(again=self._again(row))

    # Puts the working copy back as it was when the step began, what was done to it since kept, unless it
    #   is worth going on from: a limit cut the first model off, or a leader's copy holds the work of its
    #   team. ``row`` gets "kept", the folder. Returns: the sayings of it.
    def _clean(self, row: dict, changed: bool) -> list[dict]:
        if not self.shared or not changed or row["kind"] == "limit":
            return []
        who = refusals.model_name(row["from_model"])
        if self.team:
            return [saying("It went on from the work its team had brought in.")]
        try:
            row["kept"] = set_aside(self.run, self.node.id, self.visit, row["n"], self.workspace,
                                    self.start)
        except Exception as exc:  # noqa: BLE001 - said, and the step goes on from the copy as it is
            row["not_clean"] = f"{type(exc).__name__}: {exc}"[:300]
            return [saying("The project could not be put back as it was before this step, so it went on "
                           "from what {was} changed.", was=who)]
        return [saying("The project is as it was before this step; what {was} changed is kept in {folder}.",
                       was=who, folder=row["kept"])]

    # Records ``row`` (its sentence: ``says``, one after another) in the run and says it in its Chat.
    def _tell(self, row: dict, says: list[dict]) -> None:
        say = says[0] if len(says) == 1 else {"t": "{all}", "v": {"all": says}}
        words = refusals.english(say)
        refusals.record(self.run.host_dir, {**row, "words": words, "say": say})
        self.run.record(events.HostStepMoved(
            node=self.node.id, visit=self.visit, entry=self.entry.id, from_model=row["from_model"],
            to_model=row.get("to_model") or "", reason=row["reason"], how=row["how"], words=words,
            say=say, kind=row["kind"], act=row["act"], kept=str(row.get("kept") or "")))

    # ---------------------------------------------------------------- asking the person

    # Returns: What comes next when the run was paused or cut off while the person was being asked, or None.
    def ask_again(self) -> Next | None:
        last = self._latest()
        if last.get("act") != "asked":
            return None
        return self._ask({k: v for k, v in last.items() if k not in ("act", "at", "words", "say")},
                         {"outputs": [], "problems": []}, bool(last.get("changed")),
                         safety=bool(last.get("safety")), again=True)

    # Asks the person what to do with the step no model did, on the card its agents' questions use, and
    #   does it. (No one is there: it waits, and the run's notification says it asks.)
    def _ask(self, row: dict, rec: dict, changed: bool, *, safety: bool, again: bool = False) -> Next:
        rows = [r for r in self.rows() if r.get("act") != "asked"]
        did = [refusals.did_say(r["kind"], r["from_model"], project=r["project"], quiet=r["how"] == "records")
               for r in [*rows, row] if r.get("kind") != "limit"]
        if not again:
            self._tell({**row, "act": "asked", "changed": changed, "safety": safety},
                       [saying("{what}. Haskap asks you what to do.", what=did[-1])])
        tried = [*(str(r.get("from_model") or "") for r in rows), row["from_model"]]
        nxt = "" if safety or row["kind"] == "missing" else self.pick(row["kind"], tried, anyone=True)
        can = self._choices(row["kind"], nxt)
        got = self._answer(self._question(row, did, [*rows, row]), can)
        what, note = got
        if what == "another_way" and not note:
            what, note = self._answer([saying("What should be done differently in this step?")], [])
        if what == "try" and nxt:
            return self._move({**row, "how": "person"}, nxt, changed, asked=True)
        row = {**row, "how": "person", "note": "\n".join(x for x in (row["note"], note) if x)[:MAX_NOTE]}
        if what == "ready":
            row = {**row, "act": "fixed", "to_model": row["from_model"]}
            self._tell(row, [saying("You said it is ready, so {now} went on with this step.",
                                    now=refusals.model_name(row["from_model"]))])
            return Next(again=self._again(row))
        if what == "another_way":
            row = {**row, "folder": row["n"], "act": "another_way", "to_model": ""}
            clean = self._clean(row, changed)
            self._tell(row, [saying("This step is done again, the way you said."), *clean])
            return Next(again=self._again(row))
        if what == "skip":
            row = {**row, "act": "skipped"}
            clean = self._clean(row, changed)
            self._tell(row, [saying("You skipped this step."), *clean])
            return Next(rec={**rec, "status": "skipped", "outputs": [], "problems": [],
                             "detail": "The person skipped this step."})
        said = saying("{what}, and you stopped the run here.", what=did[-1])
        self._tell({**row, "act": "stopped"}, [said])
        return Next(rec={**rec, "status": "failed", "blocker": "refused",
                         "detail": refusals.english(said), "detail_say": said})

    # Returns: What the card offers: [(what, its label, its detail)], as sayings.
    def _choices(self, kind: str, nxt: str) -> list[tuple[str, dict, dict | None]]:
        out: list[tuple[str, dict, dict | None]] = []
        if nxt:
            out.append(("try", saying("Try {model}", model=refusals.model_name(nxt)), None))
        if kind == "missing":
            out.append(("ready", saying("It is ready, go on"),
                        saying("The same model goes on, with the work it has done.")))
        out.append(("another_way", saying("Do it another way"), saying("Say what to do differently.")))
        if skippable(self.run, self.node):
            out.append(("skip", saying("Skip this step"), saying("The run goes on without it.")))
        # (The other of two agents trying the same step goes on: harness.host.race.)
        out.append(("stop", saying("Stop this attempt") if tried_step(self.run, self.node.id)
                    else saying("Stop the run"), None))
        return out

    # Returns: The question's lines, as sayings: what each model said, and what is done and left.
    def _question(self, row: dict, did: list[dict], rows: list[dict]) -> list[dict]:
        name = str(getattr(self.node, "label", "") or "") or self.entry.manifest.name
        out = [saying("Step “{step}” is missing something. What should Haskap do?", step=name)
               if row["kind"] == "missing" else
               saying("Step “{step}” is not done. What should Haskap do?", step=name)]
        said = [str(r.get("said") or "") for r in rows if r.get("kind") != "limit"]
        for what, words in zip(did, said, strict=True):
            words = " ".join(words.split())[:240]
            out.append(saying("• {what}: “{words}”", what=what, words=words) if words else
                       saying("• {what}.", what=what))
        if row.get("done"):
            out.append(saying("• Done so far: {words}", words=row["done"]))
        if row.get("left"):
            out.append(saying("• Still to do: {words}", words=row["left"]))
        return out

    # Asks ``lines`` with the choices ``can`` (answered).
    # Returns: (what they chose: a name of ``can``, or "another_way" for words of their own; their words).
    def _answer(self, lines: list[dict], can) -> tuple[str, str]:
        got, words = answered(self.run, self.node.id, lines, can)
        return got or "another_way", words


# ------------------------------------------------------------------ helpers

# Asks the person ``lines`` (sayings) for step ``step`` of ``run`` with the choices ``can`` ([(name, its
#   label, its detail or None)], as sayings) and waits for the answer, however long it takes; paused, the
#   run stops here and asks again when it is resumed. ``own``: whether they may answer in words of their own.
# Returns: (the name they chose, "" for words of their own; their words); ("stop", "") when the run's
#   steps are stopped meanwhile.
# Used by: Cycle, harness.host.race.
def answered(run, step: str, lines: list[dict], can, own: bool = True) -> tuple[str, str]:
    from harness.entries import ask_person
    from harness.host import graph
    from harness.runtime import pause_request

    where = Path(run.run_dir)
    # (One left by a process of this run that ended while it waited.)
    for q in ask_person.pending(where):
        if not q.get("entry_id") and q.get("step") == step:
            ask_person.finish(where, q["id"], "withdrawn", why="asked again")
    question = "\n".join(refusals.english(x) for x in lines)[:ask_person.MAX_QUESTION]
    q = ask_person.ask(where, question, [
        {"label": refusals.english(label), "detail": refusals.english(detail) if detail else ""}
        for _, label, detail in can], own, step=step, max_s=0,
        say={"question": lines, "choices": [[a, b] for _, a, b in can]})

    # Records how the question stands.
    def told(status: str, **more) -> None:
        run.record(events.AdapterQuestion(
            ticket_id=run.run_id, state=step, entry_id="Haskap", question_id=q["id"], status=status,
            question=question, choices=[refusals.english(label) for _, label, _ in can], **more))

    told("asked")
    while (got := ask_person.take(where, q["id"])) is None:
        paused = pause_request.pause_requested(where) is not None
        if paused or run.stopped():
            why = "the run was paused" if paused else "the run was stopped"
            ask_person.finish(where, q["id"], "withdrawn", why=why)
            told("withdrawn", why=why)
            if not paused:
                return "stop", ""
            graph.stop_here({"kind": "pause", "node": step})
            return answered(run, step, lines, can, own)
        time.sleep(_POLL)
    ask_person.finish(where, q["id"], "answered", got=got)
    told("answered", answer=got["answer"], choice=got["choice"], by=got["by"])
    k = got.get("choice")
    if isinstance(k, int) and 0 <= k < len(can):
        return can[k][0], str(got.get("note") or "").strip()[:MAX_NOTE]
    return "", str(got.get("answer") or "").strip()[:MAX_NOTE]


# Returns: The latest row of step ``step``'s visit in the run's record, or {}.
def latest(run, step: str, visit: int) -> dict:
    return _last(run.host_dir, step, visit)


# The same, in the run whose host/ folder is ``host_dir``.
def _last(host_dir: Path, step: str, visit: int) -> dict:
    return next((r for r in reversed(refusals.of_run(host_dir))
                 if r.get("step") == step and r.get("visit") == visit), {})


# Returns: {step: its visit} of the steps that had begun and not ended, in a run's audit records ``rows``.
def under_way(rows) -> dict[str, int]:
    ended: dict[str, int] = {}
    out: dict[str, int] = {}
    for r in rows:
        if r.get("event") == "host_step":
            ended[str(r.get("node"))] = int(r.get("visit") or 0)
            out.pop(str(r.get("node")), None)
        elif r.get("event") == "adapter_started":
            out.setdefault(str(r.get("state")), ended.get(str(r.get("state")), 0) + 1)
        elif r.get("event") == "host_step_moved":
            out[str(r.get("node"))] = int(r.get("visit") or 0)
    return out


# The person picked ``model`` for step ``step`` of run ``run_dir``, which no process drives now, while its
#   visit ``visit`` was under way on ``was``: recorded and said, so that the step goes on with it, whatever
#   it had been moved to, and is shown on it from now on. A question about the step is answered by it.
def picked(run_dir: Path, step: str, visit: int, model: str, was: str = "") -> None:
    from harness.entries import ask_person
    from harness.host import run_files
    from harness.record import jsonl

    run_dir = Path(run_dir)
    last = _last(run_dir / run_files.HOST_DIR, step, visit)
    act, kind = last.get("act"), str(last.get("kind") or "")
    # (What a model that did not do the step left in the project is put back before the next one starts,
    # unless it is worth going on from: Cycle.begin. "to_clean" says that it is still to be done.)
    dirty = bool(last.get("changed")) and kind not in ("limit", "missing") if act == "asked" \
        else bool(last.get("to_clean")) if act == "picked" else False
    say = saying("You gave this step to {now}.", now=refusals.model_name(model))
    row = {**{k: last[k] for k in ("entry", "reason", "code", "project", "start", "n", "note", "folder")
              if k in last},
           "step": step, "visit": visit, "act": "picked", "how": "person",
           # (Done another way, the step had begun anew: what came before no longer counts.)
           "kind": "" if act == "another_way" else kind,
           "from_model": str(last.get("from_model") or "") if dirty else was, "to_model": model,
           **({"to_clean": True} if dirty else {})}
    words = refusals.english(say)
    if last:
        refusals.record(run_dir / run_files.HOST_DIR, {**row, "words": words, "say": say})
    for q in ask_person.pending(run_dir):
        if not q.get("entry_id") and q.get("step") == step:
            ask_person.finish(run_dir, q["id"], "withdrawn", why="another model was picked")
    jsonl.append(run_dir / "audit.jsonl", events.HostStepMoved(
        node=step, visit=visit, entry=str(row.get("entry") or ""), from_model=row["from_model"],
        to_model=model, reason=str(row.get("reason") or ""), how="person", words=words, say=say,
        kind=row["kind"], act="picked").to_record(run_dir.name))


# Returns: The step ``nid`` is one of the two attempts at in ``run`` (harness.host.race), "" when it is a
#   step of its own.
def tried_step(run, nid: str) -> str:
    last = (getattr(run, "within", ()) or ({},))[-1]
    step = str(last.get("node") or "")
    return step if last.get("id") in hw.TRIES and nid == hw.attempt_id(step, last["id"]) else ""


# Returns: Whether the run's plan can go on without step ``node``: no other step takes or checks what it
#   makes, and a way leads on once it is done.
def skippable(run, node) -> bool:
    from harness.host import graph, routes

    if run.workflow.node(node.id) is None or getattr(node, "check", None) is not None:
        return False
    # (One of two attempts at a step: what takes the step's work names the step.)
    names = {node.id, tried_step(run, node.id) or node.id}
    named: set[str] = set()

    def walk(v, own: str) -> None:
        if isinstance(v, dict):
            own = str(v.get("id") or own)
            for k, x in v.items():
                if k in ("inputs", "of") and isinstance(x, list | tuple) and own not in names:
                    named.update(str(i) for i in x if isinstance(i, str))
                walk(x, own)
        elif isinstance(v, list | tuple):
            for x in v:
                walk(x, own)
    try:
        walk(routes.plan_now(run).dump(), "")
    except Exception:  # noqa: BLE001 - a plan that cannot be read says nothing may be left out
        return False
    walk(run.workflow.dump(), "")
    return not names & named and graph.choose(run.workflow, node.id, "completed", {})[0] is not None


# Keeps what step ``step`` changed in ``workspace`` in the run's folder, and puts the working copy back as
#   list ``start`` has it (harness.host.kept_copies), its keys for runs written again.
# Returns: The folder it is kept in, relative to the run's.
# Errors: ValueError with no start; harness.host.kept_copies.KeptError, OSError: the copy is as it was.
def set_aside(run, step: str, visit: int, n: int, workspace: Path, start: str) -> str:
    from harness.host import run_files, run_key_files, step_starts

    if not start:
        raise ValueError("where the project stood before this step was not kept")
    workspace, kept = Path(workspace), step_starts.contents(run.run_dir)
    now, why = step_starts._files(run, kept)
    if why:
        raise ValueError(why)
    dest = run.host_dir / ASIDE / f"{step}-{visit}-{n}"
    file_lock.rmtree(dest, ignore_errors=True)
    (dest / "files").mkdir(parents=True)
    was, new = _files_of(kept, start), _files_of(kept, now)
    changed = sorted(p for p, row in new.items() if (was.get(p) or [0] * 5)[3] != row[3])
    removed = sorted(set(was) - set(new))
    for rel in [p for p in changed if not p.startswith(".git/")][:ASIDE_FILES]:
        src = workspace / rel
        if src.is_symlink() or not src.is_file() or src.stat().st_size > ASIDE_BYTES \
                or run.run_keys and rel == run_key_files.ENV:
            continue
        (dest / "files" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest / "files" / rel)
    run_files.write_json(dest / "changes.json", {"changed": [p for p in changed if not p.startswith(".git/")],
                                             "removed": [p for p in removed if not p.startswith(".git/")],
                                             "before": start, "after": now})
    fresh, old = (workspace.with_name(f"{workspace.name}.{x}") for x in ("fresh", "old"))
    for p in (fresh, old):
        file_lock.rmtree(p, ignore_errors=True)
    left_out = kept.restore(start, fresh, [workspace])
    # (A large folder .gitignore names was only listed, and has changed: it stays as it is now, so that
    # the project's installed packages are not lost with it.)
    for rel in left_out:
        if (workspace / rel).is_dir() and not (fresh / rel).exists():
            (fresh / rel).parent.mkdir(parents=True, exist_ok=True)
            os.rename(workspace / rel, fresh / rel)
    os.rename(workspace, old)
    try:
        os.rename(fresh, workspace)
    except OSError:
        os.rename(old, workspace)
        raise
    file_lock.rmtree(old, ignore_errors=True)
    if run.run_keys:
        run_key_files.write(workspace, run.host_dir, run.run_keys)
    return dest.relative_to(Path(run.run_dir)).as_posix()


# Returns: The files of list ``sha``, those of its folders that are only listed included: {path: row}.
def _files_of(kept, sha: str) -> dict:
    doc = kept.get_json(sha)
    out = dict(doc["files"])
    for part in (doc.get("groups") or {}).values():
        out.update(kept.get_json(part)["files"])
    return out


# Returns: The task of a step done another way: ``task``, and what the person said of it.
def with_note(task: str, note: str) -> str:
    return (f"{task}\n\nThis step is done again, another way. The person says: {note}").strip() \
        if note else task


__all__ = ("ASIDE", "MOST_MODELS", "Aside", "Cycle", "Next", "answered", "judge", "latest", "set_aside", "skippable", "with_note")
