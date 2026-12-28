# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import io
import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property, lru_cache, partial

from . import xenos
from .dxbc import (
    DxbcResourceBinding,
    alpha_sources,
    execute_shader,
    rdef_texture_bindings,
    shader_resources,
    texture_coordinate_routes,
)
from .errors import CorruptDataError
from .io import read_exact
from .shadergraph import texture_mappings


@dataclass(frozen=True)
class ShaderTextureBinding:
    index: int
    path: str
    parameters: tuple[str, ...] = ()
    dimension: int | None = None

    @property
    def slot(self) -> int:
        return self.index & 0xFF


@dataclass(frozen=True)
class ShaderConstant:
    """A value that the running game writes into a shader's ``constants``.

    ``element`` is the index in that array and ``count`` the number of used
    components. ``default`` is the value stored in the database.
    """

    name: str
    element: int
    count: int
    default: tuple[float, float, float, float]


@dataclass(frozen=True)
class ShaderSampler:
    """How a sampler register treats coordinates outside 0..1.

    ``address`` holds "WRAP", "MIRROR", "CLAMP", or "BORDER" for U and V.
    On Xbox 360, a texture and its sampler have the same register.
    """

    register: int
    address: tuple[str, str]


@dataclass(frozen=True)
class ShaderVertexField:
    code: int
    offset: int
    size: int
    semantic_index: int
    semantic_components: tuple[int, ...]
    stream: int = 0

    @property
    def is_uv(self) -> bool:
        """A half2 UV in the mesh's own vertex buffer."""
        return self.code == 6 and self.stream == 0


@dataclass(frozen=True)
class ShaderVertexLayout:
    reference: bytes
    stride: int
    layout_type: int
    fields: tuple[ShaderVertexField, ...]

    @property
    def stream_count(self) -> int:
        return len({field.stream for field in self.fields})

    @property
    def uv_offsets(self) -> tuple[int, ...]:
        return tuple(field.offset for field in self.fields if field.is_uv)

    def usage_offset(self, usage: int) -> int | None:
        """First byte of the mesh field with this usage code."""
        return next(
            (
                field.offset
                for field in self.fields
                if field.code >> 8 == usage and field.stream == 0
            ),
            None,
        )

    def uv_offset(
        self,
        semantic_index: int,
        component: int,
    ) -> int | None:
        for field in self.fields:
            if (
                field.is_uv
                and field.semantic_index == semantic_index
                and component in field.semantic_components
            ):
                return field.offset
        return None


@dataclass(frozen=True)
class ShaderTextureRoute:
    texture_index: int
    uv_offset: int
    source_semantic_index: int
    source_components: tuple[int, int]
    scale: tuple[float | None, float | None]
    offset: tuple[float | None, float | None]


@dataclass(frozen=True)
class ShaderRenderState:
    """Render-state word and alpha reference of one shader variant.

    PC and Battlefield 1943 use the same bits. Their meanings follow
    openbc2/bc2-exporter (GPL-3.0-or-later), which read them from the retail
    PC client.
    """

    flags: int
    alpha_reference: int

    @property
    def unknown_bits(self) -> int:
        return self.flags & ~0xFFFDF7 & 0xFFFFFFFF

    @property
    def transparent(self) -> bool:
        return bool(self.flags & 0x1)

    @property
    def decal(self) -> bool:
        return bool(self.flags & 0x2)

    @property
    def alpha_test(self) -> bool:
        return bool(self.flags & 0x10)

    @property
    def two_sided(self) -> bool:
        return bool(self.flags & 0x40)

    @property
    def alpha_cutoff(self) -> float | None:
        return self.alpha_reference / 255.0 if self.alpha_test else None

    @property
    def blend_mode(self) -> int:
        """Color blend mode 0..7: 0 opaque, 1 alpha, 2 additive."""
        for mode in range(1, 8):
            if self.flags & (0x400 << (mode - 1)):
                return mode
        return 0

    @property
    def surface_state(self) -> tuple[bool, bool, bool, bool, float | None]:
        return (
            self.transparent,
            self.decal,
            self.alpha_test,
            self.two_sided,
            self.alpha_cutoff,
        )


class ShaderRoutes:
    """Texture routes of one variant, traced when they are first read.

    A level database holds thousands of materials and a map uses a few
    hundred, so tracing all of them would mostly be wasted. ``trace`` returns
    the routes and an error message or None.
    """

    def __init__(
        self,
        trace: Callable[[], tuple[tuple[ShaderTextureRoute, ...], str | None]],
    ):
        self._trace = trace

    @cached_property
    def result(self) -> tuple[tuple[ShaderTextureRoute, ...], str | None]:
        return self._trace()


@dataclass(frozen=True)
class ShaderVariant:
    table_index: int
    vertex_shader_index: int
    pixel_shader_index: int
    parameter_group_index: int
    layout: ShaderVertexLayout | None
    routes: ShaderRoutes | None = field(default=None, repr=False)
    render_state: ShaderRenderState | None = None
    # (texture register, component) pairs that decide coverage.
    alpha_sources: tuple[tuple[int, int], ...] = ()
    coverage_error: str | None = None

    @property
    def texture_routes(self) -> tuple[ShaderTextureRoute, ...]:
        return self.routes.result[0] if self.routes is not None else ()

    @property
    def route_error(self) -> str | None:
        error = self.routes.result[1] if self.routes is not None else None
        return error or self.coverage_error


@dataclass(frozen=True)
class ShaderProgram:
    """Programs of one variant and the values bound to its registers."""

    vertex: bytes
    pixel: bytes
    textures: tuple[ShaderTextureBinding, ...]
    layout: ShaderVertexLayout | None
    vertex_constants: tuple[ShaderConstant, ...] = ()
    pixel_constants: tuple[ShaderConstant, ...] = ()
    samplers: tuple[ShaderSampler, ...] = ()


