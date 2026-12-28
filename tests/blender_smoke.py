# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import math
import os
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from bc2_frostbite_importer import blender_addon
from bc2_frostbite_importer.core.assembly import AssemblyPart
from bc2_frostbite_importer.core.dbx import DbxDocument, DbxElement
from bc2_frostbite_importer.core.errors import BC2Error, ExtractionError
from bc2_frostbite_importer.core.level import (
    FrostbiteTransform,
    LevelPlacement,
    LevelScene,
    MeshDefinition,
    SurfaceShader,
)
from bc2_frostbite_importer.core.granny import (
    GrannyAnimation,
    GrannyBone,
    GrannyCurve,
    GrannySkeleton,
    GrannyTransformTrack,
)
from bc2_frostbite_importer.core.mesh import (
    CompositePart,
    MeshAsset,
    MeshSubset,
)
from bc2_frostbite_importer.core.shaderdb import (
    ShaderDatabase,
    ShaderMaterial,
    ShaderRenderState,
    ShaderTextureBinding,
    ShaderRoutes,
    ShaderTextureRoute,
    ShaderVariant,
    ShaderVertexField,
    ShaderVertexLayout,
)
from bc2_frostbite_importer.core.shadergraph import (
    ExpressionGraph,
    ShaderSurface,
)
from bc2_frostbite_importer.core.terrain import TerrainMesh
from bc2_frostbite_importer.core.visualterrain import (
    TerrainCombination,
    TerrainDecalMesh,
    TerrainDecalSection,
    TerrainLayerMasks,
    TerrainLayerTile,
    VisualTerrain,
)
from bc2_frostbite_importer.core.weather import LevelWeather, sun_direction
from bc2_frostbite_importer.expression_nodes import ExpressionNodes

import synthetic_sources
from blender_operators import OperatorSession


def _assert_vector(actual, expected):
    if len(actual) != len(expected) or any(
        abs(left - right) >= 1e-5
        for left, right in zip(actual, expected)
    ):
        raise AssertionError(f"{tuple(actual)} != {tuple(expected)}")


def _test_settings_registration(context):
    blender_addon.register()
    try:
        if not hasattr(bpy.types.WindowManager, "bc2_settings"):
            raise AssertionError("WindowManager session settings were not registered")
        if "directory" not in (
            bpy.ops.bc2.choose_folder.get_rna_type().properties
        ):
            raise AssertionError("The installed-game folder picker is missing")
        if hasattr(bpy.types.Scene, "bc2_settings"):
            raise AssertionError("BC2 settings are still stored on Scene")
        diagnostics_property = (
            blender_addon.BC2AddonPreferences.bl_rna.properties[
                "create_diagnostics"
            ]
        )
        if diagnostics_property.default is not False:
            raise AssertionError("Detailed diagnostics must default to disabled")
        preference_animation_property = (
            blender_addon.BC2AddonPreferences.bl_rna.properties[
                "default_import_related_animations"
            ]
        )
        preference_vehicle_property = (
            blender_addon.BC2AddonPreferences.bl_rna.properties[
                "default_import_vehicle_assemblies"
            ]
        )
        preference_gameplay_property = (
            blender_addon.BC2AddonPreferences.bl_rna.properties[
                "default_import_core_gameplay_animations"
            ]
        )
        session_animation_property = (
            blender_addon.BC2Settings.bl_rna.properties[
                "import_related_animations"
            ]
        )
        session_vehicle_property = (
            blender_addon.BC2Settings.bl_rna.properties[
                "import_vehicle_assemblies"
            ]
        )
        session_gameplay_property = (
            blender_addon.BC2Settings.bl_rna.properties[
                "import_core_gameplay_animations"
            ]
        )
        if (
            preference_animation_property.default is not True
            or session_animation_property.default is not True
            or preference_vehicle_property.default is not True
            or session_vehicle_property.default is not True
            or preference_gameplay_property.default is not True
            or session_gameplay_property.default is not True
        ):
            raise AssertionError(
                "Linked assemblies and related animations must default "
                "to enabled"
            )
        size_property = blender_addon.BC2Settings.bl_rna.properties[
            "show_asset_sizes"
        ]
        if size_property.default is not False:
            raise AssertionError("Asset file sizes must default to hidden")
        content_group_property = (
            blender_addon.BC2Settings.bl_rna.properties["content_group"]
        )
        if content_group_property.default != "ALL":
            raise AssertionError(
                "Indexed assets must default to all content groups"
            )
        collapse_property = blender_addon.BC2Settings.bl_rna.properties[
            "collapse_virtual_paths"
        ]
        hide_lods_property = blender_addon.BC2Settings.bl_rna.properties[
            "hide_lod_variants"
        ]
        if (
            collapse_property.default is not True
            or hide_lods_property.default is not True
        ):
            raise AssertionError(
                "Duplicate paths and LOD variants must be hidden by default"
            )
        if (
            blender_addon._asset_type_icon("SkinnedMeshSet", "Mesh.res")
            != "MOD_ARMATURE"
            or blender_addon._asset_type_icon(
                "<non-resource>",
                "Levels/Test.dbx",
            )
            != "FILE_TEXT"
        ):
            raise AssertionError("Asset type icons were not classified")
        scan_properties = bpy.ops.bc2.scan_source.get_rna_type().properties
        if not {
            "target_level",
            "target_archive",
            "index_all",
        } <= {item.identifier for item in scan_properties}:
            raise AssertionError("Background scan operator options were not registered")
        indexing_property = scan_properties["index_all"]
        if indexing_property.default is not False:
            raise AssertionError("PC scans must not index every archive by default")

        settings = context.window_manager.bc2_settings
        source_path = str((ROOT / "Synthetic.iso").resolve())
        cache_path = str((ROOT / "SyntheticCache").resolve())
        preferences = SimpleNamespace(
            source_path=source_path,
            cache_directory=cache_path,
            default_axis_conversion=False,
            default_flip_v=False,
            default_unit_scale=2.5,
            default_include_z_only=True,
            default_terrain_resolution=256,
            default_material_mode="MATERIALS_ONLY",
            default_composite_visibility="SHOW_ALL",
            default_destruction_state="DAMAGED",
            default_import_lighting=False,
            default_import_vehicle_assemblies=False,
            default_import_related_animations=False,
            default_import_core_gameplay_animations=False,
            default_match_scene_to_animation=True,
        )
        blender_addon._apply_preference_defaults(
            settings,
            preferences,
            force=True,
        )
        if (
            settings.axis_conversion is not False
            or settings.flip_v is not False
            or settings.unit_scale != 2.5
            or settings.include_z_only is not True
            or settings.terrain_resolution != 256
            or settings.material_mode != "MATERIALS_ONLY"
            or settings.composite_visibility != "SHOW_ALL"
            or settings.destruction_state != "DAMAGED"
            or settings.import_vehicle_assemblies is not False
            or settings.import_related_animations is not False
            or settings.import_core_gameplay_animations is not False
            or settings.match_scene_to_animation is not True
        ):
            raise AssertionError("Preference defaults were not copied")
        settings.unit_scale = 7.0
        blender_addon._apply_preference_defaults(settings, preferences)
        if settings.unit_scale != 7.0:
            raise AssertionError("Initialized session overrides were overwritten")
        blender_addon._apply_preference_defaults(
            settings,
            preferences,
            force=True,
        )
        if settings.unit_scale != 2.5:
            raise AssertionError("Forced default reset did not restore scale")

        class SyntheticCatalog:
            def __init__(self):
                self.asset_count_calls = []
                self.search_asset_calls = []

            def archives(self, query="", limit=1000, offset=0):
                test_archive = {
                    "id": 1,
                    "path": "Dist/Test.fbrb",
                    "indexed": 1,
                    "asset_count": 1,
                    "size": 128,
                    "error": "",
                }
                if query:
                    return (test_archive,)
                return (
                    test_archive,
                    {"path": "Dist/win32/levels/mp_001/level-00.fbrb"},
                    {"path": "Dist/win32/levels/mp_001/terrain-00.fbrb"},
                )

            def asset_count(
                self,
                category="ALL",
                query="",
                content_group="ALL",
                collapse_virtual_paths=False,
                hide_lod_variants=False,
            ):
                self.asset_count_calls.append(
                    (
                        category,
                        query,
                        content_group,
                        collapse_virtual_paths,
                        hide_lod_variants,
                    )
                )
                return 1

            def search_assets(
                self,
                category,
                query,
                limit,
                offset,
                content_group="ALL",
                collapse_virtual_paths=False,
                hide_lod_variants=False,
            ):
                self.search_asset_calls.append(
                    (
                        category,
                        query,
                        limit,
                        offset,
                        content_group,
                        collapse_virtual_paths,
                        hide_lod_variants,
                    )
                )
                return (
                    {
                        "id": 1,
                        "path": "Objects/Test.res",
                        "asset_type": "MeshData",
                        "archive_path": "Dist/Test.fbrb",
                        "size": 64,
                    },
                )

            def archive_count(self, query=""):
                return 3

        class SyntheticRepository:
            kind = "PC_ISO"
            indexes_archives_during_scan = False

            def __init__(self):
                self.catalog = SyntheticCatalog()
                self.scan_calls = 0
                self.index_all_calls = 0
                self.index_path_calls = []
                self.close_calls = 0

            def needs_scan(self):
                return False

            def scan(self, progress, cancelled=None):
                self.scan_calls += 1
                return ()

            def index_all_archives(self, progress, cancelled=None):
                self.index_all_calls += 1
                progress(1, 1, "Dist/Test.fbrb")
                return ()

            def index_archive_paths(self, paths, progress, cancelled=None):
                self.index_path_calls.append(paths)
                for current, path in enumerate(paths, 1):
                    progress(current, len(paths), path)
                return ()

            def close(self):
                self.close_calls += 1

        lightweight_repository = SyntheticRepository()
        targeted_repository = SyntheticRepository()
        repository = SyntheticRepository()
        settings.archive_search = "Test"
        original_asset_repository = blender_addon.AssetRepository
        original_preferences = blender_addon._preferences
        original_get_repository = blender_addon._get_repository
        try:
            blender_addon.AssetRepository = (
                lambda _source_path, _cache_path, **_kwargs: lightweight_repository
            )
            lightweight_events = blender_addon.queue.Queue()
            blender_addon._scan_source_worker(
                source_path,
                cache_path,
                False,
                lightweight_events,
                blender_addon.threading.Event(),
            )
            if (
                lightweight_repository.index_all_calls
                or lightweight_repository.index_path_calls
                or lightweight_repository.close_calls != 1
            ):
                raise AssertionError(
                    "Lightweight PC scan indexed unrelated assets"
                )

            target_archives = (
                "Dist/win32/levels/mp_001/level-00.fbrb",
                "Dist/win32/levels/mp_common/level-00.fbrb",
            )
            blender_addon.AssetRepository = (
                lambda _source_path, _cache_path, **_kwargs: targeted_repository
            )
            targeted_events = blender_addon.queue.Queue()
            blender_addon._scan_source_worker(
                source_path,
                cache_path,
                False,
                targeted_events,
                blender_addon.threading.Event(),
                target_archives,
            )
            if (
                targeted_repository.index_path_calls != [target_archives]
                or targeted_repository.index_all_calls
                or targeted_repository.close_calls != 1
            ):
                raise AssertionError(
                    "Targeted map preparation indexed the wrong archives"
                )

            blender_addon.AssetRepository = (
                lambda _source_path, _cache_path, **_kwargs: repository
            )
            events = blender_addon.queue.Queue()
            blender_addon._scan_source_worker(
                source_path,
                cache_path,
                True,
                events,
                blender_addon.threading.Event(),
            )
            terminal = None
            while not events.empty():
                message = events.get_nowait()
                if message[0] != "progress":
                    terminal = message
            if terminal is None or terminal[0] != "complete":
                raise AssertionError("Background scan did not complete")
            blender_addon._preferences = lambda _context: preferences
            blender_addon._get_repository = (
                lambda _context, require_scan=True: repository
            )
            reports = []
            operator = SimpleNamespace(
                report=lambda severity, message: reports.append(
                    (severity, message)
                )
            )
            blender_addon._apply_scan_result(
                context,
                operator,
                terminal[1],
                cancelled=False,
            )
            _test_map_selection_by_source(
                context, settings, operator, repository, terminal[1]
            )
        finally:
            blender_addon.AssetRepository = original_asset_repository
            blender_addon._preferences = original_preferences
            blender_addon._get_repository = original_get_repository
        if (
            repository.scan_calls
            or repository.index_all_calls != 1
            or repository.close_calls != 1
            or len(settings.archives) != 1
            or len(settings.assets) != 1
            or settings.indexed_asset_count != 1
            or [item.name for item in settings.available_maps] != ["MP_001"]
            or "existing catalog preserved" not in settings.status
        ):
            raise AssertionError("Scan Disc did not repopulate the cached catalog")
        if (
            not repository.catalog.search_asset_calls
            or repository.catalog.search_asset_calls[-1][-2:]
            != (True, True)
            or not repository.catalog.asset_count_calls
            or repository.catalog.asset_count_calls[-1][-2:]
            != (True, True)
        ):
            raise AssertionError(
                "Indexed asset visibility options were not forwarded"
            )

        class MapPanelLayout:
            def __init__(self):
                self.search_call = None
                self.enabled = True

            def label(self, *, text, icon):
                pass

            def prop_search(
                self,
                data,
                property_name,
                search_data,
                search_property,
                *,
                text,
            ):
                self.search_call = (
                    data,
                    property_name,
                    search_data,
                    search_property,
                    text,
                )

            def row(self, *, align=False):
                return self

            def operator(self, operator, *, text, icon):
                return SimpleNamespace()

        map_layout = MapPanelLayout()
        original_settings = blender_addon._settings
        try:
            blender_addon._settings = lambda _context: settings
            blender_addon.BC2_PT_map.draw(
                SimpleNamespace(layout=map_layout),
                context,
            )
        finally:
            blender_addon._settings = original_settings
        if (
            map_layout.search_call is None
            or map_layout.search_call[1:] != (
                "map_name",
                settings,
                "available_maps",
                "Level",
            )
        ):
            raise AssertionError("Discovered-map search control was not drawn")
    finally:
        blender_addon.unregister()
    if hasattr(bpy.types.WindowManager, "bc2_settings"):
        raise AssertionError("WindowManager session settings were not unregistered")


def _finish_scan():
    """Do what Blender's timer does while a scan runs, without a window."""
    deadline = time.monotonic() + 30
    while blender_addon._watch_scan() is not None:
        if time.monotonic() > deadline:
            raise AssertionError("The background scan did not end")
        time.sleep(0.01)


def _test_background_scan(context):
    """A scan ends by itself, whatever became of the window that started it."""

    release = threading.Event()
    opened = []

    class SlowRepository:
        kind = "PC_ISO"
        indexes_archives_during_scan = False

        def __init__(self, _source_path, _cache_path, **options):
            opened.append(options["rebuild_catalog"])
            release.wait(30)
            if len(opened) == 3:
                raise sqlite3.OperationalError("database is locked")

        def needs_scan(self):
            return False

        def close(self):
            pass

    preferences = SimpleNamespace(
        source_path="Synthetic.iso", cache_directory="SyntheticCache"
    )
    applied = []

    def apply_result(_context, job, _result, *, cancelled):
        applied.append(cancelled)
        job.report({"INFO"}, "Applied")

    blender_addon.register()
    try:
        settings = context.window_manager.bc2_settings
        settings.defaults_initialized = True

        def start(**options):
            job = blender_addon._ScanJob(
                "Synthetic.iso", "SyntheticCache", False, **options
            )
            release.clear()
            blender_addon._start_scan(context, job)
            if not settings.scan_in_progress:
                raise AssertionError("A running scan is not shown")
            return job

        with (
            patch.object(blender_addon, "AssetRepository", SlowRepository),
            patch.object(
                blender_addon, "_preferences", lambda _context: preferences
            ),
            patch.object(blender_addon, "_apply_scan_result", apply_result),
        ):
            for rebuild in (False, True):
                job = start(rebuild_catalog=rebuild)
                if blender_addon._watch_scan() is None:
                    raise AssertionError("The scan was given up")
                release.set()
                _finish_scan()
                if job.reports != [({"INFO"}, "Applied")]:
                    raise AssertionError(f"Lost scan report: {job.reports}")

            job = start()
            release.set()
            _finish_scan()
            if (
                job.reports != [({"ERROR"}, "database is locked")]
                or settings.status != "database is locked"
            ):
                raise AssertionError(f"Lost scan error: {job.reports}")

            job = start()
            if bpy.ops.bc2.cancel_scan() != {"FINISHED"}:
                raise AssertionError("The scan could not be cancelled")
            release.set()
            _finish_scan()

            if settings.scan_in_progress:
                raise AssertionError("The scan buttons stay disabled")
            if opened != [False, True, False, False]:
                raise AssertionError(f"Wrong rebuild options: {opened}")
            if applied != [False, False, True]:
                raise AssertionError(f"Wrong scan results: {applied}")

            start()
    finally:
        # Removing the add-on ends the scan it left running.
        blender_addon.unregister()
        release.set()
    if blender_addon._active_scan is not None or not job.cancel_event.is_set():
        raise AssertionError("The add-on left a scan running")
    if bpy.app.timers.is_registered(blender_addon._watch_scan):
        raise AssertionError("The add-on left its timer running")


def _test_settings_survive_opening_a_file():
    """Opening a file keeps the session's settings and not the file's."""

    def settings():
        return bpy.context.window_manager.bc2_settings

    preferences = SimpleNamespace(source_path="", cache_directory="")
    blender_addon.register()
    try:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(
                blender_addon, "_preferences", lambda _context: preferences
            ),
        ):
            path = str(Path(directory) / "Other.blend")
            settings().unit_scale = 7.0
            settings().status = "From the file"
            settings().available_maps.add().name = "OTHER"
            bpy.ops.wm.save_as_mainfile(filepath=path)

            settings().defaults_initialized = True
            settings().unit_scale = 2.5
            settings().material_mode = "MATERIALS_ONLY"
            settings().source_kind = "PC_ISO"
            settings().status = "From the session"
            settings().available_maps.clear()
            for name in ("MP_001", "MP_002"):
                settings().available_maps.add().name = name
            archive = settings().archives.add()
            archive.path = "Dist/Test.fbrb"
            archive.asset_count = 12
            expected = blender_addon._property_values(settings())
            if "scan_in_progress" in expected:
                raise AssertionError("The scan state is remembered")

            for load_ui in (True, False):
                bpy.ops.wm.open_mainfile(filepath=path, load_ui=load_ui)
                actual = blender_addon._property_values(settings())
                if actual != expected:
                    raise AssertionError(f"Lost settings: {actual}")

            # The same handlers when Blender replaces the window manager.
            blender_addon._keep_settings(path)
            settings().unit_scale = 1.0
            settings().source_kind = ""
            settings().available_maps.clear()
            blender_addon._restore_settings(path)
            if blender_addon._property_values(settings()) != expected:
                raise AssertionError("The settings were not restored")
    finally:
        blender_addon.unregister()
    for handlers in (
        bpy.app.handlers.load_pre,
        bpy.app.handlers.load_post,
    ):
        if any(item.__module__ == blender_addon.__name__ for item in handlers):
            raise AssertionError("A file handler is still registered")


def _test_map_selection_by_source(
    context, settings, operator, repository, pc_result
):
    """Every source with map support shows the panel and a level it has."""

    def scan_as(kind, target_archives=()):
        blender_addon._apply_scan_result(
            context,
            operator,
            {**pc_result, "kind": kind, "target_archives": target_archives},
            cancelled=False,
        )
        return settings.map_name

    original_archives = repository.catalog.archives
    xbox_archives = tuple(
        {"path": f"Dist/xenon/levels/{level}/{name}-00.fbrb"}
        for level in ("coral_sea", "wake_island_s")
        for name in ("reduced-level", "terrain")
    )
    try:
        repository.catalog.archives = lambda query="", limit=1000, offset=0: (
            original_archives(query) if query else xbox_archives
        )
        settings.map_name = "MP_001"
        chosen = [scan_as("XBOX360_STFS")]
        # A valid choice and a name typed for object indexing are both kept.
        settings.map_name = "wake_island_s"
        chosen.append(scan_as("XBOX360_STFS"))
        settings.map_name = "TYPED"
        chosen.append(scan_as("XBOX360_STFS", ("Dist/Test.fbrb",)))
        if chosen != ["CORAL_SEA", "wake_island_s", "TYPED"]:
            raise AssertionError(f"Wrong level after a scan: {chosen}")
        shown = {}
        for kind in ("PC_ISO", "PC_FOLDER", "XBOX360_STFS", "XBOX360_ISO", ""):
            settings.source_kind = kind
            shown[kind] = blender_addon.BC2_PT_map.poll(context)
        if shown != {
            "PC_ISO": True,
            "PC_FOLDER": True,
            "XBOX360_STFS": True,
            "XBOX360_ISO": False,
            "": False,
        }:
            raise AssertionError(f"Map panel visibility is wrong: {shown}")
    finally:
        repository.catalog.archives = original_archives
    if scan_as("PC_ISO") != "MP_001":
        raise AssertionError("A PC scan did not select a PC level")


