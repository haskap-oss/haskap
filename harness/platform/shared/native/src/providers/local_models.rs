// harness/platform/shared/native/src/providers/local_models.rs
// Purpose: The rules of the Local model connection: the names of its models, the generation settings a person gives one,
//   and who trained a model, read from its name.
// Used by: harness/providers/local_models.py.

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyString};

use crate::data::{Any, Dict, as_dict, is, items, string};
use crate::py::{Text, error_of};

// The families of open-weights models, by the leading letters of a model name's first word (its organisation's, when the
// name has one: "Qwen/Qwen3-Coder" is read by "qwen").
const FAMILIES: [(&str, &str); 35] = [
    ("gpt-oss", "openai"),
    ("openai", "openai"),
    ("glm", "zai"),
    ("zai", "zai"),
    ("zhipuai", "zai"),
    ("chatglm", "zai"),
    ("kimi", "moonshot"),
    ("moonshot", "moonshot"),
    ("moonshotai", "moonshot"),
    ("qwen", "alibaba"),
    ("qwq", "alibaba"),
    ("llama", "meta"),
    ("codellama", "meta"),
    ("meta", "meta"),
    ("mistral", "mistral"),
    ("mixtral", "mistral"),
    ("devstral", "mistral"),
    ("codestral", "mistral"),
    ("magistral", "mistral"),
    ("ministral", "mistral"),
    ("mistralai", "mistral"),
    ("gemma", "google"),
    ("codegemma", "google"),
    ("google", "google"),
    ("deepseek", "deepseek"),
    ("phi", "microsoft"),
    ("microsoft", "microsoft"),
    ("granite", "ibm"),
    ("ibm", "ibm"),
    ("olmo", "ai2"),
    ("allenai", "ai2"),
    ("command", "cohere"),
    ("cohere", "cohere"),
    ("nemotron", "nvidia"),
    ("nvidia", "nvidia"),
];

// Returns: The family FAMILIES has for ``word``.
fn of_word(word: &str) -> Option<&'static str> {
    let found = FAMILIES.iter().find(|(name, _)| *name == word)?;
    Some(found.1)
}

// Returns: The family of the weights model ``name`` runs, read from its name; None when that says none.
#[pyfunction]
fn family(py: Python<'_>, name: Text) -> PyResult<Option<&'static str>> {
    let name = name.lower(py)?;
    for part in name.as_ref().split(|b| *b == b'/') {
        let words = part.split(|b| !(b.is_ascii_lowercase() || b.is_ascii_digit()));
        // (Only ASCII letters and digits are left in a word.)
        let mut words = words
            .filter(|w| !w.is_empty())
            .filter_map(|w| std::str::from_utf8(w).ok());
        let Some(first) = words.next() else {
            continue;
        };
        let two = words.next().map(|second| format!("{first}-{second}"));
        let letters = first.find(|c: char| !c.is_ascii_lowercase());
        let found = two
            .and_then(|two| of_word(&two))
            .or_else(|| of_word(first))
            .or_else(|| of_word(&first[..letters.unwrap_or(first.len())]));
        if found.is_some() {
            return Ok(found);
        }
    }
    Ok(None)
}

// Returns: A LocalModelError that says ``why``.
fn refused(why: &str) -> PyErr {
    error_of("harness.providers.local_models", "LocalModelError", why)
}

// Returns: Whether ``name`` can be a model's name: up to 200 letters, digits and . _ : / @ + -, a letter or digit first.
#[pyfunction]
fn is_name(name: Text) -> bool {
    let name = name.as_ref();
    let inside = |b: &u8| b.is_ascii_alphanumeric() || b"._:/@+-".contains(b);
    name.first().is_some_and(u8::is_ascii_alphanumeric)
        && name.len() <= 200
        && name.iter().all(inside)
}

// Returns: The model names of ``models``, each once, in their order.
// Errors: LocalModelError for none, more than ``most``, or a name that is not a model name.
#[pyfunction]
fn clean_models(models: &Any<'_>, most: usize) -> PyResult<Vec<Text>> {
    let mut names = Vec::new();
    for model in items(models)? {
        let name = string(&model)?.trimmed();
        if !name.is_empty() {
            names.push(name);
        }
    }
    if names.is_empty() {
        return Err(refused("name at least one model the server serves"));
    }
    if names.len() > most {
        return Err(refused(&format!("name at most {most} models")));
    }
    if let Some(bad) = names.iter().find(|n| !is_name((*n).clone())) {
        let shown = bad.into_pyobject(models.py())?.repr()?;
        return Err(refused(&format!("not a model name: {}", shown.to_str()?)));
    }
    let mut once: Vec<Text> = Vec::new();
    for name in names {
        if !once.contains(&name) {
            once.push(name);
        }
    }
    Ok(once)
}

// Returns: Whether setting ``value`` is left on Auto.
fn is_auto(value: &Any<'_>) -> bool {
    value.is_none() || is(value, "") || is(value, "auto")
}

// Returns: ``value`` as Python's float() or int() (``whole``) has it. Errors: LocalModelError(``why``) for what is no
//   number; Python's own OverflowError.
fn number<'py>(value: &Any<'py>, whole: bool, why: &str) -> PyResult<Any<'py>> {
    let py = value.py();
    let made = if whole {
        py.get_type::<PyInt>().call1((value,))
    } else {
        py.get_type::<PyFloat>().call1((value,))
    };
    made.map_err(|e| {
        let none = e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py);
        if none { refused(why) } else { e }
    })
}

