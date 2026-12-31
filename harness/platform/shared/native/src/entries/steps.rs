// harness/platform/shared/native/src/entries/steps.rs
// Purpose: A step of one entry run's own graph, followed live: which rule of its manifest names a
//   signal, and where the run then is among its steps. Each signal moves the run to its step
//   (working); the step before it is then done; when the entry ends, its last step is done (or failed,
//   stopped) and a step it never reached says so.
//   A rule's patterns are Python's (an adapter's author writes them), so Python matches them.
// Used by: entries/signals.rs, lib.rs (harness/entries/signals.py: StepMap, matches).

use std::borrow::Cow;
use std::collections::HashSet;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use pyo3::prelude::*;
use pyo3::types::PyString;

// One rule, as harness.entries.signals.Rule declares it.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub struct Rule {
    step: String,
    model: bool,
    second: bool,
    after: String,
    tool: Vec<String>,
    // The ``search`` of its compiled pattern, or None.
    command: Option<Py<PyAny>>,
    log: Option<Py<PyAny>>,
    output: String,
    web: bool,
    told: bool,
    asks: bool,
    unseen: bool,
}

// A graph as its manifest draws it: its rows of (step, kind), and its edges (from, to, whether it goes back).
type Drawn = (Vec<Vec<(String, String)>>, Vec<(String, Vec<String>, bool)>);

// An entry point's graph with its rules, made ready to follow runs through.
#[pyclass(frozen)]
pub struct Graph {
    // Tells this graph from any other made since Haskap started.
    pub id: u64,
    pub steps: Vec<String>,
    rules: Vec<Rule>,
    // The step of each rule, where the graph has it, and of its ``after``.
    goes: Vec<Option<usize>>,
    after: Vec<Option<usize>>,
    // The steps that come after each step (its moves back left out).
    onward: Vec<HashSet<usize>>,
    // Its first agent step, else its first step; and whether what no rule names goes there at first.
    first: usize,
    opens: bool,
}

// Returns: The step a signal with no rule goes to at first: its first agent step, else its first.
fn first_of(rows: &[Vec<(String, String)>]) -> Option<&String> {
    let mut all = rows.iter().flatten();
    all.clone()
        .find(|(_, kind)| kind == "agent")
        .or_else(|| all.next())
        .map(|(id, _)| id)
}

#[pymethods]
impl Graph {
    #[new]
    fn new(drawn: Drawn, steps: Vec<String>, rules: Vec<Rule>) -> PyResult<Self> {
        static MADE: AtomicU64 = AtomicU64::new(1);
        let (rows, edges) = drawn;
        let place = |id: &str| steps.iter().position(|s| s == id);
        let first = first_of(&rows).and_then(|id| place(id));
        let first =
            first.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("a graph has no steps"))?;
        let agent = rows
            .iter()
            .flatten()
            .any(|(id, kind)| *id == steps[first] && kind == "agent");
        let opens = agent || rules.iter().all(|r| r.step != steps[first]);
        let forth: Vec<_> = edges.iter().filter(|(_, _, back)| !back).collect();
        let row = |id: &String| rows.iter().position(|r| r.iter().any(|(s, _)| s == id));
        let onward = steps.iter().map(|from| {
            if forth.is_empty() {
                return (0..steps.len())
                    .filter(|i| row(&steps[*i]) > row(from))
                    .collect();
            }
            let (mut seen, mut left) = (HashSet::new(), vec![from.as_str()]);
            while let Some(x) = left.pop() {
                for to in forth
                    .iter()
                    .filter(|(f, _, _)| f == x)
                    .flat_map(|(_, to, _)| to)
                {
                    if seen.insert(to.as_str()) {
                        left.push(to);
                    }
                }
            }
            seen.into_iter().filter_map(place).collect()
        });
        let onward = onward.collect();
        Ok(Graph {
            id: MADE.fetch_add(1, Ordering::Relaxed),
            goes: rules.iter().map(|r| place(&r.step)).collect(),
            after: rules.iter().map(|r| place(&r.after)).collect(),
            onward,
            first,
            opens,
            rules,
            steps,
        })
    }
}

// What a rule reads of a signal.
#[derive(Default)]
pub struct Seen<'a> {
    pub kind: &'a str,
    pub tool: &'a str,
    // Its command, else its words.
    pub text: Cow<'a, str>,
    pub path: &'a str,
    // The step its host agent said it begins.
    pub step: &'a str,
    // The steps whose instructions a model request had.
    pub asked: &'a [String],
    pub second: bool,
    pub log: bool,
    pub web: bool,
}

// What is known of whether each rule of graph ``of`` matches one signal, kept so that Python is asked
// once: 0 is not asked yet, 1 no, 2 yes.
#[derive(Default)]
pub struct Asked {
    of: u64,
    said: Box<[u8]>,
}

// Returns: Whether ``names`` (each a name, or a name's beginning and "*") name ``tool``.
fn names_tool(names: &[String], tool: &str) -> bool {
    let tool = tool.to_lowercase();
    names.iter().any(|n| {
        tool == n.to_lowercase()
            || n.strip_suffix('*')
                .is_some_and(|n| tool.starts_with(&n.to_lowercase()))
    })
}

