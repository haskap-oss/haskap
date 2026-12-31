// harness/platform/shared/native/src/entries/reach.rs
// Purpose: Which hosts a run may reach beside its own: the app and the services its inputs and the person's accounts name,
//   on which ports, and the hosts a service makes as it runs, named by their pattern.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/run.py and harness/entries/way_out.py.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::net::Ipv4Addr;

use indexmap::{IndexMap, IndexSet};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString};

use crate::data::{Any, Dict, call, dict, string, text_at};
use crate::py::Text;
use crate::url::{Split, ipv6, split};

type Services = IndexMap<String, BTreeSet<i64>>;

// This computer's own address, as a service host's name.
const LOOPBACK: [&str; 3] = ["127.0.0.1", "localhost", "::1"];

// Returns: ``text`` without the white space around it, as Python's strip() takes it off.
fn bare(text: &str) -> &str {
    text.trim_matches(crate::py::is_space)
}

// Returns: Whether ``name`` is made only of small letters, digits, "." and ``more`` (at most 253), and not empty.
fn is_plain(name: &str, more: &str) -> bool {
    let fits = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'.';
    (1..=253).contains(&name.len())
        && name
            .bytes()
            .all(|b| fits(b) || more.as_bytes().contains(&b))
}

// Returns: ``host``, this computer's name as its address (what a jail's listener for it asks its way out for).
fn at_home(host: &str) -> String {
    if host == "localhost" {
        "127.0.0.1"
    } else {
        host
    }
    .into()
}

fn port_of(url: &Split, usual: &[(&str, i64)]) -> Result<Option<i64>, ()> {
    let named = url.port()?.map(i64::from).filter(|port| *port != 0);
    let by_scheme = || usual.iter().find(|(scheme, _)| *scheme == url.scheme);
    Ok(named.or_else(|| by_scheme().map(|(_, port)| *port)))
}

// --- the person's app and services ------------------------------------------------------------------------------------

// Returns: The (host, port) the first line of ``said`` with words in it names; None when it names none.
// Errors: ValueError for a port that is none.
#[pyfunction]
fn target(said: &Bound<'_, PyString>) -> PyResult<Option<(String, i64)>> {
    let py = said.py();
    for line in said.call_method0("splitlines")?.try_iter()? {
        let line = string(&line?)?;
        let line = line.seen();
        let url = bare(&line);
        if url.is_empty() {
            continue;
        }
        let Some(parts) = split(url) else {
            return Ok(None);
        };
        let host = parts.host().to_lowercase();
        if host.is_empty() {
            return Ok(None);
        }
        let Ok(port) = port_of(&parts, &[("https", 443)]) else {
            // (Python's own words for it.)
            let parts = call(py, "urllib.parse", "urlsplit", (url,))?;
            return parts.getattr("port").map(|_| None);
        };
        return Ok(Some((host, port.unwrap_or(80))));
    }
    Ok(None)
}

// Returns: ``own`` services ({host: ports}) and those of the run's skill pack, and this computer's servers on ``local``
//   ports, which the pack's skills read.
#[pyfunction]
fn services<'py>(
    py: Python<'py>,
    own: IndexMap<String, Vec<i64>>,
    pack: IndexMap<String, Vec<i64>>,
    local: Vec<i64>,
) -> PyResult<Dict<'py>> {
    let mut of_pack = pack;
    if !local.is_empty() {
        of_pack.entry(LOOPBACK[0].into()).or_default().extend(local);
    }
    let mut all = own;
    for (host, ports) in of_pack {
        let mut joined = BTreeSet::from_iter(ports);
        joined.extend(all.get(&host).into_iter().flatten());
        all.insert(host, joined.into_iter().collect());
    }
    told(py, all)
}

fn told<'py>(
    py: Python<'py>,
    all: impl IntoIterator<Item = (String, impl IntoIterator<Item = i64>)>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    for (host, ports) in all {
        let ports: Vec<i64> = ports.into_iter().collect();
        out.set_item(host, pyo3::types::PyTuple::new(py, ports)?)?;
    }
    Ok(out)
}

