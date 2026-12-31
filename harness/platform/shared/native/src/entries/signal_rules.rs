// harness/platform/shared/native/src/entries/signal_rules.rs
// Purpose: An entry's signal mapping, as its manifest declares it (its `signals:` section): which signal of a
//   run goes to which step of its graph, and what is refused. A run is followed by them in entries/steps.rs.
// Used by: entries/manifest.rs (EntryManifest.signals), harness/entries/signals.py.

use std::sync::Arc;

use pyo3::prelude::*;

use super::entry_graph::{Graph, steps};
use super::manifest::EntryManifest;
use super::rules::{list, repr, sorted};
use crate::model::{List, Map, Model, Sound, Str};
use crate::{bad, models};

models! {
    in "harness.entries.signals", by_name false;

    // One rule of an entry's signal mapping: the signals it names go to its graph's step
    // ``step``. A rule names one or more of: its model requests (``model``), tools or programs by
    // name (``tool``: a name, or a name's beginning and "*"), a pattern a command, a program's
    // command line or a tool call's words match (``command``), a glob of the files it writes
    // (``output``: a path under its outputs folder, or workspace/<path>), a pattern of the project's
    // own log lines (``log``: only lines a rule names are recorded), its searches and pages
    // (``web``). ``second`` narrows ``model`` to the requests on its second connection (an
    // orchestrator whose agents come from two model families), and ``after`` makes the rule hold
    // only once step ``after`` has worked (agents that take turns on one connection).
    Rule {
        step: Str;
        model: bool = false;
        second: bool = false;
        after: Str = "";
        tool: List<Str> = ();
        command: Str = "";
        output: Str = "";
        log: Str = "";
        web: bool = false;
        // Its host agent says so (starting_step): when, in the adapter's words ("when you open
        // agents/writer.md"), which its instructions give it.
        told: Str = "";
        // A pattern of the instructions (and first message) of the model request one of its agents makes.
        asks: Str = "";
        // Nothing shows this step: why, in plain words.
        unseen: Str = "";
    }

    // An entry's signal mapping: rules in order (the first that matches decides), and rules of
    // their own for entry points whose graph is their own (by entry point id).
    Signals {
        rules: List<Arc<Rule>> = ();
        entry_points: Map<List<Arc<Rule>>> = {};
    } + {
        // Returns: The rules for entry point ``point_id``.
        fn for_point(slf: &Bound<'_, Self>, point_id: &str) -> PyResult<Py<PyAny>> {
            data::<super::Signals>(slf)?.for_point(point_id).give(slf.py())
        }
    }
}

impl Model for Rule {
    fn check(&self) -> Sound {
        let step = repr(&self.step);
        let words = [
            &self.command,
            &self.output,
            &self.log,
            &self.told,
            &self.asks,
            &self.unseen,
        ];
        let named = self.model || self.web || !self.tool.is_empty();
        if !named && words.iter().all(|w| w.is_empty()) {
            bad!("signal rule for {step} names no signal");
        }
        if !self.unseen.is_empty() && crate::py::words(&self.unseen).count() < 4 {
            bad!("signal rule for {step}: unseen gives its reason in plain words");
        }
        for (what, pattern) in [
            ("command", &self.command),
            ("log", &self.log),
            ("asks", &self.asks),
        ] {
            // (Letters alone, and parts that may be any one of them, are a pattern whatever they say.)
            let plain = |b: u8| b.is_ascii_alphanumeric() || b" _-/:,=|".contains(&b);
            if pattern.bytes().all(plain) {
                continue;
            }
            let wrong = Python::attach(|py| -> PyResult<Option<String>> {
                let re = py.import("re")?;
                match re.call_method1("compile", (&**pattern,)) {
                    Ok(_) => Ok(None),
                    Err(e) if e.is_instance(py, &re.getattr("error")?) => {
                        Ok(Some(e.value(py).str()?.extract()?))
                    }
                    Err(e) => Err(e),
                }
            })?;
            if let Some(why) = wrong {
                bad!("signal rule for {step}: its {what} is not a pattern: {why}");
            }
        }
        Ok(())
    }
}

impl Model for Signals {}

impl Signals {
    fn for_point(&self, point: &str) -> &List<Arc<Rule>> {
        self.entry_points.get(point).unwrap_or(&self.rules)
    }
}

// Returns: The ids of the steps ``graph`` draws for entry point ``point``.
pub fn steps_of<'a>(graph: &'a Graph, point: &str) -> impl Iterator<Item = &'a str> {
    steps(graph.rows_of(point)).map(|s| &*s.id)
}

// Returns: The problems of manifest ``m``'s signal mapping against its graph: each rule's step must be a step of
//   the graph its entry point is drawn with, and every entry point named must be one it has.
pub fn problems(m: &EntryManifest) -> Vec<String> {
    let Some(own) = &m.signals else {
        return Vec::new();
    };
    let mut out = Vec::new();
    let has = |p: &str| m.entry_points.iter().any(|e| *e.id == *p);
    let stray = sorted(own.entry_points.keys().filter(|p| !has(p)));
    if !stray.is_empty() {
        let stray = list(stray);
        out.push(format!(
            "signals.entry_points names entry points it does not have: {stray}"
        ));
    }
    let Some(graph) = &m.graph else {
        out.push("signals map to the steps of its graph, and it has none".into());
        return out;
    };
    for p in &m.entry_points {
        let steps: Vec<&str> = steps_of(graph, &p.id).collect();
        for r in own.for_point(&p.id) {
            if !r.told.is_empty() && m.pack.is_none() {
                let step = repr(&r.step);
                out.push(format!(
                    "signal rule for {step}: only a skill pack's host agent is told to say which step begins"
                ));
            }
            for name in [&r.step, &r.after] {
                if !name.is_empty() && !steps.contains(&&**name) {
                    let step = repr(name);
                    out.push(format!(
                        "signal rule names {step}, which is not a step of the graph of {}",
                        p.id
                    ));
                }
            }
        }
    }
    out.sort_unstable();
    out.dedup();
    out
}
