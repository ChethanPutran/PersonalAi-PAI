"""Channel records and every frame on the wire (design sections 6 and 7).

Three frame families, each a discriminated union on ``type``:

* ``DeviceFrame``         device -> server   (``channel.data``, ``channel.event``)
* ``ServerToDeviceFrame`` server -> device   (``channel.open``, ``channel.close``, ``channel.update``, ``channel.keepalive``)
* ``SubscriberFrame``     server -> client   (``hello``, ``data``, ``gap``, ``event``, ``state``, ``closed``)

The frames are generic: what an *item* looks like belongs to the kind (``kinds/``). Sequence numbers are assigned by
the server only: a device sends a per-channel ``batch`` counter, never a ``seq``.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

PROTOCOL_VERSION = 1
CHANNEL_ID_RE = re.compile(r"^chn_[0-9a-f]{16}$")
MAX_ITEMS_PER_FRAME = 1000
MAX_DETAIL_CHARS = 500
DEFAULT_LEASE_S = 45


def new_channel_id() -> str:
    """``chn_<16 hex>``: unguessable, never a path."""
    return f"chn_{secrets.token_hex(8)}"


class ChannelState(StrEnum):
    REQUESTED = "requested"
    OPENING = "opening"
    LIVE = "live"
    SOURCE_LOST = "source_lost"
    CLOSED = "closed"
    FAILED = "failed"


class CloseReason(StrEnum):
    NO_SUBSCRIBERS = "no_subscribers"
    USER_CLOSED = "user_closed"
    EXPIRED = "expired"
    SERVER_STOPPING = "server_stopping"
    SERVER_RESTARTED = "server_restarted"
    STREAMING_DISABLED = "streaming_disabled"
    SNAPSHOT_DONE = "snapshot_done"
    TOO_SLOW = "too_slow"
    LEASE_EXPIRED = "lease_expired"
    SOURCE_ERROR = "source_error"


class EventKind(StrEnum):
    ROTATED = "rotated"
    TRUNCATED = "truncated"
    FILE_MISSING = "file_missing"
    SOURCE_ERROR = "source_error"
    UPDATED = "updated"


class ChannelLimits(BaseModel):
    """Per-channel limits the device applies before anything leaves it (design section 7, initial values)."""
    model_config = ConfigDict(extra="forbid")

    max_line_bytes: StrictInt = Field(default=4096, ge=64, le=65536)
    max_lines_per_s: StrictInt = Field(default=200, ge=1, le=10000)
    max_bytes_per_s: StrictInt = Field(default=262144, ge=1024, le=16 * 1024 * 1024)
    batch_ms: StrictInt = Field(default=200, ge=20, le=5000)


class _Frame(BaseModel):
    """Wire frames never coerce: a number is a number and a flag is a boolean (the JSON Schema says so too)."""
    model_config = ConfigDict(extra="forbid")


def _channel_id(v: str) -> str:
    if not CHANNEL_ID_RE.match(v):
        raise ValueError("channel_id must look like chn_<16 hex>")
    return v


ChannelId = Annotated[str, Field(pattern=CHANNEL_ID_RE.pattern)]
Item = Dict[str, Any]


# ---------------------------------------------------------------- device -> server
class ChannelData(_Frame):
    type: Literal["channel.data"] = "channel.data"
    channel_id: ChannelId
    batch: StrictInt = Field(ge=1)                      # per channel, strictly increasing; the server assigns seq numbers
    items: List[Item] = Field(max_length=MAX_ITEMS_PER_FRAME)
    dropped: StrictInt = Field(default=0, ge=0)         # items the device discarded in this batch to respect its limits
    final: StrictBool = False                           # last batch of a snapshot (follow=false): the source is done


class ChannelEvent(_Frame):
    type: Literal["channel.event"] = "channel.event"
    channel_id: ChannelId
    kind: EventKind
    detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)


DeviceFrame = Annotated[Union[ChannelData, ChannelEvent], Field(discriminator="type")]


# ---------------------------------------------------------------- server -> device
class ChannelOpen(_Frame):
    type: Literal["channel.open"] = "channel.open"
    channel_id: ChannelId
    kind: str = Field(min_length=1, max_length=64)
    version: StrictInt = Field(default=1, ge=1)
    params: Dict[str, Any] = Field(default_factory=dict)
    limits: ChannelLimits = Field(default_factory=ChannelLimits)
    lease_s: StrictInt = Field(default=DEFAULT_LEASE_S, ge=5, le=600)
    from_seq: StrictInt = Field(default=0, ge=0)
    # The device that asked (None = the web, a schedule, ...). The device enforces its own remote-use switch with it:
    # anything not requested by this very device is remote.
    requested_by_device: Optional[StrictStr] = Field(default=None, max_length=128)


class ChannelClose(_Frame):
    type: Literal["channel.close"] = "channel.close"
    channel_id: ChannelId
    reason: CloseReason


class ChannelUpdate(_Frame):
    """Pushdown (design 4.4): change updatable fields of a running source. The kind says which fields may change."""
    type: Literal["channel.update"] = "channel.update"
    channel_id: ChannelId
    patch: Dict[str, Any] = Field(min_length=1)


class ChannelKeepalive(_Frame):
    type: Literal["channel.keepalive"] = "channel.keepalive"
    channel_id: ChannelId


ServerToDeviceFrame = Annotated[
    Union[ChannelOpen, ChannelClose, ChannelUpdate, ChannelKeepalive], Field(discriminator="type")]


# ---------------------------------------------------------------- server -> subscriber
class Hello(_Frame):
    type: Literal["hello"] = "hello"
    channel: Dict[str, Any]
    kind: Dict[str, Any]                          # the kind descriptor (design 4.2)
    oldest_seq: StrictInt = Field(ge=0)                 # first sequence still in the ring buffer (0 = nothing yet)
    latest_seq: StrictInt = Field(ge=0)


class DataOut(_Frame):
    type: Literal["data"] = "data"
    first_seq: StrictInt = Field(ge=1)                  # item i of the frame has sequence first_seq + i
    items: List[Item] = Field(max_length=MAX_ITEMS_PER_FRAME)
    dropped: StrictInt = Field(default=0, ge=0)


class Gap(_Frame):
    type: Literal["gap"] = "gap"
    from_seq: StrictInt = Field(ge=1)                   # both inclusive: exactly the missed sequences
    to_seq: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> "Gap":
        if self.to_seq < self.from_seq:
            raise ValueError("to_seq must be >= from_seq")
        return self


class EventOut(_Frame):
    type: Literal["event"] = "event"
    kind: EventKind
    detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)


class StateOut(_Frame):
    type: Literal["state"] = "state"
    state: ChannelState
    detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)


class Closed(_Frame):
    type: Literal["closed"] = "closed"
    reason: CloseReason
    message: str = Field(max_length=MAX_DETAIL_CHARS)   # plain words for the user


SubscriberFrame = Annotated[
    Union[Hello, DataOut, Gap, EventOut, StateOut, Closed], Field(discriminator="type")]


# ---------------------------------------------------------------- the record
class Channel(BaseModel):
    """What the service keeps about one channel (in memory in v1; see design 7.1)."""
    id: str
    user_id: str
    device_id: str
    kind: str
    kind_version: int = 1
    params: Dict[str, Any] = Field(default_factory=dict)
    state: ChannelState = ChannelState.REQUESTED
    close_reason: Optional[CloseReason] = None
    created_at: datetime
    updated_at: datetime
    expires_at: Optional[datetime] = None

    @model_validator(mode="after")
    def _id(self) -> "Channel":
        _channel_id(self.id)
        return self

    def public(self) -> Dict[str, Any]:
        """The view a client may see: never the owner's id and never raw device internals."""
        return {"id": self.id, "device_id": self.device_id, "kind": self.kind, "version": self.kind_version,
                "state": self.state.value, "close_reason": self.close_reason.value if self.close_reason else None,
                "created_at": self.created_at.isoformat(), "expires_at": self.expires_at.isoformat() if self.expires_at else None}
