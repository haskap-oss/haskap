// harness/platform/shared/native/src/ui/run_web.rs
// Purpose: What a run's page shows of the web its entries used: the pages their browsers visited and what else the
//   relay recorded, and their searches. (Which records a run has of them, harness/runtime/browser_relay.py and
//   harness/entries/search_service.py say.)
// Used by: harness/ui/host_runs.py (browser_of, searches_of).

use std::collections::HashMap;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::data::{Any, Dict, cut, dict, dicts, int, is, items, named, raw, some, text};
use crate::py::{self, Text};

// Returns: The last ``most`` rows of the browser record ``rows`` as the page shows them, each page's answer in the
//   row of its page.
#[pyfunction]
fn browser_rows<'py>(
    rows: Vec<Dict<'py>>,
    most: usize,
    py: Python<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let mut out: Vec<Dict<'py>> = Vec::new();
    let mut opened: HashMap<Text, Dict<'py>> = HashMap::new();
    for r in &rows {
        let (kind, status) = (text(r, "kind")?, text(r, "status")?);
        let mut key = named(r, "launch")?;
        key.push(":");
        key.push(named(r, "request")?);
        if kind.is("page")
            && status.is("answered")
            && let Some(page) = opened.get(&key)
        {
            page.set_item("http_status", int(r, "http_status", 0)?)?;
            if some(r, "error")?.is_some() {
                page.set_item("why", cut(text(r, "error")?, 300))?;
            }
            continue;
        }
        if kind.is("download") && (status.is("started") || status.is("handed_on")) {
            continue;
        }
        let row = dict!(py, {
            "at" => text(r, "ts")?,
            "kind" => &kind,
            "status" => &status,
            "url" => cut(text(r, "url")?, 2000),
            "why" => cut(text(r, "why")?, 500),
            "http_status" => 0,
            "n" => int(r, "n", 0)?,
            "limit" => int(r, "limit", 0)?,
            "action" => text(r, "action")?,
            "name" => cut(text(r, "name")?, 200),
            "method" => cut(text(r, "method")?, 100),
        });
        if kind.is("page") && status.is("opened") {
            opened.insert(key, row.clone());
        }
        out.push(row);
    }
    Ok(out.split_off(out.len().saturating_sub(most)))
}

// Returns: What a search in ``r`` found: [{"title", "url"}], the first 10.
fn results<'py>(r: &Dict<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = r.py();
    let out = PyList::empty(py);
    let found = raw(r, "results")?;
    if let Ok(found) = found.cast::<PyList>() {
        for x in found.iter().take(10) {
            if let Ok(x) = x.cast::<PyDict>() {
                let (title, url) = (cut(text(x, "title")?, 300), cut(text(x, "url")?, 2000));
                out.append(dict!(py, {"title" => title, "url" => url}))?;
            }
        }
        return Ok(out);
    }
    for q in dicts(r, "queries")? {
        for url in items(&q, "urls")? {
            if out.len() == 10 {
                break;
            }
            let url = cut(py::or(&url, "")?.str()?.extract()?, 2000);
            out.append(dict!(py, {"title" => "", "url" => url}))?;
        }
    }
    Ok(out)
}

// Returns: What was searched for in ``r``.
fn asked(r: &Dict<'_>) -> PyResult<Text> {
    let query = text(r, "query")?;
    if some(r, "query")?.is_some() {
        return Ok(query);
    }
    let mut out = Text::default();
    for (k, q) in dicts(r, "queries")?.iter().enumerate() {
        if k > 0 {
            out.push("; ");
        }
        out.push(text(q, "query")?);
    }
    Ok(out)
}

// Returns: Searches ``rows`` as the page shows them (host_runs.searches_of); ``shown_usd`` says a cost.
#[pyfunction]
fn search_rows<'py>(
    rows: Vec<Dict<'py>>,
    shown_usd: Any<'py>,
    py: Python<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let mut out = Vec::new();
    for r in &rows {
        let query = asked(r)?;
        let (at_, status, why) = (
            text(r, "ts")?,
            text(r, "status")?,
            cut(text(r, "why")?, 500),
        );
        if is(r, "kind", "fetch")? {
            // A page Haskap opened for an entry (status fetched, refused or failed).
            out.push(dict!(py, {
                "at" => at_,
                "kind" => "fetch",
                "url" => cut(text(r, "url")?, 2000),
                "title" => cut(text(r, "title")?, 300),
                "status" => status,
                "why" => why,
                "searches" => 0,
                "results" => PyList::empty(py),
            }));
            continue;
        }
        let one = dict!(py, {
            "at" => at_,
            "kind" => "search",
            "query" => cut(query, 500),
            "status" => status,
            "why" => why,
            "backend" => text(r, "backend")?,
            "results" => results(r)?,
        });
        // A search billed to a key: the key, and what it cost (None: not known).
        if is(r, "billing", "key")? {
            one.set_item("key", text(r, "key")?)?;
            one.set_item("cost_usd", shown_usd.call1((raw(r, "cost_usd")?,))?)?;
            one.set_item("cost_estimated", some(r, "cost_estimated")?.is_some())?;
        }
        one.set_item(
            "searches",
            int(r, "searches", i64::from(is(r, "status", "searched")?))?,
        )?;
        out.push(one);
    }
    Ok(out)
}

// What harness/ui/host_runs.py calls.
#[pymodule(name = "run_web")]
pub mod part {
    #[pymodule_export]
    use super::browser_rows;
    #[pymodule_export]
    use super::search_rows;
}
