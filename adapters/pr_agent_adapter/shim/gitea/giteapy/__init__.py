# adapters/pr_agent_adapter/shim/gitea/giteapy/__init__.py
# Purpose: Haskap's own small client of Gitea's REST API (which Forgejo has too), with just the
#   calls pr-agent's Gitea provider makes. pr-agent asks for the giteapy package by this name; that
#   package names no licence, so Haskap does not install it. Written from Gitea's API description
#   (<server>/swagger.v1.json) and from how pr-agent uses it, none of the package's code in it.
#   Requests go through the requests library, so the run's way out, its trusted authorities and the
#   gate that asks the person before anything is posted (shim/haskap_pr_agent_hosts.py) hold for it.
# Used by: pr-agent's git_providers/gitea_provider.py, on the path shim/haskap_pr_agent_hosts.py
#   gives it.

from __future__ import annotations

import io
import json
from urllib.parse import quote

import requests

from giteapy.rest import ApiException

__all__ = ["ApiClient", "Configuration", "IssueApi", "RepositoryApi"]


# Where the server's API is and how a request signs in.
class Configuration:
    def __init__(self) -> None:
        self.host = ""
        self.api_key: dict[str, str] = {}
        self.verify_ssl = True
        self.ssl_ca_cert = None


# One JSON object of an answer, its values read as attributes (None for one it does not have).
class _Record:
    def __init__(self, doc: dict) -> None:
        self._doc = doc

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return _read(self._doc.get(name))

    def to_dict(self) -> dict:
        return self._doc


# Returns: A JSON value as pr-agent reads it: objects as records, lists of them, the rest as is.
def _read(value):
    if isinstance(value, dict):
        return _Record(value)
    return [_read(v) for v in value] if isinstance(value, list) else value


class ApiClient:
    def __init__(self, configuration: Configuration) -> None:
        self.configuration = configuration
        self.session = requests.Session()

    # Makes one request: ``path_params`` fill ``path``'s {names}, ``body`` is sent as JSON.
    # Returns: The answer (read into records when ``response_type`` names a type; as a file to read
    #   when ``_preload_content`` is false), or with ``_return_http_data_only`` false or not given
    #   (it, the status, the headers).
    # Errors: ApiException for an answer that is no success, or no answer.
    def call_api(self, path: str, method: str, path_params=None, query_params=None,
                 header_params=None, body=None, response_type=None, auth_settings=None,
                 _return_http_data_only=None, _preload_content=True, _request_timeout=None):
        conf = self.configuration
        for name, value in (path_params or {}).items():
            path = path.replace("{" + name + "}", quote(str(value), safe=""))
        headers = {"Accept": "application/json", **(header_params or {})}
        if conf.api_key.get("Authorization"):
            headers["Authorization"] = conf.api_key["Authorization"]
        try:
            got = self.session.request(
                method, conf.host + path, params=query_params or None, json=body, headers=headers,
                timeout=_request_timeout,
                **({"verify": conf.ssl_ca_cert} if conf.verify_ssl and conf.ssl_ca_cert
                   else {} if conf.verify_ssl else {"verify": False}))
        except requests.RequestException as exc:
            raise ApiException(status=0, reason=f"{type(exc).__name__}: {exc}") from exc
        if not 200 <= got.status_code <= 299:
            raise ApiException(got.status_code, got.reason, got.text, got.headers)
        if not _preload_content:
            data = io.BytesIO(got.content)
        elif response_type and got.content:
            data = _read(json.loads(got.content))
        else:
            data = None
        return data if _return_http_data_only else (data, got.status_code, got.headers)


# What both of its API groups share: one request on a repository's address.
class _Api:
    def __init__(self, api_client: ApiClient) -> None:
        self.api_client = api_client

    def _on(self, method: str, owner: str, repo: str, tail: str = "", body=None, **params):
        return self.api_client.call_api(
            "/repos/{owner}/{repo}" + tail, method,
            path_params={"owner": owner, "repo": repo, **params}, body=body,
            response_type="object", _return_http_data_only=True)


class RepositoryApi(_Api):
    def repo_get(self, owner, repo):
        return self._on("GET", owner, repo)

    def repo_get_pull_request(self, owner, repo, index):
        return self._on("GET", owner, repo, "/pulls/{index}", index=index)

    def repo_edit_pull_request(self, owner, repo, index, body=None):
        return self._on("PATCH", owner, repo, "/pulls/{index}", body, index=index)


class IssueApi(_Api):
    def issue_get_comments(self, owner, repo, index):
        return self._on("GET", owner, repo, "/issues/{index}/comments", index=index)

    def issue_create_comment(self, owner, repo, index, body=None):
        return self._on("POST", owner, repo, "/issues/{index}/comments", body, index=index)

    def issue_edit_comment(self, owner, repo, id, body=None):
        return self._on("PATCH", owner, repo, "/issues/comments/{id}", body, id=id)

    def issue_delete_comment(self, owner, repo, id):
        return self._on("DELETE", owner, repo, "/issues/comments/{id}", id=id)

    def issue_get_labels(self, owner, repo, index):
        return self._on("GET", owner, repo, "/issues/{index}/labels", index=index)

    def issue_add_label(self, owner, repo, index, body=None):
        return self._on("POST", owner, repo, "/issues/{index}/labels", body, index=index)

    def issue_replace_labels(self, owner, repo, index, body=None):
        return self._on("PUT", owner, repo, "/issues/{index}/labels", body, index=index)

    def issue_clear_labels(self, owner, repo, index):
        return self._on("DELETE", owner, repo, "/issues/{index}/labels", index=index)
