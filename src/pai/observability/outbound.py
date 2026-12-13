"""Helpers for tracing calls to outside services."""

from __future__ import annotations

from urllib.parse import urlsplit


def host_of(url: str) -> str:
    """Only the host of a URL, for a span attribute. The full URL carries the query and sometimes an API key, so it
    never goes into a trace."""
    try:
        return urlsplit(url or "").hostname or ""
    except ValueError:
        return ""
