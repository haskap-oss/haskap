# adapters/crewai_adapter/shim/haskap_crewai_model.py
# Purpose: Makes crewAI's structured answers (its planner's, its memory's, a task's output_pydantic,
#   a guardrail's) hold on every connection. crewAI asks for one with the Chat Completions field
#   response_format (a JSON schema) alone, and its client takes nothing but that JSON; a plan's own
#   client, Kimi and GLM have no such field, and a local server may ignore or refuse it. So each
#   such request also says the schema in words; the field is left out where the connection has none
#   (HASKAP_CREWAI_SCHEMA=words), or after a provider refused the request with it (asked again
#   once without it, counted like any request); and an answer with prose or a code fence round
#   its JSON is given to crewAI as the JSON alone. An answer with no JSON stays as it is, so crewAI
#   tries again as it does.
#   Through crewAI's own transport interceptor (crewai.llms.hooks.BaseInterceptor, its LLMs'
#   ``interceptor`` field). Every other request passes untouched.
# Used by: adapters/crewai_adapter/shim/haskap_crewai_run.py (tune_models). Runs in the entry's jail.

from __future__ import annotations

import json
import os
import re
from contextvars import ContextVar

import httpx
from crewai.llms.hooks.base import BaseInterceptor

_FENCE = re.compile(r"```(?:json)?[ \t]*\n(.*?)```", re.DOTALL)


# Returns: The first JSON object (or list) in ``text``, or None.
def json_in(text: str):
    for candidate in (text, *(m.group(1) for m in _FENCE.finditer(text))):
        try:
            got = json.loads(candidate.strip())
        except ValueError:
            continue
        if isinstance(got, (dict, list)):
            return got
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[{\[]", text):
        try:
            got, _end = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        # A "[1]" or "{}" in prose is not an answer.
        if isinstance(got, dict) and got or isinstance(got, list) and got \
                and isinstance(got[0], dict):
            return got
    return None


# Returns: ``body`` (a Chat Completions request) with its schema said in words in its last
#   message, and without response_format when ``words``.
def said(body: dict, words: bool) -> dict:
    fmt = body.get("response_format") or {}
    schema = (fmt.get("json_schema") or {}).get("schema")
    text = ("\n\nAnswer with one JSON object alone, with no other words and no code fence"
            + (f". It must match this JSON schema:\n{json.dumps(schema)}" if schema else "."))
    messages = [dict(m) for m in body.get("messages") or []]
    at = next((i for i in range(len(messages) - 1, -1, -1)
               if messages[i].get("role") in ("user", "system")), None)
    if at is not None:
        content = messages[at].get("content")
        messages[at]["content"] = (
            [*content, {"type": "text", "text": text.strip()}] if isinstance(content, list)
            else str(content or "") + text)
    out = {**body, "messages": messages}
    if words:
        out.pop("response_format", None)
    return out


class Structured(BaseInterceptor[httpx.Request, httpx.Response]):
    def __init__(self, wait: float = 600.0) -> None:
        self.words = os.environ.get("HASKAP_CREWAI_SCHEMA") == "words"
        self.wait = wait or 600.0
        # The structured request under way in this thread or task: a transport's answer does not
        # name its request yet when it is given here.
        self._sent: ContextVar[httpx.Request | None] = ContextVar("haskap_structured", default=None)

    # Returns: ``message`` as it is sent.
    def on_outbound(self, message: httpx.Request) -> httpx.Request:
        self._sent.set(None)
        if not message.url.path.endswith("/chat/completions"):
            return message
        try:
            body = json.loads(message.read() or b"{}")
        except (ValueError, httpx.HTTPError):
            return message
        if not isinstance(body, dict) or not isinstance(body.get("response_format"), dict):
            return message
        sent = self._request(message, said(body, self.words))
        self._sent.set(sent)
        return sent

    @staticmethod
    def _request(of: httpx.Request, body: dict) -> httpx.Request:
        headers = {k: v for k, v in of.headers.items()
                   if k.lower() not in ("content-length", "transfer-encoding")}
        return httpx.Request(of.method, of.url, headers=headers, content=json.dumps(body).encode(),
                             extensions=of.extensions)

    # Returns: The request to send again without the field, when the provider refused ``sent``
    #   with it; else None.
    def _again(self, sent: httpx.Request, status: int) -> httpx.Request | None:
        body = json.loads(sent.content)
        if status not in (400, 422) or "response_format" not in body:
            return None
        body.pop("response_format")
        self.words = True
        return self._request(sent, body)

    # Returns: ``response`` (its whole body ``content``) with the JSON alone in each answer.
    @staticmethod
    def _cleaned(response: httpx.Response, content: bytes) -> httpx.Response:
        headers = [(k, v) for k, v in response.headers.multi_items()
                   if k.lower() not in ("content-length", "content-encoding", "transfer-encoding")]
        try:
            doc = json.loads(content)
            for choice in doc.get("choices") or []:
                text = (choice.get("message") or {}).get("content")
                if isinstance(text, str) and (got := json_in(text)) is not None:
                    choice["message"]["content"] = json.dumps(got)
                    content = json.dumps(doc).encode()
        except (ValueError, AttributeError):
            pass
        return httpx.Response(response.status_code, headers=headers, content=content,
                              extensions={"http_version": b"HTTP/1.1"})

    def on_inbound(self, message: httpx.Response) -> httpx.Response:
        sent = self._sent.get()
        if sent is None or "event-stream" in message.headers.get("content-type", ""):
            return message
        message.read()
        again = self._again(sent, message.status_code)
        if again is not None:
            with httpx.Client(trust_env=False, timeout=self.wait) as c:
                message = c.send(again)
        return self._cleaned(message, message.content)

    async def aon_outbound(self, message: httpx.Request) -> httpx.Request:
        return self.on_outbound(message)

    async def aon_inbound(self, message: httpx.Response) -> httpx.Response:
        sent = self._sent.get()
        if sent is None or "event-stream" in message.headers.get("content-type", ""):
            return message
        await message.aread()
        again = self._again(sent, message.status_code)
        if again is not None:
            async with httpx.AsyncClient(trust_env=False, timeout=self.wait) as c:
                message = await c.send(again)
        return self._cleaned(message, message.content)
