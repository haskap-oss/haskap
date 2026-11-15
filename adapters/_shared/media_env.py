# adapters/_shared/media_env.py
# Purpose: The environment variables that point an entry's media clients (images, video, voice, music) at Haskap's proxy from inside its jail: each service's base URL is the proxy's path for it and each "key" is the run's grant token for that service, never a provider key.
# Used by: adapters/<id>_adapter/runner.py of media entries (images, video, voice, music).
#
# The proxy serves every media service at one address (harness.providers.media):
#   OpenAI Images   <base>/images/generations, /images/edits (the OpenAI SDK's own paths,
#                   on the OpenAI connection: the grant must allow image generation)
#   fal.ai          <base>/fal/queue/<model id> (jobs), <base>/fal/run/<model id> (at once)
#   Replicate       <base>/replicate/v1/... (the API's own paths after /v1)
#   ElevenLabs      <base>/elevenlabs/v1/...
# Status and result URLs and output file URLs in answers are rewritten by the proxy to
# point back at it, so a client that follows them stays inside its jail's only way out.
# Every service gets HASKAP_MEDIA_<SERVICE>_URL and HASKAP_MEDIA_<SERVICE>_KEY; the
# variables a service's own client documents are set too where they take an http base
# (OPENAI_BASE_URL); a client that takes its base only as an option is configured by its
# adapter from HASKAP_MEDIA_<SERVICE>_URL through the project's documented settings.

from __future__ import annotations

from harness.providers import media

# The proxy path each service's client is given as its base URL.
BASE_PATHS = {"openai": "", "fal": "/fal", "replicate": "/replicate", "elevenlabs": "/elevenlabs"}


# Returns: The variables for the services in ``tokens`` ({service id: grant token}),
#   pointing at the proxy at ``base`` (its address inside the jail, e.g.
#   model_env.base_url(ctx)). A service Haskap does not declare is refused (ValueError),
#   so a misspelt one never leaves a client at its real endpoint with no key.
def for_services(base: str, tokens: dict[str, str]) -> dict[str, str]:
    base = base.rstrip("/")
    out: dict[str, str] = {}
    for service, token in sorted(tokens.items()):
        svc = media.SERVICES.get(service)
        if svc is None:
            raise ValueError(f"{service!r} is not a media service Haskap declares")
        url = base + BASE_PATHS[service]
        name = service.upper()
        out[f"HASKAP_MEDIA_{name}_URL"] = url
        out[f"HASKAP_MEDIA_{name}_KEY"] = token
        if svc.key_var:
            out[svc.key_var] = token
        if svc.base_var:
            out[svc.base_var] = url
        if service == "fal":
            out["HASKAP_MEDIA_FAL_QUEUE_URL"] = url + "/queue"
            out["HASKAP_MEDIA_FAL_RUN_URL"] = url + "/run"
    return out
