"""Live planner tests: they call the real planning model. Run them on purpose:

    .venv/bin/python -m pytest tests/planning/live -m live_llm -v

Needs the model endpoint (default http://127.0.0.1:8001/v1, the dev stack's llm-server; override with
PAI_LIVE_LLM_URL / PAI_LIVE_LLM_MODEL; a server that needs a key: PAI_LIVE_LLM_API_KEY, read from the environment
only; AIRouter: LLM_PROVIDERS__AIROUTER__TEST_API_KEY and no other key, see llm_key.py). Without the endpoint every test
here is skipped, never failed.
"""

import pytest
import pytest_asyncio

from tests.planning.live import harness

pytestmark = pytest.mark.live_llm


def pytest_collection_modifyitems(config, items):
    reachable = None
    for item in items:
        if "tests/planning/live" not in str(item.fspath).replace("\\", "/"):
            continue
        item.add_marker(pytest.mark.live_llm)
        # One loop for the whole file: the model client (httpx) and the cached answers outlive a single test.
        # (pytest-asyncio 1.x ignores a custom `event_loop` fixture: ISS-0394.) First in the list = closest marker.
        item.add_marker(pytest.mark.asyncio(loop_scope="module"), append=False)
        if reachable is None:
            reachable = harness.llm_reachable()
        if not reachable:
            item.add_marker(pytest.mark.skip(reason=f"planning model not reachable at {harness.LLM_URL}"))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory):
    return await harness.build_planner(tmp_path_factory.mktemp("live_planner"))


_ANSWERS = {}  # goal -> PlanView or the exception the planner raised: one model answer per goal per run


@pytest.fixture
def plan_for(planner):
    """`await plan_for(goal)` -> PlanView. Raises what the planner raises (an invalid plan is a ValueError).

    Each goal is sent once per test run and every test about that goal judges that one answer, so the tests agree
    with each other and the run stays short. Re-run the file to sample the model again."""

    async def run(goal: str, history=None):
        """`history`: earlier turns as [(role, text), ...], shown to the planner as RECENT CONVERSATION."""
        session = harness.SESSION_ID
        key = (goal, tuple(history or ()))
        if history:
            session = f"live-{abs(hash(key))}"
            harness.HISTORY[session] = [harness.turn(r, t) for r, t in history]
        if key not in _ANSWERS:
            try:
                plan = await planner.create_plan(
                    goal,
                    {
                        "user_id": harness.USER_ID,
                        "session_id": session,
                        "source_device_id": harness.LAPTOP,
                        "timezone": "Asia/Kolkata",
                    },
                )
                _ANSWERS[key] = harness.PlanView(plan)
            except Exception as exc:  # an invalid plan is an answer too
                _ANSWERS[key] = exc
        answer = _ANSWERS[key]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return run
