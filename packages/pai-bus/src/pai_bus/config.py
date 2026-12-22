"""Settings of the event bus: the local queue size and the optional NATS transport.

An application embeds :class:`EventBusConfig` in its own settings (PAI's ``event_bus:`` section) or builds one directly.
"""

from pydantic import BaseModel, Field


class NATSConfig(BaseModel):
    """Where the optional NATS transport connects."""

    url: str = Field(default="nats://localhost:4222")
    servers: list[str] = Field(default=["nats://localhost:4222"])


class EventBusConfig(BaseModel):
    """Event bus configuration.

    Only ``nats_enabled``, ``nats.url`` and ``max_queue_size`` are read by :class:`pai_bus.EventBus`; the other fields are
    accepted for configuration compatibility (connection timeouts are fixed in the bus today).
    """

    nats_enabled: bool = Field(default=False)
    nats: NATSConfig = Field(default_factory=NATSConfig)
    max_queue_size: int = Field(default=1000)
    num_workers: int = Field(default=1)
    max_reconnect_attempts: int = Field(default=10)
    reconnect_time_wait: int = Field(default=2)
    connect_timeout: int = Field(default=5)
    drain_timeout: int = Field(default=10)