@dataclass(frozen=True)
class ShaderMaterial:
    key: str
    textures: tuple[ShaderTextureBinding, ...]
    variants: tuple[ShaderVariant, ...] = ()
    # (texture path, component) pairs that decide coverage in any variant.
    # Paths, because variants bind one texture to different registers.
    alpha_sources: tuple[tuple[str, int], ...] = ()
    # See ``shadergraph``.
    programs: tuple[ShaderProgram, ...] = field(default=(), repr=False)

    def render_state(
        self,
        preferred: ShaderVariant | None = None,
    ) -> ShaderRenderState | None:
        """State shared by all variants, else that of ``preferred``.

        None means the state is absent, disputed, or has unknown bits.
        """
        states = [variant.render_state for variant in self.variants]
        if (
            not states
            or None in states
            or any(state.unknown_bits for state in states)
        ):
            return None
        if len({state.surface_state for state in states}) == 1:
            return states[0]
        return preferred.render_state if preferred is not None else None

    def compatible_variants(
        self,
        vertex_stride: int,
    ) -> tuple[ShaderVariant, ...]:
        return tuple(
            variant
            for variant in self.variants
            if (
                variant.layout is not None
                and variant.layout.stride == vertex_stride
            )
        )


class ShaderDatabase:
    def __init__(
        self,
        materials: tuple[ShaderMaterial, ...],
        trailing_bytes: int,
        layouts: tuple[ShaderVertexLayout, ...] = (),
        material_keys: tuple[str, ...] | None = None,
    ):
        self.materials = materials
        self.trailing_bytes = trailing_bytes
        self.layouts = layouts
        self.material_keys = (
            material_keys
            if material_keys is not None
            else tuple(material.key for material in materials)
        )
        self._materials_by_key = {
            material.key.casefold(): material for material in materials
        }

    def material(self, key: str) -> ShaderMaterial | None:
        return self._materials_by_key.get(key.casefold())

    def materials_for_shader_partition(
        self,
        shader_partition: str,
    ) -> tuple[ShaderMaterial, ...]:
        normalized = shader_partition.replace("\\", "/").strip("/").casefold()
        if not normalized:
            return ()
        suffix = "/" + normalized
        return tuple(
            material
            for material in self.materials
            if (
                material.key.replace("\\", "/").strip("/").casefold()
                == normalized
                or material.key.replace("\\", "/").casefold().endswith(suffix)
            )
        )


@dataclass(frozen=True)
class _ParameterGroup:
    textures: tuple[ShaderTextureBinding, ...]
    constants: tuple[ShaderConstant, ...]
    samplers: tuple[ShaderSampler, ...]


@dataclass(frozen=True)
class _ShaderProgram:
    data: bytes


@dataclass(frozen=True)
class _Block4Item:
    reference: bytes
    vertex_shader_index: int
    pixel_shader_index: int
    vertex_parameter_group_index: int
    parameter_group_index: int
    render_state: ShaderRenderState


@dataclass(frozen=True)
class _Block5Child:
    shader_reference: bytes
    system_reference: bytes
    layout_reference: bytes


@dataclass(frozen=True)
class _XboxShaderRecord:
    code: bytes
    parameter_group_index: int
    binding_table_index: int
    register_table_index: int


@dataclass(frozen=True)
class _XboxProgram:
    reference: bytes
    vertex_shader_index: int
    pixel_shader_index: int
    vertex_parameter_group_index: int
    parameter_group_index: int
    render_state: ShaderRenderState


@dataclass(frozen=True)
class _XboxProgramKey:
    entry_reference: bytes
    fragment_reference: bytes
    layout_reference: bytes


# Element format -> (byte width, component count). Together with the usage
# byte, a format forms the little-endian field code, e.g. 6 for a half2 UV.
_VERTEX_FORMATS = {
    1: (4, 1),
    2: (8, 2),
    3: (12, 3),
    4: (16, 4),
    5: (2, 1),
    6: (4, 2),
    7: (6, 3),
    8: (8, 4),
    12: (4, 4),
    15: (4, 2),
    19: (4, 2),
    21: (8, 4),
}
# Xbox 360 only: packed 11/11/10-bit and 10/10/10-bit vectors, four bytes, and
# an instance index.
_XBOX_VERTEX_FORMATS = {
    **_VERTEX_FORMATS,
    13: (4, 4),
    32: (4, 1),
    39: (4, 3),
    43: (4, 3),
}
_UNUSED_STREAM = 0xFF
# Values of ``D3D11_TEXTURE_ADDRESS_MODE`` and of the Xbox 360 GPU.
_PC_ADDRESS_MODES = {1: "WRAP", 2: "MIRROR", 3: "CLAMP", 4: "BORDER"}
_XBOX_ADDRESS_MODES = {0: "WRAP", 1: "MIRROR", 2: "CLAMP"}


def _i32(stream: io.BytesIO, context: str) -> int:
    return struct.unpack("<i", read_exact(stream, 4, context))[0]


def _i16(stream: io.BytesIO, context: str) -> int:
    return struct.unpack("<h", read_exact(stream, 2, context))[0]


def _count(
    stream: io.BytesIO,
    context: str,
    maximum: int = 1_000_000,
) -> int:
    value = _i32(stream, context)
    if value < 0 or value > maximum:
        raise CorruptDataError(f"Unsafe {context}: {value:,}")
    return value


def _skip(stream: io.BytesIO, size: int, context: str):
    if size < 0:
        raise CorruptDataError(f"Negative {context} size: {size:,}")
    read_exact(stream, size, context)


def _cstring(
    stream: io.BytesIO,
    context: str,
    maximum: int = 16_384,
) -> str:
    start = stream.tell()
    data = stream.getvalue()
    end = data.find(b"\0", start, min(len(data), start + maximum))
    if end >= 0:
        stream.seek(end + 1)
        return data[start:end].decode("utf-8", "replace")
    raise CorruptDataError(f"{context} exceeds {maximum:,} bytes")


