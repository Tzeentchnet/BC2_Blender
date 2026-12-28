# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import traceback
from pathlib import Path

import bpy


sys.path.insert(0, str(Path(__file__).resolve().parent))

from blender_operators import OperatorSession, mesh_objects_in

from bc2_frostbite_importer import blender_addon
from bc2_frostbite_importer.core.granny import parse_granny_animation


ARCHIVE_PATH = "Dist/win32/levels/mp_common/level-00.fbrb"
ASSEMBLY_PATH = "Objects/Soldiers/US/Assault.dbx"
BODY_PATH = "Characters/US/US_Models/US_01_Body_Mesh.res"
ANIMATION_PATHS = (
    "Characters/Animations/BSet_Rif/3P/StandIdle.res",
    "Characters/Animations/BSet_Rif/3P/RunForward.res",
)


def _arguments():
    values = sys.argv
    values = values[values.index("--") + 1 :] if "--" in values else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--iso", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--output", required=True)
    return parser.parse_args(values)


def _matrix_error(first, second):
    return max(
        abs(first[row][column] - second[row][column])
        for row in range(4)
        for column in range(4)
    )


def _expected_pose_matrices(skeleton, animation, time, settings):
    tracks = {track.name: track for track in animation.tracks}
    matrices = []
    for bone in skeleton.bones:
        track = tracks.get(bone.name)
        if track is None:
            local = blender_addon._source_transform_matrix(
                bone.translation,
                bone.rotation,
                bone.scale_shear,
            )
        else:
            local = blender_addon._source_transform_matrix(
                track.translation.evaluate(time),
                track.rotation_at(time),
                track.scale_shear.evaluate(time),
            )
        local = blender_addon._convert_skeleton_matrix(local, settings)
        if bone.parent_index < 0:
            matrices.append(local)
        else:
            matrices.append(matrices[bone.parent_index] @ local)
    return matrices


