"""Channels: live, subscriber-driven flows of data from a device to the user's client.

Design: ``design_docs/04_communication/channels_design.md``. This package is the control-plane core (models, kind descriptors, the state
machine and the wire schema). It deliberately imports nothing heavy so tooling and tests can use it alone.
"""