def _test_import_policies(context):
    class SyntheticRepository:
        def __init__(self, needs_scan):
            self._needs_scan = needs_scan
            self.scan_calls = 0

        def needs_scan(self):
            return self._needs_scan

        def scan(self, progress, cancelled=None):
            self.scan_calls += 1
            return [("Archive", "Synthetic failure")]

    existing_repository = SyntheticRepository(False)
    failures, scanned = blender_addon._scan_repository(
        existing_repository,
        None,
    )
    if scanned or failures or existing_repository.scan_calls:
        raise AssertionError("A valid catalog was destructively rescanned")
    fresh_repository = SyntheticRepository(True)
    failures, scanned = blender_addon._scan_repository(
        fresh_repository,
        None,
    )
    if (
        not scanned
        or len(failures) != 1
        or fresh_repository.scan_calls != 1
    ):
        raise AssertionError("A new source was not scanned")

    surface = SurfaceShader(
        "PolicySurface",
        "Objects/Test/Shaders/Policy/GUID",
        "Objects/Test/Shaders/Policy",
    )
    diagnostics = []
    material = blender_addon._surface_material(
        None,
        surface,
        None,
        (),
        {},
        {},
        diagnostics,
        False,
        settings=None,
    )
    if (
        material.get("bc2_material_status")
        != "resolved source material without textures"
    ):
        raise AssertionError("Materials-only mode did not create a source material")
    if any(node.type == "TEX_IMAGE" for node in material.node_tree.nodes):
        raise AssertionError("Materials-only mode created an image texture node")

    subset = MeshSubset(
        name="PlaceholderSubset",
        positions=((0.0, 0.0, 0.0),),
        faces=(),
        uvs=((0.0, 0.0),),
        influences=((),),
        vertex_stride=12,
    )
    parsed = MeshAsset(mesh_type=1, endian="<", subsets=(subset,))
    materials, issues, summary = blender_addon._resolve_mesh_subset_materials(
        None,
        None,
        parsed,
        (),
        SimpleNamespace(material_mode="PLACEHOLDER"),
    )
    if (
        len(materials) != 1
        or materials[0].get("bc2_material_status") != "placeholder material"
        or issues
        or summary["source_surfaces"] != 0
    ):
        raise AssertionError("Placeholder material mode resolved source data")

    name = "BC2_Synthetic_Diagnostics.json"
    disabled = blender_addon._create_diagnostics_text(
        context,
        SimpleNamespace(create_diagnostics=False),
        name,
        {"issues": [{"code": "synthetic"}]},
    )
    if disabled is not None or bpy.data.texts.get(name) is not None:
        raise AssertionError("Disabled diagnostics created a Text datablock")
    enabled = blender_addon._create_diagnostics_text(
        context,
        SimpleNamespace(create_diagnostics=True),
        name,
        {"issues": [{"code": "synthetic"}]},
    )
    if enabled is None or "synthetic" not in enabled.as_string():
        raise AssertionError("Enabled diagnostics did not create JSON text")
    bpy.data.texts.remove(enabled)


def _test_direct_mesh_set_dispatch(context):
    original_settings = blender_addon._settings
    original_selected_asset = blender_addon._selected_asset
    original_get_repository = blender_addon._get_repository
    original_parse_meshdata = blender_addon.parse_meshdata
    original_create_mesh_set_import = (
        blender_addon._create_mesh_set_import
    )
    original_create_mesh_objects = blender_addon._create_mesh_objects
    original_create_character = blender_addon._create_character
    original_report_import_result = (
        blender_addon._report_import_result
    )

    class SyntheticCatalog:
        def __init__(self, source_asset, has_descriptor):
            self.source_asset = source_asset
            self.has_descriptor = has_descriptor
            self.descriptor_lookups = []

        def asset(self, _asset_id):
            return self.source_asset

        def find_asset(self, path, preferred_archives=()):
            self.descriptor_lookups.append(
                (path, tuple(preferred_archives))
            )
            return {"id": 99} if self.has_descriptor else None

    class SyntheticRepository:
        def __init__(self, source_asset, has_descriptor, kind):
            self.kind = kind
            self.catalog = SyntheticCatalog(
                source_asset,
                has_descriptor,
            )

        def read_asset(self, _asset_id, **_kwargs):
            return (
                {
                    "path": "Objects/Test/Test_Mesh_lod0_data.res",
                    "archive_path": "Dist/Test.fbrb",
                    "platform": self.catalog.source_asset["platform"],
                },
                b"mesh",
            )

    settings = SimpleNamespace(
        import_lighting=True,
        import_vehicle_assemblies=False,
        include_z_only=False,
        material_mode="FULL",
    )
    parsed = object()
    calls = []
    reports = []
    try:
        blender_addon._settings = lambda _context: settings
        blender_addon.parse_meshdata = (
            lambda *_args, **_kwargs: parsed
        )
        blender_addon._create_mesh_set_import = (
            lambda *_args, **_kwargs: (
                {"bc2_diagnostic_count": 0},
                ("source",),
            )
        )
        blender_addon._create_mesh_objects = (
            lambda *_args, **_kwargs: ("plain",)
        )
        blender_addon._create_character = (
            lambda *_args, **_kwargs: calls.append(
                ("character", "SkinnedMeshSet")
            )
            or (
                bpy.data.objects.new(
                    "Rig", bpy.data.armatures.new("Rig")
                ),
                ("character",),
                blender_addon._RelatedAnimationImport(enabled=False),
            )
        )
        blender_addon._report_import_result = (
            lambda _operator,
            _settings,
            message,
            diagnostic_count=0,
            warning="": reports.append(
                (message, diagnostic_count, warning)
            )
        )

        pc = ("PC_ISO", "pc")
        installed = ("PC_FOLDER", "pc")
        bf1943 = ("XBOX360_STFS", "xbox360")
        xbox_bc2 = ("XBOX360_ISO", "xbox360")
        no_descriptor = "no same-name source descriptor"
        unsupported = "supports the PC game and Battlefield 1943 only"
        cases = (
            ("RigidMeshSet", pc, True, "source", ""),
            ("TreeMeshSet", installed, True, "source", ""),
            ("CompositeMeshSet", pc, False, "source", ""),
            ("SkinnedMeshSet", pc, False, "character", ""),
            ("RigidMeshSet", pc, False, "plain", no_descriptor),
            ("RigidMeshSet", bf1943, True, "source", ""),
            ("TreeMeshSet", bf1943, True, "source", ""),
            ("SkinnedMeshSet", bf1943, False, "character", ""),
            ("RigidMeshSet", bf1943, False, "plain", no_descriptor),
            ("RigidMeshSet", xbox_bc2, True, "plain", unsupported),
            ("SkinnedMeshSet", xbox_bc2, False, "plain", ""),
            ("MeshData", pc, False, "plain", ""),
        )
        for asset_type, source, has_descriptor, expected, warning in cases:
            kind, platform = source
            source_asset = {
                "id": 7,
                "path": "Objects/Test/Test_Mesh.res",
                "archive_path": "Dist/Test.fbrb",
                "platform": platform,
            }
            repository = SyntheticRepository(
                source_asset,
                has_descriptor,
                kind,
            )
            blender_addon._selected_asset = (
                lambda _settings, value=asset_type: SimpleNamespace(
                    asset_type=value,
                    asset_id=7,
                )
            )
            blender_addon._get_repository = (
                lambda _context, value=repository: value
            )
            before_reports = len(reports)
            if expected == "source":
                blender_addon._create_mesh_set_import = (
                    lambda *_args,
                    value=asset_type,
                    **_kwargs: (
                        calls.append(("source", value))
                        or (
                            {"bc2_diagnostic_count": 0},
                            ("source",),
                        )
                    )
                )
            else:
                blender_addon._create_mesh_objects = (
                    lambda *_args,
                    value=asset_type,
                    **_kwargs: (
                        calls.append(("plain", value))
                        or ("plain",)
                    )
                )
            operator = SimpleNamespace(report=lambda *_args: None)
            result = blender_addon.BC2_OT_import_selected.execute(
                operator,
                context,
            )
            if result != {"FINISHED"}:
                raise AssertionError(
                    f"{asset_type} dispatch did not finish"
                )
            if calls[-1] != (expected, asset_type):
                raise AssertionError(
                    f"{asset_type} used {calls[-1][0]} dispatch"
                )
            report = reports[before_reports]
            if warning and warning not in report[2]:
                raise AssertionError(
                    f"{asset_type} did not report {warning!r}"
                )
            if not warning and report[2]:
                raise AssertionError(
                    f"{asset_type} reported an unexpected warning"
                )
            if (
                asset_type in {"RigidMeshSet", "TreeMeshSet"}
                and platform == "pc"
                and repository.catalog.descriptor_lookups
                and repository.catalog.descriptor_lookups[0]
                != (
                    "Objects/Test/Test_Mesh.dbx",
                    ("Dist/Test.fbrb",),
                )
            ):
                raise AssertionError(
                    "Direct mesh-set descriptor lookup was not deterministic"
                )
    finally:
        blender_addon._settings = original_settings
        blender_addon._selected_asset = original_selected_asset
        blender_addon._get_repository = original_get_repository
        blender_addon.parse_meshdata = original_parse_meshdata
        blender_addon._create_mesh_set_import = (
            original_create_mesh_set_import
        )
        blender_addon._create_mesh_objects = (
            original_create_mesh_objects
        )
        blender_addon._create_character = original_create_character
        blender_addon._report_import_result = (
            original_report_import_result
        )


def _test_direct_heightfield_byte_order(context):
    """A BF1943 heightfield imports with its own byte order."""
    raw = bytearray(49 + 4 * 4 * 2)
    struct.pack_into(
        ">6f6IB", raw, 0, -2, 0, -2, 2, 65535, 2, 4, 0, 0, 1024, 0, 1, 0
    )
    struct.pack_into(">16H", raw, 49, *range(16))
    asset = {
        "path": "Terrains/Test/Test.Heightfield-000.res",
        "archive_path": "dist/xenon/test.fbrb",
        "platform": "xbox360",
    }
    settings = SimpleNamespace(
        axis_conversion=True, unit_scale=1.0, flip_v=True, terrain_resolution=4
    )
    names = ("_settings", "_selected_asset", "_get_repository")
    originals = {name: getattr(blender_addon, name) for name in names}
    try:
        blender_addon._settings = lambda _context: settings
        blender_addon._selected_asset = lambda _settings: SimpleNamespace(
            asset_type="TerrainHeightfield", asset_id=1
        )
        blender_addon._get_repository = lambda _context: SimpleNamespace(
            read_asset=lambda *_args, **_kwargs: (asset, bytes(raw))
        )
        result = blender_addon.BC2_OT_import_selected.execute(
            SimpleNamespace(report=lambda *_args: None), context
        )
    finally:
        for name, value in originals.items():
            setattr(blender_addon, name, value)
    heights = [vertex.co.z for vertex in context.object.data.vertices]
    if result != {"FINISHED"} or max(heights) - min(heights) > 15.5:
        raise AssertionError("BF1943 heightfield used the PC byte order")


def _test_operator_options():
    if "UNDO" not in blender_addon.BC2_OT_import_selected.bl_options:
        raise AssertionError("Import Selected has no undo step")
    blender_addon.register()
    try:
        properties = bpy.ops.bc2.scan_source.get_rna_type().properties
        for name in ("target_level", "target_archive", "index_all", "rebuild"):
            if not properties[name].is_skip_save:
                raise AssertionError(f"Scan option {name} is remembered")
    finally:
        blender_addon.unregister()


def _test_mesh(context):
    subset = MeshSubset(
        name="Accelerated",
        positions=(
            (0.0, 0.0, 0.0),
            (1.0, 2.0, 3.0),
            (0.0, 1.0, 0.0),
        ),
        faces=((0, 1, 2),),
        uvs=((0.1, 0.2), (0.3, 0.4), (0.5, 0.6)),
        influences=(
            ((2, 0.25), (3, 0.75)),
            ((2, 1.0),),
            (),
        ),
        vertex_stride=32,
    )
    parsed = MeshAsset(mesh_type=1, endian=">", subsets=(subset,))
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=2.0,
        flip_v=True,
    )
    asset = {
        "path": "Objects/Test/Accelerated.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "xbox360",
    }
    objects = blender_addon._create_mesh_objects(
        context, parsed, asset, settings
    )
    if len(objects) != 1:
        raise AssertionError("Accelerated mesh object was not created")
    obj = objects[0]
    mesh = obj.data
    if (len(mesh.vertices), len(mesh.polygons), len(mesh.loops)) != (3, 1, 3):
        raise AssertionError("Accelerated mesh topology is incorrect")
    _assert_vector(mesh.vertices[1].co, (2.0, -6.0, 4.0))
    if not mesh.polygons[0].use_smooth:
        raise AssertionError("Smooth shading was not set")
    uv_values = [tuple(value.vector) for value in mesh.uv_layers[0].uv]
    for actual, expected in zip(
        uv_values,
        ((0.1, 0.8), (0.3, 0.6), (0.5, 0.4)),
    ):
        _assert_vector(actual, expected)
    if abs(obj.vertex_groups["Bone_002"].weight(0) - 0.25) >= 1e-5:
        raise AssertionError("Batched vertex weights are incorrect")
    if abs(obj.vertex_groups["Bone_003"].weight(0) - 0.75) >= 1e-5:
        raise AssertionError("Batched vertex weights are incorrect")


def _test_composite_parts(context):
    subset = MeshSubset(
        name="VehicleSurface",
        positions=(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (2.0, 0.0, 0.0),
            (3.0, 0.0, 0.0),
            (2.0, 1.0, 0.0),
        ),
        faces=((0, 1, 2), (3, 4, 5)),
        uvs=(
            (0.0, 0.0),
            (1.0, 0.0),
            (0.0, 1.0),
            (0.0, 0.0),
            (1.0, 0.0),
            (0.0, 1.0),
        ),
        influences=((), (), (), (), (), ()),
        vertex_stride=32,
        palette=(0, 1),
        part_indices=(0, 0, 0, 1, 1, 1),
        part_index_offset=28,
    )
    wreck_subset = MeshSubset(
        name="lod0_WreckPartTail_Wreck",
        positions=(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
        ),
        faces=((0, 1, 2),),
        uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        influences=((), (), ()),
        vertex_stride=32,
        palette=(0,),
        part_indices=(1, 1, 1),
        part_index_offset=28,
    )
    main_wreck_subset = MeshSubset(
        name="lod0_WreckPartTail_Main",
        positions=(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
        ),
        faces=((0, 1, 2),),
        uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        influences=((), (), ()),
        vertex_stride=32,
        palette=(0,),
        part_indices=(1, 1, 1),
        part_index_offset=28,
    )
    parsed = MeshAsset(
        mesh_type=2,
        endian="<",
        subsets=(subset, wreck_subset, main_wreck_subset),
    )
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=2.0,
        flip_v=True,
    )
    asset = {
        "path": "Objects/Vehicles/Test/Test_Mesh_lod0_data.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
    }
    root = blender_addon._new_collection(context, "BC2_TestVehicle")
    components = blender_addon._new_child_collection(root, "Components")
    component = blender_addon._new_child_collection(
        components,
        "00_Test_Mesh",
    )
    composite_parts = (
        CompositePart(
            name="Hull",
            bounds=(-1.0, -1.0, -1.0, 1.0, 1.0, 1.0),
            transform=(
                1.0, 0.0, 0.0,
                0.0, 1.0, 0.0,
                0.0, 0.0, 1.0,
                1.0, 2.0, 3.0,
            ),
            source_offset=0,
        ),
        CompositePart(
            name="DoorWreck",
            bounds=(-2.0, -2.0, -2.0, 2.0, 2.0, 2.0),
            transform=(
                0.0, 0.0, 1.0,
                0.0, 1.0, 0.0,
                -1.0, 0.0, 0.0,
                4.0, 5.0, 6.0,
            ),
            source_offset=1,
        ),
    )
    objects = blender_addon._create_mesh_objects(
        context,
        parsed,
        asset,
        settings,
        collection=component,
        split_parts=True,
        composite_parts=composite_parts,
        part_states=(
            AssemblyPart(
                name="Hull",
                state="DEFAULT",
                source="health_state",
                component_type="PartComponentData",
                component_name="Hull",
            ),
        ),
    )
    if len(objects) != 4:
        raise AssertionError("Composite surfaces were not split by part")
    parts_collection = next(
        (child for child in component.children if child.name == "Parts"),
        None,
    )
    if parts_collection is None:
        raise AssertionError("Composite Parts collection was not created")
    if {child.name for child in parts_collection.children} != {
        "000_Hull",
        "001_DoorWreck",
    }:
        raise AssertionError("Composite source part collections are incorrect")
    part_collections = {
        child["bc2_part_name"]: child
        for child in parts_collection.children
    }
    if (
        part_collections["Hull"].hide_viewport
        or part_collections["Hull"].hide_render
    ):
        raise AssertionError("Default composite part is hidden")
    wreck = part_collections["DoorWreck"]
    if wreck.hide_viewport or wreck.hide_render:
        raise AssertionError("Single-Wreck composite part is hidden")
    if wreck["bc2_part_state"] != "DEFAULT":
        raise AssertionError("Single-Wreck part state metadata is incorrect")
    if not wreck["bc2_part_default_visible"]:
        raise AssertionError(
            "Single-Wreck part visibility metadata is incorrect"
        )
    if wreck["bc2_part_state_source"] != "part_name":
        raise AssertionError("Destroyed part state source is incorrect")
    hull_collection = part_collections["Hull"]
    if (
        hull_collection["bc2_part_state_source"] != "health_state"
        or hull_collection["bc2_source_component_type"]
        != "PartComponentData"
        or hull_collection["bc2_source_component_name"] != "Hull"
    ):
        raise AssertionError("DBX part-state metadata is incorrect")
    if (
        "bc2_part_bounds" not in hull_collection
        or "bc2_part_transform" not in hull_collection
    ):
        raise AssertionError("Composite transform metadata is missing")
    if component["bc2_default_visible_part_count"] != 2:
        raise AssertionError("Default-visible part count is incorrect")
    if component["bc2_hidden_part_count"] != 0:
        raise AssertionError("Hidden part count is incorrect")
    for obj in objects:
        if len(obj.data.polygons) != 1:
            raise AssertionError("Composite part topology is not compact")
        expected_name = ("Hull", "DoorWreck")[obj["bc2_part_index"]]
        if obj["bc2_part_name"] != expected_name:
            raise AssertionError("Composite part metadata is incorrect")
    hull = next(obj for obj in objects if obj["bc2_part_name"] == "Hull")
    wreck_obj = next(
        obj for obj in objects if obj["bc2_part_name"] == "DoorWreck"
    )
    _assert_vector(hull.matrix_basis.translation, (2.0, -6.0, 4.0))
    _assert_vector(
        wreck_obj.matrix_basis.translation,
        (8.0, -12.0, 10.0),
    )
    expected_rotation = (
        (0.0, -1.0, 0.0),
        (1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
    )
    for actual, expected in zip(
        wreck_obj.matrix_basis.to_3x3(),
        expected_rotation,
    ):
        _assert_vector(actual, expected)
    source_wreck = next(
        obj
        for obj in objects
        if "wreckparttail_wreck" in obj.name.casefold()
    )
    if not source_wreck.hide_viewport or not source_wreck.hide_render:
        raise AssertionError("Wreck-named geometry is visible by default")
    if source_wreck.get("bc2_geometry_default_visible") is not False:
        raise AssertionError("Wreck geometry visibility metadata is incorrect")
    if source_wreck.get("bc2_part_name") != "DoorWreck":
        raise AssertionError("Double-Wreck geometry used the wrong part")
    if (
        source_wreck.get("bc2_geometry_visibility_source")
        != "name_contains_wreck_twice"
    ):
        raise AssertionError("Wreck geometry hide reason is missing")
    single_wreck = next(
        obj
        for obj in objects
        if "wreckparttail_main" in obj.name.casefold()
    )
    if single_wreck.hide_viewport or single_wreck.hide_render:
        raise AssertionError("Single-Wreck geometry is hidden")
    if single_wreck.hide_get():
        raise AssertionError(
            "Single-Wreck parent collection hides its geometry"
        )
    if single_wreck.get("bc2_part_name") != "DoorWreck":
        raise AssertionError("Single-Wreck geometry used the wrong part")
    if single_wreck.get("bc2_geometry_wreck_name_count") != 1:
        raise AssertionError("Single-Wreck name count is incorrect")
    if single_wreck.get("bc2_geometry_default_visible") is not True:
        raise AssertionError("Single-Wreck geometry is not default-visible")

    settings.composite_visibility = "SHOW_ALL"
    show_all_root = blender_addon._new_collection(
        context,
        "BC2_TestVehicle_ShowAll",
    )
    show_all_component = blender_addon._new_child_collection(
        blender_addon._new_child_collection(show_all_root, "Components"),
        "00_Test_Mesh",
    )
    show_all_objects = blender_addon._create_mesh_objects(
        context,
        parsed,
        asset,
        settings,
        collection=show_all_component,
        split_parts=True,
        composite_parts=composite_parts,
    )
    show_all_parts = next(
        child
        for child in show_all_component.children
        if child.name.startswith("Parts")
    )
    if any(
        child.hide_viewport or child.hide_render
        for child in show_all_parts.children
    ):
        raise AssertionError("Show All hid a composite part collection")
    if any(
        obj.hide_viewport or obj.hide_render or obj.hide_get()
        for obj in show_all_objects
    ):
        raise AssertionError("Show All hid imported composite geometry")
    show_all_wreck = next(
        obj
        for obj in show_all_objects
        if "wreckparttail_wreck" in obj.name.casefold()
    )
    if (
        show_all_wreck.get("bc2_geometry_default_visible") is not False
        or show_all_wreck.get("bc2_geometry_state") != "DESTROYED"
    ):
        raise AssertionError("Show All discarded default visibility metadata")


def _test_terrain(context):
    parsed = TerrainMesh(
        bounds=(0.0, 0.0, 0.0, 1.0, 2.0, 1.0),
        source_resolution=2,
        sample_endian="<",
        positions=(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 2.0),
        ),
        faces=((0, 1, 2),),
    )
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=2.0,
        flip_v=True,
    )
    asset = {
        "path": "Levels/Test/Terrain.res",
        "archive_path": "Dist/Test.fbrb",
    }
    obj = blender_addon._create_terrain_object(
        context, parsed, asset, settings
    )
    _assert_vector(obj.data.vertices[2].co, (0.0, -2.0, 4.0))
    snow_path = "Terrains/MP_001/Textures/MP001_SnowRough3_C"
    occlusion_path = "Terrains/MP_001/Textures/MP001_AmbientOcclusion"
    database = ShaderDatabase(
        materials=(
            ShaderMaterial(
                key="Terrains/MP_001/MP_001/Ground",
                textures=(
                    ShaderTextureBinding(
                        index=0,
                        path=snow_path,
                        parameters=("texture_Texture",),
                    ),
                    ShaderTextureBinding(
                        index=1,
                        path=occlusion_path,
                        parameters=("texture_Texture",),
                    ),
                ),
            ),
        ),
        trailing_bytes=0,
    )
    candidates = blender_addon._terrain_shader_texture_paths(
        database,
        "Terrains/MP_001/MP_001-MaterialMap.res",
    )
    if snow_path not in candidates or occlusion_path in candidates:
        raise AssertionError("Terrain color candidates were classified incorrectly")
    if (
        blender_addon._terrain_layer_texture("Snow", candidates)
        != snow_path
        or blender_addon._terrain_layer_texture(
            "UnverifiedLayer",
            candidates,
        )
        is not None
    ):
        raise AssertionError("Terrain layer texture selection is incorrect")


