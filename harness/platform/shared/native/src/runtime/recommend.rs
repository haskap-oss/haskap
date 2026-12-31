// harness/platform/shared/native/src/runtime/recommend.rs
// Purpose: What the recommended setup is computed from: every model on every connection for a role with its
//   verdict (providers/availability.rs), the quota account it uses, whether that account is at a limit or
//   nearly there; the agents to fill; which of the two suit each other.
// Used by: harness/runtime/recommend.py, harness/providers/eligibility.py; runtime/profile_defaults.rs.

use std::cell::{OnceCell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyFrozenSet, PyList};

use crate::data::{
    Any, Dict, as_dict, attr, call, dict, is, items_at, once, some, string, text, text_at,
};
use crate::providers::availability::{SUBSCRIPTION, Verdict, Why, World, texts};
use crate::py::{Text, joined};

const PYTHON: &str = "harness.runtime.recommend";
// The order of a model the catalogue does not have, and what is added to a legacy one's.
const LAST: i64 = 999;
pub const LEGACY: i64 = 500;

// One model on one connection, whatever the role: its place in the catalogue (a legacy model LEGACY later), the
// quota account it uses and whether that account's last usage reading shows a window nearly used up.
pub struct Offer {
    pub route: Text,
    pub model: Text,
    pub family: Text,
    pub billing: Text,
    pub route_name: Text,
    pub name: Text,
    pub caps: Vec<Text>,
    pub order: i64,
    pub account: Text,
    pub tight: bool,
    // The model it is ranked as: the one behind an OpenRouter listing.
    pub ranked: Text,
    // Whether its provider has said it retires it there: a setup proposed today must not stop working on a
    // known day.
    pub retiring: bool,
    window: i64,
}

impl Offer {
    // Returns: The connection's name, its id where it has none.
    pub fn place(&self) -> &Text {
        if self.route_name.is_empty() {
            &self.route
        } else {
            &self.route_name
        }
    }

    // Returns: The quota account it uses, the connection where none is said.
    pub fn quota(&self) -> &Text {
        if self.account.is_empty() {
            &self.route
        } else {
            &self.account
        }
    }

    pub fn planned(&self) -> bool {
        self.billing.is(SUBSCRIPTION)
    }

    pub fn is(&self, other: &Offer) -> bool {
        (&self.route, &self.model) == (&other.route, &other.model)
    }
}

// An offer as an agent of some profile could use it now (harness.runtime.recommend.Option).
pub struct Choice<'py> {
    pub offer: Rc<Offer>,
    pub context: i64,
    pub available: bool,
    pub kind: Text,
    pub why: Why<'py>,
    // A usage limit recorded and still standing.
    pub limit: bool,
}

pub type Choices<'py> = Vec<Rc<Choice<'py>>>;

impl Choice<'_> {
    // Returns: Whether it can be proposed: available now, or unavailable only because of a standing usage limit
    //   (such a one is placed after the others instead of dropped: the limit resets, and which entry a run then
    //   uses is the chain's availability fallback).
    fn open(&self) -> bool {
        self.available || (self.limit && self.kind.is("limited"))
    }
}

// What is asked once for all roles.
pub struct Market<'w, 'py> {
    world: &'w World<'py>,
    // {connection: accounts.Route}, where the limit of each is asked too.
    routes: Option<Any<'py>>,
    order: OnceCell<HashMap<Text, i64>>,
    models: RefCell<HashMap<Text, Rc<Vec<Text>>>>,
    accounts: RefCell<HashMap<Text, (Text, bool)>>,
    limits: RefCell<HashMap<Text, bool>>,
    offers: RefCell<HashMap<(Text, Text), Rc<Offer>>>,
}

impl<'w, 'py> Market<'w, 'py> {
    pub fn new(world: &'w World<'py>, routes: Option<Any<'py>>) -> Self {
        Market {
            world,
            routes,
            order: OnceCell::new(),
            models: RefCell::default(),
            accounts: RefCell::default(),
            limits: RefCell::default(),
            offers: RefCell::default(),
        }
    }

    // Returns: Where ``model`` stands in the catalogue.
    fn order(&self, model: &Text) -> PyResult<i64> {
        if self.order.get().is_none() {
            let mut all = texts(&self.world.known()?)?;
            all.sort();
            let _ = self.order.set(all.into_iter().zip(0..).collect());
        }
        let known = self.order.get().and_then(|all| all.get(model));
        Ok(known.copied().unwrap_or(LAST))
    }

