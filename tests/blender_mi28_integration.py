# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

import bpy


sys.path.insert(0, str(Path(__file__).resolve().parent))

from blender_operators import (
    OperatorSession,
    decoded_problems,
    mesh_objects_in,
    sampled_textures,
)


ARCHIVE_PATH = "Dist/win32/levels/mp_005/level-00.fbrb"
ASSEMBLY_PATH = "Objects/Vehicles/Air/Mi28/Mi28.dbx"
MESH_DATA_PATH = (
    "Objects/Vehicles/Air/Mi28/Mi28_Mesh_lod0_data.res"
)
EXPECTED_PARTS = 24
EXPECTED_OBJECTS = 44
EXPECTED_TRIANGLES = 21_032
EXPECTED_UV_OFFSETS = [24, 28, 36, 40]


def _arguments():
    values = sys.argv
    values = values[values.index("--") + 1 :] if "--" in values else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--iso", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--installed", action="store_true")
    return parser.parse_args(values)


def _degenerate_uv_triangles(obj, layer_name):
    layer = obj.data.uv_layers.get(layer_name)
    if layer is None:
        raise AssertionError(
            f"{obj.name} is missing UV layer {layer_name}"
        )
    values = [tuple(item.uv) for item in layer.data]
    count = 0
    for polygon in obj.data.polygons:
        if len(polygon.loop_indices) != 3:
            continue
        first, second, third = (
            values[index]
            for index in polygon.loop_indices
        )
        area = abs(
            (second[0] - first[0]) * (third[1] - first[1])
            - (second[1] - first[1]) * (third[0] - first[0])
        ) * 0.5
        if area < 1e-10:
            count += 1
    return count