def _vertex_layout(raw: bytes, *, xbox: bool = False) -> ShaderVertexLayout:
    """Decode one 89-byte geometry record.

    ``+0x10`` holds 16 elements of format, usage, byte offset, and stream.
    ``+0x50`` is the element count, ``+0x51`` four stream ids, and ``+0x55``
    four strides. Stream 0 is the mesh's own vertex buffer. Most records with
    a second stream use it for the rows of a per-instance transform. Xbox 360
    records are the same, down to the byte order, but have other formats and
    never pack two UVs into one shader input.
    """
    formats = _XBOX_VERTEX_FORMATS if xbox else _VERTEX_FORMATS
    joined = ([263, 1797],) if xbox else ([263, 1797], [6, 6])
    count = raw[80]
    stream_ids = raw[81:85]
    strides = raw[85:89]
    if not 1 <= count <= 16:
        raise CorruptDataError(
            f"Shader vertex layout has an invalid field count: {count}"
        )
    elements = [tuple(raw[16 + i * 4 : 20 + i * 4]) for i in range(count)]
    fields = []
    semantic_index = 0
    index = 0
    while index < count:
        # The linker packs half3 position + half1 sign, and two adjacent half2
        # UVs, into one shader input.
        codes = [
            element[0] | element[1] << 8 for element in elements[index:index + 2]
        ]
        packed = 2 if codes in joined else 1
        first_component = 0
        for (kind, _, offset, stream), code in zip(
            elements[index:index + packed], codes
        ):
            if kind not in formats:
                raise CorruptDataError(
                    f"Unsupported shader vertex field code: {code}"
                )
            size, components = formats[kind]
            if stream > 3 or stream_ids[stream] == _UNUSED_STREAM:
                raise CorruptDataError(
                    f"Shader vertex field uses undeclared stream {stream}"
                )
            if offset + size > strides[stream]:
                raise CorruptDataError(
                    f"Shader vertex field ends at byte {offset + size}, "
                    f"exceeding the declared stride of {strides[stream]}"
                )
            fields.append(
                ShaderVertexField(
                    code=code,
                    offset=offset,
                    size=size,
                    semantic_index=semantic_index,
                    semantic_components=tuple(
                        range(first_component, first_component + components)
                    ),
                    stream=stream,
                )
            )
            first_component += components
        semantic_index += 1
        index += packed
    return ShaderVertexLayout(
        reference=raw[:16],
        stride=strides[0],
        layout_type=struct.unpack_from("<I", raw, 81)[0],
        fields=tuple(fields),
    )


def _parameter_group(
    stream: io.BytesIO,
    byte_order: str,
    label: str,
) -> _ParameterGroup:
    """Read one parameter group, which both platforms store alike.

    The six bytes at ``+0x18`` are the group's register count, its first
    register, zero, and the numbers of textures (140 bytes each), named
    constants (56 bytes), and system textures (40 bytes). A named constant
    holds a 32-byte name, a hash, its register at ``+0x24``, its component
    count at ``+0x25``, and four default floats from ``+0x28``.

    The number of samplers is at ``+0x1E`` and their records end the group. On
    PC, each is a register and a ``D3D11_SAMPLER_DESC``, 60 bytes in all. On
    Xbox 360, each is eight bytes: the register, three filter bytes, and the
    address modes of U, V, and W.
    """
    start = stream.tell()
    size = struct.unpack(
        byte_order + "I", read_exact(stream, 4, f"{label} size")
    )[0]
    if size < 32:
        raise CorruptDataError(f"{label} is too short: {size}")
    end = start + size
    if end > len(stream.getbuffer()):
        raise CorruptDataError(f"{label} exceeds the database")
    _skip(stream, 20, f"{label} header")
    counts = read_exact(stream, 6, f"{label} counts")
    first_register = counts[1]
    texture_count, constant_count, system_texture_count = counts[3:6]
    sampler_count = read_exact(stream, 2, f"{label} sampler count")[0]
    textures = []
    for _ in range(texture_count):
        # Little-endian on Xbox 360 too.
        index = _i32(stream, f"{label} texture index")
        name = _fixed_text(
            read_exact(stream, 136, f"{label} texture name")
        )
        if name:
            textures.append(ShaderTextureBinding(index=index, path=name))
    constants = []
    for _ in range(constant_count):
        raw = read_exact(stream, 56, f"{label} constant")
        constants.append(
            ShaderConstant(
                name=_fixed_text(raw[:32]),
                element=raw[36] - first_register,
                count=raw[37],
                default=struct.unpack_from(byte_order + "4f", raw, 40),
            )
        )
    _skip(stream, system_texture_count * 40, f"{label} system textures")
    samplers = []
    for _ in range(sampler_count):
        if byte_order == "<":
            raw = read_exact(stream, 60, f"{label} sampler")
            modes = _PC_ADDRESS_MODES
            register, _, u, v = struct.unpack_from("<4I", raw)
        else:
            raw = read_exact(stream, 8, f"{label} sampler")
            modes = _XBOX_ADDRESS_MODES
            register, u, v = raw[0], raw[4], raw[5]
        if u not in modes or v not in modes:
            raise CorruptDataError(
                f"{label} has an unsupported texture address mode: {u}, {v}"
            )
        samplers.append(ShaderSampler(register, (modes[u], modes[v])))
    if stream.tell() > end:
        raise CorruptDataError(f"{label} exceeds its size")
    _skip(stream, end - stream.tell(), f"{label} metadata")
    return _ParameterGroup(
        tuple(textures), tuple(constants), tuple(samplers)
    )


def _fixed_text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def _param_groups(stream: io.BytesIO) -> list[_ParameterGroup]:
    return [
        _parameter_group(stream, "<", f"Shader parameter group {index}")
        for index in range(_count(stream, "shader parameter-group count"))
    ]


def _skip_block2_group(stream: io.BytesIO):
    for _ in range(_count(stream, "shader block-2 group count")):
        item_count = _i16(stream, "shader block-2 item count")
        if item_count < 0:
            raise CorruptDataError(
                f"Negative shader block-2 item count: {item_count}"
            )
        _skip(stream, 2 + item_count * 4, "shader block-2 item")


def _skip_block2(stream: io.BytesIO):
    _skip_block2_group(stream)
    _skip_block2_group(stream)


def _rdef_texture_parameters(
    data: bytes,
) -> dict[int, tuple[str, ...]]:
    names: dict[int, list[str]] = {}
    for binding in rdef_texture_bindings(data):
        if (
            binding.name
            and binding.name not in names.setdefault(binding.index, [])
        ):
            names[binding.index].append(binding.name)
    return {index: tuple(values) for index, values in names.items()}