// Returns: The launch request's fields for ``services`` and the run's confirmed app: the ports of those off this computer,
//   and the addresses on it that the jail listens for and carries to the way out (one for each port).
#[pyfunction]
fn service_request<'py>(
    py: Python<'py>,
    services: BTreeMap<String, Vec<i64>>,
    target: Option<(String, i64)>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    let is_here = |host: &str| LOOPBACK.contains(&host);
    let away = services.iter().filter(|(host, _)| !is_here(host));
    let away: BTreeSet<i64> = away.flat_map(|(_, ports)| ports.iter().copied()).collect();
    if !away.is_empty() {
        out.set_item("service_ports", away.into_iter().collect::<Vec<_>>())?;
    }
    let own = target.map(|(host, port)| (host, vec![port]));
    let all = services
        .into_iter()
        .chain(own)
        .filter(|(host, _)| is_here(host));
    let mut seen = HashSet::new();
    let mut here = Vec::new();
    for (host, ports) in all {
        for port in ports {
            if seen.insert(port) {
                here.push((&host, port).into_pyobject(py)?.to_list());
            }
        }
    }
    if !here.is_empty() {
        out.set_item("target_forward", here)?;
    }
    Ok(out)
}

// Returns: [(host, port)] of the API servers a kubeconfig names (``named``: its clusters' ``server`` texts), https unless
//   one says http, this computer's name as its address.
#[pyfunction]
fn kubeconfig_servers(named: Vec<Text>) -> Vec<(String, i64)> {
    let read = |server: Text| {
        let server = server.seen();
        let whole = if server.contains("://") {
            server.into()
        } else {
            format!("https://{server}")
        };
        let parts = split(&whole)?;
        let host = parts.host();
        let host = host.trim_end_matches('.');
        let port = port_of(&parts, &[("http", 80)]).ok()?.unwrap_or(443);
        (port != 53 && is_plain(host, ":-")).then(|| (at_home(host), port))
    };
    named.into_iter().filter_map(read).collect()
}

// Returns: {host: ports} the settings ``env`` of the person's accounts name: each variable of ``named`` on its ports there,
//   and on the port its own value or its account's <PREFIX>_PORT gives; ``clusters``: the API servers each Kubernetes
//   sign-in file names, by variable.
#[pyfunction]
fn account_services<'py>(
    py: Python<'py>,
    named: IndexMap<String, Vec<i64>>,
    env: Dict<'py>,
    clusters: HashMap<String, Vec<(String, i64)>>,
) -> PyResult<Dict<'py>> {
    let mut out = Services::new();
    let mut add = |host: String, ports: &[i64]| out.entry(host).or_default().extend(ports);
    for (var, ports) in named {
        if var.ends_with("KUBECONFIG") {
            for (host, port) in clusters.get(&var).into_iter().flatten() {
                add(host.clone(), &[*port]);
            }
            continue;
        }
        let value = text_at(&env, &var)?;
        if var.ends_with("_CONNECTION_STRING") {
            // (One with no endpoint of its own, its default hosts, adds nothing here.)
            let found = call(
                py,
                "harness.entries.intercept",
                "connection_endpoints",
                (value,),
            )?;
            for one in found.try_iter()? {
                let (_, host, port): (Any<'_>, String, i64) = one?.extract()?;
                add(at_home(&host), &[port]);
            }
            continue;
        }
        if var.ends_with("_URL") {
            let value = call(py, "harness.entries.intercept", "bare_address", (value,))?;
            let value: Text = value.extract()?;
            let Some(parts) = split(&value.seen()) else {
                continue;
            };
            let usual = [("https", 443), ("wss", 443), ("http", 80), ("ws", 80)];
            let host = parts.host().to_lowercase();
            let host = host.trim_end_matches('.');
            if let Ok(Some(port)) = port_of(&parts, &usual)
                && port != 53
                && is_plain(host, ":-")
            {
                add(at_home(host), &[port]);
            }
            continue;
        }
        let host = value.seen();
        let mut host = bare(&host).to_lowercase().trim_end_matches('.').to_string();
        let mut own = ports;
        let has_port_beside = var.ends_with("_HOST") || var.ends_with("_SERVER");
        if !has_port_beside && has_scheme_or_port(&host) {
            // (A container registry's authority: registry.lan:5000, https://registry.lan/.)
            let whole = if host.contains("://") {
                host
            } else {
                format!("//{host}")
            };
            let Some(parts) = split(&whole) else {
                continue;
            };
            let Ok(port) = parts.port() else {
                continue;
            };
            own.extend(port.map(i64::from).filter(|port| ![0, 53].contains(port)));
            host = at_home(parts.host().trim_end_matches('.'));
        }
        if !is_plain(&host, "-") {
            continue;
        }
        if has_port_beside {
            let prefix = var.rsplit_once('_').map_or(&*var, |(before, _)| before);
            let given = text_at(&env, &format!("{prefix}_PORT"))?.into_pyobject(py)?;
            let given = given.call_method0("strip")?;
            if given.call_method0("isdigit")?.is_truthy()? {
                let port = py.get_type::<PyInt>().call1((given,))?.extract::<i64>();
                own.extend(
                    port.into_iter()
                        .filter(|port| (1..=65535).contains(port) && *port != 53),
                );
            }
        }
        add(host, &own);
    }
    told(py, out)
}

