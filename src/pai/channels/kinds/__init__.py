"""Channel kinds: what a channel carries and how its parameters and items are checked (design 4.2).

A kind is described once by a ``KindDescriptor`` and implemented twice: here on the server (validate parameters and
items) and on the device (the reader that produces them). The registry is how the service finds a kind by
``name/version`` and how a client learns what the server can describe.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from ..descriptor import KindDescriptor, parse_ref


class ParamError(ValueError):
    """The parameters of a channel are not acceptable. The message is plain words for the user."""


class ItemError(ValueError):
    """A device sent an item that does not match the kind's item schema. Never shown with the item's content."""


@runtime_checkable
class ChannelKind(Protocol):
    descriptor: KindDescriptor

    def validate_params(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Return the normalised parameters (defaults filled in) or raise ``ParamError``."""

    def validate_item(self, item: Mapping[str, Any]) -> dict[str, Any]:
        """Return the item if it matches the kind's item schema and limits, else raise ``ItemError``."""

    def path_of(self, params: Mapping[str, Any]) -> str | None:
        """The file path a channel will read, for the up-front Files plugin / folder checks (None if none)."""


class KindRegistry:
    def __init__(self) -> None:
        self._kinds: dict[tuple[str, int], ChannelKind] = {}

    def register(self, kind: ChannelKind) -> None:
        key = (kind.descriptor.name, kind.descriptor.version)
        if key in self._kinds:
            raise ValueError(f"kind {kind.descriptor.ref} is already registered")
        self._kinds[key] = kind

    def get(self, name: str, version: int) -> ChannelKind | None:
        return self._kinds.get((name, version))

    def get_ref(self, ref: str) -> ChannelKind | None:
        name, version = parse_ref(ref)
        return self.get(name, version)

    def refs(self) -> list[str]:
        return sorted(k.descriptor.ref for k in self._kinds.values())

    def descriptors(self) -> list[KindDescriptor]:
        return [self._kinds[k].descriptor for k in sorted(self._kinds)]

    def supported_by(self, refs: list[str]) -> list[str]:
        """The refs in ``refs`` this registry knows (used to match a device's or a client's list against ours)."""
        known = set(self.refs())
        return [r for r in refs if r in known]


def default_registry() -> KindRegistry:
    """The kinds shipped with PAI. A new kind is added here (and on the device)."""
    from .log_tail import LogTailKind

    registry = KindRegistry()
    registry.register(LogTailKind())
    return registry
