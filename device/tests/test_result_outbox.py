import json
import os
import time

from pai_device.outbox import ResultOutbox


def frame(i, **kw):
    return {"type": "result", "request_id": i, "result": {"ok": True}, **kw}


def test_save_pending_remove_marks_late_and_is_owner_only(tmp_path):
    box = ResultOutbox(tmp_path / "o")
    assert box.save(frame("r1"))
    path = tmp_path / "o" / "r1.json"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    (got,) = box.pending()
    assert got["late"] is True and got["request_id"] == "r1" and "saved_at" not in got
    box.remove("r1")
    assert box.pending() == []


def test_bounds_size_count_and_age(tmp_path):
    box = ResultOutbox(tmp_path, max_entries=3, max_bytes=200, max_age=60)
    assert not box.save(frame("big", result={"x": "y" * 500}))
    assert not box.save({"type": "result"})
    for i in range(5):
        assert box.save(frame(f"r{i}"))
        time.sleep(0.01)
    assert len(list(tmp_path.glob("*.json"))) == 3
    old = tmp_path / "r4.json"
    data = json.loads(old.read_text()); data["saved_at"] = time.time() - 3600
    old.write_text(json.dumps(data))
    assert all(f["request_id"] != "r4" for f in box.pending())
    assert not old.exists()


def test_request_id_cannot_escape_the_folder(tmp_path):
    box = ResultOutbox(tmp_path / "o")
    box.save(frame("../../evil"))
    assert not (tmp_path / "evil.json").exists()
    assert len(list((tmp_path / "o").glob("*.json"))) == 1


import asyncio

from pai_device.agent.agent import DeviceAgent


class _WS:
    def __init__(self, up): self.up, self.sent = up, []
    async def send(self, f):
        if not self.up:
            raise RuntimeError("WebSocket not connected")
        self.sent.append(f)


def _agent(tmp_path, up):
    agent = object.__new__(DeviceAgent)
    agent.ws = _WS(up=up)
    agent.outbox = ResultOutbox(tmp_path)
    return agent


def test_agent_keeps_a_result_while_offline_and_resends_it_after_reconnect(tmp_path):
    agent = _agent(tmp_path, up=False)

    async def go():
        await agent._send_result(frame("r9"))
        assert agent.ws.sent == [] and len(agent.outbox.pending()) == 1
        await agent._flush_outbox()                      # still down: kept
        assert len(agent.outbox.pending()) == 1
        agent.ws.up = True
        await agent._flush_outbox()
        assert agent.ws.sent[0]["late"] is True and agent.ws.sent[0]["request_id"] == "r9"
        assert len(agent.outbox.pending()) == 1          # sent is not delivered: it stays until the backend acknowledges
        await agent._handle_ws_message({"type": "result_ack", "request_id": "r9"})
        assert agent.outbox.pending() == []
    asyncio.run(go())


def test_a_sent_result_stays_until_acknowledged_so_one_lost_in_flight_is_resent(tmp_path):
    agent = _agent(tmp_path, up=True)

    async def go():
        await agent._send_result(frame("r1"))
        assert agent.ws.sent[0]["request_id"] == "r1"
        assert len(agent.outbox.pending()) == 1          # the socket took it, nobody confirmed
        await agent._flush_outbox()                      # the connection dropped and came back
        assert [f.get("late") for f in agent.ws.sent] == [None, True]
        await agent._handle_ws_message({"type": "result_ack", "request_id": "r1"})
        await agent._handle_ws_message({"type": "result_ack", "request_id": "unknown"})      # harmless
        assert agent.outbox.pending() == []
        await agent._flush_outbox()
        assert len(agent.ws.sent) == 2                   # nothing left to resend
    asyncio.run(go())