// Returns: Whether ``host`` is a host with http:// or https:// before it, or a port after it.
fn has_scheme_or_port(host: &str) -> bool {
    let with_port = |(host, port): (&str, &str)| {
        is_plain(host, "-")
            && (1..=5).contains(&port.len())
            && port.bytes().all(|b| b.is_ascii_digit())
    };
    host.starts_with("https://")
        || host.starts_with("http://")
        || host.rsplit_once(':').is_some_and(with_port)
}

// Returns: The https host account setting ``var`` names with ``value``: a connection string's Blob service, else its
//   address's; "" for none.
#[pyfunction]
fn account_host(py: Python<'_>, var: &str, value: Text) -> PyResult<Text> {
    let https = |address: Text| -> PyResult<Text> {
        call(py, "harness.entries.intercept", "_https_host", (address,))?.extract()
    };
    if !var.ends_with("_CONNECTION_STRING") {
        return https(value);
    }
    let value = value.seen();
    let of = |piece: &str| {
        Some(piece.split_once('=')?).map(|(k, v)| (bare(k).to_lowercase(), bare(v).to_string()))
    };
    let fields: HashMap<String, String> = value.split(';').filter_map(of).collect();
    let field = |name: &str| fields.get(name).filter(|value| !value.is_empty());
    if let Some(own) = field("blobendpoint") {
        return https(own.clone().into());
    }
    let is_stand_in = field("usedevelopmentstorage").is_some_and(|is| is.to_lowercase() == "true");
    match field("accountname") {
        Some(name) if !is_stand_in => {
            let end = field("endpointsuffix").map_or("core.windows.net", |end| end);
            https(format!("{}.blob.{end}", name.to_lowercase()).into())
        }
        _ => Ok(Text::default()),
    }
}

// --- hosts named by a pattern -----------------------------------------------------------------------------------------

// Returns: Whether ``text`` is what ``pattern`` says, each "*" of it one or more small letters, digits and "-".
fn fits(pattern: &[u8], text: &[u8]) -> bool {
    let is_part = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-';
    // (The places of ``pattern`` that what was read of ``text`` may have come to; "*" stays where it is.)
    let mut at = vec![false; pattern.len() + 1];
    at[0] = true;
    for b in text {
        let mut next = vec![false; pattern.len() + 1];
        for n in (0..pattern.len()).filter(|n| at[*n]) {
            if pattern[n] == b'*' && is_part(b) {
                next[n] = true;
                next[n + 1] = true;
            } else if pattern[n] == *b && *b != b'*' {
                next[n + 1] = true;
            }
        }
        at = next;
    }
    at[pattern.len()]
}

// A pattern of host names, read.
#[pyclass(frozen, from_py_object)]
#[derive(Clone)]
struct Pattern(String);

impl Pattern {
    // Returns: The pattern ``text`` writes; None for one that is not: its last two labels are exact, no label is empty.
    fn of(text: &str) -> Option<Pattern> {
        let own = bare(text).to_lowercase();
        let own = own.trim_end_matches('.');
        let labels: Vec<&str> = own.split('.').collect();
        let is_one = labels.len() >= 3
            && labels.iter().all(|label| !label.is_empty())
            && labels
                .iter()
                .rev()
                .take(2)
                .all(|label| !label.contains('*'))
            && is_plain(own, "*-")
            && !own.contains("**");
        is_one.then(|| Pattern(own.into()))
    }
}

#[pymethods]
impl Pattern {
    // Returns: Whether host name ``host`` (small letters) is one the pattern names.
    #[pyo3(name = "match")]
    fn matches(&self, host: &str) -> bool {
        fits(self.0.as_bytes(), host.as_bytes())
    }
}

// Returns: Host pattern ``pattern`` read. Errors: ValueError for one that is not one.
#[pyfunction]
fn pattern_matcher(pattern: &Bound<'_, PyString>) -> PyResult<Pattern> {
    let text: Text = pattern.extract()?;
    let read = || Pattern::of(&text.seen());
    read().ok_or_else(|| match pattern.repr() {
        Ok(shown) => PyValueError::new_err(format!("{shown} is not a host pattern")),
        Err(e) => e,
    })
}

