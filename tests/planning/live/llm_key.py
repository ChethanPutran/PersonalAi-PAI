"""Which API key a live test may send, and where.

AIRouter costs money and production runs on the same account, so a live run there uses the key made for tests and no
other: a shared key let the tests spend production's credit (ISS-0510). Every script or test that calls a real model
gets its key from :func:`live_llm_key`.
"""

from __future__ import annotations

import os
import urllib.parse
from collections.abc import Mapping

AIROUTER_TEST_KEY_ENV = "LLM_PROVIDERS__AIROUTER__TEST_API_KEY"
AIROUTER_KEY_ENV = "LLM_PROVIDERS__AIROUTER__API_KEY"  # the server's own key: never for a test
LIVE_KEY_ENV = "PAI_LIVE_LLM_API_KEY"  # any other endpoint (a local vLLM server)
AIROUTER_PROVIDER = "airouter"
AIROUTER_DOMAIN = "airouter.in"


class LiveKeyError(RuntimeError):
    """A live run would have used a key that is not meant for tests, or has none. The message never holds a key."""


def is_airouter(provider: str, url: str) -> bool:
    """Whether requests go to AIRouter: by the provider's name, or by the address whatever the provider is called."""
    host = (urllib.parse.urlparse(url).hostname or "").rstrip(".")
    return provider == AIROUTER_PROVIDER or host == AIROUTER_DOMAIN or host.endswith(f".{AIROUTER_DOMAIN}")


def live_llm_key(
    provider: str, url: str, *, other_env: str = LIVE_KEY_ENV, env: Mapping[str, str] | None = None
) -> str | None:
    """The key for this endpoint, read from the environment only.

    AIRouter: ``AIROUTER_TEST_KEY_ENV`` and nothing else; a different key in ``other_env`` is refused, not ignored, so
    nobody believes it was used. Any other endpoint: ``other_env``, never one of the AIRouter keys.
    """
    env = os.environ if env is None else env
    test_key, server_key, other = (env.get(n) or None for n in (AIROUTER_TEST_KEY_ENV, AIROUTER_KEY_ENV, other_env))
    if not is_airouter(provider, url):
        if other and other in (test_key, server_key):
            raise LiveKeyError(f"{other_env} holds an AIRouter key, but the endpoint is not AIRouter")
        return other
    if not test_key:
        raise LiveKeyError(f"live tests on AIRouter need {AIROUTER_TEST_KEY_ENV}; no other key is used")
    if other and other != test_key:
        raise LiveKeyError(f"unset {other_env}: live tests on AIRouter use only {AIROUTER_TEST_KEY_ENV}")
    if test_key == server_key:
        raise LiveKeyError(f"{AIROUTER_TEST_KEY_ENV} is the same key as {AIROUTER_KEY_ENV}; tests need their own")
    return test_key
