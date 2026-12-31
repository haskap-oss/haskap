// harness/platform/shared/native/src/context/project_index.rs
// Purpose: What a pass of the project context index reads and works out: which host runs there are and
//   whether any of their files changed (a look at each file's size and time, without holding Python), whose
//   each run is, and what is to be written; and the words of a text for its search. The database itself is
//   Python's (harness/context/project_index.py).
// Used by: harness/context/project_index.py.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;

use indexmap::IndexMap;
use pyo3::prelude::*;

use super::project_sources::{Facts, Planners, Sig, Told, owner, run_facts};
use crate::pyre::lower;
use crate::runtime::text_words::{is_cjk, latin_folded, said, words};

// The files a host run's items are read from: its audit log, how it was started, the workflow as run, where it
// stopped, its latest checked change (host/candidate.json, written with that change's checks.json), and this
// window's started.json and decisions.jsonl.
const FILES: usize = 7;
const AUDIT: usize = 0;
const STARTED: usize = 5;

// A host run's folder as last looked at.
#[derive(Clone, PartialEq)]
struct Run {
    label: String,
    folder: PathBuf,
    files: [Sig; FILES],
}

// Returns: The run in ``folder``, None for one that is no host run or has no audit log.
fn run_in(label: &str, folder: PathBuf) -> Option<Run> {
    let host = folder.join("host");
    let ui = folder.parent()?.join(".ui").join(folder.file_name()?);
    let paths = [
        folder.join("audit.jsonl"),
        host.join("run.json"),
        host.join("workflow.json"),
        host.join("status.json"),
        host.join("candidate.json"),
        ui.join("started.json"),
        ui.join("decisions.jsonl"),
    ];
    let found = paths.map(|p| Sig::of(&p));
    let is_run = found[AUDIT].1 && (found[1].1 || found[2].1);
    is_run.then(|| Run {
        label: label.into(),
        folder,
        files: found.map(|f| f.0),
    })
}

// Returns: The host runs of ``roots`` by id: never a linked folder nor this window's own (.ui); a run in two
//   roots once, from the first.
fn runs_in(roots: &[(String, PathBuf)]) -> IndexMap<String, Run> {
    let mut out: IndexMap<String, Run> = IndexMap::new();
    for (label, root) in roots {
        let Ok(all) = fs::read_dir(root) else {
            continue;
        };
        for entry in all.flatten() {
            let Ok(name) = entry.file_name().into_string() else {
                continue;
            };
            let folder = entry.file_type().is_ok_and(|t| t.is_dir());
            if folder && !name.starts_with('.') && !out.contains_key(&name) {
                out.extend(run_in(label, entry.path()).map(|run| (name, run)));
            }
        }
    }
    out
}

// Returns: ``text`` as json.dumps writes it (plain ASCII).
fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            ' '..='\x7f' => out.push(c),
            _ => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
    }
    out.push('"');
    out
}

// Returns: ``facts`` as json.dumps writes what run_facts gives.
fn kept(facts: &Facts) -> String {
    format!(
        "{{\"start\": true, \"goal\": {}, \"started\": {}, \"conversation\": {}, \"purpose\": {}, \
         \"unsupported\": {}}}",
        quoted(&facts.goal),
        quoted(&facts.started),
        quoted(&facts.conversation),
        quoted(&facts.purpose),
        facts.unsupported
    )
}

// Returns: A short digest of ``text`` (harness.context.project_sources.digest).
fn digest(py: Python<'_>, text: &str) -> PyResult<String> {
    let made = py
        .import("hashlib")?
        .call_method1("sha256", (text.as_bytes(),))?;
    let hex: String = made.call_method0("hexdigest")?.extract()?;
    Ok(hex[..32].into())
}

// A row of the index's table sources, and one of its table runs, as the index has them.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Source {
    #[pyo3(item("conversation_id"))]
    conversation: String,
    fingerprint: String,
    extractor: i64,
    title: String,
    seen: String,
    info: String,
}
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Stored {
    root: String,
    owner: String,
    fingerprint: String,
    facts: String,
}

// What a run is, worked out from its files as they were.
struct Known {
    // (Of its audit log and its start record.)
    fingerprint: String,
    label: String,
    facts: Facts,
    kept: String,
}

// One source to write: (source, conversation, root, seen, info, title, when its log changed, whether it was
// another conversation's before).
type Written = (String, String, String, String, String, String, f64, bool);
// One run to write: (run, root, conversation, when it started, unsupported, fingerprint, facts).
type Began = (String, String, String, String, bool, String, String);
// One source to extract again: (source, folder, conversation, that conversation's runs before it, seen).
type Stale = (String, PathBuf, String, Vec<String>, String);

