# tests/entries/test_trivy_cluster_and_plugins.py
# Purpose: Checks Trivy's entry points beyond files, repositories and images: its scan of the person's
#   Kubernetes cluster (jailed, against a stand-in API server on loopback over TLS: read on their
#   kubeconfig's token alone, its findings and reports made from Trivy's cluster report, its job on
#   the nodes started only on their yes, a kubeconfig that starts a program or names other files
#   refused); its vm scan of a machine image or disk snapshot in their AWS account (its plan, and
#   jailed against a stand-in for EC2 and EBS); and a plugin (jailed, from a stand-in address:
#   what it prints kept, none of the person's accounts in its sandbox, on its own and given a scan).
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where Trivy is not
#   installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from adapters._shared import said, scanner
from adapters.trivy_adapter import cluster
from adapters.trivy_adapter import runner as trivy
from harness.entries import accounts, homes
from harness.entries import run as entry_run
from tests.entries.test_pr_agent_adapter import _send, _serve, _test_certs
from tests.entries.test_sbom_config_doc_entries import _ctx, _entry, _ready

TOKEN = "stand-in-cluster-token-" + "4" * 20
KUBECONFIG = """apiVersion: v1
kind: Config
current-context: dev
clusters:
  - {{name: dev, cluster: {{server: "{server}", certificate-authority-data: {ca}, tls-server-name: kube.example.com}}}}
users:
  - {{name: me, user: {{token: {token}}}}}
contexts:
  - {{name: dev, context: {{cluster: dev, user: me}}}}
"""
# Where mkfs.ext4 may be (not on every person's PATH).
PROGRAMS = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
needs_jail = pytest.mark.skipif(not _ready("trivy"), reason="trivy or bubblewrap is missing")


class _Checker:
    async def check(self, action, **kw):
        raise AssertionError("Trivy runs no command to check")


# A privileged workload and a role that may do anything, as the stand-in cluster's.
DEPLOYMENT = {"apiVersion": "apps/v1", "kind": "Deployment",
              "metadata": {"name": "shop", "namespace": "web"},
              "spec": {"selector": {"matchLabels": {"app": "shop"}}, "template": {
                  "metadata": {"labels": {"app": "shop"}},
                  "spec": {"containers": [{"name": "shop", "image": "registry.invalid/shop:1",
                                           "securityContext": {"privileged": True}}]}}}}
ROLE = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
        "metadata": {"name": "anything"},
        "rules": [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]}
# {the group's version: {resource: (kind, whether it is in a namespace)}} the stand-in serves.
SERVED = {"v1": {"pods": ("Pod", True), "services": ("Service", True), "nodes": ("Node", False),
                 "configmaps": ("ConfigMap", True), "namespaces": ("Namespace", False),
                 "replicationcontrollers": ("ReplicationController", True),
                 "resourcequotas": ("ResourceQuota", True), "limitranges": ("LimitRange", True),
                 "serviceaccounts": ("ServiceAccount", True)},
          "apps/v1": {"deployments": ("Deployment", True), "replicasets": ("ReplicaSet", True),
                      "statefulsets": ("StatefulSet", True), "daemonsets": ("DaemonSet", True)},
          "batch/v1": {"cronjobs": ("CronJob", True), "jobs": ("Job", True)},
          "networking.k8s.io/v1": {"networkpolicies": ("NetworkPolicy", True),
                                   "ingresses": ("Ingress", True)},
          "rbac.authorization.k8s.io/v1": {
              "roles": ("Role", True), "rolebindings": ("RoleBinding", True),
              "clusterroles": ("ClusterRole", False),
              "clusterrolebindings": ("ClusterRoleBinding", False)}}


NODE = {"apiVersion": "v1", "kind": "Node", "metadata": {
    "name": "node-1", "labels": {"kubernetes.io/hostname": "node-1", "kubernetes.io/os": "linux"}},
    "spec": {}, "status": {"conditions": [{"type": "Ready", "status": "True"}], "nodeInfo": {
        "architecture": "amd64", "operatingSystem": "linux", "kubeletVersion": "v1.31.0",
        "containerRuntimeVersion": "containerd://1.7.0", "osImage": "Debian", "kernelVersion": "6.1"}}}


