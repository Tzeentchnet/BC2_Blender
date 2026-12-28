# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Callable, Iterable

from .dbx import DbxDocument, DbxElement, float32_from_text, parse_dbx
from .errors import BC2Error, CorruptDataError, ExtractionError
from .installed import BASE_PREFIX, PACKAGE_PREFIX
from .repository import AssetRepository
from .source import PC_SOURCE_KINDS
from .weather import WEATHER_ENTITY_TYPE, LevelWeather, read_weather


GROUP_TYPES = {
    "GameSharedResources.ForestEntityData",
    "GameSharedResources.MiddlegrowthModelGroupEntityData",
    "GameSharedResources.RigidModelGroupEntityData",
    "GameSharedResources.StaticModelGroupEntityData",
}

TERRAIN_DECAL_TYPES = (
    "Terrain.TerrainFullDecal",
    "Terrain.TerrainGroupDecal",
    "Terrain.TerrainSplineDecal",
)

PC_CHARACTER_SHADER_ARCHIVE = "Dist/win32/levels/mp_001/level-00.fbrb"
PC_CHARACTER_SHADER_PATH = "Levels/mp_001/shaders/Dx11_Single.res"
SUPPORTED_MAP_SOURCE_KINDS = PC_SOURCE_KINDS | {"XBOX360_STFS"}


def _unique_virtual_paths(paths: Iterable[str]) -> tuple[str, ...]:
    unique = {}
    for path in paths:
        unique.setdefault(path.casefold(), path)
    return tuple(unique.values())


def _discover_levels(
    archive_paths: Iterable[str],
    platform_directory: str,
    level_filenames: frozenset[str],
) -> tuple[str, ...]:
    level_files: dict[str, tuple[str, set[str]]] = {}
    for archive_path in archive_paths:
        parts = archive_path.replace("\\", "/").split("/")
        if (
            platform_directory == "win32"
            and len(parts) == 4
            and parts[0].casefold() == "package"
        ):
            # Patch and add-on archives of an installed PC game.
            parts[:1] = ["dist", platform_directory]
        if (
            len(parts) != 5
            or [part.casefold() for part in parts[:3]]
            != ["dist", platform_directory, "levels"]
        ):
            continue
        filename = parts[4].casefold()
        if filename not in level_filenames | {"terrain-00.fbrb"}:
            continue
        key = parts[3].casefold()
        if key.endswith("_common"):
            # Archives shared by several levels. They hold no level of their
            # own, although some also come with shared terrain.
            continue
        display_name, files = level_files.setdefault(
            key,
            (parts[3].upper(), set()),
        )
        files.add(filename)

    return tuple(
        display_name
        for _, (display_name, files) in sorted(level_files.items())
        if "terrain-00.fbrb" in files and level_filenames & files
    )


def discover_pc_levels(archive_paths: Iterable[str]) -> tuple[str, ...]:
    return _discover_levels(
        archive_paths,
        "win32",
        frozenset({"level-00.fbrb"}),
    )


def discover_xbox360_levels(
    archive_paths: Iterable[str],
) -> tuple[str, ...]:
    return _discover_levels(
        archive_paths,
        "xenon",
        frozenset({"reduced-level-00.fbrb"}),
    )


def discover_levels(archive_paths: Iterable[str]) -> tuple[str, ...]:
    paths = tuple(archive_paths)
    return tuple(
        sorted(
            {
                *discover_pc_levels(paths),
                *discover_xbox360_levels(paths),
            }
        )
    )


def pc_level_archive_paths(
    level_name: str,
    *,
    include_terrain: bool = True,
) -> tuple[str, ...]:
    level = level_name.casefold()
    paths = [f"Dist/win32/levels/{level}/level-00.fbrb"]
    if include_terrain:
        paths.append(f"Dist/win32/levels/{level}/terrain-00.fbrb")
    if level.startswith("sp_"):
        paths.append("Dist/win32/levels/sp_common/level-00.fbrb")
    paths.append("Dist/win32/levels/mp_common/level-00.fbrb")
    return tuple(paths)


def xbox360_level_archive_paths(
    level_name: str,
    *,
    include_terrain: bool = True,
) -> tuple[str, ...]:
    level = level_name.casefold()
    paths = [f"Dist/xenon/levels/{level}/reduced-level-00.fbrb"]
    if include_terrain:
        paths.append(f"Dist/xenon/levels/{level}/terrain-00.fbrb")
    paths.append("Dist/xenon/levels/levels-common-00.fbrb")
    return tuple(paths)


def level_archive_paths(
    source_kind: str,
    level_name: str,
    *,
    include_terrain: bool = True,
) -> tuple[str, ...]:
    if source_kind in PC_SOURCE_KINDS:
        return pc_level_archive_paths(
            level_name,
            include_terrain=include_terrain,
        )
    if source_kind == "XBOX360_STFS":
        return xbox360_level_archive_paths(
            level_name,
            include_terrain=include_terrain,
        )
    raise ExtractionError(
        f"Whole-map import is not supported for source kind {source_kind}"
    )


