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

from blender_operators import OperatorSession


ARCHIVE_PATHS = (
    "Dist/win32/levels/sp_common/level-00.fbrb",
    "Dist/win32/levels/sp_003_B/level-00.fbrb",
)
RAVEN_PATH = "Characters/Animals/Raven/Raven_Mesh.res"
EXPECTED_ACTIONS = {
    "CorpseEating",
    "FlyingAway01",
    "FlyingAway01SlightlyRight",
    "FlyingAway02SlightlyLeft",
    "Idle01",
    "Idle04",
}


def _arguments():
    values = sys.argv
    values = values[values.index("--") + 1 :] if "--" in values else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--iso", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--installed", action="store_true")
    return parser.parse_args(values)


def main():
    arguments = _arguments()
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    session = OperatorSession(arguments.cache, installed=arguments.installed)
    try:
        session.open(arguments.iso, *ARCHIVE_PATHS)
        session.options(
            material_mode="PLACEHOLDER",
            match_scene_to_animation=True,
        )
        imported = session.import_asset(RAVEN_PATH)
        armature = imported.only("armature_objects")
        objects = imported.mesh_objects

        if len(armature.data.bones) != 17:
            raise AssertionError("Raven did not import with 17 bones")
        if not objects:
            raise AssertionError("Raven imported no skinned mesh objects")
        if any(
            obj.modifiers["Armature"].object != armature
            for obj in objects
        ):
            raise AssertionError("Raven mesh is not bound to its armature")
        body = next(
            (
                obj
                for obj in objects
                if obj.name.startswith("00_RavenLeftWingShape_Raven_Body")
            ),
            None,
        )
        if body is None:
            raise AssertionError("Raven body subset is missing")
        if [layer.name for layer in body.data.uv_layers] != ["UVMap", "UV1"]:
            raise AssertionError("Raven body UV layers are incorrect")

        actions = {action.name: action for action in imported.actions}
        if set(actions) != EXPECTED_ACTIONS:
            raise AssertionError(
                f"Raven actions are {sorted(actions)}, expected "
                f"{sorted(EXPECTED_ACTIONS)}"
            )
        if any(
            int(action["bc2_track_count"]) != 17
            for action in actions.values()
        ):
            raise AssertionError("A Raven Action does not contain 17 tracks")
        for name in ("CorpseEating", "Idle04"):
            armature.animation_data.action = actions[name]
            bpy.context.scene.frame_set(1)
            bpy.context.view_layer.update()
            scale = tuple(armature.pose.bones["exportAnimation"].scale)
            if max(abs(component - 0.8) for component in scale) >= 1e-5:
                raise AssertionError(
                    f"{name} exportAnimation scale is {scale}, expected 0.8"
                )

        bpy.ops.wm.save_as_mainfile(
            filepath=str(output),
            check_existing=False,
        )
        bpy.ops.wm.open_mainfile(filepath=str(output), load_ui=False)
        reopened_armature = next(
            (
                obj
                for obj in bpy.data.objects
                if obj.type == "ARMATURE"
                and obj.get("bc2_asset_path")
                == "Animations/Animals/Raven/skel_Raven.res"
            ),
            None,
        )
        if reopened_armature is None:
            raise AssertionError("Saved scene lost the Raven armature")
        reopened_actions = {
            action.name
            for action in bpy.data.actions
            if action.get("bc2_asset_path", "").startswith(
                "Animations/Animals/Raven/"
            )
        }
        if reopened_actions != EXPECTED_ACTIONS:
            raise AssertionError("Saved scene lost Raven Actions")

        metrics = {
            "bones": len(reopened_armature.data.bones),
            "mesh_objects": len(objects),
            "actions": sorted(reopened_actions),
            "status": imported.status,
            "output": str(output),
        }
        print("RAVEN_INTEGRATION " + json.dumps(metrics, sort_keys=True))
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
