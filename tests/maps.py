"""Small OpenStreetMap files for the tests, written with pyosmium.

Тестоград (relation 421866) is the square 30..31 E, 50..51 N, drawn by three ways (one of them
the other way round) with a hole 30.4..30.6 by 50.4..50.6. It has firms inside, in the hole,
outside, without a website, and as a node, a way and a relation. Relation 422000 lacks one of
its outline ways; relation 422001 has an outline that does not close.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

import osmium
from osmium.osm.mutable import Node, Relation, Way

AREA_ID: Final = 421866
DATA_TIME: Final = "2026-12-05T21:20:00Z"

# The firms that lie inside the area, carry a profile tag, a name and a website, by map id.
INSIDE: Final = ("node/1001", "node/1002", "relation/3001", "way/2001")

_NODES: Final[dict[int, tuple[float, float]]] = {
    # outline corners, the hole's corners and the admin centre
    1: (30.0, 50.0), 2: (31.0, 50.0), 3: (31.0, 51.0), 4: (30.0, 51.0),
    5: (30.4, 50.4), 6: (30.6, 50.4), 7: (30.6, 50.6), 8: (30.4, 50.6),
    9: (30.5, 50.45),
    # a building with a firm (way 2001), and the outline of a firm mapped as a relation
    11: (30.8, 50.8), 12: (30.82, 50.8), 13: (30.82, 50.82), 14: (30.8, 50.82),
    21: (30.1, 50.8), 22: (30.2, 50.8), 23: (30.2, 50.9),
}  # fmt: skip

_FIRM_NODES: Final[dict[int, tuple[tuple[float, float], dict[str, str]]]] = {
    1001: (
        (30.2, 50.2),
        {
            "office": "accountant",
            "name": "Аудит Плюс",
            "website": "auditplus.com.ua; https://old.example",
            "phone": "+380441234567",
            "addr:street": "Хрещатик",
            "addr:housenumber": "10",
        },
    ),
    1002: (
        (30.3, 50.7),
        {
            "office": "lawyer",
            "name:uk": "ЮК Лекс",
            "contact:website": "https://lex.ua",
            "brand": "Лекс",
            "addr:city": "Бровари",
        },
    ),
    1003: ((30.25, 50.25), {"office": "lawyer", "name": "Без сайту"}),
    1004: ((30.5, 50.5), {"office": "accountant", "name": "У дірі", "website": "hole.ua"}),
    1005: ((32.0, 50.5), {"office": "accountant", "name": "Деінде", "website": "away.ua"}),
    1006: ((30.3, 50.3), {"shop": "bakery", "name": "Пекарня", "website": "bread.ua"}),
}


def write_map(path: Path, *, data_time: str | None = DATA_TIME) -> Path:
    """Write the test map to `path` (an .osm.pbf name) and return it."""
    header = osmium.io.Header()
    if data_time is not None:
        header.set("osmosis_replication_timestamp", data_time)
    with osmium.SimpleWriter(str(path), header=header, overwrite=True) as writer:
        for node_id, location in sorted(_NODES.items()):
            writer.add_node(Node(id=node_id, location=location, version=1))
        for node_id, (location, tags) in sorted(_FIRM_NODES.items()):
            writer.add_node(Node(id=node_id, location=location, tags=tags, version=1))
        for way_id, refs, tags in _ways():
            writer.add_way(Way(id=way_id, nodes=refs, tags=tags, version=1))
        for relation_id, members, tags in _relations():
            writer.add_relation(Relation(id=relation_id, members=members, tags=tags, version=1))
    return path


def _ways() -> list[tuple[int, list[int], Mapping[str, str]]]:
    firm = {"office": "insurance", "name": "Страхова Груп", "website": "https://insure.ua"}
    nowhere = {"office": "accountant", "name": "Без вузлів", "website": "nodes.ua"}
    return [
        (101, [1, 2, 3], {}),
        (102, [4, 3], {}),  # drawn the other way round
        (103, [4, 1], {}),
        (104, [5, 6, 7, 8, 5], {}),  # the hole
        (106, [1, 2], {}),  # an outline that stops halfway
        (2001, [11, 12, 13, 14, 11], {"building": "office", **firm}),
        (2002, [21, 22, 23, 21], {}),
        (2003, [99998, 99999], nowhere),  # its nodes are not in the file
    ]


def _relations() -> list[tuple[int, list[tuple[str, int, str]], Mapping[str, str]]]:
    boundary = {"type": "boundary", "boundary": "administrative"}
    return [
        (900, [("w", 104, "outer")], {"type": "boundary", "name": "Район"}),
        (
            3001,
            [("w", 2002, "outer")],
            {"type": "multipolygon", "office": "consulting", "name": "Радник", "website": "r.ua"},
        ),
        (
            AREA_ID,
            [
                ("w", 101, "outer"),
                ("w", 102, "outer"),
                ("w", 103, "outer"),
                ("w", 104, "inner"),
                ("n", 9, "admin_centre"),
                ("r", 900, "subarea"),
            ],
            {**boundary, "name": "Тестоград"},
        ),
        (422000, [("w", 101, "outer"), ("w", 105, "outer")], {**boundary, "name": "Неповне"}),
        (422001, [("w", 106, "outer")], {**boundary, "name": "Незамкнене"}),
    ]
