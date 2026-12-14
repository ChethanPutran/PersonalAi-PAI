"""A folder name in a watch's log path is placed on the watched device (PAI-PLG-015, step 8)."""

import pytest

from pai.files import resolve_path
from pai.security.scopes.filesystem import known_folders_from
from pai.watch.builtins import build_watch_capabilities
from pai.watch.service import MemoryWatchStore, WatchService
from tests.watch.test_watch_service import Clock, Devices, Notifier


def _placer(roots):
    known = known_folders_from({"documents": "/storage/emulated/0/Documents"})

    async def place(device_id, text):
        return resolve_path(text, folders=known, allowed_roots=list(roots), device_home=None)

    return place


def _create_capability(placer):
    svc = WatchService(
        store=MemoryWatchStore(), devices=Devices(), notifier=Notifier(), clock=Clock(), path_placer=placer
    )
    caps = {c.id: c for c in build_watch_capabilities(svc)}
    return svc, caps["watch.create"]


async def _run(cap, log_path):
    handler = cap.handler
    return await handler({"device": "srv", "log": {"path": log_path}}, user_id="u1")


@pytest.mark.asyncio
async def test_the_log_path_is_placed_on_the_watched_device():
    svc, cap = _create_capability(_placer(["/storage/emulated/0/Documents"]))
    view = await _run(cap, "Documents/train.log")
    stored = next(iter(svc._watches.values()))
    assert stored["spec"]["log"]["path"] == "/storage/emulated/0/Documents/train.log"
    assert view["id"] == stored["id"]


@pytest.mark.asyncio
async def test_a_log_path_that_cannot_be_placed_says_why_in_plain_words():
    _, cap = _create_capability(_placer(["/a", "/b"]))
    with pytest.raises(ValueError, match="relative path"):
        await _run(cap, "train.log")


@pytest.mark.asyncio
async def test_without_a_placer_an_absolute_path_works_as_before_and_a_name_is_still_refused():
    svc, cap = _create_capability(None)
    await _run(cap, "/home/me/train.log")
    assert next(iter(svc._watches.values()))["spec"]["log"]["path"] == "/home/me/train.log"
    with pytest.raises(ValueError, match="invalid watch"):
        await _run(cap, "Documents/train.log")