def _shader(
    stream: io.BytesIO,
    metadata_size: int,
) -> _ShaderProgram:
    _skip(stream, 4 + metadata_size + 4, "shader record header")
    start = stream.tell()
    header = read_exact(stream, 4 + 16 + 4 + 4, "DXBC shader header")
    total_size = struct.unpack_from("<I", header, 24)[0]
    chunk_count = _count(stream, "DXBC shader chunk count", maximum=1_000)
    _skip(stream, chunk_count * 4, "DXBC shader chunk offsets")
    for _ in range(chunk_count):
        read_exact(stream, 4, "DXBC shader chunk name")
        chunk_size = _count(
            stream, "DXBC shader chunk size", maximum=1 << 30
        )
        _skip(stream, chunk_size, "DXBC shader chunk")
    if total_size < 32 or stream.tell() != start + total_size:
        raise CorruptDataError("DXBC shader record size does not match its data")
    data = stream.getvalue()[start : start + total_size]
    return _ShaderProgram(data=data)


def _skip_shader_declaration(stream: io.BytesIO):
    _skip(stream, 12 + 4, "shader declaration metadata")
    _skip(stream, 4 + 16 + 4 + 4 + 4 + 4, "shader declaration header")
    _skip(stream, 4, "shader declaration chunk name")
    chunk_size = _count(
        stream, "shader declaration chunk size", maximum=1 << 30
    )
    _skip(stream, chunk_size, "shader declaration chunk")
    property_count = _count(
        stream, "shader declaration property count", maximum=100_000
    )
    _skip(
        stream,
        property_count * 28,
        "shader declaration property values",
    )
    _count(
        stream,
        "shader declaration property-name count",
        maximum=100_000,
    )
    for _ in range(property_count):
        _cstring(stream, "shader declaration property name")


def _shader_groups(
    stream: io.BytesIO,
) -> tuple[
    list[_ShaderProgram],
    list[_ShaderProgram],
]:
    vertex_shaders = []
    group1_count = _count(stream, "vertex shader count", maximum=100_000)
    for _ in range(group1_count):
        vertex_shaders.append(_shader(stream, 12))
        _skip_shader_declaration(stream)
    pixel_shaders = []
    group2_count = _count(stream, "pixel shader count", maximum=100_000)
    if group2_count:
        pixel_shaders.append(_shader(stream, 12))
        for _ in range(group2_count - 1):
            pixel_shaders.append(_shader(stream, 24))
    return vertex_shaders, pixel_shaders


def _block4(stream: io.BytesIO) -> list[_Block4Item]:
    _skip(stream, 12, "shader block-4 header")
    items = []
    for _ in range(_count(stream, "shader block-4 item count")):
        reference = read_exact(stream, 16, "shader block-4 reference")
        values = struct.unpack(
            "<2I6i", read_exact(stream, 32, "shader block-4 item")
        )
        items.append(
            _Block4Item(
                reference=reference,
                vertex_shader_index=values[4],
                pixel_shader_index=values[5],
                vertex_parameter_group_index=values[6],
                parameter_group_index=values[7],
                render_state=ShaderRenderState(
                    flags=values[0],
                    alpha_reference=values[1],
                ),
            )
        )
    return items


def _block5(
    stream: io.BytesIO,
) -> tuple[list[_Block5Child], dict[bytes, ShaderVertexLayout]]:
    children = []
    for _ in range(_count(stream, "shader block-5 group-1 count")):
        references = read_exact(
            stream,
            48,
            "shader block-5 group-1 references",
        )
        _skip(stream, 10, "shader block-5 group-1 metadata")
        field_count = _count(
            stream, "shader block-5 field count", maximum=1_000_000
        )
        _skip(
            stream,
            field_count * 4 + 2,
            "shader block-5 group-1 fields",
        )
        children.append(
            _Block5Child(
                shader_reference=references[:16],
                system_reference=references[16:32],
                layout_reference=references[32:48],
            )
        )
    group2_count = _count(stream, "shader block-5 group-2 count")
    layouts = {}
    for _ in range(group2_count):
        raw = read_exact(stream, 89, "shader block-5 group-2 item")
        reference = raw[:16]
        if reference in layouts:
            raise CorruptDataError("Shader vertex-layout reference is duplicated")
        layouts[reference] = _vertex_layout(raw)
    return children, layouts


def _block6(stream: io.BytesIO) -> list[tuple[str, bytes]]:
    items = []
    for group_index in range(3):
        count = _count(stream, f"shader block-6 group-{group_index + 1} count")
        for _ in range(count):
            name = _cstring(stream, "shader material key")
            reference = read_exact(stream, 16, "shader block-6 reference")
            items.append((name, reference))
    return items


def _block7(stream: io.BytesIO) -> dict[bytes, tuple[int, ...]]:
    items = {}
    for _ in range(_count(stream, "shader block-7 item count")):
        reference = read_exact(stream, 16, "shader block-7 reference")
        index_count = _count(
            stream, "shader block-7 index count", maximum=1_000_000
        )
        indices = tuple(
            _i16(stream, "shader block-7 index") for _ in range(index_count)
        )
        if any(index < 0 for index in indices):
            raise CorruptDataError("Shader block-7 contains a negative index")
        if reference in items:
            raise CorruptDataError("Shader block-7 reference is duplicated")
        items[reference] = indices
    return items