def _validate_pose_samples(
    armature,
    skeleton,
    animation,
    action,
    settings,
):
    armature.animation_data.action = action
    interval_count = round(animation.duration / animation.time_step)
    sample_indices = sorted({0, interval_count // 2, interval_count})
    maximum_error = 0.0
    for sample_index in sample_indices:
        time = min(
            animation.duration, sample_index * animation.time_step
        )
        bpy.context.scene.frame_set(sample_index + 1)
        bpy.context.view_layer.update()
        expected = _expected_pose_matrices(
            skeleton, animation, time, settings
        )
        for index, bone in enumerate(skeleton.bones):
            error = _matrix_error(
                armature.pose.bones[bone.name].matrix,
                expected[index],
            )
            maximum_error = max(maximum_error, error)
    if maximum_error >= 2e-4:
        raise AssertionError(
            f"{animation.name} pose matrix error is {maximum_error}"
        )
    return maximum_error


def _evaluated_bounds(obj):
    dependency_graph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(dependency_graph)
    mesh = evaluated.to_mesh()
    try:
        coordinates = [
            component
            for vertex in mesh.vertices
            for component in vertex.co
        ]
        if not coordinates or any(
            not math.isfinite(value) for value in coordinates
        ):
            raise AssertionError(f"{obj.name} has invalid evaluated vertices")
        return min(coordinates), max(coordinates)
    finally:
        evaluated.to_mesh_clear()


def main():
    arguments = _arguments()
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    session = OperatorSession(arguments.cache)
    try:
        session.open(arguments.iso, ARCHIVE_PATH)
        session.options(
            create_diagnostics=True,
            import_related_animations=False,
            match_scene_to_animation=True,
        )
        repository = session.repository
        settings = session.settings

        body_asset = repository.catalog.find_asset(
            BODY_PATH, (ARCHIVE_PATH,)
        )
        if body_asset is None:
            raise AssertionError(f"Body asset is missing: {BODY_PATH}")
        mesh_asset, _ = repository.read_asset(
            int(body_asset["id"]),
            max_size=1 << 30,
            resolve_mesh=True,
        )
        skeleton_asset, skeleton = blender_addon._read_referenced_skeleton(
            repository, body_asset
        )
        imported = session.import_asset(ASSEMBLY_PATH, ARCHIVE_PATH)
        armature = imported.only("armature_objects")
        components_by_role = {
            component["bc2_component_role"]: mesh_objects_in(component)
            for component in imported.components
        }
        if set(components_by_role) != {"BODY", "HEAD", "HEADGEAR"}:
            raise AssertionError(
                "US Assault did not resolve body, head, and headgear modules"
            )
        mesh_objects = components_by_role["BODY"]
        all_mesh_objects = imported.mesh_objects
        if any(
            component.hide_viewport or component.hide_render
            for component in imported.components
        ):
            raise AssertionError("A character component is hidden by default")
        if (
            imported.only("root_collections").get("bc2_assembly_kind")
            != "CHARACTER"
        ):
            raise AssertionError("Character assembly metadata is missing")
        armature.show_in_front = True
        armature.data.display_type = "OCTAHEDRAL"

        if len(skeleton.bones) != 147 or len(armature.data.bones) != 147:
            raise AssertionError("US_01 did not import with 147 source bones")
        if len(mesh_objects) != 13:
            raise AssertionError(
                f"US_01 imported {len(mesh_objects)} subsets instead of 13"
            )
        vertex_count = sum(len(obj.data.vertices) for obj in mesh_objects)
        triangle_count = sum(len(obj.data.polygons) for obj in mesh_objects)
        if (vertex_count, triangle_count) != (10_513, 9_883):
            raise AssertionError(
                f"US_01 topology is {(vertex_count, triangle_count)}"
            )
        if not all(components_by_role.values()):
            raise AssertionError("A linked character component has no meshes")
        for obj in mesh_objects:
            if [layer.name for layer in obj.data.uv_layers] != [
                "UVMap",
                "UV1",
                "UV2",
                "UV3",
            ]:
                raise AssertionError(
                    f"{obj.name} does not expose four source UV channels"
                )
            if json.loads(obj.data["bc2_uv_offsets"]) != [
                40,
                44,
                48,
                52,
            ]:
                raise AssertionError(
                    f"{obj.name} uses incorrect character UV offsets"
                )
        materials = [obj.data.materials[0] for obj in mesh_objects]
        all_materials = [
            obj.data.materials[0]
            for obj in all_mesh_objects
            if obj.data.materials
        ]
        if len(all_materials) != len(all_mesh_objects):
            raise AssertionError(
                "A linked character component has no source material"
            )
        if any(
            not str(
                material.get("bc2_material_status", "")
            ).startswith("resolved ")
            for material in all_materials
        ):
            raise AssertionError(
                "A linked character component has an unresolved material"
            )
        if any(
            material.get("bc2_material_status")
            != "resolved character material graph"
            for material in materials
        ):
            raise AssertionError("US_01 has an unresolved source material")
        if any(
            material.get("bc2_shader_key_match") != "exact"
            for material in materials
        ):
            raise AssertionError("US_01 material keys did not resolve exactly")
        if armature.get("bc2_resolved_material_count") != len(
            all_mesh_objects
        ):
            raise AssertionError(
                "US Assault did not resolve every component material"
            )
        for material in materials:
            shader = next(
                node
                for node in material.node_tree.nodes
                if node.type == "BSDF_PRINCIPLED"
            )
            roles = {
                binding["role"]
                for binding in json.loads(
                    material["bc2_texture_bindings"]
                )
            }
            if not shader.inputs["Base Color"].is_linked:
                raise AssertionError(
                    f"{material.name} has no source Base Color graph"
                )
            if "NORMAL" in roles and not shader.inputs["Normal"].is_linked:
                raise AssertionError(
                    f"{material.name} has no source normal graph"
                )
        arm_material = next(
            material
            for material in materials
            if material.get("bc2_surface_name") == "ArmStandard"
        )
        arm_roles = {
            binding["role"]
            for binding in json.loads(
                arm_material["bc2_texture_bindings"]
            )
        }
        if not {
            "BASE_COLOR",
            "NORMAL",
            "DETAIL_COLOR",
            "DETAIL_NORMAL",
            "CAMO",
            "DIRT_COLOR",
            "DIRT_MASK",
            "OCCLUSION",
        } <= arm_roles:
            raise AssertionError("ArmStandard omitted shader texture roles")
        affected_uv_roles = {
            "LegStandard": {
                "CAMO",
                "DETAIL_COLOR",
                "DETAIL_NORMAL",
                "DIRT_MASK",
            },
            "MOLLE": {
                "DETAIL_COLOR",
                "DETAIL_NORMAL",
                "DIRT_MASK",
            },
            "Pouches": {
                "DETAIL_COLOR",
                "DETAIL_NORMAL",
                "DIRT_MASK",
            },
        }
        for surface_name, expected_roles in affected_uv_roles.items():
            material = next(
                material
                for material in materials
                if material.get("bc2_surface_name") == surface_name
            )
            bindings = json.loads(material["bc2_texture_bindings"])
            roles_by_path = {
                binding["path"].casefold(): binding["role"]
                for binding in bindings
            }
            routed_roles = {
                roles_by_path[node.get("bc2_asset_path", "").casefold()]
                for node in material.node_tree.nodes
                if node.type == "TEX_IMAGE"
                and node.get("bc2_uv_map") == "UV1"
                and node.get("bc2_asset_path", "").casefold()
                in roles_by_path
            }
            if not expected_roles <= routed_roles:
                raise AssertionError(
                    f"{surface_name} did not route collapsed-coordinate "
                    "bindings through UV1"
                )
        source_images = {
            node.image.name: node.image
            for material in all_materials
            for node in material.node_tree.nodes
            if node.type == "TEX_IMAGE" and node.image is not None
        }
        if len(source_images) < 20:
            raise AssertionError(
                f"US_01 loaded only {len(source_images)} source images"
            )
        for image in source_images.values():
            if image.source != "FILE" or not Path(
                bpy.path.abspath(image.filepath)
            ).is_file():
                raise AssertionError(
                    f"{image.name} is not backed by a source DDS file"
                )
        skeleton_names = {bone.name for bone in skeleton.bones}
        for obj in all_mesh_objects:
            if any(
                group.name not in skeleton_names
                for group in obj.vertex_groups
            ):
                raise AssertionError(
                    f"{obj.name} has a non-skeleton vertex group"
                )
            modifiers = [
                modifier
                for modifier in obj.modifiers
                if modifier.type == "ARMATURE"
            ]
            if len(modifiers) != 1 or modifiers[0].object != armature:
                raise AssertionError(f"{obj.name} is not bound to US_01")
        pouches = next(
            obj for obj in mesh_objects if "Pouches" in obj.name
        )
        if len(pouches.vertex_groups) <= 1:
            raise AssertionError(
                "One-influence Pouches vertices ignored their palette indices"
            )

        armature.animation_data_create()
        armature.animation_data.action = None
        bpy.context.scene.frame_set(1)
        bpy.context.view_layer.update()
        rest_error = 0.0
        for obj in all_mesh_objects:
            dependency_graph = bpy.context.evaluated_depsgraph_get()
            evaluated = obj.evaluated_get(dependency_graph)
            evaluated_mesh = evaluated.to_mesh()
            try:
                for source, deformed in zip(
                    obj.data.vertices, evaluated_mesh.vertices
                ):
                    rest_error = max(
                        rest_error, (source.co - deformed.co).length
                    )
            finally:
                evaluated.to_mesh_clear()
        if rest_error >= 1e-5:
            raise AssertionError(
                f"Armature rest pose deforms the body by {rest_error}"
            )

        actions = {}
        pose_errors = {}
        animations = {}
        for animation_path in ANIMATION_PATHS:
            animation_asset = repository.catalog.find_asset(
                animation_path, (ARCHIVE_PATH,)
            )
            if animation_asset is None:
                raise AssertionError(
                    f"Animation asset is missing: {animation_path}"
                )
            asset, raw = repository.read_asset(
                int(animation_asset["id"]), max_size=256 << 20
            )
            animation = parse_granny_animation(
                raw,
                asset["platform"],
                Path(asset["path"]).stem,
                asset["asset_type"],
            )
            clip = session.import_asset(animation_path, ARCHIVE_PATH)
            action = clip.only("actions")
            if (
                clip.armature_objects
                or armature.animation_data.action != action
            ):
                raise AssertionError(
                    f"{animation.name} did not use the imported armature"
                )
            expected_frames = (
                round(animation.duration / animation.time_step) + 1
            )
            if tuple(round(value) for value in action.frame_range) != (
                1,
                expected_frames,
            ):
                raise AssertionError(
                    f"{animation.name} frame range is {tuple(action.frame_range)}"
                )
            actions[animation.name] = action
            animations[animation.name] = animation
            pose_errors[animation.name] = _validate_pose_samples(
                armature,
                skeleton,
                animation,
                action,
                settings,
            )
            _evaluated_bounds(mesh_objects[0])

        if set(actions) != {"StandIdle", "RunForward"}:
            raise AssertionError("Expected StandIdle and RunForward Actions")
        armature.animation_data.action = actions["RunForward"]
        bpy.context.scene.frame_set(10)
        bpy.context.view_layer.update()
        bpy.ops.wm.save_as_mainfile(
            filepath=str(output), check_existing=False
        )

        bpy.ops.wm.open_mainfile(filepath=str(output), load_ui=False)
        reopened_armature = next(
            (
                obj
                for obj in bpy.data.objects
                if obj.type == "ARMATURE"
                and obj.get("bc2_bone_count") == 147
            ),
            None,
        )
        if reopened_armature is None:
            raise AssertionError("Saved scene lost the US_01 armature")
        if not {"StandIdle", "RunForward"} <= {
            action.name for action in bpy.data.actions
        }:
            raise AssertionError("Saved scene lost an imported Action")
        reopened_all_meshes = [
            obj
            for obj in bpy.data.objects
            if obj.type == "MESH"
            and obj.get("bc2_assembly_path") == ASSEMBLY_PATH
        ]
        if len(reopened_all_meshes) != len(all_mesh_objects):
            raise AssertionError(
                "Saved scene lost linked character component meshes"
            )
        if {
            obj.get("bc2_component_role")
            for obj in reopened_all_meshes
        } != {"BODY", "HEAD", "HEADGEAR"}:
            raise AssertionError(
                "Saved scene lost character component metadata"
            )
        reopened_meshes = [
            obj
            for obj in bpy.data.objects
            if obj.type == "MESH"
            and obj.get("bc2_asset_path") == mesh_asset["path"]
        ]
        if len(reopened_meshes) != 13:
            raise AssertionError("Saved scene lost skinned mesh subsets")
        if any(
            not any(
                modifier.type == "ARMATURE"
                and modifier.object == reopened_armature
                for modifier in obj.modifiers
            )
            for obj in reopened_all_meshes
        ):
            raise AssertionError("Saved scene lost an Armature modifier")
        reopened_materials = [
            obj.data.materials[0] for obj in reopened_all_meshes
        ]
        if any(
            not str(
                material.get("bc2_material_status", "")
            ).startswith("resolved ")
            for material in reopened_materials
        ):
            raise AssertionError("Saved scene lost character material graphs")
        if any(
            [layer.name for layer in obj.data.uv_layers]
            != ["UVMap", "UV1", "UV2", "UV3"]
            for obj in reopened_meshes
        ):
            raise AssertionError("Saved scene lost character UV channels")

        metrics = {
            "armature_bones": len(reopened_armature.data.bones),
            "assembly_components": {
                role: len(objects)
                for role, objects in sorted(components_by_role.items())
            },
            "mesh_subsets": len(reopened_all_meshes),
            "body_mesh_subsets": len(reopened_meshes),
            "vertices": vertex_count,
            "triangles": triangle_count,
            "materials": len(reopened_materials),
            "source_images": len(source_images),
            "actions": {
                name: {
                    "duration": animations[name].duration,
                    "frames": round(
                        animations[name].duration
                        / animations[name].time_step
                    )
                    + 1,
                    "tracks": len(animations[name].tracks),
                    "maximum_pose_matrix_error": pose_errors[name],
                }
                for name in sorted(actions)
            },
            "rest_deformation_error": rest_error,
            "output": str(output),
        }
        print("CHARACTER_INTEGRATION " + json.dumps(metrics, sort_keys=True))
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