def _evaluate(expression, leaf):
    """Reference value of an expression, following the shader's own rules."""
    if expression.value is not None:
        return expression.value
    operations = {
        "add": lambda a, b: a + b,
        "mul": lambda a, b: a * b,
        "div": lambda a, b: a / b,
        "min": min,
        "max": max,
        "lt": lambda a, b: float(a < b),
        "eq": lambda a, b: float(a == b),
        "select": lambda condition, a, b: a if condition else b,
        "sqrt": math.sqrt,
        "exp2": lambda a: 2.0**a,
        "log2": math.log2,
        "frac": lambda a: a - math.floor(a),
        "floor": math.floor,
        "sin": math.sin,
        "cos": math.cos,
    }
    if expression.op not in operations:
        return leaf(expression)
    return operations[expression.op](
        *(_evaluate(argument, leaf) for argument in expression.args)
    )


def _test_expression_nodes():
    """Render shader expressions and compare them with their exact values."""
    graph = ExpressionGraph()
    constant, node = graph.constant, graph.node
    x, height, z = (node("position", axis) for axis in range(3))
    ramp = graph.add(graph.mul(x, constant(0.25)), constant(1.0))
    wave = node("frac", graph.mul(z, constant(0.3)))
    camera = graph.subtract(node("camera", 1), height)

    def texel(channel):
        # Texel centers of a 4 x 4 image, four world units across.
        return node(
            "texture",
            7,
            channel,
            *(
                graph.mul(
                    graph.add(node("floor", axis), constant(0.5)),
                    constant(0.25),
                )
                for axis in (x, z)
            ),
        )

    surfaces = (
        (
            graph.select(graph.less(wave, constant(0.5)), ramp, wave),
            graph.divide(wave, ramp),
            graph.square_root(graph.maximum(ramp, wave)),
        ),
        (
            node("exp2", graph.minimum(x, constant(1.0))),
            node("log2", graph.add(ramp, constant(2.0))),
            graph.mul(node("sin", x), node("cos", z)),
        ),
        (texel(0), texel(1), texel(2)),
        (texel(3), node("mask", 0), node("mask", 3)),
        (
            graph.add(graph.mul(x, constant(0.1)), height),
            graph.add(graph.mul(z, constant(0.1)), height),
            graph.mul(camera, constant(0.01)),
        ),
        (
            node("slope", 0),
            node("slope", 2),
            graph.equal(node("floor", x), constant(1.0)),
        ),
        # Vertex values, for example the weights of blended layers.
        (
            node("mesh_value", 8, 8, 1),
            node("mesh_value", 8, 8, 3),
            graph.mul(node("mesh_value", 20, 4, 0), constant(0.5)),
        ),
        # Object shaders: the mesh is moved before this one is drawn.
        (
            graph.mul(x, constant(0.1)),
            node("normal", 2),
            node("mesh_uv", 28, 1),
        ),
    )
    scene = bpy.data.scenes.new("Expression test")
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.cycles.filter_width = 0.01
    scene.render.resolution_x = scene.render.resolution_y = 8
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    camera_data = bpy.data.cameras.new("Expression test")
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = 4.0
    camera_object = bpy.data.objects.new("Expression test", camera_data)
    camera_object.location = (2.0, -2.0, 20.0)
    scene.collection.objects.link(camera_object)
    scene.camera = camera_object
    # A slope of 0.5 along X and -0.25 along Frostbite Z.
    mesh = bpy.data.meshes.new("Expression test")
    mesh.from_pydata(
        [
            (px, -pz, 1.0 + 0.5 * px - 0.25 * pz)
            for px, pz in ((-1, -1), (-1, 5), (5, 5), (5, -1))
        ],
        [],
        [(0, 1, 2, 3)],
    )
    # The second UV map holds a tenth of Frostbite Z, stored upside down.
    mesh.uv_layers.new(name="UVMap")
    mesh.uv_layers.new(name="UV1").data.foreach_set(
        "uv", [value for pz in (-1, 5, 5, -1) for value in (0, 1 - pz * 0.1)]
    )
    corners = ((-1, -1), (-1, 5), (5, 5), (5, -1))
    subset = MeshSubset(
        name="Expression test",
        positions=((0.0, 0.0, 0.0),) * 4,
        faces=(),
        uvs=(),
        influences=(),
        vertex_stride=36,
        vertex_data=b"".join(
            struct.pack("<8x4e4x4f", 9, px * 0.1, 9, pz * 0.2, pz, 9, 9, 9)
            for px, pz in corners
        ),
    )
    reader = bpy.data.materials.new("Expression test values")
    reader["bc2_vertex_values"] = "[[8,8],[20,4]]"
    blender_addon._add_vertex_values(mesh, "<", (subset,), (reader,))
    test_object = bpy.data.objects.new("Expression test", mesh)
    scene.collection.objects.link(test_object)
    image = bpy.data.images.new("Expression test", 4, 4, alpha=True)
    image.colorspace_settings.name = "Non-Color"
    image.alpha_mode = "CHANNEL_PACKED"
    texels = [
        [
            [round((row * 4 + column) * step % 256) / 255 for step in
             (7, 11, 13, 5)]
            for column in range(4)
        ]
        for row in range(4)
    ]
    # Blender stores the bottom row first.
    image.pixels = [
        value for row in reversed(texels) for pixel in row for value in pixel
    ]
    masks = TerrainLayerMasks(0.0, 0.0, 2.0, 2, 4, 4, b"")

    def texel_at(u, v, channel):
        return texels[int(v * 4) % 4][int(u * 4) % 4][channel]

    material = bpy.data.materials.new("Expression test")
    mesh.materials.append(material)
    with tempfile.TemporaryDirectory(prefix="bc2-expressions-") as temporary:
        for index, color in enumerate(surfaces):
            material.use_nodes = True
            nodes = material.node_tree.nodes
            nodes.clear()
            emission = nodes.new("ShaderNodeEmission")
            target = nodes.new("ShaderNodeOutputMaterial")
            material.node_tree.links.new(
                emission.outputs[0], target.inputs["Surface"]
            )
            moved = index == len(surfaces) - 1
            if moved:
                test_object.location.x = 0.5
            builder = ExpressionNodes(
                material.node_tree,
                ShaderSurface(color, graph.one, graph),
                images={7: image},
                mask_image=(image, masks),
                axis_conversion=True,
                unit_scale=1.0,
                uv_flipped=moved,
                mesh_uv_maps={28: "UV1"},
                world_space=moved,
            )
            builder.connect(builder.color_socket(), emission.inputs["Color"])
            scene.render.filepath = str(Path(temporary) / f"{index}.exr")
            bpy.ops.render.render(scene=scene.name, write_still=True)
            rendered = bpy.data.images.load(scene.render.filepath)
            pixels = list(rendered.pixels)
            for row in range(8):
                for column in range(8):
                    px, pz = (column + 0.5) / 2, (7.5 - row) / 2
                    py = 1.0 + 0.5 * px - 0.25 * pz
                    position = (px, py, pz)

                    def leaf(expression):
                        op, args = expression.op, expression.args
                        if op == "position":
                            return position[args[0]]
                        if op == "camera":
                            return 20.0
                        if op == "normal":
                            return (-0.5, 1, 0.25)[args[0]] / 1.3125**0.5
                        if op == "mesh_uv":
                            return pz * 0.1
                        if op == "mesh_value":
                            return {
                                (8, 1): px * 0.1,
                                (8, 3): pz * 0.2,
                                (20, 0): pz,
                            }[args[0], args[2]]
                        if op == "slope":
                            return (0.5, None, -0.25)[args[0]]
                        if op == "mask":
                            # Sampling stays inside each two-pixel cell.
                            # These pixel centers sit between two texels.
                            total = 0.0
                            for du in (0, 1):
                                for dv in (0, 1):
                                    weights = 1.0
                                    taps = []
                                    for value, step in ((px, du), (pz, dv)):
                                        cell = math.floor(value / 2)
                                        inside = min(
                                            max(value / 2 - cell, 0.25), 0.75
                                        )
                                        point = (cell + inside) * 2 - 0.5
                                        first = math.floor(point)
                                        part = point - first
                                        weights *= part if step else 1 - part
                                        taps.append(min(first + step, 3))
                                    if weights:
                                        total += weights * texels[taps[1]][
                                            taps[0]
                                        ][args[0]]
                            return total
                        u, v = (
                            _evaluate(argument, leaf) for argument in args[2:]
                        )
                        return texel_at(u, v, args[1])

                    offset = (row * 8 + column) * 4
                    for channel, expression in enumerate(color):
                        expected = _evaluate(expression, leaf)
                        actual = pixels[offset + channel]
                        if abs(actual - expected) > 0.01:
                            raise AssertionError(
                                f"Expression {expression} rendered as "
                                f"{actual:.4f}, expected {expected:.4f} at "
                                f"{position}"
                            )
            bpy.data.images.remove(rendered)
    bpy.data.scenes.remove(scene)


def _render_values(scene, width: int, height: int):
    """Render one noise-free frame and return its rows from the bottom."""
    scene.render.engine = "CYCLES"
    scene.cycles.use_denoising = False
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    with tempfile.TemporaryDirectory(prefix="bc2-render-") as temporary:
        scene.render.filepath = str(Path(temporary) / "frame.exr")
        bpy.ops.render.render(scene=scene.name, write_still=True)
        image = bpy.data.images.load(scene.render.filepath)
        pixels = list(image.pixels)
        bpy.data.images.remove(image)
    return [
        [pixels[(row * width + column) * 4:][:3] for column in range(width)]
        for row in range(height)
    ]


