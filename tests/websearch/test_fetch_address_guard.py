"""Address classes the page reader must refuse (ISS-0073, ISS-0195)."""

from __future__ import annotations

import pytest

from pai.websearch.fetch import is_public_address


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "169.254.169.254",
        "::1",
        "224.0.0.1",  # multicast
        "ff02::1",  # multicast
        "64:ff9b::7f00:1",  # NAT64 for 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 for 169.254.169.254
        "not-an-ip",
    ],
)
def test_internal_multicast_and_nat64_wrapped_addresses_are_refused(address: str) -> None:
    assert is_public_address(address) is False


@pytest.mark.parametrize("address", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_public_addresses_including_nat64_of_a_public_one_are_allowed(address: str) -> None:
    assert is_public_address(address) is True
