# adapters/trivy_adapter/shim/haskap_trivy_cluster.py
# Purpose: Runs inside Trivy's jail (with the system's python3, standard library only) for its scan of
#   the person's Kubernetes cluster: runs one pass of `trivy k8s` (the COMMAND given) on their
#   kubeconfig, which Haskap wrote as a private file of the run (KUBECONFIG). Before the first pass
#   it asks the person whether Trivy may start its node collector (a job on each node of their
#   cluster, which Trivy removes once it has read the node's settings), naming the job's image and
#   namespace; without their yes, every pass runs with --disable-node-collector. A pass that writes
#   Trivy's cluster report as JSON has it rewritten as Trivy's ordinary report, one `trivy convert`
#   reads: its results one after another, each named by its resource (<namespace>/<kind>/<name>), the
#   cluster's own report kept beside it. What Trivy says it could not scan is listed in MISSED.
# Used by: adapters/trivy_adapter/cluster.py (the command it gives haskap_trivy_reports.py).
#
#   python3 -I haskap_trivy_cluster.py --cluster NAME --nodes ask|no --state FILE --missed FILE
#       [--also FORMAT|REPORT|PATH ...] -- TRIVY k8s ... --format FORMAT --output PATH
#
#   Each --also is one more pass after a JSON one: Trivy's own report of the cluster in another format.
# Exit codes: Trivy's own of the first pass that failed, else 0.

from __future__ import annotations

import json
import os
import subprocess
import sys

YES, NO = "Start the job", "Scan without it"
# Trivy's own defaults for its job (pkg/flag/kubernetes_flags.go).
IMAGE, NAMESPACE = "ghcr.io/aquasecurity/node-collector:0.3.1", "trivy-temp"


# Returns: The value of ``flag`` in ``command``, or ``default``.
def value(command: list[str], flag: str, default: str) -> str:
    for i, a in enumerate(command):
        if a == flag and i + 1 < len(command):
            return command[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return default


# Returns: Whether the person says yes to Trivy's node collector on ``cluster`` (False for no answer).
def may_collect(cluster: str, command: list[str]) -> bool:
    sys.path.append(os.environ.get("HASKAP_SHARED", ""))
    try:
        import haskap_ask_mcp
    except ImportError:
        return False
    image = value(command, "--node-collector-imageref", IMAGE)
    space = value(command, "--node-collector-namespace", NAMESPACE)
    print("Haskap: Asking you about Trivy's job on your nodes", flush=True)
    got = haskap_ask_mcp.ask(
        f"To check your nodes' own settings, Trivy would start a short job on each node of your "
        f"cluster {cluster}: the image {image}, in the namespace {space}, which reads the node's "
        "Kubernetes files and settings and is removed when it is done. Its other checks change "
        "nothing in your cluster and run either way.",
        [{"label": YES, "detail": "It creates the namespace, a service account and the jobs."},
         {"label": NO, "detail": "Your nodes' settings are not checked."}], False)
    return bool(got.get("answered")) and got.get("choice") == 0


# Returns: (Trivy's ordinary report of the cluster report ``doc``, a line for each thing it could not
#   scan).
def ordinary(doc: dict, cluster: str) -> tuple[dict, list[str]]:
    results, missed = [], []
    for r in doc.get("Resources") or ():
        name = "/".join(str(r[k]) for k in ("Namespace", "Kind", "Name") if r.get(k))
        if r.get("Error"):
            missed.append(f"{name}: {' '.join(str(r['Error']).split())}")
        for result in r.get("Results") or ():
            target = str(result.get("Target") or "")
            same = target in (name, f"{r.get('Kind')}/{r.get('Name')}")
            results.append({**result, "Target": name if same or not target else f"{name}: {target}"})
    return {"SchemaVersion": 2, "ArtifactName": doc.get("ClusterName") or cluster,
            "ArtifactType": "kubernetes", "Results": results}, missed


# Runs one pass, ``command`` with the person's kubeconfig and their answer about the node collector.
# Returns: Trivy's exit code.
def run(command: list[str], nodes: bool) -> int:
    more = [] if nodes else ["--disable-node-collector"]
    return subprocess.run([*command, "--kubeconfig", os.environ["KUBECONFIG"], *more],
                          check=False).returncode


def main(argv: list[str]) -> int:
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    cluster, state = value(opts, "--cluster", ""), value(opts, "--state", "")
    # (The person is asked once: a compliance report's pass comes later with the same answer.)
    try:
        with open(state, encoding="utf-8") as fh:
            nodes = fh.read() == "yes"
    except OSError:
        scanners = value(command, "--scanners", "misconfig")
        nodes = (value(opts, "--nodes", "no") == "ask" and "misconfig" in scanners.split(",")
                 and may_collect(cluster, command))
        with open(state, "w", encoding="utf-8") as fh:
            fh.write("yes" if nodes else "no")
    print("Haskap: Trivy reads your cluster", flush=True)
    code = run(command, nodes)
    report = value(command, "--output", "")
    if code or "--compliance" in command or value(command, "--format", "") != "json":
        return code
    with open(report, encoding="utf-8") as fh:
        doc = json.load(fh)
    if os.path.basename(os.path.dirname(report)) == "reports":
        with open(report.removesuffix(".json") + "-cluster.json", "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
    whole, missed = ordinary(doc, cluster)
    with open(report, "w", encoding="utf-8") as fh:
        json.dump(whole, fh, indent=2)
    if missed:
        with open(value(opts, "--missed", ""), "w", encoding="utf-8") as fh:
            fh.write("\n".join(missed) + "\n")
        print(f"Trivy could not scan {len(missed)} of your cluster's images or resources",
              flush=True)
    print("Haskap: Trivy checked your cluster", flush=True)
    # Trivy's own reports of the cluster in another format, each a pass of its own.
    base = command[:command.index("--format")]
    for i, a in enumerate(opts):
        if a == "--also":
            form, kind, path = opts[i + 1].split("|", 2)
            again = [*base, "--format", form, "--output", path]
            again[again.index("--report") + 1] = kind
            code = code or run(again, nodes)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