def _test_level_weather():
    """Surfaces and the sky render with the light the game shaders compute."""
    key, top, bottom = (2.0, 1.0, 0.5), (0.2, 0.3, 0.4), (0.4, 0.2, 0.1)
    weather = LevelWeather(
        state="weather/test/day",
        choice="spawn",
        spawn_states=("weather/test/day",),
        sun_direction=sun_direction(30.0, 130.0),
        key_color=key,
        top_color=top,
        bottom_color=bottom,
        sky_constants={},
        panorama_path=None,
        panorama_alpha_path=None,
        fog_points=((0.1, 0.0), (0.3, 0.25), (0.5, 0.5)),
        view_distance=1000.0,
    )
    scene = bpy.data.scenes.new("Weather test")
    diagnostics = []

    def sky_color(tree, *_):
        # Half of the direction, plus a power of zero below the horizon.
        graph = ExpressionGraph()
        direction = [graph.node("direction", axis) for axis in range(3)]
        power = graph.node(
            "exp2",
            graph.mul(
                graph.node("log2", graph.maximum(direction[1], graph.zero)),
                graph.constant(2.0),
            ),
        )
        half = graph.constant(0.5)
        builder = ExpressionNodes(
            tree,
            ShaderSurface(
                (
                    graph.add(graph.mul(direction[0], half), half),
                    power,
                    graph.add(graph.mul(direction[2], half), half),
                ),
                graph.one,
                graph,
            ),
            images={},
            axis_conversion=True,
            unit_scale=1.0,
        )
        return builder.color_socket()

    with patch.object(blender_addon, "_sky_nodes", sky_color):
        sun, world = blender_addon._create_weather(
            SimpleNamespace(scene=scene),
            None,
            SimpleNamespace(name="TEST", weather=weather),
            None,
            (),
            SimpleNamespace(axis_conversion=True, unit_scale=0.5),
            diagnostics,
            {},
            scene.collection,
            import_textures=True,
        )
    if diagnostics or scene.world != world:
        raise AssertionError(f"Unexpected weather result: {diagnostics}")
    mist = world.mist_settings
    if abs(mist.start - 50.0) > 0.01 or abs(mist.depth - 400.0) > 0.01:
        raise AssertionError(f"Mist range is {mist.start}, {mist.depth}")

    camera_data = bpy.data.cameras.new("Weather test")
    camera = bpy.data.objects.new("Weather test", camera_data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera_data.type = "PANO"
    camera_data.panorama_type = "EQUIRECTANGULAR"
    camera.rotation_euler = (math.pi / 2, 0.0, 0.0)
    scene.cycles.samples = 1
    scene.cycles.pixel_filter_type = "BOX"
    scene.cycles.filter_width = 0.01
    rows = _render_values(scene, 16, 8)
    for row in range(8):
        polar = math.pi * (1.0 - (row + 0.5) / 8)
        for column in range(16):
            # The camera looks along Blender +Y, which is Frostbite -Z.
            turn = 2.0 * math.pi * ((column + 0.5) / 16 - 0.5)
            x = math.sin(polar) * math.sin(turn)
            z = -math.sin(polar) * math.cos(turn)
            expected = (
                x / 2 + 0.5, max(math.cos(polar), 0.0) ** 2, z / 2 + 0.5
            )
            if any(
                abs(actual - value) > 0.02
                for actual, value in zip(rows[row][column], expected)
            ):
                raise AssertionError(
                    f"Sky is {rows[row][column]} at {row}, {column}, "
                    f"expected {expected}"
                )

    # A tilted wall that faces the sun at an angle, seen head on.
    normal = Vector((-0.6, -0.1, 0.4)).normalized()
    mesh = bpy.data.meshes.new("Weather test")
    mesh.from_pydata(
        [(-9, -9, 0), (9, -9, 0), (9, 9, 0), (-9, 9, 0)], [], [(0, 1, 2, 3)]
    )
    material = bpy.data.materials.new("Weather test")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    diffuse = nodes.new("ShaderNodeBsdfDiffuse")
    diffuse.inputs["Color"].default_value = (0.5, 0.5, 0.5, 1.0)
    material.node_tree.links.new(
        diffuse.outputs[0],
        nodes.new("ShaderNodeOutputMaterial").inputs["Surface"],
    )
    mesh.materials.append(material)
    wall = bpy.data.objects.new("Weather test", mesh)
    rotation = normal.to_track_quat("Z", "Y").to_euler()
    wall.rotation_euler = camera.rotation_euler = rotation
    camera.location = normal * 5.0
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = 1.0
    scene.collection.objects.link(wall)
    scene.cycles.samples = 4096
    scene.cycles.max_bounces = 0
    color = _render_values(scene, 4, 4)
    x, y, z = weather.sun_direction
    toward_sun = -(normal.x * x + normal.z * y - normal.y * z)
    if not 0.2 < toward_sun < 0.9:
        raise AssertionError("The wall does not test the angle to the sun")
    for channel in range(3):
        actual = sum(pixel[channel] for row in color for pixel in row) / 16
        expected = 0.5 * (
            toward_sun * key[channel]
            + bottom[channel]
            + (top[channel] - bottom[channel]) * (0.5 + 0.5 * normal.z)
        )
        if abs(actual - expected) > 0.02 * expected:
            raise AssertionError(
                f"Lit wall is {actual:.4f}, expected {expected:.4f}"
            )
    bpy.data.scenes.remove(scene)


def _test_visual_terrain():
    """Terrain faces use their cell's layers, and decals skip empty shaders."""
    graph = ExpressionGraph()
    builder = object.__new__(blender_addon._VisualTerrainBuilder)
    builder.settings = SimpleNamespace(
        axis_conversion=True, unit_scale=1.0, flip_v=True
    )
    builder.import_textures = True
    builder.use_source_materials = True
    builder.level_name = "Test"
    builder.shader_database = ShaderDatabase(materials=(), trailing_bytes=0)
    builder.diagnostics = []
    builder.materials = {}
    known = bpy.data.materials.new("Known layers")
    builder.materials["terrains/test/known", None] = known
    road = bpy.data.materials.new("Road")
    builder.materials["decal", "road"] = (road, True)
    builder.materials["decal", "empty"] = (None, False)

    def section(shader, first, order):
        return TerrainDecalSection(
            shader, "", "", first, 1, (0.0,) * 6, order
        )

    decals = TerrainDecalMesh(
        sections=(section("Empty", 0, 0), section("Road", 3, 2)),
        positions=(
            (0, 0, 0), (1, 0, 0), (0, 0, 1), (4, 2, 0), (4, 2, 4), (8, 2, 0)
        ),
        uvs=((0, 0), (0, 0), (0, 0), (0, 0), (0.5, 3), (1, 0)),
        colors=((0, 0, 0, 0),) * 3 + ((0.1, 0.2, 0.3, 0.5),) * 3,
        indices=(0, 1, 2, 3, 4, 5),
    )
    tile = TerrainLayerTile(
        bounds=(0, 0, 0, 2, 10, 2),
        slot_pitch=66,
        slot_border=1,
        slots_across=1,
        slots_down=1,
        grid=2,
        slots=(0,) * 16,
        cells_per_slot=bytes(16),
        combinations=bytes((0, 1, 1, 1)),
        heightfield="Terrains/Test/Test.Heightfield-000",
        mask_atlas="",
    )
    builder.terrain = VisualTerrain(
        (decals,),
        (None,),
        (
            TerrainCombination("Terrains/Test/Known", "", 1, 0, ()),
            TerrainCombination("Terrains/Test/Missing", "", 1, 0, ()),
        ),
        (tile,),
    )
    builder.tiles = {"terrains/test/test.heightfield-000": 0}
    parsed = TerrainMesh(
        bounds=(0.0, 0.0, 0.0, 2.0, 10.0, 2.0),
        source_resolution=3,
        sample_endian="<",
        positions=tuple(
            (float(x), float(z), 0.0) for z in range(3) for x in range(3)
        ),
        faces=tuple(
            face
            for z in range(2)
            for x in range(2)
            for corner in (z * 3 + x,)
            for face in (
                (corner, corner + 3, corner + 4),
                (corner, corner + 4, corner + 1),
            )
        ),
    )
    obj = blender_addon._create_terrain_object(
        bpy.context,
        parsed,
        {
            "path": "Terrains/Test/Test.Heightfield-000.res",
            "archive_path": "Dist/Test.fbrb",
        },
        builder.settings,
    )
    fallback = bpy.data.materials.new("Fallback")
    if builder.assign_layers(obj, parsed, lambda: fallback) != 1:
        raise AssertionError("An undecoded layer combination was not counted")
    if [slot.material for slot in obj.material_slots] != [known, fallback]:
        raise AssertionError("Terrain layer material slots are incorrect")
    if [p.material_index for p in obj.data.polygons] != [0, 0, *(1,) * 6]:
        raise AssertionError("Terrain faces do not follow their layer cells")
    if [item["code"] for item in builder.diagnostics] != ["missing_shader_key"]:
        raise AssertionError("The missing layer shader was not reported")

    (decal,) = builder.create_decals(bpy.context.scene.collection)
    mesh = decal.data
    if len(mesh.vertices) != 3 or list(mesh.materials) != [road]:
        raise AssertionError("Decals that draw nothing were not left out")
    lift = blender_addon._DECAL_LIFT + 2 * blender_addon._DECAL_ORDER_LIFT
    _assert_vector(mesh.vertices[1].co, (4.0, -4.0, 2.0 + lift))
    if json.loads(decal["bc2_decal_sections_not_drawn"]) != ["Empty"]:
        raise AssertionError("Skipped decals were not recorded")
    stored = mesh.attributes[blender_addon._DECAL_VERTEX_ATTRIBUTE].data[0]
    if abs(stored.color[3] - 0.5) > 1e-6:
        raise AssertionError("Decal vertex opacity was not preserved")

    # Multiplied decals tint what is behind them instead of covering it.
    surface = ShaderSurface(
        (graph.constant(0.5),) * 3, graph.one, graph
    )
    program = SimpleNamespace(textures=())
    for flags, linked in ((0x2001, "BSDF_TRANSPARENT"), (0x401, "BSDF_PRINCIPLED")):
        material = builder._decal_nodes(
            "Terrains/Test/Puddle",
            program,
            surface,
            ShaderRenderState(flags, 0),
        )
        output = next(
            node
            for node in material.node_tree.nodes
            if node.type == "OUTPUT_MATERIAL"
        )
        if output.inputs["Surface"].links[0].from_node.type != linked:
            raise AssertionError("Decal blend mode was not applied")


def _test_native_image(context):
    with tempfile.TemporaryDirectory(
        prefix="bc2-native-image-"
    ) as temporary:
        repository = SimpleNamespace(source_cache=Path(temporary))
        header = bytearray(92)
        struct.pack_into("<I", header, 8, 10)
        struct.pack_into("<II", header, 16, 2, 2)
        struct.pack_into("<I", header, 28, 1)
        struct.pack_into("<I", header, 32, 4)
        asset = {
            "path": "Textures/Test/L8.res",
            "archive_path": "Dist/Test.fbrb",
            "platform": "pc",
        }
        image, _, converted = blender_addon._import_texture(
            context,
            repository,
            asset,
            bytes(header) + b"\x00\x40\x80\xff",
        )
        if image.source != "FILE":
            raise AssertionError(
                "DDS image is not using Blender's FILE source"
            )
        if tuple(image.size) != (2, 2) or converted.format_name != "L8":
            raise AssertionError("Native DDS image dimensions are incorrect")
        if image.packed_file is not None:
            raise AssertionError(
                "Native DDS import unexpectedly packed the image"
            )
        filepath = Path(bpy.path.abspath(image.filepath))
        if filepath.suffix.casefold() != ".dds":
            raise AssertionError(
                "Native image is not backed by the DDS cache"
            )

        if image.alpha_mode != "CHANNEL_PACKED":
            raise AssertionError("Texture alpha would darken its colors")

        def texture(format_code, size, payload, flag):
            header = bytearray(92)
            struct.pack_into("<I", header, 4, flag)
            struct.pack_into("<I", header, 8, format_code)
            struct.pack_into("<II", header, 16, size, size)
            struct.pack_into("<I", header, 28, 1)
            struct.pack_into(
                "<I", header, 32, len(payload) // (6 if flag else 1)
            )
            return bytes(header) + payload

        # Solid red, green, blue, white, black and yellow DXT1 faces.
        colors = (0xF800, 0x07E0, 0x001F, 0xFFFF, 0x0000, 0xFFE0)
        cube_asset = {**asset, "path": "Textures/Test/Cube.res"}
        cube_raw = texture(
            0,
            4,
            b"".join(struct.pack("<HHI", c, c, 0) for c in colors),
            1,
        )
        cube, _ = blender_addon._load_texture_image(
            repository, cube_asset, cube_raw
        )
        if tuple(cube.size) != (4, 24):
            raise AssertionError("Cube map did not load as a six-face strip")
        if [round(v) for v in cube.pixels[-4:]] != [1, 0, 0, 1]:
            raise AssertionError("Cube map does not start with its +X face")

        # Archives can hold different data under one path. Each keeps its own
        # image, and equal data shares one.
        path_asset = {**asset, "path": "Textures/Test/Shared.res"}
        red, blue = (
            texture(0, 4, struct.pack("<HHI", color, color, 0), 0)
            for color in (0xF800, 0x001F)
        )
        first, second, again = (
            blender_addon._load_texture_image(repository, path_asset, raw)[0]
            for raw in (red, blue, red)
        )
        if first == second or first != again:
            raise AssertionError("Texture cache confused two contents")
        first.reload()
        for loaded, expected in ((first, [1, 0, 0]), (second, [0, 0, 1])):
            if [round(value) for value in loaded.pixels[:3]] != expected:
                raise AssertionError("Texture cache returned another texture")

        # A transparent texel keeps its color.
        packed, _ = blender_addon._load_texture_image(
            repository,
            {**asset, "path": "Textures/Test/Packed.res"},
            texture(9, 1, bytes((0, 0, 255, 0)), 0),
        )
        if packed.alpha_mode != "CHANNEL_PACKED" or [
            round(value) for value in packed.pixels[:4]
        ] != [1, 0, 0, 0]:
            raise AssertionError("Zero alpha changed the stored color")

        # Single-channel BC4: the value reaches every color channel.
        header = bytearray(92)
        struct.pack_into(">I", header, 8, 3)
        struct.pack_into(">II", header, 16, 4, 4)
        struct.pack_into(">II", header, 28, 1, 8192)
        block = bytes((128, 0, 0, 0, 0, 0, 0, 0))
        stored = b"".join(block[i : i + 2][::-1] for i in range(0, 8, 2))
        mask, converted = blender_addon._load_texture_image(
            repository,
            {
                **asset,
                "path": "Textures/Test/Mask.res",
                "platform": "xbox360",
            },
            bytes(header) + stored.ljust(8192, b"\0"),
            non_color=True,
        )
        if converted.format_name != "BC4" or any(
            abs(value - 128 / 255) > 0.01 for value in mask.pixels[:3]
        ):
            raise AssertionError("BC4 mask did not load as a gray image")

        pixels = (
            (0.25, 0.5, 2.0, 1.0),
            (1.0, 0.0, 0.0, 1.0),
            (0.0, 1.0, 0.0, 1.0),
            (8.0, 4.0, 2.0, 1.0),
        )
        hdr, _ = blender_addon._load_texture_image(
            repository,
            {**asset, "path": "Textures/Test/Sky.res"},
            texture(
                13, 2, b"".join(struct.pack("<4e", *p) for p in pixels), 0
            ),
        )
        # Blender stores rows bottom-up.
        expected = [v for i in (2, 3, 0, 1) for v in pixels[i]]
        if not hdr.is_float or list(hdr.pixels) != expected:
            raise AssertionError("RGBA16F texture lost its HDR pixel values")


def _test_python_fallback():
    mesh = bpy.data.meshes.new("FallbackMesh")
    numpy_module = blender_addon._np
    try:
        blender_addon._np = None
        blender_addon._populate_triangle_mesh(
            mesh,
            (
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
            ),
            ((0, 1, 2),),
            uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
            smooth=True,
        )
    finally:
        blender_addon._np = numpy_module
    if (
        len(mesh.vertices),
        len(mesh.polygons),
        len(mesh.uv_layers),
    ) != (3, 1, 1):
        raise AssertionError("Pure-Python Blender mesh fallback failed")


def _map_transform(x, y, z):
    values = [0.0] * 16
    values[0] = 1.0
    values[5] = 1.0
    values[10] = 1.0
    values[12] = x
    values[13] = y
    values[14] = z
    values[15] = 1.0
    return FrostbiteTransform(tuple(values))


def _test_stored_normals():
    tilted = (0.6, 0.0, 0.8)
    subset = MeshSubset(
        name="Lit",
        positions=((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
        faces=((0, 1, 2),),
        uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        influences=((), (), ()),
        vertex_stride=32,
        normals=(tilted, (0.0, 1.0, 0.0), (0.0, 0.0, 0.0)),
        normal_offset=8,
    )
    plain = replace(subset, name="Plain", normals=(), normal_offset=None)
    settings = SimpleNamespace(
        axis_conversion=True, unit_scale=2.0, flip_v=True
    )
    mesh = blender_addon._combined_level_mesh(
        MeshAsset(mesh_type=0, endian="<", subsets=(subset, plain)),
        "StoredNormals",
        settings,
    )
    # Source +Y is up, so it becomes Blender +Z. A zero vector and a subset
    # without normals both keep the geometric normal.
    up = (0.0, 0.0, 1.0)
    expected = ((0.6, -0.8, 0.0), up, up, up, up, up)

    def check(target):
        for loop, normal in zip(target.loops, target.corner_normals):
            for actual, wanted in zip(
                normal.vector, expected[loop.vertex_index]
            ):
                if abs(actual - wanted) > 1e-3:
                    raise AssertionError(
                        f"Stored normal {loop.vertex_index} is "
                        f"{tuple(normal.vector)}"
                    )

    check(mesh)
    if json.loads(mesh["bc2_normal_offsets"]) != [8, None]:
        raise AssertionError("Normal offsets were not recorded")
    with tempfile.TemporaryDirectory() as directory:
        path = str(Path(directory) / "normals.blend")
        bpy.data.libraries.write(path, {mesh})
        with bpy.data.libraries.load(path) as (source, target):
            target.meshes = list(source.meshes)
        check(target.meshes[0])
        bpy.data.meshes.remove(target.meshes[0])
    numpy_module = blender_addon._np
    blender_addon._np = None
    try:
        fallback = blender_addon._combined_level_mesh(
            MeshAsset(mesh_type=0, endian="<", subsets=(subset, plain)),
            "StoredNormalsFallback",
            settings,
        )
    finally:
        blender_addon._np = numpy_module
    check(fallback)
    bpy.data.meshes.remove(mesh)
    bpy.data.meshes.remove(fallback)


def _test_source_render_state():
    color = ShaderTextureBinding(3, "Textures/Test/Metal_C")
    grille = ShaderTextureBinding(4, "Textures/Test/Dt_Mesh")
    noise = ShaderTextureBinding(5, "Textures/TestNoise2")
    bindings = (color, grille, noise)
    roles = ("COLOR", "DETAIL", "NOISE")
    cutout_name = SurfaceShader("Barbwire_Metal", "", "Test/Barbwire_Metal")
    plain_name = SurfaceShader("Bars", "", "Test/Bars")
    metal, mesh, fade = "Textures/Test/metal_c", "Textures/Test/Dt_Mesh", (
        "Textures/TestNoise2",
        0,
    )

    def build(surface, flags, sources):
        material = bpy.data.materials.new("RenderState")
        nodes, links, shader = blender_addon._material_nodes(material)
        texture_nodes = []
        for binding, role in zip(bindings, roles):
            node = nodes.new("ShaderNodeTexImage")
            node.name = binding.path
            texture_nodes.append((binding, role, node))
        diagnostics = []
        blender_addon._apply_render_state(
            material,
            surface,
            ShaderMaterial("Test", bindings, (), sources),
            roles,
            ShaderRenderState(flags, 51) if flags is not None else None,
            nodes,
            links,
            shader,
            texture_nodes,
            diagnostics,
            texture_nodes[0][2],
        )
        alpha = shader.inputs["Alpha"]
        source = alpha.links[0].from_node if alpha.is_linked else None
        return material, source, [item["code"] for item in diagnostics]

    # The state wins over a cutout-like name.
    _, source, codes = build(cutout_name, 0x180, ())
    if source is not None or codes:
        raise AssertionError("Opaque source state was cut out by its name")

    # Alpha test on a non-alpha channel, ignoring the distance-fade noise.
    material, source, codes = build(plain_name, 0x190, ((mesh, 1), fade))
    separate = material.node_tree.nodes.get("BC2 source coverage channel")
    if (
        codes
        or source is None
        or source.operation != "GREATER_THAN"
        or abs(source.inputs[1].default_value - 0.2) > 1e-6
        or source.inputs[0].links[0].from_socket != separate.outputs[1]
        or separate.inputs[0].links[0].from_node.name != grille.path
        or material.surface_render_method != "DITHERED"
    ):
        raise AssertionError("Alpha-test channel or cutoff is incorrect")

    material, source, codes = build(plain_name, 0x581, ((metal, 3),))
    if codes or source is None or source.name != color.path:
        raise AssertionError("Blended color alpha was not connected")

    _, source, codes = build(plain_name, 0x190, (fade,))
    if source is not None or codes:
        raise AssertionError("A distance fade must stay opaque")

    _, source, codes = build(plain_name, 0x581, ((metal, 0), (mesh, 1)))
    if source is not None or codes != ["shader_alpha_unresolved"]:
        raise AssertionError("Combined coverage must be reported, not guessed")

    material, source, _ = build(cutout_name, None, ())
    if source is None or not material["bc2_alpha_mode"].startswith("heuristic"):
        raise AssertionError("Name fallback is missing without source state")


def _test_linked_map_geometry(context):
    subsets = (
        MeshSubset(
            name="Body",
            positions=(
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
            ),
            faces=((0, 1, 2),),
            uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
            influences=((), (), ()),
            vertex_stride=32,
            secondary_uvs=((0.1, 0.1), (0.9, 0.1), (0.1, 0.9)),
            uv_offsets=(24, 28),
        ),
        MeshSubset(
            name="Glass",
            positions=(
                (0.0, 0.0, 1.0),
                (1.0, 0.0, 1.0),
                (0.0, 1.0, 1.0),
            ),
            faces=((0, 1, 2),),
            uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
            influences=((), (), ()),
            vertex_stride=32,
            secondary_uvs=((0.2, 0.2), (0.8, 0.2), (0.2, 0.8)),
            uv_offsets=(24, 28),
        ),
    )
    parsed = MeshAsset(mesh_type=1, endian="<", subsets=subsets)
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=2.0,
        flip_v=True,
    )
    definition = MeshDefinition(
        key="mesh",
        reference="Objects/Test/Mesh/GUID",
        name="Objects/Test/Mesh",
        mesh_data_path="Objects/Test/Mesh_lod0_data.res",
        shader_set_reference=None,
        surfaces=(
            SurfaceShader("body", "Shaders/Body/GUID", "Mesh/Shaders/Body"),
            SurfaceShader(
                "glass",
                "Shaders/Glass/GUID",
                "Mesh/Shaders/Glass",
            ),
        ),
    )
    assignments = blender_addon._surface_assignments(parsed, definition)
    if [method for _, method in assignments] != ["name", "name"]:
        raise AssertionError("Map subset-to-surface matching failed")
    naming_mesh = MeshAsset(
        mesh_type=1,
        endian="<",
        subsets=(
            MeshSubset(
                name="lod0_Level01_Env_Leaves",
                positions=subsets[0].positions,
                faces=subsets[0].faces,
                uvs=subsets[0].uvs,
                influences=subsets[0].influences,
                vertex_stride=32,
            ),
            MeshSubset(
                name="export_lod0_ruin_WoodPlanks_NoSoot",
                positions=subsets[1].positions,
                faces=subsets[1].faces,
                uvs=subsets[1].uvs,
                influences=subsets[1].influences,
                vertex_stride=32,
            ),
        ),
    )
    naming_definition = MeshDefinition(
        key="naming",
        reference="Objects/Test/Naming/GUID",
        name="Objects/Test/Naming",
        mesh_data_path="Objects/Test/Naming_lod0_data.res",
        shader_set_reference=None,
        surfaces=(
            SurfaceShader("Leaves", "Shaders/Leaves/GUID", "Mesh/Leaves"),
            SurfaceShader(
                "Env_Leaves",
                "Shaders/EnvLeaves/GUID",
                "Mesh/EnvLeaves",
            ),
            SurfaceShader("Wood", "Shaders/Wood/GUID", "Mesh/Wood"),
            SurfaceShader(
                "WoodPlanks",
                "Shaders/WoodPlanks/GUID",
                "Mesh/WoodPlanks",
            ),
        ),
    )
    naming_assignments = blender_addon._surface_assignments(
        naming_mesh,
        naming_definition,
    )
    if [
        (surface.name, method)
        for surface, method in naming_assignments
    ] != [
        ("Env_Leaves", "suffix"),
        ("WoodPlanks", "contained"),
    ]:
        raise AssertionError("Longest surface-name matching failed")
    database_assignments = blender_addon._surface_assignments(
        naming_mesh,
        replace(
            naming_definition,
            surfaces=(
                SurfaceShader("Env_Leaves", "", "Mesh/Shaders/Env_Leaves"),
                SurfaceShader("WoodPlanks", "", "Mesh/Shaders/WoodPlanks"),
            ),
            surfaces_from_database=True,
        ),
    )
    if [
        (surface and surface.name, method)
        for surface, method in database_assignments
    ] != [("Env_Leaves", "database_name"), (None, "unresolved")]:
        raise AssertionError("A database surface was assigned without its name")
    mesh = blender_addon._combined_level_mesh(
        parsed,
        "LinkedMapMesh",
        settings,
    )
    if [polygon.material_index for polygon in mesh.polygons] != [0, 1]:
        raise AssertionError("Combined map material indices are incorrect")
    if [layer.name for layer in mesh.uv_layers] != ["UVMap", "UV1"]:
        raise AssertionError("Primary and secondary UV layers were not created")
    first, second = (
        [bpy.data.materials.new(f"{look} {part}") for part in range(2)]
        for look in ("Summer", "Winter")
    )
    for index, material in enumerate(first):
        blender_addon._set_material_slot(mesh, index, material)
    variant = mesh.copy()
    for index, material in enumerate(second):
        blender_addon._set_material_slot(variant, index, material)
    for candidate, materials in ((mesh, first), (variant, second)):
        if list(candidate.materials) != materials or [
            polygon.material_index for polygon in candidate.polygons
        ] != [0, 1]:
            raise AssertionError("A mesh variant lost its material slots")
    bpy.data.meshes.remove(variant)
    collection = bpy.data.collections.new("Linked Map Instances")
    context.scene.collection.children.link(collection)
    placements = (
        LevelPlacement(
            guid="A",
            name="Instance",
            source="reference",
            entity_type="Static",
            reference="Blueprint/A",
            mesh_key="mesh",
            transform=_map_transform(1.0, 2.0, 3.0),
            enumeration=1,
        ),
        LevelPlacement(
            guid="B",
            name="Instance",
            source="reference",
            entity_type="Static",
            reference="Blueprint/B",
            mesh_key="mesh",
            transform=_map_transform(4.0, 5.0, 6.0),
            enumeration=2,
        ),
    )
    objects = [
        blender_addon._placement_object(
            collection,
            placement,
            mesh,
            settings,
        )
        for placement in placements
    ]
    if objects[0].data is not objects[1].data:
        raise AssertionError("Map instances do not share mesh data")
    _assert_vector(objects[0].location, (2.0, -6.0, 4.0))
    _assert_vector(objects[1].location, (8.0, -12.0, 10.0))


def _data_names():
    return {
        name: sorted(item.name for item in getattr(bpy.data, name))
        for name in blender_addon._IMPORTED_DATA
    }


def _test_damaged_map(context):
    """Damaged resources leave out what they hold, not the whole map."""
    subset = MeshSubset(
        name="Body",
        positions=((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        faces=((0, 1, 2),),
        uvs=((0.0, 0.0),) * 3,
        influences=((),) * 3,
        vertex_stride=32,
    )
    heightfield = bytearray(49 + 32)
    struct.pack_into(
        "<6f6IB", heightfield, 0, -2, 0, -2, 2, 65535, 2, 4, 0, 0, 1024, 0, 1, 0
    )
    files = {"Good_data.res": b"mesh", "Good.Heightfield-0.res": heightfield}

    def read_asset_path(path, **_):
        if path not in files:
            raise ExtractionError(f"damaged {path}")
        return {"path": path, "archive_path": "A", "platform": "pc"}, bytes(
            files[path]
        )

    repository = SimpleNamespace(
        catalog=SimpleNamespace(find_asset=lambda *_: {"id": 1}),
        read_asset_path=read_asset_path,
        read_shader_database=lambda _id: struct.unpack("<I", b""),
    )
    definitions = tuple(
        MeshDefinition(
            key=name,
            reference=f"{name}/GUID",
            name=name,
            mesh_data_path=f"{name}_data.res",
            shader_set_reference=None,
            surfaces=(SurfaceShader("Body", "Shader/GUID", "Mesh/Shader"),),
        )
        for name in ("Good", "Bad", "Broken")
    )
    files["Broken_data.res"] = b"broken"
    placements = tuple(
        LevelPlacement(
            guid=str(index),
            name=key,
            source="reference",
            entity_type="Static",
            reference=key,
            mesh_key=key,
            transform=_map_transform(1.0, 2.0, 3.0),
            enumeration=index,
        )
        for index, key in enumerate(("Bad", "Good", "Bad", "Broken"))
    )
    scene = LevelScene(
        name="TEST",
        placements=placements,
        meshes=definitions,
        terrain_transform=None,
        heightfield_paths=("Bad.Heightfield-0.res", "Good.Heightfield-0.res"),
        terrain_material_map_path="Bad.MaterialMap.res",
        water_mesh_path="Bad.Water.Mesh.res",
        shader_database_path="Bad.Shaders.res",
        issues=(),
        visual_terrain_path="Bad.Visual.res",
    )
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=1.0,
        flip_v=True,
        include_z_only=False,
        terrain_resolution=4,
        material_mode="FULL",
        create_diagnostics=False,
    )

    def parse(raw, *_, **__):
        if raw != b"broken":
            return MeshAsset(1, "<", (subset,))
        # Blender refuses these faces after the mesh was created.
        return MeshAsset(1, "<", (replace(subset, faces=((0, 1),)),))

    before = _data_names()
    known = set(bpy.data.collections)
    with patch.object(blender_addon, "parse_meshdata", parse):
        result = blender_addon._create_level_scene(
            context, repository, scene, (), settings
        )
        codes = {item["code"] for item in result["diagnostics"]}
        summary = result["summary"]
        if codes != {
            "shader_database_unsupported",
            "shader_database_unavailable",
            "mesh_unsupported",
            "heightfield_unsupported",
            "visual_terrain_unsupported",
            "terrain_material_map_unsupported",
            "water_unsupported",
        }:
            raise AssertionError(f"Damaged map reported {codes}")
        if (
            summary["placements"],
            summary["placements_without_mesh"],
            summary["heightfields"],
        ) != (1, 3, 1):
            raise AssertionError(f"Damaged map gave {summary}")
        if len(bpy.data.meshes) != len(before["meshes"]) + 2:
            raise AssertionError("A damaged mesh was left behind")
        for collection in set(bpy.data.collections) - known:
            bpy.data.collections.remove(collection)

        files.clear()
        try:
            blender_addon._create_level_scene(
                context, repository, scene, (), settings
            )
        except BC2Error as exc:
            if "Nothing of TEST could be imported" not in str(exc):
                raise
        else:
            raise AssertionError("A map without any content was imported")


def _test_failed_import(context):
    """An import that fails leaves the file as it was."""
    scene = context.scene
    marker = bpy.data.objects.new("Kept", None)
    scene.collection.objects.link(marker)
    context.view_layer.objects.active = marker
    marker.select_set(True)
    scene.world = bpy.data.worlds.new("Kept")
    scene.render.fps, scene.frame_end = 25, 99
    scene.frame_set(7)
    selected = set(context.selected_objects)
    before = _data_names()
    reports = []

    def partial_import(*_args, **_kwargs):
        mesh = bpy.data.meshes.new("Partial")
        mesh.materials.append(bpy.data.materials.new("Partial"))
        obj = bpy.data.objects.new("Partial", mesh)
        collection = bpy.data.collections.new("Partial")
        scene.collection.children.link(collection)
        collection.objects.link(obj)
        context.view_layer.objects.active = obj
        marker.select_set(False)
        scene.world = bpy.data.worlds.new("Partial")
        bpy.data.actions.new("Partial").use_fake_user = True
        scene.render.fps, scene.frame_end = 30, 5
        scene.frame_set(1)
        raise failure

    settings = SimpleNamespace(map_name="MP_001", status="")
    operator = SimpleNamespace(
        report=lambda severity, message: reports.append((severity, message))
    )
    for failure in (ExtractionError("bad archive"), struct.error("short")):
        for operator_class in (
            blender_addon.BC2_OT_import_map,
            blender_addon.BC2_OT_import_selected,
        ):
            with patch.multiple(
                blender_addon,
                _settings=lambda _: settings,
                _get_repository=lambda _: SimpleNamespace(kind="PC_ISO"),
                _selected_asset=partial_import,
                index_level_archives=lambda *_: (),
                LevelResolver=partial_import,
            ):
                result = operator_class.execute(operator, context)
            if result != {"CANCELLED"} or reports.pop() != (
                {"ERROR"}, str(failure)
            ):
                raise AssertionError("A failed import was not reported")
            if _data_names() != before:
                raise AssertionError("A failed import left data behind")
            if (
                context.view_layer.objects.active != marker
                or set(context.selected_objects) != selected
                or scene.world.name != "Kept"
                or (scene.render.fps, scene.frame_end, scene.frame_current)
                != (25, 99, 7)
            ):
                raise AssertionError("A failed import changed the scene")


def _test_destroyed_map_parts():
    def subset(name, parts):
        count = 3 * len(parts)
        return MeshSubset(
            name=name,
            positions=tuple((float(i), float(i % 2), 0.0) for i in range(count)),
            faces=tuple((i, i + 1, i + 2) for i in range(0, count, 3)),
            uvs=((0.0, 0.0),) * count,
            influences=((),) * count,
            vertex_stride=48,
            part_indices=tuple(part for part in parts for _ in range(3)),
        )

    parsed = MeshAsset(2, "<", (subset("Wall", (0, 1)), subset("Rubble", (1,))))
    paths = []

    def find_asset(path, _archives):
        paths.append(path)
        return {"id": 1, "platform": "pc"}

    repository = SimpleNamespace(
        catalog=SimpleNamespace(find_asset=find_asset),
        read_asset=lambda *_args, **_kwargs: (
            None,
            b"lod0|Roof\0lod0|Roof_dest\0",
        ),
    )
    definition = MeshDefinition(
        key="mesh",
        reference="Objects/Test/House_Mesh/GUID",
        name="House",
        mesh_data_path="Objects/Test/House_Mesh_lod0_data.res",
        shader_set_reference=None,
        surfaces=(),
        part_states=(("roof", "lost_dest"), ("roof", "roof_dest")),
    )
    diagnostics = []
    result, hidden = blender_addon._with_destruction_state(
        repository, parsed, definition, "INTACT", (), diagnostics
    )
    if paths != ["Objects/Test/House_Mesh.res"] or hidden != ("roof_dest",):
        raise AssertionError("Destroyed map parts were not resolved by name")
    if [len(item.faces) for item in result.subsets] != [1, 0]:
        raise AssertionError("Destroyed map parts were not removed")
    if [item["code"] for item in diagnostics] != [
        "destroyed_part_names_unmatched"
    ]:
        raise AssertionError("Unmatched destroyed parts were not reported")
    mesh = blender_addon._combined_level_mesh(
        result,
        "DestroyedParts",
        SimpleNamespace(axis_conversion=True, unit_scale=1.0, flip_v=True),
    )
    if [polygon.material_index for polygon in mesh.polygons] != [0]:
        raise AssertionError("An emptied subset shifted the material slots")

    # A destroyed object can lose every face and still needs a valid mesh.
    gone = replace(definition, part_states=(("roof", ""), ("roof_dest", "")))
    result, hidden = blender_addon._with_destruction_state(
        repository, parsed, gone, "DESTROYED", (), diagnostics
    )
    mesh = blender_addon._combined_level_mesh(
        result,
        "GoneParts",
        SimpleNamespace(axis_conversion=True, unit_scale=1.0, flip_v=True),
    )
    if hidden != ("roof", "roof_dest") or len(mesh.polygons):
        raise AssertionError("Destroyed parts were not removed")

    # A mesh without parts stays whole and says so, except when intact.
    for state, codes in (
        ("INTACT", []),
        ("DAMAGED", []),
        ("DESTROYED", ["destruction_state_unsupported"]),
    ):
        issues = []
        rigid = replace(parsed, mesh_type=0)
        result, hidden = blender_addon._with_destruction_state(
            repository, rigid, gone, state, (), issues
        )
        if result is not rigid or hidden or [i["code"] for i in issues] != codes:
            raise AssertionError("A mesh without parts changed with its state")


def _test_standalone_destruction_state():
    def field(name, value=None, ref=None):
        return DbxElement(
            "field",
            (("name", name), *((("ref", ref),) if ref else ())),
            value,
        )

    def references(name, *guids):
        return DbxElement(
            "array",
            (("name", name),),
            None,
            tuple(DbxElement("item", (("ref", guid),)) for guid in guids),
        )

    def instance(guid, *children, kind="GameSharedResources.StaticModelEntityData"):
        return DbxElement(
            "instance", (("guid", guid), ("type", kind)), None, children
        )

    def document(kind):
        return DbxDocument(
            DbxElement(
                "partition",
                (),
                None,
                (
                    instance(
                        "E",
                        field("Mesh", ref="Objects/T/House_Mesh/M"),
                        references("Components", "P"),
                        kind=kind,
                    ),
                    instance("P", references("HealthStates", "HI", "LO")),
                    instance("HI", field("Health", "100"), field("MeshName", "Wall")),
                    instance("LO", field("Health", "0"), field("MeshName", "Wall_dest")),
                ),
            )
        )

    paths = []

    def find_asset(path, _archives):
        paths.append(path)
        return {"id": 1, "asset_type": "<non-resource>"}

    repository = SimpleNamespace(
        catalog=SimpleNamespace(find_asset=find_asset),
        read_asset=lambda *_args, **_kwargs: (None, b""),
    )
    asset = {
        "path": "Objects/T/House_Mesh.res",
        "archive_path": "a.fbrb",
        "platform": "pc",
    }
    composite = tuple(
        CompositePart(name, None, None, 0) for name in ("Wall", "Wall_dest", "Debris")
    )
    triangle = MeshSubset(
        name="Wall",
        positions=tuple((float(i), float(i % 2), 0.0) for i in range(9)),
        faces=((0, 1, 2), (3, 4, 5), (6, 7, 8)),
        uvs=((0.0, 0.0),) * 9,
        influences=((),) * 9,
        vertex_stride=48,
        part_indices=(0,) * 3 + (1,) * 3 + (2,) * 3,
    )
    original = blender_addon.parse_dbx
    try:
        for state, kind, visible in (
            ("INTACT", "StaticModelEntityData", {"Wall"}),
            ("DESTROYED", "StaticModelEntityData", {"Wall_dest"}),
            # Vehicles keep the part-name rules, which do not know `_dest`.
            ("DESTROYED", "VehicleEntityData", {"Wall", "Wall_dest"}),
        ):
            blender_addon.parse_dbx = lambda _raw, kind=kind: document(kind)
            settings = SimpleNamespace(
                axis_conversion=True,
                unit_scale=1.0,
                flip_v=True,
                destruction_state=state,
            )
            part_states, hidden = blender_addon._blueprint_part_visibility(
                repository, asset, composite, settings, []
            )
            collection = bpy.data.collections.new("House")
            bpy.context.scene.collection.children.link(collection)
            blender_addon._create_mesh_objects(
                bpy.context,
                MeshAsset(2, "<", (triangle,)),
                asset,
                settings,
                collection=collection,
                split_parts=True,
                composite_parts=composite,
                part_states=part_states,
                hidden_parts=hidden,
            )
            shown = {
                child["bc2_part_name"]
                for child in collection.children_recursive
                if "bc2_part_name" in child and not child.hide_render
            }
            if shown != visible:
                raise AssertionError(f"{state} {kind} shows {shown}")
    finally:
        blender_addon.parse_dbx = original
    if set(paths) != {"Objects/T/House.dbx"}:
        raise AssertionError("The sibling blueprint path is wrong")


def _test_verified_normal_graph():
    material = bpy.data.materials.new("BC2 Normal Graph")
    nodes, links, shader = blender_addon._material_nodes(material)
    image = nodes.new("ShaderNodeTexImage")
    output = blender_addon._dxt5nm_output(
        nodes,
        links,
        image,
        uv_scale=8.0,
        detail_weight=0.4,
    )
    links.new(output, shader.inputs["Normal"])
    if not any(node.type == "NORMAL_MAP" for node in nodes):
        raise AssertionError("DXT5nm graph has no tangent-space transform")
    if not any(
        node.type == "VECT_MATH"
        and node.operation == "NORMALIZE"
        for node in nodes
    ):
        raise AssertionError("DXT5nm graph does not normalize the final normal")
    if not any(
        node.type == "VECT_MATH"
        and node.operation == "MULTIPLY"
        and tuple(node.inputs[1].default_value)[:2] == (8.0, 8.0)
        for node in nodes
    ):
        raise AssertionError("DXT5nm graph does not repeat UVs by eight")
    if not any(
        node.type == "VECT_MATH"
        and node.operation == "SCALE"
        and abs(node.inputs["Scale"].default_value - 0.4) < 1e-6
        for node in nodes
    ):
        raise AssertionError("DXT5nm graph does not apply detail weight 0.4")

    detail = "Textures/_GENERAL/Nm_General_001"
    for shader_key, path, expected in (
        ("A_Mesh/Objects/Weapons/Handheld/MedKit/Shaders/plastic", detail, True),
        ("A_Mesh/Objects/Weapons/Handheld/AmmoBox/Shaders/Plastic", detail, True),
        ("A_Mesh/Objects/Weapons/Handheld/Knife/Shaders/Plastic", detail, False),
        ("A_Mesh/Objects/Weapons/Handheld/MedKit/Shaders/plastic", "Other", False),
    ):
        if (
            blender_addon._has_weighted_detail_normal(shader_key, path)
            is not expected
        ):
            raise AssertionError(f"Wrong detail normal for {shader_key}")

    for build in (
        blender_addon._dxt5nm_output,
        blender_addon._rg_normal_output,
        blender_addon._standard_normal_output,
    ):
        for uv_map in ("UV3", None):
            material = bpy.data.materials.new("BC2 Tangent Layer")
            nodes, links, _ = blender_addon._material_nodes(material)
            image = nodes.new("ShaderNodeTexImage")
            if uv_map:
                image["bc2_uv_map"] = uv_map
            build(nodes, links, image)
            normal_map = next(
                node for node in nodes if node.type == "NORMAL_MAP"
            )
            if normal_map.uv_map != (uv_map or ""):
                raise AssertionError(
                    f"{build.__name__} ignores the texture's UV layer"
                )


def _test_shader_key_alias():
    actual_key = "Objects/Test/Mesh/Objects/Test/Shaders/Wood"
    database = ShaderDatabase(
        materials=(ShaderMaterial(actual_key, ()),),
        trailing_bytes=0,
    )
    material, resolved, match = blender_addon._find_shader_material(
        database,
        "Objects/Test/Mesh/Objects/Test/Shaders/cheap_Wood",
    )
    if material is None or resolved != actual_key or match != "cheap_alias":
        raise AssertionError("Verified cheap_ shader alias was not resolved")
    missing, _, missing_match = blender_addon._find_shader_material(
        database,
        "Objects/Test/Mesh/Objects/Test/Shaders/Missing",
    )
    if missing is not None or missing_match != "missing":
        raise AssertionError("Unknown shader key did not remain unresolved")
    shader_partition = "Objects/Test/Shaders/Tracks"
    component_key = "Objects/Test/TrackMesh/" + shader_partition
    component_database = ShaderDatabase(
        materials=(ShaderMaterial(component_key, ()),),
        trailing_bytes=0,
    )
    material, resolved, match = blender_addon._find_shader_material(
        component_database,
        "Objects/Test/MainMesh/" + shader_partition,
        shader_partition,
    )
    if (
        material is None
        or resolved != component_key
        or match != "shader_reference_suffix"
    ):
        raise AssertionError(
            "Unique component shader partition was not resolved"
        )
    ambiguous_database = ShaderDatabase(
        materials=(
            ShaderMaterial(component_key, ()),
            ShaderMaterial("Objects/Test/OtherMesh/" + shader_partition, ()),
        ),
        trailing_bytes=0,
    )
    material, _, match = blender_addon._find_shader_material(
        ambiguous_database,
        "Objects/Test/MainMesh/" + shader_partition,
        shader_partition,
    )
    if material is not None or match != "missing":
        raise AssertionError(
            "Ambiguous component shader partitions did not remain unresolved"
        )
    surface = SurfaceShader(
        "Tracks",
        shader_partition,
        "Objects/Test/MainMesh/" + shader_partition,
        shader_partition,
    )
    matching_catalog = SimpleNamespace(
        shader_database_material_keys=lambda asset_id: (
            component_key,
        )
    )
    if not blender_addon._catalog_shader_database_matches_surfaces(
        matching_catalog,
        1,
        (surface,),
    ):
        raise AssertionError(
            "Indexed unique shader partition was not selected"
        )
    ambiguous_catalog = SimpleNamespace(
        shader_database_material_keys=lambda asset_id: (
            component_key,
            "Objects/Test/OtherMesh/" + shader_partition,
        )
    )
    if blender_addon._catalog_shader_database_matches_surfaces(
        ambiguous_catalog,
        1,
        (surface,),
    ):
        raise AssertionError(
            "Indexed ambiguous shader partitions were selected"
        )


def _test_shader_driven_vehicle_routes():
    bindings = (
        ShaderTextureBinding(
            2,
            "Objects/Vehicles/Test/Textures/Test_CM",
            ("texture_Texture",),
            4,
        ),
        ShaderTextureBinding(
            3,
            "Textures/_GENERAL/Dt_Dirt_002",
            ("texture_Layer1_Detail2",),
            4,
        ),
        ShaderTextureBinding(
            261,
            "Textures/Sky/Test_RGBA16f",
            ("texture_Environment",),
            9,
        ),
    )
    if blender_addon._binding_roles(bindings) != (
        "COLOR",
        "DETAIL",
        "ENVIRONMENT",
    ):
        raise AssertionError("_CM or reflected cube texture roles are incorrect")
    generic_vehicle_bindings = (
        ShaderTextureBinding(0, "Textures/_GENERAL/RGB_Screen_8"),
        ShaderTextureBinding(1, "Objects/Vehicles/Test/Textures/Test_Dt"),
        ShaderTextureBinding(2, "Objects/Vehicles/Test/Textures/Test_Oc"),
        ShaderTextureBinding(3, "Textures/Vehicles/UsSymbols/Symbols_Us"),
        ShaderTextureBinding(4, "Textures/_ATLAS/EnvMap_BW01"),
    )
    if blender_addon._binding_roles(generic_vehicle_bindings) != (
        "COLOR",
        "DETAIL",
        "OCCLUSION",
        "DECAL",
        "ENVIRONMENT",
    ):
        raise AssertionError("Generic vehicle texture roles are incorrect")
    layout = ShaderVertexLayout(
        b"L" * 16,
        48,
        0xFFFFFF00,
        (
            ShaderVertexField(6, 24, 4, 3, (0, 1)),
            ShaderVertexField(6, 28, 4, 3, (2, 3)),
        ),
    )
    variant = ShaderVariant(
        4,
        426,
        1712,
        0,
        layout,
        ShaderRoutes(
            lambda: (
                (
                    ShaderTextureRoute(
                        2,
                        28,
                        3,
                        (2, 3),
                        (1.0, 1.0),
                        (0.0, 0.0),
                    ),
                    ShaderTextureRoute(
                        3,
                        28,
                        3,
                        (2, 3),
                        (8.0, 8.0),
                        (0.0, 0.0),
                    ),
                ),
                None,
            )
        ),
    )
    shader_material = ShaderMaterial(
        "Objects/Vehicles/Test/Shaders/Main",
        bindings,
        (variant,),
    )
    selected = blender_addon._shader_variant_for_subset(
        shader_material,
        48,
        (24, 28, 32, 40),
    )
    color_route = blender_addon._shader_binding_route(
        selected,
        bindings[0],
    )
    detail_route = blender_addon._shader_binding_route(
        selected,
        bindings[1],
    )
    if (
        color_route is None
        or detail_route is None
        or blender_addon._uv_map_for_offset(
            (24, 28, 32, 40),
            color_route.uv_offset,
        )
        != "UV1"
        or detail_route.scale != (8.0, 8.0)
    ):
        raise AssertionError("Shader-derived physical UV routing is incorrect")

    surface = SurfaceShader(
        "Main",
        "objects/vehicles/test/shaders/main/reference",
        shader_material.key,
    )
    cache = {}
    first = blender_addon._surface_material(
        None,
        surface,
        ShaderDatabase((shader_material,), 0, (layout,)),
        (),
        cache,
        {},
        [],
        False,
        settings=None,
        vertex_stride=48,
        uv_offsets=(24, 28),
    )
    second = blender_addon._surface_material(
        None,
        surface,
        ShaderDatabase((shader_material,), 0, (layout,)),
        (),
        cache,
        {},
        [],
        False,
        settings=None,
        vertex_stride=48,
        uv_offsets=(28, 24),
    )
    if first is second:
        raise AssertionError("Material cache is not declaration-aware")
    definition = MeshDefinition(
        key="test",
        reference="objects/vehicles/test/reference",
        name="Objects/Vehicles/Test/MainMesh",
        mesh_data_path="Objects/Vehicles/Test/MainMesh_lod0_data.res",
        shader_set_reference=None,
        surfaces=(surface,),
    )
    declared_offsets = blender_addon._shader_uv_offsets_by_mesh(
        (definition,),
        ShaderDatabase((shader_material,), 0, (layout,)),
    )
    if declared_offsets != {
        definition.mesh_data_path.casefold(): {48: (24, 28)}
    }:
        raise AssertionError("Shader layout UV candidates were not collected")


def _test_reflected_material_roles():
    bark = (
        ShaderTextureBinding(
            1,
            "Vegetation/Jungle/Textures/Bark_2_Nm",
            ("texture_Texture",),
        ),
        ShaderTextureBinding(
            2,
            "Vegetation/Jungle/Textures/Bark_2",
            ("texture_Texture2",),
        ),
        ShaderTextureBinding(
            3,
            "Textures/TestNoise2",
            ("texture_Texture3",),
        ),
    )
    if blender_addon._texture_role(
        "Objects/Test/Textures/Test_Occ_RGB", (), 2
    ) != "OCCLUSION":
        raise AssertionError("An Occ_RGB mask was used as a color texture")
    if blender_addon._binding_roles(bark) != (
        "NORMAL",
        "COLOR",
        "NOISE",
    ):
        raise AssertionError("Paired bark color/normal roles are incorrect")

    layered = (
        ShaderTextureBinding(
            2,
            "Objects/Test/Textures/Test_OcRGB",
            ("texture_Texture",),
        ),
        ShaderTextureBinding(
            3,
            "Textures/_GENERAL/Dt_Dirt_001",
            ("texture_Layer2_Detail2",),
        ),
        ShaderTextureBinding(
            4,
            "Textures/_GENERAL/Dt_ConcreteRough",
            ("texture_Texture3",),
        ),
        ShaderTextureBinding(
            5,
            "Textures/_MASK/Msk_Generic",
            ("texture_Texture5",),
        ),
        ShaderTextureBinding(
            6,
            "Textures/_ATLAS/Decal_Atlas_001",
            ("texture_Texture2",),
        ),
    )
    roles = blender_addon._binding_roles(layered)
    if roles != (
        "OCCLUSION",
        "DETAIL",
        "DETAIL",
        "MASK",
        "DECAL",
    ):
        raise AssertionError("Layered material roles are incorrect")
    layered_surface = SurfaceShader(
        "Layered",
        "objects/test/shaders/layered/reference",
        "Objects/Test/Mesh/Objects/Test/Shaders/Layered",
    )
    uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            layered_surface,
            binding,
            role,
            layered_static=True,
        )
        for binding, role in zip(layered, roles)
    )
    if uv_maps != ("UVMap", "UV1", "UV1", "UVMap", "UV2"):
        raise AssertionError("Layered static UV routing is incorrect")
    repeated_detail = ShaderTextureBinding(
        5,
        "Textures/_GENERAL/Dt_Rust_001",
        ("texture_Layer2_Detail3",),
    )
    selector_detail = ShaderTextureBinding(
        5,
        "Textures/_GENERAL/Dt_ConcreteEdgecracks",
        ("texture_Texture4",),
    )
    if (
        blender_addon._surface_binding_uv_map(
            layered_surface,
            repeated_detail,
            "DETAIL",
            layered_static=True,
        )
        != "UV1"
        or blender_addon._surface_binding_uv_map(
            layered_surface,
            selector_detail,
            "DETAIL",
            layered_static=True,
        )
        != "UV2"
    ):
        raise AssertionError("Layered t5 coordinate routing is incorrect")
    truck_color = ShaderTextureBinding(
        2,
        "Textures/Vehicles/Truck/Truck_c",
        ("texture_Texture7",),
    )
    if (
        blender_addon._surface_binding_uv_map(
            layered_surface,
            truck_color,
            "COLOR",
        )
        != "UV1"
    ):
        raise AssertionError("Reflected vehicle color does not use UV1")
    for texture, scale in (
        ("Textures/_GENERAL/Dt_WireFence_001", 15.0),
        ("Textures/_GENERAL/Dt_RazorWire", 10.0),
    ):
        binding = ShaderTextureBinding(
            1,
            texture,
            ("texture_Texture",),
        )
        if (
            blender_addon._surface_binding_uv_map(
                layered_surface,
                binding,
                "DETAIL",
            )
            != "UV1"
            or blender_addon._surface_binding_uv_scale(
                layered_surface,
                binding,
            )
            != (scale, scale)
        ):
            raise AssertionError(
                f"Verified cutout repeat is incorrect for {texture}"
            )

    material = bpy.data.materials.new("BC2 Layered Graph")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(layered, roles):
        node = nodes.new("ShaderNodeTexImage")
        texture_nodes.append((binding, role, node))
    output, _, model = blender_addon._layered_color_output(
        nodes,
        links,
        texture_nodes,
    )
    links.new(output, shader.inputs["Base Color"])
    if not shader.inputs["Base Color"].is_linked:
        raise AssertionError("Layered material has no Base Color graph")
    if "OcRGB-controlled" not in model:
        raise AssertionError("Layered material did not use OcRGB controls")
    if not any(
        node.type == "MIX_RGB" and node.blend_type == "MULTIPLY"
        for node in nodes
    ):
        raise AssertionError("Layered material omitted source occlusion")

    decal_material = bpy.data.materials.new("BC2 Decal Color Graph")
    decal_nodes, decal_links, _ = blender_addon._material_nodes(
        decal_material
    )
    decal_binding = ShaderTextureBinding(
        1,
        "Objects/Test/Textures/Decal1",
        ("texture_Texture",),
    )
    decal_node = decal_nodes.new("ShaderNodeTexImage")
    decal_output, _, decal_model = blender_addon._layered_color_output(
        decal_nodes,
        decal_links,
        ((decal_binding, "DECAL", decal_node),),
    )
    if decal_output is None or "non-atlas decal" not in decal_model:
        raise AssertionError("Sole source decal was not used as color")
    atlas_binding = ShaderTextureBinding(
        1,
        "Textures/_ATLAS/Decal_Atlas_001",
        ("texture_Texture",),
    )
    atlas_node = decal_nodes.new("ShaderNodeTexImage")
    atlas_output, _, _ = blender_addon._layered_color_output(
        decal_nodes,
        decal_links,
        ((atlas_binding, "DECAL", atlas_node),),
    )
    if atlas_output is not None:
        raise AssertionError("Decal atlas was promoted to primary color")

    dock_bindings = (
        ShaderTextureBinding(2, "Textures/Wood/PilePlanks_t03v01_Nm"),
        ShaderTextureBinding(3, "Textures/Wood/PilePlanks_t03v01_Df"),
        ShaderTextureBinding(4, "Textures/Masks/1024/3Channel_t01_Gm"),
        ShaderTextureBinding(5, "Textures/Objects/Jetty_Oc"),
    )
    if blender_addon._binding_roles(dock_bindings) != (
        "NORMAL",
        "COLOR",
        "MASK",
        "OCCLUSION",
    ):
        raise AssertionError("BF1943 dock texture roles are incorrect")

    carrier_surface = SurfaceShader(
        "Jap_G",
        "Objects/Vehicles/Beach/AircraftCarrier/Shaders/Jap_G/GUID",
        "Objects/Vehicles/Beach/AircraftCarrier/Jap_Carrier_Mesh/"
        "Objects/Vehicles/Beach/AircraftCarrier/Shaders/Jap_G",
    )
    carrier_bindings = (
        ShaderTextureBinding(1, "Textures/Metal/MetalPaint_t02_Nm"),
        ShaderTextureBinding(
            2,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "Hull_Metal_02",
        ),
        ShaderTextureBinding(
            3,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "colorpick_01",
        ),
        ShaderTextureBinding(
            4,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "CombinedAOs",
        ),
        ShaderTextureBinding(
            261,
            "Textures/Sky/Sky_Beach_Generic_RGBA16f",
        ),
        ShaderTextureBinding(
            6,
            "Textures/Masks/1024/Generic_t03_Gm",
        ),
    )
    carrier_roles = blender_addon._surface_binding_roles(
        carrier_surface,
        carrier_bindings,
    )
    if carrier_roles != (
        "NORMAL",
        "COLOR",
        "PALETTE",
        "OCCLUSION",
        "ENVIRONMENT",
        "MASK",
    ):
        raise AssertionError(
            f"BF1943 carrier texture roles are incorrect: {carrier_roles}"
        )
    carrier_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            carrier_surface,
            binding,
            role,
        )
        for binding, role in zip(carrier_bindings, carrier_roles)
    )
    if carrier_uv_maps != (
        "UVMap",
        "UVMap",
        "UV2",
        "UV1",
        "UVMap",
        "UVMap",
    ):
        raise AssertionError(
            f"BF1943 carrier UV routing is incorrect: {carrier_uv_maps}"
        )
    carrier_detail_bindings = (
        ShaderTextureBinding(
            1,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "US_details_512",
        ),
        ShaderTextureBinding(
            2,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "colorpick_02",
        ),
        ShaderTextureBinding(
            3,
            "Objects/Vehicles/Beach/AircraftCarrier/Textures/"
            "CombinedAOs",
        ),
        ShaderTextureBinding(
            260,
            "Textures/Sky/Sky_Beach_Generic_RGBA16f",
        ),
        ShaderTextureBinding(5, "Textures/Masks/1024/Generic_t03_Gm"),
    )
    carrier_detail_roles = blender_addon._surface_binding_roles(
        carrier_surface,
        carrier_detail_bindings,
    )
    if carrier_detail_roles != (
        "DETAIL",
        "PALETTE",
        "OCCLUSION",
        "ENVIRONMENT",
        "MASK",
    ):
        raise AssertionError(
            "BF1943 carrier detail roles are incorrect: "
            f"{carrier_detail_roles}"
        )
    carrier_detail_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            carrier_surface,
            binding,
            role,
        )
        for binding, role in zip(
            carrier_detail_bindings,
            carrier_detail_roles,
        )
    )
    if carrier_detail_uv_maps != (
        "UVMap",
        "UV2",
        "UV1",
        "UVMap",
        "UVMap",
    ):
        raise AssertionError(
            "BF1943 carrier detail routing is incorrect: "
            f"{carrier_detail_uv_maps}"
        )
    carrier_material = bpy.data.materials.new("BC2 Carrier Color Graph")
    carrier_nodes, carrier_links, _ = blender_addon._material_nodes(
        carrier_material
    )
    carrier_texture_nodes = tuple(
        (
            binding,
            role,
            carrier_nodes.new("ShaderNodeTexImage"),
        )
        for binding, role in zip(carrier_bindings, carrier_roles)
    )
    carrier_output, _, carrier_model = (
        blender_addon._layered_color_output(
            carrier_nodes,
            carrier_links,
            carrier_texture_nodes,
            carrier_surface,
        )
    )
    carrier_ao_node = carrier_texture_nodes[3][2]
    if (
        carrier_output is None
        or "source palette" not in carrier_model
        or "ambient occlusion" not in carrier_model
        or not carrier_nodes.get("BC2 color x source palette")
        or carrier_ao_node.get("bc2_occlusion_channel") != "Green"
        or not carrier_nodes.get("BC2 carrier AO Green")
    ):
        raise AssertionError(
            "BF1943 carrier palette/AO graph is incomplete"
        )
    carrier_channels = {
        name: blender_addon._bf1943_carrier_occlusion_channel(
            SurfaceShader(
                name,
                "Objects/Vehicles/Beach/AircraftCarrier/Shaders/"
                f"{name}/GUID",
                "Objects/Vehicles/Beach/AircraftCarrier/Carrier_Mesh/"
                "Objects/Vehicles/Beach/AircraftCarrier/Shaders/"
                f"{name}",
            ),
            (
                "jap_version_ao_01"
                if name in {"Jap_B", "Jap_C"}
                else "combinedaos"
            ),
        )
        for name in (
            "Jap_A",
            "Jap_B",
            "Jap_C",
            "Jap_D",
            "Jap_E",
            "Jap_F",
            "Jap_G",
            "US_A",
            "US_B",
            "US_C",
            "US_D",
            "US_E",
            "US_F",
            "US_G",
        )
    }
    if carrier_channels != {
        "Jap_A": "Blue",
        "Jap_B": "Color",
        "Jap_C": "Color",
        "Jap_D": "Blue",
        "Jap_E": "Green",
        "Jap_F": "Green",
        "Jap_G": "Green",
        "US_A": "Alpha",
        "US_B": "Alpha",
        "US_C": "Alpha",
        "US_D": "Alpha",
        "US_E": "Red",
        "US_F": "Red",
        "US_G": "Red",
    }:
        raise AssertionError(
            f"BF1943 carrier AO channels are incorrect: {carrier_channels}"
        )

    wake_surface = SurfaceShader(
        "TnTShader1",
        "Objects/Beach_Objects/Wakes/Shaders/iwo_scroll/GUID",
        "Objects/Beach_Objects/Wakes/wake_2/wake_2_Mesh/"
        "Objects/Beach_Objects/Wakes/Shaders/iwo_scroll",
    )
    wake_bindings = (
        ShaderTextureBinding(0, "Textures/Terrain/Test/Test_seabed2"),
        ShaderTextureBinding(
            1, "Textures/Terrain/Mud/mudslide_01_RGBM"
        ),
        ShaderTextureBinding(
            2, "Objects/Beach_Objects/Wakes/textures/wake"
        ),
    )
    if blender_addon._surface_binding_roles(
        wake_surface,
        wake_bindings,
    ) != ("COLOR", "NOISE", "MASK"):
        raise AssertionError("BF1943 shoreline-wake roles are incorrect")
    wake_roles = blender_addon._surface_binding_roles(
        wake_surface,
        wake_bindings,
    )
    wake_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            wake_surface,
            binding,
            role,
        )
        for binding, role in zip(wake_bindings, wake_roles)
    )
    if wake_uv_maps != ("UV1", "UV1", "UVMap"):
        raise AssertionError(
            f"BF1943 shoreline-wake UV routing is incorrect: {wake_uv_maps}"
        )
    wake_material = bpy.data.materials.new("BC2 Shoreline Wake Graph")
    wake_nodes, wake_links, wake_shader = blender_addon._material_nodes(
        wake_material
    )
    wake_texture_nodes = tuple(
        (
            binding,
            role,
            wake_nodes.new("ShaderNodeTexImage"),
        )
        for binding, role in zip(wake_bindings, wake_roles)
    )
    if not blender_addon._configure_verified_surface_material(
        wake_material,
        wake_surface,
        wake_nodes,
        wake_links,
        wake_shader,
        wake_texture_nodes,
    ):
        raise AssertionError("BF1943 shoreline-wake graph was not created")
    if (
        not wake_material.name.startswith("BC2 Shoreline Wake")
        or wake_material.get("bc2_material_family")
        != "BF1943 shoreline wake"
        or wake_material.get("bc2_material_status")
        != "resolved heuristic BF1943 shoreline wake graph"
        or wake_material.surface_render_method != "DITHERED"
        or not wake_shader.inputs["Base Color"].is_linked
        or not wake_shader.inputs["Alpha"].is_linked
        or not wake_nodes.get("BC2 shoreline wake opacity")
    ):
        raise AssertionError("BF1943 shoreline-wake graph is incomplete")

    skydome_bindings = (
        ShaderTextureBinding(
            1, "Objects/Beach_Objects/skydome/textures/sky_CS"
        ),
        ShaderTextureBinding(2, "Textures/Water/WavesMedium_02_C"),
    )
    skydome_roles = blender_addon._binding_roles(skydome_bindings)
    if skydome_roles != ("COLOR", "COLOR"):
        raise AssertionError("BF1943 skydome texture roles are incorrect")
    sky_material = bpy.data.materials.new("BC2 Skydome Color Graph")
    sky_nodes, sky_links, _ = blender_addon._material_nodes(sky_material)
    sky_texture_nodes = [
        sky_nodes.new("ShaderNodeTexImage")
        for _ in skydome_bindings
    ]
    sky_output, sky_node, _ = blender_addon._layered_color_output(
        sky_nodes,
        sky_links,
        tuple(
            zip(skydome_bindings, skydome_roles, sky_texture_nodes)
        ),
    )
    if (
        sky_output != sky_texture_nodes[0].outputs["Color"]
        or sky_node != sky_texture_nodes[0]
    ):
        raise AssertionError("BF1943 skydome did not select sky_CS")


