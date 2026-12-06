"""The OpenStreetMap map file on disk, and how the firms of an area are read from it.

MapFile keeps a copy of an extract such as Geofabrik's ukraine-latest.osm.pbf. It downloads the
file when there is no copy or the copy is older than the allowed age, checks the download against
the .md5 file published beside it, and keeps the old copy when a refresh fails.

scan_area() reads the file in five passes with pyosmium. The filters run in C++, so Python only
sees what it asked for: the area's relation, its outline ways and their nodes, and the objects
that carry one of the profile's tags. Memory stays small even for a whole country.

FirmFinder joins the two for the API and the CLI: one search at a time, in a worker thread, and
each scan is saved, so the next search on the same copy of the map is instant.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
import osmium
from osmium.filter import IdFilter, TagFilter

from lead_radar.contracts import FirmsResponse, MapInfo, Profile, describe_error
from lead_radar.osm import (
    OUTLINE_ROLES,
    AreaError,
    MapObject,
    ObjectKind,
    Point,
    build_area,
    center,
    contains,
    firms,
)

log = logging.getLogger(__name__)

MAX_MAP_BYTES: Final = 4 * 1024**3
_CHUNK_BYTES: Final = 1024 * 1024
_MD5: Final = re.compile(r"^([0-9a-f]{32})\b")
# A download left behind by a process that was stopped; younger ones may be another process's.
_LEFTOVER_AGE: Final = timedelta(days=1)
# Threads that unpack the file's blocks. pyosmium's default is every core but two; a few are
# enough for a country, and fewer keep the scan's memory the same on any machine.
_READ_THREADS: Final = 4


class MapError(Exception):
    """There is no usable map file: none could be downloaded, or the file cannot be read."""


@dataclass(frozen=True, slots=True)
class MapCopy:
    path: Path
    url: str
    downloaded_at: datetime
    data_time: datetime | None
    # Changes whenever the file is replaced; scans made from this copy carry it in their name.
    stamp: str


class MapFile:
    """A local copy of the map file at `url`, refreshed when it is older than `max_age`."""

    def __init__(
        self,
        http: httpx.Client,
        *,
        url: str,
        directory: Path,
        max_age: timedelta,
        clock: Callable[[], datetime],
        max_bytes: int = MAX_MAP_BYTES,
    ) -> None:
        self._http = http
        self._url = url
        self.path = directory / url.rstrip("/").rsplit("/", 1)[-1]
        self._max_age = max_age
        self._clock = clock
        self._max_bytes = max_bytes

    def current(self) -> MapCopy | None:
        """The copy on disk, or None when there is none yet."""
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return None
        return MapCopy(
            path=self.path,
            url=self._url,
            downloaded_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            data_time=read_data_time(self.path),
            stamp=f"{stat.st_size:x}-{stat.st_mtime_ns:x}",
        )

    def ensure_fresh(self) -> MapCopy:
        """A copy no older than the allowed age; an older copy only when a refresh fails."""
        try:
            copy = self.current()
        except MapError as error:
            log.warning("%s; downloading it again", error)
            copy = None
        if copy is not None and self._clock() - copy.downloaded_at < self._max_age:
            return copy
        try:
            self.download()
        except MapError as error:
            if copy is None:
                raise
            log.warning(
                "map refresh failed, keeping the copy downloaded %s: %s",
                copy.downloaded_at.isoformat(), error,
            )  # fmt: skip
            return copy
        fresh = self.current()
        if fresh is None:  # pragma: no cover - download() has just put it there
            raise MapError(f"{self.path} is missing right after its download")
        return fresh

    def download(self) -> None:
        """Download the file, check it, and only then replace the copy on disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._remove_leftovers()
        published = self._published_md5()
        # The name keeps the .osm.pbf ending: pyosmium tells the format by it.
        part = self.path.with_name(f".download-{uuid.uuid4().hex[:8]}-{self.path.name}")
        try:
            digest = self._fetch(part)
            # Geofabrik replaces the file once a day; one that changed during the download
            # matches the sum published after it.
            if digest not in {published, self._published_md5()}:
                raise MapError(f"{self._url}: the download does not match its .md5 file")
            read_data_time(part)  # a file pyosmium cannot read never replaces a good copy
            part.replace(self.path)
        finally:
            part.unlink(missing_ok=True)
        log.info("map downloaded url=%s bytes=%d", self._url, self.path.stat().st_size)

    def _fetch(self, target: Path) -> str:
        digest = hashlib.md5(usedforsecurity=False)
        size = 0
        log.info("downloading the map file %s", self._url)
        try:
            with self._http.stream("GET", self._url) as response:
                if response.status_code != httpx.codes.OK:
                    raise MapError(f"{self._url}: HTTP {response.status_code}")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > self._max_bytes:
                    raise MapError(f"{self._url}: {declared} bytes, over {self._max_bytes}")
                with target.open("wb") as out:
                    for chunk in response.iter_bytes(_CHUNK_BYTES):
                        size += len(chunk)
                        if size > self._max_bytes:
                            raise MapError(f"{self._url}: more than {self._max_bytes} bytes")
                        digest.update(chunk)
                        out.write(chunk)
        except httpx.HTTPError as error:
            raise MapError(f"{self._url}: {describe_error(error)}") from error
        return digest.hexdigest()

    def _published_md5(self) -> str:
        url = f"{self._url}.md5"
        try:
            response = self._http.get(url)
        except httpx.HTTPError as error:
            raise MapError(f"{url}: {describe_error(error)}") from error
        if response.status_code != httpx.codes.OK:
            raise MapError(f"{url}: HTTP {response.status_code}; the map file needs a .md5 file")
        match = _MD5.match(response.text.strip().lower())
        if match is None:
            raise MapError(f"{url}: not an md5 sum")
        return match.group(1)

    def _remove_leftovers(self) -> None:
        for leftover in self.path.parent.glob(f".download-*-{self.path.name}"):
            modified = datetime.fromtimestamp(leftover.stat().st_mtime, tz=UTC)
            if self._clock() - modified > _LEFTOVER_AGE:
                leftover.unlink(missing_ok=True)


