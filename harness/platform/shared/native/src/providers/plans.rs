// harness/platform/shared/native/src/providers/plans.rs
// Purpose: What an account's membership plan gives of a model: the tier its name says, whether the tier
//   includes the model, the window it gives, and what cannot be told while the tier is not known
//   (harness/catalog/models.yaml plan_min, plan_context, plans).
// Used by: providers/availability.rs; harness/providers/availability.py and, through it, accounts.py.

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyInt;

use crate::data::{Any, Dict, as_dict, call, dict, dict_at, some, string, text, text_if};
use crate::providers::availability::World;
use crate::py::{Text, joined};

// How a reason names a connection's membership plan, and who documents its tiers.
const PLAN_NAMES: &[(&str, &str, &str)] = &[
    ("kimi-code", "Kimi Code", "Kimi"),
    ("chatgpt", "ChatGPT", "OpenAI"),
    ("claude-code", "Claude", "Anthropic"),
    ("glm-coding", "GLM Coding", "Z.ai"),
    ("copilot", "GitHub Copilot", "GitHub"),
    ("antigravity", "Antigravity", "Google"),
];

// The tiers of one ladder of a connection's plans, lowest first, each as it is and in small letters.
#[derive(Clone)]
pub struct Ladder {
    pub name: Text,
    pub tiers: Vec<(Text, Text)>,
}

impl Ladder {
    // Returns: How high the tier with the small-letter name ``low`` stands.
    fn at(&self, low: &Text) -> Option<usize> {
        self.tiers.iter().position(|(_, l)| l == low)
    }
}

// Returns: The first ladder and place of the one tier whose name is a whole Latin word of ``level``, in any
//   case; None when none or more than one is (the tier is then unknown).
pub fn tier<'a>(ladders: &'a [Ladder], level: &Text) -> Option<(&'a Ladder, usize)> {
    // (Latin words apart from other letters, so a tier word run together with Chinese ("Plus会员") is
    // still that tier; Kimi's Chinese pages name the tiers in the Latin words themselves.)
    let words: Vec<Vec<u8>> = level
        .as_ref()
        .split(|b| !b.is_ascii_alphabetic())
        .map(<[u8]>::to_ascii_lowercase)
        .collect();
    let mut found = ladders.iter().flat_map(|ladder| {
        let known = |low: &Text| !low.is_empty() && words.iter().any(|w| w == low.as_ref());
        let at = ladder.tiers.iter().enumerate();
        at.filter(move |(_, (_, low))| known(low))
            .map(move |(i, _)| (ladder, i))
    });
    match (found.next(), found.next()) {
        (Some(one), None) => Some(one),
        _ => None,
    }
}

impl<'py> World<'py> {
    // Returns: How reasons name ``route``'s plan, and who documents it.
    fn plan_names(&self, route: &Text) -> PyResult<(Any<'py>, &'static str)> {
        if let Some((_, plan, who)) = PLAN_NAMES.iter().find(|(id, _, _)| route.is(id)) {
            return Ok((plan.into_bound_py_any(self.py)?, who));
        }
        let name = match self.adapter(route)? {
            Some(a) => a.getattr("name")?,
            None => route.into_bound_py_any(self.py)?,
        };
        Ok((name, "The provider"))
    }

