// harness/platform/shared/native/src/providers/plan_names.rs
// Purpose: The name of a person's plan from the word its provider's client reports for it ("Claude Max 20x", "ChatGPT Pro
//   (200)", "GitHub Copilot Pro+"). Where each word comes from: harness/providers/plan_names.py.
// Used by: harness/providers/plan_names.py.

use std::sync::LazyLock;

use pyo3::prelude::*;
use regex::Regex;

use crate::chars;
use crate::py::{Text, joined};
use crate::subscription::soft;

// A subscription connection: its id, the provider's word before the tier, and the plan's name when no tier is
// reported.
const PROVIDERS: [(&str, &str, &str); 5] = [
    ("claude-code", "Claude", "Claude"),
    ("chatgpt", "ChatGPT", "ChatGPT"),
    ("kimi-code", "Kimi Code", "Kimi Code"),
    ("glm-coding", "GLM Coding", "GLM Coding Plan"),
    ("copilot", "GitHub Copilot", "GitHub Copilot"),
];
// Words cased their own way.
const WORDS: [(&str, &str); 6] = [
    ("glm", "GLM"),
    ("api", "API"),
    ("ai", "AI"),
    ("pro+", "Pro+"),
    ("gpt", "GPT"),
    ("sku", "SKU"),
];
const SKU_TIERS: [(&str, &str); 3] = [
    ("free_limited_copilot", "Free"),
    ("free_educational_quota", "Student"),
    ("no_access", ""),
];
const PLAN_TIERS: [(&str, &str); 7] = [
    ("free", "Free"),
    ("individual_edu", "Student"),
    ("individual", "Pro"),
    ("individual_pro", "Pro+"),
    ("individual_max", "Max"),
    ("business", "Business"),
    ("enterprise", "Enterprise"),
];
const CHATGPT_TIERS: [(&str, &str); 22] = [
    ("free", "Free"),
    ("go", "Go"),
    ("plus", "Plus"),
    ("prolite", "Pro (100)"),
    ("pro", "Pro (200)"),
    ("promax", "Pro (500)"),
    ("team", "Business"),
    ("self_serve_business_usage_based", "Business"),
    ("self_serve_business_prolite", "Business Premium"),
    ("business", "Enterprise"),
    ("enterprise", "Enterprise"),
    ("hc", "Enterprise"),
    ("ent26", "Enterprise"),
    ("enterprise_cbp_usage_based", "Enterprise"),
    ("enterprise_cbp_automation", "Enterprise (Automation)"),
    ("edu", "Edu"),
    ("education", "Edu"),
    ("edu_plus", "Edu Plus"),
    ("edu_pro", "Edu Pro"),
    ("sci", "Academic Researchers"),
    ("sci_plus", "Academic Researchers Plus"),
    ("unknown", ""),
];
const CHATGPT_CHOICES: [(&str, &str); 8] = [
    ("free", "Free"),
    ("go", "Go ($8)"),
    ("plus", "Plus ($20)"),
    ("prolite", "Pro $100"),
    ("pro", "Pro $200"),
    ("promax", "Pro $500"),
    ("team", "Business"),
    ("enterprise", "Enterprise or Edu"),
];

static PROVIDER_FIRST: LazyLock<Regex> = LazyLock::new(|| regex("(?i)^claude[\\s\\x1c-\\x1f]+"));
static MAX_20X: LazyLock<Regex> = LazyLock::new(|| regex("(?i)(?:^|_)max_20x$"));
static TIMES: LazyLock<Regex> = LazyLock::new(|| regex("(?i)(?:^|[_\\s\\x1c-\\x1f-])(\\d+x)$"));
static PLAN_WORDS: LazyLock<Regex> =
    LazyLock::new(|| regex("(?i)^default_claude_|[_\\s\\x1c-\\x1f-]?\\d+x$"));
static SIZE: LazyLock<Regex> = LazyLock::new(|| regex("[\\s\\x1c-\\x1f]+(?:\\d+x|\\(\\d+\\))$"));