def _parse_pc_shader_database(
    data: bytes,
    *,
    material_keys: Iterable[str] | None = None,
    shader_partitions: Iterable[str] = (),
) -> ShaderDatabase:
    if len(data) < 32:
        raise CorruptDataError("Shader database is too short")
    stream = io.BytesIO(data)
    _skip(stream, 5, "shader database header")
    parameter_groups = _param_groups(stream)
    _skip_block2(stream)
    vertex_shaders, pixel_shaders = _shader_groups(stream)
    block4 = _block4(stream)
    block5_children, layouts = _block5(stream)
    block6 = _block6(stream)
    block7 = _block7(stream)
    selected_keys = (
        None
        if material_keys is None
        else {
            key.replace("\\", "/").strip("/").casefold()
            for key in material_keys
        }
    )
    selected_partitions = tuple(
        dict.fromkeys(
            partition.replace("\\", "/").strip("/").casefold()
            for partition in shader_partitions
            if partition.strip("/\\")
        )
    )

    def selected(key: str) -> bool:
        if selected_keys is None:
            return True
        normalized = key.replace("\\", "/").strip("/").casefold()
        return normalized in selected_keys or any(
            normalized == partition
            or normalized.endswith("/" + partition)
            for partition in selected_partitions
        )

    def vertex_constants_of(block4_index: int) -> tuple[ShaderConstant, ...]:
        index = block4[block4_index].vertex_parameter_group_index
        if not 0 <= index < len(parameter_groups):
            return ()
        return parameter_groups[index].constants

    def variant_layout(block4_index: int) -> ShaderVertexLayout | None:
        if not 0 <= block4_index < len(block5_children):
            return None
        return layouts.get(block5_children[block4_index].layout_reference)

    variant_cache: dict[
        tuple[int, bool],
        tuple[
            ShaderVariant,
            dict[int, tuple[DxbcResourceBinding, ...]],
        ],
    ] = {}

    # Many variants share their programs. The caches live as long as the
    # database, because routes are traced later.
    execute = lru_cache(maxsize=None)(execute_shader)
    trace_alpha = lru_cache(maxsize=None)(alpha_sources)

    def trace_routes_of(vertex: bytes, pixel: bytes, layout):
        try:
            return (
                tuple(
                    ShaderTextureRoute(
                        texture_index=route.texture_index,
                        uv_offset=route.uv_offset,
                        source_semantic_index=route.source_semantic_index,
                        source_components=route.source_components,
                        scale=route.scale,
                        offset=route.offset,
                    )
                    for route in texture_coordinate_routes(
                        vertex, pixel, layout.uv_offset, execute
                    )
                ),
                None,
            )
        except CorruptDataError as exc:
            return (), str(exc)

    def resolve_variant(block4_index: int, trace_routes: bool):
        cached = variant_cache.get((block4_index, trace_routes))
        if cached is not None:
            return cached
        if block4_index >= len(block4):
            raise CorruptDataError(
                f"Shader block-4 index is out of range: {block4_index}"
            )
        item = block4[block4_index]
        parameter_group_index = item.parameter_group_index
        if not 0 <= parameter_group_index < len(parameter_groups):
            raise CorruptDataError(
                "Shader parameter-group index is out of range: "
                f"{parameter_group_index}"
            )
        vertex_shader = None
        if item.vertex_shader_index >= 0 and vertex_shaders:
            if item.vertex_shader_index >= len(vertex_shaders):
                raise CorruptDataError(
                    "Vertex shader index is out of range: "
                    f"{item.vertex_shader_index}"
                )
            vertex_shader = vertex_shaders[item.vertex_shader_index]
        pixel_shader = None
        if item.pixel_shader_index >= 0 and pixel_shaders:
            if item.pixel_shader_index >= len(pixel_shaders):
                raise CorruptDataError(
                    "Pixel shader index is out of range: "
                    f"{item.pixel_shader_index}"
                )
            pixel_shader = pixel_shaders[item.pixel_shader_index]
        resources: dict[int, list[DxbcResourceBinding]] = {}
        if pixel_shader is not None:
            for resource in shader_resources(pixel_shader.data):
                resources.setdefault(resource.index, []).append(resource)
        layout = variant_layout(block4_index)
        routes = None
        coverage_error = None
        if (
            vertex_shader is not None
            and pixel_shader is not None
            and layout is not None
            and trace_routes
        ):
            routes = ShaderRoutes(
                partial(
                    trace_routes_of,
                    vertex_shader.data,
                    pixel_shader.data,
                    layout,
                )
            )
        state = item.render_state
        coverage = ()
        if pixel_shader is not None and (
            state.alpha_test or state.transparent or state.decal
        ):
            try:
                coverage = trace_alpha(pixel_shader.data)
            except CorruptDataError as exc:
                coverage_error = str(exc)
        resolved = (
            ShaderVariant(
                table_index=block4_index,
                vertex_shader_index=item.vertex_shader_index,
                pixel_shader_index=item.pixel_shader_index,
                parameter_group_index=parameter_group_index,
                layout=layout,
                routes=routes,
                render_state=state,
                alpha_sources=coverage,
                coverage_error=coverage_error,
            ),
            {
                index: tuple(values)
                for index, values in resources.items()
            },
        )
        variant_cache[block4_index, trace_routes] = resolved
        return resolved

    materials = []
    all_material_keys = []
    seen_keys = set()
    for key, reference in block6:
        normalized_key = key.casefold()
        if normalized_key in seen_keys:
            raise CorruptDataError(f"Duplicate shader material key: {key}")
        seen_keys.add(normalized_key)
        all_material_keys.append(key)
        if not selected(key):
            continue
        textures = []
        texture_parameters: dict[
            tuple[int, str], list[str]
        ] = {}
        texture_dimensions: dict[tuple[int, str], set[int]] = {}
        variants = []
        programs = []
        block4_indices = block7.get(reference, ())
        # Instanced variants route textures exactly like the plain variants of
        # the same stride, so tracing them again would only cost time.
        plain_strides = {
            layout.stride
            for index in block4_indices
            if (layout := variant_layout(index)) is not None
            and layout.stream_count == 1
        }
        for block4_index in block4_indices:
            layout = variant_layout(block4_index)
            variant, shader_resources_by_index = resolve_variant(
                block4_index,
                layout is not None
                and (
                    layout.stream_count == 1
                    or layout.stride not in plain_strides
                ),
            )
            variants.append(variant)
            group = parameter_groups[variant.parameter_group_index]
            if (
                vertex_shaders
                and pixel_shaders
                and variant.vertex_shader_index >= 0
                and variant.pixel_shader_index >= 0
            ):
                programs.append(
                    ShaderProgram(
                        vertex=vertex_shaders[
                            variant.vertex_shader_index
                        ].data,
                        pixel=pixel_shaders[variant.pixel_shader_index].data,
                        textures=group.textures,
                        layout=layout,
                        vertex_constants=vertex_constants_of(block4_index),
                        pixel_constants=group.constants,
                        samplers=group.samplers,
                    )
                )
            for texture in group.textures:
                identity = (texture.index, texture.path.casefold())
                if identity not in texture_parameters:
                    textures.append(texture)
                    texture_parameters[identity] = []
                parameters = texture_parameters[identity]
                dimensions = texture_dimensions.setdefault(identity, set())
                for resource in shader_resources_by_index.get(
                    texture.slot,
                    (),
                ):
                    if resource.name and resource.name not in parameters:
                        parameters.append(resource.name)
                    dimensions.add(resource.dimension)
        materials.append(
            ShaderMaterial(
                key=key,
                textures=tuple(
                    ShaderTextureBinding(
                        index=texture.index,
                        path=texture.path,
                        parameters=tuple(
                            texture_parameters[
                                (texture.index, texture.path.casefold())
                            ]
                        ),
                        dimension=(
                            next(
                                iter(
                                    texture_dimensions[
                                        (
                                            texture.index,
                                            texture.path.casefold(),
                                        )
                                    ]
                                )
                            )
                            if len(
                                texture_dimensions[
                                    (
                                        texture.index,
                                        texture.path.casefold(),
                                    )
                                ]
                            )
                            == 1
                            else None
                        ),
                    )
                    for texture in textures
                ),
                variants=tuple(variants),
                alpha_sources=_covering_textures(variants, parameter_groups),
                programs=tuple(programs),
            )
        )

    return ShaderDatabase(
        materials=tuple(materials),
        trailing_bytes=len(data) - stream.tell(),
        layouts=tuple(layouts.values()),
        material_keys=tuple(all_material_keys),
    )


