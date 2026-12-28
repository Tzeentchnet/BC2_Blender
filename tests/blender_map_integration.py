# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys
import time
import traceback
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import bpy
import numpy
from mathutils import Vector


sys.path.insert(0, str(Path(__file__).resolve().parent))

from blender_operators import OperatorSession, uv_maps_of, uv_scale_of
from bc2_frostbite_importer.core.source import PC_SOURCE_KINDS


def _arguments():
    arguments = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", "--iso", dest="source", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--level", default="MP_001")
    parser.add_argument("--terrain-resolution", type=int, default=1024)
    parser.add_argument("--no-materials", action="store_true")
    parser.add_argument("--pack-images", action="store_true")
    parser.add_argument(
        "--destruction-state",
        choices=("INTACT", "DAMAGED", "DESTROYED"),
        default="INTACT",
    )
    return parser.parse_args(arguments)


def _validate_resolved_model(level_scene):
    if level_scene.name != "MP_001":
        return
    checks = {
        "placements": (len(level_scene.placements), 5380),
        "mesh variants": (len(level_scene.meshes), 213),
        "unique mesh resources": (
            len(
                {
                    mesh.mesh_data_path.casefold()
                    for mesh in level_scene.meshes
                }
            ),
            178,
        ),
        "heightfields": (len(level_scene.heightfield_paths), 13),
        "water meshes": (int(level_scene.water_mesh_path is not None), 1),
    }
    failures = [
        f"{name}: {actual:,} != {expected:,}"
        for name, (actual, expected) in checks.items()
        if actual != expected
    ]
    if level_scene.visual_terrain_path is None:
        failures.append("terrain layers and decals were not resolved")
    issue_codes = [issue.code for issue in level_scene.issues]
    if issue_codes != ["non_visual_reference"] * 24:
        failures.append(
            "issues: expected 24 non_visual_reference entries, got "
            + json.dumps(issue_codes)
        )
    if level_scene.terrain_material_map_path is None:
        failures.append("terrain material map was not resolved")
    if failures:
        raise AssertionError("MP_001 model mismatch: " + "; ".join(failures))


