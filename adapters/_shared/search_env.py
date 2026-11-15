# adapters/_shared/search_env.py
# Purpose: The environment that points an entry's search provider at Haskap's search service
#   from inside its jail: the service's address on the run's one way out and the run's search
#   grant token (harness.entries.search_service), never a search engine's key.
# Used by: adapters/<id>_adapter/runner.py of entries that need web search (manifest
#   network.search: haskap): GPT Researcher's retriever shim.
#
# The entry posts {"query", "max_results"} with "Authorization: Bearer <token>" and gets
# {"results": [{"title", "url", "snippet", "date", "site_name"}], "left", "limit"}; a search
# past the run's limit answers 429, and one no search connection can run 502 or 503. The
# record of every search is Haskap's (searches.jsonl), whatever the entry writes itself.
# A page a result links to is opened by posting {"url"} to the fetch address (FETCH_URL_ENV)
# with the same token: {"url", "final_url", "title", "text", "truncated", "left", "limit"},
# 429 past the run's fetch limit, 403 for a page Haskap's fetch rules refuse.

from __future__ import annotations

from adapters._shared import model_env
from harness.entries.contract import RunContext

URL_ENV = "HASKAP_SEARCH_URL"
FETCH_URL_ENV = "HASKAP_FETCH_URL"
TOKEN_ENV = "HASKAP_SEARCH_TOKEN"


# Returns: The search service's address for ctx's jail: the proxy's on its one way out.
def url(ctx: RunContext) -> str:
    from harness.entries import search_service

    return model_env.base_url(ctx) + search_service.PATH


# Returns: {URL_ENV, FETCH_URL_ENV, TOKEN_ENV} for a run with a search grant, else {}.
def for_run(ctx: RunContext) -> dict[str, str]:
    from harness.entries import search_service

    if not ctx.search_token:
        return {}
    return {URL_ENV: url(ctx), FETCH_URL_ENV: model_env.base_url(ctx) + search_service.FETCH_PATH,
            TOKEN_ENV: ctx.search_token}
