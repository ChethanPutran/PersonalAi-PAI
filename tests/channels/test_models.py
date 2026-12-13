from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from pai.channels.models import (
    CHANNEL_ID_RE,
    Channel,
    ChannelData,
    ChannelOpen,
    ChannelState,
    DeviceFrame,
    Gap,
    ServerToDeviceFrame,
    SubscriberFrame,
    new_channel_id,
)

CID = "chn_0123456789abcdef"


def test_channel_ids_are_unguessable_and_never_paths():
    ids = {new_channel_id() for _ in range(200)}
    assert len(ids) == 200 and all(CHANNEL_ID_RE.match(i) for i in ids)


@pytest.mark.parametrize(
    "bad", ["chn_", "chn_XYZ", "../x", "chn_0123456789abcde", "chn_0123456789abcdef0", "", "CHN_0123456789abcdef"]
)
def test_a_bad_channel_id_is_refused_on_every_frame(bad):
    with pytest.raises(ValidationError):
        ChannelData(channel_id=bad, batch=1, items=[])
    with pytest.raises(ValidationError):
        ChannelOpen(channel_id=bad, kind="log.tail")


def test_a_device_never_sends_a_sequence_number_and_unknown_fields_are_refused():
    ta = TypeAdapter(DeviceFrame)
    ok = {"type": "channel.data", "channel_id": CID, "batch": 1, "items": []}
    assert ta.validate_python(ok).batch == 1
    for extra in ({"seq": 3}, {"anything": 1}):
        with pytest.raises(ValidationError):
            ta.validate_python({**ok, **extra})
    with pytest.raises(ValidationError):
        ta.validate_python({k: v for k, v in ok.items() if k != "batch"})


def test_batches_start_at_one_and_frames_are_bounded():
    with pytest.raises(ValidationError):
        ChannelData(channel_id=CID, batch=0, items=[])
    with pytest.raises(ValidationError):
        ChannelData(channel_id=CID, batch=1, items=[{"text": "x", "ts": 1}] * 1001)
    with pytest.raises(ValidationError):
        ChannelData(channel_id=CID, batch=1, items=[], dropped=-1)


def test_frames_are_told_apart_by_type_and_an_unknown_type_is_refused():
    d = TypeAdapter(ServerToDeviceFrame)
    assert type(d.validate_python({"type": "channel.keepalive", "channel_id": CID})).__name__ == "ChannelKeepalive"
    with pytest.raises(ValidationError):
        d.validate_python({"type": "channel.explode", "channel_id": CID})
    with pytest.raises(ValidationError):  # a device frame is not a server->device frame
        d.validate_python({"type": "channel.data", "channel_id": CID, "batch": 1, "items": []})


def test_open_defaults_carry_the_limits_and_lease_from_the_design():
    o = ChannelOpen(channel_id=CID, kind="log.tail")
    assert o.lease_s == 45 and o.from_seq == 0 and o.version == 1
    assert (o.limits.max_line_bytes, o.limits.max_lines_per_s, o.limits.max_bytes_per_s, o.limits.batch_ms) == (
        4096,
        200,
        262144,
        200,
    )
    with pytest.raises(ValidationError):
        ChannelOpen(channel_id=CID, kind="log.tail", lease_s=1)


def test_a_gap_is_an_inclusive_ordered_range():
    assert Gap(from_seq=5, to_seq=5).to_seq == 5
    with pytest.raises(ValidationError):
        Gap(from_seq=9, to_seq=3)
    with pytest.raises(ValidationError):
        Gap(from_seq=0, to_seq=3)


def test_subscriber_frames_cover_the_documented_set():
    ta = TypeAdapter(SubscriberFrame)
    for f in (
        {"type": "hello", "channel": {}, "kind": {}, "oldest_seq": 0, "latest_seq": 0},
        {"type": "data", "first_seq": 1, "items": []},
        {"type": "gap", "from_seq": 1, "to_seq": 2},
        {"type": "event", "kind": "rotated"},
        {"type": "state", "state": "live"},
        {"type": "closed", "reason": "expired", "message": "The stream timed out."},
    ):
        ta.validate_python(f)


def test_the_public_view_of_a_channel_hides_the_owner_and_the_params():
    now = datetime.now(UTC)
    ch = Channel(
        id=CID,
        user_id="u1",
        device_id="d1",
        kind="log.tail",
        params={"path": "/secret/x.log"},
        created_at=now,
        updated_at=now,
    )
    pub = ch.public()
    assert pub["state"] == ChannelState.REQUESTED.value and pub["id"] == CID
    assert "user_id" not in pub and "params" not in pub and "/secret" not in str(pub)


def test_a_channel_record_refuses_a_bad_id():
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        Channel(id="not-an-id", user_id="u", device_id="d", kind="k", created_at=now, updated_at=now)