    // Returns: Every model on every connection for ``profile``, in the pickers' order (local records only).
    pub fn choices(&self, profile: &Text) -> PyResult<Choices<'py>> {
        let rows = self.world.rows(profile, &self.models)?;
        let mut out = Vec::with_capacity(rows.len());
        for row in rows {
            let key = (row.route, row.model);
            let offer = once(&self.offers, &key, || {
                self.offer(&key.0, &key.1, &row.route_name, &row.billing)
                    .map(Rc::new)
            })?;
            out.push(Rc::new(self.choice(offer, row.verdict)?));
        }
        Ok(out)
    }

    fn choice(&self, offer: Rc<Offer>, verdict: Verdict<'py>) -> PyResult<Choice<'py>> {
        // A usage limit standing now, by what its record says (accounts.limit_state), never the record's mere
        // presence: one whose reset time has passed, or that a person opened for one attempt, is not a limit.
        let mut limit = verdict.limit.as_ref().map_or(Ok(false), standing)?;
        if !limit
            && ["available", "limited"].contains(&verdict.kind)
            && let Some(routes) = &self.routes
        {
            limit = once(&self.limits, &offer.route, || {
                let route = routes.call_method1("get", (&offer.route,))?;
                Ok(!route.is_none() && standing(&route.getattr("limit")?)?)
            })?;
        }
        let context = match &verdict.context {
            Some(own) if own.is_truthy()? => size(own),
            _ => offer.window,
        };
        Ok(Choice {
            offer,
            context,
            available: verdict.available,
            kind: verdict.kind.into(),
            why: verdict.why,
            limit,
        })
    }

    fn offer(
        &self,
        route: &Text,
        model: &Text,
        route_name: &Any<'py>,
        billing: &Text,
    ) -> PyResult<Offer> {
        let (py, info) = (self.world.py, self.world.info(model)?);
        let (account, tight) = once(&self.accounts, route, || {
            let module = "harness.providers.eligibility";
            let account = text(&call(py, module, "account_of", (route,))?)?;
            Ok((account, call(py, PYTHON, "tight", (route,))?.is_truthy()?))
        })?;
        let legacy = info
            .get_item("lifecycle")?
            .is_some_and(|l| is(&l, "legacy"));
        let mut caps = Vec::new();
        for can in items_at(&info, "caps")? {
            caps.push(string(&can)?);
        }
        Ok(Offer {
            route: route.clone(),
            model: model.clone(),
            family: text(&call(py, "harness.providers", "family_of", (model,))?)?,
            billing: billing.clone(),
            route_name: text(route_name)?,
            name: text(&self.world.name(model)?)?,
            caps,
            order: self.order(model)? + if legacy { LEGACY } else { 0 },
            account,
            tight,
            ranked: ranked(model, &info)?,
            retiring: retiring(route, &info)?,
            // The window on this connection (the capability registry's: a ChatGPT plan's is Codex's 272,000, not
            // the API's), the account's own when its tier caps it (the verdict's: Kimi Plus K3).
            window: self.world.window(route, model)?.map_or(0, |n| size(&n)),
        })
    }
}

// Returns: Whole number ``n``, the largest there is here for a larger one.
fn size(n: &Any<'_>) -> i64 {
    n.extract().unwrap_or(i64::MAX)
}

fn ranked(model: &Text, info: &Dict<'_>) -> PyResult<Text> {
    let behind = if model.starts_with("openrouter/") {
        text_at(info, "underlying")?
    } else {
        Text::default()
    };
    Ok(if behind.is_empty() {
        model.clone()
    } else {
        behind
    })
}

fn retiring(route: &Text, info: &Dict<'_>) -> PyResult<bool> {
    let days = info.get_item("retired")?.and_then(|d| as_dict(&d));
    let Some(days) = days else { return Ok(false) };
    Ok(some(&days, route)?.is_some() || some(&days, "*")?.is_some())
}

// Returns: A harness.runtime.recommend.Option as a Choice.
pub fn choice_of<'py>(world: &World<'py>, option: &Any<'py>) -> PyResult<Choice<'py>> {
    let word = |name: &str| text(&option.getattr(name)?);
    let (route, model) = (word("route")?, word("model")?);
    let info = world.info(&model)?;
    let offer = Offer {
        ranked: ranked(&model, &info)?,
        retiring: retiring(&route, &info)?,
        route,
        model,
        family: word("family")?,
        billing: word("billing")?,
        route_name: word("route_name")?,
        name: word("name")?,
        caps: texts(&option.getattr("caps")?)?,
        order: size(&option.getattr("order")?),
        account: word("account")?,
        tight: attr(option, "tight")?.is_some(),
        window: 0,
    };
    Ok(Choice {
        offer: Rc::new(offer),
        context: size(&option.getattr("context")?),
        available: attr(option, "available")?.is_some(),
        kind: word("kind")?,
        why: Why::Given(option.getattr("reason")?),
        limit: attr(option, "limit")?.is_some(),
    })
}