def read_data_time(path: Path) -> datetime | None:
    """When the map data was current, from the file's header; None when the header says not."""
    try:
        with osmium.io.Reader(str(path), osmium.osm.NOTHING) as reader:
            value = reader.header().get("osmosis_replication_timestamp", "")
    except (RuntimeError, ValueError) as error:
        raise MapError(f"{path.name} is not a readable OSM file: {error}") from error
    return parse_data_time(value)


def parse_data_time(value: str) -> datetime | None:
    """The header's time, such as 2026-12-05T21:20:00Z. It is only shown to people, so a value
    that cannot be read counts as none rather than as a broken file."""
    try:
        stamp = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    return stamp if stamp is None or stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


# --- reading the file ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AreaScan:
    """What one scan found: the area's name and the tagged objects inside it."""

    relation_id: int
    area_name: str | None
    objects: tuple[MapObject, ...]


_Tagged = tuple[dict[str, str], list[int]]  # tags, and node ids (a way) or way ids (a relation)
_Keep = TagFilter | IdFilter


def scan_area(path: Path, relation_id: int, tags: Sequence[str]) -> AreaScan:
    """The objects inside the area of `relation_id` that carry one of `tags` ("key=value").

    Passes: relations (the area, firms mapped as relations), ways with the tags, the outline's
    and those relations' ways by id, nodes with the tags, and the needed node locations by id.
    """
    pairs = [_pair(tag) for tag in tags]
    file = _MapReader(path)
    area_name, outline_ways, relation_firms = _read_relations(file, relation_id, pairs)
    way_firms = {
        way.id: (dict(way.tags), [node.ref for node in way.nodes])
        for way in file.ways(TagFilter(*pairs))
    }
    wanted_ways = set(outline_ways) | {ref for _, refs in relation_firms.values() for ref in refs}
    member_ways = {way.id: [node.ref for node in way.nodes] for way in file.ways(_ids(wanted_ways))}
    missing = [ref for ref in outline_ways if ref not in member_ways]
    if missing:
        raise AreaError(
            f"relation {relation_id}: {len(missing)} of {len(outline_ways)} outline ways are not "
            f"in {path.name}; is the area wholly inside the map file's region?"
        )
    node_firms = [
        MapObject("node", node.id, dict(node.tags), (node.location.lon, node.location.lat))
        for node in file.nodes(TagFilter(*pairs))
        if node.location.valid()
    ]
    wanted_nodes = {ref for _, refs in way_firms.values() for ref in refs}
    wanted_nodes |= {ref for refs in member_ways.values() for ref in refs}
    locations: dict[int, Point] = {
        node.id: (node.location.lon, node.location.lat)
        for node in file.nodes(_ids(wanted_nodes))
        if node.location.valid()
    }
    area = build_area(relation_id, area_name, [member_ways[ref] for ref in outline_ways], locations)
    objects = [
        *node_firms,
        *_placed("way", way_firms, locations),
        *_placed(
            "relation",
            {
                object_id: (tags, [node for way in ways for node in member_ways.get(way, ())])
                for object_id, (tags, ways) in relation_firms.items()
            },
            locations,
        ),
    ]
    inside = tuple(obj for obj in objects if contains(area, obj.center))
    log.info(
        "map scanned file=%s relation=%d area=%s tagged=%d inside=%d",
        path.name, relation_id, area_name, len(objects), len(inside),
    )  # fmt: skip
    return AreaScan(relation_id, area_name, inside)