    // Returns: The least tier of each ladder ``route``'s provider documents ``model`` for (plan_min).
    fn least(&self, route: &Text, model: &Text) -> PyResult<Option<Dict<'py>>> {
        let need = some(&dict_at(&self.info(model)?, "plan_min")?, route)?;
        Ok(need.and_then(|n| as_dict(&n)))
    }

    // Returns: Why the tier ``level`` does not include ``model`` on ``route``, by the lowest tier the provider
    //   documents for it; None when it does, or when that cannot be told (no tier recorded for the model, or
    //   an unknown tier name): never Unavailable on a guess.
    pub fn plan_refusal(
        &self,
        route: &Text,
        model: &Text,
        level: &Text,
    ) -> PyResult<Option<Any<'py>>> {
        let Some(need) = self.least(route, model)? else {
            return Ok(None);
        };
        let ladders = self.ladders(route)?;
        let Some((ladder, rank)) = tier(&ladders, level) else {
            return Ok(None);
        };
        let least = text_if(some(&need, &ladder.name)?)?;
        match ladder.at(&least.lower(self.py)?) {
            Some(at) if rank < at => {}
            _ => return Ok(None),
        }
        let (plan, who) = self.plan_names(route)?;
        let mut others = Vec::new();
        for (key, tier) in sorted(&need)? {
            if key != ladder.name {
                others.push(
                    self.said
                        .saying("tier_on", dict!(self.py, {"tier" => tier, "ladder" => key}))?,
                );
            }
        }
        let values =
            dict!(self.py, {"plan" => plan, "level" => level, "who" => who, "least" => least});
        let key = match self.all_said(others)? {
            None => "plan_without",
            Some(other) => {
                values.set_item("other", other)?;
                "plan_without_or"
            }
        };
        self.said.kept(key, values).map(Some)
    }

    // Returns: Sayings as one, said one after another with "; " between them.
    pub fn all_said(&self, sayings: Vec<Dict<'py>>) -> PyResult<Option<Dict<'py>>> {
        let mut all = sayings.into_iter();
        let Some(mut out) = all.next() else {
            return Ok(None);
        };
        for next in all {
            out = self
                .said
                .saying("both", dict!(self.py, {"a" => out, "b" => next}))?;
        }
        Ok(Some(out))
    }

    // Returns: The window ``model`` has on ``route`` for tier ``level`` where the provider documents it by tier
    //   (plan_context), else None. No tier known yet gets the smallest documented window, never the largest. A
    //   tier on no ladder (a new one: Kimi added Max and Ultra above Pro) gets None, as the model's own window:
    //   it may be above every documented tier, so it is never held to a lower tier's.
    pub fn plan_context(
        &self,
        route: &Text,
        model: &Text,
        level: &Text,
    ) -> PyResult<Option<Any<'py>>> {
        let table = some(&dict_at(&self.info(model)?, "plan_context")?, route)?;
        let Some(table) = table.and_then(|t| as_dict(&t)) else {
            return Ok(None);
        };
        let mut least: Option<Any<'py>> = None;
        for steps in table.values().iter().filter_map(|s| as_dict(&s)) {
            for size in steps.values() {
                if size.is_instance_of::<PyInt>()
                    && least.as_ref().map_or(Ok(true), |l| size.lt(l))?
                {
                    least = Some(size);
                }
            }
        }
        // (True is one token, as int() has it.)
        let Some(least) = least.map(|l| l.pos()).transpose()? else {
            return Ok(None);
        };
        let ladders = self.ladders(route)?;
        let Some((ladder, rank)) = tier(&ladders, level) else {
            let named = !level.squeezed().is_empty();
            return Ok(if named { None } else { Some(least) });
        };
        let mut got: Option<(usize, Any<'py>)> = None;
        for (name, size) in dict_at(&table, &ladder.name)? {
            let at = ladder.at(&string(&name)?.lower(self.py)?);
            if let Some(at) = at.filter(|at| *at <= rank)
                && size.is_instance_of::<PyInt>()
                && got.as_ref().is_none_or(|(had, _)| at >= *had)
            {
                got = Some((at, size));
            }
        }
        Ok(Some(got.map_or(least, |(_, size)| size)))
    }

    // Returns: Why ``model`` cannot be counted on while the account's tier is not known: the provider documents
    //   it only from a tier above the connection's entry tier, so it is never assumed entitled. None when every
    //   tier has it or no tiers are recorded.
    pub fn tier_needed(&self, route: &Text, model: &Text) -> PyResult<Option<Any<'py>>> {
        let Some(need) = self.least(route, model)? else {
            return Ok(None);
        };
        let ladders = self.ladders(route)?;
        let entry = call(
            self.py,
            "harness.catalog.enforcement",
            "plan_entry",
            (route,),
        )?
        .cast_into()?;
        let mut above = false;
        for ladder in ladders.iter() {
            let low = |held: &Dict<'py>| -> PyResult<Option<usize>> {
                let name = text_if(some(held, &ladder.name)?)?;
                Ok(ladder.at(&name.lower(self.py)?))
            };
            let Some(want) = low(&need)? else { continue };
            if want > low(&entry)?.unwrap_or(0) {
                above = true;
                break;
            }
        }
        if !above {
            return Ok(None);
        }
        let mut least = Text::default();
        for (_, tier) in sorted(&need)? {
            if !least.is_empty() {
                least.push(" or ");
            }
            least.push(string(&tier)?);
        }
        let (plan, _) = self.plan_names(route)?;
        let values = dict!(self.py, {"least" => least, "plan" => plan});
        self.said.kept("tier_needed", values).map(Some)
    }

    // Returns: Why ChatGPT plan ``level`` (a plan type, as Codex or the person's choice names it) does not
    //   include ``model``, by the ``plans`` Codex's own catalogue lists for it; when ``level`` is "", why it
    //   cannot be counted on until the plan is known (some personal plan is not listed for it). None when it is
    //   listed, or Codex lists nothing for it.
    pub fn codex_refusal(
        &self,
        model: &Text,
        level: &Text,
        plans: &Dict<'py>,
    ) -> PyResult<Option<Any<'py>>> {
        let slug = model.bare();
        let Some(listed) = some(plans, &slug)? else {
            return Ok(None);
        };
        let name = match some(&self.info(model)?, "name")? {
            Some(name) => string(&name)?,
            None => slug,
        };
        // Returns: The plan's name as a person reads it.
        let named = |plan: &Text| -> PyResult<Text> {
            let module = "harness.providers.plan_names";
            let of = dict!(self.py, {"tier" => plan});
            string(&call(self.py, module, "plan", ("chatgpt", of))?.get_item("name")?)
        };
        if !level.is_empty() {
            // Codex reads "hc" as Enterprise and "education" as Edu (plan_names.CHATGPT_TIERS).
            let other = match level.plain() {
                Some("hc") => "enterprise".into(),
                Some("enterprise") => "hc".into(),
                Some("education") => "edu".into(),
                Some("edu") => "education".into(),
                _ => level.clone(),
            };
            let among = |all: &Any<'py>| -> PyResult<bool> {
                Ok(all.contains(level)? || all.contains(&other)?)
            };
            if among(&listed)? {
                return Ok(None);
            }
            let mut placed = false;
            for all in plans.values() {
                placed = placed || among(&all)?;
            }
            if !placed {
                // A plan word Codex's catalogue names for no model: a plan Haskap cannot place, never taken
                // as one without the model (plan_names: an unknown tier refuses nothing).
                return Ok(None);
            }
            let values = dict!(self.py, {"plan" => named(level)?, "name" => name});
            return self.said.kept("codex_without", values).map(Some);
        }
        // The personal ChatGPT plans, as Codex names them: the ones a sign-in whose plan is not known may be on
        // (models.yaml plans.chatgpt.personal).
        let ladders = self.ladders(&"chatgpt".into())?;
        let mut words = Text::default();
        for ladder in ladders.iter().filter(|l| l.name.is("personal")) {
            for (_, plan) in &ladder.tiers {
                if !listed.contains(plan)? {
                    let start = if words.is_empty() { "" } else { ", " };
                    words = joined(&[&words, &start, &named(plan)?]);
                }
            }
        }
        if words.is_empty() {
            return Ok(None);
        }
        let values = dict!(self.py, {"name" => name, "plans" => words});
        self.said.kept("codex_unknown", values).map(Some)
    }
}

