# SPDX-License-Identifier: GPL-3.0-or-later

"""Complete game sources with made-up content, for tests of whole workflows."""

from __future__ import annotations

from pathlib import Path

from test_core import (
    element,
    make_dbx,
    make_fbrb_entries,
    make_granny_animation,
    make_granny_model,
    make_heightfield,
    make_meshdata,
    make_stfs_package,
)


LEVEL = "MP_001"
LEVEL_ARCHIVE = "Dist/win32/levels/mp_001/level-00.fbrb"
TERRAIN_ARCHIVE = "Dist/win32/levels/mp_001/terrain-00.fbrb"
COMMON_ARCHIVE = "Dist/win32/levels/mp_common/level-00.fbrb"

CRATE = "Objects/Crate/Crate"
CRATE_MESH = "Objects/Crate/Crate_Mesh"
SOLDIER_MESH = "Characters/Test/Soldier_Mesh"
SKELETON = "Characters/Skeletons/Test"
ANIMATION = "Characters/Test/Idle"
TERRAIN = "Levels/MP_001/Terrain/MP_001"
SOUND = "Sounds/Test.res"
SOUND_DATA = b"sound data"
CRATE_POSITION = (10.0, 2.0, 5.0)


def _document(*instances):
    return make_dbx(element("partition", *instances, primaryInstance="ROOT"))


def _transform(x: float, y: float, z: float):
    values = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1)
    return element(
        "complex",
        name="Transform",
        value="/".join(str(float(value)) for value in values),
    )


def _mesh_descriptor(name: str, surface: str, *fields):
    return _document(
        element(
            "instance",
            element("field", name="Name", value=name),
            element(
                "array", element("item", ref="SHADERS"), name="ShaderSets"
            ),
            *fields,
            guid="ROOT",
            type="Render.MeshAsset",
        ),
        element(
            "instance",
            element(
                "array",
                element(
                    "complex",
                    element("field", name="Name", value=surface),
                    element("field", name="Shader", ref="Shaders/Test/SHADER"),
                ),
                name="SurfaceShaders",
            ),
            guid="SHADERS",
            type="Render.MeshShaderSet",
        ),
    )


def asset_entries(platform: str):
    """A prop, a skinned mesh with its skeleton and clip, and a sound."""
    endian = "<" if platform == "pc" else ">"
    mesh = make_meshdata(endian)
    skeleton = element("field", name="Skeleton", ref=f"{SKELETON}/ROOT")
    return (
        (
            f"{CRATE}.dbx",
            "<non-resource>",
            _document(
                element(
                    "instance",
                    element("field", name="Name", value="Crate"),
                    element("field", name="Mesh", ref=f"{CRATE_MESH}/ROOT"),
                    guid="ROOT",
                    type="Entity.StaticModelEntityData",
                )
            ),
        ),
        (
            f"{CRATE_MESH}.dbx",
            "<non-resource>",
            _mesh_descriptor(CRATE_MESH, "triangle"),
        ),
        (f"{CRATE_MESH}.res", "RigidMeshSet", b"mesh set"),
        (f"{CRATE_MESH}_lod0_data.res", "MeshData", mesh),
        (
            f"{SOLDIER_MESH}.dbx",
            "<non-resource>",
            _mesh_descriptor(SOLDIER_MESH, "triangle", skeleton),
        ),
        (f"{SOLDIER_MESH}.res", "SkinnedMeshSet", b"mesh set"),
        (f"{SOLDIER_MESH}_lod0_data.res", "MeshData", mesh),
        (f"{SKELETON}.res", "GrannyModel", make_granny_model(endian=endian)),
        (
            f"{ANIMATION}.dbx",
            "<non-resource>",
            _document(
                element(
                    "instance",
                    skeleton,
                    guid="ROOT",
                    type="Animation.AnimationData",
                )
            ),
        ),
        (
            f"{ANIMATION}.res",
            "GrannyAnimation",
            make_granny_animation(endian=endian),
        ),
        (SOUND, "Wave", SOUND_DATA),
    )


def _level_entries():
    return (
        (
            f"Levels/{LEVEL}.dbx",
            "<non-resource>",
            _document(
                element(
                    "instance",
                    element(
                        "array",
                        element("item", ref="CRATE"),
                        element("item", ref="TERRAIN"),
                        name="Objects",
                    ),
                    guid="ROOT",
                    type="GameSharedResources.LevelData",
                ),
                element(
                    "instance",
                    element(
                        "field", name="ReferencedObject", ref=f"{CRATE}/ROOT"
                    ),
                    _transform(*CRATE_POSITION),
                    guid="CRATE",
                    type="Entity.ReferenceObjectData",
                ),
                element(
                    "instance",
                    element(
                        "field", name="TerrainAsset", ref=f"{TERRAIN}/ROOT"
                    ),
                    _transform(0.0, 0.0, 0.0),
                    guid="TERRAIN",
                    type="GameSharedResources.TerrainEntityData",
                ),
            ),
        ),
        *asset_entries("pc"),
    )


def make_installed_game(root: Path) -> Path:
    """Write an installed PC game with one map and return its folder."""
    terrain = (
        (
            f"{TERRAIN}.dbx",
            "<non-resource>",
            _document(
                element(
                    "instance", guid="ROOT", type="Terrain.TerrainAsset"
                )
            ),
        ),
        (
            f"{TERRAIN}.Heightfield-0.res",
            "TerrainHeightfield",
            make_heightfield("<", "<"),
        ),
    )
    for path, entries in (
        (LEVEL_ARCHIVE, _level_entries()),
        (TERRAIN_ARCHIVE, terrain),
        (COMMON_ARCHIVE, (("Common.dbx", "<non-resource>", _document()),)),
    ):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(make_fbrb_entries(entries, compress_payload=True))
    return root


def make_battlefield_1943_package(path: Path) -> Path:
    """Write an Xbox LIVE package with one archive and return its file."""
    make_stfs_package(
        path,
        make_fbrb_entries(asset_entries("xbox360"), compress_payload=True),
    )
    return path
