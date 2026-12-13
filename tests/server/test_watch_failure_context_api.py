"""REST level: the owner's switch for keeping the last log lines of a failed job, who can read them, and the config key."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from pai.watch.models import LogTarget, WatchSpec

API = "/api/v1"
LINES = ["UNIQ-1 step 9", "UNIQ-2 saved line"]


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}, r.json()["user"][
        "id"
    ] if "user" in r.json() else None


def whoami(client, headers):
    for path in (f"{API}/account/profile", f"{API}/auth/me"):
        r = client.get(path, headers=headers)
        if r.status_code == 200 and r.json().get("id"):
            return r.json()["id"]
    raise AssertionError("cannot find the user id")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("wctx")))
    with TestClient(app) as client:
        alice, _ = signup(client, "alice@example.com")
        mallory, _ = signup(client, "mallory@example.com")
        svc = client.app.state.context.watches
        now = datetime.now(UTC)
        spec = WatchSpec(log=LogTarget(path="/home/u/train.log"))

        def put(wid, status="active"):
            svc._watches[wid] = {
                "id": wid,
                "user_id": whoami(client, alice),
                "device_id": "dev1",
                "name": "run",
                "spec": spec.model_dump(mode="json"),
                "status": status,
                "condition": "ok",
                "sample": {},
                "last_event": None,
                "flags": {},
                "created_at": now,
                "last_checked_at": None,
                "finished_at": None,
                "expires_at": now + timedelta(hours=72),
            }

        put("wch_run")
        put("wch_done", "finished")
        yield client, alice, mallory, svc


def test_the_config_default_is_two_days_and_the_key_is_known():
    from pai.config.app import Config

    assert Config().watch.failure_context_retention_hours == 48
    with pytest.raises(ValidationError):
        Config(watch={"failure_context_retention_hours": 0})


def test_the_owner_can_switch_it_on_and_off_and_it_shows_in_the_view(world):
    client, alice, _, _svc = world
    on = client.put(f"{API}/watches/wch_run/failure-context", json={"enabled": True, "lines": 12}, headers=alice)
    assert on.status_code == 200, on.text
    assert on.json()["spec"]["context_on_failure"] is True and on.json()["spec"]["context_lines"] == 12
    assert on.json()["failure_context"] == {"enabled": True, "saved": False, "noted": False}
    off = client.put(f"{API}/watches/wch_run/failure-context", json={"enabled": False}, headers=alice)
    assert off.json()["failure_context"]["enabled"] is False


def test_the_saved_lines_are_returned_to_the_owner_only(world):
    client, alice, mallory, svc = world
    svc._watches["wch_done"]["flags"]["failure_context"] = {
        "lines": LINES,
        "note": None,
        "captured_at": datetime.now(UTC).isoformat(),
    }
    got = client.get(f"{API}/watches/wch_done/failure-context", headers=alice)
    assert got.status_code == 200 and got.json()["lines"] == LINES and got.json()["expires_at"]
    assert client.get(f"{API}/watches/wch_done", headers=alice).json()["failure_context"]["saved"] is True
    listed = client.get(f"{API}/watches", headers=alice).json()["watches"]
    assert all("lines" not in w["failure_context"] for w in listed)  # the list and the view never carry the lines
    assert "UNIQ-" not in client.get(f"{API}/watches/wch_done", headers=alice).text
    for call in (
        lambda: client.get(f"{API}/watches/wch_done/failure-context", headers=mallory),
        lambda: client.put(f"{API}/watches/wch_run/failure-context", json={"enabled": True}, headers=mallory),
    ):
        assert call().status_code == 404  # not yours = not found
    assert client.get(f"{API}/watches/wch_done/failure-context").status_code in (401, 403)


def test_bad_input_and_finished_watches_are_refused_in_plain_words(world):
    client, alice, _, _ = world
    assert (
        client.put(
            f"{API}/watches/wch_run/failure-context", json={"enabled": True, "lines": 99}, headers=alice
        ).status_code
        == 422
    )
    over = client.put(f"{API}/watches/wch_done/failure-context", json={"enabled": True}, headers=alice)
    assert over.status_code == 409 and "over" in over.json()["detail"]
