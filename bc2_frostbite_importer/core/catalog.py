# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Iterable

from .errors import CorruptDataError, ExtractionError
from .fbrb import FbrbEntry
from .records import ArchiveDescriptor


# Raise this whenever stored rows would no longer mean the same.
SCHEMA_VERSION = "2"
_TABLES = (
    "shader_material_keys",
    "shader_databases",
    "assets",
    "archives",
    "meta",
)
_SCHEMA = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE archives (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    size INTEGER NOT NULL,
    platform TEXT NOT NULL,
    locator TEXT NOT NULL,
    indexed INTEGER NOT NULL DEFAULT 0,
    payload_offset INTEGER,
    payload_compressed INTEGER,
    payload_size INTEGER,
    asset_count INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE TABLE assets (
    id INTEGER PRIMARY KEY,
    archive_id INTEGER NOT NULL REFERENCES archives(id) ON DELETE CASCADE,
    path TEXT NOT NULL COLLATE NOCASE,
    asset_type TEXT NOT NULL,
    category TEXT NOT NULL,
    payload_offset INTEGER NOT NULL,
    size INTEGER NOT NULL,
    alternate_size INTEGER NOT NULL,
    flags INTEGER NOT NULL,
    UNIQUE(archive_id, path, payload_offset)
);
CREATE INDEX assets_category_idx ON assets(category);
CREATE INDEX assets_type_idx ON assets(asset_type);
CREATE INDEX assets_path_idx ON assets(path);
CREATE TABLE shader_databases (
    asset_id INTEGER PRIMARY KEY
        REFERENCES assets(id) ON DELETE CASCADE,
    material_count INTEGER NOT NULL
);
CREATE TABLE shader_material_keys (
    asset_id INTEGER NOT NULL
        REFERENCES shader_databases(asset_id) ON DELETE CASCADE,
    material_key TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY(asset_id, material_key)
);
CREATE INDEX shader_material_keys_key_idx
    ON shader_material_keys(material_key);
"""
# Another Blender window that uses the same cache can hold the catalog while it
# stores the assets of a large archive.
_LOCK_TIMEOUT_SECONDS = 60.0
_CONTENT_GROUP_PREFIXES = {
    "CHARACTER": (
        "characters/%",
        "animations/faces/%",
        "animations/animals/%",
        "objects/soldiers/%",
        "objects/animals/%",
    ),
    "VEHICLE": ("objects/vehicles/%",),
    "WEAPON": ("objects/weapons/%",),
    "BUILDING": (
        "objects/buildings/%",
        "objects/architecture/%",
    ),
    "VEGETATION": (
        "vegetation/%",
        "objects/vegetation/%",
        "objects/undergrowth/%",
    ),
    "LEVEL": (
        "levels/%",
        "terrains/%",
        "weather/%",
        "gamemodes/%",
        "scenes/%",
    ),
    "EFFECT": (
        "fx/%",
        "effects/%",
        "decals/%",
    ),
    "UI": (
        "menu/%",
        "movies/%",
        "awards/%",
        "fonts/%",
        "localization/%",
        "objects/ui/%",
    ),
    "AUDIO": ("sound/%",),
}
_NON_PROP_OBJECT_PREFIXES = tuple(
    prefix
    for prefixes in _CONTENT_GROUP_PREFIXES.values()
    for prefix in prefixes
    if prefix.startswith("objects/")
)
_LOD_VARIANT_GLOB = "*_lod[0-9]*_data.res"


def _prefix_filter(
    column: str,
    prefixes: tuple[str, ...],
) -> tuple[str, list[object]]:
    return (
        "(" + " OR ".join(f"{column} LIKE ?" for _ in prefixes) + ")",
        list(prefixes),
    )


def _content_group_filter(
    content_group: str,
    column: str,
) -> tuple[str | None, list[object]]:
    if content_group == "ALL":
        return None, []
    if content_group == "PROP":
        excluded, parameters = _prefix_filter(
            column,
            _NON_PROP_OBJECT_PREFIXES,
        )
        return (
            f"({column} LIKE ? AND NOT {excluded})",
            ["objects/%", *parameters],
        )
    prefixes = _CONTENT_GROUP_PREFIXES.get(content_group)
    if prefixes is not None:
        return _prefix_filter(column, prefixes)
    if content_group == "OTHER":
        recognized = tuple(
            dict.fromkeys(
                (
                    "objects/%",
                    *(
                        prefix
                        for values in _CONTENT_GROUP_PREFIXES.values()
                        for prefix in values
                    ),
                )
            )
        )
        expression, parameters = _prefix_filter(column, recognized)
        return f"NOT {expression}", parameters
    raise ValueError(f"Unknown asset content group: {content_group}")


def _asset_filter(
    category: str,
    query: str,
    content_group: str,
    hide_lod_variants: bool,
) -> tuple[str, list[object]]:
    where = ["(assets.path LIKE ? OR assets.asset_type LIKE ?)"]
    parameters: list[object] = [f"%{query}%", f"%{query}%"]
    if category != "ALL":
        where.append("assets.category = ?")
        parameters.append(category)
    content_filter, content_parameters = _content_group_filter(
        content_group,
        "assets.path",
    )
    if content_filter is not None:
        where.append(content_filter)
        parameters.extend(content_parameters)
    if hide_lod_variants:
        where.append(
            "NOT ("
            "assets.asset_type = 'MeshData' "
            "AND lower(assets.path) GLOB ?"
            ")"
        )
        parameters.append(_LOD_VARIANT_GLOB)
    return " AND ".join(where), parameters


def _is_patch_archive(path) -> bool:
    """Whether an archive is a patch over the base archives it follows."""
    return str(path).casefold().startswith("package/")


def delete_catalog(database_path: str | Path):
    """Remove a catalog, for example a damaged one, with its journal files."""
    path = Path(database_path)
    for suffix in ("", "-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        except PermissionError as exc:
            raise ExtractionError(
                f"The asset catalog is in use by another program: {path}"
            ) from exc


class AssetCatalog:
    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(
            self.path, timeout=_LOCK_TIMEOUT_SECONDS
        )
        try:
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")
            self._enable_journal()
            self._prepare_schema()
        except sqlite3.OperationalError as exc:
            # The file itself is fine, but locked or not writable.
            self.connection.close()
            raise ExtractionError(
                f"The asset catalog cannot be opened ({exc}): {self.path}"
            ) from exc
        except sqlite3.DatabaseError as exc:
            self.connection.close()
            raise CorruptDataError(
                f"The asset catalog is damaged ({exc}); use Rebuild Catalog: "
                f"{self.path}"
            ) from exc

    def _enable_journal(self):
        """Let others read while one window writes.

        SQLite waits for locks by itself, but not for this one: it fails at
        once while another window opens the same new file.
        """
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                self.connection.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or time.monotonic() > deadline:
                    raise
            time.sleep(0.01)

    def _prepare_schema(self):
        """Create the tables, or replace those of another schema version.

        Every row can be read from the source again, so an old catalog is
        rebuilt by the next scan instead of being converted. When several
        Blender windows open the same cache, the first one does this and the
        others wait for it.
        """
        if self._has_schema():
            return
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self._has_schema():
                return
            for table in _TABLES:
                self.connection.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in _SCHEMA.split(";"):
                self.connection.execute(statement)
            self.connection.execute(
                "INSERT INTO meta(key, value) VALUES('schema_version', ?)",
                (SCHEMA_VERSION,),
            )

    def _has_schema(self) -> bool:
        has_meta = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
        ).fetchone()
        return bool(has_meta) and self.meta("schema_version") == SCHEMA_VERSION

    def close(self):
        self.connection.close()

    def replace_archives(
        self,
        source_path: str,
        source_kind: str,
        fingerprint: str,
        archives: Iterable[ArchiveDescriptor],
    ):
        """List the archives of a source in an empty catalog.

        This is one step, so nobody sees half a list. If another Blender
        window listed the source in the meantime, its list stays: that window
        may be importing already.
        """
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if (
                self.meta("source_fingerprint") == fingerprint
                and self.meta("source_kind") == source_kind
            ):
                return
            self.connection.execute("DELETE FROM assets")
            self.connection.execute("DELETE FROM archives")
            for archive in archives:
                self._insert_archive(archive)
            self.connection.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                (
                    ("source_path", source_path),
                    ("source_kind", source_kind),
                    ("source_fingerprint", fingerprint),
                ),
            )

    def _insert_archive(self, archive: ArchiveDescriptor) -> int:
        locator = json.dumps(archive.locator, sort_keys=True, separators=(",", ":"))
        return self.connection.execute(
            """
            INSERT INTO archives(path, size, platform, locator)
            VALUES(?, ?, ?, ?)
            """,
            (archive.path, archive.size, archive.platform, locator),
        ).lastrowid

    def meta(self, key: str) -> str | None:
        row = self.connection.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def archive(self, archive_id: int):
        return self.connection.execute(
            "SELECT * FROM archives WHERE id = ?", (archive_id,)
        ).fetchone()

    def archive_by_path(self, path: str):
        return self.connection.execute(
            "SELECT * FROM archives WHERE path = ? COLLATE NOCASE",
            (path,),
        ).fetchone()

    def archives(self, query: str = ""):
        return self.connection.execute(
            """
            SELECT * FROM archives
            WHERE path LIKE ?
            ORDER BY path COLLATE NOCASE
            """,
            (f"%{query}%",),
        ).fetchall()

    def unindexed_archives(self):
        return self.connection.execute(
            """
            SELECT * FROM archives
            WHERE indexed = 0
            ORDER BY path COLLATE NOCASE
            """
        ).fetchall()

    def archive_count(self, query: str = "") -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS count FROM archives WHERE path LIKE ?",
            (f"%{query}%",),
        ).fetchone()
        return int(row["count"])

    def archive_index_counts(self) -> tuple[int, int]:
        row = self.connection.execute(
            """
            SELECT
                SUM(CASE WHEN indexed = 1 THEN 1 ELSE 0 END) AS indexed_count,
                COUNT(*) AS total_count
            FROM archives
            """
        ).fetchone()
        return int(row["indexed_count"] or 0), int(row["total_count"])

    def add_archive_assets(
        self,
        archive_id: int,
        entries: Iterable[FbrbEntry],
        payload_offset: int,
        payload_compressed: bool,
        payload_size: int,
    ):
        """Store the content of an archive, unless it is indexed already.

        Another Blender window may use the asset numbers, so they never change.
        """
        active = [entry for entry in entries if not entry.deleted]
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.archive(archive_id)["indexed"]:
                return
            self.connection.executemany(
                """
                INSERT INTO assets(
                    archive_id, path, asset_type, category, payload_offset,
                    size, alternate_size, flags
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        archive_id,
                        entry.path,
                        entry.asset_type,
                        entry.category,
                        entry.offset,
                        entry.size,
                        entry.alternate_size,
                        entry.flags,
                    )
                    for entry in active
                ),
            )
            self.connection.execute(
                """
                UPDATE archives SET indexed=1, payload_offset=?,
                    payload_compressed=?, payload_size=?, asset_count=?, error=NULL
                WHERE id=?
                """,
                (
                    payload_offset,
                    int(payload_compressed),
                    payload_size,
                    len(active),
                    archive_id,
                ),
            )

    def set_archive_error(self, archive_id: int, message: str):
        with self.connection:
            self.connection.execute(
                "UPDATE archives SET error=? WHERE id=?", (message, archive_id)
            )

    def record_shader_database(
        self,
        asset_id: int,
        material_keys: Iterable[str],
    ):
        keys = tuple(dict.fromkeys(key.casefold() for key in material_keys))
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO shader_databases(asset_id, material_count)
                VALUES(?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    material_count=excluded.material_count
                """,
                (asset_id, len(keys)),
            )
            self.connection.execute(
                "DELETE FROM shader_material_keys WHERE asset_id = ?",
                (asset_id,),
            )
            self.connection.executemany(
                """
                INSERT INTO shader_material_keys(asset_id, material_key)
                VALUES(?, ?)
                """,
                ((asset_id, key) for key in keys),
            )

    def shader_database_assets(self, *, include_dx9: bool = False):
        type_filter = (
            "OR assets.asset_type = 'Dx9ShaderDatabase'"
            if include_dx9
            else ""
        )
        return self.connection.execute(
            f"""
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator,
                   archives.size AS archive_size,
                   CASE WHEN shader_databases.asset_id IS NULL
                        THEN 0 ELSE 1 END AS shader_scanned
            FROM assets
            JOIN archives ON archives.id = assets.archive_id
            LEFT JOIN shader_databases
                ON shader_databases.asset_id = assets.id
            WHERE (
                lower(assets.path) LIKE '%/shaders/dx11_single.res'
                {type_filter}
            )
            ORDER BY archives.path COLLATE NOCASE,
                     assets.path COLLATE NOCASE,
                     assets.id
            """
        ).fetchall()

    def shader_database_sources(
        self,
        material_keys: Iterable[str],
        shader_partitions: Iterable[str] = (),
    ):
        keys = tuple(dict.fromkeys(key.casefold() for key in material_keys))
        partitions = tuple(
            dict.fromkeys(
                partition.replace("\\", "/").strip("/").casefold()
                for partition in shader_partitions
                if partition.strip("/\\")
            )
        )
        if not keys and not partitions:
            return []
        conditions = []
        values = []
        if keys:
            placeholders = ",".join("?" for _ in keys)
            conditions.append(
                f"shader_material_keys.material_key IN ({placeholders})"
            )
            values.extend(keys)
        for partition in partitions:
            conditions.append(
                "(lower(shader_material_keys.material_key) = ? "
                "OR lower(shader_material_keys.material_key) LIKE ?)"
            )
            values.extend((partition, "%/" + partition))
        return self.connection.execute(
            f"""
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator,
                   archives.size AS archive_size,
                   COUNT(DISTINCT shader_material_keys.material_key)
                       AS matching_materials,
                   1 AS shader_scanned
            FROM shader_material_keys
            JOIN assets ON assets.id = shader_material_keys.asset_id
            JOIN archives ON archives.id = assets.archive_id
            WHERE {" OR ".join(conditions)}
            GROUP BY assets.id
            ORDER BY matching_materials DESC,
                     archives.path COLLATE NOCASE,
                     assets.path COLLATE NOCASE,
                     assets.id
            """,
            values,
        ).fetchall()

    def shader_database_material_keys(
        self,
        asset_id: int,
    ) -> tuple[str, ...]:
        return tuple(
            row[0]
            for row in self.connection.execute(
                """
                SELECT material_key
                FROM shader_material_keys
                WHERE asset_id = ?
                ORDER BY material_key COLLATE NOCASE
                """,
                (asset_id,),
            )
        )

    def count_shader_materials(self, asset_id: int, text: str) -> int:
        """Count the recorded material keys that contain ``text``."""
        return self.connection.execute(
            """
            SELECT COUNT(*) FROM shader_material_keys
            WHERE asset_id = ? AND instr(lower(material_key), ?)
            """,
            (asset_id, text.casefold()),
        ).fetchone()[0]

    def shader_database_recorded(self, asset_id: int) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM shader_databases WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
            is not None
        )

    def asset(self, asset_id: int):
        return self.connection.execute(
            """
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator, archives.size AS archive_size
            FROM assets JOIN archives ON archives.id = assets.archive_id
            WHERE assets.id = ?
            """,
            (asset_id,),
        ).fetchone()

    def assets_by_path(self, path: str):
        return self.connection.execute(
            """
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator,
                   archives.size AS archive_size
            FROM assets JOIN archives ON archives.id = assets.archive_id
            WHERE assets.path = ? COLLATE NOCASE
            ORDER BY archives.path COLLATE NOCASE, assets.id
            """,
            (path,),
        ).fetchall()

    def assets_with_prefix(
        self,
        path_prefix: str,
        asset_type: str | None = None,
    ):
        where = ["lower(assets.path) LIKE lower(?)"]
        parameters: list[object] = [path_prefix + "%"]
        if asset_type is not None:
            where.append("assets.asset_type = ?")
            parameters.append(asset_type)
        return self.connection.execute(
            f"""
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator,
                   archives.size AS archive_size
            FROM assets JOIN archives ON archives.id = assets.archive_id
            WHERE {' AND '.join(where)}
            ORDER BY assets.path COLLATE NOCASE, assets.id
            """,
            parameters,
        ).fetchall()

    def find_asset(
        self,
        path: str,
        preferred_archives: Iterable[str] = (),
    ):
        rows = self.assets_by_path(path)
        if not rows:
            return None
        preferred = {
            archive.casefold(): index
            for index, archive in enumerate(preferred_archives)
        }
        return min(
            rows,
            key=lambda row: (
                preferred.get(
                    str(row["archive_path"]).casefold(),
                    len(preferred),
                ),
                not _is_patch_archive(row["archive_path"]),
                str(row["archive_path"]).casefold(),
                int(row["id"]),
            ),
        )

    def find_mesh_data(
        self,
        mesh_partition_path: str,
        preferred_archives: Iterable[str] = (),
    ):
        # The range lets SQLite use the path index, and the unary plus keeps
        # it from reading every mesh through the type index instead.
        rows = self.connection.execute(
            """
            SELECT assets.*, archives.path AS archive_path,
                   archives.platform, archives.locator,
                   archives.size AS archive_size
            FROM assets JOIN archives ON archives.id = assets.archive_id
            WHERE +assets.asset_type = 'MeshData'
              AND assets.path >= ? AND assets.path < ?
              AND assets.path LIKE '%_data.res'
            ORDER BY
                CASE WHEN lower(assets.path) LIKE '%_lod0_data.res' THEN 0 ELSE 1 END,
                assets.path COLLATE NOCASE,
                assets.id
            """,
            (mesh_partition_path + "_lod", mesh_partition_path + "_loe"),
        ).fetchall()
        if not rows:
            return None
        preferred = {
            archive.casefold(): index
            for index, archive in enumerate(preferred_archives)
        }
        return min(
            rows,
            key=lambda row: (
                0
                if str(row["path"]).casefold().endswith("_lod0_data.res")
                else 1,
                preferred.get(
                    str(row["archive_path"]).casefold(),
                    len(preferred),
                ),
                not _is_patch_archive(row["archive_path"]),
                str(row["path"]).casefold(),
                int(row["id"]),
            ),
        )

    def search_assets(
        self,
        category: str = "ALL",
        query: str = "",
        limit: int = 200,
        offset: int = 0,
        content_group: str = "ALL",
        collapse_virtual_paths: bool = False,
        hide_lod_variants: bool = False,
    ):
        asset_filter, parameters = _asset_filter(
            category,
            query,
            content_group,
            hide_lod_variants,
        )
        parameters.extend((limit, offset))
        if collapse_virtual_paths:
            return self.connection.execute(
                f"""
                WITH patch_archives AS (
                    SELECT id FROM archives WHERE path LIKE 'Package/%'
                ),
                matching_assets AS (
                    SELECT COALESCE(
                        MIN(CASE WHEN assets.archive_id IN patch_archives
                            THEN assets.id END),
                        MIN(assets.id)
                    ) AS id
                    FROM assets
                    WHERE {asset_filter}
                    GROUP BY assets.path COLLATE NOCASE
                )
                SELECT assets.*, archives.path AS archive_path,
                       archives.platform
                FROM matching_assets
                JOIN assets ON assets.id = matching_assets.id
                JOIN archives ON archives.id = assets.archive_id
                ORDER BY assets.path COLLATE NOCASE, assets.id
                LIMIT ? OFFSET ?
                """,
                parameters,
            ).fetchall()
        return self.connection.execute(
            f"""
            SELECT assets.*, archives.path AS archive_path, archives.platform
            FROM assets JOIN archives ON archives.id = assets.archive_id
            WHERE {asset_filter}
            ORDER BY assets.path COLLATE NOCASE, assets.id
            LIMIT ? OFFSET ?
            """,
            parameters,
        ).fetchall()

    def asset_count(
        self,
        category: str = "ALL",
        query: str = "",
        content_group: str = "ALL",
        collapse_virtual_paths: bool = False,
        hide_lod_variants: bool = False,
    ) -> int:
        asset_filter, parameters = _asset_filter(
            category,
            query,
            content_group,
            hide_lod_variants,
        )
        if collapse_virtual_paths:
            row = self.connection.execute(
                f"""
                SELECT COUNT(*) AS count
                FROM (
                    SELECT 1
                    FROM assets
                    WHERE {asset_filter}
                    GROUP BY assets.path COLLATE NOCASE
                )
                """,
                parameters,
            ).fetchone()
            return int(row["count"])
        row = self.connection.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM assets
            WHERE {asset_filter}
            """,
            parameters,
        ).fetchone()
        return int(row["count"])

    def category_counts(self) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT category, COUNT(*) AS count FROM assets GROUP BY category"
        ).fetchall()
        return {row["category"]: int(row["count"]) for row in rows}

    def resolve_mesh_data(self, asset_id: int) -> int | None:
        asset = self.asset(asset_id)
        if not asset:
            return None
        if asset["asset_type"] == "MeshData":
            return asset_id
        if asset["asset_type"] not in {
            "RigidMeshSet",
            "SkinnedMeshSet",
            "CompositeMeshSet",
            "TreeMeshSet",
        }:
            return None
        path = asset["path"]
        base = path.rsplit(".", 1)[0]
        candidates = self.connection.execute(
            """
            SELECT id, path FROM assets
            WHERE asset_type='MeshData'
              AND lower(path) LIKE lower(?)
            ORDER BY
                CASE WHEN lower(path) LIKE '%_lod0_data.res' THEN 0 ELSE 1 END,
                archive_id = ? DESC,
                path COLLATE NOCASE
            LIMIT 1
            """,
            (base + "_lod%_data.res", asset["archive_id"]),
        ).fetchone()
        return int(candidates["id"]) if candidates else None
