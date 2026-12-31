// harness/platform/shared/native/src/github/publishing.rs
// Purpose: What a pull request's checks, reviews and settings on GitHub come to: whether each thing a merge needs
//   holds, does not, or is not known (never taken for "holds").
// Used by: harness/github/publishing.py.

use std::collections::{BTreeSet, HashMap};

use pyo3::prelude::*;
use serde_json::{Value, json};

use super::at;
use super::feedback::{FAILED, FINE};
use crate::py;

// Returns: The rows of list ``value``.
fn rows(value: &Value) -> &[Value] {
    value.as_array().map(Vec::as_slice).unwrap_or_default()
}

// Returns: What the check ``runs`` and ``statuses`` of a commit come to, ``required`` being the names of those a
//   merge needs (null: GitHub did not show them).
fn checks_of(runs: &Value, statuses: &Value, required: &Value) -> PyResult<Value> {
    let needed: BTreeSet<&str> = rows(required).iter().filter_map(Value::as_str).collect();
    let is_needed = |name: &Value| name.as_str().is_some_and(|n| needed.contains(n));
    let (mut done, mut told, mut seen) = (vec![], vec![], BTreeSet::new());
    let (mut pending, mut failed) = (false, false);
    for run in rows(runs) {
        let [name, status, ended] =
            ["name", "status", "conclusion"].map(|key| py::text(run.get(key)));
        let (name, status, ended) = (name?, status?, ended?);
        let over = status == "completed";
        pending |= !over;
        failed |= over && !FINE.contains(&ended.as_str());
        done.push(json!({"name": name, "status": status, "conclusion": ended,
                         "required": is_needed(at(run, "name"))}));
        seen.insert(name);
    }
    for one in rows(statuses) {
        let (name, state) = (py::text(one.get("context"))?, py::text(one.get("state"))?);
        pending |= state == "pending";
        failed |= FAILED.contains(&state.as_str());
        told.push(json!({"context": name, "state": state,
                         "required": is_needed(at(one, "context"))}));
        seen.insert(name);
    }
    let missing: Vec<&str> = needed
        .iter()
        .copied()
        .filter(|name| !seen.contains(*name))
        .collect();
    let state = if failed {
        "failure"
    } else if pending || !missing.is_empty() {
        "pending"
    } else if done.is_empty() && told.is_empty() {
        "none"
    } else {
        "success"
    };
    let required = if required.is_null() {
        Value::Null
    } else {
        json!(needed)
    };
    Ok(
        json!({"state": state, "runs": done, "statuses": told, "missing_required": missing,
             "required": required}),
    )
}

// Returns: What ``reviews`` (oldest first) come to by each reviewer's latest decision, ``required`` being how many
//   approvals a merge needs (None: GitHub did not show the rule).
fn reviews_of(reviews: &Value, required: Option<i64>) -> PyResult<Value> {
    let mut latest = HashMap::new();
    for review in rows(reviews) {
        if let Some(state @ ("APPROVED" | "CHANGES_REQUESTED" | "DISMISSED")) =
            at(review, "state").as_str()
        {
            latest.insert(py::text(at(review, "user").get("login"))?, state);
        }
    }
    let count = |state: &str| latest.values().filter(|s| **s == state).count() as i64;
    let (approved, changes) = (count("APPROVED"), count("CHANGES_REQUESTED"));
    let state = match required {
        _ if changes > 0 => "changes_requested",
        None if approved > 0 => "approved",
        None => "unknown",
        Some(needed) if approved < needed => "review_required",
        Some(_) if approved > 0 => "approved",
        Some(_) => "none",
    };
    Ok(
        json!({"state": state, "required": required, "approved": approved,
              "changes_requested": changes}),
    )
}

// The things a merge needs, as they are listed.
#[derive(Default)]
struct Needs(Vec<Value>);

impl Needs {
    // Adds ``name``: whether it holds (None: not known), why, and its kind. One that is not known and that a
    //   person may acknowledge is named by what is ``unknown``.
    fn add(&mut self, name: &str, holds: Option<bool>, why: String, kind: &str, unknown: &str) {
        let open = holds.is_none() && !unknown.is_empty();
        let kind = if open { "precondition_unknown" } else { kind };
        let mut row = json!({"name": name, "ok": holds, "why": why, "kind": kind});
        if open {
            row["unknown"] = unknown.into();
        }
        self.0.push(row);
    }
}