def _validate_bf1943_saved_scene(
    root_name,
    expected,
    *,
    expect_source_materials,
):
    root = bpy.data.collections.get(root_name)
    if root is None:
        raise AssertionError(f"Saved map collection is missing: {root_name}")
    placements = [
        obj
        for collection in root.children_recursive
        for obj in collection.objects
        if "bc2_mesh_key" in obj
    ]
    unique_meshes = {
        obj.data.as_pointer(): obj.data
        for obj in placements
        if obj.type == "MESH"
    }
    if len(placements) != expected["placements"]:
        raise AssertionError(
            f"Saved placement count is {len(placements):,}, "
            f"expected {expected['placements']:,}"
        )
    if len(unique_meshes) != expected["mesh_variants"]:
        raise AssertionError(
            f"Saved linked mesh count is {len(unique_meshes):,}, "
            f"expected {expected['mesh_variants']:,}"
        )
    if len(unique_meshes) >= len(placements):
        raise AssertionError("Map placements are not using linked mesh data")

    terrain = root.children.get("Terrain")
    water = root.children.get("Water")
    terrain_count = len(terrain.objects) if terrain is not None else 0
    water_count = len(water.objects) if water is not None else 0
    if terrain_count != expected["heightfields"]:
        raise AssertionError(
            f"Saved terrain count is {terrain_count}, "
            f"expected {expected['heightfields']}"
        )
    if water_count != expected["water_meshes"]:
        raise AssertionError(
            f"Saved water count is {water_count}, "
            f"expected {expected['water_meshes']}"
        )
    if any(
        obj.type != "MESH"
        or not obj.data.vertices
        or not obj.data.polygons
        for obj in terrain.objects
    ):
        raise AssertionError("A saved terrain tile has no mesh geometry")
    if any(
        obj.type != "MESH"
        or not obj.data.vertices
        or not obj.data.polygons
        for obj in water.objects
    ):
        raise AssertionError("A saved water object has no mesh geometry")

    terrain_neighbor_p95 = None
    terrain_height_span = None
    if expected["level"] == "CORAL_SEA":
        adjacent_differences = []
        height_min = math.inf
        height_max = -math.inf
        for obj in terrain.objects:
            vertex_count = len(obj.data.vertices)
            side = math.isqrt(vertex_count)
            if side * side != vertex_count:
                raise AssertionError(
                    "Coral Sea terrain is not a square sample grid"
                )
            coordinates = numpy.empty(
                vertex_count * 3,
                dtype=numpy.float32,
            )
            obj.data.vertices.foreach_get("co", coordinates)
            heights = coordinates[2::3].reshape(side, side)
            height_min = min(height_min, float(heights.min()))
            height_max = max(height_max, float(heights.max()))
            adjacent_differences.extend(
                (
                    numpy.abs(
                        numpy.diff(heights, axis=0)
                    ).reshape(-1),
                    numpy.abs(
                        numpy.diff(heights, axis=1)
                    ).reshape(-1),
                )
            )
        terrain_height_span = height_max - height_min
        terrain_neighbor_p95 = float(
            numpy.percentile(
                numpy.concatenate(adjacent_differences),
                95,
            )
        )
        if terrain_neighbor_p95 > terrain_height_span * 0.25:
            raise AssertionError(
                "Coral Sea terrain has implausible adjacent height "
                f"discontinuities: p95 {terrain_neighbor_p95:.3f} m "
                f"across a {terrain_height_span:.3f} m height span"
            )

    diagnostics_name = root.get("bc2_diagnostics_text")
    diagnostics_text = bpy.data.texts.get(diagnostics_name)
    if diagnostics_text is None:
        raise AssertionError("Saved diagnostics text is missing")
    diagnostics = json.loads(diagnostics_text.as_string())
    diagnostic_counts = collections.Counter(
        issue["code"] for issue in diagnostics["issues"]
    )
    unexpected_codes = set(diagnostic_counts) - {
        "missing_surface_shaders",
        "missing_shader_key",
        "non_visual_reference",
        "unresolved_subset_surface",
    }
    if unexpected_codes:
        raise AssertionError(
            f"Unexpected BF1943 diagnostics: {sorted(unexpected_codes)}"
        )

    collection_counts = {
        collection.name: len(collection.objects)
        for collection in root.children
    }
    material_status = collections.Counter(
        material.get("bc2_material_status", "<none>")
        for material in bpy.data.materials
    )
    source_images = sum(
        "bc2_asset_path" in image
        for image in bpy.data.images
    )
    if expect_source_materials:
        resolved_materials = sum(
            count
            for status, count in material_status.items()
            if str(status).startswith("resolved ")
        )
        bound_materials = sum(
            "bc2_texture_bindings" in material
            for material in bpy.data.materials
        )
        if not resolved_materials or not bound_materials or not source_images:
            raise AssertionError(
                "BF1943 source materials were not persisted: "
                f"{resolved_materials} resolved materials, "
                f"{bound_materials} binding records, "
                f"{source_images} source images"
            )
        observed_evidence = {
            "materials": int(expected["materials"]),
            "images": source_images,
            **_terrain_observations(root),
            "weather": _weather_observations(root),
        }
        if observed_evidence != BF1943_LEVELS[expected["level"]]:
            raise AssertionError(
                "BF1943 source-material evidence changed: "
                f"{json.dumps(observed_evidence)}, expected "
                f"{json.dumps(BF1943_LEVELS[expected['level']])}"
            )
        fronds = [
            material
            for material in bpy.data.materials
            if str(material.get("bc2_shader_key", ""))
            .casefold()
            .endswith("/shaders/palmtree/frond")
        ]
        if not fronds or any(
            material.get("bc2_alpha_mode")
            != "source alpha test on A"
            or material.use_backface_culling
            for material in fronds
        ):
            raise AssertionError(
                "BF1943 palm fronds are not cut out by the alpha of "
                "their color texture"
            )
        if expected["level"] == "CORAL_SEA":
            if material_status["resolved bindings without color graph"]:
                raise AssertionError(
                    "Coral Sea retained source bindings without a color "
                    "graph"
                )
            by_shader = collections.defaultdict(dict)
            for obj in placements:
                for material in obj.data.materials:
                    key = str(material.get("bc2_shader_key", "")).casefold()
                    for part in (
                        "/aircraftcarrier/", "/wakes/", "/skydome/", "/jetty"
                    ):
                        if part in key:
                            by_shader[part].setdefault(
                                material.as_pointer(), (material, [])
                            )[1].append(obj)
            counts = {part: len(found) for part, found in by_shader.items()}
            if counts != {
                "/aircraftcarrier/": 14,
                "/wakes/": 2,
                "/skydome/": 1,
                "/jetty": 3,
            }:
                raise AssertionError(
                    f"Coral Sea material counts changed: {counts}"
                )
            wake_placements = {
                obj.as_pointer()
                for _, objects in by_shader["/wakes/"].values()
                for obj in objects
            }
            if len(wake_placements) != 40:
                raise AssertionError(
                    f"Coral Sea wakes changed: {len(wake_placements)}"
                )
            for part, model, method in (
                ("/aircraftcarrier/", "decoded pixel shader", "DITHERED"),
                ("/jetty", "decoded pixel shader", "DITHERED"),
                # Foam and sky glow add their color to what is behind.
                ("/wakes/", "decoded unlit pixel shader", "BLENDED"),
                ("/skydome/", "decoded unlit pixel shader", "BLENDED"),
            ):
                for material, _ in by_shader[part].values():
                    observed = (
                        material.get("bc2_color_model"),
                        material.surface_render_method,
                    )
                    if observed != (model, method):
                        raise AssertionError(
                            f"{material.name} is not decoded: {observed}"
                        )
            # Color at byte 24, occlusion at 28, and the palette at 32.
            for material, objects in by_shader["/aircraftcarrier/"].values():
                offsets = {
                    PurePosixPath(binding["path"]).name.casefold(): (
                        binding["route"]["uv_offset"]
                    )
                    for binding in json.loads(
                        material["bc2_texture_bindings"]
                    )
                    if binding["route"] is not None
                }
                expected_offsets = {
                    "hull_metal_02": 24,
                    "wood": 24,
                    "combinedaos": 28,
                    "jap_version_ao_01": 28,
                    "colorpick_01": 32,
                    "colorpick_02": 32,
                }
                if any(
                    expected_offsets.get(name, offset) != offset
                    for name, offset in offsets.items()
                ) or any(
                    tuple(found) != (24, 28, 32)
                    for obj in objects
                    for found in json.loads(obj.data["bc2_uv_offsets"])
                ):
                    raise AssertionError(
                        f"Coral Sea carrier UVs changed: {offsets}"
                    )
    return {
        "placements": len(placements),
        "linked_meshes": len(unique_meshes),
        "heightfields": terrain_count,
        "water_meshes": water_count,
        "collection_counts": collection_counts,
        "diagnostic_counts": dict(diagnostic_counts),
        "material_status": dict(material_status),
        "source_images": source_images,
        "terrain_neighbor_p95": terrain_neighbor_p95,
        "terrain_height_span": terrain_height_span,
    }


