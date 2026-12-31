// harness/platform/shared/native/src/github/feedback.rs
// Purpose: What GitHub says is wrong with a pull request (failed checks and statuses, unresolved review
//   comments, conflicts) as items, and the change request those a person chose are written into.
// Used by: harness/github/feedback.py.

use pyo3::prelude::*;
use serde_json::{Value, json};

use super::{at, objects};
use crate::{py, pyre};

// A check conclusion that is not a failure (publishing.rs agrees).
pub const FINE: [&str; 3] = ["success", "neutral", "skipped"];
// A commit status state that is a failure.
pub const FAILED: [&str; 2] = ["failure", "error"];

// The most characters one item's quoted text may take in the change request, before the whole is fitted.
const ITEM: usize = 2500;
// The most characters of an item's text the Approve tab is shown.
const SHOWN: usize = 600;
// The most characters of the person's own words added to the quoted feedback.
const NOTE: usize = 2000;
// The most comments read of a thread (GitHub's page size).
const COMMENTS: usize = 50;

// Returns: ``text`` without blanks at its ends, cut to ``most`` characters with a marker that says how many were
//   left out.
fn clip(text: &str, most: usize) -> String {
    let text = text.replace('\r', " ");
    let text = pyre::strip(&text);
    let long = pyre::len(text);
    if long <= most {
        return text.into();
    }
    let cut = most.saturating_sub(40);
    let kept = py::cut(text, cut).trim_end_matches(py::is_space);
    format!("{kept} [{} more characters on GitHub]", long - cut)
}

// Returns: ``str(value[key] or "")``.
fn word(value: &Value, key: &str) -> PyResult<String> {
    py::text(value.get(key))
}

// Returns: A check run as an item; None for one that has not failed.
fn check(run: &Value) -> PyResult<Option<Value>> {
    let conclusion = word(run, "conclusion")?;
    if word(run, "status")? != "completed" || FINE.contains(&conclusion.as_str()) {
        return Ok(None);
    }
    let (name, said) = (word(run, "name")?, at(run, "output"));
    let url = match word(run, "details_url")? {
        none if none.is_empty() => word(run, "html_url")?,
        url => url,
    };
    Ok(Some(json!({
        "id": format!("check:{name}"), "kind": "check", "name": name, "conclusion": conclusion,
        "app": word(at(run, "app"), "name")?, "url": url,
        "title": clip(&word(said, "title")?, 200),
        "summary": clip(&word(said, "summary")?, ITEM),
        "text": clip(&word(said, "text")?, ITEM),
    })))
}

// Returns: A commit status as an item; None for one that has not failed.
fn status(one: &Value) -> PyResult<Option<Value>> {
    let (name, state) = (word(one, "context")?, word(one, "state")?);
    if !FAILED.contains(&state.as_str()) {
        return Ok(None);
    }
    Ok(Some(json!({
        "id": format!("status:{name}"), "kind": "status", "name": name, "conclusion": state,
        "url": word(one, "target_url")?, "summary": clip(&word(one, "description")?, ITEM),
    })))
}

// Returns: A review thread as an item; None for a resolved one, or one without comments.
fn thread(one: &Value) -> PyResult<Option<Value>> {
    if py::truthy(one.get("isResolved")) || !py::truthy(one.get("id")) {
        return Ok(None);
    }
    let comments = objects(at(one, "comments")).take(COMMENTS);
    let comments: Vec<Value> = comments
        .map(|c| {
            let c = Value::Object(c.clone());
            Ok(json!({"author": word(at(&c, "author"), "login")?,
                      "body": clip(&word(&c, "body")?, ITEM), "url": word(&c, "url")?}))
        })
        .collect::<PyResult<_>>()?;
    let Some(first) = comments.first().cloned() else {
        return Ok(None);
    };
    let line = [at(one, "line"), at(one, "originalLine")];
    let line = line
        .into_iter()
        .find(|v| !v.is_null())
        .unwrap_or(&Value::Null);
    let whole = matches!(line, Value::Number(n) if !n.to_string().contains(['.', 'e', 'E']));
    Ok(Some(json!({
        "id": format!("thread:{}", word(one, "id")?), "kind": "thread", "path": word(one, "path")?,
        "line": if whole { line.clone() } else { Value::Null },
        "outdated": py::truthy(one.get("isOutdated")), "url": first["url"],
        "author": first["author"], "summary": clip(&word(&first, "body")?, SHOWN),
        "comments": comments,
    })))
}

// Returns: Everything that is wrong with pull request ``pr``, in this order: its failed check ``runs``, failed
//   ``statuses``, unresolved ``threads`` (none when they could not be read), its conflicts.
fn items_of(pr: &Value, runs: &Value, statuses: &Value, threads: &Value) -> PyResult<Vec<Value>> {
    let mut out = vec![];
    type One = fn(&Value) -> PyResult<Option<Value>>;
    for (all, one) in [
        (runs, check as One),
        (statuses, status as One),
        (threads, thread as One),
    ] {
        for row in objects(all) {
            out.extend(one(&Value::Object(row.clone()))?);
        }
    }
    // (While GitHub has not said whether it can be merged, there is no conflict to show.)
    if at(pr, "mergeable") == &Value::Bool(false) || word(pr, "mergeable_state")? == "dirty" {
        out.push(
            json!({"id": "conflicts", "kind": "conflicts", "base": word(at(pr, "base"), "ref")?,
                        "head": word(at(pr, "head"), "ref")?, "selectable": false}),
        );
    }
    Ok(out)
}

