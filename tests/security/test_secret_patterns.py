"""API keys with a named prefix are caught by every reader of the shared list (memory, replies, streams, skills)."""

import pytest

from pai.config.models.memory import MemorySafetyConfig
from pai.memory.safety.guard import MemoryGuard
from pai.memory.safety.models import MemorySource, Provenance
from pai.security.guards.llm_guard import SECRET_PATTERNS

BODY = "Ab3_dEf9-hIj2kLm4nOp6qRs8tUv0wXyZ"


@pytest.mark.parametrize("prefix", ["sk-proj-", "sk-svcacct-", "sk-admin-", "sk-or-v1-"])
def test_a_prefixed_key_is_redacted_whole(prefix):
    guard = MemoryGuard(MemorySafetyConfig())
    provenance = Provenance(source=MemorySource.USER, user_id="u1")
    verdict = guard.inspect_preference("note", f"use {prefix}{BODY} today", provenance=provenance)
    assert verdict.text == "use [redacted-secret] today"


@pytest.mark.parametrize("text", ["the task-list-of-the-week-and-more", "sk-very-long-hyphenated-slug-for-a-page"])
def test_hyphenated_words_are_not_keys(text):
    assert not [tag for pattern, tag in SECRET_PATTERNS if pattern.search(text)]
