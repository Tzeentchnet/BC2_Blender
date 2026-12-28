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
from types import SimpleNamespace

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bc2_frostbite_importer import blender_addon
from bc2_frostbite_importer.core.level import (
    LevelResolver,
    index_level_archives,
)
from bc2_frostbite_importer.core.repository import AssetRepository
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


def _progress(prefix):
    last = [-1]

    def report(current, total, label):
        percentage = int(current / max(1, total) * 100)
        if percentage != last[0]:
            print(f"{prefix} {percentage:3d}% {label}", flush=True)
            last[0] = percentage

    return report


def _scene_progress(fraction, label):
    print(f"CREATE {fraction * 100:5.1f}% {label}", flush=True)


def _resolve_progress(fraction, label):
    print(f"RESOLVE {fraction * 100:5.1f}% {label}", flush=True)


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
        numpy_module = blender_addon._np
        if numpy_module is None:
            raise AssertionError(
                "NumPy is required for BF1943 terrain continuity validation"
            )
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
            coordinates = numpy_module.empty(
                vertex_count * 3,
                dtype=numpy_module.float32,
            )
            obj.data.vertices.foreach_get("co", coordinates)
            heights = coordinates[2::3].reshape(side, side)
            height_min = min(height_min, float(heights.min()))
            height_max = max(height_max, float(heights.max()))
            adjacent_differences.extend(
                (
                    numpy_module.abs(
                        numpy_module.diff(heights, axis=0)
                    ).reshape(-1),
                    numpy_module.abs(
                        numpy_module.diff(heights, axis=1)
                    ).reshape(-1),
                )
            )
        terrain_height_span = height_max - height_min
        terrain_neighbor_p95 = float(
            numpy_module.percentile(
                numpy_module.concatenate(adjacent_differences),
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
    if diagnostic_counts["unsupported_xbox_shader_bytecode"] != 1:
        raise AssertionError(
            "BF1943 map import did not preserve the explicit unsupported "
            "Xbox shader-bytecode diagnostic"
        )
    unexpected_codes = set(diagnostic_counts) - {
        "missing_surface_shaders",
        "missing_shader_key",
        "non_visual_reference",
        "texture_import_failed",
        "unresolved_subset_surface",
        "unsupported_xbox_shader_bytecode",
        "unsupported_terrain_visual_decals",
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
        expected_evidence = {
            "CORAL_SEA": (71, 90),
            "IWO_JIMA_S": (263, 206),
        }.get(expected["level"])
        if expected_evidence is not None:
            observed_evidence = (
                int(expected["materials"]),
                source_images,
            )
            if observed_evidence != expected_evidence:
                raise AssertionError(
                    "BF1943 source-material evidence changed: "
                    f"{observed_evidence}, expected {expected_evidence}"
                )
        if expected["level"] == "CORAL_SEA":
            if material_status["resolved bindings without color graph"]:
                raise AssertionError(
                    "Coral Sea retained source bindings without a color "
                    "graph"
                )
            placements_by_enumeration = {
                int(obj["bc2_enumeration"]): obj
                for obj in placements
                if "bc2_enumeration" in obj
            }

            def binding_rows(obj):
                return [
                    (material, binding)
                    for material in obj.data.materials
                    if material is not None
                    for binding in json.loads(
                        material.get("bc2_texture_bindings", "[]")
                    )
                ]

            carrier = placements_by_enumeration[2553]
            carrier_rows = binding_rows(carrier)
            if any(
                material.get("bc2_material_status")
                != "resolved verified BF1943 carrier graph"
                for material in carrier.data.materials
            ):
                raise AssertionError(
                    "Coral Sea carrier retained a fallback material"
                )
            if any(
                not any(
                    binding["role"] == "COLOR"
                    and binding["path"].casefold().endswith(
                        ("/hull_metal_02", "/wood")
                    )
                    for material, binding in carrier_rows
                    if material == carrier_material
                )
                for carrier_material in carrier.data.materials
            ):
                raise AssertionError(
                    "A Coral Sea carrier surface has no source color"
                )
            carrier_expected_roles = {
                "colorpick": "PALETTE",
                "combinedaos": "OCCLUSION",
                "_ao_": "OCCLUSION",
                "_gm": "MASK",
            }
            for path_fragment, role in carrier_expected_roles.items():
                matching_roles = [
                    binding["role"]
                    for _, binding in carrier_rows
                    if path_fragment in binding["path"].casefold()
                ]
                if not matching_roles or any(
                    observed_role != role
                    for observed_role in matching_roles
                ):
                    raise AssertionError(
                        "Coral Sea carrier role mismatch for "
                        f"{path_fragment}: {matching_roles}"
                    )
            high_binding_roles = [
                binding["role"]
                for _, binding in carrier_rows
                if int(binding["index"]) >= 256
            ]
            if not high_binding_roles or any(
                role != "ENVIRONMENT" for role in high_binding_roles
            ):
                raise AssertionError(
                    "Coral Sea carrier high bindings are not environments: "
                    f"{high_binding_roles}"
                )
            all_carrier_materials = {
                material.as_pointer(): material
                for obj in placements
                for material in obj.data.materials
                if material is not None
                and "/aircraftcarrier/" in str(
                    material.get("bc2_shader_key", "")
                ).casefold()
            }
            if len(all_carrier_materials) != 14:
                raise AssertionError(
                    "Unexpected Coral Sea carrier material count: "
                    f"{len(all_carrier_materials)}"
                )
            expected_carrier_ao_channels = {
                "japa": "Blue",
                "japb": "Color",
                "japc": "Color",
                "japd": "Blue",
                "jape": "Green",
                "japf": "Green",
                "japg": "Green",
                "usa": "Alpha",
                "usb": "Alpha",
                "usc": "Alpha",
                "usd": "Alpha",
                "use": "Red",
                "usf": "Red",
                "usg": "Red",
            }
            for carrier_material in all_carrier_materials.values():
                texture_nodes = {
                    int(node["bc2_binding_index"]): node
                    for node in carrier_material.node_tree.nodes
                    if node.type == "TEX_IMAGE"
                    and "bc2_binding_index" in node
                }
                bindings = json.loads(
                    carrier_material["bc2_texture_bindings"]
                )
                for binding in bindings:
                    # The sky cube map is RGBA16F, which is not decoded on
                    # Xbox, so an environment binding has no texture node.
                    if binding["role"] == "ENVIRONMENT":
                        continue
                    binding_index = int(binding["index"])
                    stem = PurePosixPath(
                        binding["path"]
                    ).name.casefold()
                    expected_uv_map = (
                        "UV1"
                        if binding["role"] == "OCCLUSION"
                        else (
                            "UV2"
                            if binding["role"] == "PALETTE"
                            else "UVMap"
                        )
                    )
                    node = texture_nodes.get(binding_index)
                    if (
                        node is None
                        or node.get("bc2_uv_map") != expected_uv_map
                    ):
                        raise AssertionError(
                            "Coral Sea carrier binding "
                            f"t{binding_index} did not use "
                            f"{expected_uv_map}: "
                            f"{carrier_material.name}"
                        )
                if carrier_material.node_tree.nodes.get(
                    "BC2 color x source palette"
                ) is None:
                    raise AssertionError(
                        "Coral Sea carrier omitted source palette: "
                        f"{carrier_material.name}"
                    )
                surface_name = "".join(
                    character
                    for character in str(
                        carrier_material["bc2_surface_name"]
                    ).casefold()
                    if character.isalnum()
                )
                expected_channel = expected_carrier_ao_channels.get(
                    surface_name
                )
                occlusion_binding = next(
                    binding
                    for binding in bindings
                    if binding["role"] == "OCCLUSION"
                )
                occlusion_node = texture_nodes[
                    int(occlusion_binding["index"])
                ]
                if (
                    expected_channel is None
                    or occlusion_node.get("bc2_occlusion_channel")
                    != expected_channel
                    or carrier_material.get("bc2_material_family")
                    != "BF1943 aircraft carrier"
                ):
                    raise AssertionError(
                        "Coral Sea carrier AO channel mismatch: "
                        f"{carrier_material.name}, expected "
                        f"{expected_channel}"
                    )
                shader_variant = json.loads(
                    carrier_material["bc2_shader_variant"]
                )
                if shader_variant["layout_uv_offsets"] != [24, 28, 32]:
                    raise AssertionError(
                        "Coral Sea carrier shader declaration changed: "
                        f"{shader_variant}"
                    )
            carrier_meshes = {
                obj.data.as_pointer(): obj.data
                for obj in placements
                if any(
                    material is not None
                    and "/aircraftcarrier/" in str(
                        material.get("bc2_shader_key", "")
                    ).casefold()
                    for material in obj.data.materials
                )
            }
            for carrier_mesh in carrier_meshes.values():
                if any(
                    tuple(offsets) != (24, 28, 32)
                    for offsets in json.loads(
                        carrier_mesh["bc2_uv_offsets"]
                    )
                ):
                    raise AssertionError(
                        "Coral Sea carrier did not retain byte-24/28/32 UVs"
                    )

            wake = placements_by_enumeration[2522]
            wake_material = wake.data.materials[0]
            wake_materials = {
                material.as_pointer(): material
                for obj in placements
                for material in obj.data.materials
                if material is not None
                and "/wakes/" in str(
                    material.get("bc2_shader_key", "")
                ).casefold()
            }
            wake_placements = [
                obj
                for obj in placements
                if any(
                    material is not None
                    and material.as_pointer() in wake_materials
                    for material in obj.data.materials
                )
            ]
            if (
                len(wake_materials) != 2
                or len(wake_placements) != 40
                or wake_material.as_pointer() not in wake_materials
            ):
                raise AssertionError(
                    "Coral Sea shoreline-wake coverage changed: "
                    f"{len(wake_materials)} materials, "
                    f"{len(wake_placements)} placements"
                )
            expected_wake_roles = {
                0: "COLOR",
                1: "NOISE",
                2: "MASK",
            }
            for source_wake_material in wake_materials.values():
                bindings = json.loads(
                    source_wake_material["bc2_texture_bindings"]
                )
                observed_roles = {
                    int(binding["index"]): binding["role"]
                    for binding in bindings
                }
                if observed_roles != expected_wake_roles:
                    raise AssertionError(
                        "Coral Sea shoreline-wake roles changed: "
                        f"{observed_roles}"
                    )
                texture_nodes = {
                    int(node["bc2_binding_index"]): node
                    for node in source_wake_material.node_tree.nodes
                    if node.type == "TEX_IMAGE"
                    and "bc2_binding_index" in node
                }
                if (
                    not source_wake_material.name.startswith(
                        "BC2 Shoreline Wake"
                    )
                    or source_wake_material.get("bc2_material_status")
                    != "resolved heuristic BF1943 shoreline wake graph"
                    or source_wake_material.get("bc2_material_family")
                    != "BF1943 shoreline wake"
                    or source_wake_material.surface_render_method
                    != "DITHERED"
                    or texture_nodes[0].get("bc2_uv_map") != "UV1"
                    or texture_nodes[2].get("bc2_uv_map") != "UVMap"
                ):
                    raise AssertionError(
                        "Coral Sea shoreline-wake graph or routing is "
                        "incomplete"
                    )
                wake_principled = next(
                    node
                    for node in source_wake_material.node_tree.nodes
                    if node.type == "BSDF_PRINCIPLED"
                )
                source_nodes = {
                    link.to_socket.name: link.from_node.name
                    for link in source_wake_material.node_tree.links
                    if link.to_node == wake_principled
                    and link.to_socket.name in {"Base Color", "Alpha"}
                }
                if source_nodes != {
                    "Base Color": "BC2 shoreline wake color",
                    "Alpha": "BC2 shoreline wake opacity",
                }:
                    raise AssertionError(
                        "Coral Sea shoreline-wake Principled links changed: "
                        f"{source_nodes}"
                    )

            jetty = placements_by_enumeration[3011]
            if any(
                material.get("bc2_material_status")
                != "resolved material graph"
                for material in jetty.data.materials
            ) or any(
                not any(
                    binding["role"] == "COLOR"
                    and binding["path"].casefold().endswith("_df")
                    for material, binding in binding_rows(jetty)
                    if material == jetty_material
                )
                for jetty_material in jetty.data.materials
            ):
                raise AssertionError(
                    "Coral Sea jetty diffuse materials are incomplete"
                )

            skydome = placements_by_enumeration[2546]
            skydome_material = skydome.data.materials[0]
            principled = next(
                node
                for node in skydome_material.node_tree.nodes
                if node.type == "BSDF_PRINCIPLED"
            )
            base_color_source = next(
                link.from_node
                for link in skydome_material.node_tree.links
                if link.to_node == principled
                and link.to_socket.name == "Base Color"
            )
            if not str(
                base_color_source.get("bc2_asset_path", "")
            ).casefold().endswith(
                "objects/beach_objects/skydome/textures/sky_cs"
            ):
                raise AssertionError(
                    "Coral Sea skydome did not select sky_CS as Base Color"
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
            "source alpha test on A": 16,
            "source alpha test on R": 1,
            "source alpha test without a texture channel; kept opaque": 5,
            "unresolved source coverage; kept opaque": 5,
        },
        "diagnostics": {
            "missing_shader_reference": 1,
            "non_visual_reference": 3,
            "object_shader_unsupported": 17,
            "shader_alpha_unresolved": 5,
            "shader_uv_route_unavailable": 6,
            "shader_uv_transform_unsupported": 158,
        },
        "heightfields": 1,
        "images": 208,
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
            "source alpha test on A": 28,
            "source alpha test on G": 3,
            "source alpha test without a texture channel; kept opaque": 10,
            "unresolved source coverage; kept opaque": 8,
        },
        "diagnostics": {
            "non_visual_reference": 2,
            "object_shader_unsupported": 18,
            "shader_alpha_unresolved": 8,
            "shader_uv_route_unavailable": 4,
            "shader_uv_transform_unsupported": 185,
        },
        "heightfields": 13,
        "images": 207,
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
            "source alpha test on A": 26,
            "source alpha test on G": 3,
            "source alpha test without a texture channel; kept opaque": 8,
            "source blend on A": 3,
            "unresolved source coverage; kept opaque": 18,
        },
        "diagnostics": {
            "non_visual_reference": 27,
            "object_shader_unsupported": 17,
            "shader_alpha_unresolved": 18,
            "shader_uv_route_unavailable": 5,
            "shader_uv_transform_unsupported": 173,
        },
        "heightfields": 37,
        "images": 212,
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
        "object_shader_unsupported",
        "shader_alpha_unresolved",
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
            "object_shader_unsupported": 19,
            "shader_alpha_unresolved": 8,
            "shader_uv_transform_unsupported": 176,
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
            if slot_decals and not slot.material.get(
                "bc2_color_model",
                "",
            ).startswith(("OcRGB-controlled", "decoded pixel shader")):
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
                if node.type != "TEX_IMAGE" or "bc2_asset_path" not in node:
                    continue
                stem = PurePosixPath(
                    node["bc2_asset_path"]
                ).name.casefold().removesuffix(".res")
                observed_routes[stem].add(node.get("bc2_uv_map"))
                observed_scales[stem].add(
                    tuple(node.get("bc2_uv_scale", ()))
                )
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
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=1.0,
        flip_v=True,
        include_z_only=False,
        terrain_resolution=args.terrain_resolution,
        material_mode=("PLACEHOLDER" if args.no_materials else "FULL"),
        composite_visibility="DEFAULT_STATE",
        destruction_state=args.destruction_state,
        create_diagnostics=True,
    )

    started = time.perf_counter()
    repository = AssetRepository(args.source, args.cache)
    try:
        if repository.needs_scan():
            failures = repository.scan(_progress("SCAN"))
            if failures:
                raise RuntimeError(f"Disc scan had {len(failures)} failure(s)")
        archives = index_level_archives(
            repository,
            level_name,
            _progress("INDEX"),
        )
        print("RESOLVE placement graph", flush=True)
        is_pc = repository.kind in PC_SOURCE_KINDS
        level_scene = LevelResolver(
            repository,
            level_name,
            archives,
        ).resolve(_resolve_progress)
        _validate_resolved_model(level_scene)
        result = blender_addon._create_level_scene(
            bpy.context,
            repository,
            level_scene,
            archives,
            settings,
            _scene_progress,
        )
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
        repository.close()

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