def repository_level_archive_paths(
    repository: AssetRepository,
    level_name: str,
    *,
    include_terrain: bool = True,
) -> tuple[str, ...]:
    """Archives a level needs, highest priority first.

    An installed game can hold patched archives in ``Package``. Each base
    archive is replaced by the list its bundle manifest gives, or by its
    ``Package`` twin and itself when the manifest does not name it. A base
    path with no file at all is kept so that indexing reports it as missing.
    """
    base_paths = level_archive_paths(
        repository.kind,
        level_name,
        include_terrain=include_terrain,
    )
    if repository.kind != "PC_FOLDER":
        return base_paths

    def existing(paths: Iterable[str]) -> list[str]:
        rows = (repository.catalog.archive_by_path(path) for path in paths)
        return [str(row["path"]) for row in rows if row is not None]

    own_folder = f"/levels/{level_name.casefold()}/"
    own: list[str] = []
    shared: list[str] = []
    for base_path in base_paths:
        bundle = base_path[len(BASE_PREFIX):]
        targets = existing(repository.source.bundle_targets(bundle)) or existing(
            (PACKAGE_PREFIX + bundle, base_path)
        )
        for path in targets or (base_path,):
            (own if own_folder in path.casefold() else shared).append(path)
    return _unique_virtual_paths((*own, *shared))


@dataclass(frozen=True)
class FrostbiteTransform:
    values: tuple[float, ...]

    def __post_init__(self):
        if len(self.values) != 16:
            raise CorruptDataError(
                f"Frostbite transform has {len(self.values)} values, expected 16"
            )
        if not all(math.isfinite(value) for value in self.values):
            raise CorruptDataError("Frostbite transform contains a non-finite value")

    @property
    def translation(self) -> tuple[float, float, float]:
        return self.values[12], self.values[13], self.values[14]

    def blender_translation(
        self,
        axis_conversion: bool = True,
        unit_scale: float = 1.0,
    ) -> tuple[float, float, float]:
        x, y, z = self.translation
        if axis_conversion:
            return x * unit_scale, -z * unit_scale, y * unit_scale
        return x * unit_scale, y * unit_scale, z * unit_scale

    def blender_matrix(
        self,
        axis_conversion: bool = True,
        unit_scale: float = 1.0,
    ) -> tuple[tuple[float, float, float, float], ...]:
        values = self.values
        frostbite = (
            (values[0], values[4], values[8]),
            (values[1], values[5], values[9]),
            (values[2], values[6], values[10]),
        )
        if axis_conversion:
            axis = (
                (1.0, 0.0, 0.0),
                (0.0, 0.0, -1.0),
                (0.0, 1.0, 0.0),
            )
            linear = _matrix_multiply(
                _matrix_multiply(axis, frostbite),
                _matrix_transpose(axis),
            )
        else:
            linear = frostbite
        translation = self.blender_translation(axis_conversion, unit_scale)
        return (
            (*linear[0], translation[0]),
            (*linear[1], translation[1]),
            (*linear[2], translation[2]),
            (0.0, 0.0, 0.0, 1.0),
        )


@dataclass(frozen=True)
class SurfaceShader:
    name: str
    reference: str
    database_key: str
    shader_partition: str = ""


# Per component, mesh part names from the highest to the lowest health state.
PartStates = tuple[tuple[str, ...], ...]
_PART_STATES_KEY = "|states:"
DESTRUCTION_STATES = ("INTACT", "DAMAGED", "DESTROYED")


@dataclass(frozen=True)
class PartSelection:
    hidden: tuple[str, ...]
    unmatched: tuple[str, ...]


@dataclass(frozen=True)
class MeshDefinition:
    key: str
    reference: str
    name: str
    mesh_data_path: str
    shader_set_reference: str | None
    surfaces: tuple[SurfaceShader, ...]
    part_states: PartStates = ()
    # The descriptor names no surfaces; see ``with_database_surfaces``.
    surfaces_from_database: bool = False

    @property
    def source_key(self) -> str:
        """The key without part states: the mesh and its shader set."""
        return self.key.partition(_PART_STATES_KEY)[0]


def with_database_surfaces(
    definition: MeshDefinition,
    material_keys: Iterable[str],
) -> MeshDefinition:
    """Give a mesh without any surface those that a shader database has for it.

    A database key is the mesh name followed by the shader partition. Nothing
    in the source links a subset to one of these, only the names do.
    """
    if definition.surfaces:
        return definition
    prefix = definition.name.casefold() + "/"
    surfaces = tuple(
        SurfaceShader(
            name=PurePosixPath(key).name,
            reference="",
            database_key=key,
            shader_partition=key[len(prefix) :],
        )
        for key in material_keys
        if key.casefold().startswith(prefix)
    )
    if not surfaces:
        return definition
    return replace(
        definition,
        surfaces=surfaces,
        surfaces_from_database=True,
    )


@dataclass(frozen=True)
class LevelPlacement:
    guid: str
    name: str
    source: str
    entity_type: str
    reference: str
    mesh_key: str
    transform: FrostbiteTransform
    enumeration: int | None


@dataclass(frozen=True)
class LevelIssue:
    code: str
    message: str
    reference: str | None = None


