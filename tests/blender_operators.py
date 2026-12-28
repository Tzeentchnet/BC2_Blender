# SPDX-License-Identifier: GPL-3.0-or-later

"""Use the add-on through the operators that its panels show.

Calling an internal function instead skips the checks and the dispatch of the
operator, so an import that no user can finish could still pass a test.
"""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path, PurePosixPath

import addon_utils
import bpy


ROOT = Path(__file__).resolve().parents[1]
INSTALLED_EXTENSION = "bl_ext.user_default.bc2_frostbite_importer"

# The checkout stays importable, for tests that read source data themselves.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def uv_maps_of(node) -> set[str]:
    """Names of the UV maps that decide where an image node samples."""
    if node.type == "UVMAP":
        return {node.uv_map}
    return {
        name
        for socket in node.inputs
        for link in socket.links
        for name in uv_maps_of(link.from_node)
    }


def _socket_values(socket, uv) -> tuple[float, ...]:
    """Values of an input when every UV map holds ``uv``."""
    if not socket.is_linked:
        value = socket.default_value
        return tuple(value) if hasattr(value, "__len__") else (value,)
    link = socket.links[0]
    node = link.from_node
    if node.type == "UVMAP":
        return (*uv, 0.0)
    if node.type not in {"SEPXYZ", "COMBXYZ", "MATH", "VECT_MATH"}:
        raise ValueError(f"{node.type} is no plain texture coordinate")
    inputs = [
        _socket_values(item, uv)
        for item in node.inputs
        if item.enabled
    ]
    if node.type == "SEPXYZ":
        return (inputs[0]["XYZ".index(link.from_socket.name)],)
    if node.type == "COMBXYZ":
        return tuple(value for (value,) in inputs)
    return tuple(
        {
            "ADD": lambda a, b: a + b,
            "SUBTRACT": lambda a, b: a - b,
            "MULTIPLY": lambda a, b: a * b,
            "MULTIPLY_ADD": lambda a, b, c: a * b + c,
        }[node.operation](*values)
        for values in zip(*inputs)
    )


def uv_scale_of(node) -> tuple[float, float] | None:
    """How often an image repeats per UV unit, or None if that varies."""
    try:
        start, end = (
            _socket_values(node.inputs["Vector"], uv)
            for uv in ((0.0, 0.0), (1.0, 1.0))
        )
    except ValueError:
        return None
    return tuple(round(b - a, 4) for a, b in zip(start[:2], end))


def sampled_textures(material) -> dict[str, set]:
    """UV map and repeats of the textures that a material uses, by name."""
    textures = {}
    for node in material.node_tree.nodes:
        if (
            node.type != "TEX_IMAGE"
            or node.image is None
            or not any(output.is_linked for output in node.outputs)
        ):
            continue
        name = PurePosixPath(node.image["bc2_asset_path"]).name
        textures.setdefault(name.casefold().removesuffix(".res"), set()).add(
            (*sorted(uv_maps_of(node)), uv_scale_of(node))
        )
    return textures


def color_status(addon, shader_material, layouts, variant) -> str:
    """How a shader gives its color, or why it cannot be followed.

    ``addon`` is the ``blender_addon`` module that is being checked.
    """
    state = shader_material.render_state(variant)
    _, surface, lit, problem = addon._shader_surface(
        shader_material, layouts, state is not None and state.transparent
    )
    if surface is None:
        return problem or "no program draws a color"
    if surface.color is None:
        return surface.problem
    return "decoded" if lit else "decoded unlit"


def decoded_problems(material, *, normal=True, glass=False) -> list[str]:
    """How a material differs from one that follows its shader program."""
    if material is None:
        return ["missing"]
    shader = next(
        node
        for node in material.node_tree.nodes
        if node.type == "BSDF_PRINCIPLED"
    )
    checks = {
        "status": (
            material.get("bc2_material_status") == "resolved material graph"
        ),
        "color": str(material.get("bc2_color_model")).startswith("decoded "),
        "normal": not normal
        or material.get("bc2_normal_model") == "decoded pixel shader"
        and shader.inputs["Normal"].is_linked,
        "opacity": not glass
        or shader.inputs["Alpha"].is_linked
        and material.surface_render_method == "DITHERED"
        and material.get("bc2_alpha_mode")
        == "source blend on decoded opacity",
    }
    return [name for name, passed in checks.items() if not passed]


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
        # Changing a filter lists the assets again, as in the sidebar.
        self._run(bpy.ops.bc2.set_filters, search=path)
        settings.hide_lod_variants = False
        settings.collapse_virtual_paths = archive is None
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
