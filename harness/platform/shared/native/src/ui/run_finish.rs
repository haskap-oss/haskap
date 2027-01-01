// harness/platform/shared/native/src/ui/run_finish.rs
// Purpose: What a run's page says of how it ends, from its record: the person's last decision, what Haskap's checks and
//   its reviewer found, why it failed, and each step sent back and put right. A page asks while a run is watched, so
//   the record's rows are those ui/run_steps.rs keeps: a look reads what was added. The sentences are
//   harness/ui/run_finish.py's (FINISH_WORDS).
// Used by: harness/ui/run_finish.py.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyTuple};

use super::data::{
    Any, Dict, dict, dicts, is, is_text, items, named, raw, rstrip, same, some, string, text,
};
use super::run_steps::run_rows;
use super::words::{Sentences, say};
use crate::chars;
use crate::py::{Text, joined};

// The steps of a workflow that do its work.
const WORKING: [&str; 3] = ["entry", "agent", "extracted"];
// The gate's checks a person does not know by name: said after the others, or only counted.
const QUIET: [&str; 10] = [
    "efficacy",
    "fail to pass",
    "denylist paths",
    "protected files",
    "max diff files",
    "max diff lines",
    "verdict freshness",
    "reviewer coverage",
    "test change analysis",
    "dependency scan",
];
// What the record says of an approval that could not be applied, before the reason.
const NOT_APPLIED: &str = ", but the change was not applied: ";
// The most characters of a failed step's own words, and how many checks' that did not pass, a fix is looked for in.
const DETAIL: usize = 2000;
const CHECKS: usize = 6;

// Returns: The first line of ``of`` that is not empty, cut to ``n`` characters.
fn first(of: &Text, n: usize) -> Text {
    let mut lines = chars::lines(of.as_ref()).map(|l| Text::part(l).trimmed());
    let line = lines.find(|l| !l.is_empty()).unwrap_or_default();
    if chars::len(line.as_ref()) <= n {
        return line;
    }
    joined(&[&chars::cut(line.as_ref(), n - 1), &"…"])
}

// Returns: Whether ``d.get(key)`` is one of ``wanted``.
fn is_any(d: &Dict<'_>, key: &str, wanted: &[&str]) -> PyResult<bool> {
    let value = d.get_item(key)?;
    Ok(value.is_some_and(|v| wanted.iter().any(|w| is_text(&v, w))))
}

// Returns: ``d.get(key)`` when it is a dict.
fn held<'py>(d: &Dict<'py>, key: &str) -> PyResult<Option<Dict<'py>>> {
    Ok(d.get_item(key)?.and_then(|v| v.cast_into().ok()))
}

// Returns: The name of ``model`` without its connection.
fn model_name(model: &Text) -> Text {
    let raw: &[u8] = model.as_ref();
    let at = raw.iter().rposition(|b| *b == b'/');
    Text::part(&raw[at.map_or(0, |i| i + 1)..])
}

// Adds ``one`` to ``all`` unless it is there.
fn once(all: &mut Vec<Text>, one: Text) {
    if !all.contains(&one) {
        all.push(one);
    }
}

// Returns: What ``reason`` says after a step it names first ("step build failed: X" says X).
fn after_step(reason: &Text) -> Text {
    let of = || {
        let rest = reason.as_ref().strip_prefix(b"step ")?;
        let end = rest.iter().position(|b| *b == b' ').filter(|n| *n > 0)?;
        let (name, rest) = (Text::part(&rest[..end]), &rest[end + 1..]);
        let one_word = !name.seen().contains(crate::py::is_space);
        let how = ["failed: ", "stopped: ", "blocked: "];
        let said = how.iter().find_map(|h| rest.strip_prefix(h.as_bytes()))?;
        one_word.then(|| Text::part(said))
    };
    of().unwrap_or_else(|| reason.clone())
}

type Rows<'py> = Vec<Dict<'py>>;

// What says how a run ended.
#[pyclass(frozen)]
pub struct Finish {
    said: Py<Sentences>,
    cap: u64,
}

impl Finish {
    fn say(&self, py: Python<'_>, name: &str) -> PyResult<Text> {
        self.said.get().say(py, name, None)?.extract()
    }

    // Returns: "a", "a and b", "a, b and c".
    fn and(&self, py: Python<'_>, all: &[Text]) -> PyResult<Text> {
        let all: Vec<&Text> = all.iter().filter(|t| !t.is_empty()).collect();
        let Some((last, rest)) = all.split_last() else {
            return Ok(Text::default());
        };
        let Some((start, rest)) = rest.split_first() else {
            return Ok((*last).clone());
        };
        let mut items = (*start).clone();
        for one in rest {
            items.push(", ");
            items.push(one);
        }
        say!(self.said.get(), py, "and", items = items, last = last)?.extract()
    }