// What a pass writes, and what it then extracts, newest first.
#[pyclass(get_all, frozen)]
struct Plan {
    gone_sources: Vec<String>,
    gone_runs: Vec<String>,
    runs: Vec<Began>,
    sources: Vec<Written>,
    stale: Vec<Stale>,
}

// The records the index is made from, as the last pass found them.
#[pyclass]
#[derive(Default)]
struct Records {
    looked: bool,
    runs: IndexMap<String, Run>,
    planners: Planners,
    planned: HashMap<String, String>,
    known: HashMap<String, Known>,
    digests: HashMap<String, (String, String)>,
}

impl Records {
    // Returns: digest(``text``), kept as ``name`` while the text stays the same.
    fn digest(&mut self, py: Python<'_>, name: String, text: String) -> PyResult<String> {
        if let Some((of, made)) = self.digests.get(&name)
            && *of == text
        {
            return Ok(made.clone());
        }
        let made = digest(py, &text)?;
        self.digests.insert(name, (text, made.clone()));
        Ok(made)
    }

    // Finds what each run is: from its files where those changed, else as it was known, here or in the index.
    // Returns: The runs whose facts were read again.
    fn learn(
        &mut self,
        py: Python<'_>,
        stored: &HashMap<String, Stored>,
        schema: i64,
    ) -> PyResult<HashSet<String>> {
        let mut again = HashSet::new();
        for (id, run) in self.runs.clone() {
            let of = [AUDIT, STARTED].map(|f| run.files[f].said()).join("\x1f");
            let fingerprint = self.digest(py, format!("facts {id}"), of)?;
            let row = stored.get(&id);
            let row = row.filter(|r| r.fingerprint == fingerprint && r.root == run.label);
            if let Some(row) = row {
                let had = self.known.get(&id).is_some_and(|k| {
                    k.fingerprint == fingerprint && k.label == run.label && k.kept == row.facts
                });
                if !had {
                    let (facts, kept) = (Facts::kept(&row.facts)?, row.facts.clone());
                    let known = Known {
                        fingerprint,
                        label: run.label,
                        facts,
                        kept,
                    };
                    self.known.insert(id, known);
                }
                continue;
            }
            let Told::Run(facts) = py.detach(|| run_facts(&run.folder, schema))? else {
                self.known.remove(&id);
                continue;
            };
            let known = Known {
                fingerprint,
                label: run.label,
                kept: kept(&facts),
                facts,
            };
            self.known.insert(id.clone(), known);
            again.insert(id);
        }
        let runs = &self.runs;
        self.known.retain(|id, _| runs.contains_key(id));
        Ok(again)
    }
}

#[pymethods]
impl Records {
    #[new]
    fn new() -> Self {
        Records::default()
    }

    // Looks at the files of every run in ``roots`` ((label, folder)) and at the conversations' own records in
    //   ``planners``.
    // Returns: Whether anything there changed since the last look.
    fn look(
        &mut self,
        py: Python<'_>,
        roots: Vec<(String, PathBuf)>,
        planners: PathBuf,
    ) -> PyResult<bool> {
        py.detach(|| {
            let runs = runs_in(&roots);
            let same = self.looked && runs == self.runs;
            self.runs = runs;
            // (Until the end of this look, nothing counts as looked at.)
            self.looked = false;
            let (planned, changed) = self.planners.runs(&planners)?;
            self.planned = planned;
            self.looked = true;
            Ok(!same || changed)
        })
    }