def _read_relations(
    file: _MapReader, relation_id: int, pairs: Sequence[tuple[str, str]]
) -> tuple[str | None, list[int], dict[int, _Tagged]]:
    """The area's name and outline way ids, and the relations that are firms with their ways."""
    area: tuple[str | None, list[int]] | None = None
    relation_firms: dict[int, _Tagged] = {}
    for relation in file.relations():
        if relation.id == relation_id:
            ways = [m.ref for m in relation.members if m.type == "w" and m.role in OUTLINE_ROLES]
            area = (relation.tags.get("name"), ways)
        elif any(relation.tags.get(key) == value for key, value in pairs):
            ways = [m.ref for m in relation.members if m.type == "w"]
            relation_firms[relation.id] = (dict(relation.tags), ways)
    if area is None:
        raise AreaError(
            f"relation {relation_id} is not in {file.path.name}; is the area inside the map "
            "file's region? Its id is the number in openstreetmap.org/relation/<id>"
        )
    return area[0], area[1], relation_firms


class _MapReader:
    """Passes over one map file, each reading one kind of object, sharing one thread pool."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._pool = osmium.io.ThreadPool(num_threads=_READ_THREADS)

    def relations(self) -> Iterator[osmium.osm.Relation]:
        for obj in self._read(osmium.osm.RELATION, None):
            if isinstance(obj, osmium.osm.Relation):
                yield obj

    def ways(self, keep: _Keep | None) -> Iterator[osmium.osm.Way]:
        if keep is None:
            return
        for obj in self._read(osmium.osm.WAY, keep):
            if isinstance(obj, osmium.osm.Way):
                yield obj

    def nodes(self, keep: _Keep | None) -> Iterator[osmium.osm.Node]:
        if keep is None:
            return
        for obj in self._read(osmium.osm.NODE, keep):
            if isinstance(obj, osmium.osm.Node):
                yield obj

    def _read(self, kind: osmium.osm.osm_entity_bits, keep: _Keep | None) -> osmium.FileProcessor:
        reader = osmium.FileProcessor(str(self.path), kind, thread_pool=self._pool)
        return reader if keep is None else reader.with_filter(keep)


def _ids(ids: set[int]) -> IdFilter | None:
    """A filter for these ids; None for no ids, so that pass is skipped instead of run empty."""
    return IdFilter(ids) if ids else None


def _placed(
    kind: ObjectKind, tagged: Mapping[int, _Tagged], locations: Mapping[int, Point]
) -> Iterator[MapObject]:
    """Map objects for ways or relations, each at the center of its located nodes."""
    for object_id, (tags, node_ids) in tagged.items():
        point = center(locations[ref] for ref in node_ids if ref in locations)
        if point is None:
            log.info("map object %s/%d has no located nodes in the file; left out", kind, object_id)
            continue
        yield MapObject(kind, object_id, tags, point)


def _pair(tag: str) -> tuple[str, str]:
    key, _, value = tag.partition("=")
    return key, value


# --- searches for the API and the CLI ------------------------------------------------------


class FirmFinder:
    """The firms of a profile in an area. One search at a time, run in a worker thread; each
    scan is saved in `scans_dir`, so a search on the same copy of the map is instant."""

    def __init__(self, map_file: MapFile, scans_dir: Path) -> None:
        self._map = map_file
        self._scans_dir = scans_dir
        self._lock = asyncio.Lock()

    @property
    def map_file(self) -> MapFile:
        return self._map

    async def find(self, profile: Profile, relation_id: int, label: str | None) -> FirmsResponse:
        tags = [osm.tag for osm in profile.osm]
        async with self._lock:
            copy, scan = await asyncio.to_thread(self._scan, relation_id, tags)
        candidates = firms(scan.objects, tags, fallback_city=label or scan.area_name)
        log.info(
            "firms found profile=%s relation=%d firms=%d",
            profile.name,
            relation_id,
            len(candidates),
        )
        return FirmsResponse(
            profile=profile.name,
            area_relation_id=relation_id,
            area_name=scan.area_name,
            map=MapInfo(url=copy.url, downloaded_at=copy.downloaded_at, data_time=copy.data_time),
            candidates=candidates,
        )

    def _scan(self, relation_id: int, tags: Sequence[str]) -> tuple[MapCopy, AreaScan]:
        copy = self._map.ensure_fresh()
        tags_key = hashlib.sha256("\n".join(sorted(tags)).encode()).hexdigest()[:12]
        saved = self._scans_dir / f"{copy.stamp}-{relation_id}-{tags_key}.json"
        scan = _load_scan(saved)
        if scan is None:
            try:
                scan = scan_area(copy.path, relation_id, tags)
            except RuntimeError as error:  # pyosmium's error for a damaged file
                raise MapError(f"{copy.path.name} cannot be read: {error}") from error
            _save_scan(saved, scan)
            for older in self._scans_dir.glob("*.json"):
                if not older.name.startswith(f"{copy.stamp}-"):
                    older.unlink(missing_ok=True)
        return copy, scan


def _save_scan(path: Path, scan: AreaScan) -> None:
    data = {
        "relation_id": scan.relation_id,
        "area_name": scan.area_name,
        "objects": [
            {"kind": o.kind, "id": o.id, "tags": dict(o.tags), "center": list(o.center)}
            for o in scan.objects
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def _load_scan(path: Path) -> AreaScan | None:
    """A saved scan, or None when there is none or it cannot be read; the scan is then redone."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        objects = tuple(
            MapObject(
                _kind(item["kind"]),
                int(item["id"]),
                {str(k): str(v) for k, v in item["tags"].items()},
                (float(item["center"][0]), float(item["center"][1])),
            )
            for item in data["objects"]
        )
        name = data["area_name"]
        return AreaScan(int(data["relation_id"]), None if name is None else str(name), objects)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        log.warning("saved scan %s cannot be read, scanning again: %s", path.name, error)
        return None


def _kind(value: object) -> ObjectKind:
    if value == "node":
        return "node"
    if value == "way":
        return "way"
    if value == "relation":
        return "relation"
    raise ValueError(f"not a map object kind: {value!r}")