// Returns: Whether pattern ``search`` is in ``text``.
fn found(py: Python<'_>, search: &Py<PyAny>, text: &str) -> PyResult<bool> {
    Ok(!search.bind(py).call1((PyString::new(py, text),))?.is_none())
}

impl Rule {
    // Returns: Whether it names signal ``ev``.
    pub fn matches(&self, py: Python<'_>, ev: &Seen<'_>) -> PyResult<bool> {
        Ok(match ev.kind {
            "told" => self.told && ev.step == self.step,
            "model" if self.asks => ev.asked.contains(&self.step),
            "model" => self.model && (!self.second || ev.second),
            "file" => {
                let bare = ev.path.strip_prefix("outputs/").unwrap_or(ev.path);
                let fits = |path: &str| -> PyResult<bool> {
                    py.import("fnmatch")?
                        .call_method1("fnmatch", (path, &self.output))?
                        .extract()
                };
                !self.output.is_empty() && (fits(bare)? || fits(ev.path)?)
            }
            _ if ev.web && self.web => true,
            "tool" if ev.log => match &self.log {
                Some(log) => found(py, log, &ev.text)?,
                None => false,
            },
            "tool" | "command" => {
                !ev.tool.is_empty() && names_tool(&self.tool, ev.tool)
                    || match &self.command {
                        Some(command) if !ev.text.is_empty() => found(py, command, &ev.text)?,
                        _ => false,
                    }
            }
            _ => false,
        })
    }
}

impl Graph {
    // Returns: Whether rule ``i`` names ``ev``, asked of Python at most once for one ``asked``.
    fn names(&self, py: Python<'_>, i: usize, ev: &Seen<'_>, asked: &mut Asked) -> PyResult<bool> {
        if ev.kind == "model" || ev.kind == "told" {
            return self.rules[i].matches(py, ev);
        }
        if asked.of != self.id {
            *asked = Asked {
                of: self.id,
                said: vec![0; self.rules.len()].into(),
            };
        }
        if asked.said[i] == 0 {
            asked.said[i] = 1 + u8::from(self.rules[i].matches(py, ev)?);
        }
        Ok(asked.said[i] == 2)
    }
}

// Where one entry run is among its steps.
pub struct Place {
    pub graph: Arc<Py<Graph>>,
    pub states: Vec<&'static str>,
    pub rounds: Vec<u32>,
    pub current: Option<usize>,
    told: bool,
}

impl Place {
    pub fn new(graph: Arc<Py<Graph>>) -> Self {
        let n = graph.get().steps.len();
        Place {
            graph,
            states: vec!["planned"; n],
            rounds: vec![0; n],
            current: None,
            told: false,
        }
    }

    // Begins ``step``. Of the steps working, those it follows are done, and so are those it goes back
    //   before; one beside it (neither after the other) works on when ``beside``.
    fn begin(&mut self, step: usize, beside: bool) {
        let onward = &self.graph.get().onward;
        for s in 0..self.states.len() {
            let apart = beside && !onward[s].contains(&step) && !onward[step].contains(&s);
            if self.states[s] == "working" && s != step && !apart {
                self.states[s] = "completed";
            }
        }
        if self.states[step] == "completed" {
            self.rounds[step] += 1;
        }
        self.states[step] = "working";
        self.current = Some(step);
    }

    // Returns: The step signal ``ev`` goes to (the run is there now); None before the first is seen.
    pub fn take(
        &mut self,
        py: Python<'_>,
        ev: &Seen<'_>,
        asked: &mut Asked,
    ) -> PyResult<Option<usize>> {
        self.told = self.told || ev.kind == "told";
        let graph = self.graph.clone();
        let g = graph.get();
        let mut rule = None;
        for i in 0..g.rules.len() {
            let waits = !g.rules[i].after.is_empty()
                && g.after[i].is_none_or(|a| self.states[a] == "planned");
            if !waits && g.names(py, i, ev, asked)? {
                rule = Some(i);
                break;
            }
        }
        let step = rule
            .and_then(|i| g.goes[i])
            .or(self.current)
            .or(g.opens.then_some(g.first));
        if let Some(step) = step
            && (Some(step) != self.current || self.states[step] != "working")
        {
            self.begin(
                step,
                rule.is_some_and(|i| g.rules[i].told || g.rules[i].asks),
            );
        }
        Ok(step)
    }

    // The entry ended with ``status`` (completed, failed or stopped).
    pub fn end(&mut self, status: &str) {
        let graph = self.graph.clone();
        let g = graph.get();
        if self.current.is_none() && status != "completed" {
            // (It ended before anything showed a step: at its first.)
            self.states[g.first] = "working";
        }
        // (A step only its host agent can say it is at counts as seen when it said any.)
        let shown = |s: usize| {
            (0..g.rules.len()).any(|i| {
                g.goes[i] == Some(s) && !g.rules[i].unseen && (!g.rules[i].told || self.told)
            })
        };
        let after = (0..self.states.len()).map(|s| match (self.states[s], status) {
            ("working", "completed") => "completed",
            ("working", "failed") => "failed",
            ("working", _) => "stopped",
            ("planned", _) => {
                if shown(s) {
                    "not_reached"
                } else {
                    "not_seen"
                }
            }
            (other, _) => other,
        });
        let after = after.collect();
        self.states = after;
    }
}
