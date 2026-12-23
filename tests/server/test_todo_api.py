"""The /todos routes on the real app: the user's switch, their own items only, and the whole life of an item."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pai.server.factory import create_application
from tests.leaks.helpers import isolated_config
from tests.server.test_account_and_remote_access_api import signup

URL = "/api/v1/todos"


def test_the_life_of_a_todo_over_the_api(tmp_path: Path) -> None:
    with TestClient(create_application(isolated_config(tmp_path))) as client:
        ana, ben = signup(client, "ana-t@example.com"), signup(client, "ben-t@example.com")
        off = client.get(URL, headers=ana)
        assert (off.status_code, off.json()["detail"]["code"]) == (403, "todo_plugin_disabled")
        assert client.get(URL).status_code == 401
        for who in (ana, ben):
            assert client.post("/api/v1/plugins/todo/enable", json={}, headers=who).status_code == 200

        draft = {"title": "Pay rent", "due": "2099-01-05", "remind": True, "list": "Home"}
        made = client.post(URL, json=draft, headers=ana)
        assert made.status_code == 201
        item = made.json()
        assert (item["title"], item["due"], item["remind"], item["list"]) == ("Pay rent", "2099-01-05", True, "Home")
        assert [s["title"] for s in client.get("/api/v1/schedules", headers=ana).json()] == ["Pay rent"]

        mine = f"{URL}/{item['id']}"
        assert client.get(URL, params={"list": "home"}, headers=ana).json()["items"] == [item]
        assert client.get(URL, params={"due": "today"}, headers=ana).json()["count"] == 0
        assert client.get(URL, headers=ben).json()["items"] == []
        for answer in (client.patch(mine, json={"done": True}, headers=ben), client.delete(mine, headers=ben)):
            assert answer.status_code == 404
        assert client.patch(f"{URL}/Pay rent", json={"done": True}, headers=ana).status_code == 404  # ids only here

        assert client.patch(mine, json={"due": "soon"}, headers=ana).status_code == 422
        cleared = client.patch(mine, json={"due": None}, headers=ana).json()
        assert (cleared["due"], cleared["remind"], cleared["title"]) == (None, False, "Pay rent")
        assert client.patch(mine, json={"done": True}, headers=ana).json()["done"]
        assert client.get(URL, params={"done": True}, headers=ana).json()["count"] == 1
        assert client.delete(mine, headers=ana).status_code == 204
        assert client.delete(mine, headers=ana).status_code == 404