def _test_verified_vehicle_material_graphs():
    main_surface = SurfaceShader(
        "Main",
        (
            "objects/vehicles/air/ah60/shaders/main/"
            "0ff8511e-ef09-4249-a360-f1c598aed430"
        ),
        (
            "Objects/Vehicles/Air/AH60/AH60_Mesh/"
            "Objects/Vehicles/Air/AH60/Shaders/Main"
        ),
    )
    main_bindings = (
        ShaderTextureBinding(
            1,
            "Textures/Vehicles/AH60/Ah60Blackhawk_C",
            ("texture_Texture7",),
        ),
        ShaderTextureBinding(
            2,
            "Textures/Vehicles/UsSymbols/Symbols_Us",
            ("texture_Texture4",),
        ),
        ShaderTextureBinding(
            3,
            "Textures/Vehicles/Dirt/DirtMaskRGB",
            ("texture_Texture2",),
        ),
        ShaderTextureBinding(
            4,
            "Textures/Vehicles/AH60/Ah60Blackhawk_D",
            ("texture_Texture3",),
        ),
        ShaderTextureBinding(
            5,
            "Textures/_MASK/Msk_Generic",
            ("texture_Texture6",),
        ),
    )
    main_roles = blender_addon._surface_binding_roles(
        main_surface,
        main_bindings,
    )
    if main_roles != ("COLOR", "COLOR", "MASK", "DETAIL", "MASK"):
        raise AssertionError("Verified AH60 Main roles are incorrect")
    main_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            main_surface,
            binding,
            role,
        )
        for binding, role in zip(main_bindings, main_roles)
    )
    if main_uv_maps != ("UV1", "UV2", "UV3", "UVMap", "UV1"):
        raise AssertionError("Verified AH60 Main UV routing is incorrect")
    if blender_addon._surface_binding_uv_scale(
        main_surface,
        main_bindings[4],
    ) != (15.0, 15.0):
        raise AssertionError("AH60 Main generic mask is not repeated by 15")

    material = bpy.data.materials.new("BC2 Verified AH60 Main")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(main_bindings, main_roles):
        node = nodes.new("ShaderNodeTexImage")
        node.name = f"t{binding.index}"
        texture_nodes.append((binding, role, node))
    if not blender_addon._configure_verified_surface_material(
        material,
        main_surface,
        nodes,
        links,
        shader,
        texture_nodes,
    ):
        raise AssertionError("Verified AH60 Main graph was not created")
    if (
        shader.inputs["Base Color"].links[0].from_node.name
        != "BC2 AH60 main detail modulation"
    ):
        raise AssertionError("AH60 Main source color relationship is missing")

    mi28_main_surface = SurfaceShader(
        "Main",
        (
            "objects/vehicles/air/mi28/shaders/main/"
            "63828a0f-3a58-410d-9a88-bc44018637eb"
        ),
        (
            "Objects/Vehicles/Air/Mi28/Mi28_Mesh/"
            "Objects/Vehicles/Air/Mi28/Shaders/Main"
        ),
    )
    mi28_main_bindings = (
        ShaderTextureBinding(
            1,
            "Textures/Vehicles/Mi28/Mi28Havoc_N",
            ("texture_Texture",),
        ),
        ShaderTextureBinding(
            2,
            "Textures/Vehicles/Mi28/Mi28Havoc_C",
            ("texture_Texture7",),
        ),
        ShaderTextureBinding(
            3,
            "Textures/Vehicles/RussianSymbols/Symbols_Rus",
            ("texture_Texture4",),
        ),
        ShaderTextureBinding(
            4,
            "Textures/Vehicles/Dirt/DirtMaskRGB",
            ("texture_Texture2",),
        ),
        ShaderTextureBinding(
            5,
            "Textures/Vehicles/Mi28/Mi28Havoc_D",
            ("texture_Texture3",),
        ),
        ShaderTextureBinding(
            6,
            "Textures/_MASK/Msk_Generic",
            ("texture_Texture6",),
        ),
    )
    mi28_roles = blender_addon._surface_binding_roles(
        mi28_main_surface,
        mi28_main_bindings,
    )
    if mi28_roles != (
        "NORMAL",
        "COLOR",
        "COLOR",
        "MASK",
        "DETAIL",
        "MASK",
    ):
        raise AssertionError("Verified MI28 Main roles are incorrect")
    mi28_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            mi28_main_surface,
            binding,
            role,
        )
        for binding, role in zip(mi28_main_bindings, mi28_roles)
    )
    if mi28_uv_maps != (
        "UVMap",
        "UV1",
        "UV2",
        "UV3",
        "UVMap",
        "UV1",
    ):
        raise AssertionError("Verified MI28 Main UV routing is incorrect")
    if blender_addon._surface_binding_uv_scale(
        mi28_main_surface,
        mi28_main_bindings[5],
    ) != (10.0, 10.0):
        raise AssertionError("MI28 Main generic mask is not repeated by 10")

    material = bpy.data.materials.new("BC2 Verified MI28 Main")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(mi28_main_bindings, mi28_roles):
        node = nodes.new("ShaderNodeTexImage")
        node.name = f"t{binding.index}"
        texture_nodes.append((binding, role, node))
    if not blender_addon._configure_verified_surface_material(
        material,
        mi28_main_surface,
        nodes,
        links,
        shader,
        texture_nodes,
    ):
        raise AssertionError("Verified MI28 Main graph was not created")
    if (
        shader.inputs["Base Color"].links[0].from_node.name
        != "BC2 MI28 main detail modulation"
        or material.get("bc2_material_family") != "MI28 main"
    ):
        raise AssertionError("MI28 Main source color relationship is missing")

    mi28_metal_surface = SurfaceShader(
        "MainMetal",
        (
            "objects/vehicles/air/mi28/shaders/mainmetal/"
            "2b16b6b2-602f-4eb8-942a-06465d70f59b"
        ),
        (
            "Objects/Vehicles/Air/Mi28/Mi28_Mesh/"
            "Objects/Vehicles/Air/Mi28/Shaders/MainMetal"
        ),
    )
    mi28_metal_bindings = tuple(
        ShaderTextureBinding(
            binding.index + 1,
            binding.path,
            binding.parameters,
        )
        for binding in mi28_main_bindings
    )
    mi28_metal_roles = blender_addon._surface_binding_roles(
        mi28_metal_surface,
        mi28_metal_bindings,
    )
    mi28_metal_uv_maps = tuple(
        blender_addon._surface_binding_uv_map(
            mi28_metal_surface,
            binding,
            role,
        )
        for binding, role in zip(
            mi28_metal_bindings,
            mi28_metal_roles,
        )
    )
    if (
        mi28_metal_roles != mi28_roles
        or mi28_metal_uv_maps != mi28_uv_maps
        or blender_addon._surface_binding_uv_scale(
            mi28_metal_surface,
            mi28_metal_bindings[5],
        )
        != (20.0, 20.0)
    ):
        raise AssertionError(
            "Verified MI28 MainMetal routing is incorrect"
        )

    material = bpy.data.materials.new("BC2 Verified MI28 MainMetal")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(mi28_metal_bindings, mi28_metal_roles):
        node = nodes.new("ShaderNodeTexImage")
        node.name = f"t{binding.index}"
        texture_nodes.append((binding, role, node))
    if not blender_addon._configure_verified_surface_material(
        material,
        mi28_metal_surface,
        nodes,
        links,
        shader,
        texture_nodes,
    ):
        raise AssertionError("Verified MI28 MainMetal graph was not created")
    # MainMetal has its own dirt bias and applies the detail in full.
    dirt_bias = nodes["BC2 MI28 main metal dirt bias"].inputs[1]
    detail_factor = nodes["BC2 MI28 main metal detail modulation"].inputs[
        "Fac"
    ]
    if (
        abs(dirt_bias.default_value - 0.04) > 1e-6
        or abs(detail_factor.default_value - 1.0) > 1e-6
    ):
        raise AssertionError("MI28 MainMetal color constants are incorrect")

    minigun_surface = SurfaceShader(
        "Minigun_Main",
        (
            "objects/weapons/stationary/minigun/shaders/main/"
            "44665ec2-1eb9-4d51-a6fe-531a694395ca"
        ),
        (
            "Objects/Vehicles/Air/AH60/AH60_Mesh/"
            "Objects/Weapons/Stationary/Minigun/Shaders/Main"
        ),
    )
    minigun_bindings = (
        ShaderTextureBinding(
            2,
            "Textures/Vehicles/UsSymbols/Symbols_Us",
            ("texture_Texture",),
        ),
        ShaderTextureBinding(
            3,
            "Textures/_MASK/Msk_Generic",
            ("texture_Texture10",),
        ),
        ShaderTextureBinding(
            4,
            "Textures/Weapons/Stationary/MiniGun/MiniGun_C",
            ("texture_Color",),
        ),
    )
    roles = blender_addon._surface_binding_roles(
        minigun_surface,
        minigun_bindings,
    )
    if roles != ("COLOR", "MASK", "SPECULAR"):
        raise AssertionError("Verified minigun binding roles are incorrect")
    if blender_addon._surface_binding_uv_map(
        minigun_surface,
        minigun_bindings[0],
        roles[0],
    ) != "UV1":
        raise AssertionError("Minigun symbols do not use UV1")
    if blender_addon._surface_binding_uv_map(
        minigun_surface,
        minigun_bindings[1],
        roles[1],
    ) != "UVMap":
        raise AssertionError("Minigun generic mask does not use UVMap")
    if blender_addon._surface_binding_uv_map(
        minigun_surface,
        minigun_bindings[2],
        roles[2],
    ) != "UVMap":
        raise AssertionError("Minigun control map does not use UVMap")
    if blender_addon._surface_binding_uv_scale(
        minigun_surface,
        minigun_bindings[1],
    ) != (13.0, 13.0):
        raise AssertionError("Minigun generic mask is not repeated by 13")

    material = bpy.data.materials.new("BC2 Verified Minigun")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(minigun_bindings, roles):
        node = nodes.new("ShaderNodeTexImage")
        node.name = f"t{binding.index}"
        texture_nodes.append((binding, role, node))
    if not blender_addon._configure_verified_surface_material(
        material,
        minigun_surface,
        nodes,
        links,
        shader,
        texture_nodes,
    ):
        raise AssertionError("Verified minigun graph was not created")
    if not shader.inputs["Base Color"].is_linked:
        raise AssertionError("Verified minigun graph has no Base Color")
    if not shader.inputs["Specular IOR Level"].is_linked:
        raise AssertionError("MiniGun_C is not used as a specular mask")
    if (
        shader.inputs["Base Color"].links[0].from_node.name
        != "BC2 minigun base color"
    ):
        raise AssertionError("MiniGun_C was promoted to minigun Base Color")

    interior_surface = SurfaceShader(
        "Interior",
        (
            "objects/vehicles/air/ah60/shaders/interior/"
            "56ff07f2-c5d8-4e5c-ade3-731e43bfe4fe"
        ),
        (
            "Objects/Vehicles/Air/AH60/AH60_Mesh/"
            "Objects/Vehicles/Air/AH60/Shaders/Interior"
        ),
    )
    material = bpy.data.materials.new("BC2 Verified Interior")
    nodes, links, shader = blender_addon._material_nodes(material)
    binding = ShaderTextureBinding(
        1,
        "Textures/Vehicles/Common/Interior_D",
        ("texture_Texture",),
    )
    image_node = nodes.new("ShaderNodeTexImage")
    if not blender_addon._configure_verified_surface_material(
        material,
        interior_surface,
        nodes,
        links,
        shader,
        ((binding, "COLOR", image_node),),
    ):
        raise AssertionError("Verified interior graph was not created")
    if (
        shader.inputs["Base Color"].links[0].from_node.name
        != "BC2 interior albedo scale"
    ):
        raise AssertionError("Interior source diffuse scale is missing")
    scale_node = nodes["BC2 interior albedo scale"]
    if any(
        abs(value - 0.2) >= 1e-6
        for value in scale_node.inputs["Color2"].default_value[:3]
    ):
        raise AssertionError("Interior source diffuse scale is incorrect")

    glass_surface = SurfaceShader(
        "Glass",
        (
            "objects/vehicles/air/ah60/shaders/glass/"
            "b962700c-79cf-40a0-8f39-1c4850dad51f"
        ),
        (
            "Objects/Vehicles/Air/AH60/AH60_Mesh/"
            "Objects/Vehicles/Air/AH60/Shaders/Glass"
        ),
    )
    material = bpy.data.materials.new("BC2 Verified Glass")
    nodes, links, shader = blender_addon._material_nodes(material)
    binding = ShaderTextureBinding(
        2,
        "Textures/Vehicles/Dirt/DirtMaskRGB",
        ("texture_Texture2",),
    )
    dirt_node = nodes.new("ShaderNodeTexImage")
    if not blender_addon._configure_verified_surface_material(
        material,
        glass_surface,
        nodes,
        links,
        shader,
        ((binding, "MASK", dirt_node),),
    ):
        raise AssertionError("Verified glass graph was not created")
    if not shader.inputs["Alpha"].is_linked:
        raise AssertionError("Verified glass graph has no opacity input")
    if shader.inputs["Transmission Weight"].default_value != 1.0:
        raise AssertionError("Verified glass graph is not transmissive")

    mi28_glass_surface = SurfaceShader(
        "Glass",
        (
            "objects/vehicles/air/mi28/shaders/glass/"
            "1e88c644-f51a-42eb-a179-6d66d5893d9b"
        ),
        (
            "Objects/Vehicles/Air/Mi28/Mi28_Mesh/"
            "Objects/Vehicles/Air/Mi28/Shaders/Glass"
        ),
    )
    material = bpy.data.materials.new("BC2 Verified MI28 Glass")
    nodes, links, shader = blender_addon._material_nodes(material)
    if not blender_addon._configure_verified_surface_material(
        material,
        mi28_glass_surface,
        nodes,
        links,
        shader,
        (),
    ):
        raise AssertionError("Verified MI28 glass graph was not created")
    if (
        material.get("bc2_material_family") != "MI28 glass"
        or not shader.inputs["Alpha"].is_linked
        or shader.inputs["Transmission Weight"].default_value != 1.0
        or material.surface_render_method != "DITHERED"
    ):
        raise AssertionError("Verified MI28 glass graph is incomplete")

    generic_glass_surface = SurfaceShader(
        "Glass",
        (
            "objects/vehicles/beach/willys-mb/shaders/"
            "willys-mb_glass/guid"
        ),
        (
            "Objects/Vehicles/Beach/Test/Test_Mesh/"
            "Objects/Vehicles/Beach/Willys-MB/Shaders/Willys-MB_Glass"
        ),
    )
    generic_bindings = (
        ShaderTextureBinding(
            257,
            "Textures/Sky/Sky_Beach_Generic_RGBA16f",
        ),
        ShaderTextureBinding(0, "Textures/_MASK/Msk_Generic"),
    )
    roles = blender_addon._surface_binding_roles(
        generic_glass_surface,
        generic_bindings,
    )
    if roles != ("ENVIRONMENT", "MASK"):
        raise AssertionError(
            f"Semantic vehicle glass roles are incorrect: {roles}"
        )
    material = bpy.data.materials.new("BC2 Semantic Vehicle Glass")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = tuple(
        (
            binding,
            role,
            nodes.new("ShaderNodeTexImage"),
        )
        for binding, role in zip(generic_bindings, roles)
    )
    if not blender_addon._configure_verified_surface_material(
        material,
        generic_glass_surface,
        nodes,
        links,
        shader,
        texture_nodes,
    ):
        raise AssertionError("Semantic vehicle glass graph was not created")
    if (
        material.get("bc2_material_family") != "vehicle glass"
        or material.get("bc2_material_status")
        != "resolved semantic vehicle glass graph"
        or not shader.inputs["Alpha"].is_linked
        or shader.inputs["Transmission Weight"].default_value != 1.0
        or material.surface_render_method != "DITHERED"
        or nodes["BC2 glass opacity"].operation != "ADD"
    ):
        raise AssertionError("Semantic vehicle glass graph is incomplete")
    window_surface = SurfaceShader(
        "Interior_Windows",
        "objects/vehicles/land/test/shaders/windows/guid",
        (
            "Objects/Vehicles/Land/Test/Test_Mesh/"
            "Objects/Vehicles/Land/Test/Shaders/Windows"
        ),
    )
    if not blender_addon._is_vehicle_glass_surface(window_surface):
        raise AssertionError("Vehicle window surface was not classified as glass")

    inside_surface = SurfaceShader(
        "GlassInside",
        (
            "objects/vehicles/beach/willys-mb/shaders/"
            "willys-mb_glassinside/guid"
        ),
        (
            "Objects/Vehicles/Beach/Test/Test_Mesh/"
            "Objects/Vehicles/Beach/Willys-MB/Shaders/"
            "Willys-MB_GlassInside"
        ),
    )
    material = bpy.data.materials.new("BC2 Semantic Interior Glass")
    nodes, links, shader = blender_addon._material_nodes(material)
    if not blender_addon._configure_verified_surface_material(
        material,
        inside_surface,
        nodes,
        links,
        shader,
        (),
    ):
        raise AssertionError("Semantic interior glass graph was not created")
    if (
        material.get("bc2_material_family") != "vehicle interior glass"
        or nodes.get("BC2 glass opacity scale") is None
    ):
        raise AssertionError("Interior glass opacity policy is missing")