// Returns: ``values``, one model's generation settings as the panel sends them, with only those that are set, each in its
//   range: ``fields`` ({its id: (its name on the wire, "float" or "int", least, most, …)}) and "thinking", a number of
//   tokens up to ``most`` or "off".
// Errors: LocalModelError naming the first that is out of range or no number.
#[pyfunction]
fn clean_params<'py>(values: &Any<'py>, fields: &Dict<'py>, most: i64) -> PyResult<Dict<'py>> {
    let Some(values) = as_dict(values) else {
        return Err(refused("the generation settings are not a set of fields"));
    };
    let py = values.py();
    let out = PyDict::new(py);
    for (id, field) in fields.iter() {
        let Some(raw) = values.get_item(&id)?.filter(|v| !is_auto(v)) else {
            continue;
        };
        let name = id.extract::<String>()?.replace('_', " ");
        let whole = is(&field.get_item(1)?, "int");
        let (low, high) = (field.get_item(2)?, field.get_item(3)?);
        let value = number(&raw, whole, &format!("{name} must be a number"))?;
        if !(low.le(&value)? && value.le(&high)?) {
            return Err(refused(&format!("{name} must be between {low} and {high}")));
        }
        out.set_item(id, value)?;
    }
    let Some(thinking) = values.get_item("thinking")?.filter(|v| !is_auto(v)) else {
        return Ok(out);
    };
    if thinking.is_instance_of::<PyString>() && string(&thinking)?.lower(py)?.is("off") {
        out.set_item("thinking", "off")?;
        return Ok(out);
    }
    let why = "thinking budget must be a number of tokens, or Off";
    let tokens = number(&thinking, true, why)?;
    let sound = |n: &i64| !thinking.is_instance_of::<PyBool>() && (0..=most).contains(n);
    match tokens.extract::<i64>().ok().filter(sound) {
        None => Err(refused(&format!(
            "thinking budget must be between 0 and {most} tokens"
        ))),
        Some(0) => {
            out.set_item("thinking", "off")?;
            Ok(out)
        }
        Some(_) => {
            out.set_item("thinking", tokens)?;
            Ok(out)
        }
    }
}

// What harness/providers/local_models.py calls of the rules of the Local model connection.
#[pymodule(name = "local_models")]
pub mod part {
    #[pymodule_export]
    use super::{clean_models, clean_params, family, is_name};
}
