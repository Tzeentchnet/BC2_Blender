# SPDX-License-Identifier: GPL-3.0-or-later

"""Find and remove the files that the add-on stores in its asset cache.

A cache directory can hold anything else as well, so only names that the
add-on itself writes are listed, and links are never followed.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .catalog import delete_catalog
from .errors import ExtractionError


TEMPORARY = "TEMPORARY"
PAYLOADS = "PAYLOADS"
CABINETS = "CABINETS"
ARCHIVES = "ARCHIVES"
SOURCES = "SOURCES"
CATALOGS = "CATALOGS"
ASSETS = "ASSETS"

LEFTOVER_AGE_SECONDS = 24 * 60 * 60

CATALOG_NAME = "catalog.sqlite3"
_INSTALLER_NAME = "AUTORUN.DAT"
_SOURCE_DIRECTORY = re.compile(r"[0-9a-f]{20}")
_FILES = {
    "payloads": (PAYLOADS, re.compile(r".+\.payload")),
    "cabinets": (CABINETS, re.compile(r".+\.cab", re.IGNORECASE)),
    "archives": (ARCHIVES, re.compile(r".+-[0-9a-f]{12}\.fbrb")),
    "sources": (SOURCES, re.compile(r".+-[0-9a-f]{12}\.(iso|bin)")),
    "textures": (ASSETS, re.compile(r".+-[0-9a-f]{12}\.\w+")),
    "assets": (ASSETS, re.compile(r".+-[0-9a-f]{12}(\.\w+)?")),
}
_TEMPORARY_FILE = re.compile(r".+\.partial|bc2-zip-.+\.tmp")
_TEMPORARY_DIRECTORY = re.compile(r"bc2-cab-.+")


@dataclass(frozen=True)
class CacheItem:
    kind: str
    path: Path
    size: int
    modified: float
    is_directory: bool = False


@dataclass(frozen=True)
class CacheRemoval:
    removed_size: int = 0
    kept: tuple[Path, ...] = ()


def source_cache_directory(
    cache_root: str | os.PathLike[str], fingerprint: str
) -> Path:
    """Name the directory that holds everything cached for one source."""
    return Path(cache_root) / fingerprint[:20]


def _entries(directory: Path) -> Iterator[tuple[os.DirEntry, os.stat_result]]:
    """Read the files and folders in a directory, leaving out links."""
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not (entry.is_symlink() or entry.is_junction()):
                    yield entry, status
    except OSError:
        return


def _tree_size(directory: Path) -> int:
    return sum(
        _tree_size(Path(entry.path))
        if stat.S_ISDIR(status.st_mode)
        else status.st_size
        for entry, status in _entries(directory)
    )


def _source_items(directory: Path, *, keep_catalog: bool) -> Iterator[CacheItem]:
    catalog = []
    for entry, status in _entries(directory):
        path = Path(entry.path)
        if not stat.S_ISDIR(status.st_mode):
            if _TEMPORARY_FILE.fullmatch(entry.name):
                yield CacheItem(
                    TEMPORARY, path, status.st_size, status.st_mtime
                )
            elif entry.name == _INSTALLER_NAME:
                yield CacheItem(CABINETS, path, status.st_size, status.st_mtime)
            elif entry.name == CATALOG_NAME:
                catalog.append((path, status))
        elif _TEMPORARY_DIRECTORY.fullmatch(entry.name):
            yield CacheItem(
                TEMPORARY, path, _tree_size(path), status.st_mtime, True
            )
        elif entry.name in _FILES:
            kind, pattern = _FILES[entry.name]
            for item, item_status in _entries(path):
                if stat.S_ISDIR(item_status.st_mode):
                    continue
                if _TEMPORARY_FILE.fullmatch(item.name):
                    item_kind = TEMPORARY
                elif pattern.fullmatch(item.name):
                    item_kind = kind
                else:
                    continue
                yield CacheItem(
                    item_kind,
                    Path(item.path),
                    item_status.st_size,
                    item_status.st_mtime,
                )
    if not keep_catalog:
        for path, status in catalog:
            yield CacheItem(CATALOGS, path, status.st_size, status.st_mtime)


def cache_items(
    cache_root: str | os.PathLike[str],
    current: str | os.PathLike[str] | None = None,
) -> tuple[CacheItem, ...]:
    """List what can be removed, except for the catalog of ``current``."""
    kept = None if current is None else Path(current).name
    return tuple(
        item
        for entry, status in _entries(Path(cache_root))
        if stat.S_ISDIR(status.st_mode)
        and _SOURCE_DIRECTORY.fullmatch(entry.name)
        for item in _source_items(
            Path(entry.path), keep_catalog=entry.name == kept
        )
    )


def remove_cache_items(items: Iterable[CacheItem]) -> CacheRemoval:
    """Remove cached files. A file that is in use is kept and reported."""
    removed_size = 0
    kept = []
    for item in items:
        try:
            if item.kind == CATALOGS:
                delete_catalog(item.path)
            elif item.is_directory:
                shutil.rmtree(item.path)
            else:
                item.path.unlink(missing_ok=True)
        except (OSError, ExtractionError):
            kept.append(item.path)
        else:
            removed_size += item.size
    return CacheRemoval(removed_size, tuple(kept))


def remove_leftovers(source_cache: str | os.PathLike[str]) -> CacheRemoval:
    """Remove temporary files that an interrupted run left for one source.

    Another Blender may be writing its own, so recent ones are kept.
    """
    limit = time.time() - LEFTOVER_AGE_SECONDS
    return remove_cache_items(
        item
        for item in _source_items(Path(source_cache), keep_catalog=True)
        if item.kind == TEMPORARY and item.modified < limit
    )