def _covering_textures(
    variants: Iterable[ShaderVariant],
    parameter_groups: list[_ParameterGroup],
) -> tuple[tuple[str, int], ...]:
    """Name the textures behind the coverage of a material's variants."""
    coverage = {}
    for variant in variants:
        if not variant.alpha_sources:
            continue
        for texture in parameter_groups[
            variant.parameter_group_index
        ].textures:
            for slot, component in variant.alpha_sources:
                if slot == texture.slot:
                    coverage.setdefault(
                        (texture.path.casefold(), component), texture.path
                    )
    return tuple(
        (path, component)
        for (_, component), path in sorted(coverage.items())
    )


def _be_u16(stream: io.BytesIO, context: str) -> int:
    return struct.unpack(">H", read_exact(stream, 2, context))[0]


def _be_u32(stream: io.BytesIO, context: str) -> int:
    return struct.unpack(">I", read_exact(stream, 4, context))[0]


def _be_count(
    stream: io.BytesIO,
    context: str,
    maximum: int = 1_000_000,
) -> int:
    value = _be_u32(stream, context)
    if value > maximum:
        raise CorruptDataError(f"Unsafe {context}: {value:,}")
    return value


def _xbox_parameter_groups(stream: io.BytesIO) -> list[_ParameterGroup]:
    return [
        _parameter_group(stream, ">", f"Xbox shader parameter group {index}")
        for index in range(
            _be_count(stream, "Xbox shader parameter-group count")
        )
    ]


def _skip_xbox_binding_tables(stream: io.BytesIO) -> int:
    count = _be_count(stream, "Xbox shader binding-table count")
    for _ in range(count):
        item_count = _be_u16(
            stream,
            "Xbox shader binding-table item count",
        )
        _skip(
            stream,
            item_count * 4 + 2,
            "Xbox shader binding table",
        )
    return count


def _skip_xbox_register_tables(stream: io.BytesIO) -> int:
    count = _be_count(stream, "Xbox shader register-table count")
    for _ in range(count):
        item_count = _be_count(
            stream,
            "Xbox shader register-table item count",
        )
        _skip(
            stream,
            item_count * 4,
            "Xbox shader register table",
        )
    return count


def _xbox_shader_records(
    stream: io.BytesIO,
    *,
    vertex: bool,
) -> list[_XboxShaderRecord]:
    label = "vertex" if vertex else "pixel"
    records = []
    count = _be_count(
        stream,
        f"Xbox {label} shader count",
        maximum=100_000,
    )
    for _ in range(count):
        read_exact(stream, 16, f"Xbox {label} shader reference")
        code_size = _be_count(
            stream,
            f"Xbox {label} shader code size",
            maximum=1 << 30,
        )
        code = read_exact(stream, code_size, f"Xbox {label} shader code")
        records.append(
            _XboxShaderRecord(
                code=code,
                parameter_group_index=_be_u32(
                    stream,
                    f"Xbox {label} shader parameter-group index",
                ),
                binding_table_index=_be_u32(
                    stream,
                    f"Xbox {label} shader binding-table index",
                ),
                register_table_index=_be_u32(
                    stream,
                    f"Xbox {label} shader register-table index",
                ),
            )
        )
        if vertex:
            element_count = _be_count(
                stream,
                "Xbox vertex declaration element count",
                maximum=1_000,
            )
            _skip(
                stream,
                element_count * 12 + 16,
                "Xbox vertex declaration",
            )
    return records


def _xbox_programs(stream: io.BytesIO) -> list[_XboxProgram]:
    programs = []
    for _ in range(
        _be_count(stream, "Xbox shader program count", maximum=100_000)
    ):
        raw = read_exact(stream, 48, "Xbox shader program")
        values = struct.unpack_from(">8I", raw, 16)
        programs.append(
            _XboxProgram(
                reference=raw[:16],
                vertex_shader_index=values[4],
                pixel_shader_index=values[5],
                vertex_parameter_group_index=values[6],
                parameter_group_index=values[7],
                render_state=ShaderRenderState(
                    flags=values[0],
                    alpha_reference=values[1],
                ),
            )
        )
    return programs


def _xbox_program_keys(
    stream: io.BytesIO,
    expected_count: int,
) -> list[_XboxProgramKey]:
    count = _be_count(
        stream,
        "Xbox shader program-key count",
        maximum=100_000,
    )
    if count != expected_count:
        raise CorruptDataError(
            f"Xbox shader database has {expected_count:,} programs but "
            f"{count:,} program keys"
        )
    keys = []
    for _ in range(count):
        raw = read_exact(stream, 92, "Xbox shader program key")
        keys.append(
            _XboxProgramKey(
                entry_reference=raw[:16],
                fragment_reference=raw[16:32],
                layout_reference=raw[32:48],
            )
        )
    return keys


