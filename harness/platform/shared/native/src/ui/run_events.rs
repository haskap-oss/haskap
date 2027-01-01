// harness/platform/shared/native/src/ui/run_events.rs
// Purpose: What happened in a run, a record at a time, as its page says it: which sentence and with which
//   values. The sentences themselves are harness/ui/host_runs.py's (EVENT_WORDS).
// Used by: ui/run_steps.rs, harness/ui/host_runs.py (event_words, grant_words, result_check_view).

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

use super::data::{
    Any, Dict, at, cut, dict, dicts, is, is_text, items, named, raw, rstrip, some, string, text,
};
use super::words::{Sentences, say};
use crate::py::Text;

// How many of what a check of a result found are shown.
const CHECK_ITEMS: usize = 5;

// The word a sentence shows for a status, outcome or decision code of a record.
const CODES: [&str; 11] = [
    "completed",
    "failed",
    "stopped",
    "passed",
    "blocked",
    "approve",
    "revise",
    "reject",
    "review",
    "approved",
    "asked",
];

// What says the events of a run.
#[pyclass(frozen)]
pub struct Events {
    said: Py<Sentences>,
}

fn empty(py: Python<'_>) -> Any<'_> {
    PyString::new(py, "").into_any()
}

// Returns: ``len(d.get(key) or [])``, as Python's own number.
fn length<'py>(d: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    let n = some(d, key)?.map_or(Ok(0), |v| v.len())?;
    Ok(n.into_pyobject(d.py())?.into_any())
}

impl Events {
    fn all(&self) -> &Sentences {
        self.said.get()
    }

