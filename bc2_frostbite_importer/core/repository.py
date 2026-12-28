# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Callable

from .cache import CATALOG_NAME, remove_leftovers, source_cache_directory
from .catalog import AssetCatalog, delete_catalog
from .errors import (
    BC2Error,
    CorruptDataError,
    ExtractionError,
    UnsupportedSourceError,
)
from .fbrb import (
    FbrbEntry,
    GzipPayloadReader,
    copy_entry,
    extension_for,
    find_entry,
    read_entry_bytes,
    read_fbrb,
)
from .installed import find_installed_root, folder_fingerprint
from .io import (
    cache_output,
    copy_exact,
    is_cached,
    read_exact,
    safe_cache_name,
    source_fingerprint,
)
from .shaderdb import ShaderDatabase, parse_shader_database
from .source import PC_SOURCE_KINDS, DiscSource, detect_source


# Shader databases of PC maps in the snow name at least 142 materials after
# snow, and those of all other maps at most five.
_SNOW_MAP_MATERIALS = 50

ProgressCallback = Callable[[int, int, str], None]
CancelCallback = Callable[[], bool]


def source_identity(image_path: str | os.PathLike[str]) -> tuple[str, str]:
    """Return the full path of a source and the fingerprint of its content."""
    path = Path(image_path).resolve()
    if path.is_dir():
        root = find_installed_root(path)
        return str(root), folder_fingerprint(root)
    return str(path), source_fingerprint(path)