def _xbox_vertex_layouts(
    stream: io.BytesIO,
) -> dict[bytes, ShaderVertexLayout]:
    layouts = {}
    count = _be_count(
        stream,
        "Xbox shader vertex-layout count",
        maximum=100_000,
    )
    for _ in range(count):
        raw = read_exact(stream, 89, "Xbox shader vertex layout")
        reference = raw[:16]
        if reference in layouts:
            raise CorruptDataError(
                "Xbox shader vertex-layout reference is duplicated"
            )
        layouts[reference] = _vertex_layout(raw, xbox=True)
    return layouts


def _xbox_named_references(
    stream: io.BytesIO,
    context: str,
) -> list[tuple[str, bytes]]:
    values = []
    names = set()
    count = _be_count(
        stream,
        f"Xbox shader {context} count",
        maximum=200_000,
    )
    for _ in range(count):
        name = _cstring(stream, f"Xbox shader {context} name")
        normalized = name.casefold()
        if normalized in names:
            raise CorruptDataError(
                f"Duplicate Xbox shader {context} name: {name}"
            )
        names.add(normalized)
        values.append(
            (
                name,
                read_exact(
                    stream,
                    16,
                    f"Xbox shader {context} reference",
                ),
            )
        )
    return values


def _xbox_entry_groups(
    stream: io.BytesIO,
) -> dict[bytes, tuple[int, ...]]:
    groups = {}
    count = _be_count(
        stream,
        "Xbox shader entry-group count",
        maximum=200_000,
    )
    for _ in range(count):
        reference = read_exact(
            stream,
            16,
            "Xbox shader entry-group reference",
        )
        if reference in groups:
            raise CorruptDataError(
                "Xbox shader entry-group reference is duplicated"
            )
        index_count = _be_count(
            stream,
            "Xbox shader entry-group index count",
            maximum=100_000,
        )
        groups[reference] = tuple(
            _be_u16(stream, "Xbox shader entry-group index")
            for _ in range(index_count)
        )
    return groups


def _validate_xbox_shader_graph(
    parameter_group_count: int,
    binding_table_count: int,
    register_table_count: int,
    vertex_shaders: list[_XboxShaderRecord],
    pixel_shaders: list[_XboxShaderRecord],
    programs: list[_XboxProgram],
    keys: list[_XboxProgramKey],
    layout_references: set[bytes],
    entries: list[tuple[str, bytes]],
    fragments: list[tuple[str, bytes]],
    parts: list[tuple[str, bytes]],
    groups: dict[bytes, tuple[int, ...]],
):
    for shader in (*vertex_shaders, *pixel_shaders):
        if shader.parameter_group_index >= parameter_group_count:
            raise CorruptDataError(
                "Xbox shader parameter-group index is out of range: "
                f"{shader.parameter_group_index}"
            )
        if shader.binding_table_index >= binding_table_count:
            raise CorruptDataError(
                "Xbox shader binding-table index is out of range: "
                f"{shader.binding_table_index}"
            )
        if shader.register_table_index >= register_table_count:
            raise CorruptDataError(
                "Xbox shader register-table index is out of range: "
                f"{shader.register_table_index}"
            )
    program_references = set()
    for program in programs:
        if program.reference in program_references:
            raise CorruptDataError(
                "Xbox shader program reference is duplicated"
            )
        program_references.add(program.reference)
        if program.vertex_shader_index >= len(vertex_shaders):
            raise CorruptDataError(
                "Xbox vertex shader index is out of range: "
                f"{program.vertex_shader_index}"
            )
        if program.pixel_shader_index >= len(pixel_shaders):
            raise CorruptDataError(
                "Xbox pixel shader index is out of range: "
                f"{program.pixel_shader_index}"
            )
        if (
            program.vertex_parameter_group_index >= parameter_group_count
            or program.parameter_group_index >= parameter_group_count
        ):
            raise CorruptDataError(
                "Xbox material parameter-group index is out of range: "
                f"{program.vertex_parameter_group_index}, "
                f"{program.parameter_group_index}"
            )

    entry_references = {reference for _, reference in entries}
    if len(entry_references) != len(entries):
        raise CorruptDataError("Xbox shader entry reference is duplicated")
    if set(groups) != entry_references:
        raise CorruptDataError(
            "Xbox shader entries and entry groups do not match"
        )

    assigned_programs = set()
    for reference, indices in groups.items():
        for index in indices:
            if index >= len(programs):
                raise CorruptDataError(
                    f"Xbox shader program index is out of range: {index}"
                )
            if index in assigned_programs:
                raise CorruptDataError(
                    f"Xbox shader program {index} belongs to multiple entries"
                )
            assigned_programs.add(index)
            if keys[index].entry_reference != reference:
                raise CorruptDataError(
                    "Xbox shader program key names a different entry"
                )
    if assigned_programs != set(range(len(programs))):
        raise CorruptDataError(
            "Xbox shader entry groups do not cover every program"
        )

    fragment_references = {reference for _, reference in fragments}
    zero_reference = bytes(16)
    for key in keys:
        if (
            key.fragment_reference != zero_reference
            and key.fragment_reference not in fragment_references
        ):
            raise CorruptDataError(
                "Xbox shader program key names an unknown fragment"
            )
        if key.layout_reference not in layout_references:
            raise CorruptDataError(
                "Xbox shader program key names an unknown vertex layout"
            )
    if any(reference not in layout_references for _, reference in parts):
        raise CorruptDataError(
            "Xbox shader mesh part names an unknown vertex layout"
        )


# Variants of a material and materials of a level share programs.
@lru_cache(maxsize=1024)
def _xbox_texture_routes(
    vertex_shader: bytes, pixel_shader: bytes, layout: ShaderVertexLayout
) -> tuple[tuple[ShaderTextureRoute, ...], str | None]:
    try:
        return (
            tuple(
                ShaderTextureRoute(
                    texture_index=register,
                    uv_offset=uv_offset,
                    source_semantic_index=next(
                        field.semantic_index
                        for field in layout.fields
                        if field.offset == uv_offset and field.is_uv
                    ),
                    source_components=(0, 1),
                    scale=scale,
                    offset=offset,
                )
                for register, uv_offset, scale, offset in texture_mappings(
                    vertex_shader, pixel_shader, layout
                )
            ),
            None,
        )
    except CorruptDataError as exc:
        return (), str(exc)


