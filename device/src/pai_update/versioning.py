"""Versions and release channels.

Every component (app, backend, agent, each plugin, each service) has its OWN version. The channel of a release is
derived from the version itself, so a build cannot claim to be more stable than it is:

    1.4.0            stable
    1.5.0-beta.2     beta      (PEP 440: b / rc)
    1.5.0-dev.7      dev       (PEP 440: .dev / a)

A client on ``stable`` sees only stable releases, ``beta`` sees beta and stable, ``dev`` sees everything.
"""
from __future__ import annotations

from enum import Enum
from typing import Optional

from packaging.version import InvalidVersion, Version


class Channel(str, Enum):
    STABLE = "stable"
    BETA = "beta"
    DEV = "dev"

    @property
    def rank(self) -> int:
        return {"stable": 0, "beta": 1, "dev": 2}[self.value]


def parse_version(value: Optional[str]) -> Optional[Version]:
    if not value:
        return None
    try:
        return Version(str(value).strip().lstrip("vV"))
    except InvalidVersion:
        return None


def require_version(value: str) -> Version:
    v = parse_version(value)
    if v is None:
        raise ValueError(f"not a valid version: {value!r}")
    return v


def release_channel(version: str) -> Channel:
    v = require_version(version)
    if v.is_devrelease:
        return Channel.DEV
    if v.pre is not None:
        return Channel.DEV if v.pre[0] == "a" else Channel.BETA
    return Channel.STABLE


def channel_allows(client: Channel, release: Channel) -> bool:
    """May a client following ``client`` install a release of channel ``release``?"""
    return release.rank <= client.rank


def is_newer(candidate: Optional[str], current: Optional[str]) -> bool:
    c, cur = parse_version(candidate), parse_version(current)
    return c is not None and cur is not None and c > cur