// Returns: Whether a usage limit state (accounts.limit_state's answer) stands now and resets on its own: limited, not
//   persistent, and its problem "rate" or none (a subscription plan's window records none). A balance, outage or
//   model refusal is not counted. ``limited`` is already false once the reset time has passed or a person allowed one
//   attempt.
#[pyfunction(name = "standing_limit")]
fn standing(state: &Any<'_>) -> PyResult<bool> {
    let Some(state) = as_dict(state) else {
        return Ok(false);
    };
    let has = |key: &str| Ok::<_, PyErr>(some(&state, key)?.is_some());
    let problem = text_at(&state, "problem")?;
    Ok(has("limited")? && !has("persistent")? && (problem.is_empty() || problem.is("rate")))
}

// An agent to propose a chain for (harness.runtime.recommend.Seat).
pub struct Seat<'py> {
    pub id: Text,
    pub profile: Text,
    pub name: Text,
    // "writer" | "reviewer" | "reader" | "other"
    pub side: Text,
    pub needs: Vec<Text>,
    // Its chain now.
    pub current: Vec<Any<'py>>,
    pub parent: Any<'py>,
    pub kind: Text,
}

impl<'py> Seat<'py> {
    pub fn of(seat: &Any<'py>) -> PyResult<Self> {
        let word = |name: &str| text(&seat.getattr(name)?);
        Ok(Seat {
            id: word("id")?,
            profile: word("profile")?,
            name: word("name")?,
            side: word("side")?,
            needs: texts(&seat.getattr("needs")?)?,
            current: crate::data::items(&seat.getattr("current")?)?,
            parent: seat.getattr("parent")?,
            kind: word("kind")?,
        })
    }

    pub fn looks(&self) -> bool {
        self.needs.iter().any(|n| n.is("vision"))
    }
}

// What a setup may be made of: never a connection Haskap does not support (``never``), pictures only over the
// connections that send them (``images``), a paid API only where it is allowed.
pub struct Allowed {
    pub never: Vec<Text>,
    pub images: Vec<Text>,
    pub api: bool,
}

impl Allowed {
    pub fn new(py: Python<'_>, images: &Any<'_>, api: bool) -> PyResult<Self> {
        let never = py.import(PYTHON)?.getattr("NEVER_ROUTES")?;
        Ok(Allowed {
            never: texts(&never)?,
            images: texts(images)?,
            api,
        })
    }

    // Returns: Whether ``choice``'s model has every capability ``needs`` asks for ("text" always counts).
    pub fn suits(choice: &Choice<'_>, needs: &[Text]) -> bool {
        let caps = &choice.offer.caps;
        needs.iter().all(|c| c.is("text") || caps.contains(c))
    }

    // Returns: Whether a recommendation may propose ``choice`` for a seat that ``needs`` these: open now, on a
    //   supported connection, on a subscription (or a paid API where allowed), with every capability the seat needs,
    //   and on a connection that sends images when the seat needs vision. (An option on a restricted, turned-off or
    //   disconnected connection is unavailable already.)
    pub fn ok(&self, choice: &Choice<'_>, needs: &[Text]) -> bool {
        let offer = &choice.offer;
        choice.open()
            && !self.never.contains(&offer.route)
            && (offer.planned() || (self.api && offer.billing.is("api")))
            && Self::suits(choice, needs)
            && (!needs.iter().any(|n| n.is("vision")) || self.images.contains(&offer.route))
    }
}

// Returns: Whether option ``o`` (a recommend.Option) may be proposed for a seat that ``needs`` these
//   (eligibility.option_ok).
#[pyfunction]
fn option_ok<'py>(
    py: Python<'py>,
    o: Any<'py>,
    needs: &Any<'py>,
    images: &Any<'py>,
    allow_api: bool,
) -> PyResult<bool> {
    let world = World::new(py, None)?;
    let allowed = Allowed::new(py, images, allow_api)?;
    Ok(allowed.ok(&choice_of(&world, &o)?, &texts(needs)?))
}