BF1943_LEVELS = {
    "CORAL_SEA": {
        "materials": 71,
        "images": 94,
        "layer_materials": 12,
        "masked_materials": 5,
        "decal_objects": 0,
        "decal_materials": 0,
        "decal_triangles": 0,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/wake_island/states/coral_sea",
            "sun_direction": [-0.706, 0.62, -0.342],
        },
    },
    "GUADAL_CANAL": {
        "materials": 237,
        "images": 215,
        "layer_materials": 34,
        "masked_materials": 20,
        "decal_objects": 1,
        "decal_materials": 7,
        "decal_triangles": 8_672,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/wake_island/states/guadal_canal",
            "sun_direction": [0.807, 0.142, -0.574],
        },
    },
    "IWO_JIMA_S": {
        "materials": 263,
        "images": 226,
        "layer_materials": 30,
        "masked_materials": 16,
        "decal_objects": 1,
        "decal_materials": 7,
        "decal_triangles": 2_134,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/wake_island/states/iwo_jima",
            "sun_direction": [0.857, 0.495, -0.148],
        },
    },
    "WAKE_ISLAND_S": {
        "materials": 228,
        "images": 215,
        "layer_materials": 34,
        "masked_materials": 22,
        "decal_objects": 1,
        "decal_materials": 7,
        "decal_triangles": 7_100,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/wake_island/states/sunny_day",
            "sun_direction": [0.816, 0.072, -0.574],
        },
    },
    "WAKE_ISLAND_TUTORIAL": {
        "materials": 232,
        "images": 222,
        "layer_materials": 34,
        "masked_materials": 22,
        "decal_objects": 1,
        "decal_materials": 7,
        "decal_triangles": 7_100,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/wake_island/states/sunny_day",
            "sun_direction": [0.816, 0.072, -0.574],
        },
    },
}

MP_001_TERRAIN = {
    "decal_materials": 3,
    "decal_objects": 2,
    "decal_triangles": 9_330,
    "layer_materials": 57,
    "masked_materials": 52,
}

MP_001_WEATHER = {
    "sky": "resolved sky shader",
    "state": "weather/r_mp01/states/mp01_midday_sunny2",
    "sun_direction": [-0.903, -0.299, -0.309],
}

# Counts recorded from the PC retail disc. MP_001 has its own, deeper checks.
PC_LEVELS = {
    "MP_005": {
        "alpha_modes": {
            "source alpha test on A": 3,
            "source alpha test on decoded opacity": 12,
            "source alpha test without a texture channel; kept opaque": 7,
            "source blend on decoded opacity": 4,
        },
        "diagnostics": {
            "missing_shader_reference": 1,
            "non_visual_reference": 3,
        },
        "heightfields": 1,
        "images": 190,
        "mesh_variants": 174,
        "meshes_with_hidden_parts": 20,
        "meshes_with_stored_normals": 174,
        "placements": 4807,
        "terrain": {
            "decal_materials": 1,
            "decal_objects": 1,
            "decal_triangles": 6_458,
            "layer_materials": 50,
            "masked_materials": 45,
        },
        "triangles": 302_983,
        "water_meshes": 1,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/r_mp005/states/day_1",
            "sun_direction": [0.653, 0.743, -0.146],
        },
    },
    "MP_007": {
        "alpha_modes": {
            "source alpha test hides the surface": 5,
            "source alpha test on A": 7,
            "source alpha test on decoded opacity": 20,
            "source alpha test without a texture channel; kept opaque": 9,
            "source blend on decoded opacity": 8,
        },
        "diagnostics": {
            "non_visual_reference": 2,
            "object_shader_unsupported": 2,
            "shader_uv_transform_unsupported": 4,
        },
        "heightfields": 13,
        "images": 193,
        "mesh_variants": 187,
        "meshes_with_hidden_parts": 30,
        "meshes_with_stored_normals": 187,
        "placements": 5352,
        "terrain": {
            "decal_materials": 2,
            "decal_objects": 1,
            "decal_triangles": 7_896,
            "layer_materials": 33,
            "masked_materials": 29,
        },
        "triangles": 255_139,
        "water_meshes": 1,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/r_mp07/states/state1",
            "sun_direction": [-0.026, -0.763, -0.646],
        },
    },
    "SP_04": {
        "alpha_modes": {
            "source alpha test hides the surface": 6,
            "source alpha test on A": 4,
            "source alpha test on decoded opacity": 24,
            "source alpha test without a texture channel; kept opaque": 3,
            "source blend on decoded opacity": 20,
        },
        "diagnostics": {
            "non_visual_reference": 27,
        },
        "heightfields": 37,
        "images": 197,
        "mesh_variants": 223,
        "meshes_with_hidden_parts": 30,
        "meshes_with_stored_normals": 223,
        "placements": 4547,
        "terrain": {
            "decal_materials": 2,
            "decal_objects": 1,
            "decal_triangles": 14_512,
            "layer_materials": 29,
            "masked_materials": 27,
        },
        "triangles": 202_716,
        "water_meshes": 1,
        "weather": {
            "sky": "resolved sky shader",
            "state": "weather/r_sp04/states/sp04_intro_minigunrun",
            "sun_direction": [-0.2, -0.923, -0.328],
        },
    },
}