// Returns: ``held``'s items that are not nothing, sorted by key.
fn sorted<'py>(held: &Dict<'py>) -> PyResult<Vec<(Text, Any<'py>)>> {
    let mut out = Vec::new();
    for (key, value) in held {
        if value.is_truthy()? {
            out.push((string(&key)?, value));
        }
    }
    out.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(out)
}

// Returns: (ladder, rank) of an account's recorded tier among the tiers the catalogue records for the
//   connection, or None.
#[pyfunction]
fn plan_tier(py: Python<'_>, route_id: Text, level: &Any<'_>) -> PyResult<Option<(Text, usize)>> {
    let ladders = World::new(py, None)?.ladders(&route_id)?;
    Ok(tier(&ladders, &text(level)?).map(|(ladder, rank)| (ladder.name.clone(), rank)))
}

#[pyfunction]
fn plan_refusal<'py>(
    py: Python<'py>,
    route_id: Text,
    model: Text,
    level: &Any<'py>,
) -> PyResult<Any<'py>> {
    or_nothing(
        py,
        World::new(py, None)?.plan_refusal(&route_id, &model, &text(level)?)?,
    )
}

#[pyfunction]
fn plan_context<'py>(
    py: Python<'py>,
    route_id: Text,
    model: Text,
    level: &Any<'py>,
) -> PyResult<Option<Any<'py>>> {
    World::new(py, None)?.plan_context(&route_id, &model, &text(level)?)
}

#[pyfunction]
fn tier_needed<'py>(py: Python<'py>, route_id: Text, model: Text) -> PyResult<Any<'py>> {
    or_nothing(py, World::new(py, None)?.tier_needed(&route_id, &model)?)
}

#[pyfunction]
fn codex_plan_refusal<'py>(
    py: Python<'py>,
    model: Text,
    level: &Any<'py>,
    plans: &Bound<'py, pyo3::types::PyDict>,
) -> PyResult<Any<'py>> {
    let level = string(&text(level)?.into_bound_py_any(py)?.call_method0("strip")?)?.lower(py)?;
    or_nothing(
        py,
        World::new(py, None)?.codex_refusal(&model, &level, plans)?,
    )
}

fn or_nothing<'py>(py: Python<'py>, why: Option<Any<'py>>) -> PyResult<Any<'py>> {
    why.map_or_else(|| "".into_bound_py_any(py), Ok)
}

// What harness/providers/availability.py calls of the plans.
#[pymodule(name = "plans")]
pub mod part {
    #[pymodule_export]
    use super::{codex_plan_refusal, plan_context, plan_refusal, plan_tier, tier_needed};
}