def _test_character_material_graph():
    surface = SurfaceShader(
        "ArmStandard",
        "Characters/US/Shaders/ArmStandard/GUID",
        (
            "Characters/US/US_Models/US_01_Body_Mesh/"
            "Characters/US/US_Models/Shaders/US_01_Mesh_ArmStandard"
        ),
    )
    bindings = (
        ShaderTextureBinding(
            1, "Characters/US/US_Textures/ArmStandard_01_Nm"
        ),
        ShaderTextureBinding(
            2, "Characters/US/US_Textures/Cloth_Detail_01_Nm"
        ),
        ShaderTextureBinding(
            3, "Characters/US/US_Textures/DirtMap_01_C"
        ),
        ShaderTextureBinding(
            4, "Characters/US/US_Textures/ArmStandard_01"
        ),
        ShaderTextureBinding(
            5, "Characters/US/US_Textures/Camo_Digital"
        ),
        ShaderTextureBinding(
            6, "Characters/US/US_Textures/Cloth_Detail_01"
        ),
        ShaderTextureBinding(
            7, "Characters/US/US_Textures/DirtMap_01"
        ),
        ShaderTextureBinding(
            8, "Characters/US/US_Textures/Occlusion/Occlusion_Assault"
        ),
    )
    roles = blender_addon._character_binding_roles(surface, bindings)
    if roles != (
        "NORMAL",
        "DETAIL_NORMAL",
        "DIRT_COLOR",
        "BASE_COLOR",
        "CAMO",
        "DETAIL_COLOR",
        "DIRT_MASK",
        "OCCLUSION",
    ):
        raise AssertionError(f"Character binding roles are incorrect: {roles}")
    if (
        blender_addon._character_binding_uv_map(surface, "CAMO") != "UV1"
        or blender_addon._character_binding_uv_map(
            surface, "OCCLUSION"
        )
        != "UV2"
        or blender_addon._character_binding_uv_scale(
            surface, "DETAIL_NORMAL"
        )
        != (7.0, 7.0)
    ):
        raise AssertionError("Character shader UV mapping is incorrect")

    bf1943_surface = SurfaceShader(
        "Body",
        "Characters/Beach/3P/Jap_Infantry/Shaders/"
        "Jap_Infantry_Body/GUID",
        "Characters/Beach/3P/Jap_Infantry/Jap_Infantry_Mesh/"
        "Characters/Beach/3P/Jap_Infantry/Shaders/"
        "Jap_Infantry_Body",
    )
    bf1943_bindings = (
        ShaderTextureBinding(
            1, "Characters/Beach/3P/Jap_Shared/Jap_Body_Normal"
        ),
        ShaderTextureBinding(
            2, "Characters/Beach/3P/Jap_Shared/Jap_Body_AO"
        ),
        ShaderTextureBinding(
            3, "Characters/Beach/3P/Jap_Shared/Jap_Body_Color"
        ),
        ShaderTextureBinding(
            262, "Textures/Sky/Sky_Beach_Generic_RGBA16f"
        ),
    )
    bf1943_roles = blender_addon._character_binding_roles(
        bf1943_surface,
        bf1943_bindings,
    )
    if bf1943_roles != (
        "NORMAL",
        "OCCLUSION",
        "BASE_COLOR",
        "ENVIRONMENT",
    ):
        raise AssertionError(
            f"BF1943 character binding roles are incorrect: {bf1943_roles}"
        )

    corsair_surface = SurfaceShader(
        "main",
        "Objects/Vehicles/Beach/US_Corsair/Shaders/"
        "corsair_main/GUID",
        "Objects/Vehicles/Beach/US_Corsair/US_corsair_Mesh/"
        "Objects/Vehicles/Beach/US_Corsair/Shaders/corsair_main",
    )
    corsair_bindings = (
        ShaderTextureBinding(
            1,
            "Objects/Vehicles/Beach/US_Corsair/textures/corsair_nm",
        ),
        ShaderTextureBinding(2, "Textures/Metal/MetalPaint_t02_Nm"),
        ShaderTextureBinding(
            3, "Objects/Vehicles/Beach/Shared/VehicleDecals"
        ),
        ShaderTextureBinding(
            4,
            "Objects/Vehicles/Beach/US_Corsair/textures/corsair_cm",
        ),
        ShaderTextureBinding(
            261, "Textures/Sky/Sky_Beach_Generic_RGBA16f"
        ),
        ShaderTextureBinding(6, "Textures/Masks/1024/Generic_t03_Gm"),
    )
    corsair_roles = blender_addon._surface_binding_roles(
        corsair_surface,
        corsair_bindings,
    )
    if corsair_roles != (
        "NORMAL",
        "NORMAL",
        "DECAL",
        "COLOR",
        "ENVIRONMENT",
        "MASK",
    ):
        raise AssertionError(
            f"BF1943 Corsair binding roles are incorrect: {corsair_roles}"
        )
    if (
        blender_addon._surface_binding_uv_map(
            corsair_surface,
            corsair_bindings[2],
            corsair_roles[2],
        )
        != "UV1"
        or blender_addon._surface_binding_uv_scale(
            corsair_surface,
            corsair_bindings[1],
        )
        != (128.0, 64.0)
    ):
        raise AssertionError("BF1943 Corsair fallback routing is incorrect")

    for surface_name, roles_to_check in (
        (
            "LegStandard",
            ("CAMO", "DETAIL_COLOR", "DETAIL_NORMAL", "DIRT_MASK"),
        ),
        ("MOLLE", ("DETAIL_COLOR", "DETAIL_NORMAL", "DIRT_MASK")),
        ("Pouches", ("DETAIL_COLOR", "DETAIL_NORMAL", "DIRT_MASK")),
    ):
        affected_surface = SurfaceShader(
            surface_name,
            f"Characters/US/Shaders/{surface_name}/GUID",
            f"Characters/US/Shaders/{surface_name}",
        )
        if any(
            blender_addon._character_binding_uv_map(
                affected_surface,
                role,
            )
            != "UV1"
            for role in roles_to_check
        ):
            raise AssertionError(
                f"{surface_name} retained the collapsed character coordinate"
            )

    material = bpy.data.materials.new("BC2 Character Graph")
    nodes, links, shader = blender_addon._material_nodes(material)
    texture_nodes = []
    for binding, role in zip(bindings, roles):
        node = nodes.new("ShaderNodeTexImage")
        node.image = bpy.data.images.new(f"BC2 Character {role}", 4, 4)
        node.image["bc2_texture_format"] = (
            "DXT5" if role == "DETAIL_NORMAL" else "DXT1"
        )
        texture_nodes.append((binding, role, node))
    color_output, _, model = blender_addon._character_color_output(
        nodes,
        links,
        texture_nodes,
    )
    normal_output, normal_model = blender_addon._character_normal_output(
        nodes,
        links,
        texture_nodes,
    )
    links.new(color_output, shader.inputs["Base Color"])
    links.new(normal_output, shader.inputs["Normal"])
    if not shader.inputs["Base Color"].is_linked:
        raise AssertionError("Character material has no Base Color graph")
    if not shader.inputs["Normal"].is_linked:
        raise AssertionError("Character material has no normal graph")
    if "camouflage" not in model or "dirt" not in model:
        raise AssertionError("Character color graph omitted shader layers")
    if "red/green" not in normal_model or "alpha/green" not in normal_model:
        raise AssertionError("Character normal packing is incorrect")
    for texture_format, x_socket in (("DXT1", "Red"), ("DXT5", "Alpha")):
        image = nodes.new("ShaderNodeTexImage")
        image.image = bpy.data.images.new("BC2 Character Normal", 4, 4)
        image.image["bc2_texture_format"] = texture_format
        output, _ = blender_addon._character_packed_normal(
            nodes, links, image
        )
        sources, seen = [output], set()
        while sources:
            for socket in sources.pop().node.inputs:
                for link in socket.links:
                    if link.from_socket not in seen:
                        seen.add(link.from_socket)
                        sources.append(link.from_socket)
        used = {
            socket.name
            for socket in seen
            if socket.node.type in ("SEPARATE_COLOR", "TEX_IMAGE")
        } - {"Color"}
        if used != {x_socket, "Green"}:
            raise AssertionError(
                f"{texture_format} character normal reads {used}"
            )
    if not any(
        node.type == "VECT_MATH"
        and node.operation == "NORMALIZE"
        and node.name.startswith("BC2 character normalized normal")
        for node in nodes
    ):
        raise AssertionError("Character detail normal was not combined")