# Recorded for the states that are not the default.
DESTRUCTION_STATES = {
    ("MP_001", "DAMAGED"): {
        "empty_meshes": 0,
        "meshes_with_hidden_parts": 22,
        "triangles": 270_805,
        "unsupported": 0,
        "unmatched": 0,
    },
    ("MP_001", "DESTROYED"): {
        "empty_meshes": 14,
        "meshes_with_hidden_parts": 64,
        "triangles": 223_925,
        "unsupported": 18,
        "unmatched": 0,
    },
    ("MP_007", "DAMAGED"): {
        "empty_meshes": 0,
        "meshes_with_hidden_parts": 30,
        "triangles": 238_776,
        "unsupported": 1,
        "unmatched": 0,
    },
    ("MP_007", "DESTROYED"): {
        "empty_meshes": 14,
        "meshes_with_hidden_parts": 67,
        "triangles": 141_420,
        "unsupported": 36,
        "unmatched": 0,
    },
}


def _terrain_observations(root):
    """Check saved terrain layers and decals, and count what they contain."""
    terrain = list(root.children["Terrain"].objects)
    decals = list(root.children["Terrain Decals"].objects)
    layers = {
        slot.material for obj in terrain for slot in obj.material_slots
    }
    decal_materials = {
        slot.material for obj in decals for slot in obj.material_slots
    }
    for material, status in (
        *((item, "resolved terrain layer shader") for item in layers),
        *((item, "resolved terrain decal shader") for item in decal_materials),
    ):
        if material is None or material["bc2_material_status"] != status:
            raise AssertionError(f"Terrain material is unresolved: {material}")
        for node in material.node_tree.nodes:
            if node.type != "TEX_IMAGE":
                continue
            path = Path(bpy.path.abspath(node.image.filepath))
            if node.image.alpha_mode != "CHANNEL_PACKED" or not path.is_file():
                raise AssertionError(f"Terrain image is unusable: {path}")
    for obj in terrain:
        indices = [0] * len(obj.data.polygons)
        obj.data.polygons.foreach_get("material_index", indices)
        if set(indices) != set(range(len(obj.material_slots))):
            raise AssertionError(f"{obj.name} has unused layer materials")
    if any(
        "BC2 Decal Vertex" not in obj.data.attributes
        or "UVMap" not in obj.data.uv_layers
        for obj in decals
    ):
        raise AssertionError("Terrain decals lost their vertex data")
    return {
        "layer_materials": len(layers),
        "masked_materials": sum(
            "BC2 terrain layer masks" in item.node_tree.nodes
            for item in layers
        ),
        "decal_objects": len(decals),
        "decal_materials": len(decal_materials),
        "decal_triangles": sum(len(obj.data.polygons) for obj in decals),
    }


def _weather_observations(root):
    """Describe the saved sun and World of a map."""
    (sun,) = root.children["Lighting"].objects
    world = bpy.context.scene.world
    if world["bc2_level"] != root["bc2_level"]:
        raise AssertionError(f"Scene uses another World: {world.name}")
    direction = sun.matrix_world.to_3x3() @ Vector((0.0, 0.0, -1.0))
    return {
        "sky": world["bc2_sky_status"],
        "state": world["bc2_weather_state"],
        "sun_direction": [round(value, 3) for value in direction],
    }


def _validate_pc_saved_scene(root_name, expected, *, expect_source_materials):
    """Check a reopened PC map against its own summary and recorded counts."""
    root = bpy.data.collections.get(root_name)
    if root is None:
        raise AssertionError(f"Saved map collection is missing: {root_name}")
    placements = [
        obj
        for collection in root.children_recursive
        for obj in collection.objects
        if "bc2_mesh_key" in obj
    ]
    meshes = list({obj.data.as_pointer(): obj.data for obj in placements}.values())
    collection_counts = {
        collection.name: len(collection.objects) for collection in root.children
    }
    diagnostics = json.loads(
        bpy.data.texts[root["bc2_diagnostics_text"]].as_string()
    )
    observed = {
        "placements": len(placements),
        "mesh_variants": len(meshes),
        "heightfields": collection_counts.get("Terrain", 0),
        "water_meshes": collection_counts.get("Water", 0),
    }
    for name, count in observed.items():
        if count != expected[name]:
            raise AssertionError(
                f"Saved {name} is {count:,}, expected {expected[name]:,}"
            )
    observed["triangles"] = sum(len(mesh.polygons) for mesh in meshes)
    observed["meshes_with_stored_normals"] = sum(
        "bc2_normal_offsets" in mesh for mesh in meshes
    )
    observed["meshes_with_hidden_parts"] = sum(
        "bc2_hidden_parts" in mesh for mesh in meshes
    )
    observed["diagnostics"] = dict(
        sorted(
            collections.Counter(
                issue["code"] for issue in diagnostics["issues"]
            ).items()
        )
    )
    state = root["bc2_destruction_state"]
    empty = [mesh.name for mesh in meshes if not mesh.polygons]
    if state != "DESTROYED" and empty:
        raise AssertionError("A placed map mesh has no geometry")
    if any("bc2_hidden_parts" not in bpy.data.meshes[name] for name in empty):
        raise AssertionError("A mesh lost its geometry without hidden parts")
    if any(
        mesh.has_custom_normals != ("bc2_normal_offsets" in mesh)
        for mesh in meshes
    ):
        raise AssertionError("Stored normals did not survive save and reopen")
    if any(
        not math.isfinite(value)
        for obj in placements
        for row in obj.matrix_world
        for value in row
    ):
        raise AssertionError("A placement transform is not finite")
    # Every placement in the 33 retail maps has an axis scale in this range.
    stretched = [
        obj.name
        for obj in placements
        if any(
            not 0.1 <= obj.matrix_world.col[axis].xyz.length <= 10.0
            for axis in range(3)
        )
    ]
    if stretched:
        raise AssertionError(f"Placements are stretched: {stretched[:5]}")
    if expect_source_materials:
        observed["terrain"] = _terrain_observations(root)
        observed["weather"] = _weather_observations(root)
        images = [
            image for image in bpy.data.images if "bc2_asset_path" in image
        ]
        missing = [
            image.name
            for image in images
            if not Path(bpy.path.abspath(image.filepath)).is_file()
        ]
        if missing:
            raise AssertionError(f"Images are not available: {missing[:5]}")
        observed["images"] = len(images)
        observed["alpha_modes"] = dict(
            sorted(
                collections.Counter(
                    material["bc2_alpha_mode"]
                    for material in bpy.data.materials
                    if "bc2_alpha_mode" in material
                ).items()
            )
        )
        if state != "INTACT":
            observed = {
                "empty_meshes": len(empty),
                "meshes_with_hidden_parts": observed[
                    "meshes_with_hidden_parts"
                ],
                "triangles": observed["triangles"],
                "unsupported": observed["diagnostics"].get(
                    "destruction_state_unsupported", 0
                ),
                "unmatched": observed["diagnostics"].get(
                    "destroyed_part_names_unmatched", 0
                ),
            }
            recorded = DESTRUCTION_STATES.get((expected["level"], state))
        else:
            recorded = PC_LEVELS.get(expected["level"])
        if recorded is None:
            print(f"NOTE no recorded counts for {expected['level']}")
        elif observed != recorded:
            raise AssertionError(
                f"{expected['level']} counts changed: "
                f"{json.dumps(observed)} != {json.dumps(recorded)}"
            )
    return observed


