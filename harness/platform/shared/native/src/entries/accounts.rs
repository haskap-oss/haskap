// harness/platform/shared/native/src/entries/accounts.rs
// Purpose: How the person's accounts for outside services stand, for their pages, each entry's Setup and every card of
//   the Catalog: what is saved of each, never a secret itself.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/accounts.py.

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use crate::data::{Any, Dict, items};
use crate::py::Text;

// One field of an account (harness.entries.accounts.Field) and what is saved for it (None: nothing, or an empty text).
struct Field<'py> {
    of: Any<'py>,
    env: Any<'py>,
    required: bool,
    allows: bool,
    saved: Option<Any<'py>>,
}

// Returns: What the page shows of secret ``value``: its last four characters, of a long one.
fn masked(value: &Any<'_>) -> PyResult<Text> {
    let text = value.cast::<PyString>()?;
    let mut out = Text::from("…");
    if text.len()? >= 12 {
        out.push(
            text.get_item(pyo3::types::PySlice::new(value.py(), -4, isize::MAX, 1))?
                .extract::<Text>()?,
        );
    }
    Ok(out)
}

// Returns: The names in ``value``, a list a person wrote with commas.
fn names(value: &Any<'_>) -> PyResult<Vec<Text>> {
    let text: Text = value.str()?.extract()?;
    let parts = text.as_ref().split(|b| *b == b',');
    let parts = parts.map(|p| Text::part(p).trimmed());
    Ok(parts.filter(|p| !p.is_empty()).collect())
}

// Returns: ``float(value or 0)``, 0.0 for what is no number.
fn number(value: Option<&Any<'_>>) -> PyResult<f64> {
    use pyo3::exceptions::{PyTypeError, PyValueError};
    let Some(value) = value else { return Ok(0.0) };
    let made = value
        .py()
        .get_type::<pyo3::types::PyFloat>()
        .call1((value,));
    match made.and_then(|n| n.extract()) {
        Err(e)
            if e.is_instance_of::<PyValueError>(value.py())
                || e.is_instance_of::<PyTypeError>(value.py()) =>
        {
            Ok(0.0)
        }
        made => made,
    }
}

fn is(of: &Any<'_>, name: &Bound<'_, PyString>) -> PyResult<bool> {
    of.getattr(name)?.is_truthy()
}

// Returns: The row of account ``a`` of which ``mine`` is saved, ``entries`` can use it. ``certificate(id, mine)`` says
//   how its server's certificate stands.
fn row<'py>(
    a: &Any<'py>,
    mine: &Dict<'py>,
    entries: Any<'py>,
    certificate: &Any<'py>,
) -> PyResult<Dict<'py>> {
    let py = a.py();
    let saved = |key: &Any<'py>| -> PyResult<Option<Any<'py>>> {
        let held = mine.get_item(key)?;
        Ok(match held {
            Some(value) if value.is_truthy()? => Some(value),
            _ => None,
        })
    };
    let mut fields = Vec::new();
    for of in items(&a.getattr(intern!(py, "fields"))?)? {
        let env = of.getattr(intern!(py, "env"))?;
        fields.push(Field {
            required: is(&of, intern!(py, "required"))?,
            allows: is(&of, intern!(py, "allows"))?,
            saved: saved(&env)?,
            of,
            env,
        });
    }
    let oauth = a.getattr(intern!(py, "oauth"))?;
    let token = match oauth.is_none() {
        true => None,
        false => Some(oauth.getattr(intern!(py, "token_env"))?),
    };
    let shown = PyList::empty(py);
    for f in &fields {
        if let Some(token) = &token
            && f.env.eq(token)?
        {
            continue;
        }
        if is(&f.of, intern!(py, "from_afar"))? && !f.of.call_method0("asked")?.is_truthy()? {
            continue;
        }
        let secret = f.of.getattr(intern!(py, "secret"))?;
        let one = PyDict::new(py);
        one.set_item(intern!(py, "env"), &f.env)?;
        one.set_item(intern!(py, "label"), f.of.getattr(intern!(py, "label"))?)?;
        one.set_item(intern!(py, "secret"), &secret)?;
        one.set_item(intern!(py, "file"), f.of.getattr(intern!(py, "file"))?)?;
        let required = f.of.getattr(intern!(py, "required"))?;
        one.set_item(intern!(py, "required"), required)?;
        one.set_item(intern!(py, "allows"), f.of.getattr(intern!(py, "allows"))?)?;
        one.set_item(intern!(py, "set"), f.saved.is_some())?;
        match &f.saved {
            None => one.set_item(intern!(py, "masked"), intern!(py, ""))?,
            Some(value) if secret.is_truthy()? => {
                one.set_item(intern!(py, "masked"), masked(value)?)?
            }
            Some(value) => one.set_item(intern!(py, "masked"), value)?,
        }
        shown.append(one)?;
    }
    let lacks =
        |of: &dyn Fn(&Field<'py>) -> bool| fields.iter().any(|f| of(f) && f.saved.is_none());
    let mut who = Vec::new();
    for f in fields.iter().filter(|f| f.allows) {
        if let Some(value) = &f.saved {
            who.extend(names(value)?);
        }
    }
    let out = PyDict::new(py);
    let id = a.getattr(intern!(py, "id"))?;
    out.set_item(intern!(py, "id"), &id)?;
    out.set_item(intern!(py, "name"), a.getattr(intern!(py, "name"))?)?;
    out.set_item(intern!(py, "what"), a.getattr(intern!(py, "what"))?)?;
    out.set_item(intern!(py, "url"), a.getattr(intern!(py, "url"))?)?;
    let steps = a.getattr(intern!(py, "steps"))?;
    out.set_item(intern!(py, "steps"), PyList::new(py, items(&steps)?)?)?;
    out.set_item(intern!(py, "billed"), a.getattr(intern!(py, "billed"))?)?;
    out.set_item(intern!(py, "connected"), !lacks(&|f| f.required))?;
    let needs_who = fields.iter().any(|f| f.allows)
        && !lacks(&|f| f.required && !f.allows)
        && lacks(&|f| f.allows);
    out.set_item(intern!(py, "needs_who"), needs_who)?;
    out.set_item(intern!(py, "who"), who)?;
    out.set_item(intern!(py, "oauth"), token.is_some())?;
    let at = intern!(py, "signed_in_at");
    match token {
        None => out.set_item(at, 0)?,
        Some(_) => {
            let when = saved(intern!(py, "_oauth_signed_in").as_any())?;
            out.set_item(at, number(when.as_ref())?)?;
        }
    }
    out.set_item(intern!(py, "fields"), shown)?;
    out.set_item(intern!(py, "entries"), entries)?;
    let certificate = certificate.call1((id, mine))?;
    out.set_item(intern!(py, "certificate"), certificate)?;
    Ok(out)
}