def _test_direct_bf1943_shader_discovery():
    class Repository:
        def __init__(self, kind):
            self.kind = kind
            self.calls = []

        def shader_database_candidates(
            self,
            material_keys,
            preferred_archives,
            mesh_path,
            shader_partitions,
        ):
            self.calls.append(
                (
                    material_keys,
                    preferred_archives,
                    mesh_path,
                    shader_partitions,
                )
            )
            return ()

    surface = SurfaceShader(
        "main",
        "Objects/Vehicles/Beach/US_Corsair/Shaders/"
        "corsair_main/GUID",
        "Objects/Vehicles/Beach/US_Corsair/US_corsair_Mesh/"
        "Objects/Vehicles/Beach/US_Corsair/Shaders/corsair_main",
    )
    settings = SimpleNamespace(material_mode="FULL")
    repository = Repository("XBOX360_STFS")
    context = blender_addon._source_material_context(
        repository,
        ("Dist/xenon/levels/coral_sea/level-00.fbrb",),
        settings,
    )
    blender_addon._ensure_source_shader_materials(
        repository,
        context,
        (surface,),
        mesh_path="Objects/Vehicles/Beach/US_Corsair/"
        "US_corsair_Mesh.res",
    )
    if len(repository.calls) != 1:
        raise AssertionError(
            "Direct BF1943 mesh import did not search Xbox shader databases"
        )

    xbox_bc2_repository = Repository("XBOX360_XDVDFS")
    xbox_bc2_context = blender_addon._source_material_context(
        xbox_bc2_repository,
        (),
        settings,
    )
    blender_addon._ensure_source_shader_materials(
        xbox_bc2_repository,
        xbox_bc2_context,
        (surface,),
    )
    if xbox_bc2_repository.calls:
        raise AssertionError(
            "Unverified Xbox BC2 direct material lookup was enabled"
        )


def _test_degenerate_subset_materials():
    numpy_module = blender_addon._np
    try:
        for label, module in (
            ("accelerated", numpy_module),
            ("fallback", None),
        ):
            blender_addon._np = module
            mesh = bpy.data.meshes.new(f"DegenerateSubsetMesh_{label}")
            blender_addon._populate_triangle_mesh(
                mesh,
                (
                    (0.0, 0.0, 0.0),
                    (1.0, 0.0, 0.0),
                    (0.0, 1.0, 0.0),
                ),
                (
                    (0, 0, 0),
                    (0, 1, 2),
                ),
                material_indices=(0, 1),
            )
            if (
                len(mesh.polygons) != 1
                or mesh.polygons[0].material_index != 1
            ):
                raise AssertionError(
                    f"{label} validation lost subset material indices"
                )
    finally:
        blender_addon._np = numpy_module