// Returns: What merging pull request ``pr`` at the approved commit ``sha`` by ``method`` ("" while none is chosen)
//   needs, given its checks (checks_of), reviews (reviews_of) and the repository's ``methods``.
fn preconditions(
    pr: &Value,
    sha: &str,
    method: &str,
    methods: &Value,
    checks: &Value,
    reviews: &Value,
) -> PyResult<Value> {
    let mut out = Needs::default();
    let merged = py::truthy(pr.get("merged"));
    let open = at(pr, "state") == "open" && !merged;
    let state = if merged {
        "merged".into()
    } else if open {
        "open".into()
    } else {
        py::string(pr.get("state"))?
    };
    let why = format!("the pull request is {state}");
    out.add("open", Some(open), why, "pr_closed", "");

    let head = py::text(at(pr, "head").get("sha"))?;
    let (here, wanted) = (py::cut(&head, 12), py::cut(sha, 12));
    let why = if head == sha {
        format!("its head is the approved commit {wanted}")
    } else {
        format!("its head is {here}, not the approved {wanted}")
    };
    out.add("head", Some(head == sha), why, "head_moved", "");

    let draft = py::truthy(pr.get("draft"));
    let why = if draft {
        "it is a draft: mark it ready for review first (Mark ready for review on the Approve tab, or on GitHub)"
    } else {
        "ready for review"
    };
    out.add("ready", Some(!draft), why.into(), "pr_draft", "");

    let said = match py::text(pr.get("mergeable_state"))? {
        none if none.is_empty() => "unknown".into(),
        said => said,
    };
    let clear = at(pr, "mergeable").as_bool();
    let (why, kind) = match clear {
        Some(true) => ("no conflicts with the base".into(), "mergeable_unknown"),
        Some(false) => (
            format!("GitHub reports conflicts with the base ({said})"),
            "not_mergeable",
        ),
        None => (
            "GitHub is still working out whether it can be merged".into(),
            "mergeable_unknown",
        ),
    };
    out.add("conflicts", clear, why, kind, "");

    // Passing checks say nothing when which checks are required cannot be read.
    let known = !at(checks, "required").is_null();
    let (passed, mut why) = match at(checks, "state").as_str() {
        Some("success") => (known.then_some(true), "every check passed".to_string()),
        Some("none") => (known.then_some(true), "no checks reported".into()),
        Some("failure") => (Some(false), "a check failed".into()),
        Some("pending") => {
            let missing = rows(at(checks, "missing_required"));
            let missing: Vec<&str> = missing.iter().filter_map(Value::as_str).collect();
            let more = if missing.is_empty() {
                String::new()
            } else {
                format!(" (no result yet: {})", missing.join(", "))
            };
            (Some(false), format!("checks are not complete{more}"))
        }
        _ => (None, "the checks are unknown".into()),
    };
    if !known {
        why += "; which checks are required is unknown";
    }
    out.add(
        "checks",
        passed,
        why,
        "checks_incomplete",
        "required_checks",
    );

    let (given, why) = match at(reviews, "state").as_str() {
        Some("approved") => (Some(true), "the required reviews are given".to_string()),
        Some("none") => (Some(true), "no review is required".into()),
        Some("changes_requested") => (Some(false), "a reviewer requested changes".into()),
        Some("review_required") => {
            let (needed, has) = (at(reviews, "required"), reviews.get("approved"));
            let s = if needed.as_i64() == Some(1) { "" } else { "s" };
            let (needed, has) = (py::string(Some(needed))?, py::string(has)?);
            let why = format!("{needed} approving review{s} required, {has} given");
            (Some(false), why)
        }
        _ => (None, "which reviews are required is unknown".into()),
    };
    out.add(
        "reviews",
        given,
        why,
        "reviews_required",
        "required_reviews",
    );

    // A merge GitHub blocks for the checks or reviews already listed as unmet is said once, by them.
    if said != "blocked" || (passed != Some(false) && given != Some(false)) {
        let (fine, why, kind) = match said.as_str() {
            "clean" | "has_hooks" => (true, "GitHub reports it can be merged", ""),
            "unstable" => (false, "GitHub reports a failing check", "checks_incomplete"),
            "blocked" => (
                false,
                "GitHub reports the merge is blocked by a branch rule (required checks or reviews)",
                "",
            ),
            "behind" => (
                false,
                "the base requires the branch to be up to date with it",
                "base_elsewhere",
            ),
            "dirty" => (false, "GitHub reports conflicts", "not_mergeable"),
            "draft" => (false, "it is a draft", ""),
            _ => (false, "", ""),
        };
        let kind = if kind.is_empty() {
            "reviews_required"
        } else {
            kind
        };
        let (fine, why) = if why.is_empty() {
            (None, "GitHub has not said whether its rules allow it")
        } else {
            (Some(fine), why)
        };
        out.add("rules", fine, why.into(), kind, "protection");
    }
    if !method.is_empty() {
        let (allowed, why) = match at(methods, method).as_bool() {
            Some(true) => (true, format!("{method} is allowed")),
            Some(false) => (false, format!("{method} is not allowed in this repository")),
            None => (
                true,
                format!("whether {method} is allowed is unknown; GitHub decides"),
            ),
        };
        out.add("method", Some(allowed), why, "merge_method_not_allowed", "");
    }
    Ok(Value::Array(out.0))
}

#[pymodule(name = "publishing")]
pub mod part {
    use super::*;

    #[pyfunction(name = "checks_of")]
    fn checks<'py>(
        py: Python<'py>,
        runs: &Bound<'py, PyAny>,
        statuses: &Bound<'py, PyAny>,
        required: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let [runs, statuses, required] = [runs, statuses, required].map(py::value_of);
        py::object(py, &checks_of(&runs?, &statuses?, &required?)?)
    }

    #[pyfunction(name = "reviews_of")]
    fn reviews<'py>(
        py: Python<'py>,
        reviews: &Bound<'py, PyAny>,
        required: Option<i64>,
    ) -> PyResult<Bound<'py, PyAny>> {
        py::object(py, &reviews_of(&py::value_of(reviews)?, required)?)
    }

    #[pyfunction(name = "preconditions")]
    fn needs<'py>(
        py: Python<'py>,
        pr: &Bound<'py, PyAny>,
        sha: String,
        method: String,
        methods: &Bound<'py, PyAny>,
        checks: &Bound<'py, PyAny>,
        reviews: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let [pr, methods, checks, reviews] = [pr, methods, checks, reviews].map(py::value_of);
        let made = preconditions(&pr?, &sha, &method, &methods?, &checks?, &reviews?)?;
        py::object(py, &made)
    }
}
