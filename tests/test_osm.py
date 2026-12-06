from __future__ import annotations

import random
from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lead_radar.contracts import Candidate
from lead_radar.osm import (
    Area,
    AreaError,
    MapObject,
    ObjectKind,
    build_area,
    center,
    contains,
    firms,
    join_rings,
)

TAGS = ["office=accountant", "office=lawyer"]
# a square with a square hole: 0..10 with 4..6 left out
SQUARE = {1: (0.0, 0.0), 2: (10.0, 0.0), 3: (10.0, 10.0), 4: (0.0, 10.0)}
HOLE = {5: (4.0, 4.0), 6: (6.0, 4.0), 7: (6.0, 6.0), 8: (4.0, 6.0)}


def square_with_hole() -> Area:
    ways = [[1, 2, 3], [1, 4, 3], [5, 6, 7, 8, 5]]
    return build_area(7, "Квадрат", ways, {**SQUARE, **HOLE})


def rotations(ring: list[int]) -> set[tuple[int, ...]]:
    """Every way of writing a closed ring: any start, either direction."""
    open_ring = ring[:-1]
    found: set[tuple[int, ...]] = set()
    for direction in (open_ring, open_ring[::-1]):
        for start in range(len(direction)):
            turned = direction[start:] + direction[:start]
            found.add((*turned, turned[0]))
    return found


# --- the outline -------------------------------------------------------------------------


def test_ways_join_into_closed_rings_in_any_order_and_direction() -> None:
    rings = join_rings([[3, 4], [1, 2], [4, 1], [3, 2], [5, 6, 7, 5]])
    assert len(rings) == 2
    assert tuple(rings[0]) in rotations([1, 2, 3, 4, 1])
    assert rings[1] == [5, 6, 7, 5]


@given(
    cuts=st.sets(st.integers(min_value=1, max_value=19), max_size=8),
    flips=st.lists(st.booleans(), min_size=20, max_size=20),
    order=st.randoms(use_true_random=False),
)
def test_a_ring_cut_into_pieces_joins_back_whole(
    cuts: set[int], flips: list[bool], order: random.Random
) -> None:
    ring = [*range(100, 120), 100]
    pieces = [ring[a : b + 1] for a, b in pairwise([0, *sorted(cuts), 20])]
    pieces = [piece[::-1] if flip else piece for piece, flip in zip(pieces, flips, strict=False)]
    order.shuffle(pieces)
    [joined] = join_rings(pieces)
    assert tuple(joined) in rotations(ring)


def test_an_outline_with_a_gap_is_refused() -> None:
    with pytest.raises(AreaError, match="gap after node 3"):
        join_rings([[1, 2, 3], [4, 1]])


def test_degenerate_pieces_draw_nothing() -> None:
    assert join_rings([[1], [2, 3, 2]]) == []


def test_an_area_needs_an_outline_and_every_outline_node() -> None:
    with pytest.raises(AreaError, match="relation 7 has no outline"):
        build_area(7, None, [], SQUARE)
    with pytest.raises(AreaError, match=r"relation 7: 1 outline node\(s\) are not in the map file"):
        build_area(7, None, [[1, 2, 3, 4, 1]], {1: (0.0, 0.0), 2: (1.0, 0.0), 3: (1.0, 1.0)})
    with pytest.raises(AreaError, match="relation 7: the outline has a gap"):
        build_area(7, None, [[1, 2, 3]], SQUARE)


def test_an_area_keeps_its_name_and_bounding_box() -> None:
    area = square_with_hole()
    assert area.name == "Квадрат"
    assert area.bbox == (0.0, 0.0, 10.0, 10.0)


# --- inside or not -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("point", "inside"),
    [
        ((1.0, 1.0), True),
        ((9.9, 5.0), True),
        ((5.0, 5.0), False),  # in the hole
        ((4.5, 3.9), True),  # just below the hole
        ((-0.1, 5.0), False),
        ((5.0, 10.1), False),
        ((20.0, 20.0), False),
    ],
)
def test_points_inside_the_outline_and_outside_the_hole_are_inside(
    point: tuple[float, float], inside: bool
) -> None:
    assert contains(square_with_hole(), point) is inside


def test_an_island_in_a_hole_is_inside_again() -> None:
    island = {9: (4.5, 4.5), 10: (5.5, 4.5), 11: (5.5, 5.5), 12: (4.5, 5.5)}
    ways = [[1, 2, 3, 4, 1], [5, 6, 7, 8, 5], [9, 10, 11, 12, 9]]
    area = build_area(7, None, ways, {**SQUARE, **HOLE, **island})
    assert contains(area, (5.0, 5.0))
    assert not contains(area, (4.2, 5.0))