@dataclass(frozen=True)
class LevelScene:
    name: str
    placements: tuple[LevelPlacement, ...]
    meshes: tuple[MeshDefinition, ...]
    terrain_transform: FrostbiteTransform | None
    heightfield_paths: tuple[str, ...]
    terrain_material_map_path: str | None
    water_mesh_path: str | None
    shader_database_path: str | None
    issues: tuple[LevelIssue, ...]
    visual_terrain_path: str | None = None
    weather: LevelWeather | None = None


@dataclass(frozen=True)
class _Blueprint:
    reference: str
    name: str
    entity_type: str
    mesh_reference: str | None
    shader_set_reference: str | None
    part_states: PartStates = ()


def _matrix_multiply(left, right):
    return tuple(
        tuple(
            sum(left[row][index] * right[index][column] for index in range(3))
            for column in range(3)
        )
        for row in range(3)
    )


def _matrix_transpose(matrix):
    return tuple(
        tuple(matrix[column][row] for column in range(3))
        for row in range(3)
    )


def _field(element: DbxElement | None, name: str) -> DbxElement | None:
    return element.child("field", name) if element is not None else None


def _field_value(element: DbxElement | None, name: str) -> str | None:
    field = _field(element, name)
    return field.value if field is not None else None


def _field_reference(element: DbxElement | None, name: str) -> str | None:
    field = _field(element, name)
    if field is None:
        return None
    reference = field.attribute("ref")
    return (
        reference
        if reference and reference.casefold() != "null"
        else None
    )


def _array(element: DbxElement | None, name: str) -> DbxElement | None:
    return element.child("array", name) if element is not None else None


def _array_references(element: DbxElement | None, name: str) -> tuple[str, ...]:
    array = _array(element, name)
    if array is None:
        return ()
    return tuple(
        reference
        for item in array.children_named("item")
        if (reference := item.attribute("ref"))
        and reference.casefold() != "null"
    )


def _number_array(
    element: DbxElement | None,
    name: str,
    convert=float,
) -> tuple[float, ...]:
    array = _array(element, name)
    if array is None or array.value is None or not array.value:
        return ()
    try:
        return tuple(convert(value) for value in array.value.split("/"))
    except ValueError as exc:
        raise CorruptDataError(f"Invalid DBX numeric array {name}") from exc


def _transform(element: DbxElement | None) -> FrostbiteTransform | None:
    value = element.child("complex", "Transform") if element is not None else None
    if value is None or not value.value:
        return None
    try:
        return FrostbiteTransform(
            tuple(
                float32_from_text(component)
                for component in value.value.split("/")
            )
        )
    except ValueError as exc:
        raise CorruptDataError("Invalid DBX Transform values") from exc


def _part_health_states(
    document: DbxDocument,
    entity: DbxElement,
) -> PartStates:
    """Mesh part names of each component, from highest to lowest health.

    An empty name is a state without a mesh. Components without health states
    or without any named mesh are left out, and repeated ones are merged.
    """
    components = set()
    visited = set()
    pending = list(_array_references(entity, "Components"))
    while pending:
        component = document.instance(pending.pop())
        if component is None or id(component) in visited:
            continue
        visited.add(id(component))
        pending.extend(_array_references(component, "Components"))
        states = []
        for reference in _array_references(component, "HealthStates"):
            state = document.instance(reference)
            health = _field_value(state, "Health")
            if health is None:
                continue
            try:
                threshold = float(health)
            except ValueError as exc:
                raise CorruptDataError(
                    "Part health-state threshold is not numeric"
                ) from exc
            states.append(
                (threshold, (_field_value(state, "MeshName") or "").casefold())
            )
        states.sort(key=lambda item: -item[0])
        names = tuple(name for _, name in states)
        if any(names):
            components.add(names)
    return tuple(sorted(components))


def mesh_part_states(
    document: DbxDocument,
    owns_mesh: Callable[[DbxElement, str], bool],
) -> PartStates:
    """Part states of the only entity in a blueprint that uses a mesh.

    `owns_mesh` receives each entity and its `Mesh` reference. No match, or
    more than one, gives no states: the owner is never guessed.
    """
    entities = [
        instance
        for instance in document.root.children_named("instance")
        if (reference := _field_reference(instance, "Mesh")) is not None
        and owns_mesh(instance, reference)
    ]
    if len(entities) != 1:
        return ()
    return _part_health_states(document, entities[0])


def grouped_blueprint_path(mesh_partition: str) -> str | None:
    """The sibling blueprint `<Object>.dbx` of an `<Object>_Mesh` partition."""
    if not mesh_partition.casefold().endswith("_mesh"):
        return None
    return mesh_partition[: -len("_mesh")] + ".dbx"