def main():
    arguments = _arguments()
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    session = OperatorSession(arguments.cache, installed=arguments.installed)
    try:
        session.open(arguments.iso, ARCHIVE_PATH)
        session.options(create_diagnostics=True)
        repository = session.repository

        mesh_asset = repository.catalog.find_asset(
            MESH_DATA_PATH,
            (ARCHIVE_PATH,),
        )
        if mesh_asset is None:
            raise AssertionError(
                f"MI28 LOD0 MeshData is missing: {MESH_DATA_PATH}"
            )
        _, mesh_raw = repository.read_asset(
            int(mesh_asset["id"]),
            max_size=1 << 30,
        )
        parsed = session.core("mesh").parse_meshdata(mesh_raw, mesh_asset["platform"])
        if parsed.mesh_type != 2 or len(parsed.subsets) != 10:
            raise AssertionError("MI28 composite LOD0 structure changed")
        if any(
            list(subset.uv_offsets) != EXPECTED_UV_OFFSETS
            for subset in parsed.subsets
        ):
            raise AssertionError(
                "MI28 stride-48 shader coordinates are incorrect: "
                f"{[subset.uv_offsets for subset in parsed.subsets]}"
            )
        if {
            subset.part_index_offset
            for subset in parsed.subsets
            if subset.part_index_offset is not None
        } != {32}:
            raise AssertionError(
                "MI28 composite part selector is not byte 32"
            )

        assembly_asset = repository.catalog.find_asset(
            ASSEMBLY_PATH,
            (ARCHIVE_PATH,),
        )
        if assembly_asset is None:
            raise AssertionError(
                f"MI28 assembly is missing: {ASSEMBLY_PATH}"
            )
        _, assembly_raw = repository.read_asset(
            int(assembly_asset["id"]),
            max_size=256 << 20,
        )
        assembly = session.core("assembly").modular_assembly(
            session.core("dbx").parse_dbx(assembly_raw),
            ASSEMBLY_PATH,
        )
        if (
            assembly is None
            or assembly.kind != "VEHICLE"
            or len(assembly.parts) != EXPECTED_PARTS
        ):
            raise AssertionError("MI28 modular assembly was not resolved")

        imported = session.import_asset(ASSEMBLY_PATH, ARCHIVE_PATH)
        if imported.armature_objects:
            raise AssertionError("MI28 import invented an armature")
        objects = mesh_objects_in(imported.only("components"))
        if (
            len(objects) != EXPECTED_OBJECTS
            or sum(len(obj.data.polygons) for obj in objects)
            != EXPECTED_TRIANGLES
        ):
            raise AssertionError(
                "MI28 imported topology does not match retail LOD0"
            )
        if imported.only("root_collections")["bc2_diagnostic_count"]:
            raise AssertionError("MI28 import produced material diagnostics")

        windshield = next(
            (
                obj
                for obj in objects
                if obj.get("bc2_source_subset")
                == "lod0_Windshields_Glass"
            ),
            None,
        )
        if (
            windshield is None
            or windshield.get("bc2_part_name") != "Windshields"
            or len(windshield.data.vertices) != 36
            or len(windshield.data.polygons) != 20
            or list(windshield.data.uv_layers.keys())
            != ["UVMap", "UV1", "UV2", "UV3"]
            or json.loads(windshield.data["bc2_uv_offsets"])
            != EXPECTED_UV_OFFSETS
            or _degenerate_uv_triangles(windshield, "UVMap")
            or _degenerate_uv_triangles(windshield, "UV1")
        ):
            raise AssertionError(
                "MI28 windshield geometry or UV channels are incorrect"
            )

        materials = {
            material.name: material
            for obj in objects
            for material in obj.data.materials
        }
        main = materials.get("BC2 Main")
        main_metal = materials.get("BC2 MainMetal")
        glass = materials.get("BC2 Glass")
        if main is None or main_metal is None or glass is None:
            raise AssertionError("MI28 verified materials are missing")
        expected_textures = {
            "mi28havoc_n": {("UVMap", (1.0, 1.0))},
            "mi28havoc_d": {("UVMap", (1.0, 1.0))},
            "mi28havoc_c": {("UV1", (1.0, 1.0))},
            "symbols_rus": {("UV2", (1.0, 1.0))},
            "dirtmaskrgb": {("UV3", (1.0, 1.0))},
        }
        for material, repeats in ((main, 10.0), (main_metal, 20.0)):
            found = sampled_textures(material)
            if found != expected_textures | {
                "msk_generic": {("UV1", (repeats, repeats))}
            }:
                raise AssertionError(
                    f"{material.name} samples its textures as {found}"
                )

        problems = {
            name: found
            for name, material, options in (
                ("Main", main, {}),
                ("MainMetal", main_metal, {}),
                ("Glass", glass, {"glass": True, "normal": False}),
            )
            if (found := decoded_problems(material, **options))
        }
        if problems:
            raise AssertionError(f"MI28 shaders are not used: {problems}")

        bpy.ops.wm.save_as_mainfile(filepath=str(output))
        bpy.ops.wm.open_mainfile(filepath=str(output))
        reopened_windshield = bpy.data.objects.get(
            "06_lod0_Windshields_Glass"
        )
        reopened_glass = bpy.data.materials.get("BC2 Glass")
        if (
            reopened_windshield is None
            or json.loads(
                reopened_windshield.data["bc2_uv_offsets"]
            )
            != EXPECTED_UV_OFFSETS
            or decoded_problems(reopened_glass, glass=True, normal=False)
        ):
            raise AssertionError(
                "Saved scene lost MI28 UV or glass metadata"
            )

        metrics = {
            "objects": len(objects),
            "parts": len(assembly.parts),
            "triangles": EXPECTED_TRIANGLES,
            "uv_offsets": EXPECTED_UV_OFFSETS,
            "windshield_vertices": len(
                reopened_windshield.data.vertices
            ),
            "windshield_triangles": len(
                reopened_windshield.data.polygons
            ),
            "output": str(output),
        }
        print("MI28_INTEGRATION " + json.dumps(metrics, sort_keys=True))
    finally:
        session.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)
