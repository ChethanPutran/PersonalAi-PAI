"""A repeated notification is pushed once per window and carries a collapse key."""

from __future__ import annotations

import sys
import types

import pytest

from pai.notifications.push_service import PushService, collapse_key


class _Resp:
    def __init__(self, n):
        self.success_count = n


@pytest.fixture
def fcm(monkeypatch):
    sent = []
    messaging = types.SimpleNamespace(
        AndroidConfig=lambda **kw: types.SimpleNamespace(**kw),
        AndroidNotification=lambda **kw: kw,
        APNSConfig=lambda **kw: types.SimpleNamespace(**kw),
        APNSPayload=lambda **kw: kw,
        Aps=lambda **kw: kw,
        Notification=lambda **kw: kw,
        MulticastMessage=lambda **kw: types.SimpleNamespace(**kw),
    )
    state = {"ok": True}

    def send_each_for_multicast(msg):
        sent.append(msg)
        return _Resp(len(msg.tokens) if state["ok"] else 0)

    messaging.send_each_for_multicast = send_each_for_multicast
    pkg = types.ModuleType("firebase_admin")
    pkg.messaging = messaging
    monkeypatch.setitem(sys.modules, "firebase_admin", pkg)
    monkeypatch.setitem(sys.modules, "firebase_admin.messaging", messaging)
    svc = PushService()
    svc._ready = True
    return svc, sent, state


async def test_same_event_is_sent_once(fcm):
    svc, sent, _ = fcm
    data = {"type": "task_done", "task_id": "t1", "status": "completed"}
    assert await svc.send(["a", "b"], "Done", "ok", data) == 2
    assert await svc.send(["b", "a"], "Done", "ok", data) == 2  # duplicate: reported delivered, not resent
    assert len(sent) == 1


async def test_other_status_or_subject_is_not_a_duplicate(fcm):
    svc, sent, _ = fcm
    await svc.send(["a"], "T", "b", {"task_id": "t1", "status": "running"})
    await svc.send(["a"], "T", "b", {"task_id": "t1", "status": "failed"})
    await svc.send(["a"], "T", "b", {"task_id": "t2", "status": "failed"})
    assert len(sent) == 3


async def test_window_expires(fcm):
    svc, sent, _ = fcm
    svc.dedup_window = 0.0
    await svc.send(["a"], "T", "b", {"task_id": "t1"})
    await svc.send(["a"], "T", "b", {"task_id": "t1"})
    assert len(sent) == 2


async def test_failed_send_is_not_remembered(fcm):
    svc, sent, state = fcm
    state["ok"] = False
    assert await svc.send(["a"], "T", "b", {"task_id": "t1"}) == 0
    state["ok"] = True
    assert await svc.send(["a"], "T", "b", {"task_id": "t1"}) == 1
    assert len(sent) == 2


async def test_collapse_key_reaches_android_and_apns(fcm):
    svc, sent, _ = fcm
    await svc.send(["a"], "T", "b", {"task_id": "t1", "status": "x"})
    m = sent[0]
    assert m.android.collapse_key and m.apns.headers["apns-collapse-id"] == m.android.collapse_key


def test_collapse_key_uses_first_subject():
    assert collapse_key("T", "b", {"type": "w", "watch_id": "w9", "status": "done"}) == "w|w9|done|T|b"