def select_destruction_parts(
    part_states: PartStates,
    destruction_state: str,
    part_names: Iterable[str],
) -> PartSelection:
    """Choose the mesh parts to hide for one destruction state.

    Each component shows one of its states: the highest for `INTACT`, the
    lowest that still has a mesh for `DAMAGED`, and the lowest for
    `DESTROYED`. If the mesh has no part with the chosen name, the nearest
    healthier state that does match is shown instead. A part that any
    component shows stays visible.
    """
    if destruction_state not in DESTRUCTION_STATES:
        raise ValueError(f"Unknown destruction state: {destruction_state}")
    available = {name.casefold() for name in part_names}
    named = {name for states in part_states for name in states if name}
    shown = set()
    unmatched = set()
    for states in part_states:
        if destruction_state == "INTACT":
            if states[0]:
                shown.add(states[0])
            continue
        chosen = len(states) - 1
        if destruction_state == "DAMAGED":
            while chosen and not states[chosen]:
                chosen -= 1
        if not states[chosen]:
            unmatched.update(
                name for name in states if name and name not in available
            )
            continue
        for name in reversed(states[: chosen + 1]):
            if name in available:
                shown.add(name)
                break
            if name:
                unmatched.add(name)
    hidden = named - shown
    if destruction_state == "INTACT":
        unmatched = hidden - available
    return PartSelection(
        hidden=tuple(sorted(hidden & available)),
        unmatched=tuple(sorted(unmatched)),
    )


def split_reference(reference: str) -> tuple[str, str]:
    if "/" not in reference:
        raise CorruptDataError(f"DBX reference has no partition path: {reference}")
    partition, guid = reference.rsplit("/", 1)
    if not partition or not guid:
        raise CorruptDataError(f"Malformed DBX reference: {reference}")
    return partition, guid