// Returns: Which of ``seats`` do work an Evaluator (profile ``evaluator``) judges besides the candidate: when one of them
//   is an Evaluator, every seat not on the builders' side (``writes``) that is a research profile (``research``) or has
//   one among its ancestors (at most 10 steps up).
pub fn judged(seats: &[Seat<'_>], writes: &[bool], research: &[Text]) -> PyResult<Vec<bool>> {
    if !seats.iter().any(|s| s.profile.is("evaluator")) {
        return Ok(vec![false; seats.len()]);
    }
    let by_id: HashMap<&Text, usize> = seats.iter().map(|s| &s.id).zip(0..).collect();
    let mut up = Vec::new();
    for seat in seats {
        up.push(by_id.get(&text(&seat.parent)?).copied());
    }
    let under = |i: usize| {
        let mut at = Some(i);
        for _ in 0..10 {
            let Some(here) = at else { return false };
            if research.contains(&seats[here].profile) {
                return true;
            }
            at = up[here];
        }
        false
    };
    let judged = |(i, writes): (usize, &bool)| !writes && under(i);
    Ok(writes.iter().enumerate().map(judged).collect())
}

// Returns: Distinct ``names`` as "A", or "A, B and C"; "" for none.
pub fn listed<'a>(names: impl IntoIterator<Item = &'a Text>, last: &str) -> Text {
    let mut all: Vec<&Text> = Vec::new();
    for name in names {
        if !all.contains(&name) {
            all.push(name);
        }
    }
    let count = all.len();
    let mut out = Text::default();
    for (i, name) in all.into_iter().enumerate() {
        if i > 0 {
            out.push(if i + 1 == count { last } else { ", " });
        }
        out.push(name);
    }
    out
}

// Returns: (the line a setup shows about paid web search ``aux`` (a recommend.Aux), whether it is a gap). Not
//   ``excluded``: that paid search can be selected per run. Excluded with subscriptions that can search: a line naming
//   them, with what they may still charge. Excluded with none: that no subscription can search, a gap.
pub fn search_line(aux: &Any<'_>, excluded: bool) -> PyResult<(Text, bool)> {
    let name = string(&aux.getattr("name")?)?;
    if !excluded {
        let rest =
            " search can be selected for a run; it counts against that run's API spending cap.";
        return Ok((joined(&[&"Paid ", &name, &rest]), false));
    }
    let others = texts(&aux.getattr("alternatives")?)?;
    if others.is_empty() {
        let line = joined(&[
            &"Web search: no subscription here can search, and paid ",
            &name,
            &" search is left out (paid per search). Research reads the repository and fetches pages you name; connect a \
              subscription that can search, or select paid search for one run.",
        ]);
        return Ok((line, true));
    }
    let mut line = joined(&[
        &"Paid ",
        &name,
        &" search is left out; research searches through ",
    ]);
    for (i, other) in others.iter().enumerate() {
        if i > 0 {
            line.push(" or ");
        }
        line.push(other);
    }
    line.push(", included in that subscription.");
    for note in texts(&aux.getattr("notes")?)? {
        line = joined(&[&line, &" ", &note]);
    }
    Ok((line, false))
}

// Returns: Every model on every connection for a profile (recommend.option_list): the values of its recommend.Options.
// Inputs: ``rts`` is the connections' map; None reads it, and leaves the connections' own limits out.
#[pyfunction]
#[pyo3(signature = (profile_id, rts))]
fn option_list<'py>(
    py: Python<'py>,
    profile_id: Text,
    rts: Option<Any<'py>>,
) -> PyResult<Bound<'py, PyList>> {
    let routes = match &rts {
        Some(routes) => routes.clone(),
        None => call(py, "harness.providers.accounts", "routes", ())?,
    };
    let world = World::new(py, Some(routes))?;
    let out = PyList::empty(py);
    for choice in Market::new(&world, rts).choices(&profile_id)? {
        let offer = &choice.offer;
        out.append(dict!(py, {
            "route" => &offer.route,
            "model" => &offer.model,
            "family" => &offer.family,
            "billing" => &offer.billing,
            "route_name" => &offer.route_name,
            "name" => &offer.name,
            "caps" => PyFrozenSet::new(py, &offer.caps)?,
            "context" => choice.context,
            "available" => choice.available,
            "kind" => &choice.kind,
            "reason" => match world.worded(&choice.why)? {
                why if why.is_truthy()? => why,
                _ => "".into_bound_py_any(py)?,
            },
            "limit" => choice.limit,
            "order" => offer.order,
            "account" => &offer.account,
            "tight" => offer.tight,
        }))?;
    }
    Ok(out)
}

// What harness/runtime/recommend.py and harness/providers/eligibility.py call.
#[pymodule(name = "recommend")]
pub mod part {
    #[pymodule_export]
    use super::{option_list, option_ok, standing};
}
