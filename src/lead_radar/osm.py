"""Firms of a profile inside an OpenStreetMap area (pure: no files, no network).

The adapter in osm_extract.py reads the map file and hands over plain data: the node ids of the
area's outline ways, node locations and tagged objects. This module draws the area, decides what
lies inside it and turns map objects into candidates.

Coordinates are (longitude, latitude) in degrees. An area is the size of a city, so plane
geometry on degrees is close enough to decide whether a point is inside.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final, Literal

import annotated_types

from lead_radar.contracts import Candidate

Point = tuple[float, float]
ObjectKind = Literal["node", "way", "relation"]

OSM_URL: Final = "https://www.openstreetmap.org"
# The roles of a boundary relation's ways that draw its outline. Others, such as subarea, do not.
OUTLINE_ROLES: Final = frozenset({"outer", "inner", ""})


class AreaError(Exception):
    """The area cannot be drawn: its relation is not in the map file, or its outline has a gap."""


@dataclass(frozen=True, slots=True)
class MapObject:
    """A tagged object from the map, with one point that stands for it."""

    kind: ObjectKind
    id: int
    tags: Mapping[str, str]
    center: Point


@dataclass(frozen=True, slots=True)
class Area:
    relation_id: int
    name: str | None
    # Closed rings: each ends with its first point. Outer and inner rings alike, see contains().
    rings: tuple[tuple[Point, ...], ...]
    bbox: tuple[float, float, float, float]  # west, south, east, north


def build_area(
    relation_id: int,
    name: str | None,
    ways: Sequence[Sequence[int]],
    locations: Mapping[int, Point],
) -> Area:
    """The area of a boundary relation from its outline ways (node ids) and node locations."""
    try:
        rings = join_rings(ways)
    except AreaError as error:
        raise AreaError(f"relation {relation_id}: {error}") from None
    if not rings:
        raise AreaError(f"relation {relation_id} has no outline in the map file")
    missing = [ref for ring in rings for ref in ring if ref not in locations]
    if missing:
        raise AreaError(
            f"relation {relation_id}: {len(missing)} outline node(s) are not in the map file, "
            f"for example node {missing[0]}"
        )
    points = tuple(tuple(locations[ref] for ref in ring) for ring in rings)
    lons = [lon for ring in points for lon, _ in ring]
    lats = [lat for ring in points for _, lat in ring]
    return Area(relation_id, name, points, (min(lons), min(lats), max(lons), max(lats)))


def join_rings(ways: Sequence[Sequence[int]]) -> list[list[int]]:
    """Ways (node-id sequences) joined end to end into closed rings, in any order and direction.

    Raises AreaError when a ring cannot be closed: a way of the outline is missing.
    """
    pending = [list(way) for way in ways if len(way) >= 2]
    rings: list[list[int]] = []
    while pending:
        ring = pending.pop(0)
        while ring[0] != ring[-1]:
            end = ring[-1]
            index = next((i for i, way in enumerate(pending) if end in (way[0], way[-1])), None)
            if index is None:
                raise AreaError(f"the outline has a gap after node {end}")
            way = pending.pop(index)
            ring.extend(way[1:] if way[0] == end else way[-2::-1])
        if len(ring) >= 4:  # three distinct points and the first again; less has no inside
            rings.append(ring)
    return rings


def contains(area: Area, point: Point) -> bool:
    """Whether the point is inside the area, by the even-odd rule over all its rings.

    A point inside a hole crosses its outer ring and its inner ring, an even number, so holes
    need no role to work, and an island inside a hole counts as inside again.
    """
    lon, lat = point
    west, south, east, north = area.bbox
    if not (west <= lon <= east and south <= lat <= north):
        return False
    crossings = 0
    for ring in area.rings:
        for (lon1, lat1), (lon2, lat2) in pairwise(ring):
            if (lat1 > lat) != (lat2 > lat) and lon < lon1 + (lat - lat1) * (lon2 - lon1) / (
                lat2 - lat1
            ):
                crossings += 1
    return crossings % 2 == 1


def center(points: Iterable[Point]) -> Point | None:
    """The middle of the points' bounding box, as Overpass's `out center` gives it."""
    lons: list[float] = []
    lats: list[float] = []
    for lon, lat in points:
        lons.append(lon)
        lats.append(lat)
    if not lons:
        return None
    return (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2


def firms(
    objects: Iterable[MapObject], tags: Sequence[str], *, fallback_city: str | None
) -> list[Candidate]:
    """Candidates from the objects that carry one of the profile's tags, a name and a website,
    sorted by map id. The first of the profile's tags an object has is its category."""
    pairs = [_split_tag(tag) for tag in tags]
    found: dict[str, Candidate] = {}
    for obj in objects:
        category = next(
            (f"{key}={value}" for key, value in pairs if obj.tags.get(key) == value), None
        )
        name = _value(obj.tags, "name", ("name", "name:uk", "name:en"))
        website = _value(obj.tags, "website", ("website", "contact:website"))
        if category is None or name is None or website is None:
            continue
        source_id = f"{obj.kind}/{obj.id}"
        street = ", ".join(
            part
            for part in (
                _first(obj.tags.get("addr:street")),
                _first(obj.tags.get("addr:housenumber")),
            )
            if part
        )
        found[source_id] = Candidate(
            source="osm",
            source_id=source_id,
            name=name,
            category=category,
            website=website,
            phone=_value(obj.tags, "phone", ("phone", "contact:phone")),
            email=_value(obj.tags, "email", ("email", "contact:email")),
            address=_cut(street, "address"),
            city=_value(obj.tags, "city", ("addr:city",)) or _cut(_first(fallback_city), "city"),
            brand=_value(obj.tags, "brand", ("brand",)),
            source_url=f"{OSM_URL}/{source_id}",
        )
    return [found[key] for key in sorted(found)]


def _split_tag(tag: str) -> tuple[str, str]:
    key, sep, value = tag.partition("=")
    if not sep or not key or not value:
        raise ValueError(f"a map tag is key=value, got {tag!r}")
    return key, value


def _first(value: str | None) -> str:
    """OpenStreetMap separates several values with ";"; the first is the main one."""
    return value.split(";")[0].strip() if value else ""


def _value(tags: Mapping[str, str], field: str, keys: Sequence[str]) -> str | None:
    """The first non-empty value among `keys`, cut to the candidate field's length."""
    for key in keys:
        text = _first(tags.get(key))
        if text:
            return _cut(text, field)
    return None


def _cut(text: str, field: str) -> str | None:
    return text[: _LIMITS[field]] if text else None


def _max_length(field: str) -> int:
    for rule in Candidate.model_fields[field].metadata:
        if isinstance(rule, annotated_types.MaxLen):
            return rule.max_length
    raise LookupError(f"Candidate.{field} has no max_length")


# The candidate's own limits, so a long value is cut here instead of failing validation there.
_LIMITS: Final = {
    field: _max_length(field)
    for field in ("name", "website", "phone", "email", "address", "city", "brand")
}