#[pymodule(submodule, name = "accounts")]
pub mod part {
    use super::*;

    // Returns: The row (harness.entries.accounts.status) of each of ``accounts``. ``saved``: {its id: {variable: value}};
    //   ``users``: {its id: the entries that can use it}.
    #[pyfunction]
    fn rows<'py>(
        accounts: Vec<Any<'py>>,
        saved: &Dict<'py>,
        users: &Dict<'py>,
        certificate: &Any<'py>,
    ) -> PyResult<Vec<Dict<'py>>> {
        let py = saved.py();
        let one = |a: &Any<'py>| {
            let id = a.getattr(intern!(py, "id"))?;
            let mine = match saved.get_item(&id)? {
                Some(mine) => mine.cast_into()?,
                None => PyDict::new(py),
            };
            let entries = match users.get_item(&id)? {
                Some(entries) => entries,
                None => PyList::empty(py).into_any(),
            };
            row(a, &mine, entries, certificate)
        };
        accounts.iter().map(one).collect()
    }

    // Returns: How an entry uses the accounts ``declared`` (their ids), those it needs first: each one's row of ``rows``
    //   with whether it needs it ("required") and what for ("why"), as ``uses`` says ({id: AccountUse}, or None).
    #[pyfunction]
    fn uses<'py>(
        rows: Vec<Dict<'py>>,
        declared: Vec<Any<'py>>,
        uses: Option<&Any<'py>>,
    ) -> PyResult<Vec<Dict<'py>>> {
        let Some(py) = rows.first().map(|r| r.py()) else {
            return Ok(vec![]);
        };
        let by_id = PyDict::new(py);
        for row in &rows {
            by_id.set_item(row.get_item(intern!(py, "id"))?, row)?;
        }
        let uses = uses.map(|u| u.cast::<PyDict>()).transpose()?;
        let (mut needed, mut others) = (vec![], vec![]);
        for id in &declared {
            let Some(row) = by_id.get_item(id)? else {
                continue;
            };
            let row = row.cast_into::<PyDict>()?.copy()?;
            let told = uses.map_or(Ok(None), |u| u.get_item(id))?;
            let told = told.filter(|t| !t.is_none());
            let (mut required, mut why) = (false, None);
            if let Some(told) = told {
                required = is(&told, intern!(py, "required"))?;
                why = Some(told.getattr(intern!(py, "why"))?)
                    .filter(|w| w.is_truthy().unwrap_or(false));
            }
            row.set_item(intern!(py, "required"), required)?;
            let why = match why {
                Some(why) => Some(why),
                None => row.get_item(intern!(py, "what"))?,
            };
            row.set_item(intern!(py, "why"), why)?;
            if required { &mut needed } else { &mut others }.push(row);
        }
        needed.extend(others);
        Ok(needed)
    }
}