# Serves the stand-in cluster over TLS on loopback. What it was asked is in its ``asked``; its nodes
# are those a test puts in its ``nodes``.
def _cluster(certs: Path):
    asked: list[tuple[str, str, str]] = []
    nodes: list[dict] = []

    # Returns: The API server's answer to a GET of ``path``, or None.
    def answer(path: str):
        if path == "/version":
            return {"major": "1", "minor": "31", "gitVersion": "v1.31.0", "platform": "linux/amd64"}
        if path == "/api":
            return {"kind": "APIVersions", "versions": ["v1"]}
        if path == "/apis":
            return {"kind": "APIGroupList", "apiVersion": "v1", "groups": [
                {"name": g.split("/")[0], "versions": [{"groupVersion": g, "version": "v1"}],
                 "preferredVersion": {"groupVersion": g, "version": "v1"}}
                for g in SERVED if g != "v1"]}
        for g, resources in SERVED.items():
            base = "/api/v1" if g == "v1" else f"/apis/{g}"
            if path == base:
                return {"kind": "APIResourceList", "apiVersion": "v1", "groupVersion": g,
                        "resources": [{"name": n, "singularName": k.lower(), "namespaced": spaced,
                                       "kind": k, "verbs": ["get", "list"]}
                                      for n, (k, spaced) in resources.items()]}
            name = path.removeprefix(base + "/")
            if path.startswith(base + "/") and name in resources:
                items = {"deployments": [DEPLOYMENT], "clusterroles": [ROLE],
                         "nodes": nodes}.get(name, [])
                return {"kind": f"{resources[name][0]}List", "apiVersion": g,
                        "metadata": {"resourceVersion": "1"}, "items": items}
        return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def _any(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if size:
                self.rfile.read(size)
            path, auth = urlsplit(self.path).path, self.headers.get("Authorization") or ""
            asked.append((self.command, path, auth))
            status = {"kind": "Status", "apiVersion": "v1", "status": "Failure"}
            if auth != f"Bearer {TOKEN}":
                return _send(self, 401, {**status, "code": 401, "reason": "Unauthorized"})
            if self.command != "GET":
                return _send(self, 403, {**status, "code": 403, "reason": "Forbidden",
                                         "message": "the stand-in makes nothing"})
            out = answer(path)
            return _send(self, 404 if out is None else 200,
                         {**status, "code": 404, "reason": "NotFound"} if out is None else out)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

    server = _serve(Handler, certs)
    server.asked, server.nodes = asked, nodes
    return server


# Runs Trivy's (or another ``entry``'s) ``point`` through Haskap's whole run (its plan, jail and way out), the person's
# working copy the test's ``project`` folder when it made one, their accounts being ``saved`` and their files ``files``, answering each question with ``choice``.
# Returns: (its Outcome, its outputs, the questions).
def _run(tmp_path: Path, monkeypatch, point: str, task: str, *, saved=None, files=None,
         choice: int = 1, entry: str = "trivy"):
    from harness.entries import ask_person, broker
    from harness.runtime import proxy

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved or {}))
    monkeypatch.setattr(accounts, "files_for", lambda _m: dict(files or {}))
    run = tmp_path / "run"
    shutil.rmtree(run, ignore_errors=True)
    if (tmp_path / "project").is_dir():
        shutil.copytree(tmp_path / "project", run / "ws")
    (run / "ws").mkdir(parents=True, exist_ok=True)
    (run / "ws" / "Dockerfile").write_text("FROM alpine\nUSER root\n", encoding="utf-8")
    (run / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    asked: list[str] = []
    done = threading.Event()

    def person() -> None:
        while not done.wait(0.2):
            for q in ask_person.pending(run / "scratch"):
                if q["question"] not in asked:
                    asked.append(q["question"])
                    ask_person.answer(run / "scratch", q["id"], choice=choice)

    threading.Thread(target=person, daemon=True).start()
    try:
        outcome = entry_run.run_entry(
            entry, point, proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=run / "ws", outputs_dir=run / "out", scratch=run / "scratch",
            inputs={"task": run / "task.md"}, connection="api_key", model="", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        done.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, run / "out", asked


# ---- Its Kubernetes scan ----

# The stand-in cluster and the kubeconfig that signs in to it.
@pytest.fixture
def kube(tmp_path):
    certs = _test_certs(tmp_path, ("kube.example.com",))
    server = _cluster(certs)
    server.config = KUBECONFIG.format(
        server=f"https://127.0.0.1:{server.server_address[1]}", token=TOKEN,
        ca=base64.b64encode((certs / "ca.pem").read_bytes()).decode())
    yield server
    server.shutdown()
    server.server_close()


@needs_jail
def test_its_cluster_scan_reads_the_cluster_and_changes_nothing_without_a_yes(
        tmp_path, monkeypatch, kube):
    outcome, out, asked = _run(
        tmp_path, monkeypatch, "k8s", "formats: json, table, summary, cyclonedx\n"
        "trivy: --scanners misconfig,rbac --skip-check-update\n", files={"KUBECONFIG": kube.config})
    assert outcome.status == "completed", outcome
    # Its findings name each resource of the cluster they are in.
    results = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))["runs"][0]["results"]
    where = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in results}
    assert "web/Deployment/shop" in where and "ClusterRole/anything" in where, where
    # Trivy's own reports: its cluster's, its table, its summary and its bill of materials.
    kept = {p.name for p in (out / "reports").iterdir()}
    assert {"trivy.json", "trivy-cluster.json", "trivy.table.txt", "trivy.summary.txt",
            "trivy.cdx.json"} <= kept, kept
    assert json.loads((out / "reports" / "trivy.cdx.json").read_text("utf-8"))["bomFormat"] == "CycloneDX"
    # The job on its nodes was asked about first, and not started on a no: it only read.
    assert len(asked) == 1 and "node-collector" in asked[0] and "dev" in asked[0], asked
    assert {verb for verb, _p, _a in kube.asked} == {"GET"}
    assert {a for _v, _p, a in kube.asked} == {f"Bearer {TOKEN}"}