def _test_armature_and_action(context):
    identity_3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    identity_4 = (
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    skeleton = GrannySkeleton(
        (
            GrannyBone(
                "root",
                -1,
                0,
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 0.0, 1.0),
                identity_3,
                identity_4,
            ),
            GrannyBone(
                "child",
                0,
                0,
                (1.0, 0.0, 0.0),
                (0.0, 0.0, 0.0, 1.0),
                identity_3,
                identity_4,
            ),
        )
    )
    settings = SimpleNamespace(
        axis_conversion=True,
        unit_scale=2.0,
        flip_v=True,
        import_related_animations=True,
        import_core_gameplay_animations=True,
        match_scene_to_animation=False,
    )
    asset = {
        "path": "Characters/Test/Skeleton.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
    }
    armature = blender_addon._create_armature_object(
        context, skeleton, asset, settings
    )
    if len(armature.data.bones) != 2:
        raise AssertionError("Synthetic armature has the wrong bone count")
    if armature.data.bones["child"].parent.name != "root":
        raise AssertionError("Synthetic armature hierarchy is incorrect")
    _assert_vector(
        armature.data.bones["child"].matrix_local.translation,
        (2.0, 0.0, 0.0),
    )

    subset = MeshSubset(
        name="Skinned",
        positions=((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        faces=((0, 1, 2),),
        uvs=((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        influences=(((0, 1.0),), ((1, 1.0),), ((1, 1.0),)),
        vertex_stride=16,
    )
    objects = blender_addon._create_mesh_objects(
        context,
        MeshAsset(1, "<", (subset,)),
        asset,
        settings,
        bone_names=("root", "child"),
    )
    blender_addon._bind_meshes_to_armature(objects, armature)
    if {group.name for group in objects[0].vertex_groups} != {
        "root",
        "child",
    }:
        raise AssertionError("Skinned mesh groups do not use source bone names")
    if objects[0].modifiers["Armature"].object != armature:
        raise AssertionError("Skinned mesh is not bound to its armature")

    identity_rotation = GrannyCurve(
        "D4Constant32f", 0, (0.0,), ((0.0, 0.0, 0.0, 1.0),)
    )
    identity_scale = GrannyCurve(
        "DaIdentity",
        0,
        (0.0,),
        ((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),),
    )
    reduced_scale = GrannyCurve(
        "DaConstant32f",
        0,
        (0.0,),
        ((0.8, 0.0, 0.0, 0.0, 0.8, 0.0, 0.0, 0.0, 0.8),),
    )
    root_translation = GrannyCurve(
        "DaK32fC32f",
        1,
        (0.0, 1.0),
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
    )
    child_translation = GrannyCurve(
        "DaK32fC32f",
        1,
        (0.0, 1.0),
        ((1.0, 0.0, 0.0), (1.0, 1.0, 0.0)),
    )
    animation = GrannyAnimation(
        "SyntheticAction",
        1.0,
        0.5,
        1.0,
        (
            GrannyTransformTrack(
                "root", 0, identity_rotation, root_translation, identity_scale
            ),
            GrannyTransformTrack(
                "child", 0, identity_rotation, child_translation, reduced_scale
            ),
        ),
    )
    # A clip of 2 samples a second in a scene of 24 frames a second.
    scene = context.scene
    scene.render.fps, scene.render.fps_base = 24, 1.0
    scene.frame_start, scene.frame_end = 5, 77
    scene.frame_set(9)

    def timeline():
        return (
            scene.render.fps / scene.render.fps_base,
            scene.frame_start,
            scene.frame_end,
            scene.frame_current,
        )

    before = timeline()
    # The clip uses the scale of the armature, not one that was set later.
    settings.unit_scale = 5.0
    action = blender_addon._create_animation_action(
        context, armature, skeleton, animation, settings
    )
    blender_addon._show_animation_action(context, armature, action, settings)
    if timeline() != before:
        raise AssertionError(f"Importing a clip changed the scene: {timeline()}")
    keys = {
        point.co[0]
        for curve in action.layers[0].strips[0].channelbags[0].fcurves
        for point in curve.keyframe_points
    }
    if keys != {1.0, 13.0, 25.0}:
        raise AssertionError(f"Clip keys are not at source speed: {keys}")
    if len(action.slots) != 1 or len(action.layers) != 1:
        raise AssertionError("Blender 5.2 Action slots/layers were not created")
    channelbag = action.layers[0].strips[0].channelbags[0]
    if len(channelbag.fcurves) != 20:
        raise AssertionError("Synthetic Action has the wrong F-Curve count")
    context.scene.frame_set(25)
    _assert_vector(armature.pose.bones["root"].matrix.translation, (2.0, 0.0, 0.0))
    _assert_vector(
        armature.pose.bones["child"].matrix.translation,
        (4.0, 0.0, 2.0),
    )
    _assert_vector(armature.pose.bones["child"].scale, (0.8, 0.8, 0.8))

    action_count = len(bpy.data.actions)
    context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    armature.data.edit_bones["child"].translate(Vector((0.0, 0.5, 0.0)))
    bpy.ops.object.mode_set(mode="OBJECT")
    try:
        blender_addon._create_animation_action(
            context, armature, skeleton, animation, settings
        )
    except BC2Error as exc:
        if "rest pose" not in str(exc):
            raise
    else:
        raise AssertionError("A clip was put on a changed rest pose")
    if len(bpy.data.actions) != action_count:
        raise AssertionError("A failed clip left an action behind")
    bpy.ops.object.mode_set(mode="EDIT")
    armature.data.edit_bones["child"].translate(Vector((0.0, -0.5, 0.0)))
    bpy.ops.object.mode_set(mode="OBJECT")

    additive_translation = GrannyCurve(
        "DaK32fC32f",
        1,
        (0.0, 1.0),
        ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    )
    additive_animation = GrannyAnimation(
        "SyntheticAdditive",
        1.0,
        0.5,
        1.0,
        (
            GrannyTransformTrack(
                "child",
                0,
                identity_rotation,
                additive_translation,
                identity_scale,
            ),
        ),
        (1,),
    )
    additive_base = GrannyAnimation(
        "SyntheticFacePose",
        0.5,
        0.5,
        1.0,
        (
            GrannyTransformTrack(
                "child",
                0,
                identity_rotation,
                GrannyCurve(
                    "DaConstant32f",
                    0,
                    (0.0,),
                    ((1.0, 0.0, 0.0),),
                ),
                identity_scale,
            ),
        ),
    )
    try:
        blender_addon._create_animation_action(
            context,
            armature,
            skeleton,
            additive_animation,
            settings,
        )
    except BC2Error as exc:
        if "requires an authored base pose" not in str(exc):
            raise
    else:
        raise AssertionError("Additive Action accepted no authored base pose")
    additive_action = blender_addon._create_animation_action(
        context,
        armature,
        skeleton,
        additive_animation,
        settings,
        additive_base,
    )
    if (
        additive_action["bc2_additive"] is not True
        or additive_action["bc2_additive_baked"] is not True
        or additive_action["bc2_additive_bone_count"] != 1
        or additive_action["bc2_baked_track_count"] != 1
        or additive_action["bc2_additive_base_name"]
        != "SyntheticFacePose"
    ):
        raise AssertionError("Baked additive Action metadata is incorrect")
    blender_addon._show_animation_action(
        context, armature, additive_action, settings
    )
    context.scene.frame_set(1)
    _assert_vector(armature.pose.bones["child"].location, (0.0, 0.0, 0.0))
    context.scene.frame_set(25)
    _assert_vector(armature.pose.bones["child"].location, (0.0, 0.0, 2.0))

    related_asset = {
        "id": 10,
        "path": "Animations/Test/Idle.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
        "asset_type": "GrannyAnimation",
    }
    wrong_asset = {
        "id": 11,
        "path": "Animations/Test/Wrong.res",
        "archive_path": "Dist/Other.fbrb",
        "platform": "pc",
    }
    mesh_folder_asset = {
        "id": 14,
        "path": "Characters/Test/MeshPose.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
        "asset_type": "GrannyAnimation",
    }
    entity_asset = {
        "id": 15,
        "path": "Objects/Soldiers/Test/TestSoldier.dbx",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
    }
    tree_asset = {
        "id": 16,
        "path": "Characters/AnimTree/Test.dbx",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
    }
    graph_asset = {
        "id": 17,
        "path": "Characters/Animations/GraphDelta.res",
        "archive_path": "Dist/Test.fbrb",
        "platform": "pc",
        "asset_type": "DeltaAnimation",
    }

    class RelatedCatalog:
        def assets_with_prefix(self, path_prefix, asset_type=None):
            if (
                path_prefix == "Objects/Soldiers/"
                and asset_type is None
            ):
                return (entity_asset,)
            if asset_type != "GrannyAnimation":
                raise AssertionError("Related animation search scope is wrong")
            if path_prefix == "Animations/Test/":
                return (
                    related_asset,
                    {**related_asset, "id": 12},
                    wrong_asset,
                    {
                        "id": 13,
                        "path": "Animations/Test/Nested/Ignored.res",
                        "archive_path": "Dist/Test.fbrb",
                        "platform": "pc",
                    },
                )
            if path_prefix == "Characters/Test/":
                return (mesh_folder_asset,)
            raise AssertionError("Related animation search scope is wrong")

        def archive_index_counts(self):
            return 2, 3

        def find_asset(self, path, preferred_archives=()):
            if path == related_asset["path"]:
                return related_asset
            if path == wrong_asset["path"]:
                return wrong_asset
            if path == mesh_folder_asset["path"]:
                return mesh_folder_asset
            if path == tree_asset["path"]:
                return tree_asset
            if path == graph_asset["path"]:
                return graph_asset
            return None

    class RelatedRepository:
        catalog = RelatedCatalog()

        def materialize_archive_payload(self, archive_path):
            if archive_path != "Dist/Test.fbrb":
                raise AssertionError("Unexpected archive materialization")
            return None

        def read_asset(self, asset_id, max_size=None):
            if asset_id == related_asset["id"]:
                return related_asset, b"synthetic"
            if asset_id == mesh_folder_asset["id"]:
                return mesh_folder_asset, b"synthetic"
            if asset_id == entity_asset["id"]:
                return entity_asset, b"characters/test/skeleton"
            if asset_id == tree_asset["id"]:
                return tree_asset, b"tree"
            if asset_id == graph_asset["id"]:
                return graph_asset, b"synthetic"
            raise AssertionError("Unrelated animation was read")

    parsed_types = []
    original_skeleton_path = blender_addon._skeleton_path_for_resource
    original_document_skeleton_path = (
        blender_addon._skeleton_path_for_document
    )
    original_parse_animation = blender_addon.parse_granny_animation
    original_parse_dbx = blender_addon.parse_dbx
    original_character_links = blender_addon.character_animation_links
    original_tree_references = (
        blender_addon.animation_tree_clip_references
    )
    original_replacement_references = (
        blender_addon.animation_tree_replacement_references
    )
    try:
        blender_addon._skeleton_path_for_resource = (
            lambda _repository, resource: (
                "Animations/Test/skel_Test.res"
                if resource["id"]
                in {
                    related_asset["id"],
                    mesh_folder_asset["id"],
                    graph_asset["id"],
                }
                else "Animations/Other/skel_Other.res"
            )
        )
        blender_addon._skeleton_path_for_document = (
            lambda _document, _path: "Animations/Test/skel_Test.res"
        )
        blender_addon.parse_granny_animation = (
            lambda _raw, _platform, _name, asset_type: (
                parsed_types.append(asset_type) or animation
            )
        )
        blender_addon.parse_dbx = lambda raw: raw
        blender_addon.character_animation_links = (
            lambda _document, _path: blender_addon.CharacterAnimationLinks(
                animation_tree_references=(
                    "Characters/AnimTree/Test/TREE-GUID",
                )
            )
        )
        blender_addon.animation_tree_clip_references = (
            lambda _document: (
                "Characters/Animations/GraphDelta/CLIP-GUID",
            )
        )
        blender_addon.animation_tree_replacement_references = (
            lambda _document: ()
        )
        related = blender_addon._import_related_animations(
            context,
            RelatedRepository(),
            asset,
            {
                "path": "Animations/Test/skel_Test.res",
                "archive_path": "Dist/Test.fbrb",
            },
            skeleton,
            armature,
            settings,
        )
    finally:
        blender_addon._skeleton_path_for_resource = original_skeleton_path
        blender_addon._skeleton_path_for_document = (
            original_document_skeleton_path
        )
        blender_addon.parse_granny_animation = original_parse_animation
        blender_addon.parse_dbx = original_parse_dbx
        blender_addon.character_animation_links = original_character_links
        blender_addon.animation_tree_clip_references = (
            original_tree_references
        )
        blender_addon.animation_tree_replacement_references = (
            original_replacement_references
        )
    if len(related.actions) != 3:
        raise AssertionError("Related animations were not deduplicated")
    if sorted(parsed_types) != [
        "DeltaAnimation",
        "GrannyAnimation",
        "GrannyAnimation",
    ]:
        raise AssertionError("Animations were parsed without their type")
    if armature["bc2_related_animation_count"] != 3:
        raise AssertionError("Related animation metadata is incorrect")
    warning = blender_addon._related_animation_warning(related)
    if "1 archive(s) remain unindexed" not in warning:
        raise AssertionError("Partial related animation coverage was not reported")

    # With the option on, the scene takes over the rate and range of the clip.
    settings.match_scene_to_animation = True
    blender_addon._match_frame_rate(context, animation, settings)
    matched = blender_addon._create_animation_action(
        context, armature, skeleton, animation, settings
    )
    blender_addon._show_animation_action(context, armature, matched, settings)
    if timeline() != (2.0, 1, 3, 1):
        raise AssertionError(f"The scene does not match the clip: {timeline()}")


def _cached_names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir() if any(path.glob("*"))}


def _test_operator_workflows():
    """Choose a source, index it and import from it, as a user does."""
    source = synthetic_sources
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        session = OperatorSession(folder / "cache")
        try:
            game = source.make_installed_game(folder / "game")
            package = source.make_battlefield_1943_package(folder / "package")
            _test_installed_game_workflow(session, game)
            _test_cache_cleanup(session, game, package)
            _test_battlefield_1943_workflow(session, package)
        finally:
            session.remove()


def _test_single_imports(session):
    """Import what both platforms store in the same way."""
    source = synthetic_sources
    crate = session.import_asset(f"{source.CRATE_MESH}.res")
    root = crate.only("root_collections")
    if (
        root["bc2_asset_path"] != f"{source.CRATE_MESH}.res"
        or len(crate.only("mesh_objects").data.polygons) != 1
        or crate.only("materials")["bc2_surface_name"] != "triangle"
    ):
        raise AssertionError(f"Wrong prop import: {crate.status}")

    soldier = session.import_asset(f"{source.SOLDIER_MESH}.res")
    armature = soldier.only("armature_objects")
    if (
        [bone.name for bone in armature.data.bones] != ["root", "child"]
        or soldier.only("mesh_objects").parent != armature
        or armature["bc2_asset_path"] != f"{source.SKELETON}.res"
    ):
        raise AssertionError(f"Wrong skinned mesh import: {soldier.status}")

    mesh = session.import_asset(f"{source.CRATE_MESH}_lod0_data.res")
    if len(mesh.only("mesh_objects").data.vertices) != 3:
        raise AssertionError(f"Wrong mesh data import: {mesh.status}")
    skeleton = session.import_asset(f"{source.SKELETON}.res")
    if len(skeleton.only("armature_objects").data.bones) != 2:
        raise AssertionError(f"Wrong skeleton import: {skeleton.status}")
    clip = session.import_asset(f"{source.ANIMATION}.res")
    if clip.only("actions")["bc2_asset_path"] != f"{source.ANIMATION}.res":
        raise AssertionError(f"Wrong animation import: {clip.status}")

    sound = session.import_asset(source.SOUND)
    path = Path(sound.status.partition(" to ")[2])
    if sound.objects or path.read_bytes() != source.SOUND_DATA:
        raise AssertionError(f"Wrong raw extraction: {sound.status}")
    path.unlink()
    if (
        bpy.ops.bc2.extract_selected() != {"FINISHED"}
        or path.read_bytes() != source.SOUND_DATA
    ):
        raise AssertionError("Extract Raw did not write the asset")


def _test_installed_game_workflow(session, game: Path):
    source = synthetic_sources
    session.open(game)
    settings = session.settings
    if (
        settings.source_kind != "PC_FOLDER"
        or [item.name for item in settings.available_maps] != [source.LEVEL]
        or len(settings.archives) != 3
        or settings.indexed_asset_count
    ):
        raise AssertionError(f"Wrong scan of a game folder: {settings.status}")
    session.index_archive(source.LEVEL_ARCHIVE)
    if [item.indexed for item in settings.archives] != [True, False, False]:
        raise AssertionError("Index Selected Archive indexed something else")

    _test_single_imports(session)
    text = session.import_asset(f"{source.CRATE}.dbx").only("texts")
    if 'type="Entity.StaticModelEntityData"' not in text.as_string():
        raise AssertionError("A DBX asset was not imported as text")

    # The map also needs two archives that nothing has indexed yet.
    level = session.import_map(source.LEVEL.lower())
    crate = next(obj for obj in level.mesh_objects if "Crate" in obj.name)
    x, y, z = source.CRATE_POSITION
    bpy.context.view_layer.update()
    if (
        len(level.mesh_objects) != 2
        or tuple(crate.matrix_world.translation) != (x, -z, y)
        or not all(item.indexed for item in _refreshed_archives(session))
    ):
        raise AssertionError(f"Wrong map import: {level.status}")
    terrain = session.import_asset(f"{source.TERRAIN}.Heightfield-0.res")
    if len(terrain.only("mesh_objects").data.vertices) != 16:
        raise AssertionError(f"Wrong terrain import: {terrain.status}")


def _refreshed_archives(session):
    if bpy.ops.bc2.refresh_archives() != {"FINISHED"}:
        raise AssertionError("The archive list was not refreshed")
    return session.settings.archives


def _test_cache_cleanup(session, game: Path, package: Path):
    source = synthetic_sources
    cache = session.repository.source_cache
    leftover = cache / "bc2-cab-left"
    leftover.mkdir()
    (leftover / "part.fbrb").write_bytes(b"part")
    if _cached_names(cache) != {"payloads", "assets", leftover.name}:
        raise AssertionError(f"Unexpected cache: {_cached_names(cache)}")

    if bpy.ops.bc2.scan_source() != {"RUNNING_MODAL"}:
        raise AssertionError("The scan did not start")
    if bpy.ops.bc2.clean_cache() != {"CANCELLED"} or not leftover.exists():
        raise AssertionError("The cache was cleaned during a scan")
    session.finish_scan()

    if bpy.ops.bc2.clean_cache() != {"FINISHED"}:
        raise AssertionError("The cache was not cleaned")
    if _cached_names(cache) != {"assets"}:
        raise AssertionError(f"Wrong cleanup: {_cached_names(cache)}")
    if not session.settings.status.startswith("Deleted "):
        raise AssertionError(f"Wrong cleanup status: {session.settings.status}")
    bpy.ops.bc2.clean_cache(assets=True)
    if _cached_names(cache):
        raise AssertionError("Extracted assets were not deleted")
    # The catalog, and with it the asset list, is still good.
    session.import_asset(f"{source.CRATE_MESH}.res").only("mesh_objects")

    # An unavailable source may be the one that a catalog belongs to.
    session.preferences.source_path = str(game.with_name("missing"))
    bpy.ops.bc2.clean_cache(catalogs=True)
    if not (cache / "catalog.sqlite3").exists():
        raise AssertionError("A catalog that may be in use was deleted")
    session.open(package)
    bpy.ops.bc2.clean_cache(catalogs=True)
    if (cache / "catalog.sqlite3").exists() or session.repository.needs_scan():
        raise AssertionError("The wrong catalog was deleted")


def _test_battlefield_1943_workflow(session, package: Path):
    session.open(package)
    settings = session.settings
    if (
        settings.source_kind != "XBOX360_STFS"
        or not settings.archives[0].indexed
        or not settings.indexed_asset_count
    ):
        raise AssertionError(f"Wrong scan of a package: {settings.status}")
    _test_single_imports(session)


def main():
    if blender_addon._np is None:
        raise AssertionError("Blender NumPy is unavailable")
    _test_settings_registration(bpy.context)
    _test_background_scan(bpy.context)
    _test_settings_survive_opening_a_file()
    _test_import_policies(bpy.context)
    _test_operator_options()
    _test_direct_mesh_set_dispatch(bpy.context)
    _test_direct_heightfield_byte_order(bpy.context)
    _test_mesh(bpy.context)
    _test_composite_parts(bpy.context)
    _test_terrain(bpy.context)
    _test_expression_nodes()
    _test_visual_terrain()
    _test_level_weather()
    _test_native_image(bpy.context)
    _test_python_fallback()
    _test_stored_normals()
    _test_source_render_state()
    _test_linked_map_geometry(bpy.context)
    _test_damaged_map(bpy.context)
    _test_failed_import(bpy.context)
    _test_destroyed_map_parts()
    _test_standalone_destruction_state()
    _test_verified_normal_graph()
    _test_shader_key_alias()
    _test_shader_driven_vehicle_routes()
    _test_reflected_material_roles()
    _test_verified_vehicle_material_graphs()
    _test_character_material_graph()
    _test_direct_bf1943_shader_discovery()
    _test_degenerate_subset_materials()
    _test_armature_and_action(bpy.context)
    _test_operator_workflows()
    print(
        "PASS Blender mesh, composite, rig, action, terrain, map, material, "
        "fallback, DDS, and operator paths",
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