fn regex(of: &str) -> Regex {
    Regex::new(of).expect("a pattern of this library")
}

fn named(table: &[(&'static str, &'static str)], word: &Text) -> Option<&'static str> {
    table
        .iter()
        .find(|(w, _)| word.is(w))
        .map(|(_, name)| *name)
}

// Returns: The tables harness/providers/plan_names.py names: PROVIDER, SKU_TIERS, PLAN_TIERS, CHATGPT_TIERS and
//   CHATGPT_CHOICES.
#[pyfunction]
fn tables() -> [Vec<(&'static str, &'static str)>; 5] {
    [
        PROVIDERS.iter().map(|(id, name, _)| (*id, *name)).collect(),
        SKU_TIERS.into(),
        PLAN_TIERS.into(),
        CHATGPT_TIERS.into(),
        CHATGPT_CHOICES.into(),
    ]
}

// Returns: ``raw`` as a name: its words (between "_", "-" and spaces), each capitalised ("max" is "Max", "ENTERPRISE" is
//   "Enterprise"), a word with a digit first kept lower case ("5x"), one already in mixed case kept as it is.
fn title_of(py: Python<'_>, raw: &Text) -> PyResult<Text> {
    let text = soft(raw);
    let mut out = Text::default();
    let ends = |c: char| c == '_' || c == '-' || chars::is_space(u32::from(c));
    for w in text.split(ends).filter(|w| !w.is_empty()) {
        if !out.is_empty() {
            out.push(" ");
        }
        let lower = Text::from(w).lower(py)?;
        if let Some(own) = named(&WORDS, &lower) {
            out.push(own);
            continue;
        }
        let small = w.chars().any(char::is_lowercase);
        let large = w.chars().any(char::is_uppercase);
        let first = w.chars().next().map_or(0, char::len_utf8);
        if w.chars().next().is_some_and(|c| chars::is_digit(c.into())) {
            out.push(lower);
        } else if small != large {
            out.push(Text::from(&w[..first]).first_letter(true));
            out.push(Text::from(&w[first..]).lower(py)?);
        } else {
            out.push(w);
        }
    }
    Ok(out)
}

#[pyfunction]
fn title(py: Python<'_>, raw: Text) -> PyResult<Text> {
    title_of(py, &raw)
}

// Returns: The tier of a Claude plan: the subscription's type ("max", or initialize's "Claude Max") with the multiplier
//   that ``planTier`` reports ("max_20x": "Max 20x"); ``planTier`` alone when no type was given.
#[pyfunction]
fn claude_tier(py: Python<'_>, subscription: Text, plan_tier: Text) -> PyResult<Text> {
    let typed = subscription.trimmed();
    let typed = soft(&typed);
    let mut base = PROVIDER_FIRST.replace(&typed, "").into_owned();
    let mut plan = soft(&plan_tier.trimmed()).into_owned();
    // Max 20x is sold as Ultra now ("Max 20x is now called Ultra", support.claude.com/en/articles/17728952); Claude Code
    // 2.1.328 still reported max_20x (not re-read on 2.1.332).
    let low = base.to_lowercase();
    if MAX_20X.is_match(&plan) && ["", "max", "ultra"].contains(&low.as_str()) {
        return Ok("Ultra".into());
    }
    // Claude Code's planTier placeholders "other" and "max_other" name no tier of their own.
    let low = plan.to_lowercase();
    if low == "other" || low.ends_with("_other") {
        plan.clear();
    }
    let times = TIMES.captures(&plan).map(|m| m[1].to_lowercase());
    if base.is_empty() && !plan.is_empty() {
        base = PLAN_WORDS.replace_all(&plan, "").into_owned();
    }
    let tier = title_of(py, &base.into())?;
    let Some(times) = times else { return Ok(tier) };
    if crate::py::words(&soft(&tier.lower(py)?)).any(|w| w == times) {
        return Ok(tier);
    }
    Ok(joined(&[&tier, &" ", &times]).trimmed())
}

