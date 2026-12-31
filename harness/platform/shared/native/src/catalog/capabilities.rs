// harness/platform/shared/native/src/catalog/capabilities.rs
// Purpose: The models Haskap knows (models.yaml's, with what the connections' own clients list) and what
//   each can do on each connection: which figure stands, in the order harness/catalog/capabilities.py
//   says, and where it came from. The table is held here, and read as it is: a copy is made only for who
//   asks for one.
// Used by: harness/catalog/capabilities.py; providers/availability.rs (a model on a connection).

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyInt, PyTuple};

use crate::data::{Any, Dict, as_dict, call, dict, dict_at, items_at, quiet, some, string, whole};
use crate::providers::client_models::{Lists, reporter};
use crate::py::Text;

// The figures of a model that a client may report, Haskap may have noted, and models.dev may have.
const FIGURES: [&str; 2] = ["context", "max_output"];
// Where a figure came from, and the standings the rules here name (capabilities.py's words).
pub const CLIENT: &str = "client";
const NOTES: &str = "haskap";
const MODELS_DEV: &str = "models.dev";
const REPORTED: &str = "reported";
const UNKNOWN: &str = "unknown";

// Every model's record, by its reference and in the file's order, and the connections each is served on.
#[pyclass(frozen)]
pub struct Table {
    models: Py<PyDict>,
    order: Vec<(Text, Vec<Text>)>,
}

// Returns: The connections a record says its model is served on.
fn served(record: &Dict<'_>) -> PyResult<Vec<Text>> {
    let on = dict_at(record, "served_on")?;
    on.keys().iter().map(|k| string(&k)).collect()
}

#[pymethods]
impl Table {
    // Inputs: raw is models.yaml as read; added what the connections' clients list besides
    //   (harness.providers.client_models.additions): a record of a model the file has not, or only where
    //   else one it has is served.
    // Errors: ValueError for a record that is no mapping.
    #[new]
    fn new(raw: &Bound<'_, PyDict>, added: &Bound<'_, PyDict>) -> PyResult<Table> {
        let py = raw.py();
        let models = PyDict::new(py);
        for (name, record) in dict_at(raw, "models")? {
            let name = string(&name)?;
            let Some(record) = as_dict(&record) else {
                let kind = record.get_type().name()?;
                let mut why = Text::from("harness/catalog/models.yaml: models.");
                why.push(&name);
                why.push(" must be a mapping (caps, max_output, ...), not ");
                why.push(kind.to_str()?);
                return Err(PyValueError::new_err(why));
            };
            models.set_item(name, record.copy()?)?;
        }
        for (name, more) in added {
            let more = more.cast_into::<PyDict>()?;
            let on = dict_at(&more, "served_on")?.copy()?;
            let record = match models.get_item(&name)? {
                None => more.copy()?,
                Some(had) => {
                    let had = had.cast_into::<PyDict>()?;
                    let all = dict_at(&had, "served_on")?.copy()?;
                    all.update(on.as_mapping())?;
                    had.set_item("served_on", all)?;
                    continue;
                }
            };
            record.set_item("served_on", on)?;
            models.set_item(name, record)?;
        }
        let order = models
            .iter()
            .map(|(name, r)| Ok((string(&name)?, served(r.cast::<PyDict>()?)?)))
            .collect::<PyResult<_>>()?;
        Ok(Table {
            models: models.unbind(),
            order,
        })
    }

    // Returns: Every record, each a copy of its own.
    fn all<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let out = PyDict::new(py);
        for (name, record) in self.models.bind(py) {
            out.set_item(name, record.cast::<PyDict>()?.copy()?)?;
        }
        Ok(out)
    }

    // Returns: The record of ``name``, or None. It is the held one: only to be read.
    pub fn record<'py>(&self, name: &Bound<'py, PyAny>) -> PyResult<Option<Any<'py>>> {
        self.models.bind(name.py()).get_item(name)
    }

    // Returns: The references served on ``route``, in the file's order.
    pub fn on(&self, route: Text) -> Vec<Text> {
        let served = |on: &Vec<Text>| on.contains(&route);
        let all = self.order.iter().filter(|(_, on)| served(on));
        all.map(|(name, _)| name.clone()).collect()
    }

    // Returns: What ``model`` (a reference, or a model's bare id) can do on ``route``, as the values of a
    //   harness.catalog.capabilities.Capability; None when it is not served there.
    fn capability<'py>(
        &self,
        route: Text,
        model: Text,
        py: Python<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let Some(got) = self.figures(py, &route, &model, lists(py)?.as_ref())? else {
            return Ok(None);
        };
        Ok(Some(got.values(&route)?))
    }
}