    // Returns: The name of node ``nid`` of the run's flow, else its id.
    fn step_name(&self, v: &Dict<'_>, nid: &Text) -> PyResult<Text> {
        let py = v.py();
        for s in dicts(v, "flow")? {
            if !same(&raw(&s, "id")?, nid) {
                continue;
            }
            if is(&s, "type", "person")? {
                return self.say(py, "your_decision");
            }
            for key in ["entry", "label"] {
                if let Some(name) = some(&s, key)? {
                    return string(&name);
                }
            }
            return Ok(nid.clone());
        }
        if nid.is("check") {
            return self.say(py, "haskaps_checks");
        }
        Ok(nid.clone())
    }

    // Returns: What a check is called in a sentence ("required_check:tests" -> "tests").
    fn check_name(&self, py: Python<'_>, check: &Text) -> PyResult<Text> {
        let mut name: Vec<u8> = check.without("required_check:").as_ref().to_vec();
        name.iter_mut()
            .filter(|b| **b == b'_')
            .for_each(|b| *b = b' ');
        let name = Text::part(&name).trimmed();
        for (known, said) in [
            ("build", "the_build"),
            ("tests", "tests"),
            ("lint", "the_lint"),
        ] {
            if name.is(known) {
                return self.say(py, said);
            }
        }
        Ok(name)
    }

    // Returns: The person's last decision in ``rows``.
    fn decision<'a, 'py>(&self, rows: &'a Rows<'py>) -> PyResult<Option<&'a Dict<'py>>> {
        for r in rows.iter().rev() {
            if is(r, "event", "host_step")? && is(r, "node_type", "person")? {
                return Ok(Some(r));
            }
        }
        Ok(None)
    }

    fn decided(&self, rows: &Rows<'_>) -> PyResult<Text> {
        let out = self.decision(rows)?.map(|r| text(r, "outcome"));
        let out = out.transpose()?.unwrap_or_default();
        Ok(if out.is("accept") {
            "approve".into()
        } else {
            out
        })
    }

    // Returns: What the reviewer said in check ``r``, and whether that is bad; None for a check that did not end.
    fn review(&self, r: &Dict<'_>) -> PyResult<Option<(Text, bool)>> {
        let (py, all) = (r.py(), self.said.get());
        let who = model_name(&text(r, "model")?);
        let mut found = Vec::new();
        for i in dicts(r, "items")? {
            if let Some(f) = some(&i, "finding")? {
                found.push(string(&f)?);
            }
        }
        let reviewer: Text = if who.is_empty() {
            self.say(py, "the_reviewer")?
        } else {
            say!(all, py, "reviewer", model = who)?.extract()?
        };
        let status = text(r, "status")?;
        Ok(Some(if status.is("passed") {
            let Some(one) = found.first() else {
                let said = say!(all, py, "passed_it", reviewer = reviewer)?;
                return Ok(Some((said.extract()?, false)));
            };
            let one = first(one, if found.len() == 1 { 200 } else { 160 });
            let bad = one.contains("did not pass");
            // (A suggestion's own closing full stop is the sentence's.)
            let raw: &[u8] = one.as_ref();
            let suggestion = Text::part(raw.strip_suffix(b".").unwrap_or(raw));
            let said = if found.len() == 1 {
                say!(
                    all,
                    py,
                    "one_suggestion",
                    reviewer = reviewer,
                    suggestion = suggestion
                )
            } else {
                say!(
                    all,
                    py,
                    "suggestions",
                    reviewer = reviewer,
                    n = found.len(),
                    suggestion = suggestion
                )
            };
            (said?.extract()?, bad)
        } else if status.is("failed") || status.is("blocked") {
            let said = match found.first() {
                Some(f) => {
                    let finding = first(f, 200);
                    say!(
                        all,
                        py,
                        "not_passed_why",
                        reviewer = reviewer,
                        finding = finding
                    )?
                }
                None => say!(all, py, "not_passed", reviewer = reviewer)?,
            };
            (said.extract()?, true)
        } else if status.is("not_reviewed") {
            (self.say(py, "no_other_family")?, false)
        } else {
            return Ok(None);
        }))
    }

