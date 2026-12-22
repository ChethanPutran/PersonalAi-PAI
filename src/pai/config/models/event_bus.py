"""Settings for the event bus (the ``event_bus:`` section): local queue and the optional NATS transport.

The models live in the standalone ``pai-bus`` package (``pai_bus.config``) so the bus can be used without PAI; they are
re-exported here so the config schema keeps one import path.
"""

from pai_bus.config import EventBusConfig, NATSConfig

__all__ = ["EventBusConfig", "NATSConfig"]