// Returns: What the connections' clients listed (harness/providers/client_models.py _lists), None where
//   that cannot be read (a sandbox).
pub fn lists(py: Python<'_>) -> PyResult<Option<Bound<'_, Lists>>> {
    let held = quiet(
        py,
        call(py, "harness.providers.client_models", "_lists", ()),
    )?;
    Ok(held.map(|l| l.cast_into()).transpose()?)
}

// What one model can do on one connection.
pub struct Figures<'py> {
    pub name: Text,
    pub record: Dict<'py>,
    over: Dict<'py>,
    status: Dict<'py>,
    pub plan_context: Dict<'py>,
    // The window and the output limit, each with where it came from.
    figures: [Option<(Any<'py>, &'static str)>; 2],
    by: Option<Any<'py>>,
}

impl Table {
    // Returns: The reference of ``model`` as served on ``route``, or None.
    fn reference(&self, py: Python<'_>, route: &Text, model: &Text) -> PyResult<Option<Text>> {
        if self.models.bind(py).contains(model)? {
            return Ok(Some(model.clone()));
        }
        let bare = |name: &Text| {
            let b = name.as_ref();
            let cut = b.iter().position(|c| *c == b'/').map_or(0, |i| i + 1);
            b[cut..] == *model.as_ref()
        };
        let hit = |(name, on): &&(Text, Vec<Text>)| bare(name) && on.contains(route);
        Ok(self.order.iter().find(hit).map(|(name, _)| name.clone()))
    }

    // Returns: What ``model`` can do on ``route`` (its own record with what the connection's says
    //   otherwise), or None when it is not served there. ``lists``: what the connections' clients listed.
    pub fn figures<'py>(
        &self,
        py: Python<'py>,
        route: &Text,
        model: &Text,
        lists: Option<&Bound<'py, Lists>>,
    ) -> PyResult<Option<Figures<'py>>> {
        let Some(name) = self.reference(py, route, model)? else {
            return Ok(None);
        };
        let Some(record) = self.models.bind(py).get_item(&name)? else {
            return Ok(None);
        };
        let record = record.cast_into::<PyDict>()?;
        if !dict_at(&record, "served_on")?.contains(route)? {
            return Ok(None);
        }
        let over = dict_at(&dict_at(&record, "served_on")?, route)?;
        let status = dict_at(&record, "status")?.copy()?;
        status.update(dict_at(&over, "status")?.as_mapping())?;
        let plan_context = dict_at(&dict_at(&record, "plan_context")?, route)?;
        let mut out = Figures {
            name,
            record,
            over,
            status,
            plan_context,
            figures: [None, None],
            by: None,
        };
        out.fill(py, route, lists)?;
        Ok(Some(out))
    }
}

