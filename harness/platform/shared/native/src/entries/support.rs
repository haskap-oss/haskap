// harness/platform/shared/native/src/entries/support.rs
// Purpose: Whether what an entry's adapter does covers a connection and a compute, on any computer: the exceptions its
//   manifest lists, the routes its requests take, the sandbox needs Haskap gives, a skill pack by its hosts. Worked out
//   for every connection of an entry in one call: the Catalog and the planner ask it of each entry at once.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/support.py.

use std::cell::OnceCell;
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::manifest::EntryManifest;
use crate::data::{Any, Dict, call, dict, items};
use crate::model;
use crate::said::Said;

const SUPPORT: &str = "harness.entries.support";
const PACKS: &str = "harness.entries.packs";

// The plans an entry with a model client of its own can be re-hosted on (each request answered by a turn of the plan's
// own runtime: harness.entries.rehost), and the client protocols re-hosting answers.
// Antigravity's own client (the Antigravity CLI) is not a catalog entry either: an entry reaches it only re-hosted, each
// request answered by a turn of the CLI (harness.subscription.antigravity_runtime).
// GitHub Copilot's own client (the GitHub Copilot CLI) is not a catalog entry, and offers no local endpoint of Copilot's
// models: an entry with a model client of its own reaches Copilot only re-hosted, each request answered by a turn of the
// CLI with the entry's tools.
const REHOST_PLANS: &[&str] = &[
    "claude_sub",
    "chatgpt_sub",
    "kimi_sub",
    "glm_sub",
    "copilot_sub",
    "antigravity_sub",
];
// The connections (not plans) an entry's requests are translated for: its client's protocol into the Chat Completions
// the connection speaks, through the proxy's ordinary path. OpenRouter and a local model's server both speak only Chat
// Completions.
const TRANSLATED: &[&str] = &["openrouter", "local"];
const REHOST_PROTOCOLS: &[&str] = &[
    "openai-chat",
    "litellm",
    "openai-responses",
    "anthropic-messages",
    "gemini",
];
// The plans an entry may use "natively", and the pinned toolchain that is the plan's own official client: only an entry
// that IS that client may use the plan that way (its requests relayed by Haskap's proxy with the plan's token, which
// never enters its jail: harness.runtime.proxy.PLAN_RELAY). A plan missing here is not built for entries yet.
const NATIVE_CLIENTS: &[(&str, &str)] = &[("chatgpt_sub", "codex"), ("claude_sub", "claude-code")];
// How each plan's own client reaches it from its jail. "relay": through Haskap's model proxy, which sends its requests
// with the plan's token (harness.runtime.proxy.PLAN_RELAY); the entry holds only its grant. "gate": through an allow-list
// gate to the plan's own hosts alone (harness.subscription.zai_gate: CONNECT on port 443, the TLS session the client's
// own), with the client's own sign-in in its sandbox (manifest Sandbox.signin), because the plan's rules let only that
// client hold or send its credential (docs/models/providers-policy.md, Claude subscription through Claude Code). On a
// machine the gated plan's own client is relayed instead (MACHINE_RELAY), its sign-in kept on this computer.
const NATIVE_WAY: &[(&str, &str)] = &[("chatgpt_sub", "relay"), ("claude_sub", "gate")];
// The gated plans whose own client, run on a machine, is relayed there instead: its requests go through Haskap's model
// proxy (through the machine's tunnel), which sends them with the plan's sign-in on this computer
// (harness.runtime.proxy.PLAN_RELAY, harness.subscription.claude_relay); the sign-in never leaves this computer, and the
// jail there holds only the run's grant.
const MACHINE_RELAY: &[&str] = &["claude_sub"];
// The sandbox needs Haskap gives on a machine too: a display is an Xvfb of its own there (harness.entries.remote_agent),
// the GPU the machine's own; a browser stays on this computer with its relay, and the jail there reaches it through the
// tunnel home (harness.entries.broker); a container daemon is the pinned Podman in a sandbox of its own there, started by
// the machine's agent before the jail, its way out and the run's services the jail's own tunnels home
// (harness.entries.remote); a container engine (an entry's own, or a skill pack's for its container tools) and a skill
// pack's service stack are Haskap's own there, started by the machine's agent before the jail, their pinned images pulled
// there by digest through the run's pull gate home into the entry's own image store, every container command checked by
// the run's risk service through the tunnel home. A container root is given only on this computer so far.
// A machine appliance is given ONLY on a machine (never on this computer): the machine's own container daemon (its real
// Docker) runs the appliance's containers, each its own user, which Haskap's single-UID daemon cannot; the machine's agent
// pulls its pinned images there by digest and binds that daemon's socket into the entry's jail
// (harness.entries.remote._appliance_request).
const REMOTE_NEEDS: &[&str] = &[
    "display",
    "gpu",
    "browser",
    "container-daemon",
    "container-engine",
    "service-stack",
    "machine-appliance",
];