@needs_jail
def test_its_job_on_the_nodes_starts_on_the_persons_yes_alone(tmp_path, monkeypatch, kube):
    task = "trivy: --scanners misconfig --skip-check-update\n"
    files = {"KUBECONFIG": kube.config}
    kube.nodes.append(NODE)
    _outcome, _out, asked = _run(tmp_path, monkeypatch, "k8s", task, files=files, choice=0)
    assert len(asked) == 1
    writes = [(v, p) for v, p, _a in kube.asked if v != "GET"]
    assert any(v == "POST" for v, _p in writes), writes
    # Told to leave the nodes out, it does not ask.
    kube.asked.clear()
    kube.nodes.clear()
    outcome, _out, asked = _run(tmp_path, monkeypatch, "k8s", "nodes: no\n" + task, files=files,
                                choice=0)
    assert outcome.status == "completed" and asked == [], (outcome, asked)
    assert {v for v, _p, _a in kube.asked} == {"GET"}


@needs_jail
def test_what_a_cluster_scan_could_not_read_is_said(tmp_path, monkeypatch, kube):
    # Its one workload's image is at a registry that does not exist.
    outcome, out, _asked = _run(
        tmp_path, monkeypatch, "k8s",
        "nodes: no\ntrivy: --scanners secret --skip-check-update\n",
        files={"KUBECONFIG": kube.config})
    assert outcome.status == "completed", outcome
    missed = (out / "reports" / cluster.MISSED).read_text(encoding="utf-8")
    assert "web/Deployment/shop" in missed and "registry.invalid" in missed, missed
    assert "1 of its images or resources could not be scanned" in outcome.detail