    // Returns: The word for the code ``d.get(key)``, in the person's language; any other code as the record has it.
    fn code<'py>(&self, d: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
        let code = raw(d, key)?;
        match CODES.iter().find(|c| is_text(&code, c)) {
            Some(known) => self.all().say(d.py(), &format!("code_{known}"), None),
            None => Ok(code),
        }
    }

    // Returns: What step ``node`` of the one-step workflow is called; another workflow's by its own id.
    fn step<'py>(&self, py: Python<'py>, node: &Text) -> PyResult<Any<'py>> {
        for (id, name) in [
            ("run", "step_run"),
            ("check", "step_check"),
            ("approve", "step_approve"),
        ] {
            if node.is(id) {
                return self.all().say(py, name, None);
            }
        }
        Ok(node.into_pyobject(py)?.into_any())
    }

    // Returns: What the ending ``kind`` is called; "" for one not named here.
    fn ending<'py>(&self, py: Python<'py>, kind: &Text) -> PyResult<Any<'py>> {
        for known in [
            "completed",
            "target_unmet",
            "external_blocker",
            "resources_exhausted",
        ] {
            if kind.is(known) {
                return self.all().say(py, &format!("end_{known}"), None);
            }
        }
        Ok(empty(py))
    }

    // Returns: The name machine ``id`` is shown by.
    fn machine<'py>(&self, py: Python<'py>, id: &Text) -> PyResult<Any<'py>> {
        let runs = py.import("harness.ui.host_runs")?;
        runs.call_method1("_machine_name", (id,))
    }

    // Returns: A revoked grant in the person's words: what it was for, its grant id, how many requests it
    //   carried and why it ended.
    fn grant<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let n = match at(r, "requests")? {
            Some(n) if n.is_instance_of::<PyInt>() => n,
            _ => PyInt::new(py, 0).into_any(),
        };
        let (of, why) = (text(r, "use")?, text(r, "reason")?);
        let known = [
            "model",
            "second_connection",
            "safety_check",
            "review",
            "answer_check",
            "search",
        ];
        let name = known.iter().find(|k| of.is(k)).unwrap_or(&"other");
        let what = all.say(py, &format!("grant_{name}"), None)?;
        let ended = if of.is("safety_check") && why.is("finished") {
            all.say(py, "ended_answered", None)?
        } else if let Some(known) = ["finished", "stopped", "failed", "expired"]
            .iter()
            .find(|k| why.is(k))
        {
            all.say(py, &format!("ended_{known}"), None)?
        } else if why.is("") {
            all.say(py, "ended", None)?
        } else {
            (&why).into_pyobject(py)?.into_any()
        };
        let values = dict!(py, {"use" => what, "entry" => raw(r, "entry_id")?, "grant" => raw(r, "grant_id")?,
            "ended" => ended});
        all.count(&n, "withdrew_one", "withdrew", Some(&values))
    }

    // Returns: What an entry says of its question (an adapter_question record).
    fn question<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let q = cut(text(r, "question")?, 300);
        if is(r, "status", "asked")? {
            return say!(
                all,
                py,
                "asked_you",
                entry = raw(r, "entry_id")?,
                question = q
            );
        }
        if is(r, "status", "answered")? {
            let answer = cut(text(r, "answer")?, 300);
            return say!(all, py, "you_answered", question = q, answer = answer);
        }
        let name = if is(r, "status", "unanswered")? {
            "unanswered"
        } else {
            "withdrawn"
        };
        if some(r, "why")?.is_some() {
            let why = cut(text(r, "why")?, 300);
            return say!(all, py, &format!("{name}_why"), question = q, why = why);
        }
        say!(all, py, name, question = q)
    }

    // Returns: That an entry started, and on which model or models (not said of one that calls none).
    fn started<'py>(&self, r: &Dict<'py>, calls_model: bool) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let entry = raw(r, "entry_id")?;
        let model = text(r, "model")?;
        let mut models: Option<Any<'py>> = None;
        // (Two connections: which agent used which.)
        for c in dicts(r, "connections")? {
            if !calls_model {
                break;
            }
            let mut on = named(&c, "model")?;
            if some(&c, "agent")?.is_some() {
                on.push(" (");
                on.push(named(&c, "agent")?);
                on.push(")");
            }
            models = Some(match models {
                Some(one) => say!(all, py, "and", one = one, other = on)?,
                None => on.into_pyobject(py)?.into_any(),
            });
        }
        if let Some(models) = models {
            return say!(
                all,
                py,
                "entry_started_models",
                entry = entry,
                models = models
            );
        }
        if calls_model && !model.is("") {
            return say!(all, py, "entry_started_model", entry = entry, model = model);
        }
        say!(all, py, "entry_started", entry = entry)
    }

    // Returns: How an entry ended, with what it made.
    fn finished<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let mut counts = all.count(&length(r, "outputs")?, "deliverable", "deliverables", None)?;
        if some(r, "problems")?.is_some() {
            let problems = all.count(&length(r, "problems")?, "problem", "problems", None)?;
            counts = say!(
                all,
                py,
                "made_problems",
                deliverables = counts,
                problems = problems
            )?;
        }
        let detail = cut(text(r, "detail")?, 400);
        say!(
            all,
            py,
            "entry_ended",
            entry = raw(r, "entry_id")?,
            status = self.code(r, "status")?,
            detail = detail,
            counts = counts
        )
    }

    // Returns: What a record says of how it went: its saying in the language in force, else its English.
    fn detail(&self, r: &Dict<'_>) -> PyResult<Text> {
        let said = match at(r, "detail_say")? {
            Some(s) if s.is_instance_of::<PyDict>() => self.all().saying(&s)?.extract::<Text>()?,
            _ => Text::default(),
        };
        if said.is("") {
            text(r, "detail")
        } else {
            Ok(said)
        }
    }

    // Returns: How a step ended, "" for an entry's (its own event says it) and an end's.
    fn ended<'py>(&self, r: &Dict<'py>, node: &Text) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let detail = cut(self.detail(r)?, 600);
        let with = |name: &str| {
            if detail.is("") {
                name.to_string()
            } else {
                format!("{name}_why")
            }
        };
        if is(r, "node_type", "check")? {
            let name = if is(r, "outcome", "passed")? {
                "checks_passed"
            } else {
                "checks_failed"
            };
            return say!(all, py, &with(name), detail = &detail);
        }
        if is(r, "node_type", "person")? {
            return say!(
                all,
                py,
                &with("decision"),
                outcome = self.code(r, "outcome")?,
                detail = &detail
            );
        }
        if is(r, "node_type", "end")? || is(r, "outcome", "completed")? {
            return Ok(empty(py));
        }
        say!(
            all,
            py,
            &with("step_ended"),
            step = self.step(py, node)?,
            outcome = self.code(r, "outcome")?,
            detail = &detail
        )
    }

    // Returns: Why a run waits.
    fn paused<'py>(&self, r: &Dict<'py>, node: &Text) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        if is(r, "reason", "person")? {
            let q = some(r, "question")?;
            let q = q.map_or_else(|| all.say(py, "decide", None), Ok)?;
            return say!(all, py, "waits_decision", question = q);
        }
        for reason in ["budget", "machine"] {
            if is(r, "reason", reason)? {
                let q = raw(r, "question")?;
                return say!(
                    all,
                    py,
                    &format!("paused_{reason}"),
                    step = self.step(py, node)?,
                    question = q
                );
            }
        }
        let name = if is(r, "reason", "plan")? {
            "paused_plan"
        } else {
            "paused_you"
        };
        say!(all, py, name, step = self.step(py, node)?)
    }

    // Returns: What the person published of a run's change.
    fn published<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let act = named(r, "action")?;
        if act.is("push") {
            return say!(
                all,
                py,
                "pushed",
                branch = raw(r, "branch")?,
                repo = raw(r, "repo")?
            );
        }
        if act.is("open_pr") {
            return say!(
                all,
                py,
                "opened_pr",
                number = raw(r, "number")?,
                repo = raw(r, "repo")?
            );
        }
        if act.is("mark_ready") {
            return say!(all, py, "marked_ready", number = raw(r, "number")?);
        }
        if act.is("merge") {
            return say!(
                all,
                py,
                "merged_pr",
                number = raw(r, "number")?,
                method = raw(r, "method")?
            );
        }
        Ok(empty(py))
    }

    // Returns: What happened to a route that runs beside others (a host_route record), in one sentence.
    fn route<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let status = text(r, "status")?;
        let name = some(r, "title")?.map_or_else(|| text(r, "route"), |t| string(&t))?;
        let detail = cut(rstrip(&text(r, "detail")?, b". "), 400);
        if some(r, "race")?.is_some() {
            return self.attempt(r, &status, &name, &detail);
        }
        let lead = text(r, "lead")?;
        if !lead.is("") && status.is("started") {
            let words = (&detail).into_pyobject(py)?.call_method0("split")?;
            let task = PyString::new(py, " ").call_method1("join", (words,))?;
            return say!(
                all,
                py,
                "member_started",
                agent = &lead,
                member = &name,
                task = task
            );
        }
        if status.is("stopped") {
            return say!(all, py, "member_stopped", member = &name, detail = &detail);
        }
        if status.is("started") {
            let machine = text(r, "machine")?;
            if machine.is("") {
                return say!(all, py, "route_started", route = &name);
            }
            return say!(
                all,
                py,
                "route_started_on",
                route = &name,
                machine = self.machine(py, &machine)?
            );
        }
        if status.is("waiting") {
            let machine = self.machine(py, &text(r, "machine")?)?;
            return say!(all, py, "route_waits", route = &name, machine = machine);
        }
        for known in [
            "share",
            "tests_passed",
            "tests_failed",
            "tests_mended",
            "tests_left",
            "completed",
        ] {
            if status.is(known) {
                return say!(
                    all,
                    py,
                    &format!("route_{known}"),
                    route = &name,
                    detail = &detail
                );
            }
        }
        if status.is("failed") {
            let known = if detail.is("") {
                "route_failed"
            } else {
                "route_failed_why"
            };
            return say!(all, py, known, route = &name, detail = &detail);
        }
        if status.is("merged") {
            let values = dict!(py, {"route" => &name});
            return all.count(
                &length(r, "files")?,
                "route_merged_one",
                "route_merged",
                Some(&values),
            );
        }
        let files = items(r, "conflicts")?
            .iter()
            .map(string)
            .collect::<PyResult<Vec<_>>>()?;
        let mut first = Text::default();
        for (i, f) in files.iter().take(5).enumerate() {
            if i > 0 {
                first.push(", ");
            }
            first.push(f);
        }
        let more = if files.len() > 5 {
            say!(all, py, "and_more", files = first, n = files.len() - 5)?
        } else {
            first.into_pyobject(py)?.into_any()
        };
        if !lead.is("") {
            return say!(
                all,
                py,
                "member_conflict",
                member = &name,
                agent = &lead,
                files = more
            );
        }
        say!(all, py, "route_conflict", route = &name, files = more)
    }

    // Returns: What happened to one of the two attempts at a step, in one sentence; "" for what the race's own
    //   words say (harness.record.events.HostRace).
    fn attempt<'py>(
        &self,
        r: &Dict<'py>,
        status: &Text,
        name: &Text,
        detail: &Text,
    ) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        for known in ["started", "share", "completed"] {
            if status.is(known) {
                return say!(all, py, &format!("attempt_{known}"), name = name);
            }
        }
        if status.is("waiting") {
            let machine = self.machine(py, &text(r, "machine")?)?;
            return say!(all, py, "attempt_waits", name = name, machine = machine);
        }
        if status.is("failed") {
            let known = if detail.is("") {
                "attempt_failed"
            } else {
                "attempt_failed_why"
            };
            return say!(all, py, known, name = name, detail = detail);
        }
        if status.is("merged") {
            let values = dict!(py, {"name" => name});
            return all.count(
                &length(r, "files")?,
                "attempt_merged_one",
                "attempt_merged",
                Some(&values),
            );
        }
        Ok(empty(py))
    }

    // Returns: Haskap's control of a running entry (an adapter_control record) in words.
    fn control<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let c = raw(r, "control")?;
        let is = |known: &str| is_text(&c, known);
        let url = cut(text(r, "url")?, 300);
        let why = text(r, "reason")?;
        let reasoned = some(r, "reason")?.is_some();
        let action = |other: &str| -> PyResult<Any<'py>> {
            let act = named(r, "action")?;
            let known = ["login", "payment", "purchase"].iter().find(|k| act.is(k));
            let name = known.map_or(other.to_string(), |k| format!("action_{k}"));
            all.say(py, &name, None)
        };
        if is("browser_approval") {
            return say!(
                all,
                py,
                "browser_stopped",
                action = action("an_action")?,
                url = url
            );
        }
        let in_words = [
            "presigned_left",
            "wire_withheld",
            "model_cache",
            "links_not_sent",
        ];
        if in_words.iter().any(|known| is(known)) && reasoned {
            // (A presigned URL it wrote on a machine, not signed again here, a password the key gate did not
            // give a server, its model cache: what was checked, deleted and recorded, or what its project's links lead to that
            // no machine gets. Already in words.)
            return Ok(cut(why, 800).into_pyobject(py)?.into_any());
        }
        if is("pause") && reasoned {
            // Held for a reason of its own (a question waiting for your answer).
            return say!(all, py, "held_why", reason = cut(why, 300));
        }
        for known in ["plan_place", "plan_place_taken"] {
            if is(known) {
                return say!(
                    all,
                    py,
                    known,
                    entry = raw(r, "entry_id")?,
                    plan = cut(why, 100)
                );
            }
        }
        if is("browser_answer") {
            let name = if self::is(r, "decision", "approve")? {
                "you_approved"
            } else {
                "you_declined"
            };
            return say!(all, py, name, action = action("the_action")?, url = url);
        }
        if is("pause") || is("resume") {
            return all.say(py, if is("pause") { "held" } else { "let_go" }, None);
        }
        let known = [
            "stop",
            "gate_refused",
            "browser_limit",
            "hosts_reached",
            "hosts_allowed",
            "web_reached",
            "web_limit",
        ];
        let what = string(&c)?;
        let what = match known.iter().find(|k| what.is(k)) {
            Some(known) => all.say(py, &format!("control_{known}"), None)?,
            None => say!(all, py, "control", control = &c)?,
        };
        if why.is("") {
            return say!(all, py, "did", what = what);
        }
        say!(all, py, "did_why", what = what, why = why)
    }

    // Returns: Record ``r`` of a run in the person's words, or "" for one not shown (see event_words).
    pub fn words<'py>(&self, r: &Dict<'py>, calls_model: bool) -> PyResult<Any<'py>> {
        let (py, all) = (r.py(), self.all());
        let event = raw(r, "event")?;
        let Some(event) = event.cast::<PyString>().ok().and_then(|e| e.to_str().ok()) else {
            return Ok(empty(py));
        };
        let node = text(r, "node")?;
        match event {
            "run_start" => all.say(py, "set_up", None),
            "host_started" => {
                let again = some(r, "resumed")?.is_some();
                all.say(py, if again { "resumed" } else { "started" }, None)
            }
            "adapter_started" => self.started(r, calls_model),
            "adapter_control" => self.control(r),
            "adapter_question" => self.question(r),
            "adapter_finished" => self.finished(r),
            "adapter_grant_revoked" => self.grant(r),
            "host_step" => self.ended(r, &node),
            "host_route" => self.route(r),
            "host_race" => {
                // (With neither done, the step's own ending says so.)
                if some(r, "winner")?.is_none() {
                    return Ok(empty(py));
                }
                let mut out = Text::default();
                for one in items(r, "say")? {
                    let said: Text = all.saying(&one)?.extract()?;
                    if !said.is("") && !out.is("") {
                        out.push(" ");
                    }
                    out.push(said);
                }
                Ok(cut(out, 900).into_pyobject(py)?.into_any())
            }
            "host_step_moved" => self.moved(r),
            "host_answer_read" => {
                if some(r, "model")?.is_none() {
                    return Ok(empty(py));
                }
                let refusals = py.import("harness.host.refusals")?;
                let model = refusals.call_method1("model_name", (named(r, "model")?,))?;
                say!(all, py, "answer_read", model = model)
            }
            "host_paused" => self.paused(r, &node),
            "host_went_back" => say!(all, py, "went_back", step = self.step(py, &node)?),
            "host_ended" => {
                let kind = named(r, "kind")?;
                let ending = self.ending(py, &kind)?;
                let ending = if ending.is_truthy()? {
                    ending
                } else {
                    kind.into_pyobject(py)?.into_any()
                };
                say!(
                    all,
                    py,
                    "ended_as",
                    ending = ending,
                    detail = cut(text(r, "detail")?, 600)
                )
            }
            "approval_mode_applied" => say!(
                all,
                py,
                "approval_mode",
                decision = self.code(r, "decision")?,
                reason = cut(text(r, "reason")?, 400)
            ),
            "host_applied" => say!(
                all,
                py,
                "applied",
                branch = raw(r, "branch")?,
                repo = raw(r, "repo")?
            ),
            "host_published" => self.published(r),
            // (A general check's result is in the page's checks section, not a line here.)
            _ => Ok(empty(py)),
        }
    }

    // Returns: That a step its model did not do was given to another, or that the person is asked about it.
    fn moved<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        let said = match at(r, "say")? {
            Some(s) if s.is_instance_of::<PyDict>() => self.all().saying(&s)?.extract::<Text>()?,
            _ => Text::default(),
        };
        let said = if said.is("") { text(r, "words")? } else { said };
        Ok(cut(said, 900).into_pyobject(r.py())?.into_any())
    }

    // Returns: A scanner finding of a check step in words: "<level> <rule> at <where>: <message>".
    fn finding<'py>(&self, i: &Dict<'py>) -> PyResult<Text> {
        let (py, all) = (i.py(), self.all());
        let mut out = named(i, "level")?;
        out.push(" ");
        out.push(match some(i, "rule")? {
            Some(rule) => string(&rule)?,
            None => all.say(py, "no_rule", None)?.extract()?,
        });
        if some(i, "where")?.is_some() {
            out =
                say!(all, py, "finding_at", finding = out, where = raw(i, "where")?)?.extract()?;
        }
        if some(i, "message")?.is_some() {
            let message = cut(named(i, "message")?, 200);
            out = say!(all, py, "finding_says", finding = out, message = message)?.extract()?;
        }
        Ok(out)
    }

    // Returns: One of Haskap's general checks of a result, for the run page (see result_check_view).
    pub fn check<'py>(&self, r: &Dict<'py>) -> PyResult<Dict<'py>> {
        let (py, all) = (r.py(), self.all());
        let (check, status) = (text(r, "check")?, text(r, "status")?);
        let found = dicts(r, "items")?;
        let mut lines: Vec<Text> = Vec::new();
        for i in &found {
            if check.is("review") {
                if let Some(finding) = some(i, "finding")? {
                    lines.push(string(&finding)?);
                }
            } else if check.is("quotes") {
                let quote = cut(named(i, "quote")?, 160);
                let line = say!(
                    all,
                    py,
                    "quote",
                    quote = quote,
                    source = raw(i, "source")?,
                    why = raw(i, "why")?
                )?;
                lines.push(line.extract()?);
            } else if check.is("findings") {
                lines.push(self.finding(i)?);
            }
        }
        let known = |code: &Text, all_known: &[&str], kind: &str| -> PyResult<Any<'py>> {
            match all_known.iter().find(|k| code.is(k)) {
                Some(name) => all.say(py, &format!("{kind}_{name}"), None),
                None => Ok(code.into_pyobject(py)?.into_any()),
            }
        };
        let shown = PyList::empty(py);
        for line in lines.iter().take(CHECK_ITEMS) {
            shown.append(cut(line.clone(), 400))?;
        }
        Ok(dict!(py, {
            "node" => text(r, "node")?,
            "check" => &check,
            "label" => known(&check, &["review", "quotes", "findings", "measure"], "check")?,
            "status" => &status,
            "status_words" => known(&status, &["passed", "failed", "blocked", "not_reviewed"], "check_is")?,
            "detail" => cut(self.detail(r)?, 1200),
            "model" => text(r, "model")?,
            "items" => shown,
            "more" => lines.len().saturating_sub(CHECK_ITEMS),
        }))
    }
}

#[pymethods]
impl Events {
    #[new]
    fn new(said: Py<Sentences>) -> Self {
        Events { said }
    }

    #[pyo3(name = "event_words", signature = (r, calls_model=true))]
    fn event_words<'py>(&self, r: &Dict<'py>, calls_model: bool) -> PyResult<Any<'py>> {
        self.words(r, calls_model)
    }

    fn grant_words<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        self.grant(r)
    }

    fn result_check_view<'py>(&self, r: &Dict<'py>) -> PyResult<Dict<'py>> {
        self.check(r)
    }

    fn end_words<'py>(&self, py: Python<'py>, kind: Text) -> PyResult<Any<'py>> {
        self.ending(py, &kind)
    }
}
