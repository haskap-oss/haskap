// harness/platform/shared/native/src/providers/permissions.rs
// Purpose: What providers.json says of each connection (its switch, its Disconnect marker, its generation and the
//   credentials a Disconnect revoked), and that file as it reads after each change. Whatever is damaged in it reads as
//   off or disconnected: a damaged value never turns a connection on. (The file is read and written in Python.)
// Used by: harness/providers/accounts.py.

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

use crate::data::{Any, Dict, as_dict, dict, string};
use crate::py::Text;

// The file as read, with what asks it knows of the connections.
#[pyclass(frozen)]
struct Permissions {
    data: Py<PyDict>,
    // The connections there are, by id.
    known: Py<PyAny>,
    // The revoked fingerprints kept of one connection, at most.
    keep: usize,
}

// Returns: Whether ``v`` is a whole number (true and false are none).
fn whole(v: &Any<'_>) -> bool {
    v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>()
}

// Returns: Python's ``int(time.time())``.
fn seconds(py: Python<'_>) -> PyResult<Any<'_>> {
    let now = py.import("time")?.call_method0("time")?;
    py.get_type::<PyInt>().call1((now,))
}

impl Permissions {
    fn data<'py>(&self, py: Python<'py>) -> &Dict<'py> {
        self.data.bind(py)
    }

    // Returns: {connection: ``value``} for every connection there is.
    fn all<'py>(&self, py: Python<'py>, value: impl IntoPyObject<'py>) -> PyResult<Dict<'py>> {
        let (out, value) = (PyDict::new(py), value.into_bound_py_any(py)?);
        for id in self.known.bind(py).try_iter()? {
            out.set_item(id?, &value)?;
        }
        Ok(out)
    }

    // Returns: A copy of what the file has under ``key`` when that is an object, else ``other``.
    fn part<'py>(
        &self,
        py: Python<'py>,
        key: &str,
        other: impl FnOnce() -> PyResult<Dict<'py>>,
    ) -> PyResult<Dict<'py>> {
        match self.data(py).get_item(key)?.and_then(|v| as_dict(&v)) {
            Some(had) => had.copy(),
            None => other(),
        }
    }

    // Returns: The file with ``changes`` instead of what it had for their keys, and without its version.
    fn with<'py>(&self, py: Python<'py>, changes: Dict<'py>) -> PyResult<Dict<'py>> {
        let out = self.data(py).copy()?;
        if out.contains("version")? {
            out.del_item("version")?;
        }
        out.update(changes.as_mapping())?;
        Ok(out)
    }

    // Returns: The generations a write of one starts from: one that is no object is written as every connection
    //   damaged, so writing one connection's never makes another read as 0 again.
    fn generations<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        self.part(py, "generation", || {
            if self.data(py).contains("generation")? {
                self.all(py, py.None())
            } else {
                Ok(PyDict::new(py))
            }
        })
    }

    // Returns: ``id``'s generation: 0 when the file has none, None when it has one that is no whole number of 0 or more.
    fn sound<'py>(&self, id: &Any<'py>) -> PyResult<Option<Any<'py>>> {
        let py = id.py();
        let none = || Ok(Some(0.into_bound_py_any(py)?));
        let Some(all) = self.data(py).get_item("generation")? else {
            return none();
        };
        let Some(all) = as_dict(&all) else {
            return Ok(None);
        };
        match all.get_item(id)? {
            None => none(),
            Some(n) if whole(&n) && n.ge(0)? => Ok(Some(n)),
            Some(_) => Ok(None),
        }
    }

    // Returns: Every marker of a connection there is.
    fn known_marks<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let (out, known) = (PyDict::new(py), self.known.bind(py));
        for (id, at) in self.marks(py)? {
            if known.contains(&id)? {
                out.set_item(id, at)?;
            }
        }
        Ok(out)
    }
}

#[pymethods]
impl Permissions {
    // Inputs: data: the file's object; known: every connection by id.
    #[new]
    fn new(data: Bound<'_, PyDict>, known: Py<PyAny>, keep: usize) -> Self {
        Permissions {
            data: data.unbind(),
            known,
            keep,
        }
    }