def test_a_kubeconfig_that_cannot_sign_in_alone_is_refused_in_plain_words(tmp_path, monkeypatch):
    good = KUBECONFIG.format(server="https://k.example.com:6443", token="t", ca="Zm9v")
    assert cluster.checked_kubeconfig(good)["current"] == "dev"
    for bad, why in (
            (good.replace("token: t", "exec: {command: aws}"), "starting a program"),
            (good.replace("token: t", "auth-provider: {name: gcp}"), "starting a program"),
            (good.replace("token: t", "tokenFile: /root/token"), "names other files"),
            (good.replace("token: t", "client-key: /home/me/.ssh/id"), "names other files"),
            (good.replace("certificate-authority-data: Zm9v", "certificate-authority: /etc/ca"),
             "names other files"),
            (good.replace("certificate-authority-data", 'proxy-url: "http://p:3128", x'),
             "through a proxy"),
            (good.replace("current-context: dev", "current-context: gone"), "context: dev"),
            ("not: [a kubeconfig", "does not hold a kubeconfig"), ("[]", "does not hold")):
        with pytest.raises(ValueError, match=why):
            cluster.checked_kubeconfig(bad)
    with pytest.raises(ValueError, match="no context 'other'"):
        cluster.checked_kubeconfig(good, "other")
    # Its run reaches that cluster's API server, on its port.
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    monkeypatch.setattr(accounts, "files_for", lambda _m: {"KUBECONFIG": good})
    assert entry_run.account_services(_entry("trivy").manifest) == {"k.example.com": (6443,)}
    # With no account, or an option that would name another sign-in, nothing starts.
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    for task, found, why in (("", {}, "connect it"), (
            "trivy: --kubeconfig /x\n", {"KUBECONFIG": good}, "--kubeconfig"),
            ("context: a b\n", {"KUBECONFIG": good}, "not a context")):
        monkeypatch.setattr(accounts, "files_for", lambda _m, f=found: f)
        with pytest.raises(ValueError, match=why):
            trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="k8s", task=task))


# ---- Its vm scan of a machine image or a snapshot in AWS ----

def test_an_ami_or_ebs_line_scans_it_on_the_persons_aws_account(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    saved = {"AWS_ACCESS_KEY_ID": "AKIASTANDIN", "AWS_SECRET_ACCESS_KEY": "s", "AWS_REGION":
             "eu-west-1", "AWS_ENDPOINT_URL": "https://minio.example.com"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    plan = trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="vm",
                                     task="ami: ami-0123456789abcdef0\n"))
    argv = list(said.command(plan.argv))
    assert argv[1:5] == ["vm", "ami:ami-0123456789abcdef0", "--aws-region", "eu-west-1"]
    assert plan.env["AWS_SECRET_ACCESS_KEY"] == "s"
    # (The account's S3 server is not AWS's EC2 or EBS: it is left out.)
    assert "AWS_ENDPOINT_URL" not in plan.env
    plan = trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="vm",
                                     task="ebs: snap-0123456789abcdef0\nregion: us-east-2\n"))
    assert list(said.command(plan.argv))[2:5] == [
        "ebs:snap-0123456789abcdef0", "--aws-region", "us-east-2"]
    for task, why in (("ami: --debug\n", "machine image's id"), ("ebs: ami-01234567\n", "snapshot"),
                      ("ami: ami-01234567\nregion: x;y\n", "AWS region"),
                      ("ami: ami-01234567\nebs: snap-01234567\n", "takes one")):
        with pytest.raises(ValueError, match=why):
            trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="vm", task=task))
    saved.clear()
    with pytest.raises(ValueError, match="AWS account"):
        trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="vm", task="ami: ami-01234567\n"))


