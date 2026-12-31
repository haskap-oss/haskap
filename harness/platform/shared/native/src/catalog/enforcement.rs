// harness/platform/shared/native/src/catalog/enforcement.rs
// Purpose: Fills the model tables of harness/catalog/enforcement.py (what each model records, the
//   membership tiers of each connection, the sources) from models.yaml and what the connections' clients
//   list.
// Used by: harness/catalog/enforcement.py.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

use crate::data::{Dict, as_dict, dict_at, items, some, string, text};

// Returns: ``raw``'s models with ``added``'s: a model the file has is served on the added connections too.
fn merged<'py>(raw: &Dict<'py>, added: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = dict_at(raw, "models")?.copy()?;
    for (name, more) in added {
        let Some(had) = out.get_item(&name)?.and_then(|h| as_dict(&h)) else {
            out.set_item(name, more)?;
            continue;
        };
        let had = had.copy()?;
        let on = dict_at(&had, "served_on")?.copy()?;
        on.update(dict_at(&more.cast_into::<PyDict>()?, "served_on")?.as_mapping())?;
        had.set_item("served_on", on)?;
        out.set_item(name, had)?;
    }
    Ok(out)
}

// Fills ``caps`` ({model: capabilities}), ``info`` ({model: its record}), ``sources``, ``plans``
//   ({connection: {ladder: tiers}}) and ``entry`` ({connection: {ladder: its lowest tier}}).
#[pyfunction]
fn fill(
    raw: &Bound<'_, PyDict>,
    added: &Bound<'_, PyDict>,
    caps: &Bound<'_, PyDict>,
    info: &Bound<'_, PyDict>,
    sources: &Bound<'_, PyDict>,
    plans: &Bound<'_, PyDict>,
    entry: &Bound<'_, PyDict>,
) -> PyResult<()> {
    let py = raw.py();
    for (name, source) in dict_at(raw, "sources")? {
        sources.set_item(string(&name)?, string(&source)?)?;
    }
    for (route, ladders) in dict_at(raw, "plans")? {
        let Some(ladders) = as_dict(&ladders) else {
            continue;
        };
        let known = PyDict::new(py);
        for (ladder, tiers) in ladders {
            if tiers.is_instance_of::<PyList>() {
                let tiers = items(&tiers)?;
                let tiers = tiers.iter().map(string).collect::<PyResult<Vec<_>>>()?;
                known.set_item(string(&ladder)?, PyTuple::new(py, tiers)?)?;
            }
        }
        plans.set_item(string(&route)?, known)?;
    }
    for (route, lowest) in dict_at(raw, "plan_entry")? {
        let Some(lowest) = as_dict(&lowest) else {
            continue;
        };
        let known = PyDict::new(py);
        for (ladder, tier) in lowest {
            if tier.is_truthy()? {
                known.set_item(string(&ladder)?, text(&tier)?)?;
            }
        }
        entry.set_item(string(&route)?, known)?;
    }
    for (name, record) in merged(raw, added)? {
        let (record, can) = match as_dict(&record) {
            Some(record) => {
                let can = some(&record, "caps")?;
                (
                    record.copy()?,
                    can.map_or_else(|| Ok(Vec::new()), |c| items(&c))?,
                )
            }
            None => (PyDict::new(py), items(&record)?),
        };
        let can = PyTuple::new(py, can)?;
        record.set_item("caps", &can)?;
        let name = string(&name)?;
        info.set_item(&name, record)?;
        caps.set_item(name, can)?;
    }
    Ok(())
}

// What harness/catalog/enforcement.py calls.
#[pymodule(name = "enforcement")]
pub mod part {
    #[pymodule_export]
    use super::fill;
}
