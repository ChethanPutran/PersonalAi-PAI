"""What PAI has learned, seen and forgotten by its owner only (PAI-MEM-014 R3)."""

from __future__ import annotations

from types import SimpleNamespace as NS

import httpx
from fastapi import FastAPI

from pai.api.dependencies import get_current_user
from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home, learned
from pai.config.models.memory import LearningConfig
from pai.memory.procedural import ProceduralMemory, ProcedureStep
from pai.memory.repair_lessons import RepairLessons
from pai.planning.lessons import Pitfall
from pai.tasks.failure import FailureClass


async def test_the_owner_sees_and_forgets_and_nobody_else_can(session_factory, tmp_path) -> None:
    lessons = RepairLessons(LearningConfig(repair_lessons=True), session_factory)
    await lessons.remember(
        "u1",
        capability="docker.logs",
        parameter="container",
        failure_class=FailureClass.MISSING_DEPENDENCY,
        looked_with=["docker.ps"],
        session_id="s1",
    )
    procedures = ProceduralMemory(path=str(tmp_path / "procedural.json"))
    await procedures.initialize()
    await procedures.add_workflow(
        "u1", "show web logs", [ProcedureStep(capability="docker.logs")], pitfalls=[Pitfall.WRONG_DEVICE]
    )
    app = FastAPI()
    app.include_router(learned.router)
    app.state.context = NS(orchestrator=NS(memory_manager=NS(repair_lessons=lessons, procedural=procedures)))
    who = ["someone else"]
    app.dependency_overrides[get_current_user] = lambda: who[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/account/learned")).json() == {"items": []}
        who[0] = "u1"
        items = (await client.get("/account/learned")).json()["items"]
        assert [i["kind"] for i in items] == ["lesson", "pitfall"]
        assert "docker.logs" in items[0]["text"] and "show web logs" in items[1]["text"]
        path = f"/account/learned/lesson/{items[0]['id']}"
        who[0] = "someone else"
        assert (await client.delete(path)).status_code == 404
        assert (await client.delete("/account/learned")).json() == {"forgotten": 0}
        who[0] = "u1"
        assert (await client.delete(path)).status_code == 200
        assert (await client.delete("/account/learned")).json() == {"forgotten": 1}
        assert (await client.get("/account/learned")).json() == {"items": []}
        assert (await procedures.get_workflow("u1", "show web logs")) is not None, "the steps that worked stay"


def test_the_page_loads_its_script_before_any_token_is_sent() -> None:
    assert "/learned.js" in _PUBLIC_PATHS
    assert '<script src="/learned.js"></script>' in home._PAGE.with_name("settings.html").read_text()