def index_level_archives(
    repository: AssetRepository,
    level_name: str,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[str, ...]:
    if repository.kind not in SUPPORTED_MAP_SOURCE_KINDS:
        raise ExtractionError(
            "Whole-map import currently supports PC retail ISOs, installed "
            "PC games, and Battlefield 1943 Xbox LIVE packages"
        )
    archive_paths = repository_level_archive_paths(repository, level_name)
    for index, path in enumerate(archive_paths, 1):
        archive = repository.catalog.archive_by_path(path)
        if archive is None:
            raise ExtractionError(
                f"Required level archive is not in the source: {path}"
            )
        if not bool(archive["indexed"]):
            repository.index_archive_path(path)
        repository.materialize_archive_payload(path)
        if progress:
            progress(index, len(archive_paths), path)
    return archive_paths


def index_pc_level_archives(
    repository: AssetRepository,
    level_name: str,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[str, ...]:
    if repository.kind not in PC_SOURCE_KINDS:
        raise ExtractionError("Expected a PC retail ISO or installed game")
    return index_level_archives(repository, level_name, progress)


def index_pc_character_shader_archive(
    repository: AssetRepository,
) -> str:
    if repository.kind not in PC_SOURCE_KINDS:
        raise ExtractionError(
            "Character shader materials currently require a PC retail ISO "
            "or installed game"
        )
    repository.index_archive_path(PC_CHARACTER_SHADER_ARCHIVE)
    repository.materialize_archive_payload(PC_CHARACTER_SHADER_ARCHIVE)
    return PC_CHARACTER_SHADER_ARCHIVE


# What following one reference to a missing or damaged resource can raise.
_REFERENCE_ERRORS = (BC2Error, OSError, ValueError)


class LevelResolver:
    def __init__(
        self,
        repository: AssetRepository,
        level_name: str,
        preferred_archives: tuple[str, ...] = (),
    ):
        self.repository = repository
        self.level_name = level_name.upper()
        self.preferred_archives = preferred_archives
        self._documents: dict[str, DbxDocument] = {}
        self._blueprints: dict[str, _Blueprint] = {}
        self._meshes: dict[str, MeshDefinition] = {}
        self._issues: list[LevelIssue] = []
        self._grouped_part_states: dict[str, PartStates] = {}

    def _document(self, path: str) -> DbxDocument:
        key = path.casefold()
        document = self._documents.get(key)
        if document is None:
            _, data = self.repository.read_asset_path(
                path,
                max_size=256 << 20,
                preferred_archives=self.preferred_archives,
            )
            document = parse_dbx(data)
            self._documents[key] = document
        return document

    def _external_instance(
        self, reference: str
    ) -> tuple[DbxDocument, DbxElement]:
        partition, guid = split_reference(reference)
        document = self._document(partition + ".dbx")
        instance = document.instance(guid)
        if instance is None:
            raise CorruptDataError(
                f"DBX instance {guid} is missing from {partition}.dbx"
            )
        return document, instance

    def _blueprint(self, reference: str) -> _Blueprint:
        key = reference.casefold()
        cached = self._blueprints.get(key)
        if cached is not None:
            return cached
        document, target = self._external_instance(reference)
        object_reference = _field_reference(target, "Object")
        entity = document.instance(object_reference) if object_reference else target
        if entity is None:
            raise CorruptDataError(
                f"Blueprint object is missing for {reference}"
            )
        partition, _ = split_reference(reference)
        blueprint = _Blueprint(
            reference=reference,
            name=(
                _field_value(entity, "Name")
                or _field_value(target, "Name")
                or PurePosixPath(partition).name
            ),
            entity_type=entity.attribute("type") or "<unknown>",
            mesh_reference=_field_reference(entity, "Mesh"),
            shader_set_reference=_field_reference(entity, "MeshShaderSet"),
            part_states=_part_health_states(document, entity),
        )
        self._blueprints[key] = blueprint
        return blueprint

    def _shader_set(
        self,
        mesh_document: DbxDocument,
        reference: str,
    ) -> DbxElement | None:
        """Find a shader set in the mesh's own document or in another one."""
        if "/" in reference:
            return self._external_instance(reference)[1]
        return mesh_document.instance(reference)

    def _shader_sets(
        self,
        mesh_document: DbxDocument,
        mesh_instance: DbxElement,
        override_reference: str | None,
    ) -> tuple[str | None, tuple[DbxElement, ...]]:
        shader_sets = _array_references(mesh_instance, "ShaderSets")
        default_reference = shader_sets[0] if shader_sets else None
        resolved = []
        if default_reference:
            try:
                default_set = self._shader_set(
                    mesh_document,
                    default_reference,
                )
            except _REFERENCE_ERRORS as exc:
                # The geometry and any override are still usable.
                self._skip("shader_set_unresolved", default_reference, exc)
                default_set = None
            if default_set is not None:
                resolved.append(default_set)
        selected_reference = override_reference or default_reference
        if override_reference:
            override_set = self._shader_set(mesh_document, override_reference)
            if override_set is not None and override_set not in resolved:
                resolved.append(override_set)
        return selected_reference, tuple(resolved)

    def _mesh(
        self,
        mesh_reference: str,
        shader_set_override: str | None,
        part_states: PartStates = (),
    ) -> MeshDefinition:
        key = (
            mesh_reference.casefold()
            + "|"
            + (shader_set_override or "").casefold()
        )
        if any(len(states) > 1 for states in part_states):
            # Blueprints can share a mesh but define different damage states.
            key += _PART_STATES_KEY + ";".join(
                ",".join(states) for states in part_states
            )
        cached = self._meshes.get(key)
        if cached is not None:
            return cached
        partition, guid = split_reference(mesh_reference)
        document = self._document(partition + ".dbx")
        mesh_instance = document.instance(guid)
        if mesh_instance is None:
            raise CorruptDataError(
                f"Mesh instance {guid} is missing from {partition}.dbx"
            )
        mesh_row = self.repository.catalog.find_mesh_data(
            partition,
            self.preferred_archives,
        )
        if mesh_row is None:
            raise ExtractionError(f"LOD MeshData was not found for {partition}")
        shader_set_reference, shader_sets = self._shader_sets(
            document,
            mesh_instance,
            shader_set_override,
        )
        surface_order = []
        surfaces_by_name = {}
        for shader_set in shader_sets:
            surface_array = _array(shader_set, "SurfaceShaders")
            if surface_array is None:
                continue
            for surface in surface_array.children_named("complex"):
                name = _field_value(surface, "Name") or "<unnamed>"
                reference = _field_reference(surface, "Shader")
                if reference is None:
                    self._issues.append(
                        LevelIssue(
                            code="missing_shader_reference",
                            message=f"Surface {name} has no shader reference",
                            reference=mesh_reference,
                        )
                    )
                    continue
                shader_partition, _ = split_reference(reference)
                mesh_name = _field_value(mesh_instance, "Name") or partition
                normalized_name = "".join(
                    character
                    for character in name.casefold()
                    if character.isalnum()
                )
                if normalized_name not in surfaces_by_name:
                    surface_order.append(normalized_name)
                surfaces_by_name[normalized_name] = SurfaceShader(
                    name=name,
                    reference=reference,
                    database_key=f"{mesh_name}/{shader_partition}",
                    shader_partition=shader_partition,
                )
        surfaces = tuple(
            surfaces_by_name[name]
            for name in surface_order
        )
        definition = MeshDefinition(
            key=key,
            reference=mesh_reference,
            name=_field_value(mesh_instance, "Name") or partition,
            mesh_data_path=str(mesh_row["path"]),
            shader_set_reference=shader_set_reference,
            surfaces=surfaces,
            part_states=part_states,
        )
        if not surfaces:
            self._issues.append(
                LevelIssue(
                    code="missing_surface_shaders",
                    message="Mesh has no resolved surface shader set",
                    reference=mesh_reference,
                )
            )
        self._meshes[key] = definition
        return definition

    def _skip(self, code: str, reference: str | None, exc: Exception):
        """Note what a bad reference leaves out, and go on without it."""
        self._issues.append(
            LevelIssue(
                code=code,
                message=str(exc) or type(exc).__name__,
                reference=reference,
            )
        )

    def resolve_mesh(
        self,
        mesh_reference: str,
        shader_set_override: str | None = None,
    ) -> MeshDefinition:
        return self._mesh(mesh_reference, shader_set_override)

    @property
    def issues(self) -> tuple[LevelIssue, ...]:
        return tuple(self._issues)

    def _direct_placements(
        self,
        level_document: DbxDocument,
        progress: Callable[[float, str], None] | None = None,
    ) -> list[LevelPlacement]:
        level_data = level_document.primary_instance
        if level_data is None:
            raise CorruptDataError("Level DBX has no primary instance")
        placements = []
        object_references = _array_references(level_data, "Objects")
        total = max(1, len(object_references))
        for index, guid in enumerate(object_references):
            if progress and (
                index % 100 == 0 or index + 1 == len(object_references)
            ):
                progress(
                    0.75 * index / total,
                    (
                        f"Resolving direct object {index + 1:,}/"
                        f"{len(object_references):,}"
                    ),
                )
            instance = level_document.instance(guid)
            if (
                instance is None
                or instance.attribute("type") != "Entity.ReferenceObjectData"
            ):
                continue
            reference = _field_reference(instance, "ReferencedObject")
            try:
                transform = _transform(instance)
            except CorruptDataError as exc:
                self._skip("reference_unresolved", reference, exc)
                continue
            if transform is None or reference is None:
                self._issues.append(
                    LevelIssue(
                        code="incomplete_reference_object",
                        message="ReferenceObjectData lacks a transform or reference",
                        reference=guid,
                    )
                )
                continue
            try:
                blueprint = self._blueprint(reference)
            except _REFERENCE_ERRORS as exc:
                self._skip("reference_unresolved", reference, exc)
                continue
            if blueprint.mesh_reference is None:
                self._issues.append(
                    LevelIssue(
                        code="non_visual_reference",
                        message=(
                            f"{blueprint.entity_type} has no static mesh and was "
                            "not imported"
                        ),
                        reference=reference,
                    )
                )
                continue
            shader_override = (
                _field_reference(instance, "MeshShaderSet")
                or blueprint.shader_set_reference
            )
            try:
                mesh = self._mesh(
                    blueprint.mesh_reference,
                    shader_override,
                    blueprint.part_states,
                )
            except _REFERENCE_ERRORS as exc:
                self._skip("mesh_unresolved", blueprint.mesh_reference, exc)
                continue
            enumeration_text = _field_value(instance, "Enumeration")
            placements.append(
                LevelPlacement(
                    guid=instance.attribute("guid") or guid,
                    name=blueprint.name,
                    source="reference",
                    entity_type=blueprint.entity_type,
                    reference=reference,
                    mesh_key=mesh.key,
                    transform=transform,
                    enumeration=(
                        int(enumeration_text)
                        if enumeration_text is not None
                        else None
                    ),
                )
            )
        return placements

    def _grouped_mesh_part_states(self, mesh_reference: str) -> PartStates:
        """Find damage states for a grouped mesh, whose member has none.

        `<Object>_Mesh` belongs to the sibling blueprint `<Object>.dbx`. It is
        used only when exactly one of its entities references this mesh.
        """
        key = mesh_reference.casefold()
        cached = self._grouped_part_states.get(key)
        if cached is not None:
            return cached
        result = ()
        path = grouped_blueprint_path(split_reference(mesh_reference)[0])
        if path is not None and self.repository.catalog.find_asset(
            path,
            self.preferred_archives,
        ):
            result = mesh_part_states(
                self._document(path),
                lambda _, reference: reference.casefold() == key,
            )
        self._grouped_part_states[key] = result
        return result

    def _group_havok_document(
        self,
        level_document: DbxDocument,
        group: DbxElement,
    ) -> DbxDocument:
        physics = level_document.instance(
            _field_reference(group, "PhysicsData")
        )
        havok = level_document.instance(_field_reference(physics, "Asset"))
        name = _field_value(havok, "Name")
        if not name:
            raise CorruptDataError(
                f"{group.attribute('type')} has no external Havok asset name"
            )
        return self._document(name + ".dbx")

    def _group_placements(
        self,
        level_document: DbxDocument,
        group: DbxElement,
    ) -> list[LevelPlacement]:
        havok_document = self._group_havok_document(level_document, group)
        havok = havok_document.primary_instance
        if havok is None:
            raise CorruptDataError("Grouped Havok DBX has no primary instance")
        transform_values = _number_array(
            havok, "Transforms", float32_from_text
        )
        if len(transform_values) % 16:
            raise CorruptDataError(
                "Grouped Havok transform array is not 16-float aligned"
            )
        transforms = tuple(
            FrostbiteTransform(transform_values[index:index + 16])
            for index in range(0, len(transform_values), 16)
        )
        enums = tuple(int(value) for value in _number_array(havok, "Enums"))
        assets = _array_references(havok, "Assets")
        if not (len(transforms) == len(enums) == len(assets)):
            raise CorruptDataError(
                "Grouped Havok transforms, enums, and assets have different lengths"
            )

        placements = []
        cursor = 0
        for member_guid in _array_references(group, "MemberDatas"):
            member = level_document.instance(member_guid)
            if member is None:
                raise CorruptDataError(
                    f"Grouped member is missing: {member_guid}"
                )
            mesh_entity = level_document.instance(
                _field_reference(member, "MeshEntityType")
            )
            mesh_reference = _field_reference(mesh_entity, "Mesh")
            if mesh_reference is None:
                raise CorruptDataError(
                    f"Grouped member has no visual mesh: {member_guid}"
                )
            member_shader_set = _field_reference(mesh_entity, "MeshShaderSet")
            part_states = (
                self._grouped_mesh_part_states(mesh_reference)
                if mesh_entity.attribute("type")
                == "WorldRender.CompositeMeshEntityData"
                else ()
            )
            member_name = (
                _field_value(member, "Name")
                or PurePosixPath(split_reference(mesh_reference)[0]).name
            )
            spawn_array = _array(member, "SpawnDatas")
            spawns = (
                spawn_array.children_named("complex")
                if spawn_array is not None
                else ()
            )
            for spawn in spawns:
                if cursor >= len(transforms):
                    raise CorruptDataError(
                        "Grouped spawn count exceeds Havok transform count"
                    )
                enumeration_text = _field_value(spawn, "Enumeration")
                enumeration = (
                    int(enumeration_text)
                    if enumeration_text is not None
                    else None
                )
                if enumeration != enums[cursor]:
                    raise CorruptDataError(
                        "Grouped spawn enumeration does not match Havok order"
                    )
                shader_override = (
                    _field_reference(spawn, "MeshShaderSet")
                    or member_shader_set
                )
                try:
                    mesh = self._mesh(
                        mesh_reference,
                        shader_override,
                        part_states,
                    )
                except _REFERENCE_ERRORS as exc:
                    self._skip("mesh_unresolved", mesh_reference, exc)
                    cursor += 1
                    continue
                placements.append(
                    LevelPlacement(
                        guid=(
                            f"{group.attribute('guid') or 'group'}-"
                            f"{enumeration if enumeration is not None else cursor}"
                        ),
                        name=member_name,
                        source=group.attribute("type") or "group",
                        entity_type=(
                            mesh_entity.attribute("type")
                            if mesh_entity is not None
                            else "<unknown>"
                        ),
                        reference=assets[cursor],
                        mesh_key=mesh.key,
                        transform=transforms[cursor],
                        enumeration=enumeration,
                    )
                )
                cursor += 1
        if cursor != len(transforms):
            raise CorruptDataError(
                f"Grouped members consumed {cursor} of {len(transforms)} transforms"
            )
        return placements

    def _terrain_or_nothing(self, level_document: DbxDocument):
        try:
            return self._terrain(level_document)
        except _REFERENCE_ERRORS as exc:
            self._skip("terrain_unresolved", self.level_name, exc)
            return None, (), None, None, None

    def _terrain(
        self,
        level_document: DbxDocument,
    ) -> tuple[
        FrostbiteTransform | None,
        tuple[str, ...],
        str | None,
        str | None,
        str | None,
    ]:
        level_data = level_document.primary_instance
        terrain_entity = next(
            (
                level_document.instance(guid)
                for guid in _array_references(level_data, "Objects")
                if (
                    level_document.instance(guid) is not None
                    and level_document.instance(guid).attribute("type")
                    == "GameSharedResources.TerrainEntityData"
                )
            ),
            None,
        )
        if terrain_entity is None:
            self._issues.append(
                LevelIssue(
                    code="missing_terrain_entity",
                    message="Level has no TerrainEntityData",
                )
            )
            return None, (), None, None, None
        terrain_reference = _field_reference(terrain_entity, "TerrainAsset")
        if terrain_reference is None:
            raise CorruptDataError("TerrainEntityData has no TerrainAsset reference")
        terrain_partition, _ = split_reference(terrain_reference)
        terrain_document = self._document(terrain_partition + ".dbx")
        _, terrain_guid = split_reference(terrain_reference)
        terrain_data = (
            terrain_document.instance(terrain_guid)
            or terrain_document.primary_instance
        )
        decal_counts = tuple(
            (
                decal_type,
                sum(
                    instance.attribute("type") == decal_type
                    for instance in terrain_document.instances
                ),
            )
            for decal_type in TERRAIN_DECAL_TYPES
        )
        visual_terrain = self.repository.catalog.find_asset(
            terrain_partition + ".Visual.res",
            self.preferred_archives,
        )
        if (
            visual_terrain is not None
            and visual_terrain["platform"] != "pc"
        ):
            # Only the PC record layout is known.
            visual_terrain = None
        if visual_terrain is None and any(
            count for _, count in decal_counts
        ):
            summary = ", ".join(
                f"{decal_type.rsplit('.', 1)[-1]}={count}"
                for decal_type, count in decal_counts
                if count
            )
            self._issues.append(
                LevelIssue(
                    code="unsupported_terrain_visual_decals",
                    message=(
                        "Terrain visual decal records are not rendered "
                        f"({summary})"
                    ),
                    reference=terrain_partition,
                )
            )
        material_map_reference = _field_reference(
            terrain_data,
            "MaterialMap",
        )
        material_map = None
        if material_map_reference:
            material_map_partition, _ = split_reference(
                material_map_reference
            )
            material_map = self.repository.catalog.find_asset(
                material_map_partition + ".res",
                self.preferred_archives,
            )
            if material_map is None:
                self._issues.append(
                    LevelIssue(
                        code="missing_terrain_material_map",
                        message="Terrain material map resource was not found",
                        reference=material_map_reference,
                    )
                )
        heightfields = _unique_virtual_paths(
            str(row["path"])
            for row in self.repository.catalog.assets_with_prefix(
                terrain_partition + ".Heightfield-",
                "TerrainHeightfield",
            )
        )
        water = self.repository.catalog.find_asset(
            terrain_partition + ".Water.Mesh.res",
            self.preferred_archives,
        )
        if not heightfields:
            self._issues.append(
                LevelIssue(
                    code="missing_heightfields",
                    message="No indexed TerrainHeightfield resources were found",
                    reference=terrain_reference,
                )
            )
        return (
            _transform(terrain_entity),
            heightfields,
            str(material_map["path"]) if material_map is not None else None,
            str(water["path"]) if water is not None else None,
            str(visual_terrain["path"])
            if visual_terrain is not None
            else None,
        )

    def _weather_part(self, reference: str | None) -> DbxElement | None:
        # Some setups name static parts that no retail archive contains.
        if not reference:
            return None
        try:
            return self._external_instance(reference)[1]
        except ExtractionError:
            return None

    def _weather(self, level_document: DbxDocument) -> LevelWeather | None:
        # The entity is placed directly, or behind a blueprint reference.
        entity = next(
            (
                instance
                for instance in level_document.instances
                if instance.attribute("type") == WEATHER_ENTITY_TYPE
            ),
            None,
        )
        if entity is None:
            for blueprint in self._blueprints.values():
                if blueprint.entity_type == WEATHER_ENTITY_TYPE:
                    document, target = self._external_instance(
                        blueprint.reference
                    )
                    entity = (
                        document.instance(_field_reference(target, "Object"))
                        or target
                    )
                    break
        if entity is None:
            return None
        try:
            return read_weather(level_document, entity, self._weather_part)
        except CorruptDataError as exc:
            self._issues.append(
                LevelIssue(
                    code="weather_unsupported",
                    message=str(exc),
                    reference=_field_reference(entity, "WeatherSystem"),
                )
            )
            return None

    def resolve(
        self,
        progress: Callable[[float, str], None] | None = None,
    ) -> LevelScene:
        level_path = f"Levels/{self.level_name}.dbx"
        if progress:
            progress(0.0, f"Reading {level_path}")
        level_document = self._document(level_path)
        placements = self._direct_placements(level_document, progress)
        level_data = level_document.primary_instance
        groups = tuple(
            instance
            for guid in _array_references(level_data, "Objects")
            if (instance := level_document.instance(guid)) is not None
            and instance.attribute("type") in GROUP_TYPES
        )
        for index, instance in enumerate(groups):
            if progress:
                progress(
                    0.75 + 0.2 * index / max(1, len(groups)),
                    (
                        f"Resolving placement group {index + 1:,}/"
                        f"{len(groups):,}"
                    ),
                )
            try:
                placements.extend(
                    self._group_placements(level_document, instance)
                )
            except _REFERENCE_ERRORS as exc:
                self._skip(
                    "placement_group_unsupported",
                    instance.attribute("type"),
                    exc,
                )
        if progress:
            progress(0.95, "Resolving terrain and water")
        (
            terrain_transform,
            heightfields,
            terrain_material_map,
            water,
            visual_terrain,
        ) = self._terrain_or_nothing(level_document)
        source_kind = getattr(self.repository, "kind", "PC_ISO")
        shader = None
        weather = None
        if source_kind in PC_SOURCE_KINDS:
            try:
                weather = self._weather(level_document)
            except _REFERENCE_ERRORS as exc:
                self._skip("weather_unsupported", level_path, exc)
            shader_path = (
                f"Levels/{self.level_name}/shaders/Dx11_Single.res"
            )
            shader = self.repository.catalog.find_asset(
                shader_path,
                self.preferred_archives,
            )
            if shader is None:
                self._issues.append(
                    LevelIssue(
                        code="missing_shader_database",
                        message="DX11 shader database was not found",
                        reference=shader_path,
                    )
                )
        else:
            shader_path = f"Levels/{self.level_name}/Shaders/Single.res"
            shader = self.repository.catalog.find_asset(
                shader_path,
                self.preferred_archives,
            )
            if shader is None:
                self._issues.append(
                    LevelIssue(
                        code="missing_shader_database",
                        message="Xbox DX9 shader database was not found",
                        reference=shader_path,
                    )
                )
            else:
                self._issues.append(
                    LevelIssue(
                        code="unsupported_xbox_shader_bytecode",
                        message=(
                            "Xbox material keys and texture bindings are "
                            "decoded, but compiled shader arithmetic and "
                            "physical UV routing remain unsupported"
                        ),
                        reference=shader_path,
                    )
                )
        if progress:
            progress(1.0, "Level graph resolved")
        return LevelScene(
            name=self.level_name,
            placements=tuple(placements),
            meshes=tuple(self._meshes.values()),
            terrain_transform=terrain_transform,
            heightfield_paths=heightfields,
            terrain_material_map_path=terrain_material_map,
            water_mesh_path=water,
            shader_database_path=(
                str(shader["path"]) if shader is not None else None
            ),
            visual_terrain_path=visual_terrain,
            weather=weather,
            issues=tuple(self._issues),
        )