    // Returns: What the pass writes, given the index's rows and the conversations deleted permanently
    //   (``gone``), ``schema`` being this version of the records and ``extractor`` of what is made of them.
    fn plan(
        &mut self,
        py: Python<'_>,
        sources: IndexMap<String, Source>,
        runs: HashMap<String, Stored>,
        gone: HashSet<String>,
        schema: i64,
        extractor: i64,
    ) -> PyResult<Plan> {
        let again = self.learn(py, &runs, schema)?;
        let (mut owners, mut mine) = (vec![], HashMap::<String, Vec<String>>::new());
        for id in self.runs.keys() {
            let Some(known) = self.known.get(id) else {
                continue;
            };
            if let Some(cid) = owner(id, &known.facts, &self.planned, &gone) {
                owners.push((id.clone(), cid.to_string()));
            }
        }
        // Each conversation's runs, oldest first: a run's task items replace its earlier ones'.
        let mut oldest = owners.clone();
        oldest.sort_by(|(a, _), (b, _)| {
            (&self.known[a].facts.started, a).cmp(&(&self.known[b].facts.started, b))
        });
        for (id, cid) in oldest {
            mine.entry(cid).or_default().push(id);
        }
        let mut plan = Plan {
            gone_sources: vec![],
            gone_runs: vec![],
            runs: vec![],
            sources: vec![],
            stale: vec![],
        };
        let mut stale: Vec<(f64, Stale)> = vec![];
        let mut found = HashSet::new();
        for (id, cid) in &owners {
            let run = self.runs[id].clone();
            let before = mine[cid].iter().take_while(|r| *r != id).cloned();
            let before: Vec<String> = before.collect();
            let signed = run.files.iter().map(Sig::said);
            let parts = [cid.clone()].into_iter().chain(before.clone());
            let parts: Vec<String> = parts.chain(signed).collect();
            let seen = self.digest(py, format!("items {id}"), parts.join("\x1f"))?;
            let known = &self.known[id];
            let old = runs.get(id);
            if again.contains(id) || old.is_none_or(|old| old.owner != *cid) {
                plan.runs.push((
                    id.clone(),
                    run.label.clone(),
                    cid.clone(),
                    known.facts.started.clone(),
                    known.facts.unsupported,
                    known.fingerprint.clone(),
                    known.kept.clone(),
                ));
            }
            let source = format!("run:{id}");
            let folder = run.folder.to_string_lossy();
            let earlier: Vec<String> = before.iter().map(|b| quoted(b)).collect();
            let info = format!(
                "{{\"dir\": {}, \"earlier\": [{}]}}",
                quoted(&folder),
                earlier.join(", ")
            );
            let (title, changed) = (&known.facts.goal, run.files[AUDIT].changed());
            let old = sources.get(&source);
            let same = old.is_some_and(|old| {
                old.seen == seen
                    && old.conversation == *cid
                    && old.info == info
                    && old.title == *title
            });
            if !same {
                plan.sources.push((
                    source.clone(),
                    cid.clone(),
                    run.label.clone(),
                    seen.clone(),
                    info,
                    title.clone(),
                    changed,
                    old.is_some_and(|old| old.conversation != *cid),
                ));
            }
            if old.is_none_or(|old| old.fingerprint != seen || old.extractor != extractor) {
                let folder = run.folder.clone();
                stale.push((changed, (source.clone(), folder, cid.clone(), before, seen)));
            }
            found.insert(source);
        }
        let owned: HashSet<&String> = owners.iter().map(|o| &o.0).collect();
        let runs_gone = runs.into_keys().filter(|r| !owned.contains(r));
        plan.gone_runs = runs_gone.collect();
        let sources_gone = sources.into_keys().filter(|s| !found.contains(s));
        plan.gone_sources = sources_gone.collect();
        stale.sort_by(|a, b| b.0.total_cmp(&a.0));
        plan.stale = stale.into_iter().map(|s| s.1).collect();
        self.digests.retain(|name, _| {
            let id = name.split_once(' ').map_or("", |n| n.1);
            self.runs.contains_key(id)
        });
        Ok(plan)
    }
}

// Returns: The stem of a word for the search without FTS5: accents dropped from a word in Latin letters (as
//   FTS5's remove_diacritics), with a few English endings taken off; a word of another script as it is.
fn stem(word: &str) -> String {
    let mut word = latin_folded(word).into_owned();
    if word.is_ascii() {
        let end = ["ing", "ed", "es", "s"];
        let end = end.iter();
        let end = end
            .copied()
            .find(|e| word.len() > e.len() + 2 && word.ends_with(e));
        word.truncate(word.len() - end.map_or(0, str::len));
    }
    word
}

// Returns: The stems of ``text``, in any language.
fn tokens(text: &str) -> Vec<String> {
    let words = words(text).into_iter();
    let words = words.filter(|w| w.chars().nth(1).is_some() || is_cjk(w));
    words.map(|w| stem(&w)).collect()
}

// What harness/context/project_index.py calls.
#[pymodule(name = "project_index")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::{Plan, Records};

    #[pyfunction]
    fn stem(word: &str) -> String {
        super::stem(word)
    }

    #[pyfunction]
    fn tokens(text: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        Ok(super::tokens(&said(text)?))
    }

    // Returns: The words of the query's ``terms``, each once, at most 24, in order.
    #[pyfunction]
    fn clean_terms(terms: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        let mut out: Vec<String> = vec![];
        for term in terms.try_iter()? {
            for word in words(&said(&term?)?) {
                if !out.contains(&word) {
                    out.push(word);
                }
            }
        }
        out.truncate(24);
        Ok(out)
    }

    // Returns: The ones of ``words`` found in ``text`` (by stem).
    #[pyfunction]
    fn matched(words: Vec<String>, text: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        let text = said(text)?;
        let (have, low) = (super::tokens(&text), lower(&text));
        let have: HashSet<String> = have.into_iter().collect();
        let mut words = words;
        words.retain(|w| have.contains(&super::stem(w)) || low.contains(w));
        Ok(words)
    }
}
