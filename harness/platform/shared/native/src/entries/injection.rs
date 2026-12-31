// harness/platform/shared/native/src/entries/injection.rs
// Purpose: Where Haskap or the person can step into an entry's run, as its manifest declares it (its
//   `injection:` section): what each point is, and what is refused. What is done with them is
//   harness/entries/injection.py's.
// Used by: entries/manifest.rs (EntryManifest.injection), harness/entries/injection.py.

use std::sync::Arc;

use super::manifest::EntryManifest;
use super::manifest_checks::CONNECTIONS;
use super::rules::{line, named, repr, says, twice};
use super::signal_rules::steps_of;
use crate::model::{List, Model, OneOf, Sound, Str};
use crate::{bad, models, words};

words! {
    At: "hook", "tool", "mcp", "session";
    Carries: "note";
}

models! {
    in "harness.entries.injection", by_name false;

    // A point between two of the entry's own steps: after step ``after`` of its graph.
    BetweenPoint {
        after: Str;
        label: Str = "";
    }

    // A point inside the project: one of its hooks (``at`` hook, its ``event``: PreToolUse), its
    // tool calls (tool) or an MCP server's calls (mcp), before the ``tools`` it names; in step
    // ``step`` of its graph (the mark is drawn there); what Haskap can give there (``carries``: a
    // note, added to what the model sees next).
    InsidePoint {
        id: Str;
        at: OneOf<At>;
        event: Str = "";
        tools: List<Str> = ();
        step: Str = "";
        label: Str;
        carries: List<OneOf<Carries>> = ("note");
    }

    // A connection on which a note cannot reach the entry while it runs, on purpose, with the plain
    // reason its page shows.
    RunningException {
        connection: Str;
        reason: Str;
    }

    Injection {
        between: List<Arc<BetweenPoint>> = ();
        inside: List<Arc<InsidePoint>> = ();
        exceptions: List<Arc<RunningException>> = ();
    } + {
        // Returns: The inside point that carries notes at a hook, or None.
        fn note_hook(slf: &Bound<'_, Self>) -> PyResult<Py<PyAny>> {
            data::<super::Injection>(slf)?.point_at("hook").give(slf.py())
        }

        // Returns: The inside point a note is given by where requests do not pass the proxy: its own session's
        //   input (a user turn), else a hook that carries notes; None for none.
        fn note_point(slf: &Bound<'_, Self>) -> PyResult<Py<PyAny>> {
            let it = data::<super::Injection>(slf)?;
            let own = it.point_at("session").or_else(|| it.point_at("hook"));
            own.give(slf.py())
        }
    }
}

// The hook events an inside point can be delivered at (where an adapter already has a hook).
pub const HOOK_EVENTS: [&str; 1] = ["PreToolUse"];

impl Model for BetweenPoint {}

impl Model for InsidePoint {
    fn check(&self) -> Sound {
        if !named(line(&self.id), "a-z0-9", "a-z0-9-", 41) {
            bad!(
                "inside point {} must be lower-case letters, digits and dashes",
                repr(&self.id)
            );
        }
        if &*self.at == "hook" && !HOOK_EVENTS.contains(&&*self.event) {
            bad!(
                "inside point {}: a hook point names its event ({})",
                self.id,
                HOOK_EVENTS.join(", ")
            );
        }
        if !says(&self.label) {
            bad!("inside point {} needs a label", self.id);
        }
        Ok(())
    }
}

impl Model for RunningException {
    fn check(&self) -> Sound {
        if !CONNECTIONS.contains(&&*self.connection) {
            bad!(
                "injection exception names connection {}",
                repr(&self.connection)
            );
        }
        if crate::py::words(&self.reason).count() < 4 {
            bad!("an injection exception gives its reason in plain words");
        }
        Ok(())
    }
}

impl Model for Injection {
    fn check(&self) -> Sound {
        if twice(self.inside.iter().map(|p| &p.id)) {
            bad!("injection.inside names a point twice");
        }
        if twice(self.between.iter().map(|b| &b.after)) {
            bad!("injection.between names a step twice");
        }
        if twice(self.exceptions.iter().map(|x| &x.connection)) {
            bad!("injection.exceptions names a connection twice");
        }
        Ok(())
    }
}

impl Injection {
    fn point_at(&self, at: &str) -> Option<Arc<InsidePoint>> {
        let is = |p: &&Arc<InsidePoint>| &*p.at == at && !p.carries.is_empty();
        self.inside.iter().find(is).cloned()
    }
}

// Returns: The problems of manifest ``m``'s injection points against its graph: a between point after a step
//   every entry point's graph has, an inside point's step a step it has.
pub fn problems(m: &EntryManifest) -> Vec<String> {
    let Some(own) = &m.injection else {
        return Vec::new();
    };
    if own.between.is_empty() && own.inside.iter().all(|p| p.step.is_empty()) {
        return Vec::new();
    }
    let Some(graph) = &m.graph else {
        return vec!["its injection points name steps of its graph, and it has none".into()];
    };
    let steps: Vec<&str> = m
        .entry_points
        .iter()
        .flat_map(|p| steps_of(graph, &p.id))
        .collect();
    let mut out = Vec::new();
    for b in own.between.iter().filter(|b| !steps.contains(&&*b.after)) {
        let after = repr(&b.after);
        out.push(format!(
            "injection.between names {after}, which is not a step of its graph"
        ));
    }
    for p in &own.inside {
        if !p.step.is_empty() && !steps.contains(&&*p.step) {
            let step = repr(&p.step);
            out.push(format!(
                "inside point {} is in {step}, which is not a step of its graph",
                p.id
            ));
        }
    }
    out
}