def _validate_saved_scene(root_name, expected):
    root = bpy.data.collections.get(root_name)
    if root is None:
        raise AssertionError(f"Saved map collection is missing: {root_name}")
    placements = [
        obj
        for collection in root.children_recursive
        for obj in collection.objects
        if "bc2_mesh_key" in obj
    ]
    unique_meshes = {
        obj.data.as_pointer(): obj.data
        for obj in placements
        if obj.type == "MESH"
    }
    if len(placements) != expected["placements"]:
        raise AssertionError(
            f"Saved placement count is {len(placements):,}, "
            f"expected {expected['placements']:,}"
        )
    if len(unique_meshes) != expected["mesh_variants"]:
        raise AssertionError(
            f"Saved linked mesh count is {len(unique_meshes):,}, "
            f"expected {expected['mesh_variants']:,}"
        )
    if len(unique_meshes) >= len(placements):
        raise AssertionError("Map placements are not using linked mesh data")
    if int(root["bc2_heightfield_count"]) != expected["heightfields"]:
        raise AssertionError("Saved terrain tile count does not match")
    if expected.get("terrain_material_maps") != 1:
        raise AssertionError("Resolved terrain material map was not counted")
    if int(root.get("bc2_terrain_material_map_side", 0)) != 4096:
        raise AssertionError("Terrain material-map metadata is missing")
    if not bpy.data.texts.get(root["bc2_diagnostics_text"]):
        raise AssertionError("Saved diagnostics text is missing")
    collection_counts = {
        collection.name: len(collection.objects)
        for collection in root.children
    }
    expected_collections = {
        "Direct": 2461,
        "Forest": 878,
        "Middlegrowth": 390,
        "Rigid Group": 97,
        "Static Group": 1554,
        "Terrain": 13,
        "Water": 1,
        "Diagnostics": 1,
    }
    if expected["level"] == "MP_001":
        for name, count in expected_collections.items():
            if collection_counts.get(name) != count:
                raise AssertionError(
                    f"{name} has {collection_counts.get(name)} objects, "
                    f"expected {count}"
                )

    diagnostics = json.loads(
        bpy.data.texts[root["bc2_diagnostics_text"]].as_string()
    )
    diagnostic_counts = collections.Counter(
        issue["code"] for issue in diagnostics["issues"]
    )
    unexpected_codes = set(diagnostic_counts) - {
        "non_visual_reference",
        "shader_uv_route_unavailable",
        "shader_uv_transform_unsupported",
    }
    if unexpected_codes:
        raise AssertionError(
            f"Unexpected saved diagnostics: {sorted(unexpected_codes)}"
        )
    if expected["level"] == "MP_001":
        expected_diagnostics = {
            "non_visual_reference": 10,
        }
        if dict(diagnostic_counts) != expected_diagnostics:
            raise AssertionError(
                "MP_001 diagnostics changed: "
                f"{dict(diagnostic_counts)} != {expected_diagnostics}"
            )

    surface_matches = collections.Counter()
    for mesh in unique_meshes.values():
        for assignment in json.loads(mesh["bc2_surface_assignments"]):
            surface_matches[assignment["match"]] += 1

    source_images = [
        image for image in bpy.data.images if "bc2_asset_path" in image
    ]
    unavailable_images = [
        image.name
        for image in source_images
        if image.source != "FILE"
        or not Path(bpy.path.abspath(image.filepath)).is_file()
    ]
    if unavailable_images:
        raise AssertionError(
            f"Images are not available as native files: {unavailable_images[:5]}"
        )

    def world_bounds(objects):
        points = [
            obj.matrix_world @ Vector(corner)
            for obj in objects
            for corner in obj.bound_box
        ]
        return [
            [min(point[axis] for point in points), max(point[axis] for point in points)]
            for axis in range(3)
        ]

    terrain_bounds = world_bounds(root.children["Terrain"].objects)
    if (
        terrain_bounds[0][0] > -1000.0
        or terrain_bounds[0][1] < 1000.0
        or terrain_bounds[1][0] > -1000.0
        or terrain_bounds[1][1] < 1000.0
    ):
        raise AssertionError(f"Terrain footprint is incomplete: {terrain_bounds}")
    terrain_regions = [
        (obj, world_bounds((obj,)))
        for obj in root.children["Terrain"].objects
    ]
    central_terrain = bpy.data.objects.get("MP_001.Heightfield-000")
    if central_terrain is None:
        raise AssertionError("MP_001.Heightfield-000 is missing")
    if len(central_terrain.data.vertices) != 1_048_576:
        raise AssertionError(
            "MP_001.Heightfield-000 is not full resolution: "
            f"{len(central_terrain.data.vertices):,} vertices"
        )
    central_heights = [
        vertex.co.z for vertex in central_terrain.data.vertices
    ]
    central_height_range = (
        min(central_heights),
        max(central_heights),
    )
    if not (
        109.2 < central_height_range[0] < 109.4
        and 276.4 < central_height_range[1] < 276.6
    ):
        raise AssertionError(
            "MP_001.Heightfield-000 uses the wrong sample layout: "
            f"{central_height_range}"
        )
    if (
        tuple(central_terrain.data.polygons[0].vertices)
        != (0, 1024, 1025)
        or tuple(central_terrain.data.polygons[1].vertices)
        != (0, 1025, 1)
    ):
        raise AssertionError(
            "MP_001.Heightfield-000 uses the wrong quad diagonal"
        )

    def terrain_height(x, y):
        for obj, bounds in terrain_regions:
            if (
                bounds[0][0] - 0.01 <= x <= bounds[0][1] + 0.01
                and bounds[1][0] - 0.01 <= y <= bounds[1][1] + 0.01
            ):
                inverse = obj.matrix_world.inverted()
                hit, location, _, _ = obj.ray_cast(
                    inverse @ Vector((x, y, 1_000.0)),
                    inverse.to_3x3() @ Vector((0.0, 0.0, -1.0)),
                    distance=2_000.0,
                )
                if hit:
                    return (obj.matrix_world @ location).z
        return None

    forest_contacts = []
    for obj in root.children["Forest"].objects:
        location = obj.matrix_world.translation
        height = terrain_height(location.x, location.y)
        if height is not None:
            forest_contacts.append(location.z - height)
    forest_contacts.sort()
    median_forest_contact = forest_contacts[len(forest_contacts) // 2]
    minimum_forest_contacts = int(
        expected_collections["Forest"] * 0.95
    )
    if (
        len(forest_contacts) < minimum_forest_contacts
        or not -15.0 < median_forest_contact < 15.0
    ):
        raise AssertionError(
            "Terrain is not in the placement coordinate frame: "
            f"{len(forest_contacts)} contacts, "
            f"median offset {median_forest_contact:.3f}"
        )

    water_objects = root.children["Water"].objects
    water_bounds = world_bounds(water_objects)
    if not 120.0 < water_bounds[2][0] < water_bounds[2][1] < 140.0:
        raise AssertionError(f"Water elevation is unexpected: {water_bounds}")
    if expected["level"] == "MP_001":
        if len(water_objects) != 1:
            raise AssertionError(
                f"Expected one MP_001 WaterMesh, got {len(water_objects)}"
            )
        water_mesh = water_objects[0].data
        if (
            len(water_mesh.vertices) != 569
            or len(water_mesh.polygons) != 1_013
        ):
            raise AssertionError(
                "MP_001 WaterMesh topology is unexpected: "
                f"{len(water_mesh.vertices)} vertices, "
                f"{len(water_mesh.polygons)} polygons"
            )
        referenced_vertices = {
            loop.vertex_index for loop in water_mesh.loops
        }
        if len(referenced_vertices) != len(water_mesh.vertices):
            raise AssertionError(
                "MP_001 WaterMesh did not consume its complete uint32 "
                f"topology: {len(referenced_vertices)} of "
                f"{len(water_mesh.vertices)} vertices referenced"
            )

    terrain_counts = _terrain_observations(root)
    if terrain_counts != MP_001_TERRAIN:
        raise AssertionError(
            f"MP_001 terrain changed: {terrain_counts} != {MP_001_TERRAIN}"
        )
    weather = _weather_observations(root)
    if weather != MP_001_WEATHER:
        raise AssertionError(
            f"MP_001 weather changed: {weather} != {MP_001_WEATHER}"
        )
    if any(
        int(obj.get("bc2_terrain_material_map_side", 0)) != 4096
        for obj in root.children["Terrain"].objects
    ):
        raise AssertionError("Terrain tile material-map metadata is missing")

    material_status = collections.Counter(
        material.get("bc2_material_status", "<none>")
        for material in bpy.data.materials
    )
    resolved_materials = [
        material
        for material in bpy.data.materials
        if material.get("bc2_material_status") == "resolved material graph"
    ]
    base_color_graphs = sum(
        any(
            node.type == "BSDF_PRINCIPLED"
            and node.inputs["Base Color"].is_linked
            for node in material.node_tree.nodes
        )
        for material in resolved_materials
    )
    decoded_colors = sum(
        material.get("bc2_color_model") == "decoded pixel shader"
        for material in resolved_materials
    )
    if expected["level"] == "MP_001" and decoded_colors < 380:
        raise AssertionError(
            "Expected at least 380 colors decoded from pixel shaders, got "
            f"{decoded_colors}"
        )
    if expected["level"] == "MP_001" and base_color_graphs < 395:
        raise AssertionError(
            "Expected at least 395 resolved Base Color graphs, got "
            f"{base_color_graphs}"
        )

    targets = {}
    for enumeration in (4419, 4808, 5777):
        target = next(
            (
                obj
                for obj in placements
                if obj.get("bc2_enumeration") == enumeration
            ),
            None,
        )
        if target is None:
            raise AssertionError(
                f"Placement enumeration {enumeration} is missing"
            )
        transform = target["bc2_transform"]
        expected_location = Vector(
            (transform[12], -transform[14], transform[13])
        )
        if (target.location - expected_location).length > 1e-4:
            raise AssertionError(
                f"Placement {enumeration} uses a reflected translation"
            )
        determinant = target.matrix_world.to_3x3().determinant()
        if determinant <= 0.0:
            raise AssertionError(
                f"Placement {enumeration} is reflected: {determinant}"
            )
        height = terrain_height(target.location.x, target.location.y)
        if height is None or abs(target.location.z - height) >= 1.0:
            raise AssertionError(
                f"Placement {enumeration} misses terrain: "
                f"object={target.location.z:.3f}, terrain={height}"
            )
        targets[enumeration] = {
            "name": target.name,
            "location": tuple(round(value, 4) for value in target.location),
            "terrain_offset": round(target.location.z - height, 4),
            "determinant": round(determinant, 6),
        }

    expected_silo_offsets = {
        4419: (28, 36, 32, 24),
        4808: (28, 24, 32, 36),
    }
    for enumeration, expected_offsets in expected_silo_offsets.items():
        target = next(
            obj
            for obj in placements
            if obj.get("bc2_enumeration") == enumeration
        )
        uv_offsets = json.loads(
            target.data.get("bc2_uv_offsets", "[]")
        )
        if not uv_offsets or any(
            tuple(offsets) != expected_offsets
            for offsets in uv_offsets
        ):
            raise AssertionError(
                f"Placement {enumeration} has incorrect UV offsets: "
                f"{uv_offsets}"
            )
        if [layer.name for layer in target.data.uv_layers] != [
            "UVMap",
            "UV1",
            "UV2",
            "UV3",
        ]:
            raise AssertionError(f"Placement {enumeration} is missing UVs")
        decal_bindings = []
        for slot in target.material_slots:
            bindings = json.loads(
                slot.material.get("bc2_texture_bindings", "[]")
            )
            slot_decals = [
                binding
                for binding in bindings
                if "decal_atlas" in binding["path"].casefold()
            ]
            decal_bindings.extend(slot_decals)
            if (
                slot_decals
                and slot.material.get("bc2_color_model")
                != "decoded pixel shader"
            ):
                raise AssertionError(
                    f"Placement {enumeration} samples its decal atlas "
                    "as primary color"
                )
        if not decal_bindings or any(
            binding["role"] != "DECAL"
            for binding in decal_bindings
        ):
            raise AssertionError(
                f"Placement {enumeration} misclassifies its decal atlas"
            )

    reported = {
        4497: {
            "offsets": (36, 44, 40, 32),
            "routes": {
                "shipsystem_aftfront_oc_rgb": "UVMap",
                "dt_rust_001": "UV1",
                "dt_dirt_002": "UV1",
            },
        },
        4275: {
            "offsets": (28, 36, 32, 24),
            "minimum_detail_span": 20.0,
            "routes": {
                "harbour_ocrgb": "UVMap",
                "dt_concretereinforced": "UV1",
                "dt_concreterough": "UV1",
                "dt_concreteedgecracks": "UV2",
            },
            "sizes": {
                "harbour_ocrgb": (512, 512),
                "dt_concretereinforced": (256, 256),
            },
        },
        3707: {
            "offsets": (24, 28, 32, 40),
            "routes": {
                "truck_c": "UV1",
                "dirtmaskrgb": "UV2",
            },
            "sizes": {"truck_c": (1024, 1024)},
        },
        6139: {
            "offsets": (28, 24, 32, 36),
            "minimum_detail_span": 5.0,
            "detail_layer": "UV3",
            "routes": {
                "pilebricks_t02v01_ocrgb": "UVMap",
                "dt_largebrick_001": "UV3",
                "nm_largebrick_001": "UV3",
            },
            "sizes": {
                "pilebricks_t02v01_ocrgb": (128, 128),
                "dt_largebrick_001": (256, 256),
            },
        },
        2220: {
            "offsets": (28, 24, 32, 36),
            "minimum_detail_span": 2.0,
            "detail_layer": "UV3",
            "routes": {
                "dt_wirefence_001": "UV3",
                "dt_razorwire": "UV3",
            },
            "scales": {
                "dt_wirefence_001": (15.0, 15.0),
                "dt_razorwire": (10.0, 10.0),
            },
            "sizes": {
                "dt_wirefence_001": (256, 256),
                "dt_razorwire": (128, 128),
            },
        },
    }
    for enumeration, requirement in reported.items():
        target = next(
            (
                obj
                for obj in placements
                if obj.get("bc2_enumeration") == enumeration
            ),
            None,
        )
        if target is None:
            raise AssertionError(
                f"Reported placement enumeration {enumeration} is missing"
            )
        uv_offsets = json.loads(
            target.data.get("bc2_uv_offsets", "[]")
        )
        expected_offsets = requirement["offsets"]
        if not uv_offsets or any(
            tuple(offsets) != expected_offsets
            for offsets in uv_offsets
        ):
            raise AssertionError(
                f"Placement {enumeration} has incorrect declared UVs: "
                f"{uv_offsets}"
            )
        minimum_span = requirement.get("minimum_detail_span")
        if minimum_span is not None:
            detail_layer_name = requirement.get(
                "detail_layer",
                "UV1",
            )
            detail_layer = target.data.uv_layers.get(detail_layer_name)
            if detail_layer is None:
                raise AssertionError(
                    f"Placement {enumeration} is missing detail "
                    f"{detail_layer_name}"
                )
            coordinates = [
                coordinate
                for value in detail_layer.data
                for coordinate in value.uv
            ]
            span = max(coordinates) - min(coordinates)
            if span < minimum_span:
                raise AssertionError(
                    f"Placement {enumeration} detail UV span is too small: "
                    f"{span:.3f}"
                )
        observed_routes = collections.defaultdict(set)
        observed_scales = collections.defaultdict(set)
        observed_sizes = collections.defaultdict(set)
        for slot in target.material_slots:
            material = slot.material
            shader = next(
                (
                    node
                    for node in material.node_tree.nodes
                    if node.type == "BSDF_PRINCIPLED"
                ),
                None,
            )
            if shader is None or not shader.inputs["Base Color"].is_linked:
                raise AssertionError(
                    f"Placement {enumeration} has an unlit material"
                )
            for node in material.node_tree.nodes:
                if node.type != "TEX_IMAGE" or node.image is None:
                    continue
                stem = PurePosixPath(
                    node.image["bc2_asset_path"]
                ).name.casefold().removesuffix(".res")
                if not any(output.is_linked for output in node.outputs):
                    continue
                observed_routes[stem] |= uv_maps_of(node)
                observed_scales[stem].add(uv_scale_of(node))
                observed_sizes[stem].add(tuple(node.image.size))
        for stem, uv_map in requirement["routes"].items():
            if uv_map not in observed_routes.get(stem, set()):
                raise AssertionError(
                    f"Placement {enumeration} routes {stem} through "
                    f"{observed_routes.get(stem)!r}, expected {uv_map}"
                )
        for stem, scale in requirement.get("scales", {}).items():
            if scale not in observed_scales.get(stem, set()):
                raise AssertionError(
                    f"Placement {enumeration} scales {stem} by "
                    f"{observed_scales.get(stem)}, expected {scale}"
                )
        for stem, size in requirement.get("sizes", {}).items():
            if size not in observed_sizes.get(stem, set()):
                raise AssertionError(
                    f"Placement {enumeration} loaded {stem} at "
                    f"{observed_sizes.get(stem)}, expected full size {size}"
                )

    small_factory = next(
        obj
        for obj in placements
        if obj.get("bc2_enumeration") == 5777
    )
    factory_assignments = json.loads(
        small_factory.data["bc2_surface_assignments"]
    )
    if any(
        assignment["match"] == "unresolved"
        for assignment in factory_assignments
    ):
        raise AssertionError(
            "SmallFactory sparse override left unresolved surfaces"
        )

    placement_extents = [
        max(
            maximum - minimum
            for minimum, maximum in world_bounds((obj,))
        )
        for obj in placements
    ]
    largest_placement_extent = max(placement_extents)
    if largest_placement_extent > 4_000.0:
        raise AssertionError(
            "A placement has implausible decoded bounds: "
            f"{largest_placement_extent:.3f}"
        )

    shader_key_matches = collections.Counter(
        material.get("bc2_shader_key_match", "<none>")
        for material in bpy.data.materials
    )
    return {
        "placements": len(placements),
        "linked_meshes": len(unique_meshes),
        "heightfields": int(root["bc2_heightfield_count"]),
        "images": len(source_images),
        "collection_counts": collection_counts,
        "diagnostic_counts": dict(diagnostic_counts),
        "surface_matches": dict(surface_matches),
        "material_status": dict(material_status),
        "base_color_graphs": base_color_graphs,
        "largest_placement_extent": largest_placement_extent,
        "shader_key_matches": dict(shader_key_matches),
        "terrain_bounds": terrain_bounds,
        "median_forest_contact": median_forest_contact,
        "water_bounds": water_bounds,
        "targets": targets,
    }


def main():
    args = _arguments()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    level_name = args.level.strip().upper()
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    session = OperatorSession(args.cache)
    results = []
    try:
        status = session.open(args.source)
        if "failed" in status:
            raise RuntimeError(f"Source scan: {status}")
        session.options(
            terrain_resolution=args.terrain_resolution,
            material_mode="PLACEHOLDER" if args.no_materials else "FULL",
            destruction_state=args.destruction_state,
            create_diagnostics=True,
        )
        is_pc = session.settings.source_kind in PC_SOURCE_KINDS

        # Keep what the operator resolved and created for the checks below.
        create_level_scene = session.addon._create_level_scene

        def record(context, repository, level_scene, *args):
            result = create_level_scene(
                context, repository, level_scene, *args
            )
            results.append((level_scene, result))
            return result

        with patch.object(session.addon, "_create_level_scene", record):
            imported = session.import_map(level_name)
        print(imported.status, flush=True)
        ((level_scene, result),) = results
        _validate_resolved_model(level_scene)
        summary = result["summary"]
        root_name = result["root"].name
        bpy.context.scene["bc2_level"] = level_name
        bpy.context.scene["bc2_import_summary"] = json.dumps(
            summary,
            separators=(",", ":"),
        )
        if args.pack_images:
            bpy.ops.file.pack_all()
        bpy.ops.wm.save_as_mainfile(filepath=str(output), check_existing=False)
    finally:
        session.close()

    bpy.ops.wm.open_mainfile(filepath=str(output), load_ui=False)
    saved = (
        _validate_saved_scene(root_name, summary)
        if level_name == "MP_001" and args.destruction_state == "INTACT"
        else _validate_pc_saved_scene(
            root_name,
            summary,
            expect_source_materials=not args.no_materials,
        )
        if is_pc
        else _validate_bf1943_saved_scene(
            root_name,
            summary,
            expect_source_materials=not args.no_materials,
        )
    )
    elapsed = time.perf_counter() - started
    print(
        "PASS "
        + json.dumps(
            {
                "output": str(output),
                "elapsed_seconds": round(elapsed, 3),
                "summary": summary,
                "saved": saved,
            },
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)