fn named<'a>(of: &[(&str, &'a str)], name: &str) -> Option<&'a str> {
    of.iter().find(|(n, _)| *n == name).map(|(_, is)| *is)
}

// Returns: The manifest ``m`` is.
fn manifest(m: &Any<'_>) -> PyResult<Arc<EntryManifest>> {
    model::of(m).ok_or_else(|| pyo3::exceptions::PyTypeError::new_err("not an entry's manifest"))
}

// Returns: The sandbox needs of ``m``, with the GPU when it requires one.
fn needs_of(m: &EntryManifest) -> Vec<&str> {
    let mut wanted: Vec<&str> = m.sandbox.needs.iter().map(|n| &**n).collect();
    if *m.compute.gpu == *"required" && !wanted.contains(&"gpu") {
        wanted.push("gpu");
    }
    wanted
}

fn is_pack(m: &EntryManifest) -> bool {
    *m.kind == *"skill-pack"
}

fn protocol(m: &EntryManifest) -> &str {
    m.models.as_ref().map_or("", |models| &models.protocol)
}

fn route<'m>(m: &'m EntryManifest, connection: &str) -> Option<&'m str> {
    let models = m.models.as_ref()?;
    models.connections.get(connection).map(|route| &**route)
}

// Returns: Whether ``m`` on ``connection`` is the gated plan's own client itself, which a machine runs relayed
//   (MACHINE_RELAY), not through a gate with the sign-in in its jail.
fn is_relayed_on_machine(m: &EntryManifest, connection: &str) -> bool {
    MACHINE_RELAY.contains(&connection)
        && named(NATIVE_CLIENTS, connection) == Some(&*m.install.toolchain)
        && route(m, connection) == Some("native")
}

// The hosts of a pack (harness.entries.packs.hosts) and the manifest of each.
struct Hosts<'py> {
    found: Any<'py>,
    hosts: Vec<(Arc<EntryManifest>, Any<'py>)>,
}

// What is asked: of which compute, and what Haskap has.
struct Asked<'a, 'py> {
    // The hosts of the pack that is asked about, once they were needed.
    hosts: OnceCell<Hosts<'py>>,
    compute: &'a str,
    // The connection kinds Haskap has (support.AVAILABLE_CONNECTIONS).
    available: &'a Any<'py>,
}

// What stands for one connection of an entry: why its adapter does not run it there (None: it does), and which of a
//   pack's hosts do.
type Cell<'py> = (Option<Any<'py>>, Vec<usize>);