    // Returns: What the reviewers of a checked change's ``record`` said, "" for none.
    fn reviews(&self, record: &Dict<'_>) -> PyResult<Text> {
        let (py, all) = (record.py(), self.said.get());
        let Some(reviews) = held(record, "reviews")? else {
            return Ok(Text::default());
        };
        let mut said = Vec::new();
        for (role, r) in reviews.iter() {
            if let Ok(r) = r.cast::<PyDict>() {
                let role = string(&role)?;
                let mut named = role.as_ref().to_vec();
                named
                    .iter_mut()
                    .filter(|b| **b == b'_')
                    .for_each(|b| *b = b' ');
                let passed = is(r, "verdict", "pass")?;
                said.push((Text::part(&named), passed, text(r, "model")?));
            }
        }
        let Some((_, _, model)) = said.first() else {
            return Ok(Text::default());
        };
        if said.iter().all(|s| s.1) {
            return if said.len() > 1 {
                self.say(py, "reviewers_passed")
            } else {
                say!(all, py, "reviewer_passed", model = model_name(model))?.extract()
            };
        }
        let each = said.iter().map(|(role, passed, _)| {
            let how = if *passed {
                "role_passed"
            } else {
                "role_blocked"
            };
            say!(all, py, how, role = role)?.extract()
        });
        let each: Vec<Text> = each.collect::<PyResult<_>>()?;
        Ok(joined(&[&self.and(py, &each)?.first_letter(true), &"."]))
    }

    // Adds to ``ok`` or ``bad`` what each finding of a checked change's ``record`` is called.
    fn findings(&self, record: &Dict<'_>, ok: &mut Vec<Text>, bad: &mut Vec<Text>) -> PyResult<()> {
        let py = record.py();
        for f in dicts(record, "findings")? {
            if is_any(&f, "check", &["human_approval", "reviewer_consensus"])? {
                continue;
            }
            // (Each suite by name, when more than the project's own ran.)
            let suites = if is(&f, "check", "required_check:tests")? {
                items(record, "suites")?
            } else {
                Vec::new()
            };
            for s in &suites {
                let s = s.cast::<PyDict>()?;
                let well = some(s, "passed")?.is_some() && some(s, "collected_nothing")?.is_none();
                let name = crate::data::call(py, "harness.host.needs_you", "suite_name", (s,))?;
                once(if well { ok } else { bad }, name.extract()?);
            }
            if suites.is_empty() {
                let name = self.check_name(py, &named(&f, "check")?)?;
                once(
                    if some(&f, "passed")?.is_some() {
                        ok
                    } else {
                        bad
                    },
                    name,
                );
            }
        }
        Ok(())
    }

    // Returns: One sentence of the checks that passed (``ok``) and did not (``bad``).
    fn checks(&self, py: Python<'_>, mut ok: Vec<Text>, bad: &[Text]) -> PyResult<Text> {
        let all = self.said.get();
        // The checks a person knows by name first (the tests, the build, a check step's entry), the gate's own
        // bookkeeping last; past three, the rest are counted.
        ok.sort_by_key(|name| QUIET.iter().any(|q| name.is(q)));
        if ok.len() > 3 {
            let others = say!(all, py, "other_checks", n = ok.len() - 2)?.extract()?;
            ok.truncate(2);
            ok.push(others);
        }
        let mut out = Text::default();
        for (how, these) in [("checks_passed", ok.as_slice()), ("checks_not_passed", bad)] {
            if these.is_empty() {
                continue;
            }
            if !out.is_empty() {
                out.push(" ");
            }
            let checks = self.and(py, these)?.first_letter(true);
            out.push(say!(all, py, how, checks = checks)?.extract::<Text>()?);
        }
        Ok(out)
    }
}

#[pymethods]
impl Finish {
    #[new]
    fn new(said: Py<Sentences>, cap: u64) -> Self {
        Finish { said, cap }
    }

    // Returns: The person's last decision on the run (approve | revise | reject), or "".
    fn last_decision(&self, py: Python<'_>, folder: PathBuf) -> PyResult<Text> {
        self.decided(&run_rows(py, &folder, self.cap)?)
    }

    // Returns: Why an approval could not be applied, "" when the last decision was no approval that failed so.
    fn not_applied(&self, py: Python<'_>, folder: PathBuf) -> PyResult<Text> {
        let rows = run_rows(py, &folder, self.cap)?;
        let detail = self.decision(&rows)?.map(|r| text(r, "detail"));
        let detail = detail.transpose()?.unwrap_or_default();
        let raw: &[u8] = detail.as_ref();
        let mark = NOT_APPLIED.as_bytes();
        let at = raw.windows(mark.len()).position(|w| w == mark);
        Ok(at.map_or_else(Text::default, |at| {
            Text::part(&raw[at + mark.len()..]).trimmed()
        }))
    }

