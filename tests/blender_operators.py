# SPDX-License-Identifier: GPL-3.0-or-later

"""Use the add-on through the operators that its panels show.

Calling an internal function instead skips the checks and the dispatch of the
operator, so an import that no user can finish could still pass a test.
"""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path

import addon_utils
import bpy


ROOT = Path(__file__).resolve().parents[1]
INSTALLED_EXTENSION = "bl_ext.user_default.bc2_frostbite_importer"

# The checkout stays importable, for tests that read source data themselves.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class NewData:
    """The datablocks that one operator call added to the file."""

    _KINDS = (
        "actions",
        "armatures",
        "collections",
        "images",
        "materials",
        "meshes",
        "objects",
        "texts",
        "worlds",
    )

    def __init__(self):
        self._before = {
            kind: set(getattr(bpy.data, kind)) for kind in self._KINDS
        }
        self.status = ""

    def finish(self, status: str):
        for kind, before in self._before.items():
            added = [
                item for item in getattr(bpy.data, kind) if item not in before
            ]
            setattr(self, kind, added)
        self.status = status
        return self

    @property
    def mesh_objects(self):
        return [obj for obj in self.objects if obj.type == "MESH"]

    @property
    def armature_objects(self):
        return [obj for obj in self.objects if obj.type == "ARMATURE"]

    @property
    def root_collections(self):
        nested = {
            child
            for collection in self.collections
            for child in collection.children
        }
        return [item for item in self.collections if item not in nested]

    @property
    def components(self):
        """The collection of each assembly component, in source order."""
        return sorted(
            (item for item in self.collections if "bc2_component_index" in item),
            key=lambda item: item["bc2_component_index"],
        )

    def only(self, kind: str):
        """Return the single new item of a kind."""
        items = getattr(self, kind)
        if len(items) != 1:
            raise AssertionError(
                f"The import added {len(items)} {kind.replace('_', ' ')}, "
                f"expected one: {[item.name for item in items]}"
            )
        return items[0]


def mesh_objects_in(collection):
    return [obj for obj in collection.all_objects if obj.type == "MESH"]


class OperatorSession:
    """The enabled add-on with its own asset cache.

    It comes from this checkout, or with ``installed`` from the extension that
    is installed in Blender.
    """

    def __init__(self, cache, *, installed: bool = False):
        self.package = "bc2_frostbite_importer"
        self.module_name = self.package
        if installed:
            self.module_name = INSTALLED_EXTENSION
            self.package = f"{INSTALLED_EXTENSION}.{self.package}"
        if addon_utils.enable(self.module_name, default_set=True) is None:
            raise AssertionError(f"{self.module_name} cannot be enabled")
        self.addon = importlib.import_module(self.package + ".blender_addon")
        self.preferences.cache_directory = str(cache)
        # Blender keeps the settings of an add-on that was enabled before.
        self._run(bpy.ops.bc2.reset_import_options)

    def core(self, name: str):
        """Import a parser module of the add-on under test."""
        return importlib.import_module(f"{self.package}.core.{name}")

    @property
    def preferences(self):
        return bpy.context.preferences.addons[self.module_name].preferences

    @property
    def settings(self):
        return self.addon._settings(bpy.context)

    @property
    def repository(self):
        """The repository the operators use, for checking source data."""
        return self.addon._get_repository(bpy.context)

    def options(self, **values):
        """Set import options as the panel and the preferences do."""
        settings = self.settings
        for name, value in values.items():
            setattr(
                settings if hasattr(settings, name) else self.preferences,
                name,
                value,
            )

    def finish_scan(self, seconds: float = 3600.0):
        """Wait for the scan, whose timer does not run without a window."""
        deadline = time.monotonic() + seconds
        while self.addon._watch_scan() is not None:
            if time.monotonic() > deadline:
                raise AssertionError("The source scan did not finish")
            time.sleep(0.01)
        return self.settings.status

    def index_archive(self, path: str):
        """Select an archive row and index it, unless that is done."""
        settings = self.settings
        for index, item in enumerate(settings.archives):
            if item.path.casefold() == path.casefold():
                break
        else:
            raise AssertionError(f"The source has no archive {path}")
        if item.indexed:
            return
        settings.active_archive_index = index
        self._run(bpy.ops.bc2.index_archive)
        status = self.finish_scan()
        row = self.repository.catalog.archive_by_path(path)
        if not row["indexed"]:
            raise AssertionError(f"{path} was not indexed: {status}")

    def open(self, source, *archives: str) -> str:
        """Choose a source and index the archives that a test reads."""
        self.settings.archive_search = ""
        if Path(source).is_dir():
            self._run(bpy.ops.bc2.choose_folder, directory=str(source))
        else:
            self._run(bpy.ops.bc2.choose_source, filepath=str(source))
        status = self.finish_scan()
        if not self.settings.archives:
            raise AssertionError(f"The scan listed no archives: {status}")
        for path in archives:
            self.index_archive(path)
        return status

    def select(self, path: str, archive: str | None = None):
        """Find an asset in the browser and make its row the active one."""
        settings = self.settings
        settings.content_group = "ALL"
        settings.category = "ALL"
        settings.search = path
        settings.hide_lod_variants = False
        settings.collapse_virtual_paths = archive is None
        self._run(bpy.ops.bc2.refresh_assets)
        while True:
            for index, item in enumerate(settings.assets):
                if item.path.casefold() == path.casefold() and (
                    archive is None
                    or item.archive_path.casefold() == archive.casefold()
                ):
                    settings.active_asset_index = index
                    return item
            page = settings.page
            self._run(bpy.ops.bc2.change_page, delta=1)
            if settings.page == page:
                raise AssertionError(f"The browser does not list {path}")

    def import_asset(self, path: str, archive: str | None = None) -> NewData:
        self.select(path, archive)
        return self.run_import(bpy.ops.bc2.import_selected)

    def import_map(self, level: str) -> NewData:
        self.settings.map_name = level
        return self.run_import(bpy.ops.bc2.import_map)

    def run_import(self, operator) -> NewData:
        added = NewData()
        self._run(operator)
        return added.finish(self.settings.status)

    def close(self):
        self.addon._close_repository()

    def remove(self):
        """Disable the add-on, as if it had never been used."""
        self.close()
        addon_utils.disable(self.module_name, default_set=True)

    def _run(self, operator, **options):
        """Call an operator; an error report raises ``RuntimeError``."""
        result = operator("EXEC_DEFAULT", **options)
        if result != {"FINISHED"}:
            raise AssertionError(
                f"{operator.idname_py()} returned {result}: "
                f"{self.settings.status}"
            )