    // Returns: Each connection's saved switch (one not listed is on). One saved as anything but true or false is off,
    //   and switches that are no object are every connection off.
    fn permitted<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let Some(raw) = self.data(py).get_item("permitted")? else {
            return Ok(PyDict::new(py));
        };
        let Some(raw) = as_dict(&raw) else {
            return self.all(py, false);
        };
        let out = PyDict::new(py);
        for (id, on) in raw {
            out.set_item(string(&id)?, on.is(PyBool::new(py, true)))?;
        }
        Ok(out)
    }

    // Returns: Each marker with when (0.0 for what is no time); markers that are no object are every connection
    //   disconnected.
    fn marks<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let Some(raw) = self.data(py).get_item("disconnected")? else {
            return Ok(PyDict::new(py));
        };
        let Some(raw) = as_dict(&raw) else {
            return self.all(py, 0.0);
        };
        let out = PyDict::new(py);
        for (id, at) in raw {
            let time = if whole(&at) || at.is_instance_of::<PyFloat>() {
                Some(at.extract::<f64>()?).filter(|t| t.is_finite())
            } else {
                None
            };
            out.set_item(string(&id)?, time.unwrap_or(0.0))?;
        }
        Ok(out)
    }

    // Returns: Every connection the person disconnected with when, and each whose generation is damaged with 0.0.
    fn disconnected<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let out = self.known_marks(py)?;
        for id in self.known.bind(py).try_iter()? {
            let id = id?;
            if self.sound(&id)?.is_none() && !out.contains(&id)? {
                out.set_item(id, 0.0)?;
            }
        }
        Ok(out)
    }

    // Returns: ``id``'s generation. A damaged one reads as the time now in whole seconds, above any count a Disconnect
    //   wrote, so the one written next moves past every generation a credential could have been read under.
    fn generation<'py>(&self, id: &Any<'py>) -> PyResult<Any<'py>> {
        match self.sound(id)? {
            Some(n) => Ok(n),
            None => seconds(id.py()),
        }
    }

    // Returns: ``id``'s revoked fingerprints, each with the generation it ended (-1 for what is no whole number).
    fn revoked<'py>(&self, id: &Any<'py>) -> PyResult<Dict<'py>> {
        let (py, out) = (id.py(), PyDict::new(id.py()));
        let all = self.data(py).get_item("revoked")?;
        let Some(all) = all.and_then(|all| as_dict(&all)) else {
            return Ok(out);
        };
        let Some(mine) = all.get_item(id)? else {
            return Ok(out);
        };
        if let Ok(list) = mine.cast::<PyList>() {
            for one in list.iter().filter(|x| x.is_instance_of::<PyString>()) {
                out.set_item(one, -1)?;
            }
        } else if let Some(mine) = as_dict(&mine) {
            for (one, ended) in mine {
                let ended = if whole(&ended) {
                    ended
                } else {
                    (-1).into_bound_py_any(py)?
                };
                out.set_item(string(&one)?, ended)?;
            }
        }
        Ok(out)
    }

    // Returns: Whether a credential read under ``generation``, or with ``fingerprint``, is from before a Disconnect of
    //   ``id``. With ``id``'s generation damaged, every one read under a generation is.
    fn stale<'py>(
        &self,
        id: &Any<'py>,
        generation: Option<&Any<'py>>,
        fingerprint: Option<&Any<'py>>,
    ) -> PyResult<bool> {
        if let Some(held) = generation {
            let Some(now) = self.sound(id)? else {
                return Ok(true);
            };
            if !id.py().get_type::<PyInt>().call1((held,))?.eq(now)? {
                return Ok(true);
            }
        }
        match fingerprint {
            Some(fp) if fp.is_truthy()? => self.revoked(id)?.contains(fp),
            _ => Ok(false),
        }
    }

    // Returns: What a request on ``id`` meets: "disconnected" while its marker stands, its generation is damaged or the
    //   request's credential is stale; else "off" when its switch is; else "on".
    fn state<'py>(
        &self,
        id: &Any<'py>,
        generation: Option<&Any<'py>>,
        fingerprint: Option<&Any<'py>>,
    ) -> PyResult<&'static str> {
        let py = id.py();
        if self.marks(py)?.contains(id)?
            || self.sound(id)?.is_none()
            || self.stale(id, generation, fingerprint)?
        {
            return Ok("disconnected");
        }
        let on = self.permitted(py)?.get_item(id)?;
        Ok(match on {
            Some(on) if !on.is_truthy()? => "off",
            _ => "on",
        })
    }

    // Returns: The file with ``id``'s switch ``on`` or off, every other as it was saved (a damaged one stays damaged;
    //   switches that are no object are written as every other one off).
    fn switched<'py>(&self, id: &Any<'py>, on: &Any<'py>) -> PyResult<Dict<'py>> {
        let py = id.py();
        let all = self.part(py, "permitted", || self.permitted(py))?;
        all.set_item(id, on)?;
        self.with(py, dict!(py, {"permitted" => all}))
    }

    // Returns: (the file once ``id`` is disconnected at ``now``: its marker, its next generation and ``fingerprints``
    //   revoked, the newest ``keep`` kept; the generation that ended).
    fn marked<'py>(
        &self,
        id: &Any<'py>,
        fingerprints: Vec<Text>,
        now: &Any<'py>,
    ) -> PyResult<(Dict<'py>, Any<'py>)> {
        let py = id.py();
        let marks = self.known_marks(py)?;
        marks.set_item(id, now)?;
        let ended = self.generation(id)?;
        let generations = self.generations(py)?;
        generations.set_item(id, ended.add(1)?)?;
        let mut mine = self.revoked(id)?;
        for one in fingerprints {
            mine.set_item(one, &ended)?;
        }
        if mine.len() > self.keep {
            let by_age = py.import("operator")?.call_method1("itemgetter", (1,))?;
            let items = mine.items();
            items.call_method("sort", (), Some(&dict!(py, {"key" => by_age})))?;
            let newest = items.get_slice(items.len() - self.keep, items.len());
            mine = PyDict::from_sequence(&newest)?;
        }
        let changes = dict!(py, {
            "disconnected" => marks,
            "generation" => generations,
            "revoked" => self.revoked_with(id, mine)?,
        });
        Ok((self.with(py, changes)?, ended))
    }

    // Returns: The file with that Disconnect of ``id`` withdrawn: its marker, and, while it is still the last one, the
    //   generation and the fingerprints it added (``ended``: the generation it ended, or what is none).
    fn unmarked<'py>(&self, id: &Any<'py>, ended: &Any<'py>) -> PyResult<Dict<'py>> {
        let py = id.py();
        let changes = dict!(py, {"disconnected" => self.without_mark(id)?.0});
        if ended.is_instance_of::<PyInt>() && self.generation(id)?.eq(ended.add(1)?)? {
            let generations = self.generations(py)?;
            generations.set_item(id, ended)?;
            changes.set_item("generation", generations)?;
            let kept = PyDict::new(py);
            for (one, at) in self.revoked(id)? {
                if at.ne(ended)? {
                    kept.set_item(one, at)?;
                }
            }
            changes.set_item("revoked", self.revoked_with(id, kept)?)?;
        }
        self.with(py, changes)
    }

    // Returns: The file once ``id`` is connected again: no marker, and a new generation for a damaged one (the time
    //   now, above every count written before); None when it has neither.
    fn connected<'py>(&self, id: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
        let py = id.py();
        let (marks, had) = self.without_mark(id)?;
        let damaged = self.sound(id)?.is_none();
        if !had && !damaged {
            return Ok(None);
        }
        let changes = dict!(py, {"disconnected" => marks});
        if damaged {
            let generations = self.generations(py)?;
            generations.set_item(id, seconds(py)?)?;
            changes.set_item("generation", generations)?;
        }
        self.with(py, changes).map(Some)
    }

    // Returns: The file with ``fingerprint`` off ``id``'s revoked list, None when it is not on it.
    fn readmitted<'py>(
        &self,
        id: &Any<'py>,
        fingerprint: &Any<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let mine = self.revoked(id)?;
        if !mine.contains(fingerprint)? {
            return Ok(None);
        }
        mine.del_item(fingerprint)?;
        let changes = dict!(id.py(), {"revoked" => self.revoked_with(id, mine)?});
        self.with(id.py(), changes).map(Some)
    }
}

impl Permissions {
    // Returns: The revoked fingerprints of every connection, ``id``'s being ``mine``.
    fn revoked_with<'py>(&self, id: &Any<'py>, mine: Dict<'py>) -> PyResult<Dict<'py>> {
        let all = self.part(id.py(), "revoked", || Ok(PyDict::new(id.py())))?;
        all.set_item(id, mine)?;
        Ok(all)
    }

    // Returns: (every marker of a connection there is but ``id``'s, whether ``id`` had one).
    fn without_mark<'py>(&self, id: &Any<'py>) -> PyResult<(Dict<'py>, bool)> {
        let marks = self.known_marks(id.py())?;
        let had = marks.contains(id)?;
        if had {
            marks.del_item(id)?;
        }
        Ok((marks, had))
    }
}

// What harness/providers/accounts.py calls of providers.json.
#[pymodule(name = "permissions")]
pub mod part {
    #[pymodule_export]
    use super::Permissions;
}