def _parse_xbox_shader_database(
    data: bytes,
    *,
    material_keys: Iterable[str] | None = None,
    shader_partitions: Iterable[str] = (),
) -> ShaderDatabase:
    if len(data) < 32:
        raise CorruptDataError("Xbox shader database is too short")
    stream = io.BytesIO(data)
    version = _be_u32(stream, "Xbox shader database version")
    if version != 117:
        raise CorruptDataError(
            f"Unsupported Xbox shader database version: {version}"
        )
    flag = read_exact(stream, 1, "Xbox shader database flag")[0]
    if flag != 0:
        raise CorruptDataError(
            f"Unsupported Xbox shader database flag: {flag}"
        )

    parameter_groups = _xbox_parameter_groups(stream)
    binding_table_count = _skip_xbox_binding_tables(stream)
    register_table_count = _skip_xbox_register_tables(stream)
    vertex_shaders = _xbox_shader_records(stream, vertex=True)
    pixel_shaders = _xbox_shader_records(stream, vertex=False)
    programs = _xbox_programs(stream)
    keys = _xbox_program_keys(stream, len(programs))
    layouts = _xbox_vertex_layouts(stream)
    entries = _xbox_named_references(stream, "entry")
    fragments = _xbox_named_references(stream, "fragment")
    parts = _xbox_named_references(stream, "mesh-part")
    groups = _xbox_entry_groups(stream)

    _validate_xbox_shader_graph(
        len(parameter_groups),
        binding_table_count,
        register_table_count,
        vertex_shaders,
        pixel_shaders,
        programs,
        keys,
        set(layouts),
        entries,
        fragments,
        parts,
        groups,
    )

    selected_keys = (
        None
        if material_keys is None
        else {
            key.replace("\\", "/").strip("/").casefold()
            for key in material_keys
        }
    )
    selected_partitions = tuple(
        dict.fromkeys(
            partition.replace("\\", "/").strip("/").casefold()
            for partition in shader_partitions
            if partition.strip("/\\")
        )
    )

    def selected(key: str) -> bool:
        if selected_keys is None:
            return True
        normalized = key.replace("\\", "/").strip("/").casefold()
        return normalized in selected_keys or any(
            normalized == partition
            or normalized.endswith("/" + partition)
            for partition in selected_partitions
        )

    @lru_cache(maxsize=None)
    def routes_of(program_index: int) -> ShaderRoutes:
        program = programs[program_index]
        return ShaderRoutes(
            partial(
                _xbox_texture_routes,
                vertex_shaders[program.vertex_shader_index].code,
                pixel_shaders[program.pixel_shader_index].code,
                layouts[keys[program_index].layout_reference],
            )
        )

    @lru_cache(maxsize=None)
    def coverage_of(pixel_shader_index: int):
        """Trace a program, which many variants share, only once."""
        try:
            code = pixel_shaders[pixel_shader_index].code
            return xenos.alpha_sources(code), None
        except CorruptDataError as exc:
            return (), str(exc)

    materials = []
    all_material_keys = []
    for key, reference in entries:
        all_material_keys.append(key)
        if not selected(key):
            continue
        textures = []
        seen_textures = set()
        variants = []
        shader_programs = []
        for program_index in groups[reference]:
            program = programs[program_index]
            program_key = keys[program_index]
            state = program.render_state
            coverage, coverage_error = (
                coverage_of(program.pixel_shader_index)
                if state.alpha_test or state.transparent or state.decal
                else ((), None)
            )
            variants.append(
                ShaderVariant(
                    table_index=program_index,
                    vertex_shader_index=program.vertex_shader_index,
                    pixel_shader_index=program.pixel_shader_index,
                    parameter_group_index=program.parameter_group_index,
                    layout=layouts.get(program_key.layout_reference),
                    routes=routes_of(program_index),
                    render_state=state,
                    alpha_sources=coverage,
                    coverage_error=coverage_error,
                )
            )
            group = parameter_groups[program.parameter_group_index]
            for texture in group.textures:
                identity = (texture.index, texture.path.casefold())
                if identity not in seen_textures:
                    seen_textures.add(identity)
                    textures.append(texture)
            shader_programs.append(
                ShaderProgram(
                    vertex=vertex_shaders[program.vertex_shader_index].code,
                    pixel=pixel_shaders[program.pixel_shader_index].code,
                    textures=group.textures,
                    layout=layouts.get(program_key.layout_reference),
                    vertex_constants=parameter_groups[
                        program.vertex_parameter_group_index
                    ].constants,
                    pixel_constants=group.constants,
                    samplers=group.samplers,
                )
            )
        materials.append(
            ShaderMaterial(
                key=key,
                textures=tuple(textures),
                variants=tuple(variants),
                alpha_sources=_covering_textures(variants, parameter_groups),
                programs=tuple(shader_programs),
            )
        )

    return ShaderDatabase(
        materials=tuple(materials),
        trailing_bytes=len(data) - stream.tell(),
        layouts=tuple(layouts.values()),
        material_keys=tuple(all_material_keys),
    )


def parse_shader_database(
    data: bytes,
    *,
    material_keys: Iterable[str] | None = None,
    shader_partitions: Iterable[str] = (),
    platform: str | None = None,
    asset_type: str | None = None,
) -> ShaderDatabase:
    normalized_platform = (platform or "").casefold()
    normalized_type = (asset_type or "").casefold()
    if normalized_platform in {"xbox360", "xenon"} and (
        not normalized_type or normalized_type == "dx9shaderdatabase"
    ):
        return _parse_xbox_shader_database(
            data,
            material_keys=material_keys,
            shader_partitions=shader_partitions,
        )
    if normalized_type == "dx9shaderdatabase":
        raise CorruptDataError(
            "Xbox DX9 shader database parsing requires Xbox 360 platform "
            "metadata"
        )
    return _parse_pc_shader_database(
        data,
        material_keys=material_keys,
        shader_partitions=shader_partitions,
    )