@given(
    lon=st.floats(min_value=-5, max_value=15, allow_nan=False),
    lat=st.floats(min_value=-5, max_value=15, allow_nan=False),
)
def test_contains_agrees_with_rectangle_arithmetic(lon: float, lat: float) -> None:
    def strictly_in(box: tuple[float, float, float, float]) -> bool:
        return box[0] < lon < box[2] and box[1] < lat < box[3]

    def on_edge(box: tuple[float, float, float, float]) -> bool:
        return (lon in (box[0], box[2]) and box[1] <= lat <= box[3]) or (
            lat in (box[1], box[3]) and box[0] <= lon <= box[2]
        )

    outer, hole = (0.0, 0.0, 10.0, 10.0), (4.0, 4.0, 6.0, 6.0)
    if on_edge(outer) or on_edge(hole):
        return  # a point on an edge may land on either side
    expected = strictly_in(outer) and not strictly_in(hole)
    assert contains(square_with_hole(), (lon, lat)) is expected


def test_center_is_the_middle_of_the_bounding_box() -> None:
    assert center([(0.0, 0.0), (2.0, 0.0), (2.0, 4.0), (0.0, 1.0)]) == (1.0, 2.0)
    assert center([]) is None


# --- map objects to candidates -----------------------------------------------------------


def obj(object_id: int, tags: dict[str, str], kind: ObjectKind = "node") -> MapObject:
    return MapObject(kind, object_id, tags, (1.0, 1.0))


def test_map_objects_become_candidates_in_the_service_shape() -> None:
    found = firms(
        [
            obj(
                2,
                {
                    "office": "accountant",
                    "name": "Аудит Плюс",
                    "website": "auditplus.com.ua; https://old.ua",
                    "phone": "+380441234567",
                    "addr:street": "Хрещатик",
                    "addr:housenumber": "10",
                },
            ),
            obj(
                1,
                {
                    "office": "lawyer",
                    "name:uk": "ЮК Лекс",
                    "contact:website": "https://lex.ua",
                    "contact:email": "info@lex.ua",
                    "brand": "Лекс",
                    "addr:city": "Бровари",
                },
                "way",
            ),
        ],
        TAGS,
        fallback_city="Київ",
    )
    assert found[0] == Candidate(
        source="osm",
        source_id="node/2",
        name="Аудит Плюс",
        category="office=accountant",
        website="auditplus.com.ua",
        phone="+380441234567",
        address="Хрещатик, 10",
        city="Київ",
        source_url="https://www.openstreetmap.org/node/2",
    )
    assert (found[1].source_id, found[1].name, found[1].website) == (
        "way/1",
        "ЮК Лекс",
        "https://lex.ua",
    )
    assert (found[1].city, found[1].brand, found[1].email) == ("Бровари", "Лекс", "info@lex.ua")


def test_objects_without_a_name_a_website_or_a_profile_tag_are_left_out() -> None:
    found = firms(
        [
            obj(1, {"office": "accountant", "website": "a.ua"}),
            obj(2, {"office": "accountant", "name": "B"}),
            obj(3, {"office": "dentist", "name": "C", "website": "c.ua"}),
            obj(4, {"office": "accountant", "name": " ; ", "website": "d.ua"}),
            obj(5, {"office": "accountant", "name": "E", "website": "e.ua"}),
            obj(5, {"office": "accountant", "name": "E", "website": "e.ua"}),
        ],
        TAGS,
        fallback_city=None,
    )
    assert [firm.source_id for firm in found] == ["node/5"]
    assert found[0].city is None


def test_the_first_profile_tag_is_the_category_and_firms_come_sorted_by_map_id() -> None:
    both = {"office": "lawyer", "name": "X", "website": "x.ua"}
    found = firms(
        [obj(20, both), obj(3, both, "way"), obj(100, both)], ["office=lawyer"], fallback_city=None
    )
    assert [firm.source_id for firm in found] == ["node/100", "node/20", "way/3"]
    assert {firm.category for firm in found} == {"office=lawyer"}


def test_long_values_are_cut_to_the_candidate_limits() -> None:
    [firm] = firms(
        [obj(1, {"office": "lawyer", "name": "Ю" * 500, "website": "w" * 900, "phone": "1" * 99})],
        TAGS,
        fallback_city="К" * 300,
    )
    assert (len(firm.name), len(firm.website or ""), len(firm.phone or "")) == (200, 500, 60)
    assert len(firm.city or "") == 100


def test_a_profile_tag_must_be_key_equals_value() -> None:
    with pytest.raises(ValueError, match="key=value"):
        firms([], ["office"], fallback_city=None)
