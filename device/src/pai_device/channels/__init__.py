"""Channels on the device: live, subscriber-driven flows of data to the user's client (design: design_docs/04_communication/channels_design.md).

The backend sends ``channel.open`` / ``channel.close`` / ``channel.update`` / ``channel.keepalive``; this package opens a
bounded reader (``log.tail`` first), batches what it reads under per-channel limits and sends ``channel.data`` /
``channel.event`` frames back. Nothing is read while no channel is open, and nothing is kept: lines exist only in the
batch being sent. This package imports nothing from ``pai``.
"""

from .runner import KINDS, ChannelRunner

__all__ = ["KINDS", "ChannelRunner"]