impl<'py> Asked<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.available.py()
    }

    // Returns: Sentence ``key`` of ``m``, kept with its saying.
    fn said(&self, key: &str, values: Dict<'py>) -> PyResult<Option<Any<'py>>> {
        Ok(Some(Said::of(self.py(), SUPPORT)?.kept(key, values)?))
    }

    // Returns: As said, with sentence ``why`` as its part "why".
    fn lacks(&self, key: &str, why: &str, values: Dict<'py>) -> PyResult<Option<Any<'py>>> {
        let why = Said::of(self.py(), SUPPORT)?.saying(why, PyDict::new(self.py()))?;
        values.set_item("why", why)?;
        self.said(key, values)
    }

    // Returns: ``connection`` as a part of a sentence.
    fn name(&self, connection: &str) -> PyResult<Any<'py>> {
        call(self.py(), SUPPORT, "_connection_said", (connection,))
    }

    // Returns: Why the adapter of ``m`` (or Haskap) does not run it on ``connection``: an exception its manifest lists,
    //   else a gap (``gap``).
    fn refusal(&self, m: &EntryManifest, is: &Any<'py>, connection: &str) -> PyResult<Cell<'py>> {
        let excepted = m.exceptions.iter().find(|x| {
            *x.connection == *connection && x.compute.iter().any(|c| **c == *self.compute)
        });
        let Some(x) = excepted else {
            return self.gap(m, is, connection);
        };
        // (The reason is its manifest's, as written.)
        let key = if self.compute == "machine" {
            "excepted_on_machine"
        } else {
            "excepted"
        };
        let connection = self.name(connection)?;
        let said = dict!(self.py(), {"name" => &*m.name, "connection" => connection,
            "reason" => &*x.reason});
        Ok((self.said(key, said)?, vec![]))
    }

    // Returns: What the adapter or Haskap does not do for ``m`` on ``connection``, whatever its manifest excepts.
    fn gap(&self, m: &EntryManifest, is: &Any<'py>, connection: &str) -> PyResult<Cell<'py>> {
        let mut hosts = Vec::new();
        // An entry that calls no model never uses its connection: it works on every one.
        if protocol(m) != "none" || is_pack(m) {
            let (why, able) = self.connection_gap(m, is, connection)?;
            if why.is_some() {
                return Ok((why, vec![]));
            }
            hosts = able;
        }
        // (Whether its adapter runs on this compute at all is a declared category of the entry, not a gap:
        // support.compute_refusal.)
        if self.compute == "machine" && m.compute.machine {
            return Ok((self.machine_gap(m, connection)?, hosts));
        }
        Ok((None, hosts))
    }

    // Returns: Why the model traffic of ``m`` cannot use ``connection`` on any computer; a skill pack's is that none of
    //   its host agents can.
    fn connection_gap(
        &self,
        m: &EntryManifest,
        is: &Any<'py>,
        connection: &str,
    ) -> PyResult<Cell<'py>> {
        let py = self.py();
        if !self.available.contains(connection)? {
            let said = dict!(py, {"connection" => self.name(connection)?});
            return Ok((self.said("no_connection", said)?, vec![]));
        }
        if is_pack(m) {
            return self.hosts_gap(is, connection);
        }
        let Some(models) = &m.models else {
            let why = "'NoneType' object has no attribute 'connections'";
            return Err(pyo3::exceptions::PyAttributeError::new_err(why));
        };
        let Some(route) = route(m, connection) else {
            let connection = connection.to_string();
            return Err(pyo3::exceptions::PyKeyError::new_err(connection));
        };
        let protocol: &str = &models.protocol;
        let of = || {
            let connection = self.name(connection)?;
            PyResult::Ok(dict!(py, {"name" => &*m.name, "connection" => connection}))
        };
        let why = match route {
            "unsupported" => self.said("unsupported", of()?)?,
            "proxy" => {
                let unreached = call(py, SUPPORT, "_reached_not", (protocol, connection))?;
                if !unreached.is_truthy()? {
                    return Ok((None, vec![]));
                }
                let names: Vec<String> = unreached.extract()?;
                let said = dict!(py, {"name" => &*m.name, "protocol" => protocol,
                    "providers" => names.join(", "), "connection" => self.name(connection)?});
                self.said("unreached", said)?
            }
            "rehost"
                if !REHOST_PLANS.contains(&connection) && !TRANSLATED.contains(&connection) =>
            {
                self.said("untranslated", of()?)?
            }
            "rehost" if !REHOST_PROTOCOLS.contains(&protocol) => {
                let said = dict!(py, {"name" => &*m.name, "protocol" => protocol});
                self.said("not_rehosted", said)?
            }
            "native" => match named(NATIVE_CLIENTS, connection) {
                None => self.lacks("on_connection", "needs_native", of()?)?,
                // The plan's own client itself, or an orchestrator whose sub-agents it is (manifest ``agents``: its
                // pinned binary, configured as its own adapter does).
                Some(client)
                    if *m.install.toolchain != *client
                        && !m.agents.iter().any(|a| **a == *client) =>
                {
                    self.said("not_its_client", of()?)?
                }
                Some(_) => None,
            },
            _ => None,
        };
        Ok((why, vec![]))
    }

    // Returns: What none of the hosts of pack ``pack`` does on ``connection``, or which of them do.
    fn hosts_gap(&self, pack: &Any<'py>, connection: &str) -> PyResult<Cell<'py>> {
        let py = self.py();
        if self.hosts.get().is_none() {
            let found = call(py, PACKS, "found_hosts", (pack,)).and_then(|found| {
                let hosts = items(&found)?;
                let one = |host: &Any<'py>| {
                    let is = host.getattr("manifest")?;
                    Ok((manifest(&is)?, is))
                };
                let hosts = hosts.iter().map(one).collect::<PyResult<_>>()?;
                Ok(Hosts { found, hosts })
            });
            let found = match found {
                Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => {
                    return Ok((Some(e.value(py).str()?.into_any()), vec![]));
                }
                found => found?,
            };
            let _ = self.hosts.set(found);
        }
        let Some(Hosts { found, hosts }) = self.hosts.get() else {
            return Ok((None, vec![]));
        };
        let (mut able, whys) = (vec![], PyList::empty(py));
        for (n, (host, is)) in hosts.iter().enumerate() {
            match self.refusal(host, is, connection)?.0 {
                None => able.push(n),
                Some(why) => whys.append(why)?,
            }
        }
        if able.is_empty() {
            let why = call(py, PACKS, "_runs_on", (pack, found, whys))?;
            return Ok((Some(why), vec![]));
        }
        Ok((None, able))
    }

    // Returns: What Haskap does not give ``m`` on a machine on ``connection``: a sandbox need given only on this computer
    //   (a container root), or the plan's own sign-in (which never leaves this computer). Whether a machine can be used
    //   now is support.here_refusal's; a GPU, a display's X server and the exec check are checked on the machine when a
    //   run is placed there.
    fn machine_gap(&self, m: &EntryManifest, connection: &str) -> PyResult<Option<Any<'py>>> {
        let py = self.py();
        if needs_of(m).iter().any(|need| !REMOTE_NEEDS.contains(need)) {
            let of = dict!(py, {"name" => &*m.name});
            return self.lacks("here_only", "needs_container", of);
        }
        // (An orchestrator that can run OpenCode reaches the plan through it there, re-hosted, as OpenCode itself does
        // on every connection: adapters/_shared/host_agents.choose. The plan's own client itself, the pinned Claude Code,
        // is relayed there: real Claude Code on the machine, its requests through Haskap's proxy here, which adds the
        // plan's sign-in that stays on this computer: is_relayed_on_machine.)
        let own_signin = !is_pack(m)
            && protocol(m) != "none"
            && route(m, connection) == Some("native")
            && named(NATIVE_WAY, connection) == Some("gate")
            && !is_relayed_on_machine(m, connection)
            && !m.agents.iter().any(|a| **a == *"opencode");
        if !own_signin {
            return Ok(None);
        }
        let connection = self.name(connection)?;
        let said = dict!(py, {"name" => &*m.name, "connection" => connection});
        self.said("signin_stays_here", said)
    }
}