// Returns: Whether pattern ``asked`` names only hosts pattern ``declared`` names: label for label the same, or one without
//   a "*" that the label of ``declared`` fits.
#[pyfunction]
fn covers(declared: Text, asked: Text) -> bool {
    let (declared, asked) = (declared.seen(), asked.seen());
    if Pattern::of(&asked).is_none() {
        return false;
    }
    let (declared, asked) = (bare(&declared).to_lowercase(), bare(&asked).to_lowercase());
    let label = |(declared, asked): (&str, &str)| {
        declared == asked || (!asked.contains('*') && fits(declared.as_bytes(), asked.as_bytes()))
    };
    declared.split('.').count() == asked.split('.').count()
        && declared.split('.').zip(asked.split('.')).all(label)
}

// Returns: Whether ``host`` is an address (or this computer's name), not a name to look up.
#[pyfunction]
fn is_address(host: Text) -> bool {
    let host = host.seen();
    let own = host.trim_matches(['[', ']']);
    let is_ipv6 = ipv6(own).is_some() && !own.contains('/');
    host.to_lowercase() == "localhost" || own.parse::<Ipv4Addr>().is_ok() || is_ipv6
}

// Returns: The pattern of ``patterns`` (each with itself read) that host name ``host`` is one of, else "".
#[pyfunction]
fn matching(host: Text, patterns: Vec<(Text, Pattern)>) -> Text {
    let host = host.seen();
    let own = host.trim_matches(['[', ']']).to_lowercase();
    let own = own.trim_end_matches('.');
    if is_address(own.to_string().into()) {
        return Text::default();
    }
    let found = patterns.into_iter().find(|(_, read)| read.matches(own));
    found.map(|(pattern, _)| pattern).unwrap_or_default()
}

// Returns: Whether ``name`` is a WHOIS server's: a label before its last is "whois" or begins "whois-".
#[pyfunction]
fn whois_name(name: Text) -> bool {
    let name = name.seen().to_lowercase();
    let labels: Vec<&str> = name.trim_end_matches('.').split('.').collect();
    let is_whois = |label: &&str| *label == "whois" || label.starts_with("whois-");
    labels.len() >= 2
        && labels.iter().all(|label| !label.is_empty())
        && labels[..labels.len() - 1].iter().any(is_whois)
}

// Returns: The name a redirected connection's client gave in request head ``head`` (X-Haskap-Name), else "".
#[pyfunction]
fn named(head: &[u8]) -> String {
    let bare = |piece: &[u8]| -> String {
        let is_blank = |c: char| " \t\n\r\x0b\x0c".contains(c);
        let piece: String = piece.iter().map(|b| char::from(*b)).collect();
        piece.trim_matches(is_blank).to_ascii_lowercase()
    };
    let ends = memchr::memmem::find_iter(head, b"\r\n");
    for start in ends.map(|end| end + 2) {
        let end = memchr::memmem::find(&head[start..], b"\r\n").map_or(head.len(), |n| start + n);
        let line = &head[start..end];
        let cut = memchr::memchr(b':', line).unwrap_or(line.len());
        if bare(&line[..cut]) == "x-haskap-name" {
            let name = bare(line.get(cut + 1..).unwrap_or_default());
            let is_name = name
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || ".-".contains(c));
            return if is_name { name } else { String::new() };
        }
    }
    String::new()
}

// What an account's service makes as it runs, as harness.entries.way_out has it.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Tables {
    // The patterns and the fixed hosts of each account's service, and the patterns of a service the inputs name.
    patterns: HashMap<String, Vec<String>>,
    hosts: HashMap<String, Vec<String>>,
    inputs: HashMap<String, Vec<String>>,
}