# Serves the machine image ``disk`` as AWS's EC2 (which snapshot it is) and EBS (that snapshot's
# blocks, those that hold anything). Returns: (the handler, the (host, whether it was signed) of
# each request).
def _aws(disk: Path):
    import hashlib

    size, blocks, seen = 512 * 1024, {}, []
    with disk.open("rb") as f:
        for i in range(disk.stat().st_size // size):
            block = f.read(size)
            if block.strip(b"\0"):
                blocks[i] = block
    image = """<DescribeImagesResponse xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"><imagesSet>
      <item><imageId>ami-0123456789abcdef0</imageId><name>shop</name><blockDeviceMapping><item>
      <deviceName>/dev/xvda</deviceName><ebs><snapshotId>snap-0123456789abcdef0</snapshotId>
      </ebs></item></blockDeviceMapping></item></imagesSet></DescribeImagesResponse>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def _say(self, body: bytes, kind: str, headers=()) -> None:
            self.send_response(200)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), *headers):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _any(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            host = self.headers.get("Host") or ""
            seen.append((host, "Credential=AKIASTANDIN/" in self.headers.get("Authorization", "")))
            path = urlsplit(self.path).path
            if host.startswith("ec2."):
                return self._say(image.encode(), "text/xml")
            if path.endswith("/blocks"):
                return self._say(json.dumps({
                    "BlockSize": size, "VolumeSize": 1, "ExpiryTime": 4102444800,
                    "Blocks": [{"BlockIndex": i, "BlockToken": f"t{i}"} for i in blocks],
                }).encode(), "application/json")
            block = blocks[int(path.rsplit("/", 1)[1])]
            total = base64.b64encode(hashlib.sha256(block).digest()).decode()
            return self._say(block, "application/octet-stream", (
                ("x-amz-Data-Length", str(size)), ("x-amz-Checksum", total),
                ("x-amz-Checksum-Algorithm", "SHA256")))

        do_GET = do_POST = _any

    return Handler, seen


@needs_jail
@pytest.mark.skipif(shutil.which("mkfs.ext4", path=PROGRAMS) is None, reason="mkfs.ext4 is missing")
def test_its_scan_of_a_machine_image_reads_its_disk_from_aws(tmp_path, monkeypatch):
    import subprocess

    from tests.support.https_stand_in import serving

    files = tmp_path / "files"
    (files / "srv").mkdir(parents=True)
    (files / "srv" / "app.env").write_text(
        "GITHUB_PAT=ghp_" + "aB3dE5gH7j" * 3 + "K9mN2p\n", encoding="utf-8")
    disk = tmp_path / "disk.img"
    with disk.open("wb") as f:
        f.truncate(1 << 30)
    subprocess.run([shutil.which("mkfs.ext4", path=PROGRAMS), "-q", "-d", str(files), str(disk)],
                   check=True, timeout=60)
    handler, seen = _aws(disk)
    disk.unlink()
    saved = {"AWS_ACCESS_KEY_ID": "AKIASTANDIN", "AWS_SECRET_ACCESS_KEY": "stand-in-secret"}
    hosts = ("ec2.us-east-1.amazonaws.com", "ebs.us-east-1.amazonaws.com")
    with serving(monkeypatch, tmp_path / "aws", hosts, handler):
        outcome, out, _asked = _run(tmp_path, monkeypatch, "vm",
                                    "ami: ami-0123456789abcdef0\ntrivy: --scanners secret\n",
                                    saved=saved)
    log = (tmp_path / "run" / "scratch").rglob("*.log")
    assert outcome.status == "completed", (outcome, [p.read_text()[-3000:] for p in log], seen)
    assert {h for h, _ in seen} == set(hosts) and all(signed for _, signed in seen)
    found = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert "app.env" in found and "stand-in-secret" not in found, found[:2000]


# ---- Its plugins ----

PLUGIN = """name: "count"
repository: plugins.example.com/count
version: "0.1.0"
summary: Counts
description: Counts
platforms:
  - selector: {os: linux}
    uri: ./count.sh
    bin: ./count.sh
"""
COUNT = """#!/bin/sh
echo "plugin args: $*"
env | sort
ls account-files "$TMPDIR/account-files" 2>&1
if [ "$1" = --read ]; then echo "report bytes: $(wc -c)"; fi
"""


@needs_jail
def test_a_plugin_runs_with_none_of_the_persons_accounts(tmp_path, monkeypatch):
    import io
    import zipfile

    from tests.support.https_stand_in import serving

    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        z.writestr("plugin.yaml", PLUGIN)
        info = zipfile.ZipInfo("count.sh")
        info.external_attr = 0o755 << 16
        z.writestr(info, COUNT)

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            found = self.path.startswith("/count.zip")
            self.send_response(200 if found else 404)
            self.send_header("Content-Length", str(len(blob.getvalue()) if found else 0))
            self.end_headers()
            if found and self.command == "GET":
                self.wfile.write(blob.getvalue())

    saved = {"GH_TOKEN": "ghp-secret", "AWS_SECRET_ACCESS_KEY": "aws-secret",
             "SYFT_REGISTRY_AUTH_PASSWORD": "registry-secret"}
    files = {"KUBECONFIG": KUBECONFIG.format(server="https://127.0.0.1:1", token=TOKEN, ca="Zm9v")}
    with serving(monkeypatch, tmp_path, ("plugins.example.com",), Site):
        outcome, out, asked = _run(
            tmp_path, monkeypatch, "plugin",
            "plugin: https://plugins.example.com/count.zip --top '3 of them' {outputs}\n",
            saved=saved, files=files)
        assert (out / "reports" / "plugin.txt").is_file(), outcome
        printed = (out / "reports" / "plugin.txt").read_text(encoding="utf-8")
        assert outcome.status == "completed", (outcome, printed)
        assert "plugin args: --top 3 of them " in printed and asked == []
        for secret in ("ghp-secret", "aws-secret", "registry-secret", TOKEN, "KUBECONFIG"):
            assert secret not in printed, printed
        # Given a scan of the working copy, it reads that scan's report.
        outcome, out, _asked = _run(
            tmp_path, monkeypatch, "plugin", "plugin: https://plugins.example.com/count.zip --read\n"
            "scan: config\ntrivy: --skip-check-update\n", saved=saved, files=files)
        printed = (out / "reports" / "plugin.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, printed)
    assert int(printed.split("report bytes:")[1].split()[0]) > 500, printed
    # Its files are kept apart from what Trivy's own scans read.
    assert len(list((tmp_path / "home" / "plugins").glob("*/.trivy/plugins/count"))) == 1


def test_a_plugin_line_names_a_plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    ctx = _ctx("trivy", tmp_path, point="plugin", task="plugin: count@v1.0 --flag\n")
    plan = trivy.RUNNER.prepare(ctx)
    assert plan.accounts is False and tmp_path / "home" / "cache" not in plan.rw
    assert list(plan.argv)[-6:] == ["plugin", "run", "--", "count@v1.0", "--flag"][-6:] or \
        list(plan.argv)[-5:] == ["plugin", "run", "--", "count@v1.0", "--flag"]
    # No other plugin, and no scan, changes the program it is.
    kept = {p for p in plan.rw if p.is_relative_to(tmp_path / "home")}
    other = trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="plugin", task="plugin: other\n"))
    assert kept & set(other.rw) == {tmp_path / "home" / "plugins" / "cache"} and len(kept) == 2
    assert Path(plan.env["XDG_DATA_HOME"]) in kept and plan.env["XDG_DATA_HOME"] != other.env["XDG_DATA_HOME"]
    (tmp_path / "home" / "cache").symlink_to(tmp_path)
    scan = trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="fs", task=""))
    assert {p for p in scan.rw if p.is_relative_to(tmp_path / "home")} == {tmp_path / "home" / "cache"}
    assert not (tmp_path / "home" / "cache").is_symlink()
    for task, why in (("run it\n", "name the plugin"), ("plugin: --help\n", "not a Trivy plugin"),
                      ("plugin: count\nscan: k8s\n", "fs or config"),
                      ("plugin: count\ntrivy: --severity HIGH\n", "say which scan")):
        with pytest.raises(ValueError, match=why):
            trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="plugin", task=task))
