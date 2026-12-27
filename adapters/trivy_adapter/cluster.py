# adapters/trivy_adapter/cluster.py
# Purpose: Trivy's scan of the person's own Kubernetes cluster (`trivy k8s --report all`), on the
#   sign-in file (kubeconfig) of their Kubernetes account: its workloads' and roles' settings, its
#   images' known vulnerabilities and secrets, and its control plane's and nodes' own versions. What a
#   run of it is given:
#   * the kubeconfig itself, checked first (checked_kubeconfig): one that starts a program to sign in
#     (exec:, as EKS's, GKE's and AKS's do) or that names other files is refused, saying how to make
#     one that works; the servers it names are all the run reaches of it (manifest
#     network.account_ports, harness.entries.run.kubeconfig_servers);
#   * the context of the task's "context:" line, else the file's own;
#   * the person's question, asked in its jail before Trivy starts its node collector, a short job it
#     runs on each node of the cluster (shim/haskap_trivy_cluster.py): a "nodes: no" line, a
#     --disable-node-collector option, or a run that cannot ask leaves the job out;
#   * its images, pulled from their registries on the web, on the cluster's own pull secrets as Trivy
#     does it, and on the person's container registry's login and GitHub account.
#   Trivy writes its cluster report as JSON, table or CycloneDX only, so its findings are made from
#   its JSON one: the shim writes it as Trivy's ordinary report, each result named by its resource,
#   which `trivy convert` turns into SARIF and the other formats. Its own summary table and its
#   cluster's CycloneDX bill of materials (formats: summary, cyclonedx) are passes of their own.
# Used by: adapters/trivy_adapter/runner.py.

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_trivy_cluster.py"
SHARED = HERE.parent / "_shared" / "injail"
PYTHON = "/usr/bin/python3"
# The reports Trivy makes of a cluster itself: {name: (--format, --report, the file's extension)}.
NATIVE = {"summary": ("table", "summary", "summary.txt"), "cyclonedx": ("cyclonedx", "all", "cdx.json")}
# The file naming what Trivy could not scan, beside its reports.
MISSED = "not-scanned.txt"
# Options that are the run's (its report's kind, its sign-in file), refused in a trivy: line too.
REFUSED = ("--report", "--kubeconfig")
CONTEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+=-]*")
FLAT = ("make one that holds everything itself: kubectl config view --minify --flatten, or for a "
        "cluster of EKS, GKE or AKS one with a service account's token (kubectl create token)")


# Returns: The kubeconfig ``text``'s clusters and contexts read ({"contexts", "current"}), when a run
#   can sign in with it alone.
# Errors: ValueError for a text that is no kubeconfig, one whose sign-in starts a program or reads
#   another file, or a ``context`` it does not have.
def checked_kubeconfig(text: str, context: str = "") -> dict:
    import yaml

    try:
        doc = yaml.safe_load(text)
        contexts = [str(c["name"]) for c in doc["contexts"]]
        clusters = [c.get("cluster") or {} for c in doc["clusters"]]
        users = [u.get("user") or {} for u in doc.get("users") or ()]
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        raise ValueError("your Kubernetes account does not hold a kubeconfig file") from None
    if any(u.get("exec") or u.get("auth-provider") for u in users):
        raise ValueError("your kubeconfig signs in by starting a program, which no run may start: "
                         + FLAT)
    outside = [k for d in (*clusters, *users) for k in (
        "certificate-authority", "client-certificate", "client-key", "tokenFile") if d.get(k)]
    if outside:
        raise ValueError(f"your kubeconfig names other files ({outside[0]}): " + FLAT)
    if any(c.get("proxy-url") for c in clusters):
        raise ValueError("your kubeconfig reaches its cluster through a proxy (proxy-url), which a "
                         "run cannot use")
    current = str(doc.get("current-context") or "")
    if context and context not in contexts:
        raise ValueError(f"your kubeconfig has no context {context!r} (it has "
                         f"{', '.join(contexts) or 'none'})")
    if not context and current not in contexts:
        raise ValueError(f"name the cluster to scan (context: {contexts[0] if contexts else '...'}): "
                         "your kubeconfig has no current one")
    return {"contexts": contexts, "current": current}


# Returns: What a scan of the cluster needs beside Trivy's usual options: ``target`` (after "k8s"),
#   ``before`` (the shim's command, which the scan's follows), ``env`` and ``ro``.
# Errors: ValueError (checked_kubeconfig), no connected Kubernetes account, or an option the run sets.
def plan(ctx, text: str, options: list[str], names: list[str]) -> SimpleNamespace:
    from adapters.trivy_adapter.runner import REPORTS, task_line
    from harness.entries import accounts, ask_person

    given = [a for a in options if a.split("=", 1)[0] in REFUSED]
    if given:
        raise ValueError(f"the task's trivy: line gives {given[0].split('=', 1)[0]}, which Haskap sets "
                         "for the run")
    config = accounts.files_for(ctx.entry.manifest).get("KUBECONFIG", "")
    if not config:
        raise ValueError("a scan of your cluster needs your Kubernetes account: connect it on "
                         "Trivy's page")
    context = task_line(text, "context")
    if context and not CONTEXT.fullmatch(context):
        raise ValueError(f"{context!r} is not a context's name")
    current = checked_kubeconfig(config, context)["current"]
    asks = (bool(getattr(ctx, "asks", False)) and not getattr(ctx, "as_check", False)
            and task_line(text, "nodes").lower() not in ("no", "off", "false")
            and not any(a.split("=", 1)[0] == "--disable-node-collector" for a in options))
    folder = ctx.outputs_dir / REPORTS
    also = [a for n in dict.fromkeys(names) if n in NATIVE for a in (
        "--also", f"{NATIVE[n][0]}|{NATIVE[n][1]}|{folder / f'trivy.{NATIVE[n][2]}'}")]
    # (Where its yes or no is kept between the run's passes.)
    before = [PYTHON, "-I", str(SHIM), "--cluster", context or current, "--nodes",
              "ask" if asks else "no", "--state", str(ctx.scratch / "node-collector"),
              "--missed", str(folder / MISSED), *also]
    folder.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        target=[*((context,) if context else ()), "--report", "all"], before=before,
        env={"HASKAP_SHARED": str(SHARED),
             **({ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE} if asks else {})},
        ro=(SHIM, SHARED))