class AssetRepository:
    def __init__(
        self,
        image_path: str,
        cache_root: str | os.PathLike[str],
        *,
        source_progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
        rebuild_catalog: bool = False,
    ):
        self.image_path, self.fingerprint = source_identity(image_path)
        self.cache_root = Path(cache_root).resolve()
        if Path(self.image_path).is_dir() and self.cache_root.is_relative_to(
            self.image_path
        ):
            raise UnsupportedSourceError(
                "The asset cache is inside the game folder. Choose a "
                f"cache directory outside {self.image_path}"
            )
        self.source_cache = source_cache_directory(
            self.cache_root, self.fingerprint
        )
        self.source_cache.mkdir(parents=True, exist_ok=True)
        remove_leftovers(self.source_cache)
        self.source: DiscSource = detect_source(
            self.image_path,
            self.source_cache,
            progress=source_progress,
            cancelled=cancelled,
        )
        catalog_path = self.source_cache / CATALOG_NAME
        if rebuild_catalog:
            delete_catalog(catalog_path)
        self.catalog = AssetCatalog(catalog_path)
        self._archive_info_cache = {}
        self._payload_path_cache = {}
        self._inflated_bytes: dict[int, int] = {}
        self._shader_database_cache: dict[
            tuple[
                int,
                tuple[str, ...] | None,
                tuple[str, ...],
            ],
            ShaderDatabase,
        ] = {}

    @property
    def kind(self) -> str:
        return self.source.kind

    @property
    def indexes_archives_during_scan(self) -> bool:
        return self.source.index_archives_during_scan

    def close(self):
        self.catalog.close()

    def needs_scan(self) -> bool:
        return (
            self.catalog.meta("source_fingerprint") != self.fingerprint
            or self.catalog.meta("source_kind") != self.kind
        )

    def scan(
        self,
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
    ):
        archives = self.source.list_archives()
        self._archive_info_cache.clear()
        self._payload_path_cache.clear()
        self._inflated_bytes.clear()
        self._shader_database_cache.clear()
        self.catalog.replace_archives(
            self.image_path, self.kind, self.fingerprint, archives
        )
        if not self.indexes_archives_during_scan:
            if progress:
                progress(len(archives), len(archives), "PC archive catalog ready")
            return []
        return self.index_all_archives(progress, cancelled)

    def index_archive(self, archive_id: int) -> int:
        archive = self.catalog.archive(archive_id)
        if not archive:
            raise ExtractionError(f"Unknown archive id: {archive_id}")
        if archive["indexed"]:
            return int(archive["asset_count"])
        locator = json.loads(archive["locator"])
        with self.source.open_archive(locator) as stream:
            info = read_fbrb(stream)
        self._archive_info_cache[archive_id] = info
        self._shader_database_cache.clear()
        self.catalog.add_archive_assets(
            archive_id,
            info.entries,
            info.payload_offset,
            info.payload_compressed,
            info.payload_size,
        )
        return sum(not entry.deleted for entry in info.entries)

    def shader_database_candidates(
        self,
        material_keys: tuple[str, ...],
        preferred_archives: tuple[str, ...] = (),
        mesh_path: str | None = None,
        shader_partitions: tuple[str, ...] = (),
    ):
        """Yield shader databases, the most likely source of a mesh first.

        PC maps in the snow come last. They have snowy versions of materials
        that other maps share, for example white tank tracks.
        """
        source_kind = getattr(
            getattr(self, "source", None),
            "kind",
            None,
        )
        databases = (
            self.catalog.shader_database_assets(include_dx9=True)
            if source_kind == "XBOX360_STFS"
            else self.catalog.shader_database_assets()
        )
        by_archive: dict[str, list[object]] = {}
        by_id = {}
        for asset in databases:
            by_id[int(asset["id"])] = asset
            by_archive.setdefault(
                str(asset["archive_path"]).casefold(),
                [],
            ).append(asset)

        ordered = []
        seen = set()
        sources = self.catalog.shader_database_sources(
            material_keys,
            shader_partitions,
        )
        matching_ids = {int(source["id"]) for source in sources}

        def add(asset):
            asset_id = int(asset["id"])
            if (
                asset_id not in seen
                and (
                    not bool(asset["shader_scanned"])
                    or asset_id in matching_ids
                )
            ):
                seen.add(asset_id)
                ordered.append(asset)

        for archive_path in preferred_archives:
            for asset in by_archive.get(archive_path.casefold(), ()):
                add(asset)
        if mesh_path:
            for mesh_asset in self.catalog.assets_by_path(mesh_path):
                for asset in by_archive.get(
                    str(mesh_asset["archive_path"]).casefold(),
                    (),
                ):
                    add(asset)
        for source in sources:
            asset = by_id.get(int(source["id"]))
            if asset is not None:
                add(asset)
        for asset in databases:
            add(asset)
        if source_kind not in PC_SOURCE_KINDS or (
            mesh_path and self._only_on_snow_maps(mesh_path, databases)
        ):
            yield from ordered
            return
        # Whether an unread database belongs to a snow map is only known once
        # it is read, so this waits until the caller asks for it.
        on_snow_maps = []
        for asset in ordered:
            if self._is_from_snow_map(int(asset["id"])):
                on_snow_maps.append(asset)
            else:
                yield asset
        yield from on_snow_maps

    def _is_from_snow_map(self, database_id: int) -> bool:
        if not self.catalog.shader_database_recorded(database_id):
            self.read_shader_database(database_id, material_keys=())
        return (
            self.catalog.count_shader_materials(database_id, "snow")
            >= _SNOW_MAP_MATERIALS
        )

    def _only_on_snow_maps(self, mesh_path: str, databases) -> bool:
        """Whether every copy of a mesh is in the folder of a snow map."""

        def folder(archive_path):
            return str(archive_path).casefold().rpartition("/")[0]

        by_folder: dict[str, list[int]] = {}
        for asset in databases:
            by_folder.setdefault(folder(asset["archive_path"]), []).append(
                int(asset["id"])
            )
        # Archives that several maps share have no shader database.
        maps = [
            by_folder.get(name, ())
            for name in {
                folder(asset["archive_path"])
                for asset in self.catalog.assets_by_path(mesh_path)
            }
        ]
        return (
            bool(maps)
            and all(maps)
            and all(
                self._is_from_snow_map(database_id)
                for map_databases in maps
                for database_id in map_databases
            )
        )

    def read_shader_database(
        self,
        asset_id: int,
        *,
        material_keys: Iterable[str] | None = None,
        shader_partitions: Iterable[str] = (),
    ) -> tuple[object, ShaderDatabase]:
        normalized_keys = (
            None
            if material_keys is None
            else tuple(
                sorted(
                    {
                        key.replace("\\", "/").strip("/").casefold()
                        for key in material_keys
                    }
                )
            )
        )
        normalized_partitions = tuple(
            sorted(
                {
                    partition.replace("\\", "/").strip("/").casefold()
                    for partition in shader_partitions
                    if partition.strip("/\\")
                }
            )
        )
        cache_key = (
            asset_id,
            normalized_keys,
            normalized_partitions,
        )
        cached = self._shader_database_cache.get(cache_key)
        if cached is not None:
            asset = self.catalog.asset(asset_id)
            if asset is None:
                raise ExtractionError(f"Unknown shader database id: {asset_id}")
            return asset, cached
        asset, raw = self.read_asset(asset_id, max_size=1 << 30)
        database = parse_shader_database(
            raw,
            material_keys=normalized_keys,
            shader_partitions=normalized_partitions,
            platform=str(asset["platform"]),
            asset_type=str(asset["asset_type"]),
        )
        if not self.catalog.shader_database_recorded(asset_id):
            self.catalog.record_shader_database(
                asset_id,
                database.material_keys,
            )
        self._shader_database_cache[cache_key] = database
        return asset, database

    def index_all_archives(
        self,
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
    ) -> list[tuple[str, str]]:
        archives = self.catalog.unindexed_archives()
        total = len(archives)
        failures: list[tuple[str, str]] = []
        for position, archive in enumerate(archives, 1):
            if cancelled and cancelled():
                break
            try:
                self.index_archive(int(archive["id"]))
            except (BC2Error, OSError) as exc:
                message = str(exc)
                self.catalog.set_archive_error(int(archive["id"]), message)
                failures.append((str(archive["path"]), message))
            if progress:
                progress(position, total, str(archive["path"]))
        return failures

    def index_archive_paths(
        self,
        paths: tuple[str, ...],
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
    ) -> list[tuple[str, str]]:
        failures: list[tuple[str, str]] = []
        total = len(paths)
        for position, path in enumerate(paths, 1):
            if cancelled and cancelled():
                break
            archive = self.catalog.archive_by_path(path)
            try:
                self.index_archive_path(path)
            except (BC2Error, OSError) as exc:
                message = str(exc)
                if archive is not None:
                    self.catalog.set_archive_error(int(archive["id"]), message)
                failures.append((path, message))
            if progress:
                progress(position, total, path)
        return failures

    def _archive_info(self, archive_id: int, stream):
        info = self._archive_info_cache.get(archive_id)
        if info is None:
            info = read_fbrb(stream)
            self._archive_info_cache[archive_id] = info
        return info

    def index_archive_path(self, path: str) -> int:
        archive = self.catalog.archive_by_path(path)
        if not archive:
            raise ExtractionError(f"Frostbite archive is not on this disc: {path}")
        return self.index_archive(int(archive["id"]))

    def _cached_payload_path(
        self,
        archive_id: int,
        archive_path: str,
        info,
    ):
        cached = self._payload_path_cache.get(archive_id)
        if (
            cached is not None
            and cached.exists()
            and cached.stat().st_size == info.payload_size
        ):
            return cached
        destination = (
            self.source_cache
            / "payloads"
            / safe_cache_name(archive_path, ".payload")
        )
        if is_cached(destination, info.payload_size):
            self._payload_path_cache[archive_id] = destination
            return destination
        return None

    def _materialize_payload(
        self,
        archive_id: int,
        archive_path: str,
        info,
        stream,
    ) -> Path:
        cached = self._cached_payload_path(
            archive_id,
            archive_path,
            info,
        )
        if cached is not None:
            return cached
        destination = (
            self.source_cache
            / "payloads"
            / safe_cache_name(archive_path, ".payload")
        )
        stream.seek(info.payload_offset)
        payload = GzipPayloadReader(stream)
        try:
            with cache_output(destination) as target:
                copy_exact(payload, target, info.payload_size)
                payload.verify_end()
        except CorruptDataError as exc:
            raise CorruptDataError(f"{archive_path}: {exc}") from exc
        self._payload_path_cache[archive_id] = destination
        return destination

    def materialize_archive_payload(self, path: str) -> Path | None:
        archive = self.catalog.archive_by_path(path)
        if not archive:
            raise ExtractionError(f"Frostbite archive is not on this disc: {path}")
        if not archive["indexed"]:
            self.index_archive(int(archive["id"]))
            archive = self.catalog.archive(int(archive["id"]))
        locator = json.loads(archive["locator"])
        with self.source.open_archive(locator) as stream:
            info = self._archive_info(int(archive["id"]), stream)
            if not info.payload_compressed:
                return None
            return self._materialize_payload(
                int(archive["id"]),
                str(archive["path"]),
                info,
                stream,
            )

    def _payload_for_entry(
        self,
        archive_id: int,
        archive_path: str,
        stream,
        info,
        entry: FbrbEntry,
    ) -> Path | None:
        """Return the unpacked payload to read from, or None to stream.

        A gzip stream can only be read from its start, so each asset costs
        everything stored before it. An archive is unpacked once its reads
        would have cost as much as unpacking it. That never costs more than
        twice the best choice, and keeps archives with a single small read out
        of the cache.
        """
        if not info.payload_compressed:
            return None
        cached = self._cached_payload_path(archive_id, archive_path, info)
        if cached is not None:
            return cached
        inflated = (
            self._inflated_bytes.get(archive_id, 0) + entry.offset + entry.size
        )
        self._inflated_bytes[archive_id] = inflated
        if inflated < info.payload_size:
            return None
        try:
            return self._materialize_payload(
                archive_id,
                archive_path,
                info,
                stream,
            )
        except (CorruptDataError, OSError):
            # A full disk or damage elsewhere in the archive does not affect
            # this asset, so stream it. Wait as long again before a retry.
            self._inflated_bytes[archive_id] = 0
            return None

    def _read_entry(
        self,
        archive_id: int,
        archive_path: str,
        stream,
        info,
        entry: FbrbEntry,
        max_size: int | None,
    ) -> bytes:
        if max_size is not None and entry.size > max_size:
            raise CorruptDataError(
                "Asset is too large to load in memory "
                f"({entry.size:,} > {max_size:,})"
            )
        payload_path = self._payload_for_entry(
            archive_id,
            archive_path,
            stream,
            info,
            entry,
        )
        if payload_path is None:
            return read_entry_bytes(
                stream,
                info,
                entry,
                max_size=max_size,
            )
        with open(payload_path, "rb") as payload:
            payload.seek(entry.offset)
            return read_exact(payload, entry.size, entry.path)

    def _asset_and_entry(self, asset_id: int, resolve_mesh: bool = False):
        if resolve_mesh:
            resolved = self.catalog.resolve_mesh_data(asset_id)
            if resolved is not None:
                asset_id = resolved
        asset = self.catalog.asset(asset_id)
        if not asset:
            raise ExtractionError(f"Unknown asset id: {asset_id}")
        return asset_id, asset

    def read_asset(
        self,
        asset_id: int,
        max_size: int | None = None,
        resolve_mesh: bool = False,
    ) -> tuple[object, bytes]:
        _, asset = self._asset_and_entry(asset_id, resolve_mesh=resolve_mesh)
        locator = json.loads(asset["locator"])
        with self.source.open_archive(locator) as stream:
            info = self._archive_info(int(asset["archive_id"]), stream)
            entry = find_entry(
                info,
                asset["path"],
                int(asset["payload_offset"]),
                int(asset["size"]),
            )
            data = self._read_entry(
                int(asset["archive_id"]),
                str(asset["archive_path"]),
                stream,
                info,
                entry,
                max_size,
            )
        return asset, data

    def read_asset_path(
        self,
        path: str,
        max_size: int | None = None,
        preferred_archives: tuple[str, ...] = (),
    ) -> tuple[object, bytes]:
        asset = self.catalog.find_asset(path, preferred_archives)
        if asset is None:
            raise ExtractionError(f"Indexed asset was not found: {path}")
        return self.read_asset(int(asset["id"]), max_size=max_size)

    def extract_asset(
        self,
        asset_id: int,
        destination: str | os.PathLike[str] | None = None,
        resolve_mesh: bool = False,
    ) -> tuple[object, Path]:
        """Write an asset's stored bytes to a file.

        The cache name covers the archive and the payload position, because
        different archives can hold different data under one asset path. An
        explicit ``destination`` is always written.
        """
        _, asset = self._asset_and_entry(asset_id, resolve_mesh=resolve_mesh)
        if destination is None:
            suffix = extension_for(asset["asset_type"], asset["path"])
            identity = "|".join(
                (
                    str(asset["path"]),
                    str(asset["archive_path"]),
                    str(asset["payload_offset"]),
                )
            )
            destination_path = (
                self.source_cache / "assets" / safe_cache_name(identity, suffix)
            )
            if is_cached(destination_path, int(asset["size"])):
                return asset, destination_path
        else:
            destination_path = Path(destination)
        locator = json.loads(asset["locator"])
        with self.source.open_archive(locator) as stream:
            info = self._archive_info(int(asset["archive_id"]), stream)
            entry = find_entry(
                info,
                asset["path"],
                int(asset["payload_offset"]),
                int(asset["size"]),
            )
            payload_path = self._payload_for_entry(
                int(asset["archive_id"]),
                str(asset["archive_path"]),
                stream,
                info,
                entry,
            )
            with cache_output(
                destination_path, cached=destination is None
            ) as target:
                if payload_path is not None:
                    with open(payload_path, "rb") as payload:
                        payload.seek(entry.offset)
                        copy_exact(payload, target, entry.size)
                else:
                    copy_entry(stream, info, entry, target)
        return asset, destination_path
