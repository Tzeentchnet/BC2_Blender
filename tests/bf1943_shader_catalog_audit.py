# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bc2_frostbite_importer.core.level import (
    LevelResolver,
    index_level_archives,
    with_database_surfaces,
)
from bc2_frostbite_importer.core.repository import AssetRepository
from bc2_frostbite_importer.core.shadergraph import (
    decal_surface,
    is_lit_program,
    terrain_surface,
)
from bc2_frostbite_importer.core.visualterrain import parse_visual_terrain


EXPECTED_DATABASES = {
    "systems/ui/shaders.res": (11, 1),
    "scenes/uibackground/shaders/single.res": (3, 2),
    "levels/coral_sea/shaders/single.res": (299, 1174),
    "levels/guadal_canal/shaders/single.res": (563, 2663),
    "levels/iwo_jima_s/shaders/single.res": (594, 2752),
    "levels/wake_island_s/shaders/single.res": (544, 2553),
    "levels/wake_island_tutorial/shaders/single.res": (551, 2582),
}

# Alpha-tested materials, and those of them whose coverage reads a texture.
EXPECTED_COVERAGE = {
    "systems/ui/shaders.res": (1, 0),
    "scenes/uibackground/shaders/single.res": (0, 0),
    "levels/coral_sea/shaders/single.res": (96, 88),
    "levels/guadal_canal/shaders/single.res": (117, 108),
    "levels/iwo_jima_s/shaders/single.res": (114, 105),
    "levels/wake_island_s/shaders/single.res": (95, 87),
    "levels/wake_island_tutorial/shaders/single.res": (94, 87),
}

EXPECTED_MAPS = {
    "CORAL_SEA": {
        "placements": 2889,
        "meshes": 29,
        "surfaces": 79,
        "database_surfaces": 0,
        "terrain": {
            "tiles": 1,
            "combinations": 12,
            "layer_programs": 24,
            "decal_programs": 0,
        },
        "matches": {"exact": 78, "missing": 1},
    },
    "GUADAL_CANAL": {
        "placements": 5265,
        "meshes": 103,
        "surfaces": 257,
        "database_surfaces": 0,
        "terrain": {
            "tiles": 13,
            "combinations": 34,
            "layer_programs": 68,
            "decal_programs": 8,
        },
        "matches": {"exact": 253, "missing": 4},
    },
    "IWO_JIMA_S": {
        "placements": 3672,
        "meshes": 111,
        "surfaces": 288,
        "database_surfaces": 2,
        "terrain": {
            "tiles": 13,
            "combinations": 30,
            "layer_programs": 60,
            "decal_programs": 10,
        },
        "matches": {
            "exact": 277,
            "shader_reference_suffix": 2,
            "missing": 9,
        },
    },
    "WAKE_ISLAND_S": {
        "placements": 4328,
        "meshes": 98,
        "surfaces": 245,
        "database_surfaces": 4,
        "terrain": {
            "tiles": 1,
            "combinations": 34,
            "layer_programs": 66,
            "decal_programs": 8,
        },
        "matches": {
            "exact": 236,
            "shader_reference_suffix": 1,
            "missing": 8,
        },
    },
    "WAKE_ISLAND_TUTORIAL": {
        "placements": 4419,
        "meshes": 101,
        "surfaces": 249,
        "database_surfaces": 4,
        "terrain": {
            "tiles": 1,
            "combinations": 34,
            "layer_programs": 66,
            "decal_programs": 8,
        },
        "matches": {
            "exact": 240,
            "shader_reference_suffix": 1,
            "missing": 8,
        },
    },
}


def _arguments():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--cache", required=True)
    return parser.parse_args()


def _material(database, surface):
    material = database.material(surface.database_key)
    if material is not None:
        return material, "exact"

    prefix, separator, name = surface.database_key.rpartition("/")
    if separator and name.casefold().startswith("cheap_"):
        material = database.material(prefix + "/" + name[6:])
        if material is not None:
            return material, "cheap_alias"

    partitions = [surface.shader_partition]
    prefix, separator, name = surface.shader_partition.rpartition("/")
    if separator and name.casefold().startswith("cheap_"):
        partitions.append(prefix + "/" + name[6:])
    for partition in partitions:
        matches = database.materials_for_shader_partition(partition)
        if len(matches) == 1:
            return matches[0], "shader_reference_suffix"
    return None, "missing"


def _texture_asset(repository, path, preferred_archives):
    candidates = (path,) if path.casefold().endswith(".res") else (
        path + ".res",
        path,
    )
    for candidate in candidates:
        asset = repository.catalog.find_asset(
            candidate,
            preferred_archives,
        )
        if asset is not None:
            return asset
    return None