impl<'py> Figures<'py> {
    // Returns: What the connection's record says of ``key`` when it says so, else the model's.
    fn pick(&self, key: &str) -> PyResult<Option<Any<'py>>> {
        if self.over.contains(key)? {
            return self.over.get_item(key);
        }
        self.record.get_item(key)
    }

    // Finds each figure in its order: the client's report for this account, Haskap's notes, the models.dev
    // snapshot (not for one the notes mark unknown). A model only a client listed has no notes of Haskap's:
    // its record's figures are the snapshot's.
    fn fill(
        &mut self,
        py: Python<'py>,
        route: &Text,
        lists: Option<&Bound<'py, Lists>>,
    ) -> PyResult<()> {
        let told = lists.map(|l| l.get().limits(py, route.clone(), self.name.clone()));
        let told = match told {
            Some(told) => quiet(py, told)?,
            None => None,
        };
        let told = told.unwrap_or_else(|| PyDict::new(py));
        let mut snapshot: Option<Dict<'py>> = None;
        for (i, figure) in FIGURES.into_iter().enumerate() {
            if let Some(n) = some(&told, figure)? {
                let n = py.get_type::<PyInt>().call1((n,))?;
                self.figures[i] = Some((n, CLIENT));
                self.status.set_item(figure, REPORTED)?;
                let name = route.into_bound_py_any(py)?;
                self.by = Some(reporter(py, route.clone(), name)?);
                continue;
            }
            if let Some(n) = whole(self.pick(figure)?) {
                let listed = some(&self.record, "listed")?.is_some();
                self.figures[i] = Some((n, if listed { MODELS_DEV } else { NOTES }));
                continue;
            }
            if self
                .status
                .get_item(figure)?
                .is_some_and(|s| crate::data::is(&s, UNKNOWN))
            {
                continue;
            }
            if snapshot.is_none() {
                let got = call(py, "harness.providers.models_dev", "facts", (&self.name,));
                snapshot = quiet(py, got)?.and_then(|d| as_dict(&d));
            }
            let known = snapshot.get_or_insert_with(|| PyDict::new(py));
            if let Some(n) = whole(some(known, figure)?) {
                self.figures[i] = Some((n, MODELS_DEV));
            }
        }
        Ok(())
    }

    // Returns: The window, and whether the connection's own client reported it.
    pub fn context(&self) -> (Option<&Any<'py>>, bool) {
        match &self.figures[0] {
            None => (None, false),
            Some((n, from)) => (Some(n), *from == CLIENT),
        }
    }

    // Returns: Who reported the figures that a client did ("" for none).
    pub fn by(&self) -> PyResult<Text> {
        self.by
            .as_ref()
            .map_or_else(|| Ok(Text::default()), crate::data::text)
    }

    // Returns: The largest window any tier or setting of the connection is recorded to reach.
    fn context_max(&self) -> PyResult<Option<Any<'py>>> {
        if let Some(n) = whole(self.pick("context_max")?)
            && n.is_truthy()?
        {
            return Ok(Some(n));
        }
        let mut most: Option<Any<'py>> = None;
        let mut add = |n: Any<'py>| -> PyResult<()> {
            if most.as_ref().map_or(Ok(true), |m| n.gt(m))? {
                most = Some(n);
            }
            Ok(())
        };
        for steps in self
            .plan_context
            .values()
            .iter()
            .filter_map(|s| as_dict(&s))
        {
            for size in steps.values() {
                if size.is_instance_of::<PyInt>() {
                    add(size)?;
                }
            }
        }
        if let Some((n, _)) = &self.figures[0]
            && n.is_truthy()?
        {
            add(n.clone())?;
        }
        Ok(most)
    }

    // Returns: All of it, as the values of a harness.catalog.capabilities.Capability.
    fn values(&self, route: &Text) -> PyResult<Dict<'py>> {
        let py = self.record.py();
        let from = PyDict::new(py);
        for (figure, found) in FIGURES.into_iter().zip(&self.figures) {
            if let Some((_, place)) = found {
                from.set_item(figure, place)?;
            }
        }
        let texts = |all: Vec<Any<'py>>| all.iter().map(string).collect::<PyResult<Vec<Text>>>();
        let mut sources = texts(items_at(&self.over, "sources")?)?;
        if sources.is_empty()
            && let Some(one) = some(&self.record, "source")?
        {
            sources.push(string(&one)?);
        }
        let tiers = PyDict::new(py);
        for (ladder, steps) in &self.plan_context {
            if let Some(steps) = as_dict(&steps) {
                tiers.set_item(string(&ladder)?, steps.copy()?)?;
            }
        }
        let status = PyDict::new(py);
        for (figure, standing) in &self.status {
            status.set_item(string(&figure)?, string(&standing)?)?;
        }
        let name = match some(&self.record, "name")? {
            Some(name) => string(&name)?,
            None => self.name.clone(),
        };
        let reasoning = match self.pick("reasoning")? {
            Some(r) if r.is_truthy()? => string(&r)?,
            _ => UNKNOWN.into(),
        };
        let figure = |i: usize| self.figures[i].as_ref().map(|(n, _)| n);
        Ok(dict!(py, {
            "route" => route,
            "ref" => &self.name,
            "name" => name,
            "caps" => PyFrozenSet::new(py, texts(items_at(&self.record, "caps")?)?)?,
            "context" => figure(0),
            "context_max" => self.context_max()?,
            "max_input" => whole(self.pick("max_input")?),
            "max_output" => figure(1),
            "reasoning" => reasoning,
            "large_window" => crate::data::text_at(&self.over, "large_window")?,
            "plan_context" => tiers,
            "status" => status,
            "sources" => PyTuple::new(py, sources)?,
            "limit_source" => from,
            "reported_by" => self.by()?.into_bound_py_any(py)?,
        }))
    }
}

// What harness/catalog/capabilities.py calls.
#[pymodule(name = "capabilities")]
pub mod part {
    #[pymodule_export]
    use super::Table;
}