// Returns: (the patterns, the fixed hosts, why; "" for none) the run is given of those it asks for (``asked``) and those
//   of the connected accounts its pack's own tools need (``by_account``), or (None, None, the first pattern it may not have):
//   ``given`` are the hosts its inputs name, ``requested`` the patterns its task asked for, ``mine`` the connected
//   accounts with their titles.
#[pyfunction]
fn account_patterns(
    asked: Vec<String>,
    given: BTreeSet<String>,
    requested: Vec<String>,
    by_account: BTreeSet<String>,
    mine: BTreeMap<String, String>,
    tables: Tables,
) -> (Option<Vec<String>>, Option<Vec<String>>, String) {
    let of =
        |all: &HashMap<String, Vec<String>>, key: &str| all.get(key).cloned().unwrap_or_default();
    let is_in = |all: &[String], one: &str| {
        all.iter()
            .any(|declared| covers(declared.clone().into(), one.to_string().into()))
    };
    let (mut patterns, mut hosts, mut names) = (IndexSet::new(), IndexSet::new(), IndexSet::new());
    let (mut servers, mut from_inputs, mut from_request) =
        (IndexSet::new(), IndexSet::new(), IndexSet::new());
    for one in asked {
        if let Some(host) = given
            .iter()
            .find(|host| is_in(&of(&tables.inputs, host), &one))
        {
            servers.insert(host.clone());
            from_inputs.insert(one);
        } else if is_in(&requested, &one) {
            // (Named only as it runs by what it reads, which its task asked for.)
            from_request.insert(one);
        } else if let Some(owner) = mine.keys().find(|a| is_in(&of(&tables.patterns, a), &one)) {
            names.insert(owner);
            patterns.insert(one);
        } else {
            return (None, None, one);
        }
    }
    for account in mine.keys().filter(|account| by_account.contains(*account)) {
        patterns.extend(of(&tables.patterns, account));
        hosts.extend(of(&tables.hosts, account));
        names.insert(account);
    }
    let listed = |all: &IndexSet<String>| all.iter().cloned().collect::<Vec<_>>().join(", ");
    let mut whys = Vec::new();
    if !patterns.is_empty() || !hosts.is_empty() {
        let titles: IndexSet<String> = names.iter().map(|a| mine[*a].clone()).collect();
        let both = [listed(&hosts), listed(&patterns)];
        let both: Vec<_> = both.into_iter().filter(|part| !part.is_empty()).collect();
        whys.push(format!(
            "your {} account's service: {} (made as it runs)",
            listed(&titles),
            both.join(", ")
        ));
    }
    if !from_inputs.is_empty() {
        let (servers, from) = (listed(&servers), listed(&from_inputs));
        whys.push(format!(
            "what its inputs name ({servers}) answers from: {from}"
        ));
    }
    if !from_request.is_empty() {
        let start = "what it reads names as it runs, which its task asked for (remote tests: on): ";
        whys.push(format!("{start}{}", listed(&from_request)));
    }
    if whys.is_empty() {
        return (Some(Vec::new()), Some(Vec::new()), String::new());
    }
    patterns.extend(from_inputs);
    patterns.extend(from_request);
    let why = format!("{}, for this run alone", whys.join("; "));
    (
        Some(patterns.into_iter().collect()),
        Some(hosts.into_iter().collect()),
        why,
    )
}

// --- what a gate saw --------------------------------------------------------------------------------------------------

// Returns: (how many connections of ``seen`` (a gate's rows) each host was allowed, of ``own`` hosts alone when given; that
//   in words, by name).
#[pyfunction]
#[pyo3(signature = (seen, own=None))]
fn reached<'py>(seen: &Any<'py>, own: Option<HashSet<Text>>) -> PyResult<(Dict<'py>, Text)> {
    let py = seen.py();
    let mut all: IndexMap<Text, i64> = IndexMap::new();
    for row in seen.try_iter()? {
        let row = row?.cast_into::<PyDict>()?;
        if !row
            .get_item("allowed")?
            .map_or(Ok(false), |is| is.is_truthy())?
        {
            continue;
        }
        let target = text_at(&row, "target")?;
        let target: &[u8] = target.as_ref();
        let end = target.iter().rposition(|b| *b == b':').unwrap_or(0);
        let host = Text::part(&target[..end]);
        if own.as_ref().is_none_or(|own| own.contains(&host)) {
            *all.entry(host).or_default() += 1;
        }
    }
    let out = dict!(py, {});
    for (host, n) in &all {
        out.set_item(host, n)?;
    }
    all.sort_keys();
    let mut words = Text::default();
    for (n, (host, times)) in all.iter().enumerate() {
        words.push(if n == 0 { "" } else { ", " });
        words.push(host);
        words.push(format!(" ({times})"));
    }
    Ok((out, words))
}

// What harness/entries/run.py and harness/entries/way_out.py call.
#[pymodule(name = "reach")]
pub mod part {
    #[pymodule_export]
    use super::{
        account_host, account_patterns, account_services, covers, is_address, kubeconfig_servers,
        matching, named, pattern_matcher, reached, service_request, services, target, whois_name,
    };
}
