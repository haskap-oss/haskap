# Downloads and known sources

Every agent has **Downloads** beside Web search, Communication and Interrupts.
Workflows can set it per step, and the run freezes the effective value at Start.

- **Offline** allows no network from the agent's commands and withholds the
  download tool. Documentation and CAD Builder declare this default.
- **Package registries** allows package installs and the download tool only from
  Haskap's declared package-registry hosts.
- **Open downloads** is the default for other agents. It allows public HTTP(S)
  downloads through Haskap's vetted path and a per-call recording proxy. It does
  not allow private, LAN, loopback or cloud-metadata addresses. This widens the
  old default and tightens the old Open mode, which could reach the LAN.

## Provenance

The `download` tool follows only vetted public redirects and writes atomically
into the run's downloads folder. Its `downloads.jsonl` record includes the
requested and final URLs, SHA-256, size, content type, time and licence when it
can be detected, otherwise `unknown`. Agents use its `dl-*` id when results,
figures or papers cite downloaded data. Downloaded page text is not returned as
a search answer or hidden in the record.

Open command traffic uses the public recording proxy. `network.jsonl` records
host, port, resolved address, TLS server name, bytes and time; HTTPS contents
and URLs are not intercepted. After a command, Haskap records the SHA-256 and
size of every new or changed regular file in its writable places, with URL
`unknown` and observed hosts listed separately rather than attributed. Total
connection time and shared per-run bytes are bounded. Credentials are stripped
and writes stay inside the run's writable places.

**Approve everything** adds durable approval before every tool download,
package install, first host connection and hand-off. The Safety checker
is on by default and can be switched in **Settings → Models & usage → Safety checks**.
It examines only action metadata, the goal and assignment, never fetched pages, files or tool output. Downloaded-code execution, local or
URL installs, download-to-shell pipelines, oversized downloads and first-seen
hosts fail closed when no checker model is available. A person can override an
exact blocked action from the run page.

## Known sources and offline caches

`config/sources.yaml` is a background registry, not a Settings page and not an
approval system. A declaration names id, title, kind, URL, checksum, licence,
terms link, hosts and size limit. A download whose SHA-256 matches a real pinned
entry is marked **verified against the publisher**, including a matching file
from a mirror; every other file is **recorded, not verified against a
publisher**. No checksum or licence is invented, and `unverified` is never
accepted as a digest.

Existing verified caches, including the Oxford-IIIT Pet images and annotations,
stay available as offline copies and read-only run mounts. A matching download
is served from cache without network access and records that cache hit. Legacy
`sources.json` approval fields are ignored without deleting cached bytes or
changing old run evidence. `cache_verified(source_id, path)` still accepts an
externally authenticated file after the exact digest check and never runs in an
agent sandbox.

Known-source declarations and caches grant no model spending, web-search
permission, shell network access or access to another host.
