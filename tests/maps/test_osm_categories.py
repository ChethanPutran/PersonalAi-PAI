"""The OpenStreetMap tag of a category as a model writes it (ISS-0567)."""

from __future__ import annotations

import httpx
import pytest

from pai.maps.geo import Point
from pai.maps.providers.base import MapsError
from pai.maps.providers.osm import OSM, category_tag


@pytest.mark.parametrize(
    ("category", "tag"),
    [
        ("clothing store", "shop=clothes"),
        ("Clothing stores", "shop=clothes"),
        ("shoe store", "shop=shoes"),
        ("shoes", "shop=shoes"),
        ("shopping_mall", "shop=mall"),
        ("movie theater", "amenity=cinema"),
        ("railway station", "railway=station"),
        ("restaurants", "amenity=restaurant"),
        ("atms", "amenity=atm"),
        ("veterinary", "amenity=veterinary"),
    ],
)
def test_category(category: str, tag: str) -> None:
    assert category_tag(category) == tag


def _provider() -> OSM:
    provider = OSM(urls={})
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"elements": []}))
    )
    return provider


async def test_nothing_for_an_unknown_category_is_not_none_nearby() -> None:
    with pytest.raises(MapsError, match="no category"):
        await _provider()._nearby(Point(13.0, 77.5), 5000, "tailor", 5)


async def test_nothing_for_a_known_category_is_an_empty_list() -> None:
    assert await _provider()._nearby(Point(13.0, 77.5), 5000, "clothing store", 5) == []