    // Returns: {"checks" (one sentence), "review" (one sentence, or ""), "all_passed"} of run ``folder`` (view ``v``),
    //   whose latest checked change's record is ``record``.
    fn checked<'py>(
        &self,
        folder: PathBuf,
        v: &Dict<'py>,
        record: &Dict<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = v.py();
        let (mut ok, mut bad) = (Vec::new(), Vec::new());
        self.findings(record, &mut ok, &mut bad)?;
        let rows = run_rows(py, &folder, self.cap)?;
        let latest = PyDict::new(py);
        for r in &rows {
            if is(r, "event", "host_result_check")? {
                latest.set_item(PyTuple::new(py, [raw(r, "node")?, raw(r, "check")?])?, r)?;
            }
        }
        let (mut review, mut review_bad) = (Text::default(), false);
        for r in latest.values() {
            let r = r.cast_into::<PyDict>()?;
            let check = text(&r, "check")?;
            if check.is("review") {
                if let Some(said) = self.review(&r)? {
                    (review, review_bad) = said;
                }
                continue;
            }
            let name = if check.is("findings") {
                self.step_name(v, &text(&r, "node")?)?
            } else if check.is("quotes") {
                self.say(py, "the_quotations")?
            } else if check.is("measure") {
                self.say(py, "the_measurement")?
            } else {
                check
            };
            let passed = is(&r, "status", "passed")?;
            once(if passed { &mut ok } else { &mut bad }, name);
        }
        if review.is_empty() {
            review = self.reviews(record)?;
        }
        let all_passed = bad.is_empty() && !review_bad;
        let mut checks = self.checks(py, ok, &bad)?;
        if checks.is_empty() {
            for r in &rows {
                if is(r, "event", "host_step")?
                    && is(r, "node_type", "check")?
                    && is(r, "outcome", "passed")?
                {
                    checks = self.say(py, "haskaps_checks_passed")?;
                    break;
                }
            }
        }
        Ok(dict!(py, {"checks" => checks, "review" => review, "all_passed" => all_passed}))
    }

    // Returns: Why a run that ended without finishing (view ``v``, workflow ``wf``) stopped: {"step", "node", "reason",
    //   "title", "detail", "model", "moved" (harness.record.events.HostStep moved_from)} (run_finish.failure_of), None
    //   for one the person turned down. ``english``: that is the language in force.
    fn failure<'py>(
        &self,
        folder: PathBuf,
        v: &Dict<'py>,
        wf: &Any<'py>,
        english: bool,
    ) -> PyResult<Option<Dict<'py>>> {
        let (py, all) = (v.py(), self.said.get());
        let rows = run_rows(py, &folder, self.cap)?;
        if self.decided(&rows)?.is("reject") {
            return Ok(None);
        }
        // (One of two attempts at a step that did not finish is no failure of the run: its step's is.)
        let tries = crate::data::call(py, "harness.host.workflow", "attempts", (wf,))?;
        let mut steps = Vec::new();
        for r in &rows {
            if is(r, "event", "host_step")?
                && (is_any(r, "node_type", &WORKING)? || is(r, "node_type", "check")?)
                && !tries.contains(raw(r, "node")?)?
            {
                steps.push(r);
            }
        }
        let none = PyDict::new(py);
        let mut bad = &none;
        for r in steps.iter().rev() {
            if is_any(r, "outcome", &["failed", "stopped", "blocked"])? {
                bad = r;
                break;
            }
        }
        let card = crate::data::dict_at(v, "needs_you")?;
        let mut why = None;
        for w in items(&card, "why")? {
            if w.is_truthy()? {
                why = Some(string(&w)?);
                break;
            }
        }
        let node = text(bad, "node")?;
        let name = if node.is_empty() {
            Text::default()
        } else {
            self.step_name(v, &node)?
        };
        let mut detail = text(bad, "detail")?;
        if detail.is_empty() {
            detail = text(v, "detail")?;
        }
        // (The title names the step already.)
        let mut reason = after_step(why.as_ref().unwrap_or(&first(&detail, 300)));
        if why.is_some() && !english {
            // The same reason in the language in force (harness.host.needs_you.reasons says the last step that failed
            // or stopped so): its detail.
            let mut last = &none;
            for r in steps.iter().rev() {
                if is_any(r, "node_type", &WORKING)? {
                    last = r;
                    break;
                }
            }
            let said = first(&text(last, "detail")?, 200);
            for how in ["step_failed", "step_stopped"] {
                let one = say!(all, py, how, node = raw(last, "node")?, detail = &said)?;
                if same(&one, &reason) {
                    reason = said;
                    break;
                }
            }
        }
        let title: Text = if name.is_empty() {
            self.say(py, "stopped_before")?
        } else if name == self.say(py, "haskaps_checks")? {
            self.say(py, "haskaps_checks_not_passed")?
        } else {
            let step = name.first_letter(true);
            say!(all, py, "failed", step = step)?.extract()?
        };
        // Haskap's checks: each check that did not pass, in its own words (which check, and why).
        let mut checks: Vec<Text> = Vec::new();
        for r in &rows {
            if is(r, "event", "host_result_check")?
                && is_any(r, "status", &["failed", "blocked", "not_reviewed"])?
                && let Some(own) = some(r, "detail")?
            {
                let or = |of: Text, other: &str| if of.is_empty() { other.into() } else { of };
                let check = or(text(r, "check")?, "check");
                let at = or(text(r, "node")?, "its step");
                checks.push(joined(&[&check, &" at ", &at, &": ", &string(&own)?]));
            }
        }
        for own in checks.iter().skip(checks.len().saturating_sub(CHECKS)) {
            if !detail.is_empty() {
                detail.push("\n");
            }
            detail.push(own);
        }
        detail = Text::part(chars::end(detail.as_ref(), DETAIL));
        if !reason.is_empty() {
            reason = joined(&[&rstrip(&reason, b".").first_letter(true), &"."]);
        }
        // The model that step was on, else the run's.
        let mut model = Text::default();
        for s in dicts(v, "flow")? {
            if !node.is_empty() && same(&raw(&s, "id")?, &node) {
                for key in ["model_now", "model"] {
                    if model.is_empty() {
                        model = text(&s, key)?;
                    }
                }
                break;
            }
        }
        if model.is_empty() {
            model = text(v, "model")?;
        }
        Ok(Some(
            dict!(py, {"step" => name, "node" => node, "reason" => reason,
            "title" => title, "detail" => detail, "model" => model,
            "moved" => text(bad, "moved_from")?}),
        ))
    }

    // Returns: The quiet notes of a step sent back and fixed (run_finish.retries_of), by the edges of workflow ``wf``.
    fn retries<'py>(
        &self,
        folder: PathBuf,
        v: &Dict<'py>,
        wf: &Dict<'py>,
    ) -> PyResult<Bound<'py, PyList>> {
        let (py, all) = (v.py(), self.said.get());
        let out = PyList::empty(py);
        let mut seen: HashSet<Text> = HashSet::new();
        let mut sent: HashMap<Text, usize> = HashMap::new();
        let mut waiting: HashMap<Text, Text> = HashMap::new();
        for r in run_rows(py, &folder, self.cap)? {
            if !is(&r, "event", "host_step")? {
                continue;
            }
            let (node, next) = (text(&r, "node")?, text(&r, "next")?);
            let person = is(&r, "node_type", "person")?;
            if !person
                && !next.is_empty()
                && seen.contains(&next)
                && is_any(&r, "outcome", &["revise", "failed", "blocked"])?
            {
                let n = sent.entry(next.clone()).or_default();
                *n += 1;
                let mut most = None;
                for e in dicts(wf, "edges")? {
                    let max = raw(&e, "max")?;
                    if max.is_instance_of::<PyInt>()
                        && named(&e, "from")? == node
                        && named(&e, "to")? == next
                    {
                        most = Some(crate::data::int(&max, 0)?)
                            .filter(|m| m.is_truthy().unwrap_or(false));
                        break;
                    }
                }
                let mut what = rstrip(&first(&text(&r, "detail")?, 160), b".");
                if what.is_empty() {
                    let step = self.step_name(v, &node)?;
                    what = say!(all, py, "sent_it_back", step = step)?.extract()?;
                }
                let step = self.step_name(v, &next)?;
                let said = match most {
                    Some(most) => say!(
                        all,
                        py,
                        "sent_back_try",
                        what = what,
                        step = step,
                        n = *n,
                        most = most
                    ),
                    None => say!(all, py, "sent_back", what = what, step = step),
                }?;
                out.append(dict!(py, {"at" => text(&r, "ts")?, "tone" => "bad", "text" => said}))?;
                waiting.insert(node.clone(), next);
            } else if is_any(&r, "outcome", &["accept", "passed", "completed"])?
                && let Some(fixed) = waiting.remove(&node)
            {
                let step = self.step_name(v, &fixed)?;
                let said = say!(all, py, "fixed_it", step = step)?;
                out.append(dict!(py, {"at" => text(&r, "ts")?, "tone" => "", "text" => said}))?;
            }
            seen.insert(node);
        }
        Ok(out)
    }
}

// What harness/ui/run_finish.py calls.
#[pymodule(name = "run_finish")]
pub mod part {
    #[pymodule_export]
    use super::Finish;
}
