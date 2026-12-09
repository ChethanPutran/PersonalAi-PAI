"""The admin AI against the REAL local model (opt-in): does it follow the JSON protocol, read the trace and name the cause?

    .venv/bin/python -m pytest tests/admin/test_admin_ai_live.py -m live_llm -v

Needs the model endpoint (PAI_LIVE_LLM_URL, default http://127.0.0.1:8001/v1). Without it the tests are skipped."""
import asyncio
import os
import socket
import urllib.parse

import pytest

from admin_ai_fixtures import FakeStore
from pai.admin_ai import AdminAssistant, build_tools
from pai.config.models.llm import LLMProviderConfig
from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.llm.router import LLMRouter
from pai.prompts.registry import PromptRegistry
from pai.security.guards.llm_guard import PromptGuard

URL = os.environ.get("PAI_LIVE_LLM_URL", "http://127.0.0.1:8001/v1")
MODEL = os.environ.get("PAI_LIVE_LLM_MODEL", "Qwen/Qwen3-32B-AWQ")


def _reachable():
    u = urllib.parse.urlparse(URL)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=2):
            return True
    except OSError:
        return False


pytestmark = [pytest.mark.live_llm, pytest.mark.skipif(not _reachable(), reason=f"model not reachable at {URL}")]


def test_it_investigates_the_stored_trace_and_names_the_denied_folder():
    llm = LLMRouter(default_config=LLMProviderConfig(provider="local", base_url=URL, model_name=MODEL, temperature=0.1,
                                                     max_tokens=1500, timeout=180, max_retries=1))
    assistant = AdminAssistant(llm_router=llm, prompts=PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
                               prompt_guard=PromptGuard(PromptsGuardConfig()), tools=lambda: build_tools(store=FakeStore()))

    async def go():
        return [e async for e in assistant.ask(user_id="admin", question="Why did this request fail?", trace_id="tr1")]
    events = asyncio.run(go())
    final = events[-1]
    assert final["type"] == "answer", events
    assert any(e["type"] == "step" and e["tool"] in ("trace_steps", "diagnose", "trace_errors") for e in events)
    text = final["text"].lower()
    assert "files.write" in text or "task_2" in text or "write" in text
    assert "outside allowed roots" in text or "allowed" in text and "folder" in text or "allowed path" in text, final["text"]