// Returns: Item ``item`` quoted as a block of the change request, its texts cut to ``cap`` characters together;
//   nothing for one that is not quoted (a conflict).
fn block(item: &Value, cap: usize) -> PyResult<String> {
    let by = |c: &Value| -> PyResult<String> {
        let who = word(c, "author")?;
        Ok(if who.is_empty() {
            "unknown".into()
        } else {
            who
        })
    };
    let (mut out, body, link) = match at(item, "kind").as_str().unwrap_or_default() {
        kind @ ("check" | "status") => {
            let ended = match word(item, "conclusion")? {
                none if none.is_empty() => "failure".into(),
                ended => ended,
            };
            let name = py::string(item.get("name"))?;
            let mut head = format!("Failed {kind} \"{name}\" ({ended})");
            if py::truthy(item.get("title")) {
                head += &format!(": {}", word(item, "title")?);
            }
            let said = [word(item, "summary")?, word(item, "text")?];
            let said: Vec<String> = said.into_iter().filter(|x| !x.is_empty()).collect();
            (head, said.join("\n"), "Details")
        }
        "thread" => {
            let mut place = match word(item, "path")? {
                none if none.is_empty() => "the pull request".into(),
                path => path,
            };
            if !at(item, "line").is_null() {
                place += &format!(", line {}", py::string(item.get("line"))?);
            }
            if py::truthy(item.get("outdated")) {
                place += " (on an earlier version of the file)";
            }
            let mut all = objects(at(item, "comments")).map(|c| Value::Object(c.clone()));
            let first = all.next().unwrap_or(Value::Null);
            let mut said = word(&first, "body")?;
            for c in all {
                said += &format!("\nReply by @{}: {}", by(&c)?, word(&c, "body")?);
            }
            let head = format!("Unresolved review comment on {place} by @{}:", by(&first)?);
            // (A thread's words are shown even when there are none.)
            (head + "\n" + &clip(&said, cap), String::new(), "Link")
        }
        _ => return Ok(String::new()),
    };
    if !body.is_empty() {
        out += "\n";
        out += &clip(&body, cap);
    }
    let url = word(item, "url")?;
    if !url.is_empty() {
        out += &format!("\n{link}: {url}");
    }
    Ok(out)
}

// Returns: The change request: to address each of ``items``, then each quoted, then the person's ``note``; at most
//   ``cap`` characters.
fn words(number: &str, sha: &str, items: &[Value], note: &str, cap: usize) -> PyResult<String> {
    let head = format!(
        "Address this feedback from GitHub on pull request #{number} (commit {}). Fix each failed check so it \
         passes, and change the code or the tests so that each review comment is resolved.",
        py::cut(sha, 12)
    );
    let note = clip(note, NOTE);
    let tail = match note.as_str() {
        "" => String::new(),
        note => format!("My own words:\n{note}"),
    };
    let blocks = |cap: usize| -> PyResult<Vec<String>> {
        let all = items.iter().map(|item| block(item, cap));
        all.filter(|b| b.as_ref().map_or(true, |b| !b.is_empty()))
            .collect()
    };
    let mut quoted = blocks(ITEM)?;
    if !quoted.is_empty() {
        let fixed = pyre::len(&head)
            + if tail.is_empty() {
                0
            } else {
                pyre::len(&tail) + 2
            };
        let room = cap as i64 - fixed as i64 - 2 * quoted.len() as i64;
        if quoted.iter().map(|b| pyre::len(b) as i64).sum::<i64>() > room {
            let each = room.div_euclid(quoted.len() as i64).max(120) as usize;
            quoted = blocks(each)?.iter().map(|b| clip(b, each)).collect();
        }
    }
    let all = std::iter::once(head).chain(quoted).chain([tail]);
    let text = all
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>()
        .join("\n\n");
    Ok(if pyre::len(&text) > cap {
        clip(&text, cap)
    } else {
        text
    })
}

#[pymodule(name = "github_feedback")]
pub mod part {
    use super::*;

    #[pyfunction(name = "clip")]
    fn cut(text: &Bound<'_, PyAny>, most: usize) -> PyResult<String> {
        Ok(clip(&py::text(Some(&py::value_of(text)?))?, most))
    }

    #[pyfunction(name = "items_of")]
    fn items<'py>(
        py: Python<'py>,
        pr: &Bound<'py, PyAny>,
        runs: &Bound<'py, PyAny>,
        statuses: &Bound<'py, PyAny>,
        threads: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let [pr, runs, statuses, threads] = [pr, runs, statuses, threads].map(py::value_of);
        let found = items_of(&pr?, &runs?, &statuses?, &threads?)?;
        py::object(py, &Value::Array(found))
    }

    #[pyfunction(name = "words")]
    fn written(
        number: &Bound<'_, PyAny>,
        sha: String,
        items: &Bound<'_, PyAny>,
        note: &Bound<'_, PyAny>,
        cap: usize,
    ) -> PyResult<String> {
        let Value::Array(items) = py::value_of(items)? else {
            return Ok(String::new());
        };
        let note = py::text(Some(&py::value_of(note)?))?;
        words(&py::str_of(number)?, &sha, &items, &note, cap)
    }
}
