// harness/platform/shared/native/src/subscription/copilot_cli.rs
// Purpose: What the GitHub Copilot CLI's own server answers of its account, its models and its allowance, as the few facts
//   Haskap keeps of them; never a token.
// Used by: harness/subscription/copilot_cli.py, through harness/platform/shared/native/src/lib.rs.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

use crate::data::{Any, Dict, dict, is, items, text};
use crate::py::{Text, get};
use crate::subscription::{dict_at, first, is_flag, is_number, or_else};

// What of the account GitHub describes is kept: its plan and what it may use.
const USER_FIELDS: [&str; 5] = [
    "copilot_plan",
    "access_type_sku",
    "token_based_billing",
    "quota_reset_date_utc",
    "chat_enabled",
];

// Returns: Object ``key`` of answer ``held``, empty when it has none.
fn object<'py>(held: &Any<'py>, key: &str) -> PyResult<Dict<'py>> {
    if held.is_instance_of::<PyDict>()
        && let Some(part) = dict_at(held, key)?
    {
        return Ok(part);
    }
    Ok(PyDict::new(held.py()))
}

// Returns: The first ``most`` characters of ``value`` when it is a text that is not empty.
fn said(value: &Any<'_>, most: usize) -> PyResult<Option<Text>> {
    if !value.is_instance_of::<PyString>() || !value.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(first(&value.extract()?, most)))
}

// Returns: ``value`` when it is a number, not True or False.
fn count<'py>(value: Any<'py>) -> Option<Any<'py>> {
    (is_number(&value) && !is_flag(&value)).then_some(value)
}

// Returns: The facts of answer ``answer`` to account.getCurrentAuth: {"signed_in"} and, for a person's account, its login,
//   its GitHub host and what USER_FIELDS names.
#[pyfunction]
fn account_facts<'py>(answer: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = answer.py();
    let info = match answer.is_instance_of::<PyDict>() {
        true => dict_at(answer, "authInfo")?,
        false => None,
    };
    let Some(info) = info else {
        return Ok(dict!(py, {"signed_in" => false}));
    };
    if !is(&get(&info, "type")?, "user") {
        return Ok(dict!(py, {"signed_in" => true, "kind" => "other"}));
    }
    let short = |key: &str, most| PyResult::Ok(first(&text(&get(&info, key)?)?, most));
    let out = dict!(py, {
        "signed_in" => true, "kind" => "user", "login" => short("login", 80)?, "host" => short("host", 120)?,
    });
    let user = object(&info, "copilotUser")?;
    for key in USER_FIELDS {
        let value = get(&user, key)?;
        if is_flag(&value) {
            out.set_item(key, value)?;
        } else if let Some(value) = said(&value, 80)? {
            out.set_item(key, value)?;
        }
    }
    Ok(out)
}

// Returns: The models answer ``answer`` to models.list names that the account may use, each with what Haskap reads of it.
#[pyfunction]
fn model_rows<'py>(answer: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = answer.py();
    let rows = PyList::empty(py);
    if !answer.is_instance_of::<PyDict>() {
        return Ok(rows);
    }
    let Ok(models) = get(answer, "models")?.cast_into::<PyList>() else {
        return Ok(rows);
    };
    for model in models.iter() {
        if !model.is_instance_of::<PyDict>() {
            continue;
        }
        let id = get(&model, "id")?;
        let Some(short) = said(&id, 120)? else {
            continue;
        };
        let policy = object(&model, "policy")?;
        let state = get(&policy, "state")?;
        if is(&state, "disabled") {
            continue;
        }
        let caps = object(&model, "capabilities")?;
        let name = text(&or_else(get(&model, "name")?, id)?)?;
        let row = dict!(py, {"id" => short, "name" => first(&name, 120)});
        // (Its text, an empty one too.)
        let word = |held: &Any<'py>, key: &str, most: usize, name: &str| -> PyResult<()> {
            let value = get(held, key)?;
            if value.is_instance_of::<PyString>() {
                row.set_item(name, first(&value.extract()?, most))?;
            }
            Ok(())
        };
        word(&model, "vendor", 60, "vendor")?;
        let supports = object(&caps, "supports")?;
        for (key, name) in [("vision", "vision"), ("toolCalls", "tools")] {
            let value = get(&supports, key)?;
            if is_flag(&value) {
                row.set_item(name, value)?;
            }
        }
        let limits = object(&caps, "limits")?;
        for (key, name) in [
            ("max_context_window_tokens", "context"),
            ("max_output_tokens", "max_output"),
            ("max_prompt_tokens", "max_prompt"),
        ] {
            let value = get(&limits, key)?;
            if value.is_instance_of::<PyInt>() && !is_flag(&value) && value.gt(0)? {
                row.set_item(name, value)?;
            }
        }
        let mut efforts = items(&get(&model, "supportedReasoningEfforts")?)?;
        efforts.retain(|effort| effort.is_instance_of::<PyString>());
        if !efforts.is_empty() {
            row.set_item("efforts", efforts)?;
            row.set_item(
                "default_effort",
                text(&get(&model, "defaultReasoningEffort")?)?,
            )?;
        }
        let billing = object(&model, "billing")?;
        if let Some(times) = count(get(&billing, "multiplier")?) {
            row.set_item("multiplier", times)?;
        }
        word(&model, "modelPickerCategory", 40, "category")?;
        if is(&state, "unconfigured") {
            row.set_item("needs_enabling", true)?;
        }
        rows.append(row)?;
    }
    Ok(rows)
}

// Returns: The allowances answer ``answer`` to account.getQuota names, by their name.
#[pyfunction]
fn quota_rows<'py>(answer: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = answer.py();
    let out = PyDict::new(py);
    for (name, quota) in object(answer, "quotaSnapshots")?.iter() {
        if !quota.is_instance_of::<PyDict>() {
            continue;
        }
        let number = |key: &str| PyResult::Ok(count(get(&quota, key)?));
        let flag = |key: &str| get(&quota, key)?.is_truthy();
        let row = dict!(py, {
            "entitlement" => number("entitlementRequests")?, "used" => number("usedRequests")?,
            "remaining_percent" => number("remainingPercentage")?, "unlimited" => flag("isUnlimitedEntitlement")?,
            "overage" => number("overage")?, "overage_allowed" => flag("overageAllowedWithExhaustedQuota")?,
            "reset" => first(&text(&get(&quota, "resetDate")?)?, 40),
        });
        out.set_item(first(&crate::data::string(&name)?, 60), row)?;
    }
    Ok(out)
}

// What harness/subscription/copilot_cli.py calls.
#[pymodule(name = "copilot_cli")]
pub mod part {
    #[pymodule_export]
    const USER_FIELDS: [&str; 5] = super::USER_FIELDS;
    #[pymodule_export]
    use super::{account_facts, model_rows, quota_rows};
}
