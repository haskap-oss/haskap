// harness/platform/shared/native/src/lib.rs
// Purpose: The Python module haskap_native: each part of Haskap's backend that is in Rust, as Python
//   functions. A part has the name of the Python module that stands in front of it and calls it
//   (kinds: harness/entries/kinds.py); that module is what everything else in Haskap, and every
//   adapter, imports. Values cross as plain data (text, lists, dicts), never as Haskap's Python objects.
// Used by: harness/platform/native.py, which loads it.

#![forbid(unsafe_code)]

mod access;
mod catalog;
mod chars;
mod checks;
mod context;
mod copied;
mod crews;
mod custom_entries;
mod data;
mod disk;
mod documents;
mod entries;
mod files;
mod github;
mod hash;
mod haskap_agents;
mod host;
mod html;
mod machines;
mod memory;
mod model;
mod paths;
mod providers;
mod py;
mod pyre;
mod raw;
mod record;
mod runtime;
mod said;
mod sre;
mod subscription;
mod sum;
mod text_diff;
mod ui;
mod url;
mod urls;
mod val;
mod voice;
mod walk;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pythonize::{depythonize, pythonize};
use serde::{Serialize, de::DeserializeOwned};

// Returns: ``value`` as Python data. Errors: ``value``'s own, raised (see raised).
fn given<T: Serialize>(py: Python<'_>, value: Result<T, String>) -> PyResult<Bound<'_, PyAny>> {
    Ok(pythonize(py, &value.map_err(raised)?)?)
}

// Returns: The Python data ``value`` as the record a rule takes. Errors: TypeError or ValueError for
//   data of another shape.
fn taken<T: DeserializeOwned>(value: &Bound<'_, PyAny>) -> PyResult<T> {
    Ok(depythonize(value)?)
}

// Returns: The exception a rule's error stands for.
fn raised(error: String) -> PyErr {
    PyRuntimeError::new_err(error)
}

#[pymodule]
mod haskap_native {
    use pyo3::prelude::*;

    // (Which Python this is says which characters are letters to it.)
    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        crate::chars::running(m.py().version_info().minor);
        Ok(())
    }

    // Parts that say themselves what Python calls: each at the end of its own file.
    #[pymodule_export]
    use crate::access::peers::part as peers;
    #[pymodule_export]
    use crate::catalog::capabilities::part as capabilities;
    #[pymodule_export]
    use crate::catalog::custom::part as custom;
    #[pymodule_export]
    use crate::catalog::enforcement::part as enforcement;
    #[pymodule_export]
    use crate::catalog::files::part as files;
    #[pymodule_export]
    use crate::checks::deps::part as deps;
    #[pymodule_export]
    use crate::checks::efficacy::part as efficacy;
    #[pymodule_export]
    use crate::checks::environment::part as environment;
    #[pymodule_export]
    use crate::checks::gate::part as gate;
    #[pymodule_export]
    use crate::checks::quotes::part as quotes;
    #[pymodule_export]
    use crate::checks::secrets::part as secrets;
    #[pymodule_export]
    use crate::checks::version_ranges::part as version_ranges;
    #[pymodule_export]
    use crate::context::project_index::part as project_index;
    #[pymodule_export]
    use crate::context::project_sources::part as project_sources;
    #[pymodule_export]
    use crate::copied::part as data_copy;
    #[pymodule_export]
    use crate::crews::copies::part as crew_copies;
    #[pymodule_export]
    use crate::crews::mirror::part as crew_mirror;
    #[pymodule_export]
    use crate::crews::wire::part as crew_wire;
    #[pymodule_export]
    use crate::custom_entries::folder::part as custom_entry_folder;
    #[pymodule_export]
    use crate::custom_entries::manifest::part as custom_entry_manifest;
    #[pymodule_export]
    use crate::documents::file_kinds::part as file_kinds;
    #[pymodule_export]
    use crate::entries::accounts::part as accounts;
    #[pymodule_export]
    use crate::entries::areas::part as areas;
    #[pymodule_export]
    use crate::entries::bridge::part as bridge;
    #[pymodule_export]
    use crate::entries::entry_cache::part as entry_cache;
    #[pymodule_export]
    use crate::entries::file_watch::part as file_watch;
    #[pymodule_export]
    use crate::entries::install::part as install;
    #[pymodule_export]
    use crate::entries::key_nostr::part as key_nostr;
    #[pymodule_export]
    use crate::entries::key_sign::part as key_sign;
    #[pymodule_export]
    use crate::entries::manifest_part::part as manifest;
    #[pymodule_export]
    use crate::entries::meter::part as meter;
    #[pymodule_export]
    use crate::entries::pack_parts::part as pack_parts;
    #[pymodule_export]
    use crate::entries::packs::part as packs;
    #[pymodule_export]
    use crate::entries::pins::part as pins;
    #[pymodule_export]
    use crate::entries::places::part as places;
    #[pymodule_export]
    use crate::entries::reach::part as reach;
    #[pymodule_export]
    use crate::entries::rehost::part as rehost;
    #[pymodule_export]
    use crate::entries::run_links::part as run_links;
    #[pymodule_export]
    use crate::entries::shared::part as shared;
    #[pymodule_export]
    use crate::entries::sizes::part as sizes;
    #[pymodule_export]
    use crate::entries::support::part as support;
    #[pymodule_export]
    use crate::entries::unpack::part as unpack;
    #[pymodule_export]
    use crate::entries::upstream::part as upstream;
    #[pymodule_export]
    use crate::github::feedback::part as github_feedback;
    #[pymodule_export]
    use crate::github::publishing::part as publishing;
    #[pymodule_export]
    use crate::haskap_agents::actions::part as actions;
    #[pymodule_export]
    use crate::haskap_agents::activity::part as activity;
    #[pymodule_export]
    use crate::haskap_agents::docs::part as help_docs;
    #[pymodule_export]
    use crate::haskap_agents::floor::part as floor;
    #[pymodule_export]
    use crate::haskap_agents::group_round::part as group_round;
    #[pymodule_export]
    use crate::haskap_agents::group_said::part as group_said;
    #[pymodule_export]
    use crate::haskap_agents::handles::part as handles;
    #[pymodule_export]
    use crate::haskap_agents::heads::part as heads;
    #[pymodule_export]
    use crate::haskap_agents::ledger::part as ledger;
    #[pymodule_export]
    use crate::haskap_agents::plan_asks::part as plan_asks;
    #[pymodule_export]
    use crate::haskap_agents::plan_checks::part as plan_checks;
    #[pymodule_export]
    use crate::haskap_agents::plan_flow::part as plan_flow;
    #[pymodule_export]
    use crate::haskap_agents::plan_said::part as plan_said;
    #[pymodule_export]
    use crate::haskap_agents::tool_search::part as tool_search;
    #[pymodule_export]
    use crate::haskap_agents::workspace::part as workspace;
    #[pymodule_export]
    use crate::host::change_message::part as change_message;
    #[pymodule_export]
    use crate::host::deliverables::part as deliverables;
    #[pymodule_export]
    use crate::host::estimate::part as estimate;
    #[pymodule_export]
    use crate::host::evidence::part as evidence;
    #[pymodule_export]
    use crate::host::kept_copies::part as kept_copies;
    #[pymodule_export]
    use crate::host::needs_you::part as needs_you;
    #[pymodule_export]
    use crate::host::publish::part as publish;
    #[pymodule_export]
    use crate::host::read_ahead::part as read_ahead;
    #[pymodule_export]
    use crate::host::refusals::part as refusals;
    #[pymodule_export]
    use crate::host::replan::part as replan;
    #[pymodule_export]
    use crate::host::runs::part as runs;
    #[pymodule_export]
    use crate::host::sites::part as sites;
    #[pymodule_export]
    use crate::host::stands_on::part as stands_on;
    #[pymodule_export]
    use crate::host::step_time::part as step_time;
    #[pymodule_export]
    use crate::host::workflow::part as workflow;
    #[pymodule_export]
    use crate::machines::fit::part as machine_fit;
    #[pymodule_export]
    use crate::machines::ssh_config::part as ssh_config;
    #[pymodule_export]
    use crate::memory::meaning::part as meaning;
    #[pymodule_export]
    use crate::memory::runs::part as memory_runs;
    #[pymodule_export]
    use crate::model::typed::part as typed;
    #[pymodule_export]
    use crate::paths::part as paths;
    #[pymodule_export]
    use crate::providers::availability::part as availability;
    #[pymodule_export]
    use crate::providers::chat_messages::part as chat_messages;
    #[pymodule_export]
    use crate::providers::client_models::part as client_models;
    #[pymodule_export]
    use crate::providers::fetch::part as fetch;
    #[pymodule_export]
    use crate::providers::http_errors::part as http_errors;
    #[pymodule_export]
    use crate::providers::key_answers::part as key_answers;
    #[pymodule_export]
    use crate::providers::kimi_usage::part as kimi_usage;
    #[pymodule_export]
    use crate::providers::limits::part as limits;
    #[pymodule_export]
    use crate::providers::local_models::part as local_models;
    #[pymodule_export]
    use crate::providers::model_evidence::part as model_evidence;
    #[pymodule_export]
    use crate::providers::models_dev::part as models_dev;
    #[pymodule_export]
    use crate::providers::openrouter::part as openrouter;
    #[pymodule_export]
    use crate::providers::permissions::part as permissions;
    #[pymodule_export]
    use crate::providers::plan_names::part as plan_names;
    #[pymodule_export]
    use crate::providers::plans::part as plans;
    #[pymodule_export]
    use crate::providers::quota::part as quota;
    #[pymodule_export]
    use crate::providers::search::part as search;
    #[pymodule_export]
    use crate::providers::usage_windows::part as usage_windows;
    #[pymodule_export]
    use crate::providers::wire::part as wire;
    #[pymodule_export]
    use crate::providers::zai::part as zai;
    #[pymodule_export]
    use crate::pyre::part as pyre;
    #[pymodule_export]
    use crate::record::before_merge::part as before_merge;
    #[pymodule_export]
    use crate::record::conversations::part as conversations;
    #[pymodule_export]
    use crate::record::disk_line::part as disk_line;
    #[pymodule_export]
    use crate::record::hiding::part as hiding;
    #[pymodule_export]
    use crate::record::inputs::part as library_inputs;
    #[pymodule_export]
    use crate::record::jsonl::part as jsonl;
    #[pymodule_export]
    use crate::record::library::part as library;
    #[pymodule_export]
    use crate::record::prices::part as prices;
    #[pymodule_export]
    use crate::record::redaction::part as redaction;
    #[pymodule_export]
    use crate::record::run_dirs::part as run_dirs;
    #[pymodule_export]
    use crate::record::same_name::part as same_name;
    #[pymodule_export]
    use crate::record::saved_workflows::part as saved_workflows;
    #[pymodule_export]
    use crate::record::schedule_times::part as schedule_times;
    #[pymodule_export]
    use crate::record::schedules::part as workflow_schedules;
    #[pymodule_export]
    use crate::record::trash::part as conversation_trash;
    #[pymodule_export]
    use crate::runtime::browser_relay::part as browser_relay;
    #[pymodule_export]
    use crate::runtime::changed::part as changed;
    #[pymodule_export]
    use crate::runtime::chrome_files::part as chrome_files;
    #[cfg(unix)]
    #[pymodule_export]
    use crate::runtime::git_index::part as git_index;
    #[pymodule_export]
    use crate::runtime::language::part as language;
    #[pymodule_export]
    use crate::runtime::licences::part as licences;
    #[pymodule_export]
    use crate::runtime::own_data::part as own_data;
    #[pymodule_export]
    use crate::runtime::person_places::part as person_places;
    #[pymodule_export]
    use crate::runtime::plain_copy::part as plain_copy;
    #[pymodule_export]
    use crate::runtime::processes::part as processes;
    #[pymodule_export]
    use crate::runtime::profile_defaults::part as profile_defaults;
    #[pymodule_export]
    use crate::runtime::provider_keys::part as provider_keys;
    #[pymodule_export]
    use crate::runtime::proxy::part as proxy;
    #[pymodule_export]
    use crate::runtime::proxy_request::part as proxy_request;
    #[pymodule_export]
    use crate::runtime::proxy_state::part as proxy_state;
    #[pymodule_export]
    use crate::runtime::recommend::part as recommend;
    #[pymodule_export]
    use crate::runtime::rounds::part as rounds;
    #[pymodule_export]
    use crate::runtime::saved::part as saved;
    #[pymodule_export]
    use crate::runtime::saved_json::part as saved_json;
    #[pymodule_export]
    use crate::runtime::text_words::part as text_words;
    #[pymodule_export]
    use crate::subscription::answer_text::part as answer_text;
    #[pymodule_export]
    use crate::subscription::antigravity_runtime::part as antigravity_runtime;
    #[pymodule_export]
    use crate::subscription::classify::part as classify;
    #[pymodule_export]
    use crate::subscription::claude_code::part as claude_code;
    #[pymodule_export]
    use crate::subscription::claude_runtime::part as claude_runtime;
    #[pymodule_export]
    use crate::subscription::codex_runtime::part as codex_runtime;
    #[pymodule_export]
    use crate::subscription::copilot_cli::part as copilot_cli;
    #[pymodule_export]
    use crate::subscription::copilot_runtime::part as copilot_runtime;
    #[pymodule_export]
    use crate::subscription::draft_text::part as draft_text;
    #[pymodule_export]
    use crate::subscription::idle_bound::part as idle_bound;
    #[pymodule_export]
    use crate::subscription::kimi_runtime::part as kimi_runtime;
    #[pymodule_export]
    use crate::subscription::kimi_server::part as kimi_server;
    #[pymodule_export]
    use crate::subscription::request_ledger::part as request_ledger;
    #[pymodule_export]
    use crate::subscription::schema::part as schema;
    #[pymodule_export]
    use crate::subscription::search_cap::part as search_cap;
    #[pymodule_export]
    use crate::text_diff::part as text_diff;
    #[pymodule_export]
    use crate::ui::conversation_list::part as conversation_list;
    #[pymodule_export]
    use crate::ui::front::part as front;
    #[pymodule_export]
    use crate::ui::kept::part as kept;
    #[pymodule_export]
    use crate::ui::notices::part as notices;
    #[pymodule_export]
    use crate::ui::page::part as page;
    #[pymodule_export]
    use crate::ui::plan_graph::part as plan_graph;
    #[pymodule_export]
    use crate::ui::previews::part as previews;
    #[pymodule_export]
    use crate::ui::races::part as races;
    #[pymodule_export]
    use crate::ui::run_finish::part as run_finish;
    #[pymodule_export]
    use crate::ui::run_graph::part as run_graph;
    #[pymodule_export]
    use crate::ui::run_lists::part as run_lists;
    #[pymodule_export]
    use crate::ui::run_steps::part as run_steps;
    #[pymodule_export]
    use crate::ui::run_web::part as run_web;
    #[pymodule_export]
    use crate::ui::step_details::part as step_details;
    #[pymodule_export]
    use crate::ui::theme::part as theme_maker;
    #[pymodule_export]
    use crate::ui::words::part as words;
    #[pymodule_export]
    use crate::voice::audio::part as voice_audio;
    #[pymodule_export]
    use crate::voice::call_words::part as call_words;
    #[pymodule_export]
    use crate::voice::speech_filter::part as speech_filter;
    #[pymodule_export]
    use crate::voice::stage::part as voice_stage;

    #[pymodule]
    mod broker {
        use std::collections::BTreeSet;

        use pyo3::exceptions::PyFileNotFoundError;
        use pyo3::prelude::*;
        use pyo3::types::{PyBool, PyInt, PyString};

        use crate::entries::broker::{self as rules, Kind, Place, Stop};
        use crate::py::Text;

        // Returns: (why it is refused or None, the rule's answer or None). Errors: Python's own.
        fn told<T>(answer: Result<T, Stop>) -> PyResult<(Option<Text>, Option<T>)> {
            match answer {
                Ok(value) => Ok((None, Some(value))),
                Err(Stop::Refused(why)) => Ok((Some(why), None)),
                Err(Stop::Raised(error)) => Err(error),
            }
        }

        #[pyfunction]
        fn within(place: Place, roots: Vec<Place>) -> bool {
            rules::within(&place, &roots)
        }

        #[pyfunction]
        fn places(
            name: Text,
            ro: Vec<Place>,
            readable: Vec<Place>,
            rw: Vec<Place>,
            writable: Vec<Place>,
        ) -> PyResult<Option<Text>> {
            Ok(told(rules::places(&name, &ro, &readable, &rw, &writable))?.0)
        }

        // Returns: What Python's os.lstat (``lstat``) finds at ``path``, None when nothing is there.
        fn look(lstat: &Bound<'_, PyAny>, path: &Text) -> PyResult<Option<Kind>> {
            let found = match lstat.call1((path,)) {
                Err(e) if e.is_instance_of::<PyFileNotFoundError>(lstat.py()) => return Ok(None),
                found => found?,
            };
            let mode: u32 = found.getattr("st_mode")?.extract()?;
            Ok(Some(match mode & 0o170_000 {
                0o120_000 => Kind::Link,
                0o040_000 => Kind::Folder,
                0o100_000 => Kind::File,
                _ => Kind::Other,
            }))
        }

        type Covered = (Vec<Vec<Text>>, Vec<Text>);

        #[pyfunction]
        fn covers(
            py: Python<'_>,
            hidden: Vec<Place>,
            sealed: Vec<Place>,
            swapped: Vec<(Place, Place)>,
            ro: Vec<(Place, Place)>,
            rw: Vec<(Place, Place)>,
            emptied: bool,
        ) -> PyResult<(Option<Text>, Option<Covered>)> {
            let lstat = py.import("os")?.getattr("lstat")?;
            let look = |path: &Text| look(&lstat, path).map_err(Stop::Raised);
            let binds = rules::binds(ro, rw);
            let made = rules::covers(hidden, &sealed, &swapped, &binds, emptied, &look);
            told(made.map(|c| (c.args, c.make)))
        }

        // Whether ``value`` is a whole number that is a port.
        #[pyfunction]
        fn is_port(value: &Bound<'_, PyAny>, low: u16, taken: Vec<u16>) -> bool {
            value.is_instance_of::<PyInt>()
                && !value.is_instance_of::<PyBool>()
                && value
                    .extract()
                    .is_ok_and(|port| rules::is_port(port, low, &taken))
        }

        #[pyfunction]
        fn is_grant_token(value: &Bound<'_, PyString>) -> bool {
            value.to_str().is_ok_and(rules::is_grant_token)
        }

        #[pyfunction]
        fn stood_in_directly(
            proxies: Vec<(Text, Text)>,
            hosts: Vec<Text>,
            own: BTreeSet<Text>,
            prefix: Text,
        ) -> Vec<(Text, Text)> {
            rules::stood_in_directly(proxies, hosts, &own, &prefix)
        }
    }

    #[pymodule]
    mod kinds {
        use pyo3::prelude::*;

        use crate::entries::kinds as rules;
        use crate::{given, raised};

        #[pyfunction]
        fn rows(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::rows())
        }

        #[pyfunction]
        fn accepts(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::accepts())
        }

        #[pyfunction]
        fn viewer_formats() -> PyResult<Vec<String>> {
            rules::viewer_formats().map_err(raised)
        }

        #[pyfunction]
        fn words(kid: String) -> PyResult<String> {
            rules::words(kid).map_err(raised)
        }

        #[pyfunction]
        fn satisfies(have: String, want: String) -> PyResult<bool> {
            rules::satisfies(have, want).map_err(raised)
        }

        #[pyfunction]
        fn viewable(kid: String) -> PyResult<bool> {
            rules::viewable(kid).map_err(raised)
        }

        #[pyfunction]
        fn agent_output_problem(kid: String) -> PyResult<String> {
            rules::agent_output_problem(kid).map_err(raised)
        }

        #[pyfunction]
        fn format_problem(kid: String, ext: String) -> PyResult<String> {
            rules::format_problem(kid, ext).map_err(raised)
        }

        #[pyfunction]
        fn content_problem(
            kid: String,
            ext: String,
            head: Vec<u8>,
            parts: Option<Vec<String>>,
        ) -> PyResult<String> {
            rules::content_problem(kid, ext, head, parts).map_err(raised)
        }
    }

    #[pymodule]
    mod overlaps {
        use pyo3::prelude::*;

        use crate::entries::overlaps as rules;
        use crate::{given, raised, taken};

        #[pyfunction]
        fn needs(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::needs())
        }

        #[pyfunction]
        fn near(
            own: String,
            mine: Vec<String>,
            entries: &Bound<'_, PyAny>,
        ) -> PyResult<Vec<String>> {
            rules::near(own, mine, taken(entries)?).map_err(raised)
        }
    }

    #[pymodule]
    mod signals {
        use std::collections::HashMap;
        use std::path::PathBuf;

        use pyo3::prelude::*;
        use pyo3::types::{PyBytes, PyDict};

        use crate::entries::signals::{self as rules, Helpers, Since, Want};
        use crate::entries::steps::{Asked, Place, Rule, Seen};
        use crate::py;
        use crate::record::redaction::Redactor;

        #[pymodule_export]
        use crate::entries::steps::Graph;

        #[pyfunction]
        fn sources() -> Vec<(&'static str, &'static str)> {
            rules::SOURCES.to_vec()
        }

        #[pyfunction]
        fn epoch(text: &str) -> PyResult<f64> {
            py::epoch(text)
        }

        #[pyfunction]
        fn moment(ts: &Bound<'_, PyAny>) -> PyResult<f64> {
            py::Moment::of(Some(&py::value_of(ts)?))?.epoch()
        }

        // Returns: ``str(ev[key] or "")``.
        fn word(ev: &Bound<'_, PyDict>, key: &str) -> PyResult<String> {
            Ok(match ev.get_item(key)? {
                Some(v) if v.is_truthy()? => py::str_of(&v)?,
                _ => String::new(),
            })
        }

        fn is(ev: &Bound<'_, PyDict>, key: &str) -> PyResult<bool> {
            ev.get_item(key)?.map_or(Ok(false), |v| v.is_truthy())
        }

        // Runs ``go`` with event ``ev`` (as Python has it) as a rule reads it.
        fn with_seen<T>(
            ev: &Bound<'_, PyDict>,
            go: impl FnOnce(&Seen<'_>) -> PyResult<T>,
        ) -> PyResult<T> {
            let [kind, tool, command, text, path, step] =
                ["kind", "tool", "command", "text", "path", "step"].map(|k| word(ev, k));
            let (kind, tool, command, text, path, step) =
                (kind?, tool?, command?, text?, path?, step?);
            let asked: Vec<String> = match ev.get_item("asked")? {
                Some(v) if v.is_truthy()? => v
                    .try_iter()?
                    .map(|x| x?.extract())
                    .collect::<PyResult<_>>()?,
                _ => Vec::new(),
            };
            go(&Seen {
                kind: &kind,
                tool: &tool,
                text: if command.is_empty() { &text } else { &command }.into(),
                path: &path,
                step: &step,
                asked: &asked,
                second: is(ev, "second")?,
                log: is(ev, "log")?,
                web: is(ev, "web")?,
            })
        }

        #[pyfunction]
        fn matches(py: Python<'_>, rule: Rule, ev: &Bound<'_, PyDict>) -> PyResult<bool> {
            with_seen(ev, |seen| rule.matches(py, seen))
        }

        // An entry run followed through its steps as it runs.
        #[pyclass]
        struct Follow(Place);

        #[pymethods]
        impl Follow {
            #[new]
            fn new(graph: Py<Graph>) -> Self {
                Follow(Place::new(graph.into()))
            }

            fn take(&mut self, py: Python<'_>, ev: &Bound<'_, PyDict>) -> PyResult<String> {
                let step = with_seen(ev, |seen| self.0.take(py, seen, &mut Asked::default()))?;
                Ok(step.map_or(String::new(), |s| self.0.graph.get().steps[s].clone()))
            }

            fn end(&mut self, status: &str) {
                self.0.end(status);
            }

            #[getter]
            fn current(&self) -> &str {
                self.0.current.map_or("", |s| &self.0.graph.get().steps[s])
            }

            #[getter]
            fn states(&self) -> Vec<(&str, &str)> {
                self.0
                    .graph
                    .get()
                    .steps
                    .iter()
                    .map(String::as_str)
                    .zip(self.0.states.iter().copied())
                    .collect()
            }

            #[getter]
            fn rounds(&self) -> Vec<(&str, u32)> {
                self.0
                    .graph
                    .get()
                    .steps
                    .iter()
                    .map(String::as_str)
                    .zip(self.0.rounds.iter().copied())
                    .collect()
            }
        }

        #[pyfunction]
        fn read<'py>(
            folder: PathBuf,
            since: Option<Since>,
            what: &str,
            helpers: Helpers,
            graph: &Bound<'py, PyAny>,
            said: &Bound<'py, PyAny>,
        ) -> PyResult<Bound<'py, PyDict>> {
            let want = match what {
                "events" => Want::Events(since.as_ref()),
                "newest" => Want::Newest,
                "notes" => Want::Notes,
                "now" => Want::Now,
                _ => Want::Steps,
            };
            rules::read(&folder, &want, &helpers, graph, said)
        }

        // Returns: The events before the last ``given`` of the lines ``upto`` as JSON text, cleaned by ``clean``, and how
        //   many are given now (0: all are).
        #[pyfunction]
        fn older<'py>(
            folder: PathBuf,
            before: (HashMap<String, usize>, usize),
            helpers: Helpers,
            graph: &Bound<'py, PyAny>,
            said: &Bound<'py, PyAny>,
            clean: Option<Py<Redactor>>,
        ) -> PyResult<(Bound<'py, PyBytes>, usize)> {
            let clean = clean.as_ref().map(Py::get);
            let (text, given) =
                rules::older(&folder, (&before.0, before.1), &helpers, graph, said, clean)?;
            Ok((PyBytes::new(said.py(), &text), given))
        }

        #[pyfunction]
        fn did<'py>(
            py: Python<'py>,
            folder: PathBuf,
            nodes: Vec<String>,
            most: usize,
            helpers: Helpers,
            graph: &Bound<'py, PyAny>,
            said: &Bound<'py, PyAny>,
        ) -> PyResult<Vec<Bound<'py, PyDict>>> {
            rules::did(py, &folder, &nodes, most, &helpers, graph, said)
        }

        #[pyfunction]
        fn going<'py>(
            py: Python<'py>,
            folder: PathBuf,
            helpers: Helpers,
            graph: &Bound<'py, PyAny>,
            said: &Bound<'py, PyAny>,
        ) -> PyResult<(Bound<'py, PyAny>, HashMap<String, rules::Going>)> {
            rules::going(py, &folder, &helpers, graph, said)
        }

        #[pyfunction]
        fn programs<'py>(
            py: Python<'py>,
            data: &[u8],
            step: &str,
            helpers: Helpers,
        ) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyDict>)>> {
            rules::programs(py, data, step, &helpers)
        }
    }

    #[pymodule]
    mod rows {
        use std::path::PathBuf;

        use pyo3::prelude::*;

        use crate::record::rows;

        #[pyfunction]
        fn steps(py: Python<'_>, path: PathBuf, cap: u64) -> Option<Vec<String>> {
            rows::steps(py, &path, cap)
        }
    }

    #[pymodule]
    mod target {
        use pyo3::prelude::*;

        use crate::entries::target as rules;
        use crate::{given, raised, taken};

        #[pyfunction]
        fn takes(target: String, inputs: &Bound<'_, PyAny>, pack: bool) -> PyResult<String> {
            rules::takes(target, taken(inputs)?, pack).map_err(raised)
        }

        #[pyfunction]
        fn web(word: String) -> PyResult<String> {
            rules::web(word).map_err(raised)
        }

        #[pyfunction]
        fn address(how: String, text: String) -> PyResult<String> {
            rules::address(how, text).map_err(raised)
        }

        #[pyfunction]
        fn of_step(
            step: &Bound<'_, PyAny>,
            goal: String,
            points: &Bound<'_, PyAny>,
        ) -> PyResult<String> {
            rules::of_step(taken(step)?, goal, taken(points)?).map_err(raised)
        }

        #[pyfunction]
        fn fill(
            steps: &Bound<'_, PyAny>,
            words: String,
            points: &Bound<'_, PyAny>,
        ) -> PyResult<Vec<String>> {
            rules::fill(taken(steps)?, words, taken(points)?).map_err(raised)
        }

        #[pyfunction]
        fn opened<'py>(
            py: Python<'py>,
            steps: &Bound<'py, PyAny>,
            points: &Bound<'py, PyAny>,
        ) -> PyResult<Bound<'py, PyAny>> {
            given(py, rules::opened(taken(steps)?, taken(points)?))
        }

        #[pyfunction]
        fn note(how: String, given: String, text: String, alone: bool) -> PyResult<String> {
            rules::note(how, given, text, alone).map_err(raised)
        }
    }
}