def _terrain(repository, scene, database, preferred_archives):
    """Decode every lit program of a map's terrain layers and decals."""
    asset, raw = repository.read_asset_path(
        scene.visual_terrain_path,
        max_size=1 << 30,
        preferred_archives=preferred_archives,
    )
    terrain = parse_visual_terrain(raw, asset["platform"])

    def programs(keys):
        for key in keys:
            for program in database.material(key).programs:
                if is_lit_program(program.pixel):
                    yield program

    layers = [
        terrain_surface(program.vertex, program.pixel, program.pixel_constants)
        for program in programs(item.shader for item in terrain.combinations)
    ]
    decals = [
        decal_surface(
            program.vertex,
            program.pixel,
            {
                field.semantic_index: field.offset
                for field in program.layout.fields
            },
            program.pixel_constants,
        )
        for program in programs(
            sorted(
                {
                    section.shader
                    for mesh in terrain.decal_meshes
                    if mesh is not None
                    for section in mesh.sections
                }
            )
        )
    ]
    return {
        "tiles": len(terrain.tiles),
        "combinations": len(terrain.combinations),
        "layer_programs": len(layers),
        "decal_programs": len(decals),
    }


def main():
    args = _arguments()
    repository = AssetRepository(args.source, args.cache)
    try:
        if repository.kind != "XBOX360_STFS":
            raise AssertionError(
                f"Expected XBOX360_STFS, got {repository.kind}"
            )
        if repository.needs_scan():
            failures = repository.scan()
            if failures:
                raise AssertionError(
                    f"Source scan had {len(failures)} failures"
                )

        database_rows = repository.catalog.connection.execute(
            """
            SELECT assets.id, assets.path
            FROM assets
            WHERE assets.asset_type = 'Dx9ShaderDatabase'
            ORDER BY assets.path COLLATE NOCASE
            """
        ).fetchall()
        observed_paths = {
            str(row["path"]).casefold() for row in database_rows
        }
        if observed_paths != set(EXPECTED_DATABASES):
            raise AssertionError(
                "Unexpected BF1943 shader databases: "
                + json.dumps(sorted(observed_paths))
            )

        databases = {}
        for row in database_rows:
            _, database = repository.read_shader_database(int(row["id"]))
            path = str(row["path"]).casefold()
            observed = (
                len(database.materials),
                sum(
                    len(material.textures)
                    for material in database.materials
                ),
            )
            if observed != EXPECTED_DATABASES[path]:
                raise AssertionError(
                    f"{row['path']} decoded {observed}, expected "
                    f"{EXPECTED_DATABASES[path]}"
                )
            if database.trailing_bytes:
                raise AssertionError(
                    f"{row['path']} has {database.trailing_bytes} trailing "
                    "bytes"
                )
            tested = traced = 0
            for material in database.materials:
                state = material.render_state()
                if state is None:
                    raise AssertionError(
                        f"{material.key} has no usable render state"
                    )
                errors = {
                    variant.coverage_error
                    for variant in material.variants
                    if variant.coverage_error
                }
                if errors:
                    raise AssertionError(
                        f"{material.key} coverage failed: {sorted(errors)}"
                    )
                if state.alpha_test:
                    tested += 1
                    traced += bool(material.alpha_sources)
            if (tested, traced) != EXPECTED_COVERAGE[path]:
                raise AssertionError(
                    f"{row['path']} coverage is {(tested, traced)}, "
                    f"expected {EXPECTED_COVERAGE[path]}"
                )
            databases[path] = database

        maps = {}
        for level_name, expected in EXPECTED_MAPS.items():
            archives = index_level_archives(repository, level_name)
            scene = LevelResolver(
                repository,
                level_name,
                archives,
            ).resolve()
            database = databases[
                f"levels/{level_name.casefold()}/shaders/single.res"
            ]
            surfaces = {
                surface.database_key.casefold(): surface
                for definition in scene.meshes
                for surface in definition.surfaces
            }
            matches = collections.Counter()
            binding_count = 0
            missing_textures = set()
            for surface in surfaces.values():
                material, match = _material(database, surface)
                matches[match] += 1
                if material is None:
                    continue
                binding_count += len(material.textures)
                for binding in material.textures:
                    if (
                        _texture_asset(
                            repository,
                            binding.path,
                            archives,
                        )
                        is None
                    ):
                        missing_textures.add(binding.path)

            actual = {
                "placements": len(scene.placements),
                "meshes": len(scene.meshes),
                "surfaces": len(surfaces),
                # Of meshes whose descriptor names no surface.
                "database_surfaces": sum(
                    len(
                        with_database_surfaces(
                            definition,
                            database.material_keys,
                        ).surfaces
                    )
                    for definition in scene.meshes
                    if not definition.surfaces
                ),
                "terrain": _terrain(repository, scene, database, archives),
                "matches": dict(matches),
            }
            if actual != expected:
                raise AssertionError(
                    f"{level_name} decoded {actual}, expected {expected}"
                )
            if not binding_count:
                raise AssertionError(
                    f"{level_name} resolved no texture bindings"
                )
            if missing_textures:
                raise AssertionError(
                    f"{level_name} has missing texture resources: "
                    + json.dumps(sorted(missing_textures))
                )
            maps[level_name] = {
                **actual,
                "bindings": binding_count,
            }

        print(
            "PASS "
            + json.dumps(
                {
                    "databases": {
                        path: {
                            "materials": values[0],
                            "bindings": values[1],
                            "alpha_tested": EXPECTED_COVERAGE[path][0],
                            "traced_coverage": EXPECTED_COVERAGE[path][1],
                        }
                        for path, values in EXPECTED_DATABASES.items()
                    },
                    "maps": maps,
                },
                sort_keys=True,
            )
        )
    finally:
        repository.close()


if __name__ == "__main__":
    main()