#[pymodule(submodule, name = "support")]
pub mod part {
    use super::*;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        let pairs = |of: &[(&str, &str)]| {
            let out = PyDict::new(py);
            for (name, is) in of {
                out.set_item(name, is)?;
            }
            PyResult::Ok(out)
        };
        module.add("REHOST_PLANS", REHOST_PLANS)?;
        module.add("TRANSLATED", TRANSLATED)?;
        module.add("REHOST_PROTOCOLS", REHOST_PROTOCOLS)?;
        module.add("NATIVE_CLIENTS", pairs(NATIVE_CLIENTS)?)?;
        module.add("NATIVE_WAY", pairs(NATIVE_WAY)?)?;
        module.add("MACHINE_RELAY", MACHINE_RELAY)?;
        module.add("REMOTE_NEEDS", REMOTE_NEEDS)
    }

    // Returns: For each of ``connections``, why the adapter of ``m`` (or Haskap) does not run it there on ``compute`` on
    //   any computer (None: it does), and for a pack which of its hosts (packs.hosts) do. ``available``: the connection
    //   kinds Haskap has. ``excepted``: with the exceptions its manifest lists.
    #[pyfunction]
    fn cells<'py>(
        m: &Any<'py>,
        connections: Vec<String>,
        compute: &str,
        available: &Any<'py>,
        excepted: bool,
    ) -> PyResult<Vec<Cell<'py>>> {
        let own = manifest(m)?;
        let asked = Asked {
            hosts: OnceCell::new(),
            compute,
            available,
        };
        let one = |c: &String| match excepted {
            true => asked.refusal(&own, m, c),
            false => asked.gap(&own, m, c),
        };
        connections.iter().map(one).collect()
    }

    #[pyfunction]
    fn needs_of<'py>(m: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(m.py(), super::needs_of(&*manifest(m)?))
    }

    // Returns: Whether every command ``m`` starts is checked as it starts (controls.risky_commands "execve-audit", or a
    //   pack's exec_check).
    #[pyfunction]
    fn checks_at_exec(m: &Any<'_>) -> PyResult<bool> {
        let m = manifest(m)?;
        let audited = m.controls.get("risky_commands");
        Ok(audited.is_some_and(|how| **how == *"execve-audit")
            || m.pack.as_ref().is_some_and(|pack| pack.exec_check))
    }

    #[pyfunction]
    fn relayed_on_machine(m: &Any<'_>, connection: &str) -> PyResult<bool> {
        Ok(is_relayed_on_machine(&*manifest(m)?, connection))
    }
}