// Returns: The tier of a ChatGPT plan from the plan type Codex or the sign-in reports; "Pro" for a Pro plan whose size is
//   not said ("pro_*" words Codex does not know); another word title-cased; "" for none or "unknown".
#[pyfunction]
fn chatgpt_tier(py: Python<'_>, raw: Text) -> PyResult<Text> {
    let word = raw.trimmed().lower(py)?;
    if let Some(name) = named(&CHATGPT_TIERS, &word) {
        return Ok(name.into());
    }
    let bytes: &[u8] = word.as_ref();
    if bytes.starts_with(b"pro") && matches!(bytes.get(3), None | Some(b'_' | b'-' | b' ')) {
        return Ok("Pro".into());
    }
    title_of(py, &word)
}

// Returns: The words a plan choice on the card of ``route`` shows ("Pro $100" for "prolite"); the word title-cased where
//   Haskap has none of its own.
#[pyfunction]
fn choice_name(py: Python<'_>, route: &str, raw: Text) -> PyResult<Text> {
    if route != "chatgpt" {
        return title_of(py, &raw);
    }
    match named(&CHATGPT_CHOICES, &raw.lower(py)?) {
        Some(name) => Ok(name.into()),
        None => chatgpt_tier(py, raw),
    }
}

// Returns: GitHub Copilot's tier from what the client reports (``copilot_plan``, ``access_type_sku``): Free, Student, Pro,
//   Pro+, Max, Business or Enterprise; another word title-cased.
#[pyfunction]
fn copilot_tier(py: Python<'_>, plan: Text, sku: Text) -> PyResult<Text> {
    let plan = plan.trimmed().lower(py)?;
    let sku = sku.trimmed().lower(py)?;
    if let Some(name) = named(&SKU_TIERS, &sku) {
        // "no_access" names no plan: no tier, whatever plan word comes with it.
        return Ok(name.into());
    }
    if plan.is_empty() || plan.is("individual") {
        // A Pro+ or Max SKU on a plan reported only as "individual".
        if sku.starts_with("plus_") {
            return Ok("Pro+".into());
        }
        if sku.starts_with("max_") {
            return Ok("Max".into());
        }
    }
    if let Some(name) = named(&PLAN_TIERS, &plan) {
        return Ok(name.into());
    }
    title_of(py, if plan.is_empty() { &sku } else { &plan })
}

// What a plan is shown as: its name, its short name, its tier and its provider.
type Shown = (Text, Text, Text, &'static str);

// Returns: The plan of ``route`` as it is shown, from what its client reported: its ``tier`` (a Copilot plan's word) and what
//   goes with it (``more``: Claude's planTier, Copilot's SKU); None for a connection that is no subscription.
#[pyfunction]
fn plan(py: Python<'_>, route: &str, tier: Text, more: Text) -> PyResult<Option<Shown>> {
    let Some((_, who, without)) = PROVIDERS.into_iter().find(|(id, ..)| *id == route) else {
        return Ok(None);
    };
    let tier = match route {
        "claude-code" => claude_tier(py, tier, more)?,
        "copilot" => copilot_tier(py, tier, more)?,
        "chatgpt" => chatgpt_tier(py, tier)?,
        _ => title_of(py, &tier)?,
    };
    if tier.is_empty() {
        return Ok(Some((without.into(), without.into(), tier, who)));
    }
    // The short name is the tier without its multiplier or size ("Max" of "Max 20x", "Pro" of "Pro (200)").
    let short = SIZE.replace(&soft(&tier), "").into_owned();
    let short = if short.is_empty() {
        tier.clone()
    } else {
        short.into()
    };
    // (Kimi names its tiers after tempo marks: "Kimi Code \u{b7} Allegretto" reads better than run together.)
    let between = if route == "kimi-code" {
        " \u{b7} "
    } else {
        " "
    };
    let name = joined(&[&who, &between, &tier]);
    Ok(Some((name, short, tier, who)))
}

// What harness/providers/plan_names.py calls.
#[pymodule(name = "plan_names")]
pub mod part {
    #[pymodule_export]
    use super::{chatgpt_tier, choice_name, claude_tier, copilot_tier, plan, tables, title};
}
